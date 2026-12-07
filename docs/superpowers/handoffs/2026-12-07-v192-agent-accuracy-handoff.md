# v1.9.2 Agent 正确率车道交接（2026-12-07）

本文件说明如何接手 `v192-agent-reads` 车道。可机械校验的任务清单是同目录的
`2026-12-07-v192-agent-accuracy-tasks.json`。完成后贴出下面这条命令的输出：
`python3 scripts/handoff_check.py check docs/superpowers/handoffs/2026-12-07-v192-agent-accuracy-tasks.json`。

开工前先读：仓库 `AGENTS.md`（规则唯一来源）、`docs/superpowers/decisions.md` 末尾 2026-12-05 至 12-07 的各行、
`.agent/devlines/v1-9-2/CONTEXT_PACK.md`。与用户对话一律用中文。

## 1. 目标（用户原话）

> 只修 agent 正确率方面的问题，想尽办法提升 agent 的能力、性能、正确率。目标是给 agent 一道复杂研究题，
> 放手让它做，agent 能在预算内独立且正确完成全部任务。arboris 本身就不是设计给手机用的，所以手机画面压根没必要管。

> 又快又准且省 token。

> 想办法把 5/9 提升到 9/9。

当前阶段的具体目标：下文“五题集”10 次运行全部“综合答对”，每次不超过 60 次请求。

## 2. 工作区与分支

| 项 | 值 |
|---|---|
| 车道 worktree | `.worktrees/v192-agent-reads`，分支 `v192-agent-reads`（仅本地，未推送） |
| 车道基点 | `7db14825`（等于 `workbench-v1.9.2` 当前 tip） |
| 车道 tip | `47498f1b`，基点之后共 12 个提交（见 §4） |
| 测量检出 | `.worktrees/v192-agent-measure`，detached，当前在 `47498f1b`。只用来跑评测轮，绝不在里面改代码 |
| 实验分支 | `exp/no-request-compaction`（`ce409d0d`）：已被 `bb262be3` 取代，不要合并 |
| 二分 worktree | `.worktrees/bisect-{9311c875,58a63bd4,d03ba6b4}`，带本地标签 `archive/worktree/bisect-*`。删除前要用户批准 |
| 依赖 | 共享主仓库 `.venv`。worktree 缺依赖时跑 `scripts/link-shared-deps.sh`。绝不 `pip install -e` 或 `npm install` |
| 数据集 | 两个 worktree 的 `local/external/{BLADE,QRData,discoverybench,replication}` 都是指向 `workbench-v1.9.2` 的符号链接；回放需要它们 |

不要碰 `workbench-v1.9.2` 里 Codex 未提交的文件：

- `.agent/devlines/v1-9-2/events.jsonl` 及 `.anchor`
- `docs/manual/user/06-stata-spss.md`
- `docs/superpowers/handoffs/2026-11-20-v1.9.2-codex-tasks.json`
- `docs/superpowers/evaluations/2026-12-03-v1.9.2-integration-research-bench.md`

## 3. 硬约束（摘自 AGENTS.md，违反即返工）

- **要先问用户的事：** push、PR、合并、打 tag、装依赖、付费 API（含 DeepSeek）、删 worktree/分支/证据、放宽任何门/阈值/权限/外发、改 `AGENTS.md` 或 `local/STORAGE_BUDGET.json`。
- **评测线路：** 只用 NVIDIA 免费线路；任务串行，每分钟不超过 40 次请求。
- **开轮前：** 每轮先跑 `storage_guard.py`；每个真机轮都要登记，用 `--exploratory-reason` 和 `--compare-round`。这里的探索轮不算进步，正式进步只看完整 panel 轮。
- **改代码的纪律：**
  - 代码里不写注释，docstring 可以。
  - 修通用规则，不修题目字面量（lint `no-evaluation-task-literals`）。
  - 不改冻结的评测文件和阈值。
  - `decisions.md` 只追加。
