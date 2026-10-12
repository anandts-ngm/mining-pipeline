"""Embed georeferenced raster displays with their colour scales into existing scenes."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import rasterio

from mining_pipeline.products import color_ramps
from mining_pipeline.products.ip_evidence import raster_preview
from mining_pipeline.products.magnetic_scene import _png_data_uri
from mining_pipeline.products.scene_browser import _json_safe


def raster_surface(
    path,
    *,
    name,
    epsg,
    minimum,
    maximum,
    units,
    ramp="spectral",
    note="",
    maximum_size=1600,
    quantity="magnitude",
    color_scale=None,
):
    """Keep raster masks and bounds; the scene and raster must already share a projected CRS."""
    if not np.isfinite([minimum, maximum]).all() or maximum <= minimum:
        raise ValueError("raster display limits must be finite and increasing")
    from rasterio.enums import Resampling

    from mining_pipeline.core.spatial.raster_writers import read_physical

    with rasterio.open(path) as dataset:
        if dataset.crs is None or dataset.crs.to_epsg() != epsg:
            raise ValueError("raster and scene must use the same CRS")
        tags = dataset.tags()
        reduction = min(1.0, maximum_size / max(dataset.width, dataset.height))
        sampled = read_physical(
            dataset,
            1,
            out_shape=(
                max(1, round(dataset.height * reduction)),
                max(1, round(dataset.width * reduction)),
            ),
            resampling=Resampling.nearest,
        )
    style = color_ramps.quantity_style(
        quantity, unit=units, signed=True if ramp == "diverging" else None
    )
    display = (
        color_ramps.color_scale_from_dict(color_scale)
        if color_scale is not None
        else color_ramps.resolve_scale(
            replace(style, ramp=ramp), sampled, limits=(minimum, maximum)
        )
    )
    if display.unit != units or display.quantity != quantity:
        raise ValueError("Raster colour scale differs from its declared quantity or unit")
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    metadata = {
        "display_color_scale": display.as_dict(),
        "source_path": str(Path(path)),
        "source_sha256": sha256_file(path),
        "processing_crs": f"EPSG:{epsg}",
        "quantity": quantity,
        "unit": units,
        "method": tags.get(
            "method", "Raster display; scientific method remains in source metadata"
        ),
        "source_processing_version": tags.get(
            "processing_baseline", tags.get("processing_version", "unrecorded")
        ),
    }
    image, bounds = raster_preview(
        {
            "path": path,
            "minimum": minimum,
            "maximum": maximum,
            "units": units,
            "ramp": ramp,
            "color_scale": display.as_dict(),
            "physical": True,
        },
        maximum_size=maximum_size,
    )
    return {
        "name": name,
        "extent": list(bounds),
        "image": _png_data_uri(np.asarray(image)),
        "scientific_metadata": metadata,
        "legend": {
            **display.as_dict(),
            "units": units,
            "colours": [
                "#" + "".join(f"{int(round(channel * 255)):02x}" for channel in colour)
                for colour in color_ramps.sample_colours(display.palette, 16)
            ],
            "note": note,
        },
    }


def context_rasters(output, records, *, epsg):
    """Deliver native evidence and bounded display images without changing its calibration."""
    import rasterio.shutil as rio_shutil  # ty: ignore[unresolved-import]
    from rasterio.enums import ColorInterp, Resampling

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.spatial import raster_writers
    from mining_pipeline.products.context_tables import _Copies
    from mining_pipeline.products.qgis_project import QgzLayer, RasterStyle, style_from_scale

    layers, surfaces, evidence = [], [], []
    copies = {}
    native_copies = _Copies(output)
    for index, value in enumerate(records, 1):
        item = dict(value) if isinstance(value, dict) else {"name": value[0], "path": value[1]}
        source_path = Path(item["path"]).resolve()
        maximum_size = int(item.get("maximum_size", 1600))
        if maximum_size < 1:
            raise ValueError("raster preview size must be positive")
        with rasterio.open(source_path) as source:
            if source.crs is None:
                raise ValueError(f"context raster requires a declared CRS: {source_path}")
            if source_path in copies:
                target, components = copies[source_path]
            else:
                components = {
                    str(Path(path).resolve()): sha256_file(Path(path)) for path in source.files
                }
                target = Path(output) / f"Context_Raster_{index:02d}{source_path.suffix}"
            if source_path in copies:
                pass
            elif source.driver == "GTiff":
                native_copies.copy(
                    source_path, target=target, expected=components[str(source_path)]
                )
                for path in source.files:
                    component = Path(path)
                    if component.resolve() == source_path.resolve():
                        continue
                    if not component.name.startswith(source_path.name + "."):
                        raise ValueError("GeoTIFF evidence has an unsupported external dependency")
                    delivered_component = target.with_name(
                        target.name + component.name[len(source_path.name) :]
                    )
                    native_copies.copy(
                        component,
                        target=delivered_component,
                        expected=components[str(component.resolve())],
                    )
                    if sha256_file(delivered_component) != components[str(component.resolve())]:
                        raise ValueError("context raster dependency changed during delivery")
                if sha256_file(target) != components[str(source_path.resolve())]:
                    raise ValueError("context raster changed during delivery")
            else:
                target = target.with_suffix(".tif")
                with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
                    rio_shutil.copy(
                        source,
                        target,
                        driver="GTiff",
                        tiled=True,
                        compress="deflate",
                        BIGTIFF="IF_SAFER",
                    )
                with rasterio.open(target, "r+") as delivered:
                    raster_writers.copy_metadata(source, delivered)
                if any(sha256_file(Path(path)) != digest for path, digest in components.items()):
                    raise ValueError("context raster dependency changed during delivery")
            copies[source_path] = (target, components)
            bands = item.get("bands")
            kind = item.get("kind", "pseudocolor")
            if kind == "rgb" and bands is None:
                colours = (ColorInterp.red, ColorInterp.green, ColorInterp.blue)
                if not all(colour in source.colorinterp for colour in colours):
                    raise ValueError("multiband context requires explicit RGB band identities")
                bands = [source.colorinterp.index(colour) + 1 for colour in colours]
            if kind == "rgb":
                if bands is None:
                    raise ValueError("RGB source band identities are unavailable")
                bands = [int(band) for band in bands]
            else:
                bands = [int(item.get("band", 1))]
            if len(bands) != (3 if kind == "rgb" else 1) or any(
                band not in source.indexes for band in bands
            ):
                raise ValueError("context display references unavailable source bands")
            scale = min(1.0, maximum_size / max(source.width, source.height))
            data = raster_writers.read_physical(
                source,
                bands,
                out_shape=(
                    len(bands),
                    max(1, round(source.height * scale)),
                    max(1, round(source.width * scale)),
                ),
                resampling=Resampling.nearest,
            )
            limits = item.get("band_limits") if kind == "rgb" else None
            unit = item.get("units", item.get("unit", source.units[bands[0] - 1] or "unit unknown"))
            display = None
            if kind == "rgb":
                limits = (
                    tuple((float(low), float(high)) for low, high in limits)
                    if limits
                    else tuple(color_ramps.stretch_limits(np.ma.compressed(band)) for band in data)
                )
                style = RasterStyle(
                    kind="rgb",
                    red_band=bands[0],
                    green_band=bands[1],
                    blue_band=bands[2],
                    band_limits=limits,
                )
            else:
                policy = color_ramps.quantity_style(
                    item.get("quantity", "magnitude"),
                    unit=unit,
                    signed=True if item.get("ramp") == "diverging" else None,
                )
                if item.get("ramp") is not None:
                    policy = replace(policy, ramp=item["ramp"])
                if item.get("color_scale") is not None:
                    display = color_ramps.color_scale_from_dict(item["color_scale"])
                    if display.unit != unit or display.quantity != policy.quantity:
                        raise ValueError(
                            "Context colour scale differs from its declared quantity or unit"
                        )
                else:
                    display = color_ramps.resolve_scale(policy, data[0])
                    if "minimum" in item or "maximum" in item:
                        display = color_ramps.resolve_scale(
                            policy,
                            data[0],
                            limits=(
                                float(item.get("minimum", display.minimum)),
                                float(item.get("maximum", display.maximum)),
                            ),
                        )
                low, high = display.minimum, display.maximum
                limits = ((low, high),)
                style = (
                    RasterStyle(kind="gray", minimum=low, maximum=high, band=bands[0])
                    if kind == "gray"
                    else style_from_scale(display, band=bands[0])
                )
            metadata = {
                **item.get("scientific_metadata", {}),
                "source_components_sha256": components,
                "native_raster_contract": json.loads(raster_writers.source_contract(source)),
                "display_color_scale": display.as_dict() if display is not None else None,
                "display_bands": bands,
                "display_band_identities": [
                    {
                        "band": band,
                        "description": source.descriptions[band - 1],
                        "unit": source.units[band - 1],
                        "scale": source.scales[band - 1],
                        "offset": source.offsets[band - 1],
                        "tags": raster_writers.metadata_namespaces(source)[band],
                    }
                    for band in bands
                ],
                "display_only": {
                    "resampling": "nearest",
                    "maximum_pixels_per_axis": maximum_size,
                    "stretch": "declared limits"
                    if item.get("band_limits") or "minimum" in item
                    else "2–98 percentile preview stretch",
                    "physical_values": "stored value × scale + offset",
                    "planning_support": "No additional observations or subsurface score from display images",
                },
            }
            preview = dict(
                item,
                path=target,
                kind=kind,
                bands=bands,
                band=bands[0],
                physical=True,
                target_crs=f"EPSG:{epsg}",
                units=unit,
            )
            if kind == "rgb":
                preview["band_limits"] = limits
                legend = {
                    "kind": "rgb",
                    "bands": bands,
                    "band_limits": limits,
                    "note": "Separate band stretches; colours are a display composite, not mineral classes.",
                }
            else:
                assert display is not None
                preview.update(minimum=limits[0][0], maximum=limits[0][1])
                preview["color_scale"] = display.as_dict()
                legend = {
                    **display.as_dict(),
                    "units": unit,
                    "colours": [
                        "#" + "".join(f"{round(channel * 255):02x}" for channel in colour)
                        for colour in color_ramps.sample_colours(display.palette, 16)
                    ],
                    "note": item.get(
                        "note",
                        "Display stretch; source qualification and native resolution remain authoritative.",
                    ),
                }
            image, bounds = raster_preview(preview, maximum_size=maximum_size)
            shared = {
                "name": item["name"],
                "role": item.get("role", "unrecorded"),
                "scientific_metadata": metadata,
                "dataset_manifest": item.get("dataset_manifest"),
                "qualification": item.get("qualification"),
            }
            surfaces.append(
                {
                    **shared,
                    "visible_default": bool(item.get("visible", False)),
                    "extent": list(bounds),
                    "image": _png_data_uri(np.asarray(image)),
                    "legend": legend,
                }
            )
            evidence.append(
                {
                    **shared,
                    "delivered_path": target.name,
                    "delivered_sha256": sha256_file(target),
                    "native_crs": source.crs.to_wkt(),
                }
            )
            layers.append(
                QgzLayer(
                    name=item["name"],
                    source=target.name,
                    geometry="Raster",
                    provider="gdal",
                    group=item.get("group", "Evidence context"),
                    visible=bool(item.get("visible", False)),
                    crs_wkt=source.crs.to_wkt(),
                    read_only=True,
                    raster_style=style,
                )
            )
    return layers, _json_safe(surfaces), _json_safe(evidence)


def context_vectors(output, records, *, epsg):
    """Retain declared vector records and show their geometry as qualified ground context."""
    from mining_pipeline.core.datasets.tabular_normalization import declared_vector
    from mining_pipeline.core.spatial.vector_io import to_target_crs, write_attribute_table
    from mining_pipeline.products.context_tables import _attributes, _canonical, _Copies
    from mining_pipeline.products.qgis_project import QgzLayer, polygon_outline
    from mining_pipeline.products.target_scene import _marker_rings, _polygon_rings

    layers, overlays, evidence = [], [], []
    copies = _Copies(output)
    package = Path(output) / "Context_Vectors.gpkg"
    for index, item in enumerate(records, 1):
        first_native_layer = len(layers)
        frame, canonical = declared_vector(item, cache_root=Path(output) / ".normalized")
        delivered_manifests, components = [], []
        for manifest in canonical["normalized_manifests"]:
            _, delivered, assets = _canonical(manifest, copies)
            delivered_manifests.append(delivered.relative_to(Path(output)).as_posix())
            components.extend(assets)
        canonical["delivered_canonical_manifests"] = delivered_manifests
        canonical["canonical_source_components"] = components
        has_geometry = hasattr(frame, "geometry")
        source_crs = frame.crs.to_wkt() if has_geometry and frame.crs is not None else None
        spatially_located = has_geometry and source_crs is not None
        if spatially_located:
            frame = to_target_crs(frame, epsg)
        web_display = spatially_located and bool(item.get("web_display_eligible", True))
        exclude_from_bounds = not spatially_located or bool(item.get("exclude_from_bounds", False))
        colour = item.get("colour", [0.35, 0.55, 0.7])
        if (
            len(colour) != 3
            or not np.isfinite(colour).all()
            or any(channel < 0 or channel > 1 for channel in colour)
        ):
            raise ValueError("context colour requires three finite channels between zero and one")
        qgis_colour = ",".join(str(round(channel * 255)) for channel in colour) + ",255"
        metadata = {
            **item.get("scientific_metadata", {}),
            **canonical,
            "source_path": str(Path(item["path"]).resolve()),
            "source_layer": item["layer"],
            "source_crs": source_crs,
            "display_geometry": "Ground outlines and point symbols; source Z and interval support retained in native evidence; display adds no subsurface measurement",
            "web_display_eligible": web_display,
            "exclude_from_bounds": exclude_from_bounds,
        }
        shared = {
            "name": item["name"],
            "role": item.get("role", "unrecorded"),
            "scientific_metadata": metadata,
            "dataset_manifest": item.get("dataset_manifest"),
            "qualification": item.get("qualification"),
            "source_family": item.get("source_family", "context"),
            "visible_default": web_display and bool(item.get("visible", False)),
            "exclude_from_bounds": exclude_from_bounds,
        }
        if not has_geometry:
            layer = f"context_{index:02d}_attributes"
            table, encoding = _attributes(frame)
            write_attribute_table(table, package, layer)
            metadata["native_attribute_encoding"] = encoding
            metadata["spatial_support"] = (
                "Aspatial source records; no coordinates or display geometry invented"
            )
            layers.append(
                QgzLayer(
                    name=item["name"],
                    source=f"{package.name}|layername={layer}",
                    geometry="None",
                    group=item.get("group", "Evidence context"),
                    visible=False,
                    read_only=True,
                )
            )
            overlays.append(
                {
                    **shared,
                    "source_count": len(frame),
                    "unlocated_count": len(frame),
                    "invalid_geometry_count": 0,
                    "classes": [],
                    "rings": [],
                }
            )
            evidence.append(
                {
                    **shared,
                    "source_count": len(frame),
                    "displayed_feature_count": 0,
                    "unlocated_count": len(frame),
                    "invalid_geometry_count": 0,
                    "normalized_manifest": canonical["normalized_manifests"][0],
                    "normalized_manifests": canonical["normalized_manifests"],
                    "native_sources": [record.source for record in layers[first_native_layer:]],
                }
            )
            continue
        if not spatially_located:
            metadata["spatial_support"] = (
                "Native geometry has an unknown CRS; retained for diagnostic inspection and excluded from spatial alignment"
            )
        rings = []
        located = frame.geometry.notna() & ~frame.geometry.is_empty
        supported = frame.geom_type.isin(
            {"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon"}
        )
        displayable = located & supported & frame.geometry.is_valid
        invalid_count = int((located & supported & ~frame.geometry.is_valid).sum())
        for geometry, names in (
            ("Point", {"Point", "MultiPoint"}),
            ("LineString", {"LineString", "MultiLineString"}),
            ("Polygon", {"Polygon", "MultiPolygon"}),
        ):
            selected = frame[located & frame.geom_type.isin(names)]
            if selected.empty:
                continue
            layer = f"context_{index:02d}_{geometry.casefold()}"
            selected.to_file(package, layer=layer, driver="GPKG")
            # Invalid source geometry remains inspectable in the native evidence;
            # displaying or repairing it would add unsupported spatial meaning.
            display = (
                selected[displayable.loc[selected.index]] if web_display else selected.iloc[:0]
            )
            if geometry == "Point":
                symbol = (
                    "marker",
                    {
                        "name": "circle",
                        "color": qgis_colour,
                        "size": "2",
                        "outline_color": "255,255,255,255",
                    },
                )
                feature_rings = _marker_rings(
                    display, key="context", label_column=item.get("label_field"), title_column=None
                )
            elif geometry == "LineString":
                symbol = ("line", {"line_color": qgis_colour, "line_width": "0.5"})
                feature_rings = _polygon_rings(display, "context")
            else:
                symbol = polygon_outline(qgis_colour, 0.45)
                feature_rings = _polygon_rings(display, "context")
            rings.extend(feature_rings)
            layers.append(
                QgzLayer(
                    name=item["name"]
                    + (f" | {geometry}" if len(set(frame.geom_type.dropna())) > 1 else ""),
                    source=f"{package.name}|layername={layer}",
                    geometry=geometry,
                    symbol=symbol,
                    group=item.get("group", "Evidence context"),
                    visible=web_display and bool(item.get("visible", False)),
                    epsg=epsg if spatially_located else None,
                    crs_unknown=not spatially_located,
                    read_only=True,
                    label_field=item.get("label_field"),
                )
            )
        unplaced = frame[~located | ~supported]
        if len(unplaced) or frame.empty:
            layer = f"context_{index:02d}_unplaced"
            table = unplaced.drop(columns=frame.geometry.name).copy()
            table["source_geometry_wkt"] = unplaced.geometry.to_wkt()
            write_attribute_table(table, package, layer)
            layers.append(
                QgzLayer(
                    name=item["name"] + " | records without supported display geometry",
                    source=f"{package.name}|layername={layer}",
                    geometry="None",
                    group=item.get("group", "Evidence context"),
                    visible=False,
                    read_only=True,
                )
            )
        display_count = len(frame) - len(unplaced) - invalid_count if web_display else 0
        overlays.append(
            {
                **shared,
                "source_count": len(frame),
                "unlocated_count": len(unplaced),
                "invalid_geometry_count": invalid_count,
                "classes": [
                    {
                        "key": "context",
                        "label": item["name"],
                        "colour": colour,
                        "count": display_count,
                    }
                ],
                "rings": rings,
            }
        )
        evidence.append(
            {
                **shared,
                "source_count": len(frame),
                "displayed_feature_count": display_count,
                "unlocated_count": len(unplaced),
                "invalid_geometry_count": invalid_count,
                "normalized_manifest": canonical["normalized_manifests"][0],
                "normalized_manifests": canonical["normalized_manifests"],
                "native_sources": [record.source for record in layers[first_native_layer:]],
            }
        )
    return layers, _json_safe(overlays), _json_safe(evidence)


def context_vector_dependencies(records):
    from mining_pipeline.core.datasets.tabular_normalization import vector_dependencies

    return sorted({path for item in records for path in vector_dependencies(item)})


def _scene_local_path(value, parent):
    from urllib.parse import unquote, urlsplit

    value = value.get("path") if isinstance(value, dict) else value
    if not isinstance(value, (str, Path)):
        return None
    path = Path(value)
    if not path.is_absolute():
        link = urlsplit(str(value))
        if link.scheme or link.netloc:
            raise ValueError("diagnostic scene assets require local file references")
        path = Path(parent) / unquote(link.path)
    return path.resolve(strict=True)


def _model_scene_records(item):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.scientific_scene import ScientificScene

    path = Path(item["path"]).resolve(strict=True)
    if item.get("sha256") is not None and sha256_file(path) != item["sha256"]:
        raise ValueError("diagnostic source scene hash differs from its descriptor")
    scene = ScientificScene.read(path)
    requested = set(item.get("node_ids", []))
    bodies = [
        record
        for record in scene.payload.get("bodies", [])
        if not requested or record["node_id"] in requested
    ]
    if requested - {record["node_id"] for record in bodies}:
        raise ValueError("requested diagnostic model node is absent from its source scene")
    return path, scene, bodies


def model_scene_dependencies(records):
    """Use the same local asset closure for input snapshots and diagnostic display delivery."""
    from mining_pipeline.core.datasets.scene_transport import (
        read_scene_payload,
        scene_asset_dependencies,
    )

    paths = set()
    for item in records:
        path, _, bodies = _model_scene_records(item)
        paths.add(path)
        paths.update(scene_asset_dependencies(read_scene_payload(path, hydrate=False), path.parent))
        for body in bodies:
            for record in (body, body.get("scientific_metadata") or {}):
                for key in ("authoritative_vtu", "authoritative_vtu_path", "dataset_manifest"):
                    reference = record.get(key)
                    if isinstance(reference, dict) and "provenance" in reference:
                        continue
                    asset = _scene_local_path(reference, path.parent)
                    if asset is not None:
                        paths.update([asset] if asset.is_file() else asset.rglob("*"))
                root = _scene_local_path(record.get("dataset_manifest_asset_root"), path.parent)
                if root is not None:
                    paths.update([root] if root.is_file() else root.rglob("*"))
    return sorted(path for path in paths if path.is_file())


def context_models(output, records, *, epsg):
    """Reuse contextual model geometry and native assets without supplying planning volumes."""
    import copy

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.scientific_scene import ScientificScene
    from mining_pipeline.core.model_support import DIAGNOSTIC_ONLY, ModelSupport
    from mining_pipeline.products.context_tables import _Copies
    from mining_pipeline.products.programme_delivery import _canonical_gis

    output = Path(output)
    result, evidence, seen = [], [], set()
    copies = {}
    native_copies = _Copies(output)

    def copy_asset(source, target, expected=None):
        identity = (source.resolve(), target.resolve())
        digest = copies.get(identity) or sha256_file(source)
        if expected is not None and digest != expected:
            raise ValueError("diagnostic scene asset hash differs from its recorded identity")
        if identity in copies:
            return digest
        native_copies.copy(source, target=target, expected=digest)
        if sha256_file(target) != digest or sha256_file(source) != digest:
            raise ValueError("diagnostic scene asset changed during delivery")
        copies[identity] = digest
        return digest

    def deliver_contract(record, source_parent):
        reference = record.get("dataset_manifest")
        if isinstance(reference, dict) and "provenance" in reference:
            manifest = None
        else:
            manifest = _scene_local_path(reference, source_parent)
        assets = _scene_local_path(record.get("dataset_manifest_asset_root"), source_parent)
        if assets is not None and not assets.is_dir():
            raise ValueError("diagnostic dataset asset root must be a directory")
        if assets is not None:
            from mining_pipeline.core.datasets.fingerprints import sha256_value

            members = sorted(path for path in assets.rglob("*") if path.is_file())
            digest = sha256_value(
                {path.relative_to(assets).as_posix(): sha256_file(path) for path in members}
            )
            destination = output / f"Context_Dataset_{digest[:16]}"
            for source in members:
                copy_asset(source, destination / source.relative_to(assets))
            record["dataset_manifest_asset_root"] = destination.name
        if manifest is not None:
            if not manifest.is_file():
                raise ValueError("diagnostic dataset manifest must be a file")
            digest = sha256_file(manifest)
            destination = output / f"Context_Manifest_{digest[:16]}{manifest.suffix}"
            copy_asset(
                manifest,
                destination,
                reference.get("sha256") if isinstance(reference, dict) else None,
            )
            record["dataset_manifest"] = (
                {**reference, "path": destination.name, "sha256": digest}
                if isinstance(reference, dict)
                else destination.name
            )

    for item in records:
        source_path, scene, selected = _model_scene_records(item)
        if scene.payload["epsg"] != epsg:
            raise ValueError("diagnostic model scene and programme must share the same CRS")
        scene_hash = sha256_file(source_path)
        dependencies = {str(path): sha256_file(path) for path in model_scene_dependencies([item])}
        for body in selected:
            source_id = body["node_id"]
            identity = (scene_hash, source_id)
            if identity in seen:
                continue
            seen.add(identity)
            record = copy.deepcopy(body)
            support = ModelSupport.from_fields(record.get("qualification") or record)
            source_qualification = copy.deepcopy(record.get("qualification") or support.fields())
            reason = item.get(
                "planning_use",
                "Diagnostic contextual model; excluded from this programme's surface scout design and subsurface forecasts. Native Z and recorded transforms are retained; vertical datum is not established by the display.",
            )
            effective = ModelSupport(
                fit_status=support.fit_status,
                doi_state=support.doi_state,
                decision_use=DIAGNOSTIC_ONLY,
                decision_basis=reason,
            )
            record.update(
                **effective.fields(),
                qualification=effective.fields(),
                model_qualification=source_qualification,
                planning_excluded=True,
                exclusion_reason=reason,
                planning_use=reason,
                visible_default=False,
                scene_role="diagnostic_context",
                source_node_id=source_id,
                source_scene_sha256=scene_hash,
                context_group=item.get("group", "Geophysics | diagnostic 3D context"),
                node_id=f"context:{scene_hash}:{source_id}",
                name=f"Diagnostic context | {item.get('name', source_path.stem)} | {body['name']}",
                render_method=body.get("render_method")
                or "Reused source display contour; unchanged vertices and triangles",
            )
            record.setdefault("level", None)
            metadata = record.setdefault("scientific_metadata", {})
            metadata["source_scene_path"] = str(source_path)
            metadata["source_model_qualification"] = source_qualification
            metadata["context_declaration"] = {
                "qualification": copy.deepcopy(item.get("qualification")),
                "scientific_metadata": copy.deepcopy(item.get("scientific_metadata") or {}),
                "elevation_shift_m": item.get("elevation_shift_m"),
                "geometry_basis": "Source coordinates and stored transforms retained; descriptor does not add an elevation transform",
            }
            reference = record.get("authoritative_vtu") or record.get("authoritative_vtu_path")
            if reference:
                source = _scene_local_path(reference, source_path.parent)
                if source is None:
                    raise ValueError("diagnostic native volume requires a local asset reference")
                digest = dependencies[str(source)]
                expected = (
                    reference.get("sha256")
                    if isinstance(reference, dict)
                    else record.get("authoritative_vtu_sha256")
                )
                destination = output / f"Context_Model_{digest[:16]}{source.suffix}"
                copy_asset(source, destination, expected)
                record["authoritative_vtu"] = {
                    **(reference if isinstance(reference, dict) else {}),
                    "path": destination.name,
                    "sha256": digest,
                }
                record.pop("authoritative_vtu_path", None)
                record["authoritative_vtu_sha256"] = digest
            deliver_contract(record, source_path.parent)
            deliver_contract(metadata, source_path.parent)
            result.append(record)
        if any(sha256_file(Path(path)) != digest for path, digest in dependencies.items()):
            raise ValueError("diagnostic scene or asset changed during delivery")
        evidence.append(
            {
                "name": item.get("name", source_path.stem),
                "source_path": str(source_path),
                "source_sha256": scene_hash,
                "selected_nodes": [body["node_id"] for body in selected],
                "source_dependencies_sha256": dependencies,
                "decision_use": "diagnostic_only",
                "planning_excluded": True,
                "geometry": "Unchanged source display geometry; native source volume separately retained",
            }
        )
    if result:
        canonical = dict(scene.payload, bodies=_json_safe(result))
        result = ScientificScene.from_portable(canonical).payload["bodies"]
        _canonical_gis(output, result, epsg, group_name="Geophysics | diagnostic 3D context")
    return result, _json_safe(evidence)
