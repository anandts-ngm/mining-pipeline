"""Joint 3-D DC/IP inversion on a topography-following octree."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple

import numpy as np

from mining_pipeline.core.datasets.json_values import numpy_values_or_text
from mining_pipeline.core.datasets.run_artifacts import sha256_file

from .chargeability_groups import (
    ChargeabilityGroup,
    chargeability_groups,
    footprint_width,
    merged,
    owners,
    partition,
    run_support,
)
from .contracts import (
    CHARGEABILITY_GROUP_FIELD,
    FULL_SCALE_FIELD,
    IP3D_CONDUCTOR_SCOPE,
    IP3D_RESISTOR_SCOPE,
    IP3D_SCOPE,
    Ip3DResult,
    Settings3D,
)
from .depth_of_investigation import DoiGeometry
from .electrode_heights import electrode_heights, station_datum
from .forward_mesh import ForwardMesh, solved_on
from .geometry import (
    REMOTE_RATIO_COLUMN,
    DrapedChargeability,
    chainage_mapper,
    classify_array,
    drape_chargeability,
    drape_readings,
    geometric_factor,
    next_power_of_two,
    place_remote_electrodes,
    remote_located,
)
from .inversion import solve_chargeability, solve_models
from .model_support import (
    electrical_model_support,
    resistivity_model_support,
)
from .quality import assess_readings, qc_summary
from .readers import read_line, remote_electrodes
from .repeats import repetition
from .results import (
    POSTERIOR_RATIO_CHARGEABILITY,
    POSTERIOR_RATIO_CONDUCTIVITY,
    POSTERIOR_SD_CHARGEABILITY,
    POSTERIOR_SD_CONDUCTIVITY,
    REMOTE_AT_INFINITY,
    REMOTE_MODELLED,
    attach_chargeability,
    attach_fit,
    inversion_metadata,
    posterior_fields,
    remote_electrodes_record,
)
from .section_products import chargeable_level, weakly_chargeable
from .storage import MANIFEST, publish_collection
from .survey import ambiguous_station_positions, station_geometry
from .volume_bodies import (
    CHARGEABILITY_AT_BOUND,
    RESISTIVITY_SHELLS,
    Charged,
    Shells,
    held_at_bounds,
    write_chargeability_bodies,
    write_class_bodies,
    write_resistivity_bodies,
)
from .volume_outputs import CAVEAT, write_depth_slices, write_geopackage

__all__ = [
    "IP3D_CONDUCTOR_SCOPE",
    "IP3D_RESISTOR_SCOPE",
    "IP3D_SCOPE",
    "Ip3DResult",
    "Settings3D",
    "invert_lines_3d",
]

log = logging.getLogger(__name__)

IP3D_SUFFIX = "_Phase11_IP_Inversion_3D"
#: The QC reason of a reading left out of the chargeability fit because its line is inverted
#: for resistivity only (``Settings3D.resistivity_only_lines``).
RESISTIVITY_ONLY = "resistivity_only_line"


def _line_readings(ip_support, terrain_of, vertical_datum: str | None = None):
    """Every line with a readable receiver file, its readings placed in 3-D.

    Electrodes take the DEM's elevation, not the station file's: the mesh surface is the DEM,
    and an electrode a few metres above or below it would be draped there anyway. The station
    elevations are kept to report how far the two disagree, once for each electrode of the line
    (``electrode_heights``).
    """

    import pandas as pd

    frames = []
    line_facts = []
    for line in ip_support.lines.to_dict("records"):
        line_id = str(line["line_id"])
        acquisition = read_line(line)
        stations = ip_support.stations[ip_support.stations["line_id"] == line_id]
        if acquisition is None:
            continue
        if len(stations) < 2:
            raise ValueError(
                f"{line_id}: raw acquisition exists but needs at least two located stations"
            )
        instrument, frame = acquisition.instrument, acquisition.readings
        raw_file = acquisition.sources[0]
        mapper = chainage_mapper(stations)
        geometry = station_geometry(stations)
        ambiguous = np.zeros(len(frame), dtype=bool)
        for end in "abmn":
            e, n, z_station = mapper(frame[f"x_{end}"].to_numpy(float))
            z_terrain = np.asarray(terrain_of(e, n), dtype=float)
            finite_end = (
                ~frame[f"remote_{end}"].to_numpy(bool) if end in "bn" else np.ones(len(frame), bool)
            )
            ambiguous |= finite_end & ambiguous_station_positions(frame[f"x_{end}"], geometry)
            if not np.isfinite(z_terrain[finite_end]).all():
                raise ValueError(f"{line_id}: terrain is missing at finite electrode {end.upper()}")
            frame[f"e_{end}"], frame[f"n_{end}"] = e, n
            frame[f"z_{end}_terrain"] = z_terrain
            frame[f"z_{end}_station"] = z_station
        remotes = _place_remotes(frame, line, terrain_of)
        if geometry["status"] == "ambiguous":
            frame["station_geometry_ambiguous"] = ambiguous
        frame.insert(0, "line_id", line_id)
        frames.append(frame)
        heights = electrode_heights(
            frame,
            lambda x, mapper=mapper: mapper(x)[2],
            lambda x, mapper=mapper: terrain_of(*mapper(x)[:2]),
            station_datum=station_datum(stations),
            used_datum=vertical_datum,
        )
        line_facts.append(
            {
                "line_id": line_id,
                "source_file": raw_file.name,
                "source_path": str(raw_file.resolve()),
                "source_sha256": sha256_file(raw_file),
                "station_crs": stations.crs.to_wkt() if stations.crs else None,
                "stations": stations.drop(columns="geometry").to_dict("records"),
                "station_geometry": geometry,
                "array": classify_array(frame),
                "instrument": instrument,
                "chargeability": acquisition.chargeability_label,
                "readings": int(len(frame)),
                "electrode_spacing_m": float(line.get("electrode_spacing_m") or 0) or None,
                "station_vs_dem_elevation_median_m": heights["median_difference_m"],
                "station_vs_dem_elevation_max_abs_m": heights["max_abs_difference_m"],
                "electrode_heights": heights,
                **({"remote_electrodes": remotes} if remotes else {}),
            }
        )
    if not frames:
        return None, ()
    combined = pd.concat(frames, ignore_index=True)
    if "station_geometry_ambiguous" in combined:
        combined["station_geometry_ambiguous"] = (
            combined["station_geometry_ambiguous"].fillna(False).astype(bool)
        )
    # Only the lines that declare a remote electrode carry its flag; the others placed none. Only
    # the lines of a receiver whose range is known carry the full-scale mark; the others have none.
    for flag in ("remote_b_located", "remote_n_located", FULL_SCALE_FIELD):
        if flag in combined:
            combined[flag] = combined[flag].fillna(False).astype(bool)
    return combined, tuple(line_facts)


def _place_remotes(frame, line, terrain_of) -> dict[str, dict[str, Any]]:
    """Stand the remote electrodes ``line`` declares where they are declared, in the mapped
    coordinates of ``frame``'s readings, and return what the run records of the line's remote
    electrodes (``geometry.PlacedRemotes.record``).

    A placed electrode is then an electrode of the model like the line's others: on the DEM at
    its position, or at its declared elevation where the DEM does not reach it. It keeps its
    ``remote`` flag, which is what keeps it out of the footprint, the core and the spacings.
    """

    declared = remote_electrodes(line)
    placed = place_remote_electrodes(
        frame, declared, _locations(frame), line_id=str(line["line_id"]), terrain_of=terrain_of
    )
    for end, (easting, northing, height) in placed.positions.items():
        rows = remote_located(frame, end)
        frame.loc[rows, f"e_{end}"] = easting
        frame.loc[rows, f"n_{end}"] = northing
        frame.loc[rows, f"z_{end}_terrain"] = height
        frame.loc[rows, f"z_{end}_station"] = getattr(declared, end).elevation_m
    return placed.record


def _placed_remotes(frame) -> np.ndarray:
    """The distinct positions ``(e, n, z)`` of the remote electrodes the lines placed."""

    positions = [np.empty((0, 3))]
    for end in "bn":
        rows = remote_located(frame, end)
        positions.append(
            np.c_[
                frame.loc[rows, f"e_{end}"],
                frame.loc[rows, f"n_{end}"],
                frame.loc[rows, f"z_{end}_terrain"],
            ]
        )
    return np.unique(np.round(np.vstack(positions).astype(float), 3), axis=0)


def _electrodes(frame) -> np.ndarray:
    """Unique electrode positions ``(e, n, z)`` across every line, their remote electrodes left
    out, placed or not: these are the electrodes that say where the survey is."""

    positions = []
    for end in "abmn":
        mask = ~frame[f"remote_{end}"].to_numpy(bool) if end in "bn" else np.ones(len(frame), bool)
        positions.append(
            np.c_[
                frame.loc[mask, f"e_{end}"],
                frame.loc[mask, f"n_{end}"],
                frame.loc[mask, f"z_{end}_terrain"],
            ]
        )
    return np.unique(np.round(np.vstack(positions), 3), axis=0)


def _survey_footprint(
    electrodes: np.ndarray,
    separations: list[dict[str, Any]],
    spacing: float,
    *,
    named: str = "the inverted electrodes",
):
    """The ground the lines constrain, and how it was drawn: the electrodes' convex hull widened
    by ``chargeability_groups.footprint_width`` (half the spacing between neighbouring lines,
    within half to two electrode spacings; one electrode spacing where no line has a separated
    neighbour, so they still enclose cells). ``named`` says in the basis which electrodes these
    are."""

    from shapely.geometry import MultiPoint

    hull = MultiPoint([tuple(p) for p in electrodes[:, :2]]).convex_hull
    width, between = footprint_width(separations, spacing)
    if np.isfinite(between):
        return hull.buffer(width), (
            f"convex hull of {named}, buffered {width:.0f} m: half the "
            f"{between:.0f} m spacing between lines, kept within half to two electrode spacings"
        )
    return hull.buffer(spacing), (
        f"convex hull of {named}, buffered one electrode spacing (no line has a "
        "separated neighbour)"
    )


def _electrode_spacing(line_facts) -> float:
    spacings = [f["electrode_spacing_m"] for f in line_facts if f["electrode_spacing_m"]]
    return float(np.median(spacings)) if spacings else 50.0


def _cell_spacing(line_facts) -> float:
    """The electrode spacing the core cell is a fraction of: the shortest of the model's lines.

    A core cell no wider than half the shortest dipole lets that dipole's readings at their
    shortest separations be fitted. A cell set from the median let a model of 100 m lines and one
    50 m line take 50 m cells, on which the 50 m line could not be fitted (Tsagaan Del with
    TD-IP-01: DC nRMS 3.25 on 50 m cells, 1.23 on 25 m), while lines that all share one spacing
    take the same cell either way."""

    spacings = [f["electrode_spacing_m"] for f in line_facts if f["electrode_spacing_m"]]
    return float(min(spacings)) if spacings else 50.0


def _cell_setting_lines(line_facts) -> list[str]:
    """The lines whose electrode spacing is the shortest, which size every core cell."""

    shortest = _cell_spacing(line_facts)
    return sorted(f["line_id"] for f in line_facts if f["electrode_spacing_m"] == shortest)


def _core_cell(line_facts, settings: Settings3D) -> float:
    """The core cell: the declared ``core_cell_m``, refused where it is wider than half the
    shortest electrode spacing, else ``cell_fraction`` of that spacing."""

    shortest = _cell_spacing(line_facts)
    if settings.core_cell_m is None:
        return max(shortest * settings.cell_fraction, 1.0)
    if settings.core_cell_m > shortest / 2.0 + 1e-9:
        raise ValueError(
            f"a {settings.core_cell_m:g} m core cell is wider than half the shortest electrode "
            f"spacing, {shortest:g} m on {', '.join(_cell_setting_lines(line_facts))}, so those "
            "lines' shortest separations could not be fitted"
        )
    return float(settings.core_cell_m)


def _core_cell_basis(line_facts, settings: Settings3D) -> dict[str, Any]:
    """What the core cell was sized from, as the run records it."""

    return {
        "rule": "the declared core cell, at most half the shortest electrode spacing of the "
        "model's lines"
        if settings.core_cell_m is not None
        else "cell_fraction x the shortest electrode spacing of the model's lines",
        "core_cell_m": _core_cell(line_facts, settings),
        "shortest_electrode_spacing_m": _cell_spacing(line_facts),
        "set_by_lines": _cell_setting_lines(line_facts),
        "median_electrode_spacing_m": _electrode_spacing(line_facts),
        "cell_fraction": settings.cell_fraction,
    }


def _footprints(frame, line_facts, separations, resistivity_only, groups):
    """The ground each quantity's lines constrain, as ``(outline, basis)``: the resistivity's,
    from every line's electrodes, and each chargeability fit's (``groups``), from its own lines'
    electrodes, kept within the resistivity's. A model of one fit without resistivity-only lines
    has one ground. Where two fits' grounds overlap, each keeps the part nearer its own
    electrodes (``chargeability_groups.partition``).

    A fit's outline is widened by its own lines' spacing, which is wider than the whole set's
    when another line lies between them, so on its own it could reach past the resistivity's.
    Every reader of the model core (``in_core``: the cells layer, the target table) keeps to the
    resistivity's outline, so ground outside it would be in the chargeability's bodies and
    threshold but in no core reader; the chargeability is therefore kept within it."""

    resistivity = _survey_footprint(_electrodes(frame), separations, _electrode_spacing(line_facts))
    if len(groups) == 1 and not resistivity_only:
        return resistivity, [resistivity]
    outlines, bases, electrodes = [], [], []
    for group in groups:
        ids = set(group.lines)
        points = _electrodes(frame[frame["line_id"].isin(ids)])
        outline, basis = _survey_footprint(
            points,
            [pair for pair in separations if set(pair["lines"]) <= ids],
            _electrode_spacing([facts for facts in line_facts if facts["line_id"] in ids]),
            named=(
                "the electrodes of the lines whose chargeability is inverted "
                if len(groups) == 1
                else f"the electrodes of the lines of chargeability fit {group.number} "
            )
            + f"({', '.join(sorted(ids))})",
        )
        outlines.append(outline.intersection(resistivity[0]))
        bases.append(f"{basis}; kept within the resistivity's footprint")
        electrodes.append(points)
    if len(groups) > 1:
        outlines = partition(outlines, electrodes)
        bases = [f"{basis}; where it meets another fit's, the ground nearer its own electrodes"
                 for basis in bases]  # fmt: skip
    return resistivity, list(zip(outlines, bases, strict=True))


def _resistivity_only(line_facts, settings: Settings3D) -> frozenset[str]:
    """The lines inverted for resistivity only, once the run is known to honour them. Each
    line's record says whether its chargeability was inverted; the lines whose chargeability is
    inverted are fitted once per decay window they cover (``chargeability_groups``)."""

    lines = frozenset(settings.resistivity_only_lines)
    if lines:
        inverted = {str(facts["line_id"]) for facts in line_facts}
        absent = sorted(lines - inverted)
        if absent:
            raise ValueError(f"resistivity-only lines that this run does not invert: {absent}")
        if inverted <= lines:
            raise ValueError(
                "every line is resistivity only, so no chargeability would be inverted"
            )
    for facts in line_facts:
        facts["chargeability_inverted"] = facts.get("line_id") not in lines
    return lines


def _withhold_ambiguous_stations(qc, line_facts) -> list[str]:
    """Take the readings whose station positions are ambiguous out of both fits; they stay in
    QC, and each line's station geometry lists them. Returns the run's notes on it."""

    if "station_geometry_ambiguous" not in qc:
        return []
    ambiguous = qc["station_geometry_ambiguous"].to_numpy(bool)
    qc.loc[ambiguous, ["use_dc", "use_ip"]] = False
    old_reason = qc.loc[ambiguous, "qc_reason"]
    qc.loc[ambiguous, "qc_reason"] = np.where(
        old_reason == "",
        "ambiguous_station_position",
        old_reason + "; ambiguous_station_position",
    )
    notes = []
    for facts in line_facts:
        geometry = facts.get("station_geometry")
        if geometry is None:
            continue
        subset = qc[qc["line_id"] == facts["line_id"]]
        affected = subset["station_geometry_ambiguous"].to_numpy(bool)
        geometry["mapped_ambiguous_readings_excluded"] = subset.loc[affected, "reading"].tolist()
        geometry["mapped_ambiguous_readings_used"] = int((affected & subset["use_dc"]).sum())
        if affected.any():
            notes.append(
                f"{facts['line_id']}: {int(affected.sum())} readings with ambiguous station positions "
                "withheld from the mapped 3-D objective and retained in QC; local observations were not changed."
            )
    return notes


def _withhold_chargeability(qc, line_facts, lines) -> list[str]:
    """Take the readings of the resistivity-only ``lines`` out of the chargeability fit; they
    stay in the resistivity fit. Returns the run's notes on it."""

    if not lines:
        return []
    kept = "; ".join(
        sorted(
            {
                facts.get("chargeability") or ""
                for facts in line_facts
                if facts["line_id"] not in lines
            }
            - {""}
        )
    )
    notes = []
    for facts in line_facts:
        if facts["line_id"] not in lines:
            continue
        held = (qc["line_id"] == facts["line_id"]).to_numpy(bool) & qc["use_ip"].to_numpy(bool)
        qc.loc[held, "use_ip"] = False
        qc.loc[held, "qc_reason"] = RESISTIVITY_ONLY
        notes.append(
            f"{facts['line_id']}: inverted for resistivity only; its {int(held.sum())} readings "
            f"with a chargeability ({facts.get('chargeability') or 'definition not recorded'}) "
            f"join the DC fit and not the IP fit" + (f", which keeps to {kept}." if kept else ".")
        )
    return notes


