# v1.9.2 主线：交给 Codex（2026-12-28）

接手的是 v1.9.2 主线。Rust 迁移线是另一项工作，有自己的工作树、文档和清单，本线对它只读。

- 任务清单：[2026-12-28-v192-main-codex-tasks.json](2026-12-28-v192-main-codex-tasks.json)，Y49–Y55，共 7 项，按顺序做。
- 工作树和分支：`.worktrees/workbench-v1.9.2`，`workbench-v1.9.2-r2`。同一时间只能有一个写入者。
- 开发线：`v1-9-2`，不新建。
- 规则以仓库根目录的 `AGENTS.md` 为准。本文只写它没有写的内容。

## 1. 现在到哪一步

**版本。** 已发布的最新版本是 v1.9.2.1。v1.9.2 还在开发，没有推送，没有 PR，没有发布。本分支包含 `origin/main` 的全部提交。

**已完成并核对过的。** OLS 默认用 HC3；Parquet 和 SQLite 导入；列类型规则第 2 版；大整数和 CSV 精确读入；Sun–Abraham 识别；有序、计数和离散选择模型的标准误与拒绝规则；抽样自助法；算不出的估计一律拒绝并点名；失败、中断、停止的分析在页面上说明原因。Rust 的前两批已合入，但默认计算没有切换。每项的数字和证据见 `docs/superpowers/evaluations/` 里 2026-12-25 到 2026-12-28 的报告。

**最近一次全套（产品提交 `ad7a268ef`）。** 后端 21,587 项通过，60 项跳过，2 项预期失败，0 项不过。前端 2,776 项通过。`tsc`、ESLint、API 类型、34 条 lint 和离线回放都通过。之后只改了文档和 `evaluations/v1.9.2/main-line/` 里的脚本。

**没有做或没有证据的。**

| 事项 | 现状 |
|---|---|
| S02 性能测量和完整 gate | 用户决定搁置。主机检查没有通过：内存压缩占 4.9 GiB，上限 2 GiB |
| 真实模型 | 45 次提问全部答对，只对 `a4af257f4` 成立，之后的代码没有问过。已用 561 次请求，上限 627 次 |
| 抽样设计 | Logit、Probit、泊松会忽略它，没有修（Y50、Y51） |
| 有序模型的似然比检验 | 本分支引入的错误，没有修（Y49） |
| “停止分析”的页面 | 只有自动测试，没有在浏览器里实际停过一次 |
| 发版说明 | 没有草稿（Y55） |

## 2. 先读这些

1. `AGENTS.md`，全文。
2. 本文和任务清单。
3. [开放问题](../followups/BACKLOG.md) 的第一张表。它是唯一的待办清单。
4. [用户的决定](../decisions.md) 从 2026-12-24 起的部分。
5. 与任务有关的报告：[抽样设计被忽略的复现](../evaluations/2026-12-28-v192-run-outcome-and-csv.md)、[有序和计数模型](../evaluations/2026-12-28-v192-reading-and-estimates.md)、[算不出就拒绝](../evaluations/2026-12-28-v192-undefined-estimates.md)、[抽样重复权重](../evaluations/2026-12-28-v192-count-and-replicate-errors.md)、[计算口径的决定](../evaluations/2026-12-28-v192-rust-connection-decisions.md)。

## 3. 日常命令

都在工作树根目录运行。

| 做什么 | 命令 |
|---|---|
| 开工检查：规则是否落后 | `python3 scripts/rules_sync.py` |
| 磁盘检查 | `python3 scripts/storage_guard.py --estimate-gb 0.5` |
| 复现已知缺陷（约半分钟，现在列出 13 处） | `PYTHONPATH=backend .venv/bin/python -B evaluations/v1.9.2/main-line/known_defects.py` |
| 定向测试 | `PYTHONPATH=backend:scripts:tests:. .venv/bin/python -B -m pytest -q -p no:cacheprovider tests/某个文件.py` |
| 规则检查 | `python3 scripts/lint_rules.py` |
| 界面预览（不连模型） | `.venv/bin/python evaluations/v1.9.2/main-line/main_line.py preview 某个名字` |
| 全套，每批一次（约 15 分钟） | `.venv/bin/python evaluations/v1.9.2/main-line/main_line.py full docs/superpowers/handoffs/2026-12-28-v192-main-codex-tasks.json Y49 Y50 Y51 Y52 Y53 Y54` |
| 最近一次全套的合计 | `.venv/bin/python evaluations/v1.9.2/main-line/main_line.py totals` |
| 开发线检查 | `.venv/bin/python scripts/devline_control.py verify --line v1-9-2` |

Rust 线报告的 5 个产品缺陷由另一个脚本复现，2026-12-28 已在主线上核实，5 个都还在：

```bash
PYTHONPATH=backend .venv/bin/python -B ../v192-rust-migration/evaluations/v1.9.2/native-kernels/product_defects.py
```

## 4. 每一项怎么做

