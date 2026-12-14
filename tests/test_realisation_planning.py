import math

import numpy as np
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling.collar_sites import Sites
from mining_pipeline.core.drilling.contracts import Rig, TrajectorySearch
from mining_pipeline.core.drilling.information import LoggingChannel, expected_information_gain
from mining_pipeline.core.drilling.planning import (
    REGION_GEOMETRY_COLUMNS,
    admit_regions,
    deviation_intervals,
    rank_designs,
    scoring_mask,
    search_region,
    select_programme,
)
from mining_pipeline.core.drilling.trajectories import directions
from mining_pipeline.core.interpretation.target_model import (
    SourceModel,
    build_realisations,
    target_regions,
)
from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    VoxelGrid,
    belief_from_values,
)

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(40, 40, 20))
GROUND = 500.0


def _terrain(x, y):
    return np.full(np.shape(x), GROUND, dtype=float)


def _block(x0, x1, y0, y1, z0, z1):
    east, north, up = np.meshgrid(*GRID.centres(), indexing="ij")
    return (east >= x0) & (east < x1) & (north >= y0) & (north < y1) & (up >= z0) & (up < z1)


def _model(count=64):
    e, n, z = GRID.centres()
    below = np.broadcast_to(z[None, None, :] < GROUND, GRID.shape)
    intrusions = [_block(400, 600, 400, 600, 150, 350), _block(550, 750, 400, 600, 150, 350)]
    classes = np.stack([np.where(body, 1, 0).ravel() for body in intrusions]).astype(np.int8)
    geology = SourceModel(
        "geology",
        [
            BeliefLayer(
                f"host-{i}",
                "geology",
                "volume",
                np.where(body & below, 0.6, 0.0),
                np.where(below & ~body, 0.1, 0.0),
            )
            for i, body in enumerate(intrusions)
        ],
        np.array([0.5, 0.5]),
        ["A", "B"],
        option_groups=["A", "B"],
    )
    charge = np.where(_block(450, 650, 400, 600, 200, 350), 40.0, 5.0)
    ip = SourceModel(
        "ip",
        [
            belief_from_values(
                f"ip-{m}", "ip", charge * f, below, threshold=20.0, width=5.0, reliability=0.7
            )
            for m, f in enumerate((0.9, 1.0, 1.1))
        ],
        np.ones(3),
        ["m1", "m2", "m3"],
    )
    return build_realisations(
        GRID,
        below_ground=below,
        geology=geology,
        classes=classes,
        class_names=("sediment", "intrusive"),
        sources=[ip],
        count=count,
        belief_threshold=0.5,
        rng=np.random.default_rng(0),
    )


def _search(**overrides):
    from dataclasses import replace

    base = TrajectorySearch(
        collar_spacing_m=50.0,
        azimuth_step_deg=30.0,
        inclinations_deg=(60, 70, 80, 90),
        screen_paths=40,
        information_samples=128,
        initial_holes=2,
        reserve_holes=1,
        deviation_draws=16,
    )
    return replace(base, **overrides)


RIGS = [Rig("C1300", {"HQ": 800}, 1200)]


def test_realisations_keep_the_stratified_option_shares_and_find_the_coincidence():
    model = _model()
    shares = np.bincount(model.draws["geology"], minlength=2) / model.count
    assert shares == pytest.approx([0.5, 0.5])
    regions, table = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    assert len(regions) >= 1
    first = table.iloc[0]
    assert first["evidence_ip"] == "supports"
    assert 200 <= first["centroid_elevation_m"] <= 350
    assert first["persistence_mean"] > 0.5


def test_a_cell_counts_only_where_its_persistence_is_decided_above_the_bar():
    from dataclasses import replace

    from mining_pipeline.core.interpretation.target_model import (
        PersistenceRule,
        persistence_rule,
        undecided_regions,
    )

    rule = persistence_rule()
    # The standard holds the Monte Carlo error at the bar to 0.01: 2,100 realisations at 0.3.
    assert rule.realisations(0.3) == 2100 and rule.realisations(0.5) == 2500
    assert PersistenceRule.standard_error(0.3, 2100) == pytest.approx(0.01, abs=1e-4)
    lower, upper = rule.bounds(np.array([0.0, 0.32, 0.36, 1.0]), 512)
    assert lower[0] == 0.0 and upper[3] == pytest.approx(1.0)
    # At 512 realisations 0.32 could lie on either side of 0.3; 0.36 lies above it.
    assert lower[1] < 0.3 < upper[1] and lower[2] >= 0.3
    model = _model()
    persistence = np.zeros(GRID.count)
    near = _block(400, 500, 400, 500, 200, 300).ravel()  # 4 x 4 x 4 cells at 0.32
    clear = _block(700, 800, 700, 800, 200, 300).ravel()  # 64 cells at 0.6
    persistence[near], persistence[clear] = 0.32, 0.6
    tested = replace(model, persistence=persistence, target=np.zeros((512, GRID.count), bool))
    without, _ = target_regions(tested, persistence_threshold=0.3, minimum_cells=8)
    regions, table = target_regions(tested, persistence_threshold=0.3, minimum_cells=8, rule=rule)
    # Without the rule both groups are target volumes; with it only the decided one is, and the
    # other is reported as undecided rather than dropped.
    assert len(without) == 2 and len(regions) == 1
    assert set(regions[0]["cells"]) == set(np.flatnonzero(clear))
    assert table.persistence_lower_min.iloc[0] >= 0.3
    undecided = undecided_regions(tested, persistence_threshold=0.3, minimum_cells=8, rule=rule)
    assert list(undecided.region_id) == ["UV01"] and undecided.cells.iloc[0] == 64
    assert undecided.decided_cells.iloc[0] == 0 and set(undecided.status) == {"undecided"}


def test_no_persistent_ground_gives_no_region_but_headed_tables():
    # Evidence that never makes a persistent target is a result, not a failure: the designs
    # stage must still read the empty tables by their columns.
    model = _model()
    regions, table = target_regions(model, persistence_threshold=1.01, minimum_cells=4)
    assert regions == []
    assert table.empty and {"region_id", "persistence_mean", "evidence_ip"} <= set(table)
    depth = np.full(GRID.count, 100.0)
    searched, coverage = admit_regions(regions, model, depth, minimum_depth_m=30.0, minimum_cells=8)
    assert searched == []
    assert coverage.region_id[coverage.status == "trench_target"].tolist() == []


def test_search_scores_complete_designs_and_the_programme_respects_separation():
    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    search = _search()
    designs, outcomes = search_region(
        model,
        regions[0],
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=1,
    )
    assert len(designs)
    assert set(designs.design_id) == set(outcomes)
    best = designs.sort_values("expected_true_width_m").iloc[-1]
    assert best["hit_fraction"] > 0.5
    assert best["entry_m_p10"] <= best["entry_m_p50"] <= best["entry_m_p90"]
    assert (designs["information_gain_nats"] >= 0).all()
    ranked = rank_designs(designs, search)
    assert ranked["pareto_optimal"].any()
    programme = select_programme(ranked, outcomes, model, search, seed=2)
    assert 1 <= len(programme) <= 3
    assert programme["drill_hole_id"].is_unique
    assert (programme["stage"].iloc[: min(2, len(programme))] == "INITIAL").all()
    assert programme["cumulative_information_nats"].is_monotonic_increasing


