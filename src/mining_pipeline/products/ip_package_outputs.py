"""The IP packages' standard outputs (``products.package_outputs``), beside their sheets.

The IP package (``SECTIONS``) holds in its GeoPackage the lines, their electrodes with station
chainage, the stretches where each section reaches its run's chargeable threshold inside its IP
depth of investigation, the detail areas and the licence; its tables are the lines, the readings
set aside, the fits, the colour stretches and the chargeable stretches. The IP 3-D package
(``VOLUMES``) holds the lines and, of each joint 3-D model, the shell, conductor, resistor and
class footprints, and in ``rasters/`` every depth slice the run wrote, each with a layer marking
the cells beyond the model's depth of investigation, which the project can grey out; its tables
are the lines, the fits, the colour stretches and the depth slices. A model with more than one
chargeability fit gives each fit its own chargeability slices, footprints and rows. Both close
with the package's Table 1 (``products.table1``). Everything is read from what the package
drew; nothing is recalculated.

The words the sheets and Table 1 share for what a run recorded (why readings were set aside, how
a fit ended, which index judged the depth of investigation, the declared exclusions and repeat
acquisitions) are kept here too, where both can reach them.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.ip.contracts import (
    CHARGEABLE_CONDUCTIVE,
    CHARGEABLE_RESISTIVE,
    IP3D_CLASS_SCOPE,
    IP3D_CONDUCTOR_SCOPE,
    IP3D_RESISTOR_SCOPE,
    IP3D_SCOPE,
    recorded_chargeable_floor,
)
from mining_pipeline.core.ip.survey import file_time
from mining_pipeline.products import (
    color_ramps,
    geology_map,
    map_sheets,
    package_outputs,
    sheet_package,
)
from mining_pipeline.products.ip_section_display import DOI_MEDIAN_WORDS

if TYPE_CHECKING:
    from mining_pipeline.products.ip_package import _Context
    from mining_pipeline.products.ip_section_display import Section

__all__ = [
    "SECTIONS",
    "VOLUMES",
    "DOI_SHORT",
    "DOI_WORDS",
    "DOWNWEIGHTED",
    "REASONS",
    "chargeable_below_doi",
    "chargeable_stretches",
    "declared_notes",
    "fit_confidence",
    "fit_record",
    "fit_short",
    "fit_words",
    "line_title",
    "methods",
    "reading_words",
    "reason_count",
    "repeat_notes",
    "set_aside_words",
    "threshold_rule_words",
    "write_outputs",
]


def line_title(line_id: str) -> str:
    """A line as a title names it: 'Line BT-1B-03', but a line whose id already says so as it
    is ('Line-1'), not 'Line Line-1'."""

    return line_id if line_id.casefold().startswith("line") else f"Line {line_id}"


#: The two IP packages, by the ``package`` their index names: the 2.5-D sections of the lines,
#: and the joint 3-D models of some of them, which the licence project files beside each other.
SECTIONS, VOLUMES = "ip", "ip-3d"
#: The opacity of the white mask the project offers over a depth slice's cells beyond the model's
#: depth of investigation. The mask is hidden when the project opens, so every slice is seen in
#: full colour as the depth sheets draw it, and can be turned on to grey those cells out.
BEYOND_MASK_OPACITY = 0.7
#: The reason a reading stays in the fits with a larger IP uncertainty rather than being set aside.
DOWNWEIGHTED = "decay_shape_warning_downweighted"
FIT_KEYS = (
    "status",
    "normalised_rms",
    "objective_normalised_rms",
    "iterations",
    "data_loss",
    "target_phi_d",
    "phi_d",
    "large_residuals",
)
QUANTITIES = (
    ("chargeability", "Chargeability", "doi_ip", "IP"),
    ("resistivity", "Resistivity", "doi_dc", "DC"),
)
#: The footprint layer drawn of each body set a joint 3-D run writes, by the set's scope
#: (``core.ip.package.FOOTPRINTS``): the layer's name before the run, the words its title names
#: it by and the quantity its shells were contoured from.
SHELL_FOOTPRINTS = {
    IP3D_SCOPE: ("shell_footprints", "shell footprints", "chargeability"),
    IP3D_CONDUCTOR_SCOPE: ("conductor_footprints", "conductor footprints", "conductivity"),
    IP3D_RESISTOR_SCOPE: ("resistor_footprints", "resistor footprints", "resistivity"),
    IP3D_CLASS_SCOPE: ("class_footprints", "chargeable ground by resistivity", "classes"),
}
STRETCH_COLUMNS = (
    "line_id", "run_id", "from_m", "to_m", "length_m", "peak_mv_v", "median_mv_v",
    "peak_depth_m", "top_depth_m", "base_depth_m", "open_at_depth", "threshold_mv_v",
)  # fmt: skip


#: How the Methods sheet says the geological maps are drawn where the package draws depth
#: slices: filled on the plans, and as contacts above the slices in the QGIS project.
SLICE_CONTACTS = (
    "each unit filled pale in the colour standard's geology colour for its code under the data "
    "on the plans, and as their units' contacts over the depth slices in the QGIS project"
)


def fit_record(fit: dict) -> dict:
    """A fit's status, misfit and iterations as its run recorded them."""

    return {key: fit.get(key) for key in FIT_KEYS}


