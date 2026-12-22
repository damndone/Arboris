# 2026-12-03 规则整合与新的机械检查（交给 Codex）

接在同日的存储交接（`2026-12-03-v1.9.2-storage-codex-handoff.md`）之后做。

## 改了什么

用户把散落在各处的规则整理进了仓库根目录的 `AGENTS.md`，这份是唯一的规则来源。每条规则的日期和来由记在 `docs/superpowers/decisions.md`。改动已合进 main：PR #36（`2eac18fa`，含你原先未推送的 `be5bde09`，内容原样）和 PR #37（`1e866393`，lint 只扫 git 可见文件的修复）。主仓库本地 main 已对齐 `origin/main`；`be5bde09` 原提交保存在标签 `archive/branch-tip/docs/agents-md-consolidation` 里。

新增的机械检查（都在 main 的脚本里）：

| 检查 | 触发时机 | 失败时怎么修 |
|---|---|---|
| `scripts/rules_sync.py` | gate 的存储阶段、`storage_guard.py`（包括 `--run` 启动器）、每次评测和测量的前置检查 | 当前工作区的 AGENTS.md 落后于 main，就 `git merge main`。HEAD 正好在 `v*` 或 `archive/worktree/*` 标签上的冻结基线不受此限 |
| lint `no-comments`（`scripts/source_comments.py`） | `scripts/lint_rules.py`，full gate | 删掉注释；需要解释就改名或补测试。docstring、`///`、`//!`、`/** */` 文档注释和工具指令（`# noqa`、`// @ts-expect-error`、`// SAFETY:`）允许。现有注释记在只减不增的基线 `scripts/lint_baselines/comments.json` 里，**不得调高**；删了注释后跑 `python3 scripts/lint_rules.py --tighten-comment-baseline` 把基线降下来 |
| 评测轮登记 `scripts/agent_eval/round_registry.py` | `agent_eval_run.py` 跑第一题前 | 必须带 `--reason`（自对照轮以来改了什么、能改变哪个结果）和 `--compare-round`（对照轮，第一轮写 `none`）。同一产品树、diff、题目、模式、套件、模型、回放源的重复轮要加 `--repeat-reason`。付费线路要加 `--paid-approval`，写用户当次的原话和日期。默认用 NVIDIA 免费线路 |
| 空闲机器 `scripts/perf_host.py` 的 `require_idle` | 所有性能脚本，测量前和测量中都会检查 | 可用内存 ≥ 6 GiB，压缩区 ≤ 2 GiB，swap ≤ 4 GiB，且没有其他测试或评测在跑。不达标就停，不要在忙碌的机器上测 |

新的产品和工程规则（AGENTS.md §3–§5、§9）：

- 新代码默认用 Rust，已有的 C++ 原生模块里用 C++。前端用 TypeScript；Python 只用于对接只有 Python 才有的库、HTTP 层、编排和测试。凡在性能路径上的都写成原生代码。新增做计算的 Python/TS 模块，要在 PR 里说明为什么不能写成原生。
- 界面：删掉多余的标语、说明文字和次要标签。删完看不懂，说明布局本身有问题，要重新设计，不能靠加字。
- 每次改动都要让用户体验、开发体验、AI Agent 体验三方同时变好，而且不破坏现有功能。PR 说明和发版说明里写明对三方各自的影响。
- 性能基线从 v1.9.0 改为上一个发布版本，目前是 v1.9.1。

## 你要做的

按同目录的 `2026-12-03-rules-update-codex-tasks.json` 和 `scripts/handoff_check.py` 的流程做 R1–R3，结束时贴出 `handoff_check.py check` 的输出。R4 在仓库之外，单独汇报。

- **R1**：把 main（`1e866393` 或更新）合进 `workbench-v1.9.2`，用一个 `(outside-handoff)` 提交。`agent_eval_run.py`、`perf_1m.py`、`perf_agent_turn_ab.py`、`storage_guard.py`、`gate.sh` 可能冲突：以 main 的检查为准，保留 v1.9.2 自己的功能。
- **R2**：在 v1.9.2 上让 lint 通过。v1.9.2 新增或改动的文件里，超出基线的注释要删掉（改名或补测试）；不许调高基线。
- **R3**：v1.9.2 的性能验收改用 v1.9.1 作基线。用开发线 CLI 记一条 STATE_CHANGE，写明 2026-12-03 用户的决定；`perf_evidence.py` 等脚本里写死的 v1.9.0 基线标签改成按参数传入。
- **R4（仓库之外）**：精简你自己的记忆（`~/.codex/memories`）。里面凡是 Arboris 的规则正文，都改成一行指针，指向 AGENTS.md 的对应小节或 decisions.md；只保留仓库里没有的背景和操作技巧。完成后汇报精简前后的字节数，并说明删掉了哪些规则正文。
