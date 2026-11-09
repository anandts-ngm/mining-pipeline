"""Joint 3-D DC/IP inversion on a topography-following octree."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple

import numpy as np

from mining_pipeline.core.datasets.run_artifacts import sha256_file

from .contracts import (
    IP3D_CONDUCTOR_SCOPE,
    IP3D_RESISTOR_SCOPE,
    IP3D_SCOPE,
    Ip3DResult,
    Settings3D,
)
from .depth_of_investigation import DoiGeometry
from .geometry import (
    chainage_mapper,
    classify_array,
    drape_readings,
    geometric_factor,
    next_power_of_two,
)
from .inversion import solve_models
from .model_support import (
    BOUND_RELATIVE_TOLERANCE,
    at_bound,
    electrical_model_support,
    member_bounds,
    resistivity_model_support,
)
from .quality import assess_readings, qc_summary
from .readers import read_line
from .results import attach_fit, inversion_metadata
from .storage import MANIFEST, publish_collection
from .survey import ambiguous_station_positions, station_geometry

__all__ = [
    "IP3D_CONDUCTOR_SCOPE",
    "IP3D_RESISTOR_SCOPE",
    "IP3D_SCOPE",
    "Ip3DResult",
    "Settings3D",
    "invert_lines_3d",
]

log = logging.getLogger(__name__)

#: The model fields marking the cells each fit held at a bound it was given
#: (``model_support.at_bound`` on the fit's recorded bounds): 1 where held, 0 elsewhere. Such a
#: cell is set by the limit, not by the readings, so the bodies leave it out, and a view
#: contouring the model again reads which cells to leave out here.
RESISTIVITY_AT_BOUND = "resistivity_at_bound"
CHARGEABILITY_AT_BOUND = "chargeability_at_bound"
#: The scale the conductor and resistor shells are contoured on (``bodies.CONTOUR_SCALES``). The
#: chargeability bodies keep to the linear scale.
RESISTIVITY_CONTOUR_SCALE = "log10"
IP3D_SUFFIX = "_Phase11_IP_Inversion_3D"
LINE_LAYER = "ip3d_line"
CELL_LAYER = "ip3d_model_cell"
#: The QC reason of a reading left out of the chargeability fit because its line is inverted
#: for resistivity only (``Settings3D.resistivity_only_lines``).
RESISTIVITY_ONLY = "resistivity_only_line"
CAVEAT = (
    "3-D DC conductivity followed by linearized IP chargeability with fixed conductivity. "
    "Separate DC/IP reference-model comparisons measure regularization sensitivity, not resolution. "
    "Conditional IP DOI does not propagate conductivity uncertainty or establish inter-line continuity."
)


def _line_readings(ip_support, terrain_of):
    """Every line with a readable receiver file, its readings placed in 3-D.

    Electrodes take the DEM's elevation, not the station file's: the mesh surface is the DEM,
    and an electrode a few metres above or below it would be draped there anyway. The station
    elevations are kept to report how far the two disagree.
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
        if geometry["status"] == "ambiguous":
            frame["station_geometry_ambiguous"] = ambiguous
        frame.insert(0, "line_id", line_id)
        frames.append(frame)
        offsets = frame["z_a_terrain"] - frame["z_a_station"]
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
                "station_vs_dem_elevation_median_m": float(np.nanmedian(offsets)),
                "station_vs_dem_elevation_max_abs_m": float(np.nanmax(np.abs(offsets))),
            }
        )
    if not frames:
        return None, ()
    combined = pd.concat(frames, ignore_index=True)
    if "station_geometry_ambiguous" in combined:
        combined["station_geometry_ambiguous"] = (
            combined["station_geometry_ambiguous"].fillna(False).astype(bool)
        )
    return combined, tuple(line_facts)


