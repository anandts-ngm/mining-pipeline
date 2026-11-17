"""Vertical sections of a drill design package: along every drawn hole and along every IP line.

Each section samples the run's own block grid (targets, grades, geology) at its cells and draws
the geophysical models on a finer display grid, interpolated between their cell centres. Every
number quoted beside a section comes from the models' own cell values along the hole
(``core.drilling.package_scene``); the interpolation and smoothing here are for the picture only.
"""

from __future__ import annotations

import math
import textwrap
from dataclasses import dataclass, field
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import matplotlib.ticker
import numpy as np
from matplotlib.colors import LogNorm, Normalize

from mining_pipeline.core.drilling.package_models import (
    StraightPlane,
    cell_volumes,
    ip_columns,
    magnetic_doi_field,
    nice,
    num,
    rho_at_bound,
    vertical,
)
from mining_pipeline.core.drilling.package_scene import (
    PackageScene,
    composite_words,
    fmt_q,
    grid_fields,
    ip_admitted,
    quantiles,
    rng,
)
from mining_pipeline.products import color_ramps, sheet_package
from mining_pipeline.products.ip_section_display import (
    CONTOUR_DASHES,
    DOI_LINE,
    DOI_MEDIAN_STATIONS,
    HALO,
    interpolators,
    kept_cells,
    running_median,
    station_doi_depths,
    stretch_cells,
)

A4L = (11.69, 8.27)
#: A hole section's panels on its A4 landscape page: a. and b. on top, c. below a.
SECTION_PANELS = ((0.05, 0.51, 0.255, 0.35), (0.405, 0.51, 0.255, 0.35), (0.05, 0.06, 0.255, 0.35))
#: Every long section's page width, left margin and panel width and height, in inches.
LONG_PAGE_IN, LONG_LEFT_IN, LONG_PANEL_IN = 18.0, 1.3, (14.3, 6.0)
# The drilled composites are geochemistry, coloured by the shared standard's palette for it.
COMPOSITE_CMAP = color_ramps.colormap("concentration")
OPTION_COLOUR = "deepskyblue"
# Programme holes in order; the first (the best, once renumbered, or the first declared) alone is
# green.
PROGRAMME_COLOURS = ("lime", "orange", "gold", "darkorchid", "chocolate", "hotpink", "slateblue")
REGION_COLOUR = "magenta"
# The quantity each geophysical panel draws; the shared standard gives each its own palette, so
# chargeability, resistivity and susceptibility cannot be mistaken for one another at a glance.
PANEL_QUANTITIES = {"charge": "chargeability", "rho": "resistivity", "chi": "susceptibility"}
# Susceptibility is drawn linear from 0 to the larger of this floor and the area's 98th percentile
# inside the magnetic DOI, rounded up to a clean value: weakly magnetic areas share the same scale,
# and a strongly magnetic area keeps its structure instead of saturating.
CHI_DISPLAY_FLOOR_SI = 0.005
CLEAN_STEPS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
DISPLAY_STEP_M = 2.5  # the pixel of the interpolated geophysics on every section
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


def _drilled_key(S: PackageScene, detail: str) -> list[Any]:
    """The key's entry for the drilled holes, or none for a run that has none to draw.

    ``detail`` may name ``{composites}``: the composite length the specification declares.
    """

    if not S.holes:
        return []
    label = f"drilled hole, {detail.format(composites=composite_words(S))}"
    return [plt.Line2D([], [], color="black", lw=1.0, label=label)]


def design_colour(d: dict) -> str:
    if not d["programme"]:
        return OPTION_COLOUR
    i = d["index"]
    return (
        PROGRAMME_COLOURS[0]
        if i == 0
        else PROGRAMME_COLOURS[1 + (i - 1) % (len(PROGRAMME_COLOURS) - 1)]
    )


def prepare_drawing(S: PackageScene) -> PackageDrawing:
    """The shared display state: composite colour scales, rock-class colours and each IP line's
    interpolators, DOI surfaces and colour stretches."""

    D = PackageDrawing(S)
    D.composite_norms = {el: LogNorm(*span) for el, span in S.composite_ranges.items()}
    D.class_colours = class_colours(S)
    smooth_ip_models(D)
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
def smooth_ip_models(D: PackageDrawing) -> None:
    """Per IP line, linear interpolators between the model's cell centres in its (station, depth)
    frame (``ip_section_display.interpolators``), for display only."""

    for L in D.scene.ip_lines:
        cells = L.model.cells
        L.display["smooth"] = interpolators(cells)
        L.display["pinned_cells"] = int(rho_at_bound(L, cells.resistivity_ohm_m).sum())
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


def ip_display(values, pick, sigma_px: float, *, log: bool):
    """An IP field as drawn: each line's columns (``pick``) smoothed by ``masked_gaussian`` on
    their own, as the susceptibility is, so a section crossing two lines never blends one line's
    values into the other's, whose stretch and receiver window differ. Resistivity (``log``) is
    smoothed in log10, the scale it is drawn on."""

    if not sigma_px > 0:
        return values
    out = np.full(values.shape, np.nan)
    field = np.log10(np.maximum(values, 1e-12)) if log else values
    field = np.where(np.isfinite(values), field, np.nan)
    for k in np.unique(pick[pick >= 0]):
        columns = (pick == k)[None, :]
        smoothed = masked_gaussian(np.where(columns, field, np.nan), sigma_px)
        out = np.where(columns, 10.0**smoothed if log else smoothed, out)
    return out


