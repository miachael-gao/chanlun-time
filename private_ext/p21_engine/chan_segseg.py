# -*- coding: utf-8 -*-
"""结构层（笔 → 线段 → 走势 segseg → 中枢/BSP）—— 交易师 73e 口径（chanpy-73e，2027-01-02）。

口径（施工单 施工单_Python结构层原生chanpy_73e真实K线与完整历史基线_20270102）：
    笔     = 73e 笔层（真实 K 线优先）：K 线合并 + 笔生成（首笔极值多候选取最极端、短破笔
             span 2~3、末尾虚笔、update_peak 关闭）+ 端点映射精修（首笔边界锚定、首笔向上 4.0
             补合成首笔、相邻端点同步、起点/终点 raw-K 0.5% 精修，端点价取原始 High/Low）
    线段   = 修正笔端点重跑 CSegListChan（_StructSegListChan：去掉 4.5 首段守卫、保留 6.0 dp 校验；
             尾部特征序列未突破 can_be_end=None 时不提交未确认段，交 collect_left_seg 兜底）
             + 5.5 防吞噬（覆盖首段/初始虚段/尾段，只改 SEGB/SEGE，线段端点必须是修正笔端点）
    走势   = 修正线段当笔重跑 CSegListChan + 5.5 + 5.6 尾部补段 + 5.7 原始 K 边界迭代（最多 12 轮）
             + 末边界前移补尾 + 前缀补段（首边界距最早 bar > 50 根时循环补至 RBP[0]==0）
    中枢/BSP = 基于修正后的笔/线段/走势对象重算（_run_bsp_pipeline / _collect_bsp），
             不再消费旧 kl.bi_list / kl.seg_list / kl.segseg_list
    输出   = chan_structure() 保留 strokes/segments/centers/structure_kind/structure_reason/
             structure_level_used/structure_level_chain/second_bs，新增 trends（schema 同 segments）

依赖：_vendor_chan/ 下 vendored 的 chan.py 子集（Common/KLine/Combiner/Bi/Seg/Math/ZS/BuySellPoint），
不 import Chan.py，不依赖外部 pip 包。_vendor_chan/ 只读，不改任何文件。
"""
from __future__ import annotations

import copy
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_VENDOR = Path(__file__).resolve().parent / "_vendor_chan"
if str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

from Common.CEnum import BI_DIR, BI_TYPE, LEFT_SEG_METHOD, SEG_TYPE, DATA_FIELD, FX_TYPE, KLINE_DIR, KL_TYPE  # noqa: E402
from Common.CTime import CTime  # noqa: E402
from KLine.KLine_Unit import CKLine_Unit  # noqa: E402
from KLine.KLine import CKLine  # noqa: E402
from KLine.KLine_List import CKLine_List, cal_seg, update_zs_in_seg  # noqa: E402
from ChanConfig import CChanConfig  # noqa: E402
from Bi.Bi import CBi  # noqa: E402
from Seg.Seg import CSeg  # noqa: E402
from Seg.SegListComm import FindPeakBi  # noqa: E402
from Seg.SegListChan import CSegListChan  # noqa: E402
from Seg.SegConfig import CSegConfig  # noqa: E402
from ZS.ZSList import CZSList  # noqa: E402
from BuySellPoint.BSPointList import CBSPointList  # noqa: E402

from Common.canonical_zs import canonical_zs_from_items  # noqa: E402
from p21_engine.chan_struct import pens, scan_centers, classify_segment_auto  # noqa: E402

# 次锚点阈值：seg 区间真极值相对两端确认价的最大偏离 >= 该比例、且该 seg 笔数 >= N
# 才收为父层次锚点。长线段（笔数多）的特征序列确认点最容易滞后于真极值，
# 000825 的 3.04 即落在 seg[24]（11 笔，确认 3.87，真低点 3.04，偏离 21.4%）。
EXTREME_DEV_PCT = 0.20
EXTREME_MIN_BI = 10


class _FakeBiList:
    """CBiList 的最小替身：CSegListChan 只用到切片/长度/迭代。"""

    def __init__(self, lst):
        self.lst = lst

    def __getitem__(self, i):
        return self.lst[i]

    def __len__(self):
        return len(self.lst)

    def __iter__(self):
        return iter(self.lst)


def _make_klc(price: float, idx: int, kind: str) -> CKLine:
    """把一个笔端点包成 CKLine（fx=BOTTOM 低点 / TOP 高点）。"""
    kl_dict = {
        DATA_FIELD.FIELD_TIME: None,
        DATA_FIELD.FIELD_CLOSE: price,
        DATA_FIELD.FIELD_OPEN: price,
        DATA_FIELD.FIELD_HIGH: price,
        DATA_FIELD.FIELD_LOW: price,
    }
    klu = CKLine_Unit(kl_dict, autofix=True)
    klu.set_idx(idx)
    klc = CKLine(klu, idx=idx, _dir=KLINE_DIR.UP)
    klc.set_fx(FX_TYPE.TOP if kind == "H" else FX_TYPE.BOTTOM)
    return klc


class _StructSegListChan(CSegListChan):
    """结构层专用 CSegListChan：仅 chan_structure()/bsp_points_chan() 链路使用。

    对应交易师 73e（2027-01-02 基线）：
      6.0 线段方向-极点硬校验（首子结构方向与线段方向不一致时拆 dp_front/dp_back）；
      7.5 走势首段方向-极点硬校验（同一子类同时用于 seg/segseg/segsegseg）；
      collect_first_seg 与 73e 源码一致，不设 4.5 首段终价守卫（73e 已移除该口径）。
    数字层 _run_seg_list() 继续使用原 CSegListChan，不得替换。
    """

    def _append_seg(self, bi_lst, start_idx, end_idx, is_sure, seg_dir, reason):
        bi1 = bi_lst[start_idx]
        bi2 = bi_lst[end_idx]
        seg = CSeg(len(self.lst), bi1, bi2, is_sure=is_sure, seg_dir=seg_dir, reason=reason)
        self.lst.append(seg)
        if len(self.lst) >= 2:
            self.lst[-2].next = seg
            seg.pre = self.lst[-2]
        seg.update_bi_list(bi_lst, start_idx, end_idx)
        return seg

    def _add_seg_dir_checked(self, bi_lst, start_idx, end_idx, is_sure, seg_dir, reason):
        bi1 = bi_lst[start_idx]
        bi2 = bi_lst[end_idx]
        target_dir = bi2.dir if seg_dir is None else seg_dir
        if bi1.dir != target_dir:
            if start_idx < end_idx:
                # 6.0/7.5：首子结构方向与线段/走势方向不一致 → 拆为两段
                self._append_seg(
                    bi_lst, start_idx, start_idx, False, bi1.dir, reason + "_dp_front"
                )
                self._append_seg(
                    bi_lst, start_idx + 1, end_idx, False, target_dir, reason + "_dp_back"
                )
                return
            target_dir = bi1.dir
        self._append_seg(bi_lst, start_idx, end_idx, is_sure, target_dir, reason)

    def treat_fx_eigen(self, fx_eigen, bi_lst):
        """73e 线段层尾部口径：特征序列未实际突破（can_be_end 返回 None）时不提交未确认段，
        交由 collect_left_seg 的 PEAK 兜底按真实笔端点收尾（301255 末段 944→967）。"""
        if fx_eigen.can_be_end(bi_lst) is None:
            return
        return super().treat_fx_eigen(fx_eigen, bi_lst)

    def collect_first_seg(self, bi_lst):
        if len(bi_lst) < 3:
            return
        if self.config.left_method != LEFT_SEG_METHOD.PEAK:
            return super().collect_first_seg(bi_lst)
        high = max(bi._high() for bi in bi_lst)
        low = min(bi._low() for bi in bi_lst)
        if abs(high - bi_lst[0].get_begin_val()) >= abs(low - bi_lst[0].get_begin_val()):
            peak_bi = FindPeakBi(bi_lst, is_high=True)
            want_dir = BI_DIR.UP
        else:
            peak_bi = FindPeakBi(bi_lst, is_high=False)
            want_dir = BI_DIR.DOWN
        if peak_bi is None:
            return
        self._add_seg_dir_checked(
            bi_lst, 0, peak_bi.idx, False, want_dir, "0seg_find"
        )
        self.collect_left_as_seg(bi_lst)

    def try_add_new_seg(
        self, bi_lst, end_bi_idx, is_sure=True, seg_dir=None,
        split_first_seg=True, reason="normal",
    ):
        if len(self) == 0 and split_first_seg and end_bi_idx >= 3:
            peak_bi = FindPeakBi(
                bi_lst[end_bi_idx - 3::-1], bi_lst[end_bi_idx].is_down()
            )
            if peak_bi is not None and (
                (
                    peak_bi.is_down()
                    and (peak_bi._low() < bi_lst[0]._low() or peak_bi.idx == 0)
                )
                or (
                    peak_bi.is_up()
                    and (peak_bi._high() > bi_lst[0]._high() or peak_bi.idx == 0)
                )
            ):
                self.add_new_seg(
                    bi_lst, peak_bi.idx, is_sure=False,
                    seg_dir=peak_bi.dir, reason="split_first_1st",
                )
                self.add_new_seg(
                    bi_lst, end_bi_idx, is_sure=False, reason="split_first_2nd",
                )
                return
        bi1_idx = 0 if len(self) == 0 else self[-1].end_bi.idx + 1
        self._add_seg_dir_checked(
            bi_lst, bi1_idx, end_bi_idx, is_sure, seg_dir, reason
        )


def _build_bis(ends: List[Tuple[int, str, float]]) -> List[CBi]:
    """生产笔端点 → CBi 链（笔 i = ends[i] -> ends[i+1]）。"""
    klcs = [_make_klc(price, i, kind) for i, (_, kind, price) in enumerate(ends)]
    bis: List[CBi] = []
    for i in range(len(ends) - 1):
        bis.append(CBi(klcs[i], klcs[i + 1], idx=i, is_sure=True))
    for i, bi in enumerate(bis):
        bi.pre = bis[i - 1] if i > 0 else None
        bi.next = bis[i + 1] if i + 1 < len(bis) else None
    return bis


def _run_seg_list(sub_lst) -> list:
    """把一组子结构（CBi 或 CSeg）当笔，跑一次 CSegListChan。"""
    objs = list(sub_lst)
    for i, o in enumerate(objs):
        o.pre = objs[i - 1] if i > 0 else None
        o.next = objs[i + 1] if i + 1 < len(objs) else None
    lst = CSegListChan(CSegConfig())
    lst.update(_FakeBiList(objs))
    return list(lst)


def _bar_of(seg, ends: List[Tuple[int, str, float]]) -> int:
    """CSeg 起点笔端点对应的原始 bar 下标（CBi(i).begin_klc = ends[i]）。"""
    return ends[seg.start_bi.idx][0]


def _end_bar_of(seg, ends: List[Tuple[int, str, float]]) -> int:
    """CSeg 终点笔端点对应的原始 bar 下标（CBi(i).end_klc = ends[i+1]）。"""
    return ends[seg.end_bi.idx + 1][0]


def _extreme_in(rows, lo_bar: int, hi_bar: int, want_high: bool) -> Tuple[int, float]:
    """[lo_bar, hi_bar] 内取最高/最低价所在 bar。"""
    if lo_bar > hi_bar:
        lo_bar, hi_bar = hi_bar, lo_bar
    best_i, best_v = lo_bar, (float("-inf") if want_high else float("inf"))
    for i in range(lo_bar, hi_bar + 1):
        v = float(rows[i]["h"] if want_high else rows[i]["l"])
        if (want_high and v > best_v) or (not want_high and v < best_v):
            best_i, best_v = i, v
    return best_i, best_v


_SEG_LIST_OVERRIDE = None   # 影子对拍：设为 callable(ends) -> segs 可替换线段基座；默认 None 保持原行为


def _seg_list(ends):
    """线段基座统一入口。默认 = FML 交易师 17 号段构造（v7.96p 切换）；
    _SEG_LIST_OVERRIDE 可用于影子对拍。"""
    if _SEG_LIST_OVERRIDE is not None:
        return _SEG_LIST_OVERRIDE(ends)
    from p21_engine import fml_segshadow
    return fml_segshadow.fml_seg_objects(ends)


def _segs_to_bis(segs, ends):
    """影子对拍：把非 chan 段对象转成 CBi 链，供走势层 _run_seg_list 使用。"""
    pts: List[Tuple[int, str, float]] = []
    for sg in segs:
        up = sg.is_up()
        s_bar, e_bar = _bar_of(sg, ends), _end_bar_of(sg, ends)
        p0 = (s_bar, "L" if up else "H", sg.get_begin_val())
        p1 = (e_bar, "H" if up else "L", sg.get_end_val())
        if not pts or pts[-1][0] != p0[0]:
            pts.append(p0)
        pts.append(p1)
    return _build_bis(pts)


