"""The IP source's competing readings (``targets.sources.ip.hypothesis_prior``): chargeable
ground at the target, beside it, or nowhere, tied to the catalogue's IP levels so that a drill
calculation surveyed by IP alone can link its realisations to the deposit models."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation.deposit_type_link import (
    DepositTypeLink,
    LinkedSource,
    linked_types,
)
from mining_pipeline.core.interpretation.evidence_sources import (
    IP_GROUPS,
    IP_READING,
    calibrated_sources,
    fixed_sources,
    ip_groups,
    ip_hypothesis_prior,
)
from mining_pipeline.core.interpretation.target_sources import (
    GridMember,
    geophysical_source,
    halo_values,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.engine.workflows.drill_deposit_link import _check_linked_sources

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(10, 10, 10))
#: The catalogue's IP levels each reading stands for. The drill calculation reads no
#: resistivity, so chargeable ground at the target stands for both chargeable levels.
LEVELS = {
    IP_GROUPS["direct"]: ("chargeable_conductive", "chargeable_resistive"),
    IP_GROUPS["adjacent"]: ("adjacent_chargeable",),
    IP_GROUPS["not_chargeable"]: ("not_chargeable",),
}
ADJACENT = {"high_percentile": 90.0, "low_percentile": 90.0, "distance_m": 15.0, "basis": "test"}
IP_SPEC = {
    "reliability": 0.4,
    "threshold_percentiles": [85.0, 90.0, 95.0],
    "width_fraction": 0.25,
}


def _cell(i, j, k) -> int:
    return int(np.ravel_multi_index((i, j, k), GRID.shape))


def _ranks(chargeable_rank=0.95, background=0.5):
    """Within-line ranks over the whole grid: a chargeable block in ground ranked at the median,
    one weakly chargeable cell in a corner. Fewer than a tenth of the cells rank above the
    background, so the cells' own 90th percentile is the background, not the rank 0.9."""

    values = np.full(GRID.shape, background)
    values[4:6, 4:6, 4:6] = chargeable_rank
    values[0, 0, 0] = 0.85
    return values.ravel()


def _members():
    supported = np.ones(GRID.count, bool)
    return [
        GridMember("ip-a", _ranks(), supported),
        GridMember("ip-b", _ranks(chargeable_rank=0.92, background=0.4), supported),
    ]


def _ip(spec, members=None, weights=None):
    (source,) = fixed_sources(
        {"ip": spec, "magnetics": None},
        GRID,
        depth=np.ones(GRID.count),
        geophysics={
            "ip": {"members": members or _members(), "member_weights": weights},
            "magnetics": {"members": {"scalar": [], "mvi": []}},
        },
        surface={"results": {}},
    )
    return source


def _layers_equal(one, other, *, exact=True):
    assert one.option_labels == other.option_labels
    if exact:
        assert np.array_equal(one.option_weights, other.option_weights)
    else:
        assert one.option_weights == pytest.approx(other.option_weights)
    for index in range(len(other.options)):
        assert np.array_equal(one.layer(index).target, other.layer(index).target)
        assert np.array_equal(one.layer(index).against, other.layer(index).against)


def test_without_a_hypothesis_prior_the_ip_source_is_built_as_before():
    members, weights = _members(), [0.75, 0.25]
    built = _ip(IP_SPEC, members, weights)
    before = geophysical_source(
        "ip",
        members,
        threshold_percentiles=[85.0, 90.0, 95.0],
        reliability=0.4,
        width_fraction=0.25,
        ranked=True,
        member_weights=weights,
        reading=IP_READING,
    )
    _layers_equal(built, before)
    assert built.option_groups is None
    assert built.reading is not None and before.reading is not None
    assert (built.reading.description, built.reading.favours) == (IP_READING, "higher")
    cells = np.arange(GRID.count)
    for index in range(len(before.options)):
        assert np.array_equal(built.reading.at(index, cells), before.reading.at(index, cells))
    # The processing standard's absence share discounts the mass against, as before.
    assert built.against_scale == pytest.approx(0.5)


