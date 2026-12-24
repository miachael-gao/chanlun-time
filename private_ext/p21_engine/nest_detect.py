# -*- coding: utf-8 -*-
"""
区间套汇聚检测模块（形态×数字 共振发现器）

区间套链: 波段拐点 O → 其后同型拐点对 E1<E2 (B链同质配对, 高高/低低),
    t1=E1-O ≥ t1_min, t2/t1 ≥ ratio, dev(t1, t2±1) ≤ tol  ⇒ (O,E1,E2) 成链
汇聚: 多条链按 E2 物理位置(±2根)聚类, 组内独立起点(最远间距≥gap_min)≥2
    ⇒ 区间套汇聚。历史终点汇聚=形态完美的事后验证; 锁当前的汇聚=交易信号。
口径(用户拍板): t1_min=60, ratio=1.3, tol=5(LF6 T2±1), gap_min=20, e2_tol=2
"""
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
from lf6_core import dev_strict                    # noqa: E402
from chan_struct import pens, seg_strict, seg_of, cen_shared, merge_centers, classify_segment   # noqa: E402
from num_evid import Equation                       # noqa: E402
from parallel_price import dedup_parallel, supplement_parallel, is_bar_extreme, LOCAL_N   # noqa: E402

_STRUCT_CACHE = {}
_PEN_CACHE = {}


def _pens(rows):
    """笔端点缓存: 严格笔状态机 O(N), 避免每次候选判定重算"""
    if id(rows) not in _PEN_CACHE:
        _PEN_CACHE[id(rows)] = pens(rows)
    return _PEN_CACHE[id(rows)]


