# -*- coding: utf-8 -*-
"""
缠论形态结构判定模块（标准化形态层 · 纯形态不碰数字）

严格缠论管线：笔(完整状态机) → 标准线段(特征序列分型) → 中枢(三段重叠, 严格定义) → 走势类型
走势类型判定严格按中枢定义：
    趋势 = ≥2 个同向且震荡区间 [dd,gg] 不重叠（不触及）的独立中枢(中枢延伸不计数)
    盘整 = 独立中枢 < 2 (含中枢延伸 / 震荡区间重叠 / 回抽进前一中枢震荡区间)
对外主接口：
    classify_segment(rows, lo, hi[, bio])   一段走势的形态判定 → {'类型','依据','中枢','节点'}
    seg_of(rows, lo, hi[, bio])             段内标准线段端点序列(强制 lo/hi 端点)
    morph_points(rows[, lo, hi, bio])       结构点终点候选池(数学形态双向判断) = A/B/C链终点
    struct_origins(rows, lo, hi[, bio, info]) 结构起点池(线段端点 ∪ 中枢离开段端点 ∪ ZG/ZD映射点)
rows 元素: {'d': 'YYYY-MM-DD', 'h': float, 'l': float}  (不复权, 与交易师同口径)
"""
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, r'c:\Users\gaogigi\Documents\trae_projects\.trae\skills\lf6-zhongshu-check\scripts')
sys.path.insert(0, str(_HERE))
from chan_bi_fml import build_bi_fml, build_bi_fml_ex   # noqa: E402


# ---------- 笔 ----------
# 切断修复开关（2026-12-08 A/B 用）：CHANLUN_BI_CUT=0 时退回修复前口径（不传日期）
_BI_CUT_ENV = "CHANLUN_BI_CUT"


def _bi_cut_enabled():
    return os.environ.get(_BI_CUT_ENV, "1").strip().lower() not in ("0", "false", "off", "no")


def pens(rows):
    """K 线行序列 -> 笔端点 [ (绝对索引, 'H'/'L', 价) ]，口径复用 chan_bi_fml。
    2026-12-08 用户裁定（切断修复）：传入日期启用长停牌/复牌跳空切断，修 FML 笔状态机
    在 70% 复牌跳空后卡死、后续数百根不出笔的缺陷（000981 2015-08 例）。
    CHANLUN_BI_CUT=0 可关闭该修复（A/B 对照用），其余行为不变。

    切断收尾（2026-12-08）：重置后新序列与旧序列拼接处会冒出同向相邻端点
    （L→L / H→H）或反向倒挂（顶价低于前底），这不是合法笔，会让 chan_segseg
    的 CBi 校验抛异常（000981 实测 4 处）。此处按缠论「笔必须严格高低交替」收尾：
      ① 同向相邻：保留更极端者（H 取更高 / L 取更低）；
      ② 顶价低于前底（伪顶）/ 底价高于前顶（伪底）：直接丢弃。
    切断关闭时原序列本就严格交替，本收尾为空操作。"""
    if not rows:
        # 空输入必须早退：build_bi_fml 内部按下标取 H/L，空表会 IndexError（判据 7）
        return []
    H = [r['h'] for r in rows]
    L = [r['l'] for r in rows]
    D = [r['d'] for r in rows] if ('d' in rows[0] and _bi_cut_enabled()) else None
    kt, 笔尖 = build_bi_fml(H, L, D=D)
    out = []
    for j, v in enumerate(笔尖):
        if v is None:
            continue
        p = float(v)
        if (p == H[j] and p != L[j]) or (H[j] == L[j] and kt[j] in (1, 7)):
            typ = 'H'
        else:
            typ = 'L'
        if not out:
            out.append((j, typ, p))
            continue
        lj, lt, lp = out[-1]
        if typ == lt:                       # ① 同向相邻
            if (typ == 'H' and p >= lp) or (typ == 'L' and p <= lp):
                out[-1] = (j, typ, p)
            continue
        if typ == 'H' and p <= lp:          # ② 伪顶：顶价不高于前底
            continue
        if typ == 'L' and p >= lp:          # ② 伪底：底价不低于前顶
            continue
        out.append((j, typ, p))
    return out


