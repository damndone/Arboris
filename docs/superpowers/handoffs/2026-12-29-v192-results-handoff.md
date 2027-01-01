# v1.9.2 结果核查与修复

这是 Y49–Y55 的后续清单，沿用 [主线工作方法](2026-12-28-v192-main-codex-handoff.md)，以 [Y56–Y63 的范围和验收要求](2026-12-29-v192-results-tasks.json) 为准。用户在 2026-12-29 要求按调查顺序修好当前仍存在的问题，旧结果和旧分析重跑不变，保留本地提交，不发版。

使用原工作树和分支，开发线 v1-9-2。起点为 79852f87072238ca3eaea032e849a0b83ab19299。先用合成数据重现，再改代码。统计对照用本地 R 和 Stata，只保留脱敏结果。既有清单、旧证据、发布版本均不修改。原调查保存在工作树 local/v192-ordinary-audit-20261229。最终交接依据为项目内测试、复现材料及结果报告。

在开发提交干净、没有其他重任务并通过存储检查之后执行一次本批整套。使用 WORKBENCH_TEST_EVIDENCE_BATCH 隔离多批测试，保留旧回放。禁止访问留出集、发送模型请求或测正式性能。

```sh
.venv/bin/python evaluations/v1.9.2/main-line/main_line.py full docs/superpowers/handoffs/2026-12-29-v192-results-tasks.json Y56 Y57 Y58 Y59 Y60 Y61 Y62 Y63
.venv/bin/python scripts/handoff_check.py check docs/superpowers/handoffs/2026-12-29-v192-results-tasks.json
```

浏览器用本地合成数据。成功用例在打开结果后能核对参数、推断区间和模型解释。错误用例明确拒绝，修正输入后可重试。旧分析有复查依据，不覆盖原件。各用例等待结果上限 30 秒，桌面和手机宽度均不遮挡信息，切换主题后仍可读。沿用仓库的 1.05 性能预算，未做正式验证前不声称达标。
