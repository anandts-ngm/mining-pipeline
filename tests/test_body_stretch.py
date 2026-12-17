"""A body checked on its own stretch of a hole (audit VAL-05; ``drilling.deposit-check``'s
``body_stretch``, off by default): the stretches that could lie inside a body under the hole's
and the body's position uncertainty, the out-of-body control, and the evidence read from them."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from tests.helpers import deposit_runs
from tests.test_deposit_check import PRIORS, STEM, _specification, _table

COLLAR = (685_000.0, 5_452_000.0, 900.0)


def _vertical(length: float = 100.0, hole: str = "H") -> pd.DataFrame:
    from mining_pipeline.core.drilling.crossings import hole_samples

    east, north, top = COLLAR
    collars = pd.DataFrame(
        [{"hole_id": hole, "easting": east, "northing": north, "elevation_m": top,
          "azimuth_deg": 0.0, "dip_deg": 90.0, "length_m": length}]
    )  # fmt: skip
    return hole_samples(collars, 2.0)


def _column(name: str, top: float, base: float, cell_m: float) -> pd.DataFrame:
    """A body of ``cell_m`` cells stacked under the collar from ``top`` to ``base`` m down."""

    east, north, ground = COLLAR
    depths = np.arange(top + cell_m / 2, base, cell_m)
    return pd.DataFrame(
        {"target": name, "easting": east, "northing": north, "elevation_m": ground - depths,
         "cell_m": cell_m}
    )  # fmt: skip


def _spans(windows: pd.DataFrame, support: str, target=None) -> list[tuple[float, float]]:
    rows = windows[windows["support"] == support]
    if target is not None:
        rows = rows[rows["target"] == target]
    return list(zip(rows["from_m"], rows["to_m"], strict=True))


def test_an_unsurveyed_path_spreads_as_its_drawn_paths_do_and_a_vertical_hole_ignores_azimuth():
    """The analytic spread of an unsurveyed path is what the deviation draws give, within the
    draws' station steps and their own noise, and grows as the depth to the power 1.5."""

    from mining_pipeline.core.drilling.trajectories import (
        DeviationModel,
        desurvey,
        deviation_draws,
        deviation_sd_m,
        trace_points,
    )

    model = DeviationModel(2.0, 1.0)
    rng = np.random.default_rng(7)
    depths = np.array([100.0, 200.0, 300.0])
    md, azimuth, dip = deviation_draws(45.0, 60.0, 300.0, model, draws=4000, rng=rng)
    drawn = desurvey(np.zeros((4000, 3)), md, azimuth, dip, depths)
    nominal = trace_points((0.0, 0.0, 0.0), 45.0, 60.0, depths)
    measured = np.sqrt(((drawn - nominal[None]) ** 2).sum(axis=-1).mean(axis=0))
    expected = deviation_sd_m(depths, 60.0, model)
    assert np.allclose(measured, expected, rtol=0.15)
    assert expected[1] / expected[0] == pytest.approx(2**1.5)
    # A vertical hole's azimuth turns nothing; only its dip's walk moves it.
    assert deviation_sd_m(200.0, 90.0, DeviationModel(5.0, 0.0)) == pytest.approx(0.0, abs=1e-9)
    assert float(deviation_sd_m(0.0, 60.0, model)) == 0.0


def test_a_points_distance_to_a_bodys_cells_is_exact_within_its_reach():
    from mining_pipeline.core.drilling.crossings import cell_distance

    centres = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]])
    points = np.array([[2.0, 3.0, 1.0], [20.0, 0.0, 0.0], [5.0, 8.0, 9.0], [40.0, 0.0, 0.0]])
    found = cell_distance(points, centres, 10.0, 6.0)
    assert found[0] == 0.0
    assert found[1] == pytest.approx(5.0)
    assert found[2] == pytest.approx(math.hypot(3.0, 4.0))
    assert math.isinf(found[3])
    assert math.isinf(cell_distance(points[:1], centres, 10.0, 6.0)[0]) is False
    # Reach is per point: the same point is found within a reach of 5 and not within 4.9.
    assert np.isinf(cell_distance(points[1:2], centres, 10.0, np.array([4.9])))[0]


