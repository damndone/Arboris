# v1.9.2 主线 Y70–Y79

在 `workbench-v1.9.2-r2` 的 `d6d0bcb4c` 接续 [Y67–Y69](2026-12-31-v192-safeguards-handoff.md)，使用同一工作树和开发线。见[本批清单](2026-12-31-v192-accuracy-tasks.json)和[主线流程](2026-12-28-v192-main-codex-handoff.md)。每项先用通用反例复现，再修正式入口，核对新旧版本、独立参照和失败边界。仅改清单进度。保留本地旧证据和失败记录。使用合成资料，禁用模型，不读封存集，不改预算，不跑正式性能或完整 gate，不发布。

本机浏览器实测每次操作目标为 30 秒以内。核对桌面与手机、主题与可见结果。资源上限仍按 1.05，交互检查不当作正式测量。按任务顺序核实下列用户问题。

- Y70–Y71　“把 007 设为缺失会删哪一组”“选择长编号时能看到同一批行吗”
- Y72–Y75　“同一天才进入的人算进来了吗”“每一期比较的是同一批人吗”“加同一个常数后结果对吗”“排除空白时错误文字去哪了”
- Y76–Y79　“这个分解能解释我的回归吗”“完全拟合为什么还有区间”“不同地区重现能选中同一批记录吗”“这句话的数字对应哪一行”。未在界面公开的诊断、重算与回答检查另用保存文件、R、Stata 和离线反例核对。

所有代码提交后执行一次下方整批命令。原始证据放在 `local/v192-accuracy-20261231/`，报告放入 `docs/superpowers/evaluations/2026-12-31-v192-accuracy.md`，历史影响保留至正式发版说明。旧清单按原收尾提交检查。

```sh
.venv/bin/python evaluations/v1.9.2/main-line/main_line.py full docs/superpowers/handoffs/2026-12-31-v192-accuracy-tasks.json Y70 Y71 Y72 Y73 Y74 Y75 Y76 Y77 Y78 Y79
.venv/bin/python scripts/handoff_check.py check docs/superpowers/handoffs/2026-12-31-v192-accuracy-tasks.json
```

验证提交 `b8f8a290a`。[结果与边界](../evaluations/2026-12-31-v192-accuracy.md)。保留三次记录。未发布。
