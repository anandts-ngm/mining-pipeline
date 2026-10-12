"""Scene representations preserve scientific context independently of display geometry."""

import base64
import hashlib
import json

import numpy as np
import pytest

from mining_pipeline.core.datasets.scene_transport import SceneDocument
from mining_pipeline.core.datasets.scientific_scene import (
    ScientificScene,
    decode_display_surface,
    encode_display_surface,
)
from mining_pipeline.core.magnetics import bodies
from mining_pipeline.products import magnetic_scene
from mining_pipeline.products.scene_native import NativeScene
from tests.helpers.rasters import write_raster as _write_test_raster


def _written_scene(tmp_path, monkeypatch, **fields):
    points = np.array(
        [
            [450000.12, 5100000.24, 100.12],
            [450000.13, 5100000.25, 100.13],
            [450000.14, 5100000.27, 100.14],
        ]
    )
    faces = np.array([[0, 1, 2]])
    monkeypatch.setattr(magnetic_scene, "read_surface", lambda _: (points, faces))
    path = magnetic_scene.write_scene_html(
        tmp_path,
        "Analytical",
        project_name="Analytical",
        run_id="test",
        epsg=32646,
        bodies=[
            {
                "path": tmp_path / "body.ply",
                "quantity": "susceptibility",
                "percentile": 90,
                "level": 0.01,
                **fields,
            }
        ],
        surface_rgb=None,
        surface_extent=None,
        surface_elevation_m=110,
        boundary=None,
        status="DIAGNOSTIC",
    )
    text = path.read_text(encoding="utf8")
    document = SceneDocument(text)
    return json.loads(text[document.start : document.end]), points


def test_scene_preserves_fit_doi_and_explicit_exclusion(tmp_path, monkeypatch):
    qualification = {
        "fit_status": "FIT_TARGET_NOT_REACHED",
        "doi_state": "estimated",
        "decision_use": "diagnostic_only",
        "decision_basis": "Measured fit failed.",
        "planning_excluded": True,
        "exclusion_reason": "fit rejected",
    }
    scene, _ = _written_scene(tmp_path, monkeypatch, **qualification)
    assert {key: scene["bodies"][0].get(key) for key in qualification} == qualification
    assert scene["bodies"][0]["visible_default"] is False


def test_scene_terrain_preserves_original_validity():
    grid = bodies.terrain_grid(
        lambda x, y: np.where(x < 50, 100 + x, np.nan), (0, 0, 100, 100), cells=8
    )
    assert grid is not None
    assert "observed_valid" in grid
    observed = np.array(grid["observed_valid"]).reshape(8, 8)
    fallback = np.array(grid["display_fallback"]).reshape(8, 8)
    assert observed[:, :4].all() and not observed[:, 4:].any()
    assert np.array_equal(fallback, ~observed)
    assert grid["planning_authority"] is False


def test_scene_gpu_encoding_preserves_centimetre_geometry(tmp_path, monkeypatch):
    scene, points = _written_scene(tmp_path, monkeypatch)
    record = scene["bodies"][0]
    encoded = np.frombuffer(base64.b64decode(record["vertices"]), dtype="<f4").reshape(-1, 3)
    reconstructed = encoded + np.asarray(record.get("render_origin_m", [0, 0, 0]))
    assert np.max(np.abs(points - reconstructed)) < 1e-5


def test_scene_keeps_explicit_unknown_quantity_unit(tmp_path, monkeypatch):
    scene, _ = _written_scene(
        tmp_path,
        monkeypatch,
        unit=None,
        scientific_metadata={"unit": None, "uncertainty": {"state": "unknown"}},
    )
    assert scene["bodies"][0]["unit"] is None
    assert scene["nodes"][0]["unit"] is None
    assert scene["nodes"][0]["scientific_metadata"]["uncertainty"] == {"state": "unknown"}


