"""Core pXRF readings stand for the core around them, whatever spacing each file was read at."""

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from mining_pipeline.core.drilling import hole_analyses, hole_evidence
from mining_pipeline.core.drilling.core_pxrf import read_core_pxrf
from mining_pipeline.core.drilling.register_readers import sample_depth
from mining_pipeline.core.geochemistry import pxrf_readers


def _export(depths, *, below=()):
    keys = [f"r{index}" for index in range(len(depths))]
    readings = pd.DataFrame(
        {
            "reading_key": keys,
            "control_kind": "field",
            "sample_code": [f"NU26-ZHDH2601-{depth:g}" for depth in depths],
            "instrument_serial": "801119",
        }
    )
    results = pd.DataFrame(
        {
            "reading_key": keys,
            "element": "Mo",
            "missing": False,
            "censored": [depth in below for depth in depths],
            "concentration_ppm": [50.0] * len(depths),
            "detection_limit_ppm": [400.0] * len(depths),
        }
    )
    return SimpleNamespace(source=Path("export.csv"), readings=readings, results=results)


def _recent(**changes):
    return {
        "hole_id": "ZHDH2601",
        "pxrf_id_token": "2601",
        "pxrf_source": "2026 core pXRF",
        "pxrf_maximum_spacing_m": 1.0,
        "core_pxrf": ["sparse.csv", "dense.csv"],
        "pxrf_elements": {"Mo": {"unit": "%", "factor": 0.0001, "reliability": 0.35}},
        **changes,
    }


def _analyses(recents, notes=None):
    core = read_core_pxrf(
        recents,
        resolve=Path,
        notes=[] if notes is None else notes,
        sample_depth=sample_depth,
        scale=None,
    )
    return hole_analyses.core_pxrf_analyses(core, recents)


def test_a_dense_re_read_and_sparse_readings_tile_the_core_and_keep_their_limits(monkeypatch):
    exports = {
        "sparse.csv": _export([66.0, 67.0, 68.0, 69.0], below=(67.0,)),
        "dense.csv": _export([66.8, 67.0, 67.2]),
    }
    monkeypatch.setattr(pxrf_readers, "read_vanta_export", lambda path, **_: exports[path.name])
    rows = _analyses([_recent()])
    table = hole_analyses.point_supported(pd.DataFrame(rows), {"ZHDH2601": 1.0})
    # Given its core, a reading carries every column a historical analysis does, and its own.
    assert set(hole_analyses.READING_COLUMNS) <= set(table.columns)
    table = table.sort_values(["from_m", "to_m"])
    # Each stretch begins where the one above ends: nothing overlaps, so nothing is withheld.
    assert table.from_m.iloc[1:].tolist() == pytest.approx(table.to_m.iloc[:-1].tolist())
    # The top reading reaches as far up as it reaches down, to halfway to 66.8 m.
    assert (table.from_m.min(), table.to_m.max()) == pytest.approx((65.6, 69.5))
    # Both files read 67.0 m; the two readings share the core between 66.9 and 67.1 m.
    at_67 = table[table.depth_m == 67.0]
    assert at_67.source_file.tolist() == ["sparse.csv", "dense.csv"]
    assert at_67[["from_m", "to_m"]].to_numpy().ravel().tolist() == pytest.approx(
        [66.9, 67.0, 67.0, 67.1]
    )
    censored = table[table.censored]
    assert censored.value.tolist() == [0.0] and censored.detection_limit.tolist() == [0.04]


def test_repeat_shots_at_one_depth_are_composited_with_their_neighbours(monkeypatch):
    # Three shots at 181.4 m share its core in thirds, and the last third ends one unit in the
    # last place past where the 182.4 m reading's core begins. That is two stretches touching,
    # not a sample recorded over another: all six readings enter the composites.
    exports = {"sparse.csv": _export([180.4, 181.4, 181.4, 181.4, 182.4, 183.4])}
    monkeypatch.setattr(pxrf_readers, "read_vanta_export", lambda path, **_: exports[path.name])
    rows = pd.DataFrame(_analyses([_recent(core_pxrf=["sparse.csv"])]))
    table = hole_analyses.point_supported(rows, {"ZHDH2601": 1.0}).sort_values("from_m")
    assert (table.to_m.to_numpy()[:-1] > table.from_m.to_numpy()[1:]).any()
    reasons = hole_analyses.withheld_analyses(table)
    assert reasons.eq("").all() and hole_analyses.withheld_counts(reasons) == {}
    composites = hole_analyses.censored_composites(table, length_m=1.0, minimum_coverage=0.5)
    assert composites[["from_m", "to_m"]].to_numpy().tolist() == [
        [180.0, 181.0],
        [181.0, 182.0],
        [182.0, 183.0],
        [183.0, 184.0],
    ]
    assert composites.value_coverage.tolist() == pytest.approx([1.0, 1.0, 1.0, 0.9])


