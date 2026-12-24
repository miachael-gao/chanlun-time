# -*- coding: utf-8 -*-
"""
平行价格（E1/终1 取点）—— 用户 2026-11-03 定稿口径

适用范围（硬约束）:
  - 只作用于 **B链 / C链的「终1(E1)」取点**；终2 一律不用本规则
    （终2 必须严格区间极值 + 创新低/新高）。
  - 与 v7.92「形态边 ε=0 严格等于区间极值」分层，不进入选股过滤。
  - 默认关闭（上层参数 parallel_price=False）：关闭时上层完全走原逻辑，
    本模块不会被调用，返回值与改动前逐字节一致。

规则（逐字照定稿）:
    对同向相邻极值 (cur, cj)，cj 更晚：
      低点：cj.p <  cur.p*(1-tol)                          → 替换 cur=cj（明显更极端）
            否则 cj.p <= cur.p*(1+tol) 且 cj.i > cur.i     → 替换 cur=cj（容差内取更晚）
      高点：cj.p >  cur.p*(1+tol)                          → 替换 cur=cj
            否则 cj.p >= cur.p*(1-tol) 且 cj.i > cur.i     → 替换 cur=cj
    「取更晚」只在 cj.i - cur.i < window 根时允许；超窗则各算各的点（不合并不替换）。
    「明显更极端」一支不受窗口限制（跌 40 根后的真新低必须被承认）。
    只对同方向（同为高点 / 同为低点）相邻极值生效。

来源语义参考: 复核工具v2.4.py L98-113（交替宽松）、六方周期选股_最终版.py L180、
_verify_18stocks.py L29/L35-36；以本模块 docstring 的定稿口径为准。
"""
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
from lf6_core import dev_strict   # noqa: E402

TOL = 0.005      # 平行价格容差 0.5%
WINDOW = 100     # 同价合并时间窗（bar 索引差，严格 < 100）
LOCAL_N = 3      # bar 级局部极值判定半径（±N 根）


def _more_extreme(typ, p_new, p_cur, tol):
    """cj 明显比 cur 更极端（不受窗口限制）"""
    if typ == 'L':
        return p_new < p_cur * (1.0 - tol)
    return p_new > p_cur * (1.0 + tol)


def _parallel(typ, p_new, p_cur, tol):
    """cj 价格落在 cur 的 ±tol 容差带内（同价水平）"""
    if typ == 'L':
        return p_new <= p_cur * (1.0 + tol)
    return p_new >= p_cur * (1.0 - tol)


def _same_level(p_new, p_cur, tol):
    """补点专用: 价格严格落在 cur 的 [p*(1-tol), p*(1+tol)] 双侧带内"""
    return abs(p_new - p_cur) <= p_cur * tol


def dedup_parallel(extremes, tol=TOL, window=WINDOW):
    """同向相邻极值去重（平行价格规则）

    输入: [(idx, 'H'|'L', price), ...]
    返回: (kept, traces)
      kept   = 去重后的极值序列（按 idx 升序）
      traces = [{'from_idx','to_idx','reason':'extreme'|'later_within_tol'}, ...]
    按型分组各自按时间序处理（只对同方向相邻极值生效）。
    """
    pts_all = sorted([(int(i), str(t), float(p)) for i, t, p in extremes], key=lambda x: x[0])
    kept, traces = [], []
    for typ in ('L', 'H'):
        pts = [x for x in pts_all if x[1] == typ]
        i = 0
        while i < len(pts):
            cur = pts[i]
            j = i + 1
            while j < len(pts):
                cj = pts[j]
                d = cj[0] - cur[0]
                if _more_extreme(typ, cj[2], cur[2], tol):
                    traces.append({'from_idx': cur[0], 'to_idx': cj[0], 'reason': 'extreme'})
                    cur = cj
                    j += 1
                elif d < window and _parallel(typ, cj[2], cur[2], tol):
                    traces.append({'from_idx': cur[0], 'to_idx': cj[0],
                                   'reason': 'later_within_tol'})
                    cur = cj
                    j += 1
                else:
                    break          # 超窗或不同价水平 ⇒ 各算各的点
            kept.append(cur)
            i = j
    kept.sort(key=lambda x: x[0])
    return kept, traces


