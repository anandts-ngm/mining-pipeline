"""The rock-chip targeting report."""

from __future__ import annotations

import math
import re
import zlib

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point, Polygon

from mining_pipeline.products import targeting_report as tr

EPSG = 32646
LEFT, TOP = 450_000.0, 5_100_000.0


def _targets(path, n=3):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "rank": list(range(1, n + 1)),
            "easting": [LEFT + 100 * i for i in range(n)],
            "northing": [TOP - 100 * i for i in range(n)],
            "area_m2": [10_000.0] * n,
            "lines_agreeing": [2] * n,
            "lines_available": [2] * n,
            "nearest_sample_m": [80.0] * n,
            "nearest_sample_id": [f"S{i}" for i in range(n)],
            "nearest_sample_elements": ["Cu 3,020, Au 0.4"] * n,
            "already_sampled": [False] * n,
        },
        geometry=[Point(LEFT + 100 * i, TOP - 100 * i) for i in range(n)],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, layer="rock_chip_target", driver="GPKG")
    return path


def _samples(path, n=6):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"sample_id": [f"S{i}" for i in range(n)], "anomalous_count": [i % 2 for i in range(n)]},
        geometry=[Point(LEFT + 60 * i, TOP - 60 * i) for i in range(n)],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, layer="sample_element_point", driver="GPKG")
    return path


def _bodies(path):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"level": [0.01]},
        geometry=[
            Polygon([(LEFT, TOP - 300), (LEFT + 300, TOP - 300), (LEFT + 300, TOP), (LEFT, TOP)])
        ],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, layer="magnetic_body", driver="GPKG")
    return path


def _streams(path):
    raw = path.read_bytes()
    out = []
    for chunk in re.findall(rb"stream\r?\n(.*?)endstream", raw, re.S):
        try:
            out.append(zlib.decompress(chunk).decode("latin-1"))
        except Exception:  # noqa: BLE001 - an uncompressed stream reads directly
            out.append(chunk.decode("latin-1"))
    return out


def _report(tmp_path, **overrides):
    kwargs = {
        "targets": _targets(tmp_path / "targets.gpkg"),
        "sample_points": _samples(tmp_path / "samples.gpkg"),
        "magnetic_bodies": _bodies(tmp_path / "bodies.gpkg"),
    }
    kwargs.update(overrides)
    return tr.write_targeting_report(
        tmp_path / "out" / "report.pdf",
        project_name="Test Licence",
        run_id="test-run",
        crs_label=f"EPSG:{EPSG}",
        **kwargs,
    )


def test_each_evidence_line_gets_its_own_page_before_the_markers(tmp_path):
    """Showing only the fused markers invites the reader to take the coincidence on trust."""

    report = _report(tmp_path)
    assert report.pages == 5
    assert report.targets == 3

    streams = _streams(report.path)
    titles = [re.search(r"\((.*?)\) Tj", page) for page in streams]
    headings = [match.group(1) for match in titles if match]
    assert "laboratory geochemistry" in headings[0]
    assert "magnetic vector inversion" in headings[1]
    assert "ferric-oxide staining" in headings[2]
    assert "where to sample" in headings[3]
    assert "target schedule" in headings[4]


def test_a_boundary_in_degrees_is_reprojected_rather_than_drawn_off_the_map(tmp_path):
    """A licence exported through Google Earth arrives in EPSG:4326.

    Drawn as-is on a metre grid it lands within a degree of the origin, which on a clipped map
    is indistinguishable from a layer that was never drawn at all.
    """

    path = tmp_path / "boundary.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["XV-022905"]},
        geometry=[LineString([(92.2, 46.0), (92.6, 46.0), (92.6, 46.3), (92.2, 46.0)])],
        crs="EPSG:4326",
    ).to_file(path, layer="licence", driver="GPKG")

    frame = tr._read(path, "licence", target_epsg=EPSG)
    assert frame is not None
    xmin, ymin, _xmax, _ymax = frame.total_bounds
    assert xmin > 100_000, "boundary should be in metres after reprojection"
    assert ymin > 1_000_000


def test_a_declared_projected_crs_is_honored_even_near_its_origin(tmp_path):
    path = tmp_path / "projected.gpkg"
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["XV-022905"]},
        geometry=[LineString([(92.2, 46.0), (92.6, 46.0), (92.6, 46.3), (92.2, 46.0)])],
        crs=f"EPSG:{EPSG}",
    )
    frame.to_file(path, layer="licence", driver="GPKG")

    read = tr._read(path, "licence", target_epsg=EPSG)
    assert read is not None
    assert read.crs.to_epsg() == EPSG
    assert list(read.geometry.iloc[0].coords) == [
        (92.2, 46.0),
        (92.6, 46.0),
        (92.6, 46.3),
        (92.2, 46.0),
    ]


def test_near_origin_projected_coordinates_use_the_declared_transform(tmp_path):
    path = tmp_path / "mercator.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["position"]}, geometry=[Point(100, 10)], crs=3857
    ).to_file(path, layer="position", driver="GPKG")

    read = tr._read(path, "position", target_epsg=4326)
    assert read is not None
    point = read.geometry.iloc[0]
    assert point.x == pytest.approx(math.degrees(100 / 6_378_137), abs=1e-12)
    assert point.y == pytest.approx(math.degrees(math.atan(math.sinh(10 / 6_378_137))), abs=1e-12)


def test_a_layer_without_source_crs_is_unavailable_for_a_projected_report(tmp_path):
    path = tmp_path / "unknown.shp"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["unlocated"]}, geometry=[Point(92.2, 46.0)]
    ).to_file(path)

    assert gpd.read_file(path).crs is None
    assert tr._read(path, target_epsg=EPSG) is None


def test_the_schedule_carries_the_elements_found_near_each_marker(tmp_path):
    """A marker is only actionable beside what the nearest assay actually found."""

    report = _report(tmp_path)
    schedule = _streams(report.path)[4]
    assert "Cu 3,020" in schedule
    assert "Elements found nearby" in schedule
    # Coverage is stated, not implied: agreeing lines over lines that could speak.
    assert "2/2" in schedule


def test_a_report_with_no_readable_evidence_is_refused(tmp_path):
    with pytest.raises(ValueError, match="nothing to report"):
        tr.write_targeting_report(
            tmp_path / "out" / "empty.pdf",
            project_name="Empty",
            run_id="r",
            crs_label=f"EPSG:{EPSG}",
        )


def test_missing_layers_are_reported_and_the_rest_still_draws(tmp_path):
    report = _report(tmp_path, ferric_anomalies=None)
    assert any("ferric" in note for note in report.notes)
    assert report.pages == 5
