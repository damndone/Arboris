# Arboris v1.9.2 统一研究操作契约 Implementation Plan

> **For agentic workers**  Follow executing-plans in the existing integration worktree. Use the linked ledger to track the checkboxes. One writer owns each path.

**Goal**  让使用者明确研究对象、变量、方法和范围，让 Workbench 验证、编译、执行并交付可重读的证据。先在一个真实设计上贯通内置 Agent、手动界面与 MCP。

**Architecture**  沿用 Design → compile_intent → 现有工作流和批准机制。设计目录负责发现与类型，输入校验归统计方法所有，执行产物决定可报告的结论。MCP 通过现有本地预览和同连接状态查询接入，内置 Agent 在进程内调用。各入口遵守原有权限。

**Tech Stack**  Python 编排、JSON Schema、原有 NumPy / Rust 统计与列检查、React 通用表单、本地 stdio。[工作账本](../../handoffs/2026-12-12-v192-research-contract-tasks.json) 固定文件边界，进度只改 progress。[实测记录](../../evaluations/2026-12-12-v192-research-contract.md) 记下实际提交和未过门槛。

---

## 取舍和停损条件

基线 4ce5da06，车道 codex/v192-agent-files。上次完整候选 8798261a 的 45/55 对照 v1.9.1 的 39/55，未探索共同子集均 21/25。中断轮不作趋势证据。保留用户此前的完整声明、首次结果、确认、方法拒绝、来源校验和数据分享规则。冻结题、评分器、计费逻辑和留出集不动。不得依靠题号、固定列名、关键词猜设计、改精度、自动换方法或撤回草稿。

- 本批只增加一个从已发布操作编译出的设计。禁止继续铺目录直至能区分适用、实际发送、主动选用、绑定、确认、执行和证据交付。按每个入口独立计数。同一问题的多个重试不能算多个采用案例。
- 先验证真正送达模型的对象，再看提示词。保留无关任务可选的其他方法，不按问题文字偷偷裁剪工具。对比首请求尺寸、命中与未命中 token、每题往返和拒绝，声明变大必须如实记账。
- 每个类别只跑有判别力的检查。失败定位到最小用例再修，原日志 0600，记录失败原因。无新证据或无独立调用方时停止扩展。只有一条执行线，不重启后台定时开发。
- 先用 `python3 scripts/storage_guard.py --estimate-gb 0.12`，回放登记后单进程、按任务关闭和共享，终态重查。流式读录制，按列绑定，不物化全行对象，不跨请求存输入、结果、校验器或数据帧。内存、swap 和磁盘分开报告。禁止自动退役原件或放宽预算。
- 仅在空闲主机上按原有交替 A/B 和固定输入判断时间、RSS、目录 1.05×。同一产品树上的完整免费面板才用于 Agent 比较。既有未知用量未恢复时不发新调用。每轮保持冻结评分与交付标记分开。不因单个数字漂亮跳过任何门槛。

## 本批可执行任务

先设 `export PYTHONPATH=backend:scripts`。下列 pytest 均用 `.venv/bin/python -B -m pytest -q -p no:cacheprovider --tb=short`。每项提交前对照声明、失败路径与资源开销复核，再 `git diff --check`，按账本限定文件提交并附任务编号。

### W1 计量与内存

- [ ] 用 `tests/test_provider_cache_usage.py` 覆盖普通和 gzip 录制、两种缓存字段、缺失或冲突、限流与中断，检查未知不算零。先确认旧脚本缺少独立统计。
- [ ] 在 `scripts/agent_eval/prefix_stability.py` 逐行读 provider_tape，分开记录首个成功请求与全部成功请求，区分全部尝试和最终任务。冻结评分器只读。把整文件读录制的回归约束放入 `scripts/lint_rules.py` 和 `tests/test_lint_rules.py`。只重算保留的公开录制。
- [ ] 验证 `tests/test_provider_cache_usage.py tests/test_lint_rules.py -k 'provider or stream'`。55 条最终录制各自首条成功请求须与已核对的缓存合计一致。

