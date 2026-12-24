# -*- coding: utf-8 -*-
"""进程内唯一 baostock 会话闸门（P0-3，2026-11-06 用户裁定 K；N 步租约自愈）。

背景：baostock 客户端把连接放在 `baostock.common.context.default_socket` 这个**进程级单例**
里。任意调用点 `login()` 会新建 socket 覆盖它，任意调用点 `logout()` 会关掉别人正在用的
socket。事故当天 screener_v792 / providers / market_scope 三处各自 login/logout 且各持不
同的锁，互相顶掉会话：
  - 查询读到半包 → `list index out of range`；
  - socket 被关后 `send_msg` 的 `while True: recv()` 在 EOF 上死循环，100% CPU 且
    `socket.setdefaulttimeout` 打不断。

本闸门把三处统一到同一会话：
  - **引用计数**：第一个 acquire 负责 login，最后一个 release 负责 logout；
  - **io()**：串行化 socket 上的请求/响应（baostock 协议非线程安全）；
  - 非持有者不得 login/logout，调用点不再各写一份。

N 步（2026-11-06，路线一「闸门自愈」）：`io()` 不再用 RLock 无限持有，改为**租约 + 代际**。
持有者入场时登记代际号与时间戳；等待者发现租约超过 `IO_LEASE_SEC` 即判定持有线程已挂死，
直接弃用该租约、关闭旧 socket（打醒旧线程让它抛 OSError 自行退出）、代际 +1，并由等待者
自己 login 开新代际继续取数。旧线程退出时因代际不匹配不会清掉新租约。
"""
from __future__ import annotations

import socket
import threading
import time
import warnings
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from typing import Any, Dict, Iterator, Optional, Tuple

LOGIN_TIMEOUT = 30.0  # login/logout 的 socket 兜底超时（秒）
IO_TIMEOUT = 5.0  # io()/acquire() 默认限时（秒）；拿不到即降级，不死等
IO_LEASE_SEC = 12.0  # 单次 io() 租约期限（秒）；超期视为持有线程挂死，允许抢占自愈
IO_LEASE_MAX_GENERATIONS = 10000  # 代际号上限，超出归零（只影响观测与旧租约判定）


class BsGateError(RuntimeError):
    """闸门级错误基类。"""


class BsGateTimeout(BsGateError):
    """限时内拿不到闸门（有会话正卡在 socket 上）。"""


class BsGateLoginError(BsGateError):
    """login 返回非 0 或抛异常。"""


