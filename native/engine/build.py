"""Explicitly build the native engine: the command-line program and the in-process library.

    .venv/bin/python native/engine/build.py

The product loads local/native-engine/libarboris_engine.*. Without that build the fast engine is
unavailable and every fit runs on the reference libraries.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    here = Path(__file__).resolve().parent
    root = here.parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=root/'local/native-engine')
    out = parser.parse_args().output_dir.resolve()
    allowed = ((root/'local').resolve(), Path(tempfile.gettempdir()).resolve(), Path('/tmp').resolve())
    if not any(out == path or path in out.parents for path in allowed):
        parser.error('build output must be under local/ or a temporary directory')
    sources = sorted(here.glob('src/*.rs'))+[here/'Cargo.toml', here/'Cargo.lock']
    command = ['cargo', 'build', '--release', '--locked', '--target-dir', str(out/'target'),
               '--manifest-path', str(here/'Cargo.toml')]
    subprocess.run(command, check=True)
    release = out/'target/release'
    built = next(path for path in release.glob('libarboris_engine.*') if path.suffix in {'.dylib', '.so', '.dll'})
    library = out/built.name
    shutil.copy2(built, library)
    source_digests = {str(path.relative_to(here)): digest(path) for path in sources}
    manifest = {'schema_version': 1, 'abi_version': 1, 'library': str(library), 'library_sha256': digest(library),
                'source_sha256': hashlib.sha256(json.dumps(source_digests, sort_keys=True).encode()).hexdigest(),
                'sources': source_digests, 'command': command}
    (out/'build-manifest.json').write_text(json.dumps(manifest, sort_keys=True, indent=2)+'\n')
    print(json.dumps({'library': str(library), 'bytes': library.stat().st_size}))


if __name__ == '__main__':
    main()
