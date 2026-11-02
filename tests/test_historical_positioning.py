"""Historical collars placed by as many field-located holes as an area has, from none to many."""

from __future__ import annotations

import json
import math

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.drilling import hole_support
from mining_pipeline.core.drilling.hole_evidence import class_rules, read_hole_evidence
from mining_pipeline.core.drilling.positions import position_draws
from tests.helpers.historical import write_drill_specification

EPSG = 32649
ORIGIN = (500_000.0, 5_500_000.0)
BOUNDS = (ORIGIN[0] - 500.0, ORIGIN[1] - 500.0, ORIGIN[0] + 4_000.0, ORIGIN[1] + 4_000.0)
IDENTIFICATION_SD_M = 5.0
MAP_ERROR = {
    "scatter_sd_m": 13.0,
    "offset_sd_m": 60.0,
    "basis": "the same map's leave-one-out scatter and offsets where it was checked",
}

#: A Zuun-like control set: the map stands 51 m west and 68 m south of the ground, the field
#: fixes scatter about that offset by several metres (more north-south than east-west), two
#: holes' own map positions are wrong by 50 and 96 m, and four holes were never found.
#: Hole number -> (map easting, map northing offset from the origin), and for a field-located
#: hole its fix's scatter about the common offset and its stated accuracy.
ZUUN_SHIFT = (51.0, 68.0)
ZUUN_FIXES = {
    1: (310.0, 2620.0, (3.1, -12.4), 3.0),
    20: (540.0, 2380.0, (-6.2, 9.7), 3.0),
    21: (700.0, 2200.0, (50.0, 0.0), 0.1),
    22: (910.0, 2110.0, (8.4, 15.3), 0.1),
    23: (1220.0, 1870.0, (-2.7, -18.9), 0.1),
    24: (1480.0, 1560.0, (11.9, 4.2), 3.0),
    26: (1750.0, 1310.0, (-9.3, -7.8), 0.1),
    28: (2030.0, 1090.0, (4.6, 21.5), 3.0),
    30: (2290.0, 820.0, (-13.1, 2.4), 0.1),
    32: (2570.0, 600.0, (7.7, -14.6), 0.1),
    33: (2810.0, 380.0, (-1.8, 11.1), 0.1),
    34: (3050.0, 150.0, (5.5, -3.9), 0.1),
    36: (1100.0, 600.0, (-4.4, 8.8), 3.0),
    38: (2400.0, 1500.0, (0.0, -96.0), 0.1),
}
ZUUN_MAP_ONLY = {
    7: (1600.0, 1700.0),
    27: (900.0, 1000.0),
    29: (2200.0, 400.0),
    31: (400.0, 2000.0),
}
ZUUN_EXCLUSIONS = {
    "DH-3694-21": "its own map position is 50 m west of its fix",
    "DH-3694-38": "its own map position is 96 m north of its fix",
}
#: What the leave-one-out correction gave this control set before controls could be too few
#: (commit 966b0e5), to the last bit: the correction record, and per hole the easting,
#: northing and their standard deviations.
ZUUN_CORRECTION = (
    '{"model": "translation", "parameters": [51.3083333333343, 69.28333333328676], '
    '"controls": 12, "control_holes": ["DH-3694-1", "DH-3694-20", "DH-3694-22", "DH-3694-23", '
    '"DH-3694-24", "DH-3694-26", "DH-3694-28", "DH-3694-30", "DH-3694-32", "DH-3694-33", '
    '"DH-3694-34", "DH-3694-36"], "excluded_controls": {"DH-3694-21": "its own map position is '
    '50 m west of its fix", "DH-3694-38": "its own map position is 96 m north of its fix"}, '
    '"residual_rms_m": [7.403654315420692, 12.230074497832046], "prediction_sd_m": '
    '[8.076713798640764, 13.341899452180431], "loo_rms_m": 15.596140124314303, "alternative": '
    '{"model": "similarity", "loo_rms_m": 16.954466431574442}, "basis": "field fixes of '
    'historical holes against their digitised map positions"}'
)
_FIX_3 = 5.830951894845301
_FIX_01 = 5.000999900019995
_LOO = (8.076713798640764, 13.341899452180431)
ZUUN_POSITIONS = {
    "DH-3694-1": (500364.1, 5502675.6, _FIX_3, _FIX_3),
    "DH-3694-20": (500584.8, 5502457.7, _FIX_3, _FIX_3),
    "DH-3694-21": (500801.0, 5502268.0, _FIX_01, _FIX_01),
    "DH-3694-22": (500969.4, 5502193.3, _FIX_01, _FIX_01),
    "DH-3694-23": (501268.3, 5501919.1, _FIX_01, _FIX_01),
    "DH-3694-24": (501542.9, 5501632.2, _FIX_3, _FIX_3),
    "DH-3694-26": (501791.7, 5501370.2, _FIX_01, _FIX_01),
    "DH-3694-27": (500951.30833333335, 5501069.283333333, *_LOO),
    "DH-3694-28": (502085.6, 5501179.5, _FIX_3, _FIX_3),
    "DH-3694-29": (502251.30833333335, 5500469.283333333, *_LOO),
    "DH-3694-30": (502327.9, 5500890.4, _FIX_01, _FIX_01),
    "DH-3694-31": (500451.30833333335, 5502069.283333333, *_LOO),
    "DH-3694-32": (502628.7, 5500653.4, _FIX_01, _FIX_01),
    "DH-3694-33": (502859.2, 5500459.1, _FIX_01, _FIX_01),
    "DH-3694-34": (503106.5, 5500214.1, _FIX_01, _FIX_01),
    "DH-3694-36": (501146.6, 5500676.8, _FIX_3, _FIX_3),
    "DH-3694-38": (502451.0, 5501472.0, _FIX_01, _FIX_01),
    "DH-3694-7": (501651.30833333335, 5501769.283333333, *_LOO),
}
ZUUN_CORRECTED_BASIS = (
    "map position corrected by the translation fitted to 12 field-located holes (leave-one-out "
    "scatter 8.1 m E, 13.3 m N); trajectory unsurveyed, vertical with random-walk deviation"
)


