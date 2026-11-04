"""Tests for sidecar detection."""

from __future__ import annotations

from mining_pipeline.core.spatial import sidecars


def test_is_sidecar():
    assert sidecars.is_sidecar("X.tfw")
    assert sidecars.is_sidecar("X.tif.aux.xml")
    assert sidecars.is_sidecar("X.tif.ovr")
    assert sidecars.is_sidecar("MSC_123_PN00_1G.rpc")
    assert sidecars.is_sidecar("MSC_123_PN00_1G.txt")
    assert not sidecars.is_sidecar("X.tif")
    assert not sidecars.is_sidecar("X.jpg")


def test_find_sidecars(tmp_path):
    parent = tmp_path / "scene.tif"
    parent.write_bytes(b"raster")
    for sc in ("scene.tfw", "scene.tif.aux.xml", "scene.tif.ovr"):
        (tmp_path / sc).write_bytes(b"side")
    (tmp_path / "other.tif").write_bytes(b"nope")
    (tmp_path / "other.tfw").write_bytes(b"nope")

    found = {p.name for p in sidecars.find_sidecars(parent)}
    assert found == {"scene.tfw", "scene.tif.aux.xml", "scene.tif.ovr"}