def _from_chargeability(name: str) -> bool:
    """Whether a model field comes from the chargeability fit (``sensitivity`` and
    ``doi_index`` are the chargeability's, kept under their first names)."""

    return name.startswith(("chargeability", "sensitivity_doi_ip_index")) or name in (
        "sensitivity",
        "doi_index",
        "doi_ip_index",
        POSTERIOR_SD_CHARGEABILITY,
        POSTERIOR_RATIO_CHARGEABILITY,
    )


def _blank_chargeability(models: dict[str, np.ndarray], cells: np.ndarray):
    """``models`` with every field of the chargeability fit blank in ``cells``."""

    return {
        name: np.where(cells, np.nan, values) if _from_chargeability(name) else values
        for name, values in models.items()
    }


#: The octree level, counted from the core cell's (1), of the cells that follow the surface over
#: the ground a mesh holds only to reach a placed remote electrode: 5 is sixteen core cells,
#: 400 m for a 25 m core cell, against the four core cells of the lines' own padding.
REMOTE_SURFACE_LEVEL = 5

#: How many cells of each level finer than the core cell surround every electrode on a forward
#: mesh: with one finer level, two of them split every core cell within one core cell of it.
ELECTRODE_PADDING_CELLS = 2


class JointMesh(NamedTuple):
    """A joint model's mesh, its active cells, the topography it follows, its core cell and
    modelled depth, and the finer mesh its potential is solved on (``forward``; none where the
    settings ask for no finer level)."""

    mesh: Any
    active: np.ndarray
    topo: np.ndarray
    cell: float
    depth: float
    forward: ForwardMesh | None