# ---------- 标准线段(特征序列分型划分) ----------
def seg_strict(ends, endpoint_price_consistent=False):
    """笔端点 -> 标准线段端点（特征序列分型划分，严格缠论）。

    参数: ends = [(idx, 'H'/'L', price)]，少于 4 个时原样返回
    返回: 线段端点子序列（含首端点）；尾段无特征序列分型时，
          span>=6 只在 [i+3, M-4] 回填异型极值点，span==4 不输出末点
    endpoint_price_consistent=False(默认, 基线口径): 特征元素合并后保留首个 pk, 与改动前逐字节一致;
    True(方向A修法, 2026-11-10 试施工失败): 合并后的端点 idx 与分型实际极值同源.
          D5 漏峰修复试跑 V1 漏峰 613→697(+13.7%), V3 端点数 6119→4969(-18.8%),
          段变长导致段内漏峰增加, 不通过. 默认值保持 False.
    """
    M = len(ends)
    if M < 4:
        return list(ends)
    segs = [ends[0]]; i = 0
    while i < M - 1:
        d = 1 if ends[i + 1][2] > ends[i][2] else -1
        feat, k, e = [], i, None
        while k + 1 < M:
            up = ends[k + 1][2] > ends[k][2]
            if (d == 1 and not up) or (d == -1 and up):
                el = (ends[k + 1][2], ends[k][2], k) if d == 1 else (ends[k][2], ends[k + 1][2], k)
                if feat:
                    if endpoint_price_consistent:
                        plo, phi, pk, pkidx = feat[-1]
                        if (el[0] <= plo and el[1] >= phi) or (el[0] >= plo and el[1] <= phi):
                            # 合并后取「实际极值」所在元素的 k: d=1 取更高 high, d=-1 取更低 low
                            if d == 1:
                                if el[1] > phi:
                                    pkidx = k
                                feat[-1] = (max(plo, el[0]), max(phi, el[1]), pk, pkidx)
                            else:
                                if el[0] < plo:
                                    pkidx = k
                                feat[-1] = (min(plo, el[0]), min(phi, el[1]), pk, pkidx)
                        else:
                            feat.append(el + (k,))
                    else:
                        plo, phi, pk = feat[-1]
                        if (el[0] <= plo and el[1] >= phi) or (el[0] >= plo and el[1] <= phi):
                            feat[-1] = (max(plo, el[0]), max(phi, el[1]), pk) if d == 1 \
                                else (min(plo, el[0]), min(phi, el[1]), pk)
                        else:
                            feat.append(el)
                else:
                    feat.append(el + (k,) if endpoint_price_consistent else el)
                if len(feat) >= 3:
                    a, b, c = feat[-3], feat[-2], feat[-1]
                    if d == 1 and b[1] > a[1] and b[1] > c[1]:
                        e = b[3] if endpoint_price_consistent else b[2]; break
                    if d == -1 and b[0] < a[0] and b[0] < c[0]:
                        e = b[3] if endpoint_price_consistent else b[2]; break
            k += 1
        if e is None:
            # 尾段无特征序列分型: 同型违规时只在 [i+3, M-4] 回填异型极值点, 使两侧各 >=3 笔;
            # span==4 无合法回填位, 末点不输出, 末元素保持已确认的 ends[i]
            span = M - 1 - i
            if ends[M - 1][1] == ends[i][1]:
                if span >= 6:
                    cand = [x for x in ends[i + 3:M - 3] if x[1] != ends[i][1]]
                    fill = max(cand, key=lambda x: x[2]) if ends[i][1] == 'L' \
                        else min(cand, key=lambda x: x[2])
                    segs.append(fill)
                    segs.append(ends[M - 1])
                # span == 4: 无合法回填位, 末点不输出 (末元素保持 ends[i])
            else:
                segs.append(ends[M - 1])
            break
        segs.append(ends[e]); i = e
    return segs


# ---------- 旁路诊断: seg_strict 段内漏峰 accessor (D5 降级方案, 2026-11-10) ----------
def seg_missed_peaks(segments, rows, peak_ratio=0.10, peak_min_bars=5):
    """旁路 accessor: 不修改 seg_strict 主输出, 独立扫描每段端点之间的漏峰候选点.

    背景: REQ-006b D5 方向A试施工失败 (endpoint_price_consistent=True 使漏峰 613→697,
          段变长抵消了极值 idx 修正效果), 2026-11-10 用户裁定降级为旁路 accessor.
    判定逻辑与 docs/verify/chan_s0/seg_defect_scan.py 对齐.

    参数:
        segments: seg_strict(bio) 的输出 [(idx, 'H'/'L', price), ...]
        rows: K 线行序列 [{'d','h','l',...}, ...] (不复权)
        peak_ratio: 相对两端价格的 excess 阈值, 默认 10%
        peak_min_bars: 峰距两端各 >=N 根, 默认 5
    返回:
        list[dict] 每条代表一次漏峰候选, 不含 code, 调用方自行拼接.
        {
            "seg_idx": int,      # 第几段 (从 0 起, 指 segments[seg_idx]→segments[seg_idx+1])
            "leg": "up"|"down",
            "excess_pct": float,
            "peak_pos_pct": float,
            "leg_len": int,
            "dist_a": int,       # 峰距左端点 K 线根数
            "dist_b": int,       # 峰距右端点 K 线根数
            "peak_idx": int,     # 峰所在 bar idx
            "peak_price": float,
            "left_end": (idx, 'H'|'L', price),
            "right_end": (idx, 'H'|'L', price),
            "threshold": ">=10% & >=5bars"
        }
    """
    missed = []
    n = len(segments)
    if n < 2:
        return missed
    for si in range(n - 1):
        a, b = segments[si], segments[si + 1]
        ia, ib = a[0], b[0]
        if ib <= ia + 1:
            continue
        up = b[2] > a[2]
        base = max(a[2], b[2]) if up else min(a[2], b[2])
        if base == 0:
            continue
        if up:
            k = max(range(ia + 1, ib + 1), key=lambda i: float(rows[i].get('h', rows[i].get('H', 0))))
            ext = float(rows[k].get('h', rows[k].get('H', 0)))
            excess = (ext - base) / base
            ok = ext > base and excess >= peak_ratio
        else:
            k = min(range(ia + 1, ib + 1), key=lambda i: float(rows[i].get('l', rows[i].get('L', 0))))
            ext = float(rows[k].get('l', rows[k].get('L', 0)))
            excess = (base - ext) / base
            ok = ext < base and excess >= peak_ratio
        if not ok:
            continue
        dist_a, dist_b = k - ia, ib - k
        if dist_a < peak_min_bars or dist_b < peak_min_bars:
            continue
        leg_len = ib - ia
        missed.append({
            "seg_idx": si,
            "leg": "up" if up else "down",
            "excess_pct": round(excess * 100, 2),
            "peak_pos_pct": round(dist_a / leg_len * 100, 1) if leg_len else 0,
            "leg_len": leg_len,
            "dist_a": int(dist_a),
            "dist_b": int(dist_b),
            "peak_idx": int(k),
            "peak_price": float(ext),
            "left_end": tuple(a),
            "right_end": tuple(b),
            "threshold": f">={peak_ratio*100:.0f}% & >={peak_min_bars}bars",
        })
    return missed