def _electrodes(frame) -> np.ndarray:
    """Unique electrode positions ``(e, n, z)`` across every line."""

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
    by half the spacing between neighbouring lines, so the model is trusted as far beside an
    outer line as the ground midway between two lines is from either of them.

    A line's spacing is its distance to the nearest line apart from it (``separations``); a
    line that crosses or touches another (a tie line) is at no distance from it, which says
    nothing of the spacing, so those pairs are left out. The widening stays between half an
    electrode spacing, so lines in one row (a traverse split between files) still enclose
    cells, and two electrode spacings, beyond which no reading of an outer line reaches. Lines
    with no separated neighbour are widened by one electrode spacing. ``named`` says in the
    basis which electrodes these are."""

    from shapely.geometry import MultiPoint

    nearest: dict[str, float] = {}
    for pair in separations:
        if float(pair["nearest_m"]) > 0:
            for line in pair["lines"]:
                nearest[line] = min(nearest.get(line, np.inf), float(pair["nearest_m"]))
    hull = MultiPoint([tuple(p) for p in electrodes[:, :2]]).convex_hull
    if nearest:
        between = float(np.median(list(nearest.values())))
        width = float(np.clip(between / 2.0, spacing / 2.0, 2.0 * spacing))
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


def _core_cell_basis(line_facts, settings: Settings3D) -> dict[str, Any]:
    """What the core cell was sized from, as the run records it."""

    return {
        "rule": "cell_fraction x the shortest electrode spacing of the model's lines",
        "shortest_electrode_spacing_m": _cell_spacing(line_facts),
        "set_by_lines": _cell_setting_lines(line_facts),
        "median_electrode_spacing_m": _electrode_spacing(line_facts),
        "cell_fraction": settings.cell_fraction,
    }


def _footprints(frame, line_facts, separations, resistivity_only):
    """The ground each quantity's lines constrain, as ``(outline, basis)`` for the resistivity
    and for the chargeability: every line's electrodes for the first, those of the lines whose
    chargeability is inverted for the second, kept within the first. Without resistivity-only
    lines they are one.

    The chargeability's outline is widened by its own lines' spacing, which is wider than the
    whole set's when a resistivity-only line lies between them, so on its own it could reach
    past the resistivity's. Every reader of the model core (``in_core``: the cells layer, the
    target table) keeps to the resistivity's outline, so ground outside it would be in the
    chargeability's bodies and threshold but in no core reader; the chargeability is therefore
    kept within it."""

    resistivity = _survey_footprint(_electrodes(frame), separations, _electrode_spacing(line_facts))
    if not resistivity_only:
        return resistivity, resistivity
    charged = [facts for facts in line_facts if facts["line_id"] not in resistivity_only]
    ids = {facts["line_id"] for facts in charged}
    outline, basis = _survey_footprint(
        _electrodes(frame[frame["line_id"].isin(ids)]),
        [pair for pair in separations if set(pair["lines"]) <= ids],
        _electrode_spacing(charged),
        named=(
            "the electrodes of the lines whose chargeability is inverted "
            f"({', '.join(sorted(ids))})"
        ),
    )
    return resistivity, (
        outline.intersection(resistivity[0]),
        f"{basis}; kept within the resistivity's footprint",
    )


def _resistivity_only(line_facts, settings: Settings3D) -> frozenset[str]:
    """The lines inverted for resistivity only, once the run is known to honour them.

    The lines whose chargeability is inverted must all measure it over one decay window: a model
    fitted to chargeabilities of two windows would mix two quantities. Each line's record says
    whether its chargeability was inverted."""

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
    definitions = {
        facts.get("chargeability", "") for facts in line_facts if facts.get("line_id") not in lines
    }
    if len(definitions) > 1:
        raise ValueError(
            "lines whose chargeabilities cover different decay windows are not inverted "
            f"together: {sorted(definitions)}"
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
    )


def _blank_chargeability(models: dict[str, np.ndarray], cells: np.ndarray):
    """``models`` with every field of the chargeability fit blank in ``cells``."""

    return {
        name: np.where(cells, np.nan, values) if _from_chargeability(name) else values
        for name, values in models.items()
    }


def _build_mesh(frame, electrodes, terrain_of, settings: Settings3D, line_facts):
    """A topography-following octree: fine around electrodes, one level coarser between lines.
    Its core cell is a fraction of the lines' shortest electrode spacing (``_cell_spacing``)."""

    from discretize import TreeMesh
    from discretize.utils import active_from_xyz

    shortest = _cell_spacing(line_facts)
    cell = max(shortest * settings.cell_fraction, 1.0)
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
    nx = next_power_of_two((x_max - x_min + 2 * pad) / cell, minimum=1.0)
    ny = next_power_of_two((y_max - y_min + 2 * pad) / cell, minimum=1.0)
    origin_x = x_min - pad - ((nx * cell) - (x_max - x_min + 2 * pad)) / 2.0
    origin_y = y_min - pad - ((ny * cell) - (y_max - y_min + 2 * pad)) / 2.0
    # The topography over the whole padded footprint, sampled at two cells.
    step = 2 * cell
    gx = np.arange(origin_x, origin_x + nx * cell + step, step)
    gy = np.arange(origin_y, origin_y + ny * cell + step, step)
    xx, yy = np.meshgrid(gx, gy)
    zz = np.asarray(terrain_of(xx.ravel(), yy.ravel()), dtype=float)
    finite = np.isfinite(zz)
    if not finite.all():
        zz[~finite] = float(np.nanmedian(zz)) if finite.any() else float(electrodes[:, 2].mean())
    topo = np.c_[xx.ravel(), yy.ravel(), zz]
    z_top = float(max(zz.max(), electrodes[:, 2].max())) + 2 * cell
    z_bottom = float(electrodes[:, 2].min()) - depth - pad
    nz = next_power_of_two((z_top - z_bottom) / cell, minimum=1.0)
    origin = [origin_x, origin_y, z_top - nz * cell]
    mesh = TreeMesh(
        [[(cell, nx)], [(cell, ny)], [(cell, nz)]], origin=origin, diagonal_balance=True
    )
    # Surface: two fine cells then two at twice the size, everywhere the mesh has ground.
    mesh.refine_surface(topo, level=-3, padding_cells_by_level=[2, 2], finalize=False)
    core_topo = topo[
        (topo[:, 0] >= x_min - 2 * spacing)
        & (topo[:, 0] <= x_max + 2 * spacing)
        & (topo[:, 1] >= y_min - 2 * spacing)
        & (topo[:, 1] <= y_max + 2 * spacing)
    ]
    if len(core_topo) >= 4:
        mesh.refine_surface(core_topo, level=-1, padding_cells_by_level=[2, 2], finalize=False)
    # Electrodes: the finest cells around each, so the potential singularity is resolved.
    mesh.refine_points(electrodes, level=-1, padding_cells_by_level=[4, 4, 2], finalize=False)
    # The ground under each line, down to the modelled depth, one level coarser: the ground the
    # data can speak about must not be padding cells. A curtain under every line rather than the
    # box around them all, so the unmeasured ground between lines a few hundred metres apart
    # coarsens with distance from them instead of costing the finest cells but one.
    steps = np.arange(0.0, depth + 2 * cell, 2 * cell)
    curtain = np.vstack([electrodes - np.r_[0.0, 0.0, step] for step in steps])
    mesh.refine_points(curtain, level=-2, padding_cells_by_level=[2, 2], finalize=False)
    mesh.finalize()
    active = active_from_xyz(mesh, topo)
    return mesh, active, topo, cell, depth


