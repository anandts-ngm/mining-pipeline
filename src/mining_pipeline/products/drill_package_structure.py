"""The structure sheet of a drill or trench package: faults, contacts, veins and dykes around the
drawn holes or the proposed trenches, each source as its run drew it, and in the notes how much
of each source's length lies beside each other source against the share chance alone gives."""

from __future__ import annotations

import math
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
from shapely.geometry import Point, box

from mining_pipeline.core.drilling.package_scene import STRUCTURE_SOURCES
from mining_pipeline.products import (
    color_ramps,
    drill_package_trenches,
    map_sheets,
    sheet_labels,
    sheet_package,
)
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_package_plan import (
    EASTING_IN,
    SOIL_CLASSES,
    draw_licence,
    draw_polygons,
    draw_relief,
    licence_handles,
    map_furniture,
    ppm_text,
    soil_ratios,
)
from mining_pipeline.products.drill_package_section_marks import place_labels
from mining_pipeline.products.drill_package_sections import (
    A4L,
    HALO,
    TRENCH_COLOUR,
    PackageDrawing,
    design_colour,
    drilled_campaigns,
)

#: How each source's lines are drawn: colour, width and dash.
LINE_STYLES: dict[str, tuple[str, float, str]] = {
    "mapped fault": ("black", 1.7, "-"),
    "mapped quartz vein": ("#d95f02", 1.5, "-"),
    "magnetic edge": ("#3b528b", 0.7, "-"),
    "terrain lineament": ("#6b6b6b", 0.9, "--"),
    "ASTER edge": ("#2c7fb8", 0.9, ":"),
}
#: The sources drafted by machine across the whole map, whose lines the names are written over
#: rather than kept off (``sheet_labels.WRITTEN_OVER``): at Altan Jim the magnetic edges alone
#: run 37 km over the map, so no place beside a point would be clear of them.
BACKGROUND_SOURCES = frozenset({"magnetic edge", "terrain lineament"})
#: The GeoPackage's layer of pieces another source's line runs beside (``drill_package_outputs``).
CORROBORATED = "#e31a1c"
LOGGED_COLOUR = "#c51b8a"
MODELLED_COLOUR = "#527682"
#: How deep below ground the sheet draws the run's modelled faults: about where a scout hole
#: first meets its target, a judgement.
MODELLED_DEPTH_M = 100.0
#: Where the structure map lies on its page: the figure area of the packages' page frame
#: (``package_frame``) less its northing and easting labels.
_MAP = (
    frame.LEFT + frame.x_room(frame.Y_AXIS_IN),
    frame.BOTTOM + frame.y_room(EASTING_IN),
    frame.FIGURE_RIGHT - frame.LEFT - frame.x_room(frame.Y_AXIS_IN),
    frame.CONTENT_TOP - frame.BOTTOM - frame.y_room(EASTING_IN),
)


def structure_bounds(D: PackageDrawing, margin: float = 300.0):
    """The drawn holes or proposed trenches, the trench attitudes and the logged zones,
    ``margin`` metres around, widened to the shape of the map (``sheet_package.to_panel``)."""

    S = D.scene
    points = [np.c_[d["e"], d["n"]] for d in S.designs if d["programme"]]
    points += [np.asarray(t["line"].coords) for t in S.trench_designs if t["programme"]]
    for table in (S.structure.attitudes, S.structure.logged):
        if len(table):
            points.append(table[["easting", "northing"]].to_numpy(float))
    if not points:
        x0, y0, x1, y1 = S.extent.total_bounds
        return sheet_package.to_panel((x0, x1, y0, y1), _MAP, A4L)
    xy = np.vstack(points)
    cx, cy = (xy[:, 0].min() + xy[:, 0].max()) / 2, (xy[:, 1].min() + xy[:, 1].max()) / 2
    half_x = (xy[:, 0].max() - xy[:, 0].min()) / 2 + margin
    half_y = (xy[:, 1].max() - xy[:, 1].min()) / 2 + margin
    return sheet_package.to_panel((cx - half_x, cx + half_x, cy - half_y, cy + half_y), _MAP, A4L)