# =========================================================================
# 通用方程汇聚器 (基于 Equation 数据类)
# 共振分级 (用户裁定, 2026-10-19):
#   L1 单链命中            — 单方程 dev≤5 (不输出)
#   L2 同算法跨起点汇聚    — 同 chain(A/B/C) 多起点(间距≥gap_min) 同终点
#   L3 同起点多锚点        — 同 origin 同 chain 多 e1 同终点
#   L3-BC B+C链共振     — B链 ∪ C链 (盘整族内) 同终点
#   L4 A+B∪C算法汇聚 — A链(趋势) ∩ (B链∪C链)(盘整族) 同终点
# =========================================================================
def converge_equations(eqs, e2_tol=2, gap_min=20, allow_one_origin_multi_end=False):
    """对 Equation 列表做汇聚检测, 按终点±e2_tol聚类
    返回汇聚组列表, 每组: {E2, level, eqs, reason}
    allow_one_origin_multi_end=False(默认): 与改动前逐字节等价, 仅承认 ≥2 个独立起点的汇聚;
    True: 额外追加「一 O 多 E」组(同一起点跨 ≥2 个终点簇), level='L3-O'"""
    hits_raw = [e for e in eqs if e.is_hit]
    # 同一条方程会被嵌套段(外层/走势N/段M)重复产出, 按 (chain,origin,e1,e2) 去重,
    # 保留首次出现(=最大段), 避免共振表同一方程按段名重复列示
    seen, hits = set(), []
    for e in hits_raw:
        k = (e.chain, e.origin, e.e1, e.e2)
        if k not in seen:
            seen.add(k)
            hits.append(e)
    if not hits:
        return []
    groups = []
    for e in sorted(hits, key=lambda x: x.e2):
        for g in groups:
            if abs(e.e2 - g['E2']) <= e2_tol:
                g['eqs'].append(e)
                break
        else:
            groups.append({'E2': e.e2, 'eqs': [e]})
    out = []
    from collections import defaultdict
    for g in groups:
        eqs_g = g['eqs']
        # ---- 同起点 A/C 互斥过滤(用户裁定): 同一起点不能同时有A链和C链解,
        #      二者矛盾, 保留 dev 更小的(更强)那个; 跨起点 A+C 不受限 ----
        org_acs = defaultdict(lambda: {'A': [], 'C': []})
        for e in eqs_g:
            if e.chain in ('A', 'C'):
                org_acs[e.origin][e.chain].append(e)
        drop = set()
        for org, ac in org_acs.items():
            if ac['A'] and ac['C']:
                a_dev = min(x.dev for x in ac['A'])
                c_dev = min(x.dev for x in ac['C'])
                if a_dev <= c_dev:
                    for x in ac['C']:
                        drop.add(id(x))
                else:
                    for x in ac['A']:
                        drop.add(id(x))
        eqs_g = [e for e in eqs_g if id(e) not in drop]
        if not eqs_g:
            continue

        chains = {e.chain for e in eqs_g}
        origins = sorted({e.origin for e in eqs_g})
        multi_origin = len(origins) >= 2 and origins[-1] - origins[0] >= gap_min
        # 同起点同chain多e1 (L3)
        oe = defaultdict(set)
        for e in eqs_g:
            if e.e1 is not None:
                oe[(e.origin, e.chain)].add(e.e1)
        multi_anchor = any(len(v) >= 2 for v in oe.values())
        has_A = 'A' in chains
        has_B = 'B' in chains
        has_C = 'C' in chains
        # ---- 汇聚等级判定 (用户裁定 2026-10-19) ----
        # L4: A+B∪C算法汇聚 = A链 ∩ (B链∪C链) 同终点联立
        # L3-BC: B+C链共振 = B链 ∪ C链 (盘整内部) 同终点
        # L2: 同算法跨起点 = 同 chain 多起点 (间距≥gap_min)
        # L3: 同起点多锚点 = 同 origin 同 chain 多 e1
        # L1: 单链命中 (不输出)
        if has_A and (has_B or has_C):
            level, reason = 'L4', 'A+B∪C算法汇聚: A链 ∩ (B∪C链) 联立'
        elif has_B and has_C:
            level, reason = 'L3-BC', 'B+C链共振: B链 ∪ C链 同终点'
        elif multi_origin:
            if len(chains) >= 2:
                reason = f'异链跨起点汇聚: {len(origins)}个起点'
            else:
                reason = f'同算法跨起点汇聚: {len(origins)}个独立起点'
            level = 'L2'
        elif multi_anchor:
            level, reason = 'L3', '同起点多锚点: 同一链多组参数解同终点'
        else:
            level, reason = 'L1', '单链命中'
        out.append({'E2': g['E2'], 'level': level, 'reason': reason, 'eqs': eqs_g})
    if allow_one_origin_multi_end:
        org_groups = defaultdict(list)
        for gi, g in enumerate(groups):
            for org in {e.origin for e in g['eqs'] if e.origin is not None}:
                org_groups[org].append(gi)
        for org in sorted(org_groups):
            gis = org_groups[org]
            if len(gis) < 2:                       # 单终点 = 普通单链, 不构成「多终点」
                continue
            es = [e for gi in gis for e in groups[gi]['eqs']]
            e2s = [groups[gi]['E2'] for gi in gis]
            out.append({'E2': e2s[-1], 'E2s': e2s, 'level': 'L3-O',
                        'reason': f'单起点多终点: 1个起点 {len(e2s)}个终点',
                        'eqs': es, 'origins': [org]})
    return out