# ---------- 旁路诊断: seg_strict 尾段信息损失 accessor (D6/REQ-009, 2026-11-10) ----------
def seg_tail_info(ends, rows=None):
    """旁路 accessor: 暴露 seg_strict 尾段处理造成的信息损失, 不修改主输出.

    背景: seg_strict 在末段无特征序列分型时按 REQ-006a 口径特殊处理, 共四种出口:
        diff_type_append      末点与起点异型 -> 直接收下末点; 末点未经分型确认
        same_type_fill        末点同型且 span>=6 -> 在 [i+3, M-4] 回填异型极值点 + 末点;
                              回填点不是真实分型确认点, 实测中位距末笔 69 根 K 线
        same_type_drop        末点同型且 span==4 -> 末点丢弃, 末元素保持 ends[i]
        same_type_other_drop  末点同型且 span<6 且 !=4 -> 同样静默丢弃 (全池 0 例)
    本函数只披露上述事实, 不改变 seg_strict 的端点序列.

    约束: 内部逐行复刻 seg_strict 的特征序列推进与尾段分支 (尾段起点 i 依赖全序列推进,
          无法从输出反推出口类型). 若 seg_strict 改动, 本函数必须同步; 验收以全池
          349 票复刻输出与 seg_strict 零 mismatch 作为同步性校验.

    参数:
        ends: 笔端点 [(idx, 'H'/'L', price)] (seg_strict 的输入)
        rows: 可选 K 线行序列 [{'d','h','l'}]; 传入才计算 *_gap_bars
    返回: dict
        mode             closed|short|diff_type_append|same_type_fill|same_type_drop|same_type_other_drop
        M/i/span         笔总数 / 尾段起点笔下标 / 剩余笔数
        tail_start      尾段起点笔 (idx,'H'/'L',price)
        tail_last       末笔 (idx,'H'/'L',price)
        same_type       末笔与起点是否同型
        fill            回填点 (idx,'H'/'L',price), 仅 same_type_fill
        fill_is_confirmed 恒 False (回填点不是特征序列分型确认点)
        fill_gap_ends   回填点距末笔的笔数
        fill_gap_bars   回填点距末笔的 K 线根数 (需 rows)
        fill_vs_tail_pct 回填点相对末点价差 %
        dropped         被丢弃的末笔, 仅 *_drop
        dropped_gap_ends 丢弃点距末笔笔数 (恒 0, 丢的就是末笔)
        dropped_gap_bars 丢弃点距序列末尾的 K 线根数 (需 rows)
        tail_gap_bars   末笔距 rows 最后一根的 K 线根数 (需 rows)
        tail_confirmed  末点是否经分型确认 (diff_type_append=False, 其余 True)
    """
    M = len(ends)
    out = {
        "mode": "short", "M": M, "i": None, "span": 0,
        "tail_start": None, "tail_last": tuple(ends[-1]) if M else None,
        "same_type": None,
        "fill": None, "fill_is_confirmed": False,
        "fill_gap_ends": None, "fill_gap_bars": None, "fill_vs_tail_pct": None,
        "dropped": None, "dropped_gap_ends": None, "dropped_gap_bars": None,
        "tail_gap_bars": None, "tail_confirmed": True,
    }
    if M < 4:
        if rows:
            out["tail_gap_bars"] = int(len(rows) - 1 - ends[-1][0]) if M else None
        return out

    segs = [ends[0]]
    i = 0
    tail = None
    while i < M - 1:
        d = 1 if ends[i + 1][2] > ends[i][2] else -1
        feat, k, e = [], i, None
        while k + 1 < M:
            up = ends[k + 1][2] > ends[k][2]
            if (d == 1 and not up) or (d == -1 and up):
                el = (ends[k + 1][2], ends[k][2], k) if d == 1 else (ends[k][2], ends[k + 1][2], k)
                if feat:
                    plo, phi, pk = feat[-1]
                    if (el[0] <= plo and el[1] >= phi) or (el[0] >= plo and el[1] <= phi):
                        feat[-1] = (max(plo, el[0]), max(phi, el[1]), pk) if d == 1 \
                            else (min(plo, el[0]), min(phi, el[1]), pk)
                    else:
                        feat.append(el)
                else:
                    feat.append(el)
                if len(feat) >= 3:
                    a, b, c = feat[-3], feat[-2], feat[-1]
                    if d == 1 and b[1] > a[1] and b[1] > c[1]:
                        e = b[2]
                        break
                    if d == -1 and b[0] < a[0] and b[0] < c[0]:
                        e = b[2]
                        break
            k += 1
        if e is None:
            span = M - 1 - i
            tail = {"i": int(i), "span": int(span),
                    "start": tuple(ends[i]), "last": tuple(ends[M - 1]),
                    "same_type": bool(ends[M - 1][1] == ends[i][1])}
            if tail["same_type"]:
                if span >= 6:
                    cand_j = [j for j in range(i + 3, M - 3) if ends[j][1] != ends[i][1]]
                    if not cand_j:
                        # 与 seg_strict 同源: 主函数此处会因 max/min 空序列抛错
                        raise ValueError("seg_tail_info: same_type_fill 候选为空 (seg_strict 同源缺陷)")
                    fill_j = max(cand_j, key=lambda j: ends[j][2]) if ends[i][1] == 'L' \
                        else min(cand_j, key=lambda j: ends[j][2])
                    tail["mode"] = "same_type_fill"
                    tail["fill"] = tuple(ends[fill_j])
                    tail["fill_j"] = int(fill_j)
                elif span == 4:
                    tail["mode"] = "same_type_drop"
                    tail["dropped"] = tuple(ends[M - 1])
                else:
                    tail["mode"] = "same_type_other_drop"
                    tail["dropped"] = tuple(ends[M - 1])
            else:
                tail["mode"] = "diff_type_append"
            break
        segs.append(ends[e])
        i = e

    if tail is None:
        # 正常推进到序列末尾, 无尾段特殊处理 (全池 0 例, 保留分支)
        out["mode"] = "closed"
        out["i"] = int(i)
        if rows:
            out["tail_gap_bars"] = int(len(rows) - 1 - ends[-1][0])
        return out

    last = tail["last"]
    out.update({
        "mode": tail["mode"], "M": M, "i": tail["i"], "span": tail["span"],
        "tail_start": tail["start"], "tail_last": last,
        "same_type": tail["same_type"],
    })
    if tail["mode"] == "diff_type_append":
        out["tail_confirmed"] = False
    elif tail["mode"] == "same_type_fill":
        fill = tail["fill"]
        out["fill"] = fill
        out["fill_gap_ends"] = int((M - 1) - tail["fill_j"])
        out["fill_gap_bars"] = int(last[0] - fill[0])
        out["fill_vs_tail_pct"] = round((float(fill[2]) - float(last[2])) / float(last[2]) * 100, 2) \
            if float(last[2]) else None
    else:
        out["dropped"] = tail["dropped"]
        out["dropped_gap_ends"] = 0
        if rows:
            out["dropped_gap_bars"] = int(len(rows) - 1 - last[0])
    if rows:
        out["tail_gap_bars"] = int(len(rows) - 1 - last[0])
    return out


