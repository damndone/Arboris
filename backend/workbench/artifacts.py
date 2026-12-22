from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
from pathlib import Path
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

from . import __version__, native_io
from .domain import ArtifactRecord
from .artifact_index import artifact_index_transaction
from .predictive_research.schema import PayloadContractError, default_v1_prediction_registry

PACKAGE_VERSION_NAMES = (
    "fastapi",
    "uvicorn",
    "python-multipart",
    "pandas",
    "openpyxl",
    "pyarrow",
    "statsmodels",
    "arch",
    "scipy",
    "linearmodels",
    "scikit-learn",
    "imbalanced-learn",
    "matplotlib",
    "jinja2",
    "reportlab",
    "pyyaml",
    "typer",
)


@contextmanager
def durable_file(path: Path, *, binary: bool = False, require_identical: bool = False):
    """Publish a flushed file, optionally keeping an existing equal file without overwriting it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    handle = temp_path.open("xb" if binary else "x", encoding=None if binary else "utf-8")
    try:
        with handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        if require_identical:
            try:
                os.link(temp_path, path)
            except FileExistsError:
                if path.is_symlink() or not path.is_file() or sha256_file(path) != sha256_file(temp_path):
                    raise
            temp_path.unlink()
        else:
            temp_path.replace(path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    directory_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def write_text_durable(path: Path, text: str) -> None:
    with durable_file(path) as handle:
        handle.write(text)


def write_bytes_durable(path: Path, data: bytes) -> None:
    with durable_file(path, binary=True) as handle:
        handle.write(data)


def json_output_bytes(payload: Any) -> bytes:
    data = native_io.json_bytes(payload, indent=2, ensure_ascii=False)
    if data is not None and os.linesep == "\n":
        return data
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    return text.replace("\n", os.linesep).encode("utf-8")


def write_json(path: Path, payload: Any) -> None:
    write_bytes_durable(path, json_output_bytes(payload))


def initialize_artifact_index(run_root: Path) -> None:
    """Create the empty artifact index for a newly-owned run boundary."""

    write_json(run_root / "artifacts_index.json", {"schema_version": 1, "artifacts": []})


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


_SAMPLE_LIST_CLOSE = "\n    ]"


def _without_sample_list(text: str, key: str, following: str) -> str | None:
    """``text`` minus the ``analysis_sample[key]`` list, or None if the layout is not the writer's.

    In the writer's indent-2 layout a raw newline only occurs between tokens, so the opening
    line is the top-level key and the first four-space ``]`` line closes the list.
    """
    opening = f'\n  "analysis_sample": {{\n    "{key}": ['
    start = text.find(opening)
    if start < 0 or text.startswith("]", start + len(opening)):
        return None
    close = text.find(_SAMPLE_LIST_CLOSE, start + len(opening))
    after = close + len(_SAMPLE_LIST_CLOSE)
    successor = f',\n    "{following}": '
    if close < 0 or not text.startswith(successor, after):
        return None
    return text[:start] + f'\n  "analysis_sample": {{\n    "{following}": ' + text[after + len(successor):]


def read_model_result_without_row_set(path: Path) -> Any:
    """A stored model result, decoded without its ``analysis_sample.row_set`` list.

    Results keep that list for v1.9.0 byte identity, but readers derive it from
    ``row_order`` (``ols_contract.analysis_sample_row_set``); decoding it costs about
    60 MiB of string objects per 1,000,000 rows. Any other layout is decoded whole.
    """
    text = path.read_text(encoding="utf-8")
    return json.loads(_without_sample_list(text, "row_set", "row_order") or text)


def read_model_result_without_sample_rows(path: Path) -> Any:
    """A stored model result whose ``analysis_sample`` keeps only its fingerprint.

    For readers that use no row of the sample: a 1M-row OLS result decodes about
    120 MiB of row-ID strings otherwise (2026-11-09: the report's survey-design facts
    raised the default 1M-row OLS peak footprint by 60-110 MiB in most runs).
    """
    return json.loads(without_sample_rows(path.read_text(encoding="utf-8")))


def without_sample_rows(text: str) -> str:
    """Reuse the producer's bounded view on bytes already authenticated by a result reader."""
    text = _without_sample_list(text, "row_set", "row_order") or text
    return _without_sample_list(text, "row_order", "fingerprint") or text


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def registered_artifacts_at(run_root: Path, relative_path: str) -> list[dict[str, Any]]:
    """Index entries registered for one run-relative path (none if unindexed)."""

    index_path = run_root / "artifacts_index.json"
    if not index_path.is_file():
        return []
    index = read_json(index_path)
    entries = index.get("artifacts") if isinstance(index, dict) else None
    return [item for item in (entries if isinstance(entries, list) else [])
            if isinstance(item, dict) and item.get("path") == relative_path]


def artifact_record(
    run_root: Path,
    artifact_id: str,
    path: Path,
    artifact_type: str,
    step: str,
    inputs: list[str],
    *,
    payload_contract: Mapping[str, Any] | None = None,
) -> ArtifactRecord:
    resolved_run_root = run_root.resolve()
    resolved_path = path.resolve()
    try:
        relative_path = resolved_path.relative_to(resolved_run_root)
    except ValueError as exc:
        raise ValueError(f"artifact path must be inside run root: {path}") from exc
    normalized_contract: dict[str, Any] = {}
    if payload_contract is not None:
        if not isinstance(payload_contract, Mapping):
            raise PayloadContractError("ARTIFACT_PAYLOAD_CONTRACT_REQUIRED", "payload_contract must be an object")
        normalized_contract = {
            "payload_schema": payload_contract.get("payload_schema"),
            "schema_version": payload_contract.get("schema_version"),
        }
        if normalized_contract["payload_schema"] is None or normalized_contract["schema_version"] is None:
            raise PayloadContractError("ARTIFACT_PAYLOAD_CONTRACT_REQUIRED", "payload_schema and schema_version are required")
        payload = read_json(resolved_path)
        validated = default_v1_prediction_registry().validate(payload)
        if (
            validated.get("payload_schema") != normalized_contract["payload_schema"]
            or validated.get("schema_version") != normalized_contract["schema_version"]
        ):
            raise PayloadContractError(
                "ARTIFACT_PAYLOAD_CONTRACT_MISMATCH",
                "record payload contract does not match payload",
            )
    record = ArtifactRecord(
        artifact_id=artifact_id,
        path=relative_path.as_posix(),
        artifact_type=artifact_type,
        step=step,
        sha256=sha256_file(resolved_path),
        inputs=inputs,
        code_version=__version__,
        payload_contract=normalized_contract,
    )
    return record


def register_artifact(
    run_root: Path,
    artifact_id: str,
    path: Path,
    artifact_type: str,
    step: str,
    inputs: list[str],
    *,
    payload_contract: Mapping[str, Any] | None = None,
) -> ArtifactRecord:
    record = artifact_record(run_root, artifact_id, path, artifact_type, step, inputs, payload_contract=payload_contract)
    with artifact_index_transaction(run_root) as index:
        index["artifacts"].append(record.to_dict())
    return record


def package_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for package in PACKAGE_VERSION_NAMES:
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = "not-installed"
    return versions


def write_environment_snapshot(
    path: Path,
    *,
    config_path: Path | None = None,
    random_seed: int = 20260429,
) -> None:
    config_hash = sha256_file(config_path) if config_path and config_path.exists() else ""
    write_json(
        path,
        {
            "python_version": platform.python_version(),
            "package_versions": package_versions(),
            "app_version": __version__,
            "os": platform.platform(),
            "config_hash": config_hash,
            "random_seed": random_seed,
        },
    )
