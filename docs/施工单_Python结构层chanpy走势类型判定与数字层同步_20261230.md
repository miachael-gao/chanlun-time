# 施工单：Python 结构层 chan.py 走势类型判定与数字层同步（补笔级趋势）

- 日期：2026-12-30
- 工程：`C:\Users\gaogigi\Documents\trae_projects\chanlun-ref`
- 性质：施工单（只交付 Trae，不直接改生产代码；待用户确认本单口径后施工）
- 用户裁定（2026-12-30）：**“数字层判断没错！chan.py 只认走势级和线段级的趋势，漏掉笔级趋势，原则上是应该和数字层同步。”**
- 取代：`docs\施工单_Python_A链形态门回退笔级与结构层chanpy错位_20261230.md` 已标注作废；本单方向是**结构层向数字层同步**，不是收紧 A 链命中去迎合当前 chan.py。
- 红线：不动数字层 `chan_struct.classify_segment` 算法与 A 链 `_amorph` 命中；不删除 chan.py 原版笔/线段/中枢/BSP；不擅自改 FML `96am/95ai`；不把“全历史走势类型”和“A链窗口走势类型”混成一个口径。

## 1. 核心结论

数字层与结构层错位不是 600061 数字层的问题，是结构层 `chan_segseg.chan_structure` 的走势类型判定缺级：

1. `chan_structure` 目前只用 `kl.seg_list` 的线段级中枢做 `classify(centers)`，**完全不把笔级中枢纳入走势类型判定**；`kl.bi_list`、`zs_by_level['bi']` 已算出笔级中枢但被忽略。
2. 同时它对 `centers` 未计算 `vol_lo/vol_hi`，调用 `classify` 时退回 `dd/gg` 比较，与数字层 2026-12-29 起的“实际震荡区间”口径也不完全一致。
3. 更关键：**只给 chan.py 原版笔加一个 `bi` 级回退，仍不能与数字层同步**。chan.py 的笔源与数字层 `chan_struct.pens()`（FML 笔）不同源，600061 窗口用 chan.py 自己的笔只能构造出 1 个笔中枢，仍判盘整（见 §2.3 实测）。要真正“和数字层同步”，结构层的走势类型判定必须使用数字层同一笔源/同一判定入口（推荐 `chan_struct.classify_segment` 三级递降），而不是再写一套 chan.py 笔级中枢递降。

## 2. 证据

### 2.1 600061 数字层（正确基准）

数据：`kline.db` 日线截至 2026-12-29，`sh.600061` 5151 根；CSV `pos=325, T2=302` → `lo=4825`（2025-08-26 H8.76）、`hi=5127`（2026-11-26 L5.74）。`_amorph` 三级 `classify_segment(rows,4825,5127,level=...)`：

| 级别 | 类型 | 依据 | 中枢数 |
|---|---|---|---|
| `segseg` | 盘整 | 独立中枢<2 | 0 |
| `seg` | 盘整 | 独立中枢<2 | 0 |
| `bi` | **趋势** | 2 个同向不重叠独立中枢 | 2（`[[7.38,8.01],[6.26,6.6]]`） |

结论：数字层 A 链判定为笔级趋势是正确的；FML 96am 的形态/数字对拍也正确。

### 2.2 当前 chan.py 结构层

`private_ext\p21_engine\chan_segseg.py::chan_structure`（L1120 起）：
- `centers = canonical_zs_from_items(list(kl.seg_list))`（仅线段级）；
- `structure_kind, structure_reason = classify(centers)`；
- 未读取 `kl.bi_list` 的笔级中枢，也未读取 `kl.segseg_list` 的走势级中枢；未计算 `vol_lo/vol_hi`。

600061 窗口 `chan_structure(rows[4825:5128])`：`盘整 / 独立中枢<2 / segments=1 / centers=0`。全历史：`盘整 / 5中枢形成高级别中枢x4 / segments=40 / centers=5`，最后一个线段中枢 `2021-12-13~2026-11-26 ZD5.62 ZG8.55 DD5.32 GG8.98` 覆盖 8.76→5.74。000636、300653 同样被 `chan_structure` 判盘整。

