"""One finished ``magnetics.process`` run as the magnetics package reads it: its campaign
manifest, grids, coverage, survey lines, anomaly picks, Euler solutions and reading counts, from
its sealed scientific folder. A run's GeoPackages are opened immutable, so reading them leaves
the folder byte for byte as it was."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mining_pipeline.core.magnetics import euler as euler_module
from mining_pipeline.core.spatial.vector_io import read_layer_in
from mining_pipeline.products import magnetic_grids, magnetic_maps

__all__ = ["MANIFEST_SUFFIX", "MagneticRun", "read_run"]

MANIFEST_SUFFIX = "_Phase11_Magnetic_Campaign_Manifest_v01.json"


@dataclass(frozen=True)
class MagneticRun:
    """The files and layers of one ``magnetics.process`` run's scientific folder.

    ``grids`` maps a scope (``merged``, ``airborne``, ``ground``) to its grids by product name.
    ``coverage`` maps ``airborne`` and ``ground`` to the run's block coverage layers.
    """

    folder: Path
    prefix: str
    manifest_path: Path
    manifest: dict[str, Any]
    grids: dict[str, dict[str, Path]]
    coverage: dict[str, Any]
    lines: dict[str, Any]
    picks: Any
    euler: Path | None
    inferred_mask: Path | None
    reading_counts: dict[str, Path]

    @property
    def run_id(self) -> str:
        return str(self.manifest.get("run_id") or self.folder.name)

    @property
    def metrics(self) -> dict[str, Any]:
        return self.manifest.get("metrics") or {}

    @property
    def ground_metrics(self) -> dict[str, Any]:
        return (self.manifest.get("ground_campaign") or {}).get("metrics") or {}


def read_run(folder: Path, epsg: int) -> MagneticRun:
    """The run in ``folder``, its vector layers in ``epsg``.

    The folder must hold exactly one campaign manifest, and an ``Operation_Facts.json`` beside it
    must name ``magnetics.process``. The run's GeoPackages are opened immutable, so reading them
    leaves the sealed folder byte for byte as it was.
    """

    folder = Path(folder)
    manifests = sorted(folder.glob(f"*{MANIFEST_SUFFIX}"))
    if len(manifests) != 1:
        raise ValueError(
            f"{folder} is not a magnetics.process run: it holds {len(manifests)} campaign "
            "manifests, not one"
        )
    facts = folder / "Operation_Facts.json"
    if facts.is_file():
        operation = json.loads(facts.read_text(encoding="utf-8")).get("operation")
        if operation != "magnetics.process":
            raise ValueError(f"{folder} was written by {operation}, not magnetics.process")
    prefix = manifests[0].name.removesuffix(MANIFEST_SUFFIX)
    stem = f"{prefix}_Phase11_"
    names = {
        "merged": f"{stem}Magnetic_{magnetic_maps.MERGED_TAG}_",
        "ground": f"{stem}Ground_Magnetic_",
        "airborne": f"{stem}Magnetic_",
    }
    grids: dict[str, dict[str, Path]] = {scope: {} for scope in names}
    for path in sorted(folder.glob(f"{stem}*_v01.tif")):
        product = magnetic_grids.product_of(path)
        scope = next(
            (scope for scope, start in names.items() if path.name == f"{start}{product}_v01.tif"),
            None,
        )
        if product is not None and scope is not None:
            grids[scope][product] = path
    package = folder / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    layers = _layer_names(package)

    def layer(name, columns=None):
        return read_layer_in(package, name, epsg, columns=columns) if name in layers else None

    # A ground-only campaign's walked blocks fill the shared survey layers and it grids no flown
    # field (``engine/workflows/magnetics._ground_only_survey``), so those layers are the walking
    # survey's; read as the flown survey's, its block matched no detail area and its summary
    # called it a UAV survey (consistency audit of 7 December 2026, F04).
    shared = (
        "ground"
        if grids["ground"] and not grids["airborne"] and "ground_magnetic_coverage" not in layers
        else "airborne"
    )
    euler = folder / f"{prefix}{euler_module.EULER_SUFFIX}.gpkg"
    mask, _distance = magnetic_maps.merged_support_paths(folder, prefix)
    counts = {
        scope: magnetic_maps.map_directory(folder, prefix) / f"{scope}_reading_count.tif"
        for scope in ("airborne", "ground")
    }
    return MagneticRun(
        folder=folder,
        prefix=prefix,
        manifest_path=manifests[0],
        manifest=json.loads(manifests[0].read_text(encoding="utf-8")),
        grids={scope: found for scope, found in grids.items() if found},
        coverage={
            scope: frame
            for scope, frame in (
                (shared, layer("survey_coverage")),
                ("ground", layer("ground_magnetic_coverage")),
            )
            if frame is not None and len(frame)
        },
        lines={
            scope: frame
            for scope, frame in (
                (
                    shared,
                    layer(
                        "flight_lines",
                        ["line_id", "block_id", *(["line_role"] if shared == "airborne" else [])],
                    ),
                ),
                ("ground", layer("ground_magnetic_lines", ["line_id", "block_id"])),
            )
            if frame is not None and len(frame)
        },
        picks=layer("magnetic_anomaly_picks"),
        euler=euler if euler.is_file() else None,
        inferred_mask=mask if mask.is_file() else None,
        reading_counts={scope: path for scope, path in counts.items() if path.is_file()},
    )


def _layer_names(path: Path) -> set[str]:
    import pyogrio

    return {str(name) for name, _ in pyogrio.list_layers(path)} if path.is_file() else set()
