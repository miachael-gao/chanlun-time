# -*- coding: utf-8 -*-
"""第 0 号规则：端点合法性（硬规则，无旁路）

单一判定函数 feature_seq_confirm(...)——按缠论原文五步实现：
  1. 取特征序列：seg_dir=up 取该候选段内全部向下笔，每笔 (high, low) 一元素；
     seg_dir=down 取全部向上笔。只用已完成笔，未走完的笔、占位端点不得进序列。
  2. 包含处理（必经）：相邻元素有包含关系时按 seg_dir 合并（up 取较高 high/较高 low，
     down 取较低 high/较低 low），迭代到无包含。
  3. 分型判定：处理后连续三元素，第 2 元素 high 最高 = 顶分型；low 最低 = 底分型；
     方向必须与 seg_dir 匹配。段在"第一个分型"处结束。
  4. 缺口：只查分型前两元素是否重叠。重叠 = 即刻确认；不重叠 = 缺口，返回
     has_gap=True/second_check=True，须待后续笔回到缺口区间才二次确认；未回补前
     状态为「待确认」，不得入池。
  5. 端点取值：confirmed 时取第 2 元素那笔的端点（顶取该笔 high / 底取该笔 low），
     index = 该笔端点所在 bar；不许在笔内取点、不许相邻 bar 近似。

endpoint_level ∈ {'seg','bi'} 只切基准序列；没有第三种"不校验"取值。
字段统一用 seg（段），全文不使用 leg／「腿」。

REQ-F（2026-11-12）：seg_points 四处根因修复（日线 / 周线共用同一函数，两级同时生效）——
  ① 段内扫到「第一个更极端端点」即止，不再跳到最极端那根；
  ② 窗口扫不到分型时，仅当窗口极值落在首元素才以首端点回落（收窄后不再无条件回落，
     避免把无分型的首笔当成 confirmed 段端点）；
  ③ seg_dir 取上一端点反方向，强制高低交替；
  ④ 起点失效每次只推进一格（原为整段跳，端点被大量吞掉）。
  判定规则、阈值、字段全部不变。

REQ-B（2026-11-22 用户裁定「严格按原文就是遵循形态选点的原则，采用 B」）：
  段起点被同向更极端笔端点破坏时，旧段在「最近顶/底」终止，自该端点起立反向段；
  反向段端点须待反向笔重新越过该顶/底才定稿（`kind='confirmed'`，
  新增 `confirmed_at_bar` = 反向笔所在 bar）。只接管简单 V 形态，见 _b2_confirm。
  日线 / 周线共用同一函数，两级同时生效，不做级别门控。

# AUDIT ONLY: 本模块不含任何数值门槛。
"""

REASON = {
    "not_bi": "非笔端点",
    # 2026-11-04 用户裁定：占位端点 / 分型未成立合并为同一族，文案统一。
    # 去掉了「占位端点」这个独立判据名——位置只能解释为什么分型凑不齐，不能替代分型判定。
    "placeholder": "分型未成立（缺右确认笔，端点未定稿）",
    "unsettled": "分型未成立（缺右确认笔，端点未定稿）",
    "head": "非已确认段端点",
    "level": "层级不符",
    "gap": "特征序列有缺口需二次确认",
    "dir": "方向不匹配（三笔不同向）",
    # 2026-11-06 用户裁定：中笔是否为三笔极值不再作为放行条件，只留标签。
    # 原 `_bi_triple` 的②③共用「方向不匹配」，本次拆开：③ 用 dir，② 用 extreme。
    "extreme": "非三笔极值",
    "nofx": "分型未成立（缺右确认笔，端点未定稿）",
    # 2026-11-04 用户裁定：价格与端点 bar 必须同源；容差 0（按两位小数）。
    "price": "价格与端点bar不同源",
    # 2026-11-04 用户裁定（拒因精度）：尾部相邻 K 线仍在包含关系、包含处理没做完，
    # 三元素分型根本定不出来——这一类必须与「非笔端点 / 占位端点」分开计数。
    # 只是标签精度，不改放行行为：分型待定即不入池。
    "inclusion": "包含关系未完成（分型待定）",
    # 分型未成立的解释字段（不是判据，只是原因说明）
    "missing_right": "right_confirm_bi",
}

# 2026-11-04 全池断言用的计数器（只统计，不影响判定）：
#   seg_points        —— 生成的段端点记录数
#   price_mismatch    —— 端点价 != 分型第 2 元素对应极值 的条数（2b 修好后应为 0）
STATS = {"seg_points": 0, "price_mismatch": 0, "price_mismatch_samples": []}


def pen_map(pens):
    return {p[0]: j for j, p in enumerate(pens)}


def bars_tail_inclusion(rows, n=2):
    """尾部相邻 K 线是否仍处包含关系（2026-11-04 拒因精度，只作标签）。

    只回答「包含处理是否做完」，不参与放行判定：分型待定 → 标签改为
    `包含关系未完成（分型待定）`，仍然不放行（有意代价，不设待确认通道）。
    """
    if not rows or len(rows) < 2:
        return False
    tail = rows[-(n + 1):] if len(rows) > n + 1 else rows
    for a, b in zip(tail, tail[1:]):
        ah, al = a.get('h'), a.get('l')
        bh, bl = b.get('h'), b.get('l')
        if None in (ah, al, bh, bl):
            continue
        if ((ah >= bh and al <= bl) or (bh >= ah and bl <= al)):
            return True
    return False


def _inside(x, y):
    return ((x['lo'] <= y['lo'] and x['hi'] >= y['hi']) or
            (x['lo'] >= y['lo'] and x['hi'] <= y['hi']))


