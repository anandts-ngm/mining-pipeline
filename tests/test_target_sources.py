import numpy as np
import pytest

from mining_pipeline.core.geostatistics import wendland
from mining_pipeline.core.interpretation.target_sources import (
    CrushZone,
    GridMember,
    depth_below_ground,
    downhole_source,
    geophysical_source,
    halo_values,
    host_rock_source,
    indicator_source,
    member_cell_states,
    plane_normal,
    structural_source,
    surface_source,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(10, 10, 10))


def test_geophysical_options_cover_every_member_and_bracket_with_their_own_thresholds():
    values = np.arange(GRID.count, dtype=float)
    supported = np.ones(GRID.count, bool)
    members = [GridMember("m1", values, supported), GridMember("m2", values * 2, supported)]
    source = geophysical_source(
        "ip",
        members,
        threshold_percentiles=(80, 90),
        reliability=0.8,
        width_fraction=0.25,
        groups=["a", "b"],
    )
    assert len(source.options) == 4
    assert source.option_groups == ["a", "a", "b", "b"]
    layer = source.layer(1)
    at_threshold = int(np.argmin(np.abs(values - np.percentile(values, 90))))
    assert layer.target[at_threshold] == pytest.approx(0.4, abs=0.01)
    assert layer.source == "ip"


def test_a_line_ranked_within_itself_keeps_its_threshold_whatever_lines_lie_elsewhere():
    # Two IP lines' within-line ranks on the grid: the first line's cells sample its section
    # evenly; a second line, added elsewhere, reaches many grid cells at low ranks.
    first = np.zeros(GRID.count, bool)
    first[:200] = True
    second = np.zeros(GRID.count, bool)
    second[500:900] = True
    values = np.full(GRID.count, np.nan)
    values[first] = (np.arange(200) + 1) / 200
    values[second] = np.linspace(0.01, 0.6, 400)

    def first_line_belief(supported, ranked):
        source = geophysical_source(
            "ip",
            [GridMember("m1", values, supported)],
            threshold_percentiles=(90,),
            reliability=0.4,
            width_fraction=0.25,
            ranked=ranked,
        )
        return source.layer(0).target[first]

    alone = first_line_belief(first, ranked=True)
    both = first_line_belief(first | second, ranked=True)
    # Judged on its own ranks, the first line's belief does not move when the second is added,
    # and its threshold is its own 90th percentile: half the reliability at rank 0.90.
    assert np.array_equal(alone, both)
    assert alone[np.argmin(np.abs(values[first] - 0.90))] == pytest.approx(0.2, abs=0.01)
    # A percentile pooled over the grid cells moves under the first line with the second.
    assert not np.allclose(
        first_line_belief(first, ranked=False), first_line_belief(first | second, ranked=False)
    )


def test_a_member_held_to_its_floor_commits_by_the_state_of_each_cell():
    """The three states of the review of 10 December 2026, negative only where detectability is
    shown, on nine cells ranked within their line at a 90th-percentile threshold. Cells 0 and 1
    are seen under the floor; cells 2 and 3 rank high on a line where nothing stands out (their
    least rank is 1), quiet ground above the floor. Of each pair the body test reaches the
    second, which counts against as far as the test rules a body out, and not the first, which
    commits nothing. Cells 4 to 6 may be targets and are judged as without the floor; cell 7 is
    unseen and tested, cell 8 unseen and untested."""

    from mining_pipeline.core.interpretation.body_detection import BodyBound

    values = np.array([0.95, 0.95, 0.95, 0.95, 0.95, 0.92, 0.5, np.nan, np.nan])
    supported = np.array([True] * 7 + [False] * 2)
    below = np.array([True, True] + [False] * 7)
    positive = np.array([False] * 4 + [True] * 3 + [False] * 2)
    least = np.array([0.5, 0.5, 1.0, 1.0, 0.5, 0.5, 0.5, -np.inf, -np.inf])
    bound = BodyBound(
        cells=np.array([1, 3, 7]),
        background=np.full(3, 2.0),
        estimate=np.zeros(3),
        information=np.full(3, 4.0),
        absolute=lambda threshold: np.full(3, 8.0),
    )

    def layer(member):
        return geophysical_source(
            "ip",
            [member],
            threshold_percentiles=[90.0],
            reliability=0.6,
            width_fraction=0.25,
            ranked=True,
        ).layer(0)

    held = GridMember(
        "m", values, supported, bound, least=least, positive=positive, below_floor=below
    )
    found = layer(held)
    plain = layer(
        GridMember(
            "m",
            values,
            supported & positive,
            BodyBound(
                np.array([7]),
                np.array([2.0]),
                np.zeros(1),
                np.full(1, 4.0),
                absolute=lambda threshold: np.array([8.0]),
            ),
        )
    )
    ruled_out = 0.6 * bound.against(0.9)
    assert found.target[[0, 1, 2, 3, 7, 8]] == pytest.approx(0.0)
    # Untested, ground under the floor and quiet ground above it are inconclusive.
    assert found.against[[0, 2, 8]] == pytest.approx(0.0)
    # Tested, both count against as far as the readings rule a body out.
    assert found.against[[1, 3, 7]] == pytest.approx(ruled_out) and (ruled_out > 0.5).all()
    assert found.target[4:7] == pytest.approx(plain.target[4:7])
    assert found.against[4:7] == pytest.approx(plain.against[4:7])
    assert found.target[4] > 0.3
    assert member_cell_states([held]) == {
        "m": {
            "may_be_target": 3,
            "above_floor_not_standing_out_tested": 1,
            "above_floor_not_standing_out_inconclusive": 1,
            "below_floor_tested": 1,
            "below_floor_inconclusive": 1,
            "unseen_tested": 1,
        }
    }
    # A bound may hold a seen cell that may not be a target, never one the member reads.
    reads_one = BodyBound(np.array([4]), np.zeros(1), np.zeros(1), np.ones(1))
    with pytest.raises(ValueError, match="reads"):
        layer(
            GridMember(
                "m", values, supported, reads_one, least=least, positive=positive, below_floor=below
            )
        )


def test_halo_marks_low_cells_beside_a_high_and_nothing_far_away():
    values = np.zeros(GRID.shape)
    values[4:6, 4:6, 4:6] = 10.0
    values[0, 0, 0] = -1.0
    member = GridMember("mag", values.ravel(), np.ones(GRID.count, bool))
    halo = halo_values(member, GRID, high_percentile=99.5, low_percentile=60, distance_m=15.0)
    grid = halo.values.reshape(GRID.shape)
    assert grid[3, 4, 4] == 1.0
    assert grid[5, 5, 5] == 0.0
    assert grid[0, 9, 9] == 0.0


def test_the_drill_calculation_marks_halo_ground_by_the_deposit_evidences_rule():
    from mining_pipeline.core.interpretation.proximity import halo
    from mining_pipeline.core.interpretation.target_model import cell_centres

    values = np.zeros(GRID.shape)
    values[4:6, 4:6, 4:6] = 10.0
    member = GridMember("mag", values.ravel(), np.ones(GRID.count, bool))
    found = halo_values(member, GRID, high_percentile=99.5, low_percentile=60, distance_m=15.0)
    high, low = values.ravel() >= 10.0, values.ravel() <= 0.0
    assert np.array_equal(found.values.astype(bool), halo(cell_centres(GRID), high, low, 15.0))
    grid = found.values.reshape(GRID.shape)
    # In three dimensions: a cell diagonal to the high block in plan (14.1 m) is halo, one
    # diagonal in all three (17.3 m) is not.
    assert grid[3, 3, 4] == 1.0 and grid[3, 3, 3] == 0.0


