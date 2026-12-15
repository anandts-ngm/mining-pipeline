"""The body inventory: geometry as ranges, planes, magnetic-IP relations, rock classes, hypotheses."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation import body_inventory as inventory
from mining_pipeline.core.interpretation import (
    body_stability,
    inventory_sections,
    inventory_volumes,
)
from mining_pipeline.core.interpretation.section_cells import section_set_aside

EPSG = 32649
CELL = 25.0
ORIGIN = (600_000.0, 5_000_000.0, 300.0)
SHAPE_XYZ = (32, 24, 16)
TOP = ORIGIN[2] + SHAPE_XYZ[2] * CELL
CENTRE = np.array([ORIGIN[0] + 16 * CELL, ORIGIN[1] + 12 * CELL, ORIGIN[2] + 8 * CELL], dtype=float)


def _normal(dip_deg: float, dip_azimuth_deg: float) -> np.ndarray:
    dip, azimuth = np.radians(dip_deg), np.radians(dip_azimuth_deg)
    return np.array(
        [np.sin(dip) * np.sin(azimuth), np.sin(dip) * np.cos(azimuth), np.cos(dip)], dtype=float
    )


def _slab_values(
    centres: np.ndarray,
    *,
    dip_deg: float = 45.0,
    dip_azimuth_deg: float = 90.0,
    thickness_m: float = 100.0,
    shift_east_m: float = 0.0,
) -> np.ndarray:
    """A sheet of constant susceptibility in a halo that fades away from it.

    The sheet is constant so that the 90th percentile of the interpretable cells falls exactly on
    it; the halo makes the 80th percentile reach beyond it, as a smooth inversion does.
    """

    offset = (centres - CENTRE - np.array([shift_east_m, 0.0, 0.0])) @ _normal(
        dip_deg, dip_azimuth_deg
    )
    along_strike = np.abs(centres[:, 1] - CENTRE[1]) <= 275.0
    halo = 0.02 * np.exp(-(np.abs(offset) - thickness_m / 2.0) / 50.0)
    values = np.where(along_strike, np.minimum(halo, 0.02), 0.001)
    return np.where(along_strike & (np.abs(offset) <= thickness_m / 2.0), 0.05, values)


def _write_scope(
    root: Path,
    scope: str = "block_MAG_B01",
    *,
    members: dict[str, Callable[[np.ndarray], np.ndarray]] | None = None,
    sensitivity_doi=None,
    reference_pair: bool = True,
    values=None,
    constrained_m: float = 300.0,
    held: Callable[[np.ndarray], np.ndarray] | None = None,
    record: dict | None = None,
    kept_pair: Callable[[np.ndarray], np.ndarray] | None = None,
) -> dict[str, Path]:
    """One scalar model and its inversion record. ``record`` adds to the record. ``kept_pair``
    writes the model as a run judged on its sensitivity DOI does: ``doi_index`` holds the
    sensitivity index and the usable pair's index is kept as ``reference_pair_doi_index``."""

    import pyvista as pv

    folder = root / "inversion" / scope
    folder.mkdir(parents=True, exist_ok=True)
    grid = pv.ImageData(
        dimensions=tuple(n + 1 for n in SHAPE_XYZ), spacing=(CELL, CELL, CELL), origin=ORIGIN
    )
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    offset = np.abs((centres - CENTRE) @ _normal(45.0, 90.0))
    susceptibility = _slab_values(centres) if values is None else values(centres)
    grid.cell_data["susceptibility_si"] = susceptibility
    grid.cell_data["depth_below_surface_m"] = TOP - centres[:, 2]
    grid.cell_data["sensitivity"] = np.ones(len(centres))
    # Only ground near the sheet is constrained; at 300 m the sheet is about a sixth of the
    # cells the body is cut from.
    pair = np.where(offset <= constrained_m, 0.1, 0.9)
    sensitivity = pair if sensitivity_doi is None else sensitivity_doi(centres)
    grid.cell_data["sensitivity_doi_index"] = sensitivity
    grid.cell_data["doi_index"] = pair if kept_pair is None else sensitivity
    if kept_pair is not None:
        grid.cell_data["reference_pair_doi_index"] = kept_pair(centres)
    for name, member in (members or {}).items():
        grid.cell_data[f"susceptibility_si_{name}"] = member(centres)
    if held is not None:
        grid.cell_data["susceptibility_at_bound"] = held(centres).astype(float)
    path = folder / f"{scope}_Scalar_Susceptibility_Model_v01.vtu"
    grid.cast_to_unstructured_grid().save(str(path))
    doi: dict[str, Any] = {
        "status": "ESTIMATED",
        "threshold": 0.2,
        "basis": "reference_pair" if reference_pair else "sensitivity",
    }
    if kept_pair is not None:
        doi.update(basis="sensitivity", reference_pair={"status": "ESTIMATED"})
    metadata = {
        "mesh": {"depth_core_m": 400.0},
        "depth_of_investigation": doi,
        "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
        "scalar_assumption": "induced magnetization parallel to IGRF-14",
        **(record or {}),
    }
    meta = folder / f"{scope}_Inversion_Metadata_v01.json"
    meta.write_text(json.dumps(metadata), encoding="utf-8")
    return {"scalar": path, "metadata": meta}


def _models(paths: dict[str, Path], **kwargs) -> list[inventory_volumes.VolumeModel]:
    metadata = json.loads(paths["metadata"].read_text(encoding="utf-8"))
    return inventory_volumes.magnetic_models(
        "block_MAG_B01", {"scalar": paths["scalar"]}, metadata, **kwargs
    )


def test_a_dipping_sheet_gets_its_dip_and_its_true_thickness(tmp_path):
    (model,) = _models(_write_scope(tmp_path))
    result = inventory.volume_inventory(model)
    body = result.bodies[0]
    assert body.body_id == "B01-SCALAR-01"
    assert body.attitude["shape"] == "tabular"
    assert body.attitude["dip_deg"] == pytest.approx(45.0, abs=4.0)
    assert body.attitude["dip_azimuth_deg"] == pytest.approx(90.0, abs=4.0)
    # A 100 m sheet: the mean thickness across its own plane, not the extent along the normal.
    # The model's top and base cut it horizontally, 400 m apart, so each end is a wedge 100 m
    # long on its plane: the continuous sheet is 100 x 566 / 666 = 85 m thick on average, and
    # the staircase of cubes a little less, its edges' shadows widening the area (GEO-01).
    assert body.attitude["true_thickness_m"] == pytest.approx(85.0, rel=0.1)
    assert body.ranges["true_thickness_m"]["base"] == body.attitude["true_thickness_m"]
    assert "own best-fit plane" in body.attitude["basis"]


def test_a_horizontal_sheet_is_exactly_as_thick_as_its_layers(tmp_path):
    def sheet(centres):
        # Cell centres 12.5 and 37.5 m either side of the sheet centre: four 25 m layers.
        layer = np.abs(centres[:, 2] - CENTRE[2]) <= 40.0
        lateral = (np.abs(centres[:, 0] - CENTRE[0]) <= 300) & (
            np.abs(centres[:, 1] - CENTRE[1]) <= 200
        )
        return np.where(layer & lateral, 0.05, 0.001)

    (model,) = _models(_write_scope(tmp_path, values=sheet))
    body = inventory.volume_inventory(model).bodies[0]
    assert body.attitude["dip_deg"] == pytest.approx(0.0, abs=1e-6)
    assert body.attitude["true_thickness_m"] == pytest.approx(100.0)