1. 读任务的 `goal`、`acceptance`、`allowed_paths`。先写能复现缺陷的测试，看它失败。
2. 按性质修根本原因。先找现有的规则和函数，不另写一套。
3. 与 R 和 Stata 18 对照。两者都在本机。差异先查原因，不放宽容差。
4. 检查测试漏了什么，再故意刁难：空表、常数列、共线、分离、缺失、重名、文字数字、离零很远、量级悬殊。
5. 证明不该变的没有变：旧分析重跑逐位相同，没有出错的新分析数字相同。
6. 在 `progress` 里登记，再提交。标题带编号，用你自己的署名：

```bash
git add <files> && .venv/bin/python scripts/handoff_check.py commit docs/superpowers/handoffs/2026-12-28-v192-main-codex-tasks.json -m "Save the ordered model's own likelihood (Y49)"
```

7. 全部代码提交后跑一次全套，再写 `docs/superpowers/evaluations/2026-12-28-v192-main-codex-round.md`，更新 BACKLOG、decisions 和开发线记录，最后检查：

```bash
.venv/bin/python scripts/handoff_check.py check docs/superpowers/handoffs/2026-12-28-v192-main-codex-tasks.json
```

`progress` 的写法：

```json
"Y49": {
  "status": "done",
  "commits": ["<sha>"],
  "notes": "what changed, with numbers",
  "test_changes": [{"path": "tests/test_x.py", "reason": "why an existing line changed"}]
}
```

任务定义不能改，只能改 `progress`。清单里没有的新缺陷写进 BACKLOG。严重的先报告用户。

## 5. 不能做的

- 不推送，不开 PR，不合并，不打标签，不发版，不改写历史，不新建工作树、分支或版本。
- 不改 Rust 线、`arboris-learning*`、本机 main 和其他工作树。不自行合并 Rust 分支。
- 不装依赖，不用付费接口，不发真实模型请求。剩下的 66 次请求也要用户再次同意。
- 不放宽测试、容差、评分、权限、外发、审批、主机检查和 lint 基线；不删、不跳过测试。
- 不改 `AGENTS.md`、存储预算、冻结的评测文件、旧清单的任务定义，以及 `local/test-evidence/`、`local/agent-eval/`、`local/handoff/` 里已有的证据。
- 不为某道题、某个数据、某个模型名字写特例。
- 不删分支、工作树、历史记录和证据。空间不够时先报告。
- 不宣称没有证据的内容，尤其是速度和 Agent 整体能力。

## 6. 容易踩的坑

- **新旧口径。** 会改变数字的修正只用于新分析，并带版本标记。做法见 `backend/workbench/column_types.py` 的 `version_in_force()` 和 `contracts/model/result_versions.py`。
- **Probit。** 两种模型的契约都写 `binomial`，抽样引擎因此按 Logit 计算。先修这一处，再接入。
- **接入后的下游。** `_apply_survey_design_variance` 只改系数、标准误和区间。优势比、边际效应、拟合值、似然、检验、图和导出脚本要逐个查。
- **Agent 规则文字有哈希锁定。** 改动需要用户同意，也需要重新做真实测试。
- **全套要求工作区干净。** 日志按提交记录，之后再改代码，日志就过期。跑全套时不要改 `backend`、`scripts`、`tests`。
- **报告路径。** 结果报告必须在 `evidence_only_paths` 里，否则写报告会让日志过期。本清单已列入。
- **Python 环境。** 没有 `python`，用 `.venv/bin/python` 或 `python3`。没有 `pytest-xdist` 和 `timeout`。绝不 `pip install -e`。
- **`PYTHONPATH`。** 运行 `handoff_check.py` 和 `devline_control.py` 前不要设置它。
- **`/runs` 的测试。** `TestClient` 要用 `base_url="http://127.0.0.1"`，项目放在用户目录下，一次只跑一个分析。
- **提交钩子。** 共享的提交钩子会去掉一部分 AI 署名行。不要改钩子。
- **Stata 日志。** 开头有许可证信息，只留在 `local/`，不打印，不提交。
- **预览。** 占用 8072 和 5273 端口。用完就停：前台按 Ctrl-C，后台对 `main_line.py preview` 的进程发 `kill`，两个服务会一起退出。
- **旧分支。** `workbench-v1.9.2` 保留不动。它的历史里有本机路径，将来只能推送 `-r2`。
- **机器负载。** Rust 线可能同时在跑。全套开始前确认另一条线没有跑重任务。

## 7. 等用户决定的

清单以外的事项都不要自行开始。

| 事项 | 建议 |
|---|---|
| 合并 Rust 新一批、切换默认计算 | Rust 线的适配层齐了再决定 |
| S02 和完整 gate | 发版前必须补。需要空闲的机器 |
| 用真实模型复验最新代码 | 本轮修完再问一次，避免重复花费 |
| 推送和发版 | 本轮、S02、gate 和复验完成后再谈 |
| 中文列名（R-NATIVE-HEADERS）、批准计划后的下一步（R-PLAN-APPROVED）、数字标注出处（R-NUMBER-SOURCES） | 都会改变默认行为，先给用户看方案 |
| dCDH 提醒、Honest-DiD 时间缺口、DID 声明的因果量 | 先定口径 |
| 自进化线（E324 仍阻塞）和 U401 | 不在本轮 |
