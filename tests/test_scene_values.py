"""A ground image of a quantity carries its cells' values beside its colours, so the 3-D view can
say the value of the cell under the pointer: written compactly, read back within half a step of
each cell's own value, kept beside the page with the image's picture once the scene keeps its
pictures there, and named in the scene's facts."""

from __future__ import annotations

import base64
import copy
import json
import zlib

import numpy as np
import pytest

from mining_pipeline.core.datasets import scene_transport
from mining_pipeline.core.datasets.scene_transport import read_scene_payload
from mining_pipeline.products import scene_values
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_compose import ground_image
from mining_pipeline.products.scene_values import (
    LARGEST_STEP,
    NO_VALUE,
    read_value_grid,
    value_grid,
    value_summary,
)


def test_values_read_back_within_half_a_step_and_blank_cells_stay_blank():
    rng = np.random.default_rng(7)
    grid = rng.normal(40.0, 300.0, (37, 53))
    grid[3, 4] = np.nan
    record = value_grid(grid, "nT")
    assert record is not None
    assert record["encoding"] == "deflate_uint16" and record["unit"] == "nT"
    assert (record["width"], record["height"]) == (53, 37)
    low, high = np.nanmin(grid), np.nanmax(grid)
    assert record["offset"] == pytest.approx(low)
    assert record["step"] == pytest.approx((high - low) / LARGEST_STEP)
    back = read_value_grid(record)
    assert np.isnan(back[3, 4]) and np.isfinite(back).sum() == grid.size - 1
    assert np.nanmax(np.abs(back - grid)) <= record["step"] / 2 + 1e-9
    # The least and greatest cells are read back exactly at the ends of the steps.
    assert np.nanmin(back) == pytest.approx(low) and np.nanmax(back) == pytest.approx(high)
    steps = np.frombuffer(zlib.decompress(base64.b64decode(record["data"])), "<u2")
    assert steps.reshape(37, 53)[3, 4] == NO_VALUE
    assert steps[steps != NO_VALUE].max() == LARGEST_STEP
    assert value_summary(record) == {
        "unit": "nT",
        "encoding": "deflate_uint16",
        "step": record["step"],
        "minimum": record["offset"],
        "maximum": pytest.approx(high),
    }


def test_a_logarithmic_grid_is_cut_into_steps_of_its_log10():
    """A grid coloured on a logarithmic scale is stored as steps of its log10, so its values read
    back within the same share of themselves across every decade; a value not above zero, which
    a logarithmic scale cannot draw, is blank."""

    rng = np.random.default_rng(3)
    grid = 10 ** rng.uniform(-1.0, 4.0, (20, 30))
    grid[0, 0], grid[0, 1] = 0.0, -5.0
    record = value_grid(grid, "ppm", space="log10")
    assert record is not None and record["space"] == "log10"
    assert record["offset"] == pytest.approx(np.log10(np.nanmin(grid[grid > 0])))
    back = read_value_grid(record)
    assert np.isnan(back[0, 0]) and np.isnan(back[0, 1])
    held = np.isfinite(back)
    relative = np.abs(back[held] / grid[held] - 1)
    assert relative.max() <= 10 ** (record["step"] / 2) - 1 + 1e-9
    summary = value_summary(record)
    assert summary is not None
    assert summary["space"] == "log10" and summary["step_log10"] == record["step"]
    assert summary["minimum"] == pytest.approx(np.nanmin(grid[grid > 0]))
    assert summary["maximum"] == pytest.approx(np.nanmax(grid))
    # A linear grid's record does not name its space, as before.
    linear = value_grid(grid, "ppm")
    assert linear is not None and "space" not in linear
    with pytest.raises(ValueError, match="log10"):
        value_grid(grid, "ppm", space="ln")
    # The transport takes a named space and refuses any other.
    scene_transport._validate_payload(record, "value_grid")
    with pytest.raises(ValueError, match="value grid"):
        scene_transport._validate_payload({**record, "space": "ln"}, "value_grid")


def test_a_grid_of_one_value_and_a_grid_without_any_are_handled():
    record = value_grid(np.full((2, 3), 7.5), "ratio")
    assert record is not None and record["step"] == 0.0
    assert np.array_equal(read_value_grid(record), np.full((2, 3), 7.5))
    assert value_grid(np.full((2, 2), np.nan), "nT") is None
    with pytest.raises(ValueError, match="one band"):
        value_grid(np.zeros((2, 2, 2)), "nT")


