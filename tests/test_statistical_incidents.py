"""A recorded serious error must block sign-off until the specific regression has been checked."""
import uuid

import pytest

from test_devline_control_cli import _run
from test_devline_control_retrospective import _event
from test_v192_results_evidence import start_line
from workbench.development_control.events import (
    EventValidationError, append_event, archive_event_log, read_verified_events,
)
from workbench.development_control.retrospective import verify_completed_retrospective


def finding():
    event = _event(timestamp="2026-12-28T01:00:00.000Z", event_type="GAP",
                   tags=["statistical-integrity", "p0"], subtype="inference")
    return dict(event, severity="high", links=["owner:methods", "due:2026-12-30", "backlog:R-SAMPLE"])


def verified(problem):
    event = _event(timestamp="2026-12-28T03:00:00.000Z", event_type="REVIEW", resolution="resolved",
                   incident_id=problem["incident_id"], evidence_sha256="b"*64)
    event["links"] = ["source:"+problem["event_id"], "regression:tests/test_sample.py::test_domain",
                      "r:"+"c"*64, "stata:"+"d"*64]
    return event


@pytest.fixture
def process(tmp_path):
    directory = tmp_path/"tests"
    directory.mkdir()
    (directory/"test_sample.py").write_text("def test_domain():\n    assert selected() == expected()\n")
    return start_line(tmp_path)


@pytest.mark.parametrize("tags", [["p0"], ["p1"], ["statistical-integrity"]])
def test_report_open_incidents_even_if_marked_resolved_without_review(tmp_path, process, tags):
    root, line = process
    problem = dict(finding(), tags=tags, resolution="resolved")
    append_event(root, line, problem)
    result = _run(tmp_path, "verify", "--all")
    assert result.returncode == 2, "Check open problems on active lines, including archived log prefixes"
    for fact in ("R-SAMPLE", "methods", "2026-12-30", "overdue", "REVIEW"):
        assert fact in result.stderr


def test_closing_is_blocked_before_the_terminal_event_is_written(process):
    root, line = process
    append_event(root, line, finding())
    before = read_verified_events(root, line)
    for state in ("CLOSED", "COMPLETED"):
        change = _event(timestamp="2026-12-28T03:00:00.000Z", event_type="STATE_CHANGE", subtype="done",
                        resolution="accepted", state_from="OPEN", state_to=state)
        with pytest.raises(EventValidationError, match="R-SAMPLE"):
            append_event(root, line, change)
        assert read_verified_events(root, line) == before


@pytest.mark.parametrize("fault", [
    "owner", "due", "backlog", "regression", "r", "stata", "same_reference", "late_evidence", "source",
    "other_case", "early", "same_log", "unresolved", "mitigated", "unknown", "bad_date", "duplicate",
])
def test_one_receipt_cannot_replace_an_independent_review(process, fault):
    root, line = process
    problem = finding()
    review = verified(problem)
    if fault == "same_reference":
        review["links"][-1] = "stata:"+"c"*64
    elif fault == "late_evidence":
        review["evidence"]["observed_at"] = "2026-12-27T00:00:00.000Z"
    elif fault == "other_case":
        review["incident_id"] = str(uuid.uuid4())
    elif fault == "early":
        review["timestamp"] = "2026-12-27T00:00:00.000Z"
    elif fault == "same_log":
        review["evidence"] = problem["evidence"]
    elif fault in ("unresolved", "mitigated"):
        review["resolution"] = "mitigated" if fault == "mitigated" else "accepted"
    elif fault == "unknown":
        review["cause_status"] = "unknown"
    elif fault == "bad_date":
        problem["links"][1] = "due:2026-02-30"
    elif fault == "duplicate":
        problem["links"].append("owner:unassigned")
    else:
        for event in (problem, review):
            event["links"] = [link for link in event["links"] if not link.startswith(fault+":")]
    for event in (problem, review):
        append_event(root, line, event)
    with pytest.raises(EventValidationError, match="incident"):
        verify_completed_retrospective(root, line)


