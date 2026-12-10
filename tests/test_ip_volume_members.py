"""A drill calculation reads a joint 3-D DC/IP model's cells as further options of its IP source,
under the footprint, depth-of-investigation and bound rules it reads a 2.5-D section by."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation import geophysical_members
from mining_pipeline.core.interpretation.geophysical_members import (
    CHARGEABILITY_AT_BOUND,
    RESISTIVITY_AT_BOUND,
)
from mining_pipeline.core.interpretation.ip_members import (
    ip_members,
    ip_section_members,
    reading_shares,
)
from mining_pipeline.core.interpretation.ip_volume_members import (
    VOLUME_DATA,
    VOLUME_METADATA,
    VOLUME_MODEL,
    ip_volume_members,
    volume_model_patterns,
)
from mining_pipeline.core.interpretation.posterior_weight import (
    cell_information,
    posterior_note,
    posterior_summary,
)
from mining_pipeline.core.interpretation.target_model import cell_centres
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.core.ip.contracts import CHARGEABILITY_GROUP_FIELD
from mining_pipeline.core.ip.results import POSTERIOR_RATIO_CHARGEABILITY
from tests.helpers.ip import ELIGIBLE_SUPPORT

pytest.importorskip("pyvista")

#: Ten columns of 10 m cells east (centres 5 to 95 m), five north (-15 to 25 m), two deep (-15
#: and -5 m below ground at 0), the grid and the joint model sharing their cells.
GRID = VoxelGrid(origin=(0.0, -20.0, -20.0), cell=10.0, shape=(10, 5, 2))
GROUND = np.zeros(GRID.shape[:2])
CENTRES = cell_centres(GRID)
#: Each line's electrodes stand from 20 to 80 m east.
ELECTRODES = (20.0, 40.0, 60.0, 80.0)


def test_the_reader_names_the_joint_model_s_files_and_fields_as_the_inversion_writes_them():
    pytest.importorskip("simpeg")
    from mining_pipeline.core.ip import inversion_3d, volume_bodies

    assert geophysical_members.RESISTIVITY_AT_BOUND == volume_bodies.RESISTIVITY_AT_BOUND
    assert geophysical_members.CHARGEABILITY_AT_BOUND == volume_bodies.CHARGEABILITY_AT_BOUND
    data = f"*{inversion_3d.IP3D_SUFFIX}_Data_v01.parquet"
    assert data == VOLUME_DATA
    source = Path(inversion_3d.__file__).read_text(encoding="utf-8")
    for name in (VOLUME_MODEL, VOLUME_METADATA):
        assert name.replace("IP_3D_", "{IP3D_SCOPE}_") in source


def _chargeability(x, y, z):
    return x + 0.1 * (y + 20.0) + 0.01 * (z + 20.0)


def _readings(line_id: str, northing: float, *, chargeability: bool) -> pd.DataFrame:
    """Pole-dipole readings along a line running east at ``northing``, the remote current
    electrode left out of every footprint."""

    rows = []
    for a, m, n in zip(ELECTRODES[:-2], ELECTRODES[1:-1], ELECTRODES[2:], strict=True):
        rows.append(
            {
                "line_id": line_id,
                "use_ip": chargeability,
                "remote_b": True,
                "remote_n": False,
                **{f"x_{end}": x for end, x in (("a", a), ("b", 99999.99), ("m", m), ("n", n))},
                **{f"e_{end}": x for end, x in (("a", a), ("b", 5000.0), ("m", m), ("n", n))},
                **{f"n_{end}": northing for end in "abmn"},
            }
        )
    return pd.DataFrame(rows)


def _write_volume(
    folder: Path,
    *,
    lines=(("L1", 5.0),),
    resistivity_only=(),
    unseen_ip=(45.0,),
    unseen_dc=(35.0,),
    chargeability_held=((55.0, -5.0),),
    resistivity_held=((65.0, -15.0),),
    ratio=None,
    fits=None,
    ensemble=None,
    member_fields=None,
    support=ELIGIBLE_SUPPORT,
) -> Path:
    """A finished joint 3-D run under ``folder``, its model on the grid's own cells, whose run
    recorded the decision state ``support`` (``None`` for none).

    Chargeability rises east, then north, then up (:func:`_chargeability`). The chargeability
    DOI index is 0.9 in the columns east at ``unseen_ip``, the conductivity's in those at
    ``unseen_dc``, and 0.1 elsewhere. The run marked its fits held at the chargeability ceiling
    in the cells at (east, elevation) ``chargeability_held`` and at a resistivity bound in those
    at ``resistivity_held``. ``ratio`` is a function of the cell centres giving the base fit's
    chargeability posterior ratio, absent where ``None``; ``fits`` one giving the chargeability
    fit of each cell. ``ensemble`` is the run's ensemble record and ``member_fields`` the
    members' fields, by name, as functions of the cell centres.
    """

    import pyvista as pv

    scope = folder / "runs" / "ip-3d" / "phases" / "11" / "scientific" / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    model = pv.ImageData(
        dimensions=(11, 6, 3), spacing=(10.0, 10.0, 10.0), origin=(0.0, -20.0, -20.0)
    ).cast_to_unstructured_grid()
    x, y, z = np.asarray(model.cell_centers().points).T

    def at(places):
        return np.logical_or.reduce(
            [np.zeros(len(x), bool)] + [(x == east) & (z == up) for east, up in places]
        )

    model.cell_data["chargeability_mv_v"] = _chargeability(x, y, z)
    model.cell_data["resistivity_ohm_m"] = np.full(len(x), 100.0)
    model.cell_data["doi_ip_index"] = np.where(np.isin(x, unseen_ip), 0.9, 0.1)
    model.cell_data["doi_dc_index"] = np.where(np.isin(x, unseen_dc), 0.9, 0.1)
    model.cell_data["in_core"] = np.ones(len(x))
    model.cell_data[CHARGEABILITY_AT_BOUND] = at(chargeability_held).astype(float)
    model.cell_data[RESISTIVITY_AT_BOUND] = at(resistivity_held).astype(float)
    if ratio is not None:
        model.cell_data[POSTERIOR_RATIO_CHARGEABILITY] = ratio(x, y, z)
    if fits is not None:
        model.cell_data[CHARGEABILITY_GROUP_FIELD] = fits(x, y, z)
    for name, values in (member_fields or {}).items():
        model.cell_data[name] = values(x, y, z)
    path = scope / VOLUME_MODEL
    model.save(str(path))
    pd.concat(
        [
            _readings(line_id, northing, chargeability=line_id not in resistivity_only)
            for line_id, northing in lines
        ],
        ignore_index=True,
    ).to_parquet(scope / "XV_Licence_Phase11_IP_Inversion_3D_Data_v01.parquet")
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "dc": {"status": "FIT_TARGET_REACHED"},
                "ip": {"status": "FIT_TARGET_REACHED"},
                **({"model_support": support} if support is not None else {}),
                "depth_of_investigation": {"basis": {"dc": "sensitivity", "ip": "reference_pair"}},
                "sensitivity_ensemble": ensemble,
                **({"resistivity_only_lines": list(resistivity_only)} if resistivity_only else {}),
            }
        ),
        encoding="utf-8",
    )
    return path


def _spec(*volumes: Path, **changes):
    return {
        "section_models": [],
        "lateral_support_m": 10.0,
        "doi_threshold": 0.4,
        "volume_models": [str(path) for path in volumes],
        **changes,
    }


def _read(spec, *, posterior="information"):
    notes: list[str] = []
    found = ip_volume_members(
        spec, GRID, GROUND, resolve=lambda pattern: Path(pattern), notes=notes, posterior=posterior
    )
    return found, notes


def _cells(*, east, north, up=(-15.0, -5.0)) -> np.ndarray:
    x, y, z = CENTRES.T
    return np.isin(x, east) & np.isin(y, north) & np.isin(z, up)


def test_a_joint_model_cell_counts_only_beside_its_lines_within_its_doi_and_off_its_bounds(
    tmp_path,
):
    path = _write_volume(tmp_path)
    found, notes = _read(_spec(path))
    (member,) = found["members"]
    assert member.label == "ip-volume-option-01" and member.bound is None and member.weight is None
    # Within 10 m of the line at 5 m north, between the perpendiculars at its first and last
    # electrode (20 and 80 m east): the column at 15 m east lies before the first, the one at 85
    # m past the last, and those at -15 and 25 m north are 20 m from it. The columns at 35 and
    # 45 m east lie below the conductivity's and the chargeability's DOI, and the cells held at
    # a bound are unknown.
    expected = _cells(east=(25.0, 55.0, 65.0, 75.0), north=(-5.0, 5.0, 15.0))
    expected &= ~_cells(east=(55.0,), north=(-5.0, 5.0, 15.0), up=(-5.0,))
    expected &= ~_cells(east=(65.0,), north=(-5.0, 5.0, 15.0), up=(-15.0,))
    assert np.array_equal(member.supported, expected)
    assert np.isnan(member.values[~expected]).all()
    # Ranked among the model's own supported cells, by volume: all are 10 m cubes here, so each
    # cell's mid-rank is its place less a half, over their count.
    values = _chargeability(*CENTRES[expected].T)
    assert member.values[expected] == pytest.approx(
        (np.argsort(np.argsort(values)) + 0.5) / expected.sum()
    )
    (record,) = found["volumes"]
    assert record["chargeability_lines"] == ["L1"] and not record["ensemble"]
    assert record["judged_by"] == ["base model's judged DOI"]
    # The DOI admits eight of the ten columns over the whole model: 8 x 5 x 2 cells.
    assert record["doi_admitted_model_cells_per_member"] == [80]
    assert record["unknown_model_cells_per_member"] == {
        "outside_line_footprint": [56],
        "at_resistivity_bound": [5],
        "at_chargeability_bound": [5],
    }
    assert record["supported_model_cells_per_member"] == [18]
    assert any("read as its base model" in note for note in notes)


def test_the_chargeability_doi_alone_can_judge_a_joint_model(tmp_path):
    path = _write_volume(tmp_path)
    found, _ = _read(_spec(path, member_doi="base_judged_ip"))
    (member,) = found["members"]
    # The column at 35 m east, which only the conductivity's DOI calls unseen, is read now.
    assert member.supported[_cells(east=(35.0,), north=(5.0,))].all()
    assert not member.supported[_cells(east=(45.0,), north=(5.0,))].any()
    assert found["volumes"][0]["judged_by"] == ["base model's judged chargeability DOI"]


def test_a_line_fitted_for_resistivity_only_gives_no_chargeability(tmp_path):
    # L2 at 25 m north entered the resistivity fit alone. The model's chargeability under it is
    # left as a value here, so only the footprint keeps it out.
    path = _write_volume(
        tmp_path, lines=(("L1", 5.0), ("L2", 25.0)), resistivity_only=("L2",), unseen_dc=()
    )
    found, notes = _read(_spec(path))
    (member,) = found["members"]
    assert not member.supported[_cells(east=(25.0, 35.0, 75.0), north=(25.0,))].any()
    assert member.supported[_cells(east=(25.0, 35.0, 75.0), north=(15.0,))].all()
    (record,) = found["volumes"]
    assert record["chargeability_lines"] == ["L1"]
    assert record["resistivity_only_lines"] == ["L2"]
    assert any("it fitted L2 for resistivity alone" in note for note in notes)


def test_a_joint_model_ranks_each_chargeability_fit_within_itself(tmp_path):
    path = _write_volume(
        tmp_path, unseen_ip=(), unseen_dc=(), fits=lambda x, y, z: np.where(x < 50.0, 1.0, 2.0)
    )
    found, _ = _read(_spec(path))
    (member,) = found["members"]
    for east in ((25.0, 35.0, 45.0), (55.0, 65.0, 75.0)):
        own = member.supported & _cells(east=east, north=(-5.0, 5.0, 15.0))
        # Each fit's most chargeable cell takes the top rank of its own fit, 1 less half its
        # share: the two decay windows are not on one scale, so each is ranked on its own.
        assert own.any() and np.nanmax(member.values[own]) == pytest.approx(1.0 - 0.5 / own.sum())


def test_held_to_its_floors_a_joint_model_judges_each_fit_by_its_own_definitions_floor(tmp_path):
    """Two chargeability fits of one model, west and east of 50 m, whose definitions' floors
    are 8 and 70 mV/V: held to them, a cell of the eastern fit under 70 mV/V is under its floor
    although the western fit's cells, all under 50 mV/V, are not under theirs."""

    path = _write_volume(
        tmp_path, unseen_ip=(), unseen_dc=(), fits=lambda x, y, z: np.where(x < 50.0, 1.0, 2.0)
    )
    metadata = path.parent / "IP_3D_Inversion_Metadata_v01.json"
    record = json.loads(metadata.read_text(encoding="utf-8"))
    record["chargeability_groups"] = [
        {
            "group": group,
            "scope": f"IP_3D_W{group}",
            "lines": ["L1"],
            "chargeable_floor_mv_v": floor,
        }
        for group, floor in ((1, 8.0), (2, 70.0))
    ]
    metadata.write_text(json.dumps(record), encoding="utf-8")
    found = ip_volume_members(
        _spec(path), GRID, GROUND, resolve=lambda pattern: Path(pattern), notes=[], floored=True
    )
    (member,) = found["members"]
    (volume,) = found["volumes"]
    east = CENTRES[:, 0] >= 50.0
    value = _chargeability(*CENTRES.T)
    assert member.supported[east].any() and member.supported[~east].any()
    assert np.array_equal(member.below_floor, member.supported & east & (value < 70.0))
    assert member.below_floor.any() and not member.below_floor[~east].any()
    assert not (member.positive & member.below_floor).any()
    assert {
        fit: item["chargeable_floor_mv_v"] for fit, item in volume["chargeability_fits"].items()
    } == {
        "1": 8.0,
        "2": 70.0,
    }


