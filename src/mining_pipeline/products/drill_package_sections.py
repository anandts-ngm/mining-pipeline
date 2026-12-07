"""Vertical sections of a drill design package: along every drawn hole and along every IP line.

Each section samples the run's own block grid (targets, grades, geology) at its cells and draws
the geophysical models on a finer display grid, interpolated between the centres of their
cells (``products.section_interpolation``): an IP line's 2.5-D cells in its station and
elevation, resistivity in log10, and the magnetic and joint 3-D models' cells in three
dimensions, so chargeability, resistivity and susceptibility are drawn alike, every value,
peak and low drawn is a cell's, and nothing is smoothed. Each column's uppermost cell is drawn
up to the ground (``section_interpolation.up_to_ground``). Each pixel's containing cell, read as the drill
calculation reads the models, is kept beside the drawing for the colour stretches and the depths
of investigation, and every number quoted beside a section comes from the models' own cell
values along the hole (``core.drilling.package_scene``).
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass, field, fields
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import matplotlib.ticker
import numpy as np
from matplotlib.colors import LogNorm

from mining_pipeline.core.drilling.package_models import (
    StraightPlane,
    ip_columns,
    nice,
    num,
    sample_magnetics,
    vertical,
    within_spread,
)
from mining_pipeline.core.drilling.package_scene import (
    PackageScene,
    composite_words,
    fmt_q,
    grid_fields,
    ip_admitted,
    rng,
)
from mining_pipeline.core.ip.model_support import at_bound
from mining_pipeline.products import color_ramps, map_sheets, section_interpolation, section_panel
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_package_section_marks import (
    SectionLabel,
    draw_bodies,
    label_contour,
    metres_per_point,
    name_strips,
    place_long_labels,
)
from mining_pipeline.products.ip_section_display import (
    BASE_LINE,
    DOI_MEDIAN_STATIONS,
    FLUSH_WORDS,
    HALO,
    ThresholdMarks,
    kept_cells,
    running_median,
    section_cells,
    section_views,
    station_doi_depths,
    stretch_cells,
    threshold_bar_words,
    unmodelled_key,
)
from mining_pipeline.products.section_panel import scale_between

A4L = frame.PAGE
#: The lines kept above each of a hole section's panels for its title.
SECTION_TITLE_LINES = 3


def _section_slots():
    """Where a hole section's three panels and its key lie on its page: a. and b. side by side
    on top, c. below a. and the key below b., the panels of one size, across the page's whole
    width (``package_frame.SECTION_AREA``) less the elevation axis of a. and c. (b. shares a.'s
    elevations and draws none) and each panel's colour bar, and down it less their titles and
    the distance axes under them."""

    left = frame.LEFT + frame.x_room(frame.Y_AXIS_IN)
    bar, apart = frame.x_room(frame.BAR_IN), frame.x_room(0.1)
    width = (frame.RIGHT - left - 2 * bar - apart) / 2
    second = left + width + bar + apart
    title, below = frame.title_room(SECTION_TITLE_LINES), frame.y_room(frame.X_AXIS_IN)
    top, bottom = frame.CONTENT_TOP - title, frame.BOTTOM + below
    height = (top - bottom - below - title - frame.y_room(0.08)) / 2
    upper = top - height
    panels = (
        (left, upper, width, height),
        (second, upper, width, height),
        (left, bottom, width, height),
    )
    key = (
        second,
        frame.BOTTOM,
        frame.RIGHT - second,
        bottom + height + title - frame.BOTTOM,
    )
    return panels, key


#: A hole section's panels a., b. and c., and the place of its key.
SECTION_PANELS, SECTION_KEY = _section_slots()
# The drilled composites are geochemistry, coloured by the shared standard's palette for it.
COMPOSITE_CMAP = color_ramps.colormap("concentration")
REGION_COLOUR = "magenta"
#: The trenches of the record, in the colour every view, sheet and project draws them in.
TRENCH_COLOUR = color_ramps.TRENCH_COLOUR
# The quantity each geophysical panel draws; the shared standard gives each its own palette, so
# chargeability, resistivity and susceptibility cannot be mistaken for one another at a glance.
PANEL_QUANTITIES = {"charge": "chargeability", "rho": "resistivity", "chi": "susceptibility"}
#: Each panel's field on the section and the DOI index it fades by.
PANEL_FIELDS = {
    "charge": ("chargeability_mv_v", "doi_ip_index"),
    "rho": ("resistivity_ohm_m", "doi_dc_index"),
    "chi": ("chi", "mag_doi"),
    "mvi": ("mvi", "mvi_doi"),
}
#: The panels drawn from a 3-D magnetic model, each with the kind of model it is drawn from
#: (``package_models.MAGNETIC_FIELDS``): the scalar susceptibility, and the MVI magnetisation
#: amplitude, which a long section's susceptibility page draws below it, both in SI and on the one
#: susceptibility scale.
MAGNETIC_PANELS = {"chi": "scalar", "mvi": "mvi"}
# Susceptibility is drawn linear from 0 to the larger of this floor and the area's 98th percentile
# inside the magnetic DOI, rounded up to a clean value: weakly magnetic areas share the same scale,
# and a strongly magnetic area keeps its structure instead of saturating.
CHI_DISPLAY_FLOOR_SI = 0.005
CLEAN_STEPS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
DISPLAY_STEP_M = 2.5  # the pixel of the geophysics on every section
#: What a section page says of how its geophysics is drawn.
INTERPOLATED_WORDS = (
    "IP and magnetics interpolated between cell centres for display (bilinear in a 2.5-D "
    "section, trilinear in a 3-D model; resistivity in log10), each column's uppermost cell "
    "drawn up to the ground; the values are the models' "
    f"cells'. {FLUSH_WORDS}, or wherever no model reaches the section"
)
DOI_MEDIAN_MAG_CELLS = (
    5  # magnetics: running median over this many core-cell widths along a section
)


@dataclass
class PackageDrawing:
    """A scene and the display state every page of its package shares."""

    scene: PackageScene
    norms: dict[str, Any] = field(default_factory=dict)
    composite_norms: dict[str, LogNorm] = field(default_factory=dict)
    class_colours: dict[str, str] = field(default_factory=dict)
    mag_core_m: float = math.inf
    chi_top: float = CHI_DISPLAY_FLOOR_SI
    chi_p98: float = 0.0
    chi_display_share: float = 0.0
    #: The satellite background under the plans (``satellite_background.Background``), if any.
    background: Any = None
    #: Each joint 3-D model's chargeability fit drawn or quoted in place of the 2.5-D lines, by
    #: the model's index and the fit's scope (``drill_package_joint.joint_source``).
    joint_sources: dict[tuple[int, str], Any] = field(default_factory=dict)


def drilled_campaigns(S: PackageScene) -> list[tuple[str, str]]:
    """The campaigns of the run's drilled holes, the current drilling first, each with its
    colour (``color_ramps.hole_colour``) and name; none for a run that has no holes to draw."""

    found = sorted({h["role"] == "historical" for h in S.holes})
    return [
        (color_ramps.hole_colour(historical), "historical" if historical else "current")
        for historical in found
    ]


def _drilled_key(S: PackageScene, detail: str, drawn: Collection[bool] | None = None) -> list[Any]:
    """The key's entries for the drilled holes, one per campaign, or none for a run that has
    none to draw; where ``drawn`` is given (whether each campaign drawn is the historical one,
    :class:`PanelDrawn`), only the campaigns a page's panels draw.

    ``detail`` may name ``{composites}``: the composite length the specification declares.
    """

    words = detail.format(composites=composite_words(S))
    return [
        plt.Line2D([], [], color=colour, lw=1.0, label=f"{name} drilled hole, {words}")
        for colour, name in drilled_campaigns(S)
        if drawn is None or (name == "historical") in drawn
    ]


def design_colour(d: dict) -> str:
    """A drawn design's colour (``color_ramps.proposed_hole_colour``): a programme hole's by its
    programme rank in its run, whatever the package names it, so it is the colour the 3-D view
    records for the hole; a design option's the options' one."""

    if not d["programme"]:
        return color_ramps.proposed_hole_colour(None)
    row = d.get("row") or {}
    rank = num(row.get("run_programme_rank", row.get("programme_rank")))
    return color_ramps.proposed_hole_colour(int(rank) if math.isfinite(rank) else d["index"] + 1)


def prepare_drawing(S: PackageScene) -> PackageDrawing:
    """The shared display state: composite colour scales, rock-class colours and each IP line's
    cell index, DOI surfaces and colour stretches."""

    D = PackageDrawing(S)
    D.composite_norms = {el: LogNorm(*span) for el, span in S.composite_ranges.items()}
    D.class_colours = class_colours(S)
    prepare_ip_lines(D)
    return D


def class_colours(S: PackageScene) -> dict[str, str]:
    """Each rock class takes the colour of the map unit the run's geological model assigns to it;
    the classes without one take the shared categorical colours, in the specification's order."""

    import pyogrio

    colours: dict[str, str] = {}
    gpkg = next(iter(sorted((S.run / "02_geology").glob("*_Geological_Model_v*.gpkg"))), None)
    if gpkg is not None:
        units = pyogrio.read_dataframe(
            S.private_copy(gpkg), layer="geomodel_unit", read_geometry=False
        )
        for r in units.itertuples():
            cls = S.unit_classes.get(str(r.code))
            if (
                cls
                and cls not in colours
                and isinstance(r.colour_hex, str)
                and r.colour_hex.startswith("#")
            ):
                colours[cls] = r.colour_hex
        S.inputs.append(("geological model (units and colours)", gpkg, True))
    uncoloured = [name for name in S.class_names if name not in colours]
    colours.update(zip(uncoloured, color_ramps.categorical_colours(len(uncoloured)), strict=True))
    return colours


