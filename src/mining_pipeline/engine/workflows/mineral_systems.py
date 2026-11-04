"""``interpretation.mineral-systems``: where in an area the surface assemblages of porphyry,
epithermal, skarn, VMS, iron formation and greisen systems, and quartz veins, are best expressed.

The workflow only orchestrates: the indicators of sealed ``remote-sensing.process`` and ASTER
``interpretation.geological-mapping`` runs are mapped by ``core.remote_sensing.mineral_systems``
against a declared library (``config/methodology/mineral_systems.json``) and drawn as a package
of A4 sheets, one PNG each and one PDF, with the GeoPackage, rasters, tables and QGIS project
every package writes, by ``products.mineral_systems_sheets``. The native specification holds the
mapping's settings (``core.remote_sensing.mineral_systems.MineralSystemsSpec``) and the package's
(``products.mineral_systems.PackageSpec``).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside

__all__ = ["execute", "read_layer_in", "read_spec", "source_paths"]


def execute(
    spec_path: Path,
    output: Path,
    *,
    satellite_run: Path | None = None,
    geology_run: Path | None = None,
    lineage: Callable[..., tuple[Sequence[Any], Sequence[Any]]] | None = None,
) -> dict[str, Any]:
    """Map the indicators of ``satellite_run`` and ``geology_run`` (scientific folders; at least
    one is needed) into ``output`` and draw the package.

    ``lineage`` is ``package_layers.package_lineage``, handed in by the operation's adapter:
    ``package_layers`` reads vector layers through this module (``read_layer_in``), so this
    module importing it back would tie the two into an import cycle. Without it the package's
    Sources list no file.
    """

    from mining_pipeline.core.remote_sensing import mineral_systems as core
    from mining_pipeline.core.spatial.vector_io import read_boundary, to_target_crs
    from mining_pipeline.products.mineral_systems_sheets import write_package

    if satellite_run is None and geology_run is None:
        raise ValueError("interpretation.mineral-systems needs a satellite_run or a geology_run")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    document = json.loads(spec_path.read_text(encoding="utf-8"))
    spec, package = read_spec(document)
    library = core.load_library(beside(spec.library, base))
    area = to_target_crs(read_boundary(beside(spec.boundary, base)), spec.epsg)
    products = [
        *(core.satellite_products(satellite_run) if satellite_run is not None else []),
        *(core.geology_products(geology_run) if geology_run is not None else []),
    ]

    def read_vector(path, layer, feature=None):
        return read_layer_in(beside(path, base), layer, spec.epsg, feature=feature)

    output = Path(output)
    summary = core.map_mineral_systems(
        spec, library, area, products, output, read_vector=read_vector
    )
    runs = [Path(run) for run in (satellite_run, geology_run) if run is not None]
    own = [spec_path, *source_paths({k: v for k, v in document.items() if k != "provenance"}, base)]
    facts = write_package(
        summary,
        output,
        area=area,
        terrain=beside(package.terrain, base) if package.terrain else None,
        structures=[
            (item.description, list(read_vector(item.path, item.layer).geometry.dropna()))
            for item in spec.structures
        ],
        details=[
            (item.name, read_vector(item.path, item.layer, item.feature).geometry.union_all())
            for item in package.detail_areas
        ],
        provenance=((), ()) if lineage is None else lineage(package, base, runs, own),
    )
    return {
        "systems": {
            name: {
                "candidates": item["candidates"],
                "groups_not_observed": item["groups_not_observed"],
                "area_observed_fraction": item["area_observed_fraction"],
            }
            for name, item in summary["systems"].items()
        },
        "indicators": len(summary["indicators"]),
        "indicators_not_found": len(summary["indicators_not_found"]),
        "silica_trends": summary["silica_trends"],
        "project": f"{facts['folder']}/{facts['project']}",
        "package": f"{facts['folder']}/{facts['pdf']}",
        "sheets": facts["pdf_pages"],
        "qualification": summary["qualification"],
    }


def read_spec(document: dict[str, Any]):
    """The mapping's settings and the package's, from one native specification."""

    from mining_pipeline.core.remote_sensing.mineral_systems import MineralSystemsSpec
    from mining_pipeline.products.mineral_systems import PackageSpec

    package = {key: value for key, value in document.items() if key in PackageSpec.model_fields}
    mapping = {key: value for key, value in document.items() if key not in package}
    return MineralSystemsSpec.model_validate(mapping), PackageSpec.model_validate(package)


def read_layer_in(path: Path, layer: str | None, epsg: int, *, feature: int | None = None):
    """A vector layer in ``epsg``, or only its ``feature``-th feature, counting from 1. A layer
    without a declared CRS is refused: stamping the project's on it would draw it, and measure
    it against the silica, wherever its numbers happen to fall. A GeoPackage is opened immutable,
    so reading an archived one neither locks it nor writes a journal beside it."""

    import geopandas as gpd

    from mining_pipeline.core.spatial.vector_io import to_target_crs

    options = {"IMMUTABLE": "YES"} if Path(path).suffix.casefold() == ".gpkg" else {}
    frame = gpd.read_file(path, layer=layer, **options)
    if frame.crs is None:
        raise ValueError(f"{path} ({layer or 'first layer'}) declares no CRS")
    if feature is not None:
        if not 1 <= feature <= len(frame):
            raise ValueError(
                f"{path} ({layer or 'first layer'}) holds {len(frame)} features, not feature "
                f"{feature}"
            )
        frame = frame.iloc[[feature - 1]]
    return to_target_crs(frame, epsg)


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the area, the library, any mapped structures, the
    terrain, the detail areas and the governance records the package's Sources read."""

    from mining_pipeline.core.datasets.package_lineage import origin_tables

    found = [beside(spec[key], base) for key in ("boundary", "library", "terrain") if spec.get(key)]
    found += [
        beside(item["path"], base)
        for key in ("structures", "detail_areas")
        for item in spec.get(key, [])
        if item.get("path")
    ]
    for register in spec.get("provenance", []):
        found += origin_tables(beside(register["folder"], base))
    return [path for path in dict.fromkeys(found) if path.exists()]
