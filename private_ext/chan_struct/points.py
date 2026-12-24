# -*- coding: utf-8 -*-
"""缠论结构线 S1：结构点（只做趋势终结 D3）。

口径（施工单 2026-10-28 / 备忘录 §4.4 R2-R6）：
    - 中枢方向对：相邻中枢 `[zd, zg]` 不重叠且同向才成对；触及（interval 重叠）记 touch，不算同向。
    - 趋势链：连续 ≥ min_centers 个同向不重叠中枢。
    - 结构点：只对趋势链最后一个中枢做「进入段 vs 离开段」力度背驰判定，
      背驰成立才落点，否则进 skipped（不外推、不补笔）。
    - 确认状态：离开段之后已有反向已完成笔或反向中枢 → confirmed=true，否则 false。

隔离约束（同 S0）：不 import 选股链路，不读写 screen_cache / screen_tasks，
输出不含 score / 强度 / 链字母 / dev / 角度 / 轨道 / 买卖类型等数字或交易字段。
"""
from __future__ import annotations

import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import czsc

from .build import CZSC_MAX_BI, build_czsc

DEFAULT_PARAMS: Dict[str, Any] = {
    "metric": "power",
    "divergence_ratio": 0.8,
    "require_new_extreme": True,
    "require_reverse_break": False,          # REQ-007：默认关闭（全池影响面 8.4 倍，见施工单）
    "reverse_break_min_margin": 0.05,        # REQ-007：反向突破相对前一中枢 gg/dd 的最小幅度
    "dedupe_bars": 2,
    "min_centers": 2,
    "filter_invalid_zs": False,
}

_SUPPORTED_METRIC = ("power",)


def _d(value: Any) -> str:
    """czsc datetime → 'YYYY-MM-DD'。"""
    return str(value)[:10]


def _dir_text(value: Any) -> str:
    return str(getattr(value, "value", value))


def _is_up(direction: str) -> bool:
    return direction in ("向上", "up", "Up")


def _pair_direction(a: Any, b: Any) -> Tuple[Optional[str], Optional[float]]:
    """相邻中枢方向：b 在 a 之上 → up；b 在 a 之下 → down；其余（含触及）→ touch。"""
    if float(b.zd) > float(a.zg):
        return "up", round(float(b.zd) - float(a.zg), 2)
    if float(b.zg) < float(a.zd):
        return "down", round(float(a.zd) - float(b.zg), 2)
    return "touch", 0.0


def _center_records(zs_list: Sequence[Any], filter_invalid: bool) -> List[Dict[str, Any]]:
    """中枢列表（含相对前中枢的方向与缺口）。filter_invalid 默认 False —— is_valid 语义未核实。"""
    recs: List[Dict[str, Any]] = []
    prev = None
    for i, z in enumerate(zs_list):
        flag = getattr(z, "is_valid", None)
        is_valid = bool(flag()) if callable(flag) else bool(flag)
        if filter_invalid and not is_valid:
            continue
        direction, gap = (None, None) if prev is None else _pair_direction(prev, z)
        recs.append({
            "i": i,
            "sdt": _d(z.sdt),
            "edt": _d(z.edt),
            "zg": round(float(z.zg), 2),
            "zd": round(float(z.zd), 2),
            "gg": round(float(z.gg), 2),
            "dd": round(float(z.dd), 2),
            "n_bi": len(z.bis),
            "sdir": _dir_text(z.sdir),
            "edir": _dir_text(z.edir),
            "dir_vs_prev": direction,
            "gap": gap,
            "is_valid": is_valid,
        })
        prev = z
    return recs