class _MeshPlan(NamedTuple):
    """Where a joint model's octree stands, counted in core cells, and the surfaces it follows:
    the topography over the whole padded footprint, the part of it the lines' own mesh holds
    (``surveyed``) and the part within two electrode spacings of the electrodes."""

    origin: list[float]
    counts: tuple[int, int, int]
    cell: float
    depth: float
    topo: np.ndarray
    surveyed: np.ndarray
    core_topo: np.ndarray


def _padded_axis(low: float, high: float, pad: float, cell: float) -> tuple[float, int]:
    """Where a mesh axis starts and how many core cells it holds: the span from ``low`` to
    ``high`` with ``pad`` on either side, widened about its middle to a power-of-two count."""

    count = next_power_of_two((high - low + 2 * pad) / cell, minimum=1.0)
    return low - pad - ((count * cell) - (high - low + 2 * pad)) / 2.0, count


def _build_mesh(
    frame, electrodes, terrain_of, settings: Settings3D, line_facts, remotes=None
) -> JointMesh:
    """A topography-following octree: fine around electrodes, one level coarser between lines.
    Its core cell is the declared one or a fraction of the lines' shortest electrode spacing
    (``_core_cell``). The potential is solved on the same octree with its cells at the
    electrodes split ``settings.electrode_refinement_levels`` times more (``forward_mesh``).

    ``remotes`` are the positions of the remote electrodes the lines placed
    (``_placed_remotes``). The mesh reaches the padding beyond each as it does beyond the
    lines' electrodes, and each stands in core cells; the modelled depth and every refinement
    of the surveyed ground still follow the lines' own electrodes."""

    from discretize.utils import active_from_xyz

    remotes = np.empty((0, 3)) if remotes is None else np.asarray(remotes, dtype=float)
    plan = _mesh_plan(frame, electrodes, terrain_of, settings, line_facts, remotes)
    mesh = _octree(plan, electrodes, remotes, 0)
    active = active_from_xyz(mesh, plan.topo)
    levels = settings.electrode_refinement_levels
    forward = None
    if levels:
        forward = ForwardMesh.nested(mesh, active, _octree(plan, electrodes, remotes, levels))
        log.info(
            "3-D forward mesh: %s cells, %s active, %g m cells at the electrodes",
            f"{forward.mesh.nC:,}",
            f"{int(forward.active.sum()):,}",
            plan.cell / 2**levels,
        )
    return JointMesh(mesh, active, plan.topo, plan.cell, plan.depth, forward)


