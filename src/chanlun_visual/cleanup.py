# -*- coding: utf-8 -*-
"""缓存保留策略（自动清理）。

只清理「可重建 / 已过期」的缓存，绝不触碰事实源与结构数据。

| 变量 | 默认 | 说明 |
|---|---|---|
| `CHANLUN_CLEANUP` | `1` | `0` 关闭自动清理 |
| `CHANLUN_KEEP_SCREEN_TASKS_DAYS` | `3` | 选股任务产物保留天数 |
| `CHANLUN_KEEP_ANALYSIS_CACHE_DAYS` | `7` | 分析结果缓存保留天数 |
| `CHANLUN_KEEP_BARS_CACHE_DAYS` | `7` | 远程行情磁盘缓存保留天数（1d TTL 仅 1 小时，过期即可丢） |
| `CHANLUN_KEEP_CHAN_CACHE_DAYS` | `30` | 旧 chan 快照保留天数 |

**永不清理**：`screen_cache`（事實源）、`ohlcv_v2`（派生镜像，需人工重建）、
`struct_cache`、`market.db`、`universe`、`meta`、`golden`、`screen_runs`、`pool_cache`
（其 KEEP 策略由 screener 自己负责）。

调用点：服务启动时后台线程跑一次；每轮预热结束后再跑一次。
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_LOG = logging.getLogger("chanlun.cleanup")

_DATA_ROOT = Path(
    os.environ.get("CHANLUN_DATA_DIR", Path(__file__).resolve().parents[2] / "data")
)


def _env_days(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return os.environ.get("CHANLUN_CLEANUP", "1").strip() != "0"


def _targets() -> List[Tuple[str, Path, int]]:
    """(标签, 目录, 保留天数)。"""
    return [
        ("screen_tasks", _DATA_ROOT / "screen_tasks",
         _env_days("CHANLUN_KEEP_SCREEN_TASKS_DAYS", 3)),
        ("analysis_cache", _DATA_ROOT / "analysis_cache",
         _env_days("CHANLUN_KEEP_ANALYSIS_CACHE_DAYS", 7)),
        ("cache_bars", _DATA_ROOT / "cache" / "bars",
         _env_days("CHANLUN_KEEP_BARS_CACHE_DAYS", 7)),
        ("chan_cache", _DATA_ROOT / "chan_cache",
         _env_days("CHANLUN_KEEP_CHAN_CACHE_DAYS", 30)),
    ]


def _sweep_dir(root: Path, keep_days: int) -> Tuple[int, int]:
    """删除 root 下 mtime 早于 keep_days 的文件；返回 (删除数, 释放字节)。"""
    if keep_days <= 0 or not root.is_dir():
        return 0, 0
    cutoff = time.time() - keep_days * 86400
    removed = 0
    freed = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = os.path.join(dirpath, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if st.st_mtime >= cutoff:
                continue
            try:
                os.remove(path)
                removed += 1
                freed += st.st_size
            except OSError:
                continue
    return removed, freed


def sweep(dry_run: bool = False) -> Dict[str, Any]:
    """执行一轮清理；返回各目录的统计与合计。"""
    result: Dict[str, Any] = {"targets": {}, "removed": 0, "freed_mb": 0.0}
    if not enabled():
        result["skipped"] = "disabled"
        return result
    for label, root, days in _targets():
        if dry_run:
            result["targets"][label] = {"keep_days": days, "dry_run": True}
            continue
        removed, freed = _sweep_dir(root, days)
        result["targets"][label] = {
            "keep_days": days,
            "removed": removed,
            "freed_mb": round(freed / 1048576, 1),
        }
        result["removed"] += removed
        result["freed_mb"] = round(result["freed_mb"] + freed / 1048576, 1)
    if not dry_run:
        _LOG.info("[cleanup] 完成 %s", result)
    return result


def run_async() -> Optional[Any]:
    """后台线程跑一轮（启动/预热后调用，失败不影响主流程）。"""
    import threading

    def _worker() -> None:
        try:
            sweep()
        except Exception:  # noqa: BLE001 - 清理失败不影响服务
            _LOG.warning("[cleanup] 失败", exc_info=True)

    thread = threading.Thread(target=_worker, daemon=True, name="cache-cleanup")
    thread.start()
    return thread
