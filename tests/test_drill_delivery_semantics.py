import hashlib
import json
import math
import shutil
from dataclasses import asdict, replace
from typing import Any
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from pypdf import PdfReader
from rasterio.transform import from_origin
from shapely.geometry import LineString, box

from mining_pipeline.core.datasets.scene_transport import SceneDocument
from mining_pipeline.core.drilling import drillholes
from mining_pipeline.core.drilling.contracts import Settings
from mining_pipeline.core.drilling.evidence import Volume
from mining_pipeline.core.drilling.integrated_evidence import IntegratedEvidence
from mining_pipeline.products.drill_programme import _write_terrain_crop, write_delivery
from mining_pipeline.products.scientific_report import pxrf_scoring_description, write_run_report
from tests.helpers.rasters import write_raster as _write_test_raster


def test_inclined_interval_preserves_collar_and_separate_interval_coordinates():
    collars = pd.DataFrame(
        [
            {
                "hole_id": "H1",
                "easting": 500000,
                "northing": 5400000,
                "elevation_m": 900,
                "dip_deg": 30,
                "azimuth_deg": 45,
            }
        ]
    )
    intervals = pd.DataFrame([{"hole_id": "H1", "from_m": 20, "to_m": 40, "cu_pct": 1}])
    traces, _, _ = drillholes.interval_traces(
        collars, intervals, epsg=32649, dip_column="dip_deg", azimuth_column="azimuth_deg"
    )
    row = traces.iloc[0]
    assert row.collar_easting_m == 500000
    assert row.collar_northing_m == 5400000
    assert row.collar_elevation_m == 900
    run = math.sqrt(3) * 10 / math.sqrt(2)
    np.testing.assert_allclose(
        list(row.geometry.coords),
        [(500000 + run, 5400000 + run, 890), (500000 + 2 * run, 5400000 + 2 * run, 880)],
        atol=1e-9,
    )
    assert row.interval_from_easting_m == pytest.approx(500000 + run)
    assert row.interval_from_northing_m == pytest.approx(5400000 + run)
    assert row.interval_to_easting_m == pytest.approx(500000 + 2 * run)
    assert row.interval_to_northing_m == pytest.approx(5400000 + 2 * run)


@pytest.fixture
def delivery(tmp_path):
    import pyvista as pv

    mesh = pv.ImageData(
        dimensions=(3, 3, 3), spacing=(50, 50, 50), origin=(500000, 5400000, 780)
    ).cast_to_unstructured_grid()
    mesh["chargeability_mv_v"] = np.full(mesh.n_cells, 20.0)
    mesh["original_cell_id"] = np.arange(100, 100 + mesh.n_cells)
    source_path = tmp_path / "input.vtu"
    original = mesh.translate((0, 0, -20), inplace=False)
    original.save(source_path)
    support = np.ones(mesh.n_cells, bool)
    support[0] = False
    volume = Volume(
        "IP",
        "ip",
        mesh,
        "chargeability_mv_v",
        support,
        10,
        True,
        source_path,
        support_masks={"doi_passes": support},
        qualification={
            "fit_status": "FIT_TARGET_REACHED",
            "doi_state": "estimated",
            "decision_use": "eligible",
            "decision_basis": "Synthetic delivery test",
        },
        scientific_metadata={
            "source_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
            "elevation_shift_m": 20,
            "processing_crs": 32649,
            "vertical_datum": "unknown",
            "uncertainty": {"state": "unknown"},
        },
        unit="mV/V",
    )
    chemistry = pd.DataFrame(
        [
            {
                "sample_id": f"S{i}",
                "easting": 500050 + 5 * i,
                "northing": 5400000,
                "element": "Cu",
                "method": "pxrf",
                "anomalous": True,
                "value_ppm": 100,
                "population": "soil",
                "raw_value": 100,
                "unit": "ppm",
            }
            for i in range(3)
        ]
    )
    holes = pd.DataFrame(
        [
            {
                "drill_hole_id": "DDH-01",
                "candidate_id": "C1",
                "stage": "INITIAL",
                "easting": 500050.0,
                "northing": 5400000.0,
                "rl_m": 900.0,
                "end_easting": 500100.0,
                "end_northing": 5400000.0,
                "end_elevation_m": 813.4,
                "aim_easting": 500075.0,
                "aim_northing": 5400000.0,
                "planned_depth_m": 100.0,
                "vertical_drop_m": 86.6,
                "azimuth_deg": 90.0,
                "azimuth_true_deg": 90.0,
                "dip_deg": -60.0,
                "rig": "test",
                "core_size": "HQ",
                "source_model": "IP",
                "target_intercept_from_m": 40.0,
                "target_intercept_to_m": 60.0,
                "target_rationale": "Test geophysical contrast; grade not estimated",
                "inclination_basis": "straight scout design",
                "perturbation_hits": 1,
                "perturbation_cases": 1,
                "perturbation_min_intersection_m": 20,
                "longitude": 111,
                "latitude": 48,
                "local_lab_samples": 0,
                "local_pxrf_samples": 3,
                "anomalous_pxrf_samples": 3,
                "nearest_sample_id": "S0",
                "nearest_sample_distance_m": 25,
                "surface_contribution": 10.0,
            }
        ]
    )
    downhole = np.arange(2.5, 100, 5)
    profiles = {
        "C1": pd.DataFrame(
            {
                "downhole_m": downhole,
                "easting": 500050 + downhole / 2,
                "northing": 5400000,
                "elevation_m": 900 - np.sqrt(3) * downhole / 2,
                "IP_value": 20,
                "IP_supported": True,
                "IP_high": True,
            }
        )
    }
    terrain_path = tmp_path / "source.tif"
    codes = np.arange(1, 37, dtype="int16").reshape(6, 6)
    codes[2, 2] = 0
    _write_test_raster(
        terrain_path,
        height=6,
        width=6,
        count=1,
        dtype="int16",
        crs=32649,
        transform=from_origin(500000, 5400300, 50, 50),
        nodata=0,
        tiled=True,
        blockxsize=16,
        blockysize=16,
        values=codes,
        indexes=1,
        scales=(0.5,),
        offsets=(900.0,),
        units="m",
        descriptions=("Measured elevation codes",),
        tags={"vertical_datum": "declared-test-datum"},
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(499900, 5399900, 500400, 5400400)], crs=32649
    )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L1"]},
        geometry=[LineString([(500000, 5400000), (500100, 5400000)])],
        crs=32649,
    )
    metadata: dict[str, Any] = {
        "project": "Attributable delivery",
        "epsg": 32649,
        "settings": asdict(Settings(initial_holes=1, reserve_holes=0)),
        "initial_metres": 100,
        "reserve_metres": 0,
        "limits": [],
        "equipment": {"operational_limits": []},
        "model_thresholds": [],
        "integrated_evidence": True,
    }
    output = tmp_path / "output"
    output.mkdir()

    def render(
        *,
        previous_profile_artifacts=(),
        context_rasters=(),
        context_vectors=(),
        volume_names=(),
        without_models=False,
        model_scenes=(),
        context_tables=(),
        native_models=(),
        **updates,
    ):
        metadata.update(updates)
        selected_volumes = [replace(volume, name=name) for name in volume_names] or [volume]
        if without_models:
            selected_volumes = []
        selected_profiles = {
            key: frame.assign(
                **{
                    f"{model.name}_{suffix}": frame[f"IP_{suffix}"]
                    for model in selected_volumes
                    for suffix in ("value", "supported", "high")
                }
            )
            for key, frame in profiles.items()
        }
        write_delivery(
            output,
            holes=holes,
            chemistry=chemistry,
            volumes=selected_volumes,
            profiles=selected_profiles,
            metadata=metadata,
            terrain=lambda e, n: np.full_like(e, 900.0),
            terrain_path=terrain_path,
            boundary=boundary,
            ip_lines=lines,
            magnetic_lines=lines,
            context_rasters=context_rasters,
            context_vectors=context_vectors,
            model_scenes=model_scenes,
            context_tables=context_tables,
            native_models=native_models,
            previous_profile_artifacts=previous_profile_artifacts,
        )
        figures = [
            {
                "path": path.name,
                "role": "figure",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size_bytes": path.stat().st_size,
            }
            for path in output.glob("*_Profile.png")
        ]
        write_run_report(
            output / "report.pdf",
            project_name=metadata["project"],
            run_id="delivery-test",
            epsg=metadata["epsg"],
            phases=[],
            artifacts=figures,
            facts=[
                {
                    "metadata": metadata,
                    "collars": holes.to_dict("records"),
                    "scoring_description": pxrf_scoring_description(metadata),
                }
            ],
        )
        return output

    return render, chemistry, holes, terrain_path


