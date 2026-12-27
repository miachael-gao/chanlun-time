# -*- coding: utf-8 -*-
"""缠中说禅严格中枢扫描（结构层 chan.py 通用对象版，2026-12-27 用户选 A）。

输入: 按时间排列、方向交替的 CBi/CSeg 对象列表（需提供 _low()/_high()/
      is_up()/get_begin_klu()/get_end_klu()/is_sure）。
口径与数字层 chan_struct.cen_strict 完全一致:
  1) 段数 >= 4 时首段作进入段，从第 2 段起扫；只有 3 段走势才从第 1 段起扫；
  2) 连续 3 段(A,B,C)重叠成中枢，A/C 同向为中枢形成方向；
     ZD=max(d1,d2), ZG=min(g1,g2), ZD<ZG 才成立；
  3) Z 走势段 = 与形成方向一致的段；GG=max(gn), DD=min(dn), n 遍历中枢内所有 Z 段；
  4) 延伸当且仅当后续 Z 段区间 [dn,gn] 与 [ZD,ZG] 有重叠(含边界)，ZD/ZG 固定不变；
  5) 出现 gn<ZD 或 dn>ZG 的 Z 段即结束，下一中枢从该 Z 段起扫。
返回 list[dict]，同时带 zd/zg/dd/gg 与 vendor 兼容键 low/high/peak_low/peak_high。
"""


def _klu_idx(item, end=False):
    try:
        klu = item.get_end_klu() if end else item.get_begin_klu()
        return int(klu.idx) if klu is not None else None
    except Exception:
        return None


def canonical_zs_from_items(items):
    items = list(items or [])
    n = len(items)
    if n < 3:
        return []
    m = n
    lows = [float(it._low()) for it in items]
    highs = [float(it._high()) for it in items]
    dirs = []
    for it in items:
        try:
            up = bool(it.is_up())
        except Exception:
            up = float(it.get_end_val()) > float(it.get_begin_val())
        dirs.append(1 if up else -1)
    k = 1 if m >= 4 else 0  # v7.97o 口径：段数>=4 首段作进入段跳过；仅3段从第1段起扫
    out = []
    while k + 2 < m:
        d = dirs[k]
        if dirs[k + 2] != d:          # A/C 必须同向（Z 走势段）
            k += 1
            continue
        zd = max(lows[k], lows[k + 2])
        zg = min(highs[k], highs[k + 2])
        if zd >= zg:
            k += 1
            continue
        dd = min(lows[k], lows[k + 2])
        gg = max(highs[k], highs[k + 2])
        z = k + 2
        nxt = None
        j = z + 2
        while j < m:
            if dirs[j] != d:
                j += 1
                continue
            if lows[j] > zg or highs[j] < zd:
                nxt = j
                break
            dd = min(dd, lows[j])
            gg = max(gg, highs[j])
            z = j
            j += 2
        bk, ek = _klu_idx(items[k]), _klu_idx(items[z], end=True)
        out.append({
            'k': k, 'last': z + 1, 'segs': z - k + 1,
            'zd': zd, 'zg': zg, 'dd': dd, 'gg': gg,
            'low': zd, 'high': zg, 'peak_low': dd, 'peak_high': gg,
            'raw_start': bk, 'raw_end': ek,
            'begin_klu': items[k].get_begin_klu(),
            'end_klu': items[z].get_end_klu(),
            'is_sure': bool(getattr(items[z], 'is_sure', True)),
        })
        if nxt is None:
            break
        k = nxt
    return out