def threshold_rule_words(lines) -> str:
    """The chargeable threshold's rule as ``lines``' runs recorded it (``core.ip.contracts``):
    the higher of the floor of each line's chargeability definition, named with its floor, and
    the line's 90th percentile by area inside its IP depth of investigation."""

    floors: dict[str, float] = {}
    for line in lines:
        meta = line.metadata
        floor = recorded_chargeable_floor(meta)
        definitions = meta.get("chargeability_definition") or []
        label = (meta.get("chargeable_zones") or {}).get("definition") or (
            definitions[0].get("label") if len(definitions) == 1 else ""
        )
        if floor is not None:
            floors.setdefault(str(label or "chargeability as recorded"), float(floor))
    named = "; ".join(f"{floor:g} mV/V for {label}" for label, floor in floors.items())
    return (
        "the higher of the floor of the line's chargeability definition"
        + (f" ({named})" if named else "")
        + " and the line's 90th percentile by area inside its IP depth of investigation"
    )


def fit_confidence(line) -> dict[str, Any]:
    """How far a line's fits can be trusted, as its run recorded them: each quantity's plain
    and robust normalised RMS (the root mean square of the misfits over their uncertainties,
    and of the robust loss the fit was held to, whose 1.0 is its target), its share of readings
    more than 3 uncertainties off, and how its fit ended; the members of its sensitivity
    ensemble accepted, of those run; and the share of the cells whose two DOI indices (the
    reference-model pair and the sensitivity) agree on whether the readings determine them.
    ``None`` where the run recorded none."""

    meta = line.metadata
    found: dict[str, Any] = {}
    for key in ("dc", "ip"):
        fit = meta.get(key) or {}
        large, fitted = fit.get("large_residuals"), fit.get("target_phi_d")
        found |= {
            f"{key}_nrms": fit.get("normalised_rms"),
            f"{key}_robust_nrms": fit.get("objective_normalised_rms"),
            f"{key}_share_beyond_3": large / fitted if large is not None and fitted else None,
            f"{key}_status": fit.get("status"),
        }
    ensemble = meta.get("sensitivity_ensemble") or {}
    agreement = (meta.get("depth_of_investigation") or {}).get("agreement") or {}
    return found | {
        "ensemble_accepted": ensemble.get("accepted_members"),
        "ensemble_members": ensemble.get("total_members"),
        "doi_agreement_ip": (agreement.get("ip") or {}).get("agreeing_fraction"),
        "doi_agreement_dc": (agreement.get("dc") or {}).get("agreeing_fraction"),
    }


def methods(c: _Context) -> list[str]:
    """What the package does, for its Methods sheet."""

    if c.kind == VOLUMES:
        return _volume_methods(c)
    charge = color_ramps.PALETTE_NAMES[color_ramps.palette_of("chargeability")]
    rho = color_ramps.PALETTE_NAMES[color_ramps.palette_of("resistivity")]
    statements = [
        "Each line was inverted on its own by ip.process: DC readings recover a bounded "
        "log-conductivity model, then the chargeability is recovered with that conductivity fixed "
        "(two-stage DC-to-IP inversion in SimPEG 2.5-D). Each section is drawn from its run's "
        "model cells on a 2.5 m display grid, interpolated between the cells' centres in the "
        "line's station and elevation, bilinearly among cells of one size (resistivity in "
        "log10), each cell's weight falling from its centre to nought at the centres of the "
        "cells touching it, so every value, peak and low drawn is a cell's and the drawing runs "
        "on to the model's edge; each column's uppermost cell is drawn up to the ground line (the cells "
        "follow the terrain only in steps of a cell), and nothing is smoothed. The run's depth of "
        "investigation, chargeable "
        "threshold, colour stretch and fit records are read from the cells.",
        f"Colours: chargeability on {charge}, linear, and resistivity on {rho}, logarithmic, each "
        "line over the 2nd-98th percentiles of its cells inside that quantity's depth of "
        "investigation and electrode spread.",
        "Depth of investigation: each quantity's judged index (the reference-model pair where the "
        "run found it usable, else the sensitivity index) at or below the run's threshold; on a "
        f"section, the base of the deepest such cell at each electrode, as a {DOI_MEDIAN_WORDS}.",
        "Chargeable stretches: where a section's cells reach its run's chargeable threshold "
        f"({threshold_rule_words(c.lines)}) between the ground and its IP depth of "
        "investigation, with the peak cell value and its depth, the median by area of the "
        "ground at or above the threshold, the shallowest and deepest depths at the threshold "
        "and whether it reaches the depth of investigation.",
    ]
    statements.append(
        "GeoPackage: the lines, their electrodes with station chainage, the chargeable "
        "stretches, the detail areas and the licence, each with the style it is drawn in. "
        "Tables: the lines, the readings set aside, the fits, the colour stretches and the "
        "chargeable stretches."
    )
    return [*statements, *geology_map.statement(c.geology, drawn=geology_map.FILLED)]