def masked_gaussian(values, sigma_px: float):
    """A section field smoothed by a Gaussian of ``sigma_px`` pixels in both axes, normalised by
    the smoothed mask of its finite cells, so values near the ground and the model's edge neither
    fade towards zero nor spread outside it."""

    if not sigma_px > 0:
        return values
    from scipy.ndimage import gaussian_filter

    inside = np.isfinite(values)
    weight = gaussian_filter(inside.astype(float), sigma_px, mode="constant", cval=0.0)
    total = gaussian_filter(np.where(inside, values, 0.0), sigma_px, mode="constant", cval=0.0)
    out = np.full(values.shape, np.nan)
    keep = inside & (weight > 1e-9)
    out[keep] = total[keep] / weight[keep]
    return out


def doi_ramp(depth, top, pale, floor):
    """Opacity by depth below the ground: full to ``top``, falling linearly to ``floor`` at
    ``pale`` and below."""

    span = np.maximum(pale - top, 1.0)
    return 1.0 - np.clip((depth - top) / span, 0.0, 1.0) * (1.0 - floor)


def smooth_ip_section(D: PackageDrawing, e, n, z):
    """Interpolated IP display fields on a section grid (rows of elevations z under columns at
    e, n).

    Each column takes the nearest line whose lateral support reaches it, as the drill calculation
    does, and only stations inside that line's electrode spread; the package's ground sets the
    depth, as the model's own datum shift does.
    """

    S = D.scene
    pick, station, _ = ip_columns(S.ip_lines, S.lateral, e, n)
    names = (
        "chargeability_mv_v",
        "resistivity_ohm_m",
        "doi_ip_index",
        "doi_dc_index",
        "alpha:doi_ip_index",
        "alpha:doi_dc_index",
    )
    out = {name: np.full(z.shape, np.nan) for name in names}
    out.update(
        {f"line:{name}": np.full(z.shape[1], np.nan) for name in ("doi_ip_index", "doi_dc_index")}
    )
    drawn = np.full(pick.shape, -1)
    for k, L in enumerate(S.ip_lines):
        cols = (pick == k) & (station >= L.electrode_from) & (station <= L.electrode_to)
        if not cols.any():
            continue
        drawn[cols] = k
        line_ground = S.ground(*L.line.xy(station[cols]))
        depth = line_ground[None, :] - z[:, cols]
        query = np.c_[np.broadcast_to(station[cols][None, :], depth.shape).ravel(), depth.ravel()]
        for name, f in L.display["smooth"].items():
            values = f(query).reshape(depth.shape)
            if name == "log_resistivity":
                out["resistivity_ohm_m"][:, cols] = 10.0**values
            else:
                out[name][:, cols] = values
        surface = L.display["doi_surface"]
        top = np.interp(station[cols], surface["stations"], surface["top"])
        pale = np.interp(station[cols], surface["stations"], surface["pale"])
        for name in ("doi_ip_index", "doi_dc_index"):
            out[f"alpha:{name}"][:, cols] = doi_ramp(
                depth, top[None, :], pale[None, :], S.settings.doi_fade_floor
            )
            out[f"line:{name}"][cols] = line_ground - top
    return out, drawn


def smooth_magnetics(D: PackageDrawing, requests: dict[str, np.ndarray]) -> dict[str, dict]:
    """Susceptibility (in log10) and its DOI index interpolated linearly between cell centres, for
    display.

    The model reaching each point is chosen as in ``package_models.sample_magnetics`` (finest
    containing cell). Points the cell centres do not surround (at the mesh edges) keep their
    containing cell's value.
    """

    import pyvista as pv
    from scipy.interpolate import LinearNDInterpolator
    from scipy.spatial import Delaunay

    out = {
        k: {
            "chi": np.full(len(p), np.nan),
            "doi": np.full(len(p), np.nan),
            "size": np.full(len(p), np.inf),
        }
        for k, p in requests.items()
    }
    nonempty = [p for p in requests.values() if len(p)]
    if not nonempty:
        return out
    every = np.vstack(nonempty)
    low, high = every.min(axis=0) - 200.0, every.max(axis=0) + 200.0
    for path in D.scene.mag_paths:
        mesh = pv.read(path)
        chi = np.log10(np.maximum(np.asarray(mesh.cell_data["susceptibility_si"], float), 1e-6))
        doi = np.asarray(mesh.cell_data[magnetic_doi_field(mesh)], float)
        size = cell_volumes(mesh)
        D.mag_core_m = min(D.mag_core_m, float(np.cbrt(size.min())))
        centres = np.asarray(mesh.cell_centers().points, float)
        # The mesh holds only active cells, including those straddling the ground whose centres lie
        # a little above it; keeping them lets the interpolation reach the surface.
        keep = np.all((centres >= low) & (centres <= high), axis=1)
        triangulation = Delaunay(centres[keep])
        f_chi = LinearNDInterpolator(triangulation, chi[keep])
        f_doi = LinearNDInterpolator(triangulation, doi[keep])
        for k, points in requests.items():
            if not len(points):
                continue
            ids = np.asarray(mesh.find_containing_cell(np.asarray(points, float)))
            hit = ids >= 0
            better = np.zeros(len(points), bool)
            better[hit] = size[ids[hit]] < out[k]["size"][hit]
            if not better.any():
                continue
            smooth_chi, smooth_doi = f_chi(points[better]), f_doi(points[better])
            smooth_chi = np.where(np.isfinite(smooth_chi), smooth_chi, chi[ids[better]])
            smooth_doi = np.where(np.isfinite(smooth_doi), smooth_doi, doi[ids[better]])
            out[k]["chi"][better] = 10.0**smooth_chi
            out[k]["doi"][better] = smooth_doi
            out[k]["size"][better] = size[ids[better]]
        del mesh, triangulation, f_chi, f_doi
    return out


