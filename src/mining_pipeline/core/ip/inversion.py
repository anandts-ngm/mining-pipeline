"""DC conductivity followed by IP chargeability on a supplied mesh and survey."""

from __future__ import annotations

import gc
import weakref
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

import numpy as np

from mining_pipeline.core.linearised_posterior import SpreadEstimate
from mining_pipeline.core.reference_doi import TRADE_OFF_FITS, trade_off_at_target
from mining_pipeline.core.sensitivity_doi import sensitivity_doi_index

from .depth_of_investigation import DoiGeometry, reference_pair
from .forward_mesh import ForwardMesh
from .quality import (
    DC_FIT_COLUMNS,
    IP_FIT_COLUMNS,
    _ip_standard_deviation,
    dc_standard_deviation,
)
from .resources import admit_sensitivities
from .simulations import simulation_classes
from .solvers import FitResult, posterior, solve


@dataclass(frozen=True)
class ElectricalModels:
    dc: FitResult
    ip: FitResult
    sparse_ip: FitResult | None
    dc_doi: np.ndarray
    ip_doi: np.ndarray
    doi_metadata: dict[str, Any]
    dc_uncertainty: np.ndarray
    ip_uncertainty: np.ndarray
    #: The DC noise floor in ohm (``quality.dc_standard_deviation``): one number for the
    #: readings of one line, each line's own by line id for a joint model's.
    dc_floor: float | dict[str, float]
    ensemble_fields: dict[str, np.ndarray] | None = None
    ensemble_metadata: dict | None = None
    resources: dict = field(default_factory=dict)
    dc_sensitivity_doi: np.ndarray | None = None
    ip_sensitivity_doi: np.ndarray | None = None
    sensitivity_doi_metadata: dict[str, Any] = field(default_factory=dict)
    #: The base fits' linearised posteriors (``solvers.posterior``) where the settings ask for
    #: them: natural log conductivity and chargeability in V/V.
    dc_posterior: SpreadEstimate | None = None
    ip_posterior: SpreadEstimate | None = None

    def judged_doi(self, quantity: str) -> tuple[np.ndarray, str | None]:
        """The DOI ``quantity`` (``dc`` or ``ip``) is judged against, and which one it is.

        A usable reference pair is the stricter test of the model's own regularisation and
        wins; the sensitivity DOI stands in wherever there is none.
        """

        pair = self.dc_doi if quantity == "dc" else self.ip_doi
        if self.doi_metadata.get(quantity, {}).get("usable"):
            return pair, "reference_pair"
        sensitivity = self.dc_sensitivity_doi if quantity == "dc" else self.ip_sensitivity_doi
        record = self.sensitivity_doi_metadata.get(quantity, {})
        if sensitivity is not None and record.get("status") == "ESTIMATED":
            return sensitivity, "sensitivity"
        return pair, None


@dataclass(frozen=True)
class _Chargeability:
    """One chargeability fit on a fixed conductivity with its depths of investigation: the
    reference-pair index and its record (``doi``, ``doi_metadata``), the sensitivity index and
    its record, and each reading's uncertainty."""

    ip: FitResult
    sparse_ip: FitResult | None
    doi: np.ndarray
    doi_metadata: dict[str, Any]
    uncertainty: np.ndarray
    sensitivity_doi: np.ndarray | None
    sensitivity_metadata: dict[str, Any]
    posterior: SpreadEstimate | None = None