def _native_scene(tmp_path, *, shift=0, qualification=None):
    import pyvista as pv

    origin = np.array([450000.1, 5100000.2, 100.0])
    grid = pv.ImageData(
        dimensions=(3, 3, 3), spacing=(2, 3, 4), origin=origin
    ).cast_to_unstructured_grid()
    grid.cell_data["susceptibility_si"] = np.arange(8, dtype=float) + 100
    grid.cell_data["original_cell_id"] = np.arange(8, dtype=np.int64) + 1000
    grid.cell_data["doi_supported"] = [True, False, True, False, True, False, True, False]
    grid.cell_data["active"] = [True] * 8
    grid.cell_data["uncertainty_si"] = np.arange(8, dtype=float) / 100
    path = tmp_path / "authoritative.vtu"
    grid.save(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    support = qualification or {
        "fit_status": "FIT_TARGET_REACHED",
        "doi_state": "estimated",
        "decision_use": "eligible",
        "decision_basis": "Synthetic test.",
    }
    surface = grid.extract_surface(algorithm="dataset_surface").triangulate()
    points = np.asarray(surface.points, float).copy()
    points[:, 2] += shift
    record = {
        **encode_display_surface(points, np.asarray(surface.faces).reshape(-1, 4)[:, 1:]),
        "qualification": support,
        "quantity": "susceptibility",
        "unit": "SI",
        "quantity_field": "susceptibility_si",
        "authoritative_vtu": {"path": str(path), "sha256": digest},
        "scientific_metadata": {
            "acquisition_ids": ["synthetic-analytical"],
            "uncertainty": {"field": "uncertainty_si", "meaning": "test uncertainty", "unit": "SI"},
            "vertical_datum": None,
        },
        "elevation_shift_m": shift,
        "dataset_manifest": "opaque-canonical-manifest.json",
    }
    payload = {
        "epsg": 32646,
        "origin": (origin + [2, 3, 4 + shift]).tolist(),
        "bodies": [record],
        "geology": [],
    }
    return NativeScene(ScientificScene.from_portable(payload), asset_root=tmp_path), path, origin


def test_native_slice_clip_and_pick_preserve_analytical_cells_and_support(tmp_path):
    adapter, path, origin = _native_scene(tmp_path, shift=-26)
    before = path.read_bytes()
    plane = adapter.slice("bodies:0", normal=(1, 0, 0), origin=origin + [1, 0, -26])
    np.testing.assert_allclose(plane.points[:, 0], origin[0] + 1, rtol=0, atol=1e-8)
    assert set(plane.cell_data["susceptibility_si"]) == {100, 102, 104, 106}
    assert set(plane.cell_data["original_cell_id"]) == {1000, 1002, 1004, 1006}
    assert np.asarray(plane.cell_data["doi_supported"]).all()
    clipped = adapter.clip("bodies:0", normal=(1, 0, 0), origin=origin + [2.5, 0, -26])
    assert set(clipped.cell_data["susceptibility_si"]) == {101, 103, 105, 107}
    assert not np.asarray(clipped.cell_data["doi_supported"]).any()
    selected = adapter.pick("bodies:0", origin + [3, 4.5, 6 - 26])
    assert selected is not None
    assert selected["original_cell_id"] == 1007
    assert selected["cell_data"]["susceptibility_si"] == 107
    assert selected["cell_data"]["uncertainty_si"] == 0.07
    assert selected["cell_data"]["doi_supported"] is False
    assert selected["quantity"] == "susceptibility" and selected["unit"] == "SI"
    assert selected["scientific_metadata"]["acquisition_ids"] == ["synthetic-analytical"]
    np.testing.assert_allclose(selected["source_world_xyz_m"], origin + [3, 4.5, 6])
    assert adapter.pick("bodies:0", origin + [100, 100, 100]) is None
    assert path.read_bytes() == before


def test_native_asset_identity_failure_abstains(tmp_path):
    adapter, path, _ = _native_scene(tmp_path)
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="hash differs"):
        adapter.volume("bodies:0")


def test_native_pick_rejects_asset_changed_between_hash_verification_and_read(
    tmp_path, monkeypatch
):
    import pyvista as pv

    adapter, path, origin = _native_scene(tmp_path)
    reader = pv.read
    replacement = reader(path)
    replacement.cell_data["susceptibility_si"] += 1000

    def replace_after_verification(filename, *args, **kwargs):
        replacement.save(path)
        return reader(filename, *args, **kwargs)

    monkeypatch.setattr(pv, "read", replace_after_verification)
    with pytest.raises(ValueError, match="changed|hash differs"):
        adapter.pick("bodies:0", origin + [3, 4.5, 6])


def test_native_unbound_pick_cannot_pair_first_hash_with_a_second_asset_read(tmp_path, monkeypatch):
    import pyvista as pv

    adapter, path, origin = _native_scene(tmp_path)
    adapter.scene.payload["bodies"][0]["authoritative_vtu"] = str(path)
    adapter = NativeScene(ScientificScene.from_portable(adapter.scene.payload))
    replacement = pv.read(path)
    replacement.cell_data["susceptibility_si"] += 1000
    reference = adapter._reference
    calls = 0

    def replace_after_first_reference(node):
        nonlocal calls
        result = reference(node)
        calls += 1
        if calls == 1:
            replacement.save(path)
        return result

    monkeypatch.setattr(adapter, "_reference", replace_after_first_reference)
    with pytest.raises(ValueError, match="changed|hash differs"):
        adapter.pick("bodies:0", origin + [3, 4.5, 6])


