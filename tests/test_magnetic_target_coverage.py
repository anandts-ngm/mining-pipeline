from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import LineString, Point, Polygon, box

from mining_pipeline.core.magnetics.contracts import CampaignResult, MagneticCampaignError
from mining_pipeline.engine.workflows import magnetics


def _targets(geometry=None, *, crs="EPSG:32649"):
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"target_id": ["T1"]},
        geometry=[box(500_000, 5_500_000, 501_000, 5_501_000) if geometry is None else geometry],
        crs=crs,
    )


def _coverage(*geometries, crs="EPSG:32649"):
    return gpd.GeoDataFrame(geometry=list(geometries), crs=crs)  # ty: ignore[no-matching-overload]


@pytest.mark.parametrize(
    ("footprint", "fraction"),
    [
        (box(502_000, 5_500_000, 503_000, 5_501_000), 0.0),
        (box(501_000, 5_501_000, 502_000, 5_502_000), 0.0),
        (box(501_000, 5_500_000, 502_000, 5_501_000), 0.0),
        (box(500_999, 5_500_000, 502_000, 5_501_000), 0.001),
        (box(500_500, 5_500_000, 502_000, 5_501_000), 0.5),
        (box(500_000, 5_500_000, 501_000, 5_501_000), 1.0),
    ],
    ids=["disjoint", "point_touch", "edge_touch", "sliver", "half", "full"],
)
def test_geometric_overlap_never_certifies_general_geophysics_completion(footprint, fraction):
    coverage = magnetics._covered(
        magnetics._target_coverage_evidence(_targets(), _coverage(footprint), True)
    )
    readiness = pd.DataFrame({"target_id": ["T1"], "geophysics_complete": ["PENDING"]})
    campaign = cast(
        CampaignResult, SimpleNamespace(target_coverage=coverage, target_coverage_evidence={})
    )

    result = magnetics.apply_readiness_coverage(readiness, campaign)

    assert result["geophysics_complete"].tolist() == ["PENDING"]
    assert readiness["geophysics_complete"].tolist() == ["PENDING"]
    assert coverage == {"T1": fraction > 0}
    evidence = magnetics._target_coverage_evidence(_targets(), _coverage(footprint), True)["T1"]
    assert evidence["coverage_fraction"] == pytest.approx(fraction)
    assert evidence["overlap_area_m2"] == pytest.approx(fraction * 1_000_000)


@pytest.mark.parametrize("production", [True, False])
def test_fraction_union_holes_and_acceptance_are_separate(production):
    target = _targets()
    footprint = target.geometry.iloc[0].difference(box(500_250, 5_500_250, 500_750, 5_500_750))
    coverage = _coverage(footprint, footprint)

    evidence = magnetics._target_coverage_evidence(target, coverage, production)["T1"]

    assert evidence["target_area_m2"] == pytest.approx(1_000_000)
    assert evidence["overlap_area_m2"] == pytest.approx(750_000)
    assert evidence["coverage_fraction"] == pytest.approx(0.75)
    assert evidence["processing_production"] is production
    assert evidence["interpreted_coverage"] is production
    assert evidence["area_crs"] == "EPSG:32649"
    assert isinstance(evidence["support_basis"], str) and "geometric" in evidence["support_basis"]


def test_declared_geographic_targets_reproject_to_coverage_metric_crs():
    geographic_targets = _targets().to_crs(4326)
    footprint = box(500_000, 5_500_000, 500_500, 5_501_000)
    evidence = magnetics._target_coverage_evidence(geographic_targets, _coverage(footprint), True)
    assert evidence["T1"]["coverage_fraction"] == pytest.approx(0.5, abs=1e-10)
    assert evidence["T1"]["target_area_m2"] == pytest.approx(1_000_000, abs=1e-5)


