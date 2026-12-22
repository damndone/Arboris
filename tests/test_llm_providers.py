"""LLM provider management APIs (all upstream calls stay offline)."""
from __future__ import annotations

import json
import asyncio
from threading import Event, Thread

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import assert_status
from workbench.api import app
from workbench.http import llm_routes
from workbench.agent.model import ModelRequest, OpenAICompatibleModelAdapter
from workbench.llm import client as llm_client
from workbench.llm.client import LLMConfig, LLMUpstreamError
from workbench.llm.config import load_llm_config
from workbench.llm.provider_store import (
    ModelRecord,
    ProviderRecord,
    ProviderStore,
    load_provider_store,
    save_provider_store,
)

API_KEY = "sk-provider-secret"


@pytest.fixture
def api() -> TestClient:
    return TestClient(app)


@pytest.fixture
def store_path(tmp_path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "llm-providers.json"
    monkeypatch.setenv("WORKBENCH_LLM_CONFIG_PATH", str(path))
    return path


def _provider_payload(**overrides) -> dict:
    payload = {
        "id": "deepseek",
        "name": "DeepSeek",
        "icon": "deepseek-mark",
        "notes": "Primary research provider",
        "website_url": "https://platform.deepseek.com",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": API_KEY,
        "timeout_s": 30,
        "models": [
            {
                "display_name": "DeepSeek Chat",
                "request_model": "deepseek-chat",
                "context_window_tokens": 128000,
                "supports_1m": False,
            }
        ],
    }
    payload.update(overrides)
    return payload


def _create(api: TestClient, **overrides) -> dict:
    response = api.post("/llm/providers", json=_provider_payload(**overrides))
    assert_status(response, 200)
    return response.json()


def _active_provider():
    return ProviderRecord(
        id="active", name="Active", base_url="https://active.example.com/v1", api_key="active-secret", model="active-model",
    )


def _legacy_provider(base_url, api_key):
    return ProviderRecord(id="legacy", name="Legacy", base_url=base_url, api_key=api_key, model="legacy-model")


def _save_providers(active, providers):
    return save_provider_store(ProviderStore(active_provider_id=active, providers=providers))


def test_data_location_crud_preserves_key_and_default(api, store_path):
    created = _create(api, base_url="http://127.0.0.1:3425/v1", data_location="remote")
    assert created["data_location"] == "remote"
    assert api.post("/llm/providers/deepseek/activate").status_code == 200
    changed = api.put("/llm/providers/deepseek", json={"data_location": "local"})
    assert_status(changed, 200)
    assert changed.json()["data_location"] == "local"
    updated = api.put("/llm/providers/deepseek", json={"name": "Local inference"})
    assert updated.json()["data_location"] == "local"
    assert load_llm_config().data_location == "local"
    assert load_provider_store(store_path).providers[0].api_key == API_KEY
    assert api.get("/llm/config").json()["data_location"] == "local"
    assert api.get("/llm/providers").json()["active_provider_id"] == "deepseek"
    assert llm_routes._provider_config(load_provider_store(store_path).providers[0]).data_location == "local"


@pytest.mark.parametrize("value", [None, "auto", "LOCAL", True, 0, []])
def test_provider_api_rejects_invalid_data_location(api, store_path, value):
    response = api.post("/llm/providers", json=_provider_payload(data_location=value))
    assert_status(response, 422)
    assert not store_path.exists()


def test_create_and_list_return_only_public_provider_data(api, store_path):
    created = _create(api)

    assert created["id"] == "deepseek"
    assert created["icon"] == "deepseek-mark"
    assert created["notes"] == "Primary research provider"
    assert created["key_present"] is True
    assert "api_key" not in created
    assert API_KEY not in json.dumps(created)

    listed = api.get("/llm/providers")
    assert listed.status_code == 200
    assert listed.json() == {
        "active_provider_id": None,
        "providers": [created],
    }
    assert API_KEY not in listed.text

    stored = load_provider_store(store_path)
    assert stored.providers[0].api_key == API_KEY
    assert stored.providers[0].icon == "deepseek-mark"
    assert stored.providers[0].notes == "Primary research provider"


def test_environment_provider_is_visible_and_publishes_only_its_configured_model(
    api, store_path, monkeypatch
):
    monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", API_KEY)
    monkeypatch.setenv("WORKBENCH_LLM_MODEL", "deepseek-v4-flash")

    listed = api.get("/llm/providers")
    assert_status(listed, 200)
    payload = listed.json()
    assert payload["active_provider_id"] == "environment"
    # The environment variables *declare* one model; listing is not a
    # capability-discovery protocol. Inferring extra vendor models from the
    # base URL would offer a model this credential was never configured for.
    # A genuine second choice can only arrive from the provider itself, via
    # POST /llm/providers/{id}/models/refresh.
    assert [
        model["request_model"] for model in payload["providers"][0]["models"]
    ] == ["deepseek-v4-flash"]
    assert API_KEY not in listed.text


def test_environment_provider_model_switch_materializes_local_settings(
    api, store_path, monkeypatch
):
    monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", API_KEY)
    monkeypatch.setenv("WORKBENCH_LLM_MODEL", "deepseek-v4-flash")

    # An explicit operator write is the authoritative channel for `model`, so it
    # is taken as given rather than checked against the published catalog.
    updated = api.put(
        "/llm/providers/environment",
        json={"model": "deepseek-v4-pro"},
    )
    assert_status(updated, 200)
    assert updated.json()["model"] == "deepseek-v4-pro"
    # The partial update omits `models`, so the bootstrapped catalog survives
    # verbatim: switching the request model must not silently invent entries.
    assert [model["request_model"] for model in updated.json()["models"]] == [
        "deepseek-v4-flash"
    ]
    assert load_provider_store(store_path).active_provider_id == "environment"
    assert load_llm_config().source == "local"
    assert load_llm_config().model == "deepseek-v4-pro"


def test_update_preserves_and_can_replace_management_metadata(api, store_path):
    _create(api)

    preserved = api.put(
        "/llm/providers/deepseek",
        json={"name": "DeepSeek Updated"},
    )
    assert_status(preserved, 200)
    assert preserved.json()["icon"] == "deepseek-mark"
    assert preserved.json()["notes"] == "Primary research provider"

    replaced = api.put(
        "/llm/providers/deepseek",
        json={"icon": "new-mark", "notes": "Updated context"},
    )
    assert_status(replaced, 200)
    assert replaced.json()["icon"] == "new-mark"
    assert replaced.json()["notes"] == "Updated context"
    stored = load_provider_store(store_path).providers[0]
    assert stored.icon == "new-mark"
    assert stored.notes == "Updated context"


def test_public_urls_redact_legacy_userinfo_and_query(api, store_path, monkeypatch):
    for name in (
        "WORKBENCH_LLM_BASE_URL",
        "WORKBENCH_LLM_API_KEY",
        "WORKBENCH_LLM_MODEL",
        "WORKBENCH_LLM_TIMEOUT_S",
    ):
        monkeypatch.delenv(name, raising=False)
    save_provider_store(
        ProviderStore(
            active_provider_id="legacy",
            providers=[
                ProviderRecord(
                    id="legacy",
                    name="Legacy",
                    website_url=(
                        "https://website-user:website-secret@example.com/"
                        "?token=website-query"
                    ),
                    base_url="https://user:secret@example.com/v1?token=x",
                    model="legacy-model",
                    api_key="legacy-key",
                    models=[ModelRecord("Legacy", "legacy-model")],
                )
            ],
        )
    )

    providers = api.get("/llm/providers")
    config = api.get("/llm/config")

    assert_status(providers, 200)
    assert_status(config, 200)
    assert providers.json()["providers"][0]["website_url"] == "https://example.com/"
    assert providers.json()["providers"][0]["base_url"] == "https://example.com/v1"
    assert config.json()["base_url"] is None
    for response in (providers, config):
        assert "secret" not in response.text
        assert "token=x" not in response.text
        assert "website-secret" not in response.text
        assert "website-query" not in response.text


@pytest.mark.parametrize(
    "website_url",
    [
        "/relative",
        "ftp://example.com",
        "https://example.com/path with space",
        "https://user:password@example.com",
        "https://example.com/path?token=secret",
        "https://example.com/path#fragment",
        "https://example.com:bad",
        "https://example.com:65536",
    ],
)
def test_provider_validation_rejects_unsafe_website_urls(api, website_url):
    response = api.post(
        "/llm/providers",
        json=_provider_payload(website_url=website_url),
    )

    assert_status(response, 422)


def test_bad_website_url_validation_error_hides_secret_and_query(api):
    website_url = "https://website-user:website-secret@example.com/?token=website-query"

    response = api.post(
        "/llm/providers",
        json=_provider_payload(website_url=website_url),
    )

    assert_status(response, 422)
    assert "website-secret" not in response.text
    assert "website-query" not in response.text


def test_provider_validation_normalizes_website_url_trailing_slash(api, store_path):
    response = api.post(
        "/llm/providers",
        json=_provider_payload(website_url="https://platform.deepseek.com///"),
    )

    assert_status(response, 200)
    assert response.json()["website_url"] == "https://platform.deepseek.com"
    assert load_provider_store(store_path).providers[0].website_url == (
        "https://platform.deepseek.com"
    )


def test_malformed_legacy_website_url_becomes_null_without_leaking_query(
    api, store_path
):
    save_provider_store(
        ProviderStore(
            providers=[
                ProviderRecord(
                    id="legacy",
                    name="Legacy",
                    website_url="https://example.com:bad/?token=legacy-query",
                    base_url="https://example.com/v1",
                    model="legacy-model",
                    api_key="legacy-key",
                )
            ]
        )
    )

    response = api.get("/llm/providers")

    assert_status(response, 200)
    assert response.json()["providers"][0]["website_url"] is None
    assert "legacy-query" not in response.text


def test_provider_validation_rejects_bad_identity_url_and_timeout(api):
    cases = [
        {"id": "", "name": "Name", "model": "model"},
        {"id": "id", "name": "", "model": "model"},
        {"id": "id", "name": "Name", "model": ""},
        {"id": "id", "name": "Name", "model": "model", "base_url": "/relative"},
        {"id": "id", "name": "Name", "model": "model", "base_url": "ftp://host"},
        {"id": "id", "name": "Name", "model": "model", "timeout_s": 0},
    ]
    for overrides in cases:
        response = api.post("/llm/providers", json=_provider_payload(**overrides))
        assert_status(response, 422)


def test_provider_validation_rejects_timeout_above_maximum(api, store_path):
    response = api.post(
        "/llm/providers",
        json=_provider_payload(timeout_s=600.1),
    )

    assert_status(response, 422)


def test_provider_validation_rejects_duplicate_request_models_before_saving(
    api, store_path
):
    payload = _provider_payload(
        models=[
            {"display_name": "First", "request_model": "same-model"},
            {"display_name": "Second", "request_model": "same-model"},
        ]
    )

    response = api.post("/llm/providers", json=payload)

    assert_status(response, 422)
    assert response.json()["detail"]
    assert not store_path.exists()


def test_create_rejects_clear_api_key_without_persisting_api_key(api, store_path):
    response = api.post(
        "/llm/providers",
        json=_provider_payload(clear_api_key=True),
    )

    assert_status(response, 422)
    assert response.json()["error"] == {
        "code": "LLM_PROVIDER_INVALID",
        "message": "clear_api_key is only valid when updating an existing provider.",
        "details": {"field": "clear_api_key"},
    }
    assert not store_path.exists()
    assert API_KEY not in response.text


def test_list_provider_store_invalid_file_returns_structured_error(api, store_path):
    store_path.write_text("{not json", encoding="utf-8")

    response = api.get("/llm/providers")

    assert_status(response, 500)
    assert response.json()["error"] == {
        "code": "LLM_PROVIDER_STORE_INVALID",
        "message": "LLM provider store is invalid.",
        "details": {},
    }


@pytest.mark.parametrize("provider_id", ["deep/seek", "deep seek", "deep?seek", "deep#seek"])
def test_provider_validation_rejects_unrouteable_ids_in_create_and_update(
    api, store_path, provider_id
):
    create = api.post("/llm/providers", json=_provider_payload(id=provider_id))
    assert_status(create, 422)

    update = api.put(
        "/llm/providers/deepseek",
        json={"id": provider_id},
    )
    assert_status(update, 422)


@pytest.mark.parametrize(
    "method,suffix",
    [
        ("put", ""),
        ("delete", ""),
        ("post", "/activate"),
        ("post", "/models/refresh"),
        ("post", "/probe"),
    ],
)
def test_provider_path_operations_reject_unrouteable_ids(api, method, suffix):
    request = getattr(api, method)
    kwargs = {"json": {}} if method == "put" else {}

    response = request(f"/llm/providers/bad%3Fid{suffix}", **kwargs)

    assert_status(response, 422)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://:8080",
        "https://:8080/v1",
        "https://api.example.com/v1/path with space",
        "https://user:password@api.example.com/v1",
        "https://api.example.com/v1?api_key=secret",
        "https://api.example.com/v1#fragment",
        "https://api.example.com/v1?",
        "https://api.example.com/v1#",
        "https://api.example.com:bad/v1",
        "https://api.example.com:65536/v1",
    ],
)
def test_provider_validation_rejects_unsafe_base_urls(api, base_url):
    response = api.post("/llm/providers", json=_provider_payload(base_url=base_url))

    assert_status(response, 422)


