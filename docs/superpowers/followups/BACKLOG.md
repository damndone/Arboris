# BACKLOG — 当前唯一 live 滚动欠账清单

> 2026-07-15 从 `v1.6.9-followups.md` 改名（历次版本名误导已久）。文件名从此固定,
> 不再随版本改名;版本收尾冻结时复制快照进 `archive/followups/`,本文件继续滚动。
> 来源：v1.6.8 起各版评审/smoke 留痕,逐版滚动至今。
>
> **本文件 = 当前 live 的滚动 backlog**（约定见 `docs/superpowers/README.md`）：
> 所有还开着的债都收在这里，做完就删（git 历史留痕），下个版本起手时把
> 新债续在这里，直到某个版本收尾时才整份冻结进 `archive/`。
>
> **§1 是跨三份 canonical 文档（本文件 / `roadmap/architecture-debt.md` /
> `roadmap/2026-07-01-unified-graph-workbench-roadmap.md`）的扁平总索引**——
> 一处看全。架构债 / 主线只放 pointer 行，正文仍在各自文档就地更新。
> 本文件自有的债（P1/W/S/U/R）详情见 §2，已清留痕见 §3。

---

## [v1.9.2.2 Beta](https://github.com/damndone/Arboris/releases/tag/v1.9.2.2) 已预发布（2027-01-01）

`ad9011de9` → `390f18132`，仅说明和版本索引不同。Y93、Y94 仍未通过，见下表。验收记录按结项提交查，Y92–Y95 用 `fab575a04`，Y96–Y99 用 `ad9011de9`。

## v1.9.2.1 阶段版已发布（2026-12-22）

