# -*- coding: utf-8 -*-
"""B4 czsc 交叉验证审计脚本（独立运行，并行，不阻塞主线）。

比对对象：czsc(1.0.2) vs 本引擎（screener_v792 pivots / 交易师笔端点 build_bi_fml）。
抽 20 只（watchlist + 历史命中票），逐只比对分型数量（同构）与笔级逐点匹配对齐率；
对齐率 <90% 的票逐只列原因。结论写入 docs/audit_czsc_{日期}.md，不写回代码。

czsc 数据输入：baostock 日线（date/open/high/low/close/volume/amount），
df 经 feather 序列化喂 CZSC.from_dataframe（czsc 1.0 接口要求）。
注：CZSC_MAX_BI_NUM 须在 from czsc import ... 之前设置（默认 50 会截断 bi_list）。
"""
from __future__ import annotations

import io
import json
import os
import sys
import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import baostock as bs
import pandas as pd

# 必须在 from czsc import ... 之前设置：解除默认 50 笔截断（保持 MIN_BI_LEN 默认 6，不得调小）
os.environ.setdefault("CZSC_MAX_BI_NUM", "2000")
from czsc import CZSC, Freq

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "private_ext"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import screener_v792  # noqa: E402

# P0-3 收口（2026-11-06 用户裁定 L）：本脚本不再自行 login/logout，统一走进程内唯一闸门。
from chanlun_visual.baostock_gate import IO_TIMEOUT as BS_IO_TIMEOUT  # noqa: E402
from chanlun_visual.baostock_gate import gate as bs_gate  # noqa: E402

BASE = Path(__file__).resolve().parents[1]
DATA = Path(__import__("os").environ.get("CHANLUN_DATA_DIR", BASE / "data"))
TASKS_DIR = DATA / "screen_tasks"
WATCHLIST_PATH = DATA / "watchlist.json"
SAMPLE_N = 20
DIFF_THRESHOLD = 0.10
ALIGN_THRESHOLD = 90.0  # 笔级逐点匹配对齐率门槛（%）


