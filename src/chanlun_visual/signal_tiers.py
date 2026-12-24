# -*- coding: utf-8 -*-
"""买卖点档位公共定义（P0 抽离，供 resonance / structure_score / bs_points 三方复用）。

单一事实来源：所有「严格 vs 类」的判定与加权只能从这里取，禁止各模块再各自
维护一份 _STRICT_KINDS / _WEAK_KINDS。后续 P1 让结构分消费买卖点时，也走本模块。

档位口径（用户 2026-11 裁定，与共振分子口径一致）：
  strict 严格 = B1/S1 一买一卖候选、B2_strict/S2_strict czsc 严格二买二卖 → 权重 1.0
  weak   类   = B2_oscillation/S2_oscillation 趋势门降级观察             → 权重 0.5
  None   非买卖点/未知 → 不参与买卖点加权（上层按方向/结构兜底处理）
"""

from typing import Optional

STRICT_WEIGHT = 1.0
WEAK_WEIGHT = 0.5

STRICT_KINDS = frozenset({"B1_candidate", "S1_candidate", "B2_strict", "S2_strict"})
WEAK_KINDS = frozenset({"B2_oscillation", "S2_oscillation"})

TIER_CN = {"strict": "严格", "weak": "类", "soft": "方向兜底", None: ""}

# kind → standard：czsc=czsc 严格定义（V240524），classic=经典缠论（盘整降级观察）
STANDARD_OF = {
    "B2_strict": "czsc",
    "S2_strict": "czsc",
    "B1_candidate": "classic",
    "S1_candidate": "classic",
    "B2_oscillation": "classic",
    "S2_oscillation": "classic",
}

# kind → 方向：bullish=买点, bearish=卖点（共振与结构分统一从此取，禁止再各写一份）
SIDE_OF = {
    "B1_candidate": "bullish",
    "S1_candidate": "bearish",
    "B2_strict": "bullish",
    "S2_strict": "bearish",
    "B2_oscillation": "bullish",
    "S2_oscillation": "bearish",
}


def tier_of(kind: Optional[str]) -> Optional[str]:
    """买卖点档位：strict=严格, weak=类, None=非买卖点/未知。"""
    if kind in STRICT_KINDS:
        return "strict"
    if kind in WEAK_KINDS:
        return "weak"
    return None


def weight_of(kind: Optional[str]) -> Optional[float]:
    """该 kind 对应的买卖点权重；非买卖点/未知返回 None（上层决定兜底值）。"""
    tier = tier_of(kind)
    if tier == "strict":
        return STRICT_WEIGHT
    if tier == "weak":
        return WEAK_WEIGHT
    return None


def standard_of(kind: Optional[str]) -> Optional[str]:
    """该 kind 遵循的定义标准：czsc / classic；非买卖点/未知返回 None。"""
    return STANDARD_OF.get(kind)


def side_of(kind: Optional[str]) -> Optional[str]:
    """该 kind 的方向：bullish=买点 / bearish=卖点；非买卖点/未知返回 None。"""
    return SIDE_OF.get(kind)
