from __future__ import annotations

from pathlib import Path

import geopandas as gpd
from shapely.geometry import Point, Polygon, box

from mining_pipeline.core.interpretation import field_deliveries


def _write(path, geometries, **columns):
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        columns, geometry=geometries, crs="EPSG:32647"
    )
    frame.to_file(path)


def test_contractor_field_delivery_is_repaired_clipped_and_routed(tmp_path):
    _write(
        tmp_path / "WM_DSH_InterpretedLithology_2025.shp",
        [box(-2, 1, 5, 5)],
        Lithology=["Basalt"],
    )
    _write(
        tmp_path / "WM_DSH_OutcropMineralisation_2025.shp",
        [Point(2, 2), Point(20, 20)],
        Mineral=["Malachite", "Magnetite"],
    )
    _write(
        tmp_path / "WM_DSH_InterpretedAlteration_2025.shp",
        [Polygon([(1, 1), (4, 4), (1, 4), (4, 1), (1, 1)])],
        Alteration=["Silica"],
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(0, 0, 10, 10)], crs="EPSG:32647"
    )

    layers = field_deliveries.read_field_delivery(
        tmp_path,
        target_epsg=32647,
        boundary=boundary,
    )
    by_role = {layer.evidence_role: layer for layer in layers}

    geology = by_role["geology_units_50k_polygon"]
    assert geology.retained_features == 1
    assert geology.clipped_features == 1
    assert geology.frame.total_bounds.tolist() == [0.0, 1.0, 5.0, 5.0]
    occurrences = by_role["mineral_occurrences_point"]
    assert occurrences.source_features == 2
    assert occurrences.retained_features == 1
    alteration = by_role["mapped_alteration_polygon"]
    assert alteration.invalid_geometries == 1
    assert alteration.retained_features == 1


def test_geochemical_contour_identity_is_read_from_filename():
    path = Path("WM_DSH_Au_100ppb.shp")

    assert field_deliveries.evidence_role(path) == "mapped_geochemical_anomaly_polygon"
    assert field_deliveries.geochemical_identity(path) == ("Au", 100.0, "ppb")
