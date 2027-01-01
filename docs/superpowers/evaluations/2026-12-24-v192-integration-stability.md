# v1.9.2 合并后稳定性验收

2026-12-24。工作树 `workbench-v1.9.2`，起点 `0aa4f4f27`，首轮验收提交 `ea0da9d8d`，
最终复测提交 `10ab04712`。任务清单是
`docs/superpowers/handoffs/2026-12-24-v192-integration-stability-tasks.json`。

**结论：暂不建议发版。** I501 至 I510 已完成。I511 缺 S02 的耗时与内存、完整 gate：主机守卫拒绝，两项都没有运行。
修复后的 Agent 行为没有用真实模型复测，只有离线证据。

## 任务状态

| 任务 | 状态 | 提交 | 根因 |
| --- | --- | --- | --- |
| I501 操作状态 | 完成 | `66edd5a00` | 回合收尾只看模型的文字，不看工具回执 |
| I502 研究对象身份 | 完成 | `7e01bd765` `f68eb03db` `80abac007` | 工具按哈希的外形猜对象，同一节点有三种写法 |
| I503 派生统计量 | 完成 | `134447996` | 证据只有已发布的数字，没有两模型之差的来源 |
| I504 脚本导出 | 完成 | `7e01bd765` | 只导入数据的运行把身份写在运行编号里，导出却按表单哈希核对 |
| I505 步骤与结果 | 完成 | `d8fcc9859` `88a25df0a` | 一个状态同时表示“步骤跑完”和“得到估计” |
| I506 报告方法 | 完成 | `01fc3203c` | 各报告出口各自拼方法说明 |
| I507 同名模型 | 完成 | `ebac108b9` | 图卡取第一次运行，Agent 取最新一次 |
| I508 手动流程 | 完成 | `88a25df0a` `5e808d776` `ea0da9d8d` | 见下文 |
| I509 解耦与去重 | 完成 | 名称含 I509 的七个提交 | 见下文 |
| I510 旧清单 | 完成 | 本文 | 检查器把合并历史算作越界 |
| I511 工程验收 | **未完成** | — | 主机压缩内存与交换超限 |

## 前后对照

分母都写在表里。I503 的题库是合成的，不代表线上比例。

| 项目 | 修复前 | 修复后 | 复现 |
| --- | --- | --- | --- |
| I501 被拒的计划仍称已保存 | 44 项中 13 项失败 | 44 项通过 | `tests/test_operation_receipt_status.py` |
| I502 用哈希、编号或名称指定对象 | 15 项中 11 项失败 | 19 项通过 | `tests/test_research_target_identity.py` |
| I502 场景回放 | 3 次调用被拒，1 次人工提示 | 0 次，0 次 | 同上，脚本化模型 |
| I503 正确说法被误报 | 643 / 661 | 6 / 661 | `tests/test_derived_statistic_grounding.py` |
| I503 错误说法被检出 | 2,824 / 2,879 | 2,876 / 2,879 | 同上 |
| I503 历史回答的判定变化 | — | 0 / 1,448 | 同上 |
| I503 每条核对的中位耗时 | 0.31 ms | 0.53 ms | 同上 |
| I504 筛选后模型的脚本导出 | 21 项失败、3 项出错 | 36 项通过 | `tests/test_script_export_source_identity.py` |
| I505 结果状态 | 无此字段 | 30 项通过 | `tests/test_calculation_outcome.py` |

I503 仍有 6 条误报、3 条漏报。3,540 条中有 45 条无法判定，按原检查处理。没有改写任何正确回答，也没有放宽容差。

## 接口变化

全部是新增字段，旧客户端可以忽略：

- `ManualStepStatus.calculation`、`ManualOperationResponse.calculation`、`PostEstimationResult.calculation`、
  `OperationRecordView.calculation`。
- 回合回复新增 `undone_operations`，状态含 `not_computed`。`tool_execution_end` 对未完成的操作返回 `ok=false` 和状态。
- `method_facts` 新增 `always_treated_excluded`。
- `OperationCatalog.model_columns`（可缺省）。
- 手动预览被拒时，`error.message` 原文不变。能对应到某一步时，`error.details.reader_message` 给出步骤位置与公开名称。

界面上顶部的 “Compare” 改名为 “Plans”，它打开的是分析计划。`engine/capabilities.py` 新增 `model_label`，
只读取已有名称。`research_contracts.py` 新增异常 `NoEstimableResult`。

## 手动流程（I508）

环境：关闭 Agent（响应头 `x-workbench-agent: disabled`），本机已装的 Chrome，浏览器语言设为中文，用来检查英文提示。
1440×940 与 390×844，各用浅色和深色。手机尺寸是窄视口模拟。