@pytest.mark.parametrize("field_name", ["base_url", "website_url"])
@pytest.mark.parametrize("url", ["http://:8080", "https://:8080/v1"])
def test_provider_validation_rejects_urls_without_hostname(
    api, store_path, field_name, url
):
    response = api.post(
        "/llm/providers",
        json=_provider_payload(**{field_name: url}),
    )

    assert_status(response, 422)
    assert url not in response.text


def test_provider_validation_accepts_absolute_http_base_url(api, store_path):
    response = api.post(
        "/llm/providers",
        json=_provider_payload(id="local", base_url="http://localhost:8000/v1"),
    )

    assert_status(response, 200)


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user:password@example.com/v1",
        "https://api.example.com/v1?token=secret",
        "https://api.example.com/v1#fragment",
        "https://:8080/v1",
        "https://api.example.com:65536/v1",
        "https://api.example.com/v1 path",
        "https://[::1",
    ],
)
def test_probe_rejects_unsafe_legacy_provider_base_url_at_runtime(
    api, store_path, monkeypatch, base_url
):
    _save_providers(None, [_legacy_provider(base_url, API_KEY)])
    monkeypatch.setattr(
        llm_client,
        "_client_factory",
        lambda config: (_ for _ in ()).throw(
            AssertionError("unsafe provider URL must not reach upstream")
        ),
    )

    response = api.post("/llm/providers/legacy/probe")

    assert_status(response, 422)
    assert response.json()["error"] == {
        "code": "LLM_PROVIDER_INVALID",
        "message": "Provider base_url must be an absolute http or https URL.",
        "details": {"field": "base_url"},
    }


def test_load_llm_config_fails_closed_for_unsafe_active_legacy_base_url(
    store_path, monkeypatch
):
    monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://env.example.com/v1")
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", "env-secret")
    monkeypatch.setenv("WORKBENCH_LLM_MODEL", "env-model")
    _save_providers("legacy", [_legacy_provider('https://legacy.example.com/v1?token=secret', API_KEY)])

    config = load_llm_config()

    assert config.base_url == ""
    assert config.api_key == ""
    assert config.model == ""
    assert config.is_configured() is False
    assert config.source == "explicit_config_unconfigured"


def test_load_llm_config_fails_closed_when_active_local_provider_is_unconfigured(
    store_path, monkeypatch
):
    monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://env.example.com/v1")
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", "env-secret")
    monkeypatch.setenv("WORKBENCH_LLM_MODEL", "env-model")
    save_provider_store(
        ProviderStore(
            active_provider_id="local",
            providers=[
                ProviderRecord(
                    id="local",
                    name="Local",
                    base_url="https://local.example.com/v1",
                    api_key="",
                    model="local-model",
                )
            ],
        )
    )

    config = load_llm_config()

    assert config.source == "explicit_config_unconfigured"
    assert config.is_configured() is False
    assert config.base_url == ""


def test_unsafe_legacy_provider_cannot_be_activated(api, store_path):
    save_provider_store(
        ProviderStore(
            providers=[
                _legacy_provider("https://legacy.example.com/v1?token=secret", API_KEY)
            ]
        )
    )

    response = api.post("/llm/providers/legacy/activate")

    assert_status(response, 422)
    assert response.json()["error"]["details"] == {"fields": ["base_url"]}
    assert load_provider_store(store_path).active_provider_id is None


def test_unsafe_legacy_provider_does_not_open_environment_fallback(
    api, store_path, monkeypatch
):
    monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://env.example.com/v1")
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", "environment-secret")
    monkeypatch.setenv("WORKBENCH_LLM_MODEL", "environment-model")
    _save_providers("active", [
        _active_provider(),
        _legacy_provider('https://legacy.example.com/v1?token=secret', API_KEY),
    ])

    deleted = api.delete("/llm/providers/active")

    assert_status(deleted, 200)
    assert api.get("/llm/providers").json()["active_provider_id"] is None
    config = api.get("/llm/config")
    assert_status(config, 200)
    assert config.json()["source"] == "explicit_config_unconfigured"
    assert config.json()["configured"] is False
    assert config.json()["base_url"] is None
    assert "environment-secret" not in config.text
    assert load_provider_store(store_path).active_provider_id is None


@pytest.mark.parametrize("source", ["legacy", "environment"])
def test_public_config_reports_whitespace_key_as_absent(
    api, store_path, monkeypatch, source
):
    if source == "legacy":
        for name in (
            "WORKBENCH_LLM_BASE_URL",
            "WORKBENCH_LLM_API_KEY",
            "WORKBENCH_LLM_MODEL",
            "WORKBENCH_LLM_TIMEOUT_S",
        ):
            monkeypatch.delenv(name, raising=False)
        _save_providers("legacy", [_legacy_provider('https://legacy.example.com/v1', ' \t\n')])
    else:
        monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://env.example.com/v1")
        monkeypatch.setenv("WORKBENCH_LLM_API_KEY", " \t\n")
        monkeypatch.setenv("WORKBENCH_LLM_MODEL", "environment-model")

    listed = api.get("/llm/providers")
    config = api.get("/llm/config")

    assert_status(listed, 200)
    assert_status(config, 200)
    if source == "legacy":
        assert listed.json()["providers"][0]["key_present"] is False
    assert config.json()["key_present"] is False


def test_update_blank_key_preserves_secret_and_clear_key_removes_it(api, store_path):
    _create(api)

    response = api.put(
        "/llm/providers/deepseek",
        json={"name": "DeepSeek Updated", "api_key": ""},
    )
    assert response.status_code == 200
    assert response.json()["name"] == "DeepSeek Updated"
    assert response.json()["key_present"] is True
    assert API_KEY not in response.text
    assert load_provider_store(store_path).providers[0].api_key == API_KEY

    response = api.put(
        "/llm/providers/deepseek",
        json={"clear_api_key": True},
    )
    assert response.status_code == 200
    assert response.json()["key_present"] is False
    assert load_provider_store(store_path).providers[0].api_key == ""


def test_update_whitespace_key_preserves_secret(api, store_path):
    _create(api)

    response = api.put(
        "/llm/providers/deepseek",
        json={"api_key": " \t\n"},
    )

    assert_status(response, 200)
    assert response.json()["key_present"] is True
    assert API_KEY not in response.text
    assert load_provider_store(store_path).providers[0].api_key == API_KEY


def test_create_whitespace_key_is_empty_and_cannot_activate(api, store_path):
    created = _create(api, api_key=" \t\n")

    assert created["key_present"] is False
    assert load_provider_store(store_path).providers[0].api_key == ""

    response = api.post("/llm/providers/deepseek/activate")

    assert_status(response, 422)
    assert response.json()["error"]["details"] == {"fields": ["api_key"]}
    assert api.get("/llm/providers").json()["active_provider_id"] is None


@pytest.mark.parametrize("field_name", ["base_url", "api_key", "model"])
def test_activation_rejects_whitespace_only_configuration_fields(
    api, store_path, field_name
):
    values = {
        "base_url": "https://candidate.example.com/v1",
        "api_key": "candidate-secret",
        "model": "candidate-model",
    }
    values[field_name] = " \t\n"
    save_provider_store(
        ProviderStore(
            providers=[
                ProviderRecord(
                    id="candidate",
                    name="Candidate",
                    **values,
                )
            ]
        )
    )

    response = api.post("/llm/providers/candidate/activate")

    assert_status(response, 422)
    assert response.json()["error"]["details"] == {"fields": [field_name]}
    assert load_provider_store(store_path).active_provider_id is None


