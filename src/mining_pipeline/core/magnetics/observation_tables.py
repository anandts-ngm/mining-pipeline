"""The tables a magnetic scope writes of its fitted observations: one row per observation with
its residual (``write_residuals``), and the readings behind each observation (``write_members``,
``original_support``), so a block-averaged bin can be traced to the readings it stands for."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.receiver_heights import original_readings
from mining_pipeline.core.magnetics.response_validation import off_node_planes

#: The members of a fitted observation that each scope lists (``write_members``), where the
#: readings carry them.
MEMBER_COLUMNS = (
    "source_id",
    "source_record",
    "source_file",
    "source_line",
    "line_id",
    "block_id",
    "timestamp",
    "gps_altitude_m",
    "terrain_m",
    "levelled_nt",
)


def original_support(frame, prepared, mesh, active, cell, scope_dir: Path, name: str) -> Path:
    """What the fitted observations hide of the readings behind them: the placement rule applied
    to every reading (``receiver_heights.original_readings``, recorded in the scope's
    ``receiver_heights``) and the list of each observation's readings (:func:`write_members`),
    whose path is returned."""

    prepared["receiver_heights"]["original_readings"] = original_readings(
        off_node_planes(
            np.column_stack(
                (frame.geometry.x, frame.geometry.y, frame["gps_altitude_m"].to_numpy(float))
            ),
            mesh,
            cell,
        ),
        frame["terrain_m"].to_numpy(float),
        prepared["source_row_to_observation"],
        mesh,
        active,
        lines=frame["line_id"].to_numpy(),
    )
    return write_members(frame, prepared, scope_dir / f"{name}_Observation_Members_v01.parquet")


def write_residuals(frame, indices, observed, predicted, path: Path, *, prepared=None):
    """One row per fitted observation: its position, observed and predicted field, residual and
    uncertainty.

    A block-averaged bin is many readings, perhaps of several lines, so its row states the bin's
    own facts (its readings and lines, ``readings_in_observation`` and
    ``lines_in_observation``), and the fields of the one reading the row was drawn from (its
    line, time, levelled field, source and position) are named ``representative_*``: they
    describe that reading, not the bin. The bin's members and their weights are listed by
    :func:`write_members`.
    """

    import pandas as pd

    selected = frame.iloc[indices].copy()
    if prepared is not None:
        import geopandas as gpd

        locations = prepared["locations"]
        if "bin_size_m" in prepared:
            membership = np.asarray(prepared["source_row_to_observation"])
            mapped = membership >= 0
            selected = selected.rename(
                columns={
                    column: f"representative_{column}"
                    for column in selected.columns
                    if column != selected.geometry.name
                }
            )
            selected["observation"] = np.arange(len(selected))
            selected["readings_in_observation"] = np.bincount(
                membership[mapped], minlength=len(selected)
            )
            lines = (
                pd.DataFrame(
                    {
                        "observation": membership[mapped],
                        "line": frame["line_id"].to_numpy()[mapped],
                    }
                )
                .groupby("observation")["line"]
                .nunique()
                if "line_id" in frame
                else None
            )
            if lines is not None:
                selected["lines_in_observation"] = lines.reindex(
                    range(len(selected)), fill_value=0
                ).to_numpy()
            selected["representative_easting_m"] = selected.geometry.x
            selected["representative_northing_m"] = selected.geometry.y
        else:
            selected["source_easting_m"] = selected.geometry.x
            selected["source_northing_m"] = selected.geometry.y
            selected["source_gps_altitude_m"] = selected["gps_altitude_m"]
        selected.geometry = gpd.points_from_xy(locations[:, 0], locations[:, 1], crs=frame.crs)
        selected["easting_m"] = locations[:, 0]
        selected["northing_m"] = locations[:, 1]
        selected["gps_altitude_m"] = locations[:, 2]
        selected["terrain_m"] = prepared["topography"][:, 2]
        selected["agl_m"] = locations[:, 2] - prepared["topography"][:, 2]
        selected["uncertainty_nt"] = prepared["uncertainty"]
        # A block-averaged bin's uncertainty is its readings' and its representation error
        # together; both parts are kept so a reader can tell sensor noise from binning.
        for key in (
            "reading_uncertainty",
            "position_uncertainty",
            "representation_uncertainty",
            "continuation_misfit_uncertainty",
            "continuation_lolo_uncertainty",
        ):
            if key in prepared:
                selected[f"{key}_nt"] = prepared[key]
        for key in ("bin_gradient_nt_m", "diurnal_uncorrected_fraction"):
            if key in prepared:
                selected[key] = prepared[key]
        selected["observation_selection"] = prepared["selection"]
        selected["removed_median_nt"] = prepared["removed_median_nt"]
    selected["observed_nt"] = observed
    selected["predicted_nt"] = predicted
    selected["residual_nt"] = observed - predicted
    selected.to_parquet(path, index=False, compression="zstd")
    return path


def write_members(frame, prepared, path: Path) -> Path:
    """The readings behind each fitted observation: one row per reading, its observation, its
    weight in the observation's mean and the reading's own provenance, position and levelled
    field. An observation's observed field is the weighted mean of its members' ``levelled_nt``
    less ``removed_median_nt`` of the residual table, unless the observations were continued
    upward (the record's ``observation_continuation``)."""

    import pandas as pd

    membership = np.asarray(prepared["source_row_to_observation"])
    rows = np.flatnonzero(membership >= 0)
    members = pd.DataFrame(
        {
            "observation": membership[rows],
            "weight": np.asarray(prepared["source_weights"], dtype=float)[rows],
            **{
                column: frame[column].to_numpy()[rows]
                for column in MEMBER_COLUMNS
                if column in frame
            },
            "easting_m": frame.geometry.x.to_numpy(float)[rows],
            "northing_m": frame.geometry.y.to_numpy(float)[rows],
        }
    )
    members.sort_values(["observation"], kind="stable").to_parquet(
        path, index=False, compression="zstd"
    )
    return path