- **证据：** 不删证据；中断或作废的运行移到该轮的 `interrupted/`。轮评分后用 `compact_rounds.py` 压缩。
- **提交：** 提交信息结尾加 `Co-Authored-By` 行（见本车道已有提交）。

## 4. 已完成的工作（车道提交，新→旧）

| 提交 | 内容 | 测试 |
|---|---|---|
| `47498f1b` | 分位数回归能通过交付核验：①执行时把 `model_options` 冻结进 branch_spec；②结果无 `y_column` 的族从已核验的运行清单取结果变量；③`outcome_family` 增收“无主且不声明设计角色”的族（quantile_regression、anova）；④该 playbook 的敏感性比较接受同结果类型的无设计族拟合（如 OLS 均值效应） | `tests/test_v192_agent_quantile_options_verification.py`、`tests/test_agent_completion_outcome.py` |
| `dce4f481` | “请帮我完成一项…分析”“complete a … analysis”算完成请求，cs_hetero 因此能拿到数据预取和设计建议 | `tests/test_agent_focused_contract_recovery.py`、`tests/test_v192_advisor_outcome_scale.py` |
| `afb7d159` | 方法选择拒绝信息列出可附理由的拟合，并说明不需要理由时删掉 `method_choice_reasons` | `tests/test_v192_agent_method_choice_prefit.py` |
| `08c9c82e` | 设计建议器加两条规则：①结果变量恒正、右偏（偏度≥1）时，拟合前要求选尺度（log 或水平值）；②问题问“高低两端效应是否不同”时，候选加 quantile_regression。数据概况多记 `min` 和 `skewness`，只在外发策略允许 aggregate 且该列不受保护时送出 | `tests/test_v192_advisor_outcome_scale.py` |
| `61c096b4` | 按 id 运行计划步骤失败时说明原因和该发什么 | `tests/test_v192_agent_binding.py` |
| `60e71d79` | 声称完成的回复后附上交付缺口，模型看得到 | `tests/test_v192_agent_delivery_gap_history.py` |
| `1f0d1044` | 与引用提案不一致时列出差异字段和两条出路 | `tests/test_v192_agent_binding.py` |
| `2b664c61` | 报告中把计数当样本量时引用那一行 | `tests/test_v192_agent_report_count_line.py` |
| `a8270350` | 列自乘时提示改用 polynomials | `tests/test_v192_agent_self_product_hint.py` |
| `d0aae5c1` | 偏离设计建议的拟合若没有拟合前理由，在提案时就拒 | `tests/test_v192_agent_method_choice_prefit.py` |
| `d3e7c0bc`、`bb262be3` | 不再精简请求：协议与全部工具声明原样发送 | `tests/test_v192_agent_request_*.py` |

`decisions.md` 已为 12-06 的两条、12-07 的两条写了记录。

## 5. 测量方法

### 5.1 五题集

`collinear.open`、`cs_hetero.open`、`leverage.open`、`quantile.open`、`survival.open`，每题 2 次，共 10 次。
这是 v1.9.1 答对、而 v1.9.2 两轮都没答对的题。

驱动脚本在 `local/handoff/2026-12-07-v192-agent-accuracy/exp_run.sh`（车道 worktree 下，已被 git 忽略）：

```bash
.worktrees/v192-agent-reads/local/handoff/2026-12-07-v192-agent-accuracy/exp_run.sh <测量检出绝对路径> <轮名> "<原因>" <对比轮名>
```

- 每次运行用 `--max-nudges 8 --max-wall-s 1800 --nvidia-free-request-limit 60 --estimate-gb 0.3`。
- 已有 `tasks/` 的运行会跳过，所以中断后可直接续跑。
- 退出码 86 表示被预算停下。必须看 `run.log` 的 `BudgetStop:` 区分原因：
  - `request limit reached`：有效运行，记为没答对。
  - `ConnectError`：作废，移到 `interrupted/<名>.connect-error-N` 后重跑。