# ---- IP display ----------------------------------------------------------------------------------
def prepare_ip_lines(D: PackageDrawing) -> None:
    """Per IP line, its cells as drawn in its (station, elevation) plane: which holds each point
    and their centres for interpolating between them (``ip_section_display.section_cells``), its
    DOI surfaces and its colour stretches."""

    for L in D.scene.ip_lines:
        cells = L.model.cells
        L.display["cells"] = section_cells(cells)
        L.display["pinned_cells"] = int(L.set_aside.by_rule["at_resistivity_bound"].sum())
        ip_doi_surfaces(D, L)
        line_norms(D, L)


def first_exceedance_depth(depths, values, threshold) -> float:
    """The depth at which a DOI index, read downward from the surface, first exceeds ``threshold``.

    Linear between the samples either side; 0 where the index already exceeds it at the top; the
    deepest finite sample where it never does.
    """

    values = np.asarray(values, float)
    finite = np.isfinite(values)
    if not finite.any():
        return np.nan
    above = np.flatnonzero(finite & (values > threshold))
    if not len(above):
        return float(depths[finite][-1])
    i = int(above[0])
    if i == 0 or not finite[i - 1]:
        return float(depths[i])
    f = (threshold - values[i - 1]) / (values[i] - values[i - 1])
    return float(depths[i - 1] + f * (depths[i] - depths[i - 1]))


def deepest_admitted_depth(depths, values, threshold) -> float:
    """The deepest depth at which a DOI index is still at or below ``threshold``, read up from the
    bottom.

    Linear between the samples either side; 0 where no sample is admitted; the deepest finite
    sample where the index stays admitted to the bottom.
    """

    values = np.asarray(values, float)
    finite = np.isfinite(values)
    admitted = np.flatnonzero(finite & (values <= threshold))
    if not len(admitted):
        return 0.0
    i = int(admitted[-1])
    if i + 1 >= len(values) or not finite[i + 1]:
        return float(depths[i])
    f = (threshold - values[i]) / (values[i + 1] - values[i])
    return float(depths[i] + f * (depths[i + 1] - depths[i]))


def doi_depth(D: PackageDrawing, depths, values, threshold) -> float:
    """The depth of investigation of one column under the chosen rule (``doi_surface``)."""

    if D.scene.settings.doi_surface == "top-down":
        return first_exceedance_depth(depths, values, threshold)
    return deepest_admitted_depth(depths, values, threshold)


def ip_doi_surfaces(D: PackageDrawing, L) -> None:
    """Per line: the depth of investigation at every electrode station by the drill calculation's
    own rule (``geophysics.ip.member_doi``), at the threshold and at the end of the fade band, each
    smoothed by a running median over DOI_MEDIAN_STATIONS stations.

    The drawing is full-colour above the first surface, fades to the floor between the two, and
    the first is the single DOI line, so the picture has no islands of passing and failing cells.
    Both IP panels use the one surface, as the calculation admits a section cell once for both.
    """

    S = D.scene
    if L.stations is not None and len(L.stations):
        stations = L.stations.station_m.to_numpy(float)
    else:
        stations = np.arange(L.electrode_from, L.electrode_to + 0.1, 50.0)
    stations = stations[(stations >= L.electrode_from) & (stations <= L.electrode_to)]
    cells = L.model.cells
    surface: dict[Any, Any] = {"stations": stations}
    for key, level in (
        ("top", S.ip_doi_level),
        ("pale", S.ip_doi_level + S.settings.doi_fade_band),
    ):
        raw = station_doi_depths(
            cells, ip_admitted(S, cells, level), stations, S.settings.doi_surface
        )
        surface[(key, "raw")] = raw
        surface[key] = running_median(raw, DOI_MEDIAN_STATIONS)
    L.display["doi_surface"] = surface


def doi_ramp(depth, top, pale, floor):
    """Opacity by depth below the ground: full to ``top``, falling linearly to ``floor`` at
    ``pale`` and below."""

    span = np.maximum(pale - top, 1.0)
    return 1.0 - np.clip((depth - top) / span, 0.0, 1.0) * (1.0 - floor)


#: The IP fields a section reads, each pixel its containing cell's.
IP_SECTION_FIELDS = ("chargeability_mv_v", "resistivity_ohm_m", "doi_ip_index", "doi_dc_index")
#: The IP fields a section draws, each also interpolated between cell centres under
#: ``<field>_display``.
IP_DRAWN_FIELDS = ("chargeability_mv_v", "resistivity_ohm_m")


def ip_section_cells(D: PackageDrawing, e, n, z, only: int | None = None):
    """The IP fields on a section grid (rows of elevations z under columns at e, n): each pixel
    the value of the model cell that contains it, and the drawn chargeability and resistivity
    (``<field>_display``) interpolated between the line's cell centres in its station
    and elevation, resistivity in log10 (``ip_section_display.SectionCells``), each column's
    uppermost cell drawn up to the package's ground there, every pixel the ground line crosses
    whole for the panel to clip at the line (``ip_section_display.clip_to_ground``).

    Each column takes the nearest line whose lateral support reaches it, as the drill calculation
    does, and only stations inside that line's electrode spread; a line's values are interpolated
    among its own cells only. Given ``only`` (an index into the scene's IP lines), the section
    draws that line alone, the columns another line would take holding no model. A pixel is read
    at its station and at its elevation less the line's datum shift there (``IPModel.shift``: the
    package's ground less the model's surface), so the model's top meets the ground the holes are
    drawn on, as the drill calculation reads it.
    """

    S = D.scene
    pick, station, _ = ip_columns(S.ip_lines, S.lateral, e, n)
    if only is not None:
        pick = np.where(pick == only, pick, -1)
    inside = within_spread(S.ip_lines, pick, station)
    names = (
        *IP_SECTION_FIELDS,
        *(f"{name}_display" for name in IP_DRAWN_FIELDS),
        "alpha:doi_ip_index",
        "alpha:doi_dc_index",
    )
    out = {name: np.full(z.shape, np.nan) for name in names}
    out.update(
        {f"line:{name}": np.full(z.shape[1], np.nan) for name in ("doi_ip_index", "doi_dc_index")}
    )
    drawn = np.full(pick.shape, -1)
    for k, L in enumerate(S.ip_lines):
        cols = (pick == k) & inside
        if not cols.any():
            continue
        drawn[cols] = k
        line_ground = S.ground(*L.line.xy(station[cols]))
        depth = line_ground[None, :] - z[:, cols]
        model_z = z[:, cols] - L.model.shift(station[cols])[None, :]
        shown, own = L.display["cells"].values(IP_SECTION_FIELDS, station[cols][None, :], model_z)
        for name in IP_SECTION_FIELDS:
            out[name][:, cols] = own[name]
        for name in IP_DRAWN_FIELDS:
            out[f"{name}_display"][:, cols] = shown[name]
        surface = L.display["doi_surface"]
        top = np.interp(station[cols], surface["stations"], surface["top"])
        pale = np.interp(station[cols], surface["stations"], surface["pale"])
        for name in ("doi_ip_index", "doi_dc_index"):
            out[f"alpha:{name}"][:, cols] = doi_ramp(
                depth, top[None, :], pale[None, :], S.settings.doi_fade_floor
            )
            out[f"line:{name}"][cols] = line_ground - top
    ground = S.ground(e, n)
    for name in IP_DRAWN_FIELDS:
        out[f"{name}_display"] = section_interpolation.up_to_ground(
            out[f"{name}_display"], out[name], z, ground, reach=DISPLAY_STEP_M / 2
        )
    return out, drawn


