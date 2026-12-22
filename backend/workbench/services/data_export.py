"""Export a run's dataset node, chosen and shaped the way the user asks.

Like Stata's ``export``/``save`` options: which variables and in what order,
which rows (the data.subset filter language), the format and its version,
what to do with value labels and declared missing codes, and the file name.
``preview_export`` returns exactly what the file will contain -- counts,
renames, every piece of metadata the format cannot hold, and a few rows --
without writing anything.

The exported file is an immutable run artifact named by its content hash, so
exporting the same data and options twice returns the same artifact, and a
label edit followed by a re-export produces a new one.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from .. import __version__
from ..artifact_index import artifact_owner, export_file, export_record
from ..artifacts import json_output_bytes, write_bytes_durable
from ..canonical import load_request_json
from ..domain import ArtifactRecord
from ..egress import export_boundary
from ..data_operations import DataColumnCastValidationError, _execute_subset
from ..data_operations.casts import _resolve_data_column_cast_source
from ..data_operations.source_cache import dataset_export_fingerprint, source_generation
from ..lineage.run_inputs import read_run_inputs
from ..repository.run_repository import _resolve_run_root
from ..tabular_io import (
    DEFAULT_DTA_VERSION,
    DTA_VERSIONS,
    EXPORT_FORMATS,
    MISSING_CODE_MODES,
    VALUE_LABEL_MODES,
    PreparedExport,
    prepare_export,
    write_prepared,
)
from .dataset_view import json_records

PREVIEW_ROWS = 5
_FILENAME = re.compile(r"^[^\\/:*?\"<>|\x00-\x1f]{1,120}$")


@dataclass(frozen=True)
class ExportOptions:
    format: str
    columns: tuple[str, ...] | None = None
    filters: tuple[Mapping[str, Any], ...] = ()
    dta_version: int = DEFAULT_DTA_VERSION
    value_labels: str = "labels"
    missing_codes: str = "as_missing"
    filename: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, value: "ExportOptions | str | Mapping[str, Any]") -> "ExportOptions":
        if isinstance(value, ExportOptions):
            return value
        if isinstance(value, str):
            return cls(format=value)
        known = {name: value[name] for name in cls.__dataclass_fields__ if name in value and name != "extra"}
        if known.get("columns") is not None:
            known["columns"] = tuple(str(column) for column in known["columns"])
        known["filters"] = tuple(known.get("filters") or ())
        return cls(**known)

    def validate(self) -> None:
        if self.format not in EXPORT_FORMATS:
            raise ValueError(f"format must be one of {list(EXPORT_FORMATS)}")
        if self.format == "dta" and self.dta_version not in DTA_VERSIONS:
            raise ValueError(f"dta_version must be one of {sorted(DTA_VERSIONS)}")
        if self.value_labels not in VALUE_LABEL_MODES:
            raise ValueError(f"value_labels must be one of {list(VALUE_LABEL_MODES)}")
        if self.missing_codes not in MISSING_CODE_MODES:
            raise ValueError(f"missing_codes must be one of {list(MISSING_CODE_MODES)}")
        if self.columns is not None and not self.columns:
            raise ValueError("choose at least one variable")
        if self.filename is not None and not _FILENAME.fullmatch(self.filename):
            raise ValueError("filename may not contain / \\\\ : * ? \" < > | or control characters")

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "columns": list(self.columns) if self.columns is not None else None,
            "filters": [dict(item) for item in self.filters],
            "dta_version": self.dta_version if self.format == "dta" else None,
            "value_labels": self.value_labels,
            "missing_codes": self.missing_codes,
            "filename": self.filename,
        }


def _slug(node_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", node_id).strip("-") or "dataset"


def _selected(frame: pd.DataFrame, options: ExportOptions) -> pd.DataFrame:
    # The returned projection belongs to this request's export preparation.
    columns = list(options.columns) if options.columns is not None else [str(column) for column in frame.columns]
    unknown = [column for column in columns if column not in frame.columns]
    if unknown:
        raise DataColumnCastValidationError(f"unknown variables {unknown}")
    if not options.filters:
        return frame[columns]
    # The row filter is the data.subset filter language, so the UI, the Agent
    # and the Transform panel all say "which rows" the same way.
    filter_columns = [str(item.get("column")) for item in options.filters]
    subset = _execute_subset(
        frame, {"columns": list(dict.fromkeys([*columns, *filter_columns])), "filters": [dict(item) for item in options.filters]}
    )
    return subset[columns]


def _labels_for(labels: Mapping[str, Any], columns: Sequence[str]) -> dict[str, Any]:
    keep = set(columns)
    return {
        field_name: {column: value for column, value in (entries or {}).items() if column in keep}
        for field_name, entries in labels.items()
        if isinstance(entries, Mapping)
    }


def _prepare(project_root: Path | str, run_id: str, node_id: str, options: ExportOptions):
    options.validate()
    run_root = _resolve_run_root(str(project_root), run_id)
    context, frame = _resolve_data_column_cast_source(project_root, source_run_id=run_id, source_node_id=node_id, pin=True)

    context["export_fingerprint"] = dataset_export_fingerprint(run_root, context["source_sha256"], context["generation"])
    labels = (read_run_inputs(run_root).get("form") or {}).get("labels") or {}
    selected = _selected(frame, options)
    prepared = prepare_export(
        selected,
        _labels_for(labels, [str(column) for column in selected.columns]),
        options.format,
        value_label_mode=options.value_labels,
        missing_code_mode=options.missing_codes,
        dta_version=options.dta_version,
        take_ownership=True,
    )
    return run_root, context, frame, prepared


def _summary(run_id: str, node_id: str, context: Mapping[str, Any], frame: pd.DataFrame,
             prepared: PreparedExport, options: ExportOptions) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "node_id": node_id,
        "source_artifact_id": context["source_artifact_id"],
        "source_rows": int(len(frame)),
        "rows": int(len(prepared.data)),
        "columns": int(len(prepared.data.columns)),
        "column_names": [str(column) for column in prepared.data.columns],
        "options": options.to_dict(),
        **prepared.report.to_dict(),
    }


def preview_export(project_root: Path | str, run_id: str, node_id: str,
                   options: ExportOptions | str | Mapping[str, Any]) -> dict[str, Any]:
    """What the file will contain, without writing it."""

    options = ExportOptions.of(options)
    _run_root, context, frame, prepared = _prepare(project_root, run_id, node_id, options)
    summary = _summary(run_id, node_id, context, frame, prepared, options)
    summary["sample"] = json_records(prepared.data.head(PREVIEW_ROWS))
    summary["filename"] = _filename(node_id, options, "")
    return summary


_EXTENSIONS = {"sav": "sav", "zsav": "zsav", "dta": "dta", "csv": "csv", "xlsx": "xlsx"}


def _filename(node_id: str, options: ExportOptions, digest: str) -> str:
    extension = _EXTENSIONS[options.format]
    if options.filename:
        stem = options.filename.removesuffix(f".{extension}")
        return f"{stem}.{extension}"
    return f"{_slug(node_id)}{'-' + digest if digest else ''}.{extension}"


_SPSS_MAGIC = (b"$FL2", b"$FL3")
_SPSS_CREATION_STAMP = slice(92, 109)


def _file_digests(stream, *, spss=True):
    """Hash the exact bytes and the SPSS clock-independent content in one pass."""
    header = bytearray(stream.read(_SPSS_CREATION_STAMP.stop))
    exact = content = hashlib.sha256(header)
    if spss and bytes(header[:4]) in _SPSS_MAGIC and len(header) == _SPSS_CREATION_STAMP.stop:
        header[_SPSS_CREATION_STAMP] = bytes(_SPSS_CREATION_STAMP.stop - _SPSS_CREATION_STAMP.start)
        content = hashlib.sha256(header)
    for block in iter(lambda: stream.read(1 << 20), b""):
        exact.update(block)
        if exact is not content:
            content.update(block)
    return content, exact.hexdigest()


def _content_digest(path: Path):
    with path.open("rb") as stream:
        return _file_digests(stream)[0]


def _report_identity(receipt):
    return json.dumps(load_request_json(receipt), sort_keys=True, allow_nan=False).encode()


class _StagedExport:
    def __init__(self, path, options, payload):
        self.path, self.options = path, options
        self.node_id = payload["node_id"]
        self.source = payload["source_artifact_id"]
        self.receipt = json_output_bytes(payload)
        self.report_sha = hashlib.sha256(self.receipt).hexdigest()
        self.spss = options.format in {"sav", "zsav"}
        with export_file(None, path) as stream:
            os.fsync(stream.fileno())
            self.content, self.exact = _file_digests(stream, spss=self.spss)
            self.staged = os.fstat(stream.fileno())

    def identities(self):
        identity = self.content.copy()
        identity.update((self.options.filename or "").encode("utf-8"))
        yield identity.hexdigest()[:16]
        identity.update(b"\x00" + _report_identity(self.receipt))
        yield identity.hexdigest()[:16]

    def matches(self, folder, item):
        name = Path(item["path"]).name
        with export_file(folder, name) as data, export_file(folder, name + ".report.json") as report:
            stored, exact = _file_digests(data, spss=self.spss)
            if item.get("sha256") != exact or stored.digest() != self.content.digest():
                raise ValueError("The existing export data changed")
            actual = hashlib.file_digest(report, "sha256").hexdigest()
            if actual != item.get("report_sha256", actual):
                raise ValueError("The stored export report changed")
            if actual != self.report_sha:
                report.seek(0)
                size = len(self.receipt)
                if os.fstat(report.fileno()).st_size != size or _report_identity(report.read(size)) != _report_identity(self.receipt):
                    if "report_sha256" in item:
                        return False
                    raise ValueError("The original export report cannot be verified")
            if item.get("inputs") != [self.source]:
                raise ValueError("The stored export source changed")
            return True

    def publish(self, owner, directory, stage, verify):
        with owner.transaction() as records:
            verify()
            for digest in self.identities():
                artifact_id = f"data_export_{self.options.format}_{digest}"
                name = _filename(self.node_id, self.options, digest)
                relative = f"exports/data/{digest}/{name}"
                item = export_record(records, artifact_id, relative, "data_export", "export")
                if item:
                    if self.matches(owner.directory(directory, digest), item):
                        return artifact_id, name
                    continue
                entry = ArtifactRecord(artifact_id, relative, "data_export", "export", self.exact,
                                       inputs=(self.source,), code_version=__version__).to_dict()
                try:
                    folder = owner.directory(directory, digest)
                except FileNotFoundError:
                    self.move(owner, directory, stage, digest, name)
                else:
                    self.matches(folder, entry)
                records.append({**entry, "report_sha256": self.report_sha})
                return artifact_id, name
        raise ValueError("An existing export has a conflicting report")

    def move(self, owner, directory, stage, digest, name):
        target = self.path.rename(self.path.with_name(name))
        write_bytes_durable(target.with_name(name + ".report.json"), self.receipt)
        owner.verify()
        moved = target.lstat()
        if (not os.path.samestat(self.staged, moved) or moved.st_nlink != 1
                or moved.st_mtime_ns != self.staged.st_mtime_ns or moved.st_size != self.staged.st_size):
            raise ValueError("The staged export file changed")
        os.rename(target.parent.name, digest, src_dir_fd=stage, dst_dir_fd=directory)
        os.fsync(directory)


@export_boundary("export.dataset")
def export_dataset(project_root: Path | str, run_id: str, node_id: str,
                   options: ExportOptions | str | Mapping[str, Any], *, approved_source_fingerprint=None,
                   approved_artifact_id=None) -> dict[str, Any]:
    options = ExportOptions.of(options)
    run_root, context, frame, prepared = _prepare(project_root, run_id, node_id, options)

    expected = context["source_artifact_id"], context["export_fingerprint"]

    def verify():
        from .operation_requests import export_source

        if export_source(project_root, "export.dataset", run_id, node_id) != expected:
            raise ValueError("The approved dataset export source changed. Review the dataset again.")

    path, _, schema, _ = context["generation"]
    if ((approved_artifact_id is not None and approved_artifact_id != expected[0])
            or (approved_source_fingerprint is not None and approved_source_fingerprint != expected[1])
            or dataset_export_fingerprint(run_root, context["source_sha256"], source_generation(path, schema)) != expected[1]):
        raise ValueError("The approved dataset export source changed. Review the dataset again.")
    try:
        with artifact_owner(project_root, run_id) as owner:
            exports = owner.directory(owner.fd, "exports", create=True)
            directory = owner.directory(exports, "data", create=True)
            private = owner.stack.enter_context(tempfile.TemporaryDirectory(prefix=".staging-", dir=owner.root))
            stage = owner.directory(owner.fd, Path(private).name)
            bundle = Path(private) / "bundle"
            bundle.mkdir(mode=0o700)
            owner.verify()
            staging = bundle / f"dataset.{_EXTENSIONS[options.format]}"
            report = write_prepared(prepared, staging)
            payload = _summary(run_id, node_id, context, frame, prepared, options)
            artifact_id, name = _StagedExport(staging, options, payload).publish(owner, directory, stage, verify)
    except OSError as exc:
        if exc.errno not in (errno.ENOTDIR, errno.ENOENT, errno.ELOOP, errno.EMLINK):
            raise
        raise ValueError("The export path is invalid or missing") from exc
    return {
        "artifact_id": artifact_id,
        "filename": name,
        "download_url": f"/runs/{run_id}/artifacts/{artifact_id}",
        "report": {**payload, "notes": report.to_dict()["notes"]},
    }