def test_a_search_given_ends_stops_each_hole_at_the_farthest_and_keeps_the_extension():
    """Altan Jim's deposit-body holes ran to the sphere around their ground and 30 m beyond,
    70 % of their metres past the bodies' exits (review of 9 December 2026). With ends a hole
    stops at the farthest of them, the length to the sphere kept as its extension."""

    from mining_pipeline.core.drilling.planning import HoleEnd

    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    search = _search()
    cells = regions[0]["cells"]
    own = np.zeros(GRID.count, bool)
    own[cells] = True
    depth = GROUND - model.centres()[:, 2]
    shallow = (depth < 60.0) & np.asarray(model.below_ground, bool).reshape(-1)

    def searched(ends):
        return search_region(
            model,
            dict(regions[0]),
            eligible=model.below_ground,
            terrain=_terrain,
            boundary=box(0, 0, 1000, 1000),
            rigs=RIGS,
            search=search,
            seed=1,
            ends=ends,
        )[0]

    sphere = searched(())
    assert "extension_depth_m" not in sphere
    stopped = searched((HoleEnd(own, search.tail_m), HoleEnd(shallow, 0.0)))
    assert len(stopped)
    assert (stopped.planned_depth_m <= stopped.extension_depth_m).all()
    assert stopped.planned_depth_m.mean() < sphere.planned_depth_m.mean()
    # Each hole stops 30 m past the last sample in the region's cells, rounded up to 10 m and
    # no shorter than the minimum: the region lies below the shallow ground, so it decides.
    for row in stopped.to_dict("records"):
        vector = directions(row["azimuth_deg"], -row["dip_deg"])
        steps = np.arange(search.step_m / 2, row["extension_depth_m"], search.step_m)
        collar = np.array([row["easting"], row["northing"], row["rl_m"]])
        index = model.cell_index(collar[None, :] + steps[:, None] * vector[None, :])
        inside = steps[(index >= 0) & own[np.maximum(index, 0)]]
        exit_ = inside.max() + search.step_m / 2
        expected = max(math.ceil((exit_ + search.tail_m) / 10.0 - 1e-9) * 10.0, 60.0)
        assert row["planned_depth_m"] == pytest.approx(min(expected, row["extension_depth_m"]))
    # Seen to the full length, the ground the models see decides instead, as far as the sphere.
    seen = searched((HoleEnd(own, search.tail_m), HoleEnd(model.below_ground.reshape(-1), 0.0)))
    assert (seen.planned_depth_m == seen.extension_depth_m).all()


def test_every_information_gain_of_a_search_is_estimated_on_one_stream():
    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    # Logs misread nearly half the time, so that the gains are not all the whole bit the two
    # geological models are worth and their estimates carry a visible error.
    search = _search(logging_error=0.45)

    def searched(seed):
        return search_region(
            model,
            dict(regions[0]),
            eligible=model.below_ground,
            terrain=_terrain,
            boundary=box(0, 0, 1000, 1000),
            rigs=RIGS,
            search=search,
            seed=seed,
        )

    designs, outcomes = searched(1)
    # Each gain is written with the error and the size of its estimate.
    assert (designs.information_samples == search.information_samples).all()
    errors = designs.information_gain_se_nats
    assert (errors >= 0).all() and 0.01 < errors.max() < 0.1
    # Designs that predict the same log are the same experiment: on one stream they get the
    # same gain, where each drawing its own stream would rank them by their draws.
    logs = designs.design_id.map(lambda key: outcomes[key].tobytes())
    twins = designs.groupby(logs).information_gain_nats.agg(["size", "nunique", "first"])
    assert (twins["size"] > 1).any() and (twins["nunique"] == 1).all()
    assert (twins["first"][twins["size"] > 1] < np.log(2.0) - 1e-5).any()
    # The stream is fixed by the seed, not by how many designs were scored before.
    again, _ = searched(1)
    assert again.information_gain_nats.equals(designs.information_gain_nats)
    other, _ = searched(2)
    assert not other.information_gain_nats.equals(designs.information_gain_nats)
    # On the search's seed the programme's first hole has, as its joint gain, its own gain.
    programme = select_programme(rank_designs(designs, search), outcomes, model, search, seed=1)
    first = programme.iloc[0]
    assert first.cumulative_information_nats == first.information_gain_nats
    assert first.marginal_information_nats == first.information_gain_nats
    assert first.marginal_information_se_nats == first.information_gain_se_nats


def test_the_programme_compares_its_candidates_on_one_stream():
    from types import SimpleNamespace

    import pandas as pd

    # Two interpretations that differ in the upper half of a hole's eight bins, scattered. A
    # and B predict the same log 500 m apart; C tells the interpretations apart only a little.
    rng = np.random.default_rng(11)
    groups = np.arange(200) % 2
    strong = np.where(np.arange(8)[None, :] < 4, groups[:, None], 0)
    strong = np.where(rng.random(strong.shape) < 0.25, 1 - strong, strong)
    weak = np.where(rng.random(200) < 0.4, 1 - groups, groups)[:, None]
    outcomes = {"A": strong, "B": strong.copy(), "C": weak}
    model = SimpleNamespace(
        weights=np.full(200, 1 / 200), groups=groups, class_names=("rock",), count=200
    )
    table = pd.DataFrame(
        {
            "design_id": list(outcomes),
            "easting": [0.0, 500.0, 1000.0],
            "northing": 0.0,
            "rl_m": 500.0,
            "azimuth_deg": 0.0,
            "dip_deg": -90.0,
            "planned_depth_m": 80.0,
            "expected_true_width_m": 20.0,
        }
    )
    # The target read wrong one time in ten either way (logged mineralised in 90 % of target
    # bins and 10 % of others), so that the strong log is worth about a third of a nat.
    search = _search(
        information_samples=4096,
        initial_holes=3,
        reserve_holes=0,
        mineralised_base_rate=0.1,
        target_reliability=8 / 9,
    )

    def chosen(order, seed=4):
        return select_programme(table.loc[order], outcomes, model, search, seed=seed)

    programme = chosen([0, 1, 2])
    # The twins tie exactly, so whichever is listed first is taken, with the same gain.
    assert programme.design_id.tolist() == ["A", "B", "C"]
    swapped = chosen([1, 0, 2])
    assert swapped.design_id.tolist() == ["B", "A", "C"]
    for column in ("cumulative_information_nats", "marginal_information_nats", "marginal_utility"):
        assert swapped[column].tolist() == programme[column].tolist()
    gain = programme.cumulative_information_nats.to_numpy()
    error = programme.cumulative_information_se_nats.to_numpy()
    added = programme.marginal_information_nats.to_numpy()
    added_error = programme.marginal_information_se_nats.to_numpy()
    assert 0.3 < gain[0] < 0.6 and (added[1:] > 0).all()
    assert np.allclose(added, np.diff(gain, prepend=0.0))
    assert added_error[0] == error[0]
    # What a hole adds is the difference of two joint gains estimated from the same draws: its
    # error is that of the paired samples, well below the two gains' errors combined, and it
    # is how far the added gain moves from seed to seed.
    combined = np.hypot(error[1:], error[:-1])
    assert (added_error[1:] > 0).all() and (added_error[1:] < 0.75 * combined).all()
    last = [chosen([0, 1, 2], seed).marginal_information_nats.iloc[2] for seed in range(20)]
    assert np.std(last) == pytest.approx(added_error[2], rel=0.5)
    assert np.std(last) < 0.5 * combined[1]


