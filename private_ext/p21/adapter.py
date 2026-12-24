"""P2.1 引擎桥接层。

设计约束（与施工单一致）：
  1. 引擎文件零改动：`p21_engine/` 下 9 个模块均为原始文件字节级拷贝；
  2. 数字证据只写披露字段，不参与 signal_class / 失效价 / 对比段判定；
  3. 输出必须带时间契约（available_idx/available_date），不得出现未来函数；
  4. 全局状态（diag_stock 的 TABLE/ALL_EQS/HINT60）由模块级锁串行化。
"""

from __future__ import annotations

import contextlib
import io
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

_ENGINE_DIR = Path(__file__).resolve().parent.parent / "p21_engine"
_LOCK = threading.RLock()
_BOOTSTRAPPED = False


class P21EngineError(ValueError):
    """P2.1 引擎无法完成计算（输入不足/结构不成立等）。"""


def _bootstrap() -> None:
    """把引擎目录放到 sys.path 首位，保持引擎内部的扁平 import 原样可用。"""
    global _BOOTSTRAPPED
    directory = str(_ENGINE_DIR)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    _BOOTSTRAPPED = True


def _engine_modules():
    _bootstrap()
    import bs_points  # 引擎主入口（P2.1）
    import time_contract

    return bs_points, time_contract


def engine_info() -> Dict[str, Any]:
    """引擎标识，用于前端披露当前跑的是哪套实现。"""
    return {
        "engine": "p2.1",
        "entry": "bs_points.label_segments",
        "definition_mode": "structure_proxy | proxy_research | strict_chanlun",
        "execution_allowed": False,
        "engine_dir": str(_ENGINE_DIR),
        "numeric_seat_rule": "origin_morph=None 占据席位但不置 valid（P2.1 裁定）",
    }


def bars_to_rows(bars: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """工作台标准化 K 线 → P2.1 引擎行（d/o/h/l/c/v，与 diag_stock 同源同序）。"""
    rows: List[Dict[str, Any]] = []
    for bar in bars:
        volume = bar.get("volume")
        rows.append(
            {
                "d": str(bar["date"]),
                "o": float(bar["open"]),
                "h": float(bar["high"]),
                "l": float(bar["low"]),
                "c": float(bar["close"]),
                "v": float(volume) if volume is not None else 0.0,
            }
        )
    return rows


def _build_numeric_signs(rows: List[Dict[str, Any]], code: str) -> Dict[int, Dict[str, Any]]:
    """组装 P2 数字证据（运行时拦截 solve_segment，不修改引擎任何字节）。

    与 `_p1_bs_report.build_numeric_signs` 同口径，区别仅在数据来源：
    这里把 diag_stock.load 临时指向内存 rows，使工作台上传的任意行情都能用。
    """
    import diag_stock as ds
    from nest_detect import converge_equations

    original_solve = ds.solve_segment
    original_load = ds.load
    morph_of: Dict[int, Optional[str]] = {}

    def patched(*args, **kwargs):
        equations = original_solve(*args, **kwargs)
        lo = kwargs.get("lo", args[1] if len(args) > 1 else None)
        morph = kwargs.get("morph", args[6] if len(args) > 6 else None)
        origin_types = dict(kwargs.get("origin_types") or {})
        for equation in equations:
            morph_of[id(equation)] = (
                morph if equation.origin == lo else origin_types.get(equation.origin)
            )
        return equations

    ds.solve_segment = patched
    ds.load = lambda _code: rows
    ds.TABLE.clear()
    ds.ALL_EQS.clear()
    ds.HINT60.clear()
    argv = sys.argv
    sys.argv = ["diag_stock.py", code, "--depth", "1", "--no-hint60"]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            ds.main()
    finally:
        sys.argv = argv
        ds.solve_segment = original_solve
        ds.load = original_load

    signs: Dict[int, Dict[str, Any]] = {}
    for group in converge_equations(ds.ALL_EQS, e2_tol=2, gap_min=20):
        evidence = [
            {
                "chain": equation.chain,
                "origin": equation.origin,
                "origin_morph": morph_of.get(id(equation)),
                "e1": equation.e1,
                "dev": equation.dev,
                "tier": group["level"],
                "seg_name": equation.seg_name,
            }
            for equation in group["eqs"]
        ]
        signs[group["E2"]] = {"level": group["level"], "evidence": evidence}
    return signs


def _seat_stats(labels: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """P2.1 席位审计统计：分别计数有效 / 未判型占席 / 剔除。"""
    valid = seat_only = rejected = 0
    for label in labels:
        for item in label.get("numeric_evidence") or []:
            if item.get("valid"):
                valid += 1
            elif item.get("seat"):
                seat_only += 1
            else:
                rejected += 1
    return {"valid": valid, "unclassified_seat": seat_only, "rejected": rejected}


def run_labels(
    bars: Sequence[Dict[str, Any]],
    code: str = "LOCAL",
    numeric: bool = True,
    trigger_mode: str = "next_bar",
    lower_center: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """跑 P2.1 标签层，返回可直接 JSON 化的结果。

    bars: 工作台标准化 K 线（date/open/high/low/close/volume）
    numeric: 是否组装数字证据（关闭时 definition_mode 恒结构代理）
    """
    if not bars:
        raise P21EngineError("没有可分析的 K 线")
    bs_points, time_contract = _engine_modules()
    rows = bars_to_rows(bars)

    with _LOCK:
        try:
            contract = time_contract.build_contract(rows)
        except Exception as exc:  # 结构层无法建契约时按输入不足处理
            raise P21EngineError("结构契约构建失败：{}".format(exc)) from exc

        numeric_note = None
        signs = None
        if numeric:
            try:
                signs = _build_numeric_signs(rows, code)
                if not signs:
                    numeric_note = "数字证据为空（本段走势无命中方程）"
            except Exception as exc:  # 数字层失败不得拖垮形态层
                numeric_note = "数字证据组装失败：{}".format(exc)

        try:
            labels = bs_points.label_segments(
                rows,
                code,
                contract=contract,
                lower_center=lower_center,
                trigger_mode=trigger_mode,
                numeric_signs=signs,
            )
        except Exception as exc:
            raise P21EngineError("标签层计算失败：{}".format(exc)) from exc

    counts = Counter(item["signal_class"] for item in labels)
    hits = {k: v for k, v in counts.items() if k != "none"}
    strict = sum(1 for item in labels if item["definition_mode"] == "strict_chanlun")
    seats = _seat_stats(labels)
    seats["strict_labels"] = strict
    seats["numeric_enabled"] = bool(signs)

    return {
        "meta": {
            "engine": "p2.1",
            "symbol": code,
            "as_of": rows[-1]["d"],
            "bar_count": len(rows),
            "trigger_mode": trigger_mode if lower_center else "next_bar",
            "definition_mode": "strict_chanlun" if strict else "structure_proxy",
            "execution_allowed": False,
            "numeric_note": numeric_note,
            "schema_version": "chanlun.p21.v1",
        },
        "contract": {
            "as_of": contract["as_of"],
            "pens": len(contract["raw"]["pens"]),
            "segments": len(contract["raw"]["segs"]),
            "centers": len(contract["raw"]["centers"]),
            "synthetic": bool(contract.get("synthetic")),
        },
        "labels": labels,
        "summary": {
            "total": len(labels),
            "hits": hits,
            "hit_count": sum(hits.values()),
            "none_count": counts.get("none", 0),
            "seats": seats,
        },
    }
