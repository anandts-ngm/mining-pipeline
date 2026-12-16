"""pXRF readings converted to a laboratory population's scale where the laboratory took no sample."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.core.geochemistry.geochem import FenceRule, background_fence
from mining_pipeline.core.geochemistry.surface_indicators import (
    SurfaceInfill,
    SurfaceSpec,
    _indicator,
    calibrated_infill,
)

KRIGING = {
    "minimum_detections": 10,
    "pairs_per_bin": 11,
    "lag_m": 50.0,
    "max_distance_m": 400.0,
    "variogram": "spherical",
    "support_relative_variance": 0.9,
}


def _observations(xy, values, ids):
    return pd.DataFrame(
        {
            "sample_id": ids,
            "easting": [p[0] for p in xy],
            "northing": [p[1] for p in xy],
            "element": "Pb",
            "value_ppm": values,
            "censored": False,
            "detection_limit_ppm": np.nan,
            "over_limit": False,
        }
    )


def _grid(columns, rows, x0=600000.0, y0=5400000.0, step=50.0):
    return [(x0 + step * (k % columns), y0 + step * (k // columns)) for k in range(columns * rows)]


def _fill(population, **overrides):
    values = {
        "population": population,
        "pair_distance_m": 5.0,
        "gap_m": 10.0,
        "minimum_pairs": 10,
        "basis": "synthetic",
    }
    return SurfaceInfill.model_validate({**values, **overrides})


def test_a_reading_is_converted_by_the_samples_both_measured_and_fills_only_the_gaps():
    rng = np.random.default_rng(3)
    laboratory_xy = _grid(6, 5)
    laboratory = rng.lognormal(np.log(40.0), 0.4, len(laboratory_xy))
    stations = _observations(
        laboratory_xy, laboratory, [f"L{k}" for k in range(len(laboratory_xy))]
    )
    # The first calibration reads 2.5 times high on the laboratory's samples, and adds a row of
    # stations north of them; the second reads 1.5 times low and repeats part of that row.
    gaps = _grid(6, 1, y0=5400250.0)
    high = np.r_[laboratory * 2.5 * rng.lognormal(0, 0.05, len(laboratory)), [100.0] * 6]
    first = _observations(laboratory_xy + gaps, high, [f"A{k}" for k in range(len(high))])
    low = np.r_[laboratory / 1.5, [10.0] * 3, [20.0] * 2]
    second = _observations(
        laboratory_xy + gaps[:3] + _grid(2, 1, y0=5400300.0),
        low,
        [f"B{k}" for k in range(len(low))],
    )
    second.loc[len(laboratory_xy) + 4, "censored"] = True
    infill = calibrated_infill(stations, [(_fill("first"), first), (_fill("second"), second)])
    first_record, second_record = infill["records"]
    assert first_record["pairs"] == len(laboratory) and second_record["pairs"] == len(laboratory)
    assert first_record["factor"] == pytest.approx(1 / 2.5, rel=0.05)
    assert second_record["factor"] == pytest.approx(1.5, rel=1e-6)
    assert first_record["scatter_factor"] < 1.1
    # Only readings with no laboratory station, and none from an earlier calibration, within the
    # gap fill in; a reading below detection never does.
    assert first_record["infill_readings"] == 6
    assert second_record["infill_readings"] == 1
    added = infill["stations"]
    assert added[added.population == "first"].converted_ppm.to_numpy() == pytest.approx(
        100.0 * first_record["factor"]
    )
    assert added[added.population == "second"].converted_ppm.to_numpy() == pytest.approx([30.0])
    with pytest.raises(ValueError, match="fewer than the 40"):
        calibrated_infill(stations, [(_fill("first", minimum_pairs=40), first)])


def test_a_pair_by_distance_says_whether_it_is_the_same_sample_and_whether_its_station_repeats():
    """CHEM-13: a reading paired with a station by distance alone is a neighbour, not the same
    specimen, and a station paired twice is one comparison, not two."""

    laboratory_xy = _grid(4, 3)
    stations = _observations(
        laboratory_xy, np.linspace(20.0, 80.0, 12), [f"NK26-{k:03d}SS" for k in range(12)]
    )
    readings_xy = [*laboratory_xy, (laboratory_xy[0][0] + 2.0, laboratory_xy[0][1])]
    ids = [f"nk26-{k:03d}ss" for k in range(12)] + ["NK26-900SS"]
    ids[5] = "NK26-311SS"
    readings = _observations(readings_xy, np.linspace(40.0, 160.0, 13), ids)
    infill = calibrated_infill(stations, [(_fill("first"), readings)], pairing="every_reading")
    pairs = infill["pairs"].set_index("sample_id")
    assert pairs.same_sample["nk26-000ss"] and not pairs.same_sample["NK26-311SS"]
    assert not pairs.same_sample["NK26-900SS"]
    assert pairs.shared_station["nk26-000ss"] and pairs.shared_station["NK26-900SS"]
    assert not pairs.shared_station["nk26-001ss"]
    (record,) = infill["records"]
    assert (record["pairs"], record["stations_paired"], record["pairs_same_sample"]) == (13, 12, 11)


def _station_case():
    """Six stations and readings around them that pair differently by distance and by sample
    (pair distance 5 m): S0 has its own sample's reading 2 m away and two other samples'
    readings 1 m and 3 m away; S1's own reading, spelled otherwise, lies 4 m from it but 2 m from
    S2, 6 m east of S1, whose own reading lies beside it; S3 has two equidistant readings of
    other samples; S4 has only a reading whose id names S5, 29 m away beyond the pair distance;
    S5 has its own reading."""

    east = [0.0, 100.0, 106.0, 200.0, 300.0, 330.0]
    x0, y0 = 600000.0, 5400000.0
    stations = _observations(
        [(x0 + x, y0) for x in east],
        [10.0, 20.0, 30.0, 40.0, 50.0, 60.0],
        ["NK26-000SS", "NK26-001SS", "NK26-002SS", "NK26-003SS", "NK26-004SS", "NK26-005SS"],
    )
    readings = [
        ("NK26-000SS", (2.0, 0.0), 20.0),
        ("NK26-100SS", (1.0, 0.0), 25.0),
        ("NK26-101SS", (0.0, 3.0), 30.0),
        ("nk26-001ss", (104.0, 0.0), 40.0),
        ("NK26-002SS", (106.5, 0.0), 60.0),
        ("NK26-103SS", (200.0, 2.0), 80.0),
        ("NK26-104SS", (200.0, -2.0), 90.0),
        ("NK26-005SS", (301.0, 0.0), 100.0),
        ("NK26-005SS", (330.0, 1.0), 120.0),
    ]
    frame = _observations(
        [(x0 + x, y0 + y) for _, (x, y), _ in readings],
        [value for *_, value in readings],
        [name for name, *_ in readings],
    )
    return stations, frame


def test_one_pair_per_station_takes_its_own_sample_first_then_its_nearest_reading():
    """CHEM-13: with infill_pairs one_per_station each station is one comparison: its own
    sample's reading where one lies within the pair distance, even where another reading is
    nearer or the reading lies nearer another station, else its nearest reading. What an
    identity or a tie leaves open is withheld and listed: S3's two equidistant readings (no
    value decides between them) and the id NK26-005SS recorded at two places, whose place
    beside S4 contradicts it."""

    stations, readings = _station_case()
    fill = _fill("first", minimum_pairs=2)
    plain = calibrated_infill(stations, [(fill, readings)], pairing="every_reading")
    by_station = calibrated_infill(stations, [(fill, readings)], pairing="one_per_station")
    every = plain["pairs"].groupby("station_id").sample_id.apply(list).to_dict()
    assert every["NK26-000SS"] == ["NK26-000SS", "NK26-100SS", "NK26-101SS"]
    assert every["NK26-002SS"] == ["nk26-001ss", "NK26-002SS"] and "NK26-001SS" not in every
    assert plain["records"][0]["pairs"] == 9 and plain["records"][0]["stations_paired"] == 5
    assert plain["unresolved"].empty
    pairs = by_station["pairs"].set_index("station_id")
    assert pairs.sample_id.to_dict() == {
        "NK26-000SS": "NK26-000SS",
        "NK26-001SS": "nk26-001ss",
        "NK26-002SS": "NK26-002SS",
        "NK26-005SS": "NK26-005SS",
    }
    assert pairs.loc["NK26-005SS", "reading_ppm"] == 120.0
    assert not pairs.shared_station.any()
    unresolved = by_station["unresolved"]
    assert sorted(zip(unresolved.side, unresolved.sample_id, unresolved.reason, strict=True)) == [
        ("reading", "NK26-005SS", "its id is recorded at more than one place"),
        ("station", "NK26-003SS", "equidistant from two or more candidates"),
    ]
    (record,) = by_station["records"]
    assert record["pairing"] == "one_per_station"
    assert (record["pairs"], record["stations_paired"], record["pairs_same_sample"]) == (4, 4, 4)
    assert (record["readings_withheld"], record["stations_withheld"]) == (1, 1)
    ratio = np.log10(pairs.station_ppm / pairs.reading_ppm)
    assert record["factor"] == pytest.approx(10 ** float(np.median(ratio)))


def _line(ids, east, values):
    return _observations([(600000.0 + x, 5400000.0) for x in east], values, ids)


def test_equidistant_stations_are_withheld_and_never_decided_by_file_order_or_grade():
    """CHEM-13: reading X lies 1 m from station L (10 ppm) and 1 m from station R (100 ppm).
    Taking the first listed paired X with L for a factor of 3.16, and in reverse order with R
    for 10. X is withheld either way; the two genuine pairs decide the factor."""

    stations = _line(["L", "R", "C", "D"], [-1.0, 1.0, 30.0, 60.0], [10.0, 100.0, 100.0, 50.0])
    readings = _line(["X", "C", "D", "free"], [0.0, 30.0, 60.0, 100.0], [10.0, 10.0, 5.0, 10.0])
    fill = _fill("first", pair_distance_m=3.0, gap_m=5.0, minimum_pairs=2)
    found = []
    for flip_stations in (False, True):
        for flip_readings in (False, True):
            here = stations.iloc[::-1] if flip_stations else stations
            there = readings.iloc[::-1] if flip_readings else readings
            infill = calibrated_infill(here, [(fill, there)])
            found.append(
                (
                    infill["records"][0]["factor"],
                    sorted(infill["pairs"].station_id),
                    sorted(
                        zip(
                            infill["unresolved"].sample_id, infill["unresolved"].reason, strict=True
                        )
                    ),
                )
            )
    assert all(item == found[0] for item in found)
    factor, paired, unresolved = found[0]
    assert factor == pytest.approx(10.0) and paired == ["C", "D"]
    assert unresolved == [("X", "equidistant from two or more candidates")]
    # Two readings equidistant from one station: whichever holds the higher value, neither is
    # taken.
    for values in ([10.0, 50.0, 10.0, 5.0], [50.0, 10.0, 10.0, 5.0]):
        tied = _line(["P", "Q", "C", "D"], [29.0, 31.0, 300.0, 60.0], values)
        lone = _line(["C2", "C", "D"], [30.0, 300.0, 60.0], [100.0, 100.0, 50.0])
        infill = calibrated_infill(lone, [(fill, tied)])
        assert sorted(infill["pairs"].station_id) == ["C", "D"]
        assert infill["unresolved"].sample_id.tolist() == ["C2"]


def test_a_station_or_sample_listed_twice_is_one_comparison():
    """CHEM-13: a station row and a reading row repeated made three pairs from two ids."""

    stations = _line(["L", "C", "C", "D"], [-1.0, 30.0, 30.0, 60.0], [10.0, 100.0, 100.0, 50.0])
    readings = _line(["X", "C", "C", "D"], [0.0, 30.0, 30.0, 60.0], [10.0, 10.0, 10.0, 5.0])
    fill = _fill("first", pair_distance_m=3.0, gap_m=5.0, minimum_pairs=4)
    # Paired row by row, C and its repeat made two of four pairs; there are three stations.
    with pytest.raises(ValueError, match="3 paired samples, fewer than the 4"):
        calibrated_infill(stations, [(fill, readings)], pairing="one_per_station")
    infill = calibrated_infill(stations, [(fill.model_copy(update={"minimum_pairs": 2}), readings)])
    assert sorted(infill["pairs"].station_id) == ["C", "D", "L"]
    assert infill["records"][0]["stations_paired"] == 3 and infill["unresolved"].empty
    # The same id at one place with two values is not one record repeated: withheld.
    clash = readings.assign(value_ppm=[10.0, 10.0, 12.0, 5.0])
    infill = calibrated_infill(stations, [(fill.model_copy(update={"minimum_pairs": 2}), clash)])
    assert sorted(infill["pairs"].station_id) == ["D", "L"]
    assert set(infill["unresolved"].reason) == {
        "one sample recorded with different values at one place"
    }
    # An approved spelling of one id is the same sample; an id naming a station beyond the pair
    # distance contradicts its place and is withheld with that station.
    spelled = _line(["l", "C", "D", "far"], [-1.0, 30.0, 60.0, 0.5], [10.0, 10.0, 5.0, 9.0])
    far = _line(["L", "C", "D", "FAR"], [-1.0, 30.0, 60.0, 200.0], [10.0, 100.0, 50.0, 70.0])
    infill = calibrated_infill(far, [(fill.model_copy(update={"minimum_pairs": 2}), spelled)])
    pairs = infill["pairs"].set_index("station_id")
    assert bool(pairs.loc["L", "same_sample"]) and pairs.loc["L", "sample_id"] == "l"
    assert sorted(zip(infill["unresolved"].side, infill["unresolved"].sample_id, strict=True)) == [
        ("reading", "far"),
        ("station", "FAR"),
    ]


def test_one_pair_per_station_does_not_depend_on_the_order_of_the_files():
    stations, readings = _station_case()
    fill = _fill("first", minimum_pairs=2)
    forward = calibrated_infill(stations, [(fill, readings)], pairing="one_per_station")
    backward = calibrated_infill(
        stations.iloc[::-1].reset_index(drop=True),
        [(fill, readings.iloc[::-1].reset_index(drop=True))],
        pairing="one_per_station",
    )

    def pairs(found):
        return sorted(zip(found["pairs"].station_id, found["pairs"].sample_id, strict=True))

    assert pairs(forward) == pairs(backward)
    assert forward["records"][0]["factor"] == backward["records"][0]["factor"]


def test_the_minimum_counts_independent_stations_when_one_pair_per_station_is_taken():
    laboratory_xy = _grid(5, 2)
    stations = _observations(
        laboratory_xy, np.linspace(10.0, 100.0, 10), [f"L{k}" for k in range(10)]
    )
    # Two readings near each station, the second farther, so each station's nearest is one.
    near = [(x + 1.0, y) for x, y in laboratory_xy] + [(x, y + 1.5) for x, y in laboratory_xy]
    readings = _observations(near, np.linspace(20.0, 200.0, 20), [f"P{k}" for k in range(20)])
    fill = _fill("first", minimum_pairs=12)
    plain = calibrated_infill(stations, [(fill, readings)], pairing="every_reading")
    assert plain["records"][0]["pairs"] == 20
    with pytest.raises(ValueError, match="10 paired samples, fewer than the 12"):
        calibrated_infill(stations, [(fill, readings)])
    with pytest.raises(ValueError, match="pairs its readings by one of"):
        calibrated_infill(stations, [(fill, readings)], pairing="nearest")
    block = _block({"pxrf": [_fill("pxrf").model_dump()]})
    assert SurfaceSpec.model_validate(block).infill_pairs == "one_per_station"
    with pytest.raises(ValidationError):
        SurfaceSpec.model_validate({**block, "infill_pairs": "nearest"})


def test_converted_readings_enter_as_chances_above_the_laboratorys_own_fence():
    rng = np.random.default_rng(5)
    laboratory_xy = _grid(8, 6)
    laboratory = rng.lognormal(np.log(30.0), 0.3, len(laboratory_xy))
    # The laboratory's own anomaly, at the south-west corner, draws its fence.
    laboratory[[0, 1, 8]] = [200.0, 250.0, 300.0]
    stations = _observations(
        laboratory_xy, laboratory, [f"L{k}" for k in range(len(laboratory_xy))]
    )
    # pXRF reads 2 times high with a scatter, and finds a strong anomaly east of the laboratory's
    # stations, where the laboratory took no sample.
    east = _grid(2, 6, x0=600400.0)
    reading = np.r_[
        laboratory * 2.0 * rng.lognormal(0, 0.15, len(laboratory)), [2000.0] * len(east)
    ]
    pxrf = _observations(laboratory_xy + east, reading, [f"P{k}" for k in range(len(reading))])
    infill = calibrated_infill(stations, [(_fill("pxrf"), pxrf)])
    columns = np.array([[600150.0, 5400250.0], [600450.0, 5400125.0]])
    no_pairs = pd.DataFrame(columns=["first", "second"])
    plain = _indicator("Pb", stations, no_pairs, columns, _plan(), rule=FenceRule())
    filled = _indicator("Pb", stations, no_pairs, columns, _plan(), rule=FenceRule(), infill=infill)
    # The fence is the laboratory's own either way.
    assert filled[1]["fence_ppm"] == pytest.approx(plain[1]["fence_ppm"])
    assert filled[1]["infill"]["readings"] == len(east)
    assert filled[1]["infill"]["likely_above_fence"] == len(east)
    # The anomaly the converted readings carry now reaches the column beside them.
    assert filled[0]["probability"][1] > plain[0]["probability"][1] + 0.3
    used = filled[2]["Surface_Pb_Stations"]
    assert used.infill.sum() == len(east)
    assert used[used.infill].value_ppm.to_numpy() == pytest.approx(
        2000.0 * infill["records"][0]["factor"]
    )
    assert ((used[used.infill].indicator > 0.5) & (used[used.infill].indicator <= 1.0)).all()


def _plan():
    return SurfaceSpec.model_validate(_block({"pxrf": [_fill("pxrf").model_dump()]}))


def _block(infill):
    return {
        "populations": {
            "lab": {"assay_spec": "assays.json", "input_root": ".", "population": "soil"},
            "pxrf": {"pxrf_spec": "pxrf.json", "input_root": ".", "population": "soil"},
        },
        "elements": {"Pb": {"population": "lab", "basis": "synthetic", "infill": infill["pxrf"]}},
        **KRIGING,
    }


def test_an_infill_names_a_pxrf_population_other_than_its_elements_own():
    block = _block({"pxrf": [_fill("pxrf").model_dump()]})
    assert SurfaceSpec.model_validate(block).elements_of("pxrf") == ["Pb"]
    own = _block({"pxrf": [_fill("lab").model_dump()]})
    own["elements"]["Zn"] = {"population": "pxrf", "basis": "synthetic"}
    with pytest.raises(ValidationError, match="other than its own"):
        SurfaceSpec.model_validate(own)
    twice = _block({"pxrf": [_fill("pxrf").model_dump(), _fill("pxrf").model_dump()]})
    with pytest.raises(ValidationError, match="each once"):
        SurfaceSpec.model_validate(twice)
    laboratory = _block({"pxrf": [_fill("pxrf").model_dump()]})
    laboratory["populations"]["pxrf"] = {
        "assay_spec": "a.json",
        "input_root": ".",
        "population": "x",
    }
    with pytest.raises(ValidationError, match="is not pXRF"):
        SurfaceSpec.model_validate(laboratory)
    with pytest.raises(ValidationError, match="gap_m"):
        _fill("pxrf", gap_m=2.0)


def test_the_fence_is_drawn_by_the_rule_of_the_populations_own_specification():
    """The surface stage draws each element's fence by the rule its population's specification
    lays over the processing standard, as the population's own run does, not by a default."""

    rng = np.random.default_rng(11)
    xy = _grid(8, 6)
    values = rng.lognormal(np.log(30.0), 0.5, len(xy))
    values[[0, 1, 8]] = [400.0, 600.0, 900.0]
    stations = _observations(xy, values, [f"L{k}" for k in range(len(xy))])
    columns = np.array([[600150.0, 5400250.0]])
    no_pairs = pd.DataFrame(columns=["first", "second"])
    for rule in (FenceRule(), FenceRule(minimum_detections=8, iqr_multiple=3.0)):
        _, report, _ = _indicator("Pb", stations, no_pairs, columns, _plan(), rule=rule)
        fence, _ = background_fence(values, rule=rule)
        assert report["fence_ppm"] == pytest.approx(fence)
    wide, _ = background_fence(values, rule=FenceRule(minimum_detections=8, iqr_multiple=3.0))
    narrow, _ = background_fence(values, rule=FenceRule())
    assert wide is not None and narrow is not None and wide > narrow