@pytest.mark.parametrize("manifest_mapping", [False, True])
def test_resolved_context_metadata_serializes_identically_in_all_delivery_products(
    delivery, tmp_path, monkeypatch, manifest_mapping
):
    from shapely.geometry import Point

    from mining_pipeline.products.scene_native import NativeScene

    render, _, _, _ = delivery
    original = render()
    model_source = tmp_path / "model_source"
    shutil.copytree(original, model_source)
    source_scene = model_source / "Drill_Programme_3D.html"
    source_body = NativeScene.read(source_scene).scene.payload["bodies"][0]
    source_vtu = model_source / source_body["authoritative_vtu"]["path"]
    qualification = tmp_path / "source_qualification.json"
    qualification.write_text('{"vertical_datum":"unknown"}', encoding="utf8")
    manifest = (
        {"path": qualification, "sha256": hashlib.sha256(qualification.read_bytes()).hexdigest()}
        if manifest_mapping
        else qualification
    )
    metadata = {
        "producer_metadata": qualification,
        "parameters": {"band_identity": np.int64(1), "unknown_uncertainty": np.nan},
    }
    raster = tmp_path / "context.tif"
    _write_test_raster(
        raster,
        width=4,
        height=4,
        count=1,
        dtype="float32",
        crs=32649,
        transform=from_origin(500000, 5400200, 50, 50),
        values=np.arange(16, dtype="float32").reshape(1, 4, 4),
    )
    vector = tmp_path / "context.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source_record": [17], "unit": ["ppm"]},
        geometry=[Point(500050, 5400100)],
        crs=32649,
    ).to_file(vector, layer="source")
    table = tmp_path / "context.csv"
    table.write_text("sample_id,reported_value,unit\n001,<2,ppm\n", encoding="utf8")
    common = {
        "scientific_metadata": metadata,
        "qualification": {"decision_use": "diagnostic_only", "reference": qualification},
    }
    from mining_pipeline.products import context_tables, scene_surfaces

    returned = {}

    def inspect_collection(producer, key):
        def inspect(*args, **kwargs):
            result = producer(*args, **kwargs)
            json.dumps(result[-1], allow_nan=False)
            returned[key] = result[-1]
            return result

        return inspect

    for module, name, key in (
        (scene_surfaces, "context_rasters", "rasters"),
        (scene_surfaces, "context_vectors", "vectors"),
        (scene_surfaces, "context_models", "model_scenes"),
        (context_tables, "deliver_context_tables", "context_tables"),
        (context_tables, "deliver_native_models", "native_models"),
    ):
        monkeypatch.setattr(module, name, inspect_collection(getattr(module, name), key))
    output = render(
        context_rasters=[
            {**common, "name": "Qualified band", "path": raster, "dataset_manifest": manifest}
        ],
        context_vectors=[
            {
                **common,
                "name": "Qualified source site",
                "path": vector,
                "layer": "source",
                "dataset_manifest": manifest,
            }
        ],
        model_scenes=[{**common, "name": "Diagnostic model", "path": source_scene}],
        context_tables=[{**common, "name": "Source table", "path": table}],
        native_models=[{**common, "name": "Native model", "path": source_vtu}],
    )
    evidence = json.loads((output / "Context_Evidence.json").read_text("utf8"))
    assert returned == evidence
    assert set(evidence) == {
        "rasters",
        "vectors",
        "model_scenes",
        "context_tables",
        "native_models",
    }
    for collection in evidence.values():
        assert len(collection) == 1
        json.dumps(collection, allow_nan=False)
    for collection in ("rasters", "vectors", "context_tables", "native_models"):
        record = evidence[collection][0]
        assert record["scientific_metadata"]["producer_metadata"] == str(qualification)
        assert record["scientific_metadata"]["parameters"] == {
            "band_identity": 1,
            "unknown_uncertainty": None,
        }
        assert record["qualification"]["reference"] == str(qualification)
    expected_manifest = (
        {**manifest, "path": str(qualification)} if manifest_mapping else str(qualification)
    )
    assert evidence["rasters"][0]["dataset_manifest"] == expected_manifest
    assert evidence["vectors"][0]["dataset_manifest"] == expected_manifest
    scene = NativeScene.read(output / "Drill_Programme_3D.html").scene.payload
    json.dumps(scene, allow_nan=False)
    contextual_body = next(body for body in scene["bodies"] if body.get("planning_excluded"))
    declaration = contextual_body["scientific_metadata"]["context_declaration"]
    assert declaration["scientific_metadata"]["parameters"]["unknown_uncertainty"] is None
    assert declaration["qualification"]["reference"] == str(qualification)
    assert "Qualified band" in (output / "Drill_Programme_3D.html").read_text("utf8")
    assert "drill programme" in (output / "Drill_Programme.html").read_text("utf8").lower()
    assert any(page.extract_text() for page in PdfReader(output / "report.pdf").pages)


