"""Process a gamma-ray spectrometry campaign: ingest, recover the onboard analysis, correct each record.

This workflow only orchestrates. Decoding, normalization, the operator fit, record placement,
quality control, height normalisation, unit conversion, survey lines and flight levelling live in
``core/radiometrics``; this module copies each normalized recording into the run with its
scientific contract, writes the campaign inventory and the operator report, and hands the
processed records, lines, crossovers, grids and map sheets to ``products``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer

from mining_pipeline.core import survey_lines
from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.radiometrics import (
    corrections,
    fsa_operator,
    gridding,
    height,
    interpretation,
    lag,
    levelling,
    normalization,
    records,
)
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.lines import survey_lines_of
from mining_pipeline.products.radiometric_sheets import Sheet, write_map_sheets
from mining_pipeline.products.radiometrics import (
    qaqc_tables,
    write_grids,
    write_image,
    write_lines,
    write_qaqc_workbook,
    write_ratio_grids,
    write_records,
)
from mining_pipeline.strict_json import dump_json, finite_or_none, write_json

#: What the gamma-ray sheets are titled for, under the project's name (``map_sheets.titles``).
SURVEY = "Drone gamma-ray spectrometry"
LIMITATIONS = (
    "Onboard activity concentrations come from the instrument's encrypted calibration file; the "
    "unit's calibration report is not held, so absolute values are unverified.",
    "Height normalisation is relative: values are brought to the reference clearance with a "
    "response measured in the survey. No background, cosmic, radon or terrain correction is applied.",
    "Flights are levelled only against the flights their crossovers connect; levels between "
    "flights no crossover connects, and so mostly between days, are as flown.",
    "Grids are kriged surfaces of the levelled values at the reference clearance. Their counting "
    "and level sigmas are carried from the records; the height coefficient's and the "
    "calibration's uncertainties are common to the survey and are not in them.",
    "The recovered operator reproduces the onboard analysis; it does not validate it.",
)


def _grid_tags(report: dict, settings: RadiometricSettings) -> dict[str, dict]:
    """Raster tags per gridded quantity: what it is, how it was made and what it is not."""

    levelled = {
        "k_pct": "k",
        "eu_ppm": "eu",
        "eth_ppm": "eth",
        "tc_cps": "tc",
    }
    common = {
        "grid_method": "ordinary kriging, per-record counting variance, nugget less mean "
        "counting variance, nugget filtered",
        "grid_cell_m": settings.grid_cell_m,
        "reference_clearance_m": settings.reference_clearance_m,
        "values": "relative: onboard calibration unverified; no background, cosmic, radon or "
        "terrain correction",
    }
    tags = {}
    for quantity, (_column, unit) in gridding.GRIDDED.items():
        entry = report["quantities"].get(levelled[quantity], {})
        by_verdict: dict[str, list[str]] = {}
        for block in entry.get("blocks", []):
            by_verdict.setdefault(str(block["verdict"]).replace("_", " "), []).append(
                str(block["block_id"])
            )
        verdicts = "; ".join(f"{verdict}: {', '.join(ids)}" for verdict, ids in by_verdict.items())
        tags[quantity] = {
            **common,
            "quantity": quantity,
            "unit": unit,
            "levelling": (
                f"by flight where the block passed ({verdicts}); untied flights and blocks that "
                "did not pass keep their level as flown"
            )
            if entry.get("applied")
            else "not levelled",
            "uncertainty": "anomaly_sigma combines kriging_sigma (which holds the records' random "
            "error: counting, shown alone as counting_sigma, and the scatter consecutive readings "
            "show beyond it) and level_sigma, and judges whether a place stands out from others; "
            "total_sigma adds floor_sigma, the part of the counting floor consecutive readings do "
            "not show changing, one error shared by a block's records that cancels between "
            "places, and is the uncertainty of an absolute value; it is cautious (see "
            "rms_error_over_total_sigma in the grids report)",
            "level_sigma_basis": (
                "offset covariance of the flights levelled together; levels kept as flown: "
                if entry.get("applied")
                else "not levelled, per flight: "
            )
            + gridding.as_flown_spread(entry)[1],
        }
    for quantity, (_column, unit) in gridding.GRIDDED.items():
        tags[f"{quantity}_unlevelled"] = {
            **common,
            "quantity": quantity,
            "unit": unit,
            "levelling": "not levelled: the input of the ratios",
        }
    for ratio, (numerator, denominator, unit) in gridding.RATIOS.items():
        tags[ratio] = {
            **common,
            "quantity": ratio,
            "unit": unit,
            "levelling": f"from the unlevelled pair ({numerator}, {denominator})",
            "relative_sigma": "the two grids' relative kriging sigmas combined as if "
            "independent, for comparing places; the counting floors and a flight's shared level "
            "factor are common to a block and cancel between places; the onboard analysis "
            "correlates the nuclides",
        }
    tags["k_deviation"] = {
        **common,
        "quantity": "k_deviation",
        "unit": "fraction",
        "levelling": "from the unlevelled pair (k_pct, eth_ppm)",
        "method": "K_d = (K - K_s) / K_s, K_s = (mean K / mean eTh) * eTh over the gridded cells, "
        "survey-wide (Saunders et al. 1987)",
        "sigma": "(1 + K_d) times the two grids' relative kriging sigmas combined as if "
        "independent, for comparing places; the onboard analysis correlates the nuclides' "
        "counting errors, which this leaves out, so it may be too small or too large",
    }
    tags["f_parameter"] = {
        **common,
        "quantity": "f_parameter",
        "unit": "%",
        "levelling": "from the unlevelled grids (k_pct, eu_ppm, eth_ppm)",
        "method": "F = K * eU / eTh (Efimov 1978)",
        "relative_sigma": "the three grids' relative kriging sigmas combined as if "
        "independent; the onboard analysis correlates the nuclides' counting errors (U with Th "
        "negatively), which this leaves out, so it may be too small or too large",
    }
    tags["ternary"] = {
        **common,
        "quantity": "ternary",
        "bands": "red k_pct, green eth_ppm, blue eu_ppm, alpha valid; each stretched between its "
        "2nd and 98th percentile, from the unlevelled grids",
    }
    tags["cs137"] = {
        "quantity": "cs137",
        "unit": "Bq/kg",
        "cell_m": settings.cs137_cell_m,
        "method": "mean of the accepted records' onboard Cs-137 per cell; standard_error and "
        "records per cell",
        "values": "onboard values at flight height, not height-normalised; calibration "
        "unverified; context for disturbed ground only",
    }
    if settings.ratio_counting_correlation is not None:
        declared = ", ".join(
            f"{pair} {value:g}"
            for pair, value in sorted(settings.ratio_counting_correlation.items())
        )
        for name, key in (
            *((ratio, "relative_sigma") for ratio in gridding.RATIOS),
            ("k_deviation", "sigma"),
            ("f_parameter", "relative_sigma"),
        ):
            tags[name][key] = (
                "the grids' relative kriging sigmas with the cross terms of the nuclides' "
                f"declared counting correlation ({declared}) on their counting sigmas, by the "
                "delta method; each grid has its own kriging weights, so the cross terms bound "
                "the counting covariance in size rather than equal it; for comparing places "
                "(gridding.counting_cross_variance)"
            )
    for name in (
        "eu_ppm",
        "eu_ppm_unlevelled",
        "eu_eth_ratio",
        "eu_k_ratio",
        "f_parameter",
        "ternary",
    ):
        tags[name]["qualifier"] = "radon-uncorrected; context only"
    return tags


def _interpretation_products(
    grids,
    records: pd.DataFrame,
    settings: RadiometricSettings,
    output_dir: Path,
    prefix: str,
    epsg: int,
    tags: dict[str, dict],
) -> tuple[list[Sheet], dict]:
    """Write the potassium deviation, the F-parameter, the ternary image and the Cs-137 context,
    and return their sheets and a summary for the grids report."""

    correlation = settings.ratio_counting_correlation
    deviation, deviation_facts = interpretation.potassium_deviation(grids, correlation)
    f_parameter = interpretation.f_parameter(grids, correlation)
    image, limits = interpretation.ternary(grids)
    cs_frame, cs_layers, cs_summary = interpretation.cs137_context(
        records, grids.frame, settings.cs137_cell_m, settings.cs137_min_records
    )
    write_ratio_grids(
        output_dir,
        prefix,
        {"k_deviation": deviation, "f_parameter": f_parameter},
        grids.frame,
        epsg,
        tags,
    )
    write_ratio_grids(output_dir, prefix, {"cs137": cs_layers}, cs_frame, epsg, tags)
    write_image(output_dir, prefix, "ternary", image, grids.frame, epsg, tags["ternary"])

    def median(values: np.ndarray) -> float | None:
        finite = values[np.isfinite(values)]
        return float(np.median(finite)) if finite.size else None

    deviation_sigma = median(deviation["sigma"])
    f_sigma = median(f_parameter["relative_sigma"])
    cs_error = median(cs_layers["standard_error"])
    factor = deviation_facts.get("mean_k_over_mean_eth")
    sheets = [
        Sheet(
            "k_deviation",
            "fraction",
            [
                "Potassium the thorium does not predict: K_d = (K - K_s) / K_s, with K_s = "
                + (f"{factor:.3f}" if factor is not None else "(mean K / mean eTh)")
                + " x eTh, the survey's mean K over mean eTh, from the unlevelled pair.",
                "Positive: potassium added (potassic alteration, or a K-rich rock). Negative: "
                "potassium removed (argillic or propylitic alteration, or weathering). "
                "Survey-wide, not per rock unit: no geological units are mapped for this survey.",
                "Judge anomalies by the median sigma, "
                + (f"{deviation_sigma:.3f}" if deviation_sigma is not None else "not available")
                + " (the two grids' kriging sigmas).",
            ],
            values=deviation["estimate"],
            signed=True,
        ),
        Sheet(
            "f_parameter",
            "%",
            [
                "F = K x eU / eTh from the unlevelled grids (Efimov 1978): potassium enrichment "
                "combined with uranium mobility. Radon-uncorrected; context only. Published "
                "thresholds depend on the local baseline.",
                "Median relative uncertainty "
                + (f"{100 * f_sigma:.1f}%" if f_sigma is not None else "not available")
                + " (the three grids' kriging sigmas).",
            ],
            values=f_parameter["estimate"],
        ),
        Sheet(
            "ternary",
            "",
            [
                "Red potassium, green thorium, blue uranium, from the unlevelled grids, each "
                "stretched between its 2nd and 98th percentile: "
                + "; ".join(
                    f"{name} {item['low']:.3g}-{item['high']:.3g}" for name, item in limits.items()
                )
                + ".",
                "White: all three high. Dark: all three low. Red: potassium rich for its "
                "thorium and uranium. The blue channel is radon-affected.",
            ],
            image=image,
            legend=[
                ("#ff0000", "Red: potassium"),
                ("#00ff00", "Green: thorium"),
                ("#0000ff", "Blue: uranium (radon-affected)"),
            ],
        ),
        Sheet(
            "cs137",
            "Bq/kg",
            [
                f"Mean of the accepted records' onboard Cs-137 in {settings.cs137_cell_m:g} m "
                f"cells with at least {settings.cs137_min_records} records: context for "
                "disturbed ground (pits, roads, workings), not a gridded quantity.",
                "Weak signal; median standard error "
                + (f"{cs_error:.1f} Bq/kg" if cs_error is not None else "not available")
                + ".",
            ],
            values=cs_layers["estimate"],
            extent=(
                cs_frame.west,
                cs_frame.west + cs_frame.columns * cs_frame.cell_m,
                cs_frame.north - cs_frame.rows * cs_frame.cell_m,
                cs_frame.north,
            ),
            caveat="Values are relative: calibration unverified; onboard values at flight "
            "height, not height-normalised; no background, cosmic or radon correction.",
        ),
    ]
    summary = {
        "k_deviation": {**deviation_facts, "median_sigma": deviation_sigma},
        "f_parameter": {"median_relative_sigma": f_sigma},
        "ternary": limits,
        "cs137": {**cs_summary, "median_standard_error_bq_kg": cs_error},
    }
    return sheets, summary


def _qualifications(report: dict, grids_report: dict) -> list[str]:
    """The statements the run report gives beside the gamma-ray results."""

    levelled = [
        name for name, entry in report.get("quantities", {}).items() if entry.get("applied")
    ]
    statements = [
        "Gamma rays come from the top 30-50 cm of the ground: the maps show the surface, not "
        "the rock at depth.",
        "Judge anomalies by anomaly_sigma (a ratio's relative_sigma); total_sigma adds a counting "
        "floor shared by a block, which cancels between places, and serves absolute values.",
        "Levelled by flight: "
        + (", ".join(levelled) if levelled else "none")
        + "; flights no crossover joins, and so mostly days, keep their level as flown.",
        "eU and every product containing it are radon-uncorrected and context only.",
        "Ratios, the potassium deviation, the F-parameter and the ternary image come from the "
        "unlevelled grids, so a level factor a flight's quantities share cancels.",
        "The potassium deviation is predicted survey-wide, not within rock units.",
    ]
    for pair in grids_report.get("block_agreement", []):
        ratios = ", ".join(
            f"{quantity} {entry['median_ratio']:.2f}"
            for quantity, entry in pair.get("quantities", {}).items()
        )
        statements.append(f"Blocks {'/'.join(pair['blocks'])} on shared ground: {ratios}.")
    return statements


def _inversion_tags(report: dict, settings: RadiometricSettings, grid_tags: dict) -> dict:
    """Raster tags per inverted quantity: the method, ground units and what the values are not."""

    tags = {}
    for quantity, entry in report["quantities"].items():
        if not entry.get("inverted"):
            continue
        fit = entry["terrain_fit"]
        attenuation = report["attenuation"][quantity]
        tags[quantity] = {
            "quantity": quantity,
            "unit": entry["unit"],
            "method": "terrain-aware inversion for ground-surface concentrations (Minty & Brodie "
            "2016): facet kernel over the registered terrain with slant range, facing slope, "
            "hidden ground, the three spectra of each reading along the track and effective "
            f"air attenuation {height.describe_source(attenuation)}; second-difference "
            "regularisation, non-negative, beta by the discrepancy principle (SimPEG)",
            "attenuation_source": attenuation.get("source", "not recorded"),
            "uncertainty": "anomaly_sigma combines posterior_sigma (the readings' noise and the "
            "regulariser read as a prior; noise_sigma is the noise's part), level_sigma (flight "
            "levels) and the part of attenuation_sigma that differs between places, and judges "
            "whether a place stands out from others; total_sigma adds floor_sigma (the shared "
            "counting floor) and the block's shared attenuation scale, for an absolute value",
            "ground_units": "what the detector would report 80 cm above flat ground of this "
            "composition, the onboard calibration's geometry",
            "values": "relative: calibration unverified; no background, cosmic or radon "
            "correction; no depth information",
            "inversion_cell_m": settings.inversion_cell_m,
            "kernel_radius_m": settings.inversion_kernel_radius_m,
            "attenuation_per_m": attenuation["mu_per_m"],
            "beta": fit["beta"],
            "misfit_over_target": fit["misfit_over_target"],
            "levelling": grid_tags.get(quantity, {}).get("levelling", "not recorded"),
        }
        if "qualifier" in grid_tags.get(quantity, {}):
            tags[quantity]["qualifier"] = grid_tags[quantity]["qualifier"]
    return tags


def _invert(
    output_dir: Path,
    data_prefix: str,
    levelled: pd.DataFrame,
    grids,
    settings: RadiometricSettings,
    *,
    processed,
    variance_floors: dict,
    boundary,
    dem_path: Path | None,
    target_epsg: int,
    grid_tags: dict,
    project: str,
    levelling_report: dict | None = None,
) -> dict | None:
    """Run the terrain-aware inversion where ``terrain_inversion`` asks for it and write its
    rasters, sheets and report. Returns its acceptance results, its sheets and its entry for the
    corrections ledger's terrain step, or None where it does not run."""

    if not settings.terrain_inversion:
        return None
    if dem_path is None:
        raise ValueError("terrain_inversion needs the registered ground terrain (input dem)")
    if not grids.layers:
        raise ValueError("terrain_inversion needs gridded blocks: their reach bounds its cells")
    from mining_pipeline.core.radiometrics import inversion
    from mining_pipeline.products.radiometric_inversion import (
        write_inversion_grids,
        write_inversion_sheets,
    )

    result = inversion.invert_survey(
        levelled,
        grids,
        settings,
        dem_path=dem_path,
        epsg=target_epsg,
        reference_density=processed.reference_density,
        variance_floors=variance_floors,
        responses=processed.responses,
        log=print,
        levelling=levelling_report,
    )
    tags = _inversion_tags(result.report, settings, grid_tags)
    write_inversion_grids(output_dir, data_prefix, result, target_epsg, tags)
    sheets = write_inversion_sheets(
        output_dir,
        data_prefix,
        result,
        boundary=boundary,
        reach=grids.coverage.union_all() if not grids.coverage.empty else None,
        dem_path=dem_path,
        epsg=target_epsg,
        tags=tags,
        project=project,
        place=f"{SURVEY}, terrain-aware inversion",
    )
    write_json(output_dir / f"{data_prefix}_Phase11_Radiometric_Inversion.json", result.report)
    return {
        "acceptance": result.report["acceptance"],
        "sheets": sheets,
        "ledger": {
            "step": "terrain",
            "state": "modelled by the terrain-aware inversion, in its own products; not applied "
            "to the records or the Stage 2 grids",
            "basis": f"See {data_prefix}_Phase11_Radiometric_Inversion.json: the readings as "
            "flown are inverted for ground-surface concentrations over the registered terrain.",
        },
    }


