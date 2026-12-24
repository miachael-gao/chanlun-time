# -*- coding: utf-8 -*-
"""跨级别结构复制判据（可选证据模块 · 默认不参与任何成链判据）

用于比较「顶层整段」与「次层整段」的进入段/中枢段/离开段三段结构是否同构：
    bars_closed : 次层 bar 数是否严格等于顶层离开段 bar 数（整数闭合, 误差 0）
    ratios      : 两层次各三段的价格幅度占比（%），进入/中枢/离开
    max_diff_pp : 两层次对应比例的最大绝对差（百分点）
    iso         : 判据 = 三段占比排序一致 且 各比例差 ≤ 10pp

注意（口径说明）:
    样本 1590→2266 与 1856→2266 的给定数值 75.25/26.65/51.40、76.27/18.67/54.22
    是**价格幅度占比**（各段净幅度 / 整段净幅度），不是 bar 根数占比；
    bar 根数占比另由 `bar_ratios` 输出，供核对。

纯只读: 只消费 rows 序列, 不写缓存、不改数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
from chan_struct import pens, seg_of   # noqa: E402

_ISO_MAX_DIFF_PP = 10.0


def _pen_price_map(rows):
    return {j: (t, p) for j, t, p in pens(rows)}


def _price_at(rows, pmap, j):
    """取结构点价格: 优先笔端点价; 非笔端点回退到该根 (h+l)/2（仅证据用途）"""
    if j in pmap:
        return pmap[j][1]
    r = rows[j]
    return (r['h'] + r['l']) / 2.0


def _auto_segments(rows, lo, hi):
    """未显式给出三段边界时的兜底拆法: 取段内末三段（lo→n[-3]→n[-2]→hi）"""
    nodes = seg_of(rows, lo, hi)
    if len(nodes) >= 4:
        return [(lo, nodes[-3][0]), (nodes[-3][0], nodes[-2][0]), (nodes[-2][0], hi)]
    a = lo + (hi - lo) // 3
    b = lo + 2 * (hi - lo) // 3
    return [(lo, a), (a, b), (b, hi)]


def _norm_segments(segments, lo, hi):
    segs = [(int(a), int(b)) for a, b in segments]
    if len(segs) != 3:
        raise ValueError(f'segments 必须是三段(进入/中枢/离开), 收到 {len(segs)} 段')
    for a, b in segs:
        if a >= b:
            raise ValueError(f'段边界须递增: {(a, b)}')
    return segs


def _metrics(rows, lo, hi, segments=None):
    pmap = _pen_price_map(rows)
    segs = _norm_segments(segments, lo, hi) if segments is not None \
        else _auto_segments(rows, lo, hi)
    p0 = _price_at(rows, pmap, lo)
    pn = _price_at(rows, pmap, hi)
    total_amp = abs(pn - p0)
    amps = [abs(_price_at(rows, pmap, b) - _price_at(rows, pmap, a)) for a, b in segs]
    if total_amp <= 0:
        ratios = [0.0, 0.0, 0.0]
    else:
        ratios = [round(x / total_amp * 100.0, 2) for x in amps]
    total_bars = hi - lo
    bar_ratios = [round((b - a) / total_bars * 100.0, 2) if total_bars > 0 else 0.0
                  for a, b in segs]
    return {
        'bars': int(total_bars),
        'segments': segs,
        'amplitudes': [round(x, 2) for x in amps],
        'ratios': ratios,
        'bar_ratios': bar_ratios,
    }


def _rank_order(vals):
    """返回比例大小排序（降序）对应的角色下标, 用于比对排序一致性"""
    return [i for i, _ in sorted(enumerate(vals), key=lambda x: (-x[1], x[0]))]


def analyze_structure_replication(rows, top_lo, top_hi, sub_lo, sub_hi,
                                  top_segments=None, sub_segments=None):
    """比较顶层(top_lo,top_hi)与次层(sub_lo,sub_hi)的三段结构复制程度。

    top_segments/sub_segments: 可选, 各为三段边界 [(a,b),(b,c),(c,d)]；
    省略时按段内末三段兜底（仅供证据, 不保证与样本给定拆点一致）。
    """
    top = _metrics(rows, top_lo, top_hi, top_segments)
    sub = _metrics(rows, sub_lo, sub_hi, sub_segments)
    diffs = [round(abs(a - b), 2) for a, b in zip(top['ratios'], sub['ratios'])]
    max_diff = max(diffs)
    order_match = _rank_order(top['ratios']) == _rank_order(sub['ratios'])
    iso = bool(order_match and max_diff <= _ISO_MAX_DIFF_PP)
    leave_lo, leave_hi = top['segments'][-1]
    leave_bars = leave_hi - leave_lo
    bars_delta = sub['bars'] - leave_bars
    # 整数闭合: bar 数相等 且 次层区间与顶层离开段端点完全一致
    bars_closed = (bars_delta == 0 and sub_lo == leave_lo and sub_hi == leave_hi)
    return {
        'bars': {'top': top['bars'], 'sub': sub['bars']},
        'bars_closed': bool(bars_closed),
        'bars_delta': int(bars_delta),
        'ratios': {'top': top['ratios'], 'sub': sub['ratios']},
        'bar_ratios': {'top': top['bar_ratios'], 'sub': sub['bar_ratios']},
        'diffs_pp': diffs,
        'max_diff_pp': max_diff,
        'order_match': bool(order_match),
        'iso': iso,
        'segments': {'top': top['segments'], 'sub': sub['segments']},
    }


def replication_evidence(rows, lo, hi, sub_lo=None, sub_hi=None,
                         segments=None, sub_segments=None):
    """nest_detect 可选证据入口: top=(lo,hi), sub 默认取 top 的末段区间"""
    if segments is None:
        segments = _auto_segments(rows, lo, hi)
    if sub_lo is None:
        sub_lo = segments[-1][0]
    if sub_hi is None:
        sub_hi = hi
    return analyze_structure_replication(rows, lo, hi, sub_lo, sub_hi,
                                         top_segments=segments,
                                         sub_segments=sub_segments)
