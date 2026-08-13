"""Phase-02 vector products: hydrology (whitebox) + lineament draft (scikit-image).

The development environment exercises the scikit-image path. The skip preserves support for
minimal runtime environments, while the degradation paths remain environment-independent.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core import hydrology, lineaments
from mining_pipeline.core.gates import GateStatus
from mining_pipeline.core.hydrology import HydrologyParams
from mining_pipeline.core.lineaments import LineamentError, extract_lineaments
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit
from mining_pipeline.phases.phase02_remote_sensing import Phase02RemoteSensing


def _write_raster(path, arr, *, res=12.5, epsg=32647, nodata=None):
    profile = {
        "driver": "GTiff",
        "height": arr.shape[0],
        "width": arr.shape[1],
        "count": 1,
        "dtype": arr.dtype.name,
        "crs": f"EPSG:{epsg}",
        "transform": from_origin(300000, 5100000, res, res),
    }
    if nodata is not None:
        profile["nodata"] = nodata
    with rasterio.open(path, "w", **profile) as ds:
        ds.write(arr, 1)
    return path


def _skimage_missing() -> bool:
    try:
        import_module("skimage")
        return False
    except ImportError:
        return True


@pytest.mark.skipif(_skimage_missing(), reason="scikit-image not installed")
def test_extract_lineaments_finds_straight_feature(tmp_path):
    # two azimuth hillshades sharing a strong straight diagonal band
    # the dark band must exceed the 2% percentile-stretch tail to survive normalization
    base = np.full((200, 200), 128, dtype="uint8")
    rr, cc = np.mgrid[0:200, 0:200]
    band = np.abs(rr - cc) < 6
    a = base.copy()
    a[band] = 20
    b = base.copy()
    b[band] = 30
    paths = [
        _write_raster(tmp_path / "hs_az315.tif", a),
        _write_raster(tmp_path / "hs_az045.tif", b),
    ]
    gdf = extract_lineaments(paths)
    assert len(gdf) >= 1
    row = gdf.iloc[0]
    assert row["length_m"] >= 500.0
    assert 0.0 <= row["azimuth_deg"] < 180.0
    assert "Machine draft" in row["validation_status"]
    assert gdf.crs is not None and gdf.crs.to_epsg() == 32647


def test_extract_lineaments_requires_two_hillshades(tmp_path):
    p = _write_raster(tmp_path / "hs.tif", np.full((50, 50), 100, dtype="uint8"))
    with pytest.raises(LineamentError):
        extract_lineaments([p])


@pytest.mark.skipif(hydrology.find_whitebox() is None, reason="whitebox not installed")
def test_build_hydrology_valley_dem(tmp_path):
    # a V-valley draining down-rows: streams along the valley, contours across the slope
    rr, cc = np.mgrid[0:100, 0:100]
    dem = (np.abs(cc - 50) * 2.0 + rr * 0.5).astype("float32")
    dem_path = _write_raster(tmp_path / "dem.tif", dem)
    wbt = hydrology.find_whitebox()
    contours, streams, basins = hydrology.build_hydrology(
        dem_path,
        tmp_path / "work",
        wbt=wbt,
        params=HydrologyParams(contour_interval_m=20.0, stream_threshold_cells=50),
    )
    assert len(contours) >= 1
    assert len(streams) >= 1
    assert len(basins) >= 1
    assert streams.crs is not None and streams.crs.to_epsg() == 32647


def test_phase02_vector_products_degrade_gracefully(raw_archive, monkeypatch):
    """Without whitebox/skimage the phase records notes + N/A QA items and stays GO."""
    monkeypatch.setenv("MINING_PIPELINE_GDAL_BIN", "")  # keep ASTER on its fallback too
    monkeypatch.setattr(hydrology, "find_whitebox", lambda: None)

    def _boom(*_a, **_k):
        raise LineamentError("scikit-image not installed (test)")

    monkeypatch.setattr(lineaments, "extract_lineaments", _boom)

    config, register, _raw = raw_archive
    ctx = RunContext(config=config, register=register, run_id="test02v", dry_run=False)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)
    phase = Phase02RemoteSensing()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"
    assert phase._hydrology_note.startswith("skipped")
    assert phase._lineaments_note.startswith("skipped")

    report = phase.qaqc(ctx)
    hydro = next(i for i in report.items if "Vector hydrology" in i.item)
    lin = next(i for i in report.items if "Lineament first-pass" in i.item)
    assert hydro.decision.value == "N/A"
    assert lin.decision.value == "N/A"
    assert phase.gate(report, ctx).status is GateStatus.GO


def test_illumination_family_folds_reciprocal_azimuths():
    """Opposite azimuths are one look direction, not two.

    A slope break is bright-then-dark under 135 and dark-then-bright under 315; an edge detector
    finds it in both. Counting that as two independent confirmations satisfies the consensus
    rule without meeting it, so the two must land in one family.
    """

    from mining_pipeline.core.lineaments import illumination_family

    assert illumination_family(Path("dem_Hillshade_Az135_v01.tif")) == illumination_family(
        Path("dem_Hillshade_Az315_v01.tif")
    )
    assert illumination_family(Path("dem_Hillshade_Az045_v01.tif")) != illumination_family(
        Path("dem_Hillshade_Az135_v01.tif")
    )
    # Phase 05 writes the azimuth a different way; both spellings must resolve.
    assert illumination_family(Path("Drone_DTM_Hillshade_045deg.tif")) == illumination_family(
        Path("alos_Hillshade_Az225_v01.tif")
    )
    # An unreadable azimuth stays its own family rather than silently merging evidence.
    assert illumination_family(Path("mystery.tif")) == "file:mystery"


@pytest.mark.skipif(_skimage_missing(), reason="scikit-image not installed")
def test_reciprocal_azimuths_alone_cannot_corroborate(tmp_path):
    """Two hillshades that are one illumination axis must not satisfy the consensus rule."""

    from mining_pipeline.core.lineaments import LineamentError, extract_lineaments

    base = np.full((200, 200), 128, dtype="uint8")
    rr, cc = np.mgrid[0:200, 0:200]
    band = np.abs(rr - cc) < 6
    a = base.copy()
    a[band] = 20
    b = base.copy()
    b[band] = 30
    paths = [
        _write_raster(tmp_path / "hs_az135.tif", a),
        _write_raster(tmp_path / "hs_az315.tif", b),
    ]
    with pytest.raises(LineamentError, match="independent illumination axes"):
        extract_lineaments(paths)


@pytest.mark.skipif(_skimage_missing(), reason="scikit-image not installed")
def test_lineaments_record_the_support_each_segment_earned(tmp_path):
    """``evidence_axes`` must describe the segment, not the size of the input."""

    from mining_pipeline.core.lineaments import extract_lineaments

    base = np.full((200, 200), 128, dtype="uint8")
    rr, cc = np.mgrid[0:200, 0:200]
    band = np.abs(rr - cc) < 6
    a = base.copy()
    a[band] = 20
    b = base.copy()
    b[band] = 30
    paths = [
        _write_raster(tmp_path / "hs_az045.tif", a),
        _write_raster(tmp_path / "hs_az135.tif", b),
    ]
    gdf = extract_lineaments(paths)
    assert len(gdf) >= 1
    assert set(gdf["n_illumination_axes"]) == {2}
    assert (gdf["evidence_axes"] >= 2).all()


@pytest.mark.skipif(_skimage_missing(), reason="scikit-image not installed")
def test_curvilinear_tracing_keeps_a_bend_as_one_feature(tmp_path):
    """The reason this detector exists.

    A fault trace bends. A Hough transform answers "where are the straight lines", so it either
    fragments a curve into chords or misses it; the traced detector should return the same
    feature once, carrying its shape.
    """

    from mining_pipeline.core.lineaments import (
        CurvilinearParams,
        LineamentParams,
        extract_curvilinear_lineaments,
        extract_lineaments,
    )

    # A quarter-arc: strongly curved, but a single continuous feature.
    size = 300
    rr, cc = np.mgrid[0:size, 0:size]
    radius = np.hypot(rr - 20, cc - 20)
    arc = np.abs(radius - 200) < 3
    a = np.full((size, size), 128, dtype="uint8")
    a[arc] = 20
    b = np.full((size, size), 128, dtype="uint8")
    b[arc] = 30
    paths = [
        _write_raster(tmp_path / "hs_az045.tif", a),
        _write_raster(tmp_path / "hs_az135.tif", b),
    ]

    traced = extract_curvilinear_lineaments(
        paths, params=CurvilinearParams(min_length_m=100.0, simplify_tolerance_m=5.0)
    )
    assert len(traced) >= 1
    longest = traced.loc[traced["length_m"].idxmax()]

    # It bends: many vertices, and a traced length longer than end-to-end. A perfectly straight
    # trace is exactly 1.0; a circular arc of ~55 degrees is ~1.04, which is what a clipped
    # quarter-arc split at its junctions produces here.
    assert longest["vertex_count"] > 4
    assert longest["sinuosity"] > 1.02

    # And Hough, on the same input, cannot express it as one feature.
    straight = extract_lineaments(paths, params=LineamentParams(min_length_m=100.0))
    assert longest["length_m"] > straight["length_m"].max()


def test_intersections_require_a_real_angle_between_trends():
    """Near-parallel lines crossing are one feature found twice, not a structural node."""

    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.lineaments import lineament_intersections

    def _frame(rows):
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            rows, geometry="geometry", crs="EPSG:32647"
        )

    crossing = _frame(
        [
            {
                "azimuth_deg": 0.0,
                "evidence_axes": 3,
                "geometry": LineString([(0, -100), (0, 100)]),
            },
            {
                "azimuth_deg": 90.0,
                "evidence_axes": 2,
                "geometry": LineString([(-100, 0), (100, 0)]),
            },
        ]
    )
    nodes = lineament_intersections(crossing)
    assert len(nodes) == 1
    assert nodes.iloc[0]["angle_deg"] == pytest.approx(90.0)
    # An intersection is only as corroborated as its weaker line.
    assert nodes.iloc[0]["evidence_axes_min"] == 2

    near_parallel = _frame(
        [
            {"azimuth_deg": 0.0, "evidence_axes": 3, "geometry": LineString([(0, -100), (0, 100)])},
            {
                "azimuth_deg": 5.0,
                "evidence_axes": 3,
                "geometry": LineString([(-5, -100), (5, 100)]),
            },
        ]
    )
    assert lineament_intersections(near_parallel).empty


def test_working_dem_normalizes_positive_nodata(tmp_path):
    """int16 nodata 32767 must not survive into the surface WhiteboxTools fills.

    The clipped ALOS DEM is int16/32767 with about a third of its bounding box nodata. Read as
    terrain, that walls the real ground into one huge depression: the shipped run came back with a
    filled surface spanning 1673..98303 m and contours that were 98.6% spurious.
    """

    arr = np.full((40, 40), 32767, dtype="int16")
    arr[10:30, 10:30] = np.arange(1500, 1900, dtype="int16").reshape(20, 20)
    dem = _write_raster(tmp_path / "dem.tif", arr, nodata=32767)

    low, high = hydrology._working_dem(dem, tmp_path / "work.tif")

    assert (low, high) == (1500.0, 1899.0)
    with rasterio.open(tmp_path / "work.tif") as ds:
        assert ds.dtypes[0] == "float32"
        assert ds.nodata == hydrology._WORKING_NODATA
        band = ds.read(1, masked=True)
    assert band.max() == 1899.0
    assert int(band.mask.sum()) == arr.size - 400


def test_fill_guard_rejects_a_surface_outside_its_source_range(tmp_path):
    """The guard, not the eye, is what catches nodata-as-terrain next time."""

    filled = _write_raster(
        tmp_path / "filled.tif",
        np.full((10, 10), 98303.0, dtype="float32"),
        nodata=hydrology._WORKING_NODATA,
    )
    with pytest.raises(hydrology.HydrologyError, match="outside its source range"):
        hydrology._assert_fill_preserved_terrain(filled, 1509.0, 2170.0)

    ok = _write_raster(
        tmp_path / "ok.tif",
        np.full((10, 10), 1600.0, dtype="float32"),
        nodata=hydrology._WORKING_NODATA,
    )
    hydrology._assert_fill_preserved_terrain(ok, 1509.0, 2170.0)
