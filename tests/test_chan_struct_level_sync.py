# -*- coding: utf-8 -*-
"""结构层 chan_structure 走势类型判定与数字层同步（2026-12-30 施工单）回归测试。

覆盖：
1. 三只强制样本窗口（asof 2026-12-29）：600061 lo=4825 hi=5127、000636 lo=4982 hi=5106、
   300653 lo=2003 hi=2315 → 趋势 / bi / 2个同向不重叠独立中枢，chain 三级递降。
2. 全历史：600061 → 盘整 / segseg（全历史不因窗口笔级趋势改判）。
3. 92 行 A 链命中与 _amorph otype/level_used 逐行一致。
4. strokes/segments/centers 不因本改动变化（对改前基线）。
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "private_ext"))

from private_ext import store  # noqa: E402
from p21_engine import chan_segseg as cs  # noqa: E402

_KLINE_DB = ROOT / "data" / "kline.db"
if not _KLINE_DB.exists():
    pytest.skip("data/kline.db 不存在（数据未随仓库分发），跳过依赖本地库的用例", allow_module_level=True)
_con = store.kline_connect(path=str(_KLINE_DB), read_only=True)
ASOF = "2026-12-29"


def _load(dbcode, asof=ASOF):
    rows = store.load_kline(_con, dbcode)
    rows = [r for r in rows if str(r.get("d", r.get("date", "")))[:10] <= asof]
    out = []
    for r in rows:
        if "date" not in r and "d" in r:
            r["date"] = r["d"]
        for k, v in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"), ("volume", "v")):
            if k not in r and v in r:
                r[k] = r[v]
        if "d" not in r and "date" in r:
            r["d"] = r["date"]
        out.append(r)
    return out


@pytest.mark.parametrize("dbcode,lo,hi", [
    ("sh.600061", 4825, 5127),
    ("sz.000636", 4982, 5106),
    ("sz.300653", 2003, 2315),
])
def test_window_level_sync(dbcode, lo, hi):
    rows = _load(dbcode)
    r = cs.chan_structure(rows, "1d", with_bsp=False, lo=lo, hi=hi)
    assert r["structure_kind"] == "趋势"
    assert r["structure_level_used"] == "bi"
    chain = r["structure_level_chain"]
    assert [c["level"] for c in chain] == ["segseg", "seg", "bi"]
    assert chain[0]["类型"] == "盘整" and chain[0]["中枢数"] == 0
    assert chain[1]["类型"] == "盘整" and chain[1]["中枢数"] == 0
    assert chain[2]["类型"] == "趋势" and chain[2]["中枢数"] == 2


def test_full_history_600061_pan_segseg():
    """全历史 600061 仍为盘整/segseg，不被窗口笔级趋势覆盖。"""
    rows = _load("sh.600061")
    r = cs.chan_structure(rows, "1d", with_bsp=False)
    assert r["structure_kind"] == "盘整"
    assert r["structure_level_used"] == "segseg"


def test_92_achain_hits_match_amorph():
    """92 行 A 链命中：结构层窗口判定与数字层 _amorph otype/level_used 逐行一致。"""
    import screener_v792 as sv
    hits_path = ROOT / "work" / "v797q_achain_hits_raw_20261229.json"
    if not hits_path.exists():
        pytest.skip("work/v797q_achain_hits_raw_20261229.json 不存在（work 不入库），跳过 92 行对拍")
    hits = json.loads(hits_path.read_text(encoding="utf-8"))
    assert len(hits) == 92
    mismatch = []
    for h in hits:
        rows = _load(h["code"])
        last = len(rows) - 1
        lo = last - int(h["pos"])
        hi = lo + int(h["T2"])
        x = dict(h)
        x["v1"] = x["pos"] = int(h["pos"])
        x["T2"] = int(h["T2"])
        x["up"] = bool(h.get("up", False))
        am = sv._amorph(rows, x, {})
        am_lv = am.get("level_used", "segseg")
        r = cs.chan_structure(rows, "1d", with_bsp=False, lo=lo, hi=hi)
        if r["structure_kind"] != am.get("otype") or r["structure_level_used"] != am_lv:
            mismatch.append((h["code"], am.get("otype"), am_lv, r["structure_kind"], r["structure_level_used"]))
    assert mismatch == []


def test_chanpy_layers_unchanged():
    """strokes/segments/centers 不因本改动变化（asof 2026-12-29 固定计数与端点）。"""
    expect = {
        "sh.600061": (264, 40, 5, 9, 3.05, 5127, 5.74),
        "sz.000636": (269, 37, 6, 1, 6.17, 5106, 25.46),
        "sz.300653": (123, 16, 2, 12, 45.98, 2338, 11.72),
    }
    for dbcode, (ns, ng, nc, f_idx, f_price, l_idx, l_price) in expect.items():
        rows = _load(dbcode)
        r = cs.chan_structure(rows, "1d", with_bsp=False)
        assert len(r["strokes"]) == ns
        assert len(r["segments"]) == ng
        assert len(r["centers"]) == nc
        assert r["strokes"][0]["start_index"] == f_idx
        assert r["strokes"][0]["start_price"] == f_price
        assert r["strokes"][-1]["end_index"] == l_idx
        assert r["strokes"][-1]["end_price"] == l_price
