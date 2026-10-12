"""Preserve programme geometry and model qualifications across scientific views."""

from __future__ import annotations

import copy
import json

import geopandas as gpd

from mining_pipeline.core.datasets.scientific_scene import (
    decode_display_surface,
    encode_display_surface,
)
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.spatial.model_surfaces import (
    encode_surface,
    surface_geometry,
)
from mining_pipeline.products import qgis_project


def read_scene(path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    return read_scene_payload(path)


def _retain_qualification(record, reason=None):
    fields = record.get("qualification") or record
    if record.get("qualification") and any(
        key in record and record[key] != fields.get(key)
        for key in ("fit_status", "doi_state", "decision_use", "decision_basis")
    ):
        raise ValueError("nested and flat model qualification disagree")
    support = ModelSupport.from_fields(fields)
    record.update(support.fields())
    record["qualification"] = support.fields()
    excluded = bool(record.get("planning_excluded")) or reason is not None or not support.eligible
    record["planning_excluded"] = excluded
    record["exclusion_reason"] = (
        reason or record.get("exclusion_reason") or support.decision_basis if excluded else None
    )
    return record


def canonical_bodies(magnetic_scene, supported_scene, metadata):
    result = []
    specs = metadata["input_spec"]["volumes"]
    excluded = {r["model"]: r["reason"] for r in metadata["excluded_models"]}
    for record in magnetic_scene["bodies"]:
        if not record.get("scope", "").startswith("block_"):
            continue
        record = copy.deepcopy(record)
        candidates = [
            s
            for s in specs
            if s.get("scope", "").replace("-", "_") == record["scope"].removeprefix("block_")
        ]
        if not candidates:
            raise ValueError(f"no vertical-reference specification for {record['scope']}")
        shifts = {float(s.get("elevation_shift_m", 0)) for s in candidates}
        if len(shifts) != 1:
            raise ValueError("conflicting magnetic display shifts")
        shift = shifts.pop()
        authority = record.get("authoritative_vtu")
        pending = float(record.get("elevation_shift_m", 0))
        processed = isinstance(authority, dict) and authority.get("coordinate_state") == "processed"
        if processed:
            applied = float(
                record.get(
                    "source_elevation_shift_m",
                    float((record.get("scientific_metadata") or {}).get("elevation_shift_m", 0))
                    + pending,
                )
            )
            # The asset's stored transform stays fixed when the requested scene transform changes.
            asset_shift = applied - pending
            delta = shift - applied
            record["elevation_shift_m"] = shift - asset_shift
        else:
            delta = shift - float(record.get("source_elevation_shift_m", pending))
            record["elevation_shift_m"] = shift
        vertices, faces = decode_display_surface(record)
        vertices = vertices.copy()
        vertices[:, 2] += delta
        encoder = (
            encode_display_surface if record.get("encoding") == "local_float32" else encode_surface
        )
        record.update(encoder(vertices, faces))
        record["source_elevation_shift_m"] = shift
        for part in record.get("parts", []):
            for key in (
                "centroid_elevation_m",
                "top_elevation_m",
                "base_elevation_m",
                "elevation_top_m",
                "elevation_base_m",
                "ground_elevation_m",
            ):
                if isinstance(part.get(key), (int, float)):
                    part[key] += delta
        source_model = record["scope"] + (
            "_MVI" if record["quantity"] == "mvi_amplitude" else "_Scalar"
        )
        _retain_qualification(record, excluded.get(source_model))
        record["planning_use"] = record["exclusion_reason"] or (
            "Full model context; supported subset is a separate contour"
        )
        record["render_method"] = record.get("render_method") or (
            "Reused magnetic contour; existing one-cell smoothing; unchanged triangles"
        )
        record["visible_default"] = (
            record["quantity"] == "mvi_amplitude"
            and record.get("percentile") == 90
            and not record["planning_excluded"]
        )
        record["scene_role"] = "full_model"
        record["name"] = "Full model | " + record["name"].removeprefix("Full model | ")
        result.append(record)
    for record in supported_scene["bodies"]:
        record = copy.deepcopy(record)
        _retain_qualification(record)
        record["scene_role"] = "planning_support"
        record["name"] = "Support diagnostic | " + record["name"].removeprefix(
            "Support diagnostic | "
        )
        record.setdefault("render_method", "Native mesh contour; no smoothing or decimation")
        record["planning_use"] = record["exclusion_reason"] or (
            "Support-filtered model used for candidate selection; intersections use original model cells"
        )
        # Masked cells can yield disconnected open isosurfaces. They are useful support
        # diagnostics, but displaying them as the default body creates floating sheets.
        record["visible_default"] = False
        result.append(record)
    return result


def merge_drillholes(previous, proposed, committed_ids):
    committed_ids = set(committed_ids)
    if committed_ids - {h.get("id") for h in previous}:
        raise ValueError("committed drillhole is absent from the existing scene")
    retained = [h for h in previous if h.get("kind") != "proposed" or h.get("id") in committed_ids]
    ids = [h["id"] for h in (*retained, *proposed)]
    if len(ids) != len(set(ids)):
        raise ValueError("new proposal reuses an existing drillhole ID")
    return copy.deepcopy([*retained, *proposed])


def _canonical_gis(
    products, records, epsg, *, group_name="Detailed 3D model surfaces | common DEM reference"
):
    rows = []
    for record in records:
        vertices, faces = decode_display_surface(record)
        qualified = _retain_qualification(copy.deepcopy(record))
        rows.append(
            {
                "name": record["name"],
                "node_id": record.get("node_id"),
                "source_node_id": record.get("source_node_id"),
                "source_scene_sha256": record.get("source_scene_sha256"),
                "quantity": record["quantity"],
                "threshold": record["level"],
                "render_method": record["render_method"],
                "planning_use": record["planning_use"],
                "planning_excluded": qualified["planning_excluded"],
                "exclusion_reason": qualified["exclusion_reason"],
                "unit": record.get("unit"),
                **qualified["qualification"],
                "qualification_json": json.dumps(qualified["qualification"], sort_keys=True),
                "scientific_metadata_json": json.dumps(
                    record.get("scientific_metadata"), sort_keys=True
                ),
                "native_support_json": json.dumps(record.get("native_support"), sort_keys=True),
                "authoritative_vtu_json": json.dumps(
                    record.get("authoritative_vtu"), sort_keys=True
                ),
                "geometry": surface_geometry(vertices, faces),
            }
        )
    package = products / "Model_Surfaces.gpkg"
    gpd.GeoDataFrame(rows, crs=epsg).to_file(package, layer="model_surface", driver="GPKG")  # ty: ignore[no-matching-overload]
    layers = []
    for record in records:
        color = ",".join(str(round(float(v) * 255)) for v in record["colour"]) + ",255"
        layers.append(
            qgis_project.QgzLayer(
                name=record["name"],
                source=package.name + "|layername=model_surface",
                geometry="MultiPolygon",
                group=record.get("context_group", group_name),
                visible=False,
                subset_string='"name" = \'' + record["name"].replace("'", "''") + "'",
                symbol=("fill", {"color": color, "outline_style": "no"}),
                polygon_3d_style=qgis_project.Polygon3DStyle(diffuse_color=color, opacity=0.6),
            )
        )
    qgis_project.write_layered_qgz(
        products / "Model_Surfaces.qgz",
        epsg=epsg,
        title="Shared detailed inversion surfaces",
        layers=layers,
    )