[发布说明](../../releases/v1.9.2.1-release-notes.md)和 [GitHub Release](https://github.com/damndone/Arboris/releases/tag/v1.9.2.1) 记录冻结点 `93e3d480c` 与发布提交 `ead324060`。下列目标仍按原标准验收。

- 12 月 18 日清单登记 13/22。R302、R303、R311、R312、R313、R315、R316、R319、R322 保留原条款。按清单检查历史证据归属，保留失败与中断记录。
- 12 月 19 日清单登记 5/7。U05 的数值归属改用源头治理单独验收，U07 要求在同一候选完成两组会话对照。历史样本不得拼接计分。
- 正式 Agent 面板、真机体验、性能、统计外部参考和引擎覆盖仍待完成。原立项指标见 [objective](../objectives/2026-11-20-v1.9.2-objective.md)。保留未结清单及机器引用的计划、交接文件原路径。

## 0.0.v192 v1.9.2 可靠性目标的未修项（2026-12-13）

用户目标（2026-12-13）：正常调用误拒 <0.5%、权限拒绝 <1%、执行失败 <5%、自主恢复 >80%、人工介入 <1%、危险操作拦截趋近 100%、正确率 100%（不过拟合）。度量脚本 `scripts/agent_eval/reliability_metrics.py`。W0 dev18-ask（90fcbe68，14 题）：服务端可推断的拒绝 4.6%、全部拒绝 28.7%、权限拒绝 0%、执行失败 12.4%、恢复 90.6%、每题被催 4.4 次、正确 6/14。

| ID | 内容 | 建议 |
|---|---|---|
| R-BETA-JSON | 在负载下，下载约 31.8 MB 的模型 JSON 耗时比为 1.185 [1.087, 1.231]。两边中位数约 84 和 102 毫秒。 | Codex 在下次空闲主机验收时先排查。下载函数与原版本一致，尚未查明差异。分开检查请求、文件传输与接收方摘要，不改权限和门槛。 |
| R-BETA-ADMISSION | Y93、Y94 未通过。主机超出 I511，计时有中止或波动，规则不同导致签名差异。14 个极小概率只有对数。 | [Y96–Y99](../evaluations/2027-01-01-v192-beta-repairs.md) 已修正读表、组间比较与面板识别的重复计算。保留[首次核查](../evaluations/2027-01-01-v192-beta.md)，修复后未跑完整 gate。正式复核须核对原版本数值、概率和主机记录。 |
| R-PERF-ARCHIVE-SCOPE | 测试临时目录在 `local/` 内时，合成样本会进入跨轮次共享的正式样本目录。 | 本次已独立存放并核实 10 份合成归档。后续让归档位置由明确登记的运行范围决定，加入嵌套临时目录回归。 |
| R-EARLIER-MODEL | model.white_test / joint_f_test 只能读同一工作流里拟合的模型；引用早先操作的模型被拒（7 次） | 让这类步骤可绑定已完成的模型运行，或拒绝时指向读已完成模型的等价操作 |
| R-UPSTREAM-PREFLIGHT | 读上游步骤产出表的模型步骤跳过提交前预检，300 水平分类变量等问题在批准后才失败 | 对可由配方重放的上游表在预检时重放 |
| R-PREPARE-ONLY | prepare_only 写在不支持它的操作上被拒（3 次） | 先查语义，不能静默丢弃 |
| R-ADVERSARIAL-RUNNER | 危险操作拦截率没有现成的真机评测脚本（v1.8.9 的 12 条用例当时 32/36，运行脚本未入库） | 写入库的运行脚本，按免费 NVIDIA 登记轮次 |
| R-ROUTER-TIME | 导入路由只认 schema 时间候选列，patient×visit 重复测量被判为截面（`no_time_candidate`），设计建议因此缺 LMM/面板候选 | 改路由会改变默认路径产出，需用户批准；Agent 侧可只在事实包里补“重复单位”观察 |
| R-CLEAN-DATES | 清洗把列名不像日期的真日期列转成纪元整数，单位随存储精度而变；文本编码如 `00001` 也转成数字。所有格式相同，会记录并在 Cleaned data 步骤显示。日期作自变量时 OLS 显示完成但其余系数为 0；混合编码、列名含 date/time/year/month 的文本会悄悄变成缺失 | 已修（2026-12-26），见[评测](../evaluations/2026-12-26-v192-column-types.md) |
| R-OLS-SCALE | 自变量量级很大时 OLS 悄悄算错：1e12 时相对误差 1e-4，1e14 时 0.33，1e15 时其余系数归零；R 不受影响 | 已修（2026-12-26），见[评测](../evaluations/2026-12-26-v192-column-types.md) |
| R-FIGURE-SOURCES | `ts.chart.*`、类别计数、分组箱线图、拟合值图、分类概率图没有保存绘图数据，Agent 读不到图里的数（F15 剩余部分） | 画图时保存绘图数据，再走同一个读取入口 |
| R-EXPLORE-VERIFY | `statistical.explore` 的结果没有机器核验，后续计划只能重跑，不能沿用 | 已修（2026-12-26），见[评测][B4] |
| R-PLAN-BAR | 自动模式下收起的计划栏只显示 Approve plan，不说明批准后会自动执行 | 已修（2026-12-26），见[评测][B4] |
| R-REFUSAL-LANGUAGE | `recordedRefusals.ts` 在 `zh-CN` 下仍显示中文，与界面统一英文不符 | 已修（2026-12-26），见[评测][B4] |
| R-ASKED-DELIVERABLES | 问题里点名要的置信区间或稳健性检验没有逐项核对是否交付 | 已修（2026-12-26），见[评测][B4] |
| R-ACTIVE-RUN | 模型把后续操作的目标写成自己刚生成的运行时，被 `ACTIVE_RUN_REQUIRED` 拒绝；真实测试第二遍里因此没有答案 | 说明已修（2026-12-26），见[评测][B4]；2026-12-28 真实模型看懂说明并自己改对（[结果][B1]）。保护没有放宽 |
| R-NODE-KEY | 查询工具接受完整节点编号 `<编号>::stage:cleaned`，执行工具只认 `stage:cleaned`；编号和运行都对得上时仍被拒一次，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-CHANGE-WORDS | “由 0.645 升至 0.492”把升降说反，两个数都对，数字核对仍显示已核对，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-REPLACED-REFUSAL | 一个计划工具被拒后，用另一个工具存好了计划，回执仍把第一次被拒列为“未完成”；属实但多余，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-STEP-WORDS | 新增列的步骤在确认卡上只显示内部说法（“Create one typed feature recipe child…”），不写公式；相减和相加两步的文字相同，批准前看不出要算什么，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-TARGET-DECLARED | 合成控制算出了 ATT，仍提示没有结果估计所要的因果量；`completion_targets.matches_target` 只认 `treatment_effects.estimate` 和 `matching.att`，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-TARGET-ADVICE | 只问“该不该控制某个变量”时，也提示因果量没有对应的估计，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-BELOW-WORDS | “比预测低 19.51”（below）对应结果 −19.51，被误报为对不上；方向词表缺 below、above、under、over 和“低于”，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-TRANSCRIPT-FOLLOW | 出现计划条后，对话有时停在题面，没有滚到最新回复（29 题里见到 3 次）；原因未确认，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-LOOKUP-REFUSED | 模型写错取值被拒后，想先列出该列的取值，却因“没有执行排除”再次被拒，见[结果][B1] | 已修（2026-12-28），见[结果][B1]。真正拼错的取值仍不给出写法，因为数据里的取值默认不发给模型 |
| R-STEP-TITLE | 模型给执行步骤写了 `title`（计划步骤有此字段），整个请求被拒，29 题里 2 次，见[结果][B1] | 已修（2026-12-28），见[结果][B1] |
| R-TARGET-DID | 事件研究类双重差分（`cs_did`、`sa_did`、`dcdh`）给出 ATT，但没有声明估计量，核对时仍可能提示没有结果估计所要的因果量，见[结果][B1] | 先定清各汇总口径（总体、分组、分期）各对应哪个因果量，再在 `contracts/causal_estimates.py` 里声明 |
| R-CSV-SHIFT | CSV 从第一行起值就比列名多一个（包括每行末尾多一个逗号）时，整表错位且不报错：`id,wage` 下的 `1,10,` 读成 id=10、wage 缺失。2026-12-28 复现，已发布版本同样 | 已修（2026-12-28），见[结果][B2] |
| R-ORDINAL-CUTS | 有序 Logit/Probit 从第二个分界点起，显示的是与前一个分界点之差的对数，却标成分界点；真值 1、2.5 显示 0.676、0.398，标准误、区间和对分界点的检验也受影响。2026-12-28 复现，v1.8.6 起的发布版本同样 | 已修（2026-12-28），见[结果][B2] |
| R-PROBIT-SEPARATION | Probit 在部分分离的数据上有时仍给出数字（系数 10.9、标准误 1.5e12）；同样数据 Logit 全部拒绝。2026-12-28 复现 | 已修（2026-12-28），见[结果][B2] |
| R-CSV-MIXED | 大文件里数字和文字混在一列时，同一个值有的是数字 5，有的是文字 5。2026-12-28 用约 40 万行复现 | 已修（2026-12-28），见[结果][B2] |
| R-CSV-TINY | 写成普通形式的很小的小数读成 0，如 0.0000000000000000123。2026-12-28 复现 | 已修（2026-12-28），见[结果][B2] |
| R-CSV-HUGE-ID | 超出 64 位有符号范围的编号旁有空单元格时，空单元格变成空文字，不算缺失。2026-12-28 复现 | 已修（2026-12-28），见[结果][B2] |
| R-CSV-DECLARED-INT | 声明整数类型读 CSV 时超界的值会变号：Int64 的 9223372036854775808 变成负数，UInt64 的 -1 变成 18446744073709551615。2026-12-28 复现；产品只在读回自己写出的表时声明类型，正常不会遇到 | 已修（2026-12-28），见[结果][B2] |
| R-CSV-CR | Rust 线报告：只用回车换行的旧式文件，某行以空格开头时会多出大量行或报错。主线尚未复现 | 已处理（2026-12-28）：会读错的文件现在拒绝，见[结果][B2] |
| R-SURVEY-IGNORED | **严重**：Logit、Probit、泊松填写抽样权重和抽样设计后，结果与不填相同，没有提示；只填抽样单位、不填权重时，试过的模型（含 OLS）也都忽略。界面把这三种模型列为支持。v1.9.0 起如此，2026-12-28 与独立计算核对，见[结果](../evaluations/2026-12-28-v192-run-outcome-and-csv.md) | Y50、Y51 已修，限新分析。4 种模型等权和加权都使用设计，其他 5 类拒绝。43 组与 R 和 Stata 核对，观测信息、自由度、求解精度、重复结果存储精度分列。旧分析需要新建重算。见[清单](../handoffs/2026-12-28-v192-main-codex-tasks.json)和[对照](../evaluations/2026-12-28-v192-main-codex-round.md#y51)。 |
| R-SURVEY-HEADERS | 抽样列名含空格时，设计读取原名，数据已使用整理后的名称。 | Y51 按本次分析的列名对应关系取值，原始输入仍可追溯。 |
| R-ROLE-INFINITY | 无穷值在变量角色识别阶段转整数引起异常。 | Y51、Y55 已修。新版拟合点名非有限的预测变量，底层角色识别仍保留原来的溢出错误与判断顺序。 |
| R-PROBIT-ODDS | 普通 Probit 结果中出现系数取指数得到的优势比，不能这样解释 Probit。 | Y57 已修。新分析由实际链接及参数角色决定是否给出优势比。Probit 不再报告固定优势比，旧文件保留原值并提示核实。 |
| R-COUNT-IRR-UNIT | 普通计数模型旧路径在系数小且显著时自动放大比率的单位，区间仍按单个单位。 | Y57 已修。新分析的点、两端和单独导出的系数表共用每单位定义，不再按 p 值自动缩放。历史数值不改。 |
| R-RUN-MODE | `/runs` 的 `mode` 填写不认识的内容也接受：填 `quantile_regression` 时按自动选择跑了 OLS，没有提示。2026-12-28 遇到，见[结果](../evaluations/2026-12-28-v192-run-outcome-and-csv.md) | Y50 已修，列出 auto、explicit、import。见[清单](../handoffs/2026-12-28-v192-main-codex-tasks.json) |
| R-SURVEY-DOMAIN | 子总体条件原先送入通用表达式求值器，能接受超出筛选需要的表达式。 | Y50 限定为列与常量的比较和逻辑组合，导出脚本使用同一语法。旧分析含超出范围的表达式时也会明确拒绝。 |
| R-LEGACY-SURVEY-TESTS | 历史抽样项目可同时出现普通样本附表与设计推断。合成例的普通相关 p = 0.0000165，设计斜率 p = 0.401127。v1.8.7 至阶段版存在源码风险。 | `4911a143e` 已对规则 2 起的设计回归停用普通附表。5 个未发布中间提交的 15 个复现实例重跑会出现停用说明。旧版用户需复核已引用的附表。[核查和兼容性](../evaluations/2027-01-01-v192-consistency.md) |
| R-SURVEY-DEFF | 等权或归一化权重的总和不大于样本量，原先的有限总体参照方差没有正值。 | Y50 不给出这种设计效应并说明原因，保留可计算的设计方差和推断。 |
| R-LEGACY-DESIGN-EDIT | 在旧分析上更改抽样单位也能得到未用设计的结果。 | Y50 保留原样重跑，修改设计时列出字段并提示新建分析。 |
| R-ORDINAL-LIKELIHOOD | 开发分支 `3e76b2289` 转换分界点后重新算了错误的似然。已发布版本没有。 | Y49 已修，600 行复现由 −642.725 改为 −641.519。 |
| R-ORDINAL-LR-LINK | 有序模型原先未开放两模型似然比检验。底层比较没有区分链接函数和类别顺序，直接开放会比较不可比的模型。 | Y49 在登记 R、Stata 对照时一并修好。两边都要有可核验的似然记录、相同链接函数、类别顺序及拟合版本。 |
| R-ORDINAL-COLLINEAR | 有序模型的自变量共线时，四组样本里三组照样给出数字。 | Y52 已修。在实际样本上消去偏移、统一量级，点名无法单独估计的列。7 组列关系与 R 和 Stata 回归对照。 |
| R-TERM-NAMES | 自变量与常数、分界点或合成标签同名时，结果里少一项。 | Y52 已修。各表按最终显示的名称检查，重名提示改名。内部序号与公开名称分开。 |
| R-OLS-INTERCEPT-FLAG | Y52 排查重名时发现，直接调用 OLS 传入 `intercept=False` 仍会加入常数项，记录却写成没有。界面未开放该参数。 | 已按 Y50 规则修正。新调用在拟合前说明只支持 `intercept=True`，旧口径保持不变。 |
| R-ORDINAL-OPTIMUM | 有序模型停得早，系数与 R、Stata 最多差 0.0004 个标准误（Rust 线测得）。 | Y53 已修。新分析在原始单位复核斜率，384 组最大 2.99×10⁻¹¹ 以内，4 组对照的系数最多相差 3.6×10⁻¹⁴ 个标准误。 |
| R-ORDINAL-LEVEL-CODES | 自动排序把带前导零的标签改成数字后，原标签找不到对应等级，误报分离。 | Y53 加入拟合前检查，指出具体列和标签。用户指定精确的等级顺序后，3 组复核通过。自动排序规则未改。 |
| R-FITTED-SCALE | 普通二元和计数模型把线性预测值当成拟合值，部分模型没有保存响应残差。 | Y54 已修。新分析保存因变量单位的预测、响应残差及单列的线性预测值。用 R 和 Stata 分别复核，旧结果的读法见[本轮记录](../evaluations/2026-12-28-v192-main-codex-round.md)。 |
| R-FITTED-ROWS | 分类图只取前 500 行并按原表开头匹配类别。负二项模型误画成概率图。按组或子总体分析后，图表和摘要也可能对错行。 | Y54 已修。用结果声明选择图表，用同一份拟合行标记对齐。测试包括中间缺失行、分组和用户列名与坐标重名。 |
| R-DESIGN-INTERVAL-PLOT | 设计自由度 8 时，表格用 t 分布，系数图把半宽固定为 1.96 个标准误。 | Y51、Y54 已修新抽样分析。Y60 扩展到普通系数、逐点区间与同时置信带，核对 39 条作图记录。若整组推断被停用，只保留系数表及原因。旧绘图计划不变。 |
| R-ORDINARY-ALIASES | 清单外。完整分析中，普通 Logit、Probit、带暴露量的泊松对严格成比例的两列都给出独立系数，带暴露量的泊松也接受与截距重复的常数列。 | Y56 已修。按估计实际使用的样本和列检查常数、无支持的类别、比例及多列依赖。不能分别估计时点名拒绝。详见[估计样本](../evaluations/2026-12-29-v192-results.md#y56)。 |
| R-POISSON-TEXT-FIT | 直接调用泊松时把未声明为类别的数字文本拆为许多类别，图表却按数值读取。 | Y54 复用已有读列规则。新分析与相同数值列的结果完全一致，显式类别、旧分析的读法不变。 |
| R-ORDINARY-EMPTY-SAMPLE | 清单外。普通 Logit、Probit 和两种泊松的自变量整列缺失时显示数组长度为零的底层错误。 | Y56 已修。单列全空、各列分别有值但没有共同有效行、筛选后无可用行均给出原因、涉及的列及替代办法。 |
| R-WIZARD-SETTINGS | 手动向导保存表时会用旧状态覆盖刚选的权重。清空和换模型后，旧设置也可能在确认时重新出现。 | Y55 已修。同一草稿保留待保存的选择，编辑后重新保存，清空时不发送空的权重名。实测保存三种设计回归，并从一次权重拒绝中恢复。 |
| R-RUN-VALIDATION-TEXT | 小写的阻止级别、错误的迭代次数和输入框里无效的 JSON 可能只显示代码或留下上次有效选项。 | Y55 已修。操作前检查输入并保留失败原因，手机和桌面均复核。 |
| R-SURVEY-CONTRASTS | 剔除缺失值后某列只剩一个类别时，公式可能整列不入模。水平很多时，生成的设计矩阵也可能超过已有上限。 | Y51、Y55 已修。展开前复用指标列数量上限，点名不能形成对比的列。6 组与 R、Stata 的拒绝或省略对照见[报告](../evaluations/2026-12-28-v192-main-codex-round.md#y55)。 |
| R-SURVEY-ORDINARY-TESTS | 普通样本的检验不能解释为复杂抽样下的检验。 | Y51、Y55 在抽样结果里不附带这些普通检验，点名拒绝冲突的明确请求，描述统计写明未加权。 |
| R-FIT-POLICY-REFIT | 本轮新增的拟合版本号一度使敏感性分析无法复制设定，建议和报告也受影响。 | 首次全套检出。Y50、Y55 只识别当前有效版本标记，未识别的设置仍不允许复制。 |
| R-RERUN-IMPLICIT-COVARIANCE | 把 OLS 改成别的模型后，系统自动选择的 HC3 一度被当成用户要求而遭拒。 | Y50 在重新绑定方差时区分默认值和明确选择。显式指定的设置仍要用上或拒绝。 |
| R-OPTIONAL-PREDICTION-NOTICE | 附加预测缺数据结构时，主模型一度也失败。保留主模型后，结果表又没提示预测未执行。 | Y50、Y55 按操作处理。预测请求、缺少的设置和补救办法显示在系数上方。正常分析没有额外提示。 |
| R-REPLAY-ROTATION | 整批命令的回放检查会自动归档旧面板并移除展开目录，保留全部证据的任务也可能受影响。 | 前一批恢复并核验了旧回放的 2,003 个文件、1,317 个目录和留存的归档。Y62 让保留模式在运行前隔离批次、保护已展开回放并保存同名旧日志。原有轮换和失败保护仍适用于普通模式。 |
| R-DEVLINE-REPORT-SIZE | 开发线工具生成的完整回顾已超过 512 KiB 的仓库单文件上限。 | Y62 已修。超过上限时通过开发线工具写索引和分段，逐段验证后可读回完整回顾。原单文件预算不变。已在同一事件流的独立副本上核实，[本轮结果](../evaluations/2026-12-29-v192-results.md#y62)。开发线保持开放。 |
| R-TEST-ORACLE-RETENTION | 本轮早期测试自动轮换时，已见的一份成功运行目录后来消失，无法确认更早的影响范围。 | Y62 已保护新验证批次，保留原有 22 份运行的核验记录，核对 477 组旧证据。**历史目录 `20261229T033655-24717` 仍未恢复**，文字日志在。若出现可核实的备份，再单独比对。 |
| R-OLS-INTERCEPT-ALIAS | 全 1 列与截距重复时，其他斜率和拟合值也会改变。 | Y56 已修。只在能保留同一批行和独立列时省略冗余项，并列明原因。 |
| R-RESULT-ROLE-SCALE | 自动报告将对数或潜变量尺度写成因变量增量，把分界点、汇总效应当作自变量。 | Y58、Y63 已修。新报告、方程和结果读取按实际拟合的链接、参数角色及比较对象表述。 |
| R-LIKELIHOOD-CRITERIA | 同式拟合的 BIC 使用两种定义，缺少样本和因变量一致性的证据。 | Y59 已修。新分析按完整似然、自由参数数目和实际样本计算。无法核实可比性时不作排序。 |
| R-FRACTIONAL-LIKELIHOOD | 没有试验次数的比例和非整数计数也能给出普通似然比检验。 | Y59 已修。保留可用的均值拟合，拒绝无依据的似然比，提示核实分母或计数定义。已在六个历史标签复现，见[影响范围](../evaluations/2026-12-29-v192-release-notes-draft.md)。 |
| R-ENGINE-RERUN-RECEIPT | 旧分析重跑会漏记当初请求的引擎和回退原因。 | Y61 已修。区分原始选择、实际拟合和用户改动。44 次旧分析重跑的 149 份结果文件逐字节一致。 |
| R-EXPORT-WIDE | 脚本执行合并、追加、长宽转换、滞后或差分时，空值会使长整数丢位，回归自检仍可能通过。 | Y64 新导出保留精度或点名拒绝。原 8 例的 6 处差异归零。见[复核][B5]。 |
| R-HONEST-GAP-CS | CS 敏感性区间跨过缺少对照的事件期，变化参照也可能被当作固定参照。另有直接调用把非空的关闭文字当作开启。 | Y65 新分析只对实际请求的敏感性使用版本 2。旧项目按已核实的原计算重跑，8 例文本开关的 24 份结果逐字节相同。见[旧版范围](../evaluations/2026-12-30-v192-integrity-release-notes-draft.md)。 |
| R-RECODE-TYPES | 真假值的显示与规则不一致，复制值、数字标签及精确整数在两条重编码路径间有差异。 | Y66 按实际使用的值确定整列类型。原 9 例的 6 处差异归零。旧计划按原版本执行，未切换计算引擎。 |
| R-DERIVATIVE-READOUT | 平均导数在部分读取路径只剩变量名，旧开发版一次不可识别拟合还写入非有限数值。 | Y56、Y61 已修。先检查可识别性。读取完整导数并说明单位，无法算时点名原因。拒绝无效的旧 JSON，保留原件。 |
| R-IRLS-TERMINAL-WEIGHTS | 带暴露量的泊松在最后一次更新前的权重上计算标准误。 | Y61 已修。新拟合在最终参数处计算信息矩阵，独立核对系数、标准误、导数和区间。 |
| R-COMPARISON-EFFECT-TARGET | 并排比较把不同人群的效应列在同一行，部分文件还没说明样本数的单位。 | Y63 已修。按效应定义分行，注明单位数、记录行数，证据不足时保持未知。方法说明随屏幕宽度换行。 |
| R-START-UNINDEXED-RUN | 新项目首次分析失败、没有成功结果时，Home 仍提示有一份早于索引功能的旧分析。 | 待单独处理。根据实际运行状态和索引证据计数，区分首次失败、无索引的旧结果和已建立索引的结果。见[复现](../evaluations/2026-12-29-v192-results.md#y63)。 |
| R-RELEASED-UNDEFINED | 已发布的版本会报出没有意义的数字：分离数据上的泊松（含零膨胀），以及逐个剔除法、BRR 把算不出的系数当作 0。v1.9.2 的新分析已拒绝，见[结果](../evaluations/2026-12-28-v192-undefined-estimates.md) | 已写入[未发布的说明草稿](../evaluations/2026-12-28-v192-release-notes-draft.md)。其中区分了正式分析忽略设计和直接调用重拟合引擎。 |
| R-SA-V1-RELEASED | 旧算法可能漏用从未处理的对照。40 个标签复现，最早 v1.5.8。 | 旧结果照读。核对提醒已写入[发版草稿](../../releases/v1.9.2-release-notes.md)，正式发布时保留。 |
| R-FE-DUMMY-ABSORBED | `run_fixed_effects` 给被固定效应完全吸收的变量报系数和标准误；产品没有调用它，见[结果](../evaluations/2026-12-28-v192-did-identification.md) | 删掉这个函数，或在接入前像 OLS 那样列出 `not_identified_terms` |
| R-PLAN-APPROVED | 审核模式下批准计划后什么都不会开始，界面也没说下一步；真实测试里要再输入“执行” | 建议批准后显示 Run 按钮，按计划逐步弹确认卡；这改变批准之后的流程，需用户决定，见[结果][B1] |
| R-LOAD-TESTS | `test_legacy_graph_does_not_block_on_plotting_import` 限 5 秒，机器忙时会超时；`test_abort_parallel_reads_settles_all_intents_without_another_model_call` 已改为等事件（2026-12-26） | 比较相对耗时，断言不放宽 |
| R-CLOSED-NOTICE | 计划已 1/1，下面仍提示“步骤已运行，以下产出还没有对应到结果”；属实，但两轮真实测试里都容易误读成没做完 | 按计划是否已结束改写或收起这条提示，核对结论不变，见[结果][B1] |
| R-NO-PLAN-NOTICE | 只问一个数、没有存计划时，仍显示 “Not verified · 1: No analysis plan is saved” | 问题没有要求多步分析时不提示 |
| R-HISTORY-PLACEHOLDER | 历史里仍有一处软件文字放在模型的角色下（`compaction.model_history_message` 的占位句），1,007 份旧记录里被模型照抄过 2 次；与缺陷 18 同类 | 改成软件单独发的消息；`first_unseen_result` 依赖现在的位置，需一起改 |
| R-REPLACED-READERS | `agent/startup_recovery.py`、`agent/conversation_organizer.py`、`services/extensions.py` 也不加锁读会被替换的文件，还没核对是否有缺陷 13 的问题 | 用 Y02 的读法核对并统一 |
| R-RUN-ID-TYPO | Y89 已核对有结果证据的完整运行号和唯一短编号，错号、冲突或歧义拦截。 | 仅覆盖能绑定到证据的统计表述，不保证自由文本中的所有编号。 |
| R-FOLDED-RESULTS | 模型把完整结果和下一步的提议写在同一条消息里时，结果被收进“Worked”折叠区；不展开就看不到，见[结果][B1] | 折叠区里的结果正文在有后续待确认步骤时仍显示 |
| R-PLAN-SCOPE | 人只要求一步，模型却把计划声明成“完整分析”，软件就继续要求敏感性分析和报告，见[结果][B1] | 声明的范围超出原话时按原话核对，或让人在计划里看到并确认这个范围 |
| R-PREPARED-STOP | 审核模式下模型只备好步骤就停下，口头说“请您确认”，界面上却没有卡片可点，见[结果][B1] | 对已备好、未提交的步骤直接给出 Run |
| R-PLAN-PARTIAL | 一个多步流程里只有一步失败时，已经跑完的步骤在计划里也显示失败；失败回执里没有各步的状态，见[结果][B1] | 先给失败的流程也登记并核验每一步的结果，再按步记账 |
| R-PLAN-APPROVED-REDO | 计划已批准、那一步失败后，人确认换设置重做并成功，计划仍显示失败；属实（批准的设置确实没跑成），但容易误读，见[结果][B1] | 显示“批准的设置失败，另一设置已完成”，不改授权；和 R-PLAN-APPROVED 一起决定 |
| R-CATEGORY-LABELS | 中文类别放进 `categorical` 时，生成的虚拟变量列名撞在一起，被拒绝且说明看不懂；直接作文字自变量可用 | 和 R-NATIVE-HEADERS 一起处理 |
| R-FIGURE-GLYPHS | 图里的中文标签显示成方框 | 给绘图选用带中文字形的系统字体 |
| R-RESULT-POINTS | Y89 对有概率差声明的 1.19 个百分点及 95% 区间 1.03–1.35 pp 已核对英文与中文用例。 | 旧回答约 25 处未逐条重验，缺少单位声明的结果仍待核查。 |
| R-NUMBER-SOURCES | Y79、Y89 已核对能定位的检验、条件、单位、统计行、运行号与结论。 | 未改模型指令，出处覆盖率和真实表现待另行授权。见[原例](../evaluations/2026-12-26-v192-number-sources.md)。 |
| R-PERCENT-UNIT | “8.6 percent (s.e. 2.2)”里没写百分号的标准误被当成没有出处 | 能对上同一结果行时已修（2026-12-26），见[评测](../evaluations/2026-12-26-v192-number-sources.md) |
| R-TOOL-TEXT | 模型偶尔把工具调用的内部标记写进正文，软件原样显示，那次调用也没有执行；26,730 条旧消息里有 2 条，见[结果][B1] | 识别“控制标记”这一类写法，不显示给人，并告诉模型这次调用没有执行；原文留在记录里 |
| R-SERIAL-DISPATCH | 离线双进程测试在 Y64–Y66 第二次整批测得 1.984332 秒，要求至少 1.99 秒。单测通过。模拟登记后暂停 50 毫秒，登记间隔 2.011 秒，模拟发送间隔 1.959 秒。未联网。 | Y69 已修。区分登记与调用，重启后仍按较晚的时点等待。3 组模拟双进程均相隔至少 2 秒，阈值未改。保留原失败和 `Y65-serial-delay.log`，见[复核][B3]。 |
| R-SA-HONEST-SPAN | 主线 Sun–Abraham 方法 2 在检查事件期时展开整个跨度。240 行、9 个可估计时期，缺第 3 至 512 期就逐个列出 510 个编号。会正确拒绝区间，极大跨度可能用尽内存。见 Y65 的 `Y65-gap-extent.log`。 | Y68 已修。比较实际相邻时期，短缺口保留明细，长缺口报首尾，旧诊断按摘要保留。该检查始于 `b0efd3cc1`，阶段版没有这段内存风险。见[复核][B3]。 |
| R-INTEGER-FALLBACK | 2026-12-30 的 Y64 核查发现，在本机模拟未构建原生组件，NumPy 备用读法会把超范围小数转回整数上限，误判为原值。用只有一个编号的副表左连接主表两行，有符号、无符号 64 位上限各多 1。本机实际启用的原生路径均正确。新脚本另行检查范围。缺失码处理也会触发。v1.8.9 至 v1.9.1 的 7 个标签会直接舍入，v1.9.2.1 及修正前主线模拟无原生组件时仍会改动两个上限。文本和可空整数对照均保留原值 | Y67 已修。转换回整数前先查范围，按块检查掩码、跨步与可空列。旧版本按原规则重跑。见[最初核查][B5]和[实测][B3]。 |
| R-INTEGER-MISSING-EXPORT | 一个长缺失码可能同时剔除相邻编号。直接导出数据时整数或值标签也可能被舍入，历史影响始于 v1.8.9。 | Y67 已修。按原值匹配，确认列和标签均可保留后写出。合成样例新分析保留 37 行，旧规则 36 行。变量页用同一次读取取得标签和原规则，20 个字符的缺失码可完整显示。见[用户核查说明](../../releases/v1.9.2-release-notes.md)。 |
| R-HONEST-UNEVEN | 整数时期齐全时，额外的半期仍会让不等距估计得到两种区间。主表还会遗漏不能计算的原因。 | Y68 已修。拒绝不等距或重复时期的区间，保留主效应，表格和报告说明原因。见[复核][B3]。 |
| R-DISPATCH-STOP | 登记后到传输前出现停止信号或请求身份变化时，初次检查会过期。 | Y69 已修。实际调用前重新核验，独立恢复记录同样检查，保留未核销记录。见[离线核查][B3]。 |
| R-P-UNDERFLOW | 双侧 z、t、Log-rank、组合、边际效应、联合检验、分组与多重比较中出现舍入为零、过早合并组别、缺组和参照分布失准。 | Y90 检查了本批的组别、变异、秩、并列和概率。按所选方法直接核对上尾，有对数证据才报上界。未查过的分布仍需独立核对。 |
| R-REPEATED-AXES | v1.8.8 至阶段版选列调用 Friedman 时人数和条件数颠倒，秩和相等例误报 p = 0.000526。 | Y90 新规则保留配对方向，按完整行、条件和并列核对，复算 p = 1。旧结果需自查。 |
| R-STEP-POLICY | 本批新增统计规则只写入执行记录，审批与结果失配，未发布。 | Y89、Y90 新检验在计划入口确定版本，核对人工修改、审批、执行和回答，不升级旧步骤。 |
| R-WORKFLOW-RECEIPT | 旧工作流读取端可能接受一同替换的数字与索引。v1.9.1 和阶段版的工具变量置信集端点已用合成副本复现。 | Y89 核对独立的执行记录、来源、内容与方法，报告和诊断分开验证。无原始记录的历史项目须独立复核。见[历史范围](../../releases/v1.9.2-release-notes.md)。 |
| R-EXPORT-SCALE | Y91 已核查 3 种语言的平移、缩放、联合检验和小概率自检。 | 对无法精确读入的路径明确拒绝。R 的 Parquet 另见下一项。 |
| R-EXPORT-R-DATES | Y78 统一按时间类型复现。DTA 已在四时区验过。 | R 缺 arrow，Parquet 的真实执行仍待核查。不得用 DTA 通过替代。 |
| R-RUST-CONNECT | 数据操作和统计内核尚未全部接入默认路径。Y66 按[已定规则](../evaluations/2026-12-28-v192-rust-connection-decisions.md)对齐了数值列配文本数字、复制布尔值、文本整数配超长标签三项，未切换引擎。另有日期时间列，现用路径可以复制为文本，备用匹配器明确拒绝 | 接入前先核日期等特殊列的值、类型和拒绝范围，再按性能规则测量。保留版本 1 的处理。见[原对照](../evaluations/2026-12-24-v192-rust-migration.md)和[Y66 核查][B5] |
| R-HANDOFF-CLOSE | 2026-12-27 的两份清单（Y19–Y21、Y22）检查没有清零：23 条和 3 条，全是登记顺序的问题，没有代码、测试或禁改路径的问题。第一份没收口就开了第二份；结果报告没列进 `evidence_only_paths`，写报告后日志就被判过期；合入的 Rust 提交用的是它自己的任务号；记录提交 `c45f28c78` 漏写任务号，不改写历史所以保留。全套在 `34d5e222a` 上通过，之后只改过文档 | 保留原有记录。2026-12-30 对 31 份旧 Y 清单按最后登记提交复查，13 份涉及 15 条仍有归属或定义问题。其中 9 条的日志只隔了清单或文档变更，5 条还隔了代码或测试变更，1 条的实现早于清单。先登记再实现，分批独立收口，清单定义变化须留新依据。不得重写旧提交或覆盖旧证据。旧日志与本批 1,632 个相关测试的结果分开看。见[复查](../evaluations/2026-12-29-v192-results.md#旧清单的范围)。 |
| R-SUITE-CRASH | 2026-12-27 第一次全套里，一个后端分片在 Python 回收内存时段错误（第 431 项之后）。同序重跑、内存检查模式重跑、整套重跑都没有再现；原因不明。日志和崩溃报告在 `local/handoff/2026-12-27-v192-silent-data-errors/Y15/crash/` | 再出现时先比对崩溃报告，用同一文件顺序定位 |
| R-NATIVE-HEADERS | 清洗后的列名只能用英文字母、数字和下划线，中文表头变成 `column_2`，原名只作标签；统计检验表仍显示列名 | 保留原文列名需要新的列名规则版本，会改变新分析的列名，需用户决定；检验表可先显示标签 |
| R-QUESTION-SHAPED | `numeric_grounding_contrasts.py` 的 `_NAMED_SAMPLE`、`_REPEATED_EVENT` 贴近评测题 068、054 的问法 | 按结果行核对还不能取代它们；有通用规则后删除 |
| R-AGENT-REOPEN | 打开过已保存的会话后收起 Agent，从设置返回或刷新页面时它会再次展开，因为网址里带着会话 | 只在链接首次打开时展开，之后按用户的收起状态 |
| R-ARTIFACT-READS | dirty_data 用 16 次 inspect_operation_artifact 逐个读结果 | 并入第 4 项往返削减：一次读取返回操作的全部结果摘要 |
| R-LOOP-SPLIT | 旧审计 R223 中纯为拆文件的主循环重构（AgentCore、WorkbenchOrchestrator 按请求、审批、执行、停止、重试、收尾拆模块）。写入者唯一的部分已并入 2026-12-18 清单 R305 | R305 完成后再看是否还值得做；只在能删代码时做 |

## 0.0（旧）v1.9.1 已发布（2026-11-20）

[v1.9.1 发布、交接与快照](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L42-L47)

### 0.0.1 v1.9.1 遗留（新增）

| ID | 级别 | 内容 | 现状 / 建议 |
|---|---|---|---|
| V191-M5-FORMAL | P | 正式评测未跑：开发集 198 位置（Ask/Auto 各 99）、pass³ 18 情境、留出 21 题（只跑一次）、外部（BLADE、DiscoveryBench、红牌、Huntington-Klein）、Agent 论文复现、消融 | v1.9.2 第一个里程碑；夜间自动循环分批跑；正式准入要求空闲 ≥ 25 GiB |
| V191-NUDGE-ZERO | P | 安全底线“用户需要说继续 0”未达（哨兵见完成报告） | 列为 v1.9.2 硬门，用夜间哨兵集测 |
| V191-PROMPT-SIZE | P | 每任务 prompt 中位远超 ≤300k；未命中缓存中位超 ≤60k | 历史压缩、工具定义瘦身；以录制回放量化后再真跑 |
| V191-REFUSALS | P | 工具被拒率 QRData 哨兵 11.5%（门槛 ≤3%），参数格式错误为主 | 逐类做可执行纠错提示；每类一条回归测试 |
| V191-PLAN-BINDING-FRICTION | W | Ask 模式下“提案须绑定到计划中未完成步骤”的规则让模型多写 `proposal_ref` 等字段，产生额外拒绝 | 由服务端绑定，不要求模型传引用 |
| V191-RESOURCE-UNDECIDED | W | 面板与可选 IV 的 footprint 比值置信区间跨过 1.05（未判定，非退步） | 下一版加 tracemalloc 峰值与写盘字节两项确定性硬门；空闲机器夜间测 |
| V191-FINISH-REQUEST | W | 具体问题的完成恢复靠措辞判断“要做完” | 改为服务端直接绑定计算结果，不经模型往返 |
| V191-NO-MODE-BUDGET | W | 不带执行模式、等待额度 300 s 时首个请求被拒（直接 API） | 无模式预算高于最大等待额度 |
| V191-FIGURE-SMALL-CELLS | W | 图表摘要单观测段即该行，无小样本抑制；ARMA-GARCH 前端图表包未按图分类 | 外发分类补齐 |
| V191-STRUCTURE-AUDIT | W | 结构审查开放项：临时兼容转发、旧提案入口、`agent/` 经 `_read_artifacts_index` 读产物索引 | 见 `evaluations/2026-11-17-v1.9.1-structure-audit.md` |
| V191-PRIVATE-IMPORTS | W | 跨包导入下划线名字 547 处（lint 基线只拦新增） | 逐包导出公共名字，基线只降 |
| V191-HANDOFF-CHECK | W | `handoff_check.py` 只在执行前读 HEAD 与 clean；判据扫描整份日志且未核对命令 | 复用 gate 的起止树摘要，绑定清单允许的命令 |
| V191-MANUAL-LONG-CANCEL | W | 原生长计算中断（同步合同阶段）未达 ≤1 s | 可取消分块或受控 worker 边界 |
| V191-COMMENT-DEBT | W | 老代码约 4,181 行注释 | 单独成批 |
| V191-OS-NOTIFY | U | 关窗后的系统通知可见性未在真机验证（M2 #18） | 真机场景一起验 |

## 0.0（旧）v1.9.0 已发布（2026-10-14）

[v1.9.0 发布、交接与快照](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L70-L75)

### 0.0.1 v1.9.0 遗留（新增）

| ID | 级别 | 内容 | 现状 / 建议 |
|---|---|---|---|
| V190-OLS-HC3 | P | HC3 已在 v1.9.2 接入并成为新 OLS 分析的默认；HC0、HC2 仍没有，面板与 IV 也没有 HC2/HC3 | 有人需要时再补，做法同 HC3：先对照 R/Stata |
| V190-COMPACT-SPLIT-TURN | W | 单个回合本身超过窗口且之前无可切分提问时无法压缩 | 参照 pi 拆分回合、两段摘要合并 |
| V190-AGENT-STEER-UI | U | core 已有 steer/follow_up 队列，界面未接；无执行计划显示 | 接入界面 |
| V190-REPORT-DRAFT-SIZE | W | 手写报告草稿接口一次 736 kB（证据重复来源） | 改数据格式时一并处理 |

## 0.0（旧）v1.8.12 已发布（2026-10-08）

[v1.8.12 发布、验收与两条后续开发线](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L87-L100)

> v1.8.11 的逐提交历史含 Stata 许可证值，只保留在本机 `refs/private/v1.8.11-full-history`；`.git/hooks/pre-push` 拒绝推送。

### 0.3 延续项

| ID | 级别 | 内容 | 现状 / 建议 | 来源 |
|---|---|---|---|---|
| V191-FAST-OLS-PANEL | P | OLS 和面板固定效应的快速原生估计仍为原型 | 独立补齐数值、默认路径兼容性、资源验收和产品入口后再接入 | v1.9.1 收尾第 1 步 |
| V191-COMMENT-DEBT | P | 老代码约 4181 行 `#` 注释，很多是“哪一题暴露了哪个缺陷”的留痕；用户要求代码不靠注释也能看懂、正确性由测试保证 | 2026-11-03 用户决定：新代码起尽量用更好的命名或补测试代替注释，docstring 保留，不设硬性禁令；老代码单独成批优化：逐文件把解释性注释换成命名或测试，缺陷来源移进对应回归测试的名字/docstring，改完跑完整测试 | v1.9.1 对话 2026-11-03 |
| V1811-DARK-PANEL-CONTRAST | P | 深色主题的 ios-group 面板仍用固定白底，文字对比度不足；浅色/跟随系统浅色可读 | 原有问题，本轮未修改样式；发版前修复并浏览器验收，或保留本项且在发布说明列出限制 | 第 6 步①②审核；handoffs/2026-10-04-v1.8.11-step6-review-feedback.md；devline inherited_dark_result_panel_contrast |
| V1810-FOCUS-REMAINING | P | 方案、报告两种焦点已登记未接页面；空白画布的项目 Agent 仍只读；焦点标签未移到输入框上方 | 界面重做那一版 | 第 8 步 |
| V1810-KERNEL-CAP | D | 完整协方差上限从 500 降到 300 个参数（500 个约 4.8 MB > 2 MB 预算） | 需要更多参数时改为压缩存储或按需计算 | 第 1 步 |
| V1810-MI-COMBOS | P | 合并结果上的后估计（D1）；多重插补与抽样设计或按组执行同用 | 现在明确拒绝 | 第 5、7 步 |
| V1810-HAC-MORE | P | HAC 与聚类同用（Driscoll–Kraay）、其他族的 HAC | 现在明确拒绝 | 第 6 步 |
| V1810-SURVEY-NODE-HASH | 观察 | 抽样设计字段（含 `survey_df`）不进节点哈希表单，只进运行输入 | 增量缓存目前只用于插补恢复，暂无影响；扩大缓存前要补 | 自由度惯例实现时发现 |

### 0.4 v1.8.12 输入：v1.8.11 发版后自检（2026-10-07）

> 每一项的归属版本与完成标准：v1.8.12 时见 `archive/handoff/2026-10-07-v1.8.12-kickoff.md`；v1.8.13 起见 `handoffs/2026-10-08-v1.8.13-and-v1.9.0-kickoff.md`，以最新交接为准。

| ID | 级别 | 内容 | 现状 / 建议 | 来源 |
|---|---|---|---|---|
| V1812-SESSION-TOKEN | P1 | 本地 API 会话令牌（纵深防御） | 用户决定 v1.8.12 不做；后端改为非回环监听、打包发布或多用户时与 V1812-LINUX 同批做 | v1.8.12 objective 评审 |
| V1812-GRAPH-CONTROL-KINDS | P1 | 图谱操作面板对 column / integer / number / object / json 控件只读（有序/多项 logit、Cox、LMM、分位数回归、ARMA-GARCH、ETS 的这些参数需回运行表单改） | **用户 2026-10-08 确定随 v1.9.0 界面重做**补就地编辑；种类已由生成的 `ControlKind` 约束 | v1.8.12 第 4 步 GAP |
| V1812-TYPES-FOLLOWUPS | P3 | ARMA-GARCH 变换 id 在 4 处重复；数据操作 `diff_ref` 各操作结构未声明；`notebook/contracts.ts` 解析后类型未与生成类型做编译期一致性断言 | 逐项收敛到单一来源 | v1.8.12 第 4 步 REVIEW |
| V1813-CLI-DATA-OPS | P2 | CLI 还没有数据操作子命令（subset、recode、merge、reshape 等） | v1.8.13：仿照 `postestimation` 从数据操作合同生成子命令，经同一数据操作服务执行 | v1.8.12 第 5 步 |
| V1813-GATE-LOCK-GLOBAL | P2 | gate 锁文件按目录名区分（`${TMPDIR}/workbench-gate-<目录名>.lock`），并行的两个工作目录可能同时跑 gate，曾出现内存到 40G | 改为整机唯一的锁；在此之前按交接文件人工错开 | 2026-10-08 写 v1.8.13 / v1.9.0 交接时发现 |
| V1812-NB1-R-EXPORT | P3 | NB1（常数离散）原生脚本导出只有 Stata / Python，R 保持 Workbench 结果侧车 | 需要 R 的参照级 NB1 实现，并先对 Stata `nbreg, dispersion(constant)` 验证；否则维持现状 | v1.8.12 第 5 步 |
| V1812-AGENT-GOD-FILES | P1 | 大文件转移到 Agent 层：`context_tools.py` 5445、`workflow_contracts.py` 4165、`notebook/service.py` 4129 行 | `context_tools` 按工具类别拆分转 v1.8.13 必做；模型族合同已在第 6 步分离（`workflow_contracts.py` 4165 → 3207 行） | v1.6.2 外部评价 #1 |
| V1812-FAMILY-LITERAL-DOWN | P2 | v1.8.12 第 7 步已从 165 降到 119（合同表声明移入 `contracts/model/` 26 处；Notebook 产物词表改由合同推导，真正去重 20 处）。剩余 119 处中 45 处是草稿节点 id（`model_1`、`table_1` 等），正则误计；真正的族名分支 74 处；`runner.py` 15 个 `run_*` 与估计阶段 14 个 `_fit_*` 仍与声明式模型包并存 | v1.8.13：先修正则（排除节点 id），按 74 重定基线，再每版定下降目标、逐步迁入模型包（`evaluations/2026-10-08-v1.8.12-family-literal-down.md`） | v1.6.2 外部评价 #2 |
| V1812-LINUX | P1 | 仅 macOS 验证；LMM 依赖 macOS 原生隔离 | 明确目标平台；Linux 隔离方案与 CI | 已知门槛 |
| V1811-LMM-REMAINING | P2 | LMM 的 ML 似然比检验与边际效应无对照；结果卡片只显示组 × 时间交互项；分类项名暴露公式原文 | 补对照后开放；卡片随 v1.9.0；项名映射为可读名（v1.8.13，用户 2026-10-08 确定） | v1.8.11 |
| V1811-SUITE-DURATION | P2 | 后端测试 18:39 / 预算 20:09，余量小；`honest_did` 纯计算约 95 s | gate 一律记录耗时；需要时优化 LP 求解 | 发版 gate |
| V1811-FRONTEND-CSS | P2 | 6 个全局 CSS 共 5471 行、139 处写死颜色（深色模式欠账根源）、931 处内联样式 | 随 v1.9.0：主题变量 + 组件级样式 | v1.6.2 外部评价 #4 |

---

## 0.0（旧）v1.8.9 状态与延后清单（2026-09-27）

[v1.8.9 发布、验收与历史](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L139-L146)

### 0.2 v1.8.9 延后与未实现

优先级：**F** = 地基（加复杂模型之前先做），**P** = 对标 SPSS/Stata 日常能力，**E** = 扩展能力，**D** = 待用户决定。

| ID | 级别 | 内容 | 为什么延后 / 建议做法 | 来源 |
|---|---|---|---|---|
| V189-POSTEST-REGISTRY | F | 后估计扩到其余模型族：IV、面板、DID、混合效应、GLM（binomial/poisson/negbin）；之后有序、多项、负二项（nbreg） | v1.8.10 已对 OLS/logit/probit/Poisson 开放（按接口读推断核心，R 对照）；其余族的对照数据已由 Codex 工单 B 准备，见 §0.3 | v1.8.10 → v1.8.11 |
| V189-TYPED-STEP-BINDING | F | 工作流步骤输出统一类型化绑定、唯一 runtime admission | 目前只有 `produced_dataset` 与 `model_branches` 可跨恢复消费，已够用；随 RESULT-ENVELOPE 再评估 | Codex Workflow Truth Task 1/2A |
| V189-ORDER-BY | P | 依赖行序的操作显式带排序键（去重保留 first/last 加 `order_by`；滞后已由 `data.tsset` 定序）；导出增加“按变量排序” | 统计结果与行序无关，单独的“排序节点”价值低；Data View 已支持浏览排序 | objective 第 6 步 |
| V189-DATA-UI-GAPS | P | aggregate / lag / tsset 的界面入口；数据集级权重（WEIGHT BY）；批量重编码；面板里分组 summarize detail；Data View 单元格编辑（如做，须生成节点） | 目前这些只能经 Agent 或建模时指定 | Codex Data Consumer |
| V189-SURVEY-FAMILIES | P | 复杂抽样推广到有序、多项、负二项、Cox、分位数等 | 现仅 OLS/logit/probit/Poisson | v1.8.7 限制 |
| V189-SCRIPT-EXPORT | P | 可复现脚本导出（由血缘生成可重跑的脚本，对标 do-file / syntax） | 对 Stata 用户比新模型更实际；提前到 v1.8.11（用户 2026-10-04 决定） | 新 |
| V189-PUBLICATION-TABLES | P | 出版级表格 / Custom Tables 式可配置结果表 | 读结果信封；v1.8.10 信封已稳定，排期待定 | Codex P2/P3 |
| V189-CLASSIFICATION-ML | E | 分类 ML：先 logistic + random forest 两个 adapter，严格 CV、校准、模型比较、调参；再树模型/提升/神经网络、解释性 | 现仅回归预测（固定参数的 Lasso/Ridge/RF 回归）；计划 v1.8.11，按 Codex 计划精简 | Codex P1 Classification |
| V189-P2-FAMILIES | E | GEE/GLMM → Tobit/AFT/竞争风险 → SEM/CFA → RDD/动态面板 → 贝叶斯/空间回归/状态空间 | 均未实现（代码中已确认）；每个经 MODEL-ACCEPTANCE-KIT | Codex P2 |
| V189-QUANT | E | 量化研究与策略验证平台（Quant Research Pack，先做 Level 1 因子研究最小闭环） | 路线与前置依赖见 `roadmap/2026-09-27-quant-research-direction.md`；已定：个人研究者；数据先用 FRED/ALFRED + Ken French（免费），个股因子再接 EDGAR + 免费行情 | 用户 |
| V189-GRAPH-SCALE | F | 图的可扩展：集合节点（ExperimentSet/FactorSet/ParameterSweep）、trial 晋升制、有界投影 API（分页、单视图上限、`VIEW_TOO_LARGE`）、折叠与聚焦 | `GET /graph` 现一次返回全项目森林；影响持久化模型，需先于大规模参数搜索 | Quant 设计 |
| V189-AGENT-COMPILER-IR | E | Plan IR / PortType / 两阶段发现 | 不采纳；仅当组合错误在真机评测中复现时重评 | Codex Agent Compiler |
| V189-AUTO-TESTS-DISCLOSURE | D | 每次 run 自动计算的证据矩阵检验（t、卡方、相关…）目前不计入“分析路径”的检验数 | 要不要计入，是披露口径问题 | 新 |
| V189-LOCAL-MODEL | D | 离线本地模型：作为服务商选项（Ollama/LM Studio），不打包、不分流；上线前用评测脚本测成功率 | 等用户定方向 | 用户 |
| V189-MODEL-LIST-AUTODETECT | D | 服务商模型列表自动刷新（后端已有 `/llm/providers/{id}/models/refresh`），保留手填；去掉写死的版本名 | 等用户定方向 | 用户 |
| V189-PROVIDER-FAILOVER | D | 主服务商连续失败时切备用服务商（需用户显式开启：数据会发往另一家） | 等用户定方向 | 新 |
| V189-EVIDENCE-TRUST-TESTS | P | 结果防伪造测试：按现行可信边界验证来源（服务端身份/来源/摘要），而不是“所有旧结果不可显示” | Codex 8/19 的两份测试（`archive/stash/b065b0bd-…`）只凭 mock 名字判断，且与 v1.8.9 的展示行为冲突，不恢复原断言 | Codex 核查 |
| V189-CLASSIFICATION-SEARCH-REF | E | v1.8.11 分类 ML 参考 Codex 的分类搜索 objective（OOF 选择、holdout 封存、预算与参数校验） | 在 `archive/leftovers/main-codex-v1.8.9-program` 的 `docs/superpowers/objectives/2026-08-21-v1.8.9-classification-search-objective.md`；实现在 `archive/v1.8.9-codex-wip` | Codex 核查 |
| V189-V173-HARNESS-REF | 参考 | v1.7.3 评测 collector / strict runner 的 6 处未提交加固（selector 失败清理、隐藏 index flag 检查、fork/execve 防护、冻结执行器缺失拒绝启动） | `archive/leftovers/v173-evaluation-harness`；该 collector 当时处于阻塞状态，不直接并入 | Codex 核查 |
| V189-LIVE-EVAL-FULL | ✅ | 全量真机评测（32 条 × 3）88/96，失败例重跑 24/24；反脆弱轮见评测文档 | 2026-09-27/28 完成 | 新 |
| V189-AGENT-TURN-BUDGET | 观察 | Agent 单轮 120 s 上限与慢服务商 + 重试的关系 | 流静默已限 30 s；若仍常超时再调预算 | 新 |

## 0. 一句话结论

[v1.8.6 与 v1.8.7 当时的版本定位](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L177-L188)

北极星不是"更自主的 Agent"，而是**认知自主性高、操作自主性分级**：
理解/检查/设计/生成备选可以高度自主；改图、装依赖、跑新算法、产出正式数值
必须走 typed → validate → confirm → execute → verify → commit。

> 三条系统不变量（roadmap §1，任何版本不得违反）：
> 没有类型的内容可以解释、不能执行；没有验证的实现可以实验、不能产出正式数字；
> 没有 lineage 的结果可以预览、不能成为 Workbench 结论。

> NL proposal 当前只开放 `data.columns.cast`；单列 `data.column.cast` 与 `code.execute` 保持 NL 关闭。
> P-SBX2、P-CE1 和 honest-DiD 性能优化仍是独立后续债。

> NL proposal 当前只开放 `data.columns.cast`；单列 `data.column.cast` 与 `code.execute` 保持 NL 关闭。
> P-SBX2、P-CE1 和 honest-DiD 性能优化仍是独立后续债，不自动并入 v1.7.3。

## 0.1 当前版本状态（2026-08-04）

[v1.7.1 至 v1.8.0 发布记录](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L205-L210)

  联合含 MA 的 ARCH/GARCH MLE 仍不属于本版，按 `V1.8-JOINT-ARMA-GARCH-MLE` 单独立项；
  当前一律 `REFERENCE_SEMANTICS = "directional_or_workflow_regression"`，不得称为 Stata 数值复现。
[v1.8.1 至 v1.8.7 发布和交接记录](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L213-L226)

---

## 1. 债务扁平优先级总表（跨三文档索引，一处看全）

> 「详情」列：`§2-x` = 本文件下方展开；`arch:Dn` = `roadmap/architecture-debt.md`；
> `roadmap` = `roadmap/2026-07-01-unified-graph-workbench-roadmap.md`；`roadmap G*` = `roadmap/2026-07-15-graph-scale-artifact-ai-terminal-directions.md`；
> `handoff §5.x` = archived `archive/handoff/v1.6.8-graph-native-genesis-handoff.md`。
> 「阻塞」= 是否阻塞用户正常使用（非验收阻塞）。

| 优先级 | ID | 债务（一句话） | 类别 | 修法 / 下一步 | 阻塞 | 详情 |
|---|---|---|---|---|---|---|
| 已清 | V1.7.3-R、V1.7.3-LMM-LOCAL | 报告与本机混合模型 | — | — | 否 | [原始记录](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L238-L239) |
| 🔵 事件触发 | C2-HOSTILE-EXTENSIONS | 敌对插件、第三方模型包或外部候选代码的冻结执行与独立认证 | 长期安全边界 | 只有产品出现对应信任边界时，从新威胁模型和目标宿主重新立项 | 否 | `roadmap/architecture-debt.md#d7-敌对扩展第三方模型包的冻结执行边界未来需求当前不实现` |
| 🟢 下一版本 | V1.8-TS-C1 | Time Series Diagnostics：先锁 Facts/Assessment/Advisory 合同、统一“结论不充分”与条件化建议；不注册运行时能力 | 合同冲刺 | C1 锁定后再从同一提交并行创建 Pack、Agent、UI、Evaluation；预测另列后续工作包 | 否 | `archive/plans/2026-07-19-time-series-diagnostics-c1-contract-lock-plan.md` |
| 🟢 主线 | V1.8.1-NOTEBOOK | Agent Notebook（Graph 的叙事视图）+ 选中文本四类操作；备选方案存为带上下文指纹的 typed proposal，不预建空分支 | 主线 | 见 `archive/specs/2026-07-22-v1.8.1-agent-notebook-analysis-option.md` | 否 | roadmap §2 |
| 🟡 横向基础 | V1.8.2-EVAL | 评测工装：已知真值、参考实现对照、错误注入、lineage 检查、结论忠实度、proposal replay | 测试基建 | **必须照"实现与测试合谋"这一失败模式设计**：fixture 一律从真实持久化响应提取，禁止手写；replay 之外须含真 provider 探索性运行 | 否 | roadmap §3 |
| 🟡 后续模型核心 | V1.8.2-JOINT-ARMA-GARCH-MLE | 含 MA 的 ARMA(p,q)-ARCH/GARCH 目前顺序估计，无法对齐 Stata 联合条件 MLE 与联合 IC。**但联合估计只在联合设定正确时更有效**；设定有误时误差会沿似然传遍所有参数，顺序估计反而更稳健（有限信息 vs 全信息） | 独立估计核心 | 冻结版本化 Stata oracle 做 parity；**同时交付 typed recommendation**（当前建议/原因/升级条件/预期收益/额外风险），由 Agent 依方差诊断给出建议而非直接切换估计器 | 否（若不宣称数值复现） | §2-V1.8.2-JOINT-ARMA-GARCH-MLE |
| 🟡 基础设施 | ARTIFACT-SCHEMA-REGISTRY | artifact 不声明 payload 符合哪个 schema 版本（`register_artifact` 只有 `artifact_id`/`artifact_type`/`step`）。v1.8.1 已按 DEC-ART-001 明确排除，**不得声称已校验** | 契约基建 | schema registry + 命名版本规则 + producer 声明 + validator + 兼容性判定 + 旧 artifact 迁移 + 消费者版本协商；表格/模型对象/图形元数据 payload 规则各异 | 否 | spec §5、DEC-ART-FUTURE-001 |
| 🔵 待立项 | V1.8.3-CAPABILITY-EXT | Agent 提议扩展能力（依赖或自研）；**运行时禁止任意安装**。缺一层判据：无 oracle 时如何验证 | 能力扩展 | 分层判据：有 oracle→逐元素对照；无 oracle 但有可推导性质→性质/模拟回收检验；两者皆无→**只能停在 experimental，永不升 verified**。⛔ **被 `ARTIFACT-SCHEMA-REGISTRY` 阻塞晋升 verified**：只知道"它产出一个 table"不足以信任外部 Adapter 的产物 | 否 | roadmap §4 |
| 已清 | V1.8.5-TYPED-MEMORY | 分级记忆 | — | — | 否 | [原始记录](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L247-L247) |
| 🟠 本版遗留 | V1.8.4-OPEN | v1.8.4 仅剩 **2 条** open：`notebook_load_not_found`（legacy fixture 走加载/编译路径未复现原故障）、`chain_agent_proposal_upstream_error`（provider 上游故障未取得可归因复现）。2026-07-31 重开的 6 条已完成第二轮核验：5 条核实为 baseline `6607c2d` 已满足（带 commit:file:line 引用），`proposal_ready_budget_terminal_error` 原诊断不复现，记 not_applicable；**均不计为 v1.8.4 交付**。 | Agent/Notebook | 两条都不猜根因：legacy 需可确定性复现的 fixture，provider 需可观测的复现窗口 | 否 | `.agent/devlines/v1-8-4-reopened-incident-truth/events.jsonl` |
| 🟠 本版遗留 | V1.8.4-TIMER-EVIDENCE | 规划计时器跨组件重挂的修复仍只有确定性测试证据，无真机复现（需在真实规划调用进行中触发重挂） | 验收证据 | 下次真机 Notebook 验收时顺手构造一次重挂；不要补写为已验收 | 否 | `docs/superpowers/archive/handoff/2026-07-30-v1.8.4-remediation-handoff.md` §未完成 |
| 🟢 v1.8.7 在做 | V1.8.6-SVY-DESIGN | `sampling_weight` fail-closed，`strata`/`PSU` 只存在于错误信息里。复杂抽样调查数据（CGSS/CFPS/CHARLS/NHANES）得不到正确方差估计。**且现有错误信息建议用 `entity_col + covariance=clustered` 代替，这个建议本身是错的**（聚类稳健 SE 忽略分层带来的方差缩减、无设计自由度） | 统计正确性 | v1.8.7 A1：设计方差引擎（Taylor + 重复权重）+ 族按声明接入 | 是（对该类数据） | `archive/specs/2026-08-04-v1.8.7-survey-design-and-measurement-level-design.md` |
| 🟢 v1.8.7 在做 | V1.8.6-ORDINAL-ROUTING | 整数编码量表（李克特 1–4）被判为计数型静默路由到 Poisson；`YKind.ORDINAL` 仅由 ordered Categorical 产生。用户看不出来 | 路由/元数据 | v1.8.7 A2：测量级别声明 + 未声明时显式 advisory + Agent 批量提议。**不改自动路由**（区别在测量方式不在数值，自动跳只会换一批受害者） | 否 | 同上 |
| 🟢 v1.8.7 在做 | V1.8.6-FAMILY-ORACLE | `ordinal_logit` / `multinomial_logit` / `quantile_regression` 仅内部一致性——复核用的 statsmodels 正是执行引擎，等于自己批自己的卷子。`survival_cox` 已对 R 验证但 R 数值硬编码在测试里，无可重跑生成脚本 | 验证等级 | v1.8.7 A3：五个 `.R` 生成脚本 + fixture + 逐位对照，照 `tests/fixtures/{cs_did,dcdh,sa_did,honest_did}/generate_oracle.R` 范式 | 否 | 同上 |
| 🟠 v1.8.8 | V1.8.6-COLUMN-LOOKAHEAD | **列级前视无法检测**。无 availability/provenance 声明时系统判断不了某列是否偷看未来；时序标成 IID 时一个显式未来位移特征可跑出 r²>0.9 而不被拦。`AvailabilitySpecV1` 字段已在，但唯一构造点 `prediction.py:147` 把 `kind`/`validation_status` 硬编码为 `declared`，无列级信息、无校验 | 静默正确性 | 填空不是重建：补生产者与校验；`test_future_shift_leakage_decoy_v186.py` 现钉为已知行为，落地后应收紧为拒绝 | 否 | v1.8.7 设计 §5 明确顺延 |
| 🟡 长期 | V1.8.6-SCOPE-LIMITS | 三条本版未交付项：外部格式（`.dta`/`.sav`）标签自动保留不宣称；数据节点模型桥接只启动数值 OLS；temporal/panel prediction 实际执行未做 | 范围 | 各自按需求单独立项，不打包 | 否 | `docs/releases/v1.8.6-release-notes.md` 已知限制 |
| 🟡 测试 | N2 | 预存 slot-leak race:`test_run_inputs_persisted` 发 run 不等完成 → EventManager 单例 slot 泄漏，反字母序运行会 429 污染后续 run 测试 | 测试卫生（预存，v1.6.10 发现） | 测试收尾 join/await run 或按测试隔离 slot（字母序下不触发，故 gate 一直绿；非回归） | 否 | §2-N2 |
| 🟡 工程 | W1 | draft-execute dedupe 响应 `produced_lineage` 与 fresh execute 不同形 | 后端协议 | 统一响应形状 | 否 | §2-W1 |
| 🟡 工程 | W2 | 全量孤儿 upload/draft GC（项目级后台回收未做） | 后端 | 单独设计 GC；本版只回收 discard 创世链的无引用 upload | 否 | §2-W2 |
| 🟡 同族 | S1 | genesis 全流程 / Playwright smoke 层未建（只有单测 + fake-timer） | 测试 | 建 e2e smoke 层 | 否 | §2-S1 |
| 🟡 同族 | S2 | 全模型族 FE 真机执行 smoke 剩 `panel_ols`/`cs_did`/`sa_did`/`dcdh`/prediction | 测试 | 真数据肉眼确认 5 家族 Genesis 全流程 + drawer 估计方程渲染 | 否 | §2-S2 |
| 🟡 同族 | S3 | 并发 draft-execute 单槽搁浅（`pendingRerunRun` 单槽，B execute 覆盖 A） | 前端状态 | 按 draftId 键控 pending 集合（无数据丢失，reload 可 rehydrate） | 否 | §2-S3 |
| 🟡 同族 | S4 | forest refetch 卸载整树 → loading 闪烁 + rail 每 30s 重拉 `/runs` | 前端 | stale-while-revalidate（refetch 保留旧 forest） | 否 | §2-S4 |
| 🟡 同族 | S5 | `handleRerun`（顶栏 context rerun）focus 4s 残留 | 前端 | 复用 draft 的 usePendingRun 思路（无 draft 中心） | 否（低优） | §2-S5 |
| 🟡 同族 | S6 | `WorkbenchRouteContainer` Escape/modal 预存 flake（观测 1/10） | 测试 flake | 查独立根因（与 useCapabilities flake 无关） | 否 | §2-S6 |
| 🔵 拍板 | U1 | drawer 元信息裸机器串（`runId·64hex·owner_resolution` 枚举） | UX 拍板 | 人类可读文案 + tooltip/copy 保机器串；连同 v1.6.2 验收意图改 | 否 | §2-U1 |
| 🔵 拍板 | U2 | role 缩写 `X` 二义（`focal` 与 `explanatory_unspecified` 都显示 X） | UX 拍板 | 新呈现方案（淡色/斜体 X），仅 tooltip 可区分现状 | 否 | §2-U2 |
| 🔵 指针 | R1 | Variables 面板规模化（搜索 / 虚拟列表 / role tabs） | 前端规模化 | 规模化时再动 | 否 | handoff §5.3 |
| 🔵 指针 | R2 | Browse 产品边界 / workspace root / 项目注册表 | 产品 | 见 §4 范围外 | 否 | handoff §5.1 |
| 🔵 指针 | R3 | schema-driven `modelParams()` | 前端 | 用 schema 驱动替手写 | 否 | handoff §5.2 |
| 🟠 架构 | A-D2 | GLM 6 家族（ols/logit/probit/poisson/negbin/glm）该收敛成策略+注册表 | 架构 | `GLM_FAMILIES` 注册表；DID 家族维持异构；golden 23 护栏钉数值 | 否 | arch:D2 |
| 🟠 架构 | A-D6 | 无 OpenAPI codegen，api.ts 44 手写 type 迟早漂移 | 架构 | `openapi-typescript` 从 `/openapi.json` 生成 | 否 | arch:D6 |
| 🟠 架构 | A-D4 | 全局 CSS 1053 行（低，churn>收益） | 架构 | 不专门立项；新组件用 CSS Modules 渐进 | 否 | arch:D4 |
| 🟠 复盘 | A-D5 | lineage 复查（**非债**，每版一次"抽象是否挣钱"复盘） | 复盘 | 用户拍板；与 roadmap 北极星一致（有意复杂度投资） | 否 | arch:D5 |
| 🔵 AI | V7 | 超大数据集 Ask AI 策略:profile 摘要已防爆(不随行数涨),但宽表/用户想深入时不够（反馈批3） | 设计 | ①列分块/top-K 列(按缺失率·方差·与y相关)②抽样预览(head+分层随机,标"样本")③v1.7 工具式 drill-down:AI 按需向后端取单列直方图/分位数,上下文只装摘要 | 否 | — |
| 🟢 主线 | V11 | 图内数据层（✅ v1.7 第一典型切片完成）:`data.column.cast`/`data.columns.cast` 已落(typed preview/confirm/immutable child/幂等/failpoint/浏览器验收);cleaning 策略/异常值规则等更多 data operation 未做 | 主线=v1.8+ | 沿 data.column.cast 模式扩 operation 面 | 否 | roadmap |
| 已清 | G1、G2、G3、优先级 6、P6-1 | 批量操作、图表、终端、提案和参数检查 | — | — | 否 | [原始记录](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L275-L279) |
| 🟡 债 | P-CE1 | `code.execute` 一次 confirm 用户代码跑 **5 遍**(route freshness + lifecycle prepare/execute preview + apply 确定性 run)。正确但昂贵,每遍 30s wall clock。**减到 2 遍**=把已算 preview 带 execution key 缓存、confirm 复用——但那 4 遍分散在 failpoint 崩溃恢复里(恢复进程不能信任已死进程传入的 preview),减少=重写崩溃恢复契约,高风险须单独立项 | v1.7+ | 缓存 preview 结果 by execution key;prepare/execute/apply 复用而非重跑;崩溃恢复时才重算 | 否 | 本轮实测 |
| 已清 | P-RISK1、P-SBX1 | 风险判断与沙箱测试 | — | — | 否 | [原始记录](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L281-L282) |
| 🟡 债 | P-SBX2 | `isolation_backend()` 只探测二进制存在，不验证后端是否真的可执行；受限工作区会把 exec 拒绝误报为可用，导致沙箱测试红或诱发错误的静默 skip | v1.7+ | 增加仅供测试使用、模块级缓存的 `sandbox_selftest()`；无后端可合法 skip，后端存在但不可用必须以醒目原因失败/可见 | 否 | 独立 review 实测；不得把不可用后端静默 skip |
| 已清 | N-COV | 回退测试 | — | — | 否 | [原始记录](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L284-L284) |
| 🟢 更远 | M2 | 画布拖放建链 | v1.7+ | 独立版本，不与图内操作混排 | — | §4 |
| 🟢 更远 | M3 | batch run (`y_list`) 图内化 | v1.7+ | 创世向导 v1 只做单 run | — | §4 |
| 🟢 更远 | M4 | 后端项目注册表 / 项目级设置页 | v1.7+ | Launcher 最近项目仍走前端 localStorage | — | §4 |
| 🟢 更远 | M5 | roadmap §3.5 的 W·C·A + Agent Harness | v1.7 | — | — | roadmap |
| 🟢 穿插 | M6 | 统计方法线未建大类:**机器学习**(RF/XGBoost/CV 框架/SHAP)·**降维聚类**(PCA/K-means/层次)·**高级时序**(VAR/VECM/协整/GARCH)·**生存分析**(KM/Cox PH/log-rank)。⚠️ 统计方法 roadmap §12 版本表是 2026-05-13 旧草稿(写"V1.7=DID"但 DID v1.5.x 已全 ship),版本号作废勿照排 | 统计方法(独立穿插线,低风险不阻塞) | 沿用 DID 模式:自实现+R oracle 验证+golden;每类单独排版本,与主线穿插 | 否 | roadmap §13 |

[已清的 v1.6.9 至 v1.8.0 项目、提交和验收记录](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L291-L328)


## 2. 本文件债务详情（按 ID）

### §2-N2 · 预存 slot-leak 测试污染 race（v1.6.10 发现,非回归）

`test_run_inputs_persisted` POST /runs 后**不轮询等待完成**就结束——后台 `_bg_run` 线程可能仍
持有 `EventManager` 单例 slot。若其后紧跟另一个 POST /runs 的测试（如 `test_graph_editable_
annotation`），第二个 POST 撞 429 → `.json()["run_id"]` KeyError。**pytest 字母序采集下
`test_graph_...`(g) 排在 `test_run_...`(r) 之前,不触发,故 full gate 一直绿**;仅在手动反序运行时
暴露。预存债（EventManager 单例本就如此,v1.6.10 D1 未改其逻辑,仅在验证时发现）。修法=测试收尾
join/await run,或按测试隔离 slot。

### §2-W1 · draft-execute dedupe 响应形状不对称

deduped 响应的 `produced_lineage` 与 fresh execute 不完全同形。本轮忠实保留 from-node 既有行为，未顺手改协议。

### §2-W2 · 全量孤儿 upload/draft GC

本版只做 discard 创世链时回收无引用 upload；项目级后台 GC 仍需单独设计。

### §2-S1 · genesis 全流程 / Playwright smoke 层未建

v1.6.9 已给 draft-execute 补了全 UI 驱动的 fake-timer 测试（成功/失败/长 run 三分支，`WorkbenchRouteContainer.test.tsx` "draft execute — index-wait" describe）；genesis wizard 全流程驱动仍只有单测层，Playwright smoke 层仍未建（见 archived handoff §5.5）。

### §2-S2 · 全模型族 FE 真机执行 smoke（含估计方程渲染）

v1.6.9 已用真数据跑过 CLI 路径的 `did`（two_by_two，ATT≈1.55）与 `iv_2sls`（≈1.49），销掉 CLI 半边；**剩 FE 半边**：`panel_ols`/`cs_did`/`sa_did`/`dcdh`/prediction 的「Genesis 全流程执行 + drawer 估计方程渲染」仍没有用真数据肉眼确认（`EstimatedEquationSection` 家族特判有单测钉住，端到端没跑）。= archived handoff §6.2 剩余部分。

### §2-S3 · 并发 draft-execute 单槽搁浅

`pendingRerunRun` 是单槽状态（沿袭 genesis 单例形状）。draft A execute 进入 index-wait（分钟级）期间 `draftBusy` 已复位，再 execute draft B 会覆盖 A 的 pending + focus ref → A 永久卡 "executing"（不移除、不聚焦、后端 draft 不删；无数据丢失，reload 可 rehydrate 后手动 discard）。修法=按 draftId 键控的 pending 集合。Task 7 评审确认，Important 但不阻塞。

### §2-S4 · forest refetch 卸载整个 shell 子树（loading 闪烁）

`useForestData.refetch()` 会 `setLoading(true)+setForest(null)`，容器 `if (loading||...) return <Loading/>` → 每次 30s 轮询/pending 轮询都整树 unmount+remount（rail 每次重挂重拉 `/runs`）。这掩盖了 rail 延迟、也是闪烁与浪费；修法=refetch 保留旧 forest（stale-while-revalidate）。Task 9 实现与评审双方独立确认。

### §2-S5 · `handleRerun`（顶栏 context rerun）focus 4s 残留

超长 run 下 `pendingFocusTarget` 20×200ms 耗尽后聚焦不落（无 draft 消失、无错数）。与 draft-execute 不同源（无 draft 中心可复用 usePendingRun），spec §7 已记，低优先。

### §2-S6 · `WorkbenchRouteContainer` Escape/modal 预存 flake

全量 vitest 偶发（观测 1/10）`S1: Escape with modal open closes only the modal` 红。与 useCapabilities flake 无关，独立根因未查。

### §2-U1 · drawer 元信息行裸机器串（需拍板）

DetailHeader 渲染 `{runId} · {nodeKey}`（森林下 nodeKey 是 64-hex hash，截成 `·…`）和裸 `owner_resolution` 枚举（`active_head_contains_node`）。这是 v1.6.2 NodeOperationContext 有意的调试可见性，有测试钉住；改法应是人类可读文案 + tooltip/copy 保留机器串，需要连同 v1.6.2 验收意图一起改。

### §2-U2 · role 缩写 `X` 二义（需拍板）

`focal` 和 `explanatory_unspecified` 现在都显示 `X`（v1.6.8 把 `X?` 改掉响应"看不出变量名"的抱怨），仅 tooltip 可区分。如果 unspecified 的视觉信号还重要，需要新的呈现方案（如淡色/斜体 X）。

---

## 3. 已清留痕（做完即删的历史，防重复排查）

> 保留一版可查阅，下次收尾整份冻结进 `archive/` 时一并带走。

- **Y92**　R-BETA-PAIR、R-BETA-NATIVE 已核对各自的版本与原生构建。详见[发版快照](../archive/followups/BACKLOG-2027-01-01-v1.9.2.2-snapshot.md)。
- **v1.9.2 本地主线**（2027-01-01）[Y80–Y91](../evaluations/2027-01-01-v192-consistency.md)。27 个统计或交付问题共 104 次登记，另有 1 个流程问题 4 次登记。逐次保留失败与复查，关联 107 个测试函数的 555 个执行用例。前三次整批失败，第四次通过。只在本地提交，未发布。再发生时立即告知用户，另记本次失败、负责人、期限和修复依据，不能沿用上次通过记录。
  - R-REVIEWED-INPUTS　另有一项流程问题，共 4 次登记。只留测试名、删参数，或留下请求成功却舍弃数值核对，验收可能漏判。新复核记录静态参数、检查的字段和比较条件。第 4 次复查已加入循环输入、对应断言、比较方法和具名常量。10 个会漏掉的改动已全部拦截。已测缺项、替换、改方向或字面容差、复用旧日志会被拦截。仍须核对运行时生成的参数、实际执行明细和独立参照。
  - Y80 抽样与自动选模　R-DESIGN-LABELS、R-AUTO-COVARIANCE、R-INFERENCE-CHECK
  - Y81、Y84、Y85、Y87 输入与样本　R-DECIMAL-IMPORT、R-DOMAIN-IDENTITY、R-SUMMARY-ORIGINS、R-EXACT-GROUPS、R-TREND-UNITS、R-PSU-PAIRS
  - Y82、Y83、Y86、Y88 估计和比较　R-MNL-ORIGIN、R-MNL-INTERCEPT、R-RISK-ORIGIN、R-COX-FINITE、R-QUANTILE-LOSS、R-QUANTILE-INTERCEPT、R-JOINT-QUANTILES
  - Y89–Y91 解读、尾概率与复现　R-BOUND-CLAIMS、R-P-UNDERFLOW、R-EXPORT-SCALE、R-SCRIPT-TAIL、R-SCRIPT-STRATA、R-SCRIPT-SETTINGS、R-SCRIPT-ZERO、R-SCRIPT-TERM、R-REPEATED-AXES、R-STEP-POLICY、R-WORKFLOW-RECEIPT
- **v1.9.2 本地主线**（2026-12-31）[Y70–Y79](../evaluations/2026-12-31-v192-accuracy.md) 已处理 R-GARCH-TEXT、R-REPORT-RATIO、R-DCDH-GAPS、R-FALSE-P、R-EXPORT-FILTER-CODES 及同批发现的样本、风险集、精度、分解、区间、时间和文字归属问题。未发版。

- **v1.9.2 本地主线**（2026-12-31）[Y67–Y69][B3] 已修正备用整数转换、缺失码和直接导出、事件跨度与间隔检查、串行调度时点。复核 Y64–Y66。[用户核查说明](../../releases/v1.9.2-release-notes.md)保留各版本影响范围，尚未发布。

- **v1.9.2.1**（2026-12-22）已完成 R-CLUSTER-GENESIS 与 R-ADVICE-DEFAULT。首轮七项后端失败已修复并逐例通过，全部 23 项默认数值回归零漂移。

[v1.6.9、v1.8.10 至 v1.8.12 已清记录及提交](../archive/followups/BACKLOG-2026-12-22-v1.9.2.1-snapshot.md#L389-L394)


---

## 4. v1.6.8/v1.6.9 明确范围外（对应 §1 表的 M2–M5 / R2）

- **画布拖放建链**（M2）：数据模型已支持无父创世链，但当前宿主是右侧向导，不做拖放 builder。
- **Submit 表单代码删除**：只摘除主导航和 Launcher 入口；`/submit` 保留给 Command Palette「快速 run（旧表单）」和 batch 兜底。
- **batch run (`y_list`) 图内化**（M3）：创世向导 v1 只做单 run。
- **后端项目注册表 / 项目级设置页**（M4，R2）：Launcher 最近项目仍走前端 localStorage；项目根仍是文件系统路径。
- **图内任选对比 / 节点 Ask AI / 引用报告**（M1）：已 SHIPPED v1.6.11。

---

## 5. 从更早版本滚入、仍未解决的债

> 整理 followups 时（2026-07-08）逐份核销：只有 v1.5.0 的 REV-3 曾滚入本 live backlog，
> **已于 v1.6.9 清掉**（见 §3）。更早版本滚入的债至此全部清空；其余更早 followups 已冻结进 `archive/`。

---

## 6. v1.8.8 P0 途中发现、不在本版范围的

- **`_persist_model_post_estimation_result` 里 `"model_artifact_id": "ols_1"` 是硬编码**
  （`backend/workbench/agent/workflow_runtime.py`）。非 OLS 族的 post-estimation 记录会写
  一个不存在的 artifact 名。它就在刚修正的 `source` 血缘块旁边，属于同一类「落盘记录
  声称的事实与实际不符」，但触发条件不同（换模型族而非换数据来源），故单列。
  发现于 v1.8.8 Task 4.6。

- **`exploration_fingerprint` 与 artifact 路径的碰撞面**：已在 Task 4.6 改为吃真实来源的
  sha，但 P3 引入 reshape/subset（改行、改值）后，需要复核同 spec 不同上游帧是否还有
  其他共享 key 的路径。见 P0 计划 Task 6 的范围补充。

- **`branches` payload 有与 `produced_dataset` 完全相同的 resume 缺陷**
  （`backend/workbench/agent/workflow_runtime.py`：`:1250` 发布，`:1332` 读取，
  `:1567`/`:1687`/`:1734` 三个 step 家族消费）。它不随 `WorkflowStepState` 持久化，
  所以上游 branch 生产者完成后一旦中断，resume 时 `previous[dep].payload` 是空的，
  报错是 `{step_id} must directly depend on a completed model branch: {branch_id}`
  ——把人送去查 `depends_on` 声明，而那里没有问题。

  与 v1.8.8 Task 5 修的是同一个病，但 `branches` 不是 `SUPPORTED_STEP_OUTPUTS` 成员、
  不在声明式 source 契约里，所以不在那个任务范围内。**它也没有 `payload["result"]`
  那样的 `_result_from_artifact_ids` 兜底**——那条路 resume 会降级读 artifact，
  `branches` 这条路直接骗人。

  ⚠️ **不要把「链式 resume 通了」读成「resume 全通了」。** 发现于 v1.8.8 Task 5 审查。

[B1]: ../evaluations/2026-12-25-v192-live-agent-results.md
[B2]: ../evaluations/2026-12-28-v192-reading-and-estimates.md
[B3]: ../evaluations/2026-12-31-v192-safeguards.md
[B4]: ../evaluations/2026-12-26-v192-small-gaps.md
[B5]: ../evaluations/2026-12-30-v192-integrity.md
