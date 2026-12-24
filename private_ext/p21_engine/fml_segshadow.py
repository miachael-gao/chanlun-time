# -*- coding: utf-8 -*-
"""FML 交易师段构造（17 号）的影子实现，仅用于基座对拍，未接入生产调用。

来源：work/fml_v792_review 17 号公式逐行转写（与 fml_seg_sim.py 同源）。
只做基座段构造：build_pen_arrays + scan_segments + collect_left，
不含 18 号/69 号的 6.x 端点修正。

对外：
    fml_raw_segments(pens) -> (段起, 段终, 段向, 段计数, 笔位, 笔价, 笔型)
    fml_seg_objects(pens)  -> [FmlSeg]，属性兼容 _run_seg_list 返回对象
"""
from collections import defaultdict
from typing import List, Tuple

from p21_engine.chan_segseg import _make_klc

LAST_STATS = {}
def build_pen_arrays(ends):
    """笔端点 -> 笔位/笔价/笔型（公式 1) 1.1 2) 段）。"""
    笔位 = []
    笔价 = []
    笔型 = []
    for bar, kind, price in ends:
        笔位.append(int(bar))
        笔价.append(float(price))
        笔型.append(1 if kind == "H" else -1)

    # 1.1 切断收尾：严格交替（同向保留更极端）
    位w, 价w, 型w = [], [], []
    写数 = 0
    for 读i in range(len(笔位)):
        型i, 价i, 位i = 笔型[读i], 笔价[读i], 笔位[读i]
        if 写数 == 0:
            位w.append(位i); 价w.append(价i); 型w.append(型i); 写数 = 1
        else:
            型p, 价p = 型w[写数 - 1], 价w[写数 - 1]
            if 型i == 型p:
                if (型i == 1 and 价i >= 价p) or (型i == -1 and 价i <= 价p):
                    位w[写数 - 1] = 位i; 价w[写数 - 1] = 价i
            else:
                if (型i == 1 and 价i > 价p) or (型i == -1 and 价i < 价p):
                    位w.append(位i); 价w.append(价i); 型w.append(型i); 写数 += 1
    笔位, 笔价, 笔型 = 位w, 价w, 型w
    笔总数 = 写数 - 1        # 公式 L766

    笔向 = [0] * max(笔总数, 0)
    笔高 = [0.0] * max(笔总数, 0)
    笔低 = [0.0] * max(笔总数, 0)
    for i in range(笔总数):
        # L773-778：笔型=-1(底) -> 笔向=1(上涨笔)；否则 -1
        笔向[i] = 1 if 笔型[i] == -1 else -1
        笔高[i] = max(笔价[i], 笔价[i + 1])
        笔低[i] = min(笔价[i], 笔价[i + 1])
    return 笔位, 笔价, 笔型, 笔向, 笔高, 笔低, 笔总数


