"""Coverage geometry and provenance must be safe to hand to a field crew."""

import json
import zipfile
from xml.etree import ElementTree as ET

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import LineString, MultiPolygon, Point, box

from mining_pipeline.core.magnetics.acquisition import sha256
from mining_pipeline.core.magnetics.coverage import audit_sources, gap_register
from mining_pipeline.products.magnetic_coverage import write_delivery, write_kmz


def test_reference_points_stay_inside_concave_gaps_and_exclude_holes(tmp_path):
    polygon = box(500000, 5100000, 500500, 5100500).difference(
        box(500050, 5100050, 500450, 5100450)
    )
    other = box(500800, 5100000, 501000, 5100400)
    ground = box(500800, 5100000, 500900, 5100400)
    gaps, vertices = gap_register(
        MultiPolygon([polygon, other]),
        crs=32649,
        ground_coverage=ground,
        min_area_m2=0,
        min_width_m=0,
    )
    assert len(gaps) == 2
    for row in gaps.itertuples():
        assert row.geometry.contains(Point(row.easting, row.northing))
    assert "hole" in set(vertices.ring_role)
    assert gaps.ground_coverage_ha.sum() == pytest.approx(4)
    points = gaps.copy()
    points.geometry = gpd.points_from_xy(gaps.easting, gaps.northing, crs=gaps.crs)
    path = tmp_path / "gaps.kmz"
    write_kmz(path, gaps, points)
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("doc.kml"))
    ns = {"k": "http://www.opengis.net/kml/2.2"}
    colour = root.find(".//k:PolyStyle/k:color", ns)
    assert colour is not None and colour.text == "800000ff"
    assert len(root.findall(".//k:Polygon", ns)) == 2
    assert len(root.findall(".//k:innerBoundaryIs", ns)) == 1


def test_small_slivers_remain_in_full_register_but_not_field_list():
    small = box(500000, 5100000, 500010, 5100500)
    large = box(501000, 5100000, 501200, 5100400)
    gaps, _ = gap_register(MultiPolygon([small, large]), crs=32649)
    assert len(gaps) == 2 and gaps.field_gap.sum() == 1
    assert gaps.iloc[0].maximum_empty_width_m == pytest.approx(200, abs=2)
    with pytest.raises(ValueError, match="projected"):
        gap_register(large, crs=4326)


def test_acquisition_audit_rejects_stale_processed_sources_and_resolves_duplicates(tmp_path):
    native = tmp_path / "line.magdata"
    native.write_bytes(b"test acquired survey")
    copy = tmp_path / "copy.magdata"
    copy.write_bytes(native.read_bytes())
    manifest = {
        "sources": [
            {
                "sha256": sha256(native),
                "source_file": native.name,
                "processing_disposition": "RETAINED_FOR_INTERPRETATION",
            }
        ]
    }
    frame = audit_sources(tmp_path, manifest)
    assert len(frame) == 2 and frame.represented_by_hash.all()
    assert (frame.role == "duplicates").sum() == 1
    native.write_bytes(b"new acquisition after processing")
    with pytest.raises(ValueError, match="stale"):
        audit_sources(tmp_path, manifest)


