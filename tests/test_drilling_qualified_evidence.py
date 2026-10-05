from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.contracts import Rig, Settings
from mining_pipeline.core.drilling.evidence import Volume, read_volume
from mining_pipeline.core.drilling.planning import _seeds, plan_holes
from mining_pipeline.core.trenching.evidence import ShallowModelEvidence


def _volume():
    import pyvista as pv

    mesh = pv.ImageData(
        dimensions=(3, 3, 3), spacing=(25, 25, 25), origin=(0, 0, -75)
    ).cast_to_unstructured_grid()
    mesh.cell_data["susceptibility_si"] = np.full(mesh.n_cells, 5.0)
    return Volume(
        "synthetic",
        "magnetic",
        mesh,
        "susceptibility_si",
        np.ones(mesh.n_cells, bool),
        1,
        False,
        Path("synthetic.vtu"),
    )


def _chemistry():
    return pd.DataFrame(
        {
            "sample_id": ["A"],
            "method": ["laboratory"],
            "anomalous": [True],
            "easting": [25.0],
            "northing": [25.0],
        }
    )


def _literal_ip_source(tmp_path):
    import json

    import pyvista as pv

    mesh = pv.RectilinearGrid(
        [0.0, 10.0, 20.0, 30.0], [0.0, 10.0], [-60.0, -50.0]
    ).cast_to_unstructured_grid()
    mesh.cell_data["chargeability_mv_v"] = [100.0, 1.0, 1.0]
    mesh.cell_data["doi_dc_index"] = [0.1, 0.1, 0.1]
    mesh.cell_data["doi_ip_index"] = [0.1, 0.1, 0.1]
    mesh.cell_data["in_core"] = [1.0, 1.0, 1.0]
    source = tmp_path / "model.vtu"
    fit = tmp_path / "fit.json"
    fit.write_text(
        json.dumps(
            {
                "dc": {"objective_normalised_rms": 0.8},
                "ip": {"objective_normalised_rms": 0.9},
            }
        ),
        encoding="utf-8",
    )
    return mesh, {
        "path": source,
        "name": "literal",
        "family": "ip",
        "quantity": "chargeability_mv_v",
        "metadata_path": fit,
        "doi_columns": ["doi_dc_index", "doi_ip_index"],
    }


@pytest.mark.parametrize("column", ["doi_dc_index", "doi_ip_index"])
def test_negative_doi_cell_cannot_vote_or_become_a_drill_seed(tmp_path, column):
    mesh, spec = _literal_ip_source(tmp_path)
    mesh.cell_data[column][0] = -0.1
    mesh.save(spec["path"])

    def terrain(x, y):
        return np.zeros_like(x)

    volume = read_volume(spec, terrain=terrain, settings=Settings())
    assert volume.decision_eligible
    assert volume.valid.tolist() == [False, True, True]
    assert volume.threshold == 1
    chemistry = pd.DataFrame(columns=["sample_id", "method", "anomalous"])
    seeds = _seeds([volume], terrain, Settings(), chemistry)
    assert seeds and all(seed[4] != 0 for seed in seeds)
    evidence = ShallowModelEvidence([volume], terrain, 100)
    assert evidence.evaluate(np.array([[5.0, 5.0]]))["ip_support_fraction"] == 0


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -1.0, 2.0])
def test_legacy_core_mask_requires_finite_binary_cell_values(tmp_path, invalid):
    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError

    mesh, spec = _literal_ip_source(tmp_path)
    mesh.cell_data["in_core"][0] = invalid
    mesh.save(spec["path"])
    with pytest.raises(UnsupportedVolumeError, match="binary"):
        read_volume(spec, terrain=lambda x, y: np.zeros_like(x), settings=Settings())


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -0.1, 1.5, True])
def test_model_doi_override_cannot_disable_the_declared_index_domain(tmp_path, invalid):
    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError

    mesh, spec = _literal_ip_source(tmp_path)
    mesh.save(spec["path"])
    with pytest.raises(UnsupportedVolumeError, match="DOI threshold"):
        read_volume(
            dict(spec, doi_threshold=invalid),
            terrain=lambda x, y: np.zeros_like(x),
            settings=Settings(),
        )


