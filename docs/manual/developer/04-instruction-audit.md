# Arboris 指令与硬检查清单

2026-12-03 核查。范围为 Codex 用户目录、Arboris 主仓和已登记的 worktree。
历史对照覆盖 v1.9.1 开工及架构讨论、C1–C6 和 M0–M5 收尾、v1.9.2 并行开发。

## 哪个文件管什么

| 位置 | 范围与现状 |
| --- | --- |
| `~/.codex/AGENTS.md`、`~/.claude/CLAUDE.md` | 用户级文件。12 月 3 日曾写入 Arboris 存储条款，用户认定越级后撤回：前者恢复为空，后者删除。Arboris 规则只放仓库 AGENTS.md。 |
| Arboris 主仓的 [AGENTS.md](../../../AGENTS.md) | Arboris 唯一的规则来源（2026-12-03 按用户要求整合散落在记忆、发版规则、收尾仪式、ADR 中的规则；每条规则的来由见 [决定日志](../../superpowers/decisions.md)）。随 Git 版本变化；Python lint 固定其 SHA-256，未经批准改文档会报错。 |
| 已登记旧 worktree 的根 `AGENTS.md` | 每个 checkout 读到自己版本的文件。核查时 32 个 checkout 中，主仓 1 个带存储门，其余 31 个都缺脚本和阶段，分别持有 26、4、1 份三种旧版本文件。包括 v1.9.1、冻结评测、v1.9.2 各车道和一个 Claude worktree。 |
| `local/sites/arboris-website/AGENTS.md` | 本地单独网站目录的说明，范围是网站文件树。主仓受 Git 跟踪的 AGENTS.md 只有根文件。 |
| `~/.codex/plugins/cache/` 下的 Data Analytics 两份 `AGENTS.md` | 随插件和模板安装的说明，位于插件目录。 |
| [FMS 生成的开发规则](../../../.agent/development/global_rules.md) | 正式开发线汇总的仓库知识，当前记录持久化入口绕行问题。文件位于项目内，由开发线控制工具管理。 |