def test_field_delivery_preserves_red_geometry_and_portable_sources(tmp_path):
    gap = box(500000, 5100000, 500400, 5100400)
    gaps, _ = gap_register(gap, crs=32649)
    gaps["qa_only_gps_records"] = 0
    points = gaps.copy()
    points.geometry = gpd.points_from_xy(gaps.easting, gaps.northing, crs=gaps.crs)
    envelope = gpd.GeoDataFrame(
        pd.DataFrame({"geometry": [gap.buffer(100)]}), geometry="geometry", crs=gaps.crs
    )  # ty: ignore[no-matching-overload]
    empty = envelope.iloc[:0]
    frames = {
        "flight_gap": gaps,
        "gap_reference_point": points,
        "survey_envelope": envelope,
        "airborne_coverage": empty,
        "accepted_flight_line": empty,
        "ground_survey_line": empty,
        "ground_only_in_airborne_gap": empty,
        "qa_only_acquisition_point": empty,
    }
    meta = {
        "project": "Synthetic survey",
        "epsg": 32649,
        "source_dates": ["2026.09.20"],
        "field_gap_polygons": 1,
        "airborne_gap_km2": 0.16,
        "source_hashes_verified": 1,
        "source_counts": {"survey": 1},
        "duplicates": 0,
        "airborne_qa_only_files": [],
        "airborne_buffer_m": 35,
        "min_field_area_m2": 2500,
        "min_field_width_m": 20,
        "notes": [],
    }
    write_delivery(tmp_path, frames, meta)
    actual = gpd.read_file(tmp_path / "MagArrow_Flight_Gaps.gpkg", layer="flight_gap")
    assert actual.geometry.iloc[0].equals(gap)
    with zipfile.ZipFile(tmp_path / "MagArrow_Flight_Gaps.qgz") as archive:
        xml = ET.fromstring(archive.read(next(p for p in archive.namelist() if p.endswith(".qgs"))))
    sources = [x.text for x in xml.findall(".//maplayer/datasource")]
    assert sources and all(
        p is not None and ":" not in p and not p.startswith("/") for p in sources
    )
    html = (tmp_path / "MagArrow_Flight_Gaps.html").read_text(encoding="utf-8")
    assert "fill:#ff0000" in html and "Latitude, longitude" in html
    geojson = json.loads((tmp_path / "MagArrow_Flight_Gaps.geojson").read_text())
    assert geojson["features"][0]["geometry"]["coordinates"][0][0][0] < 180


def test_registered_coverage_workflow_retains_scientific_gaps_and_source_hashes(tmp_path):
    from mining_pipeline.engine.workflows.magnetic_coverage import execute

    source_root = tmp_path / "sources"
    source_root.mkdir()
    source = source_root / "line.magdata"
    source.write_bytes(b"Frozen acquisition bytes; coverage assessment does not decode readings.")
    source_hash = sha256(source)
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    package = campaign / "Test_Campaign_Data.gpkg"
    covered = box(500000, 5100000, 500100, 5100100)
    gap = box(500100, 5100000, 500200, 5100100)
    for layer, data, geometries in (
        ("flight_lines", {"line_id": ["L1"]}, [LineString([(500050, 5100000), (500050, 5100100)])]),
        ("survey_coverage", {"scope": ["airborne"]}, [covered]),
        ("coverage_gaps", {"gap_type": ["unsurveyed_between_flight_blocks"]}, [gap]),
    ):
        gpd.GeoDataFrame(data, geometry=geometries, crs=32649).to_file(  # ty: ignore[no-matching-overload]
            package, layer=layer, driver="GPKG"
        )
    (campaign / "Test_Campaign_Manifest.json").write_text(
        json.dumps(
            {
                "project": "Analytical coverage fixture",
                "generated_at": "2026-09-20T00:00:00Z",
                "sources": [{"source_file": source.name, "sha256": source_hash}],
                "settings": {"line_buffer_m": 35},
                "metrics": {"observations_10hz": 20},
            }
        ),
        encoding="utf8",
    )
    output = tmp_path / "delivery"

    metadata = execute(campaign, source_root, output)

    delivered = gpd.read_file(output / "MagArrow_Flight_Gaps.gpkg", layer="flight_gap")
    assert delivered.crs.to_epsg() == 32649
    assert delivered.geometry.iloc[0].equals(gap)
    assert metadata["source_hashes_verified"] == 1
    assert metadata["airborne_gap_km2"] == pytest.approx(gap.area / 1e6)
    assert metadata["external_delivery_used"] is False
    assert sha256(source) == source_hash
    audit = pd.read_csv(output / "Source_Audit.csv")
    assert audit.sha256.tolist() == [source_hash]