def pick_codes() -> List[str]:
    """watchlist + 历史 done 任务命中票，去重取前 20。"""
    codes: List[str] = []
    try:
        wl = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
        codes += [str(x) for x in wl if str(x).strip()]
    except Exception:
        pass
    for path in sorted(TASKS_DIR.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if payload.get("status") != "done":
            continue
        for h in (payload.get("result") or {}).get("hits") or []:
            codes.append(str(h.get("code") or ""))
    seen: List[str] = []
    for c in codes:
        c = screener_v792.to_baostock(c)
        if c not in seen:
            seen.append(c)
    return seen[:SAMPLE_N]


def fetch_rows(code: str) -> Optional[pd.DataFrame]:
    try:
        with bs_gate.io(BS_IO_TIMEOUT):
            rs = bs.query_history_k_data_plus(
                code, "date,open,high,low,close,volume,amount",
                start_date="2018-01-01", end_date=datetime.date.today().isoformat(),
                frequency="d", adjustflag="3",
            )
            rows = []
            while rs.error_code == "0" and rs.next():
                rows.append(rs.get_row_data())
        if not rows:
            return None
        df = pd.DataFrame(rows, columns=["dt", "open", "high", "low", "close", "vol", "amount"])
        df["dt"] = pd.to_datetime(df["dt"])
        for col in ("open", "high", "low", "close", "vol", "amount"):
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
        df = df.dropna().reset_index(drop=True)
        df.insert(0, "symbol", code)
        return df
    except Exception:
        return None


def czsc_bi_points(c: Any) -> List[Dict[str, Any]]:
    """从 czsc bi_list 提取笔端点序列（含第一笔起点 + 各笔终点）。

    方向判据：float(fx_a.high) > float(fx_b.high) ⇒ 下跌笔(a顶→b底)；否则上涨笔(b底→a顶)。
    返回 [{date, price, type}]，type ∈ {"top","bottom"}，按日期排序 + 去重。
    """
    pts: List[Dict[str, Any]] = []
    for i, bi in enumerate(c.bi_list):
        fa, fb = bi.fx_a, bi.fx_b
        down = float(fa.high) > float(fb.high)
        if i == 0:
            a_is_top = down
            pts.append({"date": str(fa.dt.date()),
                        "price": float(fa.high if a_is_top else fa.low),
                        "type": "top" if a_is_top else "bottom"})
        b_is_top = not down
        pts.append({"date": str(fb.dt.date()),
                    "price": float(fb.high if b_is_top else fb.low),
                    "type": "top" if b_is_top else "bottom"})
    # 去重（同日期同类型同价）
    seen, out = set(), []
    for p in sorted(pts, key=lambda x: x["date"]):
        k = (p["date"], p["type"], round(p["price"], 2))
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def czsc_metrics(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    try:
        buf = io.BytesIO()
        df.to_feather(buf)
        buf.seek(0)
        c = CZSC.from_dataframe(buf.getvalue(), freq=Freq.D)
        return {
            "bi": len(c.bi_list),
            "fx": len(c.fx_list),
            "bi_points": czsc_bi_points(c),
            "czsc": c,
        }
    except Exception:
        return None


def ours_bi_points(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """我方交易师笔端点：build_bi_fml 的 K线类型 中 t in (1,-1) 的 bar。

    返回 [{bar, date, price, type}]，type ∈ {"top","bottom"}。
    rows 为 {d,h,l} 列表（d 为 ISO 字符串日期，h/l 为浮点）。
    """
    from p21_engine.chan_bi_fml import build_bi_fml
    H = [r["h"] for r in rows]
    L = [r["l"] for r in rows]
    K, _ = build_bi_fml(H, L)
    pts = []
    for j, t in enumerate(K):
        if t in (1, -1):
            typ = "top" if t == 1 else "bottom"
            price = H[j] if t == 1 else L[j]
            pts.append({"bar": j, "date": rows[j]["d"], "price": price, "type": typ})
    return pts


def match_rate(ours_pts: List[Dict[str, Any]], czsc_pts: List[Dict[str, Any]],
               day_tol: int = 2, price_tol: float = 0.015) -> float:
    """我方每个笔端点找 czsc 最近匹配：同向 + 日期差<=day_tol交易日 + 价格差<=price_tol。
    对齐率 = 匹配数 / 我方端点数。
    """
    ds = sorted(set(p["date"] for p in czsc_pts))
    d2idx = {d: i for i, d in enumerate(ds)}
    matched = 0
    for o in ours_pts:
        best = None
        for cp in czsc_pts:
            if cp["type"] != o["type"]:
                continue
            if o["date"] not in d2idx:
                continue
            di = abs(d2idx[o["date"]] - d2idx[cp["date"]])
            if di > day_tol:
                continue
            dp = abs(cp["price"] - o["price"]) / o["price"] if o["price"] else 1.0
            if dp > price_tol:
                continue
            if best is None or dp < best[0]:
                best = (dp, di)
        if best is not None:
            matched += 1
    return (matched / len(ours_pts) * 100) if ours_pts else 0.0


def ours_metrics(df: pd.DataFrame) -> Dict[str, Any]:
    rows = [{"d": str(r.dt.date()), "h": float(r.high), "l": float(r.low)} for r in df.itertuples()]
    hp = screener_v792.pivots([r["h"] for r in rows], False)
    lp = screener_v792.pivots([r["l"] for r in rows], True)
    return {
        "fx": len(hp) + len(lp),
        "rows": rows,
    }


def diff_pct(a: float, b: float) -> Optional[float]:
    if not b:
        return None
    return abs(a - b) / abs(b)


def audit_one(code: str) -> Dict[str, Any]:
    df = fetch_rows(code)
    if df is None or len(df) < 100:
        return {"code": code, "status": "no_data"}
    cz = czsc_metrics(df)
    ours = ours_metrics(df)
    if cz is None:
        return {"code": code, "status": "czsc_fail"}
    row: Dict[str, Any] = {"code": code, "status": "ok"}
    reasons: List[str] = []
    # 分型计数对比（同构，保留）
    a, b = ours["fx"], cz["fx"]
    row["fx_ours"], row["fx_czsc"] = a, b
    if b == 0 and a > 0:
        d = None
    else:
        d = diff_pct(float(a), float(b))
    if d is not None and d > DIFF_THRESHOLD:
        reasons.append(f"分型数 {a} vs {b}（差{d*100:.0f}%）")
    # 主判据：笔级逐点匹配对齐率
    ours_pts = ours_bi_points(ours["rows"])
    czsc_pts = cz["bi_points"]
    row["bi_ours"], row["bi_czsc"] = len(ours_pts), len(czsc_pts)
    rate = match_rate(ours_pts, czsc_pts)
    row["align_rate"] = round(rate, 1)
    if rate < ALIGN_THRESHOLD:
        reasons.append(f"笔对齐率 {rate:.1f}%")
    row["reasons"] = "; ".join(reasons) if reasons else "—"
    return row


def main() -> None:
    codes = pick_codes()
    lines: List[str] = []
    lines.append(f"# czsc 交叉验证审计（{datetime.date.today()}）")
    lines.append("")
    lines.append(f"- 样本：{len(codes)} 只（watchlist + 历史命中）")
    lines.append("- czsc 版本：1.0.2（CZSC_MAX_BI_NUM=2000, MIN_BI_LEN 默认6）；本引擎：screener_v792 pivots / 交易师笔端点")
    lines.append("")
    token = bs_gate.acquire("audit_czsc", timeout=BS_IO_TIMEOUT)
    try:
        results = [audit_one(c) for c in codes]
    finally:
        bs_gate.release(token)  # P0-3：logout 只由最后一个持有者执行
    ok = [r for r in results if r["status"] == "ok"]
    lines.append("| 代码 | 分型(我/cz) | 笔(我/cz) | 笔对齐率 | 差异说明 |")
    lines.append("|---|---|---|---|---|")
    for r in ok:
        lines.append(
            f"| {r['code']} | {r.get('fx_ours','—')}/{r.get('fx_czsc','—')} "
            f"| {r.get('bi_ours','—')}/{r.get('bi_czsc','—')} "
            f"| {r.get('align_rate','—')}% | {r.get('reasons','—')} |"
        )
    for r in results:
        if r["status"] != "ok":
            lines.append(f"| {r['code']} | 数据缺失/解析失败 | — | — | — |")
    diff_rows = [r for r in ok if r.get("reasons") != "—"]
    lines.append("")
    lines.append(f"## 差异票（{len(diff_rows)}/{len(ok)}）")
    lines.append("")
    for r in diff_rows:
        lines.append(f"- **{r['code']}**：{r['reasons']}")
    if not diff_rows:
        lines.append("- 无差异 >10% 或对齐率 <90% 的票")
    # 总对齐率（有效样本内，笔级逐点匹配）
    tot_m = tot_o = 0
    for r in ok:
        tot_m += round(r.get("bi_ours", 0) * r.get("align_rate", 0) / 100)
        tot_o += r.get("bi_ours", 0)
    total_rate = tot_m / tot_o * 100 if tot_o else 0.0
    below = [r for r in ok if r.get("align_rate", 100) < ALIGN_THRESHOLD]
    lines.append("")
    lines.append("## 结论")
    lines.append("")
    lines.append(
        f"- 有效样本 {len(ok)} 只；笔级对齐率 <{ALIGN_THRESHOLD:.0f}% 的 {len(below)} 只"
        f"（{', '.join(r['code'] for r in below) if below else '无'}）；总对齐率 {total_rate:.1f}%"
    )
    if below and total_rate < ALIGN_THRESHOLD:
        lines.append("- **差异较大：B2/B3 的结论需重估**（笔口径与 czsc 不一致，对齐率未达 90% 门槛）")
    else:
        lines.append("- 笔级对齐率 ≥90%，在可接受范围；口径差异集中于局部小样本边缘（见差异票）")
    content = "\n".join(lines)
    out = BASE / "docs" / f"audit_czsc_{datetime.date.today():%Y%m%d}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    print(content)
    print(f"\n[已写入 {out}]")


if __name__ == "__main__":
    main()
