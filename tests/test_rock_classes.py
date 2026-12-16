"""Rock classes read from core chemistry, learnt from logged holes and tested on unseen ones."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.rock_classes import RockClassSpec, classify

ELEMENTS = ["Si", "K", "Ca", "Fe", "Rb"]
# Typical ppm of each element in each rock: skarn is rich in Ca and Fe and poor in K and Rb.
ROCKS = {
    "GD": {"Si": 300_000, "K": 25_000, "Ca": 15_000, "Fe": 20_000, "Rb": 120},
    "SK": {"Si": 180_000, "K": 4_000, "Ca": 90_000, "Fe": 60_000, "Rb": 15},
    "RHY": {"Si": 350_000, "K": 35_000, "Ca": 5_000, "Fe": 8_000, "Rb": 200},
}


def _spec(**changes) -> RockClassSpec:
    values = {
        "classes": {"granitoid": ["GD", "GR"], "skarn": ["SK"]},
        "labels": {
            "H1": {"table": "geology", "column": "Code"},
            "H2": {"table": "geology", "column": "Code"},
            "H3": {"table": "sampling", "column": "lith"},
        },
        "elements": ELEMENTS,
        "composite_length_m": 2.0,
        "minimum_composites": 3,
        "basis": "synthetic",
        **changes,
    }
    return RockClassSpec.model_validate(values)


def _series(rng, layout) -> pd.DataFrame:
    """Readings every 0.5 m of each hole, each rock's chemistry scattered by 15 %."""

    rows = []
    for hole, units in layout.items():
        for start, end, rock in units:
            for depth in np.arange(start, end, 0.5):
                reading = f"{hole}-{depth:g}"
                for element in ELEMENTS:
                    rows.append(
                        {
                            "hole_id": hole,
                            "reading_id": reading,
                            "instrument": "Vanta",
                            "depth_m": depth,
                            "element": element,
                            "value_ppm": ROCKS[rock][element] * rng.lognormal(0.0, 0.15),
                            "censored": False,
                            "detection_limit_ppm": np.nan,
                            "converted": False,
                        }
                    )
    return pd.DataFrame(rows)


LAYOUT = {
    "H1": [(0, 30, "GD"), (30, 50, "SK"), (50, 80, "GD")],
    "H2": [(0, 20, "SK"), (20, 60, "GD")],
    "H3": [(0, 40, "GD"), (40, 56, "SK"), (56, 70, "RHY")],
    "H4": [(0, 24, "GD"), (24, 40, "SK")],
}


def _logs():
    geology = pd.DataFrame(
        [
            ("H1", 0.0, 30.0, "Gd"),
            ("H1", 30.0, 50.0, "Sk"),
            ("H1", 50.0, 80.0, "GD"),
            ("H2", 0.0, 20.5, "SK"),
            ("H2", 20.5, 60.0, "GD"),
        ],
        columns=["hole_id", "from_m", "to_m", "Code"],
    )
    # H3's codes come from its sampling sheet, whose field duplicate repeats its sample.
    sampling = pd.DataFrame(
        [("H3", float(a), float(a + 2), "GD") for a in range(0, 40, 2)]
        + [("H3", 10.0, 12.0, "GD")]
        + [("H3", float(a), float(a + 2), "SK") for a in range(40, 56, 2)]
        + [("H3", float(a), float(a + 2), "RHY") for a in range(56, 70, 2)]
        + [("H3", np.nan, np.nan, "")],
        columns=["hole_id", "from_m", "to_m", "lith"],
    )
    return geology, sampling


