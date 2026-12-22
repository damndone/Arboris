# 统计核验补验与 Arboris 前端中断

**两组对照未完成。** 保留[原研究、八处诊断、数据字典、封存及回滚说明](2026-12-22-v192-statistical-claims.md)。前端候选 `b936c08a278e675423f5495a311a424ea57cc675`。停测后离线产品 `416a53aec2ccf433c9c3984c930b420a88b7d653`。正式固定面板仍是 v1.9.2 的 42/55 与 v1.9.1 的 39/55。公开 29 题用于诊断，不能代替面板或盲测。

## 同一前端候选

Arboris 内置浏览器，Review，免费 NVIDIA `nvidia/nemotron-3.5-super-vl-120b-a12b`，high，冻结 v2。锁定相同前端、题单和产品，两个模式各 29 题。36/36 次 TLS 预检通过。链式第 18 题的第二次请求连接失败，5.014 秒，录制为未发送，没有 HTTP 响应或用量。保留第 51 笔预留，未重试。前 50 笔已记录输入 1,848,769、输出 67,530 tokens，含第 18 题第一笔。每分钟最多 5 次，未用付费 API。中断及未开始单列。链式 17/29，统一 0/29，跨模式配对 0/29。

以下只比 02e908162 与本轮链式前 17 题，逐项核对题干、序号与 CSV 摘要。

| 口径 | 旧 | 新 |
|---|---:|---:|
| v2 正确／有完成标志 | 17/17、17/17 | 17/17、17/17 |
| 负工具回执／所有工具回执 | 6/43 | 2/34 |
| 受影响题数／执行失败 | 5/17、0/9 | 2/17、0/11 |
| 同目标恢复／另有目标不明 | 0/0、3 | 0/0、1 |
| 同名工具后续成功／错误 | 5/6 | 2/2 |
| 确认次数／额外催促 | 9、0 | 11、0 |
| v2 报未支持数字的题数 | 6/17 | 6/17 |
| Workbench 警告题／报警值 | 6/17、10 | 4/17、7 |
| 明确误报题／明确误报值占报警值 | 5/17、8/10 | 3/17、4/7 |
| 核验不可用题数 | 0 | 1 |
| 请求数／输入与输出 tokens | 54、2,017,716 和 72,258 | 49、1,813,857 和 66,947 |
| 每题总时长／服务端等待中位秒数 | 70.0、50.3 | 68.1、58.3 |

两次拒绝分别是计划多出未声明的 source 和 changes 内层 JSON 缺右括号。拒绝合理。后续同名成功不能证明原目标恢复。0/0 表示没有可判定样本。报警按同一回复中不同字面值计，误报占比不能估计全部正确主张的误报率。旧组保留一个舍入错误和一个截断值。新组另有一道未核验，不能当成无误报。用户等待与网络耗时有波动，观察值不能分离核验器开销。

## 停测后验证