def _area(tmp_path, map_only, fixes, shift=(0.0, 0.0), **historical):
    """A specification whose historical holes are ``map_only`` and the field-located ``fixes``.

    Every hole has a map position; a fixed hole's field point is that position moved by
    ``shift`` and its own scatter. Without fixes the specification names no collar source.
    """

    path = write_drill_specification(tmp_path, epsg=EPSG, origin=ORIGIN)
    inputs = tmp_path / "inputs"
    placed = {n: (dx, dy) for n, (dx, dy, *_rest) in fixes.items()} | map_only
    pd.DataFrame(
        [
            {
                "hole_id": f"DH-3694-{number}",
                "easting": ORIGIN[0] + dx,
                "northing": ORIGIN[1] + dy,
                "depth": 100.0,
            }
            for number, (dx, dy) in placed.items()
        ]
    ).to_csv(inputs / "map_positions.csv", index=False)
    spec = json.loads(path.read_text(encoding="utf-8"))
    (inputs / "controls.gpkg").unlink()
    if fixes:
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "name": [f"C{number}" for number in fixes],
                "accuracy_m": [accuracy for *_rest, accuracy in fixes.values()],
            },
            geometry=[
                Point(ORIGIN[0] + dx + shift[0] + ex, ORIGIN[1] + dy + shift[1] + ey)
                for dx, dy, (ex, ey), _accuracy in fixes.values()
            ],
            crs=EPSG,
        ).to_file(inputs / "controls.gpkg", layer="placemarks", driver="GPKG")
    else:
        spec["holes"]["historical"]["field_controls"] = []
    spec["holes"]["historical"].update(historical)
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return path, spec


def _read(path, spec, bounds=BOUNDS, notes=None):
    return read_hole_evidence(
        spec["holes"],
        rules=class_rules(spec["geology"]["classes"]),
        epsg=EPSG,
        bounds=bounds,
        resolve=lambda value: (path.parent / value).resolve(),
        notes=[] if notes is None else notes,
    )