def test_a_joint_models_dc_sensitivity_moves_none_of_its_fits_held_to_their_floors(tmp_path):
    """The drill calculation holds each chargeability fit of a joint model to its own
    definition's floor; the deposit evidence reads the model's resistivity only above its DC
    fit's own sensitivity floor (``deposit_sources.resistivity_keep``). The DC fit's sensitivity
    is the resistivity's alone: a model whose DC fit barely sees its western half gives the same
    members, cell for cell, so no second floor reaches the chargeability."""

    import pyvista as pv

    path = _write_volume(
        tmp_path, unseen_ip=(), unseen_dc=(), fits=lambda x, y, z: np.where(x < 50.0, 1.0, 2.0)
    )
    metadata = path.parent / "IP_3D_Inversion_Metadata_v01.json"
    record = json.loads(metadata.read_text(encoding="utf-8"))
    record["chargeability_groups"] = [
        {"group": group, "scope": f"IP_3D_W{group}", "lines": ["L1"], "chargeable_floor_mv_v": f}
        for group, f in ((1, 8.0), (2, 70.0))
    ]
    metadata.write_text(json.dumps(record), encoding="utf-8")

    def member():
        found = ip_volume_members(
            _spec(path), GRID, GROUND, resolve=lambda pattern: Path(pattern), notes=[], floored=True
        )
        (only,) = found["members"]
        return only

    before = member()
    grid = pv.read(path)
    east = np.asarray(grid.cell_centers().points)[:, 0]
    grid.cell_data["sensitivity_dc"] = np.where(east < 50.0, 1e-9, 1.0)
    grid.save(path)
    after = member()
    assert before.below_floor is not None and before.below_floor.any()
    for name in ("supported", "below_floor", "positive"):
        assert np.array_equal(getattr(after, name), getattr(before, name)), name
    assert np.array_equal(after.values, before.values, equal_nan=True)