def _reference_pair(run, first, second):
    """The two reference fits, each converged at the trade-off that puts it at the target misfit.

    The first fit cools its trade-off to the target misfit and is converged at the trade-off
    that puts it there (``solvers.solve`` does both; a fit it could not land is searched for
    here). The second fit starts from that model and trade-off and is moved the same way
    (``core/reference_doi.py`` explains why). Where the first fit's target lies past the corner
    of its settled fits' L-curve, both are fitted at the corner. Returns the two fits
    and the record of how each trade-off was found. ``run(value, stage, **options)`` runs one
    fit.
    """

    (first_stage, first_value), (second_stage, second_value) = first, second
    cooled = run(first_value, first_stage + "_cooled")
    target = cooled.metadata["target_phi_d"]

    def at_target(value, stage, beta, initial):
        steps = iter(range(1, TRADE_OFF_FITS + 1))

        def converge(trial, model):
            fit = run(value, f"{stage}_trade_off_{next(steps)}", beta=trial, initial=model)
            settled = not fit.metadata.get("iteration_limit_reached", False)
            return fit, fit.metadata["phi_d"], fit.model, settled

        return trade_off_at_target(converge, beta, initial, target_phi=target)

    landed = cooled.metadata.get("trade_off", {})
    if landed.get("rule") == "l_curve_corner":
        # The target lies past the corner of the settled fits' L-curve, so a search for it would
        # only shrink the trade-off until the model fits the noise. Both fits are kept at the
        # corner, so the pair still differs only by its reference model.
        first_beta = second_beta = landed["beta"]
        first_fit = cooled
        first_search = {"reached": False, "fits": landed["fits"]}
        second_fit = run(second_value, second_stage, beta=first_beta, initial=cooled.model)
        second_search = {"reached": False, "fits": []}
    else:
        if landed.get("rule") == "landed_at_target":
            # The solver has already converged this fit at the trade-off that puts it at the
            # target.
            first_beta, first_fit = landed["beta"], cooled
            first_search = {"reached": landed["reached"], "fits": landed["fits"]}
        else:
            first_beta, first_fit, first_search = at_target(
                first_value, first_stage, cooled.metadata["beta"], cooled.model
            )
            first_fit = first_fit if first_fit is not None else cooled
        second_beta, second_fit, second_search = at_target(
            second_value, second_stage, first_beta, first_fit.model
        )
        if second_fit is None:
            second_fit = run(second_value, second_stage, beta=first_beta, initial=first_fit.model)
    return (
        first_fit,
        second_fit,
        {
            "cooled": {key: cooled.metadata.get(key) for key in ("status", "beta", "iterations")},
            "reached": bool(first_search["reached"] and second_search["reached"]),
            "first": {"beta": first_beta, **first_search},
            "second": {"beta": second_beta, **second_search},
            **({"rule": "l_curve_corner"} if landed.get("rule") == "l_curve_corner" else {}),
        },
    )


def _close_sensitivities(reference):
    simulation = reference()
    if simulation is not None:
        simulation.close_sensitivities()


def solve_chargeability(
    mesh,
    active,
    fitted: ElectricalModels,
    ip_survey,
    ip_frame,
    settings,
    *,
    checkpoint_dir=None,
    doi_geometry: DoiGeometry | None = None,
    forward: ForwardMesh | None = None,
) -> ElectricalModels:
    """``fitted`` with its chargeability replaced by that of ``ip_frame``'s readings, fitted on
    ``fitted``'s conductivity with its own depths of investigation, as ``solve_models`` fits its
    own readings. A model whose lines measured chargeability over different decay windows fits
    each window's readings this way, on the one conductivity all its lines were fitted to, since
    readings of two windows are two quantities and one fit would mix them. The DC fit, its DOI
    and its record stay ``fitted``'s; an ensemble is not carried over."""

    from .checkpoints import fingerprint

    resolved, storage = admit_sensitivities(
        mesh,
        active,
        ip_survey,
        ip_survey,
        settings,
        solved_on=None if forward is None else forward.mesh,
    )
    _dc_cls, ip_cls, bounded, solver = _simulators(mesh, resolved)
    ip_frame = fitted_readings(ip_frame, IP_FIT_COLUMNS)
    key = (
        fingerprint(
            resolved,
            [
                *_mesh_identity(mesh, active, forward),
                *survey_identity(ip_survey),
                np.asarray(fitted.dc.model, float),
                *_schedule_identity(mesh, resolved, solver),
            ],
            (ip_frame,),
        )
        if checkpoint_dir is not None
        else ""
    )
    with ExitStack() as resources:
        charge = _fit_chargeability(
            mesh,
            active,
            ip_survey,
            ip_frame,
            resolved,
            fitted.dc,
            ip_cls=ip_cls,
            solver=solver,
            bounded=bounded,
            resources=resources,
            checkpoint_dir=checkpoint_dir,
            key=key,
            doi_geometry=doi_geometry or DoiGeometry.whole(mesh, active),
            forward=forward,
        )
    return replace(
        fitted,
        ip=charge.ip,
        sparse_ip=charge.sparse_ip,
        ip_doi=charge.doi,
        doi_metadata={**fitted.doi_metadata, "ip": charge.doi_metadata},
        ip_uncertainty=charge.uncertainty,
        ip_sensitivity_doi=charge.sensitivity_doi,
        sensitivity_doi_metadata={
            **fitted.sensitivity_doi_metadata,
            "ip": charge.sensitivity_metadata,
        },
        ip_posterior=charge.posterior,
        ensemble_fields=None,
        ensemble_metadata=None,
        resources=storage,
    )


