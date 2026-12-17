"""One offline WebGL scene composed from sealed results: bodies and shells drawn from their model
cells, hung sections, sample points, outlines and drill holes at true coordinates over one
terrain drawn as grey shaded relief."""

from __future__ import annotations

import base64
import io
import math
import zlib
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.bodies import (
    QUANTITY_UNITS,
    body_label,
    level_tag,
)
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.terrain.scene_grid import terrain_grid
from mining_pipeline.products.scene_models import model_stage


def write_scene_html(
    output_dir: Path,
    prefix: str,
    *,
    project_name: str,
    run_id: str,
    epsg: int,
    bodies: Sequence[dict],
    surface_elevation_m: float,
    boundary,
    status: str,
    extent: tuple[float, float, float, float] | None = None,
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
    textured: Sequence[dict] = (),
    title: str | None = None,
    focus_areas: Sequence[dict] = (),
    translations: dict[str, dict[str, str]] | None = None,
    vertical_datum: str | None = None,
    ground_opacity_over_solids: float | None = None,
    absent_shells: Sequence[dict] = (),
    ground: dict | None = None,
    models: Sequence[dict] = (),
    collar_rules: Sequence[dict] = (),
    surfaces: Sequence[dict] = (),
    clouds: Sequence[dict] = (),
) -> Path:
    """An offline WebGL view: bodies drawn from their model cells at true coordinates under the
    terrain, drawn as grey shaded relief.

    ``extent`` (west, south, east, north) is the ground the view draws, the bodies' box where none
    is given. ``textured`` are meshes coloured by their own image (:func:`textured_mesh`): a
    section hung below its line, sample points indexing a colour strip. ``focus_areas`` are the
    named places the page can go to (``name``, ``bounds`` as west, south, east, north,
    ``elevation_m``); ``translations`` maps a language code to the page's own words in it, for
    the project's names the page cannot know. ``ground_opacity_over_solids`` is the ground's
    opacity over the shells, sections, surfaces and holes beneath it when the page opens, which
    the page's ground opacity control scales (the page's own default where none is given).
    ``absent_shells`` name the declared levels an inversion has no shell at, which the page lists
    under the inversion in place of a shell. ``ground`` is the ground grid already made
    (:func:`scene_terrain`), for a caller that hung something from it. ``models`` are the cells
    of the 3-D models the shells are drawn from (``scene_model_cells.model_cells``), which the
    page draws its sections and volumes from. ``collar_rules`` are what each drill programme
    drawn asks of a collar and a hole (``scene_sites.collar_rules``), which the page's hole
    sketch reads a sketched hole by. ``surfaces`` are the pictures laid on the ground, at most
    the satellite natural colour (``licence_scene.ground_picture``), which the page lights by
    the relief. ``clouds`` are the drone point clouds drawn over the dug trenches
    (``scene_clouds.cloud_records``), whose points wait beside the page until a trench is opened.
    """

    from mining_pipeline.core.datasets.scientific_scene import (
        ScientificScene,
        encode_display_surface,
        scene_body_context,
    )
    from mining_pipeline.products import color_ramps

    body_records = []
    all_points = []
    for index, body in enumerate(bodies):
        record, points = _body_record(body, index, epsg=epsg)
        body_records.append(record)
        all_points.append(points)
    if extent is not None:
        xmin, ymin, xmax, ymax = extent
        all_points.append(
            np.array([[xmin, ymin, surface_elevation_m], [xmax, ymax, surface_elevation_m]])
        )
    for record in textured:
        low, high = record["extent_m"][:3], record["extent_m"][3:]
        all_points.append(np.array([low, high], dtype=float))
    if not all_points:
        raise MagneticCampaignError("the 3-D scene has neither bodies nor ground")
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
        "core_depth_m": next(
            (
                float(body["core_depth_m"])
                for body in bodies
                if body.get("core_depth_m") is not None
            ),
            None,
        ),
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
        # The ground the page draws everything on: grey relief shaded from the terrain over the
        # view's extent, so every outline and grid line sits on the same surface.
        "terrain": ground
        if ground is not None
        else scene_terrain(terrain_of, extent or _box(bounds), terrain_name, cells=terrain_cells),
        # What the heights are measured from: the terrain's declared datum, or none recorded.
        "vertical_datum": vertical_datum,
        **(
            {"ground_opacity_over_solids": float(ground_opacity_over_solids)}
            if ground_opacity_over_solids is not None
            else {}
        ),
        "faint": {"beyond_doi": BEYOND_DOI_OPACITY, "ensemble": ENSEMBLE_OPACITY},
        "absent_shells": [dict(item) for item in absent_shells],
        "boundary": boundary_lines,
        # The picture laid on the ground, at most one: a picture of the ground, not data, which
        # the page draws on the terrain over its own extent (``licence_scene.ground_picture``).
        **({"surfaces": [dict(surface) for surface in surfaces]} if surfaces else {}),
        "overlays": list(overlays),
        # Historical holes: collar, toe and caption, drawn as vertical lines with a
        # detail text carrying depth, register facts and the position basis.
        "drillholes": list(drillholes),
        # The cells of each 3-D model the shells are drawn from, for the page's sections at any
        # angle and its volumes (``scene_model_cells``); kept beside the page until asked for.
        **({"models": [dict(model) for model in models]} if models else {}),
        **({"collar_rules": [dict(rules) for rules in collar_rules]} if collar_rules else {}),
        **({"clouds": [dict(cloud) for cloud in clouds]} if clouds else {}),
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
        # The fixed scales the shells, and the sections drawn on them, are coloured on, which the
        # legend draws as colour bars (``color_ramps.shell_scale_legend``).
        "shell_scales": {
            name: color_ramps.shell_scale_legend(name) for name in color_ramps.SHELL_SCALES
        },
        "textured": [dict(record) for record in textured],
        # Geological model surfaces (GemPy units and modelled faults), drawn solid as every layer
        # is, and shown when the page opens unless the surface says otherwise (the licence view's
        # modelled faults open hidden, with the rest of its geology).
        "geology": [
            {
                "node_id": str(unit.get("node_id") or f"geology:{unit['name']}"),
                "name": str(unit["name"]),
                "colour": [float(v) for v in unit["colour"]],
                "visible_default": bool(unit.get("visible_default", True)),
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


def _box(bounds: dict) -> tuple[float, float, float, float]:
    return (bounds["emin"], bounds["nmin"], bounds["emax"], bounds["nmax"])


def _stem(body: dict) -> str:
    return str(body.get("stem") or Path(body.get("path") or "body").stem)


def body_node_id(body: dict) -> str:
    """The node a body or shell is on the page: its own ``node_id``, else
    ``body:<scope>:<stem>``, which a certainty shell names its shell by before the page is
    written."""

    return str(body.get("node_id") or f"body:{body.get('scope') or ''}:{_stem(body)}")


def _body_record(body: dict, index: int, *, epsg: int) -> tuple[dict, np.ndarray]:
    """The page's record of one body or shell (the ``index``-th of the view's bodies): its model
    cells (``cell_mask``) and the surface it is drawn as between their centres (``surface``,
    ``scene_solids.cell_surface``), each raised by its ``elevation_shift_m``, its colour and
    pattern and what its details say of it; with the corners of its cells' box, which the view's
    bounds take in.
    """

    from mining_pipeline.core.datasets.scientific_scene import (
        decode_display_surface,
        encode_display_surface,
        scene_body_context,
    )

    mask = body.get("cell_mask")
    if not mask:
        raise ValueError(f"{body.get('node_id') or body.get('path')}: a body is drawn from cells")
    stem = _stem(body)
    elevation_shift = float(body.get("elevation_shift_m", 0))
    if not np.isfinite(elevation_shift):
        raise ValueError("body elevation shift must be finite")
    origin = np.asarray(mask["origin"], dtype=float) + [0.0, 0.0, elevation_shift]
    points = np.vstack([origin, origin + np.asarray(mask["shape"], float) * float(mask["cell"])])
    surface = dict(body.get("surface") or {})
    if elevation_shift:
        for name, part in surface.items():
            corners, faces = decode_display_surface(part)
            raised = encode_display_surface(corners + [0.0, 0.0, elevation_shift], faces)
            surface[name] = {**raised, "triangle_groups": part["triangle_groups"]}
    level_kind = str(body.get("level_kind") or "percentile")
    unit = (
        body["unit"]
        if "unit" in body
        else (body.get("scientific_metadata") or {}).get(
            "unit", QUANTITY_UNITS.get(str(body.get("quantity") or "").casefold())
        )
    )
    colour = body.get("display_colour") or shell_colour(
        body.get("quantity"), body.get("level"), unit, index
    )
    on_scale = shell_scale_place(body.get("quantity"), body.get("level"), unit)
    pattern = SHELL_PATTERNS.get(str(body.get("quantity") or "").casefold())
    record = {
        "node_id": body_node_id(body),
        "name": body.get("label") or body_label(body, body.get("field_nt")),
        "level_kind": level_kind,
        "level_tag": body.get("level_tag") or level_tag(body),
        "visible_default": bool(body.get("visible_default", True)),
        "colour": list(colour),
        **on_scale,
        **({"pattern": pattern} if pattern else {}),
        "cell_mask": {**mask, "origin": [float(value) for value in origin]},
        **({"surface": surface} if surface else {}),
        **{
            key: body[key]
            for key in (
                "category",
                "scope_area",
                "scope_lines",
                "scope_method",
                "licence_wide",
                "drawn_within_basis",
                "run_id",
                "member_agreement",
                "certainty",
                "certainty_of",
                "coincidence",
                "deposit",
                "description",
                "solid_pieces",
                "inside_doi_fraction",
                "inside_doi_basis",
            )
            if key in body
        },
        **scene_body_context(body, epsg=epsg),
        "scope": str(body.get("scope") or ""),
        "elevation_shift_m": elevation_shift,
        "stem": stem,
        "quantity": body.get("quantity"),
        # The MVI model's file is named for the sparse spherical stage whichever stage made it,
        # so the page names the stage (audit of 13cc647d, MAG-08); null where none is recorded.
        **(
            {"model_stage": body["model_stage"] if "model_stage" in body else model_stage(body)}
            if body.get("quantity") == "mvi_amplitude"
            else {}
        ),
        "unit": unit,
        "percentile": body.get("percentile"),
        "level": body.get("level"),
        **_cell_size(body),
        # The block's share is an average over its whole inverted volume, padding
        # included; a p97 core sits where the data are and scores far higher. The
        # reader picking a body off this list needs that body's number, not the block's.
        "doi_constrained_fraction": body.get("doi_constrained_fraction"),
        "doi_basis": body.get("doi_basis") or None,
        "boundary_closure": body.get("boundary_closure"),
        "display_cell_m": body.get("display_cell_m"),
    }
    return record, points


def pieces_extent(pieces: dict, which: Sequence[int] | None = None) -> dict:
    """How many of a shell's pieces (its ``solid_pieces``) ``which`` names, every one where it
    names none, and the shallowest top, the deepest base and the volume of them, each counted on
    their cells as each piece's is (``body_dimensions.of_cells``). A top or base is unknown where
    any of theirs is, since the piece not measured could lie shallower or deeper."""

    chosen = range(len(pieces["cells"])) if which is None else list(which)
    tops = [pieces["depth_to_top_m"][k] for k in chosen]
    bases = [pieces["depth_to_base_m"][k] for k in chosen]
    return {
        "pieces": len(chosen),
        "depth_to_top_m": min(tops) if tops and None not in tops else None,
        "depth_to_base_m": max(bases) if bases and None not in bases else None,
        "volume_m3": sum(pieces["cells"][k] for k in chosen) * pieces["cell_m"] ** 3,
    }


def _cell_size(body: dict) -> dict:
    """A body's depth to top and volume as the page gives them, each counted on the model cells
    it is drawn as: a deposit body's and a coincidence volume's as their records hold them,
    measured on their own cells; a shell's from its pieces (``solid_pieces``,
    :func:`pieces_extent`), with its depth to base, and none where it has no pieces,
    never its run's, which were measured on the surface its run contoured."""

    if body.get("deposit") or body.get("coincidence"):
        return {key: body.get(key) for key in ("depth_to_top_m", "volume_m3")}
    pieces = body.get("solid_pieces")
    whole = pieces_extent(pieces) if pieces else {}
    return {key: whole.get(key) for key in ("depth_to_top_m", "depth_to_base_m", "volume_m3")}


#: How faint the page draws what is less certain than a body's cells inside its model's judged
#: depth of investigation (the owner's decisions of 9 December 2026), as a fraction of the
#: opacity of bodies and shells: the cells of a body or shell beyond that depth, which the model
#: holds but the readings constrain too weakly to draw as a body, and a shell's certain core and
#: widest extent (``scene_certainty``), so the shell itself reads first.
BEYOND_DOI_OPACITY = 0.3
ENSEMBLE_OPACITY = 0.35
#: How a body's cells are written (``cell_mask``): one bit a cell in the order x fastest, then y,
#: then z, packed little-endian (``numpy.packbits``), deflated (RFC 1950, which the browser
#: undoes with its ``DecompressionStream``) and written as base64 text. A shell's mask holds
#: millions of cells; deflated, the long runs of cells held and not held take a few bytes each.
CELL_MASK_ENCODING = "deflate_bits"


def cell_mask(held: np.ndarray, origin, cell: float, *, beyond: np.ndarray | None = None):
    """The cells ``held`` (a (z, y, x) boolean grid whose lower corner is ``origin``, x, y, z,
    of cubes ``cell`` metres a side) as the page draws a body from them: the lower corner of the
    box of held cells, the cell, the cells along x, y and z, and which of them are held
    (``held``) and which of those lie beyond the model's judged depth of investigation
    (``beyond``, only where one does), each in :data:`CELL_MASK_ENCODING`; ``None`` where no
    cell is held."""

    held = np.asarray(held, dtype=bool)
    if not held.any():
        return None
    box = tuple(
        slice(int(found[0]), int(found[-1]) + 1)
        for found in (
            np.flatnonzero(held.any(axis=tuple(a for a in range(3) if a != axis)))
            for axis in range(3)
        )
    )
    corner = np.array([box[2].start, box[1].start, box[0].start], dtype=float)
    low = np.asarray(origin, dtype=float) + corner * cell
    held = held[box]
    record = {
        "encoding": CELL_MASK_ENCODING,
        "origin": [float(value) for value in low],
        "cell": float(cell),
        "shape": [int(held.shape[2]), int(held.shape[1]), int(held.shape[0])],
        "held": _packed_bits(held),
    }
    if beyond is not None:
        part = np.asarray(beyond, dtype=bool)[box] & held
        if part.any():
            record["beyond"] = _packed_bits(part)
    return record


def _packed_bits(cells: np.ndarray) -> str:
    packed = np.packbits(cells.ravel(), bitorder="little").tobytes()
    return base64.b64encode(zlib.compress(packed, 9)).decode("ascii")


def cell_record(centres, cell: float) -> dict:
    """The cells whose centres are ``centres`` (easting, northing, elevation; cubes ``cell``
    metres a side on one lattice) as the page draws a body from them (:func:`cell_mask`)."""

    centres = np.asarray(centres, dtype=float).reshape(-1, 3)
    low = centres.min(axis=0) - cell / 2
    index = np.rint((centres - low) / cell - 0.5).astype(np.int64)
    shape = index.max(axis=0) + 1
    held = np.zeros((int(shape[2]), int(shape[1]), int(shape[0])), dtype=bool)
    held[index[:, 2], index[:, 1], index[:, 0]] = True
    record = cell_mask(held, low, cell)
    if record is None:
        raise ValueError("a body holds at least one cell")
    return record


def mask_cells(mask: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """A body's cells as :func:`cell_mask` wrote them: which cells of its box are held and which
    of those lie beyond the depth of investigation, each a (z, y, x) boolean grid, with the
    box's lower corner and the cell."""

    nx, ny, nz = (int(value) for value in mask["shape"])

    def unpacked(text: str | None) -> np.ndarray:
        if not text:
            return np.zeros((nz, ny, nx), dtype=bool)
        bits = np.unpackbits(
            np.frombuffer(zlib.decompress(base64.b64decode(text)), dtype=np.uint8),
            bitorder="little",
        )
        return bits[: nx * ny * nz].astype(bool).reshape(nz, ny, nx)

    return (
        unpacked(mask["held"]),
        unpacked(mask.get("beyond")),
        np.asarray(mask["origin"], dtype=float),
        float(mask["cell"]),
    )


#: Each face of a cell: the direction it faces (x, y, z) and its four corners counter-clockwise
#: seen from outside, as offsets of whole cells from the cell's lower corner; the page's own
#: table (``SceneCellBodies``), so a body exported is the body drawn.
_CELL_FACES = (
    ((-1, 0, 0), ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0))),
    ((1, 0, 0), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),
    ((0, -1, 0), ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),
    ((0, 1, 0), ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0))),
    ((0, 0, -1), ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0))),
    ((0, 0, 1), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))),
)


