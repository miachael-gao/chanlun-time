# -*- coding: utf-8 -*-
"""数字层公开骨架契约。

本模块定义「数字层」的公开骨架：接口签名、数据格式与字段名。
具体算法（P2.1 引擎、v7.92 选股）不在本仓库，通过 ``private_ext/`` 私有扩展
加载（见 :mod:`chanlun_visual.private_loader`）。

骨架只描述约定，不含任何算法实现。私有实现必须满足这里的签名与字段，
否则 ``digital_api`` 转发层的行为会与公开约定不一致。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, Tuple, TypedDict, runtime_checkable

# ---------------------------------------------------------------------------
# 公共数据约定
# ---------------------------------------------------------------------------

#: 工作台标准 K 线（字典），与 ``p21.samples.load_sample_bars`` 的返回一致。
Bar = Dict[str, Any]

#: 标准 K 线的键。``volume`` 可为 None。
BAR_KEYS = ("date", "open", "high", "low", "close", "volume")

SIGNAL_CLASSES = (
    "none",
    "buy1",
    "buy2",
    "buy3",
    "sell1",
    "sell2",
    "sell3",
)

DEFINITION_MODES = ("structure_proxy", "proxy_research", "strict_chanlun")


class NumericEvidence(TypedDict, total=False):
    """一条数字证据（P2 数字层披露字段）。"""

    chain: str
    origin: Any
    origin_morph: Optional[str]
    e1: Any
    dev: Any
    tier: Optional[str]
    seg_name: Optional[str]
    valid: bool
    seat: bool


class P21Label(TypedDict, total=False):
    """P2.1 标签行。字段以 ``p21_engine/bs_points.py`` 的 SPEC_COLUMNS 为准。"""

    code: str
    trade_date: str
    available_date: str
    exec_date: str
    trade_level: Any
    confirm_level: Any
    trigger_level: Any
    definition_mode: str
    structure_completeness: Any
    approximation_loss: Any
    current_state: Any
    center_id: Any
    zg: Any
    zd: Any
    gg: Any
    dd: Any
    signal_class: str
    compared_move_a: Any
    compared_move_b: Any
    divergence_type: Any
    lower_level_trigger: Any
    invalidation: Any
    next_observation: Any
    available_idx: int
    numeric_evidence: List[NumericEvidence]


class P21Meta(TypedDict, total=False):
    engine: str
    symbol: str
    as_of: str
    bar_count: int
    trigger_mode: str
    definition_mode: str
    execution_allowed: bool
    numeric_note: Optional[str]
    schema_version: str


class P21Contract(TypedDict, total=False):
    as_of: str
    pens: int
    segments: int
    centers: int
    synthetic: bool


class P21Summary(TypedDict, total=False):
    total: int
    hits: Dict[str, int]
    hit_count: int
    none_count: int
    seats: Dict[str, Any]


class P21Result(TypedDict, total=False):
    """``p21.run_labels`` 的返回结构。"""

    meta: P21Meta
    contract: P21Contract
    labels: List[P21Label]
    summary: P21Summary


class ScreenResult(TypedDict, total=False):
    """``screener_v792.scan`` 的返回结构（顶层键）。"""

    asof: str
    total: int
    hits: List[Dict[str, Any]]
    rejected: List[Dict[str, Any]]
    observed: List[Dict[str, Any]]
    observed_count: int
    errors: List[Dict[str, str]]
    elapsed: float
    resonance: Any
    sequence: Any
    replication: Dict[str, Any]
    layer_summary: Dict[str, Any]
    engine_version: str
    term1_gate_stats: Dict[str, Any]
    degraded_count: int
    degraded_codes: List[str]
    scope: str
    adjust: str
    rule_version: str
    codes: List[str]


# ---------------------------------------------------------------------------
# 私有实现必须满足的协议
# ---------------------------------------------------------------------------


@runtime_checkable
class DigitalP21(Protocol):
    """``private_ext/p21`` 模块必须提供的接口。"""

    def engine_info(self) -> Dict[str, Any]: ...

    def run_labels(
        self,
        bars: List[Bar],
        code: str = "LOCAL",
        numeric: bool = True,
        trigger_mode: str = "next_bar",
        lower_center: Optional[Dict[str, Any]] = None,
    ) -> P21Result: ...


@runtime_checkable
class DigitalSamples(Protocol):
    """``private_ext/p21/samples`` 模块必须提供的接口。"""

    SAMPLE_CODES: Tuple[str, ...]

    def load_sample_bars(
        self, symbol: Optional[str] = None
    ) -> Tuple[str, List[Bar]]: ...


@runtime_checkable
class DigitalScreener(Protocol):
    """``private_ext/screener_v792`` 模块必须提供的接口。"""

    def scan(self, codes: List[str], asof: str) -> ScreenResult: ...


# ---------------------------------------------------------------------------
# 结构校验（公开侧可执行的最小校验）
# ---------------------------------------------------------------------------


def validate_bars(bars: List[Bar]) -> Tuple[bool, str]:
    """校验标准 K 线；返回 (ok, reason)。"""
    if not bars:
        return False, "没有可分析的 K 线"
    for i, bar in enumerate(bars):
        missing = [k for k in BAR_KEYS if k not in bar]
        if missing:
            return False, "bars[{}] 缺键: {}".format(i, ",".join(missing))
        if not isinstance(bar.get("date"), str) or not bar["date"]:
            return False, "bars[{}].date 非法".format(i)
        for k in ("open", "high", "low", "close"):
            try:
                float(bar[k])
            except (TypeError, ValueError):
                return False, "bars[{}].{} 非数值".format(i, k)
    return True, ""


def validate_p21_result(result: Dict[str, Any]) -> Tuple[bool, str]:
    """校验 ``run_labels`` 返回结构是否满足骨架约定。"""
    if not isinstance(result, dict):
        return False, "结果不是 dict"
    for key in ("meta", "contract", "labels", "summary"):
        if key not in result:
            return False, "缺少键: {}".format(key)
    for i, label in enumerate(result.get("labels") or []):
        if not isinstance(label, dict):
            return False, "labels[{}] 不是 dict".format(i)
        if label.get("signal_class") not in SIGNAL_CLASSES:
            return False, "labels[{}].signal_class 非法: {}".format(
                i, label.get("signal_class")
            )
        if label.get("definition_mode") not in DEFINITION_MODES:
            return False, "labels[{}].definition_mode 非法: {}".format(
                i, label.get("definition_mode")
            )
        if not isinstance(label.get("available_idx"), int):
            return False, "labels[{}].available_idx 非整数".format(i)
    return True, ""


def default_p21_engine_info() -> Dict[str, Any]:
    """无私有实现时的披露信息。"""
    return {"available": False, "reason": "private_ext/ 未安装：P2.1 引擎与 v7.92 选股属于私有扩展"}
