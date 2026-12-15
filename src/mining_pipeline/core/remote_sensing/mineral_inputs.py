"""The inputs of the mineral-system mapping: the grid it maps on, rasters placed on it, and the
products of the sealed satellite and ASTER runs it reads, each with the acquisition it was read
from (``core.remote_sensing.mineral_systems``)."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "ASTER_TELESCOPE_BANDS",
    "INTERPOLATED_SENSORS",
    "Grid",
    "Product",
    "acquisition_of",
    "area_grid",
    "array_on_grid",
    "aster_bands_from",
    "cells_outline",
    "contract_support_m",
    "footprint_support_m",
    "geology_products",
    "native_pixel_m",
    "native_window",
    "on_grid",
    "pixel_footprint_m",
    "recorded_support_m",
    "satellite_products",
]


@dataclass
class Grid:
    crs: Any
    transform: Any
    width: int
    height: int
    inside: np.ndarray

    @property
    def profile(self) -> dict[str, Any]:
        return {"crs": self.crs, "transform": self.transform}

    @property
    def cell_area(self) -> float:
        return abs(self.transform.a * self.transform.e)


def area_grid(area, epsg: int, resolution: float) -> Grid:
    """A north-up grid over the area at ``resolution`` metres, and which cells lie inside it."""

    from pyproj import CRS
    from rasterio.features import geometry_mask
    from rasterio.transform import from_origin

    x0, y0, x1, y1 = area.total_bounds
    x0, y0 = math.floor(x0 / resolution) * resolution, math.floor(y0 / resolution) * resolution
    x1, y1 = math.ceil(x1 / resolution) * resolution, math.ceil(y1 / resolution) * resolution
    width, height = int(round((x1 - x0) / resolution)), int(round((y1 - y0) / resolution))
    transform = from_origin(x0, y1, resolution, resolution)
    inside = geometry_mask(
        list(area.geometry), out_shape=(height, width), transform=transform, invert=True
    )
    return Grid(CRS.from_epsg(epsg), transform, width, height, inside)


def on_grid(path: Path, grid: Grid) -> np.ndarray:
    """A raster's physical values on the grid, averaged where its cells are finer; NaN outside
    the raster, at its no-data and outside the area."""

    import rasterio

    from mining_pipeline.core.spatial.raster_writers import read_physical

    with rasterio.open(path) as source:
        values = read_physical(source).filled(np.nan).astype("float64")
        return array_on_grid(values, source.transform, source.crs, grid)


def array_on_grid(values: np.ndarray, transform, crs, grid: Grid) -> np.ndarray:
    """``values`` on a raster grid (NaN where unknown) placed on ``grid`` as :func:`on_grid`
    places a raster's."""

    from rasterio.warp import Resampling, reproject

    out = np.full((grid.height, grid.width), np.nan)
    reproject(
        np.asarray(values, dtype="float64"),
        out,
        src_transform=transform,
        src_crs=crs,
        src_nodata=np.nan,
        dst_transform=grid.transform,
        dst_crs=grid.crs,
        dst_nodata=np.nan,
        resampling=Resampling.average,
    )
    out[~grid.inside] = np.nan
    return out


def cells_outline(cells: np.ndarray, grid: Grid):
    """The polygon the ``cells`` cover."""

    from rasterio.features import shapes
    from shapely.geometry import shape

    polygon = None
    for geometry, _ in shapes(cells.astype("uint8"), mask=cells, transform=grid.transform):
        part = shape(geometry)
        polygon = part if polygon is None else polygon.union(part)
    return polygon


def native_window(path: Path, grid: Grid) -> np.ndarray:
    """A raster's physical values on its own pixels over the grid's extent; NaN at no-data."""

    import rasterio
    from rasterio.errors import WindowError
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds

    from mining_pipeline.core.spatial.raster_writers import read_physical

    with rasterio.open(path) as source:
        x0, y1 = grid.transform * (0, 0)
        x1, y0 = grid.transform * (grid.width, grid.height)
        bounds = transform_bounds(grid.crs, source.crs, x0, y0, x1, y1)
        window = from_bounds(*bounds, transform=source.transform).round_offsets().round_lengths()
        try:
            window = window.intersection(
                Window(0, 0, source.width, source.height)  # ty: ignore[too-many-positional-arguments]
            )
        except WindowError:
            return np.full((0, 0), np.nan)
        return read_physical(source, window=window).filled(np.nan).astype("float64")