def test_existing_holes_block_designs_that_pass_too_close():
    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    centroid = regions[0]["centroid"]
    existing = np.column_stack(
        (
            np.full(200, centroid[0]),
            np.full(200, centroid[1]),
            np.linspace(GROUND, centroid[2] - 200, 200),
        )
    )
    search = _search(minimum_separation_m=60.0)
    designs, _ = search_region(
        model,
        regions[0],
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        existing=[existing],
        seed=3,
    )
    assert len(designs)
    vertical_through_centre = designs[
        (designs.dip_deg == -90)
        & (np.hypot(designs.easting - centroid[0], designs.northing - centroid[1]) < 60)
    ]
    assert vertical_through_centre.empty


def test_deviation_widens_the_interval_band_but_keeps_the_target():
    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    search = _search()
    designs, _ = search_region(
        model,
        regions[0],
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=4,
    )
    best = designs.sort_values("expected_true_width_m").iloc[-1].to_dict()
    out = deviation_intervals(model, best, regions[0], search, rng=np.random.default_rng(5))
    assert out["deviated_hit_fraction"] > 0.3
    assert out["toe_lateral_spread_p90_m"] > 0
    assert np.isfinite(out["deviated_entry_m_p50"])


def _surface_block(minimum_depth_m):
    """A target from the surface down to 100 m, admitted for drilling below ``minimum_depth_m``.

    Returns the model, the admitted region, the ground a design may count target in (the cells
    centred at or below the minimum depth) and each cell's depth below ground.
    """

    up = np.meshgrid(*GRID.centres(), indexing="ij")[2]
    below = (up < GROUND).ravel()
    block = _block(400, 500, 400, 500, GROUND - 100, GROUND).ravel()
    empty = np.zeros(GRID.count)
    geology = SourceModel(
        "geology", [BeliefLayer("g", "geology", "volume", empty, empty)], np.ones(1), ["g"]
    )
    evidence = BeliefLayer(
        "block", "ip", "volume", np.where(block, 0.9, 0.0), np.where(below & ~block, 0.9, 0.0)
    )
    model = build_realisations(
        GRID,
        below_ground=below,
        geology=geology,
        classes=np.zeros((1, GRID.count), np.int8),
        class_names=("rock",),
        sources=[SourceModel("ip", [evidence], np.ones(1), ["block"])],
        count=16,
        belief_threshold=0.5,
        rng=np.random.default_rng(0),
    )
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    depth = GROUND - up.ravel()
    searched, _ = admit_regions(
        regions, model, depth, minimum_depth_m=minimum_depth_m, minimum_cells=4
    )
    return model, searched[0], depth >= minimum_depth_m, depth


def test_a_region_grows_beside_and_below_itself_but_never_above_the_minimum_depth():
    # The region keeps the block's cells centred 62.5 and 87.5 m deep. Grown by one cell in
    # every direction it would take back the layer centred 37.5 m deep, above the 40 m minimum,
    # which admit_regions set aside for trenching.
    model, region, eligible, depth = _surface_block(minimum_depth_m=40.0)
    search = _search()
    mask = scoring_mask(model, region["cells"], eligible, search)
    assert depth[mask].min() == pytest.approx(62.5)
    ri, rj, rk = np.unravel_index(region["cells"], GRID.shape)
    mi, mj, mk = np.unravel_index(np.flatnonzero(mask), GRID.shape)
    assert (mi.min(), mi.max(), mj.min(), mj.max()) == (
        ri.min() - 1,
        ri.max() + 1,
        rj.min() - 1,
        rj.max() + 1,
    )
    assert (mk.min(), mk.max()) == (rk.min() - 1, rk.max())
    designs, _ = search_region(
        model,
        region,
        eligible=eligible,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=1,
    )
    assert len(designs)
    assert np.array_equal(region["scoring_mask"], mask)
    # No design counts target above the region's top, 50 m below ground.
    assert designs.entry_m_p10.notna().all()
    assert (designs.entry_m_p10 >= 50.0 - search.step_m / 2).all()


def test_a_hole_drilled_without_deviation_forecasts_what_its_planned_path_does():
    # With no deviation and no set-out error every deviated path is the planned path, so the
    # deviated forecast, scored on the mask the planned one was, must agree with it.
    model, region, eligible, _ = _surface_block(minimum_depth_m=20.0)
    search = _search(sd_azimuth_deg_per_100m=0.0, sd_dip_deg_per_100m=0.0, setout_sd_m=0.0)
    designs, _ = search_region(
        model,
        region,
        eligible=eligible,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=1,
    )
    assert len(designs)
    assert (designs.planar_fraction == 0).all()
    for row in designs.to_dict("records"):
        out = deviation_intervals(model, row, region, search, rng=np.random.default_rng(2))
        assert out["deviated_hit_fraction"] == pytest.approx(row["hit_fraction"])
        for name in ("target_m", "entry_m", "exit_m"):
            for q in (10, 50, 90):
                assert out[f"deviated_{name}_p{q}"] == pytest.approx(
                    row[f"{name}_p{q}"], nan_ok=True
                ), (row["design_id"], name, q)
        # A target with no plane has its drilled metres as its true width.
        for q in (10, 50, 90):
            assert out[f"deviated_true_width_m_p{q}"] == pytest.approx(row[f"target_m_p{q}"])


def test_every_region_is_searched_or_excluded_with_its_reason():
    from types import SimpleNamespace

    persistence = np.zeros(100)
    persistence[0:20] = 0.5  # the largest region, weakly persistent
    persistence[20:30] = 1.0  # smaller but always a target
    persistence[30:50] = 0.9  # large and strong, but within 30 m of surface
    depth = np.full(100, 100.0)
    depth[30:50] = 10.0
    model = SimpleNamespace(persistence=persistence)
    regions = [
        {"region_id": "TV01", "cells": np.arange(0, 20)},
        {"region_id": "TV02", "cells": np.arange(30, 50)},
        {"region_id": "TV03", "cells": np.arange(20, 30)},
    ]
    searched, table = admit_regions(regions, model, depth, minimum_depth_m=30.0, minimum_cells=8)
    # Ranked by expected persistent volume (10.0 against 10.0 ties broken by id), not by size.
    assert [r["region_id"] for r in searched] == ["TV01", "TV03"]
    rows = table.set_index("region_id")
    assert rows.loc["TV02", "status"] == "trench_target"
    assert "30 m" in rows.loc["TV02", "reason"]
    assert set(rows.status) == {"searched", "trench_target"}

    persistence[20:30] = 1.0
    persistence[0:20] = 0.2
    searched, table = admit_regions(
        regions, model, depth, minimum_depth_m=30.0, minimum_cells=8, budget=1
    )
    assert [r["region_id"] for r in searched] == ["TV03"]
    rows = table.set_index("region_id")
    assert rows.loc["TV01", "status"] == "beyond_budget"
    assert "budget is 1" in rows.loc["TV01", "reason"]