def _merge_into(seq, el, seg_dir):
    """第 2 步：包含处理（迭代）。

    2026-11-04 施工（2b）：「合并元素记录极值对应的笔序号，端点价取该笔」。
    合并只改 hi/lo 数值，但必须同步记录 hi/lo 各自来自哪一笔（hi_j / lo_j），
    否则端点价会取到先出现元素的那一笔、与分型极值不同源（全池曾有 19,924 条）。
    `j`/`bar` 仍保留先出现元素（段身份不变），端点价另由 `endpoint_j` 决定。
    """
    cur = dict(el)
    while seq and _inside(cur, seq[-1]):
        f = seq.pop()
        if seg_dir == 'up':
            if f['hi'] > cur['hi']:
                cur['hi'], cur['hi_j'], cur['hi_bar'] = f['hi'], f['hi_j'], f['hi_bar']
            if f['lo'] > cur['lo']:
                cur['lo'], cur['lo_j'], cur['lo_bar'] = f['lo'], f['lo_j'], f['lo_bar']
        else:
            if f['hi'] < cur['hi']:
                cur['hi'], cur['hi_j'], cur['hi_bar'] = f['hi'], f['hi_j'], f['hi_bar']
            if f['lo'] < cur['lo']:
                cur['lo'], cur['lo_j'], cur['lo_bar'] = f['lo'], f['lo_j'], f['lo_bar']
        cur['j'] = f['j']; cur['bar'] = f['bar']; cur['merged'] = True
    seq.append(cur)


def _scan_result(seq, fx, confirmed=False, second_check=False, start_invalid=False,
                 new_start_j=None, first_extreme_j=None):
    """统一 _scan 返回结构（新增字段默认 None，旧调用点不受影响）。"""
    if fx is None:
        return {'found': False, 'a': None, 'b': None, 'c': None, 'seq': seq,
                'gap': False, 'second_check': second_check, 'confirmed': confirmed,
                'start_invalid': start_invalid, 'new_start_j': new_start_j,
                'first_extreme_j': first_extreme_j}
    return {'found': True, 'a': fx['a'], 'b': fx['b'], 'c': fx['c'], 'seq': seq,
            'gap': fx['gap'], 'second_check': second_check, 'confirmed': confirmed,
            'start_invalid': start_invalid, 'new_start_j': new_start_j,
            'first_extreme_j': first_extreme_j}


def _second_seq_opposite_fx(pens, extreme_j, seg_dir):
    """第二种情况：特征序列有缺口时，看第二特征序列的对向分型。

    原文：分型第一、二元素有缺口，不能用「回到缺口区间」确认，必须等从该分型
    极值开始的**第二特征序列**出现对向分型（chan.py 同口径，issue #272 已删掉
    回补缺口判据）。

      向上段（找顶，分型极值在 H 笔 extreme_j）：
          反向段是下跌段，其特征序列 = 上升笔（L→H）；底分型（中间 lo 最低）成立 → 顶确认。
      向下段（找底，分型极值在 L 笔 extreme_j）：
          反向段是上涨段，其特征序列 = 下降笔（H→L）；顶分型（中间 hi 最高）成立 → 底确认。

    只构造第二特征序列、做包含处理，不要求封闭缺口。
    """
    M = len(pens)
    rev_dir = 'down' if seg_dir == 'up' else 'up'
    seq2 = []
    k = extreme_j + 1
    while k < M - 1:
        if seg_dir == 'up':
            if pens[k][1] == 'L' and pens[k + 1][1] == 'H':
                seq2.append({'hi': pens[k + 1][2], 'lo': pens[k][2], 'j': k, 'bar': pens[k][0],
                             'merged': False, 'hi_j': k + 1, 'hi_bar': pens[k + 1][0],
                             'lo_j': k, 'lo_bar': pens[k][0]})
        else:
            if pens[k][1] == 'H' and pens[k + 1][1] == 'L':
                seq2.append({'hi': pens[k][2], 'lo': pens[k + 1][2], 'j': k, 'bar': pens[k][0],
                             'merged': False, 'hi_j': k, 'hi_bar': pens[k][0],
                             'lo_j': k + 1, 'lo_bar': pens[k + 1][0]})
        k += 2
    if len(seq2) < 3:
        return False
    merged = []
    for el in seq2:
        _merge_into(merged, el, rev_dir)
    for i in range(1, len(merged) - 1):
        a, b, c = merged[i - 1], merged[i], merged[i + 1]
        if rev_dir == 'down' and b['lo'] < a['lo'] and b['lo'] < c['lo']:
            return True
        if rev_dir == 'up' and b['hi'] > a['hi'] and b['hi'] > c['hi']:
            return True
    return False