def _trends(centers: List[Dict[str, Any]], min_centers: int) -> List[Dict[str, Any]]:
    """连续同向非 touch 的相邻对 → 趋势链（链内中枢数 ≥ min_centers）。"""
    trends: List[Dict[str, Any]] = []
    i = 1
    while i < len(centers):
        direction = centers[i]["dir_vs_prev"]
        if direction not in ("up", "down"):
            i += 1
            continue
        j = i
        while j + 1 < len(centers) and centers[j + 1]["dir_vs_prev"] == direction:
            j += 1
        if j - i + 2 >= min_centers:
            trends.append({
                "id": len(trends),
                "direction": direction,
                "centers": [centers[k]["i"] for k in range(i - 1, j + 1)],
                "start_dt": centers[i - 1]["sdt"],
                "end_dt": centers[j]["edt"],
            })
        i = j + 1
    return trends


def _bi_record(bi: Any) -> Dict[str, Any]:
    return {
        "sdt": _d(bi.sdt),
        "edt": _d(bi.edt),
        "direction": _dir_text(bi.direction),
        "power": round(float(bi.power), 2),
        "low": round(float(bi.low), 2),
        "high": round(float(bi.high), 2),
    }


def _exit_side(bi: Any) -> str:
    return "low" if not _is_up(_dir_text(bi.direction)) else "high"


def _reverse_break(last: Any, prev: Any, down: bool,
                   min_margin: float) -> Tuple[bool, Optional[Any], Optional[float]]:
    """REQ-007：末中枢最后一笔是否反向突破前一中枢 gg/dd（含最小幅度门）。

    down 链：末笔向上且 high > prev.gg，且 (high - gg)/gg ≥ min_margin
    up   链：末笔向下且 low  < prev.dd，且 (dd - low)/dd ≥ min_margin
    无原始笔 → 不成立，不回退到其他笔代替。
    返回 (是否成立, 反向笔|None, 突破幅度|None)。
    """
    if not last.bis:
        return False, None, None
    rev_bi = last.bis[-1]
    if down:
        if not (_is_up(_dir_text(rev_bi.direction)) and float(rev_bi.high) > float(prev.gg)):
            return False, rev_bi, None
        margin = (float(rev_bi.high) - float(prev.gg)) / float(prev.gg)
    else:
        if not (not _is_up(_dir_text(rev_bi.direction)) and float(rev_bi.low) < float(prev.dd)):
            return False, rev_bi, None
        margin = (float(prev.dd) - float(rev_bi.low)) / float(prev.dd)
    if margin < min_margin:
        return False, rev_bi, None
    return True, rev_bi, margin


def _is_confirmed(exit_: Any, bi_list: Sequence[Any], center_count_after, center_last: int,
                  exit_idx: Optional[int] = None) -> bool:
    """确认状态：离开段之后已有反向已完成笔，或离开中枢之后仍有中枢。"""
    if exit_idx is None:
        exit_idx = bi_list.index(exit_)
    reverse_bi = any(
        _is_up(_dir_text(b.direction)) != _is_up(_dir_text(exit_.direction))
        for b in bi_list[exit_idx + 1:]
    )
    return bool(reverse_bi or center_count_after(center_last))