### 5.2 评分与“综合答对”

先评分：

```bash
PYTHONPATH=backend .venv/bin/python scripts/agent_eval_grade.py <运行目录>
```

结果写在 `grades-v2.json`。“综合答对”是我定义的口径，不是评分器的判定。三项同时为真才算答对：

- `appropriate_family_used`
- `estimate.recovered`
- `completed_marker`

被预算停下的运行，评分器显示 status `round_budget_stopped`、0 次调用，计为没答对。真实请求数看 `budget.json` 的 `requests`。

看单次运行轨迹：`python3 local/handoff/2026-12-07-v192-agent-accuracy/trace.py <运行目录>`。

### 5.3 回放（每次改动都要跑，零请求）

```bash
PYTHONPATH=backend:scripts python3 /Users/jiayuanren/项目规划/scripts/storage_guard.py --checkout "$PWD" --estimate-gb 0.3 --run .venv/bin/python scripts/agent_eval/replay_round.py ../workbench-v1.9.1/local/agent-eval/candidate-de0dfba3-qr55-20261120/qr55 <输出目录> --workers 4 --reason "<原因>" --compare-round <对比轮>
```

必须经 storage_guard 的 `--run` 启动器，并需要 `local/external` 数据集。

## 6. 结果记录（综合答对）

| 轮 | 代码树 | 结果 | 证据 |
|---|---|---|---|
| v1.9.1 对照 | v1.9.1 | 5/9 有效 | 早前二分轮 |
| 精简请求的三个二分点 | — | 28 次答对 0 次 | `.worktrees/bisect-*` |
| `exp-no-compaction-ce409d0d` | ce409d0d | 2/10 | 车道 `local/agent-eval/`，见 `findings.txt` |
| `exp-full-declarations-prefit-reason-d0aae5c1` | 混合树（测量期间车道有提交） | 6/10 | 车道 `local/agent-eval/`，见 `findings.txt` |
| `exp-lane-61c096b4` | 61c096b4 | 5/9 有效 | 测量检出 `local/agent-eval/`，见 `findings.txt` |
| `exp-lane-08c9c82e` | 08c9c82e | 3/9 有效（另 2 次连接中断作废） | 测量检出 `local/agent-eval/`，见 `findings.txt` |
| `exp-lane-47498f1b` | 47498f1b | 3/5 有效：cs_hetero、quantile、survival 各 1 次答对（cs_hetero 和 quantile 在本车道首次答对）；collinear 用满 60 次请求；leverage 估计值不对。另 5 次因 NVIDIA 连接中断作废，未重跑 | 测量检出 `local/agent-eval/exp-lane-47498f1b/`，见 `findings.txt` |

`exp-lane-47498f1b` 已跑完。作废的 5 次在 `interrupted/` 里，用同一驱动、同一轮名续跑即可补齐（已完成的会跳过）。
接下来先看两件事：leverage.2 为什么估计值不对；collinear.1 为什么用满 60 次请求。

## 7. 已定位但未解决的问题（按优先级）

1. **已批准（2026-12-07）：`47498f1b` 扩大了交付门接受的主模型范围。** 阈值没有放宽，按 AGENTS.md “门的改动先问”，用户已明确同意保留；`decisions.md` 与 devline 事件 `d79c3c6b` 记录了批准及附带约束——报告须把同结果类型的 OLS 均值效应标为不同估计量，不得写成稳健性通过。若要撤回，撤销 `backend/workbench/agent/completion_outcome.py` 和 `completion.py` 里 `same_outcome_families` 的改动并同步改回测试。
2. **P0 测量 `47498f1b` 并逐题看轨迹。** 重点看三件事：
   - cs_hetero 是否收到预取，是否选了 log(wage)（真值为对数工资回报 0.08）。
   - quantile 能否通过交付核验。
   - leverage 是否还耗在方法选择拒绝上。