def _halo(
    values,
    *,
    high_percentile: float = 95.0,
    low_percentile: float = 50.0,
    distance_m: float = 15.0,
    ranked: bool = False,
):
    member = GridMember("mag", np.asarray(values, float).ravel(), np.ones(GRID.count, bool))
    found = halo_values(
        member,
        GRID,
        high_percentile=high_percentile,
        low_percentile=low_percentile,
        distance_m=distance_m,
        ranked=ranked,
    )
    return found.values.reshape(GRID.shape)


def test_a_uniform_model_has_no_halo_however_its_levels_fall():
    # Audit DRL-04: on a plateau the 95th and 50th percentiles coincide, so every cell was both
    # high and low and lay at no distance from itself; a featureless model has no contrast.
    assert not _halo(np.full(GRID.shape, 1e-4)).any()
    assert not _halo(np.full(GRID.shape, 1e-4), high_percentile=50.0).any()
    # Ranked, a member's levels are ranks and every cell holds the same one.
    member = GridMember("ip", np.full(GRID.count, 0.5), np.ones(GRID.count, bool))
    ranked = halo_values(
        member, GRID, high_percentile=95, low_percentile=50, distance_m=15.0, ranked=True
    )
    assert not ranked.values.any()


def test_a_halo_needs_a_high_standing_above_the_low_ground():
    # Quantised: most cells hold the low value, so the median is that value, and the few high
    # ones are the 95th percentile. The low cells beside them are halo, the high cells are not.
    values = np.zeros(GRID.shape)
    values[4:6, 4:6, 4:6] = 1.0
    grid = _halo(values, high_percentile=99.5)
    assert grid[3, 4, 4] == 1.0 and grid[5, 5, 5] == 0.0
    # Tied: the 95th and the 50th percentiles are both the common value, and a single cell
    # stands above it. That cell is a high, it is not halo itself, and the halo lies beside it.
    values = np.zeros(GRID.shape)
    values[5, 5, 5] = 1.0
    grid = _halo(values)
    assert np.percentile(values, 95) == np.percentile(values, 50) == 0.0
    assert grid[5, 5, 5] == 0.0 and grid[4, 5, 5] == 1.0 and grid[0, 0, 0] == 0.0
    assert int(grid.sum()) == 18
    # The highest ground is the low level itself: no cell stands above it, so no high and no
    # halo, though most cells lie at or under both levels.
    values = np.where(np.indices(GRID.shape)[0] < 3, -1.0, 0.0)
    assert not _halo(values).any()


def test_a_distant_high_at_another_elevation_makes_no_halo_and_high_and_low_never_meet():
    values = np.zeros(GRID.shape)
    values[0, 0, 9] = 1.0
    grid = _halo(values, distance_m=15.0)
    assert grid[0, 0, 8] == 1.0 and grid[0, 0, 6] == 0.0
    # Whatever the levels, a cell marked halo is never the high it is measured from.
    rng = np.random.default_rng(4)
    for values in (rng.integers(0, 3, GRID.shape).astype(float), rng.random(GRID.shape)):
        for high, low in ((95.0, 50.0), (50.0, 50.0), (60.0, 90.0)):
            grid = _halo(values, high_percentile=high, low_percentile=low)
            level = np.percentile(values, high)
            assert not (
                grid.astype(bool) & (values >= level) & (values > np.percentile(values, low))
            ).any()


def test_the_halo_low_is_the_deposit_evidences_strict_low_only_with_halo_ground_below():
    """DRL-04: the drill calculation's low is at or below its level, the method of record, and
    with ``targets.halo_ground.low`` ``below`` the deposit evidence's own, strictly below; the
    two differ only at cells lying exactly at the level."""

    from mining_pipeline.core.interpretation.geophysical_levels import magnetic_background
    from mining_pipeline.core.interpretation.proximity import low_ground
    from mining_pipeline.core.interpretation.target_sources import HaloGround

    # A quarter of the ground at -1, half at 0 (the median, the low level), a high block at 5.
    values = np.where(np.indices(GRID.shape)[0] < 3, -1.0, 0.0)
    values[4:6, 4:6, 4:6] = 5.0
    member = GridMember("mag", values.ravel(), np.ones(GRID.count, bool))

    def found(rule):
        return halo_values(
            member, GRID, high_percentile=99.0, low_percentile=50.0, distance_m=25.0, rule=rule
        ).values.reshape(GRID.shape)

    inclusive, strict = found(HaloGround()), found(HaloGround(low="below"))
    assert np.percentile(values, 50) == 0.0
    # Cells at the level, beside the high, leave the halo; cells below it stay.
    assert inclusive[3, 4, 4] == 1.0 and strict[3, 4, 4] == 0.0
    assert inclusive[2, 4, 4] == strict[2, 4, 4] == 1.0
    assert (strict <= inclusive).all() and strict.sum() < inclusive.sum()
    # One definition for one purpose: the deposit evidence's low is the strict one.
    keep = np.ones(GRID.count, bool)
    assert np.array_equal(low_ground(values.ravel(), keep, 0.0), values.ravel() < 0.0)
    assert np.array_equal(
        low_ground(values.ravel(), keep, 0.0, inclusive=True), values.ravel() <= 0.0
    )
    # The deposit evidence, at the same levels and distance, marks the strict halo cell for cell.
    from mining_pipeline.core.interpretation.evidence_inputs import Cells
    from mining_pipeline.core.interpretation.target_model import cell_centres

    x, y, z = cell_centres(GRID).T
    cells = Cells("mag", "magnetic", x, y, 100.0 - z, values.ravel(), keep, z=z, cell_m=10.0)
    cuts = {
        "direct_from_percentile": 99.0,
        "halo_high_percentile": 99.0,
        "halo_below_percentile": 50.0,
        "halo_within_m": 25.0,
    }
    deposit = magnetic_background(cells, cuts).halo
    assert np.array_equal(deposit, strict.ravel().astype(bool))
    assert not np.array_equal(deposit, inclusive.ravel().astype(bool))
    # Continuous values hold no cell at the level, and the two lows agree.
    smooth = np.random.default_rng(3).random(GRID.shape)
    smooth[4:6, 4:6, 4:6] = 2.0
    member = GridMember("mag", smooth.ravel(), np.ones(GRID.count, bool))
    assert np.array_equal(found(HaloGround()), found(HaloGround(low="below")))
    with pytest.raises(ValueError, match="halo_ground.low is one of"):
        HaloGround(low="under")


