from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.remote_sensing import kompsat


def _bundle(root: Path) -> dict[str, Path]:
    images: dict[str, Path] = {}
    for index, role in enumerate(kompsat.KOMPSAT_ROLES, start=1):
        image = root / "03_KOMPSAT2_MSC_L1G" / f"asset-{index}.tif"
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(f"image-{role}".encode())
        for suffix in kompsat.REQUIRED_SIDECARS:
            image.with_suffix(suffix).write_bytes(f"{role}-{suffix}".encode())
        images[role] = image
    return images


def test_kompsat_inventory_hashes_exact_bundle_without_opening_images(tmp_path: Path) -> None:
    root = tmp_path / "phase00"
    images = _bundle(root)
    record_path = tmp_path / "inventory.json"
    record = kompsat.inventory_bundle(
        root,
        images,
        record_path,
        source_run_id="source-run",
        processing_run_id="processing-run",
    )

    assert record.inventory_complete
    assert not record.image_content_opened
    assert record.processing_status == "excluded-meth-ready-002"
    assert tuple(asset.role for asset in record.assets) == kompsat.KOMPSAT_ROLES
    assert all(len(asset.sidecars) == 3 for asset in record.assets)
    assert kompsat.load_inventory_record(record_path) == record


def test_kompsat_inventory_fails_when_a_sidecar_is_missing(tmp_path: Path) -> None:
    root = tmp_path / "phase00"
    images = _bundle(root)
    images["RED"].with_suffix(".rpc").unlink()

    with pytest.raises(kompsat.KompsatInventoryError, match="inventory failed"):
        kompsat.inventory_bundle(
            root,
            images,
            tmp_path / "inventory.json",
            source_run_id="source-run",
            processing_run_id="processing-run",
        )


def test_brovey_rgb_is_aligned_bounded_and_preserves_invalid_pixels() -> None:
    rgb = np.array(
        [
            [[10, 0], [30, 20]],
            [[20, 0], [30, 20]],
            [[30, 0], [30, 20]],
        ],
        dtype="uint16",
    )
    pan = np.array([[40, 50], [30, 0]], dtype="uint16")

    result = kompsat.brovey_rgb(rgb, pan)

    assert result.dtype == np.uint16
    assert result.shape == rgb.shape
    assert result[:, 0, 0].tolist() == [20, 40, 60]
    assert result[:, 0, 1].tolist() == [0, 0, 0]
    assert result[:, 1, 0].tolist() == [30, 30, 30]
    assert result[:, 1, 1].tolist() == [0, 0, 0]


def test_aoi_mask_reads_and_updates_a_writable_rpc_target(tmp_path: Path) -> None:
    import rasterio
    from rasterio.transform import from_origin
    from shapely.geometry import box

    path = tmp_path / "rpc-target.tif"
    profile = {
        "driver": "GTiff",
        "width": 4,
        "height": 4,
        "count": 1,
        "dtype": "uint16",
        "crs": "EPSG:32647",
        "transform": from_origin(0, 4, 1, 1),
        "nodata": 0,
        "tiled": True,
        "blockxsize": 16,
        "blockysize": 16,
    }
    with rasterio.open(path, "w+", **profile) as dataset:
        dataset.write(np.ones((4, 4), dtype="uint16"), 1)
        kompsat._mask_outside_geometry(dataset, box(0, 0, 2, 4))

    with rasterio.open(path) as dataset:
        values = dataset.read(1)
    assert np.all(values[:, :2] == 1)
    assert np.all(values[:, 2:] == 0)


