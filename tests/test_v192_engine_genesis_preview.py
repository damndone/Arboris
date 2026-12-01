from workbench.lineage.pipeline_drafts import PipelineDraftStore, validate_draft_for_execution
from workbench.lineage.upload_store import store_upload_bytes
from workbench.projects import create_project
from workbench.services.draft_materialization import create_genesis_draft


def test_genesis_preview_validates_before_the_default_save(tmp_path):
    root = create_project(tmp_path, "iv-preview").root
    digest = store_upload_bytes(root, b"wage,x,d,z\n12,1,3,0\n19,4,6,1\n", filename="wage.csv")
    arguments = dict(
        upload_sha256=digest,
        filename="wage.csv",
        sheet_names=(),
        columns=("wage", "x", "d", "z"),
        model_params={"model_type": "iv_2sls", "y": "wage", "x": ["x"],
                      "iv_endog": ["d"], "iv_instruments": ["z"], "covariance": "robust"},
    )
    files_before = set(root.rglob("*"))
    preview = create_genesis_draft(root, **arguments, persist=False)
    validation = validate_draft_for_execution(preview.draft)
    assert validation["ok"], validation
    assert validation["validated_draft_hash"] == preview.draft_hash
    assert set(root.rglob("*")) == files_before

    draft_id = preview.draft["draft_id"]
    saved = create_genesis_draft(root, **arguments, draft_id=draft_id)
    assert saved.draft_hash == preview.draft_hash
    assert PipelineDraftStore(root).get(draft_id) == saved
