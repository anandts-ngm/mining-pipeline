"""The drillhole database: the 2026 holes as drilled, logged, sampled and read by two pXRF kinds.

Every fixture is a small workbook in the shape the field teams' files take: a collar sheet, a
two-row geotechnical header, a bilingual shift sheet, a Vanta export and a copy of it in which
the seconds were lost and one sample relabelled, and a Bruker export in wt.% with its sample in
``Name``.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling import core_pxrf
from mining_pipeline.core.drilling.register_readers import read_interval_table, sample_depth
from mining_pipeline.products import sheet_tables
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.sheets import a4_landscape

ELEMENTS = ("Cu", "Fe")


def _vanta(path, depths, values, *, start="2026-10-05 10:00:00", serial=801119, hole="H1"):
    times = pd.date_range(start, periods=len(depths), freq="90s")
    frame = pd.DataFrame(
        {
            "Instrument Serial Num": serial,
            "Reading #": np.arange(1, len(depths) + 1),
            "Date": [time.strftime("%Y-%m-%d") for time in times],
            "Time": [time.strftime("%H:%M:%S") for time in times],
            "Method Name": "GeoChem(3)",
            "Units": "PPM",
            "Sample ID": [f"NU26-{hole}-{depth:g}" for depth in depths],
            "Real Time 1": 15.0,
            "Real Time 2": 15.0,
            "Real Time 3": 15.0,
        }
    )
    for element in ELEMENTS:
        frame[f"{element} Concentration"] = values[element]
        frame[f"{element} Error1s"] = np.asarray(values[element]) * 0.05
    if str(path).endswith(".csv"):
        frame.to_csv(path, index=False)
    else:
        frame.to_excel(path, index=False)
    return frame


def _bruker(path, depths, values, *, hole="H1"):
    frame = pd.DataFrame(
        {
            "File #": np.arange(500, 500 + len(depths)),
            "DateTime": pd.date_range("2006-01-01 12:00", periods=len(depths), freq="2min"),
            "Operator": "User",
            "Name": [f"NU26-{hole}-{depth:g}" for depth in depths],
            "ID": None,
            "Application": "GeoExploration",
            "Method": "Oxide3phase",
        }
    )
    for element in ELEMENTS:
        frame[element] = np.asarray(values[element]) / 10_000.0
        frame[f"{element} Err"] = np.asarray(values[element]) / 200_000.0
    frame["Cu"] = frame["Cu"].astype(object)
    frame.loc[3, "Cu"] = "< LOD"
    with pd.ExcelWriter(path) as writer:
        frame.to_excel(writer, sheet_name="Data", index=False)
    return frame


def _values(rng, count, *, scale=1.0):
    return {
        "Cu": rng.lognormal(np.log(200.0), 0.7, count) * scale,
        "Fe": rng.lognormal(np.log(30_000.0), 0.3, count) * scale,
    }


@pytest.fixture
def field_files(tmp_path):
    rng = np.random.default_rng(5)
    depths = np.arange(0.0, 51.0)
    truth = _values(rng, len(depths))
    vanta_rows = slice(10, 31)
    vanta = tmp_path / "vanta.xlsx"
    _vanta(vanta, depths[vanta_rows], {k: v[vanta_rows] for k, v in truth.items()})
    # A copy of the same export: the seconds are gone and one sample was relabelled.
    copy = pd.read_excel(vanta)
    copy["Time"] = [time[:5] + ":00" for time in copy["Time"]]
    copy.loc[0, "Sample ID"] = "NU26-H1-99"
    copy.to_csv(tmp_path / "vanta_copy.csv", index=False)
    # The Bruker reads the whole hole at 0.8 of the Vanta scale.
    bruker = tmp_path / "bruker.xlsx"
    _bruker(bruker, depths, {k: v * 0.8 for k, v in truth.items()})
    return tmp_path, truth


def _recent(root, **changes):
    return {
        "hole_id": "H1",
        "pxrf_id_token": ["H1", "H-1"],
        "pxrf_maximum_spacing_m": 1.0,
        "pxrf_rock_element": "Fe",
        "core_pxrf": [
            str(root / "vanta.xlsx"),
            str(root / "vanta_copy.csv"),
            {
                "path": str(root / "bruker.xlsx"),
                "sheet": "Data",
                "instrument": "Bruker",
                "native_unit": "%",
                "unit_basis": "synthetic wt.%",
            },
        ],
        **changes,
    }


SCALE = core_pxrf.ScaleSpec(
    reference="Vanta 801119",
    order=("Bruker",),
    pair_tolerance_m=0.05,
    minimum_pairs=10,
    minimum_rank_correlation=0.5,
    maximum_slope_factor=1.5,
    maximum_log_sd=0.2,
    minimum_hole_pairs=5,
    maximum_hole_spread=1.5,
    basis="synthetic",
)


def test_each_file_names_its_instrument_and_a_copy_is_read_once(field_files):
    root, truth = field_files
    notes = []
    hole = core_pxrf.hole_readings(
        _recent(root), resolve=lambda value: root / value, notes=notes, sample_depth=sample_depth
    )
    sources = {record["file"]: record for record in hole.sources}
    assert sources["vanta.xlsx"]["instrument"] == "Vanta"
    assert sources["vanta.xlsx"]["serials"] == ["801119"]
    assert "Instrument Serial Num 801119" in sources["vanta.xlsx"]["instrument_evidence"]
    assert sources["bruker.xlsx"]["instrument"] == "Bruker"
    assert "GeoExploration" in sources["bruker.xlsx"]["instrument_evidence"]
    # Every reading of the CSV copy is the export's, whose time kept its seconds.
    assert sources["vanta_copy.csv"]["readings_kept"] == 0
    assert sources["vanta_copy.csv"]["readings_already_read"] == 21
    relabelled = hole.duplicates[hole.duplicates.sample_id != hole.duplicates.kept_sample_id]
    assert relabelled[["sample_id", "kept_sample_id"]].to_numpy().tolist() == [
        ["NU26-H1-99", "NU26-H1-10"]
    ]
    assert (hole.duplicates.elements_differing == 0).all()
    readings = hole.readings
    assert set(readings.instrument) == {"Vanta 801119", "Bruker"}
    assert readings[readings.instrument == "Vanta 801119"].reading_id.nunique() == 21
    bruker = readings[(readings.instrument == "Bruker") & (readings.element == "Fe")]
    assert bruker.value_ppm.to_numpy() == pytest.approx(truth["Fe"] * 0.8)
    assert set(bruker["mode"]) == {"GeoExploration Oxide3phase"}
    # The Bruker writes a non-detect as '< LOD' without a limit.
    below = readings[(readings.instrument == "Bruker") & readings.censored]
    assert below.depth_m.tolist() == [3.0] and below.detection_limit_ppm.isna().all()


def test_a_bruker_sample_is_read_from_whichever_of_id_and_name_names_a_depth(tmp_path):
    # Operators type the sample in ID (with only the project prefix in Name), in Name with ID
    # blank, or in Name with a project tag in ID ('TR26', ZHDH2603 on 4 November 2026).
    rng = np.random.default_rng(7)
    path = tmp_path / "bruker_mixed.xlsx"
    frame = _bruker(path, [1.0, 2.0, 3.0, 4.0, 5.0], _values(rng, 5))
    frame["ID"] = ["NU26-H1-1", None, "TR26", "TR26", None]
    frame["Name"] = ["NU26", "NU26-H1-2", "NU26-H1-3", "NU26", "502D"]
    with pd.ExcelWriter(path) as writer:
        frame.to_excel(writer, sheet_name="Data", index=False)
    recent = _recent(tmp_path, core_pxrf=[_recent(tmp_path)["core_pxrf"][2] | {"path": str(path)}])
    hole = core_pxrf.hole_readings(
        recent, resolve=lambda value: tmp_path / value, notes=[], sample_depth=sample_depth
    )
    assert sorted(hole.readings.depth_m.unique()) == [1.0, 2.0, 3.0]
    assert sorted(hole.readings.sample_id.unique()) == ["NU26-H1-1", "NU26-H1-2", "NU26-H1-3"]
    # 'TR26' over a bare project prefix names no depth, so that shot belongs to no hole; the
    # reference material is a control reading, as before.
    source = hole.sources[0]
    assert (source["other_hole_or_undated_rows"], source["control_rows"]) == (1, 1)


def test_a_file_whose_content_is_another_instrument_than_declared_is_refused(field_files):
    root, _ = field_files
    recent = _recent(root, core_pxrf=[{"path": str(root / "vanta.xlsx"), "instrument": "Bruker"}])
    with pytest.raises(ValueError, match="declared Bruker but its content is a Vanta"):
        core_pxrf.hole_readings(
            recent, resolve=lambda v: root / v, notes=[], sample_depth=sample_depth
        )


def test_two_instruments_need_a_declared_scale_and_every_instrument_its_place(field_files):
    root, truth = field_files
    with pytest.raises(ValueError, match="core_pxrf_scale"):
        core_pxrf.read_core_pxrf(
            [_recent(root)],
            resolve=lambda v: root / v,
            notes=[],
            sample_depth=sample_depth,
            scale=None,
        )
    unplaced = SCALE.model_copy(update={"order": ()})
    with pytest.raises(ValueError, match="also read by \\['Bruker'\\]"):
        core_pxrf.read_core_pxrf(
            [_recent(root)],
            resolve=lambda v: root / v,
            notes=[],
            sample_depth=sample_depth,
            scale=unplaced,
        )
    core = core_pxrf.read_core_pxrf(
        [_recent(root)],
        resolve=lambda v: root / v,
        notes=[],
        sample_depth=sample_depth,
        scale=SCALE,
    )
    relation = core.relation.set_index("element")
    assert relation.loc["Fe", "pairs"] == 21 and bool(relation.loc["Fe", "converted"])
    assert relation.loc["Fe", "factor"] == pytest.approx(1.25)
    series = core.series[core.series.element == "Fe"]
    # Vanta 801119 stands at 10-30 m; the Bruker, converted, everywhere else, never both.
    assert series[~series.converted].depth_m.tolist() == list(np.arange(10.0, 31.0))
    assert series.depth_m.is_unique and len(series) == 51
    assert series[series.converted].value_ppm.to_numpy() == pytest.approx(
        np.r_[truth["Fe"][:10], truth["Fe"][31:]]
    )
    assert core.summary()["converted_elements"] == ["Cu", "Fe"]


def test_an_interval_table_is_read_by_its_declared_headers_over_titles_and_merged_rows(tmp_path):
    path = tmp_path / "technical.xlsx"
    rows = [
        ["Project name:", "Zuun", None, None, None, None, None, None],
        ["Geotechnical logging", "Drill Hole", "H1", None, None, None, None, None],
        ["№", "Drilling interval", None, None, "Recovered\ncore, m", "Recovery\n%", "RQD", None],
        [None, "From, m", "to, m", "length, m", None, None, "cm", "%"],
        [1, 0, 2.4, 2.4, 2.4, 100, 2.52, 0.84],
        [2, 2.4, 5.4, 3, 2.7, 90, 3.0, 1.0],
        ["Total", 0, 5.4, 5.4, 5.1, None, None, None],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="Geotehnical log eng", header=False, index=False)
    columns = {
        "run_no": ["№"],
        "from_m": ["From, m"],
        "to_m": ["to, m"],
        "recovery_pct": ["Recovery %"],
        "rqd_cm": ["RQD cm"],
        "rqd_pct": ["RQD %"],
    }
    table = read_interval_table(
        path,
        "Geotehnical log eng",
        columns=columns,
        header_rows=2,
        factors={"rqd_cm": 100.0, "rqd_pct": 100.0},
    )
    # The closing total spans every run and is not a run.
    assert table[["from_m", "to_m"]].to_numpy().tolist() == [[0.0, 2.4], [2.4, 5.4]]
    assert table.rqd_cm.tolist() == pytest.approx([252.0, 300.0])
    assert table.rqd_pct.tolist() == pytest.approx([84.0, 100.0])
    assert table.recovery_pct.tolist() == [100, 90]
    with pytest.raises(ValueError, match="no header naming"):
        read_interval_table(path, "Geotehnical log eng", columns={**columns, "x": ["Weathering"]})


def test_one_hole_is_read_from_a_bilingual_sheet_that_reports_several(tmp_path):
    path = tmp_path / "shifts.xlsx"
    rows = [
        ["SHIFT DRILLING REPORT", None, None, None, None],
        [
            "Өрөм\nRig",
            "Цооног\nHole ID",
            "Эхэлсэн гүн (м)\nFrom",
            "Дууссан гүн (м)\nTo",
            "Нийт цаг\nTotal",
        ],
        ["C-1800", "ZHDH-2612", 0, 74, 12],
        ["C-1800", "DTDH-2603", 0, 11, 12],
        ["CSD-1300", "ZHDH-2612", 74, 110, 12],
        ["C-1800", "ZHDH-2612", 110, 155, 12],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="2", header=False, index=False)
    table = read_interval_table(
        path,
        "2",
        columns={"rig": ["Rig"], "hole": ["Hole ID"], "from_m": ["From"], "to_m": ["To"]},
        select={"hole": ["ZHDH-2612"], "rig": ["C-1800"]},
    )
    assert table[["from_m", "to_m"]].to_numpy().tolist() == [[0.0, 74.0], [110.0, 155.0]]
    # 'To' is the bilingual cell's own line, never the 'Total' column.
    assert "to_m" in table and len(table.columns) == 6


def test_a_compiled_vanta_sheet_reads_every_date_whatever_form_it_takes(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_readers import read_vanta_export

    path = tmp_path / "integrated.xlsx"
    frame = _vanta(path, [1.0, 2.0, 3.0], {"Cu": [10.0, 20.0, 30.0], "Fe": [1e4, 2e4, 3e4]})
    frame["Date"] = ["10/5/2026", "2026-10-13", "2026-10-13"]
    frame.to_excel(path, index=False)
    export = read_vanta_export(path)
    assert export.readings.measured_at.str[:10].tolist() == [
        "2026-10-05",
        "2026-10-13",
        "2026-10-13",
    ]


def test_a_log_not_kept_is_read_from_the_sampling_sheet_that_copies_it(tmp_path):
    from mining_pipeline.core.drilling.hole_evidence import recent_log

    rows = [
        ["Sampling intervals", None, None, None, None],
        ["From (m)", "To (m)", "Type", "Lith", "Geology (Log Rev C)"],
        [0.0, 2.0, "CORE", "GD", "Oxidised GD"],
        [2.0, 4.0, "CORE", "GD", "Oxidised GD "],
        [2.0, 4.0, "DUP", "GD", "Oxidised GD"],
        [4.0, 5.0, "CORE", "SK", "Magnetite skarn"],
        [5.0, 7.0, "CORE", "GD", "Oxidised GD"],
        [None, None, "BLANK", None, None],
    ]
    pd.DataFrame(rows).to_excel(tmp_path / "sampling.xlsx", header=False, index=False)
    recent = {
        "geology_log": {
            "path": "sampling.xlsx",
            "sheet": "Sheet1",
            "text_columns": ["Lith", "Geology (Log Rev C)"],
            "select": {"Type": ["CORE"]},
            "merge_repeats": True,
        }
    }
    log = recent_log(recent, lambda value: tmp_path / value)
    # The duplicate is left out, the two touching samples of one unit are one interval, and the
    # granodiorite below the skarn is a unit of its own.
    assert log[["from_m", "to_m"]].to_numpy().tolist() == [[0, 4], [4, 5], [5, 7]]
    assert log.text.tolist() == ["GD Oxidised GD", "SK Magnetite skarn", "GD Oxidised GD"]
    assert log.merged_rows.tolist() == [2, 1, 1]


def test_a_partial_shot_is_set_aside_where_a_full_shot_read_its_depth(tmp_path):
    path = tmp_path / "vanta.xlsx"
    depths = [1.0, 2.0, 3.0, 2.0, 4.0]
    # The fourth shot stopped after its first beam at 2 m, where a full shot also read, and read
    # a copper no core holds; the fifth stopped too but is the only reading at 4 m.
    frame = _vanta(path, depths, {"Cu": [100.0, 110.0, 120.0, 350_000.0, 130.0], "Fe": [3e4] * 5})
    frame.loc[[3, 4], ["Real Time 2", "Real Time 3"]] = 0.0
    frame.to_excel(path, index=False)
    notes: list[str] = []
    hole = {
        "hole_id": "H1",
        "pxrf_id_token": "H1",
        "pxrf_maximum_spacing_m": 1.0,
        "core_pxrf": [str(path)],
    }
    core = core_pxrf.read_core_pxrf(
        [hole], resolve=lambda v: tmp_path / v, notes=notes, sample_depth=sample_depth, scale=None
    )
    partial = core.partial_shots
    assert partial.depth_m.tolist() == [2.0]
    assert (partial.iloc[0]["mode"], partial.iloc[0]["full_mode"]) == (
        "GeoChem(3) 1-beam",
        "GeoChem(3) 3-beam",
    )
    copper = core.series[core.series.element == "Cu"].set_index("depth_m").value_ppm
    assert copper.to_dict() == {1.0: 100.0, 2.0: 110.0, 3.0: 120.0, 4.0: 130.0}
    assert any("1 partial shot(s) set aside" in note for note in notes)
    assert core.summary()["partial_shots_set_aside"] == 1


def test_a_depth_written_with_its_unit_is_read():
    assert sample_depth("NU26-ZHDH2601-295m") == 295.0
    assert sample_depth("NU26-ZHDH2601-295.5") == 295.5
    assert sample_depth("NU26-ZHDH2601-302.5M") == 302.5
    # A repeat shot's count follows the depth, whether or not the depth carries its unit.
    assert sample_depth("NU26-ZHDH2601-295.5m-1") == 295.5
    assert sample_depth("NU26-ZHDH2601-295m-2") == 295.0
    assert sample_depth("NU26-DTDH2605-181.4-1") == 181.4


def test_a_byte_identical_copy_is_one_reading_and_an_unreadable_file_is_noted(field_files):
    root, _ = field_files
    (root / "vanta (1).xlsx").write_bytes((root / "vanta.xlsx").read_bytes())
    (root / "notes.xlsx").write_bytes(b"not a workbook")
    recent = _recent(root, core_pxrf=["vanta.xlsx", "vanta (1).xlsx", "vanta.xlsx", "notes.xlsx"])
    notes: list[str] = []
    hole = core_pxrf.hole_readings(
        recent, resolve=lambda value: root / value, notes=notes, sample_depth=sample_depth
    )
    assert hole.readings.reading_id.nunique() == 21
    assert len(hole.duplicates) == 42
    # The same workbook declared twice is two sources, each counted on its own.
    counts = [record.get("readings_kept") for record in hole.sources]
    assert counts[:3] == [21, 0, 0]
    assert [record.get("readings_already_read") for record in hole.sources][:3] == [0, 21, 21]
    assert hole.sources[3]["not_read"] and any("notes.xlsx: not read" in n for n in notes)


def test_a_row_spanning_the_others_is_a_closing_total_only_where_they_add_up_to_it(tmp_path):
    path = tmp_path / "casing.xlsx"
    rows = [
        ["Size", "From, m", "To, m"],
        ["PQ", 0, 6],
        ["HQ", 0, 50],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="Casing", header=False, index=False)
    table = read_interval_table(
        path, "Casing", columns={"size": ["Size"], "from_m": ["From, m"], "to_m": ["To, m"]}
    )
    assert table["size"].tolist() == ["PQ", "HQ"]


def _collar_book(path):
    rows = [
        [
            "No",
            "Hole Id",
            " E ",
            " N ",
            " Z ",
            "Azimuth °",
            "Dip °",
            "Plan Depth, m ",
            " Drilled Depth, m ",
            "Started date",
            "Finished date",
        ],
        [1, "H1", 600000.0, 5450000.0, 900.0, 90, 60, 60, 50.0, "2026-10-01", "2026-10-03"],
        [2, "H2", 600200.0, 5450000.0, None, 0, 90, 40, None, "2026-10-04", None],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="NU_DH collar", header=False, index=False)


def _log_book(path):
    rows = [
        ["Interval log", None, None, None, None, None],
        [
            "From\n(m)",
            "To\n(m)",
            "Lithology",
            "Description (transcribed from the field log)",
            "Silica\n(sil)",
            "Structure\n°TCA",
        ],
        [0.0, 0.7, "Soil", "soil cover", 0, None],
        [0.7, 50.0, "Granite", "pink granite", 2, 35],
        [0.0, 50.0, None, "Total", None, None],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="Interval log", header=False, index=False)


def _database_spec(root):
    _collar_book(root / "collars.xlsx")
    _log_book(root / "log.xlsx")
    hole = {
        **_recent(root),
        "collar_workbook": "collars.xlsx",
        "collar_sheet": "NU_DH collar",
        "length_m": 50.0,
        "length_basis": "collar sheet",
        "position_sd_m": 5.0,
        "elevation_sd_m": 3.0,
        "position_basis": "synthetic survey",
        "geology_log": {
            "path": "log.xlsx",
            "sheet": "Interval log",
            "text_columns": ["Lithology", "Description (transcribed from the field log)"],
        },
    }
    second = {
        "hole_id": "H2",
        "collar_workbook": "collars.xlsx",
        "collar_sheet": "NU_DH collar",
        "length_m": 30.0,
        "length_basis": "in progress: deepest shift report",
        "position_sd_m": 10.0,
        "elevation_sd_m": 5.0,
        "position_basis": "plan set-out",
        "trace_azimuth_deg": 10.0,
        "trace_azimuth_basis": "the sheet's azimuth is true; synthetic grid",
    }
    spec = {
        "project": "Test",
        "epsg": 32649,
        "terrain": "terrain.tif",
        "terrain_basis": "flat synthetic ground",
        "collar_basis": "UTM 49N",
        "composite_length_m": 2.0,
        "minimum_coverage": 0.5,
        # Retired: a specification of record still declares it, and it is accepted and ignored.
        "scene_elements": ["Cu", "Fe"],
        "core_pxrf_scale": SCALE.model_dump(),
        "log_features": {
            "levels": {"0": "none", "1": "weak", "2": "moderate", "3": "strong"},
            "basis": "synthetic logsheet bars",
            "features": [
                {"name": "silica", "group": "alteration", "headers": ["SIL", "Silica (sil)"]}
            ],
            "structure_angle": ["Structure °TCA"],
            "assemblages": [{"name": "silicified", "label": "silicified", "all_of": {"silica": 2}}],
            "assemblage_basis": "synthetic rule",
        },
        "holes": [hole, second],
        "unlocated_holes": [
            {"hole_id": "H9", "same_as": "H2", "reason": "the register renamed it"}
        ],
    }
    path = root / "database.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def test_the_database_writes_every_table_on_its_trace_and_a_log_scene_draws_it(
    field_files, monkeypatch
):
    import geopandas as gpd
    import pyogrio

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.core.terrain import terrain_sampling
    from mining_pipeline.engine.workflows import drill_database, drill_logs

    root, _ = field_files
    spec = _database_spec(root)
    monkeypatch.setattr(
        terrain_sampling,
        "terrain_sampler",
        lambda *_, **__: lambda e, n: np.full(np.shape(e), 880.0),
    )
    output = root / "out"
    result = drill_database.execute(spec, output, prefix="T")
    assert result["holes"] == ["H1", "H2"]
    assert result["converted_elements"] == ["Cu", "Fe"]
    # H1's log declares no review, so the run records it as unknown; H2 has no log.
    review = pd.read_csv(output / "csv" / "Log_Review.csv")
    assert review[["hole_id", "file", "status"]].to_numpy().tolist() == [
        ["H1", "log.xlsx", "unknown"]
    ]
    collars = pd.read_csv(output / "csv" / "Collars.csv").set_index("hole_id")
    # A collar the sheet gives no Z for stands on the terrain, and says so.
    assert collars.loc["H1", "elevation_m"] == 900.0
    assert str(collars.loc["H1", "finished"]).startswith("2026-10-03")
    assert collars.loc["H1", "sheet_minus_terrain_m"] == pytest.approx(20.0)
    assert collars.loc["H2", "elevation_m"] == 880.0
    assert "gives no Z" in str(collars.loc["H2", "elevation_basis"])
    assert collars.loc["H2", "azimuth_deg"] == 10.0 and collars.loc["H2", "sheet_azimuth_deg"] == 0
    assert collars.loc["H1", "latitude"] == pytest.approx(49.2, abs=0.1)
    assert collars.loc["H1", "toe_elevation_m"] == pytest.approx(900.0 - 50.0 * np.sin(np.pi / 3))
    package = output / "T_Drillhole_Database.gpkg"
    layers = {name for name, _ in pyogrio.list_layers(package)}
    assert {
        "collars",
        "traces",
        "geology_intervals",
        "pxrf_readings",
        "pxrf_reference_scale",
        "pxrf_composites",
        "pxrf_instrument_relation",
    } <= layers
    series = gpd.read_file(package, layer="pxrf_reference_scale")
    assert (
        series.geometry.has_z.all() and series.converted.astype(str).isin(["True", "1"]).sum() == 30
    )
    summary = json.loads((output / "Drillhole_Database.json").read_text(encoding="utf-8"))
    h1 = summary["holes"][0]
    assert h1["pxrf"]["Bruker"]["readings"] == 51
    # 0-9.5 m and 30.5-50 m: halfway to the Vanta readings beside them, within the hole.
    assert h1["converted_metres"]["Bruker"]["Fe"] == pytest.approx(29.0)
    assert summary["duplicates"] == {"copies": 21, "copies_differing": 0, "copies_relabelled": 1}
    assert summary["unlocated_holes"][0]["same_as"] == "H2"
    # The log specification draws on any projected scene of its CRS, as interpretation.scene
    # draws it on the view it composes; a scene of ground alone, with no model, is enough.
    assert not (output / "Drillhole_Scene.json").exists()
    from mining_pipeline.products import scene_compose

    west, south = collars[["easting", "northing"]].min() - 100.0
    east, north = collars[["easting", "northing"]].max() + 100.0
    base = scene_compose.write_scene_html(
        output,
        "T",
        project_name="T",
        run_id="test",
        epsg=32649,
        bodies=[],
        surface_elevation_m=880.0,
        boundary=None,
        status="test",
        extent=(west, south, east, north),
        filename="Base.json",
    )
    scene = output / "Drill_Logs.html"
    report = drill_logs.execute(base, scene, specification=output / "Drill_Log_Specification.json")
    assert report["holes"] == 2 and not report["issues"]
    drawn = read_scene_payload(scene)["drillholes"][0]
    # The core pXRF is drawn from the run's composites as tracks by interpretation.scene, so the
    # log specification holds none of it, as readings or as composites.
    assert not drawn.get("point_logs")
    assert [channel["key"] for channel in drawn["logs"]] == ["logged_lithology"]
    # The scene has no licence boundary, terrain or model: the page still starts and draws.
    browser = require_browser("starting the drill-log page on a scene without models")
    started = (
        "const out=document.createElement('pre');out.id='started';"
        "out.textContent=JSON.stringify({holes:S.drillholes.length});document.body.append(out);"
    )
    page = before_first_draw(scene.read_text(encoding="utf-8"), started)
    assert browser_result(browser, root, page, "started") == {"holes": 2}


def test_the_package_draws_the_database_and_a_strip_log_only_of_holes_with_records(
    field_files, monkeypatch
):
    from mining_pipeline.core.drilling.database_run import read_run
    from mining_pipeline.core.terrain import terrain_sampling
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows import drill_database, drill_database_package
    from mining_pipeline.products.drill_database_package import PackageSpec

    root, _ = field_files
    monkeypatch.setattr(
        terrain_sampling,
        "terrain_sampler",
        lambda *_, **__: lambda e, n: np.full(np.shape(e), 880.0),
    )
    database = root / "out"
    drill_database.execute(_database_spec(root), database, prefix="T")
    spec = root / "package.json"
    spec.write_text(json.dumps({"project": "Test", "epsg": 32649, "elements": ["Cu", "Fe"]}))
    result = drill_database_package.execute(spec, database, root / "drawn")
    # H2 has a collar and shift reports only: it is on the summary and the plan, not a strip log.
    assert result["strip_logs"] == ["H1"]
    facts = json.loads(
        (root / "drawn" / "package" / "Test_Drillhole_Package_Facts.json").read_text("utf-8")
    )
    assert [page["sheet"] for page in facts["pages"]] == [
        "Summary",
        "Plan",
        "Log_H1",
        "Logged_H1",
        "Core_pXRF",
        "Methods",
        "Sources",
        "Terms_Used",
    ]
    _assert_standard_outputs(root / "drawn" / "package", database)
    features = pd.read_csv(database / "csv" / "Log_Features.csv")
    assert features[["feature", "intensity", "level"]].values.tolist() == [
        ["silica", 0, "none"],
        ["silica", 2, "moderate"],
    ]
    angles = pd.read_csv(database / "csv" / "Log_Structures.csv")
    assert angles.angle_to_core_axis_deg.tolist() == [35.0]
    assemblages = pd.read_csv(database / "csv" / "Log_Assemblages.csv")
    assert assemblages[["assemblage", "status"]].values.tolist() == [
        ["silicified", "absent"],
        ["silicified", "present"],
    ]
    # A database run from before assemblages had a status (present true or false) still draws.
    assemblages.assign(present=assemblages.status.eq("present")).drop(columns="status").to_csv(
        database / "csv" / "Log_Assemblages.csv", index=False
    )
    earlier = drill_database_package.execute(spec, database, root / "earlier")
    assert "H1" in earlier["strip_logs"]
    assemblages.to_csv(database / "csv" / "Log_Assemblages.csv", index=False)
    # The run states its scale, so every sheet colours one level alike.
    stated = json.loads((database / "Drillhole_Database.json").read_text("utf-8"))["log_features"]
    assert stated["levels"] == {"0": "none", "1": "weak", "2": "moderate", "3": "strong"}
    # A hole whose log writes angles but no intensities still gets its sheet.
    pd.DataFrame(columns=features.columns).to_csv(
        database / "csv" / "Log_Features.csv", index=False
    )
    angles_only = drill_database_package.execute(spec, database, root / "angles_only")
    assert "Logged_H1" in [
        page["sheet"]
        for page in json.loads(
            (root / "angles_only" / "package" / "Test_Drillhole_Package_Facts.json").read_text(
                "utf-8"
            )
        )["pages"]
    ]
    assert angles_only["strip_logs"] == ["H1"]
    assert all((root / "drawn" / "package" / page["file"]).is_file() for page in facts["pages"])
    assert (root / "drawn" / "package" / "Test_Drillhole_Package.pdf").stat().st_size > 0
    assert a4_landscape(root / "drawn" / "package" / "Test_Drillhole_Package.pdf")
    assert operation_spec("drilling.database-package").native_keys == set(PackageSpec.model_fields)
    with pytest.raises(ValueError, match="not a drilling.database run"):
        read_run(root)


def _assert_standard_outputs(package, database):
    """The package's GeoPackage, tables, project, sources and index, as its sheets draw them."""

    import sqlite3

    import geopandas as gpd

    from mining_pipeline.core.spatial.vector_io import layer_names
    from mining_pipeline.products.qgis_project import read_qgz_layers

    index = json.loads((package / "Test_Drillhole_Package_Index.json").read_text("utf-8"))
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_Drillhole_Package.gpkg"] == "layers"
    assert roles["Test_Drillhole_Package.qgz"] == "project"
    assert roles["Test_Drillhole_Package_Sources.csv"] == "sources"
    assert roles["Test_Drillhole_Package_Facts.json"] == "facts"
    assert roles["tables/holes.csv"] == roles["tables/core_pxrf_instruments.csv"] == "table"
    gpkg = package / "Test_Drillhole_Package.gpkg"
    drawn = {"collars", "traces", "lithology", "core_pxrf_composites", "logged_features"}
    drawn |= {"alteration_assemblages", "structure_angles"}
    assert drawn <= set(layer_names(gpkg))
    # Collars and traces stand where the database put them, in 3-D.
    collars = pd.read_csv(database / "csv" / "Collars.csv").set_index("hole_id")
    layer = gpd.read_file(gpkg, layer="collars").set_index("hole_id")
    assert layer.geometry.has_z.all()
    assert layer.geometry.z.to_dict() == pytest.approx(collars.elevation_m.to_dict())
    assert layer.collar_sheet_depth_m.isna().to_dict() == {"H1": False, "H2": True}
    traces = gpd.read_file(gpkg, layer="traces").set_index("hole_id")
    for hole, trace in traces.geometry.items():
        toe = collars.loc[hole, ["toe_easting", "toe_northing", "toe_elevation_m"]]
        assert trace.coords[-1] == pytest.approx(tuple(toe.astype(float)))
    # Every interval is a 3-D segment of its hole's trace, with what the sheets draw of it.
    lithology = gpd.read_file(gpkg, layer="lithology")
    assert lithology.geometry.has_z.all() and set(lithology.lithology) == {"Soil", "Granite"}
    composites = gpd.read_file(gpkg, layer="core_pxrf_composites")
    assert {"Cu_ppm", "Cu_censored", "Cu_limit_ppm", "Fe_ppm"} <= set(composites.columns)
    assert composites.to_m.max() <= collars.loc["H1", "length_m"]
    features = gpd.read_file(gpkg, layer="logged_features")
    assert sorted(features.silica.tolist()) == [0, 2]
    assemblages = gpd.read_file(gpkg, layer="alteration_assemblages")
    assert sorted(assemblages.silicified) == ["absent", "present"]
    assert gpd.read_file(gpkg, layer="structure_angles").angle_to_core_axis_deg.tolist() == [35.0]
    # Each table opens in the style its sheet draws it in: composites as lines on the element's
    # colours, lithologies by hole as each strip log colours them.
    with sqlite3.connect(gpkg) as connection:
        styles = dict(connection.execute("SELECT f_table_name, styleQML FROM layer_styles"))
    assert 'attr="Cu_ppm"' in styles["core_pxrf_composites"]
    assert 'type="line"' in styles["core_pxrf_composites"]
    assert 'type="marker"' not in styles["core_pxrf_composites"]
    assert 'value="H1: Granite"' in styles["lithology"]
    # The database holds the current drilling: its collars and traces take the current holes'
    # magenta, as the view draws them.
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.qgis_project import qgis_rgba

    current = qgis_rgba(color_ramps.DRILL_TRACE_COLOUR)
    assert current in styles["collars"] and current in styles["traces"]
    # The project is grouped as the sheets are and opens on the plan.
    project = {
        layer["name"]: layer for layer in read_qgz_layers(package / "Test_Drillhole_Package.qgz")
    }
    assert project["Collars"]["group"] == "Plan" and project["Collars"]["checked"] == "Qt::Checked"
    cu = project["Cu (ppm), core pXRF composites"]
    assert cu["group"] == "Strip logs" and cu["checked"] != "Qt::Checked"
    assert project["silica (logged intensity)"]["group"] == "Logged features"
    assert all(
        layer["datasource"].startswith("Test_Drillhole_Package.gpkg|") for layer in project.values()
    )
    holes = pd.read_csv(package / "tables" / "holes.csv")
    assert holes.hole_id.tolist() == ["H1", "H2"]
    sources = pd.read_csv(package / "Test_Drillhole_Package_Sources.csv")
    assert "read by the package" in set(sources.input)
    # The workbook holds every table with the Methods and the Sources the report ends with.
    workbook = pd.ExcelFile(package / "Test_Drillhole_Package.xlsx")
    tables = {path.stem for path in (package / "tables").glob("*.csv")}
    assert set(workbook.sheet_names[:-2]) == tables
    assert workbook.sheet_names[-2:] == ["Methods", "Sources"]
    assert pd.read_excel(workbook, "Sources").sha256.tolist() == sources.sha256.tolist()
    methods = pd.read_excel(workbook, "Methods")
    assert methods.item.iloc[0] == "This package"
    # The database run drawn here lies outside a runs root, so it is named by its folder alone.
    assert methods.item.tolist()[-1] == "run out"