def structure_figure(D: PackageDrawing):
    S = D.scene
    M = S.structure
    x0, x1, y0, y1 = bounds = structure_bounds(D)
    view = box(x0, y0, x1, y1)
    fig = plt.figure(figsize=A4L)
    ax = fig.add_axes(_MAP)
    labels: list = []
    draw_relief(ax, D, (x0 - 60, x1 + 60, y0 - 60, y1 + 60), alpha=0.55)
    if M.tilt is not None:
        grid, tilt_extent = M.tilt
        map_sheets.draw_cells(ax, grid, tilt_extent, cmap=color_ramps.colormap("tilt_derivative"),
                              vmin=-90, vmax=90, alpha=0.22, zorder=0.5)  # fmt: skip
    draw_licence(ax, S)
    for _, area in S.areas:
        draw_polygons(ax, area, color="darkgreen", lw=1.3, ls="--", zorder=3)
    for source, (colour, width, dash) in LINE_STYLES.items():
        rows = M.lines[M.lines.source == source] if len(M.lines) else []
        for geometry in getattr(rows, "geometry", []):
            for part in getattr(geometry, "geoms", [geometry]):
                if part.is_empty or not hasattr(part, "xy"):
                    continue
                xs, ys = part.xy
                under = sheet_labels.WRITTEN_OVER if source in BACKGROUND_SOURCES else None
                ax.plot(xs, ys, color=colour, lw=width, ls=dash, zorder=5, gid=under)
    for geometry in modelled_faults(D).geometry:
        for part in getattr(geometry, "geoms", [geometry]):
            xs, ys = part.xy
            ax.plot(xs, ys, color=MODELLED_COLOUR, lw=0.6, alpha=0.3, zorder=4.5,
                    gid=sheet_labels.WRITTEN_OVER)  # fmt: skip
    if len(M.euler):
        for index, marker, colour in ((1.0, "+", "#006d2c"), (0.0, "x", "#525252")):
            points = M.euler[M.euler.structural_index == index]
            ax.plot(points.easting, points.northing, marker, ms=3.2, mew=0.7, color=colour,
                    ls="", zorder=6)  # fmt: skip
    for T in S.trenches:
        xs, ys = T["geometry"].xy
        ax.plot(xs, ys, color=TRENCH_COLOUR, lw=2.6, alpha=0.8, solid_capstyle="butt", zorder=6)
        middle = T["geometry"].interpolate(0.5, normalized=True)
        if view.contains(middle):
            labels.append((middle.x, middle.y, f"{T['id']} trench",
                           {"fontsize": 6.4, "color": TRENCH_COLOUR, "fontweight": "bold"}))  # fmt: skip
    span = x1 - x0
    shown = (
        M.attitudes[[view.contains(Point(r.easting, r.northing)) for r in M.attitudes.itertuples()]]
        if len(M.attitudes)
        else M.attitudes
    )
    written: list[tuple[float, float]] = []
    for row in shown.itertuples():
        _attitude(ax, row.easting, row.northing, row.dip_direction_deg, row.dip_deg, span, written)
    for hole, rows in M.logged.groupby("hole_id", sort=True):
        # A hole's logged zones are written together beside one marker: on a near-vertical hole
        # they would lie on top of each other and of its collar.
        first = rows.iloc[0]
        ax.plot(first.easting, first.northing, "D", ms=4.5, mfc=LOGGED_COLOUR, mec="black",
                mew=0.5, zorder=10)  # fmt: skip
        if view.contains(Point(first.easting, first.northing)):
            spans = ", ".join(f"{a:g}-{b:g}" for a, b in zip(rows.from_m, rows.to_m, strict=True))
            labels.append((first.easting, first.northing, f"{hole}: crushed {spans} m",
                           {"fontsize": 5.8, "color": LOGGED_COLOUR}))  # fmt: skip
    stations = soil_ratios(D)
    if len(stations):
        stations = stations[stations.ratio >= 1.0]
        for low, high, colour, _ in SOIL_CLASSES:
            part = stations[(stations.ratio >= low) & (stations.ratio < high)]
            ax.plot(part.easting, part.northing, "o", ms=5, mfc=colour, mec="black", mew=0.4,
                    ls="", zorder=7)  # fmt: skip
        for row in stations.itertuples():
            if view.contains(Point(row.easting, row.northing)):
                labels.append((row.easting, row.northing, f"{row.element} {ppm_text(row.value_ppm)}",
                               {"fontsize": 5.6, "color": "darkred"}))  # fmt: skip
    for L in S.ip_lines:
        s = np.arange(L.electrode_from, L.electrode_to + 0.1, 5.0)
        e, n = L.line.xy(s)
        ax.plot(e, n, color="purple", lw=1.4, zorder=6, gid=sheet_labels.WRITTEN_OVER)
    for h in S.holes:
        ax.plot(h["e"], h["n"], "s", mfc=color_ramps.hole_colour(h["role"] == "historical"),
                mec="black", ms=6, zorder=9)  # fmt: skip
        if view.contains(Point(h["e"], h["n"])):
            labels.append((h["e"], h["n"], h["hole_id"], {"fontsize": 6.0}))
    # The holes' names are placed first, the best hole's before the others.
    named = []
    for d in sorted([d for d in S.designs if d["programme"]], key=lambda d: not d["best"]):
        lift = 1.0 if d["best"] else 0.0
        ax.plot(d["e"], d["n"], color=design_colour(d), lw=2.6, zorder=13 + 2 * lift,
                path_effects=[pe.withStroke(linewidth=4.0, foreground="black")])  # fmt: skip
        ax.plot(d["e"][0], d["n"][0], "o", color=design_colour(d), mec="black", ms=7,
                zorder=14 + 1.5 * lift)  # fmt: skip
        if view.contains(Point(d["e"][0], d["n"][0])):
            named.append((d["e"][0], d["n"][0], d["shown"],
                          {"fontsize": 8.0, "fontweight": "bold", "zorder": 18}))  # fmt: skip
    drill_package_trenches.draw_trenches(ax, D, view, True, labels)
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_aspect("equal")
    # The scale bar and north arrow are drawn first, so the names keep clear of them.
    map_furniture(ax, bounds)
    place_labels(ax, named + labels)
    ax.ticklabel_format(useOffset=False, style="plain")
    ax.tick_params(labelsize=5.6)
    column = [frame.legend_block(_handles(D), 6.0, frameon=True)]
    if len(shown):
        column.append(_pole_net(shown))
    column.append(frame.text_block("\n".join(_notes(D, bounds)), 6.2))
    frame.stack(fig, frame.COLUMN, column)
    around = "the proposed trenches" if S.trench_designs and not S.designs else "the drawn holes"
    frame.heading(fig, f"{S.title}: structure around {around}{S.at}{S.of_run}")
    return fig


