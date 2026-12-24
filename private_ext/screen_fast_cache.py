# -*- coding: utf-8 -*-
"""④b screening 整票结果快速缓存（2026-11-28；2026-12-17 落库）。

问题：④ 缓存（screen_result_cache）的 key 依赖 rows 指纹，必须先 `json.loads`
完整快照（沪市约 500KB/票）才能判断命中，于是 1600 只票每轮仍要读 ~500MB JSON。

本层把 key 改为「快照文件 size + mtime_ns + 结算日 + 窗口 + 引擎版本」，
在**读取快照之前**即可判定命中，命中时直接复用整票最终事件
（code / hits / rejected / observed / seg1_stats），完全不打开快照文件。

2026-12-17 落库：原 data/screen_fast_cache 的 3.4 万个小文件改为
market.db 的 screen_fast_result 表（fast_key 主键 + zlib JSON BLOB），
读路径不变，写路径走后台批量提交；保留 KEEP_DAYS=3。

失效保证：
- 快照被写入/修订 → size 或 mtime 变化 → key 变化 → 自动 miss；
- 引擎源码变更 → 版本指纹（复用 screen_result_cache.version()）变化 → 全量失效；
- 结算日/窗口/规则配置变化 → 参与 key；
- 保留 KEEP_DAYS=3（同日语义，次日自然失效）。

开关：`CHANLUN_SCREEN_FAST_CACHE`，默认 "1"，"0" 关闭（回退到逐票读快照）。
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import queue
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("CHANLUN_DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "market.db"
ENABLED = os.environ.get("CHANLUN_SCREEN_FAST_CACHE", "1") != "0"
KEEP_DAYS = 3
_PRUNE_INTERVAL = 6 * 3600

_SCHEMA_READY = False
_SCHEMA_LOCK = threading.Lock()
_READ_LOCAL = threading.local()
_WRITE_Q: "queue.Queue" = queue.Queue()
_WRITER_STARTED = False
_WRITER_LOCK = threading.Lock()
_PENDING = 0
_PENDING_COND = threading.Condition()
_last_prune = 0.0


def enabled() -> bool:
    return ENABLED


def _store():
    import store
    return store


def _now_iso() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    global _SCHEMA_READY
    if not _SCHEMA_READY:
        with _SCHEMA_LOCK:
            if not _SCHEMA_READY:
                _store().init_screen_fast_schema(conn)
                _SCHEMA_READY = True


def init_db() -> None:
    """初始化 screen_fast_result 表（迁移/启动预热可调用）。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = _store().connect(DB_PATH)
    try:
        _ensure_schema(conn)
    finally:
        conn.close()


def _reader():
    conn = getattr(_READ_LOCAL, "conn", None)
    if conn is not None:
        return conn
    if not DB_PATH.exists():
        return None
    try:
        conn = _store().connect(DB_PATH, read_only=True)
    except Exception:  # noqa: BLE001
        return None
    _READ_LOCAL.conn = conn
    return conn


def _engine_version() -> str:
    """复用 ④ 层的引擎指纹（ENGINE_VERSION + private_ext 源码 mtime/size）。"""
    try:
        import screen_result_cache as _src
        return _src.version()
    except Exception:  # noqa: BLE001
        return "unknown"


def make_key(
    code: str,
    want_end: str,
    window: int,
    size: int,
    mtime_ns: int,
    config: str = "",
) -> str:
    """key = sha1(code + 结算日 + 窗口 + 快照size/mtime + 引擎版本 + 规则配置)[:20]。"""
    parts = {
        "kind": "screen_fast",
        "code": str(code),
        "want_end": str(want_end),
        "window": int(window),
        "size": int(size),
        "mtime_ns": int(mtime_ns),
        "version": _engine_version(),
        "config": str(config),
    }
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib_sha1(raw)


