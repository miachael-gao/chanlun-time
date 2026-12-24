# -*- coding: utf-8 -*-
"""列出 origin=2021-08-25(T0) 到 18.80(T594)/29.64(T476) 的全部 ★ 锚点（含笔端点）。"""
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent / "p21_engine")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from chan_struct import classify_segment, pens  # noqa: E402
from num_evid import dw1, TOL  # noqa: E402
from nesting import _dedup_types, load_rows  # noqa: E402

rows, source = load_rows("300775", 21, "1d")
bio = pens(rows)
segs = _dedup_types(classify_segment(rows, 0, len(rows) - 1, bio)["节点"])
idx = {r["d"]: i for i, r in enumerate(rows)}
s = idx["2021-08-25"]

seg_idx = {p[0] for p in segs}
allpts = {(p[0], p[1]): p[2] for p in bio}
for p in segs:
    allpts[(p[0], p[1])] = p[2]

for e_date in ("2024-02-05", "2023-08-14"):
    e = idx[e_date]
    t2 = e - s
    print(f"\norigin 2021-08-25(T0) → {e_date}(T{t2})  全部同型锚点 ★:")
    for (i, t), p in sorted(allpts.items()):
        if not (s < i < e) or t != "L":
            continue
        if rows[e]["l"] >= p:      # 终点须更低
            continue
        w = dw1(i - s, t2)
        if w <= TOL:
            tag = "段" if i in seg_idx else "笔"
            print(f"  {rows[i]['d']}  T{i - s:>4}  价 {p:7.2f}  {tag}   dev={w}★")
