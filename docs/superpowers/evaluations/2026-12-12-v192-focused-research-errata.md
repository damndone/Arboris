# 七道持续分歧题的诊断修订

2026-12-12。对照 v1.9.1 的 de0dfba3、候选 8798261a 和 dffa0507 的最终运行。逐题核过 21 份录制的题文、上传文件 SHA-256、参考答案和判分。三版输入相同。文末给出独立题面、算法及期望值，便于以后重做诊断。固定面板、评分脚本、容差和历史判分保持原样。不能据此给 Arboris 加分。

| 题号 | 冻结答案 | 三版作答，按上列顺序 | 独立计算与口径 |
|---|---:|---|---|
| 106 | 0.32 | 0.33 / 0.33 / 0.33 | 68 对新书价格，用配对 t 区间得 0.33406415，保留两位为 0.33。明确新旧书和区间算法。|
| 323 | 4.34 | 4.13 / 4.13 / 4.13 | 747 行，目标为 608 个对照。给定下列增广估计量为 4.12912945。回归调整为 4.10646844，加权估计为 4.21457665。仅给观测数据与 ATC 名称不足以唯一复算 4.34。|
| 343 | 0.025 | 0.008 / 0.008 / 0.008 | 全部 2,570 行，给定估计量为 0.00790004。|
| 349 | 0.075 | 0.054 / 0.054 / 0.054 | 全部 2,570 行，给定估计量为 0.05396953。|
| 351 | 0.073 | 0.063 / 0.063 / 0.063 | 全部 2,570 行，给定估计量为 0.06333544。|
| 355 | 4.90 | 4.44 / 4.44 / 4.44 | 935 人中 393 人正好 12 年。用 ≥12 得 4.43995746，用 >12 得 4.90438012。明定教育年数分组，不从年数推断是否获得证书。|
| 381 | 0.032 | −0.067 / 0.031 / 0.031 | 指明实施后、门店等权、先相减再舍入。0.3527963824 − 0.3212978476 = 0.0314985348。按雇员计权得 0.00804088。|

### 哪些结论有证据

- **106、381 的数值口径影响判分。** 两者末位差距相对原参考均为 3.125%，超出冻结评分的 3%。106 用近似值 3.58 − 2 × 1.63 可得到 0.32。381 先分别保留三位再相减可得到 0.032。两种解释都能复现原值，不能据此反推出题人的算法。v1.9.1 的 −0.067 与实施前按雇员计权对应，仍然存在时期和权重选择风险。
- **323、343、349、351 的目标量不唯一指定可复算的估计量。** 原始 CSV 没有同时列出每人的两个潜在结果。修订题明确要求复算一个统计量。处理和对照分别做含截距的线性回归，倾向得分来自全样本含截距的逻辑回归，截到 [0.01, 0.99]。在目标组取预测差均值，加上处理组标准化加权残差均值，减去对照组的对应值。目标组权重为 1，另一组权重见文末。上述四题分别有 1、1164、1101、1164 个得分被截。特别是后三题，数值可重现不能证明因果识别或重叠充分。
- **三道 Jobs 题有很强的样本范围歧义证据。** 三份文件的前 1,992 行全是对照，只取最后 578 行算两组原始均值差，分别是 179/237 − 249/341、184/236 − 241/342、189/246 − 231/332，舍入后逐一复现原参考。原题没有给出这种筛选条件，也未提供区分样本来源的列。行顺序不能当作科学依据。如果目标是某个实验子样本，应由出题方提供样本标记和比较规则。这一核验只用于勘误，产品不按行号分组。
- **355 的边界可以精确定位。** 保留原答案时应明确写“超过 12 年”。下方修订保留“至少 12 年”的解释，并给出相应答案。用规定的回归斜率，不额外声称识别出毕业证的因果效应。

### 其余四道失分仍须处理

- **352 有确定的产品错误。** 指定两类样本为 120 + 94 = 214，排除混合授课 109 行。R 以截距和在线标记回归考试分数，214 行结果 −4.91222150，323 行结果 −4.22026036。旧执行记录先产生子表，再把后续模型依赖当作已满足的顺序要求删掉，模型实际读取原表。b39816ec 保留不匹配的数据依赖交给校验，避免静默改样本。已验证旧提案受阻，模型能否自行改正仍需实测。
- **374 有确定的绑定错误。** 数据中处理标记对应单元 3，政策后标记覆盖 1989 到 2000 年。录制中的模型用了单元 1 和 1988 到 2000 年。2.80 不能回答这项指定比较。此处没有独立认证 −19.51 对应的合成控制设定。
- **116、283 的证据不足以支持所选方向。** 前者在方法不适用后仍选了方向。后者对报告的无边比例及零效应作了过强解读。保留冻结选项判定，不能把证据不足自动改判成无因果联系。

### 修订版诊断输入

以下 JSON 使用独立 ID。字段 original_reference 只用于追溯。每个 question 与其同名 CSV 足以重算 expected。没有把替代答案接入产品、正式评分或提示词。独立 R 脚本、输出及 21 份摘要保存在本车道 local/handoff/2026-12-12-v192-focused-research/ 的 references.R、references.log 和 agreement.tsv。R 脚本 SHA-256 为 `a37bdb770ee26b4ebbd80aa24798617dd3d7de5de99229e782e364de6936c66b`。JSON 与本地 clarified-items.json 的 SHA-256 为 `46ee6f4518cec50176c3757c5307900b6da4ee57c7a285c5dc1248b95c06edc5`。

