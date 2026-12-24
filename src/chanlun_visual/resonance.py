"""多级别联立（研究代理）。

依据公开规则实现「级别纪律 / 区间套 / 大小级别冲突」的**对齐判断**：
- review（回看级别）：高一级，用于否决或降档
- trade（操作级别）：买卖点候选只在这一级产生
- confirm（确认级别）：低一级，看结构是否配合
- trigger（触发级别）：更低一级，看入场时机

本模块不新增买卖点定义：候选信号仍来自 engine.analyze 的代理结果，
结论一律标注 research_proxy 与近似损失，execution_allowed 恒为 False。
"""

from typing import Any, Dict, List, Optional, Tuple

from . import structure_score
from .engine import _bsp_enabled, analyze
from .providers import market_bars
from .signal_tiers import (
    STRICT_WEIGHT,
    WEAK_WEIGHT,
    TIER_CN,
    side_of,
    tier_of as _signal_tier,
    weight_of as _signal_weight,
)

PROFILES: Dict[str, Dict[str, Any]] = {
    "mid": {
        "label": "中线",
        "review": "1w",
        "trade": "1d",
        "confirm": "30m",
        "trigger": "30m",
        "approximation_loss": ["确认级别与触发级别共用 30 分钟：缺少更细的可用数据"],
    },
    "swing": {
        "label": "波段",
        "review": "1w",
        "trade": "1d",
        "confirm": "30m",
        "trigger": "5m",
        "approximation_loss": [],
    },
    "short": {
        "label": "短线",
        "review": "1d",
        "trade": "30m",
        "confirm": "5m",
        "trigger": "5m",
        "approximation_loss": ["确认与触发级别共用 5 分钟：1 分钟数据不可用"],
    },
}

ROLES = ("review", "trade", "confirm", "trigger")


def _position(close: float, center: Optional[Dict[str, Any]]) -> str:
    if not center:
        return "no_center"
    if close > center["zg"]:
        return "above_center"
    if close < center["zd"]:
        return "below_center"
    return "inside_center"


def _level_view(analysis: Dict[str, Any], role: str) -> Dict[str, Any]:
    bars = analysis["bars"]
    strokes = analysis["layers"]["strokes"]
    centers = analysis["layers"]["centers"]
    last_stroke = strokes[-1] if strokes else None
    center = centers[-1] if centers else None
    close = bars[-1]["close"]
    signals = analysis["state"]["candidate_signals"]
    signal = signals[-1] if signals else None
    return {
        "role": role,
        "timeframe": analysis["meta"]["timeframe"],
        "source": analysis["meta"]["source"],
        "as_of": analysis["meta"]["as_of"],
        "bars": len(bars),
        "close": close,
        "structure": analysis["state"]["structure"],
        "stroke_direction": last_stroke["direction"] if last_stroke else None,
        "stroke_end_price": last_stroke["end_price"] if last_stroke else None,
        "center": (
            {"id": center["id"], "zd": center["zd"], "zg": center["zg"], "unit_type": center["unit_type"]}
            if center
            else None
        ),
        "position": _position(close, center),
        "signal": (
            {
                "kind": signal["kind"],
                "label": signal["label"],
                "status": signal["status"],
                "action": signal["action"],
                "evidence_ids": signal["evidence_ids"],
            }
            if signal
            else None
        ),
        "confirmed_at": last_stroke["confirmed_at"] if last_stroke else None,
        "available_at": last_stroke["available_at"] if last_stroke else None,
    }


# 新三级买卖点卡（走势/线段/笔）：只做「每级最新一个点」的展示，不筛窗口、不计分，
# 不参与 v1 判级。1p/3a/3b 只作标记（mapped=False），不进分数。
_TYPE_MAPPED = {"1", "2", "2s"}


def _latest_bsp(points: List[Dict[str, Any]], level: str) -> Optional[Dict[str, Any]]:
    xs = [p for p in points if p.get("level") == level]
    if not xs:
        return None
    return max(xs, key=lambda p: (p.get("date") or "", p.get("bi_idx") or 0))


