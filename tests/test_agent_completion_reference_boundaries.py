"""Generic recorded-shape binding/claim regressions, with no provider or task truth."""
import asyncio
import copy
import json
from pathlib import Path

import pytest

from workbench.artifacts import initialize_artifact_index,register_artifact
from workbench.agent import completion
from workbench.agent.context_tools_support.coefficients import _public_requested_model_coefficients


def artifact(project,run,name,kind,payload,inputs=()):
    root=project/'runs'/run;root.mkdir(parents=True,exist_ok=True)
    if not (root/'artifacts_index.json').exists():initialize_artifact_index(root)
    path=root/(name+'.json');path.write_text(json.dumps(payload))
    record=register_artifact(root,name,path,kind,'test',list(inputs))
    return {'run_id':run,'artifact_id':name},record.sha256


def products(tmp_path):
    source,sha=artifact(tmp_path,'sample','cleaned_dataset','processed_data',{'rows':'synthetic'})
    model={'model_id':'fit_1','model_type':'ols','nobs':80,
           'coefficients':{'x':{'estimate':2.,'std_error':.2,'p_value':.01}},
           'point_estimation_fingerprint':'a'*64,'analysis_sample_fingerprint':'b'*64}
    ref,_=artifact(tmp_path,'sample','fit_1','model_result',model,['cleaned_dataset'])
    contract={'scope':'question','playbooks':[],'source':{**source,'sha256':sha}}
    return contract,ref,model


def test_coefficients_publish_registered_completion_reference_separate_from_numeric_alias(tmp_path):
    contract,ref,model=products(tmp_path)
    public=_public_requested_model_coefficients(run_id='sample',run_root=tmp_path/'runs/sample',result=model,requested_terms=('x',))
    receipt=public['evidence_ref']
    assert receipt['result_ref']=='model_results:fit_1'
    assert receipt['artifact_id']=='fit_1' and receipt['completion_ref']==ref
    assert len(receipt['registered_sha256'])==64 and receipt['binding_status']=='registered'
    assert completion.evaluate(tmp_path,contract,{'results':[receipt['completion_ref']]})['status']=='requirements_met'


def test_unregistered_projection_has_no_receipt_and_changed_bytes_fail_the_gate(tmp_path):
    contract,ref,model=products(tmp_path)
    changed=copy.deepcopy(model);changed['model_id']='unregistered_model'
    public=_public_requested_model_coefficients(run_id='sample',run_root=tmp_path/'runs/sample',result=changed,requested_terms=('x',))
    assert public['evidence_ref'].get('completion_ref') is None
    assert public['evidence_ref'].get('artifact_id') is None
    (tmp_path/'runs/sample/fit_1.json').write_text('{}')
    public=_public_requested_model_coefficients(run_id='sample',run_root=tmp_path/'runs/sample',result=model,requested_terms=('x',))
    assert public['evidence_ref']['binding_status']=='registered'
    assert completion.evaluate(tmp_path,contract,{'results':[ref]})['status']=='partial'
    with pytest.raises(completion.CompletionEvidenceError):
        completion.validate_completion_evidence(tmp_path,contract,{'results':[ref]})


def test_plan_evidence_boundary_rejects_alias_with_explicit_verified_replacement(tmp_path):
    contract,ref,_=products(tmp_path)
    bad={'results':[{'run_id':'sample','artifact_id':'model_results:fit_1'}]}
    before=copy.deepcopy(bad)
    with pytest.raises(completion.CompletionEvidenceError) as caught:
        completion.validate_completion_evidence(tmp_path,contract,bad)
    assert caught.value.code=='COMPLETION_EVIDENCE_UNRESOLVED'
    assert caught.value.corrections[0]['replacement_ref']==ref
    assert bad==before
    assert completion.evaluate(tmp_path,contract,bad)['status']=='partial'
    assert completion.validate_completion_evidence(tmp_path,contract,{'results':[ref]})=={'results':[ref]}


