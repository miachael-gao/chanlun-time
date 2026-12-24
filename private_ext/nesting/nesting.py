"""两层形态区间套（L → L1）。

方法论（下跌为例）：
    S -a-> dd1 -> gg1 -> dd2 -> gg2 -c-> E
    其中 B = dd1→gg1→dd2→gg2 三个单元；c 的起点是 gg2。
    c 在 L1 上重演 a1+B1+c1，起点仍是 gg2。

本模块只做：
    1. 在 L 段序列上识别 a+B+c（严格三单元中枢 + 离开段）
    2. 把 c 的窗口交给 L1，用笔序列识别 a1+B1+c1
    3. 两级各自复用 P2.1 的 dev<=5 口径
    4. 两层封顶，不展开 L2

不修改 P2.1 核心；数据默认走公开行情源（Baostock → 腾讯）。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
_P21 = _HERE.parent / "p21_engine"
_REPO = _HERE.parent.parent
for _p in (str(_P21), str(_REPO / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from chan_struct import classify_segment, pens  # noqa: E402
from lf6_core import dev_strict, th, tl, tq  # noqa: E402
from num_evid import TOL, dw1  # noqa: E402

Point = Tuple[int, str, float]


# ---------- 基础 ----------
def _pt(p: Sequence[Any]) -> Dict[str, Any]:
    return {"idx": int(p[0]), "type": p[1], "price": round(float(p[2]), 6)}


def _roles(points: Sequence[Point], direction: str) -> Dict[str, Dict[str, Any]]:
    """按时间序给六角色赋值（B 允许中枢延伸，点数可 >6）。

    down: S(H) dd1(第一个L) gg1(其后第一个H) dd2(其后第一个L) gg2(其后第一个H) E
    up  : S(L) gg1(第一个H) dd1(其后第一个L) gg2(其后第一个H) dd2(其后第一个L) E
    """
    down = direction == "down"
    first, second = ("L", "H") if down else ("H", "L")
    names = ("dd1", "gg1", "dd2", "gg2") if down else ("gg1", "dd1", "gg2", "dd2")
    wants = (first, second, first, second)
    roles = {"S": _pt(points[0]), "E": _pt(points[-1])}
    pos = 1
    for name, t in zip(names, wants):
        while pos < len(points) - 1 and points[pos][1] != t:
            pos += 1
        hit = pos < len(points) - 1
        roles[name] = _pt(points[pos] if hit else points[-1])
        pos += 1
    return roles


def _center_of(points: Sequence[Point]) -> Tuple[float, float]:
    """中枢区间：所有单元的 (低,高) 取交集（延伸不放宽）。points 为 B 的端点序列。"""
    lo = max(min(float(points[i][2]), float(points[i + 1][2])) for i in range(len(points) - 1))
    hi = min(max(float(points[i][2]), float(points[i + 1][2])) for i in range(len(points) - 1))
    return lo, hi


def _centers_pen(points: Sequence[Point]) -> List[Dict[str, Any]]:
    """笔级中枢枚举：滑动三笔窗口，区间重叠者并为同一中枢（延伸），不重叠者为独立中枢。

    独立中枢个数 ≥2 且价格同向（中枢区间逐级下移/上移）⇒ 趋势；否则盘整。
    """
    out: List[Dict[str, Any]] = []
    for b in range(1, len(points) - 3):
        zd, zg = _center_of(points[b : b + 3])
        if zd >= zg:
            continue
        if out and max(zd, out[-1]["zd"]) < min(zg, out[-1]["zg"]):
            out[-1]["zd"] = max(zd, out[-1]["zd"])
            out[-1]["zg"] = min(zg, out[-1]["zg"])
            out[-1]["last"] = b + 3
        else:
            out.append({"k": b, "last": b + 3, "zd": zd, "zg": zg})
    return out


def _morph_pen(points: Sequence[Point], direction: str) -> Tuple[str, List[Dict[str, Any]]]:
    cs = _centers_pen(points)
    if len(cs) >= 2:
        down = direction == "down"
        same_dir = all((cs[i + 1]["zg"] < cs[i]["zd"]) if down else (cs[i + 1]["zd"] > cs[i]["zg"])
                       for i in range(len(cs) - 1))
        if same_dir:
            return "趋势", cs
    return "盘整", cs


def _anchor_pool(pts: Sequence[Point], s_idx: int, e_idx: int,
                 a_type: str) -> List[Dict[str, Any]]:
    """S~E 之间全部同型形态结构点（笔端点 ∪ 线段端点）作为 B 链锚点候选。

    模板四点（dd1/dd2）只是 B 中枢内的结构点，并非锚点池的全部；
    段内更早/更晚的同型笔端点同样是合法锚点（v10: dd1=T160@2022-04-27 4★→0★）。
    """
    out: List[Dict[str, Any]] = []
    seen = set()
    for p in pts:
        i, t, pr = int(p[0]), p[1], float(p[2])
        if i <= s_idx or i >= e_idx or t != a_type or i in seen:
            continue
        seen.add(i)
        out.append({"idx": i, "type": t, "price": round(pr, 6)})
    return out


def _numeric(roles: Dict[str, Dict[str, Any]], end_idx: int,
             pts: Sequence[Point] = (), morph: str | None = None) -> Dict[str, Any]:
    """三链数字证据。

    形态门控（P2 互斥口径）：
        趋势/单段（morph 含“趋势/单段”） ⇒ 只出 A 链（周期一），tq(S价刻) ↔ 段长+1；
        盘整（morph 为 None 或“盘整”）     ⇒ 只出 B/C 链（周期二）。
    """
    s = roles["S"]
    s_idx = int(s["idx"])
    down = s["type"] == "H"
    a_type = "L" if down else "H"
    dd1_idx = int(roles["dd1"]["idx"])
    dd2_idx = int(roles["dd2"]["idx"])
    t1_dd1, t1_dd2 = dd1_idx - s_idx, dd2_idx - s_idx
    t2 = end_idx - s_idx
    if min(t1_dd1, t1_dd2, t2) <= 0:
        return {"t1": {"dd1": t1_dd1, "dd2": t1_dd2}, "t2": t2,
                "dev": {"dd1": 999, "dd2": 999}, "dev_window": {"dd1": 999, "dd2": 999},
                "c": {"scale": 0, "dev": 999}, "signs": [], "tier": "none",
                "pass": False, "hit_anchor": None, "anchors": [], "anchor_hits": [],
                "a": {"scale": 0, "t": 0, "dev": 999, "dev_window": 999}}
    d1, d2 = dev_strict(t1_dd1, t2), dev_strict(t1_dd2, t2)
    w1, w2 = dw1(t1_dd1, t2), dw1(t1_dd2, t2)   # T2±1 窗口（FML v7.92 定稿 LF6(T1,T2±1) 口径）
    # C链(价刻点=计时点): 起点自身价刻 th(H) / tl(L) ↔ 终点相对T
    scale = round(th(s["price"]) if down else tl(s["price"]))
    d_c = dev_strict(scale, t2)
    # A链(周期一/趋势): 起点自身价刻 tq ↔ 段长+1
    a_scale = round(tq(s["price"]))
    a_t = t2 + 1
    a_dev, a_win = dev_strict(a_scale, a_t), dw1(a_scale, a_t)

    # ---- 锚点池：模板四点 ∪ 段内全部同型结构点（终点须比锚点更极端）----
    e_price = float(roles["E"]["price"])
    anchors: List[Dict[str, Any]] = []
    # 分离度原则：t1 与 t2 必须足够分开，锚点不得落在终点前最后一小段里（自配对）
    # 门槛 = max(20 根, 10% × t2)，与既有 "终1-终2 ≥20 根 / T1 相对差 ≥10%" 口径一致
    sep_min = max(20, int(round(0.1 * t2)))
    for a in _anchor_pool(pts, s_idx, end_idx, a_type):
        if down and a["price"] <= e_price:
            continue
        if not down and a["price"] >= e_price:
            continue
        a_t1 = a["idx"] - s_idx
        name = "dd1" if a["idx"] == dd1_idx else ("dd2" if a["idx"] == dd2_idx else f"T{a_t1}")
        anchors.append({**a, "name": name, "t1": a_t1,
                        "dev": dev_strict(a_t1, t2), "dev_window": dw1(a_t1, t2),
                        "qualified": (t2 - a_t1) >= sep_min})
    if dd1_idx not in {a["idx"] for a in anchors}:
        anchors.append({"idx": dd1_idx, "type": a_type, "price": roles["dd1"]["price"],
                        "name": "dd1", "t1": t1_dd1, "dev": d1, "dev_window": w1,
                        "qualified": (t2 - t1_dd1) >= sep_min})
    if dd2_idx not in {a["idx"] for a in anchors}:
        anchors.append({"idx": dd2_idx, "type": a_type, "price": roles["dd2"]["price"],
                        "name": "dd2", "t1": t1_dd2, "dev": d2, "dev_window": w2,
                        "qualified": (t2 - t1_dd2) >= sep_min})
    # 排序口径：过门槛 > 中枢点(dd1/dd2) > 窗口 dev 升序。
    # 中枢点是结构锚，段内普通同型点即使 dev 更小也只作补充（300775: dd1=T63 优先于 T278）
    anchors.sort(key=lambda a: (not a["qualified"], a["name"] not in ("dd1", "dd2"),
                                a["dev_window"], a["idx"]))

    # 判定口径与 v7.92/P2.1 一致：B链用 T2±1 窗最小值；未过分离度门槛的只披露不命中
    anchor_hits = [a for a in anchors if a["qualified"] and a["dev_window"] <= TOL]
    is_trend = bool(morph) and ("趋势" in morph or "单段" in morph)
    if is_trend:
        # 形态门控：趋势只认 A 链，B/C 仅并列披露不参与签名
        signs = ["A"] if a_win <= TOL else []
        tier = "A" if signs else "none"
    else:
        signs = [f"B:{a['name']}" for a in anchor_hits] + (["C"] if d_c <= TOL else [])
        n_b = len(anchor_hits)
        if n_b >= 1 and d_c <= TOL:
            tier = "BC"
        elif n_b >= 2:
            tier = "multi_anchor"
        elif signs:
            tier = "single"
        else:
            tier = "none"
    return {
        "t1": {"dd1": t1_dd1, "dd2": t1_dd2},
        "t2": t2,
        "dev": {"dd1": d1, "dd2": d2},
        "dev_window": {"dd1": w1, "dd2": w2},
        "c": {"scale": scale, "dev": d_c},
        "a": {"scale": a_scale, "t": a_t, "dev": a_dev, "dev_window": a_win},
        "morph": morph,
        "anchors": anchors,                        # 全锚点池（qualified 优先，再按窗口 dev 升序）
        "anchor_hits": anchor_hits,                # ★ 锚点（已过分离度门槛）
        "anchor_sep_min": sep_min,                 # 锚点距终点的最小分离根数
        "signs": signs,                            # 端点上的 ★ 方程集合
        "tier": tier,                              # none/single/BC/multi_anchor/A
        "pass": bool(signs),                       # 任一锚点 <=5 即 pass
        "hit_anchor": anchor_hits[0]["name"] if anchor_hits else None,
        "hit_anchor_multi": "both" if {"dd1", "dd2"} <= {a["name"] for a in anchor_hits} else None,
    }


def _same_end(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """两级终点是否同一物理拐点（±2 根 / 0.4% 价格容差）。"""
    ea, eb = a["endpoints"]["E"], b["endpoints"]["E"]
    if abs(int(ea["idx"]) - int(eb["idx"])) > 2:
        return False
    hi = max(abs(float(ea["price"])), abs(float(eb["price"])), 1e-9)
    return abs(float(ea["price"]) - float(eb["price"])) <= 0.004 * hi


def _center_meta(center: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "k": int(center["k"]),
        "last": int(center["last"]),
        "units": int(center["last"]) - int(center["k"]),
        "zd": round(float(center["zd"]), 6),
        "zg": round(float(center["zg"]), 6),
    }


# ---------- L：根结构 ----------
def _dedup_types(segs: Sequence[Point]) -> List[Point]:
    """相邻同型端点合并（保留更极端者）。

    seg_of 会强制把末根塞进段序列，当末根不再是新极值时会产出 H,H / L,L
    这类伪端点，先归一化再做模板匹配。
    """
    out: List[Point] = []
    for p in segs:
        p = (int(p[0]), p[1], float(p[2]))
        if out and out[-1][1] == p[1]:
            if (p[1] == "H" and p[2] > out[-1][2]) or (p[1] == "L" and p[2] < out[-1][2]):
                out[-1] = p
            continue
        out.append(p)
    return out


def _find_root(segs: Sequence[Point], bio: Sequence[Point] = ()) -> Dict[str, Any]:
    """在段序列上搜 a+B+c：a、c 均可跨多段，B 固定 dd1→gg1→dd2→gg2 三单元。

    区间套的根是“大结构”，其起点/终点必须是该区间的价格极值（a 从最高点起跌、
    c 到最低点止跌），因此：
        S ∈ 段端点 且 S 价 = 窗口极值；E ∈ 段端点∪笔端点 且 E 价 = 窗口另一极值。
    E 允许取笔端点：末段尚未走出确认线段时，结构终点就是那个未确认的极值笔端点
    （300775 的 18.34@2026-10-13 就是这种情形）。
    B 四点只取段端点；同向候选按窗口跨度降序、锚点 dev 之和升序取最优。
    """
    if len(segs) < 6:
        return {"status": "no_root", "level": "L",
                "reason": "段序列不足以构成 a+B+c（需 ≥6 端点）"}

    pool = list(segs) + [tuple(p) for p in bio]   # 段端点 ∪ 笔端点 = 锚点/终点候选全集
    best_key: Tuple[int, int] | None = None
    best: Tuple[List[Point], str, float, float] | None = None

    for s_i in range(len(segs)):
        s = segs[s_i]
        direction = "down" if s[1] == "H" else "up"
        later = [p for p in pool if p[0] > s[0]]
        if not later:
            continue
        if direction == "down":
            if float(s[2]) < max(float(p[2]) for p in later):
                continue                       # a 未从区间最高点起跌
            ext = min(float(p[2]) for p in later)
            ends = [p for p in later if abs(float(p[2]) - ext) < 1e-9]
        else:
            if float(s[2]) > min(float(p[2]) for p in later):
                continue
            ext = max(float(p[2]) for p in later)
            ends = [p for p in later if abs(float(p[2]) - ext) < 1e-9]
        end = max(ends, key=lambda p: p[0])    # 取最后一个极值点
        e_idx = int(end[0])

        want = ("L", "H", "L", "H") if direction == "down" else ("H", "L", "H", "L")
        idxs = [[k for k in range(s_i + 1, len(segs))
                 if segs[k][1] == t and int(segs[k][0]) < e_idx] for t in want]
        s_idx = int(s[0])
        for a in idxs[0]:
            for b in idxs[1]:
                if b <= a:
                    continue
                for c in idxs[2]:
                    if c <= b:
                        continue
                    for d in idxs[3]:
                        if d <= c:
                            continue
                        points = [tuple(s), tuple(segs[a]), tuple(segs[b]),
                                  tuple(segs[c]), tuple(segs[d]), tuple(end)]
                        zd, zg = _center_of(points[1:5])
                        if zd >= zg:          # 退化(零宽)中枢不算中枢
                            continue
                        sp, ep = float(points[0][2]), float(points[5][2])
                        if direction == "down" and not (sp > zg and ep < zd):
                            continue
                        if direction == "up" and not (sp < zd and ep > zg):
                            continue
                        # 排序键只用 dd1/dd2 的 T2±1 窗 dev，避免对每个候选都跑全锚点池
                        t2 = e_idx - s_idx
                        t1a = int(points[1][0]) - s_idx
                        t1b = int(points[3][0]) - s_idx
                        if min(t1a, t1b, t2) <= 0:
                            continue
                        key = (-(e_idx - s_idx), dw1(t1a, t2) + dw1(t1b, t2))
                        if best_key is None or key < best_key:
                            best_key, best = key, (points, direction, zd, zg)

    if best is None:
        return {"status": "no_root", "level": "L", "reason": "段序列中没有满足 a+B+c 的模板"}

    points, direction, zd, zg = best
    roles = _roles(points, direction)
    numeric = _numeric(roles, int(points[5][0]), pool)
    c_lo, c_hi = int(points[4][0]), int(points[5][0])
    c_pens = len([p for p in bio if c_lo < p[0] < c_hi])
    return {
        "status": "ok",
        "level": "L",
        "direction": direction,
        "center": {"units": 3, "zd": round(zd, 6), "zg": round(zg, 6)},
        "window": [int(points[0][0]), int(points[5][0])],
        "a_bars": int(points[1][0]) - int(points[0][0]),
        "c_bars": int(points[5][0]) - int(points[4][0]),
        "c_pens": c_pens,
        "expandable": c_pens >= 5,
        "endpoints": roles,
        **numeric,
    }


# ---------- 同终点多套（区间套族）----------
def _merge_pool(segs: Sequence[Point], bio: Sequence[Point]) -> List[Point]:
    """段端点 ∪ 笔端点，按 idx 去重（同 idx 保留段端点）。"""
    out: Dict[int, Point] = {}
    for p in segs:
        out[int(p[0])] = (int(p[0]), p[1], float(p[2]))
    for p in bio:
        i = int(p[0])
        if i not in out:
            out[i] = (i, p[1], float(p[2]))
    return [out[k] for k in sorted(out)]


def _first_b(pool: Sequence[Point], s_idx: int, e_idx: int,
             direction: str) -> Tuple[List[Point], float, float] | None:
    """时间序上第一个有效中枢（四端点 = 三段重叠），作为该起点下的 B。

    用小尺度池（笔端点）时，得到的就是笔级中枢——51.95→18.80 的 dd2=T63 即由此而来。
    """
    want = ("L", "H", "L", "H") if direction == "down" else ("H", "L", "H", "L")
    seq = sorted([p for p in pool if s_idx < int(p[0]) < e_idx], key=lambda p: p[0])
    for b in range(len(seq) - 3):
        win = seq[b : b + 4]
        if tuple(p[1] for p in win) != want:
            continue
        zd, zg = _center_of(win)
        if zd < zg:
            return win, zd, zg
    return None


def _nests_for_end(segs: Sequence[Point], bio: Sequence[Point],
                   rows: Sequence[Dict[str, Any]],
                   e_idx: int, e_type: str, e_price: float) -> List[Dict[str, Any]]:
    """枚举单个终点 E 下的全部 a+B+c 套。

    S 取段端点 ∪ 笔端点（51.95 只是笔端点），且必须是 [S,E] 的价格极值；
    同一 (S,E) 下 B 取段池/笔池中 min(dd1,dd2) 的 T2±1 窗 dev 更优者。
    """
    all_pool = _merge_pool(segs, bio)
    pen_pool = [(int(p[0]), p[1], float(p[2])) for p in bio]
    seg_pool = [(int(p[0]), p[1], float(p[2])) for p in segs]
    down = e_type == "L"
    s_type = "H" if down else "L"
    members: List[Dict[str, Any]] = []
    # 从 E 往前扫，维护 (S,E) 区间内的极值；满足 S 为区间极值才算 a 的起点
    ext = None
    for p in sorted([q for q in all_pool if int(q[0]) < e_idx],
                    key=lambda q: -int(q[0])):
        si, st, sp = int(p[0]), p[1], float(p[2])
        if st == s_type:
            legal = (ext is None) or (sp > ext if down else sp < ext)
            if legal:
                t2 = e_idx - si
                cands = []
                for src in (seg_pool, pen_pool):
                    hit = _first_b(src, si, e_idx, down)
                    if hit is None:
                        continue
                    win, zd, zg = hit
                    if down and not (sp > zg and e_price < zd):
                        continue
                    if not down and not (sp < zd and e_price > zg):
                        continue
                    pts = [p] + list(win) + [(e_idx, e_type, e_price)]
                    roles = _roles(pts, "down" if down else "up")
                    t1a = int(roles["dd1"]["idx"]) - si
                    t1b = int(roles["dd2"]["idx"]) - si
                    if min(t1a, t1b, t2) <= 0:
                        continue
                    cands.append((min(dw1(t1a, t2), dw1(t1b, t2)), t1a,
                                  roles, zd, zg, t1a, t1b))
                if not cands:
                    continue
                cands.sort(key=lambda x: (x[0], x[1]))
                _, _, roles, zd, zg, t1a, t1b = cands[0]
                num = _numeric(roles, e_idx, all_pool)
                members.append({
                    "s": si, "s_type": st, "s_date": rows[si]["d"],
                    "s_price": round(sp, 6),
                    "span": t2, "center": {"zd": round(zd, 6), "zg": round(zg, 6)},
                    "t1": num["t1"], "t2": num["t2"], "dev": num["dev"],
                    "dev_window": num["dev_window"], "hit": num["hit_anchor"],
                    "signs": num["signs"], "tier": num["tier"],
                    "pass": num["pass"],
                })
            ext = sp if ext is None else (max(ext, sp) if down else min(ext, sp))
        elif ext is not None:
            ext = max(ext, sp) if down else min(ext, sp)

    members.sort(key=lambda m: -m["span"])
    return members


def _nests_all(segs: Sequence[Point], bio: Sequence[Point],
               rows: Sequence[Dict[str, Any]],
               extra_ends: Sequence[Point] = ()) -> List[Dict[str, Any]]:
    """枚举全部 (S,E) 套并按终点分组：同一终点、不同起点 = 区间套族。

    E 取段端点，并补充主根终点（末段未确认时它可能只是笔端点）。
    组内成员 ≥2 才成组（单成员不是一个"族"）。
    """
    groups: Dict[int, Dict[str, Any]] = {}
    e_list = list(segs)
    seen_e = {int(p[0]) for p in segs}
    for p in extra_ends:
        if int(p[0]) not in seen_e:
            e_list.append((int(p[0]), p[1], float(p[2])))
            seen_e.add(int(p[0]))

    for e in e_list:
        e_idx, e_type, e_price = int(e[0]), e[1], float(e[2])
        members = _nests_for_end(segs, bio, rows, e_idx, e_type, e_price)
        if len(members) >= 2:
            groups[e_idx] = {"e": e_idx, "e_date": rows[e_idx]["d"],
                             "e_price": round(e_price, 6),
                             "direction": "down" if e_type == "L" else "up",
                             "members": members}
    return sorted(groups.values(), key=lambda g: -g["members"][0]["span"])


# ---------- 终点审视（先判当前走势完成 → 再回看该终点在大结构中的位置）----------
def _end_audit(rows: Sequence[Dict[str, Any]], segs: Sequence[Point],
               bio: Sequence[Point], end_idx: int,
               current: Dict[str, Any] | None = None,
               root: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """以「当前最近走势的终点」为唯一锚，向上回看它在大结构中的位置。

    与 _nests_all 的分工：_nests_all 枚举所有终点的套；本函数只审视当前终点，
    且起点方向不设限——下跌终点同时可以是前一个低点起涨段的价刻传递终点
    （300775: 18.80 的 tl=375 ↔ t2=645，dev=5，与 57.30 的 B 链 dd2 T594 汇聚）。
    """
    pool = _merge_pool(segs, bio)
    end_pt = next((p for p in pool if int(p[0]) == end_idx), None)
    if end_pt is None:
        return {"status": "no_end"}

    e_idx, e_type, e_price = int(end_pt[0]), end_pt[1], float(end_pt[2])
    down = e_type == "L"
    seg_pool = [(int(p[0]), p[1], float(p[2])) for p in segs]
    pen_pool = [(int(p[0]), p[1], float(p[2])) for p in bio]

    # 1) 当前走势（最近一段）完成判定：结构成立 + 数字锁
    cur: Dict[str, Any] = {"completed": False}
    if current and current.get("status") == "ok":
        s = current["endpoints"]["S"]
        cur = {
            "s_idx": int(s["idx"]), "s_type": s["type"],
            "s_date": rows[int(s["idx"])]["d"], "s_price": float(s["price"]),
            "t2": e_idx - int(s["idx"]),
            "morph": current.get("morph"), "signs": current.get("signs") or [],
            "tier": current.get("tier"),
            "completed": bool(current.get("signs")),
        }

    ev: List[Dict[str, Any]] = []
    members = _nests_for_end(segs, bio, rows, e_idx, e_type, e_price)
    # 2) B 链：异型起点 + a+B+c 合法；dd1/dd2 各占一行（同一起点两组方程）
    for m in members:
        for name in ("dd1", "dd2"):
            dv, win = m["dev"][name], m["dev_window"][name]
            ev.append({"algo": "B", "anchor": name, "s_idx": m["s"],
                       "s_type": m["s_type"], "s_date": m["s_date"],
                       "s_price": m["s_price"], "t1": m["t1"][name],
                       "t2": m["t2"], "dev": dv, "win": win,
                       "star": win <= TOL, "center": m["center"]})
    # 主根是结构主中枢（B 四点可跨段），覆盖同一 (S,E) 的候选口径
    if root and root.get("status") == "ok":
        rs = int(root["endpoints"]["S"]["idx"])
        for x in ev:
            if x["algo"] != "B" or x["s_idx"] != rs or x["t2"] != root["t2"]:
                continue
            name = x["anchor"]
            x["t1"], x["dev"] = root["t1"][name], root["dev"][name]
            x["win"] = root["dev_window"][name]
            x["star"] = x["win"] <= TOL
            x["center"] = root["center"]

    # 2b) 同型 B 链：S 与 E 同型（前低被跌破），B 链比的是时间对时间
    #     T1 = 锚点距 S 的根数、T2 = 终点距 S 的根数。
    #     300775: S=18.80L(2024-02-05) 锚=19.53L(2025-04-07) t1=278 ↔ E=18.34L(2026-10-13) t2=645
    #     锚点资格：同型中枢核心点 + 落在起点价格带 ±5%（回踩不远离起点价），
    #     否则同一终点会冒出十几个时间上碰巧同角的锚点。
    #     口径：T1 含首根（t1+1，与 A 链 t2+1 同角约定一致）× T2±1 单侧窗（FML v7.92 定稿）。
    inner_seg_all = [(int(q[0]), q[1], float(q[2])) for q in seg_pool]
    for p in [q for q in inner_seg_all if q[1] == e_type and q[0] < e_idx]:
        si, sp = int(p[0]), float(p[2])
        t2 = e_idx - si
        if t2 < 40:
            continue
        inner_seg = [float(q[2]) for q in inner_seg_all if si < int(q[0]) < e_idx]
        if not inner_seg:
            continue
        if down:
            if not (e_price < sp and sp <= min(inner_seg)):
                continue
        else:
            if not (e_price > sp and sp >= max(inner_seg)):
                continue
        sep = max(20, int(round(0.1 * t2)))
        pen_seq = [(int(q[0]), q[1], float(q[2])) for q in bio if si < int(q[0]) < e_idx]
        core_same = set()
        for c in _centers_pen(pen_seq):
            for j in (c["k"], c["k"] + 2, c["last"] - 1, c["last"]):
                if 0 <= j < len(pen_seq):
                    qi = pen_seq[j][0]
                    q = next((r for r in pool if int(r[0]) == qi), None)
                    if q is not None and q[1] == e_type:
                        core_same.add(qi)
        for qi in sorted(core_same):
            q = next(r for r in pool if int(r[0]) == qi)
            qp, t1 = float(q[2]), qi - si
            if abs(qp / sp - 1.0) > 0.05:      # 回踩同价带
                continue
            if t2 - t1 < sep:
                continue
            if down and qp <= e_price:
                continue
            if not down and qp >= e_price:
                continue
            win = dw1(t1 + 1, t2)
            if win > TOL:
                continue
            ev.append({"algo": "B", "anchor": "dd1(同型)", "s_idx": si,
                       "s_type": p[1], "s_date": rows[si]["d"],
                       "s_price": round(sp, 6), "t1": t1, "t2": t2,
                       "dev": dev_strict(t1, t2), "win": win, "star": True,
                       "caliber": "T1含首根/T2±1", "center": None, "anchor_idx": qi})

    # 3) 价刻传递（C 链口径）：只认中枢核心结构点，价刻 th/tl(S) ↔ 终点相对 T
    core = set()
    for m in members:
        for name in ("dd1", "dd2"):
            core.add(m["s"] + int(m["t1"][name]))
        core.add(m["s"])
    if root and root.get("status") == "ok":
        for v in root["endpoints"].values():
            core.add(int(v["idx"]))
    if cur.get("s_idx") is not None:
        core.add(cur["s_idx"])
    for p in [q for q in _merge_pool(segs, bio) if int(q[0]) in core]:
        si, st, sp = int(p[0]), p[1], float(p[2])
        t2 = e_idx - si
        if t2 < 20:
            continue
        direction = "down" if st == "H" else "up"
        hit = _first_b(pen_pool, si, e_idx, direction)
        if hit is None:
            continue                      # 起点与终点之间无中枢 ⇒ 纯数字巧合，不入证
        win4, zd, zg = hit
        roles = _roles([p] + list(win4) + [(e_idx, e_type, e_price)], direction)
        dd1_t = int(roles["dd1"]["idx"]) - si
        dd2_t = int(roles["dd2"]["idx"]) - si
        scale = round(th(sp) if st == "H" else tl(sp))
        dv, win = dev_strict(scale, t2), dw1(scale, t2)
        if win > TOL:
            continue                      # 价刻传递只在命中时披露，避免刷屏
        ev.append({"algo": "C", "anchor": f"{'th' if st == 'H' else 'tl'}={scale}",
                   "s_idx": si, "s_type": st, "s_date": rows[si]["d"],
                   "s_price": round(sp, 6), "t1": dd1_t, "t2": t2,
                   "dev": dv, "win": win, "star": True,
                   "center": {"zd": round(zd, 6), "zg": round(zg, 6)},
                   "anchor_t1": {"dd1": dd1_t, "dd2": dd2_t}})

    # 4) A 链（当前走势，趋势门控）：起点价刻 tq ↔ 段长+1
    if cur.get("completed") and "A" in cur["signs"]:
        scale = round(tq(cur["s_price"]))
        t = cur["t2"] + 1
        ev.append({"algo": "A", "anchor": f"tq={scale}", "s_idx": cur["s_idx"],
                   "s_type": cur["s_type"], "s_date": cur["s_date"],
                   "s_price": cur["s_price"], "t1": None, "t2": cur["t2"],
                   "dev": dev_strict(scale, t), "win": dw1(scale, t),
                   "star": True, "center": None})

    ev.sort(key=lambda x: (-x["t2"], x["dev"], x["algo"], x["s_idx"]))

    stars = [x for x in ev if x["star"]]
    # 独立起点：按 t2 降序贪心保留，间距 <20 根的邻近起点并作同一尺度（不重复计数）
    origins: List[int] = []
    for o in sorted({x["s_idx"] for x in stars}):
        if origins and o - origins[-1] < 20:
            continue
        origins.append(o)
    algos = sorted({x["algo"] for x in stars})
    gaps = [origins[i + 1] - origins[i] for i in range(len(origins) - 1)]
    min_gap = min(gaps) if gaps else None
    if "A" in algos and ({"B", "C"} & set(algos)) and len(origins) >= 2:
        level = "L4"
    elif len(origins) >= 2 and (min_gap or 0) >= 20:
        level = "L2"
    elif len(stars) >= 2:
        level = "L3"
    elif stars:
        level = "L1"
    else:
        level = "none"

    return {
        "status": "ok",
        "end": {"idx": e_idx, "date": rows[e_idx]["d"],
                "price": round(e_price, 6), "type": e_type,
                "direction": "down" if down else "up"},
        "current": cur,
        "evidence": ev,
        "resonance": {"algos": algos, "origins": origins, "min_gap": min_gap,
                      "level": level, "stars": len(stars)},
    }


# ---------- L1：离开段内部 ----------
def _find_child(bio: Sequence[Point], root: Dict[str, Any]) -> Dict[str, Any]:
    if root.get("status") != "ok":
        return {"status": "skipped", "level": "L1", "reason": "root_not_ok"}

    roles = root["endpoints"]
    c_start = roles["gg2"] if root["direction"] == "down" else roles["dd2"]
    end = roles["E"]
    lo, hi = int(c_start["idx"]), int(end["idx"])

    inner = sorted([tuple(p) for p in bio if lo < p[0] < hi], key=lambda p: p[0])
    points: List[Point] = [(lo, c_start["type"], c_start["price"])] + inner \
        + [(hi, end["type"], end["price"])]

    seen, uniq = set(), []
    for p in points:
        if p[0] not in seen:
            seen.add(p[0])
            uniq.append(p)
    points = sorted(uniq, key=lambda p: p[0])

    n_units = len(points) - 1
    if n_units < 5:
        return {"status": "child_insufficient_units", "level": "L1",
                "units": n_units, "window": [lo, hi],
                "c_pens": int(root.get("c_pens", 0)),
                "points": [_pt(p) for p in points]}

    types = [p[1] for p in points]
    if types[0] == "H":
        direction = "down"
        ok = all(t == ("H" if j % 2 == 0 else "L") for j, t in enumerate(types))
    else:
        direction = "up"
        ok = all(t == ("L" if j % 2 == 0 else "H") for j, t in enumerate(types))
    if not ok:
        return {"status": "child_non_alternating", "level": "L1", "types": types}
    if direction != root["direction"]:
        return {"status": "child_direction_conflict", "level": "L1",
                "direction": direction, "root_direction": root["direction"]}

    # a1 = points[0]→中枢首端；B1 = 首个有效三单元重叠；c1 = 中枢末端→E（离开段允许多单元）
    b_start = None
    for b in range(1, len(points) - 3):
        zd, zg = _center_of(points[b : b + 3])
        if zd < zg:
            b_start = b
            break
    if b_start is None:
        zd, zg = _center_of(points[1:-1])
        # 无中枢 ⇒ L1 未完成；但该离开段是单向走势，按形态门控出 A 链（周期一）旁证
        num_u = _numeric(_roles(points, direction), hi, points, morph="单段")
        return {"status": "child_unfinished", "level": "L1", "units": n_units,
                "zd": round(zd, 6), "zg": round(zg, 6),
                "note": "离开段单向延伸、无中枢 ⇒ L1 走势未完成",
                **num_u,
                "points": [_pt(p) for p in points]}

    zd, zg = _center_of(points[b_start : b_start + 3])
    e_price = float(points[-1][2])
    if direction == "down" and not (e_price < zd):
        return {"status": "child_departure_not_clear", "level": "L1",
                "zd": round(zd, 6), "zg": round(zg, 6), "e_price": e_price}
    if direction == "up" and not (e_price > zg):
        return {"status": "child_departure_not_clear", "level": "L1",
                "zd": round(zd, 6), "zg": round(zg, 6), "e_price": e_price}

    names = ("dd1", "gg1", "dd2", "gg2") if direction == "down" else ("gg1", "dd1", "gg2", "dd2")
    child_roles: Dict[str, Dict[str, Any]] = {"S": _pt(points[0]), "E": _pt(points[-1])}
    for k, n in enumerate(names):
        child_roles[n] = _pt(points[b_start + k])
    # 形态门控：笔级独立中枢 ≥2 且逐级同向 ⇒ 趋势(A链)；否则盘整(B/C链)
    morph, morph_centers = _morph_pen(points, direction)
    numeric = _numeric(child_roles, hi, points, morph=morph)
    return {
        "status": "ok",
        "level": "L1",
        "direction": direction,
        "morph": morph,
        "morph_centers": [{"zd": round(c["zd"], 6), "zg": round(c["zg"], 6)} for c in morph_centers],
        "center": {"zd": round(zd, 6), "zg": round(zg, 6), "units": 3},
        "a1_units": b_start,
        "window": [lo, hi],
        "endpoints": child_roles,
        **numeric,
        "window_matches_parent": lo == int(c_start["idx"]) and hi == int(end["idx"]),
        "causality_ok": hi <= int(end["idx"]),
    }


# ---------- 组装 ----------
def build_nesting(symbol: str, years: int = 21, timeframe: str = "1d") -> Dict[str, Any]:
    rows, source = load_rows(symbol, years, timeframe)
    bio = pens(rows)
    info = classify_segment(rows, 0, len(rows) - 1, bio)
    segs = _dedup_types(info["节点"])
    root = _find_root(segs, bio)
    if root.get("status") == "ok":
        root["start_date"] = rows[int(root["endpoints"]["S"]["idx"])]["d"]
        root["end_date"] = rows[int(root["endpoints"]["E"]["idx"])]["d"]
    child = _find_child(bio, root)
    if child.get("status") == "ok":
        child["start_date"] = rows[int(child["endpoints"]["S"]["idx"])]["d"]
        child["end_date"] = rows[int(child["endpoints"]["E"]["idx"])]["d"]

    # 同终点多套：主根之外，扫出同终点、不同起点的其它套（区间套族）
    extra_ends = ()
    if root.get("status") == "ok":
        e_pt = root["endpoints"]["E"]
        extra_ends = [(int(e_pt["idx"]), e_pt["type"], float(e_pt["price"]))]
    nest_groups = _nests_all(segs, bio, rows, extra_ends)
    if root.get("status") == "ok":
        rs = int(root["endpoints"]["S"]["idx"])
        for g in nest_groups:
            for m in g["members"]:
                # 只替换与主根同一起点、同一跨度的那一条；同起点但终点不同(E=18.80)保持原生结果
                if m["s"] != rs or m["span"] != root.get("t2"):
                    continue
                m.update({"center": {"zd": root["center"]["zd"], "zg": root["center"]["zg"]},
                          "t1": root["t1"], "t2": root["t2"], "dev": root["dev"],
                          "dev_window": root["dev_window"], "hit": root["hit_anchor"],
                          "signs": root["signs"], "tier": root["tier"], "pass": root["pass"]})

    # 默认口径：只保留组内 ★ 命中的套 ≥2 的组（单签组只计数、不展开）
    for g in nest_groups:
        g["hit_count"] = sum(1 for m in g["members"] if m["pass"])
    hidden_groups = [g for g in nest_groups if g["hit_count"] < 2]
    nest_groups = [g for g in nest_groups if g["hit_count"] >= 2]

    # 终点审视：先判当前最近走势是否完成，完成后再回看该终点在大结构中的位置
    end_audit: Dict[str, Any] = {}
    if root.get("status") == "ok":
        e_pt = root["endpoints"]["E"]
        end_audit = _end_audit(rows, segs, bio, int(e_pt["idx"]), child, root)

    r_ok = root.get("status") == "ok" and bool(root.get("signs"))
    c_ok = child.get("status") == "ok" and bool(child.get("signs"))
    # L2 = 本模块最高级别汇聚：不同尺度独立起点(间距≥20) × 同一终点 × 小套嵌在大套离开段内
    nesting_l2 = False
    l2_meta: Dict[str, Any] = {"same_end": False, "gap": None, "contained": False}
    if root.get("status") == "ok" and child.get("status") == "ok":
        s_root = int(root["endpoints"]["S"]["idx"])
        s_child = int(child["endpoints"]["S"]["idx"])
        w_root, w_child = root["window"], child["window"]
        l2_meta["gap"] = s_child - s_root
        l2_meta["same_end"] = _same_end(root, child)
        # 包含约束: 小套起点落在本套 c 段内(S' ≥ gg2)，且窗口不越出本套
        l2_meta["contained"] = (s_child >= w_root[0] and w_child[0] >= w_root[0]
                                and w_child[1] <= w_root[1])
        nesting_l2 = (r_ok and c_ok                     # 两级都必须有 ★ 方程
                      and l2_meta["same_end"] and l2_meta["contained"]
                      and l2_meta["gap"] is not None and l2_meta["gap"] >= 20)

    if root.get("status") != "ok":
        verdict = "no_root"
    elif child.get("status") == "child_unfinished":
        verdict = "unfinished"          # 离开段仍在单向延伸，L1 走势未完成
    elif child.get("status") != "ok":
        verdict = "partial"
    elif nesting_l2:
        verdict = "nesting_locked"      # 区间套共振：两级方程落到同一物理终点
    elif r_ok and c_ok:
        verdict = "two_singles"         # 两级各自单签，但不是同一终点
    elif r_ok or c_ok:
        verdict = "signed"              # 单签 = 常态旁证（共振本身稀有，不降级为失败）
    else:
        verdict = "structure_only"

    # 汇聚等级（本模块口径）：L2 跨起点嵌套 = 最高；其次同级多方程；再次单签常态
    if nesting_l2:
        grade = "L2"
    elif root.get("tier") == "BC" or child.get("tier") == "BC":
        grade = "L3-BC"
    elif root.get("tier") == "multi_anchor" or child.get("tier") == "multi_anchor":
        grade = "L3"
    elif r_ok or c_ok:
        grade = "L1"
    else:
        grade = "none"

    losses: List[str] = []
    if root.get("status") != "ok":
        losses.append(f"根结构未识别：{root.get('status')}")
    if r_ok and root.get("tier") == "single":
        losses.append("L 仅单方程命中（单签，常态旁证）")
    if child.get("status") == "ok":
        if c_ok and child.get("tier") == "single":
            losses.append("L1 仅单方程命中（单签，常态旁证）")
        losses.append("未展开 L2（两层封顶）")
    elif child.get("status") == "child_unfinished":
        losses.append("L1 走势未完成：离开段 c 仍在单向延伸，尚未走出中枢")
    else:
        losses.append(f"L1 未识别：{child.get('status')}")
    if grade == "L1":
        losses.append("未构成跨起点汇聚：共振稀有，仅在大时间共振点出现，单签不视为异常")

    cross: Dict[str, Any] = {
        "template_match": child.get("status") == "ok" and bool(child.get("window_matches_parent")),
        "equation_form_match": bool(root.get("pass")) and bool(child.get("pass")),
        "same_end": (r_ok and c_ok and _same_end(root, child)) if root.get("status") == "ok" else False,
        "l2": {"level": "L2" if nesting_l2 else None, "gap": l2_meta["gap"],
               "contained": l2_meta["contained"], "same_end": l2_meta["same_end"]},
        "resonance": {
            "L": {"signs": root.get("signs") or [], "tier": root.get("tier") or "none"},
            "L1": {"signs": child.get("signs") or [], "tier": child.get("tier") or "none"},
        },
        "ratio_parent": None,
        "ratio_child": None,
    }
    if root.get("status") == "ok":
        t1, t2 = root["t1"], root["t2"]
        cross["ratio_parent"] = {
            "dd1": round(t2 / t1["dd1"], 4) if t1["dd1"] else None,
            "dd2": round(t2 / t1["dd2"], 4) if t1["dd2"] else None,
        }
    if child.get("status") == "ok":
        t1, t2 = child["t1"], child["t2"]
        cross["ratio_child"] = {
            "dd1": round(t2 / t1["dd1"], 4) if t1["dd1"] else None,
            "dd2": round(t2 / t1["dd2"], 4) if t1["dd2"] else None,
        }

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "source": source,
        "rows": len(rows),
        "meta": {
            "execution_allowed": False,
            "definition_mode": "p21_nesting",
            "approximation_loss": losses,
            "anchor_mode": "both_pending",
        },
        "root": root,
        "child": child,
        "cross_level": cross,
        "nest_groups": nest_groups,
        "nest_groups_hidden": len(hidden_groups),
        "end_audit": end_audit,
        "verdict": verdict,
        "grade": grade,
    }


# ---------- 数据 ----------
def load_rows(symbol: str, years: int = 21, timeframe: str = "1d"):
    from chanlun_visual.providers import market_bars

    bars, source = market_bars(symbol, timeframe, source="auto", years=years)
    rows = [{"d": b["date"], "h": float(b["high"]), "l": float(b["low"])} for b in bars]
    return rows, source


# ---------- 离线报告 ----------
def _fmt_pt(p: Dict[str, Any]) -> str:
    return f"{p['idx']}:{p['price']:.2f}{p['type']}"


def print_report(result: Dict[str, Any]) -> None:
    print(f"\n=== {result['symbol']} ({result['timeframe']}, {result['source']}, "
          f"{result['rows']} bars) verdict={result['verdict']} grade={result['grade']}")
    for key in ("root", "child"):
        x = result[key]
        print(f"[{x.get('level', key)}] status={x.get('status')}")
        if x.get("status") != "ok":
            print(f"  reason={x.get('reason') or x.get('note') or ''} units={x.get('units')} "
                  f"window={x.get('window')}")
            if x.get("points"):
                print("  points=" + "  ".join(_fmt_pt(p) for p in x["points"]))
            continue
        eps = sorted(x["endpoints"].items(), key=lambda kv: kv[1]["idx"])
        print("  " + "  ".join(f"{name}={_fmt_pt(p)}" for name, p in eps))
        print(f"  center=({x['center']['zd']:.2f},{x['center']['zg']:.2f}) "
              f"t1={x['t1']} t2={x['t2']} dev={x['dev']} win={x.get('dev_window')} "
              f"pass={x['pass']} "
              f"hit={x.get('hit_anchor')} C={x.get('c',{}).get('scale')}->{x.get('c',{}).get('dev')} "
              f"tier={x.get('tier')} signs={x.get('signs')} "
              f"c_pens={x.get('c_pens')} tail_units={x.get('tail_units')} "
              f"tail_pens={x.get('tail_pens')} "
              f"span={x.get('start_date')}~{x.get('end_date')}")
    cross = result["cross_level"]
    print(f"cross_level: template={cross['template_match']} "
          f"equation={cross['equation_form_match']} "
          f"L2={cross['l2']} "
          f"ratio_parent={cross['ratio_parent']} ratio_child={cross['ratio_child']}")
    audit = result.get("end_audit") or {}
    if audit.get("status") == "ok":
        e = audit["end"]
        cur = audit.get("current") or {}
        state = "已完成" if cur.get("completed") else "未完成"
        print(f"\n【终点审视】E={e['date']} {e['price']:.2f} {e['type']}")
        if cur.get("s_idx") is not None:
            print(f"  当前走势 {cur['s_date']} {cur['s_price']:.2f}{cur['s_type']} → "
                  f"{e['date']}  t2={cur['t2']} morph={cur.get('morph')} "
                  f"signs={cur.get('signs')} → {state}")
        print("  该终点在大结构中的位置（同一终点上的多尺度方程，t2 降序）")
        ev_all = audit.get("evidence") or []
        ev_hit = [x for x in ev_all if x["star"]]
        for x in ev_hit:
            if x["algo"] == "C" and x["t1"] is not None:
                t1 = f"锚dd1@T{x['t1']:<4}"
            elif x["t1"] is not None:
                t1 = f"t1={x['t1']:<5}"
            else:
                t1 = " " * 10
            cal = x.get("caliber")
            win_s = f"win={x['win']}({cal})" if cal else f"win={x['win']}"
            print(f"    t2={x['t2']:<5} S={x['s_date']} {x['s_price']:.2f}{x['s_type']} "
                  f"{t1} {x['algo']}链 {x['anchor']} "
                  f"dev={x['dev']} {win_s} {'★' if x['star'] else ''}")
        r = audit["resonance"]
        print(f"  共振：{'/'.join(r['algos']) or '-'} 算法 · 独立起点 {len(r['origins'])} 个 · "
              f"最小间距 {r['min_gap']} · 级别 {r['level']}"
              f"（另有 {len(ev_all) - len(ev_hit)} 条结构成立但数字未命中，已略）")
    if result.get("nest_groups_hidden"):
        print(f"  （另有 {result['nest_groups_hidden']} 个终点 ★<2，未展开）")
    print(f"losses: {result['meta']['approximation_loss']}")


def main(argv: Sequence[str]) -> int:
    codes = [c for c in argv[1:] if not c.startswith("-")] or ["002594", "600036", "600671"]
    for code in codes:
        try:
            print_report(build_nesting(code))
        except Exception as exc:  # noqa: BLE001 - 离线诊断需要逐票继续
            print(f"\n=== {code} ERROR {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