def test_interpretation_gpkg_contains_machine_lineaments_and_review_layers(
    tmp_path: Path,
) -> None:
    import fiona
    import rasterio
    from rasterio.transform import from_origin

    source = tmp_path / "pansharpened.tif"
    height = width = 1024
    rows, columns = np.mgrid[0:height, 0:width]
    diagonal = np.abs(rows - columns) < 12
    rgb = np.full((3, height, width), 160, dtype="uint8")
    rgb[:, diagonal] = 20
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=3,
        dtype="uint8",
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 1, 1),
        nodata=0,
    ) as dataset:
        dataset.write(rgb)

    destination = tmp_path / "interpretation.gpkg"
    count, outcrop_count = kompsat._write_interpretation_gpkg(
        source,
        destination,
        target_epsg=32647,
        source_filename="synthetic-pan.tif",
    )

    assert count >= 1
    # Without NDVI and the multispectral stack there is nothing to read exposure from, so the
    # outcrop layer stays empty rather than falling back to the pansharpened brightness alone.
    assert outcrop_count == 0
    assert set(fiona.listlayers(destination)) == {
        "lineament_interpretation_line",
        "outcrop_interpretation_polygon",
        "access_track_line",
        "disturbance_surface_polygon",
    }
    with fiona.open(destination, layer="lineament_interpretation_line") as layer:
        features = list(layer)
        assert len(features) == count
        assert layer.crs.to_epsg() == 32647
        assert all(
            feature["properties"]["source_raw_filename"] == "synthetic-pan.tif"
            for feature in features
        )
        assert all(
            feature["properties"]["validation_status"]
            == "Machine draft — requires geologist review"
            for feature in features
        )
    for layer_name in (
        "outcrop_interpretation_polygon",
        "access_track_line",
        "disturbance_surface_polygon",
    ):
        with fiona.open(destination, layer=layer_name) as layer:
            assert len(layer) == 0


def test_kompsat_processing_record_forbids_external_distribution() -> None:
    source = kompsat.KompsatSourceInspection(
        role="PAN",
        identity=kompsat.KompsatFileIdentity(path="pan.tif", sha256="a" * 64, size_bytes=1),
        source_epsg=32647,
        width=1,
        height=1,
        resolution_m=1,
        dtype="uint16",
        rpc_present=True,
        image_level="L1G",
        product_level="RPC",
        source_dem_record="NULL",
        source_licence_record="NULL",
    )
    sources = tuple(
        source.model_copy(
            update={
                "role": role,
                "identity": source.identity.model_copy(update={"path": f"{role}.tif"}),
                "resolution_m": 1 if role == "PAN" else 4,
            }
        )
        for role in kompsat.KOMPSAT_ROLES
    )
    outputs = tuple(
        kompsat.KompsatOutputIdentity(
            product_id=product,
            identity=kompsat.KompsatFileIdentity(
                path=f"{product}.tif", sha256="b" * 64, size_bytes=1
            ),
            media_type="image/tiff; application=geotiff",
            target_epsg=32647,
            width=1,
            height=1,
            resolution_m=1,
            band_count=1,
            dtype="uint16",
            cog_valid=True,
        )
        for product in kompsat.PROCESSING_PRODUCTS
    ) + (
        kompsat.KompsatOutputIdentity(
            product_id="interpretation",
            identity=kompsat.KompsatFileIdentity(
                path="interpretation.gpkg", sha256="c" * 64, size_bytes=1
            ),
            media_type="application/geopackage+sqlite3",
            target_epsg=32647,
            layer_names=("lineament_interpretation_line",),
        ),
    )
    record = kompsat.KompsatProcessingRecord(
        source_run_id="source",
        processing_run_id="run",
        source_assets=sources,
        rpc_dem=kompsat.KompsatFileIdentity(path="dem.tif", sha256="d" * 64, size_bytes=1),
        target_epsg=32647,
        clip_buffer_m=1000,
        pan_resolution_m=1,
        multispectral_resolution_m=4,
        multispectral_band_order=kompsat.MS_BAND_ORDER,
        outputs=outputs,
        ndvi_min=-0.5,
        ndvi_max=0.5,
        lineament_feature_count=0,
        licence_record_present=False,
        limitation="local only",
    )
    assert not record.external_egress_allowed
    payload = record.model_dump(mode="json")
    payload["external_egress_allowed"] = True
    with pytest.raises(ValueError, match="external KOMPSAT distribution"):
        kompsat.KompsatProcessingRecord.model_validate(payload)


def _write_raster(path, array, *, dtype, nodata, count=1, quantity="ndvi"):
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    data = np.asarray(array, dtype=dtype)
    if data.ndim == 2:
        data = data[np.newaxis, :, :]
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=data.shape[2],
        height=data.shape[1],
        count=count,
        dtype=dtype,
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 4, 4),
        nodata=nodata,
    ) as dataset:
        dataset.write(data)
        for band in range(1, count + 1):
            dataset.set_band_unit(band, "1")
            dataset.update_tags(
                band,
                quantity=quantity,
                calibration_reference="Analytical synthetic fixture",
                radiometric_basis="toa_reflectance",
                qualification="calibrated",
            )
    return path


