"""S2 对账产物只读汇总（A1/A2/A3/A4 数据源）。

遍历 docs/verify/chan_s2/reconcile_*.json（39 份），产出：
  - 全样本对账总表（A1）
  - verdict_layer 直方图 + 百分比（A2）
  - 失配点归因层分布 + 可回溯 why 样本（A3）
  - czsc 侧点逐票探针（A4）
输出 markdown 片段 + json 汇总，可重复执行（幂等：不写时间戳，只记录输入产物 mtime）。

只读：不 import 生产代码、不读写 data/、不重跑对账。

用法：
  python private_ext/chan_struct/s2_summary.py
  ... --write        # 另写 s2_summary.md / s2_summary.json 到 docs/verify/chan_s2/
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, OrderedDict
from datetime import date, datetime
from pathlib import Path

S2_DIR = Path("docs/verify/chan_s2")
LAYER_KEYS = ["L0_pens", "L1_centers", "L2_trends", "L3_power", "L4_points"]
VERDICT_ORDER = ["L0", "L1", "L2", "L3", "none"]


def load_docs(s2_dir: Path) -> list[dict]:
    docs = []
    for p in sorted(s2_dir.glob("reconcile_*.json")):
        with p.open(encoding="utf-8") as f:
            d = json.load(f)
        d["_file"] = p.name
        days = d.get("bars", {}).get("valid", 0)
        d["_bars"] = days
        docs.append(d)
    return docs


def kind_of(why: str) -> str:
    if "端点分歧" in why:
        return "笔端点分歧"
    if "边界外扩" in why:
        return "中枢边界外扩"
    if "zg/zd 差异" in why:
        return "中枢 zg/zd 超容差"
    return "其它"


def pct(n: int, total: int) -> str:
    return f"{100.0 * n / total:.1f}%" if total else "—"


def nearest_own(point_date: str, own_points: list) -> tuple[object, int | None]:
    """返回 (最近 own 点, 相隔自然日)；own 无点时 (None, None)。"""
    if not own_points:
        return None, None
    d0 = date.fromisoformat(point_date)
    best, best_delta = None, None
    for p in own_points:
        delta = abs((date.fromisoformat(p[0]) - d0).days)
        if best_delta is None or delta < best_delta:
            best, best_delta = p, delta
    return best, best_delta


def summarize(docs: list[dict]) -> OrderedDict:
    total = len(docs)

    status = Counter(d.get("status") for d in docs)
    czsc_status = Counter(d.get("czsc_status") for d in docs)
    verdict = Counter(d.get("verdict_layer") for d in docs)

    own_pts = czsc_pts = matched = 0
    attr_layer = Counter()
    attr_side = Counter()
    attr_matrix = Counter()
    attr_total = 0
    mismatched_docs = []

    for d in docs:
        L4 = d["layers"]["L4_points"]
        n_own, n_cz, n_match = len(L4["own"]), len(L4["czsc"]), len(L4["matched"])
        own_pts += n_own
        czsc_pts += n_cz
        matched += n_match
        attr = d.get("attribution", [])
        attr_total += len(attr)
        if len(attr) != n_own + n_cz - 2 * n_match:
            mismatched_docs.append(d["code"])
        for a in attr:
            attr_layer[a["layer"]] += 1
            attr_side[a["side"]] += 1
            attr_matrix[(a["side"], a["layer"])] += 1

    # 五层键覆盖（V7）
    key_cov = {k: sum(1 for d in docs if k in d["layers"]) for k in LAYER_KEYS}
    nonempty = {k: sum(1 for d in docs if d["layers"].get(k)) for k in LAYER_KEYS}
    extra_keys = sorted({k for d in docs for k in d["layers"]} - set(LAYER_KEYS))

    # 逐票
    tickets = []
    for d in docs:
        L4 = d["layers"]["L4_points"]
        attr = d.get("attribution", [])
        kinds = Counter(f"{a['layer']}·{kind_of(a['why'])}" for a in attr)
        if d.get("verdict_layer") == "none":
            one = f"双 0（czsc {d.get('czsc_status')}）" if d.get("czsc_status") != "ok" else "双 0（两侧均无点）"
        else:
            one = "；".join(f"{k}×{v}" for k, v in sorted(kinds.items()))
        tickets.append({
            "code": d["code"],
            "bars": d.get("_bars", 0),
            "own_pts": len(L4["own"]),
            "czsc_pts": len(L4["czsc"]),
            "matched": len(L4["matched"]),
            "misses": len(attr),
            "own_latest": max((p[0] for p in L4["own"]), default=None),
            "verdict_layer": d.get("verdict_layer"),
            "first_diff_layer": d.get("first_diff_layer"),
            "one_liner": one,
            "czsc_status": d.get("czsc_status"),
        })
    tickets.sort(key=lambda t: (VERDICT_ORDER.index(t["verdict_layer"])
                                if t["verdict_layer"] in VERDICT_ORDER else 99, t["code"]))

    # czsc 侧点逐票探针（A4）
    probes = []
    for d in docs:
        L4 = d["layers"]["L4_points"]
        if not L4["czsc"]:
            continue
        attr_by_d = {a["d"]: a for a in d.get("attribution", []) if a["side"] == "czsc"}
        for p in L4["czsc"]:
            a = attr_by_d.get(p[0])
            near, delta = nearest_own(p[0], L4["own"])
            probes.append({
                "code": d["code"],
                "d": p[0],
                "price": p[1],
                "direction": p[2],
                "own_pt_n": len(L4["own"]),
                "own_latest": max((q[0] for q in L4["own"]), default=None),
                "own_same_window": None if near is None else f"{near[0]} @{near[1]}（相隔 {delta} 自然日）",
                "own_same_date": any(q[0] == p[0] for q in L4["own"]),
                "layer": a["layer"] if a else None,
                "why": a["why"] if a else None,
            })

    # why 样本（A3 可回溯）：首个 L0、首个边界外扩、首个 czsc 侧
    def first(pred):
        for d in docs:
            for a in d.get("attribution", []):
                if pred(a):
                    return {"code": d["code"], "d": a["d"], "price": a["price"],
                            "side": a["side"], "layer": a["layer"], "why": a["why"],
                            "local_l0_dates": a.get("local_l0_dates")}
        return None

    samples = [s for s in [
        first(lambda a: a["layer"] == "L0"),
        first(lambda a: "边界外扩" in a["why"]),
        first(lambda a: a["side"] == "czsc"),
    ] if s]

    src_max_mtime = max(
        (p.stat().st_mtime for p in S2_DIR.glob("reconcile_*.json")), default=0
    )

    own_dates = [p[0] for d in docs for p in d["layers"]["L4_points"]["own"]]
    czsc_dates = Counter(p[0] for d in docs for p in d["layers"]["L4_points"]["czsc"])

    return OrderedDict([
        ("source_dir", str(S2_DIR)),
        ("source_max_mtime", datetime.fromtimestamp(src_max_mtime).strftime("%Y-%m-%d %H:%M:%S")),
        ("n_files", total),
        ("status", dict(status)),
        ("czsc_status", dict(czsc_status)),
        ("verdict_layer", {k: verdict.get(k, 0) for k in VERDICT_ORDER}),
        ("verdict_layer_pct", {k: pct(verdict.get(k, 0), total) for k in VERDICT_ORDER}),
        ("points", {"own": own_pts, "czsc": czsc_pts, "matched": matched, "misses": attr_total}),
        ("own_point_latest", max(own_dates) if own_dates else None),
        ("own_points_after_2026_09_01", sum(1 for x in own_dates if x >= "2026-09-01")),
        ("czsc_point_date_hist", dict(sorted(czsc_dates.items()))),
        ("attribution", {
            "total": attr_total,
            "by_layer": dict(attr_layer),
            "by_side": dict(attr_side),
            "matrix": {f"{s}/{l}": n for (s, l), n in sorted(attr_matrix.items())},
        }),
        ("layers_key_coverage", key_cov),
        ("layers_key_nonempty", nonempty),
        ("layers_extra_keys", extra_keys),
        ("attribution_count_mismatch_docs", mismatched_docs),
        ("czsc_points", probes),
        ("samples", samples),
        ("tickets", tickets),
    ])


def render_md(s: dict) -> str:
    out = []
    w = out.append

    w("## A1 全样本对账总表（39 票，按 verdict_layer 排序）\n")
    w("| 票 | 有效 bar | own 点数 | czsc 点数 | 匹配 | 失配数 | verdict_layer | 首差层 | 一句话归因 |")
    w("|---|---:|---:|---:|---:|---:|---|---|---|")
    for t in s["tickets"]:
        w(f"| {t['code']} | {t['bars']} | {t['own_pts']} | {t['czsc_pts']} | {t['matched']} | "
          f"{t['misses']} | {t['verdict_layer']} | {t['first_diff_layer']} | {t['one_liner']} |")
    p = s["points"]
    w(f"| **合计** | — | **{p['own']}** | **{p['czsc']}** | **{p['matched']}** | "
      f"**{p['misses']}** | — | — | — |\n")

    w("## A2 verdict_layer 直方图\n")
    w("| verdict_layer | 票数 | 占比 | 票 |")
    w("|---|---:|---:|---|")
    by_layer = {}
    for t in s["tickets"]:
        by_layer.setdefault(t["verdict_layer"], []).append(t["code"])
    for k in VERDICT_ORDER:
        n = s["verdict_layer"].get(k, 0)
        if not n:
            continue
        codes = "、".join(c.replace("sz.", "").replace("sh.", "") for c in by_layer.get(k, []))
        w(f"| {k} | {n} | {s['verdict_layer_pct'][k]} | {codes} |")
    w(f"| **合计** | **{s['n_files']}** | **100.0%** | — |\n")

    a = s["attribution"]
    w("## A3 失配点归因层分布\n")
    w(f"合计 **{a['total']}** 个失配点（own 独有 {p['own'] - p['matched']} / czsc 独有 "
      f"{p['czsc'] - p['matched']}，匹配 {p['matched']}）。\n")
    w("| 侧 | L0 | L1 | 合计 |")
    w("|---|---:|---:|---:|")
    for side in ("own", "czsc"):
        l0 = a["matrix"].get(f"{side}/L0", 0)
        l1 = a["matrix"].get(f"{side}/L1", 0)
        w(f"| {side} | {l0} | {l1} | {a['by_side'].get(side, 0)} |")
    w(f"| **合计** | **{a['by_layer'].get('L0', 0)}** | **{a['by_layer'].get('L1', 0)}** | **{a['total']}** |\n")

    w("### why 原文摘录（可回溯样本）\n")
    for x in s["samples"]:
        w(f"- **{x['code']}** `{x['d']} @{x['price']}`（{x['side']} / {x['layer']}）：{x['why']}")
        if x.get("local_l0_dates"):
            w(f"  - `local_l0_dates` = {x['local_l0_dates']}")
    w("")

    w("## A4 czsc 侧点逐票探针\n")
    w("| 票 | czsc 点（日期/方向/价格） | own 点数 | own 最晚点 | own 同窗口点 | 归因层 | 归因 why |")
    w("|---|---|---:|---|---|---|---|")
    for x in s["czsc_points"]:
        own_txt = "**同日期** " + x["own_same_window"] if x["own_same_date"] else (
            "无；最近 " + x["own_same_window"] if x["own_same_window"] else "无（该票 own 0 点）")
        w(f"| {x['code']} | {x['d']} / {x['direction']} / {x['price']} | {x['own_pt_n']} | "
          f"{x['own_latest'] or '—'} | {own_txt} | {x['layer'] or '—'} | {x['why'] or '—'} |")
    w("")
    w(f"czsc 点日期分布：{s['czsc_point_date_hist']}；39 票 own 点最晚 {s['own_point_latest']}，"
      f"2026-09-01 及之后落点 {s['own_points_after_2026_09_01']} 个。\n")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="S2 对账产物只读汇总")
    ap.add_argument("--s2-dir", default=str(S2_DIR))
    ap.add_argument("--write", action="store_true", help="写 s2_summary.md / s2_summary.json")
    args = ap.parse_args(argv)

    s2_dir = Path(args.s2_dir)
    docs = load_docs(s2_dir)
    if not docs:
        print(f"未找到 reconcile_*.json: {s2_dir}", file=sys.stderr)
        return 2

    summary = summarize(docs)
    md = render_md(summary)
    print(md)
    print(f"[summary] files={summary['n_files']} verdict={summary['verdict_layer']} "
          f"points={summary['points']} attribution={summary['attribution']['by_layer']}",
          file=sys.stderr)

    if args.write:
        (s2_dir / "s2_summary.md").write_text(md, encoding="utf-8")
        (s2_dir / "s2_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[write] {s2_dir / 's2_summary.md'} / {s2_dir / 's2_summary.json'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