def test_a_collar_without_z_beyond_the_terrain_names_the_hole(field_files, monkeypatch):
    from mining_pipeline.core.terrain import terrain_sampling
    from mining_pipeline.engine.workflows import drill_database

    root, _ = field_files
    monkeypatch.setattr(
        terrain_sampling,
        "terrain_sampler",
        lambda *_, **__: lambda e, n: np.full(np.shape(e), np.nan),
    )
    with pytest.raises(ValueError, match="H2: the collar sheet gives no Z"):
        drill_database.execute(_database_spec(root), root / "out", prefix="T")


def test_a_drill_calculation_places_a_hole_at_its_declared_trace_azimuth(field_files):
    from mining_pipeline.core.drilling.hole_evidence import recent_position

    root, _ = field_files
    spec = json.loads(_database_spec(root).read_text(encoding="utf-8"))
    second = next(hole for hole in spec["holes"] if hole["hole_id"] == "H2")
    position, row = recent_position(second, lambda path: root / path)
    assert position.azimuth_deg == 10.0 and float(row.azimuth_deg) == 0.0
    del second["trace_azimuth_basis"]
    with pytest.raises(ValueError, match="H2: a trace azimuth replacing"):
        recent_position(second, lambda path: root / path)


def test_the_database_binds_every_file_its_specification_names(field_files):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.drill_database import source_paths

    root, _ = field_files
    spec_path = _database_spec(root)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    assert set(spec) <= (operation_spec("drilling.database").native_keys or frozenset())
    names = {path.name for path in source_paths(spec, root)}
    assert {"collars.xlsx", "log.xlsx", "vanta.xlsx", "vanta_copy.csv", "bruker.xlsx"} <= names
    assert "terrain.tif" in names


