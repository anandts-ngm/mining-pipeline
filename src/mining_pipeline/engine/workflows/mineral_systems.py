"""``interpretation.mineral-systems``: where in an area the surface assemblages of porphyry,
epithermal, skarn, VMS, iron formation and greisen systems, and quartz veins, are best expressed.

The workflow only orchestrates: the indicators of sealed ``remote-sensing.process`` and ASTER
``interpretation.geological-mapping`` runs are mapped by ``core.remote_sensing.mineral_systems``
against a declared library (``config/methodology/mineral_systems.json``). The run holds the
mapping alone: the group and system rasters, the GeoPackage of the area, candidate areas, ranked
zones and silica trends, and the summary (``Mineral_Systems.json``). Its sheets are drawn from
the sealed run by ``interpretation.mineral-systems-package`` (``mineral_systems_package``), so a
change to the drawing makes no new mapping, and the runs that read the mapping keep citing the
one they read. The native specification holds the mapping's settings
(``core.remote_sensing.mineral_systems.MineralSystemsSpec``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.processing_standard import read_specification

__all__ = ["PACKAGE_SETTINGS", "execute", "mapping_spec", "source_paths"]

#: The operation whose section of the processing standard the specification is laid over.
STANDARD = "interpretation.mineral-systems"
#: The package's settings (``products.mineral_systems.PackageSpec``). A licence specification
#: written before the package became an operation of its own (5 December 2026) holds them beside
#: the mapping's, and stays valid: the mapping neither reads nor binds them, and the package
#: reads them from its own specification.
PACKAGE_SETTINGS = frozenset({"terrain", "detail_areas", "archive_root", "provenance"})


def execute(
    spec_path: Path,
    output: Path,
    *,
    satellite_run: Path | None = None,
    geology_run: Path | None = None,
) -> dict[str, Any]:
    """Map the indicators of ``satellite_run`` and ``geology_run`` (scientific folders; at least
    one is needed) into ``output``."""

    from mining_pipeline.core.remote_sensing import mineral_inputs
    from mining_pipeline.core.remote_sensing import mineral_systems as core
    from mining_pipeline.core.spatial.vector_io import read_boundary, read_layer_in, to_target_crs

    if satellite_run is None and geology_run is None:
        raise ValueError("interpretation.mineral-systems needs a satellite_run or a geology_run")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = mapping_spec(read_specification(spec_path, STANDARD))
    library = core.load_library(beside(spec.library, base))
    area = to_target_crs(read_boundary(beside(spec.boundary, base)), spec.epsg)
    products = [
        *(mineral_inputs.satellite_products(satellite_run) if satellite_run is not None else []),
        *(mineral_inputs.geology_products(geology_run) if geology_run is not None else []),
    ]

    def read_vector(path, layer):
        return read_layer_in(beside(path, base), layer, spec.epsg)

    summary = core.map_mineral_systems(
        spec, library, area, products, Path(output), read_vector=read_vector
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
        "qualification": summary["qualification"],
    }


def mapping_spec(document: dict[str, Any]):
    """The mapping's settings from its native specification as read (laid over the processing
    standard by ``read_specification`` or the operation layer), any package settings it still
    holds (``PACKAGE_SETTINGS``) left aside."""

    from mining_pipeline.core.remote_sensing.mineral_systems import MineralSystemsSpec

    return MineralSystemsSpec.model_validate(
        {key: value for key, value in document.items() if key not in PACKAGE_SETTINGS}
    )


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the mapping reads: the area, the library and any mapped structures."""

    found = [beside(spec[key], base) for key in ("boundary", "library") if spec.get(key)]
    found += [beside(item["path"], base) for item in spec.get("structures", []) if item.get("path")]
    return [path for path in dict.fromkeys(found) if path.exists()]