@pytest.mark.parametrize("dtype", [bool, np.uint8, float])
@pytest.mark.parametrize("threshold", [0.0, 1.0])
def test_valid_binary_core_and_boundary_doi_cutoffs_remain_supported(tmp_path, dtype, threshold):
    mesh, spec = _literal_ip_source(tmp_path)
    mesh.cell_data["in_core"] = np.array([0, 1, 1], dtype=dtype)
    mesh.cell_data["doi_dc_index"] = [threshold] * 3
    mesh.cell_data["doi_ip_index"] = [threshold] * 3
    mesh.save(spec["path"])
    volume = read_volume(
        dict(spec, doi_threshold=threshold),
        terrain=lambda x, y: np.zeros_like(x),
        settings=Settings(),
    )
    assert volume.decision_eligible
    assert volume.valid.tolist() == [False, True, True]


def test_unqualified_volume_cannot_become_a_drill_seed_or_trench_vote():
    volume = _volume()

    def terrain(x, y):
        return np.zeros_like(x, dtype=float)

    assert _seeds([volume], terrain, Settings(), _chemistry()) == []
    assert ShallowModelEvidence([volume], terrain, 100).models == []


def test_planner_abstains_when_all_models_are_unqualified():
    from shapely.geometry import box

    with pytest.raises(ValueError, match="qualified"):
        plan_holes(
            [_volume()],
            _chemistry(),
            terrain=lambda x, y: np.zeros_like(x),
            boundary=box(-200, -200, 200, 200),
            epsg=32649,
            rigs=[Rig("rig", {"HQ": 500}, 500)],
            settings=replace(Settings(), initial_holes=1, reserve_holes=0),
        )


def test_explicit_diagnostic_qualification_cannot_be_overridden_by_good_fit(tmp_path):
    volume = _volume()
    path = tmp_path / "model.vtu"
    volume.mesh.save(path)
    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError

    with pytest.raises(UnsupportedVolumeError, match="diagnostic"):
        read_volume(
            {
                "path": path,
                "name": "test",
                "family": "magnetic",
                "quantity": "susceptibility_si",
                "normalized_rms": 0.9,
                "qualification": {
                    "fit_status": "FIT_TARGET_REACHED",
                    "doi_state": "failed",
                    "decision_use": "diagnostic_only",
                    "decision_basis": "Requested DOI failed.",
                },
            },
            terrain=lambda x, y: np.zeros_like(x),
            settings=Settings(),
        )


def test_volume_preserves_supplied_identity_uncertainty_and_native_cell_support(tmp_path):
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    path = tmp_path / "model.vtu"
    mesh = _volume().mesh
    mesh.cell_data["in_core"] = np.r_[0, np.ones(mesh.n_cells - 1)]
    mesh.save(path)
    metadata_path = tmp_path / "fit.json"
    metadata_path.write_text('{"fit":{"scalar_normalized_rmse":0.9}}', encoding="utf-8")
    supplied = {
        "source_crs": "EPSG:32649",
        "vertical_datum": "unknown",
        "acquisition_id": "survey-2026",
        "uncertainty": {"state": "unknown"},
        "native_support": {"geometry": "native_model_cells", "cell_size_m": 25},
        "unit": "SI",
        "dataset_manifest": {"dataset_id": "opaque-shared-reference"},
    }
    result = read_volume(
        {
            "path": path,
            "name": "test",
            "family": "magnetic",
            "quantity": "susceptibility_si",
            "metadata_path": metadata_path,
            "scientific_metadata": supplied,
        },
        terrain=lambda x, y: np.zeros_like(x),
        settings=Settings(),
    )
    assert result.decision_eligible
    assert result.unit == "SI"
    assert result.scientific_metadata is not None
    for key, value in supplied.items():
        assert result.scientific_metadata[key] == value
    assert result.scientific_metadata["source_sha256"] == sha256_file(path)
    assert result.scientific_metadata["role"] == "model_prediction"
    assert not result.valid[0]
    assert result.support_masks is not None
    assert not result.support_masks["within_model_core"][0]


