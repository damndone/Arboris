# v1.9.2 主线 Y67–Y69

从 Y64–Y66 收尾提交 `e0435fd2a` 接续。[Z6](2026-12-31-v192-storage-tasks.json) 先解决净增长预算，按历史事件重建原回顾，见下方恢复命令。开发线保持开放，使用指定工作树和分支。沿用[主线约定](2026-12-28-v192-main-codex-handoff.md)和[本批清单](2026-12-31-v192-safeguards-tasks.json)，仅更新进度。先保留失败证据，再依次修复长整数转换、极大事件跨度、发送时点。复核 Y64–Y66 和受影响版本，在正式说明路径保留草稿。不推送、不发版、不访问封存集、不联网评测，不改预算、计时门槛或主机设置，不运行正式性能测量和完整 gate。

浏览器验收使用本机合成项目和手动操作，关闭模型。“合并或设置缺失后长编号是否保留”“有大段时间缺口时能否计算敏感性区间”均要求在 30 秒内看到可复查的结果或明确拒绝，检查桌面、手机和主题。Y69 属于离线评测工具，使用多进程模拟发送和原限速断言，产品界面仅能检查相关本地工作流无回归。资源标准仍为 1.05。本机 R 和 Stata 独立核对数值。旧版在原始输入上复算，保留旧文件。

```sh
.venv/bin/python scripts/devline_control.py read-retrospective --line v1-9-2 --snapshot
.venv/bin/python evaluations/v1.9.2/main-line/main_line.py full docs/superpowers/handoffs/2026-12-31-v192-safeguards-tasks.json Y67 Y68 Y69
.venv/bin/python scripts/handoff_check.py check docs/superpowers/handoffs/2026-12-31-v192-safeguards-tasks.json
```

本批原始记录保留在 `local/v192-safeguards-20261231/`。原定一轮，首次失败后获准追加一轮。上述命令仅作记录。初始压缩回顾可比对 `git show e0435fd2a:.agent/devlines/v1-9-2/RETROSPECTIVE.md`，即使开发线今后重新生成了新的回顾，仍可从该提交取回当时原件。

## 本地验收

首次整批在 `1cff8708c` 有 3 项失败。用户随后授权追加一次。在修正提交 `31ec7ac34` 上用原命令重新核验，保留首次全部证据。后续仅追加交接、结果、发版草稿和开发线记录。详见[本机复核及限制](../evaluations/2026-12-31-v192-safeguards.md)和[旧版影响提醒](../../releases/v1.9.2-release-notes.md)。保留这份提醒供 GitHub 发版使用。尚未冻结或发布。不要仅凭本批离线结果判断线上模型、正式性能或完整 gate 已达标。

- Z6 在 `3c98717eb` 收尾。按当时状态复核用 `.venv/bin/python scripts/handoff_check.py check docs/superpowers/handoffs/2026-12-31-v192-storage-tasks.json --at 3c98717eb`。历史清单按各自收尾提交检查，最新清单按当前分支检查。
- Y67 对应 `82c9db952`、`1cff8708c`、`31ec7ac34`，Y68 对应 `4f67965f0`、`95f823270`，Y69 对应 `bbbf26241`。完整验证已经执行。本次追加授权已经用完。核查原始文件用 `shasum -a 256 -c local/v192-safeguards-20261231/safeguards-sha256`。
- 浏览器复核时使用未用过的 NAME，先 `.venv/bin/python evaluations/v1.9.2/main-line/main_line.py preview NAME`，另一个终端在这个工作树运行 `PYTHONPATH=backend:scripts:tests:evaluations/v1.9.2/integrity:. .venv/bin/python -B evaluations/v1.9.2/safeguards/browser_cases.py NAME`。打开本次清单的合成项目，实际核对 Data、Tables、Report、导出和重编码，最后只停止本次预览。模拟传输用清单中的测试，不能用真实请求代替。
