"""Medusa mDOS gamma-ray recordings: decoding, the canonical contract, the onboard operator and ingest."""

import hashlib
import json
from pathlib import Path
from typing import cast

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.config import PathsConfig
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.radiometrics import fsa_operator, medusa_readers, normalization
from mining_pipeline.engine.run_context import RunContext
from mining_pipeline.engine.workflows.operations import resolve_operation
from tests.helpers.radiometrics import (
    CHANNELS,
    ENCRYPTED_CALIBRATION,
    START_MS,
    operator_tables,
    write_recording,
)

ARTSAT_RAW = Path(
    r"C:/MINING_PIPELINE_INPUTS/artsat/1. Geological Data Acquisition/5. Geophysics/"
    r"5.3 Gamma Radiometrics/5.3.1 Medusa MS-700/01. Raw Data Collection"
)


def test_reader_decodes_streams_and_counts_what_it_cannot(tmp_path):
    path = write_recording(
        tmp_path / "rec.json",
        truncate_last=True,
        extra_lines=('[{"eID":"UNKNOWN_1","vT":1,"v":{"x":1}}]',),
    )
    recording = medusa_readers.read_recording(path)

    assert {name: len(frame) for name, frame in recording.streams.items()} == {
        "spectra": 9,
        "analysis": 3,
        "gnss": 9,
        "laser": 9,
        "atmosphere": 9,
        "markers": 1,
    }
    assert (
        recording.calibration_sha256
        == hashlib.sha256(ENCRYPTED_CALIBRATION.encode("utf8")).hexdigest()
    )
    assert recording.system["MedusaID"] == "MS-700.TEST"
    # The NUL padding is removed and counted; the truncated last line is kept as unparsed.
    assert recording.nul_padding_bytes > 0
    assert recording.unparsed_lines == ((recording.line_count, recording.unparsed_lines[0][1]),)
    assert recording.unknown_streams == {"UNKNOWN_1": 1}
    laser = recording.sensor("laser")
    assert laser is not None
    assert laser.measures["lheight"]["measureHigh"] == 100


def test_empty_files_are_recordings_and_other_json_is_not(tmp_path):
    empty = tmp_path / "empty.json"
    empty.write_bytes(b"")
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"a": 1}), encoding="utf8")

    assert medusa_readers.read_recording(empty).is_empty
    assert medusa_readers.looks_like_recording(empty)
    assert medusa_readers.looks_like_recording(write_recording(tmp_path / "rec.json"))
    assert not medusa_readers.looks_like_recording(other)


def test_normalized_recording_flags_validity_and_links_analyses_to_spectra(tmp_path):
    laser = (25.0, -1.0, 100.0, 30.0, 31.0, 32.0, 33.0, 34.0, 35.0)
    data = normalization.normalize_recording(
        write_recording(tmp_path / "rec.json", laser=laser, truncate_last=True),
        cache_root=tmp_path / "cache",
    )

    spectra, analysis = data.frame("spectra"), data.frame("analysis")
    assert spectra.spectrum_valid.all()
    assert all(len(item) == CHANNELS for item in spectra.spectrum)
    # Each analysis sums three spectra, starting at the spectrum its own stamp names.
    first = spectra.set_index("unit_time_ms").line
    assert list(analysis.first_spectrum_line) == [
        first[START_MS],
        first[START_MS + 3000],
        first[START_MS + 6000],
    ]
    assert (analysis.first_spectrum_unit_time_ms == analysis.unit_time_ms).all()
    assert data.frame("gnss").fix_valid.tolist() == [False] + [True] * 8
    assert data.frame("laser").range_valid.tolist() == [True, False, False] + [True] * 6
    quality = data.metadata["quality"]
    assert quality["gps_minus_unit_clock_ms"]["median"] == 1300
    assert quality["analysis_unlinked"] == 0
    assert data.metadata["decoding"]["unparsed_before_last_line"] == 0
    assert len(data.metadata["decoding"]["unparsed_lines"]) == 1


def test_a_changed_declared_unit_is_refused(tmp_path):
    with pytest.raises(ValueError, match="K40 is declared in 'ppm'"):
        normalization.normalize_recording(
            write_recording(tmp_path / "rec.json", k40_unit="ppm"), cache_root=tmp_path / "cache"
        )


def test_scientific_contract_declares_reported_uncertainty_and_no_correction(tmp_path):
    data = normalization.normalize_recording(
        write_recording(tmp_path / "rec.json"), cache_root=tmp_path / "cache"
    )
    contract = normalization.scientific_contract(data)

    quantities = {item.name: item for item in contract.quantities}
    assert quantities["k40_activity"].unit == "Bq/kg"
    assert quantities["k40_activity"].uncertainty.kind == "reported"
    assert quantities["k40_activity"].uncertainty.field == "k40_sigma_bq_kg"
    assert contract.evidence_kind == "observation"
    assert contract.quality.decision_qualification == "diagnostic_only"
    assert any("No height" in item for item in contract.quality.limitations)
    assert {locator.table for locator in contract.original_record_locators} == set(
        medusa_readers.STREAMS
    )