def test_a_reading_below_the_bottom_of_the_hole_is_set_aside_before_the_core_is_shared(
    monkeypatch,
):
    from mining_pipeline.core.drilling.drillholes import beyond_recorded_depth

    exports = {"sparse.csv": _export([66.0, 67.0, 68.0, 69.0, 69.8])}
    monkeypatch.setattr(pxrf_readers, "read_vanta_export", lambda path, **_: exports[path.name])
    rows = pd.DataFrame(_analyses([_recent(core_pxrf=["sparse.csv"])]))
    reasons = beyond_recorded_depth(rows, {"ZHDH2601": 69.0}, point_column="depth_m")
    assert reasons.tolist()[:4] == [""] * 4
    assert reasons.iloc[4] == "read at 69.8 m, below the hole's recorded depth of 69 m"
    table = hole_analyses.point_supported(rows[reasons.eq("")], {"ZHDH2601": 1.0})
    # The last kept reading reaches as far down as it reaches up, not halfway to 69.8 m.
    assert table.to_m.max() == pytest.approx(69.5)


def test_a_specification_still_giving_one_support_per_reading_is_refused(monkeypatch):
    monkeypatch.setattr(pxrf_readers, "read_vanta_export", lambda path, **_: _export([1.0]))
    with pytest.raises(ValueError, match="pxrf_maximum_spacing_m"):
        _analyses([_recent(pxrf_support_m=0.5)])


def test_a_consolidated_workbook_adds_only_the_core_its_declared_window_covers(tmp_path):
    # A field team's consolidated workbook opens on a summary sheet and repeats readings that
    # the separate exports already hold. Read from its readings sheet within a depth window, it
    # adds only the core no other listed file read.
    # The third shot at 2.1 m reads no iron: it missed the core, so its 9 % Mo is not a grade.
    readings = pd.DataFrame(
        {
            "Instrument Serial Num": [801119] * 5,
            "Reading #": [1, 2, 3, 4, 5],
            "Units": ["PPM"] * 5,
            "Sample ID": [f"ZHDH2601-{depth:05.1f}" for depth in (1.1, 2.1, 2.1, 66.1, 67.1)],
            "Mo Concentration": [120.0, 130.0, 90000.0, 900.0, 910.0],
            "Mo Error1s": [10.0, 10.0, 28000.0, 10.0, 10.0],
            "Fe Concentration": [15000.0, 16000.0, "<LOD", 17000.0, 18000.0],
            "Fe Error1s": [100.0] * 5,
        }
    )
    consolidated = tmp_path / "consolidated.xlsx"
    with pd.ExcelWriter(consolidated) as writer:
        pd.DataFrame({"summary": ["0-377 m"]}).to_excel(writer, sheet_name="Summary", index=False)
        readings.to_excel(writer, sheet_name="Readings", index=False)
    separate = tmp_path / "separate.xlsx"
    readings.iloc[3:].to_excel(separate, index=False)
    window = {"path": str(consolidated), "sheet": "Readings", "depth_range_m": [0, 66]}
    notes = []
    rows = pd.DataFrame(
        _analyses([_recent(core_pxrf=[str(separate), window], pxrf_rock_element="Fe")], notes)
    )
    assert sorted(zip(rows.depth_m, rows.source_file, strict=True)) == [
        (1.1, "consolidated.xlsx"),
        (2.1, "consolidated.xlsx"),
        (66.1, "separate.xlsx"),
        (67.1, "separate.xlsx"),
    ]
    assert rows.value.max() == pytest.approx(0.091)
    assert notes == [
        "ZHDH2601 core pXRF consolidated.xlsx: 1 shot(s) without Fe above detection left out at 2.1 m"
    ]
    with pytest.raises(pxrf_readers.PXRFError, match="no sheet 'Vanta'"):
        pxrf_readers.read_vanta_export(consolidated, sheet="Vanta")


def test_a_core_pxrf_object_with_an_unknown_key_or_an_empty_window_is_refused():
    with pytest.raises(ValueError, match="takes path, sheet and"):
        hole_evidence.core_pxrf_sources(_recent(core_pxrf=[{"path": "a.xlsx", "depth_from_m": 0}]))
    with pytest.raises(ValueError, match="shallower to a deeper"):
        hole_evidence.core_pxrf_sources(
            _recent(core_pxrf=[{"path": "a.xlsx", "depth_range_m": [66, 0]}])
        )
