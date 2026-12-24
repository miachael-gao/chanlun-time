from typing import Any, Dict, List

from chanlun_visual.digital_contract import (
    SIGNAL_CLASSES,
    validate_bars,
    validate_p21_result,
)


def _bar(date: str = "2026-01-01") -> Dict[str, Any]:
    return {
        "date": date,
        "open": 10.0,
        "high": 11.0,
        "low": 9.0,
        "close": 10.5,
        "volume": 1000.0,
    }


def test_validate_bars_ok():
    ok, reason = validate_bars([_bar()])
    assert ok is True
    assert reason == ""


def test_validate_bars_missing_key():
    ok, reason = validate_bars([{"date": "2026-01-01", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}])
    assert ok is False
    assert "volume" in reason


def test_validate_bars_empty():
    ok, reason = validate_bars([])
    assert ok is False
    assert reason == "没有可分析的 K 线"


def test_signal_classes_cover_vocabulary():
    assert "none" in SIGNAL_CLASSES
    assert "buy1" in SIGNAL_CLASSES
    assert "sell3" in SIGNAL_CLASSES


def test_validate_p21_result_ok():
    result = {
        "meta": {"engine": "p2.1", "schema_version": "chanlun.p21.v1"},
        "contract": {"as_of": "2026-01-01", "pens": 0, "segments": 0, "centers": 0, "synthetic": False},
        "labels": [
            {
                "signal_class": "none",
                "definition_mode": "structure_proxy",
                "available_idx": 12,
            }
        ],
        "summary": {"total": 1, "hits": {}, "hit_count": 0, "none_count": 1, "seats": {}},
    }
    ok, reason = validate_p21_result(result)
    assert ok is True
    assert reason == ""


def test_validate_p21_result_rejects_bad_signal_class():
    result = {
        "meta": {},
        "contract": {},
        "labels": [{"signal_class": "buy9", "definition_mode": "structure_proxy", "available_idx": 1}],
        "summary": {},
    }
    ok, reason = validate_p21_result(result)
    assert ok is False
    assert "signal_class" in reason