def _volume_methods(c: _Context) -> list[str]:
    """What the IP 3-D package does, for its Methods sheet."""

    statements = [
        "Each joint 3-D model was inverted by ip.process on one topography-following octree: "
        "the DC readings of every line recover one bounded log-conductivity model, then the "
        "chargeability is recovered with that conductivity fixed. A model whose lines measured "
        "chargeability over more than one decay window fits each window's readings on their own "
        "on that conductivity, each fit with its own chargeable threshold, depth of "
        "investigation, shells and ground (the lines' electrodes widened by half their spacing, "
        "split where two fits meet along the line midway between their nearest electrodes); a "
        "fit's values are never compared with another's.",
        "Joint 3-D model along a line: the vertical plane through the line's stations, "
        "interpolated for display in three dimensions between the centres of the model's cells, "
        "trilinearly among cells of one size (resistivity in log10), so every peak and low "
        "drawn is a cell's, each column's uppermost cell "
        "drawn up to the line's ground, beside the line's 2.5-D sections, drawn the same way, on "
        "the line's colour stretch. Depth slices: as the run wrote them, on one stretch per quantity "
        "and chargeability fit over the cells inside the model's depth of investigation (DOI "
        "index at or below its level) and not held at a bound, every cell in full colour and the "
        "edge of the depth of investigation a black line; a slice wholly beyond the depth of "
        "investigation has no page, only its raster.",
        "Shell footprints: the outline in plan of each body the run drew at its chargeability "
        "levels, each fit's apart. Conductor footprints: the same of each conductor shell "
        "(conductivity at its percentile levels, in mS/m), in the colour its resistivity takes "
        "on the resistivity slices; resistor footprints the same of each resistor shell "
        "(resistivity at its percentile levels, in ohm m). Chargeable ground by resistivity: "
        "the outline of each shell of the chargeability at or above its fit's chargeable "
        "threshold in the cells below the model's median resistivity (chargeable, conductive) "
        "and at or above it (chargeable, resistive).",
    ]
    if any(volume.unfitted for volume in c.volumes):
        statements.append(
            "A line a 3-D run inverted for resistivity only has no 3-D chargeability panel; each "
            "fit's chargeability slices and shells keep to the ground of its own lines, the "
            "resistivity slices to the ground of every line."
        )
    statements.append(
        "GeoPackage: the lines, the shell, conductor, resistor and class footprints, the detail "
        "areas and the licence, each with the style it is drawn in. Rasters: the depth slices "
        "as their run wrote them, with a layer marking the cells beyond the depth of "
        "investigation. Tables: the lines, the fits, the colour stretches and the depth slices."
    )
    return [*statements, *geology_map.statement(c.geology, drawn=SLICE_CONTACTS)]


# ---- words -------------------------------------------------------------------------------------
#: Words for the reasons a reading is set aside or down-weighted (``quality.assess_readings``).
REASONS = {
    "chargeability_full_scale": "chargeability at the receiver's full scale",
    "primary_voltage_below_minimum": "primary voltage at or below the minimum",
    "declared_exclusion": "declared injections",
    "receiver_overload": "receiver overload",
    "invalid_geometry": "electrode geometry",
    "invalid_numeric": "unreadable values",
    "decay_shape_warning_downweighted": "decay shape",
    "repeat_polarity_reversed": "connection reversed against the reading's repeats",
    "resistance_repeat_outlier": "resistance far from the reading's repeats",
    "chargeability_repeat_outlier": "chargeability far from the reading's repeats",
}
#: The same reasons in a table cell.
REASONS_SHORT = {
    "chargeability_full_scale": "full scale",
    "primary_voltage_below_minimum": "low voltage",
    "declared_exclusion": "declared",
    "receiver_overload": "overload",
    "repeat_polarity_reversed": "reversed",
    "resistance_repeat_outlier": "R outlier",
    "chargeability_repeat_outlier": "M outlier",
}
FIT_WORDS = {
    "FIT_TARGET_REACHED": "target reached",
    "ITERATION_LIMIT": "iteration limit",
    "INPUT_ABSENT": "no readings",
}
FIT_SHORT = {"FIT_TARGET_REACHED": "target", "ITERATION_LIMIT": "iter. limit"}
DOI_WORDS = {"reference_pair": "reference pair", "sensitivity": "sensitivity"}
DOI_SHORT = {"reference_pair": "pair", "sensitivity": "sens."}


def fit_words(fit: dict) -> str:
    """How a fit ended, with its normalised misfit: ``nRMS 1.01, target reached``."""

    status = str(fit.get("status", "not recorded"))
    words = FIT_WORDS.get(status, status.replace("_", " ").lower())
    if status == "ITERATION_LIMIT" and fit.get("iterations"):
        words = f"{fit['iterations']}-iteration limit"
    nrms = fit.get("normalised_rms")
    return f"nRMS {_shown(nrms)}, {words}" if nrms is not None else words


def fit_short(fit: dict) -> str:
    status = str(fit.get("status", ""))
    return f"{_shown(fit.get('normalised_rms'))} {FIT_SHORT.get(status, status.lower())}"


def reason_count(qc: dict, reason: str) -> int:
    return int((qc.get("readings_by_reason") or {}).get(reason, 0))


def set_aside_words(qc: dict, *, short: bool = False) -> str:
    reasons = qc.get("readings_by_reason") or {}
    words = REASONS_SHORT if short else REASONS
    return ", ".join(
        f"{count} {words.get(reason, REASONS.get(reason, reason.replace('_', ' ')))}"
        for reason, count in sorted(reasons.items())
        if reason != DOWNWEIGHTED and count
    )


def reading_words(qc: dict) -> str:
    """A line's readings: recorded, in each fit, set aside by reason and down-weighted."""

    text = (
        f"Readings: {qc.get('input_readings')} recorded, {qc.get('dc_used')} in the DC fit and "
        f"{qc.get('ip_used')} in the IP fit"
    )
    aside = set_aside_words(qc)
    if aside:
        text += f"; set aside: {aside}"
    weighted = reason_count(qc, DOWNWEIGHTED)
    if weighted:
        text += f"; {weighted} down-weighted for their decay shape"
    return text + "."


def _shown(value) -> str:
    return map_sheets.format_value(value) if value is not None else map_sheets.MISSING


