"""Joint 3-D DC/IP inversion on a topography-following octree."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.run_artifacts import sha256_file

from .contracts import Ip3DResult, Settings3D
from .depth_of_investigation import DoiGeometry
from .geometry import (
    chainage_mapper,
    classify_array,
    drape_readings,
    geometric_factor,
    next_power_of_two,
)
from .inversion import solve_models
from .model_support import electrical_model_support
from .quality import assess_readings, qc_summary
from .readers import read_line
from .results import attach_fit, inversion_metadata
from .storage import MANIFEST, publish_collection
from .survey import ambiguous_station_positions, station_geometry

__all__ = ["IP3D_SCOPE", "Ip3DResult", "Settings3D", "invert_lines_3d"]

log = logging.getLogger(__name__)

IP3D_SCOPE = "IP_3D"
IP3D_SUFFIX = "_Phase11_IP_Inversion_3D"
LINE_LAYER = "ip3d_line"
CELL_LAYER = "ip3d_model_cell"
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


def _survey_footprint(electrodes: np.ndarray, separations: list[dict[str, Any]], spacing: float):
    """The ground the lines constrain, and how it was drawn: the electrodes' convex hull widened
    by half the spacing between neighbouring lines, so the model is trusted as far beside an
    outer line as the ground midway between two lines is from either of them.

    A line's spacing is its distance to the nearest line apart from it (``separations``); a
    line that crosses or touches another (a tie line) is at no distance from it, which says
    nothing of the spacing, so those pairs are left out. The widening stays between half an
    electrode spacing, so lines in one row (a traverse split between files) still enclose
    cells, and two electrode spacings, beyond which no reading of an outer line reaches. Lines
    with no separated neighbour are widened by one electrode spacing."""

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
            f"convex hull of the inverted electrodes, buffered {width:.0f} m: half the "
            f"{between:.0f} m spacing between lines, kept within half to two electrode spacings"
        )
    return hull.buffer(spacing), (
        "convex hull of the inverted electrodes, buffered one electrode spacing (no line has a "
        "separated neighbour)"
    )


def _build_mesh(frame, electrodes, terrain_of, settings: Settings3D, spacing: float):
    """A topography-following octree: fine around electrodes, one level coarser between lines."""

    from discretize import TreeMesh
    from discretize.utils import active_from_xyz

    cell = max(spacing * settings.cell_fraction, 1.0)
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

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString

    from mining_pipeline.core.magnetics import bodies as iso_bodies
    from mining_pipeline.core.spatial import vector_io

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
    definitions = {facts.get("chargeability", "") for facts in line_facts}
    if len(definitions) > 1:
        raise ValueError(
            "lines whose chargeabilities cover different decay windows are not inverted "
            f"together: {sorted(definitions)}"
        )
    notes: list[str] = []
    deliverables = Path(deliverables)
    scope_dir = deliverables / "inversion" / IP3D_SCOPE
    scope_dir.mkdir(parents=True, exist_ok=True)

    qc = assess_readings(frame, settings)
    if "station_geometry_ambiguous" in qc:
        ambiguous = qc["station_geometry_ambiguous"].to_numpy(bool)
        qc.loc[ambiguous, ["use_dc", "use_ip"]] = False
        old_reason = qc.loc[ambiguous, "qc_reason"]
        qc.loc[ambiguous, "qc_reason"] = np.where(
            old_reason == "",
            "ambiguous_station_position",
            old_reason + "; ambiguous_station_position",
        )
        for facts in line_facts:
            geometry = facts.get("station_geometry")
            if geometry is None:
                continue
            subset = qc[qc["line_id"] == facts["line_id"]]
            affected = subset["station_geometry_ambiguous"].to_numpy(bool)
            geometry["mapped_ambiguous_readings_excluded"] = subset.loc[
                affected, "reading"
            ].tolist()
            geometry["mapped_ambiguous_readings_used"] = int((affected & subset["use_dc"]).sum())
            if affected.any():
                notes.append(
                    f"{facts['line_id']}: {int(affected.sum())} readings with ambiguous station positions "
                    "withheld from the mapped 3-D objective and retained in QC; local observations were not changed."
                )
    frame = qc[qc["use_dc"]].copy().reset_index(drop=True)
    if frame.empty:
        raise ValueError("No valid DC readings after QC")
    qc_path = deliverables / f"{data_prefix}{IP3D_SUFFIX}_QC_v01.parquet"
    qc.to_parquet(qc_path, index=False)
    electrodes = _electrodes(frame)
    spacings = [f["electrode_spacing_m"] for f in line_facts if f["electrode_spacing_m"]]
    spacing = float(np.median(spacings)) if spacings else 50.0
    mesh, active, topo, cell, depth = _build_mesh(frame, electrodes, terrain_of, settings, spacing)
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
    hull, footprint_basis = _survey_footprint(electrodes, pairwise, spacing)
    from shapely import contains_xy

    under_electrodes = contains_xy(hull, centres[active, 0], centres[active, 1])
    in_core_active = (depth_below[active] >= 0) & (depth_below[active] <= depth) & under_electrodes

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
        ),
    )
    sigma, eta = np.exp(fitted.dc.model), fitted.ip.model
    eta_sparse = fitted.sparse_ip.model if fitted.sparse_ip is not None else None
    sensitivity_dc, sensitivity_ip = fitted.dc.sensitivity, fitted.ip.sensitivity
    dc_doi, _dc_basis = fitted.judged_doi("dc")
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
    }
    if eta_sparse is not None:
        models["chargeability_sparse_mv_v"] = full(eta_sparse * 1000.0)
    for quantity, values in (fitted.ensemble_fields or {}).items():
        models[quantity] = full(values)
    model_path = scope_dir / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu"
    mesh.to_vtk(models=models).cast_to_unstructured_grid().save(str(model_path))

    # ------------------------------------------------------------------ bodies (scene + QGIS)
    chargeability_mv_v = eta * 1000.0
    constrained = (
        np.isfinite(doi) & (doi <= settings.doi_threshold)
        if np.isfinite(doi).any()
        else np.ones(n_active, bool)
    )
    good = chargeability_mv_v[constrained & in_core_active]
    threshold = (
        float(max(settings.chargeable_min_mv_v, np.percentile(good, 90)))
        if good.size
        else settings.chargeable_min_mv_v
    )
    widths = mesh.h_gridded[active]
    support_metadata = inversion_metadata(
        fitted, settings, background_rho, in_core_active, mesh.cell_volumes[active]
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
        footprint_geometry=hull,
        footprint_basis=footprint_basis,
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
    )

    # ------------------------------------------------------------------ depth slices
    slices = _write_depth_slices(
        mesh,
        models,
        hull,
        ground_of=terrain_of,
        output_dir=scope_dir,
        cell=cell,
        depths=settings.slice_depths_m,
        epsg=target_epsg,
    )

    # ------------------------------------------------------------------ GeoPackage
    line_rows = []
    for facts in line_facts:
        subset = frame[frame["line_id"] == facts["line_id"]]
        stations = ip_support.stations[
            ip_support.stations["line_id"] == facts["line_id"]
        ].sort_values("station_m")
        line_rows.append(
            {
                **{k: v for k, v in facts.items() if k != "instrument"},
                "dc_normalised_rms": float(np.sqrt(np.mean(subset["dc_normalised_residual"] ** 2))),
                "ip_normalised_rms": float(np.sqrt(np.mean(subset["ip_normalised_residual"] ** 2))),
                "geometry": LineString(
                    list(zip(stations["easting"], stations["northing"], strict=True))
                ),
            }
        )
    package = deliverables / f"{data_prefix}{IP3D_SUFFIX}_v01.gpkg"
    package.unlink(missing_ok=True)
    vector_io.write_layer(
        gpd.GeoDataFrame(pd.DataFrame(line_rows), geometry="geometry", crs=f"EPSG:{target_epsg}"),  # ty: ignore[no-matching-overload]
        package,
        LINE_LAYER,
    )
    core = active.copy()
    core[active] = in_core_active
    cells = pd.DataFrame(
        {
            "easting": centres[core, 0],
            "northing": centres[core, 1],
            "elevation_m": centres[core, 2],
            "depth_m": depth_below[core],
            "cell_m": mesh.h_gridded[core, 0],
            "resistivity_ohm_m": models["resistivity_ohm_m"][core],
            "chargeability_mv_v": models["chargeability_mv_v"][core],
            "sensitivity_ip": models["sensitivity"][core],
            "doi_index": models["doi_index"][core],
            "doi_dc_index": models["doi_dc_index"][core],
            "doi_ip_index": models["doi_ip_index"][core],
            **{
                name: models[name][core]
                for name in ("sensitivity_doi_ip_index", "sensitivity_doi_dc_index")
                if name in models
            },
        }
    )
    if eta_sparse is not None:
        cells["chargeability_sparse_mv_v"] = models["chargeability_sparse_mv_v"][core]
    vector_io.write_layer(
        gpd.GeoDataFrame(
            cells,
            geometry=gpd.points_from_xy(cells["easting"], cells["northing"]),
            crs=f"EPSG:{target_epsg}",
        ),  # ty: ignore[no-matching-overload]
        package,
        CELL_LAYER,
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
        # The sensitivity cutoff and footprint the bodies were contoured within; the target
        # table masks the model core with this footprint.
        "display_cutoff": {"min_sensitivity_percentile": settings.body_min_sensitivity_percentile},
        "footprint_wkt": hull.wkt,
        "footprint_basis": footprint_basis,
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


def _write_depth_slices(
    mesh, models, footprint, *, ground_of, output_dir: Path, cell: float, depths, epsg: int
):
    """Chargeability and resistivity at fixed depths below ground, as GeoTIFFs over the footprint."""

    import rasterio
    import rasterio.features
    from affine import Affine
    from shapely.geometry import mapping

    xmin, ymin, xmax, ymax = footprint.bounds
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
    mask = rasterio.features.rasterize(
        [(mapping(footprint), 1)],
        out_shape=(height, width),
        transform=transform,
        fill=0,
        dtype="uint8",
    ).astype(bool)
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
        for label, key in (
            ("Chargeability", "chargeability_mv_v"),
            ("Resistivity", "resistivity_ohm_m"),
            ("DOI_IP", "doi_ip_index"),
            ("DOI_DC", "doi_dc_index"),
            ("Chargeability_Sparse", "chargeability_sparse_mv_v"),
        ):
            if key not in models:
                continue
            values = np.full(len(points), np.nan)
            values[inside] = models[key][indices[inside]]
            array = values.reshape((height, width)).astype("float32")
            array[~mask | ~np.isfinite(array)] = -9999.0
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
