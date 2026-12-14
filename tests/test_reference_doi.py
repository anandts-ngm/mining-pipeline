"""The Oldenburg & Li reference-model DOI where the right answer is known.

A survey sees the ground beneath it and loses it with depth, so a correct depth of
investigation calls the shallow ground under the survey constrained, the deep ground and the
padding unconstrained, and rises with depth. Before October 2026 the pair was run with the
production fits' sensitivity weighting and called the top 50 m of a drone survey 9 %
constrained and 200-250 m 55 %.
"""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.reference_doi import (
    PAIR_NRMS_TOLERANCE,
    TRADE_OFF_FITS,
    depth_envelope,
    pair_misfit,
    reference_pair_index,
    trade_off_at_target,
)

#: Depth bands that each hold cells of both test meshes, which coarsen downwards.
BANDS = ((0, 50), (50, 80), (80, 120), (120, 250))


def test_the_envelope_keeps_a_column_no_more_constrained_than_the_ground_above_it():
    # Two 10 m columns over one 20 m cell spanning both.
    centres = np.array(
        [[5, -5], [5, -15], [5, -25], [15, -5], [15, -15], [15, -25], [10, -40]], float
    )
    widths = np.array([[10, 10]] * 6 + [[20, 10]], float)
    index = np.array([0.9, 0.1, 0.5, 0.1, 0.1, 0.1, 0.05])
    enveloped = depth_envelope(index, centres, widths, -centres[:, 1], 0.2)
    # The unresolved surface cell keeps its value without condemning the column; below the
    # first constrained cell the column cannot regain constraint, and the wide cell takes the
    # least constrained of the columns it spans.
    np.testing.assert_allclose(enveloped, [0.9, 0.1, 0.5, 0.1, 0.1, 0.1, 0.5])
    centres3 = np.array([[5, 5, -5], [5, 5, -15], [15, 5, -5], [15, 5, -15], [10, 10, -30]], float)
    widths3 = np.array([[10, 10, 10]] * 4 + [[20, 20, 10]], float)
    enveloped = depth_envelope(
        np.array([0.1, 0.5, 0.1, 0.1, 0.1]), centres3, widths3, -centres3[:, 2], 0.2
    )
    np.testing.assert_allclose(enveloped, [0.1, 0.5, 0.1, 0.1, 0.5])


def _two_columns_through_a_wide_cell(x0=0.0, z0=0.0, mirrored=False):
    """Two 10 m columns, a 20 m cell spanning both, and the two columns again beneath it: the
    coarse-to-fine transition of an adaptive mesh. The left column turns unconstrained at
    15 m below its first constrained cell; the right one stays constrained."""

    left, right = (15.0, 5.0) if mirrored else (5.0, 15.0)
    centres = np.array(
        [[left, -5], [left, -15], [right, -5], [right, -15], [10, -25], [left, -35], [right, -35]],
        float,
    ) + [x0, z0]
    widths = np.array([[10, 10]] * 4 + [[20, 10]] + [[10, 10]] * 2, float)
    index = np.array([0.1, 0.8, 0.1, 0.1, 0.1, 0.1, 0.2])
    return index, centres, widths, -(centres[:, 1] - z0)


def _shared_column_pairs(centres, widths):
    """Each (upper, lower) pair of cells that share some of their horizontal extent."""

    lower, upper = centres - widths / 2, centres + widths / 2
    pairs = []
    for a in range(len(centres)):
        for b in range(len(centres)):
            overlap = np.minimum(upper[a, :-1], upper[b, :-1]) - np.maximum(
                lower[a, :-1], lower[b, :-1]
            )
            if (overlap > 1e-9).all() and centres[a, -1] > centres[b, -1]:
                pairs.append((a, b))
    return pairs