def declared_notes(c: _Context) -> list[str]:
    notes = []
    for line in c.lines:
        for item in line.metadata.get("qc", {}).get("declared_exclusions", []):
            electrodes = ", ".join(f"{v:g}" for v in item.get("current_electrodes_m") or [])
            receivers = ", ".join(f"{v:g}" for v in item.get("potential_electrodes_m") or [])
            reason = str(item.get("reason", "")).split(". ")[0].rstrip(".")
            what = (
                f"readings of the injections at A = {electrodes} m with M at {receivers} m"
                if receivers
                else f"injections at A = {electrodes} m"
            )
            notes.append(
                f"{line.line_id}: {what} set aside by declaration "
                f"({item.get('readings', '')} readings): {reason}."
            )
    return notes


def repeat_notes(c: _Context) -> list[str]:
    notes = []
    for line in c.lines:
        for record in line.repeats:
            if not record.get("pairs"):
                continue
            resistance = record["resistance_relative_difference"]
            charge = record["chargeability_difference_mv_v"]
            notes.append(
                f"{line.line_id}: repeat acquisition {record.get('repeat_file', '')} re-measured "
                f"{record.get('quadripoles')} quadripoles ({record['pairs']} readings); "
                f"resistance differs by {resistance['median']:.1%} at the median (P90 "
                f"{resistance['p90']:.1%}), chargeability by {charge['median']:.2f} mV/V (P90 "
                f"{charge['p90']:.2f} mV/V)."
            )
    return notes


# ---- chargeable stretches ------------------------------------------------------------------------
def chargeable_stretches(s: Section) -> list[dict[str, Any]]:
    """The stretches along a line where its section's cells reach the run's chargeable threshold
    between the ground and its IP depth of investigation.

    A display column belongs to a stretch where any of its points inside that depth lies in a
    cell that reaches the threshold: the values are the cells' (``Section.cell_fields``), not
    those interpolated between their centres for the drawing. Each stretch runs from the first
    column's edge to the last's, within the electrode spread, and carries its peak value, the
    median by area of its ground at or above the threshold, the peak's depth below ground, the
    shallowest and deepest depths at which the threshold is reached, whether that ground reaches
    the depth of investigation (``open_at_depth``: the lowest point above the DOI line of one of
    its columns reaches the threshold, so the readings do not see where it ends) and its trace
    along the line in ``geometry``.
    """

    from shapely.geometry import LineString

    line = s.line
    threshold = float(line.chargeable_mv_v)
    if not math.isfinite(threshold) or len(s.x) < 2:
        return []
    inside = (s.z[:, None] >= s.doi["chargeability"][None, :]) & (s.z[:, None] <= s.ground[None, :])
    field = s.cell_fields["chargeability"]
    values = np.where(inside & np.isfinite(field), field, -np.inf)
    peaks = values.max(axis=0)
    reached = peaks >= threshold
    edges = np.flatnonzero(np.diff(np.r_[0, reached.astype(np.int8), 0]))
    half = float(s.x[1] - s.x[0]) / 2
    stations = line.stations
    along = stations.station_m.to_numpy(float)
    found = []
    for start, stop in zip(edges[::2], edges[1::2], strict=True):
        columns = np.arange(start, stop)
        begin = max(float(s.x[start]) - half, line.electrode_from)
        end = min(float(s.x[stop - 1]) + half, line.electrode_to)
        peak = int(columns[np.argmax(peaks[columns])])
        peak_depth = s.ground[peak] - s.z[int(np.argmax(values[:, peak]))]
        tops = [
            s.ground[column] - s.z[np.flatnonzero(values[:, column] >= threshold).max()]
            for column in columns
        ]
        bases = [
            s.ground[column] - s.z[np.flatnonzero(values[:, column] >= threshold).min()]
            for column in columns
        ]
        reached_values = values[:, columns][values[:, columns] >= threshold]
        lowest = [int(np.flatnonzero(inside[:, column]).min()) for column in columns]
        open_at_depth = any(
            values[row, column] >= threshold for row, column in zip(lowest, columns, strict=True)
        )
        chainage = np.unique(np.r_[begin, s.x[columns], end].clip(begin, end))
        trace = LineString(
            np.c_[
                np.interp(chainage, along, stations.easting.to_numpy(float)),
                np.interp(chainage, along, stations.northing.to_numpy(float)),
            ]
        )
        found.append(
            {
                "line_id": line.line_id,
                "run_id": line.run_id,
                "from_m": round(begin, 2),
                "to_m": round(end, 2),
                "length_m": round(end - begin, 2),
                "peak_mv_v": round(float(peaks[peak]), 2),
                "median_mv_v": round(float(np.median(reached_values)), 2),
                "peak_depth_m": round(float(peak_depth), 1),
                "top_depth_m": round(float(min(tops)), 1),
                "base_depth_m": round(float(max(bases)), 1),
                "open_at_depth": bool(open_at_depth),
                "threshold_mv_v": round(threshold, 2),
                "geometry": trace,
            }
        )
    return found


def chargeable_below_doi(s: Section) -> int:
    """How many of the model's cells within the electrode spread reach the run's chargeable
    threshold with their centre below the section's drawn chargeability DOI line. They are drawn
    in full colour like every cell, but the readings did not set them: below the line the model
    holds what the inversion's reference model and smoothing put there."""

    line = s.line
    threshold = float(line.chargeable_mv_v)
    if not math.isfinite(threshold) or len(s.x) < 2:
        return 0
    cells = line.cells
    along = cells["along_m"].to_numpy(float)
    spread = (along >= line.electrode_from) & (along <= line.electrode_to)
    doi = np.interp(along, s.x, s.doi["chargeability"])
    below = cells["elevation_m"].to_numpy(float) < doi
    reached = cells["chargeability_mv_v"].to_numpy(float) >= threshold
    return int((spread & below & reached).sum())