def test_context_delivery_rejects_unsupported_metadata_objects(delivery, tmp_path):
    render, _, _, raster = delivery
    with pytest.raises(TypeError, match="not JSON serializable"):
        render(
            context_rasters=[
                {
                    "name": "Unsupported declaration",
                    "path": raster,
                    "scientific_metadata": {"unsupported": object()},
                }
            ]
        )
    assert not (tmp_path / "output" / "Context_Evidence.json").exists()


def test_native_3d_collar_material_preserves_the_declared_symbol_colour(delivery):
    render, _, _, _ = delivery
    output = render()
    with ZipFile(output / "Drill_Programme.qgz") as archive:
        xml = archive.read(next(name for name in archive.namelist() if name.endswith(".qgs")))
    project = ET.fromstring(xml)
    collar = next(
        layer
        for layer in project.findall("./projectlayers/maplayer")
        if layer.findtext("layername", "").startswith("Initial collars")
    )
    material = collar.find("./renderer-3d/symbol/material")
    assert material is not None
    assert material.attrib["ambient"] == material.attrib["diffuse"]


def test_conditional_surface_delivery_preserves_unknown_rl_and_has_no_model_forecasts(delivery):
    render, _, holes, _ = delivery
    holes["display_rl_m"] = holes.rl_m
    holes["display_end_elevation_m"] = holes.end_elevation_m
    holes["rl_m"] = np.nan
    holes["end_elevation_m"] = np.nan
    holes["target_intercept_from_m"] = np.nan
    holes["target_intercept_to_m"] = np.nan
    holes["perturbation_hits"] = np.nan
    holes["perturbation_cases"] = np.nan
    holes["perturbation_min_intersection_m"] = np.nan
    holes["readiness"] = "HOLD"
    holes["decision_use"] = "diagnostic_only"
    holes["evidence_role"] = "design_assumption"
    holes["terrain_basis"] = "Generic DEM; sensor and vertical datum unknown"
    holes["source_model"] = "surface screening; no subsurface model"
    output = render(
        without_models=True,
        planning_mode="conceptual_surface",
        readiness="HOLD",
        readiness_gates=["Obtain surveyed collars and validate local assays"],
    )
    collars = gpd.read_file(output / "Drill_Programme.gpkg", layer="planned_collar")
    traces = gpd.read_file(output / "Drill_Programme.gpkg", layer="planned_trace")
    assert collars.rl_m.isna().all()
    assert traces.end_elevation_m.isna().all()
    assert not collars.geometry.iloc[0].has_z
    assert not traces.geometry.iloc[0].has_z
    display = gpd.read_file(output / "Drill_Programme.gpkg", layer="conceptual_display_collar")
    assert display.geometry.iloc[0].z == 900
    assert display.rl_m.isna().all()
    assert display.evidence_role.tolist() == ["design_assumption"]
    assert display.readiness.tolist() == ["HOLD"]
    assert pd.read_csv(output / "Model_Intersections.csv").empty
    assert not list(output.glob("*_Supported_Target.ply"))
    assert not list(output.glob("*_Qualified_Model.vtu"))
    assert not list(output.glob("*_Profile.png"))
    document = SceneDocument((output / "Drill_Programme_3D.html").read_text("utf8"))
    scene = json.loads(document.text[document.start : document.end])
    assert not scene["bodies"]
    assert scene["status"].startswith("HOLD")
    hole = scene["drillholes"][0]
    assert hole["z"] == 900
    assert hole["actual_rl_m"] is None
    assert hole["target_intercept_from_m"] is None
    assert hole["target_intercept_to_m"] is None
    assert hole["qualification"]["decision_use"] == "diagnostic_only"
    assert hole["scientific_metadata"]["elevation_role"] == "design_assumption"
    assert "Generic DEM" in hole["elevation_basis"]
    text = (output / "Drill_Programme.html").read_text("utf8")
    pdf = " ".join(page.extract_text() for page in PdfReader(output / "report.pdf").pages)
    assert "Actual collar RL" in text and "design scenario" in text
    assert "rl_m" in pdf and "non-finite; unresolved" in pdf
    for content in (text, pdf):
        assert "HOLD" in content
        assert "surveyed collars" in content
        assert "Primary model interval:" not in content
        assert "Modelled primary interval:" not in content
        assert "nan" not in content.casefold()
    with ZipFile(output / "Drill_Programme.qgz") as archive:
        xml = archive.read(next(n for n in archive.namelist() if n.endswith(".qgs"))).decode()
    assert "actual RL unknown" in xml
    assert "Terrain-relative display" in xml
    project_xml = ET.fromstring(xml)
    scenario_ids = {
        layer.findtext("id")
        for layer in project_xml.findall("./projectlayers/maplayer")
        if any(
            f"layername={name}" in (layer.findtext("datasource") or "")
            for name in ("conceptual_display_collar", "conceptual_display_trace")
        )
    }
    assert len(scenario_ids) == 2
    terrain_layer = next(
        layer
        for layer in project_xml.findall("./projectlayers/maplayer")
        if layer.findtext("datasource") == "./Terrain.tif"
        or layer.findtext("datasource") == "Terrain.tif"
    )
    terrain_id = terrain_layer.findtext("id")
    saved_scene_ids = {
        layer.get("id") for layer in project_xml.findall(".//qgis3d/terrain/layers/layer")
    }
    assert saved_scene_ids == scenario_ids | {terrain_id}
    assert all(
        layer.get("checked") == "Qt::Unchecked"
        for layer in project_xml.findall(".//layer-tree-layer")
        if layer.get("id") in scenario_ids | {terrain_id}
    )
    camera = project_xml.find(".//view/camera-pose")
    assert camera is not None
    assert 900 < float(camera.attrib["z"]) < 920
    origin = project_xml.find(".//view/qgis3d/origin")
    assert origin is not None and float(origin.attrib["z"]) == 0
    scenario_symbol_types = set()
    for layer in project_xml.findall("./projectlayers/maplayer"):
        if layer.findtext("id") in scenario_ids:
            symbol = layer.find("./renderer-3d/symbol")
            assert symbol is not None
            scenario_symbol_types.add(symbol.get("type"))
            material = symbol.find("material")
            assert material is not None
            assert (material.get("ambient") or "").split(",rgb:")[0] == "215,35,45,255"
            if symbol.get("type") == "point":
                assert symbol.get("material_type") == "phong"
                assert material.get("ambient") == material.get("diffuse")
            else:
                assert symbol.get("type") == "line"
                assert symbol.get("material_type") == "simpleline"
                assert material.get("diffuse") is None
    assert scenario_symbol_types == {"point", "line"}
    holes["rl_m"] = holes.display_rl_m
    with pytest.raises(ValueError, match="unknown actual RL"):
        render(without_models=True, planning_mode="conceptual_surface", readiness="HOLD")