def test_the_base_bodies_are_the_interpreted_body_tables_bodies(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    paths = _write_scope(tmp_path)
    (model,) = _models(paths)
    bodies = inventory.volume_inventory(model).bodies
    targets, _masks, _lattices, _facts = target_table._volume_targets_for(tmp_path, "MAG_B01")
    scalar = [target for target in targets if "-SCALAR-" in target.target_id]
    assert [body.body_id for body in bodies] == [target.target_id for target in scalar]
    for body, target in zip(bodies, scalar, strict=True):
        assert body.record["depth_to_top_m"] == pytest.approx(target.depth_to_top_m)
        assert body.ranges["length_m"]["base"] == pytest.approx(target.length_m)
        assert body.record["centroid_easting_m"] == pytest.approx(target.centroid_easting_m)


def test_the_interpreted_body_table_reads_each_model_file_once(tmp_path, monkeypatch):
    from mining_pipeline.core.interpretation import target_table

    _write_scope(tmp_path)
    read: list[str] = []
    original = target_table.mesh_cells

    def counted(path):
        read.append(Path(path).name)
        return original(path)

    monkeypatch.setattr(target_table, "mesh_cells", counted)
    targets, _masks, _lattices, _facts = target_table._volume_targets_for(tmp_path, "MAG_B01")
    assert targets and read == ["block_MAG_B01_Scalar_Susceptibility_Model_v01.vtu"]


def test_cells_a_fit_held_at_a_bound_are_left_out_of_the_bodies_and_their_level(tmp_path):
    from mining_pipeline.core.interpretation import deposit_sources, target_table

    def north(centres):
        return centres[:, 1] > CENTRE[1]

    (plain,) = _models(_write_scope(tmp_path / "plain"))
    assert inventory.volume_inventory(plain).facts["cells_held_at_bound"] is None
    (model,) = _models(_write_scope(tmp_path, held=north))
    held = north(model.centres)
    result = inventory.volume_inventory(model)
    assert result.keep is not None and result.owner is not None and result.lattice is not None
    assert result.facts["cells_held_at_bound"] == int(held.sum())
    assert not (result.keep & held).any()
    assert "held at a bound left out" in result.bodies[0].record["level_basis"]
    # No body is drawn over a held cell, and the interpreted-body table draws the same bodies.
    owner = result.owner.ravel()
    for body in result.bodies:
        assert not held[owner[result.lattice.locate(body.points)]].any()
    targets, _masks, _lattices, _facts = target_table._volume_targets_for(tmp_path, "MAG_B01")
    scalar = [target.target_id for target in targets if "-SCALAR-" in target.target_id]
    assert [body.body_id for body in result.bodies] == scalar
    # The deposit evidence reads the inventory's mask, so a held cell is unknown there too.
    own, cells = deposit_sources.lattice_cells(model, result, "MAG")
    assert not (cells.supported & held[own]).any()


def test_every_variant_family_widens_the_range_it_moves(tmp_path):
    def shifted(metres):
        return lambda centres: _slab_values(centres, shift_east_m=metres)

    lower_half = lambda centres: np.where(centres[:, 2] >= CENTRE[2], 0.1, 0.9)  # noqa: E731
    paths = _write_scope(
        tmp_path,
        members={
            "member_01": lambda centres: 1.05 * _slab_values(centres),
            "member_02": shifted(50.0),
            # Moved far beyond the base sheet: the body is not in this member at all.
            "member_03": shifted(450.0),
        },
        sensitivity_doi=lower_half,
    )
    (model,) = _models(paths)
    result = inventory.volume_inventory(model)
    body = result.bodies[0]
    families = {item["family"] for item in body.variants}
    assert families == {"cutoff", "doi", "member"}
    absent = [item for item in body.variants if not item["present"]]
    assert [item["name"] for item in absent] == ["member 03"]
    present = [item for item in body.variants if item["present"]]
    assert len(present) == len(body.variants) - 1
    bottom = body.ranges["depth_to_bottom_m"]
    # The sensitivity DOI here constrains only the upper half, so that family lifts the base.
    assert bottom["families"]["doi"][1] < bottom["base"]
    assert bottom["low"] <= bottom["families"]["doi"][0]
    # The looser cutoff takes in the halo, so the sheet thickens.
    width = body.ranges["true_thickness_m"]
    assert width["families"]["cutoff"][1] > width["base"]
    centroid_shift = body.ranges["elevation_top_m"]["families"]["member"]
    assert centroid_shift[0] <= centroid_shift[1]
    assert body.attitude["plane_spread_deg_p90"] is not None


def test_a_body_carries_its_volume_on_its_cells_and_no_resource_figure(tmp_path):
    """Since 2 December 2026 the inventory gives each 3-D body's volume, measured on its cells
    as the deposit-hypotheses package measures them, with its range over the variants; it still
    gives no tonnage, grade or resource, and says what the volume is."""

    from mining_pipeline.core.interpretation.body_dimensions import ANOMALY_STATEMENT, of_cells

    (model,) = _models(_write_scope(tmp_path))
    body = inventory.volume_inventory(model).bodies[0]
    measured = of_cells(body.points, body.cell)
    assert body.record["volume_m3"] == pytest.approx(measured.volume_m3)
    assert body.record["cell_count"] == measured.cells == len(body.points)
    assert body.record["volume_m3"] == pytest.approx(len(body.points) * body.cell**3)
    volume = body.ranges["volume_m3"]
    assert volume["base"] == pytest.approx(measured.volume_m3)
    assert volume["low"] <= volume["base"] <= volume["high"]
    assert all("volume_m3" in item for item in body.variants if item["present"])
    keys = {*body.record, *(key for item in body.variants for key in item), *body.ranges}
    assert not [key for key in keys if "tonn" in key or "grade" in key or "resource" in key]
    assert ANOMALY_STATEMENT in inventory.NO_RESOURCE_STATEMENT
    assert "No tonnage" in inventory.NO_RESOURCE_STATEMENT
    # The sheet is constant, so its 95th percentile is its own level: only the 80th tests its edge.
    assert body.record["threshold_extent_status"] == "one_sided"


def test_a_scope_that_declares_its_reference_pair_unusable_is_judged_by_sensitivity(tmp_path):
    paths = _write_scope(tmp_path)
    (model,) = _models(
        paths, reference_pair={"usable": False, "basis": "rewritten after its record"}
    )
    assert model.judged == "sensitivity"
    assert set(model.dois) == {"sensitivity"}
    assert "rewritten after its record" in model.support.decision_basis
    (default,) = _models(paths)
    assert default.judged == "reference_pair"
    assert set(default.dois) == {"reference_pair", "sensitivity"}


def _weak_eighth(centres):
    """An eighth of the ground at 0.006 SI in ground of 0.001 SI: 0.006 is its 90th percentile."""

    return np.where(centres[:, 0] >= ORIGIN[0] + 28 * CELL, 0.006, 0.001)


def test_a_magnetic_body_is_never_drawn_below_the_lowest_fixed_level_of_its_run(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    # The whole grid is constrained, so the eighth at 0.006 SI is an eighth of the population.
    older_paths = _write_scope(tmp_path / "older", values=_weak_eighth, constrained_m=10_000.0)
    (older,) = _models(older_paths)
    drawn = inventory.volume_inventory(older)
    assert drawn.bodies and drawn.level == pytest.approx(0.006)
    assert drawn.facts["level_floor"] is None and drawn.facts["level_set_by"] == "percentile"
    assert "no floor applies" in drawn.facts["level_floor_basis"]

    fixed = {"body_absolute_levels_si": [0.05, 0.01, 0.02]}
    paths = _write_scope(tmp_path, values=_weak_eighth, constrained_m=10_000.0, record=fixed)
    (model,) = _models(paths)
    result = inventory.volume_inventory(model)
    facts = result.facts
    assert result.bodies == [] and result.level == pytest.approx(0.01)
    assert facts["level_percentile_value"] == pytest.approx(0.006)
    assert (facts["level_floor"], facts["level_set_by"]) == (pytest.approx(0.01), "floor")
    assert "judgement" in facts["level_floor_basis"].lower()
    # Strong ground is never weaker than a body, and no variant is drawn below the floor.
    assert result.strong_level == pytest.approx(0.01)
    assert facts["variants"] and all(item["level"] >= 0.01 for item in facts["variants"])
    # The interpreted-body table draws the same bodies, here none, by the same rule.
    targets, _masks, _lattices, table = target_table._volume_targets_for(tmp_path, "MAG_B01")
    scalar = table["MAG_B01:SCALAR"]
    assert targets == [] and scalar["level"] == pytest.approx(0.01)
    assert scalar["level_set_by"] == "floor" and scalar["level_floor"] == pytest.approx(0.01)
    assert all(level >= 0.01 for level in scalar["bracket"])


def test_a_percentile_above_the_floor_still_sets_the_level(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    fixed = {"body_absolute_levels_si": [0.01, 0.02, 0.05]}
    (plain,) = _models(_write_scope(tmp_path / "plain"))
    (model,) = _models(_write_scope(tmp_path, record=fixed))
    expected, result = inventory.volume_inventory(plain), inventory.volume_inventory(model)
    assert result.level == expected.level and result.strong_level == expected.strong_level
    assert [body.body_id for body in result.bodies] == [body.body_id for body in expected.bodies]
    facts = result.facts
    assert facts["level_set_by"] == "percentile" and facts["level_floor"] == pytest.approx(0.01)
    assert facts["level_percentile_value"] == pytest.approx(result.level)
    assert "0.01 SI" in result.bodies[0].record["level_basis"]
    targets, _masks, _lattices, table = target_table._volume_targets_for(tmp_path, "MAG_B01")
    assert table["MAG_B01:SCALAR"]["level_set_by"] == "percentile"
    assert [target.target_id for target in targets] == [body.body_id for body in result.bodies]


def test_the_floor_of_an_amplitude_in_a_per_m_is_the_si_floor_in_the_inducing_field():
    from mining_pipeline.core.interpretation import target_table

    record = {"body_absolute_levels_si": [0.02, 0.01], "inducing_field": {"h_a_per_m": 45.0}}
    assert target_table.magnetic_level_floor(record, "SI").value == pytest.approx(0.01)
    assert target_table.magnetic_level_floor(record, "A/m").value == pytest.approx(0.45)
    assert target_table.magnetic_level_floor({}, "A/m").value is None
    with pytest.raises(ValueError, match="inducing field"):
        target_table.magnetic_level_floor({"body_absolute_levels_si": [0.01]}, "A/m")


def test_a_model_judged_on_its_sensitivity_doi_keeps_its_usable_pair_as_the_doi_variant(tmp_path):
    def upper_half(centres):
        return np.where(centres[:, 2] >= CENTRE[2], 0.1, 0.9)

    paths = _write_scope(tmp_path, kept_pair=upper_half)
    (model,) = _models(paths)
    assert model.judged == "sensitivity"
    assert model.dois == {
        "reference_pair": "reference_pair_doi_index",
        "sensitivity": "sensitivity_doi_index",
    }
    result = inventory.volume_inventory(model)
    body = result.bodies[0]
    (doi,) = [item for item in body.variants if item["family"] == "doi"]
    assert doi["name"] == "doi reference_pair" and doi["present"]
    # The pair keeps the upper half of the sheet: the body is present, and half of it is left.
    assert doi["base_cells_kept_share"] == pytest.approx(0.5, abs=0.1)
    (looser,) = [item for item in body.variants if item["name"] == "cutoff p80"]
    assert looser["base_cells_kept_share"] == pytest.approx(1.0)
    assert "one cell" in result.facts["variant_presence"]
    assert body.record["doi_constrained_fraction_reference_pair"] == pytest.approx(0.5, abs=0.1)

    # A pair its record does not call usable is not read, whatever the file holds.
    metadata = json.loads(paths["metadata"].read_text(encoding="utf-8"))
    metadata["depth_of_investigation"]["reference_pair"] = {"status": "NOT_ESTIMATED"}
    (refused,) = inventory_volumes.magnetic_models(
        "block_MAG_B01", {"scalar": paths["scalar"]}, metadata
    )
    assert set(refused.dois) == {"sensitivity"}
    (declared,) = _models(paths, reference_pair={"usable": False, "basis": "rewritten"})
    assert set(declared.dois) == {"sensitivity"}


def test_a_variant_that_removes_a_body_keeps_none_of_it(tmp_path):
    def nowhere(centres):
        return np.full(len(centres), 0.9)

    (model,) = _models(_write_scope(tmp_path, kept_pair=nowhere))
    body = inventory.volume_inventory(model).bodies[0]
    (doi,) = [item for item in body.variants if item["family"] == "doi"]
    assert not doi["present"] and doi["base_cells_kept_share"] == 0.0


def _box(centre: np.ndarray, half_m: float = 50.0, value: float = 0.05):
    """A cube of ``value`` SI, four 25 m cells a side at the default size, in ground of 0.001 SI."""

    def values(centres: np.ndarray) -> np.ndarray:
        inside = np.all(np.abs(centres - centre) <= half_m, axis=1)
        return np.where(inside, value, 0.001)

    return values


def _either(*parts):
    def values(centres: np.ndarray) -> np.ndarray:
        return np.max([part(centres) for part in parts], axis=0)

    return values


FLOOR = {"body_absolute_levels_si": [0.01]}


def test_a_body_says_how_many_of_its_cells_lie_beyond_the_support_its_model_cells_were_read_on(
    tmp_path,
):
    """GEO-07: a model cell is read whole where its centre lies below the ground and inside the
    depth core, and the inventory's finer cells take its status, so a model cell the ground or
    the core's base cuts gives cells above the ground or below the core; the record counts them.
    Here 25 m model cells, the ground 10 m below their tops and the core's base through the
    centres of the third layer, are read on 12.5 m cells."""

    from dataclasses import replace

    top = np.array([CENTRE[0], CENTRE[1], TOP - 50.0])
    paths = _write_scope(tmp_path, values=_box(top), constrained_m=10_000.0, record=FLOOR)
    (model,) = _models(paths)
    aligned = inventory.volume_inventory(model, variants=False).bodies[0].record
    assert (aligned["cells_above_ground"], aligned["cells_below_core"]) == (0, 0)

    cut = replace(model, depth=model.depth - 10.0, core_depth_m=52.5)
    result = inventory.volume_inventory(cut, cell=12.5, variants=False)
    (body,) = result.bodies
    # Four by four model columns, each read as four finer columns, three model layers deep.
    assert body.record["cell_count"] == 16 * 4 * 3 * 2
    depths = np.asarray(body.depths, dtype=float)
    assert body.record["cells_above_ground"] == 64 == int((depths < 0).sum())
    assert body.record["cells_below_core"] == 64 == int((depths > 52.5).sum())
    assert "inherit" in result.facts["support"]


def test_a_body_read_at_its_own_cells_stands_on_the_support_and_a_fraction_counts_its_share(
    tmp_path,
):
    """GEO-07's alternatives, off by default: the 12.5 m cells of the cube above, under ground
    10 m below its model cells' tops and a depth core ending 52.5 m down, are read at their own
    centres (``cell_centre``) or wherever any part of them lies on the support, by that part
    (``cell_fraction``). The cube's ground between the two is 100 by 100 by 52.5 m, which the
    fraction measures exactly; the centres keep four of its cells' layers, none of them centred
    above the ground or below the core; the method of record keeps its six, as before."""

    from dataclasses import replace

    from mining_pipeline.core.interpretation.deposit_sources import lattice_cells

    top = np.array([CENTRE[0], CENTRE[1], TOP - 50.0])
    paths = _write_scope(tmp_path, values=_box(top), constrained_m=10_000.0, record=FLOOR)
    (model,) = _models(paths)
    cut = replace(model, depth=model.depth - 10.0, core_depth_m=52.5)
    cell = 12.5
    drawn = {
        support: inventory.volume_inventory(cut, cell=cell, variants=False, support=support)
        for support in inventory_volumes.BODY_SUPPORTS
    }
    record = inventory.volume_inventory(cut, cell=cell, variants=False)
    assert record.facts["body_support"] == "model_cell" and record.on_support is None
    (of_record,) = drawn["model_cell"].bodies
    np.testing.assert_array_equal(of_record.points, record.bodies[0].points)
    assert of_record.record == record.bodies[0].record
    volume = cell**3
    assert of_record.record["volume_m3"] == 16 * 4 * 6 * volume

    (centred,) = drawn["cell_centre"].bodies
    assert centred.record["cell_count"] == 16 * 4 * 4
    assert centred.record["volume_m3"] == 16 * 4 * 4 * volume
    assert (centred.record["cells_above_ground"], centred.record["cells_below_core"]) == (0, 0)
    depths = np.asarray(centred.depths, dtype=float)
    assert depths.min() >= 0.0 and depths.max() <= 52.5
    assert "own centre" in drawn["cell_centre"].facts["support"]

    (shared,) = drawn["cell_fraction"].bodies
    # The layer centred 3.75 m above the ground holds 2.5 m of it, a fifth of its cells.
    assert shared.record["cell_count"] == 16 * 4 * 5
    assert shared.record["volume_m3"] == pytest.approx(100.0 * 100.0 * 52.5)
    assert shared.record["cells_above_ground"] == 64

    # The evidence reads the same cells: under the alternatives no supported lattice cell lies
    # off the support, while the method of record supports those its model cells admit.
    for support, result in drawn.items():
        _, cells = lattice_cells(cut, result, support)
        kept = cells.depth[cells.supported]
        if support == "model_cell":
            assert (kept < 0).any() and (kept > 52.5).any()
        elif support == "cell_centre":
            assert kept.min() >= 0.0 and kept.max() <= 52.5
        else:
            assert kept.min() > -cell / 2 and kept.max() < 52.5 + cell / 2


def test_the_body_support_of_record_is_the_model_cell_s_until_the_owner_approves_another():
    """The setting is built off: the deposit evidence, the processing standard and a run that
    recorded no body support all read the method of record."""

    from mining_pipeline.core.processing_standard import operation_standard
    from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSettings
    from mining_pipeline.products.deposit_hypotheses import HypothesesRun

    assert EvidenceSettings().body_support == inventory_volumes.SUPPORT_OF_RECORD == "model_cell"
    for operation in ("interpretation.deposit-hypotheses", "interpretation.deposit-maps"):
        assert operation_standard(operation)["body_support"] == "model_cell"
    old = HypothesesRun(Path("."), "old", {}, pd.DataFrame(), None, None)
    assert old.body_support == "model_cell"
    later = HypothesesRun(
        Path("."),
        "later",
        {"inputs": {"evidence_settings": {"body_support": "cell_centre"}}},
        pd.DataFrame(),
        None,
        None,
    )
    assert later.body_support == "cell_centre"


def test_cutoffs_the_floor_sets_at_the_body_level_test_nothing_and_say_so(tmp_path):
    """A cube under a twentieth of the ground: its 80th, 90th and 95th percentiles are the
    ground's, so the floor sets the body level and both cutoffs. Neither tests anything, so no
    volume ratio is stated, and persistence counts the DOI variant alone."""

    paths = _write_scope(tmp_path, values=_box(CENTRE), constrained_m=10_000.0, record=FLOOR)
    (model,) = _models(paths)
    result = inventory.volume_inventory(model)
    (body,) = result.bodies
    assert result.level == pytest.approx(0.01) and result.facts["threshold_physical"] == 0.01
    assert [item["level"] for item in result.facts["cutoff_levels"]] == [0.01, 0.01]
    cutoffs = [item for item in body.variants if item["family"] == "cutoff"]
    assert [item["coincides_with"] for item in cutoffs] == ["base", "base"]
    assert all(item["set_by"] == "floor" for item in cutoffs)
    assert body.record["threshold_extent_status"] == "not_tested"
    assert body.record["threshold_volume_ratio"] is None
    assert (
        "No meaningful threshold variation tested"
        in (body.record["threshold_extent_qualification"])
    )
    held = body_stability.stability(body)
    assert (held["variants_tested"], held["variants_coinciding"]) == (1, 2)
    assert body_stability.persistence(body) == 1.0
    # The interpreted-body table draws the same levels and says the same.
    from mining_pipeline.core.interpretation import target_table

    targets, _masks, _lattices, table = target_table._volume_targets_for(tmp_path, "MAG_B01")
    scalar = table["MAG_B01:SCALAR"]
    assert [item["coincides_with"] for item in scalar["bracket_levels"]] == ["base", "base"]
    assert targets[0].threshold_extent_status == "not_tested"


def test_a_line_whose_floor_sets_its_threshold_has_no_lower_cutoff(tmp_path):
    """Sections: 0.8 times a threshold the floor set would be under the floor, where no cell is
    chargeable; the lower cutoff is the threshold itself and tests nothing."""

    model = _write_section(tmp_path)
    metadata_path = Path(str(model).replace("_Model_v01.parquet", "_Metadata_v01.json"))
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["chargeable_zones"]["threshold_mv_v"] = 8.0
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    section = inventory_sections.section_model(model)
    result = inventory.section_inventory(section)
    levels = {item["name"]: item for item in result.facts["variants"]}
    assert levels["cutoff x0.8"]["level"] == 8.0
    assert levels["cutoff x0.8"]["coincides_with"] == "base"
    assert levels["cutoff x1.2"]["level"] == pytest.approx(9.6)
    assert levels["cutoff x1.2"]["coincides_with"] is None
    assert (result.facts["threshold_physical"], result.facts["threshold_nominal"]) == (8.0, 8.0)
    assert result.bodies and all(
        body_stability.stability(body)["variants_coinciding"] == 1 for body in result.bodies
    )
    from mining_pipeline.core.interpretation.target_table import section_bracket

    assert section_bracket(8.0, 8.0) == (8.0, pytest.approx(9.6))
    assert section_bracket(20.0, 8.0) == (16.0, 24.0)
    assert section_bracket(5.0, None) == (4.0, 6.0)


def test_a_variant_sharing_one_cell_is_a_detection_but_keeps_almost_nothing(tmp_path):
    """A member whose cube is moved three cells along every axis shares one cell with the body:
    it is detected there (persistence 1), and its stability says how little is left."""

    moved = CENTRE + 3 * CELL
    paths = _write_scope(
        tmp_path,
        values=_box(CENTRE),
        constrained_m=10_000.0,
        record=FLOOR,
        members={"member_01": _box(moved)},
    )
    (model,) = _models(paths)
    (body,) = inventory.volume_inventory(model).bodies
    (member,) = [item for item in body.variants if item["family"] == "member"]
    assert member["present"] and member["base_cells_kept_share"] == pytest.approx(1 / 64)
    assert member["jaccard"] == pytest.approx(1 / 127)
    assert member["size_ratio"] == pytest.approx(1.0)
    assert member["centroid_shift_m"] == pytest.approx(3 * CELL * np.sqrt(3))
    assert member["topology"] == "separate" and member["merged_with"] == []
    assert body_stability.persistence(body) == 1.0
    held = body_stability.stability(body)
    assert held["kept_share_min"] == pytest.approx(1 / 64)
    assert held["jaccard_min"] == pytest.approx(1 / 127)
    assert held["centroid_shift_max_m"] == pytest.approx(3 * CELL * np.sqrt(3))
    assert "Persistence counts detections" in body_stability.PRESENCE_BASIS


def test_a_variant_that_joins_two_bodies_or_splits_one_says_so(tmp_path):
    """Two cubes a 100 m gap apart. One member fills the gap, merging them, so each is merged
    with the other there; another cuts the west cube in two, each part a drawable body."""

    west, east = CENTRE - np.array([100.0, 0.0, 0.0]), CENTRE + np.array([100.0, 0.0, 0.0])
    cubes = _either(_box(west), _box(east))
    bridge = _box(CENTRE, half_m=50.0)

    def cut(centres: np.ndarray) -> np.ndarray:
        values = cubes(centres)
        gap = np.abs(centres[:, 0] - (west[0] - 12.5)) < 1.0
        return np.where(gap, 0.001, values)

    paths = _write_scope(
        tmp_path,
        values=cubes,
        constrained_m=10_000.0,
        record=FLOOR,
        members={"member_01": _either(cubes, bridge), "member_02": cut},
    )
    (model,) = _models(paths)
    result = inventory.volume_inventory(model)
    first, second = result.bodies
    for body, other in ((first, second), (second, first)):
        (joined,) = [item for item in body.variants if item["name"] == "member 01"]
        assert joined["topology"] == "merged" and joined["merged_with"] == [other.body_id]
        assert joined["size_ratio"] == pytest.approx(3.0)
        assert body_stability.stability(body)["merged_with"] == [other.body_id]
    cut_body = min(result.bodies, key=lambda body: float(body.points[:, 0].mean()))
    (parted,) = [item for item in cut_body.variants if item["name"] == "member 02"]
    assert parted["split_into"] == 2 and parted["topology"] == "split"
    assert body_stability.stability(cut_body)["variants_split"] == 1


def test_each_body_keeps_the_cells_of_the_region_it_is_matched_to_in_each_variant(tmp_path):
    """The two cubes again, one member merging them and another cutting the west one, and a DOI
    variant that removes both: each body keeps, by variant, the cells of the region it is
    matched to there, which agree with the shares the variant records; merged bodies hold one
    region; an absent variant holds none and is one row with no cell in the record (audit
    finding GEO-04). Drawn without variants, a body keeps no variant cells."""

    west, east = CENTRE - np.array([100.0, 0.0, 0.0]), CENTRE + np.array([100.0, 0.0, 0.0])
    cubes = _either(_box(west), _box(east))
    bridge = _box(CENTRE, half_m=50.0)

    def cut(centres: np.ndarray) -> np.ndarray:
        gap = np.abs(centres[:, 0] - (west[0] - 12.5)) < 1.0
        return np.where(gap, 0.001, cubes(centres))

    paths = _write_scope(
        tmp_path,
        values=cubes,
        constrained_m=10_000.0,
        record=FLOOR,
        members={"member_01": _either(cubes, bridge), "member_02": cut},
        kept_pair=lambda centres: np.full(len(centres), 0.9),
    )
    (model,) = _models(paths)
    result = inventory.volume_inventory(model)
    first, second = result.bodies
    assert result.lattice is not None
    for body in result.bodies:
        assert body.lattice == result.lattice
        assert set(body.variant_cells) == {item["name"] for item in body.variants}
        own = result.lattice.locate(body.points)
        frame = inventory.variant_cell_frame(body, f"run {body.body_id}")
        assert frame is not None and tuple(frame.columns) == inventory.VARIANT_CELL_COLUMNS
        for item in body.variants:
            cells = body.variant_cells[item["name"]]
            rows = frame[frame["variant"] == item["name"]]
            assert rows["tests"].eq(not item.get("coincides_with")).all()
            if not item["present"]:
                assert len(cells) == 0 and len(rows) == 1
                assert rows[["easting", "northing", "elevation_m"]].isna().all(axis=None)
                continue
            shared = np.isin(own, cells).sum()
            assert item["base_cells_kept_share"] == pytest.approx(shared / len(own))
            assert item["size_ratio"] == pytest.approx(len(cells) / len(own))
            assert rows["present"].all() and rows["topology"].eq(item["topology"]).all()
            assert np.array_equal(
                rows[["easting", "northing", "elevation_m"]].to_numpy(),
                result.lattice.centres_at(cells),
            )
    (doi,) = [item for item in first.variants if item["family"] == "doi"]
    assert not doi["present"]
    # Merged, the two bodies are one region: the same cells, holding both bodies' own.
    joined = first.variant_cells["member 01"]
    assert joined is second.variant_cells["member 01"]
    assert np.isin(result.lattice.locate(np.vstack([first.points, second.points])), joined).all()
    alone = inventory.volume_inventory(model, variants=False).bodies[0]
    assert alone.variant_cells == {} and inventory.variant_cell_frame(alone, "run") is None


def test_a_variants_turn_of_its_long_axis_is_that_of_a_line():
    """Rods plunging 30 degrees east and west are 60 degrees apart; a level axis read at 0 or
    180 degrees has not turned at all."""

    rod = {"length_to_width": 4.0, "long_axis_plunge_deg": 30.0}
    east, west = {**rod, "long_axis_azimuth_deg": 90.0}, {**rod, "long_axis_azimuth_deg": 270.0}
    turned = body_stability.attitude_change(east, west)
    assert turned["long_axis_turn_deg"] == pytest.approx(60.0)
    assert turned["plunge_change_deg"] == pytest.approx(0.0)
    level = {"length_to_width": 4.0, "long_axis_plunge_deg": 0.0}
    assert body_stability.attitude_change(
        {**level, "long_axis_azimuth_deg": 0.0}, {**level, "long_axis_azimuth_deg": 180.0}
    )["long_axis_turn_deg"] == pytest.approx(0.0, abs=1e-6)
    # A nearly round body's long axis is any direction, so its turn is not given.
    assert (
        body_stability.attitude_change({**east, "length_to_width": 1.2}, west)["long_axis_turn_deg"]
        is None
    )
    planes = body_stability.attitude_change(
        {"dip_deg": 40.0, "strike_deg": 10.0}, {"dip_deg": 55.0, "strike_deg": 185.0}
    )
    assert planes["dip_change_deg"] == pytest.approx(15.0)
    assert planes["strike_change_deg"] == pytest.approx(5.0)
    # A level plane keeps a dip but has no strike, so only the dip's change is given.
    tilted = body_stability.attitude_change(
        {"dip_deg": 0.0, "strike_deg": None}, {"dip_deg": 12.0, "strike_deg": 30.0}
    )
    assert tilted["dip_change_deg"] == pytest.approx(12.0) and tilted["strike_change_deg"] is None


def test_a_bodys_plan_footprint_is_drawn_around_its_own_cells():
    """A body's cells stand on its model's own lattice, here 7.3 m east and 13.9 m north of
    whole multiples of the cell, and its plan footprint is drawn around them: an L of four
    columns, one column held at two depths, whose outline starts at the cells' own corner. Laid
    on whole multiples of the cell, it moved by up to half a cell."""

    cell = 25.0
    corner = np.array([683_007.3, 5_452_013.9, 600.0])
    columns = np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0], [2, 1, 0], [2, 1, 1]])
    footprint = inventory.plan_footprint(corner + (columns + 0.5) * cell, cell)
    assert footprint.area == pytest.approx(4 * cell**2)
    assert footprint.bounds == pytest.approx(
        (corner[0], corner[1], corner[0] + 3 * cell, corner[1] + 2 * cell)
    )


