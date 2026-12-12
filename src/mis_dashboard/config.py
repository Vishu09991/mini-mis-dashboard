"""Path configuration for the ingestion command and future pipeline."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RunConfig:
    input_dir: Path
    output_dir: Path
    database_path: Path
    rules_path: Path | None = None
    ingest_only: bool = False
    reconcile: bool = False