def test_a_floored_high_seeds_a_halo_only_where_its_member_reads_it():
    """DRL-04: with ``targets.halo_ground.floored_high`` a high must be a cell its member reads
    (``GridMember.positive``: at or above its physical floor and standing out), as a direct
    target must; a high under the floor seeds no halo, and the setting needs members held to
    their floors."""

    from mining_pipeline.core.interpretation.target_sources import HaloGround

    values = np.zeros(GRID.shape)
    values[1:3, 1:3, 1:3] = 0.002  # a weak high, under the member's floor of 0.005 SI
    values[6:8, 6:8, 6:8] = 0.02  # a strong high, above it
    floor = np.full(GRID.count, 0.005)
    member = GridMember(
        "mag",
        values.ravel(),
        np.ones(GRID.count, bool),
        least=floor,
        positive=values.ravel() >= floor,
    )

    def found(rule):
        return halo_values(
            member, GRID, high_percentile=97.0, low_percentile=50.0, distance_m=15.0, rule=rule
        ).values.reshape(GRID.shape)

    plain, floored = found(HaloGround()), found(HaloGround(floored_high=True))
    assert plain[0, 1, 1] == 1.0 and floored[0, 1, 1] == 0.0
    assert plain[5, 6, 6] == floored[5, 6, 6] == 1.0
    assert (floored <= plain).all()
    unheld = GridMember("mag", values.ravel(), np.ones(GRID.count, bool))
    with pytest.raises(ValueError, match="not held to a physical floor"):
        halo_values(
            unheld,
            GRID,
            high_percentile=97.0,
            low_percentile=50.0,
            distance_m=15.0,
            rule=HaloGround(floored_high=True),
        )
    with pytest.raises(ValueError, match="geophysics.physical_floor is off"):
        HaloGround.read({"floored_high": True}, floored=False)
    # The calculation refuses it before the hours of geology, not at the targets.
    from mining_pipeline.engine.workflows.drill_calculation import check_halo_ground

    with pytest.raises(ValueError, match="geophysics.physical_floor is off"):
        check_halo_ground(
            {
                "targets": {"halo_ground": {"floored_high": True}},
                "geophysics": {"physical_floor": False},
            }
        )
    check_halo_ground(
        {
            "targets": {"halo_ground": {"floored_high": True}},
            "geophysics": {"physical_floor": True},
        }
    )
    assert HaloGround.read(None, floored=False) == HaloGround()
    assert HaloGround.read({"low": "below", "floored_high": True}, floored=True) == HaloGround(
        low="below", floored_high=True
    )


def test_the_magnetic_source_reads_its_halo_by_the_specifications_halo_ground():
    from mining_pipeline.core.interpretation.evidence_sources import fixed_sources
    from mining_pipeline.core.interpretation.target_sources import HaloGround

    values = np.where(np.indices(GRID.shape)[0] < 3, -1.0, 0.0)
    values[4:6, 4:6, 4:6] = 5.0
    member = GridMember("scalar", values.ravel(), np.ones(GRID.count, bool))
    prior = {"direct": 0.0, "halo": 1.0, "non_magnetic": 0.0}

    def halo_cells(halo):
        (source,) = fixed_sources(
            {"ip": {}, "magnetics": {**MAGNETIC_SPEC, "hypothesis_prior": prior}},
            GRID,
            depth=np.ones(GRID.count),
            geophysics={
                "ip": {"members": []},
                "magnetics": {"members": {"scalar": [member], "mvi": []}},
            },
            surface={"results": {}},
            halo=halo,
        )
        groups = np.asarray(source.option_groups)
        (option,) = np.flatnonzero(groups == "magnetite-destructive halo")
        return int((source.layer(int(option)).target > 0).sum())

    assert halo_cells(None) == halo_cells(HaloGround()) > halo_cells(HaloGround(low="below"))


def _uniform_under_its_floor():
    """The audit's fixture (DRL-09): sixteen cells of a uniform model, every one seen and every
    one under its member's floor, so the member reads none of them."""

    grid = VoxelGrid((0.0, 0.0, 0.0), 10.0, (4, 4, 1))
    count = grid.count
    seen = np.ones(count, bool)
    member = GridMember(
        "uniform",
        np.zeros(count),
        seen,
        least=np.ones(count),
        positive=np.zeros(count, bool),
        below_floor=seen,
    )
    return grid, member


@pytest.mark.parametrize(
    "rule",
    [
        {},
        {"low": "below", "floored_high": True},
    ],
)
@pytest.mark.parametrize("negatives", ["value", "detection"])
def test_a_model_holding_no_high_shows_no_halo_ground_either_way(rule, negatives):
    """DRL-09, the correction kept under both settings: a uniform model under its floor holds no
    high, so its halo reading has no halo ground to find or rule out. The direct reading leaves
    every cell uncommitted, and so now does the halo, which before committed the whole
    reliability (0.4) against the target in all sixteen cells."""

    from mining_pipeline.core.interpretation.target_sources import HaloGround

    grid, member = _uniform_under_its_floor()
    halo = halo_values(
        member,
        grid,
        high_percentile=90.0,
        low_percentile=25.0,
        distance_m=30.0,
        rule=HaloGround(**rule),
        negatives=negatives,
    )
    layer = indicator_source("IP", [halo], reliability=0.4).layer(0)
    direct = geophysical_source(
        "IP",
        [member],
        threshold_percentiles=[90.0],
        reliability=0.4,
        width_fraction=0.25,
        negatives=negatives,
    ).layer(0)
    assert halo.shown is not None and not halo.shown.any()
    assert not layer.target.any() and not layer.against.any()
    assert not direct.target.any() and not direct.against.any()


def _strip(detectable: np.ndarray, information: float):
    """A bar of 12 by 3 by 3 cells of 10 m: a high across its first slice (read), low ground
    everywhere else (read, no floor), so the second slice is halo ground within 15 m of the high
    and slices 2 to 11 are lone lows. The member's detection test reaches the slices
    ``detectable`` marks, each estimating no body at ``information``."""

    from mining_pipeline.core.interpretation.body_detection import BodyBound

    grid = VoxelGrid((0.0, 0.0, 0.0), 10.0, (12, 3, 3))
    values = np.zeros(grid.shape)
    values[0] = 10.0
    values = values.ravel()
    cells = np.flatnonzero(np.repeat(detectable, 9))
    test = BodyBound(
        cells=cells,
        background=np.zeros(len(cells)),
        estimate=np.zeros(len(cells)),
        information=np.full(len(cells), information),
    )
    member = GridMember("mag", values, np.ones(grid.count, bool), detection=test)
    return grid, member


def test_quiet_ground_beside_no_high_counts_against_only_where_a_high_would_have_been_seen():
    """HYP-04 and DRL-09, negative_support detection: a lone low counts against the halo reading
    only as far as the body test rules out a high at the halo's level in every cell within its
    distance; a high its member reads counts against in full, as a measurement; the halo cell
    keeps its mass for the target. The same ground under a test that sees nothing commits
    nothing against, and the method of record commits the whole reliability everywhere."""

    tested = np.ones(12, bool)
    tested[[2, 3, 4]] = False

    def layer(member, grid, negatives):
        halo = halo_values(
            member,
            grid,
            high_percentile=95.0,
            low_percentile=50.0,
            distance_m=15.0,
            negatives=negatives,
        )
        found = indicator_source("magnetics", [halo], reliability=0.4).layer(0)
        return found.target.reshape(grid.shape), found.against.reshape(grid.shape)

    grid, strong = _strip(tested, information=1e6)
    record_target, record = layer(strong, grid, "value")
    target, found = layer(strong, grid, "detection")
    level = np.percentile(strong.values, 95.0)
    ruled_out = 0.4 * strong.detection.against(level)[0]
    assert ruled_out == pytest.approx(0.4, abs=1e-6)
    assert np.array_equal(target, record_target)
    assert (record_target[1] == pytest.approx(0.4)) and not record_target[2:].any()
    assert (record[1] == 0).all() and record[0] == pytest.approx(0.4)
    assert record[2:] == pytest.approx(0.4)
    # The high is measured; a low whose 15 m reach holds untested ground (slices 2 to 5) or
    # passes the grid's edge (slice 11, and the bar's sides) has shown nothing.
    assert found[0] == pytest.approx(0.4)
    assert not found[1:6].any() and not found[11].any()
    assert found[6:11, 1, 1] == pytest.approx(ruled_out)
    assert not found[6:11, 0].any() and not found[6:11, :, 2].any()
    grid, blind = _strip(np.ones(12, bool), information=1e-12)
    target, unseen = layer(blind, grid, "detection")
    assert unseen[1:] == pytest.approx(0.0, abs=1e-9)
    assert target[1] == pytest.approx(0.4)