#: Why the potential is solved on cells finer than the core cell at the electrodes, as a run
#: records it.
ELECTRODE_REFINEMENT_BASIS = (
    "Judgement, measured on uniform flat ground with 50 m electrode spacing and 25 m core cells "
    "(16 November 2026): solved on the core cells alone, a pole-dipole reading at n = 1 was "
    "modelled 1.13 times the half-space's and a dipole-dipole reading 1.18 times; with every "
    "core cell within one core cell of an electrode split once, 1.006 and 1.003, and every "
    "separation to n = 6 within 2 %. Two finer levels, or the finer cells two core cells wide, "
    "brought them no closer for 40 to 50 % more cells. The model's own cells stay its core "
    "cells."
)


def _mesh_record(joint: JointMesh, settings: Settings3D, remotes) -> dict[str, Any]:
    """What a run records of its mesh and of the finer mesh its potential was solved on."""

    levels = settings.electrode_refinement_levels
    record: dict[str, Any] = {
        "type": "TreeMesh 3D",
        "cells": int(joint.mesh.nC),
        "active_cells": int(joint.active.sum()),
        "core_cell_m": joint.cell,
        "depth_core_m": joint.depth,
        "padding_m": settings.padding_m,
        "electrode_refinement_levels": levels,
        "electrode_cell_m": joint.cell / 2**levels,
        "electrode_refinement_basis": ELECTRODE_REFINEMENT_BASIS
        if levels
        else "The potential is solved on the model's core cells (no finer level declared).",
    }
    if joint.forward is not None:
        record["forward_mesh"] = {
            "cells": int(joint.forward.mesh.nC),
            "active_cells": int(joint.forward.active.sum()),
            "finer_cells": f"down to {joint.cell / 2**levels:g} m within "
            f"{ELECTRODE_PADDING_CELLS} cells of each finer level of every electrode; each "
            "takes the value of the model cell it lies in",
        }
    if len(remotes):
        # The placed remote electrodes the mesh was extended to hold, as it models them.
        record["remote_electrodes"] = [
            {"easting": e, "northing": n, "elevation_m": z} for e, n, z in remotes.tolist()
        ]
    return record


def _mesh_plan(frame, electrodes, terrain_of, settings: Settings3D, line_facts, remotes):
    """Where the octree of ``_build_mesh`` stands and the topography it follows."""

    shortest = _cell_spacing(line_facts)
    cell = _core_cell(line_facts, settings)
    spacing = _electrode_spacing(line_facts)
    if shortest < spacing:
        # One short-spaced line sizes every cell of the joint model, and halving the cell
        # multiplies the cells about eightfold, so a mis-recorded spacing must be visible here.
        log.warning(
            "3-D core cell %g m follows the shortest electrode spacing, %g m on %s; the median "
            "spacing is %g m",
            cell,
            shortest,
            ", ".join(_cell_setting_lines(line_facts)),
            spacing,
        )
    positions = {end: frame[[f"e_{end}", f"n_{end}"]].to_numpy(float) for end in "abmn"}
    b = np.where(frame["remote_b"].to_numpy(bool)[:, None], positions["a"], positions["b"])
    n = np.where(frame["remote_n"].to_numpy(bool)[:, None], positions["m"], positions["n"])
    separation = np.linalg.norm((positions["a"] + b - positions["m"] - n) / 2, axis=1)
    depth = max(settings.min_depth_m, settings.depth_fraction * float(separation.max()))
    x_min, y_min = electrodes[:, 0].min(), electrodes[:, 1].min()
    x_max, y_max = electrodes[:, 0].max(), electrodes[:, 1].max()
    pad = settings.padding_m
    step = 2 * cell
    origin_x, nx = _padded_axis(x_min, x_max, pad, cell)
    origin_y, ny = _padded_axis(y_min, y_max, pad, cell)
    # The ground the lines' own mesh holds, which a mesh reaching a remote electrode keeps as
    # it is: the same cells at the same places, with coarse ground added around them.
    own = (origin_x, origin_x + nx * cell, origin_y, origin_y + ny * cell)
    if len(remotes):
        held = np.vstack([electrodes, remotes])
        (low_x, low_y), (high_x, high_y) = held[:, :2].min(axis=0), held[:, :2].max(axis=0)
        reach_x, nx = _padded_axis(low_x, high_x, pad, cell)
        reach_y, ny = _padded_axis(low_y, high_y, pad, cell)
        # Moved by whole topography steps from the lines' own origin, so every fine cell and
        # every topography sample of the lines' own mesh falls where it did. An electrode's
        # modelled response depends on where it stands in its cell, and it must not change
        # because a remote electrode was placed. The padding gives up at most one core cell.
        origin_x = own[0] - round((own[0] - reach_x) / step) * step
        origin_y = own[2] - round((own[2] - reach_y) / step) * step
    # The topography over the whole padded footprint, sampled at two cells.
    gx = np.arange(origin_x, origin_x + nx * cell + step, step)
    gy = np.arange(origin_y, origin_y + ny * cell + step, step)
    xx, yy = np.meshgrid(gx, gy)
    zz = np.asarray(terrain_of(xx.ravel(), yy.ravel()), dtype=float)
    finite = np.isfinite(zz)
    if not finite.all():
        zz[~finite] = float(np.nanmedian(zz)) if finite.any() else float(electrodes[:, 2].mean())
    topo = np.c_[xx.ravel(), yy.ravel(), zz]
    surveyed = topo
    if len(remotes):
        edge = cell / 2.0
        surveyed = topo[
            (topo[:, 0] >= own[0] - edge)
            & (topo[:, 0] <= own[1] + edge)
            & (topo[:, 1] >= own[2] - edge)
            & (topo[:, 1] <= own[3] + edge)
        ]
    z_top = float(max(surveyed[:, 2].max(), electrodes[:, 2].max())) + 2 * cell
    if len(remotes):
        # Ground beyond the lines' own mesh may stand higher: whole cells are added on top, so
        # the layers of the lines' own mesh stay where they were.
        z_top += math.ceil(max(float(zz.max()) + 2 * cell - z_top, 0.0) / cell) * cell
    z_bottom = float(electrodes[:, 2].min()) - depth - pad
    nz = next_power_of_two((z_top - z_bottom) / cell, minimum=1.0)
    core_topo = topo[
        (topo[:, 0] >= x_min - 2 * spacing)
        & (topo[:, 0] <= x_max + 2 * spacing)
        & (topo[:, 1] >= y_min - 2 * spacing)
        & (topo[:, 1] <= y_max + 2 * spacing)
    ]
    origin = [origin_x, origin_y, z_top - nz * cell]
    return _MeshPlan(origin, (nx, ny, nz), cell, depth, topo, surveyed, core_topo)