def _scan(pens, seg_dir, seg_start, min_end_j=None):
    """第 1–4 步：增量扫描到第一个合法分型；有缺口时继续扫是否回补。

    2026-11-04 段内极值修复（本轮主修）：
      · 分型第 2 元素 b 必须是**段内极值**：up 段 b.hi 须高于其前面所有特征元素的 hi，
        down 段 b.lo 须低于其前面所有元素的 lo。只比相邻三元素会让「被包含合并吞掉」
        的更极端笔端点漏判（反例：周线 106.98 / 25.20，日线 6.66）。
        被后续更高（up）/更低（down）元素打破的缺口分型同样作废，重新等分型。
      · 段起点也必须是段内极值：up 段内出现更低的底（down 段内出现更高的顶）时，
        起点失效，返回 start_invalid + new_start_j，由 seg_points 前移起点并整段重扫。
        **不在事后插极值点**：起点前移后仍由本函数按分型重判。
        校验**移到分型成立之后**，只看端点 b 之前的元素（`seq[:-2]`）：
        b 自己的 lo 与 c 都落在端点之后、属于下一段，不能拿来否定本段起点。
        （否则 002123 周线首段会把 106.98 之后才出现的低点 22.58 当起点失效，整段崩掉）
      · 扫不到分型且全段极值落在**第一个**特征元素时（左元素永远不存在），返回
        first_extreme_j，由 seg_points 在**该极值处收口**并翻转方向重扫（修首段早停）；
        不是把 head 挪到该极值、丢掉中间的极值。

    min_end_j：只接受「极值笔序号 >= min_end_j」的分型。供 seg_points 在丢掉一个
    无效端点后重扫上一段时使用（跳过已被否定的旧分型，而不是插入新点）。

    返回 dict(found, a, b, c, seq, gap, second_check, confirmed,
              start_invalid, new_start_j, first_extreme_j)
    """
    seq = []
    fx = None
    _seq2_memo = {}          # ext_j -> 第二特征序列是否出现对向分型（本次扫描内缓存）
    M = len(pens)
    start_price = pens[seg_start][2]
    for k in range(seg_start, M - 1):
        if seg_dir == 'up':
            if not (pens[k][1] == 'H' and pens[k + 1][1] == 'L'):
                continue
            el = {'hi': pens[k][2], 'lo': pens[k + 1][2], 'j': k, 'bar': pens[k][0], 'merged': False,
                  'hi_j': k, 'hi_bar': pens[k][0], 'lo_j': k + 1, 'lo_bar': pens[k + 1][0]}
        else:
            if not (pens[k][1] == 'L' and pens[k + 1][1] == 'H'):
                continue
            el = {'hi': pens[k + 1][2], 'lo': pens[k][2], 'j': k, 'bar': pens[k][0], 'merged': False,
                  'hi_j': k + 1, 'hi_bar': pens[k + 1][0], 'lo_j': k, 'lo_bar': pens[k][0]}
        _merge_into(seq, el, seg_dir)
        last = seq[-1]

        # —— actual_break 待定分型（v7.94w）：第三元素未真实突破时继续等后续元素 ——
        if fx is not None and not fx['gap'] and fx.get('ab') is False:
            if seg_dir == 'up' and last['hi'] > fx['b']['hi']:
                fx = None                     # 创新高 → 原分型不是段顶，作废
            elif seg_dir == 'down' and last['lo'] < fx['b']['lo']:
                fx = None                     # 创新低 → 原分型不是段底，作废
            else:
                if (seg_dir == 'up' and last['lo'] < fx['b']['lo']) or \
                   (seg_dir == 'down' and last['hi'] > fx['b']['hi']):
                    fx['ab'] = True
                    return _scan_result(seq, fx, confirmed=True)
                continue

        # —— 缺口分型（原文「第二种情况」，v7.94w 冻结）——
        # 不用「回到缺口区间」确认；等从分型极值开始的第二特征序列出现对向分型。
        if fx is not None and fx['gap']:
            if seg_dir == 'up' and last['hi'] > fx['b']['hi']:
                fx = None
            elif seg_dir == 'down' and last['lo'] < fx['b']['lo']:
                fx = None
            else:
                # 第二特征序列的结果只依赖 pens 与 ext_j（本次 _scan 内两者固定），
                # 按 ext_j 记忆，避免同一分型在循环里被反复全量重扫（O(M²)）。
                _ej = fx['ext_j']
                _ok = _seq2_memo.get(_ej)
                if _ok is None:
                    _ok = _second_seq_opposite_fx(pens, _ej, seg_dir)
                    _seq2_memo[_ej] = _ok
                if _ok:
                    return _scan_result(seq, fx, confirmed=True, second_check=True)
                continue

        # —— 三元素分型 + 段内极值（b 必须是前面所有元素的极值）——
        if fx is None and len(seq) >= 3:
            a, b, c = seq[-3], seq[-2], seq[-1]
            if seg_dir == 'up':
                ok = (b['hi'] > a['hi'] and b['hi'] > c['hi']
                      and all(b['hi'] > x['hi'] for x in seq[:-2]))
            else:
                ok = (b['lo'] < a['lo'] and b['lo'] < c['lo']
                      and all(b['lo'] < x['lo'] for x in seq[:-2]))
            if ok:
                b_ext_j = b['hi_j'] if seg_dir == 'up' else b['lo_j']
                if min_end_j is not None and b_ext_j < min_end_j:
                    continue
                # —— 段起点极值校验（按**原始笔端点**，不用合并后的元素值）——
                # 包含处理会把 up 段的 lo 取「较高低点」，可能把段内更低的 L 笔藏掉
                # （002123 日线 6.8 被 7.13 顶替）。用户裁定要求「段内更极端的**笔端点**」
                # 必须收口，所以这里扫原始笔，只查端点 b 之前的笔（b 之后属于下一段）。
                bad_j = None
                if seg_dir == 'up':
                    for kk in range(seg_start + 1, b_ext_j + 1):
                        if pens[kk][1] == 'L' and pens[kk][2] < start_price - 1e-12:
                            bad_j = kk  # 2026-11-12 周线段端点修复：找第一个更极端端点，不是最极端
                            break
                else:
                    for kk in range(seg_start + 1, b_ext_j + 1):
                        if pens[kk][1] == 'H' and pens[kk][2] > start_price + 1e-12:
                            bad_j = kk
                            break
                if bad_j is not None:
                    return _scan_result(seq, None, start_invalid=True, new_start_j=bad_j)
                lo_ov = max(a['lo'], b['lo']); hi_ov = min(a['hi'], b['hi'])
                gap = hi_ov <= lo_ov
                fx = {'a': a, 'b': b, 'c': c, 'gap': gap, 'ext_j': b_ext_j}
                if not gap:
                    # v7.94w（2026-11-18，参考 chan.py 的 actual_break）：
                    # 分型第三元素必须真实突破第二元素的最后一笔——单笔擦边不算线段破坏。
                    # 未突破时保留待定分型（ab=False），由后续特征元素继续验证；
                    # 若后续创新极值则该分型作废（段还在延续）。
                    if (seg_dir == 'up' and c['lo'] < b['lo']) or \
                       (seg_dir == 'down' and c['hi'] > b['hi']):
                        return _scan_result(seq, fx, confirmed=True)
                    fx['ab'] = False
                    fx['gap'] = False

    if fx is not None:
        return _scan_result(seq, fx, confirmed=False)
    # 扫不到分型：只有「本窗口极值落在第一个特征元素」时才回落到 seq[0] 当段端点。
    # 2026-11-13 收窄（用户裁定）：2026-11-12 REQ-F 曾无条件回落，实测把大量无分型
    #   的笔端点当成 confirmed 段端点（日线段端点 +38%、周线 +47%，周线回落占比
    #   22% → 48%），等于改写「周线段端点」口径。现恢复判据：仅当 seq[0] 就是本窗口
    #   极值（mi == 0，左元素永远不存在）才出端点，否则不出、由调用方继续推进。
    if seq:
        if seg_dir == 'up':
            mi = max(range(len(seq)), key=lambda t: seq[t]['hi'])
            if mi == 0:
                return _scan_result(seq, None, first_extreme_j=seq[0].get('hi_j'))
        else:
            mi = min(range(len(seq)), key=lambda t: seq[t]['lo'])
            if mi == 0:
                return _scan_result(seq, None, first_extreme_j=seq[0].get('lo_j'))
    return _scan_result(seq, None)