def test_the_joint_model_s_posterior_weighs_its_cells(tmp_path):
    def ratio(x, y, z):
        return x / 100.0

    path = _write_volume(tmp_path, ratio=ratio)
    found, _ = _read(_spec(path))
    (member,) = found["members"]
    seen = member.supported
    assert member.weight is not None
    assert member.weight[seen] == pytest.approx(cell_information(ratio(*CENTRES[seen].T)))
    (record,) = found["volumes"]
    assert record["posterior"]["read"] and record["posterior"]["supported_cells"] == 18
    # Ignored, or absent, the model is read on its DOI alone.
    ignored, _ = _read(_spec(path), posterior="ignore")
    assert ignored["members"][0].weight is None
    assert not ignored["volumes"][0]["posterior"]["read"]
    # Each supported cell commits the reliability times its information, for and against.
    weighed, plain = (_ip_source(read).layer(0) for read in (found, ignored))
    assert weighed.target == pytest.approx(plain.target * member.weight)
    assert weighed.against == pytest.approx(plain.against * member.weight)
    assert (plain.target[seen] + plain.against[seen] > 0).all()
    summary = posterior_summary("information", [], [], found["volumes"])
    assert summary["ip_volumes"] == {"read": ["ip-3d"], "not_read": []}
    assert "joint 3-D IP models 1 of 1" in posterior_note(summary)