def test_an_anomaly_between_two_bodies_enters_neither_bodys_stretch_but_the_control():
    """Two bodies on one hole, 10-20 m and 70-80 m down, each allowed 11 m (two standard
    deviations of half a 10 m cell, the hole known exactly, plus half a 2 m sample): each body
    is read from 0-32 m and 58-92 m, and the ground between, 32-58 m, and below, is the control.
    An anomaly at 40-50 m therefore validates neither body."""

    from mining_pipeline.core.drilling.crossings import IN_BODY, OUTSIDE_BODIES, body_windows

    samples = _vertical()
    cells = pd.concat([_column("A", 10.0, 20.0, 10.0), _column("B", 70.0, 80.0, 10.0)])
    windows = body_windows(
        samples, cells, np.zeros(len(samples)), {"H": ["A", "B"]}, body_sd_cells=0.5, coverage=2.0
    )
    assert _spans(windows, IN_BODY, "A") == [(0.0, 32.0)]
    assert _spans(windows, IN_BODY, "B") == [(58.0, 92.0)]
    assert _spans(windows, OUTSIDE_BODIES) == [(32.0, 58.0), (92.0, 100.0)]
    assert set(windows.loc[windows.support == IN_BODY, "allowance_m"]) == {11.0}
    anomaly = (40.0, 50.0)
    for top, base in _spans(windows, IN_BODY):
        assert base <= anomaly[0] or top >= anomaly[1]


def test_the_allowance_grows_with_the_holes_uncertainty_and_vanishes_only_with_every_term():
    from mining_pipeline.core.drilling.crossings import IN_BODY, OUTSIDE_BODIES, body_windows

    samples = _vertical()
    cells = _column("A", 40.0, 60.0, 10.0)

    def window(sd: float, cells_sd: float) -> list[tuple[float, float]]:
        found = body_windows(
            samples, cells, np.full(len(samples), sd), {"H": ["A"]}, body_sd_cells=cells_sd,
            coverage=2.0,
        )  # fmt: skip
        return _spans(found, IN_BODY, "A")

    # Every term zero: the samples touching the body's cells (within half a sample) alone.
    assert window(0.0, 0.0) == [(38.0, 62.0)]
    assert window(3.0, 0.0) == [(32.0, 68.0)]
    assert window(3.0, 0.4) == [(28.0, 72.0)]
    # A body the hole never nears leaves the whole hole as the control.
    far = body_windows(
        samples, _column("A", 40.0, 60.0, 10.0).assign(easting=COLLAR[0] + 500.0),
        np.zeros(len(samples)), {}, body_sd_cells=1.0, coverage=2.0,
    )  # fmt: skip
    assert _spans(far, OUTSIDE_BODIES) == [(0.0, 100.0)]


def test_a_grazing_contact_reads_the_grazed_stretch_and_nothing_farther():
    """A body whose single 10 m cell column stands 8 m east of a vertical hole, 50-60 m down:
    the hole grazes it within the allowance (4 m of body uncertainty at two standard deviations
    is 8 m, plus 1 m) only where its depth range lies, so the stretch is the body's depth range
    widened by what remains of the allowance after the 3 m between the hole and the cells'
    face."""

    from mining_pipeline.core.drilling.crossings import IN_BODY, body_windows

    samples = _vertical()
    cells = _column("G", 50.0, 60.0, 10.0).assign(easting=COLLAR[0] + 8.0)
    found = body_windows(
        samples, cells, np.zeros(len(samples)), {"H": ["G"]}, body_sd_cells=0.4, coverage=2.0
    )
    # 9 m of reach, 3 m used crossing to the face: sqrt(9^2 - 3^2) = 8.5 m along the hole.
    assert _spans(found, IN_BODY, "G") == [(42.0, 68.0)]


