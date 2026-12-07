"""The drill design package's long sections: which IP lines and target volumes get one
(those a drawn hole lies by) and the pages each is drawn on, one per quantity, each holding a
panel per model of that quantity, one above the other, across the whole width of the page
(``package_frame.SECTION_AREA``) with the key in a row under them; and the notes page ahead of
the package's sections (:func:`notes_figure`), which says once what every section page draws,
so no section page gives up width to notes.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from mining_pipeline.core.drilling.package_models import StraightPlane, num
from mining_pipeline.core.drilling.package_scene import PackageScene, composite_words
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_package_hole_section import hole_notes, thick_interval
from mining_pipeline.products.drill_package_section_marks import body_key
from mining_pipeline.products.drill_package_sections import (
    OPTION_COLOUR,
    PANEL_QUANTITIES,
    REGION_COLOUR,
    TRENCH_COLOUR,
    PackageDrawing,
    PanelDrawn,
    Section,
    _drilled_key,
    colour_caption,
    composite_block,
    cuts_volumes,
    design_colour,
    doi_caption,
    draw_panel,
    no_model_key,
    palette_name,
)
from mining_pipeline.products.ip_section_display import (
    CONTOUR_DASHES,
    DISPLAY_STEP_M,
    DOI_LINE,
    line_views,
    scale_denominator,
)

#: The lines kept above each panel of a long section's page for its title.
LONG_TITLE_LINES = 2
#: A long section is drawn from above its ground to at least this far below it.
LONG_DEPTH_M = 350.0
#: How far a long section's top stands above its ground at least where its panels run on past
#: its ends (over the section itself 70 m, room for the projected holes' labels).
RUN_ON_CLEAR_M = 20.0
#: Each page's quantity as its title names it.
LONG_PAGE_WORDS = {
    "charge": "chargeability",
    "rho": "resistivity",
    "chi": "magnetic susceptibility",
}

#: The height of the measured field's profile on a susceptibility page whose section's other
#: pages draw one panel (:func:`chi_slots`).
PROFILE_IN = 1.3
#: The run's gridded field drawn under the readings: grey, so it reads as a guide between the
#: readings and never as data of the same weight as them.
GRIDDED_FIELD_COLOUR = "#9e9e9e"

#: A panel's rectangle and what it shows: (left, bottom, width, height) as fractions of the
#: page and (x0, x1, z0, z1) in metres.
View = tuple[tuple[float, float, float, float], tuple[float, float, float, float]]


@dataclass
class LongSection:
    """A long section and where the panels of its pages lie: ``views`` holds, for the number
    of panels its IP pages draw, each panel's :data:`View`, top to bottom, and under ``"chi"``
    the susceptibility page's profile and panel, every page at the section's one true scale
    (:func:`long_views`).

    A long section along an IP line that a joint 3-D model holds also has the joint model's
    panels (``joints``, ``drill_package_joint``): the same section, its IP drawn from the joint
    model (``joint``, the model's chargeability fit as drawn) on the line's own stretch, drawn
    below the line's own panel of each IP quantity on that quantity's page. ``floor`` is the
    elevation the section must reach down to (``LONG_DEPTH_M`` below its lowest ground), and
    ``line`` the IP line it runs along (``package_models.IPLine``), none for a section through a
    target volume."""

    name: str
    label: str
    axis: str
    sec: Section
    views: dict[Any, list[View]] = field(default_factory=dict)
    joint: Any = None
    joints: list[LongSection] = field(default_factory=list)
    floor: float | None = None
    line: Any = None


def long_sections(D: PackageDrawing) -> list[LongSection]:
    """A long section along each IP line the specification reads and through each target volume
    no line passes over, along its long axis. A package of holes draws only those a drawn hole
    lies within the long section's window of (the window in which the section projects holes
    onto itself): a line no hole of the package comes near says nothing about the holes it
    proposes. Where none has one, the one nearest a drawn hole is kept, so the package still
    shows the IP evidence beside its holes. An evidence package, of no hole, draws every one.
    Each is drawn over its own extent from above its ground to at least ``LONG_DEPTH_M`` below
    it, its pages at one true scale (:func:`long_views`), its grid as deep as its deepest
    panel reaches and as far along as its panels, which run on past a line's ends where the page
    is wider than the line at that scale (``StationLine.reaching``)."""

    S = D.scene
    planes: list[tuple[Any, str, str, str, np.ndarray, Any]] = [
        (
            L.line,
            f"{L.line_id} (IP line)",
            f"{L.line_id} station (m)",
            L.line_id,
            np.arange(5 * math.floor(L.line.s.min() / 5), L.line.s.max() + 0.1, 5.0),
            L,
        )
        for L in S.ip_lines
    ]
    for volume in S.volumes:
        if volume["line"] is not None:
            continue
        strike = num(volume["geometry"].get("strike_deg"))
        azimuth = strike if np.isfinite(strike) else 90.0
        row = volume["row"]
        planes.append(
            (
                StraightPlane(row["centroid_easting"], row["centroid_northing"], azimuth),
                f"through {volume['name']} along azimuth {azimuth:.0f}",
                f"distance from the volume's centre along azimuth {azimuth:.0f} (m)",
                volume["name"].replace(" ", "_"),
                np.arange(-600.0, 600.1, 5.0),
                None,
            )
        )
    window = S.settings.long_window_m
    offsets = [_nearest_design(S.designs, plane, xs) for plane, *_, xs, _ in planes]
    near = [offset <= window or not S.designs for offset in offsets]
    if planes and not any(near):
        near[int(np.argmin(offsets))] = True
    out = []
    for (plane, label, axis, name, xs, line), kept in zip(planes, near, strict=True):
        if not kept:
            continue
        e, n = plane.xy(xs)
        ground = S.ground(e, n)
        z0 = 10 * math.floor((np.nanmin(ground) - LONG_DEPTH_M) / 10)
        z1 = 10 * math.ceil((np.nanmax(ground) + 70.0) / 10)
        # A joint 3-D model holding the line draws a panel of its own below the line's on the
        # chargeability and resistivity pages (``drill_package_joint``).
        joints = (
            sum(model.fit_of(line.line_id) is not None for model in S.joint_models)
            if line is not None
            else 0
        )
        # The panels run on past the section's ends, so their top must clear the ground there
        # too, by less than over the section itself, where the projected holes' labels stand; a
        # higher top can make the scale smaller and the run longer, so this is repeated until
        # the top stands.
        chi = bool(S.mag_paths)
        for _ in range(4):
            views = long_views((xs[0], xs[-1], z0, z1), 1 + joints, chi=chi)
            x0, x1 = views[1 + joints][0][1][:2]
            along = np.arange(5 * math.floor(x0 / 5), x1 + 5.0, 5.0)
            drawn = plane.reaching(along[0], along[-1])
            top = 10 * math.ceil((np.nanmax(S.ground(*drawn.xy(along))) + RUN_ON_CLEAR_M) / 10)
            if top <= z1:
                break
            z1 = top
        deepest = min(
            limits[2]
            for drawn_views in views.values()
            for _, limits in drawn_views
            if math.isfinite(limits[2])
        )
        zs = np.arange(z1, deepest - 5.0, -5.0)[::-1]
        own = next((k for k, L in enumerate(S.ip_lines) if L is line), None)
        section = Section(D, name, drawn, along, zs, limits=views[1 + joints][0][1], ip_only=own)
        out.append(LongSection(name, label, axis, section, views, floor=z0, line=line))
    return out


def _nearest_design(designs, plane, xs: np.ndarray) -> float:
    """The least distance off ``plane`` (metres) at which any of ``designs``' traces passes along
    the section's extent ``xs``; infinite where none does."""

    nearest = math.inf
    for d in designs:
        x, offset = plane.project(d["e"], d["n"])
        along = (np.asarray(x) >= xs[0]) & (np.asarray(x) <= xs[-1])
        if along.any():
            nearest = min(nearest, float(np.min(np.abs(np.asarray(offset)[along]))))
    return nearest