def test_values_too_large_for_one_asset_are_not_carried(monkeypatch):
    monkeypatch.setattr(scene_values, "MAX_SCENE_ASSET_PAYLOAD_BYTES", 4200)
    noise = np.random.default_rng(1).uniform(0, 1, (64, 64))
    assert value_grid(noise, "nT") is None
    assert value_grid(noise[:4, :4], "nT") is not None


def test_a_ground_image_of_a_quantity_carries_its_values_and_a_picture_none():
    rgba = np.zeros((2, 3, 4), np.uint8)
    values = np.array([[1.0, 2.0, np.nan], [4.0, 5.0, 6.0]])
    image = ground_image(rgba, (0, 0, 30, 20), values=values, unit="nT")
    assert image["values"]["unit"] == "nT"
    assert np.allclose(read_value_grid(image["values"]), values, equal_nan=True, atol=1e-3)
    assert "values" not in ground_image(rgba, (0, 0, 30, 20), kind=ImageKind.PICTURE)
    with pytest.raises(ValueError, match="one for each of its pixels"):
        ground_image(rgba, (0, 0, 30, 20), values=values.T, unit="nT")


def _scene(values):
    return {
        "epsg": 32649,
        "origin": [0.0, 0.0, 0.0],
        "bounds": {"emin": 0, "emax": 30, "nmin": 0, "nmax": 20, "zmin": -10, "zmax": 10},
        "project": "Values",
        "bodies": [],
        "geology": [],
        "drillholes": [],
        "boundary": [],
        "overlays": [],
        "surface_elevation_m": 0.0,
        "surfaces": [
            {
                "name": "Reduced to the pole (nT)",
                "extent": [0, 0, 30, 20],
                **ground_image(np.zeros((2, 3, 4), np.uint8), (0, 0, 30, 20), values=values, unit="nT"),
            }
        ],
    }  # fmt: skip


def test_values_wait_beside_the_page_with_its_pictures_and_read_back_whole(tmp_path):
    from mining_pipeline.products.scene_assets import write_scene_document

    values = np.array([[1.0, 2.0, np.nan], [4.0, 5.0, 6.0]])
    scene = _scene(values)
    original = copy.deepcopy(scene)
    path = write_scene_document(tmp_path / "scene.html", scene, asset_threshold_bytes=0)
    packed = read_scene_payload(path, hydrate=False)["surfaces"][0]
    assert packed["values"]["scene_asset"]["kind"] == "value_grid"
    assert packed["image"]["scene_asset"]["kind"] == "raster_image"
    assert len(list((tmp_path / "Scene_Assets").glob("*.js"))) == 2
    restored = read_scene_payload(path)["surfaces"][0]
    assert restored["values"] == original["surfaces"][0]["values"]
    # A site publish and a deliverables record take the file with the page.
    dependencies = scene_transport.scene_asset_dependencies(
        read_scene_payload(path, hydrate=False), tmp_path
    )
    assert len(dependencies) == 2
    # A small scene keeps them on the page.
    inline = write_scene_document(tmp_path / "inline" / "scene.html", _scene(values))
    assert read_scene_payload(inline, hydrate=False)["surfaces"][0]["values"]["encoding"] == (
        "deflate_uint16"
    )


@pytest.mark.parametrize(
    "corruption",
    [
        {"encoding": "float32"},
        {"width": 0},
        {"step": float("inf")},
        {"data": "not base64!"},
        {"unit": None},
        {"extra": 1},
    ],
)
def test_a_value_grid_asset_of_the_wrong_shape_is_refused(corruption):
    record = value_grid(np.array([[1.0, 2.0]]), "nT")
    assert record is not None
    with pytest.raises(ValueError, match="value grid"):
        scene_transport._validate_payload({**record, **corruption}, "value_grid")


def test_the_facts_say_which_ground_images_carry_values():
    from mining_pipeline.engine.workflows.interpretation_scene import _ground_images

    rgba = np.zeros((2, 3, 4), np.uint8)
    values = np.arange(6.0).reshape(2, 3)
    drapes = [
        {"name": "RTP", **ground_image(rgba, (0, 0, 30, 20), values=values, unit="nT")},
        {"name": "Geology", **ground_image(rgba, (0, 0, 30, 20), classes=True)},
        {"name": "Natural colour", **ground_image(rgba, (0, 0, 30, 20), kind=ImageKind.PICTURE)},
    ]
    images = _ground_images(drapes)
    assert [image["cursor"] for image in images] == ["value", "class", "image"]
    assert images[0]["values"]["unit"] == "nT" and images[0]["values"]["maximum"] == 5.0
    assert "values" not in images[1] and "values" not in images[2]
    assert json.dumps(images)
