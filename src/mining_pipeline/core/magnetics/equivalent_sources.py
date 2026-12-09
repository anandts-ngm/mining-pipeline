"""Equivalent sources: their depth and damping, their fit to block-reduced readings, and how
well the fit predicts the readings it was fitted to and the lines withheld from it.

``interpretation`` grids a block from the fitted sources and ``continuation`` continues the
readings with them; both fit them here.
"""

from __future__ import annotations

import math

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError

#: The column a reading's modelled elevation is taken from when present. A walked reading is
#: placed at the terrain plus the sensor height rather than at its handheld GPS altitude, whose
#: metre-scale noise would put the sensor below ground on one reading and metres up on the next.
READING_ELEVATION = "reading_elevation_m"


def training_fit(gridder, reduced, *, limit: int = 20_000) -> dict[str, float]:
    """How closely the fitted sources reproduce the readings they were fitted to.

    Read beside the leave-one-line-out skill it separates a model that fits its own lines but
    cannot predict the ground between them (high here, low there) from one that cannot even
    fit its lines. At most ``limit`` block-reduced readings, an even subset, are predicted: a
    whole-licence walking block holds 67,000 and its full fit would cost as much as the grid.
    """

    rows = np.unique(np.linspace(0, len(reduced) - 1, min(limit, len(reduced))).astype(int))
    sample = reduced.iloc[rows]
    measured = sample["field_nt"].to_numpy(float)
    predicted = np.asarray(
        gridder.predict(
            (
                sample["easting_m"].to_numpy(float),
                sample["northing_m"].to_numpy(float),
                sample["altitude_m"].to_numpy(float),
            )
        ),
        dtype=float,
    )
    rmse = float(np.sqrt(np.mean(np.square(predicted - measured))))
    spread = float(np.std(measured))
    return {
        "training_rmse_nt": rmse,
        "training_skill": float(1.0 - (rmse / spread) ** 2) if spread > 0 else float("nan"),
        "training_bins_checked": len(sample),
    }


#: Block-reduced readings a block needs before it can be gridded. Below this the equivalent-source
#: fit is constrained by fewer points than it has freedom, and the surface it predicts between the
#: lines is invention rather than interpolation.
MIN_REDUCED_READINGS_FOR_GRID = 30


def _block_reduce(block, value_column: str, spacing: float):
    frame = block.copy()
    frame["bin_x"] = np.floor(frame["easting_m"] / spacing) * spacing
    frame["bin_y"] = np.floor(frame["northing_m"] / spacing) * spacing
    elevation = READING_ELEVATION if READING_ELEVATION in frame else "gps_altitude_m"
    columns = {
        "easting_m": ("easting_m", "median"),
        "northing_m": ("northing_m", "median"),
        "altitude_m": (elevation, "median"),
        "field_nt": (value_column, "median"),
    }
    if "uncertainty_nt" in frame:
        columns["uncertainty_nt"] = ("uncertainty_nt", "median")
    reduced = frame.groupby(["bin_x", "bin_y"], as_index=False).agg(**columns)
    return reduced.dropna(subset=list(columns.keys() - {"uncertainty_nt"}))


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

    The gridder runs on Numba's threads. Each predicted value and each Jacobian entry is summed
    by one thread over the sources in a fixed order, so the result is the same as serially, and
    the derivative suite predicts every node up to ten times
    (``interpretation.derivative_products``).
    """

    import harmonica as hm

    common = {
        "depth": float(depth) if depth else max(settings.grid_spacing_m * 2.0, 20.0),
        "damping": damping,
        "block_size": settings.grid_spacing_m,
        "parallel": True,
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

    Where the reduced readings carry ``uncertainty_nt`` (the median of their readings'), each is
    weighted by its inverse square, the least-squares weight of an independent error, scaled to
    a mean of one so that ``damping`` keeps the meaning it has unweighted. A walking reading
    outside every base record carries the base field's diurnal spread (10.8 nT at Nudengiin
    Khar) against about 2 nT for one the base corrected, and pulls the fit 30 times less.
    """

    x = reduced["easting_m"].to_numpy(float)
    y = reduced["northing_m"].to_numpy(float)
    z = reduced["altitude_m"].to_numpy(float)
    points = None
    if depth_scale is not None:
        points = (x, y, z - source_depths(reduced, depth, depth_scale))
    gridder = _gridder(len(reduced), settings, depth=depth, damping=damping, points=points)
    gridder.fit((x, y, z), reduced["field_nt"].to_numpy(float), weights=_fit_weights(reduced))
    return gridder


