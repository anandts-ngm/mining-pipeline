"""Calibrated L1B spectral reconnaissance at each ASTER telescope's resolution."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from datetime import date
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.features import geometry_mask, shapes
from rasterio.warp import Resampling, reproject
from shapely.geometry import shape

from mining_pipeline.core import toolchain
from mining_pipeline.core.remote_sensing.aster import write_index_raster
from mining_pipeline.core.spatial.raster_writers import write_cog

# Thome irradiances as tabulated in the SCP reference manual (W/m2/um).
ESUN = dict(
    zip(
        ("1", "2", "3N", "4", "5", "6", "7", "8", "9"),
        (1848.0, 1549.0, 1114.0, 225.4, 86.63, 81.85, 74.85, 66.49, 59.85),
        strict=True,
    )
)
BANDS = tuple(ESUN) + ("10", "11", "12", "13", "14")
QA_BITS = {
    "1": "fill/invalid",
    "2": "NDVI > 0.35",
    "4": "water heuristic",
    "8": "dark/shadow NIR < 0.08",
    "16": "bright cloud/snow heuristic",
}
REFERENCES = [
    {
        "title": "ASTER L1 radiometry and metadata",
        "url": "https://unit.aist.go.jp/igg/rs-rg/ASTERSciWeb_AIST/en/documnts/users_guide/part1/pdf/Part2_5.1E.pdf",
    },
    {
        "title": "SCP: ASTER solar irradiances and TOA conversion",
        "url": "https://semiautomaticclassificationmanual-v5.readthedocs.io/en/latest/remote_sensing.html",
    },
    {
        "title": "Ninomiya et al. 2005: ASTER radiance-based lithologic indices",
        "url": "https://doi.org/10.1016/j.rse.2005.06.009",
    },
    {
        "title": "ASTER alteration band-depth indicators",
        "url": "https://www.sciencedirect.com/science/article/pii/S016913681630573X",
    },
]


def calibrate(dn, band, metadata):
    """Use scene coefficients, including offset; reject fill and saturated DN before ratios."""
    slope, offset = float(metadata["INCL" + band]), float(metadata["OFFSET" + band])
    if not np.isfinite([slope, offset]).all() or slope <= 0:
        raise ValueError(f"invalid radiometric coefficients for band {band}")
    saturated = 255 if band in ESUN else 4095
    radiance = np.where((dn > 1) & (dn < saturated), dn * slope + offset, np.nan)
    return np.where(radiance > 0, radiance, np.nan).astype("float32")


def toa_reflectance(radiance, band, metadata):
    elevation = float(metadata["SOLARDIRECTION"].split(",")[1])
    if not 0 < elevation <= 90:
        raise ValueError("ASTER solar elevation must be above the horizon")
    day = date.fromisoformat(metadata["CALENDARDATE"]).timetuple().tm_yday
    distance = 1 - 0.01672 * math.cos(math.radians(0.9856 * (day - 4)))
    return (
        radiance * math.pi * distance**2 / (ESUN[band] * math.sin(math.radians(elevation)))
    ).astype("float32")


def ratio(a, b):
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where((b > 0) & np.isfinite(a), a / b, np.nan).astype("float32")


def spectral_indices(bands):
    """Independent telescope grids; TIR ratios use radiance, VNIR/SWIR use TOA reflectance."""
    b = bands
    result = {
        "VNIR_Ferric_Proxy": (ratio(b["2"], b["1"]), "R2/R1", "VNIR"),
        "TIR_Quartz_Index": (ratio(b["11"] ** 2, b["10"] * b["12"]), "L11^2/(L10*L12)", "TIR"),
        "TIR_Carbonate_Index": (ratio(b["13"], b["14"]), "L13/L14", "TIR"),
        "TIR_Mafic_Index": (ratio(b["12"] * b["14"] ** 3, b["13"] ** 4), "L12*L14^3/L13^4", "TIR"),
    }
    if all(band in b for band in ("4", "5", "6", "7", "8", "9")):
        result.update(
            {
                "SWIR_AlOH_Proxy": (ratio(b["5"] + b["7"], 2 * b["6"]), "(R5+R7)/(2*R6)", "SWIR"),
                "SWIR_Argillic_Proxy": (
                    ratio(b["4"] + b["6"], 2 * b["5"]),
                    "(R4+R6)/(2*R5)",
                    "SWIR",
                ),
                "SWIR_MgOH_Carbonate_Proxy": (
                    ratio(b["7"] + b["9"], 2 * b["8"]),
                    "(R7+R9)/(2*R8)",
                    "SWIR",
                ),
            }
        )
    return result


def resample(array, source_profile, target_profile, method=Resampling.average):
    result = np.full((target_profile["height"], target_profile["width"]), np.nan, dtype="float32")
    reproject(
        array.astype("float32"),
        result,
        src_transform=source_profile["transform"],
        src_crs=source_profile["crs"],
        dst_transform=target_profile["transform"],
        dst_crs=target_profile["crs"],
        src_nodata=np.nan,
        dst_nodata=np.nan,
        resampling=method,
    )
    return result


def process_scene(
    hdf: Path,
    output: Path,
    aoi,
    *,
    epsg: int,
    percentile=95.0,
    min_area_m2=20000.0,
    corrected_products=(),
):
    """Read all 14 nadir bands, calibrate, screen and polygonise relative spectral responses."""
    if not 50 < percentile < 100 or min_area_m2 <= 0:
        raise ValueError("invalid spectral anomaly percentile or minimum area")
    hdf, output = Path(hdf), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    info, warp = toolchain.find_gdalinfo(), toolchain.find_gdalwarp()
    if info is None or warp is None:
        raise ValueError("ASTER requires an installed HDF4-enabled GDAL toolchain")
    raw = subprocess.run(
        [str(info), "-json", str(hdf)],
        capture_output=True,
        text=True,
        check=True,
        env=toolchain.subprocess_environment(info),
    )
    metadata = json.loads(raw.stdout)["metadata"][""]
    acquisition = date.fromisoformat(metadata["CALENDARDATE"])
    swir_available = acquisition < date(2008, 4, 1)
    bounds = np.asarray(aoi.bounds)
    bounds[:2] = np.floor(bounds[:2] / 90) * 90
    bounds[2:] = np.ceil(bounds[2:] / 90) * 90
    bands, profiles, products, calibration = {}, {}, [], {}
    with hdf.open("rb") as handle:
        source_hash = hashlib.file_digest(handle, "sha256").hexdigest()
    band_sources = {}

    def scientific_metadata(
        profile,
        *,
        quantity,
        formula,
        basis,
        source_bands,
        screening,
        source_records=None,
    ):
        records = (
            source_records
            if source_records is not None
            else {band: band_sources[band] for band in source_bands}
        )
        native = {
            band: 15 if band in ("1", "2", "3N") else 30 if band in ESUN else 90
            for band in source_bands
        }
        return {
            "sensor": "ASTER",
            "quantity": quantity,
            "formula": formula,
            "radiometric_basis": basis,
            "source_sha256": source_hash,
            "source_asset": hdf.name,
            "acquisition_date": metadata["CALENDARDATE"],
            "source_band_ids": json.dumps(source_bands),
            "source_calibration": json.dumps(
                {band: records[band].get("calibration", records[band]) for band in source_bands},
                sort_keys=True,
            ),
            "source_band_provenance": json.dumps(records, sort_keys=True),
            "calibration_reference": json.dumps(
                {
                    "L1B_radiometry": REFERENCES[0],
                    "TOA_conversion": REFERENCES[1],
                    "declared_surface_products": {
                        band: {key: record[key] for key in ("product", "version", "source_sha256")}
                        for band, record in records.items()
                        if "version" in record
                    },
                },
                sort_keys=True,
            ),
            "solar_direction": metadata["SOLARDIRECTION"],
            "solar_irradiance": json.dumps(
                {band: ESUN[band] for band in source_bands if band in ESUN}, sort_keys=True
            ),
            "native_sensor_resolution_m": str(max(native.values())),
            "source_native_sensor_sampling_m": json.dumps(native, sort_keys=True),
            "processing_grid_resolution_m": json.dumps(
                [abs(profile["transform"].a), abs(profile["transform"].e)]
            ),
            "processing_parameters": json.dumps(
                {"anomaly_percentile": percentile, "minimum_polygon_area_m2": min_area_m2},
                sort_keys=True,
            ),
            "support_basis": "Nominal sensor sampling; supplied surface-product source grids are separately recorded. Reprojection does not establish subpixel registration or independent finer support.",
            "quality_screening": screening,
            "qa_bits": json.dumps(QA_BITS, sort_keys=True),
            "decision_use": "display_only"
            if quantity == "display_rgb"
            else "quality_only"
            if quantity == "quality_flags"
            else "support_evidence_only",
            "uncertainty_status": "unrecorded",
            "field_validation": "unrecorded",
            "limitation": "Calibrated spectral hypotheses; groups are correlated and do not establish mineral identity, grade or ore viability.",
        }

    def write(
        name,
        array,
        profile,
        *,
        group,
        formula="",
        units="ratio",
        visible=False,
        quantity="spectral_index",
        basis,
        source_bands,
        screening,
        source_records=None,
    ):
        tags = scientific_metadata(
            profile,
            quantity=quantity,
            formula=formula,
            basis=basis,
            source_bands=source_bands,
            screening=screening,
            source_records=source_records,
        )
        path = write_index_raster(
            array.astype("float32"),
            profile,
            output / f"{name}.tif",
            unit=units if quantity == "at_sensor_radiance" else "1",
            description=name.replace("_", " "),
            metadata=tags,
        )
        finite = array[np.isfinite(array)]
        if not finite.size:
            raise ValueError(f"ASTER product has no valid pixels: {name}")
        low, high = np.percentile(finite, [2, 98])
        products.append(
            {
                "path": str(path),
                "name": name.replace("_", " "),
                "group": group,
                "formula": formula,
                "units": units,
                "minimum": float(low),
                "maximum": float(max(high, low + 1e-6)),
                "visible": visible,
                "pixel_m": abs(profile["transform"].a),
                "valid_pixels": int(finite.size),
            }
        )
        return path

    for band in BANDS:
        telescope = "VNIR" if band in ("1", "2", "3N") else "SWIR" if band in ESUN else "TIR"
        if telescope == "SWIR" and not swir_available:
            continue
        resolution = {"VNIR": 15, "SWIR": 30, "TIR": 90}[telescope]
        src = f'HDF4_EOS:EOS_SWATH:"{hdf}":{telescope}_Swath:ImageData{band}'
        temporary = output / f"_DN_{band}.tif"
        cmd = [
            str(warp),
            "-overwrite",
            "-t_srs",
            f"EPSG:{epsg}",
            "-tr",
            str(resolution),
            str(resolution),
            "-te",
            *map(str, bounds),
            "-r",
            "near",
            "-srcnodata",
            "0",
            "-dstnodata",
            "0",
            "-co",
            "COMPRESS=DEFLATE",
            src,
            str(temporary),
        ]
        subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=True,
            env=toolchain.subprocess_environment(warp),
        )
        with rasterio.open(temporary) as ds:
            profile = ds.profile.copy()
            radiance = calibrate(ds.read(1).astype("float32"), band, metadata)
        inside = geometry_mask(
            [aoi], out_shape=radiance.shape, transform=profile["transform"], invert=True
        )
        radiance[~inside] = np.nan
        profiles[telescope] = profile
        calibration[band] = {
            "slope": float(metadata["INCL" + band]),
            "offset": float(metadata["OFFSET" + band]),
            "units": "W/m2/sr/um",
            "gain": next(
                (
                    v
                    for k, v in metadata.items()
                    if k.startswith("GAIN.") and v.split(",")[0].strip().lstrip("0") == band
                ),
                "fixed TIR",
            ),
            "pixel_m": resolution,
        }
        band_sources[band] = {
            "product": "ASTER L1B",
            "source_sha256": source_hash,
            "calibration": calibration[band],
            "source_quantity": "digital_number",
            "source_unit": "DN",
        }
        write(
            f"ASTER_B{band}_Radiance",
            radiance,
            profile,
            group="ASTER calibrated bands",
            units="W/m2/sr/um",
            quantity="at_sensor_radiance",
            formula="L=DN*slope+offset",
            basis="at_sensor_radiance",
            source_bands=(band,),
            screening="source fill/saturation, positive radiance and analysis boundary",
        )
        bands[band] = toa_reflectance(radiance, band, metadata) if band in ESUN else radiance
        if band in ESUN:
            write(
                f"ASTER_B{band}_TOA_Reflectance",
                bands[band],
                profile,
                group="ASTER calibrated bands",
                units="TOA reflectance",
                quantity="toa_reflectance",
                formula="rho_TOA=pi*L*d^2/(ESUN*sin(solar_elevation))",
                basis="toa_reflectance",
                source_bands=(band,),
                screening="source fill/saturation, positive radiance and analysis boundary",
            )
        temporary.unlink()
    from mining_pipeline.core.remote_sensing.aster_products import read_products

    corrected, corrected_provenance = read_products(
        corrected_products, profiles, acquisition_date=metadata["CALENDARDATE"]
    )
    corrected_sources = {}
    for item in corrected_provenance:
        config = next(
            product["bands"][item["band"]]
            for product in corrected_products
            if item["band"] in product["bands"]
        )
        with rasterio.open(config["path"]) as source:
            if source.crs is None:
                raise ValueError("corrected ASTER source grid has no declared CRS")
            corrected_sources[item["band"]] = {
                **item,
                "source_grid": {
                    "crs_wkt": source.crs.to_wkt(),
                    "resolution": list(source.res),
                    "axis_unit": "degree" if source.crs.is_geographic else source.crs.linear_units,
                },
            }
    for band, values in corrected.items():
        telescope = "VNIR" if band in ("1", "2", "3N") else "SWIR" if band in ESUN else "TIR"
        inside = geometry_mask(
            [aoi], out_shape=values.shape, transform=profiles[telescope]["transform"], invert=True
        )
        values = np.where(inside, values, np.nan)
        kind = "Surface_Reflectance" if band in ESUN else "Surface_Emissivity"
        write(
            f"ASTER_B{band}_{kind}",
            values,
            profiles[telescope],
            group="ASTER corrected surface products",
            units=kind.lower().replace("_", " "),
            quantity=kind.lower(),
            formula="physical_value=stored_value*declared_scale+declared_offset",
            basis=kind.lower(),
            source_bands=(band,),
            screening="declared valid range, provider mask and analysis boundary",
            source_records={band: corrected_sources[band]},
        )
        if band in ESUN:
            bands[band] = values
            band_sources[band] = corrected_sources[band]
    for telescope, channels in [
        ("VNIR", ("3N", "2", "1")),
        ("SWIR", ("4", "6", "8")),
        ("TIR", ("12", "11", "10")),
    ]:
        if not all(b in bands for b in channels):
            continue
        arrays = [bands[b] for b in channels]
        valid_rgb = np.all(np.stack([np.isfinite(a) for a in arrays]), axis=0)
        rgb = []
        limits = []
        for a in arrays:
            low, high = np.percentile(a[valid_rgb], [2, 98])
            limits.append([float(low), float(high)])
            rgb.append(
                np.where(
                    valid_rgb,
                    np.clip(np.nan_to_num((a - low) / max(high - low, 1e-6)) * 254 + 1, 1, 255),
                    0,
                ).astype("uint8")
            )
        profile = profiles[telescope].copy()
        profile.update(driver="GTiff", count=3, dtype="uint8", nodata=0)
        temporary = output / f"_{telescope}_RGB.tif"
        destination = output / f"ASTER_{telescope}_RGB.tif"
        with rasterio.open(temporary, "w", **profile) as ds:
            ds.write(np.stack(rgb))
            basis = (
                "surface_reflectance"
                if any(band in corrected for band in channels) and telescope != "TIR"
                else "toa_reflectance"
                if telescope != "TIR"
                else "at_sensor_radiance"
            )
            tags = scientific_metadata(
                profile,
                quantity="display_rgb",
                formula="per-channel 2nd-to-98th-percentile stretch",
                basis=basis,
                source_bands=channels,
                screening="finite source channels and analysis boundary",
            )
            tags["display_encoding"] = (
                "codes 1-255 are stretched display intensities, not physical spectral values; code 0 is NoData"
            )
            ds.update_tags(**tags)
            for index, band in enumerate(channels, 1):
                ds.set_band_unit(index, "display_code")
                ds.set_band_description(index, f"Display channel from ASTER band {band}")
                ds.update_tags(
                    index, **tags, source_band=band, display_stretch=json.dumps(limits[index - 1])
                )
        write_cog(temporary, destination, compress="DEFLATE")
        temporary.unlink()
        products.append(
            {
                "path": str(destination),
                "name": f"ASTER {telescope} false colour ({'/'.join(channels)})",
                "group": "ASTER composites",
                "kind": "rgb",
                "minimum": 0.0,
                "maximum": 255.0,
                "units": "display RGB",
                "pixel_m": abs(profile["transform"].a),
                "visible": False,
                "channel_limits": limits,
                "valid_pixels": int(valid_rgb.sum()),
            }
        )
    v = profiles["VNIR"]
    ndvi = ratio(bands["3N"] - bands["2"], bands["3N"] + bands["2"])
    ndwi = ratio(bands["1"] - bands["3N"], bands["1"] + bands["3N"])
    optical_basis = (
        "surface_reflectance"
        if any(band in corrected for band in ("1", "2", "3N"))
        else "toa_reflectance"
    )
    write(
        "VNIR_NDVI",
        ndvi,
        v,
        group="ASTER quality",
        units="NDVI",
        quantity="ndvi",
        formula="(R3N-R2)/(R3N+R2)",
        basis=optical_basis,
        source_bands=("3N", "2"),
        screening="finite positive denominator and analysis boundary",
    )
    qa = np.zeros(ndvi.shape, dtype="uint8")
    qa[~np.isfinite(ndvi)] |= 1
    qa[ndvi > 0.35] |= 2
    qa[(ndwi > 0.2) & (bands["3N"] < 0.15)] |= 4
    qa[bands["3N"] < 0.08] |= 8
    qa[(bands["1"] > 0.35) & (bands["2"] > 0.35) & (bands["3N"] > 0.35)] |= 16
    write_index_raster(
        qa,
        v,
        output / "ASTER_VNIR_QA_Bits.tif",
        unit="bitfield",
        description="ASTER VNIR heuristic QA bits",
        metadata=scientific_metadata(
            v,
            quantity="quality_flags",
            formula="recorded bitwise VNIR screening flags",
            basis=optical_basis,
            source_bands=("1", "2", "3N"),
            screening="heuristic VNIR screening, not a validated provider cloud classification",
        ),
    )
    # Require all contributing VNIR pixels to pass the screen; no interpolation over exclusions.
    valid = {"VNIR": qa == 0}
    for telescope in ("SWIR", "TIR"):
        if telescope not in profiles:
            continue
        valid[telescope] = resample((qa == 0).astype("float32"), v, profiles[telescope]) >= 0.999
    indices, statistics, polygons, masks = spectral_indices(bands), [], [], {}
    for name, (values, formula, telescope) in indices.items():
        values = np.where(valid[telescope], values, np.nan)
        source_bands = tuple(
            band
            for band in bands
            if ("VNIR" if band in ("1", "2", "3N") else "SWIR" if band in ESUN else "TIR")
            == telescope
        )
        basis = (
            "at_sensor_radiance"
            if telescope == "TIR"
            else "surface_reflectance"
            if any(band in corrected for band in source_bands)
            else "toa_reflectance"
        )
        write(
            name,
            values,
            profiles[telescope],
            group="ASTER spectral indicators",
            formula=formula,
            basis=basis,
            source_bands=source_bands,
            screening="heuristic VNIR QA flags must be zero; coarser telescope pixels require >=99.9% passing VNIR coverage",
        )
        finite = values[np.isfinite(values)]
        threshold = float(np.percentile(finite, percentile))
        hit = np.isfinite(values) & (values > threshold)
        masks[name] = hit
        statistics.append(
            {
                "index": name,
                "formula": formula,
                "telescope": telescope,
                "percentile": percentile,
                "threshold": threshold,
                "valid_pixels": int(finite.size),
                "high_pixels": int(hit.sum()),
            }
        )
    # Optical groups remain one evidence family. Thermal contributes at its native 90 m scale.
    t = profiles["TIR"]
    ferric = resample(masks["VNIR_Ferric_Proxy"].astype("float32"), v, t) >= 0.25
    hydroxyl = (
        (
            resample(
                np.any(np.stack([masks[k] for k in masks if k.startswith("SWIR")]), axis=0).astype(
                    "float32"
                ),
                profiles["SWIR"],
                t,
            )
            >= 0.25
        )
        if swir_available
        else np.zeros(ferric.shape, bool)
    )
    quartz = masks["TIR_Quartz_Index"]
    all_valid = valid["TIR"] & np.all(
        np.stack([np.isfinite(bands[b]) for b in BANDS if b not in ESUN]), axis=0
    )
    if swir_available:
        all_valid &= (
            resample(
                np.all(
                    np.stack([np.isfinite(bands[b]) for b in ("4", "5", "6", "7", "8", "9")]),
                    axis=0,
                ).astype("float32"),
                profiles["SWIR"],
                t,
            )
            >= 0.999
        )
    support = ferric.astype("float32") + hydroxyl + quartz
    support[~all_valid] = np.nan
    write(
        "ASTER_Coincident_Spectral_Groups",
        support,
        t,
        group="ASTER spectral indicators",
        units="0-3 spectral groups",
        visible=False,
        quantity="spectral_group_count",
        formula="ferric+hydroxyl+quartz; optical anomalous occupancy>=25%, counted on thermal grid",
        basis="mixed calibrated spectral groups; correlated evidence",
        source_bands=tuple(bands),
        screening="heuristic VNIR QA and required finite telescope bands",
    )
    high = (support >= 2).astype("uint8")
    for geometry, value in shapes(high, mask=high.astype(bool), transform=t["transform"]):
        geom = shape(geometry).intersection(aoi)
        if value and geom.area >= min_area_m2:
            polygons.append(
                {
                    "area_ha": geom.area / 10000,
                    "interpretation": "Coincident spectral response; alteration hypothesis, not mineral identification",
                    "evidence_family": "remote_sensing",
                    "geometry": geom,
                }
            )
    polygons.sort(key=lambda r: (-r["area_ha"], r["geometry"].centroid.x))
    for i, row in enumerate(polygons, 1):
        row["alteration_id"] = f"ALT-{i:03d}"
    frame = gpd.GeoDataFrame(
        pd.DataFrame(
            polygons,
            columns=["area_ha", "interpretation", "evidence_family", "geometry", "alteration_id"],
        ),
        geometry="geometry",
        crs=epsg,
    )  # ty: ignore[no-matching-overload]
    scene = {
        "acquisition_date": metadata["CALENDARDATE"],
        "scene_cloud_percent": metadata.get("SCENECLOUDCOVERAGE"),
        "calibration": calibration,
        "corrected_products": corrected_provenance,
        "optical_basis": {
            t: "surface reflectance"
            if any(p["band"] in channels for p in corrected_provenance)
            else "TOA reflectance"
            for t, channels in (
                ("VNIR", ("1", "2", "3N")),
                ("SWIR", ("4", "5", "6", "7", "8", "9")),
            )
            if t in profiles
        },
        "swir_available": swir_available,
        "data_gaps": []
        if swir_available
        else [
            "Post-March-2008 SWIR excluded; hydroxyl and carbonate optical responses unavailable"
        ],
        "solar_direction": metadata["SOLARDIRECTION"],
        "esun": ESUN,
        "source_sha256": source_hash,
        "source_bytes": hdf.stat().st_size,
        "statistics": statistics,
        "polygons": len(frame),
        "qa_bits": QA_BITS,
        "notes": [
            "Optical indices use declared surface-reflectance products where supplied, otherwise L1B TOA reflectance. No atmospheric or terrain correction is claimed for TOA bands.",
            "SWIR crosstalk correction is not documented in this scene metadata; no unverified correction is asserted.",
            "TIR indices use at-sensor radiance at 90 m, not surface emissivity or mineral abundance.",
            "Supplied AST_05 emissivity bands are delivered separately; radiance-based lithologic formulae are not silently applied to emissivity.",
            "Thresholds are relative to screened pixels in the supplied analysis boundary. Spectral groups are correlated, not independent exploration evidence.",
            "Coincidence: at least two of ferric, hydroxyl-group, quartz responses; optical responses occupy >=25% of a thermal pixel; minimum polygon area configured.",
            "Cloud, water, vegetation and shadow screening is heuristic; no validated pixel cloud product was supplied.",
            "L1B geolocation is warped using scene ground-control points; no terrain orthorectification or subpixel field registration is asserted.",
        ],
        "references": REFERENCES,
    }
    (output / "ASTER_Processing.json").write_text(json.dumps(scene, indent=2), encoding="utf-8")
    return products, frame, scene
