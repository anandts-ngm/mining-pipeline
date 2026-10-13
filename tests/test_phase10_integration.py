from __future__ import annotations

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point, Polygon

from mining_pipeline.core.interpretation import target_integration
from mining_pipeline.phases.phase10_integration import Phase10Integration


def _prospects() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "candidate_id": "BUD-PSP-0001",
                "rank": 1,
                "max_score": 90.0,
                "score_geology": 0.0,
                "score_structure": 0.0,
                "score_geochem": 0.0,
                "score_rs": 15.0,
                "score_occurrence": 0.0,
                "score_access": 0.0,
                "score_confidence": 0.0,
                "geometry": Polygon([(0, 0), (20, 0), (20, 10), (0, 10)]),
            }
        ],
        geometry="geometry",
        crs="EPSG:32647",
    )


def test_final_targets_are_clipped_to_the_licence_before_scoring():
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"geometry": [Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])]},
        geometry="geometry",
        crs="EPSG:32647",
    )

    clipped, _ = target_integration.clip_targets_to_boundary(_prospects(), boundary)

    assert len(clipped) == 1
    assert clipped.geometry.covered_by(boundary.geometry.iloc[0]).all()
    assert 99.9 < clipped.geometry.area.iloc[0] < 100.0


def test_skewed_target_clip_is_topologically_inside_the_licence():
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[
            Polygon(
                [
                    (322_000.123456, 5_090_000.111111),
                    (324_000.987654, 5_090_500.333333),
                    (323_500.222222, 5_093_000.777777),
                    (321_500.444444, 5_092_500.555555),
                ]
            )
        ],
        crs="EPSG:32647",
    )
    prospect = _prospects().copy()
    prospect.geometry = [Point(322_700, 5_091_400).buffer(1_500, quad_segs=64)]

    clipped, boundary_union = target_integration.clip_targets_to_boundary(prospect, boundary)

    assert clipped.geometry.covered_by(boundary_union).all()
    assert (
        clipped.geometry.map(lambda geometry: geometry.difference(boundary_union).area).sum() == 0
    )


def test_support_only_remote_sensing_never_becomes_target_points():
    phase = Phase10Integration()
    evidence = {
        "soil": None,
        "rock": None,
        "observations": None,
        "corridors": None,
        "drone_structures": None,
    }

    scored = phase._score(_prospects(), evidence).iloc[0]

    assert scored["remote_sensing_score"] == 0.0
    assert scored["evidence_count"] == 0
    assert "trench_candidate_inside" not in scored


def test_target_source_traceability_requires_matching_evidence():
    target = pd.Series(
        {
            "samples_inside": 1,
            "assayed_samples_inside": 0,
            "best_soil_class": None,
            "drone_structure_lines": 0,
            "mineralized_observations": 0,
            "alteration_observations": 0,
            "geology_units_inside": 0,
            "structure_features_inside": 0,
            "regional_occurrences_inside": 0,
            "tmi_support_points": 0,
            "ddip_support_cells": 12,
        }
    )

    assert target_integration.source_supports_target({"support_kind": "rock_sample"}, target)
    assert not target_integration.source_supports_target({"support_kind": "rock_assay"}, target)
    assert not target_integration.source_supports_target({"support_kind": "soil"}, target)
    assert target_integration.source_supports_target(
        {"support_kind": "geophysics_non_scoring"}, target
    )
    assert target_integration.source_supports_target({"support_kind": "global"}, target)


def test_assayed_traceability_turns_on_only_for_a_real_assay_row():
    target = pd.Series({"samples_inside": 1, "assayed_samples_inside": 1})

    assert target_integration.source_supports_target({"support_kind": "rock_assay"}, target)
