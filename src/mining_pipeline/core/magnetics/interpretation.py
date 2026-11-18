"""Equivalent-source gridding and magnetic interpretation products."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.field_basis import grid_declination

#: Without a terrain model a grid is predicted at one constant elevation at or above the
#: highest reading, so the readings taken lower down are in effect upward-continued.
PREDICTION_SURFACE_CAVEAT = (
    "Gridded by equivalent sources onto one constant-elevation surface above every reading, "
    "so the field is upward-continued relative to the lower readings and the shortest "
    "wavelengths they recorded are smoothed; the grid is not the field at each reading's height."
)
#: With a terrain model a grid is predicted on the terrain-draped surface the survey was flown
#: or walked on, which is the standard reading of a draped survey.
DRAPED_SURFACE_CAVEAT = (
    "Gridded by equivalent sources onto a terrain-draped surface: the DEM smoothed over its own "
    "cell size, plus the block's median terrain clearance (the sensor height for walked "
    "blocks). Readings taken higher or lower than that clearance are continued to it by the "
    "equivalent-source model. The Fourier derivatives, reduction to the pole, pseudo-gravity "
    "and upward continuations treat the draped grid as if it were level, the standard "
    "approximation for draped data, which holds where the terrain varies slowly against the "
    "anomaly wavelengths."
)
#: The column a reading's modelled elevation is taken from when present. A walked reading is
#: placed at the terrain plus the sensor height rather than at its handheld GPS altitude, whose
#: metre-scale noise would put the sensor below ground on one reading and metres up on the next.
READING_ELEVATION = "reading_elevation_m"

#: How the products of :func:`derivative_products` are computed, for the raster tags.
FOURIER_METHOD = (
    "Fourier operator on the grid with its mean removed, zero-padded by up to 64 cells a side "
    "and unpadded after; the mean is added back to the reduction to the pole and the upward "
    "continuations only; a terrain-draped grid is treated as level"
)
GRADIENT_METHOD = (
    "horizontal derivatives by central differences; vertical derivative by Fourier operator "
    "on the grid with its mean removed, zero-padded by up to 64 cells a side and unpadded after"
)

BLAKELY_1995 = (
    "Blakely, R.J. (1995) Potential Theory in Gravity and Magnetic Applications. "
    "Cambridge University Press"
)


@dataclass(frozen=True)
class GridProduct:
    """One 2-D magnetic grid this campaign writes: what it is, in what unit, and from where."""

    name: str
    title: str
    unit: str
    definition: str
    reference: str
    method: str = FOURIER_METHOD


GRID_PRODUCTS: tuple[GridProduct, ...] = (
    GridProduct(
        "residual_tmi",
        "Residual total magnetic intensity",
        "nT",
        "Total field less IGRF-14 at each reading, base-corrected and tie-line levelled where "
        "those corrections were accepted, gridded by equivalent sources",
        "Dampney (1969) Geophysics 34:39-53; Soler & Uieda (2021) Geophys. J. Int. 227:1768-1783",
        "Harmonica equivalent sources fitted to the block-reduced readings at their own heights "
        "and predicted at one constant elevation",
    ),
    GridProduct(
        "reduced_to_pole",
        "Reduced to the pole",
        "nT",
        "Residual field transformed to a vertical inducing field and vertical magnetisation; "
        "assumes induced magnetisation along the IGRF-14 field (remanence displaces anomalies)",
        "Baranov & Naudy (1964) Geophysics 29:67-79; " + BLAKELY_1995,
    ),
    GridProduct(
        "first_vertical_derivative",
        "First vertical derivative",
        "nT/m",
        "dT/dz of the residual field with z positive downward (Fourier |k| filter): positive "
        "over sources magnetised along the field, the usual exploration convention",
        BLAKELY_1995,
    ),
    GridProduct(
        "second_vertical_derivative",
        "Second vertical derivative",
        "nT/m²",
        "d2T/dz2 of the residual field (Fourier |k|^2 filter): positive over sources "
        "magnetised along the field, the same taken upward or downward, and equal to "
        "-(d2T/dx2 + d2T/dy2) by Laplace's equation",
        BLAKELY_1995,
    ),
    GridProduct(
        "horizontal_gradient",
        "Total horizontal derivative",
        "nT/m",
        "THDR = sqrt((dT/dx)^2 + (dT/dy)^2) of the residual field, central differences",
        "Cordell & Grauch (1985) SEG, The Utility of Regional Gravity and Magnetic Anomaly Maps, "
        "181-197",
        "central differences of the gridded residual field",
    ),
    GridProduct(
        "analytic_signal",
        "Analytic signal amplitude",
        "nT/m",
        "|AS| = sqrt((dT/dx)^2 + (dT/dy)^2 + (dT/dz)^2) of the residual field",
        "Nabighian (1972) Geophysics 37:507-517; Roest, Verhoef & Pilkington (1992) "
        "Geophysics 57:116-125",
        GRADIENT_METHOD,
    ),
    GridProduct(
        "tilt_derivative",
        "Tilt derivative",
        "degrees",
        "TDR = atan2(dT/dz, THDR) of the residual field with z positive downward, -90 to 90 "
        "degrees: positive over sources magnetised along the field, zero near their edges",
        "Miller & Singh (1994) J. Appl. Geophys. 32:213-217",
        GRADIENT_METHOD,
    ),
    GridProduct(
        "horizontal_tilt_angle",
        "Horizontal tilt angle (TDX)",
        "degrees",
        "TDX = atan(THDR/|dT/dz|) of the residual field, 0 to 90 degrees; 90 over source edges",
        "Cooper & Cowan (2006) Computers & Geosciences 32:1585-1591",
        GRADIENT_METHOD,
    ),
    GridProduct(
        "theta_map",
        "Theta map",
        "dimensionless",
        "cos(theta) = THDR/|AS| of the residual field, 0 to 1; 1 over source edges, where the "
        "vertical derivative changes sign",
        "Wijns, Perez & Kowalczyk (2005) Geophysics 70(4):L39-L43",
        GRADIENT_METHOD,
    ),
    GridProduct(
        "pseudo_gravity",
        "Relative pseudo-gravity",
        "nT·m",
        "Inverse Fourier transform of RTP(k)/|k|: the reduced-to-pole field integrated once "
        "vertically (Poisson's relation), zero wavenumber set to zero. Proportional to the "
        "gravity of sources whose density follows their magnetisation; no density/magnetisation "
        "ratio is assumed, so not mGal. Zero-mean within each grid, so levels are not "
        "comparable between grids",
        "Baranov (1957) Geophysics 22:359-383; " + BLAKELY_1995,
    ),
)
_PRODUCTS_BY_NAME = {product.name: product for product in GRID_PRODUCTS}


def grid_product(name: str) -> GridProduct:
    """The registered description of grid ``name``, including any ``upward_<h>m`` continuation."""

    product = _PRODUCTS_BY_NAME.get(name)
    if product is not None:
        return product
    if name.startswith("upward_") and name.endswith("m"):
        height = name.removeprefix("upward_").removesuffix("m")
        if height.isdigit():
            return GridProduct(
                name,
                f"Upward continuation {height} m",
                "nT",
                f"Residual field continued {height} m upward (Fourier exp(-|k|h) filter)",
                BLAKELY_1995,
            )
    raise KeyError(f"no registered magnetic grid product named {name!r}")


def derivative_product_names(upward_heights_m=(), *, reduced_to_pole: bool) -> list[str]:
    """The grids :func:`derivative_products` returns, in display order."""

    names = [
        product.name
        for product in GRID_PRODUCTS
        if reduced_to_pole or product.name not in {"reduced_to_pole", "pseudo_gravity"}
    ]
    return [*names, *(f"upward_{int(height)}m" for height in upward_heights_m)]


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

    The vertical derivatives and the tilt follow the exploration convention: z positive
    downward, so they are positive over a source magnetised along the field. Harmonica's
    derivative is upward, and its sign is reversed here once for all of them.

    The edge detectors share one set of derivatives. The tilt derivative (Miller & Singh 1994)
    is zero over source edges; the horizontal tilt angle TDX (Cooper & Cowan 2006) and the
    theta map (Wijns et al. 2005) peak there instead, at 90 degrees and 1, and differ only in
    how they compress the range in between.

    ``reduced_to_pole`` and ``pseudo_gravity`` are computed only when both angles are supplied;
    the caller decides whether the inducing field is steep enough for the operator to be
    stable. The pseudo-gravity integrates the reduced field (:func:`_vertical_integral`).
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

    def unpad(grid):
        return xrft.unpad(grid, pad_width=pad)

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=FutureWarning, module=r"harmonica|xrft")
        derivative_x = hm.derivative_easting(padded)
        derivative_y = hm.derivative_northing(padded)
        derivative_z = -hm.derivative_upward(padded)
        horizontal = np.sqrt(derivative_x**2 + derivative_y**2)
        amplitude = np.sqrt(horizontal**2 + derivative_z**2)
        products = {"residual_tmi": data}
        reduced = None
        if inclination_deg is not None and declination_deg is not None:
            reduced = hm.reduction_to_pole(
                padded, inclination=inclination_deg, declination=declination_deg
            )
            products["reduced_to_pole"] = unpad(reduced) + mean
        products.update(
            {
                "first_vertical_derivative": unpad(derivative_z),
                "second_vertical_derivative": unpad(hm.derivative_upward(padded, order=2)),
                "horizontal_gradient": unpad(horizontal),
                "analytic_signal": unpad(amplitude),
                # Harmonica's tilt_angle with the downward derivative, without recomputing the
                # three derivatives it shares with the products around it.
                "tilt_derivative": np.degrees(unpad(np.arctan2(derivative_z, horizontal))),
                "horizontal_tilt_angle": np.degrees(
                    unpad(np.arctan2(horizontal, np.abs(derivative_z)))
                ),
                # A flat field has no gradient, and there the ratio is undefined, not zero.
                "theta_map": unpad((horizontal / amplitude).where(amplitude > 0)),
            }
        )
        if reduced is not None:
            products["pseudo_gravity"] = unpad(_vertical_integral(reduced))
        for height in upward_heights_m:
            products[f"upward_{int(height)}m"] = (
                unpad(hm.upward_continuation(padded, height)) + mean
            )
    return products


def _vertical_integral(grid):
    """``grid`` integrated once in the vertical: the inverse transform of ``F(grid) / |k|``.

    Harmonica 0.7 has no vertical integral, and its upward-derivative filter taken to order -1
    divides by zero at the zero wavenumber, which turns the whole grid into NaN. Here that
    term is set to zero, as harmonica does for its reduction to the pole: the input has had
    its mean removed, so the term carries no signal, and an integral's constant is undefined
    anyway. The 1/|k| weight still favours the longest wavelengths the padded grid holds, so
    the result is a relative surface within one grid, not a level to compare between grids.

    The filter is real and radially symmetric, so a plain FFT of the values gives the same
    result as harmonica's phase-tracking transform.
    """

    import numpy as np

    values = np.asarray(grid.values, dtype=float)
    northing, easting = (np.asarray(grid.coords[dim].values, dtype=float) for dim in grid.dims)
    k_northing = 2 * np.pi * np.fft.fftfreq(len(northing), d=abs(northing[1] - northing[0]))
    k_easting = 2 * np.pi * np.fft.fftfreq(len(easting), d=abs(easting[1] - easting[0]))
    wavenumber = np.hypot(k_northing[:, None], k_easting[None, :])
    inverse = np.zeros_like(wavenumber)
    inverse[wavenumber > 0] = 1.0 / wavenumber[wavenumber > 0]
    integral = np.fft.ifft2(np.fft.fft2(values) * inverse).real
    return grid.copy(data=integral)


def merged_derivative_products(merged: dict, airborne, ground, settings: CampaignSettings):
    """The derivative suite of a merged field (:func:`build_merged_field`), on its own cells.

    The merged field is predicted only inside its outline, and a Fourier operator cannot cross
    a blank cell. The blank cells are filled with the nearest predicted value for the transform
    and blanked again after. Nearest values continue the field level across the outline
    instead of stepping down to a constant, so the derivatives near the edge carry much less
    of an artificial rim than a mean fill would leave; within a few cells of the outline they
    are still influenced by the fill.

    The reduction to the pole takes one inducing direction from the readings of both surveys,
    under the same steepness rule the block grids follow. Returns ``(grids, metrics)`` with
    south-row-first grids like the merged field.
    """

    import pandas as pd
    import xarray as xr
    from scipy import ndimage

    from mining_pipeline.core.magnetics.anomalies import grid_axes

    field = np.asarray(merged["field"], dtype=float)
    finite = np.isfinite(field)
    if not finite.any():
        raise MagneticCampaignError("the merged field has no predicted cell to differentiate")
    readings = [
        frame[["igrf_inclination_deg", "igrf_declination_deg", "geometry"]]
        for _source, frame in _surveys(airborne, ground)
    ]
    combined = pd.concat(readings, ignore_index=True) if len(readings) > 1 else readings[0]
    inclination = float(np.nanmedian(combined["igrf_inclination_deg"].to_numpy(float)))
    direction = (
        grid_declination(combined, settings.target_epsg)
        if abs(inclination) >= float(settings.reduced_to_pole_min_inclination_deg)
        else None
    )
    nearest = ndimage.distance_transform_edt(~finite, return_distances=False, return_indices=True)
    eastings, northings = grid_axes(field.shape, merged["transform"])
    products = derivative_products(
        xr.DataArray(
            field[tuple(nearest)],
            coords={"northing": northings, "easting": eastings},
            dims=("northing", "easting"),
        ),
        upward_heights_m=settings.upward_continuations_m,
        inclination_deg=inclination if direction is not None else None,
        declination_deg=direction["declination"] if direction is not None else None,
    )
    grids = {
        name: np.where(finite, np.asarray(values, dtype=float), np.nan)
        for name, values in products.items()
    }
    metrics: dict[str, float | int | str] = {
        "merged_rtp_computed": int(direction is not None),
        "merged_rtp_inclination_deg": inclination,
        "merged_rtp_field_basis": json.dumps(
            direction["field_metadata"] if direction is not None else None, sort_keys=True
        ),
        "merged_transform_fill": "blank cells filled with the nearest predicted value for the "
        f"Fourier operators and blanked again; {int((~finite).sum())} cell(s) filled",
    }
    return grids, metrics


def _surveys(airborne, ground):
    """``(source, frame)`` for each of the two surveys that holds readings."""

    return [
        (source, frame)
        for source, frame in (("airborne", airborne), ("ground", ground))
        if frame is not None and len(frame)
    ]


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
    terrain_of=None,
    clearance_m: float | None = None,
):
    """The derivative suite of every survey block, predicted on the block's own surface.

    With ``terrain_of`` (the campaign terrain sampler, in the readings' vertical frame) a block
    is predicted on the terrain-draped surface :func:`prediction_surface` builds, at the
    block's median terrain clearance (``agl_m``), or at ``clearance_m`` when given (the sensor
    height of a walked block). Without it every block is predicted at one constant elevation
    above the highest reading. Each block reaches its coverage polygon, whose buffer is the
    block's blanking distance.

    Returns ``(grids, transform, cv_rows, metrics, surface)``: ``surface`` is the elevation each
    gridded cell was predicted at, south row first like the grids.
    """

    import rasterio.features
    import xarray as xr
    from affine import Affine
    from shapely.geometry import mapping

    spacing = settings.grid_spacing_m
    reach = _block_reach(coverage, settings)
    line_spacing = _block_line_spacing(coverage)
    widest = max(reach.values(), default=settings.line_buffer_m)
    xmin, ymin, xmax, ymax = lines.total_bounds
    xmin = math.floor((xmin - widest) / spacing) * spacing
    ymin = math.floor((ymin - widest) / spacing) * spacing
    xmax = math.ceil((xmax + widest) / spacing) * spacing
    ymax = math.ceil((ymax + widest) / spacing) * spacing
    eastings = np.arange(xmin + spacing / 2, xmax, spacing)
    northings = np.arange(ymin + spacing / 2, ymax, spacing)
    if not eastings.size or not northings.size:
        raise MagneticCampaignError("survey extent is too small for the configured grid")
    # Reduction to the pole is a standard sheet wherever the field is steep enough for the
    # operator to be stable; whether the induced assumption holds is recorded, not enforced,
    # and the sheet carries the caveat.
    inclination_median = float(np.nanmedian(observations["igrf_inclination_deg"].to_numpy(float)))
    rtp_computed = abs(inclination_median) >= float(settings.reduced_to_pole_min_inclination_deg)
    names = derivative_product_names(settings.upward_continuations_m, reduced_to_pole=rtp_computed)
    grids = {name: np.full((len(northings), len(eastings)), np.nan, dtype=float) for name in names}
    surface = np.full((len(northings), len(eastings)), np.nan, dtype=float)
    prediction_height = _prediction_height(observations)
    clearances: dict[str, float] = {}
    raised_nodes = 0
    cv_rows: list[dict[str, float | str | int]] = []
    parameter_selection = []
    field_basis = []
    skipped_blocks: list[str] = []
    gridded_blocks = 0
    value_column = "levelled_nt" if "levelled_nt" in observations else "tmi_anomaly_nt"
    # Only the columns gridding reads are taken per block. A whole-licence survey holds millions
    # of readings with dozens of columns, and a full copy of its largest block (3.1 million rows
    # at Nergui Undur) ran a microlevelling regrid out of memory.
    columns = [
        name
        for name in (
            "block_id",
            "line_id",
            "easting_m",
            "northing_m",
            "gps_altitude_m",
            READING_ELEVATION,
            "agl_m",
            "igrf_declination_deg",
            "igrf_inclination_deg",
            value_column,
            getattr(observations, "active_geometry_name", None) or "geometry",
        )
        if name in observations
    ]
    for block_id, block_lines in lines.groupby("block_id"):
        block = observations.loc[observations["block_id"].eq(block_id), columns]
        reduced = _block_reduce(block, value_column, spacing)
        if len(reduced) < MIN_REDUCED_READINGS_FOR_GRID:
            # A survey is not one tidy rectangle. Separate areas, an aborted flight, a strip flown
            # to tie two blocks together - any of these leaves a block too thin to grid, and
            # failing the campaign over one of them discards every block that was fine. The block
            # is recorded as ungridded, which is a different statement from "gridded and empty".
            skipped_blocks.append(str(block_id))
            continue
        depth_scale = source_depth_scale(
            {"": block_lines}, line_spacing.get(str(block_id)), settings
        )
        parameters, diagnostics, validation = select_equivalent_source_parameters(
            block, value_column, settings, line_spacing.get(str(block_id)), depth_scale
        )
        parameter_selection.append({"block_id": str(block_id), **diagnostics})
        cv_rows.extend(validation)
        bounds = block_lines.total_bounds
        block_reach = reach.get(str(block_id), settings.line_buffer_m)
        x_index = np.flatnonzero(
            (eastings >= bounds[0] - block_reach) & (eastings <= bounds[2] + block_reach)
        )
        y_index = np.flatnonzero(
            (northings >= bounds[1] - block_reach) & (northings <= bounds[3] + block_reach)
        )
        block_x, block_y = eastings[x_index], northings[y_index]
        xx, yy = np.meshgrid(block_x, block_y)
        gridder = _fit_sources(reduced, settings, depth_scale=depth_scale, **parameters)
        clearance = _block_clearance(block, clearance_m) if terrain_of is not None else None
        if clearance is None:
            elevation = np.full_like(xx, prediction_height)
        else:
            clearances[str(block_id)] = clearance
            elevation, raised = prediction_surface(
                xx,
                yy,
                terrain_of=terrain_of,
                clearance_m=clearance,
                readings=reduced,
                source_depth_m=source_depths(reduced, parameters["depth"], depth_scale),
            )
            raised_nodes += raised
        predicted = gridder.predict((xx, yy, elevation))
        data = xr.DataArray(
            predicted,
            coords={"northing": block_y, "easting": block_x},
            dims=("northing", "easting"),
        )
        field = grid_declination(block, settings.target_epsg) if rtp_computed else None
        if field is not None:
            field_basis.append({"block_id": str(block_id), **field["field_metadata"]})
        products = derivative_products(
            data,
            upward_heights_m=settings.upward_continuations_m,
            inclination_deg=(
                float(block["igrf_inclination_deg"].median()) if rtp_computed else None
            ),
            declination_deg=field["declination"] if field is not None else None,
        )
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
        target = surface[selection]
        target[mask] = elevation[mask]
        surface[selection] = target
        gridded_blocks += 1
    if not gridded_blocks:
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
    draped = bool(clearances)
    metrics["prediction_surface"] = "terrain-draped" if draped else "constant elevation"
    metrics["prediction_height_m"] = float("nan") if draped else prediction_height
    metrics["prediction_clearance_m"] = json.dumps(clearances, sort_keys=True)
    metrics["prediction_surface_raised_nodes"] = int(raised_nodes)
    metrics["prediction_surface_caveat"] = (
        DRAPED_SURFACE_CAVEAT if draped else PREDICTION_SURFACE_CAVEAT
    )
    metrics["grid_blanking_distance_m"] = json.dumps(reach, sort_keys=True)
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
    return grids, transform, cv_rows, metrics, surface


def prediction_surface(xx, yy, *, terrain_of, clearance_m: float, readings, source_depth_m):
    """Elevations to predict an equivalent-source grid at: smoothed terrain plus a clearance.

    The terrain is sampled at every node and smoothed with a Gaussian of the terrain model's own
    cell size, because a nearest-cell sample of a 30 m DEM on a 10 m grid is a staircase whose
    steps would print into every derivative. Where the surface would come within half the
    source depth of the equivalent sources under the nearest reading (a reading flown far above
    the median clearance, over a valley), it is raised to that level: below it the prediction
    approaches a source and stops being a smooth continuation. ``source_depth_m`` is one depth
    or one per reading (:func:`source_depths`). Returns ``(elevation, raised)``, ``raised``
    counting the nodes lifted.
    """

    from scipy import ndimage
    from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

    terrain = np.asarray(terrain_of(xx, yy), dtype=float)
    finite = np.isfinite(terrain)
    if not finite.any():
        raise MagneticCampaignError("the terrain model covers no node of the grid")
    spacing = float(abs(xx[0, 1] - xx[0, 0])) if xx.shape[1] > 1 else 1.0
    sigma = float(getattr(terrain_of, "resolution_m", spacing) or spacing) / spacing
    weights = ndimage.gaussian_filter(finite.astype(float), sigma, mode="nearest")
    smoothed = ndimage.gaussian_filter(np.where(finite, terrain, 0.0), sigma, mode="nearest")
    terrain = np.where(weights > 0, smoothed / np.maximum(weights, 1e-12), np.nan)
    elevation = terrain + float(clearance_m)
    tree = cKDTree(np.column_stack((readings["easting_m"], readings["northing_m"])))
    _distance, nearest = tree.query(np.column_stack((xx.ravel(), yy.ravel())))
    depths = np.broadcast_to(np.asarray(source_depth_m, dtype=float), (len(readings),))
    floor = (readings["altitude_m"].to_numpy(float)[nearest] - 0.5 * depths[nearest]).reshape(
        xx.shape
    )
    raised = np.isfinite(elevation) & (elevation < floor)
    elevation = np.where(raised | ~np.isfinite(elevation), floor, elevation)
    return elevation, int(raised.sum())


def _block_clearance(block, clearance_m: float | None) -> float | None:
    """A block's prediction clearance: ``clearance_m``, or its readings' median terrain clearance."""

    if clearance_m is not None:
        return float(clearance_m)
    if "agl_m" not in block:
        return None
    agl = block["agl_m"].to_numpy(float)
    agl = agl[np.isfinite(agl)]
    return float(np.median(agl)) if agl.size else None


def _block_line_spacing(coverage) -> dict[str, float]:
    """Each block's measured production-line spacing, where the coverage layer records one."""

    if coverage is None or "line_spacing_m" not in coverage:
        return {}
    return {
        str(block_id): float(value)
        for block_id, value in zip(coverage["block_id"], coverage["line_spacing_m"], strict=True)
        if np.isfinite(float(value))
    }


