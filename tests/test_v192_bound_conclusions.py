"""Interpretation, attribution and values must describe the same visible result."""
import pytest

from consistency_cases import design_fit, survey_data
from test_agent_report_tools import project as report_project, run
from test_numeric_grounding import _tool
from tests.test_agent_iv_ar_operation import products, products_with_ar
from tests.test_manual_reports import report_case
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.context_tools_support.requests import InspectProjectModelCoefficientsRequest
from workbench.agent.numeric_grounding_claims import C, U, V, checked_draft


@pytest.fixture(scope="module")
def receipt(tmp_path_factory):
    folder, _ = design_fit(tmp_path_factory.mktemp("coefficient"), survey_data(.2))
    result = NodeOperationContextProvider(folder.parent.parent).inspect_project_model_coefficients(
        InspectProjectModelCoefficientsRequest(run_ids=(folder.name,), terms=("x",)))
    row = result["models"][0]["coefficients"][0]
    assert row["p_value"] == pytest.approx(.4011273723124692, abs=1e-12)
    return folder.name, [_tool(result, "inspect_project_model_coefficients")]


def verify(sentence, evidence, valid, role=None):
    review, first, last = checked_draft(sentence, evidence)
    assert review.text == sentence and first == last
    assert bool(last) != valid, (sentence, last)
    assert all(sentence[c.start:c.end] == c.observed for c in review.claims)
    if role:
        assert any(c.role == role and (c.status == V if valid else c.status in (C, U))
                   and c.reason and (not valid or c.source) for c in review.claims), review.claims


@pytest.mark.parametrize("role,phrase,right,wrong", [
    ("direction", "The estimate for x is {} (0.18684).", "positive", "negative"),
    ("direction", "x 的估计系数为{}，估计值为 0.18684。", "正", "负"),
    ("direction", "The coefficient on x {}.", "is not negative", "is not positive"),
    ("direction", "x has a {} coefficient.", "positive", "negative"),
    ("direction", "x 的系数{}。", "大于零", "小于零"),
    ("interval", "The 95% confidence interval for x {} zero: [-0.31923, 0.69292].", "includes", "excludes"),
    ("interval", "x 的 95% 置信区间{}零。", "包含", "不包含"),
    ("interval", "The CI for x {} 0.", "does not exclude", "does not cover"),
    ("interval", "x's confidence interval {} zero.", "straddles", "does not cross"),
    ("decision", "We {} the null hypothesis that the coefficient on x is zero at the 5% level (p = 0.40113).",
     "cannot reject", "reject"),
    ("decision", "x 的 p 值是 0.40113，在 5% 水平下{}原假设。", "不能拒绝", "拒绝"),
    ("decision", "For x we {} H0 at α = 0.05.", "fail to reject", "reject"),
    ("decision", "For x the null hypothesis {} at the 5% level.", "was not rejected", "was rejected"),
    ("decision", "x 的零假设{}。", "未被拒绝", "被拒绝"),
])
def test_conclusion_and_its_negation_cannot_both_pass(receipt, role, phrase, right, wrong):
    _, messages = receipt
    verify(phrase.format(wrong), messages, False, role)
    verify(phrase.format(right), messages, True, role)


@pytest.mark.parametrize("short", [False, True])
@pytest.mark.parametrize("template", [
    "Run {} shows x: 0.18684 (SE 0.20682, p = 0.40113).",
    "运行 `{}` 中，x 的估计系数为正。",
])
def test_a_similar_run_name_is_not_a_reference(receipt, short, template):
    rid, messages = receipt
    shown = rid[-8:] if short else rid
    other = shown[:-1] + ("1" if shown[-1] != "1" else "2")
    verify(template.format(other), messages, False, "run")
    verify(template.format(shown), messages, True, "run")


def fit(run_id, term, b, p, lo, hi, level=.95):
    return dict(run_id=run_id, confidence_interval=dict(level=level),
                coefficients=[dict(term=term, estimate=b, p_value=p, ci_lower=lo, ci_upper=hi)])


north = fit("20261210_123400_000001_aaaabbbb", "depth", -.77, .032, -.88, -.19)
south = fit("20261211_123401_000002_22223333", "depth", .21, .61, -.28, .65)
west = fit("20261212_123401_000003_aaaabbbb", "length", .29, .23, -.1, .6)


@pytest.mark.parametrize("sentence", [
    "Run 22223333: depth is negative.", "Run aaaabbbb: depth is positive.",
    "Run 22223333: depth: -0.77 (p = 0.032).", "Run 22223333: depth: p < 0.05.",
    "Run 22223333: the 95% CI for depth excludes zero.", "Run aaaabbbb: depth: 0.21.",
    "Run 22223333: for depth, reject the null at the 5% level.",
    "Run aaaabbbb: reject H0 for depth at the 1% level.",
    "Run aaaabbbb: the 90% confidence interval for depth excludes zero.",
    "Run 22223333: for depth, the 95% CI includes zero, but we reject the null at the 5% level.",
    "The coefficient of depth is negative.", "The interval for depth includes 0.",
])
def test_another_run_cannot_lend_its_values_or_interpretation(sentence):
    verify(sentence, [_tool(dict(models=[north, south]))], False)


@pytest.mark.parametrize("sentence", [
    "Run aaaabbbb: depth is negative.", "Run 22223333: depth is positive.",
    "Run aaaabbbb: depth: -0.77 (p = 0.032).", "Run 22223333: depth: p > 0.05.",
    "Run 22223333: the 95% CI for depth includes zero.",
    "Run aaaabbbb: reject H0 for depth at the 5% level.",
    "Run aaaabbbb: do not reject H0 for depth at the 1% level.",
    "Run aaaabbbb: depth is negative. Run 22223333: depth is positive.",
    "If the confidence interval excludes zero, reject the null at that level.",
    "若系数为负，则需要复查。", "A negative control is a different variable.",
    "Run the model with depth and check whether its coefficient is positive.",
])
def test_valid_statements_are_preserved_including_rules_and_instructions(sentence):
    verify(sentence, [_tool(dict(models=[north, south]))], True)


def test_ambiguous_short_id_requires_an_unambiguous_run_even_when_the_terms_differ():
    evidence = [_tool(dict(models=[north, west]))]
    verify("Run aaaabbbb: depth is negative.", evidence, False, "run")
    verify(f"Run {north['run_id']}: depth is negative.", evidence, True, "run")