def _b2_confirm(pens, i, seg_dir, break_j, prev_pt):
    """REQ-B / B2 破坏判据：段起点被破 → 旧段在最近顶/底终止 + 反向段端点定稿。

    与 G0 POC（scratch/poc_REQB_286.txt，用户裁定「4.33 就可以了」）同口径：

    · 段起点 i 必须是 seg_dir 方向的笔端点（up→L / down→H），破坏笔 break_j 为反向笔，
      且 **break_j == i + 2**（起点 → 最近顶/底 → 破坏笔，简单 V）；更复杂的破坏交给
      逐格推进，避免把趋势中途的驿站当成段端点；
    · **必须真正破坏前一段**（2026-11-22 用户裁定「收窄为必须创新低/新高」）：
      up 方向的破坏笔须低于上一个已定段底，down 方向须高于上一个已定段顶；
      不创新低/新高的小波段一律不成段，避免全市场段粒度被整体切细；
    · 旧段端点 = pens[i + 1]（最近顶/底，即破坏笔前一笔），`confirmed_at_bar` = 破坏笔所在 bar；
    · **下降/上升必须已走完**：破坏笔须是本波动区间的最低低点（上破则最高高点），
      区间上界 = 上一次已定端点以来的最高顶（下破则为最低底）——价格尚未越过该参考极值，
      说明趋势还在延续，破坏笔只是中途驿站，此时不切碎端点，继续逐格推进；
    · 反向段端点 = 反向笔重新越过旧段端点价格处定稿，`confirmed_at_bar` = 该笔所在 bar；
      未越过 → None（待确认，不入池）。

    例（000825 日线）：起点 j233 L 3.920，最近顶 j234 H 4.190，破坏笔 j235 L 2.860
      （低于上一段底 3.890，创出新低）；参考顶 = 上次端点(j217)以来最高 4.890，
      价格直到 j262 才越过 → 2.86 是区间最低；反抽 j236 H 4.330 > 4.190 →
      下行段底 = 2.860，confirmed_at_bar = bar4640。
    """
    M = len(pens)
    prev_j = int(prev_pt.get('j') or 0)
    prev_price = float(prev_pt.get('price'))
    if not (0 <= i < M) or break_j != i + 2 or break_j >= M:
        return None
    if seg_dir == 'up':
        if pens[i][1] != 'L' or pens[break_j][1] != 'L':
            return None
        if prev_pt.get('type') != 'L' or pens[break_j][2] >= prev_price - 1e-12:
            return None                      # 未创新低 → 不破坏前一段，不成段
        term_j = break_j - 1
        if pens[term_j][1] != 'H':
            return None
        if pens[break_j][2] >= pens[i][2] - 1e-12:
            return None                      # 破坏笔未越过起点
        if pens[term_j][2] <= pens[i][2] + 1e-12:
            return None                      # 段内没有更高的顶，不构成上行段
        ref = max((pens[k][2] for k in range(prev_j + 1, term_j + 1)
                   if pens[k][1] == 'H'), default=None)
        if ref is None:
            return None
        resolve_j = next((k for k in range(break_j + 1, M)
                          if pens[k][1] == 'H' and pens[k][2] > ref + 1e-12), None)
        if resolve_j is None:
            return None                      # 尚未越过参考顶 → 底未走完，不判
        lo_j = min((k for k in range(break_j, resolve_j) if pens[k][1] == 'L'),
                   key=lambda k: pens[k][2], default=None)
        if lo_j != break_j:
            return None                      # 后面还有更低的低点 → 交给后续级联
        end_type = 'L'
        end_j = break_j
        term_price = pens[term_j][2]
        cross_j = next((k for k in range(break_j + 1, M)
                        if pens[k][1] == 'H' and pens[k][2] > term_price + 1e-12), None)
    else:
        if pens[i][1] != 'H' or pens[break_j][1] != 'H':
            return None
        if prev_pt.get('type') != 'H' or pens[break_j][2] <= prev_price + 1e-12:
            return None                      # 未创新高 → 不破坏前一段，不成段
        term_j = break_j - 1
        if pens[term_j][1] != 'L':
            return None
        if pens[break_j][2] <= pens[i][2] + 1e-12:
            return None
        if pens[term_j][2] >= pens[i][2] - 1e-12:
            return None
        ref = min((pens[k][2] for k in range(prev_j + 1, term_j + 1)
                   if pens[k][1] == 'L'), default=None)
        if ref is None:
            return None
        resolve_j = next((k for k in range(break_j + 1, M)
                          if pens[k][1] == 'L' and pens[k][2] < ref - 1e-12), None)
        if resolve_j is None:
            return None
        hi_j = max((k for k in range(break_j, resolve_j) if pens[k][1] == 'H'),
                   key=lambda k: pens[k][2], default=None)
        if hi_j != break_j:
            return None
        end_type = 'H'
        end_j = break_j
        term_price = pens[term_j][2]
        cross_j = next((k for k in range(break_j + 1, M)
                        if pens[k][1] == 'L' and pens[k][2] < term_price - 1e-12), None)
    if cross_j is None:
        return None                          # 反向笔未越过旧段端点 → 待确认，不入池

    terminal = {'j': term_j, 'endpoint_j': term_j, 'bar': pens[term_j][0],
                'type': pens[term_j][1], 'price': pens[term_j][2], 'kind': 'confirmed',
                'gap': False, 'fx': None, 'seg_start': i, 'second_check': False,
                'merged_extreme': False, 'b2': True, 'b2_role': 'term', 'c_j': cross_j,
                'confirmed_at_bar': pens[break_j][0]}
    endpoint = {'j': end_j, 'endpoint_j': end_j, 'bar': pens[end_j][0],
                'type': end_type, 'price': pens[end_j][2], 'kind': 'confirmed',
                'gap': False, 'fx': None, 'seg_start': term_j, 'second_check': False,
                'merged_extreme': False, 'b2': True, 'b2_role': 'end', 'c_j': cross_j,
                'confirmed_at_bar': pens[cross_j][0]}
    return [terminal, endpoint]