### W2 收缩重复校验

- [ ] `tests/test_agent_tool_schema_cache.py` 通过真实 ToolRegistry.execute 统计合规、原样拒绝、单值包装、包装仍违规四种调用。原样拒绝不得反复扫描同一份输入。
- [ ] `backend/workbench/agent/tools.py` 将当次完整失败交给 `argument_repair.py`。只在生成修改时复制参数，修订后仍全量校验，保留独立入口和歧义拒绝，建议不自动执行。
- [ ] 跑 `tests/test_agent_tool_schema_cache.py tests/test_v192_agent_argument_repair.py tests/test_v192_agent_refusal_forms.py`。

### W3 执行证据与权限

- [ ] `tests/test_inference_receipts.py` 和 `tests/test_research_egress.py` 覆盖影响函数、有效重抽样次数与申请次数不同、旧或矛盾字段、受保护列与未授权结果。先查不具备证明力的回执。
- [ ] 在 `backend/workbench/contracts/treatment_effects.py` 按已执行的 method、se_method 解释推断；结果通过 `agent/context_tools_support/summaries_public.py` 发布。旧记录不改写，既有数值公式不变。检查 `egress.py` 与 `agent/request_projection.py`，仅在已授权的回执上保留真实方法与引用。
- [ ] 核对原结果、权限拒绝和历史摘要。禁止把提案参数推断成已执行事实或借摘要绕过脱敏。

### W4 贯通一条完整研究路径

- [ ] `tests/test_research_treatment.py` 以独立合成列名绑定 `{"design":"treatment_effect","treatment":"arm","outcome":"score","covariates":["age"],"estimand":"ATT","method":"aipw"}`，核对本地 stdio 预览、HTTP 确认与 Agent 产物。验证错误绑定、无变异、有效样本不足和产物错配。
- [ ] `backend/workbench/research_intents.py` 用现有 Design 声明绑定与假设。复用 `engine/packs/treatment_effects/__init__.py` 的样本规则、P7 运行与 `agent/completion_fit_receipt.py` 的已登记产物核验。仅按必要性更新账本内适配器和现有通用表单。真实结果携带估计量、实际推断、样本范围和引用。缺少角色或方法时不猜。
- [ ] 跑 `tests/test_research_treatment.py tests/test_research_intents.py tests/test_mcp_research.py`，检查两入口步骤相同、执行前无结果、拒绝越权、手动可用。

### W5 声明投影和采用

- [ ] 在 `tests/test_research_wire.py` 检查实际模型请求，让同一套合法与非法绑定同时通过或被各入口拒绝。
- [ ] `backend/workbench/agent/toolsets.py` 从现有设计声明发布约束，撤掉独立维护的文字签名，保留原有调用兼容性和完整工作流。用 `docs/manual/user/07-mcp.md` 写明可用操作、使用条件与权限。
- [ ] 检查 `tests/test_research_wire.py tests/test_research_intents.py` 和通用表单。记录模型可见性、声明字节与离线调用，不把自动测试算成真实模型采用。

### W6 验收与继续条件

- [ ] 运行 `.venv/bin/python -B scripts/lint_rules.py`，登记后各取一条受影响公开录制和一条普通研究操作回放。核对状态、失败类别、请求差异和剩余回复。验证 devline 与 handoff_check，记录空间增长。
- [ ] 浏览器场景为“按指定协变量和 AIPW 估计已处理人群的平均效应，显示实际标准误方法和依据”，另查“处理变量只有一个取值”和“改绑后重新预览”。小屏和桌面确认前均不得执行，确认后显示结果与引用。同输入端到端用时预算为 v1.9.1 原操作的 1.05 倍。没有实测时标为待验。
- [ ] 后续按适用性分组复核采纳失败，再决定是否替换重复入口。优先用真实执行证据解决拒绝和多余往返；未验证的外部读取授权、新统计方法、模型策略改变、付费评测与阈值变更不在本批。