# ---------------------------------------------------------------- 第 3 段
def scan_segments(笔位, 笔价, 笔型, 笔向, 笔高, 笔低, 笔总数, log=None):
    """公式 3) 段构造主扫描，严格按 While/If 逐行转写。"""
    LAST_STATS.clear()
    LAST_STATS.update({"treat": 0, "t2": 0, "t2_feat": None, "停": None, "起根序列": []})
    段起 = defaultdict(int)
    段终 = defaultdict(int)
    段向 = defaultdict(int)
    段确 = defaultdict(int)
    段计数 = 0
    起根 = 0
    停 = 0
    扫描根 = 0

    # 跨根持久且只初始化一次的赛旗（公式 L162/167：U旗(1), D旗(1)）
    U旗 = 1
    D旗 = 1
    下一根 = 0
    出特征 = -1

    def addseg(起, 终, 向, 确):
        nonlocal 段计数
        段起[段计数] = 起; 段终[段计数] = 终
        段向[段计数] = 向; 段确[段计数] = 确
        段计数 += 1
        if log is not None:
            log.append((段计数 - 1, 起, 终, 向, 确))

    while 起根 <= 笔总数 - 1 and 停 == 0:                      # L790
        扫描根 += 1
        LAST_STATS["起根序列"].append(起根)
        if 扫描根 > 20000:
            停 = 1
            LAST_STATS["停"] = "扫描根上限"

        末向 = 0
        if 段计数 > 0:
            末向 = 段向[段计数 - 1]

        U起 = 0; U终 = -1; U空 = 1; U0起 = -1; U1起 = -1; U2起 = -1
        D起 = 0; D终 = -1; D空 = 1; D0起 = -1; D1起 = -1; D2起 = -1

        笔i = 起根
        出特征 = -1

        while 笔i <= 笔总数 - 1:                                # L804
            # ============ 下跌笔 -> UP 特征序列 ============ L807
            if 笔向[笔i] == -1 and 末向 != 1:
                if U空 == 1:                                    # L809
                    U起 = 笔i; U终 = 笔i; U空 = 0
                else:
                    U终 = 笔i

                U得 = 0; U重 = 1
                while U重 == 1:                                 # L818
                    U重 = 0
                    U0起 = -1; U1起 = -1; U2起 = -1
                    笔t = U起
                    while 笔t <= U终:                           # L823
                        结R = 0
                        # ---------- RAWADD UP(笔t) ---------- L827
                        if U0起 < 0:
                            U0起 = 笔t; U0终 = 笔t
                            U0高 = 笔高[笔t]; U0低 = 笔低[笔t]; U0向 = 1
                        else:
                            if U1起 < 0:                        # L831
                                H = 笔高[笔t]; L = 笔低[笔t]
                                if U0高 >= H and U0低 <= L:
                                    差D = 0
                                else:
                                    if U0高 <= H and U0低 >= L:
                                        差D = 5
                                    else:
                                        if U0高 > H and U0低 > L:
                                            差D = -1
                                        else:
                                            差D = 1
                                if 差D != 0:
                                    U1起 = 笔t; U1终 = 笔t
                                    U1高 = H; U1低 = L; U1分 = 0; U1缺 = 0
                                    if U1高 < U0高:
                                        结R = 2
                                else:
                                    U0终 = 笔t
                                    U0高 = max(U0高, H)
                                    U0低 = max(U0低, L)
                            else:
                                if U2起 < 0:                    # L860
                                    均等 = -1
                                    if 笔向[笔t] == -1:
                                        均等 = 1
                                    H = 笔高[笔t]; L = 笔低[笔t]
                                    if U1高 >= H and U1低 <= L:
                                        差D = 0
                                    else:
                                        if U1高 <= H and U1低 >= L:
                                            差D = 0
                                            if 均等 == 1 and U1高 == H and U1低 > L:
                                                差D = -1
                                            else:
                                                if 均等 == -1 and U1低 == L and U1高 < H:
                                                    差D = 1
                                        else:
                                            if U1高 > H and U1低 > L:
                                                差D = -1
                                            else:
                                                差D = 1
                                    if 差D == 0:                # L887
                                        U1终 = 笔t
                                        U1高 = max(U1高, H)
                                        U1低 = max(U1低, L)
                                    else:                       # L892
                                        U2起 = 笔t; U2高 = H; U2低 = L; U2向 = 差D
                                        破A = 0
                                        if U2低 < 笔低[U1终]:
                                            破A = 1
                                        if 破A == 0:            # L896
                                            二笔 = U2起
                                            if 二笔 + 2 <= 笔总数 - 1:
                                                if 笔向[二笔] == -1:
                                                    if 笔低[二笔 + 2] < 笔低[二笔]:
                                                        破A = 1
                                                    else:
                                                        if 二笔 + 3 > 笔总数 - 1:
                                                            U旗 = 0; 破A = 1
                                                else:
                                                    if 笔向[二笔] == 1:
                                                        if 笔高[二笔 + 2] > 笔高[二笔]:
                                                            破A = 1
                                                        else:
                                                            if 二笔 + 3 > 笔总数 - 1:
                                                                U旗 = 0; 破A = 1
                                            else:
                                                if 二笔 + 1 <= 笔总数 - 1:
                                                    if 笔高[二笔 + 1] > U1高:
                                                        破A = 0
                                                    else:
                                                        U旗 = 0; 破A = 1
                                                else:
                                                    U旗 = 0; 破A = 1
                                        if 破A == 0:            # L934
                                            结R = 2
                                        else:
                                            U1分 = 0
                                            if U0高 < U1高 and U2高 <= U1高 and U2低 < U1低:
                                                if 均等 == 1 or U2高 < U1高:
                                                    U1分 = 1
                                            else:
                                                if U2高 > U1高 and U0低 > U1低 and U2低 >= U1低:
                                                    if 均等 == -1 or U2低 > U1低:
                                                        U1分 = -1
                                            if (U1分 == 1 and U0高 < U1低) or (U1分 == -1 and U0低 > U1高):
                                                U1缺 = 1
                                            结R = 2
                                            if U1分 == 1:
                                                结R = 1
                                else:
                                    结R = 2                          # L954
                        # ---------- RAWADD END ----------
                        if 结R == 1:
                            U得 = 1
                            break
                        if 结R == 2:
                            U起 = U起 + 2
                            U重 = 1
                            break
                        笔t = 笔t + 2
                    if U得 == 1:
                        break
                    if U重 == 0:
                        break
                if U得 == 1:
                    出特征 = 0
            else:
                # ============ 上涨笔 -> DOWN 特征序列 ============ L978
                if 笔向[笔i] == 1 and 末向 != -1:
                    if D空 == 1:
                        D起 = 笔i; D终 = 笔i; D空 = 0
                    else:
                        D终 = 笔i

                    D得 = 0; D重 = 1
                    while D重 == 1:
                        D重 = 0
                        D0起 = -1; D1起 = -1; D2起 = -1
                        笔t = D起
                        while 笔t <= D终:
                            结R = 0
                            # ---------- RAWADD DOWN(笔t) ---------- L998
                            if D0起 < 0:
                                D0起 = 笔t; D0终 = 笔t
                                D0高 = 笔高[笔t]; D0低 = 笔低[笔t]; D0向 = -1
                            else:
                                if D1起 < 0:                    # L1002
                                    H = 笔高[笔t]; L = 笔低[笔t]
                                    if D0高 >= H and D0低 <= L:
                                        差D = 0
                                    else:
                                        if D0高 <= H and D0低 >= L:
                                            差D = 5
                                        else:
                                            if D0高 > H and D0低 > L:
                                                差D = -1
                                            else:
                                                差D = 1
                                    if 差D != 0:
                                        D1起 = 笔t; D1终 = 笔t
                                        D1高 = H; D1低 = L; D1分 = 0; D1缺 = 0
                                        if D1低 > D0低:
                                            结R = 2
                                    else:
                                        D0终 = 笔t
                                        D0高 = min(D0高, H)
                                        D0低 = min(D0低, L)
                                else:
                                    if D2起 < 0:                # L1030
                                        均等 = -1
                                        if 笔向[笔t] == -1:
                                            均等 = 1
                                        H = 笔高[笔t]; L = 笔低[笔t]
                                        if D1高 >= H and D1低 <= L:
                                            差D = 0
                                        else:
                                            if D1高 <= H and D1低 >= L:
                                                差D = 0
                                                if 均等 == 1 and D1高 == H and D1低 > L:
                                                    差D = -1
                                                else:
                                                    if 均等 == -1 and D1低 == L and D1高 < H:
                                                        差D = 1
                                            else:
                                                if D1高 > H and D1低 > L:
                                                    差D = -1
                                                else:
                                                    差D = 1
                                        if 差D == 0:
                                            D1终 = 笔t
                                            D1高 = min(D1高, H)
                                            D1低 = min(D1低, L)
                                        else:                   # L1061
                                            D2起 = 笔t; D2高 = H; D2低 = L; D2向 = 差D
                                            破A = 0
                                            if D2高 > 笔高[D1终]:
                                                破A = 1
                                            if 破A == 0:
                                                二笔 = D2起
                                                if 二笔 + 2 <= 笔总数 - 1:
                                                    if 笔向[二笔] == -1:
                                                        if 笔低[二笔 + 2] < 笔低[二笔]:
                                                            破A = 1
                                                        else:
                                                            if 二笔 + 3 > 笔总数 - 1:
                                                                D旗 = 0; 破A = 1
                                                    else:
                                                        if 笔向[二笔] == 1:
                                                            if 笔高[二笔 + 2] > 笔高[二笔]:
                                                                破A = 1
                                                            else:
                                                                if 二笔 + 3 > 笔总数 - 1:
                                                                    D旗 = 0; 破A = 1
                                                else:
                                                    if 二笔 + 1 <= 笔总数 - 1:
                                                        if 笔低[二笔 + 1] < D1低:
                                                            破A = 0
                                                        else:
                                                            D旗 = 0; 破A = 1
                                                    else:
                                                        D旗 = 0; 破A = 1
                                            if 破A == 0:
                                                结R = 2
                                            else:               # L1106
                                                D1分 = 0
                                                if D0高 < D1高 and D2高 <= D1高 and D2低 < D1低:
                                                    if 均等 == 1 or D2高 < D1高:
                                                        D1分 = 1
                                                else:
                                                    if D2高 > D1高 and D0低 > D1低 and D2低 >= D1低:
                                                        if 均等 == -1 or D2低 > D1低:
                                                            D1分 = -1
                                                if (D1分 == 1 and D0高 < D1低) or (D1分 == -1 and D0低 > D1高):
                                                    D1缺 = 1
                                                结R = 2
                                                if D1分 == -1:
                                                    结R = 1
                                    else:
                                        结R = 2                      # L1122
                            # ---------- RAWADD END ----------
                            if 结R == 1:
                                D得 = 1
                                break
                            if 结R == 2:
                                D起 = D起 + 2
                                D重 = 1
                                break
                            笔t = 笔t + 2
                        if D得 == 1:
                            break
                        if D重 == 0:
                            break
                    if D得 == 1:
                        出特征 = 1

            # ============ 首段方向门控（段计数=0）============ L1149
            if 段计数 == 0:
                if U1起 >= 0 and 笔向[笔i] == -1:
                    末向 = -1
                    D空 = 1; D0起 = -1; D1起 = -1; D2起 = -1
                else:
                    if D1起 >= 0 and 笔向[笔i] == 1:
                        末向 = 1
                        U空 = 1; U0起 = -1; U1起 = -1; U2起 = -1
                if U1起 < 0 and 末向 == -1 and 笔向[笔i] == -1:
                    末向 = 0
                else:
                    if D1起 < 0 and 末向 == 1 and 笔向[笔i] == 1:
                        末向 = 0

            if 出特征 >= 0:                                     # L1171
                break
            笔i = 笔i + 1

        # ============ treat_fx ============ L1176
        if 出特征 >= 0:
            查T = 1
            LAST_STATS["treat"] += 1
            if 出特征 == 0:
                if U旗 == 0:
                    查T = 2
                    LAST_STATS["t2"] += 1
                    LAST_STATS["t2_feat"] = "U"
                峰位 = 0
                笔t = U1终
                while 笔t >= U1起:
                    if 笔高[笔t] == U1高:
                        峰位 = 笔t - 1
                        break
                    笔t = 笔t - 1
            else:
                if D旗 == 0:
                    查T = 2
                    LAST_STATS["t2"] += 1
                    LAST_STATS["t2_feat"] = "D"
                峰位 = 0
                笔t = D1终
                while 笔t >= D1起:
                    if 笔低[笔t] == D1低:
                        峰位 = 笔t - 1
                        break
                    笔t = 笔t - 1

            真值 = 1
            if 查T == 2:
                真值 = 0

            # ============ AddSeg(峰位, 真值) ============ L1212
            加好 = 0
            if 段计数 == 0 and 峰位 >= 3:                        # L1214
                # 公式首段拆分：按 拆峰/台一/台二 把首段块拆成 1~2 段
                高判 = 1 if 笔向[峰位] == -1 else 0
                拆峰 = -1
                峰价 = -99999999 if 高判 == 1 else 99999999
                峰游 = 峰位 - 3
                while 峰游 >= 0:
                    峰跳 = 0
                    if 高判 == 1:
                        if 笔向[峰游] == 1 and 笔价[峰游 + 1] >= 峰价:
                            峰跳 = 1
                    else:
                        if 笔向[峰游] == -1 and 笔价[峰游 + 1] <= 峰价:
                            峰跳 = 1
                    if 峰跳 == 1:
                        if 峰游 >= 2:
                            if (高判 == 1 and 笔价[峰游 - 1] > 笔价[峰游 + 1]) or \
                               (高判 == 0 and 笔价[峰游 - 1] < 笔价[峰游 + 1]):
                                峰跳 = 0
                        if 峰跳 == 1:
                            峰价 = 笔价[峰游 + 1]
                            拆峰 = 峰游
                    峰游 = 峰游 - 1
                if 拆峰 >= 0:
                    台一 = 0; 台二 = 0
                    if 笔向[拆峰] == -1 and (笔低[拆峰] < 笔低[0] or 拆峰 == 0):
                        台一 = 1
                    if 笔向[拆峰] == 1 and (笔高[拆峰] > 笔高[0] or 拆峰 == 0):
                        台二 = 1
                    if 台一 == 1 or 台二 == 1:
                        addseg(0, 拆峰, 笔向[拆峰], 0)
                        addseg(拆峰 + 1, 峰位, 笔向[峰位], 0)
                        加好 = 1

            if 加好 == 0:                                       # L1267
                基一 = 0
                if 段计数 > 0:
                    基一 = 段终[段计数 - 1] + 1
                段向2 = 笔向[峰位]
                段确2 = 真值
                if 峰位 - 基一 < 2:
                    段确2 = 0
                坏 = 0
                if 段确2 == 1:
                    if 段向2 == -1 and 笔价[基一] < 笔价[峰位 + 1]:
                        坏 = 1
                    if 段向2 == 1 and 笔价[基一] > 笔价[峰位 + 1]:
                        坏 = 1
                if 坏 == 0:
                    addseg(基一, 峰位, 段向2, 段确2)
                    加好 = 1

            if 加好 == 1:                                       # L1288
                if 真值 == 1:
                    下一根 = 峰位 + 1
                else:
                    停 = 1
                    LAST_STATS["停"] = "真值0"
            else:
                下一根 = 峰位 + 1

            起根 = 下一根
        else:
            停 = 1                                              # L1302
            LAST_STATS["停"] = "出特征<0"

    return 段起, 段终, 段向, 段确, 段计数