def test_a_read_cell_counts_against_no_further_than_its_body_test_rules_a_target_out():
    """negative_support detection on the direct reading: a cell the member reads below the
    option's threshold commits against the smaller of its value's mass and what its body test
    rules out there, nothing where no test reaches it; its mass for the target and every cell
    above the threshold are unchanged."""

    from mining_pipeline.core.interpretation.body_detection import BodyBound

    values = np.array([0.0, 0.0, 0.0, 1.0, 10.0])
    seen = np.ones(5, bool)

    def direct(detection, negatives):
        member = GridMember("m", values, seen, detection=detection)
        return geophysical_source(
            "magnetics",
            [member],
            threshold_percentiles=[90.0],
            reliability=0.6,
            width_fraction=0.25,
            negatives=negatives,
        ).layer(0)

    def test(information):
        return BodyBound(np.array([0, 1, 3, 4]), np.zeros(4), np.zeros(4), np.full(4, information))

    record = direct(test(1e6), "value")
    strong = direct(test(1e6), "detection")
    weak = direct(test(1e-12), "detection")
    assert strong.target.tolist() == pytest.approx(record.target.tolist())
    assert weak.target.tolist() == pytest.approx(record.target.tolist())
    # Seen clearly, the value's mass stands; cell 2 is untested and commits nothing.
    assert strong.against[[0, 1, 3, 4]] == pytest.approx(record.against[[0, 1, 3, 4]])
    assert strong.against[2] == 0.0 < record.against[2]
    # Seen by nothing, no read cell counts against.
    assert weak.against == pytest.approx(0.0, abs=1e-9)
    assert record.against[0] > 0.5
    unread = BodyBound(np.array([0]), np.zeros(1), np.zeros(1), np.ones(1))
    with pytest.raises(ValueError, match="does not read"):
        geophysical_source(
            "magnetics",
            [GridMember("m", values, seen & (values > 0), detection=unread)],
            threshold_percentiles=[90.0],
            reliability=0.6,
            width_fraction=0.25,
        )


def test_the_negative_support_of_record_is_the_value_until_the_owner_approves_detection():
    from mining_pipeline.core.interpretation.detection_capability import NEGATIVE_SUPPORT
    from mining_pipeline.core.interpretation.target_sources import negative_support_reading
    from mining_pipeline.core.processing_standard import operation_standard

    assert NEGATIVE_SUPPORT == ("value", "detection")
    assert operation_standard("drilling.calculate")["geophysics"]["negative_support"] == "value"
    assert negative_support_reading({}) == "value"
    assert negative_support_reading({"negative_support": "detection"}) == "detection"
    with pytest.raises(ValueError, match="negative_support"):
        negative_support_reading({"negative_support": "absent"})
    grid, member = _strip(np.ones(12, bool), 1.0)
    with pytest.raises(ValueError, match="negatives"):
        halo_values(
            member, grid, high_percentile=95, low_percentile=50, distance_m=15, negatives="x"
        )


def test_a_ball_minimum_takes_every_centre_within_the_distance_and_zero_past_the_grid():
    from mining_pipeline.core.interpretation.target_sources import ball_minimum

    grid = VoxelGrid((0.0, 0.0, 0.0), 10.0, (5, 5, 5))
    values = np.ones(grid.shape)
    values[2, 2, 2] = 0.25
    found = ball_minimum(values.ravel(), grid, 10.0).reshape(grid.shape)
    # Face neighbours lie 10 m away, edge neighbours 14.1 m: only the first reach the low cell.
    assert found[2, 2, 1] == found[1, 2, 2] == 0.25
    assert found[1, 1, 2] == 1.0
    assert found[0, 2, 2] == 0.0  # its reach passes the grid's edge
    wider = ball_minimum(values.ravel(), grid, 14.15).reshape(grid.shape)
    # Corner neighbours lie 17.3 m away, past even the wider reach.
    assert wider[1, 1, 2] == 0.25 and wider[1, 1, 1] == 1.0


@pytest.mark.parametrize(
    ("point", "box_distance"),
    [
        ((112.5, 0.0, 0.0), 100.0),  # off a face, along its normal
        ((80.0, 80.0, 0.0), 67.5 * 2**0.5),  # off an edge (the audit's counterexample)
        ((12.5 + 100 / 3**0.5,) * 3, 100.0),  # off a corner
        ((5.0, -3.0, 12.5), 0.0),  # on a face: inside the cell
    ],
)
def test_nearness_to_a_body_cell_by_its_centre_or_by_its_cube(point, box_distance):
    """GEO-06: nearness to a body is measured to its cubes (``within_cubes``, the rule since the
    owner's decision of 15 December 2026); the counterexample, a sphere of the distance plus
    half a cell about a body cell's centre, is exact along a face's normal and short of the
    cube's neighbourhood off its edges and corners."""

    from mining_pipeline.core.interpretation.proximity import within, within_cubes

    body = np.zeros((1, 3))
    target = np.asarray([point], float)
    # The distance included, and nothing short of it.
    assert within_cubes(target, body, 12.5, box_distance)[0]
    if box_distance > 0:
        assert not within_cubes(target, body, 12.5, box_distance - 1e-6)[0]
    # Off a face along its normal the two agree; off an edge or a corner, or at the corner of a
    # face, the sphere falls short of the cube, even of a point the cell contains.
    sphere = within(target, body, box_distance + 12.5)[0]
    assert sphere == (point == (112.5, 0.0, 0.0))
    if point == (80.0, 80.0, 0.0):
        assert not within(target, body, 100.0 + 12.5)[0]
        assert within_cubes(target, body, 12.5, 100.0)[0]
    # A lattice of cells reads as the nearest of its cubes, wherever the lattice lies.
    lattice = np.array([(x, y, z) for x in (0.0, 25.0) for y in (0.0, 25.0) for z in (0.0,)])
    moved = np.array([1e5, 2e5, 1e3])
    assert np.array_equal(
        within_cubes(target, lattice, 12.5, box_distance),
        within_cubes(target + moved, lattice + moved, 12.5, box_distance),
    )


