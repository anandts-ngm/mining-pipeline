"""Clip-to-AOI and Cloud-Optimized-GeoTIFF writers for Phase 02 deliverables.

Kept out of ``crs.py`` so the heavy rasterio import stays lazy and the CRS module
stays focused on audit/transform. Phase 02 routes every raster through
clip -> reproject -> COG; these are the clip and COG-write primitives.

The COG driver (verified available: rasterio 1.5 / GDAL 3.12) writes internal tiling,
internal overviews and compression in one ``rasterio.shutil.copy`` step.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

#: COG internal tile/block size in pixels. A raster smaller than this legitimately
#: has *no* internal overviews yet is still a valid COG - :func:`is_cog` accounts for that.
COG_BLOCKSIZE = 512
METADATA_TAG = "mining_pipeline_raster_metadata"


def metadata_namespaces(source):
    """User metadata for dataset (index 0) and bands, including archived namespaces.

    GDAL 3.12's all-domain CreateCopy drops the default band namespace. COGs
    therefore retain ordinary tags natively and archive custom domains in one
    ordinary dataset tag. Readers of custom domains must use this accessor.
    """
    import json

    archived = json.loads(source.tags().get(METADATA_TAG, "{}"))
    result = []
    for index in range(source.count + 1):
        domains = dict(archived.get(str(index), {}))
        for namespace in ["", *source.tag_namespaces(index)]:
            if namespace in ("IMAGE_STRUCTURE", "DERIVED_SUBDATASETS"):
                continue
            tags = source.tags(index, ns=namespace)
            tags.pop(METADATA_TAG, None)
            if tags:
                domains[namespace] = tags
        result.append(domains)
    return result


def metadata_archive(source, indexes=None):
    """Portable JSON of user namespaces, with selected bands renumbered."""
    import json

    bands = source.indexes if indexes is None else indexes
    namespaces = metadata_namespaces(source)
    return json.dumps(
        {str(i): namespaces[j] for i, j in enumerate([0, *bands])},
        sort_keys=True,
        separators=(",", ":"),
    )


def read_physical(dataset, indexes=1, **kwargs):
    """Read masked physical values: stored value * band scale + band offset."""
    import numpy as np

    data = dataset.read(indexes, masked=True, **kwargs).astype("float64")
    bands = [indexes] if isinstance(indexes, int) else list(indexes)
    scales = np.array([dataset.scales[i - 1] for i in bands])
    offsets = np.array([dataset.offsets[i - 1] for i in bands])
    shape = () if isinstance(indexes, int) else (-1, 1, 1)
    return np.ma.masked_invalid(data * scales.reshape(shape) + offsets.reshape(shape))


def elevation_unit_factor(dataset):
    """Declared elevation-unit conversion to metres; legacy missing units use the terrain contract."""
    from pyproj import CRS

    unit = dataset.units[0]
    if not unit and dataset.crs:
        for component in CRS(dataset.crs).sub_crs_list:
            if component.is_vertical:
                return component.axis_info[0].unit_conversion_factor
    if not unit:
        return 1.0
    factors = {
        "m": 1.0,
        "metre": 1.0,
        "meter": 1.0,
        "metres": 1.0,
        "meters": 1.0,
        "ft": 0.3048,
        "foot": 0.3048,
        "feet": 0.3048,
        "international foot": 0.3048,
        "us survey foot": 1200 / 3937,
        "us_survey_foot": 1200 / 3937,
    }
    if unit.casefold() not in factors:
        raise ValueError(f"unsupported elevation unit: {unit!r}")
    return factors[unit.casefold()]


def read_elevation(dataset, **kwargs):
    from mining_pipeline.core.terrain.global_dem import validate_terrain_source

    validate_terrain_source(dataset)
    return read_physical(dataset, **kwargs) * elevation_unit_factor(dataset)


def source_contract(source):
    """Record source calibration and datum as provenance, not as a derived band's calibration."""
    import json

    metadata = json.loads(metadata_archive(source))
    previous = metadata.get("0", {}).get("", {}).pop("source_raster_contract", None)
    return json.dumps(
        {
            "path": str(source.name),
            "crs": source.crs.to_wkt() if source.crs else None,
            "scales": source.scales,
            "offsets": source.offsets,
            "units": source.units,
            "metadata": metadata,
            "parent": json.loads(previous) if previous else None,
            "undeclared_elevation_unit_policy": "terrain consumers require metres; undeclared units retain that assumption",
        },
        sort_keys=True,
    )