def test_point_values_cannot_be_silently_treated_as_cell_measurements(tmp_path):
    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError

    path = tmp_path / "model.vtu"
    mesh = _volume().mesh
    del mesh.cell_data["susceptibility_si"]
    mesh.point_data["susceptibility_si"] = np.ones(mesh.n_points)
    mesh.save(path)
    with pytest.raises(UnsupportedVolumeError, match="cell-associated"):
        read_volume(
            {
                "path": path,
                "name": "test",
                "family": "magnetic",
                "quantity": "susceptibility_si",
                "normalized_rms": 0.9,
            },
            terrain=lambda x, y: np.zeros_like(x),
            settings=Settings(),
        )


def test_diagnostic_surface_observations_do_not_vote_in_integrated_planning():
    from mining_pipeline.core.drilling.integrated_evidence import IntegratedEvidence

    chemistry = pd.concat([_chemistry()] * 3, ignore_index=True)
    chemistry["sample_id"] = ["A", "B", "C"]
    chemistry["element"] = "Cu"
    chemistry["decision_use"] = "diagnostic_only"
    assert IntegratedEvidence(chemistry).contributions([[25, 25]])["surface"][0] == 0


def test_geochemistry_source_locator_and_contract_survive_filtering(tmp_path):
    from mining_pipeline.core.drilling.evidence import read_geochemistry

    path = tmp_path / "samples.csv"
    pd.DataFrame(
        {
            "id": ["control", "sample"],
            "e": [25, 50],
            "n": [25, 50],
            "type": ["CRM", "Routine"],
            "cu": [99, 3],
            "raw_row": [10, 13],
            "qa": ["control", "provisional"],
        }
    ).to_csv(path, index=False)
    values, _ = read_geochemistry(
        [
            {
                "path": path,
                "name": "survey",
                "epsg": 32649,
                "sample_id": "id",
                "easting": "e",
                "northing": "n",
                "routine_column": "type",
                "routine_values": ["Routine"],
                "acquisition_ids": ["field-2026"],
                "original_record_locator_columns": ["raw_row"],
                "qaqc_columns": ["qa"],
                "elements": {"Cu": {"laboratory": "cu", "unit": "ppm"}},
            }
        ],
        target_epsg=32649,
    )
    row = values.iloc[0]
    assert row.source_record_ordinal == 2
    assert row.original_record_locator == '{"raw_row": 13}'
    assert row.qaqc == '{"qa": "provisional"}'
    assert row.acquisition_ids == '["field-2026"]'
    assert values.attrs["scientific_contracts"][0]["evidence_kind"] == "observation"
    assert values.attrs["scientific_contracts"][0]["quantities"][0]["unit"] == "ppm"


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "hash",
        "crs",
        "vertical",
        "qualification",
        "quantity",
        "horizontal_unit",
        "vertical_unit",
        "missing_support",
        "zero_support",
        "nonbinary_support",
        "zero_validity",
        "pending_calibration",
    ],
)
def test_canonical_model_requires_identity_frame_quantity_and_qualification(tmp_path, failure):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.scientific_contract import (
        HashedAsset,
        QualityDeclaration,
        QuantityDeclaration,
        ScientificDatasetContract,
        ScientificProvenance,
        SpatialDeclaration,
    )
    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError

    path = tmp_path / "model.vtu"
    mesh = _volume().mesh
    mesh.cell_data["declared_support"] = np.r_[0, np.ones(mesh.n_cells - 1)]
    mesh.cell_data["declared_validity"] = np.ones(mesh.n_cells)
    if failure == "missing_support":
        del mesh.cell_data["declared_support"]
    elif failure == "zero_support":
        mesh.cell_data["declared_support"] = np.zeros(mesh.n_cells)
    elif failure == "nonbinary_support":
        mesh.cell_data["declared_support"] = np.full(mesh.n_cells, 0.5)
    elif failure == "zero_validity":
        mesh.cell_data["declared_validity"] = np.zeros(mesh.n_cells)
    mesh.save(path)
    sidecar = tmp_path / "fit.json"
    sidecar.write_text('{"fit":{"scalar_normalized_rmse":0.9}}', encoding="utf-8")
    digest = sha256_file(path)
    contract = ScientificDatasetContract(
        family="magnetic",
        representation="mesh",
        evidence_kind="model_prediction",
        quantities=(
            QuantityDeclaration(
                name="susceptibility",
                field="susceptibility_si",
                unit="SI",
                calibration_scale=0.01 if failure == "pending_calibration" else None,
                calibration_offset=1.0 if failure == "pending_calibration" else None,
            ),
        ),
        spatial=SpatialDeclaration(
            source_crs="EPSG:32649",
            processing_crs="EPSG:32648" if failure == "crs" else "EPSG:32649",
            coordinate_convention="easting,northing,elevation; always XY",
            horizontal_unit="ft" if failure == "horizontal_unit" else "m",
            vertical_unit="ft" if failure == "vertical_unit" else "m",
            processing_vertical_datum=None
            if failure == "vertical"
            else "synthetic_local_reference",
            support_kind="cell",
        ),
        quality=QualityDeclaration(
            validity_fields=("declared_validity",),
            support_fields=("declared_support",),
            support_status="recorded",
            decision_qualification="diagnostic_only" if failure == "qualification" else "eligible",
        ),
        acquisition_ids=("synthetic-survey",),
        provenance=ScientificProvenance(
            source_id=digest,
            source_components=(HashedAsset(name="source", sha256=digest),),
            payloads=(
                HashedAsset(
                    name="model", path=path.name, sha256="0" * 64 if failure == "hash" else digest
                ),
            ),
        ),
    )
    spec = {
        "path": path,
        "name": "canonical",
        "family": "magnetic",
        "quantity": "susceptibility_si",
        "processing_crs": "EPSG:32649",
        "metadata_path": sidecar,
        "dataset_manifest": contract,
    }
    if failure == "quantity":
        spec["quantity"] = "magnetization"
    if failure:
        with pytest.raises(UnsupportedVolumeError):
            read_volume(spec, terrain=lambda x, y: np.zeros_like(x), settings=Settings())
    else:
        volume = read_volume(spec, terrain=lambda x, y: np.zeros_like(x), settings=Settings())
        assert volume.decision_eligible
        assert volume.unit == "SI"
        assert volume.scientific_metadata is not None
        assert volume.scientific_metadata["dataset_manifest"] == contract.model_dump(mode="json")
        assert volume.scientific_metadata["acquisition_ids"] == ["synthetic-survey"]
        assert not volume.valid[0]
        assert volume.support_masks is not None
        np.testing.assert_array_equal(
            volume.support_masks["declared_support"], mesh["declared_support"]
        )


