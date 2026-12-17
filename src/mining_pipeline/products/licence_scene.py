"""The sealed runs of a licence in one offline 3-D view, coloured as the 2-D packages colour them.

The view computes nothing of its runs but the shells of a magnetics scope whose run kept its
models and drew none (:func:`model_shells`). Its ground is the packages' terrain raster drawn as grey shaded
relief, with one image at a time laid on it: the satellite natural colour where a satellite run
is given (:func:`ground_picture`), a picture of the ground, or a magnetic grid of the magnetics
runs in the magnetics package's colours (:func:`magnetic_pictures`), data; the page lights either
by the relief. The magnetic and IP shells are drawn as their models' own cells
at the levels their runs wrote. A 2.5-D IP section hangs below its line as the IP package draws
it: chargeability and resistivity interpolated between the model's cell centres, in full colour,
with the package's depth of investigation line and chargeable contour, re-hung from the
inversion's surface onto the view's terrain.
Soil and pXRF samples sit on the ground on their population's own stretch, as the geochemistry
package colours them. The drill holes carry their database logs, the logged alteration
assemblages and, where a model check is given, the intervals it read. Historical holes stand where
their area's drilling specification places them, with its logged classes and register analyses,
or, where a register of record is declared, where the drill specification its placement names
places them, with the register's descriptions classed into rock units; a hole located but never
given a depth stands as its collar only (``products.historical_holes``). Historical trenches lie
on the ground with their logged zones along them.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import finite_float, optional_finite
from mining_pipeline.core.sensitivity_doi import MAGNETIC_DOI_THRESHOLD
from mining_pipeline.products import color_ramps
from mining_pipeline.products.map_sheets import plain_number
from mining_pipeline.products.scene_compose import png_data_uri, textured_mesh
from mining_pipeline.products.scene_models import CLASS_QUANTITIES, MODEL_VOLUMES

__all__ = [
    "AREA_OUTLINE_COLOUR",
    "AREA_OUTLINE_STYLE",
    "GROUND_OPACITY_OVER_SOLIDS",
    "GROUND_PICTURE_SIDE",
    "MODEL_CHECK_TABLE",
    "LICENCE_WIDE_GROUND",
    "area_overlay",
    "assemblage_channels",
    "geochemistry_layers",
    "ground_picture",
    "MAGNETIC_PICTURES",
    "magnetic_pictures",
    "layer_area",
    "licence_wide",
    "licence_wide_ground",
    "line_overlay",
    "magnetic_levels",
    "magnetic_models",
    "model_check_channels",
    "name_scopes",
    "name_fits",
    "open_shells",
    "outline_overlay",
    "scope_heading",
    "section_layers",
]

#: Mesh columns a hung section is drawn with; its image keeps the IP package's display grid.
SECTION_COLUMNS = 240
#: How far a line drawn on a hung section (its depth of investigation, its chargeable contour)
#: may lie from the package's line, in the section's plane: its corners are thinned to within
#: LINE_SIMPLIFY_M of it and rounded to the centimetre (at most 0.9 cm more), as the corners of
#: the view's meshes are kept within 2.5 cm of where they were computed.
LINE_TOLERANCE_M = 0.025
LINE_SIMPLIFY_M = 0.015
#: What a hung section shows where its model does not reach, which the IP package hatches.
UNMODELLED_WORDS = "Ground holding no model is left clear (the IP package hatches it)."
#: The depths a hung section's frame is ticked at down both its ends, in metres below the ground.
CURTAIN_TICK_M = 50.0
#: Display size of a sample point, and of one above its population's fence.
POINT_RADIUS_M = 12.0
FENCE_RADIUS_M = 22.0
#: Colours of a sample layer's strip; the strip's first swatch is the below-detection grey.
STRIP = 64
BELOW_DETECTION_RGB = (190, 190, 190)
#: The table a ``drilling.model-check`` run writes, one row per interval it read.
MODEL_CHECK_TABLE = "Model_Check_Intersections.csv"
VERDICT_LABELS = {
    "explained": "explained by the log",
    "not_explained": "not explained by the log",
    "not_logged": "not logged",
}


def legend_record(
    palette: str,
    *,
    minimum: float,
    maximum: float,
    units: str,
    normalization: str,
    note: str = "",
    colours: list[str] | None = None,
) -> dict[str, Any]:
    """The page's legend record of one palette: nine swatches unless ``colours`` are given, the
    limits and normalization, and the versions ``ColorScale.as_dict`` records (``version`` the
    colour standard, ``palette_version`` the palette library's)."""

    return {
        "palette": color_ramps.PALETTE_NAMES[palette],
        "version": color_ramps.STYLE_VERSION,
        "palette_version": color_ramps.PALETTE_VERSION,
        "colours": colours
        or [
            "#{:02x}{:02x}{:02x}".format(*(round(channel * 255) for channel in rgb))
            for rgb in color_ramps.sample_colours(palette, 9)
        ],
        "minimum": float(minimum),
        "maximum": float(maximum),
        "units": units,
        "normalization": normalization,
        "note": note,
    }


def legend(scale: color_ramps.ColorScale, *, note: str = "") -> dict[str, Any]:
    """The page's legend record of a colour scale: its swatches, limits and normalization."""

    return legend_record(
        scale.palette,
        minimum=scale.minimum,
        maximum=scale.maximum,
        units=scale.unit,
        normalization=scale.normalization,
        note=note,
    )


#: The share of an area's ground a geophysical grid's drawn cells must cover for the grid to be
#: that area's: more than half of it, so a survey is its area's when it measured most of it.
AREA_COVER = 0.5
#: The folder, beside a run's scopes under the view's ``Model_Shells/<run>``, holding the shells
#: the view contours at the levels it declares that the run does not record.
VIEW_LEVELS = "view_levels"
#: The components of the magnetisation vector an MVI model records, east, north and up, which
#: give each part of an amplitude shell its mean direction as the run's own call gives it.
VECTOR_FIELDS = ("magnetization_x_si", "magnetization_y_si", "magnetization_z_si")


def model_shells(
    scope_dir: Path, output_dir: Path, terrain, epsg: int, *, levels_si: Sequence[float] = ()
) -> list[dict]:
    """The shells of a scope whose run kept its models but drew no bodies, contoured by the body
    code the run itself uses (``bodies.write_scope_bodies``) with what the scope's metadata
    records: its display sensitivity cutoff, absolute levels, core depth, DOI threshold, inducing
    field, fit and DOI support, and the ground the run drew its products within (its block's
    survey coverage, or an area's own ground: :func:`_scope_footprint`), which also sets the
    sensitivity floor, so a shell carries the same qualification and keeps to the same ground it
    would have had the run drawn it. The cells its fits held at a bound are left out as the run
    leaves them out, read from the fields the models mark them in (``model_quality.HELD_FIELDS``),
    and an MVI model's magnetisation components give each part of its amplitude shells its mean
    direction (:data:`VECTOR_FIELDS`). The surfaces are display geometry written beside the
    view; the sealed run is not touched.

    The depth-of-investigation threshold is the one the run records
    (``model_support.recorded_doi_threshold``), and for a run that records none the magnetic
    definition every reader of such a record takes (``sensitivity_doi.MAGNETIC_DOI_THRESHOLD``).

    Only fixed levels are contoured, since the view lists no percentile shell of a magnetic
    model (``magnetic_levels``). The levels the metadata records are contoured as the run would
    have contoured them, into ``output_dir/<scope>``; any of ``levels_si`` the run does not record
    are contoured apart, into ``output_dir/VIEW_LEVELS/<scope>``, so a run's shells are never
    ranked or recorded beside levels it never drew. Every shell records that the view contoured
    it (``contoured_by``) and whose level it is (``level_of``, ``run`` or ``view``)."""

    import pyvista as pv

    from mining_pipeline.core.body_model_support import body_model_support
    from mining_pipeline.core.ip.model_support import recorded_doi_threshold
    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.core.magnetics.model_quality import (
        HELD_FIELDS,
        held_cells,
        magnetic_doi_basis,
    )

    scope_dir = Path(scope_dir)
    scope = scope_dir.name
    metadata = bodies.scope_metadata(scope_dir)
    quantities, sensitivity, doi, held = {}, {}, {}, {}
    centres = widths = vectors = None
    for quantity, stem, field in MODEL_VOLUMES:
        path = scope_dir / f"{scope}_{stem}_v01.vtu"
        if not path.is_file():
            continue
        mesh = pv.read(path)
        if field not in mesh.cell_data:
            continue
        values = np.asarray(mesh.cell_data[field], float)
        active = np.isfinite(values)
        here = np.asarray(mesh.cell_centers().points, float)[active]
        if centres is not None and (len(here) != len(centres) or not np.allclose(here, centres)):
            continue
        volumes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
        size = np.cbrt(np.abs(np.asarray(volumes.cell_data["Volume"], float)))[active]
        centres, widths = here, np.repeat(size[:, None], 3, axis=1)
        quantities[quantity] = values[active]
        marked = held_cells(dict(mesh.cell_data.items()), field)
        if marked is not None:
            held[quantity] = (HELD_FIELDS[field], marked[active])
        if "sensitivity" in mesh.cell_data:
            sensitivity[quantity] = np.asarray(mesh.cell_data["sensitivity"], float)[active]
        for name in ("sensitivity_doi_index", "doi_index"):
            if name in mesh.cell_data:
                doi[quantity] = np.asarray(mesh.cell_data[name], float)[active]
                break
        if quantity == "mvi_amplitude" and set(VECTOR_FIELDS) <= set(mesh.cell_data):
            vectors = np.column_stack(
                [np.asarray(mesh.cell_data[name], float)[active] for name in VECTOR_FIELDS]
            )
    if not quantities or centres is None or widths is None:
        return []
    threshold = recorded_doi_threshold(metadata)
    threshold = MAGNETIC_DOI_THRESHOLD if threshold is None else threshold
    cutoff = (metadata.get("display_cutoff") or {}).get("min_sensitivity_percentile")
    field = metadata.get("inducing_field") or {}
    inducing = (
        (
            float(field["amplitude_nt"]),
            float(field["inclination_deg"]),
            float(field["declination_deg"]),
        )
        if {"amplitude_nt", "inclination_deg", "declination_deg"} <= set(field)
        else None
    )
    footprint, basis = _scope_footprint(scope_dir, scope)
    recorded = sorted({float(level) for level in metadata.get("body_absolute_levels_si") or ()})
    added = sorted(
        {
            float(level)
            for level in levels_si
            if not any(math.isclose(float(level), run, rel_tol=1e-6) for run in recorded)
        }
    )
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    models = {
        quantity: scope_dir / f"{scope}_{stem}_v01.vtu"
        for quantity, stem, _ in MODEL_VOLUMES
        if quantity in quantities
    }
    shells: list[dict] = []
    for levels, target, level_of in (
        (recorded, Path(output_dir) / scope, "run"),
        (added, Path(output_dir) / VIEW_LEVELS / scope, "view"),
    ):
        if not levels:
            continue
        bodies.write_scope_bodies(
            centres=centres,
            widths=widths,
            quantities=quantities,
            output_dir=target,
            scope=scope,
            cell=float(np.median(widths.min(axis=1))),
            epsg=epsg,
            terrain_of=terrain,
            max_depth_m=metadata.get("depth_core_m"),
            sensitivity=sensitivity or None,
            min_sensitivity_percentile=cutoff,
            levels=(),
            absolute_levels_si=levels,
            doi_index=doi or None,
            doi_threshold=threshold,
            doi_basis={
                quantity: magnetic_doi_basis(
                    metadata, "scalar" if quantity == "susceptibility" else "mvi"
                )
                for quantity in doi
            },
            model_support={
                quantity: body_model_support(metadata, quantity) for quantity in quantities
            },
            vector_components=vectors,
            inducing_field=inducing,
            footprint_geometry=footprint,
            footprint_basis=basis,
            held_at_bound=held,
        )
        for shell in bodies.load_bodies(target):
            model = models.get(str(shell.get("quantity")))
            if model is not None and not shell.get("authoritative_vtu"):
                shell["authoritative_vtu"] = {"path": str(model), "sha256": sha256_file(model)}
            shells.append({**shell, "contoured_by": "view", "level_of": level_of})
    return shells


def name_fits(shells: Sequence[dict], run: Path) -> None:
    """Give each chargeability shell of a joint 3-D IP model with more than one chargeability
    fit the lines of its fit (``scope_lines``), so the page tells the fits apart under one area:
    each fit's lines measured chargeability over their own decay window, and its shells are
    drawn at its own levels."""

    from mining_pipeline.core.ip.contracts import IP3D_SCOPE, chargeability_views

    path = Path(run) / "inversion" / IP3D_SCOPE / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    if not path.is_file():
        return
    views = chargeability_views(json.loads(path.read_text(encoding="utf-8")))
    if len(views) < 2:
        return
    lines = {
        str(view["chargeability_scope"]): ", ".join(
            str(line["line_id"]) for line in view["lines"] if line.get("chargeability_inverted")
        )
        for view in views
    }
    for shell in shells:
        scope = str(shell.get("scope") or "").rpartition(": ")[2]
        if scope in lines:
            shell["scope_lines"] = lines[scope]


def name_scopes(shells: Sequence[dict], areas: Sequence[tuple[str, Any]]) -> None:
    """Name each inversion by the area nearest its shells' centre, or as licence-wide where its
    footprint covers every area (:func:`licence_wide`), and the survey it inverted, so the page
    can head a run's shells with words rather than its run and block identifiers."""

    from shapely import wkt

    groups: dict[str, list[dict]] = {}
    for shell in shells:
        groups.setdefault(str(shell.get("scope") or ""), []).append(shell)
    for scope, group in groups.items():
        centres = [
            (easting, northing)
            for shell in group
            if (easting := optional_finite(shell.get("centroid_easting_m"))) is not None
            and (northing := optional_finite(shell.get("centroid_northing_m"))) is not None
        ]
        outline = next(
            (shell["footprint_wkt"] for shell in group if shell.get("footprint_wkt")), None
        )
        heading = scope_heading(
            scope,
            str(group[0].get("quantity") or ""),
            centres,
            areas,
            footprint=None if outline is None else wkt.loads(outline),
        )
        for shell in group:
            shell.update(heading)


def licence_wide(footprint, areas: Sequence[tuple[str, Any]]) -> bool:
    """Whether an inversion whose ``footprint`` this is models the licence rather than one of its
    areas: the view has at least two areas and the footprint covers more than ``AREA_COVER`` of
    the ground of every one of them. An area is judged by its own ground, not by the model's: a
    licence-wide model holds little of its ground in any one area yet covers every area. A model
    of a block or an area covers one area, or some, and is that area's or the nearest one's."""

    outlines = [
        outline
        for _, outline in areas
        if outline is not None and not outline.is_empty and outline.area > 0
    ]
    if footprint is None or footprint.is_empty or len(outlines) < 2:
        return False
    return all(
        footprint.intersection(outline).area > AREA_COVER * outline.area for outline in outlines
    )


#: How a licence-wide magnetic model is drawn beside the view's area models
#: (:func:`licence_wide_ground`), recorded on each of its shells as ``drawn_within_basis``.
LICENCE_WIDE_GROUND = (
    "A licence-wide model: drawn wherever it was inverted except in the ground the view's area "
    "models cover, which show that ground at their own detail, so the two are never drawn over "
    "each other (the owner's decision of 4 December 2026)."
)


def licence_wide_ground(shells: Sequence[dict]) -> None:
    """Bound the shells of each licence-wide magnetic model (``licence_wide``, given by
    :func:`name_scopes`) to its footprint less the ground the view's other magnetic models
    cover (``drawn_within_wkt``, with ``drawn_within_basis``), so the page opens with it shown
    over the whole licence, beyond the areas too, and leaves it out only where an area's own
    model shows the ground (the owner's decision of 4 December 2026). The cells of its shells and
    certainty shells are drawn within that ground (``scene_solids.shell_cells``); the run's
    shells and footprint stay as they are. A view with no other
    magnetic model leaves the licence-wide one whole."""

    from shapely import wkt
    from shapely.ops import unary_union

    magnetic = [
        shell
        for shell in shells
        if _shell_kind(shell)[0] in MAGNETIC_QUANTITIES and shell.get("footprint_wkt")
    ]
    covered = {shell["footprint_wkt"] for shell in magnetic if not shell.get("licence_wide")}
    if not covered:
        return
    areas = unary_union([wkt.loads(outline) for outline in covered])
    ground: dict[str, str] = {}
    for shell in magnetic:
        if not shell.get("licence_wide"):
            continue
        outline = shell["footprint_wkt"]
        if outline not in ground:
            ground[outline] = wkt.loads(outline).difference(areas).wkt
        shell["drawn_within_wkt"] = ground[outline]
        shell["drawn_within_basis"] = LICENCE_WIDE_GROUND


#: The magnetic quantities whose shells the view lists only at its declared levels.
MAGNETIC_QUANTITIES = ("susceptibility", "mvi_amplitude")


def open_shells(shells: Sequence[dict]) -> None:
    """Open the page with every model shell hidden, each one tick away under Geophysics: the
    shells of the view's runs, those the view contours itself and each shell's certain core and
    widest extent (``scene_certainty``), whatever their quantity, level, campaign or fit. This is
    the one place the licence view decides whether a shell is shown when its page opens.

    A shell is a run's model drawn at one of its levels. It is not an anomaly body and carries no
    deposit hypothesis, yet a reader who opened the view with the shells shown and clicked one at
    Tsagaan Del took it for an anomaly body without a hypothesis (the owner's decision of 14
    December 2026, where from 10 December each model's shells at and above its leading level
    opened shown). The anomaly bodies, the deposit-hypothesis bodies each drawn from a piece of a
    shell, open shown by their own rule (``scene_deposits.OPENING_RULE``)."""

    for shell in shells:
        shell["visible_default"] = False


def magnetic_levels(
    shells: Sequence[dict], magnetic: Sequence[Any], modelled: dict[str, dict[str, Any]]
) -> tuple[list[dict], list[dict]]:
    """Of each magnetic model's shells, those at the levels the view declares (``magnetic``, its
    ``magnetic_shells``: a quantity and a fixed level in SI), and every other shell; a magnetic
    shell at any other level, a percentile among them, is not listed in the view (it stays in its
    run, package and QGIS project). Fixed levels in SI read alike in every model, area and licence,
    where a percentile is relative to its own model.

    ``modelled`` names each magnetic inversion the view draws (its ``scope``) with the quantities
    it modelled and its heading (``scope_area``, ``scope_method``, ``run_id``). For each declared
    level of a modelled quantity the inversion has no shell at (a smooth model in a weakly
    magnetic area may not reach 0.01 SI), a note says so; nothing is drawn in its place."""

    kept, found, headings = [], set(), {}
    for shell in shells:
        # The heading its shells gave an inversion stands before the shells are narrowed.
        headings.setdefault(
            str(shell.get("scope") or ""),
            {
                key: shell[key]
                for key in ("scope_area", "scope_method", "licence_wide")
                if key in shell
            },
        )
        quantity = _shell_kind(shell)[0]
        if quantity not in MAGNETIC_QUANTITIES:
            kept.append(shell)
            continue
        declared = _declared_level(shell, magnetic)
        if declared is not None:
            kept.append(shell)
            found.add((str(shell.get("scope") or ""), quantity, float(declared.level_si)))
    absent = [
        {
            "scope": scope,
            "run_id": heading["run_id"],
            **{
                key: value
                for key, value in (headings.get(scope) or heading).items()
                if key in ("scope_area", "scope_method", "licence_wide")
            },
            "quantity": level.quantity,
            "level": float(level.level_si),
            "unit": "SI",
        }
        for scope, heading in modelled.items()
        for level in magnetic
        if level.quantity in heading["quantities"]
        and (scope, level.quantity, float(level.level_si)) not in found
    ]
    return kept, absent


def magnetic_models(
    run: Path, run_id: str, areas: Sequence[tuple[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Each inversion scope of a magnetics run (its ``scope`` as the view names its shells) with
    the quantities it modelled (``MODEL_VOLUMES``), its ``run_id`` and the heading its survey
    coverage gives it (``scope_heading``), which stands where none of its shells is drawn."""

    found = {}
    for scope_dir in sorted(path for path in (Path(run) / "inversion").glob("*") if path.is_dir()):
        scope = scope_dir.name
        quantities = {
            quantity
            for quantity, stem, _ in MODEL_VOLUMES
            if (scope_dir / f"{scope}_{stem}_v01.vtu").is_file()
        }
        if not quantities:
            continue
        footprint, _basis = _scope_footprint(scope_dir, scope)
        centres = (
            [footprint.centroid.coords[0]]
            if footprint is not None and not footprint.is_empty
            else []
        )
        found[f"{run_id}: {scope}"] = {
            "quantities": quantities,
            "run_id": run_id,
            **scope_heading(
                scope, next(iter(sorted(quantities))), centres, areas, footprint=footprint
            ),
        }
    return found


def _declared_level(shell: dict, magnetic: Sequence[Any]):
    """The view's declared magnetic level a shell is drawn at, or ``None``."""

    quantity, kind, _ = _shell_kind(shell)
    level = optional_finite(shell.get("level"))
    if kind != "absolute" or level is None:
        return None
    return next(
        (
            item
            for item in magnetic
            if item.quantity == quantity and math.isclose(level, item.level_si, rel_tol=1e-6)
        ),
        None,
    )


def scope_heading(
    scope: str, quantity: str, centres, areas: Sequence[tuple[str, Any]], *, footprint=None
) -> dict:
    """How the page heads an inversion: the area nearest its ``centres`` (easting, northing
    points), or licence-wide (``licence_wide``, no area) where its ``footprint`` covers every
    area (:func:`licence_wide`), and the survey or model it inverted, from its first
    ``quantity`` and its ``scope``."""

    from shapely.geometry import Point

    quantity = quantity.casefold()
    method = (
        "3-D IP"
        if quantity == "chargeability"
        else "3-D IP conductors"
        if quantity == "conductivity"
        else "3-D IP resistors"
        if quantity == "resistivity"
        else "3-D IP chargeable ground by resistivity"
        if quantity in CLASS_QUANTITIES
        else "ground magnetics"
        if "GROUND" in scope
        else "airborne magnetics"
        if "MAG_" in scope
        else "magnetics"
    )
    heading: dict[str, Any] = {"scope_method": method}
    centres = [tuple(point) for point in centres]
    if licence_wide(footprint, areas):
        heading["licence_wide"] = True
    elif centres and areas:
        centre = Point(np.mean(centres, axis=0))
        heading["scope_area"] = min(areas, key=lambda item: item[1].distance(centre))[0]
    return heading


#: The ground's opacity over the shells, sections, surfaces and holes beneath it when the page
#: opens, so they show through it; elsewhere the ground is opaque. The page's ground opacity
#: control, which opens at 1, scales it and the opacity of the rest of the ground alike.
GROUND_OPACITY_OVER_SOLIDS = 0.3
#: The areas' outlines in the view: a thin dashed black line without a casing, in every licence's
#: view (the owner's request of 9 December 2026, where they were dotted, the choice of 24
#: November), its dashes keeping their size on the screen; the packages' maps keep their own dark
#: green (``map_sheets.AREA_COLOUR``).
AREA_OUTLINE_COLOUR = "#000000"
AREA_OUTLINE_STYLE = "dashed"
#: The most pixels the satellite picture laid on the ground holds along a side: 2,048, the least
#: texture size WebGL 2 lets a device take (the least MAX_TEXTURE_SIZE of OpenGL ES 3.0), so every
#: device that draws the view draws the picture; 20.5 km of Sentinel-2's 10 m cells, more than
#: most views span. A longer view's picture is drawn on blocks of cells (``Background.picture``).
GROUND_PICTURE_SIDE = 2048
#: The legend line of the ground picture, which the page writes beside its name.
GROUND_PICTURE_NOTE = (
    "Sentinel-2 L2A surface reflectance, bands B4, B3 and B2, each shown from 0 to {maximum:g} "
    "with one sRGB gamma, so the colours stay natural. A picture of the ground, not data."
)


def ground_picture(run: Path, epsg: int, extent, *, within, shown: bool) -> dict | None:
    """The Sentinel-2 natural colour of the ``remote-sensing.process`` run ``run`` (its
    scientific folder) as the picture the view lays on its terrain: the scene clearest of cloud
    and shadow over ``within`` (the licence), the one the packages' backgrounds draw
    (``satellite_background.read_background``), over the view's ``extent`` (west, south, east,
    north) on the scene's own cells, neither faded nor shaded (``Background.picture``); shown when
    the page opens where ``shown``. ``None`` where the run holds no Sentinel-2 natural colour or
    its scene holds no value over the extent, and the ground is then the grey relief alone.

    It is a picture, not data (``ImageKind.PICTURE``, ``role`` ``optical_context``): the page
    draws it pixel by pixel, each pixel a block of its own colour, as it draws every image (the
    owner's decision of 11 December 2026), and lights it by the relief; nothing the view quotes is
    read from it."""

    from mining_pipeline.products.image_kinds import ImageKind
    from mining_pipeline.products.satellite_background import (
        NATURAL_COLOUR_MAXIMUM,
        read_background,
    )

    background = read_background(Path(run), within=within)
    if background is None:
        return None
    west, south, east, north = (float(value) for value in extent)
    drawn = background.picture((west, east, south, north), epsg, most_side=GROUND_PICTURE_SIDE)
    if drawn is None:
        return None
    image, box = drawn
    height, width = image.shape[:2]
    scene = background.scene
    return {
        "name": f"Sentinel-2 natural colour, {scene.acquired or scene.scene}",
        "category": "ground",
        "extent": [float(value) for value in box],
        "image": png_data_uri(image),
        "pixels": [int(width), int(height)],
        "cell_m": [(box[2] - box[0]) / width, (box[3] - box[1]) / height],
        "image_kind": ImageKind.PICTURE.value,
        "role": "optical_context",
        "run_id": background.run_id,
        "selection": scene.selection(),
        "attribution": background.attribution,
        "legend": {"note": GROUND_PICTURE_NOTE.format(maximum=NATURAL_COLOUR_MAXIMUM)},
        "visible_default": bool(shown),
    }


#: The magnetic grids the view offers as its ground picture, one at a time beside the satellite
#: picture and the grey relief, in this order (the owner's decision of 14 December 2026): the
#: residual total magnetic intensity, its reduction to the pole and the tilt derivative, those of
#: them the run gridded.
MAGNETIC_PICTURES = ("residual_tmi", "reduced_to_pole", "tilt_derivative")


def magnetic_pictures(runs: Sequence[Path], epsg: int, extent) -> tuple[list[dict], dict]:
    """The magnetic grids of :data:`MAGNETIC_PICTURES` the view may lay on its ground, over its
    picture of the ground, and what the view records of them.

    They are the licence field of the first of ``runs`` (``magnetics.process`` runs' scientific
    folders, in the order the view is given them) that gridded one, read as the magnetics
    package's licence sheets read it (``magnetic_fields.licence_grid``: the merged field, else
    the flown, else the walking survey's, a merged cell the run marked inferred left blank),
    coloured on the colour scale those sheets draw it on (``color_ramps.colourize`` over
    ``magnetic_grids.scale``) and cut to the view's ``extent`` (west, south, east, north) and the
    cells holding a value, one pixel a cell. A grid longer than :data:`GROUND_PICTURE_SIDE` cells
    a side is drawn every k-th cell, never blended, and says so. Each is data
    (``ImageKind.SURFACE``, role ``derived``: gridded from the readings or computed from that
    grid), which the page draws pixel by pixel as it draws every image, each at its own opacity;
    the page decides which it shows at opening (``GRID_OPENING`` in scene_page.ts, so a view drawn
    again by ``interpretation.scene-reissue`` opens as a new one does); its
    legend is that scale and its ``notes`` those its sheet gives it: where the grid was predicted
    and how it meets that surface, the inferred cells left blank and the reduction to the pole's
    inclination and assumption.

    The facts name the run drawn, its field and each grid drawn, and the other runs that gridded
    a field, which the view does not draw; none where no run gridded one. A folder holding no
    campaign manifest (a run that only inverted) has no grid to draw."""

    from mining_pipeline.core.magnetics.interpretation import grid_product
    from mining_pipeline.products.image_kinds import ImageKind
    from mining_pipeline.products.magnetic_fields import licence_grid, licence_scope
    from mining_pipeline.products.magnetics_run import read_run

    gridded = [
        run
        for run in (read_run(Path(folder), epsg) for folder in runs if _holds_manifest(folder))
        if licence_scope(run) is not None
    ]
    if not gridded:
        return [], {}
    drawn, scope = gridded[0], licence_scope(gridded[0])
    pictures = []
    for name in (name for name in MAGNETIC_PICTURES if name in drawn.grids[str(scope)]):
        field = licence_grid(drawn, name, scope)
        cut = _cut(field.values, field.transform, extent)
        if cut is None:
            continue
        values, box, step = cut
        height, width = values.shape
        product = grid_product(name)
        thinned = (
            f"The grid is {field.values.shape[1]:,} by {field.values.shape[0]:,} cells; the view "
            f"draws every {step}th cell of it, never blended."
            if step > 1
            else ""
        )
        pictures.append(
            {
                "name": f"{product.title} ({product.unit})",
                "category": "ground",
                "extent": [float(value) for value in box],
                "image": png_data_uri(color_ramps.colourize(values, field.scale)),
                "pixels": [int(width), int(height)],
                "cell_m": [(box[2] - box[0]) / width, (box[3] - box[1]) / height],
                "image_kind": ImageKind.SURFACE.value,
                "role": "derived",
                "run_id": drawn.run_id,
                "quantity": name,
                "survey": field.survey,
                "grid": field.path.name,
                "legend": legend(field.scale),
                "notes": [note for note in (*field.notes, thinned) if note],
            }
        )
    facts = {
        "run_id": drawn.run_id,
        "field": scope,
        "survey": pictures[0]["survey"] if pictures else None,
        "grids": {picture["quantity"]: picture["grid"] for picture in pictures},
        "not_drawn": [run.run_id for run in gridded[1:]],
    }
    return pictures, facts


def _holds_manifest(folder) -> bool:
    from mining_pipeline.products.magnetics_run import MANIFEST_SUFFIX

    return any(Path(folder).glob(f"*{MANIFEST_SUFFIX}"))


def _cut(values: np.ndarray, transform, extent) -> tuple[np.ndarray, tuple, int] | None:
    """The cells of a north-up grid inside ``extent`` (west, south, east, north) cut to those
    holding a value, every k-th cell where more than :data:`GROUND_PICTURE_SIDE` lie along a
    side, their extent (west, south, east, north) and k; ``None`` where none holds a value."""

    west, south, east, north = (float(value) for value in extent)
    left_edge, top_edge = ~transform * (west, north)
    right_edge, bottom_edge = ~transform * (east, south)
    rows, columns = values.shape
    inside = np.full(values.shape, False)
    inside[
        max(0, math.floor(top_edge)) : min(rows, math.ceil(bottom_edge)),
        max(0, math.floor(left_edge)) : min(columns, math.ceil(right_edge)),
    ] = True
    held = np.isfinite(values) & inside
    if not held.any():
        return None
    found_rows, found_columns = np.flatnonzero(held.any(axis=1)), np.flatnonzero(held.any(axis=0))
    top, left = int(found_rows[0]), int(found_columns[0])
    span = max(int(found_rows[-1]) + 1 - top, int(found_columns[-1]) + 1 - left)
    step = math.ceil(span / GROUND_PICTURE_SIDE)
    cut = values[top : int(found_rows[-1]) + 1 : step, left : int(found_columns[-1]) + 1 : step]
    bottom, right = top + cut.shape[0] * step, left + cut.shape[1] * step
    box = (
        transform.c + left * transform.a,
        transform.f + bottom * transform.e,
        transform.c + right * transform.a,
        transform.f + top * transform.e,
    )
    return cut, box, step


def _shell_kind(shell: dict) -> tuple[str, str, float | None]:
    return (
        str(shell.get("quantity") or "").casefold(),
        str(shell.get("level_kind") or "percentile"),
        finite_float(shell.get("percentile")),
    )


#: Where the footprint of an area's scope comes from when its run did not record it: the cells
#: the run judged the area by, within the survey coverage.
CORE_FOOTPRINT = (
    "the declared inversion area, where its survey covers it, as the cells the run judged its "
    "model over (in_core)"
)
#: A scope of an area whose run records neither its footprint nor the cells it judged the area by.
UNRECORDED_AREA_FOOTPRINT = (
    "the run's whole survey coverage: the run records neither its area's footprint nor the "
    "cells it judged the area by"
)


def _scope_footprint(scope_dir: Path, scope: str) -> tuple[Any, str | None]:
    """The ground a scope's run drew its products within and where that came from, or
    ``(None, None)``.

    A run records it beside the scope's models (``footprint_wkt``, ``footprint_basis`` of the
    inversion metadata). Of a run written before then it is read from what the run did record.
    A scope named after a survey block (``block_MAG_B03``) takes that block's coverage. A run of
    one area inverts one scope named after the area (``block_GROUND_Sant``, ``block_Khargant``),
    while its campaign data name the survey blocks it read (``GROUND-B01``, ``MAG-B01``), so no
    block matches. The run fitted the readings within the area's margin
    (``inversion_area.margin_m``) but judged the model, its depth of investigation and its
    sensitivity floor over the area alone, where the survey covers it, and marked those cells
    ``in_core``: the margin's readings are there so that what lies beyond the area does not
    leak into its edge, and the model under the margin is the area's padding, not a model of the
    margin. So that scope takes the outline of its core cells within the survey coverage
    (:data:`CORE_FOOTPRINT`). A lone scope that inverted the run's whole survey, a licence's
    model, takes the whole coverage. A run of several scopes gets no such fallback, since its
    whole coverage is not any one scope's. The footprint places a model the view draws no shell
    of under its area (``magnetic_models``) and bounds the shells the view contours again from a
    scope's models (``model_shells``), as the run bounds its own."""

    import pyogrio
    from shapely import wkt

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.core.magnetics.inversion_scopes import SURVEY_FOOTPRINT

    metadata = bodies.scope_metadata(scope_dir)
    if metadata.get("footprint_wkt"):
        return wkt.loads(metadata["footprint_wkt"]), metadata.get("footprint_basis")
    inverted = scope_dir.parent.name == "inversion"
    run = scope_dir.parents[1] if inverted else scope_dir.parent
    block = scope.removeprefix("block_").replace("_", "-")
    alone = inverted and [path for path in scope_dir.parent.iterdir() if path.is_dir()] == [
        scope_dir
    ]
    whole = []
    for data in sorted(run.glob("*_Magnetic_Campaign_Data_v01.gpkg")):
        held = {str(name) for name, _ in pyogrio.list_layers(data)}
        for layer in ("survey_coverage", "ground_magnetic_coverage"):
            if layer not in held:
                continue
            coverage = pyogrio.read_dataframe(data, layer=layer)
            if "block_id" not in coverage:
                continue
            own = coverage[coverage.block_id.astype(str) == block]
            if len(own):
                return own.geometry.union_all(), SURVEY_FOOTPRINT
            whole.append(coverage.geometry.union_all())
    if not (alone and whole):
        return None, None
    from shapely.ops import unary_union

    covered = unary_union(whole)
    if not metadata.get("inversion_area"):
        return covered, SURVEY_FOOTPRINT
    core = _core_outline(scope_dir, scope)
    if core is None:
        return covered, UNRECORDED_AREA_FOOTPRINT
    return core.intersection(covered), CORE_FOOTPRINT


def _core_outline(scope_dir: Path, scope: str):
    """The plan outline of the smallest cells a scope's model marks in its core (``in_core``),
    or ``None`` where no model of the scope marks any. Its smallest cells are the ones the run
    resolved the ground under the survey with, so their columns are the run's footprint to
    within half a cell; a larger, deeper cell would reach out past it by half its own width."""

    import pyvista as pv

    from mining_pipeline.core.interpretation.body_inventory import plan_footprint
    from mining_pipeline.core.magnetics.model_quality import IN_CORE

    for _quantity, stem, _field in MODEL_VOLUMES:
        path = scope_dir / f"{scope}_{stem}_v01.vtu"
        if not path.is_file():
            continue
        mesh = pv.read(path)
        if IN_CORE not in mesh.cell_data:
            continue
        core = np.asarray(mesh.cell_data[IN_CORE], float) > 0.5
        if not core.any():
            return None
        volumes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
        sizes = np.cbrt(np.abs(np.asarray(volumes.cell_data["Volume"], float)))[core]
        centres = np.asarray(mesh.cell_centers().points, float)[core]
        smallest = sizes <= sizes.min() * (1.0 + 1e-6)
        return plan_footprint(centres[smallest], float(sizes.min()))
    return None


def section_layers(line, section, terrain, *, visible: bool) -> list[dict]:
    """A 2.5-D section hung below its line as two textured curtains, chargeability and
    resistivity, drawn as the IP package draws the line's page (the owner's decision of 14
    December 2026, where the view had drawn each model cell as a flat block since 9 December).

    Each pixel of a curtain's image is a pixel of the package's own drawing of the line on its
    2.5 m display grid (``section``, ``ip_section_display.line_section``): interpolated between
    the model's cell centres, resistivity in log10, each column's uppermost cell drawn up to the
    ground, in full colour above and below the depth of investigation alike. Ground holding no
    model is left clear where the package hatches it, since a hatch hung in the ground would read
    as a wall. The page draws the image pixel by pixel close up, as it draws every image. It is
    coloured on the fixed scale the view's shells of its quantity are coloured on
    (``color_ramps.shell_scale_rgba``), so a section and a shell of one colour hold the same
    value; its ``stretch_image`` is the same drawing on the line's own 2nd-98th percentile
    stretch in full colour, as the IP packages colour it, which the page draws instead while the
    reader asks for each section's own stretch (``stretch_legend`` its legend).

    The package's depth of investigation line (``section.doi``) and, on the chargeability
    curtain, its dashed contour at the run's chargeable threshold (``section_panel.contour_lines``,
    only where the package draws one) are lines on the curtain (``doi_paths``,
    ``threshold_paths``), which the page draws at one width on the screen at any distance, each
    within :data:`LINE_TOLERANCE_M` of the package's line in the section's plane.

    The curtain is cut as the package cuts a line's page (``ip_section_display.doi_window``):
    from above the section's highest ground down to ``DEPTH_MARGIN`` of that range below its
    deepest depth of investigation. It hangs from ``terrain``, the ground the page draws
    (``scene_grid.drawn_ground``): each column of the drawing, with the lines on it, is raised by
    that ground less the inversion's surface there, so the section's top meets the drawn ground
    where the package clips its drawing at the ground line, and every depth below the inversion's
    surface stays the same depth below the drawn ground.

    The two curtains hang in the same place, so only the chargeability one opens shown (where
    ``visible``); the resistivity one is context and opens hidden, one tick away (the owner's
    decision of 10 December 2026).
    """

    import shapely

    from mining_pipeline.products import section_panel
    from mining_pipeline.products.ip_section_display import (
        BELOW_DOI_WORDS,
        CONTOUR_WORDS,
        DISPLAY_STEP_M,
        DOI_RULE_WORDS,
        INTERPOLATED_WORDS,
        crop,
        doi_window,
    )

    section = crop(section, *doi_window(section))
    x, z = np.asarray(section.x, float), np.asarray(section.z, float)
    ground = np.asarray(section.ground, float)
    drawn = np.zeros(len(z), bool)
    for field in section.fields.values():
        drawn |= np.isfinite(np.asarray(field, float)).any(axis=1)
    # The image runs from the window's foot up to the highest row the drawing holds: every row
    # above it lies above the ground.
    rows = int(np.flatnonzero(drawn).max()) + 1 if drawn.any() else len(z)
    high, low = float(z[rows - 1]) + DISPLAY_STEP_M / 2, float(z[0]) - DISPLAY_STEP_M / 2
    stations = line.stations.station_m.to_numpy(float)
    eastings = np.interp(x, stations, line.stations.easting.to_numpy(float))
    northings = np.interp(x, stations, line.stations.northing.to_numpy(float))
    picked = np.unique(np.linspace(0, len(x) - 1, min(SECTION_COLUMNS, len(x))).round().astype(int))
    top = np.asarray(terrain(eastings[picked], northings[picked]), float)
    top = np.where(np.isfinite(top), top, ground[picked])
    # How far the view's terrain stands above the inversion's surface at each column picked.
    lift = top - ground[picked]
    points = np.empty((2 * len(picked), 3))
    points[0::2] = np.c_[eastings[picked], northings[picked], top]
    points[1::2] = np.c_[eastings[picked], northings[picked], low + lift]
    # The image's rows run down from ``high`` to ``low``; its top edge is cut at each column's
    # ground.
    u = (picked + 0.5) / len(x)
    uv = np.empty((2 * len(picked), 2))
    uv[0::2] = np.c_[u, (high - ground[picked]) / (high - low)]
    uv[1::2] = np.c_[u, np.ones(len(picked))]
    k = np.arange(len(picked) - 1) * 2
    faces = np.r_[np.c_[k, k + 1, k + 2], np.c_[k + 1, k + 3, k + 2]]

    def hung(lines) -> list[list[list[float]]]:
        """Lines of (along, elevation) in the section hung on the curtain as its image is."""

        out = []
        for drawn_line in lines:
            along, elevation = np.asarray(drawn_line, float).T
            raised = elevation + np.interp(along, x[picked], lift)
            kept = np.asarray(
                shapely.LineString(np.c_[along, raised]).simplify(LINE_SIMPLIFY_M).coords, float
            )
            placed = np.c_[
                np.interp(kept[:, 0], x[picked], eastings[picked]),
                np.interp(kept[:, 0], x[picked], northings[picked]),
                kept[:, 1],
            ]
            out.append(np.round(placed, 2).tolist())
        return out

    def runs(values) -> list[np.ndarray]:
        """A line along the display grid's columns as its unbroken runs of (along, elevation)."""

        finite = np.isfinite(values).astype(int)
        edges = np.flatnonzero(np.diff(np.r_[0, finite, 0]))
        return [
            np.c_[x[start:stop], values[start:stop]]
            for start, stop in zip(edges[0::2], edges[1::2], strict=True)
            if stop - start > 1
        ]

    words = (
        f"{INTERPOLATED_WORDS[0].upper()}{INTERPOLATED_WORDS[1:]}. {BELOW_DOI_WORDS}. Depth of "
        f"investigation: {DOI_RULE_WORDS}."
    )
    words_of = {
        "chargeability": f"{words} Dashed contour: {CONTOUR_WORDS}. {UNMODELLED_WORDS}",
        "resistivity": f"{words} {UNMODELLED_WORDS}",
    }
    layers = []
    for name in ("chargeability", "resistivity"):
        values = np.asarray(section.fields[name], float)[:rows][::-1]
        scale = section.scales[name]
        fixed = color_ramps.shell_scale_rgba(values, name, scale.unit)
        stretched = color_ramps.colourize(values, scale)
        shell_scale = color_ramps.SHELL_SCALES[color_ramps.SHELL_SCALE_OF[name]]
        layer = textured_mesh(
            f"{line.line_id} {name}",
            f"IP sections: {name}",
            points,
            faces,
            uv,
            fixed,
            legend={
                **legend_record(
                    shell_scale.palette,
                    minimum=shell_scale.minimum,
                    maximum=shell_scale.maximum,
                    units=shell_scale.unit,
                    normalization="log",
                    note=f"On the fixed scale its quantity's shells are drawn on ({line.run_id}). "
                    + words_of[name],
                    colours=color_ramps.shell_scale_legend(color_ramps.SHELL_SCALE_OF[name])[
                        "colours"
                    ],
                ),
                "scale": color_ramps.SHELL_SCALE_OF[name],
            },
            visible=visible and name == "chargeability",
        )
        layer["stretch_image"] = png_data_uri(stretched)
        # The line the curtain hangs from, and its frame: its top along the ground and its foot,
        # ticked every CURTAIN_TICK_M down both ends (the view's SceneLines).
        layer["line_id"] = line.line_id
        layer["frame"] = {
            "top": np.round(points[0::2], 2).tolist(),
            "foot": np.round(points[1::2, 2], 2).tolist(),
            "tick_m": CURTAIN_TICK_M,
        }
        layer["doi_paths"] = hung(runs(np.asarray(section.doi[name], float)))
        if name == "chargeability":
            panel = section_panel.of_section(section, name)
            layer["threshold_paths"] = hung(section_panel.contour_lines(panel)[0])
        layer["stretch_legend"] = legend(
            scale,
            note=f"Each line on its own 2nd-98th percentile stretch ({line.run_id}). "
            + words_of[name],
        )
        layers.append(layer)
    return layers


def line_overlay(lines: Sequence[Any]) -> dict | None:
    """The IP lines as labelled lines on the ground, whose labels the page ranks as lines' names
    (``label_role``), after the areas' and the deposit bodies', each with the chainage of each of
    its stations in metres (``stations``), which the view ticks and numbers, in the one colour an
    IP line takes everywhere (``color_ramps.IP_LINE_COLOUR``)."""

    rings = [
        {
            "pts": np.c_[line.stations.easting, line.stations.northing].tolist(),
            "stations": [round(float(m), 2) for m in line.stations.station_m],
            "cls": "line",
            "label": line.line_id,
            "title": f"{line.line_id}, run {line.run_id}",
        }
        for line in lines
        if len(line.stations) > 1
    ]
    if not rings:
        return None
    colour = list(color_ramps.hex_to_rgb(color_ramps.IP_LINE_COLOUR))
    return {
        "name": "IP lines",
        "title": "IP lines",
        "role": "observation",
        "label_role": "line",
        "classes": [{"key": "line", "label": "DC/IP line", "colour": colour, "count": len(rings)}],
        "rings": rings,
        "visible_default": True,
    }


def outline_overlay(
    name: str,
    outlines: Sequence[tuple[str, Any]],
    colour: str,
    *,
    line_style: str | None = None,
) -> dict | None:
    """Named outlines (the areas a package draws) as ground ribbons, one class per outline,
    whose labels the page ranks as areas' names (``label_role``), above every other label;
    ``line_style`` ``dashed`` or ``dotted`` draws them dashed or dotted (``AREA_OUTLINE_STYLE``)."""

    from mining_pipeline.products.scene_compose import outline_rings

    classes, rings = [], []
    for label, geometry in outlines:
        parts = outline_rings(geometry)
        if not parts:
            continue
        classes.append(
            {
                "key": label,
                "label": label,
                "colour": list(color_ramps.hex_to_rgb(colour)),
                "count": len(parts),
            }
        )
        rings += [
            {"pts": [[float(a), float(b)] for a, b in ring], "cls": label, "label": label}
            for ring in parts
        ]
    if not rings:
        return None
    return {
        "name": name,
        "title": name,
        "role": "interpretation",
        "label_role": "area",
        **({"line_style": line_style} if line_style else {}),
        "classes": classes,
        "rings": rings,
        "visible_default": True,
    }


def area_overlay(areas: Sequence[tuple[str, Any]]) -> dict | None:
    """The view's Sub-areas layer (the owner's name of 9 December 2026 for the licence's named
    areas): their outlines as a dashed black line (``AREA_OUTLINE_COLOUR``,
    ``AREA_OUTLINE_STYLE``)."""

    return outline_overlay("Sub-areas", areas, AREA_OUTLINE_COLOUR, line_style=AREA_OUTLINE_STYLE)


def geochemistry_layers(population, elements: Sequence[str], terrain, *, visible) -> list[dict]:
    """One point layer per mapped element of a population: each detected sample on the
    population's own concentration stretch, a sample below detection in grey, and one above the
    population's fence drawn larger, as the geochemistry package rings it."""

    values = population.values
    layers = []
    for element in elements:
        rows = values[values.element == element]
        if rows.empty:
            continue
        censored = rows.censored.astype(bool).to_numpy()
        measured = pd.to_numeric(rows.value_ppm, errors="coerce").to_numpy(float)
        detected = ~censored & np.isfinite(measured)
        style = color_ramps.quantity_style("concentration_ppm", unit="ppm")
        scale = color_ramps.resolve_scale(style, measured[detected])
        position = color_ramps.normalize(np.where(detected, measured, np.nan), scale).filled(np.nan)
        swatch = np.where(
            detected & np.isfinite(position),
            1 + np.minimum(np.floor(np.nan_to_num(position) * STRIP), STRIP - 1),
            0,
        ).astype(int)
        fence = population.fence(element)
        above = detected & (measured > fence) if fence is not None else np.zeros(len(rows), bool)
        e, n = rows.easting.to_numpy(float), rows.northing.to_numpy(float)
        ground = np.asarray(terrain(e, n), float)
        keep = np.isfinite(e) & np.isfinite(n) & np.isfinite(ground)
        if not keep.any():
            continue
        radius = np.where(above, FENCE_RADIUS_M, POINT_RADIUS_M)[keep]
        points, faces, index = _markers(np.c_[e, n, ground][keep], radius)
        u = (swatch[keep][index] + 0.5) / (STRIP + 1)
        uv = np.c_[u, np.full(len(u), 0.5)]
        strip = np.vstack(
            [
                np.asarray(BELOW_DETECTION_RGB, float)[None, :],
                np.asarray(color_ramps.sample_colours(scale.palette, STRIP), float) * 255,
            ]
        )
        rgba = np.concatenate([np.round(strip), np.full((STRIP + 1, 1), 255.0)], axis=1)
        layer = textured_mesh(
            f"{population.name}: {element}",
            f"Surface samples: {element}",
            points,
            faces,
            uv,
            rgba.astype(np.uint8)[None, :, :],
            legend=legend(
                scale,
                note=f"{population.method}; the population's own stretch. Grey: below "
                "detection. Larger: above the population's fence"
                + (f" ({fence:.4g} ppm)." if fence is not None else " (none drawn)."),
            ),
            visible=visible and element == elements[0],
        )
        # The page grows the markers far off so that none shrinks below a few pixels; it reads
        # them four vertices a marker (``_markers``) and keeps the larger ones larger by this,
        # the smallest marker's size.
        layer["marker_radius_m"] = float(radius.min())
        layers.append(layer)
    return layers


def _markers(centres: np.ndarray, radius: np.ndarray):
    """A small tetrahedron standing on each ground point, its apex up; ``index`` maps vertices to
    points. Four corners and four faces a sample keep a layer of thousands of samples small: each
    element of a population needs its own markers, sized by that element's fence.

    The corners are written four to a marker, in order, around the marker's centre, which stands
    a third of ``radius`` above its ground point: the page relies on that layout to grow each
    marker about its ground point far off (``marker_radius_m``)."""

    # A regular tetrahedron of unit circumradius, apex up and its base a third of that below.
    third, side = 1.0 / 3.0, np.sqrt(8.0) / 3.0
    unit = np.array(
        [
            [0.0, 0.0, 1.0],
            [side, 0.0, -third],
            [-side / 2, side * np.sqrt(3.0) / 2, -third],
            [-side / 2, -side * np.sqrt(3.0) / 2, -third],
        ]
    )
    shape = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 1], [1, 3, 2]])
    lifted = centres + np.c_[np.zeros((len(centres), 2)), radius / 3]
    points = (lifted[:, None, :] + unit[None, :, :] * radius[:, None, None]).reshape(-1, 3)
    faces = (shape[None, :, :] + 4 * np.arange(len(centres))[:, None, None]).reshape(-1, 3)
    return points, faces, np.repeat(np.arange(len(centres)), 4)


def assemblage_channels(table: pd.DataFrame, labels: dict[str, str]) -> dict[str, list[dict]]:
    """Per hole, one categorical log channel per alteration assemblage the database read:
    present, or not logged where the hole's log does not write the minerals that decide it."""

    out: dict[str, list[dict]] = {}
    if table.empty or "status" not in table:
        return out
    for (hole, name), rows in table.groupby(["hole_id", "assemblage"], sort=False):
        rows = rows[rows.status.isin(["present", "not_logged"])]
        intervals = [
            {
                "from_m": float(row["from_m"]),
                "to_m": float(row["to_m"]),
                "value": "present" if row["status"] == "present" else "not logged",
                "source": "Log_Assemblages.csv",
                "method": "Read from the logged intensities by the declared assemblage rule",
            }
            for row in rows.to_dict("records")
            if float(row["to_m"]) > float(row["from_m"])
        ]
        if intervals:
            out.setdefault(str(hole), []).append(
                {
                    "key": f"assemblage_{name}",
                    "label": f"Alteration: {labels.get(str(name), str(name))} (logged)",
                    "type": "categorical",
                    "intervals": intervals,
                }
            )
    return out


def model_check_channels(table: pd.DataFrame) -> dict[str, list[dict]]:
    """Per hole, one categorical channel per comparison and model source a
    ``drilling.model-check`` run read, each interval labelled with its verdict. Two sources of
    one quantity (a 2.5-D section and a 3-D model) judge the same ground separately, so each
    keeps its own channel rather than overlapping in one."""

    out: dict[str, list[dict]] = {}
    if table.empty:
        return out
    keys = (
        ["hole_id", "comparison", "source"]
        if "comparison" in table
        else ["hole_id", "quantity", "source"]
    )
    for (hole, comparison, source), rows in table.groupby(keys, sort=False):
        intervals = []
        for row in rows.to_dict("records"):
            if not float(row["to_m"]) > float(row["from_m"]):
                continue
            verdict = str(row["verdict"])
            intervals.append(
                {
                    "from_m": float(row["from_m"]),
                    "to_m": float(row["to_m"]),
                    "value": VERDICT_LABELS.get(verdict, verdict.replace("_", " ")),
                    "source": f"{MODEL_CHECK_TABLE}: {row['source']}",
                    "method": f"peak {plain_number(row['peak'], digits=4)} against {plain_number(row['threshold'], digits=4)}; "
                    f"inside the DOI: {row['inside_doi']}"
                    + (
                        f"; ensemble members reaching it: {plain_number(row['ensemble_agreement'], digits=4)}"
                        if pd.notna(row.get("ensemble_agreement"))
                        else ""
                    ),
                    "notes": "" if pd.isna(row["logged"]) else str(row["logged"]),
                }
            )
        if intervals:
            out.setdefault(str(hole), []).append(
                {
                    "key": "model_check_"
                    + re.sub(r"[^A-Za-z0-9]+", "_", f"{comparison}_{source}").strip("_"),
                    "label": f"Model check: {comparison} ({source})",
                    "type": "categorical",
                    "intervals": intervals,
                }
            )
    return out


def layer_area(
    areas: Sequence[tuple[str, Any]],
    *,
    declared: str | None = None,
    trace=None,
    start=None,
    within=None,
) -> str | None:
    """The sub-area the page's layer tree lists a layer under, or ``None`` for its licence-wide
    group, which holds the layers no single area does. ``areas`` are the view's named areas
    (``(name, outline)``) in the order the view declares them, the order the tree keeps.

    This is the one rule for every kind of layer, each placed by what it already records:

    - a shell by the area that heads its inversion (``scope_area``, the area nearest its shells,
      given by :func:`name_scopes`), which the page reads from the shell itself, so an inversion
      of any kind is listed under the area it is headed by, and an inversion whose footprint
      covers every area (``licence_wide``) licence-wide;
    - a 2.5-D IP section by its line's ``declared`` area, which the line support records per
      line, where that is one of the view's areas, else by the area its ``trace`` runs furthest
      through;
    - a drill hole by the area holding its collar, a trench by the area holding its first point
      (``start``), but a proposed hole or trench by its drill programme's ``declared`` area
      (``design_records.programme_area``) where the view has it, so a programme is listed whole
      under its area wherever its collars lie;
    - a deposit-hypothesis body by the area its run assigns it to (``scope_area``), else by the
      area heading the inversion it was found in (``scene_deposits.deposit_bodies``);
    - a sample population by the area holding every one of its samples (``within``);
    - the outlines (areas, IP lines, candidate areas, trend axes) and the licence boundary span
      the licence, and are licence-wide without asking.

    Where two areas overlap, the one declared first takes the layer.
    """

    names: dict[str, str] = {}
    for name, _ in areas:
        names.setdefault(str(name).casefold(), name)
    named = names.get(str(declared or "").strip().casefold())
    if named is not None:
        return named
    if trace is not None and not trace.is_empty:
        reach = [(outline.intersection(trace).length, name) for name, outline in areas]
        length, name = max(reach, key=lambda item: item[0], default=(0.0, None))
        return name if length > 0 else None
    held = start if start is not None else within
    if held is None or held.is_empty:
        return None
    return next((name for name, outline in areas if outline.covers(held)), None)


def read_table(path: Path) -> pd.DataFrame:
    if not Path(path).is_file():
        return pd.DataFrame()
    try:
        return pd.read_csv(path, dtype={"hole_id": str})
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def write_facts(path: Path, facts: dict[str, Any]) -> Path:
    from mining_pipeline.core.datasets.atomic import atomic_bytes

    atomic_bytes(
        path, (json.dumps(facts, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    )
    return path
