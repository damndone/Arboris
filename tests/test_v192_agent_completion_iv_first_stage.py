import json

from workbench.agent.numeric_grounding import check


def messages(test="wald_chi2", distribution="chi2(1)"):
    target = {"owner_run_id": "r", "op_node_id": "model:iv"}
    packet = {"operation_target": target, "node_summary": {"params": {"model_type": "iv_2sls"}}}
    diagnostic = {"first_stage_statistic": 30.42, "test": test, "reference_distribution": distribution,
                  "strength_certified": False, "verdict": "unassessed" if test == "wald_chi2" else "caution"}
    output = {**target, "result_summary": {"checks": [{"check_id": "iv.first_stage_strength", "evidence": diagnostic}]}}
    return [{"role": "system", "name": "workbench_context", "content": "Workbench\n" + json.dumps(packet)},
            {"role": "user", "content": "Interpret the first stage."},
            {"role": "tool", "name": "inspect_result_summary", "content": json.dumps({"ok": True, "output": output})}]


def test_saved_reference_distribution_controls_the_first_stage_interpretation():
    saved = messages()
    assert check("第一阶段 F = 30.42。", saved)
    assert check("| Wald χ² | 30.42 | 对应单一工具变量的第一阶段 F 统计量 |", saved)
    assert check("First-stage Wald χ² = 30.42 exceeds 10, so the instrument is strong.", saved)
    assert not check("Wald χ² = 30.42. F=10 does not apply. Instrument strength is not certified.", saved)
    assert not check("第一阶段 Wald χ² = 30.42，没有提供 F 统计量。", saved)
    assert not check("First-stage F = 30.42.", messages("partial_f", "F(1,300)"))
    old_chat = {**saved[-1], "name": "read_project_conversation"}
    assert check("第一阶段 F = 30.42。", [*saved[:-1], old_chat])


def test_wrong_check_owner_cannot_supply_the_selected_models_f():
    selected = messages()
    other = json.loads(messages("partial_f", "F(1,300)")[-1]["content"])
    other["output"]["owner_run_id"] = "other"
    finding, = check("第一阶段 F = 30.42。", [*selected[:-1], {**selected[-1], "content": json.dumps(other)}])
    assert "inspect_result_summary" in finding.closest[0]
    assert not check("第一阶段 F=10 的阈值不适用。", selected)