### 2.3 关键反证：只加 chan.py 自己笔级的 `bi` 回退不够

用 chan.py 原版对象做原型（不改生产文件）：`_build_real_klc` 后按 `kl.bi_list/kl.seg_list/kl.segseg_list` 分别 `canonical_zs_from_items`，补 `vol_lo/vol_hi`（用相应次级别端点片段的最高/最低价），再按数字层 `segseg→seg→bi` 递降规则运行。三只强制样本窗口结果：

| 样本 | 级别 | 笔级中枢数 | 结果 |
|---|---|---|---|
| 600061 | `bi` | 1 | 盘整（独立中枢<2）→ **仍不等于数字层趋势** |
| 000636 | `seg` | 1 | 盘整 → **仍不等于数字层趋势** |
| 300653 | `bi` | 2 | 趋势（与数字层一致） |

根因：chan.py 的 `kl.bi_list`（原版笔）与数字层 `chan_struct.pens(rows)`（FML 笔）端点/笔数不同；600061 窗口 chan.py 笔级只有 1 个中枢，数字层笔级有 2 个同向不重叠中枢。因此“仅给 chan.py 增加笔级递降”仍无法做到 600061/000636 同步，只是把盘整从线段级换到笔级再判盘整。

全量 92 行原型统计（chan.py 自家笔三级，窗口切片）：`level_used bi=65 / seg=21 / segseg=6`，趋势 30 行 / 盘整 62 行；600061、000636 仍盘整，300653 趋势。进一步证明 route=chan.py 自家笔三级不能达成同步目标。

## 3. 施工方案（推荐并请 Trae 按此实现）

### 3.1 统一走势类型权威：数字层 `classify_segment` 三级自动递降

在 `private_ext\p21_engine\chan_struct.py` 新增一个共享入口（名称可定为 `classify_segment_auto`；不得改变现有 `classify_segment` 行为），完全复刻 `_amorph` 的递降规则：

```python
def classify_segment_auto(rows, lo, hi, bio=None, levels=("segseg", "seg", "bi")):
    # 返回结构：
    # {
    #   "类型": "趋势"|"盘整",
    #   "依据": str,
    #   "级别": "segseg"|"seg"|"bi",
    #   "中枢": [...],               # 选中级别中枢
    #   "链": [                      # 每一级实际结果（审计/诊断）
    #       {"level": "segseg", "类型": "盘整", "依据": "...", "中枢数": 0},
    #       ...
    #   ],
    # }
```

规则必须与 `screener_v792._amorph` 一致：从 `segseg` 起依次 `seg`、`bi`；某级 `类型=="趋势"` 或 `中枢数>0` 即停止并采用该级；否则继续降级；到 `bi` 为止。`bio` 不传时沿用 `pens(rows)`，与数字层同源。

> 注意：`screener_v792._amorph` 可改为调用该共享函数以消除双实现漂移，但**必须保留 `_acache` 缓存与现有返回键/命中结果不变**；如担心回归，可先仅在结构层调用，`_amorph` 不动。

### 3.2 `chan_structure` 接入数字层走势类型判定，并支持窗口 `lo/hi`

修改 `private_ext\p21_engine\chan_segseg.py::chan_structure`：

1. 函数签名增加可选参数：`lo: Optional[int] = None, hi: Optional[int] = None`。
   - 默认 `lo=0, hi=len(rows)-1`：用于全历史结构类型（保持原有调用兼容）。
   - 传 `lo,hi` 时：**走势类型判定只针对该窗口**，但 `strokes/segments/centers` 仍在完整 `rows` 上构建/返回，避免切片丢前序笔端点（数字层也是用全量 `pens(rows)` + `lo,hi` 窗口判定）。