def solve_models(
    mesh,
    active,
    survey,
    ip_survey,
    frame,
    ip_frame,
    settings,
    background_rho,
    *,
    checkpoint_dir=None,
    doi_geometry: DoiGeometry | None = None,
    forward: ForwardMesh | None = None,
):
    """DC conductivity, then IP chargeability, each with its depths of investigation.

    ``doi_geometry`` says where the DOIs are read: the assessed core that sets the sensitivity
    DOI's scale, depth below the surface and the cells beneath the survey. Without it every
    active cell counts and depth is measured from the top of the active mesh.

    The model lives on ``mesh``'s active cells. The potential is solved on ``forward``, a
    refinement of ``mesh``, where there is one (the surveys are then draped on it), else on
    ``mesh`` itself.
    """

    resolved_settings, storage = admit_sensitivities(
        mesh,
        active,
        survey,
        ip_survey,
        settings,
        solved_on=None if forward is None else forward.mesh,
    )
    with ExitStack() as resources:
        fitted = _solve_models(
            mesh,
            active,
            survey,
            ip_survey,
            frame,
            ip_frame,
            resolved_settings,
            background_rho,
            checkpoint_dir=checkpoint_dir,
            resources=resources,
            requested_settings=settings,
            storage=storage,
            doi_geometry=doi_geometry,
            forward=forward,
        )
    return replace(fitted, resources=storage)


def _mesh_identity(mesh, active, forward: ForwardMesh | None) -> list[np.ndarray]:
    """The arrays a fit's checkpoint is keyed on for its meshes: the model's, and the forward
    mesh's where the potential is solved on one."""

    return [
        mesh.cell_centers,
        mesh.h_gridded,
        active,
        *(forward.identity() if forward is not None else []),
    ]


def _schedule_identity(mesh, settings, solver) -> list[np.ndarray]:
    """The number of workers a run's ensemble members are solved on, where that has not been
    shown to leave a fit's numbers as they are.

    A member solved in a worker runs on one thread, one solved in the calling process on the
    process's whole thread pool (``parallel_fits.solve_side_by_side``). For a 2.5-D line solved
    by SuperLU, which factorises on one thread, a production line's base fits and its eight
    members were the same bit for bit either way, and its base fits on a pool of one thread
    and of 24 (Nudengiin Khar line 10, 17 December 2026; ``tests/test_ip_fit_identity.py``),
    so the count keys none of its fits. A fit factorised by Pardiso, or on a 3-D mesh, keeps
    the count in its key until the same is shown for it."""

    from pymatsolver import SolverLU

    if mesh.dim == 2 and solver is SolverLU:
        return []
    return [np.array([settings.ensemble_workers])]


def fitted_readings(frame, columns):
    """``frame`` as a fit reads it: those of ``columns`` it holds, in its rows' order, without
    the rows' labels or the table's recorded attributes (where it was read from, its
    provenance).

    A fit is handed this table and its checkpoint is keyed on it, so what keys a fit is what the
    fit reads of its readings: the readings' values and uncertainties
    (``quality.DC_FIT_COLUMNS``, ``quality.IP_FIT_COLUMNS``). Where the electrodes stand is read
    from the survey (``survey_identity``). A note, a reading's source file or a column only QC
    reads then never makes a fit be computed again."""

    kept = frame.loc[:, [name for name in columns if name in frame.columns]]
    kept = kept.reset_index(drop=True)
    kept.attrs = {}
    return kept


def survey_identity(survey) -> list[np.ndarray]:
    """What a simulation reads of ``survey``, in its order, as arrays a checkpoint key holds: the
    survey's kind and geometry, each source's kind, current and electrodes, and each of its
    receivers' kind, measured quantity and electrodes. Two surveys key alike where they place
    the same electrodes for the same quantities, whatever table they were built from."""

    def kind(item, *details) -> np.ndarray:
        name = f"{type(item).__module__}.{type(item).__qualname__}"
        return np.frombuffer("|".join(map(str, (name, *details))).encode(), dtype=np.uint8)

    identity = [kind(survey, getattr(survey, "survey_geometry", None))]
    for source in survey.source_list:
        identity += [
            kind(source),
            np.asarray(source.current, dtype=float),
            np.asarray(source.location, dtype=float),
        ]
        for receiver in source.receiver_list:
            identity += [
                kind(
                    receiver,
                    receiver.data_type,
                    getattr(receiver, "orientation", None),
                    getattr(receiver, "projField", None),
                ),
                np.asarray(receiver.locations, dtype=float),
            ]
    return identity


