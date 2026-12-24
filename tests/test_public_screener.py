# -*- coding: utf-8 -*-
"""公开版选股器（中枢突破/线段转折/背驰）与 `/api/screen` 回退路径的回归测试。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List

import pytest

from chanlun_visual import public_screener


def _bars(n: int = 60, breakout_at: int | None = None) -> List[Dict[str, Any]]:
    """构造一段收盘价：默认 14.6 附近横盘，breakout_at 处跳上 15.5。"""
    base = date(2026, 1, 1)
    out = []
    for i in range(n):
        close = 14.6
        if breakout_at is not None and i >= breakout_at:
            close = 15.5
        out.append({
            "date": (base + timedelta(days=i)).isoformat(),
            "open": close,
            "high": close + 0.2,
            "low": close - 0.2,
            "close": close,
            "volume": 1000 + i,
        })
    return out


def _result(bars: List[Dict[str, Any]], *, centers=None, segments=None, divergences=None) -> Dict[str, Any]:
    return {
        "meta": {"as_of": bars[-1]["date"]},
        "bars": bars,
        "layers": {
            "centers": centers or [],
            "segments": segments or [],
            "divergences": divergences or [],
        },
        "state": {},
    }


def _center(raw_end: int, zg: float = 15.0, zd: float = 14.0) -> Dict[str, Any]:
    return {"id": "c1", "zg": zg, "zd": zd, "raw_end": raw_end, "confirmed_at": "2026-01-01"}


@pytest.fixture(autouse=True)
def _no_scoring(monkeypatch):
    """打分要读本地行情，测试里屏蔽，只测判据。"""
    monkeypatch.setattr(public_screener, "_attach_scoring", lambda payload, bars_by_code: None)


def test_detect_center_breakout_buy():
    bars = _bars(60, breakout_at=57)
    result = _result(bars, centers=[_center(raw_end=50)])
    events = public_screener.detect_events("600000", result, window=30)

    kinds = [e["event"] for e in events]
    assert public_screener.EVENT_CENTER_BREAKOUT in kinds
    hit = [e for e in events if e["event"] == public_screener.EVENT_CENTER_BREAKOUT][0]
    assert hit["up"] is True
    assert hit["at_index"] == 57
    assert "ZG" in hit["detail"]


def test_detect_center_breakout_sell():
    bars = _bars(60)
    for bar in bars[57:]:
        bar["close"] = 13.5
    result = _result(bars, centers=[_center(raw_end=50)])
    events = public_screener.detect_events("600000", result, window=30)

    hit = [e for e in events if e["event"] == public_screener.EVENT_CENTER_BREAKOUT][0]
    assert hit["up"] is False
    assert "ZD" in hit["detail"]


def test_detect_segment_turn_in_window():
    bars = _bars(60)
    segments = [{
        "id": "segment:1d:1", "direction": "up", "end_index": 58,
        "end_price": 14.8, "confirmed_at": bars[58]["date"],
    }]
    events = public_screener.detect_events("600000", _result(bars, segments=segments), window=30)

    hit = [e for e in events if e["event"] == public_screener.EVENT_SEGMENT_TURN][0]
    assert hit["up"] is True
    assert hit["at_index"] == 58
    assert hit["price"] == 14.8


def test_detect_segment_out_of_window_not_hit():
    bars = _bars(60)
    segments = [{
        "id": "segment:1d:1", "direction": "down", "end_index": 10,
        "end_price": 14.2, "confirmed_at": bars[10]["date"],
    }]
    events = public_screener.detect_events("600000", _result(bars, segments=segments), window=30)

    assert [e for e in events if e["event"] == public_screener.EVENT_SEGMENT_TURN] == []


def test_detect_divergence_skips_not_present():
    bars = _bars(60)
    divergences = [{
        "id": "divergence:1d:0", "direction": "bearish", "decision": "not_present",
        "confirmed_at": bars[-1]["date"],
    }]
    assert public_screener.detect_events("600000", _result(bars, divergences=divergences), window=30) == []


def test_detect_divergence_present_hit():
    bars = _bars(60)
    divergences = [{
        "id": "divergence:1d:0", "direction": "bearish", "decision": "present",
        "confirmed_at": bars[-2]["date"],
    }]
    events = public_screener.detect_events("600000", _result(bars, divergences=divergences), window=30)

    hit = [e for e in events if e["event"] == public_screener.EVENT_DIVERGENCE][0]
    assert hit["up"] is False
    assert hit["at_index"] == len(bars) - 2


def test_scan_hit_and_reject(monkeypatch):
    hit_bars = _bars(60, breakout_at=58)
    flat_bars = _bars(60)
    centers = [_center(raw_end=50)]

    def _fake_analyze(bars, symbol="LOCAL", timeframe="1d", source="stub"):
        is_hit = bars is hit_bars
        return _result(bars, centers=centers if is_hit else [])

    monkeypatch.setattr(public_screener.providers, "market_bars",
                        lambda code, *a, **k: (hit_bars if code == "600000" else flat_bars, "stub"))
    monkeypatch.setattr(public_screener, "analyze", _fake_analyze)

    result = public_screener.scan(["600000", "000001"], "2026-02-10")

    assert result["engine"] == "public"
    assert result["engine_version"] == public_screener.ENGINE_VERSION
    assert result["total"] == 2
    assert [h["code"] for h in result["hits"]] == ["600000"]
    assert len(result["rejected"]) == 1


def test_scan_records_fetch_error_per_code(monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("数据源不可用")

    monkeypatch.setattr(public_screener.providers, "market_bars", _boom)

    result = public_screener.scan(["600000", "000001"], "2026-02-10")

    assert result["total"] == 2
    assert result["hits"] == []
    assert len(result["errors"]) == 2


def test_scan_rejects_stale_bars(monkeypatch):
    bars = _bars(60, breakout_at=58)  # 末根约 2026-03-01
    monkeypatch.setattr(public_screener.providers, "market_bars", lambda *a, **k: (bars, "stub"))
    monkeypatch.setattr(public_screener, "analyze", lambda b, **k: _result(b, centers=[_center(raw_end=50)]))

    result = public_screener.scan(["600000"], "2026-12-30")

    assert result["hits"] == []
    assert len(result["rejected"]) == 1
    assert "行情过期" in result["rejected"][0]["reason"]


def test_screen_endpoint_falls_back_to_public(monkeypatch):
    from fastapi.testclient import TestClient

    from chanlun_visual import api

    bars = _bars(60, breakout_at=58)
    monkeypatch.setattr(api, "_SCREENER", None)
    monkeypatch.setattr(public_screener.providers, "market_bars", lambda code, *a, **k: (bars, "stub"))
    monkeypatch.setattr(public_screener, "analyze", lambda b, **k: _result(b, centers=[_center(raw_end=50)]))

    client = TestClient(api.app)
    resp = client.post("/api/screen", json={"codes": ["600000"], "scope": "all", "asof": bars[-1]["date"]})

    assert resp.status_code == 200
    body = resp.json()
    assert body["rule_version"] == "public-structure-1"
    assert body["engine"] == "public"
    assert len(body["hits"]) == 1


def test_screen_endpoint_keeps_private_rule_version(monkeypatch):
    from fastapi.testclient import TestClient

    from chanlun_visual import api

    from types import SimpleNamespace

    monkeypatch.setattr(api, "_SCREENER",
                        SimpleNamespace(scan=lambda codes, asof: {"total": 1, "hits": [], "rejected": [], "errors": []}))

    client = TestClient(api.app)
    resp = client.post("/api/screen", json={"codes": ["600000"], "scope": "all"})

    assert resp.status_code == 200
    assert resp.json()["rule_version"] == "v7.92"


def test_screen_endpoint_rejects_empty_pool(monkeypatch):
    from fastapi.testclient import TestClient

    from chanlun_visual import api

    monkeypatch.setattr(api, "_load_watchlist", lambda: [])
    client = TestClient(api.app)
    resp = client.post("/api/screen", json={"codes": [], "scope": "all"})

    assert resp.status_code == 422