def _octree(plan: _MeshPlan, electrodes, remotes, levels: int):
    """The octree of ``plan`` whose base cells are ``2**levels`` times finer than its core cell.

    Only the ground at the electrodes takes cells finer than the core cell: every other
    refinement is counted from the core cell's level, so the octree of more levels splits the
    cells of the octree of none at the electrodes and keeps every other cell as it is."""

    from discretize import TreeMesh

    cell, depth, finer, core = plan.cell, plan.depth, 2**levels, -1 - levels
    mesh = TreeMesh(
        [[(cell / finer, count * finer)] for count in plan.counts],
        origin=plan.origin,
        diagonal_balance=True,
    )
    if len(remotes):
        # The ground the mesh holds only to reach a remote electrode carries no reading. Its
        # surface is followed in coarse cells, and the refinement below keeps to the ground of
        # the lines' own mesh, so reaching the remote does not cost that mesh's surface cells
        # over again in the padding.
        level = -min(REMOTE_SURFACE_LEVEL + levels, mesh.max_level + 1)
        mesh.refine_surface(plan.topo, level=level, finalize=False)
    # Surface: two core cells then two at twice the size, everywhere the lines' own mesh has
    # ground.
    mesh.refine_surface(
        plan.surveyed, level=core - 2, padding_cells_by_level=[2, 2], finalize=False
    )
    if len(plan.core_topo) >= 4:
        mesh.refine_surface(
            plan.core_topo, level=core, padding_cells_by_level=[2, 2], finalize=False
        )
    # Electrodes: core cells around each and, on a forward mesh, the finer levels at each, so
    # the potential singularity is resolved where the nearest separations read it.
    mesh.refine_points(electrodes, level=core, padding_cells_by_level=[4, 4, 2], finalize=False)
    if levels:
        padding = [ELECTRODE_PADDING_CELLS] * levels
        mesh.refine_points(electrodes, level=-1, padding_cells_by_level=padding, finalize=False)
    if len(remotes):
        # No reading is taken near a remote electrode, so its singularity need not be resolved
        # as the lines' is; core cells at it put its current into the ground at its own place
        # and height instead of spreading it over the corners of a padding cell.
        mesh.refine_points(remotes, level=core, padding_cells_by_level=[2, 2, 2], finalize=False)
    # The ground under each line, down to the modelled depth, one level coarser: the ground the
    # data can speak about must not be padding cells. A curtain under every line rather than the
    # box around them all, so the unmeasured ground between lines a few hundred metres apart
    # coarsens with distance from them instead of costing the core cells but one.
    steps = np.arange(0.0, depth + 2 * cell, 2 * cell)
    curtain = np.vstack([electrodes - np.r_[0.0, 0.0, step] for step in steps])
    mesh.refine_points(curtain, level=core - 1, padding_cells_by_level=[2, 2], finalize=False)
    mesh.finalize()
    return mesh


def _locations(frame):
    return {
        end: np.c_[frame[f"e_{end}"], frame[f"n_{end}"], frame[f"z_{end}_terrain"]].astype(float)
        for end in "abmn"
    }


def _physical_factors(frame, *, remotes_at_infinity: bool = False):
    """Geometric factors from the mapped 3-D electrode positions, not the line chainages."""

    physical_geometry = frame.copy()
    for end in "abmn":
        physical_geometry[f"x_{end}"] = frame[f"e_{end}"]
        physical_geometry[f"y_{end}"] = frame[f"n_{end}"]
        physical_geometry[f"z_{end}"] = frame[f"z_{end}_terrain"]
    return geometric_factor(physical_geometry, remotes_at_infinity=remotes_at_infinity)


def _record_remotes(frame, line_facts, factors: np.ndarray) -> list[str]:
    """Complete each line's record of its remote electrodes with how the model treats them and,
    for one standing at a declared position, the size of its effect on the line's readings
    (``results.remote_electrodes_record``); those readings gain the ratio itself
    (``REMOTE_RATIO_COLUMN``). Returns the run's notes on it."""

    placed = remote_located(frame, "b") | remote_located(frame, "n")
    ratio = np.ones(len(frame))
    if placed.any():
        at_infinity = _physical_factors(frame, remotes_at_infinity=True)
        ratio = np.where(placed, np.asarray(factors, dtype=float) / at_infinity, 1.0)
        frame[REMOTE_RATIO_COLUMN] = ratio
    stated: dict[str, list[str]] = {}
    for facts in line_facts:
        if "remote_electrodes" not in facts:
            continue
        own = (frame["line_id"] == facts["line_id"]).to_numpy(bool)
        record = remote_electrodes_record(
            facts["remote_electrodes"], frame[own], ratio[own], treatment=REMOTE_MODELLED
        )
        facts["remote_electrodes"] = record
        for end, item in record.items():
            where = (
                f"modelled at {item['easting']:.0f} E, {item['northing']:.0f} N"
                if item["placed"]
                else REMOTE_AT_INFINITY
            )
            stated.setdefault(f"remote electrode {end.upper()} {where}", []).append(
                str(facts["line_id"])
            )
    return [f"{', '.join(lines)}: {statement}." for statement, lines in stated.items()]


def invert_lines_3d(
    ip_support,
    deliverables: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    terrain_of,
    settings: Settings3D = Settings3D(),
    line_ids: tuple[str, ...] | None = None,
    terrain_source: str | None = None,
    vertical_datum: str | None = None,
) -> Ip3DResult | None:
    """Publish a complete 3-D collection, including only this run's slices and comparisons."""
    deliverables = Path(deliverables)
    deliverables.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".ip-stage-", dir=deliverables) as temporary:
        stage = Path(temporary)
        result = _invert_lines_3d(
            ip_support,
            stage,
            data_prefix=data_prefix,
            target_epsg=target_epsg,
            terrain_of=terrain_of,
            settings=settings,
            line_ids=line_ids,
            checkpoint_root=deliverables / ".ip_cache",
            terrain_source=terrain_source,
            vertical_datum=vertical_datum,
        )
        if result is None:
            return None
        scope = result.scope_dir
        for path in (result.geopackage, result.data, result.qc):
            if path is not None:
                path.rename(scope / path.name)
        destination = publish_collection(scope, deliverables, data_prefix, "3D", result.lines)

        def moved(path):
            return (
                destination / path.name
                if path.parent == stage
                else destination / path.relative_to(scope)
            )

        return replace(
            result,
            scope_dir=destination,
            model=moved(result.model),
            metadata=moved(result.metadata),
            geopackage=moved(result.geopackage),
            data=moved(result.data),
            bodies=tuple(moved(path) for path in result.bodies),
            slices=tuple(moved(path) for path in result.slices),
            qc=moved(result.qc) if result.qc is not None else None,
            manifest=destination / MANIFEST,
        )


