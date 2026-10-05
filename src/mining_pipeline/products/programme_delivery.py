"""Publish the same programme and model surfaces into existing GIS and WebGL views."""

from __future__ import annotations

import copy
import hashlib
import json

import geopandas as gpd
import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.magnetics import bodies
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.spatial.model_surfaces import (
    encode_surface,
    surface_geometry,
)
from mining_pipeline.products import qgis_project
from mining_pipeline.products.qgis_merge import add_group
from mining_pipeline.products.scene_update import SceneDocument, rebase_scene_links
from mining_pipeline.products.scientific_scene import decode_display_surface, encode_display_surface


def read_scene(path):
    text = path.read_text(encoding="utf8")
    document = SceneDocument(text)
    return json.loads(text[document.start : document.end])


def _incoming_scene(path, scene_parent):
    scene = rebase_scene_links(read_scene(path), path.parent, scene_parent)
    fingerprint = sha256_file(path)
    for index, record in enumerate(scene.get("bodies", [])):
        source_id = record.get("source_node_id", record.get("node_id", f"bodies:{index}"))
        record["source_node_id"] = source_id
        record["source_scene_sha256"] = fingerprint
        record["node_id"] = f"scene:{fingerprint}:{source_id}"
    return scene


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


def update_delivery(base, output, products, options):
    metadata = json.loads((products / "Drill_Programme.json").read_text(encoding="utf8"))
    holes = pd.read_csv(products / "Drill_Collars.csv")
    trenches = gpd.read_file(products / "Exploration_Programme.gpkg", layer="planned_trench")
    scene_parent = (output / options["combined_scene"]).parent
    combined = rebase_scene_links(
        read_scene(base / options["combined_scene"]),
        (base / options["combined_scene"]).parent,
        scene_parent,
    )
    supported = _incoming_scene(products / "Drill_Programme_3D.html", scene_parent)
    magnetic = _incoming_scene(base / options["magnetic_scene"], scene_parent)
    combined["bodies"] = canonical_bodies(magnetic, supported, metadata)
    for relative in options.get("additional_model_scenes", []):
        extra = _incoming_scene(base / relative, scene_parent)
        if extra["epsg"] != combined["epsg"]:
            raise ValueError("additional model scene uses a different coordinate reference")
        for record in extra["bodies"]:
            if record.get("quantity") != "chargeability" or record.get("scope") == "ip":
                continue
            record = copy.deepcopy(record)
            _retain_qualification(record)
            record["name"] = "Full model | " + record["name"].removeprefix("Full model | ")
            record["scene_role"] = "full_model"
            record["render_method"] = (
                "Reused original model contour; unchanged vertices and triangles"
            )
            record["planning_use"] = record["exclusion_reason"] or (
                "Full model context; supported subset is a separate contour"
            )
            record["visible_default"] = (
                record.get("percentile") == 90 and not record["planning_excluded"]
            )
            combined["bodies"].append(record)
    geometry = np.vstack([decode_display_surface(b)[0] for b in combined["bodies"]])
    for axis, low, high in ((0, "emin", "emax"), (1, "nmin", "nmax"), (2, "zmin", "zmax")):
        combined["bounds"][low] = min(combined["bounds"][low], float(geometry[:, axis].min()))
        combined["bounds"][high] = max(combined["bounds"][high], float(geometry[:, axis].max()))
    committed_ids = set(metadata.get("committed_hole_ids", []))
    combined["drillholes"] = merge_drillholes(
        combined.get("drillholes", []), supported["drillholes"], committed_ids
    )
    by_hole = holes.set_index("drill_hole_id").to_dict("index")
    for hole in combined["drillholes"]:
        if hole.get("kind") == "proposed" and hole["id"] not in committed_ids:
            data = by_hole[hole["id"]]
            for key in (
                "expected_test",
                "surface_anomaly_elements",
                "historical_elements",
                "nearby_historical_holes",
                "grade_prediction",
                "inclination_basis",
                "vertical_drop_m",
            ):
                hole[key] = data.get(key)
    rings = []
    for row in trenches.to_dict("records"):
        geometry = row.pop("geometry")
        rings.append(
            {
                "cls": "trench",
                "pts": [[float(p[0]), float(p[1])] for p in geometry.coords],
                "label": row["trench_id"],
                "title": f"{row['trench_id']} | {row['length_m']:.0f} m | {row['elements']}",
                "attributes": bodies._json_safe(row),
            }
        )
    combined["overlays"] = [
        o for o in combined.get("overlays", []) if o.get("source_family") != "trenching"
    ] + [
        {
            "name": "Proposed exploration trenches",
            "title": "Ranked exploration trench lines",
            "source_family": "trenching",
            "visible_default": True,
            "classes": [
                {
                    "key": "trench",
                    "label": "Trench line",
                    "colour": [0.92, 0.46, 0.10],
                    "count": len(rings),
                }
            ],
            "rings": rings,
        }
    ]
    if metadata["input_spec"].get("planning_magnetic_blocks") is not None:
        scope = gpd.read_file(products / "Drill_Programme.gpkg", layer="drill_search_boundary")
        combined["overlays"] = [
            o
            for o in combined["overlays"]
            if o.get("source_family") != "planning_scope"
            and "search boundary" not in o.get("name", "").lower()
        ] + [
            {
                "name": "Planning boundary | "
                + ", ".join(metadata["input_spec"]["planning_magnetic_blocks"]),
                "source_family": "planning_scope",
                "visible_default": False,
                "classes": [
                    {
                        "key": "scope",
                        "label": "Measured planning footprint",
                        "colour": [0.4, 0.5, 0.6],
                        "count": len(scope),
                    }
                ],
                "rings": [
                    {"cls": "scope", "pts": ring}
                    for geom in scope.geometry
                    for ring in bodies._rings(geom)
                ],
            }
        ]
        eastings = [
            *holes.easting,
            *holes.end_easting,
            *trenches.start_easting,
            *trenches.end_easting,
        ]
        northings = [
            *holes.northing,
            *holes.end_northing,
            *trenches.start_northing,
            *trenches.end_northing,
        ]
        emin, emax, nmin, nmax = min(eastings), max(eastings), min(northings), max(northings)
        combined["origin"][:2] = [float((emin + emax) / 2), float((nmin + nmax) / 2)]
        if "frame" in combined:
            combined["frame"]["world_origin_m"] = list(combined["origin"])
        combined["view_span_m"] = float(max(emax - emin, nmax - nmin) + 400)
    combined["project"] = metadata["project"]
    combined["method"] = "integrated"
    committed_note = (
        f"Committed drilling: {', '.join(sorted(committed_ids))}. " if committed_ids else ""
    )
    combined["scene_notes"] = [
        committed_note
        + f"{metadata['initial_metres']:.0f} m remaining initial drilling; {metadata['reserve_metres']:.0f} m reserves. {len(trenches)} trench lines.",
        "Full magnetic contours and supported planning contours use one shared geometry and DEM reference across these views.",
        "Historical drill paths are vertical display assumptions; downhole surveys are unavailable. Click a feature for its recorded or proposed details.",
        "Full model contours retain their original smoothing; supported contours have no smoothing or decimation. Neither predicts ore boundaries.",
        "Support diagnostics are off by default: filtering cells can produce open contour sheets. Full model contours provide the body view; original supported cells determine planning scores and intersections.",
    ]
    changed = set()

    def write(relative, content):
        atomic_bytes(output / relative, content)
        changed.add(str(relative).replace("\\", "/"))

    relative_product = products.relative_to(output).as_posix()
    views = [
        options["combined_scene"],
        relative_product + "/Drill_Programme_3D.html",
        options["magnetic_scene"],
        *options.get("additional_model_scenes", []),
    ]
    for relative in views:
        view_scene = rebase_scene_links(
            combined, (output / options["combined_scene"]).parent, (output / relative).parent
        )
        page = bodies.render_scene_html(view_scene)
        import os

        link = os.path.relpath(
            products / "Drill_Programme.html", (output / relative).parent
        ).replace("\\", "/")
        page = page.replace('href="Drill_Programme.html"', f'href="{link}"')
        write(relative, page.encode("utf8"))
    comparison_path = products / "Drill_Design_Comparison.csv"
    comparison_links = ""
    if comparison_path.is_file():
        from mining_pipeline.products.drill_comparison import render_comparison_scene

        write(
            relative_product + "/Drill_Design_Comparison_3D.html",
            render_comparison_scene(
                rebase_scene_links(combined, (output / options["combined_scene"]).parent, products),
                pd.read_csv(comparison_path),
                metadata,
            ).encode("utf8"),
        )
        comparison_links = (
            f'<p><a href="{relative_product}/Drill_Design_Comparison.pdf">Alternative drill designs: comparison report</a></p>'
            f'<p><a href="{relative_product}/Drill_Design_Comparison_3D.html">Compare drill designs in 3D</a></p>'
        )
    gis_bodies = rebase_scene_links({"bodies": combined["bodies"]}, scene_parent, products)[
        "bodies"
    ]
    _canonical_gis(products, gis_bodies, metadata["epsg"])
    add_group(
        products / "Drill_Programme.qgz",
        products / "Model_Surfaces.qgz",
        replace_groups=("Detailed 3D model surfaces | common DEM reference",),
    )
    add_group(
        output / options["combined_project"],
        products / "Drill_Programme.qgz",
        replace_groups=tuple(options.get("replace_project_groups", [])),
        replace_source_prefixes=(
            options["previous_programme"].rsplit("/", 1)[0],
            options["product_directory"],
        ),
    )
    changed.add(options["combined_project"])
    initial_count = int(holes.stage.eq("INITIAL").sum())
    reserve_count = int(holes.stage.eq("RESERVE").sum())
    start = f'''<!doctype html><html lang="en"><meta charset="utf-8"><title>{metadata["project"]}</title><style>body{{font:18px/1.6 system-ui;max-width:900px;margin:60px auto;color:#213142}}a{{color:#0064aa}}</style><h1>{metadata["project"]}</h1><p>{len(trenches)} trench lines; {initial_count} initial proposals and {reserve_count} reserves. {committed_note}</p><p><a href="{options["combined_scene"]}">Open interactive 3D view</a></p><p><a href="{options["combined_project"]}">Open complete QGIS project</a></p><p><a href="{relative_product}/Drill_Programme.html">Current programme, schedules and sections</a></p><p><a href="{relative_product}/Drill_Programme.pdf">Current PDF report</a></p>{comparison_links}<p>Folders 01-10 retain the processed evidence and earlier designs. The current trench and drill calculations are in {relative_product}.</p></html>'''
    write("Start_Here.html", start.encode("utf8"))
    verification = {
        "shared_bodies": len(combined["bodies"]),
        "historical_traces_preserved": sum(
            h.get("kind") != "proposed" for h in combined["drillholes"]
        ),
        "proposed_holes": len(holes),
        "trench_lines": len(trenches),
        "views": views,
        "body_geometry_sha256": [
            hashlib.sha256((b["vertices"] + b["faces"]).encode("ascii")).hexdigest()
            for b in combined["bodies"]
        ],
    }
    for relative in views:
        rendered = read_scene(output / relative)
        hashes = [
            hashlib.sha256((b["vertices"] + b["faces"]).encode("ascii")).hexdigest()
            for b in rendered["bodies"]
        ]
        if hashes != verification["body_geometry_sha256"]:
            raise ValueError("model geometry differs between delivered scenes")
    write("Programme_Verification.json", json.dumps(verification, indent=2).encode("utf8"))
    return changed


def _canonical_gis(products, records, epsg):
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
                group="Detailed 3D model surfaces | common DEM reference",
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
