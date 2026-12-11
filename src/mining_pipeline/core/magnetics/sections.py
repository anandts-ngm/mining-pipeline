"""Vertical sections through the inversion models: where to cut, and what each cut shows.

A section is the reader's check that a body is where the plan sheet says: across strike through
each core, and along any acquired IP line so magnetisation and chargeability can be read on one
panel. The module plans the lines and samples the regular grids the bodies are contoured from;
the atlas draws them.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import bodies
from mining_pipeline.core.sensitivity_doi import (
    MAGNETIC_DOI_THRESHOLD,
    recorded_core,
    sensitivity_floor,
)

SECTIONS_SUFFIX = "_Phase11_Magnetic_Model_Sections_v01"
SECTIONS_LAYER = "model_sections"


@dataclass(frozen=True)
class SectionLine:
    section_id: str
    kind: str
    start_easting: float
    start_northing: float
    end_easting: float
    end_northing: float
    azimuth_deg: float
    length_m: float
    basis: str
    source_id: str = ""
    source_scope: str = ""

    def coordinates(self, step_m: float = 10.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Along-line distance and the easting/northing of each sample."""

        count = max(2, int(round(self.length_m / step_m)) + 1)
        distance = np.linspace(0.0, self.length_m, count)
        fraction = distance / self.length_m if self.length_m > 0 else np.zeros_like(distance)
        east = self.start_easting + (self.end_easting - self.start_easting) * fraction
        north = self.start_northing + (self.end_northing - self.start_northing) * fraction
        return distance, east, north

    @property
    def geometry(self):
        from shapely.geometry import LineString

        return LineString(
            [(self.start_easting, self.start_northing), (self.end_easting, self.end_northing)]
        )


def _direction(azimuth_deg: float) -> tuple[float, float]:
    theta = math.radians(azimuth_deg % 360.0)
    return math.sin(theta), math.cos(theta)


def plan_sections(
    parts,
    ip_lines=None,
    *,
    count: int = 4,
    min_length_m: float = 1500.0,
    merge_distance_m: float = 250.0,
) -> list[SectionLine]:
    """Across-strike sections through the largest cores, then one along every IP line.

    ``parts`` is the body parts table (the ``inversion_body_parts`` layer); cores are the tightest
    percentile parts, largest first, one section per distinct core.
    """

    sections: list[SectionLine] = []
    if parts is not None and len(parts):
        table = parts.copy()
        table = table[table["percentile"].notna()]
        if len(table):
            tightest = float(table["percentile"].max())
            cores = table[table["percentile"] >= tightest].copy()
            cores["size_proxy"] = (
                cores["strike_length_m"].fillna(0.0)
                * cores["across_strike_width_m"].fillna(0.0)
                * cores["vertical_extent_m"].fillna(0.0)
            )
            cores = cores.sort_values("size_proxy", ascending=False)
            taken: list[tuple[float, float]] = []
            for record in cores.to_dict("records"):
                cx = float(record["centroid_easting_m"])
                cy = float(record["centroid_northing_m"])
                if any(math.hypot(cx - tx, cy - ty) < merge_distance_m for tx, ty in taken):
                    continue
                if len(sections) >= count:
                    break
                taken.append((cx, cy))
                strike = record.get("strike_azimuth_deg")
                azimuth = (
                    (float(strike) + 90.0) % 180.0
                    if strike is not None and math.isfinite(float(strike))
                    else 0.0
                )
                width = float(record.get("across_strike_width_m") or 0.0)
                length = max(min_length_m, 2.0 * width + 600.0)
                dx, dy = _direction(azimuth)
                part_id = (
                    record.get("part_id")
                    or f"{record.get('body', '')} part {record.get('part', '')}"
                )
                sections.append(
                    SectionLine(
                        section_id=f"S{len(sections) + 1:02d}",
                        kind="across_strike",
                        start_easting=cx - dx * length / 2.0,
                        start_northing=cy - dy * length / 2.0,
                        end_easting=cx + dx * length / 2.0,
                        end_northing=cy + dy * length / 2.0,
                        azimuth_deg=azimuth,
                        length_m=length,
                        basis=(
                            f"across the strike of {part_id} (top "
                            f"{float(record.get('depth_to_top_m') or float('nan')):.0f} m)"
                        ),
                        source_id=str(part_id),
                        source_scope=str(record.get("scope") or ""),
                    )
                )
    if ip_lines is not None and len(ip_lines):
        for record in ip_lines.to_dict("records"):
            geometry = record.get("geometry")
            if geometry is None or geometry.is_empty:
                continue
            coords = list(geometry.coords)
            (sx, sy), (ex, ey) = coords[0][:2], coords[-1][:2]
            length = float(math.hypot(ex - sx, ey - sy))
            if length <= 0:
                continue
            sections.append(
                SectionLine(
                    section_id=f"S{len(sections) + 1:02d}",
                    kind="ip_line",
                    start_easting=float(sx),
                    start_northing=float(sy),
                    end_easting=float(ex),
                    end_northing=float(ey),
                    azimuth_deg=float(math.degrees(math.atan2(ex - sx, ey - sy)) % 360.0),
                    length_m=length,
                    basis=f"along acquired IP line {record.get('line_id', '')}",
                    source_id=str(record.get("line_id", "")),
                )
            )
    return sections