def _invert_lines_3d(
    ip_support,
    deliverables: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    terrain_of,
    settings: Settings3D,
    line_ids: tuple[str, ...] | None,
    checkpoint_root: Path,
    terrain_source: str | None,
    vertical_datum: str | None = None,
) -> Ip3DResult | None:
    """Invert acquired pole, dipole or mixed arrays jointly in 3-D.

    ``ip_support`` is the :class:`ip_survey.IpLineSupport` for the campaign folder;
    ``terrain_of(eastings, northings)`` is the DEM the magnetic inversion was built against, so
    both models share one ground. Returns ``None`` when no line can be read.
    """

    if ip_support is None or not len(ip_support.lines):
        return None
    frame, line_facts = _line_readings(ip_support, terrain_of, vertical_datum)
    if frame is None:
        return None
    if line_ids:
        frame = frame[frame["line_id"].isin(line_ids)].reset_index(drop=True)
        line_facts = tuple(f for f in line_facts if f["line_id"] in line_ids)
    if frame.empty:
        return None
    resistivity_only = _resistivity_only(line_facts, settings)
    groups = chargeability_groups(line_facts, resistivity_only)
    if settings.sensitivity_ensemble and len(groups) > 1:
        raise ValueError(
            "an ensemble perturbs one chargeability fit; these lines measured chargeability over "
            f"{len(groups)} decay windows, each fitted on its own"
        )
    notes: list[str] = []
    deliverables = Path(deliverables)
    scope_dir = deliverables / "inversion" / IP3D_SCOPE
    scope_dir.mkdir(parents=True, exist_ok=True)

    qc = assess_readings(frame, settings)
    notes += _withhold_ambiguous_stations(qc, line_facts)
    notes += _withhold_chargeability(qc, line_facts, resistivity_only)
    if len(groups) > 1:
        notes.append(
            "Chargeability fitted once per decay window, on the one conductivity: "
            + "; ".join(
                f"fit {group.number} ({group.scope}) {', '.join(group.lines)}: "
                f"{group.definition or 'definition not recorded'}"
                for group in groups
            )
            + "."
        )
    frame = qc[qc["use_dc"]].copy().reset_index(drop=True)
    if frame.empty:
        raise ValueError("No valid DC readings after QC")
    qc_path = deliverables / f"{data_prefix}{IP3D_SUFFIX}_QC_v01.parquet"
    qc.to_parquet(qc_path, index=False)
    electrodes = _electrodes(frame)
    remotes = _placed_remotes(frame)
    spacing = _electrode_spacing(line_facts)
    joint = _build_mesh(frame, electrodes, terrain_of, settings, line_facts, remotes)
    mesh, active, _topo, cell, depth, forward = joint
    n_active = int(active.sum())
    log.info(
        "3-D mesh: %s cells, %s active, %g m core cell, %g m depth core, %d lines, %d readings",
        f"{mesh.nC:,}",
        f"{n_active:,}",
        cell,
        depth,
        frame["line_id"].nunique(),
        len(frame),
    )

    draped = drape_readings(
        frame,
        _locations,
        *solved_on(mesh, active, forward),
        factors_of=_physical_factors,
        place_remotes=True,
    )
    frame, background_rho = draped.readings, draped.background_rho
    notes.extend(draped.notes)
    notes += _record_remotes(frame, line_facts, draped.geometric_factors)

    centres = mesh.cell_centers
    ground = np.asarray(terrain_of(centres[:, 0], centres[:, 1]), dtype=float)
    depth_below = ground - centres[:, 2]
    pairwise = _line_separations(ip_support.stations, tuple(f["line_id"] for f in line_facts))
    (hull, footprint_basis), grounds = _footprints(
        frame, line_facts, pairwise, resistivity_only, groups
    )
    from shapely import contains_xy

    # The resistivity speaks for the ground under every line, each chargeability fit only for
    # the ground under its own lines; a model of one fit without resistivity-only lines has
    # one core.
    in_depth = (depth_below[active] >= 0) & (depth_below[active] <= depth)
    under_electrodes = contains_xy(hull, centres[active, 0], centres[active, 1])
    in_core_active = in_depth & under_electrodes
    split = len(groups) > 1 or bool(resistivity_only)
    under = [
        contains_xy(outline, centres[active, 0], centres[active, 1]) if split else under_electrodes
        for outline, _ in grounds
    ]
    geometries = [
        DoiGeometry(
            core=in_core_active,
            depths=depth_below[active],
            survey_columns=under_electrodes,
            ip_core=in_depth & columns if split else None,
            ip_survey_columns=columns if split else None,
        )
        for columns in under
    ]
    surveys, fits = _fit(
        mesh, active, forward, draped, groups, geometries, settings, checkpoint_root / "IP_3D"
    )
    fitted = fits[0]
    sigma = np.exp(fitted.dc.model)
    attach_fit(frame, fitted, surveys[0].indices, draped.geometric_factors)
    for fit, survey in zip(fits[1:], surveys[1:], strict=True):
        attach_chargeability(frame, fit, survey.indices)
    dc_rms = fitted.dc.metadata["normalised_rms"]
    ip_rms = fitted.ip.metadata["normalised_rms"]
    data_path = deliverables / f"{data_prefix}{IP3D_SUFFIX}_Data_v01.parquet"
    frame.to_parquet(data_path, index=False)

    # ------------------------------------------------------------------ model on the mesh
    rho_held = held_at_bounds(fitted, sigma, fitted.ip.model)[0]
    volumes = mesh.cell_volumes[active]
    charged = []
    for group, fit, outline, columns in zip(groups, fits, grounds, under, strict=True):
        held = held_at_bounds(fit, sigma, fit.ip.model)[1]
        doi, basis = fit.judged_doi("ip")
        core = in_depth & columns
        free = core & ~held.cells
        threshold = _chargeable_threshold(
            fit.ip.model * 1000.0, doi, free, volumes, settings, group.definition
        )
        charged.append(Charged(group, fit, outline, core, held, doi, basis, threshold))
    owner = owners(
        centres[active, 0],
        centres[active, 1],
        [c.ground[0] for c in charged],
        [_electrodes(frame[frame["line_id"].isin(group.lines)]) for group in groups],
    )
    models = _model_fields(
        mesh, active, charged, owner, rho_held, depth_below, in_core_active, settings, sigma
    )
    # ------------------------------------------------------------------ bodies (scene + QGIS)
    widths = mesh.h_gridded[active]
    records = [
        inversion_metadata(fit, settings, background_rho, in_core_active, volumes, ip_core=c.core)
        for fit, c in zip(fits, charged, strict=True)
    ]
    support_metadata = records[0]
    supports = [
        electrical_model_support(
            {**record, "scope": IP3D_SCOPE, "lines": _lines_of(line_facts, c.group, len(groups))}
        )
        for record, c in zip(records, charged, strict=True)
    ]
    contour = Shells(
        centres=centres[active],
        widths=widths,
        output_dir=scope_dir,
        cell=cell,
        depth=depth,
        epsg=target_epsg,
        terrain_of=terrain_of,
        settings=settings,
    )
    # The class fields join the model before it is written, so a view contours them again.
    classes = write_class_bodies(
        contour, models, active, charged, owner, rho_held, volumes, in_core_active,
        run_support(supports),
    )  # fmt: skip
    # A core cell beyond every chargeability fit's core lies under resistivity-only lines alone:
    # no chargeability reading was inverted there, so the model file and the cells layer leave
    # its chargeability blank, and every reader of the core reads the chargeability only where
    # its readings speak. Padding cells outside both cores keep their values, as they always
    # have.
    core_only = np.zeros(mesh.nC, dtype=bool)
    core_only[active] = in_core_active & ~np.logical_or.reduce([c.core for c in charged])
    stored = _blank_chargeability(models, core_only)
    model_path = scope_dir / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu"
    mesh.to_vtk(models=stored).cast_to_unstructured_grid().save(str(model_path))

    body_outputs = [
        path
        for c, support in zip(charged, supports, strict=True)
        for path in write_chargeability_bodies(contour, c, support)
    ]
    body_outputs += classes.outputs
    resistivity_outputs, resistivity_records = write_resistivity_bodies(
        scope_dir,
        settings,
        centres=centres[active],
        widths=widths,
        values={shells.field: models[shells.field][active] for shells in RESISTIVITY_SHELLS},
        held=rho_held,
        core=in_core_active,
        cell=cell,
        depth=depth,
        epsg=target_epsg,
        terrain_of=terrain_of,
        footprint=(hull, footprint_basis),
        sensitivity=fitted.dc.sensitivity,
        doi=fitted.judged_doi("dc"),
        support=resistivity_model_support(
            {**support_metadata, "scope": IP3D_SCOPE, "lines": line_facts}
        ),
    )
    body_outputs += resistivity_outputs

    # ------------------------------------------------------------------ depth slices
    # The slices are read off the model as inverted and kept to each quantity's footprint, a
    # chargeability fit's to its own ground.
    slices = write_depth_slices(
        mesh,
        models,
        hull,
        [(c.group.scope, c.ground[0]) for c in charged],
        ground_of=terrain_of,
        output_dir=scope_dir,
        cell=cell,
        depths=settings.slice_depths_m,
        epsg=target_epsg,
    )

    core = active.copy()
    core[active] = in_core_active
    package = deliverables / f"{data_prefix}{IP3D_SUFFIX}_v01.gpkg"
    write_geopackage(
        package,
        line_facts,
        frame,
        ip_support.stations,
        mesh,
        cells={**stored, "depth_m": depth_below},
        core=core,
        epsg=target_epsg,
    )

    # ------------------------------------------------------------------ metadata
    first = charged[0]
    metadata = {
        "terrain_source": terrain_source,
        # What the model's heights are measured from, as the terrain declares it.
        "vertical_datum": vertical_datum,
        "scope": IP3D_SCOPE,
        "method": (
            "joint 3-D DC/IP on one topography-following TreeMesh; log-conductivity from V/I with "
            "sensitivity weighting and beta cooling to the configured data-misfit target, then "
            "intrinsic chargeability with conductivity fixed (linearised IP, Li & Oldenburg 2000)"
            + (", once per decay window the lines measured" if len(groups) > 1 else "")
        ),
        "lines": list(line_facts),
        "line_separations_m": pairwise,
        "cross_line_statement": "The model interpolates between survey lines. DOI alone cannot establish resolution or measured continuity across gaps.",
        "array": classify_array(frame),
        "readings": int(len(frame)),
        "electrodes": int(len(electrodes)),
        "electrode_spacing_m": spacing,
        "core_cell_basis": _core_cell_basis(line_facts, settings),
        "mesh": {
            **_mesh_record(joint, settings, remotes),
            "solver": fitted.dc.metadata["linear_solver"],
        },
        "depth_core_m": depth,
        **support_metadata,
        "qc": qc_summary(qc),
        "repetition": {
            "dc": repetition(frame, settings)["dc"],
            "ip": {
                group.scope: repetition(frame[frame["line_id"].isin(group.lines)], settings)["ip"]
                for group in groups
            },
        },
        "body_doi_support": "reported_per_body" if np.isfinite(first.doi).any() else "unknown",
        "chargeable_threshold_mv_v": first.threshold,
        "chargeable_floor_mv_v": settings.chargeable_floor(first.group.definition),
        **weakly_chargeable(first.threshold, settings),
        "body_levels_percentile": list(settings.body_levels),
        "chargeability_held_at_bound": first.held.record(first.core),
        **resistivity_records,
        # The sensitivity cutoff and footprint the bodies were contoured within: the first
        # chargeability fit's, which the target table masks the model core with. Resistivity-
        # only lines and further fits widen the ground the resistivity speaks for, recorded
        # beside it.
        "display_cutoff": {"min_sensitivity_percentile": settings.body_min_sensitivity_percentile},
        "footprint_wkt": first.ground[0].wkt,
        "footprint_basis": first.ground[1],
        **({"resistivity_only_lines": sorted(resistivity_only)} if resistivity_only else {}),
        **(
            {"resistivity_footprint_wkt": hull.wkt, "resistivity_footprint_basis": footprint_basis}
            if split
            else {}
        ),
        **(
            {
                "chargeability_groups": [
                    _group_record(c, record, support, len(survey.readings), settings)
                    for c, record, support, survey in zip(
                        charged, records, supports, surveys, strict=True
                    )
                ]
            }
            if len(groups) > 1
            else {}
        ),
        **classes.record,
        "caveat": CAVEAT,
        "notes": notes,
    }
    metadata["model_support"] = (
        electrical_model_support(metadata) if len(groups) == 1 else run_support(supports)
    ).fields()
    metadata_path = scope_dir / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    metadata_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False, default=numpy_values_or_text) + "\n",
        encoding="utf-8",
    )

    return Ip3DResult(
        scope_dir=scope_dir,
        model=model_path,
        metadata=metadata_path,
        geopackage=package,
        data=data_path,
        bodies=tuple(body_outputs),
        slices=tuple(slices),
        lines=tuple(f["line_id"] for f in line_facts),
        readings=int(len(frame)),
        cells=int(mesh.nC),
        active_cells=n_active,
        dc_normalised_rms=dc_rms,
        ip_normalised_rms=ip_rms,
        chargeable_threshold_mv_v=first.threshold,
        notes=tuple(notes),
        qc=qc_path,
    )


