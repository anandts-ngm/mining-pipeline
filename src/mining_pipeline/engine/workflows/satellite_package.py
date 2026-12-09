"""``remote-sensing.package``: a sealed ``remote-sensing.process`` run drawn as its package.

The workflow only orchestrates. Its native specification (``products.satellite_package
.PackageSpec``) names the licence, its detail areas, the terrain under the maps and the
mineral-system library whose words say what each product measures; the run is read by
``products.satellite_run`` and drawn by ``products.satellite_package``, and nothing of it is
recalculated. Where the mineral-system mapping read from the run is named
(``mineral_systems_run``), the package is refused unless that mapping read this very run with
this library (:func:`check_mapping`), so the two packages never describe different scenes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside

__all__ = ["check_mapping", "execute", "source_paths"]

#: The operation whose runs the mineral-system package draws, and this package checks against.
MAPPING = "interpretation.mineral-systems"


def check_mapping(satellite_run: Path, mineral_systems_run: Path, library) -> str:
    """The run id of the mineral-system mapping in ``mineral_systems_run`` (its scientific
    folder), refused unless it is a mapping that read ``satellite_run`` (as its operation
    recorded the input, ``package_layers.bound_input``) with the ``library`` version the package
    quotes: a satellite package drawn from one run beside a mapping read from another (at
    Nudengiin Khar the 10 m run of 17 November beside the mapping of the run of 13 November)
    describes scenes the mapping never read."""

    import os

    from mining_pipeline.core.remote_sensing.mineral_systems import SUMMARY_FILE
    from mining_pipeline.engine.workflows.package_layers import bound_input
    from mining_pipeline.products import sheet_package
    from mining_pipeline.strict_json import load_json

    folder, run_id = sheet_package.run_folder(Path(mineral_systems_run), MAPPING, SUMMARY_FILE)
    read = bound_input(folder, "satellite_run")

    def same(path: Path) -> str:
        return os.path.normcase(str(Path(path).resolve()))

    if same(read) != same(satellite_run):
        raise ValueError(
            f"the mineral-system mapping {run_id} read the satellite run in {read}, not the one "
            f"drawn here ({satellite_run}): draw the run the mapping read, or map this run again"
        )
    summary = load_json(folder / SUMMARY_FILE, label="mineral systems")
    version = str(summary["library"]["version"])  # ty: ignore[not-subscriptable]
    if version != library.version:
        raise ValueError(
            f"the mineral-system mapping {run_id} read library {version}, the package quotes "
            f"{library.version}: name the library the mapping read"
        )
    return run_id


def execute(
    spec_path: Path,
    satellite_run: Path,
    output: Path,
    *,
    mineral_systems_run: Path | None = None,
) -> dict[str, Any]:
    """Draw the run in ``satellite_run`` (its scientific folder) into ``output/package``. Its
    Sentinel-2 natural colour, where it holds one, is also the maps' faded background. Where
    ``mineral_systems_run`` is given, the mapping must have read this run
    (:func:`check_mapping`)."""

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
    library = load_library(beside(spec.library, base))
    runs = [folder]
    mapping = None
    if mineral_systems_run is not None:
        mapping = check_mapping(folder, Path(mineral_systems_run), library)
        runs.append(Path(mineral_systems_run).resolve())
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
        library=library,
        provenance=package_lineage(spec, base, runs, own),
        background=background(folder, boundary=drawn["boundary"], terrain=drawn["terrain"]),
    )
    return {
        "run": facts["run_id"],
        "mineral_systems_run": mapping,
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
        "compute nothing. Descriptive: neither the deposit maps nor the deposit hypotheses score "
        "the satellite products.",
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the boundary, the terrain, the detail areas, the
    mineral-system library and the governance records its Sources read."""

    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    if spec.get("library"):
        found.append(beside(spec["library"], base))
    return [path for path in dict.fromkeys(found) if path.exists()]