def test_question_partial_reports_actionable_binding_repair_without_accepting_alias(tmp_path):
    contract,ref,_=products(tmp_path)
    bad={'results':[{'run_id':'sample','artifact_id':'model_results:fit_1'}]}
    checked=completion.evaluate(tmp_path,contract,bad,options=True)
    assert checked['status']=='partial' and checked['missing']==['question:computed_source_bound_result']
    assert checked['repair_steps'][0]['replacement_ref']==ref
    view=completion.verification_view(checked)
    assert view['status']=='unverified' and view['unverified']==['This answer is not yet tied to a result computed from this dataset.']
    assert 'update_plan' not in json.dumps(view)
    assert checked['scientific_validity']=='not_certified'


@pytest.mark.parametrize('variant',['unregistered','foreign','duplicate'])
def test_unknown_foreign_or_ambiguous_refs_never_receive_a_replacement_or_pass(tmp_path,variant):
    contract,ref,model=products(tmp_path)
    if variant=='unregistered':
        given={'run_id':'sample','artifact_id':'invented'}
    elif variant=='foreign':
        artifact(tmp_path,'other','cleaned_dataset','processed_data',{'rows':'other'})
        given,_=artifact(tmp_path,'other','fit_1','model_result',model,['cleaned_dataset'])
    else:
        index=tmp_path/'runs/sample/artifacts_index.json';data=json.loads(index.read_text())
        data['artifacts'].append(next(row.copy() for row in data['artifacts'] if row['artifact_id']=='fit_1'))
        index.write_text(json.dumps(data));given={'run_id':'sample','artifact_id':'model_results:fit_1'}
    with pytest.raises(completion.CompletionEvidenceError) as caught:
        completion.validate_completion_evidence(tmp_path,contract,{'results':[given]})
    assert not caught.value.corrections
    assert completion.evaluate(tmp_path,contract,{'results':[given]})['status']=='partial'


@pytest.mark.parametrize('variant',['moved','twice','foreign'])
def test_a_result_cited_with_another_run_gets_its_one_registered_run_as_a_suggestion(tmp_path,variant):
    """Only one other run registering the id, source-bound and computed, becomes a replacement; nothing is rewritten."""
    contract,ref,model=products(tmp_path)
    artifact(tmp_path,'fitted','other_result','model_result',model,['cleaned_dataset'])
    if variant=='twice':
        artifact(tmp_path,'again','fit_1','model_result',model,['cleaned_dataset'])
    if variant=='foreign':
        other,other_sha=artifact(tmp_path,'elsewhere','cleaned_dataset','processed_data',{'rows':'other'})
        contract['source']={**other,'sha256':other_sha}
    given={'results':[{'run_id':'fitted','artifact_id':'fit_1'}]};before=copy.deepcopy(given)
    with pytest.raises(completion.CompletionEvidenceError) as caught:
        completion.validate_completion_evidence(tmp_path,contract,given)
    assert given==before and 'result_ref aliases' not in str(caught.value)
    if variant=='moved':
        assert caught.value.corrections==[{'field':'results[0]','rejected_ref':before['results'][0],'replacement_ref':ref}]
        assert 'replacement_ref' in str(caught.value)
    else:
        assert not caught.value.corrections and 'completion_refs' in str(caught.value)


def test_partial_check_lists_the_gap_in_plain_language_beside_the_reply():
    check={'status':'partial','missing':['question:computed_source_bound_result'],
           'verified_artifacts':[{'run_id':'sample','artifact_id':'cleaned_dataset','sha256':'a'*64}],
           'next_step':'Call update_plan with the registered result artifact; retain earlier computed results.'}
    view=completion.verification_view(check)
    assert view['unverified']==['This answer is not yet tied to a result computed from this dataset.']
    assert 'update_plan' not in json.dumps(view) and 'cleaned_dataset' not in json.dumps(view)