# ---------- 中枢(共享端点三段重叠) + [ZD,ZG] 严格合并 ----------
def cen_shared(seq):
    """共享端点三段重叠中枢 + [ZD, ZG] 严格延伸合并。

    参数: seq = 线段端点序列 [(idx, 'H'/'L', price)]
    返回: [{'k','last','zd','zg','segs'}]；仅 zd<zg 成中枢，
          last 为被延伸覆盖的末端点下标，segs 为覆盖段数
    """
    out = []
    for k in range(0, len(seq) - 3):
        e = [seq[k + j][2] for j in range(4)]
        ZG = min(max(e[0], e[1]), max(e[1], e[2]), max(e[2], e[3]))
        ZD = max(min(e[0], e[1]), min(e[1], e[2]), min(e[2], e[3]))
        if ZD < ZG:
            last = k + 3
            while last + 1 < len(seq):
                a2 = min(seq[last][2], seq[last + 1][2])
                b2 = max(seq[last][2], seq[last + 1][2])
                if a2 <= ZG and b2 >= ZD:
                    last += 1
                else:
                    break
            out.append({'k': k, 'last': last, 'zd': ZD, 'zg': ZG, 'segs': last - k})
    return out


def merge_centers(raw, factor=0.5, breakdown=0.3):
    """中枢合并(缠论严格口径)
    缠论定义: 中枢区间 [ZD,ZG] 由前三段重叠走势确定, 延伸不改变区间.
    合并规则:
      1. 新中枢与当前中枢重叠(交集非空) ⇒ 同一中枢延伸, 区间取交集(max ZD, min ZG)
         —— 延伸不放宽区间, 破位低点不会拉低 ZD
      2. 合并后必须 ZD ≤ ZG(交集有效), 空交集 ⇒ 不合并, 新开中枢
      3. 新中枢 ZD 跌破前一原始中枢 ZD 超过 breakdown×前一中枢宽度 ⇒ 破位,
         新生中枢(该低点属于新趋势段, 不并入盘整中枢)
      4. 不重叠且非破位 ⇒ 新生中枢"""
    m = []
    prev = None
    for e in sorted(raw, key=lambda x: x['k']):
        if m:
            t = m[-1]
            w = min(t['zg'] - t['zd'], e['zg'] - e['zd'])
            # 交集计算: 合并后新ZD=new_zd, 新ZG=new_zg
            new_zd = max(t['zd'], e['zd'])
            new_zg = min(t['zg'], e['zg'])
            gap = new_zd - new_zg   # 交集非空时 ≤ 0
            # 破位检测: 相对前一原始中枢的下沿跌破幅度
            broken = False
            if prev is not None:
                pw = prev['zg'] - prev['zd']
                if pw > 0 and e['zd'] < prev['zd'] - breakdown * pw:
                    broken = True
            # 核心: 交集必须有效(new_zd ≤ new_zg), 且重叠度足够, 且未破位
            if new_zd <= new_zg and gap < factor * w and not broken:
                # 缠论延伸: 区间取交集, 不放宽
                t['zd'] = new_zd
                t['zg'] = new_zg
                t['last'] = max(t['last'], e['last']); t['ext'] = t.get('ext', 1) + 1
                prev = e
                continue
        m.append(dict(e, ext=1))
        prev = e
    return m


