# Workbench 接口排查（2026-12-10，第一轮：拒绝语料、契约一致性、寻址、截断）

起因：用户 2026-12-10 问“目前的问题是接口的问题？还是引擎的问题？”，要求先深度排查 Workbench，不再逐题修、逐轮测。
本轮不调用模型，只读本机已有录制与代码（分支 v192-agent-reads，提交 d6d7232c）。

## 结论

问题主要在接口，不在数值引擎。本机 2,119 次真机任务运行（不含回放与 bisect）共 25,599 次工具调用，被拒 5,326 次（20.8%）。
最近四轮 qr55 panel（约 910 次调用、约 150 次拒绝）里，统计上合理的拒绝（数据确实不支持）只有 4 次；其余都是 Agent 与 Workbench 之间的接口摩擦。全量语料里这一比例尚未逐簇判定。
数值引擎由 golden、invariant、snapshot 套件守着，排查没有发现算错的数。引擎侧的问题表现为答错而不是被拒，
来源是方法设计（如成对 LiNGAM，已改为 DirectLiNGAM）和统计口径（closeness、题库约定）没有作为可选项暴露。

## 一、拒绝语料（全部真机轮次，按问题族）

| 族 | 全部 | 12 月 1 日以后 |
|---|---:|---:|
| 1 多步操作参数过不了工具 schema（`run_operation` 的嵌套 `changes`） | 1,069 | 165 |
| 2 其他工具参数过不了 schema 或上限 | 514 | 64 |
| 3 run、node、artifact、record 的寻址与作用域 | 1,090 | 112 |
| 4 产物类型读不了（html、txt、csv、xlsx） | 187 | 37 |
| 5 结果字段选择（`SELECT_FIELD_NOT_IN_RESULT`） | 92 | 30 |
| 6 列名 | 153 | 53 |
| 7 报告组装 | 96 | 14 |
| 8 操作 spec 语义（含少量合理的统计拒绝） | 1,687 | 173 |
| 9 其他 | 438 | 53 |

有 1,416 次拒绝的录制里取不到日期，所以“12 月以后”一列偏低。脚本与逐簇明细：`local/audit/mine_refusals.py`、
`local/audit/refusal_clusters_live.json`（1,529 簇，每簇附原始记录路径与示例）。

## 二、根因

### R1 读一个结果要同时给对 5 个坐标（族 3、4、5）

`inspect_operation_artifact` 必填 `owner_run_id`、`op_node_id`、`operation_record_id`、`artifact_id`，另有 `active_head_run_id`。
执行回执要求 Agent 原样抄回 `read_with {…4 个 ID…}`。多步运行里模型分支各自新开 run，会话 head 不动，Agent 手里同时有三四个 run ID，
用错一个就是 `OPERATION_RESULT_NOT_IN_SCOPE`（12 月以来 93 次，累计约 250 次）。实例：qrdata.390 把工具名
`inspect_data_schema` 当作 `operation_record_id`；survival.open 用模型分支 run 读 Cox 结果。

同一坐标两套名字：13 个工具用 `owner_run_id` + `op_node_id`；`show_dataset_rows`、`export_dataset` 用 `run_id` + `node_id`；
`read_reports`、`save_report_version`、`check_model_claims`、`export_analysis_script` 只用 `run_id`；`inspect_project_model_coefficients` 用 `run_ids`。

### R2 多步工作流的输入结构（族 1）

一次调用要写 `changes.steps[].{step_id, operation_id, depends_on, expected_artifacts, spec{source, column_bindings, options…}}`。
最常见的拒绝：缺必填字段（252）、多出字段（160）、JSON 字符串写坏（53 + 81 + 31）、要求声明上游 `source`（41）、
`plan_step_id` 与 `fit_ref` 属于调用的另一种形式。

### R3 同一概念多个字段名，部分语义相反（族 8）

157 个工作流步骤操作的 spec 字段对比：

- 分组：`group`、`group_column`、`groups`、`group_by`、`treatment`
- 结果变量：`outcome`、`response`、`y`、`outcome_column`、`target`、`values`
- 列：`columns`（array、list、string 三种类型）、`column`、`selected_columns`、`variables`、`inputs`
- 时间：`time`、`time_column`、`duration`
- 显著性：`confidence_level`（30）、`alpha`（18）、`level`（3）。`alpha=0.05` 与 `confidence_level=0.95` 语义相反，写反会静默算错。

75 个操作把 `options` 设为必填对象，但对象内没有必填键：不需要选项也必须传 `{}`（`test.chi_square spec is missing required field(s): options` 33 次）。
`data.subset` 要保留全部列也必须逐一列出 `columns`。

### R4 静默截断（族 6 等）

`backend/workbench/agent` 中 121 处切片附近没有任何“省略了多少”的提示（`local/audit/slices.txt`）。除日志、词干外，
涉及证据的例子：完成度证据、敏感性、诊断 `[:24]`，系数 `[:24]`，网络节点名 `[:20]`，报错 `[:4]`。
同类缺陷已在 d6d7232c 修了两处（列清单），QRData 171 因此误称表中没有 `r_heel_pain`。

### R5 覆盖面（族 8）

`metadata.edit` 在 `stage:cleaned` 上没有契约；单次读行上限（`show_dataset_rows`）被拒 23 次；部分产物类型无结果视图。

## 三、建议修法（通用规则，不针对题号）

1. 结果句柄：每个操作回执给每个产物一个不透明、项目内唯一的 `result_ref`，所有读取工具只收它；作用域由服务器按记录自身谱系判定。
   旧的多坐标参数保留一个版本作兼容。GUI、CLI、Agent 共用同一解析器。
2. 坐标统一命名：所有工具用同一对名字（`run_id`、`node_id`）或只用句柄。
3. 字段词表：一个概念一个名字、一种类型（如 `group`、`outcome`、`columns: array`、只保留 `confidence_level`），
   旧名作为别名接收并在回执里写出规范名；加 lint：新契约字段必须来自词表。
4. 选项可省：没有必填键的对象字段改为可选并有默认值；`data.subset` 省略 `columns` 表示保留全部。
5. 截断必须自述：加 lint，Agent 可见输出里的列表切片必须同时给出省略数量与取全的工具。
6. 多步输入：`changes` 接受对象，`steps` 中 `source` 缺省时取上一步产出的表（唯一时），减少形式分叉。

## 四、未完成

- 第 3 步：schema、校验器、执行器三方一致性（按公布的 schema 生成请求，检查校验与执行）。
- 第 6 步：统计口径清单（多种公认定义的统计量是否可选、是否标明所用口径）。
