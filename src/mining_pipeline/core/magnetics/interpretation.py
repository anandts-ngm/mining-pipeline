"""Equivalent-source gridding and magnetic interpretation products."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.field_basis import grid_declination

if TYPE_CHECKING:
    from mining_pipeline.core.magnetics.processing import MagneticTrialSettings, _WmmField

#: Every gridded field here is an equivalent-source prediction at one constant elevation at or
#: above the highest reading, so the readings taken lower down are in effect upward-continued.
PREDICTION_SURFACE_CAVEAT = (
    "Gridded by equivalent sources onto one constant-elevation surface above every reading, "
    "so the field is upward-continued relative to the lower readings and the shortest "
    "wavelengths they recorded are smoothed; the grid is not the field at each reading's height."
)


def derivative_products(
    data,
    *,
    upward_heights_m=(),
    inclination_deg: float | None = None,
    declination_deg: float | None = None,
):
    """The standard derivative suite from one gridded total-field grid.

    One implementation for every field this campaign grids - per survey block, and the merged
    UAV-plus-ground field. Two versions of these operators would drift, and the drift would
    show up as a tilt derivative that disagrees with itself across a survey boundary rather
    than as a failure anybody could see.

    The field is padded before transforming and unpadded after: a Fourier derivative wraps at
    the edge, and without the pad every sheet carries a rim of anomalies that are the grid's
    own boundary. The mean is removed first and added back to the quantities that keep a
    datum - upward continuation and reduction to the pole - and not to the derivatives, which
    are differences and have none.

    ``reduced_to_pole`` is computed only when both angles are supplied; the caller decides
    whether the inducing field is steep enough for the operator to be stable.
    """

    import warnings

    import harmonica as hm
    import numpy as np
    import xrft

    pad = {
        "northing": max(8, min(64, len(data.coords["northing"]) // 2)),
        "easting": max(8, min(64, len(data.coords["easting"]) // 2)),
    }
    mean = float(data.mean())
    padded = xrft.pad(data - mean, pad_width=pad)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=FutureWarning, module=r"harmonica|xrft")
        derivative_x = hm.derivative_easting(padded)
        derivative_y = hm.derivative_northing(padded)
        derivative_z = hm.derivative_upward(padded)
        products = {
            "residual_tmi": data,
            "first_vertical_derivative": xrft.unpad(derivative_z, pad_width=pad),
            "horizontal_gradient": xrft.unpad(
                np.sqrt(derivative_x**2 + derivative_y**2), pad_width=pad
            ),
            "analytic_signal": xrft.unpad(
                np.sqrt(derivative_x**2 + derivative_y**2 + derivative_z**2), pad_width=pad
            ),
            "tilt_derivative": np.degrees(xrft.unpad(hm.tilt_angle(padded), pad_width=pad)),
        }
        for height in upward_heights_m:
            products[f"upward_{int(height)}m"] = (
                xrft.unpad(hm.upward_continuation(padded, height), pad_width=pad) + mean
            )
        if inclination_deg is not None and declination_deg is not None:
            products["reduced_to_pole"] = (
                xrft.unpad(
                    hm.reduction_to_pole(
                        padded, inclination=inclination_deg, declination=declination_deg
                    ),
                    pad_width=pad,
                )
                + mean
            )
    return products


def block_outline(coverage, block_id: str):
    """The coverage polygon that trims one block's grid to ground that was surveyed.

    Without it the alternative is not a smaller product but an unmasked one, predicting over
    ground nobody flew, so an absent polygon is a campaign fault rather than a shrug. It is
    named here instead of surfacing as an out-of-bounds index deep inside the gridding, after
    the expensive work and with nothing in the message to say which block was missing.
    """

    outlines = coverage.loc[coverage["block_id"].eq(block_id), "geometry"]
    if outlines.empty:
        raise MagneticCampaignError(
            f"{block_id} has no coverage polygon, so its grid cannot be masked to surveyed "
            f"ground; coverage carries {sorted(set(coverage['block_id']))}"
        )
    return outlines.iloc[0]


def build_interpretation_grids(
    observations,
    lines,
    coverage,
    settings: CampaignSettings,
    *,
    induced_magnetization_supported: bool,
    diagnostic_settings: MagneticTrialSettings | None = None,
    wmm: _WmmField | None = None,
):
    import rasterio.features
    import xarray as xr
    from affine import Affine
    from shapely.geometry import mapping

    diagnostic = diagnostic_settings is not None
    if diagnostic and wmm is None:
        raise MagneticCampaignError("diagnostic magnetic gridding requires its WMM field")
    grid_settings = diagnostic_settings if diagnostic_settings is not None else settings
    spacing = grid_settings.grid_spacing_m
    xmin, ymin, xmax, ymax = lines.total_bounds
    xmin = math.floor((xmin - grid_settings.line_buffer_m) / spacing) * spacing
    ymin = math.floor((ymin - grid_settings.line_buffer_m) / spacing) * spacing
    xmax = math.ceil((xmax + grid_settings.line_buffer_m) / spacing) * spacing
    ymax = math.ceil((ymax + grid_settings.line_buffer_m) / spacing) * spacing
    eastings = np.arange(xmin + spacing / 2, xmax, spacing)
    northings = np.arange(ymin + spacing / 2, ymax, spacing)
    if not eastings.size or not northings.size:
        raise MagneticCampaignError("survey extent is too small for the configured grid")
    names = [
        "residual_tmi",
        "first_vertical_derivative",
        "horizontal_gradient",
        "analytic_signal",
        "tilt_derivative",
        *(f"upward_{int(height)}m" for height in settings.upward_continuations_m),
    ]
    # Reduction to the pole is a standard sheet wherever the field is steep enough for the
    # operator to be stable; whether the induced assumption holds is recorded, not enforced,
    # and the sheet carries the caveat.
    if diagnostic and wmm is not None:
        # The diagnostic contract uses a single declared WMM field and retains its original
        # RTP assumption. Campaign gridding retains the per-observation IGRF qualification.
        inclination_median = wmm.inclination_deg
        rtp_computed = True
        names = [
            "tmi_residual",
            "reduced_to_pole",
            "total_gradient_amplitude",
            "tilt_angle",
        ]
    else:
        inclination_median = float(
            np.nanmedian(observations["igrf_inclination_deg"].to_numpy(float))
        )
        rtp_computed = abs(inclination_median) >= float(
            settings.reduced_to_pole_min_inclination_deg
        )
        if rtp_computed:
            names.append("reduced_to_pole")
    grids = {name: np.full((len(northings), len(eastings)), np.nan, dtype=float) for name in names}
    prediction_height = _prediction_height(observations)
    cv_rows: list[dict[str, float | str | int]] = []
    parameter_selection = []
    field_basis = []
    skipped_blocks: list[str] = []
    gridded_blocks = 0
    for block_id, block_lines in lines.groupby("block_id"):
        if diagnostic and coverage.loc[coverage["block_id"].eq(block_id)].empty:
            continue
        block = observations[observations["block_id"].eq(block_id)].copy()
        value_column = (
            "tmi_residual_nt"
            if diagnostic
            else "levelled_nt"
            if "levelled_nt" in block
            else "tmi_anomaly_nt"
        )
        reduction_spacing = (
            diagnostic_settings.block_reduce_m if diagnostic_settings is not None else spacing
        )
        reduced = _block_reduce(block, value_column, reduction_spacing)
        minimum_readings = 30 if diagnostic else MIN_REDUCED_READINGS_FOR_GRID
        if len(reduced) < minimum_readings:
            if diagnostic:
                from mining_pipeline.core.magnetics.processing import MagneticProcessingError

                raise MagneticProcessingError(
                    f"{block_id} has too few binned readings for gridding"
                )
            # A survey is not one tidy rectangle. Separate areas, an aborted flight, a strip flown
            # to tie two blocks together - any of these leaves a block too thin to grid, and
            # failing the campaign over one of them discards every block that was fine. The block
            # is recorded as ungridded, which is a different statement from "gridded and empty".
            skipped_blocks.append(str(block_id))
            continue
        if diagnostic_settings is not None:
            import harmonica as hm

            gridder = hm.EquivalentSources(
                depth=diagnostic_settings.equivalent_source_depth_m,
                damping=diagnostic_settings.equivalent_source_damping,
                parallel=False,
            )
        else:
            parameters, diagnostics, validation = select_equivalent_source_parameters(
                block, value_column, settings
            )
            parameter_selection.append({"block_id": str(block_id), **diagnostics})
            cv_rows.extend(validation)
            gridder = _gridder(len(reduced), settings, **parameters)
        bounds = block_lines.total_bounds
        x_index = np.flatnonzero(
            (eastings >= bounds[0] - grid_settings.line_buffer_m)
            & (eastings <= bounds[2] + grid_settings.line_buffer_m)
        )
        y_index = np.flatnonzero(
            (northings >= bounds[1] - grid_settings.line_buffer_m)
            & (northings <= bounds[3] + grid_settings.line_buffer_m)
        )
        block_x, block_y = eastings[x_index], northings[y_index]
        xx, yy = np.meshgrid(block_x, block_y)
        gridder.fit(
            (
                reduced["easting_m"].to_numpy(),
                reduced["northing_m"].to_numpy(),
                reduced["altitude_m"].to_numpy(),
            ),
            reduced["field_nt"].to_numpy(),
        )
        predicted = gridder.predict((xx, yy, np.full_like(xx, prediction_height)))
        data = xr.DataArray(
            predicted,
            coords={"northing": block_y, "easting": block_x},
            dims=("northing", "easting"),
        )
        field = (
            grid_declination(
                block,
                grid_settings.target_epsg,
                true_declination=wmm.declination_deg,
                source_model="WMM",
            )
            if diagnostic and wmm is not None
            else grid_declination(block, settings.target_epsg)
            if rtp_computed
            else None
        )
        if field is not None:
            field_basis.append({"block_id": str(block_id), **field["field_metadata"]})
        products = derivative_products(
            data,
            upward_heights_m=() if diagnostic else settings.upward_continuations_m,
            inclination_deg=(
                wmm.inclination_deg
                if diagnostic and wmm is not None
                else float(block["igrf_inclination_deg"].median())
                if rtp_computed
                else None
            ),
            declination_deg=field["declination"] if field is not None else None,
        )
        if diagnostic:
            products = {
                "tmi_residual": products["residual_tmi"],
                "reduced_to_pole": products["reduced_to_pole"],
                "total_gradient_amplitude": products["analytic_signal"],
                "tilt_angle": products["tilt_derivative"],
            }
        geometry = block_outline(coverage, block_id)
        block_transform = Affine(
            spacing,
            0,
            block_x[0] - spacing / 2,
            0,
            -spacing,
            block_y[-1] + spacing / 2,
        )
        mask = np.flipud(
            rasterio.features.rasterize(
                [(mapping(geometry), 1)],
                out_shape=predicted.shape,
                transform=block_transform,
                fill=0,
                dtype="uint8",
            ).astype(bool)
        )
        selection = np.ix_(y_index, x_index)
        for name, values in products.items():
            array = np.asarray(values)
            target = grids[name][selection]
            target[mask] = array[mask]
            grids[name][selection] = target
        gridded_blocks += 1
    if not gridded_blocks and not diagnostic:
        raise MagneticCampaignError(
            "no survey block carried enough readings to grid (minimum "
            f"{MIN_REDUCED_READINGS_FOR_GRID} after block reduction); "
            f"{len(skipped_blocks)} block(s) were too thin"
        )
    transform = Affine(spacing, 0, xmin, 0, -spacing, ymax)
    metrics: dict[str, float | int | str] = dict(_cv_metrics(cv_rows))
    metrics["equivalent_source_parameter_selection"] = json.dumps(
        parameter_selection, sort_keys=True
    )
    metrics["prediction_height_m"] = prediction_height
    metrics["prediction_surface_caveat"] = PREDICTION_SURFACE_CAVEAT
    metrics["grid_spacing_m"] = spacing
    metrics["rtp_computed"] = bool(rtp_computed)
    metrics["rtp_inclination_deg"] = inclination_median
    metrics["rtp_assumption_supported"] = bool(induced_magnetization_supported)
    metrics["rtp_field_basis"] = json.dumps(field_basis, sort_keys=True)
    metrics["blocks_gridded"] = gridded_blocks
    metrics["blocks_too_thin_to_grid"] = len(skipped_blocks)
    if skipped_blocks:
        log.info(
            "%d block(s) carried fewer than %d reduced readings and were not gridded: %s",
            len(skipped_blocks),
            MIN_REDUCED_READINGS_FOR_GRID,
            ", ".join(skipped_blocks),
        )
    return grids, transform, cv_rows, metrics


def build_merged_field(
    airborne,
    ground,
    mask_geometry,
    settings: CampaignSettings,
    *,
    nominal_spacing_m: float | None = None,
    source_depth_m: float | None = None,
):
    """One continuous residual field from both systems, gap-free over ``mask_geometry``.

    The two surveys observe at different heights: the UAV around 23 m above ground, the walking
    magnetometer at about 1 m. Mosaicking their separate grids would put a false step along the
    seam, because the closer sensor sees short wavelengths the aircraft cannot. Instead every
    reading from both systems is block-reduced and fed, at its own true elevation, into a single
    equivalent-source model, which is then predicted onto one grid at one constant height. The
    differing heights are handled by the forward model rather than by a levelling fudge, so the
    result is seamless by construction and fills the space between lines by interpolation.

    ``mask_geometry`` is the area to render, normally the union of both coverages with interior
    holes closed. Because prediction is defined everywhere, the returned ``distance_m`` grid gives
    the distance from each cell to the nearest reading, which is how far the value is inferred.
    """

    import numpy as np
    import pandas as pd
    import rasterio.features
    from affine import Affine
    from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]
    from shapely.geometry import mapping

    spacing = settings.grid_spacing_m
    frames = []
    for source, frame in (("airborne", airborne), ("ground", ground)):
        if frame is None or not len(frame):
            continue
        column = "levelled_nt" if "levelled_nt" in frame else "tmi_anomaly_nt"
        reduced = _block_reduce(frame, column, spacing)
        reduced["source"] = source
        frames.append(reduced)
    if not frames:
        raise MagneticCampaignError("a merged field needs at least one survey")
    reduced = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    if len(reduced) < 30:
        raise MagneticCampaignError("too few readings for a merged field")

    xmin, ymin, xmax, ymax = mask_geometry.bounds
    xmin = math.floor(xmin / spacing) * spacing
    ymin = math.floor(ymin / spacing) * spacing
    xmax = math.ceil(xmax / spacing) * spacing
    ymax = math.ceil(ymax / spacing) * spacing
    eastings = np.arange(xmin + spacing / 2, xmax, spacing)
    northings = np.arange(ymin + spacing / 2, ymax, spacing)
    if not eastings.size or not northings.size:
        raise MagneticCampaignError("merged extent is too small for the configured grid")
    xx, yy = np.meshgrid(eastings, northings)

    altitude = reduced["altitude_m"].to_numpy(float)
    prediction_height = math.ceil(float(np.nanmax(altitude)) / 10.0) * 10.0
    gridder = _gridder(len(reduced), settings, depth=source_depth_m)
    gridder.fit(
        (reduced["easting_m"].to_numpy(), reduced["northing_m"].to_numpy(), altitude),
        reduced["field_nt"].to_numpy(),
    )
    transform = Affine(spacing, 0, xmin, 0, -spacing, ymax)
    mask = np.flipud(
        rasterio.features.rasterize(
            [(mapping(mask_geometry), 1)],
            out_shape=xx.shape,
            transform=transform,
            fill=0,
            dtype="uint8",
        ).astype(bool)
    )
    # Predict only where the sheet is drawn. Over a whole licence the bounding box is mostly
    # ground nobody surveyed, and an equivalent source costs the same per cell either way:
    # at Nergui Undur the box is 2.1 million cells and the surveyed part a tenth of that.
    field = np.full(xx.shape, np.nan)
    if mask.any():
        field[mask] = np.asarray(
            gridder.predict((xx[mask], yy[mask], np.full(int(mask.sum()), prediction_height))),
            dtype=float,
        )

    tree = cKDTree(np.column_stack((reduced["easting_m"], reduced["northing_m"])))
    distance_m = np.full(xx.shape, np.nan)
    if mask.any():
        distance, _index = tree.query(np.column_stack((xx[mask], yy[mask])))
        distance_m[mask] = distance
    reach, support_basis = merged_support_distance(settings, nominal_spacing_m)
    beyond = np.isfinite(distance_m) & (distance_m > reach)
    inferred = _drop_slivers(beyond, spacing)

    counts = reduced["source"].value_counts() if "source" in reduced else {}
    rendered = int(mask.sum())
    cell_ha = spacing * spacing / 1e4
    inferred_fraction = float(beyond.sum() / rendered) if rendered else float("nan")
    metrics: dict[str, float | int | str] = {
        "merged_prediction_height_m": prediction_height,
        "merged_prediction_surface_caveat": PREDICTION_SURFACE_CAVEAT,
        "merged_grid_spacing_m": spacing,
        "merged_bins_total": int(len(reduced)),
        "merged_bins_airborne": int(counts.get("airborne", 0)),
        "merged_bins_ground": int(counts.get("ground", 0)),
        "merged_area_ha": float(mask.sum() * spacing * spacing / 1e4),
        "merged_cells_filled": int(np.isfinite(field).sum()),
        "merged_gap_cells": int(mask.sum() - np.isfinite(field).sum()),
        "merged_inferred_beyond_m": reach,
        "merged_support_distance_basis": support_basis,
        "merged_inferred_area_ha": float(beyond.sum() * cell_ha),
        "merged_inferred_marked_area_ha": float(inferred.sum() * cell_ha),
        "merged_inferred_fraction": inferred_fraction,
        "merged_inferred_marked_fraction": (
            float(inferred.sum() / rendered) if rendered else float("nan")
        ),
        "merged_inferred_note": (
            f"{beyond.sum() * cell_ha:,.1f} ha of {rendered * cell_ha:,.1f} ha "
            f"({inferred_fraction:.0%}) lies further than {reach:,.0f} m from any reading and is "
            "interpolated rather than measured; patches broader than the sliver limit are "
            f"marked ({inferred.sum() * cell_ha:,.1f} ha)."
        ),
        "merged_max_distance_to_reading_m": (
            float(np.nanmax(distance_m)) if np.isfinite(distance_m).any() else float("nan")
        ),
    }
    agreement = overlap_agreement(airborne, ground)
    if agreement is not None:
        metrics.update(agreement.as_metrics())
    return {
        "field": field,
        "distance_m": distance_m,
        "inferred": inferred,
        "transform": transform,
        "mask": mask,
        "reduced": reduced,
        "metrics": metrics,
    }


def merged_support_distance(settings: CampaignSettings, nominal_spacing_m=None):
    if settings.map_support_distance_m is not None:
        return settings.map_support_distance_m, "configured maximum distance to a measurement bin"
    if settings.survey_selection == "all_valid":
        return max(settings.line_buffer_m, settings.grid_spacing_m), (
            "acquisition coverage buffer; whole-path centroids are not flight-line spacing"
        )
    return max(float(nominal_spacing_m or 0) * 4, settings.grid_spacing_m * 10), (
        "four production-line spacings, with a ten-grid-cell minimum"
    )


def _drop_slivers(
    mask, spacing: float, minimum_area_m2: float = 1e4, minimum_width_m: float = 30.0
):
    """Keep patches that are both broad enough and large enough to be worth marking.

    The space between two adjacent flight lines is a strip a couple of cells wide and kilometres
    long. Marking every one buries the map in a texture that reads as data rather than as a
    caveat. Area alone will not catch them, because a 10 m strip a kilometre long is a hectare;
    width is the discriminator, so a patch is kept only if it survives eroding by
    ``minimum_width_m`` and still covers ``minimum_area_m2``.
    """

    import numpy as np
    from scipy import ndimage

    labels, count = ndimage.label(mask)
    if not count:
        return mask
    cells = max(1, int(round(minimum_width_m / spacing)))
    broad = ndimage.binary_erosion(mask, structure=np.ones((cells, cells), dtype=bool))
    sizes = np.asarray(ndimage.sum(mask, labels, np.arange(1, count + 1)))
    wide_enough = {int(label) for label in np.unique(labels[broad]) if label}
    keep = [
        label
        for label in range(1, count + 1)
        if label in wide_enough and sizes[label - 1] * spacing * spacing >= minimum_area_m2
    ]
    return np.isin(labels, keep) if keep else np.zeros_like(mask)


def merged_mask_geometry(coverage=None, ground_coverage=None, gaps=None):
    """The single contiguous area a merged field should cover.

    The union of what both systems recorded, with interior holes closed, plus any unsurveyed gap
    between flight blocks. Closing the gap is what makes the sheet continuous; the caller marks
    how far each cell sits from a real reading so the inferred part stays visible.
    """

    from shapely.geometry import MultiPolygon, Polygon
    from shapely.ops import unary_union

    parts = [
        frame.geometry.union_all()
        for frame in (coverage, ground_coverage, gaps)
        if frame is not None and len(frame)
    ]
    if not parts:
        raise MagneticCampaignError("a merged field needs at least one coverage polygon")
    union = unary_union(parts)
    pieces = union.geoms if union.geom_type == "MultiPolygon" else [union]
    closed = MultiPolygon([Polygon(piece.exterior) for piece in pieces if piece.area > 0])
    return closed.buffer(0)


@dataclass(frozen=True)
class OverlapAgreement:
    """How an airborne and a ground survey compare where they flew the same ground.

    Two models are fitted to the same pairs, because they say different things about the
    instruments. A *level* difference is a datum offset - one survey sitting higher than the
    other by a constant. A *gain* is the ground sensor reading a body more strongly because it
    is closer to it, which is geometry, not levelling, and which no constant can correct.

    ``prefers_gain`` is true when the gain fit explains the overlap materially better. Where it
    is, merging on the median alone leaves an amplitude mismatch across the seam that grows with
    the anomaly - small in the background, worst exactly over the targets.
    """

    pairs: int
    median_difference_nt: float
    gain: float
    intercept_nt: float
    correlation: float
    residual_sigma_gain_nt: float
    residual_sigma_offset_nt: float

    @property
    def prefers_gain(self) -> bool:
        """True when the gain fit beats the constant offset by more than a token margin."""

        if not math.isfinite(self.residual_sigma_gain_nt):
            return False
        return self.residual_sigma_gain_nt < 0.95 * self.residual_sigma_offset_nt

    def as_metrics(self) -> dict[str, float | int]:
        return {
            "merged_overlap_median_difference_nt": self.median_difference_nt,
            "merged_overlap_pairs": self.pairs,
            "merged_overlap_gain": self.gain,
            "merged_overlap_intercept_nt": self.intercept_nt,
            "merged_overlap_correlation": self.correlation,
            "merged_overlap_residual_gain_nt": self.residual_sigma_gain_nt,
            "merged_overlap_residual_offset_nt": self.residual_sigma_offset_nt,
            "merged_overlap_prefers_gain": int(self.prefers_gain),
        }


def _orthogonal_fit(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """Slope and intercept of the line minimising perpendicular distance, not vertical.

    Least squares treats ``x`` as error-free and charges the whole residual to ``y``. Two
    magnetometers over the same ground are both noisy, so that assumption biases the slope
    toward zero - regression dilution - and the bias grows with the noise. On the Nergui Undur
    Zuun overlap it reported 1.234 where the orthogonal fit says 1.288, and fitting the same
    pairs the other way round and inverting gives 1.322: least squares sits at the bottom of
    that bracket, orthogonal regression inside it.

    Equal error variance is assumed, which is the right default for two instruments measuring
    one quantity and the reason the fit is symmetric in its arguments.
    """

    mean_x, mean_y = float(np.mean(x)), float(np.mean(y))
    var_x = float(np.var(x, ddof=1))
    var_y = float(np.var(y, ddof=1))
    covariance = float(np.mean((x - mean_x) * (y - mean_y)) * len(x) / (len(x) - 1))
    if abs(covariance) < 1e-12:
        return 1.0, mean_y - mean_x
    spread = var_y - var_x
    slope = (spread + math.sqrt(spread * spread + 4.0 * covariance * covariance)) / (
        2.0 * covariance
    )
    return float(slope), float(mean_y - slope * mean_x)


def overlap_agreement(airborne, ground, *, radius_m: float = 25.0, min_pairs: int = 20):
    """Compare two surveys where they sample the same ground, as offset and as gain.

    Returns ``None`` when the two never meet often enough to say anything - the same bar the
    median check has always used, so a campaign that reported no overlap still reports none.
    """

    if airborne is None or ground is None or not len(airborne) or not len(ground):
        return None
    import numpy as np
    from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

    column = "levelled_nt" if "levelled_nt" in ground else "tmi_anomaly_nt"
    air_column = "levelled_nt" if "levelled_nt" in airborne else "tmi_anomaly_nt"
    tree = cKDTree(np.column_stack((airborne["easting_m"], airborne["northing_m"])))
    distance, index = tree.query(np.column_stack((ground["easting_m"], ground["northing_m"])))
    close = distance <= radius_m
    if close.sum() < min_pairs:
        return None
    air = airborne[air_column].to_numpy(float)[index[close]]
    gnd = ground[column].to_numpy(float)[close]
    both = np.isfinite(air) & np.isfinite(gnd)
    if both.sum() < min_pairs:
        return None
    air, gnd = air[both], gnd[both]
    median = float(np.median(gnd - air))
    offset_sigma = float(np.std(gnd - air - median))
    # A gain needs the airborne field to actually vary; over flat ground the slope is noise.
    if float(np.std(air)) < 1e-9 or float(np.std(gnd)) < 1e-9:
        gain, intercept, correlation, gain_sigma = 1.0, median, float("nan"), offset_sigma
    else:
        gain, intercept = _orthogonal_fit(air, gnd)
        correlation = float(np.corrcoef(air, gnd)[0, 1])
        gain_sigma = float(np.std(gnd - (gain * air + intercept)))
    return OverlapAgreement(
        pairs=int(both.sum()),
        median_difference_nt=median,
        gain=gain,
        intercept_nt=intercept,
        correlation=correlation,
        residual_sigma_gain_nt=gain_sigma,
        residual_sigma_offset_nt=offset_sigma,
    )


log = logging.getLogger(__name__)

#: Block-reduced readings a block needs before it can be gridded. Below this the equivalent-source
#: fit is constrained by fewer points than it has freedom, and the surface it predicts between the
#: lines is invention rather than interpolation.
MIN_REDUCED_READINGS_FOR_GRID = 30


def _block_reduce(block, value_column: str, spacing: float):
    frame = block.copy()
    frame["bin_x"] = np.floor(frame["easting_m"] / spacing) * spacing
    frame["bin_y"] = np.floor(frame["northing_m"] / spacing) * spacing
    return (
        frame.groupby(["bin_x", "bin_y"], as_index=False)
        .agg(
            easting_m=("easting_m", "median"),
            northing_m=("northing_m", "median"),
            altitude_m=("gps_altitude_m", "median"),
            field_nt=(value_column, "median"),
        )
        .dropna()
    )


def _gridder(
    count: int, settings: CampaignSettings, *, depth: float | None = None, damping: float = 1.0
):
    """An equivalent-source gridder.

    ``depth`` is where the source layer sits below the observations. Sources shallower than the
    across-line spacing ring between lines and stripe the map along them, so a merged product
    covering wider gaps sets it from the line spacing rather than the grid cell.
    """

    import harmonica as hm

    common = {
        "depth": float(depth) if depth else max(settings.grid_spacing_m * 2.0, 20.0),
        "damping": damping,
        "block_size": settings.grid_spacing_m,
        "parallel": False,
    }
    if count > 2_500:
        return hm.EquivalentSourcesGB(
            **common,
            window_size=max(settings.grid_spacing_m * 20.0, 200.0),
            random_state=0,
        )
    return hm.EquivalentSources(**common)


def _leave_one_line_out(
    block, value_column: str, settings: CampaignSettings, *, line_ids=None, depth=None, damping=1.0
):
    rows: list[dict[str, float | str | int]] = []
    explicit_lines = line_ids is not None
    line_ids = sorted(block["line_id"].unique()) if line_ids is None else line_ids
    if len(line_ids) < 3:
        return rows
    cap = int(getattr(settings, "lolo_max_lines", 0) or 0)
    if cap and len(line_ids) > cap and not explicit_lines:
        # One equivalent-source fit per held-out line dominates the cost of gridding a dense
        # survey (145 ground lines ran for hours); an evenly spaced subset gives the same picture.
        chosen = np.unique(np.linspace(0, len(line_ids) - 1, cap).round().astype(int))
        line_ids = [line_ids[index] for index in chosen]
    for line_id in line_ids:
        train = _block_reduce(
            block[block["line_id"] != line_id], value_column, settings.grid_spacing_m
        )
        test = _block_reduce(
            block[block["line_id"] == line_id], value_column, settings.grid_spacing_m
        )
        if len(train) < 20 or test.empty:
            continue
        gridder = _gridder(len(train), settings, depth=depth, damping=damping)
        gridder.fit(
            (
                train["easting_m"].to_numpy(float),
                train["northing_m"].to_numpy(float),
                train["altitude_m"].to_numpy(float),
            ),
            train["field_nt"].to_numpy(float),
        )
        predicted = gridder.predict(
            (
                test["easting_m"].to_numpy(float),
                test["northing_m"].to_numpy(float),
                test["altitude_m"].to_numpy(float),
            )
        )
        residual = predicted - test["field_nt"].to_numpy(float)
        rows.append(
            {
                "line_id": str(line_id),
                "observations": len(test),
                "rmse_nt": float(np.sqrt(np.mean(np.square(residual)))),
                "bias_nt": float(np.mean(residual)),
            }
        )
    return rows


def select_equivalent_source_parameters(block, value_column, settings):
    """Select on held-out lines; reserve separate lines for reporting predictive error."""
    baseline = {"depth": max(settings.grid_spacing_m * 2.0, 20.0), "damping": 1.0}
    lines = sorted(block.line_id.unique())
    limit = settings.equivalent_source_tuning_observation_limit
    status = "FIXED_PARAMETERS"
    if settings.equivalent_source_parameter_search:
        status = "INSUFFICIENT_LINES" if len(lines) < 6 else "TUNING_OBSERVATION_LIMIT"
        reduced_count = len(_block_reduce(block, value_column, settings.grid_spacing_m))
        if len(lines) >= 6 and reduced_count <= limit:
            selected = np.unique(
                np.linspace(0, len(lines) - 1, min(6, len(lines))).round().astype(int)
            )
            assessment = [lines[i] for i in selected[::2]]
            tuning = [lines[i] for i in selected[1::2]]
            training = block[~block.line_id.isin(assessment)]
            candidates = {(baseline["depth"], baseline["damping"])} | {
                (baseline["depth"] * factor, damping)
                for factor in settings.equivalent_source_depth_factors
                for damping in settings.equivalent_source_dampings
            }
            if any(
                not np.isfinite([depth, damping]).all() or min(depth, damping) <= 0
                for depth, damping in candidates
            ):
                raise ValueError("equivalent-source depths and damping must be positive and finite")
            trials = []
            for depth, damping in sorted(candidates):
                rows = _leave_one_line_out(
                    training, value_column, settings, line_ids=tuning, depth=depth, damping=damping
                )
                error = _cv_metrics(rows)["lolo_rmse_nt"]
                trials.append(
                    {
                        "depth": depth,
                        "damping": damping,
                        "tuning_rmse_nt": float(error) if np.isfinite(error) else None,
                    }
                )
            successful = [trial for trial in trials if trial["tuning_rmse_nt"] is not None]
            if successful:
                best = min(successful, key=lambda trial: trial["tuning_rmse_nt"])
                parameters = {key: best[key] for key in ("depth", "damping")}
                validation = _leave_one_line_out(
                    block, value_column, settings, line_ids=assessment, **parameters
                )
                return (
                    parameters,
                    {
                        "status": "SELECTED_ON_SEPARATE_TUNING_LINES",
                        "selected": parameters,
                        "tuning_lines": [str(v) for v in tuning],
                        "assessment_lines": [str(v) for v in assessment],
                        "trials": trials,
                        "tuning_observations": reduced_count,
                    },
                    validation,
                )
            status = "INSUFFICIENT_TUNING_OBSERVATIONS"
    return (
        baseline,
        {"status": status, "selected": baseline},
        _leave_one_line_out(block, value_column, settings),
    )


def _cv_metrics(rows) -> dict[str, float | int]:
    if not rows:
        return {"lolo_lines": 0, "lolo_rmse_nt": float("nan"), "lolo_bias_nt": float("nan")}
    weights = np.array([row["observations"] for row in rows], dtype=float)
    line_rmse = np.array([row["rmse_nt"] for row in rows], dtype=float)
    return {
        "lolo_lines": len(rows),
        "lolo_rmse_nt": float(np.sqrt(np.average(np.square(line_rmse), weights=weights))),
        "lolo_mean_line_rmse_nt": float(np.average(line_rmse, weights=weights)),
        "lolo_bias_nt": float(np.average([row["bias_nt"] for row in rows], weights=weights)),
    }


def _prediction_height(observations) -> float:
    altitude = observations["gps_altitude_m"].to_numpy(float)
    finite = altitude[np.isfinite(altitude)]
    if not finite.size:
        raise MagneticCampaignError("a common observation elevation needs valid survey altitude")
    return math.ceil(float(np.max(finite)) / 10.0) * 10.0