# ---- the outputs ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class _Slice:
    """A depth slice copied into ``rasters/``, with its beyond-DOI mask and their counts."""

    run_id: str
    depth: float
    quantity: str
    label: str
    index: str
    scale: color_ramps.ColorScale
    raster: str
    mask: str | None
    cells: int
    cells_inside_doi: int | None


def write_outputs(
    c: _Context,
    folder: Path,
    stem: str,
    *,
    files: Sequence[Any],
    tables: Sequence[package_outputs.Table] = (),
) -> None:
    """Write the package's GeoPackage, rasters, tables, sources, QGIS project and index into
    ``folder`` (``package/``), named from ``stem`` (``<project>_IP_Package``), after its sheets
    and facts. ``tables`` join the package's own: its Table 1, which the package assembled for
    its sheets."""

    stretches = c.stretches
    slices = _write_rasters(c, folder)
    layers = _layers(c, stretches)
    title = f"{c.project}: " + (
        "DC/IP sections" if c.kind == SECTIONS else "joint 3-D DC/IP models"
    )
    package_outputs.write_outputs(
        folder, stem, title=title, epsg=c.epsg, layers=layers,
        tables=[*_tables(c, stretches, slices), *tables], files=files, rasters=_rasters(slices),
        background=c.background,
    )  # fmt: skip
    package_outputs.write_index(folder, stem, project=c.project, package=c.kind)


def _layers(c: _Context, stretches: list[dict]) -> list[package_outputs.Layer]:
    import geopandas as gpd

    from mining_pipeline.core.ip.package import read_footprints
    from mining_pipeline.products.qgis_project import (
        categorized_qml,
        line_symbol,
        point_symbol,
        polygon_outline,
        single_symbol_qml,
    )

    crs = f"EPSG:{c.epsg}"
    summary = _line_rows(c, stretches) if c.kind == SECTIONS else _volume_line_rows(c)
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        summary, geometry=[line.trace for line in c.lines], crs=crs
    )
    colours = {c.area_of(line.line_id): c.colour_of(line.line_id) for line in c.lines}
    line_style = categorized_qml(
        "detail_area",
        [
            (area, f"{area} lines" if area else "other lines", line_symbol(_rgba(colour), 0.6))
            for area, colour in colours.items()
        ],
        geometry_type=1,
    )
    stations = pd.concat(
        [
            line.stations.assign(line_id=line.line_id, run_id=line.run_id)[
                ["line_id", "run_id", "station_m", "elevation_m", "easting", "northing"]
            ]
            for line in c.lines
        ],
        ignore_index=True,
    )
    electrodes = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        stations, geometry=gpd.points_from_xy(stations.easting, stations.northing), crs=crs
    )
    top = color_ramps.stops(color_ramps.palette_of("chargeability"))[-1][1]
    stretch_frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(stretches, columns=list(STRETCH_COLUMNS)),
        geometry=[item["geometry"] for item in stretches],
        crs=crs,
    )
    layers = [
        package_outputs.Layer(
            "lines", lines, "DC/IP lines", "Lines", style=line_style, label="line_id"
        ),
    ]
    if c.kind == SECTIONS:
        layers += [
            package_outputs.Layer(
                "chargeable_stretches", stretch_frame, "Chargeable stretches inside the IP DOI",
                "Lines", style=single_symbol_qml(line_symbol(_rgba(top), 1.4), geometry_type=1),
            ),
            package_outputs.Layer(
                "electrodes", electrodes, "Electrodes (station chainage)", "Lines",
                style=single_symbol_qml(point_symbol("0,0,0,255", 0.9), geometry_type=0),
                label="station_m", label_scale=package_outputs.DETAIL_LABEL_SCALE,
            ),
        ]  # fmt: skip
    for volume in c.volumes:
        for scope, (name, words, quantity) in SHELL_FOOTPRINTS.items():
            shells = read_footprints(volume, c.epsg, scope=scope)
            if shells is None:
                continue
            # The chargeability shells keep to the lines whose chargeability their fit inverted;
            # the conductors and resistors are the resistivity's, which every line speaks for.
            charge = quantity == "chargeability"
            scale = c.volume_scales[(volume.key, "chargeability" if charge else "resistivity")]
            lines = volume.chargeability_lines if charge else volume.lines
            title = f"Joint 3-D model {words} ({volume.run_id}" + (
                f", fit of {', '.join(volume.chargeability_lines)})"
                if charge and volume.fits > 1
                else ")"
            )
            layers.append(
                package_outputs.Layer(
                    f"{name}_{_table_name(volume.key)}",
                    shells.assign(run_id=volume.run_id, lines=", ".join(lines)),
                    title,
                    "Joint 3-D model shells",
                    style=_class_style(shells)
                    if quantity == "classes"
                    else _shell_style(shells, scale, quantity),
                    visible=False,
                )  # fmt: skip
            )
    if c.areas:
        areas = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "name": [name for name, _, _, _ in c.areas],
                "lines": [", ".join(ids) for _, _, ids, _ in c.areas],
            },
            geometry=[geometry for _, geometry, _, _ in c.areas],
            crs=crs,
        )
        style = categorized_qml(
            "name",
            [(name, name, polygon_outline(_rgba(colour), 0.6)) for name, _, _, colour in c.areas],
            geometry_type=2,
        )
        layers.append(
            package_outputs.Layer(
                "areas", areas, "Detail areas", package_outputs.OUTLINES, style=style
            )
        )
    if c.boundary:
        licence = gpd.GeoDataFrame(geometry=list(c.boundary), crs=crs)  # ty: ignore[no-matching-overload]
        style = single_symbol_qml(
            polygon_outline(_rgba(map_sheets.BOUNDARY_COLOUR), 0.5, dash=True), geometry_type=2
        )
        layers.append(
            package_outputs.Layer(
                "licence", licence, "Licence", package_outputs.OUTLINES, style=style
            )
        )
    # The project opens on a depth slice where it draws any, so the maps are drawn as contacts
    # above the slices; otherwise they are filled beneath the lines, as on the plans.
    return layers + package_outputs.geology_layers(c.geology, fill=not c.volumes)