def _bi_triple(pens, j):
    """笔级分型三元素 = 同向三笔 (j-2, j, j+2)。

    2026-11-06 用户裁定：取消「第 2 元素（j）为该方向极值」这一维（原条件②）。
    保留：
      ① 三元素齐（左确认笔 j-2、本笔 j、右确认笔 j+2）；
      ③ 方向匹配（三笔同向）。
    中笔是否为极值只写入证据（`is_extreme`），不再参与放行。
    缺 j+2 即缺右确认笔 → 分型未成立；缺 j-2 → 左确认笔不足。

    溯源说明：2026-11-04 曾以「用户裁定（P2）」名义把②设为硬门，且②③共用
    `REASON['dir']`，把「中笔非极值」误标成「方向不匹配」。仓内无用户原话依据，
    成文规范（端点合法性规则.md L152/L228）写的是 bi_legal = 除末笔外全部笔端点。
    本次拆开错误码：③ 用 `dir`，② 用 `extreme`（仅标签，不拦截）。
    """
    M = len(pens)
    if j is None or not (0 <= j < M):
        return False, REASON['not_bi'], [], {'n_elements': 0, 'missing': None}
    triple = [k for k in (j - 2, j, j + 2) if 0 <= k < M]
    els = [{'bar': pens[k][0], 'type': pens[k][1], 'price': pens[k][2]} for k in triple]
    if j - 2 < 0:
        return False, REASON['placeholder'], els, {'n_elements': 1, 'missing': 'left_confirm_bi'}
    if j + 2 >= M:
        return False, REASON['placeholder'], els, {'n_elements': 1, 'missing': REASON['missing_right']}
    if not (pens[j - 2][1] == pens[j][1] == pens[j + 2][1]):
        return False, REASON['dir'], els, {'n_elements': 3, 'missing': None}
    hi = pens[j][1] == 'H'
    is_extreme = (pens[j][2] > pens[j - 2][2] and pens[j][2] > pens[j + 2][2]) if hi else \
                 (pens[j][2] < pens[j - 2][2] and pens[j][2] < pens[j + 2][2])
    info = {'n_elements': 3, 'missing': None, 'is_extreme': is_extreme}
    if not is_extreme:
        info['extreme_reason'] = REASON['extreme']
    return True, '合法', els, info


def feature_seq_confirm(pens, seg_dir, endpoint_index, endpoint_level='seg',
                        seg_start=None, scan_to=None, rows=None):
    """→ (confirmed, reason, elements, has_gap, second_check)

    2026-11-04 用户裁定：占位端点判定**只能**由本函数输出，且只看「分型是否成立」，
    位置（是否在末尾）只解释「为什么分型凑不齐」，不参与合法性。
      · 分型成立 = 三元素齐（左确认笔 + 本笔 + 右确认笔），且分型方向与本笔端点方向一致；
      · 末笔 j=M-1 之所以不成立，是因为**右确认笔不存在**（缺第三元素），
        而不是因为"它在末尾"——判据仍是分型三元素。
    2026-11-04 拒因精度（labels only，放行行为一字未动）：尾部若相邻 K 线仍处包含关系、
    包含处理未做完，拒因记 `包含关系未完成（分型待定）`，不再笼统记成占位/非笔端点。
    2026-11-04 P2：笔级改为同向三笔 (j-2, j, j+2)，并校验第 2 元素为极值 + 方向匹配。
    """
    tail_inc = bars_tail_inclusion(rows) if rows is not None else False
    if endpoint_level == 'bi':
        ok, reason, els, _info = _bi_triple(pens, endpoint_index)
        if not ok and reason == REASON['placeholder'] and tail_inc:
            reason = REASON['inclusion']
        return (ok, reason, els, False, False)

    if seg_start is None:
        seg_start = 0
    r = _scan(pens, seg_dir, seg_start)
    els = r['seq']
    if not r['found']:
        # 扫不到分型 = 分型未成立（缺右确认笔，端点未定稿）；尾部仍含包含关系则单独标。
        return (False, REASON['inclusion'] if tail_inc else REASON['nofx'], els, False, False)
    if r['b']['j'] != endpoint_index:
        # 分型落在别处：先判"目标点右侧是否还有反向笔"（三元素是否齐）。
        # 无右确认笔 → 端点无法定稿，归入「分型未成立」族；有 → 才是层级不符。
        if (endpoint_index + 1) >= len(pens):
            return (False, REASON['inclusion'] if tail_inc else REASON['placeholder'],
                    els, r['gap'], r['second_check'])
        return (False, REASON['level'], els, r['gap'], r['second_check'])
    if not r['confirmed']:
        return (False, REASON['gap'], els, True, True)
    return (True, ('合法(缺口二次确认)' if r['gap'] else '合法'), els, r['gap'], r['second_check'])


def _pens_prefix_ok(cur, prev):
    """当前笔序列是否仍以昨日笔序列为前缀（最后一笔允许被修订）。

    P2 硬约束：只要历史笔发生重排（笔数变少、或前缀不一致），昨日段划分就不再可信，
    必须退回全量重算——否则同一 asof 的结果会随「昨天是否跑过」而不同，
    研究/回测不可复现。返回可安全保留的最大笔下标（不含）。
    """
    if not prev or len(prev) > len(cur):
        return -1
    n = len(prev) - 1
    for k in range(n):
        a, b = cur[k], prev[k]
        if int(a[0]) != int(b[0]) or a[1] != b[1] or round(float(a[2]), 4) != round(float(b[2]), 4):
            return -1
    return n


