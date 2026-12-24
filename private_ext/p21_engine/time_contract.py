# -*- coding: utf-8 -*-
"""
结构时间契约层（P0 · 零侵入）

目的
----
形态层(chan_struct)的笔状态机是"全序列一次性回扫"产物：最终序列里的一个结构
端点，在它右侧的对侧结构形成之前都可能被"限制高低废弃回扫"改写或删除。
本模块**不改动任何形态判定逻辑**，只从"最终结构序列"反推每个结构对象的
最早不可推翻可知根，给回测/信号层提供无未来函数时间契约：

    anchor_idx      结构点发生根（极值所在K线）
    confirmed_idx   该点作为最终结构被确认的最早根（对侧结构形成根）
    available_idx   信号层可据以行动的最早根（P0 = confirmed_idx，无额外延迟）

铁律（test_time_contract.py 锁死）
----
1. anchor <= confirmed <= available <= as_of，越界即未来函数；
2. 已确认的笔/线段端点必有 confirmed_idx > anchor_idx（同根确认=偷看）；
3. 序列最后一个笔/线段端点没有对侧结构 ⇒ status='pending'（进行中，
   不得当作已确认结构依据）；
4. 中枢在第三段次级别走势结束时才成立 ⇒ confirm_idx = 第四端点根；
5. 任何信号 trigger_idx < 结构 available_idx ⇒ 契约违规。

待确认口径（P1 可收紧）
----
笔状态机内部存在缺口放宽/废弃回扫，confirmed_idx 取下一个最终笔端点根，
是"该点不可推翻"的保守正确上界：在此之前它确有可能被回扫；此后它进入
最终序列。P1 若把状态机改造成增量版，可把 confirmed 提前到真实分型确认根。
"""
from __future__ import annotations


# ---------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------
def _date(rows, idx):
    """安全取日期，越界返回 None。"""
    if idx is None:
        return None
    if 0 <= idx < len(rows):
        return rows[idx].get('d')
    return None


def _next_endpoint_confirmed(seq):
    """笔/线段端点序列 → {idx: confirmed_idx}。

    seq = [(idx, type, price), ...] 按 idx 升序、类型交替。
    点 i 被"不可推翻确认"需要下一个对侧端点形成 ⇒ confirmed = 下一点 idx；
    最后一个点没有对侧结构 ⇒ 不进映射（pending）。
    """
    confirmed = {}
    for cur, nxt in zip(seq, seq[1:]):
        confirmed[cur[0]] = nxt[0]
    return confirmed


# ---------------------------------------------------------------------
# 分层标注
# ---------------------------------------------------------------------
def annotate_pens(rows, bio):
    """笔端点时间契约。

    返回 [{idx,type,price,anchor_idx,confirmed_idx,available_idx,
           anchor_date,confirmed_date,status}]，按 idx 升序。
    """
    cmap = _next_endpoint_confirmed(bio)
    out = []
    n = len(rows) - 1
    for idx, typ, price in bio:
        c = cmap.get(idx)
        status = 'confirmed' if (c is not None and c <= n) else 'pending'
        out.append({
            'layer': 'pen', 'idx': idx, 'type': typ, 'price': price,
            'anchor_idx': idx, 'confirmed_idx': c,
            'available_idx': c if status == 'confirmed' else None,
            'anchor_date': _date(rows, idx),
            'confirmed_date': _date(rows, c),
            'status': status,
        })
    return out


def annotate_segments(rows, segs):
    """标准线段端点时间契约（特征序列分型需对侧线段确认）。"""
    cmap = _next_endpoint_confirmed(segs)
    out = []
    n = len(rows) - 1
    for idx, typ, price in segs:
        c = cmap.get(idx)
        status = 'confirmed' if (c is not None and c <= n) else 'pending'
        out.append({
            'layer': 'segment', 'idx': idx, 'type': typ, 'price': price,
            'anchor_idx': idx, 'confirmed_idx': c,
            'available_idx': c if status == 'confirmed' else None,
            'anchor_date': _date(rows, idx),
            'confirmed_date': _date(rows, c),
            'status': status,
        })
    return out


def annotate_centers(rows, segs, merged):
    """中枢时间契约。

    缠论：中枢由连续三段次级别走势重叠构成，第三段结束（第四端点）才成立。
    merged 中枢 dict 的 k/last 是相对 segs 的索引；形成根 = segs[k+3][0]。
    合并/延伸只在后续收窄区间，不改变"该价位中枢已存在"的最早可知根。

    返回 [{anchor_idx, confirmed_idx, available_idx, zd, zg, ext,
           anchor_date, confirmed_date, status}]
    """
    out = []
    n = len(rows) - 1
    for c in merged:
        k = c['k']
        anchor_idx = segs[k][0]
        if k + 3 < len(segs):
            conf = segs[k + 3][0]
        else:
            conf = None  # 段数不足三，中枢尚未严格成立
        status = 'confirmed' if (conf is not None and conf <= n) else 'pending'
        out.append({
            'layer': 'center', 'zd': c.get('zd'), 'zg': c.get('zg'),
            'ext': c.get('ext', 1),
            'seg_k': k, 'seg_last': c['last'],
            'anchor_idx': anchor_idx, 'confirmed_idx': conf,
            'available_idx': conf if status == 'confirmed' else None,
            'anchor_date': _date(rows, anchor_idx),
            'confirmed_date': _date(rows, conf),
            'status': status,
        })
    return out


