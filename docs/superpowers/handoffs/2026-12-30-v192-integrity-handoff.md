# Arboris v1.9.2 数据与敏感性分析核查

2026 年 12 月 30 日。用户要求在当前主线按前次复现的顺序修好三项，接续 Y63。沿用[主线方法](2026-12-28-v192-main-codex-handoff.md)，以 [Y64–Y66 清单](2026-12-30-v192-integrity-tasks.json) 为本轮边界。起点 0c820cd384cc182e2ba936f46ada811679039897，开发线 v1-9-2。仍使用现有工作树和本地分支。原表和已有证据不动。每项先让回归测试失败，再实现并用本机 R 和 Stata 独立对照。

依次核导出整数、CS 敏感性断档、重编码。新分析采用已标明版本的处理，旧结果和旧分析重跑保持不变。重编码遵循[已定规则](../evaluations/2026-12-28-v192-rust-connection-decisions.md)。不接入新引擎，不合并 Rust 分支。只使用合成数据和公开夹具。浏览器验收关闭外部模型，分别从手动路径验证“合并后还能精确导出编号吗”“为什么缺一期时无法计算敏感性区间”“重编码后编码值和缺失值是否保留”。每次操作等待结果上限 30 秒，核对桌面、窄屏和主题。沿用资源预算 1.05，不做正式性能测试。

代码提交后仅一次整批，原始证据留在工作树 local/ 下。保留已有证据，结果和发版说明草稿写在 evaluations 文档目录。禁止访问封存集、调用真实模型、运行完整 gate 或进行发布操作。

```sh
.venv/bin/python evaluations/v1.9.2/main-line/main_line.py full docs/superpowers/handoffs/2026-12-30-v192-integrity-tasks.json Y64 Y65 Y66
.venv/bin/python scripts/handoff_check.py check docs/superpowers/handoffs/2026-12-30-v192-integrity-tasks.json
```