def _slab_model(thickness_m=50.0, dip_deg=45.0):
    """A target slab dipping east through (500, 500, 300) in every realisation."""

    east, north, up = np.meshgrid(*GRID.centres(), indexing="ij")
    below = (up < GROUND).ravel()
    normal = np.array([np.sin(np.radians(dip_deg)), 0.0, np.cos(np.radians(dip_deg))])
    across = (np.stack([east - 500, north - 500, up - 300], -1) @ normal).ravel()
    slab = (
        (np.abs(across) <= thickness_m / 2)
        & (np.abs(north.ravel() - 500) <= 150)
        & (np.abs(east.ravel() - 500) <= 200)
        & below
    )
    empty = np.zeros(GRID.count)
    geology = SourceModel(
        "geology", [BeliefLayer("g", "geology", "volume", empty, empty)], np.ones(1), ["g"]
    )
    evidence = BeliefLayer(
        "slab", "ip", "volume", np.where(slab, 0.9, 0.0), np.where(below & ~slab, 0.9, 0.0)
    )
    ip = SourceModel("ip", [evidence], np.ones(1), ["slab"])
    return build_realisations(
        GRID,
        below_ground=below,
        geology=geology,
        classes=np.zeros((1, GRID.count), np.int8),
        class_names=("rock",),
        sources=[ip],
        count=16,
        belief_threshold=0.5,
        rng=np.random.default_rng(0),
    )


def _search_slab(model, region, **overrides):
    search = _search(screen_paths=200, **overrides)
    designs, outcomes = search_region(
        model,
        dict(region),
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=1,
    )
    return search, rank_designs(designs, search), outcomes


def test_a_tabular_region_has_its_plane_and_a_declared_plane_overrides_it():
    from mining_pipeline.core.drilling.planning import region_geometry

    model = _slab_model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    geometry = region_geometry(model, "TV01", regions[0]["cells"])
    strike, dip, dip_azimuth = geometry.attitude()
    assert geometry.shape == "tabular"
    assert dip == pytest.approx(45.0, abs=3.0)
    assert dip_azimuth == pytest.approx(90.0, abs=3.0)
    assert strike == pytest.approx(0.0, abs=3.0)
    # Every realisation holds the same slab, so the planes agree exactly.
    assert geometry.plane_spread_deg_p90 == pytest.approx(0.0, abs=1e-6)
    declared = region_geometry(
        model,
        "TV01",
        regions[0]["cells"],
        declared={"dip_azimuth_deg": 270.0, "dip_deg": 80.0, "basis": "mapped fault"},
    )
    assert declared.declared and declared.basis == "mapped fault"
    assert declared.attitude()[1:] == pytest.approx((80.0, 270.0))
    # A run with no region writes these columns, so they must be what a record carries.
    assert tuple(declared.as_record()) == REGION_GEOMETRY_COLUMNS

    equant = _model()
    blocks, _ = target_regions(equant, persistence_threshold=0.5, minimum_cells=4)
    assert region_geometry(equant, "TV01", blocks[0]["cells"]).shape == "volume"


def test_a_dipping_tabular_target_is_crossed_near_perpendicular_and_reports_true_thickness():
    # The slab dips 30 degrees, so the hole that crosses it at a right angle plunges 60 degrees,
    # the flattest the drillers accept (processing standard, designs.search).
    model = _slab_model(dip_deg=30.0)
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    _, plain, _ = _search_slab(model, regions[0])
    # From 60 degrees down the designs that cross the slab obliquely also drill its longest
    # intervals, so the sweep weighs the crossing penalty strongly enough to be seen at work.
    search, crossing, outcomes = _search_slab(model, regions[0], crossing_weights=(2.0, 4.0, 8.0))
    # Length times the sine of the crossing angle is the same thickness whatever the angle, so
    # without a crossing weight the best designs run more obliquely through the plane than with it.
    best = crossing.iloc[0]
    assert plain.crossing_angle_deg.iloc[0] < best["crossing_angle_deg"]
    assert best["crossing_angle_deg"] > 75.0
    assert best["crossing_penalty"] < 0.05
    assert best["true_thickness_factor"] == pytest.approx(
        np.sin(np.radians(best["crossing_angle_deg"]))
    )
    # T_true = L sin(theta): every design crossing the 50 m slab completely reports about 50 m,
    # within the one-cell staircase of the voxelised slab, at whatever angle it crosses.
    full = crossing[crossing.crossing_angle_deg >= 45.0]
    assert len(full) > 5
    assert np.allclose(full.true_thickness_m_p50, full.target_m_p50 * full.true_thickness_factor)
    assert (abs(full.true_thickness_m_p50 - 50.0) <= GRID.cell).all()
    programme = select_programme(crossing, outcomes, model, search, seed=2)
    assert (programme.crossing_angle_deg > plain.crossing_angle_deg.iloc[0]).all()


def test_the_deviated_hit_is_judged_on_true_width_as_the_planned_one_is():
    # Every realisation holds the same 50 m slab, a plane. Asking for 60 m of target, a hole
    # crossing it obliquely drills more than 60 m of it but crosses less than 60 m of true
    # width, so neither the planned forecast nor, with no deviation, the deviated one counts it.
    model = _slab_model()
    region = target_regions(model, persistence_threshold=0.5, minimum_cells=4)[0][0]
    search = _search(
        screen_paths=200,
        minimum_target_m=60.0,
        sd_azimuth_deg_per_100m=0.0,
        sd_dip_deg_per_100m=0.0,
        setout_sd_m=0.0,
    )
    designs, _ = search_region(
        model,
        region,
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=1,
    )
    assert (designs.planar_fraction == 1.0).all()
    assert ((designs.target_m_p50 >= 60.0) & (designs.hit_fraction == 0.0)).any()
    for row in designs.to_dict("records"):
        out = deviation_intervals(model, row, region, search, rng=np.random.default_rng(2))
        assert out["deviated_hit_fraction"] == pytest.approx(row["hit_fraction"])
        for q in (10, 50, 90):
            assert out[f"deviated_target_m_p{q}"] == pytest.approx(row[f"target_m_p{q}"])
            assert out[f"deviated_true_width_m_p{q}"] == pytest.approx(
                row[f"true_thickness_m_p{q}"]
            )