def copy_metadata(source, destination, indexes=None, *, namespaces=None, grid_changed=False):
    """Copy scientific band metadata and user namespaces, excluding driver state."""
    bands = list(source.indexes if indexes is None else indexes)
    destination.scales = tuple(source.scales[i - 1] for i in bands)
    destination.offsets = tuple(source.offsets[i - 1] for i in bands)
    destination.descriptions = tuple(source.descriptions[i - 1] for i in bands)
    destination.colorinterp = tuple(source.colorinterp[i - 1] for i in bands)
    for out_index, source_index in enumerate(bands, 1):
        unit = source.units[source_index - 1]
        if unit:
            destination.set_band_unit(out_index, unit)
        try:
            colours = source.colormap(source_index)
        except ValueError:
            pass
        else:
            destination.write_colormap(out_index, colours)
    namespaces = metadata_namespaces(source) if namespaces is None else namespaces
    for source_index, out_index in [(0, 0), *zip(bands, range(1, len(bands) + 1), strict=True)]:
        for namespace, tags in namespaces[source_index].items():
            if grid_changed and namespace in ("RPC", "GEOLOCATION"):
                continue
            if grid_changed:
                tags = {
                    key: value for key, value in tags.items() if not key.startswith("STATISTICS_")
                }
            if tags:
                destination.update_tags(out_index, ns=namespace, **tags)
    if grid_changed:
        destination.update_tags(source_raster_contract=source_contract(source))


def uses_dataset_mask(source):
    from rasterio.enums import MaskFlags

    return source.nodata is None or any(
        MaskFlags.per_dataset in flags for flags in source.mask_flag_enums
    )


@contextmanager
def warp_source(source):
    """Give GDAL the explicit source mask precedence over an obsolete nodata code."""
    import tempfile
    from xml.etree import ElementTree as ET

    import rasterio
    import rasterio.shutil as rio_shutil  # ty: ignore[unresolved-import]
    from rasterio.enums import MaskFlags

    if source.nodata is None or not any(
        MaskFlags.per_dataset in flags for flags in source.mask_flag_enums
    ):
        yield source
        return
    with tempfile.TemporaryDirectory(prefix="warp-mask-") as temp:
        path = Path(temp) / "masked.vrt"
        rio_shutil.copy(source, path, driver="VRT")
        document = ET.parse(path)
        for band in document.getroot().findall("VRTRasterBand"):
            for node in band.findall("NoDataValue"):
                band.remove(node)
            for child in band:
                for node in child.findall("NODATA"):
                    child.remove(node)
        document.write(path, encoding="utf-8")
        with rasterio.open(path) as view:
            yield view


