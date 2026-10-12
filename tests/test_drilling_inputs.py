import hashlib
import json
from pathlib import Path
from urllib.parse import quote

import pytest

from mining_pipeline.core.drilling.inputs import (
    SNAPSHOT_VERSION,
    planner_identity,
    source_records,
    validate_cached_inputs,
)


@pytest.mark.parametrize(
    "changed", ["dem.tif", "licence.shp", "licence.prj", "rig.json", "lines.gpkg", "footprint.gpkg"]
)
def test_changed_control_inputs_invalidate_reuse_before_loading_models(tmp_path, changed):
    from mining_pipeline.engine.workflows.drill_programme import execute

    for name in (
        "dem.tif",
        "licence.shp",
        "licence.shx",
        "licence.dbf",
        "licence.prj",
        "rig.json",
        "lines.gpkg",
        "footprint.gpkg",
    ):
        (tmp_path / name).write_text("original", encoding="utf8")
    spec = {
        "epsg": 32649,
        "terrain": "dem.tif",
        "boundary": "licence.shp",
        "equipment": "rig.json",
        "ip_lines": {"path": "lines.gpkg"},
        "magnetic_footprints": {"path": "footprint.gpkg"},
    }
    records = source_records(spec, resolve=lambda p: tmp_path / p)
    metadata = {"input_spec": spec, "sources": records, "input_snapshot_version": SNAPSHOT_VERSION}
    (tmp_path / "Drill_Programme.json").write_text(json.dumps(metadata), encoding="utf8")
    (tmp_path / "spec.json").write_text(json.dumps(spec), encoding="utf8")
    (tmp_path / changed).write_text("changed", encoding="utf8")
    with pytest.raises(ValueError, match="planning input changed"):
        execute(tmp_path / "spec.json", tmp_path, reuse_search=True)


def test_new_sidecar_and_legacy_incomplete_snapshot_are_rejected(tmp_path):
    (tmp_path / "licence.shp").write_text("geometry", encoding="utf8")
    spec = {"boundary": "licence.shp"}
    records = source_records(spec, resolve=lambda p: tmp_path / p)
    metadata = {
        "input_spec": spec,
        "sources": records,
        "input_snapshot_version": SNAPSHOT_VERSION,
        "computation_identity": planner_identity(),
    }
    validate_cached_inputs(metadata, spec, records)
    (tmp_path / "licence.prj").write_text("projection", encoding="utf8")
    with pytest.raises(ValueError, match="planning input changed"):
        validate_cached_inputs(metadata, spec, source_records(spec, resolve=lambda p: tmp_path / p))
    metadata.pop("input_snapshot_version")
    with pytest.raises(ValueError, match="complete input snapshot"):
        validate_cached_inputs(metadata, spec, records)


def test_changed_planner_or_runtime_invalidates_identical_inputs(monkeypatch):
    from mining_pipeline.core.drilling import inputs

    identity = planner_identity()
    metadata = {
        "input_snapshot_version": SNAPSHOT_VERSION,
        "input_spec": {},
        "sources": [],
        "computation_identity": identity,
    }
    validate_cached_inputs(metadata, {}, [])
    monkeypatch.setattr(inputs, "planner_identity", lambda: {**identity, "code_sha256": "changed"})
    with pytest.raises(ValueError, match="computation changed"):
        validate_cached_inputs(metadata, {}, [])


@pytest.mark.parametrize("role", ["dataset_manifest", "scientific_manifest"])
@pytest.mark.parametrize(
    "scope", ["top", "volumes", "geochemistry", "surface_context", "context_vectors"]
)
def test_scientific_contract_files_are_bound_and_invalidate_cached_search(tmp_path, role, scope):
    contract = tmp_path / "scientific.json"
    contract.write_text('{"version": 1}', encoding="utf8")
    declaration = {role: "scientific.json"}
    if scope != "top":
        (tmp_path / "observations.csv").write_text("measurement\n42\n", encoding="utf8")
        declaration["path"] = "observations.csv"
    spec = declaration if scope == "top" else {scope: [declaration]}
    before = source_records(spec, resolve=lambda value: tmp_path / value)
    assert str(contract.resolve()) in {r["path"] for r in before}
    metadata = {
        "input_snapshot_version": SNAPSHOT_VERSION,
        "input_spec": spec,
        "sources": before,
        "computation_identity": planner_identity(),
    }
    contract.write_text('{"version": 2}', encoding="utf8")
    with pytest.raises(ValueError, match="planning input changed"):
        validate_cached_inputs(
            metadata, spec, source_records(spec, resolve=lambda value: tmp_path / value)
        )