@pytest.mark.parametrize("volume_rendering", [False, True])
def test_native_render_small_volume_and_masked_terrain(tmp_path, volume_rendering):
    from PIL import Image

    adapter, _, _ = _native_scene(tmp_path)
    source = adapter.scene.payload
    source["terrain"] = bodies.terrain_grid(
        lambda x, y: np.where(x < 450002.1, 109 + (x - 450000.1), np.nan),
        (450000.1, 5100000.2, 450004.1, 5100006.2),
        cells=8,
    )
    terrain = adapter.terrain_surface()
    assert terrain.n_cells and not terrain.cell_data
    assert np.asarray(terrain.cell_centers().points)[:, 0].max() <= 0
    image = adapter.screenshot(tmp_path / "native.png", window_size=(320, 240))
    pixels = np.asarray(Image.open(image).convert("RGB"))
    assert pixels.shape == (240, 320, 3)
    assert np.max(np.std(pixels.reshape(-1, 3), axis=0)) > 10
    calls = []
    plotter = adapter.plotter(
        off_screen=True,
        window_size=(320, 240),
        on_pick=calls.append,
        volume_rendering=volume_rendering,
    )
    plotter.show(screenshot=str(tmp_path / "volume.png"), auto_close=False)
    assert np.asarray(Image.open(tmp_path / "volume.png")).std() > 10
    for name in ("bodies:0", "bodies:0:slice", "bodies:0:clip"):
        assert plotter.actors[name].mapper.scalar_range == (100, 107)
    plotter.close()


def test_legacy_absolute_geometry_read_does_not_invent_qualification(tmp_path):
    from mining_pipeline.core.spatial.model_surfaces import encode_surface

    points = np.array([[0, 0, 1], [1, 0, 1], [0, 1, 1]], float)
    encoded = encode_surface(points, np.array([[0, 1, 2]]))
    decoded, _ = decode_display_surface(encoded)
    np.testing.assert_allclose(decoded, points)
    scene = ScientificScene.from_portable({"epsg": 32646, "origin": [0, 0, 0], "bodies": [encoded]})
    body = scene.payload["bodies"][0]
    assert body["qualification"]["decision_use"] == "diagnostic_only"
    assert body["planning_excluded"] is True and body["visible_default"] is False
    path = scene.write_manifest(tmp_path / "scene.json")
    assert ScientificScene.read(path).payload == scene.payload


def test_scene_rejects_declared_crs_and_qualification_disagreement():
    payload = {"epsg": 32646, "origin": [0, 0, 0], "bodies": [{"crs_epsg": 32648}]}
    with pytest.raises(ValueError, match="coordinate systems differ"):
        ScientificScene.from_portable(payload)
    payload["bodies"] = [
        {
            "fit_status": "FIT_TARGET_NOT_REACHED",
            "qualification": {"fit_status": "FIT_TARGET_REACHED"},
        }
    ]
    with pytest.raises(ValueError, match="qualification disagree"):
        ScientificScene.from_portable(payload)
    payload["bodies"] = [
        {
            "scientific_metadata": {
                "processing_crs": "unknown",
                "source_crs": "unknown",
                "vertical_datum": "unknown",
            }
        }
    ]
    scene = ScientificScene.from_portable(payload)
    assert scene.payload["nodes"][0]["processing_crs_state"] == "unrecorded"
    assert scene.payload["nodes"][0]["scientific_metadata"]["vertical_datum"] == "unknown"
    assert scene.payload["nodes"][0]["planning_excluded"] is True


def test_display_terrain_retains_interpolation_and_outside_coverage(tmp_path):
    from rasterio.transform import from_origin

    from mining_pipeline.products.target_scene import terrain_sampler

    path = tmp_path / "terrain.tif"
    values = np.full((10, 10), 150, dtype="float32")
    values[4:6, 4:6] = -9999
    _write_test_raster(
        path,
        width=10,
        height=10,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=from_origin(0, 100, 10, 10),
        nodata=-9999,
        values=values,
        indexes=1,
    )
    sample, _ = terrain_sampler(
        [("test", path)], (0, 0, 100, 100), target_epsg=32646, max_side=10, fill_distance_m=30
    )
    metadata = sample.sample_metadata(np.array([5, 50, 110]), np.array([95, 50, 50]))
    assert metadata["observed_valid"].tolist() == [True, False, False]
    assert metadata["derived_interpolated"].tolist() == [False, True, False]
    assert metadata["source_index"].tolist() == [0, 0, -1]
    assert metadata["elevation"][:2].tolist() == [150, 150]
    assert np.isnan(metadata["elevation"][2])
    registered = bodies.terrain_sampler(path, epsg=32646, fallback_elevation=200)
    assert registered(np.array([50, 110]), np.array([50, 50])).tolist() == [200, 200]
    grid = bodies.terrain_grid(registered, (0, 0, 100, 100), cells=11)
    assert grid is not None
    assert grid["observed_valid"][5 * 11 + 5] is False
    assert grid["display_fallback"][5 * 11 + 5] is True
    assert grid["source_index"][5 * 11 + 5] == -1