def test_an_ensemble_s_members_are_read_from_their_own_fields_and_bounds(tmp_path):
    bounded = {
        "dc_fit": {"bounds": [math.log(1e-5), math.log(10.0)]},
        "ip_fit": {"bounds": [0.0, 0.5]},
    }
    ensemble = {
        "members": [
            {"accepted": True, "member_field_suffix": "member_01", **bounded},
            {"accepted": False, "member_field_suffix": None},
            {"accepted": True, "member_field_suffix": "member_03"},
        ]
    }

    def member_03(x, y, z):
        return 200.0 - _chargeability(x, y, z)

    fields = {
        # Member 01 holds the cell at 25 m east and 5 m below at its 500 mV/V ceiling.
        "chargeability_mv_v_member_01": lambda x, y, z: np.where(
            (x == 25.0) & (z == -5.0), 500.0, _chargeability(x, y, z)
        ),
        "resistivity_ohm_m_member_01": lambda x, y, z: np.full(len(x), 100.0),
        "chargeability_mv_v_member_03": member_03,
        "resistivity_ohm_m_member_03": lambda x, y, z: np.full(len(x), 100.0),
    }
    path = _write_volume(
        tmp_path,
        unseen_ip=(),
        unseen_dc=(),
        chargeability_held=(),
        resistivity_held=(),
        ensemble=ensemble,
        member_fields=fields,
    )
    found, _ = _read(_spec(path))
    first, second = found["members"]
    ceiling = _cells(east=(25.0,), north=(-5.0, 5.0, 15.0), up=(-5.0,))
    assert not first.supported[ceiling].any() and second.supported[ceiling].all()
    # Member 03's chargeability falls east, so its ranks do too.
    west, east = _cells(east=(25.0,), north=(5.0,)), _cells(east=(75.0,), north=(5.0,))
    assert second.values[west].min() > second.values[east].max()
    (record,) = found["volumes"]
    assert record["ensemble"] and record["members"] == 2
    assert record["members_without_recorded_bounds"] == ["member_03"]