def _magnetic_with_variants(tmp_path):
    paths = _write_scope(
        tmp_path,
        members={"member_01": lambda centres: 1.05 * _slab_values(centres)},
        sensitivity_doi=lambda centres: np.where(centres[:, 2] >= CENTRE[2], 0.1, 0.9),
    )
    (model,) = _models(paths)
    return model


@pytest.mark.parametrize("kind", ["magnetic", "chargeability"])
def test_the_base_bodies_alone_are_the_bodies_of_the_full_inventory(tmp_path, kind):
    from mining_pipeline.core.interpretation.deposit_sources import body_target

    draw = {"magnetic": _magnetic_with_variants, "chargeability": _chargeability_fit}[kind]
    model = draw(tmp_path)
    full = inventory.volume_inventory(model)
    base = inventory.volume_inventory(model, variants=False)
    assert full.bodies and len(base.bodies) == len(full.bodies)
    assert base.keep is not None and full.keep is not None
    assert base.owner is not None and full.owner is not None
    assert np.array_equal(base.keep, full.keep) and np.array_equal(base.owner, full.owner)
    assert (base.level, base.strong_level) == (full.level, full.strong_level)
    assert base.lattice == full.lattice and base.facts["variants"] == []
    for alone, drawn in zip(base.bodies, full.bodies, strict=True):
        assert alone.variants == [] and drawn.variants
        assert np.array_equal(alone.points, drawn.points)
        # Separability is judged across the cutoffs, which the base bodies alone do not draw.
        judged = {key for key in drawn.record if key.startswith("threshold_")}
        assert {k: v for k, v in alone.record.items() if k not in judged} == {
            k: v for k, v in drawn.record.items() if k not in judged
        }
        assert alone.record["threshold_extent_status"] == "unassessed"
        assert {name: span["base"] for name, span in alone.ranges.items()} == {
            name: span["base"] for name, span in drawn.ranges.items()
        }
        one, other = body_target(alone, "k", None), body_target(drawn, "k", None)
        assert one.geometry == other.geometry and one.footprint.equals(other.footprint)
        assert (one.depth_from_m, one.depth_to_m) == (other.depth_from_m, other.depth_to_m)


