"""``ip.package``: A4 sheets of the 2.5-D DC/IP sections, and joint 3-D models, of finished
``ip.process`` runs.

The workflow only orchestrates. The runs are read by ``core.ip.package`` and drawn by
``products.ip_package``; nothing of the runs' results is recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.engine.workflows.mineral_systems import read_layer_in

__all__ = ["execute", "source_paths"]


def execute(spec_path: Path, output: Path, *, ip_runs, ip_volume_runs=()) -> dict[str, Any]:
    """Draw the lines of the runs in ``ip_runs`` (their scientific folders) into ``output``, with
    the joint 3-D models of ``ip_volume_runs`` beside them; ``spec_path`` holds the presentation
    settings (``core.ip.package.PackageSpec``)."""

    from mining_pipeline.core.ip.package import PackageSpec, read_runs, read_volume
    from mining_pipeline.products.ip_package import write_package

    if not ip_runs:
        raise ValueError("ip.package needs at least one ip.process run in ip_runs")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    lines = read_runs([Path(run) for run in ip_runs], spec.epsg)
    boundary = read_layer_in(beside(spec.boundary, base), None, spec.epsg)
    details = [
        (
            area.name,
            read_layer_in(beside(area.path, base), area.layer, spec.epsg).geometry.union_all(),
            area.lines,
        )
        for area in spec.detail_areas
    ]
    facts = write_package(
        lines,
        Path(output),
        project=spec.project,
        epsg=spec.epsg,
        boundary=[geometry for geometry in boundary.geometry if geometry is not None],
        terrain=beside(spec.terrain, base) if spec.terrain else None,
        details=details,
        volumes=[read_volume(Path(run)) for run in ip_volume_runs],
    )
    return {
        "runs": [run["run_id"] for run in facts["runs"]],
        "lines": [line["line_id"] for line in facts["lines"]],
        "detail_areas": {item["name"]: item["lines"] for item in facts["detail_areas"]},
        "package": facts["pdf"],
        "area_packages": facts["area_pdfs"],
        "sheets": len(facts["pages"]),
        "volumes": [volume["run_id"] for volume in facts["volumes"]],
        "qualification": facts["qualification"],
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the licence boundary, the terrain and the detail
    areas."""

    found = [beside(spec[key], base) for key in ("boundary", "terrain") if spec.get(key)]
    found += [
        beside(item["path"], base) for item in spec.get("detail_areas", []) if item.get("path")
    ]
    return [path for path in dict.fromkeys(found) if path.exists()]
