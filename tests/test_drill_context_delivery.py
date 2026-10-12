import base64
import io
import json
import subprocess
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import rasterio.shutil as rio_shutil  # ty: ignore[unresolved-import]
from PIL import Image
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds
from shapely.geometry import LineString, Point, box

from mining_pipeline.products.scene_surfaces import context_rasters, context_vectors
from tests.helpers.browser import require_node


def test_canonical_subset_vector_keeps_original_identity_and_domain_attributes(tmp_path):
    import pandas as pd

    from mining_pipeline.core.datasets.normalized_data import normalize

    original = tmp_path / "journal.csv"
    original.write_text(
        "sample_id,easting,northing,depth_cm\nA,500000,5100000,10\nB,500010,5100010,20\n"
    )
    data = normalize(
        original,
        family="soil_journal",
        reader=lambda: ({"soil_samples": pd.read_csv(original)}, {"depth_unit": "cm"}),
        validator=lambda data: None,
        code_paths=[Path(__file__)],
        cache_root=tmp_path / "cache",
    )
    selected = data.tables["soil_samples"].iloc[[1]].copy()
    selected["qualification"] = "field metadata only"
    source = tmp_path / "prepared_subset.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        selected, geometry=gpd.points_from_xy(selected.easting, selected.northing), crs=32649
    ).to_file(source, layer="soil")
    output = tmp_path / "delivery"
    output.mkdir()
    layers, overlays, evidence = context_vectors(
        output,
        [
            {
                "name": "Existing soil site",
                "path": source,
                "layer": "soil",
                "scientific_metadata": {
                    "input_journals": [{"dataset_manifest": str(data.directory / "dataset.json")}]
                },
            }
        ],
        epsg=32649,
    )
    delivered = gpd.read_file(
        output / "Context_Vectors.gpkg", layer=layers[0].source.split("=")[-1]
    )
    assert delivered._source_id.tolist() == selected._source_id.tolist()
    assert delivered._source_record.tolist() == selected._source_record.tolist() == [2]
    assert delivered.depth_cm.tolist() == [20]
    assert delivered.qualification.tolist() == ["field metadata only"]
    assert overlays[0]["rings"][0]["attributes"]["_source_record"] == 2
    assert evidence[0]["scientific_metadata"]["counts_as_new_observation"] is False
    descriptor = {
        "name": "Existing soil site",
        "path": source,
        "layer": "soil",
        "scientific_metadata": {
            "input_journals": [{"dataset_manifest": str(data.directory / "dataset.json")}]
        },
    }
    selected["depth_cm"] = 21
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        selected, geometry=gpd.points_from_xy(selected.easting, selected.northing), crs=32649
    ).to_file(source, layer="soil")
    with pytest.raises(ValueError, match="changed original field: depth_cm"):
        context_vectors(output, [descriptor], epsg=32649)
    selected["depth_cm"] = 20
    selected["_source_record"] = 99
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        selected, geometry=gpd.points_from_xy(selected.easting, selected.northing), crs=32649
    ).to_file(source, layer="soil")
    with pytest.raises(ValueError, match="unknown source record"):
        context_vectors(output, [descriptor], epsg=32649)
    with pytest.raises(ValueError, match="reserved or repeated"):
        context_vectors(
            output, [{"name": "Undeclared export", "path": source, "layer": "soil"}], epsg=32649
        )