def write_masked(destination, data, *, window=None, dataset_mask=True):
    """Write masked raw values without treating measured zero as missing."""
    import numpy as np
    from rasterio.enums import ColorInterp, MaskFlags

    # A received raster's mask may call NaN or infinity valid even when a finite
    # nodata code is declared. They cannot provide scientific pixel support.
    masks = np.ma.getmaskarray(data) | ~np.isfinite(np.ma.getdata(data))
    data = np.ma.array(data, mask=masks, copy=False)
    if data.ndim == 2:
        data, masks = data[None], masks[None]
    support_masks = masks[
        [i for i, kind in enumerate(destination.colorinterp) if kind != ColorInterp.alpha]
    ]
    fill = destination.nodata if destination.nodata is not None else 0
    if dataset_mask and not np.all(support_masks == support_masks[0]):
        full_write = window is None and data.shape[1:] == (
            destination.height,
            destination.width,
        )
        shared_mask_exists = any(
            MaskFlags.per_dataset in flags for flags in destination.mask_flag_enums
        )
        if not full_write or shared_mask_exists:
            raise ValueError(
                "Differing band masks require a full raster write without an existing shared mask"
            )
        if destination.nodata is None:
            raise ValueError(
                "GeoTIFF shared mask cannot represent differing band masks without nodata"
            )
        if np.any((~masks) & (np.ma.getdata(data) == fill)):
            raise ValueError(
                "Per-band nodata would discard valid measurements equal to the nodata code"
            )
        # A shared mask would override each band's nodata. Only a complete new
        # image can safely select per-band nodata before any shared mask exists.
        dataset_mask = False
    values = data.filled(fill)
    if np.issubdtype(np.dtype(destination.dtypes[0]), np.integer):
        values = np.rint(values)
    destination.write(values.astype(destination.dtypes[0]), window=window)
    if dataset_mask:
        destination.write_mask((~support_masks[0]).astype("uint8") * 255, window=window)


def merge_rasters(sources, destination, **kwargs):
    """Bounded-memory first-valid mosaic with separate occupancy from measured values.

    Scratch occupancy bands prevent a valid zero from becoming a gap or being
    replaced by a later block. Source calibration must agree before raw codes mix.
    """
    import tempfile

    import numpy as np
    import rasterio
    from rasterio.merge import merge

    first = sources[0]
    for source in sources[1:]:
        if (source.count, source.dtypes, source.scales, source.offsets, source.units) != (
            first.count,
            first.dtypes,
            first.scales,
            first.offsets,
            first.units,
        ):
            raise ValueError("mosaic sources have incompatible band calibration or units")
        if source.crs != first.crs or source.tags().get("vertical_datum") != first.tags().get(
            "vertical_datum"
        ):
            raise ValueError("mosaic sources have incompatible CRS or vertical datum")
    import json

    count = first.count
    dataset_mask = any(uses_dataset_mask(source) for source in sources) or any(
        not (source.nodata == first.nodata or (np.isnan(source.nodata) and np.isnan(first.nodata)))
        for source in sources
    )
    all_metadata = [metadata_namespaces(source) for source in sources]
    common_metadata = []
    for index, domains in enumerate(all_metadata[0]):
        common_metadata.append(
            {
                namespace: {
                    key: value
                    for key, value in tags.items()
                    if all(
                        other[index].get(namespace, {}).get(key) == value for other in all_metadata
                    )
                }
                for namespace, tags in domains.items()
            }
        )

    def first_valid(merged, new, _merged_mask, new_mask, **_):
        valid = (~np.ma.getmaskarray(new)) & (merged[count:] == 0)
        np.copyto(merged[:count], new.data, where=valid)
        merged[count:][valid] = 1

    with tempfile.TemporaryDirectory(prefix="raster-merge-") as temp:
        scratch = Path(temp) / "occupied.tif"
        options = dict(kwargs.pop("dst_kwds", {}))
        options.pop("photometric", None)
        options.pop("alpha", None)
        merge(
            sources,
            dst_path=scratch,
            output_count=count * 2,
            method=first_valid,
            nodata=0,
            dst_kwds=options,
            **kwargs,
        )
        with rasterio.open(scratch) as merged:
            profile = dict(merged.profile, count=count, nodata=first.nodata)
            with rasterio.open(destination, "w", **profile) as output:
                for domains in common_metadata:
                    for namespace in list(domains):
                        if namespace in ("RPC", "GEOLOCATION"):
                            del domains[namespace]
                        else:
                            domains[namespace] = {
                                key: value
                                for key, value in domains[namespace].items()
                                if not key.startswith("STATISTICS_")
                            }
                copy_metadata(first, output, namespaces=common_metadata)
                output.update_tags(
                    mosaic_sources=json.dumps(
                        [
                            {
                                "path": str(source.name),
                                "metadata": json.loads(metadata_archive(source)),
                            }
                            for source in sources
                        ],
                        sort_keys=True,
                    )
                )
                for _, window in merged.block_windows(1):
                    values = merged.read(list(range(1, count + 1)), window=window)
                    valid = merged.read(list(range(count + 1, count * 2 + 1)), window=window) != 0
                    write_masked(
                        output,
                        np.ma.array(values, mask=~valid),
                        window=window,
                        dataset_mask=dataset_mask,
                    )
    return Path(destination)


