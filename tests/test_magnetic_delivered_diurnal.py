"""The contractor's diurnal correction, read from a delivered processing table, set beside the
campaign's own base records: the QA check that would have named Nudengiin Khar's 24 and 26
August 2025, whose base records kept the day before in their headers."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics import acquisition, corrections, delivered_diurnal
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from tests.helpers.magnetics import GSM19W_V7_HEADER

EPSG = 32647
DATUM = 58_750.0
DAY1 = datetime(2025, 8, 23, tzinfo=UTC)
DAY2 = DAY1 + timedelta(days=1)
#: The NGM table's header, its misspelt corrected field included.
NGM_HEADER = "Easting\t        Northing\tTMI_raw\t      TMI_diurnal_coreected\tElevation"


def _shape(kind: str):
    """Distinct diurnal variations, so one record's field cannot pass for another's."""

    return {
        "a": lambda s: 6.0 * np.sin(s / 1_100.0),
        "b": lambda s: -5.0 * np.cos(s / 800.0) + s / 900.0,
        "c": lambda s: 8.0 * np.sin(s / 600.0 + 1.0),
    }[kind]


def _record(name: str, start: datetime, minutes: int, kind: str, level: float):
    times = pd.date_range(start, periods=minutes * 12 + 1, freq="5s")
    elapsed = (times - times[0]).total_seconds().to_numpy(float)
    return pd.DataFrame(
        {"timestamp_utc": times, "mag_nt": level + _shape(kind)(elapsed), "base_source": name}
    )


def _merged(*records):
    return pd.concat(records, ignore_index=True).sort_values("timestamp_utc", ignore_index=True)


def _walk(start: datetime, count: int, easting: float, line: str):
    index = np.arange(count, dtype=float)
    return pd.DataFrame(
        {
            "timestamp_utc": pd.date_range(start, periods=count, freq="s"),
            "easting_m": np.round(easting + 0.3 * np.sin(index / 7.0), 2),
            "northing_m": np.round(5_010_000.0 + 1.3 * index, 2),
            "mag_nt": np.round(58_400.0 + 40.0 * np.sin(index / 60.0), 2),
            "line_id": line,
        }
    )


def _campaign(readings, base):
    """The readings as the campaign corrected them with ``base``."""

    corrected, _metrics = corrections.apply_optional_base_correction(
        readings.assign(platform_corrected_nt=readings["mag_nt"]),
        base,
        CampaignSettings(target_epsg=EPSG),
    )
    return corrected


def _contractor_rows(readings, record, *, datum: float = DATUM):
    """The contractor's rows for ``readings``: raw + (datum - base) with ``record``, the base
    record the contractor used, at each reading's own time."""

    seconds = corrections.epoch_seconds(readings["timestamp_utc"])
    base = np.interp(
        seconds, corrections.epoch_seconds(record["timestamp_utc"]), record["mag_nt"].to_numpy()
    )
    return pd.DataFrame(
        {
            "x": readings["easting_m"].to_numpy(float),
            "y": readings["northing_m"].to_numpy(float),
            "raw": readings["mag_nt"].to_numpy(float),
            "corrected": readings["mag_nt"].to_numpy(float) + datum - base,
        }
    )