@pytest.mark.parametrize(
    "manifest_form",
    [
        "path",
        "instance",
        "dict",
        "wrong_payload",
        "pending_calibration",
        "applied_calibration",
        "wrong_horizontal_unit",
        "axis_unit_name",
    ],
)
def test_canonical_geochemistry_manifest_is_bound_to_consumed_payload(tmp_path, manifest_form):
    import json

    from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract
    from mining_pipeline.core.drilling.evidence import read_geochemistry

    path = tmp_path / "samples.csv"
    pd.DataFrame({"id": ["A"], "e": [25], "n": [25], "cu": [3]}).to_csv(path, index=False)
    spec = {
        "path": path,
        "name": "survey",
        "epsg": 32649,
        "sample_id": "id",
        "easting": "e",
        "northing": "n",
        "elements": {"Cu": {"laboratory": "cu", "unit": "ppm"}},
    }
    baseline, _ = read_geochemistry([spec], target_epsg=32649)
    contract = baseline.attrs["scientific_contracts"][0]
    if manifest_form == "path":
        manifest = tmp_path / "scientific-contract.json"
        manifest.write_text(json.dumps(contract), encoding="utf-8")
    elif manifest_form == "instance":
        manifest = ScientificDatasetContract.model_validate_json(json.dumps(contract))
    else:
        manifest = contract
        if manifest_form == "wrong_payload":
            manifest["provenance"]["payloads"][0]["sha256"] = "0" * 64
        elif manifest_form in ("pending_calibration", "applied_calibration"):
            manifest["quantities"][0].update(
                calibration_scale=0.01,
                calibration_offset=1.0,
                calibration_applied=manifest_form == "applied_calibration",
            )
        elif manifest_form in ("wrong_horizontal_unit", "axis_unit_name"):
            manifest["spatial"]["horizontal_unit"] = (
                "ft" if manifest_form == "wrong_horizontal_unit" else "metre"
            )
    spec["dataset_manifest"] = manifest
    if manifest_form == "wrong_payload":
        with pytest.raises(ValueError, match="payload"):
            read_geochemistry([spec], target_epsg=32649)
    elif manifest_form == "pending_calibration":
        with pytest.raises(ValueError, match="calibration"):
            read_geochemistry([spec], target_epsg=32649)
    elif manifest_form == "wrong_horizontal_unit":
        with pytest.raises(ValueError, match="unit"):
            read_geochemistry([spec], target_epsg=32649)
    else:
        result, _ = read_geochemistry([spec], target_epsg=32649)
        assert result.iloc[0].source_id == baseline.iloc[0].source_id
        assert result.attrs["scientific_contracts"][0] == contract
        assert result.value_ppm.tolist() == [3.0]


