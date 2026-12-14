"""Semantic QGIS views of verified satellite evidence, with optional diagnostic layers."""

from __future__ import annotations

import colorsys
import json
import os
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Literal

import numpy as np
import rasterio
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.remote_sensing.provider_classes import provider_classes
from mining_pipeline.core.remote_sensing.satellite_common import resolve_path, verify_product
from mining_pipeline.core.remote_sensing.spectral_contract import read_spectral_processing
from mining_pipeline.products import color_ramps, qgis_project
from mining_pipeline.products.qgis_profile import (
    LayerSelection,
    ProjectProfile,
    write_project_profile,
)


class ProductSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_name: str = Field(min_length=1)
    scene_id: str | None = Field(default=None, min_length=1)
    visible: bool = True


#: The record of how a run's QGIS project styles each layer, beside the run's products; the
#: mineral-systems and satellite packages style the same layers from it.
LAYER_STYLES = "Satellite_Layer_Styles.json"


def layer_style(layer: dict) -> qgis_project.RasterStyle | None:
    """The QGIS style one record of a run's ``LAYER_STYLES`` gives its layer: provider classes in
    the run's colours, a three-band composite on the run's band limits, or a quantity between the
    run's limits on the palette the colour standard now gives it; ``None`` for a layer the run
    styled none of these ways (its masks and quality layers)."""

    bands = [int(band) for band in layer.get("bands") or [1]]
    if layer.get("categories"):
        return qgis_project.RasterStyle(
            kind="paletted",
            categories=tuple(tuple(item) for item in layer["categories"]),
            band=bands[0],
        )
    if len(bands) == 3 and layer.get("band_limits"):
        return qgis_project.RasterStyle(
            kind="rgb",
            red_band=bands[0],
            green_band=bands[1],
            blue_band=bands[2],
            band_limits=tuple((float(low), float(high)) for low, high in layer["band_limits"]),
        )
    if layer.get("scale"):
        low, high = float(layer["scale"]["minimum"]), float(layer["scale"]["maximum"])
        scale = color_ramps.resolve_scale(
            color_ramps.quantity_style(layer["quantity"], unit=layer["unit"]),
            np.array([low, high]),
            limits=(low, high),
        )
        return replace(qgis_project.style_from_scale(scale), band=bands[0])
    return None


def _purpose(record, spectral):
    quantity = spectral.output_quantity
    if "uncertainty" in quantity:
        return "uncertainty"
    if record.get("evidence_role") in {"coverage", "coverage_support"}:
        return "coverage"
    if quantity in {"quality_flags", "observation_count", "cloud_distance", "mineral_fit"}:
        return "quality"
    if quantity in {"surface_temperature", "at_sensor_radiance", "atmospheric_radiance"}:
        return "thermal_context"
    if quantity in {"display_rgb", "surface_reflectance"}:
        return "optical_context"
    if quantity in {"mineral_identification", "mineral_band_depth", "spectral_index"}:
        return "geological_support"
    return "surface_measurement"


def _bands(spectral, count):
    if count == 1:
        return [1], "scalar"
    if spectral.output_quantity == "mineral_identification":
        return [], "multi-band category layout is not declared"
    if spectral.output_quantity == "display_rgb" and count == 3:
        return [1, 2, 3], "declared RGB channels"
    good = [
        (i, band) for i, band in enumerate(spectral.bands, 1) if i <= count and not band.bad_band
    ]
    # A band that records only its wavelength range (Sentinel-2's SAFE metadata) is placed at the
    # range's middle; that is enough to choose display channels and claims no measured centre.
    measured = [
        (i, centre) for i, band in good if (centre := _display_wavelength(band)) is not None
    ]
    if spectral.output_quantity == "surface_reflectance" and measured:
        chosen = [
            min(measured, key=lambda item: abs(item[1] - value)) for value in (0.65, 0.56, 0.48)
        ]
        if len({i for i, _ in chosen}) == 3 and all(
            abs(centre - value) <= 0.1
            for (_, centre), value in zip(chosen, (0.65, 0.56, 0.48), strict=True)
        ):
            return [i for i, _ in chosen], "RGB wavelengths " + "/".join(
                f"{centre:.3f}" for _, centre in chosen
            ) + " um"
    if good:
        return [good[0][0]], f"band {good[0][0]} ({good[0][1].band_id}); full cube retained"
    return [], "no declared usable spectral band"