@pytest.mark.parametrize(
    "fit,doi,use",
    [
        ("FIT_TARGET_REACHED", "estimated", "eligible"),
        ("FIT_TARGET_NOT_REACHED", "estimated", "diagnostic_only"),
        ("FIT_TARGET_REACHED", "failed", "diagnostic_only"),
    ],
)
def test_persisted_body_scene_and_native_keep_exact_model_qualification(tmp_path, fit, doi, use):
    import pyvista as pv

    scope = tmp_path / "block_test"
    scope.mkdir()
    mesh = pv.Sphere(center=(450000, 5100000, 100), radius=50)
    mesh.save(scope / "body.ply")
    qualification = {
        "fit_status": fit,
        "doi_state": doi,
        "decision_use": use,
        "decision_basis": "Independent synthetic qualification.",
    }
    manifest = {
        "scope": "block_test",
        "crs_epsg": 32646,
        "bodies": [
            {
                "ply": "body.ply",
                "quantity": "susceptibility",
                "percentile": 90,
                "level": 0.01,
                **qualification,
            }
        ],
    }
    (scope / "block_test_Inversion_Bodies_v01.json").write_text(json.dumps(manifest))
    records = bodies.load_bodies(tmp_path)
    page = magnetic_scene.write_scene_html(
        tmp_path,
        "Persisted",
        project_name="Test",
        run_id="test",
        epsg=32646,
        bodies=records,
        surface_rgb=None,
        surface_extent=None,
        surface_elevation_m=160,
        boundary=None,
        status="TEST",
    )
    scene = ScientificScene.read(page)
    assert scene.payload["bodies"][0]["qualification"] == qualification
    assert scene.payload["nodes"][0]["qualification"] == qualification
    assert scene.payload["bodies"][0]["planning_excluded"] is (use != "eligible")
    assert (
        NativeScene(scene).nodes[scene.payload["nodes"][0]["id"]]["qualification"] == qualification
    )


