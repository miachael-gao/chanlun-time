# -*- coding: utf-8 -*-
"""自选池 v7.92 选股（不复权日线）

算法与 scratch/other/scan_cyb_v792.py 完全一致，仅做工程化搬运：
  - 不再硬编码缓存/输出路径
  - 复用包内 p21_engine/chan_bi_fml.build_bi_fml（用户笔指标 1:1 移植）
  - 支持传入代码列表，供工作台自选池调用

口径：不复权（adjustflag=3），窗口 30/60，dev 容差 5，严格形态边=笔端点 ±2 bar。

v7.93e 变更摘要（2026-11-08 用户裁定，同批两项）：
  ① 终1（锚点池）换日线段端点池，B 口径：down_end1/up_end1 的六档表整体下线，
     改为「日线段端点池 → 窗口 (起点 bar, 终2 bar) 开区间 → 不破起点 → 隐藏 running 门
     （跌链终1 必须是起点以来全 bar 区间最低 / 涨链最高，EPS=0.0，原样保留）
     → T1>=NEST_MIN_BARS(60) → dev<=5 → 取 pos 最大（时间最早）」单一路径（seg_end1）。
     起点池 pool_weekly_fact、终2 bar400、dev 硬门、rule0 槽位、排序键均不动。
     连带删除 range_low_pos / range_high_pos / year_low / year_high / low_pos / high_pos /
     aw_pos / _AW / down_aw / up_aw / SUBLEVEL_NM / sublevel_pos / sublevel_numeric_ok。
     验收（全量 3799）：未叠 r0 524 链 / 420 票 / nest.ok 105 / 复制组 7；
     叠 r0 434 / 354 / 85 / 4。与 B 口径探针的差全部来自探针「running 极值只在段端点滚动」，
     生产按全 bar 区间门执行（口径不改）。
  ② 结构复制（父子层共振）进引擎：新增 build_replication_groups / _repl_attach /
     _repl_valid / _repl_price_near，finalize_scan_result 回填 pc_* 六字段并输出 replication 段。
     判据：同 code 同向同 t2pos；子链起点严格落在父链 (t2pos, v1) 开区间；终2 价格相对差
     <=0.4%（分母 max(|a|,|b|)，绝对下限 0.01，修正旧「除以第二个参数」的不对称缺陷）。
     默认 AUDIT_REPLICATION_GATE=False（只标记不淘汰）；SORT_BY_REPLICATION=True
     只做稳定重排（三层>两层>单链），不改收录。

v7.93f 变更摘要（2026-11-08 用户裁定）：
  终1 选点增加「父子两级倒推」：全门通过候选内，能撑起两级者取时间靠后（pos 最小），
  撑不起者照旧输出并打标 layer=单层；子层快照固定（用第一遍 analyze 产出的 gate=True
  链底册）防递归死锁；hits 双数都报（双层 / 含单层总数）。无新增常量；replication
  组判据（code,up,t2pos / 价格近似）不动。

v7.93g 变更摘要（2026-11-08 用户裁定）：
  父子层共振（结构复制）并入共振评分：_resonance_score 增加父子层加分项，
  加分 = point 内最大 pc_layer_count 映射 三层→+6 / 两层→+3 / 其余→0；
  仍只作披露字段——不进排序键、不进 level 分级、不改命中集合
  （score / strength 展示值随变，强共振恒 3 星不受影响）。
  顺带披露 pc_bonus / pc_max_layer / pc_max_depth 三键便于前端展示与复核。
  （该固定加分形态已被 v7.93h 的权重设计取代）

v7.93h 变更摘要（2026-11-08 用户裁定，重新设计，替代 v7.93g）：
  共振评分重设计为 100 分制显式权重分解，父子层权重固定 40%：
    score = min(100, 共振广度 + 质量 + 形态 + 父子层)
      广度   = 强共振 25 / 单签 10                    （25%）
      质量   = max(0, (5 − min_dev) × 3)              （15%）
      形态   = seg_ok_all 达标 10 / 否则 0             （10%）
      父子层 = 三层 40 / 两层 25 / 无 0                （40%，point 内最大 pc_layer_count）
  星级阈值随 100 分制重定：≥80→3星 / 60-79→2星 / <60→1星；
  同日修订：取消「强共振恒 3 星」，星级统一按分映射（见 build_resonance_points）。
  score 仅作内部计算量（映射星级）；前端只展示星级、不展示具体分数；
  仍只作披露字段——不进排序键、不进 level 分级、不改命中集合。

v7.93i 变更摘要（2026-11-09 用户裁定 A1，极值优先）：
  终1 选点改为「窗口内价格极值优先，门后置」：
    ① 候选 = 段端点池同向点，窗口 (起点 bar, 终2 bar) 开区间，不预筛任何门；
    ② 取窗口内极值（跌链 min(l) / 涨链 max(h)），同价多点取 bar 最小（最早）；
    ③ 后置门依次：段A 不破起点 → T1>=NEST_MIN_BARS(60) → Δ门(现 False) → dev<=5。
    极值点破门即无终1，不回退次极值；隐藏 running 门删除（对池窗口极值点恒真）。
  _seg_end1_cands 同步收敛为唯一极值点，apply_two_level_selection 代码不动。
  A1 保留 dev<=5（AUDIT_DEV_GATE=True 不变）；阈值全部原值。
  验收（全量 5100）：链 316 / 票 286 / 复制组 18 / 双层 19 / nest.ok 71；
  相对 v7.93h 生产基线（563 链 / 463 票 / nest.ok 112 / 双层 79）大幅减少，原因是
  极值点破门即无终1、不回退次优候选。终1 = 段端点池区间极值命中率 100%。

v7.93j 变更摘要（2026-11-09 用户裁定，否决 v7.93i 的「删除 running 门」）：
  running 门恢复，且放回**候选收集阶段**（不是极值点后置门）：
    候选 C = 段端点池同向点 ∩ 窗口 (起点 bar, 终2 bar) 开区间 ∩ running 合格；
    running 合格 = 跌链 l[b] <= min(l[起点..b])、涨链 h[b] >= max(h[起点..b])（EPS=0.0，
    与 v7.93h 原判据字面一致）。
  其余 A1 全部保留：在 running 合格候选里取整段区间极值 → 同价取 bar 最小（最早）→
  后置门 不破起点 / T1>=60 / gap(现 False) / dev<=5；极值点破门即无终1，不回退次极值。
  dev 仍在极值点选出之后判一次，不回循环内。_seg_end1_cands 同步同一过滤，两处一致。
  位置理由：running 是对「候选是否配得上做终1」的资格约束，必须在取极值之前生效；
  若放到极值选出之后做后置门，316 条 v7.93i 链中 22 条极值点不满足 running 会被整条丢掉
  （316→294），既回不到原口径，也与「候选须为起点以来极值」的字面语义不符。
  v7.93i 的 316 条里有 17 条正是靠删掉 running 门才释放的链，本版回到「不删门」的语义。
  基线口径更正：v7.93h 生产基线 = 563 链 / 463 票 / nest.ok 112 / 双层 79（不是 11/8 的
  Y 探针 299/270/17/17/69）。本版实测（全量 5100）：563 → 309 链 / 280 票 / nest.ok 72 /
  双层 17 / copy_groups 17，减少原因同为「极值点破门即无终1、不回退次优候选」，
  不为对齐探针调任何参数。

v7.93k 变更摘要（2026-11-09 用户裁定，两项口径）：
  ① 终1 候选池粒度改为 P3：seg_end1 / _seg_end1_cands 的池由 origin_pool.seg_points_daily
     换成 origin_pool.seg_points_weekly（周线段端点，落回周内极值日线 bar），与起点池
     （START_SOURCE="pool_weekly_fact"）同粒度。仅换池，不新增过滤；running 门 / 极值优先 /
     同价取最早 / 段A 不破起点 / T1>=60 / dev<=5 全部原样。
     term1_is_seg 披露字段仍用日线段端点（语义固定=是否落在日段端点），不随本项改变。
  ② apply_two_level_selection 的 gate_set 键收窄为 (code, up, pos, t2pos)：两级判定只在
     本票内匹配。原键 (up, pos, t2pos) 仅在「跨票共用同一 gate_set」时才安全；bar 下标是
     票内序号，跨票相等无结构含义。
  不动：排序键（极值优先 → 时间靠后）、AUDIT_GAP_GATE=False、变体 D 仅测算不落生产。

v7.93n 变更摘要（2026-11-10 用户裁定，复核修复；只动披露层与数据层，口径零改动）：
  ① apply_two_level_selection 重选终1 后，按新终1 重算三项**只披露**字段
     seg_dist / seg_ok / term1_is_seg（与 analyze 首遍同口径：seg_endpoint_bars +
     origin_pool.seg_points_daily）。重算值不回灌 rule0 / 选点 / 链数。
  ② _seg_end1_cands 的 P3 周线段端点池加单条记忆化（同一 rows 对象只算一次），
     结果与逐次重算完全一致。
  ③ apply_two_level_selection 的 code 改为**必传**，None/空串直接 raise。
     修掉旧默认 None 的静默退化：本票键恒不命中 → 双层恒 0 且无任何报错。
     work/ 下调用点同步显式传 code。
  ④ 注释与实现口径对齐：原 L994-998「破段A 即整链无终1」、L1999-2001「取时间靠后
     （pos 最小）」、L2005/L2013 的 v7.93l 变体 D 表述，全部同步为 v7.93m 实际口径。
  不动：候选池 / running 门 / T1>=60 / dev<=5 / 撑两级取时间最早 / 单层池内极值兜底 /
        gate 键 (code,up,pos,t2pos) / 排序键 / 复制组判据 / AUDIT_GAP_GATE=False。

v7.93o 变更摘要（2026-11-10 用户终裁，区间套内层终1 两态；出链口径零改动）：
  ① 内层终1（_nest_chain 的 inner 段）改为与外层**同一个池、同一把纯价格尺、同一套硬门**：
     候选 = origin_pool.seg_points_weekly 同向点 ∩ 窗口 (锚点 bar, 终2 bar) 严格开区间
     ∩ running(EPS=0) ∩ T1>=NEST_MIN_BARS(60) ∩ dev_pm1<=DEV_TOL_AUDIT(5)，
     直接复用外层同一个 _seg_end1_cands（不新增过滤、不放宽任何门）。
     取点：候选内池内价格极值（涨链最高 h / 跌链最低 l）。不做「撑两层」判断。
     删除原「ZN 拐点倒推 ZN 根」的 inner 取点（piv 参数保留但不再使用）。
  ② 区间套**两态**（终裁，空池=不成立）：ok = 有候选且比较键定出唯一最优；
     reject = ① 池空（窗口内无同向端点，或候选全部被 running / T1>=60 / dev<=5 / 开区间
     挡掉，reason=empty_pool）；② 有候选但极值价打平、分不出高下（reason=tie_price，
     宁可拒也不猜，不留人工位）。无第三态参与计算。
     两态对**全部命中链**可见（payload 新键 nest_inner），不受 B 链 nest.ok 过滤。
  ③ 记账：只吃 inner_state=="ok" 的链（全量 5100 实测 42/400 条命中链，10.5%）；reject 不计入
     inner_ok、共振 chains、min_dev、独立起点、四档分级、100 分制评分、排序，不扣分、不进任何分母，
     仅随 details[].inner 单独披露，不告警。
     ④ 「待人工」只作为共振之后的人工确认工位存在（非计算状态）：定义待用户确认，
     暂不产出任何字段，结构挂载位见 finalize_scan_result；接入后也不得进入上述六个消费者。
  ⑤ 注释修正（只改表述）：_nest_chain 返回的 "base" 注释原写「common_start（现行）」与
     NEST_BASE 默认 "common_end" 相反，改为「common_end（现行）/ common_start（备用）」；
     原 inner 段「取 ZN 拐点 bar 而非滞后 ZN 根的信号 bar」与实际 j = b - ZN 不符，随①整段重写。
  不动：外层起点池 / 终1 选点 / 终2 / 段A / T1>=60 / dev<=5 / 撑两级 / 单层兜底 / 排序键 /
        复制组判据 / 前端契约（nest 键语义与挂载条件均不变）。

v7.93m 变更摘要（2026-11-09 用户裁定，方案 B：给 D 加兜底）：
  把 v7.93l 的「撑两级」从**硬门**降为**排序优先级**，链不再因撑不起两级而消失：
    候选池 / 起点池 / 窗口开区间 / running 门 / T1>=60 / dev<=5 全部沿用 v7.93l（P3）。
    合格候选 = running + T1>=60 + dev<=5。
    ① 合格候选里能撑两级的（本票键 (code,up,pos,t2pos)）非空 → 取其中时间最早（max v1），标「双层」；
    ② 一个都撑不起 → 回落（在合格候选内）取池内价格极值：跌链最低价 / 涨链最高价，
       同价取 bar 最小（最早），标「单层」。
  删除 v7.93l 的「layer=无终1 / reject_class=D_no_support / 调用端剔除」逻辑——链不得因撑不起两级消失。
  不动：Δ 门 AUDIT_GAP_GATE=False、AUDIT_DEV_GATE=True、排序键、复制组判据、gate 键 (code,up,pos,t2pos)。

v7.93l 变更摘要（2026-11-09 用户裁定，启用变体 D）：
  终1 选点顺序改为：候选 = P3 周线段端点池同向点 ∩ 窗口 (起点bar, 终2bar) 开区间 ∩ running 门
  → dev<=5 硬门 → 撑得起两级（本票键 (code,up,pos,t2pos)）→ 取时间最早（bar 最小 / pos 最大）。
  替代 v7.93k 的「极值优先 → 时间靠后」。结构与 v7.93k 相比：
    ① seg_end1 首遍只做占位选点（running + T1>=60，不验段A、不验 dev），用于产出 gate 底册；
       段A 不破起点在 D 口径下不再是终1 候选门（与变体 D 探针定义一致）。
    ② _seg_end1_cands 返回「running + T1>=60 + dev<=5」的全部候选，不再只返回极值点。
    ③ apply_two_level_selection 只保留能撑两级者，取 max(v1)（最早）为终1、标双层；
       撑不起者标 layer="无终1" 并由调用端从命中集剔除（D 无兜底）。
    ④ gate 键仍为 (code, up, pos, t2pos)（v7.93k 口径），池仍为 seg_points_weekly（P3）。
  不动：Δ 门 AUDIT_GAP_GATE=False、AUDIT_DEV_GATE=True、排序键、复制组判据。

v7.93d 变更摘要（2026-11-07 用户裁定）：
  终1 档位表删除「区间最低(终2前)」/「区间最高(终2前)」两档，连带删除取点函数
  range_low2_pos / range_high2_pos。依据：该两档 96 条链中 93 条 T2-T1<=5（dev 全部 <=5），
  是贴着终2 的退化链；段端点换池重选对该 96 条 0 救回。其余档位、顺序、阈值、
  复制组/排序键判定零改动（「年低2026」「年高2026」空档保留）。

v7.93c 变更摘要（2026-11-06 用户裁定 R，两笔顺序落）：
  ① 终1 新增「子层端点」档（v7.93d 起为终1 末档；原「区间最低(终2前)」已于 v7.93d 删除）。
     该档只取同向笔端点（跌链 L / 涨链 H），父层区间 = 起点 bar 与终2 bar 的开区间。
     该档 T1 下限用 NEST_MIN_BARS(60)，全局 DATA_MIN_BARS 仍为 100（仅按档名分支）。
     终2 / dev / rule0 / 不破起点 / 排序键 / 其余各档判据零改动。
     2026-11-06 追加裁定（用户原话「如果是133 和 154 都同质的话 选择前面那个点」）：
     本档不再「结构排序取前 3、第一个全门通过就返回」，改为收集全部候选、逐个过同一套门，
     再在通过者里取时间最早（bar 最小 / pos 最大）；两档共用同一入口。阈值与判定位置不动。
  ② _nest_chain 的 B链区间套收敛量法：两套实现并存，由常量 NEST_BASE 切换。
     当前默认 "common_end"（共终点）：比较「子层起点（区间套起点）→终2」与「起点→终2」，子层起点方向
     跌链取 H、涨链取 L。2026-11-06 用户裁定「回退到共终点」并当日生效（依据：共起点下
     688556 两条链的共振标记全失，结构最强子层起点 7.33 与过门的 7.38 不同，按「只取最强
     不换点凑数」只能无标记）。
     备用 "common_start"（共起点，同为 2026-11-06 裁定落地，不删实现）：比较「起点→子层起点」
     与「起点→终2」，子层起点方向与终1 同向（跌链取 L / 涨链取 H）。
     两套均保留 dev_pm1<=TOL(5)、Ti>=NEST_MIN_BARS(60)、位置 终2pos<子层起点pos<终1pos、只取最强。
  ⚠ 语义说明：① 终1「子层端点」档走共起点语义（两跨度共用起点），与 ② 当前默认的共终点
    不是同一套取点——① 在选点端（决定终1/是否出链），② 在命中后做第二组角度校验
    （只计入共振、不新增 hits）。

v7.93b 变更摘要（2026-11-06 用户裁定 J）：
  起点池 = pool_weekly_fact（周线段端点 ∪ 三个事实点）：保留 src 含 seg_weekly 的点，
  以及 src 含 fact_ 的点（fact_listing / fact_high / fact_low）；纯 seg（日线段端点且
  不含周线、不含事实）继续排除。仅起点池过滤口径变化，终1/终2/T1/T2/dev/rule0/
  不破起点等判定逻辑与 v7.93a 完全一致。

v7.93a 变更摘要（2026-11-05 用户裁定 H，整包定版）：
  1. 起点池 = pool_weekly（仅 src 含 seg_weekly 的周线段端点；事实点不作起点）；
  2. 终1 六档锚点（区间最低 / 年低2025 / 年低2024 / aw / 年低2026 / 区间最低(终2前)，
     末档已于 v7.93d 删除）；
  3. 终2 = bar400（近 400 根内同向 bar 极值）；
  4. dev<=5 准入（AUDIT_DEV_GATE=True，dev_pm1(T1,T2)<=5）；
  5. rule0 终2 槽仅标注（起点/终1 两槽仍为硬门）；
  6. 新增「不破起点」硬门（期间极值 vs 起点极值；段A/段B 拆两段仅用于归因）。
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import os
import re
import socket
import threading
import time
import uuid
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from p21_engine.chan_bi_fml import build_bi_fml

import endpoint_rules
import origin_pool
import v793_rules

# 版本常量（随 payload 输出，作为「这份数据由哪版引擎产生」的唯一凭据；工作台
# rule_version 只是记录，不能代替本常量）：
#   v7.93a（2026-11-05 用户裁定 H）：起点池 pool_weekly + 不破起点硬门；
#       2026-11-06 用户裁定 J：起点池口径小改为 pool_weekly_fact（周线端点 ∪ 三个事实点），
#       纯 seg（日线段端点）继续排除；判定逻辑与 v7.93a 完全一致。
#       属同一代内的小改动，用户裁定不另立版本号，仍记为 v7.93a。
#   v7.93c（2026-11-06 用户裁定 R，方案 A2）：终1 新增「子层端点」档（共起点语义，
#       只取同向笔端点，T1 下限按档名用 NEST_MIN_BARS=60）；其余判定与 v7.93b 一致。
#       同日用户再裁定：区间套量法回退共终点，NEST_BASE 默认 "common_end"，
#       "common_start" 实现保留备用。
#   v7.93d（2026-11-07 用户裁定）：终1 删除「区间最低(终2前)」/「区间最高(终2前)」两档；
#       其余判定与 v7.93c 一致。
# 规则层 v793_rules.ENGINE_VERSION 仍为 '7.93'（只承载 rule0/买卖点/级别/完备性/排序键），
# 本版增量落在本文件，故引擎版本在此显式覆盖。
ENGINE_VERSION = "v7.93o"

# 腾讯公开日线兜底（Baostock 全挂时启用）；import 失败时置 None，_tencent_fallback 会短路
try:
    from chanlun_visual.providers import tencent_bars as _tencent_bars
except Exception:
    _tencent_bars = None

# P0-3（2026-11-06 用户裁定 K）：baostock 会话统一由进程内唯一闸门持有。
# 本模块不再自行 login/logout，也不再自持 _BS_LOCK。
from chanlun_visual.baostock_gate import BsGateError, gate as bs_gate

TOL = 5
WIN30 = 30
WIN60 = 60
# 2026-11-04 用户裁定：MIN_BARS → DATA_MIN_BARS。语义=数据可用性下限（历史不够长无法算链），
# 非结构门槛、不筛优劣。数值 100 不变。
DATA_MIN_BARS = 100
NEST_MIN_BARS = 60  # 区间套内层下限（2026-10-31 用户裁定）：内层是末段，与完成窗口 60 同量级；
# 主链 T1/T2 仍用 DATA_MIN_BARS=100。案例 000678 u1：To=547 / Ti=67 / dev=2，旧 100 门控漏检
# v7.93c：例外仅一处——终1 的「子层端点」档 T1 也用本常量(60)，其余档与 T2 仍用 100。
# B链区间套收敛量法：两套实现并存，靠本常量切换（2026-11-06 用户裁定：默认回退共终点）。
#   "common_end"   = 共终点（默认，2026-11-06 生效）：「子层起点→终2」vs「起点→终2」，跌链取 H / 涨链取 L
#   "common_start" = 共起点（保留备用）：「起点→子层起点」vs「起点→终2」，跌链取 L / 涨链取 H
NEST_BASE = "common_end"
# 2026-11-06 追加裁定（用户原话「如果是133 和 154 都同质的话 选择前面那个点」）：
# 子层端点档取消「结构排序后只试前 3 个、第一个全门通过就返回」，改为
# 收集该档**全部**候选、逐个过同一套门，再在通过者里取时间最早（bar 最小 / pos 最大）。
# 原 SUBLEVEL_TRY_MAX=3 的截断随之撤销（截断会让更早的通过者永远进不了候选）。
# 判定阈值一字未动：T1>=60 / T2>=100 / dev<=5 / 顺序 / 段A / 区间极值全照旧。
RECENT_WINDOW = 1500
ZN = 60
# 方案 B（2026-11-05 用户裁定）：并池是唯一决定 hit 的起点来源。
#   START_SOURCE="pool"              并池全点主导；1500/前5/史高之后 只观察（OBSERVE_LEGACY）
#   START_SOURCE="pool_weekly"       只用 src 含 seg_weekly 的池点（周线端点）；事实点不作起点
#   START_SOURCE="pool_weekly_fact"  周线端点 ∪ 三个事实点（src 含 seg_weekly 或 fact_）；
#                                    纯 seg（日线段端点）仍排除。v7.93b 默认口径
#   START_SOURCE="legacy1500"        一键回旧主导；并池转为观察来源
START_SOURCE = "pool_weekly_fact"
OBSERVE_LEGACY = True
# 2026-11-04 用户裁定：GAP_MIN=30（同一顶/同一底合并）已撤。它是 002016 把 8.37 当起点、
# 真高点 9.55 被挡出的直接原因之一；同顶/同底不再合并，由第 0 号规则按分型判定。
EPS = 0.0
SEG_TOL = 2

# ---------------------------------------------------------------------------
# AUDIT ONLY（2026-11-04 用户裁定：第 2 档——两把数字门去掉，只留对账）
# dev 与 Δ 都照算、打标；当前 dev 门生效（AUDIT_DEV_GATE=True，2026-11-05 用户裁定），
# Δ 门不生效（AUDIT_GAP_GATE=False，2026-11-04 裁定）。
# 护栏：任何开关改动都必须经用户裁定，不得为凑结果私改；A/B 复盘只允许在
#        只读脚本里临时改，见 work/regress_gates.py。
# ---------------------------------------------------------------------------
AUDIT_DEV_GATE = True    # 2026-11-05 用户裁定：dev_pm1(T1,T2) <= TOL(5) 进准入，>5 毙
AUDIT_GAP_GATE = False   # 旧口径：Δ = 终1 距终2 根数 >= 20 才可报
DEV_TOL_AUDIT = TOL      # 阈值 5；因 AUDIT_DEV_GATE=True，当前实际作为终1 出局条件
                         # （>5 整条链不出）；仅当 AUDIT_DEV_GATE=False 时才是纯标注
GAP_BARS_AUDIT = 20      # 对账用阈值，不得作为出局条件
# 2026-11-04 裁定 1-B 分账用：G1 = 新起点 + 关闭第 0 号规则（量「只换起点定义」的变化）。
# 生产恒 False；只有审计脚本在进程内改这一项，不得改成默认 True，也不得据此删掉
# rule0_validate 的调用（payload 里 rule0 明细仍要写）。
AUDIT_RULE0_OFF = False
# 2026-11-05 用户裁定（G）：不破起点硬门（B 链规则新增）。
#   主句（唯一判据）：起点 bar 之后到终2（含）的期间极值，不得高于起点最高价（跌链）/
#   不得低于起点最低价（涨链）；等号允许，起点 bar 自身不计入。
#     跌链：max(h) over (起点bar, 终2bar] <= 起点 bar 的 h；涨链镜像 min(l) >= 起点 bar 的 l。
#   拆段A（起点→终1）/ 段B（终1→终2）只为归因报数，判定等价于整链一次比较；
#   （两个子区间都满足 ⟺ 并区间满足）——不是两道独立判据。
#   段A 在六档终1 内校验，不合格 -> continue 换下一档；段B 在终2 定死后校验，
#   不合格 -> 该链直接不合格（同「六档全败」形态）。
#   基准价显式取 rows[start_bar]["h"] / ["l"]，不得改取池点 price / 收盘 / 区间自身极值。
AUDIT_START_HOLD = True
START_HOLD_LABEL = "不破起点"

FETCH_TIMEOUT = 30  # 单票 baostock 拉取超时（秒）；裸 socket 阻塞只能靠 setdefaulttimeout 打断
BS_LOCK_TIMEOUT = 5  # baostock 闸门 acquire/io 限时（秒）；拿不到即降级腾讯兜底，不无限等待
OFFLINE_ENV = "CHANLUN_OFFLINE"  # =1 时只用缓存，不登录 baostock、不落盘缓存（演示离线开关）

# 2026-11-06 用户裁定 K：兜底硬门。腾讯公开日线只有约 1400 根、首根固定 2021-01-04，
# 一旦被当成「全历史」写进缓存，选股链会整体失真（今日 1141 只已中招）。
# 判据（三选一即视为「够长」）：首根 <= BS_HISTORY_MIN_FIRST，或总根数 >= BS_HISTORY_MIN_BARS，
# 或首末跨度 >= BS_HISTORY_MIN_YEARS 年。不达标即抛 BsHistoryTooShort，该票报错缺失、不落盘。
BS_HISTORY_MIN_FIRST = "2005-01-05"
BS_HISTORY_MIN_BARS = 3000
BS_HISTORY_MIN_YEARS = 15.0
# P0-2（写盘侧第二道门）：来自腾讯兜底的新票（无旧缓存可拼）且首根 >= 该日 -> 拒写磁盘。
# 仅约束兜底来源，不用来判 baostock 全历史（否则 2015 年后上市的次新股永远无法建缓存）。
CACHE_REJECT_FIRST = "2015-01-01"

DATA_DIR = Path(os.environ.get("CHANLUN_DATA_DIR", Path(__file__).resolve().parents[1] / "data"))
CACHE_DIR = DATA_DIR / "screen_cache"
DATA_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# M06（2026-11-06 用户裁定 Q）：两趟制的 run 级索引/清单。
# 单票写入只碰 screen_cache/<code>.json，绝不改下面两个文件，故「最近一次完整更新完成时刻」
# 不会被逐票写覆盖。
RUN_DIR = DATA_DIR / "screen_runs"
RUN_DIR.mkdir(parents=True, exist_ok=True)
RUN_KEEP = 20
CACHE_INDEX_PATH = DATA_DIR / "screen_cache_index.json"
SESSION_CLOSE_HHMM: Tuple[int, int] = (15, 0)  # 收盘时刻常量（用户裁定：15:00 后完成的更新才算当日）
_CACHE_INDEX_LOCK = threading.Lock()
# M06 验收用：阶段二是否碰过网络（0 = 纯读缓存）。由 _query_rows/_tencent_fallback 计数。
_ACTIVE_PHASE = "queued"
_PHASE2_NET_CALLS = 0


def _universe_hash(codes: List[str]) -> str:
    import hashlib

    return hashlib.sha1("\n".join(codes).encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_update_index() -> Optional[Dict[str, Any]]:
    try:
        return json.loads(CACHE_INDEX_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def _close_epoch(day: str) -> float:
    """某交易日的收盘时刻（本地时区）→ epoch 秒。"""
    d = _dt.date.fromisoformat(day)
    return _dt.datetime.combine(d, _dt.time(*SESSION_CLOSE_HHMM)).timestamp()


def _skip_index(uniq: List[str], want_end: str,
                now: Optional[_dt.datetime] = None) -> Optional[Dict[str, Any]]:
    """返回可整段跳过「更新行情」的索引（含逐票 verdict/last_date），不满足则 None。

    判据（2026-11-06 用户裁定 Q2）：索引记录的「已覆盖交易日」>= 最近一个已收盘交易日。
      - 未到 15:00：最近已收盘交易日 = 上一交易日 → 覆盖了上一交易日即可跳过，
        直接用它的收盘数据（当日 K 线半截，本来就不该用）；
      - 已过 15:00：最近已收盘交易日 = 今日 → 必须覆盖今日才能跳过；
      - 周末/节假日：最近已收盘交易日仍是上一个交易日，覆盖则跳过；
      - asof 与 universe 指纹仍须一致，否则全量刷新。
    判据只看覆盖到的交易日（`covered_trading_day`，老索引回退 `asof`），不看文件 mtime。
    `now` 仅用于用例测试注入时钟，生产传 None 取当前本地时间。
    """
    idx = _read_update_index()
    if not idx:
        return None
    if str(idx.get("asof") or "") != want_end:
        return None
    if idx.get("universe_hash") != _universe_hash(uniq):
        return None
    entries = idx.get("entries")
    if not isinstance(entries, dict) or len(entries) < len(uniq):
        return None
    try:
        covered = str(idx.get("covered_trading_day") or idx.get("asof") or "")
        if not covered:
            return None
        return idx if covered >= _last_closed_trading_day(now) else None
    except Exception:
        return None


def _update_already_done(uniq: List[str], want_end: str) -> bool:
    return _skip_index(uniq, want_end) is not None


def _write_update_index(uniq: List[str], want_end: str, hold_n: int,
                        entries: Optional[Dict[str, Dict[str, Any]]] = None,
                        failed_n: int = 0) -> None:
    """阶段一完整跑完（未取消）后落盘；失败票以 failed 记入 entries 并计数。

    `entries` 记录逐票 verdict/last_date，供「整段跳过更新」时阶段二继续做硬校验；
    该文件是 run 级文件，单票写入不会碰它。
    """
    payload = {
        "last_complete_update": time.time(),
        "completed_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "asof": want_end,
        # 本轮完整更新实际覆盖到的交易日（= want_end）。跳过判据只认这个字段，
        # 不看文件 mtime / 完成时刻：时刻早于收盘也可能只是拿到了半截 K 线。
        "covered_trading_day": want_end,
        "universe_n": len(uniq),
        "universe_hash": _universe_hash(uniq),
        "hold_n": hold_n,
        "failed_n": failed_n,
        "cache_dir": str(CACHE_DIR),
        "entries": entries or {},
    }
    with _CACHE_INDEX_LOCK:
        _atomic_write_json(CACHE_INDEX_PATH, payload)


def _classify_update(want_end: str, diag: Dict[str, Any]) -> Tuple[str, str]:
    """阶段一单票三值判定：fresh / hold / failed（M06 用户裁定 Q）。

    - fresh：本轮拿到了覆盖 want_end 的数据（缓存已新 / 增量 / 快照 / 全量 / 腾讯兜底）；
    - hold ：查询成功但当日 0 行（停牌、未发布）——必须放行，不能被误杀；
    - failed：拿不到网络数据、只能回退旧缓存、或异常（阶段二跳过并在结果页/日志暴露）。
    """
    path = str(diag.get("path") or "")
    last = str(diag.get("last_date") or "")
    if path == "cache":  # 无需查询：缓存已含 want_end 或不落在交易日
        return ("fresh", "") if last >= want_end else ("failed", f"cache_stale: last={last}")
    if bool(diag.get("net_ok")):
        if last >= want_end:
            return "fresh", ""
        return "hold", f"no bar for {want_end} (last={last})"
    return "failed", str(diag.get("reason") or path or "no network")


def _write_manifest(manifest: Dict[str, Any]) -> Optional[str]:
    """写 run manifest（审计用）；按 mtime 只保留最近 RUN_KEEP 份。"""
    try:
        path = RUN_DIR / f"{manifest.get('run_id') or uuid.uuid4().hex[:12]}.json"
        _atomic_write_json(path, manifest)
        olds = sorted(RUN_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in olds[RUN_KEEP:]:
            try:
                old.unlink()
            except Exception:
                pass
        return str(path)
    except Exception as exc:  # noqa: BLE001 - 清单写失败不影响主流程
        warnings.warn(f"run manifest 写入失败: {exc}", stacklevel=2)
        return None

# 2026-11-06 用户裁定 O：通道级熔断由「布尔永久闩锁」改为时间窗，到期自动恢复取数。
# 窗长与 providers 基窗一致 15s：必须 > 闸门 io 租约 12s，否则自愈未完成就重撞。
# 2026-11-06 用户裁定 Q（M02）：与 providers 同款退避 15→30→60→120 封顶；
# 任一 baostock 查询成功即归零。基窗仍叫 BS_POISON_SEC（兼容看门狗/旧调用）。
BS_POISON_STEPS: Tuple[float, ...] = (15.0, 30.0, 60.0, 120.0)
BS_POISON_SEC = BS_POISON_STEPS[0]
_BS_POISON_UNTIL = 0.0  # 通道级熔断截止时间（time.time()）；期间后续票直接腾讯兜底
_BS_POISON_STREAK = 0   # 连续触发次数（用于取退避档位）；成功一次归零


def _current_poison_sec() -> float:
    """当前退避窗长（按连续失败次数取档，120s 封顶）。"""
    return BS_POISON_STEPS[min(_BS_POISON_STREAK, len(BS_POISON_STEPS) - 1)]


def _bs_ok() -> None:
    """baostock 查询成功一次即把退避归零（对应 providers 的“任一成功归零”）。"""
    global _BS_POISON_STREAK
    _BS_POISON_STREAK = 0
_HEAL_IMPORT_WARNED = False  # P7：cache_health 模块导入失败只告警一次，避免每次扫描刷屏


class BsLockTimeout(RuntimeError):
    """baostock 闸门限时获取失败（P0-2）：该票降级腾讯兜底，不随锁一起死等。"""


class BsQueryError(RuntimeError):
    """baostock 协议级错误（如 10002007 网络接收错误）：通道已不可用，纳入熔断。"""


class BsHistoryTooShort(RuntimeError):
    """兜底/缓存数据历史跨度不足（典型：腾讯 2021-01-04 起的约 1400 根短历史）。

    该票必须报错缺失，绝不允许落到缓存：短历史会让链/区间套整体失真。
    刻意不纳入 _BS_DOWN_ERRORS（不是通道故障，不触发熔断）。
    """


# A2（cachefix 20261102）：协议错误同属“通道挂了”，熔断后不再每票重撞 30s 超时。
# P0-3：闸门自身的错误（拿不到会话/会话已失效）同属通道级故障。
_BS_DOWN_ERRORS = (BsLockTimeout, BsQueryError, BsGateError, TimeoutError, socket.timeout)


def _history_span_ok(rows: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """数据历史是否够长（P0-1/P0-2 共用判据）。返回 (是否达标, 说明)。"""
    if not rows:
        return False, "empty"
    first = str(rows[0].get("d") or "")[:10]
    last = str(rows[-1].get("d") or "")[:10]
    if not first:
        return False, "no first date"
    if first <= BS_HISTORY_MIN_FIRST:
        return True, f"first={first}"
    if len(rows) >= BS_HISTORY_MIN_BARS:
        return True, f"bars={len(rows)}"
    try:
        span = (_dt.date.fromisoformat(last) - _dt.date.fromisoformat(first)).days / 365.25
    except Exception:
        return False, f"first={first} bars={len(rows)} span=?"
    if span >= BS_HISTORY_MIN_YEARS:
        return True, f"span={span:.1f}y"
    return False, f"first={first} last={last} bars={len(rows)} span={span:.1f}y"


def _is_offline() -> bool:
    return os.environ.get(OFFLINE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _bs_poisoned() -> bool:
    """通道是否处于熔断时间窗内（到期自动失效，不再需要重启进程）。"""
    return time.time() < _BS_POISON_UNTIL


def _poison_bs(reason: str) -> None:
    """标记 baostock 通道不可用（退避 15→30→60→120s）：窗内直接腾讯兜底，到期自动重试。

    M02：连续失败按档位递增；任一查询成功走 _bs_ok() 归零。
    """
    global _BS_POISON_UNTIL, _BS_POISON_STREAK
    bs_gate.invalidate(reason)  # P0-3：让闸门下次 acquire 重新 login，不留半死会话
    now = time.time()
    sec = _current_poison_sec()
    if now >= _BS_POISON_UNTIL:
        warnings.warn(
            f"baostock 通道降级 {sec:.0f}s(第{_BS_POISON_STREAK + 1}次: {reason})：窗内改走腾讯兜底",
            stacklevel=2,
        )
    _BS_POISON_UNTIL = now + sec
    _BS_POISON_STREAK += 1


def ang_int(t: float) -> int:
    if t <= 0:
        return 0
    r = float(int(math.floor(math.sqrt(abs(t - 1.0)) / 1.732 + 0.5)))
    if r < 1:
        r = 1.0
    rs = 3.0 * (r * r - r)
    return int(math.floor((t - rs) / (6.0 * r) * 360.0))


def lf6d(t1: float, t2: float) -> int:
    if t1 <= 0 or t2 <= 0:
        return 999
    d = abs(ang_int(t1) - ang_int(t2))
    if d > 180:
        d = 360 - d
    d -= 90 * int(math.floor(d / 90.0))
    if d > 45:
        d = 90 - d
    return d


def dev_pm1(t1: float, t2: float) -> int:
    return min(lf6d(t1, t2), lf6d(t1, t2 - 1), lf6d(t1, t2 + 1))


def pivots(x: List[float], mn: bool = True) -> List[int]:
    """金魔方语义（规则库 §3.3）：低拐点[i] := REF(L,ZN)=LLV(L,2ZN+1)。

    即极值 bar j = i-ZN 必须是 [j-ZN, j+ZN]（左右各 ZN 根的对称窗口）的极值；
    返回信号 bar i = j+ZN。2026-10-31 修正：原实现只检查 [j, j+2ZN] 单边窗口，
    与 §3.3 的口径不符，且极值序号上限 n-1-2ZN，导致长下跌末段摆动点全部漏检。
    """
    from collections import deque

    n = len(x)
    w = 2 * ZN + 1
    out: List[int] = []
    if n < w:
        return out
    dq: deque[int] = deque()

    def better(a: int, b: int) -> bool:
        return x[a] <= x[b] if mn else x[a] >= x[b]

    for k in range(w):
        while dq and better(k, dq[-1]):
            dq.pop()
        dq.append(k)
    for i in range(w - 1, n):
        lo = i - w + 1  # 窗口左端 = i-2ZN
        while dq and dq[0] < lo:
            dq.popleft()
        j = i - ZN
        if x[j] == x[dq[0]]:
            out.append(i)
        ni = i + 1
        if ni < n:
            while dq and better(ni, dq[-1]):
                dq.pop()
            dq.append(ni)
    return out


def _boundary_tag(idx: int) -> Dict[str, Any]:
    """REQ-008 方案 1（只披露，2026-11-02）：标注 d1/u1 起点是否落在数据边界。

    - idx == 0：上市首日。此时 T1 = (n-1) - v1 恒等于终1 的绝对 bar 序号，
      属构造性伪起点（300149：49.90@idx0，T1=2779 精确等于数据长度）；
    - 0 < idx < ZN：左侧不足一笔。pivots() 要求极值 bar j 满足 j-ZN >= 0 才可能
      被确认为分型，故 idx < ZN 的起点之前不存在可确认分型；
    - idx >= ZN：非边界。
    本函数仅用于解释层标注，不参与任何命中判定（gate/dev/hit 均不受影响）。
    """
    if idx == 0:
        return {"boundary_origin": True, "boundary_kind": "idx0", "boundary_lead_bars": 0}
    if idx < ZN:
        return {"boundary_origin": True, "boundary_kind": "left_insufficient_pen", "boundary_lead_bars": idx}
    return {"boundary_origin": False, "boundary_kind": None, "boundary_lead_bars": idx}


def top_k_extrema(xs: List[float], win: int, k: int = 5, min_gap: int = 0, asc: bool = False) -> List[int]:
    """窗口内前 k 个极值索引（asc=False 值大→小；asc=True 值小→大）。

    2026-11-04 用户裁定：撤除 min_gap 间距稀疏化（默认 0=不稀疏）。间距门曾把真极值挡出
    候选池（002016 8.37 当起点、真高点 9.55 被挡）。k=5 保留为计算上限，不是结构门槛。
    主点（最大/最小极值）固定取原 argmax/argmin 语义；本函数仅用于补充候选点。
    """
    n = len(xs)
    lo = max(0, n - win)
    ranked = sorted(range(lo, n), key=lambda i: xs[i], reverse=not asc)
    out: List[int] = []
    for i in ranked:
        if min_gap <= 0 or all(abs(i - j) >= min_gap for j in out):
            out.append(i)
        if len(out) == k:
            break
    return out


def _mark_sleeve(grp: List[Dict[str, Any]]) -> None:
    """同 end2（t2pos）汇聚：hit 候选按 t2pos 分组，组内 > 1 条 ⇒ 每条 sleeve=True，否则 False。"""
    by: Dict[int, List[Dict[str, Any]]] = {}
    for x in grp:
        if x["hit"]:
            by.setdefault(x["t2pos"], []).append(x)
    for xs in by.values():
        for x in xs:
            x["sleeve"] = len(xs) > 1


def _dedup_end1(grp: List[Dict[str, Any]], higher_better: bool) -> None:
    """同终1只取结构最高起点（2026-10-31 用户裁定）。

    同一 tag 下多个补充候选锁定同一终1 时，只保留结构权重最高者（跌链取起点价最高，
    涨链取起点价最低），其余一律置 hit=False——即便它 dev 更小，也不得替代结构更强者。
    结构权重比较在全部候选上进行（含未命中的），因为「更高权重点本身不中」正是要剔除
    低权重点替代报出的场景（300075：32.89 dev=10 不中，29.10 dev=1 曾上位）。
    """
    best: Dict[int, Dict[str, Any]] = {}
    for x in grp:
        if x["v1"] >= 900000:
            continue
        cur = best.get(x["v1"])
        if cur is None or (x["price"] > cur["price"] if higher_better else x["price"] < cur["price"]):
            best[x["v1"]] = x
    for x in grp:
        if x["v1"] < 900000 and best[x["v1"]] is not x:
            x["hit"] = False


def seg_endpoint_bars(rows: List[Dict[str, Any]]) -> set[int]:
    h = [r["h"] for r in rows]
    l = [r["l"] for r in rows]
    kt, _ = build_bi_fml(h, l)
    return {j for j, t in enumerate(kt) if t in (1, -1)}


def struct_points(rows: List[Dict[str, Any]]) -> List[Tuple[int, str, float]]:
    """区间套锚点池：金魔方笔端点（P = 父层终1 与终2 之间的候选点即笔端点）。

    2026-10-31 用户裁定（300075 407-1156）：锚点池由「中枢核心点 gg1/gg2/dd1/dd2」
    放宽为「笔端点」——25.22 是笔端点但不在中枢核心点里（该中枢 gg2 是 25.75@pos804，
    已早于终1 498），若只用中枢点会退到 18.19 并算出 dev=19 不成立。
    返回全部笔端点 [(idx, 'H'|'L', price)]，由 _nest_chain 在 (终2, 终1) 内按方向取最强。
    """
    from p21_engine.chan_struct import pens

    return list(pens(rows))


def _nest_chain(
    x: Dict[str, Any],
    pts: List[Tuple[int, str, float]],
    rows: List[Dict[str, Any]],
    last: int,
    piv: Optional[Iterable[int]] = None,
) -> Optional[Dict[str, Any]]:
    """B链区间套：同一个起点，外层(起→终2) 与子层跨度同质收敛。

    量法由 NEST_BASE 切换（2026-11-06 用户裁定：默认回退共终点）：
      "common_end"（默认）：To = 起点→终2、Ti = 子层起点→终2；子层起点跌链取 H、涨链取 L；
      "common_start"（保留备用）：To = 起点→终2、Ti = 起点→子层起点；子层起点跌链取 L、涨链取 H。

    结构复制点：小结构复制大结构，子层起点必须落在父层**终1 与终2 之间**
    （终2pos < 子层起点pos < 终1pos；即从子层起点到终2 的这一段就是大结构的末段）；
    子层起点池 = 笔端点，取「区间内该方向结构最强的那一个」
    （共终点：跌链价最高 / 涨链价最低；共起点：跌链价最低 / 涨链价最高），
    不换点凑数（红线：dev 是验证工具，不是选点工具）。
    收敛判据：子层转动更快、外层更慢，二者必收敛；数值上用 dev_pm1(To, Ti) <= TOL
    检验，Ti >= NEST_MIN_BARS(60) 保证子层跨度够长。
    幅度比 (幅度_外层/幅度_子层) 仅作参考输出（费根鲍姆 α≈2.5029 印证），不参与判定
    （用户 2026-10-31 裁定「幅度只是参考，不是硬性规定」）。

    ⚠ 与终1「子层端点」档不是同一套：该档固定在选点端走共起点语义（决定 v1）；
    本函数作用于**已命中链**、只做第二组角度校验（计入共振、不新增 hits），默认共终点。

    口径分工（2026-11-06 用户裁定，方案 A「口径分层，不动取点」）：
      本函数选的是**子层锚点**，点池 = 笔端点，取法与收敛量法都不动；
      「段端点」是对**终1** 的条件（父链/子链的终1），只属于「复制成立」这一级的
      必要条件，不在本函数内判，也不改变这里的锚点取点与 dev 口径。
      出链（hit）对终1 的要求仍是笔端点，由 rule0 的 r0_term1_legal 管。

    2026-11-01 用户裁定 A：同时算出内层自建链（子层起点→终2 自己的 T1/T2/dev，字段
    `T1/end1_*/dev_inner/inner_ok`）；`inner_ok` 为真时子层起点按独立起点计入共振。
    v7.93o（2026-11-10 终裁）：内层终1 改走与外层同一个池、同一把纯价格尺、同一套硬门，
    并输出两态 `inner_state`（ok / reject，空池=reject）；reject 不计入 inner_ok 与共振记账。
    形参 piv 自 v7.93o 起不再使用（保留以兼容调用点）。
    """
    up = bool(x["up"])
    t2pos = int(x["t2pos"])
    v1 = int(x["v1"])
    common_start = (NEST_BASE == "common_start")
    # 方向：共起点 = 与终1 同向（跌 L / 涨 H）；旧共终点口径 = 跌 H / 涨 L
    want = ("H" if up else "L") if common_start else ("L" if up else "H")
    cand = [c for c in pts if c[1] == want and v1 > (last - c[0]) > t2pos]
    if not cand:
        return None
    # 结构最强者（只取最强、不换点），方向随口径：
    #   共起点：跌链价最低（min L）、涨链价最高（max H）
    #   共终点：跌链价最高（max H）、涨链价最低（min L）
    if common_start:
        i, _, p = (max(cand, key=lambda c: c[2]) if up else min(cand, key=lambda c: c[2]))
    else:
        i, _, p = (min(cand, key=lambda c: c[2]) if up else max(cand, key=lambda c: c[2]))
    anchor_pos = last - i
    ti_seg = anchor_pos - t2pos            # 子层起点→终2（内层自建链仍用它）
    to = int(x["T2"])                      # 起点→终2
    ti = (v1 - anchor_pos) if common_start else ti_seg   # 共起点：起点→子层起点
    dev = dev_pm1(to, ti)
    ok = bool(dev <= TOL and ti >= NEST_MIN_BARS)
    e2 = rows[last - t2pos]
    e2p = float(e2["h"] if up else e2["l"])
    amp_o = abs(float(x["price"]) - e2p)
    amp_i = (abs(float(x["price"]) - float(p)) if common_start
             else abs(float(p) - e2p))
    # 内层自建链（2026-11-01 裁定 A，2026-11-10 v7.93o 终裁改取点）：锚点→终2 本身也必须
    # 是一条合格链，才允许作为独立链计入 independent_origins。
    # v7.93o：内层终1 与外层**同一个池 / 同一把纯价格尺 / 同一套硬门**——直接复用外层
    # 同一个 _seg_end1_cands（P3 周线段端点、running EPS=0、严格开区间、T1>=60、dev<=5），
    # 不新增过滤、不放宽任何门；取点 = 候选内池内价格极值（涨链最高 h / 跌链最低 l）。
    # 不做「撑两层」判断（终裁）。
    # 两态（终裁，空池=不成立）：ok=有候选且比较键定出唯一最优；
    #   reject=① 池空（窗口内无同向端点，或候选全被门挡掉，reason=empty_pool）；
    #          ② 极值价打平、分不出高下（reason=tie_price，宁可拒也不猜）。
    inner_cands = _seg_end1_cands(rows, up, last - anchor_pos, t2pos, anchor_pos)
    inner_tie = 0
    just = "h" if up else "l"
    if not inner_cands:
        inner_state, inner_reason = "reject", "empty_pool"
        t1i, dev_i = 0, 999
        end1_date, end1_price = None, None
    else:
        src = [float(r[just]) for r in rows]
        ext = (max(src[last - v] for v in inner_cands) if up
               else min(src[last - v] for v in inner_cands))
        at = [v for v in inner_cands if abs(src[last - v] - ext) <= EPS]
        inner_tie = len(at)
        if inner_tie > 1:
            # 同价不同 bar：比较键打平 → 机器直接拒（终裁「宁可拒也不猜」，不留人工位）
            inner_state, inner_reason = "reject", "tie_price"
            t1i, dev_i = 0, 999
            end1_date, end1_price = None, None
        else:
            pick = max(at)              # 唯一极值；同价取时间最早（bar 最小 / pos 最大）
            t1i = anchor_pos - pick
            dev_i = dev_pm1(t1i, ti_seg)
            b = last - pick
            inner_state, inner_reason = "ok", "ok"
            end1_date, end1_price = rows[b]["d"], float(src[b])
    inner_ok = (inner_state == "ok")
    return {
        "ok": ok,
        # 收敛量法：common_end（现行）/ common_start（备用回退）——与 NEST_BASE 默认一致
        "base": NEST_BASE,
        "anchor_date": rows[i]["d"],
        "anchor_price": float(p),
        "anchor_pos": anchor_pos,
        "To": to,
        "Ti": ti,
        "dev": dev,
        # 内层自建链（锚点→终2 自己的 T1/T2 与 dev），inner_ok 决定是否计独立起点
        "T1": t1i,
        "end1_date": end1_date,
        "end1_price": end1_price,
        "dev_inner": dev_i,
        "inner_ok": inner_ok,
        # v7.93o 区间套两态（ok / reject）：仅 ok 进共振记账；reject 单独披露、不计分
        "inner_state": inner_state,
        "inner_reason": inner_reason,
        "inner_cands": len(inner_cands),
        "inner_tie": inner_tie,
        # 参考值：幅度比≈2.5 即费根鲍姆 α 印证，不作判定（2026-10-31 用户裁定）
        "amp_ratio": round(amp_o / amp_i, 3) if amp_i > 0 else None,
    }


def _c_scale(price: float, up: bool) -> Optional[float]:
    """C链价格刻度（周期二，规则库 §8b / 10.4）：跌用 Th、涨用 Tl，与 C 是 H/L 无关。

    Th = 50(√(4C−3)+1)、Tl = 50(√(4C−3)−1)；C 为起点不复权极限价，先归一化：
    C>100 → ÷100，C<1 → ×100（指数/高价/低价同口径）。浮点直传，不预取整。
    """
    c = float(price)
    if c <= 0:
        return None
    if c > 100.0:
        c /= 100.0
    elif c < 1.0:
        c *= 100.0
    v = 4.0 * c - 3.0
    if v <= 0:
        return None
    root = math.sqrt(v)
    return 50.0 * (root - 1.0) if up else 50.0 * (root + 1.0)


def _cchain(x: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """C链判定（2026-10-31 用户裁定：并入独立共振链）。

    起点极限价的 C 链刻度 T_c 对 **T2**（起点→终2 的 B链周期）比 LF6D，
    dev_pm1 ≤ TOL 即 C链成立；成立项由 build_resonance_points 计入 chains/min_dev。
    002407 印证：起点 9.30 → Tl=242.40 ≡ T2=430（dev=3 ★）。
    """
    tp = _c_scale(float(x["price"]), bool(x["up"]))
    if tp is None:
        return None
    t2 = int(x["T2"])
    dev = dev_pm1(tp, t2)
    return {"ok": bool(dev <= TOL), "T_scale": round(tp, 2), "T2": t2, "dev": dev}


# C1 终2 取点来源（2026-11-04 用户裁定：取消 N 参数）。
#   "bar400"    = 默认，不接线：近 400 根内同向 bar 极值（v7.92 生产口径，逐字节等价改前）
#   "seg_win30" = 已落代码但未启用：最近 30 根日线内的段端点取同向极值；无段端点则该向不出链
TERM2_SOURCE = "bar400"


def _term2_bar(rows: List[Dict[str, Any]], last: int, up: bool,
               seg_pool: Optional[List[Dict[str, Any]]] = None) -> Optional[int]:
    """终2 的 bar 下标（C1 唯一改点）。

    默认口径与改前完全一致：近 400 根内 up 取 h 最高 / down 取 l 最低。
    仅当 TERM2_SOURCE == "seg_win30" 时改走 origin_pool.term2_from_seg_pool，
    返回 None 表示「该向最近 30 根内没有同向段端点」-> 不出链。
    """
    n = len(rows)
    if TERM2_SOURCE == "seg_win30":
        p = origin_pool.term2_from_seg_pool(seg_pool or [], last, up)
        return None if p is None else int(p["bar"])
    if up:
        return max(range(max(0, n - 400), n), key=lambda i: rows[i]["h"])
    return min(range(max(0, n - 400), n), key=lambda i: rows[i]["l"])


def analyze(rows: List[Dict[str, Any]], window: int = WIN30,
            code: Optional[str] = None,
            listing: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
    n = len(rows)
    if n < 2 * ZN + 5:
        return None
    last = n - 1
    h = [r["h"] for r in rows]
    l = [r["l"] for r in rows]
    d = [r["d"] for r in rows]

    def pos(i: int) -> int:
        return last - i

    # 2026-11-08（v7.93e 用户裁定，B 口径）：终1 候选池整张档位表下线，改为「日线段端点池
    # 单一路径」——见下方 seg_end1。年低/年高/aw/区间极值/子层端点各档与其取点函数一并删除；
    # 起点池（pool_weekly_fact）、终2（bar400）、隐藏 running 门、不破起点、dev<=5 均不动。

    # 2026-11-04 裁定 1-B（用户选定 B）：起点只能来自笔端点（chan_struct.pens）。
    # 实现口径：直接以笔序列端点作为趋势分段起点——H 笔作跌链起点、L 笔作涨链起点；
    # d1/d2/d3（u1/u2/u3）档位语义保留（史高 / 史高之后最高 / 近 1500 高），只把候选池
    # 从「原始 argmax/argmin」换成「同一窗口内的笔端点按同一定义取极值」。
    # 不选「窗口内最近的笔端点」：那要再引入两个参数（取左邻还是右邻、窗口多宽），
    # 且可能取到非极值端点，把「起点 = 该段最高/最低」的语义改掉；笔端点本身已是
    # 前后 K 线确认过的转折点，直接作为起点不需要二次选择。
    _pens = struct_points(rows)   # rule0 入参，保留（第 0 号规则仍按笔序列验端点）
    # 方案 B（2026-11-05 用户裁定）：并池是唯一决定 hit 的起点来源。
    # 并池 = 日段端点 ∪ 周段端点 ∪ {上市首日, 全史最高, 全史最低}；
    # 周段点已回落到「产生周极值的那根日线 bar」并取该 bar 的 h/l，入池后一律只认日线坐标。
    # 入池之后（终1/终2/T1/T2/dev/chain_count/independent/命中/排序/展示）周线时间不再参与。
    _pool_stats: Dict[str, Any] = {}
    _pool = origin_pool.origin_pool(rows, code=code, listing=listing, stats=_pool_stats)
    # 2026-11-05 用户裁定（F）：起点池只用周线端点（src 含 seg_weekly 的点，含其与日段/事实的
    # 组合），fact_listing / fact_high / fact_low 及纯事实组合不再当起点；锚点池（终1）不受影响。
    # 2026-11-06 用户裁定（J）：起点池 = 周线端点 ∪ 三个事实点——保留 src 含 seg_weekly 的点，
    # 以及 src 含 fact_ 的点（fact_listing / fact_high / fact_low）；纯 seg 继续排除。
    if START_SOURCE == "pool_weekly":
        _pool = [p for p in _pool if "seg_weekly" in (p.get("src") or "")]
    elif START_SOURCE == "pool_weekly_fact":
        _pool = [p for p in _pool
                 if "seg_weekly" in (p.get("src") or "") or "fact_" in (p.get("src") or "")]
    _pool_h = [p for p in _pool if p.get("type") == "H"]
    _pool_l = [p for p in _pool if p.get("type") == "L"]
    if not _pool_h or not _pool_l:
        return {"N": n, "first": d[0], "last": d[-1], f"hits{window}": [],
                "_pens": _pens, "observed": [], "pool_stats": _pool_stats}

    # C1 终2（2026-11-04 用户裁定）：默认仍走 _term2_bar 的 "bar400" 分支（不接线）。
    # 仅当 TERM2_SOURCE=="seg_win30" 才计算段端点池；该向无段端点时 end2=None -> 不出链。
    _seg_pool = None
    if TERM2_SOURCE == "seg_win30":
        _seg_pool = origin_pool.seg_points_daily(rows) + origin_pool.seg_points_weekly(rows)
    e2d = _term2_bar(rows, last, False, _seg_pool)
    e2u = _term2_bar(rows, last, True, _seg_pool)
    down_end2 = pos(e2d) if e2d is not None else None
    up_end2 = pos(e2u) if e2u is not None else None

    low_piv = set(pivots(l, True))
    high_piv = set(pivots(h, False))

    def start_hold_ok(up: bool, start_bar: int, hi_bar: int) -> bool:
        """不破起点（2026-11-05 用户裁定 G）：期间极值不得越过起点极值。

        主句（唯一判据，整链一次比较）：起点 bar 之后到 hi_bar（含）的期间极值，
        不得高于起点最高价（跌链）/ 不得低于起点最低价（涨链）。
        拆段A/段B 仅用于归因报数（能分开说「毙在起点→终1」还是「毙在终1→终2」），
        判定等价于整链一次比较——不是两道独立判据。

        基准 = 起点最高价 / 起点最低价，显式取起点那根 bar 的原始字段：
            start_ph = rows[start_bar]["h"]   跌链基准（起点是高点）
            start_pl = rows[start_bar]["l"]   涨链基准（起点是低点）
        不得改取池点 price / 收盘 / 区间自身极值。
        start_bar = 起点 bar 索引，hi_bar = 校验段右端点 bar 索引（含）。
        跌链 max(high) > start_ph 才毙，涨链 min(low) < start_pl 才毙；等号允许。
        起点 bar 自身不计入（从 start_bar+1 起），端点 bar 计入（hi_bar+1 切片）。
        AUDIT_START_HOLD=False 时一律通过，仅供 A/B 复盘复现旧口径。
        """
        if not AUDIT_START_HOLD:
            return True
        start_ph = float(rows[start_bar]["h"])   # 起点最高价（跌链唯一基准）
        start_pl = float(rows[start_bar]["l"])   # 起点最低价（涨链唯一基准）
        seg = (l if up else h)[start_bar + 1:hi_bar + 1]
        if not seg:
            return True
        return (min(seg) >= start_pl) if up else (max(seg) <= start_ph)

    # ---- v7.93e（2026-11-08 用户裁定，B 口径）：终1 = 日线段端点池单一路径 ----------
    # 池：origin_pool.seg_points_daily(rows) 的 legal=True 日线段端点，同向（跌链 L / 涨链 H）。
    # 窗口：起点 bar < 终1 bar < 终2 bar（开区间）。终点2 仍走 _term2_bar 的 bar400。
    # v7.93j 顺序（= v7.93i A1 + running 门恢复）：
    #       候选 = 池窗口同向点 ∩ running 合格（跌链 l[b] <= min(l[起点..b]) / 涨链镜像，EPS=0.0）
    #       → 候选内取价格极值（同价取最早）→ 不破起点 → T1>=NEST_MIN_BARS(60)
    #       → gap(现 False) → dev<=5；极值点破门即无终1，不回退次极值。
    # 六档表（区间最低 / 年低 / aw / 子层端点）整表下线，语义收敛为这一条路径。
    _seg_daily_cache: Dict[str, List[int]] = {}

    def _seg_daily_of(tp: str) -> List[int]:
        """日线段端点 bar（升序），按 type 缓存，同一票只算一次。"""
        if tp not in _seg_daily_cache:
            _seg_daily_cache[tp] = sorted({int(p["bar"]) for p in origin_pool.seg_points_daily(rows)
                                           if p.get("type") == tp})
        return _seg_daily_cache[tp]

    # v7.93k（2026-11-09 用户裁定）：终1 候选池改周线段端点（P3），与起点池同粒度。
    # _seg_daily_of 保留日线口径，只服务 term1_is_seg 披露字段，不参与终1 取点。
    _seg_weekly_cache: Dict[str, List[int]] = {}

    def _seg_weekly_of(tp: str) -> List[int]:
        """周线段端点（落回周内极值日线 bar，升序），按 type 缓存，同一票只算一次。"""
        if tp not in _seg_weekly_cache:
            _seg_weekly_cache[tp] = sorted({int(p["bar"]) for p in origin_pool.seg_points_weekly(rows)
                                            if p.get("type") == tp})
        return _seg_weekly_cache[tp]

    def seg_end1(up: bool, start: int, c: int) -> tuple[str, int, Optional[int]]:
        """终1 首遍占位（v7.93l = 变体 D）：返回 (档名, 占位终1 pos, 段A 越界 bar)。

        D 口径（2026-11-09 用户裁定）：
          候选 = P3 周线段端点池同向点 ∩ 窗口 (起点bar, 终2bar) 开区间 ∩ running 门；
          首遍只做占位：在 running 合格、T1>=60、dev<=5 的候选里取时间最早（bar 最小），
          不验段A（段A 已由 run() 的整区间「不破起点」覆盖）、不验支撑。
          占位仅用于判定 gate / hit 并生成两级支撑底册；最终终1 由
          apply_two_level_selection 在「撑两级 → 时间最早」后重算。
        """
        t2pos = up_end2 if up else down_end2
        if t2pos is None:
            return "无", 999999, None
        t2bar = last - t2pos
        cand = [b for b in _seg_weekly_of("H" if up else "L") if c < b < t2bar]
        # running 门（候选阶段，EPS=0.0）：涨链 h[b] >= max(h[起点..b])、跌链 l[b] <= min(l[起点..b])
        if up:
            cand = [b for b in cand if h[b] >= max(h[c:b + 1]) * (1 - EPS)]
        else:
            cand = [b for b in cand if l[b] <= min(l[c:b + 1]) * (1 + EPS)]
        cand = [b for b in cand if (b - c) >= NEST_MIN_BARS]
        if not cand:
            return "无", 999999, None
        T2 = start - t2pos
        # v7.93l：dev<=5 是 D 的硬门，首遍占位必须遵守（否则 hit 会被占位点 dev>5 误杀，
        #          导致「链内另有点 dev<=5 且撑两级」的链整条丢失）。
        if AUDIT_DEV_GATE:
            cand = [b for b in cand if dev_pm1(b - c, T2) <= DEV_TOL_AUDIT]
        if not cand:
            return "无", 999999, None
        b = min(cand)                       # 时间最早（占位；最终点由两级选择决定）
        return "段端点池", last - b, None

    def run(idx: int, up: bool, tag: str, win: int) -> Dict[str, Any]:
        v = pos(idx)
        t2pos = up_end2 if up else down_end2
        if t2pos is None:
            # C1 新口径（未启用）：该向最近 30 根内没有同向段端点 -> 该向不出链。
            # 只出现在 TERM2_SOURCE=="seg_win30"；默认 "bar400" 下 end2 恒非 None。
            return {
                "tag": tag, "up": up, "pos": v, "price": (l if up else h)[idx],
                "date": d[idx], "nm": "无", "v1": 999999, "t2pos": None,
                "T1": 0, "T2": 0, "delta": 0, "gate": False, "dev": 999,
                "dev_label": "无法对账", "delta_label": "无法对账",
                "dev_gate_active": AUDIT_DEV_GATE, "delta_gate_active": AUDIT_GAP_GATE,
                "audit_note": "终2 无同向段端点，该向不出链", "hit": False,
                "seg_ok": None, "seg_dist": None,
            }
        nm, v1, a_viol = seg_end1(up, v, idx)
        t1 = v - v1
        t2 = v - t2pos
        delta = v1 - t2pos
        # 不破起点（2026-11-05 用户裁定 G）：主句 = 并区间一次比较 `(起点bar, 终2bar]`。
        # 跌链 max(h) over (起点bar, 终2bar] <= 起点 bar 的 h；涨链镜像 min(l) >= 起点 bar 的 l。
        # v7.93m 实际口径：段A（起点→终1）**不是**终1 候选门——seg_end1 内不校验段A，
        #   也不存在「破段A 即整链无终1」的路径。并区间一旦越界就整链 return「无」（gate=False），
        #   判定只依赖起点 bar 与终2 bar，与终1 落在哪一点无关；段A/段B 的拆分仅用于归因。
        #   因此 apply_two_level_selection 重选终1 后也不需（且不会）重跑本门。
        # ⚠ 基准只能取 rows[start_bar]["h"/"l"]（此处 start_bar=idx）。改成终1 bar 的 h/l，
        #   基准就被换成终1 的价，规则当场失效。
        # 段B 违约在 gate 之前直接返回「无/999999」形态，与六档全败的返回一致。
        if (AUDIT_START_HOLD and v1 < 900000
                and not start_hold_ok(up, idx, last - t2pos)):
            _bar = next(i for i in range(idx + 1, last - t2pos + 1)
                        if ((l[i] < float(rows[idx]["l"])) if up else (h[i] > float(rows[idx]["h"]))))
            # v7.93n（2026-11-10 用户裁定，方案②）：只补归属标签，**不动判定**。
            #   违约 bar 落在 [起点 bar, 终1 bar] -> "A"；落在 (终1 bar, 终2 bar] -> "B"。
            #   不改 hold_ok/start_hold_ok 的任何逻辑，也不恢复「破段A 即整链无终1」语义。
            _t1bar = last - v1
            _seg = "A" if _bar <= _t1bar else "B"
            return {
                "tag": tag, "up": up, "pos": v, "price": (l if up else h)[idx],
                "date": d[idx], "nm": "无", "v1": 999999, "t2pos": t2pos,
                "T1": t1, "T2": t2, "delta": delta, "gate": False, "dev": 999,
                "dev_label": "无法对账", "delta_label": "无法对账",
                "dev_gate_active": AUDIT_DEV_GATE, "delta_gate_active": AUDIT_GAP_GATE,
                "audit_note": f"{START_HOLD_LABEL}越界(段{_seg})，该链不合格", "hit": False,
                "hold_reject_seg": _seg, "hold_reject_bar": _bar,
                "hold_reject_price": float((l if up else h)[_bar]),
                "seg_ok": None, "seg_dist": None,
            }
        # AUDIT ONLY（2026-11-04 第 2 档）：Δ>=20 不再作为出局条件；仅当 A/B 复盘置 true 时复现旧口径
        # v7.93e：终1 收敛为段端点池单一路径，T1 下限统一 NEST_MIN_BARS(60)（选点端已过一次）。
        t1_min = NEST_MIN_BARS
        gate = (
            t1 >= t1_min
            and t2 >= DATA_MIN_BARS
            and (not AUDIT_GAP_GATE or delta >= GAP_BARS_AUDIT)
            and t2pos < win
            and (v - t2pos) > 1
            and v1 < 900000
        )
        dev = dev_pm1(t1, t2)  # 照算；AUDIT_DEV_GATE=True 时参与 hit（A1 保留）
        dev_label = ("无法对账" if t1 >= 900000 else
                     ("一致(≤5)" if dev <= DEV_TOL_AUDIT else "可疑(>5)"))
        delta_label = "无法对账" if v1 >= 900000 else ("近邻(Δ<20)" if delta < GAP_BARS_AUDIT else "正常")
        # dev<=5 在当前配置下是出局条件（AUDIT_DEV_GATE=True）
        hit = bool(gate and (not AUDIT_DEV_GATE or dev <= DEV_TOL_AUDIT))
        rec = {
            "tag": tag,
            "up": up,
            "pos": v,
            "price": (l if up else h)[idx],
            "date": d[idx],
            "nm": nm,
            "v1": v1,
            "t2pos": t2pos,
            "T1": t1,
            "T2": t2,
            "delta": delta,
            "gate": gate,
            "dev": dev,
            "dev_label": dev_label,
            "delta_label": delta_label,
            "dev_gate_active": AUDIT_DEV_GATE,
            "delta_gate_active": AUDIT_GAP_GATE,
            "audit_note": (f"角度{dev_label}；间隔{delta_label}；"
                           f"dev门生效={AUDIT_DEV_GATE}，Δ门生效={AUDIT_GAP_GATE}"),
            "hit": hit,
            "seg_ok": None,
            "seg_dist": None,
        }
        # 段A 归因（2026-11-05 用户裁定 I）：全池无终1、且至少一个段端点因段A 越界被 continue -> 标 A。
        # 出了终1、但段B 越界 -> 在 early return 里已标 B；其余情形不打标。
        if v1 >= 900000 and a_viol is not None:
            rec["hold_reject_seg"] = "A"
            rec["hold_reject_bar"] = a_viol
            rec["hold_reject_price"] = float((l if up else h)[a_viol])
        return rec

    def _flag(x: Dict[str, Any], authority: bool, source_set: str) -> Dict[str, Any]:
        """方案 B 输出标记：谁决定命中（pool_authority）、是否只观察、来源集。"""
        x["pool_authority"] = bool(authority)
        x["observed_only"] = not authority
        x["source_set"] = source_set
        x["src"] = source_set
        if not authority:
            x["endpoint_confirmed"] = False
        return x

    def _build_legacy(win: int) -> List[Dict[str, Any]]:
        """旧 1500 口径 1:1 搬迁（史高/史高之后/近1500前5 + 对应涨链）。

        方案 B 下本函数只产观察记录（hit 由调用方清零），不参与命中、不参与计数。
        """
        _ph = [p for p in _pens if p[1] == "H"]
        _pl = [p for p in _pens if p[1] == "L"]
        if not _ph or not _pl:
            return []
        hi = max(_ph, key=lambda p: (p[2], p[0]))[0]
        lo = min(_pl, key=lambda p: (p[2], -p[0]))[0]
        _h_after = [p for p in _ph if p[0] > hi]
        _l_after = [p for p in _pl if p[0] > lo]
        d2i = max(_h_after, key=lambda p: (p[2], p[0]))[0] if _h_after else None
        u2i = min(_l_after, key=lambda p: (p[2], -p[0]))[0] if _l_after else None
        d1 = run(hi, False, "d1史最高", win)
        d1.update(_boundary_tag(hi))
        d2 = run(d2i, False, "d2史高之后最高", win) if d2i is not None else None
        _rec_h = [p for p in _ph if p[0] >= max(0, n - RECENT_WINDOW)]
        _rec_h.sort(key=lambda p: (-p[2], -p[0]))
        d3s = [run(p[0], False, "d3近1500高", win) for p in _rec_h[:5]]
        for x in d3s:
            x["hit"] = x["hit"] and x["pos"] < pos(hi) and (d2 is None or x["pos"] != d2["pos"])
        if d3s:
            _dedup_end1(d3s, True)
            d3s[0]["hit"] = d3s[0]["hit"] and not (d1["hit"] or (d2["hit"] if d2 else False))
        u1 = run(lo, True, "u1史最低", win)
        u1.update(_boundary_tag(lo))
        u2 = run(u2i, True, "u2史低之后最低", win) if u2i is not None else None
        _rec_l = [p for p in _pl if p[0] >= max(0, n - RECENT_WINDOW)]
        _rec_l.sort(key=lambda p: (p[2], -p[0]))
        u3s = [run(p[0], True, "u3近1500低", win) for p in _rec_l[:5]]
        for x in u3s:
            x["hit"] = x["hit"] and x["pos"] < pos(lo) and (u2 is None or x["pos"] != u2["pos"])
        if u3s:
            _dedup_end1(u3s, False)
            u3s[0]["hit"] = u3s[0]["hit"] and not (u1["hit"] or (u2["hit"] if u2 else False))
        down = [x for x in ([d1, d2] + d3s) if x]
        up = [x for x in ([u1, u2] + u3s) if x]
        _mark_sleeve(down)
        _mark_sleeve(up)
        return down + up

    # 并池起点 → 全量出链（不再做「前 5 / 史高之后」的截断）
    _ph_sorted = sorted(_pool_h, key=lambda p: (-float(p["price"]), int(p["bar"])))
    _pl_sorted = sorted(_pool_l, key=lambda p: (float(p["price"]), -int(p["bar"])))
    pool_down: List[Dict[str, Any]] = []
    for p in _ph_sorted:
        x = run(int(p["bar"]), False, f"池高·{p.get('src') or 'unknown'}", window)
        x["endpoint_confirmed"] = (p.get("level") in ("daily", "weekly"))
        x["pool_src"] = p.get("src")
        x["pool_level"] = p.get("level")
        x["pool_srcs"] = p.get("srcs")
        x["pool_price"] = p.get("price")
        pool_down.append(x)
    pool_up: List[Dict[str, Any]] = []
    for p in _pl_sorted:
        x = run(int(p["bar"]), True, f"池低·{p.get('src') or 'unknown'}", window)
        x["endpoint_confirmed"] = (p.get("level") in ("daily", "weekly"))
        x["pool_src"] = p.get("src")
        x["pool_level"] = p.get("level")
        x["pool_srcs"] = p.get("srcs")
        x["pool_price"] = p.get("price")
        pool_up.append(x)
    pool_all = pool_down + pool_up
    legacy_all = _build_legacy(window) if (OBSERVE_LEGACY or START_SOURCE == "legacy1500") else []

    raw: List[tuple[int, List[Dict[str, Any]]]] = []
    for win in (window,):
        if START_SOURCE == "legacy1500":
            auth_set, auth_src, obs_set, obs_src = legacy_all, "legacy1500", pool_all, "pool"
        else:
            auth_set, auth_src, obs_set, obs_src = pool_all, "pool", legacy_all, "legacy1500"
        for x in auth_set:
            if auth_src == "legacy1500":
                x["endpoint_confirmed"] = True
            _flag(x, True, auth_src)
        for x in obs_set:
            x["hit_calc"] = bool(x.get("hit"))   # 旧判定结果留档，仅披露
            x["hit"] = False                     # 观察集绝不进 hits / 绝不计数
            _flag(x, False, obs_src)
        raw.append((win, auth_set))

    need_seg = any(x["hit"] for _, grp in raw for x in grp)
    endpoints = seg_endpoint_bars(rows) if need_seg else None
    # 2026-11-06（只披露，不参与任何判定）：终1 是否落在「日线段端点」集合内。
    # 语义：**是否成段，不等于是否结构点**。出链（hit）对终1 的要求只是笔端点，
    #   由 rule0 的 r0_term1_legal 管（见下方 rule0 组装处），不在这里判；
    #   段端点只在「复制成立」这一级当必要条件（口径见施工备忘清单 M16 详述）。
    # 口径必须与起点池同一生产者：origin_pool.seg_points_daily =
    #   endpoint_rules.seg_points -> legal_sets 只留 seg_legal；
    # 不用 seg_endpoint_bars()（未过 legal_sets 的笔端点 ±2bar 近似），也不另造集合。
    # 方向取同向：跌链终1 是低点 -> "L"，涨链终1 是高点 -> "H"。
    _seg_daily_bars: Dict[str, set] = {"L": set(), "H": set()}
    if need_seg:
        # v7.93e：与 seg_end1 共用同一份缓存，不再重复计算 seg_points_daily。
        for _tp in ("L", "H"):
            _seg_daily_bars[_tp] = set(_seg_daily_of(_tp))
    for win, grp in raw:
        for x in grp:
            if x["hit"]:
                t1_bar = last - x["v1"]
                dist = min(abs(b - t1_bar) for b in endpoints)
                x["seg_dist"] = dist
                x["seg_ok"] = dist <= SEG_TOL
                x["term1_is_seg"] = bool(t1_bar in _seg_daily_bars["H" if x["up"] else "L"])

    # B链区间套（量法由 NEST_BASE 切换，默认共终点）：只对已命中的链做第二组
    # 角度校验，计入共振、不新增 hits、不计强度。子层起点池（笔端点）按票只算一次（无命中不算）。
    cores: Optional[List[Tuple[int, str, float]]] = None
    for _, grp in raw:
        for x in grp:
            if x["hit"]:
                if cores is None:
                    cores = struct_points(rows)
                nst = _nest_chain(x, cores, rows, last, high_piv if x["up"] else low_piv)
                # 输出只披露成立项（2026-10-31 用户裁定）：有锚点但 dev 不中的链不对外暴露
                x["nest"] = nst if (nst is not None and nst["ok"]) else None
                # v7.93o：区间套两态（ok / reject）对全部命中链可见，不随 nest.ok 过滤；
                # 池空/无锚点/打平一律 reject，单独披露、不计分、不告警。
                if nst is None:
                    x["nest_inner"] = {"state": "reject", "reason": "no_anchor",
                                       "T1": 0, "dev": 999, "end1_date": None,
                                       "end1_price": None, "cands": 0, "tie": 0,
                                       "anchor_pos": 0}
                else:
                    x["nest_inner"] = {
                        "state": nst.get("inner_state") or "reject",
                        "reason": nst.get("inner_reason") or "",
                        "T1": int(nst.get("T1") or 0),
                        "dev": int(nst.get("dev_inner") if nst.get("dev_inner") is not None else 999),
                        "end1_date": nst.get("end1_date"),
                        "end1_price": nst.get("end1_price"),
                        "cands": int(nst.get("inner_cands") or 0),
                        "tie": int(nst.get("inner_tie") or 0),
                        "anchor_pos": int(nst.get("anchor_pos") or 0),
                    }
                # C链（价格刻度，2026-10-31 用户裁定）：成立才挂，不成立不披露
                cc = _cchain(x)
                x["cchain"] = cc if (cc is not None and cc["ok"]) else None

    return {
        "N": n,
        "first": d[0],
        "last": d[-1],
        f"hits{window}": [x for x in raw[0][1] if x["hit"]],
        # 观察集：独立键，绝不由 hits 承载；hit 恒 False、observed_only 恒 True
        "observed": obs_set,
        "_all_chains": pool_all,   # 新增：全量链（pool_down+pool_up，含 gate=False 者），
                                   # 仅供 scan_stream 构建子层快照；私有键，不进 hits/observed
        "pool_stats": _pool_stats,
        # 起点与第 0 号规则共用同一份笔序列（裁定 1-B），避免 scan 里再算一次。
        "_pens": _pens,
    }


def to_baostock(code: str) -> str:
    code = code.strip().lower()
    if "." in code:
        return code
    if code.startswith(("6", "9")):
        return f"sh.{code}"
    return f"sz.{code}"


FULL_START = "2005-01-01"


def _cache_key(code: str) -> str:
    return code.replace(".", "_")


def _cache_path(code: str) -> Path:
    return CACHE_DIR / f"{_cache_key(code)}.json"


def _legacy_cache_paths(code: str) -> List[Path]:
    return sorted(CACHE_DIR.glob(f"{_cache_key(code)}_*.json"))


_CACHE_LOCKS: Dict[str, threading.Lock] = {}
_CACHE_LOCKS_GUARD = threading.Lock()


def _cache_write_lock(path: Path) -> threading.Lock:
    """S3（审查修复）：按缓存路径取进程内写锁（同进程的同步端点与后台任务共用）。"""
    with _CACHE_LOCKS_GUARD:
        lk = _CACHE_LOCKS.get(str(path))
        if lk is None:
            lk = threading.Lock()
            _CACHE_LOCKS[str(path)] = lk
        return lk


def _atomic_write_json(path: Path, payload: Any) -> None:
    """原子写缓存。S3（审查修复）：tmp 名带 pid+线程+uuid，同路径再加进程内锁。

    固定 `{code}.json.tmp` 时，同步端点与后台任务并发写同一票，后一个 os.replace 会
    找不到已被对方换走的 tmp（errno=2，原实现只重试 errno=13）。现在 tmp 名唯一 +
    同路径串行 + os.replace 对 errno 2/13 重试，失败时清理残留 tmp。

    复核补丁：write_text 只尝试一次（只读目录下不再 4 次重试≈1s/票），权限类失败
    立即告警返回；重试预算只留给 os.replace。
    """
    tag = f"{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}"
    tmp = path.with_name(f"{path.name}.{tag}.tmp")
    last_exc: Optional[BaseException] = None
    with _cache_write_lock(path):
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            warnings.warn(f"缓存写入失败({path.name}): {exc}", stacklevel=2)
            return
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                return
            except FileNotFoundError as exc:  # errno=2：tmp 被并发方换走
                last_exc = exc
                time.sleep(0.05 * (attempt + 1))
            except PermissionError as exc:  # errno=13：目标被占用/只读
                last_exc = exc
                time.sleep(0.1 * (attempt + 1))
            except OSError as exc:
                if getattr(exc, "errno", None) in (2, 13):
                    last_exc = exc
                    time.sleep(0.1 * (attempt + 1))
                else:
                    raise
        try:
            tmp.unlink()  # 失败路径不留 .tmp
        except Exception:
            pass
        warnings.warn(f"缓存写入失败({path.name}): {last_exc}", stacklevel=2)


def _drop_bad_bars(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """B1（审查修复）：0 值/非法价 bar 永不可信（腾讯停牌快照 [33]/[34]=0、成交量 0）。

    停牌日曾以 t="1" 混入缓存并把 last_date 永久推进，analyze 的 min(l) 被 0 钉住、
    u2 链静默失效。所有读写入口统一过滤，防止任何路径（快照/兜底/旧缓存）再次引入。
    """
    out: List[Dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            h = float(r.get("h"))
            l = float(r.get("l"))
        except (TypeError, ValueError):
            continue
        if h > 0 and l > 0 and l <= h:
            out.append(r)
    return out


def _write_cache(path: Path, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """落盘并返回**合并后**的行：盘上与内存同口径，避免「文件长、本票分析却用短历史」。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)  # P0-4：目录被外部删除时兜建，不因缺目录丢缓存
    # B1：停牌条 + 0 值价 bar 一律不落盘（旧路径靠 t="0" 剔除，快照路径无 tradestatus，
    # 由价格/成交量校验拦下，这里再做一道通用兜底）。
    rows = _drop_bad_bars([r for r in rows if r.get("t", "1") != "0"])
    # A3（cachefix 20261102）：腾讯兜底硬顶 1411 根、起点固定 2021-01-04，整文件覆盖会把
    # 长历史砍短（科创板 592 只 / 今日全市场 858 只已中招）。覆盖前保留旧缓存中早于新首日
    # 的行（旧前缀 + 新数据，日期严格递增无重叠），杜绝“用短历史换长历史”。
    old_rows: List[Dict[str, Any]] = []
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            raw = payload["rows"] if isinstance(payload, dict) else payload
            if isinstance(raw, list):
                old_rows = _drop_bad_bars(
                    [r for r in raw if isinstance(r, dict) and r.get("d") and r.get("t", "1") != "0"]
                )
        except Exception:
            old_rows = []
    # P0-2 写盘侧第二道门：新票（无旧数据可拼）且来自腾讯兜底、首根 >= CACHE_REJECT_FIRST
    # -> 直接拒写。只判兜底来源，避免把 2015 年后上市的次新股（baostock 正常全历史）误杀。
    if rows and not old_rows:
        first = str(rows[0].get("d") or "")[:10]
        if any(r.get("_fb") for r in rows) and first >= CACHE_REJECT_FIRST:
            raise BsHistoryTooShort(
                f"拒写短历史缓存({path.stem}): 兜底首根 {first} >= {CACHE_REJECT_FIRST}"
            )
    if rows and old_rows and old_rows[0]["d"] < rows[0]["d"]:
        rows = [r for r in old_rows if r["d"] < rows[0]["d"]] + rows
    elif not rows and old_rows:
        rows = old_rows  # 空结果不得清空既有缓存
    rows = [{k: v for k, v in r.items() if k != "_fb"} for r in rows]  # 来源标记不落盘
    payload = {
        "updated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "last_date": rows[-1]["d"] if rows else None,
        "rows": rows,
    }
    _atomic_write_json(path, payload)
    return rows