class Section:
    """A vertical section on a plane with xy() and project(): a straight plane through a collar,
    or an IP line.

    The run's own cells (target, grade, geology) are sampled on the section's grid; the
    geophysical models are drawn on a finer display grid, interpolated between their cell centres.
    """

    def __init__(self, D: PackageDrawing, name: str, plane, xs, zs, limits=None):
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
        self.fine, self.fine_pick = smooth_ip_section(D, fe, fn, FZ)
        for v in self.fine.values():
            if v.ndim == 2:
                v[self.fair] = np.nan
        for name in ("chargeability_mv_v", "resistivity_ohm_m"):
            self.fine[f"{name}_display"] = ip_display(
                self.fine[name],
                self.fine_pick,
                S.settings.ip_smooth_m / DISPLAY_STEP_M,
                log=name == "resistivity_ohm_m",
            )
        FE, FN = np.broadcast_to(fe[None, :], FX.shape), np.broadcast_to(fn[None, :], FX.shape)
        self.mag_points: np.ndarray | None = np.c_[FE[~self.fair], FN[~self.fair], FZ[~self.fair]]
        self.labels: list = []

    def take_magnetics(self, sampled: dict) -> None:
        D = self.D
        S = D.scene
        for key, source in (("chi", "chi"), ("mag_doi", "doi")):
            values = np.full(self.fair.shape, np.nan)
            values[~self.fair] = sampled[source]
            self.fine[key] = values
        # The octree's growing cells leave facets and blocks in the linear interpolation; the
        # drawing is smoothed, while the scale, the DOI line and every quoted value keep the
        # unsmoothed field.
        self.fine["chi_display"] = masked_gaussian(
            self.fine["chi"], S.settings.mag_smooth_m / DISPLAY_STEP_M
        )
        self.mag_points = None
        # The magnetic depth of investigation, read down each column from the ground and smoothed
        # along the section by a running median over DOI_MEDIAN_MAG_CELLS core-cell widths, as the
        # IP surface is along its line.
        depth = self.fground[None, :] - self.fzs[:, None]
        surfaces = {}
        for key, level in (
            ("top", S.mag_doi_level),
            ("pale", S.mag_doi_level + S.settings.doi_fade_band),
        ):
            raw = []
            for j in range(len(self.fxs)):
                rows = np.flatnonzero(~self.fair[:, j])[::-1]
                raw.append(
                    doi_depth(D, depth[rows, j], self.fine["mag_doi"][rows, j], level)
                    if len(rows)
                    else np.nan
                )
            core = D.mag_core_m if np.isfinite(D.mag_core_m) else 25.0
            window = max(1, int(round(DOI_MEDIAN_MAG_CELLS * core / DISPLAY_STEP_M)) | 1)
            surfaces[key] = running_median(raw, window)
        self.fine["alpha:mag_doi"] = doi_ramp(
            depth, surfaces["top"][None, :], surfaces["pale"][None, :], S.settings.doi_fade_floor
        )
        self.fine["alpha:mag_doi"][self.fair] = np.nan
        self.fine["line:mag_doi"] = self.fground - surfaces["top"]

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


@dataclass
class LongSection:
    name: str
    label: str
    axis: str
    sec: Section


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
    x0, x1, z0, z1 = sheet_package.to_panel(
        (xs[0], xs[-1], z0, z1), SECTION_PANELS[0], A4L, anchor="NW"
    )
    steps = (np.arange(x0, x1 + 5.0, 5.0), np.arange(z1, z0 - 5.0, -5.0)[::-1])
    return Section(D, d["name"], plane, *steps, limits=(x0, x1, z0, z1))


def long_sections(D: PackageDrawing) -> list[LongSection]:
    """A long section along every IP line the specification reads, so a run without targets still
    shows its IP evidence, and one through each target volume no line passes over, along its long
    axis: from above its ground to at least 350 m below it, deeper where its panels hold more at
    true scale, and blank past its end where they are longer than it."""

    S = D.scene
    planes: list[tuple[Any, str, str, str, np.ndarray]] = [
        (
            L.line,
            f"{L.line_id} (IP line)",
            f"{L.line_id} station (m)",
            L.line_id,
            np.arange(5 * math.floor(L.line.s.min() / 5), L.line.s.max() + 0.1, 5.0),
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
            )
        )
    out = []
    for plane, label, axis, name, xs in planes:
        e, n = plane.xy(xs)
        ground = S.ground(e, n)
        z0 = 10 * math.floor((np.nanmin(ground) - 350.0) / 10)
        z1 = 10 * math.ceil((np.nanmax(ground) + 70.0) / 10)
        limits = sheet_package.to_aspect(
            (xs[0], xs[-1], z0, z1), LONG_PANEL_IN[0] / LONG_PANEL_IN[1], anchor="NW"
        )
        zs = np.arange(z1, limits[2] - 5.0, -5.0)[::-1]
        out.append(LongSection(name, label, axis, Section(D, name, plane, xs, zs, limits)))
    return out


# ---- colour scales ---------------------------------------------------------------------------------
def clean_up(value: float) -> float:
    """The smallest clean value (1, 1.5, 2, 2.5, 3, 4, 5, 6 or 8 times a power of ten) at or above
    ``value``."""

    if not value > 0:
        return 0.0
    decade = 10.0 ** math.floor(math.log10(value))
    return next(step * decade for step in CLEAN_STEPS if step * decade >= value * (1 - 1e-9))


