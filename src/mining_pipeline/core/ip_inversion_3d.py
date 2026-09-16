"""Joint 3-D DC/IP inversion of every delivered line on one octree, beside the 2.5-D sections.

A 2.5-D inversion treats each line as if the ground did not change across it. Where two lines
are close enough that one line's current reaches the other's electrodes - ZN-L5 and ZN-L6 are
406 m apart with 500 m maximum separations - the ground between them is measured, and only a
3-D model can put it in one place. Where a line stands alone (ZN-L1 is 1.6 km from its nearest
neighbour) a 3-D model adds nothing between it and the others, and the depth-of-investigation
index says so cell by cell rather than the section pretending otherwise.

The method is the standard two-stage linearised IP inversion (Oldenburg & Li 1994) that the
2.5-D code uses, on a topography-following TreeMesh: log-conductivity from the DC potentials
with sensitivity weighting and beta cooling to a chi-squared misfit of one, then intrinsic
chargeability with the conductivity fixed. Depth of investigation follows Oldenburg & Li (1999):
two DC inversions from reference models a factor apart, and where they disagree the data did
not decide the value. Compact (sparse-norm, IRLS) chargeability is an option, not the default:
on three lines it sharpens what the smooth model already shows and cannot add what the data
do not carry.

Products go into ``inversion/IP_3D`` in the shape the magnetic scopes use, so the bodies reach
the WebGL scene, the QGIS project and the target table through the same code that carries the
magnetic bodies - one manifest format, one colour convention, one body table.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.ip_inversion import (
    _ip_standard_deviation,
    chainage_mapper,
    classify_array,
    geometric_factor,
    read_elrec_bin,
)

__all__ = ["IP3D_SCOPE", "Ip3DResult", "Settings3D", "invert_lines_3d"]

log = logging.getLogger(__name__)

IP3D_SCOPE = "IP_3D"
IP3D_SUFFIX = "_Phase11_IP_Inversion_3D"
LINE_LAYER = "ip3d_line"
CELL_LAYER = "ip3d_model_cell"
REMOTE_M = 9.0e4
CAVEAT = (
    "Provisional 3-D DC/IP inversion of the raw pole-pole readings on one octree. Chargeability "
    "is intrinsic (fraction, shown as mV/V x1000) with the conductivity fixed at the DC model. "
    "Between lines the model is regularisation unless the DOI index says otherwise; a body that "
    "spans a gap between lines is the smoothness operator's, not the data's. Not production-"
    "accepted."
)


@dataclass(frozen=True)
class Settings3D:
    #: Core cell as a fraction of the electrode spacing; 0.5 puts two cells between electrodes.
    cell_fraction: float = 0.5
    #: Modelled depth below the lowest electrode as a fraction of the largest separation.
    depth_fraction: float = 0.7
    min_depth_m: float = 300.0
    padding_m: float = 1500.0
    dc_relative_error: float = 0.05
    dc_noise_floor_fraction: float = 0.02
    ip_relative_error: float = 0.03
    ip_noise_floor_mv_v: float = 0.2
    max_iterations: int = 15
    max_cg_iterations: int = 20
    #: Depth of investigation from two reference models a factor apart; costs two more DC runs.
    doi: bool = True
    doi_reference_factor: float = 3.0
    doi_threshold: float = 0.4
    #: Sparse-norm (IRLS) chargeability after the smooth model; compact bodies, same data.
    sparse_ip: bool = False
    sparse_norms: tuple[float, float, float, float] = (0.0, 1.0, 1.0, 1.0)
    chargeable_min_mv_v: float = 8.0
    body_levels: tuple[float, ...] = (90.0, 97.0)
    #: Cells whose IP sensitivity falls below this percentile are blanked before a body is
    #: contoured - the same cutoff the magnetic bodies use.
    body_min_sensitivity_percentile: float = 25.0
    slice_depths_m: tuple[float, ...] = (25.0, 50.0, 100.0, 150.0, 200.0, 250.0)


@dataclass(frozen=True)
class Ip3DResult:
    scope_dir: Path
    model: Path
    metadata: Path
    geopackage: Path
    data: Path
    bodies: tuple[Path, ...]
    slices: tuple[Path, ...]
    lines: tuple[str, ...]
    readings: int
    cells: int
    active_cells: int
    dc_normalised_rms: float
    ip_normalised_rms: float
    chargeable_threshold_mv_v: float
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def outputs(self) -> tuple[Path, ...]:
        return (self.model, self.metadata, self.geopackage, self.data, *self.bodies, *self.slices)


def _next_power_of_two(value: float) -> int:
    return int(2 ** math.ceil(math.log2(max(value, 1.0))))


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
        folder = Path(str(line.get("source_folder") or ""))
        raw_files = sorted(folder.glob(f"{line_id}*.bin")) if folder.is_dir() else []
        stations = ip_support.stations[ip_support.stations["line_id"] == line_id]
        if not raw_files or len(stations) < 2:
            continue
        try:
            instrument, frame = read_elrec_bin(raw_files[0])
        except (OSError, ValueError) as exc:
            log.info("%s: receiver file unreadable (%s); skipped", line_id, exc)
            continue
        frame = frame[np.isfinite(frame["r_ohm"]) & (frame["iab_ma"] > 0)].reset_index(drop=True)
        if classify_array(frame) != "pole-pole":
            log.info(
                "%s: %s array; the 3-D build handles pole-pole only, skipped",
                line_id,
                classify_array(frame),
            )
            continue
        mapper = chainage_mapper(stations)
        for end in ("a", "m"):
            e, n, z_station = mapper(frame[f"x_{end}"].to_numpy(float))
            z_terrain = np.asarray(terrain_of(e, n), dtype=float)
            frame[f"e_{end}"], frame[f"n_{end}"] = e, n
            frame[f"z_{end}_terrain"] = z_terrain
            frame[f"z_{end}_station"] = z_station
        frame.insert(0, "line_id", line_id)
        frames.append(frame)
        offsets = frame["z_a_terrain"] - frame["z_a_station"]
        line_facts.append(
            {
                "line_id": line_id,
                "source_file": raw_files[0].name,
                "instrument": instrument,
                "readings": int(len(frame)),
                "electrode_spacing_m": float(line.get("electrode_spacing_m") or 0) or None,
                "station_vs_dem_elevation_median_m": float(np.nanmedian(offsets)),
                "station_vs_dem_elevation_max_abs_m": float(np.nanmax(np.abs(offsets))),
            }
        )
    if not frames:
        return None, ()
    return pd.concat(frames, ignore_index=True), tuple(line_facts)


def _electrodes(frame) -> np.ndarray:
    """Unique electrode positions ``(e, n, z)`` across every line."""

    a = np.c_[frame["e_a"], frame["n_a"], frame["z_a_terrain"]]
    m = np.c_[frame["e_m"], frame["n_m"], frame["z_m_terrain"]]
    return np.unique(np.round(np.vstack([a, m]), 3), axis=0)


def _build_mesh(frame, electrodes, terrain_of, settings: Settings3D, spacing: float):
    """A topography-following octree: fine around electrodes, one level coarser between lines."""

    from discretize import TreeMesh
    from discretize.utils import active_from_xyz

    cell = max(spacing * settings.cell_fraction, 1.0)
    separation = np.hypot(frame["e_m"] - frame["e_a"], frame["n_m"] - frame["n_a"])
    depth = max(settings.min_depth_m, settings.depth_fraction * float(separation.max()))
    x_min, y_min = electrodes[:, 0].min(), electrodes[:, 1].min()
    x_max, y_max = electrodes[:, 0].max(), electrodes[:, 1].max()
    pad = settings.padding_m
    nx = _next_power_of_two((x_max - x_min + 2 * pad) / cell)
    ny = _next_power_of_two((y_max - y_min + 2 * pad) / cell)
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
    nz = _next_power_of_two((z_top - z_bottom) / cell)
    origin = [origin_x, origin_y, z_top - nz * cell]
    mesh = TreeMesh(
        [[(cell, nx)], [(cell, ny)], [(cell, nz)]], origin=origin, diagonal_balance=True
    )
    # Surface: two fine cells then two at twice the size, everywhere the mesh has ground.
    mesh.refine_surface(topo, level=-1, padding_cells_by_level=[2, 2], finalize=False)
    # Electrodes: the finest cells around each, so the potential singularity is resolved.
    mesh.refine_points(electrodes, level=-1, padding_cells_by_level=[4, 4, 2], finalize=False)
    # The volume under and between the lines, down to the modelled depth, one level coarser:
    # the ground the data can speak about must not be padding cells.
    corridor = np.vstack([electrodes, electrodes - np.r_[0.0, 0.0, depth]])
    mesh.refine_bounding_box(corridor, level=-2, padding_cells_by_level=[2, 2], finalize=False)
    mesh.finalize()
    active = active_from_xyz(mesh, topo)
    return mesh, active, topo, cell, depth


def _survey(frame):
    """Pole-pole sources grouped by current electrode; returns the survey and the data order."""

    from simpeg.electromagnetics.static import resistivity as dc

    sources = []
    order: list[int] = []
    keys = ["line_id", "x_a"]
    for _key, group in frame.groupby(keys, sort=False):
        rows = group.index.to_numpy()
        a = np.r_[group["e_a"].iloc[0], group["n_a"].iloc[0], group["z_a_terrain"].iloc[0]]
        m = np.c_[group["e_m"], group["n_m"], group["z_m_terrain"]].astype(float)
        rx = dc.receivers.Pole(m, data_type="volt")
        sources.append(dc.sources.Pole([rx], a.astype(float)))
        order.extend(rows.tolist())
    return dc.Survey(sources), order


def _ip_survey_from(survey):
    from simpeg.electromagnetics.static import induced_polarization as ip

    sources = []
    for src in survey.source_list:
        receivers = [
            ip.receivers.Pole(rx.locations, data_type="apparent_chargeability")
            for rx in src.receiver_list
        ]
        sources.append(ip.sources.Pole(receivers, src.location))
    return ip.Survey(sources)


def _history(directive) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for name in ("beta", "phi_d", "phi_m"):
        values = getattr(directive, name, None)
        try:
            out[name] = [float(v) for v in (values or [])]
        except (TypeError, ValueError):
            out[name] = []
    return out


def invert_lines_3d(
    ip_support,
    deliverables: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    terrain_of,
    settings: Settings3D = Settings3D(),
    line_ids: tuple[str, ...] | None = None,
) -> Ip3DResult | None:
    """Invert every pole-pole line with a readable receiver file jointly in 3-D.

    ``ip_support`` is the :class:`ip_survey.IpLineSupport` for the campaign folder;
    ``terrain_of(eastings, northings)`` is the DEM the magnetic inversion was built against, so
    both models share one ground. Returns ``None`` when no line can be read.
    """

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString, MultiPoint
    from simpeg import (
        data,
        data_misfit,
        directives,
        inverse_problem,
        inversion,
        maps,
        optimization,
        regularization,
    )
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from mining_pipeline.core import vector_io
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
    notes: list[str] = []
    deliverables = Path(deliverables)
    scope_dir = deliverables / "inversion" / IP3D_SCOPE
    scope_dir.mkdir(parents=True, exist_ok=True)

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

    survey, order = _survey(frame)
    survey.drape_electrodes_on_topography(mesh, active, option="top")
    frame = frame.iloc[order].reset_index(drop=True)
    dobs = frame["r_ohm"].to_numpy(float)
    k = geometric_factor(frame)
    rho_a = k * dobs
    positive = rho_a > 0
    if not positive.all():
        notes.append(
            f"{int((~positive).sum())} reading(s) with a negative apparent resistivity kept as measured"
        )
    background_rho = float(np.median(rho_a[positive])) if positive.any() else 100.0

    active_map = maps.InjectActiveCells(mesh, active, 1e-8)
    exp_map = maps.ExpMap(nP=n_active)
    sim = dc.Simulation3DNodal(mesh, survey=survey, sigmaMap=active_map * exp_map, storeJ=True)
    floor = settings.dc_noise_floor_fraction * float(np.median(np.abs(dobs)))
    dc_data = data.Data(
        survey, dobs=dobs, relative_error=settings.dc_relative_error, noise_floor=floor
    )

    def run_dc(reference_rho: float):
        m0 = np.log(np.full(n_active, 1.0 / reference_rho))
        dmis = data_misfit.L2DataMisfit(data=dc_data, simulation=sim)
        reg = regularization.WeightedLeastSquares(
            mesh,
            active_cells=active,
            reference_model=m0,
            alpha_s=1e-2,
            alpha_x=1.0,
            alpha_y=1.0,
            alpha_z=1.0,
        )
        opt = optimization.ProjectedGNCG(
            maxIter=settings.max_iterations,
            lower=np.log(1e-5),
            upper=np.log(10.0),
            maxIterLS=20,
            maxIterCG=settings.max_cg_iterations,
            tolCG=1e-4,
        )
        problem = inverse_problem.BaseInvProblem(dmis, reg, opt)
        history = directives.SaveOutputEveryIteration(save_txt=False)
        runner = inversion.BaseInversion(
            problem,
            directiveList=[
                directives.UpdateSensitivityWeights(threshold_value=0.05),
                directives.BetaEstimate_ByEig(beta0_ratio=100.0),
                directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
                directives.TargetMisfit(chifact=1.0),
                history,
            ],
        )
        model = runner.run(m0)
        return model, float(dmis(model)), _history(history), int(opt.iter)

    m_dc, phi_d_dc, dc_history, dc_iterations = run_dc(background_rho)
    sigma = np.exp(m_dc)
    predicted_r = sim.dpred(m_dc)
    jacobian = np.asarray(sim.getJ(m_dc))
    sensitivity_dc = np.sqrt(np.sum(jacobian**2, axis=0))
    doi = np.full(n_active, np.nan)
    if settings.doi:
        m_low, *_ = run_dc(background_rho / settings.doi_reference_factor)
        m_high, *_ = run_dc(background_rho * settings.doi_reference_factor)
        doi = np.clip(
            np.abs(m_low - m_high) / abs(math.log(settings.doi_reference_factor**2)), 0.0, 1.0
        )

    ip_survey = _ip_survey_from(survey)
    eta_obs = frame["m_mv_v"].to_numpy(float) / 1000.0
    eta_background = float(np.clip(np.median(eta_obs[np.isfinite(eta_obs)]), 1e-4, 0.5))
    eta_upper = float(np.clip(5.0 * np.nanmax(np.abs(eta_obs)), 0.02, 0.5))
    sim_ip = ip.Simulation3DNodal(
        mesh, survey=ip_survey, sigma=active_map * sigma, etaMap=active_map, storeJ=True
    )
    eta_std = _ip_standard_deviation(frame, eta_obs, settings)
    ip_data = data.Data(ip_survey, dobs=eta_obs, standard_deviation=eta_std)
    dmis_ip = data_misfit.L2DataMisfit(data=ip_data, simulation=sim_ip)
    reference_eta = np.full(n_active, eta_background)

    def run_ip(sparse: bool):
        if sparse:
            reg_ip = regularization.Sparse(
                mesh,
                active_cells=active,
                reference_model=reference_eta,
                norms=list(settings.sparse_norms),
                alpha_s=1e-2,
            )
        else:
            reg_ip = regularization.WeightedLeastSquares(
                mesh, active_cells=active, reference_model=reference_eta, alpha_s=1e-2
            )
        opt_ip = optimization.ProjectedGNCG(
            maxIter=settings.max_iterations if not sparse else settings.max_iterations * 2,
            lower=0.0,
            upper=eta_upper,
            maxIterLS=20,
            maxIterCG=settings.max_cg_iterations,
            tolCG=1e-4,
        )
        history_ip = directives.SaveOutputEveryIteration(save_txt=False)
        if sparse:
            schedule = [
                directives.UpdateIRLS(
                    max_irls_iterations=10, f_min_change=1e-3, chifact_target=1.0
                ),
                directives.UpdatePreconditioner(),
            ]
        else:
            schedule = [
                directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
                directives.TargetMisfit(chifact=1.0),
            ]
        runner_ip = inversion.BaseInversion(
            inverse_problem.BaseInvProblem(dmis_ip, reg_ip, opt_ip),
            directiveList=[
                directives.UpdateSensitivityWeights(threshold_value=0.1),
                directives.BetaEstimate_ByEig(beta0_ratio=100.0),
                *schedule,
                history_ip,
            ],
        )
        model = runner_ip.run(reference_eta.copy())
        return model, _history(history_ip), int(opt_ip.iter)

    eta, ip_history, ip_iterations = run_ip(sparse=False)
    eta_sparse = None
    if settings.sparse_ip:
        eta_sparse, _sparse_history, _n = run_ip(sparse=True)
    predicted_eta = sim_ip.dpred(eta)
    jacobian_ip = np.asarray(sim_ip.getJ(eta))
    sensitivity_ip = np.sqrt(np.sum(jacobian_ip**2, axis=0))

    # ------------------------------------------------------------------ readings with fit
    frame["k_geometric"] = k
    frame["rho_a_ohm_m"] = rho_a
    frame["r_predicted_ohm"] = predicted_r
    frame["r_uncertainty_ohm"] = settings.dc_relative_error * np.abs(dobs) + floor
    frame["dc_normalised_residual"] = (dobs - predicted_r) / frame["r_uncertainty_ohm"]
    frame["m_predicted_mv_v"] = predicted_eta * 1000.0
    frame["m_uncertainty_mv_v"] = eta_std * 1000.0
    frame["ip_normalised_residual"] = (frame["m_mv_v"] - frame["m_predicted_mv_v"]) / frame[
        "m_uncertainty_mv_v"
    ]
    dc_rms = float(np.sqrt(np.mean(frame["dc_normalised_residual"] ** 2)))
    ip_rms = float(np.sqrt(np.mean(frame["ip_normalised_residual"] ** 2)))
    data_path = deliverables / f"{data_prefix}{IP3D_SUFFIX}_Data_v01.parquet"
    frame.to_parquet(data_path, index=False)

    # ------------------------------------------------------------------ model on the mesh
    centres = mesh.cell_centers
    ground = np.asarray(terrain_of(centres[:, 0], centres[:, 1]), dtype=float)
    depth_below = ground - centres[:, 2]
    hull = MultiPoint([tuple(p) for p in electrodes[:, :2]]).convex_hull.buffer(2 * spacing)
    in_core_active = (depth_below[active] >= 0) & (depth_below[active] <= depth)
    from shapely import contains_xy

    in_core_active &= contains_xy(hull, centres[active, 0], centres[active, 1])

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
        "depth_below_surface_m": np.where(active, depth_below, np.nan),
        "in_core": full(in_core_active.astype(float), 0.0),
    }
    if eta_sparse is not None:
        models["chargeability_sparse_mv_v"] = full(eta_sparse * 1000.0)
    model_path = scope_dir / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu"
    mesh.to_vtk(models=models).cast_to_unstructured_grid().save(str(model_path))

    # ------------------------------------------------------------------ bodies (scene + QGIS)
    chargeability_mv_v = eta * 1000.0
    constrained = (
        np.isfinite(doi) & (doi <= settings.doi_threshold)
        if settings.doi
        else np.ones(n_active, bool)
    )
    good = chargeability_mv_v[constrained & in_core_active]
    threshold = (
        float(max(settings.chargeable_min_mv_v, np.percentile(good, 90)))
        if good.size
        else settings.chargeable_min_mv_v
    )
    widths = mesh.h_gridded[active]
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
        footprint_basis="convex hull of the inverted electrodes, buffered two electrode spacings",
        sensitivity={"chargeability": sensitivity_ip},
        min_sensitivity_percentile=settings.body_min_sensitivity_percentile,
        absolute_levels_si=(threshold,),
        doi_index=doi if settings.doi else None,
        doi_threshold=settings.doi_threshold,
        level_unit="mV/V",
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
        }
    )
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
    pairwise = _line_separations(ip_support.stations, tuple(f["line_id"] for f in line_facts))
    metadata = {
        "scope": IP3D_SCOPE,
        "method": (
            "joint 3-D DC/IP on one topography-following TreeMesh; log-conductivity from V/I with "
            "sensitivity weighting and beta cooling to chi-squared 1, then intrinsic chargeability "
            "with the conductivity fixed (linearised IP, Oldenburg & Li 1994)"
        ),
        "lines": list(line_facts),
        "line_separations_m": pairwise,
        "cross_line_statement": (
            "Only lines closer than their largest electrode separation share measured ground; "
            "between any others the model is regularisation and the DOI index should read above "
            f"{settings.doi_threshold} there."
        ),
        "array": "pole-pole",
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
            "solver": "SolverLU (no Pardiso/MUMPS build on this machine)",
        },
        "depth_core_m": depth,
        "dc": {
            "uncertainty": f"{settings.dc_relative_error:.0%} relative + {floor:.4g} ohm floor",
            "background_resistivity_ohm_m": background_rho,
            "iterations": dc_iterations,
            "phi_d": phi_d_dc,
            "target_phi_d": int(len(frame)),
            "normalised_rms": dc_rms,
            "history": dc_history,
            "regularisation": "WeightedLeastSquares (L2), alpha_s 0.01, reference = background, sensitivity weighted",
        },
        "ip": {
            "uncertainty": f"{settings.ip_relative_error:.0%} relative + per-datum q above a {settings.ip_noise_floor_mv_v:g} mV/V floor",
            "uncertainty_mv_v_median": float(np.median(eta_std) * 1000.0),
            "iterations": ip_iterations,
            "phi_d": float(dmis_ip(eta)),
            "target_phi_d": int(len(frame)),
            "normalised_rms": ip_rms,
            "history": ip_history,
            "bounds": f"0 <= eta <= {eta_upper:.3g}",
            "reference_mv_v": eta_background * 1000.0,
            "sparse_model": eta_sparse is not None,
            "sparse_norms": list(settings.sparse_norms) if eta_sparse is not None else None,
        },
        "depth_of_investigation": {
            "method": (
                f"two DC inversions from reference models background/{settings.doi_reference_factor:g} "
                f"and background x {settings.doi_reference_factor:g}; index = |ln s1 - ln s2| / |ln ref1 - ln ref2|"
                if settings.doi
                else "not computed"
            ),
            "threshold": settings.doi_threshold,
            "constrained_fraction_of_core": (
                float(np.mean(constrained[in_core_active]))
                if settings.doi and in_core_active.any()
                else float("nan")
            ),
        },
        "chargeable_threshold_mv_v": threshold,
        "body_levels_percentile": list(settings.body_levels),
        # What `bodies_from_models` needs to rebuild the same bodies from the saved model:
        # the same sensitivity cutoff and the same footprint, or a rebuild contours the whole
        # active model and every percentile level moves.
        "display_cutoff": {"min_sensitivity_percentile": settings.body_min_sensitivity_percentile},
        "footprint_wkt": hull.wkt,
        "footprint_basis": "convex hull of the inverted electrodes, buffered two electrode spacings",
        "caveat": CAVEAT,
        "notes": notes,
    }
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
            ("DOI", "doi_index"),
        ):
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
