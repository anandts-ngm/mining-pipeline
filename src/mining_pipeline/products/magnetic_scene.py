"""Shared offline rendering of existing, qualified scientific body results."""

from __future__ import annotations

import base64
import io
import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.bodies import (
    MIN_STRIKE_ELONGATION,
    QUANTITY_UNITS,
    body_colour,
    body_label,
    level_tag,
    terrain_grid,
)
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.spatial.model_surfaces import read_surface


def write_scene_html(
    output_dir: Path,
    prefix: str,
    *,
    project_name: str,
    run_id: str,
    epsg: int,
    bodies: Sequence[dict],
    surface_rgb: np.ndarray | None,
    surface_extent: tuple[float, float, float, float] | None,
    surface_elevation_m: float,
    boundary,
    status: str,
    context_drapes: Sequence[tuple[str, np.ndarray, tuple[float, float, float, float]]] = (),
    surface_name: str = "Residual magnetic field",
    overlays: Sequence[dict] = (),
    drillholes: Sequence[dict] = (),
    geology: Sequence[dict] = (),
    blocks: Sequence[dict] = (),
    terrain_of=None,
    terrain_name: str = "the registered DEM",
    terrain_cells: int = 192,
    filename: str | None = None,
    method: str = "magnetics",
    scene_notes: Sequence[str] = (),
    initial_focus=None,
) -> Path:
    """An offline WebGL view: bodies at true coordinates beneath the residual-field image.

    ``context_drapes`` are further named images over the same ground - satellite composite, DEM
    hillshade, ASTER alteration ratios - that the page can swap in for the residual field, so the
    bodies can be read against imagery as well as against the magnetics.
    """

    from mining_pipeline.core.datasets.scientific_scene import (
        ScientificScene,
        encode_display_surface,
        scene_body_context,
    )

    body_records = []
    all_points = []
    for index, body in enumerate(bodies):
        points, faces = read_surface(body["path"])
        elevation_shift = float(body.get("elevation_shift_m", 0))
        if not np.isfinite(elevation_shift):
            raise ValueError("body elevation shift must be finite")
        points = points.copy()
        points[:, 2] += elevation_shift
        all_points.append(points)
        level_kind = str(body.get("level_kind") or "percentile")
        colour = body_colour(
            body.get("quantity"),
            body.get("percentile"),
            index,
            level_kind=level_kind,
            rank=int(body.get("rank") or 0),
        )
        body_records.append(
            {
                "node_id": str(
                    body.get("node_id")
                    or f"body:{body.get('scope') or ''}:{Path(body['path']).stem}"
                ),
                "name": body.get("label") or body_label(body, body.get("field_nt")),
                "level_kind": level_kind,
                "level_tag": body.get("level_tag") or level_tag(body),
                "visible_default": level_kind != "absolute",
                "colour": list(colour),
                **encode_display_surface(points, faces),
                **scene_body_context(body, epsg=epsg),
                "scope": str(body.get("scope") or ""),
                "elevation_shift_m": elevation_shift,
                "stem": Path(body["path"]).stem,
                "quantity": body.get("quantity"),
                "unit": body["unit"]
                if "unit" in body
                else (body.get("scientific_metadata") or {}).get(
                    "unit", QUANTITY_UNITS.get(str(body.get("quantity") or "").casefold())
                ),
                "percentile": body.get("percentile"),
                "level": body.get("level"),
                "depth_to_top_m": body.get("depth_to_top_m"),
                "volume_m3": body.get("volume_m3"),
                # The block's share is an average over its whole inverted volume, padding
                # included; a p97 core sits where the data are and scores far higher. The
                # reader picking a body off this list needs that body's number, not the block's.
                "doi_constrained_fraction": body.get("doi_constrained_fraction"),
                "render_method": body.get("render_method"),
                "boundary_closure": body.get("boundary_closure"),
                "display_cell_m": body.get("display_cell_m"),
                "parts": [
                    {
                        key: value + elevation_shift
                        if key
                        in {
                            "elevation_top_m",
                            "elevation_base_m",
                            "centroid_elevation_m",
                            "top_elevation_m",
                            "ground_elevation_m",
                        }
                        and value is not None
                        else value
                        for key, value in part.items()
                    }
                    for part in body.get("parts") or []
                ],
            }
        )
    if surface_extent is not None:
        xmin, ymin, xmax, ymax = surface_extent
        all_points.append(
            np.array(
                [
                    [xmin, ymin, surface_elevation_m],
                    [xmax, ymax, surface_elevation_m],
                ]
            )
        )
    if not all_points:
        raise MagneticCampaignError("the 3-D scene has neither bodies nor a surface image")
    stacked = np.vstack(all_points)
    origin = stacked.mean(axis=0)
    view_span_m = None
    if initial_focus is not None:
        focus = np.asarray(initial_focus, dtype=float)
        if focus.ndim != 2 or focus.shape[1] != 3 or not len(focus) or not np.isfinite(focus).all():
            raise ValueError("initial scene focus must contain finite XYZ points")
        origin = (focus.min(axis=0) + focus.max(axis=0)) / 2
        view_span_m = max(800.0, float(np.ptp(focus[:, :2], axis=0).max()) * 1.4)
    bounds = {
        "emin": float(stacked[:, 0].min()),
        "emax": float(stacked[:, 0].max()),
        "nmin": float(stacked[:, 1].min()),
        "nmax": float(stacked[:, 1].max()),
        "zmin": float(stacked[:, 2].min()),
        "zmax": float(max(stacked[:, 2].max(), surface_elevation_m)),
    }
    surfaces = []
    if surface_rgb is not None and surface_extent is not None:
        surfaces.append(
            {
                "name": str(surface_name),
                "extent": [float(value) for value in surface_extent],
                "image": _png_data_uri(surface_rgb),
            }
        )
    for name, rgb, extent in context_drapes:
        if rgb is None:
            continue
        surfaces.append(
            {
                "name": str(name),
                "extent": [float(value) for value in extent],
                "image": _png_data_uri(rgb),
            }
        )
    boundary_lines = []
    if boundary is not None:
        for geometry in boundary.geometry:
            for ring in _rings(geometry):
                boundary_lines.append([[float(x), float(y)] for x, y in ring])
    scene = {
        "project": project_name,
        "method": method,
        "scene_notes": list(scene_notes),
        "run_id": run_id,
        "status": status,
        "epsg": epsg,
        "origin": [float(value) for value in origin],
        "view_span_m": view_span_m,
        "bounds": bounds,
        "surface_elevation_m": float(surface_elevation_m),
        "min_strike_elongation": MIN_STRIKE_ELONGATION,
        "core_depth_m": next(
            (
                float(body["core_depth_m"])
                for body in bodies
                if body.get("core_depth_m") is not None
            ),
            None,
        ),
        "surfaces": surfaces,
        # The ground the page draws everything on. Sampled over the union of the draped images
        # so every drape, outline and grid line sits on the same surface.
        "terrain": _scene_terrain(terrain_of, surfaces, bounds, terrain_name, cells=terrain_cells),
        "boundary": boundary_lines,
        "overlays": list(overlays),
        # Historical holes: collar, toe and caption, drawn as vertical lines with a
        # detail text carrying depth, register facts and the position basis.
        "drillholes": list(drillholes),
        # What each inverted block is, so the reader knows which survey a surface came from.
        "blocks": [
            {
                "scope": str(block.get("scope") or ""),
                "id": str(block.get("id") or ""),
                "title": str(block.get("title") or ""),
                "facts": str(block.get("facts") or ""),
                "note": str(block.get("note") or ""),
            }
            for block in blocks
        ],
        "bodies": body_records,
        # Geological model unit surfaces (GemPy), drawn translucent so the bodies stay legible.
        "geology": [
            {
                "node_id": str(unit.get("node_id") or f"geology:{unit['name']}"),
                "name": str(unit["name"]),
                "colour": [float(v) for v in unit["colour"]],
                "visible_default": bool(unit.get("visible_default", False)),
                **encode_display_surface(unit["vertices"], unit["faces"]),
                **scene_body_context(unit, epsg=epsg),
            }
            for unit in geology
        ],
    }
    scene = ScientificScene.from_portable(scene).payload
    path = Path(output_dir) / (filename or f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html")
    # Strict JSON: a bare NaN (an unclosed body's volume) makes the browser's parse throw and
    # leaves the page blank.
    from mining_pipeline.products.scene_assets import write_scene_document

    return write_scene_document(path, scene)


def _scene_terrain(terrain_of, surfaces, bounds, name: str, cells: int = 192) -> dict | None:
    """The terrain grid for a scene: over every drape, or over the bodies when there is none."""

    if terrain_of is None:
        return None
    boxes = [tuple(float(value) for value in item["extent"]) for item in surfaces]
    if not boxes:
        boxes = [(bounds["emin"], bounds["nmin"], bounds["emax"], bounds["nmax"])]
    extent = (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )
    return terrain_grid(terrain_of, extent, cells=cells, name=name)


def _rings(geometry):
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == "Polygon":
        return [list(geometry.exterior.coords), *(list(ring.coords) for ring in geometry.interiors)]
    if geometry.geom_type == "MultiPolygon":
        return [ring for part in geometry.geoms for ring in _rings(part)]
    if geometry.geom_type in {"LineString", "LinearRing"}:
        return [list(geometry.coords)]
    if geometry.geom_type in {"MultiLineString", "GeometryCollection"}:
        return [ring for part in geometry.geoms for ring in _rings(part)]
    return []


def _png_data_uri(rgb: np.ndarray) -> str:
    from PIL import Image

    mode = "RGBA" if np.shape(rgb)[-1] == 4 else "RGB"
    image = Image.fromarray(np.ascontiguousarray(rgb.astype(np.uint8)), mode=mode)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def oblique_projection(yaw_deg: float = 35.0, tilt_deg: float = 32.0):
    """Return ``project(e, n, z) -> (x, y, depth)`` for an orthographic oblique view."""

    yaw = math.radians(yaw_deg)
    tilt = math.radians(tilt_deg)

    def project(e, n, z):
        e = np.asarray(e, dtype=float)
        n = np.asarray(n, dtype=float)
        z = np.asarray(z, dtype=float)
        x = e * math.cos(yaw) - n * math.sin(yaw)
        y = e * math.sin(yaw) + n * math.cos(yaw)
        screen_y = z * math.cos(tilt) + y * math.sin(tilt)
        depth = y * math.cos(tilt) - z * math.sin(tilt)
        return x, screen_y, depth

    return project
