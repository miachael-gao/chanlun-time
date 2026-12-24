# -*- coding: utf-8 -*-
"""结构骨架构建：czsc（分型/笔/中枢）+ 自家标准线段端点。

czsc 1.0.2 能力边界：CZSC 只有 fx_list / bi_list / zs_list / ubi，**没有线段层**。
线段层 czsc 不提供，暂借 private_ext/p21_engine/chan_struct.py 的 pens + seg_strict
（该文件只依赖 chan_bi_fml，不依赖选股链路）；S1 后替换为 czsc 口径递归。

隔离约束：本模块不 import 选股链路，只输出结构骨架与计数，不产生任何
score / 强度 / 链字母 / dev / 角度 / 轨道字段。
"""
from __future__ import annotations

import importlib.util
import io
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pandas as pd
from czsc import CZSC, Freq

MIN_BARS = 125
CZSC_FREQ = Freq.D
# czsc 1.0.2 的 from_dataframe 默认 max_bi_num=0，实测等价于**只保留最近 50 笔**
# （300085：默认 50 笔/8 中枢、起始 2024-04-22；设 500 后 318 笔/46 中枢、起始 2010-06-02）。
# 结构线必须覆盖全历史，故显式放大；500 已实测与 5000 结果一致（笔数到顶）。
CZSC_MAX_BI = 5000
_P21_CHAN_STRUCT = Path(__file__).resolve().parents[1] / "p21_engine" / "chan_struct.py"


class InsufficientBars(RuntimeError):
    """有效交易日不足 MIN_BARS（S0 边界：次新股不强行出骨架）。"""


def _direction_text(value: Any) -> str:
    return str(getattr(value, "value", value))