def scan_centers(seg_lows, seg_highs, start=0):
    """中枢严格扫描(czsc/chan.py 定义, 数字层与结构层共用):
    - 顺序扫描, 连续 3 个次级别走势段有重叠即成中枢:
        zg = min(三段各自高点), zd = max(三段各自低点), zd < zg 才成立;
    - 延伸: 后续段只要与 [zd,zg] 有交集(段高 >= zd 且 段低 <= zg)就并入,
      只更新 gg/dd 与 last, zd/zg 永不改;
    - 出现与 [zd,zg] 无交集的段 ⇒ 中枢结束, 下一中枢从该段起重新找 3 段重叠。
    输入: seg_lows / seg_highs 等长序列, 每个元素 = 一个次级别走势段的低/高;
    返回 [{'k','last','zd','zg','gg','dd'}], k/last 为段下标(中枢覆盖段 k..last)。"""
    out = []
    n = min(len(seg_lows), len(seg_highs))
    k = max(0, int(start))
    while k + 2 < n:
        zg = min(seg_highs[k], seg_highs[k + 1], seg_highs[k + 2])
        zd = max(seg_lows[k], seg_lows[k + 1], seg_lows[k + 2])
        if zd >= zg:
            k += 1
            continue
        last = k + 2
        gg = max(seg_highs[k], seg_highs[k + 1], seg_highs[k + 2])
        dd = min(seg_lows[k], seg_lows[k + 1], seg_lows[k + 2])
        while last + 1 < n and seg_highs[last + 1] >= zd and seg_lows[last + 1] <= zg:
            last += 1
            gg = max(gg, seg_highs[last])
            dd = min(dd, seg_lows[last])
        out.append({'k': k, 'last': last, 'zd': zd, 'zg': zg, 'gg': gg, 'dd': dd})
        k = last + 1
    return out


def cen_strict(seq):
    """严格中枢扫描(数字层, 2026-12-27 用户选 A: 缠中说禅原文定理一)。
    seq = [(idx,'H'/'L',price)], 段 j = (seq[j], seq[j+1]), 段高/段低 = 两端价的大/小;
    返回 [{'k','last','zd','zg','gg','dd','segs','ext'}]，k 为段下标、last 为端点下标。
    口径:
      ① 段数 >= 4 时首段作进入段，从第 2 段起扫；只有 3 段走势才从第 1 段起扫；
      ② 连续 3 段(A,B,C)重叠成中枢，A/C 同向为中枢形成方向；Z 走势段 = 与形成方向
         一致的段; ZD=max(d1,d2), ZG=min(g1,g2), ZD<ZG 才成立;
      ③ 延伸: 后续 Z 段区间 [dn,gn] 与 [ZD,ZG] 有重叠(含边界)才并入, 只更新 GG/DD,
         ZD/ZG 永不改; GG/DD 只遍历中枢内所有 Z 段（max(gn)/min(dn)）;
      ④ 出现不与 [ZD,ZG] 重叠的 Z 段(gn<ZD 或 dn>ZG) ⇒ 中枢结束，下一中枢从该 Z 段起扫。"""
    n = len(seq)
    if n < 4:
        return []
    m = n - 1
    seg_lows = [min(float(seq[j][2]), float(seq[j + 1][2])) for j in range(m)]
    seg_highs = [max(float(seq[j][2]), float(seq[j + 1][2])) for j in range(m)]
    dirs = [1 if float(seq[j + 1][2]) > float(seq[j][2]) else -1 for j in range(m)]
    k = 1 if m >= 4 else 0  # v7.97o 口径：段数>=4 首段作进入段跳过；仅3段从第1段起扫
    out = []
    while k + 2 < m:
        d = dirs[k]
        if dirs[k + 2] != d:          # A/C 必须同向（Z 走势段）
            k += 1
            continue
        zd = max(seg_lows[k], seg_lows[k + 2])
        zg = min(seg_highs[k], seg_highs[k + 2])
        if zd >= zg:
            k += 1
            continue
        dd = min(seg_lows[k], seg_lows[k + 2])
        gg = max(seg_highs[k], seg_highs[k + 2])
        z = k + 2
        nxt = None
        j = z + 2
        while j < m:
            if seg_lows[j] > zg or seg_highs[j] < zd:
                nxt = j
                break
            dd = min(dd, seg_lows[j]); gg = max(gg, seg_highs[j])
            z = j; j += 2
        out.append({'k': k, 'last': z + 1, 'zd': zd, 'zg': zg,
                    'gg': gg, 'dd': dd, 'segs': z - k + 1, 'ext': 1})
        if nxt is None:
            break
        k = nxt
    return out


