"""Shared drillhole display geometry and styling; symbol dimensions are not measurements."""

from __future__ import annotations

import math
from numbers import Real

import numpy as np

from mining_pipeline.core.drilling.interval_logs import hole_positions
from mining_pipeline.products import color_ramps

#: How tall the post marking a collar-only hole stands, in the trace radii of the view's holes.
COLLAR_POST_RADII = 5.0
COLLAR_POST_BASIS = (
    "No trace: the hole's depth was never recorded, so nothing is drawn below the ground. A post "
    "stands on its collar to mark it; its height is a display symbol, not a measurement."
)


def drillhole_path(hole: dict, *, post_m: float | None = None) -> dict | None:
    """Use supported surveyed paths or explicit collar/toe coordinates without inventing positions.

    A collar-only hole (``collar_only``) has no path below the ground. Given ``post_m`` it is
    drawn as a post that tall standing on its collar, so the page draws, names and picks it as
    any hole; without, it has no path."""
    if hole.get("collar_only"):
        return _collar_post(hole, post_m)
    keys = ("e", "n", "z", "depth_m")
    if not all(
        isinstance(hole.get(key), Real) and not isinstance(hole[key], bool | np.bool_)
        for key in keys
    ):
        return None
    try:
        depth = float(hole["depth_m"])
        collar = np.asarray([hole.get(key) for key in ("e", "n", "z")], dtype=float)
    except KeyError, TypeError, ValueError:
        return None
    if not math.isfinite(depth) or depth <= 0 or not np.isfinite(collar).all():
        return None
    if hole.get("surveys"):
        count = max(1, math.ceil(depth / 2))
        depths = sorted(
            {depth * i / count for i in range(count + 1)}
            | {row["depth_m"] for row in hole["surveys"] if 0 <= row["depth_m"] <= depth}
        )
        points = hole_positions(hole, depths)
        if points is None:
            return None
        basis = str(
            hole.get("path_basis") or "Minimum-curvature display from supplied grid-north stations"
        )
        if depth > max(row["depth_m"] for row in hole["surveys"]):
            basis += "; beyond the final survey station, the last supplied tangent is extended for display"
    else:
        if not all(
            isinstance(hole.get(key), Real) and not isinstance(hole[key], bool | np.bool_)
            for key in ("e1", "n1", "z1")
        ):
            return None
        try:
            toe = np.asarray([hole.get(key) for key in ("e1", "n1", "z1")], dtype=float)
        except TypeError, ValueError:
            return None
        if not np.isfinite(toe).all() or np.array_equal(collar, toe):
            return None
        depths = [0.0, depth]
        points = [collar.tolist(), toe.tolist()]
        basis = str(
            hole.get("path_basis")
            or "Straight display between recorded collar and toe; deviation not measured"
        )
    return {
        "points": points,
        "depths_m": depths,
        "path_basis": basis,
        "geometry_authority": "display_only",
    }


def _collar_post(hole: dict, post_m: float | None) -> dict | None:
    try:
        collar = np.asarray([hole.get(key) for key in ("e", "n", "z")], dtype=float)
    except TypeError, ValueError:
        return None
    if post_m is None or not post_m > 0 or not np.isfinite(collar).all():
        return None
    return {
        "points": [collar.tolist(), (collar + [0.0, 0.0, post_m]).tolist()],
        "depths_m": [0.0, 0.0],
        "path_basis": COLLAR_POST_BASIS,
        "geometry_authority": "display_only",
    }


def hole_color(style: dict, hole: dict) -> list[float]:
    """The colour ``style`` (:func:`drillhole_style`) draws ``hole`` in: a proposed hole's, a
    historical hole's (kind ``historical``) or a hole of the current drilling's."""

    kind = hole.get("kind")
    if kind == "proposed":
        return style["planned_color"]
    return style["historical_color" if kind == "historical" else "actual_color"]


def campaign_qml(field: str, symbol, *, geometry_type: int) -> str:
    """A QGIS style drawing each hole of a layer in its campaign's colour
    (``color_ramps.hole_colour``): a hole whose ``field`` reads ``historical`` in the historical
    holes' colour, every other (a drilling specification may name its recent role) in the current
    holes'. ``symbol`` makes the symbol from a QGIS ``r,g,b,a`` colour."""

    from mining_pipeline.products.qgis_project import categorized_qml, qgis_rgba

    categories = [
        (campaign, f"{campaign} drill hole", symbol(qgis_rgba(color_ramps.hole_colour(historical))))
        for campaign, historical in (("current", False), ("historical", True))
    ]
    return categorized_qml(
        f"if(\"{field}\" = 'historical', 'historical', 'current')",
        categories,
        geometry_type=geometry_type,
    )