def test_the_holes_stage_of_a_drill_calculation_writes_the_instrument_relation(
    field_files, monkeypatch
):
    from mining_pipeline.core.drilling import hole_evidence
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows import drill_targeting

    root, _ = field_files
    core = core_pxrf.read_core_pxrf(
        [_recent(root)],
        resolve=lambda v: root / v,
        notes=[],
        sample_depth=sample_depth,
        scale=SCALE,
    )
    evidence = hole_evidence.HoleEvidence(
        records=[],
        holes=pd.DataFrame(),
        classes=pd.DataFrame(),
        analyses=pd.DataFrame(),
        composites=pd.DataFrame(),
        rules=(),
        summary={"core_pxrf": core.summary()},
        core_pxrf=core,
    )
    monkeypatch.setattr(hole_evidence, "read_hole_evidence", lambda *_, **__: evidence)
    ctx = drill_targeting.Context(
        spec={
            "holes": {},
            "geology": {"classes": []},
            "epsg": 32649,
            "targets": {"sources": {"downhole": {}}},
        },
        spec_dir=root,
        output=root / "run",
        rng=np.random.default_rng(0),
        grid=VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(1, 1, 1)),
    )
    drill_targeting.prepare_holes(ctx)
    out = root / "run" / "01_holes"
    relation = pd.read_csv(out / "Core_pXRF_Instrument_Relation.csv").set_index("element")
    assert bool(relation.loc["Fe", "converted"]) and relation.loc["Fe", "pairs"] == 21
    assert len(pd.read_csv(out / "Core_pXRF_Duplicates.csv")) == 21
    summary = json.loads((out / "Holes_Summary.json").read_text(encoding="utf-8"))
    assert summary["core_pxrf"]["reference"] == "Vanta 801119"


