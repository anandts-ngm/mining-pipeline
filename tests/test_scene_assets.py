"""Packed offline previews retain the original public scientific scene values."""

import copy
import hashlib
import json
from urllib.parse import unquote

import pytest

from mining_pipeline.core.datasets import scene_transport
from mining_pipeline.core.datasets.scientific_scene import ScientificScene
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_native import NativeScene
from mining_pipeline.products.scene_update import rebase_scene_links


def _scene():
    return {
        "epsg": 32649,
        "origin": [682000.125, 5454000.25, 926.0],
        "bounds": {
            "emin": 681000,
            "emax": 683000,
            "nmin": 5453000,
            "nmax": 5455000,
            "zmin": 700,
            "zmax": 960,
        },
        "project": "Kheseg \u0443\u0443\u043b",
        "bodies": [],
        "geology": [],
        "drillholes": [],
        "boundary": [],
        "surface_elevation_m": 926.0,
        "surfaces": [
            {
                "name": "VNIR/SWIR",
                "extent": [681000, 5453000, 683000, 5455000],
                "image": "data:image/png;base64,aGVsbG8=",
                "visible_default": False,
                "scientific_metadata": {"bands": [1, 4, 7], "wavelength_um": [0.56, 1.65, 2.26]},
                "qualification": {"decision_use": "diagnostic_only"},
            }
        ],
        "overlays": [
            {
                "name": "Source vectors",
                "visible_default": False,
                "classes": [{"key": "source", "colour": [0.2, 0.4, 0.6], "count": 1}],
                "rings": [
                    {
                        "cls": "source",
                        "pts": [[682000.125, 5454000.25], [682001.125, 5454001.25]],
                        "attributes": {
                            "_source_id": "original",
                            "_source_record": 7,
                            "description": "\u0445\u0430\u0440 \u0447\u0443\u043b\u0443\u0443",
                            "rl_m": None,
                            "screening_ppm": 0.12345678901234567,
                        },
                    }
                ],
            }
        ],
    }


def _reference(path, value, kind):
    text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    identity = hashlib.sha256(text.encode("utf8")).hexdigest()
    arguments = json.dumps([identity, text], ensure_ascii=True)[1:-1]
    content = f"window.SceneAssets.receive({arguments});\n".encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return {
        "scene_asset": {
            "kind": kind,
            "path": path.name,
            "sha256": hashlib.sha256(content).hexdigest(),
            "payload_sha256": identity,
        }
    }


def _transport(tmp_path):
    original = _scene()
    scene = copy.deepcopy(original)
    scene["surfaces"][0]["image"] = _reference(
        tmp_path / "preview.js", original["surfaces"][0]["image"], "raster_image"
    )
    scene["overlays"][0]["rings"] = _reference(
        tmp_path / "vectors.js", original["overlays"][0]["rings"], "vector_rings"
    )
    return original, scene


@pytest.mark.parametrize("suffix", [".html", ".json"])
def test_public_scene_read_restores_original_preview_and_hidden_vector_records(tmp_path, suffix):
    original, transport = _transport(tmp_path)
    path = tmp_path / f"scene{suffix}"
    path.write_text(
        render_scene_html(transport) if suffix == ".html" else json.dumps(transport),
        encoding="utf8",
    )
    expected = ScientificScene.from_portable(original).payload
    assert ScientificScene.read(path).payload == expected
    assert NativeScene.read(path).scene.payload == expected


def test_rebase_preserves_packed_assets_and_source_custody_fields(tmp_path):
    source = tmp_path / "source \u0445\u044d\u043c"
    original, transport = _transport(source)
    transport["surfaces"][0]["scientific_metadata"]["source_path"] = "original/raw.tif"
    destination = tmp_path / "other directory"
    rebased = rebase_scene_links(transport, source, destination)
    ref = rebased["surfaces"][0]["image"]["scene_asset"]
    assert (destination / unquote(ref["path"])).resolve() == source / "preview.js"
    assert ref["sha256"] == transport["surfaces"][0]["image"]["scene_asset"]["sha256"]
    assert rebased["surfaces"][0]["scientific_metadata"]["source_path"] == "original/raw.tif"
    assert original["overlays"][0]["rings"][0]["attributes"]["rl_m"] is None


