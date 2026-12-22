from workbench.lineage.op_spec import op_spec_for_stage


def test_op_spec_stable_same_inputs():
    s1 = op_spec_for_stage("estimation", form={"model_type": "ols"}, config={"random_seed": 20260429})
    s2 = op_spec_for_stage("estimation", form={"model_type": "ols"}, config={"random_seed": 20260429})
    assert s1 == s2


def test_op_spec_excludes_volatile():
    s = op_spec_for_stage("estimation", form={"model_type": "ols", "run_id": "x", "started_at": "t"}, config={"random_seed": 20260429})
    assert "run_id" not in s and "started_at" not in s


def test_op_spec_includes_seed():
    s = op_spec_for_stage("imputation", form={}, config={"random_seed": 20260429})
    assert s.get("random_seed") == 20260429


def test_stage_inputs_bind_to_their_first_consumer_and_keep_empty_defaults():
    def spec(stage, **form):
        return op_spec_for_stage(stage, form=form, config={})

    assert not spec("source", transpose=False, sheet_name=None, labels={})
    assert not spec("estimation", estimation_engine="v1"), "Only the executed engine and policy bind model identities"
    assert not spec("estimation", survey_replicate_weights=[], honest_did=False, cs_anticipation=0)
    for stage, fields in (
        ("source", dict(sheet_name="sheet", transpose=True, labels={"user_missing_values": {"x": [7]}})),
        ("estimation", dict(sampling_weight="w", survey_df="design", cs_anticipation=1, focal_x="price")),
        ("diagnostics", dict(prediction_shuffle=False, prediction_final_holdout_fraction=0)),
        ("report", dict(statistical_tests={"reference_means": {"y": 1}})),
    ):
        assert spec(stage, **fields) == fields, "Include every active declaration in the consuming stage identity"
    form = dict(y="outcome", x=["b", "a"])
    assert spec("imputation", **form) == {}
    form["imputation"] = {"method": "mice", "m": 1}
    assert spec("imputation", **form) != spec("imputation", **{**form, "x": ["a", "b"]})


def test_model_change_isolated_to_estimation():
    src1 = op_spec_for_stage("source", form={"model_type": "ols"}, config={"random_seed": 20260429})
    src2 = op_spec_for_stage("source", form={"model_type": "iv_2sls"}, config={"random_seed": 20260429})
    assert src1 == src2   # upstream unaffected by model_type
    est1 = op_spec_for_stage("estimation", form={"model_type": "ols"}, config={"random_seed": 20260429})
    est2 = op_spec_for_stage("estimation", form={"model_type": "iv_2sls"}, config={"random_seed": 20260429})
    assert est1 != est2
