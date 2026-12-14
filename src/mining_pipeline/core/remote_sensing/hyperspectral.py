"""Windowed EMIT reflectance and mineral product adapter.

Provider calibration, spectral sampling and geolocation remain distinct from mineral
interpretation. EMIT mineral identifiers stay categorical and retain their supplied legend.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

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


def source_paths(spec: dict, *, base: Path) -> tuple[Path, ...]:
    paths = []
    for key in ("source", "quality", "uncertainty", "geolocation", "band_mask"):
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


def _processing(sensor, product, quantity, bands, *, screened, limitations=()):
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
                "applied",
                "Provider 1-based GLT, nearest source pixel; no extrapolation",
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
        bands,
        screened=screened,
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
            float(spec.get("native_resolution_m", 60)),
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


def _h5_module():
    return common.h5py_module("Native EMIT")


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


def _h5_grid(file, spec):
    from affine import Affine
    from pyproj import CRS

    if "grid" in spec:
        grid = spec["grid"]
        return CRS.from_user_input(grid["crs"]), Affine(*grid["transform"])
    if "spatial_ref" not in file.attrs or "geotransform" not in file.attrs:
        raise ValueError("EMIT requires provider spatial_ref and geotransform or an explicit grid")
    return CRS.from_user_input(_plain(file.attrs["spatial_ref"])), Affine.from_gdal(
        *_array(file.attrs["geotransform"], 6, name="geotransform")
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
    glt_x = glt.get(spec.get("glt_x", "location/glt_x"))
    glt_y = glt.get(spec.get("glt_y", "location/glt_y"))
    if glt_x is None or glt_y is None:
        raise ValueError("EMIT needs the provider GLT; raw swath indices are not map coordinates")
    if glt_x.ndim != 2 or glt_x.shape != glt_y.shape:
        raise ValueError("EMIT GLT x/y grids differ")
    height, width = glt_x.shape
    crs, transform = _h5_grid(glt, spec)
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
        default=1,
    )
    offset = _array(
        calibration.get("offset", dataset.attrs.get("add_offset")), count, name="offset", default=0
    )
    if quantity == "mineral_identification" and (np.any(scale != 1) or np.any(offset != 0)):
        raise ValueError("categorical mineral identifiers cannot be calibrated as reflectance")
    nodata = dataset.attrs.get("_FillValue", dataset.attrs.get("fill_value", -9999))
    bad = np.zeros(count, dtype=bool) if bad is None else np.asarray(bad, dtype=bool)
    if len(bad) != count:
        raise ValueError("bad-band metadata length differs from the cube")
    native = float(spec.get("native_resolution_m", 60))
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

            def read_block(variable, start, stop, axis, read_window=source_tile):
                return _glt_block(
                    variable, slice(start, stop), glt_x, glt_y, read_window, band_axis=axis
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
            "glt_index_base": 1,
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
        companions=companions,
    )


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


#: Global attributes that every EMIT granule of one acquisition carries with the same value: the
#: reflectance, its uncertainty and mask and the mineral products and their uncertainty of one
#: flight line. The detector's dimensions recur on every orbit, so equal array shapes cannot tell a
#: companion file of another flight from the reflectance's own.
EMIT_IDENTITY = (
    "flight_line",
    "time_coverage_start",
    "time_coverage_end",
    "product_version",
    "spatial_ref",
    "geotransform",
)
_WAVELENGTHS = "sensor_band_parameters/wavelengths"
_MASK_LEGEND = "sensor_band_parameters/mask_bands"


def _identity_value(file, key: str):
    from datetime import datetime

    value = _plain(file.attrs.get(key))
    if value is None or value == "" or value == []:
        return None
    if key.startswith("time_coverage"):
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return str(value)
    if key == "product_version":
        return str(value).upper().removeprefix("V").zfill(3)
    if key == "geotransform":
        return tuple(float(v) for v in np.asarray(value, dtype=float).ravel())
    return value


def companion_identity(primary, companion, role: str, *, spectral: bool) -> dict:
    """Refuse a companion file whose recorded acquisition differs from the primary file's.

    Each identifier both files record must agree; one either file lacks is listed as not
    verified, never taken as agreement. A companion with spectral bands must list the primary's
    wavelengths in the primary's order.
    """

    name = Path(companion.filename).name
    verified, unverified = [], []
    for key in EMIT_IDENTITY:
        mine, theirs = _identity_value(primary, key), _identity_value(companion, key)
        if mine is None or theirs is None:
            unverified.append(key)
            continue
        if mine != theirs:
            raise ValueError(
                f"EMIT {role} file {name} is from another acquisition than the reflectance: its "
                f"{key} is {_plain(companion.attrs.get(key))!r}, the primary file's "
                f"{_plain(primary.attrs.get(key))!r}"
            )
        verified.append(key)
    if spectral:
        if _WAVELENGTHS in primary and _WAVELENGTHS in companion:
            mine = np.asarray(primary[_WAVELENGTHS][...], dtype=float)
            theirs = np.asarray(companion[_WAVELENGTHS][...], dtype=float)
            if mine.shape != theirs.shape or not np.array_equal(mine, theirs):
                raise ValueError(
                    f"EMIT {role} file {name} lists other wavelengths or another band order than "
                    "the reflectance"
                )
            verified.append("wavelengths")
        else:
            unverified.append("wavelengths")
    return {"role": role, "file": name, "verified": verified, "unverified": unverified}


def _quality_flags(qa_file, qa_spec: dict) -> None:
    """Refuse declared quality bands that the mask's own legend names as no flag."""

    if _MASK_LEGEND not in qa_file:
        return
    legend = [str(_plain(v)) for v in qa_file[_MASK_LEGEND][...]]
    bands = qa_spec.get("bands") or range(1, len(legend) + 1)
    for band in bands:
        label = legend[int(band) - 1] if 1 <= int(band) <= len(legend) else None
        if label is None or "flag" not in label.casefold():
            raise ValueError(
                f"EMIT quality band {band} of {Path(qa_file.filename).name} is {label!r} in the "
                "mask's legend, not a flag: a continuous quantity cannot screen pixels by value"
            )


