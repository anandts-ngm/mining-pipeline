"""``magnetics.package``: A4 sheets and one PDF of a finished ``magnetics.process`` run.

The workflow only orchestrates. Its native specification names the licence boundary, the
terrain under the maps and the areas to draw closer; the run is drawn by
``products.magnetics_package`` and nothing of it is recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["execute", "source_paths"]


def _resolve(value, base: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base / path).resolve()


def execute(spec_path: Path, magnetics_run: Path, output: Path) -> dict[str, Any]:
    """Draw the run in ``magnetics_run`` (its scientific folder) into ``output/package``."""

    from mining_pipeline.engine.workflows.mineral_systems import read_layer_in
    from mining_pipeline.products.magnetics_package import PackageSpec, write_package

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    facts = write_package(
        Path(magnetics_run).resolve(),
        Path(output),
        spec,
        boundary=read_layer_in(_resolve(spec.boundary, base), None, spec.epsg),
        details=[
            (
                item.name,
                read_layer_in(
                    _resolve(item.path, base), item.layer, spec.epsg
                ).geometry.union_all(),
            )
            for item in spec.detail_areas
        ],
        terrain=_resolve(spec.terrain, base) if spec.terrain else None,
    )
    return {
        "run": facts["run_id"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "detail_areas": {
            item["name"]: {"block_id": item["block_id"], "area_covered": item["area_covered"]}
            for item in facts["detail_areas"]
        },
        "qualification": "Presentation of a finished magnetics run: every grid value, pick and "
        "Euler solution drawn is the run's own; the sheets colour them with the current shared "
        "colour standard and compute nothing.",
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the boundary, the terrain and the detail areas."""

    found = [_resolve(spec[key], base) for key in ("boundary", "terrain") if spec.get(key)]
    found += [_resolve(item["path"], base) for item in spec.get("detail_areas", [])]
    return [path for path in dict.fromkeys(found) if path.exists()]
