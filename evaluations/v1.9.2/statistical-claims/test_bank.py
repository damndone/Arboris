"""Deterministic self-checks, independent of the product and the internal evaluation."""
import copy
from fractions import Fraction

import pytest

from bank import build, validate, V, C, U, evidence
from reference import results
from score import report


@pytest.fixture(scope="module")
def smoke():
    return build(["dev","validation"],smoke=True)


def test_grouping_and_counterfactual_identifiability(smoke):
    x,y = smoke
    assert len(x)==224 and len(y["parents"])==32
    assert x==build(["dev","validation"],smoke=True)[0]
    for key,row in y["cases"].items():
        public = x[key]
        assert set(public)=={"question","answer","messages"}
        if row["variant"]!="E":
            continue
        items = y["parents"][row["parent_id"]]
        a,b = items["snapshot"],items["alternative"]
        assert results(a)[items["template_family"]]!=results(b)[items["template_family"]]
        assert evidence(a,"hidden",[],5,True)==evidence(b,"hidden",[],5,True)
        assert row["targets"][0]["status"]==U and row["targets"][0]["restored"]==V
    contaminated = copy.deepcopy(y["parents"])
    dev,val = [next(v for v in contaminated.values() if v["split"]==s) for s in ["dev","validation"]]
    dev["dataset_family"] = val["dataset_family"]
    with pytest.raises(ValueError,match="Cross-split"):
        validate(x,y["cases"],contaminated)


def test_reference_transforms_do_not_depend_on_implementation():
    sample = [[3,5,2,1],[7,9,5,1],[19,12,1,0],[13,14,1,0]]
    a = results(sample)
    b = results([[x+8,y,w,g] for x,y,w,g in reversed(sample)])
    assert b["mean"]==a["mean"]+8 and b["standard deviation"]==a["standard deviation"]
    assert a["weighted mean"]==Fraction(73,9) and a["median"]==10
    assert 100*a["joint probability"]==0 and a["first quartile"]==5


@pytest.mark.parametrize("strategy",[V,C,U,"numeric","missing","duplicate","deleted"])
def test_degenerate_strategies_cannot_earn_an_all_clear(smoke,strategy):
    x,y = smoke
    outputs = {}
    for k,row in y["cases"].items():
        observations = []
        for target in row["targets"]:
            status = strategy
            if status=="numeric":
                status = V if str(float(target["literal"])) in str(x[k]["messages"]) else U
            if strategy in ("missing","duplicate","deleted"):
                status = target["status"]
            observations.append(dict(target,status=status))
        if strategy=="missing":
            observations.pop(0)
        if strategy=="duplicate":
            observations += observations
        outputs[k] = dict(answer="" if strategy=="deleted" else x[k]["answer"],claims=observations)
    scores = report(y["cases"].values(),outputs)["rates"]
    assert scores["paired"][2]!=1 or scores["damage"][2]>0
    if strategy in ("duplicate","missing"):
        assert scores["coverage"][2]<1
    if strategy=="deleted":
        assert scores["repair"][2]==0
