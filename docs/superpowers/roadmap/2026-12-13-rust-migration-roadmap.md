# Arboris Rust 迁移路线图

> 2026-12-22 更新。本文保留长期迁移原则和准入标准。工作分配、当前证据和先后顺序见[开发总计划](../plans/2026-12-22-arboris-benchmark-learning.md)。下文的版本号属于历史设想。当前专项先核对同口径 OLS 的可选路径与旧版重跑，尚未批准默认切换或删除 Python。

- 日期：2026-12-13
- 状态：2026-12-13 用户批准（"批准并提交"），见 [decisions.md](../decisions.md)。长活文档，就地更新。
- 测量基于：`v192-agent-reads` 分支 `aaf8f9577`。

## 1. 目标

方针是**"Rust 优先，Python 收缩"**：

- 计算和数据处理逐族迁到 Rust，以数值引擎 v2 的形式进入新分析的默认路径。
- v1（Python）路径冻结不动，保证旧结果和重跑逐位一致。
- Python 只留在三类地方：
  - 尚未迁移的模型族的胶水代码；
  - HTTP 宿主和 Agent 编排；
  - 测试，以及与参考实现的对照。
- 每个版本按 §7 的指标往下降。

"彻底退役 Python"不是本路线图的目标，而是第 5 阶段的一个单独决定。前提条件见 §5，届时由用户决定，同时需要修改 AGENTS.md。

## 2. 现状（`aaf8f9577`）

### 代码规模

| 层 | 规模 | 说明 |
|---|---|---|
| 后端 Python | 约 998 个文件、27 万行 | `agent/` 8.5 万行，`engine/` 3.8 万行，根目录 3.7 万行，`http/` 1.6 万行，`contracts/` 加 `capability_factory/` 2.9 万行 |
| Python 测试 | 约 29 万行 | |
| Rust | 约 2.26 万行，9 个 crate | `time_series` 1.35 万行，`data_core` 2 千行，`quant_replay` 1.6 千行，`estimation` 1.5 千行，`engine` 1.2 千行，`kernels` 900 行，`research` 700 行，`inference` 660 行，`stats_core` 420 行 |
| C++ | 约 6 千行，8 个模块 | `ridge`、`io_writers`、`ar_exact`、`studentized_range`、`canonical_numbers`、`kendall_counts`、`cox_breslow`、`spearman_ranks` |

### 已经接进产品的 v2

- `estimation_v2.FITTERS` 是空的。`FITTER_RESOLVERS` 里只有 Poisson 一个族。
- OLS、WLS、IV、within、聚类三明治协方差（CR2/CR3）已有 Rust 实现，但都**还没准入**新分析的默认路径。

### 仍依赖 Python 科学计算库的地方

按后端文件数统计：

| 库 | 文件数 |
|---|---|
| numpy | 213 |
| pandas | 199 |
| statsmodels | 75 |
| scipy | 67 |
| linearmodels | 10 |
| pyreadstat | 4 |
| arch | 3 |
| sklearn | 3 |

按模型包列出（行数为该包的 Python 行数）：

| 模型包 | 行数 | 主要外部依赖 |
|---|---|---|
| arma_garch | 8,052 | statsmodels tsa、arch |
| multivariate（EFA、MANOVA） | 2,622 | statsmodels multivariate |
| time_series（VAR、协整） | 1,574 | statsmodels tsa、vector_ar |
| linear_mixed_effects | 1,544 | statsmodels |
| repeated_measures_anova | 1,259 | statsmodels anova |
| meta_analysis | 1,245 | scipy |
| survival_analysis | 1,142 | statsmodels duration（Cox 另有 C++ Breslow） |
| ets | 996 | statsmodels ETS |
| v186_model_families（beta、ordinal、分位数等） | 847 | statsmodels othermod、miscmodels、quantile |
| iv_gmm、panel、`econometrics/` | 约 4,500 | linearmodels |
| glm_extensions、binary、count | 约 820 | statsmodels genmod、discrete |
| survey | 1,286 | statsmodels |
| power_analysis | 442 | statsmodels power |
| 数据读入（`tabular_io`、sav/dta） | — | pyreadstat、pyarrow |