def test_a_members_chargeable_threshold_weights_its_cells_by_their_area():
    from mining_pipeline.core.model_support import ModelSupport

    charge = [30.0] * 4 + [9.0, 10.0, 11.0, 12.0]
    cells = pd.DataFrame(
        {
            "along_m": np.arange(8.0),
            "chargeability_mv_v": charge,
            "chargeability_mv_v_member_01": charge,
            "cell_m": [12.5] * 4 + [50.0] * 4,
            "doi_ip_index": 0.1,
        }
    )
    section = inventory_sections.SectionModel(
        line_id="T-L1",
        path=Path("T-L1_Model_v01.parquet"),
        metadata={},
        cells=cells,
        threshold_mv_v=12.0,
        chargeable_min_mv_v=8.0,
        dois={"reference_pair": "doi_ip_index"},
        judged="reference_pair",
        doi_threshold=0.4,
        members=("member_01",),
        support=ModelSupport.from_fields({}),
        electrode_spacing_m=25.0,
        resistivity_split_ohm_m=None,
        set_aside=section_set_aside(cells, {}, (0.0, 7.0), ("member_01",)),
    )
    (member,) = [
        level
        for variant, _values, level in inventory._section_variants(section)
        if variant.family == "member"
    ]
    # Half the cells read 30 mV/V in 625 of the section's 10,625 m2.
    assert np.percentile(charge, 90) == pytest.approx(30.0)
    assert member == pytest.approx(12.0)


def _row_body(body_id: str, cells: int, east: float = 0.0) -> inventory.ModelBodies:
    """A magnetic model whose one body is a row of 25 m cells running east from ``east``."""

    lattice = inventory.Lattice((east, 0.0, 0.0), CELL, (1, 1, cells))
    owner = np.arange(cells).reshape(lattice.shape)
    body = inventory.InventoryBody(
        body_id=body_id,
        kind="3-D volume",
        method="magnetic",
        model_key=f"MAG:{body_id}",
        model="SCALAR",
        scope=body_id,
        record={},
        variants=[],
        ranges={"length_m": {"base": cells * CELL}, "depth_to_top_m": {"base": 10.0}},
        points=lattice.centres(owner >= 0),
        cell=CELL,
        attitude={"shape": "volume", "shape_class": "blob-like"},
    )
    return inventory.ModelBodies(
        key=body.model_key,
        bodies=[body],
        facts={},
        lattice=lattice,
        owner=owner,
        keep=np.ones(cells, dtype=bool),
    )


def _crossing_line(east: float) -> inventory.ModelBodies:
    """A 2.5-D line running north at ``east`` that constrains its whole plane and found no
    chargeable zone."""

    north = np.arange(-100.0 + SECTION_CELL / 2, 100.0, SECTION_CELL)
    elevation = np.arange(-50.0 + SECTION_CELL / 2, 50.0, SECTION_CELL)
    shape = (len(elevation), len(north))
    return inventory.ModelBodies(
        key="IP2D:T-L1",
        bodies=[],
        facts={},
        painted={
            "_v0": np.full(shape, 2.0),
            "easting": np.full(shape, east),
            "northing": np.broadcast_to(north[None, :], shape),
            "elevation_axis": elevation,
            "cell": SECTION_CELL,
        },
    )