def build_norms(D: PackageDrawing, sections: list[Section]) -> None:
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
        "chargeability_mv_v": Normalize(
            0.0, max(20.0, 5 * math.ceil(np.nanpercentile(charge, 99) / 5))
        ),
        "resistivity_ohm_m": LogNorm(
            nice(max(np.nanpercentile(rho, 2), 1e-3), False), nice(np.nanpercentile(rho, 98), True)
        ),
        "chi": Normalize(0.0, D.chi_top),
        "persistence": Normalize(0.0, 1.0),
    }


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
    low, high = color_ramps.stretch_limits(cells.chargeability_mv_v[chosen].to_numpy(float))
    L.display["charge_norm"] = Normalize(low, high)
    rho = cells.resistivity_ohm_m[chosen].to_numpy(float)
    rho_low, rho_high = (
        float(10.0**v) for v in np.percentile(np.log10(np.maximum(rho, 1e-6)), [2, 98])
    )
    L.display["rho_norm"] = LogNorm(rho_low, max(rho_high, 1.01 * rho_low))


def tidy_log_bar(bar, size: float) -> None:
    """A log colour bar with a few labelled decades, so a narrow range does not label every minor
    tick."""

    lo, hi = float(bar.norm.vmin), float(bar.norm.vmax)
    decades = [10.0**k for k in range(math.ceil(math.log10(lo)), math.floor(math.log10(hi)) + 1)]
    ticks = decades if len(decades) >= 2 else sorted({lo, *decades, hi})
    bar.set_ticks(ticks)
    bar.set_ticklabels(
        [
            np.format_float_positional(t, precision=2, unique=False, fractional=False, trim="-")
            for t in ticks
        ]
    )
    axis = bar.ax.xaxis if bar.orientation == "horizontal" else bar.ax.yaxis
    axis.set_minor_formatter(matplotlib.ticker.NullFormatter())
    bar.ax.tick_params(labelsize=size)


# ---- drawing -------------------------------------------------------------------------------------
def draw_field(ax, sec, values, norm, *, cmap, alpha=1.0, extent=None):
    if isinstance(norm, LogNorm):
        # A modelled zero is the bottom of the scale, not a hole in the section.
        values = np.where(np.isfinite(values), np.maximum(values, norm.vmin), np.nan)
    return ax.imshow(
        np.ma.masked_invalid(values),
        extent=extent or sec.extent,
        origin="lower",
        cmap=cmap,
        norm=norm,
        interpolation="nearest",
        aspect="equal",
        zorder=1,
        alpha=alpha,
    )


def metres_per_point(ax) -> float:
    fig = ax.figure
    ax.apply_aspect()
    position = ax.get_position()
    width_in = position.width * fig.get_size_inches()[0]
    x0, x1 = ax.get_xlim()
    return abs(x1 - x0) / (width_in * 72.0)


def draw_regions(ax, D: PackageDrawing, sec: Section, *, label=True) -> None:
    ranks = np.nan_to_num(sec.fields["region"]).astype(int)
    if not (ranks > 0).any():
        return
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
        return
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
) -> None:
    spacing = 3.2 * metres_per_point(ax)
    for h in D.scene.holes:
        x, o = sec.plane.project(h["te"], h["tn"])
        view = (x >= sec.xs[0]) & (x <= sec.xs[-1]) & (np.abs(o) <= window)
        if not view.any():
            continue
        colour = "black" if h["role"] == "historical" else "royalblue"
        ax.plot(x, h["tz"], color="white", lw=2.6, zorder=7, solid_capstyle="butt")
        ax.plot(x, h["tz"], color=colour, lw=1.0, zorder=8)
        draw_hole_strips(ax, D, h, x, h["tz"], spacing)
        side = f"{np.abs(o[view]).min():.0f} m off"
        if long_section:
            sec.labels.append(
                (
                    float(x[0]),
                    float(h["tz"][0]),
                    f"{h['hole_id']} ({side}, {h['length']:.1f} m)",
                    colour,
                    5.6,
                )
            )
        else:
            ax.text(
                x[0],
                h["tz"][0] + 10,
                f"{h['hole_id']}\n({side})",
                fontsize=5.5,
                ha="center",
                va="bottom",
                zorder=10,
                path_effects=HALO,
            )


def trench_points(T: dict, step: float = 1.0):
    """Points every ``step`` m along a trench with their logged chainage (the log's length spread
    over the line)."""

    geometry = T["geometry"]
    along = np.r_[np.arange(0.0, geometry.length, step), geometry.length]
    xy = np.array([geometry.interpolate(a).coords[0] for a in along])
    return xy[:, 0], xy[:, 1], along * (T["length"] / geometry.length)


