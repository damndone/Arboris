"""Identity of the fitted model shown in the cross-run lineage forest."""
from __future__ import annotations

from collections.abc import Mapping

from ..contracts.model.result_versions import LEGACY_POLICY, V1, ResultVersions
from ..lineage.hashing import node_hash


def model_node_hashes(stage_hashes: dict[str, str], versions: Mapping[str, ResultVersions]) -> dict[str, str]:
    methods = {model: [selection.used, selection.policy] + ([selection.method_version] if selection.method_version else [])
               for model, selection in versions.items()
               if selection.method_version or (selection.used, selection.policy) != (V1, LEGACY_POLICY)}
    if not methods:
        return stage_hashes
    hashes = dict(stage_hashes)
    for stage in ("estimation", "report"):
        if stage in hashes:
            hashes[stage] = node_hash([hashes[stage]], {"model_versions": methods})
    return hashes