def test_a_logged_feature_is_read_under_each_header_a_template_writes_and_kept_on_its_scale():
    from mining_pipeline.core.drilling.log_features import LogFeatureSpec, read_log_features

    spec = LogFeatureSpec.model_validate(
        {
            "levels": {"0": "none", "1": "weak", "2": "moderate", "3": "strong"},
            "basis": "synthetic",
            "features": [
                {"name": "silica", "group": "alteration", "headers": ["Silica (sil)", "SIL"]}
            ],
        }
    )
    geology = pd.DataFrame(
        {
            "hole_id": ["A", "A", "B"],
            "from_m": [0.0, 1.0, 0.0],
            "to_m": [1.0, 2.0, 3.0],
            "Silica (sil)": [1, None, None],
            "SIL": [None, None, 3],
        }
    )
    features, structures = read_log_features(geology, spec)
    assert features[["hole_id", "intensity", "source_column"]].values.tolist() == [
        ["A", 1, "Silica (sil)"],
        ["B", 3, "SIL"],
    ]
    assert structures.empty
    with pytest.raises(ValueError, match="off the declared scale"):
        read_log_features(geology.assign(SIL=np.array([np.nan, np.nan, 5.0])), spec)
    angled = spec.model_copy(update={"structure_angle": ("Structure °TCA",)})
    for written in ("45-50", 120):
        with pytest.raises(ValueError, match="not one angle of 0-90"):
            angle = pd.Series([30, written, None], index=geology.index, dtype=object)
            read_log_features(geology.assign(**{"Structure °TCA": angle}), angled)