def magnetic_panels(S: PackageScene) -> list[str]:
    """The panels of a long section's susceptibility page, top to bottom (:data:`MAGNETIC_PANELS`):
    the scalar model's susceptibility, then the MVI model's magnetisation amplitude where the
    specification reads an MVI model; none where no scalar model covers the area, which has no
    such page."""

    if not S.mag_paths:
        return []
    return ["chi", *(["mvi"] if S.mvi_paths else [])]


def section_magnetics(
    D: PackageDrawing, requests: dict[str, np.ndarray], kind: str = "chi"
) -> dict[str, dict]:
    """The value of the magnetic panel ``kind``'s models (:data:`MAGNETIC_PANELS`) and their DOI
    index at every requested point: the value of the finest model cell that contains it, read as
    the drill calculation reads the magnetic models (``package_models.sample_magnetics``), with
    that cell's model, number and centre, which :meth:`Section.take_magnetics` interpolates the
    drawing between. The finest cell any point reads sets ``mag_core_m``, the cell the magnetic
    DOI line's running median is measured in."""

    S = D.scene
    paths = S.mag_paths if kind == "chi" else S.mvi_paths
    out = sample_magnetics(paths, requests, kind=MAGNETIC_PANELS[kind], cells=True)
    sizes = np.concatenate([np.asarray(item["size"], float) for item in out.values()] or [[]])
    sizes = sizes[np.isfinite(sizes) & (sizes > 0)]
    if len(sizes):
        D.mag_core_m = min(D.mag_core_m, float(np.cbrt(sizes.min())))
    return out


def take_section_magnetics(
    D: PackageDrawing, sections: list[Section], longs: list[Section]
) -> None:
    """The magnetic models of a package's hole sections (``sections``) and long sections
    (``longs``), each kind read once for all of them (:func:`section_magnetics`): the scalar
    susceptibility on every section, and on the long sections also the MVI magnetisation
    amplitude where the specification reads an MVI model, which only their susceptibility pages
    draw (:func:`magnetic_panels`)."""

    every = [*sections, *longs]
    points = {str(i): sec.mag_points for i, sec in enumerate(every) if sec.mag_points is not None}
    found = {"chi": section_magnetics(D, points)}
    along = {key: value for key, value in points.items() if int(key) >= len(sections)}
    for kind in magnetic_panels(D.scene)[1:]:
        found[kind] = section_magnetics(D, along, kind)
    for key in points:
        every[int(key)].take_magnetics(
            {kind: read[key] for kind, read in found.items() if key in read}
        )


class Section:
    """A vertical section on a plane with xy() and project(): a straight plane through a collar,
    or an IP line.

    The run's own cells (target, grade, geology) are sampled on the section's grid; the
    geophysical models are drawn on a finer display grid, interpolated between their cell
    centres (``<field>_display``), beside each pixel's containing cell's value. A section along
    an IP line draws that line's 2.5-D model alone (``ip_only``, its index among the scene's
    lines): past its ends it holds no model, however near another line passes.
    """

    def __init__(self, D: PackageDrawing, name: str, plane, xs, zs, limits=None, ip_only=None):
        S = D.scene
        self.D, self.name, self.plane = D, name, plane
        self.xs, self.zs = np.asarray(xs, float), np.asarray(zs, float)
        # What its panels show (x0, x1, z0, z1): its grid, or a window fitted to their shape.
        self.limits = limits or (self.xs[0], self.xs[-1], self.zs[0], self.zs[-1])
        e, n = plane.xy(self.xs)
        self.e, self.n = np.asarray(e, float), np.asarray(n, float)
        self.ground = S.ground(self.e, self.n)
        self.X, self.Z = np.meshgrid(self.xs, self.zs)
        self.air = self.ground[None, :] < self.Z
        E = np.broadcast_to(self.e[None, :], self.X.shape)
        N = np.broadcast_to(self.n[None, :], self.X.shape)
        values = grid_fields(S, E.ravel(), N.ravel(), self.Z.ravel())
        values.pop("geo_probs")
        self.fields = {k: v.reshape(self.X.shape) for k, v in values.items()}
        self.ip_pick, _, self.ip_offset = ip_columns(S.ip_lines, S.lateral, self.e, self.n)
        if ip_only is not None:
            self.ip_pick = np.where(self.ip_pick == ip_only, self.ip_pick, -1)
        for key, v in self.fields.items():
            v[self.air] = (
                0.0 if key in ("region", "union") else (-1.0 if key == "geo_class" else np.nan)
            )
        self.fxs = np.arange(self.xs[0], self.xs[-1] + 1e-6, DISPLAY_STEP_M)
        self.fzs = np.arange(self.zs[0], self.zs[-1] + 1e-6, DISPLAY_STEP_M)
        fe, fn = plane.xy(self.fxs)
        fe, fn = np.asarray(fe, float), np.asarray(fn, float)
        FX, FZ = np.meshgrid(self.fxs, self.fzs)
        self.fground = S.ground(fe, fn)
        self.fair = self.fground[None, :] < FZ
        self.fine, self.fine_pick = ip_section_cells(D, fe, fn, FZ, ip_only)
        # What each column's IP is drawn from: the IP lines its picks index, or the joint 3-D
        # models drawn in their place (``drill_package_joint``), which also name the panels.
        self.ip_sources: list[Any] = S.ip_lines
        self.ip_words: dict[str, str] = {}
        # The chargeable thresholds of a chargeability panel drawing several sources, which its
        # page writes beside the key (:func:`threshold_note`).
        self.threshold_note = ""
        # Where each 2.5-D line crosses the plane inside a joint 3-D model drawn in its place
        # (``drill_package_joint``), as (position along the section, line id).
        self.crossings: list[tuple[float, str]] = []
        # The drawn fields keep the pixels the ground line crosses, which the panels clip at it.
        for key, v in self.fine.items():
            if v.ndim == 2 and not key.endswith("_display"):
                v[self.fair] = np.nan
        FE, FN = np.broadcast_to(fe[None, :], FX.shape), np.broadcast_to(fn[None, :], FX.shape)
        self.mag_points: np.ndarray | None = np.c_[FE[~self.fair], FN[~self.fair], FZ[~self.fair]]
        self.labels: list[SectionLabel] = []

    def take_magnetics(self, sampled: dict[str, dict]) -> None:
        """Each magnetic model's value and DOI index at the section's ground pixels, by panel
        (:func:`section_magnetics`, :data:`MAGNETIC_PANELS`): each pixel's containing cell under
        the panel's field and DOI index (``PANEL_FIELDS``: ``chi`` and ``mag_doi`` for the scalar
        susceptibility, ``mvi`` and ``mvi_doi`` for the MVI amplitude), and the field drawn under
        ``<field>_display``, interpolated in three dimensions between the centres of the models'
        cells around the section, each model's among its own
        (``section_interpolation.cut_cells``), each column's uppermost cell drawn up to the
        ground; and each model's own depth of investigation by the one rule, its own DOI index at
        ``mag_doi_level`` (``alpha:<doi>``, ``line:<doi>``)."""

        D = self.D
        S = D.scene
        assert self.mag_points is not None, "a section takes its magnetics once"
        depth = self.fground[None, :] - self.fzs[:, None]
        core = D.mag_core_m if np.isfinite(D.mag_core_m) else 25.0
        window = max(1, int(round(DOI_MEDIAN_MAG_CELLS * core / DISPLAY_STEP_M)) | 1)
        for kind, found in sampled.items():
            name, doi = PANEL_FIELDS[kind]
            for key, source in ((name, "chi"), (doi, "doi")):
                values = np.full(self.fair.shape, np.nan)
                values[~self.fair] = found[source]
                self.fine[key] = values
            held = np.asarray(found["model"]) >= 0
            shown = np.full(held.shape, np.nan)
            shown[held] = section_interpolation.cut_cells(
                self.mag_points[held], found["model"][held], found["cell"][held],
                found["around"], ("chi",),
            )["chi"]  # fmt: skip
            drawn = np.full(self.fair.shape, np.nan)
            drawn[~self.fair] = shown
            # A model's air cells hold no value, so a column's uppermost cell is the uppermost
            # that holds one.
            self.fine[f"{name}_display"] = section_interpolation.up_to_ground(
                drawn, self.fine[name], self.fzs, self.fground, reach=DISPLAY_STEP_M / 2
            )
            # The depth of investigation, read down each column from the ground and smoothed
            # along the section by a running median over DOI_MEDIAN_MAG_CELLS core-cell widths,
            # as the IP surface is along its line.
            surfaces = {}
            for key, level in (
                ("top", S.mag_doi_level),
                ("pale", S.mag_doi_level + S.settings.doi_fade_band),
            ):
                raw = []
                for j in range(len(self.fxs)):
                    rows = np.flatnonzero(~self.fair[:, j])[::-1]
                    raw.append(
                        doi_depth(D, depth[rows, j], self.fine[doi][rows, j], level)
                        if len(rows)
                        else np.nan
                    )
                surfaces[key] = running_median(raw, window)
            self.fine[f"alpha:{doi}"] = doi_ramp(
                depth,
                surfaces["top"][None, :],
                surfaces["pale"][None, :],
                S.settings.doi_fade_floor,
            )
            self.fine[f"alpha:{doi}"][self.fair] = np.nan
            self.fine[f"line:{doi}"] = self.fground - surfaces["top"]
        self.mag_points = None

    @property
    def extent(self):
        dx, dz = self.xs[1] - self.xs[0], self.zs[1] - self.zs[0]
        return (
            self.xs[0] - dx / 2,
            self.xs[-1] + dx / 2,
            self.zs[0] - dz / 2,
            self.zs[-1] + dz / 2,
        )

    @property
    def fine_extent(self):
        h = DISPLAY_STEP_M / 2
        return (self.fxs[0] - h, self.fxs[-1] + h, self.fzs[0] - h, self.fzs[-1] + h)


