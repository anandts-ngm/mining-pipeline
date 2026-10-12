"""Photo identity, depth contracts and delivery tested with independent synthetic images."""

import json
import shutil

import numpy as np
import pandas as pd
import pytest
from PIL import Image
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.normalized_data import load_dataset
from mining_pipeline.core.drilling.core_images.annotations import (
    CoreRow,
    extract_row,
    validate_annotations,
)
from mining_pipeline.core.drilling.core_images.inventory import inventory, normalize_photo
from mining_pipeline.engine.workflows.core_logging import execute


@pytest.fixture
def photo(tmp_path):
    root = tmp_path / "photos"
    root.mkdir()
    path = root / "test.png"
    pixels = np.zeros((20, 40, 3), dtype=np.uint8)
    pixels[:, :20, 0] = 255
    pixels[:, 20:, 2] = 255
    Image.fromarray(pixels).save(path)
    return path


def record(photo, **changes):
    return {
        "annotation_id": "row-1",
        "photo_id": sha256_file(photo),
        "rectangle": [0, 0, 1, 1],
        "direction": "unknown",
        **changes,
    }


def test_photo_cache_uses_bytes_and_retains_duplicate_source_names(photo, tmp_path):
    cache = tmp_path / "cache"
    first = normalize_photo(photo, cache_root=cache)
    assert not first.cache_reused
    assert normalize_photo(photo, cache_root=cache).cache_reused
    duplicate = photo.with_name("duplicate.png")
    shutil.copyfile(photo, duplicate)
    photos, sources, _ = inventory(photo.parent, hole_id="H1", cache_root=cache)
    assert len(photos) == 1
    assert set(sources.relative_path) == {"test.png", "duplicate.png"}
    assert sources.photo_id.eq(sha256_file(photo)).all()
    Image.new("RGB", (40, 20), "green").save(photo)
    changed = normalize_photo(photo, cache_root=cache)
    assert changed.directory != first.directory
    assert not changed.cache_reused
    assert len(inventory(photo.parent, hole_id="H1", cache_root=cache)[0]) == 2


def test_exif_orientation_controls_row_coordinates(photo, tmp_path):
    with Image.open(photo) as original:
        exif = Image.Exif()
        exif[274] = 6
        original.save(photo, exif=exif)
    info = normalize_photo(photo, cache_root=tmp_path / "cache").frame("photos").iloc[0]
    assert (info.width_px, info.height_px) == (20, 40)
    top = extract_row(photo, CoreRow(**record(photo, rectangle=[0, 0, 1, 0.5])))
    assert top.size == (20, 20)
    assert np.array_equal(np.asarray(top), np.tile([255, 0, 0], (20, 20, 1)))


@pytest.mark.parametrize("direction", ["left_to_right", "right_to_left"])
def test_horizontal_rows_start_at_top(photo, direction):
    row = extract_row(photo, CoreRow(**record(photo, direction=direction)))
    expected = (255, 0, 0) if direction == "left_to_right" else (0, 0, 255)
    assert row.size == (20, 40)
    assert row.getpixel((10, 0)) == expected


@pytest.mark.parametrize(
    "change",
    [
        {"from_m": 0},
        {"from_m": 3, "to_m": 2},
        {"from_m": 0, "to_m": 2},
        {"from_m": float("nan"), "to_m": 2},
        {"rectangle": [0, 0, 2, 1]},
        {"rectangle": [0.5, 0, 0.2, 1]},
        {"rectangle": [0, 0, float("inf"), 1]},
        {"direction": "serpentine"},
        {"grade": 2.5},
    ],
)
def test_invalid_or_unsupported_annotations_are_rejected(photo, change):
    with pytest.raises(ValueError):
        validate_annotations(
            {"version": 1, "rows": [record(photo, **change)]}, {sha256_file(photo)}
        )


def test_missing_and_duplicate_photo_references_fail(photo):
    row = record(photo)
    with pytest.raises(ValueError, match="unavailable photo"):
        validate_annotations({"version": 1, "rows": [row]}, set())
    with pytest.raises(ValueError, match="duplicate annotation"):
        validate_annotations({"version": 1, "rows": [row, row]}, {sha256_file(photo)})


def test_empty_and_corrupt_collections_do_not_publish_success(tmp_path):
    root, output = tmp_path / "source", tmp_path / "output"
    root.mkdir()
    with pytest.raises(ValueError, match="no supported"):
        execute(root, output, hole_id="H1")
    (root / "broken.jpg").write_bytes(b"not an image")
    with pytest.raises(OSError):
        execute(root, output, hole_id="H1")
    assert not (output / "Core_Photo_Manifest.json").exists()