def classify(merged, segs=None, rows=None):
    """走势类型(缠中说禅走势中枢中心定理二, 2026-12-27 用户选 A):
    相邻同级别中枢按「中枢实际震荡区间 [vol_lo, vol_hi]」判定 (2026-12-29 A链判趋势改口径):
      vol_lo/vol_hi 由 classify_segment() 基于中枢 span 内次级别元件端点极值计算(含 dd/gg 兜底);
      未带 vol_lo/vol_hi 的旧 dict 自动回退到 dd/gg;
      后VH < 前VL → 下跌及其延续;
      后VL > 前VH → 上涨及其延续;
      其余(区间直接重叠/交叉) → 形成高级别走势中枢, 本级别判盘整。
    趋势 = 相邻每对都同向延续(全为下跌延续或全为上涨延续); 否则 = 盘整。"""
    if len(merged) < 2:
        return '盘整', '独立中枢<2'
    n = len(merged)
    dirs = []
    bad = 0
    for a, b in zip(merged, merged[1:]):
        a_lo = float(a.get('vol_lo', a['dd']))
        a_hi = float(a.get('vol_hi', a['gg']))
        b_lo = float(b.get('vol_lo', b['dd']))
        b_hi = float(b.get('vol_hi', b['gg']))
        if b_hi < a_lo:
            dirs.append(-1)
        elif b_lo > a_hi:
            dirs.append(1)
        else:
            bad += 1
    if bad:
        return '盘整', f'{n}中枢形成高级别中枢x{bad}'
    if all(d == -1 for d in dirs):
        return '趋势', f'{n}个同向不重叠独立中枢'
    if all(d == 1 for d in dirs):
        return '趋势', f'{n}个同向不重叠独立中枢'
    return '盘整', f'{n}中枢方向不一致'


# ---------- 段内标准线段 ----------
def segseg_of(rows, lo, hi, bio=None, endpoint_price_consistent=False):
    """走势级(段之段)端点序列 + 中间层线段端点。

    2026-12-14 用户裁定：形态门必须「按链的起点级别各判各的」——起点来自走势端点
    (segseg) 时，中枢必须用走势级(线段级走势)判，不允许退回笔级或线段级凑数。
    做法与 chan_segseg._segs_to_bis 同构：先按 level='seg' 出线段端点，再把这些
    线段端点当「笔」喂回 seg_of 跑一次特征序列分型，得到走势级段端点。
    返回 (走势级段端点, 线段端点)：后者即走势级的「伪笔」，供 classify_segment
    的 ZD/ZG 严格取点复用同一套定义（段内笔端点 ⇒ 段内线段端点）。"""
    seg_ends = seg_of(rows, lo, hi, bio, level='seg',
                      endpoint_price_consistent=endpoint_price_consistent)
    ss = seg_of(rows, lo, hi, seg_ends, level='seg',
                endpoint_price_consistent=endpoint_price_consistent)
    return ss, seg_ends


def seg_of(rows, lo, hi, bio=None, level='seg', endpoint_price_consistent=False):
    """(lo,hi) 段的次级别端点序列
    level='seg'(默认): 标准线段端点(特征序列分型划分), 与改动前完全一致
    level='bi': 本级别一笔 = 次级别一个完整走势类型 ⇒ 直接以笔端点作为次级别元件
    level='segseg': 线段端点当笔再跑一次 ⇒ 走势级(段之段)端点, 见 segseg_of
    端点型: 与相邻笔点异型; 段内无笔点时按段方向(价中枢对比)确定"""
    if level not in ('seg', 'bi', 'segseg'):
        raise ValueError(f"level 仅支持 'seg'|'bi'|'segseg', 收到 {level!r}")
    if level == 'segseg':
        return segseg_of(rows, lo, hi, bio,
                         endpoint_price_consistent=endpoint_price_consistent)[0]
    if bio is None:
        bio = pens(rows)
    inner = [n for n in bio if lo < n[0] < hi]
    if inner:
        tlo = 'L' if inner[0][1] == 'H' else 'H'
        thi = 'L' if inner[-1][1] == 'H' else 'H'
    else:
        down = rows[lo]['h'] + rows[lo]['l'] > rows[hi]['h'] + rows[hi]['l']
        tlo = 'H' if down else 'L'
        thi = 'L' if down else 'H'
    p0 = rows[lo]['h'] if tlo == 'H' else rows[lo]['l']
    p1 = rows[hi]['h'] if thi == 'H' else rows[hi]['l']
    seq = [(lo, tlo, p0)] + inner + [(hi, thi, p1)]
    if level == 'bi':
        return seq
    return seg_strict(seq, endpoint_price_consistent=endpoint_price_consistent)