def _fit_weights(reduced) -> np.ndarray | None:
    """Inverse-square uncertainty weights with a mean of one, or ``None`` without uncertainty."""

    if "uncertainty_nt" not in reduced:
        return None
    sigma = reduced["uncertainty_nt"].to_numpy(float)
    usable = np.isfinite(sigma) & (sigma > 0)
    if not usable.any():
        return None
    sigma = np.where(usable, sigma, np.median(sigma[usable]))
    weights = 1.0 / np.square(sigma)
    return weights / float(np.mean(weights))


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
    samples: list | None = None,
):
    """One row per withheld line: the error of predicting its readings from the others.

    ``also(gridder, line_id)``, where given, returns more of the line's row from the sources
    fitted without it (``continuation.py`` reads them at a height above the line). ``samples``,
    where given, receives per withheld line a ``3 x n`` array of its reduced readings' distances
    to the nearest reading kept, their errors and their differences from the kept readings'
    mean, which ``interpretation.grid_support`` turns into an error by distance.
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
        if samples is not None:
            from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

            nearest = cKDTree(np.column_stack((train["easting_m"], train["northing_m"]))).query(
                np.column_stack((test["easting_m"], test["northing_m"]))
            )[0]
            samples.append(np.vstack((nearest, residual, from_mean)))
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
    block, value_column, settings, line_spacing_m=None, depth_scale=None, samples=None
):
    """The source depth and damping a block is gridded with, and the check of its grid.

    The baseline depth is :func:`equivalent_source_depth` for the block's ``line_spacing_m``
    with a damping of one. With ``equivalent_source_parameter_search`` the depth is scaled by
    each of ``equivalent_source_depth_factors`` and paired with each of
    ``equivalent_source_dampings``, and the pair that predicts withheld tuning lines best is
    taken. The check reported (``validation``, the leave-one-line-out rows) is always made on
    other lines than the tuning lines, so the selection cannot flatter it. ``samples`` collects
    that check's readings for ``interpretation.grid_support``.

    A tuning trial fits a window, not the block: the tuning line's reduced readings near its
    middle and the ``equivalent_source_tuning_observation_limit`` reduced readings of the other
    lines nearest that middle. Fitting a whole walking block once per candidate and tuning line
    would cost as much as gridding it dozens of times (Nudengiin Khar's block holds 67,000
    reduced readings). There a window of 1,500 reaches 640 m from its middle (the median
    ``tuning_window_radius_m``), six or seven of its 95 m lines either side and further than the
    deepest source tried (381 m), so the trial still tests interpolation between lines. Only
    the tuning line's readings in the inner half of the window are scored, away from its rim.
    """

    baseline = {"depth": equivalent_source_depth(settings, line_spacing_m), "damping": 1.0}
    lines = sorted(block.line_id.unique())
    if not settings.equivalent_source_parameter_search or len(lines) < 6:
        status = (
            "FIXED_PARAMETERS"
            if not settings.equivalent_source_parameter_search
            else ("INSUFFICIENT_LINES")
        )
        return (
            baseline,
            {"status": status, "selected": baseline},
            _leave_one_line_out(
                block, value_column, settings, depth_scale=depth_scale, samples=samples, **baseline
            ),
        )
    tuning_count = min(6, len(lines) // 2)
    positions = np.linspace(0, len(lines) - 1, 2 * tuning_count + 1)[1::2].round().astype(int)
    tuning = [lines[index] for index in np.unique(positions)]
    remaining = [line for line in lines if line not in set(tuning)]
    cap = int(settings.lolo_max_lines or 0) or len(remaining)
    chosen = np.unique(np.linspace(0, len(remaining) - 1, min(cap, len(remaining))).round())
    assessment = [remaining[int(index)] for index in chosen]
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
    windows = _tuning_windows(
        block[~block.line_id.isin(assessment)],
        value_column,
        settings,
        tuning,
        settings.equivalent_source_tuning_observation_limit,
    )
    trials = []
    for depth, damping in sorted(candidates):
        rows = []
        for train, test, _radius in windows:
            gridder = _fit_sources(
                train, settings, depth=depth, damping=damping, depth_scale=depth_scale
            )
            predicted = gridder.predict(
                (
                    test["easting_m"].to_numpy(float),
                    test["northing_m"].to_numpy(float),
                    test["altitude_m"].to_numpy(float),
                )
            )
            measured = test["field_nt"].to_numpy(float)
            rows.append(
                {
                    "observations": len(test),
                    "rmse_nt": float(np.sqrt(np.mean(np.square(predicted - measured)))),
                    "bias_nt": float(np.mean(predicted - measured)),
                    "mean_rmse_nt": float(
                        np.sqrt(np.mean(np.square(measured - train["field_nt"].mean())))
                    ),
                }
            )
        metrics = _cv_metrics(rows)
        trials.append(
            {
                "depth": depth,
                "damping": damping,
                "tuning_rmse_nt": (
                    float(metrics["lolo_rmse_nt"]) if np.isfinite(metrics["lolo_rmse_nt"]) else None
                ),
                "tuning_skill": metrics.get("lolo_skill"),
            }
        )
    successful = [trial for trial in trials if trial["tuning_rmse_nt"] is not None]
    if not successful:
        return (
            baseline,
            {"status": "INSUFFICIENT_TUNING_OBSERVATIONS", "selected": baseline},
            _leave_one_line_out(
                block, value_column, settings, depth_scale=depth_scale, samples=samples, **baseline
            ),
        )
    best = min(successful, key=lambda trial: trial["tuning_rmse_nt"])
    parameters = {key: best[key] for key in ("depth", "damping")}
    validation = _leave_one_line_out(
        block,
        value_column,
        settings,
        line_ids=assessment,
        depth_scale=depth_scale,
        samples=samples,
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
            "tuning_windows": len(windows),
            "tuning_window_observations": int(sum(len(window[0]) for window in windows)),
            "tuning_window_radius_m": (
                float(np.median([window[2] for window in windows])) if windows else None
            ),
        },
        validation,
    )


def _tuning_windows(block, value_column, settings, tuning_lines, limit: int):
    """``(train, test, radius)``: reduced readings around the middle of each tuning line.

    ``train`` is the ``limit`` reduced readings of the other lines nearest the line's middle
    (all of them in a block that holds fewer), ``radius`` the distance to the furthest of them,
    and ``test`` the line's own reduced readings within half that radius of the middle.
    """

    from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

    windows = []
    for line_id in tuning_lines:
        others = _block_reduce(
            block[block["line_id"] != line_id], value_column, settings.grid_spacing_m
        )
        own = _block_reduce(
            block[block["line_id"] == line_id], value_column, settings.grid_spacing_m
        )
        if len(others) < 20 or own.empty:
            continue
        middle = own[["easting_m", "northing_m"]].median().to_numpy(float)
        tree = cKDTree(others[["easting_m", "northing_m"]].to_numpy(float))
        distances, nearest = tree.query(middle, k=min(int(limit), len(others)))
        nearest = np.atleast_1d(nearest)
        radius = float(np.max(np.atleast_1d(distances)))
        offset = np.hypot(own["easting_m"] - middle[0], own["northing_m"] - middle[1])
        test = own.loc[offset.to_numpy() <= 0.5 * radius]
        if len(test) < 3:
            continue
        windows.append((others.iloc[nearest], test, radius))
    return windows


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