def test_the_envelope_holds_beneath_a_wide_cell_and_a_second_pass_changes_nothing():
    """IP-06: the wide cell takes the left column's 0.8, so the right column's cell beneath it
    must not read 0.2, constrained under the 0.4 cut, below ground that is not."""

    threshold = 0.4
    for x0, z0, mirrored in ((0.0, 0.0, False), (0.0, 0.0, True), (512_345.0, 1_634.0, False)):
        index, centres, widths, depths = _two_columns_through_a_wide_cell(x0, z0, mirrored)
        enveloped = depth_envelope(index, centres, widths, depths, threshold)
        np.testing.assert_allclose(enveloped, [0.1, 0.8, 0.1, 0.1, 0.8, 0.8, 0.8])
        again = depth_envelope(enveloped, centres, widths, depths, threshold)
        np.testing.assert_array_equal(again, enveloped)
        for a, b in _shared_column_pairs(centres, widths):
            assert enveloped[b] >= enveloped[a] or index[a] > threshold, (a, b)


def test_the_envelope_holds_through_coarsening_and_refining_in_both_horizontal_directions():
    rng = np.random.default_rng(6)
    fine = [(x, y) for x in (5.0, 15.0) for y in (5.0, 15.0)]
    centres = np.array(
        [[x, y, -5.0] for x, y in fine]
        + [[x, y, -15.0] for x, y in fine]
        + [[10.0, 10.0, -25.0]]
        + [[x, y, -35.0] for x, y in fine]
        + [[10.0, 10.0, -50.0]]
    )
    widths = np.array([[10.0, 10.0, 10.0]] * 8 + [[20.0, 20.0, 10.0]] + [[10.0, 10.0, 10.0]] * 4)
    widths = np.vstack([widths, [[20.0, 20.0, 20.0]]])
    depths = -centres[:, 2]
    pairs = _shared_column_pairs(centres, widths)
    for _ in range(200):
        index = rng.uniform(0.0, 1.0, len(centres))
        index[rng.uniform(size=len(index)) < 0.1] = np.nan
        enveloped = depth_envelope(index, centres, widths, depths, 0.4)
        assert np.all(np.isnan(enveloped) == np.isnan(index))
        finite = np.isfinite(index)
        assert np.all(enveloped[finite] >= index[finite])
        np.testing.assert_array_equal(
            depth_envelope(enveloped, centres, widths, depths, 0.4), enveloped
        )
        order = rng.permutation(len(centres))
        np.testing.assert_array_equal(
            depth_envelope(index[order], centres[order], widths[order], depths[order], 0.4),
            enveloped[order],
        )
        # Below a cell at or under the cut every cell sharing its ground is at least as large.
        for a, b in pairs:
            if finite[a] and finite[b] and index[a] <= 0.4:
                assert enveloped[b] >= enveloped[a], (a, b)


def test_the_index_is_scaled_to_the_bottom_of_the_mesh_or_refused():
    centres = np.array([[0.0, -5.0], [0.0, -15.0], [0.0, -25.0]])
    widths = np.full((3, 2), 10.0)
    common = {"centres": centres, "widths": widths, "depths": -centres[:, 1], "threshold": 0.2}
    index, record = reference_pair_index(
        np.zeros(3), np.array([0.0, 0.4, 0.8]), 0.0, 1.0, survey_columns=np.ones(3, bool), **common
    )
    assert record["usable"] and record["bottom_ratio"] == pytest.approx(0.8)
    np.testing.assert_allclose(index, [0.0, 0.5, 1.0])
    # The reference no longer governs the bottom of the mesh: Oldenburg & Li's R_b <= 0.2.
    index, record = reference_pair_index(
        np.zeros(3), np.array([0.0, 0.4, 0.1]), 0.0, 1.0, survey_columns=np.ones(3, bool), **common
    )
    assert not record["usable"] and "bottom of the mesh" in record["reason"]
    assert np.isnan(index).all()
    with pytest.raises(ValueError):
        reference_pair_index(
            np.zeros(3), np.zeros(3), 1.0, 1.0, survey_columns=np.ones(3, bool), **common
        )