def _resume_prefix(pens, resume):
    """P2 增量锚点（v7.94y）：校验外部传入的已确认前缀，返回可复用的点表。

    规则（借鉴 chan.py `cal_seg()` 的 last_sure_seg_start_bi_idx）：
      · resume 可为 [pts] 或 {"pts": [...], "pens": [...]}；带 pens 时先做**笔前缀校验**，
        历史笔一旦重排即整体退回全量（保证同一 asof 结果可复现）；
      · 逐点核对 bar / price / type 与当前 pens 是否同源，任一不符即截断；
      · 只保留到**最后一个确定段端点**（confirmed / gap_confirmed），其后的
        gap_pending 与尾部点全部丢弃重算；
      · 无确定段端点时返回 []，调用方退回全量。
    """
    prev_pens = None
    if isinstance(resume, dict):
        prev_pens = resume.get("pens")
        resume = resume.get("pts")
    limit = len(pens) - 1
    if prev_pens:
        n = _pens_prefix_ok(pens, prev_pens)
        if n < 0:
            return []
        limit = n
        if not resume:
            return []
    out = []
    for p in resume or []:
        j = p.get('j')
        ej = p.get('endpoint_j', j)
        if j is None or ej is None or not (0 <= j < len(pens)) or not (0 <= ej < len(pens)):
            break
        if j >= limit or ej >= limit:
            break                 # 末尾笔仍可能被修订，不纳入已确认前缀
        if p.get('kind') not in ('confirmed', 'gap_confirmed', 'head'):
            break
        # 缺口确认（第二特征序列）的取证范围不可预知，且依赖后续笔，续算不复用。
        if p.get('kind') == 'gap_confirmed':
            break
        # 分型第三元素的确认笔也必须落在未修订区内，否则该端点可能已被否定。
        _cj = p.get('c_j')
        if _cj is None:
            _cj = ((p.get('fx') or {}).get('c') or {}).get('j')
        if _cj is None or int(_cj) >= limit:
            break
        bp, hp = pens[ej], pens[j]
        if (int(bp[0]) != int(p['bar'])
                or round(float(bp[2]), 2) != round(float(p['price']), 2)
                or bp[1] != p['type'] or hp[1] != p['type']):
            break
        if p.get('kind') == 'head':
            continue          # head 由本函数重建，不重复追加
        out.append(p)
    last_sure = -1
    for k, p in enumerate(out):
        if p.get('kind') in ('confirmed', 'gap_confirmed'):
            last_sure = k
    return out[:last_sure + 1] if last_sure >= 0 else []


def _fix_seg_endpoints_chain(pens, pts, rounds=3):
    """69 号端点口径（2026-12-09 用户裁定）：ER 已确认端点链做「段内真极值」修正。

    只改 endpoint_j / bar / price（端点必须落在产生极值的笔端点上），
    不删点、不改 kind（confirmed / gap_confirmed / gap_pending / head 语义不变），
    因此 legal_sets 只做端点平移、不增删端点。
    实现与 p21_engine.chan_segseg.fix_seg_endpoints 同源（merge_same=False）。
    """
    n = len(pts)
    if n < 2 or not pens:
        return pts
    笔位 = [int(p[0]) for p in pens]
    笔价 = [float(p[2]) for p in pens]
    笔型 = [1 if p[1] == "H" else -1 for p in pens]
    段起, 段终, 段向 = [], [], []
    prev = pts[0].get('endpoint_j')
    prev = int(pts[0]['j'] if prev is None else prev)
    for k in range(1, n):
        ej = pts[k].get('endpoint_j')
        ej = int(pts[k]['j'] if ej is None else ej)
        if ej <= prev or not (0 <= prev < len(pens)) or not (0 <= ej < len(pens)):
            return pts
        段起.append(prev)
        段终.append(ej - 1)
        段向.append(1 if pts[k]['type'] == 'H' else -1)
        prev = ej
    try:
        from p21_engine.chan_segseg import fix_seg_endpoints
    except Exception:
        return pts
    段起2, 段终2, _向, _a, _b, _c, 终位, 终价, _d = fix_seg_endpoints(
        笔位, 笔价, 笔型, 段起, 段终, 段向, rounds=rounds, merge_same=False)
    for k in range(1, n):
        ej = int(段终2[k - 1]) + 1
        if ej <= int(段起2[k - 1]) or not (0 <= ej < len(pens)):
            return pts
        q = pts[k]
        q['endpoint_j'] = ej
        q['bar'] = 终位[k - 1]
        q['price'] = 终价[k - 1]
        q['merged_extreme'] = bool(ej != q['j'])
    return pts