def test_inline_scientific_contracts_are_bound_by_specification_without_fake_paths(tmp_path):
    observed = tmp_path / "observations.csv"
    observed.write_text("measurement\n42\n", encoding="utf8")
    spec = {
        "volumes": [
            {
                "path": "observations.csv",
                "dataset_manifest": {
                    "family": "magnetic",
                    "provenance": {"payloads": [{"path": "payload.vtu"}]},
                },
            }
        ]
    }
    assert {
        row["path"] for row in source_records(spec, resolve=lambda value: tmp_path / value)
    } == {str(observed.resolve())}


@pytest.mark.parametrize("changed", ["context.geojson", "context.metadata.json"])
def test_context_vector_data_and_metadata_changes_invalidate_cached_search(tmp_path, changed):
    (tmp_path / "context.geojson").write_text(
        '{"type":"FeatureCollection","features":[]}', encoding="utf8"
    )
    (tmp_path / "context.metadata.json").write_text('{"version": 1}', encoding="utf8")
    spec = {
        "context_vectors": [
            {
                "path": "context.geojson",
                "metadata_path": {"path": "context.metadata.json"},
            }
        ]
    }
    before = source_records(spec, resolve=lambda value: tmp_path / value)
    assert {row["path"] for row in before} == {
        str((tmp_path / name).resolve()) for name in ("context.geojson", "context.metadata.json")
    }
    metadata = {
        "input_snapshot_version": SNAPSHOT_VERSION,
        "input_spec": spec,
        "sources": before,
        "computation_identity": planner_identity(),
    }
    validate_cached_inputs(metadata, spec, before)
    (tmp_path / changed).write_text('{"version": 2}', encoding="utf8")
    with pytest.raises(ValueError, match="planning input changed"):
        validate_cached_inputs(
            metadata, spec, source_records(spec, resolve=lambda value: tmp_path / value)
        )


@pytest.mark.parametrize("role", ["terrain", "context_rasters"])
def test_vrt_source_pixel_changes_invalidate_search_while_vrt_bytes_are_unchanged(tmp_path, role):
    import numpy as np
    import rasterio
    import rasterio.shutil as rio_shutil  # ty: ignore[unresolved-import]
    from rasterio.transform import from_origin

    components = tmp_path / "external pixels"
    components.mkdir()
    source_path = components / "source.tif"
    with rasterio.open(
        source_path,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="uint16",
        crs="EPSG:32649",
        transform=from_origin(500000, 5400000, 25, 25),
    ) as source:
        source.write(np.ones((4, 4), dtype="uint16"), 1)
    delivery = tmp_path / "delivery"
    delivery.mkdir()
    vrt_path = delivery / "mosaic.vrt"
    rio_shutil.copy(source_path, vrt_path, driver="VRT")
    vrt_bytes = vrt_path.read_bytes()
    spec = (
        {"terrain": str(vrt_path)}
        if role == "terrain"
        else {"context_rasters": [{"path": str(vrt_path), "name": "synthetic spectral context"}]}
    )
    before = source_records(spec, resolve=Path)
    assert str(source_path.resolve()) in {row["path"] for row in before}
    metadata = {
        "input_snapshot_version": SNAPSHOT_VERSION,
        "input_spec": spec,
        "sources": before,
        "computation_identity": planner_identity(),
    }
    validate_cached_inputs(metadata, spec, before)
    with rasterio.open(source_path, "r+") as source:
        source.write(np.array([[7]], dtype="uint16"), 1, window=((0, 1), (0, 1)))
    assert vrt_path.read_bytes() == vrt_bytes
    with rasterio.open(vrt_path) as source:
        assert source.read(1)[0, 0] == 7
    with pytest.raises(ValueError, match="planning input changed"):
        validate_cached_inputs(metadata, spec, source_records(spec, resolve=Path))


