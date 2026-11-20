"""Publish source-bound delivery evidence without changing estimation contracts.

LMM retains its admission-gated FD writer. These ordinary run products use the
same artifact owner as the other native Cox/panel/IV diagnostic products.
"""
from __future__ import annotations

from dataclasses import dataclass

from workbench.artifacts import read_json, register_artifact, write_json
from workbench.canonical import sha256_canonical
from workbench.services.completion_products import source_binding, sample_metadata
from workbench.services.pinned_run_directory import open_pinned_run_directory


@dataclass
class _FitCompletionEvidence:
    """Compact diagnostics from one fit, published against its final model packet."""

    fit_packet: dict
    payload: dict
    inputs: list[str]

    def publish(self, run_root, final_packet):
        self.payload['model_payload_sha256'] = sha256_canonical(final_packet)
        model_id = final_packet['model_id']
        path = run_root / 'model_results' / f'{model_id}.completion.json'
        write_json(path, self.payload)
        register_artifact(run_root, f'{model_id}.completion', path, 'analysis_completion_evidence',
                          'diagnostics', self.inputs)


def publish_completion_evidence(ctx, env, primary, *, point_definition, retained_positions,
                                diagnostics, diagnostic_artifact_ids=()):
    with open_pinned_run_directory(env.run_root.parent, env.run_root.name) as pinned:
        source = source_binding(pinned, ctx.data.frame, artifact_id=ctx.data.artifact_id)
    model_id = primary['model_id']
    registered = {record['artifact_id']: record['sha256']
                  for record in read_json(env.run_root / 'artifacts_index.json')['artifacts']}
    sample = sample_metadata(retained_positions, len(ctx.data.frame))
    diagnostics = {family: {k: v for k, v in value.items() if k != 'residuals'}
                   for family, value in diagnostics.items()}
    payload = {'contract': 'analysis-completion.evidence.v2', 'model_id': model_id,
        'model_type': primary['model_type'], 'nobs': primary['nobs'],
        'status': 'complete' if source else 'unavailable',
        'reason': None if source else 'source_unverified', 'source': source,
        'model_payload_sha256': None,
        'point_estimation_fingerprint': sha256_canonical(point_definition),
        'analysis_sample_fingerprint': sample['positions_sha256'],
        'sample': sample, 'diagnostics': diagnostics,
        'diagnostic_artifact_ids': list(diagnostic_artifact_ids),
        'diagnostic_artifact_sha256': {key: registered[key] for key in diagnostic_artifact_ids},
        'scientific_validity': 'not_certified'}
    if primary['model_type'] == 'iv_2sls':
        payload['point_definition'] = point_definition
    evidence = _FitCompletionEvidence(primary, payload, [model_id, ctx.data.artifact_id, *diagnostic_artifact_ids])
    pending = ctx.artifacts.get('_pending_fit_completion')
    if pending is None:
        evidence.publish(env.run_root, primary)
    else:
        # Fit-time diagnostics precede the versioned model's durable write.
        pending[model_id] = evidence
    return payload