def _historical(evidence):
    table = evidence.holes[evidence.holes.role == "historical"].set_index("hole_id")
    return table.sort_index()


def _at(dx, dy):
    return (ORIGIN[0] + dx, ORIGIN[1] + dy)


def _close(found, expected) -> bool:
    """Whether two nested results agree: numbers to a relative 1e-9, everything else exactly."""

    if isinstance(expected, dict):
        return (
            isinstance(found, dict)
            and found.keys() == expected.keys()
            and all(_close(found[key], expected[key]) for key in expected)
        )
    if isinstance(expected, (list, tuple)):
        return (
            isinstance(found, (list, tuple))
            and len(found) == len(expected)
            and all(_close(a, b) for a, b in zip(found, expected, strict=True))
        )
    if isinstance(expected, float) and not isinstance(found, bool):
        return found == pytest.approx(expected, rel=1e-9, abs=1e-9)
    return found == expected


def test_a_zuun_like_control_set_places_every_hole_exactly_as_before(tmp_path):
    path, spec = _area(
        tmp_path,
        ZUUN_MAP_ONLY,
        ZUUN_FIXES,
        ZUUN_SHIFT,
        correction_exclusions=ZUUN_EXCLUSIONS,
    )
    notes: list[str] = []
    evidence = _read(path, spec, notes=notes)
    table = _historical(evidence)
    # Least squares on another processor's maths library differs in the last digits, so the
    # numbers are held to a relative 1e-9 and everything else exactly.
    assert _close(evidence.summary["correction"], json.loads(ZUUN_CORRECTION))
    assert _close(
        {
            hole: (row.easting, row.northing, row.sd_easting_m, row.sd_northing_m)
            for hole, row in table.iterrows()
        },
        ZUUN_POSITIONS,
    )
    corrected = [f"DH-3694-{n}" for n in ZUUN_MAP_ONLY]
    assert set(table.loc[corrected, "position_basis"]) == {ZUUN_CORRECTED_BASIS}
    assert set(table.loc[corrected, "position_source"]) == {"corrected map position"}
    assert notes == []
    # Leave-one-out's spread is drawn for each hole on its own, so no draw changes.
    assert {p.map_offset_sd_m for p in evidence.positions().values()} == {(0.0, 0.0)}
    placement = evidence.summary["historical_placement"]
    assert (placement["field_fixes"], placement["corrected_map_positions"]) == (14, 4)
    assert not placement["declared_map_error_used"]
    assert "with its leave-one-out scatter of 8.1 m E and 13.3 m N" in placement["statement"]


def test_holes_all_located_in_the_field_need_no_map_correction(tmp_path):
    # Sant: three holes, each found with a handheld GPS good to 4 m, and no map error declared.
    fixes = {
        48: (100.0, 100.0, (0.4, -0.2), 4.0),
        49: (300.0, 180.0, (-0.3, 0.5), 4.0),
        50: (220.0, 400.0, (0.1, 0.3), 4.0),
    }
    # One register hole with analyses, found as well, so the evidence has its usual tables.
    fixes[1] = (150.0, 260.0, (0.0, 0.0), 4.0)
    path, spec = _area(tmp_path, {}, fixes, shift=(55.0, 61.0))
    notes: list[str] = []
    evidence = _read(path, spec, notes=notes)
    table = _historical(evidence)
    for number, (dx, dy, (ex, ey), _accuracy) in fixes.items():
        row = table.loc[f"DH-3694-{number}"]
        assert (row.easting, row.northing) == pytest.approx(_at(dx + 55.0 + ex, dy + 61.0 + ey))
        # Its stated accuracy combined with the site identification, as for any field fix.
        assert row.sd_easting_m == row.sd_northing_m == pytest.approx(math.hypot(4.0, 5.0))
        assert row.position_source == "controls.gpkg:placemarks"
    correction = evidence.summary["correction"]
    assert correction["model"] is None and correction["controls"] == 4
    assert correction["reason"].startswith("every historical hole with a map position was")
    placement = evidence.summary["historical_placement"]
    assert placement["field_fixes"] == 4 and placement["corrected_map_positions"] == 0
    assert placement["statement"].startswith("All 4 historical holes in the extent stand at")
    assert notes == []