def _attitude(
    ax, x: float, y: float, dip_direction: float, dip: float, span: float, written: list
) -> None:
    """A strike line with a tick toward the dip direction and the dip written beside it.

    Attitudes measured a few metres apart along a trench overlap at map scale, so a dip is written
    only clear of those already written; every attitude stands on the pole net.
    """

    half = span * 0.012
    strike = math.radians(dip_direction - 90.0)
    dx, dy = math.sin(strike) * half, math.cos(strike) * half
    ax.plot([x - dx, x + dx], [y - dy, y + dy], color="black", lw=1.1, zorder=10)
    toward = math.radians(dip_direction)
    tick = half * 0.45
    ax.plot([x, x + math.sin(toward) * tick], [y, y + math.cos(toward) * tick], color="black",
            lw=1.1, zorder=10)  # fmt: skip
    lx, ly = x + math.sin(toward) * tick * 1.9, y + math.cos(toward) * tick * 1.9
    if all(math.hypot(lx - a, ly - b) >= half for a, b in written):
        written.append((lx, ly))
        ax.text(lx, ly, f"{dip:.0f}", fontsize=5.4, ha="center", va="center", path_effects=HALO,
                zorder=10)  # fmt: skip


def pole_positions(dip_direction, dip) -> tuple[np.ndarray, np.ndarray]:
    """Poles to planes on a lower-hemisphere equal-area net of unit radius.

    A plane's pole points opposite its dip direction and plunges 90 degrees less than the plane
    dips, so it lies sqrt(2) sin(dip / 2) from the centre: a flat bed at the centre, a vertical
    one on the rim.
    """

    trend = np.radians((np.asarray(dip_direction, float) + 180.0) % 360.0)
    radius = np.sqrt(2.0) * np.sin(np.radians(np.asarray(dip, float)) / 2.0)
    return radius * np.sin(trend), radius * np.cos(trend)