def _onto_solved(mesh, active, forward: ForwardMesh | None, value: float):
    """The mesh the potential is solved on and the map from the model's active cells onto
    every cell of it, ``value`` outside the model's ground."""

    from simpeg import maps

    if forward is None:
        return mesh, maps.InjectActiveCells(mesh, active, value)
    return forward.mesh, forward.inject(value)


def _solve_models(
    mesh,
    active,
    survey,
    ip_survey,
    frame,
    ip_frame,
    settings,
    background_rho,
    *,
    checkpoint_dir,
    resources,
    requested_settings,
    storage,
    doi_geometry,
    forward,
):
    from simpeg import data, maps

    from .checkpoints import cached_fit, cached_spread, fingerprint

    doi_geometry = doi_geometry or DoiGeometry.whole(mesh, active)
    frame = fitted_readings(frame, DC_FIT_COLUMNS)
    ip_frame = fitted_readings(ip_frame, IP_FIT_COLUMNS)
    dc_cls, ip_cls, bounded, solver = _simulators(mesh, settings)
    key = (
        fingerprint(
            settings,
            [
                *_mesh_identity(mesh, active, forward),
                *survey_identity(survey),
                *survey_identity(ip_survey),
                np.array([background_rho]),
                *_schedule_identity(mesh, settings, solver),
            ],
            (frame, ip_frame),
        )
        if checkpoint_dir is not None
        else ""
    )

    count = int(active.sum())
    solved, sigma_map = _onto_solved(mesh, active, forward, 1e-8)
    sim = dc_cls(
        solved,
        survey=survey,
        sigmaMap=sigma_map * maps.ExpMap(nP=count),
        storeJ=True,
        solver=solver,
        **bounded,
    )
    if bounded:
        resources.callback(_close_sensitivities, weakref.ref(sim))
    dc_std, floor = dc_standard_deviation(frame, settings)
    dc_std = dc_std * settings.uncertainty_scale
    dc_data = data.Data(survey, dobs=frame["r_ohm"].to_numpy(float), standard_deviation=dc_std)

    # The reference pairs run without sensitivity weighting (``reference=True``): the weighting
    # scales each cell's regularisation, and with it the reference model's pull, by the cell's
    # sensitivity, so the reference would be as weak as the data where the data are blind and
    # the pair would not fall back to its references there. Oldenburg & Li's index needs a
    # reference term that holds everywhere.
    def run_dc(rho, stage, *, reference=False, beta=None, initial=None, sim=sim, dc_data=dc_data):
        return cached_fit(
            checkpoint_dir,
            key,
            stage,
            sizes={"model": count, "sensitivity": count, "predicted": len(dc_data.dobs)},
            compute=lambda: solve(
                sim,
                dc_data,
                mesh,
                active,
                np.full(count, np.log(1 / rho)),
                settings,
                kind="dc",
                initial=initial,
                sensitivity_weighting=not reference,
                beta=beta,
            ),
        )

    volumes = mesh.cell_volumes[active]

    def sensitivity_doi(result, kind):
        return sensitivity_doi_index(
            result.sensitivity,
            volumes,
            mode=settings.doi_sensitivity_mode,
            cutoff=settings.doi_sensitivity_cutoff,
            threshold=settings.doi_threshold,
            population=doi_geometry.of(kind).core,
        )

    def doi_pair(low, high, low_ref, high_ref, kind, trade_off):
        return reference_pair(
            low,
            high,
            low_ref,
            high_ref,
            quantity="log_conductivity" if kind == "dc" else "chargeability",
            trade_off=trade_off,
            geometry=doi_geometry.of(kind),
            centres=mesh.cell_centers[active],
            widths=mesh.h_gridded[active],
            threshold=settings.doi_threshold,
        )

    dc_result = run_dc(background_rho, "dc")
    dc_posterior = (
        cached_spread(
            checkpoint_dir,
            key,
            "dc",
            settings,
            partial(
                posterior,
                sim,
                dc_data,
                mesh,
                active,
                np.full(count, np.log(1 / background_rho)),
                settings,
                dc_result,
                kind="dc",
                population=doi_geometry.of("dc").core,
            ),
            cells=count,
        )
        if settings.posterior_sd
        else None
    )
    dc_sensitivity_doi, dc_sensitivity_record = sensitivity_doi(dc_result, "dc")
    sensitivity_records = {"dc": dc_sensitivity_record}
    dc_doi = np.full(count, np.nan)
    doi_meta: dict[str, Any] = {"dc": {"usable": False, "method": "not computed"}}
    if settings.reference_pair_requested:
        factor = settings.doi_reference_factor
        low_ref, high_ref = np.log(1 / (background_rho * factor)), np.log(factor / background_rho)
        low, high, trade_off = _reference_pair(
            partial(run_dc, reference=True),
            ("dc_reference_low", background_rho * factor),
            ("dc_reference_high", background_rho / factor),
        )
        dc_doi, doi_meta["dc"] = doi_pair(low, high, low_ref, high_ref, "dc", trade_off)
        del low, high
    if bounded:
        sim.close_sensitivities()
    del run_dc, sim, dc_data
    # SimPEG inversion cycles retain the DC Jacobian and native factorization.
    # Release completed DC graphs before IP allocates its own solver state.
    gc.collect()

    charge = _fit_chargeability(
        mesh,
        active,
        ip_survey,
        ip_frame,
        settings,
        dc_result,
        ip_cls=ip_cls,
        solver=solver,
        bounded=bounded,
        resources=resources,
        checkpoint_dir=checkpoint_dir,
        key=key,
        doi_geometry=doi_geometry,
        forward=forward,
    )
    result = ElectricalModels(
        dc_result,
        charge.ip,
        charge.sparse_ip,
        dc_doi,
        charge.doi,
        {**doi_meta, "ip": charge.doi_metadata},
        dc_std,
        charge.uncertainty,
        floor,
        resources=storage,
        dc_sensitivity_doi=dc_sensitivity_doi,
        ip_sensitivity_doi=charge.sensitivity_doi,
        sensitivity_doi_metadata={**sensitivity_records, "ip": charge.sensitivity_metadata},
        dc_posterior=dc_posterior,
        ip_posterior=charge.posterior,
    )
    # Without chargeability readings there is no IP fit for an ensemble to perturb.
    if settings.sensitivity_ensemble and len(ip_frame):
        from .ensemble import run

        fields, metadata = run(
            mesh,
            active,
            survey,
            ip_survey,
            frame,
            ip_frame,
            requested_settings,
            background_rho,
            baseline=result,
            checkpoint_dir=checkpoint_dir,
            doi_geometry=doi_geometry,
            forward=forward,
        )
        result = replace(result, ensemble_fields=fields, ensemble_metadata=metadata)
    return result