def test_an_equant_target_carries_no_crossing_penalty_and_ranks_as_before():
    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    search = _search()
    designs, outcomes = search_region(
        model,
        regions[0],
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=1,
    )
    assert (designs.target_shape == "volume").all()
    assert (designs.crossing_penalty == 0.0).all()
    assert designs.crossing_angle_deg.isna().all()
    crossing = _search(crossing_weights=(0.5, 1.0, 2.0))
    plain_rank = rank_designs(designs, search)
    crossing_rank = rank_designs(designs, crossing)
    columns = ["design_id", "pareto_optimal", "top_k_share", "utility_median"]
    assert plain_rank[columns].equals(crossing_rank[columns])
    plain = select_programme(plain_rank, outcomes, model, search, seed=2)
    weighed = select_programme(crossing_rank, outcomes, model, crossing, seed=2)
    assert plain.design_id.tolist() == weighed.design_id.tolist()


def test_the_crossing_trade_off_is_swept_with_the_others():
    import pandas as pd

    table = pd.DataFrame(
        {
            "design_id": ["oblique", "across"],
            "expected_true_width_m": [60.0, 50.0],
            "information_gain_nats": [0.1, 0.1],
            "planned_depth_m": [300.0, 300.0],
            "crossing_penalty": [0.5, 0.0],
        }
    )
    search = _search(
        information_weights=(0.0,), length_weights=(1.0,), crossing_weights=(0.0, 1.0), top_k=1
    )
    ranked = rank_designs(table, search).set_index("design_id")
    # Each wins under one crossing weight: neither dominates, and each tops half the sweep.
    assert ranked.pareto_optimal.all()
    assert ranked.top_k_share.tolist() == [0.5, 0.5]
    without = rank_designs(
        table, _search(information_weights=(0.0,), length_weights=(1.0,), top_k=1)
    )
    assert without.design_id.iloc[0] == "oblique"
    assert without.set_index("design_id").top_k_share.to_dict() == {"oblique": 1.0, "across": 0.0}


def test_the_designs_read_their_logs_as_the_hold_out_measured_the_target(tmp_path):
    import json
    from types import SimpleNamespace
    from typing import Any

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.engine.workflows.drill_targeting import Context, design_programme

    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    rigs = {"rigs": [{"name": "C1300", "capacities_m": {"HQ": 800}, "wireline_rope_m": 1200}]}
    (tmp_path / "rigs.json").write_text(json.dumps(rigs), encoding="utf-8")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(0, 0, 1000, 1000)], crs="EPSG:32649"
    ).to_file(tmp_path / "boundary.gpkg")
    # No drilled hole. Of the holes the design stage reads only their records, the paths a
    # design must keep its distance from.
    holes: Any = SimpleNamespace(records=[])
    spec = {
        "seed": 7,
        "epsg": 32649,
        "equipment": "rigs.json",
        "boundary": "boundary.gpkg",
        "geophysics": {},
        "targets": {"minimum_cells": 4},
        "designs": {
            "minimum_target_depth_m": 0.0,
            "designs_per_region": 20,
            "search": {
                "collar_spacing_m": 50.0,
                "azimuth_step_deg": 30.0,
                "inclinations_deg": [60, 70, 80, 90],
                "screen_paths": 30,
                # Classes misread nearly half the time, so that the two geological models are
                # not told apart outright and the target's reading counts.
                "logging_error": 0.45,
                "information_samples": 256,
                "initial_holes": 2,
                "reserve_holes": 0,
                "deviation_draws": 8,
            },
        },
    }
    # Withheld intervals where the realisations' target marks mineralisation well: 30 of the 40
    # it covers are mineralised and 8 of the 160 it does not.
    holdout = pd.DataFrame(
        {
            "hole_id": np.repeat(["H1", "H2"], 100),
            "mineralised": np.r_[np.ones(30), np.zeros(10), np.ones(8), np.zeros(152)] > 0,
            "target_fraction_without_hole": np.r_[np.ones(40), np.zeros(160)],
        }
    )

    def designed(name, table):
        ctx = Context(
            spec=json.loads(json.dumps(spec)),
            spec_dir=tmp_path,
            output=tmp_path / name,
            rng=np.random.default_rng(0),
            terrain=_terrain,
            extent=box(0, 0, 1000, 1000),
            ground=np.full(GRID.shape[:2], GROUND),
        )
        targets = {"model": model, "regions": [dict(region) for region in regions]}
        found = design_programme(ctx, holes, targets, holdout=table)
        written = json.loads((tmp_path / name / "06_designs" / "Designs_Summary.json").read_text())
        return found, written["information"]["logging_channel"], ctx.notes

    declared, declared_reading, notes = designed("declared", None)
    assert declared_reading["target_reading"] == "declared"
    assert declared_reading["on_target"] == pytest.approx(0.24)
    assert declared_reading["off_target"] == 0.05
    assert notes[0].startswith("Information gains read a bin inside a realisation's target")
    fitted, fitted_reading, notes = designed("fitted", holdout)
    assert fitted_reading["target_reading"] == "fitted"
    assert fitted_reading["intervals"] == 200 and fitted_reading["mineralised_intervals"] == 38
    # 30 of the 40 intervals the target covers and 8 of the 160 it does not, each side shrunk
    # towards the declared 0.24 and 0.05 by 20 intervals.
    assert fitted_reading["on_target"] == pytest.approx((30 + 4.8) / 60)
    assert fitted_reading["off_target"] == pytest.approx((8 + 1) / 180)
    assert fitted_reading["implied_reliability"] == pytest.approx(0.53 / 0.95)
    assert "estimated on 200 withheld drilled intervals (38 mineralised)" in notes[0]
    assert "The implied reliability is 0.558 against the declared 0.2." in notes[0]
    # Every gain of a run is that of its logs read through the channel it records, on the run's
    # one stream.
    for found, reading in ((declared, declared_reading), (fitted, fitted_reading)):
        channel = LoggingChannel(
            reading["class_error"],
            on_target=reading["on_target"],
            off_target=reading["off_target"],
        )
        for row in found["designs"].head(5).itertuples():
            again = expected_information_gain(
                found["outcomes"][row.design_id],
                model.weights,
                model.groups,
                classes=len(model.class_names) + 1,
                channel=channel,
                samples=256,
                seed=(7, 71),
            )
            assert again.nats == row.information_gain_nats
    # The reading changes what the same paths are worth as information, and nothing else.
    both = declared["designs"].merge(fitted["designs"], on="design_id", suffixes=("", "_fit"))
    assert len(both) and (both.information_gain_nats_fit != both.information_gain_nats).any()
    assert (both.expected_true_width_m_fit == both.expected_true_width_m).all()