@pytest.mark.parametrize("crs", [None, "EPSG:4326", "EPSG:2263"])
def test_coverage_requires_declared_projected_metre_crs(crs):
    coverage = _coverage(box(0, 0, 1000, 1000), crs=crs)
    with pytest.raises(MagneticCampaignError, match="projected CRS in metres"):
        magnetics._target_coverage_evidence(_targets(), coverage, True)


def test_target_crs_cannot_be_invented():
    with pytest.raises(MagneticCampaignError, match="declared CRS"):
        magnetics._target_coverage_evidence(_targets(crs=None), _coverage(box(0, 0, 1, 1)), True)


@pytest.mark.parametrize(
    "geometry",
    [
        Point(500_500, 5_500_500),
        LineString([(500_000, 5_500_000), (501_000, 5_501_000)]),
        Polygon(),
        Polygon([(0, 0), (1, 1), (1, 0), (0, 1)]),
    ],
    ids=["point", "line", "empty", "self_intersection"],
)
@pytest.mark.parametrize("invalid_side", ["target", "coverage"])
def test_invalid_area_geometry_fails_explicitly(geometry, invalid_side):
    targets = _targets(geometry) if invalid_side == "target" else _targets()
    coverage = _coverage(geometry if invalid_side == "coverage" else targets.geometry.iloc[0])
    with pytest.raises(MagneticCampaignError, match="valid nonempty polygons"):
        magnetics._target_coverage_evidence(targets, coverage, True)


def test_empty_declared_coverage_is_measured_zero_not_missing():
    evidence = magnetics._target_coverage_evidence(_targets(), _coverage(), False)["T1"]
    assert evidence["overlap_area_m2"] == 0
    assert evidence["coverage_fraction"] == 0
    assert evidence["interpreted_coverage"] is False


@pytest.mark.parametrize("ids", [["T1", "T1"], [1, "1"], [None, "T1"], [" ", "T1"]])
def test_ambiguous_target_identifiers_do_not_overwrite_evidence(ids):
    targets = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"target_id": ids}, geometry=[box(0, 0, 10, 10)] * 2, crs="EPSG:32649"
    )
    with pytest.raises(MagneticCampaignError, match="unique nonempty target_id"):
        magnetics._target_coverage_evidence(targets, _coverage(box(0, 0, 10, 10)), True)


def test_target_hole_is_not_counted_in_the_denominator():
    target = _targets().geometry.iloc[0].difference(box(500_250, 5_500_250, 500_750, 5_500_750))
    evidence = magnetics._target_coverage_evidence(
        _targets(target), _coverage(box(500_000, 5_500_000, 500_500, 5_501_000)), True
    )["T1"]
    assert evidence["target_area_m2"] == 750_000
    assert evidence["overlap_area_m2"] == 375_000
    assert evidence["coverage_fraction"] == 0.5


def test_readiness_preserves_existing_completion_and_adds_separate_magnetic_evidence():
    evidence = magnetics._target_coverage_evidence(
        _targets(), _coverage(box(500_000, 5_500_000, 500_500, 5_501_000)), False
    )
    campaign = cast(
        CampaignResult,
        SimpleNamespace(target_coverage={"T1": False}, target_coverage_evidence=evidence),
    )
    readiness = pd.DataFrame(
        {"target_id": ["T1", "unmeasured"], "geophysics_complete": ["PASS", "PENDING"]},
        index=[7, 2],
    )

    result = magnetics.apply_readiness_coverage(readiness, campaign)

    assert result["geophysics_complete"].tolist() == ["PASS", "PENDING"]
    assert result.loc[7, "magnetic_coverage_fraction"] == 0.5
    assert result.loc[7, "magnetic_processing_production"] is False
    assert result.loc[7, "magnetic_interpreted_coverage"] is False
    assert result.loc[7, "magnetic_area_crs"] == "EPSG:32649"
    assert pd.isna(result.loc[2, "magnetic_coverage_fraction"])
    assert "magnetic_coverage_fraction" not in readiness