def test_processed_reference_retains_source_coordinates_and_cell_mapping(tmp_path):
    adapter, path, origin = _native_scene(tmp_path)
    import pyvista as pv

    grid = pv.read(path)
    grid.cell_data["source_cell_ordinal"] = np.arange(8) + 40
    grid.cell_data["planning_supported"] = np.array([False] * 7 + [True])
    grid.save(path)
    body = adapter.scene.payload["bodies"][0]
    body["authoritative_vtu"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    body["authoritative_vtu"]["coordinate_state"] = "processed"
    body["source_elevation_shift_m"] = -26
    body["scientific_metadata"]["processing_crs"] = 32646
    body["scientific_metadata"]["source_crs"] = None
    body["scientific_metadata"]["elevation_shift_m"] = -26
    adapter = NativeScene(ScientificScene.from_portable(adapter.scene.payload))
    picked = adapter.pick("bodies:0", origin + [3, 4.5, 6])
    assert picked is not None
    assert picked["source_cell_ordinal"] == 47
    assert picked["cell_data"]["planning_supported"] is True
    np.testing.assert_allclose(picked["source_world_xyz_m"], origin + [3, 4.5, 32])
    assert adapter.nodes["bodies:0"]["source_crs_state"] == "unrecorded"
    body["scientific_metadata"]["processing_crs"] = 32648
    with pytest.raises(ValueError, match="coordinate systems differ"):
        ScientificScene.from_portable(adapter.scene.payload | {"bodies": [body]})


def test_display_terrain_preserves_dataset_mask_without_nodata_sentinel(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.target_scene import terrain_sampler

    path = tmp_path / "masked.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10,
        height=10,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=from_origin(0, 100, 10, 10),
    ) as dst:
        dst.write(np.full((10, 10), 150, dtype="float32"), 1)
        mask = np.full((10, 10), 255, dtype="uint8")
        mask[4:6, 4:6] = 0
        dst.write_mask(mask)
    sample, _ = terrain_sampler(
        [("masked", path)], (0, 0, 100, 100), target_epsg=32646, max_side=10, fill_distance_m=0
    )
    metadata = sample.sample_metadata(np.array([5, 50]), np.array([95, 50]))
    assert metadata["observed_valid"].tolist() == [True, False]
    assert np.isnan(metadata["elevation"][1])


def test_scene_validates_inline_canonical_contract_and_retains_fingerprint(tmp_path):
    from mining_pipeline.core.datasets.scientific_contract import (
        HashedAsset,
        QualityDeclaration,
        QuantityDeclaration,
        ScientificDatasetContract,
        ScientificProvenance,
        SpatialDeclaration,
    )

    contract = ScientificDatasetContract(
        family="synthetic_model",
        representation="mesh",
        evidence_kind="model_prediction",
        quantities=(
            QuantityDeclaration(name="susceptibility", field="susceptibility_si", unit="SI"),
        ),
        spatial=SpatialDeclaration(
            processing_crs="EPSG:32646", horizontal_unit="m", vertical_unit="m", support_kind="cell"
        ),
        quality=QualityDeclaration(
            support_fields=("doi_supported",),
            support_status="recorded",
            decision_qualification="eligible",
        ),
        acquisition_ids=("synthetic-analytical",),
        provenance=ScientificProvenance(
            source_id="1" * 64,
            source_components=(HashedAsset(name="input", sha256="2" * 64),),
            payloads=(HashedAsset(name="volume", sha256="3" * 64),),
        ),
    )
    adapter, _, _ = _native_scene(tmp_path)
    body = adapter.scene.payload["bodies"][0]
    body["dataset_manifest"] = contract.model_dump(mode="json")
    scene = ScientificScene.from_portable(adapter.scene.payload)
    node = scene.payload["nodes"][0]
    expected = hashlib.sha256(
        json.dumps(
            contract.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    assert node["dataset_manifest_fingerprint"] == expected
    assert node["dataset_manifest"]["acquisition_ids"] == ["synthetic-analytical"]
    assert node["dataset_manifest"]["quality"]["support_fields"] == ["doi_supported"]
    changed = contract.model_dump(mode="json")
    changed["spatial"]["processing_crs"] = "EPSG:32648"
    body["dataset_manifest"] = changed
    with pytest.raises(ValueError, match="canonical dataset and scene coordinate systems differ"):
        ScientificScene.from_portable(adapter.scene.payload)
    body["dataset_manifest"] = {"format_version": "1.0.0", "family": "invalid"}
    with pytest.raises(ValueError):
        ScientificScene.from_portable(adapter.scene.payload)
    body["dataset_manifest"] = {"path": "canonical.json", "sha256": "4" * 64}
    assert (
        ScientificScene.from_portable(adapter.scene.payload).payload["nodes"][0]["dataset_manifest"]
        == body["dataset_manifest"]
    )


def test_republished_scene_rebases_qualified_volume_and_retains_source_identity(tmp_path):
    from mining_pipeline.products.scene_browser import render_scene_html
    from mining_pipeline.products.scene_update import rebase_scene_links

    source = tmp_path / "science source"
    source.mkdir()
    adapter, path, origin = _native_scene(source)
    body = adapter.scene.payload["bodies"][0]
    body["authoritative_vtu"]["path"] = path.name
    body["dataset_manifest"] = {"path": "canonical.json", "sha256": "4" * 64}
    body["scientific_metadata"]["source_path"] = "original_custody.vtu"
    original = ScientificScene.from_portable(adapter.scene.payload).payload
    destination = tmp_path / "publication"
    destination.mkdir()
    rebased = rebase_scene_links(original, source, destination)
    assert (
        rebased["bodies"][0]["authoritative_vtu"]["path"] == "../science%20source/authoritative.vtu"
    )
    assert rebased["nodes"][0]["authoritative_vtu"] == rebased["bodies"][0]["authoritative_vtu"]
    assert rebased["bodies"][0]["scientific_metadata"]["source_path"] == "original_custody.vtu"
    assert rebased["bodies"][0]["dataset_manifest"]["path"] == "../science%20source/canonical.json"
    assert original["bodies"][0]["authoritative_vtu"]["path"] == path.name
    page = destination / "scene.html"
    page.write_text(render_scene_html(rebased), encoding="utf8")
    selected = NativeScene.read(page).pick("bodies:0", origin + [3, 4.5, 6])
    assert selected is not None
    assert selected["original_cell_id"] == 1007
    assert selected["cell_data"]["susceptibility_si"] == 107
    assert selected["authoritative_vtu_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("canonical_use", ["diagnostic_only", "unsupported", "unrecorded"])
def test_scene_canonical_exclusion_overrides_body_eligibility_without_losing_source_reason(
    canonical_use,
):
    from mining_pipeline.core.datasets.scientific_contract import (
        HashedAsset,
        QualityDeclaration,
        QuantityDeclaration,
        ScientificDatasetContract,
        ScientificProvenance,
        SpatialDeclaration,
    )

    contract = ScientificDatasetContract(
        family="synthetic_model",
        representation="mesh",
        evidence_kind="model_prediction",
        quantities=(QuantityDeclaration(name="susceptibility", unit="SI"),),
        spatial=SpatialDeclaration(processing_crs="EPSG:32646"),
        quality=QualityDeclaration(
            decision_qualification=canonical_use,
            limitations=("Synthetic recovery unresolved.",),
        ),
        provenance=ScientificProvenance(
            source_id="1" * 64,
            source_components=(HashedAsset(name="input", sha256="2" * 64),),
            payloads=(HashedAsset(name="volume", sha256="3" * 64),),
        ),
    )
    original = {
        "fit_status": "FIT_TARGET_REACHED",
        "doi_state": "estimated",
        "decision_use": "eligible",
        "decision_basis": "Original model fit qualified.",
    }
    source_manifest = contract.model_dump(mode="json")
    scene = ScientificScene.from_portable(
        {
            "epsg": 32646,
            "origin": [0, 0, 0],
            "bodies": [
                {
                    **original,
                    "qualification": original,
                    "exclusion_reason": "Source review required.",
                    "dataset_manifest": source_manifest,
                }
            ],
        }
    )
    body = scene.payload["bodies"][0]
    assert body["planning_excluded"] is True
    assert body["visible_default"] is False
    assert body["decision_use"] == body["qualification"]["decision_use"] == "diagnostic_only"
    assert body["model_qualification"] == original
    assert "Original model fit qualified." in body["decision_basis"]
    assert canonical_use in body["exclusion_reason"]
    assert "Source review required." in body["exclusion_reason"]
    assert "Synthetic recovery unresolved." in body["exclusion_reason"]
    assert body["dataset_manifest"] == source_manifest
    assert body["dataset_manifest_fingerprint"] == contract.fingerprint()
    assert scene.payload["nodes"][0]["model_qualification"] == original
    assert ScientificScene.from_portable(scene.payload).payload == scene.payload


@pytest.mark.parametrize("declared", [False, True])
def test_display_terrain_source_unit_datum_and_calibration_are_not_invented(tmp_path, declared):
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.target_scene import terrain_sampler

    path = tmp_path / "metadata.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=from_origin(0, 40, 10, 10),
    ) as dst:
        dst.write(np.full((4, 4), 150, dtype="float32"), 1)
        if declared:
            dst.set_band_unit(1, "m")
            dst.scales = (0.5,)
            dst.offsets = (100.0,)
            dst.update_tags(vertical_datum="local surveyed datum")
    sampler, _ = terrain_sampler(
        [("metadata", path)], (0, 0, 40, 40), target_epsg=32646, max_side=4, fill_distance_m=0
    )
    metadata = sampler.source_metadata[0]
    assert metadata["unit"] == ("m" if declared else None)
    assert metadata["vertical_datum"] == ("local surveyed datum" if declared else None)
    assert metadata["source_scale"] == (0.5 if declared else 1)
    assert metadata["source_offset"] == (100 if declared else 0)
    if not declared:
        assert (
            metadata["display_unit_assumption"]
            == "Undeclared elevation unit treated as metres for legacy display only; no physical unit declaration."
        )


def test_display_terrain_applies_calibration_and_explicit_mask_over_nodata_zero(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.target_scene import terrain_sampler

    path = tmp_path / "physical.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=from_origin(0, 40, 10, 10),
        nodata=0,
    ) as dst:
        values = np.full((4, 4), 150, dtype="float32")
        values[0, 0] = 0
        dst.write(values, 1)
        mask = np.full((4, 4), 255, dtype="uint8")
        mask[3, 3] = 0
        dst.write_mask(mask)
        dst.scales = (0.5,)
        dst.offsets = (100.0,)
        dst.set_band_unit(1, "m")
    sample, _ = terrain_sampler(
        [("physical", path)], (0, 0, 40, 40), target_epsg=32646, max_side=4, fill_distance_m=0
    )
    result = sample.sample_metadata(np.array([5.0, 15.0, 35.0]), np.array([35.0, 35.0, 5.0]))
    assert result["observed_valid"].tolist() == [True, True, False]
    np.testing.assert_allclose(result["elevation"][:2], [100.0, 175.0])
    assert np.isnan(result["elevation"][2])


def test_display_terrain_retains_tag_declared_feet_and_converts_calibrated_height(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.target_scene import terrain_sampler

    path = tmp_path / "tagged.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=from_origin(0, 40, 10, 10),
    ) as dst:
        dst.write(np.full((4, 4), 150, dtype="float32"), 1)
        dst.scales = (0.5,)
        dst.offsets = (100.0,)
        dst.update_tags(1, elevation_unit="ft", vertical_datum="surveyed test datum")
    sampler, _ = terrain_sampler(
        [("tagged", path)], (0, 0, 40, 40), target_epsg=32646, max_side=4, fill_distance_m=0
    )
    metadata = sampler.source_metadata[0]
    assert metadata["unit"] == "ft"
    assert metadata["vertical_datum"] == "surveyed test datum"
    assert metadata["display_unit_assumption"] is None
    assert metadata["display_elevation_unit"] == "m"
    np.testing.assert_allclose(sampler([5], [35]), [53.34], atol=1e-5)
    contract = json.loads(metadata["source_contract"])
    assert contract["scales"] == [0.5]
    assert contract["offsets"] == [100.0]
    assert contract["metadata"]["1"][""]["elevation_unit"] == "ft"


def _native_canonical_manifest(path, source_unit):
    from mining_pipeline.core.datasets.scientific_contract import (
        HashedAsset,
        QualityDeclaration,
        QuantityDeclaration,
        ScientificDatasetContract,
        ScientificProvenance,
        SpatialDeclaration,
    )

    return ScientificDatasetContract(
        family="synthetic_model",
        representation="mesh",
        evidence_kind="model_prediction",
        quantities=(
            QuantityDeclaration(
                name="susceptibility",
                field="susceptibility_si",
                unit="SI",
                source_unit=source_unit,
                calibration_scale=0.5,
                calibration_offset=100.0,
            ),
        ),
        spatial=SpatialDeclaration(processing_crs="EPSG:32646"),
        quality=QualityDeclaration(decision_qualification="eligible"),
        provenance=ScientificProvenance(
            source_id="1" * 64,
            source_components=(HashedAsset(name="input", sha256="2" * 64),),
            payloads=(
                HashedAsset(name="volume", sha256=hashlib.sha256(path.read_bytes()).hexdigest()),
            ),
        ),
    ).model_dump(mode="json")


@pytest.mark.parametrize("source_unit", ["raw_code", None])
def test_native_pending_calibration_is_diagnostic_and_labels_unaltered_source_values(
    tmp_path, source_unit
):
    adapter, path, origin = _native_scene(tmp_path)
    body = adapter.scene.payload["bodies"][0]
    manifest = _native_canonical_manifest(path, source_unit)
    body["dataset_manifest"] = manifest
    adapter = NativeScene(ScientificScene.from_portable(adapter.scene.payload))
    node = adapter.nodes["bodies:0"]
    assert node["planning_excluded"] is True
    assert node["decision_use"] == "diagnostic_only"
    assert node["calibration_state"] == "pending"
    assert node["quantity_calibration"] == manifest["quantities"][0]
    selected = adapter.pick("bodies:0", origin + [3, 4.5, 6])
    assert selected is not None
    assert selected["cell_data"]["susceptibility_si"] == 107
    assert selected["quantity_calibration"]["unit"] == "SI"
    assert selected["quantity_calibration"]["calibration_offset"] == 100
    assert selected["model_qualification"]["decision_use"] == "eligible"
    assert ScientificScene.from_portable(adapter.scene.payload).payload == adapter.scene.payload
    plotter = adapter.plotter(off_screen=True, diagnostic=True)
    try:
        title = next(iter(plotter.scalar_bars.keys()))
        assert (source_unit or "unit unknown") in title
        assert "calibration pending" in title
        assert plotter.actors["bodies:0"].mapper.scalar_range == (100, 107)
    finally:
        plotter.close()


def test_native_pick_preserves_top_level_source_context_and_scene_origin_identity(tmp_path):
    adapter, _, origin = _native_scene(tmp_path)
    fields = {
        "source_ids": ["synthetic-source"],
        "acquisition_ids": ["synthetic-acquisition"],
        "uncertainty": {"field": "uncertainty_si", "basis": "analytic fixture"},
        "native_support": {"field": "doi_supported"},
        "source_node_id": "original-model-node",
        "source_scene_sha256": "a" * 64,
    }
    adapter.scene.payload["bodies"][0].update(fields)
    adapter = NativeScene(ScientificScene.from_portable(adapter.scene.payload))
    selected = adapter.pick("bodies:0", origin + [3, 4.5, 6])
    assert selected is not None and selected["identity_bound"] is True
    for key, value in fields.items():
        assert adapter.nodes["bodies:0"][key] == value
        assert selected[key] == value


@pytest.mark.parametrize("suffix", ["", ":slice", ":clip"])
@pytest.mark.parametrize("volume_rendering", [False, True])
def test_native_interactive_pick_uses_selected_actor_when_model_cells_overlap(
    tmp_path, monkeypatch, suffix, volume_rendering
):
    import copy

    import pyvista as pv

    adapter, _, origin = _native_scene(tmp_path)
    second = copy.deepcopy(adapter.scene.payload["bodies"][0])
    second["node_id"] = "bodies:1"
    second["acquisition_ids"] = ["selected-second-source"]
    grid = adapter.volume("bodies:0")
    grid.cell_data["susceptibility_si"] += 100
    path = tmp_path / "second.vtu"
    grid.save(path)
    second["authoritative_vtu"] = {
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    adapter.scene.payload["bodies"].append(second)
    adapter = NativeScene(ScientificScene.from_portable(adapter.scene.payload))
    registered = {}

    def register(_plotter, **kwargs):
        registered.update(kwargs)

    monkeypatch.setattr(pv.Plotter, "enable_surface_point_picking", register)
    results = []
    plotter = adapter.plotter(
        off_screen=True, on_pick=results.append, volume_rendering=volume_rendering
    )
    try:

        class Picker:
            def GetViewProp(self):
                return plotter.actors[f"bodies:1{suffix}"]

            def GetActor(self):
                return None if volume_rendering and suffix == "" else self.GetViewProp()

        point = origin + [3, 4.5, 6]
        callback = registered["callback"]
        if registered.get("use_picker"):
            callback(point - adapter.origin, Picker())
        else:
            callback(point - adapter.origin)
        assert len(results) == 1
        assert results[0]["node_id"] == "bodies:1"
        assert results[0]["cell_data"]["susceptibility_si"] == 207
        assert results[0]["acquisition_ids"] == ["selected-second-source"]
        assert results[0]["identity_bound"] is True
    finally:
        plotter.close()


@pytest.mark.parametrize(
    "declaration,message",
    [
        ({"unit": "mV/V"}, "canonical quantity unit"),
        ({"quantity_field": "chargeability_mv_v"}, "canonical quantity field"),
    ],
)
def test_scene_rejects_explicit_quantity_declarations_conflicting_with_canonical_asset(
    tmp_path, declaration, message
):
    adapter, path, _ = _native_scene(tmp_path)
    body = adapter.scene.payload["bodies"][0]
    manifest = _native_canonical_manifest(path, "SI")
    manifest["quantities"][0].update(
        calibration_scale=1.0, calibration_offset=0.0, calibration_applied=True
    )
    body.update(dataset_manifest=manifest, **declaration)
    with pytest.raises(ValueError, match=message):
        ScientificScene.from_portable(adapter.scene.payload)


@pytest.mark.parametrize("unit", [None, "unknown", "SI"])
def test_scene_canonical_quantity_binding_preserves_unknown_units_and_display_aliases(
    tmp_path, unit
):
    adapter, path, _ = _native_scene(tmp_path)
    body = adapter.scene.payload["bodies"][0]
    manifest = _native_canonical_manifest(path, "SI")
    manifest["quantities"][0].update(
        calibration_scale=1.0, calibration_offset=0.0, calibration_applied=True
    )
    body.update(dataset_manifest=manifest, quantity="Scalar susceptibility", unit=unit)
    scene = ScientificScene.from_portable(adapter.scene.payload)
    record = scene.payload["bodies"][0]
    assert record["unit"] == unit
    assert record["quantity"] == "Scalar susceptibility"
    assert record["quantity_calibration"]["field"] == "susceptibility_si"
    assert record["quantity_calibration"]["unit"] == "SI"


def test_scene_pending_quantity_can_declare_its_explicit_source_unit(tmp_path):
    adapter, path, origin = _native_scene(tmp_path)
    body = adapter.scene.payload["bodies"][0]
    body.update(dataset_manifest=_native_canonical_manifest(path, "raw_code"), unit="raw_code")
    adapter = NativeScene(ScientificScene.from_portable(adapter.scene.payload))
    selected = adapter.pick("bodies:0", origin + [3, 4.5, 6])
    assert selected is not None
    assert selected["unit"] == "raw_code"
    assert selected["quantity_calibration"]["unit"] == "SI"
    assert selected["cell_data"]["susceptibility_si"] == 107
    assert selected["planning_excluded"] is True
    assert selected["calibration_state"] == "pending"