3. **P1 默认路径性能。** 概况阶段新增 `min`/`skewness`：只测过 `profile_frame` 本身，100 万行 × 10 列多约 40 ms，整次运行还没做 A/B。按 AGENTS.md §9，要在空闲机器上做 v1.9.1 对 tip 的交替 A/B，跑 `perf_host.py` 和 storage_guard，用 bootstrap 95% 区间判定是否 ≤1.05。
4. **P1 交付路径上 Agent 的常见浪费**（来自轨迹，未修）：
   - `report.compose` 引用不在同一工作流的步骤：“Required report step X has no completed receipt”。
   - 引用未注册的诊断：“A diagnostic report reference is not registered diagnostic evidence”。
   - `model.rerun` 缺 `preconditions`（context_version、fingerprint、owner_resolution），反复被拒。
   - 用 `inspect_operation_artifact` 读 .html/.txt/.xlsx 报告被拒。

   都要先看拒绝信息是否给出了唯一可行的修法，修的是通用规则。
5. **P2 只存在于旧精简指南里的说明，现在不再发送**（例如“HTML reports are for reading…”）。先评估是否该并入完整协议。改协议要过回放并在 `decisions.md` 记一行。
6. **P2 评分器对被预算停下的运行显示 0 次调用**（真实数在 `budget.json`）。评分器是冻结文件，不改，只在报告中注明。

## 8. 验收标准

**A. 代码与测试**（每次提交都要满足）

- 在车道 worktree 的干净树上，以下测试全部通过：
  `PYTHONPATH=backend .venv/bin/python -m pytest -q -p no:cacheprovider tests -k "advisor or prefetch or initial_plan or profil or egress or method_choice or completion or design or request or router or quality or focused or delivery or finish or criteria or outcome or quantile or workflow or playbook or report"`
  交接时为 3490 通过、0 失败。
- `python3 scripts/lint_rules.py` 输出 `N rules, 0 violations`。
- 回放 qr55（§5.3）不比 `replay-qr55-full-declarations-20261206d` 差，并写出对比。

**B. 正确率**（探索轮口径，不算正式进步）

- 在固定测量检出上跑五题集 × 2，按 §5.2 口径给出逐题结果、每次请求数和 token。
- 阶段目标：10 次中至少 9 次综合答对，且每次请求数 ≤60。未达到时如实写未达到，不改口径。
- 每轮写 `findings.txt`：逐题结论、失败原因归类（Workbench 缺陷 / Agent 判断 / 网络），以及对应的修复提交。

**C. 正式验收**（发版前，需要用户确认后才跑）

- 冻结 runner 与 grader，跑完整 panel `qr55-ask`。里程碑再跑 `dev18-ask` 和 `dev18-auto`。
- 与 v1.9.1 同 panel 的成绩并排报告。
- 每项 scope 都要有浏览器场景：在 UI 里用中文问一道研究题，在规定秒数内看到正确结果和“分析完成”。用 Agent 自带的内置浏览器演示，并说明在哪里跑的。

**D. 流程**

- 每个修复都要有：一条回归测试或 lint 规则、`decisions.md` 一行（涉及行为或门的改动）、devline 事件（通过 `scripts/devline_control.py append --line v1-9-2 --event-file <path>`，不手改）。
- 合并回 `workbench-v1.9.2` 前，要把车道成果、测量结果和第 7 节第 1 条的批准一起交给用户确认。

## 9. 交接时的状态快照

- 车道 tip `cfad00783`（在 `47498f1b` 之后 4 个提交，见 §7 与 `decisions.md` 2026-12-07 各行），工作树干净（`local/` 已被忽略）。
- 测量检出在 `47498f1b`，`exp-lane-47498f1b` 轮已完成（5 次连接中断作废，待补跑）。
- 未推送，未合并，未打新 tag。
- 存储：测量检出 `local/` 约 0.3 GB，磁盘余量约 24 GB（2026-12-07 压缩后）。
