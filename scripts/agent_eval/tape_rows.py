"""Read plain or compressed provider records without retaining previous exchanges."""
import gzip
import json
from pathlib import Path


def rows(path: Path, *, answered_only=False):
    with (gzip.open(path) if path.suffix == ".gz" else path.open("rb")) as stream:
        for line in stream:
            if line.isspace():
                continue
            row = json.loads(line)
            del line
            if not answered_only or row.get("status") == 200:
                yield row
            del row
