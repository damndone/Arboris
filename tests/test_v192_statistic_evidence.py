import asyncio
from decimal import Decimal
import json

import pandas as pd
import pytest

from tests.test_agent_initial_plan_facts import panel_seed
from workbench.agent.initial_plan_facts import initial_plan_facts
from tests.test_numeric_grounding import _published_result, _tool, ScriptedAdapter
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.numeric_grounding import calculate, check, evaluate
from workbench.agent.numeric_grounding_claims import C,U,V, checked_draft, review
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolDefinition, ToolRegistry
from workbench.services.statistic_evidence import profile_counts, reverse_interval, statistics, value_refs
from workbench.statistical_exploration_compute import execute_exploration
from workbench.statistical_exploration_spec import ExplorationSpec


def summary(name="salary", values=(10,20,90)):
    result = execute_exploration(pd.DataFrame({name:values}),ExplorationSpec("summarize_detail",(name,)))
    return _published_result("statistical.explore","statistical_exploration",result)


def test_real_workbench_roles_do_not_borrow_and_repair_is_local():
    receipt = summary()
    text = "The mean of salary is 20.\nThe median of salary is 20.\nKeep the sample definition."
    audit, before, after = checked_draft(text,[receipt])
    assert [v.status for v in audit.claims]==[C,V]
    assert before[0].status==C and not after
    assert audit.text==text.replace("20.","40.0.",1)
    assert not check(audit.text,[receipt])
    assert check("salary 的均值为 20。",[receipt])
    assert review("salary 的均值为 40。",[receipt]).claims[0].status==V
    assert check("The mean of salary is 40%.",[receipt])
    assert check("The mean of salary is 20.",[{"role":"user","content":"Give mean for salary."}])[0].status == U
    question = [{"role":"user","content":"Calculate the mean of the group."}]
    assert not review("This group has 20 observations.",question).missing
    text = "For a different sample, the mean of salary is 20."
    audit, _, findings = checked_draft(text,[receipt])
    assert audit.text == text and findings[0].status == U
    assert review("The mean of salary is 20.",[receipt],disable="repair").text.endswith("20.")


def test_markers_bind_to_one_visible_field_and_reject_ambiguity():
    receipt = summary()
    item = receipt["content"][0]["artifacts"][0]
    refs = value_refs(item["evidence_ref"],item["result"])
    marker = refs["variables/salary/mean"]
    text = f"The mean of salary is {marker}."
    assert "40" in checked_draft(text,[receipt])[0].text
    wrong = text.replace("mean","median")
    assert checked_draft(wrong,[receipt])[2]
    assert check("The mean of salary is 40 [[c:"+refs["variables/salary/std_dev"][4:-2]+"]]",[receipt])
    assert check(text,[])
    other = summary(values=(5,10,75))
    assert check("The mean of salary is 40.",[receipt,other])
    assert not check("The mean of salary is 40.",[receipt,receipt])
    item["result"]["_omitted_item_count"] = 1
    assert not list(statistics(item["evidence_ref"],item["result"]))
    assert checked_draft(text,[receipt])[2]


def test_calculation_graph_preserves_order_and_does_not_certify_an_unrelated_claim(tmp_path):
    from types import SimpleNamespace
    from workbench.agent.numeric_grounding_claims import checked_delivery

    trace = []
    expr = "11/16 - 3/8"
    evaluate(expr,_trace=trace)
    assert trace[-1]==("Sub",[2,5],.3125)
    messages = [{"role":"user","content":"11 of 16 versus 3 of 8"},_tool(calculate([{"expression":expr}]),"calculate")]
    repo = JsonlSessionRepository(tmp_path)
    repo.create_session("s",chain_id="c",role="chain")
    agent = SimpleNamespace(session_id="s",repository=repo,_steps_used=1)
    answer = "0.6875 − 0.3750 = 0.3125"
    for _ in range(2):
        assert checked_delivery(agent,answer,messages,"cmd") == (answer,())
    graphs = repo.branch_stage("s","cmd","statistics:1").payload["graphs"]
    assert next(iter(graphs.values()))["nodes"][-1]==["Sub",[2,5],.3125]
    audit = review("0.6875 − 0.3750 = 0.3125",messages)
    assert next(iter(audit.graphs.values()))["nodes"][-1] == ("Sub",[2,5],.3125)
    assert check("0.3750 − 0.6875 = 0.3125",messages)
    assert check("0.6875 − 0.3750 = 0.3125\nOther coefficient = 0.6875",messages)
    assert check("0.6875 − 0.3750 = 0.3125",messages[1:])
    assert check("0.6875 − 0.3750 = 0.3125",[*messages,{"role":"user","content":"start over"}])