@pytest.mark.parametrize("bad", ["gone", "different", "symlink", "skip", "empty", "outside"])
def test_removed_or_disconnected_regressions_block_signoff(tmp_path, process, bad):
    root, line = process
    problem = finding()
    review = verified(problem)
    test = tmp_path/"tests/test_sample.py"
    if bad == "gone":
        test.rename(tmp_path/"was.py")
    elif bad == "different":
        test.write_text("def test_other(): assert 1\n")
    elif bad == "symlink":
        test.rename(tmp_path/"was.py")
        test.symlink_to(tmp_path/"was.py")
    elif bad == "skip":
        test.write_text("@pytest.mark.skip(reason='missing')\n"+test.read_text())
    elif bad == "empty":
        test.write_text("def test_domain(): pass\n")
    elif bad == "outside":
        review["links"][1] = "regression:tests/../tests/test_sample.py::test_domain"
    append_event(root, line, problem)
    append_event(root, line, review)
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


def test_archive_reopen_and_independent_resolution_are_visible_to_the_real_cli(tmp_path, process):
    root, line = process
    problem = finding()
    append_event(root, line, problem)
    archive_event_log(root, line)
    assert _run(tmp_path, "verify", "--line", line).returncode == 2
    append_event(root, line, verified(problem))
    assert _run(tmp_path, "verify", "--line", line).returncode == 0
    recurrence = dict(finding(), incident_id=problem["incident_id"], timestamp="2026-12-29T01:00:00.000Z",
                      type="ERROR", tags=[])
    append_event(root, line, recurrence)
    append_event(root, line, verified(problem))
    assert _run(tmp_path, "verify", "--line", line).returncode == 2
    update = verified(recurrence)
    update["timestamp"] = update["evidence"]["observed_at"] = "2026-12-29T02:00:00.000Z"
    update["evidence"]["sha256"] = "e"*64
    append_event(root, line, update)
    assert _run(tmp_path, "verify", "--line", line).returncode == 0


def test_one_success_does_not_cover_other_incidents(process):
    root, line = process
    first, second = finding(), finding()
    for event in (first, second, verified(second)):
        append_event(root, line, event)
    with pytest.raises(EventValidationError, match=first["incident_id"]):
        verify_completed_retrospective(root, line)


def test_high_severity_alone_cannot_disappear_or_mutate_the_source_record(process):
    root, line = process
    event = finding()
    event.pop("tags")
    append_event(root, line, event)
    assert "tags" not in event
    with pytest.raises(EventValidationError, match="R-SAMPLE"):
        verify_completed_retrospective(root, line)
    append_event(root, line, verified(event))
    verify_completed_retrospective(root, line)


def test_a_recurrence_needs_a_fresh_check_not_a_new_date_on_a_previous_success(process):
    root, line = process
    event = finding()
    review = verified(event)
    recurrence = dict(finding(), incident_id=event["incident_id"], timestamp="2026-12-29T01:00:00.000Z")
    repeated = verified(recurrence)
    repeated["timestamp"] = repeated["evidence"]["observed_at"] = "2026-12-29T02:00:00.000Z"
    for record in (event, review, recurrence, repeated):
        append_event(root, line, record)
    with pytest.raises(EventValidationError, match="REVIEW"):
        verify_completed_retrospective(root, line)


def test_losing_a_regression_after_review_reopens_verification(tmp_path, process):
    root, line = process
    event = finding()
    append_event(root, line, event)
    append_event(root, line, verified(event))
    verify_completed_retrospective(root, line)
    test = tmp_path/"tests/test_sample.py"
    test.write_text("pytestmark = pytest.mark.skip(reason='disabled')\n"+test.read_text())
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


def test_shared_assertions_are_checked_where_the_regression_calls_them(tmp_path, process):
    root, line = process
    test = tmp_path/"tests/test_sample.py"
    test.write_text("def compare(): assert actual() == expected()\ndef test_domain(): compare()\n")
    problem = finding()
    for event in (problem, verified(problem)):
        append_event(root, line, event)
    verify_completed_retrospective(root, line)
    test.write_text("def compare(): check()\ndef check(): compare()\ndef test_domain(): compare()\n")
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


def test_statistical_assertions_run_by_a_numerical_library_count_as_checks(process, tmp_path):
    root, line = process
    problem = finding()
    for record in (problem, verified(problem)):
        append_event(root, line, record)
    test = tmp_path/"tests/test_sample.py"
    test.write_text("def test_domain(): np.testing.assert_allclose(actual(), expected(), rtol=0, atol=1e-12)\n")
    verify_completed_retrospective(root, line)
    test.write_text("def test_domain(): np.allclose(actual(), expected())\n")
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)

