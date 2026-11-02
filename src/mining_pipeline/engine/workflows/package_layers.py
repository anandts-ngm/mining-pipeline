"""The layers a package specification names: the terrain, the licence boundary and the areas.

Every package workflow reads them alike, so a package draws the files its run binds.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside

__all__ = ["presentation_layers", "source_paths"]


def presentation_layers(spec, base: Path) -> dict[str, Any]:
    """``boundary`` (a GeoDataFrame or ``None``), ``areas`` ((name, geometry) pairs) and
    ``terrain`` (a path or ``None``) of a ``sheet_package.PresentationSpec``, in its EPSG."""

    from mining_pipeline.engine.workflows.mineral_systems import read_layer_in

    return {
        "boundary": None
        if spec.boundary is None
        else read_layer_in(beside(spec.boundary, base), None, spec.epsg),
        "areas": [
            (
                item.name,
                read_layer_in(beside(item.path, base), item.layer, spec.epsg).geometry.union_all(),
            )
            for item in spec.areas
        ],
        "terrain": beside(spec.terrain, base) if spec.terrain else None,
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the terrain, the boundary and the area outlines."""

    found = [beside(spec[key], base) for key in ("terrain", "boundary") if spec.get(key)]
    found += [beside(item["path"], base) for item in spec.get("areas", [])]
    return [path for path in dict.fromkeys(found) if path.exists()]
