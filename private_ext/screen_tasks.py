# -*- coding: utf-8 -*-
"""选股后台任务管理：单 worker 线程、进度快照、协作取消、单任务锁。

快照落盘 data/screen_tasks/{task_id}.json，每 5 票一次 + 结束一次，保留最近 20 个。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
import warnings
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import screener_v792

TASK_DIR = screener_v792.DATA_DIR / "screen_tasks"
TASK_DIR.mkdir(parents=True, exist_ok=True)
KEEP_TASKS = 50
SNAPSHOT_EVERY = 5
# ---- 结果层（screen_result）：同日重复扫描直接读库，不重算 ----
# 2026-12-14 用户裁定：每天行情更新后，选股结果（数字层 hits + 结构层结构分）已固定；
# 相同的 (want_end, window, 代码集, 引擎版本) 第二次起直接从 market.db 取首次结果。
SCREEN_RESULT_CACHE = os.environ.get("CHANLUN_SCREEN_RESULT_CACHE", "1").strip() != "0"
_SCREEN_RESULT_KEEP = 100
_RESULT_VER_CACHE: Optional[str] = None


def _result_engine_ver() -> str:
    """结果层版本：引擎版本 + 池口径 + 结果缓存指纹（任一变化 → 旧结果不命中）。"""
    global _RESULT_VER_CACHE
    if _RESULT_VER_CACHE is not None:
        return _RESULT_VER_CACHE
    try:
        import screen_result_cache
        sv = str(screen_result_cache.version())
    except Exception:  # noqa: BLE001
        sv = "unknown"
    try:
        pv = "%s.%s" % (screener_v792.POOL_CACHE_VERSION,
                        screener_v792.origin_pool.POOL_VERSION)
    except Exception:  # noqa: BLE001
        pv = "pool"
    _RESULT_VER_CACHE = "screen:%s:%s:%s" % (
        getattr(screener_v792, "ENGINE_VERSION", "?"), pv, sv)
    return _RESULT_VER_CACHE


def _resolve_want_end(asof: Any) -> str:
    """与 scan_stream 同口径：want_end = min(asof, 最近已收盘交易日)。"""
    try:
        return min(str(asof), str(screener_v792._last_closed_trading_day()))
    except Exception:  # noqa: BLE001
        return str(asof)


def result_cache_key(codes: List[str], asof: Any, window: int,
                     want_end: Optional[str] = None) -> str:
    """结果层键：want_end + window + 引擎版本 + 代码集（排序去重后联合哈希）。

    want_end 由调用方在扫描起跑时解析后传进来，避免扫描跨 15:00 收盘界时
    「落库用 T 的键、数据仍是 T-1」把昨日结果当成今日结果复用。
    """
    import hashlib

    uniq = sorted({str(c) for c in codes})
    raw = "|".join([want_end or _resolve_want_end(asof), str(int(window)),
                    _result_engine_ver(), ",".join(uniq)])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]
# 磁盘快照解析缓存（2026-12-01 稳健加固）：
# 进程重启后内存任务丢失，GET /api/screen/tasks/{id} 会每次都重新解析整份 task.json
# （实测 25MB 级），而前端每 2s 轮询一次 → 反复 25MB 反序列化拖慢请求。这里按
# (mtime_ns, size) 缓存已解析对象，命中即返回浅拷贝，避免重复解析与就地污染。
_DISK_CACHE: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}
_DISK_CACHE_LOCK = threading.Lock()
# 单份 task.json 可达 8~25MB，缓存条数必须严格受限，避免常驻内存反把 RSS 推过
# 1200MB 自动重启阈值（只服务「当前任务 + latest」的重复轮询，4 条足够）。
_DISK_CACHE_MAX = 4
ETA_WINDOW = 10
# v7.95d（2026-11-16 用户裁定）：finalize（结果组装 + 池发布 + 快照写入）阶段不产心跳，
# 沪市 1632 票扫完后组装 >60s，会被看门狗误判 error（任务 20261116-212553-199316）。
# 演示期放宽到 180s；只放宽阈值，判定逻辑与熔断行为不变，可随时改回 60。
STALL_THRESHOLD = 180  # 秒；running 且超过该值无进度更新视为「卡住」
WATCHDOG_INTERVAL = 5  # 秒；看门狗巡检间隔
TERMINAL_STATUSES = ("done", "cancelled", "error")  # P0-3：终态集合，任何路径必须落盘
# 内存回收策略（2026-11-21 实测：1632 票全板块扫描 finalize 后常驻 ~1.5GB 且不归还系统）：
# 任务终态后退出进程，由 scripts/serve.py 拉起新进程。仅当启动器设了 CHANLUN_AUTO_RESTART=1 时生效，
# 直接 python -m uvicorn 启动时行为完全不变。
RESTART_EXIT_CODE = 66
RESTART_MIN_CODES = int(os.environ.get("CHANLUN_RESTART_MIN_CODES", "200"))
# 2026-11-21：3s 太短——任务 done 后前端还在轮询/拉取结果，进程先退出会让请求 502。
# 拉长到 20s，覆盖一次结果拉取 + 首屏渲染；仍可用 CHANLUN_RESTART_DELAY_SEC 覆盖。
RESTART_DELAY_SEC = float(os.environ.get("CHANLUN_RESTART_DELAY_SEC", "20"))
# 只有内存真的涨上去、且没有人在用时才重启；否则不动进程，避免请求撞上空窗。
RESTART_RSS_MB = float(os.environ.get("CHANLUN_RESTART_RSS_MB", "1200"))
RESTART_IDLE_SEC = float(os.environ.get("CHANLUN_RESTART_IDLE_SEC", "30"))
RESTART_MAX_WAIT_SEC = float(os.environ.get("CHANLUN_RESTART_MAX_WAIT_SEC", "600"))


def _policy_log(message: str) -> None:
    """pythonw 下 warnings 不可见，重启策略的决策单独落盘，便于事后核对。"""
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        path = Path(__file__).resolve().parent.parent / "data" / "restart_policy.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
    except Exception:  # noqa: BLE001 - 决策日志失败不影响主流程
        pass
# 2026-11-21 结构分异步化（用户裁定）：扫描尾部 443 键 × ~71ms ≈ 31.9s 的结构分改后台补算。
# CHANLUN_SCORING_ASYNC=0 完全回到旧同步路径（apply_to_result），用于线上快速回退。
SCORING_ASYNC = os.environ.get("CHANLUN_SCORING_ASYNC", "1").strip() != "0"
# 进程重启后若 task.json 里 scoring.pending=True 且 scoring_partial 非空，启动时续算剩余键。
SCORING_RESUME_ON_BOOT = os.environ.get("CHANLUN_SCORING_RESUME_ON_BOOT", "1").strip() != "0"
# 2026-11-06 用户裁定 O：看门狗熔断改为时间窗（与 screener_v792 同步），到期自动恢复
_BS_POISON_UNTIL = 0.0
# 2026-11-21：重启时补算被中断的任务保持 running，error 字段写可读说明供前端显示「恢复补算中」。
RESUME_SCORING_NOTICE = "重启后恢复补算"


def _with_stalled(payload: Dict[str, Any]) -> Dict[str, Any]:
    """GET 时按 last_update 派生 stalled 字段（不入快照，避免过期值落盘）。"""
    if payload.get("status") == "running":
        lu = payload.get("last_update")
        if isinstance(lu, (int, float)):
            gap = time.time() - float(lu)
            payload["stalled"] = gap > STALL_THRESHOLD
            if payload["stalled"]:
                payload["stalled_seconds"] = int(gap)
    return payload


def _read_task_snapshot(path: Path) -> Optional[Dict[str, Any]]:
    """读取磁盘任务快照（带解析缓存），返回浅拷贝，调用方可安全追加派生字段。

    缓存键为 (mtime_ns, size)：快照由 _write_snapshot 原子 replace 写入，任一变化
    都会失效重读。返回浅拷贝（result 再浅拷贝一层）避免 _with_stalled / 读取层的
    别名补写污染缓存对象。
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    key = path.stem
    sig = (stat.st_mtime_ns, stat.st_size)
    with _DISK_CACHE_LOCK:
        hit = _DISK_CACHE.get(key)
        if hit is not None and hit[0] == sig[0] and hit[1] == sig[1]:
            return _clone_task(hit[2])
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    # P2：任务快照瘦身，完整 result 存 screen_result；读快照时按 result_ref 回填。
    if payload.get("result") is None and payload.get("result_ref"):
        try:
            import store
            conn = store.connect(read_only=True)
            try:
                res = store.load_screen_result(
                    conn, str(payload["result_ref"]), engine_ver=_result_engine_ver())
            finally:
                conn.close()
            if isinstance(res, dict):
                payload["result"] = res
        except Exception:
            pass
    with _DISK_CACHE_LOCK:
        _DISK_CACHE[key] = (sig[0], sig[1], payload)
        if len(_DISK_CACHE) > _DISK_CACHE_MAX:
            _DISK_CACHE.pop(next(iter(_DISK_CACHE)), None)
    return _clone_task(payload)