def test_a_hole_outside_the_extent_never_asks_for_a_map_error(tmp_path):
    # Two located holes in the extent, and map-only holes of another area far beyond it: the
    # translation of two controls places those, and no map error is declared, but the run uses
    # none of them.
    fixes = {1: (100.0, 100.0, (1.0, -1.0), 4.0), 49: (300.0, 180.0, (-1.0, 1.0), 4.0)}
    path, spec = _area(tmp_path, {7: (9000.0, 9000.0), 60: (9100.0, 9000.0)}, fixes)
    evidence = _read(path, spec, bounds=(*_at(0.0, 0.0), *_at(500.0, 500.0)))
    assert list(_historical(evidence).index) == ["DH-3694-1", "DH-3694-49"]
    placement = evidence.summary["historical_placement"]
    assert placement["field_fixes"] == 2 and not placement["declared_map_error_used"]
    assert evidence.summary["correction"]["loo_rms_m"] is None

    # With a third control leave-one-out judges the translation; the similarity, which needs a
    # fourth, is recorded as not fitted rather than refusing the run.
    fixes[50] = (220.0, 400.0, (0.0, 0.0), 4.0)
    path, spec = _area(tmp_path / "three", {7: (9000.0, 9000.0)}, fixes)
    correction = _read(path, spec, bounds=(*_at(0.0, 0.0), *_at(500.0, 500.0))).summary[
        "correction"
    ]
    assert correction["controls"] == 3 and correction["loo_rms_m"] > 0
    assert correction["alternative"] == {
        "model": "similarity",
        "loo_rms_m": None,
        "reason": "not fitted: leave-one-out judges a similarity from at least 4 correction "
        "controls and 3 are located",
    }


#: Urtiin Gol: the map is off by +60 m E and +63 m N, and two holes were surveyed.
URTIIN_SHIFT = (60.0, 63.0)
URTIIN_FIXES = {9: (400.0, 300.0, (1.5, -2.0), 0.1), 14: (900.0, 700.0, (-1.5, 2.0), 0.1)}
URTIIN_MAP_ONLY = {1: (200.0, 900.0), 7: (600.0, 500.0), 10: (1100.0, 200.0), 11: (700.0, 1000.0)}


def test_too_few_controls_for_leave_one_out_fit_a_translation_judged_by_the_declared_map_error(
    tmp_path,
):
    path, spec = _area(tmp_path, URTIIN_MAP_ONLY, URTIIN_FIXES, URTIIN_SHIFT, map_error=MAP_ERROR)
    notes: list[str] = []
    evidence = _read(path, spec, notes=notes)
    table = _historical(evidence)
    expected_sd = 13.0 * math.sqrt(1.0 + 1.0 / 2.0)
    for number, (dx, dy) in URTIIN_MAP_ONLY.items():
        row = table.loc[f"DH-3694-{number}"]
        # The scatters of the two fixes cancel, so the translation is the map's offset.
        assert (row.easting, row.northing) == pytest.approx(_at(dx + 60.0, dy + 63.0))
        assert (row.sd_easting_m, row.sd_northing_m) == pytest.approx((expected_sd,) * 2)
        assert row.position_source == "corrected map position"
        assert "fitted to 2 field-located holes, too few for leave-one-out" in row.position_basis
    assert table.loc["DH-3694-9", "sd_easting_m"] == pytest.approx(math.hypot(0.1, 5.0))
    correction = evidence.summary["correction"]
    assert correction["parameters"] == pytest.approx(URTIIN_SHIFT)
    assert correction["loo_rms_m"] is None
    assert correction["scatter_sd_m"] == [13.0, 13.0]
    assert correction["prediction_sd_m"] == pytest.approx([expected_sd] * 2)
    assert correction["alternative"]["loo_rms_m"] is None
    assert "2 are located" in correction["alternative"]["reason"]
    placement = evidence.summary["historical_placement"]
    assert placement["declared_map_error_used"]
    assert placement["declared_map_error"] == MAP_ERROR
    assert (placement["field_fixes"], placement["corrected_map_positions"]) == (2, 4)
    statement = placement["statement"]
    assert "too few for leave-one-out, which needs 3" in statement
    assert "declared map scatter of 13 m (the same map's" in statement
    assert "the controls' own scatter is no larger" in statement
    assert notes == [statement]


