"""The data a licence's 3-D view draws, as an Open Mining Format (OMF v1) file.

A geologist opens the file in Leapfrog or another OMF reader and finds what the view shows at the
same absolute coordinates: the ground the view draws, each body's solid inside its depth of
investigation and its whole shell, the cells of the 2.5-D IP sections and of the 3-D models the
shells were contoured from, the surface samples, the drill-hole traces and the outlines. OMF v1
has no field for a coordinate system, so the project's and every element's description state the
CRS, the vertical datum where the view records one, the units and the view's run.

The geometry is read back from the page the view wrote, so the file holds what was drawn. The
page carries no model values (a section and a sample marker are coloured images), so the section
cells and the sample concentrations come from the runs the view read them from.
"""

from __future__ import annotations

import base64
import math
import os
import warnings
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import optional_finite

__all__ = ["write_scene_omf"]

#: The model-cell fields a 2.5-D section's point set carries, where its run wrote them.
SECTION_FIELDS = (
    "chargeability_mv_v",
    "resistivity_ohm_m",
    "doi_index",
    "doi_dc_index",
    "depth_m",
    "cell_m",
)
#: The cell field a model marks its core with (1 inside); a model without it is kept whole.
CORE_FIELD = "in_core"
#: Depth step of a drill-hole trace, the step the view draws a hole's path at.
TRACE_STEP_M = 2.0
#: The terrain's colour, the middle grey of the packages' hillshade.
TERRAIN_RGB = (180, 180, 180)

Terrain = Callable[[np.ndarray, np.ndarray], Any]


@dataclass(frozen=True)
class _Element:
    """One OMF element before it is built. ``kind`` is ``surface`` (``cells`` are triangles),
    ``points`` or ``lines`` (``cells`` are segments). ``data`` are named arrays on the vertices,
    or on the segments of a line set; a list is written as text."""

    kind: str
    name: str
    description: str
    vertices: np.ndarray
    cells: np.ndarray | None = None
    data: dict[str, Any] = field(default_factory=dict)
    colour: tuple[int, ...] | None = None
    subtype: str | None = None


def write_scene_omf(
    view: Path,
    target: Path,
    *,
    terrain: Terrain,
    lines: Sequence[Any] = (),
    populations: Sequence[Any] = (),
    elements: Sequence[str] = (),
) -> dict[str, int]:
    """Write what the view page ``view`` draws to ``target`` as OMF v1; the count of each OMF
    element type written.

    ``terrain`` is the height the view hangs sections and stands samples from. ``lines`` are the
    2.5-D IP lines the view hung (``ip.package.PackageLine``), ``populations`` the surface sample
    populations it drew (``geochemistry_package.Population``) and ``elements`` the elements it
    drew them for.
    """

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    scene = read_scene_payload(Path(view))
    grid = _grid(scene)
    bodies = scene.get("bodies") or []
    records = [
        *_terrain_surface(scene, grid),
        *_shells(bodies),
        *_model_cells(bodies),
        *_section_cells(lines, terrain),
        *_samples(populations, elements, terrain),
        *_drillholes(scene.get("drillholes") or []),
        *_outlines(scene, _drape(scene, grid)),
    ]
    frame = _frame(scene)
    with warnings.catch_warnings():
        # properties, which omf builds on, has an invalid escape sequence that Python reports
        # when it first compiles the module, and omf, properties and vectormath call numpy and
        # datetime in ways both now deprecate (on every element built, so hundreds a file).
        # None of it touches the values written, and only the OMF objects are built and written
        # inside this block.
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        import omf

        project = omf.Project(
            name=str(scene.get("project") or Path(view).stem),
            description=f"{scene.get('title') or scene.get('project')}: the data the 3-D view "
            f"{Path(view).name} draws. {frame}",
            units="m",
            revision=str(scene.get("run_id") or ""),
            elements=[_built(omf, record, frame) for record in records],
        )
        project.validate()
        _write(omf, project, Path(target))
    written = Counter(type(element).__name__ for element in project.elements)
    return {kind: written[kind] for kind in ("SurfaceElement", "PointSetElement", "LineSetElement")}


def _write(omf, project, target: Path) -> None:
    # The OMF writer opens its file itself, so it writes beside the target and the finished file
    # replaces it: a run stopped part way leaves no partial file under the target's name.
    partial = target.with_name(f"{target.stem}.partial.omf")
    try:
        omf.OMFWriter(project, str(partial))
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)