def seg_points(pens, resume=None):
    """段划分：每段用同一个 feature_seq_confirm 的首个分型定端点。

    2026-11-04 段内极值修复（本轮主修）：
      · 起点失效（段内出现更极端的同向笔端点）或首段极值落在第一个特征元素时，
        起点/头部前移，然后**整段重扫**；新端点仍由 _scan 的三元素分型判定产出，
        不在事后插极值点、不破坏高低交替。
      · 首段早停（第一个特征元素正好是全史高点，顶分型永远凑不出来）由头部前移解决。
      · pens 为空直接返回空表，不再 IndexError（sh.688797 / sz.001257 场景）。
    """
    M = len(pens)
    if M == 0:
        return [], {'note': 'M=0'}
    head = {'j': 0, 'bar': pens[0][0], 'type': pens[0][1], 'price': pens[0][2],
            'kind': 'head', 'gap': False, 'fx': None, 'seg_start': None,
            'second_check': False, 'merged_extreme': False}
    if M < 4:
        return [head], {'note': 'M<4'}

    def _mk(rr, seg_start_i):
        """把 _scan 结果落成端点记录（不改判定，只做字段落盘）。"""
        b = rr['b']
        j = b['j']
        ej = b.get('hi_j', j) if pens[j][1] == 'H' else b.get('lo_j', j)
        ekind = 'confirmed' if rr['confirmed'] and not rr['gap'] else (
            'gap_confirmed' if rr['confirmed'] else 'gap_pending')
        fx = {'n': 3, 'gap': rr['gap'], 'els': [
            {'hi': x['hi'], 'lo': x['lo'], 'bar': x['bar'], 'merged': x.get('merged', False),
             'hi_j': x.get('hi_j'), 'lo_j': x.get('lo_j')}
            for x in (rr['a'], rr['b'], rr['c'])]}
        pt = {'j': j, 'endpoint_j': ej, 'bar': pens[ej][0], 'type': pens[j][1],
              'price': pens[ej][2], 'kind': ekind, 'gap': rr['gap'], 'fx': fx,
              'seg_start': seg_start_i, 'second_check': rr['second_check'],
              'merged_extreme': ej != j}
        ext = b['hi'] if pens[j][1] == 'H' else b['lo']
        STATS['seg_points'] += 1
        if round(float(pt['price']), 2) != round(float(ext), 2):
            STATS['price_mismatch'] += 1
            if len(STATS['price_mismatch_samples']) < 20:
                STATS['price_mismatch_samples'].append(
                    {'bar': pt['bar'], 'price': pt['price'], 'fenxing_extreme': ext})
        return pt

    pts = [head]
    reanchors = []
    i = 0
    # P2 增量锚点（v7.94y，默认关闭）：沿用已确认前缀，只从最后一个确定段端点之后重扫。
    if resume:
        _kept = _resume_prefix(pens, resume)
        if _kept:
            pts = [head] + list(_kept)
            _ej = _kept[-1].get('endpoint_j')
            i = int(_ej if _ej is not None else _kept[-1]['j'])
    guard = 0
    while i < M - 1 and len(pts) < M + 2 and guard < 6 * M + 32:
        guard += 1
        # 2026-11-12 REQ-F 根因修复：seg_dir 始终取**上一个端点的反方向**——
        # 段端点必须高低交替。原从 pens[i+1]/pens[i] 计算会在 Fix 2 (i+=1)
        # 推进后翻向同方向（000930: 51(H)→63(H)），导致方向重复。
        last_type = pts[-1]["type"] if pts else pens[i][1]
        seg_dir = "down" if last_type == "H" else "up"
        r = _scan(pens, seg_dir, i)

        # —— 起点失效：不整段跳，i 推进一格继续逐段扫描 ——
        # 2026-11-12 周线段端点修复（REQ-F 根因）：
        #   原逻辑 i = nj 整段跳，把 i→nj 之间所有中间笔端点全丢了
        #   （000930 周线 pens=80，seg_points 只产出 4 个端点就是这么来的）。
        #   改后每次只推进一格，让 while 循环自然逐段扫描，每个能成立的端点
        #   都会被发现。guard=6*M+32 防死循环。
        if r.get('start_invalid'):
            nj = r['new_start_j']
            if nj is None or nj <= i:
                break
            reanchors.append({'from_j': i, 'from_bar': pens[i][0], 'from_price': pens[i][2],
                              'to_j': nj, 'to_bar': pens[nj][0], 'to_price': pens[nj][2],
                              'seg_dir': seg_dir, 'reason': 'start_invalid'})
            # head 还没产出过端点时，head 被否定 → 丢掉 head，从下一个 pens 端点开始继续扫
            if len(pts) == 1 and pts[0]['j'] == i:
                pts.pop()
            # —— REQ-B / B2（v7.94z）：起点被紧邻的低/高破坏 → 旧段在最近顶/底终止，
            #    反向段端点待反向笔越过该顶/底后定稿。不成立 / 未确认则维持原逐格推进。
            b2 = _b2_confirm(pens, i, seg_dir, nj, pts[-1]) if pts else None
            if b2 and pts and pts[-1]['type'] != b2[0]['type'] and (
                    (b2[0]['type'] == 'H' and b2[0]['price'] > pts[-1]['price'] + 1e-12) or
                    (b2[0]['type'] == 'L' and b2[0]['price'] < pts[-1]['price'] - 1e-12)):
                for pt in b2:
                    STATS['seg_points'] += 1
                    pts.append(pt)
                i = b2[-1]['endpoint_j']
                continue
            i += 1
            continue

        # —— 首段极值：在该极值处收口成段端点，不挪 head、不丢中间的极值 ——
        if r.get('first_extreme_j') is not None:
            ej = r['first_extreme_j']
            if ej <= i:
                break
            reanchors.append({'from_j': i, 'from_bar': pens[i][0], 'from_price': pens[i][2],
                              'to_j': ej, 'to_bar': pens[ej][0], 'to_price': pens[ej][2],
                              'seg_dir': seg_dir, 'reason': 'first_extreme'})
            pt = {'j': ej, 'endpoint_j': ej, 'bar': pens[ej][0], 'type': pens[ej][1],
                  'price': pens[ej][2], 'kind': 'confirmed', 'gap': False, 'fx': None,
                  'seg_start': i, 'second_check': False, 'merged_extreme': False,
                  'first_extreme': True}
            STATS['seg_points'] += 1
            pts.append(pt)
            i = ej
            continue

        # 2026-11-12 REQ-F 根因修复（两处）：
        #   (a) 原 break 条件 `not r['found']` 在 gap=True 时过早终止——
        #       gap fenxing 返回 found=False 但 b 存在，seg_points 直接 break，
        #       pens[56]=6.02/76=4.42/78=4.24 全跳（000930 案例）。
        #       改后：b 存在即落盘（gap_confirmed / gap_pending），legal_sets 后续筛选。
        #   (b) r['b'] is None 时原 break 会把后续可能的 first_extreme_j 或
        #       其他方向的分型全掐断。改后：i+=1 继续逐段扫描，让循环自然前进到
        #       下一个潜在端点。guard=6*M+32 防死循环。
        if r['b'] is None:
            i += 1
            continue
        if r['b']['j'] == i:
            break
        pt = _mk(r, i)
        pts.append(pt)
        i = pt.get('endpoint_j') if pt.get('endpoint_j') is not None else pt['j']
        if i >= M - 1:
            break
    # 69 号端点口径（2026-12-09 用户裁定）：确认链端点修正到段内真极值笔。
    pts = _fix_seg_endpoints_chain(pens, pts)
    return pts, {'M': M, 'n_points': len(pts),
                 'reanchors': reanchors, 'n_reanchors': len(reanchors)}


def legal_sets(pens, segpts=None):
    """返回 (seg_legal, bi_legal, segmap, seg_start_of, meta)。"""
    if segpts is None:
        segpts, _ = seg_points(pens)
    segmap = {p['j']: p for p in segpts}
    seg_legal = {p['j'] for p in segpts if p['kind'] in ('confirmed', 'gap_confirmed')}
    # 2b（2026-11-04）：段端点价取「产生极值的那一笔」，故该极值笔本身也是段端点。
    # 若只按元素笔序号（先出现元素）登记，真极值笔（002123 的 4092）会被判「层级不符」。
    for p in segpts:
        ej = p.get('endpoint_j')
        if ej is not None and ej != p['j']:
            segmap.setdefault(ej, p)
            if p['kind'] in ('confirmed', 'gap_confirmed'):
                seg_legal.add(ej)
    # 笔端点集合：必须通过三元素分型（P2），不得把全部非末笔都当合法端点。
    bi_legal = {j for j in range(len(pens)) if _bi_triple(pens, j)[0]}
    seg_start_of = {}
    cur = 0
    for p in segpts:
        seg_start_of[p['j']] = cur
        cur = p['j']
    return seg_legal, bi_legal, segmap, seg_start_of, {'n_pens': len(pens), 'n_seg': len(segpts)}


def _seg_dir_of(pens, j):
    return 'up' if pens[j][1] == 'H' else 'down'


