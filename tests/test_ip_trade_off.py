"""A fit's trade-off is chosen among settled fits searched from the smooth side: the smoothest
that meets its misfit target, or the corner of their L-curve where the target lies past it,
never a trade-off halved until the model is held by the data alone; and a section's chargeable
threshold leaves out the cells held at the chargeability ceiling."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import section_products
from mining_pipeline.core.ip.contracts import InversionSettings
from mining_pipeline.core.ip.solvers import FitResult, _smoothest_at_target
from mining_pipeline.core.reference_doi import TARGET_NRMS_TOLERANCE
from mining_pipeline.core.trade_off import l_curve_corner


def test_the_corner_is_where_the_misfit_stops_paying_for_the_model():
    """Halving the trade-off first buys a large drop in misfit for little model norm, then
    little misfit for a large model norm; the corner lies at the turn."""

    k = np.arange(12)
    betas = list(1.0 / 2.0**k)
    phi_d = list(np.where(k < 6, 10_000.0 / 3.0**k, 10_000.0 / 3.0**6 * 0.95 ** (k - 6)))
    phi_m = list(np.where(k < 6, 10.0 * 1.1**k, 10.0 * 1.1**6 * 3.0 ** (k - 6)))
    corner = l_curve_corner(betas, phi_d, phi_m)
    assert corner is not None
    index, beta = corner
    assert index == 6 and beta == pytest.approx(1.0 / 64.0)
    assert l_curve_corner(betas[:2], phi_d[:2], phi_m[:2]) is None
    # Iterations without a usable misfit or model norm are left out, not taken as the corner.
    assert l_curve_corner([1.0, 0.5, 0.25], [10.0, 0.0, 5.0], [1.0, 2.0, 3.0]) is None


class _Cooling:
    """A cooling path's record as ``solvers.solve`` keeps it: one trade-off, misfit, model norm
    and model per iteration."""

    def __init__(self, betas, target):
        self.beta = list(betas)
        self.phi_d = [target * 0.9] * len(self.beta)
        self.phi_m = [1.0] * len(self.beta)
        self.models = [np.full(3, k, dtype=np.float32) for k in range(len(self.beta))]

    def record(self):
        return {"beta": self.beta, "phi_d": self.phi_d, "phi_m": self.phi_m}


def _settled_fits(nrms, model_norm, target, settles=lambda beta: True):
    """``again`` for a settled-fit curve: each fit at a fixed trade-off has the misfit and model
    norm the two functions give it, and settles within its iteration budget where ``settles``
    says so; every call is counted."""

    calls = []

    def again(*, beta, initial):
        calls.append(beta)
        started.append(float(np.asarray(initial)[0]))
        metadata = {
            "beta": beta,
            "phi_d": target * nrms(beta) ** 2,
            "history": {"phi_m": [model_norm(beta)]},
            "iteration_limit_reached": not settles(beta),
            "trade_off": {"rule": "fixed"},
        }
        # Each fit's model is its own trade-off, so a test can tell which model a fit started from.
        return FitResult(np.full(3, beta), np.zeros(1), np.zeros(1), metadata)

    started: list[float] = []
    again.started = started  # ty: ignore[unresolved-attribute]
    return again, calls


def _smooth_curve(beta):
    # A settled fit meets its target at a trade-off of 0.3 and fits under it below.
    return float(np.sqrt(0.25 + 0.75 * np.sqrt(beta / 0.3)))


def test_the_smoothest_settled_fit_at_the_target_is_kept_however_far_the_cooling_ran():
    """The cooling ran on to 1e-19, where a fit settled from its rough model happens to sit at
    the target (cells held at their bounds stop it fitting better). Searched from the smooth
    side, the fit kept is the smoothest that meets the target, near 0.3."""

    target = 100.0

    def nrms(beta):
        return 1.0 if beta < 1e-10 else _smooth_curve(beta)

    again, calls = _settled_fits(nrms, lambda beta: 10.0 / np.sqrt(beta), target)
    cooling = _Cooling([3.0 / 2.0**k for k in range(66)], target)
    fit = _smoothest_at_target(again, cooling, target)
    assert fit is not None
    trade_off = fit.metadata["trade_off"]
    assert trade_off["rule"] == "landed_at_target" and trade_off["reached"]
    assert trade_off["searched_from"] == "the smooth side"
    assert calls[0] == pytest.approx(3.0) and min(calls) > 1e-3
    assert 0.2 < trade_off["beta"] < 0.45
    assert abs(nrms(trade_off["beta"]) - 1.0) <= TARGET_NRMS_TOLERANCE


def test_a_target_met_only_past_the_corner_takes_the_settled_corner():
    """The settled misfit falls steeply, then flattens at 1.2 times the target: the readings
    cannot be fitted to their uncertainty by a model the regularisation allows. The fit kept
    is at the corner of the settled fits, not at the smallest trade-off searched."""

    target = 100.0

    def nrms(beta):
        return float(np.sqrt(1.44 + 3.0 * beta**0.7))

    again, calls = _settled_fits(nrms, lambda beta: 10.0 / np.sqrt(beta), target)
    fit = _smoothest_at_target(again, _Cooling([3.0 / 2.0**k for k in range(40)], target), target)
    assert fit is not None
    trade_off = fit.metadata["trade_off"]
    assert trade_off["rule"] == "l_curve_corner" and not trade_off["reached"]
    assert "stopped falling above its target" in trade_off["reason"]
    assert trade_off["beta"] > min(calls) and trade_off["beta"] >= 1e-3
    assert len(trade_off["fits"]) == len(calls)


def test_a_misfit_that_steps_across_the_target_keeps_the_smoothest_fit_under_it():
    """On BT-1B-04 the settled misfit fell from 1.23 to 0.78 of its target between trade-offs
    of 0.52 and 0.45, so no fit landed within the tolerance. The fit kept is the smoothest under
    the target, not the closest above it, and every refining fit started from the nearest
    smoother settled fit."""

    target = 100.0

    def nrms(beta):
        return 1.23 if beta > 0.48 else 0.78

    again, calls = _settled_fits(nrms, lambda beta: 10.0 / np.sqrt(beta), target)
    fit = _smoothest_at_target(again, _Cooling([7.0 / 2.0**k for k in range(30)], target), target)
    assert fit is not None
    trade_off = fit.metadata["trade_off"]
    assert trade_off["rule"] == "landed_at_target" and not trade_off["reached"]
    under = [beta for beta in calls if nrms(beta) < 1.0]
    assert trade_off["beta"] == pytest.approx(max(under))
    assert nrms(trade_off["beta"]) < 1.0
    for index, (beta, start) in enumerate(zip(calls, again.started, strict=True)):
        smoother = [b for b in calls[:index] if b > beta]
        if smoother and index > 0:
            assert start == pytest.approx(min(smoother))


def test_a_first_settled_fit_at_the_target_ends_the_search():
    target = 50.0
    again, calls = _settled_fits(lambda beta: 1.02, lambda beta: 5.0, target)
    fit = _smoothest_at_target(again, _Cooling([2.0, 1.0, 0.5], target), target)
    assert fit is not None and calls == [2.0]
    assert fit.metadata["trade_off"]["rule"] == "landed_at_target"


def test_a_fit_that_did_not_settle_is_not_kept_where_a_settled_one_can_be():
    """IP-05: the misfit steps across the target, and every fit under it ran out of its
    iteration budget before it settled. The fit kept is a settled one, the smoothest of those
    closest to the target from above, not the unsettled fit the search ended on."""

    target = 100.0

    def nrms(beta):
        return 1.23 if beta > 0.48 else 0.78

    again, calls = _settled_fits(
        nrms, lambda beta: 10.0 / np.sqrt(beta), target, settles=lambda beta: beta > 0.48
    )
    fit = _smoothest_at_target(again, _Cooling([7.0 / 2.0**k for k in range(30)], target), target)
    assert fit is not None
    trade_off = fit.metadata["trade_off"]
    assert not fit.metadata["iteration_limit_reached"] and trade_off["settled"]
    assert not trade_off["reached"] and trade_off["beta"] > 0.48
    assert trade_off["beta"] == pytest.approx(max(calls))


def test_an_unsettled_fit_turns_no_corner():
    """IP-05: a fit that ran out of its budget at 3 looks like the flat arm of the L-curve after
    a steep step; it is no settled point of the curve, so the search goes on and lands on the
    settled fit at the target below it."""

    target = 100.0
    curve = {300.0: (10.0, 1.0), 30.0: (3.0, 2.0), 3.0: (2.9, 20.0), 0.3: (1.0, 5.0)}

    def nearest(beta):
        return curve[min(curve, key=lambda key: abs(np.log(key / beta)))]

    again, calls = _settled_fits(
        lambda beta: nearest(beta)[0],
        lambda beta: nearest(beta)[1],
        target,
        settles=lambda beta: not np.isclose(beta, 3.0),
    )
    fit = _smoothest_at_target(again, _Cooling([300.0, 150.0], target), target)
    assert fit is not None
    trade_off = fit.metadata["trade_off"]
    assert trade_off["rule"] == "landed_at_target" and trade_off["reached"]
    assert trade_off["beta"] == pytest.approx(0.3) and trade_off["settled"]


def test_a_search_in_which_no_fit_settled_says_so():
    """IP-05: no fit of the search settled within its budget; the fit kept carries that, and
    its own record says it stopped at its iteration limit."""

    target = 100.0
    again, _calls = _settled_fits(
        _smooth_curve, lambda beta: 10.0 / np.sqrt(beta), target, settles=lambda beta: False
    )
    fit = _smoothest_at_target(again, _Cooling([3.0, 1.5], target), target)
    assert fit is not None
    trade_off = fit.metadata["trade_off"]
    assert trade_off["settled"] is False and "settled" in trade_off["unresolved"]
    assert fit.metadata["iteration_limit_reached"]


def test_a_fit_that_spent_its_iterations_is_not_labelled_as_reaching_its_target():
    """IP-05: a misfit within the tolerance does not show that a fit converged. A fit that spent
    its iteration budget is labelled by that, as a magnetic fit is, and is held to diagnostic
    use; a settled fit at its target, and invalid numerics, keep their labels."""

    from mining_pipeline.core.ip.model_support import electrical_model_support
    from mining_pipeline.core.ip.solvers import fit_metrics

    settings = InversionSettings()
    observed = np.linspace(1.0, 2.0, 20)
    at_target = observed + 0.1 * np.where(np.arange(20) % 2, 1.0, -1.0)
    sigma = np.full(20, 0.1)
    spent = fit_metrics(observed, at_target, sigma, iterations=20, limit=20, settings=settings)
    assert spent["normalised_rms"] == pytest.approx(1.0)
    assert spent["status"] == "ITERATION_LIMIT" and spent["iteration_limit_reached"]
    settled = fit_metrics(observed, at_target, sigma, iterations=7, limit=20, settings=settings)
    assert settled["status"] == "FIT_TARGET_REACHED"
    invalid = fit_metrics(observed, at_target * np.nan, sigma, iterations=20, limit=20,
                          settings=settings)  # fmt: skip
    assert invalid["status"] == "INVALID_NUMERICS"
    metadata = {
        "dc": spent,
        "ip": settled,
        "depth_of_investigation": {"ip": {"usable": True}, "threshold": 0.4},
    }
    support = electrical_model_support(metadata)
    assert not support.eligible and "DC fit ITERATION_LIMIT" in support.decision_basis


def test_the_corner_ignores_iterates_that_coincide_and_the_turn_out_of_a_stalled_start():
    """Once the trade-off no longer holds the model, successive iterates coincide, and three
    nearly coincident points have an unbounded curvature; and a path leaving a trade-off too
    large to move its model turns the other way. Neither is the corner."""

    betas = [1.0 / 2.0**k for k in range(12)]
    phi_d = [1000.0, 999.0, 300.0, 90.0, 30.0, 12.0, 11.5, 11.3, 11.3001, 11.3002, 11.3003, 11.2]
    phi_m = [1e-4, 1.0, 1.3, 1.7, 2.2, 2.9, 9.0, 27.0, 27.0001, 27.0002, 27.0003, 81.0]
    corner = l_curve_corner(betas, phi_d, phi_m)
    assert corner is not None
    index, beta = corner
    assert index == 5 and beta == pytest.approx(betas[5])


def test_a_fit_that_cannot_reach_its_target_takes_the_corner(tmp_path):
    """Readings given far less uncertainty than their noise cannot be fitted to it; the fit is
    then the one at the corner of the settled fits' L-curve, a trade-off well above where the
    halving ended, and its record says why."""

    import geopandas as gpd
    from shapely.geometry import LineString, Point

    from mining_pipeline.core.ip import workflow
    from tests.test_ip_inversion import EPSG, _synthetic_line

    folder, xe, ze, _topo = _synthetic_line(tmp_path)
    stations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": "T1",
            "station_m": xe,
            "easting": 600_000.0 + xe,
            "northing": 5_000_000.0 + 0.0 * xe,
            "elevation_m": ze,
        },
        geometry=[Point(600_000.0 + x, 5_000_000.0) for x in xe],
        crs=f"EPSG:{EPSG}",
    )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["T1"], "electrode_spacing_m": [25.0], "source_folder": [str(folder)]},
        geometry=[LineString([(600_000.0, 5_000_000.0), (600_400.0, 5_000_000.0)])],
        crs=f"EPSG:{EPSG}",
    )
    support = type("Support", (), {"lines": lines, "stations": stations})()
    out = tmp_path / "deliverables"
    out.mkdir()
    settings = InversionSettings(
        padding_m=400.0, max_iterations=20, min_depth_m=120.0, doi=False,
        dc_relative_error=0.0005, dc_noise_floor_fraction=0.0001,
    )  # fmt: skip
    result = workflow.invert_delivered_lines(
        support, out, data_prefix="XV_Test", target_epsg=EPSG, settings=settings
    )
    assert result is not None
    dc = result.lines[0].metadata["dc"]
    trade_off = dc["trade_off"]
    assert trade_off["rule"] == "l_curve_corner"
    assert "settled fits' misfit stopped falling above its target" in trade_off["reason"]
    searched = [fit["beta"] for fit in trade_off["fits"]]
    assert len(searched) >= 3 and trade_off["beta"] > min(searched)
    assert trade_off["beta"] > min(trade_off["cooled"]["beta"])
    assert dc["beta"] == pytest.approx(trade_off["beta"])
    assert dc["status"] != "FIT_TARGET_REACHED"


def test_a_sections_threshold_leaves_out_the_cells_held_at_the_ceiling():
    cells = pd.DataFrame(
        {
            "chargeability_mv_v": [500.0, 500.0, 500.0, 10.0, 12.0, 11.0],
            "cell_m": 25.0,
            "doi_index": 0.1,
        }
    )
    settings = InversionSettings(chargeable_min_mv_v=8.0)
    threshold = section_products.chargeable_threshold(cells, settings)
    # Nine tenths of the area of the three cells left lie at or below the highest of them.
    assert threshold == pytest.approx(12.0)


def test_a_reference_pair_taken_at_the_corner_stays_at_the_corner():
    """A first reference fit whose target lies past its corner is not searched for its target
    again: the second fit is made at the corner's trade-off, from the first fit's model."""

    from mining_pipeline.core.ip.inversion import _reference_pair

    calls = []

    def run(value, stage, **options):
        calls.append((value, stage, options))
        trade_off = {"rule": "fixed"}
        if stage.endswith("_cooled"):
            trade_off = {"rule": "l_curve_corner", "beta": 0.3, "fits": [{"beta": 0.3}]}
        metadata = {"target_phi_d": 100.0, "beta": 0.3, "status": "x", "iterations": 4}
        metadata["trade_off"] = trade_off
        return FitResult(np.full(2, value), np.zeros(1), np.zeros(1), metadata)

    first, second, record = _reference_pair(run, ("low", 10.0), ("high", 1000.0))
    assert [stage for _value, stage, _options in calls] == ["low_cooled", "high"]
    assert calls[1][2]["beta"] == pytest.approx(0.3)
    assert np.allclose(calls[1][2]["initial"], first.model)
    assert record["rule"] == "l_curve_corner" and not record["reached"]
    assert record["first"]["beta"] == record["second"]["beta"] == pytest.approx(0.3)
    assert second.metadata["trade_off"]["rule"] == "fixed"
