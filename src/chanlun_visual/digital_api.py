# -*- coding: utf-8 -*-
"""数字层公开骨架的转发层。

调用顺序：``api.py`` → ``digital_api`` → ``private_ext`` 的私有模块。
私有实现缺失时返回 None（与 ``private_loader.load`` 行为一致），
由 api.py 决定降级为 503 或 available=False。

私有模块的真实接口见 :mod:`chanlun_visual.digital_contract`。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .digital_contract import (
    Bar,
    ScreenResult,
    validate_bars,
)
from .private_loader import load

_P21 = load("p21")
_P21_SAMPLES = load("p21.samples")
_SCREENER = load("screener_v792")

PRIVATE_EXT_HINT = "private_ext/ 未安装：P2.1 引擎与 v7.92 选股属于私有扩展"


def p21_available() -> bool:
    """P2.1 引擎与样本模块是否都可用。"""
    return _P21 is not None and _P21_SAMPLES is not None


def screener_available() -> bool:
    """选股模块是否可用。"""
    return _SCREENER is not None


def p21_engine_info() -> Dict[str, Any]:
    """返回私有引擎标识；私有缺失时返回 available=False。"""
    if _P21 is None or _P21_SAMPLES is None:
        return {"available": False, "reason": PRIVATE_EXT_HINT}
    return {
        "available": True,
        "engine": _P21.engine_info(),
        "samples": list(_P21_SAMPLES.SAMPLE_CODES),
    }


def p21_sample(symbol: Optional[str] = None) -> Any:
    """读取内置样本；私有缺失时返回 None（由调用方转 503）。"""
    if _P21_SAMPLES is None:
        return None
    return _P21_SAMPLES.load_sample_bars(symbol)


def p21_run_labels(
    bars: List[Bar],
    symbol: str = "LOCAL",
    numeric: bool = True,
    trigger_mode: str = "next_bar",
    lower_center: Optional[Dict[str, Any]] = None,
) -> Any:
    """跑 P2.1 标签层；私有缺失时返回 None。"""
    if _P21 is None:
        return None
    return _P21.run_labels(
        bars,
        symbol,
        numeric=numeric,
        trigger_mode=trigger_mode,
        lower_center=lower_center,
    )


def p21_error_class() -> type:
    """私有引擎的错误类；缺失时退化为 ValueError。"""
    if _P21 is None:
        return ValueError
    return _P21.P21EngineError


def screen_scan(codes: List[str], asof: str) -> Optional[ScreenResult]:
    """选股扫描；私有缺失时返回 None。"""
    if _SCREENER is None:
        return None
    return _SCREENER.scan(codes, asof)


def validate_input(bars: List[Bar]) -> Optional[str]:
    """输入 K 线校验；返回 None 表示通过，否则返回原因。"""
    ok, reason = validate_bars(bars)
    return None if ok else reason
