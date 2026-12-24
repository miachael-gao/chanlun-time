# -*- coding: utf-8 -*-
"""v7.93 施工规则层（2026-11-04 用户裁定，一次改完再交复核）。

包含：
  1. 第 0 号规则在生产主链路的适配（起点 / 终1 / 终2 三处，level='bi'，无旁路）；
  2. 买卖点类型真判（一类 / 二类 / 三类 + none，不用默认值凑数）；
  3. 级别升级（rolling_centers 步进 2 + upgrade_check_series）；
  4. 完备性（仅 10 只有 60 分数据的票可算，其余 unknown，绝不默认 True）；
  5. 排序键（结构键字典序，数字一律不进入键）。
"""
from __future__ import annotations

import csv
import os
from typing import Any, Dict, List, Optional, Tuple

import endpoint_rules

ENGINE_VERSION = '7.93'

# 六类拒因（用户 2026-11-04 裁定）
C1 = '非笔端点'
C2 = '非已确认段端点'
C3 = '占位端点（分型未成立，缺右确认笔）'
C4 = '包含关系未完成（分型待定）'
C5 = '层级不符'
C6 = '特征序列有缺口需二次确认'
SIX = (C1, C2, C3, C4, C5, C6)


def _tag(reason: Optional[str]) -> str:
    if not reason:
        return C1
    if reason == endpoint_rules.REASON['inclusion']:
        return C4
    if reason == endpoint_rules.REASON['gap']:
        return C6
    if reason == endpoint_rules.REASON['level']:
        return C5
    if reason == endpoint_rules.REASON['head']:
        return C2
    if reason == endpoint_rules.REASON['not_bi']:
        return C1
    if reason == endpoint_rules.REASON['dir']:
        return C2
    if reason in (endpoint_rules.REASON['placeholder'], endpoint_rules.REASON['unsettled'],
                  endpoint_rules.REASON['nofx']):
        return C3
    return C1