def _built(omf, element: _Element, frame: str):
    location = "segments" if element.kind == "lines" else "vertices"
    data = [
        omf.StringData(name=name, array=[str(value) for value in values], location=location)
        if isinstance(values, list)
        else omf.ScalarData(name=name, array=np.asarray(values, float), location=location)
        for name, values in element.data.items()
    ]
    vertices = np.asarray(element.vertices, float)
    cells = np.asarray(element.cells if element.cells is not None else (), np.int64)
    if element.kind == "surface":
        kind, geometry = omf.SurfaceElement, omf.SurfaceGeometry(vertices=vertices, triangles=cells)
    elif element.kind == "lines":
        kind, geometry = omf.LineSetElement, omf.LineSetGeometry(vertices=vertices, segments=cells)
    else:
        kind, geometry = omf.PointSetElement, omf.PointSetGeometry(vertices=vertices)
    extra = {
        key: value
        for key, value in (("color", element.colour), ("subtype", element.subtype))
        if value is not None
    }
    return kind(
        name=element.name,
        description=f"{element.description} {frame}",
        geometry=geometry,
        data=data,
        **extra,
    )


def _frame(scene: dict) -> str:
    """The coordinate system, vertical datum, units and run every description states."""

    from pyproj import CRS

    epsg = int(scene["epsg"])
    datum = scene.get("vertical_datum") or (scene.get("frame") or {}).get("vertical_datum")
    source = (scene.get("terrain") or {}).get("source")
    heights = (
        f"elevations above {datum}"
        if datum
        else "the vertical datum is not recorded"
        + (f"; elevations are those of {source}" if source else "")
    )
    return (
        f"Coordinates: absolute easting, northing and elevation in {CRS.from_epsg(epsg).name} "
        f"(EPSG:{epsg}), in metres; {heights}. 3-D view run {scene.get('run_id')}."
    )


