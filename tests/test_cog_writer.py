"""Unit tests for the shared Cloud Optimized GeoTIFF writer (controlled fixtures)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.spatial import raster_writers
from tests.helpers.rasters import write_raster


def _raster(
    path: Path,
    *,
    epsg: int,
    size: int,
    res: float,
    origin: tuple[float, float],
    dtype: str = "float32",
    nodata: float | None = -9999.0,
) -> Path:
    return write_raster(
        path,
        np.fromfunction(lambda r, c: r + c, (size, size)),
        dtype=dtype,
        crs=f"EPSG:{epsg}",
        transform=from_origin(origin[0], origin[1], res, res),
        nodata=nodata,
    )


def test_predictor_for():
    assert raster_writers.predictor_for("float32") == "3"
    assert raster_writers.predictor_for("int16") == "2"
    assert raster_writers.predictor_for("uint16") == "2"
    assert raster_writers.predictor_for("uint8") is None
    assert raster_writers.predictor_for(None) is None


def test_cog_overviews_present_when_larger_than_blocksize(tmp_path):
    # > blocksize so the COG driver actually builds internal overviews
    n = raster_writers.COG_BLOCKSIZE + 200
    src = _raster(tmp_path / "big.tif", epsg=32647, size=n, res=30.0, origin=(300000.0, 5200000.0))
    out = raster_writers.write_cog(
        src,
        tmp_path / "big_cog.tif",
        compress="DEFLATE",
        predictor="3",
        overview_resampling="AVERAGE",
    )
    assert raster_writers.is_cog(out)
    with rasterio.open(out) as ds:
        assert ds.overviews(1), "expected internal overviews for a > blocksize raster"


def test_small_cog_is_valid_without_overviews(tmp_path):
    src = _raster(tmp_path / "s.tif", epsg=32647, size=16, res=30.0, origin=(300000.0, 5100000.0))
    dst = raster_writers.write_cog(src, tmp_path / "s_cog.tif", compress="DEFLATE", predictor="3")
    assert raster_writers.is_cog(dst)  # valid COG even with no overviews (< blocksize)


def test_cog_writes_are_bigtiff_so_campaign_products_do_not_fail_at_4gb(tmp_path, monkeypatch):
    """A classic TIFF cannot address past 4 GB, and only finds out mid-write.

    Phase 05's orthomosaic is 93,195 x 59,895 pixels over four bands - 22 GB uncompressed. The
    driver reported the overflow as a bare ``RasterioIOError: Write failed`` and discarded the
    partial file, after the merge had already run to completion. Nothing smaller than a campaign
    product reaches the limit, so the option has to be asserted rather than exercised.
    """

    import rasterio.shutil as rio_shutil  # ty: ignore[unresolved-import]

    captured: dict[str, str] = {}
    original_copy = rio_shutil.copy

    def _capture(_src, _dst, **opts):
        captured.update(opts)
        return original_copy(_src, _dst, **opts)

    monkeypatch.setattr(rio_shutil, "copy", _capture)
    source = _raster(tmp_path / "in.tif", epsg=32647, size=8, res=1, origin=(300000, 5100000))
    raster_writers.write_cog(source, tmp_path / "out.tif", compress="DEFLATE", predictor="3")

    assert captured["BIGTIFF"] == "YES"
    assert captured["COMPRESS"] == "DEFLATE"
