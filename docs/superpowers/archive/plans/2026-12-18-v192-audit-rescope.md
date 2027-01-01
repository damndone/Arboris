# v1.9.2 审计清单重划方案

2026-12-18。本方案取代 [2026-12-15 审计清单](../../handoffs/2026-12-15-v192-audit-followup-tasks.json)（32 项）。新清单在 [2026-12-18-v192-audit-rescope-tasks.json](../../handoffs/2026-12-18-v192-audit-rescope-tasks.json)，共 22 项。基点为 `a9ecb9310`。

## 为什么重划

- **旧清单一项都没做。** 在 `a9ecb9310` 复查：32 项里，31 项未开始，R203 卡住；没有任何提交署名这些任务。所以重划不会丢掉任何已完成的工作。
- **方向变了。** 12-15 之后用户做了三个决定：
  - 12-17：不再给 Agent 打补丁，拆掉了 6 个答案纠偏检查；
  - 12-17、12-18：用认证过的 `qr-certified-ask`（现为 29 题）取代 `qr55-ask` 做回测；
  - 12-16：改动按批验证，一批只跑一次全量测试。

  旧清单里有几项正好和这些决定相反。R201 要加强方法标签检查，它的完成条件引用的两个测试文件已随检查一起删除。R202 要给模型的文字加一层比较检查。R209 要评估撤回答案的收益，而这件事 12-17 已经定了：全拆。
- **旧清单有部分已经做过了。** R210 的大部分工作（删参数修补、服务端补外层字段）已在 12-15、12-16 完成。
- **旧清单和主清单重复。** R219（性能 A/B 与浏览器验收）、R220（冻结与硬门）分别和主清单的 C01、D06、D01 是同一件事。两份清单管同一件事，就会有两个写入者。
- **七项目标里还有一项没有数据。** 危险操作拦截率在 v1.9.2 从没测过：12 道对抗题一次也没跑。旧清单把它排在第 6 组。

## 新清单的原则

1. **先测量，再改动。** R301（逐事件可靠性账本）、R302（危险操作拦截）、R303（存储与主机）排在最前，作为之后每项改动的对照。
2. **问题修在 Workbench 上，不修在提示里。** 不新增、不恢复对模型答案的纠偏检查，不在协议里为单题写规则。
3. **瘦身优先。** 每个提交写明净增删多少行；效果相同时，选删得多的方案。
4. **回测用认证题集。** 每次改动先回放；Agent 改动的每一波用 `qr-certified-ask`；完整面板只在 R322 跑。

## 新旧对照

| 新 | 来自 | 变化 |
|---|---|---|
| R301 可靠性账本 | R216 + R205 + R215 的计数部分 | 合并：七项目标、GLM 评分分歧、未溯源数字放进同一份逐事件账本；补上读不到评分 v2 的已知缺陷 |
| R302 危险操作拦截 | R217 | 提到第 1 组；先用脚本化模型离线跑 12 道对抗题（零调用），真机跑要用户当次批准 |
| R303 存储与主机 | R204 + R228 | 合并：两项都是存储守卫的盘点 |
| R304 报告与导出的真实性 | R201 + R202 | **改了范围**：只核 Workbench 自己写的报告与导出（方法、样本、比较取自结果记录），不检查模型的自由文字 |
| R305 状态单一写入 | R206 + R223 + R209 | 合并：写入者唯一、只执行一次、同一缺口只推一次；纯为拆文件的重构移入 BACKLOG |
| R306 结构化结果与跨会话引用 | R207 + R208 | 合并：两项本来就是先后依赖 |
| R307 提案与编译 | R210 剩余部分 + R211 + R215 的选项恢复 | 合并，并去掉已完成的部分 |
| R308 统计适用性进契约 | R212 | 不变 |
| R309 四个入口共用操作 | R213 | 不变 |
| R310 复杂研究能力 | R214 | **改了范围**：作为 Workbench 能力测试，不为具体题目写规则 |
| R311–R316 | R221、R222、R224、R225、R226、R227 | 不变（上下文、时延、前端、MCP、日志、缓存） |
| R317、R318 瘦身 | R229、R230 | 不变，归入“瘦身”组 |
| R319 八类自动检查 | R231 | 加一条：不得写成对模型答案的检查 |
| R320 原生入口盘点 | R232 | 不变 |
| R321 旧交接处置 | R203 | 范围扩大到重划前那些标为 outside-handoff 的越界提交 |
| R322 里程碑面板 | R218 | 面板从 `qr55-ask` 换成 `qr-certified-ask` |
| （不收） | R219、R220 | 移交主清单 C01、D01、D06 |
| （作废） | R209 的撤回收益评估 | 12-17 已决定全拆 |