def _utc(milliseconds: float) -> str | None:
    if not np.isfinite(milliseconds):
        return None
    return pd.Timestamp(int(milliseconds), unit="ms", tz="UTC").isoformat()


def _inside_share(gnss: pd.DataFrame, boundary, target_epsg: int) -> float | None:
    fixes = gnss[gnss.fix_valid.astype(bool)]
    if boundary is None or fixes.empty:
        return None
    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    x, y = transformer.transform(
        fixes.longitude_deg.to_numpy(dtype=float), fixes.latitude_deg.to_numpy(dtype=float)
    )
    area = shapely.union_all(boundary.geometry.to_numpy())
    return float(np.mean(shapely.contains_xy(area, x, y)))


def _copy_dataset(data, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(data.directory / "dataset.json", destination / "dataset.json")
    for item in data.manifest["tables"].values():
        shutil.copyfile(data.directory / item["file"], destination / item["file"])


def _operator_residuals(fit, analysis: pd.DataFrame) -> dict:
    """Median |onboard - recovered| / reported sigma per nuclide for one recording.

    The segment's operator is fitted on every record, so this is not a held-out test; it shows
    whether one recording departs from the analysis the rest of its segment shares.
    """

    valid = analysis[analysis.analysis_valid.astype(bool)]
    if valid.empty:
        return {}
    predicted = fit.apply(
        fsa_operator.stabilised_counts(valid), valid.livetime_s.to_numpy(dtype=float)
    )
    row = {}
    for index, output in enumerate(fit.outputs):
        sigma = valid[fsa_operator.ONBOARD_OUTPUTS[output]].to_numpy(dtype=float)
        residual = np.abs(valid[output].to_numpy(dtype=float) - predicted[:, index]) / sigma
        row[f"operator_residual_over_sigma_{output.split('_')[0]}"] = float(np.median(residual))
    return row


def _recording_row(recording, contract, boundary, target_epsg) -> dict:
    data, metadata = recording.data, recording.metadata
    spectra, analysis = data.tables["spectra"], data.tables["analysis"]
    gnss, laser = data.tables["gnss"], data.tables["laser"]
    stamps = pd.to_numeric(spectra.unit_time_ms, errors="coerce").to_numpy(
        dtype=float, na_value=np.nan
    )
    decoding, quality = metadata["decoding"], metadata["quality"]
    return {
        "first_unit_time_utc": _utc(np.nanmin(stamps)) if len(stamps) else None,
        "last_unit_time_utc": _utc(np.nanmax(stamps)) if len(stamps) else None,
        "spectra": len(spectra),
        "analyses": len(analysis),
        "gnss_fixes": len(gnss),
        "gnss_fixes_valid": quality["gnss_fixes_valid"],
        "laser_ranges": len(laser),
        "laser_ranges_valid": quality["laser_ranges_valid"],
        "laser_median_range_m": float(laser.range_m[laser.range_valid.astype(bool)].median())
        if quality["laser_ranges_valid"]
        else None,
        "spectra_invalid": quality["spectra_invalid"],
        "analysis_invalid": quality["analysis_invalid"],
        "analysis_unlinked": quality["analysis_unlinked"],
        "nul_padding_bytes": decoding["nul_padding_bytes"],
        "unparsed_lines": len(decoding["unparsed_lines"]),
        "unparsed_before_last_line": decoding["unparsed_before_last_line"],
        "gps_minus_unit_clock_ms": quality["gps_minus_unit_clock_ms"].get("median"),
        "fixes_inside_boundary_share": _inside_share(gnss, boundary, target_epsg),
        "contract_fingerprint": contract.fingerprint(),
    }


def process_campaign(
    source_roots: tuple[Path, ...],
    output_dir: Path,
    *,
    project_name: str,
    data_prefix: str,
    target_epsg: int,
    boundary=None,
    dem_path: Path | None = None,
    run_id: str | None = None,
    cache_root: Path | None = None,
    settings: RadiometricSettings | None = None,
) -> dict:
    """Normalize, inventory and describe one gamma-ray spectrometry campaign."""

    settings = settings or RadiometricSettings()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    campaign = normalization.normalize_campaign(source_roots, cache_root=cache_root)
    if not campaign.recordings:
        raise ValueError("no mDOS recording with observations was found under the source roots")
    segments: dict[str, dict] = {}
    rows_by_path = {row["path"]: dict(row) for row in campaign.inventory}
    for recording in campaign.recordings:
        key = normalization.segment_key(recording.metadata)
        segment = next(
            (name for name, item in segments.items() if item["key"] == key),
            None,
        )
        if segment is None:
            segment = f"S{len(segments) + 1:02d}"
            segments[segment] = {"key": key, "recordings": []}
        segments[segment]["recordings"].append(recording)
        contract = normalization.scientific_contract(recording.data)
        folder = output_dir / "normalized" / recording.path.stem
        _copy_dataset(recording.data, folder)
        atomic_bytes(
            folder / "scientific_contract.json",
            contract.model_dump_json(indent=2).encode("utf8"),
        )
        rows_by_path[str(recording.path)].update(
            segment=segment,
            normalized_folder=folder.relative_to(output_dir).as_posix(),
            **_recording_row(recording, contract, boundary, target_epsg),
        )
    operator_report = {}
    variance_floors: dict[str, dict[str, float]] = {}
    for name, segment in segments.items():
        fit = fsa_operator.fit_operator(
            [(item.path.name, item.data.tables["analysis"]) for item in segment["recordings"]],
            min_records=settings.operator_min_records,
            min_r2=settings.operator_min_r2,
            max_residual_sigma=settings.operator_max_residual_sigma,
        )
        if fit.weights.size:
            weights = pd.DataFrame(fit.weights[:, :-1].T, columns=list(fit.outputs))
            weights.insert(0, "bin_lower_kev", fit.bin_lower_kev)
            weights.loc[len(weights)] = [np.nan, *fit.weights[:, -1]]
            weights.insert(0, "term", ["rate"] * (len(weights) - 1) + ["intercept"])
            weights.to_csv(
                output_dir / f"{data_prefix}_Phase11_Radiometric_Operator_{name}.csv", index=False
            )
        if fit.weights.size:
            for item in segment["recordings"]:
                rows_by_path[str(item.path)].update(
                    _operator_residuals(fit, item.data.tables["analysis"])
                )
        variance_floors[name] = {output: fit.variance_floor(output) for output in fit.outputs}
        operator_report[name] = {
            "key": segment["key"],
            "recordings": [item.path.name for item in segment["recordings"]],
            "status": fit.status,
            "records": fit.records,
            "train_recordings": list(fit.train_recordings),
            "test_recordings": list(fit.test_recordings),
            "metrics": fit.metrics,
        }
    operator_payload = {
        "method": "least-squares regression of each onboard output on the stabilised "
        "count rates per 10 keV bin plus an intercept; recordings alternately split "
        "into training and held-out halves; published weights refitted on all records",
        "acceptance": {
            "min_r2": settings.operator_min_r2,
            "max_median_residual_over_sigma": settings.operator_max_residual_sigma,
            "decided_by": ["k40_bq_kg", "u238_bq_kg", "th232_bq_kg"],
        },
        "segments": operator_report,
    }
    atomic_bytes(
        output_dir / f"{data_prefix}_Phase11_Radiometric_Operator.json",
        dump_json(operator_payload).encode("utf8"),
    )
    inventory = pd.DataFrame(list(rows_by_path.values()))
    inventory.to_csv(output_dir / f"{data_prefix}_Phase11_Radiometric_Recordings.csv", index=False)
    statuses = inventory.status.value_counts().to_dict()
    normalized = inventory[inventory.status == "normalized"]
    summary = {
        "project": project_name,
        "run_id": run_id,
        "source_roots": [str(Path(root)) for root in source_roots],
        "files": len(inventory),
        "files_by_status": {str(key): int(value) for key, value in statuses.items()},
        "recordings": len(campaign.recordings),
        "exports": int(normalized.export.nunique()),
        "spectra": int(normalized.spectra.sum()),
        "analyses": int(normalized.analyses.sum()),
        "gnss_fixes_valid": int(normalized.gnss_fixes_valid.sum()),
        "laser_ranges_valid": int(normalized.laser_ranges_valid.sum()),
        "unparsed_lines": int(normalized.unparsed_lines.sum()),
        "unparsed_before_last_line": int(normalized.unparsed_before_last_line.sum()),
        "analysis_unlinked": int(normalized.analysis_unlinked.sum()),
        "segments": {
            name: {"recordings": len(item["recordings"]), "operator": item["status"]}
            for name, item in operator_report.items()
        },
        "settings": settings.model_dump(),
        "limitations": list(LIMITATIONS),
    }
    segment_of = {
        item.path.name: name for name, segment in segments.items() for item in segment["recordings"]
    }
    table = pd.concat(
        [
            records.analysis_records(
                item.data,
                target_epsg=target_epsg,
                lag_ms=settings.lag_ms or 0.0,
                position_gap_s=settings.position_gap_s,
            )
            for item in campaign.recordings
        ],
        ignore_index=True,
    )
    table.insert(2, "segment", table.recording.map(segment_of))
    processed = corrections.process(table, settings, variance_floors)
    survey, line_of = survey_lines_of(processed.records, settings, target_epsg)
    on_lines = processed.records.assign(line_id=line_of)
    on_lines["line_role"] = on_lines.line_id.map(
        dict(zip(survey.line_id, survey.line_role, strict=True))
    )
    on_lines["block_id"] = on_lines.line_id.map(
        dict(zip(survey.line_id, survey.block_id, strict=True))
    )
    crossovers = levelling.crossover_values(on_lines, survey, settings)
    report = levelling.level(crossovers, survey, settings)
    report["common_factor"] = levelling.common_factor(
        report, crossovers, on_lines, permutations=settings.bootstrap_samples, seed=settings.seed
    )
    timing = lag.lag_test(on_lines, survey, settings)
    levelled = levelling.apply(on_lines, report, survey)
    write_records(output_dir, data_prefix, levelled, target_epsg)
    write_lines(output_dir, data_prefix, survey, crossovers, target_epsg)
    grids = gridding.grid(
        levelled,
        survey,
        boundary,
        settings,
        report,
        {**gridding.GRIDDED, **gridding.unlevelled_inputs(levelled)},
    )
    tags = _grid_tags(report, settings)
    write_grids(output_dir, data_prefix, grids, target_epsg, tags)
    agreement = gridding.block_agreement(levelled, survey, settings)
    ratio_grids = (
        gridding.ratios(grids, settings.ratio_counting_correlation) if grids.layers else {}
    )
    sheets: list[Path] = []
    interpreted: dict = {}
    if grids.layers:
        write_ratio_grids(output_dir, data_prefix, ratio_grids, grids.frame, target_epsg, tags)
        extra, interpreted = _interpretation_products(
            grids, levelled, settings, output_dir, data_prefix, target_epsg, tags
        )
        sheets = write_map_sheets(
            output_dir,
            data_prefix,
            grids,
            ratio_grids,
            boundary=boundary,
            dem_path=dem_path,
            epsg=target_epsg,
            tags=tags,
            project=project_name,
            place=SURVEY,
            agreement=agreement,
            extra=extra,
        )
    inverted = _invert(
        output_dir,
        data_prefix,
        levelled,
        grids,
        settings,
        processed=processed,
        variance_floors=variance_floors,
        boundary=boundary,
        dem_path=dem_path,
        target_epsg=target_epsg,
        grid_tags=tags,
        project=project_name,
        levelling_report=report,
    )
    sheets += inverted["sheets"] if inverted else []
    median_relative = {
        quantity: gridding.median_relative_sigmas(grids.layers[quantity])
        for quantity in gridding.GRIDDED
        if quantity in grids.layers
    }
    for name, layers in ratio_grids.items():
        finite = layers["relative_sigma"][np.isfinite(layers["relative_sigma"])]
        median_relative[name] = {
            "relative_sigma": float(np.median(finite)) if finite.size else None
        }
    grids_report = finite_or_none(
        {
            "frame": {
                "west": grids.frame.west,
                "north": grids.frame.north,
                "cell_m": grids.frame.cell_m,
                "columns": grids.frame.columns,
                "rows": grids.frame.rows,
                "epsg": target_epsg,
            },
            "blocks": grids.blocks,
            "block_agreement": agreement,
            "median_relative_sigma": median_relative,
            "interpretation": interpreted,
            "sigma_use": "anomaly_sigma (and a ratio's relative_sigma) judges whether a place "
            "stands out from others; total_sigma is the uncertainty of an absolute value",
        }
    )
    write_json(output_dir / f"{data_prefix}_Phase11_Radiometric_Grids.json", grids_report)
    replaced = {
        "levelling": levelling.ledger_entry(report, settings),
        "timing and lag": lag.ledger_entry(timing, settings),
        **({"terrain": inverted["ledger"]} if inverted else {}),
    }
    ledger = [replaced.get(item["step"], item) for item in processed.ledger]
    line_summary = {
        "lines": len(survey),
        "records_on_lines": int(line_of.notna().sum()),
        "accepted_on_lines": int((on_lines.accepted & line_of.notna()).sum()),
        "blocks": {
            str(block): {
                str(role): {"lines": len(part), "length_km": float(part.length_m.sum() / 1000)}
                for role, part in group.groupby("line_role")
            }
            for block, group in survey.groupby("block_id")
        },
        "measured_line_spacing_m": survey_lines.measured_line_spacing(survey)
        if len(survey)
        else {},
        "crossovers": {
            str(kind): int(count) for kind, count in crossovers.kind.value_counts().items()
        },
    }
    corrections_report = finite_or_none(
        {
            "ledger": ledger,
            "height_response": {name: item.as_dict() for name, item in processed.responses.items()},
            "records": processed.summary,
        }
    )
    write_json(
        output_dir / f"{data_prefix}_Phase11_Radiometric_Corrections.json", corrections_report
    )
    levelling_report = finite_or_none({"lines": line_summary, "lag_test": timing, **report})
    write_json(output_dir / f"{data_prefix}_Phase11_Radiometric_Levelling.json", levelling_report)
    summary["records"] = processed.summary
    summary["lines"] = line_summary
    summary["lag_test"] = timing.get("all_blocks")
    summary["grids"] = {
        block: {
            quantity: entry.get("validation", {}).get("rms_standardised_error")
            if entry.get("gridded")
            else entry.get("reason")
            for quantity, entry in record.get("quantities", {}).items()
        }
        if record.get("gridded")
        else record.get("reason")
        for block, record in grids.blocks.items()
    }
    summary["sheets"] = [path.relative_to(output_dir).as_posix() for path in sheets]
    if inverted:
        summary["inversion"] = inverted["acceptance"]
    summary["levelling"] = {
        name: {"applied": entry.get("applied"), "verdict": entry.get("verdict")}
        for name, entry in report["quantities"].items()
    }
    summary["qualifications"] = _qualifications(report, grids_report) if grids.layers else []
    workbook = write_qaqc_workbook(
        output_dir,
        data_prefix,
        qaqc_tables(
            ingest=summary,
            inventory=inventory,
            operator=operator_payload,
            corrections=corrections_report,
            lines=survey,
            crossovers=crossovers,
            levelling=levelling_report,
            grids=grids_report,
        ),
    )
    summary["qaqc_workbook"] = workbook.name
    write_json(output_dir / f"{data_prefix}_Phase11_Radiometric_Ingest.json", summary)
    return summary
