"""Resolve registered workflow sources, evidence and earlier results within a single project."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from heapq import heappush, heapreplace
import os
from pathlib import Path
import re
from stat import S_ISDIR, S_ISREG
from typing import Any

from ..contracts.common.errors import OperationValidationError, WorkflowExecutionError
from ..native_research import NATIVE_RESEARCH_OPERATIONS, native_result_operation
from ..graph_model import Graph, NodeKind
from ..repository.run_repository import read_artifacts_index as read_workflow_artifact_index

from .pinned_run_directory import PinnedRunError, open_pinned_run_directory
from .workflow_runtime_parts.artifacts import POST_ESTIMATION_ARTIFACT_TYPES, workflow_product_id
from .server_run_artifacts import (
    ExecutionReceiptError, RegisteredRunArtifacts, indexed_records, read_completion_dataset_source, read_workflow_index,
    read_workflow_product, read_server_owned_run_artifacts, ServerOwnedArtifactManifestError,
)

DATASET_ARTIFACT_TYPES = frozenset({'processed_data', 'raw_data', 'derived_data'})
_NON_RESULTS = {'raw_data', 'processed_data', 'derived_data', 'dataset', 'dataset_stage', 'metadata', 'dataset_metadata',
                'variable_metadata', 'data_dictionary', 'schema', 'source_data', 'source_provenance'}


def _original_upload(root, run_id):
    try:
        with open_pinned_run_directory(root / 'runs',run_id) as pinned:
            inputs = pinned.read_run_inputs_snapshot().value
    except PinnedRunError:
        return None
    upload = inputs.get('upload')
    sha = upload.get('sha256') if isinstance(upload,dict) else None
    return sha if isinstance(sha,str) and re.fullmatch('[0-9a-f]{64}',sha) is not None else None


def result_history(root, run_id):
    """Conservatively associate all results on one upload across all branches.

    Unknown provenance cannot establish an absence of related results. Merely
    making a result available counts; this is stricter than tracking clicks.
    """
    root = Path(root)
    source = _original_upload(root, run_id)
    prior, verified = [], isinstance(source, str) and re.fullmatch('[0-9a-f]{64}', source) is not None
    runs = root / 'runs'
    if runs.is_symlink():
        return {'source_upload_sha256':source,'verified':False,'prior_results':[]}
    for run in sorted(runs.iterdir()) if runs.exists() else ():
        if run.is_symlink():
            verified = False
            continue
        if not run.is_dir():
            continue
        other_source = _original_upload(root, run.name)
        if other_source is None:
            verified = False
            continue
        if source is not None and other_source is not None and source != other_source:
            continue
        try:
            artifacts = read_server_owned_run_artifacts(root, run.name, required=True)
        except ServerOwnedArtifactManifestError:
            verified = False
            continue
        results = [item for item in artifacts if item['artifact_type'] not in _NON_RESULTS]
        prior.extend({'run_id':run.name, 'artifact_id':item['artifact_id'], 'sha256':item.get('sha256')}
                     for item in results)
        # Native products may already exist before their registration finishes.
        for directory in ('model_results', 'statistical_tests'):
            if (run / directory).is_symlink():
                verified = False
            elif (run / directory).is_dir() and any((run / directory).iterdir()) and not results:
                prior.append({'run_id':run.name,'artifact_id':directory,'sha256':None})
    return {'source_upload_sha256':source,'verified':verified,'prior_results':prior}


_DIGEST = re.compile(r"[0-9a-f]{64}")


class PlanBindingError(ValueError):
    """An exact request or its current source could not be verified."""


@dataclass(frozen=True)
class RegisteredSource:
    run_id: str
    node_ref: str
    artifact_id: str
    sha256: str
    path: Path

    def target(self):
        return {"run_id": self.run_id, "node_ref": self.node_ref, "artifact_id": self.artifact_id}

    def view(self) -> dict[str, str]:
        return {**self.target(), "sha256": self.sha256}

    def verify(self):
        from ..data_operations.source_cache import verify_table_digest

        return verify_table_digest(self.path, self.schema_sidecar, self.sha256)

    def read_frame(self, *, kernels_only=False):
        from ..data_operations.casts import read_verified_table, verified_model_input

        reader = verified_model_input if kernels_only else read_verified_table
        return reader(self.path, self.sha256)[1]

    @property
    def schema_sidecar(self) -> Path:
        from ..data_operations import schema_sidecar_path

        return schema_sidecar_path(self.path)

    def file_generation(self) -> str | None:
        """Identify an unchanged regular source with no unbound type schema."""
        try:
            self.schema_sidecar.lstat()
        except FileNotFoundError:
            value = self.path.lstat()
            if S_ISREG(value.st_mode):
                return ":".join(str(part) for part in (
                    value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns,
                ))
        return None


@dataclass(frozen=True)
class RegisteredWorkflowContext:
    source: RegisteredSource
    graph: Graph
    records: list[dict[str, Any]]


def _run_graph(root, run_id):
    runs = root.resolve() / "runs"
    run_root = runs / run_id
    if (Path(run_id).name != run_id or run_id.startswith(".") or "\\" in run_id
            or run_root.resolve() != run_root):
        raise PlanBindingError("The dataset run is outside the project run directory.")
    from ..data_operations.source_cache import dataset_graph

    graph = dataset_graph(run_root)
    if graph.run_id != run_id:
        raise PlanBindingError("The dataset graph does not belong to this run.")
    return run_root, graph


def registered_model_source(root: Path, run_id: str, model_ref: str) -> RegisteredSource:
    """Select the unique upstream stage of a saved model without decoding the dataset."""
    from ..research_specifications import model_id_from_ref

    run_root, graph = _run_graph(root, run_id)
    manifest = run_root / "run_manifest.json"
    if manifest.is_symlink() or not manifest.is_file():
        raise PlanBindingError(f"run not found: {run_id}")
    model_id = "model:" + model_id_from_ref(model_ref)
    model = graph.nodes.get(model_id)
    if model is None or model.kind != NodeKind.MODEL or model.id != model_id:
        raise PlanBindingError(f"{model_id} is not a model node of run {run_id}")
    sources = {edge.source_id for edge in graph.edges.values() if edge.target_id == model_id
               and edge.source_id in graph.nodes and graph.nodes[edge.source_id].kind == NodeKind.DATASET_STAGE}
    if len(sources) != 1:
        raise PlanBindingError(f"the lineage graph of run {run_id} does not name one dataset {model_id} was estimated from")
    return _dataset_context(run_root, graph, sources.pop()).source


def registered_workflow_context(root: Path, target: dict[str, Any]) -> RegisteredWorkflowContext:
    """Resolve the dataset and retain the exact graph and index used to identify it."""
    return _dataset_context(*_run_graph(root, target["run_id"]), target["node_ref"])


def _dataset_context(run_root, graph, node_ref):
    run_id = graph.run_id
    from ..data_operations.graph import registered_dataset

    try:
        _, item, path, records = registered_dataset(run_root, graph, node_ref)
    except ValueError as exc:
        raise PlanBindingError(str(exc)) from exc
    artifact_id, digest = item["artifact_id"], item.get("sha256")
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise PlanBindingError("The dataset artifact needs an unambiguous registered digest.")
    source = RegisteredSource(run_id, node_ref, artifact_id, digest, path)
    return RegisteredWorkflowContext(source, graph, records)


def registered_workflow_source(root: Path, target: dict[str, Any]) -> RegisteredSource:
    """Read the graph and registered digest without opening observation rows."""
    return registered_workflow_context(root, target).source


SOURCE_REVIEW_BYTES = 1_000_000
SOURCE_REVIEW_READS = 4


def reviewed_frame(root, cache, view):
    """Return an exact, still current observation from this preflight without reading a new input."""
    for source in cache:
        if source.view() == view:
            return bounded_source_frame(root, source, cache)
    return None


def bounded_source_frame(root, source, cache, *, byte_limit=SOURCE_REVIEW_BYTES, schema_sha256=None):
    """Share validated frames only for an unchanged source within one bounded preflight."""
    from ..research_contracts import SOURCE_CHECK_CELLS

    from ..data_operations.source_cache import source_generation

    generation = source_generation(source.path, source.schema_sidecar)
    if source in cache:
        observed, frame = cache[source]
        if generation != observed:
            raise PlanBindingError("The registered dataset changed during preflight.")
        return frame
    types = generation[3]
    if len(cache) >= SOURCE_REVIEW_READS or generation[1][2] + (types[2] if types else 0) > byte_limit:
        return None
    if types and not schema_sha256:
        return None
    if schema_sha256 != _schema_digest(source.schema_sidecar):
        raise PlanBindingError("The workflow input column types changed during preflight.")
    if source.path.suffix.lower() in {".parquet", ".pq"}:
        from pyarrow.parquet import ParquetFile

        metadata = ParquetFile(source.path).metadata
        uncompressed = sum(metadata.row_group(index).total_byte_size for index in range(metadata.num_row_groups))
        if uncompressed > 2 * byte_limit or metadata.num_rows * metadata.num_columns > SOURCE_CHECK_CELLS:
            return None
    elif source.path.suffix.lower() != ".csv":
        return None

    frame = source.read_frame()
    if generation != source_generation(source.path, source.schema_sidecar):
        raise PlanBindingError("The registered dataset contents changed during preflight.")
    cache[source] = generation, frame
    return frame


def _secondary_source(root, spec):
    try:
        source = registered_workflow_source(root, {"run_id": spec["secondary_run_id"],
                                                     "node_ref": spec["secondary_node_id"]})
        if source.artifact_id != spec["secondary_artifact_id"]:
            raise PlanBindingError("The declared secondary artifact does not belong to the selected dataset.")
        return source
    except (KeyError, OSError, TypeError) as exc:
        raise PlanBindingError("Choose a registered secondary dataset in the project.") from exc


def registered_secondary_frame(root, spec, cache):
    """Read a registered second input under the same source budget as the primary."""
    if not root:
        return None
    source = _secondary_source(root, spec)
    pin = spec.get("data_input_fingerprint", {}).get("secondary")
    if pin is not None and pin["sha256"] != source.sha256:
        raise PlanBindingError("The registered secondary source changed during preflight.")
    return bounded_source_frame(root, source, cache, schema_sha256=(pin or {}).get("schema_sha256"))


def _schema_digest(path):
    from ..data_operations.source_cache import schema_snapshot

    try:
        return schema_snapshot(path)[0]
    except ValueError as exc:
        raise PlanBindingError("The dataset type schema must be a stable regular file.") from exc


def root_frame(operation, contract, spec):
    return (contract and contract.consumes_input_frame or operation.startswith("data.")) and "source" not in spec


def data_input_bindings(root, target, steps, *, verified_models=None, replay_source=None):
    """Pin external model and dataset inputs without decoding observation rows."""
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS
    from ..data_operation_registry import get_data_operation

    pins = {}
    sources = {}
    primary = None
    for entry in steps:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("operation_id"), str):
            raise PlanBindingError("Each workflow step needs a declared operation.")
        operation = entry["operation_id"]
        contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation)
        model_input = contract and contract.model_reference_fields
        spec = entry.get("spec") or {}
        if not isinstance(spec, Mapping):
            raise PlanBindingError("Each input operation needs a specification.")
        if model_input:
            from ..postestimation.comparison_data import saved_model_inputs

            try:
                models = saved_model_inputs(root, target.get("run_id"), contract, operation, entry["step_id"],
                                            spec, verified=verified_models)
            except (WorkflowExecutionError, OperationValidationError) as exc:
                raise PlanBindingError(str(exc)) from exc
            if models:
                pins[entry["step_id"]] = {"models": models}
        if root_frame(operation, contract, spec):
            if primary is None:
                primary = {}
                run_id = target["run_id"]
                if not isinstance(run_id, str) or Path(run_id).name != run_id or run_id.startswith(".") or "\\" in run_id:
                    raise PlanBindingError("The dataset run is outside the project run directory.")
                if (Path(root) / "runs" / run_id).is_dir():
                    source = replay_source or registered_workflow_source(Path(root), target)
                    if source.artifact_id != target["artifact_id"]:
                        raise PlanBindingError("The workflow input no longer belongs to the selected dataset.")
                    digest = _schema_digest(source.schema_sidecar)
                    if digest:
                        primary = {"schema_sha256": digest}
            if primary:
                pins.setdefault(entry["step_id"], {}).update(primary)
        declaration = get_data_operation(operation) if operation.startswith("data.") else None
        if not declaration or not declaration.secondary_input:
            continue
        if any(not isinstance(spec.get(key), str) for key in declaration.binding_fields):
            raise PlanBindingError("Choose a registered secondary dataset in the project.")
        address = tuple(spec[key] for key in declaration.binding_fields)
        if address not in sources:
            source = _secondary_source(Path(root), spec)
            if replay_source is not None:
                source.verify()
            sources[address] = {**source.view(), "schema_sha256": _schema_digest(source.schema_sidecar)}
        pins.setdefault(entry["step_id"], {})["secondary"] = sources[address]
    return pins


def bind_data_inputs(root, target, steps, preconditions):
    pins = data_input_bindings(root, target, steps)
    from ..research_contracts import same_request

    if "data_input_bindings" in preconditions and not same_request(preconditions["data_input_bindings"], pins):
        raise PlanBindingError("A workflow dataset changed. Review the current inputs again.")
    return {**preconditions, "data_input_bindings": pins} if pins else preconditions


def _replay_source(root, draft):
    target = draft.preconditions.get("manual_request", {}).get("target", {})
    if target.get("kind") == "model_node":
        source = registered_model_source(root, target["run_id"], target["node_id"])
    else:
        source = registered_workflow_source(root, draft.target)
    digest = draft.preconditions.get("source_artifact_fingerprint")
    if (source.target() != draft.target or target and not digest
            or digest is not None and (not isinstance(digest, str) or source.sha256 != digest.removeprefix("sha256:"))):
        raise PlanBindingError("The selected source changed.")
    source.verify()
    return source


def verify_workflow_reuse(root, draft, state, *, restored=None):
    """Verify every approved external input and completed consumer before checkpoint reuse."""
    from ..postestimation.comparison_data import verify_completed_model_inputs

    verified = set()
    conditions = draft.preconditions
    if "manual_request" in conditions or "data_input_bindings" in conditions:
        try:
            verify_data_input_bindings(root, draft.target, map(vars, draft.steps), conditions,
                                       verified_models=verified, replay_source=_replay_source(root, draft))
        except (KeyError, OSError, TypeError, ValueError) as exc:
            raise WorkflowExecutionError(str(exc)) from exc
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS
    from .workflow_runtime_parts.projection import completed_branch_runs

    try:
        verify_completed_model_inputs(root, draft, state, verified)
        for step in draft.steps:
            receipt = state.steps[step.step_id]
            if receipt.status == "completed" and WORKFLOW_STEP_SPEC_CONTRACTS[step.operation_id].produces_model_branches:
                completed_branch_runs(root, draft, step, receipt, verify=True)
    except (KeyError, TypeError, AttributeError, OSError, ValueError, PinnedRunError) as exc:
        raise WorkflowExecutionError(f"Invalid completed model evidence: {exc}") from exc
    return _reviewed_products(root, draft, state, partial=state.status != "completed", restored=restored)


def verify_data_input_bindings(root, target, steps, preconditions, *, verified_models=None, replay_source=None):
    current = data_input_bindings(root, target, steps, verified_models=verified_models, replay_source=replay_source)
    previous = preconditions.get("data_input_bindings", {})
    from ..research_contracts import same_request

    if not same_request(current, previous):
        if isinstance(previous, Mapping) and any(
            isinstance(previous.get(key, {}), Mapping)
            and current.get(key, {}).get("schema_sha256") != previous.get(key, {}).get("schema_sha256")
            for key in current.keys() | previous.keys()
        ):
            raise PlanBindingError("The workflow input column types changed. Review the current inputs again.")
        if isinstance(previous, Mapping) and any(
            current.get(key, {}).get("models") != (old.get("models") if isinstance(old := previous.get(key), Mapping) else None)
            for key in current.keys() | previous.keys()
        ):
            raise PlanBindingError("A selected model changed. Review the current fit and its comparisons again.")
        raise PlanBindingError("A secondary dataset or its types changed. Review the current inputs again.")
    return current


_DISCOVERABLE = frozenset({"model_result", "workflow_result", "model_result_packet", "p7_analysis",
                           "workflow_capability_result", "model_diagnostic", "lmm_analysis_evidence",
                           "analysis_completion_evidence", "post_estimation", "report"})


def completion_candidate_refs(run_root, *, products=None):
    """Return bounded metadata only. Candidates must still pass verification and lineage checks."""
    if products is not None and run_root.parent != products.runs:
        return []
    try:
        index = (products._index(run_root.name, references_only=True) if products is not None else
                 RegisteredRunArtifacts(run_root, discover=_DISCOVERABLE))
        return [{"run_id": run_root.name, "artifact_id": item} for item in index.candidate_ids]
    except (PinnedRunError, OSError, ValueError, RecursionError):
        return []


def _directory_generation(path):
    value = path.lstat()
    if not S_ISDIR(value.st_mode):
        raise ValueError("Expected a registered run directory")
    return value.st_dev, value.st_ino, value.st_mtime_ns, value.st_ctime_ns


@dataclass
class RegistrySearch:
    owners: dict
    directories: dict
    indices: list

    def current(self):
        try:
            return (all(_directory_generation(root) == stamp for root, stamp in self.directories.items())
                    and all(index.current() for index in self.indices))
        except (OSError, ValueError):
            return False


class ResearchProducts:
    """Bounded verification for one review, shared by manual results and assisted delivery."""

    def __init__(self, project_root):
        self.runs = Path(project_root).resolve() / "runs"
        self.cache = {}
        self._indices = {}
        self._references = {}
        self._generations = {}
        self._receipt_conflicts = {}
        self.changed_runs = set()
        self._recent = None
        self.lineage_cache = {}
        self.verified_lineage = {}

    def source_receipt(self, ref):
        """Discover a registered dataset identity without exposing rows or paths."""
        value = self.load(ref)
        if value is None or value.artifact_type not in DATASET_ARTIFACT_TYPES:
            return None
        return {'run_id': ref['run_id'], 'artifact_id': ref['artifact_id'], 'sha256': value.sha256}

    def ancestors(self, ref, *, matching_source=None):
        entries = self.ancestor_entries(ref)
        if matching_source is None:
            return list(entries.values())
        item = entries.get((matching_source['run_id'], matching_source['artifact_id']))
        return [item] if item is not None and item.sha256 == matching_source['sha256'] else []

    def ancestor_entries(self, ref):
        """Preserve registered identities even when two different runs contain identical bytes."""
        seen, pending, found = set(), [ref], {}
        while pending and len(seen) < 256:
            current = pending.pop()
            key = (current['run_id'], current['artifact_id'])
            if key in seen:
                continue
            seen.add(key)
            value = self.load(current)
            if value is None:
                continue
            if value.artifact_type == 'report_collection' and value.payload and 'result_sources' in value.payload:
                pins = value.payload['result_sources']
                if (not isinstance(pins, list) or len(pins) > 24
                        or any(not isinstance(pin, dict) or not isinstance(pin.get('sha256'), str)
                            or (owned := self.load(pin)) is None or owned.sha256 != pin['sha256'] for pin in pins)):
                    continue
            found[key] = value
            pending.extend({'run_id': current['run_id'], 'artifact_id': item} for item in value.inputs)
            if value.artifact_type == 'report_collection' and value.payload:
                collection = value.payload
                if (collection.get('schema_version') == 'workflow-report-collection.v1'
                        and collection.get('status') == 'completed' and isinstance(collection.get('steps'), dict)):
                    for step in collection['steps'].values():
                        if not isinstance(step, dict) or step.get('status') != 'completed':
                            continue
                        references = step.get('artifact_ids')
                        if not isinstance(references, list):
                            continue
                        for item in references:
                            if not isinstance(item, str):
                                continue
                            run_id, artifact_id = item.split(':', 1) if ':' in item else (current['run_id'], item)
                            pending.append({'run_id': run_id, 'artifact_id': artifact_id})
                    review = collection.get('research_review')
                    if isinstance(review, dict):
                        pending.extend(ref for ref in review.get('result_refs', [])
                            if isinstance(ref, dict) and all(isinstance(ref.get(key), str)
                                for key in ['run_id', 'artifact_id']))
                    pending.extend({'run_id': pin['run_id'], 'artifact_id': pin['artifact_id']}
                                   for pin in collection.get('result_sources', []))
            if value.artifact_type == 'raw_data':
                run_id = current['run_id']
                if run_id not in self.lineage_cache:
                    self.lineage_cache[run_id] = read_completion_dataset_source(self.runs / run_id)
                lineage = self.lineage_cache[run_id]
                if lineage is not None and value.sha256 == lineage['upload_sha256']:
                    parent = self.load(lineage['source'])
                    if (parent is not None and parent.artifact_type in DATASET_ARTIFACT_TYPES
                            and parent.sha256 == lineage['source']['sha256']):
                        self.verified_lineage[run_id] = {'run_id': run_id, 'sha256': lineage['sha256']}
                        pending.append(lineage['source'])
        return found

    def candidate_refs(self, run_id):
        if not isinstance(run_id, str) or Path(run_id).name != run_id:
            return []
        return completion_candidate_refs(self.runs / run_id, products=self)

    def model_registration(self, run_id, model_id):
        try:
            return self._index(run_id).model_registration(model_id)
        except (OSError, ValueError, TypeError, RecursionError, PinnedRunError):
            return None

    def unique_json_owners(self, requested, *, limit):
        """Resolve a batch of missing references with one bounded pass over the project."""
        search = RegistrySearch({}, {}, [])
        if not requested:
            return search
        try:
            search.directories[self.runs] = _directory_generation(self.runs)
            with os.scandir(self.runs) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        return None
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if len(search.directories) > limit:
                        return None
                    root = self.runs / entry.name
                    search.directories[root] = _directory_generation(root)
                    try:
                        (root / "artifacts_index.json").lstat()
                    except FileNotFoundError:
                        continue
                    index = self._index(entry.name)
                    search.indices.append(index.retain_references(()))
                    for key, unique in index.json_registrations(requested):
                        search.owners[key] = entry.name if unique and key not in search.owners else None
        except (OSError, ValueError, TypeError, RecursionError, PinnedRunError):
            return None
        return search

    def recent_runs(self, limit):
        """Keep only the newest names, retaining the count of omitted runs."""
        stat = self.runs.lstat()
        if not S_ISDIR(stat.st_mode):
            return [], 0
        key = limit, stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns
        if self._recent is None or self._recent[0] != key:
            count, names = 0, []
            with os.scandir(self.runs) as entries:
                for entry in entries:
                    name = entry.name
                    if not name.startswith(("_", ".")) and entry.is_dir(follow_symlinks=False):
                        count += 1
                        if len(names) < limit:
                            heappush(names, name)
                        elif names and name > names[0]:
                            heapreplace(names, name)
            self._recent = key, sorted(names, reverse=True), count - len(names)
        return list(self._recent[1]), self._recent[2]

    def _index(self, run_id, *, references_only=False):
        if not isinstance(run_id, str) or not run_id or Path(run_id).name != run_id or run_id.startswith("."):
            raise ValueError("invalid registered run")
        index = self._indices.get(run_id)
        if index is None and references_only:
            index = self._references.get(run_id)
        try:
            if index is not None and index.current():
                return index
            fresh = RegisteredRunArtifacts(self.runs / run_id, discover=_DISCOVERABLE)
        except (PinnedRunError, OSError, ValueError, TypeError, RecursionError):
            self._invalidate(run_id, None)
            raise
        self._invalidate(run_id, fresh.generation)
        self._references.pop(run_id, None)
        if run_id not in self._indices and len(self._indices) >= 8:
            old = next(iter(self._indices))
            if len(self._references) >= 8:
                self._references.pop(next(iter(self._references)))
            self._references[old] = self._indices.pop(old).retain_references(
                key for (run, key), item in self.cache.items() if run == old and item is not None)
        self._indices[run_id] = fresh
        return fresh

    def _invalidate(self, run_id, generation):
        for key, previous in self._generations.items():
            if key[0] == run_id and previous[0] != generation:
                self._discard(key)

    def _discard(self, key):
        if self.cache.get(key) is not None:
            self.cache[key] = None
            self.changed_runs.add(key[0])

    def entry(self, run_id, artifact_id):
        try:
            return self._index(run_id).entry(artifact_id)
        except PinnedRunError as exc:
            raise ValueError("invalid registered artifact") from exc

    def load(self, ref, *, json_limit=None):
        if not isinstance(ref, dict):
            return None
        run_id, artifact_id = ref.get("run_id"), ref.get("artifact_id")
        if not isinstance(run_id, str) or not isinstance(artifact_id, str):
            return None
        key = run_id, artifact_id
        try:
            if key in self.cache and self.cache[key] is None:
                return None
            index = self._index(run_id, references_only=key in self.cache)
            generation = index.product_generation(artifact_id)
            if key not in self.cache:
                if len(self.cache) >= 256:
                    return None
                artifact = index.verified(artifact_id, json_limit=json_limit)
                if artifact is None and json_limit is not None:
                    return None
                self.cache[key] = artifact
                self._generations[key] = generation
            if self._generations[key] != generation:
                self._discard(key)
                return None
            artifact = self.cache[key]
            if json_limit is not None and artifact and (artifact.suffix != ".json" or artifact.size_bytes > json_limit):
                return None
            return artifact
        except ExecutionReceiptError as exc:
            self._discard(key)
            self.cache[key] = None
            self._receipt_conflicts[key] = generation, exc.original
            return None
        except (PinnedRunError, OSError, ValueError, TypeError, RecursionError):
            self._discard(key)
            return None

    def receipt_conflict(self, ref):
        return (isinstance(ref, dict) and isinstance(ref.get("run_id"), str)
                and isinstance(ref.get("artifact_id"), str)
                and (ref["run_id"], ref["artifact_id"]) in self._receipt_conflicts)

    def original_diagnostic(self, ref, source):
        """A matching historical diagnostic is never an eligible report source."""
        if source is None or not self.receipt_conflict(ref):
            return None
        run, name = ref["run_id"], ref["artifact_id"]
        generation, original = self._receipt_conflicts[run, name]
        if original is None or original.inputs != (source.artifact_id,):
            return None
        owner = original.payload["source"]
        if owner.get("run_id") != run or owner.get("sha256") != source.sha256:
            return None
        try:
            index = self._index(run)
            if (index.product_generation(name) == generation and not self.changed_runs
                    and original.receipt.current(self.runs.parent)):
                return original
        except (PinnedRunError, OSError, ValueError, TypeError, RecursionError):
            pass
        self.changed_runs.add(run)
        return None

    def recheck_products(self):
        """Refresh the recorded file identities before accepting a batch or publishing a manifest."""
        for run, name in self.cache:
            if self.cache[run, name] is None:
                continue
            item = self.load({"run_id": run, "artifact_id": name})
            if item and item.artifact_type in POST_ESTIMATION_ARTIFACT_TYPES and isinstance(item.payload, dict):
                try:
                    if not self._index(run).receipt_current(item):
                        self._discard((run, name))
                except (PinnedRunError, OSError, ValueError, TypeError, RecursionError):
                    self._discard((run, name))
        return not self.changed_runs

    def small_json(self, ref, kind):
        item = self.entry(ref["run_id"], ref["artifact_id"])
        if item["artifact_type"] != kind:
            return None
        value = self.load(ref, json_limit=1_000_000)
        return value if value and value.artifact_type == kind and value.sha256 == item["sha256"] else None


MAX_PROJECTED_POST_ESTIMATION_RESULTS = 20


def proposal_matches_plan_source(project_root, proposal, source):
    """Verify the actual input artifact, including reruns of that same source."""
    from ..lineage.model_inputs import input_datasets
    from ..lineage.run_inputs import read_run_inputs
    from ..services.rerun_service import rerun_input_fingerprint
    from ..research_specifications import MAX_STEPS

    if project_root is None:
        return False
    root = Path(project_root).resolve()
    products = ResearchProducts(root)
    try:
        approved = products.load(source)
        if (approved is None or approved.artifact_type not in DATASET_ARTIFACT_TYPES
                or approved.sha256 != source.get("sha256")):
            return False
        run_id, node_ref = proposal.target["run_id"], proposal.target["node_ref"]
        if (not run_id or Path(run_id).name != run_id or run_id.startswith(".") or "\\" in run_id
                or (products.runs / run_id).resolve() != products.runs / run_id):
            return False
        lineage = input_datasets(root, run_id, node_ref)
        if lineage is None:
            return False
        kind, inputs, datasets = lineage
        if kind == NodeKind.MODEL and len(inputs) == 1:
            node_ref = inputs[0]
        bound = registered_workflow_source(root, {"run_id": run_id, "node_ref": node_ref})
        if proposal.operation_id == "operation.multi_step" and bound.artifact_id != proposal.target.get("artifact_id"):
            return False
        ancestors = products.ancestors(bound.view())
        if products.changed_runs or not any(item.artifact_id == approved.artifact_id and item.sha256 == approved.sha256 for item in ancestors):
            return False
        if proposal.operation_id == "model.rerun":
            raw_node = "stage:raw" if "stage:raw" in datasets else "stage:source"
            raw = registered_workflow_source(root, {"run_id": run_id, "node_ref": raw_node})
            raw_artifact = products.load(raw.view())
            saved = read_run_inputs(products.runs / run_id)
            if (raw_artifact is None or raw_artifact.artifact_type != "raw_data" or raw_artifact not in ancestors
                    or rerun_input_fingerprint(saved) != proposal.preconditions.get("rerun_input_fingerprint")
                    or saved["upload"]["sha256"] != raw_artifact.sha256):
                return False
        if run_id == source["run_id"] or any(products.lineage_cache[child]["source"] == source
                                                for child in products.verified_lineage):
            return True
        for _ in range(MAX_STEPS):
            run_root = products.runs / run_id
            if (run_root.resolve() != run_root or run_root.parent != products.runs
                    or (run_root / "run_inputs.json").stat().st_size > 2_000_000):
                return False
            inputs = read_run_inputs(run_root)
            parent = inputs.get("rerun_of") if isinstance(inputs, dict) else None
            if parent == source["run_id"]:
                return True
            if not isinstance(parent, str) or not parent or parent == run_id:
                return False
            run_id = parent
    except (OSError, KeyError, TypeError, ValueError, WorkflowExecutionError):
        return False
    return False


def source_receipt(project_root, ref):
    return ResearchProducts(project_root).source_receipt(ref)


def completed_products(root, draft, state):
    """Use the completed step receipts, never a project search, to select products for one approval."""
    return _reviewed_products(root, draft, state, partial=False)


def _reviewed_products(root, draft, state, *, partial, restored=None):
    if (state.workflow_id != draft.workflow_id or state.plan_fingerprint != draft.plan_fingerprint
            or not partial and state.status != "completed" or state.steps.keys() != {step.step_id for step in draft.steps}):
        raise WorkflowExecutionError("workflow results do not match the completed plan")
    products, run_id = ResearchProducts(root), draft.target["run_id"]
    selected = {}
    for step in draft.steps:
        receipt = state.steps[step.step_id]
        if partial and receipt.status != "completed":
            continue
        if receipt.status != "completed" or receipt.step_id != step.step_id or receipt.fingerprint != step.fingerprint:
            raise WorkflowExecutionError("workflow result does not match its completed step")
        if partial and receipt.produced_dataset is None and any(
                state.steps[child.step_id].status != "completed" and child.spec.get("source", {}).get("from_step") == step.step_id
                for child in draft.steps):
            continue
        if receipt.produced_dataset is not None:
            from .workflow_runtime_parts.inputs import verify_produced

            digest = verify_produced(root, run_id, step, receipt, products)
            if restored:
                from dataclasses import replace

                restored[step.step_id] = replace(restored[step.step_id], product_sha256=digest)
            continue
        if not isinstance(receipt.artifact_ids, (list, tuple)) or not all(isinstance(key, str) for key in receipt.artifact_ids):
            raise WorkflowExecutionError("invalid workflow product references")
        if step.operation_id == "report.compose":
            from .workflow_runtime_parts.reports import report_digest

            digest = report_digest(products, draft, step.step_id, receipt.artifact_ids)
            if receipt.product_sha256 is not None and digest != receipt.product_sha256:
                raise WorkflowExecutionError("The completed report changed.")
            continue
        candidates = [key for key in receipt.artifact_ids if key.startswith("workflow_")]
        if not candidates and (keys := [key for key in receipt.artifact_ids if re.fullmatch("statistical_exploration_[0-9a-f]{24}", key)]):
            from .workflow_runtime_parts.projection import verify_explorations

            detail = verify_explorations(products, run_id, receipt, keys)
            if restored and detail is not None:
                restored[step.step_id].payload["result"] = detail
            continue
        if receipt.product_sha256 is not None:
            if not receipt.artifact_ids or candidates != [receipt.artifact_ids[0]]:
                raise WorkflowExecutionError("completed workflow product reference is missing or ambiguous")
        elif candidates:
            addresses = {workflow_product_id(draft.workflow_id, step, kind) for kind in POST_ESTIMATION_ARTIFACT_TYPES}
            candidates = [key for key in candidates if key in addresses]
        for key in candidates:
            if key in selected or len(selected) >= MAX_PROJECTED_POST_ESTIMATION_RESULTS:
                raise WorkflowExecutionError("duplicate workflow product or projection limit exceeded")
            try:
                entry = products.entry(run_id, key)
            except (ValueError, OSError) as exc:
                raise WorkflowExecutionError("registered workflow product is unavailable or ambiguous") from exc
            kind = entry.get("artifact_type")
            if (kind not in POST_ESTIMATION_ARTIFACT_TYPES or workflow_product_id(draft.workflow_id, step, kind) != key
                    or receipt.product_sha256 is not None and receipt.product_sha256 != entry.get("sha256")
                    or entry.get("step") != step.operation_id or receipt.result_fingerprint not in {
                        None, step.fingerprint, entry.get("sha256")}):
                raise WorkflowExecutionError("registered workflow product identity changed")
            owner = (run_id, draft.workflow_id, step.step_id, step.fingerprint)
            selected[key] = _read_post_estimation_entry(products.runs / run_id, entry, owner=owner,
                                                         lookup=lambda name: products.entry(run_id, name),
                                                         native_operation=native_result_operation(key))
    if not products.recheck_products():
        raise WorkflowExecutionError("The registered workflow outputs changed during verification.")
    return [selected[key] for key in sorted(selected)]


def _read_post_estimation_artifact_records(run_dir: Path) -> list[Any]:
    """Read the registry shape needed by the post-estimation projection."""

    try:
        index = read_workflow_index(run_dir)
    except (PinnedRunError, OSError, TypeError, ValueError, RecursionError) as exc:
        raise WorkflowExecutionError("registered post-estimation artifact index cannot be read") from exc
    if not isinstance(index, Mapping):
        raise WorkflowExecutionError(
            "registered post-estimation artifact index must be an object"
        )
    records = index.get("artifacts", [])
    if not isinstance(records, list):
        raise WorkflowExecutionError(
            "registered post-estimation artifact index must contain an artifacts list"
        )
    return records



def post_estimation_page(root: Path, run_id: str, *, limit=MAX_PROJECTED_POST_ESTIMATION_RESULTS, workflow_id=None):
    """Verify every matching product, retaining only the last page and its total."""
    items = deque(maxlen=max(0, limit))
    total = 0
    for entry in _post_estimation_entries(root, run_id, workflow_id):
        items.append(entry)
        total += 1
    return sorted(items, key=lambda item: (item["run_id"], item["artifact_id"])), total


def count_post_estimation_results(root: Path, run_id: str) -> int:
    return post_estimation_page(root, run_id, limit=0)[1]


def collect_post_estimation_results(
    root: Path,
    run_id: str,
    *,
    limit: int = MAX_PROJECTED_POST_ESTIMATION_RESULTS,
    workflow_id: str | None = None,
    keep_latest: bool = False,
) -> list[dict[str, Any]]:
    """Filter by source or fitted run and workflow before enforcing a strict evidence limit."""
    if limit <= 0:
        return []
    shown, total = post_estimation_page(root, run_id, limit=limit, workflow_id=workflow_id)
    if not keep_latest and total > limit:
        raise WorkflowExecutionError(
            f"post-estimation evidence count {total} exceeds projection limit {limit}; "
            "request a narrower evidence scope"
        )
    return shown


def _post_estimation_entries(root, run_id, workflow_id):
    runs_root = root / "runs"
    if not runs_root.is_dir():
        return
    for run_dir in sorted(runs_root.iterdir()):
        if not run_dir.is_dir():
            continue
        records = _read_post_estimation_artifact_records(run_dir)
        registrations = indexed_records(records)
        for record in records:
            if not isinstance(record, Mapping):
                raise WorkflowExecutionError(
                    "registered post-estimation artifact record must be an object"
                )
            artifact_id = record.get("artifact_id")
            native_operation = native_result_operation(artifact_id) if isinstance(artifact_id, str) else None
            if native_operation is not None:
                if registrations.get(artifact_id) is not record:
                    raise WorkflowExecutionError("registered native result identity is ambiguous")
            else:
                artifact_type = record.get("artifact_type")
                if artifact_type not in POST_ESTIMATION_ARTIFACT_TYPES:
                    continue
                if artifact_type == "statistical_test" and record.get("step") == "statistical_tests":
                    continue
                if not isinstance(artifact_id, str) or registrations.get(artifact_id) is not record:
                    raise WorkflowExecutionError("registered post-estimation artifact identity is ambiguous")
            entry = _read_post_estimation_entry(run_dir, record, native_operation=native_operation, lookup=registrations.get)
            if entry["run_id"] != run_id and entry["model_run_id"] != run_id:
                continue
            if workflow_id is not None and entry.get("workflow_id") != workflow_id:
                continue
            yield entry


def _read_post_estimation_entry(
    run_dir: Path, record: Mapping[str, Any], *, native_operation: str | None, lookup, owner=None,
) -> dict[str, Any]:
    """Read one registered post-estimation artifact and fail closed on damage.

    The artifacts index is the admission record.  Once an evidence artifact is
    registered, omitting it from a public projection would turn corruption into
    a false-looking successful analysis.  Loose, unregistered files remain
    ignored by the caller.
    """

    relative = record.get("path")
    if not isinstance(relative, str) or not relative:
        raise WorkflowExecutionError("registered post-estimation artifact has no path")
    try:
        payload = read_workflow_product(run_dir, record, lookup=lookup, native_operation=native_operation)
    except (OSError, ValueError, PinnedRunError, RecursionError) as exc:
        if native_operation is not None:
            raise WorkflowExecutionError("registered native result identity does not match its bytes or node") from exc
        raise WorkflowExecutionError("registered post-estimation artifact cannot be read or its fingerprint changed") from exc
    if not isinstance(payload, Mapping):
        raise WorkflowExecutionError(
            "registered post-estimation artifact payload must be an object"
        )
    source = payload.get("source")
    result = payload.get("result")
    if not isinstance(source, Mapping) or not isinstance(result, Mapping):
        raise WorkflowExecutionError(
            "registered post-estimation artifact must contain source and result objects"
        )
    if owner is not None and (owner != tuple(source.get(key) for key in (
            "run_id", "workflow_id", "workflow_step_id", "workflow_step_fingerprint"))
            or source.get("operation_id", record.get("step")) != record.get("step")
            or record.get("inputs") != [source.get("artifact_id")]):
        raise WorkflowExecutionError("workflow result belongs to another source, workflow or step")
    declared_operations = (record.get("step"), source.get("operation_id"), result.get("operation_id"))
    if native_operation is None:
        if any(isinstance(op, str) and op in NATIVE_RESEARCH_OPERATIONS for op in declared_operations):
            raise WorkflowExecutionError("registered native result identity requires a native result artifact ID")
    elif (declared_operations != (native_operation,) * 3 or source.get("run_id") != run_dir.name
          or record.get("inputs") != [source.get("artifact_id")]):
        raise WorkflowExecutionError("registered native result identity differs from the workflow source")
    artifact_type = str(record.get("artifact_type", ""))
    if artifact_type == "p7_analysis":
        required_source = {
            "run_id",
            "node_ref",
            "artifact_id",
            "sha256",
            "workflow_id",
            "workflow_step_id",
            "workflow_step_fingerprint",
            "operation_id",
            "pack_family",
        }
        if payload.get("schema_version") != "workbench.workflow.p7-pack/v1":
            raise WorkflowExecutionError("registered P7 analysis artifact has an invalid schema")
        if set(required_source) - set(source):
            raise WorkflowExecutionError("registered P7 analysis artifact has incomplete provenance")
        if any(not isinstance(source.get(field_name), str) or not source[field_name] for field_name in required_source):
            raise WorkflowExecutionError("registered P7 analysis artifact has invalid provenance")
        if result.get("operation_id") != source.get("operation_id"):
            raise WorkflowExecutionError("registered P7 analysis artifact operation identity is inconsistent")
    public_result = dict(result)
    if native_operation is not None:
        for field, private in (("split", {"train_last_time", "test_first_time"}), ("holdout", {"origin_time"})):
            section = public_result.get(field)
            if isinstance(section, Mapping):
                public_result[field] = {key: value for key, value in section.items() if key not in private}
    return {
        "artifact_id": str(record.get("artifact_id", "")),
        "artifact_type": artifact_type,
        "operation_id": str(source.get("operation_id") or record.get("step", "")),
        "run_id": str(source.get("run_id", "")),
        "model_run_id": str(source.get("model_run_id", "")),
        "workflow_id": str(source.get("workflow_id", "")),
        "workflow_step_id": str(source.get("workflow_step_id", "")),
        **(
            {"pack_family": str(source["pack_family"]), "source_sha256": str(source["sha256"])}
            if artifact_type == "p7_analysis"
            else (
                {
                    "source_sha256": str(source["sha256"]),
                    "request_fingerprint": str(payload["request_fingerprint"]),
                    "result_sha256": str(payload["result_sha256"]),
                    "result_schema": str(payload["result_schema"]),
                }
                if artifact_type == "workflow_capability_result"
                else {}
            )
        ),
        "result": public_result,
    }