def _packaged_scene_input(tmp_path, suffix=".html"):
    parent = tmp_path / "scene хэсэг"
    parent.mkdir()
    assets = tmp_path / "shared display assets"
    assets.mkdir()

    def asset(name, payload, kind):
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        identity = hashlib.sha256(text.encode("utf8")).hexdigest()
        arguments = json.dumps([identity, text], ensure_ascii=True)[1:-1]
        content = f"window.SceneAssets.receive({arguments});\n".encode()
        path = assets / name
        path.write_bytes(content)
        return {
            "kind": kind,
            "path": "../" + quote(assets.name + "/" + name, safe="/"),
            "sha256": hashlib.sha256(content).hexdigest(),
            "payload_sha256": identity,
        }

    preview = asset("preview.js", "data:image/png;base64,aGVsbG8=", "raster_image")
    rings = [
        asset(
            f"vectors-{index}.js",
            [{"pts": [[682000 + index, 5454000]], "source_record": 7 + index}],
            "vector_rings",
        )
        for index in range(2)
    ]
    scene = {
        "surfaces": [
            {"image": {"scene_asset": preview}},
            {"image": {"scene_asset": preview}},
        ],
        "overlays": [
            {
                "rings": {
                    "scene_asset": {
                        "kind": "vector_rings",
                        "parts": [
                            {key: value for key, value in ring.items() if key != "kind"}
                            for ring in rings
                        ],
                    }
                }
            }
        ],
    }
    document = json.dumps(scene, ensure_ascii=False)
    path = parent / ("model" + suffix)
    path.write_text(
        '<script id="scene" type="application/json">' + document + "</script>"
        if suffix == ".html"
        else document,
        encoding="utf8",
    )
    return path, assets, scene


@pytest.mark.parametrize("suffix", [".html", ".json"])
def test_packaged_scene_snapshot_binds_shared_and_multipart_display_files(tmp_path, suffix):
    scene, assets, _ = _packaged_scene_input(tmp_path, suffix)
    spec = {"model_scenes": [{"path": str(scene)}]}
    records = source_records(spec, resolve=Path)
    expected = {scene.resolve(), *(path.resolve() for path in assets.iterdir())}
    assert {Path(row["path"]) for row in records} == expected
    assert len(records) == 4
    for row in records:
        path = Path(row["path"])
        assert row["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        if path.suffix == ".js":
            assert row["role"] == "model_scenes scene display asset"


@pytest.mark.parametrize("suffix", [".html", ".json"])
def test_packaged_scene_snapshot_omission_cannot_reuse_a_cached_search(tmp_path, suffix):
    scene, _, _ = _packaged_scene_input(tmp_path, suffix)
    spec = {"model_scenes": [{"path": str(scene)}]}
    current = source_records(spec, resolve=Path)
    metadata = {
        "input_snapshot_version": SNAPSHOT_VERSION,
        "input_spec": spec,
        "sources": [row for row in current if Path(row["path"]) == scene.resolve()],
        "computation_identity": planner_identity(),
    }
    with pytest.raises(ValueError, match="planning input changed"):
        validate_cached_inputs(metadata, spec, current)


@pytest.mark.parametrize("damage", ["missing", "file_hash", "payload_hash"])
def test_damaged_scene_asset_rejects_cache_with_the_html_unchanged(tmp_path, damage):
    scene, assets, _ = _packaged_scene_input(tmp_path)
    spec = {"model_scenes": [{"path": str(scene)}]}
    before = source_records(spec, resolve=Path)
    metadata = {
        "input_snapshot_version": SNAPSHOT_VERSION,
        "input_spec": spec,
        "sources": before,
        "computation_identity": planner_identity(),
    }
    html = scene.read_bytes()
    asset = assets / "preview.js"
    if damage == "missing":
        asset.unlink()
    elif damage == "file_hash":
        asset.write_bytes(asset.read_bytes() + b" ")
    else:
        # The original file identity remains recorded; changing its payload must
        # be rejected before a cache could rely on the unchanged HTML identity.
        asset.write_bytes(asset.read_bytes().replace(b"aGVsbG8=", b"d29ybGQ="))
    error = FileNotFoundError if damage == "missing" else ValueError
    message = None if damage == "missing" else "scene asset file hash"
    with pytest.raises(error, match=message):
        validate_cached_inputs(metadata, spec, source_records(spec, resolve=Path))
    assert scene.read_bytes() == html


@pytest.mark.parametrize("reference", ["https://example.test/preview.js", "file:///preview.js"])
def test_planning_snapshot_rejects_nonlocal_scene_asset_references(tmp_path, reference):
    path, _, scene = _packaged_scene_input(tmp_path, ".json")
    scene["surfaces"][0]["image"]["scene_asset"]["path"] = reference
    path.write_text(json.dumps(scene), encoding="utf8")
    with pytest.raises(ValueError, match="relative local file"):
        source_records({"model_scenes": [{"path": str(path)}]}, resolve=Path)


@pytest.mark.parametrize(
    "content", ["<html>Source report</html>", '<script id="scene">{}</script>']
)
def test_inline_scenes_and_non_scene_html_keep_the_existing_file_snapshot(tmp_path, content):
    path = tmp_path / "context.html"
    path.write_text(content, encoding="utf8")
    records = source_records({"comparison_sources": [str(path)]}, resolve=Path)
    assert len(records) == 1
    assert records[0]["path"] == str(path.resolve())
    assert records[0]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