def _simulators(mesh, settings):
    """The DC and IP simulation classes for the settings' sensitivity storage, the keyword
    arguments a bounded storage needs, and the linear solver."""

    from .linear_solver import select_solver

    mode = getattr(settings, "sensitivity_mode", "dense")
    dc_cls, ip_cls = (
        simulation_classes(mesh.dim)
        if mode == "dense"
        else simulation_classes(mesh.dim, sensitivity_mode=mode)
    )
    bounded = (
        {
            "sensitivity_batch_rows": settings.sensitivity_batch_rows,
            "sensitivity_directory": settings.sensitivity_directory,
        }
        if mode == "bounded"
        else {}
    )
    return dc_cls, ip_cls, bounded, select_solver(settings.linear_solver, dimension=mesh.dim)


def _fit_chargeability(
    mesh,
    active,
    ip_survey,
    ip_frame,
    settings,
    dc_result: FitResult,
    *,
    ip_cls,
    solver,
    bounded,
    resources,
    checkpoint_dir,
    key: str,
    doi_geometry: DoiGeometry,
    forward: ForwardMesh | None = None,
) -> _Chargeability:
    """The chargeability of ``ip_frame``'s readings on ``dc_result``'s fixed conductivity, with
    its sensitivity DOI and, where requested, its reference-pair DOI."""

    from simpeg import data

    from .checkpoints import cached_fit, cached_spread

    count = int(active.sum())
    volumes = mesh.cell_volumes[active]
    solved, sigma_map = _onto_solved(mesh, active, forward, 1e-8)
    eta_obs = ip_frame["m_mv_v"].to_numpy(float) / 1000.0
    eta_std = _ip_standard_deviation(ip_frame, eta_obs, settings)
    eta_std = eta_std * settings.uncertainty_scale
    not_computed = {"usable": False, "method": "not computed"}
    if not len(eta_obs):
        absent = FitResult(
            np.full(count, np.nan),
            np.zeros(0),
            np.full(count, np.nan),
            {
                "status": "INPUT_ABSENT",
                "normalised_rms": float("nan"),
                "iterations": 0,
                "phi_d": float("nan"),
                "target_phi_d": 0,
                "history": {},
                "bounds": [0.0, settings.eta_upper],
                "reference_min": float("nan"),
            },
        )
        return _Chargeability(
            absent,
            None,
            np.full(count, np.nan),
            not_computed,
            eta_std,
            None,
            {"status": "NOT_ESTIMATED", "reason": "no IP readings"},
        )
    background = float(np.clip(np.median(eta_obs), 1e-4, settings.eta_upper / 2))
    simulation = ip_cls(
        solved,
        survey=ip_survey,
        sigma=sigma_map * np.exp(dc_result.model),
        etaMap=_onto_solved(mesh, active, forward, 0.0)[1],
        storeJ=True,
        solver=solver,
        **bounded,
    )
    if bounded:
        resources.callback(_close_sensitivities, weakref.ref(simulation))
    ip_data = data.Data(ip_survey, dobs=eta_obs, standard_deviation=eta_std)

    def run_ip(value, stage, *, sparse=False, initial=None, reference=False, beta=None):
        return cached_fit(
            checkpoint_dir,
            key,
            stage,
            sizes={"model": count, "sensitivity": count, "predicted": len(eta_obs)},
            compute=lambda: solve(
                simulation,
                ip_data,
                mesh,
                active,
                np.full(count, value),
                settings,
                kind="ip",
                sparse=sparse,
                initial=initial,
                sensitivity_weighting=not reference,
                beta=beta,
            ),
        )

    ip_result = run_ip(background, "ip")
    ip_posterior = (
        cached_spread(
            checkpoint_dir,
            key,
            "ip",
            settings,
            lambda: posterior(
                simulation,
                ip_data,
                mesh,
                active,
                np.full(count, background),
                settings,
                ip_result,
                kind="ip",
                population=doi_geometry.of("ip").core,
            ),
            cells=count,
        )
        if settings.posterior_sd
        else None
    )
    sensitivity, sensitivity_record = sensitivity_doi_index(
        ip_result.sensitivity,
        volumes,
        mode=settings.doi_sensitivity_mode,
        cutoff=settings.doi_sensitivity_cutoff,
        threshold=settings.doi_threshold,
        population=doi_geometry.of("ip").core,
    )
    sparse_result = (
        run_ip(background, "ip_sparse", sparse=True, initial=ip_result.model)
        if settings.sparse_ip
        else None
    )
    ip_doi, doi_record = np.full(count, np.nan), not_computed
    if settings.reference_pair_requested:
        low_ref = background / settings.doi_ip_reference_factor
        high_ref = min(background * settings.doi_ip_reference_factor, settings.eta_upper * 0.9)
        low, high, trade_off = _reference_pair(
            partial(run_ip, reference=True),
            ("ip_reference_low", low_ref),
            ("ip_reference_high", high_ref),
        )
        ip_doi, doi_record = reference_pair(
            low,
            high,
            low_ref,
            high_ref,
            quantity="chargeability",
            trade_off=trade_off,
            geometry=doi_geometry.of("ip"),
            centres=mesh.cell_centers[active],
            widths=mesh.h_gridded[active],
            threshold=settings.doi_threshold,
        )
        doi_record["conductivity_fit_status"] = dc_result.metadata["status"]
        if dc_result.metadata["status"] != "FIT_TARGET_REACHED":
            ip_doi[:] = np.nan
            doi_record["usable"] = False
            doi_record["reason"] = (
                "Conductivity background did not achieve the configured fit target."
            )
    return _Chargeability(
        ip_result,
        sparse_result,
        ip_doi,
        doi_record,
        eta_std,
        sensitivity,
        sensitivity_record,
        ip_posterior,
    )