def _next_business_day(dstr: str) -> str:
    day = _dt.date.fromisoformat(dstr) + _dt.timedelta(days=1)
    while day.weekday() >= 5:
        day += _dt.timedelta(days=1)
    return day.isoformat()


MARKET_CLOSE = _dt.time(*SESSION_CLOSE_HHMM)

# 退化交易日历（Q2：baostock 黑名单期间无法查官方交易日历，也不静默猜）。
#   1) 周末必休市；
#   2) KNOWN_MARKET_HOLIDAYS 内的日期休市（A 股法定节假日，按交易所年度安排，需每年补表）；
#   3) 表外日期一律按交易日处理 —— 宁可多刷新一次，也不用未覆盖的数据冒充「已覆盖」。
# 不用缓存首末日期反推休市：停牌票/退市票会让「某日无数据」被误判为休市。
# 数据来源：
#   2026 年：国务院办公厅《关于 2026 年部分节假日安排的通知》。
#   2027 年：国务院办公厅《关于 2027 年部分节假日安排的通知》（国办发明电〔2026〕10 号，
#            2026-11-05 发布，https://www.gov.cn/zhengce/zhengceku/202611/content_7085102.htm）。
# 表内只列工作日（周末已由 weekday()<5 天然排除）。2027 通知的调休上班日
# （01-31 / 02-14 / 05-08 / 09-26 / 10-09）全部落在周六或周日，沪深交易所周末不开市，
# 故不入表、也不当作交易日；「周末=休市」既有规则不变。
KNOWN_MARKET_HOLIDAYS: frozenset = frozenset({
    # 2026 年（周末已天然排除，这里只列工作日）
    "2026-01-01", "2026-01-02",
    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
    "2026-04-06",
    "2026-05-01", "2026-05-04", "2026-05-05",
    "2026-06-19",
    "2026-09-25",
    "2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07",
    # 2027 年（国办发明电〔2026〕10 号；照录放假区间，只列其中的工作日）
    "2027-01-01",                                              # 元旦 01-01~01-03
    "2027-02-05", "2027-02-08", "2027-02-09",
    "2027-02-10", "2027-02-11", "2027-02-12",                  # 春节 02-05~02-13
    "2027-04-05",                                              # 清明 04-03~04-05
    "2027-05-03", "2027-05-04", "2027-05-05",                  # 劳动节 05-01~05-05
    "2027-06-09",                                              # 端午
    "2027-09-15",                                              # 中秋
    "2027-10-01", "2027-10-04", "2027-10-05",
    "2027-10-06", "2027-10-07",                                # 国庆 10-01~10-07
})