def test_the_adjacent_levels_read_a_model_cell_near_a_body_by_the_distance_to_its_cubes():
    """GEO-06: the deposit evidence's magnetic and IP adjacency (``geophysical_levels._near``)
    counts a model cell whose centre lies within the distance of one of a body's cubes, so a
    centre 95.5 m from a 25 m cube's edge is within 100 m, which the sphere about the cube's
    centre missed, and one just beyond the distance is not."""

    from shapely.geometry import box

    from mining_pipeline.core.interpretation.evidence_inputs import Cells, Target
    from mining_pipeline.core.interpretation.geophysical_levels import _near

    centres = np.array([(80.0, 80.0, 0.0), (112.5, 0.0, 0.0), (112.6, 0.0, 0.0)])
    cells = Cells(
        "model",
        "magnetic",
        centres[:, 0],
        centres[:, 1],
        np.full(3, 50.0),
        np.ones(3),
        np.ones(3, bool),
        z=centres[:, 2],
        cell_m=25.0,
    )
    body = Target(
        "body:B",
        "body",
        "B",
        None,
        box(-12.5, -12.5, 12.5, 12.5),
        37.5,
        62.5,
        points=np.zeros((1, 3)),
        cell_m=25.0,
    )
    near = _near(cells, body, np.ones(3, bool), 100.0)
    assert near.tolist() == [True, True, False]
    # The rule does not depend on where the lattice lies.
    moved = Cells(
        "model",
        "magnetic",
        centres[:, 0] + 1e5,
        centres[:, 1] + 2e5,
        np.full(3, 50.0),
        np.ones(3),
        np.ones(3, bool),
        z=centres[:, 2] + 1e3,
        cell_m=25.0,
    )
    shifted = Target(
        "body:B",
        "body",
        "B",
        None,
        box(1e5 - 12.5, 2e5 - 12.5, 1e5 + 12.5, 2e5 + 12.5),
        37.5,
        62.5,
        points=np.array([[1e5, 2e5, 1e3]]),
        cell_m=25.0,
    )
    assert _near(moved, shifted, np.ones(3, bool), 100.0).tolist() == near.tolist()


MAGNETIC_SPEC = {
    "reliability": 0.4,
    "threshold_percentiles": [85.0, 90.0, 95.0],
    "width_fraction": 0.25,
    "halo": {"high_percentile": 95.0, "low_percentile": 50.0, "distance_m": 15.0},
}


def _magnetic_member():
    """A small magnetic high in a corner of ground whose weak susceptibility fades away from it."""

    i, j, k = np.indices(GRID.shape)
    values = 1e-5 * (27 - (i + j + k)).astype(float)
    values[0:2, 0:2, 0:2] = 0.01
    return GridMember("scalar", values.ravel(), np.ones(GRID.count, bool))


def _magnetic_source(prior):
    from mining_pipeline.core.interpretation.evidence_sources import fixed_sources

    (source,) = fixed_sources(
        {"ip": {}, "magnetics": {**MAGNETIC_SPEC, "hypothesis_prior": prior}},
        GRID,
        depth=np.ones(GRID.count),
        geophysics={
            "ip": {"members": []},
            "magnetics": {"members": {"scalar": [_magnetic_member()], "mvi": []}},
        },
        surface={"results": {}},
    )
    return source


def _mean_masses(source, cell):
    target = sum(w * source.layer(i).target[cell] for i, w in enumerate(source.option_weights))
    against = sum(w * source.layer(i).against[cell] for i, w in enumerate(source.option_weights))
    return target, against


def test_a_non_magnetic_reading_commits_nothing_so_quiet_ground_counts_less_against():
    far = int(np.ravel_multi_index((8, 8, 8), GRID.shape))
    masses = {}
    for share in (0.0, 0.25, 0.5):
        source = _magnetic_source(
            {"direct": (1 - share) / 2, "halo": (1 - share) / 2, "non_magnetic": share}
        )
        masses[share] = _mean_masses(source, far)
    target, against = masses[0.0]
    assert against > 0.1 and against > 2 * target
    # The silent reading takes its share of the weight and commits nothing anywhere.
    for share in (0.25, 0.5):
        assert masses[share] == pytest.approx(((1 - share) * target, (1 - share) * against))
    silent = [
        index
        for index, group in enumerate(source.option_groups or [])
        if group == "sulphides with no magnetic expression"
    ]
    assert len(silent) == 1
    assert source.option_weights[silent[0]] == pytest.approx(0.5)
    layer = source.layer(silent[0])
    assert not layer.target.any() and not layer.against.any()


def test_under_the_halo_reading_ground_that_is_not_halo_commits_nothing_for_the_target():
    from mining_pipeline.core.interpretation.evidence_sources import fixed_sources
    from mining_pipeline.core.interpretation.volume_stack import BeliefLayer, combine_sources

    # A magnetic high in quiet ground: the halo is the quiet ground within 15 m of the high,
    # far less than half of the cells.
    values = np.zeros(GRID.shape)
    values[4:6, 4:6, 4:6] = 10.0
    supported = np.ones(GRID.count, bool)
    unseen = int(np.ravel_multi_index((9, 0, 0), GRID.shape))
    supported[unseen] = False
    (source,) = fixed_sources(
        {
            "magnetics": {
                **MAGNETIC_SPEC,
                "reliability": 0.3,
                "halo": {"high_percentile": 99.5, "low_percentile": 60.0, "distance_m": 15.0},
                "hypothesis_prior": {"direct": 0.5, "halo": 0.5},
            }
        },
        GRID,
        depth=np.ones(GRID.count),
        geophysics={
            "ip": {"members": []},
            "magnetics": {
                "members": {"scalar": [GridMember("scalar", values.ravel(), supported)], "mvi": []}
            },
        },
        surface={"results": {}},
    )
    (index,) = [
        i
        for i, group in enumerate(source.option_groups or [])
        if group == "magnetite-destructive halo"
    ]
    assert source.option_weights[index] == pytest.approx(0.5)
    layer = source.layer(index)
    halo, quiet = (int(np.ravel_multi_index(cell, GRID.shape)) for cell in ((3, 4, 4), (0, 9, 9)))
    assert (layer.target[halo], layer.against[halo]) == pytest.approx((0.3, 0.0))
    # Ground that is not halo is against the target with the whole reliability, never half
    # for it.
    assert layer.target[quiet] == 0.0 and layer.against[quiet] == pytest.approx(0.3)
    assert layer.target[unseen] == 0.0 and layer.against[unseen] == 0.0

    # Chargeable ground under a satellite anomaly that the halo reading counts against stays
    # below a cutoff of one half; with half the magnetic reliability for the target it passed.
    def lone(name, target, against):
        return BeliefLayer(name, name, "volume", np.array([target]), np.array([against]))

    combined = combine_sources(
        [
            lone("ip", 0.4, 0.0),
            lone("satellite", 0.2, 0.0),
            lone("magnetics", layer.target[quiet], layer.against[quiet]),
        ]
    )
    assert combined.belief[0] == pytest.approx(0.431, abs=5e-4)


def test_an_indicator_must_lie_between_zero_and_one_where_its_member_is_supported():
    supported = np.array([True, True, False])
    source = indicator_source(
        "magnetics", [GridMember("m", np.array([1.0, 0.25, 7.0]), supported)], reliability=0.4
    )
    layer = source.layer(0)
    assert layer.target == pytest.approx([0.4, 0.1, 0.0])
    assert layer.against == pytest.approx([0.0, 0.3, 0.0])
    assert source.option_labels == ["m"]
    with pytest.raises(ValueError, match="between 0 and 1"):
        indicator_source(
            "magnetics", [GridMember("m", np.array([1.5, 0.0, 0.0]), supported)], reliability=0.4
        ).layer(0)


def test_a_specification_without_the_non_magnetic_reading_builds_the_same_source():
    from mining_pipeline.core.interpretation.evidence_sources import merged_source

    built = _magnetic_source({"direct": 0.5, "halo": 0.5})
    member = _magnetic_member()
    direct = geophysical_source(
        "magnetics",
        [member],
        threshold_percentiles=[85.0, 90.0, 95.0],
        reliability=0.4,
        width_fraction=0.25,
    )
    halo = indicator_source(
        "magnetics",
        [halo_values(member, GRID, high_percentile=95.0, low_percentile=50.0, distance_m=15.0)],
        reliability=0.4,
    )
    # The source as built before the non-magnetic reading existed.
    before = merged_source(
        "magnetics",
        [(direct, 0.5, "magnetite-bearing core"), (halo, 0.5, "magnetite-destructive halo")],
    )
    assert built.option_labels == before.option_labels
    assert built.option_groups == before.option_groups
    assert np.array_equal(built.option_weights, before.option_weights)
    for index in range(len(before.options)):
        assert np.array_equal(built.layer(index).target, before.layer(index).target)
        assert np.array_equal(built.layer(index).against, before.layer(index).against)
    explicit = _magnetic_source({"direct": 0.5, "halo": 0.5, "non_magnetic": 0.0})
    assert explicit.option_groups == before.option_groups


