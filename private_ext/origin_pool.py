"""v7.93 起点池（A 层 · 池生产者，独立模块，不改 screener 现有语义）。

口径（2026-11-04 用户裁定，见 outputs/v793_起点池并池施工清单.md）：
    起点池 = 周线段端点(legal=True) ∪ 日线段端点(legal=True) ∪ {上市首日, 全史最高, 全史最低}
    锚点池 = 笔端点（build_bi_fml），由 p21_engine.chan_struct.pens 产出，本模块不改其语义。

REQ-C（2026-11-23 用户裁定）：日线这一路（seg_points_daily）整体替换为「走势类型两端点」——
    段端点序列按走势类型分组（起点前三段重叠区 = 中枢，单中枢也算一个走势类型；
    与中枢相交 = 延续，完全离开 = 离开段，离开后首根反向段出现即收口于离开极值端点），
    每个走势类型只保留起点/终点两个端点，中间端点全部丢弃（替换入池，非并列）。
    周线路径、父层锚点池（build_bi_fml）、子层锚点池（pens）不动；
    父层起点池与终1 池（_seg_daily_of 复用 seg_points_daily）随本函数同步生效。
    见 _seg_trend_grouping / seg_points_daily。

⚠ 图与池不同源（H2 裁定：不收敛）：前端/图表用 chan_struct.seg_strict，
   起点池只用 endpoint_rules.seg_points，两者禁止混用、禁止互相替代。
⚠ 尾段策略（H3）尚未拍板，先按常量实现。终2 的 N 参数已取消（2026-11-04 用户裁定）：
   唯一口径 = 最近 TERM2_WIN(30) 根日线内的段端点取同向极值，见 term2_from_seg_pool。

本模块只做「产值 + 合池 + 去重 + 缓存」，不做任何筛选、不打分、不进排序。
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import endpoint_rules
from p21_engine.chan_struct import pens
import struct_cache as _struct_cache

# ---------------------------------------------------------------------------
# 版本与常量（改任何一个都必须改 POOL_VERSION，否则旧缓存会被误用）
# ---------------------------------------------------------------------------
POOL_VERSION = "segpool-v5-chanseg"   # v7.96c：seg_points_daily 走势层直接取 chan segseg
                                    #（B 反向段收口），任何以 POOL_VERSION 为 key 的旧缓存整体失效。
WEEKLY_SOURCE = "iso_from_daily"   # 本地由日线按 ISO 周合成；baostock 1w 仅作校验
# 终2 口径（2026-11-04 用户裁定：取消 N 参数）。只保留「最近 30 根日线」这一条基线，
# 与 screener 的出链门 t2pos < WIN30 同一量纲；不再有 N 这个可调参数。
TERM2_WIN = 30
PRICE_NDIGITS = 2

_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def _data_dir() -> Path:
    return Path(os.environ.get("CHANLUN_DATA_DIR", _DEFAULT_DATA_DIR))


def _pool_cache_dir() -> Path:
    p = _data_dir() / "screen_cache" / "pool"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------------------
# A0 截止切分（判据 6：任何取值不得越过 asof）
# ---------------------------------------------------------------------------
def slice_rows(rows: List[Dict[str, Any]],
               asof: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """→ (rows[:asof], asof_eff)。所有取值函数的第一道闸。

    asof 为「截止交易日（含）」，形如 'YYYY-MM-DD'。
      · asof=None：截止到数据末根（asof_eff = 末根 d），不藏未来数据；
      · 传入早于末根的 asof：只保留 d <= asof 的行，其后的 bar 一律不可见。
    不假设 rows 已排序：取所有 d<=asof 的最后一根位置做前缀切分（O(n)，仅一次）。
    """
    if not rows:
        return [], asof
    if asof is None:
        return list(rows), rows[-1].get("d")
    last = -1
    for i, r in enumerate(rows):
        d = r.get("d")
        if d is not None and str(d) <= str(asof):
            last = i
    return list(rows[:last + 1]), asof


# ---------------------------------------------------------------------------
# A1 周线：本地 ISO 周合成
# ---------------------------------------------------------------------------
def weekly_rows_from_daily(rows: List[Dict[str, Any]],
                           asof: Optional[str] = None) -> List[Dict[str, Any]]:
    """日线 -> 周线（与 src/chanlun_visual/providers.py L380-403 的 ISO 周口径一致）。

    缓存行只有 d/h/l/t（无 open/close/volume），故只产 d/h/l。
    d = 该 ISO 周内**最后一个交易日**（与 providers.resample_weekly 同口径），
    不是自然周末——周末常常不是交易日。
    asof：只合成到该交易日为止（判据 6，取值不得越过截止日）。
    """
    rows, _ = slice_rows(rows, asof)
    out: List[Dict[str, Any]] = []
    cur_key: Optional[Tuple[int, int]] = None
    for r in rows:
        d = r.get("d")
        try:
            iso = date.fromisoformat(d).isocalendar()
            key = (iso[0], iso[1])
        except (TypeError, ValueError):
            continue
        if key != cur_key:
            out.append({"d": d, "h": float(r["h"]), "l": float(r["l"])})
            cur_key = key
        else:
            b = out[-1]
            b["d"] = d
            b["h"] = max(b["h"], float(r["h"]))
            b["l"] = min(b["l"], float(r["l"]))
    return out


def _week_extreme_map(rows: List[Dict[str, Any]]) -> Dict[Tuple[int, int], Dict[str, Any]]:
    """整票**一次扫描**：ISO 周 -> {'H': (bar, 值), 'L': (bar, 值), 'last': bar}。

    判据 11：原先 week_extreme_bar 对每个端点各扫一遍全表（O(端点数×n)）；
    改为这里预扫一次建映射，端点侧只做 O(1) 字典查表。并列取最早一根（与旧口径一致）。
    """
    m: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for i, r in enumerate(rows):
        try:
            iso = date.fromisoformat(r.get("d")).isocalendar()
        except (TypeError, ValueError):
            continue
        k = (iso[0], iso[1])
        e = m.get(k)
        if e is None:
            m[k] = {"H": (i, float(r["h"])), "L": (i, float(r["l"]))}
            continue
        if float(r["h"]) > e["H"][1]:
            e["H"] = (i, float(r["h"]))
        if float(r["l"]) < e["L"][1]:
            e["L"] = (i, float(r["l"]))
    return m


def week_extreme_bar(rows: List[Dict[str, Any]], week_date: str, typ: str,
                     asof: Optional[str] = None,
                     week_map: Optional[Dict[Tuple[int, int], Dict[str, Any]]] = None,
                     ) -> Optional[int]:
    """周线段端点 -> 日线 bar：取该 ISO 周内 **产生极值的那根日线 bar**。

    R5 硬约束：若直接取「周末交易日」那根 bar，其 h/l 不等于周极值，
    endpoint_rules.check_price_source 容差 0 会判「价格与 bar 不同源」→ rule0 全拒。
    并列取最早一根。单点调用时内部自建映射（O(n)）；批量路径务必传 week_map，
    由 seg_points_weekly 一次建好，避免每端点重扫（判据 11）。
    """
    try:
        iso = date.fromisoformat(week_date).isocalendar()
        key = (iso[0], iso[1])
    except (TypeError, ValueError):
        return None
    if week_map is None:
        rws, _ = slice_rows(rows, asof)
        week_map = _week_extreme_map(rws)
    e = week_map.get(key)
    return e[typ][0] if e else None


def _pool_points_from_pens(pens_list, rows_for_bar, level: str,
                           stats: Optional[Dict[str, int]] = None,
                           resume: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """笔序列 -> 段端点（legal=True，含 2b 的 endpoint_j），并落到 bar。

    rows_for_bar 只用于取 bar 索引：笔端点 j 本身就是该 rows 的下标。
    resume：P2 增量锚点的已确认前缀（仅在 SEG_INCREMENTAL 打开时由调用方传入）。
    """
    if not pens_list:
        if stats is not None:
            stats["pens_zero"] = stats.get("pens_zero", 0) + 1
        return []
    segpts, _meta = endpoint_rules.seg_points(pens_list, resume=resume)
    seg_legal, _bi_legal, segmap, _seg_start_of, _m = endpoint_rules.legal_sets(pens_list, segpts)
    out: List[Dict[str, Any]] = []
    for j in sorted(seg_legal):
        p = segmap.get(j)
        if not p:
            continue
        out.append({
            "bar": int(p["bar"]),
            "price": float(p["price"]),
            "type": p["type"],
            "src": "seg" if level == "daily" else "seg_weekly",
            "level": level,
            "j": int(j),
            "endpoint_j": p.get("endpoint_j"),
            # P2：保留确认态与确认笔下标（供次日增量续算校验；不参与任何筛选）
            "kind": p.get("kind"),
            "c_j": ((p.get("fx") or {}).get("c") or {}).get("j") or p.get("c_j"),
            "merged_extreme": bool(p.get("merged_extreme")),
            "gap": bool(p.get("gap")),
            # REQ-B：B2 破坏判据的定稿时点（反抽/回踩确认笔所在 bar），供信号新鲜度使用
            "confirmed_at_bar": p.get("confirmed_at_bar"),
        })
    return out


def _seg_iv(pts: List[Dict[str, Any]], k: int) -> Tuple[float, float]:
    """段 S[k] = P[k]→P[k+1] 的价格区间 [low, high]。"""
    a, b = pts[k], pts[k + 1]
    return (min(a["price"], b["price"]), max(a["price"], b["price"]))


def _seg_trend_grouping(pts: List[Dict[str, Any]],
                        stats: Optional[Dict[str, int]] = None
                        ) -> List[Dict[str, Any]]:
    """REQ-C：段端点序列 → 走势类型两端点（替换入池，非并列）。

    口径（2026-11-23 用户裁定，POC v3 规则 B）：
      ① 走势类型起点 t 起，前三段的重叠区 [ZD, ZG]（ZD=max low，ZG=min high）= 中枢，
         固定不延长；前三段无重叠（ZD>ZG）→ 退化为固定 3 段一个走势类型。
      ② 中枢之后逐段推进：段区间与 [ZD, ZG] 相交 = 走势延续；完全在上方/下方 = 离开。
      ③ 收口（B 反向段）：离开后首根反向段出现（下跌离开后的首根上涨段 / 上涨离开
         后的首根下跌段）→ 走势类型止于该反向段的**起点端点**（= 离开极值）。
         到序列末端未收口 → 走势类型到末端。
      ④ 每个走势类型只保留首、尾两端点；相邻走势类型共享边界端点（按序列下标去重）。
      ⑤ 尾部不足 3 段 → 尾走势类型取首末两端点。
    字段（bar/type/price/kind/gap/confirmed_at_bar 等）原样沿用被保留端点的记录。
    纯分组函数，不改端点记录本身；stats 计 n_trend / n_degen / n_tail。
    """
    n = len(pts)
    kept_idx = set()
    if n == 0:
        return []
    t = 0
    n_trend = 0
    n_degen = 0
    n_tail = 0
    while t < n - 1:
        rem = n - 1 - t
        if rem < 3:
            # 尾走势类型：不足 3 段，取首末两端点
            kept_idx.add(t)
            kept_idx.add(n - 1)
            n_trend += 1
            n_tail += 1
            break
        ivs = [_seg_iv(pts, k) for k in range(t, t + 3)]
        zd = max(s[0] for s in ivs)
        zg = min(s[1] for s in ivs)
        if zd > zg:
            # 退化：前三段无重叠 → 固定 3 段一个走势类型
            kept_idx.add(t)
            kept_idx.add(t + 3)
            n_trend += 1
            n_degen += 1
            t += 3
            if t >= n - 1:
                break
            continue
        # B 反向段收口：离开后首根反向段出现 → 极值 = 该反向段起点
        k = t + 3
        end = n - 1
        leaving = None
        while k < n - 1:
            lo, hi = _seg_iv(pts, k)
            if lo <= zg and hi >= zd:
                leaving = None                      # 仍在中枢
            elif leaving is None:
                leaving = "down" if hi < zd else "up"
            elif (leaving == "down" and pts[k + 1]["price"] > pts[k]["price"]) or \
                 (leaving == "up" and pts[k + 1]["price"] < pts[k]["price"]):
                end = k                             # 反向段起点 = 离开极值
                break
            k += 1
        kept_idx.add(t)
        kept_idx.add(end)
        n_trend += 1
        t = end
    if stats is not None:
        stats["trend_groups"] = stats.get("trend_groups", 0) + n_trend
        stats["trend_degen"] = stats.get("trend_degen", 0) + n_degen
        stats["trend_tail"] = stats.get("trend_tail", 0) + n_tail
    return [pts[i] for i in sorted(kept_idx)]


def _seg_points_from_chanseg(rws: List[Dict[str, Any]],
                             pens_list: Optional[List[Any]] = None,
                             stats: Optional[Dict[str, int]] = None
                             ) -> List[Dict[str, Any]]:
    """方案 C（v7.96c 用户裁定）：走势两端点直接取 chan segseg。

    线段/走势全部由 chan.py 的 CSegListChan 两次递归产出，只收
    segseg_end / segseg_ext（走势首尾 + 20%/10笔次锚点），字段统一成
    seg_daily 契约（src='seg'，供 P2 子链起点池筛选）。
    """
    from p21_engine.chan_segseg import segseg_structure
    try:
        out = segseg_structure(rws, pens_list=pens_list)
    except Exception:  # noqa: BLE001 - 走势层失败返回空，不中断生产者
        return []
    pts: List[Dict[str, Any]] = []
    for p in out.get("points") or []:
        if p.get("src") not in ("segseg_end", "segseg_ext"):
            continue
        pts.append({
            "bar": int(p["bar"]), "type": p["type"], "price": float(p["price"]),
            "kind": "confirmed", "gap": False, "confirmed_at_bar": None,
            "src": "seg", "level": "daily",
            "j": None, "endpoint_j": None, "seg_start": None,
            "merged_extreme": False, "second_check": False,
            "chan_src": p.get("src"),
        })
    pts.sort(key=lambda x: x["bar"])
    if stats is not None:
        stats["trend_chanseg"] = stats.get("trend_chanseg", 0) + 1
    return pts


def _seg_points_recursive(pts: List[Dict[str, Any]],
                          stats: Optional[Dict[str, int]] = None
                          ) -> List[Dict[str, Any]]:
    """v7.96b（2026-12-04 用户裁定）：把线段当笔再跑一次，产出走势两端点。

    与 chan.py 两次 CSegListChan 同构：段端点 → 当成笔端点三元组 →
    同一个 endpoint_rules.seg_points 再分型一次 → 走势端点。
    中枢不再参与划分（_seg_trend_grouping 的中枢+离开+反向段收口退出生产）。
    不足 4 段无法递归 → 原样返回；第二层端点按 (bar, type) 映射回第一层
    原始记录，保留 kind / gap / confirmed_at_bar / endpoint_j 等字段。
    """
    n = len(pts)
    if n < 4:
        return pts
    pens2 = [(int(p["bar"]), p["type"], float(p["price"])) for p in pts]
    try:
        top, _meta = endpoint_rules.seg_points(pens2)
    except Exception:  # noqa: BLE001 - 递归失败退回原序列，不中断生产者
        return pts
    if not top:
        return pts
    lut: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for p in pts:
        lut.setdefault((int(p["bar"]), p["type"]), p)
    out: List[Dict[str, Any]] = []
    for q in top:
        src = lut.get((int(q["bar"]), q["type"]))
        out.append(dict(src) if src is not None else q)
    if stats is not None:
        stats["trend_recursive"] = stats.get("trend_recursive", 0) + 1
    return out


def _shared_pens(pens_list: Optional[List[Any]], rows: List[Dict[str, Any]],
                 rws: List[Dict[str, Any]]) -> List[Any]:
    """复用调用方共享的笔序列（同一票内只算一次）；asof 真切过（长度不等）则退回自算。"""
    if pens_list is not None and len(rows) == len(rws):
        return list(pens_list)
    return pens(rws)


def seg_points_daily(rows: List[Dict[str, Any]],
                     stats: Optional[Dict[str, int]] = None,
                     asof: Optional[str] = None,
                     resume: Optional[List[Dict[str, Any]]] = None,
                     pens_list: Optional[List[Any]] = None) -> List[Dict[str, Any]]:
    """A2 日线段端点生产者（asof：只用 d<=截止日 的 bar）。

    REQ-C（2026-11-23）：出口改为**走势类型两端点**（_seg_trend_grouping）——
    先全量段端点（含同 bar 去重），再按走势类型分组，每类型只留首尾两端点。
    父层起点池与终1 池（screener._seg_daily_of 经 bundle["seg_daily"]）同步生效。
    签名与返回字段（bar/type/price/kind/gap/confirmed_at_bar 等）不变。

    resume：P2 增量锚点的已确认前缀（默认 None = 全量重算）。聚合发生在出口，
    与 resume 机制无关（P2 生产默认关）。
    """
    rws, _ = slice_rows(rows, asof)
    if not rws:
        return []            # 判据 7：空输入同构空值
    # v7.96c 走势层三口径：chan（默认，直接用 chan segseg）/ recursive（ER 递归）/ trend（旧中枢收口）
    _mode = os.environ.get("CHANLUN_SEG_TREND_MODE", "chan")
    if _mode == "chan":
        return _seg_points_from_chanseg(rws, _shared_pens(pens_list, rows, rws), stats)
    raw = _pool_points_from_pens(_shared_pens(pens_list, rows, rws), rws, "daily", stats, resume=resume)
    # 同 bar 重复（legal_sets 的 endpoint_j 双注册）按 bar 去重，保留第一条
    seen = set()
    pts: List[Dict[str, Any]] = []
    for p in raw:
        if p["bar"] in seen:
            continue
        seen.add(p["bar"])
        pts.append(p)
    if stats is not None:
        stats["seg_bar_dedup"] = stats.get("seg_bar_dedup", 0) + (len(raw) - len(pts))
    if _mode == "recursive":
        return _seg_points_recursive(pts, stats)
    return _seg_trend_grouping(pts, stats)


def seg_points_daily_bi(rows: List[Dict[str, Any]],
                        stats: Optional[Dict[str, int]] = None,
                        asof: Optional[str] = None) -> List[Dict[str, Any]]:
    """A2b 日线走势类型端点生产者（笔端点不收口口径，2026-11-29 用户裁定）。

    REQ-C 的替代口径：走势类型端点 = **满足三笔重叠（=线段构造层级）的笔端点**，
    不做中枢首尾收口。实测（000825）：274 笔端点中 273 个满足三笔重叠，仅序列
    首/尾各 1 个因缺相邻笔构不成三笔窗口被排除。

    与 seg_points_daily 的区别：
      · seg_points_daily 取**段端点**（特征序列分型），出口经 _seg_trend_grouping
        收口为每走势类型首尾两端点；
      · seg_points_daily_bi 直接取**笔端点**（build_bi_fml 语义，pens 产出），
        不做任何收口，凡满足三笔重叠者全部入池。

    语义与签名：字段沿用笔端点（bar/type/price/src/level），kind/gap 等段专属
    字段不填充（笔端点无段分型语义）。asof 切分与判据 6/7 同 seg_points_daily。

    说明：本函数仅供新口径验证/后续接入用，**不破坏** seg_points_daily 现状
    （生产扫描器继续走原函数）。
    """
    rws, _ = slice_rows(rows, asof)
    if not rws:
        return []
    plist = list(pens(rws))
    M = len(plist)
    if M < 3:
        return []
    # 三笔重叠判定：笔端点 j 参与窗口 [s, s+2]（s∈{j-2,j-1,j}）的三笔重叠（ZD<ZG）
    def _bi_iv(k):
        a, b = float(plist[k][2]), float(plist[k + 1][2])
        return (min(a, b), max(a, b))

    def _in_triple(j):
        for s in (j - 2, j - 1, j):
            if s < 0 or s + 3 >= M or not (s <= j <= s + 2):
                continue
            ivs = [_bi_iv(k) for k in range(s, s + 3)]
            if max(x[0] for x in ivs) < min(x[1] for x in ivs):
                return True
        return False

    out: List[Dict[str, Any]] = []
    for j in range(M):
        if not _in_triple(j):
            if stats is not None:
                stats["trend_bi_excluded"] = stats.get("trend_bi_excluded", 0) + 1
            continue
        out.append({
            "bar": int(plist[j][0]),
            "price": float(plist[j][2]),
            "type": plist[j][1],
            "src": "seg_daily_bi",
            "level": "daily",
            "j": int(j),
        })
    if stats is not None:
        stats["trend_bi_total"] = stats.get("trend_bi_total", 0) + M
        stats["trend_bi_kept"] = stats.get("trend_bi_kept", 0) + len(out)
    return out


def seg_points_daily_segseg(rows: List[Dict[str, Any]],
                            stats: Optional[Dict[str, int]] = None,
                            asof: Optional[str] = None,
                            pens_list: Optional[List[Any]] = None,
                            zs_out: Optional[Dict[str, Any]] = None,
                            raw_out: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """A2c 日线**线段级走势类型端点**生产者 = 父层锚点池（2026-11-29 用户裁定）。

    口径（父子两级，锚点池为数字层服务，形态与数字统一）：
        父层 = 本函数：笔(生产 build_bi_fml) → 线段(chan.py CSegListChan) →
                segseg(线段的线段 = 线段级走势类型) + 线段级中枢(三线段重叠)
        子层 = seg_points_daily_bi（笔端点，不动）

    实现见 p21_engine.chan_segseg.segseg_structure（vendored chan.py Seg 子集）。
    与 seg_points_daily / seg_points_daily_bi 并存，**不破坏**两者现状。

    输出字段：bar/price/type/src/level
        src = "segseg_daily"      segseg 首尾端点（父层主锚点）
        src = "segseg_daily_ext"  segseg 内部长线段真极值偏离确认价 >=20%（父层次锚点，
                                  如 000825 的 3.04：确认 3.87、真低点 3.04）
    asof 切分同判据 6/7：只用 d<=asof 的 bar，不藏未来数据。
    """
    rws, _ = slice_rows(rows, asof)
    if not rws:
        return []
    try:
        from p21_engine.chan_segseg import segseg_structure   # 延迟导入，避免拖慢现有流程
        res = segseg_structure(rws, pens_list=_shared_pens(pens_list, rows, rws))
        if zs_out is not None:
            # v7.96a：把「最后一个含中枢走势」的结构定位透出给 build_bundle
            zs_out["zs_last"] = res.get("zs_last")
        if raw_out is not None:
            # v7.96e：把 segseg_structure 的原始 points（src 仍为 segseg_end / segseg_ext /
            # seg_end，字段原样）透出给 build_bundle，用于产出起点池专用键 segseg_primary。
            raw_out["points"] = res.get("points") or []
    except Exception:
        # fail-open：适配层模块缺失或 vendored chan.py 抛异常时降级为空池，
        # 不抛给调用方（避免整票在 scan_stream 里转成 error 事件静默掉出全池）
        if stats is not None:
            stats["segseg_error"] = stats.get("segseg_error", 0) + 1
        return []
    _src_map = {"segseg_end": "segseg_daily", "segseg_ext": "segseg_daily_ext",
                "seg_end": "segseg_daily_seg"}
    out: List[Dict[str, Any]] = []
    for p in res["points"]:
        out.append({
            "bar": int(p["bar"]),
            "price": float(p["price"]),
            "type": p["type"],
            "src": _src_map.get(p["src"], p["src"]),
            "level": "daily",
            # tier（2026-11-29 用户裁定）：
            #   primary   = 走势端点（segseg 首尾 + 确认滞后极值）——父层主锚点，终1 池用这层
            #   secondary = 线段端点——次级锚点（如 300075 的 10.40），供数字层更细定位
            "tier": p.get("tier", "primary"),
        })
    if stats is not None:
        stats["segseg_count"] = stats.get("segseg_count", 0) + len(res["segseg"])
        stats["segseg_points"] = stats.get("segseg_points", 0) + len(out)
    return out


def seg_points_weekly(rows: List[Dict[str, Any]],
                      stats: Optional[Dict[str, int]] = None,
                      asof: Optional[str] = None,
                      wrows: Optional[List[Dict[str, Any]]] = None,
                      pens_list: Optional[List[Any]] = None,
                      week_map: Optional[Dict[Tuple[int, int], Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """A1 周线段端点生产者：周线合成 -> 周线笔 -> 周线段端点 -> 落「周内极值日」日线 bar。"""
    rws, asof_eff = slice_rows(rows, asof)
    if not rws:
        return []
    _ok = len(rows) == len(rws)
    wrows = wrows if (_ok and wrows is not None) else weekly_rows_from_daily(rws, asof=asof_eff)
    if not wrows:
        return []
    _wp = list(pens_list) if (_ok and pens_list is not None) else pens(wrows)
    wpts = _pool_points_from_pens(_wp, wrows, "weekly", stats)
    week_map = week_map if (_ok and week_map is not None) else _week_extreme_map(rws)
    out: List[Dict[str, Any]] = []
    for p in wpts:
        wbar = p["bar"]
        if not (0 <= wbar < len(wrows)):
            continue
        wdate, wprice = wrows[wbar]["d"], p["price"]
        dbar = week_extreme_bar(rws, wdate, p["type"], week_map=week_map)
        if dbar is None:
            # 该周在日线里找不到（不该发生：周线由日线合成）；退化为原日期精确查找并标降级
            idx = next((i for i, r in enumerate(rws) if r.get("d") == wdate), None)
            if idx is None:
                if stats is not None:
                    stats["weekly_unmapped"] = stats.get("weekly_unmapped", 0) + 1
                continue
            dbar = idx
            if stats is not None:
                stats["weekly_date_fallback"] = stats.get("weekly_date_fallback", 0) + 1
        dprice = float(rws[dbar]["h" if p["type"] == "H" else "l"])
        if round(dprice, PRICE_NDIGITS) != round(wprice, PRICE_NDIGITS) and stats is not None:
            stats["weekly_price_mismatch"] = stats.get("weekly_price_mismatch", 0) + 1
        out.append({
            "bar": int(dbar),
            "price": dprice,          # 同源：取日线 bar 的 h/l
            "type": p["type"],
            "src": "seg_weekly",
            "level": "weekly",
            "weekly_bar": int(wbar),
            "weekly_date": wdate,
            "weekly_price": float(wprice),
            "gap": p["gap"],
            "confirmed_at_bar": p.get("confirmed_at_bar"),
        })
    return out


def pen_points_weekly(rows: List[Dict[str, Any]],
                      stats: Optional[Dict[str, int]] = None,
                      asof: Optional[str] = None,
                      wrows: Optional[List[Dict[str, Any]]] = None,
                      pens_list: Optional[List[Any]] = None,
                      week_map: Optional[Dict[Tuple[int, int], Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """A1b 周线笔端点生产者：周线合成 -> 周线笔端点 -> 落「周内极值日」日线 bar。

    与 seg_points_weekly 的区别：seg_points_weekly 取的是**段**端点（笔序列经特征序列
    分型划分后的线段端点），粒度粗、端点少；pen_points_weekly 直接取**笔**端点，
    粒度细、端点多，适合做链终1候选池。
    """
    rws, asof_eff = slice_rows(rows, asof)
    if not rws:
        return []
    _ok = len(rows) == len(rws)
    wrows = wrows if (_ok and wrows is not None) else weekly_rows_from_daily(rws, asof=asof_eff)
    if not wrows:
        return []
    wpts = list(pens_list) if (_ok and pens_list is not None) else pens(wrows)
    week_map = week_map if (_ok and week_map is not None) else _week_extreme_map(rws)
    out: List[Dict[str, Any]] = []
    for wbar, typ, wprice in wpts:
        if not (0 <= wbar < len(wrows)):
            continue
        wdate = wrows[wbar]["d"]
        dbar = week_extreme_bar(rws, wdate, typ, week_map=week_map)
        if dbar is None:
            idx = next((i for i, r in enumerate(rws) if r.get("d") == wdate), None)
            if idx is None:
                if stats is not None:
                    stats["weekly_unmapped"] = stats.get("weekly_unmapped", 0) + 1
                continue
            dbar = idx
            if stats is not None:
                stats["weekly_date_fallback"] = stats.get("weekly_date_fallback", 0) + 1
        dprice = float(rws[dbar]["h" if typ == "H" else "l"])
        if round(dprice, PRICE_NDIGITS) != round(wprice, PRICE_NDIGITS) and stats is not None:
            stats["weekly_price_mismatch"] = stats.get("weekly_price_mismatch", 0) + 1
        out.append({
            "bar": int(dbar),
            "price": dprice,
            "type": typ,
            "src": "pens_weekly",
            "level": "weekly",
            "weekly_bar": int(wbar),
            "weekly_date": wdate,
            "weekly_price": float(wprice),
        })
    return out


# ---------------------------------------------------------------------------
# A3 事实点：上市首日 / 全史最高 / 全史最低
# ---------------------------------------------------------------------------
def fact_points(rows: List[Dict[str, Any]], code: Optional[str] = None,
                listing: Optional[Dict[str, str]] = None,
                stats: Optional[Dict[str, int]] = None,
                asof: Optional[str] = None) -> List[Dict[str, Any]]:
    """三个事实点。价格一律取该 bar 的 h/l，保证与 bar 同源。

    上市首日：官方上市日期优先（data/meta/listing_dates.json，键形如 'sz.002123'）；
      日期不在缓存里 / 无记录 / 官方日早于缓存首根 -> 退化为缓存首根并显式标 `代用`。
    上市首日在该 bar 同时产出 H 与 L 两个点（bar 本身不分方向，供多空两向做起点用），
      标记 `paired='listing'`；去重按 (bar,价) 不会互相吞掉。
    asof：只用到截止日为止的 bar（判据 6）。
    """
    rows, _ = slice_rows(rows, asof)
    n = len(rows)
    out: List[Dict[str, Any]] = []
    if n == 0:
        return out

    ipo = None
    if listing and code:
        ipo = listing.get(code)
    bar: Optional[int] = None
    used = "official"
    if ipo:
        bar = next((i for i, r in enumerate(rows) if r.get("d") == ipo), None)
        if bar is None:
            bar = next((i for i, r in enumerate(rows) if str(r.get("d")) >= str(ipo)), None)
            if bar is not None:
                used = "official_nearest"
    if bar is None:
        bar, used = 0, "cache_first"
    if stats is not None:
        stats["listing_" + used] = stats.get("listing_" + used, 0) + 1
    out.append({"bar": int(bar), "price": float(rows[bar]["l"]), "type": "L",
                "src": "fact_listing", "level": "fact", "listing_used": used,
                "listing_date": ipo, "代用": used != "official", "paired": "listing"})
    out.append({"bar": int(bar), "price": float(rows[bar]["h"]), "type": "H",
                "src": "fact_listing", "level": "fact", "listing_used": used,
                "listing_date": ipo, "代用": used != "official", "paired": "listing"})

    # 全史最高/最低：并列取最早 bar（先到），并记 ties
    i_hi, i_lo = 0, 0
    ties_hi = ties_lo = 0
    for i in range(1, n):
        hi, lo = float(rows[i]["h"]), float(rows[i]["l"])
        if hi > float(rows[i_hi]["h"]):
            i_hi, ties_hi = i, 0
        elif hi == float(rows[i_hi]["h"]):
            ties_hi += 1
        if lo < float(rows[i_lo]["l"]):
            i_lo, ties_lo = i, 0
        elif lo == float(rows[i_lo]["l"]):
            ties_lo += 1
    out.append({"bar": int(i_hi), "price": float(rows[i_hi]["h"]), "type": "H",
                "src": "fact_high", "level": "fact", "ties": ties_hi})
    out.append({"bar": int(i_lo), "price": float(rows[i_lo]["l"]), "type": "L",
                "src": "fact_low", "level": "fact", "ties": ties_lo})
    return out


# ---------------------------------------------------------------------------
# A4 合池：去重 + 复合并身份 + 同向收口
# ---------------------------------------------------------------------------
_SRC_ORDER = ("seg", "seg_weekly", "seg_weekly_strict", "pens_weekly",
              "fact_listing", "fact_high", "fact_low")


def _src_label(srcs: Iterable[str]) -> str:
    ss = set(srcs)
    return "+".join([s for s in _SRC_ORDER if s in ss]) or "unknown"


def merge_pool(raw: List[Dict[str, Any]],
               stats: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """(bar, 价) 去重合并；按 bar 升序做同向收口（连续同型只留更极端者）。

    收口只按价格取极端（H 取高、L 取低），不看来源；被删点写 dropped_as_parallel，
    保留在 meta['parallel_dropped'] 里，便于验收时解释「为什么某点不在池里」。
    同价并列取最早 bar（默认口径，可被推翻）。
    """
    merged: Dict[Tuple[int, float], Dict[str, Any]] = {}
    conflicts: List[Dict[str, Any]] = []
    for p in raw:
        key = (int(p["bar"]), round(float(p["price"]), PRICE_NDIGITS))
        m = merged.get(key)
        if m is None:
            q = dict(p)
            q["srcs"] = {p["src"]}
            q["levels"] = {p.get("level")}
            q["src"] = p["src"]
            merged[key] = q
            continue
        m["srcs"].add(p["src"])
        m["levels"].add(p.get("level"))
        if p["type"] != m["type"]:
            conflicts.append({"bar": key[0], "price": key[1],
                              "kept": m["type"], "conflict": p["type"], "src": p["src"]})
        # 结构化字段优先保留段端点（level=daily > weekly > fact）
        if p.get("level") == "daily" and m.get("level") != "daily":
            for k in ("j", "endpoint_j", "merged_extreme", "gap", "level"):
                if p.get(k) is not None:
                    m[k] = p[k]

    pts = list(merged.values())
    for p in pts:
        p["src"] = _src_label(p["srcs"])
        p["srcs"] = sorted(p["srcs"])
        p["levels"] = sorted([x for x in p["levels"] if x])
    pts.sort(key=lambda p: (p["bar"], 0 if p["type"] == "H" else 1))

    kept: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    for p in pts:
        while kept and kept[-1]["type"] == p["type"]:
            prev = kept[-1]
            more_extreme = (p["price"] > prev["price"]) if p["type"] == "H" else (p["price"] < prev["price"])
            if not more_extreme:
                q = dict(p)
                q["dropped_as_parallel"] = True
                dropped.append(q)
                p = None
                break
            q = dict(prev)
            q["dropped_as_parallel"] = True
            dropped.append(q)
            kept.pop()
        if p is not None:
            kept.append(p)

    if stats is not None:
        stats["n_raw"] = len(raw)
        stats["n_merged"] = len(pts)
        stats["n_pool"] = len(kept)
        stats["parallel_dropped"] = len(dropped)
        stats["parallel_dropped_detail"] = dropped
        stats["type_conflicts"] = conflicts
    return kept


def build_bundle(rows: List[Dict[str, Any]], code: Optional[str] = None,
                 listing: Optional[Dict[str, str]] = None,
                 stats: Optional[Dict[str, Any]] = None,
                 asof: Optional[str] = None,
                 seg_resume: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """单票池预计算（v7.94m）：一次算齐日段/周段/事实点/笔端点，供多处共用。

    动机：P1 起点池（origin_pool）与终1 池（_seg_daily_of / _seg_weekly_of）、
    P2 子起点池、区间套锚点池原先各自独立调用生产者，同一票同一参数重复算 3~4 次；
    周段端点内部要跑「日→周合成 + 周线笔 + 周极值全表映射」三件重活，重复代价最大。

    口径零变化：本函数逐项调用原生产者，参数与 asof 切片方式完全一致，
    只是把结果收在一处复用。各消费者读到的值与原实现逐字节相同。
    """
    rws, asof_eff = slice_rows(rows, asof)
    if not rws:
        return {"rows": rws, "asof": asof_eff, "seg_daily": [], "seg_weekly": [],
                "pens_weekly": [], "fact": [], "pens": [], "segseg_daily": [],
                "seg_lv_daily": [], "seg_primary": [], "segseg_primary": []}

    # === P2 入口：尝试命中结构缓存（2026-12-10）===
    # 两道门：fp 命中 + pens 端点序列 100% 一致。命中则整个 bundle 直接复用。
    # pens 在入口处先算一次（build_bundle 内部本来就要算，不增成本）。
    _dense_pens: Optional[List[Any]] = None
    if code and _struct_cache.enable():
        try:
            _dense_pens = list(pens(rws))
            hit, cached_bundle = _struct_cache.try_read_bundle_cache(code, rws, _dense_pens)
            if hit and cached_bundle is not None:
                cached_bundle["asof"] = asof_eff
                return cached_bundle
            # 跨日前缀命中（2026-12-14）：新交易日只是追加 bar，缓存 pens 仍为新 pens
            # 的严格前缀时，实测九键全等（10 票对照），可安全整包复用。不过门则继续全量。
            hit_p, cached_p = _struct_cache.try_read_prefix_bundle(code, rws, _dense_pens)
            if hit_p and cached_p is not None:
                cached_p["asof"] = asof_eff
                if stats is not None:
                    stats["struct_cache_prefix_hit"] = stats.get("struct_cache_prefix_hit", 0) + 1
                # 重新锚定：把缓存 fp/pens 推进到当日，保证「缓存 == 当日全量」这一
                # 不变量逐日成立（否则锚点会滞留多日，fact/weekly 有漂移风险）。
                try:
                    anchor = dict(cached_p)
                    anchor["pens"] = list(_dense_pens)
                    _struct_cache.write_bundle_cache(
                        code, anchor, _struct_cache.compute_fp(rws))
                except Exception:
                    pass  # 锚定失败不影响本次结果，下轮退回全量
                return cached_p
        except Exception:
            _dense_pens = None  # 任何异常 → 回退全量重算，下面重新算 pens

    # === 全量重算路径 ===
    if _dense_pens is None:
        _dense_pens = list(pens(rws))
    # v7.95m（2026-11-30 用户裁定）：区间套锚点池（子层锚点池）由笔端点改为
    #   seg 级端点（线段 + 真极值修正 + 假收口缺口合并）。与父层 segseg_structure
    #   同构、层级降一级；返回 [(bar,'H'/'L',price),...]，与 pens 同形式。
    # 2026-12-01（第二步 A：同票共享产物）：建设单票池时，日线笔 / 周线行 / 周线笔 / 周极值映射
    # 原先被下游各生产者重复计算（实测每票 pens() 6 次、周线合成 2 次、周极值映射 2 次）。
    # 这里一次算齐后按参数透传，纯函数、数值零变化；asof 真切过（长度不等）时生产者自动退回自算。
    _dense_pens = list(pens(rws))
    _wrows = weekly_rows_from_daily(rws, asof=asof_eff)
    _wpens = list(pens(_wrows)) if _wrows else []
    _wmap = _week_extreme_map(rws) if _wrows else {}
    try:
        from p21_engine.chan_segseg import seg_level_points   # 延迟导入
        seg_lv = seg_level_points(rws, pens_list=_dense_pens)
    except Exception:
        # fail-open：与 segseg_structure 同策略，模块缺失/异常降级为空池
        if stats is not None:
            stats["seglv_error"] = stats.get("seglv_error", 0) + 1
        seg_lv = []
    _raw_out: Dict[str, Any] = {}
    _segseg_pts = seg_points_daily_segseg(rws, stats, asof=asof_eff,
                                          pens_list=_dense_pens, raw_out=_raw_out)
    # v7.96e（2026-12-04 用户裁定）：起点池主来源 = segseg 走势首尾两端点（只留 segseg_end）。
    #   字段原样保留（bar/price/type/src/level/tier）；segseg_ext（次锚点）与
    #   seg_end（线段确认点，secondary）不入此键。缺口合并修复在 segseg_structure 内已完成。
    _segseg_primary = [dict(p) for p in (_raw_out.get("points") or [])
                       if p.get("src") == "segseg_end"]
    _segseg_primary.sort(key=lambda p: int(p["bar"]))

    # 先组 bundle dict（P2 缓存写入需要完整 bundle）
    _bundle = {
        "rows": rws,
        "asof": asof_eff,
        "seg_daily": seg_points_daily(rws, stats, asof=asof_eff, resume=seg_resume,
                                      pens_list=_dense_pens),
        "seg_weekly": seg_points_weekly(rws, stats, asof=asof_eff, wrows=_wrows,
                                        pens_list=_wpens, week_map=_wmap),
        "pens_weekly": pen_points_weekly(rws, stats, asof=asof_eff, wrows=_wrows,
                                         pens_list=_wpens, week_map=_wmap),
        "fact": fact_points(rws, code, listing, stats, asof=asof_eff),
        "pens": list(_dense_pens),
        "segseg_daily": _segseg_pts,
        "seg_lv_daily": seg_lv,
        "seg_primary": seg_lv,
        "segseg_primary": _segseg_primary,
    }

    # === P2 出口：全量重算成功 → 同步写结构缓存（异常静默忽略）===
    if code and _struct_cache.enable():
        try:
            _struct_cache.write_bundle_cache(code, _bundle, _struct_cache.compute_fp(rws))
        except Exception:
            pass

    return _bundle


def origin_pool(rows: List[Dict[str, Any]], code: Optional[str] = None,
                listing: Optional[Dict[str, str]] = None,
                with_weekly: bool = True,
                stats: Optional[Dict[str, Any]] = None,
                asof: Optional[str] = None,
                bundle: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """A4 合池入口：日线段端点 ∪ 周线段端点 ∪ 三事实点 -> 去重 -> 同向收口。

    asof：截止交易日（判据 6）。空输入同构空值 []；pos 相对「截至日」的数据长度。
    bundle：build_bundle 的返回值；传入即复用其四项产物，不再重复调用生产者。
    """
    st = stats if stats is not None else {}
    if bundle is not None:
        rws, asof_eff = bundle["rows"], bundle["asof"]
    else:
        rws, asof_eff = slice_rows(rows, asof)
    st["asof"] = asof_eff
    st["asof_source"] = "rows_tail" if asof is None else "caller"
    st["asof_bars"] = len(rws)
    if not rws:
        st["n_raw"] = st["n_merged"] = st["n_pool"] = st["parallel_dropped"] = 0
        return []
    n = len(rws)
    if bundle is not None:
        # 必须复制：下面会 += 追加，不能改到 bundle 内的原列表
        raw = list(bundle["seg_daily"])
        _poolw = list(bundle["pens_weekly"]) if with_weekly else []
        raw += bundle["fact"]
    else:
        raw = seg_points_daily(rws, st, asof=asof_eff)
        _poolw = pen_points_weekly(rws, st, asof=asof_eff) if with_weekly else []
        raw += fact_points(rws, code, listing, st, asof=asof_eff)
    # v7.99（2026-11-16 用户裁定）：起点池回退为**周线笔**端点，替代周线段端点。
    # 周线段两套口径（seg_weekly / seg_weekly_strict）不再入起点池；生产者保留不删。
    # 实证：段口径把 sz 出链从 692 条压到 474 条（-30%），笔口径恢复覆盖面。
    if with_weekly:
        raw += _poolw
    pts = merge_pool(raw, st)
    for p in pts:
        p["pos"] = n - 1 - int(p["bar"])
    return pts


# ---------------------------------------------------------------------------
# A5 缓存层
# ---------------------------------------------------------------------------
def cache_key(code: str, asof: str, pool_version: str = POOL_VERSION,
              weekly_source: str = WEEKLY_SOURCE, adjustflag: int = 3) -> str:
    """完整键：code|asof|adjustflag|POOL_VERSION|weekly_source（判据 10）。"""
    raw = "|".join([code, str(asof), str(adjustflag), pool_version, weekly_source])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def pool_cache_path(code: str, asof: str, pool_version: str = POOL_VERSION,
                    weekly_source: str = WEEKLY_SOURCE, adjustflag: int = 3) -> Path:
    """路径里也带完整键：任一字段不同 -> 不同文件 -> 天然不命中。"""
    k = cache_key(code, asof, pool_version, weekly_source, adjustflag)
    return _pool_cache_dir() / f"{code.replace('.', '_')}_{asof}_{k}.json"


_KEY_FIELDS = ("code", "asof", "adjustflag", "pool_version", "weekly_source")


def load_pool(code: str, asof: str, pool_version: str = POOL_VERSION,
              weekly_source: str = WEEKLY_SOURCE, adjustflag: int = 3,
              stats: Optional[Dict[str, Any]] = None) -> Optional[List[Dict[str, Any]]]:
    """读缓存并**校验键**（判据 5）：五个字段任一不符即视为不命中，返回 None 让上层重算。

    只算键不校验键 = 篡改/串版本后静默复用旧池，会把未来数据或旧口径灌进结果，故必须逐项比对。
    """
    p = pool_cache_path(code, asof, pool_version, weekly_source, adjustflag)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    want = {"code": code, "asof": asof, "adjustflag": int(adjustflag),
            "pool_version": pool_version, "weekly_source": weekly_source}
    bad = [k for k in _KEY_FIELDS if data.get(k) != want[k]]
    if bad:
        if stats is not None:
            stats["cache_reject"] = bad
        return None
    if data.get("cache_key") != cache_key(code, asof, pool_version, weekly_source, adjustflag):
        if stats is not None:
            stats["cache_reject"] = ["cache_key"]
        return None
    return data.get("points")


def save_pool(code: str, asof: str, points: List[Dict[str, Any]],
              meta: Optional[Dict[str, Any]] = None,
              pool_version: str = POOL_VERSION,
              weekly_source: str = WEEKLY_SOURCE, adjustflag: int = 3) -> Path:
    p = pool_cache_path(code, asof, pool_version, weekly_source, adjustflag)
    tmp = p.with_suffix(".tmp")
    payload = {"pool_version": pool_version, "code": code, "asof": asof,
               "weekly_source": weekly_source, "adjustflag": int(adjustflag),
               "cache_key": cache_key(code, asof, pool_version, weekly_source, adjustflag),
               "meta": {k: v for k, v in (meta or {}).items()
                        if k not in ("parallel_dropped_detail", "type_conflicts")},
               "points": points}
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return p