def test_a_third_agreeing_control_does_not_shrink_the_declared_map_error(tmp_path):
    path, spec = _area(tmp_path, URTIIN_MAP_ONLY, URTIIN_FIXES, URTIIN_SHIFT, map_error=MAP_ERROR)
    two = _historical(_read(path, spec)).loc["DH-3694-7", "sd_easting_m"]
    assert two == pytest.approx(13.0 * math.sqrt(1.0 + 1.0 / 2.0))

    # A third survey agrees with the first two to a metre, so leave-one-out now judges the
    # translation and measures a scatter of about two metres: far less evidence than its
    # size suggests, so the declared scatter stays the floor.
    fixes = URTIIN_FIXES | {20: (650.0, 450.0, (0.0, 0.0), 0.1)}
    path, spec = _area(
        tmp_path / "three", URTIIN_MAP_ONLY, fixes, URTIIN_SHIFT, map_error=MAP_ERROR
    )
    notes: list[str] = []
    evidence = _read(path, spec, notes=notes)
    floor = 13.0 * math.sqrt(1.0 + 1.0 / 3.0)
    row = _historical(evidence).loc["DH-3694-7"]
    assert (row.sd_easting_m, row.sd_northing_m) == pytest.approx((floor, floor))
    assert "raised on E and N to the declared map scatter" in row.position_basis
    correction = evidence.summary["correction"]
    assert correction["controls"] == 3 and correction["loo_rms_m"] > 0
    assert max(correction["leave_one_out_sd_m"]) < 3.0
    assert correction["prediction_sd_m"] == pytest.approx([floor, floor])
    placement = evidence.summary["historical_placement"]
    assert placement["declared_map_error_used"]
    assert "Leave-one-out gives a scatter of" in placement["statement"]
    assert (
        "is larger on E and N, so their uncertainty is 15.0 m E and 15.0 m N"
        in (placement["statement"])
    )
    assert notes == [placement["statement"]]

    # At Zuun's size the floor still holds where it exceeds the measured scatter.
    path, spec = _area(
        tmp_path / "zuun",
        ZUUN_MAP_ONLY,
        ZUUN_FIXES,
        ZUUN_SHIFT,
        correction_exclusions=ZUUN_EXCLUSIONS,
        map_error=MAP_ERROR,
    )
    correction = _read(path, spec).summary["correction"]
    assert correction["leave_one_out_sd_m"] == list(_LOO)
    assert correction["prediction_sd_m"] == pytest.approx([13.0 * math.sqrt(13.0 / 12.0)] * 2)