# ---------- 标准化主接口 ----------
def classify_segment(rows, lo, hi, bio=None, level='seg', endpoint_price_consistent=False):
    """一段走势的缠论形态判定（形态层唯一对外入口, 严格中枢定义）
    返回 {'类型': '趋势'|'盘整', '依据': str, '中枢': 严格中枢列表,
          '节点': 段内标准线段端点序列}
    类型⇒算法对应(由调用方执行): 趋势→A链(tq), 盘整→B链或C链(或关系)
    中枢严格口径 (缠中说禅原文, 2026-12-27 用户选 A, 见 cen_strict):
      连续 3 段重叠成中枢; Z 走势段 = 与中枢形成方向一致的段;
      ZD=max(d1,d2), ZG=min(g1,g2), GG=max(gn), DD=min(dn), n 遍历中枢内所有 Z 段;
      段数 >= 4 时首段作进入段，首个中枢从第 2 段起扫；
      延伸当且仅当 Z 段区间 [dn,gn] 与 [ZD,ZG] 有重叠(含边界)，ZD/ZG 固定不变。
      走势类型按中心定理二: 后GG<前DD(下跌延续) 或 后DD>前GG(上涨延续) 才算趋势，
      其余(含后ZG<前ZD且后GG>=前DD / 后ZD>前ZG且后DD<=前GG) 形成高级别中枢→盘整。
    level: 'seg'(默认, 标准线段) | 'bi'(本级别一笔=次级别完整走势, 以笔为元件)
           | 'segseg'(线段级走势=段之段, 起点来自走势端点时必须用它)
           默认路径与改动前逐字节等价; 'bi'/'segseg' 仅在显式传参时生效"""
    if bio is None:
        bio = pens(rows)
    # pens_in 的元件级别必须与中枢级别一致：'segseg' 的次级别元件是线段，
    # 故 ZD/ZG 严格取点里的「段内笔端点」换成线段端点（伪笔），不退回原始笔。
    pens_src = bio
    if level == 'segseg':
        segs, pens_src = segseg_of(rows, lo, hi, bio,
                                   endpoint_price_consistent=endpoint_price_consistent)
    else:
        segs = seg_of(rows, lo, hi, bio, level=level,
                      endpoint_price_consistent=endpoint_price_consistent)
    # 中枢严格口径(czsc/chan.py, 2026-12-18 用户裁定): 顺序扫描, 连续 3 段重叠定 zd/zg,
    # 延伸只更新 gg/dd, zd/zg 永不随延伸变化; 不再滑窗、不再做交集压缩、不再用 Z1/Z2 覆盖。
    merged = cen_strict(segs)
    # 中枢震荡区间 [vol_lo, vol_hi]: 中枢 span 内笔端点实际最低/最高(含中枢端点), 用于披露
    pens_in = [(i, t, p) for i, t, p in pens_src if lo <= i <= hi]
    for c in merged:
        s0 = segs[c['k']][0]
        s1 = segs[c['last']][0]
        span_pens = [p for i, t, p in pens_in if s0 <= i <= s1]
        if span_pens:
            c['vol_lo'] = min(min(span_pens), c['dd'])
            c['vol_hi'] = max(max(span_pens), c['gg'])
        else:
            c['vol_lo'], c['vol_hi'] = c['dd'], c['gg']
    typ, why = classify(merged, segs=segs, rows=rows)
    return {'类型': typ, '依据': why, '中枢': merged, '节点': segs}


def classify_segment_auto(rows, lo, hi, bio=None, levels=('segseg', 'seg', 'bi')):
    """三级自动递降走势类型判定（与 screener_v792._amorph 递降规则一致）。

    从 levels[0] 起依次调用 classify_segment；某级 类型=='趋势' 或 中枢数>0
    即停止并采用该级，否则降级；到 levels[-1] 为止。
    bio 不传时 pens(rows)，与数字层同源；各次调用复用同一 bio 不重复算笔。
    返回 {'类型','依据','级别','中枢','链'}，链为每一级实际结果（审计/诊断）。
    """
    if bio is None:
        bio = pens(rows)
    chain = []
    picked_lv = levels[-1]
    picked_info = None
    for lv in levels:
        info = classify_segment(rows, lo, hi, bio=bio, level=lv)
        cens = info.get('中枢') or []
        chain.append({
            'level': lv,
            '类型': info['类型'],
            '依据': info['依据'],
            '中枢数': len(cens),
        })
        picked_lv, picked_info = lv, info
        if info['类型'] == '趋势' or len(cens) > 0:
            break
    return {
        '类型': picked_info['类型'],
        '依据': picked_info['依据'],
        '级别': picked_lv,
        '中枢': picked_info.get('中枢') or [],
        '链': chain,
    }


# ---------- 结构点提取 ----------
def morph_points(rows, lo=0, hi=None, bio=None):
    """A/B/C链终点候选池(数学形态双向判断)
    双向: 同时取局部极大(H型)与局部极小(L型)两极结构点;
    来源: 分型点(笔端点) ∪ 标准线段端点 —— 结构点即 A/B/C 链的终点.
    返回 [(idx, 'L'|'H', price)] 按 idx 排序"""
    if hi is None:
        hi = len(rows) - 1
    if bio is None:
        bio = pens(rows)
    pool = {}
    for i, t, p in bio:
        if lo <= i <= hi:
            pool[i] = (i, t, p)
    for i, t, p in seg_of(rows, lo, hi, bio):
        pool[i] = (i, t, p)
    return [pool[k] for k in sorted(pool)]


def cen_core(rows, info, bio=None):
    """每个中枢内部span的核心结构点 gg1/gg2/dd1/dd2 (B链5端点中除oj外的4端点)。
    内部span = 中枢[ZD,ZG]区间内最后一个seg端点位置;
    span内pens 按时间序命名(严格缠论口径, 不按价格排序):
      gg1 = 最先出现的 H 点; dd1 = 最先出现的 L 点;
      dd2 = dd1 之后最近的 L 点; gg2 = gg1 之后最近的 H 点。
    返回 [(span_k_idx, span_last_idx, [(idx,'L'|'H',price),...])] 按中枢顺序"""
    if bio is None:
        bio = pens(rows)
    segs = info['节点']
    out = []
    for c in info['中枢']:
        # 注意: 合并中枢的 seg[k]/seg[last] 本身可能在 [ZD,ZG] 外(是进出段),
        # 所以不能 break —— 要扫描全部 segs[k..last], 找最后一个 in-range 的
        s0 = segs[c['k']][0]
        s_inner = s0  # 没找到就用起点做兜底
        for si in range(c['k'], c['last'] + 1):
            _, _, sp = segs[si]
            if c['zd'] <= sp <= c['zg']:
                s_inner = segs[si][0]
        inner = sorted(
            [(i, t, p) for i, t, p in bio if s0 <= i <= s_inner],
            key=lambda x: x[0],
        )
        cand = []
        gg1 = next((x for x in inner if x[1] == 'H'), None)
        dd1 = next((x for x in inner if x[1] == 'L'), None)
        if gg1 is not None:
            cand.append(gg1)                                           # gg1 最先出现的 H
            gg2 = next((x for x in inner if x[1] == 'H' and x[0] > gg1[0]), None)
            if gg2 is not None:
                cand.append(gg2)                                       # gg2 gg1 之后最近的 H
        if dd1 is not None:
            cand.append(dd1)                                           # dd1 最先出现的 L
            dd2 = next((x for x in inner if x[1] == 'L' and x[0] > dd1[0]), None)
            if dd2 is not None:
                cand.append(dd2)                                       # dd2 dd1 之后最近的 L
        seen, uniq = set(), []
        for x in cand:
            if x[0] not in seen:
                seen.add(x[0])
                uniq.append(x)
        out.append((s0, s_inner, sorted(uniq)))
    return out


