# -*- coding: utf-8 -*-
"""
数字证据层（LF6 六方周期 · 与 FML_v7.92 定稿同口径）

理论框架:
    每条数字链 = 一个同余方程 ang(a) ≡ ang(b) (mod 90)
    A链(周期一/趋势): ang(tq(P0)) ≡ ang(t+1)
    B链(周期二/盘整): ang(t1) ≡ ang(t2)
    C链(周期二/盘整): ang(th/tl(P0)) ≡ ang(t2)
    A/C 链锚点=起点自身(定稿口径): 价刻取起点价, 时间自起点起算, 价刻点=计时点;
    禁止零点移植(锚点价刻×外源零点不是方程的解, 651↔T298/T228 已证伪)
    共振 = 多方程解的交汇(同算法/异算法/跨段)
    时间口径: 原始K线根数(日线即日根数)

对外接口:
    tag(d)          dev → ★(≤5)/☆(≤10)/✗
    dw1(a,b)        T1 固定 / T2 ±1 窗最小 dev (B链口径)
    win(d,dw)       严格值+(±1 窗值)注记
    Equation        数字方程数据类
    solve_segment   一段走势的全部数字方程列表
    evid            兼容旧接口: 返回 dict (A链/B链/C链 dev)
"""
import sys
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
from lf6_core import dev_strict, tq, th, tl   # noqa: E402
from parallel_price import pick_e1, dedup_parallel, supplement_parallel  # noqa: E402

TOL = 5               # ★ 同质容差


def tag(d):
    return '★' if d <= TOL else ('☆' if d <= 10 else '✗')


def dw1(a, b):
    """T1 固定 / T2 ±1 的最小 dev (与 FML_v7.92 定稿 LF6(T1,T2±1) 同口径)"""
    return min(dev_strict(a, b - 1), dev_strict(a, b), dev_strict(a, b + 1))


def win(d, dw):
    """严格值 + (±1 窗值) 注记, 仅在两者不同档时显示"""
    return f"{d}{tag(d)}" + (f"(±1:{dw}{tag(dw)})" if tag(dw) != tag(d) else "")


@dataclass
class Equation:
    """一条数字方程: 形态端点 × 价格刻度 → 六方角偏差
    方程形式(mod 90 同余):
      A链(周期一/趋势): ang(tq(P0)) ≡ ang(t+1)
      B链(周期二/盘整): ang(t1) ≡ ang(t2)
      C链(周期二/盘整): ang(th/tl(P0)) ≡ ang(t2)  — P0=起点价, 时间自起点起算
        (价刻点=计时点, 同一物理点; 禁止零点移植: 锚点价刻×外源零点不是方程的解)
    """
    chain: str                          # 'A' | 'B' | 'C'
    algo: str                           # '周期一' | '周期二'
    origin: int                         # 起点 idx (本浪原点 lo)
    e2: int                             # 终点 idx (hi)
    t2: int                             # B/C链 t2 或 A链 t+1
    dev: int                            # 角度偏差
    tag: str                            # ★/☆/✗
    seg_name: str = ''                  # 所属走势段名
    e1: Optional[int] = None            # B链锚点 idx; C链=origin(价刻点=计时点); A链=None
    t1: Optional[int] = None            # B链 t1 (A/C链=None)
    p_scale: Optional[float] = None     # A链 tq / C链 th·tl 值 (B链=None)
    p_ref: Optional[float] = None       # 价格段原始价: A/C链=起点价P0 (B链=None)
    origin_type: Optional[str] = None   # 起点型 'L'|'H'; 原始拐点类型(pens 判定)
    pair_type: Optional[str] = None      # B链同型对类型 'L'(低对/跌链) | 'H'(高对/涨链); 决定 label

    @property
    def is_hit(self):
        return self.tag == '★'

    def b_label(self):
        """B链端点标注: gg1/gg2 高点对, dd1/dd2 低点对 (中枢内同型结构点先后顺序)
        pair_type='H' → gg1(先高), gg2(后高)
        pair_type='L' → dd1(先低), dd2(后低)
        """
        pt = self.pair_type or ('H' if self.origin_type == 'L' else 'L')
        return ('gg1', 'gg2') if pt == 'H' else ('dd1', 'dd2')

    def desc(self):
        """人类可读的方程描述"""
        if self.chain == 'A':
            return f"A链 ang(tq={self.p_scale:.0f})≡ang(t+1={self.t2}) dev={self.dev}{self.tag}"
        elif self.chain == 'B':
            l1, l2 = self.b_label()
            return f"B链 {l1}(t1={self.t1})≡{l2}(t2={self.t2}) dev={self.dev}{self.tag}"
        else:
            return f"C链 ang(价刻={self.p_scale:.0f})≡ang(相对T={self.t2}) dev={self.dev}{self.tag}"


