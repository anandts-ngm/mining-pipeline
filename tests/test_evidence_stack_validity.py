"""Unsupported predictions cannot become evidence through a product handoff."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
import pyvista as pv

from mining_pipeline.core.interpretation.volume_stack import (
    EvidenceVolume,
    VoxelGrid,
    stack_evidence,
    volume_layer,
)
from mining_pipeline.engine.workflows.evidence_stack import (
    _geology_layer,
    _one_ip_layer,
    write_evidence_stack,
)


@pytest.mark.parametrize("status", ["ITERATION_LIMIT", "MISFIT_ABOVE_TARGET", "UNRECORDED"])
def test_failed_magnetic_fit_contributes_no_stack_evidence(tmp_path, status):
    scope = tmp_path / "inversion" / "block_B01"
    scope.mkdir(parents=True)
    model = pv.ImageData(dimensions=(3, 3, 3), spacing=(50, 50, 50), origin=(0, 0, 0))
    model.cell_data["susceptibility_si"] = np.full(8, 0.02)
    model.cell_data["doi_index"] = np.full(8, 0.1)
    model.cast_to_unstructured_grid().save(scope / "block_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "model_quality": {"scalar": {"status": status}},
                "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
            }
        ),
        encoding="utf-8",
    )
    result = write_evidence_stack(
        tmp_path, tmp_path / "stack", data_prefix="T", epsg=32649, blocks=("B01",)
    )
    records = pd.read_parquet(tmp_path / "stack" / "B01_evidence_stack.parquet")
    summary = json.loads(result.summary.read_text(encoding="utf-8"))["blocks"]["B01"]
    assert records.empty
    assert summary["magnetics"]["decision_use"] == "diagnostic_only"
    assert status in summary["magnetics"]["decision_basis"]
    assert summary["stack"]["fully_agreeing_cells"] == 0
    assert result.corroborated_cells["B01"] == 0


def _geological_model(tmp_path, support=None, *, terrain=None, bound=True):
    from mining_pipeline.core.geology.geological_model import UNIT_TABLE, ModelSettings
    from mining_pipeline.core.geology.model_provenance import (
        model_identity,
        output_identity,
        seal_model_manifest,
    )
    from mining_pipeline.core.spatial.vector_io import write_attribute_table

    model = pv.ImageData(dimensions=(5, 2, 3), spacing=(50, 50, 50), origin=(0, 0, 0))
    model.cell_data["unit_index"] = np.array([1, 1, 2, 2] * 2)
    model.cell_data["scenario_01_unit_index"] = np.array([1, 1, 2, 2] * 2)
    model.cell_data["above_ground"] = np.zeros(8)
    if support is not None:
        model.cell_data["geological_support"] = np.tile(support, 2)
    if terrain is not None:
        model.cell_data["terrain_support"] = np.tile(terrain, 2)
    model.cast_to_unstructured_grid().save(tmp_path / "T_Phase11_Geological_Model_v01.vtu")
    metadata = {
        "units": [
            {"unit_index": 1, "kind": "intrusive"},
            {"unit_index": 2, "kind": "sediment"},
        ],
        "scenarios": [{"field": "scenario_01_unit_index"}],
        "caveat": "Literal geological support handoff, not real observations.",
        "voxels": "T_Phase11_Geological_Model_v01.vtu",
    }
    if bound:
        package = tmp_path / "T_Phase11_Geological_Model_v01.gpkg"
        frame = pd.DataFrame(metadata["units"])
        write_attribute_table(frame, package, UNIT_TABLE)
        ground = np.where(terrain, 100.0, np.nan) if terrain is not None else np.full(4, np.nan)
        metadata["provenance"] = model_identity(
            geology=frame,
            terrain_samples=np.column_stack((np.arange(4) * 50 + 25, np.full(4, 25), ground)),
            target_epsg=32649,
            settings=ModelSettings(scenarios=False),
        )
        metadata["output_integrity"] = output_identity([package, tmp_path / metadata["voxels"]])
        metadata = seal_model_manifest(metadata)
    (tmp_path / "T_Phase11_Geological_Model_v01.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )


def test_missing_terrain_columns_never_support_geological_evidence(tmp_path):
    _geological_model(tmp_path, [1, 1, 0, 1], terrain=[1, 1, 0, 1])
    layer, below_ground, facts = _geology_layer(
        tmp_path, VoxelGrid((0, 0, 0), 50, (4, 1, 2)), data_prefix="T"
    )
    assert layer is not None and facts is not None
    assert not below_ground[2].any()
    assert not layer.support[2].any() and not layer.present[2].any()


def test_cover_qualification_does_not_remove_valid_ground_for_surface_observations(tmp_path):
    _geological_model(tmp_path, [1, 1, 0, 1], terrain=[1, 1, 1, 1])
    layer, below_ground, _facts = _geology_layer(
        tmp_path, VoxelGrid((0, 0, 0), 50, (4, 1, 2)), data_prefix="T"
    )
    assert below_ground.all()
    assert layer is not None
    assert not layer.support[2].any()


def test_legacy_model_without_terrain_validity_is_explicitly_unassessed(tmp_path):
    _geological_model(tmp_path)
    layer, below_ground, facts = _geology_layer(
        tmp_path, VoxelGrid((0, 0, 0), 50, (4, 1, 2)), data_prefix="T"
    )
    assert layer is None and not below_ground.any() and facts is not None
    assert facts["decision_use"] == "not_assessed"
    assert "validity" in facts["excluded"]


def test_support_masks_without_bound_provenance_cannot_supply_geological_votes(tmp_path):
    _geological_model(tmp_path, [1, 1, 1, 1], terrain=[1, 1, 1, 1], bound=False)
    layer, below_ground, facts = _geology_layer(
        tmp_path, VoxelGrid((0, 0, 0), 50, (4, 1, 2)), data_prefix="T"
    )
    assert layer is None and not below_ground.any() and facts is not None
    assert facts["decision_use"] == "not_assessed"
    assert "provenance" in facts["excluded"].lower()


def test_absent_geological_terrain_does_not_invent_surface_elevation(tmp_path):
    layer, below_ground, facts = _geology_layer(
        tmp_path, VoxelGrid((0, 0, 0), 50, (4, 1, 2)), data_prefix="T"
    )
    assert layer is None and not below_ground.any() and facts is not None
    assert "terrain" in facts["excluded"].lower()


def test_crossing_ip_lines_count_as_one_line_of_evidence():
    grid = VoxelGrid((0.0, 0.0, 0.0), 50.0, (3, 3, 1))
    survey_line = np.zeros(grid.shape, dtype=bool)
    survey_line[:, 1, 0] = True
    tie_line = np.zeros(grid.shape, dtype=bool)
    tie_line[1, :, 0] = True
    lines = [
        EvidenceVolume("IP A", "section", survey_line, survey_line),
        EvidenceVolume("IP B", "section", tie_line, tie_line),
    ]
    magnetics = volume_layer("magnetics", np.ones(grid.shape, bool), np.ones(grid.shape, bool))

    merged = _one_ip_layer(lines)
    table = stack_evidence(grid, [magnetics, *merged])

    assert [layer.name for layer in merged] == ["IP sections (2 lines)"]
    crossing = table[(table["easting_m"] == 75.0) & (table["northing_m"] == 75.0)]
    assert crossing[["present", "support"]].to_numpy().tolist() == [[2, 2]]
    assert int(table["support"].max()) == 2