def _display_wavelength(band) -> float | None:
    if band.wavelength_center_um is not None:
        return float(band.wavelength_center_um)
    if band.wavelength_range_um is not None:
        return float(sum(band.wavelength_range_um) / 2.0)
    return None


def _category_style(codes, contract):
    labels = {
        str(code): entry.name
        for code, entry in provider_classes(
            contract.provenance.parameters.get("class_legend")
        ).items()
    }
    categories = []
    for code in sorted(codes):
        rgb = colorsys.hsv_to_rgb((code * 0.61803398875) % 1, 0.6, 0.8)
        colour = "#" + "".join(f"{round(channel * 255):02x}" for channel in rgb)
        categories.append((code, str(labels.get(str(code), f"Provider code {code}")), colour))
    return qgis_project.RasterStyle(
        kind="paletted", categories=tuple(categories), resampling="nearest"
    )


def write_project(
    products: list[dict],
    output_dir: Path,
    *,
    target_epsg: int,
    base: Path,
    title: str = "Satellite surface evidence",
    profile: Literal["essentials", "all"] = "essentials",
    selection: list[dict] | None = None,
) -> dict:
    """Publish an explicit view profile; diagnostics remain accessible without obscuring evidence."""
    if profile not in {"essentials", "all"}:
        raise ValueError("satellite view profile must be essentials or all")
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    path, full = output_dir / "Satellite_Evidence.qgz", output_dir / "Satellite_All.qgz"
    if path.exists() or full.exists():
        raise ValueError("satellite QGIS project already exists")
    chosen = {}
    for value in selection or ():
        item = ProductSelection.model_validate(value)
        matches = [
            i
            for i, record in enumerate(products)
            if record["name"] == item.product_name
            and (item.scene_id is None or record.get("scene_id") == item.scene_id)
        ]
        if len(matches) != 1:
            raise ValueError(
                "view selection must identify one product with scene_id and product_name"
            )
        if matches[0] in chosen:
            raise ValueError("view selection repeats a product")
        chosen[matches[0]] = item.visible
    held, limits, omitted = [], defaultdict(list), []
    rgb_limits = defaultdict(list)
    for ordinal, record in enumerate(products):
        resolved = {
            **record,
            **{key: str(resolve_path(record[key], base=base)) for key in ("path", "contract")},
        }
        contract = verify_product(resolved)
        spectral = read_spectral_processing(contract)
        with rasterio.open(resolved["path"]) as dataset:
            indexes, band_basis = _bands(spectral, dataset.count)
            if not indexes:
                omitted.append(
                    {
                        "scene_id": record.get("scene_id"),
                        "name": record["name"],
                        "reason": band_basis,
                    }
                )
                continue
            categorical = spectral.output_quantity == "mineral_identification"
            codes, count = set(), 0
            lows, highs = np.full(len(indexes), np.inf), np.full(len(indexes), -np.inf)
            for _, window in dataset.block_windows(1):
                data = dataset.read(indexes, window=window, masked=True)
                valid = ~np.ma.getmaskarray(data) & np.isfinite(data.data)
                count += int(valid.all(axis=0).sum())
                for index in range(len(indexes)):
                    values = data.data[index][valid[index]]
                    if values.size:
                        lows[index], highs[index] = (
                            min(lows[index], float(values.min())),
                            max(highs[index], float(values.max())),
                        )
                        if categorical:
                            if np.any(values != np.floor(values)):
                                raise ValueError(
                                    "provider categorical raster contains noninteger codes"
                                )
                            codes.update(int(value) for value in np.unique(values))
            fraction = count / (dataset.width * dataset.height)
        if categorical and not codes:
            omitted.append(
                {
                    "scene_id": record.get("scene_id"),
                    "name": record["name"],
                    "reason": "No observed provider categories; source remains in the evidence inventory",
                }
            )
            continue
        unit = contract.quantities[0].unit or "unrecorded"
        key = (
            spectral.sensor,
            spectral.source_product,
            spectral.output_quantity,
            spectral.formula,
            tuple(spectral.bands[i - 1].band_id for i in indexes if i <= len(spectral.bands)),
            unit,
        )
        if np.isfinite([lows[0], highs[0]]).all():
            limits[key].extend((float(lows[0]), float(highs[0])))
        if len(indexes) == 3 and np.isfinite([lows, highs]).all():
            rgb_limits[key].append((lows.copy(), highs.copy()))
        screened = any(
            stage.name == "quality_mask" and stage.status in {"applied", "provider_applied"}
            for stage in spectral.stages
        )
        area = record.get("area_coverage", {})
        usable = area.get("usable_fraction_of_overlap") if isinstance(area, dict) else None
        fraction = float(usable) if usable is not None else fraction
        if not np.isfinite(fraction) or not 0 <= fraction <= 1:
            raise ValueError("usable coverage fraction must be finite and between zero and one")
        held.append(
            {
                "ordinal": ordinal,
                "record": resolved,
                "contract": contract,
                "spectral": spectral,
                "key": key,
                "indexes": indexes,
                "band_basis": band_basis,
                "lows": lows,
                "highs": highs,
                "codes": codes,
                "fraction": fraction,
                "screened": screened,
                "purpose": _purpose(record, spectral),
                "has_values": bool(count),
            }
        )
    optical = [item for item in held if item["purpose"] == "optical_context" and item["has_values"]]
    best = max(
        optical,
        key=lambda item: (
            item["screened"],
            item["fraction"],
            len(item["indexes"]) == 3,
            item["spectral"].acquisition_time or "",
            -item["ordinal"],
        ),
        default=None,
    )
    layers, styles, selections = [], [], []
    groups = {
        "optical_context": "Optical context",
        "geological_support": "Geological evidence",
        "coverage": "Coverage",
        "quality": "Optional / quality and coverage",
        "uncertainty": "Optional / uncertainty",
        "thermal_context": "Optional / thermal context",
        "surface_measurement": "Optional / surface measurements",
    }
    for item in held:
        record, spectral, contract, key = (
            item[name] for name in ("record", "spectral", "contract", "key")
        )
        values = limits[key]
        scale = None
        if item["codes"]:
            style = _category_style(item["codes"], contract)
            rendering = (
                "Categorical provider codes; no interpolated colours or inferred mineral names"
            )
        elif len(item["indexes"]) == 3:
            pairs = rgb_limits[key]
            low_values = np.min([pair[0] for pair in pairs], axis=0) if pairs else item["lows"]
            high_values = np.max([pair[1] for pair in pairs], axis=0) if pairs else item["highs"]
            band_limits = tuple(
                (float(low), float(high))
                if np.isfinite([low, high]).all() and high > low
                else (0.0, 1.0)
                for low, high in zip(low_values, high_values, strict=True)
            )
            style = qgis_project.RasterStyle(
                kind="rgb",
                red_band=item["indexes"][0],
                green_band=item["indexes"][1],
                blue_band=item["indexes"][2],
                band_limits=band_limits,
            )
            rendering = item["band_basis"]
        else:
            bounds = (min(values), max(values)) if values and min(values) < max(values) else None
            scale = color_ramps.resolve_scale(
                color_ramps.quantity_style(spectral.output_quantity, unit=key[-1]),
                values,
                limits=bounds,
            )
            style = (
                qgis_project.gray_style(scale.minimum, scale.maximum)
                if item["purpose"] == "quality"
                else qgis_project.style_from_scale(scale)
            )
            style = replace(style, band=item["indexes"][0])
            rendering = "Shared physical limits among comparable layers; " + item["band_basis"]
        visible = item["has_values"] and (
            chosen.get(item["ordinal"], False)
            if selection is not None
            else (
                profile == "all"
                and item["purpose"] not in {"quality", "uncertainty"}
                or item is best
                or item["purpose"] in {"geological_support", "coverage"}
                and item["screened"]
            )
        )
        within_profile = profile == "all" or (
            item["ordinal"] in chosen if selection is not None else visible
        )
        name = f"{record.get('scene_id', spectral.sensor)} / {record['name']} [{key[-1]}]"
        if item["band_basis"] != "scalar":
            name += f" / {item['band_basis']}"
        source = Path(os.path.relpath(record["path"], output_dir)).as_posix()
        group = groups[item["purpose"]]
        layers.append(
            qgis_project.QgzLayer(
                name=name,
                source=source,
                geometry="Raster",
                provider="gdal",
                group=group,
                visible=visible,
                read_only=True,
                raster_style=style,
                crs_wkt=contract.spatial.processing_crs,
            )
        )
        if within_profile:
            selections.append(
                LayerSelection(
                    source=source, source_name=name, name=name, group=group, visible=visible
                )
            )
        styles.append(
            {
                "scene_id": record.get("scene_id"),
                "name": record["name"],
                "path": source,
                "sha256": record["sha256"],
                "contract_sha256": record["contract_sha256"],
                "quantity": spectral.output_quantity,
                "unit": key[-1],
                "scale": scale.as_dict()
                if scale is not None and item["purpose"] != "quality"
                else None,
                "rendering": rendering,
                "bands": item["indexes"],
                "band_limits": list(style.band_limits),
                "categories": list(style.categories),
                "purpose": item["purpose"],
                "visible": visible,
                "within_profile": within_profile,
                "selection_basis": "explicit scene/product selector"
                if item["ordinal"] in chosen
                else (
                    "highest usable optical coverage"
                    if item["screened"]
                    else "best available optical context; pixel-quality screening is unrecorded"
                )
                if item is best
                else "semantic evidence role and quality prerequisites",
                "quality_screened": item["screened"],
                "usable_fraction": item["fraction"] if item["screened"] else None,
                "limitations": list(spectral.limitations),
            }
        )
    qgis_project.write_layered_qgz(
        full, epsg=target_epsg, title=title + " - inventory", layers=layers
    )
    if selections:
        view = write_project_profile(full, path, ProjectProfile(title=title, layers=selections))
    else:
        qgis_project.write_layered_qgz(
            path, epsg=target_epsg, title=title + " - no usable layers", layers=[]
        )
        view = {
            "profile_layers": 0,
            "basis": "No layers selected for this view; available products remain in Satellite_All.qgz and source or scene gaps remain in Satellite_Evidence.json.",
        }
    style_path = output_dir / LAYER_STYLES
    style_path.write_text(
        json.dumps(
            {
                "profile": profile,
                "selection": selection,
                "profile_binding": view,
                "layers": styles,
                "not_rendered": omitted,
            },
            indent=2,
        ),
        encoding="utf8",
    )
    return {
        "project": str(path),
        "full_project": str(full),
        "styles": str(style_path),
        "profile": profile,
        "layer_count": len(selections),
        "inventory_layer_count": len(layers),
        "visible_layer_count": sum(row["visible"] for row in styles),
        "not_rendered": omitted,
        "hidden": [
            {"scene_id": row["scene_id"], "name": row["name"], "purpose": row["purpose"]}
            for row in styles
            if row["within_profile"] and not row["visible"]
        ],
        "excluded": [
            {
                "scene_id": row["scene_id"],
                "name": row["name"],
                "purpose": row["purpose"],
                "available_in": full.name,
            }
            for row in styles
            if not row["within_profile"]
        ],
    }