def test_two_failing_paths_under_one_incident_need_both_checks(tmp_path, process):
    root, line = process
    first = finding()
    later = dict(finding(), incident_id=first["incident_id"], tags=[])
    later["links"][-1] = "backlog:R-SECOND"
    review = verified(later)
    for event in (first, later, review):
        append_event(root, line, event)
    archive_event_log(root, line)
    with pytest.raises(EventValidationError, match="R-SAMPLE"):
        verify_completed_retrospective(root, line)
    check = verified(first)
    check["evidence"]["sha256"] = "e"*64
    append_event(root, line, check)
    verify_completed_retrospective(root, line)


def test_another_regression_cannot_erase_the_old_test_requirement(tmp_path, process):
    root, line = process
    case = tmp_path/"tests/test_sample.py"
    original = case.read_text()
    second = "def test_other(): assert actual() == expected()\n"
    case.write_text(original + second)
    first = finding()
    later = dict(finding(), incident_id=first["incident_id"])
    check = verified(later)
    check["evidence"]["sha256"] = "e"*64
    check["links"][1] = "regression:tests/test_sample.py::test_other"
    for event in (first, verified(first), later, check):
        append_event(root, line, event)
    verify_completed_retrospective(root, line)
    case.write_text(second)
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


@pytest.mark.parametrize("body", ["assert 2 == 2", "return\n    assert actual()", "if False: assert actual()",
                                  "def never_run(): assert actual()", "assert value == value"])
def test_disabled_assertion_does_not_resolve_an_incident(tmp_path, process, body):
    root, line = process
    (tmp_path/"tests/test_sample.py").write_text("def test_domain():\n    " + body + "\n")
    problem = finding()
    for record in (problem, verified(problem)):
        append_event(root, line, record)
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


def test_earlier_failure_log_cannot_be_relabelled_as_a_passing_run(process):
    root, line = process
    first = finding()
    second = dict(finding(), incident_id=first["incident_id"])
    second["evidence"]["sha256"] = "e"*64
    later = verified(second)
    later["evidence"]["sha256"] = first["evidence"]["sha256"]
    for event in (first, verified(first), second, later):
        append_event(root, line, event)
    with pytest.raises(EventValidationError, match="REVIEW"):
        verify_completed_retrospective(root, line)

def test_incomplete_intake_can_be_completed_separately_without_erasing_the_original(process):
    root, line = process
    finding_record = finding()
    missing = dict(finding_record, links=[])
    append_event(root, line, missing)
    amendment = dict(verified(missing), resolution="open",
                     links=["triage:"+missing["event_id"], *finding_record["links"]])
    append_event(root, line, amendment)
    with pytest.raises(EventValidationError, match="R-SAMPLE"):
        verify_completed_retrospective(root, line)
    review = verified(missing)
    review["evidence"]["sha256"] = "e"*64
    append_event(root, line, review)
    verify_completed_retrospective(root, line)
    assert read_verified_events(root, line)[0]["links"] == []


def test_later_triage_cannot_postpone_an_existing_deadline_or_sign_itself_off(tmp_path, process):
    root, line = process
    problem = finding()
    changes = ["triage:"+problem["event_id"], "owner:methods", "due:2099-01-01", "backlog:R-LATER"]
    amendment = dict(verified(problem), links=changes)
    for record in (problem, amendment):
        append_event(root, line, record)
    result = _run(tmp_path, "verify", "--all")
    assert result.returncode == 2
    assert "R-SAMPLE" in result.stderr and "overdue" in result.stderr and "R-LATER" not in result.stderr

@pytest.mark.parametrize("field", ["note", "review", "failure", "stata"])
def test_require_test_evidence_and_reject_placeholder_hashes(process, field):
    root, line = process
    problem = finding()
    review = verified(problem)
    if field == "note":
        review["evidence"]["kind"] = "note"
    elif field == "stata":
        review["links"][-1] = "stata:"+"0"*64
    else:
        (review if field == "review" else problem)["evidence"]["sha256"] = "0"*64
    for event in (problem, review):
        append_event(root, line, event)
    with pytest.raises(EventValidationError, match="R-SAMPLE"):
        verify_completed_retrospective(root, line)

def test_a_failed_reproduction_can_complete_a_placeholder_intake(process):
    root, line = process
    issue = finding()
    issue["evidence"]["sha256"] = "0" * 64
    issue["links"][0] = "owner:tbd"
    recovery = dict(verified(issue), resolution="open", links=["triage:"+issue["event_id"], "owner:methods"])
    review = verified(issue)
    review["evidence"]["sha256"] = "e" * 64
    for event in (issue, recovery, review):
        append_event(root, line, event)
    verify_completed_retrospective(root, line)