def test_trench_support_retains_model_cells_masks_and_source_metadata():
    import json

    volume = _volume()
    volume.qualification = {
        "fit_status": "SYNTHETIC_ASSUMPTION",
        "doi_state": "synthetic_mask",
        "decision_use": "eligible",
        "decision_basis": "Analytical synthetic fixture; no field validation claimed.",
    }
    volume.unit = "SI"
    volume.scientific_metadata = {
        "source_sha256": "1" * 64,
        "acquisition_ids": ["synthetic-survey"],
        "uncertainty": {"kind": "unrecorded"},
        "vertical_datum": "synthetic_local_reference",
    }
    volume.valid[0] = False
    volume.support_masks = {"declared_support": volume.valid.copy()}
    model = ShallowModelEvidence([volume], lambda x, y: np.zeros_like(x), 100)
    result = model.evaluate(np.array([[12.5, 12.5]]))
    support = json.loads(result["model_evidence"])[0]
    assert support["cell_ordinals"] == [4]
    assert support["support_masks"] == {"declared_support": [True]}
    assert support["scientific_metadata"] == volume.scientific_metadata
    assert support["qualification"] == volume.qualification
    assert support["unit"] == "SI"
    assert support["geometry_authority"] == "native_model_cells"


def test_trench_design_retains_observation_context_and_physical_assumptions():
    import json

    from shapely.geometry import box

    from mining_pipeline.core.drilling.integrated_evidence import IntegratedEvidence
    from mining_pipeline.core.trenching.planning import plan_trenches

    chemistry = _chemistry()
    chemistry["element"] = "Cu"
    chemistry["source_id"] = "2" * 64
    chemistry["original_record_locator"] = '{"raw_row": 13}'
    chemistry["acquisition_ids"] = '["synthetic-analytical-source"]'
    chemistry["uncertainty"] = '{"kind": "unrecorded"}'
    chemistry["decision_use"] = "eligible"
    trenches, stations, rejected = plan_trenches(
        IntegratedEvidence(chemistry),
        boundary=box(-200, -200, 200, 200),
        terrain=lambda x, y: np.zeros_like(x),
        epsg=32649,
    )
    assert len(trenches) and len(stations) and rejected.empty
    row = trenches.iloc[0]
    assert row.evidence_role == "planned_design"
    context = json.loads(row.source_observation_records)
    assert context[0]["source_id"] == "2" * 64
    assert context[0]["original_record_locator"] == '{"raw_row": 13}'
    assert context[0]["uncertainty"] == '{"kind": "unrecorded"}'
    assumptions = json.loads(row.design_assumptions)
    assert assumptions["slope_baseline_m"] == 25
    assert assumptions["excavation_depth_m"] is None
    assert assumptions["subsurface_extent"] == "unmeasured"