def test_a_declared_hole_is_scored_as_the_same_searched_design_is(tmp_path):
    import pandas as pd

    from mining_pipeline.core.drilling.planning import declared_design
    from mining_pipeline.engine.workflows.drill_declared import DrillRegion, declared_designs
    from mining_pipeline.engine.workflows.drill_targeting import Context

    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    search = _search()
    designs, _ = search_region(
        model,
        regions[0],
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=1,
    )
    best = designs.sort_values("expected_true_width_m").iloc[-1]
    declared = {
        "hole_id": "PROPOSED-1",
        "easting": best.easting,
        "northing": best.northing,
        "azimuth_deg": best.azimuth_deg,
        "dip_deg": best.dip_deg,
        "length_m": best.planned_depth_m,
        "basis": "the best searched design, declared",
    }
    row, outcome = declared_design(
        model,
        regions[0],
        declared,
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=1,
    )
    # Everything the realisations predict is the same, and on the searched designs' seed so is
    # the information gain, though it is estimated by sampling.
    for column in ("expected_target_m", "expected_true_width_m", "hit_fraction", "entry_m_p50"):
        assert row[column] == pytest.approx(best[column])
    assert row["information_gain_nats"] == best["information_gain_nats"]
    assert row["information_gain_se_nats"] == best["information_gain_se_nats"]
    assert row["rig"] == "C1300" and row["below_terrain"] and row["inside_boundary"]
    assert outcome.shape[0] == model.count
    # A declared hole is scored whatever limit it fails, and says which.
    outside, _ = declared_design(
        model,
        regions[0],
        dict(declared, hole_id="PROPOSED-2", length_m=5000.0),
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=9,
    )
    assert outside["rig"] == "" and not outside["inside_boundary"]
    assert outside["hit_fraction"] == pytest.approx(best["hit_fraction"])
    # The workflow forecasts declared holes as programme holes, and records one whose region
    # the run did not make with that reason.
    ctx = Context(
        spec={"seed": 7},
        spec_dir=tmp_path,
        output=tmp_path,
        rng=np.random.default_rng(0),
        terrain=_terrain,
    )
    table, outcomes = declared_designs(
        ctx,
        [
            dict(declared, region_id=regions[0]["region_id"]),
            dict(declared, hole_id="ELSEWHERE", region_id="TV99"),
        ],
        {regions[0]["region_id"]: DrillRegion.target(regions[0], model.below_ground, search)},
        model,
        None,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        channel=search.declared_channel(),
        sites=Sites(terrain=_terrain),
        out=tmp_path,
    )
    assert table.status.tolist() == ["evaluated", "region not among this run's drill regions"]
    assert table.hit_fraction.iloc[0] == pytest.approx(best["hit_fraction"])
    assert table.deviated_hit_fraction.iloc[0] > 0.3
    assert list(outcomes) == ["PROPOSED-1"] and outcomes["PROPOSED-1"].shape[0] == model.count
    logs = pd.read_csv(tmp_path / "Declared_Predicted_Logs.csv")
    assert set(logs.drill_hole_id) == {"PROPOSED-1"}
    with pytest.raises(ValueError, match="negative down"):
        declared_designs(
            ctx,
            [dict(declared, region_id="TV01", dip_deg=60.0)],
            {},
            model,
            None,
            boundary=box(0, 0, 1000, 1000),
            rigs=RIGS,
            search=search,
            channel=search.declared_channel(),
            sites=Sites(terrain=_terrain),
            out=tmp_path,
        )
    with pytest.raises(ValueError, match="repeats"):
        declared_designs(
            ctx,
            [dict(declared, region_id="TV01"), dict(declared, region_id="TV01")],
            {},
            model,
            None,
            boundary=box(0, 0, 1000, 1000),
            rigs=RIGS,
            search=search,
            channel=search.declared_channel(),
            sites=Sites(terrain=_terrain),
            out=tmp_path,
        )


def _typed_model(*, typed: bool = True):
    """Two deposit types whose targets lie apart: a skarn's magnetite core under the middle of
    the grid, a vein's magnetite-destructive halo in its north-west corner. The magnetic
    source's reading follows the type wholly."""

    from mining_pipeline.core.interpretation.target_model import DepositTypes

    _, _, z = GRID.centres()
    below = np.broadcast_to(z[None, None, :] < GROUND, GRID.shape).ravel()
    near = _block(400, 600, 400, 600, 200, 350).ravel()
    far = _block(100, 250, 800, 950, 200, 350).ravel()
    empty = np.zeros(GRID.count)
    geology = SourceModel(
        "geology", [BeliefLayer("g", "geology", "volume", empty, empty)], np.ones(1), ["g"]
    )
    magnetics = SourceModel(
        "magnetics",
        [
            BeliefLayer("core", "magnetics", "volume", np.where(near & below, 0.7, 0.0), empty),
            BeliefLayer("halo", "magnetics", "volume", np.where(far & below, 0.7, 0.0), empty),
        ],
        np.array([0.5, 0.5]),
        ["core", "halo"],
        option_groups=["core", "halo"],
    )
    types = DepositTypes(
        ("skarn", "vein"),
        np.array([0.5, 0.5]),
        {"magnetics": {"core": np.array([1.0, 0.0]), "halo": np.array([0.0, 1.0])}},
    )
    return build_realisations(
        GRID,
        below_ground=below,
        geology=geology,
        classes=np.zeros((1, GRID.count), dtype=np.int8),
        class_names=("rock",),
        sources=[magnetics],
        count=64,
        belief_threshold=0.5,
        rng=np.random.default_rng(0),
        deposit_types=types if typed else None,
    )


def test_a_design_meets_the_target_of_the_type_it_reaches_and_never_that_of_the_other():
    import json

    model = _typed_model()
    regions, _ = target_regions(model, persistence_threshold=0.4, minimum_cells=4)
    (region,) = [r for r in regions if np.hypot(*(r["centroid"][:2] - 500.0)) < 100]
    search = _search()
    designs, _ = search_region(
        model,
        region,
        eligible=model.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=4,
    )
    assert len(designs)
    shares = [json.loads(text) for text in designs["hit_fraction_by_type"]]
    # A hole aimed at the skarn's core meets it in the skarn's realisations only: the vein's
    # target lies elsewhere, so no vein realisation puts target ground on its path.
    assert all(share["vein"] == 0.0 for share in shares)
    best = designs.sort_values("hit_fraction").iloc[-1].to_dict()
    best_shares = json.loads(best["hit_fraction_by_type"])
    assert best_shares["skarn"] == pytest.approx(1.0)
    # Over all realisations the share is the types' mixture of their shares.
    assert best["hit_fraction"] == pytest.approx(0.5 * best_shares["skarn"])
    # Its log tells the types apart, so it is worth something about the type.
    assert best["information_gain_nats"] > 0.1
    deviated = deviation_intervals(model, best, region, search, rng=np.random.default_rng(5))
    on_paths = json.loads(deviated["deviated_hit_fraction_by_type"])
    assert on_paths["vein"] == 0.0 and on_paths["skarn"] > 0.5
    assert deviated["deviated_hit_fraction"] == pytest.approx(0.5 * on_paths["skarn"])
    # Realisations without types write the columns they always wrote.
    plain = _typed_model(typed=False)
    regions, _ = target_regions(plain, persistence_threshold=0.4, minimum_cells=4)
    (region,) = [r for r in regions if np.hypot(*(r["centroid"][:2] - 500.0)) < 100]
    designs, _ = search_region(
        plain,
        region,
        eligible=plain.below_ground,
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        seed=4,
    )
    assert len(designs) and "hit_fraction_by_type" not in designs
    row = designs.iloc[0].to_dict()
    assert "deviated_hit_fraction_by_type" not in deviation_intervals(
        plain, row, region, search, rng=np.random.default_rng(5)
    )