def test_clear_key_takes_precedence_over_replacement_key(api, store_path):
    _create(api)

    response = api.put(
        "/llm/providers/deepseek",
        json={"api_key": "sk-replacement-secret", "clear_api_key": True},
    )

    assert response.status_code == 200
    assert response.json()["key_present"] is False
    assert load_provider_store(store_path).providers[0].api_key == ""


def test_activation_and_delete_keep_active_provider_id_valid(api, store_path):
    _create(api)
    _create(
        api,
        id="openai",
        name="OpenAI",
        base_url="https://api.openai.com/v1",
        model="gpt-4o-mini",
        api_key="sk-openai-secret",
    )

    activated = api.post("/llm/providers/openai/activate")
    assert activated.status_code == 200
    assert activated.json()["id"] == "openai"
    assert api.get("/llm/providers").json()["active_provider_id"] == "openai"

    deleted = api.delete("/llm/providers/openai")
    assert deleted.status_code == 200
    assert deleted.json()["id"] == "openai"
    assert "api_key" not in deleted.json()
    assert api.get("/llm/providers").json()["active_provider_id"] == "deepseek"

    missing = api.delete("/llm/providers/missing")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "LLM_PROVIDER_NOT_FOUND"


@pytest.mark.parametrize("missing_field", ["base_url", "api_key", "model"])
def test_activation_rejects_unconfigured_provider_and_preserves_active(
    api, store_path, missing_field
):
    candidate_values = {
        "base_url": "https://candidate.example.com/v1",
        "api_key": "candidate-secret",
        "model": "candidate-model",
    }
    candidate_values[missing_field] = ""
    _save_providers("active", [
        _active_provider(),
        ProviderRecord(id='candidate', name='Candidate', **candidate_values),
    ])

    response = api.post("/llm/providers/candidate/activate")

    assert_status(response, 422)
    assert response.json()["error"] == {
        "code": "LLM_PROVIDER_NOT_CONFIGURED",
        "message": "LLM provider is not fully configured.",
        "details": {"fields": [missing_field]},
    }
    assert api.get("/llm/providers").json()["active_provider_id"] == "active"
    assert load_provider_store(store_path).active_provider_id == "active"


def test_clearing_active_provider_key_fails_closed(
    api, store_path, monkeypatch
):
    monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://env.example.com/v1")
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", "environment-secret")
    monkeypatch.setenv("WORKBENCH_LLM_MODEL", "environment-model")
    _create(api)
    activated = api.post("/llm/providers/deepseek/activate")
    assert_status(activated, 200)

    response = api.put(
        "/llm/providers/deepseek",
        json={"clear_api_key": True},
    )

    assert_status(response, 200)
    assert response.json()["key_present"] is False
    assert api.get("/llm/providers").json()["active_provider_id"] is None
    config = api.get("/llm/config")
    assert_status(config, 200)
    assert config.json()["source"] == "explicit_config_unconfigured"
    assert config.json()["configured"] is False
    assert config.json()["base_url"] is None
    assert "environment-secret" not in config.text
    assert load_provider_store(store_path).providers[0].api_key == ""


def test_delete_active_provider_skips_unconfigured_remaining_provider(
    api, store_path
):
    save_provider_store(
        ProviderStore(
            active_provider_id="active",
            providers=[
                _active_provider(),
                ProviderRecord(
                    id="local",
                    name="Local",
                    base_url="",
                    api_key="",
                    model="",
                ),
                ProviderRecord(
                    id="configured",
                    name="Configured",
                    base_url="https://configured.example.com/v1",
                    api_key="configured-secret",
                    model="configured-model",
                ),
            ],
        )
    )

    deleted = api.delete("/llm/providers/active")

    assert_status(deleted, 200)
    assert api.get("/llm/providers").json()["active_provider_id"] == "configured"


def test_delete_active_provider_clears_id_fail_closed(
    api, store_path, monkeypatch
):
    monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://env.example.com/v1")
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", "environment-secret")
    monkeypatch.setenv("WORKBENCH_LLM_MODEL", "environment-model")
    _save_providers("active", [
        _active_provider(),
        ProviderRecord(id='local', name='Local', base_url='', api_key='', model=''),
    ])

    deleted = api.delete("/llm/providers/active")

    assert_status(deleted, 200)
    listed = api.get("/llm/providers")
    assert listed.json()["active_provider_id"] is None
    config = api.get("/llm/config")
    assert config.json()["source"] == "explicit_config_unconfigured"
    assert config.json()["configured"] is False
    assert config.json()["base_url"] is None
    assert "environment-secret" not in config.text


def test_duplicate_create_and_missing_update_use_workbench_errors(api, store_path):
    _create(api)

    duplicate = api.post("/llm/providers", json=_provider_payload())
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "LLM_PROVIDER_ALREADY_EXISTS"

    missing = api.put("/llm/providers/missing", json={"name": "x"})
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "LLM_PROVIDER_NOT_FOUND"


def test_chat_upstream_echoed_api_key_is_redacted(
    api, store_path, tmp_path, monkeypatch
):
    # This test exercises redaction via the ENVIRONMENT provider on the default
    # path. An explicit incomplete store is intentionally fail-closed.
    monkeypatch.delenv("WORKBENCH_LLM_CONFIG_PATH", raising=False)
    monkeypatch.setattr(
        "workbench.llm.provider_store.Path.home", lambda: tmp_path
    )
    monkeypatch.setenv("WORKBENCH_LLM_BASE_URL", "https://llm.example.com")
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", API_KEY)
    monkeypatch.setenv("WORKBENCH_LLM_MODEL", "test-model")
    _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            401, text=f"upstream echoed Authorization Bearer {API_KEY}"
        ),
    )

    response = api.post(
        "/llm/chat",
        json={
            "mode": "workbench_node_context_v1",
            "question": "Explain this node.",
            "packet": {"context_fingerprint": "fp"},
        },
    )

    assert response.status_code == 502
    assert API_KEY not in response.text


def test_chat_upstream_error_does_not_include_encoded_or_escaped_api_key(
    monkeypatch,
):
    api_key = "sk-secret/key?value"
    body = (
        '{"error":"Bearer sk-secret%2Fkey%3Fvalue; '
        'escaped Bearer sk-secret\\/key?value"}'
    )
    _install_upstream(monkeypatch, lambda request: httpx.Response(401, text=body))
    config = LLMConfig(
        base_url="https://api.example.com/v1",
        api_key=api_key,
        model="test-model",
    )

    with pytest.raises(LLMUpstreamError) as exc_info:
        llm_client.chat_completion([], config)

    assert str(exc_info.value) == "LLM provider returned an error: 401"
    assert "sk-secret%2Fkey%3Fvalue" not in str(exc_info.value)
    assert "sk-secret\\/key?value" not in str(exc_info.value)


def test_provider_store_write_failure_returns_workbench_error(
    api, store_path, monkeypatch
):
    def fail_save(_store):
        raise OSError("permission denied")

    monkeypatch.setattr(llm_routes, "save_provider_store", fail_save)

    response = api.post("/llm/providers", json=_provider_payload())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "LLM_PROVIDER_STORE_UNAVAILABLE"


def test_provider_store_lock_failure_returns_workbench_error(
    api, store_path, monkeypatch
):
    class BrokenLock:
        def __enter__(self):
            raise OSError("permission denied")

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(llm_routes, "provider_store_lock", lambda: BrokenLock())

    response = api.post("/llm/providers", json=_provider_payload())

    assert_status(response, 503)
    assert response.json()["error"]["code"] == "LLM_PROVIDER_STORE_UNAVAILABLE"


def test_provider_store_invalid_file_returns_structured_error_without_overwrite(
    api, store_path
):
    store_path.write_text("{not json", encoding="utf-8")

    response = api.post("/llm/providers", json=_provider_payload())

    assert_status(response, 500)
    assert response.json()["error"]["code"] == "LLM_PROVIDER_STORE_INVALID"
    assert store_path.read_text(encoding="utf-8") == "{not json"


def test_provider_store_unavailable_returns_structured_error_without_overwrite(
    api, store_path
):
    store_path.mkdir()

    response = api.post("/llm/providers", json=_provider_payload())

    assert_status(response, 503)
    assert response.json()["error"]["code"] == "LLM_PROVIDER_STORE_UNAVAILABLE"
    assert store_path.is_dir()


def _provider_config(base_url="https://api.example.com/v1", model="test-model", **options):
    return LLMConfig(base_url=base_url, api_key=API_KEY, model=model, **options)


def _nvidia_config(model="nvidia/nemotron-3-ultra-550b-a55b", **options):
    return _provider_config("https://integrate.api.nvidia.com/v1", model, **options)


async def _adapter_events(content, *, tool=None, base_url="https://api.example.test", model="test-model"):
    adapter = OpenAICompatibleModelAdapter(_provider_config(base_url, model))
    fields = {"tools": [{"tool_id": tool, "input_schema": {"type": "object"}}]} if tool else {}
    request = ModelRequest(messages=[{"role": "user", "content": content}], **fields)
    return [event async for event in adapter.stream(request)]


def _install_upstream(monkeypatch: pytest.MonkeyPatch, handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def recording_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    transport = httpx.MockTransport(recording_handler)
    monkeypatch.setattr(
        llm_client,
        "_client_factory",
        lambda config: httpx.Client(transport=transport, timeout=config.timeout_s),
    )
    return seen


def _install_async_upstream(monkeypatch: pytest.MonkeyPatch, handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def recording_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    transport = httpx.MockTransport(recording_handler)
    monkeypatch.setattr(
        llm_client,
        "_async_client_factory",
        lambda config: httpx.AsyncClient(transport=transport, timeout=config.timeout_s),
    )
    return seen


def test_refresh_models_uses_get_models_and_returns_public_provider(
    api, store_path, monkeypatch
):
    _create(api)
    seen = _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "deepseek-chat", "owned_by": "deepseek"},
                    {"id": "deepseek-reasoner", "owned_by": "deepseek"},
                ]
            },
        ),
    )

    response = api.post("/llm/providers/deepseek/models/refresh")

    assert_status(response, 200)
    assert str(seen[0].url) == "https://api.deepseek.com/v1/models"
    assert seen[0].method == "GET"
    assert seen[0].headers["Authorization"] == f"Bearer {API_KEY}"
    assert [model["request_model"] for model in response.json()["models"]] == [
        "deepseek-chat",
        "deepseek-reasoner",
    ]
    assert "api_key" not in response.json()
    assert API_KEY not in response.text
    assert response.json()["icon"] == "deepseek-mark"
    assert response.json()["notes"] == "Primary research provider"
    assert [model.request_model for model in load_provider_store(store_path).providers[0].models] == [
        "deepseek-chat",
        "deepseek-reasoner",
    ]