def test_campaign_records_empty_files_and_repeated_copies(tmp_path):
    first = write_recording(tmp_path / "export_a" / "rec1.json")
    (tmp_path / "export_b").mkdir()
    (tmp_path / "export_b" / "rec1.json").write_bytes(first.read_bytes())
    (tmp_path / "export_b" / "empty.json").write_bytes(b"")
    write_recording(tmp_path / "export_b" / "rec2.json", seed=3)

    campaign = normalization.normalize_campaign([tmp_path], cache_root=tmp_path / "cache")

    statuses = sorted(row["status"] for row in campaign.inventory)
    assert statuses == ["duplicate", "empty file", "normalized", "normalized"]
    assert len(campaign.recordings) == 2


def test_operator_recovers_a_known_linear_analysis():
    tables, weights, intercept = operator_tables()

    fit = fsa_operator.fit_operator(tables, min_records=500)

    assert fit.status == "reproduced"
    assert np.allclose(fit.weights[:, :-1], weights, atol=1e-6)
    assert np.allclose(fit.weights[:, -1], intercept, atol=1e-6)
    for metrics in fit.metrics.values():
        assert metrics["test_r2"] > 0.999999
        assert metrics["reported_over_poisson_sigma_median"] == pytest.approx(1.0, abs=1e-6)
    name, frame = tables[0]
    counts = fsa_operator.stabilised_counts(frame.iloc[:1])[0]
    covariance = fit.covariance(counts, 2.99)
    assert np.sqrt(covariance[0, 0]) == pytest.approx(frame.k40_sigma_bq_kg.iloc[0], rel=1e-6)


def test_a_held_out_offset_fails_the_operator_r2_however_broad_the_sigmas():
    """RAD-02: the held-out R2 is one less the residual sum of squares over the observed spread,
    so a test half offset from the training half fails it, though the offset explains no variance
    away and broad sigmas keep the median residual small. The explained variance and the signed
    bias are reported beside it."""

    tables, _, _ = operator_tables()
    test_names = {name for index, (name, _frame) in enumerate(tables) if index % 2 == 1}
    observed = pd.concat([frame for name, frame in tables if name in test_names])
    offsets = {
        output: 0.5 * float(observed[output].std(ddof=0)) for output in fsa_operator.ONBOARD_OUTPUTS
    }
    shifted = []
    for name, frame in tables:
        frame = frame.copy()
        for output, sigma in fsa_operator.ONBOARD_OUTPUTS.items():
            frame[sigma] = 100.0 * offsets[output]
            if name in test_names:
                frame[output] += offsets[output]
        shifted.append((name, frame))

    fit = fsa_operator.fit_operator(shifted, min_records=500)

    assert fit.status == "not reproduced"
    for output, metrics in fit.metrics.items():
        assert metrics["test_r2"] == pytest.approx(0.75, abs=1e-6)
        assert metrics["test_explained_variance"] == pytest.approx(1.0, abs=1e-9)
        assert metrics["test_mean_bias"] == pytest.approx(offsets[output], rel=1e-6)
        assert metrics["median_abs_residual_over_sigma"] < 0.1

    # A test half equal to its prediction keeps R2 one, and a constant observed output has none.
    exact = fsa_operator.fit_operator(tables, min_records=500)
    assert all(
        metrics["test_mean_bias"] == pytest.approx(0.0, abs=1e-6)
        for metrics in exact.metrics.values()
    )
    constant = [(name, frame.assign(k40_bq_kg=7.0)) for name, frame in tables]
    assert np.isnan(
        fsa_operator.fit_operator(constant, min_records=500).metrics["k40_bq_kg"]["test_r2"]
    )


def test_operator_separates_a_reported_variance_floor_from_counting_noise():
    tables, _, _ = operator_tables()
    floors = {"k40_bq_kg": 600.0, "u238_bq_kg": 50.0, "th232_bq_kg": 30.0, "cs137_bq_kg": 0.0}
    # The reported sigma holds a constant variance beside the Poisson part, as the onboard U-238
    # and Th-232 sigmas of the 2026 Artsat survey do.
    padded = [
        (
            name,
            frame.assign(
                **{
                    sigma: np.sqrt(frame[sigma] ** 2 + floors[output])
                    for output, sigma in fsa_operator.ONBOARD_OUTPUTS.items()
                }
            ),
        )
        for name, frame in tables
    ]

    fit = fsa_operator.fit_operator(padded, min_records=500)

    for output, floor in floors.items():
        assert fit.variance_floor(output) == pytest.approx(floor, abs=1e-6 * max(floor, 1.0))
        assert fit.metrics[output]["reported_variance_scale"] == pytest.approx(1.0, rel=1e-6)
    plain = fsa_operator.fit_operator(tables, min_records=500)
    assert plain.variance_floor("k40_bq_kg") == pytest.approx(0.0, abs=1e-6)