def _is_struct_origin(rows, oj, e2, endpoint_price_consistent=False,
                      origin_gate='strict', loose_min_bars=120):
    """起点结构资格(用户裁定): 起点必须是结构点 —— 双向并集(2026-10-27 REQ-004):
    前进方向: O→E2 段内须展开 ≥1 个合并中枢(证明 O 是走势起点);
    反方向: X→O 段内含 ≥1 合并中枢(证明 O 终结了一段含中枢走势,
    X 由近及远回溯 oj 之前的前 10 个标准线段端点, 引擎路径 seg_of+全局笔);
    任一成立即有资格; 两个方向皆无 = 纯中途点, 不成链

    origin_gate='loose'(默认 'strict'): 双向皆无中枢时, 若 O→E2 段满足
      (a) ≥4 个次级别端点(三段闭合) 且 (b) bar 数 ≥ loose_min_bars
      ⇒ 放宽为结构起点。'strict' 路径与改动前逐字节一致。"""
    if origin_gate not in ('strict', 'loose'):
        raise ValueError(f"origin_gate 仅支持 'strict'|'loose', 收到 {origin_gate!r}")
    key = (id(rows), oj, e2, endpoint_price_consistent, origin_gate, loose_min_bars)
    if key not in _STRUCT_CACHE:
        bio = _pens(rows)
        segs = seg_of(rows, oj, e2, bio,
                      endpoint_price_consistent=endpoint_price_consistent)
        ok = len(merge_centers(cen_shared(segs))) >= 1
        if not ok:                                   # 反方向补验(仅前进失败时触发)
            ends = [s[0] for s in seg_strict(bio,
                                             endpoint_price_consistent=endpoint_price_consistent)
                    if s[0] < oj]
            for x in ends[-10:][::-1]:
                if len(merge_centers(cen_shared(seg_of(
                        rows, x, oj, bio,
                        endpoint_price_consistent=endpoint_price_consistent)))) >= 1:
                    ok = True
                    break
        if not ok and origin_gate == 'loose':
            # 无合并中枢的放宽档: 三段闭合(≥4 端点) + bar 数门槛
            ok = len(segs) >= 4 and (e2 - oj) >= loose_min_bars
        _STRUCT_CACHE[key] = ok
    return _STRUCT_CACHE[key]