def test_diagnostic_models_reuse_native_geometry_without_surface_scout_forecasts(
    delivery, tmp_path
):
    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface
    from mining_pipeline.products.scene_native import NativeScene
    from mining_pipeline.products.scene_surfaces import model_scene_dependencies

    render, _, holes, _ = delivery
    original = render()
    source = tmp_path / "regional_model"
    shutil.copytree(original, source)
    source_html = source / "Drill_Programme_3D.html"
    source_scene = NativeScene.read(source_html)
    source_body = source_scene.scene.payload["bodies"][0]
    source_vtu = source / source_body["authoritative_vtu"]["path"]
    original_hash = hashlib.sha256(source_vtu.read_bytes()).hexdigest()
    record = {"path": source_html, "name": "Regional IP", "group": "Geophysics | regional IP"}
    assert set(model_scene_dependencies([record])) == {source_html, source_vtu}
    holes["display_rl_m"] = holes.rl_m
    holes["display_end_elevation_m"] = holes.end_elevation_m
    holes[["rl_m", "end_elevation_m", "target_intercept_from_m", "target_intercept_to_m"]] = np.nan
    holes["readiness"] = "HOLD"
    holes["decision_use"] = "diagnostic_only"
    output = render(
        without_models=True,
        planning_mode="conceptual_surface",
        readiness="HOLD",
        model_scenes=[record, record],
        previous_profile_artifacts=[
            {
                "path": "DDH-01_Profile.png",
                "sha256": hashlib.sha256(
                    (original / "DDH-01_Profile.png").read_bytes()
                ).hexdigest(),
            }
        ],
    )
    delivered_scene = NativeScene.read(output / "Drill_Programme_3D.html")
    assert len(delivered_scene.scene.payload["bodies"]) == 1
    body = delivered_scene.scene.payload["bodies"][0]
    assert body["planning_excluded"] is True
    assert body["visible_default"] is False
    assert body["decision_use"] == "diagnostic_only"
    assert body["model_qualification"] == source_body["qualification"]
    assert body["scientific_metadata"]["vertical_datum"] == "unknown"
    assert body["elevation_shift_m"] == source_body["elevation_shift_m"]
    assert body["vertices"] == source_body["vertices"]
    assert body["faces"] == source_body["faces"]
    native = output / body["authoritative_vtu"]["path"]
    assert hashlib.sha256(native.read_bytes()).hexdigest() == original_hash
    assert hashlib.sha256(source_vtu.read_bytes()).hexdigest() == original_hash
    np.testing.assert_array_equal(
        delivered_scene.volume(body["node_id"]).points,
        source_scene.volume(source_body["node_id"]).points,
    )
    surfaces = gpd.read_file(output / "Model_Surfaces.gpkg", layer="model_surface")
    assert surfaces.planning_excluded.tolist() == [True]
    assert surfaces.decision_use.tolist() == ["diagnostic_only"]
    from mining_pipeline.core.spatial.model_surfaces import surface_geometry

    assert surfaces.geometry.iloc[0].equals_exact(
        surface_geometry(*decode_display_surface(body)), tolerance=0
    )
    assert pd.read_csv(output / "Model_Intersections.csv").empty
    assert not list(output.glob("*_Profile.png"))
    evidence = json.loads((output / "Context_Evidence.json").read_text("utf8"))["model_scenes"]
    assert evidence[0]["planning_excluded"] is True
    with ZipFile(output / "Drill_Programme.qgz") as archive:
        xml = archive.read(next(n for n in archive.namelist() if n.endswith(".qgs"))).decode()
    assert "Geophysics | regional IP" in xml