### 运行时迁移（Codex Q115–Q117，已完成）

- MCP 协议、审批状态、日志加锁和原子发布已改由 `native/research` 提供。
- 后端 Python 减少 57 行，Rust 增加约 25 KB，代码总量是**净增**的。
- 宿主、浏览器、性能和真实模型都还没测。

### 已有的先例

v1.9.1 加入的 Rust 时间序列方法（ARFIMA、EGARCH、FIGARCH、Johansen、Markov 等）一开始就只有原生实现。**新的方法族直接用 Rust 写**，这条路已经走通。

## 3. 不变的约束

下面每一条都来自 AGENTS.md，迁移过程中任何一步都不得违反。

1. **v1 冻结。** v1 Python 路径不迁、不改，旧结果和重跑逐位一致。golden、invariant、snapshot 三套测试保持零漂移。
2. **v2 必须带版本。** v2 只用于新分析，界面和报告里写明引擎版本，可以切回 v1。版本信息记在 `result_versions` 的回执里。
3. **证据。** 每个族至少对齐两个独立参考实现（如 Stata 和 R），覆盖完整的设置组合，再加上 NIST、高精度参考或模拟中适用的一项。不放宽容差。
4. **不悄悄降级。** v2 算不出来时，明确拒绝并说明原因，或者带着 `engine_fallback_reason` 回落到 v1。不能悄悄换成另一个引擎。
5. **手动优先。** GUI、CLI 和 Agent 调用同一个声明好的操作。迁移不能产生只有某一个入口才能用的能力。
6. **性能。** 默认路径的耗时、峰值 RSS 和目录字节数都不超过上一版的 1.05 倍。用交替 A/B 加 bootstrap 置信区间判定，只在空闲主机上测量。
7. **依赖。** 每加一个 crate 都要用户批准，在 `approved-crates.json` 登记，离线锁定构建。

## 4. 各层的归属

| 层 | 现在 | 目标 | 阶段 |
|---|---|---|---|
| 数值内核（`engine/packs`、`econometrics`、`estimation_v2`、`inference`） | Python 加 statsmodels、linearmodels、arch | 按族迁成 Rust v2 | P1、P3 |
| 数据读写与解析（CSV、Parquet、sav、dta，导出） | Python 加 pyreadstat、pyarrow，部分已用 C++/Rust | Rust | P2 |
| 运行时（MCP、日志、审批状态） | 已迁 Rust（Q115–Q117） | 收尾，并删除对应的 Python | P4 |
| 能力与契约声明（`contracts/`、`capability_factory/`） | Python 对象 | 改成数据（schema 文件）；Python 和 Rust 读同一份 | P4 |
| HTTP 宿主（FastAPI）、Agent 编排（`agent/`） | Python | 最后再考虑，见 P5 | P5 |
| 测试 | Python 为主 | Rust 单元测试，加上用 Python 对照 v1 和参考实现 | 一直保留 |
| v1 冻结路径 | Python | **不迁**，靠归档运行环境保证可复现 | P5 |

## 5. 阶段与退出标准

各阶段有先后顺序，但同一阶段内的各个族可以分车道并行。每条车道各用一个 worktree，遵守 ADR-PD-001。

### P0：止增（v1.9.2 内完成）

- **工作**
  - 加一条 lint 棘轮：后端里 import 了 numpy、pandas、scipy、statsmodels、linearmodels、arch、sklearn 或 pyreadstat 的文件，数量只减不增。新增的 Python 计算模块要在 PR 里写明为什么不能用原生实现。
  - 写 `scripts/rust_migration_metrics.py`，输出 §7 的各项指标，结果写进每版的发版说明。
  - 把 `test.causal_direction`（DirectLiNGAM）移植到 Rust，用 python-lingam 和 R pcalg 做对照。**需要用户批准安装这两个依赖。**
