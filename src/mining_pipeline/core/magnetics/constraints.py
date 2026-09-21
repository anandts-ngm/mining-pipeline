"""Petrophysical and geological constraints for the magnetic inversion.

A susceptibility measured on an outcrop, a trench wall or core is a fact the model must honour;
a mapped body with a known susceptibility range is a softer one. Both arrive as files beside the
survey: a table of readings with coordinates, or a GeoPackage whose features carry a
``susceptibility_si`` attribute. They become a per-cell reference model and bounds for the cells
they touch; every other cell keeps the default reference and the physical bounds. Without any
such file the inversion is, and is labelled, unconstrained.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

TABLE_SUFFIXES = {".csv", ".xlsx", ".xls"}
VECTOR_SUFFIXES = {".gpkg"}
#: A file whose stem carries one of these is a constraint delivery, not survey data.
#: A petrophysical table announces itself; "constraint" alone also names an excavator
#: access register and an IP depth-estimation table, so it needs a magnetic qualifier.
NAME_TOKENS = ("susceptib", "petrophys")
QUALIFIED_TOKENS = ("constraint",)
QUALIFIERS = ("magnet", "suscept", "petro", "chi")
COLUMN_ALIASES = {
    "easting": ("easting", "east", "x", "easting_m", "utm_e"),
    "northing": ("northing", "north", "y", "northing_m", "utm_n"),
    "elevation": ("elevation", "elevation_m", "z", "rl", "rl_m"),
    "depth": ("depth", "depth_m", "downhole_m"),
    "susceptibility": (
        "susceptibility_si",
        "susceptibility",
        "susc",
        "chi",
        "kappa",
        "k_si",
        "susc_si",
        "susceptibility_x1e-3_si",
    ),
    "tolerance": ("tolerance", "tolerance_fraction", "tol"),
}
DEFAULT_TOLERANCE = 0.5


@dataclass(frozen=True)
class ConstraintModel:
    """Per-active-cell reference model and bounds, plus what produced them."""

    reference: np.ndarray
    lower: np.ndarray
    upper: np.ndarray
    constrained_cells: int
    sources: tuple[dict[str, Any], ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def applied(self) -> bool:
        return self.constrained_cells > 0

    def metadata(self) -> dict[str, Any]:
        return {
            "status": "APPLIED" if self.applied else "NONE",
            "constrained_cells": int(self.constrained_cells),
            "sources": list(self.sources),
            "notes": list(self.notes),
            "rule": (
                "measured cells: reference = measurement, bounds = measurement x (1 -/+ tolerance); "
                "mapped bodies: the same over their footprint and depth range; other cells keep the "
                "default reference and the physical bounds"
            ),
        }


def discover_constraints(root) -> tuple[Path, ...]:
    """Constraint tables and packages beside the survey (one folder or several), by name token."""

    from mining_pipeline.core.magnetics.acquisition import as_roots

    roots = [r for r in as_roots(root) if r.is_dir()]
    if not roots:
        return ()
    found = []
    for path in sorted(p for r in roots for p in r.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.casefold()
        if suffix not in TABLE_SUFFIXES | VECTOR_SUFFIXES:
            continue
        stem = path.stem.casefold()
        if "_Phase11_" in path.name:
            continue
        # Only the part of the path below the campaign root says anything about the file: a
        # qualifier that happens to sit in a parent directory name is not evidence about it.
        below = next(
            (path.relative_to(r).as_posix().casefold() for r in roots if r in path.parents),
            path.name.casefold(),
        )
        qualified = any(token in stem for token in QUALIFIED_TOKENS) and any(
            token in below for token in QUALIFIERS
        )
        if any(token in stem for token in NAME_TOKENS) or qualified:
            found.append(path)
    return tuple(found)


def _column(columns, key: str) -> str | None:
    lookup = {str(c).strip().casefold(): c for c in columns}
    for alias in COLUMN_ALIASES[key]:
        if alias in lookup:
            return lookup[alias]
    return None


def susceptibility_values(table, column: str):
    """Convert declared units to SI without inferring units from measured magnitude."""
    import pandas as pd

    name = column.strip().casefold()
    scale = 1e-3 if name == "susceptibility_x1e-3_si" else 1.0 if name.endswith("_si") else None
    unit_column = next(
        (
            c
            for c in table.columns
            if str(c).strip().casefold() in {"units", "susceptibility_units"}
        ),
        None,
    )
    if unit_column is not None:
        unit_scales = {"si": 1.0, "1e-3si": 1e-3, "x1e-3si": 1e-3, "10^-3si": 1e-3}
        units = table[unit_column].astype(str).str.lower().str.replace(" ", "", regex=False)
        factors = units.map(unit_scales)
        if factors.isna().any() or (scale is not None and (factors != scale).any()):
            raise ValueError(f"ambiguous or conflicting susceptibility units for {column}")
    elif scale is None:
        raise ValueError(f"{column} requires declared susceptibility units (SI or 1e-3 SI)")
    else:
        factors = pd.Series(scale, index=table.index)
    return pd.to_numeric(table[column], errors="coerce") * factors, bool((factors != 1).any())


def read_constraint_points(path: Path, *, epsg: int):
    """Susceptibility readings with a position: easting, northing, elevation or depth, value.

    Units come from an explicit column name or a units column. Rows without a position or
    a value are dropped.
    """

    import pandas as pd

    path = Path(path)
    table = pd.read_csv(path) if path.suffix.casefold() == ".csv" else pd.read_excel(path, header=0)
    east = _column(table.columns, "easting")
    north = _column(table.columns, "northing")
    value = _column(table.columns, "susceptibility")
    if east is None or north is None or value is None:
        raise ValueError(
            f"{path.name} needs easting, northing and susceptibility columns; has "
            f"{[str(c) for c in table.columns]}"
        )
    susceptibility, scaled = susceptibility_values(table, value)
    frame = pd.DataFrame(
        {
            "easting": pd.to_numeric(table[east], errors="coerce"),
            "northing": pd.to_numeric(table[north], errors="coerce"),
            "susceptibility_si": susceptibility,
        }
    )
    elevation = _column(table.columns, "elevation")
    depth = _column(table.columns, "depth")
    tolerance = _column(table.columns, "tolerance")
    frame["elevation_m"] = (
        pd.to_numeric(table[elevation], errors="coerce") if elevation is not None else np.nan
    )
    frame["depth_m"] = pd.to_numeric(table[depth], errors="coerce") if depth is not None else np.nan
    frame["tolerance"] = (
        pd.to_numeric(table[tolerance], errors="coerce").fillna(DEFAULT_TOLERANCE)
        if tolerance is not None
        else DEFAULT_TOLERANCE
    )
    frame = frame[np.isfinite(frame["easting"]) & np.isfinite(frame["northing"])]
    frame = frame[np.isfinite(frame["susceptibility_si"])]
    frame.attrs["scaled_from_1e_minus_3"] = scaled
    frame.attrs["source"] = path.name
    return frame.reset_index(drop=True)


def read_constraint_features(path: Path, *, epsg: int):
    """Mapped bodies with a ``susceptibility_si`` attribute and an optional depth range."""

    import fiona
    import geopandas as gpd

    frames = []
    for layer in fiona.listlayers(path):
        frame = gpd.read_file(path, layer=layer)
        if not hasattr(frame, "geometry") or frame.empty:
            continue
        value = _column(frame.columns, "susceptibility")
        if value is None:
            continue
        if frame.crs is None:
            frame = frame.set_crs(epsg=epsg)
        elif frame.crs.to_epsg() != epsg:
            frame = frame.to_crs(epsg=epsg)
        out = frame[[value, "geometry"]].rename(columns={value: "susceptibility_si"})
        out["susceptibility_si"], _ = susceptibility_values(frame, value)
        for column, default in (
            ("depth_from_m", 0.0),
            ("depth_to_m", np.nan),
            ("tolerance", DEFAULT_TOLERANCE),
        ):
            match = next((c for c in frame.columns if str(c).casefold() == column), None)
            out[column] = frame[match].astype(float) if match is not None else default
        out["source_layer"] = layer
        frames.append(out[np.isfinite(out["susceptibility_si"])])
    if not frames:
        return None
    import pandas as pd

    result = gpd.GeoDataFrame(
        pd.concat(frames, ignore_index=True), geometry="geometry", crs=f"EPSG:{epsg}"
    )  # ty: ignore[no-matching-overload]
    result.attrs["source"] = Path(path).name
    return result


def build_for_scope(
    mesh,
    active: np.ndarray,
    paths,
    *,
    epsg: int,
    terrain_of,
    cell: float,
    core_depth_m: float,
    default_reference: float = 0.0,
    default_lower: float = 0.0,
    default_upper: float = 1.0,
) -> ConstraintModel | None:
    """Reference model and bounds for the active cells of one inversion scope.

    Returns ``None`` when no constraint touches the scope, so the caller keeps its defaults and
    its "unconstrained" label.
    """

    from shapely import contains_xy

    paths = tuple(Path(p) for p in paths)
    if not paths:
        return None
    centres = np.asarray(mesh.cell_centers[active], dtype=float)
    count = len(centres)
    ground = np.asarray(terrain_of(centres[:, 0], centres[:, 1]), dtype=float)
    depth = ground - centres[:, 2]
    reference = np.full(count, float(default_reference))
    lower = np.full(count, float(default_lower))
    upper = np.full(count, float(default_upper))
    touched = np.zeros(count, dtype=bool)
    sources: list[dict[str, Any]] = []
    notes: list[str] = []
    radius = 1.5 * float(cell)
    for path in paths:
        if path.suffix.casefold() in TABLE_SUFFIXES:
            try:
                points = read_constraint_points(path, epsg=epsg)
            except (ValueError, OSError) as exc:
                notes.append(f"{path.name} skipped: {exc}")
                continue
            hits = 0
            for row in points.to_dict("records"):
                chi = float(row["susceptibility_si"])
                tol = float(row.get("tolerance", DEFAULT_TOLERANCE))
                if not math.isfinite(tol) or tol < 0 or chi < 0:
                    raise ValueError(
                        f"{path.name}: susceptibility and tolerance must be nonnegative and finite"
                    )
                horizontal = np.hypot(
                    centres[:, 0] - row["easting"], centres[:, 1] - row["northing"]
                )
                if math.isfinite(float(row.get("elevation_m", np.nan))):
                    vertical = np.abs(centres[:, 2] - float(row["elevation_m"]))
                elif math.isfinite(float(row.get("depth_m", np.nan))):
                    vertical = np.abs(depth - float(row["depth_m"]))
                else:
                    vertical = depth  # a surface reading binds the top cells only
                # Half a cell: a reading binds the cell layer it sits in, not its neighbours.
                select = (horizontal <= radius) & (vertical <= 0.5 * float(cell) + 1e-6)
                if select.any():
                    hits += int(select.sum())
                    reference[select] = chi
                    lower[select] = max(default_lower, chi * (1.0 - tol))
                    upper[select] = chi * (1.0 + tol)
                    touched |= select
            sources.append(
                {
                    "file": path.name,
                    "kind": "susceptibility readings",
                    "readings": int(len(points)),
                    "cells": hits,
                    "scaled_from_1e-3_si": bool(points.attrs.get("scaled_from_1e_minus_3", False)),
                }
            )
        elif path.suffix.casefold() in VECTOR_SUFFIXES:
            features = read_constraint_features(path, epsg=epsg)
            if features is None:
                notes.append(f"{path.name}: no layer carries a susceptibility attribute; skipped")
                continue
            hits = 0
            for row in features.to_dict("records"):
                geometry = row["geometry"]
                if geometry is None or geometry.is_empty:
                    continue
                chi = float(row["susceptibility_si"])
                tol = float(row.get("tolerance", DEFAULT_TOLERANCE))
                if not math.isfinite(tol) or tol < 0 or chi < 0:
                    raise ValueError(
                        f"{path.name}: susceptibility and tolerance must be nonnegative and finite"
                    )
                top = float(row.get("depth_from_m", 0.0) or 0.0)
                bottom = float(row.get("depth_to_m", np.nan))
                if not math.isfinite(bottom):
                    bottom = float(core_depth_m)
                if geometry.geom_type in {"Point", "MultiPoint"}:
                    select = np.zeros(count, dtype=bool)
                    for part in getattr(geometry, "geoms", [geometry]):
                        select |= np.hypot(centres[:, 0] - part.x, centres[:, 1] - part.y) <= radius
                else:
                    select = contains_xy(geometry, centres[:, 0], centres[:, 1])
                select &= (depth >= top) & (depth <= bottom)
                if select.any():
                    hits += int(select.sum())
                    reference[select] = chi
                    lower[select] = max(default_lower, chi * (1.0 - tol))
                    upper[select] = chi * (1.0 + tol)
                    touched |= select
            sources.append(
                {
                    "file": path.name,
                    "kind": "mapped bodies with susceptibility",
                    "features": int(len(features)),
                    "cells": hits,
                }
            )
    if not touched.any():
        return ConstraintModel(reference, lower, upper, 0, tuple(sources), tuple(notes))
    return ConstraintModel(
        reference, lower, upper, int(touched.sum()), tuple(sources), tuple(notes)
    )


def sanitize_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