def test_a_declared_scatter_that_sets_one_axis_shares_the_offset_error_on_that_axis_only(
    tmp_path,
):
    # Five controls agree east-west to half a metre but scatter north-south by about twenty.
    fixes = {
        1: (310.0, 2620.0, (0.5, -25.0), 0.1),
        20: (540.0, 2380.0, (-0.4, 20.0), 0.1),
        22: (910.0, 2110.0, (0.3, -18.0), 0.1),
        23: (1220.0, 1870.0, (-0.6, 26.0), 0.1),
        24: (1480.0, 1560.0, (0.2, -3.0), 0.1),
    }
    map_error = {"scatter_sd_m": 5.0, "basis": "a declared scatter"}
    path, spec = _area(tmp_path, {7: (1600.0, 1700.0)}, fixes, ZUUN_SHIFT, map_error=map_error)
    notes: list[str] = []
    evidence = _read(path, spec, notes=notes)
    hole = evidence.positions()["DH-3694-7"]
    assert hole.sd_easting_m == pytest.approx(5.0 * math.sqrt(1.0 + 1.0 / 5.0))
    assert hole.sd_northing_m > 20.0
    # Only the east-west error rests on the declaration, so only there is part of it the
    # fitted offset's; leave-one-out's north-south scatter is each hole's own.
    assert hole.map_offset_sd_m == pytest.approx((5.0 / math.sqrt(5.0), 0.0))
    assert "raised on E to the declared map scatter widened for the offset averaged" in hole.basis
    assert "; 2.2 m E of it the error of the fitted offset, which every" in hole.basis
    record = evidence.summary["correction"]
    assert record["basis"].endswith("on E and sets prediction_sd_m there")
    statement = evidence.summary["historical_placement"]["statement"]
    assert "controls, is larger on E, so their uncertainty is 5.5 m E and" in statement
    assert "Of that, 2.2 m E is the error of the map's offset, which they share" in statement
    assert notes == [statement]


def test_a_similarity_floored_by_the_declared_scatter_shares_its_offset_error(tmp_path):
    # Five controls that agree to half a metre, corrected by a similarity: the declared 10 m
    # floors both axes, and the error of the similarity's offset at the controls' centre,
    # 10 / sqrt(5) m, is common to every corrected hole as a translation's offset error is.
    fixes = {
        1: (310.0, 2620.0, (0.4, -0.3), 0.1),
        20: (540.0, 2380.0, (-0.2, 0.5), 0.1),
        22: (910.0, 2110.0, (0.1, -0.4), 0.1),
        23: (1220.0, 1870.0, (-0.5, 0.2), 0.1),
        24: (1480.0, 1560.0, (0.2, 0.0), 0.1),
    }
    path, spec = _area(
        tmp_path,
        {7: (1600.0, 1700.0)},
        fixes,
        ZUUN_SHIFT,
        map_error={"scatter_sd_m": 10.0, "basis": "a declared scatter"},
        correction_model="similarity",
    )
    evidence = _read(path, spec)
    hole = evidence.positions()["DH-3694-7"]
    floor, shared = 10.0 * math.sqrt(1.0 + 1.0 / 5.0), 10.0 / math.sqrt(5.0)
    assert (hole.sd_easting_m, hole.sd_northing_m) == pytest.approx((floor, floor))
    assert hole.map_offset_sd_m == pytest.approx((shared, shared))
    assert "widened for the similarity's offset at the controls' centre averaged" in hole.basis
    assert "4.5 m E and 4.5 m N of it the error of the fitted offset" in hole.basis
    record = evidence.summary["correction"]
    assert record["model"] == "similarity"
    assert (
        "error of the similarity's offset at the controls' centre averaged from 5"
        in (record["basis"])
    )
    statement = evidence.summary["historical_placement"]["statement"]
    assert (
        "widened because the similarity's offset at the controls' centre is the mean of 5 "
        "controls, is larger on E and N" in statement
    )
    assert "The similarity's rotation and scale add error away from that centre" in statement
    assert "Of that, 4.5 m E and 4.5 m N is the error of the map's offset" in statement


def test_controls_scattered_more_than_declared_widen_the_corrected_positions(tmp_path):
    fixes = {9: (400.0, 300.0, (20.0, -2.0), 0.1), 14: (900.0, 700.0, (-20.0, 2.0), 0.1)}
    path, spec = _area(tmp_path, URTIIN_MAP_ONLY, fixes, URTIIN_SHIFT, map_error=MAP_ERROR)
    evidence = _read(path, spec)
    # Two fixes 40 m apart east-west scatter by 40 / sqrt(2) m about their mean.
    measured = 40.0 / math.sqrt(2.0)
    row = _historical(evidence).loc["DH-3694-7"]
    assert row.sd_easting_m == pytest.approx(measured * math.sqrt(1.5))
    assert row.sd_northing_m == pytest.approx(13.0 * math.sqrt(1.5))
    assert evidence.summary["correction"]["scatter_sd_m"] == pytest.approx([measured, 13.0])
    statement = evidence.summary["historical_placement"]["statement"]
    assert f"the controls' own scatter raises it to {measured:.1f} m E" in statement


