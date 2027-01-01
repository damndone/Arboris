# 认证题回放与评测证据留存

本次在 workbench-v1.9.2 工作树验证，未调用模型。规则适用于这棵树的评测入口。旧版工作树和历史报告保留当时的题目与分母。

## 如何使用这些材料

| 材料 | 能回答的问题 | 本轮核对 |
|---|---|---|
| [统计主张题库](../../../evaluations/v1.9.2/statistical-claims) | 给定证据和回答，能否定位数字错误、拒绝缺证断言并保护正确内容 | 开发 840 份、验证 280 份。输出与已有 graphproof 逐项相同。正确主张 1,312/1,312，矛盾定位 736/736，修复 651/736，缺证 160/160，漏答拦截 96/96，正确主张改坏 0/1,312 |
| [内部留出原始报告](2026-12-22-v192-statistical-claims.md) | 不同计算结构上的历史表现 | 冻结候选 d2c86ae04 的 280 份中 279 份全对，184/184 条矛盾定位，327/328 条正确主张通过。一处跨行单位误判为缺证，未通过零退化要求。此次只核对文件摘要，未重跑留出 |
| [认证 QRData](../../../evaluations/v1.9.2/qr55-certification/README.md) | 固定模型回复时，工具判定是否退化 | 29/29 运行完毕。与 93e3d480c4e2 的同题记录逐项对比，首个工具差异 29/29 一致。与早期录制比较，7 题有分歧，其中 4 题首次分歧由拒绝变为接受，3 题反向。82 个对齐结果、128 处请求不完全匹配，分歧后的步骤不作因果解释 |

统计题库的 200 个母题来自 40 种主计算。每个母题有 7 份回答，包含正确原答、正确改写、数值错误、归属错误、缺证、复合错误或漏答、换源对照。按主计算结构分为 24/8/8 三组。原有 15 项文件校验、688 项历史取证及可见题、评分、报告三个独立 ZIP 的摘要均匹配。三个包位于 `local/test-evidence/statistical-claims/claims-v1/`。可见包用于推理，评分包只供隔离评分。保留整套约 20 MB 本地研究证据。

构建自己的 Agent 基准时，把已反复使用的 29 题和现有统计题库用于回归。另按数据来源、计算结构、母题整体隔离新盲测，同源改写均归同一组，先锁定答案、容差、审批流程和失败口径。只在开发分区调试。新盲测单独记录自主选工具、执行、审批、恢复、证据与最终答案。模型遵守 Review 等待批准时，分别统计等待和批准后的结果。原始回放不能测出模型重新规划或端到端正确率。

## 日常运行

在版本工作树根目录使用 Python 3.14。现有本地 `local/replay-check/panels.json` 只启用 `qr-certified-ask`。此前配置保存在 `local/archive-store/panels-before-qr29.json`。录制目录名仍含 qr55。实际选题以冻结的 `retest_panels.QR_CERTIFIED` 为准。29 题缺任一题时日常检查失败。单题诊断可显式指定认证子集。已剔除的 26 题仅供历史核对。独立开发和其他非 QR 套件可单独指定。

```sh
export PYTHONPATH=.:backend:scripts PYTHONDONTWRITEBYTECODE=1
py=.venv/bin/python
$py scripts/agent_eval/replay_check.py --workers 4
$py scripts/agent_eval/replay_retention.py
$py -m pytest -q tests/test_replay_retention.py tests/test_archive_store.py tests/test_agent_eval_replay_registration.py tests/test_round_registry.py
```

同一工作树状态、配置、题干、数据与录制内容匹配时自动复用完整结果。已实测第二次调用登记表与输出目录不变。确需独立复测可使用 `--no-reuse`。本轮最终结果为 `local/replay-check/c3ee6cd7ce17-3159c85974b3-bfc45097e8b0f1eb.json`。外部套件默认选认证题，原有预算、授权和显式选题限制保留。数字题库的生成与评分命令见[独立复现流程](2026-12-22-v192-claims-continuity.md)。

## 留存、清理和恢复

- 成功完成回放后按入口和题集轮换，保留最早完整轮、最近两轮及额外指定的基线。在回放报告所在目录或批次目录放置 `KEEP` 文件可以固定证据。保留重试、未完成、失败、已有冷存储指针及存在分歧的开发回放。真实评测的原题、原始录制、账本和评分不参加轮换。正常完成的实测可以无损压缩。
- `scripts/agent_eval/replay_retention.py` 默认预览，添加 `--apply` 执行。只将完整的离线 `qrdata40` 生成目录交给已有 `archive_store`，核对归档、逐文件摘要和原件，再移除清单列出的副本。报告、登记和每轮 `replay-archive.json` 保持可查。脚本遇到不可判定的输入会保留。归档应与清单及索引一同备份，单机归档无法防范磁盘损坏。
- 本机两批索引是 `local/archive-store/qr-retention-20261222.json` 和 `dev-retention-20261222.json`。19 轮 QR 与 115 轮开发回放共 848 个任务、79,648 个文件。逻辑大小约 3.01 GB，压缩包约 177 MB，清单约 29 MB。首次完整试恢复 3,906 个成员。全部包复核通过，848 项旧登记仍识别为已执行。工作区 local 从约 5.26 GB 到约 4.46 GB，含本次新回放。其他工作树只对可安全处理的副本做透明压缩与写时复制，未改动历史源码。最后存储检查仍提示 794,624 字节的重复上传分配，未强制替换。

下面以一轮历史回放为例恢复到新目录，保留原记录与归档。恢复结果的 `ask/` 对应原来的 `qrdata40/ask/`。

```sh
set -e
py=.venv/bin/python
receipt=local/agent-eval/stream-replay-8cf37979a-20261221/replay-archive.json
sha=$($py -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$receipt")
$py scripts/archive_store.py verify "$sha"
dest=$(mktemp -d)
$py scripts/archive_store.py restore "$sha" "$dest"
echo "$dest"
```