def test_count_requires_registered_fraction_and_reproducible_display(panel_seed):
    assert profile_counts(2044,.435) is None
    assert profile_counts(2044,890/2044)==(890,1154)
    assert {round(v/2044,3) for v in (889,890)}=={.435}
    body = "hours has 2,044 rows. 2,044 × (1 − 0.435) ≈ 1,154 valid values."
    provider, run = panel_seed
    observations = initial_plan_facts(provider, owner_run_id=run.name, active_head_run_id=run.name)
    observations["dataset"].update(row_count=2044,columns=[{"name":"hours","missing_rate":890/2044}])
    msg = {"role":"system","name":"workbench_data_prefetch","content":{"context":{"observations":observations}}}
    audit, prior, after = checked_draft(body,[msg])
    assert prior[0].status==C and not after and "2,044 − 890 = 1,154" in audit.text
    assert check(body,[])[0].status==U
    assert check(body.replace("1,154","1,155"),[msg])
    observations["dataset"].update(row_count=3200,columns=[{"name":"cost","missing_rate":361/3200}])
    user = {"role":"user","content":"The sample size of valid cost values is 3,900."}
    text = ("cost: 3,200 rows, 11.3% missing, 2,839 valid cost values.\n"
            "3,900 > 2,839. The scale factor is √(2,839/3,900) ≈ 0.853.")
    assert not check(text,[user,msg])
    for wrong in (text.replace("0.853", "0.854"), text.replace("0.853", "0.853%"),
                  text.replace("2,839", "2,838"), text.replace("11.3%", "11.5%"),
                  text.replace("valid cost", "valid mass"), text.replace(">", "<"),
                  text + " Unrelated slope 0.853."):
        assert check(wrong,[user,msg])
    assert check(text,[msg])
    assert check(text,[msg,user])
    assert check(text,[dict(user,content=user["content"].replace("cost","mass")),msg])
    observations["dataset"].update(row_count=2044,columns=[{"name":"hours","missing_rate":.435}])
    assert check(body,[msg])[0].status==U


@pytest.mark.parametrize("bounds",[("-4.21","1.09"),("1.03","4.37"),("-8.33","-2.11")])
def test_reversal_is_involutive_including_mixed_signs(bounds):
    pair = tuple(map(Decimal,bounds))
    flipped = reverse_interval(*pair,scale="difference",sides=2)
    assert reverse_interval(*flipped,scale="difference",sides=2)==pair
    assert reverse_interval(*pair,scale="difference",sides=1) is None
    assert reverse_interval(*pair,scale="ratio",sides=2)==((1/pair[1],1/pair[0]) if pair[0]>0 else None)
    row = {"difference":"early minus late","means":{"early":2,"late":1},
           "confidence_interval":{"of":"mean paired difference (first minus second)","estimate":float(sum(pair)/2),
                                  "level":.95,"lower":float(pair[0]),"upper":float(pair[1])}}
    receipt = _published_result("test.evidence","workflow_capability_result",{"results":[row]})
    text = f"95% CI [{flipped[0]}, {flipped[1]}] for late minus early."
    assert not check(text,[receipt])
    assert check(text.replace("95%","99%"),[receipt])
    for i in (0, 1):
        wrong = text.replace(str(flipped[i]), str(flipped[1-i]))
        assert check(wrong, [receipt])
        claims = review(wrong, [receipt]).claims
        assert [c.status for c in claims] == ([C, V] if i == 0 else [V, C])


