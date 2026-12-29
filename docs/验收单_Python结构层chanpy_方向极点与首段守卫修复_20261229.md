# 验收单：Python 结构层 chan.py 方向-极点硬校验与首段终价守卫修复

- 单据编号：`ACCEPT-20261229-STRUCT-DIRECTION`
- 关联施工单：`docs/施工单_Python结构层chanpy_方向极点与首段守卫修复_20261229.md`
- 日期：2026-12-29
- 验收人：用户
- 施工方：Trae（chanlun-ref / chanlun-time）
- 状态：**通过**

---

## 一、验收结论

- 按施工单第三节改动清单，仅修改 `private_ext/p21_engine/chan_segseg.py` 一个生产文件，新增结构层专用 `_StructSegListChan` 子类并替换三处结构层构造点。
- 强制样本 001322 周线、300263 日线、600000 周线计数与端价全部对齐交易师 70ad 预期；方向-首子不变量 0 错配。
- 100 只日线 + 100 只周线抽样 0 异常（修补前日线 34/18、周线 52/67 错配）。
- 数字层 `segseg_structure()` 5 样本回归逐字段一致（JSON 归一后）；`strokes`（笔）逐字段一致；`bsp_points_chan()` 烟测不抛异常。
- 两仓库 `chan_segseg.py` SHA256 一致；`_vendor_chan/` 未改；pytest 16 passed；服务已重启并健康。
- **结论：通过，可交付。**

---

## 二、代码改动

| 项 | 值 |
|---|---|
| 文件 | `private_ext/p21_engine/chan_segseg.py` |
| 改动 | 新增 `_StructSegListChan` 子类（`collect_first_seg` 4.5 PEAK 守卫 + `try_add_new_seg`/`_add_seg_dir_checked` 6.0/7.5 方向-极点硬校验）；替换 `_build_real_klc()` 的 `kl.seg_list`/`kl.segseg_list` 与 `_run_bsp_pipeline()` 三处构造点；补 import |
| 净改动 | 105 insertions / 4 deletions |
| 未改 | `_run_seg_list()`、`segseg_structure()`、`_vendor_chan/`、`chan_struct.py`、BSP 算法、数字层 9.5 重扫与三线段门槛 |

关键实现（子类）：
- `_add_seg_dir_checked()`：`bi1.dir != target_dir` 且 `start_idx < end_idx` 时拆成前段 `[start_idx,start_idx]`（方向=首子结构）+ 后段 `[start_idx+1,end_idx]`（方向=target），两段 `is_sure=False`；单子结构无法拆时方向改为 `bi1.dir`。
- `collect_first_seg()` PEAK 分支：`want_dir==UP` 要求 `peak_val > begin_val`，`want_dir==DOWN` 要求 `peak_val < begin_val`；非 PEAK 交回 `super()`，但 `add_new_seg` 仍过 6.0 检查。
- 只替换结构层构造点；`_run_seg_list()`（数字层入口）保持原 `CSegListChan`。

---

## 三、强制样本验收（6.1）

直接调结构层对象接口（`_build_real_klc` + `cal_seg_and_zs`）结果：

| 样本 | 频率 | seg 条数 | segseg 条数 | 首段端价（seg0/segseg0） | 方向-首子 | 判据 |
|---|---|---|---|---|---|---|
| 001322 | 周线 | 4 | 2 | seg0 UP 13.31→25.35；ss0 UP 13.31→25.35 | ✅ | 与 70ad 一致 |
| 300263 | 日线 | 34 | 9 | seg0 DOWN 30.68→25.92；ss0 DOWN 30.68→25.92 | ✅ | 与 70ad 一致 |
| 600000 | 周线 | 11 | 4 | seg0 DOWN 8.30→6.41；ss0 DOWN 8.30→6.41 | ✅ | 与 70ad 一致 |

全部满足 `obj.start_bi.dir == obj.dir`（seg 与 segseg 均无方向-首子错配）。600056 周线（6.1.4 仅记录基线）：seg=11、segseg=4，首两段 `DOWN 5.11→4.19`、`UP 4.19→33.00`；9.5 残留（窗口低 9.73）仍为另案，未在本单夹带修复。

---

## 四、不变量与回归（6.2）

1. **方向-首子不变量**：8 样本（001322/300263/600000/600056/300255/300278/600061/301213）遍历 `chan_structure` + 结构层对象 `seg_list`/`segseg_list`，每条 `start_bi.dir == dir`，0 异常。
2. **100 只抽样**（`kline.db` 按 code 排序前 100，日线/周线各 100，有效样本过滤同现有 bars 口径）：日线有效 100、周线有效 100，方向错配 **0/100、0/100**（修补前日线 34、周线 18）。目标 0 达成。
3. **strokes（笔）逐字段一致**：8 样本 `chan_structure().strokes` 与修补前基线逐字段相等，修复不动笔。
4. **bsp 烟测**：`bsp_points_chan()` 8 样本均不抛异常，`trendbsp` 无静默空结果。
5. **数字层回归**：`segseg_structure()` 对 300255 周线、300263 周线、300278 日线、600061 周线、301213 周线输出与修补前基线逐字段一致（JSON 归一后，消除元组/列表序列化差异）；`seg_count`、`segseg`、`points`、`zs_last` 全部一致。
6. **工程校验**：`py_compile` exit 0；`pytest tests/test_parallel_price.py -q` 16 passed。