# ---------------------------------------------------------------- 第 4 段
def collect_left(笔价, 笔向, 笔高, 笔低, 笔总数, 段起, 段终, 段向, 段确, 段计数):
    """公式 4) collect_left 尾段补齐（FindPeakF + 再峰 + as_seg + pop check）。"""
    收G = 0
    if 段计数 > 0:
        while 收G < 200:                                        # L1310
            收G = 收G + 1
            if 段计数 < 1:
                break
            收LB = 笔总数 - 1
            收LE = 段终[段计数 - 1]
            if 收LB - 收LE >= 3:                                # L1316
                收LE1 = 笔价[收LE + 1]
                if 笔向[收LE] == -1 and 笔价[收LB + 1] <= 收LE1:
                    # FindPeakF(收LE+3, 收LB, high)
                    FP峰 = -1; FP价 = -99999999; FP中 = 收LE + 3   # L1321
                    while FP中 <= 收LB:
                        FP跳 = 0
                        if 笔向[FP中] == 1 and 笔价[FP中 + 1] >= FP价:
                            FP跳 = 1
                        if FP跳 == 1:
                            if FP中 >= 2:
                                if 笔价[FP中 - 1] > 笔价[FP中 + 1]:
                                    FP跳 = 0
                            if FP跳 == 1:
                                FP价 = 笔价[FP中 + 1]
                                FP峰 = FP中
                        FP中 = FP中 + 1
                    if FP峰 >= 0:                               # L1340
                        段起[段计数] = 段终[段计数 - 1] + 1
                        段终[段计数] = FP峰; 段向[段计数] = 1; 段确[段计数] = 0
                        段计数 += 1
                else:
                    if 笔向[收LE] == 1 and 笔价[收LB + 1] >= 收LE1:
                        # FindPeakF(收LE+3, 收LB, low)
                        FP峰 = -1; FP价 = 99999999; FP中 = 收LE + 3
                        while FP中 <= 收LB:
                            FP跳 = 0
                            if 笔向[FP中] == -1 and 笔价[FP中 + 1] <= FP价:
                                FP跳 = 1
                            if FP跳 == 1:
                                if FP中 >= 2:
                                    if 笔价[FP中 - 1] < 笔价[FP中 + 1]:
                                        FP跳 = 0
                                if FP跳 == 1:
                                    FP价 = 笔价[FP中 + 1]
                                    FP峰 = FP中
                            FP中 = FP中 + 1
                        if FP峰 >= 0:
                            段起[段计数] = 段终[段计数 - 1] + 1
                            段终[段计数] = FP峰; 段向[段计数] = -1; 段确[段计数] = 0
                            段计数 += 1
                    else:
                        # peak method 循环                             L1374
                        再峰 = 1
                        while 再峰 == 1:
                            再峰 = 0
                            收LE = 段终[段计数 - 1]
                            if 笔向[收LE] == -1:
                                FP峰 = -1; FP价 = -99999999; FP中 = 收LE + 3
                                while FP中 <= 收LB:
                                    FP跳 = 0
                                    if 笔向[FP中] == 1 and 笔价[FP中 + 1] >= FP价:
                                        FP跳 = 1
                                    if FP跳 == 1:
                                        if FP中 >= 2:
                                            if 笔价[FP中 - 1] > 笔价[FP中 + 1]:
                                                FP跳 = 0
                                        if FP跳 == 1:
                                            FP价 = 笔价[FP中 + 1]
                                            FP峰 = FP中
                                    FP中 = FP中 + 1
                                if FP峰 >= 0 and FP峰 - 收LE >= 3:
                                    段起[段计数] = 段终[段计数 - 1] + 1
                                    段终[段计数] = FP峰; 段向[段计数] = 1; 段确[段计数] = 0
                                    段计数 += 1
                                    再峰 = 1
                            else:
                                FP峰 = -1; FP价 = 99999999; FP中 = 收LE + 3
                                while FP中 <= 收LB:
                                    FP跳 = 0
                                    if 笔向[FP中] == -1 and 笔价[FP中 + 1] <= FP价:
                                        FP跳 = 1
                                    if FP跳 == 1:
                                        if FP中 >= 2:
                                            if 笔价[FP中 - 1] < 笔价[FP中 + 1]:
                                                FP跳 = 0
                                        if FP跳 == 1:
                                            FP价 = 笔价[FP中 + 1]
                                            FP峰 = FP中
                                    FP中 = FP中 + 1
                                if FP峰 >= 0 and FP峰 - 收LE >= 3:
                                    段起[段计数] = 段终[段计数 - 1] + 1
                                    段终[段计数] = FP峰; 段向[段计数] = -1; 段确[段计数] = 0
                                    段计数 += 1
                                    再峰 = 1
                            if 再峰 == 0:
                                # as_seg                               L1436
                                收LE = 段终[段计数 - 1]
                                if 收LE + 1 <= 笔总数 - 1:
                                    尾向 = 笔向[收LE]
                                    if 笔向[收LE] == 笔向[收LB]:
                                        段起[段计数] = 收LE + 1
                                        段终[段计数] = 收LB - 1
                                        段向[段计数] = 笔向[收LB - 1]
                                        段确[段计数] = 0
                                    else:
                                        段起[段计数] = 收LE + 1
                                        段终[段计数] = 收LB
                                        段向[段计数] = 笔向[收LB]
                                        段确[段计数] = 0
                                    段计数 += 1

            # pop check                                              L1456
            if 笔总数 - 1 - 段终[段计数 - 1] > 2 and 段确[段计数 - 1] == 0:
                段计数 = 段计数 - 1
            else:
                break
    return 段起, 段终, 段向, 段确, 段计数