def test_refresh_models_rejects_duplicate_upstream_ids_without_store_mutation(
    api, store_path, monkeypatch
):
    _create(api)
    before = store_path.read_text(encoding="utf-8")
    _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "deepseek-chat", "owned_by": "deepseek"},
                    {"id": "deepseek-chat"},
                ]
            },
        ),
    )

    response = api.post("/llm/providers/deepseek/models/refresh")

    assert_status(response, 502)
    assert response.json()["error"]["code"] == "LLM_UPSTREAM_ERROR"
    assert "deepseek-chat" not in response.text
    assert API_KEY not in response.text
    assert store_path.read_text(encoding="utf-8") == before


def test_refresh_models_preserves_provider_updates_during_fetch(
    api, store_path, monkeypatch
):
    _create(api)

    def fetch_and_update(_config):
        save_provider_store(
            ProviderStore(
                active_provider_id="deepseek",
                providers=[
                    ProviderRecord(
                        id="deepseek",
                        name="Updated DeepSeek",
                        website_url="https://updated.example.com",
                        base_url="https://api.deepseek.com/v1",
                        model="deepseek-chat",
                        api_key=API_KEY,
                        timeout_s=30,
                        models=[
                            ModelRecord(
                                "DeepSeek Chat",
                                "deepseek-chat",
                                256000,
                                True,
                            )
                        ],
                    )
                ],
            )
        )
        return [{"id": "deepseek-chat", "owned_by": "deepseek"}]

    monkeypatch.setattr(llm_routes, "fetch_models", fetch_and_update)

    response = api.post("/llm/providers/deepseek/models/refresh")

    assert_status(response, 200)
    body = response.json()
    assert body["name"] == "Updated DeepSeek"
    assert body["website_url"] == "https://updated.example.com"
    assert body["base_url"] == "https://api.deepseek.com/v1"
    assert body["model"] == "deepseek-chat"
    assert body["timeout_s"] == 30
    assert body["models"] == [
        {
            "display_name": "DeepSeek Chat",
            "request_model": "deepseek-chat",
            "context_window_tokens": 256000,
            "supports_1m": True,
            # v1.7 G2: vision capability is preserved across a model refresh
            # exactly like supports_1m (it is operator metadata, not upstream's).
            "supports_vision": False,
            # v1.9.1: thinking and the context limit, kept the same way.
            "reasoning_efforts": [],
            "reasoning_effort": None,
            "context_limit_tokens": None,
        }
    ]
    assert "updated-secret" not in response.text

    stored = load_provider_store(store_path).providers[0]
    assert stored.name == "Updated DeepSeek"
    assert stored.api_key == API_KEY
    assert stored.models[0].context_window_tokens == 256000


@pytest.mark.parametrize("action", ["activate", "delete"])
def test_provider_mutation_checks_the_same_snapshot_it_updates(api, store_path, monkeypatch, action):
    _create(api)
    load = llm_routes.load_provider_store_strict
    reads = []

    def read():
        store = load()
        reads.append(store)
        return store

    monkeypatch.setattr(llm_routes, "load_provider_store_strict", read)
    path = "/llm/providers/deepseek"
    response = api.delete(path) if action == "delete" else api.post(path + "/activate")
    assert_status(response, 200)
    assert len(reads) == 1


@pytest.mark.parametrize("edit", ["endpoint", "location"])
@pytest.mark.parametrize("action", ["refresh", "detect"])
def test_refresh_models_rejects_provider_configuration_change_during_fetch(
    api, store_path, monkeypatch, action, edit
):
    _create(api)

    changed = ProviderRecord(
        id="deepseek",
        name="Changed DeepSeek",
        website_url="https://platform.deepseek.com",
        base_url="https://changed.example.com/v1",
        model="changed-model",
        api_key="changed-secret",
        timeout_s=45,
        models=[ModelRecord("Existing", "existing-model")],
    )

    if edit == "location":
        from dataclasses import replace

        changed = replace(load_provider_store(store_path).providers[0], data_location="local")

    def fetch_and_change_configuration(_config):
        save_provider_store(ProviderStore(providers=[changed]))
        return [{"id": changed.models[0].request_model, "supports_vision": True}]

    monkeypatch.setattr(llm_routes, "fetch_models", fetch_and_change_configuration)

    response = api.post(f"/llm/providers/deepseek/models/{action}")

    assert_status(response, 409)
    assert response.json()["error"]["code"] == (
        "LLM_PROVIDER_CHANGED_DURING_REFRESH"
    )
    stored = load_provider_store(store_path).providers[0]
    assert stored == changed


def test_refresh_does_not_hold_provider_lock_until_fetch_finishes(
    api, store_path, monkeypatch
):
    _create(api)
    mutation_started = Event()
    mutation_finished = Event()
    mutation_result = {}

    def update_during_fetch():
        mutation_started.set()
        mutation_result["response"] = api.put(
            "/llm/providers/deepseek",
            json={"name": "Concurrent edit"},
        )
        mutation_finished.set()

    def fetch_and_start_update(_config):
        mutation = Thread(target=update_during_fetch)
        mutation.start()
        assert mutation_started.wait(1)
        assert mutation_finished.wait(1)
        mutation.join(1)
        return [{"id": "deepseek-chat", "owned_by": "deepseek"}]

    monkeypatch.setattr(llm_routes, "fetch_models", fetch_and_start_update)

    response = api.post("/llm/providers/deepseek/models/refresh")

    assert_status(response, 200)
    assert mutation_finished.wait(1)
    assert mutation_result["response"].status_code == 200
    stored = load_provider_store(store_path).providers[0]
    assert stored.name == "Concurrent edit"


@pytest.mark.parametrize("action", ["refresh", "detect"])
def test_refresh_models_returns_not_found_if_provider_deleted_during_fetch(
    api, store_path, monkeypatch, action
):
    _create(api)

    def fetch_and_delete(_config):
        save_provider_store(ProviderStore())
        return [{"id": "deepseek-chat", "owned_by": "deepseek"}]

    monkeypatch.setattr(llm_routes, "fetch_models", fetch_and_delete)

    response = api.post(f"/llm/providers/deepseek/models/{action}")

    assert_status(response, 404)
    assert response.json()["error"]["code"] == "LLM_PROVIDER_NOT_FOUND"
    assert load_provider_store(store_path).providers == []


def test_chat_completion_preserves_existing_base_url_joining(monkeypatch):
    seen = _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={
                "model": "test-model",
                "choices": [{"message": {"content": "ok"}}],
            },
        ),
    )
    llm_client.chat_completion(
        [],
        LLMConfig(
            base_url="https://api.example.com/v1/",
            api_key=API_KEY,
            model="test-model",
        ),
    )

    assert str(seen[0].url) == "https://api.example.com/v1/chat/completions"


def test_async_stream_chat_completion_yields_public_text_deltas(monkeypatch) -> None:
    seen = _install_async_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=(
                b'data: {"model":"test-model","choices":[{"delta":{"content":"first "},"finish_reason":null}]}\n\n'
                b'data: {"model":"test-model","choices":[{"delta":{"content":"second"},"finish_reason":"stop"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        ),
    )

    async def scenario() -> list[dict[str, object]]:
        return [
            event
            async for event in llm_client.async_stream_chat_completion(
                [{"role": "user", "content": "stream a public answer"}],
                _provider_config(),
            )
        ]

    events = asyncio.run(scenario())

    assert events == [
        {"type": "text_delta", "delta": "first "},
        {"type": "text_delta", "delta": "second"},
        {"type": "done", "finish_reason": "stop", "model": "test-model"},
    ]
    assert json.loads(seen[0].content)["stream"] is True


def test_async_stream_chat_completion_assembles_split_typed_tool_call(monkeypatch) -> None:
    _install_async_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=(
                b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-1","type":"function","function":{"name":"inspect_node","arguments":"{\\"node_ref\\":\\""}}]},"finish_reason":null}]}\n\n'
                b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"model:ols_1\\"}"}}]},"finish_reason":"tool_calls"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        ),
    )

    async def scenario() -> list[dict[str, object]]:
        return [
            event
            async for event in llm_client.async_stream_chat_completion(
                [{"role": "user", "content": "inspect the selected node"}],
                _provider_config(),
                tools=[{"type": "function", "function": {"name": "inspect_node"}}],
            )
        ]

    assert asyncio.run(scenario()) == [
            {"type": "provider_activity", "public": True, "tool_id": "inspect_node"},
            {"type": "provider_activity", "public": True, "tool_id": "inspect_node"},
        {
            "type": "tool_call",
            "tool_call": {
                "tool_call_id": "call-1",
                "tool_id": "inspect_node",
                "arguments": {"node_ref": "model:ols_1"},
            },
        },
        {"type": "done", "finish_reason": "tool_calls", "model": "test-model"},
    ]


