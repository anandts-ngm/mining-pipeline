"""``interpretation.mineral-systems``: where in an area the surface assemblages of porphyry,
epithermal, skarn, VMS, iron formation and greisen systems, and quartz veins, are best expressed.

The workflow only orchestrates: the indicators of sealed ``remote-sensing.process`` and ASTER
``interpretation.geological-mapping`` runs are mapped by ``core.remote_sensing.mineral_systems``
against a declared library (``config/methodology/mineral_systems.json``), drawn as a QGIS project
by ``products.mineral_systems`` and as a package of A4 sheets, one PNG each and one PDF, by
``products.mineral_systems_sheets``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["execute", "read_layer_in", "source_paths"]


def _resolve(value, base: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base / path).resolve()


def execute(
    spec_path: Path,
    output: Path,
    *,
    satellite_run: Path | None = None,
    geology_run: Path | None = None,
) -> dict[str, Any]:
    from mining_pipeline.core.remote_sensing import mineral_systems as core
    from mining_pipeline.core.spatial.vector_io import read_boundary, to_target_crs
    from mining_pipeline.products.mineral_systems import write_project
    from mining_pipeline.products.mineral_systems_sheets import write_sheets

    if satellite_run is None and geology_run is None:
        raise ValueError("interpretation.mineral-systems needs a satellite_run or a geology_run")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = core.MineralSystemsSpec.model_validate(json.loads(spec_path.read_text(encoding="utf-8")))
    library = core.load_library(_resolve(spec.library, base))
    area = to_target_crs(read_boundary(_resolve(spec.boundary, base)), spec.epsg)
    products = [
        *(core.satellite_products(satellite_run) if satellite_run is not None else []),
        *(core.geology_products(geology_run) if geology_run is not None else []),
    ]

    def read_vector(path, layer):
        return read_layer_in(_resolve(path, base), layer, spec.epsg)

    output = Path(output)
    summary = core.map_mineral_systems(
        spec, library, area, products, output, read_vector=read_vector
    )
    project = write_project(
        summary,
        output,
        title=f"{spec.project} - mineral systems",
        epsg=spec.epsg,
        extent=area.total_bounds,
    )
    sheets = write_sheets(
        summary,
        output,
        area=area,
        terrain=_resolve(spec.terrain, base) if spec.terrain else None,
        structures=[
            (item.description, list(read_vector(item.path, item.layer).geometry.dropna()))
            for item in spec.structures
        ],
        details=[
            (item.name, read_vector(item.path, item.layer).geometry.union_all())
            for item in spec.detail_areas
        ],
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
        "project": project.name,
        "package": f"{sheets['folder']}/{sheets['pdf']}",
        "sheets": len(sheets["pages"]),
        "qualification": summary["qualification"],
    }


def read_layer_in(path: Path, layer: str | None, epsg: int):
    """A vector layer in ``epsg``. A layer without a declared CRS is refused: stamping the
    project's on it would draw it, and measure it against the silica, wherever its numbers
    happen to fall."""

    import geopandas as gpd

    from mining_pipeline.core.spatial.vector_io import to_target_crs

    frame = gpd.read_file(path, layer=layer)
    if frame.crs is None:
        raise ValueError(f"{path} ({layer or 'first layer'}) declares no CRS")
    return to_target_crs(frame, epsg)


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the area, the library, any mapped structures, the
    terrain and the detail areas."""

    found = [
        _resolve(spec[key], base) for key in ("boundary", "library", "terrain") if spec.get(key)
    ]
    found += [
        _resolve(item["path"], base)
        for key in ("structures", "detail_areas")
        for item in spec.get(key, [])
        if item.get("path")
    ]
    return [path for path in dict.fromkeys(found) if path.exists()]