def clip_to_aoi_raster(src: Path, dst: Path, aoi_geom_native, *, nodata=None) -> Path | None:
    """Clip a raster to ``aoi_geom_native`` (a shapely geometry **already in the
    raster's CRS**), writing a plain GeoTIFF. Preserves dtype/band-count/nodata.

    Returns the destination path, or ``None`` if the AOI does not overlap the raster
    (``rasterio.mask`` raises ``ValueError`` for a disjoint geometry when ``crop=True``).
    """
    import rasterio
    from rasterio.mask import mask as rio_mask
    from shapely.geometry import mapping

    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(src) as ds:
        nd = nodata if nodata is not None else ds.nodata
        try:
            data, transform = rio_mask(ds, [mapping(aoi_geom_native)], crop=True, filled=False)
        except ValueError as exc:
            if "do not overlap" in str(exc):
                return None
            raise
        profile = ds.profile.copy()
        profile.update(
            height=data.shape[1], width=data.shape[2], transform=transform, driver="GTiff"
        )
        if nd is not None:
            profile.update(nodata=nd)
        with rasterio.open(dst, "w", **profile) as out:
            copy_metadata(ds, out, grid_changed=True)
            write_masked(out, data, dataset_mask=uses_dataset_mask(ds))
    return dst


def write_cog(
    src: Path,
    dst: Path,
    *,
    compress: str,
    predictor: str | None = None,
    overview_resampling: str = "NEAREST",
    blocksize: int = COG_BLOCKSIZE,
    quality: int | None = None,
    num_threads: str = "ALL_CPUS",
) -> Path:
    """Convert a GeoTIFF to a Cloud-Optimized GeoTIFF (tiled + internal overviews +
    compression). ``predictor`` is passed to GDAL as a string ('2' int, '3' float).

    ``num_threads`` parallelises the compression and the overview build, which is the whole cost
    of this call on a campaign raster - a 732 Mpx terrain product took 38 seconds on one core.
    Lower it when several of these run at once, so they do not each claim the same machine.
    """
    import tempfile
    from xml.etree import ElementTree as ET

    import rasterio
    import rasterio.shutil as rio_shutil  # ty: ignore[unresolved-import]

    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    opts: dict[str, str] = {
        "driver": "COG",
        "BLOCKSIZE": str(blocksize),
        "COMPRESS": compress,
        "NUM_THREADS": num_threads,
        "OVERVIEW_RESAMPLING": overview_resampling,
        # A classic TIFF cannot address beyond 4 GB, and the driver only discovers that once the
        # write crosses it - reported as a bare "Write failed" with the partial file discarded.
        # Campaign-scale products pass 4 GB routinely: this project's orthomosaic is 5.6 gigapixels.
        # YES rather than IF_NEEDED because a compressed write cannot know its final size in
        # advance, which is exactly when IF_NEEDED guesses wrong.
        "BIGTIFF": "YES",
    }
    if predictor is not None:
        opts["PREDICTOR"] = str(predictor)
    if quality is not None:
        opts["QUALITY"] = str(quality)
    with tempfile.TemporaryDirectory(prefix="cog-metadata-") as temp:
        proxy = Path(temp) / "source.vrt"
        rio_shutil.copy(src.resolve(), proxy, driver="VRT")
        document = ET.parse(proxy)
        root = document.getroot()
        metadata = next((m for m in root.findall("Metadata") if not m.get("domain")), None)
        if metadata is None:
            metadata = ET.SubElement(root, "Metadata")
        for previous in metadata.findall(f"MDI[@key='{METADATA_TAG}']"):
            metadata.remove(previous)
        with rasterio.open(src) as source:
            ET.SubElement(metadata, "MDI", key=METADATA_TAG).text = metadata_archive(source)
        document.write(proxy, encoding="utf-8")
        rio_shutil.copy(proxy, dst, **opts)
    return dst