def test_async_stream_classifies_complete_invalid_tool_arguments(monkeypatch) -> None:
    """Malformed completed arguments are a correctable tool contract, not transport loss."""

    _install_async_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=(
                b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-bad","function":{"name":"submit_notebook_option_batch","arguments":"{\\"options\\":[}"}}]},"finish_reason":"tool_calls"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        ),
    )

    async def scenario() -> None:
        with pytest.raises(llm_client.LLMToolCallArgumentsError):
            async for _event in llm_client.async_stream_chat_completion(
                [{"role": "user", "content": "submit"}],
                _provider_config(),
                tools=[
                    {
                        "type": "function",
                        "function": {"name": "submit_notebook_option_batch"},
                    }
                ],
            ):
                pass

    asyncio.run(scenario())


def test_openai_adapter_exposes_invalid_tool_arguments_without_replay(monkeypatch) -> None:
    """The planner can correct invalid JSON while the adapter preserves attempt one."""

    attempts = 0

    async def fake_stream(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise llm_client.LLMToolCallArgumentsError(
            "LLM provider returned invalid tool-call arguments"
        )
        yield

    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)

    events = asyncio.run(_adapter_events('plan', tool='submit_notebook_option_batch'))
    assert attempts == 1
    assert events[-1].error == "provider_tool_arguments_invalid"


def test_async_stream_chat_completion_forwards_safe_model_request_config(monkeypatch) -> None:
    seen = _install_async_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=(
                b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-1","function":{"name":"submit_notebook_option_batch","arguments":"{}"}}]},"finish_reason":"tool_calls"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        ),
    )

    async def scenario() -> list[dict[str, object]]:
        return [
            event
            async for event in llm_client.async_stream_chat_completion(
                [{"role": "user", "content": "submit"}],
                _provider_config(),
                tools=[{"type": "function", "function": {"name": "submit_notebook_option_batch"}}],
                model_config={
                    "tool_choice": {
                        "type": "function",
                        "function": {"name": "submit_notebook_option_batch"},
                    },
                    "thinking": {"type": "disabled"},
                    "max_tokens": 4096,
                },
            )
        ]

    asyncio.run(scenario())
    payload = json.loads(seen[0].content)
    assert payload["tool_choice"] == {
        "type": "function",
        "function": {"name": "submit_notebook_option_batch"},
    }
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["max_tokens"] == 4096


def test_openai_adapter_retries_after_private_reasoning_only(monkeypatch) -> None:
    attempts = 0

    async def fake_stream(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        yield {"type": "provider_activity"}
        if attempts == 1:
            raise llm_client.LLMUpstreamError("stream ended without completion")
        yield {"type": "done", "finish_reason": "stop", "model": "deepseek-chat"}

    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)

    events = asyncio.run(_adapter_events('plan', model='deepseek-chat'))
    assert attempts == 2
    assert events[-1].type == "done"


def test_openai_adapter_does_not_retry_after_partial_tool_call_activity(monkeypatch) -> None:
    seen = _install_async_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=(
                b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-1","function":{"name":"submit_notebook_option_batch","arguments":"{\\"options\\":"}}]},"finish_reason":null}]}\n\n'
            ),
        ),
    )

    events = asyncio.run(_adapter_events('submit', base_url='https://api.example.com/v1'))
    assert len(seen) == 1
    assert events[-1].type == "error"


def test_openai_adapter_retries_a_typed_agent_request_that_failed_before_any_output(monkeypatch) -> None:
    """A provider cannot act -- tools run only after Workbench receives the call --
    so a typed request that failed before any output is sent again, and each
    retry stays on the record as an event."""

    attempts = 0

    async def fake_stream(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise llm_client.LLMUpstreamError("temporary outage", upstream_status=503 if attempts == 1 else None)
        yield {"type": "done", "finish_reason": "stop", "model": "test-model"}

    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)

    events = asyncio.run(_adapter_events('propose an analysis', tool='propose_operation'))
    assert attempts == 3
    assert [(event.type, event.error) for event in events] == [
        ("retry", "LLMUpstreamError:upstream_503"),
        ("retry", "LLMUpstreamError"),
        ("done", None),
    ]


def test_openai_adapter_gives_up_after_two_retries(monkeypatch) -> None:
    attempts = 0

    async def fake_stream(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise llm_client.LLMUpstreamError("outage")
        yield  # pragma: no cover

    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)

    events = asyncio.run(_adapter_events('x'))
    assert attempts == 3
    assert [event.type for event in events] == ["retry", "retry", "error"]


def test_openai_adapter_never_retries_an_authentication_rejection(monkeypatch) -> None:
    attempts = 0

    async def fake_stream(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise llm_client.LLMUpstreamError("unauthorized", upstream_status=401)
        yield  # pragma: no cover

    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)

    events = asyncio.run(_adapter_events('x'))
    assert attempts == 1
    assert events[-1].error == "LLMUpstreamError:upstream_401"


def test_openai_adapter_retries_transient_provider_status_before_failing(monkeypatch) -> None:
    attempts = 0

    async def fake_stream(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise llm_client.LLMUpstreamError("temporary outage", upstream_status=503)
        yield {"type": "done", "finish_reason": "stop", "model": "test-model"}

    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)

    events = asyncio.run(_adapter_events('plan'))
    assert attempts == 2
    assert events[-1].type == "done"


def test_openai_adapter_preserves_complete_non_object_tool_json_failure(monkeypatch) -> None:
    """A completed malformed tool call is not hidden by a second provider turn."""

    responses = iter(
        [
            httpx.Response(
                200,
                content=(
                    b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-bad","function":{"name":"submit_notebook_option_batch","arguments":"[]"}}]},"finish_reason":"tool_calls"}]}'
                    b"\n\n"
                ),
            ),
        ]
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return next(responses)

    monkeypatch.setattr(
        llm_client,
        "_async_client_factory",
        lambda config: httpx.AsyncClient(
            transport=httpx.MockTransport(handler), timeout=config.timeout_s
        ),
    )

    events = asyncio.run(_adapter_events('submit', base_url='https://api.example.com/v1'))
    assert len(seen) == 1
    assert [event.type for event in events] == ["error"]
    assert events[0].error == "provider_tool_arguments_invalid"


def test_openai_adapter_abandons_a_no_progress_stream_and_sends_at_most_two_fresh_requests(monkeypatch) -> None:
    """v1.9.1 (approved 2026-10-23): a stalled stream is still abandoned at the idle
    bound, never waited on; a fresh request follows, at most twice per turn."""
    attempts = 0

    async def fake_stream(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(0.05)
        yield {"type": "done", "finish_reason": "stop", "model": "deepseek-v4-flash"}

    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)

    async def scenario():
        adapter = OpenAICompatibleModelAdapter(
            LLMConfig(
                base_url="https://api.deepseek.com",
                api_key=API_KEY,
                model="deepseek-v4-flash",
            ),
            idle_timeout_s=0.01,
        )
        adapter.stall_retry_delays_s = (0.0, 0.0)
        return [
            event
            async for event in adapter.stream(
                ModelRequest(messages=[{"role": "user", "content": "plan"}])
            )
        ]

    events = asyncio.run(scenario())
    assert attempts == 3
    assert [event.type for event in events] == ["retry", "retry", "error"]
    assert events[-1].error == "provider_no_progress"


@pytest.mark.parametrize("base_url,override", [
    ("https://api.example.com/v1", 1.0),
    ("https://integrate.api.nvidia.com/v1", None),
])
def test_openai_adapter_abort_event_interrupts_a_hung_provider_stream(monkeypatch, base_url, override) -> None:
    started = asyncio.Event()

    async def fake_stream(*_args, **_kwargs):
        started.set()
        await asyncio.Event().wait()
        yield {"type": "done", "finish_reason": "stop", "model": "test-model"}

    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)

    async def scenario():
        abort_event = asyncio.Event()
        adapter = OpenAICompatibleModelAdapter(
            LLMConfig(
                base_url=base_url,
                api_key=API_KEY,
                model="test-model",
                timeout_s=300.0,
            ),
            **({"idle_timeout_s": override} if override is not None else {}),
        )

        async def collect():
            return [
                event
                async for event in adapter.stream(
                    ModelRequest(
                        messages=[{"role": "user", "content": "cancel"}],
                        abort_event=abort_event,
                    )
                )
            ]

        task = asyncio.create_task(collect())
        await started.wait()
        abort_event.set()
        return await asyncio.wait_for(task, timeout=0.1)

    events = asyncio.run(scenario())
    assert events[-1].type == "error"
    assert events[-1].error == "aborted"


def test_deepseek_v4_adapter_does_not_advertise_named_tool_choice() -> None:
    adapter = OpenAICompatibleModelAdapter(
        LLMConfig(
            base_url="https://api.deepseek.com",
            api_key=API_KEY,
            model="deepseek-v4-flash",
            provider_name="DeepSeek",
        )
    )

    assert adapter.supports_named_tool_choice() is False
    assert adapter.planning_request_config() == {
        "thinking": {"type": "disabled"},
        "max_tokens": 8192,
    }


def test_nvidia_ultra_adapter_does_not_force_the_tool_grammar() -> None:
    adapter = OpenAICompatibleModelAdapter(_nvidia_config())

    assert adapter.supports_named_tool_choice() is False


def test_deepseek_v4_behind_a_gateway_is_recognised_and_thinks_by_default() -> None:
    """Magpie/WorkBuddy serves V4 under a vendor-prefixed id and answers without thinking unless asked."""
    from workbench.llm.client import _chat_request_payload, is_deepseek_v4

    gateway = LLMConfig(base_url="http://127.0.0.1:3425/v1", api_key=API_KEY,
                        model="workbuddy-ai/deepseek-v4.1-flash", provider_name="Magpie · WorkBuddy AI")
    official = LLMConfig(base_url="https://api.deepseek.com", api_key=API_KEY, model="deepseek-flash", provider_name="DeepSeek")
    other = _provider_config(base_url='https://api.example.test', model='gpt-4.1')
    assert is_deepseek_v4(gateway) and is_deepseek_v4(official) and not is_deepseek_v4(other)
    messages = [{"role": "user", "content": "hi"}]
    assert _chat_request_payload(messages, gateway, None)["reasoning_effort"] == "high"
    assert _chat_request_payload(messages, official, None)["reasoning_effort"] == "high"
    assert "reasoning_effort" not in _chat_request_payload(messages, other, None)
    bounded = _chat_request_payload(messages, gateway, None, model_config=OpenAICompatibleModelAdapter(gateway).planning_request_config())
    # No thinking is stated only as thinking=disabled: the gateway thinks whenever reasoning_effort is present.
    assert bounded["thinking"] == {"type": "disabled"} and "reasoning_effort" not in bounded


def test_probe_uses_models_endpoint_and_never_chat_completion(
    api, store_path, monkeypatch
):
    _create(api)
    seen = _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(200, json={"data": []}),
    )

    def fail_chat(*_args, **_kwargs):
        raise AssertionError("probe must not call chat_completion")

    monkeypatch.setattr(llm_routes, "chat_completion", fail_chat)

    response = api.post("/llm/providers/deepseek/probe")

    assert_status(response, 200)
    assert str(seen[0].url) == "https://api.deepseek.com/v1/models"
    assert "api_key" not in response.json()


def test_fetch_models_invalid_timeout_is_sanitized(monkeypatch):
    def invalid_timeout_factory(config):
        assert config.timeout_s != config.timeout_s
        raise ValueError("invalid timeout detail")

    monkeypatch.setattr(llm_client, "_client_factory", invalid_timeout_factory)
    config = _provider_config(timeout_s=float('nan'))

    with pytest.raises(LLMUpstreamError) as exc_info:
        llm_client.fetch_models(config)

    assert str(exc_info.value) == "LLM provider request failed: ValueError"
    assert "invalid timeout detail" not in str(exc_info.value)