def test_completed_step_or_explicit_partial_scope_is_not_a_global_completion_claim():
    for content in ('分组描述步骤已完成；回答仍待核验。','该问题尚未完成。','Question is not complete.'):
        assert not completion.claims_completion(content)


def test_actual_update_plan_rejects_wrong_alias_without_saving_and_accepts_corrected_ref(tmp_path, monkeypatch):
    from tests.test_read_only_analysis import _Fixture
    fixture=_Fixture(tmp_path)
    root=fixture.project_root;run=fixture.run_id
    model={'model_id':'fit_1','model_type':'ols','nobs':80,'coefficients':{'x':{'estimate':2.,'std_error':.2}}}
    ref,_=artifact(root,run,'fit_1','model_result',model,[fixture.artifact_id])
    source=completion.source_receipt(root,{'run_id':run,'artifact_id':fixture.artifact_id})
    registry=fixture.orchestrator.tool_registry('chain-a')
    args={'question':'Explain the existing estimate','criteria':['Use recorded evidence'],
          'steps':[{'step_id':'interpret','title':'Interpret','operation_ids':['model.rerun']}],
          'completion':{'scope':'question','playbooks':[],'source':source},
          'completion_evidence':{'results':[{'run_id':run,'artifact_id':'model_results:fit_1'}]}}
    def update():return asyncio.run(registry.execute({'tool_call_id':'plan','tool_id':'update_plan','arguments':args},session_id='chain-session'))
    from workbench.services.server_run_artifacts import RegisteredRunArtifacts
    original = RegisteredRunArtifacts.verified
    reads = []

    def count(index, key, **kwargs):
        reads.append(key)
        return original(index, key, **kwargs)

    monkeypatch.setattr(RegisteredRunArtifacts, "verified", count)
    bad=update()
    assert reads.count(fixture.artifact_id) == 1, "Reuse verified source bytes in a single plan edit"
    assert bad.ok and bad.output['saved'] is False
    assert bad.output['error_code']=='COMPLETION_EVIDENCE_UNRESOLVED'
    assert bad.output['evidence_corrections'][0]['replacement_ref']==ref
    assert fixture.orchestrator.plan_store.current('chain-session') is None
    args['completion_evidence']={'results':[ref]}
    good=update()
    assert good.ok and good.output['saved'] is True
    assert fixture.orchestrator.plan_store.current('chain-session').completion_evidence=={'results':[ref]}


@pytest.mark.parametrize('content',['问题已完成一半，仍待核验。','The focused question completely lacks a verified result.',
                                    'Question requirements satisfied only partially.'])
def test_explicitly_partial_progress_is_not_a_completion_claim(content):
    assert not completion.claims_completion(content)


def test_registry_identity_does_not_claim_to_verify_projected_numbers(tmp_path):
    artifact(tmp_path,'sample','cleaned_dataset','processed_data',{'rows':'synthetic'})
    model={'model_id':'fit_1','model_type':'ols','nobs':80,
           'coefficients':{'x':{'estimate':1.0,'std_error':.2}}}
    artifact(tmp_path,'sample','fit_1','model_result',model,['cleaned_dataset'])
    changed=copy.deepcopy(model);changed['coefficients']['x']['estimate']=True
    public=_public_requested_model_coefficients(run_id='sample',run_root=tmp_path/'runs/sample',result=changed,requested_terms=('x',))
    assert public['evidence_ref']['binding_status']=='registered'
    assert 'artifact_sha256' not in public['evidence_ref']