def test_a_feature_marked_present_without_an_intensity_is_read_as_not_logged():
    # ZHDH2603's transcription writes 'P' where the logsheet marks a mineral in an undivided
    # column: seen, but at no recorded intensity.
    from mining_pipeline.core.drilling.log_features import LogFeatureSpec, read_log_features

    spec = LogFeatureSpec.model_validate(
        {
            "levels": {"0": "none", "1": "weak", "2": "moderate", "3": "strong"},
            "basis": "synthetic",
            "unrated": {"P": "marked present, intensity not recorded"},
            "features": [
                {"name": "pyrite", "group": "mineral", "headers": ["Pyrite (py)"]},
                {"name": "silica", "group": "alteration", "headers": ["Silica (sil)"]},
            ],
        }
    )
    geology = pd.DataFrame(
        {
            "hole_id": ["A", "A", "B"],
            "from_m": [0.0, 1.0, 0.0],
            "to_m": [1.0, 2.0, 3.0],
            "Pyrite (py)": ["P", None, 2],
            "Silica (sil)": [1, None, None],
        }
    )
    notes: list[str] = []
    features, _ = read_log_features(geology, spec, notes)
    assert features[["hole_id", "feature", "intensity"]].values.tolist() == [
        ["A", "silica", 1],
        ["B", "pyrite", 2],
    ]
    assert notes == [
        "A: pyrite ('Pyrite (py)') is marked P in 1 interval(s) (marked present, intensity not "
        "recorded) and rated nowhere, so it is read as not logged"
    ]
    mixed = geology.assign(**{"Pyrite (py)": ["P", 1, 2]})
    with pytest.raises(ValueError, match="mixes intensities with the unrated mark"):
        read_log_features(mixed, spec)
    with pytest.raises(ValueError, match="off the declared scale"):
        read_log_features(geology, spec.model_copy(update={"unrated": {}}))