def test_fetch_models_upstream_error_does_not_include_encoded_or_escaped_api_key(
    monkeypatch,
):
    api_key = "sk-secret/key?value"
    body = (
        '{"error":"Bearer sk-secret%2Fkey%3Fvalue; '
        'escaped Bearer sk-secret\\/key?value"}'
    )
    _install_upstream(monkeypatch, lambda request: httpx.Response(500, text=body))
    config = LLMConfig(
        base_url="https://api.example.com/v1",
        api_key=api_key,
        model="test-model",
    )

    with pytest.raises(LLMUpstreamError) as exc_info:
        llm_client.fetch_models(config)

    assert str(exc_info.value) == "LLM provider returned an error: 500"
    assert "sk-secret%2Fkey%3Fvalue" not in str(exc_info.value)
    assert "sk-secret\\/key?value" not in str(exc_info.value)


def test_probe_releases_provider_lock_and_rechecks_deleted_provider(
    api, store_path, monkeypatch
):
    _create(api)
    fetch_started = Event()
    release_fetch = Event()
    mutation_started = Event()
    mutation_finished = Event()
    probe_result = {}
    mutation_result = {}

    def fetch_and_block(_config):
        fetch_started.set()
        assert release_fetch.wait(1)
        return []

    def delete_provider():
        mutation_started.set()
        mutation_result["response"] = api.delete("/llm/providers/deepseek")
        mutation_finished.set()

    monkeypatch.setattr(llm_routes, "fetch_models", fetch_and_block)

    probe = Thread(
        target=lambda: probe_result.setdefault(
            "response", api.post("/llm/providers/deepseek/probe")
        )
    )
    probe.start()
    assert fetch_started.wait(1)

    mutation = Thread(target=delete_provider)
    mutation.start()
    assert mutation_started.wait(1)
    assert mutation_finished.wait(1)
    assert mutation_result["response"].status_code == 200

    release_fetch.set()
    probe.join(1)
    mutation.join(1)

    assert probe_result["response"].status_code == 404
    assert probe_result["response"].json()["error"]["code"] == "LLM_PROVIDER_NOT_FOUND"
    assert load_provider_store(store_path).providers == []


def test_probe_returns_conflict_if_provider_changes_during_fetch(
    api, store_path, monkeypatch
):
    _create(api)

    def fetch_and_update(_config):
        save_provider_store(
            ProviderStore(
                active_provider_id="deepseek",
                providers=[
                    ProviderRecord(
                        id="deepseek",
                        name="Changed DeepSeek",
                        base_url="https://api.deepseek.com/v1",
                        model="deepseek-chat",
                        api_key=API_KEY,
                    )
                ],
            )
        )
        return []

    monkeypatch.setattr(llm_routes, "fetch_models", fetch_and_update)

    response = api.post("/llm/providers/deepseek/probe")

    assert_status(response, 409)
    assert response.json()["error"]["code"] == "LLM_PROVIDER_CONFLICT"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"error": "bad key"}),
        httpx.Response(500, text="upstream failure"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"data": [{"owned_by": "missing id"}]}),
        httpx.Response(200, json={"data": [{"id": ""}]}),
    ],
)
def test_fetch_models_sanitizes_upstream_failures(response, monkeypatch):
    _install_upstream(monkeypatch, lambda request: response)
    config = _provider_config()

    with pytest.raises(LLMUpstreamError) as exc_info:
        llm_client.fetch_models(config)

    assert API_KEY not in str(exc_info.value)


def test_fetch_models_rejects_whitespace_model_ids(monkeypatch):
    _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(200, json={"data": [{"id": " \t"}]}),
    )
    config = _provider_config()

    with pytest.raises(LLMUpstreamError) as exc_info:
        llm_client.fetch_models(config)

    assert str(exc_info.value) == (
        "LLM provider returned an unexpected models response shape"
    )


def test_fetch_models_allows_missing_owned_by(monkeypatch):
    _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={"data": [{"id": "deepseek-chat"}]},
        ),
    )
    config = _provider_config()

    assert llm_client.fetch_models(config) == [
        {"id": "deepseek-chat", "owned_by": ""}
    ]


def test_refresh_models_preserves_operator_marked_vision_capability(
    api, store_path, monkeypatch
):
    """v1.7 G2: supports_vision is operator metadata, not upstream's.

    A model refresh must not silently un-mark a vision-capable model — that
    would quietly disable the chart-image opt-in with no visible cause.
    """
    _create(api)
    save_provider_store(
        ProviderStore(
            active_provider_id="deepseek",
            providers=[
                ProviderRecord(
                    id="deepseek",
                    name="DeepSeek",
                    base_url="https://api.deepseek.com/v1",
                    model="deepseek-chat",
                    api_key=API_KEY,
                    models=[
                        ModelRecord("DeepSeek Chat", "deepseek-chat", 128000, False, True),
                    ],
                )
            ],
        ),
        store_path,
    )
    _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200, json={"data": [{"id": "deepseek-chat", "owned_by": "deepseek"}]}
        ),
    )

    response = api.post("/llm/providers/deepseek/models/refresh")

    assert_status(response, 200)
    models = response.json()["models"]
    assert models[0]["request_model"] == "deepseek-chat"
    assert models[0]["supports_vision"] is True

    # a model the operator never marked stays text-only by default
    _install_upstream(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "deepseek-chat", "owned_by": "deepseek"},
                    {"id": "brand-new-model", "owned_by": "deepseek"},
                ]
            },
        ),
    )
    refreshed = api.post("/llm/providers/deepseek/models/refresh").json()["models"]
    by_id = {m["request_model"]: m for m in refreshed}
    assert by_id["deepseek-chat"]["supports_vision"] is True
    assert by_id["brand-new-model"]["supports_vision"] is False


def test_a_silent_stream_is_given_up_after_thirty_seconds_not_the_whole_timeout() -> None:
    config = _provider_config(base_url='https://api.example.test', model='m', timeout_s=60.0)
    timeout = llm_client._stream_timeout(config)
    assert timeout.read == 30.0
    assert timeout.connect == 60.0  # a slow TLS handshake is not a dead stream
    assert timeout.write == 60.0
    short = _provider_config(base_url='https://api.example.test', model='m', timeout_s=15.0)
    assert llm_client._stream_timeout(short).read == 15.0


@pytest.mark.parametrize("seconds", [15.0, 300.0])
def test_nvidia_stream_honors_the_configured_queue_wait(monkeypatch, seconds) -> None:
    config = _nvidia_config(model='nvidia/nemotron-3.5-super-vl-120b-a12b', timeout_s=seconds)
    observed = []

    def upstream(request):
        observed.append(request.extensions["timeout"])
        assert request.extensions["timeout"]["read"] == seconds
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=(
            'data: {"choices":[{"delta":{"content":"OK"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":4,"completion_tokens":1}}\n\n'
            'data: [DONE]\n\n'))

    monkeypatch.setattr(llm_client, "_async_client_factory", lambda _: httpx.AsyncClient(transport=httpx.MockTransport(upstream)))

    async def run():
        return [event async for event in llm_client.async_stream_chat_completion(
            [{"role": "user", "content": "Reply OK."}], config)]

    events = asyncio.run(run())
    assert len(observed) == 1
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize("host,seconds,override,expected", [
    ("integrate.api.nvidia.com", 300.0, None, 300.0),
    ("integrate.api.nvidia.com", 15.0, None, 15.0),
    ("integrate.api.nvidia.com", 300.0, 7.0, 7.0),
    ("api.example.test", 300.0, None, 90.0),
])
def test_agent_queue_wait_matches_provider_policy(monkeypatch, host, seconds, override, expected):
    from workbench.agent import model as agent_model

    waits = []

    async def upstream(*args, **kwargs):
        yield {"type": "done", "finish_reason": "stop", "model": "test"}

    original_next = agent_model._next_stream_item_or_signal

    async def observe_next(stream, abort_event, timeout, metering=None):
        waits.append(timeout)
        return await original_next(stream, abort_event, timeout, metering)

    monkeypatch.setattr(agent_model, "async_stream_chat_completion", upstream)
    monkeypatch.setattr(agent_model, "_next_stream_item_or_signal", observe_next)
    adapter = OpenAICompatibleModelAdapter(
        LLMConfig(base_url=f"https://{host}/v1", api_key=API_KEY, model="test", timeout_s=seconds),
        **({"idle_timeout_s": override} if override is not None else {}),
    )

    async def run():
        return [event async for event in adapter.stream(
            ModelRequest(messages=[{"role": "user", "content": "Hi"}]))]

    assert asyncio.run(run())[-1].type == "done"
    assert waits and set(waits) == {expected}


def test_the_provider_connection_is_closed_when_the_answer_completes(monkeypatch) -> None:
    """Found by the chaos evaluation: the stream generator stopped at its
    ``done`` event inside ``client.stream(...)``, so the response and client
    were closed only when garbage collection finalized it -- in another task,
    raising "generator didn't stop after athrow()" -- one connection held per
    turn until then."""

    closed: list[bool] = []

    class TrackedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"answer"},"finish_reason":null}]}\n\n'
            yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            yield b"data: [DONE]\n\n"

        async def aclose(self) -> None:
            closed.append(True)

    _install_async_upstream(monkeypatch, lambda request: httpx.Response(200, stream=TrackedStream()))

    async def scenario():
        adapter = OpenAICompatibleModelAdapter(
            _provider_config()
        )
        # Consume as AgentCore does: stop reading at ``done``.
        async for event in adapter.stream(ModelRequest(messages=[{"role": "user", "content": "q"}])):
            if event.type == "done":
                break
        return list(closed)

    assert asyncio.run(scenario()) == [True]


def test_the_run_can_choose_the_v4_effort(monkeypatch) -> None:
    import pytest
    from workbench.llm.client import LLMUpstreamError, _chat_request_payload

    gateway = LLMConfig(base_url="http://127.0.0.1:3425/v1", api_key=API_KEY, model="workbuddy-ai/deepseek-v4.1-flash")
    messages = [{"role": "user", "content": "hi"}]
    monkeypatch.setenv("WORKBENCH_REASONING_EFFORT", "max")
    assert _chat_request_payload(messages, gateway, None)["reasoning_effort"] == "max"
    monkeypatch.setenv("WORKBENCH_REASONING_EFFORT", "none")
    weak = _chat_request_payload(messages, gateway, None)
    assert weak["thinking"] == {"type": "disabled"} and "reasoning_effort" not in weak
    # A bounded request keeps its own setting whatever the run chose.
    assert _chat_request_payload(messages, gateway, None, model_config={"thinking": {"type": "disabled"}})["thinking"] == {"type": "disabled"}
    monkeypatch.setenv("WORKBENCH_REASONING_EFFORT", "extreme")
    with pytest.raises(LLMUpstreamError):
        _chat_request_payload(messages, gateway, None)