def test_declared_vector_reuses_canonical_wkb_identity_and_payload_dependencies(tmp_path):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.normalized_data import load_dataset
    from mining_pipeline.core.datasets.scientific_contract import ScientificDeclaration
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table
    from mining_pipeline.products.scene_surfaces import context_vector_dependencies

    original = tmp_path / "field.gpkg"
    expected = Point(500000, 5100000)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source_locator": ["original:23"], "qualification": ["unknown datum"]},
        geometry=[expected],
        crs=32649,
    ).to_file(original, layer="field")
    data = normalize_table(
        original,
        family="field",
        declaration={"layer": "field"},
        required_columns=set(),
        cache_root=tmp_path / "cache",
    )
    contract = data.scientific_contract(
        ScientificDeclaration(family="field", representation="vector", evidence_kind="observation")
    )
    contract_path = data.directory / "scientific_contract.json"
    contract_path.write_text(contract.model_dump_json(indent=2), encoding="utf8")
    view = tmp_path / "view.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source_locator": ["display copy"]}, geometry=[Point(1, 2)], crs=32649
    ).to_file(view, layer="field")
    descriptor = {
        "name": "Field",
        "path": view,
        "layer": "field",
        "scientific_metadata": {
            "canonical_dataset": str(data.directory / "dataset.json"),
            "scientific_contract_sha256": contract.fingerprint(),
        },
    }
    output = tmp_path / "delivery"
    output.mkdir()
    layers, overlays, evidence = context_vectors(output, [descriptor], epsg=32649)
    native = gpd.read_file(output / "Context_Vectors.gpkg", layer=layers[0].source.split("=")[-1])
    assert native.geometry.iloc[0].equals_exact(expected, 0)
    assert native.source_locator.tolist() == ["original:23"]
    assert native._source_id.tolist() == data.tables["records"]._source_id.tolist()
    assert overlays[0]["rings"][0]["attributes"]["qualification"] == "unknown datum"
    assert evidence[0]["normalized_manifest"] == str(data.directory / "dataset.json")
    metadata = evidence[0]["scientific_metadata"]
    assert metadata["scientific_contract_sha256"] == sha256_file(contract_path)
    assert metadata["scientific_contract_fingerprint"] == contract.fingerprint()
    assert metadata["source_declared_scientific_contract_sha256"] == contract.fingerprint()
    delivered_manifest = output / metadata["delivered_canonical_manifests"][0]
    copied = load_dataset(delivered_manifest.parent)
    assert copied.tables["records"].equals(data.tables["records"])
    assert (
        delivered_manifest.parent / contract_path.name
    ).read_bytes() == contract_path.read_bytes()
    dependencies = context_vector_dependencies([descriptor])
    assert view.resolve() in dependencies
    assert (data.directory / "dataset.json").resolve() in dependencies
    assert (data.directory / data.manifest["tables"]["records"]["file"]).resolve() in dependencies
    assert contract_path.resolve() in dependencies


@pytest.mark.parametrize("spatial", [False, True])
def test_aspatial_or_unknown_crs_context_remains_native_without_invented_alignment(
    tmp_path, spatial
):
    import pandas as pd

    from mining_pipeline.core.spatial.vector_io import write_attribute_table

    source = tmp_path / "diagnostic.gpkg"
    if spatial:
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"unit": ["prior interpretation"]}, geometry=[Point(100, 200)]
        ).to_file(source, layer="units")
    else:
        write_attribute_table(pd.DataFrame({"unit": ["prior interpretation"]}), source, "units")
    output = tmp_path / "delivery"
    output.mkdir()
    layers, overlays, evidence = context_vectors(
        output,
        [{"name": "Prior geological units", "path": source, "layer": "units", "visible": True}],
        epsg=32649,
    )
    native = gpd.read_file(output / "Context_Vectors.gpkg", layer=layers[0].source.split("=")[-1])
    assert native.unit.tolist() == ["prior interpretation"]
    assert not layers[0].visible
    assert overlays[0]["rings"] == []
    assert overlays[0]["exclude_from_bounds"] is True
    assert evidence[0]["source_count"] == 1
    assert evidence[0]["displayed_feature_count"] == 0
    assert evidence[0]["scientific_metadata"]["source_crs"] is None
    if spatial:
        assert layers[0].crs_unknown is True
        assert native.crs is None
        assert native.geometry.iloc[0].equals_exact(Point(100, 200), 0)
    else:
        assert layers[0].geometry == "None"


