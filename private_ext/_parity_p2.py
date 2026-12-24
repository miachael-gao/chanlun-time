# -*- coding: utf-8 -*-
"""P2 结构缓存 parity 测试：全量重算(基准) vs 开启 cache(被测)。

流程：
  1. 扫 universe，抽样 N 只
  2. 第一次跑：CHANLUN_STRUCT_CACHE=0 → 全量重算 → 记录 endpoints → 同时自动生成 struct_cache
  3. 第二次跑：CHANLUN_STRUCT_CACHE=1 → 开启 cache → 记录 endpoints
  4. 逐点 diff（seg_primary / segseg_primary / pens）
  5. 输出 hit/miss/fail 统计 + 结果一致性
"""
import os, sys, json, random, glob, re, time, argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "private_ext"))
sys.path.insert(0, str(ROOT / "src"))

DATA_DIR = ROOT / "data"
SCREEN_CACHE = DATA_DIR / "screen_cache"

random.seed(42)

# 收集 universe
def collect():
    syms = []
    for p in sorted(glob.glob(str(SCREEN_CACHE / "*.json"))):
        m = re.match(r"^([a-z]{2})_(\d{6})\.json$", os.path.basename(p))
        if m and m.group(1) in ("sh","sz","bj"):
            syms.append(f"{m.group(1)}.{m.group(2)}")
    return syms


def load_rows(sym):
    prefix, code = sym.split(".", 1)
    p = SCREEN_CACHE / f"{prefix}_{code}.json"
    if not p.exists(): return None
    payload = json.loads(p.read_text(encoding="utf-8"))
    rows = payload.get("rows", [])
    if not rows: return None
    return rows


def run_batch(symbols, enable_cache):
    """跑一批，返回 {sym: (bundle, t_ms)} + 统计。"""
    # env 在脚本启动前已设（shell 级别 export CHANLUN_STRUCT_CACHE / CHANLUN_STRUCT_CACHE_DIR）
    os.environ["CHANLUN_STRUCT_CACHE"] = "1" if enable_cache else "0"
    import origin_pool as OP_mod
    import struct_cache as SC_mod

    SC_mod.reset_stats()
    results = {}
    ok = fail = 0
    t_start = time.perf_counter()

    for i, sym in enumerate(symbols):
        rows = load_rows(sym)
        if rows is None: continue
        t0 = time.perf_counter()
        try:
            bundle = OP_mod.build_bundle(rows, code=sym)
            results[sym] = (bundle, (time.perf_counter() - t0) * 1000)
            ok += 1
        except Exception as e:
            fail += 1
            results[sym] = (None, 0)
        if (i + 1) % 50 == 0:
            print(f"    {i+1}/{len(symbols)} ...", end="\r")

    t_total = time.perf_counter() - t_start
    st = SC_mod.stats()
    mode = "CACHE=ON " if enable_cache else "CACHE=OFF  "
    print(f"\n  [{mode}] total={t_total:.1f}s  ok={ok} fail={fail}  "
          f"hit={st['hit']} miss={st['miss']} fail={st['fail']}  "
          f"hit_rate={st['hit_rate']*100:.1f}%")
    return results, t_total, st


def diff_endpoints(a, b, label):
    """两个 list 逐点 diff，返回 diff count。"""
    if a is None and b is None: return 0
    if a is None or b is None: return 1
    # canonicalize：消除 tuple/list / datetime/str 序列化差异
    def _canon(x):
        return json.loads(json.dumps(list(x), default=str))
    if _canon(a) == _canon(b): return 0
    n = min(len(a), len(b))
    for i in range(n):
        if _canon([a[i]]) != _canon([b[i]]): return 1
    return 1  # 长度不同也算 diff


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=50)
    ap.add_argument("--force", action="store_true", help="清空 struct_cache 再跑")
    args = ap.parse_args()

    syms = collect()
    sample = random.sample(syms, min(args.sample, len(syms)))
    print(f"=== P2 parity: {len(sample)} 只 ===")

    # 第一次 import struct_cache 拿实际写入路径
    import struct_cache as SC_mod
    import shutil
    sc_root = SC_mod.STRUCT_CACHE_ROOT  # 例如 workspace/_sc_cache_v7.96p 或 data/struct_cache

    if args.force:
        shutil.rmtree(sc_root, ignore_errors=True)
        print(f"清空 struct_cache 强制冷启动 ({sc_root})")

    # 第一轮：enable cache（miss→写缓存，全量重算）
    print("\n--- 第一轮：enable cache（miss→写）---")
    r1, t1, st1 = run_batch(sample, enable_cache=True)

    # 第二轮：enable cache（hit→读缓存）
    print("\n--- 第二轮：enable cache（hit→读）---")
    print(f"  struct_cache 文件数: {len(list(sc_root.glob('*.json')))}")

    r2, t2, st2 = run_batch(sample, enable_cache=True)

    # 逐点 diff
    print("\n--- 端点一致性 ---")
    seg_diff = segseg_diff = pens_diff = 0
    total_checked = 0
    diff_detail = []
    for sym in sorted(set(r1.keys()) & set(r2.keys())):
        b1, _ = r1[sym]; b2, _ = r2[sym]
        if b1 is None or b2 is None: continue
        total_checked += 1
        for key, label in [("pens", "pens"), ("seg_primary", "seg_primary"),
                           ("segseg_primary", "segseg_primary"),
                           ("seg_daily", "seg_daily")]:
            d = diff_endpoints(b1.get(key), b2.get(key), key)
            if d:
                diff_detail.append((sym, key, b1.get(key), b2.get(key)))
                if key == "pens": pens_diff += 1
                elif key == "seg_primary": seg_diff += 1
                elif key == "segseg_primary": segseg_diff += 1

    print(f"  checked: {total_checked}")
    print(f"  pens:           {total_checked - pens_diff}/{total_checked} 一致  ({pens_diff} diff)")
    print(f"  seg_primary:    {total_checked - seg_diff}/{total_checked} 一致  ({seg_diff} diff)")
    print(f"  segseg_primary: {total_checked - segseg_diff}/{total_checked} 一致  ({segseg_diff} diff)")

    # wall-clock
    print(f"\n--- wall-clock ---")
    print(f"  CACHE=OFF:   {t1:.1f}s")
    print(f"  CACHE=ON:    {t2:.1f}s")
    speedup = t1 / t2 if t2 > 0 else 0
    print(f"  speedup:     {speedup:.2f}x")
    if st2["hit"] > 0:
        per_hit_saved = (t1 / max(total_checked, 1) - t2 / max(total_checked, 1)) * 1000
        print(f"  per-ticket saved: {per_hit_saved:.1f}ms")

    # 统计
    print(f"\n--- cache 统计 ---")
    print(f"  第二轮 hit: {st2['hit']}  miss: {st2['miss']}  fail: {st2['fail']}")
    if st2["total"] > 0:
        print(f"  hit_rate: {st2['hit_rate']*100:.1f}%")

    if diff_detail:
        print(f"\n--- DIFF 清单 ---")
        for sym, key, v1, v2 in diff_detail[:5]:
            print(f"  {sym} {key}:")
            print(f"    OFF: {v1}")
            print(f"    ON:  {v2}")

    all_ok = seg_diff == 0 and segseg_diff == 0 and pens_diff == 0
    print(f"\n{'ALL OK ✅' if all_ok else '有差异 ❌'}")
    return 0 if all_ok else 2


if __name__ == "__main__":
    sys.exit(main())
