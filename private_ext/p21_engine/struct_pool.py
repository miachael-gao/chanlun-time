# -*- coding: utf-8 -*-
r"""P2.1 结构点池（S3）：给顶点位、级别、结构角色、起点资格与复制认亲。

== 口径（2026-11-02 用户裁定，写死，不得漂移） ==
1. **结构点一律以日线为基准**。日线交易日根数恒定（每天 4 根 60 分），不受节假日影响；
   周线因节假日/交易日折算差别大，**不适用**。本模块所有结构角色（笔/线段/中枢）都在日线上计算。
2. **60 分钟只作日线的补充**。只在「同一交易日 60 分钟也出现同向笔端点」时写 `s60` 证据列；
   `s60.*` **永不参与 `qualified` 计算**，资格仍由日线结构点决定。
3. **级别认亲 = 结构上的复制认亲，不是价格容差配对**。
   禁止 `abs(p1-p2)/p1 <= 0.4%` 之类的机械匹配；认亲 = 同一物理拐点承担多层结构角色
   （笔端点 → 线段端点 → 中枢核心/离开段 → 大结构末段起点），身份由 **idx** 判定，
   输出 `role_seq` + `copy_links`（均按 idx 引用父结构）。

== 理论依据（引用项目内材料；类比，不是拟合） ==
- `chanlun-ref/wiki/wiki/concepts/倍周期分岔.md`
  §四 Feigenbaum δ=4.66928609…、α=2.5029078…（只依赖极大值阶数，二次即 z=2）；
  §八 重整化算子 R[f](x)=−α·f(f(−x/α))，二阶 R(c)=4c²−6c+2（不动点≈1.390388、R'≈5.123106）；
  §九 区间套 I_k=[c_k,c∞] 严格嵌套，Δ_{n+1}≈|R'(c∞)|·Δ_n，δ 即相邻区间宽度的收缩倍率；
  §十 精确 δ 窗口（4.669~4.73）区分度 −0.1，**无判别力**；宽倍数 T2/T1∈5~10 才显著（χ²=19.11）；
  §十二 可借用只有三样（稳定性判据、周期窗口存在性、普适常数作参照），
        不能把 a 当价格、a∞ 当必然拐点、δ 当涨跌比例。
- `chanlun-ref/wiki/wiki/sources/费根鲍姆倍周期重整化完整推导.md`
  pq=1−c、A=4(1−c)、c'=−A(2−A)/4=4c²−6c+2；二阶 5.1231 **不得当真 δ**；§7 序列表不可引用。
- `chanlun-ref/wiki/wiki/comparisons/倍周期区间套-vs-选股区间套.md`
  **同名不同物**：倍周期区间套是参数轴 I_k 的严格包含；B 链区间套是同一终2的两条时间边。
  可借三条（自相似直觉 / δ·α 无量纲尺度 / T2/T1∈5~10 旁证）；
  不能借四条（δ 作阈值 / α 作 amp_ratio 门槛 / 二阶 5.12 当真值 / 定理当必然反转）。
- 原始文档（内部资料）：`费根鲍姆倍周期重整化完整推导.md`

== 与 v7.92 的边界（本模块不接消费端） ==
v7.92 是「基于规则的选点 + 相对标准比照」，靠数字链闭合提供可比性；它在日线上看着
不规则的 d3 起点，是标尺取点方式决定的，不构成「结构真相」。本模块只产出池，
不改 v7.92 选股引擎、其任务编排层与可视化层（见施工单 §七.2 清单），不产生 hits 语义。

对外接口：
    build_struct_pool(rows, code=None, tol=2, rows60=None) -> dict
    qualify_start(pool, idx, tol=None) -> dict
    select_start(pool, window=None, direction="H", primary_idx=None, min_gap=30, tol=None) -> dict
"""
from __future__ import annotations