def drillhole_style(scene: dict) -> dict:
    """Size symbols from drill support, independently of terrain or model extents."""
    lengths = []
    for hole in scene.get("drillholes", []):
        path = drillhole_path(hole)
        if path is not None:
            points = np.asarray(path["points"], dtype=float)
            lengths.append(float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum()))
    reference_length = max(lengths, default=1.0)
    radius = reference_length / 110

    return {
        "version": 3,
        "geometry_authority": "display_only",
        "radius_is_physical": False,
        "size_basis": "Exaggerated display symbols; radius is longest supported trajectory length / 110, not a measured borehole radius",
        "reference_length_m": reference_length,
        "radius_m": radius,
        "interval_radius_m": radius * 1.04,
        "point_radius_m": radius * 1.25,
        "collar_post_m": radius * COLLAR_POST_RADII,
        "tube_sides": 24,
        "sphere_theta_resolution": 16,
        "sphere_phi_resolution": 12,
        # Far off, a trace and a pXRF track keep these widths on screen however thin their
        # radius would draw them; close up they take their radius and width in metres.
        "trace_minimum_px": 3.0,
        "track_width_m": radius * 1.5,
        "track_minimum_px": 6.0,
        # A hole of the current drilling, and a hole of the historical campaigns (its kind
        # ``historical``), traced or marked by its collar post (hole_color).
        "actual_color": list(color_ramps.hex_to_rgb(color_ramps.hole_colour(False))),
        "historical_color": list(color_ramps.hex_to_rgb(color_ramps.hole_colour(True))),
        "trace_halo_color": list(color_ramps.hex_to_rgb(color_ramps.DRILL_TRACE_HALO)),
        # The rim of a trench channel cut into the ground, where its record names no other.
        "trench_color": list(color_ramps.hex_to_rgb(color_ramps.TRENCH_COLOUR)),
        # Every proposed hole, whatever its class, drawn as a continuous line along its planned
        # path and a sleeve wider over its predicted target interval; the best-ranked hole of
        # each drill calculation is drawn wider. The 3-D view draws a hole in its drill package's
        # colour (proposal.package_colour) and in this one only where the scene records none.
        "planned_color": list(color_ramps.hex_to_rgb(color_ramps.PROPOSED_HOLE_COLOUR)),
        "proposed_best_radius_m": radius * 1.6,
        "proposed_target_radius_m": radius * 2.2,
        # A proposed hole's line and sleeves are cased in the trace's dark rim colour this many
        # pixels on each side, as its drill package strokes it in black: in the two tones one
        # lies 15 CIEDE2000 or more from every colour the hole can cross, the drawing standard's
        # two-tone rule (tests/test_scene_drawing_standard.py).
        "proposed_casing_px": 1.5,
        "inactive_color": [107 / 255, 123 / 255, 141 / 255],
        "missing_color": [168 / 255, 173 / 255, 180 / 255],
        "qualified_color": [168 / 255, 173 / 255, 180 / 255],
        "conflict_color": [242 / 255, 164 / 255, 239 / 255],
        # The stripes over the grey of a reading not on the reference scale: hatched, so it is
        # never read as a reading below detection (plain grey) or as a class.
        "hatch_color": [72 / 255, 76 / 255, 82 / 255],
        # A logged description or rock class has no legend of its own: the shared categorical
        # palettes, the wide one only for a channel of more than ten classes.
        "categorical_palette": [
            list(color_ramps.hex_to_rgb(c)) for c in color_ramps.categorical_colours(10)
        ],
        "categorical_palette_wide": [
            list(color_ramps.hex_to_rgb(c)) for c in color_ramps.categorical_colours(20)
        ],
        # Numeric log channels carry no quantity of their own; they are the drilled assays and
        # pXRF readings, so they take the geochemistry palette.
        "numeric_palette": (
            color_ramps.lut(color_ramps.palette_of("concentration")) / 255
        ).tolist(),
        "point_palette": (color_ramps.lut(color_ramps.palette_of("concentration")) / 255).tolist(),
    }