def _write_section(folder: Path, line_id: str = "L1", support=ELIGIBLE_SUPPORT) -> Path:
    """One 2.5-D section of the line at 5 m north with one accepted member, its cells the grid's
    own along the line, whose run recorded the decision state ``support`` (``None`` for none)."""

    folder.mkdir(parents=True, exist_ok=True)
    along, elevation = (
        values.ravel() for values in np.meshgrid(np.arange(5.0, 100.0, 10.0), [-15.0, -5.0])
    )
    pd.DataFrame(
        {
            "line_id": line_id,
            "along_m": along,
            "easting": along,
            "northing": 5.0,
            "elevation_m": elevation,
            "cell_m": 10.0,
            "in_core": True,
            "doi_ip_index": 0.1,
            "doi_dc_index": 0.1,
            "chargeability_mv_v_member_01": along,
            "resistivity_ohm_m_member_01": 100.0,
        }
    ).to_parquet(folder / f"{line_id}_Model_v01.parquet")
    pd.DataFrame(
        {
            "x_a": [20.0],
            "x_m": [80.0],
            "x_b": 99999.99,
            "x_n": 99999.99,
            "remote_b": True,
            "remote_n": True,
            "use_ip": [True],
        }
    ).to_parquet(folder / f"{line_id}_Data_v01.parquet")
    (folder / f"{line_id}_Metadata_v01.json").write_text(
        json.dumps(
            {
                "dc": {"status": "FIT_TARGET_REACHED"},
                "ip": {"status": "FIT_TARGET_REACHED"},
                **({"model_support": support} if support is not None else {}),
                "sensitivity_ensemble": {
                    "members": [{"accepted": True, "member_field_suffix": "member_01"}]
                },
            }
        ),
        encoding="utf-8",
    )
    return folder / f"{line_id}_Model_v01.parquet"


