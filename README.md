# chanlun-time

> 在缠论的结构形态上加上时间周期共振算法。

本项目是 [chanlun-trading-system](https://github.com/noahnan-max/chanlun-trading-system) 的派生工程：保留原有的缠论结构分析引擎与可视研究工作台，在此基础上扩展**时间周期共振**、**免费行情源**与**自选池扫描**。

> ⚠️ **仅供技术研究与学习，不构成投资建议，不提供买卖指令，不承诺收益。** 缠论存在主观性与失效风险，盈亏自负。

## 能力概览

| 模块 | 状态 | 说明 |
|---|---|---|
| 缠论结构引擎 | 已内置 | 包含处理 → 分型 → 笔 → 线段 → 中枢 → 背驰 → 买卖点候选，每个对象带确认时间 / 可用时间 / 定义模式 / 近似损失 |
| 可视研究工作台 | 已内置 | 本地优先，K 线标注 + 图层控制 + 时点回放，`execution_allowed=false` 全局锁定 |
| 行情数据源 | 已内置 | Baostock（免费、长历史）+ 腾讯（免费、分钟线），默认不复权 |
| 自选池扫描 | 私有扩展 | v7.92 选股逻辑不进入本仓库，通过 `private_ext/` 加载 |
| P2.1 引擎 | 私有扩展 | 商业机密算法，同样通过 `private_ext/` 加载 |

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

## 行情数据

| 数据源 | 费用 | 复权 | 日线历史 | 分钟线 | 说明 |
|---|---|---|---|---|---|
| Baostock | 免费 | 前复权 / 不复权 | 2005 年至今 | 5/15/30/60 分 | 默认源；5 分钟线逐日返回，较慢 |
| 腾讯公开行情 | 免费 | 前复权 / 不复权 | 约 6 年（可按年分页延长） | 60/30/5 分 | 无需 Key |
| 东方财富 MCP | 积分制 | 前复权 | 长 | 不支持 | 需设置 `EM_API_KEY`，额度用尽自动回退 |

口径：**默认不复权**，与 v7.92 选股口径保持一致。`/api/quote?source=baostock|tencent|eastmoney` 可显式指定，返回体的 `source` 字段如实标注实际来源。

## 私有扩展（不随仓库分发）

P2.1 引擎与 v7.92 选股属于商业机密，代码**不在本仓库内**。运行时按以下顺序查找：

1. 环境变量 `CHANLUN_PRIVATE_EXT` 指向的目录
2. 仓库根目录下的 `private_ext/`（已被 `.gitignore` 排除）

```
private_ext/
├── p21/             # P2.1 引擎与接入层
├── p21_engine/      # 算法模块
└── screener_v792.py # v7.92 选股
```

缺失时相关接口自动降级为 503，通用缠论分析与行情功能不受影响。

## 目录结构

```
chanlun-time/
├── src/chanlun_visual/
│   ├── engine.py          # 结构计算管线 + 数据质量门
│   ├── providers.py       # Baostock / 腾讯 / 东财行情适配
│   ├── api.py             # FastAPI 服务
│   ├── private_loader.py  # 私有扩展加载器
│   └── static/            # 前端构建产物
├── ui/                    # React + TypeScript + ECharts 源码
├── references/            # 缠论规则细则
└── SKILL.md               # AI Skill 规则入口
```

## 与上游的关系

- 结构引擎、规则文档、工作台骨架来自 chanlun-trading-system（本仓库自有上游）
- 结构分析层（包含处理 / 分型 / 笔 / 线段 / 中枢 / 背驰 / 买卖点）参考并沿用 chan.py 的 MIT 许可实现，见 `NOTICE`
- 本仓库新增：时间周期共振方向、免费行情源、不复权口径、私有扩展隔离机制
- 上游更新可 `git pull upstream main` 合并（`upstream` 指向原仓库）

## 许可

本仓库以 **Business Source License 1.1（BSL 1.1）** 发布，全文见 `LICENSE`。

- 允许：复制、修改、创作衍生作品、再分发，以及研究与评估、测试、开发等非生产用途。
- 需要授权：任何生产用途或商业用途，须另行取得书面商业授权。
- 转换日期（Change Date）：2030-12-24。自该日起，本仓库按 Apache License 2.0 授权。
- 例外：源自 chan.py（MIT，Copyright (c) 2022 Memos）的部分继续适用 MIT 条款，不受 BSL 1.1 限制，具体见 `NOTICE`。

BSL 1.1 不是 OSI 认可的开源许可，属于源码可见（source available）许可。
