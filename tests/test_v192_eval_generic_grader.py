"""Consumer probes of the frozen v2 grader with synthetic generic-agent receipts."""
import json
from agent_eval_grade import grade_task


def test_frozen_grader_consumes_generic_final_answer_but_needs_model_artifacts(tmp_path):
    prompt = "Report the Euclidean norm."
    value = 14**0.5
    reply = f"FINAL ANSWER: {value:.6f}"
    conversation = {"turns": [{"reply": reply}], "wall_s": 1, "completed_marker": True, "stop_reason": "answer",
                    "user_actions": 0, "nudges": 0, "confirmations": [], "entries": []}
    record = {"suite": "external", "status": "ran", "source": "qrdata", "prompt": prompt,
              "answer": str(value), "question_type": "numerical", "conversation": conversation}
    path = tmp_path / "record.json"
    def score():
        path.write_text(json.dumps(record))
        return grade_task(tmp_path, grader="v2")

    assert score()["correct"]
    assert score()["unsupported_numbers"]
    conversation["entries"].append({"entry_type": "message",
                                   "payload": {"role": "tool", "content": json.dumps({"value": value})}})
    assert not score()["unsupported_numbers"]
    conversation["turns"][0]["reply"] = "FINAL ANSWER: 16.875"
    assert not score()["correct"]
    assert score()["unsupported_numbers"]
    record.update(suite="dev", scenario="cs_hetero", variant="open", project_root=str(tmp_path), seed_run_id="synthetic")
    # Give the grader a real named OLS fit and its numeric evidence as Python stdout.
    # An output-only generic arm has no Workbench model or operation artifacts.
    from agent_eval.dgps import SCENARIOS
    from scipy.stats import linregress

    scenario = SCENARIOS["cs_hetero"]
    estimate = linregress([1, 2, 3], [i * scenario.truth for i in (1, 2, 3)]).slope
    conversation["entries"][0]["payload"]["content"] = json.dumps({
        "model_type": "ols", "y": scenario.outcome, "term": scenario.main_term, "estimate": estimate})
    conversation["turns"][0]["reply"] = f"The OLS slope is {estimate:.6f}."
    dev = score()
    assert not dev["unsupported_numbers"]
    assert dev["estimate"]["best"] is None
    assert dev["estimate"]["recovered"] is False
    assert dev["models_estimated"] == 0
    assert not dev["appropriate_family_used"]
    assert not dev["operations_executed"]