def test_each_logged_hole_is_classified_by_what_the_other_logged_holes_taught():
    rng = np.random.default_rng(3)
    geology, sampling = _logs()
    rock = classify(_series(rng, LAYOUT), geology, sampling, _spec())
    table = rock.composites
    assert set(table.hole_id) == {"H1", "H2", "H3", "H4"}
    probabilities = table[["p_granitoid", "p_skarn"]].to_numpy()
    assert probabilities.sum(axis=1) == pytest.approx(1.0)
    one = table[(table.hole_id == "H1") & (table.from_m == 30.0)].iloc[0]
    assert (one.logged_code, one.logged_class, one.rock_class) == ("SK", "skarn", "skarn")
    assert bool(one.held_out) and one.learnt_from == "H2, H3"
    # H2's contact is logged at 20.5 m: three quarters of the 20-22 m composite is granodiorite.
    contact = table[(table.hole_id == "H2") & (table.from_m == 20.0)].iloc[0]
    assert contact.logged_code == "GD"
    unlogged = table[table.hole_id == "H4"]
    assert not unlogged.held_out.any() and set(unlogged.learnt_from) == {"H1, H2, H3"}
    assert (unlogged[unlogged.to_m <= 24].rock_class == "granitoid").all()
    assert (unlogged[unlogged.from_m >= 24].rock_class == "skarn").all()
    test = rock.summary["held_out_test"]
    assert test["recall"] == {"granitoid": 1.0, "skarn": 1.0}
    assert set(test["accuracy_by_hole"]) == {"H1", "H2", "H3"}
    assert rock.summary["training_composites"]["H3"] == {"granitoid": 20, "skarn": 8}
    # Audit ML-05: each hole's test beside the class shares of the other logged holes, which
    # call every composite granitoid, the majority there.
    trained = rock.summary["training_composites"]
    assert trained["H2"]["granitoid"] + 20 > trained["H2"]["skarn"] + 8
    h1 = test["by_hole"]["H1"]
    assert test["holes_tested"] == 3
    assert h1["tested_composites"] + h1["not_tested"] == h1["logged_composites"] == 40
    assert h1["class_shares_accuracy"] == pytest.approx(trained["H1"]["granitoid"] / 40, abs=1e-3)
    assert h1["accuracy"] == 1.0 > h1["class_shares_accuracy"]
    assert h1["brier_score"] < h1["class_shares_brier_score"]
    # The rhyolite was never learnt; it is still named one of the known classes, and said so.
    untrained = rock.untrained.set_index("logged_code")
    assert untrained.loc["RHY", "composites"] == 7
    assert untrained.loc["RHY", ["called_granitoid", "called_skarn"]].sum() == 7
    assert set(rock.validation.columns) == {"hole_id", "logged_class", "rock_class", "composites"}


def test_a_hole_whose_class_nobody_else_logged_cannot_be_held_out():
    rng = np.random.default_rng(4)
    layout = {
        "H1": [(0, 30, "GD"), (30, 50, "SK")],
        "H2": [(0, 40, "GD")],
        "H3": [(0, 40, "GD")],
    }
    geology = pd.DataFrame(
        [("H1", 0.0, 30.0, "GD"), ("H1", 30.0, 50.0, "SK"), ("H2", 0.0, 40.0, "GD")],
        columns=["hole_id", "from_m", "to_m", "Code"],
    )
    sampling = pd.DataFrame(
        [("H3", 0.0, 40.0, "GD")], columns=["hole_id", "from_m", "to_m", "lith"]
    )
    rock = classify(_series(rng, layout), geology, sampling, _spec())
    by_hole = rock.composites.groupby("hole_id").held_out.all()
    assert not by_hole["H1"] and by_hole["H2"] and by_hole["H3"]
    assert rock.summary["held_out_test"]["recall"]["skarn"] is None
    # H1 could not be tested: all of its logged composites are counted as not tested.
    h1 = rock.summary["held_out_test"]["by_hole"]["H1"]
    assert h1["tested_composites"] == 0 and h1["not_tested"] == h1["logged_composites"] > 0
    assert "accuracy" not in h1


