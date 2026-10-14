"""Terrain processing preserves independent source meaning and physical calibration."""

import json
import math
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import ScientificPrerequisiteError
from mining_pipeline.core.spatial.raster_writers import read_elevation
from mining_pipeline.core.terrain import dem, global_dem, processing
from tests.helpers.rasters import write_raster


def _source(tmp_path, identifier, product, *, offset=0.0, scale=1.0, resolution=30.0):
    rows, columns = np.mgrid[:20, :20]
    elevation = 900.0 + 0.1 * columns * resolution + 0.2 * rows * resolution + offset
    path = tmp_path / f"{identifier}.tif"
    mask = np.full(elevation.shape, 255, dtype="uint8")
    mask[8, 9] = 0
    write_raster(
        path,
        (elevation / scale).astype("float32"),
        crs="EPSG:32649",
        transform=from_origin(600000, 5100000, resolution, resolution),
        scales=[scale],
        offsets=[0.0],
        units="m",
        mask=mask,
    )
    surface, datum = global_dem.PRODUCTS.get(product, (product.removeprefix("DRONE_"), "EGM2008"))
    return {
        "id": identifier,
        "path": str(path),
        "product_id": product,
        "declaration": {
            "product_id": product,
            "product_version": "test-v1",
            "source_record_locator": "original band 1, zero-based row and column",
            "surface_type": surface,
            "vertical_datum": datum,
            "elevation_unit": "m",
            "native_resolution_m": resolution,
        },
    }


def _spec(*sources, **options):
    return {"target_crs": "EPSG:32649", "sources": list(sources), "workers": 1, **options}


def _product(result, name):
    return Path(next(item["path"] for item in result["products"] if item["name"] == name))


def test_global_products_use_physical_metres_and_separate_surface_roles(tmp_path):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    ged = _source(tmp_path, "ground", "GEDTM30", offset=-3, scale=0.1)
    aw = _source(tmp_path, "independent", "ALOS_AW3D30", offset=8)
    inputs = {item["path"]: sha256_file(Path(item["path"])) for item in (glo, ged, aw)}
    result = processing.process(_spec(glo, ged, aw, profile="all"), tmp_path / "out", base=tmp_path)

    assert [source["role"] for source in result["sources"]] == [
        "regional_dsm",
        "modelled_ground_geomorphology",
        "independent_comparison",
    ]
    with rasterio.open(_product(result, "ground:elevation")) as dataset:
        physical = read_elevation(dataset)
        assert physical[3, 3] == pytest.approx(924.0)
        assert physical.mask[8, 9]
        assert dataset.scales == (0.1,)
    with rasterio.open(_product(result, "ground:slope")) as dataset:
        assert dataset.read(1, masked=True)[3, 3] == pytest.approx(
            math.degrees(math.atan(math.hypot(0.1, 0.2))), abs=1e-4
        )
    comparison = result["comparisons"][0]
    assert comparison["status"] == "completed"
    assert comparison["mean_difference_m"] == pytest.approx(-3, abs=1e-5)
    assert comparison["rms_difference_m"] == pytest.approx(3, abs=1e-5)
    assert all(item["status"] == "blocked" for item in result["comparisons"][1:])
    assert not list((tmp_path / "out").glob("independent_minus_*.tif"))
    for path, before in inputs.items():
        assert sha256_file(Path(path)) == before
    assert all(product["evidence_role"] == "terrain_support" for product in result["products"])
    for product in result["products"]:
        assert Path(product["contract"]).is_file()