@pytest.fixture
def nvidia_finish_before_usage_raw():
    """Verbatim response of the one stopped 2026-10-28 request; no request/API key."""
    from pathlib import Path
    return (Path(__file__).parent / 'fixtures/llm/nvidia_ultra_finish_before_usage.sse').read_bytes()


@pytest.mark.parametrize("route", ["default", "new", "declared"])
@pytest.mark.parametrize('done_marker', [True, False])
def test_metered_stream_reads_usage_before_emitting_completed_tools(monkeypatch, nvidia_finish_before_usage_raw, done_marker, route):
    usage = {'prompt_tokens': 20000, 'completion_tokens': 200}
    consumed = []
    closed = []
    class ProviderStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield nvidia_finish_before_usage_raw
            consumed.append('usage')
            yield ('data: ' + json.dumps({'id': 'tail-id', 'choices': [], 'usage': usage}) + '\n\n').encode()
            if done_marker:
                consumed.append('DONE')
                yield b'data: [DONE]\n\n'
        async def aclose(self):
            closed.append(True)
    seen = _install_async_upstream(monkeypatch, lambda request: httpx.Response(200,
        headers={'content-type': 'text/event-stream'}, stream=ProviderStream()))
    config = (_provider_config("https://example.test/v1", "alternate", stream_usage=True)
              if route == "declared" else _nvidia_config("future-model") if route == "new" else _nvidia_config())
    async def scenario():
        events = []
        stream = llm_client.async_stream_chat_completion([{'role': 'user', 'content': 'offline'}], config)
        async for event in stream:
            if event['type'] in {'tool_call', 'done'}:
                assert consumed and closed, 'completion escaped before usage tail was consumed and HTTP stream closed'
            events.append(event)
            if event['type'] == 'done':
                await stream.aclose()
                break
        return events
    events = asyncio.run(scenario())
    assert len(seen) == 1 and closed == [True]
    assert json.loads(seen[0].content)['stream_options'] == {'include_usage': True}
    assert len([event for event in events if event['type'] == 'tool_call']) == 1
    [done] = [event for event in events if event['type'] == 'done']
    assert done['usage'] == usage and done['finish_reason'] == 'tool_calls'
    assert done['provider_request_id'] == 'tail-id'


@pytest.mark.parametrize('tail', ['missing_usage', 'timeout', 'cancel', 'deadline', 'line_bound', 'invalid', 'changed'])
def test_nvidia_finish_without_completed_usage_tail_never_emits_done(monkeypatch, nvidia_finish_before_usage_raw, tail):
    closed = []
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield nvidia_finish_before_usage_raw
            if tail in ('changed', 'invalid'):
                if tail == 'changed':
                    yield b'data: {"choices":[],"usage":{"prompt_tokens":2,"completion_tokens":1}}\n\n'
                tokens = 3 if tail == 'changed' else True
                yield ('data: ' + json.dumps(dict(choices=[], usage=dict(prompt_tokens=tokens, completion_tokens=1))) + '\n\n').encode()
            if tail == 'timeout':
                raise httpx.ReadTimeout('tail interrupted')
            if tail == 'cancel':
                raise asyncio.CancelledError()
            if tail == 'deadline':
                await asyncio.Event().wait()
            if tail == 'line_bound':
                for _ in range(257):
                    yield b': keep-alive\n'
        async def aclose(self):
            closed.append(True)
    _install_async_upstream(monkeypatch, lambda request: httpx.Response(200,
        headers={'content-type': 'text/event-stream'}, stream=BrokenStream()))
    config = _nvidia_config()
    if tail == 'deadline':
        from dataclasses import replace
        config = replace(config, timeout_s=0.01)
    events = []
    async def scenario():
        with pytest.raises(asyncio.CancelledError if tail == 'cancel' else LLMUpstreamError):
            async for event in llm_client.async_stream_chat_completion([{'role': 'user', 'content': 'offline'}], config):
                events.append(event)
    asyncio.run(scenario())
    assert closed == [True] and not any(e['type'] in {'tool_call', 'done'} for e in events)


@pytest.mark.parametrize('host,model,stream,include_usage', [
    ('https://integrate.api.nvidia.com/v1', 'nvidia/nemotron-3-ultra-550b-a55b', True, True),
    ('https://integrate.api.nvidia.com/v1', 'nvidia/nemotron-3-ultra-550b-a55b', False, False),
    ('https://integrate.api.nvidia.com/v1', 'nvidia/nemotron-3.5-super-vl-120b-a12b', True, True),
    ('https://api.example.com/v1', 'nvidia/nemotron-3-ultra-550b-a55b', True, False),
    ('https://integrate.api.nvidia.com/wrong', 'nvidia/nemotron-3-ultra-550b-a55b', True, False),
])
def test_stream_usage_depends_on_endpoint_and_streaming(monkeypatch, host, model, stream, include_usage):
    config = LLMConfig(base_url=host, api_key=API_KEY, model=model)
    payload = llm_client._chat_request_payload([{'role': 'user', 'content': 'offline'}], config, None, stream=stream)
    if include_usage:
        assert payload.get('stream_options') == {'include_usage': True}
    else:
        assert 'stream_options' not in payload


def test_undeclared_endpoint_keeps_completion_without_usage(monkeypatch):
    _install_async_upstream(monkeypatch, lambda request: httpx.Response(200,
        headers={'content-type': 'text/event-stream'}, content=(
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n')))
    config = _provider_config('https://example.test/v1', 'nvidia/nemotron-3.5-super-vl-120b-a12b')
    async def scenario():
        return [event async for event in llm_client.async_stream_chat_completion(
            [{'role': 'user', 'content': 'offline'}], config)]
    assert asyncio.run(scenario()) == [{'type': 'done', 'finish_reason': 'stop', 'model': config.model}]


def test_nvidia_usage_before_finish_cannot_certify_final_usage(monkeypatch, nvidia_finish_before_usage_raw):
    early_usage = b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":1}}\n\n'
    _install_async_upstream(monkeypatch, lambda request: httpx.Response(200,
        headers={'content-type': 'text/event-stream'}, content=early_usage + nvidia_finish_before_usage_raw))
    config = _nvidia_config()
    events = []
    async def scenario():
        with pytest.raises(LLMUpstreamError, match='valid token usage'):
            async for event in llm_client.async_stream_chat_completion([{'role': 'user', 'content': 'offline'}], config):
                events.append(event)
    asyncio.run(scenario())
    assert not any(event['type'] in {'tool_call', 'done'} for event in events)


@pytest.mark.parametrize("effort,expected", [("none", 8192), ("medium", 32768), ("high", 32768)])
@pytest.mark.parametrize("explicit", [None, 512, 4096, 65536])
def test_ultra_default_output_cap_is_explicit_and_preserves_caller_limits(monkeypatch, effort, expected, explicit):
    monkeypatch.delenv("WORKBENCH_REASONING_EFFORT", raising=False)
    config = _nvidia_config(reasoning_efforts=('none', 'medium', 'high'), reasoning_effort=effort)
    controls = {"max_tokens": explicit} if explicit is not None else None
    payload = llm_client._chat_request_payload([{"role": "user", "content": "offline"}], config, None, model_config=controls)
    assert payload["max_tokens"] == (expected if explicit is None else explicit)
    overridden = llm_client._chat_request_payload([], config, None, model_config={"reasoning_effort": "none"})
    assert overridden["max_tokens"] == 8192


@pytest.mark.parametrize("base_url,model", [
    ("https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-super-vl-120b-a12b"),
    ("https://api.example.com/v1", "nvidia/nemotron-3-ultra-550b-a55b"),
    ("https://integrate.api.nvidia.com/wrong", "nvidia/nemotron-3-ultra-550b-a55b"),
])
def test_ultra_output_cap_does_not_change_other_routes(monkeypatch, base_url, model):
    monkeypatch.delenv("WORKBENCH_REASONING_EFFORT", raising=False)
    config = LLMConfig(base_url=base_url, api_key=API_KEY, model=model)
    assert "max_tokens" not in llm_client._chat_request_payload([], config, None)


@pytest.mark.parametrize("kind", ["text", "tool", "reasoning"])
def test_ultra_continuous_whitespace_does_not_extend_meaningful_idle_timeout(monkeypatch, kind):
    attempts, closed, sent = [], [], []
    class WhitespaceStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            def frame(delta, finish=None):
                return ("data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": finish}]}) + "\n\n").encode()
            yield frame({"content": "Let me fix the JSON."})
            if kind == "tool":
                yield frame({"tool_calls": [{"index": 0, "id": "call-1", "function": {"name": "inspect_node", "arguments": "{"}}]})
            for _ in range(100):
                await asyncio.sleep(0.002)
                delta = ({"content": " \n\t"} if kind == "text" else
                         {"reasoning_content": " \n\t"} if kind == "reasoning" else
                         {"tool_calls": [{"index": 0, "function": {"arguments": "   "}}]})
                sent.append(delta)
                yield frame(delta)
            if kind == "tool":
                yield frame({"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]}, "tool_calls")
            else:
                yield frame({}, "stop")
            yield b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":10}}\n\n'
            yield b'data: [DONE]\n\n'
        async def aclose(self):
            closed.append(True)
    def handler(request):
        attempts.append(request)
        return httpx.Response(200, stream=WhitespaceStream())
    _install_async_upstream(monkeypatch, handler)
    async def scenario():
        config = _nvidia_config()
        adapter = OpenAICompatibleModelAdapter(config, idle_timeout_s=0.04)
        adapter.retry_delays_s = adapter.stall_retry_delays_s = (0.0, 0.0)
        return [event async for event in adapter.stream(ModelRequest(messages=[{"role": "user", "content": "offline"}]))]
    events = asyncio.run(scenario())
    assert len(attempts) == 1 and closed == [True]
    assert 0 < len(sent) < 100
    assert events[-1].type == "error" and events[-1].error == "provider_no_progress"
    assert not any(event.type in {"done", "retry", "tool_call_delta"} for event in events)
    if kind == "text":
        assert "".join(event.delta for event in events if event.type == "text_delta") == "Let me fix the JSON." + " \n\t" * len(sent)


@pytest.mark.parametrize("arguments", ['{"node_ref":', '{"node_ref":"model:ols_1"}'])
def test_ultra_length_reports_actual_usage_without_assembling_a_tool(monkeypatch, arguments):
    frame = ("data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call-1",
        "function": {"name": "inspect_node", "arguments": arguments}}]}, "finish_reason": "length"}]}) + "\n\n").encode()
    _install_async_upstream(monkeypatch, lambda request: httpx.Response(200, content=frame + (
        b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":8192}}\n\n'
        b'data: [DONE]\n\n')))
    config = _nvidia_config()
    async def scenario():
        adapter = OpenAICompatibleModelAdapter(config)
        return [event async for event in adapter.stream(ModelRequest(messages=[{"role": "user", "content": "offline"}]))]
    events = asyncio.run(scenario())
    assert [event.type for event in events if event.type != "activity"] == ["done"]
    assert events[-1].finish_reason == "length"
    assert events[-1].usage == {"prompt_tokens": 5, "completion_tokens": 8192}


