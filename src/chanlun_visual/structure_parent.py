# -*- coding: utf-8 -*-
"""结构层父级装配：段级中枢序列 + 段级背驰点 + 笔级背驰档位（结构分专用）。

只装配、不判定、不打分、不否决。结构层（structure_score.py）从这里取父级事实，
自身不再自算 MACD 面积比与取点规则（施工单 2026-12-12 §3.4 复用原则）。

数据来源全部是数字层现成件：

| 装配项 | 来源 | 说明 |
|---|---|---|
| 段级中枢序列 | `p21_engine.chan_segseg.bsp_points_chan` 的 `chan.centers[level="seg"]` | 图1「中枢结构」同源，id 形如 `chan:seg:2`，即验收锚点 chan3seg2 |
| 笔级/线段级背驰信号 | 同一流水线的 `detail` | 图1「背驰信号」同源（engine `state.chan.divergence_points` 即此列表） |
| 笔级买卖点档位 | `p21_engine.bs_points.label_segments` | 完成度第二优先级取数 |
| 终2 | 最近 30 根日线同向极值 | 与数字层 TERM2_WIN 同量纲 |

为什么段级中枢取 chan.py segzs 而不是 `_amorph(level="seg")` 的结果：
`_amorph` 在 classify_segment 之后还要跑 `_merge_cens_ext` 做中枢延伸合并，
该合并把 002864 的 6 个段级中枢并成 1 个（21.43~42.30），“最后一个中枢”语义消失，
位置分项无法落到 chan3seg2。位置判据要求与图1 中枢结构卡一致，故取未合并的
chan.py 段级中枢；chan.py 段级中枢为空时（vendor 异常）才回退 classify_segment 口径。

缓存：按（股票代码 + 父级口径版本 + K 线指纹）进程内缓存；版本取
`result_cache.structure_version()`（结构分依赖文件白名单的内容哈希，见该函数），
发版、改前端、改无关模块都不会失效。跨进程复用靠结构分记录内嵌的 `_parent`
（P2-3 起父级不再单独落盘）；同一交易日内重复调用只装配一次。

2026-12-13 性能：删掉自研段级背驰点（`chan_struct.points.find_structural_points_ext`）。
结构分 chan.py 化后没有任何消费者，却占单键约 215ms，并逼着每个 scoring worker
导入 pandas 体系（约 4.6s/worker）。
"""
from __future__ import annotations

import importlib
import sys
from collections import OrderedDict
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional

from . import result_cache
from .private_loader import ROOT as PRIVATE_ROOT, load

# 终2 窗口（根）：与数字层 origin_pool.TERM2_WIN 同量纲
TERM2_WIN = 30
# 进程内缓存条数上限：单票装配结果约几 KB，512 条约 2MB
_CACHE_MAX = 512
_CACHE: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_CACHE_LOCK = Lock()


def _version() -> str:
    """父级口径版本：结构分依赖文件白名单的内容哈希（见 result_cache.structure_version）。

    2026-12-13 由「result_cache.version() + points.py 哈希 + 包版本」改为白名单指纹：
    前者任一无关注释改动都换版本，导致父级与结构分缓存全量失效。
    """
    return result_cache.structure_version()


def clear_cache() -> None:
    """清空父级缓存（测试与口径切换用）。"""
    with _CACHE_LOCK:
        _CACHE.clear()


def version() -> str:
    """装配口径版本：结构分缓存键带上它，父级依赖文件一变旧分自动失效。"""
    return _version()


def _cache_key(symbol: str, bars: List[Dict[str, Any]]) -> tuple:
    return (symbol, _version(), len(bars), result_cache.bars_fingerprint(bars))


