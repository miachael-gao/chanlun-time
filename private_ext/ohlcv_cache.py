# -*- coding: utf-8 -*-
"""独立 OHLCV 日线缓存 / 历史数据补全工具（2026-11-14 首建，2026-11-25 转型）。

现状（完整统一方案）：
  screen_cache 行字段已升级为 d/o/h/l/c/v/a/t（完整 OHLCV），结构分直接读它，
  每日随选股扫描 updating 阶段增量更新，不再依赖本模块单独跑批。
  本模块保留两个用途：
    1) --enrich-screen-cache：一次性把已有 data/ohlcv parquet 的开/收/量/额
       合并进 screen_cache（旧缓存迁移）；
    2) --build：首次全量构建 data/ohlcv parquet（新环境/深历史兜底）。

数据源（--source）：
  tencent（默认）：web.ifzq.gtimg.cn 日线，不复权 day 字段，无登录、可并发，约 0.3s/4年窗
  baostock：与选股同源（adjustflag=3），但单会话串行、实测约 12s/票，仅在 tencent 不可用时用

口径：
  - 不复权。tencent 的 day 实测与 baostock adjustflag=3 同价（sz.002204 2026-11-13 low=4.67）
  - 字段 date/open/high/low/close/volume/amount
  - 停牌日 tencent 不返回，等价于已过滤；baostock 源保留 tradestatus 列
  - amount：tencent 不提供成交额，落盘为 close*volume 估算值（仅占位，不参与结构判定）

存储：data/ohlcv/<sh|sz>_<6位>.parquet（每票一个文件，pyarrow）

用法：
  python -m private_ext.ohlcv_cache --build                    # 全市场增量构建
  python -m private_ext.ohlcv_cache --build --limit 20         # 先试 20 只
  python -m private_ext.ohlcv_cache --build --workers 8        # 并发（tencent 源）
  python -m private_ext.ohlcv_cache --build --source baostock  # 回落 baostock
  python -m private_ext.ohlcv_cache --codes sz.002204,sz.300349
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
OHLCV_DIR = DATA_DIR / "ohlcv"
SCREEN_CACHE_DIR = DATA_DIR / "screen_cache"
TASK_DIR = DATA_DIR / "screen_tasks"

START_DATE = "2005-01-01"
CHUNK_YEARS = 4
CHUNK_LIMIT = 2000

if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def path_of(code: str) -> Path:
    return OHLCV_DIR / (code.replace(".", "_") + ".parquet")


def list_codes_from_screen_cache() -> List[str]:
    """选股缓存的代码即全市场池（~5100 只），不再单独拉 universe。"""
    codes = []
    for p in SCREEN_CACHE_DIR.glob("*.json"):
        ex, _, num = p.stem.partition("_")
        if ex in ("sh", "sz") and len(num) == 6:
            codes.append(f"{ex}.{num}")
    return sorted(codes)


def default_end() -> str:
    """优先用最近一次选股任务的数据日，避免非交易日全量重拉。"""
    try:
        files = sorted(TASK_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]
        asofs = []
        for p in files:
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            asof = (data.get("result") or {}).get("asof") or data.get("asof")
            if asof:
                asofs.append(str(asof)[:10])
        if asofs:
            return max(asofs)
    except Exception:
        pass
    return _dt.date.today().isoformat()


def _read_last_date(path: Path) -> Optional[str]:
    try:
        import pyarrow.parquet as pq

        table = pq.read_table(path, columns=["dt"])
        if table.num_rows == 0:
            return None
        return str(table.column("dt")[-1].as_py())[:10]
    except Exception:
        return None


# ---------------- tencent 源 ----------------

def _tencent_symbol(code: str) -> str:
    return code.replace(".", "")


def fetch_one_tencent(code: str, start: str, end: str) -> List[Dict[str, object]]:
    from urllib.request import Request, urlopen

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        ),
        "Referer": "https://gu.qq.com/",
    }
    sym = _tencent_symbol(code)
    y0, y1 = int(start[:4]), int(end[:4])
    merged: Dict[str, List[object]] = {}
    year = y0
    while year <= y1:
        seg_start = f"{year}-01-01"
        seg_end = f"{min(year + CHUNK_YEARS - 1, y1)}-12-31"
        url = (
            "https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param="
            f"{sym},day,{seg_start},{seg_end},{CHUNK_LIMIT}"
        )
        payload = json.loads(urlopen(Request(url, headers=headers), timeout=20).read().decode("utf-8"))
        node = (payload.get("data") or {}).get(sym)
        if not isinstance(node, dict):
            raise RuntimeError(f"{code} 公开行情源拒绝或返回异常")
        for row in node.get("day") or []:
            stamp = str(row[0])[:10]
            if stamp <= end:
                merged[stamp] = row
        year += CHUNK_YEARS

    out: List[Dict[str, object]] = []
    for stamp in sorted(merged):
        row = merged[stamp]
        if len(row) < 6:
            continue
        close = float(row[2])
        vol = float(row[5])
        out.append({
            "dt": stamp,
            "open": float(row[1]),
            "high": float(row[3]),
            "low": float(row[4]),
            "close": close,
            "vol": vol,
            "amount": close * vol,
            "t": "1",
        })
    return out


# ---------------- baostock 源 ----------------

BAOSTOCK_FIELDS = "date,open,high,low,close,volume,amount,tradestatus"


def fetch_one_baostock(code: str, start: str, end: str) -> List[Dict[str, object]]:
    import baostock as bs
    from chanlun_visual.baostock_gate import IO_TIMEOUT, gate as bs_gate

    with bs_gate.io(max(30.0, IO_TIMEOUT)):
        rs = bs.query_history_k_data_plus(
            code, BAOSTOCK_FIELDS, start_date=start, end_date=end,
            frequency="d", adjustflag="3",
        )
        if rs.error_code != "0":
            raise RuntimeError(f"{code} query failed: {rs.error_code} {rs.error_msg}")
        out: List[Dict[str, object]] = []
        while rs.next():
            r = rs.get_row_data()
            if not r[0]:
                continue
            out.append({
                "dt": r[0],
                "open": float(r[1]) if r[1] else None,
                "high": float(r[2]) if r[2] else None,
                "low": float(r[3]) if r[3] else None,
                "close": float(r[4]) if r[4] else None,
                "vol": float(r[5]) if r[5] else 0.0,
                "amount": float(r[6]) if r[6] else 0.0,
                "t": r[7] if len(r) > 7 and r[7] else "1",
            })
    return out


# ---------------- 读写 ----------------

def write_one(code: str, rows: List[Dict[str, object]]) -> Path:
    import pandas as pd

    OHLCV_DIR.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows)
    df["dt"] = pd.to_datetime(df["dt"])
    for col in ("open", "high", "low", "close", "vol", "amount"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    path = path_of(code)
    df.to_parquet(path, index=False)
    return path


def load(code: str, traded_only: bool = True) -> "pd.DataFrame":
    """读单票 OHLCV；traded_only=True 时剔除停牌 bar（与选股口径一致）。"""
    import pandas as pd

    path = path_of(code)
    if not path.exists():
        raise FileNotFoundError(f"OHLCV 缓存缺失：{path}")
    df = pd.read_parquet(path)
    if traded_only and "t" in df.columns:
        df = df[df["t"].astype(str) == "1"]
    return df.reset_index(drop=True)


def build(codes: Iterable[str], start: str = START_DATE, end: str = "",
          source: str = "tencent", force: bool = False, limit: int = 0,
          workers: int = 8, log_every: int = 100) -> Dict[str, object]:
    codes = list(codes)
    if limit:
        codes = codes[:limit]
    end = end or default_end()
    stats: Dict[str, object] = {"total": len(codes), "ok": 0, "skip": 0, "fail": 0, "rows": 0}
    failed: List[str] = []

    todo = []
    for code in codes:
        path = path_of(code)
        if path.exists() and not force:
            last = _read_last_date(path)
            if last and last >= end:
                stats["skip"] = int(stats["skip"]) + 1
                continue
        todo.append(code)

    fetch = fetch_one_tencent if source == "tencent" else fetch_one_baostock
    t0 = time.time()
    done = 0

    def work(code: str):
        rows = fetch(code, start, end)
        if not rows:
            raise RuntimeError("empty rows")
        write_one(code, rows)
        return len(rows)

    if workers <= 1 or source == "baostock":
        token = None
        try:
            if source == "baostock":
                from chanlun_visual.baostock_gate import IO_TIMEOUT, gate as bs_gate

                token = bs_gate.acquire("ohlcv_cache:build", timeout=IO_TIMEOUT * 6)
            for code in todo:
                try:
                    n = work(code)
                    stats["ok"] = int(stats["ok"]) + 1
                    stats["rows"] = int(stats["rows"]) + n
                except Exception as exc:  # noqa: BLE001 - 单票失败不中断整批
                    stats["fail"] = int(stats["fail"]) + 1
                    failed.append(code)
                    print(f"[fail] {code}: {exc}", flush=True)
                done += 1
                if log_every and done % log_every == 0:
                    print(f"[{done}/{len(todo)}] ok={stats['ok']} fail={stats['fail']} "
                          f"{time.time() - t0:.0f}s", flush=True)
        finally:
            if token is not None:
                bs_gate.release(token)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(work, code): code for code in todo}
            for fut in as_completed(futures):
                code = futures[fut]
                try:
                    n = fut.result()
                    stats["ok"] = int(stats["ok"]) + 1
                    stats["rows"] = int(stats["rows"]) + n
                except Exception as exc:  # noqa: BLE001
                    stats["fail"] = int(stats["fail"]) + 1
                    failed.append(code)
                    print(f"[fail] {code}: {exc}", flush=True)
                done += 1
                if log_every and done % log_every == 0:
                    print(f"[{done}/{len(todo)}] ok={stats['ok']} fail={stats['fail']} "
                          f"{time.time() - t0:.0f}s", flush=True)

    stats["failed_codes"] = failed
    return stats


def enrich_screen_cache(codes: Iterable[str], workers: int = 8,
                        log_every: int = 200) -> Dict[str, object]:
    """一次性迁移：把 data/ohlcv 的 open/close/volume/amount 合并进 data/screen_cache。

    完整统一方案（2026-11-25）后 screen_cache 行字段为 d/o/h/l/c/v/a/t，结构分直接读它。
    本函数只补齐旧缓存缺失的 o/c/v/a，保留原有 d/h/l/t 不动（h/l 是选股口径基准）。
    volume：逐票用 baostock 判定单位（ratio = baostock_volume / parquet_vol）。
      ratio≈1 → parquet 已是股 → mult=1；ratio≈100 → parquet 是手 → mult=100；
      异常保留默认 100（与原行为一致，保守）。禁止仅凭 sh_688* 前缀假设。
    幂等：已带 o/c 的行原样保留，可重复执行。
    """
    import threading

    codes = list(codes)
    stats: Dict[str, object] = {"total": len(codes), "ok": 0, "skip": 0, "fail": 0,
                                "rows": 0, "filled": 0}
    lock = threading.Lock()
    done = 0
    t0 = time.time()

    def work(code: str) -> None:
        ex, _, num = code.partition(".")
        json_path = SCREEN_CACHE_DIR / f"{ex}_{num}.json"
        if not json_path.exists():
            raise FileNotFoundError(f"screen_cache 缺失：{json_path.name}")
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        rows = payload.get("rows") if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or not rows:
            raise ValueError("screen_cache 为空")
        need = [r for r in rows if isinstance(r, dict) and (
            r.get("o") is None or r.get("c") is None or "o" not in r or "c" not in r)]
        if not need:
            with lock:
                stats["skip"] = int(stats["skip"]) + 1
            return
        import pandas as pd

        parquet_path = path_of(code)
        if not parquet_path.exists():
            raise FileNotFoundError("ohlcv parquet 缺失，无法补开/收盘价")
        # 逐票单位判定：baostock 最近一日真实 volume（股）/ parquet 同日 vol
        df_probe = pd.read_parquet(parquet_path, columns=["dt", "vol"])
        df_probe = df_probe.dropna(subset=["vol"])
        df_probe = df_probe[df_probe["vol"] > 0]
        mult = 100.0  # 默认手→股（与原行为一致，保守）
        if not df_probe.empty:
            last_dt = str(df_probe["dt"].iloc[-1])[:10]
            last_vol = float(df_probe["vol"].iloc[-1])
            try:
                import baostock as bs
                bs.login()
                try:
                    rs = bs.query_history_k_data_plus(
                        code, "date,volume", start_date=last_dt, end_date=last_dt,
                        frequency="d", adjustflag="3",
                    )
                    bv = None
                    while rs.next():
                        row = rs.get_row_data()
                        if row and len(row) > 1 and row[1]:
                            bv = float(row[1])
                finally:
                    bs.logout()
                if bv and last_vol:
                    ratio = bv / last_vol
                    if abs(ratio - 1.0) < 0.05:
                        mult = 1.0      # 已是股
                    elif abs(ratio - 100.0) < 5.0:
                        mult = 100.0    # 手→股
                    else:
                        print(f"[enrich] {code} 单位判定异常 ratio={ratio:.3f}，默认×100", flush=True)
            except Exception as exc:  # noqa: BLE001 - baostock 判定失败不阻断单票
                print(f"[enrich] {code} 单位判定失败 {exc}，默认×100", flush=True)

        df = pd.read_parquet(parquet_path, columns=["dt", "open", "close", "vol", "amount"])
        src: Dict[str, tuple] = {}
        for row in df.itertuples(index=False):
            stamp = str(getattr(row, "dt"))[:10]
            o = getattr(row, "open")
            c = getattr(row, "close")
            v = getattr(row, "vol")
            if o is None or c is None or pd.isna(o) or pd.isna(c):
                continue
            src[stamp] = (float(o), float(c), 0.0 if v is None or pd.isna(v) else float(v) * mult)
        filled = 0
        missing = 0
        for r in rows:
            if not isinstance(r, dict):
                continue
            if r.get("o") is not None and r.get("c") is not None:
                continue
            got = src.get(str(r.get("d"))[:10])
            if not got:
                missing += 1
                continue
            r["o"], r["c"], r["v"] = got
            r["v"] = r["v"] or None
            r["a"] = got[1] * (r["v"] or 0.0)
            filled += 1
        if filled:
            payload["rows"] = rows
            payload["schema"] = 2
            tmp = json_path.with_name(f"{json_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, json_path)
        with lock:
            stats["ok"] = int(stats["ok"]) + 1
            stats["rows"] = int(stats["rows"]) + len(rows)
            stats["filled"] = int(stats["filled"]) + filled
            if missing:
                stats["fail"] = int(stats["fail"]) + (1 if filled == 0 else 0)
                if filled and missing:
                    print(f"[enrich] {code} 部分日期无 parquet 对照：缺 {missing} 行", flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(work, code): code for code in codes}
        for fut in as_completed(futures):
            code = futures[fut]
            try:
                fut.result()
            except Exception as exc:  # noqa: BLE001 - 单票失败不中断整批
                with lock:
                    stats["fail"] = int(stats["fail"]) + 1
                print(f"[enrich-fail] {code}: {exc}", flush=True)
            done += 1
            if log_every and done % log_every == 0:
                print(f"[enrich {done}/{len(codes)}] ok={stats['ok']} skip={stats['skip']} "
                      f"fail={stats['fail']} filled={stats['filled']} {time.time() - t0:.0f}s",
                      flush=True)
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="独立 OHLCV 日线缓存")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--enrich-screen-cache", action="store_true",
                    help="把已有 parquet 的开/收/量/额合并进 screen_cache（一次性迁移）")
    ap.add_argument("--codes", default="")
    ap.add_argument("--start", default=START_DATE)
    ap.add_argument("--end", default="", help="留空=最近一次选股任务的数据日")
    ap.add_argument("--source", choices=("tencent", "baostock"), default="tencent")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    codes = [c.strip() for c in args.codes.split(",") if c.strip()] or list_codes_from_screen_cache()
    if args.enrich_screen_cache:
        print(f"[enrich] codes={len(codes)} workers={args.workers}", flush=True)
        stats = enrich_screen_cache(codes, workers=args.workers)
        print(json.dumps(stats, ensure_ascii=False), flush=True)
        return

    if not args.build:
        ap.print_help()
        return

    end = args.end or default_end()
    print(f"[build] codes={len(codes)} start={args.start} end={end} "
          f"source={args.source} workers={args.workers}", flush=True)
    stats = build(codes, start=args.start, end=end, source=args.source,
                  force=args.force, limit=args.limit, workers=args.workers)
    print(json.dumps({k: v for k, v in stats.items() if k != "failed_codes"}, ensure_ascii=False), flush=True)
    fc = stats.get("failed_codes") or []
    if fc:
        print("failed:", ",".join(fc[:30]), flush=True)


if __name__ == "__main__":
    main()