# ---------------------------------------------------------------- 影子适配对象
class _Bi:
    __slots__ = ("idx",)

    def __init__(self, idx):
        self.idx = int(idx)


class FmlSeg:
    """兼容 chan.py CSeg 的最小接口：start_bi.idx / end_bi.idx / is_up / _high 等。"""

    _is_fml = True
    __slots__ = ("idx", "start_bi", "end_bi", "_dir", "_begin", "_end",
                 "_hi", "_lo", "begin_klc", "end_klc")

    def __init__(self, idx, s, e, direction, begin, end, hi, lo, skind, ekind):
        self.idx = int(idx)
        self.start_bi = _Bi(s)
        self.end_bi = _Bi(e)
        self._dir = int(direction)
        self._begin = float(begin)
        self._end = float(end)
        self._hi = float(hi)
        self._lo = float(lo)
        self.begin_klc = _make_klc(self._begin, int(s), skind)
        self.end_klc = _make_klc(self._end, int(e) + 1, ekind)

    def is_up(self):
        return self._dir == 1

    def is_down(self):
        return self._dir == -1

    def _high(self):
        return self._hi

    def _low(self):
        return self._lo

    def get_begin_val(self):
        return self._begin

    def get_end_val(self):
        return self._end

    def get_begin_klu(self):
        return self.begin_klc.lst[0]

    def get_end_klu(self):
        return self.end_klc.lst[-1]


