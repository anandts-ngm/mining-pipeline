"""A drill calculation weighs each geophysical cell's evidence by how far the readings constrain
it: the information ``1 - ratio^2`` from the inversion's linearised posterior."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation.ip_members import ip_section_members
from mining_pipeline.core.interpretation.magnetic_members import magnetic_members
from mining_pipeline.core.interpretation.posterior_weight import (
    IGNORED,
    UNVERIFIED,
    cell_information,
    estimate_check,
    information_record,
    posterior_brief,
    posterior_note,
    posterior_reading,
    posterior_summary,
    read_posterior,
)
from mining_pipeline.core.interpretation.section_cells import CHARGEABILITY_AT_BOUND
from mining_pipeline.core.interpretation.target_sources import (
    GridMember,
    geophysical_source,
    halo_values,
    indicator_source,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.core.ip.results import POSTERIOR_RATIO_CHARGEABILITY
from tests.helpers.ip import ELIGIBLE_SUPPORT

RATIO = POSTERIOR_RATIO_CHARGEABILITY
ALONG = np.arange(5.0, 100.0, 10.0)
LINE_GRID = VoxelGrid(origin=(0.0, 0.0, -10.0), cell=10.0, shape=(10, 1, 1))


def test_the_information_is_the_share_of_the_prior_variance_the_readings_remove():
    ratio = [0.0, -0.0, 0.5, 0.8, 1.0, 1.02, np.nan]
    # A ratio past one is the estimate's own error; a cell without a ratio (held at a bound by
    # the base fit) is read on its depth of investigation alone.
    expected = [1.0, 1.0, 0.75, 0.36, 0.0, 0.0, 1.0]
    assert cell_information(ratio) == pytest.approx(expected)


@pytest.mark.parametrize("impossible", [-1.0, -0.01, np.inf, -np.inf])
def test_an_impossible_ratio_is_refused_never_read_as_full_information(impossible):
    """NUM-04: a standard deviation over another is never negative or infinite; such a value is
    a lost or corrupted field, and clipping it gave the cell the most information there is."""

    with pytest.raises(ValueError, match="ratio"):
        cell_information([0.5, impossible, np.nan])


def test_cells_without_a_ratio_are_said_to_be_read_on_their_depth_of_investigation_alone():
    record = information_record(RATIO, [0.5, np.nan, np.nan], [True, True, False])

    assert record["supported_cells_without_posterior"] == 1
    assert "depth of investigation alone" in record["without_posterior"]
    assert "not measured" in record["without_posterior"]
    assert record["information_on_supported_cells"]["max"] == pytest.approx(0.75)
    assert "without_posterior" not in information_record(RATIO, [0.5, 0.2], [True, True])


def test_a_posterior_whose_check_did_not_converge_is_read_as_recorded_and_said_unverified():
    """NUM-03: a check whose reference solves stopped short verifies nothing, and the run's
    record and note must say so beside the weight it still applies."""

    failed = {"check": {"cells": 16, "solves": {"unconverged": 16}}}
    settled = {"check": {"cells": 16, "solves": {"unconverged": 0}}}
    unverified = information_record(RATIO, [0.5], [True], estimate=failed)
    verified = information_record(RATIO, [0.5], [True], estimate=settled)
    unknown = information_record(RATIO, [0.5], [True])

    assert unverified["verification"]["verified"] is False
    assert "16 of 16" in unverified["verification"]["status"]
    assert verified["verification"]["verified"] is True
    assert unknown["verification"]["verified"] is False
    recorded = {"linearised_posterior": {"ip": {"field": RATIO, "estimate": failed}}}
    assert estimate_check(recorded, "ip") == failed
    assert estimate_check({}, "ip") is None
    lines = [
        {"line_id": "L1", "posterior": unverified},
        {"line_id": "L2", "posterior": verified},
    ]
    summary = posterior_summary("information", lines, [])
    assert summary["unverified"] == ["L1"]
    assert "L1" in posterior_note(summary) and "not verified" in posterior_note(summary)
    assert "not verified" not in posterior_note(posterior_summary("information", lines[1:], []))


def test_a_missing_ratio_is_read_only_where_its_fit_held_the_cell_at_a_bound():
    """NUM-04: of the review's ratios [0.2, missing, 1] the missing one is explained only where
    the model marks the cell held at a bound; otherwise the field is lost and refused rather
    than read as full information. A held cell is read on its depth of investigation alone
    under the method of record (0.96, 1, 0) and gives no information under abstain (0.96, 0, 0),
    the alternative the review asked to compare; the record counts each reason."""

    from mining_pipeline.core.interpretation.posterior_weight import (
        POSTERIOR_UNKNOWN,
        missing_ratios,
    )

    assert POSTERIOR_UNKNOWN == ("doi_only", "abstain")
    ratio, supported = np.array([0.2, np.nan, 1.0, np.nan]), np.array([True, True, True, False])
    held = np.array([False, True, False, False])
    settled = {"check": {"cells": 16, "solves": {"unconverged": 0}}}
    with pytest.raises(ValueError, match="lost or corrupted"):
        read_posterior("information", RATIO, ratio, supported, settled)
    with pytest.raises(ValueError, match="lost or corrupted"):
        read_posterior("information", RATIO, ratio, supported, settled, held=~held)
    found = missing_ratios(ratio, supported, held)
    assert found["held_at_bound"].tolist() == [False, True, False, False]
    assert not found["unexplained"].any()
    record_of, record = read_posterior("information", RATIO, ratio, supported, settled, held=held)
    abstained, abstain = read_posterior(
        "information", RATIO, ratio, supported, settled, held=held, unknown="abstain"
    )
    assert record_of is not None and abstained is not None
    assert record_of[:3] == pytest.approx([0.96, 1.0, 0.0])
    assert abstained[:3] == pytest.approx([0.96, 0.0, 0.0])
    assert record["supported_cells_without_posterior_by_reason"] == {
        "held_at_bound": 1,
        "unexplained": 0,
    }
    assert record["unknown"] == "doi_only" and abstain["unknown"] == "abstain"
    assert "depth of investigation alone" in record["without_posterior"]
    assert "commit nothing" in abstain["without_posterior"]
    with pytest.raises(ValueError, match="unknown"):
        cell_information(ratio, "zero")


def test_under_abstain_an_unverified_posterior_commits_nothing_rather_than_everything():
    """NUM-03: verified_information sets an unverified model's estimate aside; read on its
    depth of investigation alone (the method of record's reading of a cell without
    information) its cells commit the source's whole reliability, more than any measured
    information allows, for the target and against it alike. Under abstain they commit
    nothing, and the summary and note say which."""

    from mining_pipeline.core.interpretation.posterior_weight import (
        UNVERIFIED_ABSTAINS,
        posterior_unknown_reading,
    )

    assert posterior_unknown_reading({}) == "doi_only"
    assert posterior_unknown_reading({"posterior_unknown": "abstain"}) == "abstain"
    with pytest.raises(ValueError, match="posterior_unknown"):
        posterior_unknown_reading({"posterior_unknown": "zero"})
    ratio, supported = np.array([0.5, 0.9]), np.array([True, True])
    failed = {"check": {"cells": 16, "solves": {"unconverged": 16}}}
    full, record = read_posterior("verified_information", RATIO, ratio, supported, failed)
    none, aside = read_posterior(
        "verified_information", RATIO, ratio, supported, failed, unknown="abstain"
    )
    assert full is None and record["reason"] == UNVERIFIED
    assert none == pytest.approx([0.0, 0.0]) and aside["reason"] == UNVERIFIED_ABSTAINS
    values = np.array([0.0, 10.0])
    masses = []
    for weight in (None, cell_information(ratio), none):
        layer = geophysical_source(
            "IP",
            [GridMember("m", values, supported, weight=weight)],
            threshold_percentiles=[50.0],
            reliability=0.6,
            width_fraction=0.25,
        ).layer(0)
        masses.append((layer.target.sum(), layer.against.sum()))
    (full_for, full_against), (measured_for, measured_against), (no_for, no_against) = masses
    assert full_for > measured_for > 0 and full_against > measured_against > 0
    assert no_for == no_against == 0.0
    summary = posterior_summary(
        "verified_information", [{"line_id": "L1", "posterior": aside}], [], None, "abstain"
    )
    assert summary["unknown"] == "abstain" and summary["unverified_set_aside"] == ["L1"]
    note = posterior_note(summary)
    assert "commits anything from its value" in note and "abstain" in note


def test_a_section_explains_a_missing_ratio_by_its_chargeability_bound_mark():
    from mining_pipeline.core.interpretation.geophysical_members import _line_posterior

    supports = [np.array([True, True, True])]
    model = {RATIO: np.array([0.5, np.nan, 0.2])}
    with pytest.raises(ValueError, match="lost or corrupted"):
        _line_posterior(model, supports, "information")
    marked = {**model, CHARGEABILITY_AT_BOUND: np.array([0.0, 1.0, 0.0])}
    information, record = _line_posterior(marked, supports, "information")
    assert information == pytest.approx([0.75, 1.0, 0.96])
    held, _ = _line_posterior(marked, supports, "information", unknown="abstain")
    assert held == pytest.approx([0.75, 0.0, 0.96])
    assert record["supported_cells_without_posterior_by_reason"]["held_at_bound"] == 1


def test_a_specification_reads_the_posterior_unless_it_says_to_ignore_it():
    assert posterior_reading({}) == "information"
    assert posterior_reading({"posterior": "ignore"}) == "ignore"
    assert posterior_reading({"posterior": "verified_information"}) == "verified_information"
    with pytest.raises(ValueError, match="geophysics.posterior"):
        posterior_reading({"posterior": "standard_deviation"})


def test_verified_information_reads_only_a_posterior_its_own_check_verified():
    """NUM-03 (a), built off by default: under verified_information a posterior whose check's
    reference solves stopped short, or that recorded no check, weighs nothing and its model is
    read on its depth of investigation alone; a verified one is read as under information."""

    ratio, supported = np.array([0.5, 0.9, np.nan]), np.array([True, True, False])
    failed = {"check": {"cells": 16, "solves": {"unconverged": 16}}}
    settled = {"check": {"cells": 16, "solves": {"unconverged": 0}}}
    for estimate in (failed, None):
        information, record = read_posterior(
            "verified_information", RATIO, ratio, supported, estimate
        )
        assert information is None
        assert record["read"] is False and record["reason"] == UNVERIFIED
        assert record["verification"]["verified"] is False
    for reading in ("information", "verified_information"):
        information, record = read_posterior(reading, RATIO, ratio, supported, settled)
        assert information == pytest.approx(cell_information(ratio))
        assert record == information_record(RATIO, ratio, supported, settled)
    # The method of record reads the unverified posterior as recorded.
    information, record = read_posterior("information", RATIO, ratio, supported, failed)
    assert information == pytest.approx(cell_information(ratio)) and record["read"] is True
    lines = [
        {
            "line_id": "L1",
            "posterior": read_posterior("verified_information", RATIO, ratio, supported, failed)[1],
        },
        {
            "line_id": "L2",
            "posterior": read_posterior("verified_information", RATIO, ratio, supported, settled)[
                1
            ],
        },
        {
            "line_id": "L3",
            "posterior": read_posterior("verified_information", RATIO, None, supported)[1],
        },
    ]
    summary = posterior_summary("verified_information", lines, [])
    assert summary["unverified"] == [] and summary["unverified_set_aside"] == ["L1"]
    assert summary["ip_lines"] == {"read": ["L2"], "not_read": ["L1", "L3"]}
    assert posterior_brief(summary) == (
        "verified information: IP lines 1 of 3, magnetic models 0 of 0"
    )
    note = posterior_note(summary)
    assert "L3 have none" in note and "L1 have none" not in note
    assert "posteriors of L1 are not verified" in note and "verified_information" in note
    # The default record carries no set-aside list, so its runs' records are unchanged.
    assert "unverified_set_aside" not in posterior_summary("information", lines, [])
    alone = posterior_note(posterior_summary("verified_information", lines[:1], []))
    assert "carries a verified posterior" in alone and "L1" in alone


def test_an_unverified_section_is_read_exactly_as_one_without_a_posterior(tmp_path):
    chargeability = np.arange(1.0, 11.0)
    folders = {name: tmp_path / name for name in ("failed", "settled", "none")}
    for folder in folders.values():
        folder.mkdir()
    ratio = np.full(10, 0.7)
    _write_line(
        folders["failed"],
        "L1",
        5.0,
        chargeability,
        ratio=ratio,
        unseen=(45.0,),
        check={"cells": 16, "solves": {"unconverged": 16}},
    )
    _write_line(
        folders["settled"],
        "L1",
        5.0,
        chargeability,
        ratio=ratio,
        unseen=(45.0,),
        check={"cells": 16, "solves": {"unconverged": 0}},
    )
    _write_line(folders["none"], "L1", 5.0, chargeability, unseen=(45.0,))

    def read(name, posterior):
        return _sections(folders[name], ["L1_Model_v01.parquet"], posterior=posterior)

    plain = _masses(read("none", "information")["members"])
    set_aside = read("failed", "verified_information")
    assert all(member.weight is None for member in set_aside["members"])
    for masses, wanted in zip(_masses(set_aside["members"]), plain, strict=True):
        assert np.array_equal(masses, wanted)
    (line,) = set_aside["lines"]
    assert line["posterior"]["read"] is False and line["posterior"]["reason"] == UNVERIFIED
    # A verified posterior, and the method of record, weigh the cells as before.
    for name, posterior in (("settled", "verified_information"), ("failed", "information")):
        weighed = read(name, posterior)
        assert all(member.weight == pytest.approx(1.0 - 0.7**2) for member in weighed["members"])
        for masses, wanted in zip(_masses(weighed["members"]), plain, strict=True):
            assert masses == pytest.approx(wanted * (1.0 - 0.7**2))


def _write_line(
    folder, line_id, northing, chargeability, *, ratio=None, unseen=(), check=None, held=None
):
    """One line running east at ``northing``: ten 10 m section cells 5 m below ground, measured
    from end to end, with two accepted members. ``ratio`` is the base fit's chargeability
    posterior ratio per cell, absent where ``None``, and ``check`` its estimate's check as the
    run records it; cells at the ``unseen`` positions lie below the depth of investigation, and
    ``held`` marks the cells the base fit held at a chargeability bound, whose ratio the
    estimate leaves blank."""

    columns = {
        "line_id": line_id,
        "along_m": ALONG,
        "easting": ALONG,
        "northing": northing,
        "elevation_m": -5.0,
        "cell_m": 10.0,
        "in_core": True,
        "doi_ip_index": np.where(np.isin(ALONG, unseen), 0.9, 0.1),
        "doi_dc_index": 0.1,
        "chargeability_mv_v_member_01": chargeability,
        "chargeability_mv_v_member_02": chargeability[::-1],
        "resistivity_ohm_m_member_01": 100.0,
        "resistivity_ohm_m_member_02": 100.0,
    }
    if ratio is not None:
        columns[RATIO] = ratio
    if held is not None:
        columns[CHARGEABILITY_AT_BOUND] = np.asarray(held, dtype=float)
    pd.DataFrame(columns).to_parquet(folder / f"{line_id}_Model_v01.parquet")
    pd.DataFrame(
        {
            "x_a": [0.0],
            "x_m": [100.0],
            "x_b": 99999.99,
            "x_n": 99999.99,
            "remote_b": True,
            "remote_n": True,
            "use_ip": [True],
        }
    ).to_parquet(folder / f"{line_id}_Data_v01.parquet")
    members = [
        {"accepted": True, "member_field_suffix": suffix} for suffix in ("member_01", "member_02")
    ]
    (folder / f"{line_id}_Metadata_v01.json").write_text(
        json.dumps(
            {
                "dc": {"status": "FIT_TARGET_REACHED"},
                "model_support": ELIGIBLE_SUPPORT,
                "ip": {"status": "FIT_TARGET_REACHED"},
                "sensitivity_ensemble": {"members": members},
                **(
                    {"linearised_posterior": {"ip": {"estimate": {"check": check}}}}
                    if check is not None
                    else {}
                ),
            }
        ),
        encoding="utf-8",
    )


def _sections(folder, patterns, *, grid=LINE_GRID, posterior="information"):
    return ip_section_members(
        {"section_models": patterns, "lateral_support_m": 20.0, "doi_threshold": 0.4},
        grid,
        np.zeros(grid.shape[:2]),
        resolve=lambda pattern: folder / pattern,
        notes=[],
        posterior=posterior,
    )


def _masses(members):
    source = geophysical_source(
        "ip",
        members,
        threshold_percentiles=[40.0, 60.0],
        reliability=0.4,
        width_fraction=0.25,
        ranked=True,
    )
    layers = [source.layer(index) for index in range(len(source.options))]
    return np.stack([layer.target for layer in layers]), np.stack(
        [layer.against for layer in layers]
    )


def test_a_section_cell_commits_its_reliability_times_the_readings_information(tmp_path):
    ratio = np.linspace(0.0, 0.9, 10)
    ratio[3] = np.nan
    _write_line(
        tmp_path, "L1", 5.0, np.arange(1.0, 11.0), ratio=ratio, unseen=(95.0,), held=ALONG == 35.0
    )
    found = _sections(tmp_path, ["L1_Model_v01.parquet"])
    first, second = found["members"]
    information = cell_information(ratio)
    # The base fit's information weighs every member; the cell it held keeps its DOI reading.
    for member in (first, second):
        assert member.weight == pytest.approx(information)
    assert information[3] == 1.0
    target, against = _masses(found["members"])
    # The step is that of the ranks among the cells the DOI admits, as without the posterior:
    # P40 and P60 are 0.4 and 0.6, its width a quarter of their spread.
    supported = ~np.isin(ALONG, (95.0,))
    rank = np.where(supported, (np.arange(10) + 0.5) / 9.0, np.nan)
    rank_second = np.where(supported, (8.5 - np.arange(10)) / 9.0, np.nan)
    for row, (member_rank, threshold) in enumerate(
        (r, t) for r in (rank, rank_second) for t in (0.4, 0.6)
    ):
        favour = 1.0 / (1.0 + np.exp(-(member_rank - threshold) / 0.05))
        expected = np.where(supported, 0.4 * information * favour, 0.0)
        assert target[row] == pytest.approx(expected)
        assert against[row] == pytest.approx(np.where(supported, 0.4 * information, 0.0) - expected)
    # A cell the readings fix commits the whole reliability, one they barely see little of it.
    assert (target + against)[:, 0] == pytest.approx(0.4)
    assert (target + against)[:, 8] == pytest.approx(0.4 * (1.0 - 0.8**2))
    (line,) = found["lines"]
    record = line["posterior"]
    assert record["read"] is True and record["field"] == RATIO
    assert record["supported_cells"] == 9 and record["supported_cells_without_posterior"] == 1
    assert record["supported_cells_without_posterior_by_reason"] == {
        "held_at_bound": 1,
        "unexplained": 0,
    }
    assert record["information_on_supported_cells"]["max"] == pytest.approx(1.0)
    assert record["information_on_supported_cells"]["min"] == pytest.approx(1.0 - 0.8**2)
    assert record["verification"]["status"].startswith("the model's record holds no")


def test_a_section_s_record_says_whether_its_posterior_was_verified(tmp_path):
    check = {"cells": 16, "solves": {"unconverged": 3}}
    _write_line(tmp_path, "L1", 5.0, np.arange(1.0, 11.0), ratio=np.full(10, 0.5), check=check)

    (line,) = _sections(tmp_path, ["L1_Model_v01.parquet"])["lines"]

    assert line["posterior"]["verification"]["verified"] is False
    assert "3 of 16" in line["posterior"]["verification"]["status"]


def test_without_a_posterior_or_ignoring_it_a_section_is_read_exactly_as_before(tmp_path):
    chargeability = np.arange(1.0, 11.0)
    with_ratio, without = tmp_path / "with", tmp_path / "without"
    with_ratio.mkdir()
    without.mkdir()
    _write_line(with_ratio, "L1", 5.0, chargeability, ratio=np.full(10, 0.7), unseen=(45.0,))
    _write_line(without, "L1", 5.0, chargeability, unseen=(45.0,))
    plain = _sections(without, ["L1_Model_v01.parquet"])
    ignored = _sections(with_ratio, ["L1_Model_v01.parquet"], posterior="ignore")
    weighed = _sections(with_ratio, ["L1_Model_v01.parquet"])
    assert all(member.weight is None for member in plain["members"] + ignored["members"])
    # The members as they were before the posterior existed: no weight.
    before = [
        GridMember(member.label, member.values, member.supported, member.bound)
        for member in plain["members"]
    ]
    expected = _masses(before)
    for found in (plain, ignored):
        for masses, wanted in zip(_masses(found["members"]), expected, strict=True):
            assert np.array_equal(masses, wanted)
    # The posterior changes no rank or support, only how much each supported cell commits.
    for member, other in zip(weighed["members"], plain["members"], strict=True):
        assert np.array_equal(member.values, other.values, equal_nan=True)
        assert np.array_equal(member.supported, other.supported)
    weighed_target, _ = _masses(weighed["members"])
    assert weighed_target == pytest.approx(expected[0] * (1.0 - 0.7**2))
    assert plain["lines"][0]["posterior"] == {
        "read": False,
        "reason": f"the model has no {RATIO}: its run did not estimate the linearised posterior",
    }
    assert ignored["lines"][0]["posterior"] == {"read": False, "reason": IGNORED}


def test_a_cell_takes_the_information_of_the_line_it_is_read_from(tmp_path):
    # L1 runs along the grid's first row of cells and L2 beside its third; L1 is the nearer in
    # the second row and L2 in the third, and a cell the nearer line cannot see is read from
    # the other. Only L1 has a posterior, so a cell read from L2 commits as before.
    unseen_first, unseen_second = (45.0, 55.0, 95.0), (75.0, 85.0, 95.0)
    _write_line(
        tmp_path, "L1", 5.0, np.arange(1.0, 11.0), ratio=np.full(10, 0.6), unseen=unseen_first
    )
    _write_line(tmp_path, "L2", 28.0, np.arange(10.0, 0.0, -1.0), unseen=unseen_second)
    grid = VoxelGrid(origin=(0.0, 0.0, -10.0), cell=10.0, shape=(10, 4, 1))
    for patterns in (
        ["L1_Model_v01.parquet", "L2_Model_v01.parquet"],
        ["L2_Model_v01.parquet", "L1_Model_v01.parquet"],
    ):
        found = _sections(tmp_path, patterns, grid=grid)
        sees_first, sees_second = ~np.isin(ALONG, unseen_first), ~np.isin(ALONG, unseen_second)
        from_first = np.column_stack(
            [sees_first, sees_first, sees_first & ~sees_second, np.zeros(10, bool)]
        )
        for member in found["members"]:
            supported = member.supported.reshape(10, 4)
            weight = member.weight.reshape(10, 4)
            expected = np.where(from_first, 1.0 - 0.6**2, 1.0)
            assert weight[supported] == pytest.approx(expected[supported]), patterns
        records = {line["line_id"]: line["posterior"]["read"] for line in found["lines"]}
        assert records == {"L1": True, "L2": False}


def test_ground_a_member_bounds_is_not_weighed():
    from mining_pipeline.core.interpretation.body_detection import BodyBound

    values = np.array([0.1, 0.5, 0.9, np.nan])
    supported = np.array([True, True, True, False])
    bound = BodyBound(
        cells=np.array([3]),
        background=np.array([0.2]),
        estimate=np.array([0.0]),
        information=np.array([4.0]),
    )
    weight = np.array([0.5, 0.25, 1.0, 0.0])
    plain = GridMember("m", values, supported, bound)
    weighed = GridMember("m", values, supported, bound, weight=weight)
    layers = []
    for member in (plain, weighed):
        source = geophysical_source(
            "magnetics",
            [member],
            threshold_percentiles=[50.0],
            reliability=0.3,
            width_fraction=0.25,
        )
        layers.append(source.layer(0))
    assert layers[1].target == pytest.approx(layers[0].target * weight)
    assert layers[1].against[:3] == pytest.approx(layers[0].against[:3] * weight[:3])
    # The body test speaks for the cell the member cannot see, at the whole reliability.
    assert layers[0].against[3] > 0 and layers[1].against[3] == layers[0].against[3]


def test_a_weight_must_hold_one_value_in_zero_to_one_per_cell():
    member = GridMember("m", np.ones(3), np.ones(3, bool), weight=np.array([0.5, 1.5, 1.0]))
    with pytest.raises(ValueError, match="weight must hold one value in"):
        geophysical_source(
            "ip", [member], threshold_percentiles=[50.0], reliability=0.3, width_fraction=0.25
        )


def _magnetic_model(path: Path, *, ratio: np.ndarray | None) -> None:
    """A 4 x 4 x 3 block of 10 m cells under flat ground at 0 m: susceptibility rising to the
    east, two members, every cell inside the sensitivity DOI, and the scalar posterior ratio
    where given."""

    import pyvista as pv

    from mining_pipeline.core.magnetics.model_quality import IN_CORE
    from mining_pipeline.core.magnetics.posterior import SUSCEPTIBILITY_RATIO

    block = pv.ImageData(dimensions=(5, 5, 4), spacing=(10.0,) * 3, origin=(0.0, 0.0, -30.0))
    east = np.asarray(block.cell_centers().points)[:, 0]
    block.cell_data["susceptibility_si"] = 0.001 * east
    block.cell_data["susceptibility_si_member_01"] = 0.001 * east
    block.cell_data["susceptibility_si_member_02"] = 0.002 * east
    block.cell_data["sensitivity_doi_index"] = np.zeros(block.n_cells)
    block.cell_data[IN_CORE] = np.ones(block.n_cells)
    if ratio is not None:
        block.cell_data[SUSCEPTIBILITY_RATIO] = ratio
    block.cast_to_unstructured_grid().save(str(path))


MAGNETIC_GRID = VoxelGrid(origin=(0.0, 0.0, -30.0), cell=10.0, shape=(4, 4, 3))


def _magnetics(path: Path, posterior: str = "information"):
    return magnetic_members(
        {
            "models": [{"pattern": str(path), "quantity": "susceptibility_si", "kind": "scalar"}],
            "maximum_depth_m": 400.0,
            "doi_threshold": 0.2,
        },
        MAGNETIC_GRID,
        np.zeros(MAGNETIC_GRID.shape[:2]),
        resolve=lambda pattern: Path(pattern),
        posterior=posterior,
    )


def test_a_magnetic_model_s_posterior_weighs_its_direct_and_halo_readings(tmp_path):
    from mining_pipeline.core.interpretation.target_model import cell_centres

    # The model's cells in VTK order run east fastest, the grid's up fastest.
    vtk_order = np.linspace(0.0, 0.95, 48)
    _magnetic_model(tmp_path / "with.vtu", ratio=vtk_order)
    _magnetic_model(tmp_path / "without.vtu", ratio=None)
    centres = cell_centres(MAGNETIC_GRID)
    index = (
        np.rint((centres[:, 0] - 5.0) / 10.0)
        + 4 * np.rint((centres[:, 1] - 5.0) / 10.0)
        + 16 * np.rint((centres[:, 2] + 25.0) / 10.0)
    ).astype(int)
    information = 1.0 - vtk_order[index] ** 2
    found = _magnetics(tmp_path / "with.vtu")
    members = found["members"]["scalar"]
    assert [member.label for member in members] == [
        "scalar:susceptibility_si_member_01",
        "scalar:susceptibility_si_member_02",
    ]
    for member in members:
        assert member.supported.all()
        assert member.weight == pytest.approx(information)
    (scope,) = found["scopes"]
    assert scope["posterior"]["read"] and scope["posterior"]["supported_cells"] == 48
    # The direct reading and the halo reading are both weighed cell by cell.
    direct = geophysical_source(
        "magnetics", members, threshold_percentiles=[90.0], reliability=0.3, width_fraction=0.25
    )
    layer = direct.layer(0)
    assert (layer.target + layer.against) == pytest.approx(0.3 * information)
    halo = halo_values(
        members[0], MAGNETIC_GRID, high_percentile=90.0, low_percentile=50.0, distance_m=15.0
    )
    assert halo.weight is members[0].weight
    halo_layer = indicator_source("magnetics", [halo], reliability=0.3).layer(0)
    assert halo_layer.target == pytest.approx(0.3 * information * halo.values)
    assert (halo_layer.target + halo_layer.against) == pytest.approx(0.3 * information)
    # A model without the field, a run that ignores it, or one that reads verified posteriors
    # alone where the scope recorded no check of its estimate, is read as before.
    for path, posterior in (
        (tmp_path / "without.vtu", "information"),
        (tmp_path / "with.vtu", "ignore"),
        (tmp_path / "with.vtu", "verified_information"),
    ):
        plain = _magnetics(path, posterior)
        assert all(member.weight is None for member in plain["members"]["scalar"])
        assert plain["scopes"][0]["posterior"]["read"] is False
        unweighted = indicator_source(
            "magnetics",
            [
                halo_values(
                    member,
                    MAGNETIC_GRID,
                    high_percentile=90.0,
                    low_percentile=50.0,
                    distance_m=15.0,
                )
                for member in plain["members"]["scalar"][:1]
            ],
            reliability=0.3,
        ).layer(0)
        assert np.array_equal(unweighted.target, 0.3 * halo.values)


def test_the_run_records_and_notes_how_the_posterior_was_read():
    lines = [
        {"line_id": "L1", "posterior": {"read": True}},
        {"line_id": "L2", "posterior": {"read": False, "reason": "none"}},
    ]
    scopes = [
        {
            "path": "C:/runs/x/block_A_Scalar_Susceptibility_Model_v01.vtu",
            "posterior": {"read": True},
        }
    ]
    summary = posterior_summary("information", lines, scopes)
    assert summary["ip_lines"] == {"read": ["L1"], "not_read": ["L2"]}
    assert summary["magnetic_models"]["read"] == ["block_A_Scalar_Susceptibility_Model_v01.vtu"]
    assert posterior_brief(summary) == "information: IP lines 1 of 2, magnetic models 1 of 1"
    note = posterior_note(summary)
    assert "IP lines 1 of 2" in note and "L2 have none" in note
    ignored = posterior_summary("ignore", lines, scopes)
    assert ignored["weight"] is None and posterior_brief(ignored) == "ignored"
    assert "ignored" in posterior_note(ignored)
    nothing = posterior_summary("information", lines[1:], [])
    assert "no IP line or magnetic model" in posterior_note(nothing)
    assert posterior_brief({}) == ""


def test_the_geophysics_stage_reads_the_specification_s_choice_and_notes_it(tmp_path):
    from mining_pipeline.engine.workflows.drill_context import Context
    from mining_pipeline.engine.workflows.drill_geophysics import geophysical_members

    _write_line(tmp_path, "L1", 5.0, np.arange(1.0, 11.0), ratio=np.full(10, 0.5))
    geophysics = {
        "ip": {
            "section_models": ["L1_Model_v01.parquet"],
            "lateral_support_m": 20.0,
            "doi_threshold": 0.4,
        },
        "magnetics": {
            "models": [],
            "maximum_depth_m": 400.0,
            "doi_threshold": 0.2,
            "sensitivity_percentile": 25.0,
        },
    }
    for reading, weighed in (("information", True), ("ignore", False)):
        ctx = Context(
            spec={"geophysics": {**geophysics, "posterior": reading}},
            spec_dir=tmp_path,
            output=tmp_path,
            rng=np.random.default_rng(0),
            grid=LINE_GRID,
            ground=np.zeros(LINE_GRID.shape[:2]),
        )
        members = geophysical_members(ctx)
        assert members["posterior"]["reading"] == reading
        assert members["posterior"]["ip_lines"]["read"] == (["L1"] if weighed else [])
        assert all((member.weight is not None) == weighed for member in members["ip"]["members"])
        assert ctx.notes[-1] == posterior_note(members["posterior"])


def test_a_variant_can_ignore_the_posterior_the_standard_reads():
    from mining_pipeline.core.processing_standard import standard_specification
    from mining_pipeline.engine.workflows.drill_context import _with_overrides
    from mining_pipeline.engine.workflows.drill_targeting import variant_rebuilds

    laid = standard_specification("drilling.calculate", {"geophysics": {"magnetics": {}}})
    assert laid["geophysics"]["posterior"] == "information"
    overrides = {"geophysics.posterior": "ignore"}
    assert _with_overrides(laid, overrides)["geophysics"]["posterior"] == "ignore"
    assert variant_rebuilds(overrides) == {"geophysics"}