def test_a_composite_needs_every_element_and_a_reading_below_detection_counts_at_half_its_limit():
    rng = np.random.default_rng(5)
    series = _series(rng, {"H1": [(0, 30, "GD"), (30, 50, "SK")], "H2": [(0, 20, "SK")]})
    rb = (series.hole_id == "H1") & (series.element == "Rb") & (series.depth_m < 2.0)
    series.loc[rb, ["value_ppm", "censored", "detection_limit_ppm"]] = [np.nan, True, 40.0]
    series = series[~((series.hole_id == "H2") & (series.element == "K") & (series.depth_m < 2))]
    geology = pd.DataFrame(
        [("H1", 0.0, 30.0, "GD"), ("H1", 30.0, 50.0, "SK"), ("H2", 0.0, 20.0, "SK")],
        columns=["hole_id", "from_m", "to_m", "Code"],
    )
    spec = _spec(labels={"H1": {"table": "geology", "column": "Code"}})
    rock = classify(series, geology, pd.DataFrame(), spec)
    first = rock.composites[(rock.composites.hole_id == "H1") & (rock.composites.from_m == 0)]
    assert first.iloc[0].Rb_ppm == pytest.approx(20.0)
    assert not ((rock.composites.hole_id == "H2") & (rock.composites.from_m == 0)).any()


def test_a_code_belongs_to_one_class_and_labels_name_listed_holes():
    from mining_pipeline.core.drilling.hole_database import DatabaseSpec

    with pytest.raises(ValueError, match="one rock class only"):
        _spec(classes={"granitoid": ["GD"], "skarn": ["SK", "gd"]})
    with pytest.raises(ValueError, match="unlisted hole"):
        DatabaseSpec.model_validate(
            {
                "project": "T",
                "epsg": 32649,
                "terrain": "t.tif",
                "terrain_basis": "x",
                "collar_basis": "x",
                "composite_length_m": 2.0,
                "minimum_coverage": 0.5,
                "holes": [{"hole_id": "H1"}],
                "rock_classes": _spec().model_dump(),
            }
        )


def test_the_log_scene_draws_the_chemistry_class_beside_the_logged_lithology():
    from mining_pipeline.engine.workflows.drill_logs import LogSpecification
    from mining_pipeline.products.drill_database import log_specification

    rng = np.random.default_rng(6)
    geology, sampling = _logs()
    rock = classify(_series(rng, LAYOUT), geology, sampling, _spec())
    collars = pd.DataFrame(
        [
            {
                "hole_id": hole,
                "easting": 600_000.0 + 100 * index,
                "northing": 5_450_000.0,
                "elevation_m": 900.0,
                "length_m": 80.0,
                "azimuth_deg": 90.0,
                "dip_deg": 60.0,
                "position_basis": "synthetic",
                "elevation_basis": "synthetic",
                "trace_basis": "synthetic",
            }
            for index, hole in enumerate(LAYOUT)
        ]
    )
    database = SimpleNamespace(
        collars=collars,
        geology=geology.assign(label=geology.Code, text=geology.Code, source_file="log.xlsx"),
        rock_classes=rock,
        epsg=32649,
    )
    spec = log_specification(database)
    LogSpecification.model_validate(spec)
    by_hole = {log["hole_id"]: log["channels"] for log in spec["logs"]}
    assert [channel["key"] for channel in by_hole["H1"]] == ["logged_lithology", "pxrf_rock_class"]
    assert [channel["key"] for channel in by_hole["H4"]] == ["pxrf_rock_class"]
    interval = by_hole["H4"][0]["intervals"][0]
    assert interval["value"] == "granitoid" and "learnt from every logged hole" in interval["notes"]