def draw_trenches(
    ax, D: PackageDrawing, sec: Section, window: float, *, long_section=False
) -> None:
    for T in D.scene.trenches:
        e, n, chainage = trench_points(T)
        x, o = sec.plane.project(e, n)
        view = (x >= sec.xs[0]) & (x <= sec.xs[-1]) & (np.abs(o) <= window)
        if not view.any():
            continue
        z = np.interp(x, sec.xs, sec.ground) + 4.0
        ax.plot(
            np.where(view, x, np.nan),
            z,
            color="saddlebrown",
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
        if long_section:
            sec.labels.append((float(x[first]), float(z[first]), label, "saddlebrown", 5.6))
        else:
            ax.text(
                x[first],
                z[first] + 6,
                label,
                fontsize=5.5,
                color="saddlebrown",
                ha="center",
                va="bottom",
                zorder=10,
                path_effects=HALO,
            )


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
    xn, _ = sec.plane.project(nominal[:, 0], nominal[:, 1])
    zn = nominal[:, 2]
    xk, _ = sec.plane.project(paths[:, :, 0].ravel(), paths[:, :, 1].ravel())
    xk, zk = xk.reshape(paths.shape[:2]), paths[:, :, 2]
    dx, dz = np.gradient(xn), np.gradient(zn)
    length = np.hypot(dx, dz)
    length[length == 0] = 1.0
    nx, nz = -dz / length, dx / length
    across = (xk - xn) * nx + (zk - zn) * nz
    lo, hi = np.percentile(across, 5, axis=0), np.percentile(across, 95, axis=0)
    return np.r_[np.c_[xn + hi * nx, zn + hi * nz], np.c_[xn + lo * nx, zn + lo * nz][::-1]]


def at_md(sec: Section, d: dict, value: float):
    x, _ = sec.plane.project(d["e"], d["n"])
    return float(np.interp(value, d["md"], x)), float(np.interp(value, d["md"], d["z"]))


def draw_design(ax, sec: Section, d: dict, *, own, window, long_section=False, thin=False) -> None:
    x, o = sec.plane.project(d["e"], d["n"])
    view = (x >= sec.xs[0]) & (x <= sec.xs[-1]) & (np.abs(o) <= window)
    if not view.any():
        return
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
        return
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
        sec.labels.append((float(x[0]), float(d["z"][0]), f"{d['name']} ({side})", "black", 5.8))
    elif not own:
        last = int(np.flatnonzero(view)[-1])
        ax.text(
            x[last],
            d["z"][last] - 6,
            f"{d['name']} ({np.abs(o[view]).min():.0f} m off)",
            fontsize=5.3,
            ha="center",
            va="top",
            zorder=13 + lift,
            path_effects=HALO,
        )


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


def place_long_labels(ax, sec: Section) -> None:
    """Hole labels of a long section, in rows above the ground with a thin leader down to each
    collar.

    Each label is centred over its collar and takes the lowest row in which it clears the labels
    already placed. At the long section's scale a character of an s-point label is about 1.5 s
    metres wide.
    """

    top = float(np.nanmax(sec.ground)) + 14.0
    ends: list[float] = []
    for x0, z0, text, colour, size in sorted(sec.labels, key=lambda label: label[0]):
        width = 1.5 * size * len(text)
        left = x0 - width / 2
        row = next((i for i, end in enumerate(ends) if left > end + 8.0), len(ends))
        if row == len(ends):
            ends.append(-math.inf)
        ends[row] = left + width
        z_text = top + 17.0 * row
        ax.plot([x0, x0], [z0 + 2.0, z_text - 1.0], color="0.35", lw=0.5, zorder=12)
        ax.text(
            x0,
            z_text,
            text,
            fontsize=size,
            ha="center",
            va="bottom",
            color=colour,
            zorder=13,
            path_effects=HALO,
        )
    sec.labels = []


def draw_panel(
    ax,
    cax,
    D: PackageDrawing,
    sec: Section,
    kind: str,
    *,
    long_section=False,
    window=150.0,
    own=None,
):
    """One geophysical panel: chargeability, resistivity or susceptibility, each on its own colour
    map, with the DOI line, the target volumes and the holes over it."""

    S = D.scene
    name, doi_name = {
        "charge": ("chargeability_mv_v", "doi_ip_index"),
        "rho": ("resistivity_ohm_m", "doi_dc_index"),
        "chi": ("chi", "mag_doi"),
    }[kind]
    cmap = color_ramps.colormap(PANEL_QUANTITIES[kind])
    values, alpha = sec.fine[name], np.nan_to_num(sec.fine[f"alpha:{doi_name}"], nan=1.0)
    if kind == "chi":
        draw_field(
            ax,
            sec,
            sec.fine["chi_display"],
            D.norms["chi"],
            alpha=alpha,
            extent=sec.fine_extent,
            cmap=cmap,
        )
        image = plt.cm.ScalarMappable(norm=D.norms["chi"], cmap=cmap)
        unit = f"SI, linear, 0-{D.chi_top:g} SI\nhigher values saturate" + (
            f"\nsmoothed for display, σ {S.settings.mag_smooth_m:g} m"
            if S.settings.mag_smooth_m > 0
            else ""
        )
    else:
        # Every line keeps its own colour stretch, so a section crossing two lines draws each
        # line's columns with that line's scale; the colour bar shows the line drawn over most of
        # the section.
        picks = sec.fine_pick[sec.fine_pick >= 0]
        for k in sorted(set(picks.tolist())):
            L = S.ip_lines[k]
            this_line = np.where((sec.fine_pick == k)[None, :], sec.fine[f"{name}_display"], np.nan)
            norm = L.display["charge_norm"] if kind == "charge" else L.display["rho_norm"]
            draw_field(ax, sec, this_line, norm, alpha=alpha, extent=sec.fine_extent, cmap=cmap)
        if len(picks):
            L = S.ip_lines[int(np.bincount(picks).argmax())]
            norm = L.display["charge_norm"] if kind == "charge" else L.display["rho_norm"]
            if kind == "charge":
                unit = (
                    f"mV/V ({L.line_id}), linear {norm.vmin:.1f}-{norm.vmax:.1f} (2-98 %)\n"
                    f"lower and higher values saturate\ndashed contour = {L.chargeable:.1f}, chargeable"
                )
                if np.isfinite(values).sum() > 10:
                    contour = ax.contour(
                        sec.fxs,
                        sec.fzs,
                        np.ma.masked_invalid(values),
                        levels=[L.chargeable],
                        colors="black",
                        linewidths=0.6,
                        linestyles=[CONTOUR_DASHES],
                        zorder=4,
                    )
                    for text in ax.clabel(
                        contour,
                        fmt=lambda v: f"{v:.1f} mV/V",
                        fontsize=4.6,
                        inline=True,
                        inline_spacing=2,
                    ):
                        text.set_path_effects(HALO)
            else:
                ends = [f"{v:,.0f}" if v >= 10 else f"{v:.2g}" for v in (norm.vmin, norm.vmax)]
                unit = f"ohm m ({L.line_id}), log10 {ends[0]}-{ends[1]} (2-98 %)\nlower and higher values saturate"
        else:
            norm = D.norms[name]
            unit = "mV/V" if kind == "charge" else "ohm m, log10"
        image = plt.cm.ScalarMappable(norm=norm, cmap=cmap)
        if S.settings.ip_smooth_m > 0:
            unit += f"\nsmoothed for display, σ {S.settings.ip_smooth_m:g} m"
    line = sec.fine.get(f"line:{doi_name}")
    if line is not None and np.isfinite(line).any():
        ax.plot(sec.fxs, line, zorder=4, **DOI_LINE)
    if cax is not None:
        bar = plt.colorbar(image, cax=cax, extend="max" if kind == "chi" else "both")
        if kind == "rho":
            tidy_log_bar(bar, 5.5)
        elif kind == "chi":
            bar.ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
        bar.ax.tick_params(labelsize=5.5)
        bar.set_label(unit, fontsize=6)
    ax.set_xlim(*sec.limits[:2])
    ax.set_ylim(*sec.limits[2:])
    ax.plot(sec.xs, sec.ground, color="black", lw=1.0, zorder=5)
    draw_regions(ax, D, sec)
    sec.labels = []
    draw_historical(ax, D, sec, window, long_section=long_section)
    draw_trenches(ax, D, sec, window, long_section=long_section)
    for d in S.designs:
        if d is own:
            continue
        if long_section and not d["programme"]:
            draw_design(ax, sec, d, own=False, window=window, long_section=True, thin=True)
        elif d["programme"]:
            draw_design(ax, sec, d, own=False, window=window, long_section=long_section)
    if own is not None:
        draw_design(ax, sec, own, own=True, window=window)
    if long_section:
        place_long_labels(ax, sec)
    ax.set_ylabel("elevation (m)", fontsize=6.2)
    ax.tick_params(labelsize=5.8)
    ax.grid(alpha=0.18, lw=0.4)


# ---- section words ---------------------------------------------------------------------------------
def ip_note(D: PackageDrawing, sec: Section) -> list[str]:
    """Which IP section a hole section shows and how far it lies from the plane."""

    S = D.scene
    notes = []
    for k, L in enumerate(S.ip_lines):
        cols = sec.ip_pick == k
        if not cols.any():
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


def section_text(d: dict) -> list[str]:
    row = d["row"]
    e, n, z = d["collar"]
    dip = d["dip"]

    def w(text, indent=""):
        return textwrap.wrap(
            text, 66, initial_indent=indent, subsequent_indent=" " * len(indent) + "  "
        )

    out = [
        d["label"],
        f"  collar E {e:.1f} N {n:.1f} RL {z:.1f}",
        f"  azimuth {d['azimuth_grid']:.1f} grid / {d['azimuth_true']:.1f} true /",
        f"          {d['azimuth_magnetic']:.1f} magnetic",
        f"  dip {dip:.0f}, {d['length']:.0f} m ({vertical(d['length'], dip):.0f} m vertical)",
        f"  hit fraction {num(row.get('hit_fraction')):.2f}; expected {num(row.get('expected_target_m')):.0f} m",
        f"  in the target; information {num(row.get('information_gain_nats')):.2f} nats",
        "",
        "PREDICTED TARGET INTERVAL   p10 / p50 / p90",
        f"  entry along  {fmt_q(d['entry'], '.1f')} m",
        f"  entry vert.  {fmt_q(vertical(d['entry'], dip), '.1f')} m",
        f"  exit along   {fmt_q(d['exit'], '.1f')} m",
        f"  exit vert.   {fmt_q(vertical(d['exit'], dip), '.1f')} m",
        f"  target metres p50/p90 {fmt_q(d['target_m'][1:], '.1f')} m",
    ]
    if np.isfinite(num(row.get("deviated_hit_fraction"))):
        out += [
            f"  with deviation: hit {num(row['deviated_hit_fraction']):.2f}, entry",
            f"    {fmt_q(quantiles(row, 'deviated_entry_m'), '.1f')} m, exit "
            f"{fmt_q(quantiles(row, 'deviated_exit_m'), '.1f')} m",
        ]
        if np.isfinite(num(row.get("deviated_true_width_m_p50"))):
            out.append(f"    true width {fmt_q(quantiles(row, 'deviated_true_width_m'), '.1f')} m")
    out += [
        f"  toe spread p90 {d['toe_spread_p90']:.1f} m (deviation draws)",
        "",
        "WHAT IT SHOULD CUT",
    ]
    for line in d["expect"][:5]:
        out += w(line, "- ")
    if d["nearest"]:
        out += ["", "NEAREST DRILLED HOLES"]
        for item in d["nearest"][:2]:
            h = item["hole"]
            out += w(
                f"{h['hole_id']}, {item['distance']:.0f} m {item['direction']}, {h['length']:.1f} m: {item['best']}",
                "  ",
            )
    return out


def palette_name(quantity: str) -> str:
    """The name of the shared standard's palette for ``quantity``, for captions."""

    return color_ramps.PALETTE_NAMES[color_ramps.palette_of(quantity)]


def colour_caption(D: PackageDrawing) -> str:
    smooth = D.scene.settings.mag_smooth_m
    ip_smooth = D.scene.settings.ip_smooth_m
    return (
        f"Colours: chargeability {palette_name('chargeability')}, linear, each IP line over the 2nd-98th "
        "percentile of its cells inside the DOI, dashed contour at its chargeable threshold; resistivity "
        f"{palette_name('resistivity')}, log10, each line over the same percentiles (cells held at an inversion "
        f"bound saturate at the ends); susceptibility {palette_name('susceptibility')}, linear 0-{D.chi_top:g} SI "
        f"(the larger of {CHI_DISPLAY_FLOOR_SI:g} SI and the area's 98th percentile inside the magnetic DOI, rounded "
        "up), higher values saturate"
        + (
            f", smoothed for display with a Gaussian of σ {smooth:g} m (quoted values unsmoothed)"
            if smooth > 0
            else ""
        )
        + (
            f"; chargeability and resistivity smoothed for display the same way, σ {ip_smooth:g} m, each "
            "line on its own (the stretch, the chargeable contour and quoted values unsmoothed)."
            if ip_smooth > 0
            else "."
        )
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


def section_key(ax, D: PackageDrawing, d: dict) -> None:
    """The symbols of a hole section, in the panel slot the three geophysical panels leave free."""

    S = D.scene
    ax.axis("off")
    stroke = [pe.withStroke(linewidth=3.4, foreground="black")]
    handles: list[Any] = [
        plt.Line2D(
            [],
            [],
            color=design_colour(d),
            lw=2.0,
            path_effects=stroke,
            label=f"{d['name']}, this section: thick = p50 target entry to exit",
        ),
        plt.Rectangle((0, 0), 1, 1, fc="0.45", alpha=0.35, label="its deviation envelope (p5-p95)"),
    ]
    handles += [
        plt.Line2D(
            [],
            [],
            color=design_colour(o),
            lw=2.0,
            ls=(0, (4, 2)),
            path_effects=stroke,
            label=f"{o['name']}, projected with its distance off"
            + (" (best hole, drawn on top)" if o["best"] else ""),
        )
        for o in S.designs
        if o["programme"] and o is not d
    ]
    handles += _drilled_key(S, "with its {composites}")
    handles += [
        plt.Line2D([], [], color=REGION_COLOUR, lw=1.6, label=f"target volume{S.at}"),
        plt.Line2D([], [], label="depth of investigation", **DOI_LINE),
        plt.Line2D(
            [], [], color="black", lw=0.6, ls=CONTOUR_DASHES, label="chargeable threshold (a.)"
        ),
    ]
    if S.trenches:
        handles.append(
            plt.Line2D([], [], color="saddlebrown", lw=3.0, label="trench (logged zones in colour)")
        )
    ax.legend(
        handles=handles,
        loc="upper left",
        fontsize=6.0,
        frameon=False,
        title="Key",
        title_fontsize=6.6,
        alignment="left",
    )
    ax.text(
        0.0,
        0.0,
        textwrap.fill(colour_caption(D), 64),
        transform=ax.transAxes,
        fontsize=5.6,
        va="bottom",
    )


def section_figure(D: PackageDrawing, d: dict, sec: Section):
    S = D.scene
    fig = plt.figure(figsize=A4L)
    # Panels read left to right, then down: a. and b. on top, c. below a.; the slot below b. holds
    # the key, and the text column on the right reads alongside. Panel b. sits a little left of
    # centre so its two-line colour-bar label clears the text column.
    ip_names = (
        ", ".join(
            S.ip_lines[k].line_id for k in sorted(set(sec.ip_pick[sec.ip_pick >= 0].tolist()))
        )
        or "IP"
    )
    titles = {
        "charge": f"a. Chargeability (mV/V), {ip_names} 2.5-D model; DOI: {S.ip_doi_label}",
        "rho": f"b. Resistivity (ohm m, log10), {ip_names} 2.5-D model; DOI: DC index",
        "chi": f"c. Susceptibility (SI, linear), 3-D model ({', '.join(S.mag_names)})",
    }
    for position, kind in zip(SECTION_PANELS, ("charge", "rho", "chi"), strict=True):
        ax = fig.add_axes(position)
        cax = ax.inset_axes((1.02, 0.0, 0.035, 1.0))
        draw_panel(ax, cax, D, sec, kind, window=S.settings.section_window_m, own=d)
        title = titles[kind]
        if kind == "charge":
            title += "\n" + textwrap.fill("; ".join(ip_note(D, sec)), 72)
        ax.set_title(title, fontsize=6.4, loc="left")
        ax.set_xlabel(
            f"distance along azimuth {d['azimuth_grid']:.0f} from the collar (m)", fontsize=6.0
        )
        if kind == "charge":
            charge = [x for x in d["zone_values"] if x.startswith("chargeability")]
            annotate_value(ax, sec, d, f"target zone {charge[0]}" if charge else "", (0.98, 0.10))
        elif kind == "rho":
            annotate_intervals(ax, sec, d)
        else:
            chi = [x for x in d["zone_values"] if x.startswith("susceptibility")]
            annotate_value(ax, sec, d, f"target zone {chi[0]}" if chi else "", (0.98, 0.04))
    section_key(fig.add_axes((0.405, 0.06, 0.255, 0.35)), D, d)
    text = fig.add_axes((0.727, 0.12, 0.265, 0.76))
    text.axis("off")
    text.text(
        0.0, 1.0, "\n".join(section_text(d)), fontsize=5.6, va="top", family="DejaVu Sans Mono"
    )
    bars = [el for el in S.elements if el in D.composite_norms]
    for i, el in enumerate(bars):
        cax = fig.add_axes((0.732 + i * 0.088, 0.075, 0.072, 0.010))
        bar = plt.colorbar(
            plt.cm.ScalarMappable(norm=D.composite_norms[el], cmap=COMPOSITE_CMAP),
            cax=cax,
            orientation="horizontal",
        )
        tidy_log_bar(bar, 4.8)
        bar.set_label(f"drilled {el} composite (%)", fontsize=5.0)
    search = S.spec["designs"]["search"]
    legend = (
        f"Grey band = drilling deviation envelope (p5-p95 of {int(search.get('deviation_draws', 64))} paths: "
        f"{search.get('sd_azimuth_deg_per_100m', 2.0)} deg/100 m azimuth, {search.get('sd_dip_deg_per_100m', 1.0)} "
        f"deg/100 m dip, {search.get('setout_sd_m', 2.0)} m set-out). Thick part = p50 target entry to exit; black "
        f"bars = p10 and p90 entry and exit; dots every 50 m. Magenta = target volume{S.at}. IP and magnetics "
        f"interpolated between cell centres{', then smoothed for display' if S.settings.mag_smooth_m > 0 or S.settings.ip_smooth_m > 0 else ''}; {doi_caption(D)}; IP within the electrode spread. Colours: see the key."
    )
    fig.suptitle(
        f"{S.title}: {d['label']}{S.at} - vertical section along the hole, true scale (1:1); azimuth "
        f"{d['azimuth_grid']:.0f} grid, dip {d['dip']:.0f}, {d['length']:.0f} m\n"
        + textwrap.fill(legend, 190),
        fontsize=7.0,
        x=0.02,
        ha="left",
        y=0.985,
    )
    return fig


def long_section_figure(D: PackageDrawing, ls: LongSection):
    S = D.scene
    sec = ls.sec
    short = "thin black line = depth of investigation"
    kinds = [
        (
            "charge",
            "a. Chargeability (mV/V, linear over each line's 2nd-98th percentiles), 2.5-D IP model within "
            f"the electrode spread; {doi_caption(D)}",
        ),
        ("rho", f"b. Resistivity (ohm m, log10), same model; {short}"),
        (
            "chi",
            f"c. Magnetic susceptibility (SI, linear 0-{D.chi_top:g}), 3-D model {', '.join(S.mag_names)}; {short}",
        ),
    ]
    W, left, (AW, PH) = LONG_PAGE_IN, LONG_LEFT_IN, LONG_PANEL_IN
    top_h, title_h, bottom_h = 1.25, 0.34, 1.7
    H = top_h + len(kinds) * (PH + title_h) + bottom_h
    fig = plt.figure(figsize=(W, H))

    def frac(x, y, w, h):
        return (x / W, y / H, w / W, h / H)

    y = H - top_h
    ax = None
    for kind, title in kinds:
        y -= title_h + PH
        ax = fig.add_axes(frac(left, y, AW, PH))
        cax = fig.add_axes(frac(left + AW + 0.12, y, 0.14, PH))
        draw_panel(ax, cax, D, sec, kind, long_section=True, window=S.settings.long_window_m)
        ax.set_title(title, fontsize=7.5, loc="left")
        L = next((L for L in S.ip_lines if L.line is sec.plane), None)
        if L is not None:
            for s in (L.electrode_from, L.electrode_to):
                ax.axvline(s, color="purple", lw=0.6, ls=":", zorder=3)
    if ax is not None:
        ax.set_xlabel(ls.axis, fontsize=8)
    scale = (sec.limits[1] - sec.limits[0]) / (AW * 0.0254)
    fig.text(
        left / W,
        1 - 0.3 / H,
        f"{S.title}: long section {ls.label}, ground to at least 350 m below it, true scale (1:1)"
        f"{S.at.replace(' at ', '; targets and designs at ')}",
        fontsize=14,
        fontweight="bold",
        va="top",
    )
    programme = any(d["programme"] for d in S.designs)
    options = any(not d["programme"] for d in S.designs)
    fig.text(
        left / W,
        1 - 0.68 / H,
        f"Scale about 1:{scale:,.0f} at {W:.0f} x {H:.1f} in. EPSG:{S.epsg}; elevations {S.vertical_datum}. "
        f"Holes within {S.settings.long_window_m:.0f} m projected with their distance off the section"
        + (
            f"; drilled holes carry their {composite_words(S)} ({', '.join(S.elements)}, "
            f"{palette_name('concentration')}, log) as strips beside them. "
            if S.holes
            else ". "
        )
        + (
            "Programme holes thick with their deviation envelope and p50 target entry to exit; "
            if programme
            else ""
        )
        + ("Pareto-optimal options thin blue. " if options else "")
        + ("Magenta = target volume. " if S.volumes else "")
        + "Purple dotted = end electrodes of the line. Thin black line = depth of investigation "
        f"(IP and DC index {S.ip_doi_level}, magnetic sensitivity index {S.mag_doi_level}). "
        + colour_caption(D),
        fontsize=7.5,
        va="top",
        wrap=True,
    )
    stroke = [pe.withStroke(linewidth=3.4, foreground="black")]
    handles: list[Any] = _drilled_key(S, "vertical")
    if S.volumes:
        handles.append(plt.Line2D([], [], color=REGION_COLOUR, lw=1.6, label="target volume"))
    handles += [
        plt.Line2D([], [], label="depth of investigation", **DOI_LINE),
        plt.Line2D(
            [], [], color="black", lw=0.6, ls=CONTOUR_DASHES, label="chargeable threshold (a.)"
        ),
    ]
    if options:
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
    if programme:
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
        if d["programme"]
    ]
    fig.legend(
        handles=handles,
        loc="lower left",
        bbox_to_anchor=(left / W, 0.12 / H),
        ncol=4,
        fontsize=7,
        frameon=False,
    )
    for i, el in enumerate([el for el in S.elements if el in D.composite_norms]):
        cax = fig.add_axes(frac(left + AW - 3 * 1.6 + i * 1.6 + 0.2, 0.95, 1.2, 0.1))
        bar = plt.colorbar(
            plt.cm.ScalarMappable(norm=D.composite_norms[el], cmap=COMPOSITE_CMAP),
            cax=cax,
            orientation="horizontal",
        )
        tidy_log_bar(bar, 5.5)
        bar.set_label(f"drilled {el} (%)", fontsize=6)
    return fig