def long_slots(count: int) -> list[tuple[float, float, float, float]]:
    """The slots of a long section page's ``count`` panels, top to bottom: across the page's
    whole width (``package_frame.SECTION_AREA``) less the elevation axis to their left and the
    colour bar to their right, and down it less each panel's title, the station axis under the
    lowest and the key's row under that. An upper panel draws no station labels, so only its
    tick marks and the lower panel's title lie between two panels."""

    left = frame.LEFT + frame.x_room(frame.Y_AXIS_IN)
    across = frame.RIGHT - frame.x_room(frame.BAR_IN) - left
    title = frame.title_room(LONG_TITLE_LINES)
    apart = title + frame.y_room(frame.TICK_IN)
    top = frame.CONTENT_TOP - title
    bottom = frame.BOTTOM + frame.y_room(frame.X_AXIS_IN + frame.KEY_ROW_IN)
    height = (top - bottom - apart * (count - 1)) / count
    return [(left, top - (i + 1) * height - i * apart, across, height) for i in range(count)]


def chi_slots(count: int):
    """The susceptibility page's slots of a long section whose IP pages draw ``count`` panels:
    the profile of the readings the magnetic model was fitted to, and the panel of the model
    below it. The panel takes the IP pages' lowest slot, so at the section's one scale it
    reaches as deep as theirs and a hole is at the same place on every page; the profile takes
    the page above it. Where the IP pages draw one panel, the profile takes a band
    ``PROFILE_IN`` high at the top and the panel the rest."""

    slots = long_slots(count)
    if count > 1:
        top = slots[0][1] + slots[0][3]
        return (slots[0][0], slots[-2][1], slots[0][2], top - slots[-2][1]), slots[-1]
    left, bottom, across, height = slots[0]
    band = frame.y_room(PROFILE_IN)
    apart = frame.title_room(LONG_TITLE_LINES) + frame.y_room(frame.TICK_IN)
    profile = (left, bottom + height - band, across, band)
    return profile, (left, bottom, across, height - band - apart)


