# -*- coding: utf-8 -*-
"""
买卖点标签层（P1 · 零侵入 · 施工单 v2 定稿）

第一硬约束(违反即整体不合格): 结构优先 · 数字共振≠买卖点 · 形态边先行
  1. buy/sell 成立与否 100% 由形态三件套决定: 走势类型 + 中枢边界(zg/zd)
     + 离开段背驰。
  2. 数字共振(L3-BC/L4) 只能出现在 definition_mode/证据字段, 不得进入任何
     成立判定。P1 不接 diag_stock(接线=P1.5), 无数字签来源, 故
     definition_mode 恒 'structure_proxy'(缺数字) / 'proxy_research'(缺低级别);
     'strict_chanlun' 待 P1.5 接线后才可达。
  3. 严禁「共振终点 → 直接 buy1」数字先行写法。
  4. 形态边不成立时, 即使终点有满分共振签, signal_class 必须为 'none'。
     实现: 每个已确认离开段事件极值端点 / 回抽段端点都是候选点, 全部出
     标签行——成立为 buy1/sell1/buy3/sell3, 不成立为 'none'(原因写入
     divergence_type 或 next_observation)。
  5. P1 买卖点判定禁止依赖主原点(主原点是 T 计数坐标, 由 v7.92 数字命中
     链选定, 不得参与任何 signal_class 成立判定)。本模块不收 origin 参数,
     时间契约 build_contract(rows) 以 0..N-1 全序列构建。

判定口径(施工单定稿, 不可再议):
  buy1 ① 走势类型=趋势(向下) 或 盘整(下跌结尾); ② 末段=离开段且背驰
         (力度 <1% 视为无背驰→不成立, 1-3% 弱, >3% 强); ③ 终点为已确认
         笔/线段端点。(无数字项)
  buy2 ① 已有 buy1; ② buy1 后「上一笔+回抽下一笔」; ③ 回抽最低价 >
         buy1 低点(极限价); ④ 确认根=回抽笔对侧端点确认根
  buy3 ① 向上离开中枢; ② 回抽最低价 > zg(极限价, 禁收盘价); ③ 确认根=
         回抽笔对侧端点确认根
  sell1/2/3 完全镜像(极限价取最高价, 边界用 zd)

时间口径:
  available_idx = confirmed_idx + 1 (执行+1根); trigger_idx < available_idx
  视为偷看抛 TimeContractError; available_idx > N-1 的标签不输出
  (末端 pending 不得出标签, 连 'none' 也不出)。

失效(invalidation): 一律极限价触发, 只能在 available_idx 之后的根触发,
  记录触发根(triggered_idx/triggered_date, 未触发=None)。'none' 行无失效
  概念, invalidation=None。

P1.6 中枢结束判定(用户 2026-10-21 裁定, 取代 P1.5 的时间阈值/上界剪枝):
  「走势离开段完美, 中枢就结束了」——
    中枢结束点 = 首个「端点离开 [ZD,ZG]」且该离开段日线形态完整(内部至少
    含一个笔中枢)的位置 = 离开段起点根。中枢结束前不开事件窗口。
  形态优先: 日线上不完美(单段, 无内部中枢) ⇒ 本层不判中枢生死, mode='unfinished',
    不出任何事件, 把「去小级别找完美」留给用户。
  用语约定(用户 2026-10-21): 结构分解统一称 a段 / B中枢 / c段, 工程用语一律
    用「段」, 不得再用「腿」。
  A(数字完美) 与 60分×4 粗粒化只作提示字段, 不参与本判定。

P1.5 增补(不扩 23 列, 仅扩展字段):
  A. 中枢年龄披露: center_start_date(中枢本体起点, k==0 取 segs[k], 否则
     segs[k+1]) / center_end_date(中枢结束根 = 离开段起点) /
     center_age_bars(事件起点根 − 中枢结束根, 恒 >= 0; 首个事件 = 离开段长度)
     / center_episode_no(该中枢第几次离开事件, 1 起) / center_end_mode.
  B. 事件窗口结构性收口: 中枢已结束(shape)才开窗, 窗口止于下一个
     「k > 结束段」的中枢的 k; 未结束的中枢不出任何事件(不用时间阈值)。
  C. same_anchor_group: 同 anchor 跨类去重后仍保留多行的分组标识
     (单行=None), 便于上层按组消费。

P2 strict_chanlun 接线(用户 2026-10-21 签发):
  输入契约: label_segments(..., numeric_signs={idx: {'level': 'L4',
            'evidence': [{chain, origin, origin_morph, e1, dev, tier, seg_name}]}})
  三条硬性前置(缺一不可):
    1. 判定流程算完才读数字: _base 收到 signal_class 后才读 numeric_signs,
       数字只写字段, 不改 signal_class / 失效价 / compared_move;
    2. 等价性: numeric_signs 传 None / {} / 满分 / 随机 时, signal_class、
       失效价、compared_move_a/b 必须逐字节相同(测试锁定);
    3. 反向门: 结构不成立(signal_class='none')时数字再满 ⇒ 仍 'none'。
  审计门(audit_numeric, 只剔除不重判, 用户裁定):
    - B 链 缺锚点 e1                → 整条剔除, 不占席位
    - 明确不匹配(A↔非趋势 / B,C↔非盘整) → 整条剔除, 不占席位
    - origin_morph is None(未判型/日线单段) → 占席位, 但不置 valid(P2.1 裁定)
    - valid 仅用于披露 numeric_evidence[].valid, 不参与档位与盖章
    - 档位 tier 按【占据席位】的证据重算, 顺序 L4→L3-BC→L2→L3→L1;
      L1(单起点命中)同样算命中(用户 P2.1 更正: 所有走势都是单起点命中的组合)
    原簇级别另存 numeric_level_cluster 供披露。
  盖章: signal_class != 'none' 且档位非 None(即至少有一条证据占席位)
    ⇒ definition_mode='strict_chanlun'(仅从 structure_proxy 升级)。
    数字签名域: 单起点 {A, B, C, B+C}; 跨起点 A 与 B/C 并存合法, 证据按
    起点分别列示, 不融合成 'A+C' 这种单起点签名。

零侵入: 不改 chan_struct/num_evid/nest_detect/diag_stock/time_contract 任何字节。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import chan_struct as cs
from time_contract import (TimeContractError, assert_contract,
                           build_contract)

SPEC_COLUMNS = [
    'code', 'trade_date', 'available_date', 'exec_date',
    'trade_level', 'confirm_level', 'trigger_level',
    'definition_mode', 'structure_completeness', 'approximation_loss',
    'current_state', 'center_id', 'zg', 'zd', 'gg', 'dd',
    'signal_class', 'compared_move_a', 'compared_move_b', 'divergence_type',
    'lower_level_trigger', 'invalidation', 'next_observation',
]


# ---------------------------------------------------------------------
# P2 数字证据审计门(只剔除不重判)
# ---------------------------------------------------------------------
def audit_numeric(numeric_signs, idx):
    """审计 idx 处的数字证据, 返回 (raw, valid, seat, level)。

    raw  = 该点全部原始证据(含被剔除项, 只作披露字段);
    valid= 形态-链型明确匹配的证据(A↔趋势, B/C↔盘整, B需锚点)。
           仅用于披露 numeric_evidence[].valid, 不参与档位与盖章;
    seat = 占据汇聚席位的证据 = valid ∪ 未判型(origin_morph is None)。
           未判型只占席位、不置 valid; 明确不匹配 / B 缺锚点则整条剔除、不占席位;
    level= 按 seat 重算的档位('L1'/'L2'/'L3'/'L3-BC'/'L4'/None)。
    只做形态-链型一致性剔除, 不重判形态、不改任何判定结果。
    """
    slot = (numeric_signs or {}).get(idx) or {}
    raw = [dict(it, valid=False, seat=False)
           for it in (slot.get('evidence') or [])]
    valid, seat = [], []
    for it in raw:
        chain = it.get('chain')
        om = it.get('origin_morph')
        if chain == 'B' and it.get('e1') is None:   # B 缺锚点: 整条剔除
            continue
        if om is None:                              # 未判型: 占席位, 不置 valid
            it['seat'] = True
            seat.append(it)
            continue
        if chain == 'A' and om != '趋势':
            continue
        if chain in ('B', 'C') and om != '盘整':
            continue
        it['valid'] = True
        it['seat'] = True
        valid.append(it)
        seat.append(it)
    return raw, valid, seat, _level_from(seat)


def _level_from(seat, gap_min=20):
    """按【占据席位】的证据重算汇聚级别(与 converge_equations 同口径)。

    档位顺序 L4 → L3-BC → L2 → L3 → L1 不变; 未判型证据占席位(用户 P2.1 裁定),
    故只有连席位都不足的孤立证据才落到 'L1'; L1(单起点命中)同样算命中,
    盖章只看档位是否为 None(用户 P2.1 更正: 所有走势都是单起点命中的组合)。
    """
    if not seat:
        return None
    chains = {x['chain'] for x in seat}
    origins = sorted({x['origin'] for x in seat})
    multi_origin = len(origins) >= 2 and origins[-1] - origins[0] >= gap_min
    oe = {}
    for x in seat:
        if x.get('e1') is not None:
            oe.setdefault((x['origin'], x['chain']), set()).add(x['e1'])
    multi_anchor = any(len(v) >= 2 for v in oe.values())
    has_a, has_b, has_c = 'A' in chains, 'B' in chains, 'C' in chains
    if has_a and (has_b or has_c):
        return 'L4'
    if has_b and has_c:
        return 'L3-BC'
    if multi_origin:
        return 'L2'
    if multi_anchor:
        return 'L3'
    return 'L1'


# ---------------------------------------------------------------------
# 力度 / 背驰分档
# ---------------------------------------------------------------------
def _force(p0, p1):
    """段力度 = |ΔP|/P0 百分比"""
    return abs(p1 - p0) / p0 * 100.0


def _grade(div_pct):
    """背驰分档(用户定稿): ≤1% 等价无背驰; 1~3% 弱; >3% 强"""
    if div_pct <= 1.0:
        return '等价'
    if div_pct <= 3.0:
        return '弱'
    return '强'


# ---------------------------------------------------------------------
# 中枢离开段事件扫描(纯形态)
# ---------------------------------------------------------------------
def _enter_seg(segs, k, j, dire, zd, zg):
    """离开段起点 segs[j] 的对比进入段: j 之前最近同向且自中枢外而来的线段。

    dire='down': H 端 > ZG 的跌段(自上方跌入); 'up': L 端 < ZD 的涨段。
    回退: 入中枢段 segs[k-1]→segs[k](若同向)。返回 (i0,i1,p0,p1) | None。
    """
    if k > 0:
        for i in range(j - 1, k - 2, -1):
            a, b = segs[i], segs[i + 1]
            if dire == 'down' and a[1] == 'H' and b[1] == 'L' and a[2] > zg:
                return (a[0], b[0], a[2], b[2])
            if dire == 'up' and a[1] == 'L' and b[1] == 'H' and a[2] < zd:
                return (a[0], b[0], a[2], b[2])
        a, b = segs[k - 1], segs[k]
        if dire == 'down' and b[2] < a[2]:
            return (a[0], b[0], a[2], b[2])
        if dire == 'up' and b[2] > a[2]:
            return (a[0], b[0], a[2], b[2])
    return None


def _pen_tuple(x):
    """笔端点 dict 或 tuple → (idx, type, price) 三元组(适配两种来源)。"""
    if isinstance(x, dict):
        return (x['idx'], x['type'], x['price'])
    return (x[0], x[1], x[2])


def _leave_complete(bio, a0, b0):
    """离开段区间 [a0, b0] 的笔是否构成至少一个日线中枢(P1.7 正确判据)。

    True  → 形态完整, mode='shape'       (中枢结束)
    False → 日线单段, mode='unfinished'  (留给用户小级别找)
    判据 = 笔中枢存在性扫描: 区间内笔端点<4 或 cen_shared 为空 ⇒ 无中枢。
    不用 classify_segment('类型') 因为它只返回 '趋势'/'盘整', 无法区分离开段完整性。
    bio 可能是 build_contract 的 tuple 列表 或 annotate_pens 的 dict 列表,
    _pen_tuple 统一成 (idx, type, price) 三元组再判。
    """
    pn = [_pen_tuple(x) for x in bio
          if a0 <= _pen_tuple(x)[0] <= b0]
    if len(pn) < 4:
        return False
    return bool(cs.merge_centers(cs.cen_shared(pn)))


def _center_end(rows, segs, bio, c):
    """中枢结束点(用户 2026-10-21 裁定: 走势离开段「完美」, 中枢就结束)。

    扫描首个「端点离开 [ZD,ZG]」的位置 j(端点口径, 与 scan_episodes 的
    in_zone 判定同口径); 再看该离开段 j→j+1 的日线形态:
      _leave_complete=True (区间内笔构成至少一个日线中枢) → 中枢结束于 j, mode='shape'
      _leave_complete=False (日线单段, 无内部中枢)       → 不结束, mode='unfinished'
        日线的粗糙结论不作中枢生死依据, 留给用户去小级别找完美;
        A(数字完美) 与 60分×4 粗粒化只作提示, 不参与本判定。
    全程未出现离开端点 → mode='extending'(中枢仍在延伸 / 数据末端)。
    返回 (end_seg, mode)。编排层/用例可注入 c['end']/c['end_mode'] 覆盖。
    """
    if 'end' in c:
        return c['end'], c.get('end_mode', 'shape')
    k, zd, zg = c['k'], c['zd'], c['zg']
    for j in range(k + 2, len(segs) - 1):
        p = segs[j + 1][2]
        if zd <= p <= zg:
            continue                              # 仍在区间内 → 中枢延伸
        a, b = segs[j], segs[j + 1]
        if _leave_complete(bio, a[0], b[0]):
            return j, 'shape'
        return j, 'unfinished'
    return c['last'], 'extending'


def scan_episodes(segs, centers, rows=None, bio=None, synthetic=False):
    """每个中枢结束后的离开段事件序列(离开=首出[ZD,ZG], 结束=回区或穿越)。

    事件窗口(P1.6 结构性收口, 用户裁定「离开段完美=中枢结束」):
      中枢结束(mode='shape') → 窗口 [结束段+1, 下一个 k>结束段 的中枢的 k)
      中枢未结束(其余 mode)  → 窗口为空, 不出任何事件
    早先 P1.5 只做上界(止于相邻下一中枢 k), 下界仍从 k+2 起 —— 结果是在
    「中枢尚未走完」时就开窗, center_age_bars 大面积为负, 且伪事件占住
    窗口把真正的离开段挡在门外。本版按中枢结束点开窗。

    rows/bio 未覆盖全段(合成用例)时退回旧行为(窗口 k+2 起, 上界相邻下一
    中枢 k), 供构造用例使用。

    返回 [{center_idx, zd, zg, dir, start(离开段起点seg序号),
           start_idx(首个离开中枢的端点根), end_idx(中枢结束根),
           end_mode, episode_no, extreme((idx,type,price)), returned(bool),
           enter((i0,i1,p0,p1)|None), third((idx,type,price)|None),
           third_seg((h_idx,l_idx)|None)}]
    """
    natural = bool(rows) and bio is not None and not synthetic
    ends = ([_center_end(rows, segs, bio, c) for c in centers] if natural
            else [(c.get('end', c['last']), c.get('end_mode', 'unknown'))
                  for c in centers])
    episodes = []
    for ci, c in enumerate(centers):
        k, zd, zg = c['k'], c['zd'], c['zg']
        end_seg, end_mode = ends[ci]
        in_zone = True
        start = dire = extreme = third = third_seg = None
        ep = None
        ep_no = 0

        def settle(returned):
            nonlocal ep_no
            ep_no += 1
            ep['returned'] = returned
            ep['extreme'] = extreme
            ep['third'] = third
            ep['third_seg'] = third_seg
            ep['episode_no'] = ep_no
            ep['end_idx'] = segs[end_seg][0]
            ep['end_mode'] = end_mode
            # 事件起点 = 首个离开中枢的端点根(紧邻中枢结束时为中枢结束根)
            ep['start_idx'] = segs[ep['start'] + 1][0]
            episodes.append(ep)

        if natural:
            if end_mode != 'shape':
                lo, hi = 1, 0                      # 中枢未结束 ⇒ 窗口为空
            else:
                lo, hi = end_seg + 1, len(segs) - 1
                for cj in range(ci + 1, len(centers)):
                    if centers[cj]['k'] > end_seg:  # 下一个接替它的中枢
                        hi = centers[cj]['k']
                        break
        else:
            lo = k + 2                             # 合成用例: 旧行为
            hi = (centers[ci + 1]['k'] if ci + 1 < len(centers)
                  else len(segs) - 1)
        for j in range(lo, min(hi, len(segs) - 1)):
            pt = segs[j + 1]
            p, t = pt[2], pt[1]
            if in_zone:
                if p > zg or p < zd:
                    in_zone = False
                    start, extreme, third, third_seg = j, pt, None, None
                    dire = 'up' if p > zg else 'down'
                    ep = {'center_idx': ci, 'zd': zd, 'zg': zg, 'dir': dire,
                          'start': start,
                          'enter': _enter_seg(segs, k, start, dire, zd, zg)}
            else:
                if zd <= p <= zg:
                    settle(True)
                    in_zone = True
                    ep = None
                    continue
                if dire == 'up':
                    if t == 'H' and p > extreme[2]:
                        extreme = pt
                    elif t == 'L':
                        if third is None and third_seg is None:
                            third_seg = (segs[j][0], pt[0])   # 回抽段(H→L)
                        if p >= zg and third is None:
                            third = pt
                        elif p < zd:      # 穿越中枢
                            settle(True)
                            in_zone = True
                            ep = None
                else:
                    if t == 'L' and p < extreme[2]:
                        extreme = pt
                    elif t == 'H':
                        if third is None and third_seg is None:
                            third_seg = (segs[j][0], pt[0])   # 反弹段(L→H)
                        if p <= zd and third is None:
                            third = pt
                        elif p > zg:      # 穿越中枢
                            settle(True)
                            in_zone = True
                            ep = None
        if ep is not None:
            settle(False)
    return episodes


def _seg_min_low(rows, i0, i1):
    """段内最低价(极限价口径): rows[i0..i1] 的 min(l)"""
    return min(rows[x]['l'] for x in range(i0, i1 + 1))


def _seg_max_high(rows, i0, i1):
    """段内最高价(极限价口径): rows[i0..i1] 的 max(h)"""
    return max(rows[x]['h'] for x in range(i0, i1 + 1))


def _center_span(segs, c, end_seg=None):
    """中枢本体起止根(P1.5-A): 起点 k==0 取 segs[k], 否则 segs[k+1];
    终点取中枢结束段(缺省退回延伸终点 last)"""
    k = c['k']
    s0 = segs[k][0] if k == 0 else segs[k + 1][0]
    e = c['last'] if end_seg is None else end_seg
    return s0, segs[e][0]


# ---------------------------------------------------------------------
# 标签构建
# ---------------------------------------------------------------------
def _trend_divergence_type(centers, ep, segs=None, rows=None):
    """趋势背驰 vs 盘整背驰（2026-12-27 用户选 A：与 chan_struct.classify 同口径）:

    截至当前离开中枢 ci 的严格中枢序列，相邻每对都满足缠中说禅中心定理二：
      后GG < 前DD → 下跌延续；后DD > 前GG → 上涨延续；
    且所有相邻对同向 → 趋势背驰；中枢数 < 2、任一相邻对形成高级别中枢 → 盘整背驰。
    """
    ci = ep['center_idx']
    seq = centers[:ci + 1]
    if len(seq) < 2:
        return '盘整背驰'
    dirs = []
    for a, b in zip(seq, seq[1:]):
        if float(b['gg']) < float(a['dd']):
            dirs.append(-1)
        elif float(b['dd']) > float(a['gg']):
            dirs.append(1)
        else:
            return '盘整背驰'
    if not dirs or len(set(dirs)) != 1:
        return '盘整背驰'
    return '趋势背驰'


class _Labeler:
    """label_segments 的工作上下文(收集标签 + 统一出厂口径)"""

    def __init__(self, rows, code, contract, lower_center, trigger_mode,
                 numeric_signs=None):
        self.rows = rows
        self.code = code
        self.contract = contract
        self.N = len(rows)
        self.lower_center = lower_center
        self.trigger_mode = trigger_mode
        self.numeric_signs = numeric_signs
        self.labels = []
        self._fallback_proxy = False   # reclaim_lower_center 缺低级别回落

    # ---------------- 出厂 ----------------
    def _available(self, idx):
        """confirmed+1; 未确认返回 None"""
        c = self.contract['point_available'].get(idx)
        return None if c is None else c + 1

    def _trigger_level(self):
        if self.trigger_mode == 'reclaim_lower_center' and self.lower_center is None:
            self._fallback_proxy = True
            return 'next_bar'
        return self.trigger_mode

    def _base(self, idx, price, typ, signal_class, current_state,
              center, zg, zd, gg, dd, compared_a, compared_b, div_type,
              invalidation, next_obs, meta=None):
        avail = self._available(idx)
        if avail is None or avail > self.N - 1:
            return None                      # 未确认/执行根越界 → 不出标签
        meta = meta or {}
        trig = self._trigger_level()
        approx = ['确认级别近似(confirm_level=None)']
        if self.trigger_mode == 'reclaim_lower_center' and self.lower_center is None:
            approx.append('低级别缺失')
        if trig == 'reclaim_lower_center':
            definition = 'proxy_research'
        elif '低级别缺失' in approx:
            definition = 'proxy_research'
        else:
            definition = 'structure_proxy'   # P1 无数字签
        low_trig = None
        if trig == 'reclaim_lower_center':
            low_trig = {'zg': self.lower_center.get('zg'),
                        'zd': self.lower_center.get('zd')}
        # P2: 判定已由调用方算完(信号类别/失效价/对比段全部就绪), 此处才读数字;
        # 数字只写字段与 definition_mode, 不参与任何成立判定(第1/3条硬性前置)
        raw_nu, valid_nu, seat_nu, nu_level = audit_numeric(
            self.numeric_signs, idx)
        nu_cluster = ((self.numeric_signs or {}).get(idx) or {}).get('level')
        # P2.1: 盖章只看档位(未判型占席位; L1 单起点命中同样算命中), valid 仅作披露
        num_hit = (signal_class != 'none' and nu_level is not None)
        if num_hit and definition == 'structure_proxy':
            definition = 'strict_chanlun'     # 形态成立 且 数字命中
        completeness = (f"笔✓/严格线段✓/中枢{'✓' if center is not None else '✗'}"
                        f"/数字签{'✓' if num_hit else '✗'}"
                        f"/低级别{'✓' if self.lower_center else '✗'}")
        lab = {
            'code': self.code,
            'trade_date': self.rows[idx]['d'],
            'available_date': self.rows[avail]['d'],
            'exec_date': self.rows[avail]['d'],
            'trade_level': '1d',
            'confirm_level': None,
            'trigger_level': trig,
            'definition_mode': definition,
            'structure_completeness': completeness,
            'approximation_loss': approx,
            'current_state': current_state,
            'center_id': center,
            'zg': zg, 'zd': zd, 'gg': gg, 'dd': dd,
            'signal_class': signal_class,
            'compared_move_a': compared_a,
            'compared_move_b': compared_b,
            'divergence_type': div_type,
            'lower_level_trigger': low_trig,
            'invalidation': invalidation,
            'next_observation': next_obs,
            # P1.5 扩展列(不占 23 列): 中枢年龄披露 + 同 anchor 分组
            'center_start_date': meta.get('center_start_date'),
            'center_end_date': meta.get('center_end_date'),
            'center_age_bars': meta.get('center_age_bars'),
            'center_episode_no': meta.get('center_episode_no'),
            'center_end_mode': meta.get('center_end_mode'),
            'same_anchor_group': None,     # 去重后统一标注
            # P2 数字证据扩展字段(不占 23 列; 只披露不改判定)
            'numeric_level': nu_level,
            'numeric_level_cluster': nu_cluster,
            'numeric_origins': sorted({x['origin'] for x in seat_nu}),
            'numeric_evidence': raw_nu,
            # 工程字段(验收门4锚点核对用, 不在23列内)
            'idx': idx, 'price': price, 'type': typ,
            'available_idx': avail,
        }
        self.labels.append(lab)
        return lab

    # ---------------- 失效扫描(极限价, 仅 available 之后) ----------------
    def _invalidate_scan(self, lab):
        inv = lab['invalidation']
        if lab['signal_class'] == 'none' or inv is None:
            return                          # 'none' 行无失效概念
        side = 'buy' if lab['signal_class'].startswith('buy') else 'sell'
        price = inv['price']
        trig_idx = trig_date = None
        for j in range(lab['available_idx'] + 1, self.N):
            hit = (self.rows[j]['l'] <= price if side == 'buy'
                   else self.rows[j]['h'] >= price)
            if hit:
                trig_idx, trig_date = j, self.rows[j]['d']
                break
        lab['invalidation']['triggered_idx'] = trig_idx
        lab['invalidation']['triggered_date'] = trig_date


# ---------------------------------------------------------------------
# 同 anchor 去重(多中枢视角): 同一结构点可能被多个中枢的离开段事件命中
# ---------------------------------------------------------------------
def _dedupe(labels):
    """规则(如实披露):
      ① 同 anchor 存在成立行 → 丢弃全部 'none' 行;
      ② 同 anchor 同类 buy1/sell1 多行 → 保留背驰差最大者(最强证据);
      ③ 同 anchor 同类 buy2/sell2/buy3/sell3 多行 → 保留首行(中枢序号最小);
      ④ 全为 'none' → 按原因优先级保留一行: 无背驰 > 未创新极值 > 背驰不可证
         (有力度数据的实质判定优先于进入段缺失的视角缺失)。"""
    prio = ('无背驰', '离开段未创新极值', '背驰不可证')
    by_anchor = {}
    for lab in labels:
        by_anchor.setdefault(lab['idx'], []).append(lab)
    out = []
    for idx, grp in by_anchor.items():
        hits = [x for x in grp if x['signal_class'] != 'none']
        if hits:
            best = {}
            for x in hits:
                sc = x['signal_class']
                if sc in ('buy1', 'sell1') and '差' in (x['divergence_type'] or ''):
                    div = float(x['divergence_type'].split('差')[1].rstrip('%)'))
                    if sc not in best or div > best[sc][0]:
                        best[sc] = (div, x)
                else:
                    best.setdefault(sc, (0.0, x))
            out.extend(v[1] for v in best.values())
        else:
            grp.sort(key=lambda x: next(
                (i for i, p in enumerate(prio)
                 if (x['divergence_type'] or '').startswith(p)), 9))
            out.append(grp[0])
    return out


def _mark_groups(labels, code):
    """P1.5-C 同 anchor 分组: 去重后同一 anchor 仍保留多行 → 统一分组标识,
    单行=None。便于上层按组消费(同一结构点的跨类标签不重复计数)。"""
    by = {}
    for lab in labels:
        by.setdefault(lab['idx'], []).append(lab)
    for idx, grp in by.items():
        gid = f'{code}#{idx}' if len(grp) > 1 else None
        for lab in grp:
            lab['same_anchor_group'] = gid


# ---------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------
def label_segments(rows, code, contract=None, lower_center=None,
                   trigger_mode='next_bar', numeric_signs=None):
    """扫描整段走势的一/二/三类买卖点结构标签(按 available_idx 升序)。

    rows: 不复权 OHLCV(与 diag_stock.load 同源同序); code: 票代码;
    contract: 缺省内部 build_contract 自建; lower_center: 低级别中枢边界
    {'zg','zd'}(仅 trigger_mode='reclaim_lower_center' 时使用, 缺失回落
    next_bar 并记 approximation_loss='低级别缺失', definition_mode='proxy_research')。
    numeric_signs: P2 数字证据 {idx: {'level':..., 'evidence':[...]}}, 缺省 None
    (=无数字, definition_mode 恒 structure_proxy); 传入后只写披露字段与
    definition_mode, 不参与任何 signal_class / 失效价 / compared_move 判定。
    """
    if contract is None:
        contract = build_contract(rows)
    assert_contract(contract)
    segs = contract['raw']['segs']
    centers = contract['raw']['centers']
    bio = contract['raw']['pens']
    pens = contract['pens']
    L = _Labeler(rows, code, contract, lower_center, trigger_mode,
                 numeric_signs)

    episodes = scan_episodes(segs, centers, rows, bio,
                             synthetic=bool(contract.get('synthetic')))
    cen_of = {i: c for i, c in enumerate(centers)}
    syn = bool(contract.get('synthetic'))
    ends = ([(c.get('end', c['last']), c.get('end_mode', 'unknown'))
             for c in centers] if syn
            else [_center_end(rows, segs, bio, c) for c in centers])
    cen_span = {i: _center_span(segs, c, ends[i][0])
                for i, c in enumerate(centers)}
    META_KEYS = ('center_start_date', 'center_end_date',
                 'center_age_bars', 'center_episode_no', 'center_end_mode')

    def cen_fields(ci):
        c = cen_of[ci]
        return (f"c{ci}", c['zg'], c['zd'],
                c.get('vol_hi'), c.get('vol_lo'))

    def ep_meta(ep):
        """P1.5-A 中枢年龄: 区间本体起止 + 事件起点距「中枢结束」的根数"""
        s0, s1 = cen_span[ep['center_idx']]
        return {'center_start_date': rows[s0]['d'],
                'center_end_date': rows[s1]['d'],
                'center_age_bars': ep['start_idx'] - ep['end_idx'],
                'center_episode_no': ep['episode_no'],
                'center_end_mode': ep['end_mode']}

    # ---- buy1/sell1 候选: 离开段事件极值端点(形态背驰判定, 纯形态无数字) ----
    # 施工单 v2 第一硬约束 4: 形态不成立的候选点也必须出 signal_class='none' 行
    for ep in episodes:
        ex = ep['extreme']
        ent = ep['enter']
        cid, zg, zd, gg, dd = cen_fields(ep['center_idx'])
        meta = ep_meta(ep)
        f_out = _force(segs[ep['start']][2], ex[2])
        cmp_b = {'from_idx': segs[ep['start']][0], 'to_idx': ex[0],
                 'from_date': rows[segs[ep['start']][0]]['d'],
                 'to_date': rows[ex[0]]['d'],
                 'len': ex[0] - segs[ep['start']][0],
                 'force_pct': round(f_out, 2)}
        state = '转折'

        def none_row(reason):
            L._base(ex[0], ex[2], ex[1], 'none', state,
                    cid, zg, zd, gg, dd, None, cmp_b, reason, None, None,
                    meta=meta)

        if ent is None:
            none_row('背驰不可证(无同向进入段, 缺 compared_move_a)')
            continue
        f_in = _force(ent[2], ent[3])
        div = (f_in - f_out) / f_in * 100.0 if f_in > 0 else 0.0
        cmp_a = {'from_idx': ent[0], 'to_idx': ent[1],
                 'from_date': rows[ent[0]]['d'], 'to_date': rows[ent[1]]['d'],
                 'len': ent[1] - ent[0], 'force_pct': round(f_in, 2)}
        if div <= 1.0:
            none_row(f'无背驰(力度差{div:.2f}%≤1%, 等价)' if div >= 0
                     else f'无背驰(离开段力度放大{-div:.2f}%)')
            continue
        if ep['dir'] == 'down' and ex[2] >= ent[3]:
            none_row(f'离开段未创新极值(低点{ex[2]:.2f}未破进入段低点{ent[3]:.2f})')
            continue
        if ep['dir'] == 'up' and ex[2] <= ent[3]:
            none_row(f'离开段未创新极值(高点{ex[2]:.2f}未破进入段高点{ent[3]:.2f})')
            continue
        div_type = _trend_divergence_type(centers, ep, segs, rows)
        grade = _grade(div)
        if ep['dir'] == 'down':
            lab = L._base(ex[0], ex[2], ex[1], 'buy1', state,
                          cid, zg, zd, gg, dd, cmp_a, cmp_b,
                          f'{div_type}({grade},差{div:.2f}%)',
                          {'price': ex[2], 'structure': '一买低点',
                           'reason': f'后续最低价跌破{ex[2]:.2f}失效(极限价)'},
                          {'price': zd, 'structure': '中枢下沿',
                           'reason': f'反弹能否触及前中枢下沿{zd:.2f}'},
                          meta=meta)
            ep['label_buy1'] = lab
        else:
            lab = L._base(ex[0], ex[2], ex[1], 'sell1', state,
                          cid, zg, zd, gg, dd, cmp_a, cmp_b,
                          f'{div_type}({grade},差{div:.2f}%)',
                          {'price': ex[2], 'structure': '一卖高点',
                           'reason': f'后续最高价收复{ex[2]:.2f}失效(极限价)'},
                          {'price': zg, 'structure': '中枢上沿',
                           'reason': f'回抽能否触及前中枢上沿{zg:.2f}'},
                          meta=meta)
            ep['label_sell1'] = lab

    # ---- buy3/sell3 候选: 回抽/反弹段端点(极限价守边界, 禁收盘价) ----
    for ep in episodes:
        if ep['third'] is None or ep['third_seg'] is None:
            continue                        # 无回抽段 → 非候选, 不出行
        t_idx, t_typ, t_price = ep['third']
        i0, i1 = ep['third_seg']
        cid, zg, zd, gg, dd = cen_fields(ep['center_idx'])
        meta = ep_meta(ep)
        if ep['dir'] == 'up':
            seg_low = _seg_min_low(rows, i0, i1)     # 回抽段最低价(极限价)
            if seg_low <= zg:
                L._base(t_idx, t_price, t_typ, 'none', '上涨',
                        cid, zg, zd, gg, dd, None, None, None, None,
                        {'price': zg, 'structure': '中枢上沿',
                         'reason': f'三买不成立: 回抽段最低价{seg_low:.2f}≤ZG'
                                   f'{zg:.2f}(盘中回中枢, 极限价口径)'},
                        meta=meta)
                continue
            L._base(t_idx, t_price, t_typ, 'buy3', '上涨',
                    cid, zg, zd, gg, dd, None, None, None,
                    {'price': zg, 'structure': '中枢上沿',
                     'reason': f'回抽最低价≤{zg:.2f}(回中枢)失效(极限价)'},
                    {'price': zg, 'structure': '中枢上沿',
                     'reason': f'回抽低点{seg_low:.2f}能否持续守住ZG{zg:.2f}'},
                    meta=meta)
        else:
            seg_high = _seg_max_high(rows, i0, i1)   # 反弹段最高价(极限价)
            if seg_high >= zd:
                L._base(t_idx, t_price, t_typ, 'none', '下跌',
                        cid, zg, zd, gg, dd, None, None, None, None,
                        {'price': zd, 'structure': '中枢下沿',
                         'reason': f'三卖不成立: 反弹段最高价{seg_high:.2f}≥ZD'
                                   f'{zd:.2f}(盘中回中枢, 极限价口径)'},
                        meta=meta)
                continue
            L._base(t_idx, t_price, t_typ, 'sell3', '下跌',
                    cid, zg, zd, gg, dd, None, None, None,
                    {'price': zd, 'structure': '中枢下沿',
                     'reason': f'反弹最高价≥{zd:.2f}(回中枢)失效(极限价)'},
                    {'price': zd, 'structure': '中枢下沿',
                     'reason': f'反弹高点{seg_high:.2f}能否持续受制ZD{zd:.2f}'},
                    meta=meta)

    # ---- buy2/sell2: 一买/一卖后「上一笔 + 回抽下一笔」(笔级, 极限价) ----
    pen_pos = {p['idx']: i for i, p in enumerate(pens)}
    for lab in list(L.labels):
        if lab['signal_class'] not in ('buy1', 'sell1'):
            continue
        i = pen_pos.get(lab['idx'])
        if i is None:
            continue
        side = lab['signal_class']
        want_first = 'H' if side == 'buy1' else 'L'
        want_second = 'L' if side == 'buy1' else 'H'
        j = i + 1
        while j < len(pens) and pens[j]['type'] != want_first:
            j += 1
        if j >= len(pens):
            continue
        k2 = j + 1
        while k2 < len(pens) and pens[k2]['type'] != want_second:
            k2 += 1
        if k2 >= len(pens):
            continue
        pull = pens[k2]
        p0, p1 = pens[j]['idx'], pull['idx']
        if side == 'buy1':
            pull_low = _seg_min_low(rows, p0, p1)    # 回抽笔最低价(极限价)
            if pull_low <= lab['price']:
                continue                    # 破一买低 → 二买不成立
            L._base(p1, pull['price'], 'L', 'buy2', '转折',
                    lab['center_id'], lab['zg'], lab['zd'], lab['gg'], lab['dd'],
                    None, None, None,
                    {'price': pull_low, 'structure': '二买回抽低点',
                     'reason': f'最低价跌破回抽低点{pull_low:.2f}或一买低点'
                               f'{lab["price"]:.2f}失效(极限价)'},
                    {'price': lab['price'], 'structure': '一买低点',
                     'reason': f'一买低点{lab["price"]:.2f}能否守住'},
                    meta={k: lab[k] for k in META_KEYS})
        else:
            pull_high = _seg_max_high(rows, p0, p1)  # 反弹笔最高价(极限价)
            if pull_high >= lab['price']:
                continue
            L._base(p1, pull['price'], 'H', 'sell2', '转折',
                    lab['center_id'], lab['zg'], lab['zd'], lab['gg'], lab['dd'],
                    None, None, None,
                    {'price': pull_high, 'structure': '二卖反弹高点',
                     'reason': f'最高价收复反弹高点{pull_high:.2f}或一卖高点'
                               f'{lab["price"]:.2f}失效(极限价)'},
                    {'price': lab['price'], 'structure': '一卖高点',
                     'reason': f'一卖高点{lab["price"]:.2f}能否压住'},
                    meta={k: lab[k] for k in META_KEYS})

    # ---- 出厂: 同 anchor 去重 + 排序 + 失效触发扫描 + 时机门 ----
    L.labels = _dedupe(L.labels)
    _mark_groups(L.labels, code)
    L.labels.sort(key=lambda x: x['available_idx'])
    for lab in L.labels:
        L._invalidate_scan(lab)
    assert_labels(L.labels, contract)
    return L.labels


# ---------------------------------------------------------------------
# 时机门校验
# ---------------------------------------------------------------------
def assert_labels(labels, contract):
    """时间契约强校验: available_idx=confirmed+1 且不越界, 违约抛 TimeContractError"""
    as_of = contract['as_of']
    for lab in labels:
        idx = lab['idx']
        conf = contract['point_available'].get(idx)
        if conf is None:
            raise TimeContractError(
                f"{lab['code']} {lab['signal_class']}@{idx}: 结构点未确认(pending), "
                f"禁止出标签")
        expect = conf + 1
        if lab['available_idx'] != expect:
            raise TimeContractError(
                f"{lab['code']} {lab['signal_class']}@{idx}: available_idx="
                f"{lab['available_idx']} ≠ confirmed+1={expect} (偷看)")
        if lab['available_idx'] > as_of:
            raise TimeContractError(
                f"{lab['code']} {lab['signal_class']}@{idx}: available_idx="
                f"{lab['available_idx']} 越界 as_of={as_of}, 应只观察不得出标签")
        inv = lab['invalidation']
        if inv is not None and inv.get('triggered_idx') is not None and \
                inv['triggered_idx'] <= lab['available_idx']:
            raise TimeContractError(
                f"{lab['code']} {lab['signal_class']}@{idx}: 失效触发根"
                f"{inv['triggered_idx']} 未晚于 available_idx={lab['available_idx']}")
    return True


def load(code):
    return json.load(open(Path(__file__).parent / '_cache_cyb' / f'{code}.json',
                          encoding='utf-8'))


if __name__ == '__main__':
    code = sys.argv[1] if len(sys.argv) > 1 else 'sz_300775'
    rows = load(code)
    labs = label_segments(rows, code)
    n_hit = sum(x['signal_class'] != 'none' for x in labs)
    print(f'{code} N={len(rows)} 标签 {len(labs)} (成立 {n_hit} / none {len(labs)-n_hit})')
    for lab in labs:
        inv = lab['invalidation']
        trig = ''
        if inv and inv.get('triggered_idx'):
            trig = f" 已失效@{inv['triggered_date']}"
        reason = lab['divergence_type'] or ''
        if not reason and lab['next_observation']:
            reason = lab['next_observation']['reason']
        print(f"  {lab['signal_class']:<5} {lab['trade_date']} {lab['price']:>8.2f} "
              f"avail={lab['available_date']} {lab['current_state']} "
              f"{reason}{trig}")