def test_a_correction_too_poorly_controlled_to_judge_needs_a_declared_map_error(tmp_path):
    path, spec = _area(tmp_path, URTIIN_MAP_ONLY, URTIIN_FIXES, URTIIN_SHIFT)
    with pytest.raises(ValueError, match=r"DH-3694-1, DH-3694-10, DH-3694-11, DH-3694-7 take "):
        _read(path, spec)
    with pytest.raises(ValueError, match=r"declare holes\.historical\.map_error\.scatter_sd_m"):
        _read(path, spec)
    path, spec = _area(
        tmp_path / "similarity",
        URTIIN_MAP_ONLY,
        URTIIN_FIXES,
        URTIIN_SHIFT,
        map_error=MAP_ERROR,
        correction_model="similarity",
    )
    with pytest.raises(ValueError, match="similarity is judged by leave-one-out from at least 4"):
        _read(path, spec)


#: Khargant: four holes on the map, none found in the field.
KHARGANT_MAP_ONLY = {1: (200.0, 300.0), 7: (500.0, 200.0), 40: (800.0, 600.0), 41: (300.0, 800.0)}


def test_without_controls_map_positions_stand_uncorrected_with_the_declared_map_error(tmp_path):
    path, spec = _area(tmp_path, KHARGANT_MAP_ONLY, {}, map_error=MAP_ERROR)
    notes: list[str] = []
    evidence = _read(path, spec, notes=notes)
    table = _historical(evidence)
    expected_sd = math.hypot(60.0, 13.0)
    for number, (dx, dy) in KHARGANT_MAP_ONLY.items():
        row = table.loc[f"DH-3694-{number}"]
        assert (row.easting, row.northing) == _at(dx, dy)
        assert (row.sd_easting_m, row.sd_northing_m) == pytest.approx((expected_sd,) * 2)
        assert row.position_source == "uncorrected map position"
        assert not row.field_controlled and not row.correction_control
        assert row.position_basis.startswith("map position, uncorrected")
    correction = evidence.summary["correction"]
    assert correction["model"] is None and correction["controls"] == 0
    assert "no correction control measures the map's offset" in correction["reason"]
    assert evidence.summary["collar_sources"] == []
    placement = evidence.summary["historical_placement"]
    assert placement["uncorrected_map_positions"] == 4 and placement["field_fixes"] == 0
    statement = placement["statement"]
    assert statement.startswith("None of the 4 historical holes in the extent was found")
    assert "all 4 stand at their map positions uncorrected" in statement
    assert f"an offset of 60 m and a scatter of 13 m on each axis, {expected_sd:.1f} m" in statement
    assert notes == [statement]

    # A campaign drawing the same specification's holes shows no correction for them.
    support = hole_support.read_drill_holes(
        path,
        epsg=EPSG,
        bounds=BOUNDS,
        terrain=lambda x, y: np.full(np.shape(x), 1000.0),
    )
    collars = support.collars.set_index("hole_id")
    assert collars.loc["DH-3694-40", "correction_model"] == ""
    assert collars.loc["DH-3694-40", "map_shift_m"] == 0.0


def _flat(eastings, northings):
    return np.full(np.shape(eastings), 1000.0)