def section_for(D: PackageDrawing, d: dict) -> Section:
    """The hole's section, from behind its collar past its end and below its foot, reaching
    further along or deeper to fill its panels at true scale."""

    reach = d["length"] * math.cos(math.radians(abs(d["dip"])))
    depth = d["length"] * math.sin(math.radians(abs(d["dip"])))
    xs = np.arange(-100.0, reach + 150.0 + 0.1, 5.0)
    plane = StraightPlane(d["collar"][0], d["collar"][1], d["azimuth_grid"])
    e, n = plane.xy(xs)
    ground = D.scene.ground(e, n)
    z1 = 10 * math.ceil((np.nanmax(ground) + 30) / 10)
    z0 = 10 * math.floor((np.nanmin(ground) - max(depth + 120.0, 250.0)) / 10)
    ((x0, x1, z0, z1), *_) = section_views([(xs[0], xs[-1], z0, z1)] * 3, SECTION_PANELS, A4L)
    steps = (np.arange(x0, x1 + 5.0, 5.0), np.arange(z1, z0 - 5.0, -5.0)[::-1])
    return Section(D, d["name"], plane, *steps, limits=(x0, x1, z0, z1))


# ---- colour scales ---------------------------------------------------------------------------------
def clean_up(value: float) -> float:
    """The smallest clean value (1, 1.5, 2, 2.5, 3, 4, 5, 6 or 8 times a power of ten) at or above
    ``value``."""

    if not value > 0:
        return 0.0
    decade = 10.0 ** math.floor(math.log10(value))
    return next(step * decade for step in CLEAN_STEPS if step * decade >= value * (1 - 1e-9))


def build_norms(D: PackageDrawing, sections: list[Section]) -> None:
    """The package's colour scales of a panel that no IP model of its own fills, and of
    susceptibility: linear from zero to the larger of ``CHI_DISPLAY_FLOOR_SI`` and the 98th
    percentile of the cells inside the magnetic depth of investigation, rounded up."""

    S = D.scene
    charge = (
        np.concatenate([L.model.cells.chargeability_mv_v.to_numpy(float) for L in S.ip_lines])
        if S.ip_lines
        else np.array([10.0])
    )
    rho = (
        np.concatenate([L.model.cells.resistivity_ohm_m.to_numpy(float) for L in S.ip_lines])
        if S.ip_lines
        else np.array([10.0, 1000.0])
    )
    chi = (
        np.concatenate(
            [
                sec.fine["chi"][np.nan_to_num(sec.fine["mag_doi"], nan=9.0) <= S.mag_doi_level]
                for sec in sections
            ]
        )
        if sections
        else np.zeros(0)
    )
    chi = chi[np.isfinite(chi)]
    D.chi_p98 = float(np.percentile(chi, 98)) if len(chi) else 0.0
    D.chi_top = max(CHI_DISPLAY_FLOOR_SI, clean_up(D.chi_p98))
    D.chi_display_share = float(np.mean(chi > D.chi_top)) if len(chi) else 0.0
    D.norms = {
        "chargeability_mv_v": scale_between(
            "chargeability", "mV/V", 0.0,
            max(20.0, 5 * math.ceil(np.nanpercentile(charge, 99) / 5)),
        ),
        "resistivity_ohm_m": scale_between(
            "resistivity", "ohm m", nice(max(np.nanpercentile(rho, 2), 1e-3), False),
            nice(np.nanpercentile(rho, 98), True),
        ),
        "chi": scale_between("susceptibility", "SI", 0.0, D.chi_top),
    }  # fmt: skip


def line_norms(D: PackageDrawing, L) -> None:
    """A line's own colour stretch: chargeability linear from the 2nd to the 98th percentile of its
    cells inside the electrode spread and the IP depth of investigation; resistivity in log10 over
    the same percentiles of its cells. Cells held at a resistivity bound are drawn with their model
    values but take no part in either stretch, so a limit value such as 0.1 ohm m saturates at the
    end of the scale instead of compressing it."""

    S = D.scene
    cells = L.model.cells
    chosen = stretch_cells(
        kept_cells(cells, L.electrode_from, L.electrode_to, L.bounds),
        ip_admitted(S, cells, S.ip_doi_level),
    )
    L.display["stretch"] = (
        cells.chargeability_mv_v[chosen].to_numpy(float),
        cells.resistivity_ohm_m[chosen].to_numpy(float),
    )
    L.display["charge_scale"], L.display["rho_scale"] = ip_scales(*L.display["stretch"])


#: Each IP panel's colour scale in a source's ``display``.
SCALE_KEYS = {"charge": "charge_scale", "rho": "rho_scale"}


def panel_scale(sec: Section, picked: list[int], kind: str) -> color_ramps.ColorScale:
    """The one colour stretch of an IP panel drawing the sources ``picked`` (indices into
    ``Section.ip_sources``): a source's own where it draws one, the same as its long section
    and the IP package draw, else one over the 2nd to the 98th percentile of the values the
    panel draws (:func:`drawn_stretch`), so one colour is one value in every strip and the
    strips' colours spread over what the page shows rather than over every line's whole
    section."""

    if len(picked) == 1:
        return sec.ip_sources[picked[0]].display[SCALE_KEYS[kind]]
    return ip_scales(*drawn_stretch(sec, picked))[0 if kind == "charge" else 1]


