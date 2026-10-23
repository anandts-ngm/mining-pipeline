"""Grids of levelled gamma-ray values: ordinary kriging per survey block and quantity, merged.

Gamma rays are not a potential field, so the magnetic equivalent sources do not apply; each
block is kriged from the accepted records on its own lines (``core/geostatistics.krige``). A
record's counting sigma has two parts (``OperatorFit.variance_floor``): random counting noise,
which is independent between records, and a floor that does not shrink with counts and is
shared by every record. Only the random part is each record's measurement-error variance in the
kriging system and the floor of the variogram's nugget (``fit_variogram``'s ``nugget_floor``):
the nugget of raw records holds that noise, which the error variance already carries, and
counting it twice would smooth the grid twice. The kriged surface is the noise-free signal (the
nugget filtered).

Each cell carries these uncertainties beside the estimate:
- ``kriging_sigma``: the model's uncertainty of the signal there, short-range geology and the
  records' random counting errors included;
- ``counting_sigma``: that random counting part alone, carried through the kriging weights,
  for reference; it is inside ``kriging_sigma``, not beside it;
- ``level_sigma``: the flights' level errors carried through the kriging weights, shared by the
  records of a flight and correlated between flights that were levelled together (the levelling
  report's offset covariance). A record kept at its level as flown, or every record of a
  quantity that is not levelled, carries a level error of its flight's own, with the spread of
  flight levels: omega where the quantity is levelled, the upper end of omega's 95% interval
  where it is not (its estimate can be zero without the levels being known). Where flight levels
  cannot be identified the layer is missing, with the reason;
- ``floor_sigma``: the counting-sigma floor, shared by every record, carried through the weights;
- ``total_sigma``: the root of the sum of the squares of ``kriging_sigma``, ``level_sigma`` and
  ``floor_sigma``, which are separate errors.
The height coefficient's uncertainty and the calibration's are common to the whole survey and
stay in the corrections ledger, not in the grids.

A block's cells reach as far from its lines as each line's blanking distance
(``survey_lines.assign_blanking``) and no further than the licence boundary. Where the reaches of
blocks overlap, a cell belongs to the block with the nearest line, one choice for every
quantity, so a ratio of two grids never mixes blocks. Each block's grid is judged by leaving one
line out at a time (``geostatistics.cross_validate`` with groups). Dense kriging holds a few
square matrices of a block's record count, so a block with more than
``grid_max_block_records`` records is refused with the reason.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from mining_pipeline.core import geostatistics, survey_lines
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings

#: Gridded quantity -> (levelled record column, unit).
GRIDDED = {
    "k_pct": ("k_pct_levelled", "%"),
    "eu_ppm": ("eu_ppm_levelled", "ppm"),
    "eth_ppm": ("eth_ppm_levelled", "ppm"),
    "tc_cps": ("tc_cps_at_reference_levelled", "cps"),
}
#: Gridded quantity -> its quantity in the levelling report.
LEVELLING = {"k_pct": "k", "eu_ppm": "eu", "eth_ppm": "eth", "tc_cps": "tc"}
LAYERS = (
    "estimate",
    "kriging_sigma",
    "counting_sigma",
    "level_sigma",
    "floor_sigma",
    "total_sigma",
)
#: Targets kriged at once; bounds the memory of the record-by-target covariance.
_BATCH = 2000
#: Peak bytes per squared record in a block: kriging peaked at 51.4 and leave-one-line-out at 41.0
#: on 3,000 synthetic records, one after the other (architecture.md). States what a refused block needs.
PEAK_BYTES_PER_SQUARED_RECORD = 52.0


@dataclass(frozen=True)
class Frame:
    """A north-up grid: west and north edges, square cells, columns and rows."""

    west: float
    north: float
    cell_m: float
    columns: int
    rows: int

    def centres(self) -> tuple[np.ndarray, np.ndarray]:
        """Cell-centre eastings and northings, row 0 at the north."""

        x = self.west + (np.arange(self.columns) + 0.5) * self.cell_m
        y = self.north - (np.arange(self.rows) + 0.5) * self.cell_m
        return np.meshgrid(x, y)

    def transform(self):
        from rasterio.transform import from_origin

        return from_origin(self.west, self.north, self.cell_m, self.cell_m)


@dataclass
class Grids:
    frame: Frame
    #: Quantity -> layer (``LAYERS``) -> array, north row first.
    layers: dict[str, dict[str, np.ndarray]]
    coverage: gpd.GeoDataFrame
    #: The block each cell was kriged from ("" outside every block), one for all quantities.
    owner: np.ndarray
    #: Block -> its gridding report, or why it was not gridded.
    blocks: dict[str, dict] = field(default_factory=dict)


def coverage(lines, boundary, settings: RadiometricSettings) -> tuple[gpd.GeoDataFrame, dict]:
    """Each griddable block's cells' reach: its lines buffered by their blanking distances.

    A block needs ``grid_min_production_lines`` production lines; one with fewer is reported,
    not gridded. The reach is clipped to the licence boundary when one is bound.
    """

    blanked, blanking = survey_lines.assign_blanking(
        lines,
        configured_m=settings.grid_blanking_distance_m,
        floor_m=settings.grid_blanking_floor_m,
    )
    area = shapely.union_all(boundary.geometry.to_numpy()) if boundary is not None else None
    rows, skipped = [], {}
    for block_id, part in blanked.groupby("block_id", sort=True):
        production = int((part.line_role == "production").sum())
        if production < settings.grid_min_production_lines:
            skipped[str(block_id)] = {
                "gridded": False,
                "reason": f"{production} production lines, fewer than "
                f"{settings.grid_min_production_lines}",
            }
            continue
        reach = shapely.union_all(
            [
                geometry.buffer(float(distance))
                for geometry, distance in zip(part.geometry, part.blanking_distance_m, strict=True)
            ]
        )
        if area is not None:
            reach = reach.intersection(area)
        if reach.is_empty:
            skipped[str(block_id)] = {"gridded": False, "reason": "no cell inside the licence"}
            continue
        record = blanking.get(str(block_id), {})
        rows.append(
            {
                "block_id": str(block_id),
                "production_lines": production,
                "line_spacing_m": float(record.get("line_spacing_m", math.nan)),
                "blanking_distance_m": float(part.blanking_distance_m.max()),
                "geometry": reach,
            }
        )
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows,
        columns=[
            "block_id",
            "production_lines",
            "line_spacing_m",
            "blanking_distance_m",
            "geometry",
        ],
        geometry="geometry",
        crs=lines.crs,
    )
    return frame, skipped


def frame_for(reach: gpd.GeoDataFrame, cell_m: float) -> Frame:
    """The grid holding every block's reach, its edges on multiples of the cell size."""

    west, south, east, north = reach.total_bounds
    west, south = math.floor(west / cell_m) * cell_m, math.floor(south / cell_m) * cell_m
    east, north = math.ceil(east / cell_m) * cell_m, math.ceil(north / cell_m) * cell_m
    return Frame(
        west,
        north,
        cell_m,
        int(round((east - west) / cell_m)),
        int(round((north - south) / cell_m)),
    )


