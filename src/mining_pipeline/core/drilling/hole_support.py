"""Recorded drill holes drawn beside a geophysics campaign, read from a drilling specification.

A campaign reads its holes where ``drilling.calculate`` reads them: the ``holes`` block of a
drilling specification, aligned and classified by :func:`read_hole_evidence`. The 3-D scene, the
map and section sheets, the QGIS project and the geological model's drill check therefore show
the holes the drill calculation used. Nothing is found by file or layer name.

Each hole is drawn on its nominal path: the declared collar placed on the campaign's terrain,
followed in the declared direction to the recorded depth. That is the path ``drilling.calculate``
spreads its plausible positions around; the spread itself travels with the hole as its position
standard deviations and the basis of every coordinate.
"""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.core.drilling.hole_evidence import (
    HoleEvidence,
    class_rules,
    read_hole_evidence,
)
from mining_pipeline.core.drilling.positions import HolePosition, nominal_positions

__all__ = [
    "DEPTHLESS_COLUMNS",
    "DrillHoleSupport",
    "depthless_collars",
    "load_specification",
    "nominal_path",
    "read_drill_holes",
    "read_specification_holes",
    "write_drill_hole_package",
]

SUFFIX = "_Drill_Holes"
COLLAR_LAYER = "collars"
TRACE_LAYER = "traces"
TRENCH_LAYER = "trenches"
SOURCE_TABLE = "source_provenance"
#: Display colours (RGB, 0-1) shared by the scene, the sheets and the QGIS project.
ROLE_COLOURS = {"historical": (0.47, 0.04, 0.35), "recent": (0.05, 0.35, 0.75)}
TRENCH_COLOUR = (0.75, 0.45, 0.10)
ELEVATION_BASIS = "campaign terrain sampled at the collar; the drilling specification declares no collar elevation"
#: Columns of :attr:`DrillHoleSupport.depthless`.
DEPTHLESS_COLUMNS = (
    "hole_id",
    "easting",
    "northing",
    "rl_m",
    "position_source",
    "position_basis",
    "elevation_basis",
)


def role_colour(role: str) -> tuple[float, float, float]:
    return ROLE_COLOURS["historical" if role == "historical" else "recent"]


@dataclass(frozen=True)
class DrillHoleSupport:
    """The holes and trench centre-lines of one drilling specification inside a campaign extent.

    ``collars`` and ``traces`` hold one row per drawn hole, in the same order; ``evidence`` is
    everything :func:`read_hole_evidence` returned, logs and analyses included. ``depthless``
    holds the historical holes located inside the extent whose depth was never recorded, each at
    its collar on the terrain (:data:`DEPTHLESS_COLUMNS`); they have no path to draw.
    """

    specification: Path
    evidence: HoleEvidence
    collars: Any
    traces: Any
    trenches: Any = None
    geopackage: Path | None = None
    notes: tuple[str, ...] = ()
    depthless: pd.DataFrame = dataclasses.field(
        default_factory=lambda: pd.DataFrame(columns=list(DEPTHLESS_COLUMNS))
    )

    @property
    def outputs(self) -> tuple[Path, ...]:
        return (self.geopackage,) if self.geopackage is not None else ()

    @property
    def is_empty(self) -> bool:
        return not len(self.collars) and (self.trenches is None or not len(self.trenches))

    def summary(self) -> dict[str, int]:
        roles = self.collars["role"].astype(str) if len(self.collars) else pd.Series(dtype=str)
        return {
            "historical": int((roles == "historical").sum()),
            "recent": int((roles != "historical").sum()),
            "trenches": 0 if self.trenches is None else int(len(self.trenches)),
        }

    def section_holes(self) -> list[dict[str, Any]]:
        """Each hole's id, role and nominal path, the form ``sections.project_hole`` reads."""

        return [
            {
                "hole_id": str(row.hole_id),
                "role": str(row.role),
                "points": np.asarray(row.geometry.coords, dtype=float),
            }
            for row in self.traces.itertuples()
        ]


def load_specification(path: Path, *, epsg: int) -> dict[str, Any]:
    """A drilling specification whose coordinates are in the campaign's CRS."""

    path = Path(path)
    spec = json.loads(path.read_text(encoding="utf-8"))
    if int(spec["epsg"]) != int(epsg):
        # Vector positions are reprojected on reading, but the map-position tables and the
        # collar sheets carry bare coordinates in the specification's CRS.
        raise ValueError(
            f"drilling specification {path.name} is in EPSG:{spec['epsg']} and the campaign in "
            f"EPSG:{epsg}; its tabled collar coordinates cannot be converted"
        )
    return spec


def nominal_path(position: HolePosition, terrain) -> np.ndarray:
    """Collar and toe of a hole's nominal path as a (2, 3) array.

    It is the path ``drilling.calculate`` scatters its plausible positions around
    (:func:`nominal_positions`).
    """

    return nominal_positions(position, [0.0, position.length_m], terrain=terrain)


