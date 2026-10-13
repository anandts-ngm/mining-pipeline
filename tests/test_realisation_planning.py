import numpy as np
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling.contracts import Rig, TrajectorySearch
from mining_pipeline.core.drilling.planning import (
    deviation_intervals,
    rank_designs,
    search_region,
    select_programme,
)
from mining_pipeline.core.interpretation.target_model import (
    SourceModel,
    build_realisations,
    target_regions,
)
from mining_pipeline.core.interpretation.volume_stack import (
    VoxelGrid,
    belief_from_presence,
    belief_from_values,
    volume_layer,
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
            belief_from_presence(
                volume_layer(f"host-{i}", body & below, below),
                "geology",
                reliability=0.6,
                absence_reliability=0.1,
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
        inclinations_deg=(50, 60, 70, 80, 90),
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


def test_search_scores_complete_designs_and_the_programme_respects_separation():
    model = _model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    search = _search()
    designs, outcomes = search_region(
        model,
        regions[0],
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        rng=np.random.default_rng(1),
    )
    assert len(designs)
    assert set(designs.design_id) == set(outcomes)
    best = designs.sort_values("expected_true_width_m").iloc[-1]
    assert best["hit_fraction"] > 0.5
    assert best["entry_m_p10"] <= best["entry_m_p50"] <= best["entry_m_p90"]
    assert (designs["information_gain_nats"] >= 0).all()
    ranked = rank_designs(designs, search)
    assert ranked["pareto_optimal"].any()
    programme = select_programme(ranked, outcomes, model, search, rng=np.random.default_rng(2))
    assert 1 <= len(programme) <= 3
    assert programme["drill_hole_id"].is_unique
    assert (programme["stage"].iloc[: min(2, len(programme))] == "INITIAL").all()
    assert programme["cumulative_information_nats"].is_monotonic_increasing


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
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        existing=existing,
        rng=np.random.default_rng(3),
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
        terrain=_terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=search,
        rng=np.random.default_rng(4),
    )
    best = designs.sort_values("expected_true_width_m").iloc[-1].to_dict()
    mask = np.zeros(GRID.count, bool)
    mask[regions[0]["cells"]] = True
    out = deviation_intervals(model, best, mask, search, rng=np.random.default_rng(5))
    assert out["deviated_hit_fraction"] > 0.3
    assert out["toe_lateral_spread_p90_m"] > 0
    assert np.isfinite(out["deviated_entry_m_p50"])