def test_operator_with_too_few_records_is_not_judged():
    tables, _, _ = operator_tables(recordings=2, records=50)

    assert fsa_operator.fit_operator(tables, min_records=500).status == "insufficient data"


def test_radiometric_source_roots_come_from_the_configuration(tmp_path):
    paths = PathsConfig(
        raw_root=tmp_path,
        output_root=tmp_path,
        runs_root=tmp_path,
        phase11_radiometric_source=[tmp_path / "a", tmp_path / "b"],
    )
    assert paths.phase11_radiometric_source == [tmp_path / "a", tmp_path / "b"]


def test_radiometrics_operation_ingests_a_campaign(project):
    cfg, register, work = project
    source = work / "medusa"
    write_recording(source / "export" / "rec1.json")
    write_recording(source / "export" / "rec2.json", seed=5)
    (source / "export" / "empty.json").write_bytes(b"")
    boundary = work / "boundary.gpkg"
    gpd.GeoDataFrame(geometry=[box(92.4, 46.1, 92.6, 46.2)], crs=4326).to_file(  # ty: ignore[no-matching-overload]
        boundary
    )
    spec = work / "radiometrics.json"
    spec.write_text(
        json.dumps({"inputs": {"source_roots": [str(source)], "boundary": str(boundary)}}),
        encoding="utf8",
    )
    operation = resolve_operation("radiometrics.process", spec)
    operation.bind_context(cfg, register)
    ctx = RunContext(cfg, register, run_id="radiometrics-test")

    result = operation.run(ctx)

    output = ctx.phase_dir("11") / "scientific"
    prefix = cfg.data_prefix
    ingest = json.loads((output / f"{prefix}_Phase11_Radiometric_Ingest.json").read_text("utf8"))
    assert ingest["files_by_status"] == {"normalized": 2, "empty file": 1}
    assert ingest["spectra"] == 18 and ingest["analyses"] == 6
    assert ingest["segments"]["S01"]["operator"] == "insufficient data"
    recordings = pd.read_csv(output / f"{prefix}_Phase11_Radiometric_Recordings.csv")
    normalized = recordings[recordings.status == "normalized"]
    assert normalized.fixes_inside_boundary_share.eq(1.0).all()
    assert (output / "normalized" / "rec1" / "scientific_contract.json").is_file()
    table = pd.read_parquet(output / f"{prefix}_Phase11_Radiometric_Records.parquet")
    assert len(table) == 6 and {"accepted", "qc_failed", "k_pct", "k_pct_sigma"} <= set(
        table.columns
    )
    assert (output / f"{prefix}_Phase11_Radiometric_Records.gpkg").is_file()
    ledger = json.loads(
        (output / f"{prefix}_Phase11_Radiometric_Corrections.json").read_text("utf8")
    )["ledger"]
    assert [item["step"] for item in ledger][:4] == [
        "timing and lag",
        "live time",
        "energy calibration",
        "noise reduction",
    ]
    # A hovering synthetic campaign has no line records, so nothing is accepted or normalised.
    assert ingest["records"]["accepted"] == 0
    # Nothing is gridded without line records, so no map sheet is drawn.
    assert ingest["sheets"] == []
    levelling = json.loads(
        (output / f"{prefix}_Phase11_Radiometric_Levelling.json").read_text("utf8")
    )
    assert levelling["lines"]["lines"] == 0 and levelling["lag_test"]["blocks"] == {}
    assert (output / f"{prefix}_Phase11_Radiometric_Lines.gpkg").is_file()
    assert {"line_id", "k_pct_levelled", "level_offset_k"} <= set(table.columns)
    assert cast(dict, result.facts["result"])["recordings"] == 2
    assert all(item.decision is Decision.PASS for item in operation.qaqc(ctx).items)


@pytest.mark.skipif(
    not ARTSAT_RAW.is_dir(), reason="Artsat MS-700 recordings are not on this machine"
)
def test_artsat_recordings_decode_as_the_audit_found(tmp_path):
    exports = {
        "20260912T0739172026_09_12_Artsat.json": (
            "MS-700.0050_2026_09_12_Artsat_2026-09-14T05_07_09.477Z",
            1491,
            478,
            0,
        ),
        "20260921T0424272026_09_20_Artsat.json": (
            "MS-700.0050_2026_09_20_Artsat_2026-09-23T04_32_24.887Z",
            1462,
            462,
            1,
        ),
    }
    for name, (export, spectra, analyses, unparsed) in exports.items():
        data = normalization.normalize_recording(
            ARTSAT_RAW / export / name, cache_root=tmp_path / "cache"
        )
        assert len(data.tables["spectra"]) == spectra
        assert len(data.tables["analysis"]) == analyses
        assert len(data.metadata["decoding"]["unparsed_lines"]) == unparsed
        assert data.metadata["decoding"]["unparsed_before_last_line"] == 0
        assert data.metadata["quality"]["analysis_unlinked"] == 0
        assert data.metadata["identity"]["calibration_file"] == (
            "ms-700.0050_3x6csi_28-07-26_kuthcs.a2320"
        )
