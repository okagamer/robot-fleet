"""Shared JSON writer for CLI and presentation clients (no independent metrics)."""

import json
from pathlib import Path


def write_json(path: Path, value: object) -> None:
    """Write a detached JSON-compatible observation; propagate I/O/validation errors."""
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
    )