def test_the_ip_readings_are_groups_of_options_with_their_shares_of_the_prior():
    prior = {"direct": 0.5, "adjacent": 0.3, "not_chargeable": 0.2}
    weights = [0.75, 0.25]
    built = _ip({**IP_SPEC, "hypothesis_prior": prior, "adjacent": ADJACENT}, weights=weights)
    direct = [f"ip-{m}@P{q}" for m in "ab" for q in (85, 90, 95)]
    assert built.option_labels == [*direct, "ip-a:adjacent", "ip-b:adjacent", "not-chargeable"]
    assert built.option_groups == (
        [IP_GROUPS["direct"]] * 6 + [IP_GROUPS["adjacent"]] * 2 + [IP_GROUPS["not_chargeable"]]
    )
    # Each reading takes its share, which its options divide by the members' own weights.
    expected = [0.5 * 0.75 / 3] * 3 + [0.5 * 0.25 / 3] * 3 + [0.3 * 0.75, 0.3 * 0.25, 0.2]
    assert built.option_weights == pytest.approx(expected)
    # The direct reading's options are those of the source without the prior.
    plain = _ip(IP_SPEC, weights=weights)
    for index in range(6):
        assert np.array_equal(built.layer(index).target, plain.layer(index).target)
    # The not-chargeable reading commits nothing and reads nothing anywhere.
    silent = built.layer(8)
    assert not silent.target.any() and not silent.against.any()
    assert built.reading is not None and built.reading.options[8] is None
    # Read high in the direct reading and low beside chargeable ground, the source favours
    # either end, and an adjacent option reads its member's ranks.
    assert built.reading.favours == "either"
    cells = np.array([_cell(3, 4, 4), _cell(5, 5, 5)])
    assert built.reading.at(7, cells) == pytest.approx([0.4, 0.92])
    assert ip_groups(prior) == tuple(IP_GROUPS.values())


def test_the_adjacent_reading_marks_ground_below_the_rank_beside_ranks_above_it():
    built = _ip(
        {**IP_SPEC, "hypothesis_prior": {"direct": 0.5, "adjacent": 0.5}, "adjacent": ADJACENT}
    )
    layer = built.layer(built.option_labels.index("ip-a:adjacent"))
    beside, diagonal, farther = _cell(3, 4, 4), _cell(3, 3, 4), _cell(2, 4, 4)
    inside, corner, quiet = _cell(5, 5, 5), _cell(0, 0, 0), _cell(0, 9, 9)
    # Within 15 m of the chargeable block (10 m, and 14.1 m diagonally) the whole reliability
    # is committed to the target; 20 m away, inside the block, and in the corner cell ranked
    # 0.85, far from any rank of 0.9, it is committed against.
    assert layer.target[[beside, diagonal]] == pytest.approx([0.4, 0.4])
    assert layer.against[[beside, diagonal]] == pytest.approx([0.0, 0.0])
    for cell in (farther, inside, corner, quiet):
        assert (layer.target[cell], layer.against[cell]) == pytest.approx((0.0, 0.4))
    # The groups have no not-chargeable reading at a share of zero.
    assert IP_GROUPS["not_chargeable"] not in (built.option_groups or [])


def test_a_ranked_members_percentile_is_its_rank_and_the_distance_is_in_metres():
    member = _members()[0]

    def indicator(*, ranked: bool, distance_m: float = 15.0):
        found = halo_values(
            member,
            GRID,
            high_percentile=90.0,
            low_percentile=90.0,
            distance_m=distance_m,
            ranked=ranked,
            label="adjacent",
        )
        assert found.label == "ip-a:adjacent"
        return found.values

    ranked = indicator(ranked=True)
    # The rank 0.9 itself: only the chargeable block is high, and quiet ground far from it is
    # not beside chargeable ground.
    assert ranked[_cell(3, 4, 4)] == 1.0 and ranked[_cell(0, 9, 9)] == 0.0
    # Pooled over the cells, the 90th percentile is the background rank, so the weakly
    # chargeable corner cell is high and the quiet ground beside it lies beside chargeable
    # ground. The background itself is not high: a high stands above the low level (DRL-04).
    pooled = indicator(ranked=False)
    assert pooled[_cell(1, 0, 0)] == 1.0 and ranked[_cell(1, 0, 0)] == 0.0
    assert pooled[_cell(0, 9, 9)] == 0.0
    # 20 m from the block lies beside it at 25 m, not at 15 m.
    assert ranked[_cell(2, 4, 4)] == 0.0
    assert indicator(ranked=True, distance_m=25.0)[_cell(2, 4, 4)] == 1.0


def test_an_adjacent_option_weighs_its_member_and_each_cell_as_the_direct_reading_does():
    information = np.full(GRID.count, 0.5)
    members = [GridMember("ip-a", _ranks(), np.ones(GRID.count, bool), weight=information)]
    built = _ip(
        {**IP_SPEC, "hypothesis_prior": {"direct": 0.6, "adjacent": 0.4}, "adjacent": ADJACENT},
        members,
    )
    layer = built.layer(built.option_labels.index("ip-a:adjacent"))
    assert layer.target[_cell(3, 4, 4)] == pytest.approx(0.4 * 0.5)
    assert layer.against[_cell(0, 9, 9)] == pytest.approx(0.4 * 0.5)
    # Without member weights the members share the reading's prior equally.
    equal = _ip(
        {**IP_SPEC, "hypothesis_prior": {"direct": 0.6, "adjacent": 0.4}, "adjacent": ADJACENT}
    )
    assert equal.option_weights[-2:] == pytest.approx([0.2, 0.2])