def _bars_ago(bars: List[Dict[str, Any]], date: Optional[str]) -> Optional[int]:
    if not date:
        return None
    index_of = {}
    for i, bar in enumerate(bars):
        index_of.setdefault(bar.get("date"), i)
    idx = index_of.get(date)
    return None if idx is None else len(bars) - 1 - idx


def _bsp_level_view(
    points: List[Dict[str, Any]],
    level: str,
    label: str,
    bars: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """单个级别的最新买卖点视图；无点也返回固定结构（has_point=False）。"""
    p = _latest_bsp(points, level)
    if not p:
        return {
            "label": label, "has_point": False, "side": None, "type": None,
            "kind": None, "tier": None, "mapped": False, "date": None,
            "price": None, "bars_ago": None, "conflict": False,
        }
    bsp_type = p.get("type")
    return {
        "label": label, "has_point": True,
        "side": "buy" if p.get("is_buy") else "sell",
        "type": bsp_type, "kind": p.get("kind"), "tier": p.get("tier"),
        "mapped": bsp_type in _TYPE_MAPPED,
        "date": p.get("date"), "price": p.get("price"),
        "bars_ago": _bars_ago(bars, p.get("date")), "conflict": False,
    }


def _side(view: Dict[str, Any]) -> Optional[str]:
    """显式映射买卖点方向（走 signal_tiers 单一事实来源）；未知 kind 返回 None。"""
    signal = view.get("signal")
    if not signal:
        return None
    return side_of(signal.get("kind"))


def _agrees(view: Dict[str, Any], side: str) -> bool:
    """signal 优先：同向买卖点 = 配合（买点天然在下跌笔末端，不能再按笔方向判）。
    无信号的级别才退回 方向 + 结构 兜底。"""
    signal_side = _side(view)
    if signal_side is not None:
        return signal_side == side
    expected = "up" if side == "bullish" else "down"
    if view["stroke_direction"] == expected:
        return True
    if side == "bullish" and view["structure"] == "trend_up":
        return True
    if side == "bearish" and view["structure"] == "trend_down":
        return True
    return False


# 分子口径见 signal_tiers 公共模块（单一事实来源）：
#   严格信号=1.0 / 类信号=0.5 / 无信号但方向结构兜底=0.5，满 4 分共振。


def _agree_weight(view: Dict[str, Any], side: str) -> float:
    """该级别对 side 的落分权重（含严格/类区分），不配合记 0。"""
    signal_side = _side(view)
    if signal_side is not None:
        if signal_side != side:
            return 0.0
        weight = _signal_weight(view["signal"]["kind"])
        return weight if weight is not None else WEAK_WEIGHT
    return WEAK_WEIGHT if _agrees(view, side) else 0.0


def _review_check(review: Dict[str, Any], side: str) -> Tuple[str, str]:
    """返回 (级别, 原因)：reject=拒绝，observe=最多试探/观察，none=无冲突。"""
    signal_side = _side(review)
    if signal_side is not None:
        if signal_side != side:
            return "reject", "回看级别出现反向候选买卖点"
        return "none", ""  # 同向信号：不降档
    opposite = "down" if side == "bullish" else "up"
    if review["stroke_direction"] == opposite and review["position"] in ("below_center", "above_center"):
        edge = "下沿之下" if side == "bullish" else "上沿之上"
        return "observe", f"回看级别方向相反且价格处于中枢{edge}"
    return "none", ""


_ROLE_LABEL = {"trade": "操作级别", "confirm": "确认级别", "trigger": "触发级别", "review": "回看级别"}


def _phrase(view: Dict[str, Any], agreed: bool) -> str:
    """方向配合/未配合文案：有信号带信号标签，无信号带笔方向。"""
    signal = view.get("signal")
    if signal:
        detail = signal["label"]
    else:
        detail = str(view.get("stroke_direction"))
    return ("方向配合" if agreed else "方向未配合") + f"（{detail}）"


def _check(
    role: str,
    view: Optional[Dict[str, Any]],
    status: str,
    agree: bool,
    delta: float,
    label: str,
    tier: Optional[str] = None,
) -> Dict[str, Any]:
    signal = view.get("signal") if view else None
    return {
        "role": role,
        "timeframe": view["timeframe"] if view else None,
        "status": status,
        "agree": agree,
        "delta": delta,
        "weight": delta,
        "tier": tier,
        "label": label,
        "signal": (
            {"kind": signal["kind"], "label": signal["label"]} if signal else None
        ),
    }


def build_resonance(
    symbol: str,
    profile: str = "swing",
    source: str = "auto",
    years: int = 21,
) -> Dict[str, Any]:
    from . import result_cache

    key = profile if profile in PROFILES else "swing"
    config = PROFILES[key]
    cache: Dict[str, Tuple[Dict[str, Any], str]] = {}
    failures: Dict[str, str] = {}

    # 先取数、后判缓存：key 必须覆盖实际参与计算的全部级别，
    # 否则「日线未变、周/月线被修正」时会读到旧结果。
    loaded = {}
    for role in ROLES:
        timeframe = config[role]
        if timeframe in loaded:
            continue
        try:
            loaded[timeframe] = market_bars(symbol, timeframe, source, years)
        except Exception as exc:  # 缺少级别时如实暴露，不伪造结构
            failures[timeframe] = str(exc)

    used_tags = sorted({tag for _bars, tag in loaded.values()})
    cache_key = result_cache.make_key(
        kind="resonance",
        code=symbol,
        profile=key,
        years=years,
        source="+".join(used_tags),
        version=result_cache.version(),
        fp="|".join(
            "{}:{}".format(tf, result_cache.bars_fingerprint(bars))
            for tf, (bars, _tag) in sorted(loaded.items())
        ),
    )
    cached = result_cache.load(cache_key)
    if cached is not None:
        cached.setdefault("meta", {})["cache"] = "hit"
        return cached

    for timeframe, (bars, used) in loaded.items():
        try:
            # 操作级别复用结构分已算好的 chan.py BSP：两端同函数同参数同年限，
            # 结果逐字段相同，白算一次全量 341ms 没必要（2026-12-13 统一计算）。
            override = None
            if timeframe == config["trade"] and _bsp_enabled():
                parent = structure_score.load_parent_facts(symbol, bars, timeframe, used, years)
                if parent:
                    override = (
                        parent.get("bsp_points") or [],
                        parent.get("bsp_trend_points") or [],
                        None,
                    )
            cache[timeframe] = (analyze(bars, symbol, timeframe, used, bsp_override=override), used)
        except Exception as exc:
            failures[timeframe] = str(exc)

    levels: Dict[str, Any] = {}
    for role in ROLES:
        timeframe = config[role]
        if timeframe in cache:
            levels[role] = _level_view(cache[timeframe][0], role)

    # 新三级买卖点卡：走势/线段/笔，全部取自操作级别（详情页 swing → 1d）的同一份结构 BSP。
    # 只展示每级最新一点，不筛窗口、不计分；v1 判级逻辑完全不变，旧四键也原样保留。
    card_tf = config.get("trade")
    card_analysis = cache.get(card_tf, (None, None))[0] if card_tf in cache else None
    if card_analysis is not None:
        card_bars = card_analysis.get("bars") or []
        card_state = card_analysis.get("state") or {}
        card_bsp = card_state.get("bsp_points") or []
        card_trend = card_state.get("trend_bsp_points") or []
        # 口径：开关打开（state.bsp_enabled=True）即下发三级视图，点为空也下发（前端空行写「无」）；
        # 仅开关关闭时不下发，前端据此回退旧四行卡。
        if card_state.get("bsp_enabled"):
            levels["stroke"] = _bsp_level_view(card_bsp, "bi", "5m", card_bars)
            levels["segment"] = _bsp_level_view(card_bsp, "seg", "1d", card_bars)
            levels["trend"] = _bsp_level_view(card_trend, "segseg", "1w", card_bars)

    # 定义模式不硬编码：聚合各级别 analyze 的实际值，优先取操作级别（trade），
    # 避免掩盖数字层走势类型判定的真实结果（digital_strict / research_proxy）。
    trade_tf = config.get("trade")
    if trade_tf in cache:
        definition_mode = cache[trade_tf][0]["meta"].get("definition_mode", "research_proxy")
    else:
        modes = {c[0]["meta"].get("definition_mode", "research_proxy") for c in cache.values()}
        definition_mode = "digital_strict" if "digital_strict" in modes else "research_proxy"

    meta = {
        "schema_version": "chanlun.resonance.v1",
        "symbol": symbol,
        "profile": key,
        "profile_label": config["label"],
        "definition_mode": definition_mode,
        "execution_allowed": False,
        "approximation_loss": list(config["approximation_loss"]),
        "levels": {role: config[role] for role in ROLES},
    }

    trade = levels.get("trade")
    if not trade:
        return {
            "meta": meta,
            "levels": levels,
            "failures": failures,
            "alignment": {
                "verdict": "insufficient_data",
                "score": 0,
                "side": None,
                "checks": [],
                "reasons": ["操作级别数据不可用，无法给出级别结论"],
                "invalidation": ["补齐操作级别数据后重新评估"],
            },
        }

    side = _side(trade)
    checks: List[Dict[str, Any]] = []
    score = 0

    if not side:
        # 操作级别无候选买卖点：不构成级别联立前提，但不应把低级别的观察信号一并否决。
        # 低级别（触发/确认/回看）若存在观察级候选（如类二卖观察），如实纳入 checks，
        # verdict 降为 observe（观察级线索），保证信号「先显示」而非被整体掩盖。
        checks.append(
            _check(
                "trade",
                trade,
                "fail",
                False,
                0,
                f"操作级别 {trade['timeframe']} 无候选买卖点，不构成级别联立前提",
            )
        )
        sub_found = False
        for role in ("confirm", "trigger", "review"):
            view = levels.get(role)
            if not view:
                continue
            sig = view.get("signal")
            if not sig:
                continue
            sub_found = True
            checks.append(
                _check(
                    role,
                    view,
                    "warn",
                    True,
                    0,
                    f"{_ROLE_LABEL[role]} {view['timeframe']} 出现 {sig['label']}"
                    "（观察级线索，不构成操作级别买卖点）",
                )
            )
        reasons = [c["label"] for c in checks]
        if sub_found:
            verdict = "observe"
            invalidation = [
                "操作级别无候选买卖点，低级别信号仅作观察线索",
                "低级别触发只精修时机，不能单独构成操作级别买卖点",
                "等待操作级别出现候选买卖点",
            ]
        else:
            verdict = "no_trade_signal"
            invalidation = ["等待操作级别出现候选买卖点", "结构不清时宁等勿赌"]
        result = {
            "meta": meta,
            "levels": levels,
            "failures": failures,
            "alignment": {
                "verdict": verdict,
                "score": 0,
                "side": None,
                "checks": checks,
                "reasons": reasons,
                "invalidation": invalidation,
            },
        }
        result_cache.save(cache_key, result, kind="resonance")
        return result

    trade_kind = trade["signal"]["kind"]
    trade_tier = _signal_tier(trade_kind)
    trade_weight = _signal_weight(trade_kind)
    if trade_weight is None:
        trade_weight = STRICT_WEIGHT
    score += trade_weight
    checks.append(
        _check(
            "trade",
            trade,
            "ok",
            True,
            trade_weight,
            f"操作级别 {trade['timeframe']} 出现 {trade['signal']['label']}（{trade['signal']['status']}"
            f"·{TIER_CN.get(trade_tier, '')}）",
            trade_tier,
        )
    )

    confirm = levels.get("confirm")
    if confirm:
        agreed = _agrees(confirm, side)
        c_weight = _agree_weight(confirm, side)
        c_tier = _signal_tier(confirm["signal"]["kind"]) if confirm.get("signal") else ("soft" if agreed else None)
        checks.append(
            _check(
                "confirm",
                confirm,
                "ok" if agreed else "fail",
                agreed,
                c_weight,
                f"确认级别 {confirm['timeframe']} {_phrase(confirm, agreed)}",
                c_tier,
            )
        )
        score += c_weight
    else:
        checks.append(_check("confirm", None, "neutral", False, 0, "确认级别无数据"))

    trigger = levels.get("trigger")
    if trigger:
        agreed = _agrees(trigger, side)
        t_weight = _agree_weight(trigger, side)
        t_tier = _signal_tier(trigger["signal"]["kind"]) if trigger.get("signal") else ("soft" if agreed else None)
        checks.append(
            _check(
                "trigger",
                trigger,
                "ok" if agreed else "fail",
                agreed,
                t_weight,
                f"触发级别 {trigger['timeframe']} {_phrase(trigger, agreed)}",
                t_tier,
            )
        )
        score += t_weight
    else:
        checks.append(_check("trigger", None, "neutral", False, 0, "触发级别无数据"))

    review = levels.get("review")
    review_level = "none"
    if review:
        review_level, review_reason = _review_check(review, side)
        if review_level == "reject":
            checks.append(
                _check(
                    "review",
                    review,
                    "fail",
                    False,
                    0,
                    f"回看级别 {review['timeframe']} 拒绝：{review_reason}",
                )
            )
        elif review_level == "observe":
            checks.append(
                _check(
                    "review",
                    review,
                    "warn",
                    False,
                    0,
                    f"回看级别 {review['timeframe']} 降档：{review_reason}",
                )
            )
        elif _agrees(review, side):
            r_weight = _agree_weight(review, side)
            r_tier = _signal_tier(review["signal"]["kind"]) if review.get("signal") else "soft"
            score += r_weight
            checks.append(
                _check(
                    "review",
                    review,
                    "ok",
                    True,
                    r_weight,
                    f"回看级别 {review['timeframe']} {_phrase(review, True)}",
                    r_tier,
                )
            )
        else:
            checks.append(
                _check(
                    "review",
                    review,
                    "warn",
                    False,
                    0,
                    f"回看级别 {review['timeframe']} 未否决（{review['stroke_direction']}），按试探处理",
                )
            )
    else:
        checks.append(_check("review", None, "neutral", False, 0, "回看级别无数据"))

    reasons = [c["label"] for c in checks]

    if review_level == "reject":
        verdict = "conflict"
    elif score >= 4:
        verdict = "resonance"
    elif review_level == "observe":
        verdict = "observe"
    elif score >= 3:
        verdict = "partial"
    else:
        verdict = "weak"

    # 分子口径区分严格/类：整分归一为 int（2.0→2），半分保留（2.5）
    score_out = int(score) if float(score).is_integer() else round(score, 2)
    strict_levels = [c["role"] for c in checks if c.get("tier") == "strict" and c.get("delta", 0) > 0]
    weak_levels = [c["role"] for c in checks if c.get("tier") in ("weak", "soft") and c.get("delta", 0) > 0]

    invalidation = [
        "任一级别出现反向候选买卖点即重新评估",
        "低级别触发只精修时机，不能单独构成操作级别买卖点",
        "结构代理与严格原著定义不等价",
    ]
    result = {
        "meta": meta,
        "levels": levels,
        "failures": failures,
        "alignment": {
            "verdict": verdict,
            "score": score_out,
            "max_score": 4,
            "side": side,
            "score_rule": "严格信号=1 / 类信号=0.5 / 方向兜底=0.5, 满4",
            "tiers": {"strict": strict_levels, "weak": weak_levels},
            "checks": checks,
            "reasons": reasons,
            "invalidation": invalidation,
        },
    }
    result_cache.save(cache_key, result, kind="resonance")
    return result