def _class_style(shells) -> str:
    """Each class's shell outlines in the colour the 3-D view draws its shells in."""

    from mining_pipeline.products.qgis_project import categorized_qml, polygon_outline
    from mining_pipeline.products.scene_compose import shell_colour

    return categorized_qml(
        "quantity",
        [
            (
                quantity,
                quantity.replace("_", ", ", 1).capitalize(),
                polygon_outline(
                    ",".join(str(round(v * 255)) for v in shell_colour(quantity)) + ",255",
                    0.6,
                ),
            )
            for quantity in (CHARGEABLE_CONDUCTIVE, CHARGEABLE_RESISTIVE)
        ],
        geometry_type=2,
    )


def _shell_style(shells, scale: color_ramps.ColorScale, quantity: str = "chargeability") -> str:
    """Each shell's outline in the colour its level takes on the depth sheets, by the
    ``quantity`` the shells were contoured from: a chargeability shell's level on the
    chargeability ``scale``; a resistor's (resistivity in ohm m) on the resistivity ``scale``, so
    the more resistive shell is the brighter; a conductor's (conductivity in mS/m) as the
    resistivity it is, a thousand divided by it, on the same scale, so the more conductive shell
    is the darker, as the 3-D view draws both."""

    from mining_pipeline.products.qgis_project import (
        categorized_qml,
        polygon_outline,
        single_symbol_qml,
    )

    if not {"body", "level"} <= set(shells.columns):
        return single_symbol_qml(polygon_outline("0,0,0,255", 0.6), geometry_type=2)
    bodies = shells.drop_duplicates("body")
    levels = bodies.level.to_numpy(float)
    colours = color_ramps.colourize(
        1000.0 / levels if quantity == "conductivity" else levels, scale
    )
    words = _SHELL_WORDS[quantity]
    return categorized_qml(
        "body",
        [
            (str(body.body), words(body), polygon_outline(f"{r},{g},{b},255", 0.6))
            for body, (r, g, b, _) in zip(bodies.itertuples(), colours, strict=True)
        ],
        geometry_type=2,
    )


def _conductor_words(body) -> str:
    level = float(body.level)
    words = f"{level:.3g} mS/m ({_ohm_m(1000.0 / level)} ohm m)"
    if pd.notna(getattr(body, "percentile", None)):
        return f"conductivity P{float(body.percentile):g} of the model, {words}"
    return f"conductivity {words}"


def _resistor_words(body) -> str:
    words = f"{_ohm_m(float(body.level))} ohm m"
    if pd.notna(getattr(body, "percentile", None)):
        return f"resistivity P{float(body.percentile):g} of the model, {words}"
    return f"resistivity {words}"


def _ohm_m(value: float) -> str:
    """A resistivity to three significant figures, in plain digits however large."""

    rounded = float(f"{value:.3g}")
    return f"{rounded:,.0f}" if rounded >= 100 else f"{rounded:g}"


def _shell_words(body) -> str:
    level = f"{float(body.level):.1f} mV/V"
    if str(getattr(body, "level_kind", "")) == "percentile" and pd.notna(
        getattr(body, "percentile", None)
    ):
        return f"P{float(body.percentile):g} of the model, {level}"
    return f"chargeable threshold, {level}"


#: How a shell is named in its footprint layer's legend, by the quantity it was contoured from.
_SHELL_WORDS = {
    "chargeability": _shell_words,
    "conductivity": _conductor_words,
    "resistivity": _resistor_words,
}


def _table_name(text: str) -> str:
    return sheet_package.safe_name(text.replace("-", "_"), "volume").lower()


def _rgba(colour: str) -> str:
    from matplotlib.colors import to_rgb

    red, green, blue = (round(value * 255) for value in to_rgb(colour))
    return f"{red},{green},{blue},255"


