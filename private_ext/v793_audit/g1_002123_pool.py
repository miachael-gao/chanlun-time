"""G1：002123 起点池七点复现（只读，不改任何生产文件）。

跑法：
  python private_ext/v793_audit/g1_002123_pool.py
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "private_ext"))
sys.path.insert(0, str(ROOT / "private_ext" / "p21_engine"))

import origin_pool  # noqa: E402
from p21_engine.chan_struct import pens  # noqa: E402

CODE = "sz.002123"
EXPECT = [
    (52,   106.98, "H", "2007-06-18"),
    (1504,   6.65, "L", "2013-06-25"),
    (1909,  35.65, "H", "2015-06-05"),
    (2672,   6.80, "L", "2018-10-25"),
    (3351,  25.20, "H", "2021-08-09"),
    (4092,   5.43, "L", "2024-08-28"),
    (4191,  25.15, "H", "2025-02-17"),
]
ONLY_ANCHOR = (4523, 7.05, "L", "2026-06-30")


def main():
    rows = json.loads((ROOT / "data/screen_cache" / f"{CODE.replace('.', '_')}.json")
                      .read_text(encoding="utf-8"))["rows"]
    listing = json.loads((ROOT / "data/meta/listing_dates.json")
                         .read_text(encoding="utf-8"))
    stats = {}
    t0 = time.time()
    pool = origin_pool.origin_pool(rows, code=CODE, listing=listing, stats=stats)
    dt = time.time() - t0
    pen = pens(rows)

    print(f"code={CODE} rows={len(rows)} last={rows[-1]['d']} pool={len(pool)} "
          f"cost={dt:.3f}s pens={len(pen)}")
    print(f"meta: {json.dumps({k: v for k, v in stats.items() if k not in ('parallel_dropped_detail', 'type_conflicts')}, ensure_ascii=False)}")

    print("\n--- 池（全部点）---")
    print(f"{'idx':>3} {'bar':>5} {'date':>11} {'type':>4} {'price':>8} {'pos':>4} {'src':<22} {'level':<12}")
    for i, p in enumerate(pool):
        print(f"{i:>3} {p['bar']:>5} {rows[p['bar']]['d']:>11} {p['type']:>4} "
              f"{p['price']:>8.2f} {p['pos']:>4} {p['src']:<22} {','.join(p['levels']):<12}")

    ok = 0
    print("\n--- G1 七点断言 ---")
    for bar, price, typ, d in EXPECT:
        hit = next((p for p in pool if p["bar"] == bar), None)
        good = bool(hit) and hit["type"] == typ and round(hit["price"], 2) == round(price, 2)
        ok += 1 if good else 0
        got = "-" if not hit else "%s %.2f src=%s" % (hit["type"], hit["price"], hit["src"])
        print(f"  {'PASS' if good else 'FAIL'} bar={bar:<5} {d} want={typ} {price:.2f} got={got}")

    bar, price, typ, d = ONLY_ANCHOR
    in_pool = any(p["bar"] == bar and round(p["price"], 2) == round(price, 2) for p in pool)
    in_pen = any(j == bar and t == typ for j, t, _ in pen)
    print(f"\n  第8点 bar={bar} {d} {typ} {price:.2f}: 在起点池={in_pool}（必须 False），"
          f"在笔端点锚点池={in_pen}（必须 True）")

    alt = all(pool[i]["type"] != pool[i + 1]["type"] for i in range(len(pool) - 1))
    print(f"  高低交替={'PASS' if alt else 'FAIL'}")

    print("\n--- 周线源同源校验 ---")
    print(f"  weekly_price_mismatch={stats.get('weekly_price_mismatch', 0)} "
          f"weekly_unmapped={stats.get('weekly_unmapped', 0)} "
          f"pens_zero={stats.get('pens_zero', 0)}")

    print("\n--- 被同向收口删掉的点 ---")
    for p in stats.get("parallel_dropped_detail", []):
        print(f"  bar={p['bar']:<5} {rows[p['bar']]['d']} {p['type']} {p['price']:.2f} src={p['src']}")
    print("\n--- 同 bar 同价类型冲突 ---")
    for c in stats.get("type_conflicts", []):
        print(f"  {c}")

    seven_ok = ok == len(EXPECT) and not in_pool and in_pen and alt
    print(f"\nRESULT {'PASS' if seven_ok else 'FAIL'} 七点={ok}/{len(EXPECT)}")


if __name__ == "__main__":
    main()
