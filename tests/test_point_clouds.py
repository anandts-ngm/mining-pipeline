"""A drone point cloud read as DPP delivers it and thinned for the 3-D view
(``core/spatial/point_clouds``), and the ``interpretation.scene-clouds`` run that thins it."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from tests.helpers import point_clouds as clouds

BOX = "POLYGON ((0 0, 10 0, 10 10, 0 10, 0 0))"
MAGENTA = (65535, 0, 65535)


def _delivery(tmp_path: Path, blocks=("A", "B"), **entry) -> Path:
    """A manifest of a small cloud for each of ``blocks``, each at its own height."""

    folder = tmp_path / "delivery"
    entries = []
    for k, block in enumerate(blocks):
        points = clouds.grid_points(0, 0, 2, 2, 0.5, lambda e, n, k=k: 900.0 + k + 0 * e)
        file = clouds.write_cloud(
            folder / "clouds" / block / f"{block}.laz", points, np.tile(MAGENTA, (len(points), 1))
        )
        entries.append(clouds.entry(folder, block, file, footprint=BOX, **entry))
    return clouds.write_manifest(folder, entries)


def _rewrite(manifest: Path, change) -> dict:
    document = json.loads(manifest.read_text(encoding="utf-8"))
    change(document)
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return document


def test_a_block_is_read_by_its_id_wherever_the_manifest_lists_it(tmp_path):
    from mining_pipeline.core.spatial import point_clouds

    manifest = _delivery(tmp_path)
    for _ in range(2):
        _rewrite(manifest, lambda document: document["clouds"].reverse())
        read = point_clouds.read_manifest(manifest)
        for block in ("A", "B"):
            entry = point_clouds.cloud_entry(read, block)
            path, _ = point_clouds.cloud_file(manifest, entry)
            assert entry["block_id"] == block and path.name == f"{block}.laz"
    with pytest.raises(ValueError, match="0 times"):
        point_clouds.cloud_entry(point_clouds.read_manifest(manifest), "C")
    _rewrite(
        manifest,
        lambda document: document["clouds"].extend(
            [cloud for cloud in document["clouds"] if cloud["block_id"] == "B"]
        ),
    )
    with pytest.raises(ValueError, match="2 times"):
        point_clouds.cloud_entry(point_clouds.read_manifest(manifest), "B")


def test_a_cloud_dpp_did_not_pass_is_refused_and_another_blocks_failure_is_not_its_own(tmp_path):
    from mining_pipeline.core.spatial import point_clouds

    manifest = _delivery(tmp_path)
    read = point_clouds.read_manifest(manifest)
    # A check of the manifest that names block B fails: B is refused, A is not.
    read["checks"].append({"name": "B: control_points", "status": "fail"})
    assert point_clouds.cloud_entry(read, "A")["block_id"] == "A"
    with pytest.raises(ValueError, match="did not pass"):
        point_clouds.cloud_entry(read, "B")
    # A check that names no block is every block's.
    read["checks"].append({"name": "control sheet", "status": "warn"})
    with pytest.raises(ValueError, match="did not pass"):
        point_clouds.cloud_entry(read, "A")
    failing = point_clouds.read_manifest(_delivery(tmp_path / "own", failing=("ppk",)))
    with pytest.raises(ValueError, match="ppk"):
        point_clouds.cloud_entry(failing, "A")
    listed = point_clouds.read_manifest(manifest)
    listed["failed"] = [{"block_id": "A", "reason": "no PPK"}]
    with pytest.raises(ValueError, match="failed"):
        point_clouds.cloud_entry(listed, "A")
    assert point_clouds.cloud_entry(listed, "B")["block_id"] == "B"
    unchecked = point_clouds.read_manifest(manifest)
    unchecked["clouds"][0]["checks"] = []
    with pytest.raises(ValueError, match="no checks"):
        point_clouds.cloud_entry(unchecked, unchecked["clouds"][0]["block_id"])
    _rewrite(manifest, lambda document: document.update(kind="dpp.other"))
    with pytest.raises(ValueError, match="no DPP cloud manifest"):
        point_clouds.read_manifest(manifest)


def test_a_cloud_whose_bytes_differ_from_the_manifest_is_refused(tmp_path):
    from mining_pipeline.core.spatial import point_clouds

    manifest = _delivery(tmp_path, blocks=("A",))
    entry = point_clouds.cloud_entry(point_clouds.read_manifest(manifest), "A")
    path, digest = point_clouds.cloud_file(manifest, entry)
    assert digest == entry["cloud"]["sha256"]
    with pytest.raises(ValueError, match="SHA-256"):
        point_clouds.cloud_file(
            manifest, {**entry, "cloud": {**entry["cloud"], "sha256": "0" * 64}}
        )
    with pytest.raises(ValueError, match="bytes"):
        point_clouds.cloud_file(manifest, {**entry, "cloud": {**entry["cloud"], "bytes": 1}})
    with pytest.raises(ValueError, match="beside its manifest"):
        point_clouds.cloud_file(
            manifest, {**entry, "cloud": {**entry["cloud"], "path": f"../{path.name}"}}
        )


def test_a_cloud_in_another_frame_than_its_manifest_records_is_refused(tmp_path):
    from mining_pipeline.core.spatial import point_clouds

    folder = tmp_path / "delivery"
    points = clouds.grid_points(0, 0, 1, 1, 0.5, lambda e, n: 900.0 + 0 * e)
    colours = np.tile(MAGENTA, (len(points), 1))
    right = clouds.write_cloud(folder / "right.laz", points, colours)
    wrong = clouds.write_cloud(folder / "wrong.laz", points, colours, frame="EPSG:32650+5705")
    entry = clouds.entry(folder, "A", right, footprint=BOX)
    frame = point_clouds.cloud_frame(right, entry)
    assert (frame["horizontal_epsg"], frame["vertical_epsg"]) == (32649, 5705)
    with pytest.raises(ValueError, match="32650"):
        point_clouds.cloud_frame(wrong, entry)


def test_thinning_keeps_the_point_nearest_each_voxel_centre_once_whatever_the_chunks(tmp_path):
    """Known answer: in each voxel of 1 m the point nearest its centre is kept, the first in the
    file among equals; withheld points and noise are left out and counted, never kept though
    nearer; the same points come back however the file is read in chunks."""

    from mining_pipeline.core.spatial import point_clouds

    points = np.array(
        [
            [0.10, 0.10, 0.10],  # voxel (0,0,0), far from its centre
            [0.50, 0.50, 0.50],  # voxel (0,0,0), at its centre: withheld
            [0.25, 0.25, 0.25],  # voxel (0,0,0), nearest kept
            [0.75, 0.75, 0.75],  # voxel (0,0,0), exactly as near: later in the file
            [0.52, 0.50, 0.50],  # voxel (0,0,0), nearer, but noise
            [1.20, 0.50, 0.50],  # voxel (1,0,0)
            [1.60, 0.50, 0.50],  # voxel (1,0,0), nearer its centre
            [0.50, 0.50, 2.50],  # voxel (0,0,2), alone
        ]
    )
    colours = np.arange(len(points) * 3).reshape(-1, 3) * 1000
    withheld = np.zeros(len(points), bool)
    withheld[1] = True
    classes = np.ones(len(points), np.uint8)
    classes[4] = 7
    path = clouds.write_cloud(
        tmp_path / "c.laz", points, colours, withheld=withheld, classes=classes
    )
    expected = np.array([[0.25, 0.25, 0.25], [0.5, 0.5, 2.5], [1.6, 0.5, 0.5]])
    for chunk in (1, 3, 100):
        thinned = point_clouds.thin_cloud(path, 1.0, chunk_points=chunk)
        assert thinned.points == pytest.approx(expected, abs=1e-9), chunk
        assert (thinned.recorded, thinned.withheld, thinned.noise) == (8, 1, 1)
        assert thinned.colour_bits == 16
        assert thinned.colours.tolist() == (colours[[2, 7, 6]] >> 8).tolist()


def test_thinning_is_bounded_per_voxel_and_deterministic_on_a_dense_cloud(tmp_path):
    from mining_pipeline.core.spatial import point_clouds

    rng = np.random.default_rng(7)
    # Inside 5 by 3 by 2 m once rounded to the file's millimetres.
    points = rng.uniform([0, 0, 900], [4.99, 2.99, 901.99], size=(20_000, 3))
    colours = rng.integers(0, 256, size=(len(points), 3))
    path = clouds.write_cloud(tmp_path / "d.laz", points, colours)
    whole = point_clouds.thin_cloud(path, 0.5)
    chunked = point_clouds.thin_cloud(path, 0.5, chunk_points=777)
    voxels = np.floor(whole.points / 0.5).astype(int)
    assert len(np.unique(voxels, axis=0)) == len(whole.points) <= 10 * 6 * 4
    assert np.array_equal(whole.points, chunked.points)
    assert np.array_equal(whole.colours, chunked.colours)
    # Colours that never exceed 255 are recorded in 8 bits and kept as they are.
    assert whole.colour_bits == 8 and whole.colours.max() <= 255


def test_a_cloud_without_colours_is_refused(tmp_path):
    from mining_pipeline.core.spatial import point_clouds

    points = clouds.grid_points(0, 0, 1, 1, 0.5, lambda e, n: 900.0 + 0 * e)
    path = clouds.write_cloud(tmp_path / "grey.laz", points, None, point_format=6)
    with pytest.raises(ValueError, match="no colours"):
        point_clouds.thin_cloud(path, 0.1)


def test_the_display_copy_moves_no_point_by_more_than_half_its_step(tmp_path):
    from mining_pipeline.core.spatial import point_clouds

    rng = np.random.default_rng(3)
    points = rng.uniform([686185, 5450404, 959], [686385, 5450524, 978], size=(5000, 3))
    copy = point_clouds.display_copy(points, 0.1)
    drawn = copy.corner + copy.steps * copy.step
    assert copy.steps.dtype == np.dtype("<u2")
    assert (copy.step <= 0.05).all()
    assert (np.abs(drawn - points).max(axis=0) <= copy.step / 2 + 1e-9).all()
    assert np.allclose(copy.error, np.abs(drawn - points).max(axis=0))
    # A span 16-bit steps of at most half the spacing cannot hold is refused.
    with pytest.raises(ValueError, match="cannot hold"):
        point_clouds.display_copy(np.array([[0.0, 0, 0], [500.0, 0, 0]]), 0.01)


def test_the_run_thins_each_block_and_a_changed_copy_is_refused(tmp_path):
    from mining_pipeline.engine.workflows import scene_clouds

    manifest = _delivery(tmp_path)
    spec = clouds.cloud_spec(
        tmp_path,
        manifest,
        ["B"],
        display_spacing_m=0.5,
        standard_exceptions={"display_spacing_m": "a test cloud of 16 points"},
    )
    facts = scene_clouds.execute(spec, tmp_path / "run")
    (summary,) = facts["clouds"]
    assert summary["block_id"] == "B" and summary["points_recorded"] == 16
    assert summary["points_drawn"] == 16
    assert facts["manifest_sha256"] == hashlib.sha256(manifest.read_bytes()).hexdigest()
    run = scene_clouds.read_run(tmp_path / "run")
    assert run["run_id"] == "run"
    (cloud,) = run["clouds"]
    # The run keeps the cloud's own heights: block B lies at 901 m in its own datum.
    display = cloud["display"]
    heights = (
        display["quantization_origin_m"][2]
        + cloud["positions"][:, 2] * display["quantization_step_m"][2]
    )
    assert heights == pytest.approx(901.0, abs=1e-3)
    assert cloud["egm2008"]["add_for_egm2008_m"] == clouds.ADD_FOR_EGM2008_M
    assert cloud["markers"]["count"] == 6 and cloud["markers"]["median_m"] == pytest.approx(
        -0.06075
    )
    assert cloud["ppk"]["recordings"] == 2 and cloud["ppk"]["warnings"][0]["recordings"] == 1
    assert scene_clouds.source_paths(json.loads(spec.read_text()), tmp_path) == [
        manifest.resolve(),
        (manifest.parent / "clouds" / "B" / "B.laz").resolve(),
    ]
    file = tmp_path / "run" / display["positions"]["file"]
    data = bytearray(file.read_bytes())
    data[-1] ^= 1
    file.write_bytes(bytes(data))
    with pytest.raises(ValueError, match="differs"):
        scene_clouds.read_run(tmp_path / "run")
    (tmp_path / "run" / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.scene"}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="not a interpretation.scene-clouds run"):
        scene_clouds.read_run(tmp_path / "run")


def test_a_specification_names_each_block_once():
    from mining_pipeline.engine.workflows.scene_clouds import CloudSpec

    with pytest.raises(ValueError, match="once"):
        CloudSpec(manifest="m.json", blocks=("A", "A"), display_spacing_m=0.1)
    with pytest.raises(ValueError):
        CloudSpec(manifest="m.json", blocks=(), display_spacing_m=0.1)