def _locations(frame):
    return {
        end: np.c_[frame[f"e_{end}"], frame[f"n_{end}"], frame[f"z_{end}_terrain"]].astype(float)
        for end in "abmn"
    }


def _physical_factors(frame):
    """Geometric factors from the mapped 3-D electrode positions, not the line chainages."""

    physical_geometry = frame.copy()
    for end in "abmn":
        physical_geometry[f"x_{end}"] = frame[f"e_{end}"]
        physical_geometry[f"y_{end}"] = frame[f"n_{end}"]
        physical_geometry[f"z_{end}"] = frame[f"z_{end}_terrain"]
    return geometric_factor(physical_geometry)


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

    from mining_pipeline.core.magnetics import bodies as iso_bodies

    if ip_support is None or not len(ip_support.lines):
        return None
    frame, line_facts = _line_readings(ip_support, terrain_of)
    if frame is None:
        return None
    if line_ids:
        frame = frame[frame["line_id"].isin(line_ids)].reset_index(drop=True)
        line_facts = tuple(f for f in line_facts if f["line_id"] in line_ids)
    if frame.empty:
        return None
    resistivity_only = _resistivity_only(line_facts, settings)
    notes: list[str] = []
    deliverables = Path(deliverables)
    scope_dir = deliverables / "inversion" / IP3D_SCOPE
    scope_dir.mkdir(parents=True, exist_ok=True)

    qc = assess_readings(frame, settings)
    notes += _withhold_ambiguous_stations(qc, line_facts)
    notes += _withhold_chargeability(qc, line_facts, resistivity_only)
    frame = qc[qc["use_dc"]].copy().reset_index(drop=True)
    if frame.empty:
        raise ValueError("No valid DC readings after QC")
    qc_path = deliverables / f"{data_prefix}{IP3D_SUFFIX}_QC_v01.parquet"
    qc.to_parquet(qc_path, index=False)
    electrodes = _electrodes(frame)
    spacing = _electrode_spacing(line_facts)
    mesh, active, topo, cell, depth = _build_mesh(
        frame, electrodes, terrain_of, settings, line_facts
    )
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

    draped = drape_readings(frame, _locations, mesh, active, factors_of=_physical_factors)
    frame, background_rho = draped.readings, draped.background_rho
    notes.extend(draped.notes)

    centres = mesh.cell_centers
    ground = np.asarray(terrain_of(centres[:, 0], centres[:, 1]), dtype=float)
    depth_below = ground - centres[:, 2]
    pairwise = _line_separations(ip_support.stations, tuple(f["line_id"] for f in line_facts))
    (hull, footprint_basis), (ip_hull, ip_footprint_basis) = _footprints(
        frame, line_facts, pairwise, resistivity_only
    )
    from shapely import contains_xy

    # The resistivity speaks for the ground under every line, the chargeability only for the
    # ground under the lines whose chargeability is inverted; without resistivity-only lines
    # the two cores are one.
    in_depth = (depth_below[active] >= 0) & (depth_below[active] <= depth)
    under_electrodes = contains_xy(hull, centres[active, 0], centres[active, 1])
    in_core_active = in_depth & under_electrodes
    under_ip = (
        contains_xy(ip_hull, centres[active, 0], centres[active, 1])
        if resistivity_only
        else under_electrodes
    )
    in_ip_core_active = in_depth & under_ip

    fitted = solve_models(
        mesh,
        active,
        draped.survey,
        draped.ip_survey,
        frame,
        draped.ip_readings,
        settings,
        background_rho,
        checkpoint_dir=checkpoint_root / "IP_3D",
        doi_geometry=DoiGeometry(
            core=in_core_active,
            depths=depth_below[active],
            survey_columns=under_electrodes,
            ip_core=in_ip_core_active if resistivity_only else None,
            ip_survey_columns=under_ip if resistivity_only else None,
        ),
    )
    sigma, eta = np.exp(fitted.dc.model), fitted.ip.model
    rho_held, eta_held = _held_at_bounds(fitted, sigma, eta)
    eta_sparse = fitted.sparse_ip.model if fitted.sparse_ip is not None else None
    sensitivity_dc, sensitivity_ip = fitted.dc.sensitivity, fitted.ip.sensitivity
    dc_doi, dc_basis = fitted.judged_doi("dc")
    doi, ip_basis = fitted.judged_doi("ip")
    attach_fit(frame, fitted, draped.ip_indices, draped.geometric_factors)
    dc_rms = fitted.dc.metadata["normalised_rms"]
    ip_rms = fitted.ip.metadata["normalised_rms"]
    data_path = deliverables / f"{data_prefix}{IP3D_SUFFIX}_Data_v01.parquet"
    frame.to_parquet(data_path, index=False)

    # ------------------------------------------------------------------ model on the mesh
    def full(values: np.ndarray, fill=np.nan) -> np.ndarray:
        out = np.full(mesh.nC, fill, dtype=float)
        out[active] = values
        return out

    models = {
        "chargeability_mv_v": full(eta * 1000.0),
        "resistivity_ohm_m": full(1.0 / sigma),
        "conductivity_s_m": full(sigma),
        # The conductor shells are contoured from this field, so their levels read in mS/m.
        "conductivity_ms_m": full(sigma * 1000.0),
        "sensitivity": full(sensitivity_ip),
        "sensitivity_dc": full(sensitivity_dc),
        "doi_index": full(doi),
        "doi_ip_index": full(doi),
        "doi_dc_index": full(dc_doi),
        **{
            f"sensitivity_doi_{quantity}_index": full(values)
            for quantity, values in (
                ("ip", fitted.ip_sensitivity_doi),
                ("dc", fitted.dc_sensitivity_doi),
            )
            if values is not None
        },
        "depth_below_surface_m": np.where(active, depth_below, np.nan),
        "in_core": full(in_core_active.astype(float), 0.0),
        rho_held.field: full(rho_held.cells.astype(float)),
        eta_held.field: full(eta_held.cells.astype(float)),
    }
    if eta_sparse is not None:
        models["chargeability_sparse_mv_v"] = full(eta_sparse * 1000.0)
    for quantity, values in (fitted.ensemble_fields or {}).items():
        models[quantity] = full(values)
    # A core cell beyond the chargeability's core lies under resistivity-only lines alone: no
    # chargeability reading was inverted there, so the model file and the cells layer leave its
    # chargeability blank, and every reader of the core reads the chargeability only where its
    # readings speak. Padding cells outside both cores keep their values, as they always have.
    core_only = np.zeros(mesh.nC, dtype=bool)
    core_only[active] = in_core_active & ~in_ip_core_active
    stored = _blank_chargeability(models, core_only)
    model_path = scope_dir / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu"
    mesh.to_vtk(models=stored).cast_to_unstructured_grid().save(str(model_path))

    # ------------------------------------------------------------------ bodies (scene + QGIS)
    chargeability_mv_v = eta * 1000.0
    threshold = _chargeable_threshold(
        chargeability_mv_v, doi, in_ip_core_active & ~eta_held.cells, settings
    )
    widths = mesh.h_gridded[active]
    support_metadata = inversion_metadata(
        fitted,
        settings,
        background_rho,
        in_core_active,
        mesh.cell_volumes[active],
        ip_core=in_ip_core_active,
    )
    body_outputs = iso_bodies.write_scope_bodies(
        centres=centres[active],
        widths=widths,
        quantities={"chargeability": chargeability_mv_v},
        output_dir=scope_dir,
        scope=IP3D_SCOPE,
        cell=cell,
        epsg=target_epsg,
        terrain_of=terrain_of,
        levels=settings.body_levels,
        max_depth_m=depth,
        footprint_geometry=ip_hull,
        footprint_basis=ip_footprint_basis,
        sensitivity={"chargeability": sensitivity_ip},
        min_sensitivity_percentile=settings.body_min_sensitivity_percentile,
        absolute_levels_si=(threshold,),
        doi_index=doi if np.isfinite(doi).any() else None,
        doi_threshold=settings.doi_threshold,
        doi_basis={"chargeability": ip_basis},
        level_unit="mV/V",
        model_support={
            "chargeability": electrical_model_support(
                {**support_metadata, "scope": IP3D_SCOPE, "lines": line_facts}
            )
        },
        held_at_bound={"chargeability": (eta_held.field, eta_held.cells)},
    )
    resistivity_outputs, resistivity_records = _write_resistivity_bodies(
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
        sensitivity=sensitivity_dc,
        doi=(dc_doi, dc_basis),
        support=resistivity_model_support(
            {**support_metadata, "scope": IP3D_SCOPE, "lines": line_facts}
        ),
    )
    body_outputs += resistivity_outputs

    # ------------------------------------------------------------------ depth slices
    # The slices are read off the model as inverted and kept to each quantity's footprint.
    slices = _write_depth_slices(
        mesh,
        models,
        {"dc": hull, "ip": ip_hull},
        ground_of=terrain_of,
        output_dir=scope_dir,
        cell=cell,
        depths=settings.slice_depths_m,
        epsg=target_epsg,
    )

    core = active.copy()
    core[active] = in_core_active
    package = deliverables / f"{data_prefix}{IP3D_SUFFIX}_v01.gpkg"
    _write_geopackage(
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
    metadata = {
        "terrain_source": terrain_source,
        # What the model's heights are measured from, as the terrain declares it.
        "vertical_datum": vertical_datum,
        "scope": IP3D_SCOPE,
        "method": (
            "joint 3-D DC/IP on one topography-following TreeMesh; log-conductivity from V/I with "
            "sensitivity weighting and beta cooling to the configured data-misfit target, then "
            "intrinsic chargeability with conductivity fixed (linearised IP, Li & Oldenburg 2000)"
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
            "type": "TreeMesh 3D",
            "cells": int(mesh.nC),
            "active_cells": n_active,
            "core_cell_m": cell,
            "depth_core_m": depth,
            "padding_m": settings.padding_m,
            "solver": fitted.dc.metadata["linear_solver"],
        },
        "depth_core_m": depth,
        **support_metadata,
        "qc": qc_summary(qc),
        "body_doi_support": "reported_per_body" if np.isfinite(doi).any() else "unknown",
        "chargeable_threshold_mv_v": threshold,
        "body_levels_percentile": list(settings.body_levels),
        "chargeability_held_at_bound": eta_held.record(in_ip_core_active),
        **resistivity_records,
        # The sensitivity cutoff and footprint the bodies were contoured within: the
        # chargeability's, which the target table masks the model core with. Resistivity-only
        # lines widen the ground the resistivity speaks for, recorded beside it.
        "display_cutoff": {"min_sensitivity_percentile": settings.body_min_sensitivity_percentile},
        "footprint_wkt": ip_hull.wkt,
        "footprint_basis": ip_footprint_basis,
        **(
            {
                "resistivity_only_lines": sorted(resistivity_only),
                "resistivity_footprint_wkt": hull.wkt,
                "resistivity_footprint_basis": footprint_basis,
            }
            if resistivity_only
            else {}
        ),
        "caveat": CAVEAT,
        "notes": notes,
    }
    metadata["model_support"] = electrical_model_support(metadata).fields()
    metadata_path = scope_dir / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    metadata_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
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
        chargeable_threshold_mv_v=threshold,
        notes=tuple(notes),
        qc=qc_path,
    )