def test_a_reading_at_a_share_of_zero_adds_no_option_and_needs_no_settings():
    only_direct = _ip({**IP_SPEC, "hypothesis_prior": {"direct": 1.0}})
    assert set(only_direct.option_groups or []) == {IP_GROUPS["direct"]}
    _layers_equal(only_direct, _ip(IP_SPEC), exact=False)
    silent = _ip({**IP_SPEC, "hypothesis_prior": {"direct": 0.7, "not_chargeable": 0.3}})
    assert silent.option_groups == [IP_GROUPS["direct"]] * 6 + [IP_GROUPS["not_chargeable"]]
    assert silent.option_labels[-1] == "not-chargeable"
    assert ip_groups({"direct": 0.7, "not_chargeable": 0.3}) == (
        IP_GROUPS["direct"],
        IP_GROUPS["not_chargeable"],
    )
    with pytest.raises(ValueError, match="targets.sources.ip.adjacent must declare"):
        _ip({**IP_SPEC, "hypothesis_prior": {"direct": 0.5, "adjacent": 0.5}})


@pytest.mark.parametrize(
    ("prior", "match"),
    [
        ({"direct": 0.5, "adjacent": 0.25}, "sum to one"),
        ({"direct": 0.5, "halo": 0.5}, r"names \['halo'\]"),
        ({"adjacent": 0.5, "not_chargeable": 0.5}, r"must declare \['direct'\]"),
        ({"direct": 1.25, "adjacent": -0.25}, "finite and nonnegative"),
        ({"direct": float("nan"), "adjacent": 0.5}, "finite and nonnegative"),
    ],
)
def test_ip_hypothesis_priors_are_refused_unless_they_sum_to_one(prior, match):
    with pytest.raises(ValueError, match=match):
        ip_hypothesis_prior(prior)


def test_undeclared_ip_readings_take_no_share():
    assert ip_hypothesis_prior({"direct": 1.0}) == {
        "direct": 1.0,
        "adjacent": 0.0,
        "not_chargeable": 0.0,
    }
    assert ip_groups({"direct": 1.0}) == (IP_GROUPS["direct"],)


def test_a_linked_ip_source_must_weigh_the_readings_its_groups_name():
    def block(groups):
        return SimpleNamespace(sources={"ip": LinkedSource(kind="ip", groups=groups, basis="test")})

    prior = {"direct": 0.5, "adjacent": 0.3, "not_chargeable": 0.2}
    _check_linked_sources(block(LEVELS), {"ip": {"hypothesis_prior": prior}})
    # A prior without the adjacent reading gives the source no group for its level.
    with pytest.raises(ValueError, match="under its hypothesis_prior the ip source has"):
        _check_linked_sources(
            block(LEVELS), {"ip": {"hypothesis_prior": {"direct": 0.8, "not_chargeable": 0.2}}}
        )
    # Without a prior the IP source reads chargeability one way and has no groups.
    with pytest.raises(ValueError, match="declares no hypothesis_prior"):
        _check_linked_sources(block(LEVELS), {"ip": IP_SPEC})
    with pytest.raises(ValueError, match="targets.sources does not declare"):
        _check_linked_sources(block(LEVELS), {"ip": None, "magnetics": None})


def _licence(tmp_path):
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from tests.helpers import deposit_runs
    from tests.test_deposit_value import PRIORS

    return load_licence(deposit_runs.licence(tmp_path, PRIORS))


WEIGHTS = {"porphyry_cu_mo": 0.5, "polymetallic_vein": 0.3, "intrusion_related_gold": 0.2}


def _link(compiled):
    block = DepositTypeLink.model_validate(
        {
            "hypotheses": "licence.json",
            "hypotheses_run": "hypotheses",
            "value_run": "value",
            "target": {"kind": "area", "name": "area"},
            "include_barren": False,
            "sources": {"ip": {"kind": "ip", "groups": LEVELS, "basis": "test"}},
            "economics": "off",
            "basis": "test",
        }
    )
    return linked_types(block, compiled, WEIGHTS, {}, hypotheses_run="hypotheses", value_run=None)