def long_views(window, count: int, *, chi: bool = False) -> dict[Any, list[View]]:
    """Where the panels of a long section's pages lie and what each shows: for its IP pages of
    ``count`` panels, one above the other, and with ``chi`` for its susceptibility page, its
    profile and its panel (:func:`chi_slots`). ``window`` (x0, x1, z0, z1) is the section's
    extent from above its ground down to its floor.

    Every page of the section is at one true scale, the larger at which the window fits each of
    its slots (``ip_section_display.line_views``), so a hole is at the same place on every page,
    and every panel takes its slot's whole width: where the section's depth sets the scale, so
    that the section is shorter than its slots at it, its panels run on past both its ends
    alike. Each panel shows from the window's top as far down as its slot reaches."""

    slots = long_slots(count)
    rects = [*slots, chi_slots(count)[1]] if chi else slots
    x0, x1, _, z1 = line_views([window] * len(rects), rects, frame.PAGE)[0]
    inches_per_metre = slots[0][2] * frame.PAGE[0] / (x1 - x0)

    def view(slot) -> View:
        up = slot[3] * frame.PAGE[1] / inches_per_metre
        return slot, (x0, x1, z1 - up, z1)

    views: dict[Any, list[View]] = {count: [view(slot) for slot in slots]}
    if chi:
        profile, panel = chi_slots(count)
        views["chi"] = [(profile, (x0, x1, math.nan, math.nan)), view(panel)]
    return views


