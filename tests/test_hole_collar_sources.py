"""Historical collars from ordered collar sources, and analyses recorded below the hole's bottom."""

from __future__ import annotations

import json

import geopandas as gpd
import numpy as np
import openpyxl
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.drilling.drillholes import beyond_recorded_depth
from mining_pipeline.core.drilling.hole_evidence import class_rules, read_hole_evidence
from mining_pipeline.engine.workflows.drill_targeting import hole_source_paths
from tests.helpers.historical import (
    FIELD_SCATTER,
    FIELD_SHIFT,
    MAP_POSITIONS,
    write_drill_specification,
)

EPSG = 32649
ORIGIN = (500_000.0, 5_500_000.0)
BOUNDS = (ORIGIN[0] - 100.0, ORIGIN[1] - 100.0, ORIGIN[0] + 300.0, ORIGIN[1] + 300.0)
PLACEMARKS = "controls.gpkg:placemarks"
#: How far the survey puts DH-3694-7 from where the map correction would: its map position is
#: wrong by itself.
WRONG_MAP_EAST_M = 40.0


def _shifted(number, extra=(0.0, 0.0)):
    x, y, _ = MAP_POSITIONS[number]
    return Point(
        ORIGIN[0] + x + FIELD_SHIFT[0] + extra[0], ORIGIN[1] + y + FIELD_SHIFT[1] + extra[1]
    )


def _specification(tmp_path, survey: dict | None = None, **historical):
    """The test specification, with a collar survey listed before its placemarks if given."""

    path = write_drill_specification(tmp_path, epsg=EPSG, origin=ORIGIN)
    spec = json.loads(path.read_text(encoding="utf-8"))
    if survey is not None:
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"Near_ID": ["C2", "C3", "C7"]},
            geometry=[
                _shifted(2),
                Point(ORIGIN[0] + 900.0, ORIGIN[1]),
                _shifted(7, (WRONG_MAP_EAST_M, 0.0)),
            ],
            crs=EPSG,
        ).to_file(tmp_path / "inputs" / "survey.shp")
        source = {
            "label": "survey",
            "path": "../inputs/survey.shp",
            "name_column": "Near_ID",
            "name_pattern": r"C(\d+)",
            "accuracy_m": 0.1,
            **survey,
        }
        spec["holes"]["historical"]["field_controls"] = [
            source,
            spec["holes"]["historical"]["field_controls"],
        ]
    spec["holes"]["historical"].update(historical)
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return path, spec


def _read(path, spec):
    return read_hole_evidence(
        spec["holes"],
        rules=class_rules(spec["geology"]["classes"]),
        epsg=EPSG,
        bounds=BOUNDS,
        resolve=lambda value: (path.parent / value).resolve(),
        notes=[],
    )


def test_one_collar_source_still_reads_and_every_hole_names_what_placed_it(tmp_path):
    path, spec = _specification(tmp_path)
    holes = _read(path, spec)
    table = holes.holes.set_index("hole_id")
    assert table.loc[["DH-3694-1", "DH-3694-4"], "position_source"].tolist() == [PLACEMARKS] * 2
    assert table.loc["DH-3694-7", "position_source"] == "corrected map position"
    assert table.loc["RC01", "position_source"] == "collars.xlsx:DH collar"
    assert table.loc["DH-3694-1", "correction_control"]
    assert not table.loc["DH-3694-7", "correction_control"]
    assert holes.summary["collar_sources"][0]["placed"] == [f"DH-3694-{n}" for n in (1, 2, 3, 4)]
    assert "field GPS fix from controls.gpkg:placemarks" in table.loc["DH-3694-1", "position_basis"]


def test_the_first_source_that_locates_a_hole_places_it_and_an_exclusion_falls_through(tmp_path):
    reason = "the point labelled C3 is another collar"
    path, spec = _specification(tmp_path, survey={"exclude": {"DH-3694-3": reason}})
    holes = _read(path, spec)
    table = holes.holes.set_index("hole_id")
    assert table.position_source.loc[[f"DH-3694-{n}" for n in (1, 2, 3, 4, 7)]].tolist() == [
        PLACEMARKS,
        "survey",
        PLACEMARKS,
        PLACEMARKS,
        "survey",
    ]
    surveyed = _shifted(2)
    assert (table.loc["DH-3694-2", "easting"], table.loc["DH-3694-2", "northing"]) == (
        pytest.approx(surveyed.x),
        pytest.approx(surveyed.y),
    )
    # The survey's declared 0.1 m accuracy combined with the 5 m site identification.
    assert table.loc["DH-3694-2", "sd_easting_m"] == pytest.approx(np.hypot(0.1, 5.0))
    survey, placemarks = holes.summary["collar_sources"]
    assert survey["placed"] == ["DH-3694-2", "DH-3694-7"]
    assert survey["excluded"] == {"DH-3694-3": reason}
    assert placemarks["superseded"] == ["DH-3694-2"]
    assert placemarks["placed"] == ["DH-3694-1", "DH-3694-3", "DH-3694-4"]
    # A sealed run binds every collar source, not only the first.
    bound = {p.name for p in hole_source_paths(spec, path.parent)}
    assert {"survey.shp", "controls.gpkg"} <= bound


