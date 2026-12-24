"""Deterministic Chanlun research-proxy engine with auditable evidence.

This module intentionally does not claim strict original-text equivalence and
does not produce executable trading instructions.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from . import __version__
from .result_cache import bars_fingerprint, version as cache_version
from .signal_tiers import standard_of, tier_of

import logging

_logger = logging.getLogger(__name__)

_CACHE_LOG_ON = os.environ.get("CHANLUN_CACHE_LOG", "1") != "0"


def _cache_log(layer: str, key: Any, hit: bool, t0: float,
               symbol: str = "-", timeframe: str = "-") -> None:
    """缓存取数埋点：只记短哈希，不落 key 原文/数据/路径。"""
    if not _CACHE_LOG_ON:
        return
    try:
        short = hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:12]
        _logger.info(
            "cache.lookup layer=%s key=%s hit=%d us=%d sym=%s tf=%s",
            layer, short, 1 if hit else 0,
            int((time.perf_counter() - t0) * 1e6),
            str(symbol or "-"), str(timeframe or "-"),
        )
    except Exception:  # noqa: BLE001 - 埋点不得影响主流程
        pass


# D-03（2026-12-15 用户拍板）：响应记录复权口径，取值 none / qfq / unknown。
# 依据各源实际行为：baostock adjustflag=3 不复权、tencent day 优先不复权、
# eastmoney 前复权、local 入库口径未核实。
# 实际 meta.source 是聚合后的具体来源名（baostock_free_raw / tencent_public /
# tencent_public_fallback / local_screen / eastmoney_mcp_qfq / user_csv），
# 故按前缀匹配，而非按入参的 4 值精确匹配。
_ADJUST_MODE_PREFIX = (
    ("eastmoney", "qfq"),
    ("baostock", "none"),
    ("tencent", "none"),
    ("local", "unknown"),
)


def _adjust_mode(source: str) -> str:
    """把实际数据源名归一到复权口径：none / qfq / unknown。

    D-03b：providers 在腾讯走 `qfqday` 兜底时把 used 标为 `*_qfqday`，
    此处优先识别该后缀，避免把前复权数据标成 none。
    """
    text = str(source or "").strip().lower()
    if "qfqday" in text:
        return "qfq"
    for prefix, mode in _ADJUST_MODE_PREFIX:
        if text.startswith(prefix):
            return mode
    return "unknown"


class DataQualityError(ValueError):
    """Raised when OHLCV input cannot pass the fail-closed quality gate."""


# P1 结构层快照写库连接：进程内单连接（每进程一份，多进程各自独立），加锁串行化。
# 惰性创建；建库失败时置 False 表示本进程放弃写库（静默降级，不影响主流程）。
_STORE_CONN: Any = None
_STORE_LOCK = threading.Lock()


def _store_conn() -> Any:
    """返回 store 写连接（进程内缓存）。不可用时抛异常，由调用方 try/except 降级。"""
    global _STORE_CONN
    with _STORE_LOCK:
        if _STORE_CONN is False:
            raise RuntimeError("store disabled")
        if _STORE_CONN is None:
            try:
                from private_ext.store import connect, init_schema
                conn = connect()
                init_schema(conn)
            except Exception:
                # 库不可用（缺依赖/盘满/权限）→ 本进程彻底放弃写库，避免每次分析重试
                _STORE_CONN = False
                raise
            _STORE_CONN = conn
        return _STORE_CONN


# 计算层缓存：analyze 对同一份 K 线是纯函数，命中即复用整个结果对象。
# key = (symbol, timeframe, f"{source}|{source_requested or ''}", input_digest, cache_version(), bsp)；结果只读，调用方不得原地修改。
_ANALYZE_CACHE: "OrderedDict[Tuple[str, str, str, str], Dict[str, Any]]" = OrderedDict()


def _env_int(name: str, default: int) -> int:
    """环境变量读整数：非法值回退默认，避免 import 期直接抛错让服务起不来。"""
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# 扫描尾部结构分要按 (code, side) 批量算，443 个不同 digest 打 24 槽 LRU 命中率极低：
# 实测 24 槽 finalize 35.3s / 1024 槽 34.0s（同票涨跌两条链复用同一份分析）。
# 单票结果常驻约 2–6MB（全历史 5000 根），1024 槽理论上界偏大，故 finalize 入口/出口
# 会清一次缓存（见 screener_v792._clear_analyze_cache），把任务级占用限制在本任务内。
_ANALYZE_CACHE_MAX = _env_int("CHANLUN_ANALYZE_CACHE_MAX", 1024)
_ANALYZE_CACHE_LOCK = threading.Lock()


def _bsp_enabled() -> bool:
    """chan.py 结构层买卖点开关：生产默认 1（2026-12-02 用户裁定打开；设 0 可关闭）。"""
    return os.environ.get("CHAN_BSP_ENABLED", "1") == "1"


def clear_analyze_cache() -> None:
    with _ANALYZE_CACHE_LOCK:
        _ANALYZE_CACHE.clear()


# 结构层独立请求结果入库（2026-12-14）：analyze() 完整结果按缓存键存 analysis_result 表，
# 同一份 K 线的重复请求（服务重启 / 多进程 / 重复打开详情页、共振页）先读库。
# CHANLUN_ANALYZE_DB=0 关闭；CHANLUN_STORE=0（预热子进程）同样不写库，沿用单写者约束。
_ANALYZE_DB_ENABLED = os.environ.get("CHANLUN_ANALYZE_DB", "1") != "0"
_ANALYZE_DB_PRUNE_INTERVAL = 3600
_last_analyze_db_prune = 0.0


def _analyze_db_on() -> bool:
    return _ANALYZE_DB_ENABLED and os.environ.get("CHANLUN_STORE", "1") != "0"


def _analyze_db_key(key: Tuple[Any, ...]) -> str:
    raw = "|".join(str(x) for x in key)
    return "an:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def _analyze_db_load(db_key: str) -> Optional[Dict[str, Any]]:
    if not _analyze_db_on():
        return None
    try:
        from private_ext import store as _store

        from .analysis_payload import restore_analysis_payload

        conn = _store_conn()
        with _STORE_LOCK:
            doc = _store.load_analysis_result(conn, db_key)
        return restore_analysis_payload(doc) if isinstance(doc, dict) else None
    except Exception:  # noqa: BLE001 - 读库失败退内存/重算
        return None


def _analyze_db_save(db_key: str, result: Dict[str, Any], symbol: str,
                     timeframe: str) -> None:
    global _last_analyze_db_prune
    if not _analyze_db_on():
        return
    try:
        import time as _time

        from private_ext import store as _store

        from .analysis_payload import compact_analysis_payload

        conn = _store_conn()
        meta = result.get("meta") if isinstance(result.get("meta"), dict) else {}
        stored = compact_analysis_payload(result)
        with _STORE_LOCK:
            _store.save_analysis_result(
                conn, db_key, stored, kind="analyze", code=str(symbol or ""),
                tf=str(timeframe or ""), asof=str(meta.get("as_of") or ""),
                engine_ver=str(__version__))
        now = _time.time()
        if now - _last_analyze_db_prune >= _ANALYZE_DB_PRUNE_INTERVAL:
            _last_analyze_db_prune = now
            with _STORE_LOCK:
                _store.prune_analysis_results(conn)
    except Exception:  # noqa: BLE001 - 写库失败不影响分析结果
        pass


def normalize_bars(raw_bars: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Normalize common OHLCV aliases and enforce a strict chronological gate."""
    if not raw_bars:
        raise DataQualityError("没有可分析的 K 线")
    bars: List[Dict[str, Any]] = []
    previous_time: Any = None
    volume_rows = 0
    append = bars.append
    isfinite = math.isfinite
    fromisoformat = datetime.fromisoformat
    _round = round
    for index, raw in enumerate(raw_bars):
        row = index + 1
        value = raw.get("date", raw.get("time", raw.get("datetime")))
        date = value.strip() if type(value) is str else str(value or "").strip()
        if not date:
            raise DataQualityError("第 {} 行缺少 date/time/datetime".format(row))
        try:
            parsed = fromisoformat(date.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DataQualityError("第 {} 行时间不是 ISO-8601: {}".format(row, date)) from exc
        if previous_time is not None and parsed <= previous_time:
            raise DataQualityError("时间必须严格递增；第 {} 行出现重复或倒序".format(row))
        previous_time = parsed
        value = raw.get("open", raw.get("o"))
        try:
            open_ = float(value)
        except (TypeError, ValueError) as exc:
            raise DataQualityError("第 {} 行 {} 不是有效数字".format(row, "open")) from exc
        if not isfinite(open_):
            raise DataQualityError("第 {} 行 {} 不是有限数字".format(row, "open"))
        value = raw.get("high", raw.get("h"))
        try:
            high = float(value)
        except (TypeError, ValueError) as exc:
            raise DataQualityError("第 {} 行 {} 不是有效数字".format(row, "high")) from exc
        if not isfinite(high):
            raise DataQualityError("第 {} 行 {} 不是有限数字".format(row, "high"))
        value = raw.get("low", raw.get("l"))
        try:
            low = float(value)
        except (TypeError, ValueError) as exc:
            raise DataQualityError("第 {} 行 {} 不是有效数字".format(row, "low")) from exc
        if not isfinite(low):
            raise DataQualityError("第 {} 行 {} 不是有限数字".format(row, "low"))
        value = raw.get("close", raw.get("c"))
        try:
            close = float(value)
        except (TypeError, ValueError) as exc:
            raise DataQualityError("第 {} 行 {} 不是有效数字".format(row, "close")) from exc
        if not isfinite(close):
            raise DataQualityError("第 {} 行 {} 不是有限数字".format(row, "close"))
        value = raw.get("volume", raw.get("v"))
        if value is None or value == "":
            volume = None
        else:
            try:
                volume = float(value)
            except (TypeError, ValueError) as exc:
                raise DataQualityError("第 {} 行 {} 不是有效数字".format(row, "volume")) from exc
            if not isfinite(volume):
                raise DataQualityError("第 {} 行 {} 不是有限数字".format(row, "volume"))
        if min(open_, high, low, close) <= 0:
            raise DataQualityError("第 {} 行价格必须大于 0".format(row))
        if volume is not None and volume < 0:
            raise DataQualityError("第 {} 行成交量不能为负".format(row))
        if not (low <= min(open_, close) <= max(open_, close) <= high):
            raise DataQualityError("第 {} 行不满足 low <= open/close <= high".format(row))
        if volume is not None:
            volume_rows += 1
        scaled = open_ * 1000000.0
        if not (scaled.is_integer() and open_ == scaled / 1000000.0):
            open_ = _round(open_, 6)
        scaled = high * 1000000.0
        if not (scaled.is_integer() and high == scaled / 1000000.0):
            high = _round(high, 6)
        scaled = low * 1000000.0
        if not (scaled.is_integer() and low == scaled / 1000000.0):
            low = _round(low, 6)
        scaled = close * 1000000.0
        if not (scaled.is_integer() and close == scaled / 1000000.0):
            close = _round(close, 6)
        if volume is not None:
            scaled = volume * 1000000.0
            if not (scaled.is_integer() and volume == scaled / 1000000.0):
                volume = _round(volume, 6)
        append(
            {
                "id": "bar:{}".format(index),
                "index": index,
                "date": date,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
            }
        )
    coverage = volume_rows / len(bars)
    warnings = []
    if len(bars) < 30:
        warnings.append("少于 30 根 K 线，结构仅供预览")
    if coverage < 1:
        warnings.append("成交量覆盖率为 {:.1%}，量能证据可能不可用".format(coverage))
    return bars, {
        "status": "warn" if warnings else "pass",
        "row_count": len(bars),
        "volume_coverage": round(coverage, 4),
        "warnings": warnings,
    }


def _ema(values: Sequence[float], period: int) -> List[float]:
    factor = 2.0 / (period + 1)
    current = values[0]
    output = []
    for value in values:
        current = value * factor + current * (1 - factor)
        output.append(current)
    return output


def macd(closes: Sequence[float]) -> Dict[str, List[float]]:
    fast = _ema(closes, 12)
    slow = _ema(closes, 26)
    dif = [a - b for a, b in zip(fast, slow)]
    dea = _ema(dif, 9)
    hist = [(a - b) * 2 for a, b in zip(dif, dea)]
    return {
        "dif": [round(x, 6) for x in dif],
        "dea": [round(x, 6) for x in dea],
        "hist": [round(x, 6) for x in hist],
    }


def merge_inclusion(bars: Sequence[Dict[str, Any]], timeframe: str) -> List[Dict[str, Any]]:
    first = dict(bars[0])
    first.update({"id": "merged:{}:0".format(timeframe), "raw_start": 0, "raw_end": 0, "direction": "flat"})
    merged = [first]
    direction = "up"
    for raw_index, bar in enumerate(bars[1:], 1):
        last = merged[-1]
        contains = last["high"] >= bar["high"] and last["low"] <= bar["low"]
        contained = bar["high"] >= last["high"] and bar["low"] <= last["low"]
        if contains or contained:
            if direction == "up":
                last["high"] = max(last["high"], bar["high"])
                last["low"] = max(last["low"], bar["low"])
            else:
                last["high"] = min(last["high"], bar["high"])
                last["low"] = min(last["low"], bar["low"])
            last["close"] = bar["close"]
            last["date"] = bar["date"]
            if last["volume"] is None or bar["volume"] is None:
                last["volume"] = None
            else:
                last["volume"] = round(last["volume"] + bar["volume"], 6)
            last["raw_end"] = raw_index
            last["direction"] = direction
        else:
            direction = "up" if bar["high"] > last["high"] else "down"
            item = dict(bar)
            item.update(
                {
                    "id": "merged:{}:{}".format(timeframe, len(merged)),
                    "raw_start": raw_index,
                    "raw_end": raw_index,
                    "direction": direction,
                }
            )
            merged.append(item)
    return merged


def find_fractals(merged: Sequence[Dict[str, Any]], timeframe: str) -> List[Dict[str, Any]]:
    candidates = []
    for index in range(1, len(merged) - 1):
        before, current, after = merged[index - 1], merged[index], merged[index + 1]
        kind = None
        price = None
        if (
            current["high"] > before["high"]
            and current["high"] > after["high"]
            and current["low"] > before["low"]
            and current["low"] > after["low"]
        ):
            kind, price = "top", current["high"]
        elif (
            current["low"] < before["low"]
            and current["low"] < after["low"]
            and current["high"] < before["high"]
            and current["high"] < after["high"]
        ):
            kind, price = "bottom", current["low"]
        if kind:
            candidates.append(
                {
                    "kind": kind,
                    "merged_index": index,
                    "raw_index": current["raw_end"],
                    "price": price,
                    "confirmed_at": after["date"],
                    "available_at": after["date"],
                }
            )
    cleaned: List[Dict[str, Any]] = []
    for item in candidates:
        if cleaned and cleaned[-1]["kind"] == item["kind"]:
            more_extreme = (
                item["kind"] == "top" and item["price"] > cleaned[-1]["price"]
            ) or (item["kind"] == "bottom" and item["price"] < cleaned[-1]["price"])
            if more_extreme:
                cleaned[-1] = item
        else:
            cleaned.append(item)
    for index, item in enumerate(cleaned):
        item["id"] = "fractal:{}:{}".format(timeframe, index)
        item["price"] = round(item["price"], 6)
    return cleaned


def _linear_metrics(values: Sequence[float]) -> Dict[str, float]:
    size = len(values)
    if size < 2:
        return {"slope": 0.0, "rsq": 0.0, "snr": 0.0, "accel": 0.0}
    mean_x = (size - 1) / 2.0
    mean_y = sum(values) / size
    denominator = sum((x - mean_x) ** 2 for x in range(size)) or 1.0
    slope = sum((x - mean_x) * (value - mean_y) for x, value in enumerate(values)) / denominator
    fitted = [mean_y + slope * (x - mean_x) for x in range(size)]
    residual = sum((value - fit) ** 2 for value, fit in zip(values, fitted))
    total = sum((value - mean_y) ** 2 for value in values)
    rsq = 1 - residual / total if total else 1.0
    noise = math.sqrt(residual / size) if residual > 0 else 0.0
    snr = abs(slope) / noise if noise else abs(slope) * size
    midpoint = max(2, size // 2)
    first_slope = (values[midpoint - 1] - values[0]) / max(1, midpoint - 1)
    second_slope = (values[-1] - values[midpoint - 1]) / max(1, size - midpoint)
    return {
        "slope": round(slope, 6),
        "rsq": round(max(0.0, min(1.0, rsq)), 6),
        "snr": round(snr, 6),
        "accel": round(second_slope - first_slope, 6),
    }


def _stroke_power(
    bars: Sequence[Dict[str, Any]],
    raw_start: int,
    raw_end: int,
    direction: str,
    hist: Sequence[float],
) -> Dict[str, Any]:
    closes = [bar["close"] for bar in bars[raw_start : raw_end + 1]]
    metrics = _linear_metrics(closes)
    signed_hist = hist[raw_start : raw_end + 1]
    macd_area = sum(value for value in signed_hist if value > 0) if direction == "up" else abs(
        sum(value for value in signed_hist if value < 0)
    )
    volumes = [bar["volume"] for bar in bars[raw_start : raw_end + 1] if bar["volume"] is not None]
    start = closes[0]
    price_power = abs(closes[-1] - start) / start if start else 0.0
    return {
        "power_price": round(price_power, 6),
        "power_volume": round(sum(volumes), 6) if volumes else None,
        "macd_area": round(macd_area, 6),
        **metrics,
    }


def build_strokes(
    fractals: Sequence[Dict[str, Any]],
    merged: Sequence[Dict[str, Any]],
    bars: Sequence[Dict[str, Any]],
    hist: Sequence[float],
    timeframe: str,
    min_gap: int = 4,
) -> List[Dict[str, Any]]:
    if len(fractals) < 2:
        return []
    points = [fractals[0]]
    for item in fractals[1:]:
        last = points[-1]
        if item["kind"] == last["kind"]:
            more_extreme = (
                item["kind"] == "top" and item["price"] > last["price"]
            ) or (item["kind"] == "bottom" and item["price"] < last["price"])
            if more_extreme:
                points[-1] = item
        elif item["merged_index"] - last["merged_index"] >= min_gap:
            points.append(item)
    strokes = []
    for index, (start, end) in enumerate(zip(points, points[1:])):
        direction = "up" if start["kind"] == "bottom" else "down"
        raw_start = merged[start["merged_index"]]["raw_start"]
        raw_end = merged[end["merged_index"]]["raw_end"]
        strokes.append(
            {
                "id": "stroke:{}:{}".format(timeframe, index),
                "direction": direction,
                "start_fractal_id": start["id"],
                "end_fractal_id": end["id"],
                "start_index": start["raw_index"],
                "end_index": end["raw_index"],
                "start_price": start["price"],
                "end_price": end["price"],
                "raw_start": raw_start,
                "raw_end": raw_end,
                "confirmed_at": end["confirmed_at"],
                "available_at": end["available_at"],
                "power": _stroke_power(bars, raw_start, raw_end, direction, hist),
            }
        )
    return strokes


def build_segments(strokes: Sequence[Dict[str, Any]], timeframe: str) -> List[Dict[str, Any]]:
    """Build a deliberately conservative fixed-three-stroke segment proxy."""
    segments = []
    start = 0
    while start + 2 < len(strokes):
        group = list(strokes[start : start + 3])
        first, last = group[0], group[-1]
        segments.append(
            {
                "id": "segment:{}:{}".format(timeframe, len(segments)),
                "definition_mode": "segment_proxy",
                "method": "fixed_3_stroke_proxy",
                "direction": first["direction"],
                "stroke_ids": [item["id"] for item in group],
                "start_index": first["start_index"],
                "end_index": last["end_index"],
                "start_price": first["start_price"],
                "end_price": last["end_price"],
                "raw_start": first["raw_start"],
                "raw_end": last["raw_end"],
                "confirmed_at": last["confirmed_at"],
                "available_at": last["available_at"],
                "power": last["power"],
                "approximation_loss": [
                    "未实现特征序列分型递归",
                    "未区分线段破坏的第一/第二种情况",
                    "仅可作可视研究代理",
                ],
            }
        )
        start += 3
    return segments


def build_centers(items: Sequence[Dict[str, Any]], timeframe: str, unit_type: str) -> List[Dict[str, Any]]:
    centers = []
    for start in range(0, len(items) - 2):
        group = list(items[start : start + 3])
        highs = [max(item["start_price"], item["end_price"]) for item in group]
        lows = [min(item["start_price"], item["end_price"]) for item in group]
        zg, zd = min(highs), max(lows)
        if zd > zg:
            continue
        centers.append(
            {
                "id": "center:{}:{}:{}".format(timeframe, unit_type, len(centers)),
                "unit_type": unit_type,
                "component_ids": [item["id"] for item in group],
                "zd": round(zd, 6),
                "zg": round(zg, 6),
                "gg": round(max(highs), 6),
                "dd": round(min(lows), 6),
                "raw_start": group[0]["raw_start"],
                "raw_end": group[-1]["raw_end"],
                "confirmed_at": group[-1]["confirmed_at"],
                "available_at": group[-1]["available_at"],
                "definition_mode": "center_overlap_proxy",
                "approximation_loss": [] if unit_type == "stroke" else ["组成单元为 segment_proxy"],
            }
        )
    return centers


def _weaker(current: Any, previous: Any) -> Any:
    if current is None or previous in (None, 0):
        return None
    return current < previous * 0.9


def build_divergence(items: Sequence[Dict[str, Any]], timeframe: str) -> List[Dict[str, Any]]:
    if len(items) < 3:
        return []
    direction = items[-1]["direction"]
    same = [item for item in items if item["direction"] == direction]
    if len(same) < 2:
        return []
    previous, current = same[-2], same[-1]
    new_extreme = current["end_price"] > previous["end_price"] if direction == "up" else current["end_price"] < previous["end_price"]
    base_weaker = _weaker(current["power"]["macd_area"], previous["power"]["macd_area"])
    baseline_flag = bool(new_extreme and base_weaker)
    metric_names = ["power_price", "power_volume", "snr", "slope", "rsq", "accel"]
    votes = {}
    for name in metric_names:
        current_value = abs(current["power"].get(name)) if current["power"].get(name) is not None else None
        previous_value = abs(previous["power"].get(name)) if previous["power"].get(name) is not None else None
        votes[name] = _weaker(current_value, previous_value)
    available_votes = [value for value in votes.values() if value is not None]
    weak_votes = sum(1 for value in available_votes if value)
    u1_supports = bool(new_extreme and available_votes and weak_votes > len(available_votes) / 2)
    side = "bearish" if direction == "up" else "bullish"
    decision = "candidate" if baseline_flag else "not_present"
    return [
        {
            "id": "divergence:{}:0".format(timeframe),
            "direction": side,
            "unit_type": "segment_proxy" if current["id"].startswith("segment:") else "stroke",
            "compared_ids": [previous["id"], current["id"]],
            "new_extreme": new_extreme,
            "baseline": {
                "method": "same_direction_macd_area_10pct",
                "previous": previous["power"]["macd_area"],
                "current": current["power"]["macd_area"],
                "weaker": base_weaker,
                "supports_candidate": baseline_flag,
            },
            "u1": {
                "method": "multi_angle_majority_vote",
                "role": "optional_evidence_only",
                "votes": votes,
                "weaker_votes": weak_votes,
                "available_votes": len(available_votes),
                "supports_candidate": u1_supports,
            },
            "decision": decision,
            "confirmed_at": current["confirmed_at"],
            "available_at": current["available_at"],
            "invalidation": "后续走势不再创新极值，或力度衰减条件不成立",
        }
    ]


def _layers_from_digital(
    bars: Sequence[Dict[str, Any]],
    merged: Sequence[Dict[str, Any]],
    hist: Sequence[float],
    timeframe: str,
    include_second_bs: bool = True,
) -> Dict[str, Any]:
    """结构层全套 chan.py 原版：笔/线段/线段中枢/走势类型/二类点均来自 vendor。

    2026-12-17 用户裁定：结构层与原设计初衷对齐，全套 chan.py 原版
    （笔=bi_list、线段=seg_list、中枢=segzs_list）；数字层（origin_pool 等）
    仍走生产 FML 笔，两条路径分开。
    返回 {'strokes','segments','centers','structure_kind','structure_reason','second_bs'}。
    chan.py 私有层缺失时返回 None，调用方走原 research_proxy 路径（保持向后兼容）。
    索引口径: chan.py klu.idx = 原始K线绝对索引，与 bars[].index 天然对齐。
    """
    from .private_loader import load

    chan_segseg = load("p21_engine.chan_segseg")
    if chan_segseg is None:
        # 私有层缺失时降级：返回 None，调用方走原 research_proxy 路径（保持向后兼容）
        return None
    try:
        raw = chan_segseg.chan_structure(
            list(bars), timeframe, with_bsp=include_second_bs
        )
    except Exception:  # noqa: BLE001 - chan.py 异常时降级，不中断分析
        _logger.warning("chan.py structure layers failed, fallback to proxy", exc_info=True)
        return None
    if raw is None:
        return None
    last = len(bars) - 1
    # raw_index -> merged_index 映射(merged_bars 渲染层对齐用)
    raw2merged: Dict[int, int] = {}
    for mi, mb in enumerate(merged):
        for ri in range(mb["raw_start"], mb["raw_end"] + 1):
            raw2merged[ri] = mi

    def _avail(raw_idx: int) -> str:
        return bars[min(raw_idx + 1, last)]["date"]

    # ---- 笔 strokes(chan.py bi_list) ----
    strokes: List[Dict[str, Any]] = []
    for i, p in enumerate(raw["strokes"]):
        p0, p1 = p["start_index"], p["end_index"]
        direction = p["direction"]
        strokes.append(
            {
                "id": "stroke:{}:{}".format(timeframe, i),
                "direction": direction,
                "start_fractal_id": "pen:{}:{}".format(timeframe, p0),
                "end_fractal_id": "pen:{}:{}".format(timeframe, p1),
                "start_index": p0,
                "end_index": p1,
                "start_merged_index": raw2merged.get(p0, 0),
                "end_merged_index": raw2merged.get(p1, 0),
                "start_price": p["start_price"],
                "end_price": p["end_price"],
                "raw_start": p0,
                "raw_end": p1,
                "confirmed_at": _avail(p1),
                "available_at": _avail(p1),
                "power": _stroke_power(bars, p0, p1, direction, hist),
            }
        )

    def _strokes_in(a: int, b: int) -> List[str]:
        return [s["id"] for s in strokes if a <= s["start_index"] and s["end_index"] <= b]

    # ---- 线段 segments(chan.py seg_list, 特征序列) ----
    segments: List[Dict[str, Any]] = []
    for i, s in enumerate(raw["segments"]):
        s0, s1 = s["start_index"], s["end_index"]
        direction = s["direction"]
        segments.append(
            {
                "id": "segment:{}:{}".format(timeframe, i),
                "definition_mode": "segment_feature_sequence",
                "method": "chanpy_seg",
                "direction": direction,
                "stroke_ids": _strokes_in(s0, s1),
                "start_index": s0,
                "end_index": s1,
                "start_price": s["start_price"],
                "end_price": s["end_price"],
                "raw_start": s0,
                "raw_end": s1,
                "confirmed_at": _avail(s1),
                "available_at": _avail(s1),
                "power": _stroke_power(bars, s0, s1, direction, hist),
                "approximation_loss": [],
            }
        )

    # ---- 中枢 centers(chan.py segzs_list, 线段级) ----
    centers: List[Dict[str, Any]] = []
    for i, c in enumerate(raw["centers"]):
        raw_start = c["raw_start"]
        raw_end = c["raw_end"]
        comp = [
            sg["id"]
            for sg in segments
            if raw_start <= sg["start_index"] and sg["end_index"] <= raw_end
        ]
        centers.append(
            {
                "id": "center:{}:segment:{}".format(timeframe, i),
                "unit_type": "segment",
                "component_ids": comp,
                "zd": c["zd"],
                "zg": c["zg"],
                "gg": c["gg"],
                "dd": c["dd"],
                "raw_start": raw_start,
                "raw_end": raw_end,
                "confirmed_at": _avail(raw_end),
                "available_at": _avail(raw_end),
                "definition_mode": "center_strict_zdzg",
                "approximation_loss": [],
            }
        )

    # ---- 严格二买/二卖(chan.py 笔级 BSP type='2') ----
    second_bs: List[Dict[str, Any]] = []
    for b in raw.get("second_bs") or []:
        b_idx = b["index"]
        second_bs.append(
            {
                "id": "second_bs:{}:{}".format(timeframe, b_idx),
                "kind": b["kind"],
                "side": b["side"],
                "signal": b["signal"],
                "index": b_idx,
                "price": b["price"],
                "confirmed_at": _avail(b_idx),
                "available_at": _avail(b_idx),
                "zs_count": b.get("zs_count", 0),
                "definition_mode": "chanpy_bsp2",
                "approximation_loss": [],
            }
        )

    return {
        "strokes": strokes,
        "segments": segments,
        "centers": centers,
        "structure_kind": raw["structure_kind"],
        "structure_reason": raw["structure_reason"],
        "second_bs": second_bs,
    }


def _structure_state(
    bars: Sequence[Dict[str, Any]],
    strokes: Sequence[Dict[str, Any]],
    centers: Sequence[Dict[str, Any]],
    structure_kind: str | None = None,
) -> Tuple[str, Any, List[str]]:
    if len(bars) < 30:
        return "insufficient_history", None, ["补足至少 30 根同口径 K 线"]
    current_center = centers[-1] if centers else None
    close = bars[-1]["close"]
    # 走势类型由 chan.py 线段中枢判定（结构层全套 chan.py 原版）:
    #   盘整 → center_oscillation; 趋势 → 按中枢移动方向定涨跌。
    if structure_kind == "盘整":
        state = "center_oscillation"
    elif len(centers) >= 2:
        a, b = centers[-2], centers[-1]
        state = "trend_up" if (b["zg"] > a["zg"] and b["zd"] > a["zd"]) else "trend_down"
    elif current_center:
        if current_center["zd"] <= close <= current_center["zg"]:
            state = "center_oscillation"
        elif close > current_center["zg"]:
            state = "trend_up"
        else:
            state = "trend_down"
    elif strokes:
        state = "trend_up" if strokes[-1]["direction"] == "up" else "trend_down"
    else:
        state = "unknown"
    invalidation = ["结构对象只在 available_at 之后可用", "走势类型由 chan.py 线段中枢判定(两中枢趋势=一卖)"]
    return state, current_center, invalidation


def _bsp_points_of(
    bars: Sequence[Dict[str, Any]], timeframe: str
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Any]:
    """调用 chan.py 结构层 BSP 入口；返回 (笔级+线段级明细, 走势级明细, 结构元数据)。

    私有层不可用时返回空 + None（降级不报错）。一次流水线同时产出多级，避免重复计算。
    """
    from .private_loader import load

    chan_segseg = load("p21_engine.chan_segseg")
    if chan_segseg is None:
        return [], [], None
    try:
        detail, trend, chan = chan_segseg.bsp_points_chan(list(bars), timeframe)
        return list(detail or []), list(trend or []), (dict(chan) if chan else None)
    except Exception:
        return [], [], None


# 首轮映射（用户 2026-12-01 裁定）：1/2/2s 映射；1p、3a、3b 不映射，仅明细可见。
_BSP_SIGNAL_KIND = {
    "1": "B1_candidate",
    "2": "B2_strict",
    "2s": "B2_oscillation",
}
_BSP_LABEL = {
    "B1_candidate": "一买候选",
    "S1_candidate": "一卖候选",
    "B2_strict": "严格二买",
    "S2_strict": "严格二卖",
    "B2_oscillation": "类二买观察",
    "S2_oscillation": "类二卖观察",
}


def _bsp_to_signals(
    points: Sequence[Dict[str, Any]],
    bars: Sequence[Dict[str, Any]],
    timeframe: str,
) -> List[Dict[str, Any]]:
    """BSP 明细 → candidate_signals：只取最近 30 根；1p/3a/3b 跳过。

    注：卡片「最近买卖点」从完整 bsp 列表取，不依赖本函数；此处的 30 根截断仅为
    保持选股评分（structure_score / 链 C 候选）与改动前逐字段一致而恢复。
    """
    if not points or not bars:
        return []
    index_of: Dict[str, int] = {}
    for i, bar in enumerate(bars):
        index_of.setdefault(bar["date"], i)
    recent_floor = len(bars) - 30
    signals: List[Dict[str, Any]] = []
    seen = set()
    for point in points:
        bsp_type = point.get("type")
        base = _BSP_SIGNAL_KIND.get(bsp_type)
        if base is None:
            continue
        at_index = index_of.get(point.get("date"))
        if at_index is None or at_index < recent_floor:
            continue
        is_buy = bool(point.get("is_buy"))
        kind = base if is_buy else base.replace("B", "S", 1)
        key = (at_index, kind)
        if key in seen:
            continue
        seen.add(key)
        signals.append(
            {
                "id": "signal:{}:bsp:{}:{}".format(timeframe, at_index, bsp_type),
                "label": _BSP_LABEL[kind],
                "kind": kind,
                "tier": tier_of(kind),
                "standard": standard_of(kind),
                "at_index": at_index,
                "price": point.get("price"),
                "evidence_ids": [point.get("evidence_id")],
                "status": "research_candidate",
                "action": "NO_ACTION",
            }
        )
    return signals


def _bsp_state_points(points: Sequence[Dict[str, Any]], limit: int = 200) -> List[Dict[str, Any]]:
    """state.bsp_points：全部明细按日期倒序，上限 limit 条。"""
    if not points:
        return []
    ordered = sorted(
        points,
        key=lambda p: (p.get("date") or "", p.get("level") or "", p.get("bi_idx") or 0),
        reverse=True,
    )
    return list(ordered[:limit])


def analyze(
    raw_bars: Sequence[Dict[str, Any]],
    symbol: str = "LOCAL",
    timeframe: str = "1d",
    source: str = "user_csv",
    bsp_override: Optional[Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Any]] = None,
    source_requested: Optional[str] = None,
) -> Dict[str, Any]:
    bars, quality = normalize_bars(raw_bars)
    canonical = json.dumps(bars, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    input_digest = hashlib.sha256(canonical).hexdigest()
    if bsp_override is not None:
        # 外部注入的 BSP（共振页复用结构分父级）：结果里 chan 为空，与自算结果不同，
        # 不能进 _ANALYZE_CACHE，否则后续正常分析会命中「无图1数据」的版本。
        return _analyze_normalized(
            bars, quality, input_digest, symbol, timeframe, source,
            bsp_override=bsp_override, source_requested=source_requested,
        )
    # 缓存键必须区分 BSP 开关与引擎版本：BSP 打开时 state.candidate_signals 会追加信号并重排
    # （见 _analyze_normalized），同一批 bars 在两态下结果不同；版本决定结构口径。
    # 两者均为进程内常量（开关只在启动时读），不会引入必然 miss。
    # 版本用 result_cache.version()（包版本 + 结构源码指纹）而不是裸包版本：
    # 2026-12-14 改 chan_segseg._trend_broken 后，裸 __version__ 不变导致库里的旧
    # 「笔级趋势背驰」被当作命中回放，页面继续显示错误结论。指纹覆盖
    # src/chanlun_visual/*.py 与 private_ext/p21_engine/*.py，改结构代码即刻失效。
    # 2026-12-15：source 与 source_requested 一并进键。meta.source 为服务端权威值，
    # source_requested 为调用方声称值（仅审计用），两者不同不能共用同一缓存结果。
    key = (symbol, timeframe, f"{source}|{source_requested or ''}", input_digest, cache_version(),
           1 if _bsp_enabled() else 0)
    with _ANALYZE_CACHE_LOCK:
        _t_mem = time.perf_counter()
        cached = _ANALYZE_CACHE.get(key)
        _mem_hit = cached is not None
        if _mem_hit:
            _ANALYZE_CACHE.move_to_end(key)
    _cache_log("mem", key, _mem_hit, _t_mem, symbol, timeframe)
    if _mem_hit:
        return cached
    # 结构层结果入库（2026-12-14）：同一 (symbol, timeframe, source, K线指纹, 版本, BSP开关)
    # 的重复请求先读库；命中即回填内存缓存，结果与重算逐字段相同。
    db_key = _analyze_db_key(key)
    _t_db = time.perf_counter()
    db_cached = _analyze_db_load(db_key)
    if _analyze_db_on():
        _cache_log("db", db_key, db_cached is not None, _t_db, symbol, timeframe)
    if db_cached is not None:
        with _ANALYZE_CACHE_LOCK:
            _ANALYZE_CACHE[key] = db_cached
            _ANALYZE_CACHE.move_to_end(key)
            while len(_ANALYZE_CACHE) > _ANALYZE_CACHE_MAX:
                _ANALYZE_CACHE.popitem(last=False)
        return db_cached
    result = _analyze_normalized(
        bars, quality, input_digest, symbol, timeframe, source,
        source_requested=source_requested,
    )
    with _ANALYZE_CACHE_LOCK:
        _ANALYZE_CACHE[key] = result
        _ANALYZE_CACHE.move_to_end(key)
        while len(_ANALYZE_CACHE) > _ANALYZE_CACHE_MAX:
            _ANALYZE_CACHE.popitem(last=False)
    _analyze_db_save(db_key, result, symbol, timeframe)
    return result


def _structure_layers(
    bars: List[Dict[str, Any]],
    merged: Sequence[Dict[str, Any]],
    hist: Sequence[float],
    timeframe: str,
    fractals: Sequence[Dict[str, Any]],
    include_second_bs: bool = True,
) -> Dict[str, Any]:
    """笔/线段/中枢/走势类型的取数口径：数字层优先，缺失走 research_proxy 降级。

    analyze 与 structure_core 共用这一段，保证结构分 facts 与图1 分析结果同源，
    避免两处各写一份判定而慢慢走偏。
    """
    digital = _layers_from_digital(
        bars, merged, hist, timeframe, include_second_bs=include_second_bs
    )
    if digital is not None:
        return digital
    strokes = build_strokes(fractals, merged, bars, hist, timeframe)
    segments = build_segments(strokes, timeframe)
    center_units = segments if len(segments) >= 3 else strokes
    unit_type = "segment_proxy" if center_units is segments else "stroke"
    return {
        "strokes": strokes,
        "segments": segments,
        "centers": build_centers(center_units, timeframe, unit_type),
        "structure_kind": None,  # 未知 → 候选生成降级（数字层缺失）
        "structure_reason": "数字层缺失，降级 research_proxy",
    }


def structure_core(
    raw_bars: Sequence[Dict[str, Any]], timeframe: str = "1d"
) -> Dict[str, Any]:
    """结构分 facts 的最小口径：close / as_of / 走势状态 / 末笔方向 / 末中枢。

    2026-12-13 性能方案 P1-2：结构分原先调 analyze(800根) 只为取这五个字段，
    而 analyze 还会跑线段/背驰与 chan.py BSP 流水线（父级已算过一遍）。
    实测 002864（800 根）analyze 153ms → structure_core 96ms。
    此处复用同一 `_structure_layers` + `_structure_state`，facts 与 analyze 逐字段一致。
    """
    bars, _quality = normalize_bars(raw_bars)
    indicators = macd([bar["close"] for bar in bars])
    merged = merge_inclusion(bars, timeframe)
    fractals = find_fractals(merged, timeframe)
    layers = _structure_layers(
        bars, merged, indicators["hist"], timeframe, fractals,
        include_second_bs=False,
    )
    strokes = layers["strokes"]
    centers = layers["centers"]
    structure, _center, _invalidation = _structure_state(
        bars, strokes, centers, layers["structure_kind"]
    )
    last = strokes[-1] if strokes else None
    center = centers[-1] if centers else None
    return {
        "as_of": bars[-1]["date"],
        "close": bars[-1]["close"],
        "structure": structure,
        "stroke_direction": last["direction"] if last else None,
        "center": (
            {"zd": center["zd"], "zg": center["zg"], "gg": center["gg"], "dd": center["dd"]}
            if center
            else None
        ),
    }


def _analyze_normalized(
    bars: List[Dict[str, Any]],
    quality: Dict[str, Any],
    input_digest: str,
    symbol: str,
    timeframe: str,
    source: str,
    bsp_override: Optional[Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Any]] = None,
    source_requested: Optional[str] = None,
) -> Dict[str, Any]:
    indicators = macd([bar["close"] for bar in bars])
    merged = merge_inclusion(bars, timeframe)
    fractals = find_fractals(merged, timeframe)
    # 结构层接入：笔/线段/线段中枢/走势类型均来自 chan.py 原版（vendor CKLine_List）。
    # chan.py 私有层缺失时降级原 research_proxy 路径（保持向后兼容）。
    layers = _structure_layers(bars, merged, indicators["hist"], timeframe, fractals)
    strokes = layers["strokes"]
    segments = layers["segments"]
    centers = layers["centers"]
    structure_kind = layers["structure_kind"]
    structure_reason = layers["structure_reason"]
    divergence_units = segments if len([item for item in segments if item["direction"] == (segments[-1]["direction"] if segments else None)]) >= 2 else strokes
    divergences = build_divergence(divergence_units, timeframe)
    structure, current_center, invalidation = _structure_state(bars, strokes, centers, structure_kind)
    bsp_enabled = _bsp_enabled()
    bsp_detail: List[Dict[str, Any]] = []
    trend_bsp_detail: List[Dict[str, Any]] = []
    bsp_chan: Any = None
    candidate_signals = []
    if bsp_enabled:
        # 开关打开：结构层买卖点改由 chan.py BSP 生成，替换原背驰候选块（数字层不动）。
        # bsp_override 用于复用外部已算好的同一份 BSP（结构分父级），省一次全量重算。
        if bsp_override is not None:
            bsp_detail, trend_bsp_detail, bsp_chan = bsp_override
        else:
            bsp_detail, trend_bsp_detail, bsp_chan = _bsp_points_of(bars, timeframe)
        candidate_signals.extend(_bsp_to_signals(bsp_detail, bars, timeframe))
    elif divergences and divergences[-1]["decision"] == "candidate":
        bullish = divergences[-1]["direction"] == "bullish"
        # 趋势门：仅两中枢趋势背驰才是一买/一卖候选；盘整或数字层缺失降级类二买/类二卖观察。
        if structure_kind == "趋势":
            label = "一买候选" if bullish else "一卖候选"
            kind = "B1_candidate" if bullish else "S1_candidate"
        else:
            label = "类二买观察" if bullish else "类二卖观察"
            kind = "B2_oscillation" if bullish else "S2_oscillation"
        candidate_signals.append(
            {
                "id": "signal:{}:0".format(timeframe),
                "label": label,
                "kind": kind,
                "tier": tier_of(kind),
                "standard": standard_of(kind),
                "at_index": bars[-1]["index"],
                "price": bars[-1]["close"],
                "evidence_ids": [divergences[-1]["id"]],
                "status": "research_candidate",
                "action": "NO_ACTION",
            }
        )
    # ---- 严格二买/二卖(czsc V240524): 数字层已确认的末笔终点, 独立于趋势门降级候选 ----
    if layers.get("second_bs"):
        last_bs = layers["second_bs"][-1]
        if last_bs["index"] == bars[-1]["index"]:
            bullish = last_bs["kind"] == "B2_strict"
            second_signal = {
                "id": "signal:{}:1".format(timeframe),
                "label": "严格二买" if bullish else "严格二卖",
                "kind": last_bs["kind"],
                "tier": tier_of(last_bs["kind"]),
                "standard": standard_of(last_bs["kind"]),
                "at_index": bars[-1]["index"],
                "price": last_bs["price"],
                "evidence_ids": [last_bs["id"]],
                "status": "research_candidate",
                "action": "NO_ACTION",
            }
            # BSP 接入时与 second_bs 按 (at_index, kind) 去重，BSP 优先。
            duplicated = bsp_enabled and any(
                s["at_index"] == second_signal["at_index"] and s["kind"] == second_signal["kind"]
                for s in candidate_signals
            )
            if not duplicated:
                candidate_signals.append(second_signal)
    if bsp_enabled:
        candidate_signals.sort(key=lambda s: s["at_index"])
    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    chan_state: Any = None
    if bsp_chan is not None:
        chan_state = dict(bsp_chan)
        _chan_divs = list(bsp_detail) + list(trend_bsp_detail)
        _chan_divs.sort(key=lambda p: (p.get("date", ""), p.get("level", ""), p.get("bi_idx", 0)))
        chan_state["divergence_points"] = _chan_divs

    result = {
        "meta": {
            "schema_version": "chanlun.analysis.v1",
            "engine_version": __version__,
            "symbol": symbol,
            "timeframe": timeframe,
            "generated_at": generated,
            "as_of": bars[-1]["date"],
            "source": source,
            "source_requested": source_requested or source,
            "adjust_mode": _adjust_mode(source),
            "input_sha256": input_digest,
            "bars_fp": bars_fingerprint(bars),
            "definition_mode": "digital_strict" if structure_kind else "research_proxy",
            "execution_allowed": False,
        },
        "quality": quality,
        "bars": bars,
        "indicators": {"macd": indicators},
        "layers": {
            "merged_bars": merged,
            "fractals": fractals,
            "strokes": strokes,
            "segments": segments,
            "centers": centers,
            "divergences": divergences,
            "second_bs": layers.get("second_bs") or [],
        },
        "state": {
            "structure": structure,
            "structure_kind": structure_kind,
            "structure_reason": structure_reason,
            "current_center_id": current_center["id"] if current_center else None,
            "candidate_signals": candidate_signals,
            "bsp_enabled": bool(bsp_enabled),
            "bsp_points": _bsp_state_points(bsp_detail),
            "trend_bsp_points": _bsp_state_points(trend_bsp_detail),
            "chan": chan_state,
            "invalidation": invalidation,
            "execution_allowed": False,
        },
    }
    # P1 埋点：结构层快照入库（版本化）。仅自算路径（bsp_override is None）写，
    # 否则结构层不完整会污染快照。写库失败只记日志，绝不中断主流程。
    # CHANLUN_STORE=0 关闭（回归/调试用）。
    if bsp_override is None and os.environ.get("CHANLUN_STORE", "1") != "0":
        try:
            from private_ext.store import capture_layers, save_structure, engine_ver
            layers_cap = capture_layers(result)
            if layers_cap:
                conn = _store_conn()  # 内部短暂加锁，创建/取缓存后即释放
                with _STORE_LOCK:     # 写库串行化（单连接多线程复用）
                    save_structure(conn, code=symbol, freq=timeframe,
                                   asof=result["meta"]["as_of"],
                                   engine_ver=engine_ver(), layers=layers_cap)
        except Exception as _e:  # 静默降级：写库失败不影响分析结果
            _logger.warning("structure layer store skipped: %s", _e)
    return result


def generate_demo_bars(count: int, step: timedelta, end: datetime) -> List[Dict[str, Any]]:
    """Create deterministic synthetic bars for UI/demo tests; never market facts."""
    bars = []
    previous = 82.0
    start = end - step * (count - 1)
    for index in range(count):
        regime = (index // 36) % 4
        drift = (0.045, -0.02, 0.065, -0.05)[regime]
        wave = 3.8 * math.sin(index / 5.6) + 1.7 * math.sin(index / 14.0)
        close = 82.0 + drift * (index % 36) + wave + index * 0.012
        open_ = previous + 0.45 * math.sin(index / 3.1)
        high = max(open_, close) + 0.7 + 0.25 * abs(math.sin(index))
        low = min(open_, close) - 0.7 - 0.22 * abs(math.cos(index))
        volume = 820000 + 180000 * (1 + math.sin(index / 6.2)) + regime * 65000
        at = start + step * index
        bars.append(
            {
                "date": at.isoformat(),
                "open": round(open_, 3),
                "high": round(high, 3),
                "low": round(low, 3),
                "close": round(close, 3),
                "volume": round(volume),
            }
        )
        previous = close
    return bars


def demo_bundle(symbol: str = "DEMO") -> Dict[str, Any]:
    end = datetime(2026, 7, 31, 15, 0)
    specs = {
        "1d": (180, timedelta(days=1)),
        "60m": (240, timedelta(minutes=60)),
        "30m": (280, timedelta(minutes=30)),
        "5m": (360, timedelta(minutes=5)),
    }
    return {
        "symbol": symbol,
        "source": "bundled_synthetic_demo",
        "is_synthetic": True,
        "frames": {
            timeframe: analyze(generate_demo_bars(count, step, end), symbol, timeframe, "bundled_synthetic_demo")
            for timeframe, (count, step) in specs.items()
        },
    }
