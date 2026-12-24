# -*- coding: utf-8 -*-
"""一次性修复脚本：全市场重刷 screen_cache 的 v 单位（baostock 源票被放大 100 倍问题）。

施工单 §2.3：
  - 逐票用 baostock 判定乘数 mult（ratio = baostock_volume / parquet_vol）。
  - 对每行 v，若 v != vol*mult 则重写 o/c/v/a，保证幂等（第二次运行 changed=0）。
  - 保留 schema=2，原子写。

用法：
  python private_ext/rewrite_v_units.py [--codes sh.688188,sh.600000,sz.300239] [--dry-run]
  无 --codes 时全市场（从 screen_cache 文件名推导）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCREEN_CACHE_DIR = ROOT / "data" / "screen_cache"
OHLCV_DIR = ROOT / "data" / "ohlcv"
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "private_ext") not in sys.path:
    sys.path.insert(0, str(ROOT / "private_ext"))

import pandas as pd  # noqa: E402


def path_of(code: str) -> Path:
    return OHLCV_DIR / (code.replace(".", "_") + ".parquet")


_BS_LOCK = threading.Lock()


def probe_last_vol(parquet_path: Path) -> tuple[str | None, float | None]:
    """返回 (last_dt, last_vol)。"""
    try:
        df_probe = pd.read_parquet(parquet_path, columns=["dt", "vol"])
    except Exception as exc:  # noqa: BLE001
        print(f"[detect] 读 parquet 失败 {exc}", flush=True)
        return None, None
    df_probe = df_probe.dropna(subset=["vol"])
    df_probe = df_probe[df_probe["vol"] > 0]
    if df_probe.empty:
        return None, None
    return str(df_probe["dt"].iloc[-1])[:10], float(df_probe["vol"].iloc[-1])


def query_baostock_vol(code: str, day: str) -> tuple[float | None, int]:
    """单日 baostock volume（股）。返回 (bv, error_code)。调用方需持有 _BS_LOCK 且已 login。"""
    import baostock as bs

    try:
        rs = bs.query_history_k_data_plus(
            code, "date,volume", start_date=day, end_date=day,
            frequency="d", adjustflag="3",
        )
        bv = None
        while rs.next():
            row = rs.get_row_data()
            if row and len(row) > 1 and row[1]:
                bv = float(row[1])
        return bv, int(rs.error_code)
    except Exception as exc:  # noqa: BLE001
        print(f"[detect] {code} baostock 查询异常 {exc}", flush=True)
        return None, -1


def _resolve_mult(code: str, parquet_path: Path) -> float:
    """单票判定乘数。查询失败（非0码/异常）返回 None 由调用方重试。"""
    last_dt, last_vol = probe_last_vol(parquet_path)
    if last_dt is None or last_vol is None:
        return 100.0
    bv, err = query_baostock_vol(code, last_dt)
    if err != 0:
        return -1.0  # 查询失败信号，需重连重试
    if bv and last_vol:
        ratio = bv / last_vol
        if abs(ratio - 1.0) < 0.05:
            return 1.0
        if abs(ratio - 100.0) < 5.0:
            return 100.0
        print(f"[detect] {code} 单位判定异常 ratio={ratio:.3f}，默认×100", flush=True)
        return 100.0
    print(f"[detect] {code} 无 baostock 对照，默认×100", flush=True)
    return 100.0


def detect_mult(code: str, parquet_path: Path) -> float:
    """用 baostock 逐票判定乘数。ratio≈1→1.0（股）；ratio≈100→100.0（手）；异常默认 100.0。"""
    import baostock as bs

    with _BS_LOCK:
        bs.login()
        try:
            m = _resolve_mult(code, parquet_path)
        finally:
            bs.logout()
    return 100.0 if m < 0 else m


def detect_mult_batch(codes: list[str], on_progress=None, chunk: int = 200) -> dict[str, float]:
    """分块会话批量逐票判定（baostock 单会话串行）。每 chunk 票重连，失败票重连重试一次。"""
    import baostock as bs

    result: dict[str, float] = {}
    with _BS_LOCK:
        total = len(codes)
        idx = 0
        while idx < total:
            # 每 chunk 重新 login，规避 baostock 长会话被服务端静默断开
            bs.login()
            try:
                for j in range(chunk):
                    if idx >= total:
                        break
                    code = codes[idx]
                    m = _resolve_mult(code, path_of(code))
                    if m < 0:
                        # 会话疑似失效：重连重试一次
                        bs.logout()
                        bs.login()
                        m = _resolve_mult(code, path_of(code))
                    if m < 0:
                        print(f"[detect] {code} 重连后仍失败，默认×100", flush=True)
                        m = 100.0
                    result[code] = m
                    idx += 1
                    if on_progress and idx % 100 == 0:
                        on_progress(idx, total)
            finally:
                bs.logout()
    return result


def list_codes() -> list[str]:
    codes = []
    for p in SCREEN_CACHE_DIR.glob("*.json"):
        ex, _, num = p.stem.partition("_")
        if ex in ("sh", "sz") and len(num) == 6:
            codes.append(f"{ex}.{num}")
    return sorted(codes)


def rewrite_one(code: str, mult: float, dry_run: bool) -> tuple[str, bool, int, float]:
    """返回 (code, changed, nrows, mult)。"""
    ex, _, num = code.partition(".")
    json_path = SCREEN_CACHE_DIR / f"{ex}_{num}.json"
    if not json_path.exists():
        return code, False, 0, 0.0
    parquet_path = path_of(code)
    if not parquet_path.exists():
        print(f"[skip] {code} parquet 缺失", flush=True)
        return code, False, 0, 0.0
    df = pd.read_parquet(parquet_path, columns=["dt", "open", "close", "vol"])
    src: dict[str, tuple] = {}
    for row in df.itertuples(index=False):
        stamp = str(getattr(row, "dt"))[:10]
        o = getattr(row, "open")
        c = getattr(row, "close")
        v = getattr(row, "vol")
        if o is None or c is None or pd.isna(o) or pd.isna(c):
            continue
        src[stamp] = (float(o), float(c), 0.0 if v is None or pd.isna(v) else float(v) * mult)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    rows = payload.get("rows") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return code, False, 0, mult
    changed = False
    for r in rows:
        if not isinstance(r, dict):
            continue
        got = src.get(str(r.get("d"))[:10])
        if not got:
            continue
        new_v = got[2]
        if r.get("v") != new_v:
            r["o"], r["c"], r["v"] = got[0], got[1], new_v
            r["a"] = got[1] * (new_v or 0.0)
            changed = True
    if changed and not dry_run:
        payload["rows"] = rows
        payload["schema"] = 2
        tmp = json_path.with_name(f"{json_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, json_path)
    return code, changed, len(rows), mult


def main() -> None:
    ap = argparse.ArgumentParser(description="全市场重刷 screen_cache v 单位")
    ap.add_argument("--codes", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    codes = [c.strip() for c in args.codes.split(",") if c.strip()] or list_codes()
    print(f"[rewrite] codes={len(codes)} workers={args.workers} dry_run={args.dry_run}", flush=True)
    t0 = time.time()

    def _prog(i, total):
        print(f"[detect {i}/{total}] {time.time() - t0:.0f}s", flush=True)

    print("[detect] 阶段1：baostock 逐票判定单位（单会话串行）...", flush=True)
    mult_map = detect_mult_batch(codes, on_progress=_prog)
    print(f"[detect done] 判定 {len(mult_map)} 票，耗时 {time.time() - t0:.0f}s", flush=True)

    changed_codes = 0
    unchanged_codes = 0
    total_rows = 0
    mult_dist: dict[int, int] = {}
    lock = threading.Lock()

    def work(code: str):
        try:
            return rewrite_one(code, mult_map.get(code, 100.0), args.dry_run)
        except Exception as exc:  # noqa: BLE001
            print(f"[rewrite-fail] {code}: {exc}", flush=True)
            return code, False, 0, 0.0

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(work, code): code for code in codes}
        done = 0
        for fut in as_completed(futures):
            code, changed, nrows, mult = fut.result()
            done += 1
            with lock:
                total_rows += nrows
                if changed:
                    changed_codes += 1
                else:
                    unchanged_codes += 1
                mult_dist[round(mult)] = mult_dist.get(round(mult), 0) + 1
            if done % 200 == 0 or done == len(codes):
                print(f"[rewrite {done}/{len(codes)}] changed={changed_codes} "
                      f"unchanged={unchanged_codes} {time.time() - t0:.0f}s", flush=True)
    print(f"[rewrite done] codes={len(codes)} changed={changed_codes} "
          f"unchanged={unchanged_codes} rows={total_rows} mult_dist={mult_dist} "
          f"elapsed={time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