def _fix_fml_seg_objects(segs, ends):
    """v7.97h（2026-12-20 用户裁定 选项A）：走势层输入的 FML 段先过 6.x 修订。

    交易师 70ab/95ab/96ab 的 6.x 块（6.1c/6.1d 三轮收敛 + 6.2c 同向合并 + 6.2d 首尾相接）
    直接改写 段起/段终/段计数，SS 走势层读到的是修订后的段；此处与交易师同口径，
    用修订后的笔端点重建 FmlSeg 再喂 _run_seg_list。
    """
    from p21_engine.fml_segshadow import FmlSeg

    笔位 = [int(p[0]) for p in ends]
    笔价 = [float(p[2]) for p in ends]
    笔型 = [1 if p[1] == "H" else -1 for p in ends]
    段起 = [sg.start_bi.idx for sg in segs]
    段终 = [sg.end_bi.idx for sg in segs]
    段向 = [1 if sg.is_up() else -1 for sg in segs]
    段起, 段终, 段向, 起位, 起价, 起型, 终位, 终价, 终型 = fix_seg_endpoints(
        笔位, 笔价, 笔型, 段起, 段终, 段向, rounds=3, merge_same=True)
    out = []
    for i in range(len(段起)):
        s, e = int(段起[i]), int(段终[i])
        prices = 笔价[s:e + 2]
        sk = "H" if 起型[i] == 1 else "L"
        ek = "H" if 终型[i] == 1 else "L"
        out.append(FmlSeg(i, s, e, 段向[i], 起价[i], 终价[i],
                          max(prices), min(prices), sk, ek))
    return out


def segseg_structure(rows: List[Dict[str, Any]],
                     extreme_dev_pct: float = EXTREME_DEV_PCT,
                     extreme_min_bi: int = EXTREME_MIN_BI,
                     pens_list: Optional[List[Tuple[int, str, float]]] = None) -> Dict[str, Any]:
    """→ {'seg_count', 'segseg': [...], 'points': [...]}。

    每个 segseg:
        {idx, start_bar, end_bar, start_day, end_bar_day, dir, seg_cnt, zs:[(zg,zd)...]}
    每个 point（父层锚点候选）:
        {bar, price, type:'H'/'L', src:'segseg_end'|'segseg_ext', level:'daily'}
        · segseg_end：segseg 首尾端点，价格/bar 已用「该端点所在 seg 区间真极值」修正
        · segseg_ext：segseg 内部某 seg 的真极值与两端确认价最大偏离 >= extreme_dev_pct 时收进来
                      （000825 的 3.04 属此类：seg 确认 3.87，真低点 3.04，偏离 27%）
    """
    ends = list(pens_list) if pens_list is not None else pens(rows)
    if len(ends) < 8:
        return {"seg_count": 0, "segseg": [], "points": []}

    bis = _build_bis(ends)
    segs = _seg_list(ends)
    # 与交易师 70ad P3（段计数>=3）对齐：3 条线段即可构造走势段
    if len(segs) < 3:
        return {"seg_count": len(segs), "segseg": [], "points": []}

    if segs and getattr(segs[0], "_is_fml", False):
        segs = _fix_fml_seg_objects(segs, ends)
        if len(segs) < 3:
            return {"seg_count": len(segs), "segseg": [], "points": [], "zs_last": None}
        segsegs = _run_seg_list(_segs_to_bis(segs, ends))
    else:
        segsegs = _run_seg_list(segs)

    out_segseg: List[Dict[str, Any]] = []
    points: List[Dict[str, Any]] = []

    for ss in segsegs:
        inner = segs[ss.start_bi.idx:ss.end_bi.idx + 1]
        # 三线段重叠中枢
        zs_lst: List[Tuple[float, float]] = []
        for k in range(len(inner) - 2):
            a, b, c = inner[k], inner[k + 1], inner[k + 2]
            zg = min(a._high(), b._high(), c._high())
            zd = max(a._low(), b._low(), c._low())
            if zg > zd:
                zs_lst.append((round(zg, 2), round(zd, 2)))

        # 首尾端点：先按 chan.py 确认点，再按【整个 segseg 段】区间真极值修正。
        # v7.95x（2026-12-03 用户裁定，300177）：窗口原为「首/末单个 seg」，
        #   会漏掉段内深回调的真极值——300177 的 3.40@3072 落在 UP 线段
        #   (2890→3276) 内部，chan.py 特征序列不转折（非 bug），只能靠事后
        #   区间真极值兜回；这与 seg_level_points 的整段窗口对齐。
        start_seg, end_seg = inner[0], inner[-1]
        s_bar = _bar_of(start_seg, ends)
        e_bar = _end_bar_of(end_seg, ends)
        s_confirm_price = start_seg.get_begin_val()
        e_confirm_price = end_seg.get_end_val()
        # 起点方向：segseg 起笔方向的反向（起点是上段的终点）
        start_want_high = start_seg.is_up() is False  # 下跌段起点取高点
        end_want_high = end_seg.is_up()

        s_bar2, s_price = _extreme_in(rows, s_bar, e_bar, start_want_high)
        e_bar2, e_price = _extreme_in(rows, s_bar, e_bar, end_want_high)
        # 保护：段内极值顺序反转时回退为 chan.py 确认点
        if s_bar2 >= e_bar2:
            s_bar2, s_price = s_bar, s_confirm_price
            e_bar2, e_price = e_bar, e_confirm_price
        else:
            if abs(s_price - s_confirm_price) < 1e-9:
                s_bar2, s_price = s_bar, s_confirm_price
            if abs(e_price - e_confirm_price) < 1e-9:
                e_bar2, e_price = e_bar, e_confirm_price

        out_segseg.append({
            "idx": ss.idx,
            "start_bar": s_bar2,
            "end_bar": e_bar2,
            "start_day": rows[s_bar2].get("d"),
            "end_day": rows[e_bar2].get("d"),
            "dir": "down" if ss.is_down() else "up",
            "seg_cnt": ss.end_bi.idx - ss.start_bi.idx + 1,
            "zs": zs_lst,
            # 2026-11-29（600405 假收口）：保存极值修正后的首尾价，供缺口合并判定用
            "start_price": round(s_price, 2),
            "end_price": round(e_price, 2),
            # 首尾方向（供缺口合并后生成 points 用）
            "start_want_high": bool(start_want_high),
            "end_want_high": bool(end_want_high),
        })

    # 2026-11-29（600405 4.90 假收口）：缺口合并。
    #   chan.py 的 CSegListChan 用「特征序列分型」判线段转折，会在下跌/上涨走势中
    #   出现中继反弹/回调时提前收口，造成相邻 segseg 之间出现 bar 缺口（前一个
    #   end_bar < 后一个 start_bar）。600405 的 segseg[5] 终点 4.90（1795）后股价
    #   又创新低 4.45（1880），正是假收口：下跌走势并未在 4.90 收口，4.45 才是真底。
    #   修复①：若缺口段极值创新低/新高于前一终点，则把前一终点后移到缺口真极值。
    # 2026-12-02（000025 12.75 中途点）：缺口合并也要处理 nxt 起点。
    #   修复②：缺口段真极值如果比 nxt 起点更极端（下跌走势后的上涨走势起点应取缺口真低；
    #           上涨走势后的下跌走势起点应取缺口真高），则把 nxt 起点前移到缺口真极值。
    #   000025 例：idx=5 终点 12.27（4320）正确，idx=6 起点应从 12.75（4418）前移到 12.27（4320），
    #             因为 12.27 是整个底部唯一真低，上涨走势应从此点起算。
    for i in range(len(out_segseg) - 1):
        cur, nxt = out_segseg[i], out_segseg[i + 1]
        if nxt["start_bar"] <= cur["end_bar"]:
            continue  # 无缝或重叠，正常
        gap_lo, gap_hi = cur["end_bar"], nxt["start_bar"]
        if cur["dir"] == "down":
            x_bar, x_price = _extreme_in(rows, gap_lo, gap_hi, want_high=False)
            # 修复①：cur 终点后移到缺口真低
            if round(x_price, 2) < cur["end_price"]:
                cur["end_bar"] = x_bar
                cur["end_day"] = rows[x_bar].get("d")
                cur["end_price"] = round(x_price, 2)
            # 修复②：nxt（上涨走势）起点前移到缺口真低
            if round(x_price, 2) < nxt["start_price"]:
                nxt["start_bar"] = x_bar
                nxt["start_day"] = rows[x_bar].get("d")
                nxt["start_price"] = round(x_price, 2)
                nxt["start_want_high"] = False  # 起点变为低点
        else:
            x_bar, x_price = _extreme_in(rows, gap_lo, gap_hi, want_high=True)
            # 修复①：cur 终点后移到缺口真高
            if round(x_price, 2) > cur["end_price"]:
                cur["end_bar"] = x_bar
                cur["end_day"] = rows[x_bar].get("d")
                cur["end_price"] = round(x_price, 2)
            # 修复②：nxt（下跌走势）起点前移到缺口真高
            if round(x_price, 2) > nxt["start_price"]:
                nxt["start_bar"] = x_bar
                nxt["start_day"] = rows[x_bar].get("d")
                nxt["start_price"] = round(x_price, 2)
                nxt["start_want_high"] = True  # 起点变为高点

    # 9.5) 缺口合并后整窗口极值重扫（与交易师 70ad v7.96r 同口径）
    #   缺口合并只把端点移到缺口极值，未按扩展后的完整 [start_bar, end_bar] 重新取极值，
    #   会残留旧窗口确认点（300255 周线 15.55→9.74、300263 周线 25.92→9.02、
    #   300278 日线 17.99→21.88）。这里统一按最终窗口重扫首尾，并以 dir 重写方向标记。
    for ss in out_segseg:
        up = ss["dir"] == "up"
        lo_bar, hi_bar = sorted((ss["start_bar"], ss["end_bar"]))
        s_bar2, s_price = _extreme_in(rows, lo_bar, hi_bar, want_high=not up)
        e_bar2, e_price = _extreme_in(rows, lo_bar, hi_bar, want_high=up)
        # 保护：重扫后时间顺序必须合法（起点严格早于终点），否则回退重扫前值
        if s_bar2 < e_bar2:
            ss["start_bar"] = s_bar2
            ss["end_bar"] = e_bar2
            ss["start_day"] = rows[s_bar2].get("d")
            ss["end_day"] = rows[e_bar2].get("d")
            ss["start_price"] = round(s_price, 2)
            ss["end_price"] = round(e_price, 2)
            # 必须按走势方向重写，不能沿用合并前的 start/end_want_high
            ss["start_want_high"] = not up
            ss["end_want_high"] = up

    # 由合并后的 out_segseg 生成主锚点 points（首尾端点）
    for ss in out_segseg:
        if not points or points[-1]["bar"] != ss["start_bar"]:
            points.append({"bar": ss["start_bar"], "price": ss["start_price"],
                           "type": "H" if ss["start_want_high"] else "L",
                           "src": "segseg_end", "level": "daily", "tier": "primary"})
        points.append({"bar": ss["end_bar"], "price": ss["end_price"],
                       "type": "H" if ss["end_want_high"] else "L",
                       "src": "segseg_end", "level": "daily", "tier": "primary"})

    # 次锚点：segseg 内部每个 seg 的真极值 vs 两端确认价的最大偏离
    seen = {p["bar"] for p in points}
    for ss in segsegs:
        inner = segs[ss.start_bi.idx:ss.end_bi.idx + 1]
        for sg in inner:
            lo_bar = _bar_of(sg, ends)
            hi_bar = _end_bar_of(sg, ends)
            want_high = sg.is_up()
            x_bar, x_price = _extreme_in(rows, lo_bar, hi_bar, want_high)
            if x_bar in seen:
                continue
            conf_a, conf_b = sg.get_begin_val(), sg.get_end_val()
            base = max(conf_a, conf_b) if want_high else min(conf_a, conf_b)
            if base <= 0:
                continue
            dev = abs(x_price - base) / base
            cnt = sg.end_bi.idx - sg.start_bi.idx + 1
            if dev >= extreme_dev_pct and cnt >= extreme_min_bi:
                points.append({"bar": x_bar, "price": round(x_price, 2),
                               "type": "H" if want_high else "L",
                               "src": "segseg_ext", "level": "daily", "tier": "primary"})
                seen.add(x_bar)

    # 次级锚点（2026-11-29 用户裁定：「300075 的 10.40 是次级锚点」）：
    #   segseg 内部的线段端点（非 segseg 首尾），tier="secondary"。
    #   价格直接用线段确认价（get_begin_val/get_end_val），不做极值修正——
    #   次级锚点定位的是「线段转折」本身，不是区间极值。
    for sg in segs:
        sbar = _bar_of(sg, ends)
        ebar = _end_bar_of(sg, ends)
        s_price = sg.get_begin_val()
        e_price = sg.get_end_val()
        if sbar not in seen:
            points.append({"bar": sbar, "price": round(s_price, 2),
                           "type": "L" if sg.is_up() else "H",
                           "src": "seg_end", "level": "daily", "tier": "secondary"})
            seen.add(sbar)
        if ebar not in seen:
            points.append({"bar": ebar, "price": round(e_price, 2),
                           "type": "H" if sg.is_up() else "L",
                           "src": "seg_end", "level": "daily", "tier": "secondary"})
            seen.add(ebar)

    points.sort(key=lambda p: p["bar"])

    # v7.96a（2026-12-04 用户裁定）：子层锚点池 = 最后一个「含中枢」走势的中枢四点。
    #   v7.97o：改与结构层 canonical_zs_from_items 同口径（Z 走势段 + 定理一/定理二），
    #   段数>=4 首段作进入段跳过(k=1)，仅3段从第1段起扫(k=0)。这里只给结构定位（中枢段范围 + 每段 bar 区间 + 类型），
    #   价格由调用方从 seg_lv（整段真极值修正后）回查，保证与子层锚点池同源。
    zs_last = None
    for ss in reversed(segsegs):
        inner_ss = segs[ss.start_bi.idx:ss.end_bi.idx + 1]
        cs_ss = canonical_zs_from_items(inner_ss)
        if cs_ss:
            c0 = cs_ss[0]
            i_ss = c0['k']
            j_ss = c0['last']              # 离开段下标(中枢覆盖 inner_ss[i_ss:j_ss])
            zd, zg = float(c0['zd']), float(c0['zg'])
            zs_last = {
                "segseg_idx": ss.idx,
                "dir": "UP" if ss.is_up() else "DOWN",
                "zd": round(zd, 2), "zg": round(zg, 2),
                "seg_from": i_ss, "seg_to": j_ss - 1,
                # 进入段端点（中枢 dd1/gg1 候选，用户口径：起点→进入段端点→中枢四点→离开段）
                "enter": ({"bar0": _bar_of(inner_ss[i_ss - 1], ends),
                           "bar1": _end_bar_of(inner_ss[i_ss - 1], ends),
                           "type": "H" if inner_ss[i_ss - 1].is_up() else "L",
                           "price": round(float(inner_ss[i_ss - 1].get_end_val()), 2)}
                          if i_ss >= 1 else None),
                "segs": [{"bar0": _bar_of(sg, ends), "bar1": _end_bar_of(sg, ends),
                          "type": "H" if sg.is_up() else "L",
                          "price": round(float(sg.get_end_val()), 2)}
                         for sg in inner_ss[i_ss:j_ss]],
            }
            break

    return {"seg_count": len(segs), "segseg": out_segseg, "points": points,
            "zs_last": zs_last}