def test_append_only_assignment_preserves_the_first_valid_due_date(tmp_path, process):
    root, line = process
    first = dict(finding(), links=[])
    dates = dict(verified(first), resolution="open", links=["triage:"+first["event_id"], "due:2026-12-30"])
    identity = dict(verified(first), resolution="open", links=["triage:"+first["event_id"],
                    "owner:methods", "backlog:R-FIRST", "due:2099-01-01"])
    for event in (first, dates, identity):
        append_event(root, line, event)
    error = _run(tmp_path, "verify", "--all").stderr
    assert "R-FIRST" in error and "2026-12-30" in error and "overdue" in error


def case_table(rows, modes="['plain', 'translated']"):
    return (
        f"MODES: tuple = {modes}\n"
        f"CASES = {rows}\n"
        "@pytest.mark.parametrize('mode', MODES)\n"
        "@pytest.mark.parametrize(argnames='row', argvalues=CASES)\n"
        "def test_domain(row, mode):\n    assert selected(row, mode) == expected(row, mode)\n"
    )


@pytest.mark.parametrize("change", ["lost", "substitute", "mode", "empty", "decorator", "replace_review", "initially_empty"])
def test_keep_reviewed_inputs_even_when_the_test_name_and_positions_still_exist(tmp_path, process, change):
    root, line = process
    problem = finding()
    check = verified(problem)
    matrix = tmp_path/"tests/test_sample.py"
    original = case_table("[{'p': .004}, {'p': .401}, {'p': 0.0}]")
    matrix.write_text(case_table("[]") if change == "initially_empty" else original)
    append_event(root, line, problem)
    append_event(root, line, check)
    assert not any("input:" in item for item in check["links"])
    if change != "initially_empty":
        verify_completed_retrospective(root, line)
    archive_event_log(root, line)
    if change == "lost":
        matrix.write_text(original.replace("{'p': .401}, ", ""))
    elif change in ("substitute", "replace_review"):
        matrix.write_text(original.replace(".401", ".004"))
    elif change == "mode":
        matrix.write_text(original.replace("'translated'", "'plain'"))
    elif change == "empty":
        matrix.write_text(case_table("[]"))
    elif change == "decorator":
        matrix.write_text(original.replace("@pytest.mark.parametrize('mode', MODES)\n", ""))
    if change == "replace_review":
        replacement = verified(problem)
        replacement["evidence"]["sha256"] = "e"*64
        append_event(root, line, replacement)
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


def test_reviewed_cases_survive_reordering_and_expansion_but_not_replacement(tmp_path, process):
    root, line = process
    issue = finding()
    matrix = tmp_path/"tests/test_sample.py"

    def program(values):
        return (f"@pytest.mark.parametrize('a,b', {values})\n"
                "def test_domain(a,b): assert selected(a) == b\n")

    matrix.write_text(program("[(1, 2), (2, 3)]"))
    for event in (issue, verified(issue)):
        append_event(root, line, event)
    matrix.write_text(program("[(2,3), (1,3), (1,2)]"))
    verify_completed_retrospective(root, line)
    matrix.write_text(program("[(2,3), (1,3), (1,1)]"))
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


@pytest.mark.parametrize("change", ["inner", "named", "skip", "oversized", "forged"])
def test_read_the_actual_review_matrix_without_executing_its_source(tmp_path, process, change):
    root, line = process
    issue = finding()
    marker = tmp_path/"ran"
    matrix = tmp_path/"tests/test_sample.py"
    rows = "[(VALUE, 2), (3, 4)]" if change != "oversized" else str([(i, i*i) for i in range(500)])
    text = (
        f"open({str(marker)!r}, 'w').close()\n"
        "VALUE = 1\n"
        f"SAMPLES = {rows}\n"
        "ALIAS = SAMPLES\n"
        "@pytest.mark.parametrize('a,b', ALIAS)\n"
        "def test_domain(a,b): assert selected(a) == b\n"
    )
    matrix.write_text(text)
    append_event(root, line, issue)
    review = verified(issue)
    if change == "forged":
        review["links"].append("input:"+"a"*64)
        with pytest.raises(EventValidationError, match="regression"):
            append_event(root, line, review)
        return
    append_event(root, line, review)
    verify_completed_retrospective(root, line)
    assert not marker.exists()
    template = {
        "inner": ("VALUE = 1", "VALUE = 19"),
        "named": ("SAMPLES = ", "SAMPLES = []\n_UNUSED = "),
        "skip": ("(3, 4)", "pytest.param(3, 4, marks=pytest.mark.skip)"),
        "oversized": ("(499, 249001)", "(499, 499)"),
    }
    matrix.write_text(text.replace(*template[change]))
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)
    assert not marker.exists()