def test_the_indicators_brier_score_counts_only_the_stations_the_laboratory_measured():
    """Audit VAL-12: a converted reading is the chance it lies above the fence, not an outcome.
    A block of converted readings that kriging predicts almost exactly lowers the squared error
    over all rows, but the Brier score is taken over the laboratory's stations alone, each a yes
    or no, against the constant share of the other stations."""

    from mining_pipeline.core.geochemistry.surface_indicators import _loo_scores

    rng = np.random.default_rng(5)
    laboratory_xy = _grid(8, 6)
    laboratory = rng.lognormal(np.log(30.0), 0.3, len(laboratory_xy))
    laboratory[[0, 1, 8]] = [200.0, 250.0, 300.0]
    stations = _observations(
        laboratory_xy, laboratory, [f"L{k}" for k in range(len(laboratory_xy))]
    )
    east = _grid(4, 6, x0=600400.0)
    reading = np.r_[
        laboratory * 2.0 * rng.lognormal(0, 0.15, len(laboratory)), [2000.0] * len(east)
    ]
    pxrf = _observations(laboratory_xy + east, reading, [f"P{k}" for k in range(len(reading))])
    infill = calibrated_infill(stations, [(_fill("pxrf"), pxrf)])
    columns = np.array([[600150.0, 5400250.0]])
    no_pairs = pd.DataFrame(columns=["first", "second"])
    _, report, tables = _indicator(
        "Pb", stations, no_pairs, columns, _plan(), rule=FenceRule(), infill=infill
    )
    assert report["loo_rows"] == {"measured": len(laboratory_xy), "converted": len(east)}
    assert "loo_brier" not in report and "loo_brier_climatology" not in report
    cv, used = tables["Surface_Pb_Indicator_CV"], tables["Surface_Pb_Stations"]
    lab = ~used.infill.to_numpy(bool)
    events = cv.observed.to_numpy(float)[lab]
    assert set(np.unique(events)) <= {0.0, 1.0}
    predicted = np.clip(cv.predicted.to_numpy(float), 0, 1)
    assert report["loo_brier_measured"] == pytest.approx(np.mean((predicted[lab] - events) ** 2))
    others = (events.sum() - events) / (len(events) - 1)
    assert report["loo_brier_measured_constant"] == pytest.approx(np.mean((others - events) ** 2))
    # The converted block flatters the all-rows score, never the Brier score.
    soft = ~lab
    soft_error = np.mean((predicted[soft] - cv.observed.to_numpy(float)[soft]) ** 2)
    assert soft_error < report["loo_brier_measured"]
    assert report["loo_squared_error_all_rows"] < report["loo_brier_measured"]
    # Converted rows predicted perfectly add nothing to the Brier score: score the same table
    # with every converted row's prediction made exact.
    exact = cv.assign(predicted=np.where(soft, cv.observed, cv.predicted))
    again = _loo_scores(exact, soft)
    assert again["loo_brier_measured"] == pytest.approx(report["loo_brier_measured"])
    assert again["loo_squared_error_all_rows"] < report["loo_squared_error_all_rows"]
