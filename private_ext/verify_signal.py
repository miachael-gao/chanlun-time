# -*- coding: utf-8 -*-
"""B6 分层回测脚本（独立运行，不入主链路、不进 API）。

输入：data/screen_tasks/*.json（done 任务的 result：resonance 点 + hits 的 buy_type）
     + data/screen_cache/*.json（K 线缓存，行结构 {d,h,l}）
方法：按 strength(★/★★/★★★)、buy_type(1/2/3)、共振链数 三个维度分组；
      各组算入场后 5 / 20 根的反向行情幅度。
      【口径说明】缓存仅存 h/l 无 close，且共振点为「结构完成点 → 反向行情」语义，
      故收益 = (后续极值 − 入场价) / 入场价；买方向取后续最高，卖方向取后续最低。
样本外：按 date 排序，早 70% 观察 / 晚 30% 验证，两段分别出表；只看验证段结论。
样本量：单组 <30 条标「样本不足，结论不可信」，不得给出方向性结论。
红线：不自动调参、不自动改阈值、结论不写回 screener_v792.py。
"""
from __future__ import annotations

import json
import os
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("CHANLUN_DATA_DIR", BASE / "data"))
TASKS_DIR = DATA / "screen_tasks"
CACHE_DIR = DATA / "screen_cache"

HORIZONS = (5, 20)
MIN_SAMPLE = 30