def path_basis(position: HolePosition) -> str:
    direction = (
        "vertical"
        if position.dip_deg >= 89.999
        else f"azimuth {position.azimuth_deg:g} deg, dip {position.dip_deg:g} deg"
    )
    basis = f"Nominal straight path, {direction}, to {position.length_m:g} m"
    if position.deviation is not None:
        basis += (
            "; no downhole survey, so drilling.calculate spreads it by "
            f"{position.deviation.sd_azimuth_deg_per_100m:g} deg of azimuth and "
            f"{position.deviation.sd_dip_deg_per_100m:g} deg of dip per 100 m"
        )
    return basis


def read_drill_holes(
    specification: Path,
    *,
    epsg: int,
    bounds: tuple[float, float, float, float],
    terrain,
    notes: list[str] | None = None,
) -> DrillHoleSupport:
    """The specification's holes and trench centre-lines within ``bounds``, on nominal paths.

    Relative paths resolve against the specification's folder. ``terrain(eastings, northings)``
    places the collars; a hole it cannot place is left out with a note.
    """

    import geopandas as gpd
    from shapely.geometry import LineString, Point

    specification = Path(specification).resolve()
    spec = load_specification(specification, epsg=epsg)
    base = specification.parent

    def resolve(value) -> Path:
        return beside(value, base)

    notes = [] if notes is None else notes
    evidence = read_hole_evidence(
        spec.get("holes"),
        rules=class_rules(spec["geology"]["classes"]),
        epsg=int(epsg),
        bounds=bounds,
        resolve=resolve,
        notes=notes,
    )
    declared = evidence.holes.set_index("hole_id") if len(evidence.holes) else pd.DataFrame()
    correction = evidence.summary.get("correction", {})
    logged = (
        evidence.classes.hole_id.value_counts() if len(evidence.classes) else pd.Series(dtype=int)
    )
    analysed = (
        evidence.analyses.hole_id.value_counts() if len(evidence.analyses) else pd.Series(dtype=int)
    )
    x0, y0, x1, y1 = (float(v) for v in bounds)
    rows, lines = [], []
    for record in evidence.records:
        position = record["position"]
        role = str(record["role"])
        # Historical holes are already confined to ``bounds``; recent ones are kept wherever
        # they are, and a campaign draws only the holes inside its own extent.
        if not (x0 <= position.easting <= x1 and y0 <= position.northing <= y1):
            continue
        try:
            path = nominal_path(position, terrain)
        except ValueError as exc:
            notes.append(f"{position.hole_id}: {exc}; not drawn")
            continue
        historical = role == "historical"
        row = declared.loc[position.hole_id] if position.hole_id in declared.index else {}
        map_e = finite_float(row.get("map_easting")) if historical else math.nan
        map_n = finite_float(row.get("map_northing")) if historical else math.nan
        rows.append(
            {
                "hole_id": position.hole_id,
                "role": role,
                "easting": position.easting,
                "northing": position.northing,
                "rl_m": float(path[0, 2]),
                "depth_m": position.length_m,
                "azimuth_deg": position.azimuth_deg,
                "dip_deg": position.dip_deg,
                "sd_easting_m": position.sd_easting_m,
                "sd_northing_m": position.sd_northing_m,
                "sd_elevation_m": position.sd_elevation_m,
                "field_controlled": bool(row.get("field_controlled", False))
                if historical
                else False,
                "position_source": str(row.get("position_source", "")),
                "map_easting": map_e,
                "map_northing": map_n,
                "map_shift_m": math.hypot(position.easting - map_e, position.northing - map_n),
                "correction_model": str(correction.get("model") or "") if historical else "",
                "correction_controls": int(correction.get("controls", 0)) if historical else 0,
                "correction_loo_rms_m": (
                    finite_float(correction.get("loo_rms_m")) if historical else math.nan
                ),
                "logged_intervals": int(logged.get(position.hole_id, 0)),
                "analyses": int(analysed.get(position.hole_id, 0)),
                "position_basis": position.basis,
                "elevation_basis": ELEVATION_BASIS,
                "path_basis": path_basis(position),
            }
        )
        lines.append(LineString([tuple(point) for point in path]))
    crs = f"EPSG:{int(epsg)}"
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(rows, columns=list(rows[0]) if rows else ["hole_id", "role"]),
        geometry=[Point(r["easting"], r["northing"], r["rl_m"]) for r in rows],
        crs=crs,
    )
    traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": [r["hole_id"] for r in rows],
            "role": [r["role"] for r in rows],
            "depth_m": [r["depth_m"] for r in rows],
            "path_basis": [r["path_basis"] for r in rows],
        },
        geometry=lines,
        crs=crs,
    )
    depthless = depthless_collars(evidence.depthless, terrain, notes)
    return DrillHoleSupport(
        specification=specification,
        evidence=evidence,
        collars=collars,
        traces=traces,
        trenches=_trenches(spec, resolve, int(epsg), (x0, y0, x1, y1)),
        notes=tuple(notes),
        depthless=depthless,
    )


