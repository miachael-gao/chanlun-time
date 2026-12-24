# -*- coding: utf-8 -*-
"""缠论结构线 S0（接水管）+ S1（结构点）：独立数据通道 + 结构骨架 + 趋势终结点。

独立于选股链路：不 import 任何选股模块，
不读写选股缓存与任务目录；缓存只落 data/chan_cache/。

对外导出：
    fetch_rows(code, ...)               baostock 日线 OHLCV（含停牌标记 t）
    load_or_fetch(code, ...)            缓存优先；缓存无效则重拉并原子写盘
    build_skeleton(rows)                czsc 分型/笔/中枢 + 自家标准线段端点
    build_czsc(rows, code)              → (CZSC, df, bars_meta)，S0/S1 共用构建路径
    find_structural_points(rows, code)  结构点（只做趋势终结 D3）
"""
__version__ = "0.2.0"

from .build import InsufficientBars, build_czsc, build_skeleton  # noqa: E402
from .fetch import fetch_rows, load_or_fetch  # noqa: E402
from .points import (DEFAULT_PARAMS, find_structural_points,  # noqa: E402
                     find_structural_points_ext)

__all__ = [
    "__version__",
    "fetch_rows",
    "load_or_fetch",
    "build_skeleton",
    "build_czsc",
    "find_structural_points",
    "find_structural_points_ext",
    "DEFAULT_PARAMS",
    "InsufficientBars",
]
