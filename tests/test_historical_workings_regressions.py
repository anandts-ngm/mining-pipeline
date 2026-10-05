"""Historical observations survive multiple sources, absent metadata and repeated delivery."""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import (
    ScientificDatasetContract,
    ScientificPrerequisiteError,
)
from mining_pipeline.core.drilling import historical_workings as hw
from mining_pipeline.engine.workflows.drilling_3d import write_drilling_3d


def _register(path, identity, *, depth=20.0, grade=0.5):
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame(
            [[1, identity, "area", "occurrence", "profile", "station", depth]],
            columns=["№", "hole_id", "area", "occurrence", "profile", "picket", "depth"],
        ).to_excel(writer, sheet_name="collar", index=False)
        pd.DataFrame(
            [[identity, 1, 0, 2, 2, "rock"]],
            columns=["цооног", "sequence", "from_m", "to_m", "thickness_m", "description"],
        ).to_excel(writer, sheet_name="lithology", index=False)
        pd.DataFrame(
            [
                ["цооног", "sample", "from", "to", "length", "Cu"],
                [None, None, "m", "m", "m", "%"],
                [identity, "S-1", 0, 2, 2, grade],
            ]
        ).to_excel(writer, sheet_name="sample", index=False, header=False)


def _collars(path, identities, *, crs=32649):
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": identities},
        geometry=[Point(500000 + index * 100, 5400000) for index in range(len(identities))],
        crs=crs,
    )
    frame.to_file(path, layer="historical_collar")