def _clone_task(payload: Dict[str, Any]) -> Dict[str, Any]:
    clone = dict(payload)
    if isinstance(clone.get("result"), dict):
        clone["result"] = dict(clone["result"])
    return clone


class TaskBusyError(RuntimeError):
    """已有任务在运行。"""

    def __init__(self, running: "ScreenTask") -> None:
        super().__init__("已有扫描任务在运行")
        self.running = running


class RestartingError(RuntimeError):
    """内存回收重启窗口内拒绝新任务（api 转 503，前端自动重试）。"""

    def __init__(self) -> None:
        super().__init__("服务正在回收内存，请稍后自动重试")


@dataclass
class ScreenTask:
    id: str
    status: str  # pending | running | done | cancelled | error
    scope: str
    codes: List[str]
    asof: str
    window: int = 30
    board: Optional[str] = None
    board_label: Optional[str] = None
    total: int = 0
    processed: int = 0
    hits: int = 0
    rejected: int = 0
    errors: int = 0
    # error 明细（code + 原因，最多 50 条）：此前只落计数，排查「为什么少了这些票」时无从定位
    error_details: List[Dict[str, Any]] = field(default_factory=list)
    current_code: Optional[str] = None
    elapsed_sec: float = 0.0
    eta_sec: Optional[int] = None
    last_update: Optional[float] = None
    # M06（2026-11-06 用户裁定 Q）：两趟制阶段与「更新行情」进度
    phase: str = "queued"  # queued | updating | screening | scoring | publishing
    scoring_done: int = 0
    scoring_total: int = 0
    update_done: int = 0
    update_total: int = 0
    update_current: Optional[str] = None
    update_eta_sec: Optional[int] = None
    update_failed_n: int = 0
    update_hold_n: int = 0
    update_skipped: bool = False
    # Q2：本次跳过更新时，缓存实际覆盖到的交易日（排障与前端提示用）
    covered_trading_day: str = ""
    update_failed_codes: List[str] = field(default_factory=list)
    manifest_path: Optional[str] = None
    phase2_net_calls: int = 0
    # ④ screening 缓存（2026-11-24）：analyze 结果缓存命中/未命中计数
    screen_cache_hits: int = 0
    screen_cache_miss: int = 0
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    pool_publish_error: Optional[str] = None
    created_at: str = ""
    snapshot_path: Optional[str] = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    # 2026-12-01：board 模式延迟解析成分——POST 立即返回 task_id（前端立刻跳转），
    # 真正的 list_codes（可能联网数十秒）放到 _run 线程里执行。
    codes_provider: Optional[Any] = field(default=None, repr=False)
    _durations: List[float] = field(default_factory=list, repr=False)
    _update_durations: List[float] = field(default_factory=list, repr=False)
    _result_cache_key: Optional[str] = field(default=None, repr=False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.id,
            "status": self.status,
            "scope": self.scope,
            "board": self.board,
            "board_label": self.board_label,
            "total": self.total,
            "processed": self.processed,
            "hits": self.hits,
            "rejected": self.rejected,
            "errors": self.errors,
            "error_details": self.error_details,
            "current_code": self.current_code,
            "elapsed_sec": self.elapsed_sec,
            "eta_sec": self.eta_sec,
            "last_update": self.last_update,
            "phase": self.phase,
            "scoring_done": self.scoring_done,
            "scoring_total": self.scoring_total,
            "update_done": self.update_done,
            "update_total": self.update_total,
            "update_current": self.update_current,
            "update_eta_sec": self.update_eta_sec,
            "update_failed_n": self.update_failed_n,
            "update_hold_n": self.update_hold_n,
            "update_skipped": self.update_skipped,
            "covered_trading_day": self.covered_trading_day,
            "update_failed_codes": self.update_failed_codes,
            "manifest_path": self.manifest_path,
            "phase2_net_calls": self.phase2_net_calls,
            "screen_cache_hits": self.screen_cache_hits,
            "screen_cache_miss": self.screen_cache_miss,
            "asof": self.asof,
            "window": self.window,
            "created_at": self.created_at,
            "error": self.error,
            "pool_publish_error": self.pool_publish_error,
            "result": self.result,
        }