def drawn_stretch(sec: Section, picked: list[int]) -> tuple[np.ndarray, np.ndarray]:
    """The chargeability and resistivity that set the stretch of an IP panel drawing several
    sources: the cells' own values at the pixels the panel draws of them inside its window and
    above each source's depth of investigation (where it is drawn in full colour), less those
    whose cell its run held at a resistivity bound; every drawn pixel where the depth of
    investigation admits too few (``ip_section_display.stretch_cells``). A pixel stands for the
    cell it lies in, so each cell counts by the area it is drawn over."""

    picks = np.asarray(sec.fine_pick)
    x0, x1, z0, z1 = sec.limits
    columns = np.isin(picks, picked) & (sec.fxs >= x0) & (sec.fxs <= x1)
    rows = (sec.fzs >= z0) & (sec.fzs <= z1)
    charge, rho = sec.fine["chargeability_mv_v"], sec.fine["resistivity_ohm_m"]
    drawn = rows[:, None] & columns[None, :] & np.isfinite(charge) & np.isfinite(rho)
    held = np.array(sec.fine.get("joint_held", np.zeros(drawn.shape, bool)), bool)
    for k in picked:
        bounds = getattr(sec.ip_sources[k], "bounds", None)
        if bounds is not None:
            held |= (picks == k)[None, :] & at_bound(rho, bounds.resistivity_ohm_m)
    keep = drawn & ~held if (drawn & ~held).any() else drawn
    inside = np.nan_to_num(sec.fine["alpha:doi_ip_index"], nan=0.0) >= 1.0 - 1e-9
    chosen = stretch_cells(keep, inside)
    return charge[chosen], rho[chosen]


def ip_scales(charge, rho) -> tuple[color_ramps.ColorScale, color_ramps.ColorScale]:
    """The colour stretches of chargeability, linear, and resistivity, in log10, each over the
    2nd to the 98th percentile of the values given."""

    low, high = color_ramps.stretch_limits(np.asarray(charge, float))
    rho = np.asarray(rho, float)
    rho_low, rho_high = (
        float(10.0**v) for v in np.percentile(np.log10(np.maximum(rho, 1e-6)), [2, 98])
    )
    return (
        scale_between("chargeability", "mV/V", low, high),
        scale_between("resistivity", "ohm m", rho_low, max(rho_high, 1.01 * rho_low)),
    )


def tidy_log_bar(bar, size: float) -> None:
    """A log colour bar with a few labelled decades, so a narrow range does not label every minor
    tick."""

    lo, hi = float(bar.norm.vmin), float(bar.norm.vmax)
    decades = [10.0**k for k in range(math.ceil(math.log10(lo)), math.floor(math.log10(hi)) + 1)]
    ticks = decades if len(decades) >= 2 else sorted({lo, *decades, hi})
    bar.set_ticks(ticks)
    bar.set_ticklabels([map_sheets.tick_label(t, digits=2) for t in ticks])
    axis = bar.ax.xaxis if bar.orientation == "horizontal" else bar.ax.yaxis
    axis.set_minor_formatter(matplotlib.ticker.NullFormatter())
    bar.ax.tick_params(labelsize=size)


# ---- drawing -------------------------------------------------------------------------------------
def cuts_volumes(sec: Section) -> bool:
    """Whether the section cuts a target volume, which :func:`draw_regions` outlines."""

    return bool((np.nan_to_num(sec.fields["region"]) > 0).any())


def draw_regions(ax, D: PackageDrawing, sec: Section, *, label=True) -> bool:
    """The target volumes the section cuts, outlined and named; returns whether it cuts any."""

    if not cuts_volumes(sec):
        return False
    ranks = np.nan_to_num(sec.fields["region"]).astype(int)
    ax.contour(
        sec.xs,
        sec.zs,
        (ranks > 0).astype(float),
        levels=[0.5],
        colors=REGION_COLOUR,
        linewidths=1.6,
        zorder=6,
    )
    if not label:
        return True
    # Neighbouring volumes can share a top level; a label that would cover another is lifted above it.
    per_point = metres_per_point(ax)
    height = 5.8 * 1.5 * per_point
    placed: list[tuple[float, float, float]] = []
    for rank in sorted(set(ranks[ranks > 0].ravel())):
        zi, xi = np.nonzero(ranks == rank)
        volume = D.scene.volume_by_rank.get(int(rank))
        text = f"{volume['name']} ({volume['region_id']})" if volume else f"TV{rank:02d}"
        x, z = float(sec.xs[xi].mean()), float(sec.zs[zi].max()) + 8.0
        width = len(text) * 5.8 * 0.62 * per_point
        while any(abs(x - x0) < (width + w0) / 2 and abs(z - z0) < height for x0, z0, w0 in placed):
            z += height
        placed.append((x, z, width))
        ax.text(
            x,
            z,
            text,
            color="darkmagenta",
            fontsize=5.8,
            fontweight="bold",
            ha="center",
            va="bottom",
            zorder=15,
            path_effects=HALO,
        )
    return True


def draw_hole_strips(ax, D: PackageDrawing, h: dict, x, z, spacing: float) -> None:
    """Composite strips beside a drilled hole, one per element, on the geochemistry palette."""

    S = D.scene
    for j, el in enumerate(S.elements):
        norm = D.composite_norms.get(el)
        comps = S.composites[(S.composites.hole_id == h["hole_id"]) & (S.composites.element == el)]
        if norm is None or not len(comps):
            continue
        offset = spacing * (j + 1.5)
        low, high = float(norm.vmin or 0.0), float(norm.vmax or 1.0)
        for r in comps.to_dict("records"):
            ends = (num(r["from_m"]), num(r["to_m"]))
            xs = np.interp(ends, h["md"], x) + offset
            zs = np.interp(ends, h["md"], z)
            colour = COMPOSITE_CMAP(norm(min(max(num(r["value"]), low), high)))
            ax.plot(
                xs,
                zs,
                color=colour,
                lw=spacing / metres_per_point(ax) * 0.8,
                solid_capstyle="butt",
                zorder=8,
            )
        top = float(np.interp(0.0, h["md"], z))
        ax.text(
            float(np.interp(0.0, h["md"], x)) + offset,
            top + 2.0,
            el,
            fontsize=4.6,
            ha="center",
            va="bottom",
            zorder=9,
            path_effects=HALO,
        )


def draw_historical(
    ax, D: PackageDrawing, sec: Section, window: float, *, long_section=False
) -> set[bool]:
    """The drilled holes within ``window`` of the section with their composites; returns the
    campaigns drawn, each as whether it is the historical one."""

    spacing = 3.2 * metres_per_point(ax)
    campaigns: set[bool] = set()
    for h in D.scene.holes:
        x, o = sec.plane.path(h["te"], h["tn"])
        view = (x >= sec.xs[0]) & (x <= sec.xs[-1]) & (np.abs(o) <= window)
        if not view.any():
            continue
        campaigns.add(h["role"] == "historical")
        colour = color_ramps.hole_colour(h["role"] == "historical")
        ax.plot(x, h["tz"], color="white", lw=2.6, zorder=7, solid_capstyle="butt")
        ax.plot(x, h["tz"], color=colour, lw=1.0, zorder=8)
        draw_hole_strips(ax, D, h, x, h["tz"], spacing)
        side = f"{np.abs(o[view]).min():.0f} m off"
        # A long section stacks its labels in rows above the ground (:func:`place_long_labels`);
        # a hole's section places them clear of its other words (:func:`place_section_labels`).
        sec.labels.append(
            SectionLabel(
                float(x[0]),
                float(h["tz"][0]),
                f"{h['hole_id']} ({side}, {h['length']:.1f} m)"
                if long_section
                else f"{h['hole_id']} ({side})",
                colour if long_section else "black",
                5.6 if long_section else 5.5,
            )
        )
    return campaigns


def trench_points(T: dict, step: float = 1.0):
    """Points every ``step`` m along a trench with their logged chainage (the log's length spread
    over the line)."""

    geometry = T["geometry"]
    along = np.r_[np.arange(0.0, geometry.length, step), geometry.length]
    xy = np.array([geometry.interpolate(a).coords[0] for a in along])
    return xy[:, 0], xy[:, 1], along * (T["length"] / geometry.length)


def draw_trenches(
    ax, D: PackageDrawing, sec: Section, window: float, *, long_section=False
) -> bool:
    """The trenches within ``window`` of the section, their logged zones in colour; returns
    whether it draws any."""

    drawn = False
    for T in D.scene.trenches:
        e, n, chainage = trench_points(T)
        x, o = sec.plane.path(e, n)
        view = (x >= sec.xs[0]) & (x <= sec.xs[-1]) & (np.abs(o) <= window)
        if not view.any():
            continue
        drawn = True
        z = np.interp(x, sec.xs, sec.ground) + 4.0
        ax.plot(
            np.where(view, x, np.nan),
            z,
            color=TRENCH_COLOUR,
            lw=3.2,
            solid_capstyle="butt",
            zorder=9,
        )
        for a, b, _, colour in T["zones"]:
            sel = view & (chainage >= a) & (chainage <= b)
            ax.plot(
                np.where(sel, x, np.nan), z, color=colour, lw=3.2, solid_capstyle="butt", zorder=9.5
            )
        first = int(np.flatnonzero(view)[0])
        label = f"{T['id']} trench ({np.abs(o[view]).min():.0f} m off)"
        sec.labels.append(
            SectionLabel(
                float(x[first]), float(z[first]), label, TRENCH_COLOUR, 5.6 if long_section else 5.5
            )
        )
    return drawn