def _block_reach(coverage, settings: CampaignSettings) -> dict[str, float]:
    """How far each block's grid extends from its lines: the block's coverage buffer."""

    if coverage is None or "buffer_m" not in coverage:
        return {}
    return {
        str(block_id): float(buffer_m)
        for block_id, buffer_m in zip(coverage["block_id"], coverage["buffer_m"], strict=True)
        if np.isfinite(float(buffer_m))
    }


def build_merged_field(
    airborne,
    ground,
    mask_geometry,
    settings: CampaignSettings,
    *,
    nominal_spacing_m: float | None = None,
    source_depth_m: float | None = None,
    terrain_of=None,
    spacing_lines: dict | None = None,
):
    """One continuous residual field from both systems, gap-free over ``mask_geometry``.

    The two surveys observe at different heights: the UAV around 23 m above ground, the walking
    magnetometer at about 1 m. Mosaicking their separate grids would put a false step along the
    seam, because the closer sensor sees short wavelengths the aircraft cannot. Instead every
    reading from both systems is block-reduced and fed, at its own true elevation, into a single
    equivalent-source model, which is then predicted onto one surface. The differing heights are
    handled by the forward model rather than by a levelling fudge, so the result is seamless by
    construction and fills the space between lines by interpolation.

    With ``terrain_of`` that surface is the terrain draped at the airborne readings' median
    clearance (the ground sensor height when only the walking survey is present), as
    :func:`prediction_surface` builds it; without it, one constant height above every reading.

    ``spacing_lines`` maps ``"airborne"`` and ``"ground"`` to each survey's lines with their own
    spacings; each reading's source then sits at its own line spacing (:func:`source_depth_scale`)
    rather than at the one nominal depth.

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
    for source, frame in _surveys(airborne, ground):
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
    clearance = None
    if terrain_of is not None:
        clearance = (
            _block_clearance(airborne, None)
            if airborne is not None and len(airborne)
            else float(settings.ground_sensor_height_m)
        )
    depth = source_depth_m or equivalent_source_depth(settings, nominal_spacing_m)
    depth_scale = (
        source_depth_scale(spacing_lines, nominal_spacing_m, settings)
        if spacing_lines and not source_depth_m
        else None
    )
    gridder = _fit_sources(reduced, settings, depth=depth, depth_scale=depth_scale)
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
    elevation = np.full(xx.shape, float(prediction_height))
    raised = 0
    if clearance is not None:
        elevation, raised = prediction_surface(
            xx,
            yy,
            terrain_of=terrain_of,
            clearance_m=clearance,
            readings=reduced,
            source_depth_m=source_depths(reduced, depth, depth_scale),
        )
    if mask.any():
        field[mask] = np.asarray(
            gridder.predict((xx[mask], yy[mask], elevation[mask])),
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
        "merged_prediction_surface": "constant elevation"
        if clearance is None
        else "terrain-draped",
        "merged_prediction_height_m": prediction_height if clearance is None else float("nan"),
        "merged_prediction_clearance_m": float("nan") if clearance is None else clearance,
        "merged_prediction_surface_raised_nodes": int(raised),
        "merged_prediction_surface_caveat": (
            PREDICTION_SURFACE_CAVEAT if clearance is None else DRAPED_SURFACE_CAVEAT
        ),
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
        "surface": np.where(mask, elevation, np.nan),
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


def overlap_pairs(first, second, *, radius_m: float, height_tolerance_m: float | None = None):
    """Each reading of ``second`` paired with the nearest reading of ``first`` within ``radius_m``.

    Each survey's value is its levelled field where it has one. Returns one row per pair:
    the readings' positions in their own frames (``first_index``, ``second_index``), their
    horizontal ``distance_m``, ``height_separation_m`` (``second`` less ``first``; NaN where a
    height is unknown), the pair's midpoint and both values. With ``height_tolerance_m``, pairs
    further apart in height than that, or of unknown height, are left out.
    """

    import pandas as pd
    from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

    columns = [
        "first_index",
        "second_index",
        "distance_m",
        "height_separation_m",
        "easting_m",
        "northing_m",
        "first_nt",
        "second_nt",
    ]
    if first is None or second is None or not len(first) or not len(second):
        return pd.DataFrame(columns=columns)
    tree = cKDTree(np.column_stack((first["easting_m"], first["northing_m"])))
    distance, index = tree.query(
        np.column_stack((second["easting_m"], second["northing_m"])),
        distance_upper_bound=radius_m,
    )
    close = np.isfinite(distance) & (distance <= radius_m)
    first_index, second_index = index[close], np.flatnonzero(close)
    pairs = pd.DataFrame(
        {
            "first_index": first_index,
            "second_index": second_index,
            "distance_m": distance[close],
            "height_separation_m": _reading_heights(second)[second_index]
            - _reading_heights(first)[first_index],
            "easting_m": 0.5
            * (
                first["easting_m"].to_numpy(float)[first_index]
                + second["easting_m"].to_numpy(float)[second_index]
            ),
            "northing_m": 0.5
            * (
                first["northing_m"].to_numpy(float)[first_index]
                + second["northing_m"].to_numpy(float)[second_index]
            ),
            "first_nt": _survey_values(first)[first_index],
            "second_nt": _survey_values(second)[second_index],
        },
        columns=columns,
    )
    if height_tolerance_m is not None:
        pairs = pairs.loc[pairs["height_separation_m"].abs().le(height_tolerance_m)]
    return pairs.reset_index(drop=True)


def _survey_values(frame) -> np.ndarray:
    column = "levelled_nt" if "levelled_nt" in frame else "tmi_anomaly_nt"
    return frame[column].to_numpy(float)


def _reading_heights(frame) -> np.ndarray:
    for column in (READING_ELEVATION, "gps_altitude_m"):
        if column in frame:
            return frame[column].to_numpy(float)
    return np.full(len(frame), np.nan)


def overlap_agreement(airborne, ground, *, radius_m: float = 25.0, min_pairs: int = 20):
    """Compare two surveys where they sample the same ground, as offset and as gain.

    Returns ``None`` when the two never meet often enough to say anything - the same bar the
    median check has always used, so a campaign that reported no overlap still reports none.
    """

    pairs = overlap_pairs(airborne, ground, radius_m=radius_m)
    if len(pairs) < min_pairs:
        return None
    return pair_agreement(pairs["first_nt"], pairs["second_nt"], min_pairs=min_pairs)


def pair_agreement(first, second, *, min_pairs: int = 20):
    """:class:`OverlapAgreement` of paired values of two surveys; ``None`` below ``min_pairs``."""

    air = np.asarray(first, dtype=float)
    gnd = np.asarray(second, dtype=float)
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
    elevation = READING_ELEVATION if READING_ELEVATION in frame else "gps_altitude_m"
    return (
        frame.groupby(["bin_x", "bin_y"], as_index=False)
        .agg(
            easting_m=("easting_m", "median"),
            northing_m=("northing_m", "median"),
            altitude_m=(elevation, "median"),
            field_nt=(value_column, "median"),
        )
        .dropna()
    )


def _gridder(
    count: int,
    settings: CampaignSettings,
    *,
    depth: float | None = None,
    damping: float = 1.0,
    points=None,
):
    """An equivalent-source gridder.

    ``depth`` is where the source layer sits below the observations. Sources shallower than the
    across-line spacing ring between lines and stripe the map along them, so a merged product
    covering wider gaps sets it from the line spacing rather than the grid cell. ``points``
    places the sources explicitly instead (:func:`_fit_sources`), and ``depth`` is then unused.
    """

    import harmonica as hm

    common = {
        "depth": float(depth) if depth else max(settings.grid_spacing_m * 2.0, 20.0),
        "damping": damping,
        "block_size": settings.grid_spacing_m,
        "parallel": False,
        "points": points,
    }
    if count > 2_500:
        return hm.EquivalentSourcesGB(
            **common,
            window_size=max(settings.grid_spacing_m * 20.0, 200.0),
            random_state=0,
        )
    return hm.EquivalentSources(**common)


def _fit_sources(
    reduced, settings: CampaignSettings, *, depth: float, damping: float = 1.0, depth_scale=None
):
    """An equivalent-source model fitted to block-reduced readings.

    Without ``depth_scale`` every source sits ``depth`` below its reading. With it (a
    :func:`source_depth_scale`), each sits ``depth`` times the scale at its reading: the block's
    depth follows its representative line spacing, and the scale carries it to each reading's own
    line spacing, so the sources under a closely spaced infill are shallower than those under
    the widely spaced lines beside it. The readings are already reduced to one per grid cell,
    which is where the gridder would otherwise place its sources.
    """

    x = reduced["easting_m"].to_numpy(float)
    y = reduced["northing_m"].to_numpy(float)
    z = reduced["altitude_m"].to_numpy(float)
    points = None
    if depth_scale is not None:
        points = (x, y, z - source_depths(reduced, depth, depth_scale))
    gridder = _gridder(len(reduced), settings, depth=depth, damping=damping, points=points)
    gridder.fit((x, y, z), reduced["field_nt"].to_numpy(float))
    return gridder


def source_depths(reduced, depth: float, depth_scale=None) -> np.ndarray:
    """How far below each block-reduced reading its equivalent source sits (:func:`_fit_sources`)."""

    if depth_scale is None:
        return np.full(len(reduced), float(depth))
    return float(depth) * depth_scale(reduced)


def source_depth_scale(
    lines_by_survey: dict, representative_m: float | None, settings: CampaignSettings
):
    """Each reading's equivalent-source depth relative to its block's, from its own line spacing.

    ``lines_by_survey`` maps a survey label (the reduced readings' ``source`` column, or ``""``
    for a block's own readings) to its lines with their own spacings (``line_spacing_m``, from
    ``survey_lines.line_spacings``). A reading takes the spacing of the production line nearest
    to it; its scale is that spacing over ``representative_m``, each first raised to the
    shallowest depth :func:`equivalent_source_depth` allows. A block whose lines all share one
    spacing keeps a scale of about one. Returns ``None`` when there is nothing to scale by.
    """

    from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]
    from shapely import get_coordinates

    if representative_m is None or not np.isfinite(float(representative_m)):
        return None
    reference = equivalent_source_depth(settings, representative_m)
    floor = equivalent_source_depth(settings)
    trees: dict[str, tuple] = {}
    for survey, lines in lines_by_survey.items():
        if lines is None or not len(lines) or "line_spacing_m" not in lines:
            continue
        own = lines["line_spacing_m"].to_numpy(float)
        keep = np.isfinite(own)
        if "line_role" in lines:
            keep &= lines["line_role"].ne("tie").to_numpy()
        if not keep.any():
            continue
        vertices, values = [], []
        for geometry, spacing in zip(lines.geometry[keep], own[keep], strict=True):
            coordinates = get_coordinates(geometry)
            vertices.append(coordinates)
            values.append(np.full(len(coordinates), max(floor, float(spacing)) / reference))
        trees[str(survey)] = (cKDTree(np.vstack(vertices)), np.concatenate(values))
    if not trees:
        return None

    def scale(reduced) -> np.ndarray:
        result = np.ones(len(reduced))
        labels = (
            reduced["source"].astype(str).to_numpy()
            if "source" in reduced
            else np.full(len(reduced), "", dtype=object)
        )
        positions = np.column_stack(
            (reduced["easting_m"].to_numpy(float), reduced["northing_m"].to_numpy(float))
        )
        for survey in np.unique(labels):
            entry = trees.get(str(survey)) or trees.get("")
            if entry is None:
                continue
            tree, values = entry
            rows = labels == survey
            _distance, nearest = tree.query(positions[rows])
            result[rows] = values[nearest]
        return result

    return scale


def _leave_one_line_out(
    block,
    value_column: str,
    settings: CampaignSettings,
    *,
    line_ids=None,
    depth=None,
    damping=1.0,
    depth_scale=None,
    also=None,
):
    """One row per withheld line: the error of predicting its readings from the others.

    ``also(gridder, line_id)``, where given, returns more of the line's row from the sources
    fitted without it (``continuation.py`` reads them at a height above the line).
    """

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
        gridder = _fit_sources(
            train,
            settings,
            depth=depth or equivalent_source_depth(settings),
            damping=damping,
            depth_scale=depth_scale,
        )
        predicted = gridder.predict(
            (
                test["easting_m"].to_numpy(float),
                test["northing_m"].to_numpy(float),
                test["altitude_m"].to_numpy(float),
            )
        )
        measured = test["field_nt"].to_numpy(float)
        residual = predicted - measured
        # What the line differs by from the mean of the others: the error of the one
        # prediction that uses no grid, which the grid's own error is read against.
        from_mean = measured - float(np.mean(train["field_nt"].to_numpy(float)))
        rows.append(
            {
                "line_id": str(line_id),
                "observations": len(test),
                "rmse_nt": float(np.sqrt(np.mean(np.square(residual)))),
                "bias_nt": float(np.mean(residual)),
                "mean_rmse_nt": float(np.sqrt(np.mean(np.square(from_mean)))),
                **(also(gridder, line_id) if also is not None else {}),
            }
        )
    return rows


def equivalent_source_depth(settings: CampaignSettings, line_spacing_m=None) -> float:
    """How far below the readings the equivalent sources sit, before any parameter search.

    At least two grid cells, and at least the measured line spacing: sources shallower than the
    across-line spacing each answer for their own line and ring in the gaps between lines, and
    a grid predicted near the flying height (a draped grid) then shows every flight line as a
    stripe in its derivatives.
    """

    depth = max(settings.grid_spacing_m * 2.0, 20.0)
    if line_spacing_m is not None and np.isfinite(float(line_spacing_m)):
        depth = max(depth, float(line_spacing_m))
    return depth


def select_equivalent_source_parameters(
    block, value_column, settings, line_spacing_m=None, depth_scale=None
):
    """Select on held-out lines; reserve separate lines for reporting predictive error.

    The baseline depth is :func:`equivalent_source_depth` for the block's ``line_spacing_m``;
    the search, when enabled, scales it. ``depth_scale`` (:func:`source_depth_scale`) carries
    every depth tried to each reading's own line spacing.
    """
    baseline = {"depth": equivalent_source_depth(settings, line_spacing_m), "damping": 1.0}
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
                    training,
                    value_column,
                    settings,
                    line_ids=tuning,
                    depth=depth,
                    damping=damping,
                    depth_scale=depth_scale,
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
                    block,
                    value_column,
                    settings,
                    line_ids=assessment,
                    depth_scale=depth_scale,
                    **parameters,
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
        _leave_one_line_out(block, value_column, settings, depth_scale=depth_scale, **baseline),
    )


def _cv_metrics(rows) -> dict[str, float | int]:
    """The leave-one-line-out check over its lines: the grid's error on a withheld line, the
    error of predicting that line by the mean of the others, and the skill between them (one
    less the ratio of their mean squares): 1 for a grid that reproduces a withheld line, 0 or
    less for one that predicts it no better than the survey's mean, whose cells between the
    lines are then interpolation and not measurement."""

    if not rows:
        return {"lolo_lines": 0, "lolo_rmse_nt": float("nan"), "lolo_bias_nt": float("nan")}
    weights = np.array([row["observations"] for row in rows], dtype=float)
    line_rmse = np.array([row["rmse_nt"] for row in rows], dtype=float)
    rmse = float(np.sqrt(np.average(np.square(line_rmse), weights=weights)))
    metrics: dict[str, float | int] = {
        "lolo_lines": len(rows),
        "lolo_rmse_nt": rmse,
        "lolo_mean_line_rmse_nt": float(np.average(line_rmse, weights=weights)),
        "lolo_bias_nt": float(np.average([row["bias_nt"] for row in rows], weights=weights)),
    }
    from_mean = np.array([row.get("mean_rmse_nt", np.nan) for row in rows], dtype=float)
    if np.isfinite(from_mean).all():
        mean_rmse = float(np.sqrt(np.average(np.square(from_mean), weights=weights)))
        metrics["lolo_survey_mean_rmse_nt"] = mean_rmse
        if mean_rmse > 0:
            metrics["lolo_skill"] = float(1.0 - (rmse / mean_rmse) ** 2)
    return metrics


def _prediction_height(observations) -> float:
    column = READING_ELEVATION if READING_ELEVATION in observations else "gps_altitude_m"
    altitude = observations[column].to_numpy(float)
    finite = altitude[np.isfinite(altitude)]
    if not finite.size:
        raise MagneticCampaignError("a common observation elevation needs valid survey altitude")
    return math.ceil(float(np.max(finite)) / 10.0) * 10.0