---

## 五、双仓库同步与提交

| 仓库 | 提交 | 说明 |
|---|---|---|
| chanlun-ref | `c1bd294` | fix(chan_segseg): 结构层方向-极点硬校验与首段终价守卫（70ad 6.0/4.5/7.5） |
| chanlun-time | `ce5fe43` | fix(chan_segseg): 结构层方向-极点硬校验与首段终价守卫（70ad 6.0/4.5/7.5），已推送 main（`3e60867..ce5fe43`） |

- 两仓库 `chan_segseg.py` SHA256：`20477658B25B956555CB0EEC3D05F7E8029B63EF97A67567A0115E3EADD31F55`，一致。
- `_vendor_chan/` 两仓库均无改动（git status 空）。
- `chan_struct.py`、FML 文件、数据库均未改。

---

## 六、缓存失效链核对

- `chan_segseg.py` 在 `src/chanlun_visual/result_cache.py::_STRUCTURE_FILES` 白名单内；内容变化使 `structure_version()` 变化，**结构分缓存自动失效**，无需手动 bump 常量。
- 数字层版本号未动：`screener_v792.ENGINE_VERSION = "v7.97q"`、`POOL_CACHE_VERSION = "bundle31"`、`struct_cache`（`bundle31`/`v7.97q`）均保留；本单不改数字层，这些不升版。`SCORING_VERSION = "structure.p19.chanpy-zs-theorem2"` 未随本单 bump。

---

## 七、红线核对

1. 只改 `private_ext/p21_engine/chan_segseg.py` 一个生产文件，两仓同步。✅
2. 未改 `_vendor_chan/` 任何文件，未改 `chan_struct.py`、BSP 算法、选股阈值、前端、数据库、FML/UKL。✅
3. 未改 `_run_seg_list()`，未把结构层子类用于数字层 `segseg_structure()`；数字层 9.5 重扫与三线段门槛按验收版本保持。✅
4. `collect_first_seg()` 4.5 守卫仅用于 PEAK 分支；非 PEAK 交回 `super()`，未改 `FindPeakBi` 比较语义。✅
5. `_StructSegListChan` 复用现有 `CSegListChan` 流程与 `CSeg` 构造，除方向-极点拆分与 4.5 守卫外未改特征序列分型/端点确认/`is_sure` 传播；未改写 `CSeg.check()` 或 vendor 全局断言。✅
6. 未顺手实现 9.5（整窗口极值重扫），未改 `segseg` 端点对象绑定，未调 `zs_by_level["segseg"]`/`segBsp`/`trendBsp`/三级走势算法；9.5 另案待拍板。✅
7. 未为“旧输出条数不变/旧选股结果不变”回退首段修复；修复后条数变化属预期，已在第三节列明。✅
8. 未改施工单/验收记录/数据库数据；未夹带 FML 同步修改。✅

---

## 八、过程说明

- 修补前基线由 `work/baseline_struct_20261229.py` 生成（JSON 存 `work/baseline_struct_20261229.json`），记录 8 样本结构层对象、`strokes`、bsp 与 5 组数字层输出。
- 修补后验证脚本：`work/verify_struct_20261229.py`（8 样本 + 强制断言 + 数字层回归 + 不变量）、`work/verify_struct_100_20261229.py`（100 只日/周抽样）。
- 数字层首次对比失败是 JSON 序列化伪差异（基线把 `zs` 元组 `(9.17,4.96)` 变列表），非代码回归；`verify_struct_20261229.py` 加入 `_norm()`（JSON 往返）归一后全部一致。
- 服务重启：旧 PID 6260 已停，WMI 启动 serve.py（PID 4408，监听 worker PID 13120，创建于 2026-12-29 19:23:36）；`/api/health` → `{"status":"ok","version":"0.6.8","execution_allowed":false}`。
- **服务重启更正（复核后）**：验收时点监听 8791 的实为 12:27 启动的 PID 17136（`uvicorn chanlun_visual.api:app` 直启，早于修复提交 19:02，加载修复前代码）；我 19:0x 用 serve.py 启动的 PID 16324 绑定 8791 失败即退出。复核确认后已停 17136、用 serve.py 重启（PID 4408/13120，19:23:36），服务现已加载修复后代码。

---

## 九、结论

| 验收项 | 结论 |
|---|---|
| 代码改动（仅 chan_segseg.py，子类方案） | 通过 |
| 强制样本 001322/300263/600000 | 通过 |
| 方向-首子不变量 | 通过 |
| 100 只日/周抽样 0 错配 | 通过 |
| 数字层 5 样本回归 | 通过 |
| 编译 + pytest | 通过 |
| 两仓库同步 + SHA256 一致 | 通过 |
| 服务健康 | 通过 |

**验收结论：通过，可交付。**