def test_body_centroid_basis_survives_shared_scene_context():
    from mining_pipeline.core.datasets.scientific_scene import scene_body_context

    context = scene_body_context(
        {
            "centroid_basis": "surface_vertex_mean",
            "orientation_basis": "horizontal_surface_vertex_pca",
        },
        epsg=32649,
    )
    assert context["centroid_basis"] == "surface_vertex_mean"
    assert context["orientation_basis"] == "horizontal_surface_vertex_pca"


def _raster(path, *, crs=32649, count=3, external_mask=False):
    transform = (
        from_origin(500000, 5100000, 50, 50)
        if crs == 32649
        else from_origin(111, 46.06, 0.001, 0.001)
    )
    codes = np.arange(count * 6, dtype="uint16").reshape(count, 2, 3)
    with (
        rasterio.Env(GDAL_TIFF_INTERNAL_MASK=not external_mask),
        rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=3,
            height=2,
            count=count,
            dtype="uint16",
            crs=crs,
            transform=transform,
            nodata=0,
        ) as dataset,
    ):
        dataset.write(codes)
        dataset.write_mask(np.array([[255, 255, 255], [255, 255, 0]], dtype="uint8"))
        dataset.scales = tuple((index + 1) * 0.1 for index in range(count))
        dataset.offsets = tuple(-index for index in range(count))
        for index in range(count):
            dataset.set_band_description(index + 1, f"Original sensor band {index + 1}")
            dataset.set_band_unit(index + 1, "reflectance")
            dataset.update_tags(
                index + 1, wavelength_um=str(0.5 + index * 0.5), radiometry="source calibration"
            )
        dataset.update_tags(vertical_datum="unknown", qualification="diagnostic_only")
    return codes


def _pixels(surface):
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(surface["image"].split(",")[1]))))


@pytest.mark.parametrize("external_mask", [False, True])
def test_context_rgb_preserves_native_bands_calibration_mask_and_declared_composite(
    tmp_path, external_mask
):
    source = tmp_path / "sensor.tif"
    codes = _raster(source, count=4, external_mask=external_mask)
    output = tmp_path / "delivery"
    output.mkdir()
    descriptor = {
        "name": "VNIR/SWIR composite",
        "path": source,
        "kind": "rgb",
        "bands": [4, 2, 1],
        "band_limits": [[0, 10], [0, 10], [0, 10]],
        "group": "Remote sensing | VNIR/SWIR",
        "role": "derived",
        "qualification": {"decision_use": "diagnostic_only"},
    }
    layers, surfaces, evidence = context_rasters(output, [descriptor], epsg=32649)
    target = output / layers[0].source
    with rasterio.open(source) as native, rasterio.open(target) as delivered:
        np.testing.assert_array_equal(delivered.read(), codes)
        np.testing.assert_array_equal(delivered.read_masks(), native.read_masks())
        assert delivered.tags() == native.tags()
        assert (
            delivered.crs,
            delivered.transform,
            delivered.scales,
            delivered.offsets,
            delivered.descriptions,
            delivered.units,
        ) == (
            native.crs,
            native.transform,
            native.scales,
            native.offsets,
            native.descriptions,
            native.units,
        )
    pixels = _pixels(surfaces[0])
    expected = np.array([codes[3, 0, 0] * 0.4 - 3, codes[1, 0, 0] * 0.2 - 1, 0])
    np.testing.assert_array_equal(pixels[0, 0, :3], np.clip(np.rint(expected / 10 * 255), 0, 255))
    assert pixels[0, 0, 3] == 255  # Explicit mask retains a measured zero despite nodata=0.
    assert pixels[1, 2, 3] == 0
    assert surfaces[0]["legend"]["bands"] == [4, 2, 1]
    assert layers[0].group == "Remote sensing | VNIR/SWIR"
    assert layers[0].raster_style.red_band == 4
    identity = evidence[0]["scientific_metadata"]["display_band_identities"][0]
    assert identity["description"] == "Original sensor band 4"
    assert identity["tags"][""]["wavelength_um"] == "2.0"
    assert evidence[0]["qualification"] == descriptor["qualification"]