class ResistivityShells(NamedTuple):
    """A body set the joint model's resistivity is drawn as, beside its chargeability bodies."""

    scope: str
    #: The quantity its shells are contoured from, and the model field holding it.
    quantity: str
    field: str
    #: The unit its levels are stated in.
    unit: str
    #: The key the run's metadata records the set under.
    record_key: str


#: The joint model's resistivity drawn twice, each set at the upper percentiles of its own
#: quantity: the conductors in conductivity and the resistors in resistivity.
RESISTIVITY_SHELLS = (
    ResistivityShells(
        IP3D_CONDUCTOR_SCOPE, "conductivity", "conductivity_ms_m", "mS/m", "conductor_bodies"
    ),
    ResistivityShells(
        IP3D_RESISTOR_SCOPE, "resistivity", "resistivity_ohm_m", "ohm m", "resistor_bodies"
    ),
)


def _write_resistivity_bodies(
    scope_dir: Path,
    settings: Settings3D,
    *,
    centres: np.ndarray,
    widths: np.ndarray,
    values: dict[str, np.ndarray],
    held: HeldCells,
    core: np.ndarray,
    cell: float,
    depth: float,
    epsg: int,
    terrain_of,
    footprint,
    sensitivity: np.ndarray,
    doi: tuple[np.ndarray, str | None],
    support,
) -> tuple[tuple[Path, ...], dict[str, dict]]:
    """The joint model's resistivity as body sets of their own (``RESISTIVITY_SHELLS``), and the
    record the run keeps of each under the set's key.

    Each set is drawn at or above the 90th and 97th percentiles (``settings.body_levels``) of its
    own quantity, read from the model field ``values`` holds it under: a conductor in
    conductivity, which is the resistivity at or below its 10th and 3rd percentiles, a resistor
    in resistivity. Both are the resistivity's own anomalies, so both keep to the ground every
    line speaks for, a line inverted for resistivity only included (``footprint``, the
    resistivity's outline and its basis), are cut by the DC sensitivity and judged against the
    DC depth of investigation (``doi``, the index and the basis it is judged by), and ``support``
    is the decision state of the resistivity alone.

    The cells the DC fit held at a bound it was given (``held``, marked in the model file by
    ``RESISTIVITY_AT_BOUND``) are unknown, so they are neither in the percentile population nor
    inside a shell: a cell held at the floor is no conductor, nor one held at the ceiling a
    resistor. Both sets are contoured on a logarithmic scale, since the resistivity spans as many
    decades as the bounds allow and smoothing it on its own scale lets one extreme cell lift its
    neighbours past the level; the levels are still stated in each set's unit. Each record counts
    the held cells among the active cells and those of the resistivity's ``core``.
    """

    from mining_pipeline.core.magnetics import bodies as iso_bodies

    outline, basis = footprint
    doi_index, doi_basis = doi
    outputs: tuple[Path, ...] = ()
    records: dict[str, dict] = {}
    for shells in RESISTIVITY_SHELLS:
        quantity = shells.quantity
        outputs += iso_bodies.write_scope_bodies(
            centres=centres,
            widths=widths,
            quantities={quantity: values[shells.field]},
            output_dir=scope_dir,
            scope=shells.scope,
            cell=cell,
            epsg=epsg,
            terrain_of=terrain_of,
            levels=settings.body_levels,
            max_depth_m=depth,
            footprint_geometry=outline,
            footprint_basis=basis,
            sensitivity={quantity: sensitivity},
            min_sensitivity_percentile=settings.body_min_sensitivity_percentile,
            doi_index=doi_index if np.isfinite(doi_index).any() else None,
            doi_threshold=settings.doi_threshold,
            doi_basis={quantity: doi_basis},
            level_unit=shells.unit,
            model_support={quantity: support},
            contour_scale={quantity: RESISTIVITY_CONTOUR_SCALE},
            held_at_bound={quantity: (held.field, held.cells)},
        )
        records[shells.record_key] = {
            "scope": shells.scope,
            "quantity": quantity,
            "field": shells.field,
            "unit": shells.unit,
            "contour_scale": RESISTIVITY_CONTOUR_SCALE,
            "levels_percentile": list(settings.body_levels),
            "footprint_wkt": outline.wkt,
            "footprint_basis": basis,
            "doi_basis": doi_basis,
            "held_at_bound": held.record(core),
        }
    return outputs, records