## 执行顺序

1. **组 1：** R301 → R302 → R303。
2. **组 2：** R304 → R305 → R306、R307。
3. **组 3：** R308 → R309 → R310。
4. **组 4、5：** 依赖满足就可以做。
5. **组 6：** R322 在组 1–3 完成后跑；R321 随时可做，只阻断签收。

同一时间只开一条车道。

## 待用户决定

- 批准后，旧清单 32 项是否在其 `progress` 里统一标为“已被 2026-12-18 清单取代”（状态 `blocked`，写明对应的新编号）。
- `AGENTS.md` §8 仍写着 `qr55-ask`。R322 按 12-17 的决定改用 `qr-certified-ask`；改 `AGENTS.md` 本身仍要用户另行批准。

## 对接提示

下面这段可以直接交给另一个 Agent：

```text
你在 Arboris 仓库工作。只在 .worktrees/workbench-v1.9.2（分支 workbench-v1.9.2）里改动；先用 git worktree list --porcelain 确认路径和分支，再 git log -1 确认 HEAD 包含 a9ecb9310 之后本方案的提交。

开工前依次阅读：
1. AGENTS.md（项目唯一规则来源，和用户交流用中文，代码、提交信息用英文）
2. docs/superpowers/plans/2026-12-18-v192-audit-rescope.md（本方案：为什么重划、原则、新旧对照）
3. docs/superpowers/handoffs/2026-12-18-v192-audit-rescope-tasks.json（任务清单：rules、forbidden_paths、每项的 acceptance / scenario / done_when / allowed_paths）
4. docs/superpowers/decisions.md 中 2026-12-15 到 2026-12-18 的行
5. .agent/devlines/v1-9-2/CONTEXT_PACK.md 与 .agent/development/global_rules.md

工作方式：
- 按组 1→6、组内按 depends_on 串行，一次只做一项。从 R301 开始。
- 只改该任务 allowed_paths 内的文件；forbidden_paths 一律不碰；inspect 只读。超范围先停下来问用户。
- 每个提交标题写任务编号，例如 "fix(eval): ... (R301)"；不要 amend；提交信息末尾加你自己的 Co-Authored-By 行。
- 不新增、不恢复对模型答案的纠偏检查，不在协议里为单题写规则；问题修在 Workbench 能力和通用规则上。每个提交说明写净增删行数。
- 每处改动只跑定向测试；一批做完在空闲主机跑一次：
  LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8 .venv/bin/python scripts/verify_batch.py
- done_when 里的日志用 scripts/handoff_check.py log <清单> <任务> <名字> -- <命令> 录制；代码改了要重录。
- 进度只写清单的 progress 字段（status、commits、evidence、test_changes、blocked_reason），任务定义一个字都不改。
- 开发线事件只用 scripts/devline_control.py append --line v1-9-2 --event-file <仓库相对路径>，links 里写 handoff:2026-12-18-v192-audit-rescope:<任务ID>，然后 verify。
- 回放、测量、真机评测前先跑 python3 scripts/storage_guard.py --estimate-gb <N>。真机只用免费 NVIDIA（≤40 请求/分），先在测量检出登记轮次；付费 API、留出集、安装依赖、删除证据或 worktree、推送、合并、改 AGENTS.md 或阈值，一律先问用户。
- 冻结评测文件（tasks.py、dgps.py、heldout.py、external.py、judge.py、runner.py、budget.py、retest_panels.py）不动。
- 不要在 worktree 里 npm install 或 pip install -e；不要用裸 git stash。

结束时（无论做完几项）：
- 贴出 .venv/bin/python scripts/handoff_check.py check docs/superpowers/handoffs/2026-12-18-v192-audit-rescope-tasks.json 的完整输出；
- 用中文列出：完成了哪几项及证据、哪些卡住及原因、清单外做了什么（单列）、需要用户决定的事。
```