def _grid(scene: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """The view's terrain grid: its eastings, northings and heights (a row per northing)."""

    grid = scene.get("terrain")
    if not grid:
        return None
    west, south, east, north = (float(value) for value in grid["extent"])
    columns, rows = int(grid["nx"]), int(grid["ny"])
    heights = np.frombuffer(base64.b64decode(grid["z"]), dtype="<f4").astype(float)
    return (
        np.linspace(west, east, columns),
        np.linspace(south, north, rows),
        heights.reshape(rows, columns),
    )


def _drape(scene: dict, grid) -> Terrain:
    """The height the view drapes an outline at: its terrain grid, interpolated between the
    nodes and held at its edge beyond them, or its flat sheet where it has no grid."""

    if grid is None:
        level = float(scene.get("surface_elevation_m") or 0.0)
        return lambda e, n: np.full(np.shape(e), level)
    from scipy.interpolate import RegularGridInterpolator

    eastings, northings, heights = grid
    surface = RegularGridInterpolator((northings, eastings), heights)
    return lambda e, n: surface(
        np.c_[
            np.clip(n, northings[0], northings[-1]),
            np.clip(e, eastings[0], eastings[-1]),
        ]
    )


def _terrain_surface(scene: dict, grid) -> Iterator[_Element]:
    if grid is None:
        return
    eastings, northings, heights = grid
    columns, rows = len(eastings), len(northings)
    east, north = np.meshgrid(eastings, northings)
    corner = (np.arange(rows - 1)[:, None] * columns + np.arange(columns - 1)[None, :]).ravel()
    triangles = np.r_[
        np.c_[corner, corner + 1, corner + columns + 1],
        np.c_[corner, corner + columns + 1, corner + columns],
    ]
    source = scene["terrain"].get("source") or "the view's terrain"
    filled = int(np.sum(scene["terrain"].get("display_fallback") or []))
    yield _Element(
        "surface",
        f"Terrain ({source})",
        f"The ground the view draws: {source} sampled on its regular {columns} by {rows} grid"
        + (
            f"; {filled} nodes without a terrain value take the grid's median height"
            if filled
            else ""
        )
        + ".",
        np.c_[east.ravel(), north.ravel(), heights.ravel()],
        triangles,
        data={"elevation_m": heights.ravel()},
        colour=TERRAIN_RGB,
    )


def _shells(bodies: Sequence[dict]) -> Iterator[_Element]:
    """Each body's solid inside its depth of investigation, where it has one that is not empty,
    and its whole shell: the faint shell the view draws around the solid, else the run's shell."""

    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface
    from mining_pipeline.core.spatial.model_surfaces import has_triangles

    for body in bodies:
        run = body.get("run_id")
        label = str(body.get("name") or body.get("stem") or "shell")
        name = f"{run}: {label}" if run else label
        level = optional_finite(body.get("level"))
        facts = (
            f"Shell of {body.get('quantity') or 'the model'} at or above "
            + (f"{level:g} {body.get('unit') or ''}".strip() if level is not None else "its level")
            + (f" ({body['level_tag']})" if body.get("level_tag") else "")
            + f" in inversion {body.get('scope') or ''}"
            + (f", run {run}" if run else "")
            + "."
        )
        colour = (
            tuple(round(255 * float(value)) for value in body["colour"][:3])
            if body.get("colour")
            else None
        )
        # A surface the view contoured itself (a certainty shell, a coincidence volume) is one
        # element, described by the view.
        if body.get("description"):
            if has_triangles(body):
                points, faces = decode_display_surface(body)
                yield _Element("surface", name, body["description"], points, faces, colour=colour)
            continue
        solid = body.get("doi_solid") or {}
        if has_triangles(solid):
            share = optional_finite(body.get("inside_doi_fraction"))
            points, faces = decode_display_surface(solid)
            yield _Element(
                "surface",
                f"{name} (inside the DOI)",
                f"{facts} The closed solid its model makes inside its depth of investigation "
                f"({body.get('inside_doi_basis')})"
                + (
                    f"; {share:.0%} of the shell's voxels above the level are resolved"
                    if share is not None
                    else ""
                )
                + ".",
                points,
                faces,
                colour=colour,
            )
        faint = body.get("display_shell") or {}
        whole = faint if has_triangles(faint) else body
        if not has_triangles(whole):
            continue
        points, faces = decode_display_surface(whole)
        yield _Element(
            "surface",
            f"{name} (whole shell)",
            facts
            + (
                " The whole shell, contoured from the same field as the solid without the depth "
                "of investigation, as the view draws it faint around the solid."
                if whole is faint
                else " The shell as its run wrote it."
            ),
            points,
            faces,
            colour=colour,
        )


def _model_cells(bodies: Sequence[dict]) -> Iterator[_Element]:
    """The cells of each 3-D model a shell names (``authoritative_vtu``) at their centres, with
    every value field: each cell holding a value, inside the model's core where it marks one."""

    import pyvista as pv

    models: dict[str, dict] = {}
    for body in bodies:
        reference = body.get("authoritative_vtu") or body.get("authoritative_vtu_path")
        path = reference.get("path") if isinstance(reference, dict) else reference
        if path and Path(path).is_file():
            models.setdefault(str(path), body)
    for path, body in models.items():
        mesh = pv.read(path)
        arrays = {name: np.asarray(values) for name, values in mesh.cell_data.items()}
        fields = {
            name: values.astype(float)
            for name, values in arrays.items()
            if values.ndim == 1 and values.dtype.kind == "f" and name != CORE_FIELD
        }
        if not fields:
            continue
        keep = np.logical_or.reduce([np.isfinite(values) for values in fields.values()])
        core = CORE_FIELD in arrays
        if core:
            keep &= np.asarray(arrays[CORE_FIELD], float) > 0.5
        if not keep.any():
            continue
        run = body.get("run_id")
        stem = Path(path).stem
        basis = body.get("inside_doi_basis")
        yield _Element(
            "points",
            f"{run}: {stem} cells" if run else f"{stem} cells",
            f"Cell centres of the model {Path(path).name} the shells of inversion "
            f"{body.get('scope') or ''} were contoured from"
            + (f", run {run}" if run else "")
            + ": every cell holding a value"
            + (f", inside the model's core ({CORE_FIELD})" if core else "")
            + ", with each of its value fields."
            + (f" The view takes a cell as resolved where {basis}." if basis else ""),
            np.asarray(mesh.cell_centers().points, float)[keep],
            data={name: values[keep] for name, values in fields.items()},
        )
        del mesh


def _section_cells(lines: Sequence[Any], terrain: Terrain) -> Iterator[_Element]:
    """Each 2.5-D line's model cells at their centres, hung their depth below the view's terrain
    as the view hangs the section, with the inversion's own height beside them."""

    for line in lines:
        cells, stations = line.cells, line.stations
        along = cells.along_m.to_numpy(float)
        e, n = (
            cells[axis].to_numpy(float)
            if axis in cells
            else np.interp(
                along, stations.station_m.to_numpy(float), stations[axis].to_numpy(float)
            )
            for axis in ("easting", "northing")
        )
        own = cells.elevation_m.to_numpy(float)
        ground = np.asarray(terrain(e, n), float)
        heights = np.where(np.isfinite(ground), ground - cells.depth_m.to_numpy(float), own)
        chargeable = optional_finite(line.chargeable_mv_v)
        yield _Element(
            "points",
            f"{line.line_id} 2.5-D IP model cells",
            f"The model cells of 2.5-D IP line {line.line_id}, run {line.run_id}, at their "
            "centres, each hung its depth_m below the view's terrain as the view hangs the "
            "section; inversion_elevation_m is its height in the inversion. doi_index is the "
            "chargeability depth-of-investigation index and doi_dc_index the resistivity one; "
            "the run takes a cell as inside the depth of investigation where its index is at "
            f"most {line.doi_threshold:g}."
            + (
                f" The run's chargeable threshold is {chargeable:g} mV/V."
                if chargeable is not None
                else ""
            ),
            np.c_[e, n, heights],
            data={
                **{name: cells[name].to_numpy(float) for name in SECTION_FIELDS if name in cells},
                "inversion_elevation_m": own,
            },
        )


def _samples(
    populations: Sequence[Any], elements: Sequence[str], terrain: Terrain
) -> Iterator[_Element]:
    """Each population's samples on the view's terrain with the view's elements: the reported
    concentration (empty below detection) and whether it was below detection."""

    for population in populations:
        values = population.values
        shown = [element for element in elements if element in set(values.element)]
        rows = values[values.element.isin(shown)].assign(
            sample_id=lambda frame: frame.sample_id.astype(str)
        )
        rows = rows.drop_duplicates(["sample_id", "element"])
        samples = rows.drop_duplicates("sample_id")
        e, n = samples.easting.to_numpy(float), samples.northing.to_numpy(float)
        ground = np.asarray(terrain(e, n), float) if len(samples) else np.zeros(0)
        keep = np.isfinite(e) & np.isfinite(n) & np.isfinite(ground)
        if not keep.any():
            continue
        ids = samples.sample_id.to_numpy()[keep]
        data: dict[str, Any] = {"sample_id": ids.tolist()}
        for element in shown:
            own = rows[rows.element == element].set_index("sample_id")
            censored = own.censored.astype(bool).reindex(ids, fill_value=False).to_numpy(bool)
            measured = pd.to_numeric(own.value_ppm, errors="coerce").reindex(ids).to_numpy(float)
            data[f"{element}_ppm"] = np.where(censored, np.nan, measured)
            data[f"{element}_below_detection"] = censored.astype(float)
        run = getattr(population, "run_id", None)
        yield _Element(
            "points",
            f"{population.name}: {population.method} samples",
            f"The {population.method} samples of {population.name}"
            + (f", run {run}" if run else "")
            + ", each on the view's terrain as the view stands it. <element>_ppm is the "
            "reported concentration in ppm, empty below detection, where "
            "<element>_below_detection is 1.",
            np.c_[e[keep], n[keep], ground[keep]],
            data=data,
        )


def _drillholes(holes: Sequence[dict]) -> Iterator[_Element]:
    """Every hole's trace as the view draws it, in steps of ``TRACE_STEP_M`` down the hole."""

    from mining_pipeline.core.drilling.interval_logs import hole_positions

    vertices, segments = [], []
    data: dict[str, list] = {"hole_id": [], "kind": [], "from_m": [], "to_m": []}
    count = 0
    for hole in holes:
        depth = optional_finite(hole.get("depth_m"))
        if depth is None or depth <= 0:
            continue
        steps = max(1, math.ceil(depth / TRACE_STEP_M))
        depths = depth * np.arange(steps + 1) / steps
        points = hole_positions(hole, depths.tolist())
        if points is None:
            continue
        vertices.append(np.asarray(points, float))
        segments.append(count + np.c_[np.arange(steps), np.arange(1, steps + 1)])
        count += steps + 1
        data["hole_id"] += [str(hole["id"])] * steps
        data["kind"] += [str(hole.get("kind") or "current")] * steps
        data["from_m"] += depths[:-1].tolist()
        data["to_m"] += depths[1:].tolist()
    collars = [hole for hole in holes if hole.get("collar_only")]
    if collars:
        yield _Element(
            "points",
            "Historical collars without a recorded depth",
            "The collars of historical holes located on their maps whose depth was never "
            "recorded: each where the view marks it, on the view's terrain; no trace is known.",
            np.array([[hole["e"], hole["n"], hole["z"]] for hole in collars], float),
            data={"hole_id": [str(hole["id"]) for hole in collars]},
        )
    if not vertices:
        return
    yield _Element(
        "lines",
        "Drillholes",
        "Each hole's trace as the view draws it: the minimum-curvature path through its surveys "
        f"from its collar, in {TRACE_STEP_M:g} m steps; from_m and to_m are depths along the "
        "hole. kind is current (the drillhole database), historical (placed by its drilling "
        "specification) or proposed (designed by a drill calculation, on its straight planned "
        "path; not drilled).",
        np.vstack(vertices),
        np.vstack(segments),
        data={
            "hole_id": data["hole_id"],
            "kind": data["kind"],
            "from_m": np.asarray(data["from_m"], float),
            "to_m": np.asarray(data["to_m"], float),
        },
        subtype="borehole",
    )


def _outlines(scene: dict, drape: Terrain) -> Iterator[_Element]:
    """The licence boundary, every outline layer (areas, IP lines, candidate areas), the
    proposed trenches' lines and the centre-lines of the trenches the view cuts into the ground,
    draped on the
    view's terrain, each piece with its label and class. A layer the page lists once per area
    under one name is one element, as it is one kind of outline."""

    layers: dict[str, tuple[str, list, dict[str, str]]] = {}
    if scene.get("boundary"):
        layers["Licence boundary"] = ("The licence boundary", list(scene["boundary"]), {})
    for overlay in scene.get("overlays") or []:
        name = str(overlay.get("name") or "Outlines")
        _, rings, classes = layers.setdefault(name, (str(overlay.get("title") or name), [], {}))
        rings += overlay.get("rings") or []
        for item in overlay.get("classes") or []:
            classes.setdefault(str(item.get("key")), str(item.get("label") or item.get("key")))
    # A trench the view cuts into the ground is a channel, not an outline: its centre-line is
    # written here, labelled by its id and classed dug or historical; a proposed trench's line,
    # end to end as designed, joins the proposed trenches.
    for record in scene.get("textured") or []:
        trench = record.get("trench") or {}
        if trench.get("proposed") and trench.get("line"):
            _, rings, _ = layers.setdefault("Proposed trenches", ("Proposed trenches", [], {}))
            run = str((trench.get("proposed") or {}).get("run") or "")
            rings.append({"pts": trench["line"], "label": trench.get("id"), "cls": run})
            continue
        line = (trench.get("footprint") or {}).get("line")
        if line and not trench.get("one_chainage"):
            kind = "historical" if trench.get("historical") else "dug"
            _, rings, _ = layers.setdefault(
                "Trench centre-lines", ("Trench centre-lines, dug and historical", [], {})
            )
            rings.append({"pts": line, "label": trench.get("id"), "cls": kind})
    for name, (title, rings, classes) in layers.items():
        vertices, segments, labels, kinds = [], [], [], []
        count = 0
        for ring in rings:
            record = ring if isinstance(ring, dict) else {"pts": ring}
            points = np.asarray(record.get("pts") or [], float)
            if points.ndim != 2 or len(points) < 2:
                continue
            steps = len(points) - 1
            vertices.append(np.c_[points[:, :2], drape(points[:, 0], points[:, 1])])
            segments.append(count + np.c_[np.arange(steps), np.arange(1, steps + 1)])
            count += len(points)
            labels += [str(record.get("label") or record.get("title") or "")] * steps
            cls = str(record.get("cls") or "")
            kinds += [classes.get(cls, cls)] * steps
        if vertices:
            yield _Element(
                "lines",
                name,
                f"{title}, as the view draws it on its terrain.",
                np.vstack(vertices),
                np.vstack(segments),
                data={"label": labels, "class": kinds},
            )
