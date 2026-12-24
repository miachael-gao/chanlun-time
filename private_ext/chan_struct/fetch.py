# -*- coding: utf-8 -*-
"""baostock 日线 OHLCV 取数 + 磁盘缓存 + 独立任务锁（缠论结构线 S0）。

数据口径（已定稿）：
    frequency="d"、adjustflag="3"（baostock 语义 = 不复权，与 audit_czsc / p21 引擎同口径）
    行结构 {"d","o","h","l","c","v","a","t"}；数值字段 float，停牌日 volume/amount 为空串 → None
    t 保留原始字符串（"1" 交易 / "0" 停牌）；停牌日保留在缓存中，
    由 build 层剔除并计数（停牌日不计入交易日，REQ-002 / 备忘录 §4.9）

隔离约束：不 import 选股链路；缓存只落 data/chan_cache/，不碰选股缓存目录。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import baostock as bs

ADJUSTFLAG = "3"  # baostock: 1=后复权 2=前复权 3=不复权
FREQUENCY = "d"
FIELDS = "date,open,high,low,close,volume,amount,tradestatus"
DEFAULT_START = "2005-01-01"
LOCK_STALE_MINUTES = 60

_PROJECT_ROOT = Path(__file__).resolve().parents[2]

# P0-3 收口（2026-11-06 用户裁定 L）：本模块不再自行 login/logout，统一走进程内唯一闸门。
# 独立运行时把服务端 src 加进 sys.path，保证与 service 共用同一个 gate 实现。
sys.path.insert(0, str(_PROJECT_ROOT / "src"))
from chanlun_visual.baostock_gate import IO_TIMEOUT as BS_IO_TIMEOUT  # noqa: E402
from chanlun_visual.baostock_gate import gate as bs_gate  # noqa: E402

CACHE_DIR = _PROJECT_ROOT / "data" / "chan_cache"
LOCK_PATH = CACHE_DIR / ".lock"


class CacheLock:
    """data/chan_cache/.lock 独占锁：独占创建、退出删除；60 分钟内残留视为并发，直接报错。"""

    def __init__(self, path: Path = LOCK_PATH, stale_minutes: int = LOCK_STALE_MINUTES) -> None:
        self.path = Path(path)
        self.stale_minutes = stale_minutes
        self._held = False

    def __enter__(self) -> "CacheLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)  # 显式建目录，不依赖导入期
        fd = self._open_exclusive()
        try:
            os.write(fd, f"pid={os.getpid()} at={_dt.datetime.now().isoformat()}".encode("utf-8"))
        finally:
            os.close(fd)
        self._held = True
        return self

    def _open_exclusive(self) -> int:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            return os.open(self.path, flags)
        except FileExistsError:
            age_min = (time.time() - self.path.stat().st_mtime) / 60.0
            if age_min < self.stale_minutes:
                raise RuntimeError(
                    f"另一进程正在取数（锁 {self.path} 存在 {age_min:.1f} 分钟）"
                )
            self.path.unlink(missing_ok=True)  # 超过 60 分钟的残留锁视为失效
            try:
                return os.open(self.path, flags)
            except FileExistsError:
                raise RuntimeError(f"另一进程正在取数（锁 {self.path} 抢占失败）")

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._held:
            self.path.unlink(missing_ok=True)
            self._held = False


def _num(text: str) -> Optional[float]:
    text = (text or "").strip()
    return float(text) if text not in ("", "None") else None


def cache_path(code: str) -> Path:
    return CACHE_DIR / f"{code.replace('.', '_')}.json"


def fetch_rows(
    code: str, start: str = DEFAULT_START, end: Optional[str] = None
) -> List[Dict[str, Any]]:
    """baostock 拉取日线（不复权）。无数据 / 查询错误 → RuntimeError，绝不返回空列表。"""
    end = end or _dt.date.today().isoformat()
    token = bs_gate.acquire("chan_struct.fetch", timeout=BS_IO_TIMEOUT)
    try:
        with bs_gate.io(BS_IO_TIMEOUT):
            rs = bs.query_history_k_data_plus(
                code, FIELDS, start_date=start, end_date=end,
                frequency=FREQUENCY, adjustflag=ADJUSTFLAG,
            )
            if rs.error_code != "0":
                raise RuntimeError(f"baostock 查询失败 {code}: {rs.error_code} {rs.error_msg}")
            rows: List[Dict[str, Any]] = []
            while rs.next():
                raw = rs.get_row_data()
                rows.append({
                    "d": raw[0],
                    "o": _num(raw[1]),
                    "h": _num(raw[2]),
                    "l": _num(raw[3]),
                    "c": _num(raw[4]),
                    "v": _num(raw[5]),
                    "a": _num(raw[6]),
                    "t": raw[7],
                })
    finally:
        bs_gate.release(token)  # P0-3：logout 只由最后一个持有者执行
    if not rows:
        raise RuntimeError(f"baostock 无数据 {code} {start}..{end}（不兜底其他数据源）")
    return rows


def _cache_valid(payload: Any, code: str) -> Tuple[bool, str]:
    """施工单三校验：t 字段存在 / last_d <= today / code 与 adjustflag 匹配。"""
    if not isinstance(payload, dict):
        return False, "payload 非对象"
    if payload.get("code") != code:
        return False, "code 不匹配"
    if str(payload.get("adjustflag")) != ADJUSTFLAG:
        return False, "adjustflag 不匹配"
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        return False, "rows 为空"
    if any("t" not in r for r in rows):
        return False, "旧格式缺少 t 字段"
    last_d = str(rows[-1].get("d") or "")
    if not last_d:
        return False, "末行缺 d"
    if last_d > _dt.date.today().isoformat():
        return False, f"last_d={last_d} 晚于今日"
    return True, ""


def _write_cache(path: Path, payload: Dict[str, Any]) -> None:
    """临时文件 + os.replace 原子替换；目录显式建，避免被静默吞掉。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def load_or_fetch(
    code: str,
    start: str = DEFAULT_START,
    end: Optional[str] = None,
    refresh: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """缓存优先。返回 (rows, meta)；meta 含 hit / network / fetched_at / elapsed_ms / 校验原因。"""
    t0 = time.perf_counter()
    path = cache_path(code)
    reason = ""
    if not refresh and path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # 坏缓存 → 重拉（不兜底其他数据源）
            payload, reason = None, f"缓存读取失败: {exc}"
        if payload is not None:
            ok, reason = _cache_valid(payload, code)
            if ok:
                return list(payload["rows"]), {
                    "hit": True,
                    "network": False,
                    "path": str(path),
                    "fetched_at": payload.get("fetched_at"),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "invalid_reason": "",
                }
    elif refresh:
        reason = "refresh 强制重拉"
    else:
        reason = "缓存不存在"

    with CacheLock():
        # 拿到锁后二次确认缓存（防并发重复取数）
        if not refresh and path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                ok, _ = _cache_valid(payload, code)
                if ok:
                    return list(payload["rows"]), {
                        "hit": True,
                        "network": False,
                        "path": str(path),
                        "fetched_at": payload.get("fetched_at"),
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                        "invalid_reason": "",
                    }
            except Exception:
                pass
        rows = fetch_rows(code, start=start, end=end)
        payload = {
            "code": code,
            "fetched_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "adjustflag": ADJUSTFLAG,
            "rows": rows,
        }
        _write_cache(path, payload)

    return rows, {
        "hit": False,
        "network": True,
        "path": str(path),
        "fetched_at": payload["fetched_at"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        "invalid_reason": reason,
    }