def native_pixel_m(path: Path, grid: Grid) -> float:
    """The size of a raster's own pixels in the grid's units, as its pixels would measure were
    the raster brought to the grid's CRS without being sampled finer or coarser."""

    import rasterio
    from rasterio.warp import calculate_default_transform

    with rasterio.open(path) as source:
        transform, _, _ = calculate_default_transform(
            source.crs, grid.crs, source.width, source.height, *source.bounds
        )
    return float(abs(transform.a))


def recorded_support_m(path: Path) -> float | None:
    """The band sampling a product records beside its delivered grid, in metres (Sentinel-2's
    ``effective_support_resolution_m``); None where it records none."""

    import rasterio

    with rasterio.open(path) as source:
        value = source.tags().get("effective_support_resolution_m")
    try:
        return float(value) if value else None
    except ValueError:
        return None


def pixel_footprint_m(path: Path, grid: Grid) -> float:
    """The side of a square of the same ground area as the raster's own pixel at the centre of
    the grid, measured in the grid's CRS from the raster's transform alone. Unlike
    :func:`native_pixel_m`, which takes the spacing a warp of the whole raster would choose, it
    does not change with the extent or the shape of the raster's crop: a geographic pixel's
    corners are the same places however many pixels surround it. One pixel at the centre stands
    for the area's, whose ground size varies by well under one per cent across a licence."""

    import rasterio
    from pyproj import Transformer

    with rasterio.open(path) as source:
        transform, crs = source.transform, source.crs
    x = grid.transform.c + grid.transform.a * grid.width / 2
    y = grid.transform.f + grid.transform.e * grid.height / 2
    col, row = ~transform * Transformer.from_crs(grid.crs, crs, always_xy=True).transform(x, y)
    col, row = math.floor(col), math.floor(row)
    corners = [transform * (col + dc, row + dr) for dc, dr in ((0, 0), (1, 0), (1, 1), (0, 1))]
    xs, ys = Transformer.from_crs(crs, grid.crs, always_xy=True).transform(
        [c[0] for c in corners], [c[1] for c in corners]
    )
    area = 0.5 * abs(sum(xs[k] * ys[k - 1] - xs[k - 1] * ys[k] for k in range(4)))
    return math.sqrt(area)


def contract_support_m(contract: Path | None) -> float | None:
    """The coarsest spatial support a product's scientific contract declares
    (``spectral_contract.declared_support_m``); None where it has no contract or declares
    none."""

    if contract is None:
        return None
    from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract
    from mining_pipeline.core.remote_sensing.spectral_contract import declared_support_m

    return declared_support_m(
        ScientificDatasetContract.model_validate_json(Path(contract).read_text(encoding="utf-8"))
    )


def footprint_support_m(path: Path, contract: Path | None, grid: Grid) -> float:
    """The independent pixel the size gate counts under ``pixel_support`` ``local_footprint``
    (audit SAT-03; not the method of record): the largest of the raster's
    :func:`pixel_footprint_m`, the band sampling it records (:func:`recorded_support_m`) and the
    coarsest support its contract declares (:func:`contract_support_m`). A delivered pixel finer
    than the instrument's sampling is not an independent measurement, so the coarsest counts."""

    found = [pixel_footprint_m(path, grid), recorded_support_m(path), contract_support_m(contract)]
    return max(value for value in found if value is not None and math.isfinite(value))


@dataclass
class Product:
    """One product of a sealed run. ``surface`` says whether it is computed from surface
    reflectance or emissivity, ``bands_from`` names the provider product an ASTER index's bands
    come from (ASTER L1B or a declared surface product), ``smoothed`` whether it was resampled
    with an interpolating kernel, ``contract`` is its scientific contract and ``acquisition``
    the acquisition it was read from (:func:`acquisition_of`); the run readers
    (:func:`satellite_products`, :func:`geology_products`) set them."""

    run: str
    scene: str
    sensor: str
    key: str
    path: Path
    sha256: str
    surface: bool = True
    bands_from: str | None = None
    smoothed: bool = False
    contract: Path | None = None
    acquisition: str = ""


#: A time in an acquisition id or a scene name: 2000-09-23T04:50:41Z or 20000923T045041.
_TIMESTAMP = re.compile(r"(\d{4})-?(\d{2})-?(\d{2})T(\d{2}):?(\d{2}):?(\d{2})")


