"""The terrain-aware inversion's readings: values as flown with their errors, and where the
detector was when it took them.

The data are the onboard values as flown, not height-normalised (the kernel models height),
converted to concentration units, with each flight's multiplicative level offset where the
levelling applied one, and weighted by their random error: the random counting variance plus the
scatter consecutive readings show beyond it (``core/radiometrics/noise``). What of the counting
floor that scatter leaves is one error shared by every reading, so it is kept out of the weights
and carried as its own layer. The detector's elevation comes from the receiver's height anchored
to the terrain plus laser range (``detector_elevation``), and each reading is placed where the
spectra it sums were taken (``track_positions``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from mining_pipeline.core.radiometrics import noise, terrain_kernel
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.corrections import UNIT_FACTORS

#: Inverted quantity -> onboard column, its reported sigma, the nuclide whose unit factor and
#: variance floor apply (None for the total count, counted from the spectrum), the levelling
#: report's quantity and its height-factor column.
QUANTITIES = {
    "k_pct": ("k40_bq_kg", "k40_sigma_bq_kg", "k40", "k", "k40_height_factor", "%"),
    "eu_ppm": ("u238_bq_kg", "u238_sigma_bq_kg", "u238", "eu", "u238_height_factor", "ppm"),
    "eth_ppm": ("th232_bq_kg", "th232_sigma_bq_kg", "th232", "eth", "th232_height_factor", "ppm"),
    "tc_cps": ("tc_cps", "tc_sigma_cps", None, "tc", "tc_height_factor", "cps"),
}


@dataclass(frozen=True)
class Readings:
    """The readings of one quantity as flown, in concentration units, with their errors.

    ``sigma`` weights the fit: the random counting sigma and the scatter between consecutive
    readings beyond it (``noise.consecutive_excess``), in quadrature. ``counting`` is the random
    counting sigma alone and ``floor`` the part of the counting floor that scatter leaves shared
    (``noise.shared_floor``).
    """

    frame: pd.DataFrame
    observed: np.ndarray
    sigma: np.ndarray
    counting: np.ndarray
    floor: np.ndarray
    excess: dict = field(default_factory=dict)


def readings(
    records: pd.DataFrame,
    quantity: str,
    settings: RadiometricSettings,
    variance_floors: dict[str, dict[str, float]] | None,
) -> Readings:
    """Accepted line readings of ``quantity`` as flown, with the flight's level where applied.

    The level offsets are on the log scale (a gain), except eU's, which are additive and never
    applied. The random counting sigma is the reported counting sigma less the segment's
    variance floor; the fit's sigma adds the consecutive readings' excess scatter, and only what
    of the floor the excess leaves is returned as the shared floor (``core/radiometrics/noise``).
    """

    column, sigma_column, nuclide, level, _factor, _unit = QUANTITIES[quantity]
    chosen = records[
        records.accepted.astype(bool)
        & records.line_id.notna()
        & np.isfinite(records.x)
        & np.isfinite(records.y)
        & np.isfinite(records[column])
        & np.isfinite(records[sigma_column])
        & (records[sigma_column] > 0)
    ]
    scale = UNIT_FACTORS[settings.unit_factors][nuclide] if nuclide else 1.0
    offset = (
        chosen[f"level_offset_{level}"].to_numpy(dtype=float)
        if f"level_offset_{level}" in chosen
        else np.full(len(chosen), np.nan)
    )
    offset = np.nan_to_num(offset, nan=0.0)
    values = chosen[column].to_numpy(dtype=float) / scale
    reported = chosen[sigma_column].to_numpy(dtype=float) / scale
    floor_variance = (
        chosen.segment.map(
            {
                segment: float(entry.get(column, 0.0))
                for segment, entry in (variance_floors or {}).items()
            }
        )
        .fillna(0.0)
        .to_numpy(dtype=float)
        / scale**2
        if nuclide and "segment" in chosen
        else np.zeros(len(chosen))
    )
    if level == "eu":
        observed = values + offset
        gain = np.ones(len(chosen))
    else:
        gain = np.exp(offset)
        observed = values * gain
    random = np.sqrt(np.maximum(reported**2 - floor_variance, 0.0)) * gain
    floor = np.sqrt(floor_variance) * gain
    usable = random > 0
    kept = chosen[usable]
    measured = noise.consecutive_excess(
        kept.line_id,
        kept.centre_time_ms,
        observed[usable],
        random[usable],
        blocks=kept.block_id,
        x=kept.x,
        y=kept.y,
    )
    return Readings(
        kept,
        observed[usable],
        np.sqrt(random[usable] ** 2 + measured.variance),
        random[usable],
        noise.shared_floor(floor[usable], measured.variance),
        measured.report,
    )


#: GNSS heights further than this from the running median of this many records of their
#: recording are spikes, not flight.
_GNSS_SPIKE_M = 30.0


_GNSS_MEDIAN_RECORDS = 9


@dataclass(frozen=True)
class DetectorHeights:
    """Each record's detector elevation (``records``' index; NaN where none) and how it was
    taken."""

    elevation: pd.Series
    report: dict


def _screened_gnss(records: pd.DataFrame) -> np.ndarray:
    """Orthometric heights with spikes, ``_GNSS_SPIKE_M`` from their recording's running median
    of ``_GNSS_MEDIAN_RECORDS`` records, set missing."""

    heights = records.orthometric_height_m.to_numpy(dtype=float).copy()
    order = np.lexsort((records.centre_time_ms.to_numpy(), records.recording.astype(str)))
    ordered = pd.Series(heights[order])
    median = (
        ordered.groupby(records.recording.astype(str).to_numpy()[order])
        .transform(
            lambda part: part.rolling(_GNSS_MEDIAN_RECORDS, center=True, min_periods=1).median()
        )
        .to_numpy()
    )
    spikes = np.zeros(len(heights), dtype=bool)
    spikes[order] = np.abs(ordered.to_numpy() - median) > _GNSS_SPIKE_M
    heights[spikes] = np.nan
    return heights


def detector_elevation(
    records: pd.DataFrame,
    ground: terrain_kernel.Surface,
    settings: RadiometricSettings,
    readings_index: pd.Index,
) -> DetectorHeights:
    """The detector's elevation at every record, by ``inversion_detector_height``.

    The terrain under a record plus its laser range places the detector in the model's own
    frame, but the laser range jitters by about 1.5 m from reading to reading while the
    readings do not follow it. ``track_mean`` averages it along the track over the footprint
    length, as the footprint clearance averages the laser range
    (``corrections.along_track_mean``); over curved ground that average is biased. ``gnss``
    takes the receiver's orthometric height, spikes screened, which is smooth, and adds its
    difference from the terrain plus laser range averaged along the track over the same length:
    the geoid, the antenna's offset, the receiver's drift and the terrain model's errors longer
    than the footprint come from the terrain plus laser range, the shape within it from the
    receiver. Where the receiver's height is screened out or missing, the track mean stands in.
    Terrain is sampled only inside ``ground``'s frame. The report's spreads are over
    ``readings_index``.
    """

    from mining_pipeline.core.radiometrics.corrections import along_track_mean

    frame = ground.frame
    x = records.x.to_numpy(dtype=float)
    y = records.y.to_numpy(dtype=float)
    inside = (
        np.isfinite(x)
        & np.isfinite(y)
        & (x >= frame.west)
        & (x <= frame.west + frame.columns * frame.cell_m)
        & (y <= frame.north)
        & (y >= frame.north - frame.rows * frame.cell_m)
    )
    terrain = np.full(len(records), np.nan)
    terrain[inside] = ground.sample(x[inside], y[inside])
    laser_top = terrain + records.clearance_m.to_numpy(dtype=float)

    def along(values: np.ndarray) -> np.ndarray:
        return along_track_mean(
            records,
            values,
            settings.clearance_footprint_m,
            min_speed_m_s=settings.speed_window_m_s[0],
        )

    track = along(laser_top)
    chosen = records.index.get_indexer(readings_index)

    def spread(values: np.ndarray) -> dict:
        finite = values[chosen][np.isfinite(values[chosen])]
        return (
            {
                "median_m": float(np.median(finite)),
                "percentiles_5_95_m": [float(v) for v in np.percentile(finite, [5, 95])],
            }
            if finite.size
            else {}
        )

    window = (
        f"averaged along the track over {settings.clearance_footprint_m:g} m among records "
        f"moving at {settings.speed_window_m_s[0]:g} m/s or faster"
    )
    report: dict = {
        "model": settings.inversion_detector_height,
        "track_mean": {
            "basis": f"terrain under each record plus its laser range, {window}",
            "minus_terrain_plus_laser": spread(track - laser_top),
        },
    }
    elevation = track
    if settings.inversion_detector_height == "gnss":
        if "orthometric_height_m" not in records:
            raise ValueError("inversion_detector_height gnss needs the records' GNSS heights")
        gnss = _screened_gnss(records)
        anchored = gnss + along(laser_top - gnss)
        stand_in = ~np.isfinite(anchored)
        elevation = np.where(stand_in, track, anchored)
        report["gnss"] = {
            "basis": "receiver orthometric height, spikes more than "
            f"{_GNSS_SPIKE_M:g} m from the running median of {_GNSS_MEDIAN_RECORDS} records "
            "screened out, plus its difference from the terrain plus laser range "
            f"{window}; the track mean where it has none",
            "screened_spikes": int(
                np.count_nonzero(np.isfinite(records.orthometric_height_m) & ~np.isfinite(gnss))
            ),
            "track_mean_stand_ins": int(np.count_nonzero(stand_in[chosen])),
            "receiver_minus_terrain_plus_laser": spread(gnss - laser_top),
            "minus_terrain_plus_laser": spread(elevation - laser_top),
            "minus_track_mean": spread(elevation - track),
        }
    return DetectorHeights(pd.Series(elevation, index=records.index), report)


def track_positions(
    frame: pd.DataFrame, records: pd.DataFrame, elevation: pd.Series
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Where the spectra each reading of ``frame`` sums were taken: three positions a reading.

    A reading sits at the middle of the one-second spectra it sums (``records.analysis_records``),
    so a reading of three spectra, as every Artsat reading is, was taken at its centre and one
    second either side; other counts are taken as three positions over the same window. The
    positions lie along the reading's heading at its speed. Their elevation is ``elevation``
    (one per record of ``records``, ``detector_elevation``) interpolated in time along the
    reading's recording. Returns x, y and z with one row per reading.
    """

    half_s = (
        (frame.spectra_in_window.to_numpy(dtype=float) - 1) / 2
        if "spectra_in_window" in frame
        else np.ones(len(frame))
    )
    seconds = half_s[:, None] * np.array([-1.0, 0.0, 1.0])[None, :]
    heading = np.radians(frame.heading_deg.to_numpy(dtype=float))
    step = np.nan_to_num(frame.horizontal_speed_m_s.to_numpy(dtype=float))[:, None] * seconds
    x = frame.x.to_numpy(dtype=float)[:, None] + np.nan_to_num(step * np.sin(heading)[:, None])
    y = frame.y.to_numpy(dtype=float)[:, None] + np.nan_to_num(step * np.cos(heading)[:, None])
    times = frame.centre_time_ms.to_numpy(dtype=float)[:, None] + 1000.0 * seconds
    z = np.full(x.shape, np.nan)
    own = elevation.reindex(records.index).to_numpy(dtype=float)
    recordings = frame.recording.astype(str).to_numpy()
    for recording, part in records.groupby(records.recording.astype(str), sort=False):
        mine = recordings == recording
        if not mine.any():
            continue
        position = records.index.get_indexer(part.index)
        known = np.isfinite(own[position])
        source_times = part.centre_time_ms.to_numpy(dtype=float)[known]
        order = np.argsort(source_times)
        if not order.size:
            continue
        z[mine] = np.interp(times[mine], source_times[order], own[position][known][order])
    return x, y, z
