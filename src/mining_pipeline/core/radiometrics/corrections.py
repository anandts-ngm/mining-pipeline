"""Per-record quality control, the corrections ledger, height normalisation and unit conversion.

The corrections follow the IAEA order (IAEA-TECDOC-1363, section 5.5). Each step is recorded once in
the ledger as applied, applied by the instrument, prepared but not applied, not applicable or not
possible, with its basis, so no correction is applied twice and none is silently skipped. Values
are carried with their uncertainty at every step: the onboard counting sigma and the height
normalisation's own uncertainty, kept separately and combined. The calibration's systematic
uncertainty is common to every record and is declared in the ledger, not added per record.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from mining_pipeline.core.radiometrics import height
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.records import STABILISATION_PEAKS

#: Activity per unit concentration. IAEA-TECDOC-1363 Table 2.5 (after IAEA 1989) and the mDOS
#: documentation (NGM-SOP-GEO-MS700-001 NR-017). Current nuclear data give about 315-317, 12.35
#: and 4.066; the sets differ by at most 1.3 %.
UNIT_FACTORS = {
    "iaea_tecdoc_1363": {"k40": 313.0, "u238": 12.35, "th232": 4.06},
    "mdos": {"k40": 316.0, "u238": 12.4, "th232": 4.07},
}
#: Onboard nuclide -> (product column, unit).
PRODUCTS = {"k40": ("k_pct", "%"), "u238": ("eu_ppm", "ppm"), "th232": ("eth_ppm", "ppm")}
#: The onboard U-238 is too noisy for its own height fit (its interval includes zero), so its
#: coefficient is interpolated between K-40 and Th-232 by narrow-beam air attenuation at the
#: lines each nuclide is measured by: (c_U - c_Th) / (c_K - c_Th) with NIST XCOM mass attenuation
#: 0.0525 (1.461 MeV), 0.0476 (1.765 MeV) and 0.0385 cm2/g (2.615 MeV).
U_FROM_K_WEIGHT = (0.0476 - 0.0385) / (0.0525 - 0.0385)
_FITTED = {"k40": "k40_bq_kg", "th232": "th232_bq_kg", "tc": "tc_cps"}


@dataclass(frozen=True)
class ProcessedRecords:
    records: pd.DataFrame
    responses: dict[str, height.HeightResponse]
    ledger: tuple[dict, ...]
    reference_density: float
    summary: dict


def footprint_clearance(
    records: pd.DataFrame, length_m: float, *, min_speed_m_s: float, min_samples: int = 3
) -> np.ndarray:
    """Laser clearance averaged along the track over the detector's footprint.

    The laser measures the ground directly below; the detector sees ground averaged over about
    a hundred metres. A gully or a knoll under the laser changes the nadir range far more than
    what the detector sees, so normalising by the nadir range over-corrects at every small
    feature and fitting against it flattens the response. The mean valid clearance of the
    records within half the footprint length along the track, either side, is the height the
    detector effectively flies at.

    Only records moving at ``min_speed_m_s`` or faster enter the mean, and only they get one. On
    the pad, in a vertical climb or hovering, the track does not advance, so those records all
    sit at one distance along it; they would pull the clearance of the first and last stretch
    flown towards the ground.
    """

    return along_track_mean(
        records,
        records.clearance_m.to_numpy(dtype=float),
        length_m,
        min_speed_m_s=min_speed_m_s,
        min_samples=min_samples,
    )


def along_track_mean(
    records: pd.DataFrame,
    values,
    length_m: float,
    *,
    min_speed_m_s: float,
    min_samples: int = 3,
) -> np.ndarray:
    """``values`` (one per record) averaged along each recording's track over ``length_m``.

    The mean of the finite values of the moving records within half the length either side,
    along the track; NaN for records not moving at ``min_speed_m_s``, or with fewer than
    ``min_samples`` values in their window (``footprint_clearance`` gives the reason).
    """

    values = np.asarray(values, dtype=float)
    out = np.full(len(records), np.nan)
    half = length_m / 2
    for _, group in records.groupby("recording", sort=False):
        position = records.index.get_indexer(group.index)
        along = group.along_track_m.to_numpy(dtype=float)
        own = values[position]
        moving = np.isfinite(along) & (
            group.horizontal_speed_m_s.to_numpy(dtype=float) >= min_speed_m_s
        )
        source = moving & np.isfinite(own)
        order = np.argsort(along[source], kind="stable")
        source_along, source_values = along[source][order], own[source][order]
        sums = np.concatenate([[0.0], np.cumsum(source_values)])
        start = np.searchsorted(source_along, along[moving] - half, side="left")
        stop = np.searchsorted(source_along, along[moving] + half, side="right")
        n = stop - start
        mean = np.where(n >= min_samples, (sums[stop] - sums[start]) / np.maximum(n, 1), np.nan)
        out[position[moving]] = mean
    return out


def quality_flags(records: pd.DataFrame, settings: RadiometricSettings) -> pd.DataFrame:
    """Boolean checks per record, the accepted flag and the names of the checks a record fails."""

    out = records.copy()
    low_speed, high_speed = settings.speed_window_m_s
    out["footprint_clearance_m"] = footprint_clearance(
        out, settings.clearance_footprint_m, min_speed_m_s=low_speed
    )
    low_height, high_height = settings.normalisation_window_m
    reference = settings.reference_clearance_m
    checks = {
        "qc_position": np.isfinite(out.x)
        & np.isfinite(out.y)
        & (out.horizontal_accuracy_m <= settings.max_horizontal_accuracy_m),
        "qc_speed": out.horizontal_speed_m_s.between(low_speed, high_speed),
        # Air density scales every clearance, so a record without pressure or temperature
        # cannot be height-normalised.
        "qc_air": np.isfinite(out.pressure_hpa) & np.isfinite(out.housing_temperature_c),
        "qc_live_time": (out.livetime_s / out.realtime_s) >= settings.min_live_fraction,
        "qc_counts": out.total_counts >= settings.min_total_counts,
        "qc_linked": out.linked_to_spectra.astype(bool),
        "qc_valid": out.analysis_valid.astype(bool),
        "qc_stabilisation_peaks": np.logical_and.reduce(
            [
                (out[f"recording_{name}_centroid_kev"] - energy).abs()
                <= settings.peak_tolerance_kev
                for name, (_, _, energy) in STABILISATION_PEAKS.items()
            ]
        ),
        "qc_height_window": out.footprint_clearance_m.between(low_height, high_height),
    }
    for name, flag in checks.items():
        out[name] = np.asarray(flag, dtype=bool)
    out["accepted"] = np.logical_and.reduce([out[name].to_numpy() for name in checks])
    out["qc_height_nominal"] = (
        (out.footprint_clearance_m - reference).abs() <= settings.nominal_fraction * reference
    ).to_numpy(dtype=bool)
    # The stabilisation quality indicator has no published definition, so it flags, not rejects:
    # outside the band its survey's airborne records span.
    airborne = out.qc_position & out.qc_speed
    low_q, high_q = (
        np.nanpercentile(out.loc[airborne, "stabilisation_quality"], settings.quality_percentiles)
        if airborne.any()
        else (np.nan, np.nan)
    )
    out["qc_quality_in_band"] = out.stabilisation_quality.between(low_q, high_q).to_numpy(
        dtype=bool
    )
    names = list(checks)
    out["qc_failed"] = [
        ";".join(name.removeprefix("qc_") for name in names if not row[name])
        for _, row in out[names].iterrows()
    ]
    return out


def _ledger(settings, responses, reference_density) -> tuple[dict, ...]:
    factors = UNIT_FACTORS[settings.unit_factors]
    lag = settings.lag_ms
    return (
        {
            "step": "timing and lag",
            "state": "not yet determined (+-0.5 s)" if lag is None else "applied as declared",
            "basis": "Records sit at the middle of the spectra each analysis summed, on the "
            "instrument clock"
            + (
                ", with no lag. Whether a spectrum's stamp marks the start or the end of its "
                "second is undocumented, so positions carry up to half a second (about 2 m at "
                "survey speed) until a lag test on lines flown in opposite directions."
                if lag is None
                else f", plus the measured lag of {lag:g} ms."
            ),
            "parameters": {"lag_ms": lag},
        },
        {
            "step": "live time",
            "state": "applied by the instrument",
            "basis": "Onboard activity concentrations are per second of live time; the total-count "
            "window rate here is divided by live time. Dead time is 0.3 % (at most 0.6 %).",
        },
        {
            "step": "energy calibration",
            "state": "applied by the instrument",
            "basis": "mDOS gain stabilisation (A1). Checked per recording: K-40 and Tl-208 centroids "
            f"of the summed stabilised spectra within {settings.peak_tolerance_kev:g} keV of 1460.8 "
            "and 2614.5 keV; records of a recording that fails are not accepted.",
        },
        {
            "step": "noise reduction",
            "state": "not applied",
            "basis": "The onboard full-spectrum analysis already uses the whole spectrum; NASVD gave "
            "5 % less noise on K and 15 % on Th and changed the U signal (Phase 1 review).",
        },
        {
            "step": "aircraft and cosmic background",
            "state": "not possible",
            "basis": "No high-altitude or over-water calibration flights. The recovered onboard "
            "operator's small intercepts suggest a fixed background term in the calibration "
            "file; that is inferred, not documented. The above-range (cosmic) rate is kept per "
            "record as a covariate.",
        },
        {
            "step": "radon background",
            "state": "not possible",
            "basis": "No upward detector, radon monitor or repeated flights at different times of "
            "day. eU and every quantity using it are context only.",
        },
        {
            "step": "stripping",
            "state": "not applicable",
            "basis": "The full-spectrum analysis separates the nuclides; there are no windows to strip.",
        },
        {
            "step": "height",
            "state": "applied"
            if all(np.isfinite(item.mu_per_m) for item in responses.values())
            else "not possible for "
            + ", ".join(name for name, item in responses.items() if not np.isfinite(item.mu_per_m)),
            "basis": "Exponential normalisation of the footprint clearance (the laser range "
            "averaged along the track over the footprint length) to the reference clearance, "
            "inside the normalisation window. The coefficients: "
            + height.sources_sentence({name: item.as_dict() for name, item in responses.items()})
            + "; the repeated-pass and climb fits not applied are reported beside each as "
            "checks. Heights are scaled to the survey's reference air density.",
            "parameters": {
                "reference_clearance_m": settings.reference_clearance_m,
                "clearance_footprint_m": settings.clearance_footprint_m,
                "normalisation_window_m": list(settings.normalisation_window_m),
                "reference_air_density_kg_m3": reference_density,
                "coefficients": {name: item.as_dict() for name, item in responses.items()},
            },
        },
        {
            "step": "conversion to concentrations",
            "state": "applied",
            "basis": f"Activity per unit concentration set {settings.unit_factors!r}.",
            "parameters": {"bq_kg_per_unit": factors},
        },
        {
            "step": "levelling",
            "state": "not yet assessed",
            "basis": "Levelling needs the survey lines and their crossovers; the levelling step "
            "(core/radiometrics/levelling) replaces this entry once they are found.",
        },
        {
            "step": "terrain",
            "state": "not applied",
            "basis": "Valley and ridge effects need the terrain-aware inversion (Stage 4).",
        },
        {
            "step": "calibration geometry",
            "state": "declared systematic, not in per-record sigma",
            "basis": "Medusa converts its 4-pi factory calibration to a detector 80 cm above flat "
            "ground by Monte Carlo, validated to 5-10 % (van der Graaf et al. 2011); this unit's "
            "report is not held. The error is common to all records.",
        },
    )


def process(
    records: pd.DataFrame,
    settings: RadiometricSettings,
    variance_floors: dict[str, dict[str, float]] | None = None,
) -> ProcessedRecords:
    """Quality-control, height-normalise and convert one survey's records.

    ``variance_floors`` gives, per calibration segment and onboard output, the part of the
    reported variance that does not shrink with counts (``OperatorFit.variance_floor``). Each
    record carries its root, height-normalised and converted, as
    ``<product>_sigma_counting_floor``: part of the counting sigma, but an error the records
    share, so it must not be averaged down. The total count, counted here from the spectrum,
    has none.
    """

    out = quality_flags(records, settings)
    density = height.air_density(out.pressure_hpa, out.housing_temperature_c)
    accepted = out.accepted.to_numpy(dtype=bool)
    reference_density = (
        float(np.nanmedian(density[accepted])) if accepted.any() else float(np.nanmedian(density))
    )
    out["air_density_kg_m3"] = density
    out["equivalent_clearance_m"] = out.footprint_clearance_m * density / reference_density
    reference = settings.reference_clearance_m
    climb_records = height.climbs(out, radius_m=settings.climb_radius_m)
    if not climb_records.empty:
        climb_records = climb_records.assign(
            equivalent_clearance_m=climb_records.clearance_m
            * climb_records.air_density_kg_m3
            / reference_density
        )
    responses = {}
    for name, column in _FITTED.items():
        fit = height.repeated_pass_fit(
            out[accepted],
            column,
            cell_m=settings.height_cell_m,
            min_records=settings.height_cell_min_records,
            min_passes=settings.height_cell_min_passes,
            min_spread_m=settings.height_cell_min_spread_m,
            samples=settings.bootstrap_samples,
            seed=settings.seed,
        )
        climb = height.climb_fit(
            climb_records,
            column,
            window_m=settings.climb_window_m,
            samples=settings.bootstrap_samples,
            seed=settings.seed,
        )
        responses[name] = height.response(
            name,
            fit,
            climb,
            floor_per_m=settings.height_mu_floor_per_m,
            reference_density=reference_density,
            bins=height.climb_bins(climb_records, column, fit["mu"], reference),
            declared_stp=(settings.declared_height_mu_stp_per_m or {}).get(name),
        )
    k, th = responses["k40"], responses["th232"]
    u_climb = height.climb_fit(
        climb_records,
        "u238_bq_kg",
        window_m=settings.climb_window_m,
        samples=settings.bootstrap_samples,
        seed=settings.seed,
    )
    mu_u = U_FROM_K_WEIGHT * k.mu_per_m + (1 - U_FROM_K_WEIGHT) * th.mu_per_m
    responses["u238"] = height.HeightResponse(
        quantity="u238",
        mu_per_m=mu_u,
        mu_interval=(float("nan"), float("nan")),
        mu_stp_per_m=mu_u * height.STP_DENSITY / reference_density,
        climb_mu_per_m=float(u_climb["mu"]),
        climb_mu_interval=(float(u_climb["interval"][0]), float(u_climb["interval"][1])),
        delta_mu_per_m=max(k.delta_mu_per_m, th.delta_mu_per_m),
        basis=f"interpolated between K-40 and Th-232 by narrow-beam air attenuation "
        f"(weight {U_FROM_K_WEIGHT:.3f} on K-40); the onboard U-238 is too noisy to fit",
        climbs=int(u_climb.get("climbs", 0)),
        source="interpolated",
        derived_from=(
            {"quantity": "k40", "weight": U_FROM_K_WEIGHT, "source": k.source},
            {"quantity": "th232", "weight": 1 - U_FROM_K_WEIGHT, "source": th.source},
        ),
    )
    clearance_sigma = settings.laser_sigma_m * density / reference_density
    in_window = out.accepted.to_numpy(dtype=bool)
    factors = UNIT_FACTORS[settings.unit_factors]
    for nuclide in ("k40", "u238", "th232"):
        result = height.normalise(
            out[f"{nuclide}_bq_kg"].to_numpy(dtype=float),
            out[f"{nuclide}_sigma_bq_kg"].to_numpy(dtype=float),
            out.equivalent_clearance_m.to_numpy(dtype=float),
            mu=responses[nuclide].mu_per_m,
            delta_mu=responses[nuclide].delta_mu_per_m,
            reference_m=reference,
            clearance_sigma_m=clearance_sigma,
        )
        product, _unit = PRODUCTS[nuclide]
        scale = factors[nuclide]
        out[f"{nuclide}_height_factor"] = np.where(in_window, result["factor"], np.nan)
        out[product] = np.where(in_window, result["value"] / scale, np.nan)
        out[f"{product}_sigma_counting"] = np.where(
            in_window, result["sigma_counting"] / scale, np.nan
        )
        out[f"{product}_sigma_height"] = np.where(in_window, result["sigma_height"] / scale, np.nan)
        out[f"{product}_sigma"] = np.where(in_window, result["sigma"] / scale, np.nan)
        floor = (
            out.segment.map(
                {
                    segment: float(np.sqrt(values.get(f"{nuclide}_bq_kg", 0.0)))
                    for segment, values in (variance_floors or {}).items()
                }
            )
            .fillna(0.0)
            .to_numpy(dtype=float)
            if "segment" in out
            else np.zeros(len(out))
        )
        out[f"{product}_sigma_counting_floor"] = np.where(
            in_window, floor * result["factor"] / scale, np.nan
        )
    result = height.normalise(
        out.tc_cps.to_numpy(dtype=float),
        out.tc_sigma_cps.to_numpy(dtype=float),
        out.equivalent_clearance_m.to_numpy(dtype=float),
        mu=responses["tc"].mu_per_m,
        delta_mu=responses["tc"].delta_mu_per_m,
        reference_m=reference,
        clearance_sigma_m=clearance_sigma,
    )
    out["tc_height_factor"] = np.where(in_window, result["factor"], np.nan)
    out["tc_cps_at_reference"] = np.where(in_window, result["value"], np.nan)
    out["tc_cps_at_reference_sigma_counting"] = np.where(
        in_window, result["sigma_counting"], np.nan
    )
    out["tc_cps_at_reference_sigma_height"] = np.where(in_window, result["sigma_height"], np.nan)
    out["tc_cps_at_reference_sigma"] = np.where(in_window, result["sigma"], np.nan)
    out["tc_cps_at_reference_sigma_counting_floor"] = np.where(in_window, 0.0, np.nan)
    # Flight levelling of K, eTh and total count works on the log scale, where a gain-like level
    # error is an offset; sigma of ln(v) is sigma(v) / v. Crossover weights need each record's
    # own random error, so the counting sigma is used: the height-coefficient term is shared by
    # records flown at similar heights and the calibration error by all of them. An accepted value
    # at or below zero has no logarithm; dropping it silently would bias log levelling upward,
    # so it is flagged for levelling to treat.
    for column in ("k_pct", "eth_ppm", "tc_cps_at_reference"):
        values = out[column].to_numpy(dtype=float)
        positive = values > 0
        safe = np.where(positive, values, 1.0)
        out[f"{column}_ln"] = np.where(positive, np.log(safe), np.nan)
        out[f"{column}_ln_sigma"] = np.where(
            positive, out[f"{column}_sigma_counting"].to_numpy(dtype=float) / safe, np.nan
        )
        out[f"{column}_not_positive"] = out.accepted.to_numpy(dtype=bool) & (values <= 0)
    checks = [name for name in out.columns if name.startswith("qc_") and name != "qc_failed"]
    summary = {
        "records": len(out),
        "accepted": int(out.accepted.sum()),
        "failed_checks": {name.removeprefix("qc_"): int((~out[name]).sum()) for name in checks},
        "accepted_not_positive": {
            column: int(out[f"{column}_not_positive"].sum())
            for column in ("k_pct", "eth_ppm", "tc_cps_at_reference")
        },
        "reference_air_density_kg_m3": reference_density,
        "climbs": int(climb_records.climb.nunique()) if not climb_records.empty else 0,
        "unit_factors": settings.unit_factors,
        "medians_at_reference": {
            column: float(np.nanmedian(out[column])) if np.isfinite(out[column]).any() else None
            for column in ("k_pct", "eu_ppm", "eth_ppm", "tc_cps_at_reference")
        },
        "median_relative_sigma": {
            column: float(np.nanmedian(out[f"{column}_sigma"] / out[column]))
            if np.isfinite(out[column]).any()
            else None
            for column in ("k_pct", "eu_ppm", "eth_ppm", "tc_cps_at_reference")
        },
    }
    return ProcessedRecords(
        records=out,
        responses=responses,
        ledger=_ledger(settings, responses, reference_density),
        reference_density=reference_density,
        summary=summary,
    )
