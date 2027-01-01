from __future__ import annotations

from pathlib import Path

import pandas as pd

from .artifacts import write_json
from .data_v2 import is_complete_key
from .domain import ColumnMetadata, DatasetSchema


TIME_TOKENS = ("date", "time", "timestamp", "year", "month", "quarter")
ID_TOKENS = ("id", "code", "key", "gvkey", "permno", "firm", "user", "store")


def named_as_time(name: str) -> bool:
    return any(token in name.lower() for token in TIME_TOKENS)


def infer_schema(
    dataset_id: str, frames: dict[str, pd.DataFrame], run_root: Path
) -> DatasetSchema:
    columns: list[ColumnMetadata] = []
    time_candidates: dict[str, None] = {}
    id_candidates: dict[str, None] = {}
    primary_key_candidates: dict[str, None] = {}
    for source_file, frame in frames.items():
        for name in frame.columns:
            series = frame[name]
            normalized = str(name).lower()
            dtype = str(series.dtype)
            evidence: list[str] = []
            role = "categorical"
            confidence = 0.5
            if pd.api.types.is_numeric_dtype(series):
                role = "numeric_measure"
                confidence = 0.7
            if named_as_time(normalized):
                role = "time"
                confidence = 0.85
                time_candidates.setdefault(str(name), None)
                evidence.append("name_matches_time_token")
            if any(token in normalized for token in ID_TOKENS):
                role = "entity_id"
                confidence = 0.8
                id_candidates.setdefault(str(name), None)
                evidence.append("name_matches_id_token")
            if is_complete_key(series):
                primary_key_candidates.setdefault(str(name), None)
                evidence.append("unique_column")
            columns.append(
                ColumnMetadata(str(name), dtype, role, confidence, source_file, evidence)
            )
    schema = DatasetSchema(
        dataset_id,
        list(frames.keys()),
        columns,
        list(primary_key_candidates.keys()),
        list(time_candidates.keys()),
        list(id_candidates.keys()),
    )
    write_json(run_root / "staged" / "metadata_registry.json", schema.to_dict())
    return schema