def test_the_package_draws_each_hole_classified_and_the_test_of_the_logged_ones(tmp_path):
    import json

    from mining_pipeline.products.drill_database_package import PackageSpec, write_package

    rng = np.random.default_rng(7)
    geology, sampling = _logs()
    rock = classify(_series(rng, LAYOUT), geology, sampling, _spec())
    run = tmp_path / "run"
    (run / "csv").mkdir(parents=True)
    collars = pd.DataFrame(
        [
            {
                "hole_id": hole,
                "easting": 600_000.0 + 100 * index,
                "northing": 5_450_000.0,
                "elevation_m": 900.0,
                "azimuth_deg": 90.0,
                "dip_deg": 60.0,
                "length_m": 80.0,
                "toe_easting": 600_040.0 + 100 * index,
                "toe_northing": 5_450_000.0,
                "drilled_depth_m": 80.0,
            }
            for index, hole in enumerate(LAYOUT)
        ]
    )
    collars.to_csv(run / "csv" / "Collars.csv", index=False)
    rock.composites.to_csv(run / "csv" / "pXRF_Rock_Classes.csv", index=False)
    rock.validation.to_csv(run / "csv" / "pXRF_Rock_Class_Test.csv", index=False)
    rock.untrained.to_csv(run / "csv" / "pXRF_Rock_Class_Untrained_Codes.csv", index=False)
    # A hole with core boxes but no recovery or RQD has nothing to draw down it.
    collars = pd.concat([collars, collars.iloc[[0]].assign(hole_id="H5")], ignore_index=True)
    collars.to_csv(run / "csv" / "Collars.csv", index=False)
    pd.DataFrame([{"hole_id": "H5", "from_m": 0.0, "to_m": 5.0, "box": 1}]).to_csv(
        run / "csv" / "Geotechnical_Intervals.csv", index=False
    )
    summary = {
        "project": "T",
        "holes": [{"hole_id": hole, "length_m": 80.0} for hole in LAYOUT],
        "core_pxrf": {"reference": "Vanta"},
        "rock_classes": rock.summary,
    }
    (run / "Drillhole_Database.json").write_text(json.dumps(summary), encoding="utf-8")
    facts = write_package(
        run, tmp_path / "drawn", PackageSpec(project="T", epsg=32649, elements=("Cu",))
    )
    sheets = [page["sheet"] for page in facts["pages"]]
    assert sheets[-4:] == ["Rock_Classes", "Methods", "Sources", "Terms_Used"]
    assert facts["strip_logs"] == list(LAYOUT)
    assert facts["pdf_pages"] == 2 + len(LAYOUT) + 2 + 2 + 1
    # The test table and each hole's classes are written beside the sheets, and the classes lie
    # along the traces in the GeoPackage, ended at each hole's length.
    import geopandas as gpd

    package = tmp_path / "drawn" / "package"
    tested = pd.read_csv(package / "tables" / "rock_class_test.csv")
    assert {"hole_id", "logged_class", "called_granitoid", "named_as_logged"} <= set(tested)
    holes = pd.read_csv(package / "tables" / "holes.csv").set_index("hole_id")
    counts = rock.composites.groupby("hole_id").size()
    assert (holes.granitoid_composites + holes.skarn_composites)[counts.index].tolist() == (
        counts.tolist()
    )
    classes = gpd.read_file(package / "T_Drillhole_Package.gpkg", layer="rock_classes")
    assert set(classes.rock_class) <= {"granitoid", "skarn"} and classes.to_m.max() <= 80.0


def test_a_reading_below_an_unstated_limit_leaves_its_stretch_unknown():
    rng = np.random.default_rng(8)
    series = _series(rng, {"H1": [(0, 30, "GD"), (30, 50, "SK")], "H2": [(0, 20, "SK")]})
    # The Bruker writes '< LOD' without a limit: Rb at 0-2 m of H1 could lie anywhere below it.
    rb = (series.hole_id == "H1") & (series.element == "Rb") & (series.depth_m == 0.5)
    series.loc[rb, ["value_ppm", "censored", "detection_limit_ppm"]] = [np.nan, True, np.nan]
    geology = pd.DataFrame(
        [("H1", 0.0, 30.0, "GD"), ("H1", 30.0, 50.0, "SK"), ("H2", 0.0, 20.0, "SK")],
        columns=["hole_id", "from_m", "to_m", "Code"],
    )
    spec = _spec(labels={"H1": {"table": "geology", "column": "Code"}})
    rock = classify(series, geology, pd.DataFrame(), spec)
    h1 = rock.composites[rock.composites.hole_id == "H1"]
    assert 0.0 not in h1.from_m.tolist() and 2.0 in h1.from_m.tolist()