def test_a_hole_whose_own_map_position_is_wrong_stands_at_its_fix_but_corrects_nothing(tmp_path):
    reason = "its map position is wrong by itself"
    survey = {"exclude": {"DH-3694-3": "the point labelled C3 is another collar"}}
    path, spec = _specification(
        tmp_path, survey=survey, correction_exclusions={"DH-3694-7": reason}
    )
    holes = _read(path, spec)
    correction = holes.summary["correction"]
    assert correction["control_holes"] == [f"DH-3694-{n}" for n in (1, 2, 3, 4)]
    assert correction["excluded_controls"] == {"DH-3694-7": reason}
    # Hole 2 is now the survey's point, which carries no scatter; holes 1, 3 and 4 their
    # placemarks.
    offsets = np.array([FIELD_SCATTER[1], (0.0, 0.0), FIELD_SCATTER[3], FIELD_SCATTER[4]])
    assert correction["parameters"] == pytest.approx(np.add(FIELD_SHIFT, offsets.mean(axis=0)))
    table = holes.holes.set_index("hole_id")
    assert table.loc["DH-3694-7", "field_controlled"]
    assert not table.loc["DH-3694-7", "correction_control"]
    assert table.loc["DH-3694-7", "easting"] == pytest.approx(
        _shifted(7, (WRONG_MAP_EAST_M, 0.0)).x
    )

    # As a control the same hole would pull every corrected map position a fifth of its error.
    path, spec = _specification(tmp_path / "with", survey=survey)
    included = _read(path, spec).summary["correction"]
    assert included["parameters"][0] - correction["parameters"][0] == pytest.approx(
        (WRONG_MAP_EAST_M - offsets[:, 0].mean()) / 5.0
    )


def test_declarations_that_would_do_nothing_or_contradict_themselves_are_refused(tmp_path):
    path, spec = _specification(tmp_path, survey={"exclude": {"DH-3694-4": "not surveyed"}})
    with pytest.raises(ValueError, match=r"excludes \['DH-3694-4'\], which it does not locate"):
        _read(path, spec)
    path, spec = _specification(tmp_path / "a", correction_exclusions={"DH-3694-9": "far away"})
    with pytest.raises(ValueError, match="correction_exclusions names field-located holes"):
        _read(path, spec)
    path, spec = _specification(tmp_path / "b", survey={"accuracy_column": "accuracy_m"})
    with pytest.raises(ValueError, match="either accuracy_column or accuracy_m"):
        _read(path, spec)
    path, spec = _specification(tmp_path / "c", survey={"exclude": {"DH-3694-3": " "}})
    with pytest.raises(ValueError, match="every exclusion needs its reason"):
        _read(path, spec)


def test_a_source_locating_one_hole_twice_is_refused(tmp_path):
    path, spec = _specification(tmp_path, survey={})
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Near_ID": ["C2", "C2"]}, geometry=[_shifted(2), _shifted(2, (3.0, 0.0))], crs=EPSG
    ).to_file(tmp_path / "inputs" / "survey.shp")
    with pytest.raises(ValueError, match="locates DH-3694-2 more than once"):
        _read(path, spec)


def _add_sample(register, row):
    workbook = openpyxl.load_workbook(register)
    workbook["Сорьц"].append(row)
    workbook.save(register)