def envelope(sec: Section, d: dict):
    """The deviation envelope in the section: p5-p95 of the drawn paths across the planned path."""

    paths, depths = d["paths"], d["path_depths"]
    a, p = math.radians(d["azimuth_grid"]), math.radians(abs(d["dip"]))
    e0, n0, z0 = d["collar"]
    nominal = np.c_[
        e0 + depths * math.cos(p) * math.sin(a),
        n0 + depths * math.cos(p) * math.cos(a),
        z0 - depths * math.sin(p),
    ]
    # Every path is laid along the one tangent the hole's own trace is drawn along
    # (:func:`draw_design`), so the envelope stands round the trace as drawn.
    tangent = sec.plane.tangent(d["e"], d["n"])
    xn = tangent.along(nominal[:, 0], nominal[:, 1])
    zn = nominal[:, 2]
    xk = tangent.along(paths[:, :, 0].ravel(), paths[:, :, 1].ravel())
    xk, zk = xk.reshape(paths.shape[:2]), paths[:, :, 2]
    dx, dz = np.gradient(xn), np.gradient(zn)
    length = np.hypot(dx, dz)
    length[length == 0] = 1.0
    nx, nz = -dz / length, dx / length
    across = (xk - xn) * nx + (zk - zn) * nz
    lo, hi = np.percentile(across, 5, axis=0), np.percentile(across, 95, axis=0)
    return np.r_[np.c_[xn + hi * nx, zn + hi * nz], np.c_[xn + lo * nx, zn + lo * nz][::-1]]


def at_md(sec: Section, d: dict, value: float):
    x, _ = sec.plane.path(d["e"], d["n"])
    return float(np.interp(value, d["md"], x)), float(np.interp(value, d["md"], d["z"]))


def draw_design(ax, sec: Section, d: dict, *, own, window, long_section=False, thin=False) -> bool:
    """The designed hole ``d`` where it passes within ``window`` of the section: thick with its
    deviation envelope (its own section's, or any on a long section), thin as an option;
    returns whether it is drawn."""

    x, o = sec.plane.path(d["e"], d["n"])
    view = (x >= sec.xs[0]) & (x <= sec.xs[-1]) & (np.abs(o) <= window)
    if not view.any():
        return False
    xv, zv = np.where(view, x, np.nan), np.where(view, d["z"], np.nan)
    colour = design_colour(d)
    if thin:
        ax.plot(
            xv,
            zv,
            color=colour,
            lw=0.6,
            alpha=0.8,
            zorder=10,
            path_effects=[pe.withStroke(linewidth=1.0, foreground="0.3")],
        )
        return True
    # The best hole (green) is never hidden: its envelope lies over every other envelope and its
    # trace, ticks and labels over every other hole's, whichever page the section belongs to. The
    # value boxes (z 16) stay on top.
    lift = 2.5 if d["best"] else 0.0
    if own or long_section:
        poly = envelope(sec, d)
        ax.fill(poly[:, 0], poly[:, 1], color="0.45", alpha=0.35, lw=0, zorder=9 + lift / 5)
        ax.plot(poly[:, 0], poly[:, 1], color="0.25", lw=0.4, zorder=9 + lift / 5)
    style = "-" if own or long_section else (0, (4, 2))
    ax.plot(
        xv,
        zv,
        color=colour,
        lw=2.0,
        ls=style,
        zorder=12 + lift,
        path_effects=[pe.withStroke(linewidth=3.4, foreground="black")],
    )
    entry, exit_ = d["entry"][1], d["exit"][1]
    if np.isfinite(entry) and np.isfinite(exit_) and exit_ > entry:
        sel = (d["md"] >= entry) & (d["md"] <= exit_)
        ax.plot(
            xv[sel],
            zv[sel],
            color=colour,
            lw=4.6,
            solid_capstyle="butt",
            zorder=12 + lift,
            path_effects=[pe.withStroke(linewidth=6.0, foreground="black")],
        )
    span_x = abs(sec.xs[-1] - sec.xs[0])
    tick = min(0.022 * span_x, 14.0)
    a = math.radians(abs(d["dip"]))
    for value in [*d["entry"][::2], *d["exit"][::2]]:
        if np.isfinite(value):
            px, pz = at_md(sec, d, value)
            # The tick stands across the hole; in a section along the hole its direction is
            # (cos dip, -sin dip).
            ux, uz = math.sin(a), math.cos(a)
            ax.plot(
                [px - ux * tick, px + ux * tick],
                [pz - uz * tick, pz + uz * tick],
                color="black",
                lw=1.1,
                zorder=13 + lift,
            )
    if own:
        for mark in range(50, int(d["length"]) + 1, 50):
            k = int(np.argmin(np.abs(d["md"] - mark)))
            ax.plot(x[k], d["z"][k], "o", ms=2.3, color="black", zorder=13 + lift)
            ax.annotate(
                str(mark),
                (x[k], d["z"][k]),
                xytext=(-9, -2),
                textcoords="offset points",
                fontsize=5.0,
                ha="right",
                path_effects=HALO,
                zorder=13 + lift,
            )
    if long_section:
        side = f"{np.abs(o[view]).min():.0f}-{np.abs(o[view]).max():.0f} m off"
        sec.labels.append(
            SectionLabel(float(x[0]), float(d["z"][0]), f"{d['name']} ({side})", "black", 5.8)
        )
    elif not own:
        last = int(np.flatnonzero(view)[-1])
        sec.labels.append(
            SectionLabel(
                float(x[last]),
                float(d["z"][last]),
                f"{d['name']} ({np.abs(o[view]).min():.0f} m off)",
                "black",
                5.3,
            )
        )
    return True


def annotate_intervals(ax, sec: Section, d: dict) -> None:
    """Entry and exit p10/p50/p90 along the hole and in vertical depth, pointing at the p50 points."""

    dip = d["dip"]
    for key, values, anchor in (
        ("entry", d["entry"], (0.98, 0.40)),
        ("exit", d["exit"], (0.98, 0.06)),
    ):
        if not np.isfinite(values[1]):
            continue
        px, pz = at_md(sec, d, values[1])
        text = (
            f"{key} p10/p50/p90\n{fmt_q(values)} m along\n{fmt_q(vertical(values, dip))} m vertical\n"
            f"RL {fmt_q(d['collar'][2] - vertical(values, dip))}"
        )
        ax.annotate(
            text,
            (px, pz),
            xytext=anchor,
            textcoords="axes fraction",
            fontsize=5.0,
            ha="right",
            va="bottom",
            zorder=16,
            bbox={
                "boxstyle": "round,pad=0.25",
                "fc": "white",
                "ec": "0.4",
                "lw": 0.5,
                "alpha": 0.92,
            },
            arrowprops={"arrowstyle": "-", "color": "0.2", "lw": 0.6},
        )


def annotate_value(ax, sec: Section, d: dict, text: str, anchor) -> None:
    if not text or not d["zone"].any():
        return
    px, pz = at_md(sec, d, (d["entry"][1] + d["exit"][1]) / 2)
    ax.annotate(
        text,
        (px, pz),
        xytext=anchor,
        textcoords="axes fraction",
        fontsize=5.2,
        ha="right",
        va="bottom",
        zorder=16,
        bbox={"boxstyle": "round,pad=0.25", "fc": "white", "ec": "0.4", "lw": 0.5, "alpha": 0.92},
        arrowprops={"arrowstyle": "-", "color": "0.2", "lw": 0.6},
    )