def nest_chains(rows, lo, hi, zn=None, t1_min=60, ratio=1.3, tol=5,
                with_replication=False, parallel_price=False,
                pp_tol=0.005, pp_window=100,
                pool_bar_extremes=False, endpoint_price_consistent=False,
                origin_gate='strict', loose_min_bars=120):
    """枚举 (lo,hi) 段内全部区间套链
    节点池=标准线段端点(严格缠论: 分型→笔→特征序列线段);
    末根 hi 强制入池(未成形的预判端点, 型=与前一节点相反), 用于"锁当前"信号;
    zn 参数保留兼容, 不再使用
    with_replication=False(默认): 输出与改动前逐字节等价, 不附加任何字段;
    True: 每条链额外附加 'replication' 跨级别结构复制证据(仅证据, 不参与成链判据)

    新增档位(全部默认关闭, 关闭时输出与改动前逐字节一致):
    pool_bar_extremes=False: True 时端点池补 ±LOCAL_N 根 bar 级同型局部极值
        (只进 E1/E2 池, 不进起点池 opool); 且 lo 原点无中枢归属时不再被
        "下一个 seg 端点"截断(全段扫描至 hi)。该档把 'dev' 切到 solve_segment
        的 strict 口径, T2±1 窗口最小值另存 'dev_win'。
    endpoint_price_consistent=False: True 时 seg_strict 合并特征元素后,
        端点 idx 与分型实际极值同源(输出 idx 的价即极值价)。
    origin_gate='strict': 'loose' 时允许无合并中枢、但三段闭合(≥4端点) 且
        bar 数 ≥ loose_min_bars 的结构点当 O。"""
    if origin_gate not in ('strict', 'loose'):
        raise ValueError(f"origin_gate 仅支持 'strict'|'loose', 收到 {origin_gate!r}")
    bio = _pens(rows)
    segr = seg_strict(bio, endpoint_price_consistent=endpoint_price_consistent)
    pool = {j: (t, p) for j, t, p in segr}
    nds_struct = sorted([(j, t, p) for j, (t, p) in pool.items() if lo < j <= hi])
    nds = list(nds_struct)
    if not any(j == hi for j, _, _ in nds):
        # 末根是未成形的预判端点, 同時按 L/H 两型入池(下跌末段锁低点/上涨末段锁高点)
        nds += [(hi, 'L', rows[hi]['l']), (hi, 'H', rows[hi]['h'])]
    if pool_bar_extremes:
        # bar 级同型局部极值补入 E1/E2 池 (±LOCAL_N 根), 不改变起点池 opool
        seen_nt = {(j, t) for j, t, _ in nds}
        extra = []
        for j in range(lo + 1, hi + 1):
            for t, key in (('L', 'l'), ('H', 'h')):
                if (j, t) not in seen_nt and is_bar_extreme(rows, j, t, LOCAL_N):
                    extra.append((j, t, rows[j][key]))
        nds = sorted(nds + extra)
    ot = 'H' if (nds_struct and nds_struct[0][1] == 'L') else 'L'   # 首拐点与 lo 异型
    opool = [(lo, ot)] + [(j, t) for j, t, _ in nds_struct if j < hi]
    # 预计算合并中枢 span, 用于 oj_hi 边界 (B链 e2 不得跨走势类型)
    raw_cens = cen_shared(segr)
    merged_cens = merge_centers(raw_cens)
    merged_spans = []
    for c in merged_cens:
        if c['k'] < len(segr) and c['last'] < len(segr):
            merged_spans.append((segr[c['k']][0], segr[c['last']][0]))
    seg_idx_list = [s[0] for s in segr if lo <= s[0] <= hi]
    chains = []
    for oj, _ot in opool:
        # B链 e2 必须在 oj 自己走势范围内, 禁止跨走势类型
        # 走势范围 = oj 所属合并中枢的 last_idx; 离开段取下一个 seg 端点
        oj_hi = hi
        found = False
        for k_idx, l_idx in merged_spans:
            if k_idx <= oj <= l_idx:
                oj_hi = l_idx
                found = True
                break
        if not found:
            for si in seg_idx_list:
                if si > oj:
                    oj_hi = si
                    break
            # pool_bar_extremes 档: lo 是本次调用自己的走势起点, 无中枢归属时
            # 不按「下一个 seg 端点」截断, 全段扫描至 hi (仅对 lo 生效)
            if pool_bar_extremes and oj == lo:
                oj_hi = hi
        after = [n for n in nds if oj < n[0] <= oj_hi]
        for typ in ('L', 'H'):
            same = [n for n in after if n[1] == typ]
            # E1(终1) × E2(终2) 配对枚举:
            #   parallel_price=False(默认): 原样双层枚举(逐字节等价);
            #   True: E1 可补平行价格点并去重(终1 取点规则), E2 仍严格取结构候选(终2 不用规则)
            if parallel_price:
                pool_t = supplement_parallel(rows, same, tol=pp_tol,
                                             window=pp_window, hi=oj_hi)
                pairs = []
                for y in range(len(same)):
                    e2p = same[y]
                    e1s = [n for n in pool_t if n[0] < e2p[0]]
                    kept, _ = dedup_parallel(e1s, tol=pp_tol, window=pp_window)
                    pairs.extend((e1p, e2p) for e1p in kept)
            else:
                pairs = [(same[x], same[y]) for x in range(len(same))
                         for y in range(x + 1, len(same))]
            for e1, e2 in pairs:
                t1, t2 = e1[0] - oj, e2[0] - oj
                if t1 < t1_min or t2 / t1 < ratio:
                    continue
                d = min(dev_strict(t1, t2 - 1), dev_strict(t1, t2), dev_strict(t1, t2 + 1))
                if d <= tol and _is_struct_origin(
                        rows, oj, e2[0],
                        endpoint_price_consistent=endpoint_price_consistent,
                        origin_gate=origin_gate, loose_min_bars=loose_min_bars):
                    if pool_bar_extremes:
                        # 补点档与 solve_segment 同口径: dev 记 strict, 窗口最小值另存 dev_win
                        rec = {'O': oj, 'E1': e1[0], 'E2': e2[0],
                               't1': t1, 't2': t2, 'dev': dev_strict(t1, t2),
                               'dev_win': d, '型': typ}
                    else:
                        rec = {'O': oj, 'E1': e1[0], 'E2': e2[0],
                               't1': t1, 't2': t2, 'dev': d, '型': typ}
                    if with_replication:
                        from structure_replication import analyze_structure_replication
                        rec['replication'] = analyze_structure_replication(
                            rows, oj, e2[0], e1[0], e2[0])
                    chains.append(rec)
    return chains


