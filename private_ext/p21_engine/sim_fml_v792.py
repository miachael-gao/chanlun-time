# -*- coding: utf-8 -*-
"""逐行仿真 FML_v7.92_逐根选股.txt 的链端口逻辑(不复用scan analyze), 定位零选中问题"""
import json, math, sys, io, os
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from chan_bi_fml import build_bi_fml


def ang_int(t):
    if t <= 0: return 0
    r = float(int(math.floor(math.sqrt(abs(t - 1.0)) / 1.732 + 0.5)))
    if r < 1: r = 1.0
    rs = 3.0 * (r * r - r)
    return float(int(math.floor((t - rs) / (6.0 * r) * 360.0)))


def LF6D(T1, T2):
    if T1 <= 0 or T2 <= 0: return 999
    D = abs(ang_int(T1) - ang_int(T2))
    if D > 180: D = 360 - D
    D = D - 90 * int(math.floor(D / 90.0))
    if D > 45: D = 90 - D
    return D


def LF6(T1, T2, tol):
    return LF6D(T1, T2) <= tol


def fml_chain(rows, ZN=60, WIN=30, TOL=5, MINP=100, WIN1500=1500, SEG=2, verbose=True, mutex=True):
    N = len(rows)
    H = [r['h'] for r in rows]; L = [r['l'] for r in rows]; D = [r['d'] for r in rows]
    Hi = lambda p: H[N - 1 - p]; Lo = lambda p: L[N - 1 - p]; Da = lambda p: D[N - 1 - p]
    if N < 2 * ZN + 5:
        return 'N太小'
    末位 = N - 1
    史高价 = 0.0; 史最高位 = 0; 史低价 = 9e8; 史最低位 = 0
    低24价 = 低25价 = 低26价 = 9e8; 高24价 = 高25价 = 高26价 = 0.0
    位低24 = 位低25 = 位低26 = 位高24 = 位高25 = 位高26 = 999999
    pp = 0
    while pp <= 末位:
        if Hi(pp) >= 史高价: 史高价 = Hi(pp); 史最高位 = pp
        if Lo(pp) <= 史低价: 史低价 = Lo(pp); 史最低位 = pp
        年号 = int(Da(pp)[:4])
        if 年号 == 2024:
            if Lo(pp) < 低24价: 低24价 = Lo(pp); 位低24 = pp
            if Hi(pp) > 高24价: 高24价 = Hi(pp); 位高24 = pp
        if 年号 == 2025:
            if Lo(pp) < 低25价: 低25价 = Lo(pp); 位低25 = pp
            if Hi(pp) > 高25价: 高25价 = Hi(pp); 位高25 = pp
        if 年号 == 2026:
            if Lo(pp) < 低26价: 低26价 = Lo(pp); 位低26 = pp
            if Hi(pp) > 高26价: 高26价 = Hi(pp); 位高26 = pp
        pp += 1
    d1起位 = 史最高位; u1起位 = 史最低位
    d2存在 = False; d2起位 = 999999; d2价 = 0.0
    if 史最高位 >= 1:
        pp = 0
        while pp <= 史最高位 - 1:
            if Hi(pp) > d2价: d2价 = Hi(pp); d2起位 = pp
            pp += 1
        d2存在 = True
    u2存在 = False; u2起位 = 999999; u2价 = 9e8
    if 史最低位 >= 1:
        pp = 0
        while pp <= 史最低位 - 1:
            if Lo(pp) < u2价: u2价 = Lo(pp); u2起位 = pp
            pp += 1
        u2存在 = True
    d3价 = 0.0; d3起位 = 0; pp = 0
    while pp < WIN1500 and pp <= 末位:
        if Hi(pp) >= d3价: d3价 = Hi(pp); d3起位 = pp
        pp += 1
    u3价 = 9e8; u3起位 = 0; pp = 0
    while pp < WIN1500 and pp <= 末位:
        if Lo(pp) <= u3价: u3价 = Lo(pp); u3起位 = pp
        pp += 1
    跌终2价 = 9e8; 跌终2位 = 0; pp = 0
    while pp < 400 and pp <= 末位:
        if Lo(pp) <= 跌终2价: 跌终2价 = Lo(pp); 跌终2位 = pp
        pp += 1
    涨终2价 = 0.0; 涨终2位 = 0; pp = 0
    while pp < 400 and pp <= 末位:
        if Hi(pp) >= 涨终2价: 涨终2价 = Hi(pp); 涨终2位 = pp
        pp += 1
    K低 = 150
    for thr, k in [(10, 10), (20, 20), (30, 30), (60, 60), (90, 90), (120, 120)]:
        if 跌终2位 < thr: K低 = k
    K高 = 150
    for thr, k in [(10, 10), (20, 20), (30, 30), (60, 60), (90, 90), (120, 120)]:
        if 涨终2位 < thr: K高 = k
    跌aw = 999999; 涨aw = 999999; pp = 0
    while pp <= N - 1 - 2 * ZN:
        枢位 = 末位 - pp
        成立低 = True; kk = pp + 1
        while kk <= pp + 2 * ZN:
            if Lo(末位 - kk) <= Lo(枢位): 成立低 = False; break
            kk += 1
        if 成立低:
            信号位 = 末位 - (pp + ZN)
            if 信号位 >= K低: 跌aw = 枢位
        成立高 = True; kk = pp + 1
        while kk <= pp + 2 * ZN:
            if Hi(末位 - kk) >= Hi(枢位): 成立高 = False; break
            kk += 1
        if 成立高:
            信号位 = 末位 - (pp + ZN)
            if 信号位 >= K高: 涨aw = 枢位
        pp += 1
    if verbose:
        print('  d1=%d d2=%d d3=%d 跌终2=%d 位低25=%d 位低24=%d 跌aw=%d 位低26=%d' % (d1起位, d2起位, d3起位, 跌终2位, 位低25, 位低24, 跌aw, 位低26))
        print('  u1=%d u2=%d u3=%d 涨终2=%d 位高25=%d 位高24=%d 涨aw=%d 位高26=%d' % (u1起位, u2起位, u3起位, 涨终2位, 位高25, 位高24, 涨aw, 位高26))

    def 跌链(起位, tag):
        mm = 9e8; 区间位 = 0; pp = 0
        while pp <= 起位:
            if Lo(pp) <= mm: mm = Lo(pp); 区间位 = pp
            pp += 1
        终1 = 999999; 档 = '无'
        for nm, vv in [('区间最低', 区间位), ('年低25', 位低25), ('年低24', 位低24), ('aw', 跌aw), ('年低26', 位低26)]:
            if 终1 != 999999: break
            if (起位 > vv) and (vv > 跌终2位):
                mm2 = 9e8; pp = vv
                while pp <= 起位:
                    if Lo(pp) < mm2: mm2 = Lo(pp)
                    pp += 1
                if Lo(vv) == mm2: 终1 = vv; 档 = nm
        T1 = 起位 - 终1; T2 = 起位 - 跌终2位
        gate = (T1 >= MINP) and (T2 >= MINP) and ((终1 - 跌终2位) >= 20) and (跌终2位 < WIN) and ((起位 - 跌终2位) > 1) and (终1 < 900000)
        dev = min(LF6D(T1, T2), LF6D(T1, T2 - 1), LF6D(T1, T2 + 1)) if gate else 999
        中 = gate and (LF6(T1, T2, TOL) or LF6(T1, T2 - 1, TOL) or LF6(T1, T2 + 1, TOL))
        if verbose: print('  %s: 档=%s 终1=%d T1=%d T2=%d gate=%s dev=%d raw中=%s' % (tag, 档, 终1, T1, T2, gate, dev, 中))
        return 中, 终1

    def 涨链(起位, tag):
        mm = 0.0; 区间位 = 0; pp = 0
        while pp <= 起位:
            if Hi(pp) >= mm: mm = Hi(pp); 区间位 = pp
            pp += 1
        终1 = 999999; 档 = '无'
        for nm, vv in [('区间最高', 区间位), ('年高25', 位高25), ('年高24', 位高24), ('aw', 涨aw), ('年高26', 位高26)]:
            if 终1 != 999999: break
            if (起位 > vv) and (vv > 涨终2位):
                mm2 = 0.0; pp = vv
                while pp <= 起位:
                    if Hi(pp) > mm2: mm2 = Hi(pp)
                    pp += 1
                if Hi(vv) == mm2: 终1 = vv; 档 = nm
        T1 = 起位 - 终1; T2 = 起位 - 涨终2位
        gate = (T1 >= MINP) and (T2 >= MINP) and ((终1 - 涨终2位) >= 20) and (涨终2位 < WIN) and ((起位 - 涨终2位) > 1) and (终1 < 900000)
        dev = min(LF6D(T1, T2), LF6D(T1, T2 - 1), LF6D(T1, T2 + 1)) if gate else 999
        中 = gate and (LF6(T1, T2, TOL) or LF6(T1, T2 - 1, TOL) or LF6(T1, T2 + 1, TOL))
        if verbose: print('  %s: 档=%s 终1=%d T1=%d T2=%d gate=%s dev=%d raw中=%s' % (tag, 档, 终1, T1, T2, gate, dev, 中))
        return 中, 终1

    d1中, d1终1 = 跌链(d1起位, 'd1')
    d2中, d2终1 = 跌链(d2起位, 'd2') if d2存在 else (False, 999999)
    d3raw, d3终1 = 跌链(d3起位, 'd3')
    # mutex=True(选股口径): d3 与 d1/d2 互斥去重; mutex=False(诊断口径): 放宽互斥, 六链全部参与共振汇聚
    d3中 = d3raw if not mutex else (d3raw and (d3起位 != d1起位) and (d3起位 != d2起位) and (not d1中) and (not d2中))
    u1中, u1终1 = 涨链(u1起位, 'u1')
    u2中, u2终1 = 涨链(u2起位, 'u2') if u2存在 else (False, 999999)
    u3raw, u3终1 = 涨链(u3起位, 'u3')
    u3中 = u3raw if not mutex else (u3raw and (u3起位 != u1起位) and (u3起位 != u2起位) and (not u1中) and (not u2中))
    kt, _ = build_bi_fml(H, L)

    def 严格边(中, 终1, tag):
        if not 中: return False
        pp = max(0, 终1 - SEG); qq = min(末位, 终1 + SEG); ok = False
        while pp <= qq:
            if kt[N - 1 - pp] in (1, -1): ok = True; break
            pp += 1
        if verbose: print('  %s 严格边=%s' % (tag, ok))
        return ok

    hits = []
    for tag, 中, 终1, 起位 in [('d1', d1中, d1终1, d1起位), ('d2', d2中, d2终1, d2起位), ('d3', d3中, d3终1, d3起位),
                              ('u1', u1中, u1终1, u1起位), ('u2', u2中, u2终1, u2起位), ('u3', u3中, u3终1, u3起位)]:
        if 严格边(中, 终1, tag):
            hits.append({'链': tag, '起位': 起位, '终1': 终1,
                         '起idx': N - 1 - 起位, '终1idx': N - 1 - 终1})
    # 六起点池候选(不论是否命中), 供 diag_stock 兜底选主原点
    pool = []
    for tag, 起位 in [('d1', d1起位), ('d2', d2起位), ('d3', d3起位),
                      ('u1', u1起位), ('u2', u2起位), ('u3', u3起位)]:
        if 起位 < 999999:
            pool.append({'链': tag, '起位': 起位, '起idx': N - 1 - 起位})
    return {'选中': bool(hits), 'hits': hits, 'pool': pool}


CACHE = os.environ.get("CHANLUN_CACHE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "_cache_cyb"))
if __name__ == '__main__':
    for code in ['sz_002855', 'sz_300573', 'sz_300909', 'sz_300354']:
        rows = json.load(open(os.path.join(CACHE, code + '.json'), encoding='utf-8'))
        print(code, 'N=', len(rows))
        print(' =>', fml_chain(rows)['hits'])