@dataclass(frozen=True)
class PanelDrawn:
    """What a page's section panels draw, so its key names only that (:func:`draw_panel`): a
    model's base (``based``), the hatch over ground no model reaches (``hatched``), a target
    volume's outline, the deposit-hypothesis bodies outlined (by their keys), a chargeable
    threshold's contour, the drilled holes' campaigns (each as whether it is the historical
    one), a trench, the programme holes drawn beside the page's own by name, a design option and
    a deviation envelope. Two panels' together are ``a | b``."""

    based: bool = False
    hatched: bool = False
    volumes: bool = False
    bodies: frozenset[str] = frozenset()
    contour: bool = False
    campaigns: frozenset[bool] = frozenset()
    trenches: bool = False
    designs: frozenset[str] = frozenset()
    options: bool = False
    envelopes: bool = False

    def __or__(self, other: PanelDrawn) -> PanelDrawn:
        return PanelDrawn(
            **{
                item.name: getattr(self, item.name) | getattr(other, item.name)
                for item in fields(self)
            }
        )


def chargeable_marks(sec: Section, k: int, scale=None) -> ThresholdMarks:
    """How a section's chargeability panel shows the chargeable threshold of its ``k``-th IP
    source (``Section.ip_sources``), drawn alone on ``scale``'s stretch, the source's own where
    none is given: a dashed contour over the model drawn in the source's columns above its depth
    of investigation, a dashed mark on the colour bar where the bar's range holds it
    (``section_panel.marks``)."""

    scale = sec.ip_sources[k].display[SCALE_KEYS["charge"]] if scale is None else scale
    return section_panel.marks(model_panel(sec, "charge", scale, [k]))[0]


def threshold_note(sec: Section, marks: dict[int, ThresholdMarks], panel: str = "") -> str:
    """The chargeable thresholds of a panel drawing several sources, written beside the page's
    key rather than in its colour bar's label, which so stays three lines long however many
    sources the panel draws: each source's own threshold, the sources grouped by how the panel
    shows it (a dashed contour where its drawn values cross it, else above or below every value
    it draws). Each threshold inside the colour bar's range is also marked on the bar. ``panel``
    names the panel where the page has several (" in a.")."""

    how = ("dashed contour on", "above every value drawn on", "below every value drawn on")
    groups: dict[str, list[str]] = {}
    unrecorded = []
    for k, found in sorted(marks.items()):
        source = sec.ip_sources[k]
        if not math.isfinite(source.chargeable):
            unrecorded.append(source.line_id)
            continue
        side = how[0] if found.contour else how[1] if found.above else how[2]
        groups.setdefault(side, []).append(f"{source.line_id} ({source.chargeable:.1f})")
    parts = [f"{side} {_and(groups[side])}" for side in how if side in groups]
    if unrecorded:
        parts.append(f"none recorded for {_and(unrecorded)}")
    marked = any(found.mark for found in marks.values())
    return f"Chargeable thresholds{panel}, each line's own in mV/V: {'; '.join(parts)}" + (
        "; each one inside the colour bar's range is marked on it with a dash." if marked else "."
    )


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def panel_sources(sec: Section, kind: str) -> list[int]:
    """The IP sources a panel of ``kind`` draws (indices into ``Section.ip_sources``): those
    whose columns the section holds; none for a magnetic panel."""

    if kind in MAGNETIC_PANELS:
        return []
    picks = np.asarray(sec.fine_pick)
    return sorted(set(picks[picks >= 0].tolist()))


def model_panel(
    sec: Section, kind: str, scale: color_ramps.ColorScale, picked: list[int],
    stations: np.ndarray | None = None,
) -> section_panel.SectionPanel:  # fmt: skip
    """The section's model of ``kind`` as the shared renderer draws it
    (``section_panel.SectionPanel``), on ``scale``: the field drawn between its model's cell
    centres (``<field>_display``), an IP panel's in the columns of the sources ``picked`` alone;
    the panel keeping its whole frame past the model (``section_interpolation.carried``), the
    ground below its last cells, past an IP line's end electrodes and between lines hatched as
    holding no model; the depth of investigation, each IP source's its own, so the line breaks
    at a seam between two sources rather than jumping; each source's columns contoured at its
    own chargeable threshold inside the panel's window; and ``stations``, the electrodes of the
    line a long section runs along."""

    name, doi_name = PANEL_FIELDS[kind]
    picks = np.asarray(sec.fine_pick)
    field = sec.fine[f"{name}_display"]
    if kind not in MAGNETIC_PANELS:
        field = np.where(np.isin(picks, picked)[None, :], field, np.nan)
    shown = section_interpolation.carried(field, sec.fzs, sec.fground, step=DISPLAY_STEP_M)
    doi = sec.fine.get(f"line:{doi_name}")
    if doi is not None and kind not in MAGNETIC_PANELS:
        doi = np.where(np.isin(picks, picked), doi, np.nan)
        seams = np.flatnonzero((np.diff(picks) != 0) & (picks[:-1] >= 0) & (picks[1:] >= 0))
        doi[seams] = np.nan
    contours: tuple[section_panel.Contour, ...] = ()
    if kind == "charge":
        x0, x1, z0, z1 = sec.limits
        framed = ((sec.fzs >= z0) & (sec.fzs <= z1))[:, None] & ((sec.fxs >= x0) & (sec.fxs <= x1))[
            None, :
        ]
        contours = tuple(
            section_panel.Contour(
                float(sec.ip_sources[k].chargeable), (picks == k)[None, :] & framed
            )
            for k in picked
        )
    return section_panel.SectionPanel(
        x=sec.fxs, z=sec.fzs, field=shown.field, scale=scale, ground=sec.fground, doi=doi,
        base=shown.base, unmodelled=shown.unmodelled, contours=contours, stations=stations,
        opacity=sec.fine.get(f"alpha:{doi_name}"),
    )  # fmt: skip


def panel_words(
    D: PackageDrawing, sec: Section, kind: str, picked: list[int],
    scale: color_ramps.ColorScale, marks, *, long_section: bool,
) -> str:  # fmt: skip
    """What a panel's colour bar says beside its ticks: its palette and stretch, whose values set
    it, and how it shows each chargeable threshold (``marks``, by source). A panel drawing
    several sources leaves their thresholds' words in ``Section.threshold_note`` for its page to
    write beside its key."""

    if kind in MAGNETIC_PANELS:
        return (
            f"{palette_name('susceptibility')}, linear 0-{D.chi_top:g} SI; higher values saturate"
        )
    palette = palette_name(PANEL_QUANTITIES[kind])
    if not picked:
        return f"{palette}; no IP model reaches the section"
    several = len(picked) > 1
    stretch = (
        "2nd-98th percentile of the values drawn above the DOI"
        if several
        else f"{sec.ip_sources[picked[0]].line_id}'s 2nd-98th percentile"
    )
    if kind == "rho":
        ends = [f"{v:,.0f}" if v >= 10 else f"{v:.2g}" for v in (scale.minimum, scale.maximum)]
        return (
            f"{palette}, log10 {ends[0]}-{ends[1]} ({stretch}); values beyond take the end colours"
        )
    found = dict(zip(picked, marks, strict=True))
    sec.threshold_note = (
        threshold_note(sec, found, "" if long_section else " in a.") if several else ""
    )
    thresholds = (
        (
            "dashed: each line's chargeable threshold, listed with the key"
            if any(m.mark for m in marks)
            else ""
        )
        if several
        else threshold_bar_words(sec.ip_sources[picked[0]].chargeable, found[picked[0]])
    )
    return "; ".join(
        part
        for part in (
            f"{palette}, linear {scale.minimum:.1f}-{scale.maximum:.1f} ({stretch})",
            "values beyond take the end colours",
            thresholds,
        )
        if part
    )


