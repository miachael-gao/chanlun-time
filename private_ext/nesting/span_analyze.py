# -*- coding: utf-8 -*-
"""定向分析：给定起止价（如 300775 的 57.30 → 18.80），在两点之间搜 a+B+c。

S 固定为首端点，E 固定为区间极值；在中间段端点中枚举 L,H,L,H 四元组作 B，
校验三段重叠 + S/E 离开中枢，再算 B链(dd1/dd2)与 C链价刻，最后展开 c 到 L1。
"""
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent / "p21_engine")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from chan_struct import classify_segment, pens  # noqa: E402
from lf6_core import dev_strict, th, tq  # noqa: E402
from num_evid import TOL, dw1  # noqa: E402
from nesting import (_center_of, _dedup_types, _find_child,  # noqa: E402
                     _numeric, _roles, load_rows)


def _snap_idx(rows, price, lo, hi, kind):
    """在 [lo,hi] 内找价格最接近 price 的 K 线（kind='H' 比 high，'L' 比 low）。"""
    best, bi = None, None
    key = "h" if kind == "H" else "l"
    for i in range(lo, hi + 1):
        d = abs(rows[i][key] - price)
        if best is None or d < best:
            best, bi = d, i
    return bi


def main(symbol, p_from, p_to):
    rows, source = load_rows(symbol, 21, "1d")
    bio = pens(rows)
    info = classify_segment(rows, 0, len(rows) - 1, bio)
    segs = _dedup_types(info["节点"])

    s_idx = _snap_idx(rows, p_from, 0, len(rows) - 1, "H")
    e_idx = _snap_idx(rows, p_to, s_idx + 1, len(rows) - 1, "L")
    print(f"{symbol} [{source}] {len(rows)} bars")
    print(f"S = {rows[s_idx]['d']} H {rows[s_idx]['h']}  (target {p_from})")
    print(f"E = {rows[e_idx]['d']} L {rows[e_idx]['l']}  (target {p_to})")

    mids = [p for p in segs if s_idx < p[0] < e_idx]
    print(f"中间段端点 {len(mids)} 个：")
    for p in mids:
        print(f"  {rows[p[0]]['d']}  {p[1]}  {p[2]}")

    # A链(周期一/趋势): 起点价刻 tq ↔ 段长+1；口径与 v7.92 一致，附 T2±1 窗
    span = e_idx - s_idx
    p0 = float(rows[s_idx]["h"])
    tq_val = round(tq(p0))
    d_a = dev_strict(tq_val, span + 1)
    w_a = dw1(tq_val, span + 1)
    print(f"\nA链(趋势口径): ang(tq={tq_val}, 起点 {p0:.2f}) vs ang(段长+1={span + 1}) "
          f"dev={d_a} (±1窗 {w_a}) {'★' if w_a <= TOL else '未命中'}")

    # 枚举 L,H,L,H 作 dd1,gg1,dd2,gg2
    cands = []
    for a in range(len(mids)):
        if mids[a][1] != "L":
            continue
        for b in range(a + 1, len(mids)):
            if mids[b][1] != "H":
                continue
            for c in range(b + 1, len(mids)):
                if mids[c][1] != "L":
                    continue
                for d in range(c + 1, len(mids)):
                    if mids[d][1] != "H":
                        continue
                    pts = [(s_idx, "H", float(rows[s_idx]["h"])),
                           mids[a], mids[b], mids[c], mids[d],
                           (e_idx, "L", float(rows[e_idx]["l"]))]
                    zd, zg = _center_of(pts[1:5])
                    if zd >= zg:
                        continue
                    if not (pts[0][2] > zg and pts[5][2] < zd):
                        continue
                    roles = _roles(pts, "down")
                    num = _numeric(roles, e_idx, bio)
                    cands.append((num["dev"]["dd1"] + num["dev"]["dd2"], pts, zd, zg, num))

    if not cands:
        print("\n未找到合法的 a+B+c 模板（S 未从中枢上方进入 / E 未向中枢下方离开）")
        return
    cands.sort(key=lambda x: (x[0], x[4]["dev"]["dd1"]))
    print(f"\n合法 B 候选 {len(cands)} 个，按 (dev_dd1+dev_dd2) 排序：")
    for score, pts, zd, zg, num in cands[:6]:
        mark = "★" if num["pass"] else ""
        print(f"  B=[{zd:.2f},{zg:.2f}] dd1={rows[pts[1][0]]['d']} {pts[1][2]} "
              f"gg1={rows[pts[2][0]]['d']} {pts[2][2]} "
              f"dd2={rows[pts[3][0]]['d']} {pts[3][2]} "
              f"gg2={rows[pts[4][0]]['d']} {pts[4][2]} | "
              f"t1={num['t1']} t2={num['t2']} dev={num['dev']} C={num['c']['dev']} "
              f"signs={num['signs']} {mark}")

    score, pts, zd, zg, num = cands[0]
    print(f"\n最优模板：B=[{zd:.2f},{zg:.2f}]  t1={num['t1']} t2={num['t2']} "
          f"dev={num['dev']} C价刻={num['c']} signs={num['signs']} tier={num['tier']}")
    c_lo, c_hi = int(pts[4][0]), e_idx
    root = {"status": "ok", "direction": "down", "window": [s_idx, e_idx],
            "endpoints": _roles(pts, "down"),
            "c_pens": len([p for p in bio if c_lo < p[0] < c_hi]), **num}
    ch = _find_child(bio, root)
    print(f"L1(c={rows[c_lo]['d']}~{rows[c_hi]['d']}, 笔数={root['c_pens']}) "
          f"status={ch.get('status')} units={ch.get('units')} "
          f"zd={ch.get('zd')} zg={ch.get('zg')} t1={ch.get('t1')} t2={ch.get('t2')} "
          f"dev={ch.get('dev')} C={ch.get('c')} A={ch.get('a')} morph={ch.get('morph')} "
          f"signs={ch.get('signs')} tier={ch.get('tier')}")
    for p in ch.get("points", []):
        print(f"    L1 {p['type']} {rows[p['idx']]['d']} {p['price']}")


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]), float(sys.argv[3]))
