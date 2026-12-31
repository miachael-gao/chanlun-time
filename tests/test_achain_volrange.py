# -*- coding: utf-8 -*-
"""A链趋势判定改用「中枢实际震荡区间 [vol_lo, vol_hi]」回归测试（施工单 2026-12-29）。

覆盖：
1. 603739 日线 2019-06-03→2026-11-23：seg 2 中枢，vol_lo/vol_hi 正确，类型=盘整
2. 300217 日线 2026-02-11→2026-11-23：递降链 segseg0→seg0→bi2 中枢趋势，A链保留
3. 002153 / 002164 / 603180：seg 级实际震荡区间相邻重叠 → 盘整
4. classify() 旧 dict（无 vol_lo/vol_hi）回退 dd/gg 兼容
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "private_ext"))

from private_ext import store  # noqa: E402
from p21_engine import chan_struct as cs  # noqa: E402
from p21_engine.chan_struct import classify  # noqa: E402

# conftest 把 CHANLUN_DATA_DIR 重定向到临时目录，kline.db 不在那；显式指向真实库。
_KLINE_DB = ROOT / "data" / "kline.db"
if not _KLINE_DB.exists():
    pytest.skip("data/kline.db 不存在（数据未随仓库分发），跳过依赖本地库的用例", allow_module_level=True)
_con = store.kline_connect(path=str(_KLINE_DB), read_only=True)


def _load(dbcode):
    return store.load_kline(_con, dbcode)
    for r in rows:
        if "date" not in r and "d" in r:
            r["date"] = r["d"]
        for k, v in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"), ("volume", "v")):
            if k not in r and v in r:
                r[k] = r[v]
    for r in rows:
        if "d" not in r and "date" in r:
            r["d"] = r["date"]
    return rows


def _bar(rows, datestr):
    for i, r in enumerate(rows):
        if str(r.get("d", ""))[:10] == datestr:
            return i
    le = [i for i, r in enumerate(rows) if str(r.get("d", ""))[:10] <= datestr]
    return le[-1] if le else None


def test_603739_seg_pan():
    rows = _load("sh.603739")
    lo, hi = _bar(rows, "2019-06-03"), _bar(rows, "2026-11-23")
    res = cs.classify_segment(rows, lo, hi, level="seg")
    assert res["类型"] == "盘整"
    cen = res["中枢"]
    assert len(cen) == 2
    assert abs(cen[0]["vol_lo"] - 20.00) < 0.05
    assert abs(cen[0]["vol_hi"] - 31.42) < 0.05
    assert abs(cen[1]["vol_lo"] - 7.70) < 0.05
    assert abs(cen[1]["vol_hi"] - 22.35) < 0.05
    # 中枢 span 端点 dd/gg 不变（vol 只做兜底扩宽）
    assert abs(cen[0]["dd"] - 22.83) < 0.05
    assert abs(cen[0]["gg"] - 31.42) < 0.05
    assert abs(cen[1]["dd"] - 7.70) < 0.05
    assert abs(cen[1]["gg"] - 22.35) < 0.05


def test_300217_bi_trend_kept():
    rows = _load("sz.300217")
    lo, hi = _bar(rows, "2026-02-11"), _bar(rows, "2026-11-23")
    # segseg 0 中枢 → seg 0 中枢 → bi 2 中枢趋势（递降链）
    res_ss = cs.classify_segment(rows, lo, hi, level="segseg")
    assert res_ss["类型"] == "盘整" and len(res_ss["中枢"]) == 0
    res_s = cs.classify_segment(rows, lo, hi, level="seg")
    assert res_s["类型"] == "盘整" and len(res_s["中枢"]) == 0
    res_b = cs.classify_segment(rows, lo, hi, level="bi")
    assert res_b["类型"] == "趋势"
    cen = res_b["中枢"]
    assert len(cen) == 2
    assert abs(cen[0]["vol_lo"] - 5.00) < 0.05
    assert abs(cen[0]["vol_hi"] - 5.93) < 0.05
    assert abs(cen[1]["vol_lo"] - 3.75) < 0.05
    assert abs(cen[1]["vol_hi"] - 4.76) < 0.05


@pytest.mark.parametrize("dbcode", ["sz.002153", "sz.002164", "sh.603180"])
def test_legacy_baseline_turns_pan(dbcode):
    rows = _load(dbcode)
    res = cs.classify_segment(rows, 0, len(rows) - 1, level="seg")
    assert res["类型"] == "盘整"


def test_classify_old_dict_fallback():
    """旧 dict 无 vol_lo/vol_hi → 回退 dd/gg，与旧判定一致。"""
    old1 = {"zd": 10.0, "zg": 12.0, "dd": 9.0, "gg": 13.0}
    old2 = {"zd": 5.0, "zg": 6.0, "dd": 4.0, "gg": 7.0}
    typ, why = classify([old1, old2])
    assert typ == "趋势"  # 后 gg 7.0 < 前 dd 9.0 → 下跌延续
    # 带 vol 的新 dict 判定优先
    v1 = {"zd": 10.0, "zg": 12.0, "dd": 9.0, "gg": 13.0, "vol_lo": 8.0, "vol_hi": 14.0}
    v2 = {"zd": 5.0, "zg": 6.0, "dd": 4.0, "gg": 7.0, "vol_lo": 3.0, "vol_hi": 9.0}
    typ2, _ = classify([v1, v2])
    assert typ2 == "盘整"  # vol 区间 [8,14] 与 [3,9] 重叠 → 盘整