def rule0_validate(rows: List[Dict[str, Any]], pens: List[Tuple[int, str, float]], last: int,
                   hit: Dict[str, Any], ctx: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """起点 / 终1 / 终2 三处同验（level='bi'，无旁路 flag）。

    want：跌链端底取 low、涨链端顶取 high（不复权）。
    ctx 可传入同一票的 legal_sets 结果（调用方按票算一次，避免每条重算）。
    """
    if ctx is None:
        ctx = endpoint_rules.legal_sets(pens)
    pmap = {int(p[0]): k for k, p in enumerate(pens)}
    up = bool(hit.get('up'))
    slots = []

    def one(role: str, pos: int, given: Optional[float], want: str) -> Dict[str, Any]:
        bar = last - int(pos)
        j = pmap.get(bar)
        c = endpoint_rules.classify(pens, j, 'bi', ctx, rows=rows)
        ps = None
        if j is not None and given is not None:
            ps = endpoint_rules.check_price_source(rows, bar, given, want)
        legal = bool(c['legal'])
        if legal and ps is not None and not ps['ok']:
            legal = False
            reason = endpoint_rules.REASON['price'] + '（给定价 %s / bar#%s 的 low=%s / high=%s）' % (
                given, bar, ps.get('bar_low'), ps.get('bar_high'))
            cls = '价格与端点bar不同源'
        elif legal:
            reason, cls = None, None
        else:
            reason, cls = c['reason'], _tag(c['reason'])
        ev = c.get('evidence') or {}
        return {
            'role': role, 'pos': pos, 'bar': bar, 'pen_index': j,
            'given': given, 'want': want,
            'bar_low': (ps or {}).get('bar_low'), 'bar_high': (ps or {}).get('bar_high'),
            'delta': (ps or {}).get('delta'),
            'legal': legal, 'reason': reason, 'class': cls,
            'n_elements': ev.get('n_elements'), 'missing': ev.get('missing'),
            'has_right_reverse_pen': ev.get('has_right_reverse_pen'),
            'elements': ev.get('elements'),
        }

    slots.append(one('起点', int(hit['pos']), hit.get('price'), 'low' if up else 'high'))
    slots.append(one('终1', int(hit['v1']), hit.get('end1_price'), 'high' if up else 'low'))
    slots.append(one('终2', int(hit['t2pos']), hit.get('end2_price'), 'high' if up else 'low'))
    ok = all(s['legal'] for s in slots)
    primary = next((s for s in slots if not s['legal']), None)
    return {'ok': ok, 'slots': slots,
            'primary_reason': (primary or {}).get('reason'),
            'primary_class': (primary or {}).get('class'),
            'primary_role': (primary or {}).get('role')}


# ---------------------------------------------------------------------------
# 买卖点类型真判（几何条件，不许默认一类）
# ---------------------------------------------------------------------------
def classify_buy_type(rows: List[Dict[str, Any]], hit: Dict[str, Any],
                      center: Optional[Dict[str, float]]) -> Dict[str, Any]:
    """一类 / 二类 / 三类买（卖）点的几何判定。

    用到：终1/终2 的端点价、中枢 [zd, zg]、终1→终2 区间内的极值 bar。
      跌链（up=False，买）：
        三买：终2 > zg，且 终1→终2 期间最高价 > zg（突破上沿后回踩不破上沿）；
        一买：终2 < 终1（创出该链新低）；
        二买：终2 >= 终1 且 zd <= 终2 <= zg（中枢内回调不破前低）。
      涨链（up=True，卖）镜像：三卖 / 一卖 / 二卖。
    三类不满足 → None（不凑数）。
    """
    if not center:
        return {'type': None, 'basis': '无中枢'}
    zd, zg = float(center['zd']), float(center['zg'])
    up = bool(hit.get('up'))
    e1 = hit.get('end1_price')
    e2 = hit.get('end2_price')
    if e1 is None or e2 is None:
        return {'type': None, 'basis': '端点价缺失'}
    last = len(rows) - 1
    b1, b2 = last - int(hit['v1']), last - int(hit['t2pos'])
    lo = min(b1, b2)
    hi = max(b1, b2)
    seg_h = max((rows[i]['h'] for i in range(lo, hi + 1)), default=None)
    seg_l = min((rows[i]['l'] for i in range(lo, hi + 1)), default=None)

    if not up:
        # 买点
        if e2 > zg and seg_h is not None and seg_h > zg:
            return {'type': '3', 'basis': '终2 %.2f > 中枢上沿 %.2f，且区间最高 %.2f > 上沿' % (e2, zg, seg_h)}
        if e2 < e1:
            return {'type': '1', 'basis': '终2 %.2f < 终1 %.2f（创新低）' % (e2, e1)}
        if e2 >= e1 and zd <= e2 <= zg:
            return {'type': '2', 'basis': '终2 %.2f 未破终1 %.2f，且在中枢 [%.2f,%.2f] 内' % (e2, e1, zd, zg)}
    else:
        # 卖点
        if e2 < zd and seg_l is not None and seg_l < zd:
            return {'type': '3', 'basis': '终2 %.2f < 中枢下沿 %.2f，且区间最低 %.2f < 下沿' % (e2, zd, seg_l)}
        if e2 > e1:
            return {'type': '1', 'basis': '终2 %.2f > 终1 %.2f（创新高）' % (e2, e1)}
        if e2 <= e1 and zd <= e2 <= zg:
            return {'type': '2', 'basis': '终2 %.2f 未破终1 %.2f，且在中枢 [%.2f,%.2f] 内' % (e2, e1, zd, zg)}
    return {'type': None, 'basis': '不满足三类几何条件'}


# ---------------------------------------------------------------------------
# 第 4 条：窗口步进 2 + kept[-1] 严格相邻
# ---------------------------------------------------------------------------
def rolling_centers(pens: List[Tuple[int, str, float]], lmin: int = 0) -> List[Dict[str, Any]]:
    """连续三段滚动中枢；2026-11-04 用户裁定：窗口步进改为 2。"""
    out = []
    n = len(pens)
    for s in range(0, n - 3, 2):
        e = pens[s:s + 4]
        seg = [e[1][0] - e[0][0], e[2][0] - e[1][0], e[3][0] - e[2][0]]
        lows = [p[2] for p in e if p[1] == 'L']
        highs = [p[2] for p in e if p[1] == 'H']
        zd, zg = max(lows), min(highs)
        out.append({
            'i0': s, 'i3': s + 3,
            'orient': 'down' if e[0][1] == 'L' else 'up',
            'seg': seg, 'zd': zd, 'zg': zg,
            'width': (zg - zd) if zg > zd else 0.0,
            'valid': bool(zg > zd), 'seg_ok': bool(all(x >= lmin for x in seg)),
            'points': [(p[0], p[1], p[2]) for p in e],
        })
    return out


def third_type(pens, cen):
    zd, zg = cen['zd'], cen['zg']
    for k in range(cen['i3'] + 1, len(pens) - 1):
        a, b = pens[k], pens[k + 1]
        lo, hi = min(a[2], b[2]), max(a[2], b[2])
        if hi < zd:
            return {'idx': k + 1, 'kind': 'sell3', 'price': b[2]}
        if lo > zg:
            return {'idx': k + 1, 'kind': 'buy3', 'price': b[2]}
    return None


def is_shared_endpoint(prev, cur):
    return cur['i0'] == prev['i3'] and bool(cur['valid']) and bool(cur['seg_ok'])


def _is_structural_shared(pens, old, new):
    if new['i0'] != old['i3']:
        return False
    tt = third_type(pens, old)
    return bool(tt) and new['i3'] >= tt['idx']


def dedup_centers(centers, pens=None):
    """kept[-1] 严格相邻（2026-11-04 用户裁定），不再用 seen_by_i3 回跳。"""
    kept, links = [], []
    for c in centers:
        if not (c['valid'] and c['seg_ok']):
            continue
        prev = kept[-1] if kept else None
        structural = prev is not None and (
            True if pens is None else _is_structural_shared(pens, prev, c))
        if structural and is_shared_endpoint(prev, c):
            kept.pop()
            links.append({'shared_endpoint': True, 'endpoint': c['i0'],
                          'old_i0': prev['i0'], 'new_i0': c['i0'], 'count': 1})
        kept.append(c)
    return kept, links


def upgrade_check(a, b, c):
    lo = max(a['zd'], b['zd'], c['zd'])
    hi = min(a['zg'], b['zg'], c['zg'])
    return {'lo': lo, 'hi': hi, 'upgraded': bool(hi > lo),
            'label': '升级' if hi > lo else '未升级'}


def upgrade_check_series(centers, pens=None):
    _kept, links = dedup_centers(centers, pens)
    trips = []
    for k in range(len(centers) - 2):
        a, b, c = centers[k], centers[k + 1], centers[k + 2]
        r = upgrade_check(a, b, c)
        r.update({'i0s': [a['i0'], b['i0'], c['i0']],
                  'shared_endpoint': bool(is_shared_endpoint(a, b) or is_shared_endpoint(b, c))})
        trips.append(r)
    return trips, links, len(links)


def level_of(pens, t2pen: int) -> Dict[str, Any]:
    """命中的级别升级事实：取覆盖终2 笔序号的那组三连；无覆盖 → unknown。"""
    if not pens:
        return {'value': None, 'basis': '无笔序列'}
    centers = rolling_centers(pens)
    trips, links, nlinks = upgrade_check_series(centers, pens)
    hit_tr = None
    for tr, base in zip(trips, centers):
        if base['i3'] >= t2pen and base['i0'] <= t2pen:
            hit_tr = tr
    if hit_tr is None and trips:
        cand = [tr for tr, base in zip(trips, centers) if base['i0'] <= t2pen]
        hit_tr = cand[-1] if cand else None
    if hit_tr is None:
        return {'value': None, 'basis': '终2 不在任何三连中枢内', 'n_centers': len(centers),
                'n_shared_links': nlinks}
    return {'value': bool(hit_tr['upgraded']),
            'basis': '三连 %s 交集 [%.2f, %.2f]' % (hit_tr['i0s'], hit_tr['lo'], hit_tr['hi']),
            'n_centers': len(centers), 'n_shared_links': nlinks}


# ---------------------------------------------------------------------------
# 完备性：只有 10 只有 60 分数据，其余 unknown（绝不默认 True）
# ---------------------------------------------------------------------------
_60M_PATHS = {
    '002365': r'2026-11-03\002365-60min\work\002365_60m_full.csv',
    '300036': r'2026-11-03\300036-60min\work\300036_60m_full.csv',
    '300075': r'2026-11-03\300075-60min\work\300075_60m_full.csv',
    '300102': r'2026-11-03\300102-60min\work\300102_60m_full.csv',
    '300573': r'2026-11-03\300573-60min\work\300573_60m_full.csv',
    '300690': r'2026-11-03\300690-60min\work\300690_60m_full.csv',
    '300775': r'2026-11-03\300775-60min\work\300775_60m_full.csv',
    '600733': r'2026-11-03\600733-60min\work\600733_60m_full.csv',
    '600111': r'2026-11-04\600111-60min-bchain\work\600111_60min.csv',
    '002855': r'2026-11-03\sz002855-60min\work\sz002855_60m_full.csv',
}
_60M_CACHE: Dict[str, Any] = {}
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_60m(code: str) -> Optional[Dict[str, Any]]:
    if code in _60M_CACHE:
        return _60M_CACHE[code]
    rel = _60M_PATHS.get(code)
    if not rel:
        _60M_CACHE[code] = None
        return None
    path = os.path.join(ROOT, rel)
    if not os.path.exists(path):
        _60M_CACHE[code] = None
        return None
    rows = []
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            d = r['datetime'].strip()
            rows.append({'d': d[:10], 'h': float(r['high']), 'l': float(r['low'])})
    try:
        from p21_engine.chan_struct import pens as _pens
        p = _pens(rows)
    except Exception:
        p = []
    # 60 分笔端点：按日期 → [(type, price)]
    by_date: Dict[str, List[Tuple[str, float]]] = {}
    for item in p:
        b = int(item[0])
        if 0 <= b < len(rows):
            by_date.setdefault(rows[b]['d'], []).append((item[1], float(item[2])))
    _60M_CACHE[code] = {'rows': rows, 'by_date': by_date, 'last_date': rows[-1]['d'] if rows else None,
                        'n_pens': len(p)}
    return _60M_CACHE[code]


def completeness(code: str, rows, hit, last: int) -> Dict[str, Any]:
    data = _load_60m(code)
    if data is None:
        return {'value': None, 'basis': '无 60 分数据（unknown）'}
    up = bool(hit.get('up'))
    checks = [
        ('起点', hit.get('price'), 'L' if up else 'H'),
        ('终1', hit.get('end1_price'), 'H' if up else 'L'),
        ('终2', hit.get('end2_price'), 'H' if up else 'L'),
    ]
    matched = 0
    detail = []
    for role, price, typ in checks:
        if price is None:
            detail.append({'role': role, 'matched': False})
            continue
        ok = False
        for d, lst in data['by_date'].items():
            for t, p2 in lst:
                if t == typ and abs(p2 - float(price)) / max(float(price), 1e-9) <= 0.005:
                    ok = True
                    break
            if ok:
                break
        matched += 1 if ok else 0
        detail.append({'role': role, 'matched': ok})
    return {'value': bool(matched == 3),
            'basis': '60 分笔端点三处命中 %d/3（容差 0.5%%）' % matched,
            'matched': matched, 'detail': detail, 'n_pens_60m': data['n_pens']}


# ---------------------------------------------------------------------------
# 排序键（尺子只量，不打分；数字不进键）
# ---------------------------------------------------------------------------
SORT_KEY_VERSION = '2026-11-04 排序键 v1（结构键字典序，v7.93 生产接入）'
KEY_ORDER = ('structure', 'buy_type', 'level', 'resonance', 'complete', 'stable')
KEY_LABEL = {
    'structure': '第1键 结构合法性',
    'buy_type': '第2键 买卖点类型（一类>二类>三类）',
    'level': '第3键 级别（已升级>未升级）',
    'resonance': '第4键 共振（同位多链>单链）',
    'complete': '第5键 完备性（True>False；unknown 不参与）',
    'stable': '第6键 稳定兜底（代码/日期，无数字指标）',
}
_BUY_RANK = {'1': 0, '2': 1, '3': 2}


def keys_of(item: Dict[str, Any]) -> Tuple:
    bt = _BUY_RANK.get(str(item.get('buy_type')), None) if item.get('buy_type') is not None else None
    lv = item.get('level_upgraded')
    lv = (0 if lv is True else 1) if lv is not None else None
    rs = item.get('resonance')
    rs = (0 if rs is True else 1) if rs is not None else None
    cp = item.get('complete')
    cp = (0 if cp is True else 1) if cp is not None else None
    return (0, bt, lv, rs, cp, (str(item.get('code', '')), str(item.get('date', ''))))


def _cmp_scalar(a, b):
    if a is None or b is None or a == b:
        return 0
    return -1 if a < b else 1


def compare(a, b) -> Tuple[int, Optional[int], str]:
    ka, kb = keys_of(a), keys_of(b)
    for idx, name in enumerate(KEY_ORDER):
        if name == 'stable':
            c = _cmp_scalar(ka[idx], kb[idx])
        else:
            c = _cmp_scalar(ka[idx], kb[idx])
        if c:
            return c, idx, KEY_LABEL[name]
    return 0, None, '六键全平'


def rank_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按六档键排序并写入 seq_no / order_basis / order_key_idx；seq_no 不代表强弱。

    order_key_idx = 本条首次与后续分出胜负的键序号（1..6；None=六键全平），
    用于验收统计「各档分出胜负的次数分布」。
    """
    import functools
    arr = sorted(items, key=functools.cmp_to_key(lambda x, y: compare(x, y)[0]))
    out = []
    for i, it in enumerate(arr):
        basis = None
        idx_out: Optional[int] = None
        for j in range(i + 1, len(arr)):
            c, idx, label = compare(it, arr[j])
            if c:
                basis = label
                idx_out = None if idx is None else idx + 1
                break
        if basis is None:
            basis = '与后续同键'
        rec = dict(it)
        rec['seq_no'] = i + 1
        rec['order_basis'] = basis
        rec['order_key_idx'] = idx_out
        rec['sort_keys'] = keys_of(it)
        out.append(rec)
    return out