def _czsc_rows(bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """引擎 bars（date/open/high/low/close）→ chan_struct 取数契约行（d/o/h/l/c/t）。"""
    return [
        {
            "d": str(bar["date"])[:10],
            "h": float(bar["high"]),
            "l": float(bar["low"]),
            "o": float(bar["open"]),
            "c": float(bar["close"]),
            "v": bar.get("volume"),
            "a": None,
            "t": "1",
        }
        for bar in bars
    ]


def _bs_points_module():
    """加载 p21_engine.bs_points（其内部 `import chan_struct` / `time_contract` 依赖
    p21_engine 目录在 sys.path 上，缺则补上）。"""
    engine_dir = str(Path(PRIVATE_ROOT) / "p21_engine")
    if engine_dir not in sys.path:
        sys.path.insert(0, engine_dir)
    return importlib.import_module("p21_engine.bs_points")


def _bar_index(bars: List[Dict[str, Any]]) -> Dict[str, int]:
    """日期 → bar 下标（同日取首根）。"""
    out: Dict[str, int] = {}
    for i, bar in enumerate(bars):
        out.setdefault(str(bar["date"])[:10], i)
    return out


def _term2(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """终2：最近 TERM2_WIN 根日线的同向极值（买点看最低、卖点看最高）。"""
    start = max(0, len(bars) - TERM2_WIN)
    low_i = high_i = start
    for i in range(start, len(bars)):
        if float(bars[i]["low"]) < float(bars[low_i]["low"]):
            low_i = i
        if float(bars[i]["high"]) > float(bars[high_i]["high"]):
            high_i = i
    return {
        "window": len(bars) - start,
        "low": round(float(bars[low_i]["low"]), 2),
        "low_date": str(bars[low_i]["date"])[:10],
        "low_bar": low_i,
        "high": round(float(bars[high_i]["high"]), 2),
        "high_date": str(bars[high_i]["date"])[:10],
        "high_bar": high_i,
    }


def _bsp_pipeline(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """chan.py 流水线：笔级/线段级背驰明细 + 三级中枢元数据。失败降级为空，不抛。"""
    segseg = load("p21_engine.chan_segseg")
    if segseg is None:
        return {"detail": [], "trend": [], "chan": None}
    try:
        detail, trend, chan = segseg.bsp_points_chan(list(bars), "1d")
    except Exception:  # noqa: BLE001 - vendor 层异常不让整票结构分失败
        return {"detail": [], "trend": [], "chan": None}
    return {"detail": list(detail or []), "trend": list(trend or []), "chan": dict(chan) if chan else None}


def _seg_centers(chan: Optional[Dict[str, Any]], czsc_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """段级中枢序列：优先 chan.py segzs（图1 同源），为空回退 p21 classify_segment(level="seg")。"""
    centers: List[Dict[str, Any]] = []
    for item in (chan or {}).get("centers") or []:
        if item.get("level") != "seg":
            continue
        centers.append({
            "id": item.get("id"),
            "zd": round(float(item["zd"]), 2),
            "zg": round(float(item["zg"]), 2),
            "dd": round(float(item["dd"]), 2),
            "gg": round(float(item["gg"]), 2),
            "confirmed_at": item.get("confirmed_at"),
            "raw_start": item.get("raw_start"),
            "raw_end": item.get("raw_end"),
            "source": "chan.py segzs",
        })
    if centers:
        return centers
    # 回退：p21 classify_segment(level="seg")，不额外做 _merge_cens_ext 延伸合并
    chan_struct = load("p21_engine.chan_struct")
    if chan_struct is None:
        return centers
    rows = [{"d": r["d"], "h": r["h"], "l": r["l"]} for r in czsc_rows]
    try:
        bio = chan_struct.pens(rows)
        info = chan_struct.classify_segment(rows, 0, len(rows) - 1, bio, level="seg")
    except Exception:  # noqa: BLE001 - 取不到段级中枢就按无中枢处理
        return centers
    for i, c in enumerate(info.get("中枢") or []):
        centers.append({
            "id": "p21:seg:{}".format(i),
            "zd": round(float(c["zd"]), 2),
            "zg": round(float(c["zg"]), 2),
            "dd": round(float(c.get("vol_lo", c["zd"])), 2),
            "gg": round(float(c.get("vol_hi", c["zg"])), 2),
            "confirmed_at": None,
            "raw_start": None,
            "raw_end": None,
            "source": "p21 classify_segment(level=seg)",
        })
    return centers


def _bsp_label(czsc_rows: List[Dict[str, Any]], symbol: str) -> Optional[Dict[str, Any]]:
    """p21_engine.bs_points 最近一笔买卖点（完成度第二优先级取数）。"""
    try:
        from .signal_tiers import tier_of

        module = _bs_points_module()
        labels = module.label_segments(czsc_rows, symbol)
    except Exception:  # noqa: BLE001 - 标签层异常不阻断结构分
        return None
    if not labels:
        return None
    last = labels[-1]
    return {
        "signal_class": last.get("signal_class"),
        "trade_date": last.get("trade_date"),
        "available_date": last.get("available_date"),
        "price": last.get("price"),
        "tier": tier_of(last.get("signal_class")),
        "divergence_type": last.get("divergence_type"),
    }


def _assemble(symbol: str, bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    czsc_rows = _czsc_rows(bars)
    date_bar = _bar_index(bars)
    pipeline = _bsp_pipeline(bars)
    chan = pipeline["chan"]
    counts = (chan or {}).get("counts") or {}
    detail = []
    for item in pipeline["detail"]:
        day = str(item.get("date"))[:10]
        detail.append(dict(item, bar=date_bar.get(day)))
    detail.sort(key=lambda p: (p.get("date") or "", p.get("level") or "", p.get("bi_idx") or 0))
    # chan.py 段级一类买卖点（MACD 背驰确认）：结构分共振门与区间套交叉佐证的唯一来源
    seg_centers = _seg_centers(chan, czsc_rows)
    return {
        "symbol": symbol,
        "bars": len(bars),
        "as_of": str(bars[-1]["date"])[:10],
        "pens": int(counts.get("bi") or 0),
        "term2": _term2(bars),
        "seg_centers": seg_centers,
        "seg_center_count": len(seg_centers),
        "bsp_points": detail,
        "bsp_trend_points": pipeline["trend"],
        "bsp_label": _bsp_label(czsc_rows, symbol),
        "source": "chan.py segzs + p21_engine.bs_points",
    }


def build_parent(symbol: str, bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """装配单票父级事实（进程内 LRU 缓存）。

    2026-12-13 P2-3：不再单独落盘。父级事实由结构分记录内嵌保存
    （`structure_score` 写 `_parent`），每日缓存文件数从「结构分 + 父级」两份降到一份。
    跨进程复用靠结构分命中（命中即完全不需要父级）；同进程内 buy/sell 两个键共享这份 LRU。
    """
    if not bars:
        return {
            "symbol": symbol, "bars": 0, "as_of": None, "pens": 0,
            "term2": None, "seg_centers": [], "seg_center_count": 0,
            "bsp_points": [], "bsp_trend_points": [],
            "bsp_label": None, "source": "empty",
        }
    key = _cache_key(symbol, bars)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            _CACHE.move_to_end(key)
            return hit
    data = _assemble(symbol, bars)
    with _CACHE_LOCK:
        _CACHE[key] = data
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return data
