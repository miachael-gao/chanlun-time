# -*- coding: utf-8 -*-
"""
单票「形态 × 数字」双重诊断器（基于规则库 §14 结构化分析法）

流程：① 形态定结构(chan_struct) → ② 结构选算法 → ③ 数字验证(lf6_core) + 递归下钻
用法：
    python diag_stock.py sz_300775                       # 自动 origin=v7.92起点池, 自动走势分层
    python diag_stock.py sz_300775 --anchors 554,1148,1632,1793   # 指定走势边界(本浪原点)
    python diag_stock.py sz_300036 --origin 120 --anchors 120,300
"""
import json, sys, argparse
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_CACHE = _HERE / '_cache_cyb'
sys.path.insert(0, str(_HERE))
from sim_fml_v792 import fml_chain                              # noqa: E402
from chan_struct import pens, seg_strict, classify_segment, morph_points, struct_origins, cen_core, cen_shared, merge_centers  # noqa: E402
from nest_detect import nest_chains, nest_multi_chains, nest_converge, converge_equations   # noqa: E402
from num_evid import TOL, tag, win, evid, tq, solve_segment, dev_strict, dw1   # noqa: E402

MIN_SEG = 25          # 递归下钻的最小段长(根)


# ---------- 数据 ----------
def load(code):
    return json.load(open(_CACHE / f'{code}.json', encoding='utf-8'))


TABLE = []            # 逐层标注表: (层, 子结构, 端点(价·T), 类型, 算法, 数字证据, 形态证据)
ALL_EQS = []          # 全部走势段的数字方程列表 (用于跨段汇聚检测)
HINT60 = []           # 60分同质提示候选: 各层 B链/C链 判定行的日线原始值


def _x4(chain, p_scale, t1, t2):
    """日线 → 60分粗粒化: 时间侧 ×4 (1日线根 = 4根60分), 价刻侧(th/tl/tq)不变.
       B链两段都是时间 ⇒ 双侧 ×4; A/C链价刻侧固定 ⇒ 仅时间侧 ×4.
       返回 (严格dev, ±1根60分窗口dev). 仅作建议同质提示, 非真60分结论."""
    if chain == 'B':
        a, b = (t1 or 0) * 4, t2 * 4
    else:
        a, b = round(p_scale), t2 * 4
    return dev_strict(a, b), dw1(a, b)


def is_single_seg(lo, hi, segseq):
    """(lo,hi) 是否为严格线段层的相邻两端点 ⇒ 单一线段(无内部级别)"""
    for i, x in enumerate(segseq):
        if x[0] == lo:
            return i + 1 < len(segseq) and segseq[i + 1][0] == hi
    return False


