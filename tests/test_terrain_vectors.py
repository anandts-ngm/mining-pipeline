"""Terrain vector products: the lineament draft (scikit-image).

The development environment exercises the scikit-image path. The skip preserves support for
minimal runtime environments, while the degradation paths remain environment-independent.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core import lineaments
from mining_pipeline.core.lineaments import LineamentError, extract_lineaments
from tests.helpers.rasters import write_raster


def _write_raster(path, arr, *, res=12.5, epsg=32647, nodata=None):
    return write_raster(
        path,
        arr,
        crs=f"EPSG:{epsg}",
        transform=from_origin(300000, 5100000, res, res),
        nodata=nodata,
    )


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


def test_skeleton_polylines_traces_a_simple_chain():
    skeleton = np.zeros((20, 20), dtype=bool)
    skeleton[5, 3:12] = True
    chains = lineaments._skeleton_polylines(skeleton)

    assert len(chains) == 1
    assert len(chains[0]) == 9
    # Traced end to end rather than returned as an unordered pixel set.
    assert chains[0][0] == (5, 3)
    assert chains[0][-1] == (5, 11)


def test_skeleton_polylines_stay_linear_in_the_number_of_chains(tmp_path):
    """Cost must follow the skeleton, not the grid it sits on.

    Comparing the labelled array against each label in turn is the natural way to write this and
    costs one full scan per component. On Phase 02's regional grid that is invisible; on Phase
    05's 223-megapixel drone terrain with tens of thousands of chains it ran for an hour without
    finishing. A grid this size with this many chains takes well under a second when each
    component is read from its own bounding box, and roughly two minutes when it is not.
    """

    import time

    rng = np.random.default_rng(3)
    skeleton = np.zeros((3000, 3000), dtype=bool)
    # Rows three apart: under 8-connectivity two chains on adjacent rows would label as one
    # component, which would make the expected count a function of the random draw.
    rows = range(0, 3000, 3)
    for row in rows:
        col = int(rng.integers(0, 2960))
        skeleton[row, col : col + 9] = True
    expected = len(list(rows))

    started = time.perf_counter()
    chains = lineaments._skeleton_polylines(skeleton)
    elapsed = time.perf_counter() - started

    assert len(chains) == expected
    assert all(len(chain) == 9 for chain in chains)
    # Two orders of magnitude of headroom over the linear implementation, and still far below
    # what a scan-per-component would need at this size.
    assert elapsed < 20.0, f"skeleton tracing took {elapsed:.1f}s; it should be near-instant"


def test_extract_lineaments_requires_two_hillshades(tmp_path):
    p = _write_raster(tmp_path / "hs.tif", np.full((50, 50), 100, dtype="uint8"))
    with pytest.raises(LineamentError):
        extract_lineaments([p])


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
def test_consensus_tolerates_small_illumination_edge_shift(tmp_path):
    """The same slope break need not land on the identical pixel under a different light."""

    from mining_pipeline.core.lineaments import LineamentParams

    size = 240
    rows, columns = np.mgrid[0:size, 0:size]
    first = np.full((size, size), 128, dtype="uint8")
    second = first.copy()
    first[np.abs(rows - columns) < 5] = 20
    second[np.abs(rows - columns - 3) < 5] = 25
    paths = [
        _write_raster(tmp_path / "hs_az045.tif", first, res=1.0),
        _write_raster(tmp_path / "hs_az135.tif", second, res=1.0),
    ]

    exact = extract_lineaments(
        paths, params=LineamentParams(edge_tolerance_px=0, min_length_m=50.0)
    )
    tolerant = extract_lineaments(
        paths, params=LineamentParams(edge_tolerance_px=1, min_length_m=50.0)
    )

    assert exact.empty
    assert not tolerant.empty
    assert (tolerant["evidence_axes"] >= 2).all()


def _diagonal(value: int) -> np.ndarray:
    base = np.full((200, 200), 128, dtype="uint8")
    rows, columns = np.mgrid[0:200, 0:200]
    base[np.abs(rows - columns) < 6] = value
    return base


@pytest.mark.skipif(_skimage_missing(), reason="scikit-image not installed")
@pytest.mark.parametrize(
    ("origin", "res", "epsg"),
    [
        ((301500, 5100000), 12.5, 32647),
        ((300006.25, 5100000), 12.5, 32647),
        ((300000, 5100000), 12.0, 32647),
        ((300000, 5100000), 12.5, 32648),
    ],
    ids=["disjoint", "half_cell_shift", "other_cell", "other_zone"],
)
def test_hillshades_on_different_grids_never_corroborate_each_other(tmp_path, origin, res, epsg):
    """DEM-02: the same pixel index on two grids is one place only on the same grid, so
    edges of maps that do not coincide cannot count as two illumination axes."""

    first = _write_raster(tmp_path / "hs_az045.tif", _diagonal(20))
    second = write_raster(
        tmp_path / "hs_az135.tif",
        _diagonal(30),
        crs=f"EPSG:{epsg}",
        transform=from_origin(origin[0], origin[1], res, res),
    )
    with pytest.raises(LineamentError, match="hillshade grids differ"):
        extract_lineaments([first, second])


@pytest.mark.skipif(_skimage_missing(), reason="scikit-image not installed")
def test_hillshades_in_degrees_give_no_lineament_lengths_in_metres(tmp_path):
    paths = [
        write_raster(
            tmp_path / name,
            _diagonal(value),
            crs="EPSG:4326",
            transform=from_origin(105.0, 45.0, 0.0001, 0.0001),
        )
        for name, value in (("hs_az045.tif", 20), ("hs_az135.tif", 30))
    ]
    with pytest.raises(LineamentError, match="projected"):
        extract_lineaments(paths)


@pytest.mark.skipif(_skimage_missing(), reason="scikit-image not installed")
def test_hillshades_on_one_grid_still_corroborate(tmp_path):
    paths = [
        _write_raster(tmp_path / "hs_az045.tif", _diagonal(20)),
        _write_raster(tmp_path / "hs_az135.tif", _diagonal(30)),
    ]
    assert len(extract_lineaments(paths)) >= 1