def test_an_assemblage_a_hole_does_not_log_the_minerals_of_is_not_read_as_absent():
    from pydantic import ValidationError

    from mining_pipeline.core.drilling.log_features import LogFeatureSpec, read_log_assemblages

    base = {
        "levels": {"0": "none", "1": "weak", "2": "moderate", "3": "strong"},
        "basis": "synthetic",
        "features": [
            {"name": name, "group": "alteration", "headers": [name]}
            for name in ("sericite", "pyrite", "silica")
        ],
        "assemblages": [
            {
                "name": "phyllic",
                "label": "phyllic",
                "all_of": {"sericite": 2},
                "any_of": {"pyrite": 1, "silica": 2},
            }
        ],
        "assemblage_basis": "synthetic rule",
    }
    spec = LogFeatureSpec.model_validate(base)
    logged = [
        # Hole A logs all three: sericite with pyrite, then neither pyrite nor enough silica.
        ("A", 0.0, {"sericite": 2, "pyrite": 1, "silica": 0}),
        ("A", 5.0, {"sericite": 2, "pyrite": 0, "silica": 1}),
        # Hole B logs no sericite: strong pyrite cannot show phyllic, but no pyrite and no
        # silica rule it out.
        ("B", 0.0, {"pyrite": 3, "silica": 3}),
        ("B", 4.0, {"pyrite": 0, "silica": 0}),
        # Hole C logs no pyrite: silica short of its level leaves phyllic open, silica at its
        # level shows it, and weak sericite rules it out.
        ("C", 0.0, {"sericite": 2, "silica": 0}),
        ("C", 3.0, {"sericite": 2, "silica": 2}),
        ("C", 6.0, {"sericite": 1, "silica": 2}),
    ]
    features = pd.DataFrame(
        [
            {"hole_id": hole, "from_m": top, "to_m": top + 1.0, "feature": name, "intensity": value}
            for hole, top, values in logged
            for name, value in values.items()
        ]
    )
    found = read_log_assemblages(features, spec)
    assert found[["hole_id", "from_m", "status"]].values.tolist() == [
        ["A", 0.0, "present"],
        ["A", 5.0, "absent"],
        ["B", 0.0, "not_logged"],
        ["B", 4.0, "absent"],
        ["C", 0.0, "not_logged"],
        ["C", 3.0, "present"],
        ["C", 6.0, "absent"],
    ]
    for broken in (
        {"assemblage_basis": ""},
        {"assemblages": [{"name": "x", "label": "x", "all_of": {"chlorite": 1}}]},
        {"assemblages": [{"name": "x", "label": "x", "all_of": {"silica": 5}}]},
        {"assemblages": [{"name": "x", "label": "x"}]},
        {"assemblages": [{"name": "x", "label": "x", "all_of": {"silica": 1}}] * 2},
    ):
        with pytest.raises(ValidationError):
            LogFeatureSpec.model_validate(base | broken)