def _build_node_pool(rows, lo, hi):
    """构建区间套节点池(仅标准线段端点), 末根强制入池; 返回 (nds, opool)

    用户裁定: 扩展 pens 结构点一律不计算, 节点池仅保留 seg_strict 端点"""
    bio = _pens(rows)
    pool = {j: (t, p) for j, t, p in seg_strict(bio)}
    nds = sorted([(j, t, p) for j, (t, p) in pool.items() if lo < j <= hi])
    if not any(j == hi for j, _, _ in nds):
        nds += [(hi, 'L', rows[hi]['l']), (hi, 'H', rows[hi]['h'])]
    ot = 'H' if (nds and nds[0][1] == 'L') else 'L'
    opool = [(lo, ot)] + [(j, t) for j, t, _ in nds if j < hi]
    return nds, opool


def nest_multi_chains(rows, lo, hi, t1_min=15, ratio=1.05, tol=5):
    """同质转移多层区间套链 (用户裁定)

    语义: 同一原点 O 出发的同型点序列中, 若 dev(t1,t2)≤tol (同质),
    则以 t2 为转移锚点, 继续找 dev(t2,t3)≤tol, 串成 t1→t2→t3→... 链.

    约束放宽说明 (用户裁定):
    - t1_min=15: 多层链首段放宽, 因结构拐点(如 B 链终点)资格已由前序确认,
      首段 t 可短(300573·T357 出发的 T391 仅 t=34)
    - ratio=1.05: 区间套核心是时间共振(dev≤tol), 时间尺度放宽为"仅需递增",
      147→168(ratio=1.14)亦为有效下钻
    - 价格不要求逐级单调: 区间套中间允许反弹笔, 仅要求终点比起点更极端
      (L: 终点价<起点价; H: 终点价>起点价)

    例 688185·T337(295.80): 低1=T195(69.13)→低2=T302(44.02)→低3=T434(37.12)
        dev(195,302)=4★, dev(302,434)=2★ ⇒ 三层同质转移链
    例 300573·T357(85.65): 低1=T34(66.44)→低2=T65(67.78)→低3=T213(35.28)
        dev(34,65)=2★, dev(65,213)=0★ ⇒ 三层链到 35.28
        低1=T147(35.10)→低2=T168(38.83)→低3=T231(32.70)
        dev(147,168)=0★, dev(168,231)=3★ ⇒ 三层链到 32.70

    返回: [{O, 型, pts:[(idx,t,p),...], devs:[d12,d23,...]}], pts 长度≥3"""
    nds, opool = _build_node_pool(rows, lo, hi)
    # 预计算合并中枢 span, 用于 oj_hi 边界 (多层链也不得跨走势类型)
    _bio = _pens(rows)
    _segr = seg_strict(_bio)
    _raw = cen_shared(_segr)
    _merged = merge_centers(_raw)
    _mspans = []
    for _c in _merged:
        if _c['k'] < len(_segr) and _c['last'] < len(_segr):
            _mspans.append((_segr[_c['k']][0], _segr[_c['last']][0]))
    _seg_idx = [s[0] for s in _segr if lo <= s[0] <= hi]
    # 标准线段点集合, 用于去重时优先保留结构点多的链
    seg_pts = set()
    for j, _, _ in seg_strict(_pens(rows)):
        seg_pts.add(j)
    out = []
    for oj, _ot in opool:
        # 走势范围边界: oj 所属合并中枢 last_idx; 离开段取下一个 seg 端点
        oj_hi = hi
        for _k, _l in _mspans:
            if _k <= oj <= _l:
                oj_hi = _l
                break
        else:
            for _si in _seg_idx:
                if _si > oj:
                    oj_hi = _si
                    break
        after = [n for n in nds if oj < n[0] <= oj_hi]
        for typ in ('L', 'H'):
            same = [(j, j - oj, p) for j, t, p in after if t == typ]
            if len(same) < 3:
                continue
            # 邻接: same[i]→same[j] (i<j) 同质 ⇔ dev(ti,tj)≤tol 且 tj/ti≥ratio
            # 价格不要求逐级极端(允许反弹笔), 仅在输出时要求终点比起点更极端
            MAX_LEN = 6   # LF6 同质转移链极少超过6级; 限长防组合爆炸
            n = len(same)
            # 预计算共振邻接(避免重复 dev 计算)
            adj = [[] for _ in range(n)]   # adj[i] = [(j, dev), ...]
            for i in range(n):
                ti = same[i][1]
                for j in range(i + 1, n):
                    tj = same[j][1]
                    if tj / ti < ratio:
                        continue
                    d = min(dev_strict(ti, tj - 1), dev_strict(ti, tj), dev_strict(ti, tj + 1))
                    if d <= tol:
                        adj[i].append((j, d))
            # DP: dp[i] = {length: (pts_idx_list, devs_list, seg_count, dev_sum)}
            # 每个 (终点i, 长度L) 只保留结构点最多、dev和最小的链
            dp = [{} for _ in range(n)]
            for i in range(n):
                if same[i][1] < t1_min:
                    continue
                dp[i][1] = ([i], [], 1 if same[i][0] in seg_pts else 0, 0)
            for i in range(n):
                if not dp[i]:
                    continue
                for j, d in adj[i]:
                    for L, (pts, devs, sc, ds) in dp[i].items():
                        if L >= MAX_LEN:
                            continue
                        new_pts = pts + [j]
                        new_devs = devs + [d]
                        new_sc = sc + (1 if same[j][0] in seg_pts else 0)
                        new_ds = ds + d
                        key = (new_sc, -new_ds)   # 越大越优(结构点多, dev和小)
                        if L + 1 not in dp[j] or key > (dp[j][L + 1][2], -dp[j][L + 1][3]):
                            dp[j][L + 1] = (new_pts, new_devs, new_sc, new_ds)
            # 收集所有长度≥3的链
            seen_end = {}
            for i in range(n):
                for L, (pts, devs, sc, ds) in dp[i].items():
                    if L < 3:
                        continue
                    end = same[pts[-1]][0]
                    p0 = same[pts[0]][2]
                    pn = same[pts[-1]][2]
                    if typ == 'L' and pn >= p0:
                        continue
                    if typ == 'H' and pn <= p0:
                        continue
                    key = (end, L)
                    cur = (sc, -ds)
                    if key not in seen_end or cur > (seen_end[key][0], -sum(seen_end[key][1])):
                        pt_list = [(same[k][0], same[k][1], same[k][2]) for k in pts]
                        seen_end[key] = (sc, devs, pt_list)
            for key, (sc, devs, pt_list) in seen_end.items():
                out.append({'O': oj, '型': typ, 'pts': pt_list, 'devs': devs})
    return out


