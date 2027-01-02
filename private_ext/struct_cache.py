# -*- coding: utf-8 -*-
"""P2 跨日结构缓存（2026-12-10）。

每票一个文件 data/struct_cache/<engine_ver>/<prefix>_<code>.json。
缓存 build_bundle 产出（pens / seg_daily / seg_weekly / seg_primary / segseg_primary / ...），
**不含 rows（事实源每次都从 screen_cache 取）**。

命中判定（两道门）：
  1. fp 命中：`(rows_count, first_d, last_d, tail10_hash)` 完全一致
  2. pens 端点序列 100% 一致（纯函数、零改写、快 ~0.1ms/票）
  两道全过 → 命中，直接返回缓存 bundle（仅 rows/asof 替换最新值）
  任一道不通过 → miss，fallback 全量重算

写入：build_bundle 成功返回后覆盖写；原子写（tmp + replace）。

异常安全：任何异常都 fallback 全量重算，结果不允许因缓存而变化。
开关：CHANLUN_STRUCT_CACHE=0 回滚（默认开）。

回滚：改环境变量为 0，或直接删 data/struct_cache 目录即可。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ---- 路径 ----
DATA_ROOT = Path(
    os.environ.get(
        "CHANLUN_DATA_DIR",
        Path(__file__).resolve().parents[1] / "data",
    )
)
# 默认写到 data/struct_cache/<engine_ver>/；sandbox 限制时用 CHANLUN_STRUCT_CACHE_DIR 覆盖
# （parity 测试用 workspace 根，正式部署放开 sandbox 后改回 data/ 下）
_DEFAULT = DATA_ROOT / "struct_cache"
_EXPLICIT = os.environ.get("CHANLUN_STRUCT_CACHE_DIR", "").strip()
STRUCT_CACHE_ROOT = Path(_EXPLICIT) if _EXPLICIT else _DEFAULT
# 2026-12-17 P1：默认落库 market.db 的 struct_bundle 表；设 file 可回滚旧文件缓存。
STRUCT_CACHE_BACKEND = os.environ.get("CHANLUN_STRUCT_CACHE_BACKEND", "db").strip() or "db"
DB_PATH = DATA_ROOT / "market.db"
_DB_CONN: Any = None
_DB_LOCK = threading.Lock()
# 2026-12-17 批量提交：db 模式写入先攒内存，满 _PENDING_MAX 条或显式 flush_pending() 时一次事务提交。
# 逐票 commit 在 DELETE journal 下每票一次落盘；多 worker 并发写还会互抢写锁。
_PENDING_LOCK = threading.Lock()
_PENDING: Dict[str, Tuple[Dict[str, Any], str]] = {}
_PENDING_MAX = max(1, int(os.environ.get("CHANLUN_STRUCT_CACHE_BATCH", "256") or "256"))

# bundle 版本号（与 screener_v792.POOL_CACHE_VERSION 联动；变更时同步升版让全量失效）
# v7.97t：BSP 第三层/线段级中枢改为消费 5.7 原始 K 边界 + 补尾 + 前缀补段后的最终走势对象
#         （与 trends 同源，消除两套走势口径），同步升 bundle34 / v7.97t 让旧结构缓存整体失效。
# v7.97s：结构层原生 chan.py 升级交易师 73e 口径（chanpy-73e：笔/线段/走势全链路重建），
#         同步升 bundle33 / v7.97s 让旧结构缓存整体失效。
# v7.97r：A链趋势判定改 [vol_lo,vol_hi]，_amorph 命中变化，同步升 bundle32 / v7.97r 让旧结构缓存整体失效。
# v7.97q：segseg 9.5 整窗口极值重扫 + 三线段门槛 len(segs)<3，
#         pens / seg / segseg / 父层池缓存内容变化，同步升 bundle31 / v7.97q 让旧结构缓存整体失效。
STRUCT_CACHE_BUNDLE_VERSION = "bundle34"
# 引擎版本（与 screener_v792.ENGINE_VERSION 联动；口径变更时升版）
STRUCT_CACHE_ENGINE_VERSION = "v7.97t"

# build_bundle 中可缓存的产物键（不含 rows / asof —— 这俩每次从事实源取）
CACHEABLE_KEYS = [
    "pens",
    "seg_daily",
    "seg_weekly",
    "pens_weekly",
    "fact",
    "segseg_daily",
    "seg_lv_daily",
    "seg_primary",
    "segseg_primary",
]

# 缓存命中率/失败统计（进程内，不持久化）
_HIT = 0
_MISS = 0
_FAIL = 0
_HIT_PREFIX = 0      # 跨日前缀命中（2026-12-14 P2 新增）
_MISS_PREFIX = 0
_LAST_STATS_RESET = time.time()


def enable() -> bool:
    """运行时查询开关。默认开，显式设 0 才回滚全量重算。"""
    return os.environ.get("CHANLUN_STRUCT_CACHE", "1").strip() != "0"


def _cache_dir() -> Path:
    return STRUCT_CACHE_ROOT / STRUCT_CACHE_ENGINE_VERSION


def _valid_code(code: str) -> bool:
    m = re.match(r"^([a-z]{2})\.(\d{6})$", str(code))
    return bool(m and m.group(1) in ("sh", "sz", "bj"))


def _cache_path(code: str) -> Optional[Path]:
    """symbol 'sh.600000' → data/struct_cache/v7.96p/sh_600000.json"""
    m = re.match(r"^([a-z]{2})\.(\d{6})$", code)
    if not m or m.group(1) not in ("sh", "sz", "bj"):
        return None
    return _cache_dir() / f"{m.group(1)}_{m.group(2)}.json"


def _db_conn():
    global _DB_CONN
    if STRUCT_CACHE_BACKEND == "file":
        return None
    if _DB_CONN is None:
        try:
            import store as _store
            conn = _store.connect(DB_PATH)
            _store.init_struct_bundle_schema(conn)
            _DB_CONN = conn
        except Exception:
            _DB_CONN = False
    return _DB_CONN or None


def _db_load_payload(code: str) -> Optional[Dict[str, Any]]:
    conn = _db_conn()
    if conn is None:
        return None
    try:
        import store as _store
        with _DB_LOCK:
            return _store.load_struct_bundle(conn, STRUCT_CACHE_ENGINE_VERSION, code)
    except Exception:
        return None


def _flush_pending_locked() -> int:
    """把待写缓冲一次事务提交（调用方需持有 _PENDING_LOCK）。返回提交条数。"""
    if not _PENDING:
        return 0
    batch = dict(_PENDING)
    _PENDING.clear()
    conn = _db_conn()
    if conn is None:
        return 0
    try:
        import store as _store
        with _DB_LOCK:
            for code, (payload, updated_at) in batch.items():
                _store.save_struct_bundle(
                    conn, STRUCT_CACHE_ENGINE_VERSION, code, payload,
                    updated_at=updated_at, commit=False,
                )
            conn.commit()
        return len(batch)
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return 0


def flush_pending() -> int:
    """把内存缓冲里的 struct_bundle 写入一次性落库；worker 收尾/单进程扫描收尾时调用。"""
    if STRUCT_CACHE_BACKEND == "file":
        return 0
    try:
        with _PENDING_LOCK:
            return _flush_pending_locked()
    except Exception:
        return 0


def _db_save_payload(code: str, payload: Dict[str, Any]) -> bool:
    conn = _db_conn()
    if conn is None:
        return False
    try:
        with _PENDING_LOCK:
            _PENDING[str(code)] = (payload, str(payload.get("written_at") or ""))
            if len(_PENDING) >= _PENDING_MAX:
                _flush_pending_locked()
        return True
    except Exception:
        return False


def _load_payload(code: str) -> Optional[Dict[str, Any]]:
    """db 模式读库，缺失时只读回退旧文件；file 模式直接读文件。"""
    if not _valid_code(code):
        return None
    if STRUCT_CACHE_BACKEND != "file":
        payload = _db_load_payload(code)
        if payload is not None:
            return payload
    path = _cache_path(code)
    if path is None or not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


# ---- fp ----
def compute_fp(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """行指纹：(rows_count, first_d, last_d, tail10_hash)。"""
    if not rows:
        return {"rows": 0, "first_d": "", "last_d": "", "tail10_hash": ""}
    n = len(rows)
    first_d = str(rows[0].get("d", ""))[:10]
    last_d = str(rows[-1].get("d", ""))[:10]
    tail = rows[-10:] if n >= 10 else rows
    h = hashlib.sha256()
    for r in tail:
        h.update(str(r.get("d", ""))[:10].encode())
        h.update(f"{float(r.get('o') or 0):.6f}".encode())
        h.update(f"{float(r.get('h') or 0):.6f}".encode())
        h.update(f"{float(r.get('l') or 0):.6f}".encode())
        h.update(f"{float(r.get('c') or 0):.6f}".encode())
    return {"rows": n, "first_d": first_d, "last_d": last_d, "tail10_hash": h.hexdigest()}


def fp_equal(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    return (a.get("rows") == b.get("rows")
            and a.get("first_d") == b.get("first_d")
            and a.get("last_d") == b.get("last_d")
            and a.get("tail10_hash") == b.get("tail10_hash"))


# ---- 读写 ----
def _atomic_write(path: Path, obj: Dict[str, Any]) -> None:
    """原子写：.tmp 后缀 → replace。避免 tempfile.mkstemp 在受限目录被 sandbox 拒绝。"""
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        tmp_path.write_text(
            json.dumps(obj, ensure_ascii=False, default=str), encoding="utf-8"
        )
        os.replace(str(tmp_path), str(path))
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def write_bundle_cache(code: str, bundle: Dict[str, Any], fp: Dict[str, Any]) -> None:
    """同步覆盖写缓存（db 模式写 struct_bundle，file 模式写旧文件）。异常静默忽略。"""
    try:
        if not _valid_code(code):
            return
        payload: Dict[str, Any] = {
            "version": STRUCT_CACHE_ENGINE_VERSION,
            "bundle_version": STRUCT_CACHE_BUNDLE_VERSION,
            "written_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "fp": fp,
        }
        for key in CACHEABLE_KEYS:
            payload[key] = bundle.get(key)
        if STRUCT_CACHE_BACKEND != "file":
            _db_save_payload(code, payload)
            return
        path = _cache_path(code)
        if path is not None:
            _atomic_write(path, payload)
    except Exception:
        pass  # 任何异常静默忽略，不影响 build_bundle 主流程


def _canonical_pens(p) -> List[List[Any]]:
    """pens 端点列表 → 纯 list-of-lists（消除 tuple/list / datetime/str 序列化差异）。"""
    return json.loads(json.dumps(list(p), default=str))


def try_read_bundle_cache(
    code: str, rows: List[Dict[str, Any]], pens: List[Any]
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """尝试命中缓存。返回 (hit, bundle_with_latest_rows)。

    两道门：fp 命中 → pens 端点序列 100% 一致。
    任一异常直接 (False, None)，让调用方 fallback 全量重算。
    pens 是**新计算的**（build_bundle 入口前已经算了），用于和缓存里的 pens 比。
    """
    global _HIT, _MISS, _FAIL
    try:
        payload = _load_payload(code)
        if payload is None:
            _MISS += 1; return False, None
        # 版本校验
        if payload.get("version") != STRUCT_CACHE_ENGINE_VERSION \
                or payload.get("bundle_version") != STRUCT_CACHE_BUNDLE_VERSION:
            _MISS += 1; return False, None
        # fp 校验
        new_fp = compute_fp(rows)
        if not fp_equal(payload.get("fp") or {}, new_fp):
            _MISS += 1; return False, None
        # pens 端点序列校验（第二道门，纯函数零改写保障）
        cached_pens = payload.get("pens") or []
        if _canonical_pens(cached_pens) != _canonical_pens(pens):
            _MISS += 1; return False, None
        # 命中！组装 bundle（用最新的 rows / asof）
        hit_bundle: Dict[str, Any] = {"rows": rows, "asof": None}
        for key in CACHEABLE_KEYS:
            hit_bundle[key] = payload.get(key)
        _HIT += 1
        return True, hit_bundle
    except Exception:
        _FAIL += 1
        return False, None


def try_read_prefix_bundle(
    code: str, rows: List[Dict[str, Any]], pens: List[Any]
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """跨日前缀命中（2026-12-14）：缓存产物仍是新数据的稳定前缀时复用整包。

    背景：原命中门要求 rows_count/last_d 完全一致，新交易日必然 miss → 每天全量重算。
    实测（10 票，2026-12-14）：只要「缓存 pens 是新 pens 的严格前缀」，则
    pens/seg_daily/seg_weekly/pens_weekly/fact/segseg_daily/seg_lv_daily/
    seg_primary/segseg_primary 九键 100% 相同（8/8 命中票全等）；pens 尾部改写时
    seg 系全变（此时不得复用，走全量）。

    三道门：
      1. 缓存的 bar 段确为当前 rows 的前缀（first_d 相同 + 第 rows-1 根日期 == 缓存 last_d）
      2. cached_pens 长度 <= 新 pens 且逐项全等（严格前缀）
      3. 版本一致
    任一异常/不满足 → (False, None)，调用方 fallback 全量。
    """
    global _HIT_PREFIX, _MISS_PREFIX, _FAIL
    try:
        payload = _load_payload(code)
        if payload is None:
            _MISS_PREFIX += 1; return False, None
        if payload.get("version") != STRUCT_CACHE_ENGINE_VERSION \
                or payload.get("bundle_version") != STRUCT_CACHE_BUNDLE_VERSION:
            _MISS_PREFIX += 1; return False, None
        old_fp = payload.get("fp") or {}
        old_n = int(old_fp.get("rows") or 0)
        # 只处理「缓存更短」的情形；等长/更长交给精确命中或全量
        if old_n <= 0 or old_n >= len(rows):
            _MISS_PREFIX += 1; return False, None
        if old_fp.get("first_d") != str(rows[0].get("d", ""))[:10]:
            _MISS_PREFIX += 1; return False, None
        # 前缀闸：缓存的最后一根 = 当前第 old_n-1 根
        if str(rows[old_n - 1].get("d", ""))[:10] != old_fp.get("last_d"):
            _MISS_PREFIX += 1; return False, None
        cached_pens = _canonical_pens(payload.get("pens") or [])
        if not cached_pens or len(cached_pens) > len(pens):
            _MISS_PREFIX += 1; return False, None
        if cached_pens != _canonical_pens(pens[:len(cached_pens)]):
            _MISS_PREFIX += 1; return False, None
        hit_bundle: Dict[str, Any] = {"rows": rows, "asof": None}
        for key in CACHEABLE_KEYS:
            hit_bundle[key] = payload.get(key)
        _HIT_PREFIX += 1
        return True, hit_bundle
    except Exception:
        _FAIL += 1
        return False, None


def reset_stats() -> None:
    global _HIT, _MISS, _FAIL, _HIT_PREFIX, _MISS_PREFIX, _LAST_STATS_RESET
    _HIT = _MISS = _FAIL = 0
    _HIT_PREFIX = _MISS_PREFIX = 0
    _LAST_STATS_RESET = time.time()


def stats() -> Dict[str, Any]:
    total = _HIT + _MISS + _FAIL
    prefix_total = _HIT_PREFIX + _MISS_PREFIX
    return {
        "hit": _HIT,
        "miss": _MISS,
        "fail": _FAIL,
        "total": total,
        "hit_rate": (_HIT / total) if total > 0 else 0.0,
        "hit_prefix": _HIT_PREFIX,
        "miss_prefix": _MISS_PREFIX,
        "prefix_total": prefix_total,
        "prefix_hit_rate": (_HIT_PREFIX / prefix_total) if prefix_total > 0 else 0.0,
        "reset_at": _LAST_STATS_RESET,
    }


# 进程退出兜底：把残留缓冲提交，避免 worker 异常退出时丢写（正常路径已显式 flush）
import atexit as _atexit

_atexit.register(flush_pending)