def test_a_review_written_before_the_regression_needs_new_evidence(tmp_path, process):
    root, line = process
    issue = finding()
    path = tmp_path/"tests/test_sample.py"
    original = path.read_text()
    path.write_text(case_table("[]"))
    for record in (issue, verified(issue)):
        append_event(root, line, record)
    path.write_text(original)
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)
    repeat = verified(issue)
    append_event(root, line, repeat)
    with pytest.raises(EventValidationError, match="REVIEW"):
        verify_completed_retrospective(root, line)
    fresh = verified(issue)
    fresh["evidence"]["sha256"] = "f"*64
    append_event(root, line, fresh)
    verify_completed_retrospective(root, line)


def test_relabeling_an_old_log_cannot_cover_an_expanded_matrix(tmp_path, process):
    root, line = process
    issue = finding()
    path = tmp_path/"tests/test_sample.py"
    path.write_text(case_table("[0]"))
    for record in (issue, verified(issue)):
        append_event(root, line, record)
    path.write_text(case_table("[0, 1]"))
    append_event(root, line, verified(issue))
    with pytest.raises(EventValidationError, match="REVIEW"):
        verify_completed_retrospective(root, line)


@pytest.mark.parametrize("change", ["missing", "present_only", "swap", "helper", "success_only", "replace_review", "same_field"])
def test_preserve_reviewed_result_checks_when_inputs_and_status_still_pass(tmp_path, process, change):
    root, line = process
    problem = finding()
    path = tmp_path/"tests/test_sample.py"
    program = (
        "def compare(row):\n"
        "    assert row['effect'] == expected()\n"
        "    np.testing.assert_allclose(row['uncertainty'], reference())\n"
        "@pytest.mark.parametrize('offset', [0, 1])\n"
        "def test_domain(offset):\n"
        "    response = run(offset)\n"
        "    assert response.status_code == 200\n"
        "    row = response.json()\n"
        "    compare(row)\n"
        "    assert row['probability'] == probability()\n"
        "    assert row['probability'] > 0\n"
    )
    path.write_text(program)
    for event in (problem, verified(problem)):
        append_event(root, line, event)
    archive_event_log(root, line)
    path.write_text(program + "    assert row['units'] == units()\n")
    verify_completed_retrospective(root, line)
    equality = "    assert row['probability'] == probability()\n"
    if change in ("missing", "replace_review"):
        program = program.replace(equality, "")
    elif change == "present_only":
        program = program.replace(equality, "    assert row['probability']\n")
    elif change == "swap":
        program = program.replace("['probability']", "['other']")
    elif change == "helper":
        program = program.replace("    np.testing.assert_allclose(row['uncertainty'], reference())\n", "")
    elif change == "same_field":
        program = program.replace(equality, "    assert row['probability'] > 0\n")
    else:
        program = program.split("    row =")[0]
    path.write_text(program)
    if change == "replace_review":
        replacement = verified(problem)
        replacement["evidence"]["sha256"] = "e"*64
        append_event(root, line, replacement)
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


@pytest.mark.parametrize("before,after", [
    ("row.get('lower') == actual()", "row.get('upper') == actual()"),
    ("row['lower'] < 0", "row['lower'] > 0"),
    ("row.estimate == pytest.approx(1, abs=1e-12)", "row.estimate == pytest.approx(1, abs=1e-3)"),
    ("row['left'] != row['right']", "row['left'] == row['right']"),
    ("row['value'] == expected()", "row['value'] is not None"),
])
def test_preserve_what_a_result_check_measures(tmp_path, process, before, after):
    root, line = process
    issue = finding()
    path = tmp_path/"tests/test_sample.py"
    source = "def test_domain():\n    row = result()\n    assert " + before + "\n"
    path.write_text(source)
    for record in (issue, verified(issue)):
        append_event(root, line, record)
    path.write_text(source.replace("row", "renamed") + "    assert renamed['status']\n")
    verify_completed_retrospective(root, line)
    path.write_text(source.replace(before, after))
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