def _pole_net(attitudes) -> frame.Block:
    """The trench attitudes' poles on a lower-hemisphere equal-area net, for the sheet's column
    (``package_frame.stack``): the net under its title, each trench's symbol beside it."""

    def draw(fig, left, top, width, share):
        # A square net of at most 1.5 in, under its title of two lines.
        side = min(1.5, 0.55 * width * frame.PAGE[0]) * share
        ax = fig.add_axes(
            (
                left + frame.x_room(0.1),
                top - frame.y_room(0.45 * share + side),
                frame.x_room(side),
                frame.y_room(side),
            )
        )
        _draw_net(ax, attitudes, share)
        return [ax]

    return draw


def _draw_net(ax, attitudes, share: float) -> None:
    circle = np.linspace(0.0, 2.0 * np.pi, 361)
    ax.plot(np.cos(circle), np.sin(circle), color="black", lw=0.8)
    ax.plot([0, 0], [1.0, 1.07], color="black", lw=0.8)
    ax.text(0, 1.1, "N", ha="center", va="bottom", fontsize=7, fontweight="bold")
    ax.plot(0, 0, "+", color="grey", ms=5, mew=0.6)
    markers = "o^sDv"
    for k, (trench, rows) in enumerate(attitudes.groupby("trench", sort=True)):
        x, y = pole_positions(rows.dip_direction_deg, rows.dip_deg)
        ax.plot(x, y, markers[k % len(markers)], ms=4.5, mfc=TRENCH_COLOUR, mec="black", mew=0.5,
                ls="", label=f"{trench} ({len(rows)})")  # fmt: skip
    ax.legend(loc="upper left", bbox_to_anchor=(0.92, 1.0), fontsize=6.5 * share, frameon=False,
              handletextpad=0.2)  # fmt: skip
    ax.set_title("Trench attitudes: poles to planes,\nlower-hemisphere equal-area net",
                 fontsize=7 * share, pad=14)  # fmt: skip
    ax.set_xlim(-1.12, 1.12)
    ax.set_ylim(-1.12, 1.2)
    ax.set_aspect("equal")
    ax.axis("off")


def modelled_faults(D: PackageDrawing):
    """The run's modelled faults ``MODELLED_DEPTH_M`` below ground, one line per geological model
    and fault (``modelled_structure.fault_lines_at_depth``); none where the run modelled none."""

    import pandas as pd

    from mining_pipeline.core.interpretation.modelled_structure import fault_lines_at_depth

    S = D.scene
    path = S.run / "02_geology" / "Geology_Faults.csv"
    if not path.is_file():
        return pd.DataFrame(columns=["field", "fault_id", "geometry"])
    if all(entry[1] != path for entry in S.inputs):
        S.inputs.append(("geological model faults", path, True))
    table = pd.read_csv(path)
    return fault_lines_at_depth(table[table["field"] != "unit_index"], MODELLED_DEPTH_M)


