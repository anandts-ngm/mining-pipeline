"""Screened pixels become traceable hypotheses without treating unknowns as evidence."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import evidence_products as evidence
from tests.helpers.satellite import screening_rule as _rule
from tests.helpers.satellite import spectral_feature as _product


def test_clear_aoi_pixels_create_traceable_hypotheses(tmp_path):
    record = _product(tmp_path)
    aoi = gpd.GeoDataFrame(geometry=[box(0, 0, 50, 100)], crs=32649)  # ty: ignore[no-matching-overload]
    result = evidence.generate_support([record], [_rule()], tmp_path, target_epsg=32649, aoi=aoi)
    frame, policies = evidence.load_support(Path(result["manifest"]), target_epsg=32649)
    assert len(frame) == 1 and frame.geometry.area.sum() == 2500
    assert frame.geometry.iloc[0].equals(box(0, 50, 50, 100))
    counts = result["facts"]["rules"][0]["coverage"]
    assert counts == {"aoi_grid_pixels": 2, "valid_pixels": 2, "selected_pixels": 1, "polygons": 1}
    with rasterio.open(tmp_path / "Satellite_Screen_surface_hypothesis.tif") as mask:
        np.testing.assert_array_equal(mask.read(1), [[2, 0], [1, 0]])
    assert set(frame.qualification_id) <= set(policies)


@pytest.mark.parametrize(
    ("screened", "quantity", "rule", "message"),
    [
        (False, "spectral_index", _rule(), "pixel-quality"),
        (True, "surface_reflectance", _rule(), "screening quantity"),
        (True, "spectral_index", _rule(unit="ppm"), "unit differs"),
        (True, "spectral_index", _rule(mineral_systems=["*"]), "specific mineral"),
    ],
)
def test_unqualified_or_mismatched_quantities_never_promote(
    tmp_path, screened, quantity, rule, message
):
    record = _product(tmp_path, screened=screened, quantity=quantity)
    with pytest.raises(ValueError, match=message):
        evidence.generate_support([record], [rule], tmp_path, target_epsg=32649)


@pytest.mark.parametrize("changed", ["geometry", "rule", "raster", "mask"])
def test_source_rule_geometry_and_mask_changes_invalidate_support(tmp_path, changed):
    record = _product(tmp_path)
    result = evidence.generate_support([record], [_rule()], tmp_path, target_epsg=32649)
    manifest = Path(result["manifest"])
    if changed == "rule":
        doc = json.loads(manifest.read_text())
        doc["rules"][0]["rule"]["score_fraction"] = 1.0
        manifest.write_text(json.dumps(doc))
    else:
        path = {
            "geometry": Path(result["path"]),
            "raster": Path(record["path"]),
            "mask": tmp_path / "Satellite_Screen_surface_hypothesis.tif",
        }[changed]
        path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="identity"):
        evidence.load_support(manifest, target_epsg=32649)


def test_component_area_is_independent_of_processing_window_boundaries(tmp_path):
    values = np.ones((2, 300), dtype="float32")
    record = _product(tmp_path, values=values)
    result = evidence.generate_support(
        [record], [_rule(min_area_m2=1_400_000.0)], tmp_path, target_epsg=32649
    )
    frame, _ = evidence.load_support(Path(result["manifest"]), target_epsg=32649)
    assert len(frame) == 1
    assert frame.geometry.area.sum() == 1_500_000


def test_all_masked_pixels_remain_unknown_and_produce_no_positive_hypothesis(tmp_path):
    record = _product(tmp_path, values=np.full((2, 2), -9999, dtype="float32"))
    result = evidence.generate_support([record], [_rule()], tmp_path, target_epsg=32649)
    frame, policies = evidence.load_support(Path(result["manifest"]), target_epsg=32649)
    assert frame.empty and policies
    assert result["facts"]["rules"][0]["coverage"]["valid_pixels"] == 0


def test_declared_uncertainty_ceiling_masks_unresolved_pixels_without_changing_the_threshold(
    tmp_path,
):
    record = _product(tmp_path, uncertainty_values=[[0.01, -9999], [0.02, 0.6]])
    result = evidence.generate_support(
        [record], [_rule(max_uncertainty=0.1)], tmp_path, target_epsg=32649
    )
    frame, _policies = evidence.load_support(Path(result["manifest"]), target_epsg=32649)
    assert frame.geometry.area.sum() == 2500
    assert result["facts"]["rules"][0]["coverage"]["valid_pixels"] == 2
    with rasterio.open(tmp_path / "Satellite_Screen_surface_hypothesis.tif") as mask:
        np.testing.assert_array_equal(mask.read(1), [[2, 0], [1, 0]])


def test_scene_selector_binds_exact_date_when_product_names_repeat(tmp_path):
    first = dict(
        _product(tmp_path / "first", values=np.zeros((2, 2), dtype="float32")),
        scene_id="2025-06-01",
    )
    second = dict(
        _product(tmp_path / "second", values=np.ones((2, 2), dtype="float32")),
        scene_id="2025-07-01",
    )
    result = evidence.generate_support(
        [first, second], [_rule(scene_id="2025-07-01")], tmp_path, target_epsg=32649
    )
    frame, policies = evidence.load_support(Path(result["manifest"]), target_epsg=32649)
    assert frame.geometry.area.sum() == 10000
    assert frame.scene_id.tolist() == ["2025-07-01"]
    policy = next(iter(policies.values()))
    assert policy["rule"]["scene_id"] == policy["source"]["scene_id"] == "2025-07-01"
    assert policy["product_sha256"] == second["sha256"]


@pytest.mark.parametrize("scene_id", [None, "missing-date"])
def test_missing_or_ambiguous_scene_selection_cannot_pick_an_arbitrary_date(tmp_path, scene_id):
    first = dict(_product(tmp_path / "first"), scene_id="first")
    second = dict(_product(tmp_path / "second"), scene_id="second")
    with pytest.raises(ValueError, match="scene_id with product_name"):
        evidence.generate_support(
            [first, second], [_rule(scene_id=scene_id)], tmp_path, target_epsg=32649
        )


def test_changed_scene_attribution_cannot_reuse_a_valid_qualification_hash(tmp_path):
    from mining_pipeline.core.datasets.fingerprints import sha256_value

    source = dict(_product(tmp_path / "data"), scene_id="selected-date")
    result = evidence.generate_support(
        [source], [_rule(scene_id="selected-date")], tmp_path, target_epsg=32649
    )
    path = Path(result["manifest"])
    document = json.loads(path.read_text(encoding="utf8"))
    document["rules"][0]["source"]["scene_id"] = "another-date"
    document["fingerprint"] = sha256_value(
        {key: value for key, value in document.items() if key != "fingerprint"}
    )
    path.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(ValueError, match="scene selector disagrees"):
        evidence.load_support(path, target_epsg=32649)


def _emit_minerals(tmp_path):
    from mining_pipeline.core.remote_sensing import hyperspectral
    from tests.test_hyperspectral import _emit, _h5

    (tmp_path / "raw").mkdir()
    source = _emit(tmp_path / "raw" / "minerals.nc", reflectance=False)
    with _h5().File(source, "a") as file:
        file["quality"] = np.zeros((2, 2), dtype="int16")
        file["mineral_metadata/group"] = [1, 1, 2]
    result = hyperspectral.process_scene(
        {
            "sensor": "EMIT",
            "product": "L2B",
            "source": source.name,
            "quality": {"source": source.name, "dataset": "quality"},
        },
        tmp_path / "run",
        base=tmp_path / "raw",
    )
    return next(row for row in result["products"] if row["name"] == "EMIT_group_1_mineral_id")


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (0.0, "not a class of the provider's legend"),
        (7.0, "not a class of the provider's legend"),
        (3.0, "group 2"),
    ],
)
def test_a_code_the_provider_legend_does_not_hold_for_the_group_is_never_support(
    tmp_path, code, message
):
    """SAT-13: EMIT writes code 0 where it fitted no feature, and that code is in no legend; a
    rule listing it selected tens of thousands of featureless pixels as support. A code must be
    a class of the product's own group in the provider's legend."""

    record = _emit_minerals(tmp_path)
    rule = _rule(product_name=record["name"], operator="in", values=[code], unit="class_code")
    del rule["threshold"]
    run = tmp_path / "run"
    with pytest.raises(ValueError, match=message):
        evidence.generate_support([record], [rule], run, target_epsg=32649)
    rule["values"] = [2.0]
    result = evidence.generate_support([record], [rule], run, target_epsg=32649)
    assert result["facts"]["rules"][0]["coverage"]["selected_pixels"] == 1