@pytest.mark.parametrize("change", [
    "missing", "alias", "nested", "empty", "helper", "dynamic", "swap", "comparison", "reverse", "tolerance",
    "comprehension", "method", "operator", "same_scope",
])
def test_hold_each_iteration_to_the_reviewed_checks(tmp_path, process, change):
    root, line = process
    issue = finding()
    path = tmp_path/"tests/test_sample.py"
    source = (
        "METRICS = ('effect', 'uncertainty', 'probability')\n"
        "ALIAS = METRICS\n"
        "LIMIT = 1e-12\n"
        "def compare(value, expected):\n"
        "    assert value == expected\n"
        "def test_domain():\n"
        "    cases = ('small', 'large')\n"
        "    years = [1990, 2000]\n"
        "    response = run()\n"
        "    assert response.status_code == 200\n"
        "    for case in cases:\n"
        "        for key in ALIAS:\n"
        "            assert result(case)[key] == reference(case)[key]\n"
        "    for year in years:\n"
        "        compare(observed(year), expected(year))\n"
        "    for item in dataset.values():\n"
        "        assert item.error < LIMIT\n"
        "    for key in ('a', 'b'):\n"
        "        assert check(key)\n"
        "    for key in ('c', 'd'):\n"
        "        assert verify(key)\n"
        "    assert all(valid(point) for point in (1, 2, 3))\n"
        "    assert actual_count() <= expected_count()\n"
        "    np.testing.assert_array_equal(actual(), expected())\n"
    )
    path.write_text(source)
    for event in (issue, verified(issue)):
        append_event(root, line, event)
    archive_event_log(root, line)
    expanded = source.replace("'effect', 'uncertainty', 'probability'", "'probability', 'effect', 'extra', 'uncertainty'")
    expanded = expanded.replace("[1990, 2000]", "[2020, 2000, 1990]")
    path.write_text(expanded)
    verify_completed_retrospective(root, line)
    changed = {
        "missing": source.replace("'uncertainty', ", ""),
        "alias": source.replace("ALIAS = METRICS", "ALIAS = ('effect',)"),
        "nested": source.replace("'small', 'large'", "'small',"),
        "empty": source.replace("in ALIAS", "in ()"),
        "helper": source.replace("[1990, 2000]", "[2000]"),
        "dynamic": source.replace("dataset.values()", "dataset.values()[:1]"),
        "swap": source.replace("check(key)", "temporary(key)").replace("verify(key)", "check(key)").replace("temporary(key)", "verify(key)"),
        "comparison": source.replace("value == expected", "value != expected"),
        "reverse": source.replace("actual_count() <= expected_count()", "actual_count() > expected_count()"),
        "tolerance": source.replace("1e-12", "1e-2"),
        "comprehension": source.replace("(1, 2, 3)", "(1, 2)"),
        "method": source.replace("assert_array_equal", "assert_allclose"),
        "operator": source.replace("value == expected", "value >= expected"),
        "same_scope": source.replace("in ALIAS", "in ('effect',)").replace("in ('a', 'b')", "in (*ALIAS, 'a', 'b')"),
    }[change]
    path.write_text(changed)
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


@pytest.mark.parametrize("domain", ["()", "[]", "{}", "CASES", "local"])
def test_an_empty_loop_cannot_verify_a_fix(tmp_path, process, domain):
    root, line = process
    problem = finding()
    path = tmp_path/"tests/test_sample.py"
    path.write_text("CASES = ()\ndef test_domain():\n    local = CASES\n"
                    f"    for case in {domain}:\n        assert observed(case) == expected(case)\n")
    for event in (problem, verified(problem)):
        append_event(root, line, event)
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)


@pytest.mark.parametrize("change", ["domain", "constant"])
def test_review_the_values_in_scope_when_a_check_runs(tmp_path, process, change):
    root, line = process
    problem = finding()
    path = tmp_path/"tests/test_sample.py"
    source = (
        "def test_domain():\n"
        "    fields = ('a', 'b')\n"
        "    tolerance = 1e-12\n"
        "    for key in fields:\n"
        "        assert error(key) < tolerance\n"
        "    fields = other_fields()\n"
        "    tolerance = 0.2\n"
        "    follow_up(fields, tolerance)\n"
    )
    path.write_text(source)
    for event in (problem, verified(problem)):
        append_event(root, line, event)
    verify_completed_retrospective(root, line)
    path.write_text(source.replace("'a', 'b'", "'a',") if change == "domain" else source.replace("1e-12", "1e-2"))
    with pytest.raises(EventValidationError, match="regression"):
        verify_completed_retrospective(root, line)
