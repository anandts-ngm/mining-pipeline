"""A small ``remote-sensing.process`` run published through the real product contracts.

Two Sentinel-2 dates, each with its natural colour, usable-pixel mask (the earlier cloudy over
its western quarter of the licence) and two indices; an EMIT L2A band depth stored in latitude and longitude,
as EMIT's grid is; an EMIT L2B mineral identification with its group's depth; and two ASTER
AST05 emissivity bands. The inventory (``Satellite_Evidence.json``) carries its identity and the
run's coverage records, and ``Satellite_Layer_Styles.json`` is written by the run's own
``products.satellite.write_project``, so the package reads what a run writes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
from rasterio.transform import from_bounds, from_origin
from rasterio.warp import transform_bounds
from shapely.geometry import box

from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.remote_sensing.spectral_contract import (
    Quantity,
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
)
from tests.helpers.rasters import write_raster

EPSG = 32647
WEST, NORTH = 274_000.0, 5_016_000.0
CELLS, CELL = 20, 50.0
LICENCE = box(WEST + 100, NORTH - 900, WEST + 900, NORTH - 100)
AREA = box(WEST + 300, NORTH - 600, WEST + 600, NORTH - 300)
CLOUDY, CLEAR = "S2_L2A_20260914T043231_T46TGR", "S2_L2A_20261004T043231_T46TGR"
EMIT_A, EMIT_B = "EMIT_L2A_20260607T032002", "EMIT_L2B_20260607T032002"
AST05 = "AST05_20000923T045041"
#: The provider codes of the mineral identification, west to east, each with the first column it
#: holds, so the licence (columns 2 to 17) holds ten columns of 20, four of 36 and two of 8; and
#: the names its legend gives them.
CODES = ((20, 0), (36, 12), (8, 16))
NAMES = {8: "Goethite_Thin_Film WS222 W1R1Ba", 20: "Cummingtonite HS294.3B W1R1Bc",
         36: "Magnetite_skarn BR93-5B W1R1Hb AREF"}  # fmt: skip
UTM = from_origin(WEST, NORTH, CELL, CELL)


def _band(source: Path, band_id: str, region, *, low: float | None = None,
          high: float | None = None, centre: float | None = None, role="science",
          quantity: Quantity = "surface_reflectance", support=CELL) -> SpectralBand:  # fmt: skip
    return SpectralBand(
        band_id=band_id, region=region, radiometric_quantity=quantity,
        source_asset_sha256=sha256_file(source), source_record_locator=band_id,
        wavelength_range_um=None if low is None or high is None else (low, high),
        wavelength_center_um=centre,
        wavelength_basis=None if low is None and centre is None else "test band table",
        native_resolution_m=support, role=role,
    )  # fmt: skip


def _publish(folder: Path, scene: str, name: str, values: np.ndarray, *, quantity: Quantity,
             bands: tuple[SpectralBand, ...], source: Path, unit: str = "1",
             descriptions: tuple[str, ...] = (), crs: str = f"EPSG:{EPSG}", transform=UTM,
             nodata=-9999.0, screened: bool = True, formula: str | None = None,
             parameters: dict | None = None, limitations=("Not ore proof",),
             sensor: str = "Test sensor", product: str = "L2A") -> dict:  # fmt: skip
    from mining_pipeline.core.remote_sensing.satellite_common import publish_product

    path = folder / scene / f"{name}.tif"
    values = values if values.ndim == 3 else values[None]
    write_raster(path, values, crs=crs, transform=transform, nodata=nodata,
                 descriptions=descriptions or None)  # fmt: skip
    processing = SpectralProcessing(
        sensor=sensor, source_product=product, acquisition_time=None, output_quantity=quantity,
        bands=bands, method=name, formula=formula, limitations=tuple(limitations),
        stages=(
            SpectralStage(name="calibration", status="applied", basis="test calibration"),
            SpectralStage(
                name="quality_mask", status="applied" if screened else "not_applied",
                basis="test quality flags",
            ),
        ),
    )  # fmt: skip
    record = publish_product(
        path, processing=processing, sources=[source], name=name, unit=unit,
        native_resolution_m=max(CELL, *(band.native_resolution_m or 0.0 for band in bands)),
        parameters=parameters or {}, evidence_role="test",
    )  # fmt: skip
    return record | {"scene_id": scene}


def _sentinel(folder: Path, scene: str, source: Path, *, cloudy: bool) -> list[dict]:
    columns = np.arange(CELLS)[None, :].repeat(CELLS, axis=0)
    usable = np.ones((CELLS, CELLS), dtype="uint8")
    if cloudy:
        # The licence spans columns 2 to 17, so columns 2 to 5 are a quarter of it.
        usable[:, :6] = 0
    index = (1.0 + columns / CELLS).astype("float32")
    masked = np.where(usable == 1, index, -9999.0).astype("float32")
    rgb = np.stack([np.full((CELLS, CELLS), v, "float32") for v in (0.15, 0.12, 0.09)])
    b02 = _band(source, "B02", "VNIR", low=0.46, high=0.52, support=10.0)
    b03 = _band(source, "B03", "VNIR", low=0.54, high=0.58, support=10.0)
    b04 = _band(source, "B04", "VNIR", low=0.65, high=0.68, support=10.0)
    b08 = _band(source, "B08", "VNIR", low=0.78, high=0.90, support=10.0)
    b11 = _band(source, "B11", "SWIR", low=1.56, high=1.65, support=20.0)
    common: dict[str, Any] = {
        "source": source, "sensor": "Sentinel-2A", "product": "Sentinel-2 L2A SAFE",
    }  # fmt: skip
    return [
        _publish(folder, scene, "NaturalRGB", rgb, quantity="surface_reflectance",
                 bands=(b04, b03, b02), descriptions=("Red B04", "Green B03", "Blue B02"),
                 screened=False, **common),
        _publish(folder, scene, "UsablePixelMask", usable, quantity="quality_flags",
                 bands=(b03, b08, b04), descriptions=("Usable support pixel",), nodata=255,
                 **common),
        _publish(folder, scene, "IronOxideIndex_B04B02", masked, quantity="spectral_index",
                 bands=(b04, b02, b03, b08, b11), descriptions=("B04/B02",), **common),
        _publish(folder, scene, "FerricIndex_B11B08", masked, quantity="spectral_index",
                 bands=(b11, b08, b03, b04, b02), descriptions=("B11/B08",), **common),
    ]  # fmt: skip


def _emit(folder: Path, source: Path, omit, *, featureless: int = 0) -> list[dict]:
    west, south, east, north = transform_bounds(
        f"EPSG:{EPSG}", "EPSG:4326", WEST, NORTH - CELLS * CELL, WEST + CELLS * CELL, NORTH
    )
    geographic = from_bounds(west, south, east, north, CELLS, CELLS)
    rows = np.arange(CELLS)[:, None].repeat(CELLS, axis=1)
    depth = (0.01 * rows).astype("float32")
    found = [
        _publish(
            folder, EMIT_A, "EMIT_AlOH_Sericite_2p20um", depth, quantity="spectral_index",
            crs="EPSG:4326", transform=geographic, source=source, sensor="EMIT", product="L2A",
            formula="1 - R_center / R_continuum",
            bands=tuple(_band(source, f"reflectance:{i}", "SWIR", centre=c, support=60.0)
                        for i, c in ((235, 2.123), (245, 2.197), (252, 2.249))),
            limitations=("Continuum band depth is an absorption proxy",),
        )
    ]  # fmt: skip
    if "EMIT_L2B" in omit:
        return found
    codes = np.zeros((CELLS, CELLS), dtype="float32")
    for code, first in CODES:
        codes[:, first:] = code
    # EMIT writes class 0 and a band depth of 0 where it fits no feature of the group.
    group_depth = depth.copy()
    codes[:, :featureless] = 0
    group_depth[:, :featureless] = 0
    legend = {"index": sorted(NAMES), "name": [NAMES[code] for code in sorted(NAMES)]}
    auxiliary = (_band(source, "group_1_mineral_id:1", None, role="auxiliary",
                       quantity="mineral_identification"),)  # fmt: skip
    found += [
        _publish(folder, EMIT_B, "EMIT_group_1_mineral_id", codes,
                 quantity="mineral_identification", unit="class_code", bands=auxiliary,
                 source=source, sensor="EMIT", product="L2B", nodata=-9999.0,
                 parameters={"class_legend": legend}),
        _publish(folder, EMIT_B, "EMIT_group_1_band_depth", group_depth,
                 quantity="mineral_band_depth", source=source, sensor="EMIT", product="L2B",
                 bands=(_band(source, "group_1_band_depth:1", None, role="auxiliary",
                              quantity="mineral_band_depth"),)),
    ]  # fmt: skip
    return found


def _aster(folder: Path, source: Path) -> list[dict]:
    columns = np.arange(CELLS)[None, :].repeat(CELLS, axis=0)
    return [
        _publish(
            folder, AST05, f"emissivity_{band}", (0.9 + 0.002 * columns + offset).astype("float32"),
            quantity="surface_emissivity", source=source, sensor="ASTER", product="AST05",
            bands=(_band(source, f"emissivity_{band}", "TIR", low=low, high=high,
                         quantity="surface_emissivity", support=90.0),),
            limitations=("Surface emissivity measures a mixed surface",),
        )
        for band, low, high, offset in ((10, 8.125, 8.475, 0.0), (11, 8.475, 8.825, 0.01))
    ]  # fmt: skip


def satellite_run(root: Path, *, omit: tuple[str, ...] = (), featureless: int = 0) -> Path:
    """The run's scientific folder under ``root`` (``runs/sat-r1/phases/02/scientific``).
    ``omit`` leaves out scenes: ``S2`` (both Sentinel-2 dates), ``EMIT_L2B``. The first
    ``featureless`` columns of the EMIT group 1 identification hold class 0 and a depth of 0,
    where the provider found no feature."""

    from mining_pipeline.core.remote_sensing.coverage import area_coverage
    from mining_pipeline.products.satellite import write_project

    folder = Path(root) / "runs" / "sat-r1" / "phases" / "02" / "scientific"
    folder.mkdir(parents=True)
    source = Path(root) / "sources" / "scene.bin"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"declared provider granule")
    records: list[dict] = []
    scenes = []
    if "S2" not in omit:
        for scene, cloudy in ((CLOUDY, True), (CLEAR, False)):
            records += [r | {"sensor": "SENTINEL2"} for r in _sentinel(folder, scene, source,
                                                                       cloudy=cloudy)]  # fmt: skip
            scenes.append((scene, "SENTINEL2", "L2A", None))
    emit = _emit(folder, source, omit, featureless=featureless)
    records += [r | {"sensor": "EMIT"} for r in emit]
    scenes += [(EMIT_A, "EMIT", "L2A", "2026-06-07T03:20:02Z")]
    if "EMIT_L2B" not in omit:
        scenes.append((EMIT_B, "EMIT", "L2B", "2026-06-07T03:20:02Z"))
    records += [r | {"sensor": "ASTER"} for r in _aster(folder, source)]
    scenes.append((AST05, "ASTER", "AST05", "2000-09-23T04:50:41Z"))
    licence = gpd.GeoDataFrame(geometry=[LICENCE], crs=EPSG)  # ty: ignore[no-matching-overload]
    coverage = area_coverage(records, licence)
    portable = [
        r | {key: Path(r[key]).relative_to(folder).as_posix() for key in ("path", "contract")}
        for r in records
    ]
    document = {
        "format_version": "1.0.0",
        "specification": {
            "project": "Lic", "epsg": EPSG, "profile": "essentials",
            "scenes": [
                {"id": scene, "sensor": sensor, "product": product,
                 **({"acquisition_time": when} if when else {})}
                for scene, sensor, product, when in scenes
            ],
        },
        "scenes": [
            {"id": scene, "sensor": sensor, "status": "completed", "product_profile": "essentials",
             "products": sum(r["scene_id"] == scene for r in records), "facts": {}}
            for scene, sensor, _product, _when in scenes
        ],
        "products": portable,
        "area_coverage": coverage,
        "limitations": ["Surface spectral evidence does not establish grade"],
    }  # fmt: skip
    document["identity"] = sha256_value(document)
    (folder / "Satellite_Evidence.json").write_text(json.dumps(document), encoding="utf-8")
    for record in records:
        record["area_coverage"] = next(
            row for row in coverage
            if row["scene_id"] == record["scene_id"] and row["product"] == record["name"]
        )  # fmt: skip
    write_project(records, folder, target_epsg=EPSG, base=folder, title="Lic satellite")
    return folder


def inputs(folder: Path) -> Path:
    """The licence, one detail area, a terrain raster and the package's specification."""

    from mining_pipeline.core.methodology import methodology_resource_path

    folder.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame({"name": ["Lic"]}, geometry=[LICENCE], crs=EPSG).to_file(  # ty: ignore[no-matching-overload]
        folder / "licence.gpkg", layer="licence"
    )
    gpd.GeoDataFrame({"name": ["West"]}, geometry=[AREA], crs=EPSG).to_file(  # ty: ignore[no-matching-overload]
        folder / "areas.gpkg", layer="areas"
    )
    write_raster(
        folder / "dem.tif",
        np.add.outer(np.arange(30.0), np.arange(30.0)).astype("float32") * 3.0 + 1500.0,
        crs=f"EPSG:{EPSG}", transform=from_origin(WEST - 250, NORTH + 250, 50, 50),
    )  # fmt: skip
    (folder / "package.json").write_text(
        json.dumps(
            {
                "project": "Lic", "epsg": EPSG, "boundary": "licence.gpkg",
                "library": str(methodology_resource_path("mineral_systems.json")),
                "terrain": "dem.tif", "areas": [{"name": "West", "path": "areas.gpkg"}],
            }
        ),
        encoding="utf-8",
    )  # fmt: skip
    return folder / "package.json"
