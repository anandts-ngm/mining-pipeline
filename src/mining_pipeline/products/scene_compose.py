"""One offline WebGL scene composed from sealed results: model shells, draped images, hung
sections, sample points and drill holes at true coordinates over one terrain."""

from __future__ import annotations

import base64
import io
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.values import optional_finite
from mining_pipeline.core.magnetics.bodies import (
    BODY_LEVELS,
    MIN_STRIKE_ELONGATION,
    QUANTITY_UNITS,
    body_label,
    level_tag,
)
from mining_pipeline.core.magnetics.contour_levels import UNSMOOTHED_MODEL
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.isosurfaces import TAUBIN_ITERATIONS, TAUBIN_PASS_BAND
from mining_pipeline.core.spatial.model_surfaces import read_surface
from mining_pipeline.core.terrain.scene_grid import terrain_grid
from mining_pipeline.products.image_kinds import ImageKind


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
    terrain_cells: int | None = None,
    filename: str | None = None,
    method: str = "magnetics",
    scene_notes: Sequence[str] = (),
    initial_focus=None,
    drapes: Sequence[dict] = (),
    textured: Sequence[dict] = (),
    title: str | None = None,
    focus_areas: Sequence[dict] = (),
    translations: dict[str, dict[str, str]] | None = None,
    vertical_datum: str | None = None,
    ground_opacity_over_solids: float | None = None,
    absent_shells: Sequence[dict] = (),
    ground: dict | None = None,
) -> Path:
    """An offline WebGL view: bodies at true coordinates beneath the residual-field image.

    ``context_drapes`` are further named images over the same ground - satellite composite, DEM
    hillshade, ASTER alteration ratios - that the page can swap in for the residual field, so the
    bodies can be read against imagery as well as against the magnetics. ``drapes`` are draped
    images already encoded (``name``, ``extent``, ``image``, ``legend``). ``textured`` are meshes
    coloured by their own image (:func:`textured_mesh`): a section hung below its line, sample
    points indexing a colour strip. ``focus_areas`` are the named places the page can go to
    (``name``, ``bounds`` as west, south, east, north, ``elevation_m``); ``translations`` maps a
    language code to the page's own words in it, for the project's names the page cannot know.
    ``ground_opacity_over_solids`` is the ground's opacity over the shells, sections, surfaces
    and holes beneath it when the page opens, which the page's image opacity control scales (the
    page's own default where none is given). ``absent_shells`` name the declared levels an inversion has no
    shell at, which the page lists under the inversion in place of a shell. ``ground`` is the
    ground grid already made (:func:`scene_terrain`), for a caller that hung something from it.
    """

    from mining_pipeline.core.datasets.scientific_scene import (
        ScientificScene,
        encode_display_surface,
        scene_body_context,
    )

    body_records = []
    all_points = []
    for index, body in enumerate(bodies):
        record, points = _body_record(body, index, epsg=epsg)
        body_records.append(record)
        all_points.append(points)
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
    for record in textured:
        low, high = record["extent_m"][:3], record["extent_m"][3:]
        all_points.append(np.array([low, high], dtype=float))
    for record in drapes:
        xmin, ymin, xmax, ymax = record["extent"]
        all_points.append(
            np.array([[xmin, ymin, surface_elevation_m], [xmax, ymax, surface_elevation_m]])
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
                "image": png_data_uri(surface_rgb),
            }
        )
    for name, rgb, extent in context_drapes:
        if rgb is None:
            continue
        surfaces.append(
            {
                "name": str(name),
                "extent": [float(value) for value in extent],
                "image": png_data_uri(rgb),
            }
        )
    surfaces.extend(dict(record) for record in drapes)
    boundary_lines = []
    if boundary is not None:
        for geometry in boundary.geometry:
            for ring in outline_rings(geometry):
                boundary_lines.append([[float(x), float(y)] for x, y in ring])
    scene = {
        "project": project_name,
        "title": title,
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
        "focus_areas": [
            {
                "name": str(area["name"]),
                "bounds": [float(value) for value in area["bounds"]],
                "elevation_m": float(area["elevation_m"]),
            }
            for area in focus_areas
        ],
        "translations": {
            str(language): {str(key): str(value) for key, value in words.items()}
            for language, words in (translations or {}).items()
        },
        # The ground the page draws everything on. Sampled over the union of the draped images
        # so every drape, outline and grid line sits on the same surface.
        "terrain": ground
        if ground is not None
        else scene_terrain(terrain_of, surfaces, bounds, terrain_name, cells=terrain_cells),
        # What the heights are measured from: the terrain's declared datum, or none recorded.
        "vertical_datum": vertical_datum,
        **(
            {"ground_opacity_over_solids": float(ground_opacity_over_solids)}
            if ground_opacity_over_solids is not None
            else {}
        ),
        "absent_shells": [dict(item) for item in absent_shells],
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
        "textured": [dict(record) for record in textured],
        # Geological model unit surfaces (GemPy), drawn solid as every layer is but by the reader's
        # choice (the owner's decision of 3 December 2026).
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
    path = Path(output_dir) / (filename or f"{prefix}_3D_View.html")
    # Strict JSON: a bare NaN (an unclosed body's volume) makes the browser's parse throw and
    # leaves the page blank.
    from mining_pipeline.products.scene_assets import write_scene_document

    return write_scene_document(path, scene)


def _body_record(body: dict, index: int, *, epsg: int) -> tuple[dict, np.ndarray]:
    """The page's record of one shell (the ``index``-th of the view's bodies): its surface
    shifted by its ``elevation_shift_m``, its colour and pattern, its solid inside the depth of
    investigation and what its details say of it; with its shifted points, which the view's
    bounds take in."""

    from mining_pipeline.core.datasets.scientific_scene import (
        encode_display_surface,
        scene_body_context,
    )

    # A shell the view contoured itself (a certainty shell, a coincidence volume) carries its
    # surface; every other is the file its run wrote.
    points, faces = body["surface"] if "surface" in body else read_surface(body["path"])
    stem = str(body.get("stem") or Path(body["path"]).stem)
    elevation_shift = float(body.get("elevation_shift_m", 0))
    if not np.isfinite(elevation_shift):
        raise ValueError("body elevation shift must be finite")
    points = points.copy()
    points[:, 2] += elevation_shift
    level_kind = str(body.get("level_kind") or "percentile")
    colour = body.get("display_colour") or shell_colour(
        body.get("quantity"),
        body.get("percentile"),
        index,
        level_kind=level_kind,
        rank=int(body.get("rank") or 0),
    )
    pattern = SHELL_PATTERNS.get(str(body.get("quantity") or "").casefold())
    record = {
        "node_id": str(body.get("node_id") or f"body:{body.get('scope') or ''}:{stem}"),
        "name": body.get("label") or body_label(body, body.get("field_nt")),
        "level_kind": level_kind,
        "level_tag": body.get("level_tag") or level_tag(body),
        "visible_default": bool(body.get("visible_default", level_kind != "absolute")),
        "colour": list(colour),
        **({"pattern": pattern} if pattern else {}),
        **encode_display_surface(points, faces),
        **_doi_solid(body, elevation_shift),
        **{
            key: body[key]
            for key in (
                "shown_despite_exclusion",
                "leading",
                "category",
                "scope_area",
                "scope_lines",
                "scope_method",
                "run_id",
                "member_agreement",
                "certainty",
                "certainty_of",
                "coincidence",
                "deposit",
                "description",
                "solid_pieces",
            )
            if key in body
        },
        **scene_body_context(body, epsg=epsg),
        "scope": str(body.get("scope") or ""),
        "elevation_shift_m": elevation_shift,
        "stem": stem,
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
        "doi_basis": body.get("doi_basis") or None,
        "render_method": body.get("render_method"),
        "surface_smoothing": drawn_surface(body),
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
    return record, points


def _doi_solid(body: dict, elevation_shift: float) -> dict:
    """A shell's solid inside its model's depth of investigation (``doi_solid``, points and
    triangles), encoded as the shell is and shifted with it, with the share of the shell it holds
    and the DOI it was judged against; nothing for a shell no one judged. An empty solid (nothing
    above the level resolved) is kept, so the page draws nothing rather than the whole shell and
    lists the shell as lying wholly beyond the depth of investigation. A magnetic shell's part
    beyond the depth of investigation (``beyond_doi``) is carried alike, with the index and level
    it lies beyond, for the page to draw only when the reader asks."""

    from mining_pipeline.core.datasets.scientific_scene import encode_display_surface

    def encoded(surface) -> dict:
        points, faces = (np.asarray(item) for item in surface)
        if not len(faces):
            return {
                "vertices": "",
                "faces": "",
                "encoding": "local_float32",
                "render_origin_m": [0.0, 0.0, 0.0],
            }
        points = points.astype(float).copy()
        points[:, 2] += elevation_shift
        return encode_display_surface(points, faces)

    solid = body.get("doi_solid")
    if solid is None:
        return {}
    # The page draws a judged shell as its solid: the data do not constrain the ground beyond
    # the depth of investigation, so no part of a shell there is drawn as a body, and the whole
    # contoured beside the solid (``display_shell``) is not carried. Only a magnetic shell's part
    # beyond it is, drawn apart from the solid and only on demand.
    beyond = body.get("beyond_doi")
    return {
        "doi_solid": encoded(solid),
        "inside_doi_fraction": body.get("inside_doi_fraction"),
        "inside_doi_basis": body.get("inside_doi_basis"),
        **(
            {"beyond_doi": encoded(beyond), "beyond_doi_basis": body.get("beyond_doi_basis")}
            if beyond is not None and len(beyond[1])
            else {}
        ),
    }


def surface_smoothing(model_sigma_cells: float, *, smoothed_surface: bool, refine: int = 1) -> dict:
    """How a drawn surface was made, for the page to state beside it: ``refine``, how many times
    finer than its model's cells it was contoured (1 on the cells themselves, else on samples
    interpolated linearly between the cell centres), ``model_sigma_cells``, the Gaussian in cells
    the model was smoothed by before contouring (0 for the model as inverted), and
    ``taubin_iterations`` and ``taubin_pass_band``, the Taubin filter the surface then took
    (``isosurfaces.TAUBIN_ITERATIONS``; none for a surface left as contoured)."""

    return {
        "refine": int(refine),
        "model_sigma_cells": float(model_sigma_cells),
        "taubin_iterations": TAUBIN_ITERATIONS if smoothed_surface else 0,
        "taubin_pass_band": TAUBIN_PASS_BAND if smoothed_surface else 0.0,
    }


def drawn_surface(body: dict) -> dict:
    """How the surface the page draws for a shell was made (:func:`surface_smoothing`): as a
    surface the view contoured itself records it (``drawn_surface``, a certainty shell or a
    coincidence volume), its solid's where the view redrew it inside the depth of investigation
    (``doi_solid_surface``), else the run's own. A run contours its shell on samples as many times
    finer than the model's cells as the shell records (``contour_refine``; on the cells
    themselves where it records none), a level of its model as inverted with the surface left as
    contoured; any other level, and a shell recorded before its run recorded which model its
    level is of, on the model smoothed by the run's ``smoothing_cells`` (one cell where the run
    recorded none), its surface Taubin-filtered."""

    if body.get("drawn_surface"):
        return dict(body["drawn_surface"])
    if body.get("doi_solid") is not None and body.get("doi_solid_surface"):
        return dict(body["doi_solid_surface"])
    refine = int(optional_finite(body.get("contour_refine")) or 1)
    if body.get("level_model") == UNSMOOTHED_MODEL:
        return surface_smoothing(0.0, smoothed_surface=False, refine=refine)
    sigma = optional_finite(body.get("smoothing_cells"))
    sigma = 1.0 if sigma is None else sigma
    return surface_smoothing(sigma, smoothed_surface=sigma > 0, refine=refine)


#: Where on its palette in the shared colour standard a shell is drawn: the wider halo and the
#: tighter core of a percentile pair, then the absolute cutoffs from low to high. Magnetic shells
#: are drawn in the anomaly colours of the magnetic field maps (the geophysics rainbow's red to
#: magenta end, ``SHELL_PALETTES``), the owner's choice of 18 November 2026, so a body reads as the
#: red high it sits under on the TMI and RTP maps, and their sections and slices are drawn in the
#: same rainbow. Susceptibility steps from vermilion (0.01 SI) to crimson (0.05 SI), 18.7 CIEDE2000
#: apart, so nested shells read hotter inwards as a map's highs do (the owner's choice of 19 November
#: 2026; red and a red 7.5 from it before). Magnetisation amplitude takes the magenta side, so
#: the two stay apart at the same level even where a reader cannot see the amplitude's stripes
#: (``SHELL_PATTERNS``, QGIS). Every chargeability shell is one of the anomalous yellows at the
#: top of its palette, the yellows the IP sections draw their strongest chargeability in (the
#: owner's request of 30 November 2026; orange to yellow by level before): the highest level, and
#: a percentile pair's core, the palette's top (#f0f921), the next 0.94 (#f8e025, 8.2 CIEDE2000
#: below it) and the lowest 0.88 (#fdc727, 9.3 below that). Plasma holds no paler yellow than its
#: top: below it the yellows turn golden. Each lies 39.8 or more from the vermilion. A joint IP
#: model's resistors' brightest cores (0.88 and 0.92 of viridis) lie 11 and 7 from the top, as
#: they lay near the chargeability's bright end before; they are listed and named as resistors.
#: A joint IP model's conductors are drawn
#: on the resistivity palette (viridis), where low resistivity is dark: the more conductive core
#: is the darker violet, its halo the blue above it, both well away from the yellow chargeability
#: shells beside them. Its resistors mirror them at the bright end of the same palette: the more
#: resistive core the brighter yellow-green, its halo the green below it.
SHELL_POSITIONS: dict[str, tuple[tuple[float, float], tuple[float, ...]]] = {
    "susceptibility": ((0.8, 0.9), (0.8, 0.9, 0.92)),
    "mvi_amplitude": ((0.95, 1.0), (0.95, 0.975, 1.0)),
    "chargeability": ((0.94, 1.0), (0.88, 0.94, 1.0)),
    "conductivity": ((0.3, 0.12), (0.24, 0.16, 0.08)),
    "resistivity": ((0.7, 0.88), (0.76, 0.84, 0.92)),
    # The chargeable ground split by the resistivity is chargeable ground, so it is drawn on the
    # chargeability's palette (``SHELL_PALETTES``), away from the chargeability shells' bright
    # end: the conductive kind deep violet, the resistive kind rose.
    "chargeable_conductive": ((0.18, 0.18), (0.18,)),
    "chargeable_resistive": ((0.56, 0.56), (0.56,)),
}
#: The palette a quantity's shells are drawn on where it is not the quantity's own.
SHELL_PALETTES = {
    "susceptibility": "reduced_to_pole",
    "mvi_amplitude": "reduced_to_pole",
    "chargeable_conductive": "chargeability",
    "chargeable_resistive": "chargeability",
}
#: A pattern the 3-D view draws over a quantity's shells, so two quantities of one colour family
#: stay apart: magnetisation amplitude's shells are striped, susceptibility's plain.
SHELL_PATTERNS = {"mvi_amplitude": "stripes"}
#: The quantity a body a deposit-hypotheses run ranks is drawn as (``scene_deposits``).
DEPOSIT_QUANTITY = "deposit_body"


def shell_colour(
    quantity=None,
    percentile=None,
    index: int = 0,
    *,
    level_kind: str = "percentile",
    rank: int = 0,
) -> tuple[float, float, float]:
    """A shell's colour on its palette in the shared standard (``color_ramps``): susceptibility
    and magnetisation amplitude the magnetic field maps' anomaly end (``SHELL_PALETTES``), so a
    body is drawn in the colour of the high it makes, chargeability plasma, conductivity and
    resistivity viridis. The core of a percentile
    pair sits beyond its halo, toward the end of the palette its quantity's anomaly lies at;
    absolute cutoffs step along it by ``rank``. A coincidence of a magnetic and a chargeable body
    takes ``color_ramps.COINCIDENCE_COLOUR`` (a deposit-hypotheses body brings its own,
    ``display_colour``). A quantity without a palette position takes the
    categorical palette by ``index``."""

    from mining_pipeline.products import color_ramps

    key = str(quantity or "").casefold()
    fixed = {"coincidence": color_ramps.COINCIDENCE_COLOUR}
    if key in fixed:
        return color_ramps.hex_to_rgb(fixed[key])
    positions = SHELL_POSITIONS.get(key)
    if positions is None:
        return color_ramps.hex_to_rgb(color_ramps.categorical_colours(10)[index % 10])
    if level_kind == "absolute":
        position = positions[1][int(rank) % len(positions[1])]
    else:
        core = percentile is not None and float(percentile) >= max(BODY_LEVELS)
        position = positions[0][1] if core else positions[0][0]
    return color_ramps.sample(color_ramps.palette_of(SHELL_PALETTES.get(key, key)), position)


def scene_terrain(terrain_of, surfaces, bounds, name: str, cells: int | None = None) -> dict | None:
    """The terrain grid for a scene: over every drape, or over the bodies when there is none, at
    ``cells`` nodes along its longer side or, without them, at the terrain's own cell
    (``scene_grid.terrain_grid``)."""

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


def outline_rings(geometry):
    """A geometry's outlines as plan rings of (x, y) points, to be draped on the terrain.

    Outlines digitised in Google Earth (Nudengiin Khar's detailed areas) carry a height on
    every point; the scene drapes outlines on its own terrain, so that height is dropped.
    """

    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == "Polygon":
        return [
            _plan(geometry.exterior.coords),
            *(_plan(ring.coords) for ring in geometry.interiors),
        ]
    if geometry.geom_type == "MultiPolygon":
        return [ring for part in geometry.geoms for ring in outline_rings(part)]
    if geometry.geom_type in {"LineString", "LinearRing"}:
        return [_plan(geometry.coords)]
    if geometry.geom_type in {"MultiLineString", "GeometryCollection"}:
        return [ring for part in geometry.geoms for ring in outline_rings(part)]
    return []


def _plan(coords) -> list[tuple[float, float]]:
    return [(x, y) for x, y, *_ in coords]


def png_data_uri(rgb: np.ndarray) -> str:
    from PIL import Image

    mode = "RGBA" if np.shape(rgb)[-1] == 4 else "RGB"
    image = Image.fromarray(np.ascontiguousarray(rgb.astype(np.uint8)), mode=mode)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def ground_image(
    rgba: np.ndarray,
    extent,
    *,
    classes: bool = False,
    kind: ImageKind = ImageKind.DATA,
    values: np.ndarray | None = None,
    unit: str = "",
) -> dict:
    """A draped image's own fields: the PNG at the image's own pixels, north row first, the
    pixels across and up (``pixels``), the ground cell each stands for (``cell_m``, east and
    north), whether it is data or a picture (``image_kind``), how the page draws it close up
    (``interpolation``, :attr:`ImageKind.texture_filter`: data ``nearest``, each screen pixel the
    colour of the image pixel it falls in, so every cell is drawn as it is and none is blended
    with its neighbours; a picture, the hillshade or a natural colour, ``linear`` between its
    pixels) and whether it is a class image (``classes``), whose levels for far views are made
    by majority so its classes never blend into a colour no class has, where a continuous
    image's are averaged. An image of a quantity also carries the cells' ``values`` in ``unit``
    (``scene_values.value_grid``, one a pixel), which the page reads the cell under the pointer
    from."""

    from mining_pipeline.products.scene_values import value_grid

    height, width = np.shape(rgba)[:2]
    west, south, east, north = (float(value) for value in extent)
    image = {
        "image": png_data_uri(rgba),
        "pixels": [int(width), int(height)],
        "cell_m": [(east - west) / width, (north - south) / height],
        "image_kind": kind.value,
        "interpolation": kind.texture_filter,
        "classes": bool(classes),
    }
    if values is not None:
        if np.shape(values) != (height, width):
            raise ValueError("a ground image's values are one for each of its pixels")
        record = value_grid(values, unit)
        if record is not None:
            image["values"] = record
    return image


def textured_mesh(
    name: str,
    group: str,
    points,
    faces,
    uv,
    rgba: np.ndarray,
    *,
    legend: dict,
    visible: bool,
    nearest: bool = False,
    alpha: float = 1.0,
) -> dict:
    """A display mesh coloured by its own image: each vertex samples ``rgba`` at its ``uv``.

    ``group`` is the toggle the page lists it under; ``nearest`` draws each image pixel whole,
    keeping a colour strip's swatches or a section's cells apart instead of blending neighbours.
    """

    from mining_pipeline.core.datasets.scientific_scene import encode_display_surface

    points = np.asarray(points, dtype=float)
    uv = np.asarray(uv, dtype="<f4")
    if uv.shape != (len(points), 2) or not np.isfinite(uv).all():
        raise ValueError("a textured mesh needs one finite texture coordinate per vertex")
    return {
        "name": str(name),
        "group": str(group),
        **encode_display_surface(points, faces),
        "uv": base64.b64encode(uv.tobytes()).decode("ascii"),
        "image": png_data_uri(rgba),
        "legend": legend,
        "visible_default": bool(visible),
        "interpolation": "nearest" if nearest else "linear",
        "alpha": float(alpha),
        "extent_m": [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()],
    }
