from dataclasses import asdict, replace
import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from tests.predictive_research.test_negative_control_isolation import FRAME, SPEC, SPLIT, RecordingMean, _run
from workbench.predictive_research import prediction_protocol as protocol
from workbench.predictive_research.contracts import ContractError, SamplingSpecV1


def test_n41_preserve_all_prediction_packets_and_fit_inputs_without_unused_columns(monkeypatch):
    frame = FRAME.assign(unrelated=range(len(FRAME)))
    copy = pd.DataFrame.copy

    def guard(frame, *args, **kwargs):
        assert "unrelated" not in frame.columns, "Project requested features before copying fold inputs"
        return copy(frame, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "copy", guard)
    result, fits = _run(frame)
    payload = json.dumps([asdict(result), fits], sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(payload).hexdigest() == "a62c8adabe99407fdbd31035b05a8ef75c94d58e6414204acf66dff31c7323a2"


def test_n41_positive_finite_frequency_weights_and_exact_fold_order(monkeypatch):
    frame = FRAME.assign(weight=np.arange(len(FRAME)) + .5)
    spec = replace(SPEC, sampling=SamplingSpecV1(frequency_weight="weight"))
    with monkeypatch.context() as patch:
        patch.setattr(pd.Series, "map", lambda *_: pytest.fail("Validate weights without Python callbacks"))
        column, weights = protocol._frequency_weights(frame, spec)
    assert column == "weight"
    pd.testing.assert_series_equal(weights, frame.weight)
    for value in (np.nan, np.inf, -np.inf, -0., -1.):
        with pytest.raises(ContractError, match="finite and strictly positive"):
            protocol._frequency_weights(frame.assign(weight=value), spec)

    reversed_split = replace(SPLIT, assignments=SPLIT.assignments[::-1])
    RecordingMean.fits = []
    protocol.run_oos_prediction(
        frame=frame, target="y", features=("x",), sample_spec=SPEC, split_receipt=reversed_split,
        estimator_factory=RecordingMean, model_id="mean",
    )
    for fold, fit in enumerate(RecordingMean.fits[:-1]):
        assert fit["rows"] == [
            a.row_ref for a in reversed_split.assignments
            if a.partition == "development" and a.cv_fold != fold
        ]


def test_n42_streamed_hash_and_persisted_bytes_match_reference(monkeypatch):
    from workbench import native_io
    from workbench.predictive_research import persistence

    for repeat in (0, 1, 172):
        split = replace(
            SPLIT,
            effective_parameters={"nested": {"assignments": []}, "ratio": -0.0},
            assignments=(replace(SPLIT.assignments[0], row_ref='行"\n'),) + SPLIT.assignments * repeat
            if repeat else (),
        )
        payload = split.to_dict()
        compact = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        pretty = json.dumps(payload, indent=2, ensure_ascii=False).encode()
        with monkeypatch.context() as patch:
            patch.setattr(type(split), "to_dict", lambda self: pytest.fail("Hash assignment batches directly"))
            for native in (True, False):
                if not native:
                    patch.setattr(native_io, "module", lambda: None)
                assert split.content_hash == "sha256:" + hashlib.sha256(compact).hexdigest()
                assert persistence._json_bytes(payload) == pretty
    with pytest.raises(ContractError, match="not JSON serializable"):
        persistence._json_bytes({"invalid": object()})


def test_n42_snapshot_hash_matches_original_metadata_and_array_bytes():
    frame = FRAME.assign(name=["é", "行", None] * 4)
    metadata = json.dumps(
        {"columns": list(map(str, frame.columns)), "dtypes": [str(dtype) for dtype in frame.dtypes]},
        sort_keys=True, separators=(",", ":"),
    ).encode()
    values = pd.util.hash_pandas_object(frame, index=True).to_numpy().tobytes()
    assert protocol.dataset_snapshot_hash(frame) == hashlib.sha256(metadata + values).hexdigest()


def test_n43_keep_original_row_and_group_shuffle_draws_and_create_each_assignment_once(monkeypatch):
    from workbench.predictive_research import split_kernel

    references = tuple("行" + str(index) for index in range(17))
    expected = {
        ("iid", False): (0, 1, 2, 0, 1, 2, 0, 1, 2, 0, 1, 2, -1, -1, -1, -1, -1),
        ("iid", True): (-1, 1, 2, 1, -1, 0, 1, -1, 0, -1, 2, 0, 1, 0, 2, -1, 2),
        ("grouped", False): (0, 1, 2, 0, 1, -1, -1, 0, 1, 2, 0, 1, -1, -1, 0, 1, 2),
        ("grouped", True): (-1, 1, 2, 0, 1, -1, 0, -1, 1, 2, 0, 1, -1, 0, -1, 1, 2),
    }
    assignment = split_kernel.SplitAssignment
    created = []

    def capture(*args, **kwargs):
        item = assignment(*args, **kwargs)
        created.append(item.row_ref)
        return item

    monkeypatch.setattr(split_kernel, "SplitAssignment", capture)
    for (strategy, shuffle), folds in expected.items():
        created.clear()
        split = split_kernel.build_split_plan(
            row_refs=references, strategy=strategy, final_holdout_fraction=.24,
            cv_folds=3, shuffle=shuffle, random_seed=22,
            groups=tuple(f"g{i%7}" for i in range(17)) if strategy == "grouped" else None,
        )
        assert tuple(created) == references
        assert tuple(row.cv_fold if row.cv_fold is not None else -1 for row in split.assignments) == folds
        assert all((row.partition == "final_holdout") == (row.cv_fold is None) for row in split.assignments)


def test_stream_large_fields_without_changing_json_bytes_or_indexing_partial_results(tmp_path, monkeypatch):
    from tests.predictive_research.test_prediction_entrypoint_v186 import make_run_root
    from workbench.predictive_research import persistence

    rows = [{"row_ref": "行\n" + str(i), "fold": i % 3} for i in range(4097)]
    payload = {"schema_version": 1, "payload_schema": "workbench.prediction.split-plan",
               "assignments": rows, "nested": {"k": [1, 2]}, "mapping": {str(i): -0. for i in range(4097)}}
    expected = json.dumps(payload, ensure_ascii=False, indent=2).encode()
    assert b"".join(persistence._json_chunks(payload)) == expected
    run = make_run_root(tmp_path)
    packet = persistence.PredictionPacket("split", ("splits", "folds.json"), "prediction_split_plan",
                                          payload["payload_schema"], payload, [])
    index = run / "artifacts_index.json"
    before = index.read_bytes()
    with persistence.PredictionPersistenceAdmission.admit(run) as admission:
        def broken_stream(_):
            yield b"{"
            raise OSError("interrupted")
        with monkeypatch.context() as patch:
            patch.setattr(persistence, "_json_chunks", broken_stream)
            with pytest.raises(ContractError, match="could not be persisted"):
                admission.write_packets([packet])
        assert not list((run / "splits").iterdir())
        assert index.read_bytes() == before
        admission.write_packets([packet])
    assert (run / "splits/folds.json").read_bytes() == expected
    assert json.loads(index.read_bytes())["artifacts"][0]["sha256"] == hashlib.sha256(expected).hexdigest()


def test_grouped_ridge_uses_exact_fitted_rows_and_binds_the_persisted_split(tmp_path, monkeypatch):
    from tests.predictive_research.test_prediction_entrypoint_v186 import make_run_root
    from workbench.prediction import _make_v186_estimator_factory, run_prediction_model_v186
    from workbench.predictive_research.consumer_projection import (
        project_prediction_evidence, read_prediction_evidence_from_run_root,
    )
    from workbench.predictive_research.persistence import PredictionPersistenceAdmission
    from workbench.predictive_research.schema import PayloadContractError

    pytest.importorskip("sklearn")
    run = make_run_root(tmp_path)
    x = np.arange(40)
    frame = pd.DataFrame({"group": x % 10, "x": x, "unused": "omit", "z": np.cos(x), "y": 2*x - np.sin(x)})
    read = PredictionPersistenceAdmission._read_json
    reads = []

    def observe(self, parts):
        reads.append(parts)
        return read(self, parts)

    monkeypatch.setattr(PredictionPersistenceAdmission, "_read_json", observe)
    result = run_prediction_model_v186(
        frame, run, y="y", x=["z", "x"], model_type="prediction_ridge", model_id="ridge",
        data_structure="grouped", group_column="group", final_holdout_fraction=.2, cv_folds=3,
        shuffle=True, random_seed=19,
    )
    assert reads == [("artifacts_index.json",)]
    split = result["split_plan"]
    assert read_prediction_evidence_from_run_root(run, consumer="agent")["split_plan_hash"] == split["content_hash"]
    train = [int(a["row_ref"]) for a in split["assignments"] if a["partition"] == "development"]
    test = [int(a["row_ref"]) for a in split["assignments"] if a["partition"] == "final_holdout"]
    assert set(frame.group.iloc[train]).isdisjoint(frame.group.iloc[test])
    model = _make_v186_estimator_factory("prediction_ridge", 19)()
    model.fit(frame.iloc[train][["z", "x"]], frame.y.iloc[train])
    expected = model.predict(frame.iloc[test][["z", "x"]])
    actual = np.asarray([result["prediction_packet"]["row_predictions"][str(i)] for i in test])
    assert actual.tobytes() == expected.tobytes()
    assert type(frame.index) is pd.RangeIndex
    packets = [result[k] for k in ("sample_spec", "split_plan", "prediction_packet", "evaluation_packet", "control_packet")]
    for invalid in (None, "different"):
        packets[0]["split_plan_ref"] = invalid
        with pytest.raises(PayloadContractError, match="sample refers"):
            project_prediction_evidence(packets, consumer="agent")
    packets[0]["split_plan_ref"] = split["content_hash"]
    split["assignments"][0]["cv_fold"] = 999
    with pytest.raises(PayloadContractError, match="assignments disagree"):
        project_prediction_evidence(packets, consumer="report")
