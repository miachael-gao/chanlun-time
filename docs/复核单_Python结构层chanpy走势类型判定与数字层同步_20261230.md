# 复核单：Python 结构层 chan.py 走势类型判定与数字层同步（补笔级趋势）

- 复核日期：2026-12-30
- 被复核施工单：`docs/施工单_Python结构层chanpy走势类型判定与数字层同步_20261230.md`
- 复核人：验收方
- 裁定：**通过（附 4 项复核记录）**

---

## 一、裁定

**通过，可交付。** 按用户确认口径（Q1=A 不动 `_amorph`、Q2=A 不改 `engine.py` 调用、Q3 不加 `structure_centers`）完成施工；三只强制样本窗口、全历史、92 行对拍、chan.py 层不变量、单测与回归、双仓同步、服务健康均核实通过。

---

## 二、复核证据（逐项，均可复跑）

### 2.1 代码改动 — 通过 ✓

| 文件 | 改动 |
|---|---|
| `private_ext/p21_engine/chan_struct.py` | 新增 `classify_segment_auto(rows, lo, hi, bio=None, levels=('segseg','seg','bi'))`：复用 `classify_segment`，某级 `类型=='趋势'` 或 `中枢数>0` 即停，否则递降；返回 `类型/依据/级别/中枢/链`。`classify_segment` 算法与结果未改 |
| `private_ext/p21_engine/chan_segseg.py` | `chan_structure(bars, timeframe='1d', with_bsp=True, lo=None, hi=None)`；`structure_kind/structure_reason` 改由 `classify_segment_auto(rows, lo_i, hi_i)` 产出；新增 `structure_level_used`、`structure_level_chain`；strokes/segments/centers 原逻辑保留；空 rows 返回补 `structure_level_used=None`、`structure_level_chain=[]` |
| `tests/test_chan_struct_level_sync.py` | 新增 6 用例（三样本窗口、600061 全历史、92 行对拍、chan.py 层不变量） |
| 未动 | `screener_v792.py`（`_amorph` 一行未改）、`src/chanlun_visual/engine.py`（调用点 L658 保持全历史默认）、`_vendor_chan/`、FML、数据库 |

净改动：2 个生产文件 +55/-7，新增测试 109 行。

### 2.2 三只强制样本窗口（判据 4.1，asof 2026-12-29）— 通过 ✓

实跑 `work/verify_chan_struct_sync_20261230.py`：

| 样本 | lo | hi | structure_kind | level_used | reason | 递降链 |
|---|---|---|---|---|---|---|
| 600061 | 4825 | 5127 | 趋势 | bi | 2个同向不重叠独立中枢 | segseg:盘整/0中枢 -> seg:盘整/0中枢 -> bi:趋势/2中枢 |
| 000636 | 4982 | 5106 | 趋势 | bi | 2个同向不重叠独立中枢 | 同上 |
| 300653 | 2003 | 2315 | 趋势 | bi | 2个同向不重叠独立中枢 | 同上 |

### 2.3 全历史口径（判据 4.2，asof 2026-12-29）— 通过 ✓

| 样本 | structure_kind | level_used | reason |
|---|---|---|---|
| 600061 | 盘整 | segseg | 独立中枢<2 |
| 000636 | 盘整 | segseg | 独立中枢<2 |
| 300653 | 盘整 | seg | 2中枢形成高级别中枢x1 |

600061 全历史仍盘整 / segseg，未被 A 链窗口笔级趋势覆盖，符合施工单 §3.3、§4.2 口径。

### 2.4 92 行 A 链命中对拍（判据 4.3）— 通过 ✓

来源：`work/v797q_achain_hits_raw_20261229.json`（92 条，85 只去重股票）。每行 `lo=last-pos, hi=lo+T2`（asof 2026-12-29 截断 rows），结构层 `chan_structure(lo,hi)` 与数字层 `_amorph` 的 `otype`/`level_used` 逐行比对：

- 缺失字段 0，**错配 0 / 92**
- 92 行窗口调用（含 `_amorph` + `chan_structure`）总耗时 17.92s，约 0.19s/行
- `_amorph` 未改，A 链命中列表、`achain_form`、`achain_zs` 零变化（`tests/test_achain_volrange.py` 6 passed 复核）

### 2.5 chan.py 产物不变量（判据 4.4）— 通过 ✓

- 12-30 全量数据：600061 strokes 265 / segments 41 / centers 5；000636 269 / 37 / 6；300653 123 / 16 / 2，与改前基线逐字段一致
- asof 2026-12-29：600061 264 / 40 / 5；000636 269 / 37 / 6；300653 123 / 16 / 2，固定进单测
- `with_bsp=True` 实测不抛异常（600061 全历史 `second_bs=21`，窗口 `趋势/bi`）