# ---------------------------------------------------------------------
# 一次性构建整段契约
# ---------------------------------------------------------------------
def build_contract(rows, lo=0, hi=None, bio=None, info=None):
    """跑形态层并附加时间契约（形态判定结果原样透传，不做任何修改）。

    返回 dict：pens/segments/centers 为契约标注列表，point_available 为
    {idx: available_idx}（笔/线段已确认点的并集，供信号层查询）。
    """
    if hi is None:
        hi = len(rows) - 1
    import chan_struct as cs
    if bio is None:
        bio = cs.pens(rows)
    if info is None:
        info = cs.classify_segment(rows, lo, hi, bio)
    segs = info['节点']
    merged = info['中枢']

    pen_a = annotate_pens(rows, bio)
    seg_a = annotate_segments(rows, segs)
    cen_a = annotate_centers(rows, segs, merged)

    # 结构点可行动时间：笔/线段端点并集（同 idx 取更早可知根）
    point_available = {}
    for item in pen_a + seg_a:
        if item['available_idx'] is not None:
            i = item['idx']
            if i not in point_available or item['available_idx'] < point_available[i]:
                point_available[i] = item['available_idx']

    return {
        'as_of': len(rows) - 1,
        'lo': lo, 'hi': hi,
        'type': info.get('类型'), 'why': info.get('依据'),
        'pens': pen_a, 'segments': seg_a, 'centers': cen_a,
        'point_available': point_available,
        'raw': {'pens': bio, 'segs': segs, 'centers': merged},
    }


# ---------------------------------------------------------------------
# 契约校验
# ---------------------------------------------------------------------
class TimeContractError(AssertionError):
    """结构对象违反无未来函数时间契约。"""


def validate_objects(objs, as_of):
    """校验一批带 anchor_idx/confirmed_idx/available_idx 的结构对象。

    返回违规列表 [(obj, reason), ...]，空列表 = 全部合规。
    """
    violations = []
    for o in objs:
        a, c, v = o.get('anchor_idx'), o.get('confirmed_idx'), o.get('available_idx')
        if a is None or not (0 <= a <= as_of):
            violations.append((o, f"anchor_idx 越界: {a}"))
            continue
        if o.get('status') == 'pending':
            if c is not None and c <= as_of:
                violations.append((o, "pending 对象不应带有效 confirmed_idx"))
            if v is not None:
                violations.append((o, "pending 对象不应有 available_idx"))
            continue
        if c is None:
            violations.append((o, "confirmed 对象缺 confirmed_idx"))
            continue
        if not (a < c <= as_of):
            violations.append((o, f"需 a<c<=as_of: a={a} c={c} as_of={as_of}"))
        if v is not None and not (c <= v <= as_of):
            violations.append((o, f"需 c<=v<=as_of: c={c} v={v} as_of={as_of}"))
    return violations


def assert_contract(contract):
    """对 build_contract 结果做强断言，违例抛 TimeContractError。"""
    as_of = contract['as_of']
    objs = contract['pens'] + contract['segments'] + contract['centers']
    violations = validate_objects(objs, as_of)

    # 中枢额外检查：confirmed 必须严格晚于第三段起点锚
    for c in contract['centers']:
        if c['status'] == 'confirmed' and not (c['confirmed_idx'] > c['anchor_idx']):
            violations.append((c, "中枢确认根必须晚于进入段起点"))

    # point_available 一致性
    for i, v in contract['point_available'].items():
        if not (0 <= i < v <= as_of):
            violations.append(({'idx': i, 'v': v}, "point_available 映射越界或非右侧"))

    if violations:
        lines = [f"时间契约违规 {len(violations)} 处:"]
        for o, why in violations[:20]:
            lines.append(f"  [{o.get('layer')}] idx={o.get('idx')} {why}")
        raise TimeContractError("\n".join(lines))
    return True


def signal_earliest_idx(contract, point_idx):
    """结构点 point_idx 作为信号终点时，最早可行动根；未确认返回 None。"""
    return contract['point_available'].get(point_idx)


def assert_signals_not_early(contract, signals):
    """信号无未来函数：trigger_idx 不得早于其依据结构点的 available_idx。

    signals = [{'point_idx': int, 'trigger_idx': int}, ...]
    """
    violations = []
    for s in signals:
        pi, ti = s['point_idx'], s['trigger_idx']
        avail = contract['point_available'].get(pi)
        if avail is None:
            violations.append((s, f"结构点 {pi} 尚未确认(pending)，不可出信号"))
        elif ti < avail:
            violations.append((s, f"trigger={ti} 早于结构点 {pi} 可行动根 {avail}"))
        elif ti > contract['as_of']:
            violations.append((s, f"trigger={ti} 晚于 as_of={contract['as_of']}"))
    if violations:
        lines = [f"信号时间契约违规 {len(violations)} 处:"]
        for s, why in violations[:20]:
            lines.append(f"  {s} :: {why}")
        raise TimeContractError("\n".join(lines))
    return True