def emit(rows, O, lo, hi, name, depth, max_depth, segseq, recurse=True, bio=None):
    info = classify_segment(rows, lo, hi, bio)
    nodes = info['节点']
    merged = info['中枢']
    typ, why = info['类型'], info['依据']
    # 形态层两职责输出: ①走势类型(typ) ②结构点(数学形态双向判断) = A/B/C链终点候选
    mpts = morph_points(rows, lo, hi, bio)
    orgs = struct_origins(rows, lo, hi, bio, info)
    # === B 链锚点池 (规则库 L101/L102: 仅本走势中枢核心结构点 gg1/gg2/dd1/dd2) ===
    # B链合法锚点/终点只允许 gg1/gg2/dd1/dd2; 禁止把次级别走势的笔端点(小一级 dd/gg)
    # 灌进锚点池做跨走势配对 —— 否则会产出无意义的长周期假链。
    # 单段/无中枢段无锚点，回退 morph_pts，但以 oj 自身走势范围(oj_his)为界。
    cen_b_pts = []
    if merged and bio:
        seen_b = set()
        for _, _, pts in cen_core(rows, info, bio):
            for i, t, p in pts:
                if lo <= i <= hi and i not in seen_b:
                    seen_b.add(i)
                    cen_b_pts.append((i, t, p))
        cen_b_pts.sort()
    # 不同起点反复套用同一标准引擎: 每个结构起点独立判型(趋势起点→A链 / 盘整起点→B/C链)
    # 同时算每个 oj 的走势终点 (走势范围边界), B链锚点 e2 不得跨此边界
    # 边界定义: oj 所属的合并中枢 span 的 last_idx; 若在离开段则取下一个 seg 端点
    segr = seg_strict(bio)
    raw_cens = cen_shared(segr)
    merged_cens = merge_centers(raw_cens)
    # 给每个合并中枢补上绝对 idx span
    merged_with_idx = []
    for c in merged_cens:
        nodes_c = classify_segment(rows, lo, hi, bio)['节点']  # 本 emit 已算过 info, 复用
        # 用 seg_strict 的端点对齐中枢 span
        k_seg = segr[c['k']] if c['k'] < len(segr) else None
        l_seg = segr[c['last']] if c['last'] < len(segr) else None
        if k_seg and l_seg:
            merged_with_idx.append((k_seg[0], l_seg[0]))  # (k_idx, last_idx) 绝对 idx
    # 对每个 oj 算 oj_hi
    otypes = {}
    oj_his = {}
    seg_idx_list = [s[0] for s in segr if lo <= s[0] <= hi]
    for oj, _, _ in orgs:
        if oj >= hi:
            continue
        seg_info = classify_segment(rows, oj, hi, bio)
        otypes[oj] = seg_info['类型']
        # 找 oj 所属的合并中枢
        oj_hi = hi  # 默认
        found = False
        for k_idx, l_idx in merged_with_idx:
            if k_idx <= oj <= l_idx:
                oj_hi = l_idx
                found = True
                break
        if not found:
            # oj 在离开段: 取下一个 seg 端点作为走势范围终点
            for si in seg_idx_list:
                if si > oj:
                    oj_hi = si
                    break
        oj_his[oj] = oj_hi
    otypes[lo] = typ
    oj_his[lo] = hi
    is_seg = is_single_seg(lo, hi, segseq)
    single = is_seg or (not merged and name != '外层')
    ev = evid(rows, lo, hi, nodes, segseq)
    # 形态>数字: 走势形态决定可用链型 —— 趋势→A链, 盘整→B/C链
    # 单段也验证 A链(趋势) + C链(价刻点=计时点), B链因无同型两点对通常为空
    if single:
        seg_eqs = solve_segment(rows, lo, hi, nodes, segseq, seg_name=name, morph=None,
                                morph_pts=mpts, origins=orgs, origin_types=otypes,
                                cen_b_pts=cen_b_pts, oj_his=oj_his)
    elif typ == '趋势':
        seg_eqs = solve_segment(rows, lo, hi, nodes, segseq, seg_name=name, morph='趋势',
                                morph_pts=mpts, origins=orgs, origin_types=otypes,
                                cen_b_pts=cen_b_pts, oj_his=oj_his)
    else:
        seg_eqs = solve_segment(rows, lo, hi, nodes, segseq, seg_name=name, morph='盘整',
                                morph_pts=mpts, origins=orgs, origin_types=otypes,
                                cen_b_pts=cen_b_pts, oj_his=oj_his)
    ALL_EQS.extend(seg_eqs)
    p0, p1 = nodes[0][2], nodes[-1][2]
    ep = f'{p0:.2f}(T{lo-O})→{p1:.2f}(T{hi-O})'
    # B链标准化端点标注: L起点(涨链, HH对)→高1/高2; H起点(跌链, LL对)→低1/低2
    b_lbl = ('高1', '高2') if nodes[0][1] == 'L' else ('低1', '低2')
    cen_txt = f"{len(merged)}中枢"
    if merged:
        c = merged[-1]
        cen_txt += f"[{c['zd']:.2f},{c['zg']:.2f}]延伸x{c['ext']}"

    if single:
        why_s = '单一线段' if is_seg else '无有效中枢'
        typ2 = '单段(无级别)'
        # 单段也显示 A链(趋势) + C链(价刻) 数字验证
        p0s = nodes[0][2]
        a_str = f"A链 dev(tq={round(tq(p0s))},t+1={hi-lo+1})={win(ev['A链'], ev['A链w'])}"
        parts = [a_str]
        if 'B链' in ev:
            parts.append(f"B链 {b_lbl[0]}=T{ev['_B端'][0]} {b_lbl[1]}=T{ev['_B端'][1]} dev={win(ev['B链'], ev['B链w'])}")
        if 'C链相对T' in ev:
            parts.append(f"C链 dev({ev['_C端'][0]},相对T{ev['_C端'][1][1]})={ev['C链相对T']}{tag(ev['C链相对T'])}")
        numev = ' | '.join(parts)
        algo_parts = []
        if tag(ev['A链w']) == '★': algo_parts.append('A链')
        if 'B链' in ev and tag(ev['B链w']) == '★': algo_parts.append('B链')
        if 'C链相对T' in ev and tag(ev['C链相对T']) == '★': algo_parts.append('C链')
        algo = '∪'.join(algo_parts) if algo_parts else '—'
        morphev = f"{why_s} {rows[lo]['d']}→{rows[hi]['d']}"
    elif typ == '趋势':
        typ2, algo = '趋势', 'A链'
        numev = f"dev(Tq({p0:.2f})={round(tq(p0))}, t+1={hi-lo+1})={win(ev['A链'], ev['A链w'])}"
        morphev = f"{why} {'★确认' if tag(ev['A链w'])=='★' else '数字未确认'}"
    elif name == '外层':
        typ2, algo = '盘整', 'B链'
        if 'B链' in ev:
            numev = f"B链 {b_lbl[0]}=T{ev['_B端'][0]} {b_lbl[1]}=T{ev['_B端'][1]} dev={win(ev['B链'], ev['B链w'])}"
            sub = f" C链 dev({ev['_C端'][0]},相对T{ev['_C端'][1][1]})={ev['C链相对T']}{tag(ev['C链相对T'])}"
            if tag(ev['B链w']) == '★' and tag(ev['C链相对T']) == '★':
                algo = 'B链∩C链'
                numev += ' ∩' + sub
            else:
                numev += ' |' + sub
        else:
            numev = '无同型两点'
        morphev = f'组合层·端点成B链(成⇒盘整) · {cen_txt}'
    else:
        typ2, algo = '盘整', 'B链'
        if 'B链' in ev:
            numev = f"B链 {b_lbl[0]}=T{ev['_B端'][0]} {b_lbl[1]}=T{ev['_B端'][1]} dev={win(ev['B链'], ev['B链w'])}"
            sub = f" C链 dev({ev['_C端'][0]},相对T{ev['_C端'][1][1]})={ev['C链相对T']}{tag(ev['C链相对T'])}"
            if tag(ev['B链w']) == '★' and tag(ev['C链相对T']) == '★':
                algo = 'B链∩C链'
                numev += ' ∩' + sub
            else:
                numev += ' |' + sub
        else:
            numev = '无同型两点'
        morphev = f'{why} · {cen_txt}'

    TABLE.append((depth, name, ep, typ2, algo, numev, morphev))
    # 60分同质提示候选: 记录本层 B链/C链 的日线原始值与 ×4 粗粒化值
    HINT60.append({
        'name': name, 'ep': ep, 'typ': typ2, 'algo': algo,
        'B': (ev['B链'], ev['B链w'], _x4('B', None, ev['_B端'][0], ev['_B端'][1]))
             if 'B链' in ev else None,
        'C': (ev['C链相对T'], _x4('C', ev['_C端'][0], None, ev['_C端'][1][1]))
             if 'C链相对T' in ev else None,
    })
    if recurse and not single and depth < max_depth:
        for j, (a, b) in enumerate(zip(nodes, nodes[1:]), 1):
            if b[0] - a[0] >= MIN_SEG:
                emit(rows, O, a[0], b[0], f'{name}·起点{a[2]:.2f}', depth + 1, max_depth, segseq, recurse=False, bio=bio)