def solve_segment(rows, lo, hi, nodes, segseq, seg_name='', morph=None,
                  morph_pts=None, origins=None, origin_types=None,
                  cen_b_pts=None, oj_his=None,
                  parallel_price=False, pp_tol=0.005, pp_window=100):
    """对一段走势(本浪原点=lo)求解数字方程, 返回 Equation 列表
    morph(形态>数字): '趋势'→主起点仅A链; '盘整'→主起点仅B/C链; None→全部(兼容旧接口)
    nodes = 段内结构节点(含起止端点); segseq = 标准线段层(回退/锚点补充用)
    morph_pts    = 结构点终点候选池(数学形态双向判断: 分型/笔端点 ∪ 线段端点),
                   A/B/C 链的终点必须落在该池; 缺省回退为段内节点池
    origins      = 结构起点池(标准线段端点 ∪ 中枢离开段端点 ∪ 中枢ZG/ZD映射点),
                   缺省回退为 nodes ∪ segseq
    origin_types = {起点idx: '趋势'|'盘整'} —— 不同起点反复套用同一标准引擎:
                   趋势起点→仅A链(tq锁定); 盘整起点→仅B/C链(形态门控);
                   未提供→B/C全扫(兼容旧接口)
    时间口径 = 原始K线根数, 自本段起点 lo 起算.

    方程来源:
      1. 主起点(lo)方程: 段级 A/B/C 链, 供【逐层标注表】显示
      2. 子起点方程: 段内每个结构起点独立求解命中(dev≤5, B链T2±1窗)的 A/B/C 链,
         供【数字方程共振】跨起点汇聚检测 (L2/L3/L4);
         主起点 lo 的非极值对(如 H 对)也参与扫描(极值主对去重),
         因其同样是合法解(如 起点T0 的 T212↔T357)"""
    span = hi - lo
    eqs = []
    # ---- A链(周期一/趋势): 起点价刻 ↔ 段总时长 ----
    if morph in (None, '趋势'):
        p0 = nodes[0][2]
        tq_val = round(tq(p0))
        t_plus_1 = span + 1
        d_a = dev_strict(tq_val, t_plus_1)
        eqs.append(Equation(
            chain='A', algo='周期一', origin=lo, e2=hi, t2=t_plus_1,
            dev=d_a, tag=tag(d_a), seg_name=seg_name, p_scale=tq_val, p_ref=p0))
    # ---- B链/C链(周期二/盘整): 同型两点 ----
    # B链结构约束(用户裁定, 与v7.92涨/跌链一致):
    #   起点型 与 配对型 相反 —— 低起点配对高点(涨链), 高起点配对低点(跌链);
    #   且终点须比锚点更极端 —— 涨: 终点高 > 锚点高; 跌: 终点低 < 锚点低.
    #   反例: 226.70(H)起点配 225.81(H)→299.99(H) 为伪链(高起点应配低点对)
    main_bA, main_bB = None, None   # 主对锚点/终点, 供子起点去重(主段为趋势时无主对)
    if morph in (None, '盘整'):
        o_type = nodes[0][1]
        pair_type = 'H' if o_type == 'L' else 'L'
        # 主 B 链语义: 起点→锚点→终点, 终点即本段终点 hi; 锚点 e1 在同型点中
        # 选 dev(e1-lo, hi-lo) 最小者(数字最共振), 而非价格最极端两点.
        # 候选池 = 传入结构点(标准线段 ∪ 笔端点).
        pool = {}
        for n in nodes:
            pool[n[0]] = (n[1], n[2])
        for n in segseq:
            if lo < n[0] <= hi:
                pool.setdefault(n[0], (n[1], n[2]))
        end_type = nodes[-1][1]
        best = None   # (e1, t1, d_win)
        if end_type == pair_type:
            # 终点 hi 是配对型, 固定 e2=hi, 选最优锚点
            if parallel_price:
                # 平行价格(终1取点): 既有候选内补同价点+同价去重后, 按 T2±1 窗最小 dev 选锚
                cands = []
                for j, (t, p) in pool.items():
                    if j >= hi or t != pair_type:
                        continue
                    if pair_type == 'H' and rows[hi]['h'] <= rows[j]['h']:
                        continue
                    if pair_type == 'L' and rows[hi]['l'] >= rows[j]['l']:
                        continue
                    cands.append((j, t, p))
                picked = pick_e1(rows, lo, cands, e2=hi, tol=pp_tol,
                                 window=pp_window, enabled=True)
                if picked is not None:
                    best = (picked['E1'], picked['t1'], picked['dev_win'])
            else:
                for j, (t, p) in pool.items():
                    if j >= hi or t != pair_type:
                        continue
                    # 终点须比锚点更极端
                    if pair_type == 'H' and rows[hi]['h'] <= rows[j]['h']:
                        continue
                    if pair_type == 'L' and rows[hi]['l'] >= rows[j]['l']:
                        continue
                    t1, t2 = j - lo, hi - lo
                    d = min(dev_strict(t1, t2 - 1), dev_strict(t1, t2), dev_strict(t1, t2 + 1))
                    if best is None or d < best[2]:
                        best = (j, t1, d)
        if best is not None:
            bA, t1, _dw = best   # 选锚按 T2±1 窗最小 dev(数字最共振)
            bB, t2 = hi, hi - lo
            main_bA, main_bB = bA, hi
            d_b = dev_strict(t1, t2)   # 存严格值, ±1 窗由 evid 的 B链w 注记
            eqs.append(Equation(
                chain='B', algo='周期二', origin=lo, e2=bB, t2=t2,
                dev=d_b, tag=tag(d_b), seg_name=seg_name, e1=bA, t1=t1,
                origin_type=nodes[0][1], pair_type=pair_type))
            # C链(价刻点=计时点): 起点自身价刻(th/tl) ↔ 终点相对T(自起点起算), 严格值
            p0c, t0c = nodes[0][2], nodes[0][1]
            tc = tl(p0c) if t0c == 'L' else th(p0c)
            tc_r = round(tc)
            d_c = dev_strict(tc_r, t2)
            eqs.append(Equation(
                chain='C', algo='周期二', origin=lo, e2=bB, t2=t2,
                dev=d_c, tag=tag(d_c), seg_name=seg_name, e1=lo, p_scale=tc_r, p_ref=p0c,
                origin_type=nodes[0][1]))
        else:
            # 回退: 终点非配对型(如趋势段终点与起点同型), 取价格最极端两同型点
            same = []
            same = [n for n in nodes if n[1] == pair_type]
            if len(same) >= 2:
                same = sorted(same, key=lambda n: n[2], reverse=(pair_type == 'H'))[:2]
            else:
                same = [(j, pool[j][0], pool[j][1]) for j in pool if pool[j][0] == pair_type]
                if len(same) >= 2:
                    same = sorted(same, key=lambda n: n[2], reverse=(pair_type == 'H'))[:2]
            if len(same) >= 2:
                bA, bB = sorted([same[0][0], same[1][0]])
                ok = (rows[bB]['h'] > rows[bA]['h']) if pair_type == 'H' else (rows[bB]['l'] < rows[bA]['l'])
                if ok:
                    main_bA, main_bB = bA, bB
                    t1, t2 = bA - lo, bB - lo
                    d_b = dev_strict(t1, t2)
                    eqs.append(Equation(
                        chain='B', algo='周期二', origin=lo, e2=bB, t2=t2,
                        dev=d_b, tag=tag(d_b), seg_name=seg_name, e1=bA, t1=t1,
                        origin_type=nodes[0][1], pair_type=pair_type))
                    p0c, t0c = nodes[0][2], nodes[0][1]
                    tc = tl(p0c) if t0c == 'L' else th(p0c)
                    tc_r = round(tc)
                    d_c = dev_strict(tc_r, t2)
                    eqs.append(Equation(
                        chain='C', algo='周期二', origin=lo, e2=bB, t2=t2,
                        dev=d_c, tag=tag(d_c), seg_name=seg_name, e1=lo, p_scale=tc_r, p_ref=p0c,
                        origin_type=nodes[0][1]))

    # ---- 子起点 A/B/C 链: 段内每个结构起点独立套用标准引擎(不同起点反复套用) ----
    # 起点池 = origins(结构起点池: 线段端点 ∪ 中枢离开段端点 ∪ ZG/ZD映射点) ∪ nodes ∪ segseq;
    # 终点池 = morph_pts(数学形态双向判断结构点 = A/B/C链终点候选), 缺省回退段内节点池;
    # 每起点独立判型(origin_types): 趋势起点→仅A链(tq锁定); 盘整起点→仅B/C链;
    # 双型(L/H)扫描: 起点型与配对型可同可反, 仅要求终点比锚点更极端;
    # 主起点 lo 也参与扫描(非极值对是合法解), 极值主对经 seen 去重不重复产出;
    # 未提供 origin_types 时保持旧行为(B/C 全扫, 仅在主段为盘整/未门控时启用)
    if morph in (None, '盘整') or origin_types is not None:
        org_pool = {}
        if origins:
            for n in origins:
                if lo <= n[0] <= hi:
                    org_pool[n[0]] = (n[1], n[2])
        for n in nodes:
            org_pool.setdefault(n[0], (n[1], n[2]))
        if segseq:
            for n in segseq:
                if isinstance(n, tuple) and len(n) >= 2:
                    j = n[0]; t = n[1]; p = n[2] if len(n) >= 3 else None
                    if not (lo <= j <= hi):
                        continue   # segseq 全量端点里只取当前段范围内的(段内节点)
                    if p is None:
                        p = rows[j]['h'] if t == 'H' else rows[j]['l']
                    org_pool.setdefault(j, (t, p))
        sub_nodes = sorted([(j, t, p) for j, (t, p) in org_pool.items()])
        if morph_pts is not None:
            struct_after = set(n[0] for n in morph_pts if lo < n[0] <= hi)
            struct_after.add(hi)   # 段终点恒为合法终点(防御)
            # B链锚点池优先级:
            # 1. cen_b_pts (中枢 span 内 pens + price∈[ZD,ZG]) → 形态层定义的中枢内 5 个结构点来源, 噪音最少
            # 2. morph_pts 子集 (pens∪seg) → 回退, 覆盖更广但噪音多
            # 核心约束: B 链锚对(gg1↔gg2 或 dd1↔dd2) 必须来自中枢内部结构点
            # 全量 morph_pts 几百个 → 450+ 方程噪音, cen_b_pts 约 20 个 → 10 条方程
            if cen_b_pts:
                b_pts = sorted([(n[0], n[1], n[2]) for n in cen_b_pts if lo < n[0] <= hi])
            else:
                b_pts = sorted([(n[0], n[1], n[2]) for n in morph_pts if lo < n[0] <= hi])
        else:
            struct_after = set(j for j in org_pool if lo < j <= hi)
            b_pts = cen_b_pts if cen_b_pts else sub_nodes

        seen = set()
        c_seen = set()
        a_seen = set()
        if main_bA is not None:
            seen.add((lo, main_bA, main_bB))      # 主对已由上方主起点方程产出, 去重
            c_seen.add((lo, main_bB))
        if morph in (None, '趋势'):
            a_seen.add((lo, hi))                  # 主 A 链已产出, 去重
        for oj in sorted(org_pool):
            if oj >= hi:
                continue
            # 每起点独立判型门控(形态门控): 趋势起点→仅A链; 盘整起点→仅B/C链;
            # 关键: 若起点有分类(otype != None), 则 None 不放行 B/C 链, 防止跨级别起点混链;
            # 仅在 origin_types 完全未提供(兼容旧接口)时才全量放行
            otype = origin_types.get(oj) if origin_types else None
            # B链全部放开 —— 中枢=盘整结构, 趋势段内每个中枢都有 B 链周期二
            # C链保持形态门控 —— 盘整起点扫 C 链价刻周期
            # A链保持形态门控 —— 趋势起点扫 A 链价刻拐点
            allow_bc = True
            allow_c  = (otype in (None, '盘整'))
            allow_a  = (otype == '趋势')
            # B链 e2 必须在 oj 自己走势范围内, 禁止跨走势类型
            # 例: 300102 oj=T83(2021-06-18) 的 B链 e2=T1288(2025年) 跨了4年, 属于跨走势类型
            oj_hi = (oj_his.get(oj, hi) if oj_his else hi)
            cand = [n for n in b_pts if oj < n[0] <= oj_hi]
            # B链扫描两种 pair_type (涨链H对 + 跌链L对):
            # 起点 typ (origin_type) 是 pens 判定的拐点类型, 不等于走势方向;
            # 例如主原点 O=299.99 是 H 型(历史最高 bar 的高点), 但 299.99→85.65
            # 这段 B 链是 HH 涨链结构 (pair_type='H'), 扫 L 对会漏掉 dev=2★ 的解.
            # 正确做法: 两种 pair_type 都扫, Equation 记录 pair_type, b_label 看 pair_type.
            if allow_bc:
                for pair_type in ('L', 'H'):
                    same_t = [n for n in cand if n[1] == pair_type]
                    # 终1(E1) × 终2(E2) 配对枚举:
                    #   默认(parallel_price=False): 原样双层枚举(逐字节等价);
                    #   开启: E1 候选可补平行价格点并去重, E2 仍严格取结构候选(终2 不用规则)
                    if parallel_price:
                        pool_t = supplement_parallel(rows, same_t, tol=pp_tol,
                                                     window=pp_window, hi=oj_hi)
                        pairs = []
                        for y in range(len(same_t)):
                            e2i = same_t[y][0]
                            e1s = [n for n in pool_t if n[0] < e2i]
                            kept, _ = dedup_parallel(e1s, tol=pp_tol, window=pp_window)
                            for n in kept:
                                pairs.append((n[0], e2i))
                    else:
                        pairs = [(same_t[x][0], same_t[y][0])
                                 for x in range(len(same_t))
                                 for y in range(x + 1, len(same_t))]
                    for e1i, e2i in pairs:
                        # 终点须比锚点更极端: 涨链终点高>锚点高; 跌链终点低<锚点低
                        if pair_type == 'H' and rows[e2i]['h'] <= rows[e1i]['h']:
                            continue
                        if pair_type == 'L' and rows[e2i]['l'] >= rows[e1i]['l']:
                            continue
                        t1, t2 = e1i - oj, e2i - oj
                        if t1 < 1 or t2 <= t1:
                            continue
                        d = min(dev_strict(t1, t2 - 1), dev_strict(t1, t2), dev_strict(t1, t2 + 1))
                        if d > TOL:
                            continue
                        key = (oj, e1i, e2i, pair_type)   # pair_type 入 key: 同 (oj,e1,e2) 不同方向是两条链
                        if key in seen:
                            continue
                        seen.add(key)
                        eqs.append(Equation(
                            chain='B', algo='周期二', origin=oj, e2=e2i, t2=t2,
                            dev=d, tag=tag(d), seg_name=seg_name, e1=e1i, t1=t1,
                            origin_type=org_pool[oj][0], pair_type=pair_type))
            # C链(价刻点=计时点): 子起点自身价刻 ↔ 终点相对T(自子起点起算), 严格值;
            # 独立扫描(不依赖B链命中), 禁止零点移植; 同一(起点,终点)只产一条
            # 价刻方向规则(用户裁定): oj→e2 上涨(e2价>oj价)用tl, 下跌(e2价<oj价)用th
            if allow_c:
                p0 = org_pool[oj][1]
                oj_type = org_pool[oj][0]  # 'L' or 'H'
                for e2i in sorted(struct_after):
                    if e2i <= oj or (oj, e2i) in c_seen:
                        continue
                    t2 = e2i - oj
                    # 取 e2 价格: 用 pens 值 bio 里最准, rows 里可能有 open/h/l/close
                    e2_price = rows[e2i]['h'] if oj_type == 'L' else rows[e2i]['l']
                    # 方向判定: e2价 > oj价 → 上涨→tl; e2价 < oj价 → 下跌→th
                    # 特殊: oj_type='L' 通常是低点, 后续走势可能上也可能下;
                    #       用 oj 本身后续段方向更准确 — 但先用 e2_price 比较.
                    if e2_price >= p0:
                        tc_r = round(tl(p0))   # 上涨周期刻度
                    else:
                        tc_r = round(th(p0))   # 下跌周期刻度
                    d_c = dev_strict(tc_r, t2)
                    if d_c <= TOL:
                        c_seen.add((oj, e2i))
                        eqs.append(Equation(
                            chain='C', algo='周期二', origin=oj, e2=e2i, t2=t2,
                            dev=d_c, tag=tag(d_c), seg_name=seg_name, e1=oj, p_scale=tc_r, p_ref=p0,
                            origin_type=oj_type))
            # A链(周期一/趋势): 趋势型子起点价刻 tq ↔ 终点相对段长 t+1(tq锁定),
            # 终点须为结构点(morph_pts); 同一(起点,终点)只产一条
            if allow_a:
                p0a = org_pool[oj][1]
                tq_r = round(tq(p0a))
                for e2i in sorted(struct_after):
                    if e2i <= oj or (oj, e2i) in a_seen:
                        continue
                    t2a = e2i - oj + 1
                    d_a = dev_strict(tq_r, t2a)
                    if d_a <= TOL:
                        a_seen.add((oj, e2i))
                        eqs.append(Equation(
                            chain='A', algo='周期一', origin=oj, e2=e2i, t2=t2a,
                            dev=d_a, tag=tag(d_a), seg_name=seg_name, p_scale=tq_r, p_ref=p0a,
                            origin_type=org_pool[oj][0]))
    return eqs


