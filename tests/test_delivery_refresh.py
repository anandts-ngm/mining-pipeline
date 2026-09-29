"""Delivery edits retain source bytes, model geometry and unrelated project state."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.engine.publication.deliverables import sha256_of
from mining_pipeline.engine.publication.delivery_refresh import (
    clone_delivery,
    contained,
    seal_refresh,
)
from mining_pipeline.products.qgis_merge import add_group
from mining_pipeline.products.qgis_project import QgzLayer, read_qgz_layers, write_layered_qgz
from mining_pipeline.products.scene_update import SceneDocument, update_overlays


@pytest.mark.parametrize("read_error", [PermissionError, FileNotFoundError])
def test_atomic_publication_retries_when_a_competing_writer_prevents_reading(
    tmp_path, monkeypatch, read_error
):
    from mining_pipeline.core.datasets import atomic

    target = tmp_path / "dataset.json"
    target.write_bytes(b"previous complete contents")
    replace = atomic.os.replace
    read = Path.read_bytes
    blocked = True

    def competing_replace(source, destination):
        nonlocal blocked
        if blocked:
            blocked = False
            raise PermissionError("destination held by another publisher")
        return replace(source, destination)

    def competing_read(path):
        if path == target:
            raise read_error("destination changes during the fallback read")
        return read(path)

    monkeypatch.setattr(atomic.os, "replace", competing_replace)
    monkeypatch.setattr(Path, "read_bytes", competing_read)
    atomic_bytes(target, b"new complete contents")
    assert read(target) == b"new complete contents"
    assert set(tmp_path.iterdir()) == {target}


def test_atomic_publication_preserves_previous_bytes_if_destination_stays_locked(
    tmp_path, monkeypatch
):
    from mining_pipeline.core.datasets import atomic

    target = tmp_path / "dataset.json"
    target.write_bytes(b"previous complete contents")
    read = Path.read_bytes

    def locked(*args):
        raise PermissionError("destination remains locked")

    monkeypatch.setattr(atomic.os, "replace", locked)
    monkeypatch.setattr(Path, "read_bytes", locked)
    monkeypatch.setattr(atomic.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError, match="destination remains locked"):
        atomic_bytes(target, b"new complete contents")
    assert read(target) == b"previous complete contents"
    assert set(tmp_path.iterdir()) == {target}


def test_editing_a_cloned_database_preserves_the_previous_delivery(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    with closing(sqlite3.connect(base / "samples.gpkg")) as connection:
        connection.execute("CREATE TABLE samples(value REAL)")
        connection.execute("INSERT INTO samples VALUES (1)")
        connection.commit()
    output = tmp_path / "updated"
    clone_delivery(base, output)
    with closing(sqlite3.connect(output / "samples.gpkg")) as connection:
        connection.execute("UPDATE samples SET value=999")
        connection.commit()
    with closing(sqlite3.connect(base / "samples.gpkg")) as connection:
        assert connection.execute("SELECT value FROM samples").fetchone() == (1,)


def test_copy_on_write_and_verification_are_in_final_manifest(tmp_path):
    base, output = tmp_path / "base", tmp_path / "output"
    base.mkdir()
    (base / "model.npy").write_bytes(b"inversion")
    (base / "view.html").write_bytes(b"old page")
    previous = clone_delivery(base, output)
    atomic_bytes(output / "view.html", b"new page")
    result = seal_refresh(base, output, previous, changed={"view.html"}, details={})
    assert result["preserved_files"] == 1
    assert (base / "view.html").read_bytes() == b"old page"
    manifest = json.loads((output / "Delivery_Manifest.json").read_text())
    for row in manifest["files"]:
        assert sha256_of(output / row["path"]) == row["sha256"]
    assert "Refresh_Verification.json" in {r["path"] for r in manifest["files"]}


def test_refresh_refuses_unintended_changes_and_path_escape(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    (base / "model.npy").write_bytes(b"original")
    output = tmp_path / "output"
    records = clone_delivery(base, output)
    atomic_bytes(output / "model.npy", b"changed")
    with pytest.raises(ValueError, match="unintended"):
        seal_refresh(base, output, records, changed=set(), details={})
    assert not (output / "Delivery_Manifest.json").exists()
    with pytest.raises(ValueError, match="inside"):
        contained(output, "../escape")
    with pytest.raises(ValueError, match="outside"):
        clone_delivery(base, base / "nested")


def test_scene_overlay_update_preserves_drills_bodies_ui_and_qualifiers(tmp_path):
    scene = {
        "epsg": 32649,
        "drillholes": [{"id": "old-hole", "depth_m": 120}],
        "bodies": [{"vertices": [1, 2, 3]}],
        "terrain": {"heights": [3, 4]},
        "overlays": [{"name": "Geology"}, {"name": "pXRF old"}],
    }
    prefix = '<html><aside>Existing styling</aside>\n<script id="scene" type="application/json">'
    suffix = "</script><script>window.clickOnly=true;</script></html>"
    page = tmp_path / "scene.html"
    page.write_text(prefix + json.dumps(scene) + suffix, encoding="utf8")
    overlays = [
        {
            "name": "pXRF new",
            "source_family": "pxrf_campaign",
            "rings": [{"Cu_raw": "<LOD", "Cu_ppm": None}],
        }
    ]
    update_overlays(page, overlays, epsg=32649, replace_prefixes=("pXRF",))
    text = page.read_text()
    doc = SceneDocument(text)
    actual = json.loads(text[doc.start : doc.end])
    assert text.startswith(prefix) and text.endswith(suffix)
    for key in ("drillholes", "bodies", "terrain"):
        assert actual[key] == scene[key]
    assert actual["overlays"] == [{"name": "Geology"}, *overlays]
    update_overlays(page, overlays, epsg=32649)
    assert page.read_text() == text


def test_qgis_merge_retains_original_layer_and_rebases_new_group(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (tmp_path / "original.gpkg").write_bytes(b"placeholder only used to test project XML")
    (data / "new.gpkg").write_bytes(b"placeholder only used to test project XML")
    main, addition = tmp_path / "main.qgz", data / "addition.qgz"
    write_layered_qgz(
        main,
        epsg=32649,
        title="Existing",
        layers=[
            QgzLayer(
                name="Historical drills",
                source="./original.gpkg|layername=drills",
                geometry="Point",
                group="Drills",
            )
        ],
    )
    write_layered_qgz(
        addition,
        epsg=32649,
        title="New",
        layers=[
            QgzLayer(
                name="pXRF", source="./new.gpkg|layername=samples", geometry="Point", group="pXRF"
            )
        ],
    )
    original = read_qgz_layers(main)[0]
    add_group(main, addition)
    rows = read_qgz_layers(main)
    assert original in rows
    assert (
        next(r for r in rows if r["name"] == "pXRF")["datasource"]
        == "data/new.gpkg|layername=samples"
    )
    add_group(main, addition, replace_groups=("pXRF",))
    assert len(read_qgz_layers(main)) == 2
    add_group(main, addition, replace_source_prefixes=("data",))
    assert len(read_qgz_layers(main)) == 2
    assert original in read_qgz_layers(main)