def _reverse_break_point(trend: Dict[str, Any], center_last: int, last: Any, prev: Any, entry: Any,
                         entry_power: float, exit_: Any, rev_bi: Any, break_margin: float, down: bool,
                         ratio: float, params: Dict[str, Any], bi_list: Sequence[Any],
                         center_count_after) -> Dict[str, Any]:
    """反向突破成立时的结构点。

    坐标口径：反向笔终点 + 反向笔极值（down 取 high、up 取 low），与原路径
    「离开段终点 + 离开段极值」不同，由 gate 字段显式标注。
    power.ratio 沿用门控量语义（exit_/entry）；反向笔/进入段的比值另记 break_ratio。
    break_margin 为反向笔突破前一中枢 gg/dd 的相对幅度（判据门控量）。
    """
    rev_idx = bi_list.index(rev_bi)
    price = float(rev_bi.high) if down else float(rev_bi.low)
    prev_word = "gg" if down else "dd"
    prev_extreme = float(getattr(prev, prev_word))
    return {
        "id": None,
        "kind": "趋势终结",
        "direction": "down" if down else "up",
        "d": _d(rev_bi.edt),
        "price": round(price, 2),
        "confirmed": _is_confirmed(exit_, bi_list, center_count_after, center_last),
        "trend_id": trend["id"],
        "center_last": center_last,
        "centers": list(trend["centers"]),
        "entry_bi": _bi_record(entry),
        "exit_bi": _bi_record(rev_bi),
        "power": {
            "entry": round(entry_power, 2),
            "exit": round(float(exit_.power), 2),
            "ratio": round(ratio, 4),
            "metric": params["metric"],
            "break_ratio": round(float(rev_bi.power) / entry_power, 4),
        },
        "change_ref": {
            "entry": round(float(entry.change), 4),
            "exit": round(float(rev_bi.change), 4),
        },
        "new_extreme": False,
        "gate": "reverse_break",
        "prev_center": trend["centers"][-2],
        "prev_%s" % prev_word: round(prev_extreme, 2),
        "break_margin": round(float(break_margin), 4),
        "post_exit_bi": _bi_record(exit_),
        "reason": "%d 个同向不重叠%s中枢 + 末中枢末笔反向突破前一中枢 %s(%.2f→%.2f)" % (
            len(trend["centers"]), "下跌" if down else "上涨", prev_word, prev_extreme,
            round(price, 2)),
        "_idx": rev_idx,
    }


