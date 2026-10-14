"""Windowed EnMAP L2A, PRISMA L2D and EMIT reflectance/mineral product adapters.

Provider calibration, spectral sampling and geolocation remain distinct from mineral
interpretation. EMIT mineral identifiers stay categorical and retain their supplied legend.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

import numpy as np

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import HashedAsset, UncertaintyDeclaration
from mining_pipeline.core.remote_sensing import area as satellite_area
from mining_pipeline.core.remote_sensing import hyperspectral_selection as selection
from mining_pipeline.core.remote_sensing import satellite_common as common
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
)

_PRISMA = "HDFEOS/SWATHS/PRS_L2D_HCO/Data Fields"


def source_paths(spec: dict, *, base: Path) -> tuple[Path, ...]:
    paths = []
    for key in ("source", "metadata", "quality", "uncertainty", "geolocation", "band_mask"):
        value = spec.get(key)
        if isinstance(value, dict):
            value = value.get("source")
        if value is not None:
            paths.append(common.resolve_path(value, base=base))
    return tuple(dict.fromkeys(paths))


def _plain(value):
    if isinstance(value, bytes):
        return value.decode("utf8")
    if isinstance(value, np.ndarray):
        return [_plain(v) for v in value.tolist()]
    if isinstance(value, np.generic):
        return _plain(value.item())
    return value


def _array(value, count: int, *, name: str, default=None):
    if value is None:
        if default is None:
            raise ValueError(f"missing {name} declaration")
        value = default
    if isinstance(value, str | bytes):
        value = np.fromstring(str(_plain(value)).replace(",", " "), sep=" ")
    result = np.asarray(value, dtype=float).reshape(-1)
    if len(result) == 1:
        result = np.full(count, result[0])
    if len(result) != count or not np.isfinite(result).all():
        raise ValueError(f"{name} must contain {count} finite values")
    return result


def _stage(name, status, basis):
    return SpectralStage(name=name, status=status, basis=basis)


def _processing(sensor, product, quantity, source, bands, *, screened, glt=False, limitations=()):
    return SpectralProcessing(
        sensor=sensor,
        source_product=product,
        output_quantity=quantity,
        bands=tuple(bands),
        stages=(
            _stage("calibration", "applied", "Provider scale and offset applied to stored samples"),
            _stage(
                "quality_mask",
                "applied" if screened else "not_applied",
                "Declared provider QA, nodata and bad-band masks"
                if screened
                else "Only fill and nonfinite values removed; cloud/scene QA unavailable",
            ),
            _stage(
                "alignment",
                "applied" if glt else "provider_applied",
                "Provider 1-based GLT, nearest source pixel; no extrapolation"
                if glt
                else "Provider orthorectified affine retained",
            ),
            _stage(
                "atmospheric_correction", "provider_applied", f"Provider {product} surface product"
            ),
            _stage(
                "terrain_illumination_correction",
                "unrecorded",
                "No additional illumination correction claimed",
            ),
        ),
        method="Provider surface product normalization; calibrated values and original record identities retained",
        limitations=tuple(limitations),
    )


def _band(
    source,
    dataset,
    index,
    *,
    quantity,
    native,
    source_hash,
    wavelength=None,
    fwhm=None,
    bad=False,
    region=None,
):
    if wavelength is not None and wavelength > 0:
        region = "VNIR" if wavelength < 1.0 else "SWIR"
    return SpectralBand(
        band_id=f"{dataset}:{index + 1}",
        region=region,
        radiometric_quantity=quantity,
        source_asset_sha256=source_hash,
        source_record_locator=f"{dataset}[band={index + 1}]",
        wavelength_center_um=float(wavelength)
        if wavelength is not None and wavelength > 0
        else None,
        fwhm_um=float(fwhm) if fwhm is not None and fwhm > 0 else None,
        wavelength_basis="Provider spectral band metadata" if wavelength is not None else None,
        native_resolution_m=float(native),
        bad_band=bool(bad),
        role="science" if region is not None else "auxiliary",
    )


def _safe_output(output: Path, sources):
    output = output.resolve()
    if any(path == output or path.is_relative_to(output) for path in sources):
        raise ValueError("hyperspectral output cannot contain or replace original sources")
    output.mkdir(parents=True, exist_ok=True)
    return output


def _profile(width, height, count, crs, transform, *, categorical=False):
    return {
        "driver": "GTiff",
        "width": width,
        "height": height,
        "count": count,
        "crs": crs,
        "transform": transform,
        "dtype": "int32" if categorical else "float32",
        "nodata": -9999,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "compress": "deflate",
        "interleave": "band",
        "BIGTIFF": "IF_SAFER",
    }


def _calibrate(raw, scale, offset, *, nodata=None, valid=None, bad=False):
    data = np.asarray(raw, dtype=float)
    mask = np.isfinite(data)
    if nodata is not None:
        mask &= data != nodata
    if valid is not None:
        mask &= valid
    if bad:
        mask[:] = False
    calibrated = data * scale + offset
    mask &= np.isfinite(calibrated)
    return np.where(mask, calibrated, -9999).astype("float32"), int(mask.sum())


def _publish(
    path,
    spec,
    sources,
    bands,
    quantity,
    *,
    screened,
    parameters,
    glt=False,
    uncertainty=None,
    companions=(),
):
    import rasterio

    with rasterio.open(path) as raster:
        sampling = common.metric_sampling(raster.crs, raster.transform, raster.width, raster.height)
    bands = [
        band.model_copy(
            update={
                "source_resolution_m": sampling,
                "source_resolution_basis": "Provider product grid spacing in metres, conservatively sampled at scene corners and centre; nominal instrument sampling retained separately",
            }
        )
        for band in bands
    ]
    limitations = [
        "Surface spectral evidence does not establish subsurface continuity, assay grade or economic mineralisation.",
        "Output spacing does not improve the provider's native spatial or spectral support.",
    ]
    if not screened:
        limitations.append(
            "Cloud and scene quality screening is unavailable; product remains diagnostic."
        )
    if quantity.startswith("mineral"):
        limitations.append(
            "Provider mineral-library interpretations and feature depths are not mineral abundance or ore grade."
        )
    processing = _processing(
        str(spec["sensor"]).upper(),
        str(spec["product"]),
        quantity,
        sources[0],
        bands,
        screened=screened,
        glt=glt,
        limitations=limitations,
    )
    processing = processing.model_copy(
        update={
            "acquisition_time": spec.get("acquisition_time"),
            "processing_version": spec.get("version"),
        }
    )
    return common.publish_product(
        path,
        processing=processing,
        sources=sources,
        name=path.stem,
        unit="class_code" if quantity == "mineral_identification" else "1",
        native_resolution_m=max(
            float(spec.get("native_resolution_m", 60 if spec["sensor"].upper() == "EMIT" else 30)),
            *sampling,
        ),
        parameters=parameters,
        evidence_role="mineral_interpretation"
        if quantity == "mineral_identification"
        else "spectral_observation",
        evidence_kind="interpretation" if quantity.startswith("mineral") else "derived",
        uncertainty=uncertainty,
        additional_payloads=companions,
        reader_paths=(Path(__file__), Path(selection.__file__), Path(satellite_area.__file__)),
        source_hashes=spec.get("_source_hashes"),
    )


def _enmap(spec, output, *, base):
    import rasterio

    sources = source_paths(spec, base=base)
    source = common.resolve_path(spec["source"], base=base)
    metadata = common.resolve_path(spec["metadata"], base=base)
    tree = ElementTree.parse(metadata)
    for node in tree.iter():
        if (
            node.tag.split("}")[-1] == "processingLevel"
            and node.text
            and node.text.strip().upper() != "L2A"
        ):
            raise ValueError("EnMAP XML processing level is not L2A")
    records = tree.findall(".//bandCharacterisation/bandID")
    if not records:
        records = tree.findall(".//{*}bandCharacterisation/{*}bandID")

    def values(tag):
        result = []
        for band in records:
            node = next((child for child in band if child.tag.split("}")[-1] == tag), None)
            if node is None or node.text is None:
                raise ValueError(f"EnMAP band metadata has no {tag}")
            result.append(float(node.text))
        return result

    with ExitStack() as stack:
        raster = stack.enter_context(rasterio.open(source))
        count = raster.count
        wavelengths = _array(values("wavelengthCenterOfBand"), count, name="wavelengths") / 1000
        fwhm = _array(values("FWHMOfBand"), count, name="FWHM") / 1000
        scales = _array(values("GainOfBand"), count, name="gain")
        offsets = _array(values("OffsetOfBand"), count, name="offset")
        if raster.crs is None or raster.transform.is_identity:
            raise ValueError("EnMAP spectral image requires a georeference")
        if np.any(wavelengths <= 0) or np.any(fwhm <= 0):
            raise ValueError("EnMAP wavelengths and FWHM must be positive")
        qa_spec = spec.get("quality")
        qa = None
        if qa_spec:
            qa = stack.enter_context(
                rasterio.open(common.resolve_path(qa_spec["source"], base=base))
            )
            if (qa.width, qa.height, qa.crs, qa.transform) != (
                raster.width,
                raster.height,
                raster.crs,
                raster.transform,
            ):
                raise ValueError("EnMAP quality grid differs from the spectral image")
            if "valid_values" not in qa_spec:
                raise ValueError("EnMAP quality mask needs declared valid_values")
        bad_bands = {int(value) for value in spec.get("bad_bands", ())}
        if any(index < 1 or index > count for index in bad_bands):
            raise ValueError("bad band number is outside the spectral cube")
        destination = output / "EnMAP_surface_reflectance.tif"
        chosen = selection.band_indices(
            spec, destination.stem, wavelengths, [i + 1 in bad_bands for i in range(count)], count
        )
        selected_area = satellite_area.prepare_area(
            spec.get("_aoi"),
            raster.crs,
            raster.transform,
            raster.width,
            raster.height,
            bounds=spec.get("bounds"),
        )
        width, height = int(selected_area.window.width), int(selected_area.window.height)
        valid_counts = [0] * len(chosen)
        with rasterio.open(
            destination,
            "w",
            **_profile(width, height, len(chosen), raster.crs, selected_area.transform),
        ) as target:
            for window in common.windows(width, height, tile_size=int(spec.get("tile_size", 256))):
                source_tile = satellite_area.source_window(selected_area, window)
                valid = satellite_area.valid_pixels(selected_area, window)
                if qa is not None:
                    flags = qa.read(int(qa_spec.get("band", 1)), window=source_tile, masked=True)
                    valid &= (
                        ~np.ma.getmaskarray(flags)
                        & np.isfinite(flags.data)
                        & np.isin(flags.data, qa_spec["valid_values"])
                    )
                for output_index, index in enumerate(chosen):
                    raw = raster.read(index + 1, window=source_tile, masked=True)
                    values_out, good = _calibrate(
                        raw.filled(np.nan)
                        if raw.dtype.kind == "f"
                        else raw.astype(float).filled(np.nan),
                        scales[index],
                        offsets[index],
                        valid=valid,
                        bad=index + 1 in bad_bands,
                    )
                    target.write(values_out, output_index + 1, window=window)
                    valid_counts[output_index] += good
            for output_index, index in enumerate(chosen):
                target.set_band_unit(output_index + 1, "1")
                target.set_band_description(
                    output_index + 1, f"Reflectance {wavelengths[index]:.6f} um"
                )
                target.update_tags(
                    output_index + 1,
                    wavelength_um=wavelengths[index],
                    fwhm_um=fwhm[index],
                    bad_band=index + 1 in bad_bands,
                )
        if not any(valid_counts):
            raise common.NoUsableData("EnMAP has no valid reflectance pixels in the requested area")
        source_hash = spec["_source_hashes"][str(source)]
        bands = [
            _band(
                source,
                "spectral_image",
                i,
                quantity="surface_reflectance",
                native=spec.get("native_resolution_m", 30),
                source_hash=source_hash,
                wavelength=wavelengths[i],
                fwhm=fwhm[i],
                bad=i + 1 in bad_bands,
            )
            for i in chosen
        ]
        return [
            _publish(
                destination,
                spec,
                sources,
                bands,
                "surface_reflectance",
                screened=qa is not None,
                parameters={
                    "scales": scales[chosen].tolist(),
                    "offsets": offsets[chosen].tolist(),
                    "source_band_indices": [i + 1 for i in chosen],
                    "valid_pixels_by_band": valid_counts,
                    "bad_bands": sorted(bad_bands),
                    "quality": qa_spec,
                    "area": satellite_area.declaration(selected_area),
                },
            )
        ]


def _h5_module():
    try:
        import h5py
    except ImportError as exc:
        raise ValueError("Native PRISMA/EMIT requires the satellite extra (h5py)") from exc
    return h5py


def _read_cube(dataset, band, rows, columns, *, band_axis):
    if dataset.ndim == 2:
        return np.asarray(dataset[rows, columns])
    slices = [rows, columns]
    slices.insert(band_axis, band)
    return np.asarray(dataset[tuple(slices)])


def _cube_block(dataset, bands, rows, columns, *, band_axis):
    values = _read_cube(dataset, bands, rows, columns, band_axis=band_axis)
    return values[..., None] if dataset.ndim == 2 else np.moveaxis(values, band_axis, -1)


def _glt_block(dataset, bands, glt_x, glt_y, window, *, band_axis):
    rows, columns = window.toslices()
    x = np.asarray(glt_x[rows, columns], dtype=float)
    y = np.asarray(glt_y[rows, columns], dtype=float)
    shape = [
        size for axis, size in enumerate(dataset.shape) if dataset.ndim == 2 or axis != band_axis
    ]
    valid = np.isfinite(x) & np.isfinite(y) & (x >= 1) & (y >= 1)
    valid &= (x == np.floor(x)) & (y == np.floor(y)) & (x <= shape[1]) & (y <= shape[0])
    count = bands.stop - bands.start
    result = np.full((*x.shape, count), np.nan, dtype=np.result_type(dataset.dtype, "float32"))
    if valid.any():
        x0, x1 = int(x[valid].min()) - 1, int(x[valid].max())
        y0, y1 = int(y[valid].min()) - 1, int(y[valid].max())
        if (x1 - x0) * (y1 - y0) <= 4 * x.size:
            values = _cube_block(dataset, bands, slice(y0, y1), slice(x0, x1), band_axis=band_axis)
            result[valid] = values[y[valid].astype(int) - 1 - y0, x[valid].astype(int) - 1 - x0, :]
            return result
    # A GLT may jump across the raw swath. Read one bounded row span at a time instead of
    # loading the enclosing raw-space rectangle, which can be almost the whole scene.
    for raw_row in np.unique(y[valid]).astype(int):
        selected = valid & (y == raw_row)
        raw_columns = x[selected].astype(int) - 1
        for block in np.unique(raw_columns // max(1, 4 * int(window.width))):
            lo = int(block) * max(1, 4 * int(window.width))
            hi = min(lo + max(1, 4 * int(window.width)), shape[1])
            locations = selected & (x >= lo + 1) & (x <= hi)
            values = _cube_block(
                dataset, bands, slice(raw_row - 1, raw_row), slice(lo, hi), band_axis=band_axis
            )
            result[locations] = values[0, x[locations].astype(int) - 1 - lo, :]
    return result


def _h5_grid(file, spec, *, width, height, sensor):
    from affine import Affine
    from pyproj import CRS

    if "grid" in spec:
        grid = spec["grid"]
        return CRS.from_user_input(grid["crs"]), Affine(*grid["transform"])
    if sensor == "EMIT":
        if "spatial_ref" not in file.attrs or "geotransform" not in file.attrs:
            raise ValueError(
                "EMIT requires provider spatial_ref and geotransform or an explicit grid"
            )
        return CRS.from_user_input(_plain(file.attrs["spatial_ref"])), Affine.from_gdal(
            *_array(file.attrs["geotransform"], 6, name="geotransform")
        )
    attrs = file.attrs
    required = (
        "Epsg_Code",
        "Product_ULcorner_easting",
        "Product_ULcorner_northing",
        "Product_LRcorner_easting",
        "Product_LRcorner_northing",
    )
    if not all(key in attrs for key in required):
        raise ValueError("PRISMA requires its L2D projected corner metadata or an explicit grid")
    resolution = float(spec.get("native_resolution_m", 30))
    west, north, east, south = (float(attrs[key]) for key in required[1:])
    if not np.isclose(east - west, (width - 1) * resolution) or not np.isclose(
        north - south, (height - 1) * resolution
    ):
        raise ValueError("PRISMA corner centres conflict with cube dimensions and sampling")
    return CRS.from_epsg(int(attrs["Epsg_Code"])), Affine(
        resolution, 0, west - resolution / 2, 0, -resolution, north + resolution / 2
    )


def _h5_product(
    file,
    dataset_name,
    spec,
    output,
    *,
    source,
    sources,
    band_axis=2,
    quantity="surface_reflectance",
    wavelengths=None,
    fwhm=None,
    bad=None,
    quality=None,
    band_mask=None,
    glt_file=None,
    legend=None,
    product_name=None,
):
    import rasterio
    from rasterio.windows import Window

    dataset = file[dataset_name]
    if dataset.ndim not in (2, 3):
        raise ValueError(
            "hyperspectral science datasets must have two spatial axes and at most one band axis"
        )
    count = dataset.shape[band_axis] if dataset.ndim == 3 else 1
    shape = [
        size for axis, size in enumerate(dataset.shape) if dataset.ndim == 2 or axis != band_axis
    ]
    sensor = spec["sensor"].upper()
    glt = glt_file if glt_file is not None else file
    glt_x = glt.get(spec.get("glt_x", "location/glt_x")) if sensor == "EMIT" else None
    glt_y = glt.get(spec.get("glt_y", "location/glt_y")) if sensor == "EMIT" else None
    if sensor == "EMIT" and (glt_x is None or glt_y is None):
        raise ValueError("EMIT needs the provider GLT; raw swath indices are not map coordinates")
    if glt_x is not None and glt_y is not None:
        if glt_x.ndim != 2 or glt_x.shape != glt_y.shape:
            raise ValueError("EMIT GLT x/y grids differ")
        height, width = glt_x.shape
    else:
        height, width = shape
    crs, transform = _h5_grid(glt, spec, width=width, height=height, sensor=sensor)
    if transform.is_identity or transform.determinant == 0:
        raise ValueError("hyperspectral product requires a nondegenerate georeference")
    selected_area = satellite_area.prepare_area(
        spec.get("_aoi"), crs, transform, width, height, bounds=spec.get("bounds")
    )
    source_window, transform = selected_area.window, selected_area.transform
    width, height = int(source_window.width), int(source_window.height)
    memory_mb = float(spec.get("working_memory_mb", 128))
    requested_tile = int(spec.get("tile_size", 256))
    if not np.isfinite(memory_mb) or not 1 <= memory_mb <= 1024 or not 1 <= requested_tile <= 1024:
        raise ValueError("hyperspectral memory and tile size must be within 1..1024")
    workspace = int(memory_mb * 1024**2)
    itemsize = max(4, dataset.dtype.itemsize)
    tile_size = max(1, min(requested_tile, int(np.sqrt(workspace / (8 * count * itemsize)))))
    batch_size = max(1, min(count, workspace // (8 * tile_size**2 * itemsize)))
    calibration = spec.get("calibration", {})
    scale = _array(
        calibration.get("scale", dataset.attrs.get("scale_factor")),
        count,
        name="scale",
        default=1 / 65535 if sensor == "PRISMA" else 1,
    )
    offset = _array(
        calibration.get("offset", dataset.attrs.get("add_offset")), count, name="offset", default=0
    )
    if quantity == "mineral_identification" and (np.any(scale != 1) or np.any(offset != 0)):
        raise ValueError("categorical mineral identifiers cannot be calibrated as reflectance")
    nodata = dataset.attrs.get(
        "_FillValue", dataset.attrs.get("fill_value", -9999 if sensor == "EMIT" else 0)
    )
    bad = np.zeros(count, dtype=bool) if bad is None else np.asarray(bad, dtype=bool)
    if len(bad) != count:
        raise ValueError("bad-band metadata length differs from the cube")
    native = float(spec.get("native_resolution_m", 60 if sensor == "EMIT" else 30))
    destination = output / f"{product_name or sensor + '_' + dataset_name.rsplit('/', 1)[-1]}.tif"
    chosen = (
        selection.band_indices(spec, destination.stem, wavelengths, bad, count)
        if wavelengths is not None
        else list(range(count))
    )
    output_count = len(chosen)
    if not output_count:
        raise ValueError("selected spectral product has no requested band dependencies")
    tile_size = max(1, min(requested_tile, int(np.sqrt(workspace / (8 * output_count * itemsize)))))
    batch_size = max(1, min(output_count, workspace // (8 * tile_size**2 * itemsize)))
    qa_dataset, qa_axis, qa_valid = quality if quality is not None else (None, band_axis, [0])
    qa_bands = spec.get("quality", {}).get("bands")
    if qa_dataset is not None:
        qa_shape = [
            size
            for axis, size in enumerate(qa_dataset.shape)
            if qa_dataset.ndim == 2 or axis != qa_axis
        ]
        if qa_shape != shape:
            raise ValueError("quality data do not align to the source cube")
        qa_count = qa_dataset.shape[qa_axis] if qa_dataset.ndim == 3 else 1
        if qa_bands is not None and (
            not qa_bands or any(int(i) != i or not 1 <= i <= qa_count for i in qa_bands)
        ):
            raise ValueError("quality bands must be declared 1-based indices within the QA cube")
        if qa_bands is None and qa_dataset.ndim == 3 and qa_count != count:
            raise ValueError("a separate QA flag cube requires explicit quality.bands")
    counts = [0] * output_count
    if band_mask is not None and (
        band_mask.ndim != 3 or list(band_mask.shape[:2]) != shape or band_mask.shape[2] * 8 < count
    ):
        raise ValueError("packed EMIT band mask does not align to the source cube")
    with (
        rasterio.Env(GDAL_CACHEMAX=workspace),
        rasterio.open(
            destination,
            "w",
            **_profile(
                width,
                height,
                output_count,
                crs,
                transform,
                categorical=quantity == "mineral_identification",
            ),
        ) as target,
    ):
        for window in common.windows(width, height, tile_size=tile_size):
            source_tile = Window.from_slices(
                (
                    window.row_off + source_window.row_off,
                    window.row_off + source_window.row_off + window.height,
                ),
                (
                    window.col_off + source_window.col_off,
                    window.col_off + source_window.col_off + window.width,
                ),
            )
            rows, columns = source_tile.toslices()

            def read_block(
                variable,
                start,
                stop,
                axis,
                read_window=source_tile,
                row_slice=rows,
                column_slice=columns,
            ):
                bands = slice(start, stop)
                return (
                    _glt_block(variable, bands, glt_x, glt_y, read_window, band_axis=axis)
                    if glt_x is not None
                    else _cube_block(variable, bands, row_slice, column_slice, band_axis=axis)
                )

            def read_selected(variable, indices, axis):
                batches = np.split(
                    np.asarray(indices, dtype=int), np.flatnonzero(np.diff(indices) != 1) + 1
                )
                return np.concatenate(
                    [
                        read_block(variable, int(group[0]), int(group[-1]) + 1, axis)
                        for group in batches
                    ],
                    axis=2,
                )

            shared_quality = None
            if qa_dataset is not None and (qa_bands or qa_dataset.ndim == 2):
                indices = [int(i) - 1 for i in qa_bands] if qa_bands else [0]
                start = min(indices)
                quality_values = read_block(qa_dataset, start, max(indices) + 1, qa_axis)
                shared_quality = np.all(
                    np.isin(quality_values[..., np.asarray(indices) - start], qa_valid), axis=2
                )
                del quality_values
            for start in range(0, output_count, batch_size):
                chosen_batch = chosen[start : start + batch_size]
                cube = read_selected(dataset, chosen_batch, band_axis)
                quality_cube = (
                    read_selected(qa_dataset, chosen_batch, qa_axis)
                    if qa_dataset is not None and shared_quality is None
                    else None
                )
                packed_indices = sorted({index // 8 for index in chosen_batch})
                packed_cube = (
                    read_selected(band_mask, packed_indices, 2) if band_mask is not None else None
                )
                for local_index, index in enumerate(chosen_batch):
                    valid = satellite_area.valid_pixels(selected_area, window)
                    if shared_quality is not None:
                        valid &= shared_quality
                    if quality_cube is not None:
                        valid &= np.isin(quality_cube[..., local_index], qa_valid)
                    if packed_cube is not None:
                        packed = packed_cube[..., packed_indices.index(index // 8)]
                        available = np.isfinite(packed)
                        good_band = available & (
                            (
                                np.where(available, packed, 0).astype("uint8")
                                & (1 << (7 - index % 8))
                            )
                            == 0
                        )
                        valid = good_band if valid is None else valid & good_band
                    values, good = _calibrate(
                        cube[..., local_index],
                        scale[index],
                        offset[index],
                        nodata=nodata,
                        valid=valid,
                        bad=bad[index],
                    )
                    if quantity in {"reflectance_uncertainty", "mineral_uncertainty"} and np.any(
                        (values < 0) & (values != -9999)
                    ):
                        raise ValueError("reported standard deviations cannot be negative")
                    if quantity == "mineral_identification" and np.any(
                        (values != -9999) & (values != np.floor(values))
                    ):
                        raise ValueError("mineral identifiers must be integer class codes")
                    target.write(
                        values.astype("int32") if quantity == "mineral_identification" else values,
                        start + local_index + 1,
                        window=window,
                    )
                    counts[start + local_index] += good
                del cube, quality_cube, packed_cube
        for output_index, index in enumerate(chosen):
            target.set_band_description(output_index + 1, f"{dataset_name} band {index + 1}")
            target.set_band_unit(
                output_index + 1, "class_code" if quantity == "mineral_identification" else "1"
            )
            tags = {"bad_band": bool(bad[index])}
            if wavelengths is not None and fwhm is not None:
                tags.update(wavelength_um=float(wavelengths[index]), fwhm_um=float(fwhm[index]))
            target.update_tags(output_index + 1, **tags)
    if not any(counts) and quantity not in {"reflectance_uncertainty", "mineral_uncertainty"}:
        raise common.NoUsableData(f"{dataset_name} has no valid measurements in the requested area")
    companions = ()
    if legend is not None:
        legend_path = destination.with_suffix(".legend.json")
        legend_path.write_text(json.dumps(legend, ensure_ascii=False, indent=2), encoding="utf8")
        companions = (legend_path,)
    source_hash = spec["_source_hashes"][str(Path(source).resolve())]
    bands = [
        _band(
            source,
            dataset_name,
            i,
            quantity=quantity,
            native=native,
            source_hash=source_hash,
            wavelength=None if wavelengths is None else wavelengths[i],
            fwhm=None if fwhm is None else fwhm[i],
            bad=bad[i],
        )
        for i in chosen
    ]
    return _publish(
        destination,
        spec,
        sources,
        bands,
        quantity,
        screened=qa_dataset is not None,
        parameters={
            "dataset": dataset_name,
            "source_axis_order": "row,band,column" if band_axis == 1 else "row,column,band",
            "scale": scale[chosen].tolist(),
            "offset": offset[chosen].tolist(),
            "source_band_indices": [i + 1 for i in chosen],
            "valid_pixels_by_band": counts,
            "glt_index_base": 1 if glt_x is not None else None,
            "quality": spec.get("quality"),
            "quality_dataset": qa_dataset.name if qa_dataset is not None else None,
            "quality_valid_values": qa_valid if qa_dataset is not None else None,
            "packed_band_mask_dataset": band_mask.name if band_mask is not None else None,
            "class_legend": legend,
            "area": satellite_area.declaration(selected_area),
            "requested_bounds": spec.get("bounds"),
            "provider_grid_window": [
                int(source_window.col_off),
                int(source_window.row_off),
                width,
                height,
            ],
            "working_memory_mb": memory_mb,
            "resolved_tile_size": tile_size,
            "spectral_batch_size": batch_size,
        },
        glt=glt_x is not None,
        companions=companions,
    )


def _prisma(file, spec, output, source, sources):
    products = []
    for region in spec.get("regions", ("VNIR", "SWIR")):
        if region not in {"VNIR", "SWIR"}:
            raise ValueError("PRISMA regions must be VNIR or SWIR")
        if f"PRISMA_{region}_Cube" not in spec["_selection"]["needed"]:
            continue
        dataset_name = spec.get("datasets", {}).get(region, f"{_PRISMA}/{region}_Cube")
        dataset = file[dataset_name]
        count = dataset.shape[1]
        attrs = {**file.attrs, **dataset.attrs}
        native_calibration = {}
        low_key, high_key = f"L2Scale{region.title()}Min", f"L2Scale{region.title()}Max"
        if low_key in attrs or high_key in attrs:
            if low_key not in attrs or high_key not in attrs:
                raise ValueError("PRISMA calibration range is incomplete")
            low, high = float(attrs[low_key]), float(attrs[high_key])
            if not np.isfinite([low, high]).all() or high <= low:
                raise ValueError("PRISMA calibration range must increase")
            native_calibration = {"scale": (high - low) / 65535, "offset": low}
        wavelengths = (
            _array(attrs.get(f"List_Cw_{region.title()}"), count, name=f"{region} wavelengths")
            / 1000
        )
        fwhm = _array(attrs.get(f"List_Fwhm_{region.title()}"), count, name=f"{region} FWHM") / 1000
        bad = (wavelengths <= 0) | (fwhm <= 0)
        qa = file.get(f"{_PRISMA}/{region}_PIXEL_L2_ERR_MATRIX")
        quality = (qa, 1, [0]) if qa is not None else None
        products.append(
            _h5_product(
                file,
                dataset_name,
                {**spec, "calibration": {**native_calibration, **spec.get("calibration", {})}},
                output,
                source=source,
                sources=sources,
                band_axis=1,
                product_name=f"PRISMA_{region}_Cube",
                wavelengths=wavelengths,
                fwhm=fwhm,
                bad=bad,
                quality=quality,
            )
        )
    return products


def _link_uncertainty(product, uncertainty_product):
    contract = common.verify_product(product)
    uncertainty = common.verify_product(uncertainty_product)
    if contract.provenance.parameters["grid"] != uncertainty.provenance.parameters["grid"]:
        raise ValueError("uncertainty raster grid differs from its science product")
    path = Path(uncertainty_product["path"])
    quantities = tuple(
        q.model_copy(
            update={
                "uncertainty": UncertaintyDeclaration(
                    kind="standard_deviation",
                    unit=q.unit,
                    field=path.name,
                    basis="Provider per-pixel uncertainty; no independent validation or coverage probability asserted",
                )
            }
        )
        for q in contract.quantities
    )
    contract = contract.model_copy(
        update={
            "quantities": quantities,
            "provenance": contract.provenance.model_copy(
                update={
                    "payloads": (
                        *contract.provenance.payloads,
                        HashedAsset(
                            name=path.name, path=path.name, sha256=uncertainty_product["sha256"]
                        ),
                    )
                }
            ),
        }
    )
    contract_path = Path(product["contract"])
    contract_path.write_text(contract.model_dump_json(indent=2), encoding="utf8")
    product["contract_sha256"] = sha256_file(contract_path)


def _emit(file, spec, output, source, sources, stack, *, base):
    from datetime import datetime

    spec = dict(spec)
    provider_time = _plain(file.attrs.get("time_coverage_start"))
    provider_version = _plain(file.attrs.get("product_version"))
    if provider_time:
        if spec.get("acquisition_time") and datetime.fromisoformat(
            spec["acquisition_time"]
        ) != datetime.fromisoformat(provider_time):
            raise ValueError("EMIT acquisition time conflicts with the provider metadata")
        spec["acquisition_time"] = provider_time
    if provider_version:
        normalized = str(provider_version).upper().removeprefix("V").zfill(3)
        if (
            spec.get("version")
            and str(spec["version"]).upper().removeprefix("V").zfill(3) != normalized
        ):
            raise ValueError("EMIT version conflicts with the provider metadata")
        spec["version"] = normalized
    product = spec["product"].upper()
    datasets = spec.get("datasets", {})
    glt = (
        stack.enter_context(
            _h5_module().File(common.resolve_path(spec["geolocation"], base=base), "r")
        )
        if spec.get("geolocation")
        else file
    )
    qa_spec = spec.get("quality")
    quality = None
    if qa_spec:
        qa_file = stack.enter_context(
            _h5_module().File(
                common.resolve_path(qa_spec.get("source", str(source)), base=base), "r"
            )
        )
        quality = (
            qa_file[qa_spec["dataset"]],
            int(qa_spec.get("band_axis", 2)),
            qa_spec.get("valid_values", [0]),
        )
    products = []
    packed = None
    if spec.get("band_mask"):
        mask_spec = spec["band_mask"]
        mask_file = stack.enter_context(
            _h5_module().File(common.resolve_path(mask_spec["source"], base=base), "r")
        )
        packed = mask_file[mask_spec.get("dataset", "band_mask")]
    if product in {"L2A", "L2A_RFL", "L2ARFL"}:
        variable = datasets.get("reflectance", "reflectance")
        count = file[variable].shape[2]
        wavelengths = (
            _array(file["sensor_band_parameters/wavelengths"][...], count, name="EMIT wavelengths")
            / 1000
        )
        fwhm = _array(file["sensor_band_parameters/fwhm"][...], count, name="EMIT FWHM") / 1000
        good = file.get("sensor_band_parameters/good_wavelengths")
        bad = np.asarray(good[...]) == 0 if good is not None else (wavelengths <= 0) | (fwhm <= 0)
        products.append(
            _h5_product(
                file,
                variable,
                spec,
                output,
                source=source,
                sources=sources,
                wavelengths=wavelengths,
                fwhm=fwhm,
                bad=bad,
                quality=quality,
                band_mask=packed,
                glt_file=glt,
                product_name="EMIT_reflectance",
            )
        )
        uncertainty = spec.get("uncertainty")
        if uncertainty:
            unc_file = stack.enter_context(
                _h5_module().File(common.resolve_path(uncertainty["source"], base=base), "r")
            )
            unc_name = uncertainty.get("dataset", "reflectance_uncertainty")
            if unc_file[unc_name].shape != file[variable].shape:
                raise ValueError("EMIT reflectance uncertainty does not align to reflectance")
            products.append(
                _h5_product(
                    unc_file,
                    unc_name,
                    {**spec, "calibration": uncertainty.get("calibration", {})},
                    output,
                    source=Path(unc_file.filename),
                    sources=sources,
                    quantity="reflectance_uncertainty",
                    wavelengths=wavelengths,
                    fwhm=fwhm,
                    bad=bad,
                    quality=quality,
                    band_mask=packed,
                    glt_file=glt,
                    product_name="EMIT_reflectance_uncertainty",
                )
            )
    elif product in {"L2B", "L2B_MIN", "L2BMIN"}:
        legend = None
        if "mineral_metadata" in file:
            legend = {key: _plain(value[...]) for key, value in file["mineral_metadata"].items()}
            legend["code_basis"] = (
                "Original provider codes and metadata retained; no local mineral renaming or grade conversion"
            )
        for group in (1, 2):
            for suffix, quantity in (
                ("mineral_id", "mineral_identification"),
                ("band_depth", "mineral_band_depth"),
            ):
                name = datasets.get(f"group_{group}_{suffix}", f"group_{group}_{suffix}")
                if f"EMIT_group_{group}_{suffix}" not in spec["_selection"]["needed"]:
                    continue
                products.append(
                    _h5_product(
                        file,
                        name,
                        spec,
                        output,
                        source=source,
                        sources=sources,
                        quantity=quantity,
                        quality=quality,
                        glt_file=glt,
                        legend=legend if suffix == "mineral_id" else None,
                        product_name=f"EMIT_group_{group}_{suffix}",
                    )
                )
        uncertainty = spec.get("uncertainty")
        if uncertainty:
            unc_file = stack.enter_context(
                _h5_module().File(common.resolve_path(uncertainty["source"], base=base), "r")
            )
            for group in (1, 2):
                for suffix, quantity in (
                    ("band_depth_unc", "mineral_uncertainty"),
                    ("fit", "mineral_fit"),
                ):
                    name = f"group_{group}_{suffix}"
                    if f"EMIT_{name}" not in spec["_selection"]["needed"]:
                        continue
                    if unc_file[name].shape != file[f"group_{group}_band_depth"].shape:
                        raise ValueError(
                            "EMIT mineral uncertainty does not align to mineral product"
                        )
                    products.append(
                        _h5_product(
                            unc_file,
                            name,
                            {**spec, "calibration": uncertainty.get("calibration", {})},
                            output,
                            source=Path(unc_file.filename),
                            sources=sources,
                            quantity=quantity,
                            quality=quality,
                            glt_file=glt,
                        )
                    )
    else:
        raise ValueError("EMIT product must be L2A reflectance or L2B mineral identification")
    return products


def process_scene(spec: dict, output_dir: Path, *, base: Path, aoi=None) -> dict:
    """Normalize declared local provider products without a network request or mineral scoring."""
    spec = {**spec, "sensor": str(spec["sensor"]).upper(), "_aoi": aoi}
    sources = source_paths(spec, base=base)
    if not sources or not all(path.is_file() for path in sources):
        raise ValueError("all declared hyperspectral sources must exist")
    spec["_source_hashes"] = {str(path): sha256_file(path) for path in sources}
    sensor = spec["sensor"]
    if sensor not in {"ENMAP", "PRISMA", "EMIT"}:
        raise ValueError(f"unsupported hyperspectral sensor: {sensor}")
    product = str(spec["product"]).upper()
    if sensor == "ENMAP" and product not in {"L2A", "ENMAP_L2A"}:
        raise ValueError("EnMAP adapter requires L2A surface reflectance")
    if sensor == "PRISMA" and product not in {"L2D", "PRISMA_L2D"}:
        raise ValueError("PRISMA adapter requires geocoded L2D surface reflectance")
    spec["_selection"] = selection.plan(spec)
    output = _safe_output(Path(output_dir), sources)
    chosen = spec["_selection"]
    with TemporaryDirectory(dir=output, prefix="spectral-inputs-") as temporary:
        working = Path(temporary)
        if sensor == "ENMAP":
            normalized = _enmap(spec, working, base=base)
        else:
            source = common.resolve_path(spec["source"], base=base)
            with ExitStack() as stack:
                file = stack.enter_context(_h5_module().File(source, "r"))
                normalized = (
                    _prisma(file, spec, working, source, sources)
                    if sensor == "PRISMA"
                    else _emit(file, spec, working, source, sources, stack, base=base)
                )
        by_name = {record["name"]: record for record in normalized}
        pairs = [
            ("EMIT_reflectance", "EMIT_reflectance_uncertainty"),
            *(
                (f"EMIT_group_{group}_band_depth", f"EMIT_group_{group}_band_depth_unc")
                for group in (1, 2)
            ),
        ]
        for science, error in pairs:
            if science in by_name and error in by_name:
                _link_uncertainty(by_name[science], by_name[error])
        products = []
        retained = set(chosen["requested"])
        for science, error in pairs:
            if science in retained and error in by_name:
                retained.add(error)
        for record in normalized:
            if record["name"] in retained:
                products.append(selection.copy_product(record, output))
        if chosen["context"] in chosen["requested"]:
            parent = by_name.get(chosen["context_source"])
            if parent is None:
                raise common.NoUsableData(
                    "no VNIR product is available for requested visible context"
                )
            context = selection.visible_context(parent, output, chosen["context"])
            dependencies = []
            if "EMIT_reflectance_uncertainty" in by_name:
                dependencies.append(by_name["EMIT_reflectance_uncertainty"])
            products.append(selection.bind_dependencies(context, dependencies, output))
        if chosen["analyses"]:
            from mining_pipeline.core.remote_sensing.spectral_features import continuum_band_depth

            for definition in chosen["analyses"]:
                parent = by_name[definition["product_name"]]
                feature = continuum_band_depth(parent, definition, output)
                dependencies = [parent]
                if "EMIT_reflectance_uncertainty" in by_name:
                    dependencies.append(by_name["EMIT_reflectance_uncertainty"])
                products.append(selection.bind_dependencies(feature, dependencies, output))
        if any(sha256_file(path) != spec["_source_hashes"][str(path)] for path in sources):
            raise ValueError("hyperspectral source changed during processing")
    contracts = [common.verify_product(record) for record in products]
    return {
        "products": products,
        "source_paths": [str(path) for path in sources],
        "limitations": list(
            dict.fromkeys(limit for contract in contracts for limit in contract.quality.limitations)
        ),
        "facts": {
            "sensor": sensor,
            "product": product,
            "product_count": len(products),
            "processing": "windowed provider calibration, quality masking and geolocation",
            "tile_size": spec.get("tile_size", 256),
            "dependency_plan": {
                "requested": sorted(chosen["requested"]),
                "source_products": sorted(chosen["needed"]),
                "source_bands_one_based": {
                    key: [i + 1 for i in values] for key, values in chosen["bands"].items()
                },
                "profile": spec.get("product_profile", "all"),
                "basis": "Only required good spectral bands are read. Three physical VNIR context bands substitute for a full cube under essentials without declared analyses; full cubes require explicit selection.",
            },
        },
    }