def _stretch_spec(folder, on: bool):
    folder.mkdir(parents=True, exist_ok=True)
    path = _specification(folder)
    if on:
        spec = json.loads(path.read_text("utf-8"))
        spec |= {
            "body_stretch": True,
            "standard_exceptions": {"body_stretch": "test: each body read on its own stretch"},
        }
        path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _two_bodies(folder, cells=None):
    """A run of two bodies on SKARN, which is vertical at its collar and logs skarn and carries
    Zn, Pb and Fe down to 50 m, granite with background metal below: one body of 2 m cells
    stands 10-20 m down it, in the skarn, the other 80-90 m down, in the granite."""

    east, north, ground = 685_000.0, 5_452_000.0, 900.0

    def column(top, base):
        depths = np.arange(top + 1.0, base, 2.0)
        return np.array([(east, north, ground - depth) for depth in depths])

    footprint = box(684_990, 5_451_990, 685_010, 5_452_010)
    targets = [
        ("body", "upper", None, footprint, 10.0, 20.0, {"magnetic": ["direct"]}),
        ("body", "lower", None, footprint, 80.0, 90.0, {"magnetic": ["direct"]}),
    ]
    held = (
        cells
        if cells is not None
        else {"upper": (column(10, 20), 2.0), "lower": (column(80, 90), 2.0)}
    )
    licence = folder / "test_deposit_priors.json"
    return deposit_runs.hypotheses_run(folder / "hypotheses", licence, targets, cells=held)


def test_each_body_reads_its_own_stretch_and_the_rest_of_the_hole_is_its_control(tmp_path):
    """Under the method of record both bodies read SKARN's whole length, so the skarn and its
    metals above 50 m count for the body in the granite below; on their own stretches the upper
    body reads skarn and the lower granite, and both are set against the hole's control."""

    from mining_pipeline.engine.workflows.deposit_check import execute

    off = _stretch_spec(tmp_path / "off", False)
    on = _stretch_spec(tmp_path / "on", True)
    database = deposit_runs.database_run(tmp_path / "database")
    execute(off, tmp_path / "record", database_run=database,
            hypotheses_run=_two_bodies(tmp_path / "off"))  # fmt: skip
    record = _table(tmp_path / "record" / "package", "evidence_verdicts")
    assert "support" not in record
    assert not (tmp_path / "record" / "package" / "tables" / "body_stretches.csv").exists()
    bodies = record[record.prediction_kind == "body"].set_index(["prediction", "evidence"])
    for kind in ("host_rock", "geochemistry:fe_zn_skarn", "magnetic"):
        assert bodies.loc[("upper", kind), "observed"] == bodies.loc[("lower", kind), "observed"]

    execute(on, tmp_path / "stretch", database_run=database,
            hypotheses_run=_two_bodies(tmp_path / "on"))  # fmt: skip
    package = tmp_path / "stretch" / "package"
    rows = _table(package, "evidence_verdicts")
    windows = _table(package, "body_stretches")
    # The holes no body comes near are their own control, whole.
    assert _spans(windows[windows.hole_id == "GRANITE"], "outside bodies") == [(0.0, 100.0)]
    windows = windows[windows.hole_id == "SKARN"]
    # The collar's 5 m plan and 3 m height uncertainty and a 2 m cell's, at two standard
    # deviations, allow 12.3 m beside the cells and half a 2 m sample more; the vertical hole
    # does not deviate here, its dip's walk being well under a metre within 100 m.
    assert _spans(windows, "in body", "upper") == [(0.0, 34.0)]
    assert _spans(windows, "in body", "lower") == [(66.0, 100.0)]
    assert _spans(windows, "outside bodies") == [(34.0, 66.0)]
    inside = rows[rows.prediction_kind == "body"].set_index(["prediction", "evidence"])
    assert set(inside["support"]) == {"in body"}
    assert inside.loc[("upper", "host_rock"), "observed"] == "carbonate"
    assert inside.loc[("lower", "host_rock"), "observed"] == "felsic_intrusive"
    assert inside.loc[("upper", "magnetic"), "observed"] == "direct"
    assert inside.loc[("lower", "magnetic"), "observed"] != "direct"
    assert "in 0-34 m down the hole" in str(inside.loc[("upper", "host_rock"), "reason"])
    control = rows[rows.prediction_kind == "body control"]
    assert set(control["support"]) == {"outside bodies"}
    assert set(control["prediction"]) == {"upper", "lower"}
    assert set(control["support_m"]) == {32.0}
    # Whole-hole predictions keep the whole hole.
    assert set(rows.loc[rows.prediction_kind == "licence priors", "support"]) == {"whole hole"}
    contrast = _table(package, "body_contrast")
    assert set(contrast.prediction) == {"upper", "lower"}
    facts = json.loads((package / f"{STEM}_Facts.json").read_text("utf-8"))
    assert facts["body_stretch"]["collars"]["SKARN"]["position_sd_m"] == 5.0
    assert facts["body_stretch"]["in_body_stretches"] == 2
    record_facts = json.loads(
        (tmp_path / "record" / "package" / f"{STEM}_Facts.json").read_text("utf-8")
    )
    # The whole hole's own observations are the method of record's either way.
    assert facts["holes"]["SKARN"] == record_facts["holes"]["SKARN"]