def test_the_trade_off_is_moved_until_the_converged_fit_sits_at_the_target():
    # A cooled fit stops as soon as its misfit drops below the target; converged at that
    # trade-off it overfits. As on the ZN-L3 DC line, the misfit stays near 0.67 over four
    # decades of trade-off before it rises to the target, here at beta 0.03.
    tried = []

    def converge(beta, model):
        tried.append(beta)
        return f"fit at {beta:g}", 100.0 * (0.45 + beta / 0.055), model, True

    beta, fit, record = trade_off_at_target(converge, 4.19e-6, np.zeros(2), target_phi=100.0)
    assert record["reached"] and abs(np.sqrt(0.45 + beta / 0.055) - 1.0) <= 0.05
    assert fit == f"fit at {beta:g}" and len(tried) <= TRADE_OFF_FITS
    assert [entry["beta"] for entry in record["fits"]] == pytest.approx(tried)

    def stuck(beta, model):
        return "stuck", 25.0, model, True

    beta, fit, record = trade_off_at_target(stuck, 1.0, np.zeros(2), target_phi=100.0)
    assert not record["reached"] and len(record["fits"]) == TRADE_OFF_FITS

    def unsettled(beta, model):
        return "at its budget", 100.0, model, False

    # At the target misfit every time, but stopped by its iteration budget every time.
    beta, fit, record = trade_off_at_target(unsettled, 1.0, np.zeros(2), target_phi=100.0)
    assert not record["reached"] and not any(entry["settled"] for entry in record["fits"])


def test_two_fits_at_different_misfits_are_not_compared():
    assert pair_misfit(0.98, 1.03)["comparable"]
    record = pair_misfit(0.95, 0.95 + 2 * PAIR_NRMS_TOLERANCE)
    assert not record["comparable"]
    assert record["difference"] == pytest.approx(2 * PAIR_NRMS_TOLERANCE)
    assert record["first_normalised_rms"] == 0.95


def _profile(depth, volumes, index, under, threshold):
    rows = []
    for top, bottom in BANDS:
        selected = under & (depth >= top) & (depth < bottom)
        rows.append(
            (
                float(np.average(index[selected] <= threshold, weights=volumes[selected])),
                float(np.median(index[selected])),
            )
        )
    return rows


def _assert_a_depth_of_investigation(rows, padding, *, top_constrained):
    """Constrained near the top, lost with depth, none of the padding.

    Before the fix the magnetic pair failed every clause: 9 % of the top band constrained,
    55 % of the deepest, and a fifth of the padding.
    """

    constrained = [row[0] for row in rows]
    medians = [row[1] for row in rows]
    assert max(constrained) >= top_constrained
    assert constrained[-1] < constrained[0]
    assert constrained[-1] <= 0.5 * max(constrained)
    assert medians[-1] > medians[0]
    assert padding <= 0.05