def test_every_historical_register_contributes_attributable_intervals(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    _register(raw / "1982_register.xlsx", "DH-3694-1")
    _register(raw / "1984_register.xlsx", "DH-7777-1", depth=30, grade=0.8)
    _collars(raw / "1982_report.gpkg", ["DH-3694-1", "DH-7777-1"])

    support = hw.build_historical_workings(
        [raw], tmp_path / "output", data_prefix="TEST", target_epsg=32649
    )

    assert support is not None
    assert set(support.samples.hole_id) == {"DH-3694-1", "DH-7777-1"}
    assert set(support.lithology.hole_id) == {"DH-3694-1", "DH-7777-1"}
    assert support.collars.set_index("hole_id").depth_m.to_dict() == {
        "DH-3694-1": 20,
        "DH-7777-1": 30,
    }
    assert set(support.samples.source_file) == {"1982_register.xlsx", "1984_register.xlsx"}
    assert support.samples.source_row.tolist() == [3, 3]
    assert support.samples.source_sheet.tolist() == ["sample", "sample"]
    assert support.samples.source_sha256.nunique() == 2
    assert {s["file"] for s in support.sources if s["kind"] == "converted borehole register"} == {
        "1982_register.xlsx",
        "1984_register.xlsx",
    }


def test_historical_register_contract_retains_original_and_normalized_row_identity(tmp_path):
    source = tmp_path / "1982_register.xlsx"
    _register(source, "DH-3694-1")
    frames = hw.read_register(source, with_provenance=True)
    samples = frames[2]
    contract = ScientificDatasetContract.model_validate_json(
        json.dumps(samples.attrs["scientific_contract"])
    )
    assert contract.family == "drilling_register" and contract.evidence_kind == "observation"
    assert contract.provenance.source_id == sha256_file(source)
    copper = contract.require_quantity("samples.cu_pct", unit="%")
    assert copper.uncertainty.kind == "unrecorded" and not copper.calibration_applied
    assert contract.spatial.support_kind == "interval"
    assert contract.spatial.source_vertical_datum is None
    assert contract.spatial.processing_crs is None
    assert contract.quality.decision_qualification == "diagnostic_only"
    assert samples.source_row.tolist() == [3]
    assert samples.normalization_record.tolist() == [1]
    assert samples.normalization_source_id.tolist() == [sha256_file(source)]
    assert any(
        locator.table == "samples" and locator.fields == ("source_sheet", "source_row")
        for locator in contract.original_record_locators
    )
    with pytest.raises(ScientificPrerequisiteError, match="CRS"):
        contract.require_spatial(horizontal=True)
    with pytest.raises(ScientificPrerequisiteError, match="qualified"):
        contract.require_decision_support()


def test_configured_historical_roots_follow_exact_nested_register_paths(tmp_path):
    from types import SimpleNamespace

    archive = tmp_path / "raw"
    container = archive / "reorganized" / "07_Previous_Exploration"
    container.mkdir(parents=True)
    source = container / "1982_register.xlsx"
    _register(source, "DH-3694-1")
    register = tmp_path / "input_register.csv"
    pd.DataFrame(
        [
            {
                "no": 1,
                "evidence_group": "07_Previous_Exploration",
                "filename": source.name,
                "file_type": "table",
                "primary_phase": "03",
                "methodology_action": "preserve original register",
                "is_sidecar": False,
                "relative_path": source.relative_to(archive).as_posix(),
            }
        ]
    ).to_csv(register, index=False)
    config = SimpleNamespace(raw_root=archive, register_path=register)
    roots = hw.configured_historical_roots(config)
    assert roots == (container.resolve(),)
    support = hw.build_historical_workings(
        [*roots, archive], tmp_path / "output", data_prefix="TEST", target_epsg=32649
    )
    assert support is not None and support.holes.hole_id.tolist() == ["DH-3694-1"]
    assert support.samples.hole_id.tolist() == ["DH-3694-1"]


def test_unlocated_register_holes_are_preserved_without_invented_collars(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    _register(raw / "1982_register.xlsx", "DH-3694-1")
    support = hw.build_historical_workings(
        [raw], tmp_path / "output", data_prefix="TEST", target_epsg=32649
    )
    assert support is not None
    assert support.collars.empty
    assert support.holes.hole_id.tolist() == ["DH-3694-1"]
    loaded = hw.load_historical_workings(tmp_path / "output", "TEST")
    assert loaded is not None and loaded.holes.hole_id.tolist() == ["DH-3694-1"]


def test_missing_configured_historical_record_has_a_public_diagnostic(tmp_path):
    from types import SimpleNamespace

    archive = tmp_path / "raw"
    archive.mkdir()
    register = tmp_path / "input_register.csv"
    pd.DataFrame(
        [
            {
                "no": 1,
                "evidence_group": "07_Previous_Exploration",
                "filename": "1982_register.xlsx",
                "file_type": "table",
                "primary_phase": "03",
                "methodology_action": "retain input",
                "is_sidecar": False,
                "relative_path": "historical/1982_register.xlsx",
            }
        ]
    ).to_csv(register, index=False)
    config = SimpleNamespace(raw_root=archive, register_path=register)
    with pytest.warns(RuntimeWarning, match="1982_register.xlsx.*missing"):
        assert hw.configured_historical_roots(config) == ()
    selection = hw.configured_historical_sources(config)
    assert selection.records[0]["resolution_status"] == "missing"
    assert selection.records[0]["input_record"]["relative_path"] == "historical/1982_register.xlsx"
    support = hw.build_historical_workings(
        selection.roots,
        tmp_path / "output",
        data_prefix="TEST",
        target_epsg=32649,
        registered_sources=selection.records,
        source_diagnostics=selection.diagnostics,
    )
    assert support is not None and support.collars.empty
    assert support.manifest is not None
    manifest = json.loads(support.manifest.read_text(encoding="utf8"))
    assert manifest["sources"][0]["resolution_status"] == "missing"
    assert any("missing" in note for note in manifest["notes"])


def test_ambiguous_registered_history_preserves_diagnostic_and_independent_source(tmp_path):
    from types import SimpleNamespace

    archive = tmp_path / "raw"
    for folder, depth in (("first", 20), ("second", 30)):
        directory = archive / folder
        directory.mkdir(parents=True)
        _register(directory / "historical_register.xlsx", "DH-3694-1", depth=depth)
    independent = archive / "07_Previous_Exploration" / "1984_register.xlsx"
    independent.parent.mkdir()
    _register(independent, "DH-7777-2")
    register = tmp_path / "input_register.csv"
    pd.DataFrame(
        [
            {
                "no": 1,
                "evidence_group": "07_Previous_Exploration",
                "filename": "historical_register.xlsx",
                "file_type": "table",
                "primary_phase": "03",
                "relative_path": "",
            },
            {
                "no": 2,
                "evidence_group": "07_Previous_Exploration",
                "filename": independent.name,
                "file_type": "table",
                "primary_phase": "03",
                "relative_path": independent.relative_to(archive).as_posix(),
            },
        ]
    ).to_csv(register, index=False)
    selection = hw.configured_historical_sources(
        SimpleNamespace(raw_root=archive, register_path=register)
    )
    assert [record["resolution_status"] for record in selection.records] == [
        "ambiguous_or_invalid",
        "resolved",
    ]
    assert selection.records[0]["path"] is None
    assert selection.records[1]["sha256"] == sha256_file(independent)
    assert selection.roots == (independent.parent.resolve(),)
    assert len(selection.diagnostics) == 1 and "ambiguous" in selection.diagnostics[0]
    support = hw.build_historical_workings(
        selection.roots,
        tmp_path / "output",
        data_prefix="TEST",
        target_epsg=32649,
        registered_sources=selection.records,
        source_diagnostics=selection.diagnostics,
    )
    assert support is not None and support.holes.hole_id.tolist() == ["DH-7777-2"]


def test_conflicting_register_depths_remain_observations_without_a_selected_depth(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    _register(raw / "1982_register.xlsx", "DH-3694-1", depth=20)
    _register(raw / "1983_register.xlsx", "DH-3694-1", depth=30)
    _collars(raw / "1982_report.gpkg", ["DH-3694-1"])
    support = hw.build_historical_workings(
        [raw], tmp_path / "output", data_prefix="TEST", target_epsg=32649
    )
    assert support is not None
    assert support.holes.depth_m.tolist() == [20, 30]
    collar = support.collars.iloc[0]
    assert pd.isna(collar.depth_m)
    assert collar.register_status == "CONFLICTING REGISTER RECORDS"
    assert {row["depth_m"] for row in json.loads(collar.register_records)} == {20, 30}
    assert any("conflicting register depths" in note for note in support.notes)


def test_historical_csv_bundle_retains_unlocated_holes_and_all_source_fields(tmp_path):
    raw = tmp_path / "1984_historical"
    raw.mkdir()
    pd.DataFrame(
        {
            "hole_id": ["DH50"],
            "total_depth_m": [57.6],
            "historical_profile": ["PR2-3"],
            "spatial_status": ["historical_local_grid"],
        }
    ).to_csv(raw / "historical_drillhole_collars.csv", index=False)
    pd.DataFrame(
        {
            "hole_id": ["DH50"],
            "from_m": [0],
            "to_m": [2],
            "Cu_pct": [0.03],
            "confidence": ["medium"],
            "status": ["direct transcription"],
        }
    ).to_csv(raw / "historical_spectral_assays.csv", index=False)
    pd.DataFrame(
        {
            "hole_id": ["DH50"],
            "from_m": [0],
            "to_m": [2],
            "description_en": ["andesite"],
            "source_page": [2],
        }
    ).to_csv(raw / "historical_geology_intervals.csv", index=False)
    pd.DataFrame(
        {
            "source_id": ["SRC_DH50"],
            "source_type": ["scanned_borehole_log"],
            "title": ["Historical Drillhole 50"],
        }
    ).to_csv(raw / "sources.csv", index=False)
    support = hw.build_historical_workings(
        [tmp_path], tmp_path / "output", data_prefix="TEST", target_epsg=32649
    )
    assert support is not None and support.collars.empty
    assert support.holes.original_hole_id.tolist() == ["DH50"]
    assert support.holes.depth_m.tolist() == [57.6]
    sample = support.samples.iloc[0]
    assert sample.hole_id == support.holes.iloc[0].hole_id
    assert sample.cu_pct == json.loads(sample.source_attributes)["Cu_pct"] == 0.03
    assert sample.confidence == "medium" and sample.status == "direct transcription"
    assert sample.source_row == 2
    assert support.lithology.iloc[0].description == "andesite"
    assert support.lithology.iloc[0].source_page == 2
    assert support.source_catalogue.iloc[0].source_id == "SRC_DH50"
    assert "report unverified" in sample.identity_basis
    assert "DH-3694" not in sample.hole_id
    contracts = [
        item["scientific_contract"]
        for item in support.sources
        if item["kind"] == "historical CSV samples"
    ]
    assert len(contracts) == 1
    contract = ScientificDatasetContract.model_validate_json(json.dumps(contracts[0]))
    assert contract.evidence_kind == "observation"
    assert contract.require_quantity("records.cu_pct", unit="%").calibration_applied is False
    assert sample.scientific_contract_fingerprint == contract.fingerprint()
    assert sample.normalization_source_id == contract.provenance.source_id


def test_unrecognized_historical_csv_is_reported_as_a_source_gap(tmp_path):
    raw = tmp_path / "1984_historical"
    raw.mkdir()
    pd.DataFrame({"unrecognized": [42]}).to_csv(raw / "support.csv", index=False)
    support = hw.build_historical_workings(
        [tmp_path], tmp_path / "output", data_prefix="TEST", target_epsg=32649
    )
    assert support is not None
    assert any("support.csv" in note and "unsupported" in note for note in support.notes)


def test_unknown_source_crs_cannot_become_the_target_crs(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    _collars(raw / "1982_report.gpkg", ["DH-3694-1"], crs=None)
    support = hw.build_historical_workings(
        [raw], tmp_path / "output", data_prefix="TEST", target_epsg=32649
    )
    assert support is not None
    assert support.collars.empty
    assert any("CRS" in note and "1982_report.gpkg" in note for note in support.notes)


def test_waypoint_without_date_retains_unknown_acquisition_time(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Name": ["C-1"], "REPORT": [3694]},
        geometry=[Point(500000, 5400000, 1000)],
        crs=32649,
    )
    frame.to_file(raw / "1982_report.gpkg", layer="old_well_waypoint")
    support = hw.build_historical_workings(
        [raw], tmp_path / "output", data_prefix="TEST", target_epsg=32649
    )
    assert support is not None
    collar = support.collars.iloc[0]
    assert pd.isna(collar.year)
    assert "2026" not in collar.position_basis
    assert collar.scientific_role == "observation"
    assert collar.vertical_reference == "unspecified"


def test_explicit_source_crs_is_reprojected_and_retained(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    path = raw / "1982_report.gpkg"
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": ["DH-3694-1"]}, geometry=[Point(111.0, 48.0)], crs=None
    )
    frame.to_file(path, layer="historical_collar")
    support = hw.build_historical_workings(
        [raw],
        tmp_path / "output",
        data_prefix="TEST",
        target_epsg=32649,
        source_crs={str(path.resolve()): "EPSG:4326"},
    )
    assert support is not None
    collar = support.collars.iloc[0]
    assert collar.easting == pytest.approx(500000, abs=1e-6)
    assert collar.northing == pytest.approx(5316300.224451, abs=1e-3)
    assert "4326" in collar.source_crs
    assert collar.source_crs_basis == "explicit declaration"
    records = json.loads(collar.position_records)
    assert records[0]["source_x"] == 111.0 and records[0]["source_y"] == 48.0


def test_grayscale_map_retains_validity_and_replicates_display_channels(tmp_path):
    source = tmp_path / "1982_scan.tif"
    target = tmp_path / "display.tif"
    values = np.arange(1, 17, dtype=np.uint16).reshape(4, 4)
    values[1, 1] = 65535
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        count=1,
        dtype="uint16",
        width=4,
        height=4,
        crs=32649,
        transform=from_origin(500000, 5400000, 10, 10),
        nodata=65535,
    ) as dataset:
        dataset.write(values, 1)
    hw._derive_map(source, target, 32649, max_pixels=4)
    with rasterio.open(target) as dataset:
        display = dataset.read()
        assert display.shape == (4, 4, 4)
        np.testing.assert_array_equal(display[0], display[1])
        np.testing.assert_array_equal(display[1], display[2])
        assert display[3, 1, 1] == 0
        assert np.all(display[3][values != 65535] == 255)
        assert display[0, 3, 3] > display[0, 0, 0]
        assert dataset.transform == from_origin(500000, 5400000, 10, 10)
        assert dataset.crs.to_epsg() == 32649


def _drilling_source(path, *, place_all):
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": ["H1", "H2"] if place_all else ["H1"],
            "easting": [500000.0, 500100.0] if place_all else [500000.0],
            "northing": [5400000.0] * (2 if place_all else 1),
            "elevation_m": [1000.0] * (2 if place_all else 1),
            "position_basis": ["survey"] * (2 if place_all else 1),
            "elevation_basis": ["survey"] * (2 if place_all else 1),
        },
        geometry=[Point(500000, 5400000), Point(500100, 5400000)]
        if place_all
        else [Point(500000, 5400000)],
        crs=32649,
    )
    path.unlink(missing_ok=True)
    collars.to_file(path, layer="historical_collar")
    intervals = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": ["H1", "H2"],
            "from_m": [0.0, 0.0],
            "to_m": [2.0, 2.0],
            "cu_pct": [0.0, 0.0] if place_all else [0.5, 0.5],
        },
        geometry=[None, None],
        crs=32649,
    )
    for layer in ("historical_sample", "historical_lithology"):
        intervals.to_file(path, layer=layer)


def test_repeated_drilling_delivery_removes_obsolete_optional_tables(tmp_path):
    source = tmp_path / "TEST_Phase11_Historical_Workings_v01.gpkg"
    output = tmp_path / "delivery"
    _drilling_source(source, place_all=False)
    first = write_drilling_3d(tmp_path, output, data_prefix="TEST", epsg=32649)
    assert first.unplaced_samples == 1 and first.intercepts == 2
    unrelated = output / "research.csv"
    unrelated.write_text("keep\n", encoding="utf8")
    _drilling_source(source, place_all=True)
    second = write_drilling_3d(tmp_path, output, data_prefix="TEST", epsg=32649)
    assert second.unplaced_samples == 0 and second.intercepts == 0
    assert not (output / "TEST_Historical_Drill_Intercepts.csv").exists()
    assert not (output / "TEST_Unplaced_Drill_Samples.csv").exists()
    assert not (output / "TEST_Unplaced_Drill_Lithology.csv").exists()
    assert unrelated.read_text(encoding="utf8") == "keep\n"