class ScreenTaskManager:
    """模块级单例：单次只允许一个 pending/running 任务。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: Dict[str, ScreenTask] = {}
        self._order: List[str] = []
        self._watchdog_started = False
        self._resumable_scoring: List[str] = []
        self._restarting = False
        for stale_id in self._recover_stale_running():
            warnings.warn(f"启动清理残留 running 任务 {stale_id} → error(stale_running_on_boot)", stacklevel=2)
        # 2026-11-21 异步化：中断在补算阶段的任务，重启后按 scoring_partial 续算剩余键。
        if SCORING_RESUME_ON_BOOT:
            for task_id in list(self._resumable_scoring):
                # 与主补算线程保持一致：非 daemon，避免进程退出时续算被静默杀掉
                threading.Thread(
                    target=self._resume_boot_task, args=(task_id,),
                    daemon=False, name=f"score-resume-{task_id}",
                ).start()
        # 2026-12-01：看门狗在管理器创建时就启动，而不是只在 start() 时启动。
        # 否则「服务重启后只打开页面轮询旧任务、从未重新发起扫描」的场景无人巡检，
        # 卡死的 running 任务会一直转圈（前端只能等 404 兜底）。
        self._ensure_watchdog()

    @property
    def restarting(self) -> bool:
        """内存回收重启窗口内为 True：api 据此对新任务返回 503。"""
        return self._restarting

    def _resume_boot_task(self, task_id: str) -> None:
        try:
            resumed = resume_scoring_from_disk(task_id)
            if resumed is not None:
                warnings.warn(f"任务 {task_id} 启动续算结构分完成（{resumed['status']}）", stacklevel=2)
        except Exception as exc:  # noqa: BLE001 - 续算是尽力而为，失败保留原快照等下次重启
            warnings.warn(f"任务 {task_id} 启动续算结构分失败: {exc}", stacklevel=2)

    def start(
        self,
        scope: str,
        codes: List[str],
        asof: str,
        window: int = 30,
        board: Optional[str] = None,
        board_label: Optional[str] = None,
        codes_provider: Optional[Any] = None,
    ) -> ScreenTask:
        self._ensure_watchdog()
        normalized = screener_v792.normalize_codes(codes or [])
        with self._lock:
            if self._restarting:
                raise RestartingError()
            for task in self._tasks.values():
                if task.status in ("pending", "running"):
                    raise TaskBusyError(task)
            if not normalized and codes_provider is None:
                raise ValueError("无有效代码")
            task_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
            task = ScreenTask(
                id=task_id,
                status="pending",
                scope=scope,
                codes=normalized,
                asof=asof,
                window=window,
                board=board,
                board_label=board_label,
                total=len(normalized),
                codes_provider=codes_provider,
                created_at=datetime.now().isoformat(timespec="seconds"),
            )
            self._tasks[task_id] = task
            self._order.append(task_id)
            self._prune_locked()
            thread = threading.Thread(target=self._run, args=(task,), daemon=True, name=f"screen-{task_id}")
            thread.start()
            return task

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                snap = _with_stalled(task.to_dict())
            else:
                snap = None
        if snap is not None:
            # 惰性自动结束：GET 时若已停滞超阈值，直接收敛为 error，不依赖看门狗线程是否在跑。
            # 这样前端的一次轮询就能触发自愈，而不是只能一直看到 running。
            if task is not None and task.status == "running":
                lu = task.last_update
                gap = int(time.time() - float(lu)) if isinstance(lu, (int, float)) else 0
                if gap > STALL_THRESHOLD and self._finalize(
                    task, "error", error=f"watchdog(lazy): no progress for {gap}s"
                ):
                    task.cancel_event.set()
                    warnings.warn(
                        f"任务 {task.id} 惰性判定超过 {gap}s 无进度，已置 error", stacklevel=2
                    )
                    return _with_stalled(task.to_dict())
            return snap
        path = TASK_DIR / f"{task_id}.json"
        if path.exists():
            payload = _read_task_snapshot(path)
            return _with_stalled(payload) if payload is not None else None
        return None

    def cancel(self, task_id: str) -> Optional[Dict[str, Any]]:
        """取消任务：立即释放单飞锁并置终态（旧线程下次检查即退出，日后不覆盖结果）。

        2026-12-01：跨板块切换依赖「取消后能马上新建」。若只 set 事件而状态仍是
        running，新任务会继续撞 409，因此与 force_release 同语义，立即 finalize。
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
        if task.status in ("pending", "running"):
            task.cancel_event.set()
            self._finalize(task, "cancelled")
        with self._lock:
            return _with_stalled(task.to_dict())

    def force_release(self, task_id: str) -> Optional[Dict[str, Any]]:
        """卡死兜底：不杀线程（socket 阻塞杀不掉），仅释放单飞锁并置 cancelled。

        旧线程日后返回时因任务已终态，不再覆盖结果（P0-3）。
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
        if task.status in ("pending", "running"):
            task.cancel_event.set()
            self._finalize(task, "cancelled")
        with self._lock:
            return _with_stalled(task.to_dict())

    def latest(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            for task_id in reversed(self._order):
                task = self._tasks.get(task_id)
                if task is not None and task.status == "done":
                    return task.to_dict()
        for path in sorted(TASK_DIR.glob("*.json"), reverse=True):
            payload = _read_task_snapshot(path)
            if isinstance(payload, dict) and payload.get("status") == "done":
                return payload
        return None

    # ---- 内部 ----

    def _finalize(self, task: ScreenTask, status: str, error: Optional[str] = None) -> bool:
        """置终态并落盘；任务已是终态则不覆盖（P0-3）。

        等价于「_run 收尾写快照前校验 status == running」：看门狗/force_release
        先写下的 error/cancelled 不会被卡死的旧线程盖掉。
        """
        with self._lock:
            if task.status in TERMINAL_STATUSES:
                return False
            task.status = status
            if error is not None:
                task.error = error
        self._save_daily_result(task)
        self._write_snapshot(task)
        return True

    def _save_daily_result(self, task: ScreenTask) -> None:
        """P2：每日数字层结果落库（screen_task + screen_daily_result 按票一行）。"""
        try:
            if not isinstance(task.result, dict):
                return
            import store
            result = task.result
            trade_date = str(task.covered_trading_day or task.asof or result.get("asof") or "")
            engine_ver = str(result.get("engine_version") or screener_v792.ENGINE_VERSION)
            priority = {"none": 0, "error": 1, "observed": 2, "rejected": 3, "hit": 4}
            groups: Dict[str, Dict[str, Any]] = {}

            def add(kind: str, row: Any) -> None:
                if not isinstance(row, dict):
                    return
                code = str(row.get("code") or "")
                if not code:
                    return
                g = groups.get(code)
                if g is None:
                    g = {"code": code, "status": "none", "hits": [], "rejected": [],
                         "observed": [], "errors": []}
                    groups[code] = g
                if kind == "hit":
                    g["hits"].append(row)
                elif kind == "rejected":
                    g["rejected"].append(row)
                elif kind == "observed":
                    g["observed"].append(row)
                else:
                    g["errors"].append(row)
                if priority[kind] > priority[g["status"]]:
                    g["status"] = kind

            for kind, key in (("hit", "hits"), ("rejected", "rejected"),
                              ("observed", "observed"), ("error", "errors")):
                for row in result.get(key) or []:
                    add(kind, row)
            for code in task.codes or []:
                if code not in groups:
                    groups[str(code)] = {"code": str(code), "status": "none",
                                         "hits": [], "rejected": [], "observed": [], "errors": []}
            meta = {k: v for k, v in result.items()
                    if k not in ("hits", "rejected", "observed", "errors")}
            rows = [(g["code"], g["status"], g) for g in groups.values()]
            conn = store.connect()
            try:
                store.init_screen_daily_schema(conn)
                n = store.save_screen_daily_result(
                    conn, task.id, trade_date=trade_date, scope=task.scope,
                    board=task.board, window=task.window, engine_ver=engine_ver,
                    status=task.status, total=int(task.total or len(task.codes or [])),
                    hits_count=len(result.get("hits") or []),
                    rejected_count=len(result.get("rejected") or []),
                    errors_count=len(result.get("errors") or []),
                    meta=meta, rows=rows)
            finally:
                conn.close()
            warnings.warn(f"每日数字层落库 {task.id} 票数={n}", stacklevel=2)
        except Exception as exc:  # noqa: BLE001 - 归档失败不影响任务终态
            warnings.warn(f"每日数字层落库失败({task.id}): {exc}", stacklevel=2)

    def _publish_ranking_pool(self, task: ScreenTask) -> None:
        """成功板块任务增量入池；发布失败不改变扫描任务终态。"""
        if task.scope != "board":
            return
        try:
            from chanlun_visual.ranking_pool import publish_task
            publish_task(task.to_dict())
        except Exception as exc:  # noqa: BLE001 - 总池是展示层，不能拖垮已完成的扫描
            task.pool_publish_error = str(exc)
            warnings.warn(f"任务 {task.id} 统一池发布失败: {exc}", stacklevel=2)
            self._write_snapshot(task)

    def _load_cached_result(self, task: ScreenTask,
                            want_end: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """读结果层：同 (want_end, window, 代码集, 引擎版本) 的首次结果。异常按未命中。"""
        if not SCREEN_RESULT_CACHE or not task.codes:
            return None
        try:
            import store

            key = result_cache_key(task.codes, task.asof, task.window, want_end)
            conn = store.connect(read_only=True)
            try:
                res = store.load_screen_result(conn, key, engine_ver=_result_engine_ver())
                if res is not None:
                    task._result_cache_key = key
                return res
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            warnings.warn(f"结果层读取失败，回落重算: {exc}", stacklevel=2)
            return None

    def _save_cached_result(self, task: ScreenTask,
                            want_end: Optional[str] = None) -> None:
        """首次算完把整份结果落库（只存干净完成的：无行情更新失败票）。

        注：result.errors 是逐票确定性结果（停牌 stale_bars、新股 bars<125 等），
        属于结果的一部分，不阻止落库；以下三类才跳过：
        - 行情更新失败（update_failed_n>0）；
        - 结构分补算失败/未完成（scoring.error / scoring.pending，结果已降级为按数字分排序）；
        - 扫描跨过收盘界（want_end 与起跑时不一致，落库会把 T-1 数据存成 T 的键）。
        """
        if not SCREEN_RESULT_CACHE or not isinstance(task.result, dict) or not task.codes:
            return
        result = task.result
        try:
            if int(result.get("update_failed_n") or 0) > 0:
                return
            scoring = result.get("scoring") if isinstance(result.get("scoring"), dict) else {}
            if scoring.get("error") or scoring.get("pending"):
                warnings.warn(
                    f"结果层跳过落库 {task.id}：结构分降级/未完成", stacklevel=2)
                return
            want = want_end or _resolve_want_end(task.asof)
            if want != _resolve_want_end(task.asof):
                warnings.warn(
                    f"结果层跳过落库 {task.id}：扫描跨收盘界（{want} → "
                    f"{_resolve_want_end(task.asof)}）", stacklevel=2)
                return
            import store

            key = result_cache_key(task.codes, task.asof, task.window, want)
            conn = store.connect()
            try:
                store.init_screen_result_schema(conn)
                n = store.save_screen_result(
                    conn, key, asof=want,
                    window=task.window, engine_ver=_result_engine_ver(), payload=result)
                store.prune_screen_results(conn, keep=_SCREEN_RESULT_KEEP)
            finally:
                conn.close()
            task._result_cache_key = key
            warnings.warn(f"结果层落库 {task.id} key={key[:12]} {n} bytes", stacklevel=2)
        except Exception as exc:  # noqa: BLE001 - 落库失败不影响本轮任务
            warnings.warn(f"结果层落库失败: {exc}", stacklevel=2)

    def _finish_from_cache(self, task: ScreenTask, result: Dict[str, Any]) -> None:
        """命中结果层：回填结果并直接走 done 收尾（不更新行情/不筛选/不算分）。"""
        t0 = time.time()
        task.phase = "publishing"
        task.result = result
        task.current_code = None
        task.eta_sec = 0
        task.last_update = t0
        try:
            task.hits = len(result.get("hits") or [])
            task.rejected = len(result.get("rejected") or [])
            task.errors = len(result.get("errors") or [])
        except Exception:  # noqa: BLE001
            pass
        sc = result.get("scoring") if isinstance(result.get("scoring"), dict) else {}
        if sc:
            task.scoring_total = int(sc.get("requested") or 0)
            task.scoring_done = int(sc.get("scored") or 0)
        # 回填进度类字段：命中结果层没有真实跑批，若沿用任务初值会出现
        # processed=0/update_done=0 而 hits>0 的自相矛盾展示。
        try:
            task.processed = int(result.get("total") or len(task.codes or []))
            task.update_total = int(result.get("total") or len(task.codes or []))
            task.update_done = task.update_total
            task.update_failed_n = int(result.get("update_failed_n") or 0)
            task.update_hold_n = int(result.get("update_hold_n") or 0)
            task.update_failed_codes = list(result.get("update_failed_codes") or [])
            task.manifest_path = result.get("manifest_path")
            task.phase2_net_calls = int(result.get("phase2_net_calls") or 0)
            task.screen_cache_hits = int(result.get("screen_cache_hits") or 0)
            task.screen_cache_miss = int(result.get("screen_cache_miss") or 0)
            details = result.get("errors") or []
            task.error_details = [
                {"code": d.get("code"), "error": str(d.get("error"))[:160]}
                for d in details[:50] if isinstance(d, dict)
            ]
        except Exception:  # noqa: BLE001
            pass
        task.elapsed_sec = round(time.time() - t0, 1)
        try:
            if self._finalize(task, "done"):
                self._publish_ranking_pool(task)
        except Exception as exc:  # noqa: BLE001
            warnings.warn(f"结果层回填收尾失败({task.id}): {exc}", stacklevel=2)

    def _ensure_watchdog(self) -> None:
        with self._lock:
            if self._watchdog_started:
                return
            self._watchdog_started = True
        threading.Thread(target=self._watchdog_loop, daemon=True, name="screen-watchdog").start()

    def _watchdog_loop(self) -> None:
        while True:
            time.sleep(WATCHDOG_INTERVAL)
            try:
                self._scan_stalls()
            except Exception as exc:  # noqa: BLE001 - 看门狗自身不拖垮服务
                warnings.warn(f"看门狗巡检异常({exc})", stacklevel=2)

    def _scan_stalls(self) -> None:
        """P0-3：running 且 last_update 超过 STALL_THRESHOLD ⇒ error + 写快照 + 熔断 baostock。"""
        global _BS_POISON_UNTIL
        now = time.time()
        with self._lock:
            running = [t for t in self._tasks.values() if t.status == "running"]
        for task in running:
            lu = task.last_update
            if not isinstance(lu, (int, float)) or now - float(lu) <= STALL_THRESHOLD:
                continue
            gap = int(now - float(lu))
            if self._finalize(task, "error", error=f"watchdog: no progress for {gap}s"):
                # M02：与 providers 同款退避（15→30→60→120，成功归零），不再固定 15s
                screener_v792._poison_bs(f"watchdog: no progress for {gap}s")
                _BS_POISON_UNTIL = screener_v792._BS_POISON_UNTIL
                task.cancel_event.set()
                warnings.warn(
                    f"任务 {task.id} 超过 {gap}s 无进度，已置 error 并熔断 baostock 通道", stacklevel=2
                )

    def _recover_stale_running(self) -> List[str]:
        """P0-3：启动时把磁盘快照中残留的 running 批量转 error，避免重启后永远转圈。

        2026-11-21 例外：结构分补算被重启打断（scoring.pending=True 且有 scoring_partial）的任务
        保持 running + phase=scoring，由启动续算线程跑完；标 error 会让前端在续算期间闪一次错误。
        """
        fixed: List[str] = []
        for path in sorted(TASK_DIR.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            # 2026-11-21 异步化：补算被打断（pending=True 且有已算分数）的任务可续算，与状态无关
            result = payload.get("result") or {}
            scoring = result.get("scoring") or {}
            partial = result.get("scoring_partial")
            resumable = bool(scoring.get("pending") and isinstance(partial, dict) and partial)
            if resumable:
                self._resumable_scoring.append(path.stem)
            if payload.get("status") != "running":
                continue
            if resumable:
                # 保持 running：续算线程跑完会翻成 done；last_update 刷新避免 GET 派生 stalled
                payload["phase"] = "scoring"
                payload["error"] = RESUME_SCORING_NOTICE
                payload["last_update"] = time.time()
            else:
                payload["status"] = "error"
                payload["error"] = "stale_running_on_boot"
            payload["eta_sec"] = 0
            try:
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, path)
                if not resumable:
                    fixed.append(path.stem)
            except Exception as exc:  # noqa: BLE001
                warnings.warn(f"启动清理残留任务失败({path.stem}): {exc}", stacklevel=2)
        return fixed

    def _maybe_restart(self, task: ScreenTask) -> None:
        """任务终态后按内存回收策略退出进程，由 scripts/serve.py 重新拉起。

        保护：延迟窗口内若又有新任务进入 pending/running，则放弃本次重启。
        """
        if os.environ.get("CHANLUN_AUTO_RESTART") != "1":
            return
        if task.total < RESTART_MIN_CODES:
            return
        task_id = task.id
        total = task.total

        def _exit_soon() -> None:
            time.sleep(RESTART_DELAY_SEC)
            from chanlun_visual import activity

            rss = activity.rss_mb()
            if rss is None:
                _policy_log(f"任务 {task_id} 结束，RSS 探测失败，跳过重启（避免请求撞空窗）")
                return
            if rss < RESTART_RSS_MB:
                _policy_log(
                    f"任务 {task_id} 结束，RSS {rss:.0f}MB < 阈值 {RESTART_RSS_MB:.0f}MB，跳过重启"
                )
                return
            deadline = time.monotonic() + RESTART_MAX_WAIT_SEC
            while time.monotonic() < deadline:
                with self._lock:
                    busy = any(t.status in ("pending", "running") for t in self._tasks.values())
                if busy:
                    _policy_log(f"任务 {task_id} 结束后已有新任务，跳过本次自动重启")
                    return
                if activity.idle_seconds() >= RESTART_IDLE_SEC:
                    break
                time.sleep(2)
            else:
                _policy_log(
                    f"任务 {task_id} 结束，RSS {rss:.0f}MB，但 {RESTART_MAX_WAIT_SEC:.0f}s 内始终有请求，放弃本次重启"
                )
                return
            # 与 start() 共用同一把锁：置位后新任务会被 RestartingError 拒绝，
            # 消除「检查完空闲 → 又进来一个任务 → 进程退出把它掐掉」的窗口。
            with self._lock:
                busy = any(t.status in ("pending", "running") for t in self._tasks.values())
                if busy:
                    _policy_log(f"任务 {task_id} 结束后已有新任务，跳过本次自动重启")
                    return
                self._restarting = True
            _policy_log(
                f"任务 {task_id}（{total} 票）结束，RSS {rss:.0f}MB、空闲 {activity.idle_seconds():.0f}s，退出进程等待重启"
            )
            try:
                sys.stderr.flush()
            except Exception:  # noqa: BLE001 - 退出路径上不允许抛错
                pass
            os._exit(RESTART_EXIT_CODE)

        threading.Thread(target=_exit_soon, daemon=True, name=f"restart-after-{task_id}").start()

    def _score_result_async(
        self,
        task: ScreenTask,
        on_score_progress: Optional[Any] = None,
        bars_by_code: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """后台线程补算结构分（daemon=False，进程退出前必须跑完）。

        每 50 条把已算分数写进 task.result["scoring_partial"] 并落一次快照，
        进程重启后由 resume_scoring_from_disk 续算剩余键。
        返回 {"ok", "error", "finished", "stats"}；不修改任务终态（由调用方决定）。
        stats 为进程池诊断（workers/chunk/blocks/pool_error/pool_timeout/pool_degraded）。
        """
        from chanlun_visual.ranking import apply_scores

        payload = task.result or {}
        partial = payload.get("scoring_partial")
        if not isinstance(partial, dict):
            partial = {}
        state: Dict[str, Any] = {
            "ok": False,
            "error": None,
            "finished": False,
            "store": None,
            "stats": {},
        }

        def _flush(store: Dict[str, Dict[str, Any]]) -> None:
            state["store"] = store
            payload["scoring_partial"] = store
            if task.status == "running":
                self._write_snapshot(task)

        def _worker() -> None:
            try:
                screener_v792._clear_analyze_cache()
                apply_scores(
                    payload,
                    bars_by_code=bars_by_code,
                    on_score_progress=on_score_progress,
                    partial=partial,
                    on_partial=_flush,
                    cancel_event=task.cancel_event,
                    use_pool=True,
                    stats=state["stats"],
                )
                state["ok"] = True
            except BaseException as exc:  # noqa: BLE001 - 线程内任何异常都要收敛成可落盘的失败态
                state["error"] = "{}: {}".format(type(exc).__name__, exc)
            finally:
                state["finished"] = True
                try:
                    screener_v792._clear_analyze_cache()
                except Exception:  # noqa: BLE001
                    pass

        task.phase = "scoring"
        task.last_update = time.time()
        worker = threading.Thread(
            target=_worker, daemon=False, name=f"score-{task.id}"
        )
        worker.start()
        while worker.is_alive():
            worker.join(0.5)
            if task.status != "running":
                # 看门狗/取消已收敛：不再等待，也别覆盖终态（worker 的进度回调会自行静默）
                break
        if state["store"] is not None:
            payload["scoring_partial"] = state["store"]
        return {
            "ok": bool(state["ok"]),
            "error": state["error"],
            "finished": bool(state["finished"]),
            "stats": dict(state["stats"]),
        }

    def _run(self, task: ScreenTask) -> None:
        task.status = "running"
        # 2026-12-01：board 成分延迟解析。POST 只建任务并秒回，这里再取板块清单
        # （无当日 universe 缓存时会联网数十秒），避免阻塞前端从 setup 跳到 result。
        if not task.codes and task.codes_provider is not None:
            task.phase = "resolving"  # 前端展示「正在获取板块成分」，避免 total=0 时无文案
            try:
                info = task.codes_provider() or {}
                codes = screener_v792.normalize_codes(info.get("codes") or [])
            except Exception as exc:  # noqa: BLE001 - 成分获取失败要落终态而不是静默
                with self._lock:
                    task.status = "error"
                    task.phase = "publishing"
                    task.error = f"板块成分获取失败: {exc}"
                self._write_snapshot(task)
                return
            if not codes:
                with self._lock:
                    task.status = "error"
                    task.phase = "publishing"
                    task.error = "板块无可用标的"
                self._write_snapshot(task)
                return
            with self._lock:
                task.codes = codes
                task.total = len(codes)
                if not task.board_label:
                    task.board_label = info.get("label")
            self._write_snapshot(task)
        # 结果层：当天行情更新后首次计算的结果已固定；同日重复扫描直接读库，不再重算。
        # want_end 在此解析一次并贯穿「读键 / 落库键 / 落库 asof」，与 scan_stream 起跑时
        # 的 min(asof, 最近已收盘交易日) 同源；跨收盘界时落库侧会跳过（见 _save_cached_result）。
        want_end_at_start = _resolve_want_end(task.asof)
        _cached_result = self._load_cached_result(task, want_end_at_start)
        if _cached_result is not None:
            warnings.warn(f"结果层命中 {task.id} → 直接读库（不重算）", stacklevel=2)
            self._finish_from_cache(task, _cached_result)
            return
        task.phase = "updating"  # M06：任务一启动即进入「更新行情」，随后切 screening
        # 2026-11-21：两趟制计时基准。updating = 任务启动 → 首次 phase="screening" 回调，
        # screening = 首次 screening 回调 → scan_stream 迭代结束。
        task.update_total = len(task.codes)
        started = time.time()
        task.last_update = started
        last_tick = [started]
        last_utick = [started]
        hits: List[Dict[str, Any]] = []
        rejected: List[Dict[str, Any]] = []
        # 方案 B：观察集单独收集，绝不进入 hits / resonance / 计数
        observed: List[Dict[str, Any]] = []
        errors: List[Dict[str, str]] = []
        processed_total = 0
        degraded_codes: List[str] = []
        seg1_stats: Dict[str, int] = {}

        def on_progress(info: Dict[str, Any]) -> None:
            if task.status != "running":  # P0-3：已被看门狗/取消置终态，迟到进度不得覆盖
                return
            now = time.time()
            phase = info.get("phase") or "screening"
            task.last_update = now
            task.elapsed_sec = round(now - started, 1)
            if phase == "updating":
                # M06 阶段一：环上只报 update_done/update_total；失败数走单独字段
                task.phase = "updating"
                task.update_total = int(info.get("update_total") or task.update_total or 0)
                task.update_done = int(info.get("update_done") or 0)
                task.update_current = info.get("update_current") or None
                task.update_skipped = bool(info.get("update_skipped"))
                if info.get("covered_trading_day"):
                    task.covered_trading_day = str(info.get("covered_trading_day"))
                if "update_failed_n" in info:
                    task.update_failed_n = int(info.get("update_failed_n") or 0)
                if "update_hold_n" in info:
                    task.update_hold_n = int(info.get("update_hold_n") or 0)
                if info.get("update_failed_codes") is not None:
                    task.update_failed_codes = list(info.get("update_failed_codes") or [])
                if info.get("manifest_path"):
                    task.manifest_path = info.get("manifest_path")
                dur = now - last_utick[0]
                last_utick[0] = now
                if task.update_done > 0:
                    task._update_durations.append(dur)
                remaining = task.update_total - task.update_done
                window = task._update_durations[-ETA_WINDOW:]
                if window and remaining > 0:
                    task.update_eta_sec = int(round(sum(window) / len(window) * remaining))
                else:
                    task.update_eta_sec = 0
                if task.update_done % SNAPSHOT_EVERY == 0:
                    self._write_snapshot(task)
                return
            # M06 阶段二：维持既有 processed/total/eta 口径（失败也计入 processed）
            if task.phase != "screening":
                last_tick[0] = now
            task.phase = "screening"
            task.update_current = None
            task.update_eta_sec = 0
            if "phase2_net_calls" in info:
                task.phase2_net_calls = int(info.get("phase2_net_calls") or 0)
            if "screen_cache_hits" in info:
                task.screen_cache_hits = int(info.get("screen_cache_hits") or 0)
            if "screen_cache_miss" in info:
                task.screen_cache_miss = int(info.get("screen_cache_miss") or 0)
            task._durations.append(now - last_tick[0])
            last_tick[0] = now
            task.processed = info["processed"]
            task.hits = info["hits"]
            task.rejected = info["rejected"]
            task.errors = info["errors"]
            task.current_code = info["code"]
            remaining = task.total - task.processed
            if task._durations and remaining > 0:
                window = task._durations[-ETA_WINDOW:]
                task.eta_sec = int(round(sum(window) / len(window) * remaining))
            else:
                task.eta_sec = 0
            if task.processed % SNAPSHOT_EVERY == 0:
                self._write_snapshot(task)

        # P1-A（2026-11-21）：finalize 的结构分要按 (code,side) 逐条算，期间没有逐票回调。
        # 这里按 2 秒节流刷新 last_update + scoring 进度，避免 processed==total 后看起来卡死。
        scoring_write = [0.0]

        def on_score_progress(done: int, total: int) -> None:
            if task.status != "running":
                return
            now = time.time()
            task.scoring_done = int(done)
            task.scoring_total = int(total)
            task.last_update = now
            task.elapsed_sec = round(now - started, 1)
            if now - scoring_write[0] >= 2.0:
                scoring_write[0] = now
                self._write_snapshot(task)

        cancelled = False
        stream = None
        # 硬要求：结构分补算未完成时不得触发进程重启（否则重启会掐掉后台评分线程）
        scoring_finished = True
        try:
            stream = screener_v792.scan_stream(
                task.codes, task.asof, task.window,
                on_progress=on_progress, cancel_event=task.cancel_event,
            )
            for status, item in stream:
                if task.status != "running":
                    break  # 已由看门狗/force_release 收敛，卡死线程苏醒后立即退场
                if status == "ok":
                    processed_total += 1
                    hits.extend(item["hits"])
                    rejected.extend(item["rejected"])
                    observed.extend(item.get("observed") or [])
                    screener_v792._merge_seg1_stats(seg1_stats, item.get("seg1_stats"))
                    if item.get("cache_degraded"):
                        degraded_codes.append(item["code"])
                elif status == "error":
                    if item["code"] == "*":
                        raise RuntimeError(item["error"])
                    processed_total += 1
                    errors.append({"code": item["code"], "error": item["error"]})
                    if len(task.error_details) < 50:
                        task.error_details.append(
                            {"code": item["code"], "error": str(item["error"])[:160]}
                        )
                    # P1：error 分支同样计数 degraded（analyze 返回 None 时 degrade 信息不能丢）
                    if item.get("cache_degraded"):
                        degraded_codes.append(item["code"])
                elif status == "cancelled":
                    cancelled = True
                    break
            if cancelled:
                task.elapsed_sec = round(time.time() - started, 1)
                task.eta_sec = 0
                self._finalize(task, "cancelled")
            elif task.status == "running":
                # P1-A：选股循环结束后先报「算结构分」，再进入 finalize。
                # 2026-11-21 异步化：ASYNC=1 时快速段只做去重/复制/共振/rank（<1s），结构分后台补算；
                # ASYNC=0 完全走旧同步路径（finalize 内部 apply_to_result），用于线上快速回退。
                task.phase = "screening_done" if SCORING_ASYNC else "scoring"
                task.current_code = None
                task.eta_sec = 0
                task.last_update = time.time()
                if not SCORING_ASYNC:
                    # 旧路径：finalize 前先落一次「算结构分」快照（与改造前逐字节一致）
                    self._write_snapshot(task)
                task.result = screener_v792.finalize_scan_result(
                    task.asof, processed_total, hits, rejected, errors, started,
                    observed=observed, seg1_stats=seg1_stats,
                    bars_by_code=getattr(stream, "bars_by_code", None) or None,
                    on_score_progress=on_score_progress,
                    defer_scoring=SCORING_ASYNC,
                )
                bars_ref = getattr(stream, "bars_by_code", None)
                scoring_finished = True
                if SCORING_ASYNC:
                    # S0 快速返回：hits/sequence 立即可读（结构分占位 None），phase=screening_done
                    fast_scoring = task.result.get("scoring") or {}
                    task.scoring_total = int(fast_scoring.get("requested") or 0)
                    task.scoring_done = 0
                    task.phase = "screening_done"
                    task.elapsed_sec = round(time.time() - started, 1)
                    self._write_snapshot(task)
                    # S1 后台补算：非 daemon 线程，完成后回填分数并按 combined_sort_key 重排
                    if fast_scoring.get("pending"):
                        scoring_finished = False
                        score_res = self._score_result_async(task, on_score_progress, bars_ref)
                        # 只有补算线程真的跑完才允许触发重启（取消/看门狗收敛时 finished=False）
                        scoring_finished = bool(score_res["finished"])
                        if task.status != "running":
                            # 补算期间被取消/看门狗收敛：不再改终态（finally 会补齐落盘与 restart 判断）
                            return
                        if score_res["ok"]:
                            task.result.pop("scoring_partial", None)
                            # 计数器对齐：补算成功即全部键处理完，落盘/前端显示 total/total
                            task.scoring_done = task.scoring_total
                        else:
                            # 补算失败：任务仍落 done，降级为「结构分不可用 + 按数字分排序」
                            try:
                                from chanlun_visual.ranking import mark_scoring_failed
                                partial = task.result.get("scoring_partial") or {}
                                mark_scoring_failed(
                                    task.result, score_res["error"] or "scoring worker failed",
                                    partial_done=len(partial),
                                )
                            except Exception as exc:  # noqa: BLE001 - 降级本身也不能中断收尾
                                task.result["scoring"] = {"available": False, "error": str(exc)}
                # P1-A：结果组装完成后进入落盘/发布阶段（写快照 + 统一池）
                task.phase = "publishing"
                task.last_update = time.time()
                task.elapsed_sec = round(time.time() - started, 1)
                # P5（复核遗留）：与同步 scan() 完全同口径——按代码去重后升序，count = 去重后条数；
                # 字段无条件输出（开关关闭时 0 / []），两条路径任何状态下都逐键相等。
                codes_sorted = sorted(set(degraded_codes))
                task.result["degraded_count"] = len(codes_sorted)
                task.result["degraded_codes"] = codes_sorted
                # M06：阶段一口径落入结果页（失败票已由阶段二跳过，这里只做披露）
                task.result["update_failed_n"] = task.update_failed_n
                task.result["update_hold_n"] = task.update_hold_n
                task.result["update_skipped"] = task.update_skipped
                task.result["update_failed_codes"] = list(task.update_failed_codes)
                task.result["manifest_path"] = task.manifest_path
                task.result["phase2_net_calls"] = task.phase2_net_calls
                task.result["screen_cache_hits"] = task.screen_cache_hits
                task.result["screen_cache_miss"] = task.screen_cache_miss
                task.hits = len(task.result["hits"])
                task.rejected = len(task.result["rejected"])
                task.errors = len(task.result["errors"])
                task.current_code = None
                task.elapsed_sec = round(time.time() - started, 1)
                task.eta_sec = 0
                # 结果层：首次干净完成的结果入库存档，同日同范围重复扫描直接读库（不再重算）
                self._save_cached_result(task, want_end_at_start)
                finalized = self._finalize(task, "done")
                if finalized:
                    self._publish_ranking_pool(task)
                # P0-A 生命周期：结构分算完即释放内存缓存（53MB 级，别被重启前 RSS 白占）
                if bars_ref:
                    bars_ref.clear()
                # 末尾补写一次快照，把 C/D/E 也落进 task.json
                self._write_snapshot(task)
        except Exception as exc:  # noqa: BLE001 - 任务失败不拖垮服务
            self._finalize(task, "error", str(exc))
        finally:
            task.elapsed_sec = round(time.time() - started, 1)
            task.eta_sec = 0
            if task.status not in TERMINAL_STATUSES:  # P0-3：任何路径都必须落盘终态
                self._finalize(task, "error", task.error or "run exited without terminal state")
            bars_ref = getattr(stream, "bars_by_code", None) if stream is not None else None
            if bars_ref:
                bars_ref.clear()
            if scoring_finished:
                self._maybe_restart(task)
            else:
                warnings.warn(
                    f"任务 {task.id} 结构分补算未完成，跳过自动重启（保护后台评分线程）", stacklevel=2
                )

    def _write_snapshot(self, task: ScreenTask) -> None:
        try:
            TASK_DIR.mkdir(parents=True, exist_ok=True)
            path = TASK_DIR / f"{task.id}.json"
            task.snapshot_path = str(path)
            tmp = path.with_name(path.name + ".tmp")
            last_exc = None
            for attempt in range(4):
                try:
                    # P2（2026-11-21）：结果快照实测 31.5MB(indent=2) → 19.1MB(紧凑)，
                    # 序列化 0.63s → 0.36s，写盘与轮询解析同步变快；读侧 json.loads 无差别。
                    # 2026-12-17 P2：干净完成的 result 已存 screen_result，快照只留 result_ref，
                    # 避免 624MB 任务快照重复保存完整结果；读取时按 result_ref 回填。
                    data = task.to_dict()
                    if (task.status == "done" and task._result_cache_key
                            and isinstance(task.result, dict)):
                        data["result"] = None
                        data["result_ref"] = task._result_cache_key
                    tmp.write_text(
                        json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8",
                    )
                    os.replace(tmp, path)
                    break
                except PermissionError as exc:
                    last_exc = exc
                    time.sleep(0.1 * (attempt + 1))
                except OSError as exc:
                    if getattr(exc, "errno", None) == 13:
                        last_exc = exc
                        time.sleep(0.1 * (attempt + 1))
                    else:
                        raise
            else:
                warnings.warn(f"任务快照写入失败({task.id}): {last_exc}", stacklevel=2)
            self._prune_disk()
        except Exception as exc:
            warnings.warn(f"任务快照写入失败({task.id}): {exc}", stacklevel=2)

    def _prune_locked(self) -> None:
        while len(self._order) > KEEP_TASKS:
            oldest = self._order[0]
            task = self._tasks.get(oldest)
            if task is not None and task.status in ("pending", "running"):
                break
            self._order.pop(0)
            self._tasks.pop(oldest, None)

    def _prune_disk(self) -> None:
        files = sorted(TASK_DIR.glob("*.json"))
        for path in files[:-KEEP_TASKS] if len(files) > KEEP_TASKS else []:
            try:
                path.unlink()
            except Exception:
                pass


def resume_scoring_from_disk(task_id: str) -> Optional[Dict[str, Any]]:
    """进程重启后按 task.json 的 scoring_partial 续算剩余结构分（尽力而为，可重复调用）。

    只在 scoring.pending=True 且 scoring_partial 非空时动作；bars_by_code 随进程丢失，
    续算改为读本地快照（与内存 bars 逐字段一致，见验收单）。成功后续算键被清空，
    快照里的 status 若是 stale_running_on_boot 则翻成 done，并重新发布 board 统一池。
    """
    path = TASK_DIR / f"{task_id}.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    result = payload.get("result") or {}
    scoring = result.get("scoring") or {}
    partial = result.get("scoring_partial")
    if not scoring.get("pending") or not isinstance(partial, dict) or not partial:
        return None
    from chanlun_visual.ranking import apply_scores

    # 捕获最终已算分数（partial 原样 + 本次补算），用于把计数器补齐到实际完成数
    final_store: Dict[str, Dict[str, Any]] = {}

    def _capture(store: Dict[str, Dict[str, Any]]) -> None:
        final_store.clear()
        final_store.update(store)

    apply_scores(
        result,
        bars_by_code=None,
        partial=partial,
        reorder=bool(scoring.get("reorder", True)),
        on_partial=_capture,
    )
    result.pop("scoring_partial", None)
    # 缺陷 1（2026-11-21）：续算跑完必须把 scoring_done 同步到 scoring_total。
    # apply_scores 已遍历全部请求键（个别键结构分不可用也算处理完成），
    # 否则前端会永久显示「结构分补算中 229/443」。
    resumed_total = int((result.get("scoring") or {}).get("requested") or 0)
    if resumed_total <= 0:
        resumed_total = int(payload.get("scoring_total") or len(final_store) or 0)
    payload["scoring_total"] = resumed_total
    payload["scoring_done"] = resumed_total
    payload["last_update"] = time.time()
    if payload.get("status") == "running" or (
        payload.get("status") == "error" and payload.get("error") == "stale_running_on_boot"
    ):
        payload["status"] = "done"
        payload["error"] = None
        payload["phase"] = "publishing"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    os.replace(tmp, path)
    if payload.get("scope") == "board":
        try:
            from chanlun_visual.ranking_pool import publish_task
            publish_task(payload)
        except Exception as exc:  # noqa: BLE001 - 展示层失败不改变已续算好的结果
            payload["pool_publish_error"] = str(exc)
            warnings.warn(f"任务 {task_id} 续算后统一池发布失败: {exc}", stacklevel=2)
    return payload


manager = ScreenTaskManager()
