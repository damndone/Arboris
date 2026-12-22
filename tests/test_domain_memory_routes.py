from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import project_get, project_request
from workbench.domain_memory.local_runtime import bootstrap_local_domain_memory_runtime
from workbench.domain_memory.scope import MemoryScope
from workbench.http.memory_routes import router


def _seed_active_memory(runtime) -> str:
    from workbench.domain_memory.contracts import (
        ApplicabilityPredicate,
        DomainMemoryApprovalRecord,
        DomainMemoryContentRevision,
        DomainMemoryValidityRecord,
        SourceSummaryRef,
    )
    from workbench.domain_memory.redaction import build_redacted_summary_snapshot
    from workbench.domain_memory.source_access import SourceAccessBinding, SourceAccessValidityRecord

    scope = runtime.scope_resolver.global_scope
    snapshot = build_redacted_summary_snapshot(
        summary_text="A bounded reviewed summary.",
        source_ref="source-1",
        source_kind="trace_summary",
        redaction_subject="subject-1",
    )
    binding = SourceAccessBinding(
        binding_ref="binding-1",
        scope=scope,
        summary_snapshot_ref=snapshot.summary_snapshot_ref,
        summary_snapshot_hash=snapshot.summary_snapshot_hash,
        summary_schema_version=snapshot.summary_schema_version,
        redaction_assessment_ref=snapshot.redaction_assessment_ref,
        redaction_subject_hash=snapshot.redaction_subject_hash,
        source_kind=snapshot.source_kind,
        source_ref=snapshot.source_ref,
        source_namespace_id=scope.namespace_id,
        source_profile_id=scope.profile_id,
        source_owner_id=scope.owner_id,
        source_organization_id=scope.organization_id,
        grant_ref="grant-1",
        source_tombstone_ref=None,
    )
    store = runtime.service.store
    store.append_binding(binding)
    store.append_source_validity(SourceAccessValidityRecord(
        binding_ref=binding.binding_ref,
        validity_revision=1,
        control_sequence=1,
        state="valid",
        effective_at="2026-08-01T00:00:00Z",
        reason="approved",
        authority="local-user",
        evidence_refs=("review-1",),
    ))
    content = DomainMemoryContentRevision(
        memory_id="memory-delete-me",
        revision=1,
        scope=scope,
        domain_tags=("domain-a",),
        memory_kind="workflow_lesson",
        applicability_predicates=(ApplicabilityPredicate("analysis_family", "equals", "ols"),),
        compact_lesson="Inspect the registered assumption before fitting.",
        recommended_effect_kind="assumption_check_hint",
        recommended_target_refs=("check-1",),
        source_summary_refs=(SourceSummaryRef("project-1", snapshot.summary_snapshot_ref, snapshot.summary_snapshot_hash, snapshot.summary_schema_version, binding.binding_ref),),
        evidence_status="observed_repeatedly",
        review_after="2030-01-01T00:00:00Z",
        supersedes_revision=None,
        conflicts_with=(),
        created_by="local-user",
    )
    store.append_content(content)
    approval = DomainMemoryApprovalRecord(
        approval_ref="approval-delete-me",
        memory_id=content.memory_id,
        content_revision=content.revision,
        content_hash=content.content_hash,
        scope=scope,
        approver_id="local-user",
        approved_at="2026-08-01T00:00:00Z",
        expected_current_approval_ref=None,
        supersedes_approval_ref=None,
        grant_control_sequence=1,
    )
    store.append_approval(approval)
    store.append_validity(DomainMemoryValidityRecord(
        approval_ref=approval.approval_ref,
        memory_id=content.memory_id,
        content_revision=content.revision,
        validity_revision=1,
        control_sequence=1,
        state="active",
        effective_at="2026-08-01T00:00:00Z",
        reason="approved",
        authority="local-user",
        evidence_refs=("review-1",),
    ))
    return content.memory_id


SCOPE = MemoryScope("ns-a", "profile-a", "user-a", "org-a", "private", "user")