#: The specification the contingent plans are drawn under.
PLAN_SPEC = {
    "seed": 7,
    "epsg": 32649,
    "equipment": "rigs.json",
    "boundary": "boundary.gpkg",
    "geophysics": {},
    "targets": {"minimum_cells": 4},
    "designs": {
        "minimum_target_depth_m": 0.0,
        "designs_per_region": 6,
        "adaptive": {"scenarios": 256, "result_classes": 4},
        "search": {
            "collar_spacing_m": 50.0,
            "azimuth_step_deg": 30.0,
            "inclinations_deg": [60, 70, 80, 90],
            "screen_paths": 12,
            "information_samples": 128,
            "initial_holes": 2,
            "reserve_holes": 0,
            "deviation_draws": 4,
        },
    },
}
#: The skarn's chance of holding a deposit where it holds the target, at the base rate of record
#: and at the other.
SURE = {"low": 1.0, "high": 0.5}


def _planned(tmp_path, monkeypatch, model, name, link, **designs):
    """The designs stage, the declared holes and the contingent plans over ``model`` as the
    calculation runs them, under :data:`PLAN_SPEC` with ``designs`` set in its designs block and
    ``link`` as the run's deposit-type link, into ``tmp_path / name``; returns the context, the
    designs, the geological plan's summary and the plans."""

    import json
    from types import SimpleNamespace
    from typing import Any

    import geopandas as gpd

    from mining_pipeline.engine.workflows import drill_adaptive
    from mining_pipeline.engine.workflows.drill_declared import declared_holes
    from mining_pipeline.engine.workflows.drill_targeting import Context, design_programme

    rigs = {"rigs": [{"name": "C1300", "capacities_m": {"HQ": 800}, "wireline_rope_m": 1200}]}
    (tmp_path / "rigs.json").write_text(json.dumps(rigs), encoding="utf-8")
    if not (tmp_path / "boundary.gpkg").exists():
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            geometry=[box(0, 0, 1000, 1000)], crs="EPSG:32649"
        ).to_file(tmp_path / "boundary.gpkg")
    monkeypatch.setattr(drill_adaptive, "deposit_type_link", lambda ctx: link)
    spec = json.loads(json.dumps(PLAN_SPEC))
    spec["designs"].update(designs)
    ctx = Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path / name,
        rng=np.random.default_rng(0),
        terrain=_terrain,
        extent=box(0, 0, 1000, 1000),
        ground=np.full(GRID.shape[:2], GROUND),
    )
    regions, _ = target_regions(model, persistence_threshold=0.4, minimum_cells=4)
    targets = {"model": model, "regions": [dict(region) for region in regions]}
    holes: Any = SimpleNamespace(records=[])
    found = design_programme(ctx, holes, targets)
    found |= declared_holes(ctx, targets, found)
    plans = drill_adaptive.adaptive_programme(ctx, targets, found)
    return ctx, found, plans.get("adaptive_programme"), plans


def _valued(monkeypatch):
    """A deposit-type link with its economics on and the value run it reads, which costs a hole
    USD 275 a metre: each realisation is worth its type's mean draw times its chance of holding
    a deposit where it holds the target (:data:`SURE` for the skarn); the vein is not valued.
    Returns the link and the value run."""

    from types import SimpleNamespace

    import pandas as pd

    from mining_pipeline.core.interpretation.deposit_type_link import TypeValuation
    from mining_pipeline.products import deposit_value

    draws = pd.DataFrame({"value_usd": [0.0, 300e6, 500e6, 0.0]})
    link = SimpleNamespace(
        block=SimpleNamespace(value_run="value", economics="on"),
        valuations={
            "skarn": TypeValuation("valued", "open_pit", draws, SURE),
            "vein": TypeValuation("not valued", existence=SURE),
        },
    )
    inputs = pd.DataFrame(
        {
            "input": ["prices.Cu", "drilling.cost_per_m", "drilling.mobilisation_per_hole"],
            "value": ["9947", "275", "0"],
        }
    )
    rule = {
        "resource_floor": 0.2,
        "margin": 0.05,
        "exploration_floor": 0.1,
        "minimum_value_usd": 50e6,
    }
    value_run = SimpleNamespace(
        run_id="value-run",
        economic_inputs=inputs,
        decision_rule=lambda: rule,
        base_rate=lambda: "low",
        facts={"economics": {"unconfirmed": ["prices.Cu"]}},
    )
    monkeypatch.setattr(deposit_value, "read_results", lambda folder: value_run)
    return link, value_run