def long_section_sheets(
    D: PackageDrawing, longs: list[LongSection], stem: str, *, holes: bool = False
) -> list[tuple[Callable[[], Any], str]]:
    """How to draw each page of ``longs`` and its file name, after the sections' notes page
    (:func:`notes_figure`, ``<stem>_Sections_Notes.png``), which stands wherever the package
    draws a long section or, with ``holes``, a hole's section: per long section a page of
    chargeability, one of resistivity and, where the area has a magnetic model, one of magnetic
    susceptibility (an area no magnetic survey covers gets no empty page), in that order, named
    ``<stem>_Long_Section_<name>_<Quantity>.png`` so a section's pages sort together. Each page
    holds a panel per model of its quantity (``panels_of``): where a joint 3-D model holds the
    line, its chargeability and resistivity are drawn below the line's own 2.5-D panel of each,
    so the two models are compared on one page at one scale (the owner's request of 3 December
    2026)."""

    pages = []
    if longs or holes:
        pages.append((lambda: notes_figure(D, longs, holes=holes), f"{stem}_Sections_Notes.png"))
    for ls in longs:
        for kind, quantity in PANEL_QUANTITIES.items():
            if kind == "chi" and not D.scene.mag_paths:
                continue
            name = f"{stem}_Long_Section_{ls.name}_{quantity.capitalize()}"
            pages.append((lambda ls=ls, kind=kind: long_section_figure(D, ls, kind), f"{name}.png"))
    return pages


def panels_of(ls: LongSection, kind: str) -> list[LongSection]:
    """The model panels of ``ls``'s page of ``kind``, top to bottom: the section's own, then
    each joint 3-D model's for chargeability and resistivity (a joint model holds no
    susceptibility; that page draws the profile of the magnetic readings above its panel,
    :func:`field_profile`)."""

    return [ls, *(ls.joints if kind != "chi" else ())]


