"""Read declared ASTER surface products without guessing collection-specific scaling."""

from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.warp import Resampling, reproject

from mining_pipeline.core.datasets.fingerprints import sha256_file


def resolve_products(products, resolve, fingerprint):
    resolved = []
    for item in products:
        item: dict[str, Any] = dict(item, bands={k: dict(v) for k, v in item["bands"].items()})
        for band in item["bands"].values():
            band["path"] = str(resolve(band["path"]))
            fingerprint(Path(band["path"]), f"ASTER {item['product']} surface product")
        if item.get("valid_mask"):
            item["valid_mask"] = str(resolve(item["valid_mask"]))
            fingerprint(Path(item["valid_mask"]), "ASTER supplied valid-pixel mask")
        resolved.append(item)
    return resolved


def read_products(products, profiles, *, acquisition_date):
    bands, provenance = {}, []
    for product in products:
        kind = product["product"]
        if kind not in {"AST_07", "AST_07XT", "AST_05"}:
            raise ValueError(f"unsupported ASTER surface product {kind}")
        if not product.get("version") or product.get("acquisition_date") != acquisition_date:
            raise ValueError(
                "ASTER surface products require a version and matching acquisition date"
            )
        channels = set(product["bands"])
        allowed = (
            {"10", "11", "12", "13", "14"}
            if kind == "AST_05"
            else {"1", "2", "3N", "4", "5", "6", "7", "8", "9"}
        )
        if not channels or not channels <= allowed:
            raise ValueError(f"invalid channels in {kind}")
        for group in (
            {"10", "11", "12", "13", "14"},
            {"1", "2", "3N"},
            {"4", "5", "6", "7", "8", "9"},
        ):
            if channels & group and not group <= channels:
                raise ValueError(
                    "provide complete ASTER telescope groups to avoid mixed calibration"
                )
        if channels & {"4", "5", "6", "7", "8", "9"} and date.fromisoformat(
            acquisition_date
        ) >= date(2008, 4, 1):
            raise ValueError("post-March-2008 SWIR is not valid surface reflectance")
        for band, config in product["bands"].items():
            if band in bands:
                raise ValueError(f"duplicate corrected ASTER band {band}")
            telescope = (
                "VNIR" if band in {"1", "2", "3N"} else "TIR" if kind == "AST_05" else "SWIR"
            )
            target = profiles[telescope]
            with rasterio.open(config["path"]) as ds:
                if ds.crs is None:
                    raise ValueError("corrected ASTER band has no CRS")
                index = int(config.get("index", 1))
                scale, offset = config.get("scale"), config.get("offset")
                if scale is None or offset is None:
                    raise ValueError(
                        "declare the product's scale and offset; collection defaults are not assumed"
                    )
                scale, offset = float(scale), float(offset)
                if not np.isfinite([scale, offset]).all() or scale <= 0:
                    raise ValueError("invalid ASTER surface-product scaling")
                raw = ds.read(index, masked=True).astype("float32").filled(np.nan)
                low, high = map(float, config["valid_range"])
                if not np.isfinite([low, high]).all() or low >= high:
                    raise ValueError("invalid raw ASTER product range")
                values = np.where((raw >= low) & (raw <= high), raw * scale + offset, np.nan)
                values[(values < 0) | ((values > 1) & (kind == "AST_05"))] = np.nan
                result = np.full((target["height"], target["width"]), np.nan, "float32")
                reproject(
                    values,
                    result,
                    src_transform=ds.transform,
                    src_crs=ds.crs,
                    dst_transform=target["transform"],
                    dst_crs=target["crs"],
                    src_nodata=np.nan,
                    dst_nodata=np.nan,
                    resampling=Resampling.average,
                )
            if product.get("valid_mask"):
                with rasterio.open(product["valid_mask"]) as ds:
                    source_mask = ds.read(1, masked=True).filled(0).astype("float32")
                    if not np.isin(source_mask, [0, 1]).all():
                        raise ValueError("ASTER valid_mask must contain binary 0/1 values")
                    mask = np.zeros(result.shape, "float32")
                    reproject(
                        source_mask,
                        mask,
                        src_transform=ds.transform,
                        src_crs=ds.crs,
                        dst_transform=target["transform"],
                        dst_crs=target["crs"],
                        resampling=Resampling.average,
                    )
                result[mask < 1] = np.nan
            if not np.isfinite(result).any():
                raise ValueError(f"corrected ASTER band {band} has no valid pixels over the AOI")
            bands[band] = result
            provenance.append(
                {
                    "band": band,
                    "product": kind,
                    "version": str(product["version"]),
                    "acquisition_date": acquisition_date,
                    "source_sha256": sha256_file(Path(config["path"])),
                    "scale": scale,
                    "offset": offset,
                    "valid_range": [low, high],
                    "units": "surface emissivity" if kind == "AST_05" else "surface reflectance",
                    "valid_mask_sha256": sha256_file(Path(product["valid_mask"]))
                    if product.get("valid_mask")
                    else None,
                }
            )
    return bands, provenance