def test_a_contingent_plan_is_drawn_from_the_searched_designs_and_written_beside_them(
    tmp_path, monkeypatch
):
    import json

    import pandas as pd

    from mining_pipeline.core.drilling.planning import realisation_widths

    model = _typed_model()

    def planned(name, link, **adaptive):
        return _planned(tmp_path, monkeypatch, model, name, link, **adaptive)

    # Without the deposit-type link the plan is scored by the designs' own utility.
    ctx, designs, summary, plain = planned("plain", None)
    assert set(plain) == {"adaptive_programme"}
    folder = tmp_path / "plain" / "06_designs"
    record = json.loads((folder / "Adaptive_Programme.json").read_text(encoding="utf-8"))
    table = pd.read_csv(folder / "Adaptive_Programme.csv")
    assert record["reward"]["kind"] == "information and target metres"
    assert record["reward"]["unit"] == summary["unit"] == "utility"
    assert "no deposit-type link" in record["reward"]["why"]
    assert table.hole.iloc[0] == summary["first_hole"]
    assert summary["first_hole"] in set(designs["designs"].design_id)
    assert set(table.step) <= {1, 2} and (table.step == 2).any()
    assert any(note.startswith("Contingent plan (information") for note in ctx.notes)
    assert not (folder / "Design_Values.csv").exists()
    assert not (folder / "Adaptive_Programme_Economic.csv").exists()
    assert "economics" not in json.loads((folder / "Designs_Summary.json").read_text())
    # Each realisation's true width is the one the search averaged into the design's row.
    for row in designs["designs"].head(4).to_dict("records"):
        region = designs["regions"][row["region_id"]]
        widths = realisation_widths(model, row, region, designs["search"])
        assert model.weights @ widths == pytest.approx(row["expected_true_width_m"])

    # With the link, each realisation is worth its type's mean draw times its chance of holding
    # a deposit where it holds the target: the skarn holds one surely at the base rate of record
    # and half the time at the other.
    link, value_run = _valued(monkeypatch)
    inputs = value_run.economic_inputs
    _, designs, summary, valued = planned("valued", link)
    folder = tmp_path / "valued" / "06_designs"
    # With the link's economics on the run draws two plans with one machinery: the geological
    # plan on the hole search's score, the same as without the link, and the economic plan.
    geological = json.loads((folder / "Adaptive_Programme.json").read_text(encoding="utf-8"))
    assert geological["reward"]["unit"] == summary["unit"] == "utility"
    assert "whatever the economics" in geological["reward"]["why"]
    pd.testing.assert_frame_equal(
        pd.read_csv(folder / "Adaptive_Programme.csv"),
        pd.read_csv(tmp_path / "plain" / "06_designs" / "Adaptive_Programme.csv"),
    )
    record = json.loads((folder / "Adaptive_Programme_Economic.json").read_text(encoding="utf-8"))
    economic = valued["adaptive_programme_economic"]
    assert record["reward"]["kind"] == "value of information" and economic["unit"] == "USD"
    assert record["table"] == "Adaptive_Programme_Economic.csv"
    assert record["reward"]["cost_per_m_usd"] == 275.0
    # Half the realisations are a skarn worth USD 200 M on average and paying in half its draws,
    # the rest a vein the value run does not value: a go now, at 0.25 and USD 100 M.
    assert record["reward"]["decision_now"] == "go"
    assert record["reward"]["value_mean_usd"] == pytest.approx(100e6)
    assert record["first_hole"]["drill"] and record["values"]["adaptive_plan"]["mean"] > 0
    for plan in (geological, record):
        assert plan["values"]["adaptive_plan"]["se"] > 0
    # Every searched design is valued as the economic plan's first step values it.
    values = pd.read_csv(folder / "Design_Values.csv")
    assert set(values.design_id) == set(designs["designs"].design_id)
    first = values.set_index("design_id").loc[record["first_hole"]["design_id"]]
    assert first["net_value_usd"] == record["first_hole"]["one_hole_value_at_choice"]
    assert (
        values["net_value_usd"]
        == values["value_of_information_usd"] - 275.0 * values["planned_depth_m"]
    ).all()
    assert set(values.loc[values.candidate == "programme", "drill_hole_id"]) == set(
        designs["programme"].drill_hole_id
    )
    economics = json.loads((folder / "Designs_Summary.json").read_text())["economics"]
    assert economics == valued["economics"]
    assert economics["mode"] == "on" and "processing standard" in economics["why"]
    assert economics["now"]["decision_now"] == "go"
    assert economics["economic_inputs_awaiting_confirmation"] == ["prices.Cu"]
    assert economics["types_counted_worth_nothing"] == {"vein": pytest.approx(0.5, abs=0.05)}
    assert economics["values"]["designs"] == len(values)
    assert economics["economic_plan"]["first_hole"] == economic["first_hole"]
    # The plan and the values of record are at the base rate of record; each base rate's
    # values stand beside them, the skarn holding a deposit half the time at the high one.
    assert economics["base_rate"] == "low"
    by_rate = economics["now_by_base_rate"]
    assert by_rate["low"] == economics["now"]
    assert by_rate["high"]["value_mean_usd"] == pytest.approx(50e6)
    assert (values["value_of_information_usd_low"] == values["value_of_information_usd"]).all()
    assert {"value_of_information_usd_high", "net_value_usd_high"} <= set(values.columns)
    assert economics["existence_given_type"]["skarn"] == SURE

    # With the link's economics off the run is what it is without the link: one plan on the
    # search's score, and no value read or written.
    link.block.economics = "off"
    ctx, _, summary, off = planned("off", link)
    folder = tmp_path / "off" / "06_designs"
    pd.testing.assert_frame_equal(
        pd.read_csv(folder / "Adaptive_Programme.csv"),
        pd.read_csv(tmp_path / "plain" / "06_designs" / "Adaptive_Programme.csv"),
    )
    assert not (folder / "Design_Values.csv").exists()
    assert not (folder / "Adaptive_Programme_Economic.csv").exists()
    assert (
        off["economics"]["mode"] == "off"
        and "economics is off"
        in (json.loads((folder / "Adaptive_Programme.json").read_text())["reward"]["why"])
    )
    link.block.economics = "on"

    # The ECED policy is drawn beside the lookahead plan it is valued against.
    eced = {"scenarios": 256, "result_classes": 4, "policy": "eced", "eced_holes": 3}
    ctx, _, _, found = planned("eced", link, adaptive=eced)
    summary = found["adaptive_programme_economic"]
    folder = tmp_path / "eced" / "06_designs"
    record = json.loads((folder / "Adaptive_Programme_Economic.json").read_text(encoding="utf-8"))
    table = pd.read_csv(folder / "Adaptive_Programme_Economic.csv")
    assert record["policy"] == summary["policy"] == found["adaptive_programme"]["policy"]
    assert record["method"][0].startswith("ECED") and record["lookahead"]["method"]
    assert (table.policy == "eced").all() and table.hole.iloc[0] == summary["first_hole"]
    assert {"eced_policy", "adaptive_plan", "eced_over_lookahead"} <= set(record["values"])
    assert record["eced"]["holes_drilled_mean"] <= 3
    assert any(note.startswith("Contingent plan by ECED") for note in ctx.notes)

    # A value run that declares no drilling cost cannot cost a hole in money.
    value_run.economic_inputs = inputs.iloc[:1]
    _, _, summary, found = planned("uncosted", link)
    assert summary["reward"] == "information and target metres"
    assert "adaptive_programme_economic" not in found
    assert "no drilling costs" in found["economics"]["why_no_values"]
    # A specification may declare no plan; with economics on its designs are valued all the same.
    _, _, summary, found = planned("none", None, adaptive=None)
    assert summary is None and found == {}
    assert not (tmp_path / "none" / "06_designs" / "Adaptive_Programme.csv").exists()
    value_run.economic_inputs = inputs
    _, _, summary, found = planned("unplanned", link, adaptive=None)
    assert summary is None and set(found) == {"economics"}
    assert (tmp_path / "unplanned" / "06_designs" / "Design_Values.csv").is_file()


def test_designs_tied_on_every_objective_put_one_on_the_front():
    import pandas as pd

    from mining_pipeline.core.drilling.planning import pareto_front

    # Three azimuths from one collar tie on every objective; a longer hole with no more width
    # or information is beaten by them.
    table = pd.DataFrame(
        {
            "design_id": ["NM02-0006", "NM02-0001", "NM02-0013", "NM02-0002"],
            "expected_true_width_m": [20.0, 20.0, 20.0, 20.0],
            "information_gain_nats": [0.4, 0.4, 0.4, 0.4],
            "planned_depth_m": [110.0, 110.0, 110.0, 150.0],
        }
    )

    front = pareto_front(table)

    assert table.design_id[front].tolist() == ["NM02-0001"]
