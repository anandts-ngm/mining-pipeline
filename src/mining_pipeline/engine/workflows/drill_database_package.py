"""``drilling.database-package``: A4 sheets and one PDF of a finished ``drilling.database`` run.

The workflow only orchestrates. Its native specification names the terrain under the plan, the
outlines drawn on it and the elements of the strip logs; the run is drawn by
``products.drill_database_package`` and nothing of it is recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["execute", "source_paths"]


def _resolve(value, base: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base / path).resolve()


def execute(spec_path: Path, database_run: Path, output: Path) -> dict[str, Any]:
    """Draw the run in ``database_run`` (its scientific folder) into ``output/package``."""

    from mining_pipeline.engine.workflows.mineral_systems import read_layer_in
    from mining_pipeline.products.drill_database_package import PackageSpec, write_package

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    facts = write_package(
        Path(database_run).resolve(),
        Path(output),
        spec,
        boundary=(
            None
            if spec.boundary is None
            else read_layer_in(_resolve(spec.boundary, base), None, spec.epsg)
        ),
        areas=[
            (
                item.name,
                read_layer_in(
                    _resolve(item.path, base), item.layer, spec.epsg
                ).geometry.union_all(),
            )
            for item in spec.areas
        ],
        terrain=_resolve(spec.terrain, base) if spec.terrain else None,
    )
    return {
        "run": facts["run_id"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "strip_logs": facts["strip_logs"],
        "qualification": "Presentation of a finished drillhole database: every interval, "
        "composite and rock class drawn is the run's own; the sheets colour them with the "
        "current shared colour standard and compute nothing.",
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the terrain, the boundary and the area outlines."""

    found = [_resolve(spec[key], base) for key in ("terrain", "boundary") if spec.get(key)]
    found += [_resolve(item["path"], base) for item in spec.get("areas", [])]
    return [path for path in dict.fromkeys(found) if path.exists()]