def test_same_basename_context_rasters_keep_their_own_qgis_sources(delivery, tmp_path):
    render, _, _, _ = delivery
    inputs = []
    for index, year in enumerate((2005, 2001, 2004), 1):
        folder = tmp_path / str(year)
        folder.mkdir()
        source_path = folder / "SWIR_AlOH_Proxy.tif"
        with (
            rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True),
            rasterio.open(
                source_path,
                "w",
                driver="GTiff",
                height=4,
                width=4,
                count=2,
                dtype="float32",
                crs=32649,
                transform=from_origin(500000, 5400200, 50, 50),
                nodata=-9999,
            ) as source,
        ):
            values = np.arange(32, dtype="float32").reshape(2, 4, 4) + index * 100
            values[0, 0, 0] = 0
            source.write(values)
            mask = np.full((4, 4), 255, dtype="uint8")
            mask[3, 3] = 0
            source.write_mask(mask)
            source.scales = (0.1, 0.2)
            source.offsets = (-0.01, 0.02)
            source.set_band_description(1, "SWIR AlOH proxy")
            source.set_band_description(2, "Supporting reflectance")
            source.set_band_unit(1, "unitless")
            source.set_band_unit(2, "reflectance")
            source.update_tags(acquisition_year=str(year), evidence_role="context")
        inputs.append((f"ASTER {year}", source_path))
    hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for _, path in inputs}
    output = render(context_rasters=inputs)
    with ZipFile(output / "Drill_Programme.qgz") as archive:
        root = ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    sources = {
        layer.findtext("layername"): layer.findtext("datasource")
        for layer in root.findall(".//projectlayers/maplayer")
    }
    delivered = [output / str(sources[name]) for name, _ in inputs]
    assert len(set(delivered)) == len(inputs)
    for (name, source_path), target in zip(inputs, delivered, strict=True):
        assert target.parent == output
        assert target.is_file(), name
        assert hashlib.sha256(target.read_bytes()).hexdigest() == hashes[source_path]
        assert hashlib.sha256(source_path.read_bytes()).hexdigest() == hashes[source_path]
        with rasterio.open(source_path) as source, rasterio.open(target) as result:
            np.testing.assert_array_equal(result.read(), source.read())
            np.testing.assert_array_equal(result.read_masks(), source.read_masks())
            assert result.tags() == source.tags()
            assert (result.crs, result.transform, result.nodata) == (
                source.crs,
                source.transform,
                source.nodata,
            )
            assert (result.scales, result.offsets, result.units, result.descriptions) == (
                source.scales,
                source.offsets,
                source.units,
                source.descriptions,
            )


def test_declared_remote_context_is_in_both_scene_and_qgis(delivery, tmp_path):
    render, _, _, _ = delivery
    raster = tmp_path / "SWIR.tif"
    _write_test_raster(
        raster,
        count=3,
        height=2,
        width=3,
        dtype="float32",
        crs=32649,
        transform=from_origin(500000, 5400200, 50, 50),
        values=np.arange(18, dtype="float32").reshape(3, 2, 3) / 100,
        descriptions=("SWIR 4", "SWIR 6", "SWIR 8"),
    )
    vector = tmp_path / "geology.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"unit": ["mapped rock"], "source_locator": ["map:unit17"]},
        geometry=[box(500000, 5400000, 500100, 5400100)],
        crs=32649,
    ).to_file(vector, layer="geology")
    output = render(
        context_rasters=[
            {
                "name": "ASTER SWIR",
                "path": raster,
                "kind": "rgb",
                "bands": [1, 2, 3],
                "group": "Remote sensing | SWIR",
                "role": "derived",
                "qualification": {"decision_use": "diagnostic_only"},
            }
        ],
        context_vectors=[
            {
                "name": "Mapped geology",
                "path": vector,
                "layer": "geology",
                "role": "interpretation",
                "group": "Geology",
            }
        ],
    )
    text = (output / "Drill_Programme_3D.html").read_text(encoding="utf8")
    document = SceneDocument(text)
    scene = json.loads(text[document.start : document.end])
    surface = next(item for item in scene["surfaces"] if item["name"] == "ASTER SWIR")
    assert surface["legend"]["bands"] == [1, 2, 3]
    assert surface["qualification"]["decision_use"] == "diagnostic_only"
    overlay = next(item for item in scene["overlays"] if item["name"] == "Mapped geology")
    assert overlay["rings"][0]["attributes"]["source_locator"] == "map:unit17"
    assert scene["drillholes"][0]["kind"] == "proposed"
    assert "powerPreference:'high-performance'" in text
    with ZipFile(output / "Drill_Programme.qgz") as archive:
        root = ET.fromstring(
            archive.read(next(name for name in archive.namelist() if name.endswith(".qgs")))
        )
    names = {item.findtext("layername") for item in root.findall(".//projectlayers/maplayer")}
    assert {"ASTER SWIR", "Mapped geology"} <= names
    context = json.loads((output / "Context_Evidence.json").read_text(encoding="utf8"))
    assert context["rasters"][0]["role"] == "derived"
    assert context["vectors"][0]["source_count"] == 1
    import pyogrio

    registry = pyogrio.read_dataframe(output / "Evidence_Registry.gpkg", layer="context_evidence")
    assert set(registry.record_kind) == {"rasters", "vectors"}
    for row in registry.itertuples():
        assert json.loads(row.evidence_record_json) == context[row.record_kind][0]
    assert "Shared evidence, source references and qualification" in names


def test_regional_context_raster_keeps_local_conceptual_terrain_support(delivery, tmp_path):
    from mining_pipeline.core.datasets.scientific_scene import ScientificScene

    render, _, holes, _ = delivery
    holes["display_rl_m"] = holes.rl_m
    holes["display_end_elevation_m"] = holes.end_elevation_m
    holes["rl_m"] = np.nan
    holes["end_elevation_m"] = np.nan
    holes["target_intercept_from_m"] = np.nan
    holes["target_intercept_to_m"] = np.nan
    holes["readiness"] = "HOLD"
    holes["decision_use"] = "diagnostic_only"
    holes["source_model"] = "surface screening; no subsurface model"
    output = render(without_models=True, planning_mode="conceptual_surface", readiness="HOLD")
    original = ScientificScene.read(output / "Drill_Programme_3D.html").payload["terrain"]
    raster = tmp_path / "regional_context.tif"
    _write_test_raster(
        raster,
        count=1,
        height=2,
        width=3,
        dtype="float32",
        crs=32649,
        transform=from_origin(100000, 6000000, 200000, 200000),
        values=np.ones((1, 2, 3), dtype="float32"),
    )
    output = render(
        without_models=True,
        context_rasters=[
            {"name": "Regional optical context", "path": raster, "role": "diagnostic_only"}
        ],
    )
    scene = ScientificScene.read(output / "Drill_Programme_3D.html").payload
    for key in (
        "extent",
        "nx",
        "ny",
        "z",
        "observed_valid",
        "derived_interpolated",
        "display_fallback",
        "source_index",
    ):
        assert scene["terrain"][key] == original[key]
    support = scene["terrain"]["scientific_metadata"]["display_support"]
    assert support["extent"] == original["extent"]
    assert (
        support["regional_ground_support"] == "unavailable outside the retained local terrain grid"
    )
    assert any(item["name"] == "Regional optical context" for item in scene["surfaces"])
    with rasterio.open(output / "Context_Raster_01.tif") as native:
        assert tuple(native.bounds) == (100000, 5600000, 700000, 6000000)