def test_matching_sign_and_null_decisions_are_checked_for_each_term_not_the_paragraph():
    evidence = [_tool(dict(models=[north, west]))]
    for sentence in ("depth is negative and length is positive.", "depth 的系数为负，但 length 的系数为正。",
                     "Reject the null for depth at 5%, but do not reject H0 for length at 5%."):
        verify(sentence, evidence, True)
        verify(sentence.replace("depth", "other").replace("length", "depth").replace("other", "length"),
               evidence, False)


def test_boundaries_and_missing_fields_cannot_be_replaced_by_other_statistics():
    data = [_tool(fit("left", "result", 0., .05, 0., .7))]
    verify("The coefficient for result is positive.", data, False, "direction")
    verify("The CI for result includes zero.", data, True, "interval")
    verify("The CI for result crosses zero.", data, False, "interval")
    verify("Reject the null for result at 5%.", data, False, "decision")
    verify("For result, we cannot reject H0 at 5%.", data, True, "decision")
    verify("The CI for result excludes zero.", [_tool(dict(term="result", estimate=1.))], False, "interval")
    verify("The estimate for result is positive.", [_tool(dict(term="result", p_value=.002))], False, "direction")
    verify("We reject H0 for result at 5%.", [_tool(dict(term="result", estimate=.05))], False, "decision")


def test_an_unavailable_or_nonzero_null_does_not_borrow_the_test_against_zero(receipt):
    _, messages = receipt
    for body in ("The estimate for x is negative.", "The CI for x excludes zero.", "Reject H0 for x at 5%."):
        verify(body, [_tool(dict(status="failed", **south))], False)
    verify("For x we cannot reject the null that x equals 1 at 5%.", messages, False)
    verify("For x, the 95% CI includes 1.", messages, False)


def test_report_save_uses_the_same_checks_as_chat_and_keeps_last_valid_prose(report_project):
    from workbench.agent.report_tools import report_save_tool, ToolVisibleError
    from workbench.agent.session import JsonlSessionRepository

    report_project.select({"coefficient/depth/estimate": north["coefficients"][0]["estimate"]})
    JsonlSessionRepository(report_project.root/"workbench").append("s","message",_tool(north))
    save = report_save_tool(report_project.root, session_id="s")
    args = dict(run_id="run_1", title="Direction", text="The coefficient on depth is negative.")
    run(save, args)
    with pytest.raises(ToolVisibleError, match="REPORT_NUMBER_UNVERIFIED"):
        run(save, dict(args, text="The coefficient on depth is positive."))
    assert [r["text"] for r in report_project.saved] == [args["text"]]


@pytest.mark.parametrize("statement", [
    "The coefficient for absent is negative.", "The 95% CI for absent excludes zero.",
    "Reject the null for absent at 5%.", "Run aaaabbbb: the coefficient for length is negative.",
    "Run aaaabbbb: the coefficient for depth is negative (0.29).",
    "Run aaaabbbb: the 95% confidence interval for depth excludes zero: [-0.10, 0.60].",
    "Run aaaabbbb: depth is negative (p = 0.23).",
    "Run aaaabbbb: the estimate for depth is negative. Run aaaabbbb: depth is positive.",
    "length: we accept the null hypothesis.", "length 的 p 值是 0.23，接受原假设。",
    "Run aaaabbbb: depth is significantly positive.",
    "The null hypothesis for depth is not rejected at 5%.",
])
def test_statements_cannot_invent_a_term_mix_bounds_or_accept_a_null_as_proven(statement):
    verify(statement, [_tool(dict(models=[north, west | {"run_id":"other"}]))], False)


@pytest.mark.parametrize("statement", [
    "The estimated coefficient is negative.", "The coefficient on depth is negative (−0.77).",
    "depth 的系数只需校正一次。", "The coefficient is tested against a positive control.",
    "depth 的系数为负，修正后的区间仍然排除零。", "depth 的系数在 5% 水平下显著为负。",
    "The confidence interval for depth does not include zero.",
    "Reject the null for depth when tested at the 5% level.",
])
def test_correct_compact_prose_and_lookalikes_are_preserved(statement):
    verify(statement, [_tool(north)], True)


def test_ambiguous_statistics_require_a_specific_row_even_when_a_bound_is_missing():
    missing = {**north, "coefficients":[dict(term="depth", estimate=.18, p_value=None)]}
    messages = [_tool(dict(models=[north,missing]))]
    verify("Run aaaabbbb: reject the null for depth at 5%.", messages, False)
    verify("Run aaaabbbb: the CI for depth excludes zero.", messages, False)


@pytest.mark.parametrize("text", [
    "Reject the null for length when tested at 5%.",
    "length is significantly positive.", "length 的系数显著为正。",
    "The confidence interval for length excludes zero, even when allowing for sampling error.",
])
def test_a_conditional_word_after_an_observation_is_not_a_rule(text):
    verify(text, [_tool(west)], False)


def test_no_verification_on_an_overlong_list_of_verbal_claims():
    verify("depth is negative. " * 513, [_tool(north)], False)


def test_an_unspecified_level_may_not_choose_between_standard_cutoffs():
    verify("depth 的系数显著为负。", [_tool(north)], False)


@pytest.mark.parametrize("statement", [
    "The coefficient for absent is negative.", "The 95% CI for absent excludes zero.",
    "Reject the null for absent at 5%.", "absent 的系数为负。", "absent 的置信区间不包括零。",
    "depth is negative (0.77).", "The estimate on depth is negative (−0.88).",
    "depth is significant at 5%, so we accept the null.",
])
def test_a_single_visible_row_cannot_justify_another_subject_or_quantity(statement):
    verify(statement, [_tool(north)], False)


def test_predicates_with_long_numbers_or_conflicting_provenance_are_not_verifiable():
    verify("The CI for depth excludes 1e999999999999999999999999999.", [_tool(north)], False)
    disputed = dict(north, evidence_ref=dict(run_id="mismatch"))
    verify("Run aaaabbbb: the coefficient of depth is negative.", [_tool(disputed)], False)
    verify("For length, H0: length = 1 cannot be rejected at 5%.", [_tool(west)], False)


@pytest.mark.parametrize("prefix", ["When tested at 5%, ", "At the 5% threshold, ", "After fitting the model, "])
def test_observed_decisions_are_checked_even_if_the_level_is_introduced_first(prefix):
    verify(prefix + "we reject the null for length.", [_tool(west)], False)
    verify(prefix + "we do not reject the null for length.", [_tool(west)], True)


@pytest.mark.parametrize("phrase", [
    "At the 5% level, we {} the null for depth.",
    "When tested at 5%, we {} the null for depth.",
    "在 5% 的显著性水平下，depth {}原假设。",
])
def test_introductory_level_belongs_to_its_own_decision(phrase):
    cn = "假设" in phrase
    verify(phrase.format("拒绝" if cn else "reject"), [_tool(north)], True, "decision")
    verify(phrase.format("不能拒绝" if cn else "cannot reject"), [_tool(north)], False, "decision")