def test_real_tool_and_scripted_agent_persist_repair_without_another_model_call(tmp_path):
    step = summary()["content"][0]
    repo = JsonlSessionRepository(tmp_path/"workbench")
    repo.create_session("s",chain_id="c",role="chain")
    tools = ToolRegistry()

    async def result(arguments, context):
        return {"executed":True,"operation":{"status":"completed","record_id":"rec"},"results":[step]}

    tools.register(ToolDefinition(tool_id="run_operation",version="v1",input_schema={"type":"object"},
                                  side_effect="none",handler=result))
    adapter = ScriptedAdapter([{"tool_call_id":"test","tool_id":"run_operation","arguments":{}},
                              "salary 的均值为 20。"])
    agent = AgentCore(repo,AgentEventStream(tmp_path/"workbench"),adapter,session_id="s",
                      tools=tools.descriptors(),tool_runtime=tools)
    answer = asyncio.run(agent.prompt("计算 salary 的均值"))
    assert "40" in answer and "20" not in answer and len(adapter.requests)==2
    log = [p.payload for p in repo.get_branch("s") if p.payload.get("message_type")=="statistic.v1"]
    assert len(log)==1 and log[0]["revision"]==answer and "20" in log[0]["content"]
    assert "statistic.v1" not in json.dumps(repo.get_branch("s")[-1].payload)


def test_cross_tabulation_binds_both_event_and_denominator_after_reordering():
    frame = pd.DataFrame({"group":["red"]*4+["blue"]*6,"state":["yes","no","no","no"]+["yes"]*6})
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    table = execute_exploration(frame,ExplorationSpec("tabulate",("state",),options={"group_by":"group"}))
    result,_ = _public_operation_artifact_result("statistical_exploration",{"result":table})
    result["dataset_source"] = {"sha256":"a"*64}
    receipt = _published_result("statistical.explore","statistical_exploration",result)
    other = summary()
    item = other["content"][0]["artifacts"][0]
    item["artifact_id"] = item["evidence_ref"]["artifact_id"] = "other"
    for context in ([receipt],[receipt,other],[other,receipt]):
        assert not check("Joint probability red yes = 1/10 = 0.10",context)
        assert not check("Conditional probability yes given red = 1/4 = 0.25",context)
        assert check("Joint probability red yes = 1/4 = 0.25",context)[0].status==C
        assert check("Conditional probability yes given red = 1/10 = 0.10",context)[0].status==C
        assert not check("Conditional probability red given yes = 1/7 = 0.1429",context)
        assert check("Conditional probability red given yes = 1/4 = 0.25",context)[0].status==C
        assert check("Conditional probability red yes = 1/4 = 0.25",context)[0].status==U
        assert check("Conditional probability red given yes = 1/7 = 0.1429%",context)
    result["groups"].reverse()
    assert not check("Joint probability red yes = 1/10 = 0.10",[receipt])
    result["groups"][0]["frequencies"].pop()
    assert check("Joint probability red yes = 1/10 = 0.10",[receipt])[0].status==U


def test_claims_never_turn_mismatched_or_missing_citations_into_evidence():
    message = summary()
    item = message["content"][0]["artifacts"][0]
    ref = {**item["evidence_ref"],"artifact_type":item["artifact_type"]}
    receipt = {"available":True,"status":"complete","evidence_ref":ref,"result":item["result"]}
    text = "The mean of salary is 20."
    assert check(text,[_tool({"artifact_evidence":receipt})])[0].status==C
    for wrong in (dict(receipt,status="partial"),dict(receipt,available=False)):
        assert not review(text,[_tool({"artifact_evidence":wrong})]).claims
    assert not review(text,[{"role":"assistant","content":message["content"]}]).claims
    assert not review(text,[message,{"role":"user","content":"Another task"}]).claims
    assert not review(text,[dict(message,content=[])]).claims


def test_statistic_modifiers_and_column_labels_never_fall_through_to_plain_mean():
    receipt = summary()
    for text in ("The weighted mean of salary is 40.", "The adjusted mean of salary is 30.",
                 "salary 的加权均值为 40。", "The pooled mean of salary is 20."):
        audit, _, remaining = checked_draft(text,[receipt])
        assert audit.text==text and remaining[0].status==U
    text = "mean(salary) = 40\npercentage points"
    assert review(text,[receipt]).claims[0].status==V
    table = "| Variable | Mean | Median |\n|---|---:|---:|\n| salary | 40 | 20 |"
    assert [c.status for c in review(table,[receipt]).claims]==[V,V]
    assert check(table.replace("| 40 | 20 |","| 20 | 40 |"),[receipt])[0].status==C
    assert check("| salary | mean |\n| value | 20 |",[receipt])[0].status==C
    assert not check("| salary | median |\n| value | 20 |",[receipt])
    assert not review("| salary | mean |\n\nOther table\n| value | 20 |",[receipt]).claims
    assert check("Paired t test p-value = 0.10. This proves equality.",[receipt])[0].status==C
    assert not any(c.role=="interpretation" for c in review("p-value = 0.10. This does not prove equality.",[receipt]).claims)


