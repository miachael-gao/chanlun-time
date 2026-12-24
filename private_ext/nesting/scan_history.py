# -*- coding: utf-8 -*-
"""历史 L2 扫描（临时诊断）：枚举全部 a+B+c 模板，逐点检查是否构成 L2 区间套汇聚。"""
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent / "p21_engine")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from chan_struct import classify_segment, pens  # noqa: E402
from nesting import (_center_of, _dedup_types, _find_child,  # noqa: E402
                     _numeric, _roles, _same_end, load_rows)


def templates(segs):
    for i in range(len(segs) - 5):
        pts = list(segs[i:i + 6])
        types = [p[1] for p in pts]
        if types == ["H", "L", "H", "L", "H", "L"]:
            d = "down"
        elif types == ["L", "H", "L", "H", "L", "H"]:
            d = "up"
        else:
            continue
        zd, zg = _center_of(pts[1:5])
        if zd >= zg:
            continue
        sp, ep = float(pts[0][2]), float(pts[5][2])
        if d == "down" and not (sp > zg and ep < zd):
            continue
        if d == "up" and not (sp < zd and ep > zg):
            continue
        yield i, pts, d, zd, zg


def scan(symbol: str, years: int = 21):
    rows, source = load_rows(symbol, years, "1d")
    bio = pens(rows)
    info = classify_segment(rows, 0, len(rows) - 1, bio)
    segs = _dedup_types(info["节点"])
    out = []
    for i, pts, d, zd, zg in templates(segs):
        roles = _roles(pts, d)
        num = _numeric(roles, int(pts[5][0]), list(segs) + [tuple(p) for p in bio])
        c_lo, c_hi = int(pts[4][0]), int(pts[5][0])
        root = {"status": "ok", "level": "L", "direction": d,
                "center": {"zd": zd, "zg": zg, "units": 3},
                "window": [int(pts[0][0]), c_hi], "endpoints": roles,
                "c_pens": len([p for p in bio if c_lo < p[0] < c_hi]), **num}
        child = _find_child(bio, root)
        r_ok = bool(num["signs"])
        c_ok = child.get("status") == "ok" and bool(child.get("signs"))
        l2, gap, contained, same_end = False, None, False, False
        if child.get("status") == "ok":
            s_root = int(roles["S"]["idx"])
            s_child = int(child["endpoints"]["S"]["idx"])
            gap = s_child - s_root
            contained = (child["window"][0] >= root["window"][0]
                         and child["window"][1] <= root["window"][1])
            same_end = _same_end(root, child)
            l2 = r_ok and c_ok and same_end and contained and gap >= 20
        out.append({
            "i": i, "dir": d,
            "s": rows[int(pts[0][0])]["d"], "e": rows[c_hi]["d"],
            "root_signs": num["signs"], "root_dev": num["dev"],
            "child": child.get("status"), "child_signs": child.get("signs") or [],
            "child_dev": child.get("dev"),
            "gap": gap, "contained": contained, "same_end": same_end, "l2": l2,
        })
    return source, rows, out


def main(symbol: str) -> int:
    source, rows, out = scan(symbol)
    print(f"{symbol} [{source}] {len(rows)} bars, templates={len(out)}")
    hdr = f"{'i':<4}{'end':<12}{'dir':<5}{'start':<12}{'root':<18}{'child':<22}{'dev':<16}{'gap':<6}{'L2'}"
    print(hdr)
    print("-" * len(hdr))
    for r in out:
        child = f"{(r['child'] or '')[:14]} {'/'.join(r['child_signs']) or '-'}"
        dev = "-" if not r["child_dev"] else f"L={min(r['root_dev'].values())} L1={min(r['child_dev'].values())}"
        print(f"{r['i']:<4}{r['e']:<12}{r['dir']:<5}{r['s']:<12}{'/'.join(r['root_signs']) or '-':<18}"
              f"{child:<22}{dev:<16}{str(r['gap']):<6}{'★L2' if r['l2'] else ''}")
    hits = [r for r in out if r["l2"]]
    print(f"\nL2 命中 {len(hits)}/{len(out)}")
    for r in hits:
        print(f"  {r['s']} ~ {r['e']}  {r['dir']}  "
              f"L={'/'.join(r['root_signs'])} L1={'/'.join(r['child_signs'])} gap={r['gap']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "300775"))