def test_the_magnetic_pair_sees_a_drone_survey_from_the_top_down():
    pytest.importorskip("simpeg")
    from shapely.geometry import box
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.depth_of_investigation import estimate_scalar_doi
    from mining_pipeline.core.magnetics.numerical_inversion import _mesh
    from mining_pipeline.core.magnetics.response_validation import off_node_planes
    from mining_pipeline.core.magnetics.solvers import _survey

    # Lines 50 m apart flown at 30 m over flat ground; a background half-space with one shallow
    # and one deep body.
    east, north = np.meshgrid(np.arange(12.5, 600.0, 25.0), np.arange(0.0, 600.1, 50.0))
    east, north = east.ravel(), north.ravel()
    locations = np.column_stack((east, north, np.full(east.size, 30.0)))
    topography = np.column_stack((east, north, np.zeros(east.size)))
    mesh, active = _mesh(locations, topography, 25.0, 200.0)
    locations = off_node_planes(locations, mesh, 25.0)
    centres = mesh.cell_centers[active]
    depth = -centres[:, 2]
    true = np.full(int(active.sum()), 1e-3)
    shallow = (
        (np.hypot(centres[:, 0] - 200, centres[:, 1] - 300) < 75) & (depth > 20) & (depth < 80)
    )
    true[shallow] = 0.03
    true[
        (np.hypot(centres[:, 0] - 420, centres[:, 1] - 300) < 100) & (depth > 120) & (depth < 200)
    ] = 0.03
    prepared = {
        "locations": locations,
        "topography": topography,
        "observed": np.zeros(len(locations)),
        "uncertainty": np.full(len(locations), 2.0),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, _ = _survey(prepared)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=true.size),
        active_cells=active,
        engine="choclo",
    )
    observed = simulation.dpred(true) + np.random.default_rng(1).normal(0, 1.0, len(locations))
    prepared["observed"] = observed - np.median(observed)
    fields, record = estimate_scalar_doi(
        mesh,
        active,
        prepared,
        settings=CampaignSettings(target_epsg=32649, depth_of_investigation=True),
        lower=0.0,
        upper=1.0,
        footprint=box(0, 0, 600, 600),
        core_depth_m=200.0,
    )
    assert record["status"] == "ESTIMATED" and record["bottom_ratio"] > 0.5
    index = fields["doi_index"]
    under = (
        (centres[:, 0] >= 0)
        & (centres[:, 0] <= 600)
        & (centres[:, 1] >= 0)
        & (centres[:, 1] <= 600)
    )
    volumes = mesh.cell_volumes[active]
    padding = ~under | (depth > 400)
    _assert_a_depth_of_investigation(
        _profile(depth, volumes, index, under, 0.2),
        float(np.average(index[padding] <= 0.2, weights=volumes[padding])),
        top_constrained=0.5,
    )
    assert float(np.mean(index[shallow] <= 0.2)) >= 0.8


