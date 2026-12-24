# -*- coding: utf-8 -*-
"""CLI：python -m chan_struct --code sh.600671 [--refresh] [--out <dir>] [--points] [--params '<json>']

工作目录可为 private_ext（`python -m chan_struct`），也可从项目根运行
`python -m private_ext.chan_struct`；入口内自行注入 sys.path。

输出：结构化文本表 + docs/verify/chan_s0/<code>.json（--out 可覆盖）。
      加 --points 走 S1：输出结构点表 + docs/verify/chan_s1/<code>.json。
取数失败 / 有效交易日不足 → stderr 明确报错，退出码非 0，不打 traceback。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

_ROOT = Path(__file__).resolve().parents[2]

try:
    from .build import InsufficientBars, build_skeleton
    from .fetch import load_or_fetch
    from .points import find_structural_points
except ImportError:  # 直接以脚本方式运行
    sys.path.insert(0, str(_ROOT / "private_ext"))
    from chan_struct.build import InsufficientBars, build_skeleton  # type: ignore
    from chan_struct.fetch import load_or_fetch  # type: ignore
    from chan_struct.points import find_structural_points  # type: ignore

DEFAULT_OUT = _ROOT / "docs" / "verify" / "chan_s0"
DEFAULT_POINTS_OUT = _ROOT / "docs" / "verify" / "chan_s1"


def _write_json(out_dir: Path, code: str, payload: Dict[str, Any]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{code.replace('.', '_')}.json"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def _print_table(payload: Dict[str, Any]) -> None:
    bars = payload.get("bars") or {}
    print(f"=== chan_struct S0 | {payload['code']} ===")
    if payload.get("status") != "ok":
        print(f"status: {payload.get('status')} | error: {payload.get('error')}")
        return
    print(
        f"bars: valid={bars['valid']} excluded_suspended={bars['excluded_suspended']} "
        f"total={bars['total_rows']} [{bars['first_d']} .. {bars['last_d']}]"
    )
    cz = payload["czsc"]
    print(f"czsc {cz['version']} freq={cz['freq']}: fx={cz['fx']} bi={cz['bi']} zs={cz['zs']}")
    lb = cz.get("last_bi")
    if lb:
        print(
            f"  last_bi {lb['sdt']} .. {lb['edt']} dir={lb['direction']} "
            f"end={lb['end_price']} (high={lb['high']} low={lb['low']})"
        )
    seg = payload["own_seg"]
    print(f"own_seg({seg['source']}): pens={seg['pens_count']} points={seg['count']}")
    print(f"{'idx':>6} {'date':10} {'type':>4} {'price':>9}")
    for p in seg["points"]:
        print(f"{p['idx']:>6} {p['d']:10} {p['type']:>4} {p['price']:>9.2f}")
    cross = payload["cross"]
    print(
        f"cross: last_bi_edt={cross['last_bi_edt']} last_seg={cross['last_seg']} "
        f"same_date={cross['same_date']} price_diff={cross['price_diff']}"
    )
    cache = payload["cache"]
    print(
        f"cache: hit={cache['hit']} network={cache['network']} "
        f"fetched_at={cache['fetched_at']} elapsed_ms={cache['elapsed_ms']}"
    )


def _print_points(payload: Dict[str, Any]) -> None:
    print(f"=== chan_struct S1 | {payload['code']} ===")
    centers = payload["centers"]
    counts = {"touch": 0, "up": 0, "down": 0}
    for c in centers:
        head = c["dir_vs_prev"]
        if head in counts:
            counts[head] += 1
    print(f"centers: {len(centers)} (touch {counts['touch']} / up {counts['up']} / down {counts['down']})")
    print(f"trends: {len(payload['trends'])}")
    if not payload["points"]:
        print("points: 0")
    for p in payload["points"]:
        eb, xb = p["entry_bi"], p["exit_bi"]
        print(
            f"[point {p['id']}] {p['kind']} {p['direction']} {p['d']} @ {p['price']:.2f}"
            f"  confirmed={p['confirmed']}"
        )
        print(f"          centers{p['centers']}  entry {eb['sdt']}→{eb['edt']} power={eb['power']:.2f}")
        side = "new_low" if p["direction"] == "down" else "new_high"
        print(
            f"                             exit  {xb['sdt']}→{xb['edt']} power={xb['power']:.2f}"
            f" ratio={p['power']['ratio']:.3f} {side}={p['new_extreme']}"
        )
    for s in payload["skipped"]:
        print(f"skipped: trend#{s['trend_id']} center{s['center_last']} {s['why']}")


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chan_struct", description="缠论结构线 S0 接水管 / S1 结构点")
    parser.add_argument("--code", required=True, help="baostock 代码，如 sh.600671")
    parser.add_argument("--refresh", action="store_true", help="强制重拉，忽略缓存")
    parser.add_argument("--out", default=None, help="JSON 输出目录（缺省 S0=chan_s0 / S1=chan_s1）")
    parser.add_argument("--points", action="store_true", help="S1：只输出结构点（趋势终结）")
    parser.add_argument("--params", default=None, help='S1 参数 JSON，如 \'{"divergence_ratio":0.5}\'')
    args = parser.parse_args(argv)

    params = None
    if args.params:
        try:
            params = json.loads(args.params)
        except json.JSONDecodeError as exc:
            print(f"ERROR: --params 不是合法 JSON: {exc}", file=sys.stderr)
            return 3
        if not isinstance(params, dict):
            print("ERROR: --params 必须是 JSON 对象", file=sys.stderr)
            return 3

    out_dir = Path(args.out) if args.out else (DEFAULT_POINTS_OUT if args.points else DEFAULT_OUT)
    t0 = time.perf_counter()
    try:
        rows, meta = load_or_fetch(args.code, refresh=args.refresh)
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        payload = {"code": args.code, "status": "fetch_error", "error": err}
        print(f"ERROR: {err}", file=sys.stderr)
        print(f"error json: {_write_json(out_dir, args.code, payload)}", file=sys.stderr)
        return 1

    if args.points:
        try:
            points_payload = find_structural_points(rows, code=args.code, params=params)
        except InsufficientBars as exc:
            payload = {
                "code": args.code,
                "status": "insufficient_bars",
                "error": str(exc),
                "cache": meta,
            }
            path = _write_json(out_dir, args.code, payload)
            print(f"ERROR: {exc}", file=sys.stderr)
            print(f"error json: {path}", file=sys.stderr)
            return 2
        except (ValueError, RuntimeError) as exc:
            print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 3
        path = _write_json(out_dir, args.code, points_payload)
        _print_points(points_payload)
        print(f"json: {path}")
        return 0

    try:
        skeleton = build_skeleton(rows, code=args.code)
    except InsufficientBars as exc:
        payload = {
            "code": args.code,
            "status": "insufficient_bars",
            "error": str(exc),
            "cache": meta,
        }
        path = _write_json(out_dir, args.code, payload)
        print(f"ERROR: {exc}", file=sys.stderr)
        print(f"error json: {path}", file=sys.stderr)
        return 2

    payload = {
        "code": args.code,
        "status": "ok",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": {
            "data": "baostock daily, adjustflag=3(不复权)",
            "czsc": "1.0.2",
            "own_seg": "private_ext/p21_engine/chan_struct.py: pens + seg_strict",
        },
        "cache": meta,
        "elapsed_ms_total": round((time.perf_counter() - t0) * 1000, 1),
        **skeleton,
    }
    path = _write_json(out_dir, args.code, payload)
    _print_table(payload)
    print(f"json: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