def test_comparison_applies_only_the_verified_hashed_datum_offset(tmp_path):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    aw = _source(tmp_path, "independent", "ALOS_AW3D30", offset=8)
    record = {
        "status": "verified",
        "source_datum": "EGM96",
        "target_datum": "EGM2008",
        "offset_m": -8.0,
        "uncertainty_m": 0.2,
        "crs": "EPSG:32649",
        "bounds": [600000, 5099400, 600600, 5100000],
    }
    verification = tmp_path / "vertical-offset.json"
    verification.write_text(json.dumps(record), encoding="utf8")
    correction = {
        key: value for key, value in record.items() if key not in {"status", "crs", "bounds"}
    }
    correction.update(
        basis="Independent control establishes this local constant offset",
        verification_path=str(verification),
        verification_sha256=sha256_file(verification),
    )
    spec = _spec(
        glo,
        aw,
        comparisons=[
            {"reference": "regional", "candidate": "independent", "vertical_offset": correction}
        ],
    )
    assert verification in processing.source_paths(spec, base=tmp_path)
    result = processing.process(spec, tmp_path / "out", base=tmp_path)
    assert result["comparisons"][0]["mean_difference_m"] == pytest.approx(0.0, abs=1e-5)
    assert result["sources"][1]["vertical_datum"] == "EGM96"
    verification.write_text("changed", encoding="utf8")
    with pytest.raises(ValueError, match="verification changed"):
        processing.source_paths(spec, base=tmp_path)


@pytest.mark.parametrize("qualified", [False, True])
def test_fine_drone_grid_needs_independent_controls_before_it_is_preferred(tmp_path, qualified):
    drone = _source(tmp_path, "local", "DRONE_DTM", resolution=1.0)
    if qualified:
        report = tmp_path / "controls.txt"
        report.write_text("independent surveyed checkpoints", encoding="utf8")
        drone["declaration"]["control"] = {
            "status": "pass",
            "independent_checkpoints": 5,
            "horizontal_rmse_m": 0.2,
            "vertical_rmse_m": 0.15,
            "maximum_horizontal_rmse_m": 0.5,
            "maximum_vertical_rmse_m": 0.3,
            "report_path": str(report),
            "report_sha256": sha256_file(report),
        }
    result = processing.process(_spec(drone), tmp_path / "out", base=tmp_path)
    assert result["preferred_local_sources"] == (["local"] if qualified else [])
    assert result["sources"][0]["output_resolution_m"] == 1.0
    contract = global_dem.read_terrain_contract(_product(result, "local:elevation"))
    assert contract is not None
    assert contract.spatial.native_resolution == (1.0, 1.0)


@pytest.mark.parametrize(
    "dx,dy,azimuth", [(1.0, 0.0, 270.0), (-1.0, 0.0, 90.0), (0.0, 1.0, 0.0), (0.0, -1.0, 180.0)]
)
def test_planar_illumination_and_aspect_use_compass_directions(dx, dy, azimuth):
    rows, columns = np.mgrid[:8, :8]
    values = 1000 + dx * columns + dy * rows
    assert dem.illumination_cosine(values, 1, 1, azimuth=azimuth, altitude=45)[
        3, 3
    ] == pytest.approx(1.0)
    assert dem.aspect_degrees(values, 1, 1)[3, 3] == pytest.approx(azimuth)
    assert dem.hillshade(values, 1, 1, azimuth=azimuth, altitude=45)[3, 3] >= 254
    profile, plan = dem.curvature(values, 1, 1)
    assert profile[3, 3] == pytest.approx(0.0)
    assert plan[3, 3] == pytest.approx(0.0)


def test_wrong_product_or_angular_processing_grid_is_refused(tmp_path):
    source = _source(tmp_path, "terrain", "COPERNICUS_GLO30")
    with pytest.raises(ScientificPrerequisiteError, match="projected metric"):
        processing.process(_spec(source, target_crs="EPSG:4326"), tmp_path / "out", base=tmp_path)
    source["declaration"]["surface_type"] = "estimated_DTM"
    with pytest.raises(ScientificPrerequisiteError, match="matching source declaration"):
        processing.process(_spec(source), tmp_path / "other", base=tmp_path)


def test_declared_provider_calibration_cannot_disagree_with_stored_scaling(tmp_path):
    source = _source(tmp_path, "ground", "GEDTM30", scale=0.1)
    source["declaration"].update(calibration_scale=1.0, calibration_offset=0.0)
    with pytest.raises(ScientificPrerequisiteError, match="calibration conflicts"):
        processing.process(_spec(source), tmp_path / "out", base=tmp_path)