def test_real_coefficient_context_consumer_emits_canonical_completion_binding(tmp_path):
    from workbench.agent.context_tools import NodeOperationContextProvider,InspectProjectModelCoefficientsRequest
    source,_=artifact(tmp_path,'sample','cleaned_dataset','processed_data',{'rows':'synthetic'})
    root=tmp_path/'runs/sample'
    model={'model_id':'fit_1','model_type':'ols','nobs':80,'coefficients':{'x':{'estimate':2.,'std_error':.2}}}
    path=root/'model_results/fit_1.json';path.parent.mkdir();path.write_text(json.dumps(model))
    register_artifact(root,'fit_1',path,'model_result','test',['cleaned_dataset'])
    output=NodeOperationContextProvider(tmp_path).inspect_project_model_coefficients(
        InspectProjectModelCoefficientsRequest(run_ids=('sample',),terms=('x',)))
    [projected]=output['models']
    assert projected['evidence_ref']['completion_ref']=={'run_id':'sample','artifact_id':'fit_1'}
    assert projected['evidence_ref']['result_ref']=='model_results:fit_1'


def test_distinct_registered_owners_with_same_model_id_remain_ambiguous(tmp_path):
    contract,ref,model=products(tmp_path)
    artifact(tmp_path,'sample','second_owner','model_result',model,['cleaned_dataset'])
    public=_public_requested_model_coefficients(run_id='sample',run_root=tmp_path/'runs/sample',result=model,requested_terms=('x',))
    assert public['evidence_ref'].get('completion_ref') is None
    with pytest.raises(completion.CompletionEvidenceError) as caught:
        completion.validate_completion_evidence(tmp_path,contract,{'results':[{'run_id':'sample','artifact_id':'model_results:fit_1'}]})
    assert not caught.value.corrections


def test_canonical_model_reference_does_not_relax_full_analysis_or_scientific_gate(tmp_path):
    contract,ref,_=products(tmp_path)
    question=completion.evaluate(tmp_path,contract,{'results':[ref]})
    assert question['status']=='requirements_met' and question['scientific_validity']=='not_certified'
    full=completion.evaluate(tmp_path,{**contract,'scope':'analysis','playbooks':['ols']},{'models':[ref]})
    assert full['status']=='partial'
    assert any('diagnostics:' in item for item in full['missing'])
    assert any('sensitivity:' in item for item in full['missing'])
    assert 'report:registered_nonempty' in full['missing']


def test_context_reference_is_registered_identity_without_rereading_model_bytes(tmp_path,monkeypatch):
    from workbench.agent.context_compiler import registered_model_completion_ref
    from workbench.services import model_evidence
    from workbench.services.results_service import ModelEvidence
    from workbench.services.server_run_artifacts import RegisteredRunArtifacts

    assert registered_model_completion_ref is model_evidence.registered_model_completion_ref
    _,ref,model=products(tmp_path)
    read=Path.read_bytes
    def observed(path):
        if path.name=='fit_1.json':raise AssertionError('context binding must reuse loaded projection, not reread model')
        return read(path)
    monkeypatch.setattr(Path,'read_bytes',observed)
    receipt=registered_model_completion_ref(tmp_path/'runs/sample',model)
    assert receipt['artifact_id']==ref['artifact_id']
    assert receipt['binding_status']=='registered'

    def reject_reread(*args):
        pytest.fail("Reuse the loaded registration without reopening the model index")

    monkeypatch.setattr(RegisteredRunArtifacts, "model_registration", reject_reread)
    root = tmp_path / "runs/sample"
    loaded = ModelEvidence(model, root, receipt["registered_sha256"])
    assert model_evidence.model_evidence_ref(root, loaded, run_id="sample")["completion_ref"] == ref
    assert registered_model_completion_ref(tmp_path / "runs/other", loaded) is None


@pytest.mark.parametrize('content',['本问题的全部要求已满足一半，其余仍待核验。',
                                    'Question requirements satisfied in part; results still await verification.'])
def test_requirement_progress_does_not_lose_honest_partial_context(content):
    assert not completion.claims_completion(content)


