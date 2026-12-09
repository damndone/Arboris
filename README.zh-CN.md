<div align="center">

[English](README.md) · **简体中文**

# Arboris

**本地优先的通用统计数据分析工具：上手容易，原生带 AI Agent，
每个结果都能追溯到数据，所有能力都能在图形界面里手动完成。**

[![Release](https://img.shields.io/github/v/release/damndone/Arboris?label=release&color=2f6feb)](https://github.com/damndone/Arboris/releases/latest)
[![License: AGPL-3.0-only](https://img.shields.io/badge/license-AGPL--3.0--only-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab)](#环境要求)
[![Node.js](https://img.shields.io/badge/node-20.19%2B-5fa04e)](#环境要求)

[![中文官网](https://img.shields.io/badge/%E4%B8%AD%E6%96%87%E5%AE%98%E7%BD%91-arboris--ai.pages.dev%2Fzh-1f2328?style=for-the-badge)](https://arboris-ai.pages.dev/zh/)
[![Website](https://img.shields.io/badge/Website-English-1f2328?style=for-the-badge)](https://arboris-ai.pages.dev/)
[![使用手册](https://img.shields.io/badge/%E4%BD%BF%E7%94%A8%E6%89%8B%E5%86%8C-docs%2Fmanual-1f2328?style=for-the-badge)](docs/manual/README.md)
[![Releases](https://img.shields.io/badge/Releases-v1.9.1-1f2328?style=for-the-badge)](https://github.com/damndone/Arboris/releases)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/graph-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/graph-light.webp">
  <img alt="Arboris 的 Analysis 视图：一次 CSV 导入、清洗后的数据、一个 OLS 模型和一个 IV/2SLS 模型，各自连着结果" src="docs/assets/readme/graph-light.webp" width="100%">
</picture>

<sub>按下面“快速上手”操作后的 <b>Analysis</b> 视图：项目里的每一步从数据连到结果——一次导入、一次在界面里跑的 OLS、一次在命令行里跑的 IV/2SLS，
数据是仓库自带的 <code>examples/datasets/iv_returns_to_schooling.csv</code>。截图来自本地真实运行的 <code>main</code>，未配置 AI 服务商。产品界面为英文。</sub>

</div>

---

## Arboris 是什么？

Arboris 是在你自己电脑上运行的通用统计数据分析工具。打开 CSV、`.xlsx`、`.sav` 或 `.dta` 文件后，有三种等价的用法：

- **手动**：菜单、数据编辑器和结果表，设计得容易上手。
- **在 Analysis 视图里一步步看**：每次导入、清洗、建模和报告都连成一步步的流程，能看到每个结果从哪来，
  也可以查看、重跑，或者从某一步分出新的分析。
- **和 Agent 对话**：用中文或英文提问。模型负责规划和解释，所有数字由确定性的统计引擎计算。

没有哪项能力只有 Agent 能用。不配置 AI 服务商时，除了 Agent 和 AI 撰写的文字，其余功能都能用。

| | |
|---|---|
| **数字可信** | 模型从不自己算统计量。回复里的每个数字在你看到之前都要和结果核对。 |
| **每步留痕** | 修改只会新增节点，不覆盖任何东西。报告里每个数字都注明来源。 |
| **不追显著性** | 为了“显著”而删观测、换设定会被拒绝，并记入分析台账。 |
| **数据留在本地** | 唯一的网络请求发往你配置的 AI 服务商。默认只发变量名、标签和摘要，不发数据行。 |

## 功能

**数据**：读写 `.sav`/`.zsav`、`.dta`、`.xlsx`、`.csv`、`.parquet`，保留变量标签、值标签、缺失值代码和测量级别。
筛选、重编码、合并、追加、长宽转换、汇总、去重，每一步都是一个节点。

**描述统计与检验**：`summarize`、频数表、相关、t 检验、带事后比较的方差分析、卡方、Fisher 精确检验、
非参数检验、效应量、功效分析、bootstrap 与置换检验、多重比较校正。

**模型**：OLS、logit、probit、Poisson、负二项、GLM、有序与多项 logit、分位数回归、零膨胀与 hurdle、
面板固定/随机效应、混合效应、IV/2SLS 与 GMM、Cox、ANOVA/ANCOVA/MANOVA。
稳健、聚类、Newey–West 和抽样设计标准误；权重；多重插补。

**后估计**：Wald 与似然比检验、`lincom`、`nlcom`、边际效应、共线性、完全分离和弱工具变量检查。

**因果推断**：DiD，从 TWFE 和事件研究到 Callaway–Sant'Anna、Sun–Abraham、
de Chaisemartin–D'Haultfœuille，加 Honest-DiD 敏感性分析、匹配、合成控制。

**时间序列及其他**：ARIMA/SARIMA、ETS、ARMA–GARCH、VAR/VECM、单位根与协整检验、主成分、因子分析、
聚类、生存曲线、元分析、ROC、空间统计、lasso、岭回归和随机森林。

**报告**：根据一次运行的证据起草，每个数字都有引用，导出 HTML、Word 或 LaTeX。每个分析都能导出为可复现的脚本。

**Agent**：任何操作之前先给出可见、可编辑的计划。三种模式：*Review every step*（每步都问）、
*Run read-only analyses*（只读分析直接跑）和 *Auto within approved plan*（批准的计划内自动执行）。
改原始数据、导出、外发数据在任何模式下都要逐次批准。
随时插话纠正、中断或回退；服务重启后回合继续。

由代码生成的完整清单：[能力参考](docs/manual/reference/capabilities.md)（英文）。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/tables-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/tables-light.webp">
  <img alt="Arboris 的 Tables 视图：IV/2SLS 与 OLS 估计并排，每个估计都注明存储来源，下方是系数表和 Table 1" src="docs/assets/readme/tables-light.webp" width="100%">
</picture>

<sub>同一项目的 Tables 视图：已保存的估计并排比较，每个数字都带来源。</sub>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/agent-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/agent-light.webp">
  <img alt="Arboris 的 Agent 面板：用中文比较 OLS 与 IV 中 educ 系数的回答、数字核对撤回早先草稿的提示，以及弱工具变量检验结果" src="docs/assets/readme/agent-light.webp" width="100%">
</picture>

<sub>同一项目上一次真实的 Agent 回合：用中文提问，比较 OLS 与 IV 两次运行里的 <code>educ</code> 并检查工具变量强度。
在 <i>Review every step</i> 模式下，Agent 提议做弱工具变量检验，批准后运行（partial F = 103.39）。
数字核对撤回了一版引用了不对应任何结果的数字的草稿，Agent 随后重写。
模型：NVIDIA 免费 API 上的 <code>nvidia/nemotron-3-ultra-550b-a55b</code>；13 步，约 6 分钟。</sub>

## 快速上手

### 环境要求

| | 版本 | 用途 |
|---|---|---|
| Python | 3.11 或更新 | 后端和 `workbench` 命令行 |
| Node.js | 20.19 或更新（22.13+、24） | 网页界面 |
| Rust（`cargo`）和 C++ 编译器 | 较新版本即可 | *可选*：原生数值核心 |
| macOS | — | `run-local-contained.sh`，它会做一次 macOS 沙箱检查 |

以下步骤在 macOS（Apple 芯片）、Python 3.14、Node.js 24 上核对过。

### 1. 安装

```bash
git clone https://github.com/damndone/Arboris.git
cd Arboris
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
(cd frontend && npm ci)
```

可选：构建原生（Rust 和 C++）数值核心。有 Python 参考实现的分析不构建也能跑：

```bash
.venv/bin/python scripts/build_native.py
```

### 2. 启动

在仓库根目录开两个终端：

```bash
./scripts/run-local-contained.sh
```

```bash
cd frontend && npm run dev
```

打开 **http://127.0.0.1:5173**。后端监听 `127.0.0.1:8000`，只响应本机。

不是 macOS？改用 `.venv/bin/uvicorn workbench.api:app --host 127.0.0.1 --port 8000` 启动后端（未在 macOS 以外测试）。
这种方式下沙箱代码执行和线性混合模型会被拒绝，其余功能照常。

### 3. 第一个分析（在界面里）

1. **New project**：填 *parent folder*（绝对路径）和 *project name*，点 **Create project**。
2. **Import data**：选仓库里的 `examples/datasets/iv_returns_to_schooling.csv`（300 行模拟数据），点 **Save table**。
3. **Model**：*Model type* 选 **OLS (linear)**，*Dependent variable* 选 `wage`，*Regressors* 填 `educ, age`，点 **Save model**。
4. **Run → Validate and run**。运行出现在 Analysis 视图里；打开 **Tables** 看系数（稳健 HC1 标准误下 `educ` ≈ 1.043）。

### 4. 或者用命令行

命令行和界面、Agent 调用同一套服务，跑出来的结果出现在同一个 Analysis 视图里：

```bash
.venv/bin/workbench create ~/arboris-projects demo
.venv/bin/workbench run ~/arboris-projects/demo examples/datasets/iv_returns_to_schooling.csv wage --x educ --x age
.venv/bin/workbench run ~/arboris-projects/demo examples/datasets/iv_returns_to_schooling.csv wage \
    --model-type iv_2sls --x age --iv-endog educ --iv-instruments dist --iv-instruments momeduc
```

每次 `run` 会打印运行 id；报告在项目里的 `runs/<运行 id>/reports/report.html`。
`workbench models` 列出所有模型，`workbench --help` 列出所有命令。

### 5. 打开 Agent（可选）

打开 **Settings**（右上角齿轮），添加一个服务商：名称、兼容 OpenAI 的 base URL、API key 和模型。
Agent 在右侧面板里，可以这样问：*“把到大学的距离当工具变量，教育回报还稳健吗？”*

手册（英文）：[Getting started](docs/manual/user/01-getting-started.md) ·
[Working with data](docs/manual/user/02-data.md) · [Analysis](docs/manual/user/03-analysis.md) ·
[The Agent](docs/manual/user/04-agent.md)。

## 结果如何验证

每个估计量都在各种设置下与至少两个独立的参考实现对照，一般在 1e-10 或更小的误差内一致。默认路径上的数字如有变化，只会作为有说明的行为变化发布。
v1.9.1 发布前完整 gate 通过：后端 14,280 项测试，golden、invariant、snapshot 共 23 项零漂移，前端 2,336 项测试，
TypeScript 检查和 ESLint。各版本证据在 [`docs/superpowers/evaluations/`](docs/superpowers/evaluations/)。

## 版本状态

| | |
|---|---|
| **已发布：v1.9.1**（2026-11-20） | Agent 运行模式、可见可编辑的计划、插话纠正与回退、项目权限规则、原生数值核心（100 万行导入 + OLS：3.67 秒，v1.9.0 约 26 秒）。本版预注册的正式 Agent 评测**没有**跑完，不宣称达标。[发布说明](docs/releases/v1.9.1-release-notes.md) |
| **开发中：v1.9.2** | 以下是目标，不是已发布功能：统计专用 Agent，并与通用 Agent 对比测量；分版本的推断默认（例如 OLS 的 HC0–HC3）；新分析使用 Rust 数值引擎（engine v2），engine v1 保持逐位一致。 |
| **规划中** | 量化金融研究包：因子研究与策略验证。见 [路线图笔记](docs/superpowers/roadmap/)。 |

各版本：[发布说明](docs/releases/) · [GitHub Releases](https://github.com/damndone/Arboris/releases) ·
[历史与存档](docs/history/README.md)。

## 文档

- [使用手册](docs/manual/README.md)（英文）：上手、数据、分析、Agent、可信与记录。
- [开发者手册](docs/manual/README.md#for-people-extending-arboris)（英文）：架构、扩展、测试与发版。
- [Trust and records](docs/manual/user/05-trust.md)（英文）：分析台账、向 AI 服务商共享数据、准确性证据。

## 本地运行的安全模型

- 后端只接受回环主机名，以及 `Origin` 为界面地址的请求（默认 `http://localhost:5173`，同端口的
  `127.0.0.1` 和 `[::1]` 也算在内）。其他网页无法操控或读取它。被拒请求返回 `403`，记录在
  `~/.workbench/egress_audit.jsonl`。
- 要用别的界面端口或主机名，必须显式放行：
  `WORKBENCH_ALLOWED_ORIGINS=http://localhost:5190` 或 `WORKBENCH_ALLOWED_HOSTS=workbench.test`。
- 只支持单 worker：`WORKBENCH_WORKERS` 或 `WEB_CONCURRENCY` 不为 `1` 时后端拒绝启动。

## 开发

```bash
.venv/bin/python -m pytest                     # 后端测试
(cd frontend && npm test && npm run typecheck)  # 前端测试与类型检查
python3 scripts/lint_rules.py                   # 项目 lint 规则
bash scripts/gate.sh --full                     # 完整发版 gate
```

贡献者和编程 Agent 的规则见 [`AGENTS.md`](AGENTS.md)。

| 路径 | 内容 |
|---|---|
| `backend/workbench/` | 引擎、模型包、契约、HTTP 层、Agent |
| `frontend/src/` | React 界面：数据编辑器、Analysis 视图、结果、Agent 面板、报告 |
| `native/` | Rust 和 C++ 数值核心 |
| `tests/` | 后端测试、参考实现对照、golden 与 invariant 快照 |
| `docs/manual/` | 使用手册和开发者手册 |
| `docs/releases/` | 发布说明，每版一份 |
| `examples/datasets/` | 上面用到的小型示例数据 |

## 许可证

Copyright (C) 2026 damndone.

Arboris 是自由软件，采用 [GNU Affero 通用公共许可证第 3 版（仅此版本）](LICENSE)（AGPL-3.0-only）。
你可以使用、研究、修改和分享它。如果你分发修改后的版本，或者通过网络让别人使用修改后的版本，
就必须按同一许可证向他们提供完整源代码。

如需不受这些条款约束的商业授权，请通过 [GitHub](https://github.com/damndone) 联系作者。