def test_holes_placed_from_the_map_move_together_and_keep_their_separation(tmp_path):
    path, spec = _area(tmp_path, KHARGANT_MAP_ONLY, {}, map_error=MAP_ERROR)
    evidence = _read(path, spec)
    positions = evidence.positions()
    one, other = positions["DH-3694-1"], positions["DH-3694-7"]
    assert one.map_offset_sd_m == other.map_offset_sd_m == (60.0, 60.0)
    assert "60.0 m of it the map's offset" in one.basis
    assert (
        "60.0 m E and 60.0 m N is the error of the map's offset, which they share"
        in (evidence.summary["historical_placement"]["statement"])
    )

    draws, rng = 4000, np.random.default_rng(3)

    def collars(*holes):
        paths = position_draws(
            [(hole, [0.0]) for hole in holes], terrain=_flat, draws=draws, rng=rng
        )
        return [path[:, 0, :2] for path in paths]

    a, b = collars(one, other)
    # Drawn for one set of draws, each hole wanders by the whole declared error, but they
    # wander together: only their own 13 m scatters move them apart.
    assert a.std(axis=0) == pytest.approx([math.hypot(60.0, 13.0)] * 2, rel=0.1)
    separation = a - b
    assert separation.mean(axis=0) == pytest.approx(
        np.subtract(_at(200, 300), _at(500, 200)), abs=2
    )
    assert separation.std(axis=0) == pytest.approx([13.0 * math.sqrt(2.0)] * 2, rel=0.1)
    # Drawn in separate sets of draws the two holes would lose their layout in every draw.
    (alone_one,), (alone_other,) = collars(one), collars(other)
    assert (alone_one - alone_other).std(axis=0) == pytest.approx(
        [math.hypot(60.0, 13.0) * math.sqrt(2.0)] * 2, rel=0.1
    )

    # Holes corrected from two controls share the error of the fitted offset, scatter / sqrt(2).
    path, spec = _area(
        tmp_path / "urtiin", URTIIN_MAP_ONLY, URTIIN_FIXES, URTIIN_SHIFT, map_error=MAP_ERROR
    )
    corrected = _read(path, spec).positions()
    assert corrected["DH-3694-7"].map_offset_sd_m == pytest.approx((13.0 / math.sqrt(2.0),) * 2)
    assert corrected["DH-3694-9"].map_offset_sd_m == (0.0, 0.0)


def test_a_drill_calculation_stops_at_its_first_stage_when_the_terrain_is_too_small(tmp_path):
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows.drill_targeting import Context, prepare_holes

    path, spec = _area(tmp_path, KHARGANT_MAP_ONLY, {}, map_error=MAP_ERROR)

    def ends_east_of_the_holes(eastings, northings):
        return np.where(np.asarray(eastings) <= ORIGIN[0] + 900.0, 1000.0, np.nan)

    ctx = Context(
        spec=spec,
        spec_dir=path.parent,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
        terrain=ends_east_of_the_holes,
        grid=VoxelGrid(origin=(BOUNDS[0], BOUNDS[1], 0.0), cell=100.0, shape=(45, 45, 1)),
    )
    # DH-3694-40 lies 100 m from the terrain's edge, and its draws need 307 m.
    with pytest.raises(ValueError, match="but DH-3694-40 needs 307 m east-west"):
        prepare_holes(ctx)
    assert (tmp_path / "run" / "01_holes" / "Holes.csv").is_file()


def test_uncorrected_map_positions_need_the_whole_declared_map_error(tmp_path):
    path, spec = _area(tmp_path, KHARGANT_MAP_ONLY, {})
    with pytest.raises(ValueError, match="take their map positions uncorrected"):
        _read(path, spec)
    path, spec = _area(
        tmp_path / "scatter",
        KHARGANT_MAP_ONLY,
        {},
        map_error={"scatter_sd_m": 13.0, "basis": "Zuun's leave-one-out scatter"},
    )
    with pytest.raises(ValueError, match="map_error with offset_sd_m, scatter_sd_m"):
        _read(path, spec)


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ({"scatter_sd_m": 13.0}, "with its basis"),
        ({"basis": "nothing"}, "with its basis"),
        ({"sd_m": 13.0, "basis": "old name"}, "with its basis"),
        ({"offset_sd_m": -1.0, "basis": "negative"}, "offset_sd_m must be a length"),
    ],
)
def test_a_map_error_is_declared_with_its_lengths_and_basis(tmp_path, declared, message):
    path, spec = _area(tmp_path, KHARGANT_MAP_ONLY, {}, map_error=declared)
    with pytest.raises(ValueError, match=message):
        _read(path, spec)