class HeldCells(NamedTuple):
    """The active cells one fit held at the bounds it was given (``model_support.at_bound``)."""

    #: The model field marking them, 1 where held.
    field: str
    #: The bounds in the quantity's unit, under the name the run records them by.
    bounds: tuple[str, tuple[float, ...]]
    cells: np.ndarray

    def record(self, core: np.ndarray) -> dict:
        """What the run records of them: the field, the bounds and tolerance, and how many
        active cells and cells of the quantity's ``core`` were held."""

        name, bounds = self.bounds
        return {
            "field": self.field,
            name: list(bounds),
            "tolerance": BOUND_RELATIVE_TOLERANCE,
            "cells": int(self.cells.sum()),
            "core_cells": int((self.cells & core).sum()),
        }


def _held_at_bounds(fitted, sigma: np.ndarray, eta: np.ndarray) -> tuple[HeldCells, HeldCells]:
    """The cells the DC fit held at a resistivity bound and the IP fit at its chargeability
    ceiling, judged on the bounds each fit recorded, as the model check judges the run's
    record."""

    bounds = member_bounds({"dc_fit": fitted.dc.metadata, "ip_fit": fitted.ip.metadata})
    rho = bounds.resistivity_ohm_m if bounds is not None else ()
    charge = bounds.chargeability_mv_v if bounds is not None else ()
    return (
        HeldCells(RESISTIVITY_AT_BOUND, ("bounds_ohm_m", rho), at_bound(1.0 / sigma, rho)),
        HeldCells(CHARGEABILITY_AT_BOUND, ("bounds_mv_v", charge), at_bound(eta * 1000.0, charge)),
    )