def test_a_fold_that_cannot_be_learnt_leaves_its_hole_out_of_the_test(monkeypatch):
    from mining_pipeline.core.drilling import rock_classes

    rng = np.random.default_rng(9)
    geology, sampling = _logs()
    learn = rock_classes._fit

    def collinear_without_h2(features, labels, classes):
        # Stand-in for a fold whose ratios are collinear: the one learnt without H2.
        if len(features) == folds["without_h2"]:
            raise ValueError("the declared elements' ratios are collinear")
        return learn(features, labels, classes)

    series = _series(rng, LAYOUT)
    first = classify(series, geology, sampling, _spec())
    trained = first.composites[first.composites.logged_class != ""]
    folds = {"without_h2": int((trained.hole_id != "H2").sum())}
    monkeypatch.setattr(rock_classes, "_fit", collinear_without_h2)
    rock = classify(series, geology, sampling, _spec())
    held = rock.composites.groupby("hole_id").held_out.all()
    assert not held["H2"] and held["H1"] and held["H3"]
    assert "H2" not in rock.summary["held_out_test"]["accuracy_by_hole"]


def _labelled(rows, *, length=2.0):
    """The logged code and conflicting metres of one composite 0 to ``length`` m of hole H1,
    logged with ``rows`` of ``(from_m, to_m, code)``."""

    from mining_pipeline.core.drilling.rock_classes import _label, logged_codes

    geology = pd.DataFrame(
        [("H1", float(a), float(b), code) for a, b, code in rows],
        columns=["hole_id", "from_m", "to_m", "Code"],
    )
    spec = _spec(labels={"H1": {"table": "geology", "column": "Code"}})
    codes = logged_codes(geology, pd.DataFrame(), spec)
    composite = pd.DataFrame({"hole_id": ["H1"], "from_m": [0.0], "to_m": [length]})
    found = _label(composite, codes, spec).iloc[0]
    return found.logged_code, found.logged_conflict_m


def test_overlapping_or_conflicting_logs_make_no_majority_in_any_order():
    """Audit ML-04: two conflicting 0-0.7 m entries and a 0.2-0.9 m repeat of one of them cover
    0.9 m of a 2 m composite. Summing the repeat gave that code 1.4 m, a majority, and keeping
    the first of the equal intervals made the answer depend on their order. A code counts over
    the union of its intervals, a stretch logged with two codes counts for neither, and the
    answer is the same in every order."""

    from itertools import permutations

    rows = [(0.0, 0.7, "GD"), (0.0, 0.7, "SK"), (0.2, 0.9, "GD")]
    for order in permutations(rows):
        code, conflict = _labelled(order)
        assert code == "" and conflict == pytest.approx(0.7)
    # A true duplicate counts once: 0.8 m of 2 m is no majority however often it is logged.
    assert _labelled([(0.0, 0.8, "GD")] * 3) == ("", 0.0)
    # Exactly half is no majority; 60 % is, in either order of the split interval.
    assert _labelled([(0.0, 1.0, "GD"), (1.0, 2.0, "SK")])[0] == ""
    for order in permutations([(0.0, 0.6, "GD"), (0.6, 1.2, "GD"), (1.2, 2.0, "SK")]):
        assert _labelled(order) == ("GD", 0.0)
    # Touching intervals of one code join; a conflict over part leaves the rest to its code.
    assert _labelled([(0.0, 1.3, "GD"), (1.0, 2.0, "SK"), (1.3, 2.0, "SK")]) == (
        "",
        pytest.approx(0.3),
    )
    assert _labelled([(0.0, 1.6, "GD"), (1.5, 2.0, "SK")]) == ("GD", pytest.approx(0.1))


