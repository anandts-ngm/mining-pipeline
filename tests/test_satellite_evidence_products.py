"""Screened pixels reach declared target merit without treating unknowns or copies as evidence."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from shapely.geometry import box

from mining_pipeline.core.interpretation.target_integration import remote_support_score
from mining_pipeline.core.remote_sensing import evidence_products as evidence
from tests.helpers.satellite import screening_rule as _rule
from tests.helpers.satellite import spectral_feature as _product


def test_clear_aoi_pixels_create_traceable_hypotheses_and_one_family_merit(tmp_path):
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
    merit, basis = remote_support_score(frame, policies=policies, mineral_system="skarn")
    assert merit == 4 and "heuristic" in basis and "not a calibrated" in basis
    doubled = gpd.GeoDataFrame(
        pd.concat([frame, frame], ignore_index=True), geometry="geometry", crs=frame.crs
    )  # ty: ignore[no-matching-overload]
    assert remote_support_score(doubled, policies=policies, mineral_system="skarn")[0] == merit
    assert remote_support_score(frame, policies=policies, mineral_system="porphyry")[0] == 0
    assert remote_support_score(frame, policies=policies)[0] == 0
    assert remote_support_score(frame)[0] == 0
    declaration = result["phase_evidence_products"][0]
    assert declaration.eligible_phases == ("03", "04")
    assert {mode.value for mode in declaration.eligible_modes} == {
        "support-evidence",
        "legacy-comparator",
    }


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
    assert remote_support_score(frame, policies=policies, mineral_system="skarn")[0] == 0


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


def test_several_rules_from_one_acquisition_cannot_multiply_remote_merit(tmp_path):
    record = _product(tmp_path)
    rules = [_rule(id="weaker", score_fraction=0.5), _rule(id="stronger", score_fraction=0.8)]
    result = evidence.generate_support([record], rules, tmp_path, target_epsg=32649)
    frame, policies = evidence.load_support(Path(result["manifest"]), target_epsg=32649)
    assert frame.qualification_id.nunique() == 2
    score, basis = remote_support_score(frame, policies=policies, mineral_system="skarn")
    assert score == 4
    assert "stronger" in basis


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