def test_missing_optional_analytical_channel_retains_available_measurements(tmp_path):
    from mining_pipeline.core.drilling.evidence import read_geochemistry

    path = tmp_path / "samples.csv"
    pd.DataFrame({"id": ["A"], "e": [25], "n": [25], "cu": [3]}).to_csv(path, index=False)
    values, _ = read_geochemistry(
        [
            {
                "path": path,
                "name": "survey",
                "epsg": 32649,
                "sample_id": "id",
                "easting": "e",
                "northing": "n",
                "elements": {"Cu": {"laboratory": "cu", "pxrf": "missing_cu", "unit": "ppm"}},
            }
        ],
        target_epsg=32649,
    )
    assert values.method.tolist() == ["laboratory"]
    assert "missing_cu" in values.attrs["source_diagnostics"][0]["reason"]
    assert len(values.attrs["scientific_contracts"][0]["quantities"]) == 1


def test_canonical_analytical_validity_mask_withholds_votes_and_retains_records(tmp_path):
    import json

    from mining_pipeline.core.drilling.evidence import planning_records, read_geochemistry

    path = tmp_path / "samples.csv"
    pd.DataFrame(
        {
            "id": ["excluded", "supported"],
            "e": [25, 50],
            "n": [25, 50],
            "cu": [3, 4],
            "qc_valid": [0, 1],
        }
    ).to_csv(path, index=False)
    spec = {
        "path": path,
        "name": "survey",
        "epsg": 32649,
        "sample_id": "id",
        "easting": "e",
        "northing": "n",
        "elements": {"Cu": {"laboratory": "cu", "unit": "ppm"}},
    }
    values, _ = read_geochemistry([spec], target_epsg=32649)
    contract = values.attrs["scientific_contracts"][0]
    contract["quality"]["validity_fields"] = ["qc_valid"]
    result, _ = read_geochemistry([dict(spec, dataset_manifest=contract)], target_epsg=32649)
    assert result.sample_id.tolist() == ["excluded", "supported"]
    assert planning_records(result).sample_id.tolist() == ["supported"]
    assert json.loads(result.iloc[0].qaqc)["qc_valid"] == 0


def test_equivalent_analytical_sources_retain_both_original_record_identities(tmp_path):
    from mining_pipeline.core.drilling.evidence import read_geochemistry

    specs = []
    for ordinal in (1, 2):
        path = tmp_path / f"samples-{ordinal}.csv"
        pd.DataFrame({"id": ["A"], "e": [25], "n": [25], "cu": [3], "raw_row": [ordinal]}).to_csv(
            path, index=False
        )
        specs.append(
            {
                "path": path,
                "name": f"survey-{ordinal}",
                "epsg": 32649,
                "sample_id": "id",
                "easting": "e",
                "northing": "n",
                "original_record_locator_columns": ["raw_row"],
                "elements": {"Cu": {"laboratory": "cu", "unit": "ppm"}},
            }
        )
    result, _ = read_geochemistry(specs, target_epsg=32649)
    assert result.source_id.nunique() == 2
    assert set(result.original_record_locator) == {'{"raw_row": 1}', '{"raw_row": 2}'}