def test_each_deposit_type_draws_the_ip_readings_by_its_catalogue_row(tmp_path):
    compiled = _licence(tmp_path)
    rows = compiled.model.likelihoods["ip"]
    link = _link(compiled)
    types = link.types
    assert types.names == tuple(WEIGHTS)
    for k, kind in enumerate(types.names):
        for group, levels in LEVELS.items():
            assert types.linked["ip"][group][k] == pytest.approx(
                sum(rows[kind][level] for level in levels)
            )
    # Each type's realisations meet each reading as often as its row gives it, and within a
    # reading the options as often as the source's own weights give them.
    built = _ip(
        {
            **IP_SPEC,
            "hypothesis_prior": {"direct": 0.5, "adjacent": 0.3, "not_chargeable": 0.2},
            "adjacent": ADJACENT,
        },
        weights=[0.75, 0.25],
    )
    count = 20_000
    kinds, draws = types.draw([built], count, np.random.default_rng(4))
    groups = np.asarray(built.option_groups, dtype=object)[draws["ip"]]
    labels = np.asarray(built.option_labels, dtype=object)[draws["ip"]]
    for k in range(len(types.names)):
        mine = kinds == k
        for group in LEVELS:
            share = float((groups[mine] == group).mean())
            assert share == pytest.approx(types.linked["ip"][group][k], abs=3.0 / mine.sum())
    beside = groups == IP_GROUPS["adjacent"]
    assert (labels[beside] == "ip-a:adjacent").mean() == pytest.approx(0.75, abs=0.02)
    record = link.record()["sources"]["ip"]
    assert record["kind"] == "ip" and set(record["marginal"]) == set(LEVELS)


def test_the_hold_out_refits_skill_tables_and_realisations_read_the_merged_ip_source(tmp_path):
    from mining_pipeline.core.drilling.source_skill import source_evidence, source_skill
    from mining_pipeline.core.interpretation.target_model import SourceModel, build_realisations
    from mining_pipeline.core.interpretation.volume_stack import BeliefLayer

    spec = {
        **IP_SPEC,
        "fit_prior_count": 5.0,
        "hypothesis_prior": {"direct": 0.5, "adjacent": 0.3, "not_chargeable": 0.2},
        "adjacent": ADJACENT,
    }
    built = _ip(spec, weights=[0.75, 0.25])
    # Two holes: one mineralised interval in the chargeable block and one beside it, two
    # barren ones in quiet ground.
    intervals = pd.DataFrame(
        {"hole_id": ["A", "A", "B", "B"], "mineralised": [True, True, False, False]}
    )
    cells = np.array(
        [[_cell(5, 5, 5)] * 2, [_cell(3, 4, 4)] * 2, [_cell(0, 9, 9)] * 2, [_cell(9, 0, 5)] * 2]
    )
    (fitted,), fits, absence_fits = calibrated_sources([built], {"ip": spec}, intervals, cells)
    assert [fit.source for fit in fits] == ["ip"] == [fit.source for fit in absence_fits]
    assert fitted.option_groups == built.option_groups
    assert fitted.option_labels == built.option_labels
    assert fitted.reading is built.reading
    assert fitted.scale == pytest.approx(fits[0].fitted / 0.4)
    assert fitted.against_scale == pytest.approx(absence_fits[0].fitted / 0.4)
    # The realisations draw the readings by deposit type, and name each realisation's reading.
    types = _link(_licence(tmp_path)).types
    empty = np.zeros(GRID.count)
    geology = SourceModel(
        "geology", [BeliefLayer("g", "geology", "volume", empty, empty)], np.ones(1), ["g"]
    )
    model = build_realisations(
        GRID,
        below_ground=np.ones(GRID.count, bool),
        geology=geology,
        classes=np.zeros((1, GRID.count), dtype=np.int8),
        class_names=["rock"],
        sources=[fitted],
        count=300,
        belief_threshold=0.45,
        rng=np.random.default_rng(5),
        deposit_types=types,
    )
    assert all(name.startswith("deposit type=") and "; ip=" in name for name in model.group_names)
    # Each interval's evidence and reading, and the IP ranked alone on them.
    found = source_evidence(model, [fitted], cells.T, outside_commits_nothing=False)
    assert np.isfinite(found["ip_reading"]).all()
    skill = source_skill(
        found,
        intervals.mineralised.to_numpy(bool),
        intervals.hole_id,
        {"ip": fitted.reading},
        draws=20,
        seed=1,
    )
    row = skill.table.set_index("source").loc["ip"]
    assert row["reading_favours"] == "either" and row["reading_ranks_first"] == "higher"