- **退出标准**
  - lint 在 main 上生效；
  - 指标脚本能在冻结的 SHA 上复现同一组数字；
  - `test.causal_direction` 的 Python 实现被删除，或者在 PR 里写明保留的理由。

### P1：准入已写好的 Rust（v1.9.3）

- **范围**：OLS、WLS、IV、within、聚类三明治协方差（CR2/CR3；CR1 若要进 v2 需补实现）。这些大多已有 Rust 实现，只差准入。
- **每个族的退出标准**
  1. 有 v2 golden 测试套件。
  2. 在完整设置组合上对齐 Stata 和 R（权重、聚类、固定效应、小样本修正、缺失值、共线、秩亏）。
  3. 进入 `FITTERS`，界面和报告里写明引擎版本，切回 v1 后的结果和 v1 逐位一致。
  4. 性能满足 §3 第 6 条。
  5. 算不出来时有明确的拒绝或回落测试。
- **阶段退出**：新项目里线性模型类的分析默认跑 v2。

### P2：数据读写（v1.9.3–v1.9.4）

- **范围**：CSV、Parquet、sav、dta 的读入，元数据（变量标签、取值标签、测量级别），导出写出。
- **退出标准**
  - 在固定的输入语料上，取值、类型和元数据逐项一致（输入登记 SHA-256）；
  - 百万行级的耗时和 RSS 满足 §3 第 6 条；
  - pyreadstat 和 pyarrow 不再出现在读入路径上。
- **风险**：sav、dta 格式的边角情况很多。用现有的测试数据集逐项对照，有差异就明确拒绝，不猜。

### P3：逐族迁移（v1.9.4 起，每版若干族）

**迁移顺序**按"使用频率 × 性能需求 × 参考实现是否好拿"排列，不按代码多少：

| 批次 | 模型族 | 原因 |
|---|---|---|
| 3a | GLM、二元、计数、分位数 | 最常用，Stata/R 参考完备，可以复用 P1 的线性代数 |
| 3b | 面板、DID 系列（TWFE、CS、Sun-Abraham、dCDH、honest-DID、Bacon） | DID 是我们自己实现并已对过 R 的，迁移就是翻译加重跑对照 |
| 3c | 生存、混合效应、抽样设计、后估计 | 依赖 statsmodels 较深，抽样设计的自由度规则要单独验证 |
| 3d | ARIMA、GARCH、ETS、VAR、协整 | 最难：statsmodels 和 arch 的优化器、初值和收敛规则决定结果，v2 的结果**会合法地不同**，必须靠外部参考和模拟证明 v2 更对，而不是和 v1 一样 |
| 3e | 多元（EFA、MANOVA）、功效分析、元分析、非参数、匹配、空间 | 用量较低，按需迁 |

**每个族都要达到的退出标准**（模板）：

- [ ] 在完整设置组合上对齐两个独立参考实现，并登记参考版本和输入的 SHA-256
- [ ] v2 golden 测试套件；v1 的三套测试零漂移
- [ ] 进入 `FITTERS`，带版本标签，可以切回
- [ ] 算不出来时，有明确拒绝或带原因回落的测试
- [ ] GUI、CLI、Agent 三个入口都走同一个声明；有浏览器场景（中文提问，在预算时间内看到结果）
- [ ] 性能 A/B 满足 §3 第 6 条
- [ ] 新分析不再 import 该族原来依赖的 Python 库（v1 路径除外）

### P4：契约与运行时（与 P3 并行）

- **工作**
  - 能力和契约声明改成数据文件，Rust 宿主和 Python 宿主读同一份；
  - 完成 MCP 和日志的迁移，并删除对应的 Python 实现；
  - 工作流持久化迁到 Rust。
- **退出标准**
  - 每个入口都以"删除对应的 Python 实现、记录运行时净体积、同输入对照一致"作为验收。这一条和 Codex 在 consolidation 计划里写的一致。
  - 单纯能构建出可执行文件，不算脱离了 Python。