@pytest.mark.parametrize("earlier", [False, True])
@pytest.mark.parametrize("sign,accepted", [("positive", True), ("negative", False)])
def test_report_direction_is_bound_to_the_selected_snapshot_even_after_another_run(report_case, earlier, sign, accepted):
    from tests.test_v192_agent_completion_report_intent import draft, full_report, registry
    from workbench.agent.session import JsonlSessionRepository
    from workbench.services.manual_reports import list_manual_reports

    _, project, scope, _ = report_case
    data = draft(report_case)
    ids = {f["field"]: f["id"] for f in data["facts"]}
    count, effect = ids["model/nobs"], ids["coefficient/x/estimate"]
    intent = dict(report_standard="journal_full_v1", run_id=scope.run_id, source_fingerprint=data["source_fingerprint"],
                  report_id=None, fact_ids=[count, effect], figure_ids=[])
    call = registry(report_case)
    if earlier:
        history = JsonlSessionRepository(project.root / "workbench")
        history.append("writer", "message", _tool(fit(north["run_id"], "x", -.77, .032, -.88, -.19)))
    body = full_report(count, effect).replace("positive association", f"{sign} association")
    response = call("save_report_version", intent, title="Results", text=body)
    assert response.ok is accepted, response.error_details
    assert len(list_manual_reports(scope.root)) == int(accepted)
    if not accepted:
        assert "REPORT_NUMBER_UNVERIFIED" in str(response.error_details)



@pytest.mark.parametrize("claim,valid", [
    ("The coefficient on x is negative.", False), ("The coefficient on x is positive.", True),
    ("The CI for x includes zero.", False), ("The CI for x excludes zero.", True),
    ("x 的系数为正。", True), ("x 的系数为负。", False),
])
def test_unfiltered_report_checks_its_actual_model_instead_of_a_prior_message(tmp_path, claim, valid):
    from workbench.agent.session import JsonlSessionRepository
    from workbench.agent.report_tools import report_save_tool, ToolVisibleError
    from workbench.services.manual_reports import build_manual_report_draft, list_manual_reports
    from consistency_cases import analysis

    body = "x,y\n" + "".join(f"{x},{int(x>20)}\n" for x in range(1,41))
    folder, model = analysis(tmp_path, body, covariance="robust", mode="auto")
    assert abs(model["coefficients"]["x"]["estimate"] - .03752345215759851) < 1e-15
    root = folder.parent.parent
    effect = next(f["id"] for f in build_manual_report_draft(folder)["facts"] if f["field"] == "coefficient/x/estimate")
    repo = JsonlSessionRepository(root / "workbench")
    repo.create_session("s", chain_id="chain", role="chain")
    repo.append("s", "message", _tool(fit(north["run_id"], "x", -.01, .5, -.11, .09)))
    text = f"{claim} Estimate [[v:{effect}]]."
    tool = report_save_tool(root, session_id="s")
    args = dict(run_id=folder.name, title="Results", text=text)
    if valid:
        assert run(tool, args)["saved"]
    else:
        with pytest.raises(ToolVisibleError, match="REPORT_NUMBER_UNVERIFIED"):
            run(tool, args)
    assert len(list_manual_reports(folder)) == int(valid)


@pytest.mark.parametrize("claim", ["The coefficient on x is positive.", "The coefficient on x is negative."])
def test_a_revision_without_selected_model_facts_cannot_borrow_any_run(report_case, claim):
    from tests.test_manual_reports import draft, request_for
    from workbench.agent.report_tools import report_save_tool, ToolVisibleError
    from workbench.agent.session import JsonlSessionRepository
    from workbench.services.manual_reports import ManualReportRequest, save_manual_report, list_manual_reports

    _, project, scope, _ = report_case
    selection = request_for(draft(report_case), fact_ids=[])
    save_manual_report(scope.root, ManualReportRequest(**selection))
    repo = JsonlSessionRepository(project.root / "workbench")
    repo.create_session("s", chain_id="chain", role="chain")
    repo.append("s", "message", _tool(fit(north["run_id"], "x", -.01, .5, -.11, .09)))
    tool = report_save_tool(project.root, session_id="s")
    with pytest.raises(ToolVisibleError, match="REPORT_NUMBER_UNVERIFIED"):
        run(tool, dict(run_id=scope.run_id, title="Results", text=claim))
    assert [item["text"] for item in list_manual_reports(scope.root)] == [selection["text"]]


@pytest.mark.parametrize("body", [
    "R squared 0.3711.", "| Statistic | Value |\n|---|---|\n| Residual degrees of freedom | 31 |",
    "distance: p > 0.05", "The coefficient on depth is negative.",
])
def test_unselected_chat_values_cannot_certify_a_report(report_project, body):
    from workbench.agent.report_tools import report_save_tool, ToolVisibleError
    from workbench.agent.session import JsonlSessionRepository

    repo = JsonlSessionRepository(report_project.root / "workbench")
    for item in (north, {"df_resid": 31}, {"term": "distance", "estimate": .178, "p_value": .645}):
        repo.append("s", "message", _tool(item))
    with pytest.raises(ToolVisibleError, match="REPORT_NUMBER_UNVERIFIED"):
        run(report_save_tool(report_project.root, session_id="s"), dict(run_id="run_1", title="T", text=body))
    assert not report_project.saved