#: NoData for single-band uint8 class/score rasters, outside the valid 0-254 class range.
UINT8_NODATA = 255
FLOAT_NODATA = -9999.0


def write_index_raster(
    array,
    profile,
    dst: Path,
    *,
    compress: str = "DEFLATE",
    unit: str | None = None,
    description: str | None = None,
    metadata: dict[str, str] | None = None,
) -> Path:
    """Write a float32 index (NaN -> -9999 NoData) or a uint8 class raster as one-band COG."""
    import numpy as np
    import rasterio

    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    prof = {
        "driver": "GTiff",
        "height": array.shape[0],
        "width": array.shape[1],
        "count": 1,
        "crs": profile["crs"],
        "transform": profile["transform"],
    }
    if array.dtype == np.uint8:
        prof.update(dtype="uint8", nodata=UINT8_NODATA)
        data = array
        predictor = None
    else:
        prof.update(dtype="float32", nodata=FLOAT_NODATA)
        data = np.where(np.isnan(array), FLOAT_NODATA, array).astype("float32")
        predictor = "3"
    tmp = dst.with_suffix(".tmp.tif")
    with rasterio.open(tmp, "w", **prof) as out:
        out.write(data, 1)
        if unit is not None:
            out.set_band_unit(1, unit)
        if description is not None:
            out.set_band_description(1, description)
        if metadata:
            out.update_tags(**metadata)
            out.update_tags(1, **metadata)
    try:
        write_cog(tmp, dst, compress=compress, predictor=predictor)
    finally:
        tmp.unlink(missing_ok=True)
    return dst


def is_cog(path: Path, *, blocksize: int = COG_BLOCKSIZE) -> bool:
    """True if ``path`` is a valid COG: COG layout + internal tiling.

    Validity is the COG layout marker; internal overviews are required **only** when the
    raster is larger than one block (a sub-blocksize image is a valid COG with no overviews,
    so small clipped rasters and tiny test fixtures don't false-fail).
    """
    import rasterio

    with rasterio.open(Path(path)) as ds:
        if ds.tags(ns="IMAGE_STRUCTURE").get("LAYOUT", "") != "COG":
            return False
        if min(ds.width, ds.height) > blocksize and not ds.overviews(1):
            return False
    return True


def predictor_for(dtype: str | None) -> str | None:
    """GDAL PREDICTOR for a dtype: '3' for float, '2' for multi-byte int, None for byte."""
    if not dtype:
        return None
    d = dtype.lower()
    if d.startswith("float"):
        return "3"
    if d in ("uint8", "int8", "byte"):
        return None
    if d.startswith(("int", "uint")):
        return "2"
    return None


def subset_cog_bands(path: Path, keep: list[int]) -> Path:
    """Rewrite a COG in place keeping only the 1-based bands in ``keep`` (CRS/geotransform preserved).

    For received composites that bundle more bands than the deliverable should expose — e.g. a
    Sentinel-2 "lithology index" stack that ships raw-reflectance bands alongside the named ratio
    bands. Compression/predictor are chosen from the dtype, matching the other COG writers.
    """
    import tempfile

    import rasterio

    path = Path(path)
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "subset.tif"
        with rasterio.open(path) as ds:
            if not keep or any(i not in ds.indexes for i in keep):
                raise ValueError("keep must contain existing 1-based band indexes")
            profile = dict(ds.profile, count=len(keep), driver="GTiff")
            dtype = ds.dtypes[0]
            with rasterio.open(plain, "w", **profile) as out:
                copy_metadata(ds, out, keep)
                for _, window in ds.block_windows(1):
                    write_masked(
                        out,
                        ds.read(keep, window=window, masked=True),
                        window=window,
                        dataset_mask=uses_dataset_mask(ds),
                    )
        write_cog(plain, path, compress="DEFLATE", predictor=predictor_for(dtype))
    return path