def test_multidirectory_scene_views_keep_core_photo_and_document_links(tmp_path):
    from urllib.parse import urlsplit

    photo = tmp_path / "Core Logging" / "photo.jpg"
    photo.parent.mkdir()
    photo.write_bytes(b"photo")
    url = "Core%20Logging/photo.jpg?view=1#core"
    scene = {
        "core_collections": [{"url": url}],
        "drill_documents": [{"url": "https://example.com/core.pdf"}],
        "drillholes": [{"core_photos": url, "logs": [{"intervals": [{"photo": url}]}]}],
    }
    parent = tmp_path / "04_Magnetics"
    moved = rebase_scene_links(scene, tmp_path, parent)
    links = [
        moved["core_collections"][0]["url"],
        moved["drillholes"][0]["core_photos"],
        moved["drillholes"][0]["logs"][0]["intervals"][0]["photo"],
    ]
    for link in links:
        parsed = urlsplit(link)
        assert (parent / unquote(parsed.path)).resolve() == photo
        assert parsed.query == "view=1" and parsed.fragment == "core"
    assert scene["core_collections"][0]["url"] == url
    assert moved["drill_documents"] == scene["drill_documents"]


def test_shared_writer_is_bounded_deduplicated_and_public_roundtrip_is_exact(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products.scene_assets import write_scene_document

    original = _scene()
    original["surfaces"].append(copy.deepcopy(original["surfaces"][0]))
    original["overlays"].append({**copy.deepcopy(original["overlays"][0]), "visible_default": True})
    snapshot = copy.deepcopy(original)
    expected = ScientificScene.from_portable(original).payload
    path = write_scene_document(tmp_path / "scene.html", original, asset_threshold_bytes=0)
    transported = read_scene_payload(path, hydrate=False)
    assert transported["surfaces"][0]["image"] == transported["surfaces"][1]["image"]
    assert len(list((tmp_path / "Scene_Assets").glob("*.js"))) == 2
    assert transported["overlays"][1]["rings"] == original["overlays"][1]["rings"]
    assert ScientificScene.read(path).payload == expected
    assert NativeScene.read(path).scene.payload == expected
    assert original == snapshot
    members = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in path.parent.rglob("*.js")}
    write_scene_document(path, original, asset_threshold_bytes=0)
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in members} == members


def test_ordered_vector_chunks_preserve_every_original_attribute_and_point(tmp_path, monkeypatch):
    from mining_pipeline.products import scene_assets

    monkeypatch.setattr(scene_assets, "MAX_SCENE_ASSET_PAYLOAD_BYTES", 768)
    original = _scene()
    template = original["overlays"][0]["rings"][0]
    original["overlays"][0]["rings"] = [
        {**copy.deepcopy(template), "attributes": {**template["attributes"], "ordinal": index}}
        for index in range(12)
    ]
    path = scene_assets.write_scene_document(
        tmp_path / "scene.json", original, asset_threshold_bytes=0
    )
    transported = scene_transport.read_scene_payload(path, hydrate=False)
    parts = transported["overlays"][0]["rings"]["scene_asset"]["parts"]
    assert len(parts) > 1
    assert len(scene_transport.scene_asset_dependencies(transported, path.parent)) == len(parts) + 1
    assert scene_transport.read_scene_payload(path) == original
    for reference in parts:
        script = (path.parent / reference["path"]).read_text()
        arguments = json.loads("[" + script[len("window.SceneAssets.receive(") : -3] + "]")
        assert len(arguments[1].encode("utf8")) <= 768


