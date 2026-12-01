import json

from workbench.agent.numeric_grounding import check


def messages(test="wald_chi2", distribution="chi2(1)"):
    target = {"owner_run_id": "r", "op_node_id": "model:iv"}
    packet = {"operation_target": target, "node_summary": {"params": {"model_type": "iv_2sls"}}}
    diagnostic = {"first_stage_statistic": 30.42, "first_stage_f": 30.42 if test == "partial_f" else None, "test": test, "reference_distribution": distribution,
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


def test_first_stage_table_binds_the_statistic_to_its_numeric_cell():
    saved = messages()
    for table in (
        "| 第一阶段 F 统计量 | 30.42 |",
        "| First-stage F | 30.42 |",
        "| Model | First-stage F | Wald χ² |\n|---|---:|---:|\n| IV | 30.42 | — |",
        "First-stage diagnostics\n\n| F | p |\n|---:|---:|\n| 30.42 | — |",
        "| Stage | F |\n|---|---:|\n| 第一阶段 | 30.42 |",
    ):
        assert check(table, saved), table
        assert not check(table, messages("partial_f", "F(1,300)")), table
    for table in (
        "| Model | First-stage F | Wald χ² |\n|---|---:|---:|\n| IV | — | 30.42 |",
        "| 第一阶段 F 统计量 | 未报告 |\n| Wald χ² | 30.42 |",
        "| First-stage F threshold | 10 |",
        "| Test | Conventional threshold |\n|---|---:|\n| First-stage F | 10 |",
        "| Full model F | 30.42 |",
        "| Model | F |\n|---|---:|\n| outcome | 30.42 |",
    ):
        # Isolate the reference-family guard from the general numeric check.
        from workbench.agent.completion_iv_claims import first_stage_conflict
        assert first_stage_conflict(table, saved) is None, table


def test_exhausted_publication_uses_the_registered_diagnostic_or_withholds_the_statistic():
    from workbench.agent.completion_iv_claims import corrected_first_stage
    saved = messages()
    source = json.loads(saved[-1]["content"])
    source["output"]["result_summary"]["iv_diagnostics"] = {
        "status": "available", "identification": "just", "source": {"model_id": "iv", "run_id": "r"},
        "weak_instruments": {**source["output"]["result_summary"]["checks"][0]["evidence"],
                             "first_stage_f": None, "threshold": None, "caution_threshold": None}}
    saved[-1] = {**saved[-1], "content": json.dumps(source)}
    comparison = "| Model | OLS | IV |\n|---|---|---|\n| Outcome | wages | wages |"
    invalid = "## Comparison\n\n" + comparison + "\n\n## Diagnostic\n\n| First-stage F | 30.42 |"
    output, missing = corrected_first_stage(invalid, saved, "en")
    assert not missing and comparison in output and "| First-stage F |" not in output
    assert all(x in output for x in ("Wald χ²(1) = 30.420000", "No first-stage F", "threshold", "exactly identified"))
    assert not check(output, saved)
    unavailable, missing = corrected_first_stage(invalid, saved[:-1], "en")
    assert missing and "could not be verified" in unavailable and "30.42" not in unavailable and comparison in unavailable
    assert corrected_first_stage(invalid, messages("partial_f", "F(1,300)"), "en") is None