def fix_seg_endpoints(笔位: List[int], 笔价: List[float], 笔型: List[int],
                      段起: List[int], 段终: List[int], 段向: List[int],
                      rounds: int = 3, merge_same: bool = True):
    """69 号（2026-12-09 用户裁定）段端点收敛：6.1c/6.1d 三轮 + 6.2c 同向合并 + 6.2d 首尾相接。

    全部下标都在「笔端点索引」空间：段 s 覆盖笔 [段起[s], 段终[s]+1]（含两端端点笔）。
    输出端点价/位直接取笔端点（笔位/笔价/笔型），不搜 K 线窗口——
    这是 69 号相对旧版 seg_level_points（_extreme_in 原始 K 线极值）的核心口径变化。

    返回 (段起, 段终, 段向, 修起位, 修起价, 修起型, 修终位, 修终价, 修终型)。
    merge_same=False 时跳过 6.2c（供 ER 确认层使用，避免删减已确认端点）。
    """
    n = len(段起)
    if n == 0:
        return ([], [], [], [], [], [], [], [], [])
    段起 = [int(x) for x in 段起]
    段终 = [int(x) for x in 段终]
    段向 = [int(x) for x in 段向]
    修起位 = [笔位[s] for s in 段起]
    修起价 = [笔价[s] for s in 段起]
    修起型 = [笔型[s] for s in 段起]
    修终位 = [笔位[e + 1] for e in 段终]
    修终价 = [笔价[e + 1] for e in 段终]
    修终型 = [笔型[e + 1] for e in 段终]

    for _ in range(max(1, int(rounds))):
        # 6.1c 终点极值：UP 取段内最高、DOWN 取段内最低；终点前移后同步后段起点
        for s in range(n):
            ep = 段起[s]
            best = 笔价[ep]
            for k in range(段起[s] + 1, 段终[s] + 2):
                v = 笔价[k]
                if (段向[s] == 1 and v > best) or (段向[s] == -1 and v < best):
                    ep, best = k, v
            if 段起[s] < ep < 段终[s] + 1:
                段终[s] = ep - 1
                修终位[s] = 笔位[ep]; 修终价[s] = 笔价[ep]; 修终型[s] = 笔型[ep]
                if s + 1 < n:
                    段起[s + 1] = ep
        # 6.1d 起点极值：DOWN 段起点取最高、UP 段起点取最低；起点后移时延长前段终点
        for s in range(1, n):
            ep = 段起[s]
            best = 笔价[ep]
            for k in range(段起[s] + 1, 段终[s] + 2):
                v = 笔价[k]
                if (段向[s] == -1 and v > best) or (段向[s] == 1 and v < best):
                    ep, best = k, v
            if 段起[s] < ep < 段终[s] + 1:
                段起[s] = ep
                段终[s - 1] = ep - 1
                修终位[s - 1] = 笔位[ep]; 修终价[s - 1] = 笔价[ep]; 修终型[s - 1] = 笔型[ep]
                修起位[s] = 笔位[ep]; 修起价[s] = 笔价[ep]; 修起型[s] = 笔型[ep]

    if merge_same and n > 1:
        # 6.2c 相邻段终点同型则合并，只保留更极端的终点（H 取高 / L 取低）
        arrs = [段起, 段终, 段向, 修起位, 修起价, 修起型, 修终位, 修终价, 修终型]
        w = 0
        for r in range(n):
            if w == 0:
                for a in arrs:
                    a[0] = a[r]
                w = 1
            elif 修终型[r] == 修终型[w - 1]:
                if (修终型[r] == 1 and 修终价[r] > 修终价[w - 1]) or \
                   (修终型[r] == -1 and 修终价[r] < 修终价[w - 1]):
                    修终位[w - 1] = 修终位[r]
                    修终价[w - 1] = 修终价[r]
                    段终[w - 1] = 段终[r]
            else:
                for a in arrs:
                    a[w] = a[r]
                w += 1
        n = w
        段起, 段终, 段向, 修起位, 修起价, 修起型, 修终位, 修终价, 修终型 = \
            [a[:n] for a in arrs]

    # 6.2d 交接连续性：后段起点强制 = 前段终点
    for i in range(1, n):
        段起[i] = 段终[i - 1] + 1
        修起位[i] = 修终位[i - 1]
        修起价[i] = 修终价[i - 1]
        修起型[i] = 修终型[i - 1]
    return (段起, 段终, 段向, 修起位, 修起价, 修起型,
            修终位, 修终价, 修终型)


def seg_level_points(rows: List[Dict[str, Any]],
                     pens_list: Optional[List[Tuple[int, str, float]]] = None) -> List[Tuple[int, str, float]]:
    """seg 级端点池（B 口径）：线段端点 + 69 号段端点收敛。

    用途：区间套锚点池（子层锚点池），与父层 segseg_structure 同构、层级降一级。
        父层 = 笔 → 线段 → segseg（走势端点）
        子层 = 笔 → 线段（seg 端点），返回与 _bundle["pens"] 同形式 [(bar,'H'/'L',price),...]。

    口径（2026-12-09 用户裁定，同步 69 号）：
        · 段端点 = 笔端点（笔位/笔价），不再用 _extreme_in 在原始 K 线上搜极值；
        · 段端点 = 段内真极值（UP 终点取最高 / 起点取最低，DOWN 反之），三轮收敛；
        · 后段起点 = 前段终点（6.2d，首尾相接）；
        · 相邻终点同型则合并，保证严格高低交替（6.2c）；
        · 未确认尾段照画（不过滤 is_sure）。
    """
    ends = list(pens_list) if pens_list is not None else pens(rows)
    if len(ends) < 8:
        return []
    segs = _seg_list(ends)
    if len(segs) < 4:
        return []

    笔位 = [int(p[0]) for p in ends]
    笔价 = [float(p[2]) for p in ends]
    笔型 = [1 if p[1] == "H" else -1 for p in ends]
    段起 = [sg.start_bi.idx for sg in segs]
    段终 = [sg.end_bi.idx for sg in segs]
    段向 = [1 if sg.is_up() else -1 for sg in segs]

    # v7.97h（2026-12-20）：rounds 6→3 对齐交易师 6.x 块「修轮<3」（600076 seg[1/2] 端点上 6 轮会多移）。
    段起, 段终, 段向, 起位, 起价, 起型, 终位, 终价, 终型 = fix_seg_endpoints(
        笔位, 笔价, 笔型, 段起, 段终, 段向, rounds=3)

    # 6.4 输出折线端点（6.2d 后相邻段共享端点，这里只按 bar 单调去重）
    out: List[Tuple[int, str, float]] = []
    for i in range(len(段起)):
        for bar, typ, price in ((起位[i], 起型[i], 起价[i]),
                                (终位[i], 终型[i], 终价[i])):
            item = (int(bar), "H" if typ == 1 else "L", round(float(price), 2))
            if not out or item[0] > out[-1][0]:
                out.append(item)
            elif item[0] == out[-1][0]:
                out[-1] = item
    return out


# ---------------------------------------------------------------------------
# chan.py 原生买卖点（BSP）接入（2026-12-01 施工单获批，用户三项追加裁定）
#
#   - klc 载体：vendor CKLine_List 逐根 add_single_klu，保留真实 klus/MACD 与
#     next/pre 链（替换本文件既有 _make_klc 的「单点合成 klc」，仅供 BSP 使用；
#     segseg_structure / seg_level_points 仍走原路径，不改）。
#   - 笔：仍用生产 pens()；端点就地覆盖 klc 的 high/low 并 set_fx，不改 lst/next/pre/idx。
#   - BSP：按 CKLine_List.cal_seg_and_zs 的顺序跑 seg/zs/segseg/segzs/BSP。
#   与 %TEMP%\full_market_ab.py 原型逐字节同构（全市场 5077 票 0 崩溃 / 0 碰撞）。
# ---------------------------------------------------------------------------

# A 口径旧配置（施工前 v7.97r，供 A/B 回退对照用；CChanConfig 默认值与 73e 一致，
# 差异只在结构层笔/线段/走势修正流水线本身）
_BSP_CONF_BASE = CChanConfig({
    "bi_strict": True,
    "seg_algo": "chan",
    "zs_algo": "normal",
    "zs_combine": True,
    "one_bi_zs": False,
    "print_warning": False,
})

# 73e 口径显式锁定（2027-01-02 施工单）：bi_strict=True / bi_fx_check='strict' /
# gap_as_kl=False / bi_allow_sub_peak=True（不启用 update_peak 次峰撤笔）
_BSP_CONF = CChanConfig({
    "bi_strict": True,
    "bi_fx_check": "strict",
    "gap_as_kl": False,
    "bi_allow_sub_peak": True,
    "seg_algo": "chan",
    "zs_algo": "normal",
    "zs_combine": True,
    "one_bi_zs": False,
    "print_warning": False,
})

_BSP_KL_TYPE = {
    "1d": KL_TYPE.K_DAY,
    "1w": KL_TYPE.K_WEEK,
    "60m": KL_TYPE.K_60M,
    "30m": KL_TYPE.K_30M,
    "5m": KL_TYPE.K_5M,
}

# 首轮映射（用户 2026-12-01 裁定）：1/2/2s 映射；1p、3a、3b 不映射，仅明细可见。
_BSP_BASE_KIND = {"1": "B1_candidate", "2": "B2_strict", "2s": "B2_oscillation"}

_TIER_FN = None
_STD_FN = None