2. `structure_kind`、`structure_reason` 改为来自 `classify_segment_auto(rows, lo, hi)` 的结果（`类型` / `依据`）；不要再用 `classify(centers)`（仅线段中枢）做权威。
3. 新增返回字段（additive，不破坏旧调用）：
   - `structure_level_used`: `"segseg"|"seg"|"bi"`；
   - `structure_level_chain`: 上述 `链` 列表（每级 `level/类型/依据/中枢数`）。
4. 现有 `centers` 字段保持 chan.py 原版线段中枢展示不变（2026-12-17 用户裁定的结构层原版对象不回退）；如前端需要显示“判定所用中枢”，另加 `structure_centers`（由 `classify_segment_auto` 选中级别的中枢转 dict）可选项，先不强制改前端。
5. 性能：`chan_structure` 已经在构建 `kl`；新增 `classify_segment_auto` 会再跑数字层 pens/三级 classify。需实测单股耗时并加必要缓存（尤其全市场扫描/详情页重复调用）；若 `with_bsp=False` 路径也调用，必须缓存 `pens(rows)`/分级结果。验收时报告 600061 一次调用耗时和全市场92行总耗时。

### 3.3 调用方口径（必须明确，不得混用）

- **A链窗口形态**（工作台展示/A链对拍/“级别区间套”等）：传 `lo=链起点bar, hi=链T2 bar`，得到与数字层 `_amorph` 完全相同的 `structure_kind` 与 `structure_level_used`。
- **全历史结构类型**（个股详情页“结构类型/结构分/一买候选”等）：不传 `lo/hi`（默认全历史），按数字层对整个历史区间的 `classify_segment_auto(rows,0,last)` 重新判定。
- 必须接受并披露：**600061 全历史按数字层也是盘整**（全历史 `segseg` 1中枢），但 `8.76→5.74` A链窗口是笔级趋势；两者不矛盾，不得用 A链窗口趋势覆盖全历史盘整，也不得用全历史盘整否决 A链窗口趋势。
- `src\chanlun_visual\engine.py` 中 `chan_structure(...)` 调用点：如需要窗口判定，传给 `lo/hi`；全历史调用保持默认。`engine.py` 下游 `structure_kind=="趋势"` 分支（L1089 等）与结构分/候选生成可能随新口径变化，属预期派生，需在验收报告列影响样本。

### 3.4 `chan_structure` 不再新建 chan.py 笔级中枢递降

不要把 §2.3 的 chan.py 自家笔 `bi` 级回退作为最终实现（已验证无法同步600061/000636）。如为展示层需要笔级中枢，可从既有 `kl.bi_list` / `_run_bsp_pipeline()['zs_by_level']` 取，但**不得用其 `classify` 结果覆盖 `structure_kind`**（`structure_kind` 唯一来自数字层 `classify_segment_auto`）。

## 4. 验收判据

### 4.1 三只强制样本（窗口口径）
用完整 `rows`（截至 2026-12-29）+ `lo/hi` 调用新 `chan_structure`，或直接 `classify_segment_auto`：

| 样本 | lo | hi | 必须得到 `structure_kind` | 必须得到 `structure_level_used` | `structure_reason` |
|---|---|---|---|---|---|
| 600061 | 4825 | 5127 | 趋势 | `bi` | 2 个同向不重叠独立中枢 |
| 000636 | 4982 | 5106 | 趋势 | `bi` | 2 个同向不重叠独立中枢 |
| 300653 | 2003 | 2315 | 趋势 | `bi` | 2 个同向不重叠独立中枢 |

且三者 `structure_level_chain` 均能看到 `segseg`→`seg`→`bi` 递降过程（前两级均为盘整/0中枢，第三级趋势/2中枢）。

### 4.2 全历史口径
- 600061 `chan_structure(rows)`（默认全历史）：`盘整`、`structure_level_used=="segseg"`（全历史 segseg 1中枢），与数字层 `classify_segment(rows,0,last)` 一致。
- 000636、300653 全历史同理逐只对拍数字层，`structure_kind/structure_level_used` 相等。

