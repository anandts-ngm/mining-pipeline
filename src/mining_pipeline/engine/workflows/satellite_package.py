"""``remote-sensing.package``: a sealed ``remote-sensing.process`` run drawn as its package.

The workflow only orchestrates. Its native specification (``products.satellite_package
.PackageSpec``) names the licence, its detail areas, the terrain under the maps and the
mineral-system library whose words say what each product measures; the run is read by
``products.satellite_run`` and drawn by ``products.satellite_package``, and nothing of it is
recalculated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside

__all__ = ["execute", "source_paths"]


def execute(spec_path: Path, satellite_run: Path, output: Path) -> dict[str, Any]:
    """Draw the run in ``satellite_run`` (its scientific folder) into ``output/package``. Its
    Sentinel-2 natural colour, where it holds one, is also the maps' faded background."""

    from mining_pipeline.core.remote_sensing.mineral_systems import load_library
    from mining_pipeline.engine.workflows.package_layers import (
        background,
        package_lineage,
        presentation_layers,
    )
    from mining_pipeline.products.satellite_package import PackageSpec, write_package
    from mining_pipeline.products.satellite_run import read_run

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    folder = Path(satellite_run).resolve()
    run = read_run(folder)
    drawn = presentation_layers(spec, base)
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = write_package(
        run,
        Path(output),
        spec,
        boundary=drawn["boundary"],
        areas=drawn["areas"],
        terrain=drawn["terrain"],
        library=load_library(beside(spec.library, base)),
        provenance=package_lineage(spec, base, [folder], own),
        background=background(folder, boundary=drawn["boundary"], terrain=drawn["terrain"]),
    )
    return {
        "run": facts["run_id"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "scenes": {
            item["scene_id"]: {
                key: item[key] for key in ("licence_covered", "usable") if key in item
            }
            for item in facts["scenes"]
        },
        "qualification": "Presentation of a finished satellite run: every product drawn is the "
        "run's own, checked against what the run sealed; the sheets colour them with the current "
        "shared colour standard, quote what each measures from the mineral-system library and "
        "compute nothing.",
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the boundary, the terrain, the detail areas, the
    mineral-system library and the governance records its Sources read."""

    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    if spec.get("library"):
        found.append(beside(spec["library"], base))
    return [path for path in dict.fromkeys(found) if path.exists()]