def _marked_point(
    trend: Dict[str, Any],
    zs_by_index: Dict[int, Any],
    bi_list: Sequence[Any],
    params: Dict[str, Any],
    center_count_after,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """对一条趋势链的最后一个中枢判背驰：成立返回 (point, None)，否则 (None, skipped)。"""
    center_last = trend["centers"][-1]
    last = zs_by_index[center_last]
    skipped_base = {"trend_id": trend["id"], "center_last": center_last}

    entry = next((b for b in bi_list if _d(b.edt) == _d(last.sdt)), None)
    exit_ = next((b for b in bi_list if _d(b.sdt) == _d(last.edt)), None)
    if entry is None or exit_ is None:
        return None, dict(skipped_base, why="缺进入段/离开段")

    entry_power = float(entry.power)
    exit_power = float(exit_.power)
    if entry_power == 0:
        return None, dict(skipped_base, why="进入段 power=0，ratio 不可计算")

    ratio = exit_power / entry_power
    down = trend["direction"] == "down"
    new_extreme = (float(exit_.low) < float(last.zd)) if down else (float(exit_.high) > float(last.zg))
    limit = float(params["divergence_ratio"])

    # REQ-007：末中枢末笔反向突破前一中枢 gg/dd（默认关闭；仅在未创新极值时计算）
    rev_hit, rev_bi, rev_margin, prev_zs = False, None, None, None
    if params["require_reverse_break"] and not new_extreme:
        prev_zs = zs_by_index[trend["centers"][-2]]
        rev_hit, rev_bi, rev_margin = _reverse_break(
            last, prev_zs, down, float(params["reverse_break_min_margin"]))

    if ratio > limit:
        return None, dict(skipped_base, why="ratio %.3f > %.2f" % (ratio, limit))
    if params["require_new_extreme"] and not new_extreme and not rev_hit:
        return None, dict(skipped_base, why="ratio %.3f ≤ %.2f 但未创新极值" % (ratio, limit))
    if rev_hit:
        return _reverse_break_point(trend, center_last, last, prev_zs, entry, entry_power, exit_,
                                    rev_bi, rev_margin, down, ratio, params, bi_list,
                                    center_count_after), None

    exit_idx = bi_list.index(exit_)
    confirmed = _is_confirmed(exit_, bi_list, center_count_after, center_last, exit_idx)

    point_direction = "down" if down else "up"
    price = float(exit_.low) if down else float(exit_.high)
    extreme_word = ("且创新低" if new_extreme else "") if down else ("且创新高" if new_extreme else "")
    reason = "%d 个同向不重叠%s中枢 + 离开段背驰(power %.3f≤%.2f)%s" % (
        len(trend["centers"]), "下跌" if down else "上涨", ratio, limit, extreme_word,
    )

    point = {
        "id": None,  # 去重排序后统一编号
        "kind": "趋势终结",
        "direction": point_direction,
        "d": _d(exit_.edt),
        "price": round(price, 2),
        "confirmed": confirmed,
        "trend_id": trend["id"],
        "center_last": center_last,
        "centers": list(trend["centers"]),
        "entry_bi": _bi_record(entry),
        "exit_bi": _bi_record(exit_),
        "power": {
            "entry": round(entry_power, 2),
            "exit": round(exit_power, 2),
            "ratio": round(ratio, 4),
            "metric": params["metric"],
        },
        "change_ref": {
            "entry": round(float(entry.change), 4),
            "exit": round(float(exit_.change), 4),
        },
        "new_extreme": new_extreme,
        "reason": reason,
        "_idx": exit_idx,  # 内部去重键，输出前剔除
    }
    return point, None


def _panzheng_point(center_rec: Dict[str, Any], zs: Any, bi_list: Sequence[Any],
                    params: Dict[str, Any], center_count_after
                    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """单中枢盘整背驰（S1 2026-12-12）：≥1 中枢 + 离开段 ratio ≤ divergence_ratio + 创新极值。

    与趋势分支（_marked_point）同口径：进入段 = 终到中枢起点的笔、离开段 = 从中枢起点
    出发的笔，力度比 exit/entry；无需 ≥2 同向中枢，只要求创新极值。
    首版仅供父级装配层（structure_parent）使用，不改趋势分支行为。
    """
    center_i = center_rec["i"]
    skipped_base = {"center": center_i, "kind": "盘整终结"}
    entry = next((b for b in bi_list if _d(b.edt) == center_rec["sdt"]), None)
    exit_ = next((b for b in bi_list if _d(b.sdt) == center_rec["edt"]), None)
    if entry is None or exit_ is None:
        return None, dict(skipped_base, why="缺进入段/离开段")

    entry_power = float(entry.power)
    if entry_power == 0:
        return None, dict(skipped_base, why="进入段 power=0，ratio 不可计算")
    exit_power = float(exit_.power)
    ratio = exit_power / entry_power
    down = not _is_up(_dir_text(exit_.direction))
    new_extreme = (float(exit_.low) < float(zs.zd)) if down else (float(exit_.high) > float(zs.zg))
    limit = float(params["divergence_ratio"])

    if ratio > limit:
        return None, dict(skipped_base, why="ratio %.3f > %.2f" % (ratio, limit))
    if params["require_new_extreme"] and not new_extreme:
        return None, dict(skipped_base, why="ratio %.3f ≤ %.2f 但未创新极值" % (ratio, limit))

    exit_idx = bi_list.index(exit_)
    confirmed = _is_confirmed(exit_, bi_list, center_count_after, center_i, exit_idx)
    price = float(exit_.low) if down else float(exit_.high)
    extreme_word = ("且创新低" if new_extreme else "") if down else ("且创新高" if new_extreme else "")
    point = {
        "id": None,
        "kind": "盘整终结",
        "direction": "down" if down else "up",
        "d": _d(exit_.edt),
        "price": round(price, 2),
        "confirmed": confirmed,
        "center_last": center_i,
        "centers": [center_i],
        "entry_bi": _bi_record(entry),
        "exit_bi": _bi_record(exit_),
        "power": {
            "entry": round(entry_power, 2),
            "exit": round(exit_power, 2),
            "ratio": round(ratio, 4),
            "metric": params["metric"],
        },
        "change_ref": {
            "entry": round(float(entry.change), 4),
            "exit": round(float(exit_.change), 4),
        },
        "new_extreme": new_extreme,
        "reason": "1 个中枢 + 离开段盘整背驰(power %.3f≤%.2f)%s" % (ratio, limit, extreme_word),
        "_idx": exit_idx,
    }
    return point, None


def _dedupe(points: List[Dict[str, Any]], dedupe_bars: int) -> List[Dict[str, Any]]:
    """同向且 idx 差 ≤ dedupe_bars 的点合并，取更极端者（下跌取低、上涨取高）。"""
    kept: List[Dict[str, Any]] = []
    for point in sorted(points, key=lambda p: p["_idx"]):
        if kept:
            prev = kept[-1]
            if prev["direction"] == point["direction"] and point["_idx"] - prev["_idx"] <= dedupe_bars:
                more_extreme = (
                    point["price"] < prev["price"] if point["direction"] == "down"
                    else point["price"] > prev["price"]
                )
                if more_extreme:
                    kept[-1] = point
                continue
        kept.append(point)
    return kept


def _validate_params(overrides: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    params = dict(DEFAULT_PARAMS)
    if overrides:
        unknown = sorted(set(overrides) - set(DEFAULT_PARAMS))
        if unknown:
            raise ValueError("未知参数: %s（允许: %s）" % (
                ", ".join(unknown), ", ".join(DEFAULT_PARAMS)))
        params.update(overrides)
    if params["metric"] not in _SUPPORTED_METRIC:
        raise ValueError("不支持的 metric=%r（当前仅 %s）" % (
            params["metric"], ", ".join(_SUPPORTED_METRIC)))
    if not isinstance(params["divergence_ratio"], (int, float)) or float(params["divergence_ratio"]) <= 0:
        raise ValueError("divergence_ratio 必须为正数: %r" % (params["divergence_ratio"],))
    if (not isinstance(params["reverse_break_min_margin"], (int, float))
            or isinstance(params["reverse_break_min_margin"], bool)
            or float(params["reverse_break_min_margin"]) < 0):
        raise ValueError("reverse_break_min_margin 必须为 ≥0 的数值: %r" % (
            params["reverse_break_min_margin"],))
    if not isinstance(params["min_centers"], int) or params["min_centers"] < 2:
        raise ValueError("min_centers 必须为 ≥2 的整数: %r" % (params["min_centers"],))
    if not isinstance(params["dedupe_bars"], int) or params["dedupe_bars"] < 0:
        raise ValueError("dedupe_bars 必须为 ≥0 的整数: %r" % (params["dedupe_bars"],))
    for key in ("require_new_extreme", "require_reverse_break", "filter_invalid_zs"):
        if not isinstance(params[key], bool):
            raise ValueError("%s 必须为布尔值: %r" % (key, params[key]))
    params["divergence_ratio"] = float(params["divergence_ratio"])
    params["reverse_break_min_margin"] = float(params["reverse_break_min_margin"])
    return params


def find_structural_points(
    rows: List[Dict[str, Any]],
    code: str = "",
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """rows（fetch 缓存格式）→ 结构点 JSON（施工单 §2 schema）。

    只做趋势终结（D3）：未形成 ≥2 同向不重叠中枢 → points 为空数组，不报错。
    取数/校验失败原样抛（InsufficientBars / RuntimeError），不静默兜底。
    """
    resolved = _validate_params(params)
    czsc_obj, df, bars = build_czsc(rows, code)
    centers = _center_records(czsc_obj.zs_list, resolved["filter_invalid_zs"])
    trends = _trends(centers, resolved["min_centers"])

    zs_by_index = {i: z for i, z in enumerate(czsc_obj.zs_list)}
    kept_center_index = {rec["i"] for rec in centers}

    def center_after(center_i: int) -> bool:
        return any(i > center_i for i in kept_center_index)

    raw_points: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for trend in trends:
        point, skip = _marked_point(trend, zs_by_index, czsc_obj.bi_list, resolved, center_after)
        if point is not None:
            raw_points.append(point)
        if skip is not None:
            skipped.append(skip)

    points = _dedupe(raw_points, resolved["dedupe_bars"])
    for idx, point in enumerate(points):
        point["id"] = idx
        point.pop("_idx", None)

    return {
        "code": code,
        "status": "ok",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": {
            "data": "baostock daily, adjustflag=3(不复权)",
            "czsc": str(getattr(czsc, "__version__", "unknown")),
            "max_bi_num": CZSC_MAX_BI,
        },
        "params": resolved,
        "bars": {
            "valid": bars["valid"],
            "excluded_suspended": bars["excluded_suspended"],
            "first_d": bars["first_d"],
            "last_d": bars["last_d"],
        },
        "centers": centers,
        "trends": trends,
        "points": points,
        "skipped": skipped,
    }


def find_structural_points_ext(
    rows: List[Dict[str, Any]],
    code: str = "",
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """结构点扩展版：趋势终结（≥2 中枢）+ 单中枢盘整终结，共用一次 build_czsc。

    `find_structural_points` 的输出与行为逐字节不变（本函数独立入口）；
    `points` 字段与 `find_structural_points` 完全同口径（同一 _trends / _marked_point），
    `panzheng` 是 S1 新增的单中枢盘整背驰点：逐中枢判「离开段 ratio ≤ 阈值 + 创新极值」，
    只要求 ≥1 中枢（趋势分支要求 ≥2 同向中枢），与趋势链是否占用该中枢无关。
    """
    resolved = _validate_params(params)
    czsc_obj, df, bars = build_czsc(rows, code)
    centers = _center_records(czsc_obj.zs_list, resolved["filter_invalid_zs"])
    trends = _trends(centers, resolved["min_centers"])

    zs_by_index = {i: z for i, z in enumerate(czsc_obj.zs_list)}
    kept_center_index = {rec["i"] for rec in centers}

    def center_after(center_i: int) -> bool:
        return any(i > center_i for i in kept_center_index)

    raw_points: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for trend in trends:
        point, skip = _marked_point(trend, zs_by_index, czsc_obj.bi_list, resolved, center_after)
        if point is not None:
            raw_points.append(point)
        if skip is not None:
            skipped.append(skip)

    points = _dedupe(raw_points, resolved["dedupe_bars"])
    for idx, point in enumerate(points):
        point["id"] = idx
        point.pop("_idx", None)

    # 单中枢盘整背驰：逐中枢判（趋势分支要求 ≥2 同向中枢，这里只要求 ≥1 中枢）
    raw_pz: List[Dict[str, Any]] = []
    pz_skipped: List[Dict[str, Any]] = []
    for rec in centers:
        point, skip = _panzheng_point(rec, zs_by_index[rec["i"]], czsc_obj.bi_list,
                                      resolved, center_after)
        if point is not None:
            raw_pz.append(point)
        if skip is not None:
            pz_skipped.append(skip)

    panzheng = _dedupe(raw_pz, resolved["dedupe_bars"])
    for idx, point in enumerate(panzheng):
        point["id"] = idx
        point.pop("_idx", None)

    return {
        "code": code,
        "status": "ok",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": {
            "data": "baostock daily, adjustflag=3(不复权)",
            "czsc": str(getattr(czsc, "__version__", "unknown")),
            "max_bi_num": CZSC_MAX_BI,
        },
        "params": resolved,
        "bars": {
            "valid": bars["valid"],
            "excluded_suspended": bars["excluded_suspended"],
            "first_d": bars["first_d"],
            "last_d": bars["last_d"],
        },
        "centers": centers,
        "trends": trends,
        "points": points,
        "panzheng": panzheng,
        "skipped": skipped,
        "panzheng_skipped": pz_skipped,
    }