class BaostockGate:
    """进程内唯一会话持有者。"""

    def __init__(self) -> None:
        self._state = threading.RLock()  # 保护 refs/live/tokens/租约/代际
        self._io_cond = threading.Condition(self._state)  # io 租约的等待/唤醒
        self._refs = 0
        self._live = False
        self._generation = 0
        self._tokens: Dict[int, Tuple[str, int]] = {}  # id(token) -> (owner, 代际)
        self._io_lease: Optional[Tuple[object, int, float]] = None  # (令牌, 代际, 起始 monotonic)

    # ---- 只读观测 ----

    @property
    def live(self) -> bool:
        with self._state:
            return self._live

    @property
    def refs(self) -> int:
        with self._state:
            return self._refs

    def status(self) -> Dict[str, Any]:
        with self._state:
            lease = self._io_lease
            lease_info = None
            if lease is not None:
                lease_info = {
                    "generation": lease[1],
                    "age_sec": round(time.monotonic() - lease[2], 3),
                }
            return {
                "live": self._live,
                "refs": self._refs,
                "owners": [entry[0] for entry in self._tokens.values()],
                "generation": self._generation,
                "io_lease": lease_info,
            }

    # ---- 会话 ----

    @contextmanager
    def session(self, owner: str, timeout: float = IO_TIMEOUT) -> Iterator[object]:
        token = self.acquire(owner, timeout=timeout)
        try:
            yield token
        finally:
            self.release(token)

    def acquire(self, owner: str, timeout: float = IO_TIMEOUT) -> object:
        """加入共享会话；会话不可用时由本次调用负责 login。返回释放用 token。"""
        if not self._state.acquire(timeout=timeout):
            raise BsGateTimeout(f"baostock gate busy({timeout}s) {owner}")
        try:
            if not self._live:
                self._login()
            self._refs += 1
            token = object()
            self._tokens[id(token)] = (owner, self._generation)
            return token
        finally:
            self._state.release()

    def release(self, token: object) -> None:
        """退出共享会话；最后一个退出者负责 logout（仅当代际仍匹配时）。"""
        with self._state:
            entry = self._tokens.pop(id(token), None)
            if entry is None:
                return
            _, token_generation = entry
            self._refs = max(0, self._refs - 1)
            # 代际不匹配说明旧会话已被弃用（自愈过），不能拿旧 token 去登出新会话
            if self._refs == 0 and self._live and token_generation == self._generation:
                self._logout()

    @contextmanager
    def io(self, timeout: float = IO_TIMEOUT) -> Iterator[None]:
        """独占 socket 完成一次请求/响应；租约超期可被等待者抢占自愈。"""
        deadline = time.monotonic() + max(0.0, timeout)
        lease_token = object()
        with self._io_cond:
            while True:
                now = time.monotonic()
                lease = self._io_lease
                if lease is None:
                    if not self._live:
                        self._login()  # 自愈：旧租约被弃用后，抢占者自己开新代际
                    self._io_lease = (lease_token, self._generation, now)
                    break
                age = now - lease[2]
                if age >= IO_LEASE_SEC:
                    self._abandon_lease(age)
                    continue
                remain = deadline - now
                if remain <= 0:
                    raise BsGateTimeout(f"baostock io busy({timeout}s)")
                self._io_cond.wait(min(remain, max(0.0, IO_LEASE_SEC - age)))
        try:
            yield
        finally:
            with self._io_cond:
                lease = self._io_lease
                # 只清自己的租约：若已被抢占（旧 socket 被打醒），新代际的租约不能被误清
                if lease is not None and lease[0] is lease_token:
                    self._io_lease = None
                    self._io_cond.notify_all()

    def invalidate(self, reason: str = "") -> None:
        """协议级故障后标记会话不可用：下次 acquire 会重新 login。"""
        with self._state:
            if self._live:
                self._live = False
                warnings.warn(f"baostock 会话失效({reason})，下次使用时重新登录", stacklevel=2)

    # ---- 内部 ----

    def _abandon_lease(self, age: float) -> None:
        """租约超期：弃用旧租约、关闭旧 socket 让旧线程抛 OSError 自行退出，并作废旧代际。"""
        self._io_lease = None
        self._live = False
        self._bump_generation()
        closed = self._close_session_socket()
        warnings.warn(
            f"baostock io 租约超期 {age:.1f}s，已弃用旧代际并{'关闭' if closed else '尝试关闭'}旧 socket（自愈中）",
            stacklevel=3,
        )
        self._io_cond.notify_all()

    def _bump_generation(self) -> None:
        self._generation += 1
        if self._generation >= IO_LEASE_MAX_GENERATIONS:
            self._generation = 1

    @staticmethod
    def _close_session_socket() -> bool:
        """关掉 baostock 进程级单例 socket，打断可能的阻塞 recv。"""
        try:
            from baostock.common import context as bs_context
        except Exception:  # noqa: BLE001 - 没装 baostock 时无从关闭
            return False
        sock = getattr(bs_context, "default_socket", None)
        if sock is None:
            return False
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:  # noqa: BLE001 - 已断开的 socket 忽略
            pass
        try:
            sock.close()
            return True
        except Exception:  # noqa: BLE001
            return False

    def _login(self) -> None:
        import baostock as bs

        prev = socket.getdefaulttimeout()
        socket.setdefaulttimeout(LOGIN_TIMEOUT)
        try:
            with redirect_stdout(StringIO()):
                res = bs.login()
        except Exception as exc:  # noqa: BLE001 - 登录异常统一转闸门异常
            self._live = False
            raise BsGateLoginError(f"baostock login 异常: {exc}") from exc
        finally:
            socket.setdefaulttimeout(prev)
        code = str(getattr(res, "error_code", "1"))
        if code != "0":
            self._live = False
            raise BsGateLoginError(
                f"baostock login failed: {code} {getattr(res, 'error_msg', '')}"
            )
        self._bump_generation()  # 新 socket = 新代际，旧 token 不再有权登出
        self._live = True

    def _logout(self) -> None:
        if not self._live:
            return
        try:
            import baostock as bs

            prev = socket.getdefaulttimeout()
            socket.setdefaulttimeout(LOGIN_TIMEOUT)
            try:
                with redirect_stdout(StringIO()):
                    bs.logout()
            finally:
                socket.setdefaulttimeout(prev)
        except Exception as exc:  # noqa: BLE001 - 登出失败不影响调用方收尾
            warnings.warn(f"baostock logout 异常({exc})", stacklevel=2)
        finally:
            self._live = False


gate = BaostockGate()
