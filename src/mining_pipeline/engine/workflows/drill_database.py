"""``drilling.database``: the drillhole database of the recent holes a specification lists.

The workflow only orchestrates. The holes are read by ``core.drilling.hole_database`` through
the same functions a drill calculation reads its recent holes with (collars, logs and core
pXRF, ``core.drilling.hole_evidence`` and ``core.drilling.core_pxrf``), and written by
``products.drill_database``. The drill-log specification it writes is checked against the
form ``drilling.log-scene`` reads before it is kept.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["execute", "source_paths"]


def _resolve(value, base: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base / path).resolve()


def execute(spec_path: Path, output: Path, *, prefix: str) -> dict[str, Any]:
    """Build the database the specification at ``spec_path`` declares into ``output``."""

    from mining_pipeline.core.drilling.hole_database import DatabaseSpec, read_database
    from mining_pipeline.engine.workflows.drill_logs import LogSpecification
    from mining_pipeline.products.drill_database import LOG_SPECIFICATION, write_database

    spec_path = Path(spec_path).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    plan = DatabaseSpec.model_validate(spec)
    database = read_database(spec, resolve=lambda value: _resolve(value, spec_path.parent))
    output = Path(output)
    summary = write_database(
        database,
        output,
        prefix=prefix,
        project=plan.project,
        scene_elements=plan.scene_elements,
    )
    LogSpecification.model_validate_json((output / LOG_SPECIFICATION).read_text(encoding="utf-8"))
    core = summary["core_pxrf"]
    return {
        "holes": [hole["hole_id"] for hole in summary["holes"]],
        "unlocated_holes": [hole["hole_id"] for hole in summary["unlocated_holes"]],
        "reference_scale": core["reference"],
        "converted_elements": core["converted_elements"],
        "converted_readings": core["converted_readings"],
        "duplicate_copies": summary["duplicates"]["copies"],
        "rock_class_test": (
            None if summary["rock_classes"] is None else summary["rock_classes"]["held_out_test"]
        ),
        "notes": summary["notes"],
        "qualification": "A record of the 2026 holes as drilled, logged, sampled and read, each "
        "value with its source file; collars and traces carry their stated basis, core pXRF "
        "readings keep their instrument, and converted readings are flagged.",
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification reads: collar sheets, logs, tables, core pXRF, terrain."""

    from mining_pipeline.core.drilling.hole_database import source_paths as database_paths

    return database_paths(spec, lambda value: _resolve(value, base))