def depthless_collars(depthless: pd.DataFrame, terrain, notes: list[str]) -> pd.DataFrame:
    """The located holes of ``depthless`` (``HoleEvidence.depthless``) at their collars on
    ``terrain``; one the terrain does not reach is left out with a note."""

    rows = []
    for row in depthless.to_dict("records"):
        east, north = float(row["easting"]), float(row["northing"])
        ground = float(np.asarray(terrain(np.array([east]), np.array([north])), float).ravel()[0])
        if not math.isfinite(ground):
            notes.append(f"{row['hole_id']}: its collar lies off the terrain; not drawn")
            continue
        rows.append(
            {
                "hole_id": str(row["hole_id"]),
                "easting": east,
                "northing": north,
                "rl_m": ground,
                "position_source": str(row["position_source"]),
                "position_basis": str(row["position_basis"]),
                "elevation_basis": ELEVATION_BASIS,
            }
        )
    return pd.DataFrame(rows, columns=list(DEPTHLESS_COLUMNS))


def read_specification_holes(
    specification: Path, *, epsg: int, terrain, notes: list[str] | None = None
) -> DrillHoleSupport:
    """The specification's holes and trench centre-lines inside its own analysis box.

    ``drilling.calculate`` reads its holes in the box of whole grid columns over its declared
    extent, and corrects their map positions with the controls inside it, so this is where its
    run stands each hole. A specification of a neighbouring area may read the same hole with its
    own controls; each places it where its own calculation does.
    """

    from mining_pipeline.core.interpretation.analysis_extent import declared_extent, grid_box

    specification = Path(specification).resolve()
    spec = load_specification(specification, epsg=epsg)
    area, _, _ = declared_extent(spec, resolve=lambda value: beside(value, specification.parent))
    return read_drill_holes(
        specification,
        epsg=epsg,
        bounds=grid_box(area.bounds, float(spec["grid"]["cell_m"])),
        terrain=terrain,
        notes=notes,
    )


def _trenches(spec: dict[str, Any], resolve, epsg: int, bounds):
    """The centre-lines ``structure_zones`` places its trench zones on, inside ``bounds``."""

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.drilling.trench_panels import panel_trenches

    structure = spec.get("structure") or {}
    declared = structure.get("trench_centrelines")
    if not declared:
        return None
    frame = gpd.read_file(resolve(declared["path"]), layer=declared.get("layer"))
    if "statuses" in declared:
        frame = frame[frame.status.isin(declared["statuses"])]
    if frame.crs is not None:
        frame = frame.to_crs(epsg)
    table = pd.DataFrame(
        {
            "trench_id": frame.hole_id.astype(str).to_numpy(),
            "status": frame.status.astype(str).to_numpy() if "status" in frame else "",
            "sd_m": frame.sd_m.to_numpy(float) if "sd_m" in frame else math.nan,
        }
    )
    geometry = list(frame.geometry.to_numpy())
    if structure.get("trench_panels"):
        fitted, _ = panel_trenches(
            structure["trench_panels"],
            resolve=resolve,
            maximum_gap_m=float(structure["maximum_gap_m"]),
            epsg=epsg,
        )
        table = pd.concat(
            [
                table,
                pd.DataFrame(
                    {
                        "trench_id": [trench.trench_id for trench in fitted],
                        "status": "FITTED TO WALL PANELS",
                        "sd_m": [trench.sd_m for trench in fitted],
                    }
                ),
            ],
            ignore_index=True,
        )
        geometry += [trench.line for trench in fitted]
    lines = gpd.GeoDataFrame(table, geometry=geometry, crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    lines = lines[lines.geometry.notna() & lines.geometry.intersects(box(*bounds))]
    return lines.assign(length_m=lines.geometry.length.to_numpy(float))[
        ["trench_id", "status", "sd_m", "length_m", "geometry"]
    ].reset_index(drop=True)


def write_drill_hole_package(
    support: DrillHoleSupport, output_dir: Path, prefix: str, *, sources: Sequence[Path] = ()
) -> DrillHoleSupport:
    """Write ``<prefix>_Drill_Holes.gpkg``: collars, 3-D traces, trenches and the files read.

    ``sources`` are the hole and trench files the specification names. Nothing is written when
    no hole or trench lies inside the extent.
    """

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.spatial import vector_io

    if support.is_empty:
        return support
    package = Path(output_dir) / f"{prefix}{SUFFIX}.gpkg"
    package.unlink(missing_ok=True)
    mode = "w"
    if len(support.collars):
        vector_io.write_layer(support.collars, package, COLLAR_LAYER)
        vector_io.write_layer(support.traces, package, TRACE_LAYER, mode="a")
        mode = "a"
    if support.trenches is not None and len(support.trenches):
        vector_io.write_layer(support.trenches, package, TRENCH_LAYER, mode=mode)
    files = [support.specification, *(Path(path) for path in sources)]
    vector_io.write_attribute_table(
        pd.DataFrame(
            {
                "role": ["drilling specification"] + ["hole or trench input"] * len(sources),
                "path": [str(path) for path in files],
                "sha256": [sha256_file(path) for path in files],
            }
        ),
        package,
        SOURCE_TABLE,
        mode="a",
    )
    return dataclasses.replace(support, geopackage=package)


# --------------------------------------------------------------------------- scene