def _chargeable_threshold(chargeability_mv_v, doi, core, settings: Settings3D) -> float:
    """The run's chargeable threshold: the 90th percentile of the chargeability over ``core``
    inside the IP depth of investigation (over all of ``core`` where the model has no DOI
    index), never below ``settings.chargeable_min_mv_v``. ``core`` leaves out the cells the fit
    held at its ceiling, whose value is the limit's."""

    constrained = (
        np.isfinite(doi) & (doi <= settings.doi_threshold)
        if np.isfinite(doi).any()
        else np.ones(len(chargeability_mv_v), bool)
    )
    good = chargeability_mv_v[constrained & core]
    return (
        float(max(settings.chargeable_min_mv_v, np.percentile(good, 90)))
        if good.size
        else settings.chargeable_min_mv_v
    )


def _write_geopackage(package: Path, line_facts, frame, stations, mesh, *, cells, core, epsg):
    """The lines with their fit and the core cells with their values, in one GeoPackage.

    ``cells`` holds each model field on every mesh cell, chargeability already blank where the
    run leaves it so; ``core`` selects the cells written. A line inverted for resistivity only
    has no chargeability misfit."""

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString

    from mining_pipeline.core.spatial import vector_io

    line_rows = []
    for facts in line_facts:
        subset = frame[frame["line_id"] == facts["line_id"]]
        located = stations[stations["line_id"] == facts["line_id"]].sort_values("station_m")
        line_rows.append(
            {
                **{k: v for k, v in facts.items() if k != "instrument"},
                "dc_normalised_rms": float(np.sqrt(np.mean(subset["dc_normalised_residual"] ** 2))),
                "ip_normalised_rms": (
                    float(np.sqrt(np.mean(subset["ip_normalised_residual"] ** 2)))
                    if facts.get("chargeability_inverted", True)
                    else None
                ),
                "geometry": LineString(
                    list(zip(located["easting"], located["northing"], strict=True))
                ),
            }
        )
    package.unlink(missing_ok=True)
    vector_io.write_layer(
        gpd.GeoDataFrame(pd.DataFrame(line_rows), geometry="geometry", crs=f"EPSG:{epsg}"),  # ty: ignore[no-matching-overload]
        package,
        LINE_LAYER,
    )
    centres = mesh.cell_centers[core]
    table = pd.DataFrame(
        {
            "easting": centres[:, 0],
            "northing": centres[:, 1],
            "elevation_m": centres[:, 2],
            "depth_m": cells["depth_m"][core],
            "cell_m": mesh.h_gridded[core, 0],
            "resistivity_ohm_m": cells["resistivity_ohm_m"][core],
            "chargeability_mv_v": cells["chargeability_mv_v"][core],
            "sensitivity_ip": cells["sensitivity"][core],
            "doi_index": cells["doi_index"][core],
            "doi_dc_index": cells["doi_dc_index"][core],
            "doi_ip_index": cells["doi_ip_index"][core],
            **{
                name: cells[name][core]
                for name in ("sensitivity_doi_ip_index", "sensitivity_doi_dc_index")
                if name in cells
            },
        }
    )
    if "chargeability_sparse_mv_v" in cells:
        table["chargeability_sparse_mv_v"] = cells["chargeability_sparse_mv_v"][core]
    vector_io.write_layer(
        gpd.GeoDataFrame(
            table,
            geometry=gpd.points_from_xy(table["easting"], table["northing"]),
            crs=f"EPSG:{epsg}",
        ),  # ty: ignore[no-matching-overload]
        package,
        CELL_LAYER,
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


#: The depth slices a run writes: their label, the model field and the quantity (``dc`` or
#: ``ip``) whose footprint each keeps to.
SLICES = (
    ("Chargeability", "chargeability_mv_v", "ip"),
    ("Resistivity", "resistivity_ohm_m", "dc"),
    ("DOI_IP", "doi_ip_index", "ip"),
    ("DOI_DC", "doi_dc_index", "dc"),
    ("Chargeability_Sparse", "chargeability_sparse_mv_v", "ip"),
)


def _write_depth_slices(
    mesh, models, footprints, *, ground_of, output_dir: Path, cell: float, depths, epsg: int
):
    """Chargeability and resistivity at fixed depths below ground, as GeoTIFFs on one grid over
    both footprints, each quantity kept to its own (``footprints``, by ``dc`` and ``ip``)."""

    import rasterio
    import rasterio.features
    from affine import Affine
    from shapely.geometry import mapping

    bounds = np.array([footprint.bounds for footprint in footprints.values()])
    xmin, ymin = bounds[:, 0].min(), bounds[:, 1].min()
    xmax, ymax = bounds[:, 2].max(), bounds[:, 3].max()
    xmin, ymin = np.floor(xmin / cell) * cell, np.floor(ymin / cell) * cell
    xmax, ymax = np.ceil(xmax / cell) * cell, np.ceil(ymax / cell) * cell
    width, height = (
        max(1, int(round((xmax - xmin) / cell))),
        max(1, int(round((ymax - ymin) / cell))),
    )
    transform = Affine(cell, 0.0, xmin, 0.0, -cell, ymax)
    xx, yy = np.meshgrid(
        xmin + (np.arange(width) + 0.5) * cell, ymax - (np.arange(height) + 0.5) * cell
    )
    flat_x, flat_y = xx.ravel(), yy.ravel()
    terrain = np.asarray(ground_of(flat_x, flat_y), dtype=float)
    masks = {
        quantity: rasterio.features.rasterize(
            [(mapping(footprint), 1)],
            out_shape=(height, width),
            transform=transform,
            fill=0,
            dtype="uint8",
        ).astype(bool)
        for quantity, footprint in footprints.items()
    }
    node_min, node_max = mesh.nodes.min(axis=0), mesh.nodes.max(axis=0)
    outputs: list[Path] = []
    for depth in depths:
        points = np.column_stack((flat_x, flat_y, terrain - depth))
        inside = np.isfinite(points).all(axis=1) & np.logical_and(
            points >= node_min, points <= node_max
        ).all(axis=1)
        indices = np.zeros(len(points), dtype=int)
        if inside.any():
            indices[inside] = np.asarray(mesh.get_containing_cells(points[inside])).reshape(-1)
        for label, key, quantity in SLICES:
            if key not in models:
                continue
            values = np.full(len(points), np.nan)
            values[inside] = models[key][indices[inside]]
            array = values.reshape((height, width)).astype("float32")
            array[~masks[quantity] | ~np.isfinite(array)] = -9999.0
            if not np.any(array != -9999.0):
                continue
            path = output_dir / f"{IP3D_SCOPE}_{label}_Depth_{int(depth):03d}m_v01.tif"
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                height=height,
                width=width,
                count=1,
                dtype="float32",
                crs=f"EPSG:{epsg}",
                transform=transform,
                nodata=-9999.0,
                compress="deflate",
                predictor=3,
                tiled=True,
            ) as writer:
                writer.write(array, 1)
                writer.update_tags(DEPTH_BELOW_GROUND_M=f"{depth:g}", QUANTITY=key, CAVEAT=CAVEAT)
            outputs.append(path)
    return tuple(outputs)