def test_a_body_the_other_method_reached_in_part_is_partly_tested_not_separate():
    from mining_pipeline.core.interpretation.body_assessment import body_observations
    from mining_pipeline.core.interpretation.body_relations import (
        TESTED_SHARE,
        RelationRule,
        relate_bodies,
    )

    # One line crosses near the west end of each row and found nothing. Within 50 m of its
    # plane lie six cells: three quarters of the short row and 15 % of the long one.
    short, long, far = _row_body("SHORT", 8), _row_body("LONG", 40), _row_body("FAR", 8, 5_000.0)
    rule = RelationRule(adjacent_distance_m=50.0, basis="test")
    _pairs, relations = relate_bodies([short, long, far], [_crossing_line(100.0)], rule)
    assert TESTED_SHARE == 0.5
    assert relations["SHORT"]["relation"] == "separate"
    assert relations["SHORT"]["tested_share"] == pytest.approx(0.75)
    assert relations["LONG"]["relation"] == "partly_tested"
    assert relations["LONG"]["tested_share"] == pytest.approx(0.15)
    assert relations["LONG"]["covering_models"] == ["IP2D:T-L1"]
    assert relations["FAR"]["relation"] == "untested"
    assert relations["FAR"]["tested_share"] == 0.0 and relations["FAR"]["covering_models"] == []
    assert "at least 50 %" in rule.statement() and "partly tested" in rule.statement()

    # Only the body the line tested is scored as not chargeable; a part says nothing of the rest.
    cuts = {
        "shape": {},
        "size": {"small_below_m": 100.0, "large_from_m": 500.0},
        "top": {"buried_from_m": 50.0},
    }
    scored = {
        key: body_observations(model.bodies[0], relations[key], {}, None, cuts)["ip"]
        for key, model in (("SHORT", short), ("LONG", long), ("FAR", far))
    }
    assert scored == {"SHORT": ("not_chargeable",), "LONG": None, "FAR": None}


# --------------------------------------------------------------------------- the whole inventory

HYPOTHESES = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "interpretation"
    / "nergui_undur_deposit_hypotheses.json"
)
SECTION_CELL = 12.5
#: Chargeable bands at signed distances from the magnetic sheet's mid-plane: one inside the
#: sheet, one just beyond it, one in ground the magnetic model constrains but far from the
#: sheet, and one in ground it does not constrain at all.
ZONES = {
    "overlapping": (-40.0, 40.0, 20.0, 100.0),
    "adjacent": (105.0, 140.0, 18.0, 1000.0),
    "separate": (-235.0, -195.0, 16.0, 300.0),
    "untested": (-480.0, -330.0, 15.0, 300.0),
}


def _write_section(root: Path, *, line_id: str = "T-L1") -> Path:
    folder = root / "ip"
    folder.mkdir(parents=True, exist_ok=True)
    along, elevation = np.meshgrid(
        np.arange(SECTION_CELL / 2, 800.0, SECTION_CELL),
        np.arange(ORIGIN[2] + SECTION_CELL / 2, TOP, SECTION_CELL),
    )
    along, elevation = along.ravel(), elevation.ravel()
    easting = ORIGIN[0] + along
    northing = np.full(along.shape, CENTRE[1])
    offset = (np.column_stack((easting, northing, elevation)) - CENTRE) @ _normal(45.0, 90.0)
    charge = np.full(along.shape, 2.0)
    resistivity = np.full(along.shape, 300.0)
    for low, high, value, rho in ZONES.values():
        inside = (offset >= low) & (offset <= high)
        charge[inside] = value
        resistivity[inside] = rho
    shallow = np.where(elevation >= 450.0, 0.1, 0.9)
    frame = pd.DataFrame(
        {
            "line_id": line_id,
            "along_m": along,
            "elevation_m": elevation,
            "depth_m": TOP - elevation,
            "cell_m": SECTION_CELL,
            "resistivity_ohm_m": resistivity,
            "chargeability_mv_v": charge,
            "doi_index": 0.1,
            "doi_ip_index": 0.1,
            "doi_dc_index": 0.1,
            "sensitivity_doi_ip_index": shallow,
            "sensitivity_doi_dc_index": shallow,
            "in_core": True,
            "easting": easting,
            "northing": northing,
            "chargeability_mv_v_member_01": 1.1 * charge,
            "resistivity_ohm_m_member_01": resistivity,
            "sensitivity_doi_ip_index_member_01": 0.1,
            "sensitivity_doi_dc_index_member_01": 0.1,
        }
    )
    model = folder / f"Test_IP_Inversion_{line_id.replace('-', '_')}_Model_v01.parquet"
    frame.to_parquet(model)
    # Pole-pole readings from electrodes at either end of the section's cells.
    pd.DataFrame(
        {
            "x_a": [0.0, 400.0],
            "x_m": [400.0, 800.0],
            "x_b": 99999.99,
            "x_n": 99999.99,
            "remote_b": True,
            "remote_n": True,
            "use_ip": True,
        }
    ).to_parquet(str(model).replace("_Model_v01.parquet", "_Data_v01.parquet"))
    pair = {"usable": True, "method": "reference pair"}
    metadata = {
        "line_id": line_id,
        "electrode_spacing_m": 25.0,
        "dc": {"status": "FIT_TARGET_REACHED"},
        "ip": {"status": "FIT_TARGET_REACHED"},
        "settings": {"doi": True, "chargeable_min_mv_v": 8.0},
        "depth_of_investigation": {
            "dc": pair,
            "ip": pair,
            "threshold": 0.4,
            "basis": {"dc": "reference_pair", "ip": "reference_pair"},
        },
        "chargeable_zones": {"threshold_mv_v": 10.0},
        "class_section": {"resistivity_split_ohm_m": 500.0},
        "sensitivity_ensemble": {
            "members": [{"accepted": True, "member_field_suffix": "member_01"}]
        },
    }
    Path(str(model).replace("_Model_v01.parquet", "_Metadata_v01.json")).write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    return model


def _spec(root: Path, *, geochemistry: dict | None = None) -> Path:
    paths = _write_scope(root, constrained_m=150.0)
    section = _write_section(root)
    spec = {
        "project": "Test",
        "epsg": EPSG,
        "magnetics": {
            "scopes": [
                {
                    "scope": "block_MAG_B01",
                    "scalar": str(paths["scalar"]),
                    "metadata": str(paths["metadata"]),
                }
            ],
            "basis": "synthetic sheet",
        },
        "ip": {
            "section_models": [str(section.parent / "*_Model_v01.parquet")],
            "basis": "synthetic line",
        },
        "relation": {"adjacent_distance_m": 100.0, "basis": "four electrode spacings"},
        "rock_classes": {"basis": "scalar susceptibility"},
        "sheets": {"basis": "every variant draws it, or it may carry a decision"},
        "hypotheses": str(HYPOTHESES),
    }
    if geochemistry is not None:
        spec["geochemistry"] = geochemistry
    path = root / "inventory.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


@pytest.fixture
def built(tmp_path):
    from mining_pipeline.engine.workflows.body_inventory import execute

    output = tmp_path / "out"
    result = execute(_spec(tmp_path), output)
    manifest = json.loads((output / "Body_Inventory.json").read_text(encoding="utf-8"))
    table = pd.read_csv(output / "Body_Inventory.csv")
    return result, manifest, table, output


def _zone_at(manifest, offset_low: float, offset_high: float) -> dict:
    for body in manifest["bodies"]:
        record = body["record"]
        if body["kind"] != "2.5-D section":
            continue
        point = np.array(
            [
                record["centroid_easting_m"],
                record["centroid_northing_m"],
                record["centroid_elevation_m"],
            ]
        )
        offset = float((point - CENTRE) @ _normal(45.0, 90.0))
        if offset_low - 15.0 <= offset <= offset_high + 15.0:
            return body
    raise AssertionError(f"no zone between {offset_low} and {offset_high} m")


@pytest.mark.licence_config
def test_each_body_says_how_it_stands_to_the_other_method(built):
    _result, manifest, _table, _output = built
    sheet = next(body for body in manifest["bodies"] if body["body_id"] == "B01-SCALAR-01")
    assert sheet["relation"]["relation"] == "overlapping"
    for name, (low, high, _value, _rho) in ZONES.items():
        assert _zone_at(manifest, low, high)["relation"]["relation"] == name, name
    adjacent = _zone_at(manifest, *ZONES["adjacent"][:2])["relation"]
    assert 0.0 < adjacent["gap_m"] <= 100.0
    assert "100 m" in manifest["relation_rule"]
    assert "four electrode spacings" in manifest["relation_rule"]


@pytest.mark.licence_config
def test_rock_classes_join_the_magnetic_model_to_the_section(built):
    _result, manifest, _table, output = built
    import geopandas as gpd

    cells = gpd.read_file(output / "Body_Inventory.gpkg", layer="rock_class_cells")
    found = set(cells["rock_class"])
    assert {"magnetite_sulphide", "magnetite_skarn", "silicified_disseminated"} <= found
    assert "unconstrained" in found
    sheet = next(body for body in manifest["bodies"] if body["body_id"] == "B01-SCALAR-01")
    shares = sheet["rock_classes"]["shares"]
    assert shares["magnetite_sulphide"] > 0 and shares["magnetite_skarn"] > 0
    assert sum(shares.values()) == pytest.approx(1.0)
    adjacent = _zone_at(manifest, *ZONES["adjacent"][:2])
    assert adjacent["rock_classes"]["dominant"] == "silicified_disseminated"
    meanings = {item["key"]: item["meaning"] for item in manifest["rock_classes"]["classes"]}
    assert "sulphide" in meanings["silicified_disseminated"]


@pytest.mark.licence_config
def test_the_sheet_is_scored_as_a_skarn_by_the_declared_hypotheses(built):
    _result, manifest, table, _output = built
    sheet = next(body for body in manifest["bodies"] if body["body_id"] == "B01-SCALAR-01")
    scored = sheet["hypotheses"]
    assert scored["top"] == "skarn_lens"
    assert sum(scored["probabilities"].values()) == pytest.approx(1.0)
    assert scored["contributions"]["ip"]["observed"] == ["chargeable_conductive"]
    low, high = scored["variant_span"]["skarn_lens"]
    assert low <= scored["probabilities"]["skarn_lens"] <= high
    row = table.set_index("body_id").loc["B01-SCALAR-01"]
    assert row["top_hypothesis"] == "skarn_lens"
    assert "Skarn lens" in row["hypothesis_summary"]
    untested = _zone_at(manifest, *ZONES["untested"][:2])
    # No magnetic model reaches it, so its magnetic evidence is left out, not scored as absent.
    assert "magnetic" not in untested["hypotheses"]["contributions"]