def test_the_log_of_each_labelled_hole_is_kept_whole_beside_its_composites():
    """Audit ML-03: the database keeps each labelled hole's log as the stretches it covers, a
    repeated sample once, so the deposit check reads logged rock where no composite was made."""

    from mining_pipeline.core.drilling.rock_classes import LOGGED_COLUMNS

    rng = np.random.default_rng(3)
    geology, sampling = _logs()
    logged = classify(_series(rng, LAYOUT), geology, sampling, _spec()).logged
    assert tuple(logged.columns) == LOGGED_COLUMNS
    h3 = logged[logged.hole_id == "H3"]
    assert h3[["from_m", "to_m", "code", "logged_class"]].to_numpy().tolist() == [
        [0.0, 40.0, "GD", "granitoid"],
        [40.0, 56.0, "SK", "skarn"],
        [56.0, 70.0, "RHY", ""],
    ]
    assert not logged.conflict.any() and set(logged.hole_id) == {"H1", "H2", "H3"}


def test_a_hole_is_tested_on_composites_its_own_conversion_did_not_shape_when_asked():
    """Audit ML-01's alternative, off by default: with ``refit`` the tested hole's composites
    and the training composites come from the series it gives for that hole. A refit that
    returns the series unchanged reproduces the method of record; one that rescales the other
    holes' chemistry for H1's fold moves H1's held-out probabilities and no unlogged hole's."""

    rng = np.random.default_rng(3)
    geology, sampling = _logs()
    series = _series(rng, LAYOUT)
    spec = _spec()
    assert spec.fold_conversions is False
    assert _spec(fold_conversions=True).fold_conversions is True
    record = classify(series, geology, sampling, spec)
    same = classify(series, geology, sampling, spec, refit=lambda hole: series)
    columns = ["p_granitoid", "p_skarn", "held_out", "learnt_from"]
    pd.testing.assert_frame_equal(record.composites[columns], same.composites[columns])
    assert same.summary["held_out_test"]["conversions"] == "fitted without the tested hole"
    assert same.summary["held_out_test"]["composites_not_reached"] == 0

    # For H1's fold the other holes read as if each element were scaled from granodiorite to
    # skarn, so the fold's granitoid looks like H1's skarn.
    toward = series.element.map({e: ROCKS["SK"][e] / ROCKS["GD"][e] for e in ELEMENTS})

    def shifted(hole):
        if hole != "H1":
            return series
        other = series.hole_id != hole
        return series.assign(value_ppm=series.value_ppm.where(~other, series.value_ppm * toward))

    moved = classify(series, geology, sampling, spec, refit=shifted)
    before, after = record.composites, moved.composites
    skarn = ((before.hole_id == "H1") & (before.logged_class == "skarn")).to_numpy()
    assert (before.rock_class[skarn] == "skarn").all()
    assert (after.rock_class[skarn] == "granitoid").all()
    others = (before.hole_id != "H1").to_numpy()
    pd.testing.assert_frame_equal(before[columns][others], after[columns][others])
    # A refit series that forms none of H2's composites alike leaves H2 out of the test.
    gone = classify(
        series, geology, sampling, spec,
        refit=lambda hole: series[series.hole_id != hole] if hole == "H2" else series,
    )  # fmt: skip
    h2 = gone.composites[gone.composites.hole_id == "H2"]
    assert not h2.held_out.any() and set(h2.learnt_from) == {"H1, H2, H3"}
    assert gone.summary["held_out_test"]["composites_not_reached"] == len(h2[h2.logged_class != ""])