def _fit(mesh, active, forward, draped, groups, geometries, settings, checkpoint_dir):
    """Every line's DC readings fitted with the first chargeability fit's readings
    (``solve_models``), then each further fit's readings on that conductivity
    (``solve_chargeability``), each fit's DOI read where its own ``geometries`` say; returns each
    fit's draped readings and its models. The readings stand on, and are modelled on, the
    ``forward`` mesh where there is one."""

    frame = draped.readings
    surveys = (
        [DrapedChargeability(draped.ip_readings, draped.ip_survey, draped.ip_indices)]
        if len(groups) == 1
        else [
            drape_chargeability(
                frame,
                frame["use_ip"].to_numpy(bool) & frame["line_id"].isin(group.lines).to_numpy(),
                _locations,
                *solved_on(mesh, active, forward),
                place_remotes=True,
            )
            for group in groups
        ]
    )
    fitted = solve_models(
        mesh,
        active,
        draped.survey,
        surveys[0].survey,
        frame,
        surveys[0].readings,
        settings,
        draped.background_rho,
        checkpoint_dir=checkpoint_dir,
        doi_geometry=geometries[0],
        forward=forward,
    )
    fits = [fitted] + [
        solve_chargeability(
            mesh,
            active,
            fitted,
            survey.survey,
            survey.readings,
            settings,
            checkpoint_dir=checkpoint_dir,
            doi_geometry=geometry,
            forward=forward,
        )
        for survey, geometry in zip(surveys[1:], geometries[1:], strict=True)
    ]
    return surveys, fits