def long_section_figure(D: PackageDrawing, ls: LongSection, kind: str):
    """The page of ``ls`` for one quantity (``kind``, a key of ``PANEL_QUANTITIES``): a panel per
    model of the quantity (``panels_of``), one above the other across the page's whole width at
    the section's one true scale with their colour bars, so a hole is at the same place in each
    and on each page of the section; the scale, the projection and the datum under the station
    axis, and the key in a row under that. The susceptibility page draws its panel in the IP
    pages' lowest slot, reaching as deep as theirs, under the profile of the readings its model
    was fitted to (:func:`field_profile`). What the page draws is said on the notes page ahead
    of the sections (:func:`notes_figure`).

    The pages of a long section share its extent, though each quantity's model reaches its own
    depth and extent: a 2.5-D IP model stops a few hundred metres down and at its line's end
    electrodes, a 3-D magnetic model runs far deeper. Each panel keeps the whole frame, the
    ground past its model hatched over no colour and its model's base dashed
    (``drill_package_sections.draw_panel``), and its key names them where it draws them."""

    S = D.scene
    own = {
        "charge": "Chargeability (mV/V, linear over each line's 2nd-98th percentiles), 2.5-D IP "
        "model within the electrode spread",
        "rho": "Resistivity (ohm m, log10 over each line's 2nd-98th percentiles), 2.5-D IP model "
        "within the electrode spread",
        "chi": f"Magnetic susceptibility (SI, linear 0-{D.chi_top:g}), 3-D model "
        f"{', '.join(S.mag_names)}",
    }[kind]
    panels = panels_of(ls, kind)
    stacked = len(panels) > 1
    captions = [panel.joint.caption[kind] if panel.joint is not None else own for panel in panels]
    if kind == "chi":
        captions = [f"b. {captions[0]}; {doi_caption(D)}"]
    elif stacked:
        # The depth of investigation's words stay on the first panel; the notes say how each
        # joint model's own is drawn.
        captions = [
            f"{'abcdefgh'[i]}. {caption}" + (f"; {doi_caption(D)}" if i == 0 else "")
            for i, caption in enumerate(captions)
        ]
    else:
        captions = [f"{captions[0]}; {doi_caption(D)}"]
    views = ls.views["chi"][1:] if kind == "chi" else ls.views[len(panels)]
    fig = plt.figure(figsize=frame.PAGE)
    quantity = LONG_PAGE_WORDS[kind]
    if kind == "chi":
        quantity += ", 3-D model below the readings it was fitted to"
    elif ls.joint is not None:
        quantity += ", joint 3-D model"
    elif stacked:
        joints = len(panels) - 1
        quantity += (
            ", 2.5-D model above the joint 3-D model"
            if joints == 1
            else f", 2.5-D model above {joints} joint 3-D models"
        )
    # A heading too long for one line breaks after the quantity, so a section's pages break it
    # alike.
    frame.heading(
        fig,
        [
            f"{S.title}: long section {ls.label}, {quantity},",
            f"ground to at least {LONG_DEPTH_M:.0f} m below it, no vertical exaggeration"
            f"{S.at.replace(' at ', '; targets and designs at ')}",
        ],
    )
    # A title may run over its panel's colour bar to the page's margin, where nothing else lies.
    titled = (frame.RIGHT - views[0][0][0]) * frame.PAGE[0]
    L = ls.line
    rect, limits = views[0]
    scale = scale_denominator(limits[:2], rect, frame.PAGE)
    axis = (
        f"{ls.axis}; scale 1:{scale:,.0f} on A4, no vertical exaggeration; EPSG:{S.epsg}, "
        f"elevations {S.vertical_datum}"
    )
    stations = L.display["doi_surface"]["stations"] if L is not None else None
    if kind == "chi":
        field_profile(fig, D, ls, ls.views["chi"][0], titled)
    drawn = PanelDrawn()
    notes = []
    for i, (panel, caption, (rect, limits)) in enumerate(zip(panels, captions, views, strict=True)):
        sec = copy.copy(panel.sec)
        sec.limits = limits
        ax = fig.add_axes(rect)
        drawn |= draw_panel(
            ax, D, sec, kind, long_section=True, window=S.settings.long_window_m,
            stations=stations,
        )  # fmt: skip
        notes.append(sec.threshold_note)
        frame.fit_title(ax, caption, titled, LONG_TITLE_LINES)
        if i < len(panels) - 1:
            ax.tick_params(labelbottom=False)
        else:
            ax.set_xlabel(axis, fontsize=6.2)
        if L is not None:
            for s in (L.electrode_from, L.electrode_to):
                ax.axvline(s, color="purple", lw=0.6, ls=":", zorder=3)
    # The key's row lies under the station axis, from the panels' left edge to the margin.
    left = views[-1][0][0]
    row = (left, frame.BOTTOM, frame.RIGHT - left, frame.y_room(frame.KEY_ROW_IN))
    note = " ".join(dict.fromkeys(filter(None, notes)))
    frame.stack(
        fig,
        row,
        [frame.key_row(_key(S, drawn), 6.0), *([frame.text_block(note, 5.8)] if note else [])],
    )
    return fig


def profile_readings(D: PackageDrawing, ls: LongSection, x_limits) -> tuple[Any, float]:
    """The readings each magnetic model was fitted to (``PackageScene.mag_readings``) within its
    base cell of the long section ``ls`` and along what its panels show (``x_limits``): their
    position along the section, the field observed and the field the model predicts there, each
    the readings less the level the inversion took as its reference (``observed_nt``,
    ``predicted_nt``); and the half-width they were read within. A reading farther off the
    section than a cell of the model informs other cells than those the section cuts."""

    import pandas as pd

    S = D.scene
    frames, half = [], 0.0
    for name, fitted in S.mag_readings.items():
        cell = float(_record(fitted.record).get("base_cell_m", 25.0))
        half = max(half, cell)
        readings = pd.read_parquet(
            fitted.readings, columns=["easting_m", "northing_m", "observed_nt", "predicted_nt"]
        )
        x, offset = ls.sec.plane.project(readings.easting_m, readings.northing_m)
        near = (np.abs(offset) <= cell) & (x >= x_limits[0]) & (x <= x_limits[1])
        frames.append(
            pd.DataFrame(
                {
                    "x": x[near],
                    "observed": readings.observed_nt.to_numpy(float)[near],
                    "predicted": readings.predicted_nt.to_numpy(float)[near],
                    "model": name,
                }
            )
        )
    found = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return found, half