def evid(rows, lo, hi, nodes, segseq):
    """兼容旧接口: 返回 dict (由 solve_segment 转换, 仅取主起点 lo 的首条方程)"""
    eqs = solve_segment(rows, lo, hi, nodes, segseq)
    out = {}
    for e in eqs:
        if e.origin != lo:
            continue   # 只取主起点方程, 子起点方程仅供汇聚
        if e.chain == 'A' and 'A链' not in out:
            out['A链'] = e.dev
            out['A链w'] = dw1(e.p_scale, e.t2)
        elif e.chain == 'B' and 'B链' not in out:
            out['B链'] = e.dev
            out['B链w'] = dw1(e.t1, e.t2)
            out['_B端'] = (e.t1, e.t2)
        elif e.chain == 'C' and 'C链相对T' not in out:
            out['C链相对T'] = e.dev
            out['C链段长'] = dev_strict(e.p_scale, e.t2 - e.t1) if e.t1 else e.dev
            out['_C端'] = (e.p_scale, (e.t2 - (e.t1 or 0), e.t2))
    # 兜底: B链来自子起点扫描(主对未过"终点更极端"校验)时, C链未生成;
    # 用B链的终点相对T 与 主起点价刻(th/tl) 回推 C 相对偏差, 保证逐层表总能展示C证据
    if 'B链' in out and '_C端' not in out and nodes:
        p0, t0 = nodes[0][2], nodes[0][1]
        t2 = out['_B端'][1]
        tc = tl(p0) if t0 == 'L' else th(p0)
        tc_r = round(tc)
        d_c = dev_strict(tc_r, t2)
        out['C链相对T'] = d_c
        out['C链段长'] = d_c
        out['_C端'] = (tc_r, (t2, t2))
    return out