def test_repeat_native_raster_delivery_reuses_readonly_bytes_and_preserves_source_permissions(
    tmp_path,
):
    import stat

    from mining_pipeline.core.datasets.fingerprints import sha256_file

    source = tmp_path / "immutable.tif"
    _raster(source, count=1, external_mask=True)
    sidecar = source.with_suffix(".tif.msk")
    for path in (source, sidecar):
        path.chmod(stat.S_IREAD)
    original = {path: (sha256_file(path), path.stat().st_mode) for path in (source, sidecar)}
    output = tmp_path / "delivery"
    output.mkdir()
    descriptor = {"name": "Immutable native evidence", "path": source}
    try:
        first = context_rasters(output, [descriptor], epsg=32649)
        target = output / first[0][0].source
        mask = target.with_suffix(".tif.msk")
        # Prior delivery versions inherited source read-only attributes. Replaying
        # those exact verified bytes must not write or change permissions.
        for path in (target, mask):
            path.chmod(stat.S_IREAD)
        delivered = {
            path: (sha256_file(path), path.stat().st_mode, path.stat().st_mtime_ns)
            for path in (target, mask)
        }
        second = context_rasters(output, [descriptor], epsg=32649)
        assert first[2] == second[2]
        assert {
            path: (sha256_file(path), path.stat().st_mode, path.stat().st_mtime_ns)
            for path in (target, mask)
        } == delivered
        assert {
            path: (sha256_file(path), path.stat().st_mode) for path in (source, sidecar)
        } == original
        target.chmod(target.stat().st_mode | stat.S_IWRITE)
        target.write_bytes(b"interrupted prior raster output")
        target.chmod(stat.S_IREAD)
        context_rasters(output, [descriptor], epsg=32649)
        assert sha256_file(target) == original[source][0]
        assert (sha256_file(mask), mask.stat().st_mode, mask.stat().st_mtime_ns) == delivered[mask]
        assert {
            path: (sha256_file(path), path.stat().st_mode) for path in (source, sidecar)
        } == original
    finally:
        for path in (
            source,
            sidecar,
            output / "Context_Raster_01.tif",
            output / "Context_Raster_01.tif.msk",
        ):
            if path.exists():
                path.chmod(path.stat().st_mode | stat.S_IWRITE)


def test_native_geographic_raster_and_projected_preview_have_independent_crs(tmp_path):
    source = tmp_path / "geographic.tif"
    _raster(source, crs=4326, count=1)
    output = tmp_path / "delivery"
    output.mkdir()
    layers, surfaces, evidence = context_rasters(
        output,
        [{"name": "TIR", "path": source, "kind": "gray", "minimum": 0, "maximum": 1}],
        epsg=32649,
    )
    with rasterio.open(output / layers[0].source) as delivered:
        assert delivered.crs.to_epsg() == 4326
        expected = transform_bounds(4326, 32649, *delivered.bounds)
    bounds = surfaces[0]["extent"]
    assert all(abs(value - other) < 200 for value, other in zip(bounds, expected, strict=True))
    assert max(bounds) > 1_000_000
    assert _pixels(surfaces[0]).shape[-1] == 4
    assert evidence[0]["scientific_metadata"]["native_raster_contract"]["crs"].startswith("GEOGCS")


