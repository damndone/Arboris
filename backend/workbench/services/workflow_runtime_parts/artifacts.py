"""Publish workflow inputs and results under the registry writer lock."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
from ...artifacts import artifact_record, sha256_file
from ...contracts.common.errors import WorkflowExecutionError
from ..pinned_run_directory import PinnedRunError
from ..server_run_artifacts import indexed_records, read_workflow_product, registered_entry

_RESULT_PREFIX = {"post_estimation": "workflow", "statistical_test": "workflow",
                  "p7_analysis": "workflow_p7", "workflow_capability_result": "workflow_capability"}
POST_ESTIMATION_ARTIFACT_TYPES = tuple(_RESULT_PREFIX)


def register_file(run_root, entries, key, path, kind, step, inputs):
    previous = registered_product(run_root, entries, key, path, kind, step, inputs)
    record = artifact_record(run_root, key, path, kind, step, inputs)
    if previous is None:
        entries.append(record.to_dict())
    elif previous.get("sha256") != record.sha256:
        raise WorkflowExecutionError("workflow-derived artifact binding changed")
    return record.sha256


def register_workflow_artifact(run_root, *, artifact_id, path, artifact_type, step, inputs,
                               lineage=None, companion=None, metadata=None):
    """Register the table and its companion together or leave the index unchanged."""
    with product_publication(run_root) as entries:
        if lineage:
            require_publication_source(run_root, entries, lineage["artifact_id"], lineage["sha256"],
                                       lineage.get("generation"), recheck_metadata=True)
        digest = register_file(run_root, entries, artifact_id, path, artifact_type, step, inputs)
        if companion:
            from ...artifacts import json_output_bytes

            key, target, kind = companion
            parents = [*inputs, artifact_id]
            if metadata is None:
                register_file(run_root, entries, key, target, kind, step, parents)
            else:
                publish_result(run_root, entries, key, target, kind, step, parents,
                               json_output_bytes({**metadata, "data_sha256": digest}))
        return digest


def workflow_product_id(workflow_id, step, kind):
    return product_address(workflow_id, step.operation_id, step.fingerprint, kind)


def addressed_by_workflow(key, kind):
    return (isinstance(key, str) and key.startswith(_RESULT_PREFIX[kind] + "_")
            and re.search(r"_[0-9a-f]{16}_[0-9a-f]{24}\Z", key) is not None)


def product_address(workflow_id, operation_id, step_fingerprint, kind):
    workflow = hashlib.sha256(workflow_id.encode("utf-8")).hexdigest()[:16]
    operation = str(operation_id).replace(".", "_")
    fingerprint = str(step_fingerprint).removeprefix("sha256:")[:24]
    return f"{_RESULT_PREFIX[kind]}_{operation}_{workflow}_{fingerprint}"


def require_publication_source(run_root, entries, artifact_id, digest, generation, *,
                               error=WorkflowExecutionError, recheck_metadata=False):
    if generation is None:
        return
    from ...data_operations.source_cache import same_table

    path = generation[0]
    relative = path.relative_to(run_root).as_posix()
    try:
        source = registered_entry(entries, artifact_id, relative, sha256=digest)
    except ValueError as exc:
        raise error("The selected source changed before publication") from exc
    if not source or path.resolve() != path:
        raise error("The selected source changed before publication")
    if not same_table(generation, digest, recheck_metadata=recheck_metadata):
        raise error("The selected source changed before publication")


def publish_workflow_product(run_root, step, lineage, key, path, kind, payload):
    """Publish one content-bound result under the registry writer lock, including on retry."""
    from ...artifacts import json_output_bytes

    observed = lineage.get("model_inputs", {})
    with product_publication(run_root, read_owners={key[0] for key in observed}) as entries:
        if observed:
            from ...postestimation.comparison_data import check_published_model_inputs

            check_published_model_inputs(observed, run_root, entries)
        require_publication_source(run_root, entries, lineage["artifact_id"], lineage["sha256"],
                                   lineage.get("generation"), recheck_metadata=True)
        return publish_result(run_root, entries, key, path, kind, step.operation_id, [str(lineage["artifact_id"])],
                              json_output_bytes(payload))


@contextmanager
def product_publication(run_root, *, read_owners=()):
    from ...artifact_index import artifact_index_transaction
    from ...repository.run_repository import validate_artifacts_index

    try:
        with artifact_index_transaction(run_root, read_owners=read_owners) as index:
            yield validate_artifacts_index(index)["artifacts"]
    except (AttributeError, KeyError, OSError, PinnedRunError, TypeError, ValueError) as exc:
        raise WorkflowExecutionError("workflow product cannot be published or its identity changed") from exc


def registered_product(run_root, entries, key, path, kind, step, inputs):
    relative = path.relative_to(run_root).as_posix()
    if path.is_symlink() or path.parent.resolve() != path.parent.absolute():
        raise WorkflowExecutionError("workflow product must be owned by its selected run")
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise WorkflowExecutionError("workflow product must be a singly linked file")
    try:
        match = registered_entry(entries, key, relative, kind, step=step, inputs=inputs)
    except ValueError as exc:
        raise WorkflowExecutionError("workflow product binding changed or is duplicated") from exc
    if not match:
        return None
    if not path.is_file():
        raise WorkflowExecutionError("workflow product must be a registered file")
    return match


def publish_result(run_root, entries, key, path, kind, step, inputs, raw):
    from ... import __version__
    from ...artifacts import durable_file
    from ...domain import ArtifactRecord

    previous = registered_product(run_root, entries, key, path, kind, step, inputs)
    digest = hashlib.sha256(raw).hexdigest()
    record = ArtifactRecord(artifact_id=key, path=path.relative_to(run_root).as_posix(), artifact_type=kind, step=step,
                            inputs=inputs, sha256=digest, code_version=__version__).to_dict()
    if previous or path.exists():
        existing = previous or record
        if path.suffix == ".json":
            stored = read_workflow_product(run_root, existing, lookup=lambda name: indexed_records(entries).get(name),
                                           publishing_digest=digest)
            if existing.get("sha256") != digest:
                from ...research_contracts import same_request

                if not same_request(stored, json.loads(raw)):
                    raise WorkflowExecutionError("workflow product path is occupied")
                return previous["sha256"]
        elif existing.get("sha256") != digest or sha256_file(path) != digest:
            raise WorkflowExecutionError("workflow product path is occupied")
    else:
        with durable_file(path, binary=True, require_identical=True) as stream:
            stream.write(raw)
    if not previous:
        entries.append(record)
    return digest