def test_a_sample_recorded_below_the_bottom_of_its_hole_is_set_aside_not_composited(tmp_path):
    path, spec = _specification(tmp_path)
    # DH-3694-7 is 57.6 m deep. C-2001 is recorded from 1.0 to 80.0 m, so it overlaps C-2000
    # (0-1.5 m), and the overlap would withhold both from the composites.
    sample = ["DH-3694-7", "C-2001", 1.0, 80.0, 79.0, 0.5, *[None] * 8, "спектральный", "raw"]
    _add_sample(path.parent.parent / "inputs" / "register.xlsx", [*sample, "order", None, None])
    holes = _read(path, spec)
    assert holes.set_aside.to_dict("records") == [
        {
            "hole_id": "DH-3694-7",
            "source": "historical analysis",
            "sample_id": "C-2001",
            "from_m": 1.0,
            "to_m": 80.0,
            "depth_m": pytest.approx(np.nan, nan_ok=True),
            "hole_length_m": 57.6,
            "elements": "Cu",
            "analyses": 1,
            "reason": "1-80 m ends below the hole's recorded depth of 57.6 m",
            "treatment": "set aside",
        }
    ]
    assert holes.summary["set_aside_samples"] == 1
    assert "C-2001" not in set(holes.analyses.sample_id)
    seven = holes.composites[holes.composites.hole_id == "DH-3694-7"]
    assert seven[["from_m", "to_m", "value"]].to_numpy().tolist() == [
        [0.0, 2.0, pytest.approx(0.08)]
    ]
    assert holes.summary["withheld_interval_analyses"] == 0


def test_an_analysis_the_compositing_withholds_is_listed_and_not_marked_composited(tmp_path):
    path, spec = _specification(tmp_path)
    register = path.parent.parent / "inputs" / "register.xlsx"
    # Inside the 57.6 m of DH-3694-7, C-2001 (1-3 m) overlaps C-2000 (0-1.5 m), so neither can
    # be composited, and C-2002 is recorded upside down. C-2003 only touches C-2001.
    for sample, start, end in (("C-2001", 1.0, 3.0), ("C-2002", 9.0, 8.0), ("C-2003", 3.0, 5.0)):
        values = [start, end, abs(end - start), 0.5, *[None] * 8, "спектральный", "raw"]
        _add_sample(register, ["DH-3694-7", sample, *values, "order", None, None])
    holes = _read(path, spec)
    seven = holes.analyses[holes.analyses.hole_id == "DH-3694-7"].set_index("sample_id")
    assert seven.composited.to_dict() == {
        "C-2000": False,
        "C-2001": False,
        "C-2002": False,
        "C-2003": True,
    }
    composites = holes.composites[holes.composites.hole_id == "DH-3694-7"]
    assert composites[["from_m", "to_m", "value"]].to_numpy().tolist() == [
        [2.0, 4.0, pytest.approx(0.5)],
        [4.0, 6.0, pytest.approx(0.5)],
    ]
    listed = holes.set_aside.set_index("sample_id")
    assert listed.treatment.tolist() == ["withheld from composites"] * 3
    assert listed.reason.to_dict() == {
        "C-2000": "overlapping interval: overlaps 1-3 m",
        "C-2001": "overlapping interval: overlaps 0-1.5 m",
        "C-2002": "invalid depth interval: 9 to 8 m",
    }
    assert listed.loc["C-2001", ["from_m", "to_m", "elements", "analyses"]].tolist() == [
        1.0,
        3.0,
        "Cu",
        1,
    ]
    assert holes.summary["withheld_interval_analyses"] == 3
    assert holes.summary["withheld_intervals"] == {
        "invalid depth interval": 1,
        "overlapping interval": 2,
    }
    assert holes.summary["set_aside_analyses"] == 0
    # Whatever is marked composited lies in a composite of its hole, element and source.
    for row in holes.analyses[holes.analyses.composited].itertuples():
        inside = holes.composites[
            (holes.composites.hole_id == row.hole_id)
            & (holes.composites.element == row.element)
            & (holes.composites.source == row.source)
            & (holes.composites.from_m < row.to_m)
            & (holes.composites.to_m > row.from_m)
        ]
        assert len(inside), row.sample_id


def test_depths_are_judged_against_the_recorded_bottom_of_each_hole():
    table = pd.DataFrame(
        {
            "hole_id": ["A", "A", "A", "A", "B"],
            "from_m": [0.0, 95.0, 120.0, np.nan, 500.0],
            "to_m": [5.0, 100.0, 125.0, np.nan, 510.0],
            "depth_m": [np.nan, np.nan, np.nan, 100.0, np.nan],
        }
    )
    reasons = beyond_recorded_depth(table, {"A": 100.0}, point_column="depth_m")
    # Ending exactly at the bottom is inside the hole; a hole without a recorded depth is not
    # judged.
    assert reasons.tolist() == [
        "",
        "",
        "120-125 m starts below the hole's recorded depth of 100 m",
        "",
        "",
    ]
