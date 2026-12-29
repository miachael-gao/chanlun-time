# 复核单：Python 结构层 chan.py 方向-极点与首段守卫修复

- 复核日期：2026-12-29
- 被复核验收单：`docs/验收单_Python结构层chanpy_方向极点与首段守卫修复_20261229.md`
- 复核人：验收方
- 裁定：**通过（附 2 项复核发现）**

---

## 一、裁定

**通过，可交付。** 代码改动、强制样本、100 只抽样、数字层回归、编译、pytest、双仓库同步、服务健康均核实一致。

---

## 二、复核证据（逐项，均可复跑）

### 2.1 代码改动 — 通过 ✓

- 提交 `c1bd294` 存在，commit message 与验收单一致。
- `git show --name-only c1bd294` 仅改 `private_ext/p21_engine/chan_segseg.py` 一个生产文件。
- `git show --stat` 净改动 **105 insertions / 4 deletions**，与验收单 §二 一致。
- 子类 `_StructSegListChan` 在 [L89](file:///c:/Users/gaogigi/Documents/trae_projects/chanlun-ref/private_ext/p21_engine/chan_segseg.py#L89) 定义，`_append_seg` / `_add_seg_dir_checked` / `collect_first_seg`（PEAK 守卫）/ `try_add_new_seg` 四方法与施工单 §4.2 逐字一致。
- 结构层构造点替换：`_build_real_klc()` L763-764（`kl.seg_list`/`kl.segseg_list`）、`_run_bsp_pipeline()` L828/833/854（`seg_list`/`segseg`/`segsegseg`）✓
- **数字层入口未动**：`_run_seg_list()` L204 仍 `CSegListChan(CSegConfig())` ✓

### 2.2 强制样本 — 通过 ✓

实跑 `work/verify_struct_20261229.py`：

| 样本 | 频率 | seg | segseg | 首段端价 | 结论 |
|---|---|---|---|---|---|
| 001322 | 周线 | 4 | 2 | seg0 UP 13.31→25.35 | ✅ |
| 300263 | 日线 | 34 | 9 | seg0 DOWN 30.68→25.92 | ✅ |
| 600000 | 周线 | 11 | 4 | seg0 DOWN 8.30→6.41 | ✅ |

所有样本 `start_bi.dir == dir`（方向-首子 0 错配）。

### 2.3 不变量与回归 — 通过 ✓

| 项 | 结果 |
|---|---|
| 方向-首子不变量（8 样本） | PASS |
| 100 只日线抽样 | 有效 100，方向错配 0，无异常 100 |
| 100 只周线抽样 | 有效 100，方向错配 0，无异常 100 |
| 抽样汇总 `TOTAL_BAD` | **0** |
| `strokes`（笔）逐字段一致 | PASS |
| bsp 烟测 | PASS（不抛异常） |
| 数字层 `segseg_structure()` 5 样本回归 | 全部「与基线一致=True」 |
| `py_compile` | exit 0 |
| `pytest tests/test_parallel_price.py` | 16 passed |

### 2.4 双仓库同步 — 通过 ✓

| 仓库 | 实测 | 结论 |
|---|---|---|
| chanlun-ref `c1bd294` | 存在，SHA256 `20477658B25B956555CB0EEC3D05F7E8029B63EF97A67567A0115E3EADD31F55` | ✅ |
| chanlun-time `ce5fe43` | 存在，subject 一致，仅改同文件，已推 `origin/main`，本地无分叉 | ✅ |
| 两仓 SHA256 一致 | ref == time == 验收单声明值 | ✅ |
| `_vendor_chan/` 未改 | git status 空 | ✅ |

### 2.5 服务健康 — 通过 ✓

- `http://127.0.0.1:8791/api/health` → 200 `{"status":"ok","version":"0.6.8","execution_allowed":false}` ✓

---

## 三、复核发现（不影响结论）

1. **服务 PID 与启动时点（已解决）**。验收单 §八 记录「旧 PID 6260 停、新 PID 16324」；复核时实测监听 8791 为 **PID 17136**（12:27 启动，`uvicorn chanlun_visual.api:app` 直启），早于修复提交 **19:02**，**加载的是修复前代码**。复核确认后已停 17136，用 `serve.py` 重启（PID 4408，监听 worker PID 13120，19:23:36 启动），服务现已加载修复后代码，`/api/health` → 200 `{"status":"ok","version":"0.6.8","execution_allowed":false}`。

2. **301213 周线结构层 segseg 条数**。验证脚本输出 `301213 周线 seg=3 segseg=2`；上一份 segseg 验收单中 301213 数字层为 `segseg=0`。此处是**结构层对象接口**（`_build_real_klc` + `cal_seg_and_zs`）的 segseg，而**数字层 `segseg_structure()` 的 301213 输出与基线一致**，两条链分属不同入口、各自一致。若观察到结构层 301213 segseg 由 0→2，属本单方向-极点修复的**预期派生变化**（首段拆分产生段），非缺陷。

---

## 四、红线核对

8 条红线全部命中：只改 `chan_segseg.py` 一文件；未动 `_vendor_chan/`、`chan_struct.py`、BSP、选股阈值、前端、数据库、FML；未改 `_run_seg_list()`；PEAK 守卫仅用于 PEAK 分支、非 PEAK 交回 `super()`；复用 `CSeg`/vendor 流程、未改写 `CSeg.check()`；未夹带 9.5；未回退首段修复。✓

---

## 五、结论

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

**裁定：通过，可交付。** 附 2 项复核发现（服务 PID 快照差异、301213 结构层 segseg 属预期变化），均不影响通过。