@lru_cache(maxsize=1)
def _own_seg_impl() -> Tuple[Callable, Callable]:
    """按文件路径加载 p21_engine/chan_struct.py 的 pens / seg_strict。

    不能直接 `from chan_struct import ...`：本包自身名为 chan_struct，
    sys.modules 已占用该名字，会解析到本包而非 p21_engine 的同名文件。
    """
    if not _P21_CHAN_STRUCT.exists():
        raise RuntimeError(f"线段层依赖缺失: {_P21_CHAN_STRUCT}")
    spec = importlib.util.spec_from_file_location("_p21_engine_chan_struct", _P21_CHAN_STRUCT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"线段层依赖无法加载: {_P21_CHAN_STRUCT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.pens, module.seg_strict


def _czsc_from_df(df: pd.DataFrame) -> CZSC:
    buf = io.BytesIO()
    df.to_feather(buf)
    buf.seek(0)
    return CZSC.from_dataframe(buf.getvalue(), freq=CZSC_FREQ, max_bi_num=CZSC_MAX_BI)  # 异常原样抛，不吞


def _czsc_metrics(czsc_obj: CZSC) -> Dict[str, Any]:
    last_bi = None
    if czsc_obj.bi_list:
        bi = czsc_obj.bi_list[-1]
        direction = _direction_text(bi.direction)
        last_bi = {
            "sdt": str(bi.sdt),
            "edt": str(bi.edt),
            "direction": direction,
            "high": float(bi.high),
            "low": float(bi.low),
            "end_price": float(bi.high) if "上" in direction or "Up" in direction else float(bi.low),
        }
    return {
        "fx": len(czsc_obj.fx_list),
        "bi": len(czsc_obj.bi_list),
        "zs": len(czsc_obj.zs_list),
        "ubi_pending": czsc_obj.ubi is not None,
        "last_bi": last_bi,
    }


def _prepare_frame(
    rows: List[Dict[str, Any]], code: str
) -> Tuple[List[Dict[str, Any]], List[str], pd.DataFrame, Dict[str, Any]]:
    """rows → (valid, dates, df, bars_meta)。校验失败原样抛，不静默兜底。"""
    total = len(rows)
    valid = [r for r in rows if str(r.get("t")) != "0"]
    excluded = total - len(valid)
    if len(valid) < MIN_BARS:
        raise InsufficientBars(
            f"bars<125: 有效交易日仅 {len(valid)} 根（剔除停牌 {excluded} 根），不足 S0 最小骨架长度"
        )

    dates = [str(r["d"]) for r in valid]
    if any(dates[i] >= dates[i + 1] for i in range(len(dates) - 1)):
        raise RuntimeError("交易日序列非严格递增（取数异常，不静默排序）")

    ohlc = ["o", "h", "l", "c"]
    missing = [d for r, d in zip(valid, dates) if any(r.get(k) is None for k in ohlc)]
    if missing:
        raise RuntimeError(f"有效交易日缺少 OHLC: {missing[:5]} 等 {len(missing)} 根")

    df = pd.DataFrame({
        "symbol": [code] * len(valid),
        "dt": pd.to_datetime(dates),
        "open": pd.to_numeric([r["o"] for r in valid], errors="coerce").astype("float64"),
        "high": pd.to_numeric([r["h"] for r in valid], errors="coerce").astype("float64"),
        "low": pd.to_numeric([r["l"] for r in valid], errors="coerce").astype("float64"),
        "close": pd.to_numeric([r["c"] for r in valid], errors="coerce").astype("float64"),
        "vol": pd.to_numeric([r.get("v") for r in valid], errors="coerce").astype("float64"),
        "amount": pd.to_numeric([r.get("a") for r in valid], errors="coerce").astype("float64"),
    })
    vol_missing = int(df["vol"].isna().sum() + df["amount"].isna().sum())
    df[["vol", "amount"]] = df[["vol", "amount"]].fillna(0.0)  # czsc 力度输入，非计数口径

    bars = {
        "total_rows": total,
        "valid": len(valid),
        "excluded_suspended": excluded,
        "first_d": dates[0],
        "last_d": dates[-1],
        "vol_amount_missing_zero_filled": vol_missing,
    }
    return valid, dates, df, bars


def build_czsc(
    rows: List[Dict[str, Any]], code: str = ""
) -> Tuple[CZSC, pd.DataFrame, Dict[str, Any]]:
    """rows → (CZSC, df, bars_meta)。

    S1 结构点与 S0 骨架共用同一条构建路径；本函数只负责取到 CZSC 对象，
    不做任何结构点判定（判定在 points.py）。
    """
    _valid, _dates, df, bars = _prepare_frame(rows, code)
    return _czsc_from_df(df), df, bars


def build_skeleton(rows: List[Dict[str, Any]], code: str = "") -> Dict[str, Any]:
    """rows（fetch 缓存格式）→ 结构骨架 dict。停牌日（t=="0"）不计入交易日。"""
    czsc_obj, _df, bars = build_czsc(rows, code)
    valid = [r for r in rows if str(r.get("t")) != "0"]
    dates = [str(r["d"]) for r in valid]

    czsc_metrics = _czsc_metrics(czsc_obj)

    pens, seg_strict = _own_seg_impl()
    px_rows = [{"d": r["d"], "h": float(r["h"]), "l": float(r["l"])} for r in valid]
    pen_points = pens(px_rows)
    seg_points = seg_strict(pen_points)
    seg_list = [
        {"idx": int(i), "d": str(valid[i]["d"]), "type": t, "price": float(p)}
        for i, t, p in seg_points
    ]

    last_bi = czsc_metrics["last_bi"]
    last_seg = seg_list[-1] if seg_list else None
    cross = {
        "last_bi_edt": last_bi["edt"] if last_bi else None,
        "last_bi_end_price": last_bi["end_price"] if last_bi else None,
        "last_seg": last_seg,
        "same_date": bool(last_bi and last_seg and last_bi["edt"][:10] == last_seg["d"]),
        "price_diff": (
            round(abs(last_bi["end_price"] - last_seg["price"]), 2)
            if last_bi and last_seg else None
        ),
        "last_seg_is_last_pen": bool(pen_points and last_seg and last_seg["idx"] == pen_points[-1][0]),
    }

    return {
        "bars": bars,
        "czsc": dict(czsc_metrics, version=_czsc_version(), freq="D", max_bi_num=CZSC_MAX_BI),
        "own_seg": {
            "source": "private_ext/p21_engine/chan_struct.py: pens + seg_strict",
            "pens_count": len(pen_points),
            "count": len(seg_list),
            "points": seg_list,
        },
        "cross": cross,
    }


def _czsc_version() -> str:
    try:
        import czsc

        return str(czsc.__version__)
    except Exception:
        return "unknown"