一次连续操作共 27 步：空项目、导入、看缺失、筛选、漏填必填项、预览后取消、确认一次、查看模型各页与诊断、
第二个模型、一次不成立的 Logit、并排对照、导出表格与数据、保存报告、关闭后重开。

| 检查 | 结果 |
| --- | --- |
| 四种布局走完全程 | 4 / 4，每种 27 步 |
| 漏填必填项 | 不发请求，提示为英文 |
| 预览、取消 | 不产生运行 |
| 确认 | 每个模型只执行一次 |
| 筛选后导出的 284 行 | 与源 CSV 逐格一致 |
| 导出工作簿的系数与标准误 | 与 NumPy 独立重算一致（相对误差 1e-9），4 / 4 |
| 对照表 12 个数 | 与重算的四位有效数字一致 |
| 重开后的首页事实 | 与关闭前一致 |
| 逐个按控件 | 每种布局 131 个。报告页只按前 60 个，其余是同类的来源链接 |
| 页面横向溢出、控件被切 | 0 |
| 意外的控制台或网络错误 | 0。唯一的 422 是那次不成立的 Logit |

逐个按时跳过了打开系统窗口的 Browse，以及 Confirm、Delete、Save、Validate and run。其中 Confirm 与 Save 在流程中按过。

本轮用这套脚本新查出并修复五处：必填提示随系统语言显示；拒绝提示露出内部编号；关闭 Agent 后仍请求 Agent 接口（404）；
结果表里导出面板与检验表共用一个键；手机上按钮文字被挤成三行。

复现（`PW` 指向任一 playwright-core 目录）：

```bash
PW=<playwright-core> local/test-evidence/i508-browser/run_all.sh
```

截图在 `local/test-evidence/i508-browser/runs/<布局>/`，更早的在 `local/test-evidence/i507-i508-ui/shots/`。
后者中 “Pending rerun” 项目是种入的数据，只用来看布局。

## Workbench 与 Agent 的边界（I509）

产品层（services、repository、contracts、lineage、engine）运行时不导入 Agent。`app.py` 只在启用时载入 Agent 路由。
关闭 Agent 后上面的全流程可走完。

已合并的重复判断：

| 判断 | 合并前 | 合并后的唯一来源 | 使用方 |
| --- | --- | --- | --- |
| 工具回执的状态 | 收尾提示、保存的回复、事件各判一次 | `agent/operation_states.py` | 三者 |
| 节点编号、谱系键、哈希 | 按哈希外形分别猜测 | 运行的节点索引查找 | 上下文工具、计划来源 |
| 上传表的工作表与方向 | 数据步骤、代码、模型各读各的 | 运行记录 | 三者与脚本导出 |
| 结果是否算出 | 结果卡、回执、表格、报告、完成检查各判一次 | `services/calculation_outcome.py` | 五者 |
| 报告里的方法事实 | 草稿、HTML、PDF、系数表、AI 视图、对照表各拼一次 | 一份拟合记录 | 六者 |
| 节点属于哪次运行、短名 | 图卡与 Agent 规则不同 | `lineage/runRail/runFormat.ts` | 图、标签、审批、对话、表格 |
| 模型公开名称 | 图、步骤、数据、导出、报告各写 | `engine/capabilities.py::model_label` | 五者 |

看过但保留：

- `agent/planner_evaluation.py` 的取值匹配比正式校验宽。它属于评测，改动会动到评分。
- `agent/workflow_runtime*.py` 是转接文件，已保存的提案里有这些字符串编号。
- `agent/proposal_text.py` 与 `data_operation_catalog.py` 各有一个四行的列名函数。合并要跨包引用私有函数，不划算。
- `agent/argument_repair.py` 只在正式校验之前修参数，不是第二套校验。

底层计算没有改动，留给 Rust 专项。

## 旧清单（I510）

两份旧清单照原样检查，仍不通过，原始输出在 I510 的两份日志里。分类如下：

| 类别 | S 清单 | U 清单 |
| --- | --- | --- |
| 产品缺陷 | 0 | 0 |
| 失败的测试 | 0 | 0 |
| 未完成任务 | 1（S02 性能） | 1（U401） |
| 合并进来的历史 | 80 | 284 |
| 本轮稳定性提交 | 12 | 12 |
| 过期证据 | 2（S17 的两份日志） | 0 |

合并进来的历史按各自清单都合规，换到另一份清单就算越界。没有改检查器、旧清单或历史。
U401 的 Diagnostics 与并排对照已由 I508 覆盖，但它自己的清单仍为 open，由你决定是否关闭。