@pytest.mark.licence_config
def test_the_product_has_one_sheet_per_body_and_no_resource_figure(built):
    result, manifest, table, output = built
    assert result["bodies"] == len(manifest["bodies"]) == len(table)
    bundle = json.loads((output / "Body_Inventory_Scientific_Figures.json").read_text("utf-8"))
    assert len(bundle["pages"]) == manifest["sheets"]["count"] == len(table)
    forbidden = ("tonn", "grade", "density", "resource")
    columns = [column for column in table.columns if column != "no_resource_statement"]
    assert not [column for column in columns if any(word in column for word in forbidden)]
    # A 3-D body's volume is given, the anomaly's on its cells; a 2.5-D zone has none.
    volumes = table[table["kind"] == "3-D volume"]
    assert {"volume_m3", "volume_m3_low", "volume_m3_high", "cells", "cell_m"} <= set(table)
    assert (volumes["volume_m3"] == volumes["cells"] * volumes["cell_m"] ** 3).all()
    assert table[table["kind"] != "3-D volume"]["volume_m3"].isna().all()
    import pyogrio

    layers = {name for name, _kind in pyogrio.list_layers(output / "Body_Inventory.gpkg")}
    assert {"volume_bodies", "section_zones", "body_variants", "body_relations"} <= layers
    cells = pd.read_parquet(output / "Body_Inventory_Cells.parquet")
    assert set(cells["body_id"]) == set(table["body_id"])
    patterns = manifest["sources"]["ip_section_patterns"]
    assert len(patterns) == 1 and len(patterns[0]["matched"]) == 1


@pytest.mark.licence_config
def test_a_section_zone_carries_its_doi_and_member_spread(built):
    _result, manifest, _table, _output = built
    zone = _zone_at(manifest, *ZONES["overlapping"][:2])
    families = {variant["family"] for variant in zone["variants"]}
    assert families == {"cutoff", "doi", "member"}
    bottom = zone["ranges"]["depth_to_bottom_m"]
    # The sensitivity DOI here stops at 450 m elevation, so that family lifts the zone's base.
    assert bottom["families"]["doi"][0] < bottom["base"]
    assert zone["attitude"]["shape"] == "section"
    assert "length_m" not in zone["ranges"]


def test_a_section_cell_past_the_electrodes_or_at_a_bound_is_in_no_zone(tmp_path):
    """The inventory reads a section by the drill calculation's rules, the base model and each
    member by its own bounds, and records how many cells each rule set aside."""

    import math

    model = _write_section(tmp_path)
    # Electrodes 25 m apart from 50 to 750 m along. The core runs from 6.25 to 793.75 m, so its
    # four columns at either end lie within two spacings past the end electrodes.
    pd.DataFrame(
        {
            "x_a": [50.0, 400.0],
            "x_m": [400.0, 750.0],
            "x_b": 99999.99,
            "x_n": 99999.99,
            "remote_b": True,
            "remote_n": True,
            "use_ip": True,
        }
    ).to_parquet(str(model).replace("_Model_v01.parquet", "_Data_v01.parquet"))
    metadata_path = Path(str(model).replace("_Model_v01.parquet", "_Metadata_v01.json"))
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    bounds = {"dc": [math.log(1e-5), math.log(10.0)], "ip": [0.0, 0.5]}
    for fit in ("dc", "ip"):
        metadata[fit]["bounds"] = bounds[fit]
    (member,) = metadata["sensitivity_ensemble"]["members"]
    member.update({f"{fit}_fit": {"bounds": bounds[fit]} for fit in ("dc", "ip")})
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    frame = pd.read_parquet(model)
    floor = ((frame.along_m == 406.25) & (frame.elevation_m == 506.25)).to_numpy()
    ceiling = ((frame.along_m == 306.25) & (frame.elevation_m == 606.25)).to_numpy()
    frame.loc[floor, ["resistivity_ohm_m", "resistivity_ohm_m_member_01"]] = 0.1
    # The member alone is held at the ceiling: each model is judged by its own values.
    frame.loc[ceiling, "chargeability_mv_v_member_01"] = 500.0
    frame.to_parquet(model)

    section = inventory_sections.section_model(model)
    outside = ~section.cells["along_m"].between(50.0, 750.0).to_numpy()
    for variant, values, _level in inventory._section_variants(section):
        assert np.isnan(values[outside | floor]).all(), variant.name
        assert np.isnan(values[ceiling]).all() == (variant.family == "member"), variant.name
    result = inventory.section_inventory(section)
    # 2,048 cells in 64 columns of 32, all inside the judged DOI.
    assert result.facts["electrode_span_m"] == [50.0, 750.0]
    assert result.facts["set_aside_cells"] == {
        "base": {
            "outside_electrode_span": 256,
            "at_resistivity_bound": 1,
            "at_chargeability_bound": 0,
        },
        "member_01": {
            "outside_electrode_span": 256,
            "at_resistivity_bound": 1,
            "at_chargeability_bound": 1,
        },
    }
    assert result.facts["without_recorded_bounds"] == []
    assert result.bodies
    for body in result.bodies:
        along, rows = np.asarray(body.along, dtype=float), np.asarray(body.rows)
        assert ((along >= 50.0) & (along <= 750.0)).all(), body.body_id
        assert not np.isin(rows, np.flatnonzero(floor)).any(), body.body_id


# --------------------------------------------------------------------------- the pieces


def _hypothesis_document() -> dict:
    return json.loads(HYPOTHESES.read_text(encoding="utf-8"))


@pytest.mark.licence_config
def test_the_declared_hypotheses_are_proper_and_every_number_has_its_basis():
    from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses

    model = hypotheses.load_hypotheses(HYPOTHESES)
    assert set(model.keys) == {
        "porphyry_stockwork",
        "skarn_lens",
        "buried_intrusion",
        "ag_base_metal_vein",
        "epithermal_ag_au",
        "greisen",
        "intrusion_related_gold",
        "barren_lithology",
    }
    assert sum(model.priors.values()) == pytest.approx(1.0)
    assert set(model.elements["Au"]) == set(model.keys)
    for name, levels in hypotheses.EVIDENCE.items():
        for key in model.keys:
            assert sum(model.likelihoods[name][key][level] for level in levels) == pytest.approx(1)
    for key, item in model.hypotheses.items():
        assert item["prior_basis"] and set(item["expected"]) >= {"geometry", "magnetic", "ip"}, key


@pytest.mark.licence_config
@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda doc: doc["hypotheses"]["greisen"].update(prior=0.5), "priors sum"),
        (lambda doc: doc["hypotheses"]["greisen"].pop("prior_basis"), "prior_basis"),
        (lambda doc: doc["evidence"]["shape"].pop("basis"), "no basis"),
        (
            lambda doc: doc["evidence"]["ip"]["likelihood"]["greisen"].update(not_chargeable=0.9),
            "sums to",
        ),
        (lambda doc: doc["evidence"]["size"]["cuts"].pop("small_below_m"), "small_below_m"),
    ],
)
def test_an_improper_or_unexplained_hypothesis_table_is_refused(change, message):
    from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses

    document = _hypothesis_document()
    change(document)
    with pytest.raises(ValueError, match=message):
        hypotheses.hypotheses_from(document)


@pytest.mark.licence_config
def test_unobserved_evidence_is_left_out_and_partial_evidence_sums_its_levels():
    from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses

    model = hypotheses.load_hypotheses(HYPOTHESES)
    prior = hypotheses.posterior(model, {"shape": None, "ip": None}, {"Mo": None})
    assert prior["probabilities"] == pytest.approx(model.priors)
    assert prior["contributions"] == {}
    both = hypotheses.posterior(
        model, {"ip": ("chargeable_conductive", "chargeable_resistive")}, {}
    )
    expected = {
        key: model.priors[key]
        * (
            model.likelihoods["ip"][key]["chargeable_conductive"]
            + model.likelihoods["ip"][key]["chargeable_resistive"]
        )
        for key in model.keys
    }
    total = sum(expected.values())
    assert both["probabilities"] == pytest.approx({k: v / total for k, v in expected.items()})
    molybdenum = hypotheses.posterior(model, {}, {"Mo": True})
    assert molybdenum["probabilities"]["porphyry_stockwork"] > model.priors["porphyry_stockwork"]
    assert molybdenum["contributions"]["element Mo"]["relative"]["porphyry_stockwork"] > 1.0


@pytest.mark.licence_config
def test_gold_tells_the_epithermal_and_intrusion_related_readings_from_the_silver_halo():
    from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses

    model = hypotheses.load_hypotheses(HYPOTHESES)
    # Silver alone cannot choose between the two readings of DH-3694-26, so the halo, with
    # the larger prior, stays ahead; gold beside the silver turns it to the epithermal vein.
    silver = hypotheses.posterior(model, {}, {"Ag": True})["probabilities"]
    assert silver["epithermal_ag_au"] > model.priors["epithermal_ag_au"]
    assert silver["ag_base_metal_vein"] > silver["epithermal_ag_au"]
    gold = hypotheses.posterior(model, {}, {"Ag": True, "Au": True})["probabilities"]
    assert gold["epithermal_ag_au"] > gold["ag_base_metal_vein"]
    tungsten = hypotheses.posterior(model, {}, {"W": True, "Au": True, "Bi": True})
    assert tungsten["top"] == "intrusion_related_gold"


def test_elements_near_a_body_are_stated_by_fence_never_by_grade():
    from mining_pipeline.core.interpretation import body_geochemistry

    composites = pd.DataFrame(
        {
            "hole_id": ["H1", "H1", "H1", "H2", "H3"],
            "from_m": [0.0, 4.0, 8.0, 0.0, 0.0],
            "to_m": [4.0, 8.0, 12.0, 4.0, 4.0],
            "element": ["Mo", "Mo", "Cu", "Ag", "Mo"],
            "source": "lab",
            "value": [0.03, 0.02, 0.01, 0.0, 0.5],
            "censored_bound": [0.0, 0.0, 0.0, 20.0, 0.0],
            "unit": ["%", "%", "%", "g/t", "%"],
            "easting": [0.0, 0.0, 0.0, 10.0, 5000.0],
            "northing": 0.0,
            "elevation_m": 0.0,
        }
    )
    fences = {
        "Mo": {"threshold": 0.01, "unit": "%"},
        "Cu": {"threshold": 0.1, "unit": "%"},
        "Ag": {"threshold": 10.0, "unit": "g/t"},
        "Zn": {"threshold": 0.5, "unit": "%"},
    }
    states = body_geochemistry.element_states(
        composites, np.zeros((1, 3)), 25.0, reach_m=50.0, fences=fences
    )
    assert states["Mo"]["state"] == "anomalous"
    assert states["Mo"]["intervals"] == ["H1 0-8 m"]
    assert states["Cu"]["state"] == "below"
    # Below detection with a limit above the fence: neither anomalous nor below it.
    assert states["Ag"]["state"] == "open"
    assert states["Zn"]["state"] is None
    assert body_geochemistry.element_evidence(states) == {
        "Mo": True,
        "Cu": False,
        "Ag": None,
        "Zn": None,
    }
    text = body_geochemistry.association_text(states)
    assert "Mo above 0.01 % in H1 0-8 m" in text and "0.03" not in text
    with pytest.raises(ValueError, match="ppm"):
        body_geochemistry.element_states(
            composites.assign(unit="ppm"),
            np.zeros((1, 3)),
            25.0,
            reach_m=50.0,
            fences={"Mo": {"threshold": 0.01, "unit": "%"}},
        )


