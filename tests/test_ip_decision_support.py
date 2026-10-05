"""An electrical model that missed its fit or lost its DOI stays drawable but supports no decision."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip.model_support import electrical_model_support

EPSG = 32649
PREFIX = "XV_Test"
DOI_REASON = "Conductivity background did not achieve the configured fit target."


def _metadata(dc="FIT_TARGET_REACHED", ip="FIT_TARGET_REACHED", *, doi="computed") -> dict:
    pair = {"usable": True, "method": "reference pair"}
    records = {
        "computed": {"dc": pair, "ip": pair},
        "failed": {
            "dc": pair,
            "ip": {"usable": False, "method": "reference pair", "reason": DOI_REASON},
        },
        "disabled": {
            "dc": {"usable": False, "method": "not computed"},
            "ip": {"usable": False, "method": "not computed"},
        },
    }
    return {
        "dc": {"status": dc, "normalised_rms": 1.0},
        "ip": {"status": ip, "normalised_rms": 1.0},
        "settings": {"doi": doi != "disabled"},
        "depth_of_investigation": {**records[doi], "threshold": 0.4},
    }


@pytest.mark.parametrize(
    ("metadata", "use", "doi_state"),
    [
        (_metadata(), "eligible", "computed"),
        (_metadata(doi="disabled"), "eligible", "disabled"),
        (_metadata(dc="ITERATION_LIMIT", doi="failed"), "diagnostic_only", "failed"),
        (_metadata(ip="MISFIT_ABOVE_TARGET"), "diagnostic_only", "computed"),
        (_metadata(doi="failed"), "diagnostic_only", "failed"),
        ({"dc": {}, "ip": {}}, "diagnostic_only", "unrecorded"),
    ],
)
def test_decision_use_follows_the_models_own_fit_and_doi_record(metadata, use, doi_state):
    support = electrical_model_support(metadata)
    assert (support.decision_use, support.doi_state) == (use, doi_state)


def test_the_basis_names_every_reason_a_model_is_diagnostic_only():
    support = electrical_model_support(_metadata(dc="ITERATION_LIMIT", doi="failed"))
    assert "DC fit ITERATION_LIMIT" in support.decision_basis
    assert DOI_REASON in support.decision_basis
    assert support.fit_status == "DC ITERATION_LIMIT; IP FIT_TARGET_REACHED"
    disabled = electrical_model_support(_metadata(doi="disabled"))
    assert "not assessed" in disabled.decision_basis


def _legacy(dc_phi: float, dc_target: float, ip_phi: float, ip_target: float) -> dict:
    """A record from before fit statuses: misfits and targets only, one resistivity DOI."""

    return {
        "dc": {"phi_d": dc_phi, "target_phi_d": dc_target, "normalised_rms": 1.0},
        "ip": {"phi_d": ip_phi, "target_phi_d": ip_target, "normalised_rms": 1.0},
        "depth_of_investigation": {
            "method": "two smooth resistivity inversions with reference models",
            "threshold": 0.4,
            "constrained_fraction_of_core": 0.41,
        },
    }


def test_a_record_written_before_fit_statuses_is_judged_by_its_own_misfit_and_target():
    """The delivered ZN-L6 and ZN-L5 records, by their recorded numbers."""

    reached = electrical_model_support(_legacy(525.4, 802, 592.0, 802))
    assert reached.decision_use == "eligible"
    assert reached.doi_state == "resistivity_only"
    assert "derived from the recorded misfit" in reached.fit_status
    assert "only a resistivity DOI" in reached.decision_basis

    missed = electrical_model_support(_legacy(2134.3, 804, 629.5, 804))
    assert missed.decision_use == "diagnostic_only"
    assert "DC fit MISFIT_ABOVE_TARGET" in missed.decision_basis

    blank = electrical_model_support({"dc": {"phi_d": None}, "ip": {}})
    assert blank.fit_status == "DC UNRECORDED; IP UNRECORDED"


def test_a_refused_reference_pair_names_the_reference_that_failed():
    metadata = _metadata()
    metadata["depth_of_investigation"]["ip"] = {
        "usable": False,
        "method": "reference pair",
        "runs": {"low": {"status": "FIT_TARGET_REACHED"}, "high": {"status": "ITERATION_LIMIT"}},
    }
    support = electrical_model_support(metadata)
    assert support.decision_use == "diagnostic_only"
    assert "high reference ITERATION_LIMIT" in support.decision_basis


def _write_ip3d_scope(root: Path, metadata: dict, *, doi_value: float) -> Path:
    import pyvista as pv

    scope = root / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(9, 9, 5), spacing=(25.0, 25.0, 25.0), origin=(600_000.0, 5_000_000.0, 600.0)
    )
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    i, j, k = (np.floor((centres[:, a] - grid.origin[a]) / 25.0).astype(int) for a in range(3))
    # One chargeable block of 32 cells, an eighth of the model, so the 90th-percentile level
    # falls inside it and the table contours one body.
    hot = (i >= 2) & (i < 6) & (j >= 2) & (j < 6) & (k >= 1) & (k < 3)
    values = 1.0 + 0.01 * np.arange(len(centres))
    values[hot] = 10.0 + 0.01 * np.arange(int(hot.sum()))
    grid.cell_data["chargeability_mv_v"] = values
    grid.cell_data["depth_below_surface_m"] = 700.0 - centres[:, 2]
    grid.cell_data["sensitivity"] = np.ones(len(centres))
    grid.cell_data["doi_index"] = np.full(len(centres), doi_value)
    grid.cell_data["in_core"] = np.ones(len(centres))
    grid.cast_to_unstructured_grid().save(str(scope / "IP_3D_Chargeability_Model_v01.vtu"))
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                **metadata,
                "depth_core_m": 300.0,
                "lines": [{"line_id": "T1"}],
                "chargeable_threshold_mv_v": 5.0,
            }
        ),
        encoding="utf-8",
    )
    return root


def test_a_3d_model_that_missed_its_fit_keeps_its_bodies_but_not_their_decision_use(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    failed = _write_ip3d_scope(
        tmp_path / "failed",
        _metadata(dc="ITERATION_LIMIT", doi="failed"),
        doi_value=float("nan"),
    )
    passed = _write_ip3d_scope(tmp_path / "passed", _metadata(), doi_value=0.1)

    failed_targets, _masks, _lattices, failed_facts = target_table.ip3d_targets(failed)
    passed_targets, _masks, _lattices, passed_facts = target_table.ip3d_targets(passed)

    assert failed_targets, "a failed fit must still be drawable"
    assert passed_targets
    assert {t.decision_use for t in failed_targets} == {"diagnostic_only"}
    assert {t.doi_state for t in failed_targets} == {"failed"}
    assert all("DC fit ITERATION_LIMIT" in t.decision_basis for t in failed_targets)
    assert {t.decision_use for t in passed_targets} == {"eligible"}
    # No DOI mask was applied to the failed model, so its level basis must not claim one.
    assert all("DOI <=" not in t.level_basis for t in failed_targets)
    assert all("DOI <= 0.4" in t.level_basis for t in passed_targets)
    assert failed_facts["IP_3D:IP3D"]["model_support"]["decision_use"] == "diagnostic_only"
    assert failed_facts["IP_3D:IP3D"]["doi_applied"] is False
    assert passed_facts["IP_3D:IP3D"]["doi_applied"] is True
    row = target_table.target_row(failed_targets[0])
    assert row["decision_use"] == "diagnostic_only" and row["fit_status"].startswith("DC ")


def _section_cells(line_id: str, *, northing: float, doi: float) -> pd.DataFrame:
    along = np.arange(5.0, 400.0, 10.0)
    elevation = np.arange(605.0, 700.0, 10.0)
    a, z = np.meshgrid(along, elevation)
    a, z = a.ravel(), z.ravel()
    chargeability = np.where((a > 150) & (a < 250) & (z > 640) & (z < 680), 20.0, 2.0)
    return pd.DataFrame(
        {
            "line_id": line_id,
            "along_m": a,
            "elevation_m": z,
            "depth_m": 700.0 - z,
            "cell_m": 10.0,
            "resistivity_ohm_m": 100.0,
            "chargeability_mv_v": chargeability,
            "doi_index": doi,
            "in_core": True,
            "easting": 600_000.0 + a,
            "northing": northing,
        }
    )


def _write_section_collection(root: Path, lines: dict[str, tuple[str, dict, float, float]]) -> Path:
    """A delivered 2.5-D collection; ``lines`` maps line id to (file stem, metadata, northing, doi)."""

    import geopandas as gpd
    from shapely.geometry import LineString

    root.mkdir(parents=True)
    rows = []
    for line_id, (stem, metadata, northing, doi) in lines.items():
        base = root / f"{PREFIX}_Phase11_IP_Inversion_{stem}"
        _section_cells(line_id, northing=northing, doi=doi).to_parquet(
            f"{base}_Model_v01.parquet", index=False
        )
        pd.DataFrame({"line_id": [line_id], "r_ohm": [1.0]}).to_parquet(
            f"{base}_Data_v01.parquet", index=False
        )
        Path(f"{base}_Metadata_v01.json").write_text(
            json.dumps(
                {
                    **metadata,
                    "line_id": line_id,
                    "array": "pole-pole",
                    "chargeable_zones": {"threshold_mv_v": 10.0, "count": 1},
                }
            ),
            encoding="utf-8",
        )
        rows.append(
            {
                "line_id": line_id,
                "array": "pole-pole",
                "readings": 1,
                "chargeable_threshold_mv_v": 10.0,
                "geometry": LineString([(600_000.0, northing), (600_400.0, northing)]),
            }
        )
    gpd.GeoDataFrame(rows, geometry="geometry", crs=f"EPSG:{EPSG}").to_file(  # ty: ignore[no-matching-overload]
        root / f"{PREFIX}_Phase11_IP_Inversion_v01.gpkg", layer="ip_inversion_line", driver="GPKG"
    )
    return root


def test_section_targets_carry_each_lines_own_fit_state_and_resolve_any_line_id(tmp_path):
    """The writer names files by its own token, so a line id with a space must still resolve."""

    from mining_pipeline.core.interpretation import target_table

    root = _write_section_collection(
        tmp_path / "deliverables",
        {
            "ZN-L8": ("ZN_L8", _metadata(dc="ITERATION_LIMIT", doi="failed"), 5_000_000.0, np.nan),
            "ZN L9": ("ZN_L9", _metadata(), 5_000_300.0, 0.1),
        },
    )

    targets, cells, geometry = target_table._section_targets_for(root, PREFIX)

    by_line = {line: [t for t in targets if t.line_id == line] for line in ("ZN-L8", "ZN L9")}
    assert all(by_line.values()), "every delivered line yields its zone"
    assert set(geometry) == {"ZN-L8", "ZN L9"}
    assert set(cells) == {t.target_id for t in targets}
    assert {t.decision_use for t in by_line["ZN-L8"]} == {"diagnostic_only"}
    assert {t.decision_use for t in by_line["ZN L9"]} == {"eligible"}
    assert all(t.doi_state == "failed" for t in by_line["ZN-L8"])


def _line(line_id: str, metadata: dict, *, easting: float, northing: float):
    from mining_pipeline.core.ip.contracts import LineInversion

    zones = pd.DataFrame(
        [
            {
                "zone_id": f"{line_id}-IP01",
                "line_id": line_id,
                "easting": easting,
                "northing": northing,
                "depth_from_m": 40.0,
                "chargeability_max_mv_v": 25.0,
            }
        ]
    )
    return LineInversion(
        line_id=line_id,
        array="pole-pole",
        readings=pd.DataFrame(),
        cells=pd.DataFrame(),
        zones=zones,
        metadata=metadata,
    )


def test_followup_proposals_cite_only_decision_eligible_ip_zones():
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.ip.contracts import IpInversionSupport
    from mining_pipeline.products import magnetic_followup

    model = IpInversionSupport(
        lines=(
            _line(
                "ZN-L8",
                _metadata(dc="ITERATION_LIMIT", doi="failed"),
                easting=600_020.0,
                northing=5_000_000.0,
            ),
            _line("ZN-L9", _metadata(), easting=600_150.0, northing=5_000_000.0),
        )
    )
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"drill_hole_id": ["MSC-01"], "priority": [1]},
        geometry=[Point(600_000.0, 5_000_000.0)],
        crs=f"EPSG:{EPSG}",
    )

    tagged = magnetic_followup._with_nearest_ip_zone(collars, model)

    assert tagged.iloc[0]["nearest_ip_zone"] == "ZN-L9-IP01"
    assert tagged.iloc[0]["nearest_ip_zone_distance_m"] == pytest.approx(150.0)
    notes = magnetic_followup._ip_support_notes(model)
    assert len(notes) == 1 and notes[0].startswith("IP line ZN-L8 not used")
    assert "DC fit ITERATION_LIMIT" in notes[0]


def test_the_evidence_stack_counts_only_decision_eligible_ip_lines(tmp_path):
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows import evidence_stack

    root = _write_section_collection(
        tmp_path / "deliverables",
        {
            "ZN-L8": ("ZN_L8", _metadata(dc="ITERATION_LIMIT", doi="failed"), 5_000_000.0, np.nan),
            "ZN L9": ("ZN_L9", _metadata(), 5_000_300.0, 0.1),
        },
    )
    voxels = VoxelGrid((600_000.0, 4_999_900.0, 600.0), 25.0, (16, 20, 4))

    layers, facts = evidence_stack._ip_layers(root, voxels, data_prefix=PREFIX)

    assert [layer.name for layer in layers] == ["IP ZN L9"]
    by_line = {fact["line_id"]: fact for fact in facts}
    assert by_line["ZN L9"]["decision_use"] == "eligible"
    assert by_line["ZN-L8"]["decision_use"] == "diagnostic_only"
    assert "DC fit ITERATION_LIMIT" in by_line["ZN-L8"]["excluded"]


@pytest.mark.parametrize("doi", [0.9, float("nan")])
def test_ip_cells_outside_recorded_doi_support_cannot_vote(tmp_path, doi):
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows import evidence_stack

    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", _metadata(), 5_000_000.0, doi)}
    )
    voxels = VoxelGrid((600_000.0, 4_999_987.5, 600.0), 25.0, (16, 1, 4))
    layers, facts = evidence_stack._ip_layers(root, voxels, data_prefix=PREFIX)
    assert sum(int(layer.support.sum()) for layer in layers) == 0
    assert sum(int(layer.present.sum()) for layer in layers) == 0
    assert facts[0]["depth_support"] == ("not_assessed" if np.isnan(doi) else "unsupported")


def test_report_summary_distinguishes_geometry_from_qualified_corroboration():
    from mining_pipeline.engine.workflows import target_reports

    overlaps = [
        {"decision_use": "diagnostic_only", "independent_corroboration": False},
        {
            "decision_use": "eligible",
            "independent_corroboration": False,
            "acquisition_relationship": "same_acquisition_consistency",
        },
        {"decision_use": "eligible", "independent_corroboration": True},
    ]
    lines = target_reports.summary_lines([], [], overlaps, scope="Test")
    assert any("1 qualified independent" in line for line in lines)
    assert any("1 same-acquisition" in line for line in lines)
    assert any("1 diagnostic or unassessed" in line for line in lines)


def test_ip_support_is_the_finite_core_cell_footprint_not_a_global_depth_floor(tmp_path):
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows import evidence_stack

    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", _metadata(), 5_000_000.0, 0.1)}
    )
    model_path = root / f"{PREFIX}_Phase11_IP_Inversion_L1_Model_v01.parquet"
    model = pd.DataFrame(
        {
            "line_id": "L1",
            "along_m": [12.5, 37.5, 62.5, 87.5, 112.5, 37.5],
            "easting": [600_012.5, 600_037.5, 600_062.5, 600_087.5, 600_112.5, 600_037.5],
            "northing": 5_000_000.0,
            "elevation_m": [612.5, 612.5, 612.5, 612.5, 612.5, 587.5],
            "cell_m": 25.0,
            "chargeability_mv_v": [20.0, 20.0, 20.0, np.nan, 20.0, 20.0],
            "doi_index": [0.3, 0.8, 0.1, 0.1, 0.1, 0.1],
            "in_core": [True, True, False, True, True, True],
        }
    )
    model.to_parquet(model_path, index=False)
    voxels = VoxelGrid((600_000.0, 4_999_987.5, 600.0), 25.0, (4, 1, 2))
    layers, _facts = evidence_stack._ip_layers(root, voxels, data_prefix=PREFIX)
    expected = np.zeros(voxels.shape, dtype=bool)
    expected[0, 0, 0] = True
    assert len(layers) == 1
    np.testing.assert_array_equal(layers[0].support, expected)
    np.testing.assert_array_equal(layers[0].present, expected)


@pytest.mark.parametrize("doi,agreements", [(0.3, 4), (0.9, 0), (-0.1, 0)])
def test_public_stack_counts_only_supported_ip_corroboration(tmp_path, doi, agreements):
    import pyvista as pv

    from mining_pipeline.engine.workflows.evidence_stack import write_evidence_stack

    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", _metadata(), 5_000_000.0, doi)}
    )
    scope = root / "inversion/block_B01"
    scope.mkdir(parents=True)
    model = pv.ImageData(
        dimensions=(9, 3, 3), spacing=(50, 50, 50), origin=(600_000.0, 4_999_950.0, 600.0)
    )
    model.cell_data["susceptibility_si"] = np.full(model.n_cells, 0.02)
    model.cell_data["doi_index"] = np.full(model.n_cells, 0.1)
    model.cast_to_unstructured_grid().save(scope / "block_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
                "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
            }
        )
    )
    result = write_evidence_stack(
        root, tmp_path / "stack", data_prefix=PREFIX, epsg=EPSG, blocks=("B01",)
    )
    assert result.corroborated_cells["B01"] == agreements
    records = pd.read_parquet(tmp_path / "stack/B01_evidence_stack.parquet")
    # Two eastings (175 and225m), both columns 25m from the line, one elevation (675m)
    # intersect the literal 150..250m,640..680m chargeable rectangle in the section.
    assert int(((records["support"] == 2) & (records["present"] == 2)).sum()) == agreements


def test_unassessed_body_qualification_is_not_a_decision_headline():
    from mining_pipeline.engine.workflows import target_reports

    lines = target_reports.summary_lines(
        [
            {"target_id": "UNKNOWN", "volume_m3": 9.0, "decision_use": "not_assessed"},
            {"target_id": "ELIGIBLE", "volume_m3": 2.0, "decision_use": "eligible"},
        ],
        [],
        [],
        scope="Test",
    )
    assert any(line.startswith("Largest body ELIGIBLE") for line in lines)
    assert not any(line.startswith("Largest body UNKNOWN") for line in lines)


@pytest.mark.parametrize("threshold", [0.0, 1.0, -0.1, float("nan")])
def test_invalid_ip_doi_threshold_is_not_assessed_as_supported(threshold):
    from mining_pipeline.core.ip.model_support import electrical_cell_support

    metadata = _metadata()
    metadata["depth_of_investigation"]["threshold"] = threshold
    frame = _section_cells("L1", northing=5_000_000.0, doi=0.0)
    assert not electrical_cell_support(frame, metadata).any()


def test_section_support_fraction_uses_the_recorded_threshold(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", _metadata(), 5_000_000.0, 0.3)}
    )
    targets, cells, _geometry = target_table._section_targets_for(root, PREFIX)
    assert targets and all(target.doi_constrained_fraction == 1.0 for target in targets)
    assert all(frame["decision_supported"].all() for frame in cells.values())


@pytest.mark.parametrize("reversed_geometry", [False, True])
@pytest.mark.parametrize("exterior_cells", [False, True])
def test_bent_ip_section_uses_physical_chainage_and_nonzero_origin_without_tail_support(
    tmp_path, reversed_geometry, exterior_cells
):
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows import evidence_stack

    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", _metadata(), 0.0, 0.3)}
    )
    line_path = root / f"{PREFIX}_Phase11_IP_Inversion_v01.gpkg"
    lines = gpd.read_file(line_path, layer="ip_inversion_line")
    coordinates = [(0, 0), (40, 0), (40, 40)]
    lines.geometry = [LineString(coordinates[::-1] if reversed_geometry else coordinates)]
    lines.to_file(line_path, layer="ip_inversion_line", driver="GPKG")
    model = pd.DataFrame(
        {
            "along_m": np.arange(1005.0, 1080.0, 10.0),
            "elevation_m": 5.0,
            "cell_m": 10.0,
            "easting": [5, 15, 25, 35, 40, 40, 40, 40],
            "northing": [0, 0, 0, 0, 5, 15, 25, 35],
            "in_core": True,
            "doi_ip_index": 0.3,
            "chargeability_mv_v": 20.0,
        }
    )
    if exterior_cells:
        exterior = pd.DataFrame(
            {
                "along_m": [985.0, 995.0, 1085.0, 1095.0],
                "easting": [-15.0, -5.0, 40.0, 40.0],
                "northing": [0.0, 0.0, 45.0, 55.0],
                "elevation_m": 5.0,
                "cell_m": 10.0,
                "in_core": True,
                "doi_ip_index": 0.3,
                "chargeability_mv_v": 20.0,
            }
        )
        model = pd.concat([exterior, model], ignore_index=True)
    model.to_parquet(root / f"{PREFIX}_Phase11_IP_Inversion_L1_Model_v01.parquet", index=False)
    voxels = VoxelGrid((0, -5, 0), 10, (5, 7, 1))
    layers, _facts = evidence_stack._ip_layers(root, voxels, data_prefix=PREFIX)
    expected = np.zeros(voxels.shape, bool)
    expected[:, 0, 0] = True
    expected[3:5, 1:4, 0] = True
    if exterior_cells:
        expected[3:5, 4, 0] = True
    np.testing.assert_array_equal(layers[0].support, expected)
    np.testing.assert_array_equal(layers[0].present, expected)


def test_nonmonotone_ip_chainage_mapping_is_explicitly_unassessed(tmp_path):
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows import evidence_stack

    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", _metadata(), 5_000_000.0, 0.3)}
    )
    pd.DataFrame(
        {
            "along_m": [5.0, 15.0, 25.0],
            "elevation_m": 612.5,
            "cell_m": 25.0,
            "easting": [600_005.0, 600_015.0, 600_010.0],
            "northing": 5_000_000.0,
            "in_core": True,
            "doi_index": 0.3,
            "chargeability_mv_v": 20.0,
        }
    ).to_parquet(root / f"{PREFIX}_Phase11_IP_Inversion_L1_Model_v01.parquet", index=False)
    layers, facts = evidence_stack._ip_layers(
        root, VoxelGrid((600_000, 4_999_987.5, 600), 25, (4, 1, 1)), data_prefix=PREFIX
    )
    assert not layers
    assert facts[0]["depth_support"] == "not_assessed"
    assert "monoton" in facts[0]["excluded"]


def test_3d_ip_target_extraction_honors_the_persisted_horizontal_core(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.interpretation import target_table

    root = _write_ip3d_scope(tmp_path / "scope", _metadata(), doi_value=0.1)
    model_path = root / "inversion/IP_3D/IP_3D_Chargeability_Model_v01.vtu"
    model = pv.read(model_path)
    model.cell_data["in_core"] = np.zeros(model.n_cells)
    model.save(model_path)
    targets, _masks, _lattices, _facts = target_table.ip3d_targets(root)
    assert not targets, "padding outside the persisted electrode footprint is not a target"


@pytest.mark.parametrize("threshold", [None, 0.0, 1.0, 1.2, -0.1, float("nan")])
def test_3d_ip_invalid_recorded_doi_threshold_keeps_diagnostics_without_decision_use(
    tmp_path, threshold
):
    from mining_pipeline.core.interpretation import target_table

    metadata = _metadata()
    metadata["depth_of_investigation"]["threshold"] = threshold
    root = _write_ip3d_scope(tmp_path / "scope", metadata, doi_value=0.1)
    targets, _masks, _lattices, facts = target_table.ip3d_targets(root)
    assert targets
    assert all(target.decision_use == "diagnostic_only" for target in targets)
    assert all("threshold" in target.decision_basis for target in targets)
    assert not facts["IP_3D:IP3D"]["doi_applied"]


@pytest.mark.parametrize("threshold", [None, 1.2, float("nan")])
def test_2d_ip_invalid_recorded_doi_threshold_is_truthfully_unassessed(tmp_path, threshold):
    from mining_pipeline.core.interpretation import target_table

    metadata = _metadata()
    metadata["depth_of_investigation"]["threshold"] = threshold
    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", metadata, 5_000_000.0, 0.1)}
    )
    targets, cells, _geometry = target_table._section_targets_for(root, PREFIX)
    assert targets
    assert all(
        target.decision_use == "diagnostic_only" and np.isnan(target.doi_constrained_fraction)
        for target in targets
    )
    assert all(not frame.decision_supported.any() for frame in cells.values())


def test_legacy_resistivity_doi_does_not_claim_ip_zone_depth_support(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    metadata = _legacy(100.0, 100.0, 100.0, 100.0)
    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", metadata, 5_000_000.0, 0.1)}
    )
    targets, cells, _geometry = target_table._section_targets_for(root, PREFIX)
    assert targets
    assert all(
        target.doi_state == "resistivity_only" and np.isnan(target.doi_constrained_fraction)
        for target in targets
    )
    assert all(not frame.decision_supported.any() for frame in cells.values())


def test_the_report_summary_counts_diagnostic_targets_and_the_basis_names_a_missing_mask():
    from mining_pipeline.engine.workflows import target_reports

    bodies = [
        {"target_id": "IP3D-01", "volume_m3": 9.0, "decision_use": "diagnostic_only"},
        {"target_id": "B01-MVI-01", "volume_m3": 2.0, "decision_use": "not_assessed"},
    ]
    zones = [{"target_id": "ZN-L8-IP01", "decision_use": "diagnostic_only"}]
    lines = target_reports.summary_lines(bodies, zones, [], scope="Licence")
    assert any(line.startswith("2 target(s) marked * come from an inversion") for line in lines)
    # Neither failed nor unassessed bodies may supply a decision headline.
    assert not any(line.startswith("Largest body") for line in lines)

    facts = {
        "level": 10.0,
        "bracket": [9.0, 11.0],
        "octree_cells_interpretable": 10,
        "octree_cells_finite": 20,
        "doi_threshold": 0.4,
        "depth_core_m": 300.0,
    }
    document = {
        "interpretable_model_mask": {"sensitivity_percentile": 25.0},
        "per_model": {
            "IP_3D:IP3D": {**facts, "doi_applied": False},
            "MAG_B01:MVI": {**facts, "doi_applied": True},
        },
    }
    basis = target_reports._basis(document)
    assert "no DOI mask" in basis[0] and "DOI <=" not in basis[0]
    assert "DOI <= 0.4" in basis[1]