def test_optional_hydrology_reports_missing_tools_without_discarding_derivatives(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("mining_pipeline.core.terrain.hydrology.find_whitebox", lambda: None)
    source = _source(tmp_path, "ground", "GEDTM30")
    result = processing.process(
        _spec(source, hydrology={"source": "ground"}), tmp_path / "out", base=tmp_path
    )
    assert result["hydrology"]["status"] == "blocked"
    assert _product(result, "ground:slope").is_file()


def test_declared_polygon_masks_terrain_and_is_bound_as_a_processing_source(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Polygon

    source = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    boundary = tmp_path / "licence.gpkg"
    frame = gpd.GeoDataFrame(
        {"geometry": [Polygon([(600000, 5100000), (600600, 5100000), (600000, 5099400)])]}
    ).set_crs("EPSG:32649")
    assert frame is not None
    frame.to_file(boundary, driver="GPKG")
    spec = _spec(source, boundary=str(boundary), bounds=[600000, 5099400, 600600, 5100000])
    result = processing.process(spec, tmp_path / "out", base=tmp_path)
    path = _product(result, "regional:elevation")
    with rasterio.open(path) as dataset:
        valid = dataset.dataset_mask() > 0
        assert valid[2, 2] and not valid[18, 18]
    contract = global_dem.read_terrain_contract(path)
    assert contract is not None
    assert any(
        asset.sha256 == sha256_file(boundary) for asset in contract.provenance.source_components
    )
    assert boundary in processing.source_paths(spec, base=tmp_path)


def test_registered_terrain_operation_processes_and_seals_real_small_rasters(project):
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout
    from mining_pipeline.pipeline import run_pipeline

    config, register, work = project
    source = _source(work, "regional", "COPERNICUS_GLO30")
    native = work / "terrain-native.json"
    native.write_text(json.dumps(_spec(source)), encoding="utf8")
    invocation = work / "terrain-operation.json"
    invocation.write_text(json.dumps({"source_spec": str(native)}), encoding="utf8")

    result = run_pipeline(config, register, workflow="terrain.process", spec=invocation)

    assert not result.error
    assert result.phases[0].sealed_files
    stored = load_run_manifest(RunLayout(config.runs_root, result.run_id))
    assert stored.workflow is not None
    assert stored.workflow["id"] == "terrain.process"
    assert any(
        item.path.endswith("Terrain_Processing.json") for item in stored.phases[0].sealed_files
    )


def test_default_terrain_essentials_derive_only_selected_ground_support(tmp_path, monkeypatch):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    ged = _source(tmp_path, "ground", "GEDTM30", scale=0.1)

    def unrequested(*args, **kwargs):
        raise AssertionError("an unrequested derivative was calculated")

    for name in (
        "aspect_degrees",
        "curvature",
        "local_relief",
        "terrain_ruggedness_index",
        "roughness",
    ):
        monkeypatch.setattr(dem, name, unrequested)
    result = processing.process(_spec(glo, ged), tmp_path / "out", base=tmp_path)
    assert result["default_derivative_source"] == "ground"
    assert {item["name"] for item in result["products"]} == {
        "regional:elevation",
        "ground:elevation",
        "ground:slope",
        "ground:hillshade_315",
    }
    assert result["comparisons"] == [] and result["hydrology"] is None
    assert not list((tmp_path / "out").rglob("aspect.tif"))


def test_explicit_derivative_overrides_are_preserved_for_each_source(tmp_path):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    ged = _source(tmp_path, "ground", "GEDTM30", scale=0.1)
    glo["derivatives"] = []
    result = processing.process(
        _spec(glo, ged, derivatives=["aspect"]), tmp_path / "out", base=tmp_path
    )
    assert {item["name"] for item in result["products"]} == {
        "regional:elevation",
        "ground:elevation",
        "ground:aspect",
    }
    with rasterio.open(_product(result, "ground:aspect")) as raster:
        assert raster.read(1, masked=True)[3, 3] == pytest.approx(
            math.degrees(math.atan2(-0.1, 0.2)) % 360, abs=1e-3
        )


@pytest.mark.parametrize("derivatives", [["unknown"], ["slope", "slope"]])
def test_invalid_derivative_requests_fail_before_output_creation(tmp_path, derivatives):
    source = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    with pytest.raises(ValueError):
        processing.process(_spec(source, derivatives=derivatives), tmp_path / "out", base=tmp_path)
    assert not (tmp_path / "out").exists()