# ---- rasters -------------------------------------------------------------------------------------
def _write_rasters(c: _Context, folder: Path) -> list[_Slice]:
    """Each depth slice the run wrote, copied as written, and beside it a mask of its
    cells beyond the model's depth of investigation (1 there, no data elsewhere)."""

    found = []
    for volume in c.volumes:
        run = sheet_package.safe_name(volume.key, "run")
        for depth, held in volume.slices.items():
            for name, label, index, _ in QUANTITIES:
                # The model's one resistivity is copied with its first fit.
                if name not in held or (name == "resistivity" and volume.fit > 1):
                    continue
                raster = f"rasters/{run}_{label}_{depth:03.0f}m.tif"
                atomic_bytes(folder / raster, held[name].read_bytes())
                values = _values(held[name])
                mask, inside = None, None
                if index in held:
                    resolved = _values(held[index])
                    if resolved.shape != values.shape:
                        raise ValueError(f"{held[index].name} is not on {held[name].name}'s grid")
                    resolved = np.isfinite(resolved) & (resolved <= volume.doi_threshold)
                    mask = f"rasters/{run}_{label}_{depth:03.0f}m_beyond_DOI.tif"
                    _write_mask(folder / mask, held[name], np.isfinite(values) & ~resolved)
                    inside = int((np.isfinite(values) & resolved).sum())
                found.append(
                    _Slice(
                        run_id=volume.key, depth=depth, quantity=name, label=label,
                        index=index, scale=c.volume_scales[(volume.key, name)], raster=raster,
                        mask=mask, cells=int(np.isfinite(values).sum()), cells_inside_doi=inside,
                    )
                )  # fmt: skip
    return found


def _values(path: Path) -> np.ndarray:
    import rasterio

    with rasterio.open(path) as source:
        return source.read(1, masked=True).astype(float).filled(np.nan)


def _write_mask(path: Path, like: Path, beyond: np.ndarray) -> None:
    import rasterio
    from rasterio.io import MemoryFile

    with rasterio.open(like) as source:
        profile = {
            "driver": "GTiff", "width": source.width, "height": source.height, "count": 1,
            "dtype": "uint8", "nodata": 0, "crs": source.crs, "transform": source.transform,
            "compress": "deflate",
        }  # fmt: skip
    with MemoryFile() as memory:
        with memory.open(**profile) as target:
            target.write(beyond.astype("uint8"), 1)
        atomic_bytes(path, memory.read())


def _rasters(slices: Sequence[_Slice]) -> list[package_outputs.Raster]:
    """The depth slices as the project lists them: a group per depth holding each quantity's
    slice on its sheet's colour scale under its beyond-DOI mask, each model's shallowest
    chargeability shown and every mask hidden. The models of a licence cover separate areas, so showing one of each
    hides none of the others.

    The project draws each cell as inverted, as the sheets do (nearest), and the mask cell by
    cell with it, so its edge follows the slice's cells: a white ramp over its one value, the
    cells within the DOI being its no-data."""

    from mining_pipeline.products.qgis_project import RasterStyle, style_from_scale

    if not slices:
        return []
    mask = RasterStyle(
        kind="pseudocolor", minimum=0.0, maximum=1.0, ramp=((0.0, "#ffffff"), (1.0, "#ffffff")),
        opacity=BEYOND_MASK_OPACITY,
    )  # fmt: skip
    shallowest: dict[str, float] = {}
    for item in slices:
        shallowest[item.run_id] = min(item.depth, shallowest.get(item.run_id, item.depth))
    several = len(shallowest) > 1
    found = []
    for item in slices:
        group = f"Joint 3-D model, {item.depth:g} m below ground" + (
            f" ({item.run_id})" if several else ""
        )
        shown = item.depth == shallowest[item.run_id] and item.quantity == "chargeability"
        name = f"{item.label}, {item.depth:g} m"
        if item.mask is not None:
            found.append(
                package_outputs.Raster(
                    item.mask,
                    f"{name}: beyond its {item.index[-2:].upper()} DOI",
                    group,
                    mask,
                    visible=False,
                )  # fmt: skip
            )
        found.append(
            package_outputs.Raster(
                item.raster,
                f"{name} ({item.scale.unit})",
                group,
                style_from_scale(item.scale),
                visible=shown,
            )  # fmt: skip
        )
    return found


# ---- tables --------------------------------------------------------------------------------------
def _line_rows(c: _Context, stretches: list[dict]) -> pd.DataFrame:
    """One row per line: what the summary sheet and the line pages say of it."""

    rows = []
    for line in c.lines:
        meta, s = line.metadata, c.sections[line.line_id]
        qc = meta.get("qc", {})
        bases = (meta.get("depth_of_investigation") or {}).get("basis")
        bases = bases if isinstance(bases, dict) else {}
        own = [item for item in stretches if item["line_id"] == line.line_id]
        rows.append(
            {
                "line_id": line.line_id, "run_id": line.run_id,
                "detail_area": c.area_of(line.line_id), "length_m": round(line.length_m, 1),
                "stations": len(line.stations), "electrodes": meta.get("electrodes"),
                "electrode_spacing_m": meta.get("electrode_spacing_m"),
                "array": meta.get("array"), "max_separation_m": meta.get("max_separation_m"),
                "electrode_from_m": line.electrode_from, "electrode_to_m": line.electrode_to,
                "instrument": line.support.get("instrument") or "",
                "receiver_file_dated": file_time(line.support.get("acquired_local") or ""),
                "readings_recorded": qc.get("input_readings"), "readings_dc_fit": qc.get("dc_used"),
                "readings_ip_fit": qc.get("ip_used"),
                "readings_downweighted": (qc.get("readings_by_reason") or {}).get(DOWNWEIGHTED, 0),
                **fit_confidence(line),
                "doi_threshold": line.doi_threshold, "doi_basis_ip": bases.get("ip"),
                "doi_basis_dc": bases.get("dc"), "chargeable_threshold_mv_v": line.chargeable_mv_v,
                "chargeable_stretches": len(own),
                "chargeable_length_m": round(sum(item["length_m"] for item in own), 1),
                "chargeable_cells_below_doi": chargeable_below_doi(s),
                "reciprocal_pairs": line.reciprocity.get("paired_observations"),
                "reciprocal_readings_assessed": line.reciprocity.get("observations"),
                "cells_held_at_resistivity_bound": s.held_cells,
                "decision_use": (meta.get("model_support") or {}).get("decision_use"),
            }
        )  # fmt: skip
    return pd.DataFrame(rows)


