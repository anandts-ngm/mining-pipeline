"""Grids of levelled gamma-ray values: ordinary kriging per survey block and quantity, merged.

Gamma rays are not a potential field, so the magnetic equivalent sources do not apply; each
block is kriged from the accepted records on its own lines (``core/geostatistics.krige``),
every record weighted by its counting variance as measurement error. The variogram is fitted
per block and quantity on a seeded subsample, and the mean counting variance is taken out of
its nugget: the nugget of raw records holds the counting noise, which the per-record error
variance already carries, and counting it twice would smooth the grid twice. The kriged
surface is the noise-free signal (the nugget filtered).

Each cell reports three uncertainties beside the estimate, kept apart because they mean
different things. The kriging sigma is the model's uncertainty of the signal there, short-range
geology included. The counting sigma carries the records' counting errors through the kriging
weights, independent between records. The level sigma carries each flight's level error the
same way, but shared by the records of a flight, so it is not averaged down. The height
coefficient's uncertainty and the calibration's are common to the whole survey and stay in the
corrections ledger, not in the grids.

A block's cells reach as far from its lines as each line's blanking distance
(``survey_lines.assign_blanking``) and no further than the licence boundary. Where blocks
overlap, the estimate with the smaller kriging variance is kept. Each block's grid is judged by
leaving one line out at a time (``geostatistics.cross_validate`` with groups).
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
LAYERS = ("estimate", "kriging_sigma", "counting_sigma", "level_sigma")
#: Targets kriged at once; bounds the memory of the record-by-target covariance.
_BATCH = 2000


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
    #: Quantity -> layer (``LAYERS`` and ``block``) -> array, north row first.
    layers: dict[str, dict[str, np.ndarray]]
    coverage: gpd.GeoDataFrame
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


def fit_model(xy, values, counting_variance, settings: RadiometricSettings, rng):
    """The block's covariance model for a quantity, with the mean counting variance out of the nugget."""

    picked = rng.choice(
        len(values), min(len(values), settings.variogram_max_records), replace=False
    )
    experimental = geostatistics.experimental_variogram(
        xy[picked],
        values[picked],
        lag_m=settings.variogram_lag_m,
        max_distance_m=settings.variogram_max_distance_m,
    )
    fitted = geostatistics.fit_variogram(experimental, kind="spherical")
    counting = float(np.mean(counting_variance))
    model = geostatistics.CovarianceModel(
        "spherical", fitted.sill, fitted.range_m, max(fitted.nugget - counting, 0.0)
    )
    return model, {
        "kind": "spherical",
        "sill": fitted.sill,
        "range_m": fitted.range_m,
        "nugget_fitted": fitted.nugget,
        "mean_counting_variance": counting,
        "nugget": model.nugget,
        "variogram_records": len(picked),
        "variogram_lags": len(experimental),
    }


def _validation(xy, values, counting_variance, lines_of, model) -> dict:
    table = geostatistics.cross_validate(
        xy, values, model, groups=lines_of, error_variance=counting_variance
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


def grid(records: pd.DataFrame, lines, boundary, settings: RadiometricSettings) -> Grids:
    """Krige every griddable block and quantity and merge the blocks into one grid."""

    reach, skipped = coverage(lines, boundary, settings)
    if reach.empty:
        return Grids(Frame(0.0, 0.0, settings.grid_cell_m, 0, 0), {}, reach, skipped)
    frame = frame_for(reach, settings.grid_cell_m)
    x, y = frame.centres()
    layers = {
        quantity: {
            **{name: np.full((frame.rows, frame.columns), np.nan) for name in LAYERS},
            "block": np.full((frame.rows, frame.columns), "", dtype=object),
        }
        for quantity in GRIDDED
    }
    best = {quantity: np.full((frame.rows, frame.columns), np.inf) for quantity in GRIDDED}
    line_block = dict(zip(lines.line_id, lines.block_id, strict=True))
    rng = np.random.default_rng(settings.seed)
    blocks: dict[str, dict] = dict(skipped)
    for row in reach.itertuples():
        block_id = str(row.block_id)
        inside = shapely.contains_xy(row.geometry, x, y)
        on_block = records.line_id.map(line_block).eq(block_id) & records.accepted.astype(bool)
        part = records[on_block]
        report: dict = {"gridded": True, "cells": int(inside.sum()), "quantities": {}}
        for quantity, (column, unit) in GRIDDED.items():
            values = part[column].to_numpy(dtype=float)
            counting = part[f"{column}_sigma_counting"].to_numpy(dtype=float)
            level = part[f"{column}_sigma_level"].to_numpy(dtype=float)
            usable = np.isfinite(values) & np.isfinite(counting) & np.isfinite(level)
            if usable.sum() < settings.grid_min_records:
                report["quantities"][quantity] = {
                    "gridded": False,
                    "reason": f"{int(usable.sum())} usable records, fewer than "
                    f"{settings.grid_min_records}",
                }
                continue
            xy = part[["x", "y"]].to_numpy(dtype=float)[usable]
            values, counting, level = values[usable], counting[usable], level[usable]
            try:
                model, fitted = fit_model(xy, values, counting**2, settings, rng)
            except ValueError as error:
                report["quantities"][quantity] = {"gridded": False, "reason": str(error)}
                continue
            result = geostatistics.krige(
                xy,
                values,
                np.column_stack((x[inside], y[inside])),
                model,
                error_variance=counting**2,
                batch=_BATCH,
                propagate={
                    "counting": (counting, None),
                    "level": (level, part.recording.to_numpy()[usable]),
                },
            )
            better = result.variance < best[quantity][inside]
            cells = tuple(index[better] for index in np.nonzero(inside))
            best[quantity][cells] = result.variance[better]
            layers[quantity]["estimate"][cells] = result.estimate[better]
            layers[quantity]["kriging_sigma"][cells] = np.sqrt(result.variance[better])
            layers[quantity]["counting_sigma"][cells] = result.propagated["counting"][better]
            layers[quantity]["level_sigma"][cells] = result.propagated["level"][better]
            layers[quantity]["block"][cells] = block_id
            entry = {"gridded": True, "unit": unit, "records": int(len(values)), "model": fitted}
            if settings.grid_validation:
                entry["validation"] = _validation(
                    xy, values, counting**2, part.line_id.to_numpy()[usable], model
                )
            report["quantities"][quantity] = entry
        blocks[block_id] = report
    return Grids(frame, layers, reach, blocks)