def draw_panel(
    ax,
    D: PackageDrawing,
    sec: Section,
    kind: str,
    *,
    long_section=False,
    window=150.0,
    own=None,
    stations: np.ndarray | None = None,
    bar: bool = True,
) -> PanelDrawn:
    """One geophysical panel: chargeability, resistivity, susceptibility or the MVI magnetisation
    amplitude (on the susceptibility's scale), drawn by the shared section renderer
    (``products.section_panel``) as the IP package draws its sections, with its
    colour bar, and over it the package's own marks: the target volumes, the
    deposit-hypothesis bodies, the holes, the trenches and the names. An IP panel draws each
    source's columns (a 2.5-D line's or a joint 3-D fit's) on one colour stretch
    (:func:`panel_scale`), so one colour is one value across the panel; where it draws more than
    one, each strip is named over the ground. Each source's columns are contoured at its own
    chargeable threshold above its depth of investigation, labelled with its value, with a
    dashed mark on the colour bar where the bar's range holds it (:func:`model_panel`). A long
    section places its holes' labels in rows above the ground (:func:`place_long_labels`); a
    hole's section leaves them in ``Section.labels`` for its page to place once its value boxes
    are written (:func:`place_section_labels`). Without ``bar`` the panel draws no colour bar.
    Returns what the panel draws, for its page's key."""

    S = D.scene
    name, _ = PANEL_FIELDS[kind]
    picked = panel_sources(sec, kind)
    if kind in MAGNETIC_PANELS:
        scale = D.norms["chi"]
    elif picked:
        scale = panel_scale(sec, picked, kind)
    else:
        scale = D.norms[name]
    panel = model_panel(sec, kind, scale, picked, stations)
    drawn = section_panel.draw(ax, panel, limits=sec.limits)
    words = panel_words(D, sec, kind, picked, scale, drawn.marks, long_section=long_section)
    if bar:
        section_panel.bar(ax.figure, ax, panel, drawn, words=words)
    picks = np.asarray(sec.fine_pick)
    if len(picked) > 1:
        name_strips(ax, sec, picks)
    volumes = draw_regions(ax, D, sec)
    sec.labels = []
    bodies = draw_bodies(ax, D, sec)
    campaigns = draw_historical(ax, D, sec, window, long_section=long_section)
    trenches = draw_trenches(ax, D, sec, window, long_section=long_section)
    designs, options, envelopes = set(), False, False
    for d in S.designs:
        if d is own:
            continue
        if long_section and not d["programme"]:
            options |= draw_design(
                ax, sec, d, own=False, window=window, long_section=True, thin=True
            )
        elif d["programme"] and draw_design(
            ax, sec, d, own=False, window=window, long_section=long_section
        ):
            designs.add(d["name"])
            envelopes |= bool(long_section)
    if own is not None:
        envelopes |= draw_design(ax, sec, own, own=True, window=window)
    if long_section:
        place_long_labels(ax, sec)
    for contour, line in zip(panel.contours, drawn.contours, strict=True):
        if line is not None:
            label_contour(ax, line, f"{contour.level:.1f} mV/V", 4.6)
    ax.set_ylabel("elevation (m)", fontsize=6.2)
    ax.tick_params(labelsize=5.8)
    return PanelDrawn(
        based=drawn.based, hatched=drawn.hatched, volumes=volumes, bodies=bodies,
        contour=drawn.contoured, campaigns=frozenset(campaigns), trenches=trenches,
        designs=frozenset(designs), options=options, envelopes=envelopes,
    )  # fmt: skip


# ---- section words ---------------------------------------------------------------------------------
def ip_note(D: PackageDrawing, sec: Section) -> list[str]:
    """Which IP section a hole section shows and how far it lies from the plane."""

    S = D.scene
    notes = []
    drawn = set(np.asarray(sec.fine_pick).tolist())
    for k, L in enumerate(S.ip_lines):
        cols = sec.ip_pick == k
        if not cols.any() or k not in drawn:
            continue
        s, o = L.line.project(sec.e, sec.n)
        inner = (s > L.line.s.min() + 1.0) & (s < L.line.s.max() - 1.0)
        crossing = [
            i for i in np.flatnonzero(np.diff(np.sign(o)) != 0) if inner[i] and inner[i + 1]
        ]
        off = np.abs(sec.ip_offset[cols])
        drawn = cols.sum() * abs(sec.xs[1] - sec.xs[0])
        if drawn > 4 * S.lateral:
            first, last = s[cols].min(), s[cols].max()
            notes.append(
                f"{L.line_id} runs along this plane, {rng(off.min(), off.max(), '.0f')} m off it (stations "
                f"{first:.0f} to {last:.0f})"
            )
        elif crossing:
            i = int(crossing[0])
            station = s[i] + o[i] / (o[i] - o[i + 1]) * (s[i + 1] - s[i])
            notes.append(
                f"{L.line_id} crosses the plane at station {station:.0f}; drawn where within {S.lateral:.0f} m of the "
                f"line (here {off.min():.0f}-{off.max():.0f} m)"
            )
        else:
            notes.append(
                f"{L.line_id} projected from {rng(off.min(), off.max(), '.0f')} m off the plane"
            )
    if not notes and S.ip_lines:
        e, n = sec.plane.xy(np.array([0.0]))
        distance, line_id = min((abs(L.line.project(e, n)[1][0]), L.line_id) for L in S.ip_lines)
        notes.append(f"nearest IP section {line_id}, {distance:.0f} m from the collar")
    return notes


def palette_name(quantity: str) -> str:
    """The name of the shared standard's palette for ``quantity``, for captions."""

    return color_ramps.PALETTE_NAMES[color_ramps.palette_of(quantity)]


def colour_caption(D: PackageDrawing) -> str:
    magnetic = (
        f"; susceptibility {palette_name('susceptibility')}, linear 0-{D.chi_top:g} SI (the larger of "
        f"{CHI_DISPLAY_FLOOR_SI:g} SI and the area's 98th percentile inside the magnetic DOI, rounded up), "
        "higher values saturate"
        + (
            ", the long sections' MVI magnetisation amplitude (effective susceptibility, SI) on "
            "the same scale"
            if "mvi" in magnetic_panels(D.scene)
            else ""
        )
        if D.scene.mag_paths
        else "; no magnetic survey covers the area, so no susceptibility is drawn"
    )
    return (
        f"Colours: chargeability {palette_name('chargeability')}, linear, over the 2nd-98th "
        "percentile of the cells inside the DOI of the IP models a panel draws, one stretch for "
        "all of them so one colour is one value across the panel, each model's chargeable "
        "threshold a dashed contour where its cells cross it and a dashed mark on the colour bar "
        "where the bar's range holds it, the colour bar naming which; resistivity "
        f"{palette_name('resistivity')}, log10, over the same percentiles (cells held at an inversion "
        f"bound saturate at the ends){magnetic}. {INTERPOLATED_WORDS}."
    )


def doi_caption(D: PackageDrawing) -> str:
    """How the sections show the depth of investigation, in words for a caption."""

    S = D.scene
    rule = (
        f"IP: {S.ip_doi_label} at or below {S.ip_doi_level:g}, the run's rule; magnetics: sensitivity index "
        f"{S.mag_doi_level:g}"
    )
    floor = S.settings.doi_fade_floor
    if floor >= 1.0:
        return (
            f"full colour throughout; the thin black line marks the depth of investigation ({rule})"
        )
    return (
        f"full colour down to the depth of investigation (thin black line; {rule}), fading to {floor:.0%} opacity "
        "below it"
    )


def no_model_key(*, based: bool, hatched: bool) -> list[Any]:
    """The key's symbols for a section's ground past its models (:func:`draw_panel`): the thin
    dashed line at a model's base where a panel draws one, and the hatch where a panel hatches
    ground that no model reaches."""

    handles: list[Any] = []
    if based:
        handles.append(plt.Line2D([], [], label="model base: no model below it", **BASE_LINE))
    if hatched:
        handles.append(unmodelled_key("no model: hatched, drawn in no colour"))
    return handles


def composite_block(D: PackageDrawing, size: float = 5.0):
    """The colour bars of the drilled holes' composites, for a page's column
    (``package_frame.stack``): two to a row, each named under it; ``None`` where no drilled hole
    has composites."""

    S = D.scene
    elements = [el for el in S.elements if el in D.composite_norms]
    if not elements:
        return None

    def draw(fig, left, top, width, share):
        value = size * share
        # A bar, its tick labels and its name under it, in inches; the bars stand in from the
        # column's left edge so the tick label at a bar's end stays within the column.
        high, row = 0.08, 0.42
        inset = frame.x_room(0.12)
        half = (width - inset) / 2
        drawn = []
        for i, el in enumerate(elements):
            down, across = divmod(i, 2)
            cax = fig.add_axes(
                (
                    left + inset + across * half,
                    top - frame.y_room(high + down * row),
                    0.8 * half,
                    frame.y_room(high),
                )
            )
            bar = plt.colorbar(
                plt.cm.ScalarMappable(norm=D.composite_norms[el], cmap=COMPOSITE_CMAP),
                cax=cax,
                orientation="horizontal",
            )
            tidy_log_bar(bar, value)
            bar.set_label(f"drilled {el} composite (%)", fontsize=value)
            drawn.append(cax)
        return drawn

    return draw