def test_model_labels_produce_distinct_windows_safe_surface_and_volume_paths(delivery):
    import pyvista as pv

    render, _, _, _ = delivery
    names = ("IP | one", "IP / one")
    output = render(volume_names=names)
    document = SceneDocument((output / "Drill_Programme_3D.html").read_text(encoding="utf8"))
    scene = json.loads(document.text[document.start : document.end])
    assert len(scene["bodies"]) == len(names)
    surface_paths = list(output.glob("*_Supported_Target.ply"))
    assert len(set(surface_paths)) == len(names)
    native_paths = [output / body["authoritative_vtu"]["path"] for body in scene["bodies"]]
    assert len(set(native_paths)) == len(names)
    for path in surface_paths + native_paths:
        assert path.parent == output
        assert not any(character in path.name for character in '<>:"/\\|?*')
        assert path.is_file()
    for path in native_paths:
        native = pv.read(path)
        np.testing.assert_array_equal(native["chargeability_mv_v"], np.full(8, 20.0))
        assert (
            json.loads(str(native.field_data["scientific_metadata_json"][0]))["vertical_datum"]
            == "unknown"
        )


def test_delivered_terrain_crop_keeps_clipped_pixel_origin(delivery):
    render, _, _, _ = delivery
    output = render()
    with rasterio.open(output / "Terrain.tif") as result:
        assert result.bounds == pytest.approx((500000, 5400000, 500250, 5400250))
        assert result.transform == from_origin(500000, 5400250, 50, 50)
        assert result.read(1)[0, 0] == 7


def test_delivered_terrain_preserves_zero_nodata_and_calibration(delivery):
    render, _, _, _ = delivery
    output = render()
    with rasterio.open(output / "Terrain.tif") as result:
        values = result.read(1, masked=True)
        assert np.ma.getmaskarray(values).sum() == 1
        assert result.scales == (0.5,)
        assert result.offsets == (900.0,)
        assert result.units == ("m",)
        assert result.tags()["vertical_datum"] == "declared-test-datum"
        assert result.descriptions == ("Measured elevation codes",)


def test_integrated_pxrf_scoring_is_described_consistently_in_all_views(delivery):
    render, chemistry, holes, _ = delivery
    actual = IntegratedEvidence(chemistry).contributions([[500075, 5400000]])["surface"][0]
    assert actual == holes.surface_contribution.iloc[0] == 10
    output = render()
    report = (output / "Drill_Programme.html").read_text(encoding="utf8")
    pdf = " ".join(page.extract_text() for page in PdfReader(output / "report.pdf").pages)
    document = SceneDocument((output / "Drill_Programme_3D.html").read_text(encoding="utf8"))
    scene = json.loads(document.text[document.start : document.end])
    for text in (report, pdf, " ".join(scene["scene_notes"])):
        assert "pXRF can contribute" in text
        assert "10" in text and "20" in text
        assert "does not enter the score" not in text
        assert "not scored" not in text
        assert "kept out of the score" not in text


def test_namespaced_drill_delivery_retains_ids_and_unrelated_profiles(delivery):
    render, _, holes, _ = delivery
    hole_id = "KH-20261007-01"
    holes.loc[0, "drill_hole_id"] = hole_id
    output = render()
    unrelated = output / "DDH-99_Model_Profile.csv"
    unrelated.write_text("private field note\n", encoding="utf-8")
    output = render()
    assert unrelated.read_text(encoding="utf-8") == "private field note\n"
    assert (output / f"{hole_id}_Profile.png").is_file()
    assert hole_id in (output / "Drill_Programme.html").read_text(encoding="utf-8")
    assert hole_id in " ".join(
        page.extract_text() for page in PdfReader(output / "report.pdf").pages
    )
    collars = gpd.read_file(output / "Drill_Programme.gpkg", layer="planned_collar")
    traces = gpd.read_file(output / "Drill_Programme.gpkg", layer="planned_trace")
    assert collars.drill_hole_id.tolist() == traces.drill_hole_id.tolist() == [hole_id]
    document = SceneDocument((output / "Drill_Programme_3D.html").read_text(encoding="utf-8"))
    scene = json.loads(document.text[document.start : document.end])
    assert [hole["id"] for hole in scene["drillholes"]] == [hole_id]


@pytest.mark.parametrize("edit_after_capture", [False, True])
def test_renderer_cleans_only_recorded_unchanged_superseded_profiles(delivery, edit_after_capture):
    from mining_pipeline.core.drilling.inputs import owned_profile_artifacts, search_artifacts

    render, _, holes, _ = delivery
    output = render()
    holes.to_csv(output / "Drill_Collars.csv", index=False)
    (output / "Drill_Candidates.csv").write_text("candidate_id\nC1\n")
    old_profile = output / "DDH-01_Model_Profile.csv"
    old_profile.write_text("downhole_m\n5\n")
    (output / "Drill_Programme.json").write_text(
        json.dumps({"search_artifacts": search_artifacts(output)})
    )
    recorded = owned_profile_artifacts(output)
    if edit_after_capture:
        old_profile.write_text("field correction after capture\n")
    unrelated = output / "DDH-99_Model_Profile.csv"
    unrelated.write_text("unrelated notes\n")
    holes.loc[0, "drill_hole_id"] = "KH-20261007-01"
    render(previous_profile_artifacts=recorded)
    assert old_profile.exists() == edit_after_capture
    assert not (output / "DDH-01_Profile.png").exists()
    assert unrelated.read_text() == "unrelated notes\n"
    assert (output / "KH-20261007-01_Profile.png").is_file()


def test_explicit_pxrf_exclusion_policy_overrides_legacy_integrated_flag(delivery):
    render, _, _, _ = delivery
    output = render(scoring_policy={"pxrf_contributes": False})
    report = (output / "Drill_Programme.html").read_text(encoding="utf8")
    assert "pXRF is screening context and does not enter the score" in report


def test_shared_report_preserves_long_hole_rationale_and_existing_profile(delivery):
    render, _, holes, _ = delivery
    sentence = "Qualified model contrast at the aim, with unknown grade and field conditions."
    holes.loc[0, "target_rationale"] = (sentence + " ") * 12
    output = render()
    reader = PdfReader(output / "report.pdf")
    text = " ".join(" ".join(page.extract_text() for page in reader.pages).split())
    assert text.count(sentence) == 12
    from pypdf.generic import DictionaryObject

    resources = [page["/Resources"] for page in reader.pages]
    assert all(isinstance(resource, DictionaryObject) for resource in resources)
    assert any(
        "/XObject" in resource for resource in resources if isinstance(resource, DictionaryObject)
    )
    assert (output / "DDH-01_Profile.png").is_file()
    assert not (output / "Drill_Programme.pdf").exists()