def test_alias_repair_verifies_only_exact_registered_candidate_not_unrelated_models(tmp_path,monkeypatch):
    contract,ref,model=products(tmp_path)
    unrelated=copy.deepcopy(model);unrelated['model_id']='unrelated'
    artifact(tmp_path,'sample','unrelated','model_result',unrelated,['cleaned_dataset'])
    load=completion._Products.load
    seen=[]
    def bounded(products,requested):
        if isinstance(requested,dict):
            seen.append(requested.get('artifact_id'))
            assert requested.get('artifact_id')!='unrelated','alias repair loaded an unrelated model'
        return load(products,requested)
    monkeypatch.setattr(completion._Products,'load',bounded)
    with pytest.raises(completion.CompletionEvidenceError) as caught:
        completion.validate_completion_evidence(tmp_path,contract,{'results':[{'run_id':'sample','artifact_id':'model_results:fit_1'}]})
    assert caught.value.corrections[0]['replacement_ref']==ref
    assert 'fit_1' in seen and 'unrelated' not in seen


def test_recorded_shape_judgment_completion_line_cannot_survive_partial_binding_gate(tmp_path):
    contract,ref,_=products(tmp_path)
    checked=completion.evaluate(tmp_path,contract,{'results':[{'run_id':'sample','artifact_id':'model_results:fit_1'}]},options=True)
    draft=('Existing estimate: 2.0; source sample/fit_1.\n'
           '✅ 判断标准全部满足：HC1、点估计/CI/p/R²均已给出。\n'
           'Keep the computed result and correct its registered binding before rechecking.')
    assert completion.claims_completion(draft) and checked['status']=='partial'
    assert completion.verification_view(checked)['status']=='unverified'
    for partial in ('当前仅一个诊断子步骤的判断标准全部满足，其余仍待核验。',
                    '判断标准尚未全部满足，结果仍待核验。'):
        assert not completion.claims_completion(partial)


@pytest.mark.parametrize('slot',['diagnostics','sensitivity','report'])
def test_partial_delivery_refs_do_not_block_saving_verified_primary(tmp_path,slot):
    contract,ref,_=products(tmp_path)
    contract={**contract,'scope':'analysis','playbooks':['ols']}
    pending={'run_id':'sample','artifact_id':'anticipated_delivery'}
    evidence={'models':[ref],slot:pending if slot=='report' else [pending]}
    assert completion.validate_completion_evidence(tmp_path,contract,evidence)==evidence
    # Saving a partial plan does not certify an anticipated report or companion.
    checked=completion.evaluate(tmp_path,contract,evidence)
    assert checked['status']=='partial' and 'report:registered_nonempty' in checked['missing']
    evidence[slot]={'run_id':'sample','artifact_id':'model_results:fit_1'} if slot=='report' else [
        {'run_id':'sample','artifact_id':'model_results:fit_1'}]
    with pytest.raises(completion.CompletionEvidenceError) as caught:
        completion.validate_completion_evidence(tmp_path,contract,evidence)
    assert not caught.value.corrections  # A model is not a report/diagnostic replacement.


@pytest.mark.parametrize("substitution", ["symlink", "linked_run", "duplicate_keys", "bad_digest", "traversal"])
def test_complete_evidence_uses_the_registered_owner_and_unambiguous_bytes(tmp_path, substitution):
    import hashlib

    from workbench.agent.context_compiler import read_completion_artifact

    _, ref, _ = products(tmp_path)
    run = tmp_path / "runs" / "sample"
    path = run / "fit_1.json"
    index = run / "artifacts_index.json"
    data = json.loads(index.read_bytes())
    entry, = [row for row in data["artifacts"] if row["artifact_id"] == "fit_1"]
    if substitution == "symlink":
        alternate = path.rename(run / "elsewhere.json")
        path.symlink_to(alternate)
    elif substitution == "linked_run":
        alias = run.with_name("alias")
        alias.symlink_to(run, target_is_directory=True)
        run = alias
        ref = dict(ref, run_id="alias")
    elif substitution == "duplicate_keys":
        raw = b'{"estimate":1,"estimate":2}'
        path.write_bytes(raw)
        entry["sha256"] = hashlib.sha256(raw).hexdigest()
    elif substitution == "traversal":
        (run / "inner").mkdir()
        entry["path"] = "inner/../fit_1.json"
    else:
        entry["sha256"] = "0" * 64
    index.write_text(json.dumps(data))
    assert read_completion_artifact(run, "fit_1") is None, "Pin the registered path and verify bytes before decoding"
    assert completion._Products(tmp_path).load(ref) is None, "Do not resolve a run alias into another run's evidence"