def _record(path: Path) -> dict[str, Any]:
    import json

    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def gridded_field(D: PackageDrawing, ls: LongSection, x_limits) -> list[tuple[Any, Any]]:
    """Each magnetic model's run's gridded measured field (``MagneticReadings.grid``) along the
    long section ``ls`` between ``x_limits``, every display step, each value its grid cell's
    (``line_profiles.grid_profile``) less the level the inversion took as its reference, as
    (positions, values): the readings' own reference, so the line lies under the readings it was
    gridded from. Drawn only where the inversion records that it fitted the levelled field the
    grid is made from (``observed_field``) and the level it removed
    (``data_reference.level_nt``), and only over the ground the model's readings cover (their
    convex hull), since elsewhere the run's grid holds readings the model was not fitted to."""

    import pandas as pd
    import shapely

    from mining_pipeline.core.interpretation.line_profiles import grid_profile

    x = np.arange(x_limits[0], x_limits[1] + DISPLAY_STEP_M / 2, DISPLAY_STEP_M)
    e, n = (np.asarray(v, float) for v in ls.sec.plane.reaching(x[0], x[-1]).xy(x))
    out = []
    for fitted in D.scene.mag_readings.values():
        record = _record(fitted.record)
        level = (record.get("data_reference") or {}).get("level_nt")
        levelled = str(record.get("observed_field", "")).startswith("levelled_nt")
        if fitted.grid is None or level is None or not levelled:
            continue
        points = pd.read_parquet(fitted.readings, columns=["easting_m", "northing_m"])
        hull = shapely.MultiPoint(points.to_numpy(float)).convex_hull
        inside = shapely.contains_xy(hull, e, n)
        values = np.where(inside, grid_profile(fitted.grid, e, n) - float(level), np.nan)
        if np.isfinite(values).any():
            out.append((x, values))
    return out


def field_profile(fig, D: PackageDrawing, ls: LongSection, view: View, titled: float) -> bool:
    """Above a long section's susceptibility panel, on its station axis, the field its magnetic
    model was fitted to (:func:`profile_readings`): each reading as a black dot and the field
    the model predicts there as a red cross, over the run's gridded field along the section as a
    thin grey line where it is on the readings' reference (:func:`gridded_field`), so the panel
    below reads against the data it came from. Where neither lies near the section, one line
    says so in place of an empty frame. Returns whether it draws the profile."""

    S = D.scene
    rect, (x0, x1, _, _) = view
    found, half = profile_readings(D, ls, (x0, x1))
    gridded = gridded_field(D, ls, (x0, x1))
    reach = f"{half:.0f} m" if half else "a cell"
    shown = [
        f"the readings within {reach} of the section (black dots) and the field the model "
        "predicts at them (red crosses)"
        if len(found)
        else f"no reading lies within {reach} of the section",
        *(["the run's gridded field along the section (grey line)"] if gridded else []),
    ]
    title = (
        f"a. Measured magnetic field the 3-D model {', '.join(S.mag_names)} was fitted to: "
        f"{'; '.join(shown)}; each less the level the inversion took as its reference"
    )
    if not len(found) and not gridded:
        frame.fit_text(
            fig,
            f"a. Measured magnetic field: no reading the 3-D model {', '.join(S.mag_names)} was "
            f"fitted to lies within {reach} of this section.",
            (rect[0], rect[1] + rect[3] - frame.y_room(0.3), rect[2], frame.y_room(0.3)),
            size=6.4,
        )
        return False
    ax = fig.add_axes(rect)
    for x, values in gridded:
        ax.plot(x, values, color=GRIDDED_FIELD_COLOUR, lw=0.6, zorder=2)
    if len(found):
        ax.plot(found.x, found.observed, ls="none", marker="o", ms=1.6, color="black", zorder=3)
        ax.plot(found.x, found.predicted, ls="none", marker="x", ms=2.2, mew=0.5,
                color="#c62828", zorder=4)  # fmt: skip
    ax.axhline(0.0, color="#777777", lw=0.4, zorder=1)
    ax.set_xlim(x0, x1)
    ax.set_ylabel("nT", fontsize=6.2)
    ax.tick_params(labelsize=5.8, labelbottom=False)
    ax.grid(alpha=0.18, lw=0.4)
    frame.fit_title(ax, title, titled, LONG_TITLE_LINES)
    L = ls.line
    if L is not None:
        for s in (L.electrode_from, L.electrode_to):
            ax.axvline(s, color="purple", lw=0.6, ls=":", zorder=2)
    return True


