# -*- coding: utf-8 -*-
"""A2 形态标签库（czsc 1.0.2 结构对象，离线只读）。

定位：只给数字选股的 hits 打形态标签，不改 hits、不改引擎、不进排序。
口径修正来自 A1 全量对齐：
  - P1 起点分型三态 confirmed / pending / unknown（91% 覆盖，缺的来自周线段/上市首日，不能判负）
  - P2 终1 笔端点可作强标签（97.8%）；终2 一律 pending（最新未确认拐点）
  - P6 日线+30分钟共振：当前无 30 分钟数据源，统一 unavailable，不拉低覆盖率

用法：
  python -m private_ext.pattern_probe                     # 默认 5 个板块任务
  python -m private_ext.pattern_probe --limit 20
  python -m private_ext.pattern_probe --out data/pattern_probe/a2.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd
import czsc

from private_ext.ohlcv_cache import load as load_ohlcv

# screen_tasks 只保留最近 20 份，任务 ID 会被轮转掉；下面的 TASKS 支持缺文件跳过。
TASKS = {
    "orig_smb": "20261114-155107-3d918d",
    "sz_a": "20261114-154250-40a328",
    "sh_a": "20261114-153115-d998ec",
    "cyb": "20261114-125511-d9e13f",
}
OUT_DIR = ROOT / "data" / "pattern_probe"
VERSION = "pattern-v0.1"
NEAR_FX_BARS = 5          # P1 pending：距同向分型 <= 5 根视为待确认
ZS_TOL = 0.03             # 类二买：距中枢下沿 ±3%
BEICHI_RATIO = 0.8        # 背驰：后段 MACD 面积 / 前段 < 0.8


def _frames(code: str):
    df = load_ohlcv(code)
    frame = pd.DataFrame({
        "symbol": code,
        "dt": pd.to_datetime(df["dt"]),
        "open": df["open"].astype(float),
        "high": df["high"].astype(float),
        "low": df["low"].astype(float),
        "close": df["close"].astype(float),
        "vol": df["vol"].astype(float),
        "amount": df["amount"].astype(float),
    })
    return df, frame


def _macd(close: pd.Series) -> pd.Series:
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    return 2 * (dif - dea)


def _val(x: Any) -> Optional[str]:
    """czsc 1.0 的 Mark/Direction 是枚举：Mark.D.name='D'，Direction.Up.name='Up'。"""
    if x is None:
        return None
    name = getattr(x, "name", None)
    if isinstance(name, str):
        return name
    return str(x)


def _dir(x: Any) -> Optional[str]:
    v = _val(x)
    return v.lower() if v else None


class Stock:
    """单票结构缓存：bars 索引、分型/笔/中枢、MACD。"""

    def __init__(self, code: str):
        self.code = code
        self.df, frame = _frames(code)
        self.dates = [str(d)[:10] for d in self.df["dt"]]
        self.idx_of = {d: i for i, d in enumerate(self.dates)}
        self.bars = czsc.format_standard_kline(frame, czsc.Freq.D)
        self.c = czsc.CZSC(self.bars, max_bi_num=10000)
        self.macd = _macd(self.df["close"])
        self.fx_by_date = {str(f.dt.date()): f for f in self.c.fx_list}
        self.bi_list = list(self.c.bi_list)
        self.zs_list = list(self.c.zs_list)

    # ---- P1 起点分型 ----
    def p1_start_fx(self, date: str, up: bool) -> Dict[str, Any]:
        want = "D" if up else "G"          # 涨链起点为低点(D)，跌链起点为高点(G)
        fx = self.fx_by_date.get(date)
        if fx is not None:
            mk = _val(getattr(fx, "mark", None))
            return {"state": "confirmed", "mark": mk, "mark_ok": mk == want}
        i = self.idx_of.get(date)
        if i is None:
            return {"state": "unknown", "reason": "date_not_in_bars"}
        lo, hi = max(0, i - NEAR_FX_BARS), min(len(self.dates) - 1, i + NEAR_FX_BARS)
        for j in range(lo, hi + 1):
            f = self.fx_by_date.get(self.dates[j])
            if f is not None and _val(getattr(f, "mark", None)) == want:
                return {"state": "pending", "near_date": self.dates[j],
                        "offset_bars": j - i}
        return {"state": "unknown", "reason": "no_same_mark_fx_in_5_bars"}

    # ---- P2 笔端点 ----
    def p2_bi_endpoint(self, date: str, allow_pending: bool) -> Dict[str, Any]:
        ends = {}
        for b in self.bi_list:
            ends[str(b.fx_a.dt.date())] = b
            ends[str(b.fx_b.dt.date())] = b
        if date in ends:
            return {"state": "confirmed", "bi_direction": _dir(getattr(ends[date], "direction", None))}
        if allow_pending:
            return {"state": "pending", "reason": "latest_unconfirmed"}
        i = self.idx_of.get(date)
        if i is None:
            return {"state": "unknown", "reason": "date_not_in_bars"}
        best = None
        for d, b in ends.items():
            j = self.idx_of.get(d)
            if j is None:
                continue
            if best is None or abs(j - i) < abs(best[1] - i):
                best = (d, j)
        if best is None:
            return {"state": "unknown", "reason": "no_bi"}
        return {"state": "miss", "nearest_bi_date": best[0], "offset_bars": best[1] - i}

    # ---- P3 中枢位置 ----
    def p3_zs_pos(self, date: str, price: Optional[float]) -> Dict[str, Any]:
        prior = [z for z in self.zs_list if str(z.edt.date()) < date]
        if not prior or price is None:
            return {"state": "no_zs"}
        z = prior[-1]
        if price > z.zg:
            pos = "above"
        elif price < z.zd:
            pos = "below"
        else:
            pos = "inside"
        return {"state": pos, "zs_start": str(z.sdt.date()), "zs_end": str(z.edt.date()),
                "zg": float(z.zg), "zd": float(z.zd)}

    # ---- P4 三买 / 类二买 ----
    def p4_buy3(self, end2_date: str, end2_price: Optional[float], up: bool) -> Dict[str, Any]:
        prior = [z for z in self.zs_list if str(z.edt.date()) < end2_date]
        if not prior or end2_price is None:
            return {"buy3": False, "buy2like": False, "reason": "no_zs"}
        z = prior[-1]
        buy3 = bool(end2_price > float(z.zg)) if not up else bool(end2_price < float(z.zd))
        near_zd = abs(end2_price - float(z.zd)) / float(z.zd) <= ZS_TOL if float(z.zd) else False
        second_low = False
        if near_zd:
            i2 = self.idx_of.get(end2_date)
            if i2 is not None:
                lows = [(str(f.dt.date()), float(f.fx)) for f in self.c.fx_list
                        if _val(getattr(f, "mark", None)) == "D" and str(f.dt.date()) < end2_date]
                second_low = any(abs(p - end2_price) / end2_price <= ZS_TOL for _, p in lows[-6:])
        return {"buy3": buy3, "buy2like": bool(near_zd and second_low),
                "zg": float(z.zg), "zd": float(z.zd)}

    # ---- P5 背驰（离开中枢的两段同向笔 MACD 面积比） ----
    def p5_beichi(self, up: bool, until_date: str) -> Dict[str, Any]:
        want = "up" if up else "down"
        # 只取终2 之前已完成的同向笔：同一票的不同链不能共用同一个「最新两笔」
        bis = [b for b in self.bi_list
               if _dir(getattr(b, "direction", None)) == want
               and str(b.fx_b.dt.date()) <= until_date]
        if len(bis) < 2:
            return {"beichi": False, "reason": "bi_not_enough"}
        last, prev = bis[-1], bis[-2]
        a_last = self._bi_area(last, up)
        a_prev = self._bi_area(prev, up)
        if a_prev <= 0:
            return {"beichi": False, "reason": "prev_area_zero"}
        ratio = a_last / a_prev
        return {"beichi": bool(ratio < BEICHI_RATIO), "area_ratio": round(ratio, 3),
                "last_bi": [str(last.fx_a.dt.date()), str(last.fx_b.dt.date())],
                "prev_bi": [str(prev.fx_a.dt.date()), str(prev.fx_b.dt.date())]}

    def _bi_area(self, bi: Any, up: bool) -> float:
        a, b = str(bi.fx_a.dt.date()), str(bi.fx_b.dt.date())
        ia, ib = self.idx_of.get(a), self.idx_of.get(b)
        if ia is None or ib is None:
            return 0.0
        lo, hi = min(ia, ib), max(ia, ib)
        seg = self.macd.iloc[lo: hi + 1]
        seg = seg[seg > 0] if up else seg[seg < 0]
        return float(seg.abs().sum())

    # ---- P7 K 线确认 ----
    def p7_bar_confirm(self, date: str) -> Dict[str, Any]:
        i = self.idx_of.get(date)
        if i is None or i < 5:
            return {"yang_bao_yin": False, "shrink_pullback": False, "reason": "bar_not_enough"}
        cur = self.df.iloc[i]
        prev = self.df.iloc[i - 1]
        yby = bool(cur["close"] > prev["open"] and cur["open"] < prev["close"]
                   and prev["close"] < prev["open"] and cur["close"] > cur["open"])
        vol_ma = float(self.df["vol"].iloc[max(0, i - 5): i].mean() or 0)
        shrink = bool(vol_ma > 0 and float(cur["vol"]) < vol_ma * 0.8)
        return {"yang_bao_yin": yby, "shrink_pullback": shrink}


def load_hits(tasks: Dict[str, str]) -> List[Dict[str, Any]]:
    out = []
    for board, tid in tasks.items():
        p = ROOT / "data" / "screen_tasks" / (tid + ".json")
        if not p.exists():
            print(f"[skip] 任务已轮转不存在: {board} {tid}", flush=True)
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        for h in (data.get("result") or {}).get("hits") or []:
            out.append({"board": board, **h})
    return out


def build(tasks: Dict[str, str] = TASKS, limit: int = 0) -> Dict[str, Any]:
    hits = load_hits(tasks)
    if limit:
        hits = hits[:limit]
    by_code: Dict[str, List[Dict[str, Any]]] = {}
    for h in hits:
        by_code.setdefault(h["code"], []).append(h)

    items: List[Dict[str, Any]] = []
    failed: List[Dict[str, str]] = []
    for i, (code, rows) in enumerate(sorted(by_code.items()), 1):
        try:
            st = Stock(code)
        except Exception as exc:  # noqa: BLE001
            failed.append({"code": code, "error": f"{type(exc).__name__}: {exc}"})
            continue
        for h in rows:
            up = bool(h.get("up"))
            p1 = st.p1_start_fx(h.get("date") or "", up)
            p2e1 = st.p2_bi_endpoint(h.get("end1_date") or "", allow_pending=False)
            p2e2 = st.p2_bi_endpoint(h.get("end2_date") or "", allow_pending=True)
            p3 = st.p3_zs_pos(h.get("date") or "", h.get("price"))
            p4 = st.p4_buy3(h.get("end2_date") or "", h.get("end2_price"), up)
            p5 = st.p5_beichi(up, h.get("end2_date") or "")
            p7 = st.p7_bar_confirm(h.get("end2_date") or "")
            labels = {
                "P1_start_fx": p1,
                "P2_end1_bi": p2e1,
                "P2_end2_bi": p2e2,
                "P3_zs_pos": p3,
                "P4_buy3": p4,
                "P5_beichi": p5,
                "P6_multi_tf": {"state": "unavailable", "reason": "no_30min_source"},
                "P7_bar_confirm": p7,
            }
            tags = []
            if p1.get("state") == "confirmed":
                tags.append("P1")
            if p2e1.get("state") == "confirmed":
                tags.append("P2")
            if p3.get("state") in ("above", "below", "inside"):
                tags.append("P3")
            if p4.get("buy3"):
                tags.append("P4a")
            if p4.get("buy2like"):
                tags.append("P4b")
            if p5.get("beichi"):
                tags.append("P5")
            if p7.get("yang_bao_yin") or p7.get("shrink_pullback"):
                tags.append("P7")
            items.append({
                "code": code, "up": up, "board": h.get("board"),
                "tag": h.get("tag"), "pc_role": h.get("pc_role"),
                "start_date": h.get("date"), "end1_date": h.get("end1_date"),
                "end2_date": h.get("end2_date"),
                "strength_score": h.get("strength_score"),
                "tags": tags, "labels": labels,
            })
        if i % 50 == 0:
            print(f"[{i}/{len(by_code)}] items={len(items)} failed={len(failed)}", flush=True)

    by_tag: Dict[str, int] = {}
    for it in items:
        for t in it["tags"]:
            by_tag[t] = by_tag.get(t, 0) + 1
    p1_state: Dict[str, int] = {}
    for it in items:
        s = it["labels"]["P1_start_fx"].get("state")
        p1_state[s] = p1_state.get(s, 0) + 1
    tagged = sum(1 for it in items if it["tags"])
    summary = {
        "version": VERSION, "tasks": tasks,
        "hits": len(items), "codes": len(by_code), "failed": len(failed),
        "tagged": tagged, "coverage_pct": round(100.0 * tagged / max(1, len(items)), 1),
        "by_tag": by_tag, "p1_state": p1_state,
    }
    return {"summary": summary, "items": items, "failed": failed}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(OUT_DIR / "a2_labels.json"))
    args = ap.parse_args()
    res = build(limit=args.limit)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(res["summary"], ensure_ascii=False, indent=1), flush=True)
    print(f"[done] -> {out} ({out.stat().st_size / 1024:.1f} KB)", flush=True)


if __name__ == "__main__":
    main()