def test_model_sampling_uses_cell_values_when_point_array_has_same_name():
    volume = _volume()
    volume.mesh.point_data["susceptibility_si"] = np.full(volume.mesh.n_points, 999.0)
    values, supported, cells = volume.sample([[12.5, 12.5, -62.5]])
    assert values.tolist() == [5.0]
    assert supported.tolist() == [True]
    assert cells.tolist() == [0]


@pytest.mark.parametrize("xy,supported", [([6.0, 6.0], False), ([9.0, 0.2], True)])
def test_trench_support_uses_native_tetrahedron_footprint(xy, supported):
    import pyvista as pv

    mesh = pv.UnstructuredGrid(
        [4, 0, 1, 2, 3],
        [pv.CellType.TETRA],
        np.array([[0, 0, -1], [10, 0, -1], [0, 10, -1], [0, 0, -11]], float),
    )
    mesh.cell_data["susceptibility_si"] = [2.0]
    volume = Volume(
        "tetrahedron",
        "magnetic",
        mesh,
        "susceptibility_si",
        np.array([True]),
        1,
        False,
        Path("synthetic.vtu"),
        qualification={
            "fit_status": "SYNTHETIC_ASSUMPTION",
            "doi_state": "synthetic_mask",
            "decision_use": "eligible",
            "decision_basis": "Analytical geometry fixture.",
        },
    )
    result = ShallowModelEvidence([volume], lambda x, y: np.zeros_like(x), 100).evaluate(
        np.array([xy])
    )
    assert result["magnetic_support_fraction"] == float(supported)
    assert result["magnetic_target_fraction"] == float(supported)


def test_geochemistry_preserves_verbatim_numeric_looking_identifiers(tmp_path):
    from mining_pipeline.core.drilling.evidence import read_geochemistry

    path = tmp_path / "samples.csv"
    path.write_text("id,e,n,cu\n001,25,25,3\n1,50,50,4\n", encoding="utf-8")
    result, _ = read_geochemistry(
        [
            {
                "path": path,
                "name": "survey",
                "epsg": 32649,
                "sample_id": "id",
                "easting": "e",
                "northing": "n",
                "elements": {"Cu": {"laboratory": "cu", "unit": "ppm"}},
            }
        ],
        target_epsg=32649,
    )
    assert result.sample_id.tolist() == ["001", "1"]
    assert result.original_record_locator.tolist() == ['{"id": "001"}', '{"id": "1"}']
    assert result.value_ppm.tolist() == [3.0, 4.0]


def test_model_reader_rejects_payload_changed_during_consumption(tmp_path, monkeypatch):
    import pyvista as pv

    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError

    path = tmp_path / "model.vtu"
    mesh = _volume().mesh
    mesh.save(path)
    original_read = pv.read

    def changed_read(source):
        loaded = original_read(source)
        altered = loaded.copy()
        altered.cell_data["susceptibility_si"] = np.full(altered.n_cells, 999.0)
        altered.save(source)
        return loaded

    monkeypatch.setattr(pv, "read", changed_read)
    with pytest.raises(UnsupportedVolumeError, match="changed"):
        read_volume(
            {
                "path": path,
                "name": "race",
                "family": "magnetic",
                "quantity": "susceptibility_si",
                "normalized_rms": 0.9,
            },
            terrain=lambda x, y: np.zeros_like(x),
            settings=Settings(),
        )


def test_geochemistry_preserves_declared_identifier_locators_and_numeric_rows(tmp_path):
    from mining_pipeline.core.drilling.evidence import read_geochemistry

    path = tmp_path / "samples.csv"
    path.write_text(
        "id,e,n,cu,raw_id,source_row\nA,25,25,3,001,13\nB,50,50,4,1,14\n", encoding="utf-8"
    )
    result, _ = read_geochemistry(
        [
            {
                "path": path,
                "name": "survey",
                "epsg": 32649,
                "sample_id": "id",
                "easting": "e",
                "northing": "n",
                "original_record_locator_columns": ["raw_id", "source_row"],
                "elements": {"Cu": {"laboratory": "cu", "unit": "ppm"}},
            }
        ],
        target_epsg=32649,
    )
    assert result.original_record_locator.tolist() == [
        '{"raw_id": "001", "source_row": 13}',
        '{"raw_id": "1", "source_row": 14}',
    ]