def _volume_line_rows(c: _Context) -> pd.DataFrame:
    """One row per line of the IP 3-D package: its area, its run and the joint 3-D models and
    fits that hold it."""

    return pd.DataFrame(
        [
            {
                "line_id": line.line_id,
                "run_id": line.run_id,
                "detail_area": c.area_of(line.line_id),
                "models": ", ".join(
                    volume.key for volume in c.volumes if line.line_id in volume.lines
                ),
                "chargeability_fits": ", ".join(
                    volume.key for volume in c.volumes if line.line_id in volume.chargeability_lines
                ),
            }
            for line in c.lines
        ]
    )


def _tables(c: _Context, stretches: list[dict], slices: list[_Slice]) -> list:
    if c.kind == VOLUMES:
        return _volume_tables(c, slices)
    set_aside = [
        {
            "line_id": line.line_id,
            "run_id": line.run_id,
            "reason": reason,
            "readings": count,
            "effect": "down-weighted" if reason == DOWNWEIGHTED else "set aside",
        }  # fmt: skip
        for line in c.lines
        for reason, count in sorted(
            (line.metadata.get("qc", {}).get("readings_by_reason") or {}).items()
        )
        if count
    ]
    fits, scales = [], []
    for line in c.lines:
        s = c.sections[line.line_id]
        for name, _, _, quantity in QUANTITIES:
            key = quantity.lower()
            fits.append(
                {
                    "model": "2.5-D", "lines": line.line_id, "run_id": line.run_id,
                    "quantity": quantity, **fit_record(line.metadata.get(key) or {}),
                    **_beyond(line.readings, f"{key}_normalised_residual"),
                }
            )  # fmt: skip
            scales.append(
                _scale_row("2.5-D", line.line_id, line.run_id, s.scales[name])
                | {"stretched_inside_doi": s.stretched_in_doi[name]}
            )
    tables = [
        package_outputs.Table("lines", _line_rows(c, stretches)),
        package_outputs.Table("readings_set_aside", pd.DataFrame(set_aside)),
        package_outputs.Table("fits", pd.DataFrame(fits)),
        package_outputs.Table("colour_scales", pd.DataFrame(scales)),
        package_outputs.Table(
            "chargeable_stretches", pd.DataFrame(stretches, columns=list(STRETCH_COLUMNS))
        ),
    ]
    return tables


def _volume_tables(c: _Context, slices: list[_Slice]) -> list:
    """The IP 3-D package's tables: its lines, each model's DC fit and each chargeability fit,
    the colour stretches and the depth slices."""

    fits, scales = [], []
    for volume in c.volumes:
        for name, _, _, quantity in QUANTITIES:
            # The model's one DC fit is listed with its first chargeability fit.
            if name == "resistivity" and volume.fit > 1:
                continue
            fitted = volume.chargeability_lines if name == "chargeability" else volume.lines
            fits.append(
                {
                    "model": "joint 3-D", "lines": ", ".join(fitted),
                    "run_id": volume.run_id, "fit": volume.key, "quantity": quantity,
                    **fit_record(volume.metadata.get(quantity.lower()) or {}),
                }
            )  # fmt: skip
            scales.append(
                _scale_row(
                    "joint 3-D", ", ".join(fitted), volume.key,
                    c.volume_scales[(volume.key, name)],
                )
                | {"stretched_inside_doi": True}
            )  # fmt: skip
    tables = [
        package_outputs.Table("lines", _volume_line_rows(c)),
        package_outputs.Table("fits", pd.DataFrame(fits)),
        package_outputs.Table("colour_scales", pd.DataFrame(scales)),
    ]
    if slices:
        levels = {volume.key: volume.doi_threshold for volume in c.volumes}
        tables.append(
            package_outputs.Table(
                "depth_slices",
                pd.DataFrame(
                    [
                        {
                            "run_id": item.run_id,
                            "depth_m": item.depth,
                            "quantity": item.quantity,
                            "raster": item.raster,
                            "beyond_doi_raster": item.mask or "",
                            "doi_index": item.index[-2:].upper(),
                            "doi_level": levels[item.run_id],
                            "cells": item.cells,
                            "cells_inside_doi": item.cells_inside_doi,
                        }  # fmt: skip
                        for item in slices
                    ]
                ),
            )
        )
    return tables


def _scale_row(model: str, lines: str, run_id: str, scale: color_ramps.ColorScale) -> dict:
    return {
        "model": model, "lines": lines, "run_id": run_id, "quantity": scale.quantity,
        "unit": scale.unit, "palette": color_ramps.PALETTE_NAMES[scale.palette],
        "normalization": scale.normalization, "minimum": scale.minimum,
        "maximum": scale.maximum,
    }  # fmt: skip


def _beyond(readings, column: str) -> dict:
    """The readings in a fit and the share beyond 2 uncertainties, as the data-fit sheet gives."""

    if column not in readings:
        return {"readings": None, "share_beyond_2_uncertainties": None}
    values = readings[column].to_numpy(float)
    values = values[np.isfinite(values)]
    share = round(float(np.mean(np.abs(values) > 2.0)), 4) if len(values) else None
    return {"readings": len(readings), "share_beyond_2_uncertainties": share}