def _ip(spec):
    return ip_members(
        spec, GRID, GROUND, resolve=lambda pattern: Path(pattern), notes=[], active=None
    )


def _ip_source(members):
    from mining_pipeline.core.interpretation.evidence_sources import fixed_sources

    (source,) = fixed_sources(
        {
            "ip": {
                "threshold_percentiles": [40.0, 60.0],
                "reliability": 0.4,
                "width_fraction": 0.2,
            },
            "magnetics": {},
        },
        GRID,
        depth=np.zeros(GRID.count),
        geophysics={"ip": members, "magnetics": {"members": {"scalar": [], "mvi": []}}},
        surface={"results": {}},
    )
    return source


def test_a_specification_without_joint_models_reads_the_sections_as_before(tmp_path):
    section = _write_section(tmp_path)
    spec = {"section_models": [str(section)], "lateral_support_m": 10.0, "doi_threshold": 0.4}
    found = _ip(spec)
    before = ip_section_members(
        spec, GRID, GROUND, resolve=lambda pattern: Path(pattern), notes=[], active=None
    )
    assert set(found) == {"members", "lines", "footprints", "left_out"}
    assert [m.label for m in found["members"]] == [m.label for m in before["members"]]
    for member, old in zip(found["members"], before["members"], strict=True):
        assert np.array_equal(member.supported, old.supported)
        assert np.array_equal(member.values, old.values, equal_nan=True)
    source = _ip_source(found)
    assert source.option_weights == pytest.approx(np.full(2, 0.5))
    # The posterior's record and note name no joint model.
    summary = posterior_summary("information", found["lines"], [])
    assert "ip_volumes" not in summary
    assert "joint 3-D" not in posterior_note(summary)


def test_the_sections_and_a_joint_model_are_one_source_each_inversion_half_its_prior(tmp_path):
    section = _write_section(tmp_path / "sections")
    volume = _write_volume(tmp_path / "volume")
    found = _ip(
        {
            "section_models": [str(section)],
            "lateral_support_m": 10.0,
            "doi_threshold": 0.4,
            "volume_models": [str(volume)],
        }
    )
    assert [m.label for m in found["members"]] == ["ip-option-01", "ip-volume-option-01"]
    assert found["member_weights"] == [0.5, 0.5]
    source = _ip_source(found)
    labels = np.asarray(source.option_labels)
    volume_share = source.option_weights[np.char.startswith(labels, "ip-volume-option")].sum()
    assert volume_share == pytest.approx(0.5)
    # Two section options beside one joint model's: each inversion still takes half.
    assert reading_shares([2, 1]) == pytest.approx([0.25, 0.25, 0.5])
    assert reading_shares([2, 0]) is None and reading_shares([0, 3]) is None