def test_review_reuses_only_one_unchanged_artifact_index(tmp_path, monkeypatch):
    from workbench.services import pinned_run_directory as pinned

    contract, ref, _ = products(tmp_path)
    run = tmp_path / "runs" / "sample"
    other, _ = artifact(tmp_path, "sample", "next", "diagnostic", {"model_id": "fit_1"})
    observed = []
    read = pinned.PinnedRunDirectory._read_regular_snapshot

    def record(self, parts, limit):
        observed.append(tuple(parts))
        return read(self, parts, limit)

    monkeypatch.setattr(pinned.PinnedRunDirectory, "_read_regular_snapshot", record)
    review = completion._Products(tmp_path)
    assert review.load(ref) and review.load(contract["source"])
    assert observed.count(("artifacts_index.json",)) == 1, "Share the verified index throughout one review"
    (run / "fit_1.json").write_text("{}")
    assert review.load(ref) is None, "Stop using a cached product when its registered file changes"
    checked = completion._result([], review)
    assert checked["status"] == "partial" and "source:changed_or_unavailable" in checked["missing"]
    assert [item["artifact_id"] for item in checked["verified_artifacts"]] == [contract["source"]["artifact_id"]], (
        "Remove stale digests from the verification manifest as well as the product lookup"
    )
    index = run / "artifacts_index.json"
    data = json.loads(index.read_bytes())
    data["artifacts"].append(next(a for a in data["artifacts"] if a["artifact_id"] == "next"))
    index.write_text(json.dumps(data))
    assert review.load(other) is None, "Refresh the owning index when its file generation changes"
    assert observed.count(("artifacts_index.json",)) == 2
    assert not completion._result([], review)["verified_artifacts"], "Invalidate affected results on index replacement"


@pytest.mark.parametrize("directory", ["runs", "sample", "results"])
def test_replacing_a_directory_with_a_symlink_to_the_same_files_invalidates_verified_content(tmp_path, directory):
    _, ref, _ = products(tmp_path)
    run = tmp_path / "runs/sample"
    if directory == "results":
        (run / directory).mkdir()
        index = run / "artifacts_index.json"
        records = json.loads(index.read_bytes())
        fit = next(row for row in records["artifacts"] if row["artifact_id"] == ref["artifact_id"])
        (run / fit["path"]).rename(run / directory / fit["path"])
        fit["path"] = directory + "/" + fit["path"]
        index.write_text(json.dumps(records))
    review = completion._Products(tmp_path)
    assert review.load(ref)
    root = {"runs": run.parent, "sample": run, "results": run / directory}[directory]
    moved = root.rename(root.with_name("moved"))
    root.symlink_to(moved, target_is_directory=True)
    assert review.load(ref) is None, "Keep directory admission when reusing the same verified bytes"
    assert not completion._result([], review)["verified_artifacts"]