def load_samples() -> List[Dict[str, Any]]:
    """收集所有 done 任务的共振点样本（含 strength / chain_count / buy_type）。"""
    samples: List[Dict[str, Any]] = []
    for path in sorted(TASKS_DIR.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if payload.get("status") != "done":
            continue
        result = payload.get("result") or {}
        hits = result.get("hits") or []
        for p in result.get("resonance") or []:
            bt = None
            for h in hits:
                if h.get("code") == p.get("code") and bool(h.get("up")) == bool(p.get("up")):
                    bt = h.get("buy_type")
                    break
            samples.append({
                "code": p.get("code"),
                "date": p.get("date"),
                "price": p.get("price"),
                "side": p.get("side"),
                "strength": p.get("strength"),
                "chain_count": p.get("chain_count"),
                "buy_type": bt,
                "task": path.stem,
            })
    return samples


def load_rows(code: str) -> List[Dict[str, Any]]:
    key = str(code).replace(".", "_")
    path = CACHE_DIR / f"{key}.json"
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload["rows"] if isinstance(payload, dict) else payload
        return [r for r in rows if isinstance(r, dict) and r.get("d") and r.get("h") and r.get("l")]
    except Exception:
        return []


def horizon_gain(rows: List[Dict[str, Any]], date: Any, price: Any, side: str, horizon: int) -> Optional[float]:
    """入场后 horizon 根的反向行情幅度（买→后续最高，卖→后续最低）。"""
    if not isinstance(price, (int, float)) or price <= 0:
        return None
    dstr = str(date) if date else ""
    idx: Optional[int] = None
    for i, r in enumerate(rows):
        if str(r.get("d")) == dstr:
            idx = i
            break
    if idx is None:
        for i, r in enumerate(rows):
            if str(r.get("d", "")) >= dstr:
                idx = i
                break
    if idx is None:
        return None
    window = rows[idx + 1: idx + 1 + horizon]
    if len(window) < horizon:
        return None
    if side == "buy":
        peak = max(float(r["h"]) for r in window)
        return (peak - price) / price
    trough = min(float(r["l"]) for r in window)
    return (price - trough) / price


def compute(samples: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """为每个样本算 5/20 根收益；缺缓存或窗口不足的样本剔除。"""
    rows_cache: Dict[str, List[Dict[str, Any]]] = {}
    out: List[Dict[str, Any]] = []
    for s in samples:
        code = s.get("code")
        if code not in rows_cache:
            rows_cache[code] = load_rows(code)
        rows = rows_cache[code]
        if not rows:
            continue
        gains: Dict[int, float] = {}
        ok = True
        for hz in HORIZONS:
            g = horizon_gain(rows, s.get("date"), s.get("price"), s.get("side"), hz)
            if g is None:
                ok = False
                break
            gains[hz] = g
        if not ok:
            continue
        item = dict(s)
        item["gains"] = gains
        out.append(item)
    return out


def _grp_stats(items: List[Dict[str, Any]], hz: int) -> Dict[str, Any]:
    vals = [it["gains"][hz] for it in items]
    return {
        "n": len(vals),
        "mean": round(statistics.mean(vals) * 100, 2) if vals else None,
        "median": round(statistics.median(vals) * 100, 2) if vals else None,
    }


def _split_insample_outsample(samples: List[Dict[str, Any]]) -> tuple:
    ordered = sorted(samples, key=lambda s: str(s.get("date") or ""))
    if not ordered:
        return [], []
    cut = int(len(ordered) * 0.7)
    return ordered[:cut], ordered[cut:]


def render_table(title: str, samples: List[Dict[str, Any]], dim: str) -> str:
    lines = [f"### {title}（按 {dim}）"]
    groups: Dict[Any, List[Dict[str, Any]]] = {}
    for s in samples:
        key = s.get(dim)
        groups.setdefault(key, []).append(s)
    header = "| 分组 | n | " + " | ".join(f"{hz}日均值% | {hz}日n" for hz in HORIZONS) + " | 判定 |"
    sep = "|" + "---|" * (3 + 2 * len(HORIZONS))
    lines.append(header)
    lines.append(sep)
    for key in sorted(groups, key=lambda k: str(k)):
        items = groups[key]
        cells = [f"`{key}`", str(len(items))]
        for hz in HORIZONS:
            st = _grp_stats(items, hz)
            cells.append(f"{st['mean']}" if st["mean"] is not None else "—")
            cells.append(str(st["n"]))
        verdict = "样本不足" if len(items) < MIN_SAMPLE else "有效"
        cells.append(verdict)
        lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    return "\n".join(lines)


def final_verdict(valid: List[Dict[str, Any]]) -> str:
    """只看验证段；按 strength 1/2/3 的 20 日均值判单调性。"""
    if not valid:
        return "样本不足（验证段无有效样本）"
    by_strength: Dict[int, List[float]] = {}
    for s in valid:
        st = s.get("strength")
        if isinstance(st, int) and st in (1, 2, 3):
            by_strength.setdefault(st, []).append(s["gains"][20])
    if not by_strength:
        return "样本不足（验证段无 strength 样本）"
    means = {k: statistics.mean(v) for k, v in by_strength.items()}
    verdicts = []
    for k in (3, 2, 1):
        vals = by_strength.get(k) or []
        n = len(vals)
        m = means.get(k)
        tag = "（样本不足）" if n < MIN_SAMPLE else ""
        if m is None:
            verdicts.append(f"★{k}: n={n}（无样本）")
        else:
            verdicts.append(f"★{k}: n={n}, 20日均={m*100:.2f}%" + tag)
    if all(len(by_strength.get(k) or []) >= MIN_SAMPLE for k in (1, 2, 3)):
        if means[3] > means[2] > means[1]:
            return "有区分度（★★★ > ★★ > ★ 单调成立）"
        return "无区分度（★★★/★★/★ 不满足单调递增）"
    return "样本不足（单组 <30 条，结论不可信）"


def main() -> None:
    samples = load_samples()
    print(f"# B6 分层回测报告\n")
    print(f"- 数据源：`{TASKS_DIR}` done 任务 + `{CACHE_DIR}` K 线缓存")
    print(f"- 收集共振点样本：{len(samples)} 条")
    valid = compute(samples)
    print(f"- 有效样本（有缓存且持有期窗口充足）：{len(valid)} 条\n")
    if not valid:
        print("## 结论\n\n样本不足（无有效样本）")
        return
    insample, outsample = _split_insample_outsample(valid)
    print(f"- 样本外划分：观察段（早 70%）{len(insample)} 条 / 验证段（晚 30%）{len(outsample)} 条\n")
    for dim in ("strength", "buy_type", "chain_count"):
        print(render_table("观察段（In-sample）", insample, dim))
        print(render_table("验证段（Out-of-sample）", outsample, dim))
    print("## 结论（只看验证段）\n")
    print("- " + final_verdict(outsample))
    print("- " + final_verdict(insample).replace("样本不足", "观察段样本不足"))


if __name__ == "__main__":
    main()
