# -*- coding: utf-8 -*-
"""公开版选股器：只用本仓库已公开的结构图层产出候选。

定位：``private_ext`` 未安装时 ``/api/screen`` 的回退实现。

判据三个（并集，全部基于公开图层，不含数字层与私有 1/2/3 类买卖点）：
  1. 中枢突破：收盘价上穿最近已确认中枢的 ZG（买）/ 下穿 ZD（卖）；
  2. 线段转折：最近一条已确认线段的终点落在窗口内，方向 up 记买、down 记卖；
  3. 背驰：最近背驰点落在窗口内，bullish 记买、bearish 记卖。

与私有 v7.92 的差异必须如实披露：口径不同、结果不可对账。同一只票在两边
一边命中一边不命中属正常，不是缺陷。
"""
from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence

from . import providers
from .engine import analyze

#: 公开版引擎标识，写进响应，便于前端与客户区分口径
ENGINE_VERSION = "public-structure-1"

#: 默认命中窗口：近 N 根 K 线内出现结构事件即算命中
DEFAULT_WINDOW = 30

#: 行情过期阈值（自然日）：末根 K 线早于 asof 超过该天数即剔除，避免用停更数据选出「陈年转折」
STALE_AFTER_DAYS = 15

#: 事件类型
EVENT_CENTER_BREAKOUT = "center_breakout"
EVENT_SEGMENT_TURN = "segment_turn"
EVENT_DIVERGENCE = "divergence"

_EVENT_LABEL = {
    EVENT_CENTER_BREAKOUT: "中枢突破",
    EVENT_SEGMENT_TURN: "线段转折",
    EVENT_DIVERGENCE: "背驰",
}


