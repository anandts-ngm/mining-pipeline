"""Equivalent-source gridding and magnetic interpretation products."""

from __future__ import annotations

import math
import warnings

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError


def build_interpretation_grids(
    observations,
    lines,
    coverage,
    settings: CampaignSettings,
    *,
    induced_magnetization_supported: bool,
):
    import harmonica as hm
    import rasterio.features
    import xarray as xr
    import xrft
    from affine import Affine
    from shapely.geometry import mapping

    spacing = settings.grid_spacing_m
    xmin, ymin, xmax, ymax = lines.total_bounds
    xmin = math.floor((xmin - settings.line_buffer_m) / spacing) * spacing
    ymin = math.floor((ymin - settings.line_buffer_m) / spacing) * spacing
    xmax = math.ceil((xmax + settings.line_buffer_m) / spacing) * spacing
    ymax = math.ceil((ymax + settings.line_buffer_m) / spacing) * spacing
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
    if induced_magnetization_supported:
        names.append("reduced_to_pole")
    grids = {name: np.full((len(northings), len(eastings)), np.nan, dtype=float) for name in names}
    prediction_height = _prediction_height(observations)
    cv_rows: list[dict[str, float | str | int]] = []
    for block_id, block_lines in lines.groupby("block_id"):
        block = observations[observations["block_id"].eq(block_id)].copy()
        value_column = "levelled_nt" if "levelled_nt" in block else "tmi_anomaly_nt"
        reduced = _block_reduce(block, value_column, spacing)
        if len(reduced) < 30:
            raise MagneticCampaignError(f"{block_id} has too few readings for gridding")
        cv_rows.extend(_leave_one_line_out(block, value_column, settings))
        bounds = block_lines.total_bounds
        x_index = np.flatnonzero(
            (eastings >= bounds[0] - settings.line_buffer_m)
            & (eastings <= bounds[2] + settings.line_buffer_m)
        )
        y_index = np.flatnonzero(
            (northings >= bounds[1] - settings.line_buffer_m)
            & (northings <= bounds[3] + settings.line_buffer_m)
        )
        block_x, block_y = eastings[x_index], northings[y_index]
        xx, yy = np.meshgrid(block_x, block_y)
        gridder = _gridder(len(reduced), settings)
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
        pad = {
            "northing": max(8, min(64, len(block_y) // 2)),
            "easting": max(8, min(64, len(block_x) // 2)),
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
                    np.sqrt(derivative_x**2 + derivative_y**2 + derivative_z**2),
                    pad_width=pad,
                ),
                "tilt_derivative": np.degrees(xrft.unpad(hm.tilt_angle(padded), pad_width=pad)),
            }
            for height in settings.upward_continuations_m:
                products[f"upward_{int(height)}m"] = (
                    xrft.unpad(hm.upward_continuation(padded, height), pad_width=pad) + mean
                )
            if induced_magnetization_supported:
                products["reduced_to_pole"] = (
                    xrft.unpad(
                        hm.reduction_to_pole(
                            padded,
                            inclination=float(block["igrf_inclination_deg"].median()),
                            declination=float(block["igrf_declination_deg"].median()),
                        ),
                        pad_width=pad,
                    )
                    + mean
                )
        geometry = coverage.loc[coverage["block_id"].eq(block_id), "geometry"].iloc[0]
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
    transform = Affine(spacing, 0, xmin, 0, -spacing, ymax)
    metrics = _cv_metrics(cv_rows)
    metrics["prediction_height_m"] = prediction_height
    metrics["grid_spacing_m"] = spacing
    return grids, transform, cv_rows, metrics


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


def _gridder(count: int, settings: CampaignSettings):
    import harmonica as hm

    common = {
        "depth": max(settings.grid_spacing_m * 2.0, 20.0),
        "damping": 1.0,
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


def _leave_one_line_out(block, value_column: str, settings: CampaignSettings):
    rows: list[dict[str, float | str | int]] = []
    line_ids = sorted(block["line_id"].unique())
    if len(line_ids) < 3:
        return rows
    for line_id in line_ids:
        train = _block_reduce(
            block[block["line_id"] != line_id], value_column, settings.grid_spacing_m
        )
        test = _block_reduce(
            block[block["line_id"] == line_id], value_column, settings.grid_spacing_m
        )
        if len(train) < 20 or test.empty:
            continue
        gridder = _gridder(len(train), settings)
        gridder.fit(
            (train["easting_m"], train["northing_m"], train["altitude_m"]),
            train["field_nt"],
        )
        predicted = gridder.predict((test["easting_m"], test["northing_m"], test["altitude_m"]))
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


def _cv_metrics(rows) -> dict[str, float | int]:
    if not rows:
        return {"lolo_lines": 0, "lolo_rmse_nt": float("nan"), "lolo_bias_nt": float("nan")}
    weights = np.array([row["observations"] for row in rows], dtype=float)
    return {
        "lolo_lines": len(rows),
        "lolo_rmse_nt": float(np.average([row["rmse_nt"] for row in rows], weights=weights)),
        "lolo_bias_nt": float(np.average([row["bias_nt"] for row in rows], weights=weights)),
    }


def _prediction_height(observations) -> float:
    altitude = observations["gps_altitude_m"].to_numpy(float)
    finite = altitude[np.isfinite(altitude)]
    if not finite.size:
        raise MagneticCampaignError("a common observation elevation needs valid survey altitude")
    return math.ceil(float(np.max(finite)) / 10.0) * 10.0