def test_unrecorded_pxrf_policy_stays_unknown():
    assert "was not recorded" in pxrf_scoring_description({})
    assert "does not enter" not in pxrf_scoring_description({})


def test_delivered_native_cells_keep_support_identity_and_processed_coordinates(delivery):
    import pyvista as pv

    from mining_pipeline.core.datasets.scientific_scene import (
        ScientificScene,
        decode_display_surface,
    )
    from mining_pipeline.products.scene_native import NativeScene

    render, _, _, source_path = delivery
    input_vtu = source_path.parent / "input.vtu"
    original_bytes = input_vtu.read_bytes()
    output = render()
    document = SceneDocument((output / "Drill_Programme_3D.html").read_text(encoding="utf8"))
    scene = json.loads(document.text[document.start : document.end])
    record = scene["bodies"][0]
    authority = record["authoritative_vtu"]
    native_path = output / authority["path"]
    assert hashlib.sha256(native_path.read_bytes()).hexdigest() == authority["sha256"]
    assert input_vtu.read_bytes() == original_bytes
    native = pv.read(native_path)
    original = pv.read(input_vtu)
    np.testing.assert_allclose(native.points, original.points + [0, 0, 20])
    np.testing.assert_array_equal(native.cell_data["planning_supported"], [0] + [1] * 7)
    np.testing.assert_array_equal(native.cell_data["support_doi_passes"], [0] + [1] * 7)
    np.testing.assert_array_equal(native["original_cell_id"], original["original_cell_id"])
    np.testing.assert_array_equal(native["source_cell_ordinal"], np.arange(8))
    source_metadata = json.loads(native.field_data["scientific_metadata_json"][0])
    assert source_metadata["source_sha256"] == hashlib.sha256(original_bytes).hexdigest()
    assert source_metadata["elevation_shift_m"] == 20
    assert authority["coordinate_state"] == "processed"
    assert record["elevation_shift_m"] == 0
    points, _ = decode_display_surface(record)
    assert points[:, 2].min() >= 780
    assert points[:, 2].max() == pytest.approx(880)
    native_scene = NativeScene(ScientificScene.from_portable(scene), asset_root=output)
    picked = native_scene.pick(record["node_id"], [500025, 5400025, 805])
    assert picked is not None
    assert picked["cell_data"]["planning_supported"] == 0
    assert picked["original_cell_id"] == 100
    assert picked["source_world_xyz_m"] == [500025, 5400025, 785]
    assert picked["unit"] == "mV/V"
    assert picked["scientific_metadata"]["uncertainty"] == {"state": "unknown"}
    assert picked["identity_bound"]


@pytest.mark.parametrize("target_epsg", [32649, 32650])
def test_terrain_crop_retains_explicit_mask_valid_zero_and_datum(tmp_path, target_epsg):
    from rasterio.warp import transform_bounds

    from mining_pipeline.core.spatial.raster_writers import read_elevation

    source_path = tmp_path / "masked-zero.tif"
    valid = np.full((6, 6), 255, "uint8")
    valid[2:4, 2:4] = 0
    values = np.zeros((6, 6), "int16")
    values[2:4, 2:4] = -1234
    with rasterio.open(
        source_path,
        "w",
        driver="GTiff",
        height=6,
        width=6,
        count=1,
        dtype="int16",
        crs=32649,
        transform=from_origin(500000, 5400300, 50, 50),
        nodata=0,
    ) as source:
        source.write(values, 1)
        source.write_mask(valid)
        source.scales, source.offsets = (2.0,), (1000.0,)
        source.set_band_unit(1, "ft")
        source.update_tags(vertical_datum="test-vertical-reference")
        source.update_tags(ns="scientific", acquisition_id="terrain-test-1")
    extent = transform_bounds(32649, target_epsg, 499900, 5399900, 500400, 5400400)
    output = tmp_path / "Terrain.tif"
    _write_terrain_crop(output, source_path, extent, epsg=target_epsg)
    with rasterio.open(output) as cropped:
        observed = cropped.read(1, masked=True)
        assert observed.count() > 0
        assert np.ma.getmaskarray(observed).any()
        np.testing.assert_allclose(observed.compressed(), 0)
        np.testing.assert_allclose(read_elevation(cropped).compressed(), 304.8)
        assert cropped.crs.to_epsg() == target_epsg
        assert cropped.tags()["vertical_datum"] == "test-vertical-reference"
        assert cropped.tags(ns="scientific")["acquisition_id"] == "terrain-test-1"
        parent = json.loads(cropped.tags()["source_raster_contract"])
        assert parent["path"] == str(source_path)


@pytest.mark.parametrize("local", [False, True])
def test_programme_gis_surface_preserves_world_coordinates_and_qualification(tmp_path, local):
    from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
    from mining_pipeline.core.spatial.model_surfaces import encode_surface
    from mining_pipeline.products.programme_delivery import _canonical_gis

    points = np.array(
        [[500000.125, 5400000.5, 874], [500001.125, 5400000.5, 874], [500000.125, 5400001.5, 875]]
    )
    faces = np.array([[0, 1, 2]])
    qualification = {
        "fit_status": "FIT_TARGET_NOT_REACHED",
        "doi_state": "failed",
        "decision_use": "diagnostic_only",
        "decision_basis": "Synthetic failed fit",
    }
    metadata = {"acquisition_ids": ["survey-A"], "uncertainty": {"state": "unknown"}}
    native_support = {"geometry": "native_model_cells", "mask": "planning_supported"}
    record = {
        "name": "Full model | test",
        "quantity": "mvi_amplitude",
        "level": 1,
        "render_method": "original test triangles",
        "planning_use": "Diagnostic only",
        "planning_excluded": True,
        "exclusion_reason": "Synthetic failed fit",
        "colour": [1, 0, 0],
        "unit": "A/m",
        "qualification": qualification,
        "scientific_metadata": metadata,
        "native_support": native_support,
        **qualification,
        **(encode_display_surface(points, faces) if local else encode_surface(points, faces)),
    }
    _canonical_gis(tmp_path, [record], 32649)
    frame = gpd.read_file(tmp_path / "Model_Surfaces.gpkg", layer="model_surface")
    assert frame.total_bounds == pytest.approx(
        [500000.125, 5400000.5, 500001.125, 5400001.5], abs=1e-6, rel=0
    )
    row = frame.iloc[0]
    assert row.unit == "A/m"
    assert row.decision_use == "diagnostic_only"
    assert json.loads(row.qualification_json) == qualification
    assert json.loads(row.scientific_metadata_json) == metadata
    assert json.loads(row.native_support_json) == native_support


