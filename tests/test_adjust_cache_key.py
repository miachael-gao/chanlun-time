"""施工单_复权参数化_20261217 A 方案：Q1/Q2 单测（Q5）。"""

import json

from chanlun_visual import providers as pv

FAKE = [
    {"date": "2026-12-01", "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.5, "volume": 1000.0},
    {"date": "2026-12-02", "open": 10.5, "high": 11.5, "low": 10.0, "close": 11.0, "volume": 1200.0},
]


def _patch(monkeypatch, tmp_path):
    calls = []

    def fake_uncached(clean, timeframe, source, years):
        calls.append((clean, timeframe, source, years))
        return [dict(r) for r in FAKE], "fake_src"

    monkeypatch.setattr(pv, "_BAR_CACHE_ROOT", tmp_path)
    monkeypatch.setattr(pv, "_market_bars_uncached", fake_uncached)
    pv._BARS_CACHE.clear()
    pv._BARS_KEY_LOCKS.clear()
    return calls


def test_q1_adjust_none_matches_default(monkeypatch, tmp_path):
    """Q1: adjust=None 与不传参数逐字节一致，且复用同一缓存 key 不重打源。"""
    calls = _patch(monkeypatch, tmp_path)
    bars_default, src_default = pv.market_bars("600000.SH", "1d", "auto", 21)
    calls.clear()
    bars_none, src_none = pv.market_bars("600000.SH", "1d", "auto", 21, adjust=None)
    assert json.dumps(bars_default, sort_keys=True) == json.dumps(bars_none, sort_keys=True)
    assert src_default == src_none
    assert calls == []


def test_q2_adjust_key_differs_and_no_none_string(monkeypatch, tmp_path):
    """Q2: qfq 与默认 key 不同；"none" 不落成 None 字符串，与默认同 key。"""
    calls = _patch(monkeypatch, tmp_path)
    assert pv._norm_adjust(None) == ""
    assert pv._norm_adjust("none") == ""
    assert pv._norm_adjust("不复权") == ""
    assert pv._norm_adjust("qfq") == "qfq"
    key_none = pv._bar_cache_file(("600000.SH", "1d", "auto", 21, pv._norm_adjust("none")))
    key_qfq = pv._bar_cache_file(("600000.SH", "1d", "auto", 21, pv._norm_adjust("qfq")))
    assert key_none != key_qfq
    assert "None" not in key_none.name and "none" not in key_none.name
    pv.market_bars("600000.SH", "1d", "auto", 21, adjust="qfq")
    pv.market_bars("600000.SH", "1d", "auto", 21)
    files = sorted(x.name for x in tmp_path.glob("*.json"))
    assert len(files) == 2
    assert len(calls) == 2