def _emit(file, spec, output, source, sources, stack, *, base, companions: list):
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
    reflectance = product in {"L2A", "L2A_RFL", "L2ARFL"}
    datasets = spec.get("datasets", {})

    def companion(path, role: str, *, spectral: bool = False):
        opened = stack.enter_context(_h5_module().File(path, "r"))
        if Path(path).resolve() != Path(source).resolve():
            companions.append(companion_identity(file, opened, role, spectral=spectral))
        return opened

    glt = (
        companion(common.resolve_path(spec["geolocation"], base=base), "geolocation")
        if spec.get("geolocation")
        else file
    )
    qa_spec = spec.get("quality")
    quality = None
    if qa_spec:
        qa_file = companion(
            common.resolve_path(qa_spec.get("source", str(source)), base=base), "quality"
        )
        _quality_flags(qa_file, qa_spec)
        quality = (
            qa_file[qa_spec["dataset"]],
            int(qa_spec.get("band_axis", 2)),
            qa_spec.get("valid_values", [0]),
        )
    products = []
    packed = None
    if spec.get("band_mask"):
        mask_spec = spec["band_mask"]
        mask_file = companion(common.resolve_path(mask_spec["source"], base=base), "band_mask")
        packed = mask_file[mask_spec.get("dataset", "band_mask")]
    if reflectance:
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
            unc_file = companion(
                common.resolve_path(uncertainty["source"], base=base), "uncertainty", spectral=True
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
                        legend={**legend, "product_group": group}
                        if legend is not None and suffix == "mineral_id"
                        else None,
                        product_name=f"EMIT_group_{group}_{suffix}",
                    )
                )
        uncertainty = spec.get("uncertainty")
        if uncertainty:
            unc_file = companion(
                common.resolve_path(uncertainty["source"], base=base), "uncertainty"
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
    if sensor != "EMIT":
        raise ValueError(f"unsupported hyperspectral sensor: {sensor}")
    product = str(spec["product"]).upper()
    spec["_selection"] = selection.plan(spec)
    output = _safe_output(Path(output_dir), sources)
    chosen = spec["_selection"]
    with TemporaryDirectory(dir=output, prefix="spectral-inputs-") as temporary:
        working = Path(temporary)
        source = common.resolve_path(spec["source"], base=base)
        companions: list[dict] = []
        with ExitStack() as stack:
            file = stack.enter_context(_h5_module().File(source, "r"))
            normalized = _emit(
                file, spec, working, source, sources, stack, base=base, companions=companions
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
            "companions": companions,
            "companion_basis": "each companion file's recorded flight line, acquisition times, "
            "product version, grid and (for spectral files) wavelengths must equal the primary "
            "file's; an identifier either file lacks is listed as not verified",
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