def test_repeated_event_requires_the_named_event_and_sampling_assumption():
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    frame = pd.DataFrame({"x":["a","a","b","c","b"]})
    table = execute_exploration(frame,ExplorationSpec("tabulate",("x",)))
    result,_ = _public_operation_artifact_result("statistical_exploration",{"result":table})
    receipt = _published_result("statistical.explore","statistical_exploration",result)
    text = "With independent draws, P(3 b) = 0.064."
    assert review(text,[receipt]).claims[0].status==V
    assert check(text.replace("064","216"),[receipt])[0].status==C
    for changed in ("Without independent draws", "With draws without replacement", "With correlated draws"):
        assert check(text.replace("With independent draws",changed),[receipt])[0].status==U
    assert check(text.replace("3 b","3 other"),[receipt])[0].status==U


def test_claims_do_not_substitute_filtered_or_represented_values_for_source_rows():
    receipt = summary()
    result = receipt["content"][0]["artifacts"][0]["result"]
    result["filters"] = [{"column": "sample", "operator": "eq", "value": "region"}]
    for value in (40, 55):
        text = f"For the full sample, the mean of salary is {value}."
        audit, _, remaining = checked_draft(text, [receipt])
        assert audit.text == text and remaining[0].status == U
    assert review("The mean of salary is 55.", [receipt]).text.endswith("55.")
    assert review("The mean of salary is 40.", [receipt]).claims[0].status == V


def test_frequency_weighted_population_is_never_the_stored_row_count():
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    data = pd.DataFrame({"paint": ["gold", "red", "red"], "units": [6, 1, 1]})
    result = execute_exploration(data, ExplorationSpec("tabulate", ("paint",), options={"frequency_weight": "units"}))
    result, _ = _public_operation_artifact_result("statistical_exploration", {"result": result})
    receipt = _published_result("statistical.explore", "statistical_exploration", result)
    text = "With independent draws from the weighted population, P(2 red) = 0.0625."
    assert review(text, [receipt]).claims[0].status == V
    assert check(text.replace("0.0625", "0.4444"), [receipt])[0].status == C
    assert check(text.replace("weighted", "unweighted"), [receipt])[0].status == U
    result.pop("weighted_count_scope")
    assert review(text, [receipt]).claims[0].status == V
    result["variables"]["paint"]["valid"] = 7
    assert check(text, [receipt])[0].status == U


@pytest.mark.parametrize("first,second,verb", [("warm", "cold", "increased"), ("cold", "warm", "decreased")])
def test_paired_change_binds_sign_order_and_scale(first, second, verb):
    row = {"difference": "cost_warm minus cost_cold", "means": {"cost_warm": 7.1, "cost_cold": 8.33},
           "effect_size": {"effect_size_name": "mean_paired_difference", "value": -1.23},
           "confidence_interval": {"estimate": -1.23, "lower": -1.65, "upper": -0.81, "level": 0.95,
                                   "of": "mean paired difference (first minus second)"}}
    receipt = _published_result("test.evidence", "workflow_capability_result", {"results": [row]})
    text = f"The mean cost {verb} from cost_{first} to cost_{second} by 1.23."
    assert review(text, [receipt]).claims[0].status == V
    assert not check("We did not pool groups. " + text, [receipt])
    assert check("If " + text, [receipt])[0].status == U
    for other in (text.replace("1.23", "1.32"), text.replace(verb, "decreased" if verb == "increased" else "increased")):
        assert check(other, [receipt])[0].status == C
    assert check(text.replace("1.23", "1.23%"), [receipt])[0].status == U
    assert check(text.replace("cost_cold", "other_cold"), [receipt])
    assert check(text + " An unrelated slope is 1.23.", [receipt])
    pair = (f"Mean cost was {row['means']['cost_'+first]} in {first} vs {row['means']['cost_'+second]} in {second}, "
            f"a mean {verb[:-1]} of 1.23.")
    assert not check(pair, [receipt])
    for wrong in (pair.replace("7.1", "8.33"), pair.replace("warm", "hot"), pair.replace("1.23", "1.23%"),
                  pair.replace("cost", "income"), pair.replace("1.23", "1.32"),
                  pair.replace(verb[:-1], "decrease" if first == "warm" else "increase")):
        assert check(wrong, [receipt])