@pytest.mark.parametrize(
    "prior",
    [
        {"direct": 0.5, "halo": 0.25},
        {"direct": 0.5, "halo": 0.5, "non_magnetic": 0.5},
        {"direct": 1.25, "halo": -0.25},
        {"direct": 0.5, "halo": 0.5, "silent": 0.0},
    ],
)
def test_magnetic_hypothesis_priors_are_refused_unless_they_sum_to_one(prior):
    from mining_pipeline.core.interpretation.evidence_sources import magnetic_hypothesis_prior

    with pytest.raises(ValueError, match="magnetic|hypothesis_prior"):
        magnetic_hypothesis_prior(prior)


def test_host_rock_reaches_its_contact_distance_and_commits_less_against():
    classes = np.zeros((1, GRID.count), dtype=np.int8)
    body = np.zeros(GRID.shape, bool)
    body[5, 5, 5] = True
    classes[0, body.ravel()] = 1
    source = host_rock_source(
        "geology",
        classes,
        np.ones(1),
        ["base"],
        GRID,
        host_classes=[1],
        supported=np.ones(GRID.count, bool),
        contact_distance_m=15.0,
        reliability=0.6,
        absence_reliability=0.1,
    )
    layer = source.layer(0)
    target = layer.target.reshape(GRID.shape)
    against = layer.against.reshape(GRID.shape)
    assert target[5, 5, 5] == 0.6 and target[6, 5, 5] == 0.6
    assert target[9, 9, 9] == 0.0 and against[9, 9, 9] == 0.1


def _host(classes, *, supported=None):
    return host_rock_source(
        "geology",
        np.asarray(classes, dtype=np.int8),
        np.ones(len(classes)),
        [f"model-{i}" for i in range(len(classes))],
        GRID,
        host_classes=[1],
        supported=np.ones(GRID.count, bool) if supported is None else supported,
        contact_distance_m=50.0,
        reliability=0.6,
        absence_reliability=0.1,
    )


def test_a_model_without_host_rock_has_no_contact_anywhere():
    # Audit DRL-05: with no host cell the distance to a contact is infinite; the distance
    # transform of an array with no background made a contact by the grid's corner.
    layer = _host(np.zeros((1, GRID.count))).layer(0)
    assert not layer.target.any()
    assert (layer.against == 0.1).all()
    # A single host cell still makes its contact, and nothing far from it.
    point = np.zeros((1, GRID.count))
    point[0, int(np.ravel_multi_index((5, 5, 5), GRID.shape))] = 1
    target = _host(point).layer(0).target.reshape(GRID.shape)
    assert target[5, 5, 5] == 0.6 and target[5, 5, 0] == 0.6 and target[0, 0, 0] == 0.0


def test_each_geological_model_leaves_its_own_unclassified_cells_uncommitted():
    # Audit DRL-05: the support was read from the first model for every model, so a cell the
    # second model leaves unclassified committed against the target in it.
    cell = int(np.ravel_multi_index((9, 9, 9), GRID.shape))
    first = np.zeros(GRID.count)
    first[int(np.ravel_multi_index((0, 0, 0), GRID.shape))] = 1
    second = first.copy()
    second[cell] = -1
    for classes, unknown in (([first, second], 1), ([second, first], 0)):
        source = _host(classes)
        for row in range(2):
            layer = source.layer(row)
            committed = layer.target[cell] + layer.against[cell]
            assert committed == (0.0 if row == unknown else 0.1)
    # Every cell unclassified: nothing committed at all, for or against.
    layer = _host(np.full((1, GRID.count), -1)).layer(0)
    assert not layer.target.any() and not layer.against.any()


def test_a_declared_host_class_the_logs_do_not_name_is_refused():
    from types import SimpleNamespace
    from typing import Any, cast

    from mining_pipeline.core.interpretation.evidence_sources import geology_source

    holes = cast(
        Any, SimpleNamespace(rules=[SimpleNamespace(name="granite"), SimpleNamespace(name="skarn")])
    )
    geology = {"classes": np.zeros((1, GRID.count), dtype=np.int8), "weights": np.ones(1)}
    settings = {
        "below": np.ones(GRID.count, bool),
        "contact_distance_m": 50.0,
        "spec": {"reliability": 0.6, "absence_reliability": 0.1},
    }
    with pytest.raises(ValueError, match="granit"):
        geology_source(geology, holes, GRID, host_classes=["granit"], **settings)
    source = geology_source(geology, holes, GRID, host_classes=["granite"], **settings)
    assert source.layer(0).target.all()


def test_surface_evidence_stays_at_the_ground_or_decays_with_depth():
    ground = np.full((10, 10), 75.0)
    depth = depth_below_ground(GRID, ground)
    probability = np.full((10, 10), 0.8)
    supported = np.zeros((10, 10), bool)
    supported[2, 2] = True
    source = surface_source(
        "soil",
        GRID,
        depth=depth,
        probability=probability,
        supported=supported,
        reliability=0.5,
        decay_lengths_m=(0, 50),
    )
    shallow = source.layer(0).target.reshape(GRID.shape)
    # The uppermost cell whose centre is below the 75 m ground is the one centred at 65 m.
    assert shallow[2, 2, 6] == pytest.approx(0.4)
    assert shallow[2, 2, 5] == 0.0
    assert shallow[3, 3, 7] == 0.0
    deep = source.layer(1).target.reshape(GRID.shape)
    assert deep[2, 2, 2] == pytest.approx(0.4 * np.exp(-50 / 50))
    assert deep[2, 2, 9] == 0.0


def test_the_elements_of_one_soil_survey_are_one_source():
    from mining_pipeline.core.interpretation.evidence_sources import fixed_sources

    ground = np.full((10, 10), 75.0)
    depth = depth_below_ground(GRID, ground)
    copper = np.full((10, 10), 0.2)
    molybdenum = np.full((10, 10), 0.9)
    seen = np.ones((10, 10), bool)
    molybdenum_seen = np.zeros((10, 10), bool)
    molybdenum_seen[2, 2] = True
    results = {
        "Cu": {"probability": copper, "supported": seen},
        "Mo": {"probability": molybdenum, "supported": molybdenum_seen},
    }

    def layer(elements):
        sources = fixed_sources(
            {"ip": {}, "magnetics": {}, "surface": {"reliability": 0.5, "decay_lengths_m": [0]}},
            GRID,
            depth=depth,
            geophysics={
                "ip": {"members": []},
                "magnetics": {"members": {"scalar": [], "mvi": []}},
            },
            surface={"elements": elements, "results": results},
        )
        assert [source.name for source in sources] == ["surface"]
        built = sources[0].layer(0)
        return built.target.reshape(GRID.shape), built.against.reshape(GRID.shape)

    target, against = layer(["Cu", "Mo"])
    # Any metal above its fence makes the target, so the stronger element speaks for it; ground
    # counts against only as far as every element is known below, and where Mo does not reach,
    # copper alone cannot say so.
    assert target[2, 2, 6] == pytest.approx(0.45)
    assert against[2, 2, 6] == pytest.approx(0.05)
    assert target[5, 5, 6] == pytest.approx(0.1)
    assert against[5, 5, 6] == pytest.approx(0.0)
    # A declared element estimated nowhere leaves every column open.
    target, against = layer(["Cu", "Mo", "Pb"])
    assert target[2, 2, 6] == pytest.approx(0.45)
    assert not against.any()