def _handles(D: PackageDrawing) -> list[Any]:
    S = D.scene
    M = S.structure
    present = set(M.lines.source) if len(M.lines) else set()
    handles: list[Any] = licence_handles(S)
    handles += [
        plt.Line2D(
            [], [], color=colour, lw=width, ls=dash, label=f"{name}: {STRUCTURE_SOURCES[name]}"
        )
        for name, (colour, width, dash) in LINE_STYLES.items()
        if name in present
    ]
    if len(modelled_faults(D)):
        handles.append(plt.Line2D([], [], color=MODELLED_COLOUR, lw=0.8, alpha=0.6,
                                  label=f"modelled fault {MODELLED_DEPTH_M:g} m below ground, one "
                                  "line per geological model"))  # fmt: skip
    if M.tilt is not None:
        handles.append(plt.Rectangle((0, 0), 1, 1, fc=(0.5, 0.5, 0.8, 0.3), ec="none",
                                     label="magnetic tilt derivative (-90 to 90 degrees), faint"))  # fmt: skip
    if len(M.euler):
        handles += [
            plt.Line2D([], [], marker="+", ls="", color="#006d2c", label="Euler solution, index 1: thin dyke or sill edge"),
            plt.Line2D([], [], marker="x", ls="", color="#525252", label="Euler solution, index 0: contact"),
        ]  # fmt: skip
    if len(M.attitudes):
        handles.append(plt.Line2D([], [], color="black", lw=1.1, marker="|", ms=6,
                                  label="trench attitude: strike, tick to the dip direction, dip"))  # fmt: skip
    if S.trenches:
        handles.append(plt.Line2D([], [], color=TRENCH_COLOUR, lw=2.6, label="trench"))
    if len(M.logged):
        handles.append(plt.Line2D([], [], marker="D", ls="", mfc=LOGGED_COLOUR, mec="black",
                                  label="crushed, brecciated or faulted core (drill log)"))  # fmt: skip
    if len(soil_ratios(D)):
        handles.append(plt.Line2D([], [], marker="o", ls="", mfc=SOIL_CLASSES[-1][2], mec="black",
                                  label="soil station at or over its element's fence"))  # fmt: skip
    if S.ip_lines:
        handles.append(plt.Line2D([], [], color="purple", lw=1.4, label="IP line"))
    handles += [
        plt.Line2D([], [], marker="s", ls="", mfc=colour, mec="black", label=f"{name} drilled hole")
        for colour, name in drilled_campaigns(S)
    ]
    kind = "compared" if S.settings.declared else "programme"
    handles += [
        plt.Line2D(
            [],
            [],
            color=design_colour(d),
            lw=2.6,
            marker="o",
            mec="black",
            path_effects=[pe.withStroke(linewidth=4.0, foreground="black")],
            label=f"{d['shown']} ({kind}): az {d['azimuth_grid']:.0f}, dip {d['dip']:.0f}, "
            f"{d['length']:.0f} m",
        )  # fmt: skip
        for d in S.designs
        if d["programme"]
    ]
    return handles + drill_package_trenches.trench_handles(D)


def _notes(D: PackageDrawing, bounds) -> list[str]:
    S = D.scene
    M = S.structure
    x0, x1, y0, y1 = bounds
    view = box(x0, y0, x1, y1)
    notes = []
    if len(M.pieces):
        inside = M.pieces[[view.intersects(g) for g in M.pieces.geometry]]
        chance = M.chance
        for source in LINE_STYLES:
            rows = inside[inside.source == source]
            if not len(rows):
                continue
            pairs = chance[(chance.source == source) & (chance.share > 0)] if len(chance) else []
            told = "; ".join(
                f"{pair.share:.0%} beside a {pair.beside} against {pair.chance:.0%} by chance"
                + (f" ({pair.excess:.1f} times)" if math.isfinite(pair.excess) else "")
                for pair in getattr(pairs, "itertuples", lambda: [])()
            )
            notes.append(
                f"{source}: {float(rows.length_m.sum()) / 1000:.1f} km on the map"
                + (f"; over the frame {told}." if told else ".")
            )
    notes.append(
        f"Beside: another source draws a line within {S.settings.structure_distance_m:g} m whose "
        f"strike differs by at most {S.settings.structure_azimuth_tolerance_deg:g} degrees, "
        f"compared in {S.settings.structure_piece_m:g} m pieces, over the ground the other "
        "source covers. By chance: the share when the source's lines are moved together by "
        "random shifts around the frame (a torus, 99 shifts), so a share near its chance rate "
        "says nothing of a shared structure."
    )
    if len(modelled_faults(D)):
        notes.append(
            f"Modelled faults: where each mapped fault lies {MODELLED_DEPTH_M:g} m below ground in "
            "each of the run's geological models, at the dip that model drew for it (the measured "
            "dip where one was measured), within the ellipse its offset is confined to."
        )
    if len(M.attitudes):
        trenches = ", ".join(sorted(set(M.attitudes.trench)))
        notes.append(
            f"Trench attitudes ({trenches}) are placed along the trench by the chainage written "
            "on the digitised log."
        )
    notes.append(
        f"Relief: terrain hillshade shaded on the terrain's own cells and drawn bilinearly, a picture, not data. Coordinates: EPSG:{S.epsg}. Run {S.run_id}."
    )
    return notes