def print_table():
    hdr = ('层', '子结构', '端点(价·T)', '类型', '算法', '数字证据', '形态证据')
    w = [max(len(str(r[i])) for r in TABLE + [hdr]) for i in range(7)]
    print('\n【逐层标注表】')
    print(' | '.join(h.ljust(w[i]) for i, h in enumerate(hdr)))
    print('-+-'.join('-' * w[i] for i in range(7)))
    for r in TABLE:
        print(' | '.join(str(c).ljust(w[i]) for i, c in enumerate(r)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('code')
    ap.add_argument('--origin', type=int, default=None,
                    help='主原点 idx; 缺省=按 v7.92 起点池+双签自动选取(命中链起位)')
    ap.add_argument('--anchors', type=str, default=None)
    ap.add_argument('--depth', type=int, default=1)
    ap.add_argument('--no-hint60', dest='hint60', action='store_false', default=True,
                    help='关闭【60分同质提示】区块(关闭后输出与旧基线逐字节一致)')
    a = ap.parse_args()
    rows = load(a.code)
    N = len(rows)

    auto = a.origin is None
    hit = None
    pfb = None
    if auto:
        r = fml_chain(rows, verbose=False, mutex=False)   # 诊断侧放宽 d3/u3 互斥, 六链全部参与共振汇聚(选股公式保持互斥)
        scope = '当前窗口'
        if not r['hits']:
            # 用户裁定: 史高/次高/史低/次低是历史形成的结构点, "无命中"是假命题——
            # 它们的链在全历史上必然锁齐; 完成窗口只区分锁的是历史终点还是当前信号。
            # 故无当前命中时放宽完成窗口至全史, 做并行结构点链检(历史锁定=形态完美的事后验证)
            r2 = fml_chain(rows, verbose=False, mutex=False, WIN=N)
            if r2['hits']:
                r, scope = r2, '全历史'
        if r['hits']:
            hit = r['hits'][0]                     # 优先级 d1>d2>d3>u1>u2>u3
            a.origin = hit['起idx']
        elif r['pool']:
            # 形态>数字: 未命中≠选点缺口, 而是池点(形态起点)以来的走势数字未锁齐(未结束)。
            # 不用数字反推起点("最近池点"实测把主原点塌到近端低点, 002796→67.88 而非 99.88, 已废止);
            # 主原点维持史高兜底, 仅作结构分层基准; 池点作为形态起点候选原样列出
            a.origin = max(range(N), key=lambda i: rows[i]['h'])
            pfb = r['pool']
        else:
            a.origin = max(range(N), key=lambda i: rows[i]['h'])
    O = a.origin
    print('=' * 96)
    print(f'单票结构×数字诊断 · {a.code} · N={N} · 主原点 idx{O}={rows[O]["d"]} h={rows[O]["h"]:.2f}')
    if hit:
        print(f'  起点来源: v7.92 命中链 {hit["链"]} (终1 idx{hit["终1idx"]}={rows[hit["终1idx"]]["d"]}) · '
              f'命中集 {[(h["链"], h["起idx"]) for h in r["hits"]]} · 锁定范围={scope}')
    elif pfb:
        def _pp(h):
            i = h['起idx']
            px = rows[i]['h'] if h['链'].startswith('d') else rows[i]['l']
            return f"{h['链']} {px:.2f}@{rows[i]['d']}"
        print('  形态起点(池点候选): ' + ' · '.join(_pp(h) for h in pfb))
        print('  数字状态: v7.92 六链均未锁齐 ⇒ 池点以来的对应走势未结束(形态>数字, 起点不因数字不命中而改)')
        print(f'  主原点: 史高兜底 idx{O} (仅作结构分层基准)')
    else:
        print('  起点来源: 人工指定')
    # 共振检测: 多链终1 汇聚同一物理拐点(价0.4%容差) ⇒ 数字形态双重确认(单票诊断核心产出)
    if auto and len(r['hits']) >= 2:
        pts = []
        for h in r['hits']:
            i = h['终1idx']
            pts.append({'链': h['链'], '起': h['起idx'], 'idx': i, 'd': rows[i]['d'],
                        'px': rows[i]['l'] if h['链'].startswith('d') else rows[i]['h']})
        pts.sort(key=lambda x: x['idx'])
        groups = []
        for p in pts:
            for g in groups:
                if abs(p['px'] - g[0]['px']) / g[0]['px'] <= 0.004:
                    g.append(p); break
            else:
                groups.append([p])
        for g in groups:
            if len(g) >= 2:
                chains = ' + '.join(m['链'] for m in g)
                head = f"终点≈{g[0]['px']:.2f}@{g[0]['d']}(idx{g[0]['idx']}) ← {chains}"
                # 假共振降级(用户裁定): 独立起点须同时满足 间距≥20根 且 T1相对差≥10%;
                # 否则属同一结构区域重复计量(如 300573 d1/d2 双顶间距2根、T270/T268), 降为☆
                ind = []
                for m in sorted(g, key=lambda x: x['起']):
                    t1 = m['idx'] - m['起']
                    if all(abs(m['起'] - q[0]) >= 20 and abs(t1 - q[1]) / max(t1, q[1]) >= 0.10
                           for q in ind):
                        ind.append((m['起'], t1))
                if len(ind) >= 2:
                    print(f'  ★共振确认 {head} 多起点数字汇聚, 形态终点大概率成立')
                else:
                    print(f'  ☆同位多签 {head} 起点间距<20根或T差<10%, 同一结构区域重复计量, 弱确认')
    print('=' * 96)

    # 区间套汇聚: 多起点时间链(t1≥60, t2/t1≥1.3, dev(t1,t2±1)≤5)锁同一终点(±2根);
    # 独立起点(间距≥20根)≥2 ⇒ 汇聚。历史终点汇聚=形态完美事后验证; 锁当前=交易信号
    chains = nest_chains(rows, O, N - 1)
    conv = nest_converge(chains)
    if conv:
        print('\n【区间套汇聚】')
        for g in conv:
            e2 = g['E2']
            typ = g['chains'][0]['型']
            px = rows[e2]['l'] if typ == 'L' else rows[e2]['h']
            cur = '  ← 锁当前(交易信号)' if N - 1 - e2 <= 5 else ''
            print(f"  终点 {px:.2f}(T{e2 - O}){cur}")
            for c in sorted(g['chains'], key=lambda x: x['O']):
                l1, l2 = ('低1', '低2') if c['型'] == 'L' else ('高1', '高2')
                print(f"    ← 起点 {rows[c['O']]['d']}(T{c['O'] - O}) {l1}=T{c['t1']} {l2}=T{c['t2']} dev="
                      f"{c['dev']}★ 经 {rows[c['E1']]['d']}")

    # 同质转移多层区间套链 (t1→t2→t3→... 逐级同质共振, 价格逐级极端)
    mchains = nest_multi_chains(rows, O, N - 1)
    if mchains:
        print('\n【同质转移·多层区间套】')
        for mc in sorted(mchains, key=lambda x: (x['pts'][-1][0], -len(x['pts']))):
            O_j = mc['O']
            lbl = '低' if mc['型'] == 'L' else '高'
            chain_str = '→'.join(f"{lbl}{n}={p[1]}" for n, p in enumerate(mc['pts'], 1))
            dev_str = '/'.join(f"{d}★" for d in mc['devs'])
            end_idx = mc['pts'][-1][0]
            end_px = mc['pts'][-1][2]
            cur = '  ← 锁当前(交易信号)' if N - 1 - end_idx <= 5 else ''
            print(f"  起点 {rows[O_j]['d']}(T{O_j - O}) {chain_str} dev={dev_str}")
            print(f"    ⇒ 终点 {end_px:.2f}(T{end_idx - O}){cur}")

    bio = pens(rows)
    segr = seg_strict(bio)
    print(f'\n【形态分层 · 参考】笔端点 {len(bio)} · 严格线段 {len(segr)}')
    loc = [x for x in segr if x[0] >= O - 40]
    print('  严格线段(主原点后): ' + ' '.join(
        f"{rows[b]['d'][2:]}{'-' if t=='H' else '+'}{p:.2f}(T{b-O})" for b, t, p in loc[:14]))

    if a.anchors:
        anc = [int(x) for x in a.anchors.split(',')]
    else:
        # 走势分层: 主原点后的严格线段端点(标准线段即最小走势级别)
        piv = [x[0] for x in segr if O < x[0] < N - 1]
        tail = [] if (piv and N - 1 - piv[-1] <= 5) else [N - 1]   # 末根太近则并入末拐点
        anc = [O] + piv + tail

    print(f'\n【走势分层】本浪原点序列(严格线段): '
          f'{[(x, rows[x]["d"], round(x-O)) for x in anc]}')
    # 外层(组合层): 只看端点是否成 B链(成⇒盘整), 不递归
    emit(rows, O, anc[0], anc[-1], '外层', 0, 0, segr, recurse=False, bio=bio)
    # 各走势: 逐层递归下钻(走势层→子走势层)
    for k in range(len(anc) - 1):
        emit(rows, O, anc[k], anc[k + 1], f'走势{k+1}', 0, a.depth, segr, recurse=True, bio=bio)

    print_table()

    # ===== 数字方程汇聚检测 (L2/L3/L4) =====
    def _eq_fmt(e):
        """方程自明格式: B链两段时间(零T=计时零点); C链价格段锚点 + 时间段零点; A链价刻↔段长"""
        oT = e.origin - O
        if e.chain == 'A':
            p = f"{e.p_ref:.2f}" if e.p_ref is not None else '?'
            return f"[{e.seg_name}]A链 tq({p})={e.p_scale:.0f}↔t+1={e.t2} dev={e.dev}{e.tag}"
        if e.chain == 'B':
            l1, l2 = e.b_label()
            return f"[{e.seg_name}]B链 {l1}=T{e.t1}↔{l2}=T{e.t2}(零T{oT}) dev={e.dev}{e.tag}"
        e1T = e.e1 - O if e.e1 is not None else '?'
        p = f"{e.p_ref:.2f}" if e.p_ref is not None else '?'
        return f"[{e.seg_name}]C链 {e.p_scale:.0f}(锚{p}@T{e1T})↔T{e.t2}(零T{oT}) dev={e.dev}{e.tag}"
    conv = converge_equations(ALL_EQS, e2_tol=2, gap_min=20)
    if conv:
        print('\n【数字方程共振】')
        print('  {:<24} {:<5} {:<20} {}'.format('终点(价·T)', '级别', '汇聚类型', '联立方程'))
        for g in conv:
            if g['level'] == 'L1':
                continue   # 单链命中不单独列出
            e2_T = g['E2'] - O
            bar = rows[g['E2']]
            # 终点高低类型: 簇内任方程 origin_type 推 (起点低→终点H; 起点高→终点L)
            # 终点高低类型: 起点L→终点H(更高极端); 起点H→终点L(更低极端), 所有链(A/B/C)通用
            first_ot = next((e.origin_type for e in g['eqs'] if e.origin_type), None)
            if first_ot == 'L':
                price = f"{bar['h']:.2f}"   # 高点终点取最高价
            elif first_ot == 'H':
                price = f"{bar['l']:.2f}"   # 低点终点取最低价
            else:
                price = f"{bar['l']:.2f}/{bar['h']:.2f}"   # 兜底: 双价
            eqs_txt = '; '.join(_eq_fmt(e) for e in g['eqs'])
            print(f"  {price}(T{e2_T}){'':<4} {g['level']:<5} {g['reason']:<18} {eqs_txt}")

    # ===== 60分同质提示 (建议, 非结论) =====
    # 口径(用户裁定): 纯日线×4 粗粒化(1日线根=4根60分), 时间侧×4 / 价刻侧(th/tl/tq)不变,
    #   窗口=±1根60分(与 FML v7.92 定稿 dw1 单侧口径一致); 只摘 B/C链判定行 + 终点共振行
    if a.hint60:
        print('\n【60分同质提示 · 建议】')
        print('  口径: 日线×4 粗粒化(1日线根=4根60分); 时间侧×4, 价刻侧(th/tl/tq)不变; 窗口=±1根60分')
        print('  声明: 本区块为纯日线粗粒化建议, 非真60分结论; 真60分结构与端点位置会与此有别, 结论须以真60分为准。')

        def _x4e(e):
            """单条方程 → 60分粗粒化: 时间侧×4, 价刻侧不变; 返回 (严格dev, 窗口dev, 文本)"""
            if e.chain == 'B':
                a2, b2 = (e.t1 or 0) * 4, e.t2 * 4
                txt = f"B链 T{e.t1}×4={a2}↔T{e.t2}×4={b2}"
            else:
                a2, b2 = round(e.p_scale), e.t2 * 4
                txt = f"{e.chain}链 价刻{round(e.p_scale)}↔T{e.t2}×4={b2}"
            return dev_strict(a2, b2), dw1(a2, b2), txt

        # ---- (1) 各层 B链/C链 判定行: 日线值 → ×4 粗粒化值 ----
        rows60 = []
        for h in HINT60:
            b_txt = c_txt = None
            if h['B'] is not None:
                b, bw, (d4, dw4) = h['B']
                hom = '同质' if tag(dw4) == '★' else '分歧'
                b_txt = f"B链 {b}{tag(b)}(窗{bw}{tag(bw)}) → ×4 {d4}{tag(d4)}(窗{dw4}{tag(dw4)}) [{hom}]"
            if h['C'] is not None:
                c, (d4, dw4) = h['C']
                hom = '同质' if tag(dw4) == '★' else '分歧'
                c_txt = f"C链 {c}{tag(c)} → ×4 {d4}{tag(d4)}(窗{dw4}{tag(dw4)}) [{hom}]"
            if b_txt or c_txt:
                rows60.append((h['name'], h['ep'], b_txt, c_txt))
        if rows60:
            print('\n  ── (1) 各层 B链/C链 判定行 ──')
            for name, ep, b_txt, c_txt in rows60:
                print(f"  {name} {ep}")
                if b_txt:
                    print(f"      {b_txt}")
                if c_txt:
                    print(f"      {c_txt}")

        # ---- (2) 终点: 以 ×4 命中集重建簇 ----
        # 关键: 必须用 ALL_EQS 全量方程做 ×4 判定, 而非只取日线★方程 ——
        # 否则会漏掉「日线不命中、×4 后同质」的链(如 600733 的 C链 日线38✗→×4 4★/窗1★, 真60分 1★)
        x4hits, seen4 = [], set()
        for e in ALL_EQS:
            d4, dw4, _ = _x4e(e)
            if tag(dw4) != '★':
                continue
            k = (e.chain, e.origin, e.e1, e.e2)
            if k in seen4:
                continue
            seen4.add(k)
            x4hits.append((e, d4, dw4))
        clusters = []
        for e, d4, dw4 in sorted(x4hits, key=lambda x: x[0].e2):
            for c in clusters:
                if abs(e.e2 - c[0][0].e2) <= 2:
                    c.append((e, d4, dw4))
                    break
            else:
                clusters.append([(e, d4, dw4)])
        if clusters:
            print('\n  ── (2) 终点 (×4 粗粒化下仍锁定的终点) ──')
            for c in clusters:
                e0 = c[0][0]
                bar = rows[e0.e2]
                first_ot = next((x.origin_type for x in (y[0] for y in c) if x.origin_type), None)
                if first_ot == 'L':
                    price = f"{bar['h']:.2f}"
                elif first_ot == 'H':
                    price = f"{bar['l']:.2f}"
                else:
                    price = f"{bar['l']:.2f}/{bar['h']:.2f}"
                chs = {x[0].chain for x in c}
                strict_ok = any(tag(d) == '★' for _, d, _ in c)
                if 'B' in chs and 'C' in chs:
                    head = '同质·B∩C'
                else:
                    head = '同质·' + '∪'.join(f'{x}链' for x in sorted(chs))
                head += '（严格即中）' if strict_ok else '（压线: 靠 ±1根60分窗）'
                # 标注「日线未命中、靠 ×4 才同质」的方程数 —— 这类是最有价值的粗粒化提示
                up = sum(1 for x, _, _ in c if x.tag != '★')
                print(f"  {price}(T{e0.e2 - O}){'':<4} {len(c)}条 ×4锁定{'':<4} {head}"
                      + (f" · 其中{up}条日线未命中(×4后才同质)" if up else ''))
                for e, d4, dw4 in sorted(c, key=lambda x: x[1])[:3]:
                    mark = '↑' if e.tag != '★' else ' '
                    print(f"      {mark} {_eq_fmt(e)} → ×4 dev={d4}{tag(d4)}(窗{dw4}{tag(dw4)})")


if __name__ == '__main__':
    main()