def mask_surface(mask: dict, part: str = "held") -> tuple[np.ndarray, np.ndarray]:
    """The outer faces of a body's cells as the page draws them, for a reader of the scene that
    is not the page (Open Mining Format, a native scene): its corners (easting, northing,
    elevation) and triangles wound outward. ``part`` is ``held`` (every cell, faces where no held
    cell lies beyond), ``inside`` (the cells inside the depth of investigation, a closed solid)
    or ``beyond`` (the cells beyond it, faces where no held cell lies beyond)."""

    held, beyond, origin, cell = mask_cells(mask)
    drawn = {"held": held, "inside": held & ~beyond, "beyond": beyond}[part]
    against = drawn if part == "inside" else held
    padded = np.pad(against, 1)
    nz, ny, nx = drawn.shape
    quads = []
    for (dx, dy, dz), corners in _CELL_FACES:
        beside = padded[1 + dz : 1 + dz + nz, 1 + dy : 1 + dy + ny, 1 + dx : 1 + dx + nx]
        k, j, i = np.nonzero(drawn & ~beside)
        if not len(k):
            continue
        quad = [((k + c[2]) * (ny + 1) + (j + c[1])) * (nx + 1) + (i + c[0]) for c in corners]
        quads.append(np.column_stack(quad))
    if not quads:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    corners = np.vstack(quads)
    keys, index = np.unique(corners.ravel(), return_inverse=True)
    index = index.reshape(-1, 4)
    i = keys % (nx + 1)
    j = (keys // (nx + 1)) % (ny + 1)
    k = keys // ((nx + 1) * (ny + 1))
    points = origin + np.column_stack((i, j, k)).astype(float) * cell
    # Columns taken by a list come out in column order, and OMF writes an array's buffer as it
    # lies, which must run row by row.
    faces = np.ascontiguousarray(np.vstack((index[:, [0, 1, 2]], index[:, [0, 2, 3]])))
    return points, faces


def body_surface(record: dict, part: str = "held") -> tuple[np.ndarray, np.ndarray]:
    """A body of the page as the page draws it when it opens, for a reader of the scene that is
    not the page (Open Mining Format, a native scene): the surface between its cells' centres
    (``surface``, ``scene_solids.cell_surface``) where its record holds one, else the outer faces
    of its cells (:func:`mask_surface`); its corners and triangles wound outward. ``part`` is
    ``inside`` (inside the depth of investigation), ``beyond`` (beyond it) or ``held`` (both)."""

    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface

    surface = record.get("surface")
    if not surface:
        return mask_surface(record["cell_mask"], part)
    corners, triangles, start = [], [], 0
    for name in ("inside", "beyond") if part == "held" else (part,):
        if name in surface:
            points, faces = decode_display_surface(surface[name])
            corners.append(points)
            triangles.append(faces + start)
            start += len(points)
    if not triangles:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    return np.vstack(corners), np.ascontiguousarray(np.vstack(triangles))


#: A pattern the 3-D view draws over a quantity's shells, so two quantities on one scale stay
#: apart at the same level: magnetisation amplitude's shells are striped, susceptibility's plain.
SHELL_PATTERNS = {"mvi_amplitude": "stripes"}
#: The quantity a body a deposit-hypotheses run ranks is drawn as (``scene_deposits``).
DEPOSIT_QUANTITY = "deposit_body"


def shell_colour(
    quantity=None, level=None, unit: str | None = None, index: int = 0
) -> tuple[float, float, float]:
    """A shell's colour: the colour its ``level`` (in ``unit``) has on its quantity's fixed
    scale (``color_ramps.SHELL_SCALES``), so a shell's colour says its value and two shells of
    one colour hold the same value, wherever they come from (the owner's decision of 4 December
    2026). Susceptibility and magnetisation amplitude are on the geophysics rainbow, as the
    magnetic field maps' highs they sit under; chargeability on plasma; resistivity, and a
    conductor as the resistivity it is, on viridis. A joint IP model's chargeable classes keep
    their places on the chargeability's palette (``color_ramps.SHELL_CLASS_POSITIONS``), a
    quantity without a scale takes the categorical palette by ``index``, and each colour is drawn
    as the view draws a colour on a solid (``color_ramps.solid_colour``), in the lightness and
    chroma band the deposit bodies share. A coincidence of a magnetic and a chargeable body takes
    ``color_ramps.COINCIDENCE_COLOUR`` (a deposit-hypotheses body brings its own,
    ``display_colour``)."""

    from mining_pipeline.products import color_ramps

    key = str(quantity or "").casefold()
    if key == "coincidence":
        return color_ramps.hex_to_rgb(color_ramps.COINCIDENCE_COLOUR)
    if key in color_ramps.SHELL_CLASS_POSITIONS:
        colour = color_ramps.sample("chargeability", color_ramps.SHELL_CLASS_POSITIONS[key])
    elif key in color_ramps.SHELL_SCALE_OF:
        colour = color_ramps.shell_scale_colour(key, level, unit)
    else:
        colour = color_ramps.hex_to_rgb(color_ramps.categorical_colours(10)[index % 10])
    return color_ramps.solid_colour(colour)


def shell_scale_place(quantity=None, level=None, unit: str | None = None) -> dict:
    """Where a shell's level lies on its quantity's fixed scale, for the legend's colour bar to
    mark: the scale's name (``color_ramps.SHELL_SCALES``), the level in the scale's unit (a
    conductor's as its resistivity) and its place along the bar, 0 to 1. Nothing for a shell
    whose quantity has no scale or whose level is no finite number."""

    from mining_pipeline.products import color_ramps

    key = str(quantity or "").casefold()
    if key not in color_ramps.SHELL_SCALE_OF or level is None:
        return {}
    try:
        value = color_ramps.shell_scale_value(key, float(level), unit)
        position = color_ramps.shell_scale_position(key, level, unit)
    except TypeError, ValueError:
        return {}
    if not math.isfinite(value):
        return {}
    return {
        "scale": color_ramps.SHELL_SCALE_OF[key],
        "scale_value": value,
        "scale_position": position,
    }


def scene_terrain(terrain_of, extent, name: str, cells: int | None = None) -> dict | None:
    """The terrain grid for a scene over ``extent`` (west, south, east, north), at ``cells``
    nodes along its longer side or, without them, at the terrain's own cell
    (``scene_grid.terrain_grid``); ``None`` without a terrain."""

    if terrain_of is None:
        return None
    return terrain_grid(terrain_of, tuple(float(value) for value in extent), cells=cells, name=name)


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
    alpha: float = 1.0,
) -> dict:
    """A display mesh coloured by its own image: each vertex samples ``rgba`` at its ``uv``.

    ``group`` is the toggle the page lists it under. The page draws each image pixel whole close
    up, never blending neighbours (the owner's decision of 9 December 2026: nothing is smoothed);
    only far off, where several pixels fall in one pixel of the screen, does it average them, so
    a distant section does not flicker in stripes.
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
        "alpha": float(alpha),
        "extent_m": [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()],
    }