@pytest.mark.parametrize(
    "unit,factor,bound", [("ppm", 1, ">100"), ("%", 10000, ">0.01"), ("ppb", 0.001, ">100000")]
)
def test_right_censored_source_keeps_lower_bound_without_fitting_it_as_exact(
    tmp_path, unit, factor, bound
):
    import json

    from mining_pipeline.core.drilling.evidence import read_geochemistry

    source = tmp_path / "bounded.csv"
    exact = np.array([10, 11, 12, 13, 14, 15, 16, 17, 100], float)
    pd.DataFrame(
        {
            "id": [f"E{i}" for i in range(9)] + ["bound"],
            "e": [500000] * 10,
            "n": [5400000] * 10,
            "cu": [*(exact / factor), bound],
            "original_row": np.arange(2, 12),
        }
    ).to_csv(source, index=False)
    result, thresholds = read_geochemistry(
        [
            {
                "path": source,
                "name": "literal",
                "epsg": 32649,
                "sample_id": "id",
                "easting": "e",
                "northing": "n",
                "original_record_locator_columns": ["original_row"],
                "elements": {"Cu": {"laboratory": "cu", "unit": unit}},
            }
        ],
        target_epsg=32649,
    )
    assert result.sample_id.tolist() == [*(f"E{i}" for i in range(9)), "bound"]
    bounded = result[result.sample_id.eq("bound")].iloc[0]
    assert bounded.over_limit and not bounded.censored
    assert bounded.lower_bound_ppm == pytest.approx(100)
    assert pd.isna(bounded.detection_limit_ppm)
    assert bounded.raw_value == bound and bounded.unit == unit
    assert bounded.value_basis == "right_censor_bound"
    assert bounded.anomalous
    assert bounded.anomaly_basis == "lower_bound_exceeds_background_fence"
    assert bounded.source_record_ordinal == 10
    assert json.loads(bounded.original_record_locator) == {"original_row": 11}
    # Nine exact values have log quartiles log10(12) and log10(16), independent of the bound.
    assert thresholds.iloc[0].fence_ppm == pytest.approx(16 * (16 / 12) ** 1.5)
    assert thresholds.iloc[0].detections == 9


def test_unresolved_censor_and_analysis_records_remain_inspectable_without_positive_votes(tmp_path):
    from mining_pipeline.core.drilling.evidence import read_geochemistry

    source = tmp_path / "unresolved.csv"
    source.write_text(
        "id,e,n,cu\nright,500000,5400000,>LOD\nleft,500010,5400010,<LOD\nmissing,500020,5400020,not analysed\nlow_bound,500030,5400030,>5\n",
        encoding="utf-8",
    )
    result, _ = read_geochemistry(
        [
            {
                "path": source,
                "name": "literal",
                "epsg": 32649,
                "sample_id": "id",
                "easting": "e",
                "northing": "n",
                "elements": {"Cu": {"laboratory": "cu", "unit": "ppm"}},
            }
        ],
        target_epsg=32649,
    )
    assert result.sample_id.tolist() == ["right", "left", "missing", "low_bound"]
    assert result.raw_value.tolist() == [">LOD", "<LOD", "not analysed", ">5"]
    assert result.value_ppm.iloc[:3].isna().all()
    assert result.lower_bound_ppm.iloc[:3].isna().all()
    assert result.over_limit.tolist() == [True, False, False, True]
    assert result.censored.tolist() == [False, True, False, False]
    assert result.value_basis.iloc[:3].eq("unrecorded").all()
    assert not result.anomalous.any()