def test_a_variant_that_drops_the_joint_models_reads_the_sections_alone(tmp_path):
    from mining_pipeline.engine.workflows.drill_targeting import _with_overrides, variant_rebuilds

    section = _write_section(tmp_path / "sections")
    volume = _write_volume(tmp_path / "volume")
    spec = {
        "geophysics": {
            "ip": {
                "section_models": [str(section)],
                "lateral_support_m": 10.0,
                "doi_threshold": 0.4,
                "volume_models": [str(volume)],
            }
        }
    }
    overrides = {"geophysics.ip.volume_models": []}
    # The variant rebuilds its geophysics, or the override would be silently ignored.
    assert variant_rebuilds(overrides) == {"geophysics"}
    changed = _with_overrides(spec, overrides)
    found = _ip(changed["geophysics"]["ip"])
    assert [m.label for m in found["members"]] == ["ip-option-01"]
    assert found["volumes"] == [] and "member_weights" not in found
    assert spec["geophysics"]["ip"]["volume_models"] == [str(volume)]


@pytest.mark.parametrize(
    "declared",
    ["IP_3D_Chargeability_Model_v01.vtu", ["runs/*/IP_3D/*.vtu"], [42]],
)
def test_joint_models_are_declared_as_a_list_of_model_files(declared):
    with pytest.raises(ValueError, match="volume_models must be a list"):
        volume_model_patterns({"volume_models": declared})
    assert volume_model_patterns({}) == []
    assert volume_model_patterns({"volume_models": [f"runs/*/IP_3D/{VOLUME_MODEL}"]})


def test_a_calculation_binds_a_joint_model_s_files_and_refuses_a_missing_one(tmp_path):
    from mining_pipeline.engine.workflows.drill_targeting import source_paths

    volume = _write_volume(tmp_path)
    spec = {
        "terrain": str(volume),
        "grid": {"extent": str(volume)},
        "geology": {"map": {"path": str(volume)}},
        "targets": {"sources": {"ip": {"reliability": 0.6}}},
        "geophysics": {"ip": {"section_models": [], "volume_models": [str(volume)]}},
    }
    found = source_paths(spec, tmp_path)
    assert {path.name for path in found} == {
        VOLUME_MODEL,
        "IP_3D_Inversion_Metadata_v01.json",
        "XV_Licence_Phase11_IP_Inversion_3D_Data_v01.parquet",
    }
    absent = str(tmp_path / "other" / VOLUME_MODEL)
    spec["geophysics"]["ip"]["volume_models"].append(absent)
    with pytest.raises(FileNotFoundError, match="other"):
        source_paths(spec, tmp_path)
    next(volume.parent.glob("*_Data_v01.parquet")).unlink()
    spec["geophysics"]["ip"]["volume_models"].pop()
    with pytest.raises(FileNotFoundError, match="fitted-readings"):
        source_paths(spec, tmp_path)


#: The decision state ZN-L3's runs record: its fits reached their targets, but two of its
#: stations cannot be placed.
DIAGNOSTIC_SUPPORT = {
    "fit_status": "DC FIT_TARGET_REACHED; IP FIT_TARGET_REACHED",
    "doi_state": "computed",
    "decision_use": "diagnostic_only",
    "decision_basis": "L2: ambiguous station geometry at chainages -150, -100 m; local electrical "
    "observations remain available, but spatial decision support is withheld. Drawn for "
    "diagnosis, not for decisions.",
}


def _members(spec):
    notes: list[str] = []
    found = ip_members(
        spec, GRID, GROUND, resolve=lambda pattern: Path(pattern), notes=notes, active=None
    )
    return found, notes


def _sections(*paths: Path, **changes):
    return {
        "section_models": [str(path) for path in paths],
        "lateral_support_m": 10.0,
        "doi_threshold": 0.4,
        **changes,
    }