def hashlib_sha1(raw: str) -> str:
    import hashlib
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def load(key: str) -> Optional[Dict[str, Any]]:
    if not ENABLED:
        return None
    try:
        conn = _reader()
        if conn is None:
            return None
        row = conn.execute(
            "SELECT payload FROM screen_fast_result WHERE fast_key=?",
            (str(key),)).fetchone()
    except Exception:  # noqa: BLE001 - 表未建/坏缓存按未命中
        return None
    if row is None:
        return None
    try:
        payload = json.loads(zlib.decompress(row["payload"]).decode("utf-8"))
    except Exception:  # noqa: BLE001 - 坏缓存按未命中
        return None
    if not isinstance(payload, dict) or payload.pop("_key", None) != key:
        return None
    return payload


def _inc_pending() -> None:
    global _PENDING
    with _PENDING_COND:
        _PENDING += 1


def _dec_pending() -> None:
    global _PENDING
    with _PENDING_COND:
        _PENDING = max(0, _PENDING - 1)
        if _PENDING == 0:
            _PENDING_COND.notify_all()


def _start_writer() -> None:
    global _WRITER_STARTED
    if _WRITER_STARTED:
        return
    with _WRITER_LOCK:
        if _WRITER_STARTED:
            return
        t = threading.Thread(target=_writer_loop, name="screen-fast-cache-writer", daemon=True)
        t.start()
        _WRITER_STARTED = True


def _maybe_prune(conn: sqlite3.Connection) -> None:
    global _last_prune
    now = time.time()
    if now - _last_prune < _PRUNE_INTERVAL:
        return
    _last_prune = now
    try:
        _store().prune_screen_fast(conn, keep_days=KEEP_DAYS)
    except Exception:  # noqa: BLE001
        pass


def _writer_loop() -> None:
    conn = None
    while True:
        item = _WRITE_Q.get()
        if item is None:
            _WRITE_Q.task_done()
            break
        batch = [item]
        while len(batch) < 200:
            try:
                batch.append(_WRITE_Q.get_nowait())
            except queue.Empty:
                break
        try:
            if conn is None:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                conn = _store().connect(DB_PATH)
                _ensure_schema(conn)
            rows = []
            for key, raw, _ev in batch:
                try:
                    blob = zlib.compress(raw.encode("utf-8"), 1)
                    rows.append((key, sqlite3.Binary(blob), _now_iso()))
                except Exception:  # noqa: BLE001
                    continue
            if rows:
                try:
                    conn.executemany(
                        "INSERT OR REPLACE INTO screen_fast_result "
                        "(fast_key, payload, created_at) VALUES (?,?,?)", rows)
                    conn.commit()
                    _maybe_prune(conn)
                except Exception:  # noqa: BLE001 - 写失败静默，下一批重连
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
        except Exception:  # noqa: BLE001 - 缓存失败不影响扫描
            pass
        for _key, _raw, ev in batch:
            try:
                if ev is not None:
                    ev.set()
            except Exception:
                pass
            _WRITE_Q.task_done()
            _dec_pending()


def save(key: str, payload: Dict[str, Any]) -> None:
    if not ENABLED:
        return
    try:
        body = dict(payload)
        body["_key"] = key
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    except Exception:  # noqa: BLE001 - 不可序列化则跳过
        return
    ev = threading.Event()
    _start_writer()
    _inc_pending()
    _WRITE_Q.put((str(key), raw, ev))
    try:
        ev.wait(timeout=30)
    except Exception:  # noqa: BLE001
        pass


def save_async(key: str, payload: Dict[str, Any]) -> None:
    """调用线程内完成序列化（快照语义），后台线程批量压缩+写库。"""
    if not ENABLED:
        return
    try:
        body = dict(payload)
        body["_key"] = key
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    except Exception:  # noqa: BLE001 - 不可序列化则跳过，不影响扫描
        return
    _start_writer()
    _inc_pending()
    _WRITE_Q.put((str(key), raw, None))


def flush(timeout: float = 60.0) -> None:
    """等待后台写库完成（扫描结束前调用，保证本轮缓存落盘）。"""
    deadline = time.time() + timeout
    with _PENDING_COND:
        while _PENDING > 0:
            remain = deadline - time.time()
            if remain <= 0:
                break
            _PENDING_COND.wait(remain)
