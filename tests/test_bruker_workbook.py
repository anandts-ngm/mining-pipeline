"""A team's Bruker workbook: located results completed from the workbook's sheet of readings."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.core.geochemistry.bruker_workbook import read_bruker_workbook
from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    CampaignSpec,
    Population,
    Source,
)
from mining_pipeline.core.geochemistry.pxrf_readers import PXRFError

BLANK = None


def _located():
    # S3 reuses File # 1 from another export; S4 is the team's mean of readings 3 and 4.
    return pd.DataFrame(
        {
            "File #": [1, 2, 1, "3-4 mean", BLANK, "note"],
            "Дээжийн ID": ["S1", "S2", "S3", "S4", "S5", BLANK],
            "Easting": [600000.0, 600100.0, 600200.0, 600300.0, 600400.0, BLANK],
            "Northing": [5400000.0] * 5 + [BLANK],
            "Эх файл": ["a.csv", "a.csv", "b.csv", "b.csv", BLANK, BLANK],
            "Sampling QA/QC": ["Routine sample"] * 5 + [BLANK],
            "Cu": [0.0012, BLANK, 0.0020, 0.0015, BLANK, 0.0099],
            "Zn": [0.0040, 0.0030, BLANK, 0.0050, BLANK, BLANK],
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


def _read(path):
    return read_bruker_workbook(
        path, sheet="located", measurement_sheet="readings", native_unit="%"
    )


def _cell(export, sample, element):
    reading = export.readings.set_index("sample_code").loc[sample, "reading_key"]
    results = export.results
    return results[(results.reading_key == reading) & (results.element == element)].iloc[0]


def test_a_blank_is_below_detection_only_where_its_reading_says_so(tmp_path):
    export = _read(_workbook(tmp_path / "team.xlsx"))
    assert export.readings.sample_code.tolist() == ["S1", "S2", "S3", "S4"]
    below = _cell(export, "S2", "Cu")
    assert below.censored and not below.missing
    assert below.raw_value == "< LOD" and below.source_sheet == "readings"
    assert np.isnan(below.detection_limit_ppm)
    unreported = _cell(export, "S3", "Zn")
    assert unreported.missing and not unreported.censored
    assert _cell(export, "S1", "Cu").concentration_ppm == pytest.approx(12.0)


def test_each_result_takes_the_calibration_of_its_own_export_s_reading(tmp_path):
    export = _read(_workbook(tmp_path / "team.xlsx"))
    readings = export.readings.set_index("sample_code")
    assert readings.loc[["S1", "S2", "S3"], "application"].tolist() == [
        "GeoMining",
        "GeoMining",
        "GeoExploration",
    ]
    assert readings.loc["S3", "method"] == "Oxide3phase"
    # The team's mean of two readings stands as reported and has no single reading behind it.
    assert pd.isna(readings.loc["S4", "application"])
    assert _cell(export, "S4", "Cu").concentration_ppm == pytest.approx(15.0)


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


def _campaign(tmp_path, sources):
    _workbook(tmp_path / "team.xlsx")
    return CampaignSpec(
        name="Two calibrations",
        epsg=32649,
        input_root=tmp_path,
        elements=("Cu", "Zn"),
        populations=tuple(
            Population(id=name, name=name, sources=(source,)) for name, source in sources.items()
        ),
    )


def test_a_population_keeps_only_the_calibration_it_selects(tmp_path):
    basis = "Synthetic calibrations"
    spec = _campaign(
        tmp_path,
        {
            "mining": _source(select={"application": ("GeoMining",)}, select_basis=basis),
            "exploration": _source(select={"application": ("GeoExploration",)}, select_basis=basis),
        },
    )
    samples = process_campaign(spec).samples.set_index("sample_id")
    assert samples[samples.population == "mining"].index.tolist() == ["S1", "S2"]
    assert samples.loc["S2", "Cu_raw"] == "<LOD"
    assert samples[samples.population == "exploration"].index.tolist() == ["S3"]
    assert samples.loc["S3", "Cu_ppm"] == pytest.approx(20.0)


def test_a_selection_must_name_a_field_its_readings_carry_and_keep_one(tmp_path):
    basis = "Synthetic calibrations"
    absent = _campaign(tmp_path, {"area": _source(select={"lab": ("X",)}, select_basis=basis)})
    with pytest.raises(ValueError, match="selects on 'lab'"):
        process_campaign(absent)
    empty = _campaign(
        tmp_path, {"area": _source(select={"application": ("GeoChem",)}, select_basis=basis)}
    )
    with pytest.raises(ValueError, match="selects none"):
        process_campaign(empty)


def test_the_new_source_declarations_need_their_sheet_and_basis():
    with pytest.raises(ValidationError, match="measurement sheet"):
        Source(id="a", path=Path("a.xlsx"), measurement_sheet="readings")
    with pytest.raises(ValidationError, match="selection needs its source basis"):
        Source(id="a", path=Path("a.xlsx"), select={"application": ("GeoMining",)})
    with pytest.raises(ValidationError, match="at least one accepted value"):
        Source(id="a", path=Path("a.xlsx"), select={"application": ()}, select_basis="x")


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
    selected = _source(select={"application": ("GeoExploration",)}, select_basis="Synthetic")
    campaign = CampaignSpec(
        name="Team workbook",
        epsg=32649,
        populations=(Population(id="exploration", name="Exploration", sources=(selected,)),),
        elements=("Cu",),
    )
    (tmp_path / "pxrf.json").write_text(campaign.model_dump_json(), encoding="utf-8")
    spec = {
        "pxrf_spec": "pxrf.json",
        "input_root": ".",
        "population": "exploration",
        "elements": ["Cu"],
        "minimum_detections": 10,
        "pairs_per_bin": 11,
        "lag_m": 50.0,
        "max_distance_m": 400.0,
        "variogram": "spherical",
        "support_relative_variance": 0.9,
    }
    grid = VoxelGrid(origin=(599900.0, 5399900.0, 0.0), cell=50.0, shape=(12, 8, 2))
    surface = surface_indicators(spec, grid, resolve=lambda value: tmp_path / value)
    assert len(surface["samples"]) == count // 2
    assert set(surface["samples"].sample_id) == {f"S{number}" for number in files[::2]}
    assert surface["summary"]["Cu"]["status"] == "estimated"
    assert surface["summary"]["Cu"]["above_fence"] == 2
    assert surface["results"]["Cu"]["probability"].shape == (12, 8)
