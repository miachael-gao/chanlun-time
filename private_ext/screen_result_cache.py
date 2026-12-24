# -*- coding: utf-8 -*-
"""④ screening 逐票 analyze 结果缓存（2026-11-24）：同日重复扫描直接复用上次结果。

镜像 `src/chanlun_visual/result_cache.py` 的机制（gzip + .tmp 原子替换 +
定期清理 + 10 分钟节流），独立实现，**不 import src 包**（private_ext 是
独立引擎，避免反向依赖）。

- 目录：`data/screen_result_cache/<key前2位>/<key>.json.gz`（与 analysis_cache 分开，清理策略独立）
- 保留：`KEEP_DAYS = 3`（同日语义 + 次日必失效）
- 开关：`CHANLUN_SCREEN_CACHE`，默认 "0"（2026-12-17 双写清理：与 screen_fast_cache 重复，默认关闭；设 "1" 可回退开启）
- `version()`：`ENGINE_VERSION` + `private_ext/*.py` + `p21_engine/*.py` 的 mtime/size 指纹
  + 影响判定的开关布尔值
  （进程内只算一次；改引擎源码不改版本号也能自动失效——沿用第③层同款教训）
- 绝不抛异常进扫描主流程：load 损坏静默返回 None，save 不可序列化/写失败静默跳过。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
CACHE_ROOT = ROOT / "data" / "screen_result_cache"
ENABLED = os.environ.get("CHANLUN_SCREEN_CACHE", "0") != "0"
KEEP_DAYS = 3

_VERSION: Optional[str] = None


def enabled() -> bool:
    return ENABLED


def version() -> str:
    """引擎版本指纹：ENGINE_VERSION + private_ext 源码 mtime/size（进程内只算一次）。"""
    global _VERSION
    if _VERSION is not None:
        return _VERSION
    try:
        # 延迟 import：本模块在扫描期才被调用，screener_v792 此时已完整加载，
        # 不会引发循环导入（screen_tasks 模块级 import screener_v792）。
        import screener_v792 as _sv

        parts = [str(getattr(_sv, "ENGINE_VERSION", "unknown"))]
        # 2026-12-03：影响判定的开关纳入指纹（翻转即失效，不需 bump 版本号/清缓存）。
        for _flag in ("ORPHAN_SON", "SEG1_POOL_SON_LONG_SEGLV", "REPL_PAIR_BY_CHILD_POS"):
            parts.append(f"{_flag}={bool(getattr(_sv, _flag, False))}")
    except Exception:  # noqa: BLE001
        parts = ["unknown"]
    # 结构内核改动会影响判定，必须让结果缓存失效。
    for path in sorted((ROOT / "private_ext" / "p21_engine").glob("*.py")):
        try:
            stat = path.stat()
            parts.append(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}")
        except OSError:
            continue
    # 2026-12-01：private_ext 顶层脚本的 mtime 只在严格模式下纳入。
    # 默认不进指纹——否则开发期每改一行（注释/日志/无关模块）都会打穿当天全部结果缓存，
    # 同一 asof+window 反复全量，增量的意义被抹掉。算法变更请 bump ENGINE_VERSION。
    if os.environ.get("CHANLUN_CACHE_STRICT") == "1":
        for path in sorted((ROOT / "private_ext").glob("*.py")):
            try:
                stat = path.stat()
                parts.append(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}")
            except OSError:
                continue
    _VERSION = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return _VERSION


def bars_fingerprint(rows: Any) -> str:
    """K 线数据指纹：根数 + 首日 + 末根日期/收盘/最高/最低（与第③层同口径，独立实现）。"""
    try:
        if not rows:
            return "empty"
        first, last = rows[0], rows[-1]
        head = str(first.get("date") or first.get("d") or first.get("time") or "")
        tail = str(last.get("date") or last.get("d") or last.get("time") or "")

        def _px(name: str) -> str:
            # 兼容 close/high/low 与 c/h/l 两种字段名。
            value = last.get(name)
            if value is None:
                value = last.get(name[0])
            return "-" if value is None else str(value)

        raw = "|".join(
            [str(len(rows)), head, tail, _px("close"), _px("high"), _px("low")]
        )
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return "unknown"


def make_key(code: str, want_end: str, rows: List[Dict[str, Any]], window: int) -> str:
    """key = sha1(kind + code + want_end + window + 引擎版本 + K线指纹)[:20]。

    want_end 参与 key：同一 K 线在不同结算日（want_end）下 key 不同，
    缓存不跨日复用（probe 可直测）。
    """
    parts = {
        "kind": "screen",
        "code": str(code),
        "want_end": str(want_end),
        "window": int(window),
        "version": version(),
        "fp": bars_fingerprint(rows),
        # v7.97a：A 链并行命中开关并入 key（裁决 4），ON/OFF 永不串味；env 现读避免跨进程常量不同却共用。
        "achain_parallel": 1 if os.environ.get("CHANLUN_ACHAIN_PARALLEL", "0") == "1" else 0,
    }
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _path(key: str) -> Path:
    return CACHE_ROOT / key[:2] / f"{key}.json.gz"


def load(key: str) -> Optional[Dict[str, Any]]:
    if not ENABLED:
        return None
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
    # 校验归属：文件被挪动/覆盖但内容仍是合法 JSON 时不能当命中。
    if payload.pop("_key", None) != key:
        return None
    return payload


def save(key: str, payload: Dict[str, Any]) -> None:
    """save 前 json 预校验（不可序列化对象直接抛 TypeError 被吞），失败静默跳过。"""
    if not ENABLED:
        return
    try:
        path = _path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        body = dict(payload)
        body["_key"] = key  # 落盘时记录归属，读取时校验
        with gzip.open(tmp, "wt", encoding="utf-8") as handle:
            json.dump(body, handle, ensure_ascii=False)
        tmp.replace(path)
        _maybe_prune_async()
    except Exception:  # noqa: BLE001 - 写缓存失败不影响主流程
        pass


_last_prune = 0.0
_prune_lock = threading.Lock()


def _maybe_prune_async(delay: float = 1.0) -> None:
    """每 10 分钟最多触发一次，且真正清理放到后台线程并延迟执行。

    2026-12-01：原实现首票 save 就同步 rglob 全缓存目录做 stat（实测 40 只样本
    一次 14s，占 42%）。serve.py 每轮扫描后重启子进程会让节流变量归零，
    导致每轮首跑都重复付这笔开销。改为后台线程，save 立即返回。
    """
    global _last_prune
    now = time.time()
    with _prune_lock:
        if now - _last_prune < 600:
            return
        _last_prune = now

    def _run() -> None:
        time.sleep(delay)
        _prune()

    threading.Thread(target=_run, name="screen-result-cache-prune", daemon=True).start()


def _prune() -> None:
    """按文件年龄清理（后台执行，不在 save 同步路径上）。"""
    cutoff = time.time() - KEEP_DAYS * 86400
    try:
        for path in CACHE_ROOT.rglob("*.json.gz"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        pass
