# -*- coding: utf-8 -*-
"""P3：结构详情缓存去行情。

analysis_result 的 analyze 行不再内嵌完整 bars 与 layers.merged_bars，
只保留 meta.bars_ref 引用；读取时从 kline.db 重建 bars，并用同一套
normalize_bars + merge_inclusion 重建 merged_bars，再用 meta.input_sha256
校验逐位一致。校验不通过返回 None，调用方按缓存未命中重算。

回滚：设置 CHANLUN_ANALYSIS_BARS_REF=0 后写库不再剥离 bars（读旧行仍兼容）。
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Dict, Optional

BARS_REF_KEY = "bars_ref"
_LOCAL_SOURCES = ("local_screen",)
_LOCAL_TFS = ("1d", "1w")


def _enabled() -> bool:
    return os.environ.get("CHANLUN_ANALYSIS_BARS_REF", "1").strip() != "0"


def _is_analysis(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    meta = payload.get("meta")
    return isinstance(meta, dict) and meta.get("schema_version") == "chanlun.analysis.v1"


def compact_analysis_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """写 analysis_result 前剥离可重建的 bars 与 merged_bars，返回新对象，不改原对象。"""
    if not _enabled() or not _is_analysis(payload):
        return payload
    meta = payload["meta"]
    if str(meta.get("source") or "") not in _LOCAL_SOURCES:
        return payload
    tf = str(meta.get("timeframe") or "")
    if tf not in _LOCAL_TFS:
        return payload
    bars = payload.get("bars")
    layers = payload.get("layers")
    if not bars or not isinstance(layers, dict) or not layers.get("merged_bars"):
        return payload
    digest = str(meta.get("input_sha256") or "")
    if not digest:
        return payload
    ref = {
        "symbol": str(meta.get("symbol") or ""),
        "timeframe": tf,
        "first": str(bars[0].get("date") or "")[:10],
        "last": str(bars[-1].get("date") or "")[:10],
        "n": len(bars),
        "bars_fp": str(meta.get("bars_fp") or ""),
        "input_sha256": digest,
    }
    out = dict(payload)
    out.pop("bars", None)
    new_layers = dict(layers)
    new_layers.pop("merged_bars", None)
    out["layers"] = new_layers
    new_meta = dict(meta)
    new_meta[BARS_REF_KEY] = ref
    out["meta"] = new_meta
    return out


def restore_analysis_payload(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """读取 analysis_result 后补回 bars 与 merged_bars；失败返回 None 按未命中处理。"""
    if not isinstance(payload, dict):
        return None
    if not _is_analysis(payload):
        return payload
    if payload.get("bars") is not None:
        return payload
    ref = (payload.get("meta") or {}).get(BARS_REF_KEY)
    if not isinstance(ref, dict):
        return None
    try:
        from . import engine, providers

        symbol = str(ref.get("symbol") or "")
        tf = str(ref.get("timeframe") or "")
        first = str(ref.get("first") or "")[:10]
        last = str(ref.get("last") or "")[:10]
        raw, _used = providers.market_bars(symbol, tf, "local", 0)
        if not raw:
            return None
        raw = [b for b in raw if first <= str(b.get("date") or "")[:10] <= last]
        bars, _quality = engine.normalize_bars(raw)
        if len(bars) != int(ref.get("n") or -1):
            return None
        canonical = json.dumps(
            bars, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        if hashlib.sha256(canonical).hexdigest() != str(ref.get("input_sha256") or ""):
            return None
        fp = str(ref.get("bars_fp") or "")
        if fp and engine.bars_fingerprint(bars) != fp:
            return None
        merged = engine.merge_inclusion(bars, tf)
        out = dict(payload)
        out["bars"] = bars
        layers = dict(payload.get("layers") or {})
        layers["merged_bars"] = merged
        out["layers"] = layers
        meta = dict(payload["meta"])
        meta.pop(BARS_REF_KEY, None)
        out["meta"] = meta
        return out
    except Exception:  # noqa: BLE001 - 重建失败一律按缓存未命中
        return None