def nest_converge(chains, gap_min=20, e2_tol=2, allow_one_origin_multi_end=False):
    """按 E2(±e2_tol 根)汇聚; 组内独立起点(最远间距≥gap_min)≥2 ⇒ 汇聚组列表
    allow_one_origin_multi_end=False(默认): 与改动前逐字节等价;
    True: 额外追加「一 O 多 E」组(同一起点落在 ≥2 个终点簇), 带 'multi_end'=True"""
    groups = []
    for c in sorted(chains, key=lambda x: x['E2']):
        for g in groups:
            if abs(c['E2'] - g[0]['E2']) <= e2_tol and c['型'] == g[0]['型']:
                g.append(c); break
        else:
            groups.append([c])
    out = []
    for g in groups:
        origins = sorted({c['O'] for c in g})
        if len(origins) >= 2 and origins[-1] - origins[0] >= gap_min:
            rec = {'E2': g[0]['E2'], 'chains': g, 'origins': origins}
            if allow_one_origin_multi_end:
                rec['multi_origin'] = True      # 扩展输出档: 显式标记「多起点锁同一终点」
            out.append(rec)
    if allow_one_origin_multi_end:
        org_groups = {}
        for gi, g in enumerate(groups):
            for org in {c['O'] for c in g}:
                org_groups.setdefault(org, []).append(gi)
        for org in sorted(org_groups):
            gis = org_groups[org]
            if len(gis) < 2:                       # 只落在单一终点簇 ⇒ 非「多终点」
                continue
            e2s = [groups[gi][0]['E2'] for gi in gis]
            cs = [c for gi in gis for c in groups[gi]]
            out.append({'E2': e2s[-1], 'E2s': e2s, 'chains': cs,
                        'origins': [org], 'multi_end': True})
    return out
