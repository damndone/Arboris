import pytest

from workbench.lineage.manual_patch_validation import (
    ManualPatchValidationError,
    ManualRerunPatch,
    normalize_for_compare,
    validate_manual_patch,
)


def _schema():
    return [
        {
            "key": "covariance",
            "label": "Covariance",
            "kind": "select",
            "editable": True,
            "options": ["clustered", "robust"],
            "value": "clustered",
        },
        {
            "key": "internal_id",
            "label": "Internal",
            "kind": "text",
            "editable": False,
            "value": "locked",
        },
    ]


def _patch(**overrides):
    data = {
        "patch_id": "patch_1",
        "patch_source": "MANUAL_EDIT",
        "source_context_fingerprint": "nocv1:source",
        "editable_schema_version": "schema:v1",
        "target": {
            "owner_run_id": "run_source",
            "op_node_id": "model:ols_1",
            "node_hash": "hash_source",
        },
        "changes": [
            {
                "field_id": "covariance",
                "old_value": "clustered",
                "new_value": "robust",
            }
        ],
    }
    data.update(overrides)
    return ManualRerunPatch(**data)


def test_valid_patch_returns_overrides():
    result = validate_manual_patch(
        patch=_patch(),
        current_values={"covariance": "clustered"},
        editable_schema=_schema(),
        editable_schema_version="schema:v1",
    )
    assert result == {"covariance": "robust"}


def test_columns_patch_accepts_a_reduced_regressor_list():
    schema = _schema() + [
        {
            "key": "x",
            "label": "Regressors (X)",
            "kind": "columns",
            "options": ["x1", "x2"],
            "value": ["x1", "x2"],
        }
    ]
    patch = _patch(
        changes=[
            {"field_id": "x", "old_value": ["x1", "x2"], "new_value": ["x1"]}
        ]
    )
    result = validate_manual_patch(
        patch=patch,
        current_values={"x": ["x1", "x2"]},
        editable_schema=schema,
        editable_schema_version="schema:v1",
    )
    assert result == {"x": ["x1"]}


def test_empty_patch_rejected():
    with pytest.raises(ManualPatchValidationError, match="EMPTY_PATCH"):
        validate_manual_patch(
            patch=_patch(changes=[]),
            current_values={"covariance": "clustered"},
            editable_schema=_schema(),
            editable_schema_version="schema:v1",
        )


def test_duplicate_field_rejected():
    duplicate = [
        {"field_id": "covariance", "old_value": "clustered", "new_value": "robust"},
        {"field_id": "covariance", "old_value": "clustered", "new_value": "robust"},
    ]
    with pytest.raises(ManualPatchValidationError, match="DUPLICATE_FIELD"):
        validate_manual_patch(
            patch=_patch(changes=duplicate),
            current_values={"covariance": "clustered"},
            editable_schema=_schema(),
            editable_schema_version="schema:v1",
        )


def test_noop_after_normalization_rejected():
    with pytest.raises(ManualPatchValidationError, match="NOOP_PATCH"):
        validate_manual_patch(
            patch=_patch(
                changes=[
                    {
                        "field_id": "covariance",
                        "old_value": "clustered",
                        "new_value": "clustered",
                    }
                ],
            ),
            current_values={"covariance": "clustered"},
            editable_schema=_schema(),
            editable_schema_version="schema:v1",
        )


def test_field_value_stale_rejected():
    with pytest.raises(ManualPatchValidationError, match="FIELD_VALUE_STALE"):
        validate_manual_patch(
            patch=_patch(
                changes=[
                    {
                        "field_id": "covariance",
                        "old_value": "clustered",
                        "new_value": "robust",
                    }
                ],
            ),
            current_values={"covariance": "robust"},
            editable_schema=_schema(),
            editable_schema_version="schema:v1",
        )


@pytest.mark.parametrize("entry", ["manual", "draft", "rerun"])
@pytest.mark.parametrize("kind,options,valid,invalid", [
    ("select", [1, 2], 1, True),
    ("select", [{"value": "robust"}], "robust", ["robust"]),
    ("columns", ["income"], ["income"], [["income"]]),
    ("multiselect", [0, 1], [0], [False]),
    ("object", ["quantiles"], {"quantiles": [0.5]}, {"unknown": True}),
    ("json", ["quantiles"], {"quantiles": [0.5]}, {"unknown": True}),
])
def test_equal_control_options_for_edits_drafts_and_reruns(entry, kind, options, valid, invalid):
    from workbench.lineage.op_contract import OperationContract, OpOverrideError, validate_overrides
    from workbench.lineage.pipeline_drafts import DraftValidationFailure, apply_model_params, schema_hash

    key = "model_options" if kind in {"json", "object"} else "field"
    schema = [{"key": key, "kind": kind, "options": options}]
    model = {"editable_schema": schema, "editable_schema_hash": schema_hash(schema)}
    contract = OperationContract("fixture", "schema:v1", schema)

    def submit(value):
        if entry == "rerun":
            return validate_overrides(contract, {key: value})
        if entry == "draft":
            return apply_model_params(model, {key: value})
        patch = _patch(changes=[{"field_id": key, "old_value": None, "new_value": value}])
        return validate_manual_patch(patch=patch, current_values={key: None},
                                     editable_schema=schema, editable_schema_version=contract.schema_id)

    submit(valid)
    with pytest.raises((DraftValidationFailure, ManualPatchValidationError, OpOverrideError)):
        submit(invalid)


def test_object_normalization_sorts_keys():
    assert normalize_for_compare({"b": 2, "a": 1}) == normalize_for_compare(
        {"a": 1, "b": 2}
    )

@pytest.mark.parametrize('kind', ['object', 'json'])
def test_structured_options_are_field_names_not_scalar_choices(kind):
    before = {'quantiles': [0.5], 'bootstrap_reps': 0}
    after = {'quantiles': [0.25], 'bootstrap_reps': 20}
    schema = [{'key': 'model_options', 'kind': kind, 'options': ['quantiles', 'bootstrap_reps']}]
    patch = _patch(changes=[{'field_id': 'model_options', 'old_value': before, 'new_value': after}])
    assert validate_manual_patch(patch=patch, current_values={'model_options': before},
        editable_schema=schema, editable_schema_version='schema:v1') == {'model_options': after}
    for invalid in [{'undeclared': 1}, ['quantiles']]:
        patch = _patch(changes=[{'field_id': 'model_options', 'old_value': before, 'new_value': invalid}])
        with pytest.raises(ManualPatchValidationError):
            validate_manual_patch(patch=patch, current_values={'model_options': before},
                editable_schema=schema, editable_schema_version='schema:v1')