@pytest.mark.parametrize("field", ["image", "rings"])
def test_individually_oversized_payload_abstains_without_replacing_document(
    tmp_path, monkeypatch, field
):
    from mining_pipeline.products import scene_assets

    monkeypatch.setattr(scene_assets, "MAX_SCENE_ASSET_PAYLOAD_BYTES", 100)
    original = _scene()
    if field == "image":
        original["surfaces"][0]["image"] = "data:image/png;base64," + "eHh4" * 30
    else:
        original["surfaces"] = []
    path = tmp_path / "scene.html"
    path.write_text("previous complete document")
    with pytest.raises(ValueError, match="byte budget"):
        scene_assets.write_scene_document(path, original, asset_threshold_bytes=0)
    assert path.read_text() == "previous complete document"


@pytest.mark.parametrize("corruption", ["file", "payload", "callback", "missing", "kind", "remote"])
def test_hydration_rejects_unbound_or_unsupported_assets(tmp_path, corruption):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    _, transport = _transport(tmp_path)
    asset = transport["surfaces"][0]["image"]["scene_asset"]
    path = tmp_path / "preview.js"
    if corruption == "file":
        path.write_bytes(path.read_bytes() + b" ")
    elif corruption == "payload":
        text = path.read_text().replace("aGVsbG8", "bGVsbG8")
        path.write_text(text)
        asset["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    elif corruption == "callback":
        path.write_text("window.execute_unrelated_code();\n")
        asset["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    elif corruption == "missing":
        path.unlink()
    elif corruption == "kind":
        asset["kind"] = "vector_rings"
    else:
        asset["path"] = "https://example.org/preview.js"
    manifest = tmp_path / "scene.json"
    manifest.write_text(json.dumps(transport))
    with pytest.raises((ValueError, FileNotFoundError)):
        read_scene_payload(manifest)


def test_overlay_update_and_reexport_preserve_the_asset_closure(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products.scene_assets import write_scene_document
    from mining_pipeline.products.scene_update import update_overlays

    source = tmp_path / "original"
    path = write_scene_document(source / "scene.html", _scene(), asset_threshold_bytes=0)
    original = ScientificScene.read(path).payload
    transported = read_scene_payload(path, hydrate=False)
    update_overlays(path, [], epsg=32649)
    assert read_scene_payload(path, hydrate=False) == transported
    assert read_scene_payload(path) == _scene()
    destination = tmp_path / "published"
    rebased = rebase_scene_links(transported, source, destination)
    republished = write_scene_document(destination / "scene.html", rebased)
    assert ScientificScene.read(republished).payload == original
    assert all(
        (destination / record["image"]["scene_asset"]["path"]).is_file()
        for record in read_scene_payload(republished, hydrate=False)["surfaces"]
    )


def test_model_source_dependencies_bind_all_assets_that_public_reading_hydrates(tmp_path):
    from mining_pipeline.products.scene_assets import write_scene_document
    from mining_pipeline.products.scene_surfaces import model_scene_dependencies

    path = write_scene_document(tmp_path / "scene.html", _scene(), asset_threshold_bytes=0)
    dependencies = model_scene_dependencies([{"path": path}])
    assert set(dependencies) == {path, *path.parent.rglob("*.js")}


def test_default_writer_keeps_small_scene_inline(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products.scene_assets import write_scene_document

    scene = _scene()
    path = write_scene_document(tmp_path / "small.html", scene)
    assert read_scene_payload(path, hydrate=False) == scene
    assert not (tmp_path / "Scene_Assets").exists()


def test_final_manifest_budget_does_not_replace_existing_document_or_assets(tmp_path, monkeypatch):
    from mining_pipeline.products import scene_assets

    original = _scene()
    path = scene_assets.write_scene_document(
        tmp_path / "scene.html", original, asset_threshold_bytes=0
    )
    preserved = {
        member: member.read_bytes() for member in path.parent.rglob("*") if member.is_file()
    }
    monkeypatch.setattr(scene_assets, "MAX_SCENE_MANIFEST_BYTES", 100)
    with pytest.raises(ValueError, match="manifest exceeds byte budget"):
        scene_assets.write_scene_document(path, original, asset_threshold_bytes=0)
    assert all(member.read_bytes() == content for member, content in preserved.items())


def test_writer_retains_supported_path_numpy_and_nonfinite_normalization(tmp_path):
    import numpy as np

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products.scene_assets import write_scene_document

    scene = _scene()
    scene["metadata"] = {
        "path": tmp_path / "original.dat",
        "value": np.float64(1.25),
        "unsupported": np.float64("nan"),
        "sequence": np.array([1, 2, 3]),
    }
    path = write_scene_document(tmp_path / "scene.html", scene, asset_threshold_bytes=0)
    assert read_scene_payload(path)["metadata"] == {
        "path": str(tmp_path / "original.dat"),
        "value": 1.25,
        "unsupported": None,
        "sequence": [1, 2, 3],
    }


def test_packed_native_scene_reexport_preserves_original_cell_identity_and_quantity(tmp_path):
    import numpy as np
    import pyvista as pv

    from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
    from mining_pipeline.products.scene_assets import write_scene_document

    source = tmp_path / "source"
    source.mkdir()
    grid = pv.ImageData(
        dimensions=(2, 2, 2), spacing=(10, 10, 10), origin=(682000, 5454000, 900)
    ).cast_to_unstructured_grid()
    grid.cell_data["original_cell_id"] = [824]
    grid.cell_data["susceptibility_si"] = [0.0123456789012345]
    native_path = source / "native.vtu"
    grid.save(native_path)
    original_bytes = native_path.read_bytes()
    surface = grid.extract_surface(algorithm="dataset_surface").triangulate()
    original = _scene()
    original["bodies"] = [
        {
            **encode_display_surface(
                surface.points, np.asarray(surface.faces).reshape(-1, 4)[:, 1:]
            ),
            "name": "Analytical cell",
            "colour": [0.5, 0.3, 0.2],
            "quantity": "susceptibility",
            "unit": "SI",
            "quantity_field": "susceptibility_si",
            "authoritative_vtu": {
                "path": "native.vtu",
                "sha256": hashlib.sha256(original_bytes).hexdigest(),
            },
            "qualification": {
                "fit_status": "converged",
                "doi_state": "unrecorded",
                "decision_use": "diagnostic_only",
                "decision_basis": "Analytical fixture.",
            },
        }
    ]
    page = write_scene_document(source / "scene.html", original, asset_threshold_bytes=0)
    canonical = ScientificScene.read(page).payload
    destination = tmp_path / "republished"
    rebased = rebase_scene_links(canonical, source, destination)
    republished = write_scene_document(destination / "scene.html", rebased, asset_threshold_bytes=0)
    native = NativeScene.read(republished)
    selected = native.pick("bodies:0", grid.get_cell(0).center)
    assert selected is not None
    assert selected["original_cell_id"] == 824
    assert selected["cell_data"]["susceptibility_si"] == 0.0123456789012345
    assert selected["quantity"] == "susceptibility" and selected["unit"] == "SI"
    assert native.scene.payload["surfaces"] == canonical["surfaces"]
    assert native.scene.payload["overlays"] == canonical["overlays"]
    assert native_path.read_bytes() == original_bytes


def test_reexport_copies_existing_asset_bytes_and_preserves_readonly_sources(tmp_path):
    import stat

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products.scene_assets import write_scene_document

    source = tmp_path / "source"
    original, transported = _transport(source)
    files = list(source.glob("*.js"))
    before = {
        path: (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_mode) for path in files
    }
    for path in files:
        path.chmod(stat.S_IREAD)
    try:
        destination = tmp_path / "export" / "scene.html"
        write_scene_document(destination, transported, source_parent=source)
        compact = read_scene_payload(destination, hydrate=False)
        for collection, field, original_name in (
            ("surfaces", "image", "preview.js"),
            ("overlays", "rings", "vectors.js"),
        ):
            reference = compact[collection][0][field]["scene_asset"]
            assert (destination.parent / reference["path"]).read_bytes() == before[
                source / original_name
            ][0]
        assert read_scene_payload(destination) == original
        assert all(
            path.read_bytes() == content
            and path.stat().st_mtime_ns == modified
            and not path.stat().st_mode & stat.S_IWRITE
            for path, (content, modified, _) in before.items()
        )
    finally:
        for path, (_, _, mode) in before.items():
            path.chmod(mode)