def test_an_area_never_sampled_at_the_surface_has_no_surface_source():
    from mining_pipeline.core.interpretation.evidence_sources import fixed_sources

    depth = depth_below_ground(GRID, np.full((10, 10), 75.0))
    sources = fixed_sources(
        {"ip": {}, "magnetics": {}},
        GRID,
        depth=depth,
        geophysics={"ip": {"members": []}, "magnetics": {"members": {"scalar": [], "mvi": []}}},
        surface={"results": {}},
    )
    assert sources == []


def test_plane_normals_point_up_and_towards_the_dip_direction():
    assert plane_normal(0.0, 0.0) == pytest.approx([0.0, 0.0, 1.0])
    assert plane_normal(90.0, 90.0) == pytest.approx([1.0, 0.0, 0.0], abs=1e-12)
    # A plane dipping 45 degrees north: its downdip line (0, 1, -1) lies in it.
    assert np.dot(plane_normal(0.0, 45.0), [0.0, 1.0, -1.0]) == pytest.approx(0.0, abs=1e-12)


def _zone(points, group="DH-1", *, bounded=True, attitude=(None, None), sd=0.0):
    points = np.asarray(points, dtype=float)
    along = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))])
    return CrushZone(points, along, sd, group, bounded, *attitude)


def _layer(zone, attitudes=np.zeros((0, 2)), *, draw=0, draws=1, reach=30.0):
    source = structural_source(
        "structure",
        GRID,
        [zone],
        attitudes=attitudes,
        attitude_sd_deg=0.0,
        reach_m=[reach],
        draws=draws,
        reliability=0.5,
        minimum_half_width_m=5.0,
    )
    layer = source.layer(draw)
    return layer.target.reshape(GRID.shape), layer.against


NORTH_SOUTH_VERTICAL = (90.0, 90.0)


def test_a_measured_crush_zone_supports_its_plane_out_to_its_reach_and_never_against():
    # A trench running east across a vertical north-south fault, 4 m of crushed floor.
    zone = _zone([(53, 55, 55), (57, 55, 55)], "trench K-1", attitude=NORTH_SOUTH_VERTICAL)
    target, against = _layer(zone)
    assert target[5, 5, 5] == pytest.approx(0.5)
    # Along the plane the support tapers to nothing at the reach.
    assert target[5, 7, 5] == pytest.approx(0.5 * float(wendland(20.0, 30.0)))
    assert target[5, 9, 5] == 0.0
    # Across it, one cell away is two widths out (4 m true thickness, 5 m minimum half-width).
    assert target[6, 5, 5] == pytest.approx(0.5 * np.exp(-2.0))
    assert not against.any()


def test_metres_logged_down_a_hole_parallel_to_a_fault_are_not_its_thickness():
    # 40 m logged down a vertical hole that runs inside a vertical fault: the fault is thin
    # across, and the logged span lies along the plane, where the zone is known in full.
    down = _zone([(55, 55, 75), (55, 55, 35)], attitude=NORTH_SOUTH_VERTICAL)
    target, _ = _layer(down)
    assert target[6, 5, 5] == pytest.approx(0.5 * np.exp(-2.0))
    assert target[5, 5, 7] == pytest.approx(0.5)
    # The same 40 m logged by a hole crossing the fault at right angles is 40 m thick.
    across = _zone([(35, 55, 55), (75, 55, 55)], attitude=NORTH_SOUTH_VERTICAL)
    thick, _ = _layer(across)
    assert thick[6, 5, 5] == pytest.approx(0.5 * np.exp(-0.5 * (10 / 20) ** 2))


def test_a_bending_path_is_projected_by_its_ends_not_by_its_logged_length():
    # 40 m along a path that turns from down to east; across a vertical north-south fault the
    # crushed part spans 20 m, so the half-width is 10 m, not the 20 m its length would give.
    zone = _zone([(55, 55, 75), (55, 55, 55), (75, 55, 55)], attitude=NORTH_SOUTH_VERTICAL)
    assert zone.observed_length_m == pytest.approx(40.0)
    assert zone.at(30.0) == pytest.approx([65.0, 55.0, 55.0])
    target, _ = _layer(zone)
    assert target[6, 5, 6] == pytest.approx(0.5)
    assert target[7, 5, 6] == pytest.approx(0.5 * np.exp(-0.5))


def test_a_broad_log_entry_crushes_only_part_of_its_span_in_each_realisation():
    # A 90 m entry that only mentions crushing, cut by a flat-lying zone: each draw crushes some
    # unlocated part, so no draw supports the whole span the way a 90 m zone would.
    points = [(55, 55, 95), (55, 55, 5)]
    flat = (0.0, 0.0)
    whole, _ = _layer(_zone(points, attitude=flat), reach=30.0)
    # Taken as a 90 m zone, both ends sit one width from its middle.
    top, bottom = whole[5, 5, 9], whole[5, 5, 0]
    assert top == pytest.approx(0.5 * np.exp(-0.5)) and bottom == pytest.approx(top)
    tops, bottoms = [], []
    for draw in range(8):
        part, _ = _layer(_zone(points, bounded=False, attitude=flat), draw=draw, draws=8)
        assert 0.0 < part.max() <= 0.5
        tops.append(part[5, 5, 9])
        bottoms.append(part[5, 5, 0])
    assert not any(
        t >= top - 1e-9 and b >= bottom - 1e-9 for t, b in zip(tops, bottoms, strict=True)
    )
    assert np.mean(tops) < top and np.mean(bottoms) < bottom


def test_an_unoriented_zone_borrows_a_measured_attitude_and_needs_one_to_borrow():
    zone = _zone([(55, 55, 56), (55, 55, 54)])
    target, _ = _layer(zone, attitudes=np.array([NORTH_SOUTH_VERTICAL]))
    assert target[5, 7, 5] > 0.0 and target[8, 5, 5] < 1e-4
    with pytest.raises(ValueError, match="attitude population"):
        _layer(zone)


def test_reach_options_are_grouped_and_equally_weighted():
    zone = _zone([(55, 55, 56), (55, 55, 54)], sd=3.0)
    source = structural_source(
        "structure",
        GRID,
        [zone],
        attitudes=np.array([[90.0, 60.0], [270.0, 80.0]]),
        attitude_sd_deg=7.5,
        reach_m=[50.0, 100.0],
        draws=4,
        reliability=0.5,
        minimum_half_width_m=5.0,
    )
    assert len(source.options) == 8
    assert source.option_groups == ["reach 50 m"] * 4 + ["reach 100 m"] * 4
    assert source.layer(0).target.max() <= 0.5