def _write_ngm(path: Path, rows, *, header: str = NGM_HEADER, separator: str = "\t") -> Path:
    lines = [header]
    lines += [
        separator.join((f"{r.x:.2f}", f"{r.y:.2f}", f"{r.raw:.2f}", f"{r.corrected:.2f}", "1500"))
        for r in rows.itertuples()
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _compare(tables, readings, base, **settings):
    return delivered_diurnal.compare_delivered_diurnal(
        tables, [readings], base, CampaignSettings(target_epsg=EPSG, **settings)
    )


def _days(comparison) -> dict[str, dict]:
    return {row["day"]: row for row in comparison.days}


def test_a_contractor_correction_made_with_the_campaign_s_own_records_agrees_every_day(tmp_path):
    a = _record("base_0823.txt", DAY1.replace(hour=1), 120, "a", 58_657.0)
    b = _record("base_0824.txt", DAY2.replace(hour=1), 120, "b", 58_664.0)
    walked = [
        _walk(DAY1.replace(hour=1, minute=10), 3_000, 279_100.0, "GROUND-L001"),
        _walk(DAY2.replace(hour=1, minute=10), 3_000, 279_200.0, "GROUND-L002"),
    ]
    readings = _campaign(pd.concat(walked, ignore_index=True), _merged(a, b))
    table = _write_ngm(
        tmp_path / "NGM_Magnetic_TMI.txt",
        pd.concat(
            [_contractor_rows(walked[0], a), _contractor_rows(walked[1], b)], ignore_index=True
        ),
    )

    comparison = _compare([table], readings, _merged(a, b))

    days = _days(comparison)
    assert sorted(days) == ["2025-08-23", "2025-08-24"]
    for day, record in (("2025-08-23", "base_0823.txt"), ("2025-08-24", "base_0824.txt")):
        row = days[day]
        assert row["status"] == delivered_diurnal.AGREES and not row["flagged"]
        assert row["campaign_record"] == row["best_record"] == record
        assert row["best_record_shift_days"] == 0
        assert row["matched"] == row["readings"] == 3_000
        assert row["campaign_record_median_nt"] <= 0.01
        assert row["campaign_record_p90_nt"] <= 0.01
        assert row["datum_nt"] == DATUM and row["datum_model"] == "constant"
    assert comparison.checks == {
        "delivered_diurnal_correction_compared": True,
        "delivered_diurnal_correction_agrees": True,
    }
    metrics = comparison.metrics
    assert metrics["delivered_diurnal_readings_matched"] == 6_000
    assert metrics["delivered_diurnal_matched_fraction"] == 1.0
    assert metrics["delivered_diurnal_datum"] == "constant"
    assert metrics["delivered_diurnal_datum_nt"] == DATUM
    assert metrics["delivered_diurnal_days_agreeing"] == 2
    assert json.loads(metrics["delivered_diurnal_days_flagged"]) == []
    (record,) = comparison.tables
    assert record["status"] == "compared" and record["matched_rows"] == 6_000
    assert "corrected=TMI_diurnal_coreected (recognised)" in record["columns"]
    assert comparison.read_paths == (table,)


def test_a_record_the_campaign_placed_a_day_early_is_named_for_the_day_it_corrects(tmp_path):
    """The contractor corrected 24 August with base_0824.txt; its header kept the 23rd, so the
    campaign placed it a day early and corrected the 24th with another station's record. The
    check names the 24th, the record that matches and the day it belongs on."""

    a = _record("base_0823.txt", DAY1.replace(hour=1), 120, "a", 58_657.0)
    true_b = _record("base_0824.txt", DAY2.replace(hour=5), 120, "b", 58_664.0)
    placed_b = true_b.assign(timestamp_utc=true_b["timestamp_utc"] - pd.Timedelta(days=1))
    other = _record("base_other.txt", DAY2.replace(hour=4, minute=50), 130, "c", 58_900.0)
    campaign_base = _merged(a, placed_b, other)
    walked = [
        _walk(DAY1.replace(hour=1, minute=10), 3_000, 279_100.0, "GROUND-L001"),
        _walk(DAY2.replace(hour=5, minute=10), 3_000, 279_200.0, "GROUND-L002"),
    ]
    readings = _campaign(pd.concat(walked, ignore_index=True), campaign_base)
    table = _write_ngm(
        tmp_path / "NGM_Magnetic_TMI.txt",
        pd.concat(
            [_contractor_rows(walked[0], a), _contractor_rows(walked[1], true_b)],
            ignore_index=True,
        ),
    )

    comparison = _compare([table], readings, campaign_base)

    days = _days(comparison)
    assert days["2025-08-23"]["status"] == delivered_diurnal.AGREES
    stale = days["2025-08-24"]
    assert stale["flagged"] and stale["status"] == delivered_diurnal.OTHER_RECORD
    assert stale["campaign_record"] == "base_other.txt"
    assert stale["best_record"] == "base_0824.txt"
    assert stale["best_record_shift_days"] == 1
    assert stale["best_record_campaign_day"] == "2025-08-23"
    assert stale["best_median_nt"] <= 0.01
    assert stale["campaign_record_median_nt"] > 1.0
    assert "base_0824.txt" in stale["finding"]
    assert "1 day after the day the campaign placed it on (2025-08-23)" in stale["finding"]
    assert "the campaign used base_other.txt" in stale["finding"]
    assert stale["datum_nt"] == DATUM
    assert comparison.checks["delivered_diurnal_correction_agrees"] is False
    assert json.loads(comparison.metrics["delivered_diurnal_days_flagged"]) == [
        "2025-08-24 (base_0824.txt)"
    ]


def test_records_colliding_on_a_header_day_are_named_for_the_day_they_correct(tmp_path):
    """Nudengiin Khar without its declaration: base_0824.txt kept the 23rd in its header and
    collides with base_0823.txt there, which stops a campaign, and nothing corrects the 24th.
    Judged with every record as its header places it, the check names the 24th and its record."""

    a = _record("base_0823.txt", DAY1.replace(hour=1), 120, "a", 58_657.0)
    true_b = _record("base_0824.txt", DAY2.replace(hour=1), 120, "b", 58_664.0)
    placed_b = true_b.assign(timestamp_utc=true_b["timestamp_utc"] - pd.Timedelta(days=1))
    walked = [
        _walk(DAY1.replace(hour=1, minute=10), 3_000, 279_100.0, "GROUND-L001"),
        _walk(DAY2.replace(hour=1, minute=10), 3_000, 279_200.0, "GROUND-L002"),
    ]
    readings = _campaign(pd.concat(walked, ignore_index=True), _merged(a))
    table = _write_ngm(
        tmp_path / "NGM_Magnetic_TMI.txt",
        pd.concat(
            [_contractor_rows(walked[0], a), _contractor_rows(walked[1], true_b)],
            ignore_index=True,
        ),
    )

    comparison = delivered_diurnal.compare_delivered_diurnal(
        [table],
        [readings],
        _merged(a),
        CampaignSettings(target_epsg=EPSG),
        base_records=_merged(a, placed_b),
    )

    days = _days(comparison)
    assert days["2025-08-23"]["status"] == delivered_diurnal.AGREES
    stale = days["2025-08-24"]
    assert stale["flagged"] and stale["campaign_record"] == "none"
    assert (stale["best_record"], stale["best_record_shift_days"]) == ("base_0824.txt", 1)
    assert stale["best_median_nt"] <= 0.01
    assert "the campaign corrected these readings with no base record" in stale["finding"]


def test_readings_left_in_a_base_gap_are_judged_against_the_day_s_record(tmp_path):
    """A base record that lost ten minutes to garbled transfers holds too few unbroken stretches
    of that width to test a bridge across it (``corrections.BRIDGE_MIN_CUTS``), so the campaign
    leaves the readings in the gap uncorrected; the contractor interpolated across it. Those
    readings are judged against the record the campaign used that day, not matched to a quiet
    record of another day whose free datum absorbs the level."""

    a = _record("base_0823.txt", DAY1.replace(hour=1), 120, "a", 58_657.0)
    gap = a["timestamp_utc"].between(
        DAY1.replace(hour=1, minute=40), DAY1.replace(hour=1, minute=50)
    )
    a = a.loc[~gap].reset_index(drop=True)
    quiet = _record("base_0824.txt", DAY2.replace(hour=1), 120, "a", 58_700.0)
    quiet = quiet.assign(mag_nt=58_700.0 + 0.01 * np.arange(len(quiet)) % 0.2)
    walked = _walk(DAY1.replace(hour=1, minute=10), 3_000, 279_100.0, "GROUND-L001")
    readings = _campaign(walked, _merged(a, quiet))
    left = readings["diurnal_corrected_nt"].isna()
    assert 580 < left.sum() < 620
    table = _write_ngm(tmp_path / "NGM_Magnetic_TMI.txt", _contractor_rows(walked, a))

    comparison = _compare([table], readings, _merged(a, quiet))

    rows = {row["campaign_record"]: row for row in comparison.days}
    assert set(rows) == {"base_0823.txt", "none"}
    uncorrected = rows["none"]
    assert uncorrected["status"] == delivered_diurnal.AGREES and not uncorrected["flagged"]
    assert uncorrected["best_record"] == "base_0823.txt" and uncorrected["best_median_nt"] <= 0.01
    assert "left these readings uncorrected" in uncorrected["finding"]
    assert rows["base_0823.txt"]["status"] == delivered_diurnal.AGREES
    assert comparison.metrics["delivered_diurnal_datum_nt"] == DATUM
    assert comparison.checks["delivered_diurnal_correction_agrees"] is True


def test_a_table_that_matches_no_reading_is_reported_and_stops_nothing(tmp_path):
    a = _record("base_0823.txt", DAY1.replace(hour=1), 120, "a", 58_657.0)
    walked = _walk(DAY1.replace(hour=1, minute=10), 3_000, 279_100.0, "GROUND-L001")
    readings = _campaign(walked, _merged(a))
    elsewhere = _contractor_rows(walked, a).assign(x=lambda rows: rows["x"] + 100.0)
    table = _write_ngm(tmp_path / "NGM_Magnetic_TMI.txt", elsewhere)

    comparison = _compare([table], readings, _merged(a))

    (row,) = comparison.days
    assert row["status"] == delivered_diurnal.TOO_FEW and not row["flagged"]
    assert row["matched"] == 0 and row["best_record"] is None
    assert comparison.checks == {"delivered_diurnal_correction_compared": False}
    assert comparison.metrics["delivered_diurnal_readings_matched"] == 0
    assert comparison.metrics["delivered_diurnal_matched_fraction"] == 0.0
    assert comparison.metrics["delivered_diurnal_datum"] == "not determined"
    (record,) = comparison.tables
    assert record["status"] == "compared" and record["usable_rows"] == 3_000
    assert record["matched_rows"] == 0


def test_columns_are_taken_by_declaration_or_by_names_that_say_what_they_hold(tmp_path):
    a = _record("base_0823.txt", DAY1.replace(hour=1), 120, "a", 58_657.0)
    walked = _walk(DAY1.replace(hour=1, minute=10), 600, 279_100.0, "GROUND-L001")
    readings = _campaign(walked, _merged(a))
    rows = _contractor_rows(walked, a)
    whole = _write_ngm(tmp_path / "NGM_Magnetic_TMI.txt", rows)
    part = _write_ngm(
        tmp_path / "NGM_Magnetic_TMI_Part1.csv",
        rows.iloc[:200],
        header="X;Y;TMI_raw;TMI_diurnal_corrected;Elevation",
        separator=";",
    )
    coded = _write_ngm(
        tmp_path / "coded_Magnetic_TMI.csv",
        rows,
        header="E,N,F0,F1,H",
        separator=",",
    )
    levelled = _write_ngm(
        tmp_path / "levelled_Magnetic_TMI.csv",
        rows,
        header="X,Y,TMI_raw,TMI_final,H",
        separator=",",
    )

    comparison = _compare([whole, part, coded, levelled], readings, _merged(a))

    by_name = {record["table"]: record for record in comparison.tables}
    assert by_name[whole.name]["matched_rows"] == 600
    # The part repeats rows of the whole table, so it adds no row and no match of its own.
    assert by_name[part.name]["repeated_rows"] == 200
    assert by_name[part.name]["matched_rows"] == 0
    assert "corrected=TMI_diurnal_corrected (recognised)" in by_name[part.name]["columns"]
    assert by_name[coded.name]["status"] == (
        "not compared: no column names a raw field and a diurnal-corrected field and a position"
    )
    # A corrected field whose name does not say the diurnal correction was applied is not taken.
    assert by_name[levelled.name]["status"] == (
        "not compared: no column names a diurnal-corrected field"
    )
    assert set(comparison.read_paths) == {whole, part}

    declared = _compare(
        [coded],
        readings,
        _merged(a),
        delivered_table_columns={
            "easting": "E",
            "northing": "N",
            "raw": ["TMI_raw", "F0"],
            "corrected": "F1",
        },
    )
    (record,) = declared.tables
    assert record["status"] == "compared" and record["matched_rows"] == 600
    assert "raw=F0 (declared)" in record["columns"]
    assert declared.checks["delivered_diurnal_correction_agrees"] is True

    with pytest.raises(MagneticCampaignError, match="unknown role 'tmi'"):
        CampaignSettings(target_epsg=EPSG, delivered_table_columns={"tmi": "TMI_raw"})
    with pytest.raises(MagneticCampaignError, match="gives raw no column name"):
        CampaignSettings(target_epsg=EPSG, delivered_table_columns={"raw": []})


def test_a_table_s_times_and_lines_tell_apart_readings_at_one_place(tmp_path):
    """A walker standing still repeats a position and a field; only the table's times say which
    row is whose. A row on another of the table's lines is a different pass over the spot."""

    a = _record("base_0823.txt", DAY1.replace(hour=1), 120, "a", 58_657.0)
    walked = _walk(DAY1.replace(hour=1, minute=10), 300, 279_100.0, "GROUND-L001")
    still = walked.iloc[[100]].assign(
        timestamp_utc=walked["timestamp_utc"].iloc[100] + pd.Timedelta(seconds=600)
    )
    walked = pd.concat([walked, still], ignore_index=True)
    readings = _campaign(walked, _merged(a))
    rows = _contractor_rows(walked, a)
    stamps = walked["timestamp_utc"].dt.strftime("%Y-%m-%dT%H:%M:%SZ").to_numpy()
    index = np.arange(len(rows))
    lines = np.where((index < 280) | (index == 300), "L100", "L200")

    def write(name: str, with_time: bool):
        header = "X,Y,TMI_raw,TMI_diurnal_corrected,Line" + (",Timestamp_UTC" if with_time else "")
        body = [
            f"{r.x:.2f},{r.y:.2f},{r.raw:.2f},{r.corrected:.2f},{line}"
            + (f",{stamp}" if with_time else "")
            for r, line, stamp in zip(rows.itertuples(), lines, stamps, strict=True)
        ]
        path = tmp_path / name
        path.write_text("\n".join([header, *body]) + "\n", encoding="utf-8")
        return path

    without_time = _compare([write("a_Magnetic_TMI.csv", False)], readings, _merged(a))
    with_time = _compare([write("b_Magnetic_TMI.csv", True)], readings, _merged(a))

    # 20 rows of the line lie on the table's second line; without times the two readings at one
    # place are neither's.
    assert without_time.metrics["delivered_diurnal_readings_matched"] == 301 - 20 - 2
    assert without_time.metrics["delivered_diurnal_readings_ambiguous"] == 22
    assert with_time.metrics["delivered_diurnal_readings_matched"] == 301 - 20
    (record,) = with_time.tables
    assert record["time"] == "Timestamp_UTC, taken as UTC"
    assert record["line"].startswith("Line")
    # Rows without a time could match nothing if times decided, so a table without them turns
    # times off for every table, and the table with times says so.
    mixed = _compare(
        [write("c_Magnetic_TMI.csv", True), write("d_Magnetic_TMI.csv", False)],
        readings,
        _merged(a),
    )
    assert mixed.tables[0]["time"].endswith("not used, since another table has no times")
    assert mixed.metrics["delivered_diurnal_readings_matched"] > 0


GSM_BASE_HEADER = (
    "/Gem Systems GSM-19T 1104708 v7.0 4 X 2023 M t-e2.v7 \n"
    "/ID 1 file {number}survey.b   {day} XI 25\n"
    "/datum  58750.00\n"
    "/time nT sq \n"
)


def _write_walking(path: Path, *, easting: float, start: datetime, day: int, north: bool):
    northings = np.arange(4_945_000.0, 4_946_000.0 + 1.4, 1.4)
    if not north:
        northings = northings[::-1]
    rows = []
    moment = start
    for index, northing in enumerate(northings):
        field = 58_400.0 + 50.0 * math.exp(-((northing - 4_945_500.0) ** 2) / 20_000.0)
        field += 0.05 * math.sin(index / 3.0)
        rows.append(
            f"{easting:010.2f}  {northing:010.2f}  {1765:06d}  {field:.2f} 99  000000.00 10 S "
            f"{moment:%H%M%S}.0  0  0"
        )
        moment += timedelta(seconds=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    header = GSM19W_V7_HEADER.replace("02 XI 25", f"{day:02d} XI 25")
    path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return moment


def _write_gsm_base(path: Path, *, start: datetime, end: datetime, header_day: int, kind: str):
    rows, moment = [], start
    while moment <= end:
        field = 58_660.0 + float(_shape(kind)((moment - start).total_seconds()))
        rows.append(f"{moment:%H%M%S}.0  {field:.2f} 99 ")
        moment += timedelta(seconds=5)
    path.parent.mkdir(parents=True, exist_ok=True)
    header = GSM_BASE_HEADER.format(number=f"{header_day:02d}", day=f"{header_day:02d}")
    path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")


@pytest.fixture
def stale_header_survey(tmp_path: Path) -> Path:
    """Two days walked; the second day's base record kept the first day in its header, at times
    of day the first day's record does not reach, so the campaign runs and leaves the second
    day uncorrected unless the record's day is declared."""

    raw = tmp_path / "Raw Data"
    first, second = datetime(2025, 11, 2, tzinfo=UTC), datetime(2025, 11, 3, tzinfo=UTC)
    rows = []
    for day, start, hour, eastings in (
        (2, first, 1, (560_000.0, 560_100.0, 560_200.0)),
        (3, second, 5, (560_300.0, 560_400.0, 560_500.0)),
    ):
        moment = start.replace(hour=hour)
        for index, easting in enumerate(eastings):
            path = raw / "Original Survey Raw" / f"{day:02d}" / f"Walk_{index}_{day:02d}.txt"
            moment = _write_walking(
                path, easting=easting, start=moment, day=day, north=index % 2 == 0
            )
            moment += timedelta(seconds=90)
        base = raw / "Base Station" / f"base_11{day:02d}.txt"
        _write_gsm_base(
            base,
            start=start.replace(hour=hour) - timedelta(minutes=10),
            end=moment + timedelta(minutes=10),
            header_day=2,
            kind="a" if day == 2 else "b",
        )
        # The contractor dated the record correctly, so its correction uses the true day.
        record = corrections.parse_base_files(
            (base,),
            CampaignSettings(
                target_epsg=EPSG,
                base_record_dates={base.name: f"2025-11-{day:02d}"},
                base_record_dates_basis="the walking records of that day",
            ),
        )
        for path in sorted((raw / "Original Survey Raw" / f"{day:02d}").glob("*.txt")):
            from mining_pipeline.core.magnetics.ground import _parse_gsm_walking_file

            readings = _parse_gsm_walking_file(path)
            rows.append(_contractor_rows(readings, record))
    _write_ngm(raw / "NGM_XV-000000_Magnetic_TMI.txt", pd.concat(rows, ignore_index=True))
    return raw


def _run(root: Path, output: Path, **settings):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.magnetics import process_campaign

    return process_campaign(
        source_root=root,
        output_dir=output,
        cache_root=output.parent / "cache",
        project_name="Stale header",
        data_prefix="STALE",
        target_epsg=EPSG,
        boundary=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            geometry=[box(559_800.0, 4_944_800.0, 560_700.0, 4_946_200.0)], crs=f"EPSG:{EPSG}"
        ),
        dem_path=None,
        run_id="diurnal-check",
        settings=CampaignSettings(
            target_epsg=EPSG, inversion_mode="off", scene_geology=False, **settings
        ),
    )


def test_the_campaign_names_the_day_a_stale_header_moved_and_agrees_once_it_is_declared(
    stale_header_survey, tmp_path
):
    import geopandas as gpd
    import openpyxl
    import rasterio

    undeclared = _run(stale_header_survey, tmp_path / "undeclared")
    declared = _run(
        stale_header_survey,
        tmp_path / "declared",
        base_record_dates={"base_1103.txt": "2025-11-03"},
        base_record_dates_basis="the walking records of 3 November",
    )

    manifest = json.loads(undeclared.manifest.read_text(encoding="utf-8"))
    days = {row["day"]: row for row in manifest["delivered_diurnal_check"]["days"]}
    assert days["2025-11-02"]["status"] == delivered_diurnal.AGREES
    moved = days["2025-11-03"]
    assert moved["flagged"] and moved["campaign_record"] == "none"
    assert moved["best_record"] == "base_1103.txt" and moved["best_record_shift_days"] == 1
    assert manifest["checks"]["delivered_diurnal_correction_agrees"] is False
    assert json.loads(undeclared.metrics["delivered_diurnal_days_flagged"]) == [
        "2025-11-03 (base_1103.txt)"
    ]

    manifest = json.loads(declared.manifest.read_text(encoding="utf-8"))
    check = manifest["delivered_diurnal_check"]
    assert [row["status"] for row in check["days"]] == [delivered_diurnal.AGREES] * 2
    assert [row["campaign_record"] for row in check["days"]] == ["base_1102.txt", "base_1103.txt"]
    assert check["summary"]["delivered_diurnal_datum_nt"] == DATUM
    assert check["summary"]["delivered_diurnal_matched_fraction"] == 1.0
    assert manifest["checks"]["delivered_diurnal_correction_agrees"] is True

    # The table stays unread for processing; its provenance row names the check that read it.
    (table,) = [row for row in manifest["sources"] if row["source_file"].endswith("_TMI.txt")]
    assert table["role"] == "not read"
    assert table["not_read_reason"] == acquisition.NOT_READ_PROCESSED
    assert table["read_for_qa"] == delivered_diurnal.QA_READ
    workbook = next(path for path in declared.outputs if path.name.endswith("_QAQC_v01.xlsx"))
    sheets = openpyxl.load_workbook(workbook, read_only=True).sheetnames
    assert {"diurnal_check_days", "diurnal_check_tables"} <= set(sheets)

    # Without the table the run's readings and grids are the same: the check changes nothing.
    (stale_header_survey / "NGM_XV-000000_Magnetic_TMI.txt").unlink()
    plain = _run(
        stale_header_survey,
        tmp_path / "plain",
        base_record_dates={"base_1103.txt": "2025-11-03"},
        base_record_dates_basis="the walking records of 3 November",
    )
    assert "delivered_diurnal_readings" not in plain.metrics
    assert "delivered_diurnal_check" not in json.loads(plain.manifest.read_text(encoding="utf-8"))
    columns = ["line_id", "mag_nt", "diurnal_corrected_nt", "tmi_anomaly_nt"]
    pd.testing.assert_frame_equal(
        gpd.read_file(declared.geopackage, layer="magnetic_observations_10hz")[columns],
        gpd.read_file(plain.geopackage, layer="magnetic_observations_10hz")[columns],
    )
    for ours, theirs in zip(declared.rasters, plain.rasters, strict=True):
        with rasterio.open(ours) as left, rasterio.open(theirs) as right:
            np.testing.assert_array_equal(left.read(), right.read())