def test_a_body_without_cells_or_a_collar_without_uncertainty_is_refused(tmp_path):
    """Neither can be placed to within an allowance, so the check stops rather than fall back
    to the prism or to a hole known exactly."""

    from mining_pipeline.engine.workflows.deposit_check import execute

    database = deposit_runs.database_run(tmp_path / "database")
    spec = _stretch_spec(tmp_path / "a", True)
    with pytest.raises(ValueError, match="record no cells"):
        execute(spec, tmp_path / "a" / "out", database_run=database,
                hypotheses_run=_two_bodies(tmp_path / "a", cells={}))  # fmt: skip
    collars = pd.read_csv(database / "csv" / "Collars.csv").drop(columns="position_sd_m")
    collars.to_csv(database / "csv" / "Collars.csv", index=False)
    spec = _stretch_spec(tmp_path / "b", True)
    with pytest.raises(ValueError, match="collar uncertainty"):
        execute(spec, tmp_path / "b" / "out", database_run=database,
                hypotheses_run=_two_bodies(tmp_path / "b"))  # fmt: skip


def test_evidence_read_on_a_stretch_keeps_the_runs_yardsticks(tmp_path):
    """Clipping cuts each interval to the stretch; the distance to intrusive core is measured
    to the hole's intrusive core wherever it lies, so a stretch just above an intrusion is still
    proximal to it."""

    from mining_pipeline.core.drilling.deposit_check import _geology, clip_spans
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    rocks = pd.DataFrame(
        {"hole_id": "H", "from_m": [0.0, 30.0], "to_m": [30.0, 60.0], "code": ["SK", "GD"],
         "code_source": "logged", "host": ["carbonate", "felsic_intrusive"],
         "intrusive": [False, True], "metres": [30.0, 30.0]}
    )  # fmt: skip
    cut = clip_spans(rocks, [(20.0, 28.0)])
    assert cut[["from_m", "to_m", "metres"]].values.tolist() == [[20.0, 28.0, 8.0]]
    assert clip_spans(rocks, [(10.0, 40.0)])["metres"].tolist() == [20.0, 10.0]
    assert clip_spans(rocks, [(70.0, 80.0)]).empty
    compiled = load_licence(deposit_runs.licence(tmp_path, PRIORS))
    # Read alone, the stretch holds no intrusive core and so cannot say how far it lies from
    # any; read beside the hole's, the granodiorite 2-10 m below it is proximal.
    alone = _geology(cut, compiled)
    beside = _geology(cut, compiled, rocks)
    assert alone["intrusion_proximity"].levels == ("proximal", "distal", "remote")
    assert beside["intrusion_proximity"].levels == ("proximal",)
    assert alone["host_rock"] == beside["host_rock"]