def _support_masking_the_whole_grid(grid, zones, reach, minimum_half_width_m):
    """Measured, bounded zones' support with every cell of the grid tested against every zone,
    its centre rounded to single precision: how the source was built before each zone was
    confined to the box around it."""

    x, y, z = np.meshgrid(*grid.centres(), indexing="ij")
    centres = np.column_stack((x.ravel(), y.ravel(), z.ravel())).astype(np.float32)
    normals = plane_normal(
        np.array([zone.dip_azimuth_deg for zone in zones]) % 360.0,
        np.array([zone.dip_deg for zone in zones]),
    )
    support = np.zeros(grid.count)
    for zone, normal in zip(zones, normals, strict=True):
        start, end = zone.at([zone.along_m[0], zone.along_m[-1]])
        centre, span = (start + end) / 2.0, end - start
        across_span = float(span @ normal)
        width = max(abs(across_span) / 2.0, minimum_half_width_m) + zone.position_sd_m
        in_plane = float(np.linalg.norm(span - across_span * normal)) / 2.0
        near = np.all(np.abs(centres - centre) <= reach + in_plane + 3.0 * width, axis=1)
        offset = centres[near] - centre
        across = offset @ normal
        along = np.linalg.norm(offset - np.outer(across, normal), axis=1)
        value = np.exp(-0.5 * (across / width) ** 2) * wendland(
            np.maximum(along - in_plane, 0.0), reach
        )
        support[near] = np.maximum(support[near], value)
    return support


def test_a_zone_confined_to_its_own_box_supports_exactly_what_a_whole_grid_mask_gave():
    # UTM-sized coordinates, where single precision rounds a northing to the nearest half metre.
    grid = VoxelGrid(origin=(601_003.0, 5_449_700.5, 880.0), cell=10.0, shape=(14, 11, 8))
    e, n, z = grid.origin
    zones = [
        _zone(points, group, attitude=attitude, sd=2.5)
        for group, attitude, points in (
            ("T-1", (80.0, 70.0), [(e + 53, n + 45, z + 55), (e + 57, n + 46, z + 50)]),
            # Beside a corner of the grid, across an edge of it, and too far away to reach it.
            ("DH-1", (250.0, 35.0), [(e + 8, n + 6, z + 70), (e + 9, n + 7, z + 40)]),
            ("T-2", (10.0, 88.0), [(e - 6, n + 60, z + 30), (e + 5, n + 61, z + 28)]),
            ("DH-2", (0.0, 45.0), [(e + 900, n + 900, z), (e + 900, n + 900, z - 9)]),
        )
    ]
    reaches = [15.0, 60.0, 400.0]
    source = structural_source(
        "structure",
        grid,
        zones,
        attitudes=np.zeros((0, 2)),
        attitude_sd_deg=0.0,
        reach_m=reaches,
        draws=1,
        reliability=0.5,
        minimum_half_width_m=5.0,
    )
    for index, reach in enumerate(reaches):
        expected = _support_masking_the_whole_grid(grid, zones, reach, 5.0)
        # The two short reaches leave part of the grid outside every zone's box.
        assert expected.any() and (reach > 100 or (expected == 0).any())
        assert np.array_equal(source.layer(index).target, 0.5 * expected), reach


def test_downhole_samples_share_their_mass_between_the_cells_their_draws_reach():
    first, second = 5, 6
    draws = np.array([[first, second, first, second], [first, first, first, first]])
    source = downhole_source(
        "history",
        GRID,
        cell_draws=draws,
        favour=np.array([1.0, 0.0]),
        reliability=np.array([0.8, 0.8]),
    )
    layer = source.layer(0)
    # Cell 5 holds half of sample one and all of sample two: their share-weighted mean.
    assert layer.target[first] == pytest.approx(0.8 * (0.5 * 1.0) / 1.5)
    assert layer.against[first] == pytest.approx(0.8 * (1.0 * 1.0) / 1.5)
    assert layer.target[second] == pytest.approx(0.5 * 0.8)
    assert layer.against[second] == 0.0


def test_each_geophysical_option_reads_its_own_member_where_the_member_is_supported():
    values = np.arange(GRID.count, dtype=float)
    every = np.ones(GRID.count, bool)
    members = [
        GridMember("m1", values, every),
        GridMember("m2", values * 2, np.arange(GRID.count) % 2 == 0),
    ]
    source = geophysical_source(
        "ip", members, threshold_percentiles=(80, 90), reliability=0.8, width_fraction=0.25,
        reading="rank",
    )  # fmt: skip
    reading = source.reading
    assert reading is not None and reading.favours == "higher" and len(reading.options) == 4
    cells = np.array([[3, 4]])
    # Two brackets of the first member, then two of the second, which does not see cell 3.
    assert reading.at(1, cells).tolist() == [[3.0, 4.0]]
    assert np.isnan(reading.at(3, cells)[0, 0]) and reading.at(3, cells)[0, 1] == 8.0
    unread = geophysical_source(
        "ip", members, threshold_percentiles=(80,), reliability=0.8, width_fraction=0.25
    )
    assert unread.reading is None


def test_the_magnetics_read_their_model_under_either_reading_and_favour_either_end():
    source = _magnetic_source({"direct": 0.25, "halo": 0.25, "non_magnetic": 0.5})
    reading = source.reading
    assert reading is not None and reading.favours == "either"
    values = _magnetic_member().values
    cells = np.array([0, 500, 999])
    for index, group in enumerate(source.option_groups or []):
        found = reading.at(index, cells)
        if group == "sulphides with no magnetic expression":
            assert np.isnan(found).all()
        else:
            # A halo option reads the susceptibility its halo was drawn from, as a direct one.
            assert found.tolist() == values[cells].tolist()


def test_the_soil_reading_is_its_column_s_chance_at_every_depth_below_ground():
    ground = np.full((10, 10), 75.0)
    probability = np.full((10, 10), 0.8)
    probability[3, 3] = 0.3
    supported = np.zeros((10, 10), bool)
    supported[2, 2] = supported[3, 3] = True
    source = surface_source(
        "soil", GRID, depth=depth_below_ground(GRID, ground), probability=probability,
        supported=supported, reliability=0.5, decay_lengths_m=(0, 50),
    )  # fmt: skip
    reading = source.reading
    assert reading is not None and reading.favours == "higher"
    # The cell centred at 75 m is not below the 75 m ground; column (4, 4) has no estimate.
    cells = np.ravel_multi_index(([2, 2, 2, 3, 4], [2, 2, 2, 3, 4], [0, 6, 7, 3, 3]), GRID.shape)
    for option in (0, 1):
        found = reading.at(option, cells)
        assert found[[0, 1, 3]] == pytest.approx([0.8, 0.8, 0.3])
        assert np.isnan(found[[2, 4]]).all()


def test_the_structure_reads_the_distance_to_the_nearest_zone_s_plane_out_to_its_reach():
    zone = _zone([(53, 55, 55), (57, 55, 55)], "trench K-1", attitude=NORTH_SOUTH_VERTICAL)
    source = structural_source(
        "structure", GRID, [zone], attitudes=np.zeros((0, 2)), attitude_sd_deg=0.0,
        reach_m=[30.0], draws=1, reliability=0.5, minimum_half_width_m=5.0,
    )  # fmt: skip
    reading = source.reading
    assert reading is not None and reading.favours == "lower"
    # The plane runs north through (55, 55, 55): a cell on it, one 10 m across it, one 20 m
    # along it (within the 30 m reach) and one 40 m along it (10 m beyond the reach).
    cells = np.ravel_multi_index(([5, 6, 5, 5], [5, 5, 7, 9], [5, 5, 5, 5]), GRID.shape)
    assert reading.at(0, cells) == pytest.approx([0.0, 10.0, 0.0, 10.0])