def cell_owners(reach: gpd.GeoDataFrame, lines, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Each cell's block: the one whose reach holds it, the one with the nearest line where reaches overlap."""

    owner = np.full(x.shape, "", dtype=object)
    nearest = np.full(x.shape, np.inf)
    for row in reach.itertuples():
        inside = shapely.contains_xy(row.geometry, x, y)
        own_lines = shapely.union_all(
            lines.geometry[lines.block_id.astype(str) == row.block_id].to_numpy()
        )
        distance = shapely.distance(own_lines, shapely.points(x[inside], y[inside]))
        closer = distance < nearest[inside]
        cells = tuple(index[closer] for index in np.nonzero(inside))
        nearest[cells] = distance[closer]
        owner[cells] = row.block_id
    return owner


def fit_model(xy, values, random_variance, settings: RadiometricSettings, rng):
    """The block's covariance model for a quantity, the random counting variance below its nugget.

    The fitted nugget is held at or above the records' mean random counting variance
    (``fit_variogram``'s ``nugget_floor``) and the model keeps what lies above it.
    """

    picked = rng.choice(
        len(values), min(len(values), settings.variogram_max_records), replace=False
    )
    experimental = geostatistics.experimental_variogram(
        xy[picked],
        values[picked],
        lag_m=settings.variogram_lag_m,
        max_distance_m=settings.variogram_max_distance_m,
    )
    floor = float(np.mean(random_variance))
    fitted = geostatistics.fit_variogram(experimental, kind="spherical", nugget_floor=floor)
    model = geostatistics.CovarianceModel(
        "spherical", fitted.sill, fitted.range_m, max(fitted.nugget - floor, 0.0)
    )
    return model, {
        "kind": "spherical",
        "sill": fitted.sill,
        "range_m": fitted.range_m,
        "nugget_fitted": fitted.nugget,
        "mean_random_counting_variance": floor,
        "nugget_floor_binds": bool(fitted.nugget <= floor * (1 + 1e-6) + 1e-12),
        "nugget": model.nugget,
        "variogram_records": len(picked),
        "variogram_lags": len(experimental),
    }


def level_errors(part: pd.DataFrame, quantity: str, column: str, entry: dict):
    """Each record's coefficient on its flight's level error, its group, and the groups' covariance.

    Returns ``(coefficient, groups, covariance)`` or, where flight levels cannot be identified, a
    reason. On the log scale a level error moves a value in proportion to it, so the coefficient
    is the value; on the additive scale it is one.
    """

    name = LEVELLING[quantity]
    values = part[column].to_numpy(dtype=float)
    coefficient = values if entry.get("scale", "log") == "log" else np.ones(len(part))
    flights = part.recording.astype(str).to_numpy()
    applied = bool(entry.get("applied"))
    if applied:
        spread = float(entry["omega"])
        tied = (part[f"level_status_{name}"] == "levelled").to_numpy()
        basis = "offset covariance of the flights levelled together; omega for levels kept as flown"
    else:
        interval = entry.get("omega_interval_95") or (None, None)
        if interval[1] is None:
            return "flight levels not identifiable, so their uncertainty is unknown"
        spread = float(interval[1])
        tied = np.zeros(len(part), dtype=bool)
        basis = "not levelled: the upper end of omega's 95% interval, per flight"
    groups = np.where(tied, flights, np.char.add(flights.astype(str), "|as flown"))
    labels = sorted(set(groups))
    covariance = pd.DataFrame(0.0, index=labels, columns=labels)
    if applied and entry.get("offset_covariance"):
        fitted = pd.DataFrame(
            entry["offset_covariance"]["matrix"],
            index=entry["offset_covariance"]["flights"],
            columns=entry["offset_covariance"]["flights"],
        )
        own = [label for label in labels if label in fitted.index]
        covariance.loc[own, own] = fitted.loc[own, own].to_numpy()
    for label in labels:
        if label.endswith("|as flown"):
            covariance.loc[label, label] = spread**2
    return coefficient, groups, covariance, basis


def _validation(xy, values, random_variance, lines_of, model) -> dict:
    table = geostatistics.cross_validate(
        xy, values, model, groups=lines_of, error_variance=random_variance
    )
    standardised = table.standardised_error.to_numpy(dtype=float)
    error = table.error.to_numpy(dtype=float)
    return {
        "method": "leave one line out",
        "lines": int(len(np.unique(lines_of))),
        "mean_error": float(np.mean(error)),
        "rms_error": survey_lines.rms(error),
        "rms_error_relative_to_mean": survey_lines.rms(error) / float(np.mean(values)),
        "rms_standardised_error": survey_lines.rms(standardised),
    }


def grid(
    records: pd.DataFrame,
    lines,
    boundary,
    settings: RadiometricSettings,
    levelling: dict | None = None,
) -> Grids:
    """Krige every griddable block and quantity and merge the blocks into one grid.

    ``levelling`` is the levelling report (``levelling.level``), which gives each quantity's
    flight-level errors; without it no level sigma is carried.
    """

    reach, skipped = coverage(lines, boundary, settings)
    if reach.empty:
        return Grids(
            Frame(0.0, 0.0, settings.grid_cell_m, 0, 0),
            {},
            reach,
            np.empty((0, 0), dtype=object),
            skipped,
        )
    frame = frame_for(reach, settings.grid_cell_m)
    x, y = frame.centres()
    owner = cell_owners(reach, lines, x, y)
    layers = {
        quantity: {name: np.full((frame.rows, frame.columns), np.nan) for name in LAYERS}
        for quantity in GRIDDED
    }
    line_block = dict(zip(lines.line_id, lines.block_id, strict=True))
    rng = np.random.default_rng(settings.seed)
    blocks: dict[str, dict] = dict(skipped)
    quantities = (levelling or {}).get("quantities", {})
    for row in reach.itertuples():
        block_id = str(row.block_id)
        cells = owner == block_id
        part = records[records.line_id.map(line_block).eq(block_id) & records.accepted.astype(bool)]
        report: dict = {
            "gridded": True,
            "cells": int(cells.sum()),
            "cell_rule": "nearest line where blocks overlap",
            "quantities": {},
        }
        for quantity, (column, unit) in GRIDDED.items():
            values = part[column].to_numpy(dtype=float)
            counting = part[f"{column}_sigma_counting"].to_numpy(dtype=float)
            floor = part[f"{column}_sigma_counting_floor"].to_numpy(dtype=float)
            usable = np.isfinite(values) & np.isfinite(counting) & np.isfinite(floor)
            count = int(usable.sum())
            if count < settings.grid_min_records:
                report["quantities"][quantity] = {
                    "gridded": False,
                    "reason": f"{count} usable records, fewer than {settings.grid_min_records}",
                }
                continue
            if count > settings.grid_max_block_records:
                need = PEAK_BYTES_PER_SQUARED_RECORD * count**2 / 2**30
                raise ValueError(
                    f"block {block_id} has {count} records to krige for {quantity}, more than "
                    f"grid_max_block_records ({settings.grid_max_block_records}); dense kriging "
                    f"would need about {need:.1f} GiB"
                )
            kept = part[usable]
            xy = kept[["x", "y"]].to_numpy(dtype=float)
            values, floor = values[usable], floor[usable]
            random_variance = np.maximum(counting[usable] ** 2 - floor**2, 0.0)
            try:
                model, fitted = fit_model(xy, values, random_variance, settings, rng)
            except ValueError as error:
                report["quantities"][quantity] = {"gridded": False, "reason": str(error)}
                continue
            propagate = {
                "counting": (np.sqrt(random_variance), None),
                "floor": (floor, np.zeros(len(values), dtype=int)),
            }
            level = level_errors(kept, quantity, column, quantities.get(LEVELLING[quantity], {}))
            level_basis = level if isinstance(level, str) else level[3]
            if not isinstance(level, str):
                propagate["level"] = level[:3]
            result = geostatistics.krige(
                xy,
                values,
                np.column_stack((x[cells], y[cells])),
                model,
                error_variance=random_variance,
                batch=_BATCH,
                propagate=propagate,
            )
            target = layers[quantity]
            kriging_sigma = np.sqrt(result.variance)
            level_sigma = result.propagated.get("level", np.full(len(kriging_sigma), np.nan))
            target["estimate"][cells] = result.estimate
            target["kriging_sigma"][cells] = kriging_sigma
            target["counting_sigma"][cells] = result.propagated["counting"]
            target["level_sigma"][cells] = level_sigma
            target["floor_sigma"][cells] = result.propagated["floor"]
            target["total_sigma"][cells] = np.sqrt(
                kriging_sigma**2 + level_sigma**2 + result.propagated["floor"] ** 2
            )
            entry = {
                "gridded": True,
                "unit": unit,
                "records": count,
                "model": fitted,
                "level_sigma_basis": level_basis,
                "median_floor_sigma": float(np.median(floor)),
            }
            if settings.grid_validation:
                entry["validation"] = _validation(
                    xy, values, random_variance, kept.line_id.to_numpy(), model
                )
            report["quantities"][quantity] = entry
        blocks[block_id] = report
    return Grids(frame, layers, reach, owner, blocks)
