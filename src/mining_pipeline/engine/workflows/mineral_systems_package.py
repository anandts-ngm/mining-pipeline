"""``interpretation.mineral-systems-package``: A4 sheets and one PDF of a sealed
``interpretation.mineral-systems`` run, with the GeoPackage, class rasters, tables and QGIS
project every package writes beside them.

The workflow only orchestrates, and nothing of the mapping is recalculated. Everything the mapping
decided is read from its run (``products.mineral_systems.read_run``): the summary, the rasters
and layers, and the area it mapped; the mapped structures its specification named
(``structures``), each still holding the bytes the run read, so the lines drawn are those the
silica was measured against; and the satellite and ASTER runs it read, through its record of its
inputs (``package_layers.bound_input``), whose layers join the project as evidence and whose
natural colour lies faded under the maps. The native specification holds the drawing's own
settings (``products.mineral_systems.PackageSpec``): the terrain under the maps, the detail areas
drawn closer and where the Sources take each file's archive path and Drive origin from. The
package is drawn by ``products.mineral_systems_sheets``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside

__all__ = ["execute", "source_paths", "structures"]


def execute(spec_path: Path, mineral_systems_run: Path, output: Path) -> dict[str, Any]:
    """Draw the mapping in ``mineral_systems_run`` (its scientific folder) into
    ``output/package``."""

    from mining_pipeline.core.spatial.vector_io import read_layer_in
    from mining_pipeline.engine.workflows.package_layers import (
        background,
        bound_input,
        package_lineage,
    )
    from mining_pipeline.products.mineral_systems import PackageSpec, read_run
    from mining_pipeline.products.mineral_systems_sheets import write_package
    from mining_pipeline.strict_json import load_json

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = PackageSpec.model_validate(load_json(spec_path, label="mineral-systems package"))
    mapping = read_run(Path(mineral_systems_run).resolve())
    epsg = int(mapping.summary["epsg"])
    satellite_run = bound_input(mapping.folder, "satellite_run", optional=True)
    geology_run = bound_input(mapping.folder, "geology_run", optional=True)
    terrain = beside(spec.terrain, base) if spec.terrain else None
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = write_package(
        mapping,
        Path(output),
        terrain=terrain,
        structures=[
            (description, list(read_layer_in(path, layer, epsg).geometry.dropna()))
            for description, path, layer in structures(mapping.folder)
        ],
        details=[
            (
                item.name,
                read_layer_in(
                    beside(item.path, base), item.layer, epsg, feature=item.feature
                ).geometry.union_all(),
            )
            for item in spec.detail_areas
        ],
        provenance=package_lineage(spec, base, [mapping.folder], own),
        satellite_run=satellite_run,
        geology_run=geology_run,
        background=background(satellite_run, boundary=mapping.area, terrain=terrain),
    )
    return {
        "run": mapping.run_id,
        "project": f"{facts['folder']}/{facts['project']}",
        "package": f"{facts['folder']}/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "systems": facts["systems"],
        "qualification": "Presentation of a finished mineral-systems mapping: every class, "
        "candidate area, zone and number drawn is the run's own, read from its files; the "
        "sheets colour them with the current shared colour standard and compute nothing.",
    }


def structures(run: Path) -> list[tuple[str, Path, str | None]]:
    """The mapped structure layers the mapping in ``run`` (its scientific folder) measured the
    silica against, as (description, file, layer), from the specification the run recorded
    (``Operation_Native_Spec.json``). Each file must still hold the bytes the run read
    (``run_specification.run_file``): lines drawn from a changed file would not be the ones the
    run's attribution measured."""

    from mining_pipeline.core.datasets.run_specification import NATIVE_SPEC, run_file
    from mining_pipeline.core.remote_sensing.mineral_systems import Structure
    from mining_pipeline.strict_json import load_json

    record = Path(run) / NATIVE_SPEC
    if not record.is_file():
        raise ValueError(f"{run} holds no record of the specification it read ({NATIVE_SPEC})")
    document = load_json(record, label="mineral-systems specification")
    named = document.get("structures") if isinstance(document, dict) else None
    if not isinstance(named, list | None):
        raise ValueError(f"{record} names its structures as no list")
    declared = [Structure.model_validate(value) for value in named or []]
    return [(item.description, run_file(Path(run), item.path), item.layer) for item in declared]


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the terrain, the detail areas and the governance
    records its Sources read (``package_layers.source_paths``)."""

    from mining_pipeline.engine.workflows import package_layers

    return package_layers.source_paths(spec, base)