def test_the_plan_holds_every_declared_area_whole_and_every_hole_with_its_margin():
    from shapely.geometry import box

    from mining_pipeline.products.drill_database_package import plan_extent

    collars = pd.DataFrame(
        {"easting": [1000.0, 2000.0], "northing": [5000.0, 5200.0],
         "toe_easting": [1100.0, 1900.0], "toe_northing": [5000.0, 5300.0]}
    )  # fmt: skip
    # One area reaches north of every hole (Urtiin Gol at Nergui Undur), one lies far south of
    # them with no hole in it, and one holds a hole near its edge.
    areas = [
        ("North", box(1500.0, 5100.0, 1800.0, 6400.0)),
        ("South", box(3000.0, 3000.0, 3500.0, 3200.0)),
        ("Edge", box(950.0, 4990.0, 1200.0, 5100.0)),
    ]
    west, east, south, north = plan_extent(collars, areas, 250.0)
    assert (west, east, south, north) == (700.0, 3750.0, 2750.0, 6650.0)
    for _name, area in areas:
        x0, y0, x1, y1 = area.bounds
        assert west < x0 and x1 < east and south < y0 and y1 < north
    # Without areas the plan holds the holes and their toes with the margin round them.
    assert plan_extent(collars, [], 250.0) == (750.0, 2250.0, 4750.0, 5550.0)


def test_no_two_lithologies_of_one_log_are_drawn_alike():
    from matplotlib.colors import to_hex

    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.drill_database_layers import lithology_column, lithology_styles

    # ZHDH2601's geotechnical log names 29 lithologies, more than the palette's 20 colours.
    names = [f"granodiorite, unit {index}" for index in range(29)]
    styles = lithology_styles(names)
    assert len({(style.colour, style.hatch) for style in styles.values()}) == len(names)
    # The first twenty take twenty colours of their own, unpatterned.
    first = list(styles.values())[:20]
    assert len({style.colour for style in first}) == 20
    assert all(style.hatch is None for style in first)
    assert all(style.hatch for style in list(styles.values())[20:])
    # And so they are drawn down the hole: each pattern in black over its colour, not in it.
    geology = pd.DataFrame(
        {"from_m": np.arange(29.0), "to_m": np.arange(1.0, 30.0), "label": names}
    )
    figure = map_sheets.new_sheet()
    axes = figure.add_axes((0.1, 0.1, 0.15, 0.8))
    axes.set_ylim(29.0, 0.0)
    lithology_column(axes, geology, names, 29.0)
    drawn = [
        (to_hex(fill.get_facecolor()[0]), fill.get_hatch(), to_hex(fill.get_hatchcolor()[0]))
        for fill in axes.collections
    ]
    assert len(set(drawn)) == len(names)
    assert all(hatch_colour == "#000000" for _fill, hatch, hatch_colour in drawn if hatch)