def long_notes(D: PackageDrawing, longs: list[LongSection]) -> str:
    """What the pages of ``longs`` draw, in words, for the notes page ahead of the sections
    (:func:`notes_figure`); each page gives its own scale under its station axis."""

    S = D.scene
    programme = any(d["programme"] for d in S.designs)
    options = any(not d["programme"] for d in S.designs)
    return (
        "Each long section is drawn at one true scale on all its pages, with no vertical "
        "exaggeration, from above its ground to at least "
        f"{LONG_DEPTH_M:.0f} m below its lowest ground, so a hole lies at the same place on "
        "each; its panels take the page's whole width, and where the page is wider than the "
        "section at that scale they run on past both its ends (a line's first and last legs "
        "carried on straight), where the 2.5-D IP models hold no cells and are hatched. "
        + (
            "Each susceptibility page draws its 3-D model in the slot of the IP pages' lowest "
            "panel, so it reaches as deep as they do, under a profile of the magnetic readings "
            "the model was fitted to within one of its cells of the section, each reading's "
            "measured field (black) beside the field the model predicts there (red). "
            if S.mag_paths
            else ""
        )
        + "Holes are laid along the section's direction where they come nearest it, so a straight "
        "hole is drawn straight where a line bends. "
        f"Holes within {S.settings.long_window_m:.0f} m projected with their distance off the section"
        + (
            f"; drilled holes carry their {composite_words(S)} ({', '.join(S.elements)}, "
            f"{palette_name('concentration')}, log) as strips beside them. "
            if S.holes
            else ". "
        )
        + (
            "Programme holes thick with their deviation envelope"
            + (
                ", the p50 target entry to exit thicker"
                if any(d["programme"] and thick_interval(d) for d in S.designs)
                else ""
            )
            + ". "
            if programme
            else ""
        )
        + (
            "Each deposit-hypothesis body a hole is aimed at or passes through is outlined where "
            "the section cuts its cells, in its leading deposit model's colour, and named. "
            if getattr(S, "deposit_body_cells", None)
            else ""
        )
        + ("Pareto-optimal options thin blue. " if options else "")
        + ("Magenta = target volume. " if any(cuts_volumes(ls.sec) for ls in longs) else "")
        + "Purple dotted = end electrodes of the line. Thin black line = depth of investigation "
        f"(IP and DC index {S.ip_doi_level}, magnetic sensitivity index {S.mag_doi_level})."
    )


def joint_notes(joints: list[LongSection]) -> str:
    """What the sections' notes page says of the joint models' panels on the long sections
    ``joints`` (``drill_package_joint``): how they are drawn, once for every model drawn alike,
    then how the panels show each chargeable threshold, the lines whose panels show it alike
    named together, so a model holding five lines is not described five times."""

    drawn: dict[str, list[str]] = {}
    for j in joints:
        drawn.setdefault(j.joint.note, []).append(j.joint.title)
    sentences = []
    for note, titles in drawn.items():
        names = list(dict.fromkeys(titles))
        sentences.append(
            f"The {names[0]} is {note}."
            if len(names) == 1
            else f"The {', '.join(names[:-1])} and {names[-1]} are each {note}."
        )
    alike: dict[str, list[str]] = {}
    for j in joints:
        if j.joint.threshold:
            name = j.line.line_id if j.line is not None else j.label
            alike.setdefault(j.joint.threshold, []).append(name)
    for words, lines in alike.items():
        sentences.append(f"Along {', '.join(dict.fromkeys(lines))}: {words}.")
    return " ".join(sentences)