@pytest.mark.parametrize("support", [DIAGNOSTIC_SUPPORT, None])
def test_a_section_recorded_as_diagnostic_only_is_left_out_and_the_record_says_why(
    tmp_path, support
):
    # L2 lies where L1 does, so with L2 left out the source is L1's exactly. A section whose run
    # recorded no decision state is diagnostic only too, as every reader of the record takes it.
    eligible = _write_section(tmp_path / "eligible")
    diagnostic = _write_section(tmp_path / "diagnostic", "L2", support)
    alone, _ = _members(_sections(eligible))
    found, notes = _members(_sections(eligible, diagnostic))
    (line,) = found["lines"]
    assert line["line_id"] == "L1" and line["decision_use"] == "eligible"
    assert "admitted_diagnostic" not in line
    assert len(found["members"]) == len(alone["members"]) == 1
    for member, old in zip(found["members"], alone["members"], strict=True):
        assert np.array_equal(member.supported, old.supported)
        assert np.array_equal(member.values, old.values, equal_nan=True)
    (left,) = found["left_out"]
    assert left["line_id"] == "L2" and left["path"] == str(diagnostic)
    assert left["decision_use"] == "diagnostic_only" and left["reason"] == "diagnostic only"
    reason = "ambiguous station geometry" if support else "qualification is unrecorded"
    assert reason in left["decision_basis"]
    (note,) = [note for note in notes if note.startswith("IP L2:")]
    assert "diagnostic_only" in note and reason in note and "left out" in note


def test_a_specification_admits_a_diagnostic_section_with_its_basis(tmp_path):
    eligible = _write_section(tmp_path / "eligible")
    diagnostic = _write_section(tmp_path / "diagnostic", "L2", DIAGNOSTIC_SUPPORT)
    basis = "its unplaced stations lie outside every target corridor"
    found, notes = _members(
        _sections(eligible, diagnostic, admit_diagnostic={"L2": basis, "L9": basis})
    )
    assert found["left_out"] == []
    lines = {line["line_id"]: line for line in found["lines"]}
    assert lines["L2"]["decision_use"] == "diagnostic_only"
    assert lines["L2"]["admitted_diagnostic"] == basis
    assert "admitted_diagnostic" not in lines["L1"]
    assert any(note.startswith("IP L2:") and note.endswith(f"admits it: {basis}") for note in notes)
    # An entry naming no diagnostic model read here admits nothing, and the run says so.
    assert any("admit_diagnostic names L9," in note for note in notes)
    # An eligible section needs no admission: one naming it admits nothing either.
    _found, notes = _members(_sections(eligible, admit_diagnostic={"L1": basis}))
    assert any("admit_diagnostic names L1," in note for note in notes)


@pytest.mark.parametrize("declared", [["L2"], {"L2": ""}, {"L2": 3}])
def test_an_admitted_diagnostic_section_needs_its_basis(tmp_path, declared):
    section = _write_section(tmp_path)
    with pytest.raises(ValueError, match="admit_diagnostic maps"):
        _members(_sections(section, admit_diagnostic=declared))


def test_a_joint_model_recorded_as_diagnostic_only_is_left_out_unless_admitted(tmp_path):
    basis = "chargeability fit 2: IP fit MISFIT_ABOVE_TARGET. Drawn for diagnosis."
    path = _write_volume(tmp_path, support={**DIAGNOSTIC_SUPPORT, "decision_basis": basis})
    found, notes = _read(_spec(path))
    assert found["members"] == [] and found["volumes"] == []
    (left,) = found["left_out"]
    assert left["volume_id"] == "ip-3d" and left["reason"] == "diagnostic only"
    assert left["decision_basis"] == basis
    assert any(note.startswith("IP joint model ip-3d:") and "left out" in note for note in notes)
    admitted, _ = _read(_spec(path, admit_diagnostic={"ip-3d": "the misfit is one fit's"}))
    (record,) = admitted["volumes"]
    assert record["admitted_diagnostic"] == "the misfit is one fit's"
    assert len(admitted["members"]) == 1 and admitted["left_out"] == []
    eligible, _ = _read(_spec(_write_volume(tmp_path / "eligible")))
    assert eligible["volumes"][0]["decision_use"] == "eligible"
