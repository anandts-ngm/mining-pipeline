"""A team's Bruker workbook: located results completed from the workbook's sheet of readings."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.core.geochemistry.bruker_workbook import named_readings, read_bruker_workbook
from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    CampaignSpec,
    Population,
    Source,
)
from mining_pipeline.core.geochemistry.pxrf_readers import PXRFError

BLANK = None
BASIS = "Synthetic calibrations"


def _located():
    # S3 reuses File # 1 from another export; S4 is the team's mean of readings 3 and 4. S5 has
    # no reading, the "note" row no sample, S6's text no values and S7's text no reading number:
    # none of the four is a result.
    return pd.DataFrame(
        {
            "File #": [1, 2, 1, "3-4 mean", BLANK, "note", "7-8 mean", "see log"],
            "Дээжийн ID": ["S1", "S2", "S3", "S4", "S5", BLANK, "S6", "S7"],
            "Easting": [
                600000.0,
                600100.0,
                600200.0,
                600300.0,
                600400.0,
                BLANK,
                600500.0,
                600600.0,
            ],
            "Northing": [5400000.0] * 5 + [BLANK, 5400000.0, 5400000.0],
            "Эх файл": ["a.csv", "a.csv", "b.csv", "b.csv", BLANK, BLANK, "b.csv", "b.csv"],
            "Sampling QA/QC": ["Routine sample"] * 5 + [BLANK] + ["Routine sample"] * 2,
            "Cu": [0.0012, BLANK, 0.0020, 0.0015, BLANK, 0.0099, BLANK, 0.0030],
            "Zn": [0.0040, 0.0030, BLANK, 0.0050, BLANK, BLANK, BLANK, BLANK],
        }
    )


def _measured():
    return pd.DataFrame(
        {
            "File #": [1, 2, 1, 3, 4],
            "Эх файл": ["a.csv", "a.csv", "b.csv", "b.csv", "b.csv"],
            "Application": ["GeoMining", "GeoMining"] + ["GeoExploration"] * 3,
            "Method": ["OxideConcentrates", "OxideConcentrates"] + ["Oxide3phase"] * 3,
            "Cu": [0.0012, "< LOD", 0.0020, 0.0014, 0.0016],
            "Zn": [0.0040, 0.0030, BLANK, 0.0049, 0.0051],
        }
    )


def _workbook(path, located=None, measured=None):
    with pd.ExcelWriter(path) as writer:
        (_located() if located is None else located).to_excel(
            writer, sheet_name="located", index=False
        )
        (_measured() if measured is None else measured).to_excel(
            writer, sheet_name="readings", index=False
        )
    return path


def _read(path, **declarations):
    return read_bruker_workbook(
        path, sheet="located", measurement_sheet="readings", native_unit="%", **declarations
    )


def _cell(export, sample, element):
    reading = export.readings.set_index("sample_code").loc[sample, "reading_key"]
    results = export.results
    return results[(results.reading_key == reading) & (results.element == element)].iloc[0]


def test_a_located_file_number_names_its_readings():
    assert named_readings(288) == (288,)
    assert named_readings("302-303 mean") == (302, 303)
    assert named_readings("36, 288") == (36, 288)
    assert named_readings("see log") == ()


def test_a_blank_is_below_detection_only_where_its_reading_says_so(tmp_path):
    export = _read(_workbook(tmp_path / "team.xlsx"))
    assert export.readings.sample_code.tolist() == ["S1", "S2", "S3", "S4"]
    below = _cell(export, "S2", "Cu")
    assert below.censored and not below.missing
    assert below.raw_value == "< LOD" and below.source_sheet == "readings"
    assert below.censoring_basis == "measurement_sheet"
    assert np.isnan(below.detection_limit_ppm)
    unreported = _cell(export, "S3", "Zn")
    assert unreported.missing and not unreported.censored
    assert _cell(export, "S1", "Cu").concentration_ppm == pytest.approx(12.0)


def test_each_result_takes_the_calibration_of_its_own_readings(tmp_path):
    export = _read(_workbook(tmp_path / "team.xlsx"))
    readings = export.readings.set_index("sample_code")
    assert readings.application.tolist() == [
        "GeoMining",
        "GeoMining",
        "GeoExploration",
        "GeoExploration",
    ]
    assert readings.loc["S3", "method"] == "Oxide3phase"
    # The team's mean stands as reported and records both readings behind it.
    assert readings.loc["S4", "measurement_records"] == "5;6"
    assert _cell(export, "S4", "Cu").concentration_ppm == pytest.approx(15.0)
    measured = _measured()
    measured.loc[4, "Application"] = "GeoMining"
    mixed = _read(_workbook(tmp_path / "mixed.xlsx", measured=measured))
    assert pd.isna(mixed.readings.set_index("sample_code").loc["S4", "application"])


def test_a_result_without_its_reading_is_refused_unless_declared(tmp_path):
    located = pd.concat(
        [_located(), _located().iloc[[0]].assign(**{"File #": 9, "Дээжийн ID": "S8"})],
        ignore_index=True,
    )
    path = _workbook(tmp_path / "unmatched.xlsx", located=located)
    with pytest.raises(PXRFError, match=r"have no reading on sheet 'readings' \(\['S8'\]\)"):
        _read(path)
    export = _read(path, unmatched_readings={"S8": "Read again and recorded elsewhere"})
    readings = export.readings.set_index("sample_code")
    assert pd.isna(readings.loc["S8", "measurement_records"])
    assert pd.isna(readings.loc["S8", "application"])
    with pytest.raises(PXRFError, match="matched or absent"):
        _read(path, unmatched_readings={"S8": "Elsewhere", "S1": "Not so"})
    elsewhere = _measured().assign(**{"File #": [91, 92, 93, 94, 95]})
    path = _workbook(tmp_path / "other.xlsx", measured=elsewhere)
    with pytest.raises(PXRFError, match="have no reading"):
        _read(path)
    declared = dict.fromkeys(("S1", "S2", "S3", "S4"), "Elsewhere")
    with pytest.raises(PXRFError, match="no result on sheet 'located' is on sheet"):
        _read(path, unmatched_readings=declared)


def test_sheets_that_disagree_on_a_reading_are_refused(tmp_path):
    measured = _measured()
    measured.loc[0, "Cu"] = 0.0013
    with pytest.raises(PXRFError, match="disagree on Cu"):
        _read(_workbook(tmp_path / "number.xlsx", measured=measured))
    located = _located()
    located.loc[2, "Cu"] = BLANK
    with pytest.raises(PXRFError, match="disagree on Cu"):
        _read(_workbook(tmp_path / "blank.xlsx", located=located))
    located = _located().astype({"Cu": object})
    located.loc[0, "Cu"] = "< LOD"
    with pytest.raises(PXRFError, match="disagree on Cu"):
        _read(_workbook(tmp_path / "below.xlsx", located=located))
    measured = pd.concat([_measured(), _measured().iloc[[1]]], ignore_index=True)
    with pytest.raises(PXRFError, match="more than once"):
        _read(_workbook(tmp_path / "repeat.xlsx", measured=measured))


def test_a_reading_repeated_with_and_without_its_export_file_is_named(tmp_path):
    unnamed = _measured().iloc[[0, 0]].assign(**{"Эх файл": BLANK})
    measured = pd.concat([_measured(), _measured().iloc[[0]], unnamed], ignore_index=True)
    with pytest.raises(PXRFError, match=r"more than once: \[\(1, None\), \(1, 'a.csv'\)\]"):
        _read(_workbook(tmp_path / "repeat.xlsx", measured=measured))


def test_declared_blanks_are_below_detection_but_a_reading_s_own_entry_wins(tmp_path):
    path = _workbook(tmp_path / "team.xlsx")
    export = _read(path, blank_below_detection=("Cu", "Zn"))
    declared = _cell(export, "S3", "Zn")
    assert declared.censored and not declared.missing
    assert declared.censoring_basis == "declared_blank" and np.isnan(declared.detection_limit_ppm)
    assert _cell(export, "S2", "Cu").censoring_basis == "measurement_sheet"
    assert _cell(_read(path, blank_below_detection=("Cu",)), "S3", "Zn").missing
    with pytest.raises(PXRFError, match="absent"):
        _read(path, blank_below_detection=("Hg",))


def test_blanks_are_declared_below_detection_only_in_a_table_of_declared_unit(tmp_path):
    # Without a unit no value of the table is read, its own "< LOD" included, so a blank
    # declared below detection would describe nothing.
    with pytest.raises(ValidationError, match="need the table's native_unit"):
        Source(
            id="a",
            path=Path("a.xlsx"),
            sheet="s",
            blank_below_detection=("Cu",),
            blank_basis="Synthetic template",
        )
    path = _workbook(tmp_path / "team.xlsx")
    with pytest.raises(PXRFError, match="declares no unit"):
        read_bruker_workbook(
            path, sheet="located", measurement_sheet="readings", blank_below_detection=("Cu",)
        )


def _source(**fields):
    return Source(
        id="located",
        path=Path("team.xlsx"),
        sheet="located",
        measurement_sheet="readings",
        native_unit="%",
        unit_basis="Synthetic wt.% table",
        **fields,
    )


def _campaign(tmp_path, sources, measured=None):
    _workbook(tmp_path / "team.xlsx", measured=measured)
    return CampaignSpec(
        name="Two calibrations",
        epsg=32649,
        input_root=tmp_path,
        elements=("Cu", "Zn"),
        populations=tuple(
            Population(id=name, name=name, sources=(source,)) for name, source in sources.items()
        ),
    )


def _calibration(value, **fields):
    return _source(select={"application": (value,)}, select_basis=BASIS, **fields)


def test_populations_split_a_sheet_by_calibration_and_record_what_they_leave(tmp_path):
    spec = _campaign(
        tmp_path,
        {"mining": _calibration("GeoMining"), "exploration": _calibration("GeoExploration")},
    )
    data = process_campaign(spec)
    samples = data.samples.set_index("sample_id")
    assert samples[samples.population == "mining"].index.tolist() == ["S1", "S2"]
    assert samples.loc["S2", "Cu_raw"] == "<LOD"
    assert samples[samples.population == "exploration"].index.tolist() == ["S3", "S4"]
    records = {r.get("population"): r for r in data.provenance["sources"]}
    assert records["exploration"]["selection"]["left_to_other_sources"] == {"GeoMining": 2}
    assert records["exploration"]["measurement"]["matched_results"] == 2
    assert records["mining"]["measurement"]["matched_results"] == 2


def test_selections_over_one_sheet_must_partition_it(tmp_path):
    with pytest.raises(ValidationError, match="two sources select"):
        _campaign(tmp_path, {"one": _calibration("GeoMining"), "two": _calibration("GeoMining")})
    alone = _campaign(tmp_path, {"exploration": _calibration("GeoExploration")})
    with pytest.raises(ValueError, match=r"no source selects \(\['S1', 'S2'\]\)"):
        process_campaign(alone)
    reason = {"S1": "Other calibration", "S2": "Other calibration"}
    declared = _campaign(
        tmp_path, {"exploration": _calibration("GeoExploration", unselected_readings=reason)}
    )
    record = next(r for r in process_campaign(declared).provenance["sources"] if r.get("selection"))
    assert record["selection"]["declared_unselected"] == ["S1", "S2"]
    stale = {**reason, "S3": "Not left out"}
    with pytest.raises(ValueError, match="does not"):
        process_campaign(
            _campaign(
                tmp_path, {"exploration": _calibration("GeoExploration", unselected_readings=stale)}
            )
        )
    # A mean of readings in two calibrations has none, so it falls in no population unless declared.
    measured = _measured()
    measured.loc[4, "Application"] = "GeoMining"
    split = {"mining": _calibration("GeoMining"), "exploration": _calibration("GeoExploration")}
    with pytest.raises(ValueError, match=r"no source selects \(\['S4'\]\)"):
        process_campaign(_campaign(tmp_path, split, measured=measured))


def test_calibrations_of_one_sheet_declare_what_neither_takes_alike(tmp_path):
    # Each source reads the whole sheet before it selects, so a reading neither calibration
    # takes, or one with no reading on the measurement sheet, is met by both sources.
    measured = _measured()
    measured.loc[4, "Application"] = "GeoMining"
    left = {"S4": "A mean of readings in two calibrations"}
    one_sided = {
        "mining": _calibration("GeoMining"),
        "exploration": _calibration("GeoExploration", unselected_readings=left),
    }
    with pytest.raises(ValidationError, match="must declare the same unselected readings"):
        _campaign(tmp_path, one_sided, measured=measured)
    both = {
        "mining": _calibration("GeoMining", unselected_readings=left),
        "exploration": _calibration("GeoExploration", unselected_readings=left),
    }
    data = process_campaign(_campaign(tmp_path, both, measured=measured))
    records = {r.get("population"): r for r in data.provenance["sources"]}
    assert records["mining"]["selection"]["declared_unselected"] == ["S4"]
    assert records["exploration"]["selection"]["declared_unselected"] == ["S4"]
    assert records["exploration"]["measurement"]["matched_results"] == 1
    unmatched = {"S4": "Recorded elsewhere"}
    with pytest.raises(ValidationError, match="must declare the same unmatched readings"):
        _campaign(
            tmp_path,
            {
                "mining": _calibration("GeoMining", unselected_readings=left),
                "exploration": _calibration(
                    "GeoExploration", unselected_readings=left, unmatched_readings=unmatched
                ),
            },
            measured=measured,
        )


def test_a_selection_must_name_a_field_its_readings_carry_and_keep_one(tmp_path):
    absent = _campaign(tmp_path, {"area": _source(select={"lab": ("X",)}, select_basis=BASIS)})
    with pytest.raises(ValueError, match="selects on 'lab'"):
        process_campaign(absent)
    sources = {
        "mining": _calibration("GeoMining"),
        "exploration": _calibration("GeoExploration"),
        "chemistry": _calibration("GeoChem"),
    }
    with pytest.raises(ValueError, match="selects none"):
        process_campaign(_campaign(tmp_path, sources))


def test_the_new_source_declarations_need_their_sheet_and_basis():
    with pytest.raises(ValidationError, match="measurement sheet completes"):
        Source(id="a", path=Path("a.xlsx"), measurement_sheet="readings")
    with pytest.raises(ValidationError, match="declared against a measurement sheet"):
        Source(id="a", path=Path("a.xlsx"), sheet="s", unmatched_readings={"S1": "x"})
    with pytest.raises(ValidationError, match="blanks below detection need"):
        Source(id="a", path=Path("a.xlsx"), sheet="s", blank_below_detection=("Cu",))
    with pytest.raises(ValidationError, match="selection needs its source basis"):
        Source(id="a", path=Path("a.xlsx"), select={"application": ("GeoMining",)})
    with pytest.raises(ValidationError, match="one field and at least one accepted value"):
        Source(id="a", path=Path("a.xlsx"), select={"application": ()}, select_basis="x")
    with pytest.raises(ValidationError, match="one field and at least one accepted value"):
        Source(id="a", path=Path("a.xlsx"), select={"a": ("x",), "b": ("y",)}, select_basis="x")
    with pytest.raises(ValidationError, match="declared against a selection"):
        Source(id="a", path=Path("a.xlsx"), unselected_readings={"S1": "x"})


def test_the_drill_surface_source_reads_one_calibration_of_a_team_workbook(tmp_path):
    from mining_pipeline.core.geochemistry.surface_indicators import surface_indicators
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    count = 60
    copper = np.random.default_rng(7).lognormal(np.log(10.0), 0.3, count)
    copper[:3] = [200.0, 300.0, 250.0]
    wt_pct = np.round(copper / 10_000, 4)
    files = np.arange(1, count + 1)
    calibration = np.where(files % 2 == 1, "GeoExploration", "GeoMining")
    located = pd.DataFrame(
        {
            "File #": files,
            "Дээжийн ID": [f"S{number}" for number in files],
            "Easting": 600000.0 + 50.0 * ((files - 1) % 10),
            "Northing": 5400000.0 + 50.0 * ((files - 1) // 10),
            "Эх файл": "a.csv",
            "Sampling QA/QC": "Routine sample",
            "Cu": wt_pct,
        }
    )
    measured = pd.DataFrame(
        {"File #": files, "Эх файл": "a.csv", "Application": calibration, "Cu": wt_pct}
    )
    _workbook(tmp_path / "team.xlsx", located=located, measured=measured)
    campaign = CampaignSpec(
        name="Team workbook",
        epsg=32649,
        populations=tuple(
            Population(id=name, name=name, sources=(_calibration(value),))
            for name, value in (("exploration", "GeoExploration"), ("mining", "GeoMining"))
        ),
        elements=("Cu",),
    )
    (tmp_path / "pxrf.json").write_text(
        campaign.model_dump_json(exclude_defaults=True), encoding="utf-8"
    )
    spec = {
        "populations": {
            "soil": {"pxrf_spec": "pxrf.json", "input_root": ".", "population": "exploration"}
        },
        "elements": {"Cu": {"population": "soil", "basis": "Synthetic"}},
        "minimum_detections": 10,
        "pairs_per_bin": 11,
        "lag_m": 50.0,
        "max_distance_m": 400.0,
        "variogram": "spherical",
        "support_relative_variance": 0.9,
    }
    grid = VoxelGrid(origin=(599900.0, 5399900.0, 0.0), cell=50.0, shape=(12, 8, 2))
    surface = surface_indicators(spec, grid, resolve=lambda value: tmp_path / value)
    samples = surface["samples"]["soil"]
    assert len(samples) == count // 2
    assert set(samples.sample_id) == {f"S{number}" for number in files[::2]}
    assert surface["summary"]["elements"]["Cu"]["status"] == "estimated"
    assert surface["summary"]["elements"]["Cu"]["above_fence"] == 2
    assert surface["results"]["Cu"]["probability"].shape == (12, 8)