def _date_index(bars: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    return {str(b.get("date")): i for i, b in enumerate(bars)}


def _parse_date(value: Any) -> Optional[date]:
    text = str(value or "").strip()[:10].replace("/", "-")
    if len(text) != 10:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _stale_days(last_date: Any, asof: str) -> Optional[int]:
    """末根 K 线距 asof 的自然日差；无法解析时返回 None（不剔除）。"""
    last = _parse_date(last_date)
    ref = _parse_date(asof) or date.today()
    if last is None:
        return None
    return (ref - last).days


def _event(
    code: str,
    bars: Sequence[Dict[str, Any]],
    at_index: int,
    event: str,
    is_buy: bool,
    price: Optional[float],
    detail: str,
) -> Dict[str, Any]:
    bar = bars[at_index] if 0 <= at_index < len(bars) else {}
    date = str(bar.get("date") or "")
    return {
        "code": code,
        "date": date,
        "tag": _EVENT_LABEL.get(event, event),
        "event": event,
        "kind": event,
        "buy_type": "buy" if is_buy else "sell",
        "up": is_buy,
        "price": price if price is not None else bar.get("close"),
        "win": DEFAULT_WINDOW,
        "at_index": at_index,
        "end1_date": date,
        "end2_date": date,
        "detail": detail,
        "structure_score": None,
        "strength_score": None,
        "combined_score": None,
        "execution_allowed": False,
    }


def _center_breakout(code: str, bars: Sequence[Dict[str, Any]], centers: List[Dict[str, Any]],
                     floor: int) -> Optional[Dict[str, Any]]:
    """窗口内最近一次「收盘穿越中枢边界」，穿越当日即事件日。"""
    usable = [
        c for c in centers
        if c.get("zg") is not None and c.get("zd") is not None
        and isinstance(c.get("raw_end"), int) and 0 <= int(c["raw_end"]) < len(bars) - 1
    ]
    if not usable:
        return None
    center = usable[-1]
    zg, zd = float(center["zg"]), float(center["zd"])
    start = max(floor, int(center["raw_end"]) + 1)
    found: Optional[Dict[str, Any]] = None
    for i in range(start, len(bars)):
        prev_close = bars[i - 1].get("close")
        close = bars[i].get("close")
        if prev_close is None or close is None:
            continue
        if float(prev_close) <= zg < float(close):
            found = _event(code, bars, i, EVENT_CENTER_BREAKOUT, True, close,
                           "上穿中枢 ZG={}".format(zg))
        elif float(prev_close) >= zd > float(close):
            found = _event(code, bars, i, EVENT_CENTER_BREAKOUT, False, close,
                           "下穿中枢 ZD={}".format(zd))
    return found


def _segment_turn(code: str, bars: Sequence[Dict[str, Any]], segments: List[Dict[str, Any]],
                  floor: int) -> Optional[Dict[str, Any]]:
    """最近一条已确认线段的终点落在窗口内：up 段终点向上记买，down 段记卖。"""
    usable = [
        s for s in segments
        if s.get("confirmed_at") and isinstance(s.get("end_index"), int)
    ]
    if not usable:
        return None
    segment = usable[-1]
    at_index = int(segment["end_index"])
    if at_index < floor or at_index >= len(bars):
        return None
    is_buy = str(segment.get("direction")) == "up"
    return _event(code, bars, at_index, EVENT_SEGMENT_TURN, is_buy,
                  segment.get("end_price"),
                  "线段方向={}".format(segment.get("direction")))


def _divergence(code: str, bars: Sequence[Dict[str, Any]], divergences: List[Dict[str, Any]],
                floor: int) -> Optional[Dict[str, Any]]:
    """最近一条「成立」的背驰落在窗口内。"""
    index_of = _date_index(bars)
    found: Optional[Dict[str, Any]] = None
    for item in divergences:
        decision = str(item.get("decision") or "").strip().lower()
        if decision in ("", "not_present", "none", "absent"):
            continue
        date = str(item.get("confirmed_at") or item.get("available_at") or "")
        at_index = index_of.get(date)
        if at_index is None or at_index < floor:
            continue
        is_buy = str(item.get("direction")) == "bullish"
        found = _event(code, bars, at_index, EVENT_DIVERGENCE, is_buy,
                       bars[at_index].get("close"),
                       "背驰方向={} decision={}".format(item.get("direction"), decision))
    return found


def detect_events(code: str, result: Dict[str, Any], window: int = DEFAULT_WINDOW) -> List[Dict[str, Any]]:
    """从一次结构分析的 layers 里提取窗口内的结构事件（每类最多一条）。"""
    bars = result.get("bars") or []
    if not bars:
        return []
    layers = result.get("layers") or {}
    floor = max(0, len(bars) - max(1, int(window)))
    events: List[Dict[str, Any]] = []
    for builder, key in (
        (lambda: _center_breakout(code, bars, layers.get("centers") or [], floor), "centers"),
        (lambda: _segment_turn(code, bars, layers.get("segments") or [], floor), "segments"),
        (lambda: _divergence(code, bars, layers.get("divergences") or [], floor), "divergences"),
    ):
        try:
            item = builder()
        except Exception:  # noqa: BLE001 - 单类判据异常不影响其他判据
            item = None
        if item:
            item["win"] = int(window)
            events.append(item)
    events.sort(key=lambda e: int(e.get("at_index") or 0))
    return events


def scan(
    codes: List[str],
    asof: str,
    window: int = DEFAULT_WINDOW,
    source: str = "auto",
    bars_by_code: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """逐票跑公开结构引擎，返回与私有 screener 同顶层形态的结果。"""
    started = time.time()
    hits: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    total = 0
    seen: Dict[str, List[Dict[str, Any]]] = dict(bars_by_code or {})

    for raw in codes:
        code = str(raw).strip()
        if not code:
            continue
        total += 1
        bars = seen.get(code)
        used_source = "cache"
        if not bars:
            try:
                bars, used_source = providers.market_bars(code, "1d", source=source)
            except Exception as exc:  # noqa: BLE001 - 取数失败按票记错
                errors.append({"code": code, "error": "取数失败: {}".format(exc)})
                continue
        if not bars:
            errors.append({"code": code, "error": "无行情数据"})
            continue
        # 行情过期门：停更标的不参与，否则会用多年前的「最后 30 根」选出陈年转折。
        age = _stale_days(bars[-1].get("date"), asof)
        if age is not None and age > STALE_AFTER_DAYS:
            rejected.append({
                "code": code,
                "reason": "行情过期 {} 天（末根 {}）".format(age, bars[-1].get("date")),
                "as_of": bars[-1].get("date"),
            })
            continue
        seen[code] = bars
        try:
            result = analyze(bars, symbol=code, timeframe="1d", source=used_source)
        except Exception as exc:  # noqa: BLE001 - 分析失败按票记错
            errors.append({"code": code, "error": "结构分析失败: {}".format(exc)})
            continue

        events = detect_events(code, result, window=window)
        if not events:
            rejected.append({
                "code": code,
                "reason": "近 {} 根无中枢突破/线段转折/背驰".format(window),
                "as_of": (result.get("meta") or {}).get("as_of"),
            })
            continue
        hits.extend(events)

    hits.sort(key=lambda item: (item.get("code") or "", item.get("at_index") or 0))
    payload: Dict[str, Any] = {
        "asof": asof,
        "total": total,
        "hits": hits,
        "rejected": rejected,
        "observed": [],
        "observed_count": 0,
        "errors": errors,
        "elapsed": round(time.time() - started, 1),
        "resonance": [],
        "sequence": [],
        "replication": {
            "criterion": "public-structure: 无父子链复制（私有层功能）",
            "groups": [],
            "summary": {"groups": 0, "copy_groups": 0, "multi_no_copy_groups": 0, "single_chains": 0},
        },
        "layer_summary": {"双层": 0, "单层": len({h["code"] for h in hits}), "total": len(hits)},
        "engine_version": ENGINE_VERSION,
        "engine": "public",
        "term1_gate_stats": {},
        "degraded_count": 0,
        "degraded_codes": [],
    }
    _attach_scoring(payload, seen)
    return payload


def _attach_scoring(payload: Dict[str, Any], bars_by_code: Dict[str, List[Dict[str, Any]]]) -> None:
    """尽力回填打分元数据；公开版不承诺有分，缺依赖时保持 available=False。"""
    try:
        from .ranking import apply_to_result

        apply_to_result(payload, bars_by_code=bars_by_code or None)
    except Exception as exc:  # noqa: BLE001 - 打分不可用不影响命中明细
        payload["scoring"] = {
            "version": "public",
            "available": False,
            "requested": len(payload.get("hits") or []),
            "scored": 0,
            "reason": "公开版打分不可用: {}".format(exc),
            "execution_allowed": False,
        }
