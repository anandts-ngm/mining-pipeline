"""``magnetics.package``: A4 sheets and one PDF of a finished ``magnetics.process`` run.

The workflow only orchestrates. Its native specification names the licence boundary, the
terrain under the maps and the areas to draw closer; the run is drawn by
``products.magnetics_package`` and nothing of it is recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside

__all__ = ["execute", "source_paths"]


def execute(
    spec_path: Path, magnetics_run: Path, output: Path, *, satellite_run: Path | None = None
) -> dict[str, Any]:
    """Draw the run in ``magnetics_run`` (its scientific folder) into ``output/package``;
    ``satellite_run`` adds its natural colour as the maps' faded background."""

    from mining_pipeline.core.spatial.vector_io import read_boundary_in, read_layer_in
    from mining_pipeline.engine.workflows.package_layers import background, package_lineage
    from mining_pipeline.products import geology_map
    from mining_pipeline.products.magnetics_package import PackageSpec, write_package

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    run = Path(magnetics_run).resolve()
    runs = [run, *([Path(satellite_run)] if satellite_run is not None else [])]
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    boundary = read_boundary_in(beside(spec.boundary, base), spec.epsg)
    terrain = beside(spec.terrain, base) if spec.terrain else None
    facts = write_package(
        run,
        Path(output),
        spec,
        boundary=boundary,
        details=[
            (
                item.name,
                read_layer_in(
                    beside(item.path, base), item.layer, spec.epsg, feature=item.feature
                ).geometry.union_all(),
            )
            for item in spec.detail_areas
        ],
        terrain=terrain,
        provenance=package_lineage(spec, base, runs, own),
        geology=geology_map.read_all(spec.geology, base, spec.epsg),
        background=background(satellite_run, boundary=boundary, terrain=terrain),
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
    """The files the specification names: the boundary, the terrain, the detail areas and the
    governance records its Sources read (``package_layers.source_paths``)."""

    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    found += [beside(item["path"], base) for item in spec.get("detail_areas", [])]
    return [path for path in dict.fromkeys(found) if path.exists()]