def test_unlocated_photos_stay_unlocated_and_review_is_portable(photo, tmp_path):
    output = tmp_path / "output"
    source_bytes = photo.read_bytes()
    result = execute(photo.parent, output, hole_id="H1")
    dataset = load_dataset(output / result["normalized_dataset"])
    assert dataset.frame("photos").depth_status.tolist() == ["unassigned"]
    assert dataset.frame("rows").empty
    assert result["depth_referenced_rows"] == 0
    assert result["classification"] == result["spatial_placement"] == "not_run"
    for relative, digest in result["files"].items():
        assert sha256_file(output / relative) == digest
    assert not list(output.glob("*.pdf"))
    assert not list(output.glob("*_Template.csv"))
    published_photos = pd.read_csv(output / "Core_Photos.csv")
    published_sources = pd.read_csv(output / "Core_Sources.csv")
    assert published_photos.photo_id.tolist() == [sha256_file(photo)]
    assert published_sources.relative_path.tolist() == [photo.name]
    assert published_sources.photo_id.tolist() == [sha256_file(photo)]
    assert pd.read_csv(output / "Core_Rows.csv").empty
    assert photo.read_bytes() == source_bytes
    page = (output / "Core_Photo_Review.html").read_text(encoding="utf8")
    assert "Template.csv" not in page and '.pdf"' not in page
    for name in (
        "Core_Photos.csv",
        "Core_Sources.csv",
        "Core_Rows.csv",
        "Core_Interval_Logs.json",
        "Core_Row_Annotations.json",
    ):
        assert f'href="{name}"' in page
        assert name in result["files"]
    assert str(photo.parent) not in page
    assert "previews/" in page
    assert "H1" in page and '"depth_status": "unassigned"' in page
    assert execute(photo.parent, output, hole_id="H1")["cache_reused"]


def test_row_bounds_preserved_without_interpolating_missing_core(photo, tmp_path):
    output = tmp_path / "output"
    annotations = tmp_path / "rows.json"
    row = record(photo, from_m=0, to_m=3.1, direction="top_to_bottom", depth_record="run-log 001")
    annotations.write_text(json.dumps({"version": 1, "rows": [row]}))
    result = execute(photo.parent, output, hole_id="H1", annotations=annotations)
    table = load_dataset(output / result["normalized_dataset"]).frame("rows")
    assert table.from_m.tolist() == [0]
    assert table.to_m.tolist() == [3.1]
    assert table.depth_basis.tolist() == ["recorded interval bounds only"]
    exported = json.loads((output / "Core_Row_Annotations.json").read_text())
    assert exported["rows"][0]["box_id"] == ""
    assert exported["rows"][0]["observation_basis"] == "operator_entry"
    crop = next((output / "rows").glob("*.png"))
    with Image.open(crop) as image:
        assert image.size == (40, 20)
    # A rerun retains entered annotations and field records instead of emptying them.
    legacy_log = output / "Drilling_Run_Log_Template.csv"
    entered_log = output / "Field_Notes.csv"
    for log in (legacy_log, entered_log):
        log.write_text("hole_id,notes\nH1,field record supplied by operator\n")
    photo_bytes = photo.read_bytes()
    repeat = execute(photo.parent, output, hole_id="H1")
    assert repeat["depth_referenced_rows"] == 1
    for log in (legacy_log, entered_log):
        assert log.read_text() == "hole_id,notes\nH1,field record supplied by operator\n"
    assert photo.read_bytes() == photo_bytes


def test_changed_photo_invalidates_its_old_row_annotation(photo, tmp_path):
    output = tmp_path / "output"
    rows = tmp_path / "rows.json"
    rows.write_text(json.dumps({"version": 1, "rows": [record(photo)]}))
    execute(photo.parent, output, hole_id="H1", annotations=rows)
    Image.new("RGB", (40, 20), "green").save(photo)
    with pytest.raises(ValueError, match="unavailable photo"):
        execute(photo.parent, output, hole_id="H1")


def test_wrong_download_provenance_fails_before_publication(photo, tmp_path):
    manifest = tmp_path / "drive.json"
    manifest.write_text(json.dumps({"files": [{"relative_path": photo.name, "sha256": "0" * 64}]}))
    with pytest.raises(ValueError, match="provenance"):
        execute(photo.parent, tmp_path / "output", hole_id="H1", source_manifest=manifest)


def test_input_output_overlap_rejected(photo):
    with pytest.raises(ValueError, match="separate directories"):
        execute(photo.parent, photo.parent / "review", hole_id="H1")


def test_cli_and_script_data_escaping(photo, tmp_path, project):
    hole_id = '</script><script>alert("x")</script>'
    config, _register, work = project
    invocation = tmp_path / "core-photos.json"
    invocation.write_text(
        json.dumps(
            {"inputs": {"photo_root": str(photo.parent)}, "parameters": {"hole_id": hole_id}}
        ),
        encoding="utf8",
    )
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--config",
            str(work / "config/areas/buduunkhad.json"),
            "--workflow",
            "drilling.core-photos",
            "--spec",
            str(invocation),
            "--run-id",
            "core-photo-test",
        ],
    )
    assert result.exit_code == 0, result.output
    output = config.runs_root / "core-photo-test/phases/11/scientific"
    manifest = json.loads((output / "Core_Photo_Manifest.json").read_text(encoding="utf8"))
    assert manifest["unique_photos"] == 1
    page = (output / "Core_Photo_Review.html").read_text(encoding="utf8")
    assert hole_id not in page
    assert "\\u003c/script>" in page
