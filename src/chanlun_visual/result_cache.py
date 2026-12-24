"""计算结果缓存：日线数据不变时，同一请求直接复用上次结果。

设计要点
- key 由「参数 + 引擎版本 + 数据指纹」组成，任何一项变化都会换 key；
- 数据指纹取 K 线的 首日/末根日期/末根收盘/根数，足以识别「数据有没有变」，
  又不用把整段 K 线序列化；
- 落盘用 gzip JSON，按 key 前两位分目录，避免单目录文件过多；
- 只缓存成功结果，异常路径不写。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
CACHE_ROOT = ROOT / "data" / "analysis_cache"
ENABLED = os.environ.get("CHANLUN_ANALYSIS_CACHE", "1") != "0"
KEEP_DAYS = int(os.environ.get("CHANLUN_ANALYSIS_CACHE_KEEP_DAYS", "7"))

_logger = logging.getLogger(__name__)

_CACHE_LOG_ON = os.environ.get("CHANLUN_CACHE_LOG", "1") != "0"


def _cache_log(layer: str, key: Any, hit: bool, t0: float,
               symbol: str = "-", timeframe: str = "-") -> None:
    """缓存取数埋点：只记短哈希，不落 key 原文/路径。"""
    if not _CACHE_LOG_ON:
        return
    try:
        short = hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:12]
        _logger.info(
            "cache.lookup layer=%s key=%s hit=%d us=%d sym=%s tf=%s",
            layer, short, 1 if hit else 0,
            int((time.perf_counter() - t0) * 1e6),
            str(symbol or "-"), str(timeframe or "-"),
        )
    except Exception:  # noqa: BLE001 - 埋点不得影响主流程
        pass


_VERSION: Optional[str] = None


def version() -> str:
    """结构层引擎版本：包版本 + 结构相关源码指纹。

    2026-12-01 P0 指纹分层：结构层只认它真正依赖的两处源码——
      - src/chanlun_visual/*.py（engine / signal_tiers / result_cache 等）
      - private_ext/p21_engine/*.py（结构内核 chan_struct 等）
    数字层脚本（screener_v792 / market_scope / screen_tasks / screen_result_cache 等
    位于 private_ext 顶层的文件）不再纳入，否则任何一次选股算法迭代都会把结构层
    分析缓存整体打失效（v7.95p 即如此）。若结构层将来新增对 private_ext 顶层模块的
    依赖，需把对应文件加入下面的白名单。
    """
    global _VERSION
    if _VERSION is not None:
        return _VERSION
    try:
        from . import __version__

        parts = [str(__version__)]
    except Exception:  # noqa: BLE001
        parts = ["unknown"]
    files = []
    for folder, glob_pat in (
        (ROOT / "private_ext" / "p21_engine", "*.py"),
        (ROOT / "src" / "chanlun_visual", "*.py"),
    ):
        try:
            files.extend(sorted(folder.glob(glob_pat)))
        except OSError:
            continue
    for path in files:
        try:
            # 2026-12-12 改内容哈希：mtime+size 会被编辑器、构建工具、复制粘贴无意义地改写，
            # 一 touch 就整批结构分缓存失效；内容不变时哈希稳定，缓存可跨重启复用。
            digest = hashlib.sha1(path.read_bytes()).hexdigest()[:16]
            parts.append(f"{path.name}:{digest}")
        except OSError:
            continue
    _VERSION = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return _VERSION


# 结构分（含父级装配）真正依赖的文件白名单：只有这些文件内容变化才换结构分缓存键。
# 发版号、前端、ranking / result_cache / screen_tasks 等无关改动一律不影响结构分缓存；
# 结构分新增依赖时必须把文件加进来，否则改了算法却复用旧分会出错。
_STRUCTURE_FILES = (
    ("src/chanlun_visual", "structure_score.py"),
    ("src/chanlun_visual", "structure_parent.py"),
    ("src/chanlun_visual", "engine.py"),
    ("src/chanlun_visual", "signal_tiers.py"),
    ("private_ext/p21_engine", "chan_segseg.py"),
    ("private_ext/p21_engine", "chan_struct.py"),
    ("private_ext/p21_engine", "bs_points.py"),
    ("private_ext/p21_engine", "fml_segshadow.py"),
)
# 目录级白名单：chan.py vendor 树整体参与（逐个文件散列）
_STRUCTURE_DIRS = (("private_ext/p21_engine", "_vendor_chan"),)

_STRUCTURE_VERSION: Optional[str] = None


def structure_version() -> str:
    """结构分口径指纹：只散列结构分真正依赖的文件（白名单），进程内记忆化。

    2026-12-13：结构分缓存键原先用 version()（全目录内容哈希 + __version__），
    任何发版或无关 .py 改动都会让全市场结构分缓存失效，补算被迫全量重跑。
    结构层改用本函数后，只有结构分算法本身变化才冷算。
    """
    global _STRUCTURE_VERSION
    if _STRUCTURE_VERSION is not None:
        return _STRUCTURE_VERSION
    parts: List[str] = []
    for folder, name in _STRUCTURE_FILES:
        path = ROOT / folder / name
        try:
            digest = hashlib.sha1(path.read_bytes()).hexdigest()[:16]
        except OSError:
            digest = "missing"
        parts.append("{}:{}".format(name, digest))
    for folder, dirname in _STRUCTURE_DIRS:
        base = ROOT / folder / dirname
        try:
            files = sorted(base.rglob("*.py"))
        except OSError:
            files = []
        for path in files:
            try:
                digest = hashlib.sha1(path.read_bytes()).hexdigest()[:16]
            except OSError:
                continue
            parts.append("{}:{}".format(path.relative_to(base).as_posix(), digest))
    _STRUCTURE_VERSION = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return _STRUCTURE_VERSION


def bars_fingerprint(bars: Any) -> str:
    """K 线数据指纹：根数 + 首日 + 末根日期/收盘/最高/最低。"""
    try:
        if not bars:
            return "empty"
        first, last = bars[0], bars[-1]
        head = str(first.get("date") or first.get("d") or first.get("time") or "")
        tail = str(last.get("date") or last.get("d") or last.get("time") or "")

        def _px(name: str) -> str:
            # 兼容 close/high/low 与 c/h/l 两种字段名：
            # 取不到时若直接 str(None) 会让所有票的末根指纹同形，失去区分度。
            value = last.get(name)
            if value is None:
                value = last.get(name[0])
            return "-" if value is None else str(value)

        raw = "|".join(
            [str(len(bars)), head, tail, _px("close"), _px("high"), _px("low")]
        )
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return "unknown"


def make_key(**parts: Any) -> str:
    """构造缓存键（P2 规范：结构层必须组件 + 全局指纹双保险）。

    结构层调用需显式传 engine_ver / asof / bars_fp / code / tf：
    - engine_ver：结构层语义版本（算法口径常量），防「同 mtime 不同逻辑」；
    - asof：末根 K 线日期；
    - bars_fp：bars 指纹（仅取前 12 位进键）；
    - code / tf：标的与周期。
    可选 fingerprint：覆盖键里的「v」指纹后缀；结构层传 structure_version()，
    不传则用全局 version()（数字层缓存沿用旧口径）。
    缺任一必需组件即 raise ValueError（验收项 3：缺一即测试红）。

    旧式调用（resonance.py / p21 等纯数字层，P2 不改调用点）不传 engine_ver+asof，
    自动回退旧格式（json+sha1），保持向后兼容、不破坏现有缓存。
    """
    if "engine_ver" in parts:
        required = ("engine_ver", "asof", "bars_fp", "code", "tf")
        missing = [name for name in required if not parts.get(name)]
        if missing:
            raise ValueError("make_key 缺必需组件: " + ", ".join(missing))
        # 指纹后缀：默认全局 version()（数字层缓存沿用），结构层显式传 structure_version()，
        # 这样结构分缓存不再被发版号与无关源码改动拖累。
        fingerprint = str(parts.pop("fingerprint", "") or version())
        normalized = {
            "engine_ver": parts["engine_ver"],
            "asof": str(parts["asof"]),
            "bars_fp": str(parts["bars_fp"])[:12],
            "code": str(parts["code"]),
            "tf": str(parts["tf"]),
            "v": fingerprint,
        }
        # 额外组件（kind / profile / side / years / source 等）继续参与区分，不丢失
        extra = {k: v for k, v in parts.items() if k not in required}
        raw = json.dumps({**extra, **normalized}, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
    # 旧式兼容分支：纯数字层等未按新规范传入的调用点
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _path(key: str) -> Path:
    return CACHE_ROOT / key[:2] / f"{key}.json.gz"


# ---- 2026-12-14：结构层结果缓存入库（market.db analysis_result 表） ----
# CHANLUN_RESULT_CACHE_BACKEND：
#   "db" （默认）读库优先（未命中回退旧文件 data/analysis_cache）；写库。
#   "file"       完全旧行为（只读写文件），一键回滚。
# 库不可用时自动退回文件兜底，绝不抛异常进主流程。
_BACKEND = os.environ.get("CHANLUN_RESULT_CACHE_BACKEND", "db").strip().lower() or "db"
_DB_LOCK = threading.Lock()
_DB_STATE: Any = None   # None=未建；False=不可用；否则=sqlite 连接
_DB_PRUNE_INTERVAL = 3600
_last_db_prune = 0.0
# 建连失败不永久关闭：market.db 短暂被扫描写锁占用时若把 _DB_STATE 钉死 False，
# 整个进程此后都不再写库且无告警。改为冷却 _DB_RETRY_SEC 后重试。
_DB_RETRY_SEC = 60.0
_DB_FAILED_AT = 0.0


def _db():
    """进程内复用的结果缓存库连接；不可用返回 None（调用方回退文件/重算）。"""
    global _DB_STATE, _DB_FAILED_AT
    if _DB_STATE is None:
        with _DB_LOCK:
            if _DB_STATE is None:
                try:
                    from private_ext import store as _store

                    conn = _store.connect()
                    _store.init_analysis_result_schema(conn)
                    _DB_STATE = conn
                except Exception:  # noqa: BLE001 - 库不可用降级
                    _DB_STATE = False
                    _DB_FAILED_AT = time.time()
    elif _DB_STATE is False and time.time() - _DB_FAILED_AT >= _DB_RETRY_SEC:
        with _DB_LOCK:
            if _DB_STATE is False and time.time() - _DB_FAILED_AT >= _DB_RETRY_SEC:
                _DB_STATE = None  # 交给下一轮重建
        return _db()
    return _DB_STATE or None


def _maybe_prune_db() -> None:
    """结果缓存表按条数保留最近 keep 条（每小时最多跑一次）。"""
    global _last_db_prune
    now = time.time()
    if now - _last_db_prune < _DB_PRUNE_INTERVAL:
        return
    _last_db_prune = now
    try:
        from private_ext import store as _store

        conn = _db()
        if conn is None:
            return
        with _DB_LOCK:
            _store.prune_analysis_results(conn)
    except Exception:  # noqa: BLE001 - 清理失败不影响读写
        pass


def _load_file(key: str) -> Optional[Dict[str, Any]]:
    path = _path(key)
    if not path.exists():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception:  # noqa: BLE001 - 缓存坏了就当没命中
        return None
    if not isinstance(payload, dict):
        return None
    # 校验归属：文件被挪动/覆盖但内容仍是合法 JSON 时不能当命中；
    # 旧格式缓存没有 _key，按未命中处理，重算一次即可。
    if payload.pop("_key", None) != key:
        return None
    return payload


def _save_file(key: str, payload: Dict[str, Any]) -> None:
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    body = dict(payload)
    body["_key"] = key  # 落盘时记录归属，读取时校验
    with gzip.open(tmp, "wt", encoding="utf-8") as handle:
        json.dump(body, handle, ensure_ascii=False)
    tmp.replace(path)
    _prune()


def load(key: str) -> Optional[Dict[str, Any]]:
    if not ENABLED:
        return None
    if _BACKEND != "file":
        _t_rc = time.perf_counter()
        try:
            from private_ext import store as _store

            conn = _db()
            if conn is not None:
                with _DB_LOCK:
                    doc = _store.load_analysis_result(conn, key)
                if isinstance(doc, dict):
                    from .analysis_payload import restore_analysis_payload

                    doc = restore_analysis_payload(doc)
                    if isinstance(doc, dict):
                        _cache_log("rc_db", key, True, _t_rc)
                        return doc
        except Exception:  # noqa: BLE001 - 读库失败回退文件/重算
            pass
        _cache_log("rc_db", key, False, _t_rc)
    _t_file = time.perf_counter()
    doc_file = _load_file(key)
    _cache_log("rc_file", key, doc_file is not None, _t_file)
    return doc_file


def result_meta(payload: Any, kind: str = "") -> Dict[str, str]:
    """从结果载荷提取写库元数据列：kind / code / tf / asof / engine_ver。

    不同结果形态字段位置不同，写库前统一在这里归类，避免 analysis_result 行
    kind/code/asof 全空（2026-12-14：级别共振行落成了匿名行，按 kind/code 查不到）：
    - analyze：meta.schema_version=chanlun.analysis.v1，meta.symbol / meta.as_of；
    - resonance：meta.symbol / meta.profile，as_of 在 levels.trade.as_of；
    - structure（结构分）：顶层 symbol / timeframe / as_of。
    """
    if not isinstance(payload, dict):
        return {"kind": str(kind or ""), "code": "", "tf": "", "asof": "", "engine_ver": ""}
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    out_kind = str(kind or "")
    if not out_kind:
        schema = str(meta.get("schema_version") or "")
        if schema == "chanlun.resonance.v1":
            out_kind = "resonance"
        elif schema == "chanlun.analysis.v1":
            out_kind = "analyze"
        elif "components" in payload and "score" in payload:
            out_kind = "structure"
    code = payload.get("symbol") or payload.get("code") or meta.get("symbol") or meta.get("code") or ""
    tf = payload.get("timeframe") or payload.get("tf") or meta.get("timeframe") or meta.get("profile") or ""
    asof = meta.get("as_of") or payload.get("as_of") or payload.get("asof") or ""
    if not asof:
        levels = payload.get("levels")
        if isinstance(levels, dict):
            trade = levels.get("trade")
            if isinstance(trade, dict) and trade.get("as_of"):
                asof = trade.get("as_of")
    ver = meta.get("version") or payload.get("version") or meta.get("engine_version") or ""
    return {
        "kind": out_kind,
        "code": str(code),
        "tf": str(tf),
        "asof": str(asof),
        "engine_ver": str(ver),
    }


def save(key: str, payload: Dict[str, Any], kind: str = "") -> None:
    if not ENABLED:
        return
    if _BACKEND != "file":
        try:
            from private_ext import store as _store

            conn = _db()
            if conn is not None:
                info = result_meta(payload, kind)
                from .analysis_payload import compact_analysis_payload

                stored = compact_analysis_payload(payload)
                with _DB_LOCK:
                    _store.save_analysis_result(
                        conn, key, stored,
                        kind=info["kind"], code=info["code"], tf=info["tf"],
                        asof=info["asof"], engine_ver=info["engine_ver"])
                _maybe_prune_db()
                return
        except Exception:  # noqa: BLE001 - 写库失败不影响主流程
            pass
        # 库不可用 → 写文件兜底（与旧行为一致）
    try:
        _save_file(key, payload)
    except Exception:  # noqa: BLE001 - 写缓存失败不影响主流程
        pass


_last_prune = 0.0
# 清理只是磁盘卫生，不必频繁：10 分钟一次会让每个进程的首批写入反复全量扫盘
# （实测 2.4 万文件 pathlib 全扫 ≈12s，直接拖慢当次结构分补算）。放宽到 6 小时。
_PRUNE_INTERVAL = 6 * 3600


def _prune() -> None:
    """按文件年龄清理，最多每 _PRUNE_INTERVAL 跑一次。"""
    global _last_prune
    now = time.time()
    if now - _last_prune < _PRUNE_INTERVAL:
        return
    _last_prune = now
    if not CACHE_ROOT.exists():
        return
    cutoff = now - KEEP_DAYS * 86400
    # os.scandir 递归：DirEntry.stat() 在 Windows 上命中目录项缓存，
    # 比 pathlib.rglob + Path.stat 逐文件解析路径快一个量级。
    stack = [str(CACHE_ROOT)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                            continue
                        if not entry.name.endswith(".json.gz"):
                            continue
                        if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                            os.unlink(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