def is_bar_extreme(rows, i, typ, n=LOCAL_N):
    """bar i 是否为 ±n 根内的同型局部极值（高点取 h 最大 / 低点取 l 最小）"""
    lo = max(0, i - n)
    hi = min(len(rows) - 1, i + n)
    if typ == 'H':
        return rows[i]['h'] == max(rows[j]['h'] for j in range(lo, hi + 1))
    return rows[i]['l'] == min(rows[j]['l'] for j in range(lo, hi + 1))


def supplement_parallel(rows, extremes, tol=TOL, window=WINDOW, hi=None, local_n=LOCAL_N):
    """为既有结构候选补「平行价格」候选（仅补同价一支，不连环扩展）

    对每个既有极值 cur：在其后 window 根内，找最近的同型 bar 级局部极值，
    若其价格落在 cur 的 ±tol 容差带内 ⇒ 作为平行价格补点加入。
    说明: 只补最邻近的一个、且只补「同价」一支；「明显更极端」一支由
    :func:`dedup_parallel` 处理（要求该点本已在候选序列中），
    避免沿下跌序列一路漂移到全局最低点、把 E1 拉离结构候选。
    """
    if hi is None:
        hi = len(rows) - 1
    out = [(int(i), str(t), float(p)) for i, t, p in extremes]
    seen = {x[0] for x in out}
    for (i, typ, p) in list(out):
        end = min(hi, i + window - 1)
        for j in range(i + 1, end + 1):
            if not is_bar_extreme(rows, j, typ, local_n):
                continue
            pj = rows[j]['h'] if typ == 'H' else rows[j]['l']
            if _same_level(pj, p, tol):
                if j not in seen:
                    seen.add(j)
                    out.append((j, typ, pj))
                break
    out.sort(key=lambda x: x[0])
    return out


def e1_candidates(rows, candidates, e2=None, tol=TOL, window=WINDOW, enabled=False):
    """E1 候选池（严格小于 e2）: 结构性候选 [+ 平行价格补点] → 去重

    enabled=False 时原样返回（不做任何补点/替换）—— 默认关闭路径。
    返回 (kept, traces)
    """
    cands = [(int(i), str(t), float(p)) for i, t, p in candidates
             if (e2 is None or i < e2)]
    if not enabled:
        return sorted(cands, key=lambda x: x[0]), []
    hi = (e2 - 1) if e2 is not None else None
    cands = supplement_parallel(rows, cands, tol=tol, window=window, hi=hi)
    return dedup_parallel(cands, tol=tol, window=window)


def pick_e1(rows, oj, candidates, e2=None, tol=TOL, window=WINDOW, enabled=False):
    """在给定候选极值上应用平行价格规则，选出一个 E1

    参数:
      rows       K 线行序列
      oj         起点 idx
      candidates [(idx,'H'|'L',price)]，须为同一方向（引擎按型分组传入）
      e2         终2 idx；给定则按 T2±1 窗最小 dev 选锚（与 solve_segment 同口径）
      enabled    平行价格开关；False(默认) 完全走原逻辑（argmin dev）
    返回: {'E1','typ','price','t1','t2','dev','dev_win','traces'}；无候选返回 None
    """
    typ = str(candidates[0][1]) if candidates else None
    kept, traces = e1_candidates(rows, candidates, e2=e2, tol=tol, window=window,
                                 enabled=enabled)
    if not kept:
        return None
    if e2 is not None:
        t2 = e2 - oj

        def _win_dev(c):
            t1 = c[0] - oj
            return min(dev_strict(t1, t2 - 1), dev_strict(t1, t2), dev_strict(t1, t2 + 1))

        best = min(kept, key=lambda c: (_win_dev(c), c[0]))
        d_win = _win_dev(best)
        d_str = dev_strict(best[0] - oj, t2)
    else:
        # 无终2: 取价格最极端者（低点取最低 / 高点取最高）
        best = min(kept, key=lambda c: c[2]) if typ == 'L' else max(kept, key=lambda c: c[2])
        t2, d_win, d_str = None, None, None
    return {'E1': best[0], 'typ': best[1], 'price': best[2], 't1': best[0] - oj,
            't2': t2, 'dev': d_str, 'dev_win': d_win, 'traces': traces}
