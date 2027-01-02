<div align="center">

[English](README.md) · **简体中文**

# Arboris

**让研究，清晰发生。**

在你的电脑上做统计，每个数字都能追溯。

[![Release](https://img.shields.io/github/v/release/damndone/Arboris?label=release&color=2f6feb)](https://github.com/damndone/Arboris/releases/latest)
[![Beta](https://img.shields.io/badge/beta-v1.9.2.2-d97706)](https://github.com/damndone/Arboris/releases/tag/v1.9.2.2)
[![License: AGPL-3.0-only](https://img.shields.io/badge/license-AGPL--3.0--only-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab)](#环境要求)
[![Node.js](https://img.shields.io/badge/node-20.19%2B-5fa04e)](#环境要求)

[![中文官网](https://img.shields.io/badge/%E4%B8%AD%E6%96%87%E5%AE%98%E7%BD%91-arboris--ai.pages.dev%2Fzh-1f2328?style=for-the-badge)](https://arboris-ai.pages.dev/zh/)
[![Website](https://img.shields.io/badge/Website-English-1f2328?style=for-the-badge)](https://arboris-ai.pages.dev/)
[![使用手册](https://img.shields.io/badge/%E4%BD%BF%E7%94%A8%E6%89%8B%E5%86%8C-docs%2Fmanual-1f2328?style=for-the-badge)](docs/manual/README.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/map-dark.webp">
  <img alt="Arboris 的 Analysis 视图：一份 3,200 行的面板数据分出六个模型，各自连到结果" src="docs/assets/readme/map-light.webp" width="100%">
</picture>

<sub>一份数据，六个模型，一张图。v1.9.2.1 在模拟数据上的真实运行；产品界面为英文。</sub>

</div>

> [!IMPORTANT]
> **v1.9.2.2 Beta 开放试用**（预发布，2027-01-01）。它不在默认分支上，本页其余内容介绍的是稳定版。
>
> - **新增：** 打开 Parquet 和 SQLite；符合条件的新横截面 OLS 默认用 HC3；Logit、Probit 和泊松回归会计入抽样设计。
> - **两项验收尚未通过：** 最终代码没有完成整套复验（Y93），也没有通过正式性能验收（Y94）。
> - **部分旧结果可能改变。** 请在项目副本中试用，并按[复核清单](https://github.com/damndone/Arboris/blob/v1.9.2.2/docs/releases/v1.9.2.2-release-notes.md#%E5%A4%8D%E6%A0%B8%E6%97%A7%E7%BB%93%E6%9E%9C)检查。
>
> ```bash
> git clone --branch v1.9.2.2 https://github.com/damndone/Arboris.git
> ```
>
> 也可以[下载压缩包](https://github.com/damndone/Arboris/archive/refs/tags/v1.9.2.2.zip)，再按 [Beta 的安装步骤](https://github.com/damndone/Arboris/blob/v1.9.2.2/README.zh-CN.md#1-%E5%AE%89%E8%A3%85)操作。详见[发布说明](https://github.com/damndone/Arboris/releases/tag/v1.9.2.2)。

## Arboris 是什么？

在你自己电脑上运行的通用统计分析工具。打开 CSV、Excel、SPSS 或 Stata 文件，可以手动做，可以在图上一步步做，也可以用中文或英文交给 Agent。三种方式用同一个引擎，没有哪项能力只有 Agent 能用。

| | |
|---|---|
| **数字可信** | 统计量由引擎计算，不由模型计算。回复里与任何结果都对不上的数字会被标出。 |
| **每步留痕** | 修改只会新增步骤，不覆盖任何东西。报告里每个数字都注明来源。 |
| **不追显著性** | 为了“显著”而删观测、换设定会被拒绝，并记入分析台账。 |
| **数据留在本地** | 网络请求只发往你配置的 AI 服务商和经你批准的外部工具。默认只发送变量名、标签、摘要和结果，不发数据行。 |

## 看看界面

<table>
<tr>
<td width="50%" valign="top">
<b>Agent：三种估计，一次讲清</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/agent-dark.webp">
  <img alt="Agent 面板把 OLS、固定效应和 Callaway–Sant'Anna 的培训效应列成一张表" src="docs/assets/readme/agent-light.webp" width="100%">
</picture>
</td>
<td width="50%" valign="top">
<b>Add step：173 项操作，一搜就到</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/methods-dark.webp">
  <img alt="Add step 面板，173 项操作按用途分类" src="docs/assets/readme/methods-light.webp" width="100%">
</picture>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>数据：先预览改动，原数据不变</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/data-dark.webp">
  <img alt="数据视图计算新变量，应用前先预览" src="docs/assets/readme/data-light.webp" width="100%">
</picture>
</td>
<td width="50%" valign="top">
<b>模型：系数、区间、诊断在一页</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/model-dark.webp">
  <img alt="OLS 结果：聚类标准误、系数表和区间图" src="docs/assets/readme/model-light.webp" width="100%">
</picture>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>图表：诊断图自动画好</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/charts-dark.webp">
  <img alt="同一次运行的残差图、Q-Q 图和系数图" src="docs/assets/readme/charts-light.webp" width="100%">
</picture>
</td>
<td width="50%" valign="top">
<b>对照：模型并排</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/compare-dark.webp">
  <img alt="OLS 与面板固定效应的估计并排，每个估计注明来源运行" src="docs/assets/readme/compare-light.webp" width="100%">
</picture>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>报告：正文里的数字都连着结果</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/report-dark.webp">
  <img alt="报告草稿，系数和区间链接到保存的结果" src="docs/assets/readme/report-light.webp" width="100%">
</picture>
</td>
<td width="50%" valign="top">
<b>时间序列：ARMA–GARCH 与滚动验证</b>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/timeseries-dark.webp">
  <img alt="ARMA–GARCH 结果：选出的阶数和各项检查状态" src="docs/assets/readme/timeseries-light.webp" width="100%">
</picture>
</td>
</tr>
</table>

<details>
<summary>自己重跑这些画面</summary>

面板数据是 [`examples/datasets/wage_panel.dta`](examples/datasets/wage_panel.dta)：400 名模拟工人，2016–2023 年。
按[快速上手](#快速上手)安装后运行：

```bash
.venv/bin/workbench create ~/arboris-projects training
P=~/arboris-projects/training; D=examples/datasets/wage_panel.dta
.venv/bin/workbench run $P $D log_wage --model-type ols --x educ --x exper --x female --x trained --covariance clustered --entity-col worker_id
.venv/bin/workbench run $P $D log_wage --model-type panel_ols --x hours --x trained --entity-col worker_id --time-col year --covariance clustered
.venv/bin/workbench run $P $D log_wage --model-type iv_2sls --x exper --x female --iv-endog educ --iv-instruments near_college
.venv/bin/workbench run $P $D log_wage --model-type cs_did --entity-col worker_id --time-col year --did-cohort-col first_trained --cs-control-group never --honest-did
.venv/bin/workbench run $P $D promoted --model-type logit --x educ --x exper --x female --x trained
.venv/bin/workbench run $P $D sick_days --model-type negative_binomial --x educ --x female --x trained
```

时间序列画面用的是仓库自带的 VIX 序列，去掉了没有数值的日期。Agent 对话是真实的，模型为 NVIDIA 免费 API 上的
`nvidia/nemotron-3.5-super-vl-120b-a12b`；重跑时措辞可能不同。

</details>

## 功能

| | |
|---|---|
| **数据** | 读写 `.sav`/`.zsav`、`.dta`、`.xlsx` 和 `.csv`，保留标签和元数据。筛选、重编码、计算、合并、追加、长宽转换、汇总、去重、填补缺失。 |
| **描述与检验** | 摘要、频数表、相关、t 检验、带事后比较的方差分析、卡方、Fisher 精确检验、非参数检验、信度、效应量、功效分析、bootstrap、置换检验、多重比较校正。 |
| **模型** | OLS、logit、probit、Poisson、负二项、GLM、有序与多项 logit、分位数回归、零膨胀与 hurdle、面板固定/随机效应、混合效应、IV/2SLS、GMM、Cox、ANOVA/ANCOVA/MANOVA。 |
| **推断** | 稳健、聚类、Newey–West 和抽样设计标准误；权重；多重插补；Wald 与似然比检验、`lincom`、`nlcom`、边际效应；共线性、完全分离和弱工具变量检查。 |
| **因果** | DiD，从 TWFE 和事件研究到 Callaway–Sant'Anna、Sun–Abraham、de Chaisemartin–D'Haultfœuille，加 Honest-DiD、匹配、合成控制。 |
| **时间序列** | ARIMA/SARIMA、ETS、ARMA–GARCH、VAR/VECM、单位根与协整检验。 |
| **多元与预测** | 主成分、因子分析、聚类、生存曲线、元分析、ROC、空间统计、lasso、岭回归、随机森林。 |
| **报告** | 根据一次运行的证据起草，每个数字都有引用；导出 HTML、Word、LaTeX，或用于打印成 PDF 的页面。每个分析都能导出为脚本。 |
| **Agent** | 计划可见、可编辑，三种模式：*Review every step*（每步都问）、*Run read-only analyses*（只读分析直接跑）、*Auto within approved plan*（批准的计划内自动执行）。改原始数据、导出、外发数据始终要你批准。 |

由代码生成的完整清单：[能力参考](docs/manual/reference/capabilities.md)（英文）。
Agent 的数字核对可能漏报或误报，重要结论请对照结果表。

## 快速上手

### 环境要求

| | 版本 | 用途 |
|---|---|---|
| Python | 3.11 或更新 | 后端和 `workbench` 命令行 |
| Node.js | 20.19 或更新（22.13+、24） | 网页界面 |
| Rust 和 Cargo | 1.89 或更新 | macOS 或 Linux 上的本地日志与 MCP 运行时 |
| C++ 编译器 | 较新版本即可 | 可选的数值核心 |
| macOS | — | 默认启动脚本，它会做一次 macOS 沙箱检查 |

以下步骤在 macOS（Apple 芯片）、Python 3.14、Node.js 24 上核对过。

### 1. 安装

```bash
git clone https://github.com/damndone/Arboris.git
cd Arboris
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cargo fetch --locked --manifest-path native/research/Cargo.toml
.venv/bin/python native/research/build.py
(cd frontend && npm ci)
```

可选：构建原生（Rust 和 C++）数值核心。有 Python 参考实现的分析不构建也能跑：

```bash
.venv/bin/python scripts/build_native.py
```

### 2. 启动

在仓库根目录运行：

```bash
.venv/bin/python scripts/run_local_demo.py
```

它会同时启动后端和网页界面。打开 **Arboris ready** 后面给出的地址（默认 **http://127.0.0.1:5173**），
按 Ctrl+C 一起停止。后端只响应本机。

也可以在两个终端里分别运行 `./scripts/run-local-contained.sh` 和 `cd frontend && npm run dev`。

不是 macOS？用 `.venv/bin/uvicorn workbench.api:app --host 127.0.0.1 --port 8000` 启动后端，
用 `cd frontend && npm run dev` 启动界面（未在 macOS 以外测试）。
这种方式下沙箱代码执行和线性混合模型会被拒绝，其余功能照常。

### 3. 第一个分析（在界面里）

1. **New project**：填 *Name*（项目名）和 *Location*（绝对路径），点 **Create project**。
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

v1.9.2.1 在干净工作区完成发布检查。默认数值路径的 23 项黄金值、不变量及快照检查零漂移。后端 18,996 项和前端 2,534 项测试通过，TypeScript 与 ESLint 通过。60 项跳过的测试及待完成的外部统计对照详见[发布说明](docs/releases/v1.9.2.1-release-notes.md)。

## 版本状态

| | |
|---|---|
| **已发布 v1.9.2.1**（2026-12-22） | 本阶段版让多个入口共用研究操作校验，改进 Agent 中断恢复、结果归属与可复现回放。[发布说明](docs/releases/v1.9.2.1-release-notes.md) |
| **Beta v1.9.2.2**（2027-01-01） | 预发布，不在默认分支上。修正数据精度、估计和检验；Y93、Y94 未通过。[发布说明](https://github.com/damndone/Arboris/releases/tag/v1.9.2.2) |
| **开发中** | Agent 正式对照、推断策略外部验证和更多 Rust 引擎支持。已保存的分析继续沿用原计算路径。 |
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

参与贡献先看 [CONTRIBUTING.md](CONTRIBUTING.md)（英文），完整的项目规则见 [`AGENTS.md`](AGENTS.md)。
安全问题按 [SECURITY.md](SECURITY.md) 报告。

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