@pytest.mark.parametrize("change", [None, "duplicate", "new_run", "index", "over_limit"])
def test_search_all_incorrect_run_references_once_and_recheck_uniqueness(tmp_path, monkeypatch, change):
    from workbench.services import pinned_run_directory as pinned

    contract, ref, model = products(tmp_path)
    artifact(tmp_path, "other", "unrelated", "model_result", model, ["cleaned_dataset"])
    runs = tmp_path / "runs"
    if change == "duplicate":
        index = runs / "other/artifacts_index.json"
        value = json.loads(index.read_bytes())
        item = {**value["artifacts"][0], "artifact_id": "fit_1"}
        value["artifacts"].extend([item, item])
        index.write_text(json.dumps(value))
    elif change == "over_limit":
        for i in range(63):
            (runs / f"extra{i}").mkdir()
    reads = []
    original = pinned.PinnedRunDirectory._read_regular_snapshot
    loaded = completion._Products.load
    mutated = False

    def record(self, parts, limit):
        if tuple(parts) == ("artifacts_index.json",):
            reads.append(self)
        return original(self, parts, limit)

    def verify(review, candidate, **kwargs):
        nonlocal mutated
        value = loaded(review, candidate, **kwargs)
        if not mutated and candidate == ref and change in {"index", "new_run"}:
            mutated = True
            artifact(tmp_path, "another" if change == "new_run" else "other",
                     "fit_1", "model_result", model, ["cleaned_dataset"])
        return value

    monkeypatch.setattr(pinned.PinnedRunDirectory, "_read_regular_snapshot", record)
    monkeypatch.setattr(completion._Products, "load", verify)
    given = {"results": [{"run_id": "other", "artifact_id": key} for key in ["fit_1", "bad", "absent"]]}
    with pytest.raises(completion.CompletionEvidenceError) as error:
        completion.validate_completion_evidence(tmp_path, contract, given)
    if change:
        assert not error.value.corrections, "Suppress fixes if ownership is ambiguous or the project changed"
        if change in {"index", "new_run"}:
            assert mutated, "Exercise a change between discovery and verification"
    else:
        assert [r["replacement_ref"] for r in error.value.corrections] == [ref]
        assert len(reads) == 2, "Read each of two index generations once for all unmatched references"


def test_wrong_model_aliases_use_the_registered_run_only_once(tmp_path, monkeypatch):
    from workbench.services.pinned_run_directory import PinnedRunDirectory

    contract, ref, _ = products(tmp_path)
    (tmp_path / "runs/redirect").symlink_to(tmp_path / "runs/sample", target_is_directory=True)
    indices = []
    read = PinnedRunDirectory._read_regular_snapshot

    def counted(owner, parts, limit):
        if tuple(parts) == ("artifacts_index.json",):
            indices.append(owner)
        return read(owner, parts, limit)

    monkeypatch.setattr(PinnedRunDirectory, "_read_regular_snapshot", counted)
    wrong = [{"run_id": run, "artifact_id": "model_results:" + name}
             for run, name in (("sample", "fit_1"), ("sample", "absent"), ("redirect", "fit_1"))]
    with pytest.raises(completion.CompletionEvidenceError) as error:
        completion.validate_completion_evidence(tmp_path, contract, {"models": wrong})
    assert [r["replacement_ref"] for r in error.value.corrections] == [ref], "Never follow a run alias"
    assert len(indices) == 1, "Resolve model names against the same index used to validate the source"


def test_a_plan_review_does_not_reuse_replaced_source_bytes(tmp_path):
    contract, ref, _ = products(tmp_path)
    review = completion.CompletionReview(tmp_path)
    assert review.source_receipt(contract["source"]) == contract["source"]
    path = tmp_path / "runs/sample/cleaned_dataset.json"
    swapped = path.with_suffix(".replacement")
    swapped.write_bytes(path.read_bytes())
    swapped.replace(path)
    with pytest.raises(completion.CompletionEvidenceError, match="verified completion source"):
        review.validate_evidence(contract, {"models": [ref]})


def test_last_model_cannot_hide_an_earlier_source_replacement(tmp_path, monkeypatch):
    contract, ref, _ = products(tmp_path)
    review = completion.CompletionReview(tmp_path)
    model = review.model

    def replace_file(candidate, value):
        result = model(candidate, value)
        (tmp_path / "runs/sample/cleaned_dataset.json").write_text("{}")
        return result

    monkeypatch.setattr(review, "model", replace_file)
    with pytest.raises(completion.CompletionEvidenceError, match="changed"):
        review.validate_evidence(contract, {"models": [ref]})
    assert "source:changed_or_unavailable" in completion._result([], review)["missing"]