def fml_raw_segments(pens):
    """FML 原始段（笔索引空间，未做 6.x 端点修正）。"""
    笔位, 笔价, 笔型, 笔向, 笔高, 笔低, 笔总数 = build_pen_arrays(pens)
    段起, 段终, 段向, 段确, 段计数 = scan_segments(
        笔位, 笔价, 笔型, 笔向, 笔高, 笔低, 笔总数)
    段起, 段终, 段向, 段确, 段计数 = collect_left(
        笔价, 笔向, 笔高, 笔低, 笔总数, 段起, 段终, 段向, 段确, 段计数)
    return 段起, 段终, 段向, 段计数, 笔位, 笔价, 笔型


def fml_seg_objects(pens):
    """FML 段对象列表（可直接替换 _run_seg_list 的线段层输出）。"""
    段起, 段终, 段向, 段计数, 笔位, 笔价, 笔型 = fml_raw_segments(pens)
    out = []
    for i in range(段计数):
        s, e = int(段起[i]), int(段终[i])
        prices = 笔价[s:e + 2]
        sk = "H" if 笔型[s] == 1 else "L"
        ek = "H" if 笔型[e + 1] == 1 else "L"
        out.append(FmlSeg(i, s, e, 段向[i], 笔价[s], 笔价[e + 1],
                          max(prices), min(prices), sk, ek))
    return out