def test_a_lithology_is_named_whole_inside_its_interval_or_left_to_the_key():
    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.drill_database_layers import IntervalName, lithology_column

    name = "Fresh granodiorite, jointed with local broken zones (photo-logged)"
    geology = pd.DataFrame(
        {"from_m": [0.0, 40.0], "to_m": [40.0, 40.5], "label": [name, "Fault gouge"]}
    )
    figure = map_sheets.new_sheet()
    axes = figure.add_axes((0.1, 0.1, 0.15, 0.8))
    axes.set_ylim(100.0, 0.0)
    key = lithology_column(axes, geology, [name, "Fault gouge"], 100.0)
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    written = [item for item in axes.texts if isinstance(item, IntervalName)]
    # Every name is written whole, wrapped to the column; a 0.5 m interval cannot hold its name,
    # which the key carries instead.
    assert [item.get_text().replace("\n", " ") for item in written] == [name, "Fault gouge"]
    assert "..." not in "".join(item.get_text() for item in written)
    assert [item.fits(renderer) for item in written] == [True, False]
    column = axes.get_window_extent(renderer)
    assert written[0].get_window_extent(renderer).x1 <= column.x1
    assert [patch.get_label() for patch in key] == [name, "Fault gouge"]


def test_the_reference_composites_hold_the_converted_readings_beside_the_reference_instruments():
    from mining_pipeline.core.drilling.database_run import DatabaseRun

    composites = pd.DataFrame(
        {
            "hole_id": ["H1", "H1", "H2", "H2"],
            "element": ["Cu"] * 4,
            "value_ppm": [10.0, 10.0, 30.0, 31.0],
            "series": ["Vanta 801119", "Vanta 801119 scale", "Bruker", "Vanta 801119 scale"],
        }
    )
    run = DatabaseRun(
        folder=Path("."),
        run_id="r",
        summary={"core_pxrf": {"reference": "Vanta 801119"}},
        tables={"pXRF_Composites": composites},
    )
    # H2 was read by the Bruker alone: only the reference-scale series carries it, converted.
    assert run.reference_composites()["hole_id"].tolist() == ["H1", "H2"]
    without = DatabaseRun(folder=Path("."), run_id="r", summary={}, tables=run.tables)
    assert len(without.reference_composites()) == 4


def test_every_cell_of_the_summary_table_ends_clear_of_the_next_column(monkeypatch):
    """Nergui Undur's summary ran DTDH2601's core pXRF cell ("... Vanta 804716 19.1") into
    "granitoid 21" and set the headings "Length (m)" and "Sheet depth (m)" touching (documents
    audit of 5 December 2026): the table measured its cells as drawn at 200 dpi, a few per cent
    narrower than the PDF sets them, and kept no room between columns. Every line of every
    cell, measured as the PDF sets its type, ends at least 3 pt before the next column, and a
    long cell wraps between instruments, never inside one."""

    from types import SimpleNamespace

    from matplotlib.textpath import TextToPath

    from mining_pipeline.products import drill_database_package as package
    from mining_pipeline.products import map_sheets

    holes = pd.DataFrame(
        {
            "hole_id": ["DTDH2601", "ZHDH2604"], "easting": [686451.8, 685264.0],
            "northing": [5452041.4, 5452318.0], "elevation_m": [973.8, 908.0],
            "azimuth_deg": [271.8, 50.1], "dip_deg": [60.0, 64.0], "length_m": [221.4, 503.0],
            "collar_sheet_depth_m": [221.4, 503.0],
            "geology_log": [
                "DTDH2603_Geological_Log (2026-10-29).xlsx", "ZHDH2604_Geological_Log.xlsx",
            ],
            "sampling_intervals": [253, 575], "granitoid_composites": [21, 251],
            "skarn_composites": [0, 0],
        }
    )  # fmt: skip
    instruments = pd.DataFrame(
        {
            "hole_id": ["DTDH2601"] * 3 + ["ZHDH2604"],
            "instrument": ["Bruker", "Vanta 801119", "Vanta 804716", "Vanta 801119"],
            "metres_read": [219.4, 21.0, 19.1, 500.5],
        }
    )
    monkeypatch.setattr(package, "_holes_table", lambda _c: holes)
    monkeypatch.setattr(package, "_instruments_table", lambda _c: instruments)
    drawn: list = []
    original = sheet_tables.table

    def table(figure, rows, **kwargs):
        before = len(figure.texts)
        bottom = original(figure, rows, **kwargs)
        drawn.append((figure.texts[before:], kwargs))
        return bottom

    monkeypatch.setattr(sheet_tables, "table", table)
    context = SimpleNamespace(
        spec=SimpleNamespace(project="Test"), classes=("granitoid", "skarn"),
        run=SimpleNamespace(reference="Vanta 801119", holes=[]),
    )  # fmt: skip
    package._summary_sheet(context)  # ty: ignore[invalid-argument-type]
    ((texts, kwargs),) = drawn
    width_in = map_sheets.SHEET_SIZE_IN[0]
    edges = np.cumsum([kwargs["x"], *kwargs["widths"]])
    assert edges[0] >= 0.04 and edges[-1] <= map_sheets.RIGHT_MARGIN + 1e-9
    measure = TextToPath()
    for text in texts:
        column = int(np.argmin(np.abs(edges[:-1] - text.get_position()[0])))
        for line in text.get_text().split("\n"):
            line_pt, _, _ = measure.get_text_width_height_descent(
                line, text.get_fontproperties(), ismath=False
            )
            clear_pt = (edges[column + 1] - edges[column]) * width_in * 72 - line_pt
            assert clear_pt >= 3.0, (text.get_text(), clear_pt)
    cells = {text.get_text() for text in texts}
    assert "Bruker\xa0219.4; Vanta\xa0801119\xa021;\nVanta\xa0804716\xa019.1" in cells


def test_each_log_s_review_is_read_from_its_declaration_and_unknown_where_none_is_made():
    from mining_pipeline.core.drilling.log_review import review_table, statuses

    holes = [
        {
            "hole_id": "A",
            "geology_log": {
                "path": "C:/logs/A.xlsx",
                "review": {
                    "status": "checked",
                    "by": "a geologist",
                    "on": "2026-11-02",
                    "basis": "checked against the core",
                },
            },
        },
        {
            "hole_id": "B",
            "geology_log": {
                "path": "logs\\B.xlsx",
                "review": {"status": "unchecked", "basis": "a typed transcription"},
            },
        },
        {"hole_id": "C", "geology_log": {"path": "C.xlsx"}},
        {"hole_id": "D"},
    ]
    table = review_table(holes)
    assert table[["hole_id", "file", "status"]].to_numpy().tolist() == [
        ["A", "A.xlsx", "checked"],
        ["B", "B.xlsx", "unchecked"],
        ["C", "C.xlsx", "unknown"],
    ]
    assert table.loc[0, "reviewed_by"] == "a geologist"
    assert statuses(table, ["A", "B", "C", "E"]) == {
        "A": "checked", "B": "unchecked", "C": "unknown", "E": "unknown"
    }  # fmt: skip
    assert statuses(None, ["A"]) == {"A": "unknown"}
    with pytest.raises(ValueError, match="status"):
        review_table(
            [{"hole_id": "A", "geology_log": {"path": "a", "review": {"status": "approved"}}}]
        )
    with pytest.raises(ValueError, match="not one of"):
        statuses(table.assign(status="approved"), ["A"])