### 2.6 单测与回归 — 通过 ✓

- `pytest tests/test_chan_struct_level_sync.py` → **6 passed**（22.48s）
- 相关回归 **35 passed**（test_achain_volrange 6 + test_parallel_price 16 + test_adjust_cache_key 2 + test_api 4 + test_engine 7）
- `py_compile` 两生产文件 → exit 0

### 2.7 双仓同步与服务 — 通过 ✓

| 仓库 | 提交 | 说明 |
|---|---|---|
| chanlun-ref | `f3132e1` | 3 文件，164 insertions / 7 deletions |
| chanlun-time | `4ce4fd9` | 同 3 文件，已推 main（`c4670dd..4ce4fd9`） |

- 两仓 SHA256 一致：`chan_struct.py` `273B313DC162943F91711C8B21F1A4B6E9612608456E249DC51B53570850EB84`；`chan_segseg.py` `D337C13E87A1A3BD4A2DADC1F63192D8A8521189E94016F71E74B018FD9302A1`
- 服务重启：旧 serve.py PID 11512 停，新 PID 14064（listener 7764）；`/api/health` 200 `{"status":"ok","version":"0.6.8","execution_allowed":false}`

### 2.8 耗时 — 通过 ✓

- 600061 全历史单次 0.24s（改前基线 0.27s，未变慢）
- 92 行窗口总 17.92s（含 `_amorph`）

---

## 三、复核记录（不影响结论）

1. **证据 JSON 位置**。施工单 §7 四个 `scan_*.json` 在仓库与 `trae_projects` 下均不可见（workspace 临时文件，用户已说明属正常）。92 行基准改用 `work/v797q_achain_hits_raw_20261229.json` 重建（实测 92 条、85 只去重），不影响验收。

2. **数据日期与截断口径**。`data/kline.db` 已到 2026-12-30（600061 5152 根），比施工单的 12-29 基准多 1 根。三样本窗口、92 行对拍、全历史变化统计全部按 `asof=2026-12-29` 截断执行，与基准对齐；改前基线与不变量核对用 12-30 全量数据。

3. **全历史口径变化样本（engine.py 下游，预期派生，未回退口径）**。对 85 只去重股票（asof 12-29）比较旧 `classify(centers)` 与新三级判定：**5 只变化，80 只不变**。

| 代码 | 旧 | 新 |
|---|---|---|
| sh.603376 | 盘整 | 趋势（bi） |
| sh.688083 | 盘整 | 趋势（seg） |
| sh.688635 | 盘整 | 趋势（bi） |
| sz.300768 | 趋势 | 盘整（seg） |
| sz.300986 | 趋势 | 盘整（seg） |

影响面：`engine.py` L1089 `structure_kind == "趋势"` 分支决定「一买候选 / 类二买观察」（BSP 关闭时生效），上述 5 只候选标签会切换；`structure_score.py` 不读取 `structure_kind`，结构分不受影响。

4. **测试文件未依赖 gitignored 路径**。`tests/test_chan_struct_level_sync.py` 的 chan.py 层不变量用固定计数与端点断言，不引用 `scratch/`、`work/`；92 行对拍依赖 `work/v797q_achain_hits_raw_20261229.json`（work/ 被 gitignore，若 CI 无该文件该用例会失败，需保留该文件或补 skip）。

---

## 四、口径与红线核对

1. 未用 chan.py 自家 `bi_list` 笔级中枢 `classify` 覆盖 `structure_kind`；`structure_kind` 唯一来自数字层 `classify_segment_auto`。✓
2. `_amorph` 未改、A 链命中未反向修改。✓
3. 全历史盘整与 A 链窗口笔级趋势靠 `lo/hi` 区分，返回披露 `structure_level_used`。✓
4. 未改 FML `96am/95ai`、未改历史施工单/验收单。✓
5. 未新增 `structure_centers`（按 Q3=不加）；新增字段 additive，旧消费方缺省兼容。✓

---

## 五、结论

| 验收项 | 结论 |
|---|---|
| classify_segment_auto 新增（classify_segment 未改） | 通过 |
| chan_structure 支持 lo/hi + 新字段 | 通过 |
| 三只强制样本窗口（趋势/bi/2中枢） | 通过 |
| 全历史口径（600061 盘整/segseg） | 通过 |
| 92 行与 _amorph 逐行一致（0 错配） | 通过 |
| chan.py 层不变量（strokes/segments/centers） | 通过 |
| 单测 6 + 回归 35 | 通过 |
| 双仓同步 + SHA256 一致 | 通过 |
| 服务重启健康 | 通过 |

**裁定：通过，可交付。** 附 4 项复核记录（证据文件位置、asof 截断、全历史 5 只变化样本、92 行对拍依赖 work 文件）。