def struct_origins(rows, lo, hi, bio=None, info=None):
    """结构起点池(缠论结构点): 标准线段端点 ∪ 中枢离开段端点 ∪ 中枢核心结构点(gg1/gg2/dd1/dd2)
    返回 [(idx, 'L'|'H', price)] 按 idx 排序"""
    if bio is None:
        bio = pens(rows)
    if info is None:
        info = classify_segment(rows, lo, hi, bio)
    segs = info['节点']
    pool = {}
    for i, t, p in segs:
        pool[i] = (i, t, p)
    for c in info['中枢']:
        nxt = c['last'] + 1
        if nxt < len(segs):
            i, t, p = segs[nxt]
            pool.setdefault(i, (i, t, p))
    for _, _, pts in cen_core(rows, info, bio):
        for i, t, p in pts:
            pool.setdefault(i, (i, t, p))
    return [pool[k] for k in sorted(pool)]


def second_bs_v240524(rows, bio=None, di=1, w=9, t=2, min_len=7):
    """czsc `cxt_second_bs_V240524` 严格二买/二卖, 1:1 移植。

    判定(重叠计数法, 非经典「一买后次级别回抽」):
      1. 前置: len(bio) >= w+di+5 且 末笔延伸无包含K线数 <= 7。
      2. bis = 末 w 笔(含末笔); last = bis[-1]。
      3. last_fx = (新高[last_idx], 新低[last_idx])  —— 笔终点分型区间(无包含K线 high/low)。
      4. 遍历 bis[:-1] 中 笔长>=min_len 的笔, 统计其 fx_b 与 last_fx 区间重叠数 zs_count。
      5. overlap(h1,l1,h2,l2) = max(l1,l2) < min(h1,h2)  (不含边界)。
      6. last 向下且 zs>=t -> 二买; 向上且 zs>=t -> 二卖; 否则 其他。

    返回:
      {'signal': 'B2'|'S2'|None, 'zs_count': int, 'valid': bool,
       'last': (idx,'H'/'L',price)|None, 'last_fx': (high,low)|None,
       'evidence': [{'idx':int,'len':int,'fx':(high,low),'overlap':bool}...],
       'reason': str}
    """
    if bio is None:
        bio = pens(rows)
    H = [r['h'] for r in rows]
    L = [r['l'] for r in rows]
    core = build_bi_fml_ex(H, L)
    新高, 新低, nk = core['新高'], core['新低'], core['nk']

    empty = {'signal': None, 'zs_count': 0, 'valid': False, 'last': None,
             'last_fx': None, 'evidence': [], 'reason': ''}
    if len(bio) < w + di + 5:
        empty['reason'] = f'笔数不足: {len(bio)} < {w+di+5}'
        return empty

    # 末笔延伸无包含K线数: 最后原始K线所属无包含序号 - 末笔端点所属序号
    last = bio[-1]
    li = last[0]
    bars_ubi = nk[len(rows) - 1] - nk[li]
    if bars_ubi > 7:
        empty['reason'] = f'末笔延伸过久: {bars_ubi} > 7'
        return empty

    # 末 w 笔(含末笔): 从倒数第 di 笔起取 w 笔
    bis = bio[-(w + di):][:w] if len(bio) >= w + di else bio[-w:]
    last_fx = (新高[li], 新低[li])
    zs = 0
    evidence = []
    for j, pt in enumerate(bis[:-1]):
        a = pt[0]
        b = bis[j + 1][0]                       # 该笔终点 = 下一笔起点
        length = nk[b] - nk[a] + 1              # 笔长 = 无包含K线数(含两端)
        fx = (新高[b], 新低[b])
        ov = max(last_fx[1], fx[1]) < min(last_fx[0], fx[0])   # 不含边界
        if length >= min_len and ov:
            zs += 1
        evidence.append({'idx': a, 'len': length, 'fx': fx, 'overlap': ov})

    sig = None
    if zs >= t:
        # czsc: 二买 = 末笔方向 Down(终点=低点'L'); 二卖 = 末笔方向 Up(终点=高点'H')
        sig = 'B2' if last[1] == 'L' else 'S2'
    return {'signal': sig, 'zs_count': zs, 'valid': True, 'last': last,
            'last_fx': last_fx, 'evidence': evidence,
            'reason': '二买' if sig == 'B2' else ('二卖' if sig == 'S2' else '其他')}

