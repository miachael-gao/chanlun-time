# -*- coding: utf-8 -*-
"""缠论结构线 S2：自家引擎结构点（pens + 笔级中枢）与 S1 czsc 口径对账。

判据与 S1 `points.py` 完全同规则（施工单 S2 2026-10-28 §3.1）：
    中枢方向（_pair_direction）→ 同向非 touch 趋势链（_trends，≥min_centers）
    → 末中枢进入段/离开段背驰（ratio ≤ divergence_ratio 且创新极值）→ 去重（±dedupe_bars）。

差异只在基础件：
    笔      = 自家 `pens(rows)`（p21_engine/chan_struct.py，只读引用）
    中枢    = `cen_shared(pens)` → `merge_centers(...)` 默认参数（笔级，粒度对齐 czsc ZS）
    力度    = T0a 锁定公式 `|high - low|`；自家笔的高/低即笔两端点极值，
              故 power = |price(端) - price(端)|（三票 1079 笔逐笔误差 ≤5.4e-15，见 t0_notes.md）

隔离约束（同 S0/S1）：不 import 选股链路；不读写 screen_cache / screen_tasks；
`screener_v792.py` / `p21_engine/` / `nesting/` 零改动（p21 chan_struct.py 只读加载）。
输出不含 score / 强度 / 链字母 / dev / 角度 / 轨道 / 买卖类型字段。
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .build import _P21_CHAN_STRUCT, InsufficientBars, build_czsc
from .points import DEFAULT_PARAMS, _dedupe, _pair_direction, _trends, _validate_params

OWN_ENGINE = "own(pens+cen_shared)"
METRIC = "power"  # T0a：czsc BI.power ≡ high - low（精确）
POWER_LOCKED = True

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SCREEN_CACHE = _PROJECT_ROOT / "data" / "screen_cache"
_S1_DIR = _PROJECT_ROOT / "docs" / "verify" / "chan_s1"
_S2_DIR = _PROJECT_ROOT / "docs" / "verify" / "chan_s2"


@lru_cache(maxsize=1)
def _own_impl() -> Tuple[Any, Any, Any]:
    """按文件路径只读加载 p21_engine/chan_struct.py 的 pens / cen_shared / merge_centers。

    与 build.py 同样不能 `from chan_struct import ...`：本包名为 chan_struct，
    sys.modules 已占用该名字。加载后不复写、不修改该文件。
    """
    if not _P21_CHAN_STRUCT.exists():
        raise RuntimeError(f"自家笔/中枢依赖缺失: {_P21_CHAN_STRUCT}")
    spec = importlib.util.spec_from_file_location("_s2_p21_chan_struct", _P21_CHAN_STRUCT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"自家笔/中枢依赖无法加载: {_P21_CHAN_STRUCT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.pens, module.cen_shared, module.merge_centers


def _valid_rows(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [r for r in rows if str(r.get("t")) != "0"]


def _own_endpoints(valid: List[Dict[str, Any]]) -> List[Tuple[int, str, float]]:
    """自家笔端点 [(bar_idx, 'H'|'L', price)]（无 sdt 概念，用 idx 对齐）。"""
    pens, _cen, _merge = _own_impl()
    px = [{"d": str(r["d"]), "h": float(r["h"]), "l": float(r["l"])} for r in valid]
    return pens(px)


def _pen_side(seq: Sequence[Tuple[int, str, float]], j: int,
              dates: Sequence[str]) -> Dict[str, Any]:
    """seq[j-1] → seq[j] 这一笔的记录（自家笔的两端即笔的高低）。"""
    a, b = seq[j - 1], seq[j]
    up = float(b[2]) > float(a[2])
    return {
        "i0": int(a[0]),
        "i1": int(b[0]),
        "sdt": str(dates[a[0]]),
        "edt": str(dates[b[0]]),
        "up": up,
        "direction": "向上" if up else "向下",
        "high": round(max(float(a[2]), float(b[2])), 2),
        "low": round(min(float(a[2]), float(b[2])), 2),
        "power": round(abs(float(b[2]) - float(a[2])), 2),
    }


def _own_centers(
    seq: Sequence[Tuple[int, str, float]], dates: Sequence[str]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """cen_shared → merge_centers(默认 factor=0.5 / breakdown=0.3) → 中枢记录。

    中枢 span = 笔端点 seq[k..last]；进入笔 = seq[k-1]→seq[k]，离开笔 = seq[last]→seq[last+1]
    （与 czsc `entry.edt == zs.sdt` / `exit.sdt == zs.edt` 同一对齐口径）。
    """
    _pens, cen_shared, merge_centers = _own_impl()
    merged = merge_centers(cen_shared(list(seq)))
    records: List[Dict[str, Any]] = []
    prev = None
    for i, c in enumerate(merged):
        k, last = int(c["k"]), int(c["last"])
        span = seq[k:last + 1]
        zg, zd = round(float(c["zg"]), 2), round(float(c["zd"]), 2)
        direction, gap = (None, None) if prev is None else _pair_direction(
            _Pair(prev["zg"], prev["zd"]), _Pair(zg, zd)
        )
        sdir = "向上" if float(seq[k + 1][2]) > float(seq[k][2]) else "向下"
        edir = "向上" if float(seq[last][2]) > float(seq[last - 1][2]) else "向下"
        records.append({
            "i": i,
            "sdt": str(dates[seq[k][0]]),
            "edt": str(dates[seq[last][0]]),
            "zg": zg,
            "zd": zd,
            "gg": round(max(float(x[2]) for x in span), 2),
            "dd": round(min(float(x[2]) for x in span), 2),
            "n_bi": last - k,
            "sdir": sdir,
            "edir": edir,
            "dir_vs_prev": direction,
            "gap": gap,
            "is_valid": None,  # 自家无 is_valid 语义
            "_k": k,
            "_last": last,
        })
        prev = records[-1]
    return records, [{"k": int(c["k"]), "last": int(c["last"]),
                      "zd": float(c["zd"]), "zg": float(c["zg"])} for c in merged]


class _Pair:
    __slots__ = ("zg", "zd")

    def __init__(self, zg: float, zd: float) -> None:
        self.zg = zg
        self.zd = zd


def _trace_own(
    seq: Sequence[Tuple[int, str, float]], dates: Sequence[str],
    centers: List[Dict[str, Any]], trends: List[Dict[str, Any]],
    params: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """逐趋势链的进入/离开段与背驰门结果（用于 L3 与归因，不限有点链）。

    取段口径与 S1 `points.py` `_marked_point` 完全一致：只按位置对齐，不做方向过滤。
    czsc 侧 `entry.edt == zs.sdt` / `exit.sdt == zs.edt`；自家侧等价为
    `seq[k-1]→seq[k]`（中枢首笔之前的那一笔）/ `seq[last]→seq[last+1]`（尾笔之后的那一笔）。
    """
    out: List[Dict[str, Any]] = []
    for trend in trends:
        last_i = trend["centers"][-1]
        c = centers[last_i]
        k, last = c["_k"], c["_last"]
        entry = _pen_side(seq, k, dates) if k >= 1 else None
        exit_ = _pen_side(seq, last + 1, dates) if last + 1 < len(seq) else None
        rec = {
            "trend_id": trend["id"],
            "direction": trend["direction"],
            "n_centers": len(trend["centers"]),
            "center_last": last_i,
            "center_sdt": c["sdt"],
            "center_edt": c["edt"],
            "zg": c["zg"],
            "zd": c["zd"],
            "entry": entry,
            "exit": exit_,
        }
        rec.update(_gate(rec, trend["direction"], params))
        out.append(rec)
    return out


def _trace_czsc(czsc_obj: Any, params: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """czsc 侧逐链轨迹：与 S1 `_marked_point` 同判据（只读复算，不改 S1）。"""
    from .points import _center_records, _d

    centers = _center_records(czsc_obj.zs_list, bool(params["filter_invalid_zs"]))
    trends = _trends(centers, int(params["min_centers"]))
    out: List[Dict[str, Any]] = []
    for trend in trends:
        last_i = trend["centers"][-1]
        z = czsc_obj.zs_list[last_i]
        entry = next((b for b in czsc_obj.bi_list if _d(b.edt) == _d(z.sdt)), None)
        exit_ = next((b for b in czsc_obj.bi_list if _d(b.sdt) == _d(z.edt)), None)
        rec = {
            "trend_id": trend["id"],
            "direction": trend["direction"],
            "n_centers": len(trend["centers"]),
            "center_last": last_i,
            "center_sdt": _d(z.sdt),
            "center_edt": _d(z.edt),
            "zg": round(float(z.zg), 2),
            "zd": round(float(z.zd), 2),
            "entry": _bi_side(entry),
            "exit": _bi_side(exit_),
        }
        rec.update(_gate(rec, trend["direction"], params))
        out.append(rec)
    return centers, trends, out


def _bi_side(bi: Any) -> Optional[Dict[str, Any]]:
    if bi is None:
        return None
    from .points import _d

    up = "上" in str(bi.direction)
    return {
        "i0": None,
        "i1": None,
        "sdt": _d(bi.sdt),
        "edt": _d(bi.edt),
        "up": up,
        "direction": "向上" if up else "向下",
        "high": round(float(bi.high), 2),
        "low": round(float(bi.low), 2),
        "power": round(float(bi.power), 2),
    }


def _gate(rec: Dict[str, Any], direction: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """背驰门：ratio ≤ 阈值 且（require_new_extreme 时）创新极值。"""
    entry, exit_ = rec["entry"], rec["exit"]
    if entry is None or exit_ is None:
        return {"ratio": None, "new_extreme": None, "gate": "缺进入段/离开段"}
    if entry["power"] == 0:
        return {"ratio": None, "new_extreme": None, "gate": "进入段力度为 0"}
    ratio = float(exit_["power"]) / float(entry["power"])
    down = direction == "down"
    extreme = (float(exit_["low"]) < float(rec["zd"])) if down else (float(exit_["high"]) > float(rec["zg"]))
    limit = float(params["divergence_ratio"])
    if ratio > limit:
        gate = "ratio>limit"
    elif params["require_new_extreme"] and not extreme:
        gate = "未创新极值"
    else:
        gate = "pass"
    return {"ratio": round(ratio, 4), "new_extreme": bool(extreme), "gate": gate}


def find_own_structural_points(
    rows: List[Dict[str, Any]],
    code: str = "",
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """rows（缓存格式）→ 自家引擎结构点 JSON（schema 对齐 S1 §2，source.engine=own(pens+cen_shared)）。"""
    resolved = _validate_params(params)
    if bool(resolved["filter_invalid_zs"]):
        raise ValueError("own 侧无 zs.is_valid 语义，filter_invalid_zs 不支持启用")
    valid = _valid_rows(rows)
    if not valid:
        raise RuntimeError("rows 为空")
    dates = [str(r["d"]) for r in valid]
    seq = _own_endpoints(valid)
    centers, merged = _own_centers(seq, dates)
    trends = _trends(centers, int(resolved["min_centers"]))
    traces = _trace_own(seq, dates, centers, trends, resolved)

    limit = float(resolved["divergence_ratio"])
    points: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for trend, trace in zip(trends, traces):
        last_i = trace["center_last"]
        base = {"trend_id": trend["id"], "center_last": last_i}
        if trace["entry"] is None or trace["exit"] is None:
            skipped.append(dict(base, why="缺进入段/离开段"))
            continue
        if trace["ratio"] is None:
            skipped.append(dict(base, why="进入段力度为 0，ratio 不可计算"))
            continue
        if trace["ratio"] > limit:
            skipped.append(dict(base, why="ratio %.3f > %.2f" % (trace["ratio"], limit)))
            continue
        if resolved["require_new_extreme"] and not trace["new_extreme"]:
            skipped.append(dict(base, why="ratio %.3f ≤ %.2f 但未创新极值" % (trace["ratio"], limit)))
            continue
        exit_pen = trace["exit"]
        exit_pos = int(exit_pen["i1"])
        reverse = any(
            (float(seq[j + 1][2]) > float(seq[j][2])) != bool(exit_pen["up"])
            for j in range(exit_pen["i1"], len(seq) - 1)
        )
        later_center = any(c["_k"] > centers[last_i]["_last"] for c in centers)
        down = trend["direction"] == "down"
        point = {
            "id": None,
            "kind": "趋势终结",
            "direction": trend["direction"],
            "d": str(dates[exit_pos]),
            "price": exit_pen["low"] if down else exit_pen["high"],
            "confirmed": bool(reverse or later_center),
            "trend_id": trend["id"],
            "center_last": last_i,
            "centers": list(trend["centers"]),
            "entry_bi": {k: trace["entry"][k] for k in ("sdt", "edt", "direction", "power", "low", "high")},
            "exit_bi": {k: exit_pen[k] for k in ("sdt", "edt", "direction", "power", "low", "high")},
            "power": {
                "entry": round(float(trace["entry"]["power"]), 2),
                "exit": round(float(exit_pen["power"]), 2),
                "ratio": round(float(trace["ratio"]), 4),
                "metric": resolved["metric"],
            },
            "change_ref": None,  # 自家笔无 change 字段，不臆造
            "new_extreme": bool(trace["new_extreme"]),
            "reason": "%d 个同向不重叠%s中枢 + 离开段背驰(power %.3f≤%.2f)%s" % (
                trace["n_centers"], "下跌" if down else "上涨", trace["ratio"], limit,
                ("且创新低" if down else "且创新高") if trace["new_extreme"] else "",
            ),
            "_idx": exit_pos,
        }
        points.append(point)

    points = _dedupe(points, int(resolved["dedupe_bars"]))
    for idx, p in enumerate(points):
        p["id"] = idx
        p.pop("_idx", None)

    for c in centers:
        c.pop("_k", None)
        c.pop("_last", None)

    return {
        "code": code,
        "status": "ok",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": {
            "data": "screen_cache rows（baostock daily, adjustflag=3(不复权)）",
            "engine": OWN_ENGINE,
            "pen": "p21_engine/chan_struct.py:pens（只读引用）",
            "center": "cen_shared(pens) → merge_centers(factor=0.5, breakdown=0.3)",
            "power": "T0a 锁定：|high - low|（笔两端点极值差）",
        },
        "params": resolved,
        "bars": {
            "valid": len(valid),
            "excluded_suspended": len(rows) - len(valid),
            "first_d": dates[0],
            "last_d": dates[-1],
        },
        "centers": centers,
        "trends": trends,
        "points": points,
        "skipped": skipped,
    }


# ---------------------------------------------------------------- 对账（S2）

TOL_BARS = 2        # 点匹配容差：±2 交易日（R6）
TOL_PRICE = 0.015   # 点匹配容差：±1.5%（R6）


def _dates_of(rows: Sequence[Dict[str, Any]]) -> List[str]:
    return [str(r["d"]) for r in _valid_rows(rows)]


def _day_index(dates: Sequence[str]) -> Dict[str, int]:
    return {d: i for i, d in enumerate(dates)}


def _diff_days(a: Optional[str], b: Optional[str], idx: Dict[str, int]) -> Optional[int]:
    if not a or not b:
        return None
    ia, ib = idx.get(a), idx.get(b)
    if ia is None or ib is None:
        return None
    return abs(ia - ib)


def _pct(a: float, b: float) -> float:
    base = max(abs(a), abs(b), 1e-9)
    return abs(a - b) / base


def _endpoints_czsc(czsc_obj: Any) -> List[Dict[str, Any]]:
    from .points import _d

    out: List[Dict[str, Any]] = []
    if not czsc_obj.bi_list:
        return out
    first = czsc_obj.bi_list[0]
    out.append({"d": _d(first.sdt), "t": "H" if first.fx_a.fx == first.high else "L",
                "p": round(float(first.fx_a.fx), 2)})
    for b in czsc_obj.bi_list:
        up = "上" in str(b.direction)
        out.append({"d": _d(b.edt), "t": "H" if up else "L",
                    "p": round(float(b.high if up else b.low), 2)})
    return out


def _l0_divergence_dates(seq: Sequence[Tuple[int, str, float]], dates: Sequence[str],
                         czsc_obj: Any) -> Tuple[List[str], int, int]:
    """笔端点（日期, 价位, 顶底）逐点对齐；返回差异日期全集 + 两侧独有数。"""
    own = [{"d": str(dates[i]), "t": t, "p": round(float(p), 2)} for i, t, p in seq]
    cz = _endpoints_czsc(czsc_obj) if czsc_obj is not None else []
    by_date_own = {x["d"]: x for x in own}
    by_date_cz = {x["d"]: x for x in cz}
    only_own = [d for d in by_date_own if d not in by_date_cz]
    only_cz = [d for d in by_date_cz if d not in by_date_own]
    mismatch = [d for d in set(by_date_own) & set(by_date_cz)
                if abs(by_date_own[d]["p"] - by_date_cz[d]["p"]) > 0.005
                or by_date_own[d]["t"] != by_date_cz[d]["t"]]
    return sorted(set(only_own) | set(only_cz) | set(mismatch)), len(only_own), len(only_cz)


def _layer0(seq: Sequence[Tuple[int, str, float]], dates: Sequence[str],
            czsc_obj: Any) -> Tuple[Dict[str, Any], List[str]]:
    own_n = len(seq)
    cz_n = 0 if czsc_obj is None else len(czsc_obj.bi_list) + 1
    diff_dates, only_own_n, only_cz_n = _l0_divergence_dates(seq, dates, czsc_obj)
    summary = {
        "own": own_n,
        "czsc": cz_n,
        "common": own_n - only_own_n,
        "only_own": only_own_n,
        "only_czsc": only_cz_n,
        "only_own_n": only_own_n,
        "only_czsc_n": only_cz_n,
        "same_date_diff_value_n": max(0, len(diff_dates) - only_own_n - only_cz_n),
        "first_divergence_d": diff_dates[0] if diff_dates else None,
        "identical": not diff_dates,
        "diff_dates_sample": diff_dates[:10],
    }
    return summary, diff_dates


def _layer1(own_centers: List[Dict[str, Any]], cz_centers: List[Dict[str, Any]],
            idx: Dict[str, int]) -> Dict[str, Any]:
    used = set()
    matched = []
    for a in own_centers:
        hit = None
        for b in cz_centers:
            if b["i"] in used:
                continue
            ds, de = _diff_days(a["sdt"], b["sdt"], idx), _diff_days(a["edt"], b["edt"], idx)
            if ds is None or de is None or ds > TOL_BARS or de > TOL_BARS:
                continue
            if _pct(a["zg"], b["zg"]) <= TOL_PRICE and _pct(a["zd"], b["zd"]) <= TOL_PRICE:
                hit = b
                break
        if hit is not None:
            used.add(hit["i"])
            matched.append({"own_i": a["i"], "czsc_i": hit["i"],
                            "own": [a["sdt"], a["edt"], a["zg"], a["zd"]],
                            "czsc": [hit["sdt"], hit["edt"], hit["zg"], hit["zd"]]})
    return {
        "own": len(own_centers),
        "czsc": len(cz_centers),
        "matched": len(matched),
        "examples": matched[:3],
        "only_own_n": len(own_centers) - len(matched),
        "only_czsc_n": len(cz_centers) - len(matched),
        "notes": "口径差异预期：czsc ZS 构造上相邻不重叠；自家 merge_centers 延伸取交集/破位新生",
    }


def _layer2(own_trends: List[Dict[str, Any]], cz_trends: List[Dict[str, Any]],
            idx: Dict[str, int]) -> Dict[str, Any]:
    used = set()
    matched = []
    for a in own_trends:
        hit = None
        for b in cz_trends:
            if b["id"] in used or b["direction"] != a["direction"]:
                continue
            ds = _diff_days(a["start_dt"], b["start_dt"], idx)
            de = _diff_days(a["end_dt"], b["end_dt"], idx)
            if ds is None or de is None or ds > TOL_BARS or de > TOL_BARS:
                continue
            hit = b
            break
        if hit is not None:
            used.add(hit["id"])
            matched.append({"own_trend": a["id"], "czsc_trend": hit["id"],
                            "direction": a["direction"],
                            "own_n": len(a["centers"]), "czsc_n": len(hit["centers"]),
                            "own_span": [a["start_dt"], a["end_dt"]],
                            "czsc_span": [hit["start_dt"], hit["end_dt"]]})
    return {
        "own": len(own_trends),
        "czsc": len(cz_trends),
        "matched": len(matched),
        "examples": matched[:3],
        "own_center_count_dist": _count_dist([len(t["centers"]) for t in own_trends]),
        "czsc_center_count_dist": _count_dist([len(t["centers"]) for t in cz_trends]),
    }


def _count_dist(values: Sequence[int]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for v in values:
        out[str(v)] = out.get(str(v), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def _layer3(own_traces: List[Dict[str, Any]], cz_traces: List[Dict[str, Any]],
            own_points: List[Dict[str, Any]], cz_points: List[Dict[str, Any]],
            idx: Dict[str, int]) -> Dict[str, Any]:
    a = _pick_trace(own_traces, own_points, idx)
    b = _pick_trace(cz_traces, cz_points, idx)
    return {
        "entry_power_own": None if not a or not a.get("entry") else a["entry"]["power"],
        "entry_power_czsc": None if not b or not b.get("entry") else b["entry"]["power"],
        "exit_power_own": None if not a or not a.get("exit") else a["exit"]["power"],
        "exit_power_czsc": None if not b or not b.get("exit") else b["exit"]["power"],
        "ratio_own": None if not a else a.get("ratio"),
        "ratio_czsc": None if not b else b.get("ratio"),
        "metric_locked": POWER_LOCKED,
        "power_approx": not POWER_LOCKED,
        "own_chain": None if not a else _trace_brief(a),
        "czsc_chain": None if not b else _trace_brief(b),
    }


def _trace_brief(t: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "trend_id": t["trend_id"], "direction": t["direction"], "n_centers": t["n_centers"],
        "center": [t["center_sdt"], t["center_edt"], t["zg"], t["zd"]],
        "entry": None if not t["entry"] else [t["entry"]["sdt"], t["entry"]["edt"], t["entry"]["power"]],
        "exit": None if not t["exit"] else [t["exit"]["sdt"], t["exit"]["edt"], t["exit"]["power"]],
        "ratio": t.get("ratio"), "new_extreme": t.get("new_extreme"), "gate": t.get("gate"),
    }


def _pick_trace(traces: List[Dict[str, Any]], points: List[Dict[str, Any]],
                idx: Dict[str, int]) -> Optional[Dict[str, Any]]:
    if not traces:
        return None
    if points:
        last = points[-1]
        for t in traces:
            if t["trend_id"] == last["trend_id"]:
                return t
        return traces[-1]
    return traces[-1]


def _layer4(own_points: List[Dict[str, Any]], cz_points: List[Dict[str, Any]],
            idx: Dict[str, int]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    used = set()
    matched = []
    own_miss, cz_miss = [], []
    for a in own_points:
        hit = None
        for b in cz_points:
            if b["id"] in used or b["direction"] != a["direction"]:
                continue
            dd = _diff_days(a["d"], b["d"], idx)
            if dd is None or dd > TOL_BARS:
                continue
            if _pct(a["price"], b["price"]) <= TOL_PRICE:
                hit = b
                break
        if hit is None:
            own_miss.append(a)
        else:
            used.add(hit["id"])
            matched.append({"own_id": a["id"], "czsc_id": hit["id"], "direction": a["direction"],
                            "own": [a["d"], a["price"]], "czsc": [hit["d"], hit["price"]],
                            "d_bars": _diff_days(a["d"], hit["d"], idx),
                            "price_diff_pct": round(_pct(a["price"], hit["price"]) * 100, 3)})
    cz_miss = [b for b in cz_points if b["id"] not in used]
    return ({
        "own": [[p["d"], p["price"], p["direction"]] for p in own_points],
        "czsc": [[p["d"], p["price"], p["direction"]] for p in cz_points],
        "matched": matched,
        "missed": [[p["d"], p["price"], p["direction"]] for p in own_miss],
        "czsc_only": [[p["d"], p["price"], p["direction"]] for p in cz_miss],
    }, own_miss + cz_miss)


def _counterpart(trace: Dict[str, Any], other_traces: List[Dict[str, Any]],
                 idx: Dict[str, int]) -> Optional[Dict[str, Any]]:
    best, best_d = None, None
    for t in other_traces:
        ds = _diff_days(trace["center_sdt"], t["center_sdt"], idx)
        de = _diff_days(trace["center_edt"], t["center_edt"], idx)
        dist = (ds if ds is not None else 999) + (de if de is not None else 999)
        if best_d is None or dist < best_d:
            best, best_d = t, dist
    return best


def _attribute(trace: Dict[str, Any], other_traces: List[Dict[str, Any]],
               idx: Dict[str, int], side: str, l0_dates: Sequence[str]) -> Dict[str, Any]:
    """失配点归因：沿 L0→L1→L2→L3→L4 找最早差异层。

    L0 判定只看「点窗口」= 生成该点的离开段笔（±TOL_BARS）。原实现用整条中枢跨度，
    跨度可达数月到数年，几乎必然含端点分歧，会把全部失配都吞进 L0（掩盖 L1/L2 真因）。
    """
    anchor = trace.get("exit") or {
        "sdt": trace["center_sdt"], "edt": trace["center_edt"]}
    i_lo, i_hi = idx.get(anchor["sdt"]), idx.get(anchor["edt"])
    if i_lo is None or i_hi is None:
        local: List[str] = []
        lo, hi = anchor["sdt"], anchor["edt"]
    else:
        lo_i, hi_i = min(i_lo, i_hi) - TOL_BARS, max(i_lo, i_hi) + TOL_BARS
        local = [d for d in l0_dates if d in idx and lo_i <= idx[d] <= hi_i]
        lo, hi = anchor["sdt"], anchor["edt"]
    if local:
        return {"side": side, "layer": "L0",
                "why": "点窗口（离开段 %s~%s）内笔端点分歧（如 %s）" % (lo, hi, local[0]),
                "local_l0_dates": local[:5]}
    other = _counterpart(trace, other_traces, idx)
    if other is None:
        return {"side": side, "layer": "L1", "why": "对方无任何趋势链（中枢数量不足）"}
    ds = _diff_days(trace["center_sdt"], other["center_sdt"], idx)
    de = _diff_days(trace["center_edt"], other["center_edt"], idx)
    span_txt = "中枢起止差 {} / {} 个交易日（{}~{} vs {}~{}）".format(
        ds, de, trace["center_sdt"], trace["center_edt"],
        other["center_sdt"], other["center_edt"])
    if _pct(trace["zg"], other["zg"]) > TOL_PRICE or _pct(trace["zd"], other["zd"]) > TOL_PRICE:
        return {"side": side, "layer": "L1",
                "why": "对应中枢 zg/zd 差异>{:.1%}（{}/{} vs {}/{}）；{}".format(
                    TOL_PRICE, trace["zg"], trace["zd"], other["zg"], other["zd"], span_txt)}
    if (ds is not None and ds > TOL_BARS) or (de is not None and de > TOL_BARS):
        return {"side": side, "layer": "L1",
                "why": "对应中枢边界外扩（zg/zd 在容差内）；" + span_txt}
    if (trace["n_centers"] != other["n_centers"]) or (trace["direction"] != other["direction"]):
        return {"side": side, "layer": "L2", "why": "趋势链中枢数/方向不同（%d/%s vs %d/%s）" % (
            trace["n_centers"], trace["direction"], other["n_centers"], other["direction"])}
    if trace.get("ratio") is None or other.get("ratio") is None:
        return {"side": side, "layer": "L3", "why": "进入/离开段缺失或力度不可算（%s vs %s）" % (
            trace.get("gate"), other.get("gate"))}
    if _pct(trace["ratio"], other["ratio"]) > 0.05:
        return {"side": side, "layer": "L3", "why": "ratio 差异>5%({:.3f} vs {:.3f})".format(
            trace["ratio"], other["ratio"])}
    if (trace.get("new_extreme") != other.get("new_extreme")) or (
            trace.get("gate") != other.get("gate")):
        return {"side": side, "layer": "L3", "why": "背驰门结果不同（新极值 %s/%s）" % (
            trace.get("new_extreme"), other.get("new_extreme"))}
    return {"side": side, "layer": "L4", "why": "结构与力度一致，仅点坐标超出容差（±2 根 / ±1.5%）"}


def reconcile_code(code: str, own_rows: List[Dict[str, Any]],
                   own_params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """单票 L0-L4 对账。own_rows 取自 screen_cache；czsc 侧取自 chan_cache（S1 通道）。"""
    from .fetch import load_or_fetch
    from .points import find_structural_points

    params = _validate_params(own_params)
    own = find_own_structural_points(own_rows, code, params)

    chan_rows, _meta = load_or_fetch(code)
    cz_status = "ok"
    try:
        cz = find_structural_points(chan_rows, code, params)
    except InsufficientBars as exc:
        cz = {"code": code, "status": "insufficient_bars", "error": str(exc),
              "centers": [], "trends": [], "points": [], "skipped": [], "bars": {}}
        cz_status = "insufficient_bars"

    dates = _dates_of(own_rows)
    idx = _day_index(dates)
    seq = _own_endpoints(_valid_rows(own_rows))
    try:
        czsc_obj, _df, _bars = build_czsc(chan_rows, code)
    except InsufficientBars:
        czsc_obj = None
    l0, l0_dates = _layer0(seq, dates, czsc_obj)

    l1 = _layer1(own["centers"], cz["centers"], idx)
    l2 = _layer2(own["trends"], cz["trends"], idx)
    own_traces = _trace_own(seq, dates, _own_centers(seq, dates)[0], own["trends"], params)
    if czsc_obj is None:
        cz_traces: List[Dict[str, Any]] = []
    else:
        _cz_centers, _cz_trends, cz_traces = _trace_czsc(czsc_obj, params)
    l3 = _layer3(own_traces, cz_traces, own["points"], cz["points"], idx)
    l4, misses = _layer4(own["points"], cz["points"], idx)

    attributions = []
    for p in misses:
        is_own = any(p["d"] == q["d"] and p["price"] == q["price"] for q in own["points"])
        trace = _pick_trace(own_traces if is_own else cz_traces,
                            [p] if is_own else [p], idx)
        if trace is None:
            continue
        att = _attribute(trace, cz_traces if is_own else own_traces, idx,
                         "own" if is_own else "czsc", l0_dates)
        att.update({"d": p["d"], "price": p["price"], "direction": p["direction"]})
        attributions.append(att)

    if attributions:
        order = ["L0", "L1", "L2", "L3", "L4"]
        verdict_layer = min((a["layer"] for a in attributions), key=order.index)
        verdict = "最早差异层=%s；失配 %d 个（own 独有 %d / czsc 独有 %d）" % (
            verdict_layer, len(attributions),
            len(l4["missed"]), len(l4["czsc_only"]))
    elif not own["points"] and not cz["points"]:
        verdict_layer = "none"
        verdict = ("双 0：两侧均无结构点（czsc 侧 insufficient_bars，不作判据一致证据）"
                   if czsc_obj is None else "双 0：两侧均无结构点（仅同为零，不作判据一致证据）")
    else:
        verdict_layer = "none"
        verdict = "点全部匹配（%d 对），差异未穿透到 L4" % len(l4["matched"])

    if l0["identical"]:
        first_diff = None
    else:
        first_diff = "L0"
    return {
        "code": code,
        "status": "ok",
        "czsc_status": cz_status,
        "params": params,
        "bars": own["bars"],
        "layers": {
            "L0_pens": l0,
            "L1_centers": l1,
            "L2_trends": l2,
            "L3_power": l3,
            "L4_points": l4,
        },
        "attribution": attributions,
        "first_diff_layer": first_diff,
        "verdict_layer": verdict_layer,
        "verdict": verdict,
        "source": {"own": OWN_ENGINE, "czsc": "chan_struct.points (czsc 1.0.2)",
                   "power_approx": not POWER_LOCKED},
    }


def _screen_rows(code: str) -> List[Dict[str, Any]]:
    path = _SCREEN_CACHE / f"{code.replace('.', '_')}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    return list(payload["rows"]) if isinstance(payload, dict) else list(payload)


def sample_codes() -> List[str]:
    """S1 六票 + 全量验收自选池 35 票（去重）。35 票清单证据：baseline_new.json。"""
    base = _PROJECT_ROOT / "docs" / "verify" / "full_watchlist_20261027" / "baseline_new.json"
    records = json.loads(base.read_text(encoding="utf-8"))
    watch = {str(x["code"]).replace("_", ".") for x in records}
    s1 = ["sz.300085", "sh.600671", "sh.600580", "sz.000099", "sz.300270", "sz.301531"]
    return sorted(set(s1) | watch)


def run_batch(output_dir: Optional[Path] = None) -> Dict[str, Any]:
    out_dir = Path(output_dir) if output_dir else _S2_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for code in sample_codes():
        own_rows = _screen_rows(code)
        rec = reconcile_code(code, own_rows)
        path = out_dir / f"reconcile_{code.replace('.', '_')}.json"
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        summary.append(rec)
        print("%s | L0 %s | L1 %s/%s | L2 %s/%s | L4 own %d cz %d match %d | %s" % (
            code,
            "same" if rec["layers"]["L0_pens"]["identical"] else "diff(%d/%d)" % (
                rec["layers"]["L0_pens"]["only_own_n"], rec["layers"]["L0_pens"]["only_czsc_n"]),
            rec["layers"]["L1_centers"]["own"], rec["layers"]["L1_centers"]["czsc"],
            rec["layers"]["L2_trends"]["own"], rec["layers"]["L2_trends"]["czsc"],
            len(rec["layers"]["L4_points"]["own"]), len(rec["layers"]["L4_points"]["czsc"]),
            len(rec["layers"]["L4_points"]["matched"]), rec["verdict_layer"]))
    return {"count": len(summary), "summary": summary}


if __name__ == "__main__":  # pragma: no cover
    run_batch()
