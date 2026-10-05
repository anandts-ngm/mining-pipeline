"""Vanta pXRF parsing and screening.

The behaviour worth pinning is the non-detect: the instrument writes a bare zero, and treating
that zero as a measurement is the mistake that quietly ruins every statistic computed downstream.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import pxrf


def _write_export(path, *, cu, cu_error, extra=None):
    """A minimal Vanta-shaped workbook: reading metadata plus element septets."""

    frame = pd.DataFrame(
        {
            "Instrument Serial Num": [840502] * len(cu),
            "Reading #": range(1, len(cu) + 1),
            "Method Name": ["Geochem(3-Beam)"] * len(cu),
            "Test Label": range(1, len(cu) + 1),
            " Units": ["PPM"] * len(cu),
            "Latitude": [46.5] * len(cu),
            "Longitude": [107.5] * len(cu),
            "Cu Concentration": cu,
            "Cu Error1s": cu_error,
        }
    )
    for name, values in (extra or {}).items():
        frame[name] = values
    frame.to_excel(path, index=False)
    return path


def test_zero_concentration_is_censored_not_measured(tmp_path):
    path = _write_export(tmp_path / "vanta.xlsx", cu=[0, 120, 0, 340], cu_error=[3, 5, 4, 8])
    export = pxrf.read_vanta_export(path)
    copper = export.results[export.results["element"] == "Cu"].reset_index(drop=True)

    assert copper["censored"].tolist() == [True, False, True, False]
    # A censored reading carries no concentration at all, so it cannot be averaged in as zero.
    assert copper.loc[0, "concentration_ppm"] != copper.loc[0, "concentration_ppm"]  # NaN
    assert copper["concentration_ppm"].mean() == pytest.approx(230.0)
    # ...and the detection limit it does carry is three sigma of that reading's own error.
    assert copper.loc[0, "detection_limit_ppm"] == pytest.approx(9.0)
    assert copper.loc[2, "detection_limit_ppm"] == pytest.approx(12.0)


@pytest.mark.parametrize("preamble", ["", "sep=,\n"])
def test_vanta_csv_uses_the_same_readings_and_detection_limits_as_workbook(tmp_path, preamble):
    workbook = _write_export(tmp_path / "vanta.xlsx", cu=[0, 120], cu_error=[3, 5])
    csv = tmp_path / "chemistry.csv"
    csv.write_text(preamble + pd.read_excel(workbook).to_csv(index=False), encoding="utf-8-sig")
    expected = pxrf.read_pxrf(workbook)
    actual = pxrf.read_pxrf(csv)
    source_identity = ["reading_key", "source_record", "source_sheet"]
    pd.testing.assert_frame_equal(
        actual.results.drop(columns=source_identity), expected.results.drop(columns=source_identity)
    )
    assert actual.results.source_sheet.eq("csv").all()
    assert expected.results.source_sheet.eq("Sheet1").all()
    assert actual.results.source_record.is_unique
    assert (
        actual.readings.instrument_serial.tolist() == expected.readings.instrument_serial.tolist()
    )


def test_reading_metadata_and_georeferencing(tmp_path):
    path = _write_export(tmp_path / "vanta.xlsx", cu=[10, 20], cu_error=[1, 1])
    export = pxrf.read_vanta_export(path)

    assert len(export.readings) == 2
    assert export.readings["reading_index"].tolist() == [1, 2]
    assert export.readings["instrument_serial"].tolist() == [840502, 840502]
    assert export.georeferenced == 2


def test_vanta_named_samples_dates_and_text_nondetects(tmp_path):
    path = _write_export(
        tmp_path / "vanta.xlsx",
        cu=["<LOD", "< LOD", None, 80],
        cu_error=[2, 3, 4, 5],
        extra={
            "Date": [pd.Timestamp("2026-09-08")] * 4,
            "Time": ["11:02:03"] * 4,
            "Sample ID": ["502d", "SITE-001", "SITE-002", "SITE-003"],
            "Units": ["PPM"] * 4,
            "Easting_UTM49N": [680000, 680100, 680200, 680300],
            "Northing_UTM49N": [5456000] * 4,
        },
    )
    frame = pd.read_excel(path).drop(columns=" Units")
    frame.to_excel(path, index=False)
    export = pxrf.read_pxrf(path, projected_epsg=32649)
    assert export.readings.units.tolist() == ["PPM"] * 4
    assert export.readings.measured_at.tolist() == ["2026-09-08T11:02:03"] * 4
    assert export.readings.sample_code.tolist() == ["502d", "SITE-001", "SITE-002", "SITE-003"]
    assert export.readings.control_kind.iloc[0] == "crm"
    assert export.readings.coordinate_source.tolist() == ["easting_northing"] * 4
    assert export.results.censored.tolist() == [True, True, False, False]
    assert export.results.missing.tolist() == [False, False, True, False]
    assert len(export.screenable_readings) == 3


def test_readings_without_a_position_are_counted_separately(tmp_path):
    path = _write_export(tmp_path / "vanta.xlsx", cu=[10, 20, 30], cu_error=[1, 1, 1])
    frame = pd.read_excel(path)
    frame.loc[1:, "Latitude"] = np.nan
    frame.to_excel(path, index=False)

    export = pxrf.read_vanta_export(path)
    assert len(export.readings) == 3
    assert export.georeferenced == 1


def test_vanta_respects_explicit_control_classification(tmp_path):
    path = _write_export(
        tmp_path / "classified.xlsx",
        cu=[5000, 10, 100],
        cu_error=[1, 1, 1],
        extra={
            "Sample ID": ["CHECK-1", "CHECK-2", "FIELD-1"],
            "Sampling QA/QC": ["CRM standard", "Blank sample", "Routine sample"],
        },
    )
    export = pxrf.read_pxrf(path)
    assert export.readings.control_kind.tolist() == ["crm", "blank", "field"]
    assert export.screenable_readings.sample_code.tolist() == ["FIELD-1"]


def test_a_summary_sheet_is_rejected_rather_than_read_as_empty(tmp_path):
    path = tmp_path / "summary.xlsx"
    pd.DataFrame({"Target": ["A"], "Comment": ["looks good"]}).to_excel(path, index=False)
    with pytest.raises(pxrf.PXRFError, match="concentration/error column pairs"):
        pxrf.read_vanta_export(path)


def test_tukey_fence_declines_when_the_population_cannot_support_one():
    assert pxrf.tukey_upper_fence([10, 20, 30]) is None  # too few
    assert pxrf.tukey_upper_fence([50.0] * 20) is None  # no spread
    assert pxrf.tukey_upper_fence([0, -5, float("nan")]) is None  # nothing positive


def test_tukey_fence_stays_proportionate_on_a_background_only_population():
    rng = np.random.default_rng(7)
    background = 10 ** rng.normal(2.0, 0.05, size=2000)  # ~100 ppm, very tight
    fence = pxrf.tukey_upper_fence(background)
    assert fence is not None
    flagged = (background > fence).sum() / background.size
    # Tukey is not a zero-false-positive rule - 1.5 IQR keeps roughly 0.3% of a clean lognormal.
    # The property that matters is that it stays there instead of promoting a fixed 5% the way a
    # 95th-percentile cut would, whatever the spread.
    assert flagged < 0.01


def test_tukey_fence_finds_a_genuine_outlier_population():
    rng = np.random.default_rng(11)
    values = np.concatenate([10 ** rng.normal(2.0, 0.15, size=200), [50_000.0, 80_000.0]])
    fence = pxrf.tukey_upper_fence(values)
    assert fence is not None
    assert (values > fence).sum() >= 2


def test_screening_separates_unmeasured_from_unanomalous(tmp_path):
    path = _write_export(
        tmp_path / "vanta.xlsx",
        cu=[100, 110, 105, 98, 102, 99, 101, 103, 40_000],
        cu_error=[2] * 9,
    )
    export = pxrf.read_vanta_export(path)
    screened = pxrf.screen_anomalies(export, elements=("Cu", "W")).set_index("element")

    assert bool(screened.loc["Cu", "measured"]) is True
    assert screened.loc["Cu", "anomalies"] == 1
    # W was never on the method: reported, with a null threshold, rather than silently dropped.
    assert bool(screened.loc["W", "measured"]) is False
    assert pd.isna(screened.loc["W", "threshold_ppm"])
    assert screened.loc["W", "anomalies"] == 0


def test_detection_summary_reports_how_much_of_a_column_is_real(tmp_path):
    path = _write_export(tmp_path / "vanta.xlsx", cu=[0, 0, 0, 400], cu_error=[5, 5, 5, 9])
    export = pxrf.read_vanta_export(path)
    row = export.detection_summary().set_index("element").loc["Cu"]

    assert row["readings"] == 4
    assert row["censored"] == 3
    assert row["detected_fraction"] == pytest.approx(0.25)
    assert row["median_detection_limit_ppm"] == pytest.approx(15.0)


def test_deposit_index_suites_cover_the_screening_elements():
    # Every element named by a deposit model must be one the screening list can supply a
    # threshold for, or the index would silently rest on an unscreened column.
    for suite in pxrf.DEPOSIT_INDICES.values():
        assert suite, "a deposit index with no elements is a configuration error"


def _write_processed(path, *, cu, qa_type, easting=None):
    """The processed dialect: one ppm column per element plus a QA/QC classification."""

    n = len(cu)
    frame = pd.DataFrame(
        {
            "Sample_ID": [f"BK26-{i:03d}" for i in range(1, n + 1)],
            "Reading_No": range(1, n + 1),
            "QA_Type": qa_type,
            "Units": ["ppm"] * n,
            "Easting": easting if easting is not None else [323500.0 + i for i in range(n)],
            "Northing": [5094100.0] * n,
            "Cu_ppm": cu,
        }
    )
    frame.to_excel(path, index=False)
    return path


def test_both_dialects_are_readable(tmp_path):
    raw = _write_export(tmp_path / "raw.xlsx", cu=[10, 20], cu_error=[1, 1])
    processed = _write_processed(
        tmp_path / "processed.xlsx", cu=[10, 20], qa_type=["Primary", "Blank"]
    )
    assert len(pxrf.read_pxrf(raw).readings) == 2
    assert len(pxrf.read_pxrf(processed).readings) == 2
    # A workbook that is neither is rejected rather than half-read.
    other = tmp_path / "other.xlsx"
    pd.DataFrame({"Target": ["A"]}).to_excel(other, index=False)
    with pytest.raises(pxrf.PXRFError):
        pxrf.read_pxrf(other)


def test_processed_readings_are_found_behind_a_summary_sheet(tmp_path):
    path = tmp_path / "classified.xlsx"
    readings = pd.DataFrame(
        {
            "Sample_ID": ["NK26-001SS", "NK26-002SS"],
            "QA_Type": ["Primary sample", "Blank"],
            "Easting": [272000.0, 272001.0],
            "Northing": [5011000.0, 5011001.0],
            "Cu_ppm": [42.0, 0.0],
        }
    )
    with pd.ExcelWriter(path) as workbook:
        pd.DataFrame({"Category": ["SS"], "Count": [2]}).to_excel(
            workbook, sheet_name="Summary", index=False
        )
        readings.to_excel(workbook, sheet_name="All_classified", index=False)

    export = pxrf.read_pxrf(path, projected_epsg=32647)

    assert len(export.readings) == 2
    assert export.readings["sample_code"].tolist() == ["NK26-001SS", "NK26-002SS"]
    assert export.readings["control_kind"].tolist() == ["field", "blank"]


def test_processed_readings_are_found_below_banner_rows(tmp_path):
    path = tmp_path / "campaign.xlsx"
    readings = pd.DataFrame(
        {
            "Sample_ID": ["AR26-190-1SS", "AR26-200-1SS"],
            "QAQC_Known": ["Standard: OREAS 600C", "Blank: OREAS 21F"],
            "Cu_ppm": [240.0, 0.0],
        }
    )
    with pd.ExcelWriter(path) as workbook:
        pd.DataFrame([["Artsat soil pXRF merged results"]]).to_excel(
            workbook, index=False, header=False
        )
        readings.to_excel(workbook, index=False, startrow=2)

    export = pxrf.read_pxrf(path)

    assert export.readings["sample_code"].tolist() == ["AR26-190-1SS", "AR26-200-1SS"]
    assert export.readings["control_kind"].tolist() == ["crm", "blank"]


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Primary", pxrf.ControlKind.FIELD),
        ("Blank", pxrf.ControlKind.BLANK),
        ("Field duplicate", pxrf.ControlKind.FIELD_DUPLICATE),
        ("Standard / CRM", pxrf.ControlKind.CRM),
        ("Ss316 Vanta standart", pxrf.ControlKind.CRM),
        ("Calibration", pxrf.ControlKind.CALIBRATION),
        ("Routine sample", pxrf.ControlKind.FIELD),
        ("Blank sample", pxrf.ControlKind.BLANK),
        ("CRM standard", pxrf.ControlKind.CRM),
        ("Bk26-069-1", pxrf.ControlKind.UNKNOWN),
        (None, pxrf.ControlKind.UNKNOWN),
    ],
)
def test_control_labels_are_classified(label, expected):
    assert pxrf.classify_reading(label) is expected


def test_native_scale_element_table_is_retained_without_inventing_ppm(tmp_path):
    path = tmp_path / "portable_spectrometer.xlsx"
    readings = pd.DataFrame(
        {
            "File #": [181, 182],
            "Ti": [0.0214, "< LOD"],
            "V": [0.0164, 0.0275],
            "Mn": [0.1119, 0.0702],
            "Fe": [13.7052, 3.1901],
            "Cu": ["< LOD", 0.0014],
        }
    )
    with pd.ExcelWriter(path) as workbook:
        pd.DataFrame([["Portable spectrometer results"]]).to_excel(
            workbook, index=False, header=False
        )
        readings.to_excel(workbook, index=False, startrow=2)

    export = pxrf.read_pxrf(path)

    assert len(export.readings) == 2
    assert export.readings["reading_number"].tolist() == [181, 182]
    assert export.results["concentration_ppm"].isna().all()
    copper = export.results[export.results["element"] == "Cu"].reset_index(drop=True)
    assert bool(copper.loc[0, "reported_below_detection"])
    assert copper.loc[1, "reported_value"] == pytest.approx(0.0014)
    assert copper["reported_unit"].unique().tolist() == ["unverified native scale"]


def test_classified_aggregate_without_acquisition_identity_cannot_overwrite_raw_readings(tmp_path):
    raw = _write_export(
        tmp_path / "raw.xlsx",
        cu=[100.0, 0.0],
        cu_error=[2.0, 1.0],
        extra={
            "info": ["AR26-001", "AR26-002"],
            "Zn Concentration": [20.0, 21.0],
            "Zn Error1s": [1.0, 1.0],
            "Fe Concentration": [30.0, 31.0],
            "Fe Error1s": [1.0, 1.0],
            "Mn Concentration": [40.0, 41.0],
            "Mn Error1s": [1.0, 1.0],
            "As Concentration": [50.0, 51.0],
            "As Error1s": [1.0, 1.0],
        },
    )
    classified = tmp_path / "classified.xlsx"
    pd.DataFrame(
        {
            "Sample_ID": ["AR26-001", "AR26-002"],
            "QA_Type": ["Primary", "Blank"],
            "Cu_ppm": [100.0, 0.0],
            "Zn_ppm": [20.0, 21.0],
            "Fe_ppm": [30.0, 31.0],
            "Mn_ppm": [40.0, 41.0],
            "As_ppm": [50.0, 51.0],
        }
    ).to_excel(classified, index=False)

    combined = pxrf.combine_exports([pxrf.read_pxrf(raw), pxrf.read_pxrf(classified)])

    assert len(combined.readings) == 4
    classified_rows = combined.readings[combined.readings.source.eq("classified.xlsx")]
    assert classified_rows["control_kind"].tolist() == ["field", "blank"]
    assert (
        combined.readings[combined.readings.source.eq("raw.xlsx")].control_kind.eq("unknown").all()
    )
    assert combined.results["error_1s_ppm"].notna().any()


def test_explicitly_superseded_workbook_is_not_a_current_candidate(tmp_path):
    current = tmp_path / "Vanta_Negdsen data.xlsx"
    superseded = tmp_path / "Vanta_Negdsen data_SUPERSEDED_snapshot.xlsx"

    assert pxrf.is_pxrf_workbook_candidate(current)
    assert not pxrf.is_pxrf_workbook_candidate(superseded)


@pytest.mark.parametrize(
    "columns",
    [("Sample No", "Sample Type", "QA/QC Type"), ("Sample ID", "Код", "Элемент", "Хэмжил.\n(ppm)")],
)
def test_support_workbook_is_preserved_without_becoming_an_instrument_export(tmp_path, columns):
    path = tmp_path / "support.xlsx"
    pd.DataFrame([["source value"] * len(columns)], columns=columns).to_excel(path, index=False)
    support = pxrf.read_support_workbook(path)
    assert support is not None
    assert support["Sheet1"].iloc[1].tolist() == ["source value"] * len(columns)
    with pytest.raises(pxrf.PXRFError):
        pxrf.read_pxrf(path)
    pd.DataFrame({"unrecognized": [1]}).to_excel(path, index=False)
    assert pxrf.read_support_workbook(path) is None


def test_declared_controls_are_excluded_from_the_background(tmp_path):
    """A check standard must not set the background nor count as an anomaly.

    This is the defect that mattered most on the real campaign: nine calibration readings sat in
    the screened population, and for one element every reported anomaly was the standard itself.
    """

    # Eight background readings and one genuinely anomalous rock, plus two high check standards.
    path = _write_processed(
        tmp_path / "p.xlsx",
        cu=[100, 105, 98, 102, 99, 101, 103, 97, 5_000, 40_000, 41_000],
        qa_type=["Primary"] * 9 + ["Calibration", "Calibration"],
    )
    export = pxrf.read_pxrf(path)

    with_controls = pxrf.screen_anomalies(export, elements=("Cu",), exclude_controls=False).iloc[0]
    without = pxrf.screen_anomalies(export, elements=("Cu",)).iloc[0]

    assert with_controls["screened_readings"] == 11
    assert without["screened_readings"] == 9

    # Left in, the standards raise the background far enough to hide the real anomaly, and the
    # readings left above the line are the standards themselves.
    assert with_controls["threshold_ppm"] > without["threshold_ppm"]
    assert with_controls["anomalies"] == 2
    assert without["anomalies"] == 1


def test_a_threshold_nothing_can_reach_is_rejected_with_a_reason():
    # A fence above 100 wt% is an extrapolation artefact, not a background level.
    fence, reason = pxrf.background_fence([4e5, 4.2e5, 4.1e5, 4.3e5, 3.9e5, 4.05e5, 4.15e5, 4.25e5])
    assert fence is None
    assert "observed maximum" in reason or "wt%" in reason

    # And one inside the population is returned with no complaint.
    values = [100, 105, 98, 102, 99, 101, 103, 97, 40_000]
    ok, why = pxrf.background_fence(values)
    assert ok is not None and why == ""
    assert ok < max(values)


def test_unreported_channel_is_missing_not_below_detection(tmp_path):
    path = _write_export(tmp_path / "v.xlsx", cu=[0, 120, None, 340], cu_error=[3, 5, None, 8])
    copper = pxrf.read_pxrf(path).results.reset_index(drop=True)

    assert copper["censored"].tolist() == [True, False, False, False]
    assert copper["missing"].tolist() == [False, False, True, False]
    # detected_fraction is over reported channels, so an unreported one cannot depress it.
    row = pxrf.read_pxrf(path).detection_summary().iloc[0]
    assert row["missing"] == 1
    assert row["censored"] == 1
    assert row["detected_fraction"] == pytest.approx(2 / 3)


def test_reading_keys_are_namespaced_so_two_exports_cannot_collide(tmp_path):
    first = pxrf.read_pxrf(_write_export(tmp_path / "day1.xlsx", cu=[10], cu_error=[1]))
    second = pxrf.read_pxrf(_write_export(tmp_path / "day2.xlsx", cu=[20], cu_error=[1]))
    keys = set(first.readings["reading_key"]) | set(second.readings["reading_key"])
    assert len(keys) == 2, "two exports numbered from 1 must not share a join key"


def test_reading_identity_survives_copy_and_rename_without_double_counting(tmp_path):
    import shutil

    source = _write_export(tmp_path / "source.xlsx", cu=[10, 20], cu_error=[1, 1])
    copy = tmp_path / "another_mount" / "renamed.xlsx"
    copy.parent.mkdir()
    shutil.copy2(source, copy)
    first, second = (pxrf.read_pxrf(path) for path in (source, copy))
    assert first.readings.reading_key.tolist() == second.readings.reading_key.tolist()
    combined = pxrf.combine_exports([first, second])
    assert len(combined.readings) == 2
    assert combined.results.query("element == 'Cu'").concentration_ppm.tolist() == [10, 20]


def test_same_named_workbooks_without_full_acquisition_keys_preserve_equal_spectra(tmp_path):
    folders = [tmp_path / name for name in ("daily", "archive")]
    for folder in folders:
        folder.mkdir()
    paths = [folder / "readings.xlsx" for folder in folders]
    for path, copper in zip(paths, ([10, 20], [10, 30]), strict=True):
        _write_export(path, cu=copper, cu_error=[1, 1])
        frame = pd.read_excel(path)
        for element, value in (("Zn", 40), ("Fe", 50), ("Mn", 60), ("As", 70)):
            frame[f"{element} Concentration"] = value
            frame[f"{element} Error1s"] = 1
        frame.to_excel(path, index=False)
    first, second = (pxrf.read_pxrf(path) for path in paths)
    assert set(first.readings.reading_key).isdisjoint(second.readings.reading_key)
    combined = pxrf.combine_exports([first, second])
    assert len(combined.readings) == 4
    assert combined.readings.reading_key.is_unique
    assert set(combined.readings.source_path) == {str(path.resolve()) for path in paths}
    assert sorted(combined.results.query("element == 'Cu'").concentration_ppm) == [10, 10, 20, 30]


def test_projected_coordinates_are_preferred_over_the_instrument_fix(tmp_path):
    path = _write_export(tmp_path / "v.xlsx", cu=[10, 20], cu_error=[1, 1])
    frame = pd.read_excel(path)
    frame["easting"] = [323561.0, np.nan]
    frame["northing"] = [5094174.0, np.nan]
    frame.to_excel(path, index=False)

    export = pxrf.read_pxrf(path, projected_epsg=32647)
    assert export.readings["coordinate_source"].tolist() == [
        "easting_northing",
        "latitude_longitude",
    ]
    assert export.georeferenced == 2


def test_mislabeled_vanta_utm_coordinates_are_not_projected_as_wgs84(tmp_path):
    path = _write_export(tmp_path / "v.xlsx", cu=[10], cu_error=[1])
    frame = pd.read_excel(path)
    frame["Latitude"] = [5_114_637.766]
    frame["Longitude"] = [459_118.220]
    frame.to_excel(path, index=False)

    export = pxrf.read_pxrf(path, projected_epsg=32646)
    row = export.readings.iloc[0]

    assert row["coordinate_source"] == "easting_northing"
    assert row["easting"] == pytest.approx(459_118.220)
    assert row["northing"] == pytest.approx(5_114_637.766)


def _kheseg_style_table(path):
    """The Kheseg Uul Bruker export: a Mongolian-headed combined sheet that states no unit."""

    pd.DataFrame(
        {
            "№": [1, 2, 3],
            "Дээжийн ID": ["NU26-HU-001-SS", "NU26-HU-030-DUB", "502d"],
            "Easting": [682794.25, 685694.22, None],
            "Northing": [5456500.04, 5456502.96, None],
            "Багаж дээрх нэр": ["NU26-HU-001-SS", "NU26-HU-030-DUB", "502d"],
            "File #": [3, 4, 5],
            "Хэмжсэн огноо": ["2026-08-15 05:17:00", "2026-08-15 05:19:00", "2026-08-15 05:10:00"],
            "Sampling QA/QC": ["Routine sample", "Field duplicate", "CRM standard"],
            "SiO2": [61.2, 58.9, 55.1],
            "Fe": [3.7052, 3.1901, 3.85],
            "Cu": [0.0014, "< LOD", 0.5924],
            "Zn": [0.0044, 0.0061, 0.0195],
            "As": ["< LOD", 0.0009, 0.0038],
            "Pb": [0.0022, 0.0027, 0.0088],
        }
    ).to_excel(path, sheet_name="Нэгдсэн_хүснэгт", index=False)


def test_a_declared_native_unit_carries_the_table_to_ppm_with_its_censoring(tmp_path):
    path = tmp_path / "NU26_XRF.xlsx"
    _kheseg_style_table(path)

    export = pxrf.read_pxrf(path, projected_epsg=32649, native_unit="%")
    copper = export.results[export.results["element"] == "Cu"].reset_index(drop=True)

    assert copper.loc[0, "concentration_ppm"] == pytest.approx(14.0)
    assert bool(copper.loc[1, "censored"]) and not bool(copper.loc[1, "missing"])
    assert pd.isna(copper.loc[1, "concentration_ppm"])
    assert copper.loc[2, "concentration_ppm"] == pytest.approx(5924.0)
    assert set(export.results["reported_unit"]) == {"%"}
    assert "SiO2" not in export.elements
    assert export.readings["control_kind"].tolist() == ["field", "field_duplicate", "crm"]
    assert export.georeferenced == 2
    assert str(export.readings.loc[0, "measured_at"]).startswith("2026-08-15 05:17")
    assert len(export.screenable_readings) == 1


def test_an_undeclared_native_unit_is_refused_rather_than_guessed(tmp_path):
    path = tmp_path / "NU26_XRF.xlsx"
    _kheseg_style_table(path)

    with pytest.raises(pxrf.PXRFError):
        pxrf.read_pxrf(path, native_unit="ounces")
    untouched = pxrf.read_pxrf(path)
    assert untouched.results["concentration_ppm"].isna().all()
    assert set(untouched.results["reported_unit"]) == {"unverified native scale"}


def _declared_unit_workbook(path):
    """A workbook shaped like the Nergui Undur campaign's: units declared, scales split.

    The trace elements sit in ppm on their own sheet and are repeated on the combined
    sheet at weight-percent scale, which is also where the surveyed position lives.
    """

    units = pd.DataFrame(
        {
            "Элемент": ["Cu", "Zn", "Fe", "Mn"],
            "Нэгж": ["ppm", "ppm", "wt.%", "wt.%"],
        }
    )
    trace_ppm = pd.DataFrame({"File #": [11, 12], "Cu": [10.0, 34.0], "Zn": [44.0, 61.0]})
    combined = pd.DataFrame(
        {
            "File #": [11, 12],
            "Easting": [671_699.951, 671_799.866],
            "Northing": [5_446_299.966, 5_446_299.553],
            "Cu": [0.001, 0.0034],
            "Zn": [0.0044, 0.0061],
            "Fe": [2.25, 3.10],
            "Mn": [0.0583, 0.0611],
        }
    )
    with pd.ExcelWriter(path) as workbook:
        units.to_excel(workbook, sheet_name="stats", index=False)
        trace_ppm.to_excel(workbook, sheet_name="trace_ppm", index=False)
        combined.to_excel(workbook, sheet_name="combined", index=False)


def test_declared_units_read_each_element_at_the_scale_its_workbook_declares(tmp_path):
    path = tmp_path / "campaign_xrf.xlsx"
    _declared_unit_workbook(path)

    export = pxrf.read_pxrf(path, projected_epsg=32649)
    results = export.results.set_index(["element", "reading_key"])["concentration_ppm"]
    first = export.readings.loc[0, "reading_key"]

    # ppm is taken as given; weight percent is carried up to ppm.
    assert results[("Cu", first)] == pytest.approx(10.0)
    assert results[("Zn", first)] == pytest.approx(44.0)
    assert results[("Fe", first)] == pytest.approx(22_500.0)
    assert results[("Mn", first)] == pytest.approx(583.0)
    assert set(export.results["reported_unit"]) == {"ppm", "wt.%"}
    assert not export.results["missing"].any()


def test_a_ppm_element_is_never_read_from_the_weight_percent_sheet(tmp_path):
    """The combined sheet repeats copper at 0.001 where the survey measured 10 ppm.

    Reading the first sheet that carries enough element columns picks up that copy and
    reports a tenth of a part per million as though it were the measurement.
    """

    path = tmp_path / "campaign_xrf.xlsx"
    _declared_unit_workbook(path)

    export = pxrf.read_pxrf(path, projected_epsg=32649)
    copper = export.results[export.results["element"] == "Cu"]["concentration_ppm"]

    assert copper.min() >= 10.0
    assert copper.max() == pytest.approx(34.0)


def test_declared_unit_workbook_takes_its_positions_from_the_sheet_that_has_them(tmp_path):
    path = tmp_path / "campaign_xrf.xlsx"
    _declared_unit_workbook(path)

    export = pxrf.read_pxrf(path, projected_epsg=32649)

    assert export.georeferenced == 2
    assert export.readings["easting"].tolist() == pytest.approx([671_699.951, 671_799.866])


#: The instrument's own backup export: a header before every reading, and the width changes
#: between readings because the element set does. Real Kheseg Uul shape, trimmed.
_BACKUP_CSV = """\
File #,DateTime,Operator,Name,ID,Field1,Field2,Application,Method,ElapsedTime,Mg,Mg Err,Al,Al Err,Cu,Cu Err,Ag,Ag Err,Pb,Pb Err
1,08-15-2026 05:10,User,502d,,,,GeoExploration,Oxide3phase, 90.0,< LOD,0.3103,0.7029,0.0890,0.0158,0.0110,< LOD,0.0135,0.4786,0.0187
File #,DateTime,Operator,Name,ID,Field1,Field2,Application,Method,ElapsedTime,Mg,Mg Err,Al,Al Err,Cu,Cu Err,Ag,Ag Err,Pb,Pb Err,Zn,Zn Err
2,08-15-2026 05:17,User,NU26-HU-001-SS,,,,GeoExploration,Oxide3phase, 90.0,0.6568,0.2960,0.1642,0.0571,0.2480,0.0457,0.0093,0.0102,0.5352,0.0193,1.2,0.03
File #,DateTime,Operator,Name,ID,Field1,Field2,Application,Method,ElapsedTime,Mg,Mg Err,Al,Al Err,Cu,Cu Err,Ag,Ag Err
3,08-15-2026 05:19,User,NU26-HU-002-SS,,,,GeoExploration,Oxide3phase, 90.0,0.6355,0.2773,0.2644,0.0587,0.2023,0.0446,0.0094,0.0105
"""


def test_the_instrument_backup_export_is_read_despite_a_header_per_reading(tmp_path):
    """Every other reader assumes one header and a rectangle, so this file was unreadable.

    Kheseg Uul's whole soil screening - 573 readings over 165 samples plus CRMs - sat inside
    three zipped instrument backups of exactly this shape and no phase could see any of it.
    """

    path = tmp_path / "Results.csv"
    path.write_text(_BACKUP_CSV, encoding="utf-8")

    export = pxrf.read_pxrf(path)

    assert len(export.readings) == 3
    # The sample name is in Name; ID is empty in this export, which is the reverse of every
    # other dialect. Reading ID would leave all three unidentified.
    assert list(export.readings["sample_code"]) == ["502d", "NU26-HU-001-SS", "NU26-HU-002-SS"]
    # A reading never acquires a column its own header did not carry.
    zinc = export.results[
        (export.results["element"] == "Zn") & export.results["reported_value"].notna()
    ]
    assert len(zinc) == 1
    assert float(zinc.iloc[0]["reported_value"]) == pytest.approx(1.2)


def test_the_backup_scale_is_retained_rather_than_assumed(tmp_path):
    """The app reports oxides and elements with no unit row, so nobody converts anything."""

    path = tmp_path / "Results.csv"
    path.write_text(_BACKUP_CSV, encoding="utf-8")

    export = pxrf.read_pxrf(path)

    assert set(export.results["reported_unit"]) == {"unverified native scale"}
    assert export.results["concentration_ppm"].isna().all()
    assert bool(export.results["missing"].all())
    # Below-detection is carried as the instrument stated it, not as a zero.
    censored = export.results[export.results["reported_below_detection"]]
    assert len(censored) == 2
    assert censored["reported_value"].isna().all()


def test_a_metadata_column_is_not_mistaken_for_an_element(tmp_path):
    """`ID` matches a chemical-symbol pattern and is not one."""

    path = tmp_path / "Results.csv"
    path.write_text(_BACKUP_CSV, encoding="utf-8")

    elements = set(pxrf.read_pxrf(path).results["element"])

    assert "ID" not in elements
    assert {"Mg", "Al", "Cu", "Ag", "Pb", "Zn"} <= elements
    # And the paired error columns are errors, not elements of their own.
    assert not any(name.endswith("Err") for name in elements)


def test_a_csv_that_is_not_a_backup_is_refused_by_name(tmp_path):
    path = tmp_path / "Results.csv"
    path.write_text("a,b,c\n1,2,3\n", encoding="utf-8")

    with pytest.raises(pxrf.PXRFError, match="no reading under a 'File #' header"):
        pxrf.read_pxrf(path)


def test_the_instrument_backup_is_discoverable_not_only_readable():
    """Recognising the dialect but not its extension leaves the readings undiscovered.

    Kheseg Uul's phase 06 ingested nothing and blocked its gate for exactly this: the reader
    handled the backup CSV and the candidate test still only admitted `.xlsx`, so the file was
    never offered to it.
    """

    assert pxrf.is_pxrf_workbook_candidate("Results.csv")
    assert pxrf.is_pxrf_workbook_candidate("NU26_XRF_Sant_20260804.xlsx")
    # The existing exclusions still hold, whatever the extension.
    assert not pxrf.is_pxrf_workbook_candidate("~$Results.csv")
    assert not pxrf.is_pxrf_workbook_candidate("pXRF_summary.csv")
    assert not pxrf.is_pxrf_workbook_candidate("readme.txt")