### 4.3 全量回归（2026-12-29 基准 92 行）
- 对每行取 `lo=last-pos, hi=lo+T2` 调用新结构层窗口判定：结果必须与当前数字层 `_amorph` 的 `otype` 与 `level_used` **逐行完全一致**（当前基准：level_used `bi=85` / `seg=7` / `segseg=0`；类型 `趋势=87` / `盘整=5`；其中 5 行盘整为 `603180/603739/300536/002153/002164`）。
- A链命中列表、`achain_form`、`achain_zs`、`_amorph` 结果零变化（本单只改结构层，不反向改数字层/A链命中）。
- 92 行新窗口调用总耗时记录，单次调用无异常/无空返回。

### 4.4 现有 chan.py 产物不变量
- `strokes/segments/centers` 字段与修改前在样本上逐字段一致（不因本单改变 chan.py 原版笔/线段/线段中枢）。
- `with_bsp=True/False` 均不抛异常；`second_bs` 不变。
- 新增字段在旧消费方缺省时向后兼容（建议默认 `None`/空列表，不破坏 JSON schema）。

## 5. 改动清单汇总（Trae）

| 文件 | 改动 |
|---|---|
| `private_ext\p21_engine\chan_struct.py` | 新增 `classify_segment_auto(rows, lo, hi, bio=None, levels=("segseg","seg","bi"))`，复用现有 `classify_segment`，返回类型/依据/级别/中枢/各级链；现有 `classify_segment` 核心算法不改 |
| `private_ext\p21_engine\chan_segseg.py` | `chan_structure(bars, timeframe="1d", with_bsp=True, lo=None, hi=None)`：用 `classify_segment_auto(rows, lo, hi)` 产 `structure_kind/structure_reason`；新增 `structure_level_used/structure_level_chain`；保留 `strokes/segments/centers` 原逻辑；必要时缓存 pens/分级结果 |
| `src\chanlun_visual\engine.py` | 检查 `chan_structure` 调用点：需要窗口判定的调用传 `lo/hi`；全历史保持默认；确认 `structure_kind/structure_edge` 到前端字段透传及结构分/候选分支变化 |
| `private_ext\screener_v792.py` | 可选：`_amorph` 改用 `classify_segment_auto` 去重；**必须零行为变化、保留 `_acache`**；如时间紧可不动 |
| 测试 | 新增/更新单测：600061/000636/300653 窗口三级断言；92 行逐行与 `_amorph` 对拍；全历史对拍；strokes/segments/centers 不变量 |

## 6. 禁止事项 / 注意

1. 不得用 chan.py 自家 `bi_list` 的笔级中枢 `classify` 结果直接当 `structure_kind`（§2.3 已证 600061/000636 仍盘整）。
2. 不得反过来修改数字层 `_amorph` 或 A链命中来“迁就” chan.py。
3. 不得把“全历史盘整”和“A链窗口笔级趋势”混成一个字段；必须靠 `lo/hi` 区分，且返回中披露 `structure_level_used`。
4. 不改 FML `96am/95ai`（当前 FML 侧已通过验收）；若后续 FML 需要同步显示结构级别，另开单。
5. 不修改 `docs\` 中历史验收单/施工单；本单为 2026-12-30 新口径记录。

## 7. 证据文件（workspace，只读临时）

- `scan_achain_levels_20261229.json`：数字层 `_amorph` 92 行三级递降结果（bi85/seg7/segseg0；趋势87/盘整5）。
- `scan_chanpy_multilevel_window_20261230.json`：chan.py 自家笔三级原型 92 行结果（bi65/seg21/segseg6；趋势30/盘整62；600061/000636仍盘整），用于证明 route=chan.py自家笔三级不能同步数字层。
- `scan_achain_chanpy_window_20261229.json`：现版 `chan_structure` 窗口结果（趋势1/盘整91）。
- `scan_achain_chanpy_full_20261229.json`：现版 `chan_structure` 全历史结果（趋势2：300768、300986）。