def test_approved_policy_follows_each_declared_operation_without_relabeling_old_steps():
    from copy import deepcopy
    from workbench.agent.operations import _normalize_steps, requirement_operations
    from workbench.contracts.model.result_versions import CURRENT_FIT_POLICY, FIT_POLICY_KEY
    from workbench.contracts.workflow.graph import WORKFLOW_STEP_SPEC_CONTRACTS, same_step_spec
    from workbench.services.pack_registry import P7_REQUEST_SCHEMAS
    from workbench.statistical_tests import TEST_FAMILIES

    declared = {op for op, schema in P7_REQUEST_SCHEMAS.items() if FIT_POLICY_KEY in schema.option_shapes}
    declared.update(f"test.{name}" for name, family in TEST_FAMILIES.items() if FIT_POLICY_KEY in family.parameters)
    registered = {op for op in WORKFLOW_STEP_SPEC_CONTRACTS
                  if FIT_POLICY_KEY in WORKFLOW_STEP_SPEC_CONTRACTS[op].field_schemas.get("options", {}).get("properties", {})}
    assert registered == declared and declared
    for op in sorted(declared):
        mode = WORKFLOW_STEP_SPEC_CONTRACTS[op].field_enums["input_mode"][0]
        for version in (None, 1, 6, CURRENT_FIT_POLICY):
            supplied = {} if version is None else {FIT_POLICY_KEY: version}
            step = {"step_id": "verify", "operation_id": op,
                    "spec": {"input_mode": mode, "column_bindings": {}, "options": supplied}}
            before = deepcopy(step)
            planned, = requirement_operations([step])
            executed, = _normalize_steps({"changes": {"steps": [step]}})["changes"]["steps"]
            assert planned["spec"]["options"][FIT_POLICY_KEY] == (version or CURRENT_FIT_POLICY), op
            assert same_step_spec(planned, executed), op
            assert requirement_operations([planned]) == [planned]
            assert step == before
            if version is None:
                assert not same_step_spec(before, executed)
                assert same_step_spec(before, deepcopy(before))
            else:
                altered = deepcopy(planned)
                altered["spec"]["options"][FIT_POLICY_KEY] = 1 if version != 1 else CURRENT_FIT_POLICY
                assert not same_step_spec(altered, executed)
    unrelated = {"step_id": "counts", "operation_id": "statistical.explore",
                 "spec": {"operation": "tabulate", "selected_columns": ["g"], "options": {}}}
    assert requirement_operations([unrelated]) == [unrelated]