```json
{
  "version": "2026-12-12-clarified-1",
  "scope": "independent diagnostic only",
  "items": [
    {
      "source_id": "qrdata.106",
      "file": "ucla_textbooks_f18.csv",
      "original_reference": "0.32",
      "diagnostic_id": "clarified-106",
      "question": "Using rows where both new prices are observed, calculate bookstore_new minus amazon_new for each row. Report the lower endpoint of the two-sided 95% paired Student t interval for the mean difference. Round only the final result to 2 decimal places.",
      "expected": "0.33"
    },
    {
      "source_id": "qrdata.323",
      "file": "ihdp_3.csv",
      "original_reference": "4.34",
      "diagnostic_id": "clarified-323",
      "question": "Using all rows, outcome y, treatment indicator treatment and covariates x1 through x25, estimate the effect of treatment on the controls (ATC) using the normalized augmented estimator below. Fit one unpenalized logistic regression of treatment on all covariates and separate ordinary least squares outcome regressions in both arms. Include intercepts and use main effects only. Predict on every row without sample splitting and truncate propensity p to [0.01, 0.99]. Start with the target group's mean predicted treated outcome minus mean predicted control outcome. Add the normalized weighted mean treated residual and subtract the normalized weighted mean control residual. Within the target arm use unit weights. In the other arm use (1-p)/p. Round only the final result to 2 decimal places.",
      "expected": "4.13"
    },
    {
      "source_id": "qrdata.343",
      "file": "jobs_1.csv",
      "original_reference": "0.025",
      "diagnostic_id": "clarified-343",
      "question": "Using all rows, outcome y, treatment indicator t and covariates x0 through x16, estimate the effect of treatment on the treated (ATT) using the normalized augmented estimator below. Fit one unpenalized logistic regression of treatment on all covariates and separate ordinary least squares outcome regressions in both arms. Include intercepts and use main effects only. Predict on every row without sample splitting and truncate propensity p to [0.01, 0.99]. Start with the target group's mean predicted treated outcome minus mean predicted control outcome. Add the normalized weighted mean treated residual and subtract the normalized weighted mean control residual. Within the target arm use unit weights. In the other arm use p/(1-p). Round only the final result to 3 decimal places.",
      "expected": "0.008"
    },
    {
      "source_id": "qrdata.349",
      "file": "jobs_7.csv",
      "original_reference": "0.075",
      "diagnostic_id": "clarified-349",
      "question": "Using all rows, outcome y, treatment indicator t and covariates x0 through x16, estimate the effect of treatment on the treated (ATT) using the normalized augmented estimator below. Fit one unpenalized logistic regression of treatment on all covariates and separate ordinary least squares outcome regressions in both arms. Include intercepts and use main effects only. Predict on every row without sample splitting and truncate propensity p to [0.01, 0.99]. Start with the target group's mean predicted treated outcome minus mean predicted control outcome. Add the normalized weighted mean treated residual and subtract the normalized weighted mean control residual. Within the target arm use unit weights. In the other arm use p/(1-p). Round only the final result to 3 decimal places.",
      "expected": "0.054"
    },
    {
      "source_id": "qrdata.351",
      "file": "jobs_9.csv",
      "original_reference": "0.073",
      "diagnostic_id": "clarified-351",
      "question": "Using all rows, outcome y, treatment indicator t and covariates x0 through x16, estimate the effect of treatment on the treated (ATT) using the normalized augmented estimator below. Fit one unpenalized logistic regression of treatment on all covariates and separate ordinary least squares outcome regressions in both arms. Include intercepts and use main effects only. Predict on every row without sample splitting and truncate propensity p to [0.01, 0.99]. Start with the target group's mean predicted treated outcome minus mean predicted control outcome. Add the normalized weighted mean treated residual and subtract the normalized weighted mean control residual. Within the target arm use unit weights. In the other arm use p/(1-p). Round only the final result to 3 decimal places.",
      "expected": "0.063"
    },
    {
      "source_id": "qrdata.355",
      "file": "wage.csv",
      "original_reference": "4.90",
      "diagnostic_id": "clarified-355",
      "question": "Use wage divided by hours as the response and the indicator educ >= 12 as the sole regressor alongside an intercept. Estimate by unweighted OLS on complete records with positive hours. Report the slope. Round only the final result to 2 decimal places.",
      "expected": "4.44"
    },
    {
      "source_id": "qrdata.381",
      "file": "minwage.csv",
      "original_reference": "0.032",
      "diagnostic_id": "clarified-381",
      "question": "Restrict to chain burgerking. Using fullAfter and partAfter, compute each restaurant's full-time share fullAfter / (fullAfter + partAfter), excluding missing counts and nonpositive denominators. Compare the equal-weighted mean across all northNJ and southNJ stores pooled together with the equal-weighted PA mean. Report NJ minus PA. Round only the final result to 3 decimal places.",
      "expected": "0.031"
    }
  ]
}
```