def acquisition_of(sensor: str, ids: Sequence[str], scene: str) -> str:
    """The acquisition a product was read from: its instrument and the time of the overpass to
    the second, from the acquisition ids its contract records or else its scene name, so the
    ASTER L1B and AST_07XT indices and the AST05 emissivities of one overpass are one
    acquisition, and so are EMIT's L2A and L2B products of one scene. A product without a time
    (ASTER GED, a mean of many overpasses) is an acquisition of its own."""

    instrument = (sensor.split() or ["unknown"])[0]
    for text in (*ids, scene):
        found = _TIMESTAMP.search(text)
        if found:
            year, month, day, hour, minute, second = found.groups()
            return f"{instrument} {year}-{month}-{day}T{hour}:{minute}:{second}"
    return f"{instrument} {ids[0] if ids else scene}"


def _acquisition_ids(contract: Path | None) -> list[str]:
    if contract is None:
        return []
    try:
        ids = json.loads(Path(contract).read_text(encoding="utf-8")).get("acquisition_ids")
    except OSError, ValueError:
        return []
    return [str(item) for item in ids] if isinstance(ids, list) else []


#: Sensors whose products the satellite run resamples bilinearly (``sentinel.py`` reads every
#: spectral band so); EMIT keeps its GLT grid and the thermal products their native grids.
INTERPOLATED_SENSORS = frozenset({"SENTINEL2"})


def satellite_products(run: Path) -> list[Product]:
    """The verified products of a sealed ``remote-sensing.process`` run. Its adapters read only
    surface products (Sentinel-2 L2A, EMIT L2A and L2B, ASTER GED, AST05, ECOSTRESS), so every
    product is a surface quantity."""

    from mining_pipeline.core.remote_sensing import processing

    out = []
    for record in processing.load_evidence(Path(run) / processing.MANIFEST):
        sensor, scene = str(record.get("sensor", "")), str(record["scene_id"])
        contract = Path(record["contract"]) if record.get("contract") else None
        out.append(
            Product(
                "satellite",
                scene,
                sensor,
                str(record["name"]),
                Path(record["path"]),
                str(record["sha256"]),
                smoothed=sensor in INTERPOLATED_SENSORS,
                contract=contract,
                acquisition=acquisition_of(sensor, _acquisition_ids(contract), scene),
            )
        )
    return out


#: The ASTER bands each telescope's indices read, by the prefix of the index names.
ASTER_TELESCOPE_BANDS = {"VNIR_": ("1", "2", "3N"), "SWIR_": ("4", "5", "6", "7", "8", "9")}


def aster_bands_from(record: dict[str, Any], stem: str) -> str | None:
    """The provider product an ASTER optical index's bands come from: the surface product the
    scene record declares for its telescope (``corrected_products``), else ASTER L1B; None for
    a thermal index or another product."""

    for prefix, bands in ASTER_TELESCOPE_BANDS.items():
        if stem.startswith(prefix):
            declared = sorted(
                {
                    str(item["product"])
                    for item in record.get("corrected_products") or []
                    if str(item.get("band")) in bands
                }
            )
            return ", ".join(declared) or "ASTER L1B"
    return None


def geology_products(run: Path) -> list[Product]:
    """The verified products of a sealed ASTER ``interpretation.geological-mapping`` run, one
    scene folder per acquisition, keyed by file stem. An optical index is a surface quantity
    where its telescope's bands come from a declared surface product (AST_07XT, AST_07), which
    the ASTER reader area-averages onto the L1B grid, and its sensor is named for that product
    (``ASTER AST_07XT``); L1B bands are top-of-atmosphere reflectance reprojected by nearest
    neighbour, and the thermal indices at-sensor radiance (``ASTER L1B``)."""

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.remote_sensing.aster_contracts import verify_scientific_contracts

    out = []
    for record_path in sorted(Path(run).glob("*/spectral/ASTER_Processing.json")):
        spectral = record_path.parent
        record = json.loads(record_path.read_text(encoding="utf-8"))
        verify_scientific_contracts(spectral, record)
        for item in record["products"]:
            path = spectral / item["path"]
            bands_from = aster_bands_from(record, path.stem)
            provider = bands_from is not None and bands_from != "ASTER L1B"
            sensor = f"ASTER {bands_from}" if provider else "ASTER L1B"
            out.append(
                Product(
                    "geology",
                    spectral.parent.name,
                    sensor,
                    path.stem,
                    path,
                    sha256_file(path),
                    surface=provider,
                    bands_from=bands_from,
                    smoothed=provider,
                    acquisition=acquisition_of(sensor, (), spectral.parent.name),
                )
            )
    return out