def test_vrt_delivery_materializes_portable_native_data_and_all_source_identities(tmp_path):
    source = tmp_path / "sensor.tif"
    _raster(source)
    vrt = tmp_path / "received.vrt"
    rio_shutil.copy(source, vrt, driver="VRT")
    output = tmp_path / "delivery"
    output.mkdir()
    layers, surfaces, evidence = context_rasters(
        output, [{"name": "VNIR", "path": vrt, "kind": "rgb", "bands": [1, 2, 3]}], epsg=32649
    )
    target = output / layers[0].source
    assert target.suffix == ".tif"
    with rasterio.open(vrt) as native, rasterio.open(target) as delivered:
        np.testing.assert_array_equal(delivered.read(), native.read())
        np.testing.assert_array_equal(delivered.read_masks(), native.read_masks())
        assert len(delivered.files) == 1
        assert (delivered.scales, delivered.offsets, delivered.units) == (
            native.scales,
            native.offsets,
            native.units,
        )
    assert len(evidence[0]["scientific_metadata"]["source_components_sha256"]) >= 2
    assert surfaces[0]["legend"]["kind"] == "rgb"


def test_undeclared_rgb_band_mapping_is_rejected(tmp_path):
    source = tmp_path / "sensor.tif"
    _raster(source)
    output = tmp_path / "delivery"
    output.mkdir()
    with pytest.raises(ValueError, match="explicit RGB"):
        context_rasters(output, [{"name": "SWIR", "path": source, "kind": "rgb"}], epsg=32649)


@pytest.mark.parametrize(
    "geometry",
    [
        Point(500000, 5100000),
        LineString([(500000, 5100000), (500050, 5100050)]),
        box(500000, 5100000, 500050, 5100050),
    ],
)
def test_context_vectors_retain_unlocated_records_attributes_and_provenance(tmp_path, geometry):
    source = tmp_path / "canonical.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "sample_id": ["A", "unlocated"],
            "source_locator": ["original:17", "original:23"],
            "qa_note": ["screening only", "coordinates unavailable"],
            "cu_ppm": [0.0, 7.0],
        },
        geometry=[geometry, None],
        crs=32649,
    ).to_file(source, layer="evidence")
    output = tmp_path / "delivery"
    output.mkdir()
    layers, overlays, evidence = context_vectors(
        output,
        [
            {
                "name": "Geochemistry",
                "path": source,
                "layer": "evidence",
                "group": "Geochemistry",
                "role": "observation",
                "scientific_metadata": {"unit": "ppm", "decision_use": "diagnostic_only"},
            }
        ],
        epsg=32649,
    )
    assert len(layers) == 2
    located = gpd.read_file(output / "Context_Vectors.gpkg", layer=layers[0].source.split("=")[-1])
    assert located.source_locator.tolist() == ["original:17"]
    assert located.cu_ppm.tolist() == [0]
    assert located._source_id.nunique() == 1
    assert evidence[0]["source_count"] == 2 and evidence[0]["unlocated_count"] == 1
    assert overlays[0]["rings"][0]["attributes"]["source_locator"] == "original:17"
    assert overlays[0]["scientific_metadata"]["unit"] == "ppm"
    assert (
        json.loads(Path(evidence[0]["normalized_manifest"]).read_text())["tables"]["records"][
            "rows"
        ]
        == 2
    )