def test_outcrop_candidates_separate_bare_ground_from_vegetation_water_and_shadow(tmp_path):
    """The exposure layer must reject the three things that also score low NDVI.

    Vegetation is excluded by NDVI, but water and deep shadow are not - both are dark and both
    read as unvegetated. Without the brightness floor a shaded valley wall becomes an 'outcrop',
    which is the opposite of the truth: it is the one place the imagery can tell you nothing.
    """

    import numpy as np

    size = 200
    ndvi = np.full((size, size), 0.55, dtype="float32")  # vegetated background
    brightness = np.full((size, size), 0.18, dtype="float32")

    ndvi[10:70, 10:70] = 0.02  # bare, bright  -> outcrop candidate
    ndvi[10:70, 100:160] = -0.30  # water: unvegetated but dark
    brightness[10:70, 100:160] = 0.012
    ndvi[120:180, 10:70] = 0.03  # shadowed slope: unvegetated but dark
    brightness[120:180, 10:70] = 0.008

    ndvi_path = _write_raster(tmp_path / "ndvi.tif", ndvi, dtype="float32", nodata=-9999.0)
    stack = np.repeat(brightness[np.newaxis, :, :], 4, axis=0)
    ms_path = _write_raster(
        tmp_path / "ms.tif", stack, dtype="float32", nodata=0.0, count=4, quantity="toa_reflectance"
    )

    polygons = kompsat._draft_outcrop_polygons(ndvi_path, ms_path)
    assert polygons, "the bright bare patch was not detected"

    # 60x60 cells at 4 m = 240 m square = 57,600 m2. Only that patch should survive.
    total = sum(polygon.area for polygon in polygons)
    assert 50_000 <= total <= 65_000, f"unexpected candidate area {total}"

    dark_x = 300000 + 130 * 4  # inside the water block
    assert not any(
        polygon.contains_properly(_point(dark_x, 5100000 - 40 * 4)) for polygon in polygons
    )


def _point(x, y):
    from shapely.geometry import Point

    return Point(x, y)


def test_interpretation_gpkg_populates_outcrop_and_leaves_interpretive_layers_empty(tmp_path):
    """Outcrop is derivable; access tracks and disturbance are not, and stay declared-empty.

    A track, a dry drainage line, a fence and a scree edge are the same thing to a reflectance
    threshold. Shipping a guess as an access layer would put a field team on a route nobody
    checked, so those two layers keep their schema and no features.
    """

    import fiona
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    height = width = 512
    rows, columns = np.mgrid[0:height, 0:width]
    diagonal = np.abs(rows - columns) < 8
    rgb = np.full((3, height, width), 160, dtype="uint8")
    rgb[:, diagonal] = 20
    pan = tmp_path / "pansharpened.tif"
    with rasterio.open(
        pan,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=3,
        dtype="uint8",
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 1, 1),
        nodata=0,
    ) as dataset:
        dataset.write(rgb)

    ndvi = np.full((height, width), 0.50, dtype="float32")
    ndvi[100:300, 100:300] = 0.01
    brightness = np.full((height, width), 0.15, dtype="float32")
    ndvi_path = _write_raster(tmp_path / "ndvi.tif", ndvi, dtype="float32", nodata=-9999.0)
    ms_path = _write_raster(
        tmp_path / "ms.tif",
        np.repeat(brightness[np.newaxis, :, :], 4, axis=0),
        dtype="float32",
        nodata=0.0,
        count=4,
        quantity="toa_reflectance",
    )

    destination = tmp_path / "interpretation.gpkg"
    lineaments, outcrops = kompsat._write_interpretation_gpkg(
        pan,
        destination,
        target_epsg=32647,
        source_filename="synthetic-pan.tif",
        ndvi_path=ndvi_path,
        multispectral_path=ms_path,
    )
    assert lineaments >= 1
    assert outcrops >= 1

    with fiona.open(destination, layer="outcrop_interpretation_polygon") as layer:
        features = list(layer)
        assert len(features) == outcrops
        for feature in features:
            props = feature["properties"]
            assert props["feature_id"].startswith("KOMPSAT-OCR-")
            assert props["feature_type"] == "machine-exposure-visibility-candidate"
            assert props["validation_status"] == "Machine draft — requires geologist review"
            # The claim the layer is allowed to make, stated on every feature.
            assert "not that rock is there" in props["limitation"]

    for layer_name in ("access_track_line", "disturbance_surface_polygon"):
        with fiona.open(destination, layer=layer_name) as layer:
            assert len(layer) == 0, f"{layer_name} must stay a declared digitising slot"