def sample_section(
    grid: np.ndarray, origin, cell: float, line: SectionLine, *, step_m: float = 10.0
):
    """Containing-cell values in the vertical plane; ``origin`` is the grid's lower corner.

    Returns along-line distances, the grid's elevation levels, and a ``(levels, samples)`` array
    of values (NaN outside the grid or where the grid is blank).
    """

    distance, east, north = line.coordinates(step_m)
    nz, ny, nx = grid.shape
    indices, inside = bodies._grid_indices(np.column_stack((east, north)), origin, cell, (nx, ny))
    ix, iy = indices[inside].T
    values = np.full((nz, len(distance)), np.nan)
    values[:, inside] = grid[:, iy, ix]
    elevations = origin[2] + (np.arange(nz) + 0.5) * cell
    return distance, elevations, values


#: Where each model's DOI grid is loaded, keyed by the quantity it belongs to.
DOI_GRIDS = {"susceptibility": "doi_index", "mvi_amplitude": "mvi_doi_index"}


def load_scope_grids(scope_dir: Path, *, epsg: int, terrain_of, cutoff_percentile: float | None):
    """Regular grids of susceptibility, MVI amplitude and each model's DOI index for a scope.

    A model's DOI grid is the one it was judged against, with that DOI's threshold and basis.
    An MVI model's own DOI counts only where its record says it was estimated: older runs
    estimated none, and a ``doi_index`` array in their MVI file is not one.
    """

    import pyvista as pv

    from mining_pipeline.core.magnetics.model_quality import magnetic_doi_basis

    scope_dir = Path(scope_dir)
    scope = scope_dir.name
    result: dict[str, Any] = {}
    metadata = bodies.scope_metadata(scope_dir)
    for stem, array_name, quantity in (
        ("Scalar_Susceptibility_Model", "susceptibility_si", "susceptibility"),
        ("MVI_Sparse_Spherical_Model", "magnetization_amplitude_si", "mvi_amplitude"),
    ):
        path = scope_dir / f"{scope}_{stem}_v01.vtu"
        if not path.is_file():
            continue
        model = pv.read(path)
        if array_name not in model.cell_data:
            continue
        values = np.asarray(model.cell_data[array_name], dtype=float)
        centres = np.asarray(model.cell_centers().points, dtype=float)
        edge = np.cbrt(np.abs(np.asarray(model.compute_cell_sizes()["Volume"], dtype=float)))
        widths = np.column_stack((edge, edge, edge))
        if cutoff_percentile and "sensitivity" in model.cell_data:
            weights = np.asarray(model.cell_data["sensitivity"], dtype=float)
            if np.isfinite(weights).any():
                floor = sensitivity_floor(
                    weights,
                    edge**3,
                    float(cutoff_percentile),
                    recorded_core(model.cell_data, metadata),
                )
                values = np.where(weights >= floor, values, np.nan)
        finite_widths = widths[np.isfinite(widths[:, 0])]
        cell = float(np.median(finite_widths[:, 0])) if len(finite_widths) else 25.0
        grid, origin, spacing = bodies.build_regular_grid(centres, widths, values, cell=cell)
        grid = bodies.mask_above_terrain(grid, origin, spacing, terrain_of)
        result[quantity] = {"grid": grid, "origin": origin, "cell": spacing}
        kind = "scalar" if quantity == "susceptibility" else "mvi"
        basis = magnetic_doi_basis(metadata, kind)
        # A scalar file's DOI predates any record of its basis in the oldest runs.
        if "doi_index" not in model.cell_data or (basis is None and kind == "mvi"):
            continue
        doi_values = np.asarray(model.cell_data["doi_index"], dtype=float)
        doi_grid, doi_origin, doi_cell = bodies.build_regular_grid(
            centres, widths, doi_values, cell=cell
        )
        record = metadata.get(
            "depth_of_investigation" if kind == "scalar" else "mvi_depth_of_investigation", {}
        )
        result[DOI_GRIDS[quantity]] = {
            "grid": doi_grid,
            "origin": doi_origin,
            "cell": doi_cell,
            "threshold": record.get("threshold", MAGNETIC_DOI_THRESHOLD),
            "basis": basis or "reference_pair",
        }
    return result


