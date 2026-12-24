# chanlun-time

> 缠论结构形态叠加时间周期共振，本地研究工作台。

本仓库从 [chanlun-trading-system](https://github.com/noahnan-max/chanlun-trading-system) 派生，保留原有缠论结构引擎与可视工作台，在此基础上扩展了时间周期共振（数字层）、免费行情源、自选池扫描与任务化选股。2026-12-24 起，包含 `private_ext/` 在内的全部代码在本仓库公开。

> ⚠️ **仅供技术研究与学习，不构成投资建议，不提供买卖指令，不承诺收益。** 缠论存在主观性与失效风险，盈亏自负。

## 能力概览

| 模块 | 入口 | 说明 |
|---|---|---|
| 结构引擎 | `src/chanlun_visual/engine.py` | 包含处理 → 分型 → 笔 → 线段 → 中枢 → 背驰 → 买卖点候选；每个对象带确认时间、可用时间、定义模式、近似损失 |
| 数字层 | `src/chanlun_visual/digital_api.py`、`private_ext/p21_engine/` | 六方周期取点、终1 与终2、六方角与 dev 容差、门控五条，输出共振点 |
| 可视工作台 | `src/chanlun_visual/static/`、`ui/` | K 线标注 + 图层控制 + 时点回放，`execution_allowed=false` 全局锁定 |
| 行情源 | `src/chanlun_visual/providers.py` | Baostock（长历史）、腾讯（分钟线）、东方财富 MCP（积分制），默认不复权 |
| 选股 | `private_ext/screener_v792.py`、`src/chanlun_visual/public_screener.py` | 两套口径：v7.92 与 public-structure-1，见「选股的两套口径」 |
| 扫描任务 | `private_ext/screen_tasks.py`、`market_scope.py` | 异步跑批，按 scope、板块、时间窗口筛选，支持结果缓存与跨日复用 |
| 页面 | `src/chanlun_visual/static/pages/` | 首页、个股详情、数字层视图、结果页，纯静态构建产物 |

## 界面

三张实机截图，数据为 2026-11-28 收盘后的历史快照。

**图表研究**：K 线叠加笔、线段、中枢，右侧同步显示结构证据与门控状态。

![图表研究](./docs/screenshots/chart-research.png)

**选股结果**：三级共振筛选后的个股列表，带方向、窗口、买点类型与共振数。

![选股结果](./docs/screenshots/screening-result.png)

**结构分解**：单只票的中枢结构、三类买卖点分型与级别共振。

![结构分解](./docs/screenshots/structure-detail.png)

## 开发历程

以下按实际推进顺序记录，不做事后美化。

### 1. 先立结构契约，再谈信号

上游已有一套结构分析管线。本仓库做的第一件事是把契约固定下来：每个分型、笔、线段、中枢、背驰对象都同时带**确认时间**与**可用时间**，并显式标注**定义模式**（strict / research_proxy）与**近似损失**。这样后续任一环节改动都能回答两个问题：结论在哪个 K 线才真正可用，以及偏离原文定义多少。

结构层按职责拆成三段：`structure_parent.py` 只做父级装配（段级中枢序列、段级背驰点、笔级背驰档位），自己不作判断；`structure_score.py` 只打分（区间套 45、背驰 35、买卖点 20），不否决、不排序；`signal_tiers.py` 是买卖点档位（strict / weak / 非买卖点）的单一事实来源，禁止各模块再各自维护一份。数据质量门 `DataQualityError` 放在最前面，缺数据直接拒绝计算，不用残缺 K 线凑结论。

### 2. 与公式、DLL 逐笔对拍

只在 Python 内部自洽不算验证。做法是把交易端实际使用的公式在 Python 里复刻成可测函数，包括 `p21_engine/sim_fml_v792.py`（v7.92 公式复刻）、`chan_bi_fml.py`（笔）、`fml_segshadow.py`（线段影子）、`struct_pool.py`（端点池）。同一份 K 线分别喂给公式复刻与工作台引擎，笔、线段、端点逐个比对，不一致就定位到具体 K 线下标，再判断是实现差异还是口径差异。

这条比对链后来延伸到 DLL 侧：交易端 DLL 导出的笔序列与工作台笔序列用同一套比对口径核对，差异按单笔列出，逐条归因到包含处理、顶底取舍或新笔老笔口径。对拍基准集随每次口径升级同步扩样，避免一次修复在别处引入新偏差。

### 3. 行情源统一，口径先定

选股结论对复权敏感。本仓库把口径固定为**默认不复权**，与 v7.92 历史结果一致，前复权只在调用方显式要求时使用。行情源做了统一适配：Baostock 提供长历史日线与 5/15/30/60 分钟线，腾讯公开行情提供约 6 年日线与 60/30/5 分钟线且无需 Key，东方财富 MCP 走积分制且额度用尽自动回退。返回体始终带 `source` 字段，如实标注实际来源，不做静默替换。

### 4. 工作台三轮迭代

前端迭代三轮：第一批搭好 K 线画布与图层开关，第二批补时点回放与提前渲染（先出骨架再补数据，避免长任务白屏），第三批做审查修复（标注错位、空数据态、移动端布局）。所有页面共用一条底线：`execution_allowed=false`，界面不提供下单入口，不连接券商，不上传用户数据。

### 5. 数字层：从形态到时间周期

缠论原体系主要在结构形态上做定义：分型、笔、线段、中枢，描述的是图形长什么样。趋势与盘整是两个核心状态，但原体系没有在底层逻辑上给出可计算的数字定义，判断依赖看图与经验。

数字层是对这件事的初步尝试：把结构对象换算成确定的数字坐标，让趋势与盘整的判断可以按数字复算，不再只靠形态目测。这是把结构层统一起来的一步，还没有覆盖原体系的全部模糊处。

数字层解决的问题是「同一个结构，在什么时间窗内才成立」。`p21_engine` 下按职责拆分：`lf6_core.py` 做六方周期核心计算，`time_contract.py` 管时间轴与可用性，`num_evid.py` 做数字证据链，`nest_detect.py` 做区间套与嵌套检测，`bs_points.py` 输出买卖点候选。判定一律带容差与门控：六方角偏差按链别设限，门控五条逐条核查，任一条件不满足就整条作废或标为过期，不做部分放行。

数字层有自己的入口 `digital_api.py` 与契约校验 `digital_contract.py`，结果字段固定，前后端按同一份契约解析。

### 6. 选股任务化

早期选股是同步接口，几千只票跑一次会超时。改为任务制：`screen_tasks.py` 负责创建与状态流转，`market_scope.py` 负责市场与板块取票（沪深 A、创业板、科创板、原中小板），`ranking_pool.py` 与 `resonance.py` 负责候选排序与共振归并。缓存分三层：`struct_cache.py` 存结构图层，`screen_fast_cache.py` 存快速通道结果，`screen_result_cache.py` 存整批结果，跨日按端点池复用，避免每天重算历史段。

一个已修复的真实缺陷记录在案：单票池场景下 `scan_stream` 跳过多进程分支，`workers` 仍停在默认 4，而单进程循环以 `workers <= 1` 为门槛，结果一只票都没跑，整轮静默返回 0 条，看起来像「当天无票」。修复是在 `else` 分支把 `workers` 复位为 1，并补一条离线回归测试锁住该路径。

### 7. 公开

2026-12-24 决定整体公开：`private_ext/` 全量进入仓库，路径全部改为相对路径或环境变量，不携带任何账号、密钥与本机目录。许可证同步改为 Business Source License 1.1，允许研究、评估、测试与非生产用途，生产与商业用途需书面授权。算法一旦公开即不可撤回，后续的商业保护放在分发形态上（私有 wheel、DLL 注册码与试用期），不在源码可见性上。

## 通达信 时间周期 + 缠论 公式版

[`tdx/`](./tdx/) 目录是通达信公式版，核心是 **81 号池驱动 B 链选股公式**：以缠论结构定形态，以终 2 完成窗口定时间周期，装好后在条件选股里直接扫全板。

| 公式 | 类型 | 用途 |
|---|---|---|
| `81_选股_池驱动B链.txt` | 条件选股 | 父子链共振选股，主入口 |
| `82_诊断_父子链副图.txt` | 副图 | 逐根显示事件码，排查选中原因 |
| `84_主图_笔线段走势.txt` | 主图叠加 | 画笔、线段、走势 |
| `85_授权状态_副图.txt` | 副图 | 试用与授权状态 |

配套 32 位 DLL 做结构计算，30 天全功能试用。安装步骤与参数说明见 [tdx/README.md](./tdx/README.md)。

## 快速开始

```bash
git clone https://github.com/miachael-gao/chanlun-time.git
cd chanlun-time
pip install -e .
chanlun-visual doctor --json      # 环境自检
chanlun-visual                    # 启动工作台，默认 127.0.0.1:8791
```

打开 <http://127.0.0.1:8791> 即可使用；也可直接跑 API：

```bash
uvicorn chanlun_visual.api:app --host 127.0.0.1 --port 8791
```

行情缓存目录默认是仓库下的 `data/`，可用环境变量 `CHANLUN_DATA_DIR` 指到别处。没有本地行情缓存时，通用缠论分析仍可用 CSV 或内置样本跑通。

## 行情数据

| 数据源 | 费用 | 复权 | 日线历史 | 分钟线 | 说明 |
|---|---|---|---|---|---|
| Baostock | 免费 | 前复权 / 不复权 | 2005 年至今 | 5/15/30/60 分 | 默认源；5 分钟线逐日返回，较慢 |
| 腾讯公开行情 | 免费 | 前复权 / 不复权 | 约 6 年（可按年分页延长） | 60/30/5 分 | 无需 Key |
| 东方财富 MCP | 积分制 | 前复权 | 长 | 不支持 | 需设置 `EM_API_KEY`，额度用尽自动回退 |

口径：**默认不复权**，与 v7.92 选股口径保持一致。`/api/quote?source=baostock|tencent|eastmoney` 可显式指定，返回体的 `source` 字段如实标注实际来源。

## 选股的两套口径

服务启动时按顺序尝试加载 `private_ext/`：先看环境变量 `CHANLUN_PRIVATE_EXT`，再看仓库根目录的 `private_ext/`。本仓库已包含该目录，因此默认走 v7.92。

| 口径 | 加载条件 | 引擎标识 | 判据 |
|---|---|---|---|
| v7.92 | `private_ext/screener_v792.py` 可导入 | `v7.92` | 结构图层 + 数字层 + 三类买卖点 + 区间套，完整链路 |
| public-structure-1 | 私有层缺失时自动回退 | `public-structure-1` | 仅公开结构图层：中枢突破、线段转折、背驰，三判据取并集 |

两者**口径不同，结果不可对账**。同一只票在一边命中、另一边不命中属正常现象，不是缺陷；响应体的 `engine_version` 字段用于区分。公开回退实现见 [public_screener.py](src/chanlun_visual/public_screener.py)，文件头写明了三条判据与差异披露。

## 目录结构

```
chanlun-time/
├── src/chanlun_visual/
│   ├── engine.py            # 结构计算管线 + 数据质量门
│   ├── structure_parent.py  # 父子级别配对
│   ├── structure_score.py   # 结构评分
│   ├── signal_tiers.py      # 信号分层
│   ├── digital_api.py       # 数字层转发层（缺失时返回 None，由 api 降级）
│   ├── digital_contract.py  # 数字层字段契约
│   ├── public_screener.py   # 公开口径选股（私有层缺失时回退）
│   ├── providers.py         # Baostock / 腾讯 / 东财行情适配
│   ├── resonance.py         # 周期共振归并
│   ├── ranking_pool.py      # 候选排序
│   ├── api.py               # FastAPI 服务
│   ├── private_loader.py    # 私有扩展加载器
│   └── static/              # 前端构建产物
├── private_ext/
│   ├── p21/                 # 数字层接入层
│   ├── p21_engine/          # 数字层算法（六方周期、区间套、买卖点）
│   ├── v793_audit/          # 口径审计脚本
│   ├── screener_v792.py     # v7.92 选股
│   ├── screen_tasks.py      # 扫描任务
│   └── market_scope.py      # 市场与板块取票
├── ui/                      # React + TypeScript + ECharts 源码
├── references/              # 缠论规则细则（按需加载）
├── tests/                   # 数据门、无未来函数、公开口径与 API 测试
└── SKILL.md                 # AI Skill 规则入口
```

## 测试

```powershell
$env:PYTHONPATH="<仓库路径>\src"
python -m pytest tests -q
```

最近一次改动后的实测结果：

| 项 | 结果 |
|---|---|
| `tests/test_public_screener.py` + `test_api.py` + `test_digital_contract.py` | 全绿 |
| 300 只自选池、v7.92、单日 asof | total 300、hits 152、stocks_hit 104、resonance_points 94、buy_type_available 74、errors 5 |
| 同次任务返回字段 | `rule_version=v7.92`、`scope=watchlist`、`combined_score` 有值 |
| `/api/health`、`/`（SPA 骨架） | 200 |

`errors=5` 是单票取数失败计数，任务不因个别票失败而中断，计数随结果一并返回。

## 与上游的关系

- 结构引擎、规则文档、工作台骨架来自 chanlun-trading-system（本仓库自有上游）
- 结构分析层（包含处理 / 分型 / 笔 / 线段 / 中枢 / 背驰 / 买卖点）参考并沿用 chan.py 的 MIT 许可实现，见 `NOTICE`
- 本仓库新增：时间周期共振数字层、免费行情源与不复权口径、任务化选股与三层缓存、公开口径回退选股
- 上游更新可 `git pull upstream main` 合并（`upstream` 指向原仓库）

## 许可

本仓库以 **Business Source License 1.1（BSL 1.1）** 发布，全文见 `LICENSE`。

- 允许：复制、修改、创作衍生作品、再分发，以及研究与评估、测试、开发等非生产用途。
- 需要授权：任何生产用途或商业用途，须另行取得书面商业授权。
- 转换日期（Change Date）：2030-12-24。自该日起，本仓库按 Apache License 2.0 授权。
- 例外：源自 chan.py（MIT，Copyright (c) 2022 Memos）的部分继续适用 MIT 条款，不受 BSL 1.1 限制，具体见 `NOTICE`。

BSL 1.1 不是 OSI 认可的开源许可，属于源码可见（source available）许可。已公开的代码不会撤回，后续的商业保护通过分发形态实现：私有 wheel 通道、DLL 注册码与试用期。

## 支持本项目

工作台、数字层与通达信公式全部免费可下载，代码也可以读和改。如果你觉得这个项目对你有帮助或有启发，可以请我喝一杯奶茶！

- 赞赏是自愿支持，不解锁任何授权，不改变功能限制。
- 商业使用仍需按本仓库许可条款取得书面授权，赞赏不构成许可。
- 需要通达信公式版的正式授权，见 [`tdx/`](./tdx/) 目录，一次收费 49.88 元，永久有效。

微信扫码，请我喝一杯奶茶：

<img src="./docs/donation.png" width="240" alt="赞赏码">

## 安全与数据边界

- 仓库不含行情账号、API Key 与本机绝对路径；东财 Key 通过环境变量 `EM_API_KEY` 注入
- 服务默认只监听 127.0.0.1，不对外暴露，不收集用户数据，不发起交易
- 扫描结果与行情缓存写入 `data/`，已在 `.gitignore` 中排除
