"""Bounded benchmark retention: durable numbers/manifests, then authorized cleanup."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile

PREVIOUS_RELEASE = 'v1.9.2.1'
CANDIDATE_RELEASE = 'v1.9.2.2'
OCTOBER_BASELINE_RELEASE, OCTOBER_CANDIDATE_RELEASE = 'v1.9.0', 'v1.9.1'
OCTOBER_BASELINE_COMMIT = '402d2d3eac3695d836255a424372930850b73a95'
MIN_FREE_BYTES = 5_000_000_000  # User-approved floor, 2026-10-27.
PRIMARY_MODELS = {'ols_1', 'panel_ols_1', 'iv_2sls_1', 'did_1', 'survival_cox_1'}


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inventory(tree, *, exclude=(), hashes=True, registered_input=None):
    result = []
    known = {}
    if registered_input:
        source, sha = registered_input
        stat = source.stat()
        known[(stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)] = sha
    for path in sorted(tree.rglob('*')):
        if any(path == p or p in path.parents for p in exclude):
            continue
        if path.is_symlink():
            raise ValueError(f'symlink in evidence tree: {path}')
        if path.is_file():
            stat = path.stat()
            item = dict(path=str(path.relative_to(tree)), size=stat.st_size,
                        mtime_ns=stat.st_mtime_ns, inode=stat.st_ino, device=stat.st_dev)
            if hashes:
                identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                if identity not in known:
                    known[identity] = digest(path)
                item['sha256'] = known[identity]
                if path.stat().st_mtime_ns != stat.st_mtime_ns:
                    raise ValueError(f'file changed during hashing: {path}')
            result.append(item)
    return result


def snapshot(tree, *, record_id, metadata, kind='tree', exclude=(), registered_input=None):
    tree = tree.absolute()
    files = inventory(tree, exclude=exclude, registered_input=registered_input)
    return dict(schema_version=1, record_id=record_id, kind=kind, tree=str(tree),
                observed_at=datetime.now(timezone.utc).isoformat(), metadata=metadata,
                file_count=len(files), tree_bytes=sum(f['size'] for f in files), files=files)


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def append_record(ledger, record):
    ledger.parent.mkdir(parents=True, exist_ok=True)
    if any(r['record_id'] == record['record_id'] for r in read_records(ledger)):
        raise ValueError(f'duplicate record id: {record["record_id"]}')
    value = dict(record, record_sha256=hashlib.sha256(_encoded(record)).hexdigest())
    with ledger.open('ab') as stream:
        stream.write(_encoded(value)+b'\n')
        stream.flush()
        os.fsync(stream.fileno())
    return value


def read_records(ledger):
    if not ledger.exists():
        return []
    records, seen = [], set()
    with ledger.open() as stream:
        for line in stream:
            value = json.loads(line)
            checksum = value.pop('record_sha256')
            if checksum != hashlib.sha256(_encoded(value)).hexdigest():
                raise ValueError('journal checksum mismatch')
            if value['record_id'] in seen or value['file_count'] != len(value['files']):
                raise ValueError('journal count mismatch')
            seen.add(value['record_id'])
            value['record_sha256'] = checksum
            records.append(value)
    return records


def _local_store(path):
    return next((parent for parent in path.resolve().parents if parent.name == 'local'), None)


@lru_cache(maxsize=512)
def _input_digest_at_identity(path, device, inode, size, change_time_ns):
    return digest(path)


def _registered_digests(directory, sizes):
    found = set()
    for source in directory.rglob('*'):
        if not source.is_file() or source.stat().st_size not in sizes:
            continue
        manifest = source.with_name('source.json')
        if manifest != source and manifest.is_file():
            data = json.loads(manifest.read_bytes())
            if isinstance(data, dict):
                identity = data.get('source_stat') or {}
                st = source.stat()
                if (Path(data.get('source', '')).name == source.name
                        and (identity.get('size'), identity.get('mtime_ns'), identity.get('inode'))
                        == (st.st_size, st.st_mtime_ns, st.st_ino) and data.get('sha256')):
                    found.add(data['sha256'])
                    continue
        st = source.stat()
        found.add(_input_digest_at_identity(source, st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns))
    return found


def archive_verified(tree, archive, files):
    """Publish a verified archive without overwriting an existing representative."""
    local = _local_store(tree) or _local_store(archive) or Path(__file__).resolve().parents[1] / 'local'
    registered = _registered_digests(local / 'perf-inputs', {item['size'] for item in files})
    omitted = {item['path']: item['sha256'] for item in files if item['sha256'] in registered}
    included = [item for item in files if item['path'] not in omitted]
    expected = {item['path']: (item['size'], item['sha256']) for item in included}
    manifest = 'registered-inputs.json'
    if omitted:
        if any(item['path'] == manifest for item in files):
            raise ValueError('reserved registered input manifest name in evidence tree')
        references = _encoded(omitted)
        expected[manifest] = (len(references), hashlib.sha256(references).hexdigest())
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.exists() or archive.is_symlink():
        raise FileExistsError(archive)
    with tempfile.TemporaryDirectory(prefix='.perf-archive-', dir=archive.parent) as staged:
        candidate = Path(staged) / archive.name
        with tarfile.open(candidate, 'w:gz', compresslevel=1, dereference=True) as tar:
            if omitted:
                info = tarfile.TarInfo(manifest)
                info.size = len(references)
                tar.addfile(info, io.BytesIO(references))
            for item in included:
                tar.add(tree/item['path'], arcname=item['path'], recursive=False)
        actual = {}
        with tarfile.open(candidate, 'r:gz') as tar:
            for member in tar:
                if not member.isfile() or member.name not in expected:
                    raise ValueError('unexpected archive member')
                with tar.extractfile(member) as stream:
                    sha = hashlib.file_digest(stream, 'sha256').hexdigest()
                actual[member.name] = (member.size, sha)
        if actual != expected:
            raise ValueError('archive verification failed')
        with candidate.open('r+b') as stream:
            checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
            size = os.fstat(stream.fileno()).st_size
            os.fsync(stream.fileno())
        os.link(candidate, archive)
        directory_fd = os.open(archive.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    return dict(path=str(archive), sha256=checksum, verified_files=len(actual), bytes=size)


def check_legacy_root(root, parent):
    if root.is_symlink():
        raise ValueError('symlink cleanup root')
    allowed = (root.name.startswith(('fixed-ab-', 'isolated-', 'profile-')) or
               (root.name.startswith('panel-') and root.name.endswith('-trace')) or
               root.name in {'panel-evidence-profile', 'ar-verified-1m'})
    if root.parent.absolute() != parent.absolute() or not allowed or not root.is_dir():
        raise ValueError(f'root is not authorized for cleanup: {root}')


def verify_tree_records(root, records):
    expected = {}
    for record in records:
        for item in record['files']:
            path = Path(record['tree'])/item['path']
            key = str(path.relative_to(root))
            if key in expected:
                raise ValueError('duplicate file coverage')
            expected[key] = {k:v for k,v in item.items() if k != 'sha256'} | {'path': key}
    actual = {f['path']:f for f in inventory(root, hashes=False)}
    if actual != expected:
        raise ValueError(f'files changed or missing from journal: {root}')
    return len(actual)


def remove_recorded_tree(root, *, parent, ledger, expected_ids):
    check_legacy_root(root, parent)
    ids = set(expected_ids)
    records = [r for r in read_records(ledger) if r['record_id'] in ids]
    if {r['record_id'] for r in records} != ids:
        raise ValueError('journal record count mismatch before removal')
    count = verify_tree_records(root.absolute(), records)
    shutil.rmtree(root)
    return count


def aggregate_summary(value):
    if isinstance(value, (dict, list)) and len(value) > 256:
        return dict(omitted_observation_items=len(value),
                    retained_identity='original file SHA256 in files manifest')
    if isinstance(value, dict):
        return {k:aggregate_summary(v) for k,v in value.items()}
    if isinstance(value, list):
        return [aggregate_summary(v) for v in value]
    return value


def major_results(run):
    models, tests = {}, {}
    native = {path.stem:aggregate_summary(json.loads(path.read_text()))
              for path in sorted((run/'model_results').glob('checks_*.json'))}
    if native:
        tests['native_checks'] = native
    for path in sorted((run/'model_results').glob('*.json')):
        if path.stem not in PRIMARY_MODELS:
            continue
        packet = json.loads(path.read_text())
        models[path.stem] = aggregate_summary(packet)
        coefficients = packet.get('coefficients', {})
        if isinstance(coefficients, dict):
            tests[path.stem] = {term:dict(estimate_over_se=c['estimate']/c['std_error'],
                                         definition='derived from reported estimate / std_error')
                                for term, c in coefficients.items()
                                if isinstance(c, dict) and c.get('estimate') is not None and c.get('std_error')}
    return models, tests


def _version(root, project, report, baseline_version, candidate_version, baseline_commit):
    label = project.parent.name
    lane = label[0] if label.startswith(('A', 'B')) else None
    if lane and report.get('revisions'):
        role = 'baseline' if lane == 'A' else 'candidate'
        return (report.get('versions', {}).get(role, baseline_version if lane == 'A' else candidate_version),
                report['revisions'][role], 'ab_report')
    if root.name == 'profile-baseline':
        return baseline_version, baseline_commit, 'historical_baseline_profile'
    return candidate_version, None, 'historical_commit_not_recorded'


def migrate_legacy(parent, destination, *, baseline_version=OCTOBER_BASELINE_RELEASE, candidate_version=OCTOBER_CANDIDATE_RELEASE,
                   baseline_commit=OCTOBER_BASELINE_COMMIT):
    """Only the human-authorized direct children; untouched siblings stay put."""
    parent, destination = parent.absolute(), destination.absolute()
    destination.mkdir(parents=True, exist_ok=True)
    ledger = destination/'legacy-measurements.jsonl'
    if ledger.exists():
        raise FileExistsError('Preserve the previous migration; inspect its completion report before resuming')
    free_before = shutil.disk_usage(parent).free
    roots = []
    for root in sorted(parent.iterdir()):
        if root.is_dir() or root.is_symlink():
            try:
                check_legacy_root(root, parent)
            except ValueError:
                if root.is_symlink() and root.name.startswith(('fixed-ab-', 'isolated-', 'profile-')):
                    raise
                continue
            roots.append(root)
    groups, all_records, representatives = {}, [], {}
    for root in roots:
        summary = root/'ab-results.json'
        report = json.loads(summary.read_text()) if summary.exists() else {}
        projects = sorted({p.parent.parent for p in root.glob('**/runs/*') if p.is_dir()})
        group = []
        for project in projects:
            runs = sorted(p for p in (project/'runs').iterdir() if p.is_dir())
            if len(runs) != 1:
                raise ValueError('legacy project must contain exactly one benchmark run')
            run = runs[0]
            metrics = project.parent/'metrics.json'
            metadata = json.loads(metrics.read_text()) if metrics.exists() else {}
            manifest = run/'run_manifest.json'
            manifest = json.loads(manifest.read_text()) if manifest.exists() else {}
            case = metadata.get('case') or {'panel_ols':'panel','iv_2sls':'iv','survival_cox':'cox'}.get(manifest.get('requested_model_type'), manifest.get('requested_model_type'))
            if case is None and project.relative_to(root).parts[0] in {'panel','iv','did','cox','ols'}:
                case = project.relative_to(root).parts[0]
            release, commit, origin = _version(root, project, report, baseline_version, candidate_version, baseline_commit)
            models, tests = major_results(run)
            metadata.update(case=case, version=release, version_commit=commit, commit_source=origin,
                            seconds=metadata.get('seconds'), ru_maxrss=metadata.get('ru_maxrss'),
                            tracemalloc_peak_bytes=metadata.get('tracemalloc_peak_bytes'),
                            candidate_diff_sha256=report.get('candidate_diff_sha256'),
                            status=metadata.get('status',manifest.get('status','interrupted_or_unrecorded')),
                            run_root=str(run), major_results=models, test_statistics=tests,
                            historical_rss_acceptance='invalid; retained only as raw measurement',
                            run_bytes=sum(p.stat().st_size for p in run.rglob('*') if p.is_file()))
            record = snapshot(project, record_id=str(project.relative_to(parent)), metadata=metadata, kind='workflow_run')
            append_record(ledger, record)
            group.append(record)
            if case and metadata['status'] == 'completed':
                key = (case, release)
                rank = (3 if root.name == 'isolated-v2-panel-time' else 2 if root.name == 'fixed-ab-3' else 1)
                if key not in representatives or rank > representatives[key][0]:
                    representatives[key] = (rank, record, run)
        if root.name == 'ar-verified-1m':
            for path in sorted(root.glob('*.json')):
                value = json.loads(path.read_text())
                if 'seconds' in value and 'result' in value:
                    record = dict(schema_version=1, record_id=str(path.relative_to(parent)), kind='ar_timing',
                                  tree=str(root), observed_at=datetime.now(timezone.utc).isoformat(),
                                  metadata=value | {'version_commit':None, 'commit_source':'historical_commit_not_recorded'},
                                  file_count=0, tree_bytes=0, files=[])
                    append_record(ledger, record)
                    group.append(record)
        control = snapshot(root, record_id=root.name+'/controls', metadata=report,
                           kind='legacy_controls', exclude=projects)
        append_record(ledger, control)
        group.append(control)
        # Preserve logs, scripts, small control JSON and profiler data separately
        # from the journal so all original reproduction commands remain usable.
        for item in control['files']:
            source = root/item['path']
            if source.suffix == '.csv':
                continue  # fixed input is retained separately before cleanup
            target = destination/'controls'/root.name/item['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            if digest(target) != item['sha256']:
                raise ValueError('retained control digest mismatch')
        verify_tree_records(root, group)
        groups[root] = [r['record_id'] for r in group]
        all_records.extend(group)
    saved = read_records(ledger)
    if len(saved) != len(all_records):
        raise ValueError('global journal count mismatch')
    verified_files = sum(r['file_count'] for r in saved)
    archives = {}
    for (case, release), (_, record, run) in sorted(representatives.items()):
        files = [dict(f, path=str(Path(f['path']).relative_to(run.relative_to(Path(record['tree'])))))
                 for f in record['files'] if (Path(record['tree'])/f['path']).is_relative_to(run)]
        archive = _representative_path(destination/'representatives', release, case)
        if archive.is_file():
            archives[f'{release}:{case}'] = {'path': str(archive), 'origin': 'existing_release_sample'}
        else:
            archives[f'{release}:{case}'] = archive_verified(run, archive, files) | {'record_id':record['record_id']}
    # Every CSV outside run/project trees must have its fixed source preserved.
    # The caller creates canonical inputs before entering this destructive step.
    canonical = parent.parent/'perf-inputs'
    input_digests = {digest(p) for p in canonical.rglob('*.csv')} if canonical.exists() else set()
    for record in saved:
        if record['kind'] == 'legacy_controls':
            for item in record['files']:
                if item['path'].endswith('.csv') and item['sha256'] not in input_digests:
                    raise ValueError(f'unpreserved fixed input: {item["path"]}')
    report = dict(jsonl=str(ledger), records=len(saved), workflow_runs=sum(r['kind']=='workflow_run' for r in saved),
                  ar_timings=sum(r['kind']=='ar_timing' for r in saved), verified_file_count=verified_files,
                  logical_bytes=sum(r['tree_bytes'] for r in saved), roots=[str(p) for p in roots],
                  representative_archives=archives, free_before_bytes=free_before)
    (destination/'cleanup-preflight.json').write_text(json.dumps(report, indent=2))
    for root, ids in groups.items():
        remove_recorded_tree(root, parent=parent, ledger=ledger, expected_ids=ids)
    report.update(free_after_bytes=shutil.disk_usage(parent).free, deleted_roots=len(roots))
    report['free_space_increase_bytes'] = report['free_after_bytes']-free_before
    (destination/'cleanup-result.json').write_text(json.dumps(report, indent=2))
    return report


def require_space(path, *, allow_low_space=False):
    while not path.exists():
        path = path.parent
    free = shutil.disk_usage(path).free
    if free < MIN_FREE_BYTES and not allow_low_space:
        raise SystemExit(f'Only {free/1e9:.3f} GB free; {MIN_FREE_BYTES/1e9:g} GB minimum. Measurement not started.')
    return free


def create_active_project(active: Path):
    """Create a benchmark project only under a reserved active tree."""
    if active.name != 'active' or active.is_symlink() or not active.is_dir():
        raise ValueError('reserve the campaign active directory before creating a benchmark project')
    from workbench.projects import create_project

    (active / 'benchmark').mkdir(exist_ok=False)
    return create_project(active, 'benchmark')


def retain_worker_logs(active: Path, destination: Path, *, additional_paths=()) -> list[dict]:
    """Retain readable failure evidence before the journal-authorized tree cleanup."""
    destination.mkdir(parents=True, exist_ok=False)
    records = []
    additional = set(additional_paths)
    for source in sorted(active.rglob("*")):
        if not source.is_file() or not (source in additional or source.suffix == ".log"
                                       or source.name in {"workflow_log.jsonl", "metrics.json"}):
            continue
        if source.is_symlink():
            raise ValueError("symlink_worker_log")
        relative = source.relative_to(active)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        before = digest(source)
        with source.open("rb") as original, target.open("xb") as retained:
            shutil.copyfileobj(original, retained)
            retained.flush()
            os.fsync(retained.fileno())
        if before != digest(target) or before != digest(source):
            raise ValueError("worker_log_copy_verification_failed")
        records.append({"relative_path": str(relative), "path": str(target),
                        "bytes": target.stat().st_size, "sha256": before})
    return records


def _representative_path(archive_dir, version, case):
    local = _local_store(archive_dir)
    if local is not None:
        if any(not value or Path(value).name != value or value in {'.', '..'} for value in (version, case)):
            raise ValueError('expected a release and family name without path components')
        archive_dir = local / 'perf-evidence' / 'representatives' / case
    return archive_dir/f'{version}-{case}.tar.gz'


def finalize_active(active, *, ledger, record_id, metadata, archive_dir, version, case):
    if active.name != 'active' or active.is_symlink():
        raise ValueError('only the designated active benchmark tree can be removed')
    run = Path(metadata['run_root'])
    if not run.is_relative_to(active):
        raise ValueError('run root outside active benchmark tree')
    models, tests = major_results(run)
    metadata = metadata | {'version':version, 'case':case, 'major_results':models, 'test_statistics':tests}
    registered_input = ((Path(metadata['input_source']), metadata['input_sha256'])
                        if metadata.get('input_source') else None)
    record = snapshot(active, record_id=record_id, metadata=metadata, kind='workflow_run',
                      registered_input=registered_input)
    append_record(ledger, record)
    saved = [r for r in read_records(ledger) if r['record_id'] == record_id]
    if len(saved) != 1:
        raise ValueError('active journal count mismatch')
    verify_tree_records(active, saved)
    archive = _representative_path(archive_dir, version, case)
    existing = archive.exists()
    if metadata.get('status') != 'failed' and not archive.exists():
        run_files = [dict(f, path=str(Path(f['path']).relative_to(run.relative_to(active))))
                     for f in record['files'] if (active/f['path']).is_relative_to(run)]
        archive_verified(run, archive, run_files)
    representative_bytes = archive.stat().st_size if archive.is_file() else 0
    shutil.rmtree(active)
    return dict(journal_record_id=record_id, recorded_files=record['file_count'],
                recorded_tree_bytes=record['tree_bytes'], representative=str(archive),
                representative_bytes=representative_bytes,
                representative_origin='existing_release_sample' if existing else 'this_run')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--migrate-20261020', action='store_true', required=True)
    parser.add_argument('--baseline-version', default=OCTOBER_BASELINE_RELEASE, help='release of the historical October baseline')
    parser.add_argument('--candidate-version', default=OCTOBER_CANDIDATE_RELEASE)
    parser.add_argument('--baseline-commit', default=OCTOBER_BASELINE_COMMIT)
    args = parser.parse_args()
    base = Path.cwd()/'local/perf-regression-2026-10-20'
    print(json.dumps(migrate_legacy(base, Path.cwd()/'local/perf-evidence', baseline_version=args.baseline_version,
                                    candidate_version=args.candidate_version, baseline_commit=args.baseline_commit), indent=2))


if __name__ == '__main__':
    main()