import bisect
import importlib.util
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCHEMA = "struct_pool.v1"
BASE_LEVEL = "daily"          # 口径 1：结构点基准 = 日线
POOL_TOL = 2                  # 起点容差（用户建议值 T1，与 v7.92 的 SEG_TOL 同口径，待确认）
MIN_GAP = 30                  # 回退候选位置间距，与 v7.92 的 GAP_MIN 同口径
MIN_POOL_BARS = 60            # 少于该根数不做池（结构层无法形成笔/线段）

_HERE = Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def _cs() -> Any:
    """按文件路径只读加载同目录 `chan_struct.py`，避免与 `chan_struct/` 包名冲突。

    不改该文件、不复写其全局；只借用 pens / seg_strict 体系（classify_segment / cen_core）。
    """
    path = _HERE / "chan_struct.py"
    if not path.exists():
        raise RuntimeError(f"结构层依赖缺失: {path}")
    spec = importlib.util.spec_from_file_location("_sp_p21_chan_struct", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"结构层依赖无法加载: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _valid_rows(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """剔除停牌根（`t == "0"`），与结构层 S0/S2 同口径。"""
    return [r for r in rows if str(r.get("t")) != "0"]


def _replication(roles: Iterable[str], links: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """结构复制认亲（口径 3）：只按角色堆叠与 idx 引用判定，绝不比较价格。

    `roles`   同一 idx 上承担的结构角色（按结构层级排序）；
    `links`   指向父结构的 idx 引用（kind 描述复制关系）。
    """
    role_list = list(dict.fromkeys(roles))
    link_list = list(links or [])
    return {
        "recognized": len(role_list) >= 2 or len(link_list) >= 1,
        "depth": len(role_list),
        "links": link_list,
        "price_tolerance_used": False,   # 硬红线：认亲不使用价格容差
    }


def _struct_types(roles: Sequence[str]) -> List[str]:
    """角色 → 结构类型（笔端点 / 线段端点 / 中枢核心 / 中枢离开段 / 末段起点）。"""
    out: List[str] = []
    for r in roles:
        if r.startswith("pen_"):
            k = "pen_endpoint"
        elif r.startswith("seg_end_"):
            k = "segment_endpoint"
        elif r.startswith("seg_last_leg_start_"):
            k = "segment_last_leg_start"
        elif r.startswith("zs") and r.endswith(".exit"):
            k = "center_exit"
        elif r.startswith("zs"):
            k = "center_core"
        else:
            k = r
        if k not in out:
            out.append(k)
    return out


def _nearest_pen(idx: int, pen_idx: Sequence[int]) -> Tuple[int, int]:
    """返回 (距离, 最近笔端点 idx)；pen_idx 必须已升序。"""
    if not pen_idx:
        return 10 ** 9, -1
    k = bisect.bisect_left(pen_idx, idx)
    cands = []
    if k < len(pen_idx):
        cands.append(pen_idx[k])
    if k > 0:
        cands.append(pen_idx[k - 1])
    best = min(cands, key=lambda p: (abs(p - idx), p))
    return abs(best - idx), best


def _center_labels(pts: Sequence[Tuple[int, str, float]]) -> List[Tuple[int, str, float, str]]:
    """`cen_core` 返回的点已按 idx 升序且不带标签；按同型出现顺序重建：
    H 第 1 个 = gg1、第 2 个 = gg2；L 第 1 个 = dd1、第 2 个 = dd2。
    """
    hs = [(i, t, p) for i, t, p in pts if t == "H"]
    ls = [(i, t, p) for i, t, p in pts if t == "L"]
    out: List[Tuple[int, str, float, str]] = []
    names_h = ["gg1", "gg2"]
    names_l = ["dd1", "dd2"]
    for j, x in enumerate(hs):
        out.append((x[0], x[1], x[2], names_h[j] if j < len(names_h) else f"gg{j + 1}"))
    for j, x in enumerate(ls):
        out.append((x[0], x[1], x[2], names_l[j] if j < len(names_l) else f"dd{j + 1}"))
    return out


def _s60_index(rows60: Optional[Sequence[Dict[str, Any]]]) -> Dict[str, set]:
    """60 分钟笔端点按交易日索引：{date: {"H","L"}}。

    只作补充证据（口径 2）；无数据时返回空 dict，调用方写 null。
    """
    if not rows60:
        return {}
    bio60 = _cs().pens(list(rows60))
    by: Dict[str, set] = {}
    for i, t, _p in bio60:
        d = str(rows60[i].get("d") or "")[:10]
        if d:
            by.setdefault(d, set()).add(t)
    return by


def build_struct_pool(
    rows: Sequence[Dict[str, Any]],
    code: str | None = None,
    tol: int = POOL_TOL,
    rows60: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """产出一只票的日线结构点池。

    参数：
        rows   日线 `[{d,h,l,t}]`（不复权；`t=="0"` 剔除）
        tol    起点容差（默认 ±2，与 `seg_ok` 同口径；待用户确认 T1）
        rows60 可选的 60 分钟 `[{d,h,l}]`，仅用于生成补充证据列
    """
    valid = _valid_rows(rows)
    if len(valid) < MIN_POOL_BARS:
        return {
            "schema": SCHEMA, "code": code, "status": "insufficient_bars",
            "error": f"valid bars {len(valid)} < {MIN_POOL_BARS}",
            "base_level": BASE_LEVEL, "params": {"tol": tol, "base_level": BASE_LEVEL,
                                                 "s60_source": "supplement_only"},
            "counts": {}, "points": [], "meta": {"pen_idx": [], "n": len(valid)},
        }

    cs = _cs()
    n = len(valid)
    bio = list(cs.pens(valid))                       # [(idx,'H'|'L',price)]
    info = cs.classify_segment(valid, 0, n - 1, bio)
    segs = list(info["节点"])                        # [(idx,'H'|'L',price)]
    cores = cs.cen_core(valid, info, bio)            # [(s0,s_inner,[(idx,t,p)])]

    pen_idx = sorted(i for i, _t, _p in bio)
    pen_map = {i: (t, p) for i, t, p in bio}
    dates = [str(r.get("d") or "") for r in valid]

    roles: Dict[int, List[str]] = {}
    price: Dict[int, float] = {}
    pdir: Dict[int, str] = {}
    links: Dict[int, List[Dict[str, Any]]] = {}

    def _touch(idx: int, typ: str, px: float, role: str) -> None:
        roles.setdefault(idx, []).append(role)
        price.setdefault(idx, float(px))
        pdir.setdefault(idx, typ)

    # 笔端点（唯一资格来源）
    for i, t, p in bio:
        _touch(i, t, p, f"pen_{t}")

    # 线段端点（含 seg_of 强制的 lo/hi，可能不是笔端点）
    for i, t, p in segs:
        _touch(i, t, p, f"seg_end_{t}")

    # 中枢核心点 gg1/gg2/dd1/dd2 + 离开段端点；同时登记复制认亲
    for ci, (_s0, _s_inner, pts) in enumerate(cores):
        for i, t, p, name in _center_labels(pts):
            _touch(i, t, p, f"zs{ci + 1}.{name}")

    # 中枢离开段端点（与券商口径的「离开段」同义；idx 取自 segments 序列）
    for ci, c in enumerate(info["中枢"]):
        nxt = c["last"] + 1
        if nxt < len(segs):
            i, t, p = segs[nxt]
            _touch(i, t, p, f"zs{ci + 1}.exit")

    # 大结构末段起点（B 链区间套的结构定义；与级别认亲同源）
    for k in range(len(segs) - 1):
        a_idx = segs[k][0]
        b_idx = segs[k + 1][0]
        if b_idx <= a_idx:
            continue
        j = bisect.bisect_left(pen_idx, b_idx) - 1
        if j < 0:
            continue
        start_idx = pen_idx[j]
        if start_idx < a_idx:
            continue
        t, p = pen_map[start_idx]
        _touch(start_idx, t, p, f"seg_last_leg_start_{t}")
        links.setdefault(start_idx, []).append(
            {"kind": "segment_last_leg", "parent_idx": b_idx, "parent_role": f"seg_end_{segs[k + 1][1]}"}
        )

    # 中枢核心点 → 复制认亲链接
    for ci, (_s0, _s_inner, pts) in enumerate(cores):
        for i, t, p, name in _center_labels(pts):
            links.setdefault(i, []).append({"kind": "center_core", "center": ci + 1, "role": name})

    s60_by_date = _s60_index(rows60)

    points: List[Dict[str, Any]] = []
    n_qualified = 0
    n_replicated = 0
    n_s60_present = 0
    n_s60_homogeneous = 0
    for i in sorted(roles):
        role_list = list(dict.fromkeys(roles[i]))
        dist, nearest = _nearest_pen(i, pen_idx)
        qualified = dist <= int(tol)
        if qualified:
            n_qualified += 1
        rep = _replication(role_list, links.get(i))
        if rep["recognized"]:
            n_replicated += 1
        d = dates[i] if 0 <= i < n else ""
        if s60_by_date:
            s60_types = s60_by_date.get(d[:10], set())
            present = bool(s60_types)
            homo = pdir[i] in s60_types
            n_s60_present += 1 if present else 0
            n_s60_homogeneous += 1 if homo else 0
            s60 = {
                "present": present,
                "homogeneous": homo,
                "evidence": (f"same_trade_date_pen_{pdir[i]}" if homo else
                             ("same_trade_date_other_direction" if present else None)),
                "used_for_qualification": False,
            }
        else:
            s60 = {"present": None, "homogeneous": None, "evidence": None,
                   "used_for_qualification": False}
        reason = ("daily_pen_endpoint" if dist == 0 else
                  ("within_tol" if qualified else "not_pen_endpoint"))
        points.append({
            "idx": i,
            "d": d,
            "price": round(float(price[i]), 4),
            "dir": pdir[i],
            "level": BASE_LEVEL,
            "types": _struct_types(role_list),
            "roles": role_list,
            "role_seq": "|".join(role_list),
            "qualified": qualified,
            "qualify": {"reason": reason, "dist": dist, "nearest_pen_idx": nearest,
                        "tol": int(tol)},
            "replication": rep,
            "s60": s60,
        })

    return {
        "schema": SCHEMA,
        "code": code,
        "status": "ok",
        "base_level": BASE_LEVEL,
        "asof": dates[-1] if dates else "",
        "bars": {
            "valid": n,
            "excluded_suspended": len(rows) - n,
            "first_d": dates[0] if dates else "",
            "last_d": dates[-1] if dates else "",
        },
        "params": {"tol": int(tol), "base_level": BASE_LEVEL,
                   "s60_source": "supplement_only" if s60_by_date else "absent"},
        "counts": {
            "pen_endpoints": len(bio),
            "seg_endpoints": len(segs),
            "center_core": sum(len(x[2]) for x in cores),
            "pool": len(points),
            "qualified": n_qualified,
            "replicated": n_replicated,
            "s60_present": n_s60_present,
            "s60_homogeneous": n_s60_homogeneous,
        },
        "points": points,
        "meta": {"pen_idx": pen_idx, "n": n, "last_idx": n - 1},
    }


def qualify_start(pool: Dict[str, Any], idx: int, tol: Optional[int] = None) -> Dict[str, Any]:
    """判定某个 idx 是否具备起点资格（唯一依据 = 日线笔端点 ±tol）。"""
    meta = pool.get("meta") or {}
    pen_idx: List[int] = meta.get("pen_idx") or []
    use_tol = int(pool.get("params", {}).get("tol", POOL_TOL) if tol is None else tol)
    dist, nearest = _nearest_pen(int(idx), pen_idx)
    in_pool = any(p["idx"] == int(idx) for p in pool.get("points") or [])
    qualified = dist <= use_tol
    reason = ("daily_pen_endpoint" if dist == 0 else
              ("within_tol" if qualified else "not_pen_endpoint"))
    return {"idx": int(idx), "qualified": qualified, "dist": dist,
            "nearest_pen_idx": nearest, "tol": use_tol, "reason": reason,
            "in_pool": in_pool}


def select_start(
    pool: Dict[str, Any],
    window: Optional[Tuple[int, int]] = None,
    direction: str = "H",
    primary_idx: Optional[int] = None,
    min_gap: int = MIN_GAP,
    tol: Optional[int] = None,
) -> Dict[str, Any]:
    """起点选择（T2 建议实现）：主点合格则原样采用（不参与强弱排序）；不合格则回退
    窗口内同向最强合格点，并输出 `start_fallback=true`；窗口内无合格点 -> `ok=false`。

    `direction="H"` 用于跌链（找高点），`"L"` 用于涨链（找低点）。
    返回的 `idx` 是「实际采用的结构点 idx」（= 笔端点），`primary_idx` 是 v7.92 报的原点。
    """
    meta = pool.get("meta") or {}
    n = int(meta.get("n") or 0)
    lo, hi = (0, n - 1) if window is None else (int(window[0]), int(window[1]))
    use_tol = int(pool.get("params", {}).get("tol", POOL_TOL) if tol is None else tol)
    want = str(direction).upper()
    by_idx = {p["idx"]: p for p in (pool.get("points") or [])}

    primary_qual: Optional[bool] = None
    if primary_idx is not None:
        pq = qualify_start(pool, int(primary_idx), use_tol)
        primary_qual = bool(pq["qualified"])
        if primary_qual:
            # 主点合格：原样采用。主点未必恰在池内（±tol 内），故锚定最近的日线笔端点。
            anchor = by_idx.get(int(primary_idx)) or by_idx.get(pq["nearest_pen_idx"])
            if anchor is not None:
                return {
                    "ok": True,
                    "idx": anchor["idx"],
                    "d": anchor["d"],
                    "price": anchor["price"],
                    "dir": anchor["dir"],
                    "start_fallback": False,
                    "primary_idx": int(primary_idx),
                    "primary_qualified": True,
                    "primary_dist": pq["dist"],
                    "reason": pq["reason"],
                    "direction": want,
                    "window": [lo, hi],
                    "candidates_n": 1,
                }

    cands = [p for p in (pool.get("points") or [])
             if p["qualified"] and p["dir"] == want and lo <= p["idx"] <= hi]
    cands.sort(key=lambda p: p["price"], reverse=(want == "H"))
    picked: List[Dict[str, Any]] = []
    for p in cands:
        if all(abs(p["idx"] - q["idx"]) >= int(min_gap) for q in picked):
            picked.append(p)
        if len(picked) >= 5:
            break

    if not picked:
        return {"ok": False, "reason": "no_qualified_point", "start_fallback": False,
                "primary_idx": primary_idx, "primary_qualified": primary_qual,
                "direction": want, "window": [lo, hi], "candidates_n": 0}

    chosen = picked[0]
    fallback = bool(primary_idx is not None and not primary_qual)
    return {
        "ok": True,
        "idx": chosen["idx"],
        "d": chosen["d"],
        "price": chosen["price"],
        "dir": chosen["dir"],
        "start_fallback": fallback,
        "primary_idx": primary_idx,
        "primary_qualified": primary_qual,
        "primary_dist": None if primary_idx is None else
                        qualify_start(pool, int(primary_idx), use_tol)["dist"],
        "reason": chosen["qualify"]["reason"],
        "direction": want,
        "window": [lo, hi],
        "candidates_n": len(picked),
    }
