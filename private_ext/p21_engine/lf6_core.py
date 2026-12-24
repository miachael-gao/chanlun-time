# -*- coding: utf-8 -*-
"""
六方中枢双边交叉核验 - 固定口径纯函数库
规则库 10.4 / 8b.4 口径; 价格刻度原始浮点直传, IntPart(floor) 只在 ang 内部
"""
import math


def norm_c(c):
    """A/C 归一化: C<1 x100, C>100 /100"""
    if c < 1:
        return c * 100
    if c > 100:
        return c / 100
    return c


def ang(t):
    """六方角; 返回 (angle, r). rs=3(r^2-r) 不加1"""
    r = max(1, math.floor(math.sqrt(abs(t - 1)) / 1.732 + 0.5))
    rs = 3 * (r * r - r)
    return math.floor((t - rs) / (6 * r) * 360), r


def dev(a, b):
    """mod90 偏差级联; <=5 同质"""
    d = abs(a - b)
    if d > 180:
        d = 360 - d
    d = d - 90 * math.floor(d / 90)
    if d > 45:
        d = 90 - d
    return d


def dev_strict(t1, t2):
    """严格档: 只对 t1,t2 取角"""
    return dev(ang(t1)[0], ang(t2)[0])


def dev_window(t1, t2, tol=1):
    """窗口档: t1/t2 各 ±tol 最小 dev (FML LF6(T1,T2±1) 对应)"""
    return min(
        dev(ang(t1 + d1)[0], ang(t2 + d2)[0])
        for d1 in range(-tol, tol + 1)
        for d2 in range(-tol, tol + 1)
    )


# ---- 价格刻度 (输出为时间刻度, 即周期点 x100) ----
def tq(c):
    """A链 period-1 唯一刻度, 涨跌同式"""
    c = norm_c(c)
    return 50 * (math.sqrt(4 * c + 1) + 1)


def th(c):
    """C链 period-2 跌刻度 (+1式) = -100*beta1"""
    c = norm_c(c)
    return 50 * (math.sqrt(4 * c - 3) + 1)


def tl(c):
    """C链 period-2 涨刻度 (-1式) = 100*beta2"""
    c = norm_c(c)
    return 50 * (math.sqrt(4 * c - 3) - 1)


# ---- 平方反演 (时间刻度 -> 归一化价格) ----
def c_from_tq(t):
    """Tq 刻由 t 求 C 值：((t/50-1)^2-1)/4。"""
    return ((t / 50 - 1) ** 2 - 1) / 4


def c_from_th(t):
    """Th 刻由 t 求 C 值：((t/50-1)^2+3)/4。"""
    return ((t / 50 - 1) ** 2 + 3) / 4


def c_from_tl(t):
    """Tl 刻由 t 求 C 值：((t/50+1)^2+3)/4。"""
    return ((t / 50 + 1) ** 2 + 3) / 4


def strength(pa, pb, side="high"):
    """
    力度标尺: 后点 pb 相对前点 pa 的同质基准价 P* 强弱
    side='high' 两高比Th(+强/-弱, 顶背驰倾向); side='low' 两低比Tl(+弱/-强, 底背驰倾向)
    返回 dict(dev严格, dev窗口, T*, P*, 力度%)
    """
    fscale, finv = (th, c_from_th) if side == "high" else (tl, c_from_tl)
    ta, tb = fscale(pa), fscale(pb)
    aa, _ = ang(ta)
    _, rb = ang(tb)
    rs = 3 * (rb * rb - rb)
    span = 6 * rb
    step = span / 4
    base = rs + (aa % 90) / 360 * span
    cands = [base + k * step for k in range(-2, 6) if rs <= base + k * step <= rs + span]
    t_star = min(cands, key=lambda x: abs(x - tb))
    p_star = finv(t_star)
    return {
        "dev": dev_strict(ta, tb),
        "dev_win": dev_window(ta, tb),
        "T1": ta, "T2": tb, "Tstar": t_star,
        "Pstar": p_star,
        "strength_pct": (pb - p_star) / p_star * 100,
    }


def forward_windows(p_scale, ref_span, start_idx, dates, limit=4):
    """
    结构区间套候选时间窗: p 的刻度角在 ref_span 之后各圈的同角季度落点
    返回 [(bar差, 日期, dev窗口), ...] 按时间升序, 由调用方叠加形态门
    """
    target_a, _ = ang(p_scale)
    out = []
    t = ref_span + 1
    while len(out) < limit and t < len(dates):
        if dev_window(t, p_scale) <= 5:
            j = start_idx + t
            if 0 <= j < len(dates):
                out.append((t, dates[j], dev_window(t, p_scale)))
        t += 1
    return out


if __name__ == "__main__":
    # 自检 (300102 锚定值)
    assert abs(tq(9.0) - 354.138) < 0.01
    assert abs(th(9.0) - 337.228) < 0.01
    assert abs(tl(9.0) - 237.228) < 0.01
    assert abs(th(9.0) - tl(9.0) - 100) < 1e-9
    assert abs(c_from_tq(tq(9.0)) - 9.0) < 1e-9
    assert abs(c_from_th(th(9.0)) - 9.0) < 1e-9
    assert abs(c_from_tl(tl(9.0)) - 9.0) < 1e-9
    assert dev_strict(828, 354) <= 5
    s = strength(10.18, 8.29, "high")
    assert abs(s["strength_pct"]) < 1.0, s
    print("lf6_core self-test OK")
    print("Tq9=%.2f Th9=%.2f Tl9=%.2f | dev(828,354)=%d | 8.29vs10.18力度=%+.1f%%"
          % (tq(9), th(9), tl(9), dev_strict(828, 354), s["strength_pct"]))