def _client(tmp_path: Path) -> TestClient:
    project = tmp_path / "project"
    project.mkdir()
    app = FastAPI()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.include_router(router)
    return TestClient(app)


def test_router_is_explicitly_unmounted_from_product_app_and_has_no_run_route() -> None:
    paths = {route.path for route in router.routes}
    assert "/domain-memory/retrieve" in paths
    assert "/domain-memory/candidates" in paths
    assert all("run" not in path for path in paths)


def test_retrieve_route_defaults_to_not_used(tmp_path: Path) -> None:
    project = tmp_path / "project"
    response = _client(tmp_path).post(
        "/domain-memory/retrieve",
        params={"project_root": str(project)},
        json={"facts": {}},
    )
    assert response.status_code == 200
    assert response.json()["reason"] == "DOMAIN_MEMORY_DISABLED"


def test_route_rejects_unknown_fields(tmp_path: Path) -> None:
    project = tmp_path / "project"
    response = _client(tmp_path).post(
        "/domain-memory/retrieve",
        params={"project_root": str(project)},
        json={"execute": True},
    )
    assert response.status_code == 422


def test_retrieve_uses_persisted_project_opt_in_not_a_request_body_switch(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.include_router(router)
    client = TestClient(app)

    confirmation = client.post(
        "/domain-memory/settings/confirmations",
        params={"project_root": str(project)},
        json={"action": "enable_project_library", "expected_revision": 0, "target_refs": []},
    )
    enabled = project_request(client.put, "/domain-memory/settings/project", project, {
        "setting": "library_enabled",
        "enabled": True,
        "expected_revision": 0,
        "confirmation_receipt": confirmation.json()["receipt"],
    })
    assert enabled.status_code == 200

    response = client.post(
        "/domain-memory/retrieve",
        params={"project_root": str(project)},
        json={"facts": {}, "preferences": {"cross_project_domain_memory_use": False}},
    )
    assert response.status_code == 422

    response = project_request(client.post, "/domain-memory/retrieve", project, {"facts": {}})
    assert response.status_code == 200
    assert response.json()["reason"] == "no_eligible_memory"


def test_local_settings_are_server_scoped_and_require_a_one_time_confirmation(tmp_path: Path) -> None:
    project = tmp_path / "current-project"
    project.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.state.domain_memory_review_service = runtime.review_service
    app.include_router(router)
    client = TestClient(app)

    initial = project_get(client, "/domain-memory/settings", project)
    assert initial.status_code == 200
    assert initial.json()["global"]["library_enabled"] is False
    assert initial.json()["project"]["library_enabled"] is False
    assert initial.json()["project"]["inherit_global"] is False
    assert initial.json()["project"]["candidate_generation_enabled"] is False

    issued = client.post(
        "/domain-memory/settings/confirmations",
        params={"project_root": str(project)},
        json={"action": "enable_global_library", "expected_revision": 0, "target_refs": []},
    )
    assert issued.status_code == 200
    receipt = issued.json()["receipt"]

    enabled = client.put(
        "/domain-memory/settings/global",
        params={"project_root": str(project)},
        json={"library_enabled": True, "expected_revision": 0, "confirmation_receipt": receipt},
    )
    assert enabled.status_code == 200
    assert enabled.json()["global"]["library_enabled"] is True

    replay = client.put(
        "/domain-memory/settings/global",
        params={"project_root": str(project)},
        json={"library_enabled": True, "expected_revision": 0, "confirmation_receipt": receipt},
    )
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "DOMAIN_MEMORY_CONFIRMATION_INVALID"


def test_project_settings_cannot_be_written_with_a_confirmation_for_another_project(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.include_router(router)
    client = TestClient(app)

    issued = client.post(
        "/domain-memory/settings/confirmations",
        params={"project_root": str(first)},
        json={"action": "enable_project_library", "expected_revision": 0, "target_refs": []},
    )
    assert issued.status_code == 200

    response = project_request(client.put, "/domain-memory/settings/project", second, {
        "setting": "library_enabled",
        "enabled": True,
        "expected_revision": 0,
        "confirmation_receipt": issued.json()["receipt"],
    })

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "DOMAIN_MEMORY_CONFIRMATION_INVALID"


def test_enabled_project_library_fails_closed_when_its_store_is_corrupt(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.include_router(router)
    client = TestClient(app)

    confirmation = client.post(
        "/domain-memory/settings/confirmations",
        params={"project_root": str(project)},
        json={"action": "enable_project_library", "expected_revision": 0, "target_refs": []},
    )
    enabled = project_request(client.put, "/domain-memory/settings/project", project, {
        "setting": "library_enabled",
        "enabled": True,
        "expected_revision": 0,
        "confirmation_receipt": confirmation.json()["receipt"],
    })
    assert enabled.status_code == 200
    runtime.service_for_project(project).store.journal_path.write_text("not valid json\n", encoding="utf-8")

    response = project_get(client, "/domain-memory/libraries/project", project)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "DOMAIN_MEMORY_LIBRARY_UNAVAILABLE"

    retrieval = project_request(client.post, "/domain-memory/retrieve", project, {"facts": {}})
    assert retrieval.status_code == 503
    assert retrieval.json()["detail"]["code"] == "DOMAIN_MEMORY_UNAVAILABLE"


def test_archive_removes_memory_from_future_use_without_erasing_its_provenance(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    memory_id = _seed_active_memory(runtime)
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.state.domain_memory_review_service = runtime.review_service
    app.include_router(router)
    client = TestClient(app)

    library = project_get(client, "/domain-memory/libraries/global", project)
    assert library.status_code == 200
    assert library.json()["entries"] == [{
        "memory_id": memory_id,
        "revision": 1,
        "state": "active",
        "validity_revision": 1,
        "memory_kind": "workflow_lesson",
        "domain_tags": ["domain-a"],
        "compact_lesson": "Inspect the registered assumption before fitting.",
        "apply_mode": "inform_only",
    }]

    confirmation = project_request(
        client.post, "/domain-memory/libraries/global/archive/confirmations", project, {"memory_ids": [memory_id]})
    assert confirmation.status_code == 200
    archived = client.post(
        "/domain-memory/libraries/global/archive",
        params={"project_root": str(project)},
        json={"memory_ids": [memory_id], "confirmation_receipt": confirmation.json()["receipt"]},
    )
    assert archived.status_code == 200
    assert archived.json()["archived_count"] == 1
    assert runtime.service.store.active_contents() == ()
    assert runtime.service.store.get_content(memory_id, 1).compact_lesson.startswith("Inspect")

    after = project_get(client, "/domain-memory/libraries/global", project)
    assert after.json()["entries"][0]["state"] == "archived"


def test_archive_confirmation_cannot_follow_a_restored_grant(tmp_path):
    client = _client(tmp_path)
    runtime = client.app.state.domain_memory_runtime
    project = tmp_path / "project"
    memory_id = _seed_active_memory(runtime)
    body = {"memory_ids": [memory_id]}
    path = "/domain-memory/libraries/global/archive"
    receipt = project_request(client.post, path + "/confirmations", project, body).json()["receipt"]
    review = runtime.review_service
    review.change_memory_state(memory_id, expected_approval_ref="approval-delete-me", expected_validity_revision=1,
                               state="archived", actor_id="user-a", effective_at="2026-08-02T00:00:00Z")
    restored = review.restore_memory(memory_id, actor_id="user-a", approved_at="2026-08-03T00:00:00Z", evidence_ref="review-2")
    response = project_request(client.post, path, project, {**body, "confirmation_receipt": receipt})
    assert response.status_code == 409, "Bind confirmation receipts to the approval, even when content is unchanged"
    assert runtime.service.store.current_validity(memory_id) == restored.validity


def _candidate_payload(runtime, project: Path, candidate_id: str) -> dict[str, object]:
    from workbench.domain_memory.contracts import (
        ApplicabilityPredicate,
        MemoryCandidate,
        SourceSummaryRef,
    )

    return MemoryCandidate(
        candidate_id=candidate_id,
        revision=1,
        scope=runtime.project_scope(project),
        memory_kind="workflow_lesson",
        domain_tags=("project-memory",),
        applicability_predicates=(ApplicabilityPredicate("analysis_family", "equals", "ols"),),
        compact_lesson="Keep the reviewed model specification explicit.",
        recommended_effect_kind="assumption_check_hint",
        recommended_target_refs=("target-model",),
        source_summary_refs=(SourceSummaryRef("project-pseudonym", "summary-1", "a" * 64, "summary-v1", "binding-1"),),
        created_from_manifest_ref="manifest-1",
        status="needs_review",
        created_at="2026-08-01T00:00:00Z",
    ).to_dict()


def test_legacy_candidate_mutations_are_project_bound_and_require_project_settings(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.state.domain_memory_review_service = runtime.review_service
    # This flag represents the old non-local compatibility seam. Local runtime
    # must not let it bypass the server-owned project boundary.
    app.state.domain_memory_mutations_enabled = True
    app.include_router(router)
    client = TestClient(app)
    payload = {"candidate": _candidate_payload(runtime, project, "candidate-local-scope")}

    missing_project = client.post("/domain-memory/candidates", json=payload)
    assert missing_project.status_code == 422

    disabled = project_request(client.post, "/domain-memory/candidates", project, payload)
    assert disabled.status_code == 403
    assert disabled.json()["detail"]["code"] == "DOMAIN_MEMORY_PROJECT_LIBRARY_DISABLED"

    runtime.service_for_project(project, create=True)
    runtime.preferences.update_project(
        runtime.project_scope(project),
        expected_revision=0,
        library_enabled=True,
        inherit_global=False,
        candidate_generation_enabled=False,
    )
    generation_disabled = project_request(client.post, "/domain-memory/candidates", project, payload)
    assert generation_disabled.status_code == 403
    assert generation_disabled.json()["detail"]["code"] == "DOMAIN_MEMORY_CANDIDATE_GENERATION_DISABLED"


def test_legacy_candidate_create_uses_project_store_and_server_setting_not_body_preferences(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    scope = runtime.project_scope(project)
    runtime.preferences.update_project(
        scope,
        expected_revision=0,
        library_enabled=True,
        inherit_global=False,
        candidate_generation_enabled=True,
    )
    runtime.service_for_project(project, create=True)
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.state.domain_memory_review_service = runtime.review_service
    app.include_router(router)
    client = TestClient(app)

    response = project_request(client.post, "/domain-memory/candidates", project, {
        "candidate": _candidate_payload(runtime, project, "candidate-project-store"),
        "preferences": {"cross_project_domain_memory_iteration": False},
    })

    assert response.status_code == 200
    assert response.json()["candidate"]["scope"] == scope.to_dict()
    assert [item.candidate_id for item in runtime.review_service_for_project(project).candidate_store.pending(scope)] == [
        "candidate-project-store"
    ]
    assert runtime.candidate_store.pending(runtime.scope_resolver.global_scope) == ()


def test_incomplete_approval_stays_visible_and_resumes_the_same_grant(tmp_path, monkeypatch):
    from workbench.domain_memory.contracts import MemoryCandidate

    client = _client(tmp_path)
    runtime = client.app.state.domain_memory_runtime
    project = tmp_path / "project"
    scope = runtime.project_scope(project)
    runtime.preferences.update_project(scope, expected_revision=0, library_enabled=True, inherit_global=False,
                                       candidate_generation_enabled=False)
    review = runtime.review_service_for_project(project, create=True)
    candidate = MemoryCandidate.from_dict(_candidate_payload(runtime, project, "candidate-retry"))
    review.candidate_store.append(candidate)
    store = review.memory_service.store
    original = store._publish_locked

    def fail_activation(fd, events):
        if any(kind == "memory_validity" for kind, _ in events):
            raise OSError("interrupted activation")
        return original(fd, events)

    path = f"/domain-memory/review/candidates/{candidate.candidate_id}"
    body = dict(expected_revision=1, decision="approved", actor_id="local-user")
    with monkeypatch.context() as fault:
        fault.setattr(store, "_publish_locked", fail_activation)
        response = project_request(client.post, path, project, dict(body, approved_at="2026-08-01T00:00:00Z",
                                                                   review_after="2026-11-01T00:00:00Z"))
        assert response.status_code == 409
    assert store.active_contents() == ()

    def queue():
        return project_get(client, "/domain-memory/candidates", project).json()["candidates"]

    assert [(c["status"], c["revision"]) for c in queue()] == [("approved", 2)]
    body["expected_revision"] = 2
    assert project_request(client.post, path, project, dict(body, actor_id="other")).status_code == 409
    result = project_request(client.post, path, project, body)
    assert result.status_code == 200 and result.json()["approval"]["approved_at"] == "2026-08-01T00:00:00Z"
    assert queue() == [] and len(store.active_contents()) == 1


def test_legacy_candidate_approval_uses_selected_project_store_even_after_generation_is_disabled(tmp_path: Path) -> None:
    from workbench.domain_memory.contracts import MemoryCandidate

    project = tmp_path / "project"
    project.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    scope = runtime.project_scope(project)
    runtime.preferences.update_project(
        scope,
        expected_revision=0,
        library_enabled=True,
        inherit_global=False,
        candidate_generation_enabled=False,
    )
    project_review = runtime.review_service_for_project(project, create=True)
    candidate = MemoryCandidate.from_dict(_candidate_payload(runtime, project, "candidate-project-approval"))
    project_review.candidate_store.append(candidate)
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.state.domain_memory_review_service = runtime.review_service
    app.include_router(router)
    client = TestClient(app)

    response = project_request(
        client.post, f"/domain-memory/candidates/{candidate.candidate_id}/approve", project, {
            "expected_revision": 1,
            "approver_id": "local-user",
            "approved_at": "2026-08-01T01:00:00Z",
            "review_after": "2026-11-01T01:00:00Z",
        },
    )

    assert response.status_code == 200
    assert response.json()["content"]["scope"] == scope.to_dict()
    assert runtime.service.store.list_content() == ()
    assert [item.memory_id for item in project_review.memory_service.store.list_content()] == [
        "memory-candidate-project-approval"
    ]


def test_retrieve_returns_an_inherited_global_memory_as_a_hint(tmp_path: Path) -> None:
    """A non-empty retrieval: the response contract covers the hint itself."""
    project = tmp_path / "project"
    project.mkdir()
    runtime = bootstrap_local_domain_memory_runtime(tmp_path / "memory")
    memory_id = _seed_active_memory(runtime)
    app = FastAPI()
    app.state.domain_memory_runtime = runtime
    app.state.domain_memory_service = runtime.service
    app.include_router(router)
    client = TestClient(app)
    params = {"project_root": str(project)}

    def confirm(action: str, revision: int) -> str:
        response = client.post(
            "/domain-memory/settings/confirmations",
            params=params,
            json={"action": action, "expected_revision": revision, "target_refs": []},
        )
        return response.json()["receipt"]

    receipt = confirm("enable_global_library", 0)
    assert client.put(
        "/domain-memory/settings/global",
        params=params,
        json={"library_enabled": True, "expected_revision": 0, "confirmation_receipt": receipt},
    ).status_code == 200
    receipt = confirm("enable_global_inheritance", 0)
    assert client.put(
        "/domain-memory/settings/project",
        params=params,
        json={"setting": "inherit_global", "enabled": True, "expected_revision": 0, "confirmation_receipt": receipt},
    ).status_code == 200

    response = client.post("/domain-memory/retrieve", params=params, json={"facts": {"analysis_family": "ols"}})

    assert response.status_code == 200
    body = response.json()
    assert body["outcome"] == "used"
    [hint] = body["entries"]
    assert hint["memory_source"] == {"memory_id": memory_id, "revision": 1}
    assert hint["memory_authority"] == "non_authoritative_hint"
