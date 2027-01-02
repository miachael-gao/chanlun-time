# -*- coding: utf-8 -*-
"""自选池 v7.92 选股（不复权日线）

算法与 scratch/other/scan_cyb_v792.py 完全一致，仅做工程化搬运：
  - 不再硬编码缓存/输出路径
  - 复用包内 p21_engine/chan_bi_fml.build_bi_fml（用户笔指标 1:1 移植）
  - 支持传入代码列表，供工作台自选池调用

口径：不复权（adjustflag=3），窗口 30/60，dev 容差 5，严格形态边=笔端点 ±2 bar。

v7.95p 变更摘要（2026-12-01 增量化收尾：移除休眠的 Group/Score 增量接口）：
  ① 背景：update_groups / update_resonance_points 在 scan_stream 中从未被调用
     （finalize_scan_result 不传 delta_hits / old_repl / old_points），实际恒走全量 build；
     实测二者绝对耗时均在微秒级（repl ~0.01ms / score ~0.03ms），相对 analyze 单票
     ~15ms 可忽略，真正的加速来自 T2 终2 快照复用（约 3.7x）。
  ② 删除：update_groups（含 _bucket_per_hit 稳定键）、update_resonance_points、
     _resonance_build_groups；finalize_scan_result 的 delta_hits / old_repl / old_points
     三个参数与两处增量 dispatch 一并删除，改为直接调用全量 build。
  ③ 保留：build_replication_groups / build_resonance_points 全量入口（replication /
     resonance 输出结构与字段零变化）；T2 快照增量链路（_term2_bar snapshot 复用 +
     _snapshot_cache 跨日加载/保存）。
  ④ 开关：CHANLUN_INCREMENTAL 收敛为仅控制 T2 快照加载——=0 时每根 K 线全量重算终2，
     缺省开启；不影响任何判据与阈值。
  ⑤ 验证：全市场 A/B（扫描 659 只、命中 >0 共 81 只、其中 8 只 30 日增量）与多票
     6×5 天 scan_stream 闭环，hits / observed 集合与全量基线逐条一致。
  ⑥ 不动：全部选股判据、阈值、终1/终2 取点、nest / nest_inner、评分公式与排序键、
     replication / resonance 输出契约、前端。

v7.93z7 变更摘要（2026-11-11 用户裁定 REQ-029，真实子链重新入配对）：
  ① 新增 _repl_inner_child（已于 v7.95y 删除，本段仅存档）：由父链 nest / nest_inner 派生「内层链」节点（临时对象，
     不写 hits、不落盘、不进 per_hit 回填）；坐标 pos=anchor_pos、v1=anchor_pos-T1、
     t2pos 继承父链，T1/T2 取内层，end1_* 取 nest，end2_* 继承父链（共同终2）。
  ② 建桶循环：父链入桶后追加子节点，并按桶内 (pos, v1) 去重（已有真实 hit 同坐标则不再派生）。
  ③ members 契约补全：pos / v1 / t2pos / T1 / T2 / end1_price / end2_price / inner_chain。
  ④ 资格门 = nest.ok=True 且 nest_inner.state=='ok'（z5 只看内层，会让 nest=null 的
     sz.000818 混入；本版天然排除，不需要黑名单）。
  ⑤ 评分不改公式：子链入桶 → 父子边成立 → 父链 pc_layer_count=2 → _repl_component(2)=25
     → pc_bonus=25 → score 提升 25 分档，排序键（L2660）自动前移。
  ⑥ 不动：两层起点池（父层 pool_weekly_fact / 子层 pens）、三道门、终1/终2 取点、
     hits 口径与条数、全部阈值、_resonance_score / _repl_component、前端。

v7.93z6 变更摘要（2026-11-11 用户裁定 REQ-028，删桥；配对口径回到 z4）：
  ① 删桥：_repl_virtual_child 整函数删除；build_replication_groups 内虚拟节点入桶段与
     去重键 (code, up, t2pos, anchor_pos) 删除；配对主循环的 synthetic 跳过删除；
     members 的 synthetic / src_pos 两个 additive 键删除（不留「只写不读」）。
  ② 理由（结构缺陷）：虚拟子起点由 _nest_chain 在父链 (v1, t2pos) 窗口内选出，配对层又用
     同一窗口验证 → 判据 4 在该路径上恒真，桥实际只剩「内层 nest_inner.state=='ok'」一道门。
     实证反例 sz.000818：nest=null、src_pos 指回自身，仍被判 father/child=1/score 50→75。
  ③ 保留：v1_hetero 继续不生效（z5 已删门，实测对真实链配对零影响）；nest / nest_inner
     字段与内层取点逻辑全部保留（sz.000825 的 nest.ok=true 不因删桥消失）。
  ④ 回退预期（REQ-027 A/B 全量实测 A 侧）：groups 85→36、copy_groups 75→23、
     multi_no_copy_groups 10→13、edges 90→24、son_edges_real 24 不变、synthetic_sons 66→0、
     groups_with_syn 65→0、score_changed 53 条回退。
  ⑤ 不动：外层池、_nest_chain 与内层三道门、hits 口径、全部阈值、评分公式与排序键、前端契约。

v7.93z5 变更摘要（2026-11-11 用户裁定 REQ-027，~~只改配对入口~~ **②④ 已由 v7.93z6 撤销**）：
  【存档】本轮 ②「加桥」与 ④「虚拟节点」已于 v7.93z6（REQ-028）整体删除，仅 ①③ 仍生效。
  ① 删门：build_replication_groups 内 v1_hetero 排除门（REQ-020 自造判据）整段删除；
     apply_two_level_selection 里 repl_v1_hetero_children 的写入一并删除（不留「只写不读」）。
     v1_hetero / v1_dual / v1_check 退化为纯披露字段，不再参与任何判定。
  ② 加桥：新增 _repl_virtual_child —— 父链上内层 nest_inner.state=='ok' 的子链，以虚拟节点
     身份并入同一 (code, up, t2pos) 桶参与配对。坐标全取内层成品值：
     pos=anchor_pos、v1=anchor_pos-T1、T1/T2/dev/end1_* 取内层、end2_price 继承父链。
  ③ 父子链成立只有四条：父链成立 + 子链成立(内层 ok) + 同一终2(同 t2pos) + 子起点落在父链
     (v1, t2pos) 开区间（极值点由 _nest_chain 锚点取点规则天然保证）。不要求父层 nest.ok、
     不比较 T1 大小、不做任何跨层 dev 约束。
  ④ 虚拟节点：不写 hits、不进 resonance、只作子不递归；去重键 (code, up, t2pos, anchor_pos)；
     多父取最内层父（沿用既有逻辑）；作为复制组成员正常列出，members 新增 additive
     synthetic=true / src_pos 标注其为内层派生。
  ⑤ 不动：外层池、_nest_chain 与内层三道门、hits 口径、全部阈值、评分公式与排序键、前端契约。
     验收：hits / nest / nest_inner / rejected / observed / errors / term1_gate_stats /
     resonance 结构面全零变化（pc_* 与评分六项按影响面白名单允许变化）。

v7.93z4 变更摘要（2026-11-11 用户裁定 REQ-026，只修 endpoint_rules 记账 bug + 终1 池回退日线段）：
  ① 主修在 private_ext/endpoint_rules.py：seg_points 重锚分支回扫上一段时，起点原来用
     prev['j']（合并元素里先出现的那一笔，价格不是段极值），改为 prev_end = prev.get('endpoint_j')
     or prev['j']。原写法会让 _scan 的「段起点极值校验」误触 start_invalid，把已成立的端点整段
     丢掉（sz.000825：prev.j=270 价 10.84 / endpoint_j=274 价 13.40 → 误判起点失效 → 2.86 丢失）。
     只改这一处；判定规则、阈值、字段、返回结构全部不变。
  ② 外层/子层终1 池回退到日线段端点（seg_points_daily），与 v7.93z2 同池、只差上面这一处修复；
     新增开关 SEG1_POOL（"seg_daily" 默认 / "pens" 可切回 v7.93z3 笔端点池），笔池代码保留不删。
  ③ 不动：形态优先与三道门（REQ-024）、终2 bar400、段A、rule0、阶段二、C 链、nest 内层取点、
     评分与排序键、复制组判据、任何阈值、前端契约、取数与缓存。

v7.93z3 变更摘要（2026-11-11 用户裁定 REQ-025，外层终1 池改笔端点池；只换池，形态优先与阈值不动）：
  理由：sz.000825 的终1 真身是 2.86 / 2024-09-18（合法笔端点），但段级分型缺右侧确认笔
  （classify(level='seg') reason=包含关系未完成（分型待定）），从未进日线段端点池；池内只剩
  3.77 / 2025-09-23（次低段端点），running 必然失败。问题在池，不在点。
  ① 外层终1 候选池：origin_pool.seg_points_daily -> 笔端点池 struct_points(rows)（= 区间套内层同池）；
     过滤口径不变：同向（跌链 L / 涨链 H）∩ 窗口 (起点 bar, 终2 bar) 开区间。
  ② 形态优先（REQ-024）原样：池内同向价格极值（跌链最低 l / 涨链最高 h，同价取 bar 最早，EPS=0.0）
     -> 只判这一点 running -> T1>=NEST_MIN_BARS(60) -> dev<=DEV_TOL_AUDIT(5，含 5)；
     破门即终1="无"、整链不成立、不换点。seg1_reason / seg1_extreme_bar / term1_gate_stats 语义不变。
  ③ 子层终1 校验（_seg_end1_cands）同池换到笔端点，避免父子跨池比较虚增 v1_hetero；
     其「门槛先筛、幸存者取最早」的校验口径不变（v7.93x 起只服务 v1_check，不重选父层终1）。
  ④ 档名 nm："段端点池" -> "笔端点池"；term1_is_seg / seg_ok 披露仍按日线段端点（语义固定）。
  ⑤ 不动：终2 bar400、段A「不破起点」、rule0、阶段二、C 链、nest 内层取点、评分公式与排序键、
     复制组判据、任何阈值（EPS=0.0 / NEST_MIN_BARS=60 / DEV_TOL_AUDIT=5）、前端契约、取数与缓存。
     origin_pool.seg_points_daily / _seg_daily_of 保留；_seg_weekly_pool 已于 v7.96g 删除。

v7.93z2 变更摘要（2026-11-11 用户裁定 REQ-024，外层终1 改「形态优先、门槛不换点」；只动选点逻辑）：
  与区间套内层（v7.93y）同一把尺子，撤销外层「先过三道门再在幸存者里取 bar 最早」的做法。
  ① 顺序反转（run() 内 seg_end1）：候选池不变（日线段端点 ∩ 同向 ∩ 窗口 (起点bar, 终2bar)
     开区间）→ 先在池内取同向价格极值（跌链最低 l / 涨链最高 h，同价取 bar 最早，EPS=0.0）
     → 再对这**一个点**依次判 running → T1>=NEST_MIN_BARS(60) → dev<=DEV_TOL_AUDIT(5，含 5)。
  ② 失败语义：破任何一道门 -> 终1="无" -> 该链不成立；不再退到下一个幸存者、不再换点。
     极值只在池内取，不是全 bar 极值（池外更低/更高的 bar 不构成候选）。
  ③ 拒因分门披露：新增 seg1_reason（ok / no_t2 / empty_pool / running / T1<60 / dev>5）与
     seg1_extreme_bar（additive，逐链）；结果层新增 term1_gate_stats（按门计数，additive）。
     empty_pool 专指窗口内无同向日线段端点，与「有极值但破门」分开。
  ④ 顺带修正 seg_end1 尾部过期行尾注释（「占位；最终点由两级选择决定」已不符 v7.93x 之后行为）。
  不动：候选池与窗口、终2 bar400、段A「不破起点」、rule0、阶段二、C 链、nest 内层取点、
        评分公式与排序键、复制组判据、任何阈值、前端契约、缓存与取数路径。

v7.93z1 变更摘要（2026-11-11 用户裁定 REQ-023，只动 _prime_snapshot 单日缺口降级分支）：
  ① 单日缺口（|G|==1）走腾讯实时报价时，若返回日期 != want（典型场景：盘中或跨日跑批，
     报价日期恒为当日），原实现直接丢弃该票、整批 cov=0；现改为把该票转入 REQ-012 已有的
     多日历史路径（kline/kline 区间日线 + _snap_rows_for 的「日集合完全相等」判据）补这一根。
     即「实时报价不可用时降级到历史」，而不是「实时报价不可用就空转」。
  ② 仅日期不符触发降级；时间戳 < 15:00:30（未收盘）、三证不全（价<=0/low>high/vol<=0）
     仍按原样拒收，不降级（避免把盘中半根 bar 从历史路径写进缓存）。
  ③ 阈值与语义全部原值：SNAP_GAP_MAX_DAYS=10 / SNAP_GAP_LIMIT=12 / SNAP_GAP_WORKERS=8 /
     SNAP_GAP_BUDGET_SEC=40s / SNAP_BUDGET_SEC=15s / SNAP_MAX_FAIL=2 / SNAP_CLOSE_AFTER。
     降级票并入同一 multi 队列，共用 40s 预算；仍按 chunk(<=8 票) 回调一次心跳。
  ④ 新增 stats 键 rt_mismatch（仅计数披露，不影响判定）；gap_ok / gap_miss / gap_budget /
     gap_fail / gap_abort 语义不变。不改选股口径、评分、前端契约。

v7.93z 变更摘要（2026-11-11 用户裁定 REQ-022，外层终1 池改日线段端点；只换池，窗口与三道门不动）：
  ① 外层终1 首遍占位（run() 内 seg_end1）：候选池由 P3 周线段端点（_seg_weekly_of /
     origin_pool.seg_points_weekly）换成日线段端点（_seg_daily_of / origin_pool.seg_points_daily），
     即 v7.93k 那次换池的反向还原。
  ② 子层终1 校验（apply_two_level_selection -> _seg_end1_cands）：src_pool 同步换到日线段端点，
     直接复用现行 _seg_disclosure(rows) 已记忆化的 daily 集合，不新增记忆化函数、
     不复活 REQ-017 已删除的 _seg_daily_pool / pool="daily" 回落分支。
     理由：v7.93x 规定子层沿用「原口径」，若只换父层会变成跨池比较，虚增 v1_hetero。
  ③ 不动：窗口 (起点 bar, 终2 bar) 开区间 / running 门(EPS=0.0) / T1>=60 / dev<=5(含 5) /
     gap 门现状 / 段A / 终2 bar400 / 起点池 pool_weekly_fact / 撑两层与单层兜底 / 同质判据 5 /
     命中集合与 nest / nest_inner / 评分公式与排序键 / 任何阈值 / 前端契约。
  ④ 失败语义：日线段端点池窗口内为空 -> 终1="无" -> 整链 reject；不回落周线段池、不回落笔端点池。
  _seg_weekly_pool / _seg_weekly_of 已于 v7.96g 删除（此前已停止调用）。

v7.93y 变更摘要（2026-11-11 用户裁定 REQ-021，子层终1「形态优先」；只动 _nest_chain 内层取点顺序）：
  规则依据：形态优先——终1 由形态（窗口内那个结构极值点）先定下来，running / T1>=60 / dev<=5
  只做事后判成立，不参与选点；极值点过不了门即该子层链不成立，不退回次优点。
  外层终1 与子层终1 用同一条「形态优先、门槛不换点」逻辑（外层见 REQ-020 定稿不复选）。
  ① 顺序反转：由「先 running / T1 / dev 过滤候选 → 再在幸存者里取极值」改为
     「先在窗口内取同向价格极值（跌链最低 l / 涨链最高 h，同价取 bar 最早，EPS=0.0）
      → 再对这一个点依次判 running → T1>=NEST_MIN_BARS(60) → dev<=DEV_TOL_AUDIT(5)」。
  ② 拒因语义：inner_reason 由 ok / empty_pool 扩展为 ok / running / T1<60 / dev>5 / empty_pool；
     empty_pool 收窄为唯一含义「窗口 (子层起点 bar, 终2 bar) 内无同向笔端点」
     （原含「候选全被门挡掉」）；按 running → T1 → dev 顺序取第一道失败门；
     no_anchor 语义不变（锚点在 (终2pos, 终1pos) 内无候选，整段 nest 不出）。
  ③ inner_cands 语义改为「窗口内同向笔端点数」（原为过门候选数），只增不减；
     新增 additive 披露 inner_extreme_bar / inner_extreme_date / inner_extreme_price /
     inner_gate{running,t1,dev}。T1 / end1_date / end1_price / dev_inner / inner_ok / inner_state /
     inner_tie / src_pool("pens") 字段名与语义不变，取值来源改为极值点。
  ④ 阈值全部原值（EPS=0.0 / NEST_MIN_BARS=60 / DEV_TOL_AUDIT=5 含 5）；不换池、不回落、不做撑两层。
     内层不再引用 AUDIT_DEV_GATE / AUDIT_GAP_GATE 开关（当前 True / False，与三道门等价）。
  不动：外层终1（P3 周线段端点池 + 撑两层）、终2、rule0、阶段二、C 链、评分公式与排序、
        复制组判据、前端契约、manifest。
  实测：sh.600054 子层终1 由 ok/bar2853(14.97) 改为 reject/dev>5（窗口极值 bar3606/2020-02-04/7.08）。

v7.93x 变更摘要（2026-11-11 用户裁定 REQ-020，父层终1 定稿不复选；只动两级校验与复制组配对门）：
  ① 父层终1 一旦定下即既成事实：apply_two_level_selection 由「重选终1」降级为
     **纯校验 + 标注**，不再改写 payload["v1"] / T1 / delta / dev / end1_date / end1_price /
     seg_dist / seg_ok / term1_is_seg（原「撑两层取最早」「单层池内极值兜底」两条改 v1 分支
     及其兜底段一并删除）。
  ② 子层仍按原口径推出一个「子层终1」（alive 取 max / 候选内价格极值），仅用于校验：
     与父层终1 比 T1，dev_pm1(T1_parent, T1_child) <= DEV_TOL_AUDIT(5) 判同质。
     同质 → 标注双值 v1_dual="父（子）"；不同质 → payload["v1_hetero"]=True 并记
     repl_v1_hetero_children（该子层链起点 pos 列表），build_replication_groups 配对时跳过，
     结果即父层子层不共振。
  ③ 新增字段全部 additive：v1_parent / v1_child / v1_child_dev / v1_same / v1_dual / v1_dual_bar /
     v1_check{state,reason} / v1_hetero / repl_v1_hetero_children。
     reason 三态：v1_same（同质）/ v1_hetero（不同质）/ empty_pool（无子层候选）。
     layer 语义不变（"双层"=能撑两级 / "单层"=撑不起）。
  ④ 后因不改前果：任何路径都不再借子层结果回写父层选点。
  不动：_seg_end1_cands 候选池与三道门、rule0、终2、nest/nest_inner、评分公式与排序键、
        任何阈值、pens 池、阶段二分析逻辑、阶段一取数。
  _seg_disclosure 仍被 _seg_end1_cands（见 L4319）调用，必须保留；_recalc_seg_disclosure 已无调用点（v7.96g 删除）。

v7.93w 变更摘要（2026-11-11 用户裁定 REQ-018，只动代码前缀白名单，选股口径零改动）：
  _A_SHARE_SH 补 "689"：689 为科创板 CDR 号段（当日唯一在市 sh.689009 九号公司类），
  原白名单 ("600","601","603","605","688") 会把该票在自选池文本解析阶段判 invalid 静默丢弃。
  同批以 query_all_stock(2026-11-10) ∪ query_stock_basic() 全量举证（9036 条）复核沪深全部号段：
  sz 侧无需新增（303 及以上在清单中无任何记录，不凭空添加），其余号段为指数/债券/基金。
  不动：选股判据、阈值、dev/T1/running 门、阶段一/二逻辑、区间套内层取点、前端契约。

v7.93v 变更摘要（2026-11-11 用户裁定 REQ-017，只动区间套内层取点，外层与阶段二零改动）：
  区间套子层（子层起点 → 子层终1 → 父层终2）定稿口径落地：
  ① 子层起点：笔端点全集（pens），窗口 (终2pos, 终1pos) 严格开区间，跌链取最高 H / 涨链取最低 L，
     同价取 bar 最早，零门槛；无候选 = no_anchor，不换点、不回落（本项沿用原实现）。
  ② 子层终1：与父层终1 同一套标准——窗口 (子层起点 bar, 终2 bar) 开区间；三道门
     running(EPS=0) / T1>=NEST_MIN_BARS(60) / dev<=DEV_TOL_AUDIT(5)（**含 5**）；
     比较键同向价格极值（跌链最低 l / 涨链最高 h）；**同价取 bar 最早**（撤销 tie_price 拒）；
     池内挑一个。
  ③ 唯一差别：不做撑两层（不调用 alive / gate_set / pool_pos）。
  ④ 池唯一 = 笔端点：撤掉 P3 周线段端点池与日线段端点池回落；_seg_daily_pool 及
     _seg_end1_cands 的 pool="daily" 分支一并删除，不留死代码。_seg_end1_cands 只服务外层终1。
  ⑤ src_pool 保留字段、值恒为 "pens"（旧 JSON 的 weekly / daily 为历史口径，仍可载入）；
     nest / nest_inner 新增 T2（子层起点→终2，additive）。
  不动：外层终1（仍 P3 周线段端点池、仍做撑两层）/ 终2 / 阶段二 / C链 / 评分与排序 /
        任何阈值 / NEST_BASE 与 common_start 备用分支。

v7.93u 变更摘要（2026-11-10 用户裁定 REQ-014，只动区间套内层终1，选股口径零改动）：
  区间套内层终1（_nest_chain 的 inner 段）改为方案 D：**周线池优先，空池才回落日线段池**。
  ① 先走现行周线池（_seg_weekly_pool + _seg_end1_cands；_seg_weekly_pool 已于 v7.96g 删除，本段为历史记录），running / T1>=60 / dev<=5 与比较键不动）；
  ② **仅当**周线池返回空列表（empty_pool）时，改用日线段池（origin_pool.seg_points_daily）
     再取一次，同一套门、同一比较键、同一取点逻辑。
  ③ **tie_price 不回落**：池非空、只是比较键打平，换池取点等于绕开「宁可拒也不猜」，
     会静默换点。当前实测两池 tie_price 均为 0（两种实现结果等价），但实现按保守定义写死，
     防止将来出现 tie_price 时无告警换池。
  ④ 内层链结果新增披露字段 src_pool（weekly / daily / null=两池皆空或无锚点），
     贯通到 nest_inner 输出；本轮前端不展示，缺失即视为未知（老结果兼容）。
  ⑤ 外层终1（seg_end1 首遍 / apply_two_level_selection）**一律不回落**：实测外层换日线段池
     会让 399 条命中链中 92 条（23.1%）候选归零、整链消失，故 _seg_end1_cands 的 pool 参数
     默认 weekly，外层两个调用点不传该参数。
  不动：外层起点池 / 终1 候选池 / 终2 / 段A / 撑两级 / 单层兜底 / 排序键 / 复制组判据 /
        inner_ok 记账与全部消费者 / 任何阈值 / 前端契约。
  依据：work/nest_pool_impact/report.md 第 8 节（99 条链底册：D ok 23、B 10、C 16、B∩C 3）。

v7.93t 变更摘要（2026-11-10 用户裁定 REQ-013，只动代码前缀白名单，选股口径零改动）：
  _A_SHARE_SZ 补 "302"：302 为创业板 2025-02 启用的新号段（sz.302132 由 sz.300114 变更而来），
  原白名单 ("000","001","002","003","300","301") 会把 302 段票在自选池文本解析阶段判 invalid。
  同批 market_scope._BOARD_RULES 的 cyb 规则补 302，并重生成创业板板块快照
  （data/universe/2026-11-10_cyb.json，total=1374；旧 4 个 1372 快照归档至 _archive_302fix_20261110/）。
  不动：选股判据、阈值、dev/T1/running 门、阶段一/二逻辑、manifest 字段、前端契约。

v7.93s 变更摘要（2026-11-10 独立审查（外部会话）结论：需修复后合入、无阻断；只修审查项）：
  ① 心跳与看门狗敞口：多日预取心跳由「每 64 票」改为「每 chunk（<=8 票）」回调一次，
     小池同样至少一次；SNAP_GAP_BUDGET_SEC 60s → 40s，与 60s 看门狗留余量；
     对应注释改为如实描述粒度与最坏无心跳窗口，不再声称「不会触发看门狗」。
  ② 多日路径补成交量校验：区间日线一并取 volume(_b[5])，逐根要求 vol>0，与单日路径同口径；
     0 量平盘 bar 在预取阶段即拒收，不再只依赖「腾讯停牌日不返回 bar」这一外部假设。
  ③ 预算截断的票单独计 gap_budget，不再混入 gap_fail / 不推进 consecutive，避免误推 gap_abort。
  ④ _cache_src_segment 的 prev_last 对 legacy list 缓存兜底取 old_rows[-1]["d"]，
     避免把整段历史误标成本次来源。
  ⑤ skip 路径 manifest entry 补齐 snap_days=[]，与全量更新路径键结构一致。
  不动：选股口径、阈值、dev/T1/running 判据、阶段二硬校验、manifest 既有字段语义。

v7.93r 变更摘要（2026-11-10 用户裁定 REQ-012，只动阶段一取数缓存；选股口径零改动）：
  ① 快照预取从「只能补 1 个交易日」扩展为「覆盖缓存末日..目标日的多日缺口」：
     缺口 1 日仍走原 40 只/批 qt.gtimg.cn 报价路径；2..SNAP_GAP_MAX_DAYS(10) 日走逐票
     kline/kline 区间日线（8 并发；预算与心跳粒度见 v7.93s）；超过上限不预取，回落单票 fetch。
  ② fetch 命中判据由「快照日 == 次一交易日」改为「快照日集合 == (last_date,end] 交易日集合」
     （_snap_rows_for：集合完全相等 + 逐根 h>0/l>0/l<=h；vol>0 在预取侧校验），
     缺日/多日/0 值 bar 一律回落单票 fetch。
  ③ 数据来源标记：缓存 payload 末尾新增 src_segments（from/to/src/at，最多 12 段，
     src ∈ {snap,incremental,full,tencent}），用于事后追查「某根 bar 来自哪个源、哪天写入」；
     manifest entries 仅新增 snap_days 披露键。两者均为纯新增键，不破坏既有消费者。
  不动：选股口径、阈值、dev/T1/running 判据、阶段二硬校验、manifest 既有字段语义。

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

v7.93p 变更摘要（2026-11-10 用户裁定 REQ-010，只动更新门控，选股口径零改动）：
  ① scan_stream 的「整段跳过更新」门控（原 L2943 `if not offline and covered:`）改为
     `if not offline:`：要不要重取行情一律由 _skip_index 自身判据决定（索引可读 / asof 一致 /
     universe 指纹一致 / entries 齐全 / covered_trading_day >= 最近已收盘交易日）；
     索引缺失、损坏、字段不全、任意异常均返回 None → 照旧走全量更新。
  ② covered 退回原职责：只用于 asof 与 want_end 的相对关系判断（_pool_all_up_to_date 的
     登录优化、snapshot prime 守卫 `elif not covered`），不再门控更新阶段。
     原缺陷：15:00 前 / 周末 asof > want_end 使 covered 恒 False，把 _skip_index 整条挡死，
     导致每个任务都重新进入阶段一（用户现场症状：一直在重复更新行情）。
  不动：_skip_index 判据本体、_last_closed_trading_day、_write_update_index、_universe_hash、
        covered 的赋值与另两处消费者、阶段一/二其余分支、前端契约、任何选股阈值。

v7.93q 变更摘要（2026-11-10 用户裁定 REQ-011，复核三条一起改；选股口径零改动）：
  ① skip 命中后的「失败票当日不自愈」改为失败子集精准补拉（只动 scan_stream 的 skip 分支）：
     从索引重建的 manifest 里筛出 verdict=="failed" 的票，最多 RETRY_FAILED_MAX 只，逐票走一次
     与全量更新完全同款的取数（必要时显式 _bs_login → FETCH_TIMEOUT → fetch(asof) →
     _classify_update(want_end)）；成功则 verdict/last_date/path 回填、reason="retry_ok"，
     当轮退出失败集；仍失败保留 failed 并把原因写成 "retry_failed: ..."，如实进 errors。
     补拉只作用于 failed 子集，不遍历 uniq；每票发 _update_progress 心跳（<60s 看门狗阈值）。
     failed_n 取补拉后的计数；covered_trading_day 仍写 want_end（skip 命中已保证
     idx.asof == want_end，覆盖日不因补拉改变）；无失败票时不登录、不补拉、不重写索引，
     行为与 v7.93p 完全一致。
     （已排除「failed_n>0 就让 _skip_index 返 None」：只要有永久性更新失败票，跳过就会
     永久失效、每轮全量重取，直接废掉 REQ-010。注：现场 4 条 bars<125 实为阶段二
     DATA_MIN_BARS 报错、update_failed_n=0，不在补拉范围。）
  ② 前端 screen-result.html 跳过更新文案改用 covered_trading_day：「已是最新收盘日（{日期}），
     跳过更新」；字段缺失时降级为「已是最新收盘日，跳过更新」。纯文案，接口契约不变。
  ③ 本 docstring 的 v7.93p ② 不再写行号（原 L2862 / L3003 已随版本位移），只保留函数名与
     条件表达式，避免下次再过期。
  不动：_skip_index 判据本体、_last_closed_trading_day、_write_update_index 的写盘格式、
        _universe_hash、covered 的赋值与两处消费者、阶段二选股/共振/排序/阈值、前端接口字段。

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

[术语提示 2026-11-10] 以下各版本摘要中的「子层点 / 子层起点」现统一称「区间套起点（锚点）」，
  即 _nest_chain 的 anchor；摘要正文属留档，未逐句改写。见 docs/口径_终1选点_外层与区间套内层_20261110.md。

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
import dataclasses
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
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple, Set

# --- 增量状态机快照定义见「增量状态机：Chain-Snapshot」(唯一 dataclass 实现) ---

from p21_engine.chan_bi_fml import build_bi_fml

import endpoint_rules
import origin_pool
import v793_rules

# 施工单 20261208（P2）：数据源统一接口共享函数（腾讯区间日线）。
# 纯标准库协目录模块，与 origin_pool 同级硬导入。
import bar_source
# 单票 baostock 串行增量前的腾讯区间缺口补齐（缺省开）：
# 缺口补齐是 10s 超时的单票 HTTP，不必为它排队 baostock 串行会话；失败自动落回原路径。
TENCENT_GAP_FILL = os.environ.get("CHANLUN_TENCENT_GAP_FILL", "1").strip() != "0"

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
#
# v7.94c（REQ-F，2026-11-12 用户裁定）：本文件逻辑不变，只随 endpoint_rules.py 端点修复
#   升版本号——周线段端点识别由「整段跳 + 仅全局极值收口」改为「逐段推进 + 无条件取
#   seq[0] 笔端点」，日/周线段端点集合均扩大（000930 周线 seg_legal 6→17）。
#   门控层（dev≤5 / T1≥60 / empty_pool / start_hold）一律不动。
# v7.94h（2026-11-13 用户重申口径）：rule0 起点槽对段级来源（seg_weekly / fact_*）
#   一律免笔级分型复核，只保留「价格与端点 bar 不同源」硬拒因。修正 v7.94a 豁免白名单
#   漏 C3 的问题（事实点落在 data 头部时被误拦，如 001298 的 56.00 / 2022-11-03）。
#   起点池、终1/终2 取点、三道门、dev/T1/T2 全部不动。
# v7.94i（2026-11-13）：更新行情改「按票跳过」（只动取数层，选股口径零改动）。
#   旧逻辑四道门全有或全无（asof / universe_hash / entries 覆盖全集 / 覆盖日），
#   池子一变就整池重抓（1374 只 ≈ 27 分钟）。现改为按票判定：
#   fresh / hold 且缓存文件存在 -> 复用；新票 / failed / 缓存缺失 -> 只抓这些。
#   保留 asof==want_end 与覆盖日两道硬门；failed 票沿用 RETRY_FAILED_MAX 上限。
# v7.94j（2026-11-14）：取数层优化，选股口径零改动。
#   诊断：path="full" 走 _full_refetch -> _query_rows -> baostock，会话是进程级唯一单例
#   （chanlun_visual.baostock_gate 的 io() 串行租约，协议非线程安全），因此**禁止**对
#   baostock 调用开线程；全量重建只能串行。可并发的只有腾讯纯 HTTP 路径。
#   改动：把 REQ-012 的多日 HTTP 补数路径覆盖面从 10 个交易日扩到 GAP_CAL_MAX_SPAN
#   （400 自然日，实际约 280 个交易日），并将 kline 条数上限按缺口动态取
#   max(SNAP_GAP_LIMIT, 缺口天数+2)（腾讯实测上限约 2000，缺口远小于该值）。
#   日集合完全相等 + 逐根 h/l/vol 校验仍是最终判据，校验不过仍回落原串行 baostock；
#   full 依赖 baostock，故不并发、不改端点/阈值/起点池/评分。
# v7.94k（2026-11-14）：复用判据补齐，仍属取数层，选股口径零改动。
#   ① _skip_plan：索引 entries 未登记的票，回退读缓存文件头 last_date，>= want_end 即复用。
#      原逻辑只认索引，换板块跑（索引只记上一轮池子）会把整批票当新票重抓。
#   ② 去掉 covered=False 时跳过 snapshot prime 的 G7 分支：want_end 已归一到最近收盘日，
#      其 bar 已落盘，历史缺口可正常预取；盘中当日半根由单日路径的日期/时间戳校验拦截。
# v7.94l（2026-11-14 用户裁定）：REQ-021 子层形态优先回退为遍历。
#   区间套内层（_nest_chain 取子层终1）由「窗口极值先定、三道门只判成立、破门整条子链
#   reject」改为与父层 seg_end1 同一套：遍历候选、逐个过 running / T1>=60 / dev<=5，
#   破门换下一个候选，过门者中取 pos 最大（pos = 末根 − bar，即 bar 最早）的那一个。
#   两份逻辑抽成模块级 _scan_end1 共用，不再各写一份。
#   候选池仍唯一 = 笔端点 pens；窗口极值（inner_extreme_* / inner_tie）降级为纯披露；
#   hits 出链条件、配对层、build_replication_groups、全部阈值均不动。
# v7.94m（2026-11-14 用户裁定）：池预计算 Bundle，纯性能，选股口径零变化。
#   诊断（cProfile，10 票）：seg_points_weekly 每票被算 3 次（origin_pool 起点池 +
#   _seg_weekly_of（已于 v7.96g 删除）的 H/L 两份），seg_points_daily 每票 4 次；周段端点内部要跑
#   「日→周合成 + 周线笔 + 周极值全表映射」三件重活，重复代价最大（占 51%）。
#   改动：origin_pool.build_bundle 一次算齐日段/周段/事实点/笔端点，P1 起点池、
#   P1 终1 池、P2 子起点池、区间套锚点池全部改读这一份；origin_pool() 加 bundle= 复用入口。
#   实测：284ms -> 87.6ms 每票（3.2x），60 只票 hits 结构指纹零差异（含 nest/nest_inner/cchain）。
#   方案 2（分块落盘，同日复用）：data/pool_cache/<want_end>/chunk_NN.json，16 块；
#   阶段二前整批加载，逐票验 last + bundle_version + pool_version 三道，循环后统一回写。
#   实测 909 只：v7.94l 116.7s -> 首次 92.6s（含 7.9MB 回写）-> 命中 36.9s（3.16x）；
#   hits 140 / rejected 6 / errors 0 / pc_role 24-4-35-77 / groups 38 三次全等。
#   保留策略：POOL_CACHE_KEEP=3（只留最近 3 个交易日目录，当前 want_end 受保护），
#   在 flush_pool_cache 写回前清理，避免每日 35MB 无限堆积。
#   不动：任何阈值、取点规则、终点池语义、hits 口径、评分与排序、取数与缓存。
# v7.94o（REQ-034，2026-11-14 用户裁定）：修复「整段跳过」分支的清单重建。
#   v7.94k 让缓存文件头兜底复用的票不进索引 entries，todo 归零后整段跳过；此时 manifest
#   仍只用索引 entries 重建，未登记票的 last_date 写成空串，阶段二硬校验逐票报
#   manifest_mismatch（现场：自选池 300 只，errors=296、hits=0；同版本板块轮正常）。
#   改动：整段跳过分支改用 _skip_plan 的 reuse 并入 entries——只补索引缺失的票，已有登记
#   的字段不覆盖；合并前两层浅拷贝，不就地改 skip_plan["idx"]（partial 分支仍读原值）。
#   与「按票跳过」分支同口径（path=index_reuse 那条）。取数与选股口径零改动。
ENGINE_VERSION = "v7.97t"   # ★v7.97t（2027-01-02）：BSP 第三层（走势级）/线段级中枢改为消费
                            #   5.7 原始 K 边界+补尾+前缀补段后的最终走势对象（与 trends 同源，
                            #   counts.segseg==len(trends)，消除两套走势口径）；POOL_CACHE_VERSION
                            #   升 bundle34，结构缓存同步失效。数字层与 FML 不动。
                            # ★v7.97s（2027-01-02）：结构层原生 chan.py 升级交易师 73e 口径
                            #   （chanpy-73e）：笔层真实 K 线优先（首笔极值/首笔边界/短破笔/
                            #   0.5% raw 精修/端点同步）、线段层修正笔重跑+5.5 防吞噬、走势层修正
                            #   线段重跑+5.5/5.6/5.7 原始 K 边界+补尾+前缀补段（新增 trends 字段）；
                            #   POOL_CACHE_VERSION 升 bundle33，结构缓存同步失效。数字层与 FML 不动。
                            # ★v7.97r（2026-12-29）：A链趋势判定改「中枢实际震荡区间 [vol_lo,vol_hi]」：
                            #   classify() 相邻中枢同向独立判定从 Z 段端点 dd/gg 改为 vol_lo/vol_hi
                            #   （中枢 span 内次级别元件端点极值，含 dd/gg 兜底；旧 dict 自动回退）；
                            #   603739 假阳性 A 链转盘整，300217 等真样本保留；POOL_CACHE_VERSION 升 bundle32。
                            # ★v7.97q（2026-12-29）：segseg 两层口径对齐交易师 70ad：
                            #   ① 缺口合并后补 9.5 整窗口极值重扫（300255/300263 周线、300278 日线）；
                            #   ② 早退门槛 len(segs)<4→<3（301213 周线 3 段可出 2 条 segseg）；
                            #   POOL_CACHE_VERSION 升 bundle31 使旧 segseg 池缓存整体失效重建。
                            # ★v7.97o（2026-12-27 用户拍板 A）：恢复 skip-first 口径：
                            #   段数>=4 首段作进入段(k=1)，仅3段从第1段起(k=0)；
                            #   形态门 _amorph / 中枢构建同步回 v7.97o，v7.97p 的8只A链名单作废。
                            # ★v7.97p（已撤回）：曾改为从第1段起扫(k=0)，与FML 95ag/96ak v7.97o错位。
                            # ★v7.97o（2026-12-27 用户裁定）：结构层 chan.py 同步选 A 口径：
                            #   新增 _vendor_chan/Common/canonical_zs.py 通用严格 Z 段中枢扫描；
                            #   chan_segseg 三级中枢(zs_by_level/chan_structure centers)改用它，
                            #   structure_kind 直接复用 chan_struct.classify 中心定理二；
                            #   BSPointList._inner_zs 改为按段内 bi_list 重算 canonical 中枢，
                            #   _inner_trend 去 _extended 回抽门，按定理二判趋势背驰/盘整背驰。
                            # ★v7.97n（2026-12-27 用户选 A，缠中说禅原文定理一/二）：
                            #   数字层中枢重写为 Z 走势段口径：A/C 同向为形成方向，ZD=max(d1,d2)、
                            #   ZG=min(g1,g2)；延伸当且仅当后续 Z 段区间[dn,gn] 与[ZD,ZG] 有重叠
                            #   (含边界)，GG/DD 只遍历 Z 段；终结于 gn<ZD 或 dn>ZG 的 Z 段。
                            #   classify 按中心定理二：相邻对后GG<前DD(下跌延续) / 后DD>前GG(上涨延续)
                            #   且全同向才判趋势；后ZG<前ZD且后GG>=前DD 等一律形成高级别中枢→盘整。
                            #   bs_points._trend_divergence_type 同步去掉 _extended 回抽门。
                            #   000963 47.36 笔级：4 中枢 C1..C4，C3/C4 形成高级别中枢 → 盘整；
                            #   600060 盘整、002864 42.88→17.80 盘整。
                            # ★v7.97m（2026-12-27 用户裁定）：数字层中枢延伸改「回抽确认」：
                            #   段端点留在 [dd,gg] 内并入；离开后反抽不回 dd/gg 即确认离开
                            #   （3卖/3买），离开段不计入 dd/gg；下一中枢从反抽段起扫。
                            #   _extended 回抽改按段端点判定，不看盘中K线极值。
                            #   000963 47.36 笔级首中枢 dd 33.30→38.00、gg 43.78，37.16 反抽未
                            #   触及 38.00 → 3中枢同向不重叠判趋势（原 4中枢重叠盘整）；
                            #   600060 20.56→31.30 仍判盘整（合并为1中枢），002864 42.88→17.80 回趋势。
                            # ★v7.97l（2026-12-27 用户裁定）：数字层首个中枢严格按缠论定义取
                            #   「最先出现的 zd/zg」——段数 >= 4 时首段作进入段，cen_strict 从
                            #   第 2 段起扫（3 段走势仍从第 1 段起）；000963 47.36 后首中枢由
                            #   [39.09,43.78] 改为 [39.09,40.49]，600060 20.56→31.30 首中枢
                            #   [21.74,23.10] 不变（dd 20.56→20.80），两者仍判盘整。
                            # ★v7.97k（2026-12-27 用户裁定）：结构层（chan.py）趋势/盘整同步改按
                            #   中枢**震荡区间 [dd,gg]**（不重叠不触及 + 无回抽扩展）：vendor
                            #   BSPointList._inner_trend（T1/T1P）、chan_segseg.chan_structure
                            #   structure_kind、bs_points._trend_divergence_type；结构分
                            #   SCORING_VERSION→structure.p18.chanpy-ddgg-classify。
                            # ★v7.97j（2026-12-27 用户裁定）：A链形态 classify 的「同向不重叠/中枢扩展」
                            #   改按中枢**震荡区间 [dd,gg]** 判（含边界触及即重叠→盘整），
                            #   不再只看 [zd,zg]。600060 20.56→31.30 笔级两中枢
                            #   [21.74,23.10]/[24.96,28.38] 的震荡区间 [20.56,28.38]/[24.17,31.30]
                            #   重叠（24.17≤28.38）→ 判盘整，A 单链拦截（B 父子链保留）。
                            # ★v7.97i（2026-12-20 用户裁定，同步交易师 68b）：笔切断判据由「粗算天差>1 且跳空>35%」
                            #   改为「非相邻交易日 + 跳空>35%」，相邻交易日形态白名单（周末/长假/调休）不切断；
                            #   600873 2011-04-08 48.16 恢复为笔端点，000981 2022-02-25 仍切断；
                            #   pens/seg/segseg/选股结果随之变化，bundle30 全量失效重建。
                            # ★v7.97h（2026-12-20 用户裁定 选项A）：走势层输入段同步交易师新 6.x：
                            #   chan_segseg.segseg_structure 对 FML 段先过 fix_seg_endpoints
                            #   （6.1c/6.1d 三轮 + 6.2c 合并 + 6.2d 首尾相接）再进走势层；
                            #   seg_level_points 收敛 rounds 6→3 对齐交易师「修轮<3」（600076 有差）；
                            #   40 只样本 37 只 segseg 端点点集变化，父层起点池/终1池与选股结果随之变化。
                            # ★v7.97g（2026-12-18 用户裁定 选项A）：A链形态门统一从走势级 segseg 起判，
                            #   不再按 start_label 选线段级（0 中枢才按 segseg→seg→bi 递降）。
                            #   688007 43.60→7.39 子链·D1·seg_lv：线段级 2 中枢判趋势被放行，
                            #   走势级仅 1 中枢 [14.45,31.30] → 盘整，A 链拦下（B 链保留）；
                            #   002864 42.88→17.80 走势级/线段级 0 中枢 → 降笔级 3 中枢仍判趋势。
                            # ★v7.97f（2026-12-18 用户裁定 A）：数字层中枢构造重写为 czsc/chan.py 严格口径——
                            #   cen_strict：顺序扫描、连续 3 段重叠成中枢（ZG=min(三段高), ZD=max(三段低)），
                            #   延伸只更新 gg/dd 与 last，ZD/ZG 由最早成中枢的前 3 段固定、不随延伸变化；
                            #   去掉滑窗 cen_shared、merge_centers 交集压缩、classify_segment 的 Z1/Z2 覆盖；
                            #   classify 回到严格中枢序列相邻对判定（同向不重叠 + 后一中枢震荡不回抽进前一中枢 zd/zg），
                            #   撤掉「存在一对即趋势」补丁。
                            #   002864 42.88→17.80 笔级 3 个严格中枢 [34.11,38.95]/[29.41,29.79]/[20.00,21.58] → 趋势（A 链 hit）；
                            #   76.66→17.80 盘整·中枢扩展；300482 26.29→13.67 盘整·中枢扩展 x2。
                            # ★v7.97e（2026-12-18 用户裁定）：数字层 classify 改「存在一对独立中枢即趋势」——
                            #   滑窗重叠的重复中枢（如 002864 42.88→17.80 笔级 7 条）不再要求相邻每对
                            #   都满足，只要存在一对同向、区间不重叠、震荡区间不触及、两中枢间无回抽
                            #   的独立中枢即判趋势；_extended 改开区间（剔除两中枢自身端点K线）。
                            #   002864 42.88→17.80 判趋势并出 A 链 hit（子链 D1·seg_lv）；
                            #   76.66→17.80 仍盘整·中枢扩展；300482 26.29→13.67 仍盘整。
                            # ★v7.97d（2026-12-18 用户裁定）：数字层形态判定补「中枢扩展」门——
                            #   chan_struct.classify 在两中枢不重叠/震荡不触及之外，再查两中枢之间
                            #   是否回抽进前一中枢（与结构层 p9 _trend_broken 同口径，笔级同查）。
                            #   002864 76.66→17.80 两中枢间最高 45.45 ≥ 前中枢下沿 34.61 → 盘整，
                            #   不再走 A 链趋势命中（改挂盘整披露，hit 仍由 B 链保留）。
                            # ★v7.97c（2026-12-17 用户裁定）：A 链形态门直接用数字层自带
                            #   chan_struct.classify_segment 的「类型/依据」（趋势/盘整 + 触及判定），
                            #   撤掉自设的 _merge_cens_ext + _judge_trend 门槛；688408 盘整对齐结构层。
                            # ★v7.97b（2026-12-14 用户裁定）：退回规则改为「该级别一个中枢都没有才退」
                            #   —— 有中枢（哪怕 1 个）即视为该级别结构已成型的盘整，不降级。
                            #   递降链 segseg → seg → bi：300617 74.00 走势级 0、线段级 0 →
                            #   笔级 2 中枢趋势（A 链恢复）；91.38 线段级 1 中枢 → 盘整（维持拒绝）。
                            # ★v7.97a（2026-12-14 用户裁定）：形态门「中枢不足退回段级」——
                            #   走势端点链按走势级判，走势级中枢<2 时退回线段级重判，
                            #   两级共振不再被空走势级一票否决（600859 79.19 走势级 0 中枢、
                            #   线段级 3 中枢趋势 → 判趋势）。仍不退回笔级（300617 保持盘整）。
                            # ★v7.96z（2026-12-14 用户裁定）：A 链形态门「按链起点级别各判各的」——
                            #   线段端点链用线段级中枢，走势端点链用走势级中枢（段之段，
                            #   新增 chan_struct.segseg_of），不再一刀切线段级、更不退回笔级。
                            # ★v7.96y（2026-12-14 用户裁定）：A 链形态门改按线段级中枢判——
                            #   300617 91.38→22.50 笔级能凑两个不重叠中枢、段级只有 1 个
                            #   （21.59~52.48），形态=盘整 → 不该进 A 链命中。
                            #   用户裁定后选股结果会变（原先靠笔级过门的 A 链命中消失）。
                            # ★v7.96x（2026-12-14 用户裁定）：背驰性质判据收敛为两条——
                            #   ① 趋势背驰 = 两个同级别中枢零重叠 + 同向排列（买点要求后一
                            #      中枢整体在前一中枢下方，卖点反之）；不再用两中枢之间的
                            #      K 线价格极值判「回抽」——那会把笔级反抽误当成线段级破坏
                            #      （600859 段级 2023-02 低 26.94→次日 27.85 就被误判）；
                            #   ② 1p 不再硬编码盘整背驰：3卖已确定中枢完结，600859 线段级
                            #      的 1p 同样是两个零重叠线段中枢 → 趋势背驰；
                            #   ③ 结构层缓存键改用「包版本+结构源码指纹」，改结构代码不再回放旧结论；
                            #   ④ A 链卡去掉终1（A 链只有终2，91.38-20.11-22.50 是 B 链）。
                            # ★v7.96w（2026-12-14）：背驰窗口修正 + A链卡去终1（已被 v7.96x 取代，仅留痕）。
                            # ★v7.96v（2026-12-14 用户裁定）：选股口径零改动，只做「结果复用」落库——
                            #   ① 结果层 screen_result：同 (want_end, window, 代码集, 引擎版本) 第二次起
                            #      直接读库不重算；落库门槛排除行情更新失败、结构分降级/未完成、跨收盘界；
                            #   ② 结构层结果缓存 analysis_result：analyze / 结构分 / 共振统一入表，
                            #      写库行补齐 kind/code/tf/asof 元数据（此前共振行落成匿名行、按码查不到）；
                            #   ③ K 线读取可切 data/kline.db 列存（CHANLUN_KLINE_BACKEND，默认 db，
                            #      落后于旧 JSON 时回退 JSON）。
                            # ★v7.96u（2026-12-12 用户裁定）：盘整链补只读形态披露——
                            #   achain.ok=False + 形态保留（前端可读「盘整背驰」），不误计、不改判据；
                            #   a_items（.get("ok")）排除盘整、R9（.get("seg_otype")!="趋势"）行为与 None 等价。
                            # ★v7.96t（2026-12-12 用户裁定）：A 链补「不破起点」硬门——
                            #   与 B 链同口径：(起点bar, 终2bar] 期间极值不得越起点 bar 极值
                            #   （跌链 max(h) <= 起点 h / 涨链 min(l) >= 起点 l）。B 链的门写在
                            #   v1<900000 分支内，A-only 的 v1=999999 天然跳过，故在 hit_a 判定后
                            #   单独补一次 start_hold_ok，判据、基准、含端点口径全部复用同一函数。
                            # ★v7.96s（2026-12-12 用户裁定）：A 链改走单链（父链）通道——
                            #   a_only 分流到 pc_role=single/start_level=primary，不再贴补偿链/orphan_son；
                            #   父链集合按 gate 判定改为单链语义；主池与 a_singles 按 (pos,v1,t2pos) 去重。
                            #   R9 段级校验由 analyze 预写 achain.seg_otype，build_resonance_points 只读字段。
                            # ★v7.96r（2026-12-11 用户裁决）：A 链并行命中——
                            #   起点价格刻度 tq 对 t2+1 角度 + 形态=趋势，成为独立命中路径（B 不中 A 中也出票）。
                            #   形态门前移到命中判定；bio 复用（pens 一票只算一次）；make_key 并入开关位。
                            #   关开关零新增字段、逐字节对拍等价；C 链不动；struct_cache/POOL_CACHE_VERSION 均不 bump。
                            #   ★v7.96q（2026-12-10 用户裁定）：跨日结构缓存（P2）上线——
                            # ★v7.96p（2026-12-09 用户裁定）：段基座由 chan.py CSegListChan
                            #   切换为 FML 交易师 17 号段构造（p21_engine.fml_segshadow），
                            #   seg_primary 与 segseg 同源切换；6.x 收敛 rounds 3→6。
                            #   影子对拍：799 只中位 +4 段，97.4% 端点超集；599 只不变量
                            #   非笔端点/同型/逆序/断点/空段均为 0，非极值仅首段 6 处（69 号已知限制）。
                            # ★v7.96o（2026-12-09 用户裁定）：线段端点同步 69 号口径——
                            #   endpoint_rules.seg_points 与 p21_engine.chan_segseg.seg_level_points
                            #   统一按 6.1c/6.1d 三轮收敛 + 6.2c 同向合并 + 6.2d 首尾相接，
                            #   端点取笔端点真极值（不再用原始 K 线 _extreme_in 搜极值）。
                            #   seg_primary / ER 端点值变化 → 池缓存与 ④/④b 结果缓存整体失效。
                            # ★v7.96n（2026-12-08 用户裁定，23 号验收单复核 PASS）：
                            #   ① 笔状态机切断修复：chan_bi_fml 遇长停牌（日期跨度>45 天）
                            #      重置状态机，pens() 默认传日期；修 000981 2015-08 复牌后
                            #      数百根不出笔的缺陷。2026-12-17 用户裁定删除严格跳空
                            #      （>35%）条件，避免 002578 2015-05-28 除权式下跳误切 45.80。
                            #   ② 笔端点严格交替收尾：同向连续端点合并取极值、伪顶/伪底丢弃。
                            #   ③ 父层终1 回归锚点池口径：segseg_daily 完全跳过 running
                            #      （skip_running=True，恢复 v7.95j）；半段 running 方案否决。
                            #   A/B：严格 1771 → 不 running 2254（onlyB=527/onlyA=54，err 115 两侧同）。
                            #   回退开关：CHANLUN_SEG1_STRICT_ANCHOR=1（仅终1 口径）。
                            # v7.96m（2026-12-07 用户裁定）：子链起点「极值优先+失败回退」——
                            #   父窗口 (终1,终2) 内 seg 端点按价格从极端到不极端依次试算，
                            #   取第一条成链者；原实现只试唯一极值点，极值不成链父链就退化为单链。
                            #   实证 300239：窗口最高 2020-09-10@9.85 试算失败，回退到次高
                            #   2022-09-08@9.39 成链（T1=343/T2=1019），父链由单链变父子共振。
                            #   默认开启，无开关；FML 95/96 需同步（待改）。
                            # 上一版 ★v7.96j（2026-12-05 施工单 22 / 用户裁定）：补三道结构门，规则库为准：
                            #   ①门1 恢复走势端点池 running 门（seg_end1 skip_running=False；
                            #     子层 _nest_chain v7.95m 的 skip_running=True 一并撤销）；
                            #   ②门2 终2 区间极值——(终1bar,终2bar] 涨链无更高/跌链无更低（等号允许，
                            #     基准=终2 bar 原始 h/l），拒因 term2_not_extreme；门3 start_hold 已有不动。
                            #   实证 300657：上市首日父链 T1=230/T2=2268 终1→终2 间全史最高 58.55，
                            #     H 跌链由门3 毙、L 涨链由门2 毙。FML 95/96 同步升 v7.96d。
                            # 上一版 ★v7.96i（2026-12-05 用户裁定）：子链起点池由 ER 段端点
                            #   （seg_daily src=="seg"）改为线段端点 seg_lv_daily
                            #   （bundle["seg_primary"]，4.45 口径，比父层走势低一级）。
                            #   依据 300075：父链窗口内 seg_daily 0 点导致 son 链为空，
                            #   该点 2025-02-26 @25.22 在 seg_lv_daily 中，
                            #   修复后派生 T1=324/T2=426 子链。门槛/终1/终2/评分/配对口径不变。
                            # 上一版 ★v7.96h（2026-12-04 review 收尾）：删孤立函数 pivots（v7.96g 删 _nest_chain 的 piv
                            #   形参后已无生产调用），判定零变化。同轮非引擎改动：启动服务.bat 补回 stop 子命令、
                            #   .gitignore 忽略 .serve.pid / *.bak-* / backup_*/。
                            # 上一版 ★v7.96g（2026-12-04）：死代码清理 + 重复逻辑合并 + 注释债，判定零变化
                            #   （门槛 / 终1 / 终2 / 分档 / 评分 / 配对 / 排序逐字节不变）。
                            # 上一版 ★v7.96f（2026-12-04 review 修复）：中枢豁免/running 门上下文与起点池解耦
                            #   （_zh_ctx 改回 ER 段端点 endpoint_rules.seg_points，起点池仍用 segseg_primary）；
                            #   回退采纳时 pool_all/obs_set 同步按 T2<RECENT_CHAIN_T2 过滤，避免 _all_chains/
                            #   seg1_stats/两级配对 gate_set 借到 T2>=400 的 secondary 长链。
                            # 上一版 ★v7.96e（2026-12-04 用户裁定）：起点池主来源改为 chan segseg 走势首尾两端点
                            #   （bundle["segseg_primary"]，src=="segseg_end"）+ 三事实点；
                            #   子层票级回退：本票 hits 为空时用 segseg_daily 的 tier=secondary 点
                            #   重扫一遍，只留 T2<RECENT_CHAIN_T2 的链（start_pool="secondary"）；
                            #   开关 CHANLUN_START_POOL_MODE（默认 chan_segseg / er 回旧口径）。
                            # 上一版 ★v7.96d（2026-12-04 用户裁定）：子层长链锚点池默认回退 seg_lv_daily
                            # 上一版 ★v7.95z（2026-12-03）：父层终1 池 primary 窗口内为空时回落 secondary（300075 恢复出链）
                            # 上一版 ★v7.95y（2026-12-03 用户裁定）：内层链只做展示，摘除共振记账/排序层/复制组派生（前端「子链」无条件渲染）
                            # 上一版 ★v7.95v（2026-12-03 用户裁定）：内层终1 去掉 seg_points_window 段重扫
                            #   与空池回落，改为直接用 seg_lv_daily 窗口过滤。
                            #   背景：seg_points_window 期望笔端点；v7.95m 把内层 pts 换成 seg_lv_daily
                            #   （chan.py 成品线段端点）后未同步拆除，窗口重扫粗化、漏掉可过门点。
                            #   案例 600470：内层终1 4867→4278，dev 7→1，内层链 reject→ok。
                            #   验收：511 票 hits 233→233 不变，term1_gate_stats/layer_summary 相同；
                            #   nest_inner reject→ok 40 条、ok 内终1 换点 9 条、共振 chain_count 变化 5 点。
                            # 上一版 ★v7.95u（2026-12-03 用户裁定，两开关默认开）：
                            #   ①方案 A：REPL_PAIR_BY_CHILD_POS 默认开——父子配对改用子链自身 pos
                            #     （father_pos 优先，回退 v1>s.pos>t2pos）；只重排归属/共振/展示，出链集合不变。
                            #   ②P2 长链终1 换池：SEG1_POOL_SON_LONG_SEGLV 默认开——长链 T2>=400 终1 池
                            #     seg_daily_confirm → seg_lv_daily（线段端点），hits 236→233（净减3，已裁接受）；
                            #     短链 T2<400 恒用 pens，零影响。
                            #   上一版 ★v7.95s（2026-12-02 用户裁定，默认关 CHANLUN_ORPHAN_SON=0）：
                            #   父链终1 不成立时，原起点用子链口径 + 独立终2 重跑，命中即输出。
                            #   只加标记 orphan_son，不写 pc_role/father_pos；补偿链不参与配对与同桶共振。
                            #   验收：000025 恢复 24/10/29@21.79 → 26/07/09@12.76 → 26/11/23@11.89，T1=411/T2=502。
                            # 上一版 ★v7.95r（2026-12-02 用户裁定）：【父层终1池改回走势端点 + 缺口合并修复②】
                            #   ①SEG1_POOL_P1 由 seg_lv_daily（v7.95n 误改）改回 segseg_daily（v7.95i 口径），
                            #     只取 tier=primary（segseg 首尾端点），缺口合并修复才能生效。
                            #     v7.95n 误改为 seg_lv_daily 后，线段端点（不分 tier）入池，12.75 这类
                            #     反弹中途点重新成为父层终1 候选（000025 复现）。
                            #   ②segseg_structure / seg_level_points 补齐缺口合并修复②（nxt 起点前移）：
                            #     原修复①只处理 cur 终点后移，nxt 起点仍留在震荡次低点。修复②将 nxt 起点
                            #     前移到缺口段真极值（000025 idx=6 起点 12.75→12.27）。
                            #   验收：000025 父层终1=24/02/06 @ 12.27（bar 4320），不再出现 24/07/09 @ 12.75。
                            # 当前版 ★v7.96g（2026-12-04）：纯清理，判定零变化。
                            # 历史版 ★v7.95r（2026-12-03 用户裁定）：回退 v7.95q 的「时间靠后优先」——seg_end1 的 pick 由 "latest" 改回 "earliest"（pos 最大=bar 最小=最早过门点），因靠后会把子层起点搞没；区间套内层 _nest_chain 本就 "earliest"，内外层现一致；门槛/池/终2 全部不变。
                            # 上一版 ★v7.95q（2026-12-01 用户裁定）：单链出链（P1/P2 的 run→seg_end1）终1 取点优先级由「时间靠前优先」改「时间靠后优先」——_scan_end1 新增 pick 参数，seg_end1 传 "latest"（pos 最小=bar 最大=最晚过门点）；区间套内层 _nest_chain 仍取 "earliest" 不动；门槛/池/终2 全部不变。上一版 ★v7.95p（2026-12-01）：删休眠 Group/Score 增量接口；修 ④ screen_result_cache 不落盘回归；仅留 T2 终2 快照复用。上一版 ★v7.95l（2026-11-29 用户裁定）：【系统性 bug 修复】600405 假收口——
                            #   ★chan.py 特征序列分型会对任何「带中继反弹/回调」的下跌/上涨走势提前收口
                            #   ★（不限于 600405，全市场可能多票中招），误把中继点当走势类型端点入锚点池。
                            #   ★修复 = chan_segseg 缺口合并：相邻 segseg 出现 bar 缺口（假收口指纹）且
                            #   缺口段极值创新低/新高时，前 segseg 终点后移到真极值（600405 4.90→4.45）；
                            #   真缺口（时间断层、无新极值）保留。000825/300075 primary 8 个完全不变。
                            #   同批落地：C链 T2 时间刻度 / B∩C 共振判定修正 / s≡t2 T2±1 容差 / 标签「走势端点」。
                            # v7.95j（2026-11-29 用户裁定）：走势端点池取消 running 门——走势端点=线段级走势类型
                            #   端点，本身已是筛选过的天然锚点，running（须为区间极值）对其冗余。
                            #   仅 pool_kind=="segseg_daily" 生效；其余池（pens/seg_daily/确认层/周线笔）running 门不变。
                            # v7.95i（2026-11-29 用户裁定）：① running 门中枢豁免默认关闭（CHANLUN_RUN_ZHONGSHU=0）；
                            #   ② 父层终1 池接入「走势端点」= 线段级走势类型端点（origin_pool.seg_points_daily_segseg，
                            #   chan.py CSegListChan 跑两次 seg→segseg），SEG1_POOL_P1="segseg_daily"；池缓存升 bundle13。
                            #   其余三道门、终2 分型确认、起点池、评分与排序键全部不动。
                            # v7.95h（2026-11-28 用户裁定）：running 门加中枢豁免——终1 之后紧邻终1 有缠论标准
                            #   中枢（连续 4 段端点、三段重叠）且回抽 dd2/gg2 严格不破（0 容差）时，running 不再
                            #   拒绝该终1。父层 seg_end1 与子层 _nest_chain 两个调用点同时生效；其余三道门、
                            #   终2 分型确认、起点池、评分与排序键全部不动。全样本实测 659→933（+274，释放 401 条）。
                            # v7.95g（2026-11-27 用户裁定）：终2 判定口径升级——裸极值 -> 分型确认；
                            # _fractal_confirmed 右侧须完全突破包含关系（底分型 low[j]>low[bar] 且
                            # high[j]>high[bar]，顶分型对称）；T2_FRACTAL_CONFIRM=0 可回退 v7.95f 原口径。
                            # 2026-11-27 v7.95f（用户裁定）：父层锚点=日线段端点+确认层；删除 fact 两段式补漏；周线笔池废弃。
                            # 2026-11-24 REQ-E：父层起点池「同 bar 同向去重」——seg_all 点撞已合并的
                            # 事实点（src 含 fact_*）时不再单独入池，只把 seg_all 并入其 srcs/src 做披露。
                            # 修 688032 类双记：同一物理起点跑出两条同坐标父链（hits/chain_count 各记两次）。
                            # 2026-11-24 REQ-D：父层起点池换「日线段端点全集 ∪ 三事实点」
                            #（START_SOURCE=pool_seg_all_fact），剔除 27 条周笔中途点超长链；
                            # _seg_level_key 依据同步改日线段端点全集（新池成员全 primary）。
                            # 子链终1 池 v7.95c 不变（长链用日线确认层）；POOL_CACHE_VERSION 仍 bundle12。
                            # 2026-11-23 子链终1 池「只改长链」：T2>=RECENT_CHAIN_T2 的
                            # 长链子链改用日线确认层（已确认段端点全集，走势类型聚合前），
                            # 近期链仍用日笔端点；父链 P1 周线笔不变。依据 000589 子链·D1。
                            # 2026-11-23 回滚：REQ-C②（父层起点池整体换，v7.95b）经用户裁定撤销，
                            # 父层起点池回到 pool_weekly_fact；pool_seg_daily_fact 分支与
                            # golden_cyb_v795b.json 留档不删，口径开关保留。
                            # v7.95a REQ-C①：seg_points_daily 整体换「走势类型两端点」
                            #（前三段重叠=中枢、B 反向段收口、每类型只留首尾两端点），
                            # 终1 池同步生效；池缓存升 bundle12。
                            # v7.94z REQ-B：seg_points 起点失效路径重构为 B2 破坏判据
                            #（旧段在最近顶/底终止 + 反向段端点待越过确认），日线/周线共用。

# v7.93z4（REQ-026）：_seg_end1_cands（子层终1 校验，v1_check）候选池开关。
#   仅服务子层 v1_check，不参与父/子终1 选点（终1 选点见下方 SEG1_POOL_P1 / P2）。
#   "seg_daily" —— 日线段端点池 origin_pool.seg_points_daily（默认）；
#   "pens"      —— 笔端点池 struct_points（代码保留，可切回）。
SEG1_POOL = "seg_daily"

# ---- v7.94a（REQ-032，2026-11-12 用户裁定）：级别递归两遍扫描 ----
# P1 父链终1 池 / P2 子链终1 池（互不混用），按常量切换，保留全部池分支可回切。
# 当前定稿：P1 = segseg_daily（走势端点，只取 tier=primary）；P2 = pens（日线笔端点）。
# 历史备选（代码保留）：seg_weekly / pens_weekly / seg_daily / seg_daily_confirm /
#   seg_lv_daily / seg_primary；改常量即可回切。
SEG1_POOL_P1 = "segseg_daily"  # v7.95i（2026-11-29 用户裁定）：父层终1池=走势端点（tier=primary）。
                               # 2026-12-02 用户裁定：只取 segseg 首尾端点，缺口合并生效（000025）。
SEG1_POOL_P2 = "pens"  # v7.94p（2026-11-15 用户裁定）：子链终1 池=日线笔端点。
# v7.95c（2026-11-23 用户裁定「只改长链、用确认层」）：子链终1 池按跨度分档——
#   T2 >= RECENT_CHAIN_T2 的**长链子链**改用「日线确认层」：已确认段端点全集
#   （REQ-C 走势类型聚合之前的 endpoint_rules.seg_points 输出，只含 confirmed /
#   gap_confirmed），比父链终1 的走势类型两端点更宽；T2 < 400 的近期链仍用 P2 笔端点。
#   依据 000589：子链·D1（T2=1394）终1 原取日笔端点 22/06/17@4.14（非结构点），
#   该点不在日线确认层（全史 35 点）内，换池后自然出局。
# v7.95u（2026-12-03 用户裁定，默认关）：P2 子链终1 **长链档**池开关——
#   关：长链（T2>=RECENT_CHAIN_T2）用日线确认层 seg_daily_confirm（现状）；
#   开：长链改线段端点 seg_lv_daily（形态 (bar, type, price)，无 tier；与区间套锚点池同源）。
#   短链（T2<RECENT_CHAIN_T2）始终用 SEG1_POOL_P2（pens），不受本开关影响；
#   孤儿补偿趟（ORPHAN_SON）的长链分档同步走同一常量，短链仍 pens。
#   关闭时行为与当前工作区逐字节一致。
SEG1_POOL_SON_LONG_SEGLV = os.environ.get(
    "CHANLUN_SON_LONG_SEGLV", "1").strip().lower() not in ("0", "false", "off", "")
# v7.96e（2026-12-04 用户裁定）：命名统一为 seg_primary（= 日线线段端点池，4.45 结构点口径）。
#   开关（环境变量 CHANLUN_SON_LONG_POOL）：
#     seg_primary（默认，v7.96e 正式名）/ seg_lv_daily（旧名，与 seg_primary 同一份数据）
#     / seg_daily_confirm（v7.95c 旧口径）
#   CHANLUN_SON_LONG_SEGLV=0 时整体回到 seg_daily_confirm。
_SEG1_SON_LONG_MODE = os.environ.get("CHANLUN_SON_LONG_POOL", "seg_primary").strip() or "seg_primary"
# v7.96g 清理：zs4_daily 已删除；旧环境变量残留时回落到 seg_primary，避免静默退回 seg_daily
if _SEG1_SON_LONG_MODE not in ("seg_primary", "seg_lv_daily", "seg_daily_confirm"):
    _SEG1_SON_LONG_MODE = "seg_primary"
SEG1_POOL_SON_LONG = _SEG1_SON_LONG_MODE if SEG1_POOL_SON_LONG_SEGLV else "seg_daily_confirm"
# v7.96e（2026-12-04 用户裁定）：起点池来源开关（父层起点 = 起点池主来源）。
#   "chan_segseg"（默认）= bundle["segseg_primary"]，即 chan segseg 的走势首尾两端点
#                        （src=="segseg_end"，缺口合并修复后价格，如 600405 的 4.45）；
#   "er"              = endpoint_rules.seg_points（v7.96d 旧口径，ER 特征序列段端点全集）。
# 两口径输出契约一致（bar/type/price/pos/src="seg_all"/srcs=["seg_all"]/level="daily"）。
_START_POOL_MODE = os.environ.get("CHANLUN_START_POOL_MODE", "chan_segseg").strip() or "chan_segseg"
# v7.96（2026-11-16 用户裁定）：单链都是近期走势，与子链同口径。父链路径按跨度 T2 自适应：
#   T2 >= RECENT_CHAIN_T2 -> 长链，用 P1 池（走势端点 segseg_daily）+ NEST_MIN_BARS(60) + running 区间全局极值
#   T2 <  RECENT_CHAIN_T2 -> 近期链，用 P2 池（日线笔 pens）+ NEST_MIN_BARS_SON(35) + running 仅后半段
# 依据 300444：起点 18.88@2026-03-05 → 终2 6.81@2026-11-02，T2=161。窗口仅 32 周，
#   pens_weekly 内只有 1 个 L 候选（12.78/t1=21/dev=22°，双门皆拒）→ 整链死；
#   pens 内 bar#2625（7.64/t1=93/T2-t1=68/dev=0°）四门全过。
RECENT_CHAIN_T2 = 400


def _son_long_pool(span: int) -> str:
    """子链终1 池按跨度分档：长链用 SON_LONG 池，短链用 P2 笔端点。"""
    return SEG1_POOL_SON_LONG if span >= RECENT_CHAIN_T2 else SEG1_POOL_P2

# 终2 口径（用户裁定②）："after_start" = 起点之后、最近 WIN30(30) 根内同向极值；
#                            "bar400" = FML v7.92 原生口径（近 400 根同向极值，配合门控 终2位<30）。
# 2026-11-13 用户裁定：回切 bar400。理由：REQ-032 的 after_start 把「终2位<30」否决门
# 变成了「30 根内必取一点」，终2 大面积落在非结构点上（抽样 UP 笔端点命中率 48% vs 93%）。
# 000533 按原生口径跌/涨终2 位为 388/161，本就不该出链。
TERM2_START = "bar400"
# 终2 口径升级（2026-11-27）：裸极值 -> 极值 AND 分型确认。
# 默认开启；CHANLUN_T2_CONFIRM=0 时完全回退原口径（A/B 的 A 组，行为逐字节一致）。
T2_FRACTAL_CONFIRM = os.environ.get("CHANLUN_T2_CONFIRM", "1") != "0"
# v7.95s（2026-12-02 用户裁定，默认关）：孤儿单链补偿——
#   父链终1 不成立时，原起点用子链口径 + 独立终2 再跑一次，命中即输出。
#   默认开（2026-12-03 用户裁定：生产显示补偿链）；显式 0/false/off 关闭，
#   关闭时行为与 v7.95v 基线一致（A/B 的 A 组）。
ORPHAN_SON = os.environ.get("CHANLUN_ORPHAN_SON", "1").strip().lower() in (
    "1", "true", "yes", "on")
# 方案 A（2026-12-03 用户裁定，默认关）：父子配对判据由「子节点 pos == 父链
#   nest.anchor_pos」改为「子链自身 pos」——优先复用子链派生时写入的 father_pos 映射，
#   回退「子链 pos 严格落在父链 (终1, 终2) 开区间内」（同桶已保证同 t2pos）；
#   原有 end2_price 近似门保留。派生内层成员仍留在 members 并加显式标记，但不再作为
#   配对依据。关闭时与 v7.95s 输出逐字节一致。
REPL_PAIR_BY_CHILD_POS = os.environ.get(
    "CHANLUN_REPL_PAIR_BY_CHILD_POS", "1").strip().lower() not in ("0", "false", "off", "")
# rule0 起点槽（用户裁定 B）："layered" = 段端点/事实点来源免笔级检查（默认）；
#                              "legacy" = 沿用 v7.93z7 笔级验收（V4 回切用）。
RULE0_START_MODE = "layered"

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
NEST_MIN_BARS_SON = 35  # 子链 T1 下限（2026-11-15 用户裁定）：子链在父链内部，跨度天然更短，
                        # 60 太严会漏掉 001219 子锚点 15.69(t1=37)/15.70(t1=51) 等有效结构。
# 主链 T1/T2 仍用 DATA_MIN_BARS=100。案例 000678 u1：To=547 / Ti=67 / dev=2，旧 100 门控漏检
# v7.93c：例外仅一处——终1 的「子层端点」档 T1 也用本常量(60)，其余档与 T2 仍用 100。
# B链区间套收敛量法：两套实现并存，靠本常量切换（2026-11-06 用户裁定：默认回退共终点）。
#   "common_end"   = 共终点（默认，2026-11-06 生效）：「区间套起点（锚点）→终2」vs「起点→终2」，跌链取 H / 涨链取 L
#   "common_start" = 共起点（保留备用）：「区间套起点（锚点）→终1」vs「起点→终2」，跌链取 L / 涨链取 H
NEST_BASE = "common_end"
# v7.95v（2026-12-03 用户裁定）：区间套**内层**终1 池 = seg_lv_daily 直接过滤。
# 删除 v7.94x 的段重扫池与空池回落分支：pts 已是 chan.py 成品线段端点，
# 直接取 (子起点, 终2) 窗口内同向点即可，不再按笔重新分段。
# 2026-11-06 追加裁定（用户原话「如果是133 和 154 都同质的话 选择前面那个点」）：
# 子层端点档取消「结构排序后只试前 3 个、第一个全门通过就返回」，改为
# 收集该档**全部**候选、逐个过同一套门，再在通过者里取时间最早（bar 最小 / pos 最大）。
# 原 SUBLEVEL_TRY_MAX=3 的截断随之撤销（截断会让更早的通过者永远进不了候选）。
# 判定阈值一字未动：T1>=60 / T2>=100 / dev<=5 / 顺序 / 段A / 区间极值全照旧。
RECENT_WINDOW = 1500
ZN = 60
# 方案 B（2026-11-05 用户裁定）：并池是唯一决定 hit 的起点来源。
# 口径定稿（P0 显式化，2026-11-27）：
#   起点池   = 日线确认层（段端点全集：confirmed / gap_confirmed / 尾部未确认）∪ 三个事实点
#              （上市首日 / 全史最高 / 全史最低）。
#   锚点池   = 走势端点（SEG1_POOL_P1="segseg_daily"，v7.95i；线段级走势类型端点）。
#   START_SOURCE="pool_seg_all_fact"  ★默认（v7.95e，2026-11-24 REQ-D/E 用户裁定）：
#                                    日线段端点全集（含尾部未确认）∪ 三个事实点
#                                    （src=="seg_all" / fact_）；父层起点池整体换，剔周笔中途点。
#   START_SOURCE="pool"              并池全点主导；1500/前5/史高之后 只观察（OBSERVE_LEGACY）
#   START_SOURCE="pool_seg_daily_fact" 日线走势类型两端点 ∪ 三个事实点（srcs 含精确 "seg" / fact_）；
#                                        REQ-C②（v7.95b）已回滚（2026-11-23 用户裁定「回滚7.95a」），
#                                        分支留档作口径开关，切回时同步把 _seg_level_key 依据改回 seg_daily。
#   START_SOURCE="legacy1500"        一键回旧主导；并池转为观察来源
#   ---- 以下三个周线分支 DEPRECATED（仅口径开关，不得作为默认）----
#   START_SOURCE="pool_weekly"       （DEPRECATED）只用周线笔端点（pens_weekly）；事实点不作起点
#   START_SOURCE="pool_weekly_fact"  （DEPRECATED）周线笔端点 ∪ 三个事实点（v7.93b 历史默认）
#   START_SOURCE="pool_seg_weekly_fact"（DEPRECATED）周线段端点 ∪ 三个事实点
START_SOURCE = "pool_seg_all_fact"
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
# v7.97a（2026-12-11 用户裁决）：并行 A 链开关（默认开）。开启时起点价格刻度 tq 对 t2+1
# 的角度对比（dev_pm1(tq, t2+1) <= 5）且形态=趋势，成为独立命中路径（B 不中 A 中也出票）。
# 关闭时输出与旧版逐字节一致（a_dev/hit_src 零新增字段）。
_ACHAIN_PARALLEL = os.environ.get("CHANLUN_ACHAIN_PARALLEL", "1") == "1"
SPAN_GATE_N = 30         # 跨度门（v7.95，2026-11-16 用户裁定 N=30）：终1 距终2 至少 30 根（T2-T1>=30）。
                         # 统计依据（2026-11-16，1514 只）：father p5=68 仅 1 条 gap<30；son 5 条 gap<30
                         # 全为贴尾巴链（含 688533 的 18.83，gap=21）。N=40 时 son 死 8 条开始伤及无辜。
RUN_TOL_PCT = 5.0        # running 门极值容差带（v7.95，2026-11-16 用户裁定 5%）：
                         # 极值比较按 ±5% 放宽——终1 与区间极值差 ≤5% 视为不破。
                         # 动机案例 000993：父链期望锚 19.26@2015-06-18（dev=0°）被 2021-10-25 周笔
                         # 高点 19.99（+3.8%）压死，而 19.99 自身 dev=42° 也过不了 → 整链死。
                         # 688327 的 10.30/9.95 距 7.25 达 27~29%，仍被拒，不受影响。
                         # （>5 整条链不出）；仅当 AUDIT_DEV_GATE=False 时才是纯标注
# v7.95i（2026-11-29 用户裁定）：running 门中枢豁免**默认关闭**。
# 原 v7.95h 默认开启（全样本 659→933，释放 401 条链），现回退为 OFF；
# 仅当显式 CHANLUN_RUN_ZHONGSHU=1 时才启用（代码保留，便于 A/B）。
RUN_ZHONGSHU_EXEMPT = os.environ.get("CHANLUN_RUN_ZHONGSHU", "0") != "0"
RUN_ZHONGSHU_TOL = 0.0   # dd2/gg2 破位容差（用户裁定 0 = 严格不创新低/新高）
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
# REQ-011：skip 命中后对失败票的精准补拉单轮上限（只补 failed 子集，绝不退化成全量重取）
RETRY_FAILED_MAX = 200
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

# v7.94m（2026-11-14 用户裁定）：池结构分块落盘缓存。
# 动机：build_bundle 的四项产物只依赖（日线 rows, want_end, POOL_VERSION），同一交易日内
#   重复跑同一批票（换口径复核、参数复跑、盘中刷新）可完全复用，无需重算周段/日段/笔。
# 组织：data/pool_cache/<want_end>/chunk_<nn>.json；按 code 的 crc32 % 16 分块（约 320 只/块）。
# 失效：目录按 want_end 隔离（跨交易日天然失效）；块内逐票再验 last（日线末根日期）+
#   bundle_version + pool_version 三道，任一不符即未命中，不做部分信任。
# 口径：缓存内容 = 生产者的原样输出，读回即 build_bundle 的等价物，不改变任何判定。
POOL_CACHE_DIR = DATA_DIR / "pool_cache"
POOL_CACHE_CHUNKS = 16
# v7.94r：build_bundle 新增 pens_weekly 字段，旧 bundle1 缓存缺该键会让 analyze
#   直接 KeyError（全市场 907 只全报错）。bundle 结构变更必须同步升版本号以整体失效。
POOL_CACHE_VERSION = "bundle34"   # v7.97t（2027-01-02）：BSP 走势级/线段级中枢消费最终 trends
                                  #   对象，结构层相关缓存整体失效重建；bundle33 及更早不再复用。
                                  # v7.97s（2027-01-02）：结构层 chanpy-73e 口径变更（笔/线段/走势
                                  #   全链路重建），结构层相关缓存整体失效重建；bundle32 及更早不再复用。
                                  # v7.97r（2026-12-29）：A链趋势判定改 [vol_lo,vol_hi]，_amorph 命中结果变化 →
                                  #   A链命中名单变化，segseg_daily / 父层池 / 命中结果缓存整体失效重建；
                                  #   bundle31（v7.97q）及更早不再复用。
                                  # 上一版 bundle31（v7.97q，2026-12-29）：segseg 9.5 整窗口极值重扫 + 三线段门槛
                                  #   len(segs)<3，segseg_daily / segseg_primary / 父层池内容变化 →
                                  #   全量重建；bundle30 及更早不再复用。
                                  # 上一版 bundle30（v7.97i，2026-12-20）：笔切断同步交易师 68b（相邻交易日形态白名单防除权误切），
                                  #   pens / seg_daily / seg_weekly / segseg_daily / seg_primary /
                                  #   segseg_primary 与父层池内容变化 → 全量重建；bundle29 及更早不再复用。
                                  # 上一版 bundle29（v7.97h，2026-12-20）：走势层输入段改走 6.x 修订后的段
                                  #   （与交易师 70ab/95ab/96ab 现役 6.x 同口径），segseg_daily /
                                  #   segseg_primary 与父层池内容变化 → 全量重建；bundle28 及更早不再复用。
                                  # 上一版 bundle28（v7.96p，2026-12-09）：段基座换 FML 交易师段构造，
                                  #   seg_primary / segseg_primary / 池缓存内容整体变化 → 全量重建；
                                  #   bundle27（v7.96o）及更早的池缓存不再复用。
                                  # 上一版 bundle27（v7.96o）：seg_primary 改 69 号端点口径
                                  #   （笔端点真极值 + 首尾相接 + 同型合并），bundle 内容变化 → 整体失效重建；
                                  #   bundle26（v7.96n）及更早的池缓存不再复用。
                                  # 上一版 bundle26（v7.96n）：笔切断修复 + 严格交替收尾，
                                  #   chan_struct.pens 输出变化，bundle 内容（pens/seg/segseg）必须整体失效重建；
                                  #   bundle25（v7.96e）及更早的池缓存不再复用。
                                  # 上一版 bundle24（v7.96c）：seg_daily 走势层改 chan segseg。
                                  # （chan_segseg nxt 起点前移）改变 segseg_daily 输出。bundle19 缓存由 16:42
                                  # 的旧代码写入，bundle_version 未变，导致 20:57 运行误复用旧 segseg（hits 246→真值 236）。
                                  # 升 bundle20 使旧池缓存整体失效重算。
                                  # v7.95o（用户裁定）：seg_lv_daily 改「线段结构端点」口径，旧真极值缓存失效
                                  # （seg 级端点池，线段+真极值+缺口合并），bundle 结构新增键，
                                  # bundle14 缓存的锚点池仍为笔端点 → 整体失效重算。
                                  # v7.95l：chan_segseg 缺口合并改变 segseg 输出（600405 4.90→4.45），
                                  # bundle13 缓存的 segseg_daily 含 4.90 假收口 → 整体失效重算。
                                  # v7.95a REQ-C：seg_daily 改为走势类型两端点（B 反向段收口）。
# 保留最近 N 个交易日目录（全市场单日约 35MB）。按目录名 YYYY-MM-DD 降序保留。
# 语义同 screen_runs 的 RUN_KEEP；当前 want_end 目录永不删除（兼容历史日回补）。
POOL_CACHE_KEEP = 3
# v7.98（2026-12-14 用户裁定）：池缓存后端。
#   "db"  （默认）= 入 market.db 的 structure_layer(layer='pool')，一票一行；
#   "file"        = 旧 data/pool_cache/<want_end>/chunk_NN.json（保留作回滚）。
# 两者入口数据形状完全一致（_bundle_snapshot 原样输出），切换不改变任何选股结果。
POOL_CACHE_BACKEND = os.environ.get(
    "CHANLUN_POOL_CACHE_BACKEND", "db").strip().lower() or "db"
# v7.94y P2（2026-11-18 用户裁定，默认关）：增量锚点。
#   开启后：当日池缓存未命中时，读上一交易日缓存里的 seg_daily 作为「已确认前缀」，
#   交给 endpoint_rules.seg_points(resume=...) 只重扫尾部；校验不符自动退回全量。
SEG_INCREMENTAL = False


def _pool_chunk_id(code: str) -> int:
    import zlib

    return zlib.crc32(code.encode("utf-8")) % POOL_CACHE_CHUNKS


def _pool_cache_path(want_end: str, cid: int) -> Path:
    return POOL_CACHE_DIR / str(want_end) / ("chunk_%02d.json" % cid)


def _prev_pool_want_end(want_end: str) -> Optional[str]:
    """上一个交易日目录（P2 增量锚点的前缀来源）；无历史目录返回 None。"""
    if not POOL_CACHE_DIR.exists():
        return None
    ds = [d.name for d in POOL_CACHE_DIR.iterdir()
          if d.is_dir() and len(d.name) == 10 and d.name[4] == "-" and d.name < str(want_end)]
    return max(ds) if ds else None


def _load_pool_cache_file(codes: Iterable[str], want_end: str) -> Dict[str, Dict[str, Any]]:
    """按目标 code 所在块加载池缓存；块级 meta 任一不符即整块跳过。

    返回 {code: entry}，entry 含 last / seg_daily / seg_weekly / pens_weekly / fact / pens。
    调用方仍需比对 entry["last"] 与当前 rows 末根日期，才算真正命中。
    """
    out: Dict[str, Dict[str, Any]] = {}
    try:
        cids = sorted({_pool_chunk_id(c) for c in codes})
    except Exception:  # noqa: BLE001 - 缓存不可用绝不能影响选股
        return out
    for cid in cids:
        p = _pool_cache_path(want_end, cid)
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 坏块按未命中处理
            continue
        meta = d.get("meta") or {}
        if meta.get("bundle_version") != POOL_CACHE_VERSION:
            continue
        if str(meta.get("want_end") or "") != str(want_end):
            continue
        if str(meta.get("pool_version") or "") != str(origin_pool.POOL_VERSION):
            continue
        for code, e in (d.get("entries") or {}).items():
            if isinstance(e, dict):
                out[code] = e
    return out


def _prune_pool_cache(keep: int = POOL_CACHE_KEEP, protect: Optional[str] = None) -> int:
    """只保留最近 keep 个交易日目录，返回删除的目录数。

    只处理 YYYY-MM-DD 形态的目录（避免误删其他内容）；protect 指定的目录永不删除
    （当前 want_end，兼容对历史交易日做回补）。删除失败只告警、不中断选股。
    """
    if not POOL_CACHE_DIR.exists():
        return 0
    dirs = []
    for d in POOL_CACHE_DIR.iterdir():
        if not d.is_dir():
            continue
        nm = d.name
        if (len(nm) == 10 and nm[4] == "-" and nm[7] == "-"
                and nm[:4].isdigit() and nm[5:7].isdigit() and nm[8:10].isdigit()):
            dirs.append(d)
    dirs.sort(key=lambda p: p.name, reverse=True)
    n = 0
    for d in dirs[keep:]:
        if protect is not None and d.name == protect:
            continue
        try:
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
            n += 1
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响选股
            warnings.warn(f"池缓存清理失败({d.name}): {exc}", stacklevel=2)
    return n


def _flush_pool_cache_file(entries: Dict[str, Dict[str, Any]], want_end: str) -> int:
    """按块读-改-写回；只动目标块，返回成功写入的块数。

    写回前先按 POOL_CACHE_KEEP 清理过期交易日目录（当前 want_end 受保护）。
    """
    _prune_pool_cache(protect=str(want_end))
    if not entries:
        return 0
    by_chunk: Dict[int, Dict[str, Any]] = {}
    for code, e in entries.items():
        by_chunk.setdefault(_pool_chunk_id(code), {})[code] = e
    n = 0
    meta = {"want_end": str(want_end),
            "pool_version": str(origin_pool.POOL_VERSION),
            "bundle_version": POOL_CACHE_VERSION}
    for cid, ents in by_chunk.items():
        p = _pool_cache_path(want_end, cid)
        cur: Dict[str, Any] = {"meta": {}, "entries": {}}
        if p.exists():
            try:
                cur = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                cur = {"meta": {}, "entries": {}}
            if (cur.get("meta") or {}).get("bundle_version") != POOL_CACHE_VERSION:
                cur = {"meta": {}, "entries": {}}
        cur["meta"] = meta
        cur.setdefault("entries", {}).update(ents)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(cur, ensure_ascii=False, separators=(",", ":")),
                         encoding="utf-8")
            n += 1
        except Exception as exc:  # noqa: BLE001 - 写缓存失败不影响本轮结果
            warnings.warn(f"池缓存写入失败(chunk={cid}): {exc}", stacklevel=2)
    return n


# --- P3 池缓存入库：structure_layer(layer='pool') 读写（默认后端，2026-12-14） ---
# 一票一行，按 (code, freq, engine_ver, layer, asof) 主键。读/写/清理全走 SQL，
# 不再有「每日一个目录、每目录 16 个 80MB 大块」的文件管理负担。
# 与文件后端等价：payload 就是原 chunk entry，读回后与 _bundle_snapshot 逐字段相同。
_POOL_DB_LOCK = threading.Lock()
_POOL_DB_RO: Any = None       # None=未建；False=不可用（库不存在/被占用）；否则=只读连接
_POOL_DB_VER_CACHE: Dict[str, str] = {}


def _pool_db_ver() -> str:
    """池层版本键（bundle 版本 + 池口径版本联动；任一升版即整体失效）。"""
    key = f"{POOL_CACHE_VERSION}|{origin_pool.POOL_VERSION}"
    v = _POOL_DB_VER_CACHE.get(key)
    if v is None:
        import store
        v = store.pool_engine_ver(POOL_CACHE_VERSION, origin_pool.POOL_VERSION)
        _POOL_DB_VER_CACHE[key] = v
    return v


def _pool_db_reader():
    """进程内复用的只读连接；不可用时返回 None（调用方按未命中处理）。"""
    global _POOL_DB_RO
    if _POOL_DB_RO is None:
        try:
            import store
            _POOL_DB_RO = store.connect(read_only=True)
        except Exception:  # noqa: BLE001 - 库不存在/被占用 → 读路径整体降级为未命中
            _POOL_DB_RO = False
    return _POOL_DB_RO or None


def _load_pool_cache_db(codes: Iterable[str], want_end: str) -> Dict[str, Dict[str, Any]]:
    import store
    conn = _pool_db_reader()
    if conn is None:
        return {}
    with _POOL_DB_LOCK:
        return store.load_pool_entries(conn, list(codes), asof=want_end,
                                       engine_ver=_pool_db_ver())


def _flush_pool_cache_db(entries: Dict[str, Dict[str, Any]], want_end: str) -> int:
    import store
    conn = store.connect()
    try:
        store.init_pool_schema(conn)
        ver = _pool_db_ver()
        n = store.save_pool_entries(conn, entries, asof=want_end, engine_ver=ver)
        store.prune_pool_entries(conn, engine_ver=ver, keep=POOL_CACHE_KEEP,
                                 protect=str(want_end))
        return n
    finally:
        conn.close()


def load_pool_cache(codes: Iterable[str], want_end: str) -> Dict[str, Dict[str, Any]]:
    """读池缓存（按后端分发）。任何异常都按未命中处理，绝不阻塞选股。"""
    if POOL_CACHE_BACKEND != "file":
        try:
            return _load_pool_cache_db(codes, want_end)
        except Exception as exc:  # noqa: BLE001 - 缓存不可用绝不能影响选股
            warnings.warn(f"池缓存(db)读取失败，按未命中处理: {exc}", stacklevel=2)
            return {}
    return _load_pool_cache_file(codes, want_end)


def flush_pool_cache(entries: Dict[str, Dict[str, Any]], want_end: str) -> int:
    """写池缓存（按后端分发）。任何异常只告警，不影响本轮结果。

    返回写入条目数（db 后端=行数，file 后端=块数），仅用于日志。
    """
    if POOL_CACHE_BACKEND != "file":
        try:
            return _flush_pool_cache_db(entries, want_end)
        except Exception as exc:  # noqa: BLE001 - 写缓存失败不影响本轮结果
            warnings.warn(f"池缓存(db)写入失败: {exc}", stacklevel=2)
            return 0
    return _flush_pool_cache_file(entries, want_end)


# --- 结果层入库：structure_layer(layer='pick')（2026-12-14） ---
# 把「当日选出的结果」（有命中的票，一票一行，asof=want_end）落进 market.db，
# 与池层共表同构（payload 不同：pick 存 hits 明细 + 绝对日期锚点 start/v1/t2_date）。
# 对拍结论（40 票 × 6 日 × 200 日对）：终2 未破时上一日命中次日原样存在，仅位置量
# pos/v1/t2pos 等 +delta；新增命中只来自新终2 确认。本期只写不读（不改任何选股结果）。
PICK_LAYER_ENABLED = os.environ.get("CHANLUN_PICK_LAYER", "1").strip() != "0"
PICK_LAYER_KEEP = 20          # 结果层体积小（仅命中票），保留最近 20 个交易日
_PICK_DB_VER_CACHE: Dict[str, str] = {}


def _pick_db_ver() -> str:
    """结果层版本键（引擎 + bundle + 池口径；任一升版旧结果行不再命中）。"""
    import store
    key = f"{ENGINE_VERSION}|{POOL_CACHE_VERSION}|{origin_pool.POOL_VERSION}"
    v = _PICK_DB_VER_CACHE.get(key)
    if v is None:
        v = store.pick_engine_ver(str(ENGINE_VERSION), POOL_CACHE_VERSION,
                                  origin_pool.POOL_VERSION)
        _PICK_DB_VER_CACHE[key] = v
    return v


def _pick_entry(rows: List[Dict[str, Any]], code_hits: List[Dict[str, Any]],
                want_end: str) -> Dict[str, Any]:
    """构造一票的当日命中记录：hits 拷贝 + 绝对日期锚点（起点/终1/终2）。

    只读 code_hits、不改原 payload（主结果逐字段零变化）。
    """
    n = len(rows)
    last_i = n - 1
    hits: List[Dict[str, Any]] = []
    for h in code_hits:
        try:
            item = dict(h)
            pos = int(item.get("pos"))
            t2pos = int(item.get("t2pos"))
            v1 = int(item.get("v1"))
            item["start_date"] = rows[last_i - pos]["d"] if 0 <= last_i - pos <= last_i else None
            item["t2_date"] = rows[last_i - t2pos]["d"] if 0 <= last_i - t2pos <= last_i else None
            item["v1_date"] = rows[last_i - v1]["d"] if 0 <= v1 <= last_i else None
            hits.append(item)
        except (TypeError, ValueError, KeyError, IndexError):
            continue
    return {"asof": str(want_end), "last": rows[-1].get("d") if rows else None,
            "n": n, "hits": hits}


def flush_pick_cache(entries: Dict[str, Dict[str, Any]], want_end: str) -> int:
    """写结果层（db）。失败只告警，绝不影响本轮选股结果。返回写入行数。"""
    if not PICK_LAYER_ENABLED or not entries:
        return 0
    try:
        import store
        conn = store.connect()
        try:
            store.init_pool_schema(conn)
            ver = _pick_db_ver()
            n = store.save_pool_entries(conn, entries, asof=want_end,
                                        engine_ver=ver, layer=store.PICK_LAYER)
            store.prune_pool_entries(conn, engine_ver=ver, keep=PICK_LAYER_KEEP,
                                     protect=str(want_end), layer=store.PICK_LAYER)
            return n
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - 结果层写失败不影响本轮结果
        warnings.warn(f"结果层(db)写入失败: {exc}", stacklevel=2)
        return 0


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


def _cache_file_of(code: str) -> "Path":
    return CACHE_DIR / (code.replace(".", "_") + ".json")


def _skip_plan(uniq: List[str], want_end: str,
               now: Optional[_dt.datetime] = None) -> Optional[Dict[str, Any]]:
    """按票跳过计划。返回 {"idx","todo","reuse","covered"}；索引不可复用则 None。

    与 v7.94h 之前的「整段跳过」差别：不再要求 universe 指纹一致、也不要求 entries 覆盖全集。
    池子变动时只把「新票 / failed 票 / 缓存文件缺失的票」放进 todo，其余直接复用。
    保留的硬条件：idx.asof == want_end（同一天内才复用）、覆盖日 >= 最近已收盘交易日。
    """
    idx = _read_update_index()
    if not idx:
        return None
    if str(idx.get("asof") or "") != want_end:
        return None
    entries = idx.get("entries")
    if not isinstance(entries, dict):
        return None
    try:
        covered = str(idx.get("covered_trading_day") or idx.get("asof") or "")
        if not covered or covered < _last_closed_trading_day(now):
            return None
    except Exception:
        return None
    meta_map = _kline_meta_map(uniq)

    def _has_cache(c: str) -> bool:
        if meta_map is not None and c in meta_map:
            return True
        return _cache_exists(c)

    def _last_of(c: str) -> Optional[str]:
        if meta_map is not None and c in meta_map:
            ld = str(meta_map[c].get("last_date") or "")
            if ld:
                return ld
        return _cache_last_date(c)

    todo: List[str] = []
    reuse: Dict[str, Dict[str, Any]] = {}
    for c in uniq:
        e = entries.get(c) or {}
        # hold（停牌/未发布）是合法终态，不能按 last_date 判过期，否则每轮重抓；
        # 但必须确认缓存文件还在，否则阶段二会因数据不足直接报错。
        if e.get("verdict") in ("fresh", "hold") and _has_cache(c):
            reuse[c] = e
            continue
        # v7.94k：索引只登记上一轮跑过的池子，换板块跑时整批票在 entries 里查不到。
        # 这些票的缓存往往已是最新，直接读缓存末日判复用，不再整批重抓。
        if _has_cache(c):
            _ld = _last_of(c)
            if _ld and _ld >= want_end:
                reuse[c] = {"verdict": "fresh", "last_date": _ld}
                continue
        todo.append(c)
    if todo:
        # 个别停牌/长期无新数据的票（缓存存在、只是日期落后）不应拖累整批跳过：
        # 容忍上限 1%（至少 1 只），超限或缓存缺失则照常走真实更新。
        tolerant_n = max(1, int(len(uniq) * 0.01))
        if len(todo) <= tolerant_n and all(_has_cache(c) for c in todo):
            for c in todo:
                reuse[c] = {
                    "verdict": "hold",
                    "last_date": _last_of(c) or "",
                    "reason": "stale_tolerated",
                }
            todo = []
    return {"idx": idx, "todo": todo, "reuse": reuse, "covered": covered}


def _skip_index(uniq: List[str], want_end: str,
                now: Optional[_dt.datetime] = None) -> Optional[Dict[str, Any]]:
    """整段跳过判据（兼容旧调用）：只有 todo 为空时才返回索引。"""
    plan = _skip_plan(uniq, want_end, now)
    return plan["idx"] if (plan and not plan["todo"]) else None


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
    # 索引是「跨轮累积」的：换板块跑一轮不该把上一个板块的 hold/fresh 记录冲掉，
    # 否则那些票会走兜底路径被当成待更新，长期阻塞「已是最新收盘日」判据。
    merged_entries: Dict[str, Dict[str, Any]] = {}
    try:
        _prev = _read_update_index() or {}
        if str(_prev.get("asof") or "") == want_end:
            merged_entries.update(
                {k: v for k, v in (_prev.get("entries") or {}).items() if isinstance(v, dict)}
            )
    except Exception:  # noqa: BLE001 - 旧索引损坏按无处理
        pass
    merged_entries.update(entries or {})
    payload["entries"] = merged_entries
    payload["entries_n"] = len(merged_entries)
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


# v7.95p+ 增量开关：控制 T2 终2 的 chain snapshot 复用（=0 强制每根 K 线全量重算终2）。
# 缺省=开；显式置 "0"/"false"/"off" 才关。快照复用与全量在 hits/observed 上等价（见 A/B 验收），
# 此开关仅作线上异常时的快速回退，不改变任何判据与阈值。
# 注：Group/Score 的增量接口（update_groups / update_resonance_points）收益可忽略且未接线，
# 已于 v7.95p 移除，统一走全量 build_replication_groups / build_resonance_points。
INCREMENTAL_ENV = "CHANLUN_INCREMENTAL"


def _incremental_enabled() -> bool:
    raw = os.environ.get(INCREMENTAL_ENV, "").strip().lower()
    return raw not in ("0", "false", "off", "no")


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


def _boundary_tag(idx: int) -> Dict[str, Any]:
    """REQ-008 方案 1（只披露，2026-11-02）：标注 d1/u1 起点是否落在数据边界。

    - idx == 0：上市首日。此时 T1 = (n-1) - v1 恒等于终1 的绝对 bar 序号，
      属构造性伪起点（300149：49.90@idx0，T1=2779 精确等于数据长度）；
    - 0 < idx < ZN：左侧不足一笔。分型要求极值 bar j 满足 j-ZN >= 0 才可能
      被确认，故 idx < ZN 的起点之前不存在可确认分型；
    - idx >= ZN：非边界。
    本函数仅用于解释层标注，不参与任何命中判定（gate/dev/hit 均不受影响）。
    """
    if idx == 0:
        return {"boundary_origin": True, "boundary_kind": "idx0", "boundary_lead_bars": 0}
    if idx < ZN:
        return {"boundary_origin": True, "boundary_kind": "left_insufficient_pen", "boundary_lead_bars": idx}
    return {"boundary_origin": False, "boundary_kind": None, "boundary_lead_bars": idx}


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
    # 与 chan_struct.pens 同口径传日期 D：否则停牌/复牌跳空不切断，与主流程笔端点不一致
    from p21_engine.chan_struct import _bi_cut_enabled
    d = [r["d"] for r in rows] if ("d" in rows[0] and _bi_cut_enabled()) else None
    kt, 笔尖 = build_bi_fml(h, l, D=d)
    return {j for j, v in enumerate(笔尖) if v is not None}


def struct_points(rows: List[Dict[str, Any]]) -> List[Tuple[int, str, float]]:
    """区间套锚点池：金魔方笔端点（P = 父层终1 与终2 之间的候选点即笔端点）。

    2026-10-31 用户裁定（300075 407-1156）：锚点池由「中枢核心点 gg1/gg2/dd1/dd2」
    放宽为「笔端点」——25.22 是笔端点但不在中枢核心点里（该中枢 gg2 是 25.75@pos804，
    已早于终1 498），若只用中枢点会退到 18.19 并算出 dev=19 不成立。
    返回全部笔端点 [(idx, 'H'|'L', price)]，由 _nest_chain 在 (终2, 终1) 内按方向取最强。
    """
    from p21_engine.chan_struct import pens

    return list(pens(rows))


def _zhongshu_exempt(
    b: int,
    last: int,
    start_pos: int,
    T2: int,
    zh_ctx: Optional[Dict[str, Any]],
    up: bool,
) -> bool:
    """v7.95h：终1(b) 是否为中枢首点 dd1/gg1——紧邻终1 展开 + 回抽不破（0 容差）。

    zh_ctx = {"rows": rows, "segpts": [(bar, price), ...]}；None 时返回 False（A 侧基线）。
    口径见施工单/用户裁定：终1 必须是窗口内段端点序列首点；连续 4 点三段重叠；
    跌链 dd2 不创新低、涨链 gg2 不创新高；离开段可远破位；gap 端点照常参与。
    """
    if not zh_ctx:
        return False
    segpts = zh_ctx.get("segpts") or []
    if len(segpts) < 4:
        return False
    t2bar = last - (start_pos - T2)
    seq = sorted((int(q[0]), float(q[1])) for q in segpts if b <= int(q[0]) <= t2bar)
    if len(seq) < 4 or seq[0][0] != b:
        return False
    p0, p1, p2, p3 = seq[0][1], seq[1][1], seq[2][1], seq[3][1]
    lo1, hi1 = min(p0, p1), max(p0, p1)
    lo2, hi2 = min(p1, p2), max(p1, p2)
    lo3, hi3 = min(p2, p3), max(p2, p3)
    if not (max(lo1, lo2, lo3) < min(hi1, hi2, hi3)):
        return False
    tol = RUN_ZHONGSHU_TOL
    if not up:
        return p2 >= p0 * (1.0 - tol)
    return p2 <= p0 * (1.0 + tol)


def _pool_cands_in_window(pool_src, want, c, t2bar, tup=False):
    """池内同向、严格落在 (c, t2bar) 开区间的点，统一为 (bar, price)。

    tup=True：pens / seg_primary / zs4_daily 为 (bar, type, price) 元组；
    False：seg_daily / segseg_daily / seg_weekly / pens_weekly / 确认层为 dict。
    """
    if tup:
        return [(int(p[0]), float(p[2])) for p in pool_src
                if p[1] == want and c < int(p[0]) < t2bar]
    return [(int(p["bar"]), float(p["price"])) for p in pool_src
            if p["type"] == want and c < int(p["bar"]) < t2bar]


def _extreme_bars(pairs, take_max):
    """同向价格极值 + 同价 bar 集合（EPS 容差）；返回 (极值价, [bar...])。"""
    ext = max(p for _, p in pairs) if take_max else min(p for _, p in pairs)
    return ext, [b for b, p in pairs if abs(p - ext) <= EPS]


def _memo_by_rows(state: List[Any], rows: List[Dict[str, Any]], compute):
    """同一 rows 对象只 compute 一次（state[0]=(rows, result)，持有 rows 防 id 复用）。"""
    if not state or state[0][0] is not rows:
        state[:] = [(rows, compute())]
    return state[0][1]


_BUNDLE_SNAPSHOT_REQUIRED = ("seg_daily", "seg_weekly", "pens_weekly", "fact",
                             "pens", "segseg_daily", "seg_lv_daily")
_BUNDLE_SNAPSHOT_OPTIONAL = ("seg_primary", "segseg_primary")


def _bundle_snapshot(bundle: Dict[str, Any], last_date: str) -> Dict[str, Any]:
    """可落盘的 bundle 快照（键序与旧实现一致；私有键，不进 hits/observed）。"""
    snap: Dict[str, Any] = {"last": last_date}
    snap.update({k: bundle[k] for k in _BUNDLE_SNAPSHOT_REQUIRED})
    snap.update({k: (bundle.get(k) or []) for k in _BUNDLE_SNAPSHOT_OPTIONAL})
    return snap


def _scan_end1(
    last: int,
    cand: List[Tuple[int, float]],
    cbar: int,
    start_pos: int,
    T2: int,
    up: bool,
    t1_min: int = NEST_MIN_BARS,
    strict_extreme: bool = True,
    zh_ctx: Optional[Dict[str, Any]] = None,
    zh_trace: Optional[Dict[str, Any]] = None,
    skip_running: bool = False,
    pick: str = "earliest",
) -> Tuple[Optional[int], Optional[int], Optional[str], Optional[int],
           Optional[Tuple[Optional[bool], bool, bool]]]:
    """终1 取点（父层 seg_end1 与区间套子层 _nest_chain 共用，v7.94l）。

    遍历窗口内候选（bar 升序），逐个过 running → T1>=t1_min → dev<=TOL 三道门；
    过门者里按 pick 取一个：
      · pick="earliest"（默认，父层/内层共用）：取 pos 最大者 —— pos = last - bar，
        故 pos 最大 = bar 最小 = **最早**的过门候选（时间靠前优先）；
      · pick="latest"（v7.95q 曾用于单链出链，2026-12-03 用户裁定回退弃用）：
        取 pos 最小者 = bar 最大 = **最晚**的过门候选。
    返回 (best_bar, best_pos, fail_reason, fail_bar, fail_gates)；
    无过门者时 best_bar/best_pos 为 None，fail_gates 为首个失败候选的三门结果。

    v7.94n（2026-11-15 用户裁定）：cand 改为 (bar, price)，running 门用**分型点价格**
    而非 raw bar 的 h/l。原因：包含关系合并后分型点 raw_index 可能偏移 1~N 根，
    用 l[b]/h[b] 会把结构极值误判为非区间极值（如 001219 锚点 17.10@bar#475
    映射到 raw bar#476）。
    v7.94r（2026-11-15 用户裁定）：running 门语义改为「终1 之后到终2 无更低分型点」；
    v7.94u（2026-11-15 用户裁定）：门顺序定为 running → t1 → dev（详见门体注释）。
    v7.95（2026-11-16 用户裁定）：门序 running → t1 → span(T2-T1>=SPAN_GATE_N=30) → dev；
    running 门极值比较加 RUN_TOL_PCT=5% 容差带。
    v7.95j（2026-11-29 用户裁定）：skip_running=True 时整段跳过 running 门（仅走势端点池使用）。
    """
    best_bar = None
    best_pos = None
    fail_reason = None
    fail_bar = None
    fail_gates = None
    for b, price in sorted(cand, key=lambda x: x[0]):
        t1 = start_pos - (last - b)
        g_t1 = bool(t1 >= t1_min)
        # v7.95-pre 跨度门（SPAN_GATE_N，默认 0=关闭）：终1 距终2 至少 N 根，
        # 防止 T1≈T2 的贴尾巴点当锚点（案例 688533 子链 18.83，仅隔 21 根）。
        g_span = bool(SPAN_GATE_N <= 0 or (T2 - t1) >= SPAN_GATE_N)
        g_dev = bool(dev_pm1(t1, T2) <= DEV_TOL_AUDIT)
        # running 门（v7.94s 2026-11-15 用户裁定）：父链要求终1 是 (起点, 终2) 开区间内
        # 同向分型点的**全局极值**——既不能「终1 之后被破」，也不能是「走势半截的
        # 中途点」，即前半段（起点→终1）同样不得出现更低/更高的分型点。
        # 案例 688327：9.95 之后有 7.25 更低（被破）；10.30 之前有 7.25 更低
        # （中途反弹低点，不是真锚点）；只有 7.25 是全区间最低，唯一有资格。
        # v7.94t：子链是小节点，放宽为只查「终1 之后不破」，前半段不作要求。
        if strict_extreme:
            others = [p for bb, p in cand if bb != b]
        else:
            others = [p for bb, p in cand if bb > b]
        if others:
            # v7.95（2026-11-16 用户裁定）：极值比较加 RUN_TOL_PCT=5% 容差带。
            # 周线笔粒度下，后续小幅更高/更低的笔端点不应否定前一个大级别顶/底
            # （000993：19.99@2021 仅比 19.26@2015 高 3.8%）。
            _rt = RUN_TOL_PCT / 100.0
            if up:
                g_running = bool(price >= max(others) * (1 - _rt))
            else:
                g_running = bool(price <= min(others) * (1 + _rt))
        else:
            g_running = True
        # v7.94u（2026-11-15 用户裁定）：门顺序改为 running → t1 → dev。
        # v7.95（2026-11-16 用户裁定）：t1 之后插入跨度门 span（T2-T1>=SPAN_GATE_N=30）。
        # 形态优先：先判终1 是否有资格当锚点，再看跨度与角度。
        # 各道门 AND 串联，顺序不改变最终选点结果，只决定 fail_reason 归属。
        #
        # TODO(v7.95 待定, 2026-11-15 用户备忘)：待增「终1 不宜贴近终2」的跨度门
        #   T2 - T1 >= N。
        #   案例 688533 子链：pens 池窗口内 6 个 L 型候选，仅 bar#1314(18.83) 三门全过，
        #   但它 T1=142 / T2=163，距终2 只有 21 根——dev=0° 却是贴尾巴的点，不是结构锚点。
        #   其余候选：19.95(t1=85, dev=8°) 超角度且 running 拒；19.68(t1=105, dev=5°)
        #   running 拒（后面 18.83 更低）。
        #   N 取值待全市场 T2-T1 间隔分布统计后确定。
        #   v7.95（2026-11-16 用户裁定）：跨度门启用 SPAN_GATE_N=30；running 门另加
        #   RUN_TOL_PCT=5% 极值容差带（见上方 running 门注释与常量区）。
        # v7.95f（2026-11-27 用户裁定）：删除 fact 起点对 running 的豁免——
        #   起点池身份不得影响锚点池，running 门对所有候选一视同仁。
        # v7.95h：running 门中枢豁免（仅此一处与 v7.95g 不同；zh_ctx=None 时行为不变）
        if not g_running and RUN_ZHONGSHU_EXEMPT and zh_ctx is not None:
            if _zhongshu_exempt(b, last, start_pos, T2, zh_ctx, up):
                g_running = True
                if zh_trace is not None:
                    zh_trace.setdefault("exempt_bars", set()).add(b)
        # v7.95j（2026-11-29 用户裁定）：走势端点池（segseg_daily）取消 running 门。
        #   理由：走势端点 = 线段级走势类型端点，本身已是经过筛选的天然锚点，
        #   running（须为区间极值）是给「全笔端点/段端点」这类未筛选池用的资格门，对本池冗余。
        if skip_running:
            g_running = True
        if not g_running:
            if fail_reason is None:
                fail_reason, fail_bar = "running", b
                fail_gates = (g_running, g_t1, g_dev)
            continue
        if not g_t1:
            if fail_reason is None:
                fail_reason, fail_bar = f"T1<{t1_min}", b
                fail_gates = (g_running, g_t1, g_dev)
            continue
        if not g_span:
            if fail_reason is None:
                fail_reason, fail_bar = f"T2-T1<{SPAN_GATE_N}", b
                fail_gates = (g_running, g_t1, g_dev)
            continue
        if AUDIT_DEV_GATE and not g_dev:
            if fail_reason is None:
                fail_reason, fail_bar = "dev>5", b
                fail_gates = (g_running, g_t1, g_dev)
            continue
        p = last - b
        # 2026-12-03 用户裁定：父层回退「时间靠前优先」（pick="earliest" → 取 pos 最大 = bar 最小），
        #   因 pick="latest" 靠后会把子层起点搞没；区间套内层本就默认 "earliest"，内外层现一致。
        if best_pos is None or (p > best_pos if pick == "earliest" else p < best_pos):
            best_pos, best_bar = p, b
    return best_bar, best_pos, fail_reason, fail_bar, fail_gates


def _nest_chain(
    x: Dict[str, Any],
    pts: List[Tuple[int, str, float]],
    rows: List[Dict[str, Any]],
    last: int,
    zh_ctx: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """B链区间套：同一个起点，外层(起→终2) 与子层跨度同质收敛。

    量法由 NEST_BASE 切换（2026-11-06 用户裁定：默认回退共终点）：
      "common_end"（默认）：To = 起点→终2、Ti = 子链起点→终2；
                            子链起点跌链取 H、涨链取 L；
      "common_start"（保留备用）：To = 起点→终2、Ti = 子链起点→终1
                            （代码即 v1 - anchor_pos）；子链起点跌链取 L、涨链取 H。

    「子链起点」即本函数选出的 anchor（字段 `anchor_pos/anchor_date/anchor_price`，
    字段名为历史命名，语义是**子链起点，不是锚点**）：
    笔端点池内极值，与「外层链起点」（pool_weekly_fact 周线事实池）不是同一个东西。

    ⚠ 术语标准化（2026-11-13 用户裁定）：**锚点 ≡ 终1**，父层锚点=父终1、子层锚点=子终1，
    父子同一定义（否则无法谈结构复制）。本函数的 anchor 是子链**起点**，不得称锚点。

    结构复制点：小结构复制大结构，子链起点必须落在父层**终1 与终2 之间**
    （终2pos < 子链起点pos < 终1pos；即从子链起点到终2 的这一段就是大结构的末段）；
    子链起点池 = 笔端点（调用方传入 pts），
    取「区间内该方向结构最强的那一个」
    （共终点：跌链价最高 / 涨链价最低；共起点：跌链价最低 / 涨链价最高），
    不换点凑数（红线：dev 是验证工具，不是选点工具）。
    收敛判据：子层转动更快、外层更慢，二者必收敛；数值上用 dev_pm1(To, Ti) <= TOL
    检验，Ti >= NEST_MIN_BARS(60) 保证子层跨度够长。
    幅度比 (幅度_外层/幅度_子层) 仅作参考输出（费根鲍姆 α≈2.5029 印证），不参与判定
    （用户 2026-10-31 裁定「幅度只是参考，不是硬性规定」）。

    ⚠ 与终1「子层端点」档不是同一套：该档固定在选点端走共起点语义（决定 v1）；
    本函数作用于**已命中链**、只做第二组角度校验（计入共振、不新增 hits），默认共终点。

    口径分工（2026-11-06 用户裁定，方案 A「口径分层，不动取点」）：
      本函数选的是**子链起点**，点池 = 笔端点，取法与收敛量法都不动；
      「段端点」是对**终1** 的条件（父链/子链的终1），只属于「复制成立」这一级的
      必要条件，不在本函数内判，也不改变这里的子链起点取点与 dev 口径。
      出链（hit）对终1 的要求仍是笔端点，由 rule0 的 r0_term1_legal 管。

    2026-11-01 用户裁定 A：同时算出内层自建链（子链起点→终2 自己的 T1/T2/dev，字段
    `T1/end1_*/dev_inner/inner_ok`）；`inner_ok` 为真时子链起点按独立起点计入共振。
    v7.93o（2026-11-10 终裁）：内层终1 改走与外层同一个池、同一把纯价格尺、同一套硬门，
    并输出两态 `inner_state`（ok / reject，空池=reject）；reject 不计入 inner_ok 与共振记账。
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
    ti_seg = anchor_pos - t2pos            # 区间套起点（锚点）→终2（内层自建链仍用它）
    to = int(x["T2"])                      # 起点→终2
    ti = (v1 - anchor_pos) if common_start else ti_seg   # 共起点：锚点→终1（v1 - anchor_pos）
    dev = dev_pm1(to, ti)   # v7.95w：区间套角度差降级为纯披露，不参与判定
    e2 = rows[last - t2pos]
    e2p = float(e2["h"] if up else e2["l"])
    amp_o = abs(float(x["price"]) - e2p)
    amp_i = (abs(float(x["price"]) - float(p)) if common_start
             else abs(float(p) - e2p))
    # 内层自建链（2026-11-01 裁定 A；v7.93o 改取点；v7.93v 定稿池；v7.94l 改遍历）：
    # 锚点→终2 本身也必须是一条合格链，才允许作为独立链计入 independent_origins。
    # v7.94l（2026-11-14 用户裁定，REQ-021 回退）：子层选点由「形态优先」改为与父层
    #   seg_end1 同一套「遍历」——窗口内逐个过 running → T1>=t1_min → dev<=TOL
    #   三道门，破门就换下一个候选继续试，过门者中取 pos 最大
    #   （pos = 末根 − bar，即 bar 最早）的那一个；不再「极值先定、破门整条子链 reject」。
    #   选点逻辑与父层共用模块级 _scan_end1，两边不再各写一份。
    #   候选池仍唯一 = 笔端点（pts = pens），不换池、不回落；不做撑两层。
    #   窗口极值（inner_extreme_* / inner_tie）降级为纯披露，不再参与选点。
    # 拒因：ok / running / T1<60 / dev>5 / empty_pool（empty_pool 仅指窗口内无同向笔端点）。
    cbar = last - anchor_pos                 # 子层起点 bar
    t2bar = last - t2pos                     # 父层终2 bar
    h = [float(r["h"]) for r in rows]
    l = [float(r["l"]) for r in rows]
    want_i = "H" if up else "L"              # 涨链终1 是高点 H / 跌链终1 是低点 L
    src = h if up else l
    # v7.95v（2026-12-03 用户裁定）：内层终1 池 = seg_lv_daily 直接过滤。
    # 删除段重扫池与空池回落分支：pts 已是 chan.py 成品线段端点，
    # 直接取窗口内同向点即可，不再按笔重新分段。
    inner_src = "seg_lv"
    inner_scan: Optional[Dict[int, Dict[str, Any]]] = None
    cand_b = sorted({(int(pt[0]), float(pt[2])) for pt in pts
                     if pt[1] == want_i and cbar < int(pt[0]) < t2bar},
                    key=lambda x: x[0])
    inner_tie = 0
    pick_b: Optional[int] = None
    if not cand_b:
        # 窗口内没有任何同向笔端点：候选池为空（empty_pool 的唯一含义）
        inner_state, inner_reason = "reject", "empty_pool"
        t1i, dev_i = 0, 999
        end1_date, end1_price = None, None
        ext_bar, ext_date, ext_price = None, None, None
        gate_running = gate_t1 = gate_dev = None
    else:
        # 纯披露：窗口内同向价格极值（同价取 bar 最早），不再参与选点
        ext, at = _extreme_bars(cand_b, up)
        inner_tie = len(at)
        ext_bar = min(at)
        ext_date, ext_price = rows[ext_bar]["d"], float(src[ext_bar])
        # 选点：与父层 seg_end1 共用 _scan_end1（遍历候选 → 三道门 → 取 pos 最大）
        # 2026-12-03 用户裁定：内层走默认 pick="earliest"（pos 最大 = bar 最小 = 最早过门点），
        #   与父层 seg_end1 回退后的 pick="earliest" 一致（不再区分）。
        # v7.96j（2026-12-05 施工单 22 / 用户裁定）：撤销 v7.95m 的 skip_running=True，
        #   子层恢复 running 门（strict_extreme=False = 只查「终1 之后到终2 无更低/更高
        #   分型点」，v7.94t 口径），与父层恢复后的 running 门同标准。
        pick_b, _pick_pos, fail_reason, fail_bar, fail_gates = _scan_end1(
            last, cand_b, cbar, anchor_pos, ti_seg, up, strict_extreme=False,
            zh_ctx=zh_ctx, skip_running=False)
        if pick_b is not None:
            inner_state, inner_reason = "ok", "ok"
            t1i = anchor_pos - (last - pick_b)
            dev_i = dev_pm1(t1i, ti_seg)
            end1_date, end1_price = rows[pick_b]["d"], float(src[pick_b])
            gate_running = gate_t1 = gate_dev = True
        else:
            inner_state = "reject"
            inner_reason = fail_reason or "dev>5"
            t1i, dev_i = 0, 999
            b0 = fail_bar if fail_bar is not None else cand_b[0][0]
            end1_date, end1_price = rows[b0]["d"], float(src[b0])
            gate_running, gate_t1, gate_dev = fail_gates or (False, False, False)
    inner_ok = (inner_state == "ok")
    # v7.95w（2026-12-03 用户裁定）：区间套成立 = 子起点落父末腿内 + 反向极值 + 父子各自成链；
    #   删除 dev_pm1(父T2, 子T2)<=5 内层收敛门（共同终2 已足够）。dev 仅作披露。
    #   Ti>=60 由子链 T1>=60 自动蕴含（T2>T1），无需单列。
    ok = bool(inner_ok)
    return {
        "ok": ok,
        # 收敛量法：common_end（现行）/ common_start（备用回退）——与 NEST_BASE 默认一致
        "base": NEST_BASE,
        "anchor_date": rows[i]["d"],
        "anchor_price": float(p),
        "anchor_pos": anchor_pos,
        "To": to,
        "Ti": ti,
        # v7.93v：子层跨度（子层起点→终2），供验收与前端复核；与 ti_seg 同值
        "T2": ti_seg,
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
        # v7.93y：语义改为「窗口内同向笔端点数」（原为过门候选数），只增不减
        "inner_cands": len(cand_b),
        "inner_tie": inner_tie,
        # v7.93y：窗口极值点（形态先定下来的那个点）与三道门逐项结果（additive 披露）
        "inner_extreme_bar": ext_bar,
        "inner_extreme_date": ext_date,
        "inner_extreme_price": ext_price,
        "inner_gate": {"running": gate_running, "t1": gate_t1, "dev": gate_dev},
        # v7.95v：内层终1 来源池 = seg_lv_daily（线段端点池）
        "src_pool": inner_src,
        # v7.95v：inner_scan 恒 None（旧段重扫证据字段保留，兼容下游读取）
        "inner_scan": (inner_scan or {}).get(int(pick_b)) if pick_b is not None else None,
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


def _a_scale(price: float, up: bool) -> Optional[float]:
    """A链价格刻度（周期一·趋势）：与 num_evid.solve_segment L124 的 tq 同口径。

    lf6_core.tq（L51-54）涨跌同式：T_A = 50(√(4C+1)+1)，不分涨跌；
    C 为起点不复权极限价，归一化同 _c_scale（C>100 ÷100、C<1 ×100）。
    A链对比 C链：开方内是 +1 而非 −3，刻度更大（走势级价格锚点）。
    up 参数保留与 _c_scale 签名对称，但不参与计算（tq 涨跌同式）。
    """
    c = float(price)
    if c <= 0:
        return None
    if c > 100.0:
        c /= 100.0
    elif c < 1.0:
        c *= 100.0
    v = 4.0 * c + 1.0
    if v <= 0:
        return None
    return 50.0 * (math.sqrt(v) + 1.0)


def _achain(x: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A链判定（趋势价格刻度，对齐 num_evid.solve_segment L124-128）。

    起点极限价的 A 链刻度 T_A 对 **T2+1**（num_evid 用 span+1，此处 T2=span）比 LF6D，
    dev_pm1 ≤ TOL 即 A链成立；成立项由 build_resonance_points 计入 chains/min_dev。
    A链与 C链互斥（趋势→A、盘整→B/C），本函数对全部 hit 都算，由形态判定决定采纳。
    """
    tp = _a_scale(float(x["price"]), bool(x["up"]))
    if tp is None:
        return None
    t2 = int(x["T2"])
    dev = dev_pm1(tp, t2 + 1)  # num_evid: T2+1（span+1）
    return {"ok": bool(dev <= TOL), "T_scale": round(tp, 2), "T2": t2 + 1, "dev": dev}


def _amorph(rows: List[Dict[str, Any]], x: Dict[str, Any],
            cache: Dict[Tuple[int, int, str], Dict[str, Any]],
            bio: Optional[List[Tuple[int, str, float]]] = None,
            level: Optional[str] = None) -> Dict[str, Any]:
    """A链形态门（R4 2026-12-11：笔级判形态；2026-12-14 用户裁定：按链起点级别各判各的）。

    2026-12-17 用户裁定：形态判定直接用数字层 chan_struct.classify_segment 自带的
    「类型 / 依据」（趋势/盘整 + 触及判定），不再自设 _merge_cens_ext + _judge_trend 门槛。

    2026-12-18 用户裁定（v7.97g，选项 A）：A 链形态门统一从**走势级 segseg** 起判，
    不再按 start_label 选线段级；只有该级别 0 中枢才按 segseg → seg → bi 递降。
    688007 43.60→7.39 子链·D1·seg_lv 原按线段级判出 2 中枢 [27.81,39.0]/[14.26,16.5]
    放行趋势，但走势级只有 1 中枢 [14.45,31.30] → 盘整，A 链应拦下。
    002864 42.88→17.80 走势级 0、线段级 0 → 降笔级 3 中枢 → 趋势（不变）。

    level 显式传入时以传入为准（R9 的 ac["seg_otype"] 专门取线段级形态做父子共振复核）。
    level="bi"（历史口径）：仅在显式传参时生效，仅保留兼容。
    300617 91.38→22.50 笔级能凑出两个不重叠中枢（74.28~89.28 / 25.03~66.18），
    线段级只有 1 个（21.59~52.48）⇒ 盘整，不进 A 链。

    x: hit 链，取 price/up/pos（lo 优先用 pos，修 2026-12-11 bad_span bug）/T2，
       以及起点级别身份字段 start_label / tag。
       cache 按 (起点bar, 终2bar, level) memoize。
    """
    from p21_engine.chan_struct import classify_segment  # 延迟导入（对齐 L1392 用法）
    _auto = level is None
    if _auto:
        level = "segseg"
    last = len(rows) - 1
    lo = last - int(x["pos"]) if "pos" in x else last - int(x["v1"])
    hi = lo + int(x["T2"])
    if lo < 0 or hi <= lo or hi > last:
        return {"otype": None, "why": "bad_span", "cens": 0}

    def _judge(lv: str) -> Dict[str, Any]:
        key = (lo, hi, lv)
        r = cache.get(key)
        if r is None:
            info = classify_segment(rows, lo, hi, bio=bio, level=lv)
            cens = info["中枢"] or []
            r = {"otype": info["类型"], "why": info["依据"], "cens": len(cens),
                 "zd_zg": [(round(c["zd"], 2), round(c["zg"], 2)) for c in cens]}
            cache[key] = r
        return r

    r = _judge(level)
    # 退回规则（用户 2026-12-14 裁定）：只有「该级别一个中枢都没有」才退回下一级——
    # 有中枢（哪怕 1 个）说明该级别结构已成型、只是没走出趋势，按盘整判，不降级。
    # 递降链 segseg → seg → bi：600859 79.19 走势级 0 中枢 → 线段级 3 中枢趋势；
    # 300617 74.00 走势级 0、线段级 0 → 笔级 2 中枢趋势；
    # 300617 91.38 线段级 1 中枢 → 不降级 → 盘整（不进 A 链）。
    if _auto:
        _chain = ["segseg", "seg", "bi"]
        try:
            _i = _chain.index(level)
        except ValueError:
            _i = len(_chain) - 1
        while r["otype"] != "趋势" and r["cens"] == 0 and _i + 1 < len(_chain):
            _i += 1
            _lv = _chain[_i]
            _r2 = _judge(_lv)
            r = {"otype": _r2["otype"], "why": _r2["why"], "cens": _r2["cens"],
                 "zd_zg": _r2["zd_zg"], "level_used": _lv,
                 "fallback": "%s 中枢0→%s" % (level, _lv)}
            level = _lv
    return r


# ============================================================
# 增量状态机：Chain-Snapshot（v7.95p+）
# ============================================================
@dataclasses.dataclass
class ChainSnapshot:
    """单链状态快照，用于跨交易日复用终 2 缓存。

    t2_state: "LOCKED" / "DRIFTING" / None(首次全量)
    t2pos:    上次计算得到的终 2 pos（全局 bar 坐标）
    last_extreme: LOCKED 时最后一次确认的极值价格（上界/下界）
    """
    t2_state: str = "DRIFTING"
    t2pos: Optional[int] = None
    last_extreme: float = 0.0


# 快照缓存：(code, asof) → {chain_key → ChainSnapshot}
# chain_key 由 run() 调用方在 P1/P2 循环中按需构造（如 "P1_sell" / "P2_123" 等）
# 缓存生命周期：与 scan_stream 同进程；跨进程不持久化（避免脏读旧缓存）
# 2026-12-01 P1：键值加 K 线指纹，防止同进程内跨 asof 复用旧快照（回补/翻窗口场景）
# 结构：code -> (fingerprint, {chain_key: ChainSnapshot})
_snapshot_cache: Dict[str, Tuple[Any, Dict[str, ChainSnapshot]]] = {}


def _snapshot_fingerprint(want_end: Any, rows: List[Dict[str, Any]]) -> Tuple[str, int, str]:
    """T2 快照复用指纹：结算日 + 根数 + 末根日期。任一变化即视为不同数据，丢弃旧快照。"""
    last = rows[-1] if rows else {}
    return (str(want_end or ""), len(rows), str(last.get("d") or last.get("date") or ""))


def _snaps_to_raw(snaps: Dict[str, ChainSnapshot]) -> Dict[str, Dict[str, Any]]:
    """P2：ChainSnapshot → 可 JSON 序列化的 raw 形态（随结果缓存落盘）。"""
    return {
        str(k): {
            "t2_state": str(v.t2_state or ""),
            "t2pos": v.t2pos,
            "last_extreme": float(v.last_extreme or 0.0),
        }
        for k, v in snaps.items()
    }


def _raw_to_snaps(raw: Any) -> Dict[str, ChainSnapshot]:
    """P2：raw → ChainSnapshot（命中结果缓存时回灌）。坏条目跳过，绝不抛异常。"""
    out: Dict[str, ChainSnapshot] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if not isinstance(v, dict):
            continue
        try:
            t2pos = v.get("t2pos")
            out[str(k)] = ChainSnapshot(
                t2_state=str(v.get("t2_state") or "DRIFTING"),
                t2pos=(int(t2pos) if t2pos is not None else None),
                last_extreme=float(v.get("last_extreme") or 0.0),
            )
        except (TypeError, ValueError):
            continue
    return out


# ---- 磁盘快照库（第三步 1/4：把 T2 状态机从「进程内」扩到「跨进程 / 跨交易日」）----
# 只做持久化与指纹校验，不改任何判定口径；默认关闭，验证通过后再默认开启。
# 文件：data/chain_snapshots/{code}_{window}.json
# 复用条件（全部满足才复用，否则返回空 dict ⇒ 全量重算）：
#   ① v/code/window 一致；② 起点日（rows[0]）未变；③ 旧末根日能在当前 rows 同一位置对上；
#   ④ 新增根数 0～SNAP_DISK_MAX_GAP（缺口更大说明中间漏了交易日，必须重算）。
SNAP_DISK_MAX_GAP = 1
_SNAP_STATS: Dict[str, int] = {
    "disk_load": 0, "disk_hit": 0, "disk_miss": 0, "disk_save": 0, "locked_reuse": 0,
}


def _snap_disk_enabled() -> bool:
    return os.environ.get("CHANLUN_SNAP_DISK", "0") == "1"


def _snap_disk_root() -> Path:
    """快照根目录：CHANLUN_SNAP_DIR 可覆盖（测试用临时目录），默认 data/chain_snapshots。"""
    root = os.environ.get("CHANLUN_SNAP_DIR")
    return Path(root) if root else (DATA_DIR / "chain_snapshots")


def _snap_stats_snapshot() -> Dict[str, int]:
    return dict(_SNAP_STATS)


def _snap_disk_path(code: str, window: int) -> Path:
    safe = re.sub(r"[^0-9A-Za-z_.-]", "_", str(code))
    return _snap_disk_root() / f"{safe}_{int(window)}.json"


def _shift_snaps(snaps: Dict[str, ChainSnapshot], delta: int) -> Dict[str, ChainSnapshot]:
    """把快照的 t2pos 从「旧末根坐标」平移到「当前末根坐标」（delta = 新增根数）。

    t2pos 语义是「距末根的距离」：数组整体右移 delta 根后，同一条 bar 的 pos 要 +delta，
    否则 n-1-t2pos 会指到错误的 bar。返回新对象，不修改入参。
    """
    if not delta:
        return {str(k): ChainSnapshot(v.t2_state, v.t2pos, v.last_extreme)
                for k, v in snaps.items()}
    out: Dict[str, ChainSnapshot] = {}
    for k, v in snaps.items():
        pos = v.t2pos
        out[str(k)] = ChainSnapshot(
            t2_state=v.t2_state,
            t2pos=(int(pos) + int(delta) if pos is not None else None),
            last_extreme=v.last_extreme,
        )
    return out


def _snap_disk_load(code: str, window: int, rows: List[Dict[str, Any]]) -> Dict[str, ChainSnapshot]:
    """读上一交易日 chain 快照；任一指纹不符即返回空（绝不抛异常进扫描主流程）。"""
    if not _snap_disk_enabled() or not rows:
        return {}
    _SNAP_STATS["disk_load"] += 1
    path = _snap_disk_path(code, window)
    try:
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        _SNAP_STATS["disk_miss"] += 1
        return {}
    if not isinstance(doc, dict) or doc.get("v") != 1:
        _SNAP_STATS["disk_miss"] += 1
        return {}
    try:
        if str(doc.get("code")) != str(code) or int(doc.get("window") or 0) != int(window):
            _SNAP_STATS["disk_miss"] += 1
            return {}
        old_n = int(doc.get("bars") or 0)
    except (TypeError, ValueError):
        _SNAP_STATS["disk_miss"] += 1
        return {}
    delta = len(rows) - old_n
    if delta < 0 or delta > SNAP_DISK_MAX_GAP:
        _SNAP_STATS["disk_miss"] += 1
        return {}
    if str(rows[0].get("d") or "") != str(doc.get("first_date") or ""):
        _SNAP_STATS["disk_miss"] += 1
        return {}
    if old_n > 0 and str(rows[old_n - 1].get("d") or "") != str(doc.get("last_date") or ""):
        _SNAP_STATS["disk_miss"] += 1
        return {}
    snaps = _raw_to_snaps(doc.get("chains"))
    if delta:
        # t2pos 是「距末根的距离」：K 线整体右移 delta 根后同一条 bar 的 pos 同步 +delta。
        # 不做这一步，跨日后 LOCKED 复用会指到错误 bar（n-1-t2pos 落到旧坐标）。
        snaps = _shift_snaps(snaps, delta)
    if snaps:
        _SNAP_STATS["disk_hit"] += 1
    else:
        _SNAP_STATS["disk_miss"] += 1
    return snaps


def _snap_disk_save(code: str, window: int, asof: Any,
                    rows: List[Dict[str, Any]], snaps: Dict[str, ChainSnapshot]) -> None:
    """写本轮 chain 快照（原子替换）；失败静默跳过，绝不影响扫描。"""
    if not _snap_disk_enabled() or not rows or not snaps:
        return
    doc = {
        "v": 1,
        "code": str(code),
        "window": int(window),
        "asof": str(asof or ""),
        "bars": len(rows),
        "first_date": str(rows[0].get("d") or ""),
        "last_date": str(rows[-1].get("d") or ""),
        "chains": _snaps_to_raw(snaps),
    }
    path = _snap_disk_path(code, window)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
        tmp.replace(path)
        _SNAP_STATS["disk_save"] += 1
    except (OSError, TypeError, ValueError):
        pass


def _term2_bar(rows: List[Dict[str, Any]], start_bar: int, up: bool, snapshot: Optional[ChainSnapshot] = None) -> Tuple[Optional[int], str, float]:
    """终2 的 bar 下标（v7.94a = REQ-032 口径）。

    2026-11-12 用户裁定：终2 = 起点之后、最近 WIN30(30) 根内的同向极值 bar
    （跌链 low 最低 / 涨链 high 最高，并列取最早）；不取全史、不取 400 根。
    起点前移进入最近 30 根时，窗口收窄为 (起点, 末根]，仍以起点为下界。
    返回 None = 起点之后没有可用 bar（该向不出链）。
    V4 回切：TERM2_START=="bar400" 时恢复旧口径（近 400 根同向极值）。
    """
    n = len(rows)
    # v7.96（2026-11-16 用户裁定）：bar400 口径同样必须以起点为下界。
    #   原 `max(0, n-400)` 允许终2 落在起点之前，300444 起点 bar#2532(2026-03-05) 的终2
    #   被取成 bar#2314(2025-04-09, 5.86)，早于起点 218 根 → 链条反向，必然 0 出链。
    #   收窄为 max(start_bar+1, n-400) 后，终2 取 (起点, 末根] 内极值 = 6.81@bar#2693，
    #   与用户坐标一致（T2=161）。000993 等起点远早于 400 根窗口的链不受影响。
    lo = max(start_bar + 1, n - 400) if TERM2_START == "bar400" else max(start_bar + 1, n - WIN30)
    if snapshot and snapshot.t2_state == "LOCKED" and snapshot.t2pos is not None:
        # 复用前提：旧终2 bar 仍落在当前窗口 (起点, 末根] 内。窗口随交易日右移，
        # 旧终2 一旦被挤出下界 lo，再返回它就会取到窗口外极值 ⇒ 退回重算。
        _tb = n - 1 - int(snapshot.t2pos)
        if _tb >= lo:
            last_bar = rows[-1]
            curr_ext = last_bar["h"] if up else last_bar["l"]
            if (up and curr_ext <= snapshot.last_extreme) or (not up and curr_ext >= snapshot.last_extreme):
                _SNAP_STATS["locked_reuse"] += 1
                return (_tb, "LOCKED", snapshot.last_extreme)
    if lo >= n:
        return None, "DRIFTING", 0.0
    if up:
        t2bar = max(range(lo, n), key=lambda i: rows[i]["h"])
        extreme = rows[t2bar]["h"]
    else:
        t2bar = min(range(lo, n), key=lambda i: rows[i]["l"])
        extreme = rows[t2bar]["l"]
    
    state = "LOCKED" if t2bar < (n - 1) else "DRIFTING"
    return t2bar, state, extreme


def _fractal_confirmed(rows: List[Dict[str, Any]], bar: int, up: bool) -> bool:
    """终2 分型确认（2026-11-27 口径，裸 K）：右侧必须出现完全突破包含关系的 K 线。

    跌链(up=False, 底分型)：存在 j>bar 使 low[j] > low[bar] 且 high[j] > high[bar]
    涨链(up=True, 顶分型)：存在 j>bar 使 high[j] < high[bar] 且 low[j] < low[bar]
    bar 为最后一根 → False（右侧无数据）。
    口径说明：不做合并 K 线处理，直接比较原始 h/l（施工单未要求包含关系预处理）。
    """
    n = len(rows)
    if bar >= n - 1:
        return False
    hb = float(rows[bar]["h"])
    lb = float(rows[bar]["l"])
    if up:
        return any(float(rows[j]["h"]) < hb and float(rows[j]["l"]) < lb
                   for j in range(bar + 1, n))
    return any(float(rows[j]["l"]) > lb and float(rows[j]["h"]) > hb
               for j in range(bar + 1, n))


def _build_two_level_edges(father_chains: List[Dict[str, Any]],
                           son_chains: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """v7.94a（REQ-032）：父子边（同票内配对，D1 / D3-b 各一条）。

    只做两两配对：父链必须在本票 father_chains 里、子链必须共享父链终2；
    dev_diff = |父 dev - 子 dev|，仅披露，不参与任何判定。
    """
    fmap = {(int(f["pos"]), int(f["v1"]), int(f["t2pos"])): f for f in father_chains}
    out: List[Dict[str, Any]] = []
    for s in son_chains:
        key = (int(s.get("father_pos", -1)), int(s.get("father_v1", -1)),
               int(s["t2pos"]))
        f = fmap.get(key)
        if f is None:
            continue
        out.append({
            "father_pos": key[0], "father_v1": key[1],
            "son_pos": int(s["pos"]), "son_v1": int(s["v1"]),
            "t2pos": key[2], "pc_basis": s.get("pc_basis"),
            "dev_diff": abs(int(f.get("dev") or 0) - int(s.get("dev") or 0)),
        })
    return out


def analyze(rows: List[Dict[str, Any]], window: int = WIN30,
            code: Optional[str] = None,
            listing: Optional[Dict[str, str]] = None,
            bundle: Optional[Dict[str, Any]] = None,
            seg_resume: Optional[List[Dict[str, Any]]] = None,
            snapshots: Optional[Dict[str, ChainSnapshot]] = None) -> Optional[Dict[str, Any]]:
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
    # v7.94m：单票池预计算（日段/周段/事实点/笔端点各算一次），P1 起点池、P1 终1 池、
    # P2 子起点池、区间套锚点池全部从这一份取，不再各自调生产者重复计算。
    _pool_stats: Dict[str, Any] = {}
    if bundle is not None:
        # v7.94m：外部传入的池预计算结果（来自分块缓存或调用方复用），rows/asof 由调用方保证
        _bundle = bundle
    else:
        _bundle = origin_pool.build_bundle(rows, code=code, listing=listing, stats=_pool_stats,
                                           seg_resume=seg_resume if SEG_INCREMENTAL else None)
    _pens = list(_bundle["pens"])   # rule0 入参，保留（第 0 号规则仍按笔序列验端点）
    # v7.97a：A 链形态门共享缓存（键=(起点bar, 终2bar)）+ 共享笔序列（v7.97a 裁决 5）。
    #   _bio_for_amorph 是 analyze 作用域内懒算的一份 pens(rows)，命中判定与披露处共用同一份，
    #   不跨票、不落 struct_cache。pens 是纯函数，复用不改变任何输出；k=1 时与原状完全等价。
    _acache: Dict[Tuple[int, int], Dict[str, Any]] = {}
    _bio_cache: Optional[List[Tuple[int, str, float]]] = None

    def _bio_for_amorph() -> Optional[List[Tuple[int, str, float]]]:
        nonlocal _bio_cache
        if _bio_cache is None:
            import chan_struct as _cs
            _bio_cache = _cs.pens(rows)
        return _bio_cache
    # v7.95d REQ-D（2026-11-24 用户裁定）：起点池与主/次级标签依据共用；单票只算一次。
    # v7.96e（2026-12-04 用户裁定）：起点池主来源改为 chan segseg 走势首尾两端点
    # （bundle["segseg_primary"]，src=="segseg_end"），并与三事实点并池；
    # 本函数仍是 hit 成立的唯一起点来源，seg_daily 只用于 P2 候选披露。
    # 父层不回退；子层无链回退 segseg_daily 的 secondary 点（仅 T2<RECENT_CHAIN_T2），
    # 见 analyze 内「子层票级回退」段。
    _seg_all_cache: List[Dict[str, Any]] = []

    def _seg_all_points() -> List[Dict[str, Any]]:
        """起点池主来源（v7.96e，2026-12-04 用户裁定）。

        口径：
          · 起点池 = **走势首尾两端点**（chan segseg_end）+ 三事实点（fact_，由调用方并池）。
            默认读 bundle["segseg_primary"]（build_bundle 只保留 segseg_structure 中
            src=="segseg_end" 的点，字段原样：bar/price/type/src/level/tier）。
          · 开关 CHANLUN_START_POOL_MODE="er" 时回退 endpoint_rules.seg_points（v7.96d 旧口径）；
            默认 "chan_segseg"。
          · 旧池缓存缺 segseg_primary 时回退 bundle["segseg_daily"] 中 src 对应 segseg_end
            的点（seg_points_daily_segseg 已把 src 映射为 "segseg_daily"），不抛异常。
          · 父层不回退：起始池只此一份；本票 hits 为空时另走子层票级回退
            （segseg_daily 的 tier=="secondary" 点，仅保留 T2<RECENT_CHAIN_T2 的链）。
          · seg_primary（= 线段端点 seg_level_points 结果，4.45 口径）供子层锚点池/其它用途，
            **不用于起点池**（与 seg_lv_daily 同一 list）。
        输出契约不变：{bar,type,price,pos,src:"seg_all",srcs:["seg_all"],level:"daily"}，
        同 bar 去重（保留第一条）。
        """
        if not _seg_all_cache:
            _nseg = len(_bundle["rows"]) if _bundle else len(rows)
            if _START_POOL_MODE == "er":
                _sp, _ = endpoint_rules.seg_points([tuple(p) for p in _pens])
                _raw_pts = [{"bar": int(q["bar"]), "type": q["type"],
                             "price": float(q["price"])} for q in _sp]
            else:
                _raw_pts = _bundle.get("segseg_primary")
                if _raw_pts is None:
                    # 旧缓存兼容：segseg_daily 的 src 已被映射，"segseg_daily" 即 segseg_end
                    _raw_pts = [q for q in (_bundle.get("segseg_daily") or [])
                                if q.get("src") in ("segseg_end", "segseg_daily")]
            _seen_bar: set = set()
            for _q in _raw_pts:
                _b = int(_q["bar"])
                if _b in _seen_bar:
                    continue
                _seen_bar.add(_b)
                _seg_all_cache.append({"bar": _b, "type": _q["type"],
                                       "price": float(_q["price"]),
                                       "pos": _nseg - 1 - _b,
                                       "src": "seg_all", "srcs": ["seg_all"],
                                       "level": "daily"})
        return _seg_all_cache
    # v7.95h：中枢豁免上下文（段端点序列，含 gap 端点）。
    # v7.96f（review 修复 M1）：改用独立的 ER 段端点缓存（endpoint_rules.seg_points），
    #   与起点池（_seg_all_points → segseg_primary）解耦，口径回到 v7.96d 及以前；
    #   只有「起点池」用途才走 segseg_primary。
    _zh_seg_cache: List[Dict[str, Any]] = []

    def _zh_seg_points() -> List[Dict[str, Any]]:
        if not _zh_seg_cache:
            _sp, _ = endpoint_rules.seg_points([tuple(p) for p in _pens])
            for _q in _sp:
                _zh_seg_cache.append({"bar": int(_q["bar"]),
                                      "price": float(_q["price"])})
        return _zh_seg_cache

    _zh_ctx_cache: Dict[str, Any] = {}
    
    # [Observation Mode] 快照差异记录，仅在 analyze 内部作用域有效
    _observation_diffs: List[Dict[str, Any]] = []

    def _zh_ctx() -> Dict[str, Any]:
        if not _zh_ctx_cache:
            _zh_ctx_cache.update({
                "rows": rows,
                "segpts": [(int(q["bar"]), float(q["price"])) for q in _zh_seg_points()],
            })
        return _zh_ctx_cache
    # 方案 B（2026-11-05 用户裁定）：并池是唯一决定 hit 的起点来源。
    # 并池 = 日段端点 ∪ 周段端点 ∪ {上市首日, 全史最高, 全史最低}；
    # 周段点已回落到「产生周极值的那根日线 bar」并取该 bar 的 h/l，入池后一律只认日线坐标。
    # 入池之后（终1/终2/T1/T2/dev/chain_count/independent/命中/排序/展示）周线时间不再参与。
    _pool = origin_pool.origin_pool(rows, code=code, listing=listing, stats=_pool_stats,
                                    bundle=_bundle)
    # 2026-11-05 用户裁定（F）：起点池只用周线端点（src 含 seg_weekly 的点，含其与日段/事实的
    # 组合），fact_listing / fact_high / fact_low 及纯事实组合不再当起点；锚点池（终1）不受影响。
    # 2026-11-06 用户裁定（J）：起点池 = 周线端点 ∪ 三个事实点——保留 src 含 seg_weekly 的点，
    # 以及 src 含 fact_ 的点（fact_listing / fact_high / fact_low）；纯 seg 继续排除。
    # v7.99（2026-11-16 用户裁定）：起点池回退为**周线笔**端点（pens_weekly），
    # 周线段端点（seg_weekly / seg_weekly_strict）不再当起点。事实点照旧。
    if START_SOURCE == "pool_weekly":
        _pool = [p for p in _pool if "pens_weekly" in (p.get("src") or "")]
    elif START_SOURCE == "pool_weekly_fact":
        _pool = [p for p in _pool
                 if "pens_weekly" in (p.get("src") or "") or "fact_" in (p.get("src") or "")]
    elif START_SOURCE == "pool_seg_weekly_fact":
        # 2026-11-18 用户裁定：起点 = 周线段端点 ∪ 三事实点（周线笔与纯日段不入起点）。
        _pool = [p for p in _pool
                 if "seg_weekly" in (p.get("src") or "") or "fact_" in (p.get("src") or "")]
    elif START_SOURCE == "pool_seg_all_fact":
        # 2026-11-24 用户裁定（REQ-D）：父层起点池 = 日线段端点全集 ∪ 三事实点。
        # 实证依据：v7.95c 下 27 条「周笔远古起点→中途→2024 底」超长链（T1 中位 1346 bar）
        # 全是中级走势的次级起点，用户复盘判定应整体排除；换成段端点全集后它们自然出池。
        # 段端点全集 = seg_points 全部端点（confirmed / gap_confirmed / 尾部未确认），同 bar 去重。
        _pool = [p for p in _pool if "fact_" in (p.get("src") or "")]
        # v7.95e（REQ-E，2026-11-24 用户裁定方案 A）：段端点全集点是**外挂**入池的，origin_pool
        # 的 merge_pool 不认识它；同一根 bar 上「事实点（已被合并成 seg+pens_weekly+fact_high）」
        # 与「seg_all 点」会并存 → 同一物理起点跑出两条同坐标父链（hits / chain_count 双记）。
        # 按 (bar, type) 撞库：命中已有池成员则只把 seg_all 并入其 srcs/src 做来源披露，不再单独入池。
        _pool_key = {(int(p["bar"]), str(p["type"])): p for p in _pool}
        for _q in _seg_all_points():
            _k = (int(_q["bar"]), str(_q["type"]))
            _hit = _pool_key.get(_k)
            if _hit is None:
                _pool.append(_q)
                _pool_key[_k] = _q
                continue
            _srcs = list(_hit.get("srcs") or [])
            if "seg_all" not in _srcs:
                _srcs.append("seg_all")
                _hit["srcs"] = _srcs
                _s = str(_hit.get("src") or "")
                if "seg_all" not in _s:
                    _hit["src"] = (_s + "+seg_all") if _s else "seg_all"
    elif START_SOURCE == "pool_seg_daily_fact":
        # 2026-11-23 REQ-C② 用户裁定：父层起点池整体换「走势类型两端点 ∪ 三事实点」。
        # 按 srcs 精确元素过滤（日段端点 src=="seg"；周线段 src=="seg_weekly" 不得混入），
        # 不能按字符串包含（"seg_weekly" 包含子串 "seg"）。
        _pool = [p for p in _pool
                 if "seg" in (p.get("srcs") or []) or any(s.startswith("fact_") for s in (p.get("srcs") or []))]
    _pool_h = [p for p in _pool if p.get("type") == "H"]
    _pool_l = [p for p in _pool if p.get("type") == "L"]
    if not _pool_h or not _pool_l:
        return {"N": n, "first": d[0], "last": d[-1], f"hits{window}": [],
                "_pens": _pens, "observed": [], "pool_stats": _pool_stats}

    # v7.94a（REQ-032）：终2 不再是「全票一个值」，改由 run() 按起点调用
    # _term2_bar(rows, 起点bar, up) 逐条计算（起点之后、最近 30 根内同向极值）。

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

    # ---- v7.93z4（2026-11-11 用户裁定 REQ-026）：seg_end1 按 span 用 SEG1_POOL_P1 / P2 常量选池 ----
    # 池：P1（长链）默认 segseg_daily 走势端点；P2（短链）默认 pens 笔端点；分支见 seg_end1。
    # 注：SEG1_POOL 不参与 seg_end1 选点，仅服务 _seg_end1_cands 的子层 v1_check。
    # 窗口：起点 bar < 终1 bar < 终2 bar（开区间）。终点2 仍走 _term2_bar 的 bar400。
    # v7.93z2 顺序（REQ-024，与区间套内层同一把尺子「形态优先、门槛不换点」）：
    #       ① 候选 = 池窗口同向点（日线段端点）；
    #       ② 先在候选内取同向价格极值（跌链最低 l / 涨链最高 h，同价取 bar 最早，EPS=0.0）；
    #       ③ 再对这**一个点**依次判 running（跌链 l[b] <= min(l[起点..b]) / 涨链镜像，EPS=0.0）
    #          → T1>=NEST_MIN_BARS(60) → dev<=DEV_TOL_AUDIT(5，含 5)；
    #       ④ 破任何一道门 = 该链终1 不存在（整链不成立），不退到下一个幸存者、不换点。
    # 六档表（区间最低 / 年低 / aw / 子层端点）整表下线，语义收敛为这一条路径。
    _seg_daily_cache: Dict[str, List[int]] = {}

    def _seg_daily_of(tp: str) -> List[int]:
        """日线段端点 bar（升序），按 type 缓存。v7.94m 起读 bundle，不再重复调生产者。"""
        if tp not in _seg_daily_cache:
            _seg_daily_cache[tp] = sorted({int(p["bar"]) for p in _bundle["seg_daily"]
                                           if p.get("type") == tp})
        return _seg_daily_cache[tp]

    # v7.95c：日线确认层（走势类型聚合前的已确认段端点全集），懒算一次。
    #   定义 = endpoint_rules.feature_seq_confirm / legal_sets：特征序列三元素分型
    #   （左确认笔 j-2 / 本笔 j / 右确认笔 j+2）+ actual_break，只留 confirmed /
    #   gap_confirmed；尾段回填补出的占位端点不在其中。同 bar 去重。
    _confirm_pool: Dict[str, List[Dict[str, Any]]] = {}

    def _seg_daily_confirm_all() -> List[Dict[str, Any]]:
        if "pts" not in _confirm_pool:
            _sp, _ = endpoint_rules.seg_points([tuple(p) for p in _bundle["pens"]])
            _seen: set = set()
            _out: List[Dict[str, Any]] = []
            for _q in _sp:
                if _q.get("kind") not in ("confirmed", "gap_confirmed"):
                    continue
                _b = int(_q["bar"])
                if _b in _seen:
                    continue
                _seen.add(_b)
                _out.append({"bar": _b, "type": _q["type"], "price": float(_q["price"])})
            _confirm_pool["pts"] = _out
        return _confirm_pool["pts"]

    # v7.95d（2026-11-25 用户裁定）：fact 起点（上市首日/全史最高/全史最低）是天然结构点，
    # 豁免形态门。预计算三事实点的 bar 集合，供 run() 内换池与 father_chains 豁免 gate。
    _fact_bars = {int(p["bar"]) for p in _bundle.get("fact", [])}

    def seg_end1(up: bool, start: int, c: int, t2pos: Optional[int],
                 pool_kind: str, t1_min: int = NEST_MIN_BARS,
                 force_strict: bool = False,
                 skip_running: bool = False,
                 zh_trace: Optional[Dict[str, Any]] = None,
                 ) -> tuple[str, int, Optional[int], str, Optional[int]]:
        """终1 取点（v7.94a = REQ-032）：按级别分池，形态优先、门槛不换点。

        池（pool_kind）："seg_weekly" = 周线段端点（保留可切回）；
                        "segseg_daily" = 走势端点（线段级走势类型端点，P1 父链，v7.95i 定稿；
                                         v7.95j 起本池**跳过 running 门**——天然锚点无需资格门）；
                        "seg_daily_confirm" = 日线确认层（P1 父链旧口径，v7.95f，保留可切回）；
                        "seg_primary" = 线段端点池（P2 子链长链档，v7.96e 正式名；seg_lv_daily 为别名）；
                        "pens_weekly" = 周线笔端点（v7.94o 旧口径，已废弃）；
                        "seg_daily" = 日线段端点（P2 子链旧口径）；
                        "pens" = 笔端点（P2 子链 v7.93z3 口径，保留可切回）。
        窗口 (起点bar, 终2bar) 开区间；终2 由调用方传入（P1 逐链按起点算，P2 与父链共享）。
        其余（遍历取最早过门 / running→t1→dev / 破门不换点）与 v7.94u 一致。

        返回 (档名, 终1 pos, 段A 越界 bar, 拒因, 极值 bar)。
        拒因按门分列：ok / no_t2 / empty_pool / running / T1<60 / dev>5；
        empty_pool 仅指窗口内无同向池点（池内为空），与「有极值但破门」分开。
        """
        t2bar = last - t2pos
        want = "H" if up else "L"
        # v7.94n：候选统一带 (bar, price)，running 门用分型价格而非 raw bar 的 h/l
        if pool_kind == "seg_weekly":
            pool_src, nm_ok = _bundle["seg_weekly"], "周线段端点池"
            cand = _pool_cands_in_window(pool_src, want, c, t2bar)
        elif pool_kind == "pens_weekly":
            pool_src, nm_ok = _bundle["pens_weekly"], "周线笔端点池"
            cand = _pool_cands_in_window(pool_src, want, c, t2bar)
        elif pool_kind == "pens":
            pool_src, nm_ok = _bundle["pens"], "笔端点池"
            cand = _pool_cands_in_window(pool_src, want, c, t2bar, tup=True)
        elif pool_kind == "seg_daily_confirm":
            # v7.95c：日线确认层（已确认段端点全集，走势类型聚合前）
            pool_src, nm_ok = _seg_daily_confirm_all(), "日线确认层池"
            cand = _pool_cands_in_window(pool_src, want, c, t2bar)
        elif pool_kind in ("seg_primary", "seg_lv_daily"):
            # v7.95u：线段端点池（线段 + 真极值修正 + 假收口缺口合并；形态 (bar,type,price)，无 tier）。
            #   v7.96e 起正式名 seg_primary（4.45 结构点口径），seg_lv_daily 为同名别名（同一 list）。
            #   仅 P2 子链长链档（T2>=RECENT_CHAIN_T2）在 CHANLUN_SON_LONG_SEGLV=1 时启用；
            #   门槛（t1_min / running / span / dev）与其它池完全一致，不做特殊放行。
            pool_src = _bundle.get("seg_primary") or _bundle.get("seg_lv_daily") or []
            nm_ok = "线段端点池"
            cand = _pool_cands_in_window(pool_src, want, c, t2bar, tup=True)
        elif pool_kind == "segseg_daily":
            # v7.95i（2026-11-29 用户裁定）：走势端点池 = 线段级走势类型端点（父层锚点）。
            #   来源 origin_pool.seg_points_daily_segseg：笔→线段→segseg（chan.py CSegListChan），
            #   端点取价用区间真极值（3.04/7.43 等大级别拐点）。
            #   v7.95j：终1 池只取 tier=="primary"（走势端点）；secondary（线段端点，如 300075 的 10.40）
            #   是次级锚点，不进终1 候选，避免池从 8 点涨到 30+ 点把层级拉平。
            pool_src, nm_ok = [q for q in _bundle["segseg_daily"]
                               if q.get("tier", "primary") == "primary"], "走势端点池"
            cand = _pool_cands_in_window(pool_src, want, c, t2bar)
            if not cand:
                # v7.95z（2026-12-03 用户裁定，A 方案）：primary 窗口内为空时回落 secondary。
                #   仅空池触发，有 primary 时行为完全不变；300075 的 10.40 等线段端点由此恢复出链，
                #   300233 卡B 也不再走补偿趟（primary=0 但 secondary 有 5 个 L 点）。
                pool_src = [q for q in _bundle["segseg_daily"] if q.get("tier") == "secondary"]
                cand = _pool_cands_in_window(pool_src, want, c, t2bar)
                nm_ok = "走势端点池(次级回落)"
        else:
            pool_src, nm_ok = _bundle["seg_daily"], "段端点池"
            cand = _pool_cands_in_window(pool_src, want, c, t2bar)
        if not cand:
            return "无", 999999, None, "empty_pool", None
        # ② 遍历所有候选，依次过三道门；2026-12-03 起取 pos 最大的过门点。
        #    pos = 末根 − bar ⇒ pos 最大 = bar 最小 = **最早**的过门候选（时间靠前优先）。
        #    （2026-12-03 用户裁定：由 v7.95q 的「取 pos 最小 = 最晚」改回时间靠前优先，
        #      因靠后会把子层起点搞没；区间套内层 _nest_chain 本就取最早，现内外层一致。）
        #    v7.94d (2026-11-13): REQ-024 回退，恢复 v7.93f 遍历逻辑。
        #    000333/000707/000733 三个反例证明形态优先单点验证会漏选 dev≤5 的结构支点。
        #    v7.94l (2026-11-14): 抽成 _scan_end1，与区间套子层共用同一份。
        # v7.95j（2026-11-29 用户裁定）：走势端点池 = 天然锚点，跳过 running 门。
        # v7.96j（2026-12-05 施工单 22）曾恢复 running；2026-12-08 用户裁定回归改错前状态：
        #    本池完全跳过 running（半段 running 方案不采纳）。300657 的违规实为门3
        #    （起点→终1 之间出现高于起点的点），引擎 start_hold 本就有该门，与本门无关。
        T2 = start - t2pos
        best_bar, best_pos, fail_reason, fail_bar, _fail_gates = _scan_end1(
            last, cand, c, start, T2, up, t1_min=t1_min,
            strict_extreme=(pool_kind == "pens_weekly") or force_strict,
            zh_ctx=_zh_ctx(), zh_trace=zh_trace,
            skip_running=skip_running,
            pick="earliest")
        if best_bar is not None:
            return nm_ok, best_pos, None, "ok", best_bar
        return "无", 999999, None, fail_reason or "dev>5", fail_bar or cand[0][0]

    def run(idx: int, up: bool, tag: str, win: int,
            t2bar: Optional[int] = None,
            seg_pool: Optional[str] = None,
            t1_min: int = NEST_MIN_BARS,
            snapshot: Optional[ChainSnapshot] = None) -> Dict[str, Any]:
        """单链出链（P1/P2 共用）。t2bar 显式传入时 = P2 共享的父链终2 bar。"""
        v = pos(idx)
        
        # [Observation Mode] 记录快照对比差异
        diff = None
        if snapshot is not None:
            # 这里在 Step 2 才会真正实现增量跳过，Step 1 仅做观测
            pass
        if t2bar is None:
            # 调用 T2 状态机：利用快照跳过极值搜索
            t2bar, state, extreme = _term2_bar(rows, idx, up, snapshot=snapshot)
            if snapshot is not None:
                snapshot.t2_state = state
                snapshot.last_extreme = extreme
                snapshot.t2pos = (last - t2bar) if t2bar is not None else None

        t2pos = (last - t2bar) if t2bar is not None else None

        def _miss(note: str, seg1_reason_: str, t2p: Optional[int],
                  t2: int) -> Dict[str, Any]:
            """未出链记录的公共骨架（T1/终2 缺失两类早退）。"""
            return {
                "tag": tag, "up": up, "pos": v, "price": (l if up else h)[idx],
                "date": d[idx], "nm": "无", "v1": 999999, "t2pos": t2p,
                "T1": 0, "T2": t2, "delta": 0, "gate": False, "dev": 999,
                "dev_label": "无法对账", "delta_label": "无法对账",
                "dev_gate_active": AUDIT_DEV_GATE, "delta_gate_active": AUDIT_GAP_GATE,
                "audit_note": note, "hit": False, "seg_ok": None, "seg_dist": None,
                "seg1_reason": seg1_reason_, "seg1_extreme_bar": None,
            }

        # 终2 口径升级（2026-11-27）：终2 必须同时满足「区间极值 AND 分型确认」。
        # 未定稿（终2 即末根 / 右侧无完全突破包含关系的 K 线）→ 不进入 t1/span/dev，该链不出链。
        # 开关关闭时整段不执行，行为与升级前逐字节一致（A/B 的 A 组）。
        if T2_FRACTAL_CONFIRM and t2bar is not None and not _fractal_confirmed(rows, t2bar, up):
            return _miss("终2 分型未确认（右侧无完全突破包含关系的 K 线），该链不出链",
                         "t2_fractal", t2pos, v - t2pos)
        if t2pos is None:
            # 起点之后没有可用 bar（仅当起点就是末根）：该向不出链。
            return _miss("终2 无同向段端点，该向不出链", "no_t2", None, 0)
        # v7.95i（2026-11-29 用户裁定）：父层锚点池 = 走势端点（SEG1_POOL_P1="segseg_daily"），
        #   线段级走势类型端点；仅 t1_min 按跨度分档（近期 35 / 长链 60）。
        #   子层锚点（seg_pool 显式传入）不受影响，仍按 v7.95c 口径。
        _pool, _t1_min = seg_pool, t1_min
        if _pool is None:
            if (v - t2pos) < RECENT_CHAIN_T2:
                _pool, _t1_min = SEG1_POOL_P1, NEST_MIN_BARS_SON
            else:
                _pool, _t1_min = SEG1_POOL_P1, NEST_MIN_BARS
        _zh_trace: Dict[str, Any] = {}
        # 2026-12-08 用户裁定：回归改错前状态——父层终1 的池子就是**走势端点锚点池**
        # （segseg_daily，窗口内 primary 为空则 secondary 回落），锚点本身即终1 的
        # 资格来源，**完全跳过 running 门**（恢复 v7.95j 口径；半段 running 方案不采纳）。
        # 背景：v7.96j（22 号施工单 B1）曾恢复 running，300239 的合法走势端点
        # 2024-02-06 @3.63（T1=2795/T2=3471 dev=2°）被 2018 低点 3.39 否掉，整链扫不出。
        # 其余池（周线段/日线段/笔端点）仍保留 force_strict=True + running。
        # CHANLUN_SEG1_STRICT_ANCHOR=1 仅用于回退 v7.96j 口径做 A/B 对照。
        _strict_anchor = os.environ.get("CHANLUN_SEG1_STRICT_ANCHOR", "0").strip() in ("1", "true", "True")
        nm, v1, a_viol, seg1_reason, seg1_bar = seg_end1(
            up, v, idx, t2pos, _pool, t1_min=_t1_min,
            force_strict=True,
            skip_running=(_pool == "segseg_daily") and not _strict_anchor,
            zh_trace=_zh_trace)
        # v7.95f（2026-11-27 用户裁定）：起点池身份（三个事实点）不得改变锚点池规则，
        #   fact 两段式补漏整体删除——选不出终1 即无链，不硬凑。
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
                "seg1_reason": seg1_reason, "seg1_extreme_bar": seg1_bar,
            }
        # 门2（终2区间极值）已于 2026-12-05 用户裁定整体删除：
        #   二买结构（第二个底高于第一个底）会被该门误杀，规则库不设此门。
        #   代码不再做 term2_not_extreme 判定；终2 仅由 _term2_bar + 分型确认决定。
        # AUDIT ONLY（2026-11-04 第 2 档）：Δ>=20 不再作为出局条件；仅当 A/B 复盘置 true 时复现旧口径
        # v7.93e：终1 收敛为段端点池单一路径，T1 下限统一 NEST_MIN_BARS(60)（选点端已过一次）。
        # v7.94p：子链 t1_min 可独立设为 NEST_MIN_BARS_SON(35)，父链仍用 NEST_MIN_BARS(60)。
        _t2_gate = (t2pos < win) if TERM2_START == "bar400" else (t2pos < v)
        # v7.97a：gate_b（B 链完整门，含 seg_end1 合格）与 gate_a（A 链放宽门，跳过 seg_end1 合格）分离。
        # A 链不需要终1 锚点（只需要起点→终2 区间的形态判定 + tq 角度），seg_end1 empty_pool 是 A 链
        # 的典型场景（最后一段走势还没走出反向锚点，如 002456 18.84→4.80 两中枢下跌）。
        gate_b = (
            t1 >= _t1_min
            and t2 >= DATA_MIN_BARS
            and (not AUDIT_GAP_GATE or delta >= GAP_BARS_AUDIT)
            and _t2_gate
            and (v - t2pos) > 0
            and v1 < 900000
        )
        gate_a = (
            t2 >= DATA_MIN_BARS
            and (not AUDIT_GAP_GATE or delta >= GAP_BARS_AUDIT)
            and _t2_gate
            and (v - t2pos) > 0
        )
        gate = gate_b   # 兼容旧 downstream 读取（_flag / raw / observed 仍看 gate 字段）
        dev = dev_pm1(t1, t2)  # 照算；AUDIT_DEV_GATE=True 时参与 hit（A1 保留）
        dev_label = ("无法对账" if t1 >= 900000 else
                     ("一致(≤5)" if dev <= DEV_TOL_AUDIT else "可疑(>5)"))
        delta_label = "无法对账" if v1 >= 900000 else ("近邻(Δ<20)" if delta < GAP_BARS_AUDIT else "正常")
        hit_b = bool(gate_b and (not AUDIT_DEV_GATE or dev <= DEV_TOL_AUDIT))
        # v7.97a 并行 A 链（开关默认关）：gate_a 放宽门 + 数字中 + 形态=趋势
        a_dev = 999
        hit_a = False
        if _ACHAIN_PARALLEL and gate_a:
            _price = (l if up else h)[idx]
            _scale = _a_scale(_price, bool(up))
            if _scale is not None:
                a_dev = dev_pm1(_scale, t2 + 1)   # num_evid 用 span+1，此处 T2=span 故 +1
                if a_dev <= DEV_TOL_AUDIT:
                    # 起点级别身份随 probe 带入：_amorph 按 start_label/tag 自选形态级别
                    # （走势端点 ⇒ 走势级 segseg；线段端点 ⇒ 线段级 seg）。
                    # tag 形如「池高·<src>」，src 即起点池来源，用同一把 _pool_start_label
                    # 尺子还原展示标签，保证与 x["start_label"] 同源。
                    _probe = {"price": _price, "up": up, "v1": v1, "pos": v, "T2": t2,
                              "tag": tag,
                              "start_label": _pool_start_label(
                                  None, str(tag).rsplit("·", 1)[-1], bool(up))}
                    # 2026-12-14 用户裁定：A 链锚在 线段端点池/走势端点池，形态门按**链起点级别**
                    # 判（走势端点⇒走势级中枢，线段端点⇒线段级中枢），不再一刀切线段级、
                    # 更不退回笔级。300617 91.38→22.50 段级只有 1 个中枢（21.59~52.48），
                    # 形态=盘整，不该进 A 链命中。
                    hit_a = _amorph(rows, _probe, _acache,
                                    bio=_bio_for_amorph())["otype"] == "趋势"
                    # 2026-12-12 用户裁定：A 链补「不破起点」硬门，与 B 链同口径。
                    #   B 链的门在 v1<900000 分支里，A-only 的 v1=999999 天然跳过；
                    #   此处用同一次调用的 t2pos 做 (起点bar, 终2bar] 期间极值比较：
                    #   跌链 max(h) <= 起点 bar 的 h，涨链 min(l) >= 起点 bar 的 l。
                    if hit_a and not start_hold_ok(up, idx, last - t2pos):
                        hit_a = False
                        _a_hold_reject = True
        hit = bool(hit_b or hit_a)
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
            # v7.93z2（REQ-024）：外层终1 三道门的分门结果与极值点 bar，仅披露
            "seg1_reason": seg1_reason,
            "seg1_extreme_bar": seg1_bar,
            # v7.95h：该链终1 是否靠中枢豁免通过 running 门（additive，仅披露）
            "run_exempt": bool(
                v1 < 900000 and (last - v1) in (_zh_trace.get("exempt_bars") or ())),
        }
        # v7.97a 裁决 1：开关关闭时零新增字段（严格逐字节对拍）。
        if _ACHAIN_PARALLEL:
            rec["a_dev"] = a_dev
            # bug fix ①（架构师 2026-12-11）：去掉 gate 判断，只看实际命中来源。
            # A-only 命中时 gate=gate_b=False，旧代码会把 hit_src 写成空串 → 3B 裁决全线失效。
            # hit_src 的语义是「实际命中的证据链」，与 gate 无关。
            rec["hit_src"] = ("B+A" if (hit_b and hit_a) else
                              "A" if hit_a else "B" if hit_b else "")
            # 2026-12-12 用户裁定：A 链走单链（父链）通道，不走补偿链。
            # a_only 供链装配层把「只靠 A 成立」的链分流到单链通道（pc_role=single）。
            rec["a_only"] = bool(hit_a and not hit_b)
            if hit_a and not hit_b:
                # 仅 A 命中：dev 与 dev_label 同步改写，避免 dev=1 配「可疑(>5)」矛盾。
                rec["dev"] = a_dev
                rec["dev_label"] = "一致(≤5)"
                rec["audit_note"] += "；A链命中(B不中)"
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

    # 起点级别标签（v7.94o2 方案 C；依据随 START_SOURCE 联动，2026-11-24 复核修正）：
    #   pool_seg_all_fact   → 日线段端点全集（v7.95d 默认）
    #   pool_seg_daily_fact → 日线走势类型两端点
    #   pool_weekly_fact / pool_seg_weekly_fact / legacy1500 → 周线段端点（v7.95a 口径）
    #   主起点 = 落在上述依据集合内，或三事实点；次级起点 = 其余（现池下已无成员）。
    # 只做标注：池成员、出链、三道门、命中判定一律不动；次级起点仍在 hits 里，
    # 但不参与强共振（build_resonance_points）、买点分类、致错类标签。
    if START_SOURCE == "pool_seg_all_fact":
        _seg_level_key = {(int(q["bar"]), q["type"]) for q in _seg_all_points()}
    elif START_SOURCE == "pool_seg_daily_fact":
        _seg_level_key = {(int(q["bar"]), q["type"]) for q in (_bundle.get("seg_daily") or [])}
    else:
        _seg_level_key = {(int(q["bar"]), q["type"]) for q in (_bundle.get("seg_weekly") or [])}

    def _start_level(p: Dict[str, Any]) -> str:
        src = str(p.get("src") or "")
        if "fact_" in src or (int(p["bar"]), p["type"]) in _seg_level_key:
            return "primary"
        return "secondary"

    # P0（2026-11-27）：起点池展示标签（只改展示，不动 src/srcs/tag 与任何判定）。
    # 事实点在同 bar 被 merge_pool 并入 pens_weekly 的合并披露，导致标签误读为「周线笔」；
    # 这里按来源拆成 确认层 / 事实点 / 确认层+事实点 三种，tag 原样保留（去重键不变）。
    def _start_label(p: Dict[str, Any]) -> str:
        return _pool_start_label(p.get("srcs"), p.get("src"), p.get("type") == "L")

    # 并池起点 → 全量出链（不再做「前 5 / 史高之后」的截断）
    _snaps = snapshots if snapshots is not None else {}
    # 本轮真正执行过 T2 状态机（P1）的键。快照一律按此集合裁剪：
    # P2 传显式 t2bar 不读快照，旧键若留在 dict 里会被逐日平移 +delta 保存，
    # 等该起点重回池时带着「过期极值」被 LOCKED 复用 → 终2 取错（40 票×6 日实测 11 例）。
    _p1_keys: Set[str] = set()
    def _scan_from_pool(_start_pts: List[Dict[str, Any]]) -> Tuple[
            List[tuple], List[Dict[str, Any]], List[Dict[str, Any]],
            List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """起点池 → 父链/子链（v7.96e：原主循环整体抽出，供主池与次级回退两轮复用）。

        参数化仅「起点池」；run() 门槛（running / T1≥t1_min / span≥30 / dev≤5）、
        终1/终2 取点、池分档、评分、父子配对逻辑与抽取前逐字一致。
        返回 (raw, pool_all, father_chains, son_chains, edges, obs_set)。
        """
        _ph_sorted = sorted([p for p in _start_pts if p.get("type") == "H"],
                            key=lambda p: (-float(p["price"]), int(p["bar"])))
        _pl_sorted = sorted([p for p in _start_pts if p.get("type") == "L"],
                            key=lambda p: (float(p["price"]), -int(p["bar"])))
        pool_down: List[Dict[str, Any]] = []
        for p in _ph_sorted:
            _sk = f"P1_{int(p['bar'])}_down"
            _p1_keys.add(_sk)
            # 先建对象再出链：首轮即可把 t2_state / last_extreme / t2pos 写进快照，
            # 不必等第二轮才「热起来」（_term2_bar 对 DRIFTING 快照不做任何复用，数值不变）。
            _snap = _snaps.get(_sk) or ChainSnapshot()
            x = run(int(p["bar"]), False, f"池高·{p.get('src') or 'unknown'}", window, snapshot=_snap)
            _snaps[_sk] = _snap
            x["start_bar"] = int(p["bar"])
            x["endpoint_confirmed"] = (p.get("level") in ("daily", "weekly"))
            x["pool_src"] = p.get("src")
            x["pool_level"] = p.get("level")
            x["pool_srcs"] = p.get("srcs")
            x["pool_price"] = p.get("price")
            x["start_level"] = _start_level(p)
            x["start_is_seg"] = (int(p["bar"]), p["type"]) in _seg_level_key
            x["start_label"] = _start_label(p)
            pool_down.append(x)
        pool_up: List[Dict[str, Any]] = []
        for p in _pl_sorted:
            _sk = f"P1_{int(p['bar'])}_up"
            _p1_keys.add(_sk)
            _snap = _snaps.get(_sk) or ChainSnapshot()
            x = run(int(p["bar"]), True, f"池低·{p.get('src') or 'unknown'}", window, snapshot=_snap)
            _snaps[_sk] = _snap
            x["start_bar"] = int(p["bar"])
            x["endpoint_confirmed"] = (p.get("level") in ("daily", "weekly"))
            x["pool_src"] = p.get("src")
            x["pool_level"] = p.get("level")
            x["pool_srcs"] = p.get("srcs")
            x["pool_price"] = p.get("price")
            x["start_level"] = _start_level(p)
            x["start_is_seg"] = (int(p["bar"]), p["type"]) in _seg_level_key
            x["start_label"] = _start_label(p)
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

        # ---- v7.94a（REQ-032）：P2 子链扫描（两遍扫描的第二遍）----
        # 父链 = P1 过三道门的链（gate=True）；子链 = 日线段端点池 + 共享父链终2。
        # 子起点池（§2.4）= 父起点池 ∪ 日段端点（src=="seg"），跌链取 H / 涨链取 L。
        # 选点优先级（2026-11-12 用户裁定）：时间最晚（pos 最小）优先于价格极值，
        #   即窗口内取离今天/终2 最近的候选点，不做同向极值收敛、不换点。
        # 窗口：D1 = (父终1, 终2) 开区间；D3-b = (父起点, 终2) 开区间。D4：子不再作父。
        def _ck(x: Dict[str, Any]) -> Tuple[int, int, int]:
            """D4 去重坐标（t2pos 可能为 None —— 起点即末根的无终2 记录）。"""
            return (int(x.get("pos") or 0), int(x.get("v1") or 0),
                    -1 if x.get("t2pos") is None else int(x["t2pos"]))

        # v7.95d（2026-11-25 用户裁定）：fact 起点豁免 gate——天然结构点即使 v1=999999
        # （极端空池）也进 father_chains，后续 `if v1>=900000` 会跳过，不会产生错误命中。
        # start_bar 在 pool_down/pool_up 调用处补入（run() 返回不含 bar 字段）。
        # t2pos=None（起点即末根的无终2 记录）无法参与子链扫描（L2199 skip）与父子
        # 配对（_build_two_level_edges 的 fmap 用 int(f["t2pos"])），必须排除，否则 TypeError。
        father_chains: List[Dict[str, Any]] = [
            x for x in pool_all
            if x.get("t2pos") is not None
            and (x.get("gate") or (int(x.get("start_bar") or -1) in _fact_bars))]
        son_chains: List[Dict[str, Any]] = []
        # v7.96i（2026-12-05 用户裁定）：子链起点池 = 线段端点 seg_lv_daily
        #   （bundle["seg_primary"]，4.45 口径）——级别比父层走势端点低一级。
        #   原实现 = 父层主池种子（_ph_sorted/_pl_sorted，走势端点）+ seg_daily 中 src=="seg"
        #   （ER 段端点）；现整体替换为纯 seg_lv：
        #     · 父层走势端点不再入子链起点池（级别同父，不符合"低一级"语义；
        #       样本复验中这些点同时也在 seg_lv 内，替换后 son 链零回归）；
        #     · ER 段端点在 300075 父链窗口内为 0 点，导致子链派生为空；
        #       2025-02-26 @25.22 仅在 seg_lv 中，替换后可派生 T1=324/T2=426 子链。
        _p2_h: List[Dict[str, Any]] = []
        _p2_l: List[Dict[str, Any]] = []
        for _pt in _bundle["seg_primary"]:
            _b, _t, _p = int(_pt[0]), _pt[1], float(_pt[2])
            if _t not in ("H", "L"):
                continue
            _q = {"bar": _b, "pos": last - _b, "price": _p, "type": _t,
                  "src": "seg_lv", "level": "daily"}
            (_p2_h if _t == "H" else _p2_l).append(_q)
        for _fc in father_chains:
            if _fc.get("v1", 999999) >= 900000 or _fc.get("t2pos") is None:
                continue
            _up = bool(_fc["up"])
            _pool2 = _p2_l if _up else _p2_h
            _t2bar = last - int(_fc["t2pos"])
            _seen_start: set = set()
            # 2026-11-13 用户裁定：子层起点必须先是「父终1—父终2 之间的反向极值点」，
            # 满足这个条件才谈成不成链。窗口只保留 D1 = (父终1, 父终2) 开区间（D3-b 已删）；
            # v7.96m（2026-12-07 用户裁定）：极值优先 + 失败回退。原实现只试窗口内唯一反向
            #   极值点，极值点不成链时父链直接退化为单链（300239：窗口最高 2020-09-10@9.85
            #   试算失败，次高 2022-09-08@9.39 从未被试算，实际它可成 T1=343/T2=1019 子链）。
            #   现改为：窗口内 seg 端点按价格从极端到不极端排序（跌链高→低、涨链低→高，
            #   同价取 bar 最早），逐个试算 run()，取第一条 hit 且子终1 未撞父终1 的候选；
            #   只有前一个候选不成链才回退到下一个。默认开启，无环境变量开关。
            for _basis, _lo in (("D1", int(_fc["v1"])),):
                # v7.96m-1 剪枝：run() 的 gate 硬要求 t2>=DATA_MIN_BARS(100)，
                # 父窗口最长也凑不满 100 根时，所有候选必然失败，整段跳过。
                if (_lo - int(_fc["t2pos"])) <= DATA_MIN_BARS:
                    continue
                _cands = [p for p in _pool2
                          if _lo > int(p["pos"]) > int(_fc["t2pos"])]
                if not _cands:
                    continue
                _ordered = sorted(
                    _cands,
                    key=lambda p: ((float(p["price"]) if _up else -float(p["price"])),
                                   int(p["bar"])))
                for _sp in _ordered:
                    if int(_sp["pos"]) in _seen_start:
                        continue
                    _son_t2 = (last - int(_sp["bar"])) - int(_fc["t2pos"])
                    if _son_t2 < DATA_MIN_BARS:
                        continue      # 必败候选（T2 达不到门槛）零成本剪掉，不试算
                    _seen_start.add(int(_sp["pos"]))
                    # v7.95c（2026-11-23 用户裁定「只改长链」）：子链终1 池按跨度分档——
                    #   长链（T2 = 子链起点→父链终2 >= RECENT_CHAIN_T2）用日线确认层，
                    #   近期链仍用日笔端点（SEG1_POOL_P2）。
                    _son_pool = _son_long_pool(_son_t2)
                    _sk = f"P2_{int(_sp['bar'])}_{_up}"
                    _snap2 = _snaps.get(_sk)
                    _x = run(int(_sp["bar"]), _up,
                             f"子链·{_basis}·{_sp.get('src') or 'unknown'}",
                             window, t2bar=last - int(_fc["t2pos"]), seg_pool=_son_pool,
                             t1_min=NEST_MIN_BARS_SON, snapshot=_snap2)
                    if _snap2 is None:
                        _snap2 = ChainSnapshot()
                    _snaps[_sk] = _snap2
                    _flag(_x, True, "pool")
                    _x["pc_role"] = "son"
                    _x["pc_basis"] = _basis
                    _x["father_pos"] = int(_fc["pos"])
                    _x["father_v1"] = int(_fc["v1"])
                    _x["pool_src"] = _sp.get("src")
                    _x["pool_level"] = _sp.get("level")
                    _x["pool_price"] = _sp.get("price")
                    _x["endpoint_confirmed"] = (_sp.get("level") in ("daily", "weekly"))
                    # v7.94o2 方案 C：子链起点同样带级别标签（次级不参与强共振/买点）
                    _x["start_level"] = _start_level(_sp)
                    _x["start_is_seg"] = (int(_sp["bar"]), _sp["type"]) in _seg_level_key
                    if not _x.get("hit"):
                        continue                      # 候选不成链 -> 回退下一个
                    if int(_x["v1"]) == int(_fc["v1"]):   # 子终1 撞父终1 -> 不成父子
                        continue                      # 同样回退下一个
                    son_chains.append(_x)
                    break                             # 极值优先：首个成链者即该父链子链

        # v7.95s：孤儿单链补偿（默认关，见 ORPHAN_SON）。
        #   pool_all 里是 run() 记录（无 bar/type，src 已被 _flag 改成 "pool"），
        #   起点展示字段一律复用 P1 已写好的值，不重算、不读 _p["type"]。
        if ORPHAN_SON:
            _used = {_ck(x) for x in father_chains} | {_ck(x) for x in son_chains}
            _done_pos = {int(x.get("pos") or -1) for x in son_chains}
            for _p in pool_all:
                if _p.get("t2pos") is None or _p.get("gate"):
                    continue                      # 已过门的不缺链；无终2 无法扫描
                _sb = int(_p.get("start_bar") or -1)
                if _sb < 0 or _sb in _fact_bars:
                    continue                      # 事实点已单独处理
                _spos = last - _sb
                if _spos in _done_pos:
                    continue                      # 同起点已由父链派生出子链
                _up = bool(_p["up"])
                # 性能（v7.95s 复核）：不复用 `_p["t2pos"]`。run() 内的 t2pos 相对该次 end，
                # 且可能来自 T2 快照；独立重算 `_term2_bar` 才是本口径，复用会把 B 组 351→407。
                _t2bar, _state, _ext = _term2_bar(rows, _sb, _up)
                if _t2bar is None:
                    continue
                _son_t2 = _t2bar - _sb
                _pool2 = _son_long_pool(_son_t2)
                _x = run(_sb, _up,
                         "补偿·子链口径·%s" % (_p.get("pool_src") or "unknown"),
                         window, t2bar=_t2bar, seg_pool=_pool2,
                         t1_min=NEST_MIN_BARS_SON)
                _flag(_x, True, "pool")
                for _f in ("start_bar", "endpoint_confirmed", "pool_src", "pool_level",
                           "pool_srcs", "pool_price", "start_level", "start_is_seg",
                           "start_label"):
                    _x[_f] = _p.get(_f)
                _x["orphan_son"] = True
                if not _x.get("hit"):
                    continue
                if _ACHAIN_PARALLEL and _x.get("a_only"):
                    # A 链由独立 A 扫描线负责，补偿趟只补 B-only（2026-12-12 用户裁定）。
                    continue
                _k = _ck(_x)
                if _k in _used:
                    continue
                _used.add(_k)
                _done_pos.add(_spos)
                son_chains.append(_x)

        # 去重：同一子链（同 pos,v1,t2pos）可能被多个父/区间套重复派生，只保留一条
        _seen_son: set = set()
        _dedup_sons: List[Dict[str, Any]] = []
        for _x in son_chains:
            _k = _ck(_x)
            if _k in _seen_son:
                continue
            _seen_son.add(_k)
            _dedup_sons.append(_x)
        son_chains = _dedup_sons

        # D4：同坐标（pos, v1, t2pos）父/子并存时只留子角色；father/son 两源各自不去重，
        # 去重只发生在 hits 输出端（raw 组即输出组）。
        _son_keys = {_ck(x) for x in son_chains}
        father_chains = [x for x in father_chains if _ck(x) not in _son_keys]
        for _x in father_chains:
            _x["pc_role"] = "father"
            _x["pc_basis"] = "legacy"
        _keep = [x for x in raw[0][1] if _ck(x) not in _son_keys]
        raw[0] = (raw[0][0], _keep + son_chains)
        _two_level_edges = _build_two_level_edges(father_chains, son_chains)
        return raw, pool_all, father_chains, son_chains, _two_level_edges, obs_set

    raw, pool_all, father_chains, son_chains, _two_level_edges, obs_set = _scan_from_pool(_pool)
    # A 链独立成线（2026-12-12 用户裁定）：不与 B 链管线耦合。
    #   不读 gate、不读池里的 t2pos 快照、不进父子链派生、不进补偿趟，直接用实时终2 单独跑。
    #   产出统一打 pc_role=single / start_level=primary / tag=A链·<池>，直接并入 hits。
    if _ACHAIN_PARALLEL:
        _a_out: List[Dict[str, Any]] = []
        _a_seen: set = set()
        for _ap in pool_all:
            _asb = int(_ap.get("start_bar") or -1)
            if _asb < 0:
                continue
            _apos = int(_ap.get("pos") or (_asb and last - _asb) or 0)
            if _apos in _a_seen:
                continue
            _aup = bool(_ap.get("up"))
            _at2, _, _ = _term2_bar(rows, _asb, _aup)
            if _at2 is None:
                continue
            _ax = run(_asb, _aup, "A链·%s" % (_ap.get("pool_src") or "unknown"),
                      window, t2bar=_at2, seg_pool=_son_long_pool(_at2 - _asb),
                      t1_min=NEST_MIN_BARS_SON)
            if not _ax.get("a_only"):
                continue
            _flag(_ax, True, "pool")
            for _af in ("start_bar", "endpoint_confirmed", "pool_src", "pool_level",
                        "pool_srcs", "pool_price", "start_is_seg", "start_label"):
                _ax[_af] = _ap.get(_af)
            _ax["pc_role"] = "single"
            _ax["start_level"] = "primary"
            _ax["tag"] = "A链·%s" % (_ap.get("pool_src") or "unknown")
            _a_seen.add(_apos)
            _a_out.append(_ax)
        if _a_out:
            _exist = {(int(x.get("pos") or 0), bool(x.get("up"))): x for x in raw[0][1]}
            for _ax in _a_out:
                _akey = (int(_ax.get("pos") or 0), bool(_ax.get("up")))
                _cur = _exist.get(_akey)
                if _cur is None:
                    raw[0][1].append(_ax)
                    _exist[_akey] = _ax
                elif _cur.get("hit_src") == "B":
                    _cur["hit_src"] = "B+A"
    # ④ 子层票级回退（v7.96e，2026-12-04 用户裁定）：
    #   主扫描（起点 = 新主池 segseg_primary + 三事实点）产出的 hits 为空时，改用
    #   bundle["segseg_daily"] 中 tier=="secondary" 的点（线段确认点）作起点池再扫一次；
    #   重扫结果只保留 T2 < RECENT_CHAIN_T2 的链，每条打 start_pool="secondary"。
    #   主池 hits 非空 -> 完全不触发；父层不回退：只有本票主池 0 hit 才触发本次票级重扫，
    #   采纳后父链改由 secondary 池派生（_fath2 已按 T2<RECENT_CHAIN_T2 过滤），
    #   主池的长链不会借入；edges 由过滤后的 father/son 重算。
    #   门槛/取点/池分档/评分/配对全部复用 _scan_from_pool，不换任何规则。
    # R10 v2 2026-12-11：主池 hit 非空也触发次级回退，union 合并不替换。
    # 原 v7.96e：if not any(x.get("hit") for x in raw[0][1]) — 主池 hit 非空完全不触发回退 →
    # 新增 A-only 命中会抑制次级回退（如 002456 OFF=2 ON=1），违背「并行=并集」定位。
    # 父层不回退：仅本票级 union 或替换； union 场景 edges 用主池的。
    _main_hit_any = any(x.get("hit") for x in raw[0][1])
    _sec_pts: List[Dict[str, Any]] = []
    _sec_seen: set = set()
    for _q in (_bundle.get("segseg_daily") or []):
        if _q.get("tier") != "secondary" or _q.get("type") not in ("H", "L"):
            continue
        _b = int(_q["bar"])
        if (_b, _q["type"]) in _sec_seen:
            continue
        _sec_seen.add((_b, _q["type"]))
        _qsrc = _q.get("src") or "segseg_daily_seg"
        _sec_pts.append({"bar": _b, "type": _q["type"],
                         "price": float(_q["price"]), "pos": last - _b,
                         "src": _qsrc, "srcs": [_qsrc], "level": "daily"})
    _sec_h = any(p["type"] == "H" for p in _sec_pts)
    _sec_l = any(p["type"] == "L" for p in _sec_pts)
    if _sec_pts and _sec_h and _sec_l:
        _raw2, _pool2, _fath2, _sons2, _, _obs2 = _scan_from_pool(_sec_pts)
        _kept2 = [x for x in _raw2[0][1]
                  if int(x.get("T2") or 0) < RECENT_CHAIN_T2]
        _fath2 = [x for x in _fath2 if int(x.get("T2") or 0) < RECENT_CHAIN_T2]
        _sons2 = [x for x in _sons2 if int(x.get("T2") or 0) < RECENT_CHAIN_T2]
        if any(x.get("hit") for x in _kept2):
            for _x in _kept2 + _fath2 + _sons2:
                _x["start_pool"] = "secondary"
            if _main_hit_any:
                # R10 v2：主池有 hit → union 合并，按 (pos, up) 去重，主池优先保留。
                _exist = {(int(x.get("pos") or 0), bool(x.get("up"))) for x in raw[0][1]}
                _union = list(raw[0][1])
                for _x in _kept2:
                    _k = (int(_x.get("pos") or 0), bool(_x.get("up")))
                    if _k not in _exist and _x.get("hit"):
                        _union.append(_x)
                        _exist.add(_k)
                raw = [(_raw2[0][0], _union)]
            else:
                # 主池 0 hit → 整体替换（原 v7.96e 语义不变）
                raw = [(_raw2[0][0], _kept2)]
                pool_all = [x for x in _pool2 if int(x.get("T2") or 0) < RECENT_CHAIN_T2]
                father_chains, son_chains = _fath2, _sons2
                obs_set = [x for x in _obs2 if int(x.get("T2") or 0) < RECENT_CHAIN_T2]
                _two_level_edges = _build_two_level_edges(father_chains, son_chains)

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
    # 角度校验，计入共振、不新增 hits、不计强度。区间套起点（锚点）池按票只算一次（无命中不算）。
    # v7.95m（2026-11-30 用户裁定）：锚点池由笔端点（pens）改为 seg 级端点池
    #   （seg_lv_daily：线段 + 真极值修正 + 假收口缺口合并），与父层锚点池同构、层级降一级。
    # v7.97a：A 链形态门 memoize 已上移到 analyze 开头（_acache），命中判定与披露处共享同一份；
    #   笔序列也复用 analyze 作用域的 _bio_for_amorph()（pens 纯函数，复用零口径变化）。
    cores: Optional[List[Tuple[int, str, float]]] = None
    for _, grp in raw:
        for x in grp:
            if x["hit"]:
                if cores is None:
                    cores = _bundle.get("seg_primary") or _bundle["seg_lv_daily"]
                nst = _nest_chain(x, cores, rows, last, zh_ctx=_zh_ctx())
                # 输出只披露成立项（2026-10-31 用户裁定）：有锚点但 dev 不中的链不对外暴露
                x["nest"] = nst if (nst is not None and nst["ok"]) else None
                # v7.93o：区间套两态（ok / reject）对全部命中链可见，不随 nest.ok 过滤；
                # 池空/无锚点一律 reject，单独披露、不计分、不告警（v7.93v 起同价取最早，不再有打平态）。
                if nst is None:
                    x["nest_inner"] = {"state": "reject", "reason": "no_anchor",
                                       "T1": 0, "T2": 0, "dev": 999, "end1_date": None,
                                       "end1_price": None, "cands": 0, "tie": 0,
                                       "anchor_pos": 0, "src_pool": None}
                else:
                    x["nest_inner"] = {
                        "state": nst.get("inner_state") or "reject",
                        "reason": nst.get("inner_reason") or "",
                        "T1": int(nst.get("T1") or 0),
                        # v7.93v：子层跨度（子层起点→终2）
                        "T2": int(nst.get("T2") or 0),
                        "dev": int(nst.get("dev_inner") if nst.get("dev_inner") is not None else 999),
                        "anchor_date": nst.get("anchor_date"),
                        "end1_date": nst.get("end1_date"),
                        "end1_price": nst.get("end1_price"),
                        "cands": int(nst.get("inner_cands") or 0),
                        "tie": int(nst.get("inner_tie") or 0),
                        "anchor_pos": int(nst.get("anchor_pos") or 0),
                        # v7.95v：内层终1 来源池 = seg_lv_daily 线段端点池
                        "src_pool": nst.get("src_pool"),
                        # v7.95v：inner_scan 恒 None（旧段重扫证据字段保留，兼容下游读取）
                        "inner_scan": nst.get("inner_scan"),
                    }
                # C链（价格刻度，2026-10-31 用户裁定）：成立才挂，不成立不披露
                cc = _cchain(x)
                x["cchain"] = cc if (cc is not None and cc["ok"]) else None
                # A链（趋势价格刻度，对齐 num_evid.solve_segment）：先数字后形态——
                # dev 成立且走势形态=趋势（≥2 同向不触及中枢）才挂；盘整不挂（形态定能不能出链）
                # 2026-12-14 用户裁定：形态门按**链起点级别**判（走势端点⇒走势级中枢，
                # 线段端点⇒线段级中枢），级别由 _amorph 依 x["start_label"]/tag 自选。
                ac = _achain(x)
                if ac is not None and ac["ok"]:
                    am = _amorph(rows, x, _acache, bio=_bio_for_amorph())
                    ac["形态"] = f"{am['otype']}·{am['why']}"
                    ac["中枢数"] = am["cens"]
                    ac["中枢区间"] = am.get("zd_zg")
                    if am["otype"] == "趋势":
                        # R9（2026-12-12 修正）：段级形态在此算好并挂到 achain，
                        # 供 build_resonance_points 复核父子共振时只读字段。
                        # 该函数只拿 hits、没有 rows/_acache，原地调用会 NameError。
                        ac["seg_otype"] = _amorph(
                            rows, x, _acache, bio=_bio_for_amorph(), level="seg")["otype"]
                        x["achain"] = ac
                    elif am["otype"] == "盘整":
                        # 盘整链（2026-12-12 补字段方案）：形态披露保留供前端读「盘整背驰」，
                        # 但 ok 置 False——a_items（.get("ok")）不误计、R9 段级校验（无 seg_otype
                        # → != "趋势"）行为与 achain=None 等价；本改动 additive 不改判据。
                        _ap = dict(ac)
                        _ap["ok"] = False
                        x["achain"] = _ap
                    else:
                        # bad_span：无形态可披露，保持原 None（前端渲染「背驰未判定」）
                        x["achain"] = None
                else:
                    x["achain"] = None

    # 裁掉本轮未执行的快照键（P2 旧键 / 已退出池的起点）：只保留本轮 P1 真正用过的状态，
    # 否则这些键会随文件逐日 +delta 平移，带着过期 last_extreme 在未来被错误复用。
    for _k in [k for k in _snaps if k not in _p1_keys]:
        _snaps.pop(_k, None)

    return {
        "N": n,
        "first": d[0],
        "last": d[-1],
        f"hits{window}": [x for x in raw[0][1] if x["hit"]],
        # 观察集：独立键，绝不由 hits 承载；hit 恒 False、observed_only 恒 True
        "observed": obs_set,
        "_all_chains": pool_all,   # 新增：全量链（pool_down+pool_up，含 gate=False 者），
                                   # 仅供 scan_stream 构建子层快照；私有键，不进 hits/observed
        # v7.95p+ 增量状态机：本轮快照（含 T2 state/extreme/t2pos），供 scan_stream 保存到
        # _snapshot_cache 供下一交易日复用；私有键，不进 hits/observed。
        "_chain_snaps": _snaps,
        # v7.94a（REQ-032）：两遍扫描产物（additive），hits 已含 D4 去重后的子链。
        "father_chains": father_chains,
        "son_chains": son_chains,
        "_two_level_edges": _two_level_edges,
        "pool_stats": _pool_stats,
        # v7.93z2（REQ-024）：外层终1 拒因分布（按门分列，仅计数披露）
        "seg1_stats": _seg1_stats_count(pool_all),
        # 起点与第 0 号规则共用同一份笔序列（裁定 1-B），避免 scan 里再算一次。
        "_pens": _pens,
        # v7.94m（方案 2）：池预计算的可落盘快照，供 scan_stream 批量写分块缓存。
        # 私有键，不进 hits/observed；调用方传入 bundle 时不再回写（避免重复序列化）。
        "_bundle_cache": None if bundle is not None else _bundle_snapshot(_bundle, d[-1]),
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


# ---- K 线库（data/kline.db）主存储（2026-12-17 P0 行情数据库化） ----
# CHANLUN_KLINE_BACKEND：
#   "db"  （默认）kline.db 为原始行情主存储，写路径只写 kline.db，不再写 screen_cache JSON；
#         读路径优先 kline.db，库缺失/异常时只读回退 JSON 旧快照。
#   "json"        旧行为（写 JSON、不写库、不读库），用于一键回滚。
KLINE_BACKEND = os.environ.get(
    "CHANLUN_KLINE_BACKEND", "db").strip().lower() or "db"
_KLINE_LOCK = threading.Lock()
_KLINE_READ_CONN: Any = None       # None=未建；False=不可用；否则=只读连接
_KLINE_WRITE_CONN: Any = None
_KLINE_NAME_RE = re.compile(r"^([a-z]{2})_(\d{6})\.json$")


def _kline_read_conn():
    global _KLINE_READ_CONN
    if _KLINE_READ_CONN is None:
        try:
            import store as _store
            _KLINE_READ_CONN = _store.kline_connect(read_only=True)
        except Exception:  # noqa: BLE001 - 库不可用 → 整条读路径回退 JSON
            _KLINE_READ_CONN = False
    return _KLINE_READ_CONN or None


def _kline_write_conn():
    global _KLINE_WRITE_CONN
    if _KLINE_WRITE_CONN is None:
        try:
            import store as _store
            conn = _store.kline_connect()
            _store.init_kline_schema(conn)
            _KLINE_WRITE_CONN = conn
        except Exception:  # noqa: BLE001 - 建库失败 → 只写 JSON
            _KLINE_WRITE_CONN = False
    return _KLINE_WRITE_CONN or None


def _kline_code_from_path(path: Path) -> Optional[str]:
    """'sh_600000.json' → 'sh.600000'；其余形态返回 None（不落库）。"""
    m = _KLINE_NAME_RE.match(path.name)
    return f"{m.group(1)}.{m.group(2)}" if m else None


def _kline_read_rows(code: str) -> Optional[List[Dict[str, Any]]]:
    """从 kline.db 读整票；不可用/无记录/异常一律 None（调用方回退 JSON）。"""
    conn = _kline_read_conn()
    if conn is None:
        return None
    try:
        import store as _store
        with _KLINE_LOCK:
            return _store.load_kline(conn, code)
    except Exception:  # noqa: BLE001
        return None


def _kline_write_rows(code: str, rows: List[Dict[str, Any]]) -> bool:
    """写 kline.db 主存储；返回是否成功。失败只告警，由调用方决定是否降级。"""
    if KLINE_BACKEND == "json" or not code or not rows:
        return False
    conn = _kline_write_conn()
    if conn is None:
        return False
    try:
        import store as _store
        with _KLINE_LOCK:
            _store.save_kline(conn, code, rows)
        return True
    except Exception as exc:  # noqa: BLE001 - 主存储写入失败告警，不吞结果
        warnings.warn(f"kline.db 写入失败({code}): {exc}", stacklevel=2)
        return False


def _kline_meta(code: str) -> Optional[Dict[str, Any]]:
    """读 kline.db 元信息；库不可用/无记录返回 None。"""
    if KLINE_BACKEND == "json":
        return None
    conn = _kline_read_conn()
    if conn is None:
        return None
    try:
        import store as _store
        with _KLINE_LOCK:
            return _store.get_kline_meta(conn, code)
    except Exception:  # noqa: BLE001
        return None


def _kline_meta_map(codes: Iterable[str]) -> Optional[Dict[str, Dict[str, Any]]]:
    """批量读 kline.db 元信息；库不可用/异常返回 None（调用方回落逐票口径）。"""
    if KLINE_BACKEND == "json":
        return None
    conn = _kline_read_conn()
    if conn is None:
        return None
    try:
        import store as _store
        with _KLINE_LOCK:
            return _store.load_kline_meta_map(conn, list(codes))
    except Exception:  # noqa: BLE001
        return None


def _kline_append(code: str, new_rows: List[Dict[str, Any]]) -> int:
    """向 kline.db 既有行尾追加新 bar；返回总根数，0 表示回落整票写路径。"""
    if KLINE_BACKEND == "json" or not code or not new_rows:
        return 0
    conn = _kline_write_conn()
    if conn is None:
        return 0
    try:
        import store as _store
        with _KLINE_LOCK:
            return int(_store.append_kline_rows(conn, code, new_rows) or 0)
    except Exception as exc:  # noqa: BLE001 - 追加失败回落整票写路径
        warnings.warn(f"kline.db 追加失败({code}): {exc}", stacklevel=2)
        return 0


def _cache_last_date(code: str) -> Optional[str]:
    """缓存末日：db 模式优先 kline.db 元信息，缺失时只读回退 JSON 头。"""
    if KLINE_BACKEND != "json":
        meta = _kline_meta(code)
        if meta and meta.get("last_date"):
            return str(meta["last_date"])
    return _head_last_date(_cache_path(code))


def _cache_exists(code: str) -> bool:
    """缓存是否存在：db 模式优先 kline.db，缺失时只读回退 JSON 文件。"""
    if KLINE_BACKEND != "json":
        if _kline_meta(code) is not None:
            return True
    return _cache_path(code).exists()


def _cache_sig(code: str) -> Optional[Tuple[int, int]]:
    """快速缓存 key 用的行情签名：db 模式取 kline.db 元信息，缺失回退 JSON stat。"""
    if KLINE_BACKEND != "json":
        meta = _kline_meta(code)
        if meta:
            raw = f"{meta.get('last_date')}|{meta.get('n')}|{meta.get('raw_n')}|{meta.get('updated_at')}"
            import hashlib
            sig = int(hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16], 16)
            return int(meta.get("raw_n") or meta.get("n") or 0), sig
    try:
        st = _cache_path(code).stat()
        return int(st.st_size), int(st.st_mtime_ns)
    except OSError:
        return None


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


SRC_SEGMENTS_KEEP = 12  # v7.93r：每票缓存保留最近 12 条来源段（约 12 次写盘）


def _cache_src_segment(src: str, rows: List[Dict[str, Any]], prev_last: Optional[str],
                       fresh_first: str = "") -> Optional[Dict[str, str]]:
    """v7.93r（REQ-012）：生成一条数据来源段，回答「这段 bar 来自哪个源、哪天写入」。

    src ∈ {snap, incremental, full, tencent}。full/tencent 是整文件重建，起点取 rows 首日；
    snap/incremental 只标新增的尾部区间（起点 = 第一条晚于 prev_last 的行）。没有新增行返回 None。
    """
    if not rows or not src:
        return None
    if src in ("full", "tencent"):
        # full/tencent 是整文件重建：起点取**本次抓到的首日**（fresh_first），
        # 不能用 rows[0] —— 旧缓存前缀被保留时 rows[0] 是上一来源的早期历史。
        frm = fresh_first or str(rows[0].get("d") or "")[:10]
    else:
        frm = ""
        for r in rows:
            d = str(r.get("d") or "")[:10]
            if not prev_last or d > prev_last:
                frm = d
                break
        if not frm:
            return None
    return {
        "from": frm,
        "to": str(rows[-1].get("d") or "")[:10],
        "src": src,
        "at": _dt.datetime.now().isoformat(timespec="seconds"),
    }


def _write_cache(path: Path, rows: List[Dict[str, Any]],
                 src: Optional[str] = None,
                 prev_rows: Optional[List[Dict[str, Any]]] = None,
                 prev_last: Optional[str] = None) -> List[Dict[str, Any]]:
    """落盘并返回**合并后**的行：盘上与内存同口径，避免「文件长、本票分析却用短历史」。

    v7.93r（REQ-012）：src 记录本次写入的数据来源，追加到 payload **末尾**的 src_segments
    （保留最近 SRC_SEGMENTS_KEEP 段）。放末尾是为了让 _head_last_date 仍能在头 512B 命中
    last_date；_load_cache_payload 只读 rows/last_date，多余键天然忽略，不破坏既有消费者。
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)  # P0-4：目录被外部删除时兜建，不因缺目录丢缓存
    # B1：停牌条 + 0 值价 bar 一律不落盘（旧路径靠 t="0" 剔除，快照路径无 tradestatus，
    # 由价格/成交量校验拦下，这里再做一道通用兜底）。
    rows = _drop_bad_bars([r for r in rows if r.get("t", "1") != "0"])
    fresh_first = str(rows[0].get("d") or "")[:10] if rows else ""
    code = _kline_code_from_path(path)
    use_db = KLINE_BACKEND != "json" and code is not None
    # A3（cachefix 20261102）：腾讯兜底硬顶 1411 根、起点固定 2021-01-04，整文件覆盖会把
    # 长历史砍短（科创板 592 只 / 今日全市场 858 只已中招）。覆盖前保留旧缓存中早于新首日
    # 的行（旧前缀 + 新数据，日期严格递增无重叠），杜绝“用短历史换长历史”。
    old_rows: List[Dict[str, Any]] = []
    old_last: Optional[str] = None
    old_segs: List[Dict[str, Any]] = []
    if use_db:
        if prev_rows is not None:
            raw = prev_rows
            old_last = prev_last or None
        else:
            old_payload = _load_cache_payload(code, allow_write=False) or {}
            raw = old_payload.get("rows")
            old_last = old_payload.get("last_date") or None
        if isinstance(raw, list):
            old_rows = _drop_bad_bars(
                [r for r in raw if isinstance(r, dict) and r.get("d") and r.get("t", "1") != "0"]
            )
    elif path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                raw = payload.get("rows")
                old_last = payload.get("last_date") or None
                if isinstance(payload.get("src_segments"), list):
                    old_segs = [s for s in payload["src_segments"] if isinstance(s, dict)]
            else:
                raw = payload
            if isinstance(raw, list):
                old_rows = _drop_bad_bars(
                    [r for r in raw if isinstance(r, dict) and r.get("d") and r.get("t", "1") != "0"]
                )
        except Exception:
            old_rows = []
    # v7.93s：legacy list 形态缓存没有 last_date 键，old_last 会是 None，导致 _cache_src_segment
    # 把整段历史都当成「本次新增」标成本次来源。用旧 rows 末日兜底（仍无旧数据时才保持 None）。
    if not old_last and old_rows:
        old_last = str(old_rows[-1].get("d") or "")[:10] or None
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
    # v7.93r（REQ-012）：来源段放 payload 末尾（先 rows 后 src_segments），
    # 保证 _head_last_date 读头 512B 仍能取到 last_date。
    seg = _cache_src_segment(src or "", rows, old_last, fresh_first)
    if seg:
        payload["src_segments"] = (old_segs + [seg])[-SRC_SEGMENTS_KEEP:]
    elif old_segs:
        payload["src_segments"] = old_segs[-SRC_SEGMENTS_KEEP:]
    # schema=2：行字段为 d/o/h/l/c/v/a/t（完整 OHLCV），结构分直接消费本缓存。
    payload["schema"] = 2
    if use_db:
        # P0 行情数据库化（2026-12-17）：db 模式只写 kline.db，不再写 screen_cache JSON。
        # 写库失败直接抛给上层（fetch 捕获告警），不静默丢主存储。
        if not _kline_write_rows(code or "", rows):
            raise RuntimeError(f"kline.db 写入失败({code})")
    else:
        _atomic_write_json(path, payload)
        _kline_write_rows(code or "", rows)
    # P1 精简镜像增量追加（2026-12-10）：写盘后同步覆盖 mirror parquet。
    # 异常静默忽略——mirror 是副产物，不影响主流程。
    _maybe_refresh_bar_mirror(path, rows)
    return rows


def _maybe_refresh_bar_mirror(path: Path, rows: List[Dict[str, Any]]) -> None:
    """updating 阶段 screen_cache 落盘后，增量追加 mirror parquet。

    前置条件（都满足才执行，任一不满足直接 return）：
      1. CHANLUN_BAR_MIRROR_AUTO != "0"（默认开启）
      2. mirror 目录 data/ohlcv_v2 存在
      3. path 能解析出 valid symbol（sh/sz/bj + 6 位数字）
    后置：覆盖写 mirror parquet（gzip），不碰 manifest（批量构建时管理）。
    """
    try:
        if os.environ.get("CHANLUN_BAR_MIRROR_AUTO", "1") == "0":
            return
        import re as _re
        m = _re.match(r"^([a-z]{2})_(\d{6})\.json$", path.name)
        if not m or m.group(1) not in ("sh", "sz", "bj"):
            return
        mirror_dir = path.parent.parent / "ohlcv_v2"
        if not mirror_dir.is_dir():
            return
        mirror_path = mirror_dir / f"{m.group(1)}_{m.group(2)}.parquet"
        try:
            import pandas as _pd
        except ImportError:
            return
        ROW_FIELDS = ["d", "o", "h", "l", "c", "v", "a", "t"]
        data = {f: [] for f in ROW_FIELDS}
        for row in rows:
            if not isinstance(row, dict):
                continue
            for f in ROW_FIELDS:
                data[f].append(row.get(f))
        df = _pd.DataFrame(data)[ROW_FIELDS]
        for col in ("o", "h", "l", "c", "v", "a"):
            if col in df.columns:
                df[col] = _pd.to_numeric(df[col], errors="coerce")
        # 原子写：tmp + replace
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".parquet", dir=str(mirror_dir))
        os.close(tmp_fd)
        try:
            df.to_parquet(tmp_path, engine="pyarrow", compression="gzip", index=False)
            os.replace(tmp_path, mirror_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception:
        pass  # 任何异常静默忽略


def _next_business_day(dstr: str) -> str:
    day = _dt.date.fromisoformat(dstr) + _dt.timedelta(days=1)
    while day.weekday() >= 5:
        day += _dt.timedelta(days=1)
    return day.isoformat()


# v7.93r（REQ-012）：缓存末日到目标日的日历跨度上限。超过即不计算缺口序列（回落单票 fetch），
# 防止用一年前的缓存去算几百天缺口、白白占内存与预算。
GAP_CAL_MAX_SPAN = 400


def _trading_days_between(last_date: str, end: str) -> List[str]:
    """返回 (last_date, end] 内的交易日序列（升序、含 end）。

    只用退化交易日历（周末 + KNOWN_MARKET_HOLIDAYS），不查网络。任何解析异常或跨度过大
    返回 [] —— 调用方一律按「没有可用快照」处理，回落单票 fetch（宁可慢，不许拼错）。
    """
    try:
        start = _dt.date.fromisoformat(last_date)
        stop = _dt.date.fromisoformat(end)
    except Exception:
        return []
    if stop <= start or (stop - start).days > GAP_CAL_MAX_SPAN:
        return []
    out: List[str] = []
    cur = start + _dt.timedelta(days=1)
    while cur <= stop:
        if _is_trading_day(cur):
            out.append(cur.isoformat())
        cur += _dt.timedelta(days=1)
    return out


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
    """读取新格式缓存；不存在时尝试迁移旧格式 {code}_{asof}.json（不删旧文件）。

    2026-12-17 P0：db 模式下 kline.db 是唯一主存储，优先读库；库不可用/无记录时才只读
    回退 screen_cache JSON 旧快照，不再与 JSON 比新旧。
    """
    if KLINE_BACKEND != "json":
        _db_rows = _kline_read_rows(code)
        if _db_rows:
            _db_last = str(_db_rows[-1].get("d") or "")[:10]
            return {"rows": _db_rows, "last_date": _db_last}
    path = _cache_path(code)
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            rows = payload["rows"] if isinstance(payload, dict) else payload
            if isinstance(rows, list):
                rows = _drop_bad_bars(rows)  # B1：旧缓存里若已混入 0 值停牌 bar，读取即剔除
            if rows and any("t" not in r for r in rows):
                return None  # 旧缓存缺 tradestatus → 全量重拉，避免停牌根混入
            # 完整统一方案（2026-11-25）：schema=2 的行带开/收盘价，结构分直接吃本缓存。
            # 无 schema 标记即统一前旧缓存，全量重拉一次升级；不逐行查 o/c，
            # 因为 tencent 源系统性缺 2007-09-04，与 parquet 同缺，不应触发全量重拉。
            if isinstance(payload, dict) and payload.get("schema") != 2:
                return None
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
        if rows and any(("o" not in r) or ("c" not in r) for r in rows):
            return None  # 旧格式缺开/收盘价，不迁移，走全量重拉（完整统一方案）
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
        # 2026-11-25（完整统一方案）：一次查询带全 open/volume/amount，
        # 让 screen_cache 同时承载结构分需要的完整 OHLCV，不再另建 data/ohlcv。
        rs = bs.query_history_k_data_plus(
            code,
            "date,open,high,low,close,volume,amount,tradestatus",
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="3",
        )
        rows: List[Dict[str, Any]] = []
        while (rs.error_code == "0") & rs.next():
            r = rs.get_row_data()
            if r[2] and r[3]:
                # tradestatus: 1=正常交易, 0=停牌（交易师不画停牌 K 线）
                rows.append({
                    "d": r[0],
                    "o": float(r[1]) if r[1] else None,
                    "h": float(r[2]),
                    "l": float(r[3]),
                    "c": float(r[4]) if r[4] else None,
                    "v": float(r[5]) if r[5] else 0.0,
                    "a": float(r[6]) if r[6] else 0.0,
                    "t": r[7] if len(r) > 7 and r[7] else "1",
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
    """腾讯公开日线兜底，转成 screener 内部格式 [{d,o,h,l,c,v,a,t}]（完整 OHLCV）。"""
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
            close = float(b.get("close") or b["high"])
            volume = float(b.get("volume") or 0.0)  # providers.tencent_bars 已 ×100（股）
            out.append({
                "d": str(b["date"])[:10],
                "o": float(b.get("open") or close),
                "h": float(b["high"]),
                "l": float(b["low"]),
                "c": close,
                "v": volume,
                "a": close * volume,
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
SNAP_BUDGET_SEC = 15.0  # S2（审查修复）：单日缺口预取总预算，必须远小于任务看门狗 60s
SNAP_MAX_FAIL = 2  # S2：连续失败批次上限，达到即放弃预取（回落 baostock 增量）
SNAP_CLOSE_AFTER = "150030"  # S1：腾讯时间戳须 >= 15:00:30，避免 15:00 整点的半根 bar
# v7.93r（REQ-012）：多日缺口快照。缺口 > SNAP_GAP_MAX_DAYS 个交易日不预取（回落单票 fetch）；
# SNAP_GAP_LIMIT 是 kline/kline 的「条数上限」参数（实测 limit=10 时 16 日窗口只回最后 10 根），
# 必须 >= 缺口交易日数，且仍以「日期集合完全相等」为最终判据。
# v7.94j（取数层优化，口径零改动）：上限 10 -> 400，与 GAP_CAL_MAX_SPAN=400（自然日）对齐，
# 即「缓存末日到目标日跨度在 400 自然日内」的票都先走 8 并发 HTTP 补数；400 自然日最多约
# 280 个交易日，故 400 这个值实际由日历跨度门兜底。补数失败/日集合不等仍回落串行 baostock。
SNAP_GAP_MAX_DAYS = 400
SNAP_GAP_LIMIT = 12  # 单个区间请求的条数下限；实际按缺口动态取 max(本值, 缺口天数+2)
SNAP_GAP_WORKERS = 8  # 实测 16 并发亦可，取 8 留余量
SNAP_GAP_BUDGET_SEC = 40.0  # v7.93s：必须短于 60s 看门狗并留余量；单请求 timeout=min(10, 剩余预算)
SNAP_GAP_MAX_FAIL = 8  # 连续失败票数达到即中止区间快照（数据源整体不可用）
# v7.93s：心跳按 chunk（<= SNAP_GAP_WORKERS 票）回调一次，不设累计票数阈值。
# 最坏无心跳窗口 ≈ 单 chunk 耗时（理论上界 = min(10s 单请求超时, 剩余预算) × 1 轮），
# 且预算 40s 封顶；小池（多日票 < 8）同样至少回调一次。


def _prime_snapshot(codes: Iterable[str], end: str,
                    on_progress: Optional[Callable[[], None]] = None) -> Dict[str, int]:
    """批量预取缺口 bar 到 _SNAP_BARS。任何异常都不影响原增量逻辑（只是少了一条捷径）。

    v7.93r（REQ-012）：从「只能补 1 个交易日」扩展为「覆盖 缓存末日..end 的多日缺口」。
      - 先读缓存头（_head_last_date）算每票缺口交易日集合 G（_trading_days_between）；
      - |G| == 1：走原 40 只/批 qt.gtimg.cn 报价路径，时间戳/三证/预算/连续失败逻辑不变；
      - 2 <= |G| <= SNAP_GAP_MAX_DAYS：逐票 kline/kline 区间请求（8 并发、40s 预算、
        每 chunk（<=8 票）回调一次心跳）；
      - |G| > SNAP_GAP_MAX_DAYS：不预取，回落单票 fetch（宁可慢，不许拼错）。
    _SNAP_BARS[code6] = {"days": {日: (o, h, l, c, v, a)}, "lo": 首日, "hi": 末日}。
    多日路径逐根校验 h>0 / l>0 / l<=h / volume>0（与单日路径同口径），0 量 bar 一律不写入。

    S1/S2/B1（审查修复，单日路径）：
      - 时间戳 < 15:00:30 视为未收盘，拒收（stats["time"]）；
      - 总预算 SNAP_BUDGET_SEC，连续 SNAP_MAX_FAIL 批失败即 break（绝不 8×10s 串行）；
      - 价 <=0 / low>high / 成交量 0 的停牌快照拒收（stats["bad"]），这些票回落 baostock 原路径，
        由 tradestatus 判定（不硬编码交易状态）。
    """
    _SNAP_BARS.clear()
    stats = {"ok": 0, "total": 0, "time": 0, "bad": 0, "gap_ok": 0, "gap_miss": 0,
             "gap_fail": 0, "gap_abort": 0, "gap_budget": 0, "gap_days": 0, "skip_far": 0,
             "rt_mismatch": 0}
    started = time.monotonic()
    try:
        from urllib.request import Request, urlopen
    except Exception:
        return stats

    # 1) 缺口分组：只读缓存头 512B，不解析 rows
    single: List[str] = []
    multi: List[Tuple[str, List[str]]] = []
    n_codes = 0
    for code in codes:
        n_codes += 1
        try:
            last = _cache_last_date(code)
        except Exception:
            last = None
        if not last or last >= end:
            continue
        days = _trading_days_between(last, end)
        if not days:
            # 跨度 > GAP_CAL_MAX_SPAN 或日期解析失败：不预取，回落单票 fetch。
            # 计入 skip_far 便于运维区分「没缺口」与「缺口太远/头信息坏了」。
            stats["skip_far"] += 1
            continue
        if len(days) == 1:
            single.append(code)
        elif len(days) <= SNAP_GAP_MAX_DAYS:
            multi.append((code, days))
        else:
            stats["skip_far"] += 1

    # 2) 单日缺口：原批量报价路径（逻辑不变，仅落点改为统一结构）。
    #    REQ-023：日期 != want 的票不再丢弃，转入 multi 队列走 REQ-012 历史区间路径补这一根。
    want = end.replace("-", "")
    qcodes = [c.replace(".", "") for c in single]
    q2full = {c[-6:]: c for c in single}
    dropped_rt = []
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
                # REQ-023：报价日期 != want（跨日跑批时报价日期恒为当日）→ 降级走多日历史路径
                stats["rt_mismatch"] += 1
                dropped_rt.append(fields[2])
                continue
            if fields[30][8:14] < SNAP_CLOSE_AFTER:
                stats["time"] += 1
                continue
            try:
                o = float(fields[5])
                c = float(fields[3])
                h = float(fields[33])
                l = float(fields[34])
                vol = float(fields[6] or 0) * 100.0  # 腾讯报价成交量单位「手」→「股」
            except ValueError:
                continue
            # B1：停牌/无成交快照是 0 值 bar（腾讯 [33]/[34]=0、成交量 0）。放行条件必须
            # 三证齐全（价>0、low<=high、成交量>0、且已过 15:00:30），否则不预取。
            if h <= 0 or l <= 0 or l > h or vol <= 0:
                stats["bad"] += 1
                continue
            # 完整统一方案：快照同样落完整 OHLCV（开/收来自 [5]/[3]，成交额取 [35] 第三段）
            if o <= 0 or c <= 0 or not (l <= min(o, c) and h >= max(o, c)):
                stats["bad"] += 1
                continue
            amt = 0.0
            try:
                amt = float((fields[35] or "").split("/")[2])
            except (IndexError, ValueError):
                amt = c * vol
            _SNAP_BARS[fields[2]] = {"days": {end: (o, h, l, c, vol, amt)}, "lo": end, "hi": end}

    # REQ-023：日期不符的票并入 multi 队列（同一历史区间路径、同一 40s 预算、同一心跳粒度）
    if dropped_rt:
        for code6 in dropped_rt:
            full = q2full.get(code6)
            if not full:
                continue
            try:
                last = _cache_last_date(full)
            except Exception:
                last = None
            if not last or last >= end:
                continue
            days = _trading_days_between(last, end)
            if days and len(days) <= SNAP_GAP_MAX_DAYS:
                multi.append((full, days))
    if multi:
        stats["gap_days"] = max(len(d) for _, d in multi)


    # 3) 多日缺口：逐票区间日线。日期集合必须与缺口完全相等，否则该票不写入（回落单票 fetch）。
    if multi:
        try:
            from concurrent.futures import ThreadPoolExecutor as _TPE
        except Exception:
            _TPE = None  # type: ignore[assignment]
        gap_deadline = time.monotonic() + SNAP_GAP_BUDGET_SEC
        consecutive = 0
        for i in range(0, len(multi), SNAP_GAP_WORKERS):
            if _TPE is None or time.monotonic() >= gap_deadline:
                # v7.93s：预算耗尽的票单独计数，不混入 gap_fail、不推进 consecutive
                stats["gap_budget"] += len(multi) - i
                break
            chunk = multi[i:i + SNAP_GAP_WORKERS]

            def _one(item: Tuple[str, List[str]]) -> Tuple[str, List[str], Any, Optional[str]]:
                _code, _days = item
                _q = _code.replace(".", "")
                # v7.94j：条数上限必须 >= 缺口交易日数，否则只回尾部若干根会让「日集合相等」判据
                # 直接失败（等于白请求）。缺口 <= GAP_CAL_MAX_SPAN(400 自然日) ≈ 280 个交易日，
                # 远小于腾讯实测上限（约 2000），故按缺口动态给值、仍以 SNAP_GAP_LIMIT 为下限。
                _limit = max(SNAP_GAP_LIMIT, len(_days) + 2)
                _remain = gap_deadline - time.monotonic()
                if _remain <= 0:
                    return _code, _days, None, "budget"
                # 施工单 20261208（P2）：HTTP 请求与解析收敛到 bar_source 共享函数
                # （原内联实现逐字段口径一致：行序 [日期,开,收,高,低,量(手)] / 手→股 /
                #  不合格行跳过 / 失败计数语义不变），screener 与 bar_source 不再各持一份。
                try:
                    _got = bar_source.tencent_interval_day_rows(
                        _q, _days[0], _days[-1], _limit, timeout=min(10, _remain))
                except Exception as exc:
                    return _code, _days, None, f"{type(exc).__name__}: {exc}"
                return _code, _days, _got, None

            with _TPE(max_workers=len(chunk)) as _ex:
                results = list(_ex.map(_one, chunk))
            for _code, _days, _got, _err in results:
                if _err == "budget":
                    # v7.93s：预算截断单独计数，不混入 gap_fail、不推进 consecutive
                    stats["gap_budget"] += 1
                    continue
                if _err:
                    stats["gap_fail"] += 1
                    consecutive += 1
                    continue
                consecutive = 0
                if not _got or set(_got) != set(_days):
                    stats["gap_miss"] += 1
                    continue
                bad_bar = False
                for _d in _days:
                    _o, _h, _l, _c, _v, _a = _got[_d]
                    if not (_o > 0 and _c > 0 and _h > 0 and _l > 0
                            and _l <= _h and _v > 0
                            and _l <= min(_o, _c) and _h >= max(_o, _c)):
                        bad_bar = True
                        break
                if bad_bar:
                    stats["gap_miss"] += 1
                    continue
                _SNAP_BARS[_code[-6:]] = {"days": {_d: _got[_d] for _d in _days},
                                          "lo": _days[0], "hi": _days[-1]}
                stats["gap_ok"] += 1
            if consecutive >= SNAP_GAP_MAX_FAIL:
                stats["gap_abort"] = 1
                break
            # v7.93s：每个 chunk（<=8 票）回调一次心跳，小池同样至少一次。
            if on_progress is not None:
                try:
                    on_progress()
                except Exception:
                    pass

    if not _is_offline():
        import sys as _sys

        # G2（审查）：batches 用 ok/total，分母只含实际发过的批次。
        print(
            f"[screener] snapshot prime want={end} batches={stats['ok']}/{stats['total']} "
            f"cov={len(_SNAP_BARS)}/{n_codes} skip_bad={stats['bad']} skip_time={stats['time']} "
            f"rt_mismatch={stats['rt_mismatch']} "
            f"gap_days={stats['gap_days']} gap_ok={stats['gap_ok']} gap_miss={stats['gap_miss']} "
            f"gap_fail={stats['gap_fail']} gap_abort={stats['gap_abort']} "
            f"gap_budget={stats['gap_budget']} skip_far={stats['skip_far']} "
            f"secs={time.monotonic() - started:.1f}",
            file=_sys.stderr,
            flush=True,
        )
    return stats


def _snap_rows_for(code6: str, last_date: str,
                   end: str) -> Optional[List[Dict[str, Any]]]:
    """把快照翻译成本票要追加的 bar 列表；任何不完全匹配都返回 None（回落单票 fetch）。

    v7.93r（REQ-012）命中判据：快照日集合必须与 (last_date, end] 的交易日集合**完全相等**。
    逐根校验 h>0 / l>0 / l<=h；成交量>0 由预取侧（_prime_snapshot 的 _one）逐根校验后
    才写入 _SNAP_BARS，本函数不复核 volume。不补齐、不外推、不猜缺日。
    说明：停牌日腾讯是否返回 bar 属外部数据源行为，不是本函数的代码保证；v7.93s 起
    以 vol>0 作为代码侧冗余拦截，0 量 bar 在预取阶段即被拒收。
    """
    snap = _SNAP_BARS.get(code6)
    if not snap:
        return None
    days = snap.get("days") or {}
    want = _trading_days_between(last_date, end)
    if not want or set(days) != set(want):
        return None
    out: List[Dict[str, Any]] = []
    for d in want:
        try:
            o, h, l, c, v, a = days[d]
            o, h, l, c, v, a = float(o), float(h), float(l), float(c), float(v), float(a)
        except Exception:
            return None
        if not (h > 0 and l > 0 and l <= h):
            return None
        out.append({"d": d, "o": o, "h": h, "l": l, "c": c, "v": v, "a": a, "t": "1"})
    return out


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
    code_list = list(codes)
    meta_map = _kline_meta_map(code_list)
    for code in code_list:
        if meta_map is not None and code in meta_map:
            last = str(meta_map[code].get("last_date") or "")
        else:
            try:
                last = _cache_last_date(code)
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
    update_only: bool = False,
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
    # P1（施工单 20261217）：更新趟快路径。调用方只消费 diag、不消费返回行，
    # db 模式下读元信息 + 二进制列段追加，不整票解包/重打包；任一前提不满足即回落原路径。
    if (update_only and KLINE_BACKEND != "json"
            and not (CACHE_DIR.parent / "ohlcv_v2").is_dir()):
        _meta = _kline_meta(code)
        if _meta and _meta.get("last_date"):
            _last = str(_meta["last_date"])
            _n = int(_meta.get("n") or 0)
            _incr = _next_business_day(_last)
            if end <= _last or _incr > end:
                _mark(path="cache", queried_ok=False, net_ok=False, wrote=False,
                      last_date=_last, bars=_n)
                return []
            _snap = _snap_rows_for(code[-6:], _last, end)
            if _snap:
                _n_new = _kline_append(code, _snap)
                if _n_new:
                    _mark(path="snap", queried_ok=False, net_ok=True, wrote=True,
                          last_date=str(_snap[-1]["d"]), bars=_n_new,
                          snap_days=[r["d"] for r in _snap])
                    return []
            if TENCENT_GAP_FILL and _ACTIVE_PHASE != "screening":
                try:
                    _g_start = _next_business_day(_last)
                    _g_days = _trading_days_between(_last, end)
                    if _g_start <= end and _g_days and len(_g_days) <= SNAP_GAP_MAX_DAYS:
                        _g_rows = bar_source.tencent_gap_fill(code, _g_start, end)
                        _got_set = {r["d"] for r in _g_rows}
                        if _got_set and _got_set == set(_g_days):
                            _n_new = _kline_append(code, _g_rows)
                            if _n_new:
                                _mark(path="gap", queried_ok=False, net_ok=True, wrote=True,
                                      last_date=str(_g_rows[-1]["d"]), bars=_n_new,
                                      snap_days=[r["d"] for r in _g_rows])
                                return []
                except Exception:  # noqa: BLE001 - 回落原路径
                    pass
            if not bs_available and ensure_login is not None:
                try:
                    bs_available = bool(ensure_login())
                except Exception:
                    bs_available = False
            if bs_available and not _bs_poisoned():
                try:
                    _new_rows = _query_rows(code, _incr, end)
                except _BS_DOWN_ERRORS as exc:
                    _poison_bs(f"{type(exc).__name__}: {exc}")
                    _mark(path="cache_only", queried_ok=False, net_ok=False, wrote=False,
                          reason=str(exc), last_date=_last, bars=_n)
                    return []
                except Exception as exc:
                    _mark(path="cache_only", queried_ok=False, net_ok=False, wrote=False,
                          reason=str(exc), last_date=_last, bars=_n)
                    return []
                if not _new_rows:
                    _mark(path="no_new", queried_ok=True, net_ok=True, wrote=False,
                          last_date=_last, bars=_n)
                    return []
                if _new_rows[0]["d"] > _last:
                    _clean = _drop_bad_bars(
                        [r for r in _new_rows if r.get("t", "1") != "0"])
                    if _clean:
                        _n_new = _kline_append(code, _clean)
                        if _n_new:
                            _mark(path="incremental", queried_ok=True, net_ok=True, wrote=True,
                                  last_date=str(_clean[-1]["d"]), bars=_n_new)
                            return []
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
        snap_days: List[str] = []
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
            # C（cachefix 20261103）：批量快照命中则直接追加，省掉一次 baostock 往返。
            # v7.93r（REQ-012）：判据从「快照日 == 次一交易日」升级为「快照日集合 ==
            # (last_date, end] 的交易日集合」，支持 2..SNAP_GAP_MAX_DAYS 日缺口；
            # 缺日/多日/0 值 bar 一律返回 None → 回落下面的单票 fetch（宁可慢，不许拼错）。
            if rows and rows[-1]["d"] != end:
                snap_rows = _snap_rows_for(code[-6:], last_date, end)
                if snap_rows:
                    merged = rows + snap_rows
                    path_name = "snap"
                    snap_days = [r["d"] for r in snap_rows]
        # 施工单 20261208（P2）：腾讯区间缺口补齐，先于 baostock 串行增量。
        # 场景：_prime_snapshot 未覆盖（|G|>SNAP_GAP_MAX_DAYS 未预取 / bs 熔断窗口 / 盘中
        # 未收盘报价不可用）而 baostock 又要排队串行会话的尾段缺口。10s 超时的单票 HTTP，
        # 判据与 snap 路径同款「日期集合完全相等」——退化日历误判只会 miss 回落到
        # baostock 原路径，绝不会拼错数据。仅非 screening 阶段生效（M06 验收 #4：
        # 阶段二零网络纪律不变；阶段一本来就以网络补数为主，本项把其中排队最贵的
        # baostock 串行增量换掉）。
        if (merged is None and last_date and rows and rows[-1]["d"] != end
                and TENCENT_GAP_FILL and _ACTIVE_PHASE != "screening"):
            try:
                _g_start = _next_business_day(last_date)
                _g_days = _trading_days_between(last_date, end)
                if _g_start <= end and _g_days and len(_g_days) <= SNAP_GAP_MAX_DAYS:
                    _g_rows = bar_source.tencent_gap_fill(code, _g_start, end)
                    _got_set = {r["d"] for r in _g_rows}
                    if _got_set and _got_set == set(_g_days):
                        merged = rows + _g_rows
                        path_name = "gap"
                        snap_days = [r["d"] for r in _g_rows]
            except Exception:  # noqa: BLE001 - 任何异常回落 baostock 原路径
                pass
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
                rows = _write_cache(path, merged, src=path_name,
                                    prev_rows=rows, prev_last=last_date) or merged
                wrote = True
            except BsHistoryTooShort:
                raise  # P0-2 拒写：必须冒泡成该票错误，不能被降级吞掉
            except Exception as exc:
                rows = merged
                warnings.warn(f"缓存写入失败({code}): {exc}", stacklevel=2)
        _mark(path=path_name or "cache_only", queried_ok=queried_ok,
              net_ok=bool(queried_ok or path_name in ("snap", "incremental", "full", "tencent", "gap")),
              wrote=wrote, snap_days=snap_days)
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
            rows = _write_cache(path, rows, src=path_name) or rows
            wrote = True
        except BsHistoryTooShort:
            raise  # P0-2 拒写：新票无旧数据可拼 → 该票报错缺失
        except Exception as exc:
            warnings.warn(f"缓存写入失败({code}): {exc}", stacklevel=2)
    _mark(path=path_name, queried_ok=(path_name == "full"), net_ok=True, wrote=wrote)
    return _finish(rows)


_A_SHARE_SH = ("600", "601", "603", "605", "688", "689")  # 689=科创板 CDR 号段（sh.689009 九号公司类）
_A_SHARE_SZ = ("000", "001", "002", "003", "300", "301", "302")  # 302=创业板 2025-02 启用号段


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


_SEG1_REASONS = ("ok", "no_t2", "empty_pool", "running", "T1<60", "dev>5")


def _seg1_stats_count(chains: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """v7.93z2（REQ-024）：外层终1 拒因分布（按门分列）。仅计数披露，不影响任何判定。"""
    out = {k: 0 for k in _SEG1_REASONS}
    for x in chains:
        r = str(x.get("seg1_reason") or "")
        if r in out:
            out[r] += 1
    return out


def _merge_seg1_stats(dst: Dict[str, int], src: Optional[Dict[str, int]]) -> None:
    for k, v in (src or {}).items():
        dst[k] = int(dst.get(k) or 0) + int(v or 0)


def _clear_analyze_cache() -> None:
    """任务级清理结构分析缓存：只影响命中率，不影响任何数值（引用已取出的结果不受影响）。"""
    try:
        from chanlun_visual.engine import clear_analyze_cache
    except Exception:  # noqa: BLE001 - 可视化层缺失时选股链照常工作
        return
    try:
        clear_analyze_cache()
    except Exception:  # noqa: BLE001
        pass


def finalize_scan_result(
    asof: str,
    total: int,
    hits: List[Dict[str, Any]],
    rejected: List[Dict[str, Any]],
    errors: List[Dict[str, str]],
    started: float,
    observed: Optional[List[Dict[str, Any]]] = None,
    seg1_stats: Optional[Dict[str, int]] = None,
    bars_by_code: Optional[Dict[str, Any]] = None,
    on_score_progress: Optional[Callable[[int, int], None]] = None,
    defer_scoring: bool = False,
) -> Dict[str, Any]:
    """同票同链去重 + 结构六档排序 + 汇总（供 scan 与后台任务共用）。

    2026-11-04 用户裁定：去重不得再用 dev 等数字比大小；排序键由 v793_rules.rank_items 给出
    （结构合法 > 买卖点类型 > 级别 > 共振 > 完备性 > 稳定兜底），数字不进键。

    bars_by_code / on_score_progress 只影响「结构分怎么取数/怎么报进度」，不改变任何口径：
    不传时与旧版逐字段一致。

    defer_scoring（2026-11-21 异步化）：True 时只做「快速段」——结构分占位 None、
    保留 strength_score、不重排（顺序 = rank_items 的结果），由调用方后台补算后回填并重排。
    False（默认）时走原同步路径 apply_to_result，行为与改造前逐字段一致。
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
    # v7.93o 人工确认队列：预留挂载位，当前不产出任何字段，也不参与任何计算。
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
        # v7.95s：补偿链自身不参与共振，resonance 恒 False
        item["resonance"] = (False if item.get("orphan_son")
                             else res_by.get((item["code"], bool(item["up"])), False))
        s, ss = strength_by.get((item["code"], bool(item["up"])), (None, None))
        item["strength"] = s
        item["strength_score"] = ss
        # B5 契约：fundamental 可空字段（未配置时为 null，前端显示「基本面 · 未接入」）
        item["fundamental"] = None
        # v7.96k（2026-12-06）：起点池标签按当前口径刷新。④ 结果缓存里的 hits 可能来自
        # 旧版口径（起点池已改 segseg 走势端点，旧标签仍写「确认层」），缓存命中票必须重标。
        if item.get("pool_srcs") or item.get("pool_src"):
            item["start_label"] = _pool_start_label(
                item.get("pool_srcs"), item.get("pool_src"), bool(item.get("up")))
    # v7.95s：补偿链不参与排序池。先分区，只对非补偿链编号；
    # 非补偿链的输入集合与基线完全相同 → seq_no / order_basis / order_key_idx 逐条相等。
    _non = [h for h in hits if not h.get("orphan_son")]
    _orph = [h for h in hits if h.get("orphan_son")]
    _non = v793_rules.rank_items(_non)
    if SORT_BY_REPLICATION:
        _non.sort(key=lambda h: (-int(h.get("pc_layer_count") or 1),
                                 -int(h.get("pc_depth") or 1)))
    for _h in _orph:
        _h["seq_no"] = None                    # 不占排序名次；前端 ?? MAX_SAFE_INTEGER 自然排末尾
        _h["order_basis"] = "补偿链·不参与排序"
        _h["order_key_idx"] = None
    hits = _non + _orph
    seq = sequence_top(points, limit=10)
    # 内部排序 rank 元组不外泄（legacy 本就没有；pattern 的可读拆解由 sort_key 披露）
    for p in list(points) + list(seq):
        p.pop("__ranks", None)
    payload = {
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
                          + ("|pair=child.pos in father(end1,end2) open|father_pos first"
                             if REPL_PAIR_BY_CHILD_POS else
                             "|pair=child.pos==father.anchor_pos(strict)")),
            "groups": repl["groups"],
            "summary": repl["summary"],
        },
        "layer_summary": {
            "双层": sum(1 for h in hits if h.get("layer") == "双层"),
            "单层": sum(1 for h in hits if h.get("layer") == "单层"),
            "total": len(hits),
        },
        "engine_version": ENGINE_VERSION,
        # v7.93z2（REQ-024）：外层终1 拒因分布（按门分列），additive 披露键
        "term1_gate_stats": dict(seg1_stats or {}),
    }
    # 不归一综合排序（2026-11-15 用户裁定）：数字分 1/3 + 结构分 1/3，只新增展示字段与
    # sequence 重排，不动 hits 的筛选/门控/强度。结构分单只失败不影响整批（缺失留空）。
    if defer_scoring:
        # 2026-11-21 异步化：这里只做快速段（不读盘、不算 analyze），结构分由后台补算。
        try:
            from chanlun_visual.ranking import apply_fast
            apply_fast(payload)
        except Exception as exc:  # noqa: BLE001 - 占位失败同样降级，不中断选股
            payload["scoring"] = {"available": False, "error": str(exc)}
    else:
        try:
            from chanlun_visual.ranking import apply_to_result
            # 任务级隔离：finalize 前清空分析缓存，避免上一任务 443 份完整分析常驻；
            # 本任务内同票涨/跌两条链仍复用（P0-B）。出口再清一次，把常驻峰值收回到零。
            _clear_analyze_cache()
            try:
                apply_to_result(
                    payload,
                    bars_by_code=bars_by_code,
                    on_score_progress=on_score_progress,
                )
            finally:
                _clear_analyze_cache()
        except Exception as exc:  # noqa: BLE001 - 排序增强失败必须降级，不得中断选股
            payload["scoring"] = {"available": False, "error": str(exc)}
    return payload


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

    ① 池：SEG1_POOL=="seg_daily"（默认）用 origin_pool.seg_points_daily 同向（跌链 L / 涨链 H），
       SEG1_POOL=="pens" 用 struct_points 笔端点；窗口 c < b < last-t2pos。
       池取 _seg_disclosure(rows) / _pens_pool(rows) 的记忆化集合，同一票只算一次。
       v7.93v（REQ-017）：内层终1 不再走本函数（改笔端点池），本函数只服务「子层终1 校验」
       （v7.93x 起不再重选父层终1）；pool 参数与回落分支不复活。
       v7.93z（REQ-022）：池由周线段端点换成日线段端点，与父层终1 同口径。
       v7.93z3（REQ-025）：池换到笔端点；v7.93z4（REQ-026）随父层一起回退日线段端点，保留开关。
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
    if SEG1_POOL == "pens":
        src_pool = _pens_pool(rows, "H" if up else "L")
    else:
        _, _daily = _seg_disclosure(rows)
        src_pool = sorted(_daily["H" if up else "L"])
    cand = [b for b in src_pool if c < b < t2bar]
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


# v7.93z3（REQ-025）：子层终1 校验的候选池换到笔端点（与父层终1 同池）。
# 同一 rows 对象只算一次；只服务 _seg_end1_cands → v1_check，不参与任何选点。
_pens_pool_memo: List[Any] = []


def _pens_pool(rows: List[Dict[str, Any]], tp: str) -> List[int]:
    """笔端点 bar（升序，去重，按 type 拆分）；同一 rows 对象只计算一次。"""
    pool = _memo_by_rows(_pens_pool_memo, rows, lambda: {
        t: sorted({int(p[0]) for p in struct_points(rows) if p[1] == t})
        for t in ("L", "H")})
    return pool[tp]


# v7.93n：终1 重选后的三项披露字段（seg_dist / seg_ok / term1_is_seg）重算。
# 口径与 analyze 首遍完全一致：seg_endpoint_bars（近似端点池）+ origin_pool.seg_points_daily。
# **只写披露字段**，绝不回灌 rule0 / 选点 / 链数 / 复制判定。
_seg_disclosure_memo: List[Any] = []


def _seg_disclosure(rows: List[Dict[str, Any]]) -> Tuple[set, Dict[str, set]]:
    """(近似端点 bar 集合, {L: 日线段端点, H: 日线段端点})；同一 rows 对象只计算一次。"""

    def _compute():
        ends = seg_endpoint_bars(rows)
        daily = {t: set(int(p["bar"]) for p in origin_pool.seg_points_daily(rows)
                        if p.get("type") == t) for t in ("L", "H")}
        return ends, daily

    return _memo_by_rows(_seg_disclosure_memo, rows, _compute)


def apply_two_level_selection(payload: Dict[str, Any], rows: List[Dict[str, Any]],
                              gate_set: set, pool_pos: set,
                              code: str) -> None:
    """对一条已过 rule0 的链做两级**同质校验 + 标注**（v7.93x = REQ-020，纯校验，不改选点）。

    口径（2026-11-11 用户定稿）：
      - 父层终1 一旦定下即既成事实，**本函数不再写 payload["v1"]**（原「撑两层取最早」/
        「单层池内极值兜底」两条改 v1 分支已删除，T1 / delta / dev / end1_* / seg_* 一律不动）；
      - 子层仍按原口径推一个「子层终1」：活口非空 -> max(alive)（时间最早）；否则合格候选内
        取价格极值（跌链最低 / 涨链最高，同价取 bar 最小）——**只用于校验**；
      - 同质判据 = dev_pm1(T1_parent, T1_child) <= DEV_TOL_AUDIT(5)（与终1 三道门同一把尺子）；
        同质 -> 标注 v1_dual="父（子）"；不同质 -> v1_hetero=True + repl_v1_hetero_children，
        该子层链在 build_replication_groups 配对时被跳过（结果即父子层不共振）。
      - 后因不改前果：任何路径都不借子层结果回写父层选点。
    v7.93k：gate 键带票号，两级只在本票内匹配（bar 下标是票内序号，跨票相等无结构含义）。
    v7.93n：code 必传（None/空串直接 raise）。
    """
    if not code:
        raise ValueError("apply_two_level_selection: code 必须显式传入（v7.93n 起必传）")
    up = bool(payload["up"])
    last = len(rows) - 1
    pos = int(payload["pos"])
    t2pos = int(payload["t2pos"])
    v1_parent = int(payload["v1"])
    c_bar = last - pos
    cands = _seg_end1_cands(rows, up, c_bar, t2pos, pos)
    alive = [v for v in cands
             if any((code, up, s, t2pos) in gate_set
                    for s in pool_pos if v > s > t2pos)]
    if alive:
        v1_child = max(alive)                    # 子层口径：时间最早（v1 最大 / bar 最小）
        layer = "双层"
    elif cands:
        # 子层口径兜底：合格候选内取池内极值（跌链 l 最低 / 涨链 h 最高），同价取 bar 最小（最早）
        h = [float(r["h"]) for r in rows]
        l = [float(r["l"]) for r in rows]
        bars = [last - v for v in cands]
        _src_p = h if up else l
        _, _at = _extreme_bars([(b, float(_src_p[b])) for b in bars], up)
        b = min(_at)
        v1_child = last - b
        layer = "单层"
    else:
        v1_child = None
        layer = "单层"

    # ---- 校验（不改 v1） ----
    if v1_child is None:
        child_dev, same = 999, None
        check = {"state": "none", "reason": "empty_pool"}
    else:
        child_dev = dev_pm1(pos - v1_parent, pos - v1_child)
        same = child_dev <= DEV_TOL_AUDIT
        check = {"state": "ok", "reason": "v1_same"} if same else \
                {"state": "reject", "reason": "v1_hetero"}
    payload["v1_parent"] = v1_parent
    payload["v1_child"] = v1_child
    payload["v1_child_dev"] = int(child_dev)
    payload["v1_same"] = same
    payload["v1_dual"] = (
        None if v1_child is None else
        ("%d（%d）" % (v1_parent, v1_child) if same else
         "%d（%d·异质dev=%d）" % (v1_parent, v1_child, child_dev)))
    # 同一双值的人读形态（bar 下标；括号内为子层推出的终1）
    payload["v1_dual_bar"] = (
        None if v1_child is None else
        ("%d（%d）" % (last - v1_parent, last - v1_child) if same else
         "%d（%d·异质dev=%d）" % (last - v1_parent, last - v1_child, child_dev)))
    payload["v1_check"] = check
    payload["v1_hetero"] = (same is False)
    # v7.93z5（REQ-027）：v1_hetero 退化为纯披露（v1_dual / v1_check 照旧输出），
    # 不再写 repl_v1_hetero_children，也不再参与任何配对判定（同质门已删）。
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
    # v7.95s：补偿链不参与父子配对（不建边、不派生内层链）
    if h.get("orphan_son"):
        return False
    try:
        pos_ = int(h["pos"])
        v1 = int(h["v1"])
        t2 = int(h["t2pos"])
        price = float(h["end2_price"])
    except (KeyError, TypeError, ValueError):
        return False
    return pos_ >= 0 and v1 > t2 >= 0 and price > 0


def _repl_build_buckets(hits: List[Dict[str, Any]]) -> Dict[tuple, List[Dict[str, Any]]]:
    """按 (code, up, t2pos) 分桶（v7.95y 起不再派生内层链）；由 build_replication_groups 直接调用。"""
    buckets: Dict[tuple, List[Dict[str, Any]]] = {}
    for h in hits:
        if not _repl_valid(h):
            continue
        key = (h["code"], bool(h.get("up")), int(h["t2pos"]))
        buckets.setdefault(key, []).append(h)
    # 2026-12-03 用户裁定（v7.95y）：内层链只做展示，不再派生虚拟节点进配对桶
    #   （原 _repl_inner_child 分支已删除）；父子层配对只认真实 hits。
    return buckets


def _repl_process_bucket(
    key: tuple, arr: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[int, Dict[str, Any]]]:
    """对单个桶做父子层配对，返回 (groups_for_bucket, per_hit_for_bucket)。"""
    groups: List[Dict[str, Any]] = []
    per_hit: Dict[int, Dict[str, Any]] = {}
    arr.sort(key=lambda x: -int(x["pos"]))
    n = len(arr)
    fathers = {id(x): [] for x in arr}
    children = {id(x): [] for x in arr}
    for i in range(n):
        for j in range(i + 1, n):
            f, s = arr[i], arr[j]
            if REPL_PAIR_BY_CHILD_POS:
                # 方案 A：用子链自身 pos 配对。
                #   ① father_pos 映射优先（子链派生时已写入父链 pos）；
                #   ② 无映射时回退：子链 pos 严格落在父链 (终1, 终2) 开区间内。
                #   派生内层节点的 pos=anchor_pos 天然满足 ②，成员保留但不再靠 anchor
                #   相等成边；同桶已保证同 t2pos。
                _fp = s.get("father_pos")
                if _fp is not None:
                    if int(_fp) != int(f["pos"]):
                        continue
                elif not (int(f["v1"]) > int(s["pos"]) > int(f["t2pos"])):
                    continue
            else:
                _nst = f.get("nest") or {}
                _anc = _nst.get("anchor_pos")
                if _anc is None:
                    _anc = (f.get("nest_inner") or {}).get("anchor_pos")
                if _anc is None or int(s["pos"]) != int(_anc):
                    continue
            if not _repl_price_near(f.get("end2_price"), s.get("end2_price")):
                continue
            fathers[id(s)].append(f)
            children[id(f)].append(s)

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
            _m = {
                "tag": x.get("tag"), "date": x.get("date"),
                "end1_date": x.get("end1_date"), "end2_date": x.get("end2_date"),
                "role": info["pc_role"], "depth": info["pc_depth"],
                "inner_chain": bool(x.get("inner_chain")),
                "pos": int(x["pos"]), "v1": int(x["v1"]), "t2pos": int(x["t2pos"]),
                "T1": x.get("T1"), "T2": x.get("T2"),
                "end1_price": x.get("end1_price"), "end2_price": x.get("end2_price"),
            }
            if REPL_PAIR_BY_CHILD_POS:
                # 方案 A：显式标出配对依据（derived_inner=派生内层成员，仅展示、不作配对依据）
                _m["pair_basis"] = (
                    None if not has_f else
                    "derived_inner" if x.get("inner_chain") else
                    "father_pos" if x.get("father_pos") is not None else "contain")
            members.append(_m)
        if gid is not None:
            groups.append({
                "group_id": gid, "code": key[0], "up": key[1],
                "end2_date": root.get("end2_date"), "end2_price": root.get("end2_price"),
                "size": len(comp), "max_depth": int(layer), "members": members,
            })
    return groups, per_hit


def build_replication_groups(hits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """全量父子层结构复制配对（v7.95i 增量改造后仍保留全量入口，供首次/缓存重建使用）。"""
    buckets = _repl_build_buckets(hits)
    groups: List[Dict[str, Any]] = []
    per_hit: Dict[int, Dict[str, Any]] = {}
    for key, arr in buckets.items():
        _g, _p = _repl_process_bucket(key, arr)
        groups.extend(_g)
        per_hit.update(_p)
    summary = {
        "groups": len(groups),
        "copy_groups": sum(1 for g in groups if g["max_depth"] >= 2),
        "multi_no_copy_groups": sum(1 for g in groups if g["size"] >= 2 and g["max_depth"] < 2),
        # v7.95s：未进 per_hit 的链（补偿链，_repl_valid=False）按 _repl_attach 的兜底单链计入，
        #         保证口径与 hits 最终 pc_role=="single" 的条数一致。
        "single_chains": sum(1 for h in hits
                             if (per_hit.get(id(h)) or {"pc_role": "single"}).get("pc_role") == "single"),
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


def _pool_start_label(srcs: Any, src: Any, low: bool = False) -> str:
    """起点池展示标签（P0 显式化，2026-11-27；只改展示，不动选点/判定/tag）。

    来源只读 merge_pool 的披露字段 srcs/src：
        含 fact_ 且含走势端点 -> 走势端点+事实点；仅 fact_ -> 事实点；
        seg_lv/seg_primary -> 线段端点（子链起点池）；
        默认模式（chan_segseg）下 seg_all 即走势端点；er 模式 -> 确认层。
    方向前缀沿用既有 tag 约定（H 起点 -> 池高，L 起点 -> 池低）。
    """
    _s = set(srcs or [])
    _raw = str(src or "")
    has_fact = any(str(x).startswith("fact_") for x in _s) or "fact_" in _raw
    has_seg_all = "seg_all" in _s or "seg_all" in _raw
    # v7.95k（2026-11-29）：走势端点（线段级走势类型端点，segseg_daily / segseg_daily_seg）
    # 单独成档，不再落入「确认层」兜底——原兜底把 segseg 端点误标成「确认层」，如 000266 的
    # 16/03/01@10.01（segseg[0] 终点，tier=primary）被显示为「池高·确认层」，实为走势端点。
    has_segseg = "segseg_daily" in _s or "segseg_daily" in _raw \
        or "segseg_daily_seg" in _s or "segseg_daily_seg" in _raw \
        or "segseg_end" in _s or "segseg_end" in _raw
    # 子链起点池 = 线段端点（seg_lv_daily / seg_lv，v7.96i），单独成档，不落入「确认层」兜底。
    has_seg_lv = "seg_lv" in _s or "seg_lv" in _raw
    # v7.96e（2026-12-04 用户裁定）起起点池主来源改为 chan segseg 走势首尾端点
    # （bundle["segseg_primary"]，src=="segseg_end"），但 _seg_all_points() 的输出契约
    # 仍沿用旧标记 src="seg_all" 以免影响入池/去重键。因此默认模式下 "seg_all" 实为走势端点，
    # 只有 CHANLUN_START_POOL_MODE="er"（旧 ER 段端点口径）才等价于「确认层」。
    if _START_POOL_MODE != "er" and has_seg_all:
        has_segseg = True
    prefix = "池低" if low else "池高"
    if has_segseg:
        return prefix + ("·走势端点+事实点" if has_fact else "·走势端点")
    if has_seg_lv:
        return prefix + "·线段端点"
    if has_fact and has_seg_all:
        return prefix + "·确认层+事实点"
    if has_fact:
        return prefix + "·事实点"
    return prefix + "·确认层"


def _resonance_detail(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "tag": item.get("tag"),
        # P0（2026-11-27）：起点池标签随链对象带出；草稿命中（子链等）缺字段时按
        # pool_srcs/pool_src 推导，缺什么就退回已存标签，UI 一律不因缺字段报错。
        # v7.96k（2026-12-06）：优先按当前口径实时推导——④ 结果缓存里存的是旧版标签
        # （起点池已改 segseg 走势端点，旧缓存仍写着「确认层」），缓存命中时也必须刷新。
        "start_label": (_pool_start_label(
            item.get("pool_srcs"), item.get("pool_src"), item.get("up") is True)
            if (item.get("pool_srcs") or item.get("pool_src"))
            else item.get("start_label")),
        "win": item.get("win"),
        "dev": item.get("dev"),
        "T1": item.get("T1"),
        "T2": item.get("T2"),
        "start_date": item.get("date"),
        "start_price": item.get("price"),
        # v7.94o2 方案 C：起点级别（primary=主起点 / secondary=次级起点，只做标注）
        "start_level": item.get("start_level"),
        "start_is_seg": item.get("start_is_seg"),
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
        # A链（趋势价格刻度）明细（对齐 num_evid.solve_segment：并入独立共振链）
        "achain": item.get("achain"),
    }


def _segment_endpoint_bars_sorted(rows: List[Dict[str, Any]]) -> List[int]:
    """线段端点 bar（升序）；与 analyze 内 seg_endpoint_bars 同源。"""
    h = [r["h"] for r in rows]
    l = [r["l"] for r in rows]
    # 与 chan_struct.pens 同口径传日期 D（同 seg_endpoint_bars）
    from p21_engine.chan_struct import _bi_cut_enabled
    d = [r["d"] for r in rows] if ("d" in rows[0] and _bi_cut_enabled()) else None
    kt, 笔尖 = build_bi_fml(h, l, D=d)
    return [j for j, v in enumerate(笔尖) if v is not None]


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

    # L6 区间套层级（2026-12-03 用户裁定 v7.95y）：内层链只做展示，不参与排序——
    #   本层恒记 1；nest_judged 仅用于标签披露（最小 Ti 作可读说明，不进紧凑排序）。
    nest_items = point.get("nest_judged") or []
    tis = [int((d.get("nest") or {}).get("Ti") or 0) for d in nest_items]
    tis = [x for x in tis if x > 0]
    ranks.append(1)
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
    # 2026-11-14 用户裁定（方案 C）：共振分优先，保证星级严格递减——共振分↓ → 独立起点数↓ → 日期↓ → 代码↑
    return (-int(point.get("strength_score") or 0),
            -int(point.get("independent_origins") or 0),
            -_date_key(point.get("date")), point["code"])


def build_resonance_points(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把命中明细聚合成共振点（纯派生，不改动 hits 本身）。"""
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for item in hits:
        # v7.95s：补偿链不参与同桶共振（不计 chain_count / min_dev / independent / level）
        if item.get("orphan_son"):
            continue
        groups.setdefault((item["code"], bool(item["up"])), []).append(item)

    points: List[Dict[str, Any]] = []
    for (code, up), items in groups.items():
        # 代表链：dev 最小 > 起点最早（2026-11-05 用户裁定：seg_ok 只披露，不参与任何排序）
        ordered = sorted(
            items,
            key=lambda x: (int(x.get("dev", 999)), -x["pos"]),
        )
        # v7.94o2（2026-11-18 用户裁定方案 C）：次级起点链仍出链、仍出现在 details，
        # 但不参与强共振记账（代表链 / 独立起点 / min_dev / 评分）。全组都是次级时
        # 仍按原口径算分，但 level 强制降为「单签」，不冒充强共振。
        basis = [it for it in ordered if it.get("start_level") != "secondary"]
        _secondary_n = len(ordered) - len(basis)
        secondary_only = not basis
        if secondary_only:
            basis = ordered
        _basis_ids = {id(it) for it in basis}
        rep = basis[0]
        tags: List[str] = []
        for item in basis:
            tag = item.get("tag")
            if tag not in tags:
                tags.append(tag)
        details = [_resonance_detail(item) for item in ordered]
        # 记账用明细（仅主起点；secondary_only 时等于全部）
        details_b = [d for it, d in zip(ordered, details) if id(it) in _basis_ids]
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
        nest_items = [d for d in details_b if (d.get("nest") or {}).get("ok")]     # 展示（不变）
        # 2026-12-03 用户裁定（v7.95y）：内层链只做展示，不参与共振记账——
        #   不再从 nest_judged 派生 chains / min_dev / independent_origins；
        #   nest_judged 仅随 point 输出，供前端与复核披露。
        nest_judged = [d for d in details_b if (d.get("inner") or {}).get("state") == "ok"]  # 仅披露
        # C链（价格刻度，2026-10-31 用户裁定）：成立即一条独立共振链，同样计入
        # min_dev 参与评分披露；chain_count 只披露；区间套与母链同为物理起点，
        # 故不增加 independent_origins。
        c_items = [d for d in details_b if (d.get("cchain") or {}).get("ok")]
        c_tags = [f"{d['tag']}·C链" for d in c_items]
        c_devs = [int(d["cchain"]["dev"]) for d in c_items]
        # A链（趋势价格刻度，对齐 num_evid.solve_segment）：成立即一条独立共振链，
        # 同样计入 min_dev；A链与 C链互斥（趋势→A、盘整→B/C），实际同票不会双成立。
        a_items = [d for d in details_b if (d.get("achain") or {}).get("ok")]
        a_tags = [f"{d['tag']}·A链" for d in a_items]
        a_devs = [int(d["achain"]["dev"]) for d in a_items]
        chains = tags + c_tags + a_tags
        min_dev = min([int(item.get("dev", 999)) for item in basis] + c_devs + a_devs)
        # 评分入参（复原自 2026-11-03 备份）：全链形态端点是否全部达标
        seg_ok_all = all(bool(item.get("seg_ok")) for item in basis)
        # 默认口径（3B，裁决 3）：hit_src=="A" 的链 pos 不计 independent_origins。
        #   关开关时 hit_src 字段不存在 → .get("hit_src") != "A" 恒真 → 与原逻辑完全等价。
        #   bug fix ③（架构师 2026-12-11）：hit_src 正确区分后（修①），A-only 被正确排除。
        _ind_pos = [int(it["pos"]) for it in basis if it.get("hit_src") != "A"]
        # v7.97a 父子共振（裁决 3）：A-only 子链满足父子对时，父子 pos 同时计入。
        #   bug fix ②（架构师 2026-12-11）：父链集合放宽为 hit_src 含 "A"/"B" 任一——
        #   父链若是 A 命中，它已过形态门（趋势），入口一（父链形态=趋势）自动满足；
        #   盘整 B 父只有子链共享 t2pos+同向才成立（入口二）。两入口合并为同一几何条件判定。
        if _ACHAIN_PARALLEL:
            _Fathers = {int(f["pos"]): f for f in basis
                        if f.get("hit_src") in ("A", "B", "B+A") and f.get("pc_role") in ("father", "single")}
            for it in basis:
                if it.get("hit_src") != "A":
                    continue
                _fp = int(it.get("father_pos") or -1)
                if _fp < 0:
                    continue
                _f = _Fathers.get(_fp)
                if _f is None:
                    continue
                # 父子对几何条件：共享 t2pos + 同向。
                # 父子派生约束已保证子链在父链区间 [终1, 终2] 内、反向段、共享终2。
                if int(_f["t2pos"]) != int(it["t2pos"]):
                    continue
                if bool(_f["up"]) != bool(it["up"]):
                    continue
                # R9（验收 v2 2026-12-11，2026-12-12 修正）：入口一（父链 hit_src 含 "A"）须补段级校验。
                #   笔级趋势（形态门 level="bi"）已保证父链 A 命中，但「父子共振判大级别趋势」
                #   要落到段级。父链段级盘整 → 虽然笔级趋势，仍不放行父子对。
                #   入口二（B 父 + A 子）保持几何条件不变（B 父已过 gate_b，段级合格由 gate_b 隐含）。
                #   段级 otype 由 analyze 写入父链 payload.achain.seg_otype（本函数无 rows，不能现算）。
                if "A" in str(_f.get("hit_src", "")):
                    if (_f.get("achain") or {}).get("seg_otype") != "趋势":
                        continue
                # bug fix ③（架构师 2026-12-11）：父子对成立时，父链若为 A-only 也需补回——
                #   它已被 L5258 排除却应计入独立起点。双命中父链已在 _ind_pos 里，A-only 父链不在。
                _ind_pos.append(int(it["pos"]))
                if _f.get("hit_src") == "A":
                    _ind_pos.append(int(_f["pos"]))
        independent = _independent_origins(_ind_pos)
        level = _resonance_level(independent)
        if secondary_only:
            level = "单签"   # 方案 C：全组次级起点不得冒充强共振
        # v7.93h 父子层分量（满分 40）：point 内最大 pc_layer_count（1=无复制 / 2=两层 / 3=三层）
        pc_max_layer = max(int(item.get("pc_layer_count") or 1) for item in basis)
        pc_max_depth = max(int(item.get("pc_depth") or 1) for item in basis)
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
            # v7.94o2 方案 C：起点级别披露（次级起点链仍出链，只是不进强共振记账）
            "start_level_rep": rep.get("start_level"),
            "start_is_seg_rep": rep.get("start_is_seg"),
            "secondary_count": _secondary_n,
            "secondary_only": secondary_only,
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
            # A链（趋势价格刻度，对齐 num_evid.solve_segment）：成立项已并入 chains/chain_count
            "achain": a_items,
            "achain_count": len(a_items),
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
    """每票取一个排序键最优的共振点，按结构给出前 limit 条，写 seq_no。

    2026-11-04 用户裁定：payload 键 recommend → sequence；rank → seq_no，
    并注明「不代表强弱」。
    2026-11-14 用户裁定（方案 C）：键=共振分↓ → 独立起点数↓ → 日期↓ → 代码↑，
    保证星级严格递减；chain_count 仍只披露、不进排序。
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
        item["order_basis"] = "共振分 → 独立起点 → 日期，不代表强弱"
        out.append(item)
    return out


# P0-A（2026-11-21 二版，替代一版「复用选股缓存行」）：命中票在扫描循环里用
# market_bars(code, "1d", "local", 21) 预取完整 OHLC，存进 bars_by_code 供 finalize 零读盘。
# 数据与结构分读盘路径同源同口径（都是本地 parquet → _sanitize_bars 出口），
# 3 票逐字段对拍 score/components/as_of/source 全一致（见验收单），因此默认开启；
# CHANLUN_SCAN_BARS_FOR_SCORING=0 即完全回到 finalize 读盘路径。
SCAN_BARS_FOR_SCORING = os.environ.get("CHANLUN_SCAN_BARS_FOR_SCORING", "1").strip() != "0"
# 上限保护：命中票超过该数量即停止收集并整体清空 → finalize 全部回退读盘。
# 2026-12-09 试验：800→1200 实测无收益（2518 票/1222 命中：127.6s vs 128.1s，
# bars 段 21.3s vs 23.1s 反而略增），已回退 800。
SCORING_BARS_MAX = 800


def _fetch_scoring_bars(code: str) -> Optional[tuple]:
    """P0-A 预取：返回紧凑元组 ((date_int, open, high, low, close), ...)。

    用 market_bars(..., "local") 走与结构分完全相同的取数/清洗口径（纯本地，不碰
    网络租约）；失败/空数据返回 None，该票由 finalize 逐票回退读盘，不影响打分。
    """
    try:
        from chanlun_visual.providers import market_bars
        bars, _used = market_bars(code, "1d", "local", 21)
    except Exception:  # noqa: BLE001 - 单票预取失败必须逐票降级，不能中断扫描
        return None
    if not bars:
        return None
    try:
        return tuple(
            (int(str(bar["date"]).replace("-", "")), float(bar["open"]),
             float(bar["high"]), float(bar["low"]), float(bar["close"]))
            for bar in bars
        )
    except (KeyError, TypeError, ValueError):
        return None


# ---------------- v7.97 screening 多进程分片（2026-12-10） ----------------
# 边界：只并行 screening 逐票段；updating（网络）/ finalize（排序确定性）/ scoring（已异步）不动。
# 开关 CHANLUN_SCAN_WORKERS，默认 4；设 1 或 <2 或进程池不可用时走原单进程路径，逐字节等价。
# worker 直接调用 scan_stream(..., _prepared=...)：跳过阶段一与清单/索引落盘，
# 逐票判定、池缓存读取、④/④b 缓存读写全部复用同一份代码，不复制判据。
SCAN_WORKERS_ENV = "CHANLUN_SCAN_WORKERS"


def _scan_workers() -> int:
    """读取分片进程数；缺省 4，非法值一律 1，上限 64；小于 2 走单进程原路径。"""
    raw = os.environ.get(SCAN_WORKERS_ENV, "").strip()
    if not raw:
        return 4
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 1
    return max(1, min(n, 64))


_MP_CFG: Dict[str, Any] = {}


def _mp_worker_init(cfg: Dict[str, Any]) -> None:
    """进程级初始化：只读配置 + 共享计数器放进 worker 全局（spawn 下由 initializer 调用）。"""
    _MP_CFG.clear()
    _MP_CFG.update(cfg)


def _mp_scan_shard(slot: int, shard: List[str]) -> Dict[str, Any]:
    """单分片 screening：跑 scan_stream 的 screening-only 模式，回传轻量事件列表。

    不回传 bars/rows/bundle；池缓存脏块只回传摘要，由主进程统一落盘。
    任何异常都转成该分片票的 error 事件，不中断整轮扫描。
    """
    cfg = _MP_CFG
    arrays = cfg["arrays"]

    def _onp(info: Dict[str, Any]) -> None:
        try:
            if info.get("phase") != "screening":
                return
            arrays["done"][slot] = int(info.get("processed") or 0)
            arrays["hits"][slot] = int(info.get("hits") or 0)
            arrays["rejected"][slot] = int(info.get("rejected") or 0)
            arrays["errors"][slot] = int(info.get("errors") or 0)
            if "screen_cache_hits" in info:
                arrays["sch"][slot] = int(info.get("screen_cache_hits") or 0)
            if "screen_cache_miss" in info:
                arrays["scm"][slot] = int(info.get("screen_cache_miss") or 0)
        except Exception:  # noqa: BLE001 - 进度写失败不影响扫描
            pass

    prepared = dict(cfg["prepared"])
    pool_sink: Dict[str, Any] = {}
    prepared["pool_sink"] = pool_sink
    pick_sink: Dict[str, Any] = {}
    prepared["pick_sink"] = pick_sink
    events: List[Tuple[str, Dict[str, Any]]] = []
    stream = None
    try:
        stream = scan_stream(shard, cfg["asof"], cfg["window"], on_progress=_onp,
                             cancel_event=cfg["cancel"], _prepared=prepared)
        for ev in stream:  # type: ignore[union-attr]
            events.append(ev)
    except Exception as exc:  # noqa: BLE001 - 分片级异常按票降级
        had = {str(e[1].get("code")) for e in events if isinstance(e[1], dict)}
        for c in shard:
            if c not in had:
                events.append(("error", {
                    "code": c,
                    "error": f"worker: {type(exc).__name__}: {exc}",
                }))
    # 2026-12-17 批量提交：worker 收尾时把 struct_bundle 待写缓冲一次性落库
    try:
        import struct_cache as _struct_cache
        _struct_cache.flush_pending()
    except Exception:  # noqa: BLE001 - 缓存落库失败不影响本轮结果
        pass
    return {
        "slot": slot,
        "events": events,
        "pool_dirty": pool_sink,
        "pick_dirty": pick_sink,
    }


def _scan_codes_multiprocess(
    codes: List[str],
    *,
    asof: str,
    window: int,
    want_end: Optional[str],
    offline: bool,
    manifest: Optional[Dict[str, Dict[str, Any]]],
    on_progress: Optional[Callable[[Dict[str, Any]], None]],
    cancel_event: Optional[threading.Event],
    workers: int,
    total: int,
    agg: Dict[str, Any],
) -> Optional[List[Tuple[str, Dict[str, Any]]]]:
    """按 codes[i::workers] 分片跑 screening，按原始 codes 顺序归并。

    返回 None 表示进程池不可用，调用方退回单进程路径（不改变任何产出）。
    进度由共享计数器汇总上报；取消时置共享 Event，worker 在下一票前退出。
    """
    import multiprocessing as _mp
    from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED

    n = max(1, min(int(workers), len(codes)))
    if n <= 1:
        return None
    shards = [list(codes[i::n]) for i in range(n)]
    try:
        ctx = _mp.get_context("spawn")
        arrays = {k: ctx.Array("i", [0] * n, lock=False)
                  for k in ("done", "hits", "rejected", "errors", "sch", "scm")}
        cancel = ctx.Event()
        cfg = {
            "asof": asof,
            "window": window,
            "prepared": {
                "want_end": want_end,
                "offline": offline,
                "manifest": manifest,
                "no_bars": True,
            },
            "arrays": arrays,
            "cancel": cancel,
        }
        executor = ProcessPoolExecutor(max_workers=n, mp_context=ctx,
                                       initializer=_mp_worker_init, initargs=(cfg,))
    except Exception as exc:  # noqa: BLE001 - 池不可用即退回单进程
        warnings.warn(f"多进程扫描不可用，退回单进程: {exc}", stacklevel=2)
        return None

    def _sum(key: str) -> int:
        try:
            arr = arrays[key]
            return int(sum(int(arr[i]) for i in range(n)))
        except Exception:  # noqa: BLE001
            return 0

    def _emit() -> None:
        if on_progress is None:
            return
        try:
            on_progress({
                "phase": "screening", "code": "",
                "processed": _sum("done"), "total": total,
                "hits": _sum("hits"), "rejected": _sum("rejected"),
                "errors": _sum("errors"),
            })
        except Exception:  # noqa: BLE001 - 回调异常不得中断扫描
            pass

    results: List[Dict[str, Any]] = []
    futures: Dict[Any, int] = {}
    try:
        try:
            for i in range(n):
                futures[executor.submit(_mp_scan_shard, i, shards[i])] = i
        except Exception as exc:  # noqa: BLE001 - 起进程即失败 -> 退回单进程
            warnings.warn(f"多进程扫描启动失败，退回单进程: {exc}", stacklevel=2)
            return None
        pending = set(futures)
        while pending:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    cancel.set()
                except Exception:  # noqa: BLE001
                    pass
            done_set, pending = wait(pending, timeout=0.3,
                                     return_when=FIRST_COMPLETED)
            _emit()
            for fut in done_set:
                try:
                    results.append(fut.result())
                except Exception as exc:  # noqa: BLE001 - 单片失败按票 error
                    slot = futures[fut]
                    warnings.warn(f"分片 {slot} 异常: {exc}", stacklevel=2)
                    results.append({
                        "slot": slot,
                        "events": [("error", {
                            "code": c,
                            "error": f"worker: {type(exc).__name__}: {exc}",
                        }) for c in shards[slot]],
                        "pool_dirty": {},
                        "pick_dirty": {},
                    })
        _emit()
    finally:
        try:
            executor.shutdown(wait=True, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass

    by_code: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    pool_dirty: Dict[str, Any] = {}
    pick_dirty: Dict[str, Any] = {}
    for res in results:
        for status, item in res.get("events") or []:
            code = item.get("code") if isinstance(item, dict) else None
            if code and code not in by_code:
                by_code[code] = (status, item)
        pool_dirty.update(res.get("pool_dirty") or {})
        pick_dirty.update(res.get("pick_dirty") or {})
    events = [by_code[c] for c in codes if c in by_code]
    missing = [c for c in codes if c not in by_code]
    agg["hits"] = _sum("hits")
    agg["rejected"] = _sum("rejected")
    agg["errors"] = _sum("errors")
    agg["screen_cache_hits"] = _sum("sch")
    agg["screen_cache_miss"] = _sum("scm")
    agg["processed"] = _sum("done")
    agg["pool_dirty"] = pool_dirty
    agg["pick_dirty"] = pick_dirty
    agg["cancelled"] = bool(missing) and (
        (cancel_event is not None and cancel_event.is_set()) or cancel.is_set())
    agg["code"] = missing[0] if missing else ""
    return events


class _ScanStream:
    """scan_stream 返回的迭代器：附带 offline / data_last_date 元信息（P0-5，仅离线模式有值）。

    bars_by_code：命中票预取的完整 OHLC 紧凑元组（P0-A，见 CHANLUN_SCAN_BARS_FOR_SCORING）。
    """

    def __init__(self, gen: Iterator[Tuple[str, Dict[str, Any]]], offline: bool = False,
                 data_last_date: Optional[str] = None) -> None:
        self._gen = gen
        self.offline = offline
        self.data_last_date = data_last_date
        self.bars_by_code: Dict[str, Any] = {}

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
    _prepared: Optional[Dict[str, Any]] = None,
) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """逐票扫描生成器：yield (status, item)，status ∈ {"ok","error","cancelled"}。

    - "ok":   item={"code", "hits", "rejected"}（该票的未去重明细）
    - "error": item={"code", "error"}
    - "cancelled": item={"code", "processed", "total"}，随后停止迭代

    CHANLUN_OFFLINE=1（P0-5）：不碰 baostock 闸门，bs_available=False，只用缓存；
    返回的迭代器附带 .offline / .data_last_date（池内缓存 last_date 最小值）。

    _prepared（v7.97，私有）：多进程 worker 内部使用。传入 {"want_end","offline",
    "manifest","no_bars","pool_sink"} 时跳过阶段一（更新行情）与清单/索引落盘，
    只跑阶段二逐票 screening；池缓存脏块写入 pool_sink 交主进程统一落盘。
    调用方不应直接使用该参数；公开行为由 CHANLUN_SCAN_WORKERS 决定。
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
    # ④ screening 逐票 analyze 结果缓存（2026-11-24）：开关 CHANLUN_SCREEN_CACHE，模块缺失=关
    screen_result_cache = None
    try:
        import screen_result_cache  # noqa: F401 - 运行时绑定（④层缓存）
    except Exception:  # noqa: BLE001 - 模块缺失时静默关态，不影响扫描
        screen_result_cache = None
    # ④b 整票快速缓存（2026-11-28）：按快照 stat 判定命中，命中即跳过 300KB 读盘+解析
    _fast_cache = None
    try:
        import screen_fast_cache as _fast_cache
    except Exception:  # noqa: BLE001 - 模块缺失时静默关态
        _fast_cache = None
    try:
        _FAST_CONFIG = f"r0={RULE0_START_MODE}|audit_off={AUDIT_RULE0_OFF}"
    except Exception:  # noqa: BLE001
        _FAST_CONFIG = ""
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
    # P0-A：只收集命中票的选股阶段 K 线（未命中票结构分用不到，避免内存膨胀）。
    bars_by_code: Dict[str, List[Dict[str, Any]]] = {}
    data_last_date: Optional[str] = None
    if offline:
        dates = []
        for code in uniq:
            payload = _load_cache_payload(code, allow_write=False)
            if payload and payload.get("last_date"):
                dates.append(payload["last_date"])
        data_last_date = min(dates) if dates else None

    def _gen() -> Iterator[Tuple[str, Dict[str, Any]]]:
        prepared = _prepared
        no_update = prepared is not None
        _no_bars = bool(prepared and prepared.get("no_bars"))
        hits_count = 0
        rejected_count = 0
        errors_count = 0
        # ④ screening 缓存（2026-11-24）：命中/未命中计数，终态经 _screen_progress 上报
        screen_cache_hits = 0
        screen_cache_miss = 0
        # ④b 整票快速缓存（2026-11-28）：命中即跳过读盘，单独计数便于验收
        screen_fast_hits = 0
        screen_fast_miss = 0
        logged_in = False
        bs_available = False
        bs_token: Optional[object] = None
        # P0-A：超过 SCORING_BARS_MAX 票后停止收集，整体回退读盘（不再混用两种数据源）
        bars_reuse_off = False

        # C3（cachefix 20261103c）：登录守卫。want 与“全齐”只算一次，登录与预取共用同一结果。
        # 顺序固定：want → 全齐判定 → 若齐跳过 login/prime，否则 login → prime。
        want_end = asof
        try:
            want_end = min(asof, _last_closed_trading_day())
        except Exception:
            want_end = asof
        if prepared is not None and prepared.get("want_end"):
            want_end = str(prepared["want_end"])
        up_to_date = False
        covered = False
        # M06：阶段二网络调用计数归零（验收 #4）。阶段一内 _ACTIVE_PHASE="updating"。
        global _ACTIVE_PHASE, _PHASE2_NET_CALLS
        _ACTIVE_PHASE = "updating"
        _PHASE2_NET_CALLS = 0
        if not offline and not no_update:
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
        skip_plan: Optional[Dict[str, Any]] = None
        partial: Optional[Dict[str, Any]] = None
        # Q2：跳过判据只认索引（覆盖日 + universe 指纹 + 逐票 entries），不再要求
        # _pool_all_up_to_date 全齐——失败票会让“全齐”永远为假，导致每天反复空转。
        # REQ-010：门控不再叠 covered。covered 衡量的是 asof 与 want_end 的相对关系，
        # 15:00 前 / 周末恒为 False，会连带把 _skip_index 整条判据（含 15:00 规则）挡死；
        # 「要不要重取」一律由 _skip_index 自身判据决定（索引缺失/异常均返回 None → 走全量更新）。
        if not offline and not no_update:
            try:
                skip_plan = _skip_plan(uniq, want_end)
                skip_index = None
                if skip_plan and not skip_plan["todo"]:
                    # v7.94o（REQ-034）：v7.94k 的「缓存文件头兜底复用」票不在 idx["entries"] 里，
                    # 直接交原始索引会让 manifest 的 last_date 落成空串，阶段二随即误报
                    # manifest_mismatch（现场：自选池 300 只报 296 条、0 命中）。
                    # 把本次复用集合并入 entries 的副本再交给阶段一：只补齐索引缺失的票，
                    # 索引已有登记的票字段一律保留（不覆盖）；两层容器均浅拷贝，不就地改
                    # skip_plan["idx"]（partial 分支后续仍读原值）。
                    _merged = dict(skip_plan["idx"])
                    _entries = dict(_merged.get("entries") or {})
                    for _c, _v in (skip_plan.get("reuse") or {}).items():
                        _entries.setdefault(_c, _v)
                    _merged["entries"] = _entries
                    skip_index = _merged
                skip_update = skip_index is not None
                partial = skip_plan if (skip_plan and skip_plan["todo"]) else None
            except Exception:
                skip_update = False
                partial = None

        # ---- 阶段一：更新行情（逐票 fetch 走网络 → 逐票原子写缓存） ----
        manifest: Optional[Dict[str, Dict[str, Any]]] = (
            prepared.get("manifest") if prepared is not None else None)
        manifest_path: Optional[str] = None
        run_id = _dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        failed_n = 0
        hold_n = 0
        if not offline and not no_update:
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
                        # v7.93s：索引不记录快照覆盖日，skip 路径统一给空列表，保持 manifest 键结构一致
                        "snap_days": [],
                        "path": "index", "wrote": False, "reason": "update_skipped",
                    }
                    for c in uniq
                }
                hold_n = sum(1 for v in manifest.values() if v.get("verdict") == "hold")
                failed_codes = [c for c, v in manifest.items() if v.get("verdict") == "failed"]
                failed_n = len(failed_codes)
                covered_day = str((skip_index or {}).get("covered_trading_day") or want_end)
                # REQ-011 ①：失败票当日精准补拉。索引把票记成 failed 后，只要 skip 命中就整天
                # 不再取数，偶发失败（网络抖动/闸门超时）无法当日自愈。这里只对 failed 子集
                # 补拉一次（上限 RETRY_FAILED_MAX），成功则退出失败集，仍失败保留 failed 并如实上报。
                # 注意：不能依赖 _ensure_login —— 它在 up_to_date=False 时不登录（skip 场景常见），
                # 会让补拉以 bs_available=False 走腾讯兜底、把老票误判成 short_history。
                if failed_codes:
                    retry_codes = failed_codes[:RETRY_FAILED_MAX]
                    if len(failed_codes) > len(retry_codes):
                        print(f"[screener] retry failed capped: {len(failed_codes)} -> {len(retry_codes)}",
                              file=_sys.stderr, flush=True)
                    if not logged_in:
                        _update_progress(total, "")  # 登录前心跳
                        _bs_login()
                    retry_ok_n = 0
                    for code in retry_codes:
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        _update_progress(total, code)  # 每票心跳（看门狗 60s 阈值）
                        diag: Dict[str, Any] = {}
                        r_verdict, r_reason = "failed", ""
                        prev_timeout = socket.getdefaulttimeout()
                        try:
                            socket.setdefaulttimeout(FETCH_TIMEOUT)
                            try:
                                fetch(code, asof, bs_available=bs_available,
                                      ensure_login=_ensure_login, diag=diag,
                                      update_only=True)
                            finally:
                                socket.setdefaulttimeout(prev_timeout)
                            r_verdict, r_reason = _classify_update(want_end, diag)
                        except BsHistoryTooShort as exc:
                            r_verdict, r_reason = "failed", f"short_history: {exc}"
                        except Exception as exc:  # noqa: BLE001 - 单票失败不影响整池
                            r_verdict, r_reason = "failed", f"{type(exc).__name__}: {exc}"
                        if r_verdict == "failed":
                            manifest[code]["reason"] = f"retry_failed: {r_reason}"
                            continue
                        manifest[code] = {
                            "verdict": r_verdict,
                            "path": diag.get("path"),
                            "last_date": diag.get("last_date"),
                            "wrote": diag.get("wrote"),
                            "snap_days": diag.get("snap_days") or [],
                            "reason": "retry_ok",
                        }
                        retry_ok_n += 1
                    hold_n = sum(1 for v in manifest.values() if v.get("verdict") == "hold")
                    failed_codes = [c for c, v in manifest.items() if v.get("verdict") == "failed"]
                    failed_n = len(failed_codes)
                    print(f"[screener] retry failed done: tried={len(retry_codes)} "
                          f"ok={retry_ok_n} left={failed_n}", file=_sys.stderr, flush=True)
                    # 索引同步：补拉结果写回，避免下一轮又把这批票当失败票重复补拉。
                    # covered_trading_day 仍写 want_end：skip 命中已保证 idx.asof == want_end，
                    # 覆盖日不因补拉改变（不会把索引的覆盖日改小）。
                    _write_update_index(uniq, want_end, hold_n, entries={
                        c: {"verdict": v.get("verdict"), "last_date": v.get("last_date")}
                        for c, v in manifest.items()
                    }, failed_n=failed_n)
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
                # 按票跳过：partial 命中时只抓 todo（新票 + failed 票 + 缓存缺失票），
                # 其余票复用索引条目，不联网。failed 票沿用 RETRY_FAILED_MAX 上限。
                if partial:
                    _ent = partial["idx"].get("entries") or {}
                    _news = [c for c in partial["todo"] if c not in _ent]
                    _fails = [c for c in partial["todo"] if c in _ent]
                    _fetch_list = _news + _fails[:RETRY_FAILED_MAX]
                    _deferred_failed = _fails[RETRY_FAILED_MAX:]
                else:
                    _fetch_list = uniq
                    _deferred_failed = []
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
                else:
                    # v7.94k：原 G7 在 covered=False（盘中/周末 asof>want_end）时整段跳过预取，
                    # 连带把「历史缺口」也推给逐票 baostock。want_end 已取 min(asof, 最近收盘日)，
                    # 其 bar 必然已落盘，预取有效；盘中当日半根仍由单日路径的日期/时间戳校验拦截。
                    _heartbeat()
                    try:
                        # v7.93r（REQ-012）：多日缺口走区间日线（8 并发），注入心跳。
                        # v7.93s：每 chunk（<=8 票）回调一次；预算 40s 短于 60s 看门狗，
                        # 最坏无心跳窗口 ≈ 单 chunk 耗时（单请求超时上限 10s）。
                        _prime_snapshot(_fetch_list, want_end, on_progress=_heartbeat)
                    except Exception:
                        pass
                    _heartbeat()
                manifest = ({c: {"verdict": v.get("verdict"), "last_date": v.get("last_date"),
                                 "path": "index_reuse", "wrote": False, "reason": "reuse"}
                             for c, v in (partial["reuse"].items() if partial else [])})
                for c in _deferred_failed:
                    _e = (partial["idx"].get("entries") or {}).get(c) or {}
                    manifest[c] = {"verdict": "failed", "last_date": _e.get("last_date"),
                                   "path": "index_deferred", "wrote": False,
                                   "reason": "retry_deferred: capped"}
                _done0 = len(uniq) - len(_fetch_list)
                for uidx, code in enumerate(_fetch_list):
                    if cancel_event is not None and cancel_event.is_set():
                        _write_manifest({
                            "run_id": run_id, "complete": False, "cancelled": True,
                            "asof": want_end, "universe_n": total,
                            "universe_hash": _universe_hash(uniq),
                            "created_at": _dt.datetime.now().isoformat(timespec="seconds"),
                            "entries": manifest,
                        })
                        yield ("cancelled", {"code": code,
                                             "processed": _done0 + uidx, "total": total})
                        return
                    _update_progress(_done0 + uidx, code)  # fetch 前置心跳
                    diag: Dict[str, Any] = {}
                    verdict, reason = "failed", ""
                    prev_timeout = socket.getdefaulttimeout()
                    try:
                        socket.setdefaulttimeout(FETCH_TIMEOUT)
                        try:
                            fetch(code, asof, bs_available=bs_available,
                                  ensure_login=_ensure_login, diag=diag,
                                  update_only=True)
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
                        "snap_days": diag.get("snap_days") or [],
                        "reason": reason,
                    }
                    _update_progress(_done0 + uidx + 1, code)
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
        # v7.94m（方案 2）：阶段二前一次性加载池缓存（只读目标 code 所在块）。
        # 每票按 entry["last"] 与当前 rows 末根日期逐条校验；未命中的票在 analyze 内自建，
        # 循环结束后统一回写（读-改-写，只动脏块）。缓存不可用绝不阻塞选股。
        # 2026-12-08：池缓存改为按需加载（原为阶段二前一次性加载全板块，230MB / 约 3s 热读、
        # 冷读可达 30s+）。快速缓存命中的票根本不会走到 analyze，只有真正需要 analyze 的票
        # 才加载其所在块；块内其余票顺带进内存，语义与原先完全一致。
        _pool_cached: Dict[str, Dict[str, Any]] = {}
        _pool_dirty: Dict[str, Dict[str, Any]] = {}
        # 结果层（layer='pick'）：当日有命中的票 → 一票一条命中记录，循环结束统一落库
        _pick_dirty: Dict[str, Dict[str, Any]] = {}
        _pool_probed: set = set()
        # v7.94y P2：增量锚点前缀（默认关）。只读上一交易日块，失败不影响选股。
        _pool_prev: Dict[str, Dict[str, Any]] = {}
        if SEG_INCREMENTAL:
            try:
                _pw = _prev_pool_want_end(want_end)
                if _pw:
                    _pool_prev = load_pool_cache(uniq, _pw)
            except Exception as exc:  # noqa: BLE001
                warnings.warn(f"增量锚点前缀加载失败: {exc}", stacklevel=2)
        _mp_events: Optional[List[Tuple[str, Dict[str, Any]]]] = None
        _mp_agg: Dict[str, Any] = {}
        # worker 进程（_prepared 模式）内必须单进程执行，禁止再嵌套开池。
        workers = 1 if no_update else _scan_workers()
        if workers > 1 and len(uniq) > 1:
            # v7.97：只并行阶段二逐票 screening；阶段一/清单/排序全部留在主进程。
            _mp_events = _scan_codes_multiprocess(
                uniq, asof=asof, window=window, want_end=want_end,
                offline=offline, manifest=manifest, on_progress=on_progress,
                cancel_event=cancel_event, workers=workers, total=total,
                agg=_mp_agg,
            )
            if _mp_events is None:
                workers = 1
        else:
            # 单票池（len(uniq) <= 1）不进多进程分支，但 workers 仍是默认值 4；
            # 下面单进程循环以 workers <= 1 为门槛，不复位就会一只票都不跑、静默返回空结果。
            workers = 1

        try:
            for idx, code in enumerate(uniq if workers <= 1 else []):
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
                    _fast_key = None  # ④b：本票快速缓存 key（miss 时在正常路径算完再写）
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
                        # ④b 快速缓存（2026-11-28）：快照 stat 与「今日新鲜」都满足时，
                        # 在读取 300KB 快照之前判定命中，直接复用整票最终事件。
                        _fast_fresh = (
                            str(ent.get("verdict") or "") == "fresh"
                            and str(ent.get("last_date") or "") == str(want_end)
                        )
                        if (_fast_cache is not None and _fast_cache.enabled()
                                and _fast_fresh):
                            _sig = _cache_sig(code)
                            if _sig is not None:
                                _fast_key = _fast_cache.make_key(
                                    code, want_end, window, _sig[0],
                                    _sig[1], config=_FAST_CONFIG)
                                _fc = _fast_cache.load(_fast_key)
                                if _fc is not None:
                                    _fst = _fc.get("status") or "ok"
                                    _fitem = _fc.get("item") or {}
                                    if _fst == "ok":
                                        hits_count += len(_fitem.get("hits") or [])
                                        rejected_count += len(_fitem.get("rejected") or [])
                                    screen_fast_hits += 1
                                    _progress()
                                    yield (_fst, _fitem)
                                    continue
                        screen_fast_miss += 1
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
                    # 2026-11-15 用户裁定：末根必须等于本轮目标交易日，否则整只不出链。
                    # 原因：窗口门只看「终2 距该票末根几根」（t2pos < win），退市/长期停牌票的
                    # 行情永久停在退市前最后一天，终2 贴着末根 → 窗口恒过，于是 2024 年退市的
                    # sz.000982 至今仍以高分进结果。该门与退市剔除互补，同时挡住停牌票。
                    if rows and str(rows[-1].get("d")) != want_end:
                        _progress()
                        yield ("error", {
                            "code": code,
                            "error": f"stale_bars: last={rows[-1].get('d')} < {want_end}",
                            "skipped": True,
                            "update_verdict": ent.get("verdict"),
                        })
                        continue
                    if not rows:
                        errors_count += 1
                        _progress()
                        yield ("error", {"code": code, "error": "no bars"})
                        continue
                    degrade = _cache_health.inspect(code, rows, listing) if heal_on else None
                    # v7.94m（方案 2）：命中池缓存则直接复用四项产物，rows/asof 仍用本轮实读值
                    _pb = None
                    _pc = _pool_cached.get(code)
                    if _pc is None and code not in _pool_probed:
                        _pool_probed.add(code)
                        try:
                            _pool_cached.update(load_pool_cache([code], want_end))
                        except Exception:  # noqa: BLE001 - 缓存不可用绝不阻塞选股
                            pass
                        _pc = _pool_cached.get(code)
                    if _pc is not None and rows and str(_pc.get("last") or "") == str(rows[-1].get("d") or ""):
                        try:
                            _pb = {
                                "rows": list(rows),
                                "asof": rows[-1]["d"],
                                "seg_daily": _pc["seg_daily"],
                                "seg_weekly": _pc["seg_weekly"],
                                "pens_weekly": _pc["pens_weekly"],
                                "fact": _pc["fact"],
                                "pens": [tuple(x) for x in _pc["pens"]],
                                "segseg_daily": _pc["segseg_daily"],
                                "seg_lv_daily": _pc["seg_lv_daily"],
                                "seg_primary": _pc.get("seg_primary"),
                                "segseg_primary": _pc.get("segseg_primary"),
                            }
                        except Exception:  # noqa: BLE001 - 坏 entry 退回自建
                            _pb = None
                    # v7.94y P2：增量锚点（默认关）——只用上一交易日同票段端点作已确认前缀，
                    # 且要求该票数据确实前进了一根以上；校验不符由 seg_points 内部退回全量。
                    _resume = None
                    if SEG_INCREMENTAL and _pb is None and rows:
                        _pr = _pool_prev.get(code)
                        if _pr and str(_pr.get("last") or "") < str(rows[-1].get("d") or ""):
                            _resume = {"pts": _pr.get("seg_daily"), "pens": _pr.get("pens")}
                    # ④ screening 缓存（2026-11-24）：同票同结算日复用 analyze 结果；
                    # K 线指纹一变自动 miss；load/save 内部静默失败，绝不抛异常进扫描主流程。
                    _snap_fp = _snapshot_fingerprint(want_end, rows) if rows else None
                    _sc_key = (screen_result_cache.make_key(code, want_end, rows, window)
                               if (screen_result_cache is not None
                                   and screen_result_cache.enabled() and rows) else None)
                    _scc = screen_result_cache.load(_sc_key) if _sc_key else None
                    if _scc is not None:
                        result = _scc
                        # pens 经 JSON 往返 tuple->list，转回保持与池缓存一致的类型
                        if isinstance(result.get("_pens"), list):
                            result["_pens"] = [tuple(x) for x in result["_pens"]]
                        # P2：命中路径回灌 T2 快照（落盘时以 raw 形态保存），
                        # 使「缓存命中票」与「重算票」的增量状态保持一致。
                        _raw = result.pop("_chain_snaps_raw", None) if isinstance(result, dict) else None
                        if _raw and _snap_fp is not None:
                            _restored = _raw_to_snaps(_raw)
                            if _restored:
                                _snapshot_cache[code] = (_snap_fp, _restored)
                        screen_cache_hits += 1
                    else:
                        # v7.95p+ 增量状态机：加载上一交易日的 chain snapshots 供本日复用
                        # 增量开关关闭时不加载快照（T2 走全量重算），仍照常保存供下次开启时使用
                        _prev_snaps: Dict[str, ChainSnapshot] = {}
                        if _incremental_enabled() and _snap_fp is not None:
                            _prev_entry = _snapshot_cache.get(code)
                            if _prev_entry and _prev_entry[0] == _snap_fp:
                                _prev_snaps = _prev_entry[1]
                            else:
                                # 跨进程 / 跨交易日：进程内缓存没有时读磁盘快照。
                                # 指纹（起点日/旧末根日/新增根数≤1）由 _snap_disk_load 校验，
                                # 任何不符都退回空 dict ⇒ 本票全量重算，结果口径不变。
                                _prev_snaps = _snap_disk_load(code, window, rows)
                        result = analyze(rows, window, code=code, listing=listing, bundle=_pb,
                                         seg_resume=_resume, snapshots=_prev_snaps)
                        if result is not None and _sc_key:
                            # _chain_snaps 含 ChainSnapshot dataclass，不可 JSON 序列化；
                            # 它只服务进程内 T2 快照复用（见下方 _snapshot_cache），故落盘前剔除，
                            # 否则 json.dump 抛 TypeError 被 screen_result_cache.save 静默吞掉，
                            # 导致 ④ 结果缓存整体失效（每次扫描都重算）。
                            _save_payload = dict(result)
                            _snaps = _save_payload.pop("_chain_snaps", None)
                            if _snaps:
                                # P2：以可序列化 raw 形态随结果落盘，命中时回灌进程内快照，
                                # 使缓存命中票与重算票的增量状态一致（此前直接丢弃导致增量退化）。
                                _save_payload["_chain_snaps_raw"] = _snaps_to_raw(_snaps)
                            screen_result_cache.save(_sc_key, _save_payload)
                        screen_cache_miss += 1
                    # _pool_dirty 补挂语义与原先一致（命中/未命中路径各执行一次）：
                    # 池缓存缺失但结果带 _bundle_cache 时回填，覆盖验收 6 的删池场景。
                    if _pb is None and isinstance(result, dict) and result.get("_bundle_cache"):
                        _pool_dirty[code] = result["_bundle_cache"]
                    # v7.95p+ 增量状态机：保存本轮 chain snapshots 供下一交易日复用
                    if isinstance(result, dict) and result.get("_chain_snaps"):
                        if _snap_fp is not None:
                            _snapshot_cache[code] = (_snap_fp, result["_chain_snaps"])
                            # 跨进程持久化：下一交易日的扫描进程可直接读回（开关默认关）。
                            _snap_disk_save(code, window, want_end, rows, result["_chain_snaps"])
                        else:
                            _snapshot_cache.pop(code, None)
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
                        # v7.94o2 方案 C：次级起点仍算命中，但不参与买点 / 致错类标签。
                        if payload.get("start_level") == "secondary":
                            payload["buy_type"] = None
                            payload["buy_basis"] = "次级起点不参与买点分类"
                            payload["label_excluded"] = "secondary_start"
                        else:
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
                        # v7.94a（REQ-032 §2.3，用户裁定 B）：起点槽分层验收。
                        # 按起点池来源（payload["pool_src"]，不是 tag）判级：
                        #   历史周线池（seg_weekly / pens_weekly / seg_weekly_strict）/ fact_* -> 段级，豁免笔级拒因；
                        #   日线段 / 走势端点池（seg / seg_all）-> seg_daily，仅披露 src_daily，不豁免；
                        #   pens / unknown -> 笔级验收原值。不改 v793_rules.py。
                        # 2026-12-04 口径：起点池 = segseg 走势端点（segseg_primary）∪ 三个事实点
                        #   （上市首日 / 全史最高 / 全史最低）；池来源免笔级复核，硬拒因只留「价格与端点 bar 不同源」。
                        _src_parts = set(re.split(r"[,+]", str(payload.get("pool_src") or "")))
                        _src_level = "unknown"
                        if ("pens_weekly" in _src_parts or "seg_weekly" in _src_parts
                                or "seg_weekly_strict" in _src_parts
                                or any(p.startswith("fact_") for p in _src_parts)):
                            _src_level = "seg"
                        elif "seg" in _src_parts:
                            _src_level = "seg_daily"
                        elif "pens" in _src_parts:
                            _src_level = "pen"
                        payload["r0_start_reason"] = _s_start.get("reason")
                        if RULE0_START_MODE == "layered" and _src_level == "seg":
                            _rs = str(_s_start.get("reason") or "")
                            _rc = str(_s_start.get("class") or "")
                            if "不同源" not in _rc:
                                payload["r0_start_legal"] = True
                                payload["r0_start_reason"] = (
                                    "段级合法，免笔级检查（level=seg）"
                                    + ("；原判：%s" % _rs if _rs else ""))
                        payload["r0_start_src"] = _src_level
                        # 2026-11-13：豁免只改 r0_start_legal 会与 r0_ok / r0_missing_count /
                        #   reject_class 自相矛盾（001298 曾出现 start_legal=True 但 ok=False、
                        #   missing=2、primary_role=起点）。这里按「门控槽 = 起点 + 终1」统一重算；
                        #   终2 槽只做披露、不参与门控，故不计入 missing/primary。
                        _start_ok = bool(payload["r0_start_legal"])
                        _term1_ok = bool(payload["r0_term1_legal"])
                        payload["r0_ok"] = _start_ok and _term1_ok
                        payload["r0_missing_count"] = (
                            (0 if _start_ok else 1) + (0 if _term1_ok else 1))
                        if not _start_ok:
                            _r0_cls, _r0_rsn = _s_start.get("class"), _s_start.get("reason")
                        elif not _term1_ok:
                            _r0_cls, _r0_rsn = _s_t1.get("class"), _s_t1.get("reason")
                        else:
                            _r0_cls, _r0_rsn = None, None
                        # 同步 payload["rule0"]（v793_rules 原始裁决），否则探针会读到
                        # 「顶层 ok=True 而 rule0.ok=False / primary_class=C3」的矛盾值。
                        # 只改披露，不改判定；slots 保留原始槽位明细以便追溯。
                        if isinstance(payload.get("rule0"), dict):
                            payload["rule0"]["ok"] = payload["r0_ok"]
                            payload["rule0"]["primary_class"] = _r0_cls
                            payload["rule0"]["primary_reason"] = _r0_rsn
                            payload["rule0"]["primary_role"] = (
                                None if _r0_cls is None else ("起点" if not _start_ok else "终1"))
                        payload["r0_start_check"] = (
                            "passed" if _start_ok
                            else "rejected:" + str(payload.get("r0_start_reason") or ""))
                        # v7.96r 裁决：A 链不需要终1 限制（施工单裁决 #11）。
                        # A-only 命中（gate_a 过但 gate_b 没过）只要起点合法就进 hits。
                        _is_a_only = (_ACHAIN_PARALLEL
                                      and (payload.get("hit_src") or "") == "A")
                        if AUDIT_RULE0_OFF or (_start_ok and _term1_ok) or (_is_a_only and _start_ok):
                            code_hits.append(payload)
                            if _is_a_only:
                                payload["rule0"]["ok"] = True
                                payload["rule0"]["primary_class"] = None
                                payload["rule0"]["primary_reason"] = "A链豁免终1门"
                                payload["r0_ok"] = True
                                payload["audit_note"] += "；A链豁免终1门"
                        else:
                            payload["reject_class"] = _r0_cls or r0["primary_class"]
                            payload["reject_reason"] = _r0_rsn or r0["primary_reason"]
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
                    if (SCAN_BARS_FOR_SCORING and code_hits and not bars_reuse_off
                            and not _no_bars):
                        # 命中确认后立即预取完整 OHLC（此时已可判定该票要不要结构分）
                        _scoring_bars = _fetch_scoring_bars(code)
                        if _scoring_bars is not None:
                            if len(bars_by_code) >= SCORING_BARS_MAX:
                                bars_by_code.clear()
                                bars_reuse_off = True
                                warnings.warn(
                                    f"结构分内存缓存超过 {SCORING_BARS_MAX} 票，整体回退读盘",
                                    stacklevel=2,
                                )
                            else:
                                bars_by_code[code] = _scoring_bars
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
                    if PICK_LAYER_ENABLED and code_hits:
                        try:
                            _pick_dirty[code] = _pick_entry(rows, code_hits, want_end)
                        except Exception:  # noqa: BLE001 - 结果层采集失败不影响主结果
                            pass
                    item_out: Dict[str, Any] = {"code": code, "hits": code_hits,
                                                "rejected": code_rejected,
                                                "observed": code_observed,
                                                "seg1_stats": result.get("seg1_stats") or {}}
                    if degrade is not None and degrade.get("kind") == "damaged":
                        item_out["cache_degraded"] = True
                        item_out["cache_degraded_reason"] = degrade["cache_degraded_reason"]
                    # ④b：异步写回整票事件（调用线程序列化，后台压缩落盘）
                    if _fast_key is not None and _fast_cache is not None:
                        _fast_cache.save_async(_fast_key, {"status": "ok", "item": item_out})
                    yield ("ok", item_out)
                except Exception as exc:  # noqa: BLE001 - 单票失败不影响整池
                    errors_count += 1
                    _progress()
                    yield ("error", {"code": code, "error": str(exc)})
            if _mp_events is not None:
                # v7.97：按原始 codes 顺序归并各分片结果；计数/脏块/耗时以汇总值为准。
                for _m_status, _m_item in _mp_events:
                    yield (_m_status, _m_item)
                hits_count = int(_mp_agg.get("hits") or 0)
                rejected_count = int(_mp_agg.get("rejected") or 0)
                errors_count = int(_mp_agg.get("errors") or 0)
                screen_cache_hits = int(_mp_agg.get("screen_cache_hits") or 0)
                screen_cache_miss = int(_mp_agg.get("screen_cache_miss") or 0)
                _pool_dirty.update(_mp_agg.get("pool_dirty") or {})
                _pick_dirty.update(_mp_agg.get("pick_dirty") or {})
                if _mp_agg.get("cancelled"):
                    if manifest_path:
                        try:
                            _mpf = Path(manifest_path)
                            _mpayload = json.loads(_mpf.read_text(encoding="utf-8"))
                            _mpayload["cancelled"] = True
                            _mpayload["cancelled_phase"] = "screening"
                            _mpayload["processed_at_cancel"] = int(_mp_agg.get("processed") or 0)
                            _atomic_write_json(_mpf, _mpayload)
                        except Exception as exc:  # noqa: BLE001 - 标记失败不影响取消
                            warnings.warn(f"manifest 取消标记失败: {exc}", stacklevel=2)
                    yield ("cancelled", {
                        "code": str(_mp_agg.get("code") or ""),
                        "processed": int(_mp_agg.get("processed") or 0),
                        "total": total,
                    })
                    return
            # ④b：等后台写盘完成，保证本轮快速缓存真正落盘再结束筛选阶段
            if _fast_cache is not None:
                try:
                    _fast_cache.flush()
                except Exception:  # noqa: BLE001 - 刷盘失败不影响本轮结果
                    pass
            # P1-A（2026-11-21）：逐票循环结束后还有池缓存回写 + 清单落盘，期间没有回调，
            # 前端会看到 processed==total 后长时间无进展。先补一次心跳（口径不变）。
            _screen_progress(total, "")
            # v7.94m（方案 2）：循环结束统一回写池缓存（只写脏块；取消路径不回写）
            # v7.97：worker 内只收集脏块摘要，交主进程统一读-改-写，避免多进程撞同一分块。
            _pool_sink = prepared.get("pool_sink") if prepared is not None else None
            if _pool_dirty and _pool_sink is not None:
                _pool_sink.update(_pool_dirty)
                _pool_dirty = {}
            if _pool_dirty:
                try:
                    _n_flushed = flush_pool_cache(_pool_dirty, want_end)
                    if _n_flushed:
                        warnings.warn(
                            f"池缓存回写 {len(_pool_dirty)} 票 → {_n_flushed}"
                            f"（{POOL_CACHE_BACKEND}）", stacklevel=2)
                except Exception as exc:  # noqa: BLE001
                    warnings.warn(f"池缓存回写失败: {exc}", stacklevel=2)
            # 2026-12-17 批量提交：struct_bundle 待写缓冲收尾一次性落库
            try:
                import struct_cache as _struct_cache
                _struct_cache.flush_pending()
            except Exception:  # noqa: BLE001 - 缓存落库失败不影响本轮结果
                pass
            # 结果层（layer='pick'）：worker 交主进程统一落库（同池层 pool_sink 语义）
            _pick_sink = prepared.get("pick_sink") if prepared is not None else None
            if _pick_dirty and _pick_sink is not None:
                _pick_sink.update(_pick_dirty)
                _pick_dirty = {}
            if _pick_dirty:
                _n_pick = flush_pick_cache(_pick_dirty, want_end)
                if _n_pick:
                    warnings.warn(
                        f"结果层回写 {len(_pick_dirty)} 票 → {_n_pick} 行（pick）",
                        stacklevel=2)
            # M06 验收 #4：screening 期间网络调用数（应为 0），落到 manifest 与任务字典
            _ACTIVE_PHASE = "done"
            if screen_fast_hits or screen_fast_miss:
                warnings.warn(
                    f"④b快速缓存 命中 {screen_fast_hits} / 未命中 {screen_fast_miss}",
                    stacklevel=2)
            if manifest is not None and not no_update:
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
            _screen_progress(total, "", phase2_net_calls=_PHASE2_NET_CALLS,
                             screen_cache_hits=screen_cache_hits,
                             screen_cache_miss=screen_cache_miss)
        finally:
            if bs_token is not None:  # P0-3：退出共享会话；logout 只由最后一个持有者执行
                try:
                    bs_gate.release(bs_token)
                except Exception as exc:  # noqa: BLE001
                    warnings.warn(f"baostock release 异常({exc})", stacklevel=2)
                finally:
                    bs_token = None

    stream = _ScanStream(_gen(), offline, data_last_date)
    stream.bars_by_code = bars_by_code  # 就地引用：生成器边跑边填，消费方迭代结束后即得全集
    return stream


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
    seg1_stats: Dict[str, int] = {}
    total = 0
    stream = scan_stream(codes, asof)
    for status, item in stream:
        if status == "ok":
            total += 1
            hits.extend(item["hits"])
            rejected.extend(item["rejected"])
            observed.extend(item.get("observed") or [])
            _merge_seg1_stats(seg1_stats, item.get("seg1_stats"))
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
    payload = finalize_scan_result(asof, total, hits, rejected, errors, started,
                                   observed=observed, seg1_stats=seg1_stats,
                                   bars_by_code=stream.bars_by_code or None)
    codes_sorted = sorted(degraded_codes)
    payload["degraded_count"] = len(codes_sorted)
    payload["degraded_codes"] = codes_sorted
    if stream.offline:
        payload["offline"] = True
        payload["data_last_date"] = stream.data_last_date
    return payload