def test_every_rock_class_follows_from_its_three_cuts():
    from mining_pipeline.core.interpretation.rock_classes import classify

    charge = np.array([20, 2, 20, 20, 20, 2, 20])
    resistivity = np.array([100, 100, 100, 1000, 100, 100, 100])
    kappa = np.array([0.05, 0.05, 0.001, 0.001, 0.001, 0.001, 0.05])
    ip = np.array([True, True, True, True, True, True, False])
    dc = np.array([True, True, True, True, False, True, True])
    classes = classify(
        charge,
        resistivity,
        kappa,
        ip_constrained=ip,
        dc_constrained=dc,
        magnetic_constrained=np.ones(7, bool),
        chargeable_mv_v=10.0,
        split_ohm_m=500.0,
        magnetic_level=0.04,
    )
    assert classes.tolist() == [
        "magnetite_sulphide",
        "magnetite_skarn",
        "sulphide_rich",
        "silicified_disseminated",
        "chargeable_unresolved",
        "background",
        "unconstrained",
    ]


def test_a_drill_region_lists_the_inventory_bodies_it_meets():
    from mining_pipeline.core.interpretation.region_bodies import bodies_in_regions
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    grid = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(10, 10, 10))
    cells = pd.DataFrame(
        {
            "body_id": ["A", "A", "B"],
            "kind": "3-D volume",
            "easting": [5.0, 15.0, 85.0],
            "northing": [5.0, 5.0, 5.0],
            "elevation_m": [5.0, 5.0, 5.0],
        }
    )
    cells.attrs["bodies"] = {"A": {"top_hypothesis": "skarn_lens", "relation": "overlapping"}}
    region = np.array([(0 * 10 + 0) * 10 + 0])
    table = bodies_in_regions(cells, {"R1": region}, grid, reach_m=80.0)
    rows = table.set_index("body_id")
    assert rows.loc["A", "shared_cells"] == 1
    assert rows.loc["A", "body_share_in_region"] == pytest.approx(0.5)
    assert rows.loc["A", "top_hypothesis"] == "skarn_lens"
    assert rows.loc["B", "shared_cells"] == 0
    assert rows.loc["B", "gap_m"] == pytest.approx(75.0)
    assert bodies_in_regions(cells, {"R1": region}, grid, reach_m=0.0)["body_id"].tolist() == ["A"]


@pytest.mark.licence_config
def test_drilling_reads_the_inventory_product_with_its_body_summaries(built):
    from mining_pipeline.products.body_inventory import read_inventory_cells

    _result, manifest, _table, output = built
    for path in (output, output / "Body_Inventory.json", output / "Body_Inventory_Cells.parquet"):
        cells = read_inventory_cells(path)
        assert set(cells.attrs["bodies"]) == {body["body_id"] for body in manifest["bodies"]}
    assert cells.attrs["bodies"]["B01-SCALAR-01"]["top_hypothesis"] == "skarn_lens"


@pytest.mark.licence_config
def test_the_checked_in_inventory_specifications_name_only_read_keys():
    from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
    from mining_pipeline.engine.phase_registry import operation_spec

    folder = Path(__file__).resolve().parents[1] / "config" / "interpretation"
    specs = sorted(folder.glob("*_body_inventory.json"))
    assert specs
    for path in specs:
        spec = json.loads(path.read_text(encoding="utf-8"))
        assert set(spec) <= (
            operation_spec("interpretation.body-inventory").native_keys or frozenset()
        )
        hypotheses.load_hypotheses(path.parent / spec["hypotheses"])
        assert spec["relation"]["basis"] and spec["relation"]["adjacent_distance_m"] > 0
        for scope in spec["magnetics"]["scopes"]:
            pair = scope.get("reference_pair")
            assert pair is None or pair["basis"]


@pytest.mark.licence_config
def test_the_operation_binds_every_file_its_specification_reads(project, tmp_path):
    from mining_pipeline.engine.workflows.operations import resolve_operation

    cfg, register, work = project
    spec = _spec(tmp_path)
    invocation = work / "operation.json"
    invocation.write_text(json.dumps({"source_spec": str(spec)}), encoding="utf-8")
    operation = resolve_operation("interpretation.body-inventory", invocation)
    operation.bind_context(cfg, register)
    bound = {Path(item.path).resolve() for item in operation.input_candidates() if item.path}
    declared = json.loads(spec.read_text(encoding="utf-8"))
    assert Path(declared["magnetics"]["scopes"][0]["scalar"]).resolve() in bound
    assert Path(declared["magnetics"]["scopes"][0]["metadata"]).resolve() in bound
    assert HYPOTHESES.resolve() in bound
    assert any(path.name.endswith("_Metadata_v01.json") and "IP" in path.name for path in bound)
    declared["unread"] = True
    spec.write_text(json.dumps(declared), encoding="utf-8")
    with pytest.raises(ValueError, match="unread"):
        resolve_operation("interpretation.body-inventory", invocation)


def _chargeability_fit(tmp_path):
    """A joint 3-D model's chargeability fit holding a sheet dipping 45 degrees east, judged by its
    reference-pair DOI and carrying the sensitivity DOI beside it."""

    import pyvista as pv

    folder = tmp_path / "inversion" / "IP_3D"
    folder.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=tuple(n + 1 for n in SHAPE_XYZ), spacing=(CELL, CELL, CELL), origin=ORIGIN
    )
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    offset = (centres - CENTRE) @ _normal(45.0, 90.0)
    near = np.abs(offset) <= 300.0
    grid.cell_data["chargeability_mv_v"] = np.where(np.abs(offset) <= 40.0, 25.0, 2.0)
    grid.cell_data["depth_below_surface_m"] = TOP - centres[:, 2]
    grid.cell_data["in_core"] = near.astype(float)
    grid.cell_data["sensitivity"] = np.ones(len(centres))
    grid.cell_data["doi_ip_index"] = np.full(len(centres), 0.1)
    grid.cell_data["sensitivity_doi_ip_index"] = np.where(centres[:, 2] >= CENTRE[2], 0.1, 0.9)
    model_path = folder / "IP_3D_Chargeability_Model_v01.vtu"
    grid.cast_to_unstructured_grid().save(str(model_path))
    pair = {"usable": True, "method": "reference pair"}
    metadata = {
        "scope": "IP_3D",
        "dc": {"status": "FIT_TARGET_REACHED"},
        "ip": {"status": "FIT_TARGET_REACHED"},
        "settings": {"doi": True},
        "depth_of_investigation": {
            "dc": pair,
            "ip": pair,
            "threshold": 0.4,
            "basis": {"dc": "reference_pair", "ip": "reference_pair"},
        },
        "depth_core_m": 400.0,
        "lines": [],
    }
    (volume,) = inventory_volumes.ip_volume_models(model_path, metadata)
    return volume


def test_a_3d_chargeability_body_is_drawn_and_related_like_a_magnetic_one(tmp_path):
    from mining_pipeline.core.interpretation.body_relations import RelationRule, relate_bodies

    volume = _chargeability_fit(tmp_path)
    assert volume.judged == "reference_pair" and set(volume.dois) == {
        "reference_pair",
        "sensitivity",
    }
    electrical = inventory.volume_inventory(volume)
    body = electrical.bodies[0]
    assert body.body_id == "IP3D-01" and body.method == "electrical"
    assert body.record["depth_caveat"].startswith("DC/IP inversion")
    assert {item["family"] for item in body.variants} == {"cutoff", "doi"}
    (magnetic_model,) = _models(_write_scope(tmp_path))
    magnetic = inventory.volume_inventory(magnetic_model)
    pairs, relations = relate_bodies(
        [magnetic], [electrical], RelationRule(adjacent_distance_m=50.0, basis="test")
    )
    assert relations["IP3D-01"]["relation"] == "overlapping"
    assert relations["B01-SCALAR-01"]["partners"] == ["IP3D-01"]
    assert pairs[0]["shared_ip_cells"] > 0