def _is_trading_day(day: _dt.date) -> bool:
    """退化交易日判定：非周末且不在节假日表内。表外日期按交易日处理（保守方向）。"""
    return day.weekday() < 5 and day.isoformat() not in KNOWN_MARKET_HOLIDAYS


def _last_closed_trading_day(now: Optional[_dt.datetime] = None) -> str:
    """Q2：最近一个已收盘交易日（独立解析，供 update_skipped 判据与取数上界共用）。

    15:00 前不认当天；周末与节假日继续回退，直到命中 `_is_trading_day`。
    只做日期回退，不做任何网络查询；节假日表见 KNOWN_MARKET_HOLIDAYS。
    """
    cur = now or _dt.datetime.now()
    day = cur.date()
    if cur.time() < MARKET_CLOSE or not _is_trading_day(day):
        day -= _dt.timedelta(days=1)
        while not _is_trading_day(day):
            day -= _dt.timedelta(days=1)
    return day.isoformat()


def _load_cache_payload(code: str, allow_write: bool = True) -> Optional[Dict[str, Any]]:
    """读取新格式缓存；不存在时尝试迁移旧格式 {code}_{asof}.json（不删旧文件）。"""
    path = _cache_path(code)
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            rows = payload["rows"] if isinstance(payload, dict) else payload
            if isinstance(rows, list):
                rows = _drop_bad_bars(rows)  # B1：旧缓存里若已混入 0 值停牌 bar，读取即剔除
            if rows and any("t" not in r for r in rows):
                return None  # 旧缓存缺 tradestatus → 全量重拉，避免停牌根混入
            last_date = payload.get("last_date") if isinstance(payload, dict) else None
            if rows:
                last_date = rows[-1]["d"]  # 以实际行为准：剔除 0 值 bar 后 last_date 自动回退
            return {"rows": rows, "last_date": last_date}
        except Exception:
            pass
    legacy = _legacy_cache_paths(code)
    if legacy:
        best = max(legacy, key=lambda p: p.stem.rsplit("_", 1)[-1])
        try:
            rows = json.loads(best.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(rows, list):
            return None
        if rows and any("t" not in r for r in rows):
            return None  # 旧格式无 tradestatus，不迁移，走全量重拉
        last_date = rows[-1]["d"] if rows else None
        payload = {"rows": rows, "last_date": last_date}
        if allow_write:  # 离线模式只读，不迁移落盘
            try:
                _write_cache(path, rows)
            except Exception:
                pass
        return payload
    return None


def _note_net_call() -> None:
    """阶段二网络调用计数（M06 验收 #4：screening 期间必须为 0）。"""
    global _PHASE2_NET_CALLS
    if _ACTIVE_PHASE == "screening":
        _PHASE2_NET_CALLS += 1


def _query_rows(code: str, start: str, end: str) -> List[Dict[str, Any]]:
    _note_net_call()
    import baostock as bs

    # P0-2/P0-3：限时抢闸门 IO，拿不到即抛专用异常 → 该票走腾讯兜底，不随挂起连接一起死等
    with bs_gate.io(BS_LOCK_TIMEOUT):
        rs = bs.query_history_k_data_plus(
            code,
            "date,high,low,close,tradestatus",
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="3",
        )
        rows: List[Dict[str, Any]] = []
        while (rs.error_code == "0") & rs.next():
            r = rs.get_row_data()
            if r[1] and r[2]:
                # tradestatus: 1=正常交易, 0=停牌（交易师不画停牌 K 线）
                rows.append({
                    "d": r[0],
                    "h": float(r[1]),
                    "l": float(r[2]),
                    "t": r[4] if len(r) > 4 and r[4] else "1",
                })
        if rs.error_code != "0":
            raise BsQueryError(f"baostock query failed: {rs.error_code} {rs.error_msg}")
    _bs_ok()  # M02：查询成功一次即把退避归零
    return rows


def _full_refetch(code: str, end: str, start: str) -> List[Dict[str, Any]]:
    """全量回退拉取：baostock 两次重试 → 腾讯兜底。超时/锁超时则熔断通道。"""
    for _ in range(2):
        try:
            rows = _query_rows(code, start, end)
        except _BS_DOWN_ERRORS as exc:  # P0-1：查询超时即通道不可用，不再二次重试
            _poison_bs(f"{type(exc).__name__}: {exc}")
            break
        except Exception:
            continue
        if rows:
            return rows
    return _tencent_fallback(code, end)


def _tencent_fallback(code: str, end: str) -> List[Dict[str, Any]]:
    """腾讯公开日线兜底，转成 screener 内部格式 [{d,h,l,t}]。"""
    _note_net_call()
    if _tencent_bars is None:
        warnings.warn(f"腾讯兜底不可用({code}): tencent_bars 未加载", stacklevel=2)
        return []
    try:
        bars = _tencent_bars(code, "1d")
    except Exception as exc:
        warnings.warn(f"腾讯兜底失败({code}): {exc}", stacklevel=2)
        return []
    out: List[Dict[str, Any]] = []
    for b in bars:
        if str(b["date"])[:10] <= end and b.get("high") and b.get("low"):
            out.append({
                "d": str(b["date"])[:10],
                "h": float(b["high"]),
                "l": float(b["low"]),
                "t": "1",  # 腾讯无 tradestatus，默认正常交易
                "_fb": 1,  # P0-2 来源标记：写盘侧据此识别「兜底数据」，落盘前剔除
            })
    if out:
        ok, detail = _history_span_ok(out)
        if not ok:  # P0-1 硬门：短历史宁可该票缺失，也绝不返回给上层落盘
            raise BsHistoryTooShort(
                f"腾讯兜底历史过短({code}): {detail}；"
                f"阈值 首根<={BS_HISTORY_MIN_FIRST} 或 >={BS_HISTORY_MIN_BARS}根 / {BS_HISTORY_MIN_YEARS}年"
            )
        warnings.warn(f"腾讯兜底({code})无 tradestatus，停牌日可能混入；dev/T1/T2 口径可能偏离交易师", stacklevel=2)
    else:
        warnings.warn(f"腾讯兜底无数据({code})", stacklevel=2)
    return out


def _tradable_rows(rows: List[Dict[str, Any]], end: str) -> List[Dict[str, Any]]:
    """交易师口径：停牌日（tradestatus=0）不计入交易日，返回前直接剔除。"""
    # 复核补丁：_write_cache 抛异常时 fetch 会 rows = merged 绕过落盘过滤，
    # 这里再兜一道，任何路径都不把 0 值 bar 送进 analyze。
    rows = _drop_bad_bars(rows)
    return [r for r in rows if r["d"] <= end and r.get("t", "1") != "0"]


# C（cachefix 20261103）：当日批量快照。次日首跑时每票都要差 1 根，原逻辑逐票走 baostock
# 增量查询（实测每票 0.75–1.5s 协议往返，299 票 ≈281s）。改为先按 40 只/次批量取腾讯快照
# （1 次 HTTP 覆盖 40 票），仅当快照日期==目标日、且缓存末日恰好是它的前一交易日时直接追加，
# 不命中再回落原 baostock 增量。快照 high/low 与 baostock 不复权日线逐票校验 80/80 一致。
# G1（审查）：模块级单例 + 每次 clear()；两个扫描并发会互踩，后果仅是某票快照缺失 →
# 回落 baostock 增量（不会产生脏数据）。改成随扫描局部传递要改 fetch 签名与全部调用点，
# 代价大于收益，故保留。
_SNAP_BARS: Dict[str, Dict[str, Any]] = {}
SNAP_BUDGET_SEC = 15.0  # S2（审查修复）：预取总预算，必须远小于任务看门狗 60s
SNAP_MAX_FAIL = 2  # S2：连续失败批次上限，达到即放弃预取（回落 baostock 增量）
SNAP_CLOSE_AFTER = "150030"  # S1：腾讯时间戳须 >= 15:00:30，避免 15:00 整点的半根 bar


def _prime_snapshot(codes: Iterable[str], end: str) -> Dict[str, int]:
    """批量预取当日 bar 到 _SNAP_BARS。任何异常都不影响原增量逻辑（只是少了一条捷径）。

    S1/S2/B1（审查修复）：
      - 时间戳 < 15:00:30 视为未收盘，拒收（stats["time"]）；
      - 总预算 SNAP_BUDGET_SEC，连续 SNAP_MAX_FAIL 批失败即 break（绝不 8×10s 串行）；
      - 价 <=0 / low>high / 成交量 0 的停牌快照拒收（stats["bad"]），这些票回落 baostock 原路径，
        由 tradestatus 判定（不硬编码交易状态）。
    """
    _SNAP_BARS.clear()
    stats = {"ok": 0, "total": 0, "time": 0, "bad": 0}
    try:
        from urllib.request import Request, urlopen
    except Exception:
        return stats
    want = end.replace("-", "")
    qcodes = [c.replace(".", "") for c in codes]
    deadline = time.monotonic() + SNAP_BUDGET_SEC
    fails = 0
    for i in range(0, len(qcodes), 40):
        remain = deadline - time.monotonic()
        if remain <= 0:
            break
        chunk = qcodes[i:i + 40]
        stats["total"] += 1
        try:
            url = "https://qt.gtimg.cn/q=" + ",".join(chunk)
            req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
            raw = urlopen(req, timeout=min(10, remain)).read().decode("gbk", "ignore")
        except Exception:
            fails += 1
            if fails >= SNAP_MAX_FAIL:
                break
            continue
        fails = 0
        stats["ok"] += 1
        for line in raw.strip().split(";"):
            if "=" not in line:
                continue
            fields = line.split("=", 1)[1].strip().strip('"').split("~")
            if len(fields) <= 34 or len(fields[2]) != 6 or len(fields[30]) < 14:
                continue
            if fields[30][:8] != want:
                continue
            if fields[30][8:14] < SNAP_CLOSE_AFTER:
                stats["time"] += 1
                continue
            try:
                h = float(fields[33])
                l = float(fields[34])
                vol = float(fields[6] or 0)
            except ValueError:
                continue
            # B1：停牌/无成交快照是 0 值 bar（腾讯 [33]/[34]=0、成交量 0）。放行条件必须
            # 三证齐全（价>0、low<=high、成交量>0、且已过 15:00:30），否则不预取。
            if h <= 0 or l <= 0 or l > h or vol <= 0:
                stats["bad"] += 1
                continue
            _SNAP_BARS[fields[2]] = {"d": end, "h": h, "l": l, "t": "1"}
    if not _is_offline():
        import sys as _sys

        # G2（审查）：batches 用 ok/total，分母只含实际发过的批次。
        print(
            f"[screener] snapshot prime want={end} batches={stats['ok']}/{stats['total']} "
            f"cov={len(_SNAP_BARS)}/{len(qcodes)} skip_bad={stats['bad']} skip_time={stats['time']}",
            file=_sys.stderr,
            flush=True,
        )
    return stats


# C2（cachefix 20261103b）：预取守卫。缓存全齐时仍会白发 8 批快照请求（~0.9s + 一次外部依赖），
# 故预取前先扫一遍池子的 last_date；全部 >= 目标日才整段跳过。只读文件头，不解析 rows。
def _head_last_date(path: Path) -> Optional[str]:
    """只读文件头 512B 取 last_date。读不出来/字段缺失/格式异常一律返回 None（视为不齐）。"""
    try:
        with path.open("rb") as fh:
            head = fh.read(512)
        i = head.find(b'"last_date"')
        if i < 0:
            return None
        j = head.find(b'"', i + 11)  # 值左引号（跳过键名自身的右引号）
        k = head.find(b'"', j + 1)  # 值右引号
        if j < 0 or k < 0:
            return None
        val = head[j + 1:k].decode("utf-8", "ignore")
    except Exception:
        return None
    return val if len(val) == 10 else None


def _pool_all_up_to_date(codes: Iterable[str], end: str) -> bool:
    """全部票的缓存末日 >= end 才算“全齐”；任何缺失/异常/读不出都按不齐处理（宁可多取一次）。"""
    for code in codes:
        try:
            last = _head_last_date(_cache_path(code))
        except Exception:
            return False
        if not last or last < end:
            return False
    return True


def fetch(
    code: str,
    end: str,
    start: str = FULL_START,
    bs_available: bool = True,
    ensure_login: Optional[Callable[[], bool]] = None,
    diag: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """不复权日线；按代码增量缓存，asof 超过缓存末日时增量补齐。

    bs_available=False（baostock 登录失败）时跳过 baostock 增量，
    直接腾讯全量拉取并同样写入缓存，保证兜底路径也享受缓存。
    CHANLUN_OFFLINE=1（P0-5）时只读缓存：缺缓存抛 RuntimeError("offline: no cache")，
    绝不回落 baostock/腾讯，也不写缓存。

    B（cachefix 20261102）：入口把 end 归一到最近已收盘交易日——盘中（15:00 前）
    不认当天，避免把当日半根写进缓存、也让盘中扫描命中缓存短路（秒级）。

    M06（2026-11-06 用户裁定 Q）：可选 diag 出参，供两趟制的「更新行情」阶段判定
    fresh/hold/failed。字段：path / queried_ok / net_ok / wrote / last_date / bars / reason。
    """
    def _mark(**kw: Any) -> None:
        if diag is not None:
            diag.update(kw)

    def _finish(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        _mark(last_date=(rows[-1]["d"] if rows else None), bars=len(rows))
        return _tradable_rows(rows, end)

    # B：end 归一（end 只可能被提前，不会被推后；历史 asof 不受影响）
    try:
        end = min(end, _last_closed_trading_day())
    except Exception:
        pass
    if _is_offline():
        cached = _load_cache_payload(code, allow_write=False)
        if cached is None:
            _mark(path="offline_missing", queried_ok=False, net_ok=False, wrote=False)
            raise RuntimeError("offline: no cache")
        _mark(path="offline", queried_ok=False, net_ok=False, wrote=False)
        return _finish(cached["rows"])
    path = _cache_path(code)
    if _bs_poisoned():  # P0-1：通道熔断窗内，本票及后续票直接腾讯兜底
        bs_available = False
    _mark(poisoned=not bs_available)
    cached = _load_cache_payload(code)
    rows: List[Dict[str, Any]] = []
    if cached is not None:
        rows = cached["rows"]
        last_date = cached["last_date"]
        if last_date and end <= last_date:
            _mark(path="cache", queried_ok=False, net_ok=False, wrote=False)
            return _finish(rows)
        merged: Optional[List[Dict[str, Any]]] = None
        path_name: Optional[str] = None
        if last_date:
            incr_start = _next_business_day(last_date)
            if incr_start > end:
                # asof 落在非交易日空档（周末/节假日）：缓存末日即最新交易日，直接命中缓存。
                # 否则增量查询必返回空，会误落到全量重拉（299 票 ≈265s，2026-10-31 实测）。
                _mark(path="cache", queried_ok=False, net_ok=False, wrote=False)
                return _finish(rows)
            # G6（审查修复）：末根已是目标日时不再追加，防止快照/增量把同一天写两遍。
            if rows and rows[-1]["d"] == end:
                _mark(path="cache", queried_ok=False, net_ok=False, wrote=False)
                return _finish(rows)
            # C（cachefix 20261103）：当日批量快照命中则直接追加，省掉一次 baostock 往返。
            # snap["d"] == incr_start 即“快照日恰好是缓存末日的次一交易日”，连续性由日期保证。
            snap = _SNAP_BARS.get(code[-6:])
            if snap and snap["d"] == incr_start and rows[-1]["d"] != end:
                merged = rows + [snap]
                path_name = "snap"
        # C3（cachefix 20261103c）：懒加载兜底。开头因“全齐”跳过登录，但本票确实缺数据
        # （缓存被删/被改/并发写）时，在这里按需登录，再走原 baostock 增量；登录失败仍回落腾讯兜底。
        if merged is None and not bs_available and ensure_login is not None:
            try:
                bs_available = bool(ensure_login())
            except Exception:
                bs_available = False
        queried_ok = False
        if merged is None and last_date and bs_available:
            incr_start = _next_business_day(last_date)
            # A1（cachefix 20261102）：增量查询异常（含协议错误/超时）≠ 缓存缺口。
            # 拿不到增量就沿用缓存，绝不因此触发全量重拉（那会落腾讯 1411 根短历史）。
            # 只有“增量不连续”（返回首日 <= 缓存末日）才认定缓存确有缺口，走全量重拉。
            try:
                new_rows = _query_rows(code, incr_start, end)
                queried_ok = True
            except _BS_DOWN_ERRORS as exc:  # P0-1：超时/协议错误即熔断，后续票不再每票重等
                _poison_bs(f"{type(exc).__name__}: {exc}")
                _mark(path="cache_only", queried_ok=False, net_ok=False, wrote=False, reason=str(exc))
                return _finish(rows)
            except Exception as exc:
                _mark(path="cache_only", queried_ok=False, net_ok=False, wrote=False, reason=str(exc))
                return _finish(rows)
            if not new_rows:
                # 增量无新数据（当日未收盘/数据源未发布）：沿用缓存，不做无谓的全量重拉
                _mark(path="no_new", queried_ok=True, net_ok=True, wrote=False)
                return _finish(rows)
            if new_rows[0]["d"] <= last_date:
                merged = None  # 增量不连续：缓存末日没接上，属真缺口 → 全量重拉
                path_name = None
            else:
                merged = rows + new_rows
                path_name = "incremental"
        if merged is None:
            try:
                if bs_available and not _bs_poisoned():
                    merged = _full_refetch(code, end, start)
                    path_name = "full"
                else:
                    merged = _tencent_fallback(code, end)
                    path_name = "tencent"
            except BsHistoryTooShort as exc:
                # 兜底数据不达标：既有缓存原样沿用（不写盘、不降级），该票不缺失
                warnings.warn(f"跳过短历史写入({code}): {exc}", stacklevel=2)
                merged = rows
                path_name = "short_history"
            if not merged:
                merged = rows
                path_name = "empty"
        wrote = False
        if merged:
            try:
                # _write_cache 返回合并后的行（含旧前缀），内存与磁盘同口径
                rows = _write_cache(path, merged) or merged
                wrote = True
            except BsHistoryTooShort:
                raise  # P0-2 拒写：必须冒泡成该票错误，不能被降级吞掉
            except Exception as exc:
                rows = merged
                warnings.warn(f"缓存写入失败({code}): {exc}", stacklevel=2)
        _mark(path=path_name or "cache_only", queried_ok=queried_ok,
              net_ok=bool(queried_ok or path_name in ("snap", "incremental", "full", "tencent")),
              wrote=wrote)
        return _finish(rows)
    # C3：整只缓存缺失（跑批期间被删/首次入池）同样先按需登录，再走原全量拉取。
    if not bs_available and ensure_login is not None and not _bs_poisoned():
        try:
            bs_available = bool(ensure_login())
        except Exception:
            bs_available = False
    if bs_available and not _bs_poisoned():
        rows = _full_refetch(code, end, start)
        path_name = "full"
    else:
        rows = _tencent_fallback(code, end)
        path_name = "tencent"
    wrote = False
    if rows:
        try:
            rows = _write_cache(path, rows) or rows
            wrote = True
        except BsHistoryTooShort:
            raise  # P0-2 拒写：新票无旧数据可拼 → 该票报错缺失
        except Exception as exc:
            warnings.warn(f"缓存写入失败({code}): {exc}", stacklevel=2)
    _mark(path=path_name, queried_ok=(path_name == "full"), net_ok=True, wrote=wrote)
    return _finish(rows)


_A_SHARE_SH = ("600", "601", "603", "605", "688")
_A_SHARE_SZ = ("000", "001", "002", "003", "300", "301")


def _normalize_one(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if not s:
        return None
    if "." in s:
        prefix, _, num = s.partition(".")
        if prefix not in ("sh", "sz") or not (num.isdigit() and len(num) == 6):
            return None
    elif s.isdigit() and len(s) == 6:
        num = s
        prefix = "sh" if s.startswith(("6", "9")) else "sz"
    else:
        return None
    valid = num.startswith(_A_SHARE_SH) if prefix == "sh" else num.startswith(_A_SHARE_SZ)
    if not valid:
        return None
    return f"{prefix}.{num}"


def normalize_codes(codes: Iterable[Any]) -> List[str]:
    """归一化为 Baostock 格式（sh.600671），去重、过滤非 A 股，保留顺序。"""
    out: List[str] = []
    seen = set()
    for raw in codes:
        code = _normalize_one(raw)
        if code is not None and code not in seen:
            seen.add(code)
            out.append(code)
    return out


_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")


def parse_pool_text(text: str) -> Dict[str, Any]:
    """解析股票池文本（txt 每行一代码 / CSV 含 code 列 / 混合分隔符）。"""
    candidates = _CODE_RE.findall(text or "")
    valid: List[str] = []
    invalid: List[str] = []
    for cand in candidates:
        code = _normalize_one(cand)
        if code is None:
            invalid.append(cand)
        else:
            valid.append(code)
    deduped: List[str] = []
    seen = set()
    for code in valid:
        if code not in seen:
            seen.add(code)
            deduped.append(code)
    return {
        "codes": deduped,
        "recognized": len(deduped),
        "dropped": len(invalid),
        "dropped_samples": invalid[:5],
    }


def finalize_scan_result(
    asof: str,
    total: int,
    hits: List[Dict[str, Any]],
    rejected: List[Dict[str, Any]],
    errors: List[Dict[str, str]],
    started: float,
    observed: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """同票同链去重 + 结构六档排序 + 汇总（供 scan 与后台任务共用）。

    2026-11-04 用户裁定：去重不得再用 dev 等数字比大小；排序键由 v793_rules.rank_items 给出
    （结构合法 > 买卖点类型 > 级别 > 共振 > 完备性 > 稳定兜底），数字不进键。
    """
    best: Dict[tuple, Dict[str, Any]] = {}
    for item in hits:
        key = (item["code"], item["tag"], item["date"])
        # 2026-11-05 用户裁定：seg_ok 只作披露，不参与任何判决——排序 tiebreak 一并摘除。
        rank = -int(item["win"])
        current = best.get(key)
        if current is None:
            best[key] = item
            continue
        if rank < -int(current["win"]):
            best[key] = item
    hits = list(best.values())
    # v7.93e 结构复制（父子层共振）：命中之后的派生标记，默认不淘汰（AUDIT_REPLICATION_GATE=False）
    repl = build_replication_groups(hits)
    _repl_attach(hits, repl)
    if AUDIT_REPLICATION_GATE:
        hits = [h for h in hits if h.get("pc_role") not in (None, "single")]
    rejected.sort(key=lambda x: (str(x.get("code", "")), str(x.get("date", ""))))
    points = build_resonance_points(hits)
    # v7.93o 人工确认队列挂载位（定义待用户确认，暂不产出任何字段）：
    # 「共振点之后的那个转折」由人工标记成立/不成立，只做记录与输出，**不参与任何计算**；
    # 接入时须在此处独立构造，禁止写回 hits / points 的 inner_ok、chains、min_dev、
    # 共振分级、评分与排序（本函数的六个下游消费者只读 points 当前字段）。
    # 共振事实回填（2026-11-05 裁定：只看广度=独立起点≥2；chain_count 只披露，不判共振）
    res_by: Dict[tuple, bool] = {}
    for p in points:
        res_by[(p["code"], bool(p["up"]))] = int(p.get("independent_origins") or 0) >= 2
    # T6 强度关联回 ScreenHit（逐行复原自 engine_backups/2026-11-03_登录守卫 L1058-1065）：
    # 按 (code, up) 从共振点取 strength / strength_score；纯披露，rank_items 的键不读它
    strength_by: Dict[tuple, tuple] = {}
    for p in points:
        strength_by[(p["code"], bool(p["up"]))] = (p.get("strength"), p.get("strength_score"))
    for item in hits:
        item["resonance"] = res_by.get((item["code"], bool(item["up"])) , False)
        s, ss = strength_by.get((item["code"], bool(item["up"])), (None, None))
        item["strength"] = s
        item["strength_score"] = ss
        # B5 契约：fundamental 可空字段（未配置时为 null，前端显示「基本面 · 未接入」）
        item["fundamental"] = None
    hits = v793_rules.rank_items(hits)
    if SORT_BY_REPLICATION:
        # 稳定重排：三层 > 两层 > 单链，同层内层数深者在前；同键保持 rank_items 的原顺序
        hits.sort(key=lambda h: (-int(h.get("pc_layer_count") or 1),
                                 -int(h.get("pc_depth") or 1)))
    seq = sequence_top(points, limit=10)
    # 内部排序 rank 元组不外泄（legacy 本就没有；pattern 的可读拆解由 sort_key 披露）
    for p in list(points) + list(seq):
        p.pop("__ranks", None)
    return {
        "asof": asof,
        "total": total,
        "hits": hits,
        "rejected": rejected,
        # 观察集只披露：不并入 hits、不会进入 resonance、不参与任何计数
        "observed": observed or [],
        "observed_count": len(observed or []),
        "errors": errors,
        "elapsed": round(time.time() - started, 1),
        "resonance": points,
        "sequence": seq,
        "replication": {
            "criterion": ("v7.93j|group=code,up,t2pos|price=rel<=0.4%(denom=max,floor=0.01)"
                          "|window=t2pos<pos<v1(strict)"),
            "groups": repl["groups"],
            "summary": repl["summary"],
        },
        "layer_summary": {
            "双层": sum(1 for h in hits if h.get("layer") == "双层"),
            "单层": sum(1 for h in hits if h.get("layer") == "单层"),
            "total": len(hits),
        },
        "engine_version": ENGINE_VERSION,
    }


def _enrich_payload(payload: Dict[str, Any], rows: List[Dict[str, Any]]) -> None:
    last = len(rows) - 1
    # 终点端极值方向（用户 2026-10-22 裁定）：涨结构锚点/终点取 K 线最高，跌结构取最低
    dir_key = "h" if payload.get("up") else "l"
    for pos_key, date_key, price_key in (
        ("v1", "end1_date", "end1_price"),
        ("t2pos", "end2_date", "end2_price"),
    ):
        pos_val = payload.get(pos_key)
        idx = last - pos_val if isinstance(pos_val, int) else -1
        if not (0 <= idx <= last):
            payload[date_key] = None
            payload[price_key] = None
            continue
        payload[date_key] = rows[idx]["d"]
        payload[price_key] = rows[idx][dir_key]


# ---------------- v7.93f 父子两级倒推（终1 选点） ----------------
# v7.93m（2026-11-09 用户裁定，方案 B）：合格候选（running + T1>=60 + dev<=5）内，
# 能撑起父子两级（结构复制，本票键 (code,up,pos,t2pos)）者取时间最早（v1 最大 / bar 最小），
# 标 layer=双层；一个都撑不起时**回落**到合格候选内的池内极值（跌链最低 / 涨链最高，
# 同价取 bar 最小 = 最早），标 layer=单层——链不因撑不起两级而消失。
# 子层快照固定（第一遍 analyze 产出的 gate=True 链底册），防递归死锁。

def _seg_end1_cands(rows: List[Dict[str, Any]], up: bool, c: int, t2pos: int,
                    start_pos: int) -> List[int]:
    """v7.93m（方案 B）：返回**全部**过「running + T1>=60 + dev<=5」的候选 v1，不做极值收敛。

    ① 池：origin_pool.seg_points_weekly 同向（跌链 L / 涨链 H），窗口 c < b < last-t2pos；
       池按 rows 对象做单条记忆化（_seg_weekly_pool），同一票只算一次。
    ② running 门（候选阶段过滤，EPS=0.0）：跌链 l[b] <= min(l[起点..b]) / 涨链镜像；与 seg_end1 一致；
    ③ T1 = b-c >= NEST_MIN_BARS(60)；gap 门（现 False）照旧；
    ④ dev = dev_pm1(T1, T2) <= DEV_TOL_AUDIT(5)（AUDIT_DEV_GATE=True 时生效）。
    不验段A（并区间「不破起点」已在 run() 内整段校验，不依赖终1）。
    返回 [last-b, ...]（升序，可能多条）；选点顺序交由 apply_two_level_selection：
      撑两级优先（本票键）→ 时间最早（max v1）；撑不起 → 合格候选内池内极值（单层兜底）。
    """
    last = len(rows) - 1
    h = [float(r["h"]) for r in rows]
    l = [float(r["l"]) for r in rows]
    t2bar = last - t2pos
    cand = [b for b in _seg_weekly_pool(rows, "H" if up else "L") if c < b < t2bar]
    # running 门与 seg_end1 同口径（候选阶段过滤，EPS=0.0），两处必须一致。
    if up:
        cand = [b for b in cand if h[b] >= max(h[c:b + 1]) * (1 - EPS)]
    else:
        cand = [b for b in cand if l[b] <= min(l[c:b + 1]) * (1 + EPS)]
    out: List[int] = []
    for b in cand:
        if (b - c) < NEST_MIN_BARS:
            continue
        if AUDIT_GAP_GATE and ((last - b) - t2pos) < GAP_BARS_AUDIT:
            continue
        if AUDIT_DEV_GATE and dev_pm1(b - c, start_pos - t2pos) > DEV_TOL_AUDIT:
            continue
        out.append(last - b)
    return out


# v7.93n：P3 周线段端点池单条记忆化——同一 rows 对象只算一次（一票内多条链共用）。
# 只保留最近一次（缓存里同时持有 rows 引用，防 id 复用），下一票自然替换，不做全局累积。
_seg_weekly_pool_memo: Optional[Tuple[List[Dict[str, Any]], Dict[str, List[int]]]] = None


def _seg_weekly_pool(rows: List[Dict[str, Any]], tp: str) -> List[int]:
    """周线段端点 bar（升序，按 type 拆分）；同一 rows 对象只计算一次。"""
    global _seg_weekly_pool_memo
    memo = _seg_weekly_pool_memo
    if memo is None or memo[0] is not rows:
        pool = {t: sorted({int(p["bar"]) for p in origin_pool.seg_points_weekly(rows)
                           if p.get("type") == t}) for t in ("L", "H")}
        memo = (rows, pool)
        _seg_weekly_pool_memo = memo
    return memo[1][tp]


# v7.93n：终1 重选后的三项披露字段（seg_dist / seg_ok / term1_is_seg）重算。
# 口径与 analyze 首遍完全一致：seg_endpoint_bars（近似端点池）+ origin_pool.seg_points_daily。
# **只写披露字段**，绝不回灌 rule0 / 选点 / 链数 / 复制判定。
_seg_disclosure_memo: Optional[Tuple[List[Dict[str, Any]], set, Dict[str, set]]] = None


def _seg_disclosure(rows: List[Dict[str, Any]]) -> Tuple[set, Dict[str, set]]:
    """(近似端点 bar 集合, {L: 日线段端点, H: 日线段端点})；同一 rows 对象只计算一次。"""
    global _seg_disclosure_memo
    memo = _seg_disclosure_memo
    if memo is None or memo[0] is not rows:
        ends = seg_endpoint_bars(rows)
        daily = {t: set(int(p["bar"]) for p in origin_pool.seg_points_daily(rows)
                        if p.get("type") == t) for t in ("L", "H")}
        memo = (rows, ends, daily)
        _seg_disclosure_memo = memo
    return memo[1], memo[2]


def _recalc_seg_disclosure(payload: Dict[str, Any], rows: List[Dict[str, Any]]) -> None:
    """按 payload 当前的终1 重算披露字段（analyze 首遍同一算法，只是终1 换了点）。"""
    ends, daily = _seg_disclosure(rows)
    t1_bar = (len(rows) - 1) - int(payload["v1"])
    dist = min(abs(b - t1_bar) for b in ends)
    payload["seg_dist"] = dist
    payload["seg_ok"] = dist <= SEG_TOL
    payload["term1_is_seg"] = bool(t1_bar in daily["H" if payload.get("up") else "L"])


def apply_two_level_selection(payload: Dict[str, Any], rows: List[Dict[str, Any]],
                              gate_set: set, pool_pos: set,
                              code: str) -> None:
    """对一条已过 rule0 的链做两级倒推，原地改 payload（v7.93m = 方案 B）。

    选点顺序：dev<=5 合格候选（已在 _seg_end1_cands 完成）→ 撑两级优先 → 时间最早；
    撑不起两级时**回落**池内极值点，链不消失。
      活口非空 -> 取时间最早（v1 最大 / bar 最小）为终1，标「双层」；
      活口空   -> 在合格候选内取价格极值（跌链最低 / 涨链最高，同价取 bar 最小 = 最早），
                  标「单层」。
    v7.93k：gate 键带票号，两级只在本票内匹配（bar 下标是票内序号，跨票相等无结构含义）。
    v7.93n：code 必传（None/空串直接 raise）；旧默认 None 会让本票键恒不命中、双层恒 0、
      且不报任何错，属静默退化。
    ⚠ 重选后不复跑 rule0/buy_type/level_upgraded；只有 seg_dist / seg_ok / term1_is_seg
      三项**披露字段**按新终1 重算（v7.93n），不回灌任何判定。
    """
    if not code:
        raise ValueError("apply_two_level_selection: code 必须显式传入（v7.93n 起必传）")
    up = bool(payload["up"])
    last = len(rows) - 1
    c_bar = last - int(payload["pos"])
    cands = _seg_end1_cands(rows, up, c_bar, int(payload["t2pos"]), int(payload["pos"]))
    alive = [v for v in cands
             if any((code, up, s, int(payload["t2pos"])) in gate_set
                    for s in pool_pos if v > s > int(payload["t2pos"]))]
    if alive:
        new_v1 = max(alive)                      # 时间最早（v1 最大 / bar 最小）
        layer = "双层"
    elif cands:
        # 方案 B 兜底：合格候选内取池内极值（跌链 l 最低 / 涨链 h 最高），同价取 bar 最小（最早）
        h = [float(r["h"]) for r in rows]
        l = [float(r["l"]) for r in rows]
        bars = [last - v for v in cands]
        if up:
            ext = max(h[b] for b in bars)
            b = min(x for x in bars if abs(h[x] - ext) <= EPS)
        else:
            ext = min(l[b] for b in bars)
            b = min(x for x in bars if abs(l[x] - ext) <= EPS)
        new_v1 = last - b
        layer = "单层"
    else:
        # 理论上不可达（命中链必有 dev<=5 合格候选）；保险起见仍保持原终1，不消失
        new_v1 = int(payload["v1"])
        layer = "单层"
    if new_v1 != int(payload["v1"]):
        payload["v1"] = new_v1
        payload["T1"] = int(payload["pos"]) - new_v1
        payload["delta"] = new_v1 - int(payload["t2pos"])
        payload["delta_label"] = "近邻(Δ<20)" if payload["delta"] < GAP_BARS_AUDIT else "正常"
        payload["dev"] = dev_pm1(payload["T1"], int(payload["T2"]))
        payload["dev_label"] = "一致(≤5)" if payload["dev"] <= DEV_TOL_AUDIT else "可疑(>5)"
        _enrich_payload(payload, rows)           # 重算 end1_date / end1_price
        _recalc_seg_disclosure(payload, rows)    # v7.93n：披露字段随新终1 同步（不参与判定）
    payload["layer"] = layer


# ---------------- v7.93e 结构复制（父子层共振） ----------------
# 2026-11-08 用户裁定：把结果页的「父子层共振」判定搬进引擎，作为命中之后的派生标记，
# 不做淘汰硬门（AUDIT_REPLICATION_GATE 默认 False），也不并入 level / chain_count；
# 2026-11-08 追加裁定：并入共振评分 score 加分项（v7.93g，纯披露，见 _resonance_score）。
# 桶 = (code, bool(up), t2pos)；父 = 起点更早（pos 更大）且子起点落在父 (t2pos, v1) 严格开区间；
# 终2 价格相对差 / max(|a|,|b|) <= 0.4%（绝对下限 0.01）。多父取最内层父；三层角色可为 both。
AUDIT_REPLICATION_GATE = False
REPLICATION_TOL = 0.004
REPLICATION_ABS_FLOOR = 0.01
SORT_BY_REPLICATION = True


def _repl_price_near(a: Any, b: Any) -> bool:
    """终2 价格近似：对称分母 max(|a|,|b|)，另加绝对下限 0.01（低价股不被 1 分钱判死）。"""
    try:
        a = float(a)
        b = float(b)
    except (TypeError, ValueError):
        return False
    if a <= 0 or b <= 0:
        return False
    return abs(a - b) <= max(REPLICATION_TOL * max(abs(a), abs(b)), REPLICATION_ABS_FLOOR)


def _repl_valid(h: Dict[str, Any]) -> bool:
    """参与配对的最小契约：pos / v1 / t2pos 可转 int，v1 > t2pos >= 0，终2 价格为正。"""
    try:
        pos_ = int(h["pos"])
        v1 = int(h["v1"])
        t2 = int(h["t2pos"])
        price = float(h["end2_price"])
    except (KeyError, TypeError, ValueError):
        return False
    return pos_ >= 0 and v1 > t2 >= 0 and price > 0


def build_replication_groups(hits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """按 (code, up, t2pos) 分桶做父子层结构复制配对。

    纯派生：只读 hits 的 code/up/pos/v1/t2pos/date/end1_date/end2_date/end2_price，
    不修改 hits；回填由 finalize_scan_result 通过 _repl_attach 统一做。
    返回 {"groups": [...], "summary": {...}, "per_hit": {id(hit): {pc_*}}}。
    """
    buckets: Dict[tuple, List[Dict[str, Any]]] = {}
    for h in hits:
        if not _repl_valid(h):
            continue
        key = (h["code"], bool(h.get("up")), int(h["t2pos"]))
        buckets.setdefault(key, []).append(h)

    groups: List[Dict[str, Any]] = []
    per_hit: Dict[int, Dict[str, Any]] = {}
    for key, arr in buckets.items():
        arr.sort(key=lambda x: -int(x["pos"]))          # 起点由早到晚（pos 降序）
        n = len(arr)
        fathers = {id(x): [] for x in arr}
        children = {id(x): [] for x in arr}
        for i in range(n):
            for j in range(i + 1, n):
                f, s = arr[i], arr[j]                   # f 起点更早
                if not (int(f["t2pos"]) < int(s["pos"]) < int(f["v1"])):
                    continue
                if not _repl_price_near(f.get("end2_price"), s.get("end2_price")):
                    continue
                fathers[id(s)].append(f)
                children[id(f)].append(s)

        # 最内层父：多父时取起点最晚（pos 最小）的那个
        father_of = {id(x): (min(fathers[id(x)], key=lambda y: int(y["pos"]))
                             if fathers[id(x)] else None) for x in arr}
        depth: Dict[int, int] = {}

        def _depth(x: Dict[str, Any]) -> int:
            if id(x) not in depth:
                f = father_of[id(x)]
                depth[id(x)] = 1 if f is None else _depth(f) + 1
            return depth[id(x)]

        has_edge = any(fathers[id(x)] for x in arr)
        if has_edge:
            # 连通分量 = 复制组；互不相连的两簇自然拆成两组
            seen: set = set()
            comps: List[List[Dict[str, Any]]] = []
            for x in arr:
                if id(x) in seen:
                    continue
                stack, comp = [x], []
                seen.add(id(x))
                while stack:
                    cur = stack.pop()
                    comp.append(cur)
                    for y in children[id(cur)] + fathers[id(cur)]:
                        if id(y) not in seen:
                            seen.add(id(y))
                            stack.append(y)
                comps.append(comp)
        elif n >= 2:
            # 同桶多链但无任何父子关系：保留为一个「N链·无共振」组
            comps = [arr]
        else:
            comps = [arr]

        for comp in comps:
            for x in comp:
                _depth(x)
            root = min(comp, key=lambda x: int(x["pos"]))
            layer = max(depth[id(x)] for x in comp)
            gid = f'{key[0]}|{1 if key[1] else 0}|{key[2]}|{root["pos"]}' if len(comp) > 1 else None
            members = []
            for x in comp:
                has_f, has_c = bool(father_of[id(x)]), bool(children[id(x)])
                info = {
                    "pc_group": gid,
                    "pc_role": ("both" if has_f and has_c else
                                "son" if has_f else
                                "father" if has_c else "single"),
                    "pc_depth": int(depth[id(x)]),
                    "pc_father_date": (father_of[id(x)]["date"] if father_of[id(x)] else None),
                    "pc_child_count": len(children[id(x)]),
                    "pc_layer_count": int(layer),
                }
                per_hit[id(x)] = info
                members.append({
                    "tag": x.get("tag"), "date": x.get("date"),
                    "end1_date": x.get("end1_date"), "end2_date": x.get("end2_date"),
                    "role": info["pc_role"], "depth": info["pc_depth"],
                })
            if gid is not None:
                groups.append({
                    "group_id": gid, "code": key[0], "up": key[1],
                    "end2_date": root.get("end2_date"), "end2_price": root.get("end2_price"),
                    "size": len(comp), "max_depth": int(layer), "members": members,
                })

    summary = {
        "groups": len(groups),
        "copy_groups": sum(1 for g in groups if g["max_depth"] >= 2),
        "multi_no_copy_groups": sum(1 for g in groups if g["size"] >= 2 and g["max_depth"] < 2),
        "single_chains": sum(1 for h in hits if per_hit.get(id(h), {}).get("pc_role") == "single"),
    }
    return {"groups": groups, "summary": summary, "per_hit": per_hit}


def _repl_attach(hits: List[Dict[str, Any]], repl: Dict[str, Any]) -> None:
    """把 per_hit 的 pc_* 结果回填到链对象；未配对者按单链兜底。只写不改判定。"""
    per = repl.get("per_hit") or {}
    for h in hits:
        info = per.get(id(h))
        if info is None:
            info = {"pc_group": None, "pc_role": "single", "pc_depth": 1,
                    "pc_father_date": None, "pc_child_count": 0, "pc_layer_count": 1}
        h.update(info)


def _resonance_detail(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "tag": item.get("tag"),
        "win": item.get("win"),
        "dev": item.get("dev"),
        "T1": item.get("T1"),
        "T2": item.get("T2"),
        "start_date": item.get("date"),
        "start_price": item.get("price"),
        "anchor": item.get("nm"),
        "anchor_date": item.get("end1_date"),
        "anchor_price": item.get("end1_price"),
        "end2_date": item.get("end2_date"),
        "end2_price": item.get("end2_price"),
        "seg_ok": item.get("seg_ok"),
        "seg_dist": item.get("seg_dist"),
        # B链区间套明细（参考字段，不计强度）
        "nest": item.get("nest"),
        # v7.93o 区间套两态（ok / reject）：仅 ok 进共振记账；reject 单独披露、不计分
        "inner": item.get("nest_inner"),
        # C链（价格刻度）明细（2026-10-31 用户裁定：并入独立共振链）
        "cchain": item.get("cchain"),
    }


def _segment_endpoint_bars_sorted(rows: List[Dict[str, Any]]) -> List[int]:
    """线段端点 bar（升序）；与 analyze 内 seg_endpoint_bars 同源。"""
    kt, _ = build_bi_fml([r["h"] for r in rows], [r["l"] for r in rows])
    return [j for j, t in enumerate(kt) if t in (1, -1)]


def _near_center(rows: List[Dict[str, Any]]) -> Optional[Dict[str, float]]:
    """从最近线段端点构造简化中枢（结果上纯派生；analyze 无中枢，用端点重叠近似）。

    取最近至多 5 段线段，找连续 3 段的重叠部分：
      下沿 zd = 三线下沿的最高，上沿 zg = 三线上沿的最低；zd < zg 才成中枢。
    无三笔重叠返回 None。
    """
    bars = _segment_endpoint_bars_sorted(rows)
    if len(bars) < 4:
        return None
    bars = bars[-6:]
    segs: List[Tuple[float, float]] = []
    for i in range(len(bars) - 1):
        a, b = bars[i], bars[i + 1]
        lo = min(rows[a]["l"], rows[b]["l"])
        hi = max(rows[a]["h"], rows[b]["h"])
        segs.append((lo, hi))
    for i in range(len(segs) - 2):
        window = segs[i:i + 3]
        zd = max(s[0] for s in window)
        zg = min(s[1] for s in window)
        if zd < zg:
            return {"zd": zd, "zg": zg}
    return None


# 买卖点分类：v7.93 起一律调用 v793_rules.classify_buy_type（真判一类/二类/三类）。
# 旧口径（ep<zd→1buy、<=zg→2buy、else→3buy）已废弃，不得回退为默认一类。


def _resonance_level(independent: int) -> str:
    """共振分级（2026-11-05 用户裁定：只看广度，两档）。

    强共振 = 独立起点 ≥ 2（相距 ≥20 根的不同物理起点）；否则单签。
    chain_count 只披露，不进分级、不进排序；「同位多签」不再作为档位存在。
    """
    return "强共振" if independent >= 2 else "单签"


# ---------------------------------------------------------------------------
# 共振评分（2026-11-04 用户裁定：恢复为「披露字段」，不进排序键、不进硬门）
# 逐行复原自 engine_backups/2026-11-03_登录守卫/screener_v792.py L1129-1140 / L1214-1245，
# 唯一差异：_resonance_level 的入参已按 2026-11-04 裁定改为纯结构（不再吃 min_dev）。
# points 只新增 score/strength/strength_score 三个键；排序键、seq_key 与各硬门一律不读它。
# ---------------------------------------------------------------------------
# B6 可调：强度三档阈值（100 分制，v7.93h 重定：≥80→3星 / 60-79→2星 / <60→1星）
STRENGTH_LEVEL_3 = 80
STRENGTH_LEVEL_2 = 60


def _strength_from_score(score: int) -> int:
    """_resonance_score → ★ 档：≥80→3(★★★)、60-79→2(★★)、<60→1(★)。"""
    if score >= STRENGTH_LEVEL_3:
        return 3
    if score >= STRENGTH_LEVEL_2:
        return 2
    return 1


def _repl_component(max_layer: int) -> int:
    """父子层分量（v7.93h 用户裁定，满分 40）：point 内最大 pc_layer_count 三层→40 / 两层→25 / 其余→0。"""
    if max_layer >= 3:
        return 40
    if max_layer == 2:
        return 25
    return 0


def _resonance_score(level: str, min_dev: int, seg_ok_all: bool, repl_component: int = 0) -> int:
    """选股共振分（v7.93h 用户裁定重设计，100 分制显式权重分解，父子层权重固定 40%）：

        score = min(100, 共振广度 + 质量 + 形态 + 父子层)
          广度   = 强共振 25 / 单签 10                 （25%）
          质量   = max(0, (5 − min_dev) × 3)           （15%）
          形态   = seg_ok_all 达标 10 / 否则 0          （10%）
          父子层 = 三层 40 / 两层 25 / 无 0             （40%，见 _repl_component）

    2026-11-05 裁定「负分截 0」由质量项 max(0,·) 承接（其余项恒非负）。
    score 仅作内部计算量（映射星级）；前端只展示星级、不展示具体分数；
    仍只作披露字段，不参与任何排序、门槛或减量。
    """
    breadth = 25 if level == "强共振" else 10
    quality = max(0, (5 - min_dev) * 3)
    shape = 10 if seg_ok_all else 0
    return min(100, breadth + quality + shape + repl_component)


def _independent_origins(positions: Iterable[int]) -> int:
    """统计独立起点数：按时间排序后与上一个已确认起点相距 ≥20 根才计一个。"""
    ordered = sorted({int(pos) for pos in positions}, reverse=True)
    count = 0
    anchor: int | None = None
    for pos in ordered:
        if anchor is None or abs(anchor - pos) >= 20:
            count += 1
            anchor = pos
    return count


def _date_key(value: Any) -> int:
    try:
        return int(str(value).replace("-", ""))
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# 形态排序（SORT_MODE=pattern）：离散、可解释、可逐条打印的字典序键。
# 硬约束（用户 2026-11-04 原话）：禁止加权求和、禁止任何形式的「综合分」。
# 层序沿用 v7.93 既有结构键口径（v793_rules.KEY_ORDER：结构→买点→级别→共振→完备→兜底），
# 其后补「区间套层级」「时间新鲜度」两层；每层只回答「有/没有、几类、几档」。
# 默认 legacy：现有顺序与行为完全不变。
# ---------------------------------------------------------------------------
SORT_MODE = (os.environ.get("CHANLUN_SORT_MODE") or "legacy").strip().lower()
if SORT_MODE not in ("legacy", "pattern"):
    SORT_MODE = "legacy"

_BUY_ORDER = {"1": 0, "2": 1, "3": 2}
_BUY_LABEL = {"1": "一类", "2": "二类", "3": "三类"}


def _tri_state_rank(value: Any) -> int:
    """True→0 / None→1 / False→2（与 v793_rules KEY_ORDER 的 True>None>False 一致）。"""
    if value is True:
        return 0
    if value is None:
        return 1
    return 2


def _pattern_segments(rep: Dict[str, Any], point: Dict[str, Any]) -> Tuple[tuple, List[str]]:
    """返回 (字典序 rank 元组, 可读拆解片段)。每层独立，无权重、无求和。"""
    ranks: List[Any] = []
    labels: List[str] = []

    # L1 rule0 合法性（来源：payload["rule0"]，写于 _enrich_payload / v793_rules.rule0_validate）
    # 取不到的直说取不到：旧构建（11-03 及以前）payload 没有 rule0 键，此时只标「未取到」，
    # 不能伪写成「拒绝」。
    if "rule0" in rep:
        r0 = rep.get("rule0") or {}
        ok = bool(r0.get("ok"))
        ranks.append(0 if ok else 2)
        labels.append("rule0:" + ("通过" if ok else "拒绝(%s)" % (r0.get("primary_class") or "未标")))
    else:
        ranks.append(1)
        labels.append("rule0:未取到")

    # L2 买卖点分类（缠论形态：一买 > 二买 > 三买 > 未定；来源 payload["buy_type"]）
    bt = rep.get("buy_type")
    bt_key = "".join(ch for ch in str(bt) if ch.isdigit())[:1] if bt is not None else ""
    ranks.append(_BUY_ORDER.get(bt_key, 3))
    labels.append("买卖点:" + _BUY_LABEL.get(bt_key, "未定"))

    # L3 结构类型（终1/终2 顶-顶 / 底-底，与锚点同向）：跌结构=底-底(买) 优先
    up = bool(rep.get("up"))
    ranks.append(1 if up else 0)
    labels.append("结构:" + ("涨·顶-顶(卖)" if up else "跌·底-底(买)"))

    # L4 级别一致性（payload["level_upgraded"] / level_basis）
    lv = rep.get("level_upgraded")
    ranks.append(_tri_state_rank(lv))
    labels.append("级别:" + ("已升级" if lv is True else ("unknown" if lv is None else "未升级")))

    # L5 共振广度：只看独立起点数；chain_count 仅披露，不进排序（2026-11-05 裁定）
    ind = int(point.get("independent_origins") or 0)
    cc = int(point.get("chain_count") or 0)
    ranks.append(-ind)
    labels.append("独立起点:%d" % ind)
    labels.append("链数:%d(披露)" % cc)

    # L6 区间套层级（point["nest"] 的 To/Ti/anchor_pos，见 _resonance_detail）：
    # 同共振级别内，区间套机器判过（v7.93o 两态 ok）者优先；reject（空池/打平）
    # 不进本层，也不扣分；层级用最小 Ti 作可读说明，不参与紧凑排序
    nest_items = point.get("nest_judged") or []
    tis = [int((d.get("nest") or {}).get("Ti") or 0) for d in nest_items]
    tis = [x for x in tis if x > 0]
    ranks.append(0 if nest_items else 1)
    labels.append("区间套:" + ("×%d(最小子层跨度=%d)" % (len(nest_items), min(tis)) if nest_items and tis
                               else ("×%d" % len(nest_items) if nest_items else "无")))

    # L7 完备性（payload["complete"] / complete_basis）
    cp = rep.get("complete")
    ranks.append(_tri_state_rank(cp))
    labels.append("完备:" + ("完备" if cp is True else ("unknown" if cp is None else "不完备")))

    # L8 时间新鲜度：终2 距今根数（point["pos"] 即 t2pos），分档不连续
    try:
        t2 = int(point.get("pos"))
    except (TypeError, ValueError):
        t2 = 10 ** 9
    bucket = 0 if t2 <= 5 else 1 if t2 <= 10 else 2 if t2 <= 20 else 3 if t2 <= 60 else 4
    ranks.append(bucket)
    labels.append("终2距今:%d根" % t2)

    # L9 稳定兜底
    tail = (str(point.get("code")), str(point.get("date")))
    ranks.append(tail)
    labels.append("兜底:%s/%s" % (point.get("code"), point.get("date")))
    return tuple(ranks), labels


def _point_order_key(point: Dict[str, Any]) -> tuple:
    """legacy 与 pattern 共用的排序入口；legacy 与 L1486/L1504 原键逐字一致。"""
    if SORT_MODE == "pattern" and "__ranks" in point:
        return point["__ranks"]
    # 2026-11-05 用户裁定：chain_count 只披露，不进排序；广度只用独立起点数
    return (-int(point.get("independent_origins") or 0),
            -_date_key(point.get("date")), point["code"])


def build_resonance_points(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把命中明细聚合成共振点（纯派生，不改动 hits 本身）。"""
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for item in hits:
        groups.setdefault((item["code"], bool(item["up"])), []).append(item)

    points: List[Dict[str, Any]] = []
    for (code, up), items in groups.items():
        # 代表链：dev 最小 > 起点最早（2026-11-05 用户裁定：seg_ok 只披露，不参与任何排序）
        ordered = sorted(
            items,
            key=lambda x: (int(x.get("dev", 999)), -x["pos"]),
        )
        rep = ordered[0]
        tags: List[str] = []
        for item in ordered:
            tag = item.get("tag")
            if tag not in tags:
                tags.append(tag)
        details = [_resonance_detail(item) for item in ordered]
        # B链区间套（2026-10-31 用户裁定·第三次）：区间套机器判过即升级为一条独立共振链——
        # 计入 chain_count / chains / min_dev；其中 chain_count 只披露，不参与 level 分级。
        # 独立起点口径（2026-11-01 用户裁定 A）：锚点自建 T1/T2 也过门（inner_ok）时，
        # 锚点→终2 本身是一条合格 B链，锚点是另一个物理起点，计入 independent_origins；
        # 未过门者只作母链的第二组角度校验，不加独立起点。
        # v7.93o（2026-11-10 终裁）：记账以区间套两态为准——只有 inner_state=="ok"（机器真判过）
        # 的链进 chains / min_dev / independent_origins / 四档 / 100 分制 / 排序；reject（空池/打平）
        # 一律不计、不扣分、不进分母，仅随 details[].inner 单独披露。
        # 展示用的 point["nest"] 仍按 B 链收敛（nest.ok）挂载，口径与 v7.93n 完全一致，
        # 避免前端在 nest 明细上看到缺失字段；两套集合分开命名。
        nest_items = [d for d in details if (d.get("nest") or {}).get("ok")]     # 展示（不变）
        nest_judged = [d for d in details if (d.get("inner") or {}).get("state") == "ok"]  # 记账
        nest_tags = [f"{d['tag']}·区间套" for d in nest_judged]
        # 每条被计入的区间套链都要贡献自己的 dev：nest.ok 项沿用 B 链收敛 dev（与 v7.93n 一致）；
        # inner 过门但 nest.ok=False 的项用其自建链 dev（dev_inner，本身已过 dev<=5）。
        nest_devs = []
        for d in nest_judged:
            _dv = (d.get("nest") or {}).get("dev")
            if _dv is None:
                _dv = (d.get("inner") or {}).get("dev")
            if _dv is not None:
                nest_devs.append(int(_dv))
        nest_origins = [int((d.get("inner") or {}).get("anchor_pos") or 0) for d in nest_judged]
        nest_origins = [p for p in nest_origins if p > 0]
        # C链（价格刻度，2026-10-31 用户裁定）：成立即一条独立共振链，同样计入
        # min_dev 参与评分披露；chain_count 只披露；区间套与母链同为物理起点，
        # 故不增加 independent_origins。
        c_items = [d for d in details if (d.get("cchain") or {}).get("ok")]
        c_tags = [f"{d['tag']}·C链" for d in c_items]
        c_devs = [int(d["cchain"]["dev"]) for d in c_items]
        chains = tags + nest_tags + c_tags
        min_dev = min([int(item.get("dev", 999)) for item in ordered] + nest_devs + c_devs)
        # 评分入参（复原自 2026-11-03 备份）：全链形态端点是否全部达标
        seg_ok_all = all(bool(item.get("seg_ok")) for item in ordered)
        independent = _independent_origins([int(item["pos"]) for item in ordered] + nest_origins)
        level = _resonance_level(independent)
        # v7.93h 父子层分量（满分 40）：point 内最大 pc_layer_count（1=无复制 / 2=两层 / 3=三层）
        pc_max_layer = max(int(item.get("pc_layer_count") or 1) for item in ordered)
        pc_max_depth = max(int(item.get("pc_depth") or 1) for item in ordered)
        pc_bonus = _repl_component(pc_max_layer)
        # 2026-11-04 用户裁定：评分恢复为披露字段，只写三个键，不参与下面的排序
        score = _resonance_score(level, min_dev, seg_ok_all, pc_bonus)
        point: Dict[str, Any] = {
            "code": code,
            "up": up,
            # 交易方向（用户 2026-10-22 裁定）：结构完成→反向行情。跌结构(起点在高,up=False)→买；涨结构(up=True)→卖
            "side": "sell" if up else "buy",
            # 共振点展示位（用户 2026-10-22 裁定）：取终2端（结构完成点），非起点端
            "date": rep.get("end2_date"),
            "price": rep.get("end2_price"),
            "pos": rep.get("t2pos"),
            "chain_count": len(chains),
            "independent_origins": independent,
            "chains": chains,
            "level": level,
            "min_dev": min_dev,
            "details": details,
            # B链区间套（2026-10-31 用户裁定）：成立项已并入 chains/chain_count
            "nest": nest_items,
            "nest_count": len(nest_items),
            # v7.93o：机器真判过（inner_state=="ok"）的区间套集合——chains / min_dev /
            # independent_origins / 四档 / 评分 / 排序只读这一组；reject 不在此集合内。
            "nest_judged": nest_judged,
            "nest_judged_count": len(nest_judged),
            # C链（2026-10-31 用户裁定）：成立项已并入 chains/chain_count
            "cchain": c_items,
            "cchain_count": len(c_items),
            "chain_count_with_nest": len(chains),  # 兼容旧字段：现已等同 chain_count
            # Top10 对齐三级页：从代表链补 名称(锚点名) / 窗口值 / 买点
            "nm": rep.get("nm"),
            "win": rep.get("win"),
            "buy_type": rep.get("buy_type"),
            # 评分三键：披露用；排序键/seq_key/硬门都不读它们
            # 2026-11-08 用户裁定（v7.93h 同日修订）：星级统一按分映射（≥80→3 / 60-79→2 / <60→1），
            # 取消「强共振恒 3 星」。实际效果：三层复制(≤90)→3星、两层复制(≤75)→2星、无复制(≤50)→1星。
            "score": score,
            "strength": _strength_from_score(score),
            "strength_score": score,
            # v7.93g 父子层加分披露（不参与排序/分级/命中）
            "pc_bonus": pc_bonus,
            "pc_max_layer": pc_max_layer,
            "pc_max_depth": pc_max_depth,
        }
        if SORT_MODE == "pattern":
            ranks, labels = _pattern_segments(rep, point)
            point["__ranks"] = ranks
            point["sort_key"] = labels
        points.append(point)
    # 2026-11-04 用户裁定：legacy 排序键零改动（结构量）；pattern 走离散形态字典序
    points.sort(key=_point_order_key)
    return points


def sequence_top(
    points: List[Dict[str, Any]],
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """每票取一个结构链数最多的共振点，按结构给出前 limit 条，写 seq_no。

    2026-11-04 用户裁定：payload 键 recommend → sequence；rank → seq_no，
    并注明「不代表强弱」。排序只用结构量（独立起点数、链数、日期、代码），无数字指标。
    """
    best: Dict[str, Dict[str, Any]] = {}

    def seq_key(point: Dict[str, Any]) -> tuple:
        return _point_order_key(point)

    for point in points:
        current = best.get(point["code"])
        if current is None or seq_key(point) < seq_key(current):
            best[point["code"]] = point
    ordered = sorted(best.values(), key=seq_key)[:limit]
    out: List[Dict[str, Any]] = []
    for i, point in enumerate(ordered, 1):
        item = dict(point)
        item["seq_no"] = i
        item["order_basis"] = "结构链数与独立起点，不代表强弱"
        out.append(item)
    return out


class _ScanStream:
    """scan_stream 返回的迭代器：附带 offline / data_last_date 元信息（P0-5，仅离线模式有值）。"""

    def __init__(self, gen: Iterator[Tuple[str, Dict[str, Any]]], offline: bool = False,
                 data_last_date: Optional[str] = None) -> None:
        self._gen = gen
        self.offline = offline
        self.data_last_date = data_last_date

    def __iter__(self) -> "_ScanStream":
        return self

    def __next__(self) -> Tuple[str, Dict[str, Any]]:
        return next(self._gen)


def scan_stream(
    codes: Iterable[str],
    asof: str,
    window: int = 30,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """逐票扫描生成器：yield (status, item)，status ∈ {"ok","error","cancelled"}。

    - "ok":   item={"code", "hits", "rejected"}（该票的未去重明细）
    - "error": item={"code", "error"}
    - "cancelled": item={"code", "processed", "total"}，随后停止迭代

    CHANLUN_OFFLINE=1（P0-5）：不碰 baostock 闸门，bs_available=False，只用缓存；
    返回的迭代器附带 .offline / .data_last_date（池内缓存 last_date 最小值）。
    """
    offline = _is_offline()
    # S2 自愈分支（最小改法）：开关默认 off；off 时不加载判据模块、不改变任何产出。
    # 判据只在扫描期打标，绝不在这里重拉（fetch 不得引入本模块）。
    # P7（复核遗留）：开关解析统一由 cache_health.selfheal_enabled() 提供，本处不再重复实现。
    _cache_health = None
    try:
        from p21_engine import cache_health as _cache_health  # noqa: F401 - 运行时绑定
    except Exception as _heal_import_err:  # noqa: BLE001 - 模块缺失时静默关态
        global _HEAL_IMPORT_WARNED
        if not _HEAL_IMPORT_WARNED:
            _HEAL_IMPORT_WARNED = True
            warnings.warn(
                f"p21_engine.cache_health 加载失败({_heal_import_err})，自愈分支已关闭",
                stacklevel=2,
            )
    heal_on = _cache_health.selfheal_enabled() if _cache_health is not None else False
    # 方案 B：上市日期不再只在自愈开关下加载——事实点（上市首日）是并池的一等起点，
    # 拿不到官方日期时 origin_pool 会退化为缓存首根并标注，不会中断扫描。
    listing: Optional[Dict[str, Optional[str]]] = None
    if _cache_health is not None:
        try:
            listing = _cache_health.load_listing_dates()
        except Exception as _listing_err:  # noqa: BLE001 - 缺失时退回首根代用
            warnings.warn(f"上市日期加载失败({_listing_err})：事实点按缓存首根代用", stacklevel=2)
            listing = None
    uniq: List[str] = []
    seen_set = set()
    for raw_code in codes:
        code = to_baostock(raw_code)
        if code not in seen_set:
            seen_set.add(code)
            uniq.append(code)
    total = len(uniq)
    data_last_date: Optional[str] = None
    if offline:
        dates = []
        for code in uniq:
            payload = _load_cache_payload(code, allow_write=False)
            if payload and payload.get("last_date"):
                dates.append(payload["last_date"])
        data_last_date = min(dates) if dates else None

    def _gen() -> Iterator[Tuple[str, Dict[str, Any]]]:
        hits_count = 0
        rejected_count = 0
        errors_count = 0
        logged_in = False
        bs_available = False
        bs_token: Optional[object] = None

        # C3（cachefix 20261103c）：登录守卫。want 与“全齐”只算一次，登录与预取共用同一结果。
        # 顺序固定：want → 全齐判定 → 若齐跳过 login/prime，否则 login → prime。
        want_end = asof
        try:
            want_end = min(asof, _last_closed_trading_day())
        except Exception:
            want_end = asof
        up_to_date = False
        covered = False
        # M06：阶段二网络调用计数归零（验收 #4）。阶段一内 _ACTIVE_PHASE="updating"。
        global _ACTIVE_PHASE, _PHASE2_NET_CALLS
        _ACTIVE_PHASE = "updating"
        _PHASE2_NET_CALLS = 0
        if not offline:
            # 盘中/未来 asof（want < asof）不算“全齐”：当日新数据尚未落盘，必须走原登录+预取路径。
            covered = asof <= want_end
            if covered:
                try:
                    up_to_date = _pool_all_up_to_date(uniq, want_end)
                except Exception:
                    up_to_date = False

        def _bs_login() -> bool:
            """登录一次。调用方保证非离线且尚未登录；异常一律降级腾讯兜底，不中断跑批。"""
            nonlocal logged_in, bs_available, bs_token
            import sys as _sys

            # P0-1：超时必须设在 login 之前——baostock 长连接在 login 时建立，之后每票再设对既有连接无效
            prev_timeout = socket.getdefaulttimeout()
            socket.setdefaulttimeout(FETCH_TIMEOUT)
            login_msg = f"gate timeout {BS_LOCK_TIMEOUT}s"
            try:
                # P0-3：向进程内唯一闸门登记会话；login 由闸门在 refs==0 时执行
                bs_token = bs_gate.acquire("screener", timeout=BS_LOCK_TIMEOUT)
                logged_in = True
                bs_available = True
            except Exception as exc:  # noqa: BLE001 - 登录异常一律降级
                login_msg = str(exc)
                warnings.warn(f"baostock login 异常({exc})：降级腾讯兜底", stacklevel=2)
            finally:
                socket.setdefaulttimeout(prev_timeout)  # 登录完成立即恢复原值
            if not bs_available:
                print(f"[screener] baostock login failed ({login_msg}); falling back to Tencent only", file=_sys.stderr)
            return bs_available

        def _ensure_login() -> bool:
            """懒加载兜底：开头因“全齐”跳过登录后，某票确实缺数据时才按需登录（整轮只试一次）。"""
            nonlocal lazy_done
            if offline or bs_available or logged_in:
                return bs_available
            if not up_to_date or lazy_done:
                return bs_available
            lazy_done = True
            import sys as _sys
            print(f"[screener] login on-demand (cache changed during scan) codes={len(uniq)}", file=_sys.stderr, flush=True)
            return _bs_login()

        lazy_done = False

        def _update_progress(done: int, current: str, **extra: Any) -> None:
            """阶段一「更新行情」进度：环上只报完成数，失败数走单独字段。"""
            if on_progress is None:
                return
            payload = {
                "phase": "updating",
                "update_done": done,
                "update_total": total,
                "update_current": current,
                "update_skipped": skip_update,
            }
            payload.update(extra)
            on_progress(payload)

        def _screen_progress(processed: int, current: str, **extra: Any) -> None:
            """阶段二「选股」进度：维持既有 processed/total 口径（失败也计入 processed）。"""
            if on_progress is None:
                return
            payload = {
                "phase": "screening",
                "code": current,
                "processed": processed,
                "total": total,
                "hits": hits_count,
                "rejected": rejected_count,
                "errors": errors_count,
            }
            payload.update(extra)
            on_progress(payload)

        def _heartbeat() -> None:
            """预取/登录前心跳：刷新 task.last_update（看门狗 60s 阈值不抬高）。"""
            _update_progress(0, "")

        skip_update = False
        skip_index: Optional[Dict[str, Any]] = None
        # Q2：跳过判据只认索引（覆盖日 + universe 指纹 + 逐票 entries），不再要求
        # _pool_all_up_to_date 全齐——失败票会让“全齐”永远为假，导致每天反复空转。
        if not offline and covered:
            try:
                skip_index = _skip_index(uniq, want_end)
                skip_update = skip_index is not None
            except Exception:
                skip_update = False

        # ---- 阶段一：更新行情（逐票 fetch 走网络 → 逐票原子写缓存） ----
        manifest: Optional[Dict[str, Dict[str, Any]]] = None
        manifest_path: Optional[str] = None
        run_id = _dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        failed_n = 0
        hold_n = 0
        if not offline:
            _update_progress(total if skip_update else 0, "")
            if skip_update:
                import sys as _sys
                print(f"[screener] update skipped (already fresh after close) codes={len(uniq)}", file=_sys.stderr, flush=True)
                # 跳过更新：用索引里的逐票 verdict/last_date 重建 manifest，阶段二硬校验
                # 照常执行（输入集合与全量更新后一致），只省掉阶段一的网络空转。
                _idx_entries = (skip_index or {}).get("entries") or {}
                manifest = {
                    c: {
                        "verdict": str((_idx_entries.get(c) or {}).get("verdict") or "fresh"),
                        "last_date": str((_idx_entries.get(c) or {}).get("last_date") or ""),
                        "path": "index", "wrote": False, "reason": "update_skipped",
                    }
                    for c in uniq
                }
                hold_n = sum(1 for v in manifest.values() if v.get("verdict") == "hold")
                failed_codes = [c for c, v in manifest.items() if v.get("verdict") == "failed"]
                failed_n = len(failed_codes)
                covered_day = str((skip_index or {}).get("covered_trading_day") or want_end)
                manifest_path = _write_manifest({
                    "run_id": run_id, "complete": True, "update_skipped": True,
                    "asof": want_end, "covered_trading_day": covered_day,
                    "universe_n": total,
                    "universe_hash": _universe_hash(uniq),
                    "created_at": _dt.datetime.now().isoformat(timespec="seconds"),
                    "hold_n": hold_n, "failed_n": failed_n,
                    "failed_codes": failed_codes[:200],
                    "entries": manifest,
                })
                _update_progress(total, "", update_skipped=True, update_failed_n=failed_n,
                                 update_hold_n=hold_n,
                                 update_failed_codes=failed_codes[:50],
                                 manifest_path=manifest_path,
                                 covered_trading_day=covered_day)
            if not skip_update:
                if up_to_date:
                    import sys as _sys
                    print(f"[screener] login skipped (all up-to-date) codes={len(uniq)}", file=_sys.stderr, flush=True)
                else:
                    _bs_login()
                # C（cachefix 20261103）：整池一次性预取当日快照（40 只/次），让“次日首跑”的
                # 每票 1 根增量变成内存追加。任何异常都吞掉，回落原 baostock 增量。
                # C2（cachefix 20261103b）：预取守卫。守卫与登录守卫共用上面的同一个 up_to_date/want_end。
                if up_to_date:
                    import sys as _sys
                    print(f"[screener] snapshot prime skipped (all up-to-date) codes={len(uniq)}", file=_sys.stderr, flush=True)
                elif not covered:
                    # G7（审查修复）：盘中/周末 want<asof，当日 bar 未落盘，预取必然 0 命中（白花 ~0.9s）。
                    import sys as _sys
                    print(f"[screener] snapshot prime skipped (asof not covered) codes={len(uniq)}", file=_sys.stderr, flush=True)
                else:
                    _heartbeat()
                    try:
                        _prime_snapshot(uniq, want_end)
                    except Exception:
                        pass
                    _heartbeat()
                manifest = {}
                for uidx, code in enumerate(uniq):
                    if cancel_event is not None and cancel_event.is_set():
                        _write_manifest({
                            "run_id": run_id, "complete": False, "cancelled": True,
                            "asof": want_end, "universe_n": total,
                            "universe_hash": _universe_hash(uniq),
                            "created_at": _dt.datetime.now().isoformat(timespec="seconds"),
                            "entries": manifest,
                        })
                        yield ("cancelled", {"code": code, "processed": uidx, "total": total})
                        return
                    _update_progress(uidx, code)  # fetch 前置心跳
                    diag: Dict[str, Any] = {}
                    verdict, reason = "failed", ""
                    prev_timeout = socket.getdefaulttimeout()
                    try:
                        socket.setdefaulttimeout(FETCH_TIMEOUT)
                        try:
                            fetch(code, asof, bs_available=bs_available,
                                  ensure_login=_ensure_login, diag=diag)
                        finally:
                            socket.setdefaulttimeout(prev_timeout)
                        verdict, reason = _classify_update(want_end, diag)
                    except BsHistoryTooShort as exc:
                        verdict, reason = "failed", f"short_history: {exc}"
                    except Exception as exc:  # noqa: BLE001 - 单票失败不影响整池
                        verdict, reason = "failed", f"{type(exc).__name__}: {exc}"
                    manifest[code] = {
                        "verdict": verdict,
                        "path": diag.get("path"),
                        "last_date": diag.get("last_date"),
                        "wrote": diag.get("wrote"),
                        "reason": reason,
                    }
                    _update_progress(uidx + 1, code)
                failed_codes = [c for c, v in manifest.items() if v.get("verdict") == "failed"]
                hold_n = sum(1 for v in manifest.values() if v.get("verdict") == "hold")
                failed_n = len(failed_codes)
                manifest_path = _write_manifest({
                    "run_id": run_id, "complete": True,
                    "asof": want_end, "covered_trading_day": want_end,
                    "universe_n": total,
                    "universe_hash": _universe_hash(uniq),
                    "created_at": _dt.datetime.now().isoformat(timespec="seconds"),
                    "hold_n": hold_n, "failed_n": failed_n,
                    "failed_codes": failed_codes[:200],
                    "entries": manifest,
                })
                _update_progress(total, "", update_failed_n=failed_n, update_hold_n=hold_n,
                                 update_failed_codes=failed_codes[:50],
                                 manifest_path=manifest_path,
                                 covered_trading_day=want_end)
                # 阶段一未取消即写索引（含 failed 票的 verdict）：跳过时失败票仍在
                # update_failed_n / 失败清单 / manifest 露出，阶段二直接跳过，绝不用旧数据冒充。
                # 差一天（覆盖日不匹配）即判定失效、全量重试，故瞬时失败不会永久冻结。
                _write_update_index(uniq, want_end, hold_n, failed_n=failed_n, entries={
                    c: {"verdict": v.get("verdict"), "last_date": v.get("last_date")}
                    for c, v in manifest.items()
                })
                # 阶段二纯读缓存，提前释放 baostock 会话，不占闸门空转
                if bs_token is not None:
                    try:
                        bs_gate.release(bs_token)
                    except Exception as exc:  # noqa: BLE001
                        warnings.warn(f"baostock release 异常({exc})", stacklevel=2)
                    finally:
                        bs_token = None
        # 阶段二前清空当日快照：峰值内存不驻留全池
        _SNAP_BARS.clear()
        _ACTIVE_PHASE = "screening"
        _screen_progress(0, "")
        try:
            for idx, code in enumerate(uniq):
                if cancel_event is not None and cancel_event.is_set():
                    # 阶段二取消：在 run manifest 上打取消标记（更新趟已完成，但本轮结果作废）
                    if manifest_path:
                        try:
                            _mp = Path(manifest_path)
                            _payload = json.loads(_mp.read_text(encoding="utf-8"))
                            _payload["cancelled"] = True
                            _payload["cancelled_phase"] = "screening"
                            _payload["processed_at_cancel"] = idx
                            _atomic_write_json(_mp, _payload)
                        except Exception as exc:  # noqa: BLE001 - 标记失败不影响取消
                            warnings.warn(f"manifest 取消标记失败: {exc}", stacklevel=2)
                    yield ("cancelled", {"code": code, "processed": idx, "total": total})
                    return

                def _progress() -> None:
                    _screen_progress(idx + 1, code)

                try:
                    ent = (manifest or {}).get(code) or {}
                    if ent.get("verdict") == "failed":
                        # 阶段一没拿到本轮新数据：阶段二直接跳过，绝不用旧缓存冒充新数据
                        errors_count += 1
                        _progress()
                        yield ("error", {
                            "code": code,
                            "error": "update_failed: " + (ent.get("reason") or "unknown"),
                            "skipped": True,
                            "update_verdict": "failed",
                        })
                        continue
                    if offline:
                        rows = fetch(code, asof)
                    else:
                        # 阶段二纯读缓存（不走网络）；硬校验磁盘与 manifest 的 last_date 一致
                        payload = _load_cache_payload(code, allow_write=False)
                        disk_last = payload.get("last_date") if payload else None
                        if payload is None:
                            errors_count += 1
                            _progress()
                            yield ("error", {"code": code, "error": "manifest_mismatch: cache missing",
                                             "skipped": True, "update_verdict": ent.get("verdict")})
                            continue
                        if disk_last != ent.get("last_date"):
                            errors_count += 1
                            _progress()
                            yield ("error", {
                                "code": code,
                                "error": f"manifest_mismatch: disk={disk_last} manifest={ent.get('last_date')}",
                                "skipped": True,
                                "update_verdict": ent.get("verdict"),
                            })
                            continue
                        if ent.get("verdict") == "fresh" and str(disk_last or "") < want_end:
                            errors_count += 1
                            _progress()
                            yield ("error", {
                                "code": code,
                                "error": f"manifest_stale: last={disk_last} < {want_end}",
                                "skipped": True,
                                "update_verdict": "failed",
                            })
                            continue
                        rows = _tradable_rows(payload["rows"], want_end)
                    if not rows:
                        errors_count += 1
                        _progress()
                        yield ("error", {"code": code, "error": "no bars"})
                        continue
                    degrade = _cache_health.inspect(code, rows, listing) if heal_on else None
                    result = analyze(rows, window, code=code, listing=listing)
                    if result is None:
                        errors_count += 1
                        _progress()
                        err_item = {"code": code, "error": f"bars<{2 * ZN + 5}"}
                        if degrade is not None and degrade.get("kind") == "damaged":
                            err_item["cache_degraded"] = True
                            err_item["cache_degraded_reason"] = degrade.get("cache_degraded_reason")
                        yield ("error", err_item)
                        continue
                    code_hits: List[Dict[str, Any]] = []
                    code_rejected: List[Dict[str, Any]] = []
                    code_observed: List[Dict[str, Any]] = []
                    win = window
                    items = result.get(f"hits{win}", [])
                    # v7.93（2026-11-04 用户裁定）：第 0 号规则接入生产主链路，入池前
                    # 起点/终1/终2 三处同验（level='bi'）。笔序列与 legal_sets 按票只算一次；
                    # 2026-11-05 用户裁定⑥：终2 槽降为标注层（不拦截），起点/终1 仍为硬门。
                    last_i = len(rows) - 1
                    pens_all = result.get("_pens") or (struct_points(rows) if items else [])
                    ctx_all = endpoint_rules.legal_sets(pens_all) if pens_all else None
                    pen_pos = {int(p[0]): k for k, p in enumerate(pens_all)}
                    center = _near_center(rows) if items else None
                    for item in items:
                        payload = dict(item)
                        payload.update({"code": code, "win": win})
                        _enrich_payload(payload, rows)
                        r0 = v793_rules.rule0_validate(rows, pens_all, last_i, payload, ctx=ctx_all)
                        payload["rule0"] = {
                            "ok": r0["ok"],
                            "primary_reason": r0["primary_reason"],
                            "primary_class": r0["primary_class"],
                            "primary_role": r0["primary_role"],
                            "slots": r0["slots"],
                        }
                        # 买卖点真判（一类/二类/三类，几何条件；不默认一类）
                        bt = v793_rules.classify_buy_type(rows, payload, center)
                        payload["buy_type"] = bt["type"]
                        payload["buy_basis"] = bt["basis"]
                        # 级别升级（窗口步进 2 + kept[-1]）
                        t2bar = last_i - int(payload["t2pos"])
                        lv = v793_rules.level_of(pens_all, pen_pos.get(t2bar, 10 ** 9))
                        payload["level_upgraded"] = lv["value"]
                        payload["level_basis"] = lv["basis"]
                        # 完备性（只有 10 只有 60 分数据；其余 unknown，绝不默认 True）
                        cp = v793_rules.completeness(code.split(".")[-1], rows, payload, last_i)
                        payload["complete"] = cp["value"]
                        payload["complete_basis"] = cp["basis"]
                        # 2026-11-05 用户裁定⑤：seg_ok 降为注记（保留计算与输出），
                        # 不再作为硬门；是否可报只由第 0 号规则判定。
                        # 2026-11-05 用户裁定⑥：终2 槽降为标注（legal/missing 照算照写，不拦截）；
                        # 起点槽 + 终1 槽仍为硬门。AUDIT_RULE0_OFF 保持 False（它连起点/终1 一起放行）。
                        # 口径分工（2026-11-06 用户裁定，方案 A「口径分层，不动取点」）：
                        #   出链（hit）对终1 的要求 = **笔端点**，就由本槽 r0_term1_legal 管，
                        #   不新增门槛、不改取点、不改命中、不改档位顺序；
                        #   日段端点（term1_is_seg）不在出链级使用，只在「复制成立」一级当必要条件。
                        #   等价关系：r0_term1_legal => 终1 是笔端点（classify 遇 j=None 直接判
                        #   C1「非笔端点」）；反向不成立（还要求笔级分型三笔同向 + 给定价与端点
                        #   bar 同源）。因此不新增 term1_is_pen：hits 已全部过本槽，终1 天然是
                        #   笔端点，再记一个字段就是第二真相源。
                        _by_role = {s.get("role"): s for s in (r0.get("slots") or [])}
                        _s_start = _by_role.get("起点") or {}
                        _s_t1 = _by_role.get("终1") or {}
                        _s_t2 = _by_role.get("终2") or {}
                        payload["r0_ok"] = bool(r0["ok"])
                        payload["r0_start_legal"] = bool(_s_start.get("legal"))
                        payload["r0_term1_legal"] = bool(_s_t1.get("legal"))
                        payload["r0_term2_legal"] = bool(_s_t2.get("legal"))
                        payload["r0_term2_missing"] = _s_t2.get("missing")
                        payload["r0_term2_reason"] = _s_t2.get("reason")
                        payload["r0_missing_count"] = sum(
                            1 for s in (r0.get("slots") or []) if not s.get("legal"))
                        if AUDIT_RULE0_OFF or (payload["r0_start_legal"] and payload["r0_term1_legal"]):
                            code_hits.append(payload)
                        else:
                            payload["reject_class"] = r0["primary_class"]
                            payload["reject_reason"] = r0["primary_reason"]
                            code_rejected.append(payload)
                    # v7.93f 两级倒推（2026-11-08 用户裁定）：rule0 已过滤的链才重选，与离线口径一致。
                    # 子层快照固定（第一遍 analyze 产出的 gate=True 链底册），防递归死锁。
                    allc = result.get("_all_chains") or []
                    # v7.93k：gate 键加票号，两级只在本票内匹配（跨票 bar 下标撞号不再互相救活）。
                    gate_set = {(code, bool(c["up"]), int(c["pos"]), int(c["t2pos"]))
                                for c in allc if c.get("gate")}
                    pool_pos = {int(c["pos"]) for c in allc}
                    for payload in code_hits:
                        apply_two_level_selection(payload, rows, gate_set, pool_pos, code)
                    # v7.93m（方案 B）：撑不起两级的链回落池内极值，链不剔除、不消失。
                    # 观察集：只补展示字段，不跑 rule0/buy_type（不参与命中判定）
                    for ob in result.get("observed", []):
                        o = dict(ob)
                        o.update({"code": code, "win": win})
                        _enrich_payload(o, rows)
                        o["hit"] = False
                        o["observed_only"] = True
                        o["pool_authority"] = False
                        o["endpoint_confirmed"] = False
                        o["src"] = o.get("source_set") or "legacy1500"
                        code_observed.append(o)
                    hits_count += len(code_hits)
                    rejected_count += len(code_rejected)
                    # 2026-11-05 用户裁定：权威/观察同键（code,date,price,up）重复的，
                    # 从 observed 剔除（权威已有）；observed 仍恒 hit=False / observed_only=True。
                    _auth_keys = {(h.get("code"), h.get("date"), float(h.get("price") or 0.0),
                                   bool(h.get("up"))) for h in code_hits}
                    code_observed = [
                        o for o in code_observed
                        if (o.get("code"), o.get("date"), float(o.get("price") or 0.0),
                            bool(o.get("up"))) not in _auth_keys
                    ]
                    _progress()
                    item_out: Dict[str, Any] = {"code": code, "hits": code_hits,
                                                "rejected": code_rejected,
                                                "observed": code_observed}
                    if degrade is not None and degrade.get("kind") == "damaged":
                        item_out["cache_degraded"] = True
                        item_out["cache_degraded_reason"] = degrade["cache_degraded_reason"]
                    yield ("ok", item_out)
                except Exception as exc:  # noqa: BLE001 - 单票失败不影响整池
                    errors_count += 1
                    _progress()
                    yield ("error", {"code": code, "error": str(exc)})
            # M06 验收 #4：screening 期间网络调用数（应为 0），落到 manifest 与任务字典
            _ACTIVE_PHASE = "done"
            if manifest is not None:
                try:
                    _write_manifest({
                        "run_id": run_id, "complete": True,
                        "asof": want_end, "universe_n": total,
                        "universe_hash": _universe_hash(uniq),
                        "created_at": _dt.datetime.now().isoformat(timespec="seconds"),
                        "update_skipped": skip_update,
                        "hold_n": hold_n, "failed_n": failed_n,
                        "failed_codes": [c for c, v in manifest.items() if v.get("verdict") == "failed"][:200],
                        "phase2_net_calls": _PHASE2_NET_CALLS,
                        "entries": manifest,
                    })
                except Exception:
                    pass
            _screen_progress(total, "", phase2_net_calls=_PHASE2_NET_CALLS)
        finally:
            if bs_token is not None:  # P0-3：退出共享会话；logout 只由最后一个持有者执行
                try:
                    bs_gate.release(bs_token)
                except Exception as exc:  # noqa: BLE001
                    warnings.warn(f"baostock release 异常({exc})", stacklevel=2)
                finally:
                    bs_token = None

    return _ScanStream(_gen(), offline, data_last_date)


def scan(codes: Iterable[str], asof: str) -> Dict[str, Any]:
    """扫描自选池，返回两套窗口的命中与剔除明细（scan_stream 的同步包装）。

    CHANLUN_OFFLINE=1（P0-5）时额外在外层披露 offline / data_last_date，
    不侵入 finalize_scan_result。

    P5（复核遗留）：同步路径与 screen_tasks 后台任务同口径统计缓存降级，
    始终返回 degraded_count / degraded_codes（开关关闭时为 0 / []，字段不缺席）。
    口径：按代码去重后升序，degraded_count = 去重后的条数（不是累计次数）。
    """
    started = time.time()
    hits: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    observed: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    degraded_codes: set[str] = set()
    total = 0
    stream = scan_stream(codes, asof)
    for status, item in stream:
        if status == "ok":
            total += 1
            hits.extend(item["hits"])
            rejected.extend(item["rejected"])
            observed.extend(item.get("observed") or [])
            if item.get("cache_degraded"):
                degraded_codes.add(item["code"])
        elif status == "error":
            if item["code"] == "*":
                return {
                    "asof": asof,
                    "total": 0,
                    "hits": [],
                    "rejected": [],
                    "observed": [],
                    "observed_count": 0,
                    "errors": [{"code": "*", "error": item["error"]}],
                    "degraded_count": 0,
                    "degraded_codes": [],
                }
            total += 1
            errors.append({"code": item["code"], "error": item["error"]})
            if item.get("cache_degraded"):
                degraded_codes.add(item["code"])
        elif status == "cancelled":
            break
    payload = finalize_scan_result(asof, total, hits, rejected, errors, started, observed=observed)
    codes_sorted = sorted(degraded_codes)
    payload["degraded_count"] = len(codes_sorted)
    payload["degraded_codes"] = codes_sorted
    if stream.offline:
        payload["offline"] = True
        payload["data_last_date"] = stream.data_last_date
    return payload