def test_inspector_keeps_original_record_locator_hash_and_qualification(tmp_path):
    node = require_node("inspector keeps original record locator hash and qualification")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/scene_inspection.js"
    checks = r"""
const assert=require('node:assert/strict');
const result=SceneInspection.featureDetails({name:'Geochemistry',role:'observation',scientific_metadata:{decision_use:'diagnostic_only',unit:'ppm'}},{attributes:{cu_ppm:0,source_locator:'sheet:17',source_sha256:'a'.repeat(64),qa_note:'screening only'}},32649);
const section=result.sections.find(item=>item.title==='Source and qualification');
const rows=Object.fromEntries(section.rows);
assert.equal(rows['source locator'],'sheet:17');assert.equal(rows['source sha256'],'a'.repeat(64));assert.equal(rows['qa note'],'screening only');
assert.ok(rows['Source and scientific metadata'].includes('diagnostic_only'));
const body=SceneInspection.bodyDetails({name:'MVI',scientific_metadata:{vertical_datum:'unknown'}},32649);
assert.ok(body.sections.find(item=>item.title==='Source and qualification').rows[0][1].includes('unknown'));
const geometric=SceneInspection.bodyDetails({name:'MVI'},32649,{strike_azimuth_deg:45,dip_deg:20,centroid_basis:'surface_vertex_mean',orientation_basis:'horizontal_surface_vertex_pca'});
assert.ok(geometric.rows.some(([key])=>key==='Geometric long-axis bearing'));
assert.ok(geometric.rows.some(([key,item])=>key==='centroid basis'&&item==='surface_vertex_mean'));
assert.ok(!geometric.rows.some(([key])=>key==='Strike'));
const concept=SceneInspection.drillDetails({id:'SCOUT-1',kind:'proposed',planning_mode:'conceptual_surface',e:500000,n:5100000,z:900,z1:800,depth_m:150,azimuth_deg:90,dip_deg:-60,qualification:{readiness:'HOLD',decision_use:'diagnostic_only'}},32649);
assert.match(concept.subtitle,/HOLD/);
assert.ok(concept.rows.some(([key,item])=>key==='Actual collar RL'&&item.includes('Unavailable')));
assert.ok(!concept.rows.some(([key])=>key==='Target interval'));
assert.ok(concept.sections.find(item=>item.title==='Collar details').rows.some(([key,item])=>key.includes('design scenario')&&item==='900 m'));
"""
    script = tmp_path / "inspection.js"
    script.write_text(source.read_text() + "\n" + checks, encoding="utf8")
    subprocess.run([node, str(script)], check=True, capture_output=True, text=True)


def test_invalid_source_route_is_retained_but_not_rendered_as_spatial_evidence(tmp_path):
    source = tmp_path / "tracks.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source_locator": ["track/6", "track/9"]},
        geometry=[
            LineString([(500000, 5100000), (500000, 5100000)]),
            LineString([(500000, 5100000), (500100, 5100100)]),
        ],
        crs=32649,
    ).to_file(source, layer="track")
    output = tmp_path / "delivery"
    output.mkdir()
    layers, overlays, evidence = context_vectors(
        output, [{"name": "Tracks", "path": source, "layer": "track"}], epsg=32649
    )
    native = gpd.read_file(output / "Context_Vectors.gpkg", layer=layers[0].source.split("=")[-1])
    assert native.source_locator.tolist() == ["track/6", "track/9"]
    assert not native.geometry.iloc[0].is_valid
    assert len(overlays[0]["rings"]) == 1
    assert overlays[0]["rings"][0]["attributes"]["source_locator"] == "track/9"
    assert evidence[0]["source_count"] == 2
    assert evidence[0]["displayed_feature_count"] == 1
    assert evidence[0]["invalid_geometry_count"] == 1
    assert evidence[0]["unlocated_count"] == 0


def test_crs_conflict_native_evidence_is_excluded_from_browser_geometry(tmp_path):
    source = tmp_path / "source.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"qualification": ["diagnostic CRS conflict"]},
        geometry=[box(530000, 5400000, 540000, 5500000)],
        crs=32649,
    ).to_file(source, layer="source")
    output = tmp_path / "delivery"
    output.mkdir()
    layers, overlays, evidence = context_vectors(
        output,
        [
            {
                "name": "Unaligned source",
                "path": source,
                "layer": "source",
                "web_display_eligible": False,
                "exclude_from_bounds": True,
            }
        ],
        epsg=32649,
    )
    native = gpd.read_file(output / "Context_Vectors.gpkg", layer=layers[0].source.split("=")[-1])
    assert len(native) == 1
    assert not overlays[0]["rings"]
    assert overlays[0]["exclude_from_bounds"] is True
    assert evidence[0]["displayed_feature_count"] == 0
    assert evidence[0]["scientific_metadata"]["web_display_eligible"] is False