def endpoint_evidence(pens, j, level='bi', ctx=None, seg_start=None):
    """分型证据（供 trace 自证），**只出证据、不做判定**。

    判定仍只由 feature_seq_confirm 输出；位置（是否在末尾）只作为「为什么缺右确认笔」
    的解释，不参与合法性。
    """
    M = len(pens)
    if j is None:
        return {'n_elements': 0, 'elements': [], 'missing': None,
                'has_right_reverse_pen': False, 'should_confirm': False,
                'at_tail': False, 'bar': None}
    if level == 'bi':
        ok3, _r3, els3, info3 = _bi_triple(pens, j)
        has_right = (j + 2) < M
        return {'n_elements': info3['n_elements'], 'elements': els3,
                'missing': info3['missing'],
                'has_right_reverse_pen': has_right,
                'should_confirm': has_right,
                'at_tail': j >= M - 2, 'bar': pens[j][0]}
    st = seg_start
    if st is None and ctx is not None:
        st = ctx[3].get(j, 0)
    r = _scan(pens, _seg_dir_of(pens, j), 0 if st is None else st)
    els = [{'hi': x['hi'], 'lo': x['lo'], 'bar': x['bar'],
            'merged': x.get('merged', False)} for x in r['seq']]
    has_right = bool(r['found'] and r['c'] is not None)
    missing = None
    if not r['found']:
        missing = REASON['missing_right']
    elif r['b'] is not None and r['b']['j'] >= M - 2:
        missing = REASON['missing_right']
    return {'n_elements': len(els), 'elements': els, 'missing': missing,
            'has_right_reverse_pen': has_right,
            'should_confirm': has_right,
            'at_tail': r['found'] and r['b'] is not None and r['b']['j'] == M - 1,
            'bar': (r['b'] or {}).get('bar')}


def check_price_source(rows, bar, given, want, ndigits=2):
    """价格与端点 bar 同源校验（2026-11-04 用户裁定，容差 0）。

    want ∈ {'low','high'}：跌链端底取 low、涨链端顶取 high（不复权）。
    返回 dict(ok, bar, given, bar_low, bar_high, delta, reason)。
    """
    if bar is None or not (0 <= int(bar) < len(rows)):
        return {'ok': False, 'bar': bar, 'given': given, 'bar_low': None, 'bar_high': None,
                'delta': None, 'reason': REASON['price'] + '（bar 越界）'}
    row = rows[int(bar)]
    got = row.get('l' if want == 'low' else 'h')
    ok = (given is not None and got is not None
          and round(float(given), ndigits) == round(float(got), ndigits))
    delta = None if (given is None or got is None) else round(float(given) - float(got), 4)
    return {'ok': bool(ok), 'bar': int(bar), 'given': given,
            'bar_low': row.get('l'), 'bar_high': row.get('h'),
            'delta': delta,
            'reason': None if ok else REASON['price'] +
            '（给定价 %s / bar#%s 的 low=%s / high=%s）' % (given, bar, row.get('l'), row.get('h'))}


def classify(pens, j, level='seg', ctx=None, rows=None):
    """单点判定：j = 笔序号；None = 该 bar 不是笔端点。→ dict(legal/reason/kind/detail)

    2026-11-04 拒因精度：`rows` 只用于把「尾部仍处包含关系」的拒因标成
    `包含关系未完成（分型待定）`，**不放宽任何一条**（分型待定一律不放行）。
    """
    if j is None:
        return {'legal': False, 'reason': REASON['not_bi'], 'kind': None,
                'detail': '该 bar 不在任何笔端点上（过路 bar）'}
    if ctx is None:
        sg, bl, smap, sstart, _ = legal_sets(pens)
    else:
        sg, bl, smap, sstart = ctx[0], ctx[1], ctx[2], ctx[3]
    tail_inc = bars_tail_inclusion(rows) if rows is not None else False
    p = smap.get(j)
    if level == 'bi':
        # 2026-11-04 用户裁定：不再用 j>=M-1 或 p['kind'] 标签做位置捷径；
        # 合法性只由 feature_seq_confirm 的分型判定输出，证据由 endpoint_evidence 提供。
        ok, reason, els, gap, sc = feature_seq_confirm(pens, _seg_dir_of(pens, j), j, 'bi',
                                                       rows=rows)
        ev = endpoint_evidence(pens, j, 'bi')
        if not ok:
            return {'legal': False, 'reason': reason,
                    'kind': (p or {}).get('kind') or 'tail_last',
                    'detail': '笔级分型未成立：三元素 %d/3，缺 %s' %
                              (ev['n_elements'], ev['missing'] or '—'),
                    'evidence': ev}
        return {'legal': True, 'reason': None, 'kind': 'bi',
                'detail': '笔级分型已确认', 'evidence': ev}
    if p is not None:
        if p['kind'] in ('confirmed', 'gap_confirmed'):
            return {'legal': True, 'reason': None, 'kind': p['kind'],
                    'detail': ('缺口后二次确认通过' if p['kind'] == 'gap_confirmed' else '分型确认')}
        if p['kind'] == 'gap_pending':
            return {'legal': False, 'reason': REASON['gap'], 'kind': 'gap_pending',
                    'detail': '分型已成立但前两元素有缺口，未获二次确认'}
        if p['kind'] == 'head':
            return {'legal': False, 'reason': REASON['head'], 'kind': 'head',
                    'detail': '首端点无分型产生'}
        # 2026-11-04 P1：tail_fill / tail_last / tail_unconfirmed 三个位置分支已删除。
        # 这三类不再凭标签直接判死，统一由 feature_seq_confirm 的分型判定输出；
        # 标签只作证据里的 seg_kind 保留。
    ok, reason, seq, gap, sc = feature_seq_confirm(
        pens, _seg_dir_of(pens, j), j, 'seg', seg_start=sstart.get(j, 0), rows=rows)
    ev = endpoint_evidence(pens, j, 'seg', ctx, seg_start=sstart.get(j, 0))
    return {'legal': bool(ok), 'reason': reason, 'kind': (p or {}).get('kind') or 'bi_only',
            'detail': ('段级分型已确认' if ok else '段级分型未成立：三元素 %d/3，缺 %s' %
                       (ev['n_elements'], ev['missing'] or '—')),
            'evidence': ev}