def test_human_revision_binds_new_settings_before_approval_and_keeps_the_frozen_request(tmp_path):
    from copy import deepcopy
    from tests.test_read_only_analysis import _t_test
    from tests.test_v192_agent_completion_plan_obligations import SESSION, approve, call, execute, runtime_for, step
    from workbench.agent.plan_control import PlanControl
    from workbench.contracts.model.result_versions import CURRENT_FIT_POLICY

    runtime = runtime_for(tmp_path)
    question = "Compare the two groups."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    operation = _t_test("difference")
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    saved = call(runtime, "update_plan", {"question": question,
                 "steps": [step("difference", operation["operation_id"], "Comparison")],
                 "completion": {"scope": "question", "playbooks": [], "source": source}})["plan"]
    approve(runtime, saved["version"])
    store = runtime.orchestrator.plan_store
    contract = deepcopy(store.current(SESSION).completion)
    contract["requirements"] = [{"id": "result", "operation": operation,
                                 "covers": [{"step_id": "difference", "output_index": 0}]}]
    edited = PlanControl(runtime.project_root, runtime.repository, SESSION).revise(
        saved["version"], {"completion": contract})["plan"]
    assert edited["status"] == "needs_approval"
    frozen = store.current(SESSION).completion["requirements"][0]["operation"]
    assert frozen["spec"]["options"] == {"fit_policy_version": CURRENT_FIT_POLICY}
    assert operation["spec"]["options"] == {}
    approve(runtime, edited["version"])
    assert execute(runtime, operation)["executed"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"
    assert store.current(SESSION).completion["requirements"][0]["operation"] == frozen


def test_version_recorded_at_review_is_not_an_inline_instruction_for_the_agent():
    from workbench.agent.protocol import step_vocabulary_lines
    from workbench.contracts.model.result_versions import FIT_POLICY_KEY
    from workbench.contracts.workflow.graph import WORKFLOW_STEP_SPEC_CONTRACTS
    from workbench.contracts.workflow.signature import published_step_signature

    for op in WORKFLOW_STEP_SPEC_CONTRACTS:
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[op]
        options = contract.field_schemas.get("options", {})
        fields = options.get("properties", {})
        if FIT_POLICY_KEY in fields:
            signature = published_step_signature(op)
            assert signature and FIT_POLICY_KEY not in signature, op
            assert all(field in signature for field in fields if field != FIT_POLICY_KEY), op
            assert FIT_POLICY_KEY in contract.to_payload()["field_schemas"]["options"]["properties"]
    assert FIT_POLICY_KEY not in step_vocabulary_lines()


@pytest.mark.parametrize("gap", [1., 500.])
def test_mean_summary_checks_the_frozen_policy_and_every_result_reference(tmp_path, monkeypatch, gap):
    from copy import deepcopy
    from dataclasses import replace
    import math
    import numpy as np
    import pandas as pd
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_research_intents import confirm, design_fixture, preview, target
    from workbench.contracts.model.result_versions import CURRENT_FIT_POLICY
    from workbench.research_intents import summary

    values = np.tile([-1., 0., 1.], 160) + np.repeat([0., gap], 240)
    frame = pd.DataFrame({"site": np.repeat(["A", "B"], 240), "amount": values})
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.read_only_runner = None
    intent = {"design": "compare_means", "group": "site", "outcome": "amount"}
    draft = preview(case.project_root, target(case), intent, "means")
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": intent}
    record = confirm(case, _execute_tool(case, "run_operation", args))
    assert record.status == "completed"
    approved, = record.changes["steps"]
    assert approved["spec"] == draft["steps"][0]["spec"]
    assert approved["spec"]["options"] == {"group_column": "site", "fit_policy_version": CURRENT_FIT_POLICY}
    research = record.preconditions["research"]
    for agent in (False, True):
        rows = summary(case.project_root, research, record, for_agent=agent)["results"]
        assert [row["value"] for row in rows[:3]] == [0., gap, gap]
        assert rows[3]["value"] == pytest.approx(-gap / math.sqrt(2 * 160 / 239 / 240), rel=1e-14)
        assert all(row["refs"] == rows[0]["refs"] and len(row["refs"]) == 1 for row in rows)
        if gap == 500:
            assert rows[4]["value"] == "< 5e-324"
        else:
            assert rows[4]["value"] == pytest.approx(6.129281251240199e-35, rel=1e-13, abs=0)
    for version in (None, False, CURRENT_FIT_POLICY - 1, CURRENT_FIT_POLICY + 1, float(CURRENT_FIT_POLICY)):
        changed = deepcopy(record.changes)
        settings = changed["steps"][0]["spec"]["options"]
        if version is None:
            del settings["fit_policy_version"]
        else:
            settings["fit_policy_version"] = version
        assert "results" not in summary(case.project_root, research, replace(record, changes=changed))


@pytest.mark.parametrize("zh", [False, True])
def test_approved_test_answer_distinguishes_supported_bounds_and_missing_probabilities(zh):
    from workbench.agent.completion_approved_answers import _test_row

    source = {"test_type": "rank_test", "variables": ["left", "right"], "nobs": 240, "statistic": 123.,
              "p_value": None, "log_p_value": -1100., "p_value_corrected": None,
              "log_p_value_corrected": -1099., "correction_method": "holm"}
    text = _test_row(source, source["variables"], zh)
    assert text.count("p < 5e-324") == 2 and "HOLM" in text and "p = 0" not in text
    for bad in ({"p_value": False}, {"p_value_corrected": 0.5}, {"log_p_value": None},
                {"log_p_value_corrected": float("nan")}, {"log_p_value": -1., "p_value_display": "< 5e-324"}):
        assert _test_row({**source, **bad}, source["variables"], zh) is None


def _approved_wages(tmp_path, label, question, *, version=None, auto=False, title="Comparison"):
    from tests.test_read_only_analysis import _t_test
    from tests.test_v192_agent_completion_plan_obligations import SESSION, approve, call, execute, runtime_for, step

    runtime = runtime_for(tmp_path)
    if auto:
        runtime.orchestrator.execution_mode = "auto"
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    operation = _t_test(label)
    if version is not None:
        operation["spec"]["options"]["fit_policy_version"] = version
    requirement = {"id": "contrast", "operation": operation, "covers": [{"step_id": label, "output_index": 0}]}
    contract = {"scope": "question", "playbooks": [], "requirements": [requirement],
                "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}}
    draft = call(runtime, "update_plan", {"question": question, "steps": [
        step(label, operation["operation_id"], title)], "completion": contract})
    approve(runtime, draft["plan"]["version"])
    artifact = execute(runtime, operation)["results"][0]["artifacts"][0]["artifact_id"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"
    return runtime, artifact


@pytest.mark.parametrize("damage", ["missing", "older", "different_type"])
def test_approved_inference_cannot_pass_with_an_inconsistent_result_version(tmp_path, damage):
    from tests.test_v192_agent_completion_plan_obligations import call
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.research_history import collect_post_estimation_results

    def alter(result):
        assert result.pop("fit_policy_version") == 7
        if damage != "missing":
            result["fit_policy_version"] = 6 if damage == "older" else 7.

    runtime, artifact = _approved_wages(tmp_path, "comparison", "Compare the two groups.", version=7)
    _substitute_registered_test(runtime.project_root / "runs" / runtime.run_id, artifact, alter)
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
    with pytest.raises(WorkflowExecutionError):
        collect_post_estimation_results(runtime.project_root, runtime.run_id)


def test_adding_a_new_requirement_keeps_the_original_unversioned_operation_exact():
    from copy import deepcopy
    from tests.test_read_only_analysis import _t_test
    from workbench.agent.plan_updates import _as_run
    from workbench.contracts.model.result_versions import CURRENT_FIT_POLICY

    def requirement(label):
        return {"id": label, "operation": _t_test(label), "covers": [{"step_id": label, "output_index": 0}]}

    historical = {"requirements": [requirement("old")]}
    before = deepcopy(historical)
    more = {"requirements": [requirement("old"), requirement("added")]}
    old, added = _as_run(more, previous=historical)["requirements"]
    assert historical == before and old == before["requirements"][0]
    assert added["operation"]["spec"]["options"] == {"fit_policy_version": CURRENT_FIT_POLICY}
    assert _as_run(before)["requirements"][0]["operation"]["spec"]["options"] == {"fit_policy_version": CURRENT_FIT_POLICY}
    assert historical == before and more["requirements"][1]["operation"]["spec"]["options"] == {}


@pytest.mark.parametrize("version", [1, 6, 7])
def test_approved_answer_uses_the_reviewed_test_version_without_upgrading_saved_rows(tmp_path, monkeypatch, version):
    import asyncio
    import json
    import numpy as np
    from tests import test_read_only_analysis
    from tests.test_v192_agent_completion_approved_answers import SavedReceipt
    from workbench.contracts.model.result_versions import FIT_POLICY_KEY

    frame = test_read_only_analysis._frame()
    frame["wage"] = np.repeat(np.tile([-1., 0., 1.], 10), 2) + np.tile([0., 1e8], 30)
    monkeypatch.setattr(test_read_only_analysis, "_frame", lambda: frame)
    question = "Compare wages between the two groups."
    runtime, artifact = _approved_wages(tmp_path, "wages", question, version=version, auto=True, title="Wage contrast")
    run = runtime.project_root / "runs" / runtime.run_id
    entry, = (row for row in json.loads((run / "artifacts_index.json").read_bytes())["artifacts"] if row["artifact_id"] == artifact)
    path = run / entry["path"]
    original = path.read_bytes()
    payload = json.loads(original)
    assert payload["request"]["options"][FIT_POLICY_KEY] == version
    inner = payload["result"]["result"]
    if version < 7:
        assert FIT_POLICY_KEY not in inner and not any("log_p_value" in row for row in inner["results"])
    else:
        assert inner[FIT_POLICY_KEY] == version
        assert all(row["p_value"] is None and row["log_p_value"] < -745 for row in inner["results"])
        _, agent = runtime.orchestrator._chain("chain-a")
        agent.adapter = SavedReceipt()
        answer = asyncio.run(agent.prompt(question))
        assert "p < 5e-324" in answer and "p = 0" not in answer
    assert original == path.read_bytes()


def _substitute_registered_test(run, artifact, change):
    import json
    from workbench.artifacts import artifact_index_transaction, sha256_file, write_json
    from workbench.research_contracts import workflow_fingerprint

    with artifact_index_transaction(run) as index:
        entry, = (item for item in index["artifacts"] if item["artifact_id"] == artifact)
        path = run / entry["path"]
        packet = json.loads(path.read_bytes())
        change(packet["result"]["result"])
        if "result_sha256" in packet:
            packet["result_sha256"] = workflow_fingerprint(packet["result"]).removeprefix("sha256:")
        write_json(path, packet)
        entry["sha256"] = sha256_file(path)


def _reverse_contrast(result):
    row, = result["results"]
    row["effect"]["difference"] *= -1
    row["statistic"] *= -1


def test_replacing_the_contrast_and_its_index_cannot_satisfy_the_original_plan(tmp_path):
    from tests.test_v192_agent_completion_plan_obligations import call
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.research_history import collect_post_estimation_results

    runtime, artifact = _approved_wages(tmp_path, "means", "Compare the two groups.")
    assert collect_post_estimation_results(runtime.project_root, runtime.run_id)
    _substitute_registered_test(runtime.project_root / "runs" / runtime.run_id, artifact, _reverse_contrast)
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
    with pytest.raises(WorkflowExecutionError):
        collect_post_estimation_results(runtime.project_root, runtime.run_id)


def _confirmed_means(tmp_path, monkeypatch):
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_research_intents import confirm, data, design_fixture

    case = design_fixture(tmp_path, monkeypatch, data(10))
    case.orchestrator.read_only_runner = None
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
            "intent": {"design": "compare_means", "group": "city", "outcome": "deposits"}}
    record = confirm(case, _execute_tool(case, "run_operation", args))
    research = record.preconditions["research"]
    return case, record, research


def test_compact_summary_rejects_a_rewritten_estimate_under_the_same_policy(tmp_path, monkeypatch):
    from workbench.research_intents import summary

    case, record, research = _confirmed_means(tmp_path, monkeypatch)
    assert summary(case.project_root, research, record)["results"][2]["value"] == -1.5
    receipt, = record.outputs["workflow_state"]["steps"].values()
    artifact, = receipt["artifact_ids"]
    assert receipt["product_sha256"]
    _substitute_registered_test(case.project_root / "runs" / case.run_id, artifact, _reverse_contrast)
    for agent in (False, True):
        assert "results" not in summary(case.project_root, research, record, for_agent=agent)


@pytest.mark.parametrize("operation", ["nonparametric.spearman", "multiple_comparisons.scheffe"])
def test_versioned_pack_history_checks_the_result_against_its_execution_receipt(tmp_path, operation):
    from tests.test_p7_adoption_calls import _cases
    from tests.test_data_column_cast import _source_project
    from tests.workflow_fixtures import workflow_step
    from tests.operation_request_fixtures import node_conditions
    from workbench.agent.workflow import WorkflowExecutor, compile_workflow
    from workbench.agent.workflow_runtime import build_workflow_step_executor
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.research_history import ResearchProducts, collect_post_estimation_results

    frame, request = _cases()[operation]
    project, run, dataset = _source_project(tmp_path, frame)
    spec = {k: request[k] for k in ("input_mode", "column_bindings", "options")}
    spec["options"] = {**spec["options"], "fit_policy_version": 7}
    draft = compile_workflow(
        workflow_id="comparison", target={"run_id": run, "node_ref": "stage:source", "artifact_id": dataset},
        preconditions=node_conditions("node-operation-context/v1", "sha256:synthetic", run, "single_candidate"),
        steps=[workflow_step("test", operation, spec)], available_columns=list(frame))
    state = WorkflowExecutor(project).execute(draft, build_workflow_step_executor(project, draft))
    assert state.status == "completed"
    artifact, = state.steps["test"].artifact_ids
    ref = {"run_id": run, "artifact_id": artifact}
    assert ResearchProducts(project).load(ref).sha256 == state.steps["test"].product_sha256
    assert collect_post_estimation_results(project, run)[0]["result"]["result"]["fit_policy_version"] == 7
    _substitute_registered_test(project / "runs" / run, artifact, lambda r: r.pop("fit_policy_version"))
    assert ResearchProducts(project).load(ref) is None
    with pytest.raises(WorkflowExecutionError):
        collect_post_estimation_results(project, run)


@pytest.mark.parametrize("version", [1, 7])
def test_versioned_results_require_a_checkpoint_but_older_detached_results_still_open(tmp_path, version):
    from tests.test_read_only_analysis import _t_test
    from tests.test_v192_agent_completion_plan_obligations import execute, runtime_for
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.research_history import ResearchProducts, collect_post_estimation_results
    from workbench.services.workflow_state import WorkflowStateStore

    runtime = runtime_for(tmp_path)
    root, run = runtime.project_root, runtime.run_id
    step = _t_test("difference")
    step["spec"]["options"]["fit_policy_version"] = version
    artifact = execute(runtime, step)["results"][0]["artifacts"][0]["artifact_id"]
    ref = {"run_id": run, "artifact_id": artifact}
    original = ResearchProducts(root).load(ref)
    workflow = original.payload["source"]["workflow_id"]
    checkpoint = WorkflowStateStore(root, workflow, create=False).path
    moved = checkpoint.with_suffix(".detached")
    checkpoint.rename(moved)
    try:
        if version < 7:
            assert ResearchProducts(root).load(ref).sha256 == original.sha256
            assert collect_post_estimation_results(root, run)
        else:
            assert ResearchProducts(root).load(ref) is None
            with pytest.raises(WorkflowExecutionError):
                collect_post_estimation_results(root, run)
    finally:
        moved.rename(checkpoint)
    assert ResearchProducts(root).load(ref).sha256 == original.sha256


@pytest.mark.parametrize("changed", [False, True])
def test_only_identical_results_can_finish_an_interrupted_publication(tmp_path, changed):
    from tests.test_data_column_cast import _source_project
    from tests.test_read_only_analysis import _frame, _t_test
    from tests.workflow_fixtures import workflow_step
    from tests.operation_request_fixtures import node_conditions
    from workbench.agent.workflow import WorkflowExecutor, compile_workflow
    from workbench.agent.workflow_runtime import build_workflow_step_executor
    from workbench.services.research_history import ResearchProducts

    frame = _frame()
    project, run, dataset = _source_project(tmp_path, frame)
    op = _t_test("retry")
    op["spec"]["options"]["fit_policy_version"] = 7
    draft = compile_workflow(
        workflow_id="retry", target={"run_id": run, "node_ref": "stage:source", "artifact_id": dataset},
        preconditions=node_conditions("node-operation-context/v1", "sha256:synthetic", run, "single_candidate"),
        steps=[workflow_step("retry", op["operation_id"], op["spec"])], available_columns=list(frame))
    dispatched = build_workflow_step_executor(project, draft)
    before = []

    def interrupted(step, previous):
        before.append(dispatched(step, previous))
        raise RuntimeError("Synthetic interruption before saving the receipt")

    worker = WorkflowExecutor(project)
    failed = worker.execute(draft, interrupted)
    assert failed.status == "failed" and len(before) == 1
    artifact, = before[0].artifact_ids
    ref = {"run_id": run, "artifact_id": artifact}
    assert ResearchProducts(project).load(ref) is None
    if changed:
        _substitute_registered_test(project / "runs" / run, artifact, _reverse_contrast)
    retried = worker.execute(draft, build_workflow_step_executor(project, draft))
    if changed:
        assert retried.status == "failed" and ResearchProducts(project).load(ref) is None
    else:
        assert retried.status == "completed", retried.steps["retry"].error
        assert ResearchProducts(project).load(ref).sha256 == before[0].product_sha256


def test_the_original_approved_record_still_controls_a_restored_project(tmp_path):
    from dataclasses import replace
    from tests.test_v192_agent_completion_plan_obligations import call
    from workbench.artifacts import read_json
    from workbench.services.workflow_state import WorkflowStateStore

    runtime, artifact = _approved_wages(tmp_path, "compare", "Check the mean wage difference.", title="Wage contrast")
    run = runtime.project_root / "runs" / runtime.run_id
    _substitute_registered_test(run, artifact, _reverse_contrast)
    entry, = (e for e in read_json(run / "artifacts_index.json")["artifacts"] if e["artifact_id"] == artifact)
    source = read_json(run / entry["path"])["source"]
    store = WorkflowStateStore(runtime.project_root, source["workflow_id"], create=False)
    saved = store.current()
    assert saved.steps["compare"].product_sha256 != entry["sha256"]
    store.append(replace(saved, steps={"compare": replace(saved.steps["compare"], product_sha256=entry["sha256"])}))
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"


def test_manual_and_agent_mean_views_verify_the_published_digest_in_the_confirmed_record(tmp_path, monkeypatch):
    from copy import deepcopy
    from dataclasses import replace
    from workbench.research_intents import summary

    case, record, research = _confirmed_means(tmp_path, monkeypatch)
    different = deepcopy(record.outputs)
    step, = different["workflow_state"]["steps"].values()
    assert step["product_sha256"] != "0" * 64
    step["product_sha256"] = "0" * 64
    for agent in (False, True):
        assert summary(case.project_root, research, record, for_agent=agent)["results"][2]["value"] == -1.5
        assert "results" not in summary(case.project_root, research, replace(record, outputs=different), for_agent=agent)


@pytest.mark.parametrize("change", ["annotation", "reformatted", "region", "source", "method", "extra", "unregistered"])
def test_diagnostic_review_separates_proven_original_numbers_from_a_changed_publication(
        products_with_ar, tmp_path, change):
    import json
    from shutil import copytree
    from workbench.agent.completion import evaluate
    from workbench.artifacts import sha256_file, write_json
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.report_sources import collect_report_sources
    from workbench.services.research_history import ResearchProducts, collect_post_estimation_results

    original, contract, evidence, key = products_with_ar
    project = copytree(original, tmp_path / "diagnosis")
    source = contract["source"]
    ref = {"run_id": source["run_id"], "artifact_id": key}
    selected = {**evidence, "diagnostics": [*evidence["diagnostics"], ref]}
    assert evaluate(project, contract, selected)["missing"] == ["report:result_sources"]
    run = project / "runs" / ref["run_id"]
    index = run / "artifacts_index.json"
    registry = json.loads(index.read_bytes())
    entry, = (item for item in registry["artifacts"] if item["artifact_id"] == key)
    path = run / entry["path"]
    packet = json.loads(path.read_bytes())
    if change != "reformatted":
        packet["result"]["note"] = "Annotations cannot certify numerical results."
    if change == "region":
        packet["result"]["anderson_rubin_95"]["kind"] = "not_computed"
    if change == "source":
        packet["source"]["sha256"] = "f" * 64
    if change == "method":
        packet["result"]["confidence_level"] = .90
    if change == "extra":
        packet["result"]["additional_claim"] = "significant"
    path.write_text(json.dumps(packet, ensure_ascii=True))
    assert entry["sha256"] != sha256_file(path)
    if change != "unregistered":
        entry["sha256"] = sha256_file(path)
        write_json(index, registry)
    before = path.read_bytes(), index.read_bytes()
    assert ResearchProducts(project).load(ref) is None
    verdict = evaluate(project, contract, selected, suggest=True)
    assert verdict["status"] == "partial" and "report:result_sources" in verdict["missing"]
    assert ("iv:diagnostics:ar_unavailable" not in verdict["missing"]) == (change in {"annotation", "reformatted"})
    assert "Annotations cannot certify" not in str(verdict)
    with pytest.raises(WorkflowExecutionError):
        collect_post_estimation_results(project, ref["run_id"])
    with pytest.raises(WorkflowExecutionError):
        collect_report_sources(project, source, [{**ref, "role": "diagnostic"}])
    assert before == (path.read_bytes(), index.read_bytes())


@pytest.mark.parametrize("damage", ["numbers", "step", "missing"])
def test_report_names_the_failed_receipt_without_disclosing_file_contents_or_paths(tmp_path, damage):
    from dataclasses import replace
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.report_sources import collect_report_sources
    from workbench.services.workflow_state import WorkflowStateStore

    runtime, artifact = _approved_wages(tmp_path, "contrast", "Compare the two groups.")
    root, run = runtime.project_root, runtime.run_id
    target = {"run_id": run, "artifact_id": runtime.artifact_id}
    selection = {"run_id": run, "artifact_id": artifact, "role": "diagnostic"}
    if damage == "numbers":
        _substitute_registered_test(root / "runs" / run, artifact, _reverse_contrast)
    else:
        from workbench.services.research_history import ResearchProducts

        item = ResearchProducts(root).load(selection)
        store = WorkflowStateStore(root, item.payload["source"]["workflow_id"], create=False)
        state = store.current()
        (key, step), = state.steps.items()
        changed = {} if damage == "missing" else {key: replace(step, fingerprint="e" * 64)}
        store.append(replace(state, steps=changed))
    with pytest.raises(WorkflowExecutionError, match="completed result receipt") as failure:
        collect_report_sources(root, target, [selection])
    message = str(failure.value)
    assert "restore" in message.lower() and str(tmp_path) not in message


@pytest.mark.parametrize("owner", ["different", "absent", "absent_pair", "step", "other_run"])
def test_editing_the_execution_label_cannot_detach_a_registered_workflow_product(
        products_with_ar, tmp_path, owner):
    from shutil import copytree
    from workbench.artifacts import artifact_index_transaction, read_json, sha256_file, write_json
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.report_sources import collect_report_sources
    from workbench.services.research_history import ResearchProducts, collect_post_estimation_results

    original, contract, _, key = products_with_ar
    project = copytree(original, tmp_path / "edited")
    source = contract["source"]
    run = project / "runs" / source["run_id"]
    ref = {"run_id": run.name, "artifact_id": key}
    assert ResearchProducts(project).load(ref)
    with artifact_index_transaction(run) as index:
        entry, = (item for item in index["artifacts"] if item["artifact_id"] == key)
        path = run / entry["path"]
        packet = read_json(path)
        packet["result"]["confidence_level"] = .80
        if owner in {"absent", "absent_pair"}:
            packet["source"].pop("workflow_id")
            if owner == "absent_pair":
                packet.pop("execution")
        elif owner == "step":
            packet["source"]["workflow_step_id"] = "other"
        elif owner == "other_run":
            packet["source"]["run_id"] = "other"
        else:
            packet["source"]["workflow_id"] = "detached"
            packet["execution"]["workflow_id"] = "detached"
        write_json(path, packet)
        entry["sha256"] = sha256_file(path)
    assert ResearchProducts(project).load(ref) is None
    with pytest.raises(WorkflowExecutionError):
        collect_post_estimation_results(project, run.name)
    with pytest.raises(WorkflowExecutionError):
        collect_report_sources(project, source, [{**ref, "role": "diagnostic"}])


@pytest.mark.parametrize("version", [1, 7])
def test_result_review_rechecks_the_execution_record_when_only_its_checkpoint_changes(tmp_path, version):
    from dataclasses import replace
    from workbench.services.research_history import ResearchProducts
    from workbench.services.workflow_state import WorkflowStateStore

    runtime, key = _approved_wages(tmp_path, "difference", "Check the mean wage difference.", version=version)
    products = ResearchProducts(runtime.project_root)
    ref = {"run_id": runtime.run_id, "artifact_id": key}
    item = products.load(ref)
    store = WorkflowStateStore(runtime.project_root, item.payload["source"]["workflow_id"], create=False)
    saved = store.current()
    name, = saved.steps
    step = saved.steps[name]
    assert step.product_sha256 == item.sha256
    store.append(saved)
    assert products.recheck_products() and products.load(ref) == item
    store.append(replace(saved, steps={name: replace(step, product_sha256="f" * 64)}))
    assert ResearchProducts(runtime.project_root).load(ref) is None
    assert not products.recheck_products() and products.load(ref) is None
    assert products.changed_runs == {runtime.run_id}


@pytest.mark.parametrize("key", [None, {}, ["label"]])
def test_an_invalid_report_identity_refuses_without_reading_a_receipt(products_with_ar, key):
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.report_sources import collect_report_sources

    project, contract, _, _ = products_with_ar
    source = contract["source"]
    with pytest.raises(WorkflowExecutionError, match="unavailable"):
        collect_report_sources(project, source, [{"run_id": source["run_id"], "artifact_id": key, "role": "diagnostic"}])


@pytest.mark.parametrize("mutation", ["detach", "erase", "empty"])
def test_a_previously_checked_execution_cannot_lose_its_receipt_mid_review(tmp_path, mutation):
    from dataclasses import replace
    from workbench.services.research_history import ResearchProducts
    from workbench.services.workflow_state import WorkflowStateStore

    runtime, key = _approved_wages(tmp_path, "delta", "Compare the two groups.", version=1)
    checked = ResearchProducts(runtime.project_root)
    ref = {"run_id": runtime.run_id, "artifact_id": key}
    product = checked.load(ref)
    store = WorkflowStateStore(runtime.project_root, product.payload["source"]["workflow_id"], create=False)
    state = store.current()
    step, = state.steps.values()
    assert step.product_sha256 == product.sha256
    if mutation == "detach":
        store.path.rename(store.path.with_suffix(".saved"))
    elif mutation == "empty":
        store.append(replace(state, steps={}))
    else:
        store.append(replace(state, steps={step.step_id: replace(step, product_sha256=None)}))
    assert not checked.recheck_products()
    assert checked.load(ref) is None and runtime.run_id in checked.changed_runs


def test_detached_legacy_product_without_an_owner_in_its_identifier_stays_readable(products_with_ar, tmp_path):
    from shutil import copytree
    from workbench.artifacts import artifact_index_transaction, read_json, sha256_file, write_json
    from workbench.services.research_history import ResearchProducts
    from workbench.services.workflow_state import WorkflowStateStore

    original, contract, _, key = products_with_ar
    project = copytree(original, tmp_path / "earlier")
    run = project / "runs" / contract["source"]["run_id"]
    prefix, owner, fingerprint = key.rsplit("_", 2)
    assert len(owner) == 16 and len(fingerprint) == 24
    old = f"{prefix}_{fingerprint}"
    with artifact_index_transaction(run) as index:
        entry, = (item for item in index["artifacts"] if item["artifact_id"] == key)
        path = run / entry["path"]
        packet = read_json(path)
        packet.pop("execution")
        path = path.rename(path.with_name(old + ".json"))
        write_json(path, packet)
        entry.update(artifact_id=old, path=path.relative_to(run).as_posix(), sha256=sha256_file(path))
    workflow = WorkflowStateStore(project, packet["source"]["workflow_id"], create=False)
    workflow.path.rename(workflow.path.with_suffix(".detached"))
    products = ResearchProducts(project)
    ref = {"run_id": run.name, "artifact_id": old}
    assert products.load(ref).payload == packet and products.recheck_products()
    assert products.load(ref).sha256 == sha256_file(path)


@pytest.mark.parametrize("damage", ["unchanged", "remove", "replace", "redirect", "stage", "move_workflow"])
def test_a_legacy_native_publication_must_still_match_its_original_independent_node(tmp_path, damage):
    from tests.test_run_post_estimation_projection import _saved_native_report_result
    from workbench.artifacts import read_json, write_json
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.lineage.node_index import NODE_INDEX_FILENAME
    from workbench.services.research_history import ResearchProducts, collect_post_estimation_results

    project, run, key, path, _ = _saved_native_report_result(
        tmp_path, "prediction.native_ridge", {"metrics": {"rmse": .375}}, {})
    row = {"run_id": run, "artifact_id": key}
    review = ResearchProducts(project)
    publication = review.load(row)
    assert publication and publication.payload["result"]["metrics"] == {"rmse": .375}
    assert review.recheck_products()
    raw = path.read_bytes()
    registry = project / "runs" / run / NODE_INDEX_FILENAME
    nodes = read_json(registry)
    name = f"native-result:{key}"
    if damage == "remove":
        nodes.pop(name)
    elif damage == "replace":
        nodes[name]["node_hash"] = "e" * 64
    elif damage == "redirect":
        nodes[name]["cas_ref"]["artifact"] = "elsewhere.json"
    elif damage == "stage":
        nodes[name]["producing_stage"] = "unrelated"
    elif damage == "move_workflow":
        from workbench.services.workflow_state import WorkflowExecutionState, WorkflowStateStore

        source = publication.payload["source"]
        store = WorkflowStateStore(project, source["workflow_id"])
        store.append(WorkflowExecutionState(workflow_id=source["workflow_id"], plan_fingerprint="unrelated",
                                            status="completed", steps={}))
    if damage != "move_workflow":
        write_json(registry, nodes)
    fresh = ResearchProducts(project)
    if damage == "unchanged":
        assert fresh.load(row) == publication and review.recheck_products()
        result, = collect_post_estimation_results(project, run)
        assert result["result"]["metrics"]["rmse"] == .375
    else:
        assert fresh.load(row) is None
        assert not review.recheck_products() and review.load(row) is None
        with pytest.raises(WorkflowExecutionError):
            collect_post_estimation_results(project, run)
    assert path.read_bytes() == raw
