# 用户决定日志

AGENTS.md 只写现行规则；每条规则从哪来、为什么，在这里按日期查。新决定追加一行，被取代的决定保留并标注“已被 X 取代”，不删。

| 日期 | 决定 | 落在哪 |
|---|---|---|
| 2026-06-05 | 每版发完先问用户要不要清缓存，绝不自动删 | AGENTS §2 保留规则 |
| 2026-06-19 | 子 agent 不得 push；起因是一个子 agent 擅自推到 main | AGENTS §1（push 需授权） |
| 2026-06-20 | 小修折进当前版本，不单开 patch 版本 | AGENTS §2 |
| 2026-07-15 | 文档分七类；handoff 只留最新；欠账只在一份滚动的 BACKLOG | README，AGENTS §7 |
| 2026-07-18 | ADR-PD-001 并行开发协议生效（accepted，长期约束） | specs/ADR，AGENTS §2 |
| 2026-07-21 | 跑 gate 前独占机器；截断日志 + 裸 exit 1 视为进程被杀 | gate.sh 互斥锁，AGENTS §5 |
| 2026-07-22 | worktree 共用主 checkout 依赖；分支合并后先打尖端 tag 再删 | README §3、§5，gate preflight |
| 2026-08-06 | 与用户对话用中文；产品 UI 字符串用英文 | AGENTS 前言、§4 |
| 2026-09-30 | 能力按声明组合，不写死流程和模型族字面量；准确与安全是基石；自然语言可调用全部能力 | AGENTS §3 |
| 2026-10-04 | 每个版本都建 GitHub Release 并在 versions.md 填链接 | AGENTS §7，README §4 |
| 2026-10-07 | 选更科学、更严谨的口径，不走省事路径；失败尝试、原始日志、SHA 映射都留痕；含秘密值的历史存 `refs/private/` | AGENTS §3、§5，pre-push 钩子 |
| 2026-10-08 | 所有功能必须能在界面上点选完成，Agent 调同一套；不允许“只有 Agent 能做” | AGENTS §3 |
| 2026-10-08 | 顶栏保留浅色/Auto/深色三档；控件不能是摆设；各尺寸屏幕都适配 | AGENTS §4 |
| 2026-10-20 | 默认路径耗时、内存峰值、运行目录字节 ≤ v1.9.0 的 1.05 倍 | 已被 2026-12-03 “基线改为上一个发布版本”取代 |
| 2026-10-27 | 磁盘下限从 10 GB 改为 5 GB | storage_guard.py，AGENTS §10 |
| 2026-10-31 | 评测轮评完即无损压缩；不按题复制输入；证据不删 | compact_rounds.py，AGENTS §10 |
| 2026-11-02 | 默认路径数字逐位一致；做不到逐位一致的引擎不接默认路径 | AGENTS §3 |
| 2026-11-03 | 让安全检查更准确的修复可以直接做；评测先回放，只真跑受影响的题 | AGENTS §1、§8 |
| 2026-11-03 | 少写注释、靠命名和测试；当时不设硬性禁令 | 已被 2026-12-03 “lint 禁止注释”取代 |
| 2026-11-17 | 每个教训写成 lint 规则或测试，不写进 AGENTS.md；AGENTS.md 钉哈希，改动需用户批准 | lint_rules.py，AGENTS 前言 |
| 2026-11-17 | 交给 Codex 的工作走 JSON 任务清单 + handoff_check.py 机械验收 | AGENTS §2 |
| 2026-11-20 | 两个带版本号的例外：推断策略版本（如 HC1→HC3）；数值引擎 v2（Rust）为新分析默认，v1 原样保留 | AGENTS §3 |
| 2026-11-20 | 性能判定改用 A/B 比值的 bootstrap 95% 置信区间 | AGENTS §9 |
| 2026-12-03 | `local/` 每个检出物理 10 GB 上限，只有用户能改；每族每版一个代表样本；归档不含已登记输入 | storage_guard.py，AGENTS §10 |
| 2026-12-03 | Arboris 规则只写仓库 AGENTS.md，不写系统级文件；记忆只存指针 | AGENTS 前言 |
| 2026-12-03 | 真机评测默认 NVIDIA 免费 API；DeepSeek 付费只在用户当次明确要求时用 | round_registry.py `--paid-approval`，AGENTS §8 |
| 2026-12-03 | 代码里禁止注释（docstring、文档注释、工具指令除外）；需要解释就改名或补测试；现有注释作为只减不增的基线 | lint `no-comments`，AGENTS §5 |
| 2026-12-03 | 除非必要都用 Rust/C++ 写，涉及性能的必须原生 | AGENTS §5 |
| 2026-12-03 | 删掉多余的标语、说明文字和次要标签；删完看不懂就重新设计布局 | AGENTS §4 |
| 2026-12-03 | 每次修改同时改善用户体验、开发体验和 AI Agent 体验，且不破坏现有功能 | AGENTS §3 |
| 2026-12-03 | 性能基线改为上一个发布版本（目前 v1.9.1） | AGENTS §9 |
| 2026-12-03 | 工作区的 AGENTS.md 落后于 main 时，gate、存储守卫和评测/测量前置检查一律拒绝 | rules_sync.py，AGENTS 前言 |
| 2026-12-03 | 每轮评测先登记理由、对照轮；同样的轮重复跑要说明理由 | round_registry.py，AGENTS §8 |
| 2026-12-03 | 测量前机器必须空闲：可用内存 ≥ 6 GiB、压缩区 ≤ 2 GiB、swap ≤ 4 GiB、无其他测试 | perf_host.py，AGENTS §9 |
| 2026-12-03 | 设立本决定日志；工作区与分支的操作细节放 README，AGENTS.md 只留规则 | 本文件，README |
| 2026-12-04 | 只有固定复测题集（QRData 55、开发集 18 题 Ask/Auto）在同一产品树上跑完整、用冻结驱动与评分器、对照上一版同题集，才算 Agent 进步；其他真跑必须声明为探索轮，不计进步，碰过的题单列为“调过的题”；答对与交付分开报告；产品代码不得写评测题号或评测数据列名；六个冻结评测文件和题集钉哈希；能真跑的脚本必须先登记 | retest_panels.py、round_registry `--panel`/`--exploratory-reason`，lint `frozen-evaluation-files`、`live-eval-registers-round`、`no-evaluation-task-literals`，AGENTS §8 |
| 2026-12-04 | Agent 回答原文保留，不再删句、不再整段替换；完成核验改为回答下方的结构化结果（已核验 / 未核验项），内部记账项（未保存计划、未绑定来源合同）不显示给用户；数字核对警告保留；只对评测协议用的字面标记“ANALYSIS COMPLETE”“分析完成”在未核验时改写，使冻结驱动行为与 v1.9.1 一致。用户在对话中选“原文保留、下方显示核验” | completion.verification_view，agent_route_projection，AgentPanel ReplyVerification |
| 2026-12-04 | 不再适配手机，界面只需在笔记本到大屏上可用；当前唯一重点是 Agent 正确率：给一道复杂研究题，放手让 Agent 在预算内独立且正确地做完全部任务 | AGENTS §4 待用户批准改文 |
| 2026-12-04 | NVIDIA dev8 预算守卫除原四题外，也接受已登记的开发集复测题集（dev18-ask/dev18-auto）的子集，但不混用两组题；用户在对话中对“允许 runner 在 NVIDIA dev8 守卫下跑 dev18 复测题吗？”回答“Allow it” | agent_eval_run.py `DEV8_ADMITTED`，tests/test_agent_eval_nvidia_guard.py |
| 2026-12-04 | Agent 工具参数里以 JSON 文本发来的对象，若恰好缺一个闭括号（出现在与其下一层括号匹配的闭括号之前，且不在开括号或分隔符之后），服务器补在唯一可能的位置并照常做全部校验和权限检查，同时告知 Agent“补了括号、请核对分组”；缺两个及以上、多余或无匹配的括号仍然拒绝。此前 leverage.goal 探索轮同一错误连犯 9 次。用户在对话中对“恰好缺一个闭括号且位置唯一时，服务器可以补上吗？”回答“Allow it” | tools.py `_insert_single_missing_closers`，tests/test_agent_tool_argument_repairs.py、tests/test_v192_agent_refusal_paths.py |
| 2026-12-05 | 每步“两次失败即停”只计真正执行过的尝试（执行后失败、项目策略拒绝、需要选择目标）；读取被拒、操作请求在校验时被拒等什么都没执行的拒绝，照 Codex 与 Claude Code 的做法把原因交回 Agent 改正，不再占用两次额度；死循环仍由“连续三次相同调用”与每题请求上限兜底。起因：v1.9.2 在 dev18-ask 复测中此类停止 34 次（v1.9.1 为 17 次），18 题对 3 题（v1.9.1 为 11 题）。用户对“没执行任何东西的拒绝不再计入每步两次上限？”回答“Yes, change it” | recovery.py `record_failure(ran_nothing=)`，tool_batches.py `ran_nothing`，tests/test_v192_agent_recovery_counts_effects.py |
| 2026-12-05 | 精简后的请求仍保留每种工作流步骤的字段说明（由唯一的步骤字段来源生成，约 37 KB），其他精简照旧；Agent 的优化目标是正确率、速度和省 token 三者一起，按每题总请求数、总耗时和总 token 衡量，而不是单个请求的大小。起因：bd40cba0 起只发步骤名，Agent 从不按需取回字段，dev18-ask 中第一次 run_operation 18 题全被拒（v1.9.1 为 5 题），9 题把 60 次请求花在改字段上；实测响应耗时主要随输出长度变化（相关 0.83），与请求大小弱相关（0.26）。用户：“你试一下吧，我是希望做到又快又准且省token” | request_projection.py `STEP_FIELDS_HEADING`，tests/test_v192_agent_request_step_fields.py |
| 2026-12-05 | 撤回上一条（67a6407c）：在每个精简请求里恢复步骤字段说明后，dev18-ask 仍为 18 题对 5 题（与 c55f22be 相同），工具调用被拒率 37%（未降），每题输入 token 中位数多 22%（2.30M 对 1.88M），每题耗时 12.5 分钟（对 11.4）；不符合又准又快又省的目标。保留 c55f22be。用户对“撤回 67a6407c 以省 token？”回答“Yes, revert it” | 撤回提交，tests/test_v192_agent_request_step_fields.py 删除 |
| 2026-12-06 | 二分定位 v1.9.1→v1.9.2 的 Agent 正确率下降：在 v1.9.2 中间提交的独立检出上打本地标签 `archive/worktree/bisect-<sha>`（不推送，至多 3 个，首个 9311c875），使存储守卫按冻结基线放行；每点只跑 v1.9.1 答对而 v1.9.2 两轮都没答对的 5 题、每题 2 次，登记为探索轮，不计进步。用户对“批准至多 3 个本地二分标签？”回答“Approve the tags” | scripts/agent_eval/frozen_baseline.py `--repeats`/`--exploratory-reason` |
| 2026-12-06 | 不再精简发给模型的请求：协议与全部工具声明按注册原样发送（与 v1.9.1 相同）。依据：同 5 题各 2 次，v1.9.1 对照 9 次有效中答对 5 次；带精简的三个二分点 28 次答对 0 次、26 次用完 60 次请求；去掉精简后 10 次答对 2 次、估计值对 5 次；每次请求未命中缓存的输入两边都约 4.8k token，精简省下的只是可缓存前缀。用户对“在车道里关掉请求精简，再查收尾问题？”回答“Yes, do both” | model.py `provider_request_parts`；tests/test_v192_agent_request_projection.py 等改为断言完整声明 |
| 2026-12-06 | 拟合所选模型族不在已送达设计建议里、又没附拟合前理由时，在提出方案时就以校验拒绝（不执行、不计两次额度），写明哪个步骤与分支要补 `method_choice_reasons`；方法选择声明的其他拒绝也改为校验拒绝。拟合后才补的理由仍不算数（更严格，未放宽）。起因：去掉精简后的 survival 两次运行估计值都对，Agent 已写出“删失时间要用 Cox”的理由，却只在拟合后才得知需要，交付核验永久缺 `method_choice:override_reason`。属同一授权下的收尾问题排查 | completion_method_choice.py `_unexplained_departures`，design_advisor `departs_from_advice`，tests/test_v192_agent_method_choice_prefit.py |
| 2026-12-07 | 设计建议器加两条按性质的建议：(1) 数据概况为数值列多记最小值与样本偏度，初始事实据此给种子结果变量的形状；结果为连续、恒正且右偏（偏度≥1）时，拟合前要求选定效应尺度——比例或百分比效应（回报、增长率、弹性）用 log(结果)，加性效应用水平值，另一尺度作敏感性；形状只在外发策略允许 aggregate 且该列不受保护时送出。(2) 提问问效应在结果高低两端是否不同（分位、分布、低…和高…一样吗）时，连续结果的候选加 quantile_regression，并提示按结果切分样本会有选择偏差。起因：61c096b4 探索轮 cs_hetero 两次只拟合水平工资（真值为对数工资回报 0.08），quantile 两次按结果切样本或很晚才用分位回归、用完请求。用户对“给设计建议器加结果形状与分布问题建议？”回答“Yes, add both” | profiling.py `_numeric_summary`，initial_plan_facts.py `_outcome_shape`，request_design_methods.py `asks_outcome_distribution`，design_advisor `_scale_and_distribution`，tests/test_v192_advisor_outcome_scale.py |
| 2026-12-07 | 分位数回归的分析可以通过交付核验：(1) 执行时把非空 `model_options`（分位点、bootstrap 次数）冻结进 branch_spec，计划里声明的同一选项才能核验，选项不同仍拒；(2) 结果里没有 `y_column` 的族（v1.8.6 各族）从已核验的运行清单取结果变量；(3) `outcome_family` 增收“不属于任何 playbook、且族契约不声明设计角色”的族（目前多了 quantile_regression、anova；DID/IV/面板仍排除）；该 playbook 的敏感性比较也接受同一结果类型的无设计族拟合（分位数主模型旁的 OLS 均值效应）。这改变了交付门的适用范围（此前分位数分析无论做得多对都永远 partial），不放宽任何阈值。起因：08c9c82e 探索轮 quantile.2 估计值对，但交付核验卡在 `model_scientific_spec_changed` 与 `no_eligible_primary`。同时：完成方法选择拒绝信息列出可附理由的拟合并说明无需理由时删去字段；“完成一项…分析”类措辞算作完成请求（cs_hetero 因此此前拿不到数据预取与设计建议） | workflow_runtime_parts/models.py，plan_criteria.py `_run_outcome`，completion_outcome.py `_design_free`/`same_outcome_families`，tests/test_v192_agent_quantile_options_verification.py |
| 2026-12-07 | `ols:sensitivity:influence_sample_comparison` 只认主模型自身设定的留出重拟合：族与系数项集合（含多项式项）必须与主模型一致，只有样本指纹不同；换函数形式、加预测变量都不算。这是收紧不是放宽，并新增 `INFLUENCE_NEXT_STEP` 说明该发什么。起因：leverage.open.2 在剔除 3 个高影响行的样本上只拟合了二次式（density 0.205、density² 0.042 都不显著），要求被表面满足，干净样本的线性斜率从未估计，答案报出的是被压平的全样本斜率 -0.2157，而生成器的干净斜率真值是 1.0795 | completion.py `_same_specification`/`_terms`，completion_sensitivity.py `INFLUENCE_NEXT_STEP`，tests/test_agent_completion_sensitivity.py；交付门在影响诊断命中时不再接受换设定的比较 |
| 2026-12-07 | 数值校验撤回消息三处改动：候选值全为负数时显式写“结果是负数，要带负号”；从结果复制的数字只舍入、不得调 `calculate` 重算；改写时只改列出的数字、其余句子保留。起因：collinear.open.1 把价格系数 -3.709 写成 3.71，答案被撤回后调 `calculate` 传裸常数再整篇重写，4 次 nudge 用完 60 次请求，全程没走出循环 | numeric_grounding.py `_negative`/`_finding_line`/`correction_message`，tests/test_numeric_grounding.py；撤回后的修复更便宜，符号错误不再靠模型自己推 |
| 2026-12-07 | 读 .html/.txt/.xlsx 报告被拒时，拒绝信息直接列出同一操作可读的 JSON 结果产物 id；该操作没有 JSON 产物时指向 `inspect_result_summary`。起因：collinear.open.1 连读 5 次报告文件被拒，又猜了 2 次不在作用域/未声明的 id，共 7 次白花 | context_tools_support/workflow_results.py，tests/test_agent_operation_artifact_bindings.py；报告读取拒绝给出唯一修法 |
| 2026-12-07 | 拟合前的方法选择钩子不再直取 `branch['branch_id']`（三处），缺 id 的分支不参与判断，留给 schema 校验说“each model branch requires a branch_id”。起因：leverage.open.2 一次提案撞成 KeyError，被兜成 “Unexpected tool failure”，模型无从修复。该钩子由本车道的 d0aae5c1 新增，之前无测试覆盖 | completion_method_choice.py，tests/test_v192_agent_delivery_refusals.py；交付路径不再有 KeyError 型不透明失败 |
| 2026-12-07 | `ols_quadratic` 的两条拒绝写明该发什么：缺 predictors 时点出多项式列必须同时列进 predictors；degree 不是整数时给出可复制的条目写法。起因：leverage.open.2 在这两条上各被拒两次，共 4 次请求 | workflow_contract_parts/validation.py，model_terms.py，tests/test_v192_agent_delivery_refusals.py；二次项提案一次就能对上 schema |
| 2026-12-07 | `primary_specification` 把 `run_inputs.json` 记录的引擎版本名映射成 genesis schema 认的路径名（v1→reference、v2→fast），认不得的值仍返回 None 而不是猜。起因：leverage.open.2 绑定的主模型是稳健重跑，其表单记 `estimation_engine: v1`，schema 只认 reference/fast，于是设定复制失败、`sensitivity_options` 为空，门只能给规则、给不出可提交的重拟合。修好后同一项目直接给出“剔除 Cook>0.05 的 6 行 + OLS(rent~density，沿用主模型协方差)”这一步 | completion_sensitivity.py `_ENGINE_PATHS`，tests/test_agent_completion_sensitivity.py |
| 2026-12-07 | 用户批准 `47498f1b` 扩大 `outcome_family` 的主模型范围：把“不声明设计角色”的族纳入主模型候选，并允许同结果类型的无设计族拟合作为该 playbook 的敏感性对照。用户原话“批准47498f1b 扩大交付门主模型范围”。理由：分位数分析此前结构性无法通过交付核验（永远 `no_eligible_primary`），而阈值一个未动、DID/IV/面板仍排除、结果类型不匹配仍由拟合自身 check 拒绝；本车道 quantile 36 次请求首次通过即由此而来。附带约束：报告须把同结果类型的 OLS 均值效应标为不同估计量，不得写成稳健性通过 | handoff:2026-12-07-v192-agent-accuracy:A1；completion_outcome.py `same_outcome_families`，completion.py `compared` |
| 2026-12-07 | `Required report step X has no completed receipt.` 改为点名两条出路并列出已有回执的步骤：要么把该步骤跑在该报告之前，要么删掉这条引用、改引已完成的步骤。起因：`dev18-ask-v192-c55f22be` 一轮里这句话单独出现 74 次（涉及 describe_panel、fe_model、ols_robust），只说缺谁、不说怎么办，模型反复重排版。修改前没有任何测试断言这句话 | workflow_runtime_parts/reports.py，tests/test_v192_agent_delivery_refusals.py |
| 2026-12-07 | 选链协议补一句"渲染报告（.html/.txt/.xlsx/.pdf）不是结果：要读产出它的步骤结果，不要读报告文件"。起因：项目级协议本来有"do not calculate a new interval, read a report file…"，但评测跑的选链协议只有"不得要原始行/路径、不得凭标题推断图"，于是 collinear.open.1 与 leverage.open.2 共 6 次直接去读 .html/.txt/.xlsx 报告被拒（拒绝信息当轮已给出可读的 JSON 产物 id）。这是补覆盖面，不放宽任何规则 | protocol.py（CHAIN 第 46 行）、request_projection.py 的协议哈希 pin、tests/test_v192_agent_delivery_refusals.py、tests/test_agent_protocol_inline_signatures.py（byte-identical pin 同步更新） |
| 2026-12-07 | 缺地址字段的拒绝给出修法：节点身份（`op_node_id`、`owner_run_id`、`run_id`、`node_ref`）指回最近一次 `inspect_node_context`/`inspect_data_schema` 返回的 `inspected_address`；回执与产物 id（`operation_record_id`、`artifact_id`）指回 `inspect_completed_operations`；两类同时缺时两句都给。另：无效节点拒绝此前只列合法 id、不说怎么用，现补"Use one of them exactly as op_node_id"。起因：107 个 tape 里 1231 次拒绝中 **783 次（64%）没有任何修法线索**，最高频的是裸 `'op_node_id' is a required property`（21 次）、`'operation_record_id' is a required property`（21 次）、`INVALID_OPERATION_TARGET`（23 次）。只改文案与提示，不改接受/拒绝判定 | tools.py `READER_ADDRESS_FIELDS`/`RECEIPT_ID_FIELDS`/`_point_to_inspected_address`，context_tools_support/node_tools.py，tests/test_v192_agent_delivery_refusals.py |
| 2026-12-07 | 「交付缺口不再按措辞判定」的方案实测过宽，已回退：`2f387b6a` 回退了 `1c34e96c`。它把 `Recorded.` 这类确认语也写进缺口，`tests/test_v192_agent_request_dictionary_history.py` 两个用例变红。证据本身仍成立：`survival.open.1` 有 2 条回复带 `partial` 检查却没有任何注记（89 条声称完成的回复里只有 1 条带注记）。两个更窄的候选都会改判定，故停下等用户批：(a) 扩 `claims_completion` 的措辞表（会改完成标记的判定）；(b) 让注记跟随"检查是否 partial"而不看措辞（会改用户可见的验证视图） | delivery_gap.py（已恢复按 `claims_completion` 判定），tests/test_v192_agent_delivery_gap_history.py |
| 2026-12-07 | A3「引用未注册的诊断」按**无证据**结案：107 个 tape 里检索含 "not registered" 的拒绝文本 **0 命中**，交接文档那句原文在任何录制中都不存在。最接近的真实文本是诊断包里的一个条目（不是拒绝）：`Registered diagnostic exceeds the bounded read limit or could not be verified for this model; use explicit artifact inspection.`，出现 **278 次**，且它已点名修法。故不做行为改动 | 无代码改动 |
| 2026-12-07 | 给 NVIDIA Ultra 路由的请求体加 `parallel_tool_calls: true`（仅当带工具、且 `base_url`/`model` 命中官方 Ultra 路由时）。依据：探针一次请求就返回**两个**工具调用槽（clock、calendar）；而 5 个有效运行的累计助手消息**没有一条**带两个以上调用；`llm/client.py` 此前从不发这个字段，网关默认很可能禁止并行。这是行为改动、回放对它盲，需要下一轮真机验证；若出现"一条消息两个提案"导致确认流程异常，就回退 | llm/client.py `_chat_request_payload`，tests/test_llm_model_reasoning_effort.py |
| 2026-12-07 | 交付缺口的注记改由**核验事实**触发，不再看回复措辞：只要 `completion_check` 是 `partial`、且该条助手消息没有工具调用，就把缺口写进模型历史。起因：`survival.open.1` 有 2 条回复带着 `partial` 检查、却写的是"结果稳健/报告已生成"，注记一次都没进去（全部 tape 里 89 条声称完成的回复只有 1 条带注记）。`completion_check` 的 `status` 计算与判定未改；只改模型历史（人看到的视图不变），并同步改了三条断言（理由：断言"历史必须一字不差"与这个有意改变冲突） | delivery_gap.py，tests/test_v192_agent_delivery_gap_history.py，tests/test_v192_agent_request_dictionary_history.py |
| 2026-12-07 | W2(a)：完成判定认得"报告已交付"的措辞。语料：所有工作树 `local/agent-eval*` 下的录制请求，163,935 条助手消息、去重 8,495 条，其中 **126 条**用"报告已生成/已保存/已输出""report has been generated/was generated"宣告交付，旧措辞表一条都不认，于是这些回复既不进完成核验、也不进验证视图的原因栏。新增两个分支（中文"报告(文件)?已…"、英文"has been/was …"），并按录制里唯一一个非声称（"Now let me check if the report was generated"）收紧为**句末或括号/标点前**才计，present passive（"is generated from"）与疑问句不计。判定与 `completion_check` 的 status 算法未改；只改"这句话算不算声称" | completion.py `_CLAIM`、tests/test_v192_agent_delivery_claims.py | 
| 2026-12-07 | 拒绝信息里的"改读这些"必须是**能读通的调用**。证据：最新车道 53 个 tape 里，报告文件（.html/.pdf/.xlsx）被拒后给出的替代清单把同一份报告的 `_pdf`、`_xlsx` 渲染件也列进去，模型照着读又撞同一句拒绝——该拒绝 568 次、5 个运行；`SELECT_FIELD_NOT_IN_RESULT` 另一处给出"items 的字段名：[]"，等于不给下一步（192 次、3 个运行）。改法：替代清单只留该操作**已注册后缀为 .json** 的产物（按索引判定，不看 id 拼写）；没有可选列表时直说"这个结果没有列表，去掉 select 读整个结果"。接受/拒绝判定未改，只改文案 | workflow_results.py `_json_declared_ids`、`SELECT_FIELD_NOT_IN_RESULT` 两条；tests/test_agent_operation_artifact_bindings.py、tests/test_v192_agent_artifact_select.py |