Codex 在用户级和项目目录层加载 `AGENTS.md`，同目录的
`AGENTS.override.md` 优先。核查时未找到用户级 override，也没有发现自定义文件名回退。
项目级规则随 Git，旧 worktree 不会自动得到 main 的脚本或文档。
[Codex 官方加载说明](https://learn.chatgpt.com/docs/agent-configuration/agents-md#how-codex-discovers-guidance)

## 历史要求与执行点

| 要求 | 落点 | 自动检查与仍需人工确认的部分 |
| --- | --- | --- |
| 每版先确认 objective、精确基线和验收范围；一个正式开发线；按交接顺序记录 blocked 和原因 | 原有 AGENTS.md；各版 objective 和交接 | [devline_control.py](../../../scripts/devline_control.py) 验证事件与范围；[handoff_check.py](../../../scripts/handoff_check.py) 校验任务进度和证据。哪些操作已授权由会话和交接确定。 |
| 错误变成最小 lint 或可重放回归；导入越界时明确给出公共接口 | 原有 Python lint 固定 AGENTS.md；本次写入项目约定 | [ESLint](../../../frontend/eslint.config.js) 禁止跨层导入并提示 `src/api.ts`、`src/apiTypes.ts`；[Python lint](../../../scripts/lint_rules.py) 覆盖后端边界、保留入口和 AGENTS.md 固定。宿主 full gate 运行二者，修改 guard 或 lint 时 quick gate 运行相应合同测试。 |
| 原始失败明细留本地，Git 仅摘要和索引；v1.9.1 C1/C2 8 MiB 和逐任务检查 | 交接规则已有；本次把证据分层写入 AGENTS.md | [C1–C6 交接](../../superpowers/archive/handoff/2026-11-18-v1.9.1-codex-handoff.md) 调用 [Git 证据预算](../../../scripts/repo_evidence_budget.py) 和 [任务清单](../../superpowers/archive/handoff/2026-11-18-v1.9.1-codex-tasks.json)。8 MiB 是 v1.9.1 特批；以后预算以当前基线和批准的例外为准。 |
| 同提交运行对照和 gate，使用 en_US.UTF-8，保留原样失败记录 | 基线/数值要求原在 AGENTS.md，locale 和完整失败明细本次补入 | [gate.sh](../../../scripts/gate.sh) 保存阶段和慢测试记录；候选、输入、构建匹配依验收脚本核对。GitHub Actions 模板由仓库忽略，现行硬检查运行于宿主 gate。 |
| 峰值 RSS、耗时和输出字节三项 ≤ 上一个发布版本（现为 v1.9.1）的 1.05 倍，按 A/B 比值的 bootstrap 95% 置信区间判定，保留失败样本；只在空闲机器上测 | AGENTS.md §9（2026-12-03 基线由 v1.9.0 改为上一个发布版本） | [perf_1m.py](../../../scripts/perf_1m.py) 独立 worker、固定输入、配对和比较；[perf_host.py](../../../scripts/perf_host.py) 在测量前和测量中拒绝忙碌的机器（其他测试、可用内存 < 6 GiB、压缩区 > 2 GiB、swap > 4 GiB）。 |
| 磁盘预检、10 GB 物理预算、5 GB 预留、一个代表档、禁止打包注册输入、克隆与无损压缩、禁止自行删证据 | 原有 AGENTS.md，12 月 3 日补存储门；本次补受保护入口 | [storage_guard.py](../../../scripts/storage_guard.py) 在启动前校验预算、剩余空间和证据结构，并在受保护命令退出后复核。预算估算和跨轮必要性仍由操作者说明。 |
| 手动本地图形界面不依赖模型；同一操作、审批和可见谱系 | 历史 objective 和产品设计已有，本次写入 AGENTS.md | [v1.9.1 objective](../../superpowers/objectives/2026-10-17-v1.9.1-objective.md) 定义产品验收；操作合同和浏览器场景按功能验证。完整 GUI 能力覆盖仍需场景评测。 |
| 仅批准范围内真调，NVIDIA 免费核验、零付费 DeepSeek，未知用量暂停，留出集单独授权 | v1.9.1 会话和准入规则已有，本次写入项目约定 | [M5 开发准入](../../../scripts/agent_eval/m5_dev_admission.py)、[用量保护](../../../scripts/agent_eval/budget.py)、[留出准入](../../../scripts/agent_eval/heldout_admission.py) 分别约束指定入口。一般应用设置仍可由用户选择模型；授权范围决定评测入口。 |
| 每轮评测先说明理由和对照轮；同样的轮重复跑要说明理由；付费轮记录用户原话 | AGENTS.md §8（2026-12-03） | [round_registry.py](../../../scripts/agent_eval/round_registry.py) 由 `agent_eval_run.py` 在第一题前调用，登记到 `local/agent-eval/ROUND_REGISTRY.jsonl`。 |
| 代码里不写注释，需要解释就改名或补测试 | AGENTS.md §5（2026-12-03） | Python lint `no-comments`：现有注释记入只减不增的基线 `scripts/lint_baselines/comments.json`，新增注释报错。docstring、文档注释和工具指令不算注释。 |
| v1.9.1 正确率按 54 个可核对估计位置，另报 63 个交付覆盖；两款免费 NVIDIA 模型独立盲评，分歧另裁定 | v1.9.1 会话中的明确答复，本次落档为该版本验收决定 | 此次盘点未验证这两项已有统一的自动执行入口。冻结评分、盲评和该版本结果保持原样。 |
| 只使用内置浏览器；未经授权少动发布、依赖和历史证据 | 会话里的执行约束，本次写入 AGENTS.md | 项目 Git/代码 lint 无法识别 Codex 用了哪个浏览器，也无法识别会话授权。 |
| 小问题小回归，离线复现优先；恢复、录带分歧、确定性上下文、未判定资源窗、跨车道阻塞 | 三层评测已写入 [v1.9.1 发布规则](../../superpowers/plans/2026-11-20-v1.9.1-release-rules.md)；五项改进在 v1.9.2 获批 | 已有录带回放、用量账本、资源配对及交接工具。v1.9.2 的自动续跑、故障演练、每题往返指标和协调等待指标仍以该开发线的验收为准。此次没有把它们算作 main 的统一门。 |
| 不给单题打补丁；只读看字段证据，拟合看来源、规格、回执；证据齐直接交付，缺了自行补；单图编辑限于请求范围 | v1.9.2 的目标和回归验收。本次将通用性约定补入 AGENTS.md | 字段/规格/回执可由结果验证器判；效果靠跨案例、真实录带和反例验收。首计划 ≤2 次、50 组预检和单题最多 8 笔分别属于指定版本或运行。 |

## 旧 worktree 怎样走同一道存储门

在目标 checkout 的根目录使用 main 的脚本。下面是命令格式，`N` 是
已说明的正数 GB 预估，`COMMAND` 是原来要执行的命令。

```sh
python3 "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/storage_guard.py" \
  --checkout "$PWD" --estimate-gb N --run COMMAND ARGUMENTS
```

检查与启动在同一个命令中。失败时子进程不启动；成功时子进程从目标
worktree 根目录运行，退出后再核对保存的结果。旧 worktree 直接运行历史
`gate.sh` 或 Python 脚本仍可绕过。主分支的提交没有修改旧代码或主机权限，
因此保护取决于经过受保护入口。10 GB 是启动和退出时的预算检查；它
依据分配块与 APFS 克隆信息估计用量，运行期间没有文件系统配额拦截写入。

启动器和所有评测、测量前置检查还会核对规则：目标 checkout 的 AGENTS.md 落后于 main 时直接拒绝，提示先合并 main（HEAD 正好在 `v*` 或 `archive/worktree/*` 标签上的冻结基线除外，见 [rules_sync.py](../../../scripts/rules_sync.py)）。

旧分支接入最新版 gate 和运行器后，可从本 checkout 使用同样的硬检查。
其他历史脚本仍使用上面的启动器。发现超预算时，先无损压缩、克隆和
校验归档，保留证据。

## 主仓库文件夹改名或搬动以后

脚本和命令都向 Git 询问主仓库在哪，依赖链接是相对路径，所以不用改代码。
Git 的 worktree 登记和共享环境里仍有绝对路径，在新位置的主仓库根目录
依次运行：

```sh
git worktree repair .worktrees/*
git worktree list --porcelain
.venv/bin/python scripts/install_dev_env.py
.venv/bin/python scripts/build_native.py --check
```

第一条修好登记，第二条里不应出现 `prunable`。第三条只重装 Workbench 自己并
运行 [check_dev_env.py](../../../scripts/check_dev_env.py)。第四条报告需要重建的
原生组件。不在 `.worktrees/` 下的 worktree，把它的路径也交给第一条。单独
移动某个 worktree 用 `git worktree move`，然后重新运行
[link-shared-deps.sh](../../../scripts/link-shared-deps.sh)。
归档、冻结证据和旧交接里的路径是当时的记录，不改。