### P5：是否退役 Python（单独决定，不早于全部族准入之后）

**提出这个决定的前提**（全部满足才提出）：

1. 产品里的所有模型族都已准入 v2，新分析不再需要 Python 科学计算库。
2. **v1 可复现的方案已经验证**：v1 的运行环境整体归档（锁定解释器和依赖的版本与哈希），在归档环境里跑 v1 的 golden 测试套件零漂移，旧项目可以在归档环境里重跑。
3. 本地宿主不需要解释器也能启动：在干净环境里打开历史项目、跑手动分析、完成审批、停止、恢复和 MCP 预览，并在浏览器里验收。
4. Agent 层迁移后，在 qr55-ask 完整面板上不比迁移前差，请求数、token 和拒绝率也不变差。
5. 发版的硬性检查全部通过，性能满足 §3 第 6 条。

**到时要做的决定**：

- 修改 AGENTS.md §5；
- Python 从产品依赖降为"仅用于测试和 v1 归档环境"；
- 在 decisions.md 里记录用户原话。

## 6. 与当前工作的关系

- **正确率工作不暂停。** 迁移不会提高 Agent 的正确率。正确率上的问题出在协议和接口设计，线路慢是免费 API 的原因。B1–B7（见 [任务清单](../handoffs/2026-12-11-v192-agent-accuracy-tasks.json)）和迁移分车道并行，两个车道不改同一个文件。
- **Codex 的 Q115–Q117** 属于 P4 的开头。按本路线图，接下来先做 P0 和 P1，收益最大：已有的 Rust 代码立刻有用户价值，而且收缩指标能看到下降。运行时迁移按 P4 的退出标准继续做。
- **主机状态。** Q117 测得可用内存 4.9 GiB、压缩内存 11.1 GiB、交换 10.8 GiB，不满足 `perf_host.py` 的要求。P1 的性能 A/B 必须在空闲主机上做。

## 7. 收缩指标（每版在发版说明里报一次）

| 指标 | `aaf8f9577` | 方向 |
|---|---|---|
| 后端 Python 文件数、行数（不含测试） | 998 个、约 27 万行 | 下降 |
| import 了科学计算库的后端文件数（numpy、pandas、scipy、statsmodels、linearmodels、arch、sklearn、pyreadstat 去重） | 待脚本统计 | 只降不升（lint） |
| 准入 v2 的模型族数 / 产品模型族总数 | 1（Poisson）/ 待统计 | 上升 |
| 新项目默认分析中跑 v2 的占比（按能力数） | 待统计 | 上升 |
| 新增的 Python 计算模块 | — | 每版为 0，或在 PR 里写明理由 |
| 启动本地宿主是否需要解释器 | 需要 | P4 结束时变为否 |
| Rust、C++ 行数 | 2.26 万、6 千 | 仅作参考，不当作进度 |

## 8. 不做的事

- 不把 v1 迁到 Rust，也不追求"和 v1 足够接近"。不逐位一致的东西不接 v1 路径。
- 不一次性重写，不为了迁移而迁移。每一步都要有用户价值、性能需求或依赖风险作为理由。
- 不用代码行数或构建成功来报进度。只看准入的族、删掉的 Python 和 §7 的指标。
- 迁移期间不放宽任何容差、门槛或检查。

## 9. decisions.md 中的记录

| 日期 | 决定 | 依据 |
|---|---|---|
| 2026-12-13 | 采用"Rust 优先，Python 收缩"路线图（`roadmap/2026-12-13-rust-migration-roadmap.md`）：计算和读写逐族迁为 Rust v2，v1 冻结；是否彻底退役 Python 留到 P5，在全部族准入、v1 归档环境验证、无解释器启动验收之后单独决定 | AGENTS §3、§5 |

## 10. 待用户决定

1. P0：是否安装 python-lingam 和 R pcalg（用于 `test.causal_direction` 的对照）。
2. P1 的车道归属：交给 Codex 正在做 Rust 的子 agent，还是另开一条车道。