def _bsp_tier_standard(kind: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """kind → (tier, standard)，走 signal_tiers 单一事实来源；不可用时返回 (None, None)。"""
    global _TIER_FN, _STD_FN
    if _TIER_FN is None:
        try:
            from chanlun_visual.signal_tiers import standard_of, tier_of

            _TIER_FN, _STD_FN = tier_of, standard_of
        except Exception:
            _TIER_FN = _STD_FN = False
    if not kind or _TIER_FN is False:
        return None, None
    return _TIER_FN(kind), _STD_FN(kind)


def _bsp_kind_of(bsp_type: str, is_buy: bool) -> Optional[str]:
    """BSP 类型 → 候选 kind；1p/3a/3b 不映射返回 None（首轮裁定）。"""
    base = _BSP_BASE_KIND.get(bsp_type)
    if base is None:
        return None
    return base if is_buy else base.replace("B", "S", 1)


# 区间套成组容差：各级 BSP 终2 的 bar 落在同一终2 ±N 根内视为同一终点
_NEST_BAR_TOL = 3

# BSP 类型 → 卡面/证据文案（2026-12-18 用户裁定：去掉 _nature_of 自研的趋势/盘整
# 判定，纯按 chan.py BSP type 直译）。vendor T1（type=1）改为严格趋势定义
# （2026-12-27 用户选 A）：段内 canonical 中枢相邻每对按中心定理二同向延续
# （后GG<前DD 或 后DD>前GG 且全同向）才落 T1；否则落 T1P（type=1p，盘整背驰）。
_TYPE_NATURE = {
    "1": "趋势背驰",
    "1p": "盘整背驰",
    "2": "二类回抽",
    "2s": "二类回抽",
    "3a": "三类突破",
    "3b": "三类突破",
}


def _norm_bsp_rows(bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """统一成 pens() 需要的行：d/h/l/o/c；同时兼容引擎 bars 的 date/high/low/open/close。"""
    rows: List[Dict[str, Any]] = []
    for r in bars:
        d = r.get("d") if r.get("d") is not None else r.get("date")
        h = r.get("h") if r.get("h") is not None else r.get("high")
        low = r.get("l") if r.get("l") is not None else r.get("low")
        o = r.get("o") if r.get("o") is not None else r.get("open")
        c = r.get("c") if r.get("c") is not None else r.get("close")
        o = float(o) if o is not None else (float(c) if c is not None else float(h))
        c = float(c) if c is not None else o
        rows.append({"d": str(d), "h": float(h), "l": float(low), "o": o, "c": c})
    return rows


def _bsp_ctime(day: str) -> CTime:
    """日期串 → CTime；日线用 23:59 收盘口径，分钟线保留 HH:MM。"""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?", day)
    if not m:
        raise ValueError("日期无法解析: {}".format(day))
    hour = int(m.group(4)) if m.group(4) else 23
    minute = int(m.group(5)) if m.group(5) else 59
    return CTime(int(m.group(1)), int(m.group(2)), int(m.group(3)), hour, minute)


def _build_real_klc(rows: List[Dict[str, Any]], timeframe: str = "1d"):
    """rows → vendor CKLine_List（真实 klus/MACD/next 链）与 bar 下标→klc 映射。"""
    kl = CKLine_List(_BSP_KL_TYPE.get(timeframe, KL_TYPE.K_DAY), _BSP_CONF)
    kl.seg_list = _StructSegListChan(kl.seg_list.config, kl.seg_list.lv)
    kl.segseg_list = _StructSegListChan(kl.segseg_list.config, kl.segseg_list.lv)
    for i, r in enumerate(rows):
        klu = CKLine_Unit(
            {
                DATA_FIELD.FIELD_TIME: _bsp_ctime(r["d"]),
                DATA_FIELD.FIELD_OPEN: r["o"],
                DATA_FIELD.FIELD_HIGH: r["h"],
                DATA_FIELD.FIELD_LOW: r["l"],
                DATA_FIELD.FIELD_CLOSE: r["c"],
            },
            autofix=True,
        )
        klu.set_idx(i)
        kl.add_single_klu(klu)
    bar2klc: Dict[int, CKLine] = {}
    for k in kl.lst:
        for u in k.lst:
            bar2klc[u.idx] = k
    return kl, bar2klc


def _wrap_endpoint_klc(real_klc: CKLine, kind: str, price: float) -> None:
    """笔端点就地覆盖 klc 的极值并定分型；不改 lst/next/pre/idx。"""
    if kind == "H":
        real_klc._CKLine_Combiner__high = price
        real_klc.set_fx(FX_TYPE.TOP)
    else:
        real_klc._CKLine_Combiner__low = price
        real_klc.set_fx(FX_TYPE.BOTTOM)


# ---------------------------------------------------------------------------
# 73e 真实 K 线优先 + 完整历史基线（2027-01-02 施工单）
#   笔层  ：K 线合并 + 笔生成（首笔极值/短破笔/末尾虚笔）+ 端点映射精修
#           （首笔起始边界/0.5% 原始 K 极值精修/相邻笔端点同步）+ 4.0 首段补笔
#   线段层：修正笔重跑 _StructSegListChan + 5.5 真实极值防吞噬
#   走势层：修正线段当笔重跑 + 5.5 防吞噬 + 5.6 尾部补段 + 5.7 原始 K 边界迭代
#           + 末边界前移补尾 + 前缀补段（首边界距最早 bar > 50 根）
# 真源：work/fml_v792_review/73_交易师_chanpy走势画线_20270102.txt
# ---------------------------------------------------------------------------


class _Bi73e(CBi):
    """73e 修正笔（CBi 兼容）：端点 bar/价取 73e 修正值，klc/klu 指向真实 K 线。

    begin_klc/end_klc 用真实合并 KLC（沿 next 链给 MACD 背驰计算用），
    get_begin_val/get_end_val/_high/_low 返回 73e 修正端点价（可为 raw 极值）。
    """

    def __init__(self, idx, begin_bar, begin_price, end_bar, end_price, direction, is_sure,
                 begin_klc, end_klc, begin_klu, end_klu):
        # 不走 CBi.__init__/set/check：真实 KLC 极值与修正端点价可能不一致
        self._CBi__dir = BI_DIR.UP if direction > 0 else BI_DIR.DOWN
        self._CBi__idx = int(idx)
        self._CBi__type = BI_TYPE.STRICT
        self._CBi__begin_klc = begin_klc
        self._CBi__end_klc = end_klc
        self._CBi__is_sure = bool(is_sure)
        self._CBi__used_to_be_sure = bool(is_sure)
        self._CBi__sure_end = []
        self._CBi__seg_idx = None
        self.parent_seg = None
        self.bsp = None
        self.next = None
        self.pre = None
        self._memoize_cache = {}
        self._begin_bar = int(begin_bar)
        self._end_bar = int(end_bar)
        self._begin_val = float(begin_price)
        self._end_val = float(end_price)
        self._begin_klu = begin_klu
        self._end_klu = end_klu

    def clean_cache(self):
        self._memoize_cache = {}

    def check(self):
        return None

    def get_begin_val(self):
        return self._begin_val

    def get_end_val(self):
        return self._end_val

    def get_begin_klu(self):
        return self._begin_klu

    def get_end_klu(self):
        return self._end_klu

    def _high(self):
        return self._end_val if self.is_up() else self._begin_val

    def _low(self):
        return self._begin_val if self.is_up() else self._end_val

    def _mid(self):
        return (self._begin_val + self._end_val) / 2

    def amp(self):
        return abs(self._end_val - self._begin_val)

    def get_klu_cnt(self):
        return abs(self._end_bar - self._begin_bar) + 1

    def get_klc_cnt(self):
        return max(1, self.end_klc.idx - self.begin_klc.idx + 1)


def _73e_klc_and_bis(rows: List[Dict[str, Any]]):
    """73e 笔层 1~2 节：K 线合并 + 笔生成（首笔极值/短破笔/末尾虚笔）。

    返回 (klcs, bis)：
      klcs: 合并 KLC 列表，dict(h, l, d, fx, hp, lp)，下标=KLC 序号（0=最早）；
            hp/lp = 极值对应原始 bar 下标（最后一个达到极值的 bar）。
      bis: 笔列表，dict(bb, be, dir, is_sure)，bb/be = KLC 序号，dir=1/-1。
    """
    n = len(rows)
    klcs: List[Dict[str, Any]] = []
    bis: List[Dict[str, Any]] = []
    free_klc: List[int] = []
    last_end = -1

    def _ok_fx(exi: int, mid: int, fx_exi: int) -> bool:
        """can_make_bi(严格) + end_is_peak（对应 73e 源码 L188-239）。"""
        if exi <= 0 or exi + 1 >= len(klcs):
            return False
        if fx_exi == 1:
            ih = max(klcs[mid - 1]["h"], klcs[mid]["h"], klcs[mid + 1]["h"])
            sl = min(klcs[exi - 1]["l"], klcs[exi]["l"], klcs[exi + 1]["l"])
            if not (klcs[exi]["h"] > ih and klcs[mid]["l"] < sl):
                return False
        else:
            il = min(klcs[mid - 1]["l"], klcs[mid]["l"], klcs[mid + 1]["l"])
            chh = max(klcs[exi - 1]["h"], klcs[exi]["h"], klcs[exi + 1]["h"])
            if not (klcs[exi]["l"] < il and klcs[mid]["h"] > chh):
                return False
        # end_is_peak(exi, mid)
        if fx_exi == -1:
            cmp_v = klcs[mid]["h"]
            for jj in range(exi + 1, mid):
                if klcs[jj]["h"] > cmp_v:
                    return False
        else:
            cmp_v = klcs[mid]["l"]
            for jj in range(exi + 1, mid):
                if klcs[jj]["l"] < cmp_v:
                    return False
        return True

    for i in range(n):
        nh = float(rows[i]["h"])
        nl = float(rows[i]["l"])
        if not klcs:
            klcs.append({"h": nh, "l": nl, "d": 1, "fx": 0, "hp": i, "lp": i})
            continue
        last = klcs[-1]
        ch, cl = last["h"], last["l"]
        comb = False
        dir_new = 0
        if (ch >= nh and cl <= nl) or (ch <= nh and cl >= nl):
            comb = True
        else:
            if ch > nh and cl > nl:
                dir_new = -1
            if ch < nh and cl < nl:
                dir_new = 1
        if comb:
            if last["d"] == 1:
                if (nh != nl) or (nh != ch):
                    last["h"] = max(ch, nh)
                    last["l"] = max(cl, nl)
            else:
                if (nh != nl) or (nl != cl):
                    last["h"] = min(ch, nh)
                    last["l"] = min(cl, nl)
            if nh == last["h"]:
                last["hp"] = i
            if nl == last["l"]:
                last["lp"] = i
            continue
        klcs.append({"h": nh, "l": nl, "d": dir_new, "fx": 0, "hp": i, "lp": i})
        if len(klcs) < 3:
            continue
        mid = len(klcs) - 2
        m = klcs[mid]
        m["fx"] = 0
        if (klcs[mid - 1]["h"] < m["h"] and klcs[mid + 1]["h"] < m["h"]
                and klcs[mid - 1]["l"] < m["l"] and klcs[mid + 1]["l"] < m["l"]):
            m["fx"] = 1
        if (klcs[mid - 1]["h"] > m["h"] and klcs[mid + 1]["h"] > m["h"]
                and klcs[mid - 1]["l"] > m["l"] and klcs[mid + 1]["l"] > m["l"]):
            m["fx"] = -1
        fx = m["fx"]
        if fx == 0:
            continue
        if not bis:
            # try_create_first_bi：扫 free_klc_lst，多候选取最极端起点（73e 笔破坏=1）
            found = False
            best_i = -1
            best_v = 0.0
            for exi in free_klc:
                if klcs[exi]["fx"] == fx:
                    continue
                if mid - exi < 4:
                    continue
                if not _ok_fx(exi, mid, klcs[exi]["fx"]):
                    continue
                if not found:
                    best_i = exi
                    best_v = klcs[exi]["h"] if klcs[exi]["fx"] == 1 else klcs[exi]["l"]
                    found = True
                else:
                    if klcs[exi]["fx"] == 1 and klcs[exi]["h"] > best_v:
                        best_i = exi
                        best_v = klcs[exi]["h"]
                    if klcs[exi]["fx"] == -1 and klcs[exi]["l"] < best_v:
                        best_i = exi
                        best_v = klcs[exi]["l"]
            if found:
                bis.append({"bb": best_i, "be": mid,
                            "dir": 1 if klcs[best_i]["fx"] == -1 else -1,
                            "is_sure": 1})
                last_end = mid
            else:
                free_klc.append(mid)
                last_end = mid
        else:
            if fx == klcs[last_end]["fx"]:
                # try_update_end：同分型且更极端则终点顺延（>= / <=）
                lb = len(bis) - 1
                if bis[lb]["dir"] == 1 and fx == 1 and klcs[mid]["h"] >= klcs[bis[lb]["be"]]["h"]:
                    bis[lb]["be"] = mid
                    last_end = mid
                if bis[lb]["dir"] == -1 and fx == -1 and klcs[mid]["l"] <= klcs[bis[lb]["be"]]["l"]:
                    bis[lb]["be"] = mid
                    last_end = mid
            else:
                spanok = (mid - last_end >= 4)
                if not spanok and len(bis) >= 2 and mid - last_end >= 2:
                    # 短破笔特例：最后笔已破前笔起点，当前反向分型又反向破最后笔起点
                    b1 = bis[-1]
                    b2 = bis[-2]
                    if (b1["dir"] == -1 and klcs[b1["be"]]["l"] < klcs[b2["bb"]]["l"]
                            and fx == 1 and klcs[mid]["h"] > klcs[b1["bb"]]["h"]):
                        spanok = True
                    if (b1["dir"] == 1 and klcs[b1["be"]]["h"] > klcs[b2["bb"]]["h"]
                            and fx == -1 and klcs[mid]["l"] < klcs[b1["bb"]]["l"]):
                        spanok = True
                if spanok and _ok_fx(last_end, mid, klcs[last_end]["fx"]):
                    bis.append({"bb": last_end, "be": mid,
                                "dir": 1 if klcs[last_end]["fx"] == -1 else -1,
                                "is_sure": 1})
                    last_end = mid
                # update_peak 次峰撤笔关闭（73e bi_allow_sub_peak=True）
    # 2. 末尾虚笔（try_add_virtual_bi）
    if bis:
        lb = len(bis) - 1
        ei = bis[lb]["be"]
        tmpi = len(klcs) - 1
        if tmpi != ei:
            ext = False
            if bis[lb]["dir"] == 1 and klcs[tmpi]["h"] >= klcs[ei]["h"]:
                ext = True
            if bis[lb]["dir"] == -1 and klcs[tmpi]["l"] <= klcs[ei]["l"]:
                ext = True
            if ext:
                bis[lb]["be"] = tmpi
                bis[lb]["is_sure"] = 0
            else:
                found = False
                while tmpi > ei and not found:
                    ok = False
                    if tmpi - ei >= 4:
                        if klcs[ei]["fx"] == 1:
                            if klcs[tmpi]["d"] == -1:
                                ih = max(klcs[tmpi - 1]["h"], klcs[tmpi]["h"])
                                sl = min(klcs[ei - 1]["l"], klcs[ei]["l"], klcs[ei + 1]["l"])
                                if klcs[ei]["h"] > ih and klcs[tmpi]["l"] < sl:
                                    ok = True
                        if klcs[ei]["fx"] == -1:
                            if klcs[tmpi]["d"] == 1:
                                il = min(klcs[tmpi - 1]["l"], klcs[tmpi]["l"])
                                chh = max(klcs[ei - 1]["h"], klcs[ei]["h"], klcs[ei + 1]["h"])
                                if klcs[ei]["l"] < il and klcs[tmpi]["h"] > chh:
                                    ok = True
                        if ok:
                            if klcs[ei]["fx"] == -1:
                                cmp_v = klcs[tmpi]["h"]
                                for jj in range(ei + 1, tmpi):
                                    if klcs[jj]["h"] > cmp_v:
                                        ok = False
                                        break
                            if klcs[ei]["fx"] == 1:
                                cmp_v = klcs[tmpi]["l"]
                                for jj in range(ei + 1, tmpi):
                                    if klcs[jj]["l"] < cmp_v:
                                        ok = False
                                        break
                    if ok:
                        bis.append({"bb": ei, "be": tmpi,
                                    "dir": 1 if klcs[ei]["fx"] == -1 else -1,
                                    "is_sure": 0})
                        found = True
                    else:
                        tmpi -= 1
    return klcs, bis


def _73e_refine(rows: List[Dict[str, Any]], klcs, bis):
    """73e 第 3 节 + 4.0：端点映射回原始 K 线并精修，首段补笔。

    返回 (SP, SV, EP, EV, SD, SS)：每笔起/终 bar 下标、价、方向（1/-1）、确认（0/1）。
    """
    n = len(rows)
    SP: List[int] = []
    SV: List[float] = []
    EP: List[int] = []
    EV: List[float] = []
    SD: List[int] = []
    SS: List[int] = []
    lastp = 0
    lastv = 0.0
    for idx, b in enumerate(bis):
        c_mo = b["bb"]
        ei = b["be"]
        bd = b["dir"]
        if bd == 1:
            p1 = klcs[c_mo]["lp"]
            v1 = klcs[c_mo]["l"]
            p2 = klcs[ei]["hp"]
            v2 = klcs[ei]["h"]
        else:
            p1 = klcs[c_mo]["hp"]
            v1 = klcs[c_mo]["h"]
            p2 = klcs[ei]["lp"]
            v2 = klcs[ei]["l"]
        if idx == 0:
            if bd == -1:
                # 首笔向下：从 KLC0 到首笔起点扫描合并 KLC 高点，更高则锚定
                best_i = klcs[c_mo]["hp"]
                best_v = klcs[c_mo]["h"]
                for ki in range(0, c_mo + 1):
                    if klcs[ki]["h"] > best_v:
                        best_i = klcs[ki]["hp"]
                        best_v = klcs[ki]["h"]
                if best_v > v1:
                    p1 = best_i
                    v1 = best_v
            else:
                # 首笔向上：初始高点高于首笔顶且更早时由 4.0 补合成首笔（此处仅按 73e 留画线判断）
                pass
        else:
            # 相邻笔共享端点
            p1 = lastp
            v1 = lastv
        # 笔起点原始 K 极值精修（0.5%）：向下笔内更高 raw High / 向上笔内更低 raw Low
        op1, ov1, op2, ov2 = p1, v1, p2, v2
        if p1 <= p2:
            if bd == -1:
                best_i = p1
                best_v = v1
                for ki in range(p1, p2 + 1):
                    hv = float(rows[ki]["h"])
                    if hv > best_v:
                        best_i = ki
                        best_v = hv
                if best_v > v1 * 1.005:
                    p1 = best_i
                    v1 = best_v
            else:
                best_i = p1
                best_v = v1
                for ki in range(p1, p2 + 1):
                    lv = float(rows[ki]["l"])
                    if lv < best_v:
                        best_i = ki
                        best_v = lv
                if best_v < v1 * 0.995:
                    p1 = best_i
                    v1 = best_v
            # 笔终点原始 K 极值精修（0.5%）
            if bd == 1:
                best_i = p2
                best_v = v2
                for ki in range(p1, p2 + 1):
                    hv = float(rows[ki]["h"])
                    if hv > best_v:
                        best_i = ki
                        best_v = hv
                if best_v > v2 * 1.005:
                    p2 = best_i
                    v2 = best_v
            else:
                best_i = p2
                best_v = v2
                for ki in range(p1, p2 + 1):
                    lv = float(rows[ki]["l"])
                    if lv < best_v:
                        best_i = ki
                        best_v = lv
                if best_v < v2 * 0.995:
                    p2 = best_i
                    v2 = best_v
        # 防呆：单根大振幅 K 线同时吸引起点与终点精修导致塌缩（p1 >= p2）时，
        # 优先保留「起点原值 + 终点极值 bar」以吸收终点极值并保持相邻笔共享端点；
        # 若仍退化（终点极值 bar 就是原起点 bar，如周线异常 bar）则整笔回退原始映射。
        if p1 >= p2:
            p1, v1 = op1, ov1
            if p1 >= p2:
                p2, v2 = op2, ov2
        elif idx > 0 and (p1 != op1 or v1 != ov1):
            EP[idx - 1] = p1
            EV[idx - 1] = v1
        lastp = p2
        lastv = v2
        SP.append(p1)
        SV.append(v1)
        EP.append(p2)
        EV.append(v2)
        SD.append(bd)
        SS.append(int(b["is_sure"]))
    # 4.0 首段真实 K 优先：首笔向上且起始 KLC 区间存在更早的更高初始高点 →
    #     补入合成首笔「初始高点 → 首笔起点」
    if bis and SD and SD[0] == 1:
        c_mo = bis[0]["bb"]
        best_i = klcs[0]["hp"]
        best_v = klcs[0]["h"]
        for ki in range(1, c_mo + 1):
            if klcs[ki]["h"] > best_v:
                best_i = klcs[ki]["hp"]
                best_v = klcs[ki]["h"]
        if best_v > EV[0] and best_i < SP[0]:
            SP.insert(0, best_i)
            SV.insert(0, best_v)
            EP.insert(0, SP[1])
            EV.insert(0, SV[1])
            SD.insert(0, -1)
            SS.insert(0, 1)
    return SP, SV, EP, EV, SD, SS


def _73e_make_bis(rows, SP, SV, EP, EV, SD, SS, bar2klc, idx2klu):
    """修正端点数组 → _Bi73e 链（klc/klu 指向真实 K 线）。"""
    n = len(rows)
    valid = []
    for i in range(len(SD)):
        b_bar = max(0, min(n - 1, int(SP[i])))
        e_bar = max(0, min(n - 1, int(EP[i])))
        b_klc = bar2klc.get(b_bar)
        e_klc = bar2klc.get(e_bar)
        b_klu = idx2klu.get(b_bar)
        e_klu = idx2klu.get(e_bar)
        if b_klc is None or e_klc is None or b_klu is None or e_klu is None:
            continue
        valid.append((b_bar, float(SV[i]), e_bar, float(EV[i]), int(SD[i]),
                      bool(SS[i]), b_klc, e_klc, b_klu, e_klu))
    out: List[_Bi73e] = []
    for i, v in enumerate(valid):
        out.append(_Bi73e(i, v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9]))
    for i, bi in enumerate(out):
        bi.pre = out[i - 1] if i > 0 else None
        bi.next = out[i + 1] if i + 1 < len(out) else None
    return out


def _apply_55_absorb(SEGB, SEGE, SEGR, SEGS, SD, SV, EV, first_sg, nbx):
    """73e 5.5 真实 K 极值优先：线段/走势端点防吞噬（只改 SEGB/SEGE，不改方向与确认）。

    first_sg: 起始修正段下标（线段层=首个确认段；走势层=0 全部段）。
    """
    nseg = len(SEGB)
    if nseg == 0 or first_sg < 0 or first_sg >= nseg or nbx <= 0:
        return SEGB, SEGE
    SEGEO = list(SEGE)
    PREVE = SEGE[first_sg - 1] if first_sg > 0 else SEGB[first_sg] - 1
    for TI in range(first_sg, nseg):
        TD = SEGR[TI]
        TLIM = min(int(SEGEO[TI]), nbx - 1)
        TS = PREVE + 1
        if TS < 0:
            TS = 0
        if TS > nbx - 1:
            break
        if TS > TLIM:
            TLIM = TS
        TEMPTY = False
        TCHG = True
        while TCHG and not TEMPTY:
            TCHG = False
            STARTP = SV[TS]
            WANT = -TD
            CANDJ = -1
            for TJ in range(TS, TLIM + 1):
                if SD[TJ] == WANT:
                    if (WANT == 1 and EV[TJ] > STARTP) or (WANT == -1 and EV[TJ] < STARTP):
                        if CANDJ < 0 or (WANT == 1 and EV[TJ] > EV[CANDJ]) or (WANT == -1 and EV[TJ] < EV[CANDJ]):
                            CANDJ = TJ
            if CANDJ >= 0 and TI > first_sg:
                SEGE[TI - 1] = CANDJ
                TS = CANDJ + 1
                if TS > TLIM:
                    TEMPTY = True
                else:
                    TCHG = True
        if TEMPTY:
            SEGB[TI] = TLIM
            SEGE[TI] = TLIM
            PREVE = TLIM
        else:
            CANDJ = -1
            for TJ in range(TS, TLIM + 1):
                if SD[TJ] == TD:
                    if CANDJ < 0 or (TD == 1 and EV[TJ] > EV[CANDJ]) or (TD == -1 and EV[TJ] < EV[CANDJ]):
                        CANDJ = TJ
            if CANDJ < 0:
                for TJ in range(TS, TLIM + 1):
                    if CANDJ < 0 or (TD == 1 and EV[TJ] > EV[CANDJ]) or (TD == -1 and EV[TJ] < EV[CANDJ]):
                        CANDJ = TJ
            SEGB[TI] = TS
            if CANDJ >= 0:
                SEGE[TI] = CANDJ
            PREVE = SEGE[TI]
    return SEGB, SEGE


def _segs_from_ranges(bis, SEGB, SEGE, SEGR, SEGS, reason="73e"):
    """段区间（子结构下标）→ CSeg 列表（is_sure 按 73e 保留，绕过长度校验）。"""
    nbx = len(bis)
    out: List[CSeg] = []
    for i in range(len(SEGB)):
        sb_i = max(0, min(nbx - 1, int(SEGB[i])))
        eb_i = max(sb_i, min(nbx - 1, int(SEGE[i])))
        sb = bis[sb_i]
        eb = bis[eb_i]
        d = BI_DIR.UP if SEGR[i] > 0 else BI_DIR.DOWN
        seg = CSeg(i, sb, eb, is_sure=False, seg_dir=d, reason=reason)
        seg.is_sure = bool(SEGS[i])
        seg.used_to_be_sure = bool(SEGS[i])
        seg.bi_list = list(bis[sb_i:eb_i + 1])
        for b in seg.bi_list:
            b.parent_seg = seg
        try:
            seg.begin_klc = sb.begin_klc
            seg.end_klc = eb.end_klc
        except Exception:
            pass
        out.append(seg)
    for i, s in enumerate(out):
        s.pre = out[i - 1] if i > 0 else None
        s.next = out[i + 1] if i + 1 < len(out) else None
    return out


def _73e_segments(bis):
    """修正笔 → 线段：重跑 _StructSegListChan + 73e 5.5 防吞噬。"""
    if len(bis) < 3:
        return []
    seg_list = _StructSegListChan(CSegConfig())
    cal_seg(_FakeBiList(bis), seg_list, -1)
    raw = list(seg_list)
    if not raw:
        return []
    SEGB = [int(s.start_bi.idx) for s in raw]
    SEGE = [int(s.end_bi.idx) for s in raw]
    SEGR = [1 if s.is_up() else -1 for s in raw]
    SEGS = [1 if s.is_sure else 0 for s in raw]
    SD = [1 if b.is_up() else -1 for b in bis]
    SV = [float(b.get_begin_val()) for b in bis]
    EV = [float(b.get_end_val()) for b in bis]
    # 施工单 §2.2：5.5 防吞噬必须覆盖首段/初始虚段/尾段，不能只修确认段 → 从首段 0 起修
    SEGB, SEGE = _apply_55_absorb(SEGB, SEGE, SEGR, SEGS, SD, SV, EV, 0, len(bis))
    return _segs_from_ranges(bis, SEGB, SEGE, SEGR, SEGS, reason="73e_seg")


class _TrendAnchor:
    """走势对象端点锚：委托所锚定的修正线段，并补挂 klc 边界。

    vendor 第二层（线段级中枢/BSP）用 seg.start_bi.idx/end_bi.idx 切片线段列表、
    用 end_bi.get_begin_klu()/get_end_klu() 判确认位，故锚点必须保留线段下标语义；
    走势对象自身端点（原始 K 边界 bar/价）由 _Trend73e 覆盖。
    """

    def __init__(self, seg):
        self._seg = seg
        self.idx = int(seg.idx)
        self.dir = seg.dir
        self.begin_klc = seg.start_bi.begin_klc
        self.end_klc = seg.end_bi.end_klc

    def __getattr__(self, name):
        return getattr(self._seg, name)


class _Trend73e(CSeg):
    """73e 最终走势对象（CSeg 兼容，供 BSP/中枢链路消费）。

    端点 bar/价 = 5.7 原始 K 边界迭代 + 补尾 + 前缀补段后的最终 trends；
    start_bi/end_bi = 锚定修正线段的 _TrendAnchor（保留下标切片语义）；
    bi_list = 该走势覆盖的修正线段列表（供 _inner_zs 取线段级中枢）。
    """

    def __init__(self, idx, start_anchor, end_anchor, direction, is_sure,
                 begin_klc, end_klc, begin_klu, end_klu, begin_val, end_val, bi_list):
        CSeg.__init__(
            self, idx, start_anchor, end_anchor, is_sure=False,
            seg_dir=BI_DIR.UP if direction > 0 else BI_DIR.DOWN, reason="73e_trend",
        )
        self.is_sure = bool(is_sure)
        self.used_to_be_sure = bool(is_sure)
        self.begin_klc = begin_klc
        self.end_klc = end_klc
        self._begin_klu = begin_klu
        self._end_klu = end_klu
        self._begin_val = float(begin_val)
        self._end_val = float(end_val)
        self.bi_list = list(bi_list)

    def get_begin_klu(self):
        return self._begin_klu

    def get_end_klu(self):
        return self._end_klu

    def get_begin_val(self):
        return self._begin_val

    def get_end_val(self):
        return self._end_val

    def _high(self):
        return max(self._begin_val, self._end_val)

    def _low(self):
        return min(self._begin_val, self._end_val)


def _trends_to_objs(trends, ranges, segs, bar2klc, idx2klu):
    """最终 trends（原始 K 边界）+ 锚定区间 → _Trend73e 走势对象链。"""
    n_seg = len(segs)
    if n_seg == 0:
        return []
    objs: List[_Trend73e] = []
    for i, t in enumerate(trends):
        if i >= len(ranges):
            continue
        sb, eb = int(t["start_index"]), int(t["end_index"])
        d = 1 if t["direction"] == "up" else -1
        b_klc = bar2klc.get(sb)
        e_klc = bar2klc.get(eb)
        b_klu = idx2klu.get(sb)
        e_klu = idx2klu.get(eb)
        if b_klc is None or e_klc is None or b_klu is None or e_klu is None:
            continue
        s_idx, e_idx, covered = ranges[i]
        s_idx = max(0, min(n_seg - 1, int(s_idx)))
        e_idx = max(s_idx, min(n_seg - 1, int(e_idx)))
        obj = _Trend73e(
            len(objs), _TrendAnchor(segs[s_idx]), _TrendAnchor(segs[e_idx]),
            d, bool(t["is_sure"]), b_klc, e_klc, b_klu, e_klu,
            float(t["start_price"]), float(t["end_price"]), covered,
        )
        for sg in obj.bi_list:
            sg.parent_seg = obj
        objs.append(obj)
    for i, o in enumerate(objs):
        o.pre = objs[i - 1] if i > 0 else None
        o.next = objs[i + 1] if i + 1 < len(objs) else None
    return objs


def _73e_trends(segs, rows, bar2klc, idx2klu):
    """修正线段 → 走势：重跑 + 5.5/5.6 + 5.7/补尾/前缀补段，最终走势对象与输出同源。

    返回 (trend_objs, trends)：
      trend_objs: 由最终 trends（5.7 原始 K 边界迭代 + 补尾 + 前缀补段之后）构造的
                  _Trend73e 走势对象链（start_bi/end_bi 锚定修正线段），供 BSP/中枢链路消费
      trends:     同一批走势的 dict 输出（schema 同 segments）
    """
    n = len(rows)
    if len(segs) < 3:
        return [], []
    # 5.8 线段当笔（SS 统一 True，不沿用线段 SEGS）
    synth: List[_Bi73e] = []
    for sg in segs:
        sb = sg.start_bi
        eb = sg.end_bi
        b_bar = int(getattr(sb, "_begin_bar", sb.get_begin_klu().idx))
        e_bar = int(getattr(eb, "_end_bar", eb.get_end_klu().idx))
        b_val = float(sg.get_begin_val())
        e_val = float(sg.get_end_val())
        d = 1 if sg.is_up() else -1
        b_klc = bar2klc.get(b_bar)
        e_klc = bar2klc.get(e_bar)
        b_klu = idx2klu.get(b_bar)
        e_klu = idx2klu.get(e_bar)
        if b_klc is None or e_klc is None or b_klu is None or e_klu is None:
            continue
        synth.append(_Bi73e(len(synth), b_bar, b_val, e_bar, e_val, d, True,
                            b_klc, e_klc, b_klu, e_klu))
    for i, b in enumerate(synth):
        b.pre = synth[i - 1] if i > 0 else None
        b.next = synth[i + 1] if i + 1 < len(synth) else None
    if len(synth) < 3:
        return [], []
    t_list = _StructSegListChan(CSegConfig())
    cal_seg(_FakeBiList(synth), t_list, -1)
    raw = list(t_list)
    if not raw:
        return [], []
    TSEGB = [int(s.start_bi.idx) for s in raw]
    TSEGE = [int(s.end_bi.idx) for s in raw]
    TSEGR = [1 if s.is_up() else -1 for s in raw]
    TSEGS = [1 if s.is_sure else 0 for s in raw]
    SD = [1 if b.is_up() else -1 for b in synth]
    SV = [float(b.get_begin_val()) for b in synth]
    EV = [float(b.get_end_val()) for b in synth]
    NBX = len(synth)
    # 5.5 走势防吞噬：覆盖全部走势段（含初始虚段/全虚样本）
    TSEGB, TSEGE = _apply_55_absorb(TSEGB, TSEGE, TSEGR, TSEGS, SD, SV, EV, 0, NBX)
    # 5.6 尾部剩余合成笔补段：按反向依次取区间最极端同向笔端点
    LE0 = TSEGE[-1]
    guard = 0
    while LE0 < NBX - 1 and guard < NBX:
        guard += 1
        TD = -TSEGR[-1]
        CANDJ = -1
        for TJ in range(LE0 + 1, NBX):
            if SD[TJ] == TD:
                if CANDJ < 0 or (TD == 1 and EV[TJ] > EV[CANDJ]) or (TD == -1 and EV[TJ] < EV[CANDJ]):
                    CANDJ = TJ
        if CANDJ < 0:
            LE0 = NBX - 1
        else:
            TSEGB.append(LE0 + 1)
            TSEGE.append(CANDJ)
            TSEGR.append(TD)
            TSEGS.append(0)
            LE0 = CANDJ
    # 走势锚定区间（与 RBP/RDIR 同步增删）：5.5/5.6 原始段 → 线段区间 + 覆盖线段列表；
    # 补尾/前缀新增走势无对应线段，锚定到最近线段（仅保 vendor 下标切片合法）
    RANGE = [
        (int(TSEGB[i]), int(TSEGE[i]), list(segs[int(TSEGB[i]):int(TSEGE[i]) + 1]))
        for i in range(len(TSEGB))
    ]
    # 5.7 原始 K 线极值边界修正：RBP=边界 bar 下标（正序递增）
    RN = len(TSEGB)
    RBP = [int(getattr(segs[TSEGB[0]].start_bi, "_begin_bar",
                       segs[TSEGB[0]].get_begin_klu().idx))]
    RDIR: List[int] = []
    RSURE: List[int] = []
    for i in range(RN):
        eb = segs[TSEGE[i]].end_bi
        RBP.append(int(getattr(eb, "_end_bar", eb.get_end_klu().idx)))
        RDIR.append(TSEGR[i])
        RSURE.append(TSEGS[i])
    RORIG = RBP[RN]

    def _extreme(lo, hi, want_high, mode):
        """[lo, hi] 闭区间极值 bar：mode='latest' 取最晚达到极值，'earliest' 取最早。"""
        lo = max(0, min(n - 1, int(lo)))
        hi = max(0, min(n - 1, int(hi)))
        if lo > hi:
            lo, hi = hi, lo
        key = "h" if want_high else "l"
        if mode == "earliest":
            best_i = hi
            best_v = float(rows[hi][key])
            for k in range(hi - 1, lo - 1, -1):
                v = float(rows[k][key])
                if (want_high and v >= best_v) or (not want_high and v <= best_v):
                    best_i = k
                    best_v = v
            return best_i
        best_i = lo
        best_v = float(rows[lo][key])
        for k in range(lo + 1, hi + 1):
            v = float(rows[k][key])
            if (want_high and v >= best_v) or (not want_high and v <= best_v):
                best_i = k
                best_v = v
        return best_i

    # 5.7 迭代（最多 12 轮）
    for _round in range(12):
        RCHG = False
        for RJ in range(1, RN):
            lo = min(RBP[RJ - 1], RBP[RJ + 1])
            hi = max(RBP[RJ - 1], RBP[RJ + 1])
            want_high = (RDIR[RJ - 1] == 1)
            # 内部边界：>= / <= 更新取最晚
            nb = _extreme(lo, hi, want_high, "latest")
            if nb != RBP[RJ]:
                RBP[RJ] = nb
                RCHG = True
        # 首边界：down→顶取 High 最大，up→底取 Low 最小；严格 > / < 取最早
        want_high0 = (RDIR[0] == -1)
        b0 = RBP[0]
        if RBP[1] > b0:
            nb = _extreme(b0, RBP[1], want_high0, "earliest")
            if nb != RBP[0]:
                RBP[0] = nb
                RCHG = True
        # 末边界：up→顶取 High 最大，down→底取 Low 最小；严格 > / < 取最晚
        want_highN = (RDIR[RN - 1] == 1)
        bN = RBP[RN]
        if RBP[RN - 1] < bN:
            nb = _extreme(RBP[RN - 1], bN, want_highN, "latest")
            if nb != RBP[RN]:
                RBP[RN] = nb
                RCHG = True
        if not RCHG:
            break

    # 末边界前移后：按原始 K 线反向交替取剩余区间极值补尾（>= / <= 取最晚）
    if RBP[RN] < RORIG:
        RTARGET = RORIG
        guard = 0
        while RBP[RN] < RTARGET and guard < n + 10:
            guard += 1
            TD = -RDIR[RN - 1]
            if RBP[RN] + 1 <= RTARGET:
                nb = _extreme(RBP[RN] + 1, RTARGET, TD == 1, "latest")
            else:
                nb = RTARGET
            RDIR.append(TD)
            RSURE.append(0)
            RBP.append(nb)
            RANGE.append((len(segs) - 1, len(segs) - 1, []))
            RN += 1

    # 前缀补段：首边界距最早 bar > 50 根时，从最早 K 线反向交替取极值补到首边界
    if RBP[0] > 50:
        PDIR = -RDIR[0]
        guard = 0
        while RBP[0] > 0 and guard < n + 10:
            guard += 1
            # 73e 源码用 <= / >= 更新（取最早达到极值的 bar）
            nb = _extreme(0, RBP[0] - 1, PDIR == -1, "earliest")
            PSURE = RSURE[0]
            RBP.insert(0, nb)
            RDIR.insert(0, PDIR)
            RSURE.insert(0, PSURE)
            RANGE.insert(0, (0, 0, []))
            RN += 1
            PDIR = -PDIR

    trends: List[Dict[str, Any]] = []
    for i in range(RN):
        sb = int(RBP[i])
        eb = int(RBP[i + 1])
        d = int(RDIR[i])
        # 端点价取原始 bar 真实 High/Low（顶取 High、底取 Low）
        s_price = float(rows[sb]["l"]) if d == 1 else float(rows[sb]["h"])
        e_price = float(rows[eb]["h"]) if d == 1 else float(rows[eb]["l"])
        trends.append({
            "start_index": sb,
            "end_index": eb,
            "start_price": round(s_price, 6),
            "end_price": round(e_price, 6),
            "direction": "up" if d == 1 else "down",
            "is_sure": bool(RSURE[i]),
        })
    # BSP/中枢链路与输出 trends 共用同一批最终走势（不允许两套走势口径）
    trend_objs = _trends_to_objs(trends, RANGE, segs, bar2klc, idx2klu)
    return trend_objs, trends


def _build_73e_pack(rows: List[Dict[str, Any]], timeframe: str = "1d") -> Dict[str, Any]:
    """73e 结构层统一构建：修正笔/线段/走势 + 真实 kl（klc/klu/MACD）。"""
    kl, bar2klc = _build_real_klc(rows, timeframe)
    idx2klu: Dict[int, Any] = {}
    for k in kl.lst:
        for u in k.lst:
            idx2klu[int(u.idx)] = u
    try:
        fractal_count = sum(1 for k in kl.lst if k.fx != FX_TYPE.UNKNOWN)
    except Exception:
        fractal_count = 0
    klcs, bis_raw = _73e_klc_and_bis(rows)
    SP, SV, EP, EV, SD, SS = _73e_refine(rows, klcs, bis_raw)
    bis = _73e_make_bis(rows, SP, SV, EP, EV, SD, SS, bar2klc, idx2klu)
    segs = _73e_segments(bis)
    trend_objs, trends = _73e_trends(segs, rows, bar2klc, idx2klu)
    return {
        "kl": kl,
        "bar2klc": bar2klc,
        "idx2klu": idx2klu,
        "fractal_count": fractal_count,
        "bis": bis,
        "segments": segs,
        "trend_objs": trend_objs,
        "trends": trends,
        "stats": {"collision": 0, "map_fail": 0, "klu_miss": 0},
    }


def _build_real_bis(rows: List[Dict[str, Any]], timeframe: str = "1d"):
    """结构层笔 = 73e 真实 K 线修正笔；返回 (bis, stats, fractal_count)。

    2027-01-02 施工单：笔层升级为 73e 口径（首笔极值/首笔边界/短破笔特例/
    0.5% 原始 K 极值精修/相邻笔端点同步/4.0 首段补笔），下游线段/走势/中枢/BSP
    全部消费同一套修正对象。数字层仍走生产 pens()，两条路径分开。
    """
    rows = _norm_bsp_rows(rows)
    pack = _build_73e_pack(rows, timeframe)
    return pack["bis"], pack["stats"], pack["fractal_count"]


def _assign_bi_seg_idx(bis, segs):
    """按 vendor KLine_List.cal_seg 语义回填每笔所属线段下标（BSPointList.treat_bsp2s 依赖）。"""
    if not bis:
        return
    if not segs:
        for b in bis:
            b.set_seg_idx(0)
        return
    for b in bis:
        b.set_seg_idx(0)
    for sg in segs:
        sb = int(sg.start_bi.idx)
        eb = int(sg.end_bi.idx)
        for k in range(max(0, sb), min(eb, len(bis) - 1) + 1):
            bis[k].set_seg_idx(int(sg.idx))
    tail_idx = int(segs[-1].idx) + 1
    for k in range(int(segs[-1].end_bi.idx) + 1, len(bis)):
        bis[k].set_seg_idx(tail_idx)


def _run_bsp_pipeline(
    bis: List[CBi],
    seg_list: Optional[List[CSeg]] = None,
    segseg: Optional[List[CSeg]] = None,
) -> Dict[str, Any]:
    """按 CKLine_List.cal_seg_and_zs 的顺序跑 seg/zs/segseg/segzs/笔BSP/线段BSP/走势BSP。

    73e 口径：seg_list/segseg 由 _build_73e_pack 统一产出（修正笔→修正线段→修正走势），
    本函数不再自跑未修正的 cal_seg 重算线段/走势；不传时按 73e 从 bis 派生。
    """
    out: Dict[str, Any] = {"bi": 0, "zs": 0, "segzs": 0, "bsp": [], "segbsp": [],
                           "trendbsp": [], "counts": {}, "zs_by_level": {},
                           "bi_seg_begin": {}}
    if not bis:
        return out
    bi_list = _FakeBiList(bis)
    if seg_list is None:
        seg_list = _73e_segments(bis)
    seg_list = list(seg_list)
    if segseg is None:
        segseg = []
    segseg = list(segseg)
    # 笔级 BSP 的趋势依据是所在线段（BSPointList._inner_zs 取 seg.bi_list 的笔级中枢）；
    # 记录每笔所属线段的起点 (bar_idx, begin_val) 与最后一个笔级中枢的 dd/gg，
    # 供笔级 1/1p 明细判定「背驰笔是否离开中枢」并回填 trend_begin_*
    bi_seg_begin: Dict[int, Tuple[int, float, Optional[float], Optional[float]]] = {}
    for _sg in seg_list:
        _sb = _sg.get_begin_klu()
        if _sb is None:
            continue
        _bv = float(_sg.get_begin_val())
        _zs = canonical_zs_from_items(list(_sg.bi_list))
        _dd = float(_zs[-1]["dd"]) if _zs else None
        _gg = float(_zs[-1]["gg"]) if _zs else None
        for _bi in bis[_sg.start_bi.idx:_sg.end_bi.idx + 1]:
            bi_seg_begin[int(_bi.idx)] = (int(_sb.idx), _bv, _dd, _gg)
    out["bi_seg_begin"] = bi_seg_begin
    _assign_bi_seg_idx(bis, seg_list)
    _assign_bi_seg_idx(seg_list, segseg)
    zs_list = CZSList(zs_config=_BSP_CONF.zs_conf)
    zs_list.cal_bi_zs(bi_list, seg_list)
    update_zs_in_seg(bi_list, seg_list, zs_list)
    segzs = CZSList(zs_config=_BSP_CONF.zs_conf)
    segzs.cal_bi_zs(seg_list, segseg)
    update_zs_in_seg(seg_list, segseg, segzs)
    seg_bsp = CBSPointList(_BSP_CONF.seg_bs_point_conf)
    seg_bsp.cal(seg_list, segseg)
    bi_bsp = CBSPointList(_BSP_CONF.bs_point_conf)
    bi_bsp.cal(bi_list, seg_list)
    # 走势级（第三层，2026-12-02 施工单 A2）：修正走势 segseg 再当笔跑一次 → segsegseg，
    # 并算 segsegseg 内部中枢。vendor 的 CCombine_Item 只认 CBi 的 begin_klc/end_klc，
    # 而 segseg→segsegseg 的 start_bi 是 CSeg（无 begin_klc），先把线段层 klc 边界
    # 补挂到 CSeg 实例上（仅新增属性，不改 vendor、不改 lst/next/pre/idx）。
    # 单独 try/except：第三层失败只让 1w 行空，不影响笔级/线段级点、明细表与候选。
    trend_bsp = None
    segsegseg = None
    segsegseg_zs = None
    try:
        for _sg in seg_list:
            _sg.begin_klc = _sg.start_bi.begin_klc
            _sg.end_klc = _sg.end_bi.end_klc
        segsegseg = _StructSegListChan(CSegConfig())
        cal_seg(_FakeBiList(segseg), segsegseg, -1)
        _assign_bi_seg_idx(segseg, list(segsegseg))
        segsegseg_zs = CZSList(zs_config=_BSP_CONF.zs_conf)
        segsegseg_zs.cal_bi_zs(_FakeBiList(segseg), segsegseg)
        update_zs_in_seg(_FakeBiList(segseg), segsegseg, segsegseg_zs)
        segseg_bs_point_conf = copy.deepcopy(_BSP_CONF.seg_bs_point_conf)
        trend_bsp = CBSPointList(segseg_bs_point_conf)
        trend_bsp.cal(_FakeBiList(segseg), segsegseg)
    except Exception:
        trend_bsp = None
    out["bi"] = len(bis)
    canon_bi = canonical_zs_from_items(bis)
    canon_seg = canonical_zs_from_items(list(seg_list))
    canon_segseg = canonical_zs_from_items(list(segseg))
    out["zs"] = len(canon_bi)
    out["segzs"] = len(canon_seg)
    out["bsp"] = list(bi_bsp.bsp_store_flat_dict.values())
    out["segbsp"] = list(seg_bsp.bsp_store_flat_dict.values())
    out["trendbsp"] = list(trend_bsp.bsp_store_flat_dict.values()) if trend_bsp is not None else []
    out["counts"] = {
        "bi": len(bis),
        "seg": len(seg_list),
        "segseg": len(segseg),
        "segsegseg": len(segsegseg) if segsegseg is not None else 0,
    }
    out["zs_by_level"] = {
        "bi": canon_bi,
        "seg": canon_seg,
        "segseg": canon_segseg,
    }
    return out


def _bsp_point(
    bsp, rows: List[Dict[str, Any]], timeframe: str, level: str,
) -> Optional[Dict[str, Any]]:
    """单个 BSP 对象 → 明细字典；日期/价格落在 bar 上，越界丢弃。"""
    tp = bsp.type[0].value
    klu = bsp.bi.get_end_klu()
    if klu is None or not (0 <= klu.idx < len(rows)):
        return None
    # 起点：区间套要按「起点 → 终2」的真实跨度画嵌套条，不能靠下标造宽度
    bklu = bsp.bi.get_begin_klu()
    ok_begin = bklu is not None and 0 <= bklu.idx < len(rows)
    kind = _bsp_kind_of(tp, bool(bsp.is_buy))
    tier, standard = _bsp_tier_standard(kind)
    # MACD 域背驰强度：treat_bsp1/treat_pz_bsp1 写入 feature_dict，供父级共振门交叉验证
    try:
        drate = bsp.features["divergence_rate"]
    except (AttributeError, KeyError):
        drate = None
    return {
        "type": tp,
        "is_buy": bool(bsp.is_buy),
        "bi_idx": int(bsp.bi.idx),
        "bar": int(klu.idx),
        "date": rows[klu.idx]["d"],
        "price": round(float(bsp.bi.get_end_val()), 6),
        "begin_bar": int(bklu.idx) if ok_begin else None,
        "begin_date": rows[bklu.idx]["d"] if ok_begin else None,
        "begin_price": round(float(bsp.bi.get_begin_val()), 6) if ok_begin else None,
        "kind": kind,
        "nature": _TYPE_NATURE.get(tp),
        "tier": tier,
        "standard": standard,
        "divergence_rate": float(drate) if drate is not None else None,
        "evidence_id": "bsp:{}:{}:{}:{}".format(timeframe, level, bsp.bi.idx, tp),
        "level": level,
    }


def _build_chan_meta(
    bis: List[CBi],
    res: Dict[str, Any],
    rows: List[Dict[str, Any]],
    fractal_count: int,
) -> Dict[str, Any]:
    """chan.py 结构产物 → 详情页三卡用元数据（计数/最新一笔/三级中枢）。

    中枢字段映射（vendor CZS）：zd=low、zg=high、dd=peak_low、gg=peak_high；
    raw_start/raw_end 取 begin_bi/end_bi 的 begin_klu/end_klu 的 bar 下标。
    """
    level_name = {"bi": "笔中枢", "seg": "线段中枢", "segseg": "走势中枢"}
    counts = {
        "fractal": int(fractal_count or 0),
        "bi": len(bis),
        "seg": int((res.get("counts") or {}).get("seg", 0)),
        "segseg": int((res.get("counts") or {}).get("segseg", 0)),
    }
    latest_bi = None
    if bis:
        bi = bis[-1]
        try:
            bk = bi.get_begin_klu()
            ek = bi.get_end_klu()
            if bk is not None and ek is not None and 0 <= bk.idx < len(rows) and 0 <= ek.idx < len(rows):
                latest_bi = {
                    "direction": "up" if float(bi.get_end_val()) >= float(bi.get_begin_val()) else "down",
                    "start_price": round(float(bi.get_begin_val()), 6),
                    "end_price": round(float(bi.get_end_val()), 6),
                    "start_index": int(bk.idx),
                    "end_index": int(ek.idx),
                    "start_date": rows[bk.idx]["d"],
                    "end_date": rows[ek.idx]["d"],
                    "confirmed_at": rows[ek.idx]["d"],
                }
        except Exception:
            latest_bi = None
    centers: List[Dict[str, Any]] = []
    zs_by_level = res.get("zs_by_level") or {}
    for level in ("bi", "seg", "segseg"):
        for i, z in enumerate(zs_by_level.get(level, [])):
            try:
                if isinstance(z, dict):
                    bk_idx = z.get("raw_start")
                    ek_idx = z.get("raw_end")
                    zd, zg = float(z["zd"]), float(z["zg"])
                    dd, gg = float(z["dd"]), float(z["gg"])
                    is_sure = bool(z.get("is_sure", True))
                else:
                    bk = z.begin_bi.get_begin_klu()
                    ek = z.end_bi.get_end_klu()
                    bk_idx = int(bk.idx) if bk is not None else None
                    ek_idx = int(ek.idx) if ek is not None else None
                    zd, zg = float(z.low), float(z.high)
                    dd, gg = float(z.peak_low), float(z.peak_high)
                    is_sure = bool(getattr(z, "is_sure", True))
                if bk_idx is None or ek_idx is None or not (0 <= ek_idx < len(rows)):
                    continue
                centers.append({
                    "level": level,
                    "level_name": level_name[level],
                    "id": "chan:{}:{}".format(level, i),
                    "zd": round(zd, 6),
                    "zg": round(zg, 6),
                    "dd": round(dd, 6),
                    "gg": round(gg, 6),
                    "raw_start": int(bk_idx),
                    "raw_end": int(ek_idx),
                    "confirmed_at": rows[ek_idx]["d"],
                    "confirmed_index": int(ek_idx),
                    "is_sure": is_sure,
                })
            except Exception:
                continue
    center_counts = {
        "bi": len(zs_by_level.get("bi", [])),
        "seg": len(zs_by_level.get("seg", [])),
        "segseg": len(zs_by_level.get("segseg", [])),
    }
    latest_center = None
    # 「线段级优先」：先在线段级取 confirmed_index 最晚；线段级为空退笔级；两者都空再兜底走势级。
    for _lv in ("seg", "bi", "segseg"):
        _group = [c for c in centers if c["level"] == _lv]
        if _group:
            latest_center = max(_group, key=lambda c: c["confirmed_index"])
            break
    return {
        "counts": counts,
        "latest_bi": latest_bi,
        "centers": centers,
        "center_counts": center_counts,
        "latest_center_id": latest_center["id"] if latest_center else None,
    }


def _collect_bsp(
    bars: List[Dict[str, Any]], timeframe: str
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """一次流水线产出 (笔级+线段级明细, 走势级明细, chan.py 结构元数据)。"""
    rows = _norm_bsp_rows(bars)
    pack = _build_73e_pack(rows, timeframe)
    bis = pack["bis"]
    fractal_count = pack["fractal_count"]
    res = _run_bsp_pipeline(bis, pack["segments"], pack["trend_objs"])
    chan = _build_chan_meta(bis, res, rows, fractal_count)
    bi_seg: List[Dict[str, Any]] = []
    trend: List[Dict[str, Any]] = []
    seg_begin = res.get("bi_seg_begin") or {}
    for bsp in res["bsp"]:
        p = _bsp_point(bsp, rows, timeframe, "bi")
        if p:
            # 笔级 1/1p（趋势/盘整背驰）的「趋势」来自所在线段内的笔级中枢（_inner_zs 取
            # seg.bi_list）。背驰笔是否离开最后一个笔级中枢分两种（2026-12-30 用户裁定）：
            #   离开（买：终2 < 中枢dd；卖：终2 > 中枢gg）→ 笔级走势就在背驰笔内，
            #     起点用背驰笔起点（如 300994 的 11.66→7.90），不写 trend_begin_*；
            #   未离开（终2 在中枢内，如 688232 终2 15.65 == Z2.dd）→ 背驰笔本身没有
            #     独立走势，起点用趋势依据的线段起点（43.98），写 trend_begin_*。
            if p.get("type") in ("1", "1p"):
                tb = seg_begin.get(int(p.get("bi_idx") or -1))
                if tb is not None and 0 <= tb[0] < len(rows):
                    _dd = tb[2] if len(tb) > 2 else None
                    _gg = tb[3] if len(tb) > 3 else None
                    _beyond = False
                    if _dd is not None and _gg is not None:
                        _t2 = float(p.get("price") or 0)
                        _beyond = (_t2 < _dd) if p.get("is_buy") else (_t2 > _gg)
                    if not _beyond:
                        p["trend_begin_bar"] = int(tb[0])
                        p["trend_begin_date"] = rows[int(tb[0])]["d"]
                        p["trend_begin_price"] = round(float(tb[1]), 6)
            bi_seg.append(p)
    for bsp in res["segbsp"]:
        p = _bsp_point(bsp, rows, timeframe, "seg")
        if p:
            bi_seg.append(p)
    for bsp in res.get("trendbsp", []):
        p = _bsp_point(bsp, rows, timeframe, "segseg")
        if p:
            trend.append(p)
    bi_seg.sort(key=lambda p: (p["date"], p["level"], p["bi_idx"]))
    trend.sort(key=lambda p: (p["date"], p["level"], p["bi_idx"]))
    chan["suites"] = build_nest_suite(bi_seg, trend)
    return bi_seg, trend, chan


def build_nest_suite(
    bi_seg: List[Dict[str, Any]],
    trend: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """chan.py 原生区间套：同一终2（±_NEST_BAR_TOL 根）上聚合同向 BSP。

    输入为 _collect_bsp 的两份明细（bi/seg 级 + segseg 级），全部是 chan.py 的
    bsp_store_flat_dict 产物。输出按 t2_bar 升序；不做窗口裁剪，窗口由前端按选股 win 决定。

    2026-12-14 用户裁定：≥2 个级别才是区间套，但**单级别信号也保留**
    （level_count=1、is_nest=false），前端按「单级」展示，不再整组丢弃——
    否则「线段级一买」在列表/级别共振里显示、区间套卡却说没有，口径打架。

    注意：本函数只服务 /api/quote 的 state.chan.suites 展示链路；
    结构分走 structure_score._chan_group（读 bsp_points / bsp_trend_points），不受影响。
    """
    pts = list(bi_seg or []) + list(trend or [])
    order = {"segseg": 0, "seg": 1, "bi": 2}
    out: List[Dict[str, Any]] = []
    for want_buy in (True, False):
        side = [p for p in pts if bool(p.get("is_buy")) == want_buy]
        side.sort(key=lambda p: (int(p.get("bar") or 0), order.get(p.get("level"), 9)))
        used = set()
        for i, p in enumerate(side):
            if i in used:
                continue
            bar0 = int(p.get("bar") or 0)
            cluster = [
                j for j, q in enumerate(side)
                if j not in used and abs(int(q.get("bar") or 0) - bar0) <= _NEST_BAR_TOL
            ]
            uniq = {side[j].get("level") for j in cluster}
            used.update(cluster)
            members = sorted((side[j] for j in cluster), key=lambda q: order.get(q.get("level"), 9))
            head = members[0]
            out.append({
                "is_buy": want_buy,
                "side": "buy" if want_buy else "sell",
                "is_nest": len(uniq) >= 2,
                "t2_bar": int(head.get("bar") or 0),
                "t2_date": head.get("date"),
                "t2_price": head.get("price"),
                "level_count": len(uniq),
                "levels": [
                    {
                        "level": m.get("level"),
                        "type": m.get("type"),
                        "date": m.get("date"),
                        "price": m.get("price"),
                        "bar": int(m.get("bar") or 0),
                        "begin_bar": m.get("begin_bar"),
                        "begin_date": m.get("begin_date"),
                        "begin_price": m.get("begin_price"),
                        "trend_begin_bar": m.get("trend_begin_bar"),
                        "trend_begin_date": m.get("trend_begin_date"),
                        "trend_begin_price": m.get("trend_begin_price"),
                        "divergence_rate": m.get("divergence_rate"),
                        "kind": m.get("kind"),
                        "nature": m.get("nature"),
                    }
                    for m in members
                ],
            })
    out.sort(key=lambda s: s["t2_bar"])
    return out



def bsp_points_chan(
    bars: List[Dict[str, Any]], timeframe: str = "1d"
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """一次流水线同时返回 (笔级+线段级, 走势级, 结构元数据 counts/latest_bi/centers)。"""
    return _collect_bsp(bars, timeframe)


def chan_structure(
    bars: List[Dict[str, Any]], timeframe: str = "1d", with_bsp: bool = True,
    lo: Optional[int] = None, hi: Optional[int] = None,
) -> Dict[str, Any]:
    """结构层全套 chan.py 原版产物（原始 bar 下标）。

    2027-01-02 施工单（73e 基线）：笔 → 线段 → 走势 → 线段中枢/BSP 全链路统一走
    _build_73e_pack（真实 K 线优先 + 完整历史基线），with_bsp=True/False 共用同一套
    修正对象，逐项一致：
      strokes  = 73e 修正笔（首笔极值/短破笔/0.5% raw 精修/首段补笔）
      segments = 修正笔重跑 _StructSegListChan + 5.5 防吞噬
      trends   = 修正线段重跑 + 5.5/5.6 + 5.7 原始 K 边界迭代 + 补尾 + 前缀补段（新增字段）
      centers  = 修正线段的严格 Z 段中枢（canonical_zs_from_items，与 chan_struct.cen_strict 同口径）
      structure_kind/structure_reason = 数字层 chan_struct.classify_segment_auto 三级递降
                       （segseg→seg→bi，2026-12-30 与数字层同步；本单不改数字层分类）。
      structure_level_used = 实际采用级别；structure_level_chain = 各级判定链（审计/诊断）。
      lo/hi: 走势类型判定窗口（默认全历史）；strokes/segments/trends/centers 仍在完整 rows 上构建。
      second_bs = 笔级 BSP 中 type='2' 的严格二买/二卖（with_bsp=True 时）
    """
    rows = _norm_bsp_rows(bars)
    if not rows:
        return {"strokes": [], "segments": [], "trends": [], "centers": [],
                "structure_kind": "盘整", "structure_reason": "无K线", "second_bs": [],
                "structure_level_used": None, "structure_level_chain": []}
    pack = _build_73e_pack(rows, timeframe)
    bis = pack["bis"]
    segs = pack["segments"]
    trends = pack["trends"]

    strokes: List[Dict[str, Any]] = []
    for bi in bis:
        try:
            strokes.append({
                "start_index": int(bi._begin_bar),
                "end_index": int(bi._end_bar),
                "start_price": round(float(bi.get_begin_val()), 6),
                "end_price": round(float(bi.get_end_val()), 6),
                "direction": "up" if bi.is_up() else "down",
                "is_sure": bool(bi.is_sure),
            })
        except Exception:
            continue

    segments: List[Dict[str, Any]] = []
    for sg in segs:
        try:
            bk, ek = sg.get_begin_klu(), sg.get_end_klu()
            if bk is None or ek is None:
                continue
            segments.append({
                "start_index": int(bk.idx),
                "end_index": int(ek.idx),
                "start_price": round(float(sg.get_begin_val()), 6),
                "end_price": round(float(sg.get_end_val()), 6),
                "direction": "up" if sg.is_up() else "down",
                "is_sure": bool(sg.is_sure),
            })
        except Exception:
            continue

    centers: List[Dict[str, Any]] = []
    canon_seg_centers = canonical_zs_from_items(segs)
    for z in canon_seg_centers:
        try:
            bk_idx, ek_idx = z.get("raw_start"), z.get("raw_end")
            if bk_idx is None or ek_idx is None:
                continue
            centers.append({
                "raw_start": int(bk_idx),
                "raw_end": int(ek_idx),
                "zd": round(float(z["zd"]), 6),
                "zg": round(float(z["zg"]), 6),
                "dd": round(float(z["dd"]), 6),
                "gg": round(float(z["gg"]), 6),
                "is_sure": bool(z.get("is_sure", True)),
            })
        except Exception:
            continue

    last = len(rows) - 1
    lo_i = 0 if lo is None else max(0, min(int(lo), last))
    hi_i = last if hi is None else max(0, min(int(hi), last))
    if hi_i < lo_i:
        lo_i, hi_i = hi_i, lo_i
    auto = classify_segment_auto(rows, lo_i, hi_i)
    structure_kind = auto["类型"]
    structure_reason = auto["依据"]
    structure_level_used = auto["级别"]
    structure_level_chain = auto["链"]

    second_bs: List[Dict[str, Any]] = []
    if with_bsp:
        try:
            res = _run_bsp_pipeline(bis, segs, pack["trend_objs"])
            for bsp in res.get("bsp") or []:
                tp = bsp.type[0].value
                if tp != "2":
                    continue
                klu = bsp.bi.get_end_klu()
                if klu is None:
                    continue
                is_buy = bool(bsp.is_buy)
                try:
                    zs_cnt = int(bsp.features["zs_cnt"])
                except Exception:
                    zs_cnt = 0
                second_bs.append({
                    "index": int(klu.idx),
                    "price": round(float(bsp.bi.get_end_val()), 6),
                    "kind": "B2_strict" if is_buy else "S2_strict",
                    "side": "buy" if is_buy else "sell",
                    "signal": "B2" if is_buy else "S2",
                    "zs_count": zs_cnt,
                })
        except Exception:
            second_bs = []
        second_bs.sort(key=lambda p: p["index"])

    return {
        "strokes": strokes,
        "segments": segments,
        "trends": trends,
        "centers": centers,
        "structure_kind": structure_kind,
        "structure_reason": structure_reason,
        "structure_level_used": structure_level_used,
        "structure_level_chain": structure_level_chain,
        "second_bs": second_bs,
    }