def write_sections(output_dir: Path, prefix: str, epsg: int, sections) -> Path | None:
    """The planned section lines as a GeoPackage layer plus a JSON list, for the project."""

    import geopandas as gpd

    from mining_pipeline.core.spatial import vector_io

    if not sections:
        return None
    path = Path(output_dir) / f"{prefix}{SECTIONS_SUFFIX}.gpkg"
    path.unlink(missing_ok=True)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [asdict(section) for section in sections],
        geometry=[section.geometry for section in sections],
        crs=f"EPSG:{epsg}",
    )
    vector_io.write_layer(frame, path, SECTIONS_LAYER)
    (Path(output_dir) / f"{prefix}{SECTIONS_SUFFIX}.json").write_text(
        json.dumps([asdict(section) for section in sections], indent=2) + "\n", encoding="utf-8"
    )
    return path


def project_hole(hole, line: SectionLine, *, max_offset_m: float = 150.0) -> dict[str, Any] | None:
    """A drill hole's path projected into the section plane, or None when it passes too far off it.

    ``hole`` carries ``hole_id``, ``role`` and ``points``, the path as (easting, northing,
    elevation) rows from the collar down. The hole is kept when some part of the path comes within
    ``max_offset_m`` of the plane and within 50 m of the line's ends along it. Returns the
    along-line distance and elevation of every path point and the path's closest offset.
    """

    points = np.atleast_2d(np.asarray(hole["points"], dtype=float))
    dx, dy = _direction(line.azimuth_deg)
    rel_x = points[:, 0] - line.start_easting
    rel_y = points[:, 1] - line.start_northing
    along = rel_x * dx + rel_y * dy
    across = -rel_x * dy + rel_y * dx
    # A path whose points lie on both sides of the plane passes through it.
    offset = 0.0 if across.min() <= 0.0 <= across.max() else float(np.abs(across).min())
    if offset > max_offset_m or along.max() < -50.0 or along.min() > line.length_m + 50.0:
        return None
    return {
        "hole_id": str(hole.get("hole_id", "")),
        "role": str(hole.get("role", "")),
        "along_m": along,
        "elevation_m": points[:, 2],
        "offset_m": offset,
    }