def _pole_pole_line():
    """Pole-pole readings, electrodes every 50 m, over a half-space with a shallow and a deep
    chargeable, conductive body."""

    import pandas as pd
    from discretize import TreeMesh
    from discretize.utils import active_from_xyz, refine_tree_xyz
    from simpeg import maps
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    ground = 800.0
    xe = np.arange(0.0, 700.1, 50.0)
    topo_x = np.arange(-2000.0, 2700.1, 25.0)
    topo = np.c_[topo_x, np.full(topo_x.size, ground)]
    sources, pairs = [], []
    for i, xa in enumerate(xe):
        receivers = [j for j in range(len(xe)) if xa < xe[j] <= xa + 300.0]
        if receivers:
            locations = np.c_[xe[receivers], np.full(len(receivers), ground)]
            sources.append(
                dc.sources.Pole([dc.receivers.Pole(locations, data_type="volt")], np.r_[xa, ground])
            )
            pairs.extend((i, j) for j in receivers)
    survey = dc.Survey(sources)
    mesh = TreeMesh(
        [[(12.5, 512)], [(12.5, 256)]], origin=[-2900.0, ground - 3000.0], diagonal_balance=True
    )
    mesh = refine_tree_xyz(mesh, topo, octree_levels=[2, 4], method="surface", finalize=False)
    mesh = refine_tree_xyz(
        mesh,
        np.c_[xe, np.full(xe.size, ground)],
        octree_levels=[6, 4],
        method="radial",
        finalize=False,
    )
    mesh.finalize()
    active = active_from_xyz(mesh, topo)
    survey.drape_electrodes_on_topography(
        mesh, active, topo_cell_cutoff="top", shift_horizontal=False
    )
    centres = mesh.cell_centers
    depth = ground - centres[:, 1]
    sigma, eta = np.full(mesh.nC, 1 / 300.0), np.full(mesh.nC, 0.005)
    bodies = ((centres[:, 0] > 200) & (centres[:, 0] < 300) & (depth > 10) & (depth < 50)) | (
        (centres[:, 0] > 450) & (centres[:, 0] < 600) & (depth > 100) & (depth < 170)
    )
    sigma[bodies], eta[bodies] = 1 / 60.0, 0.05
    sigma[~active], eta[~active] = 1e-8, 0.0
    volts = dc.Simulation2DNodal(mesh, survey=survey, sigmaMap=maps.IdentityMap(mesh)).dpred(sigma)
    ip_survey = ip.Survey(
        [
            ip.sources.Pole(
                [
                    ip.receivers.Pole(rx.locations, data_type="apparent_chargeability")
                    for rx in source.receiver_list
                ],
                source.location,
            )
            for source in survey.source_list
        ]
    )
    chargeability = ip.Simulation2DNodal(
        mesh, survey=ip_survey, sigma=sigma, etaMap=maps.IdentityMap(mesh)
    ).dpred(eta)
    rng = np.random.default_rng(4)
    # Noise as large as the uncertainties the inversion assigns, so the target misfit is the
    # misfit the data support.
    volts = volts * (1 + 0.05 * rng.standard_normal(volts.size))
    chargeability = chargeability + (0.03 * np.abs(chargeability) + 0.0002) * rng.standard_normal(
        chargeability.size
    )
    readings = pd.DataFrame(
        [
            {
                "reading": number,
                "x_a": xe[i],
                "x_b": 1e9,
                "x_m": xe[j],
                "x_n": 1e9,
                "remote_b": True,
                "remote_n": True,
                "z_a": ground,
                "z_b": ground,
                "z_m": ground,
                "z_n": ground,
                "r_ohm": float(v),
                "m_mv_v": float(m * 1000),
                "q": 0.0,
                "vp_mv": float(v * 1000),
                "iab_ma": 1000.0,
            }
            for number, ((i, j), v, m) in enumerate(
                zip(pairs, volts, chargeability, strict=True), start=1
            )
        ]
    )
    return readings, topo, ground


def test_the_dc_and_ip_pairs_see_a_pole_pole_line_from_the_top_down(monkeypatch):
    pytest.importorskip("simpeg")
    from mining_pipeline.core.ip import inversion_2d
    from mining_pipeline.core.ip.contracts import InversionSettings

    captured = {}
    original = inversion_2d.solve_models

    def solve_models(mesh, active, *args, **kwargs):
        fitted = original(mesh, active, *args, **kwargs)
        captured.update(mesh=mesh, active=active, fitted=fitted)
        return fitted

    monkeypatch.setattr(inversion_2d, "solve_models", solve_models)
    readings, topo, ground = _pole_pole_line()
    result = inversion_2d.invert_line(
        readings,
        topo,
        line_id="SYN",
        settings=InversionSettings(padding_m=600.0, max_iterations=20, linear_solver="scipy"),
    )
    record = result.metadata["depth_of_investigation"]
    assert record["basis"] == {"dc": "reference_pair", "ip": "reference_pair"}
    # Both fits of each pair sit at the target misfit, not below it.
    for quantity in ("dc", "ip"):
        for fit in record[quantity]["runs"].values():
            assert abs(fit["objective_normalised_rms"] - 1.0) <= 0.15
    mesh, active, fitted = captured["mesh"], captured["active"], captured["fitted"]
    centres = mesh.cell_centers[active]
    depth = ground - centres[:, 1]
    volumes = mesh.cell_volumes[active]
    under = (centres[:, 0] >= 0) & (centres[:, 0] <= 700)
    padding = ~under | (depth > 500)
    for index in (fitted.dc_doi, fitted.ip_doi):
        _assert_a_depth_of_investigation(
            _profile(depth, volumes, index, under, 0.4),
            float(np.average(index[padding] <= 0.4, weights=volumes[padding])),
            top_constrained=0.2,
        )