def notes_figure(D: PackageDrawing, longs: list[LongSection], *, holes: bool):
    """The notes page ahead of the package's sections: what its long sections (``longs``) and,
    where it draws them (``holes``), its holes' sections draw and how they are coloured, said
    once for all of them, with the drilled composites' colour bars, so every section page gives
    its whole width to its panels and keeps only its scale and its key (the owner's report of 4
    December 2026). The long sections' words stand in the left column, the holes' sections',
    the colours and the bars in the right."""

    S = D.scene
    fig = plt.figure(figsize=frame.PAGE)
    frame.heading(fig, f"{S.title}: the sections{S.at}, what they draw")

    def said(title: str, text: str) -> list:
        return [frame.text_block(title, 7.6, weight="bold"), frame.text_block(text, 7.0)]

    first: list = []
    if longs:
        first += said("Long sections", long_notes(D, longs))
        joints = [j for ls in longs for j in ls.joints if j.joint is not None]
        if joints:
            first += said("Joint 3-D IP models on the long sections", joint_notes(joints))
    second = said("Hole sections", hole_notes(D)) if holes else []
    colours = colour_caption(D).removeprefix("Colours: ")
    second += said("Colours", colours[0].upper() + colours[1:])
    bars = composite_block(D, size=6.4)
    if bars is not None:
        second += [frame.text_block("Drilled composites", 7.6, weight="bold"), bars]
    left, bottom, width, height = frame.SECTION_AREA
    half = (width - frame.x_room(0.3)) / 2
    for column, start in ((first, left), (second, left + width - half)):
        if column:
            frame.stack(fig, (start, bottom, half, height), column)
    return fig


def _key(S: PackageScene, drawn: PanelDrawn) -> list[Any]:
    """The symbols of a long section's page: of what its panels draw (``drawn``,
    ``drill_package_sections.draw_panel``) alone, so a page names no target volume, chargeable
    threshold, campaign of drilled holes, trench or designed hole that it does not show."""

    stroke = [pe.withStroke(linewidth=3.4, foreground="black")]
    handles: list[Any] = _drilled_key(S, "vertical", drawn.campaigns)
    if drawn.volumes:
        handles.append(plt.Line2D([], [], color=REGION_COLOUR, lw=1.6, label="target volume"))
    handles += body_key(S, drawn)
    handles.append(plt.Line2D([], [], label="depth of investigation", **DOI_LINE))
    handles += no_model_key(based=drawn.based, hatched=drawn.hatched)
    if drawn.contour:
        handles.append(
            plt.Line2D(
                [], [], color="black", lw=0.6, ls=CONTOUR_DASHES, label="chargeable threshold"
            )
        )
    if drawn.trenches:
        handles.append(
            plt.Line2D([], [], color=TRENCH_COLOUR, lw=3.0, label="trench (logged zones in colour)")
        )
    if drawn.options:
        handles.append(
            plt.Line2D(
                [],
                [],
                color=OPTION_COLOUR,
                lw=0.7,
                path_effects=[pe.withStroke(linewidth=1.5, foreground="black")],
                label="Pareto-optimal design option",
            )
        )
    if drawn.envelopes:
        handles.append(
            plt.Rectangle((0, 0), 1, 1, fc="0.45", alpha=0.35, label="deviation envelope (p5-p95)")
        )
    handles += [
        plt.Line2D(
            [],
            [],
            color=design_colour(d),
            lw=2.0,
            path_effects=stroke,
            label=f"{d['name']}: az {d['azimuth_grid']:.0f} grid, dip {d['dip']:.0f}, {d['length']:.0f} m",
        )
        for d in S.designs
        if d["programme"] and d["name"] in drawn.designs
    ]
    return handles