- 第 7 题的计算图含元组，严格 JSON 写入失败。仅在 `numeric_grounding_claims.checked_delivery` 的写入边界转成有序数组，保留会话校验和历史图读取路径。隔离会话重放 17 份答案各两次，正文全部不变，每个阶段至多一条审计。第 7 题两个有序操作数和差值均可读回。
- `numeric_grounding_contrasts` 在同一分母上核对近似与精确百分数。配对差核对两个均值、顺序、符号和单位。有效人数使用已登记的原始缺失率唯一往返，比较时绑定用户给出的同列样本量。4 个可复算的值分别为 61.42%、1,154、0.68 和 2.9。固定回答回放中四项误报消失。3.841、0.014、1.96 缺当时推断回执，继续提示。前端成绩未改写。
- 前端候选另含通用参数类型分支、可见操作与来源提示、跨表示的重试计数和旧日志兼容。只允许普通产品在尚未建连时按已有预算重试。评测的用量守卫始终优先。清单外改动包括会话审计序列化、参数与传输、定向测试、默认 pytest 收集及[18 份](2026-12-22-v192-agent-research-history.tar.gz)和[2 份](2026-12-22-v192-operations-history.tar.gz)历史报告无损归档。无模型或题号分支，无新依赖。
- 同一组 29 题录制在两个产品提交均为 118 个对齐结果一致、24 次拒绝一致、0 题结果分歧。另有 148 次请求不完全匹配。零模型调用。旧 02e908162 两组完整固定回答分别仍为 29/29 与 28/29，警告合计由原核验器 6/58 降至 4/58，仍有补概率及分母归属问题。098a33934 前 16 题回放 16/16，原 8 处中 7 个误报解除，1 个样本推导修正。
- 两次开发及验证集均为 1,120 份回答，正确主张核验 1,312/1,312，定位矛盾 736/736，修订 651/736，缺证 160/160，漏答拦截 96/96。真实投影补测命中 139/139 个有效目标，100 个正例均无警告或改写。另 120 个换源输出不变。未重评内部留出，原 1 个正确主张被判缺证的失误仍计入。901 项相关测试通过，32 条规则无违规。默认 pytest 已实测收集 9 项题库测试。
- 主机可用 5.7 GiB，压缩 10.1 GiB，交换 7.4 GiB。性能 A/B 未准入。两轮录制回放压缩后各新增 21,790,720 物理字节，链式与统一准备目录各新增 29,745,152 和 6,615,040 字节。历史评测、用户数据和未知账目保留。未执行全量发布门禁，未发布。

## 复现

在版本工作区根目录运行。下列命令不会开启留出集。完整题库与独立金标准可按原研究的封存流程复现。旧产物若有变化会拒绝覆写。独立开关为 `WORKBENCH_STATISTIC_REPAIR=0` 与 `WORKBENCH_STATISTIC_CLAIMS=0`，重启后生效。完整回退本轮产品按逆序撤销 `416a53aec`、`336439254`、`b936c08a2`、`7f071c1ac`、`681364f2b` 的产品路径，保留日志和开发线。

```sh
set -e
export PYTHONPATH=.:backend:scripts PYTHONDONTWRITEBYTECODE=1
ev=evaluations/v1.9.2/statistical-claims
py=.venv/bin/python
python3 scripts/storage_guard.py --estimate-gb 0.3
$py -m pytest -q "$ev/test_bank.py" tests/test_v192_statistic_evidence.py
for s in dev validation; do
  $py "$ev/run.py" generate "$s"
  $py "$ev/run.py" validate "$s"
  $py "$ev/run.py" baseline "$s"
  $py "$ev/run.py" candidate "$s" --name graphproof
  $py "$ev/run.py" report "$s" --name graphproof
done
$py "$ev/run.py" candidate validation --case 05031c89cefc1bd1c0c0c356
```

若本机保留此次前端档案，可在同一 shell 中隔离复核终答。仅写临时会话。

```sh
PYTHONPATH="$ev:$PYTHONPATH" $py - <<'PY'
from history import OUT, ROOT, context_before
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from workbench.agent.numeric_grounding_claims import checked_delivery
from workbench.agent.session import JsonlSessionRepository
root = ROOT / "arboris-ui-b936c08a2-20261222-chain"
cases = sorted(root.glob("tasks/*/grade.json"))
assert len(cases) == 17
with TemporaryDirectory(dir=OUT) as tmp:
    repo = JsonlSessionRepository(Path(tmp))
    for case in cases:
        sid = case.parent.name
        text, messages = context_before(case.parent)
        repo.create_session(sid, chain_id=sid, role="chain")
        agent = SimpleNamespace(session_id=sid, repository=repo, _steps_used=1)
        result = checked_delivery(agent, text, messages, "cmd")
        assert result == checked_delivery(agent, text, messages, "cmd")
        print(sid, result[0]==text, [f.text for f in result[1]])
PY
```

原始证据根目录为 `local/test-evidence/statistical-claims/continuity-a9762b89d`，包括 `metrics-17.log`、`matched-17.log`、`delivery-check-2.log`、`stop-receipt.log` 及 `totals-graphproof.log`。前端目录在 `local/agent-eval/arboris-ui-b936c08a2-20261222-{chain,unified}`，链式预算 SHA-256 为 `0dad583a19d29c6af6403630affc2a52bc5cf5c2e693d14e27efd7fd4ad6907b`。