@pytest.mark.parametrize("arguments", ['{"value":', '{"value":"original"}'])
def test_ultra_length_client_adapter_and_actual_core_stop_after_one_request(tmp_path, monkeypatch, arguments):
    from tests.test_agent_core_restart import Runtime, setup

    usage = {"prompt_tokens": 5, "completion_tokens": 8192}
    frame = ("data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call-a",
        "function": {"name": "save", "arguments": arguments}}]}, "finish_reason": "length"}]}) + "\n\n").encode()
    tail = ("data: " + json.dumps({"choices": [], "usage": usage}) + "\n\ndata: [DONE]\n\n").encode()
    requests = _install_async_upstream(monkeypatch, lambda request: httpx.Response(200, content=frame + tail))
    observed = []
    class ObservedAdapter(OpenAICompatibleModelAdapter):
        async def stream(self, request):
            async for event in super().stream(request):
                observed.append(event)
                yield event
    adapter = ObservedAdapter(_nvidia_config(timeout_s=5))
    core, _store, repository = setup(tmp_path, adapter, runtime=Runtime(tmp_path))
    asyncio.run(core.prompt("Save the result.", budget={"max_steps": 3, "timeout_s": 30}))
    messages = [entry.payload for entry in repository.get_branch("session-a")
                if entry.entry_type == "message" and entry.payload.get("role") == "assistant"]
    assert len(requests) == 1 and not (tmp_path / "effects.txt").exists()
    assert messages[-1]["stop_reason"] == "error" and messages[-1]["error"] == "provider_output_limit"
    assert [event.type for event in observed if event.type != "activity"] == ["done"]
    assert observed[-1].finish_reason == "length" and observed[-1].usage == usage


@pytest.mark.parametrize("model,expected", [("nvidia/nemotron-3-ultra-550b-a55b", "error"), ("other-model", "done")])
def test_only_exact_ultra_whitespace_is_not_idle_progress_but_always_disables_retry(monkeypatch, model, expected):
    calls, emitted = [], []
    async def fake_stream(*args, **kwargs):
        calls.append(True)
        for _ in range(100):
            await asyncio.sleep(0.002)
            emitted.append(" \n")
            yield {"type": "text_delta", "delta": " \n"}
        yield {"type": "done", "finish_reason": "stop"}
    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)
    async def scenario():
        adapter = OpenAICompatibleModelAdapter(_nvidia_config(model=model), idle_timeout_s=0.04)
        adapter.retry_delays_s = adapter.stall_retry_delays_s = (0.0, 0.0)
        return [e async for e in adapter.stream(ModelRequest(messages=[{"role": "user", "content": "offline"}]))]
    events = asyncio.run(scenario())
    assert len(calls) == 1 and events[-1].type == expected
    assert not any(e.type == "retry" for e in events)
    assert "".join(e.delta for e in events if e.type == "text_delta") == "".join(emitted)


def test_ultra_meaningful_tokens_refresh_idle_without_stripping_paragraph_whitespace(monkeypatch):
    parts = ["First paragraph", "\n\n  ", "Second paragraph", "  \n", "  code", "\n"]
    async def fake_stream(*args, **kwargs):
        for part in parts:
            await asyncio.sleep(0.008)
            yield {"type": "text_delta", "delta": part}
        yield {"type": "done", "finish_reason": "stop"}
    monkeypatch.setattr("workbench.agent.model.async_stream_chat_completion", fake_stream)
    async def scenario():
        adapter = OpenAICompatibleModelAdapter(_nvidia_config(), idle_timeout_s=0.04)
        return [e async for e in adapter.stream(ModelRequest(messages=[{"role": "user", "content": "offline"}]))]
    events = asyncio.run(scenario())
    assert events[-1].type == "done"
    assert "".join(e.delta for e in events if e.type == "text_delta") == "".join(parts)


def test_ultra_tool_code_whitespace_is_preserved_and_invalid_prefix_never_retries(monkeypatch):
    attempts = []
    expected = {"code": "if x:\n    pass\n"}
    class ToolStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            arguments = json.dumps(expected) if len(attempts) == 1 else "not-json"
            yield ("data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call-1",
                "function": {"name": "inspect_node", "arguments": arguments}}]}, "finish_reason": None}]}) + "\n\n").encode()
            if len(attempts) != 1:
                raise httpx.ReadError("offline disconnect after public malformed prefix")
            yield b'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\n\n'
            yield b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":10}}\n\n'
            yield b'data: [DONE]\n\n'
    def handler(request):
        attempts.append(request)
        return httpx.Response(200, stream=ToolStream())
    _install_async_upstream(monkeypatch, handler)
    async def scenario():
        adapter = OpenAICompatibleModelAdapter(_nvidia_config())
        adapter.retry_delays_s = (0.0, 0.0)
        request = ModelRequest(messages=[{"role": "user", "content": "offline"}])
        return ([e async for e in adapter.stream(request)], [e async for e in adapter.stream(request)])
    valid, invalid = asyncio.run(scenario())
    calls = [event for event in valid if event.type == "tool_call_delta"]
    assert len(calls) == 1 and calls[0].tool_call["arguments"] == expected and valid[-1].type == "done"
    assert len(attempts) == 2 and [e.type for e in invalid if e.type != "activity"] == ["error"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("case", ["duplicate", "overflow", "constant", "reused_id", "object", "conflict"])
def test_whole_tool_batch_has_one_meaning_before_any_dispatch(monkeypatch, stream, case):
    encoded = {"duplicate": r'{"a":[{"role":1,"\u0072ole":2}]}', "overflow": '{"role":1e700}',
               "constant": '{"role":NaN}'}.get(case, "{}")
    calls = [{"index": i, "id": f"c{i}", "function": {"name": "inspect_node", "arguments": args}}
             for i, args in enumerate(("{}", encoded))]
    if case == "reused_id":
        calls[1]["id"] = "c0"
    if case == "object":
        calls[1]["function"]["arguments"] = {"placeholder": 1}
    if case == "conflict" and stream:
        calls[1]["index"] = 0
    message = {"tool_calls": calls}
    body = json.dumps({"choices": [{"delta" if stream else "message": message, "finish_reason": "tool_calls"}]})
    body = body.replace('"placeholder": 1', '"secret": 1, "secret": 2')
    if case == "conflict" and not stream:
        body = body.replace('"id": "c1"', '"id": "c1", "id": "c2"')
    _install_async_upstream(monkeypatch, lambda _: httpx.Response(200, text=f"data: {body}\n\n" if stream else body))

    async def run():
        messages = [{"role": "user", "content": "offline"}]
        config = _provider_config()
        if not stream:
            return await llm_client.async_chat_completion(messages, config)
        async for event in llm_client.async_stream_chat_completion(messages, config):
            assert event["type"] != "tool_call", "Verify the entire batch before returning its first tool"

    with pytest.raises(LLMUpstreamError) as refused:
        asyncio.run(run())
    assert "secret" not in str(refused.value) and not refused.value.retryable


@pytest.mark.parametrize("route", ["https://one.invalid/v1", "https://another.invalid/v1"])
def test_metered_stream_reserves_finite_output_before_the_turn_expires(route):
    config = LLMConfig(base_url=route, api_key=API_KEY, model="offline", stream_usage=True)

    def payload(remaining, explicit=None):
        controls = {"max_tokens": explicit} if explicit is not None else {}
        controls["metered_output_limit"] = llm_client.metered_output_limit(remaining)
        return llm_client._chat_request_payload([], config, None, stream=True, model_config=controls)

    assert 0 < payload(10)["max_tokens"] < payload(180)["max_tokens"] < payload(600)["max_tokens"] <= 32768
    assert payload(180, 512)["max_tokens"] == 512
    assert payload(180, 32768)["max_tokens"] == payload(180)["max_tokens"]
    assert payload(180)["stream_options"] == {"include_usage": True}
    assert 0 < llm_client._chat_request_payload([], config, None, stream=True)["max_tokens"] <= 32768
    assert "max_tokens" not in llm_client._chat_request_payload([], config, None)
    plain = LLMConfig(base_url=route, api_key=API_KEY, model="offline")
    assert "max_tokens" not in llm_client._chat_request_payload([], plain, None, stream=True)


@pytest.mark.parametrize("failure,expected", [(httpx.ConnectError, 2), (httpx.ConnectTimeout, 2),
                                               (httpx.ReadError, 1), (httpx.WriteTimeout, 1)])
@pytest.mark.parametrize("metered", [True, False])
def test_metered_retry_requires_failure_before_send(monkeypatch, failure, expected, fail_connection, metered):
    attempts = []

    async def handler(request):
        attempts.append(request)
        await fail_connection(request, failure("offline", request=request), tls=True)

    _install_async_upstream(monkeypatch, handler)

    async def scenario():
        config = _provider_config("https://example.test/v1", "alternate", stream_usage=metered)
        adapter = OpenAICompatibleModelAdapter(config)
        adapter.retry_delays_s = (0.0,)
        request = ModelRequest(messages=[{"role": "user", "content": "offline"}])
        return [e.type async for e in adapter.stream(request)]
    events = asyncio.run(scenario())
    assert events[-1] == "error" and len(attempts) == expected