def _lines_of(line_facts, group: ChargeabilityGroup, count: int) -> list[dict]:
    """The lines as the record of ``group``'s fit alone sees them: only its own lines'
    chargeability inverted. A model of one fit sees them as they are."""

    if count == 1:
        return list(line_facts)
    return [
        {**facts, "chargeability_inverted": facts["line_id"] in group.lines} for facts in line_facts
    ]


def _model_fields(
    mesh, active, charged, owner, rho_held, depth_below, in_core_active, settings, sigma
) -> dict[str, np.ndarray]:
    """Every field the model file holds on every mesh cell: each chargeability fit's values in
    the cells it owns (``owner``), the one resistivity, the DOI indices and the held cells."""

    def full(values: np.ndarray | None, fill=np.nan) -> np.ndarray:
        out = np.full(mesh.nC, fill, dtype=float)
        out[active] = values
        return out

    def by_fit(values) -> np.ndarray | None:
        return merged(owner, values)

    fitted = charged[0].fit
    charge_doi = by_fit([c.doi for c in charged])
    models = {
        "chargeability_mv_v": full(by_fit([c.fit.ip.model * 1000.0 for c in charged])),
        "resistivity_ohm_m": full(1.0 / sigma),
        "conductivity_s_m": full(sigma),
        # The conductor shells are contoured from this field, so their levels read in mS/m.
        "conductivity_ms_m": full(sigma * 1000.0),
        "sensitivity": full(by_fit([c.fit.ip.sensitivity for c in charged])),
        "sensitivity_dc": full(fitted.dc.sensitivity),
        "doi_index": full(charge_doi),
        "doi_ip_index": full(charge_doi),
        "doi_dc_index": full(fitted.judged_doi("dc")[0]),
        **{
            f"sensitivity_doi_{quantity}_index": full(values)
            for quantity, values in (
                ("ip", by_fit([c.fit.ip_sensitivity_doi for c in charged])),
                ("dc", fitted.dc_sensitivity_doi),
            )
            if values is not None
        },
        "depth_below_surface_m": np.where(active, depth_below, np.nan),
        "in_core": full(in_core_active.astype(float), 0.0),
        rho_held.field: full(rho_held.cells.astype(float)),
        CHARGEABILITY_AT_BOUND: full(by_fit([c.held.cells.astype(float) for c in charged])),
    }
    sparse = by_fit(
        [None if c.fit.sparse_ip is None else c.fit.sparse_ip.model * 1000.0 for c in charged]
    )
    if sparse is not None:
        models["chargeability_sparse_mv_v"] = full(sparse)
    # The resistivity's posterior fields come from the one DC fit, the chargeability's from each
    # chargeability fit in the cells it owns.
    resistivity_fields = posterior_fields(fitted)
    for name in (POSTERIOR_SD_CONDUCTIVITY, POSTERIOR_RATIO_CONDUCTIVITY):
        if name in resistivity_fields:
            models[name] = full(resistivity_fields[name])
    for name in (POSTERIOR_SD_CHARGEABILITY, POSTERIOR_RATIO_CHARGEABILITY):
        values = by_fit([posterior_fields(c.fit).get(name) for c in charged])
        if values is not None:
            models[name] = full(values)
    for quantity, values in (fitted.ensemble_fields or {}).items():
        models[quantity] = full(values)
    if len(charged) > 1:
        models[CHARGEABILITY_GROUP_FIELD] = full(owner.astype(float))
    return models


def _group_record(
    c: Charged, record: dict, support, readings: int, settings: Settings3D
) -> dict[str, Any]:
    """What the run records of one chargeability fit of a model with several
    (``contracts.chargeability_views`` reads it back)."""

    return {
        "group": c.group.number,
        "scope": c.group.scope,
        "lines": list(c.group.lines),
        "chargeability": c.group.definition,
        "readings": int(readings),
        "ip": record["ip"],
        "ip_sparse": record["ip_sparse"],
        "depth_of_investigation": record["depth_of_investigation"],
        **(
            {"linearised_posterior": {"ip": record["linearised_posterior"]["ip"]}}
            if "ip" in (record.get("linearised_posterior") or {})
            else {}
        ),
        "chargeable_threshold_mv_v": c.threshold,
        "chargeable_floor_mv_v": settings.chargeable_floor(c.group.definition),
        **weakly_chargeable(c.threshold, settings),
        "chargeability_held_at_bound": c.held.record(c.core),
        "footprint_wkt": c.ground[0].wkt,
        "footprint_basis": c.ground[1],
        "model_support": support.fields(),
    }


def _chargeable_threshold(
    chargeability_mv_v, doi, core, volumes, settings: Settings3D, definition: str
) -> float:
    """A fit's chargeable threshold: the chargeability nine tenths of the volume of ``core``
    inside the IP depth of investigation lies at or below (of all of ``core`` where the model
    has no DOI index), never below the floor of the fit's chargeability ``definition``
    (``settings.chargeable_floor``), as the sections' rule takes it by area
    (``section_products.chargeable_level``). ``core`` leaves out the cells the fit held at its
    ceiling, whose value is the limit's."""

    constrained = (
        np.isfinite(doi) & (doi <= settings.doi_threshold)
        if np.isfinite(doi).any()
        else np.ones(len(chargeability_mv_v), bool)
    )
    good = constrained & core
    return chargeable_level(
        chargeability_mv_v[good], volumes[good], settings.chargeable_floor(definition)
    )


def _line_separations(stations, line_ids: tuple[str, ...]) -> list[dict[str, Any]]:
    """Nearest distance between each pair of lines, so a reader knows which pairs share ground."""

    from shapely.geometry import LineString

    geoms = {}
    for line_id in line_ids:
        part = stations[stations["line_id"] == line_id].sort_values("station_m")
        if len(part) >= 2:
            geoms[line_id] = LineString(list(zip(part["easting"], part["northing"], strict=True)))
    out = []
    ids = list(geoms)
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            out.append({"lines": [a, b], "nearest_m": round(float(geoms[a].distance(geoms[b])), 1)})
    return out