def test_programme_body_handoff_preserves_existing_exclusion_and_source_shift():
    from mining_pipeline.core.datasets.scientific_scene import (
        decode_display_surface,
        encode_display_surface,
    )
    from mining_pipeline.products.programme_delivery import canonical_bodies

    points = np.array(
        [[500000.125, 5400000.5, 900], [500001.125, 5400000.5, 900], [500000.125, 5400001.5, 901]]
    )
    faces = np.array([[0, 1, 2]])
    qualification = {
        "fit_status": "FIT_TARGET_NOT_REACHED",
        "doi_state": "estimated",
        "decision_use": "diagnostic_only",
        "decision_basis": "Synthetic failed fit",
    }
    body = {
        "scope": "block_B01",
        "quantity": "mvi_amplitude",
        "name": "test",
        "level": 1,
        "percentile": 90,
        "elevation_shift_m": 0,
        "planning_excluded": True,
        "exclusion_reason": "Synthetic failed fit",
        "qualification": qualification,
        "scientific_metadata": {"uncertainty": {"state": "unknown"}},
        "native_support": {"geometry": "native_model_cells"},
        **qualification,
        **encode_display_surface(points, faces),
    }
    result = canonical_bodies(
        {"bodies": [body]},
        {"bodies": []},
        {
            "input_spec": {
                "volumes": [{"name": "block_B01_MVI", "scope": "B01", "elevation_shift_m": -26}]
            },
            "excluded_models": [],
        },
    )[0]
    actual, actual_faces = decode_display_surface(result)
    np.testing.assert_allclose(actual, points + [0, 0, -26], atol=1e-6)
    np.testing.assert_array_equal(actual_faces, faces)
    assert result["planning_excluded"]
    assert not result["visible_default"]
    assert result["exclusion_reason"] == "Synthetic failed fit"
    assert result["qualification"] == body["qualification"]
    assert result["scientific_metadata"] == body["scientific_metadata"]
    assert result["native_support"] == body["native_support"]


def test_programme_processed_native_alignment_is_repeat_safe_and_preserves_source_pick(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.datasets.scientific_scene import (
        ScientificScene,
        decode_display_surface,
        encode_display_surface,
    )
    from mining_pipeline.products.programme_delivery import canonical_bodies
    from mining_pipeline.products.scene_native import NativeScene

    mesh = pv.ImageData(
        dimensions=(2, 2, 2), spacing=(10, 10, 10), origin=(500000, 5400000, 800)
    ).cast_to_unstructured_grid()
    mesh["mvi_amplitude"] = np.array([0.05])
    mesh["original_cell_id"] = np.array([77])
    source = tmp_path / "processed.vtu"
    mesh.save(source)
    source_bytes = source.read_bytes()
    points = np.array([[500000, 5400000, 800], [500010, 5400000, 800], [500000, 5400010, 810]])
    body = {
        "scope": "block_B01",
        "quantity": "mvi_amplitude",
        "quantity_field": "mvi_amplitude",
        "unit": "A/m",
        "name": "test",
        "level": 0.04,
        "percentile": 90,
        "elevation_shift_m": 0,
        "source_elevation_shift_m": 20,
        "scientific_metadata": {"elevation_shift_m": 20, "uncertainty": {"state": "unknown"}},
        "qualification": {
            "fit_status": "FIT_TARGET_REACHED",
            "doi_state": "estimated",
            "decision_use": "eligible",
            "decision_basis": "Synthetic alignment test",
        },
        "authoritative_vtu": {
            "path": source.name,
            "sha256": hashlib.sha256(source_bytes).hexdigest(),
            "coordinate_state": "processed",
        },
        **encode_display_surface(points, np.array([[0, 1, 2]])),
    }
    metadata = {
        "input_spec": {"volumes": [{"scope": "B01", "elevation_shift_m": 30}]},
        "excluded_models": [],
    }
    aligned = canonical_bodies({"bodies": [body]}, {"bodies": []}, metadata)[0]
    repeated = canonical_bodies({"bodies": [aligned]}, {"bodies": []}, metadata)[0]
    for record in (aligned, repeated):
        actual, _ = decode_display_surface(record)
        np.testing.assert_allclose(actual, points + [0, 0, 10], atol=1e-6, rtol=0)
        assert record["elevation_shift_m"] == 10
        assert record["source_elevation_shift_m"] == 30
        scene = ScientificScene.from_portable(
            {"epsg": 32649, "origin": [500000, 5400000, 0], "bodies": [record]}
        )
        native = NativeScene(scene, asset_root=tmp_path)
        picked = native.pick(scene.payload["bodies"][0]["node_id"], [500005, 5400005, 815])
        assert picked is not None
        assert picked["original_cell_id"] == 77
        assert picked["source_world_xyz_m"] == [500005, 5400005, 785]
        assert picked["cell_data"]["mvi_amplitude"] == pytest.approx(0.05)
        assert picked["unit"] == "A/m"
    assert source.read_bytes() == source_bytes


def test_programme_handoff_rejects_conflicting_model_qualification():
    from mining_pipeline.products.programme_delivery import canonical_bodies

    record = {
        "name": "test",
        "fit_status": "FIT_TARGET_REACHED",
        "doi_state": "estimated",
        "decision_use": "eligible",
        "decision_basis": "Synthetic qualified test",
        "qualification": {
            "fit_status": "FIT_TARGET_NOT_REACHED",
            "doi_state": "failed",
            "decision_use": "diagnostic_only",
            "decision_basis": "Synthetic failed fit",
        },
    }
    with pytest.raises(ValueError, match="qualification disagree"):
        canonical_bodies(
            {"bodies": []},
            {"bodies": [record]},
            {"input_spec": {"volumes": []}, "excluded_models": []},
        )
