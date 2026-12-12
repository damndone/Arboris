"""Visit projected rows while verifying the registered Parquet byte stream."""
from __future__ import annotations

import hashlib
import io
import json
import os
from itertools import islice
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from ..data_v2 import complete_cases
from ..native_io import row_label_bytes
from .core import PostestimationRefusal


_MAX_GROUP_BYTES = 128 * 2**20
_MAX_FOOTER_BYTES = 16 * 2**20


def _label_batches(index, rows, size=1024):
    if rows is not None:
        for start in range(0, len(rows), size):
            yield index.take(rows[start:start + size])
    elif type(index) is pd.RangeIndex or type(index) is pd.Index and index.dtype == "int64":
        for start in range(0, len(index), size):
            yield index[start:start + size]
    else:
        values = iter(index)
        while batch := tuple(islice(values, size)):
            yield batch


def sample_fingerprint(index, rows=None):
    """Hash the same ordered JSON labels as the kernel while bounding temporary batches."""
    digest = hashlib.sha256(b"[")
    for position, labels in enumerate(_label_batches(index, rows)):
        if position:
            digest.update(b",")
        digest.update(row_label_bytes(labels))
    digest.update(b"]")
    return "rows-sha256:" + digest.hexdigest()


def projected_sample(raw, choose_columns):
    """Read selected model inputs from a previously authenticated snapshot."""
    source = io.BytesIO(raw)
    schema = pq.read_schema(source)
    metadata = schema.pandas_metadata or {}
    column_index = metadata.get("column_indexes", [])
    if (any(isinstance(item, str) for item in metadata.get("index_columns", []))
            or len(column_index) > 1 or any(item.get("pandas_type") != "unicode" for item in column_index)
            or any(item.get("name") != item.get("field_name") for item in metadata.get("columns", []))
            or any(field.type.num_fields for field in schema) or len(set(schema.names)) != len(schema)):
        frame = pd.read_parquet(source)
        columns = choose_columns(frame.columns)
    else:
        columns = choose_columns(pd.Index(schema.names))
        frame = pd.read_parquet(source, columns=list(dict.fromkeys(columns)))
    return complete_cases(frame, columns)


class _ForwardDigestReader:
    """Arrow seeks to column chunks. Hash skipped bytes and each returned chunk once."""

    def __init__(self, stream, size):
        self.stream = stream
        self.size = size
        self.position = 0
        self.digest = hashlib.sha256()

    @property
    def closed(self):
        return self.stream.closed

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        self.position = (0, self.position, self.size)[whence] + offset
        return self.position

    def _advance(self):
        remaining = self.position - self.stream.tell()
        if remaining < 0:
            raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "Parquet chunks are not in forward physical order")
        while remaining:
            chunk = self.stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise PostestimationRefusal("ESTIMATION_DATA_CHANGED", "the estimation dataset was truncated")
            self.digest.update(chunk)
            remaining -= len(chunk)

    def read(self, size):
        self._advance()
        if not 0 <= size <= _MAX_GROUP_BYTES or self.position + size > self.size:
            raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "the Parquet read exceeds its verified bounds")
        chunk = self.stream.read(size)
        self.digest.update(chunk)
        self.position += len(chunk)
        return chunk

    def finish(self, footer):
        start = self.size - len(footer)
        self.seek(start)
        if self.read(len(footer)) != footer:
            raise PostestimationRefusal("ESTIMATION_DATA_CHANGED", "the Parquet footer changed during projection")
        return self.digest.hexdigest()


def _generation(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def visit_parquet_sample(path: Path, digest, columns, kernel, consume):
    """Only the final return certifies the consumer's in-memory accumulation."""
    with path.open("rb") as stream:
        generation = _generation(os.fstat(stream.fileno()))
        size = generation[2]
        if size < 12:
            raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "invalid Parquet footer")
        stream.seek(-8, os.SEEK_END)
        footer = stream.read(8)
        footer_size = int.from_bytes(footer[:4], "little")
        if footer[4:] != b"PAR1" or footer_size > min(_MAX_FOOTER_BYTES, size - 12):
            raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "invalid or oversized Parquet footer")
        stream.seek(size - 8 - footer_size)
        footer = stream.read(footer_size) + footer
        metadata = pq.read_metadata(io.BytesIO(b"PAR1" + footer))
        stream.seek(0)
        reader = _ForwardDigestReader(stream, size)
        parquet = pq.ParquetFile(reader, metadata=metadata, pre_buffer=False)
        schema = parquet.schema_arrow
        pandas_info = schema.pandas_metadata or {}
        index = pandas_info.get("index_columns", [])
        if index:
            raise PostestimationRefusal("SAMPLE_UNVERIFIED", "the projected reader requires the cleaned dataset's positional index")
        required = set(columns)
        physical = [name for name in parquet.schema.names if name in required]
        if len(physical) != len(required) or set(physical) != required or any(schema.get_field_index(c) < 0 for c in columns):
            raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "the direct model columns cannot be uniquely projected")
        positions = [parquet.schema.names.index(name) for name in physical]
        for i in range(metadata.num_row_groups):
            group = metadata.row_group(i)
            chunks = [group.column(j) for j in positions]
            if any(c.file_path or c.path_in_schema != name for c, name in zip(chunks, physical)):
                raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "the projected inputs must be local scalar columns")
            if sum(max(c.total_compressed_size, c.total_uncompressed_size) for c in chunks) > _MAX_GROUP_BYTES:
                raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "the projected Parquet row group exceeds the bounded reader limit")
        labels = pandas_info.get("attributes", {}).get("variable_labels", {})
        if b"PANDAS_ATTRS" in (schema.metadata or {}):
            labels = json.loads(schema.metadata[b"PANDAS_ATTRS"]).get("variable_labels", {})
        row_hash = hashlib.sha256(b"[")
        offset = nobs = 0
        for batch in parquet.iter_batches(batch_size=1024, columns=physical, use_threads=False):
            frame = batch.to_pandas()
            frame.index = pd.RangeIndex(offset, offset + len(frame))
            offset += len(frame)
            observed = complete_cases(frame, columns)
            if observed.empty:
                continue
            if nobs:
                row_hash.update(b",")
            row_hash.update(row_label_bytes(observed.index))
            nobs += len(observed)
            consume(observed)
        row_hash.update(b"]")
        if (reader.finish(footer) != digest
                or _generation(os.fstat(stream.fileno())) != generation
                or _generation(path.stat()) != generation):
            raise PostestimationRefusal("ESTIMATION_DATA_CHANGED", "the registered estimation artifact changed")
        if (offset != metadata.num_rows or nobs != kernel["nobs"]
                or "rows-sha256:" + row_hash.hexdigest() != kernel.get("estimation_sample_fingerprint")):
            raise PostestimationRefusal("SAMPLE_UNVERIFIED", "the rows differ from the verified estimation sample")
    return labels, nobs