## 工程检查

全部在干净的 `10ab04712` 上运行。原始日志在 `local/handoff/2026-12-24-v192-integration-stability/`。

| 检查 | 结果 |
| --- | --- |
| 后端全量，4 分片 | 19,520 通过，60 跳过，2 个预期失败，0 失败，627 秒 |
| 29 题离线回放 | 新增拒绝、接受、移动均为 0 |
| 前端全量 | 292 个文件，2,702 通过，0 失败 |
| golden、invariant、snapshot、SA、Honest DID | 37 通过，零漂移 |
| 已保存的 v1 分析重跑 | 逐字节一致 |
| 四种布局的浏览器流程 | 4 / 4 |
| tsc、ESLint、lint 34 条、API 类型、原生构建身份、手册、证据预算、规则同步、devline | 通过 |
| 主机检查 | 拒绝 |

首轮之后接入了两项已批准的统计修正，见
[稳健标准误新口径](2026-12-24-v192-covariance-policy.md)和
[因果方向方法版本 2](2026-12-24-v192-causal-direction-version.md)。上表全部在 `10ab04712` 上重录。

跳过的 60 项由测试自身声明：38 项要先构建隔离候选，10 项要登记过的一百万行输入，5 项要未安装的 imblearn，其余是单独的专项检查。

## 未运行

- S02 的耗时与峰值内存、完整 gate：`scripts/perf_host.py` 拒绝，compressor 8.5 GiB > 2 GiB。可用内存和交换区已达标。
  没有调整门槛，也没有关闭你的程序。
- 真实模型：未获授权，0 次请求。I501 至 I503 的线上效果未知。
- 留存评测集：未打开。

## 需要知道的事

- **I504 之前的旧结果**：对 Excel 选了非第一张工作表的分析，数据步骤和模型当时读的是第一张。已保存的结果不会自动改变，
  需要重跑。修复前中断的这类流程，恢复时会被拒绝。
- 我有一次没有隔离测试脚本，向 `~/.workbench/egress_audit.jsonl` 追加了一行被拒请求（主机名 testserver），并触发一次启动检查。
  没有改动任何对话文件。
- `5e808d776` 的正式批次失败 1 项：没有对应步骤的拒绝也带上了 `reader_message`，内容与原文相同。`ea0da9d8d` 改了产品，
  旧断言未动，之后所有正式日志在新提交上重录。失败日志保留为 `I511/batch-failed-5e808d776.log`。
- `ea0da9d8d` 的第一次批次失败 1 项：运行中合上了盖子，电脑反复睡眠约 85 分钟，一个有效期 300 秒的审批很可能在睡眠中过期。
  系统记录里那次睡眠是 907 秒，把时钟推进同样长度得到相同的 403。没有改审批规则，在同一提交上重跑。日志保留为
  `I511/batch-interrupted-by-sleep-ea0da9d8d.log`。
- 最终复测的第一次浏览器流程中断：各步骤都已完成，但测试脚本的 `browser.close()` 在 Chrome 退出后没有返回。给关闭动作加了
  10 秒上限，检查内容未改，整套重跑通过。日志保留为 `I508/browser-interrupted-chrome-close-10ab04712.log`。
- I506 的一次批次因为运行中提交而作废，已在后续提交重跑。
- `test_two_processes_preserve_single_reservation_and_global_start_gap` 在高负载下失败过一次，单独运行 15 / 15 通过。代码未改。

## 留下的问题

2026-12-25：除默认标准误一条外，下列各条已修复，见[遗留缺陷的修复](2026-12-25-v192-acceptance-leftovers.md)。
上文的工程检查记录在 `10ab04712`，修复后的检查记录在该文。S02 与完整 gate 由用户决定搁置。

- 报告草稿列出几十行两两 Cohen's d，用的是未校正 p 值。Tables 显示的是校正后的。
- 审批在开始执行前过期时，手动操作提示“需要项目权限”，没有说是过期。
- 导出的工作簿没有 R²。
- New analysis 默认稳健标准误，Add step 默认普通标准误。
- 导入后拟合模型，直接点 Tables 或 Report 仍停在导入那次运行，要从首页或版本选择器切换。
- 个别文字仍是内部用语：“source · dataset_stage”“Creates immutable analysis artifacts”，VIF 结果的原始键名。
- 演示脚本停止后约半分钟内用同一端口重启会报端口占用。

## 分类统计

产品代码（不含测试与生成文件）改 118 个文件，增 2,003 行，减 420 行。`native/`、`econometrics/`、`estimation_engine/`、
`estimation_v2/` 没有改动。`local/` 占用 4.8 GB，预算 10 GB。