def test_a_joint_model_s_cells_held_at_a_bound_are_left_out_of_its_bodies_and_counted(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.interpretation.section_cells import (
        CHARGEABILITY_AT_BOUND,
        RESISTIVITY_AT_BOUND,
    )
    from tests.helpers.ip import _write_ip3d_scope

    metadata = {
        "dc": {"status": "FIT_TARGET_REACHED"},
        "ip": {"status": "FIT_TARGET_REACHED"},
        "depth_of_investigation": {"threshold": 0.4, "basis": {"ip": "sensitivity"}},
    }
    _write_ip3d_scope(tmp_path, metadata, doi_value=0.1)
    path = tmp_path / "inversion" / "IP_3D" / "IP_3D_Chargeability_Model_v01.vtu"
    (plain,) = inventory_volumes.ip_volume_models(path, metadata)
    # A model written before the runs marked their held cells sets none aside.
    assert inventory.volume_inventory(plain).facts["cells_set_aside"] is None
    model = pv.read(path)
    centres = np.asarray(model.cell_centers().points, dtype=float)
    i, j, k = (np.floor((centres[:, a] - model.bounds[2 * a]) / 25.0).astype(int) for a in range(3))
    hot = (i >= 2) & (i < 6) & (j >= 2) & (j < 6) & (k >= 1) & (k < 3)
    # The chargeable block's east column sits at the chargeability ceiling and its west column at
    # a resistivity bound, as the run marked them.
    ceiling, limit = hot & (i == 5), hot & (i == 2)
    model.cell_data[CHARGEABILITY_AT_BOUND] = ceiling.astype(float)
    model.cell_data[RESISTIVITY_AT_BOUND] = limit.astype(float)
    model.save(path)
    (volume,) = inventory_volumes.ip_volume_models(path, metadata)
    result = inventory.volume_inventory(volume)
    assert result.facts["cells_set_aside"] == {
        "at_resistivity_bound": 8,
        "at_chargeability_bound": 8,
    }
    assert result.facts["cells_held_at_bound"] == 16
    assert not (result.keep & (ceiling | limit)).any()
    assert (result.keep & hot).sum() == 16
    # No body is drawn over a held cell.
    assert result.owner is not None and result.lattice is not None
    owner = result.owner.reshape(-1)
    for body in result.bodies:
        assert not (ceiling | limit)[owner[result.lattice.locate(body.points)]].any()


def test_a_body_cut_off_by_its_depth_of_investigation_gets_no_plane(tmp_path):
    from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses

    def broad(centres):
        lateral = (np.abs(centres[:, 0] - CENTRE[0]) <= 300) & (
            np.abs(centres[:, 1] - CENTRE[1]) <= 200
        )
        return np.where(lateral & (centres[:, 2] >= 400.0), 0.05, 0.001)

    def upper_half(centres):
        return np.where(centres[:, 2] >= 500.0, 0.1, 0.9)

    paths = _write_scope(tmp_path, values=broad, sensitivity_doi=upper_half)
    (model,) = _models(paths, reference_pair={"usable": False, "basis": "test"})
    body = inventory.volume_inventory(model).bodies[0]
    attitude = body.attitude
    # The sheet runs on below 500 m, but the data stop seeing there: its flat base and its
    # thickness are those of the depth of investigation.
    assert attitude["open_at_depth"] and attitude["base_open_fraction"] == pytest.approx(1.0)
    assert attitude["shape"] == "open"
    assert attitude["dip_deg"] is None and attitude["true_thickness_m"] is None
    assert "open at depth" in attitude["basis"]
    assert hypotheses.shape_level(attitude["shape"], attitude["shape_class"], None, {}) is None


@pytest.mark.licence_config
def test_only_persistent_or_decision_eligible_bodies_get_a_sheet(tmp_path):
    from mining_pipeline.engine.workflows.body_inventory import execute

    spec = _spec(tmp_path)
    # The line misses its resistivity fit, so its zones can carry no decision: only those
    # every variant draws keep a sheet. The magnetic model fits and stays eligible.
    for path in (tmp_path / "ip").glob("*_Metadata_v01.json"):
        metadata = json.loads(path.read_text(encoding="utf-8"))
        metadata["dc"]["status"] = "MISFIT_ABOVE_TARGET"
        path.write_text(json.dumps(metadata), encoding="utf-8")
    output = tmp_path / "out"
    result = execute(spec, output)
    manifest = json.loads((output / "Body_Inventory.json").read_text(encoding="utf-8"))
    table = pd.read_csv(output / "Body_Inventory.csv", keep_default_na=False)
    sheets = manifest["sheets"]
    assert sheets["minimum_persistence"] == 1.0 and sheets["decision_use"] == ["eligible"]
    assert "may carry a decision" in sheets["statement"]
    selected = sheets["bodies"]
    assert result["sheets"] == sheets["count"] == len(selected)
    assert 0 < len(selected) < len(table)
    assert sheets["without_sheet"] == len(table) - len(selected)
    for row in table.to_dict("records"):
        reasons = selected.get(row["body_id"], [])
        assert row["sheet"] == "; ".join(reasons)
        persistent = float(row["persistence"]) == 1.0
        eligible = row["decision_use"] == "eligible"
        assert bool(reasons) == (persistent or eligible), row["body_id"]
        if persistent:
            assert any(reason.startswith("persistent") for reason in reasons)
        if eligible:
            assert "decision use eligible" in reasons
    # A zone a variant removes and whose line is diagnostic only: in the table, no sheet.
    left_out = table[table["sheet"] == ""]
    assert (left_out["decision_use"] == "diagnostic_only").all()
    assert (left_out["persistence"].astype(float) < 1.0).all()
    bundle = json.loads((output / "Body_Inventory_Scientific_Figures.json").read_text("utf-8"))
    assert len(bundle["pages"]) == len(selected)
    cells = pd.read_parquet(output / "Body_Inventory_Cells.parquet")
    assert set(cells["body_id"]) == set(table["body_id"])


def test_a_sheet_rule_needs_a_proper_share_and_its_basis():
    from mining_pipeline.core.interpretation.body_assessment import SheetRule

    with pytest.raises(ValueError, match="minimum_persistence"):
        SheetRule(minimum_persistence=0.0, decision_uses=("eligible",), basis="b")
    with pytest.raises(ValueError, match="basis"):
        SheetRule(minimum_persistence=1.0, decision_uses=("eligible",), basis=" ")
    rule = SheetRule.from_spec(
        {"minimum_persistence": 0.75, "decision_use": ["eligible"], "basis": "b"}
    )
    body = inventory.InventoryBody(
        body_id="X",
        kind="3-D volume",
        method="magnetic",
        model_key="k",
        model="MVI",
        scope="s",
        record={"decision_use": "diagnostic_only"},
        variants=[{"present": True}] * 3 + [{"present": False}],
        ranges={},
        points=np.zeros((1, 3)),
        cell=25.0,
    )
    assert body_stability.persistence(body) == 0.75
    assert rule.reasons(body) == ["persistent: detected in 3 of the 4 variants that test something"]
    body.variants = [{"present": True}, {"present": False}]
    assert rule.reasons(body) == []
    body.record["decision_use"] = "eligible"
    assert rule.reasons(body) == ["decision use eligible"]
    # A cutoff that draws the body at its own level is no test: a body only such cutoffs draw
    # has no persistence and is not called persistent.
    body.record["decision_use"] = "diagnostic_only"
    body.variants = [{"present": True, "coincides_with": "base"}] * 2
    assert body_stability.persistence(body) is None and rule.reasons(body) == []
    body.variants = [{"present": True, "coincides_with": "base"}, {"present": False}]
    assert body_stability.persistence(body) == 0.0
    assert "variants that test something" in rule.statement()


def test_a_joint_chargeability_fits_bodies_keep_to_its_runs_chargeable_threshold():
    from mining_pipeline.core.interpretation.target_table import chargeability_level_floor

    view = {"chargeable_threshold_mv_v": 8.0, "chargeable_floor_mv_v": 8.0}
    floor = chargeability_level_floor(view)
    # Altan Jim's joint model reached its 90th percentile at 5.09 mV/V; its run called nothing
    # under 8 mV/V chargeable, so no body is drawn under it.
    population = np.r_[np.full(90, 2.0), np.full(10, 5.09)]
    assert floor.level(population, 90.0, nominal=True) == 8.0
    assert floor.facts(population)["level_set_by"] == "floor"
    assert "8 mV/V" in floor.basis and "chargeability definition" in floor.basis
    assert "90th percentile by volume" in floor.nominal_basis
    # A fit above its floor is cut at its own percentile, which its threshold already is.
    above = np.r_[np.full(80, 2.0), np.full(20, 13.0)]
    assert chargeability_level_floor({"chargeable_threshold_mv_v": 12.55}).level(
        above, 90.0, nominal=True
    ) == pytest.approx(13.0)
    assert chargeability_level_floor({}).value is None
    assert chargeability_level_floor({}).nominal is None


def test_a_cutoff_under_a_fits_recorded_threshold_is_held_to_its_definitions_floor_alone():
    """T_nominal = max(T_physical, Q90, the recorded threshold); T_variant(q) = max(T_physical,
    Q_q). Held to the recorded threshold, as before 10 December 2026, the 80th-percentile cutoff
    of a fit whose threshold lay above its 80th percentile was its body level again."""

    from mining_pipeline.core.interpretation.target_table import chargeability_level_floor

    floor = chargeability_level_floor(
        {"chargeable_threshold_mv_v": 12.0, "chargeable_floor_mv_v": 8.0}
    )
    assert (floor.value, floor.nominal) == (8.0, 12.0)
    # Q80 5.2, Q90 10.5 and Q95 15 mV/V.
    population = np.r_[np.full(80, 4.0), np.full(10, 10.0), np.full(10, 15.0)]
    level = floor.level(population, 90.0, nominal=True)
    assert level == 12.0 and floor.facts(population)["level_set_by"] == "recorded threshold"
    assert "recorded chargeable threshold of 12" in floor.lead(population, "mV/V")
    p80, p95 = floor.bracket(population, level)
    assert (p80["level"], p80["set_by"], p80["coincides_with"]) == (8.0, "floor", None)
    assert p80["percentile_value"] == pytest.approx(5.2)
    assert (p95["level"], p95["set_by"], p95["coincides_with"]) == (15.0, "percentile", None)
    # The nominal level is not the variants' minimum, and no level is under the physical floor.
    assert p80["level"] < level < p95["level"]
    uniform = np.full(100, 3.0)
    assert [item["level"] for item in floor.bracket(uniform, 12.0)] == [8.0, 8.0]
    assert [item["coincides_with"] for item in floor.bracket(uniform, 12.0)] == [
        None,
        "cutoff p80",
    ]


def test_a_bodys_peak_depth_median_and_supporting_lines():
    values = np.array([9.0, 12.0, 12.0, 10.0, np.nan])
    depths = np.array([20.0, 80.0, 60.0, 40.0, 10.0])
    # Of two equal peaks the shallower is the peak's depth.
    assert inventory._peak_and_median(values, depths) == {
        "value_median": 11.0,
        "peak_depth_m": 60.0,
    }
    assert inventory._peak_and_median(np.array([np.nan]), np.array([5.0]))["peak_depth_m"] is None
    reach = {
        "A": (np.array([[0.0, 0.0], [1000.0, 0.0]]), 50.0),
        "B": (np.array([[0.0, 100.0], [1000.0, 100.0]]), 50.0),
        "C": (np.array([[0.0, 400.0], [1000.0, 400.0]]), 50.0),
    }
    # Cells 25 m wide 40 m north of A: within A's reach, and within B's by half a cell.
    points = np.array([[500.0, 40.0, 1000.0], [525.0, 40.0, 1000.0]])
    assert inventory_volumes.supporting_lines(points, reach, 25.0) == ("A", "B")
    assert inventory_volumes.supporting_lines(points, {}, 25.0) == ()


def test_the_line_reach_is_the_runs_own_footprint_width():
    metadata = {
        "lines": [
            {
                "line_id": line,
                "electrode_spacing_m": 50.0,
                "stations": [
                    {"station_m": 0.0, "easting": 0.0, "northing": north},
                    {"station_m": 500.0, "easting": 500.0, "northing": north},
                ],
            }
            for line, north in (("A", 0.0), ("B", 200.0), ("R", 400.0))
        ],
        "line_separations_m": [
            {"lines": ["A", "B"], "nearest_m": 200.0},
            {"lines": ["B", "R"], "nearest_m": 200.0},
            {"lines": ["A", "R"], "nearest_m": 400.0},
        ],
    }
    reach = inventory_volumes._line_reach(metadata, ["A", "B"])
    # Half the 200 m between the fit's lines, kept within half to two electrode spacings.
    assert set(reach) == {"A", "B"} and reach["A"][1] == 100.0
    np.testing.assert_array_equal(reach["B"][0], [[0.0, 200.0], [500.0, 200.0]])
