"""Scalar susceptibility and spherical vector solvers shared by magnetic workflows."""

from __future__ import annotations

import gc
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.values import optional_finite
from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.smoothing import smoothing_lengths
from mining_pipeline.core.magnetics.solver_resources import (
    admit_sensitivity_memory,
    solver_resources,
)
from mining_pipeline.core.trade_off import Settled, smoothest_at_target


def _iterations(settings: CampaignSettings | None, default: int) -> int:
    return int(getattr(settings, "inversion_max_iterations", default) or default)


def _irls_iterations(settings: CampaignSettings | None, default: int) -> int:
    value = getattr(settings, "inversion_irls_iterations", None)
    return default if value is None else int(value)


def _forward_plan(mesh, active, prepared, settings, components: int):
    """Tiles for this fit, when tiling is enabled, and the dense kernel entries they hold."""

    size = getattr(settings, "inversion_tile_size_m", None)
    if not size:
        return None, len(prepared["observed"]) * int(active.sum()) * components
    from mining_pipeline.core.magnetics.inversion_mesh import levels_of
    from mining_pipeline.core.magnetics.tiling import plan_tiles, tile_kernel_entries

    tiles = plan_tiles(
        mesh,
        active,
        prepared["locations"],
        prepared["topography"],
        size_m=float(size),
        buffer_m=float(getattr(settings, "inversion_tile_buffer_m", 100.0)),
        surface_levels=levels_of(mesh, prepared.get("model_cell_m")),
    )
    return tiles, tile_kernel_entries(tiles, components)


def _restore_order(values, order):
    if order is None:
        return values
    restored = np.empty_like(values)
    restored[order] = values
    return restored


def sensitivity_storage(
    observations: int, parameters: int, settings=None, *, kernel_entries: int | None = None
) -> dict:
    """Choose numerical precision from the stable cap, then admit live RAM or disk storage.

    SimPEG holds the dense kernel as float32, ``observations x parameters x 4`` bytes, which for
    a vector inversion is three parameters per cell. Its ``forward_only`` storage computes the
    same products and sensitivity diagonal from the kernel formulas on demand, in float64: each
    iteration costs more, but the dense kernel is not retained. Mesh, regularization, optimizer
    and temporary arrays still require memory and are not bounded by this kernel budget.
    A tiled fit passes ``kernel_entries``, the sum over its tiles.

    The stable cap determines whether auto retains a float32 kernel or evaluates float64
    kernels on demand. Live pressure may move a retained kernel from RAM to disk without
    changing precision; the spherical solver can follow a different iteration path if a
    change in available memory instead changes its numerical representation.
    """
    from mining_pipeline.core.resource_budget import available_memory_bytes, total_memory_bytes

    entries = observations * parameters if kernel_entries is None else int(kernel_entries)
    kernel = entries * np.dtype(np.float32).itemsize
    available = available_memory_bytes()
    configured = getattr(settings, "inversion_sensitivity_memory_gib", None)
    if configured is not None:
        budget, basis = float(configured) * 2**30, "configured sensitivity memory budget"
    else:
        budget, basis = 0.6 * total_memory_bytes(), "60% of the installed physical memory"
    requested = getattr(settings, "inversion_sensitivity_storage", "auto")
    if requested not in {"auto", "ram", "disk", "forward_only"}:
        raise ValueError("unsupported sensitivity storage mode")
    storage = ("ram" if kernel <= budget else "forward_only") if requested == "auto" else requested
    if requested == "ram" and kernel > budget:
        raise ValueError("explicit RAM sensitivity kernel exceeds the configured memory budget")
    storage_record = {
        "sensitivity_storage": storage,
        "sensitivity_storage_requested": requested,
        "sensitivity_dtype": "float64" if storage == "forward_only" else "float32",
        "sensitivity_kernel_bytes": kernel,
        "sensitivity_kernel_gib": kernel / 2**30,
        "sensitivity_memory_budget_gib": budget / 2**30,
        "sensitivity_memory_basis": basis,
        "available_physical_memory_gib": available / 2**30,
        "sensitivity_kernel_exceeds_available_memory": kernel > available,
        "sensitivity_memory_estimate_scope": (
            "Dense float32 sensitivity kernel only; excludes mesh, regularization, "
            "optimizer, temporary arrays and other process memory."
        ),
    }
    admit_sensitivity_memory(storage_record, available=available)
    return storage_record


def _optimizer_options(settings, *, vector: bool):
    options = {
        "maxIterLS": getattr(settings, "inversion_line_search_max_iterations", 12),
        "cg_maxiter": getattr(
            settings,
            "inversion_vector_cg_max_iterations"
            if vector
            else "inversion_scalar_cg_max_iterations",
            15 if vector else 30,
        ),
        "cg_rtol": getattr(settings, "inversion_cg_relative_tolerance", 1e-3),
    }
    for name, setting in (
        ("tolG", "inversion_gradient_tolerance"),
        ("tolF", "inversion_function_tolerance"),
        ("tolX", "inversion_step_tolerance"),
    ):
        value = getattr(settings, setting, None)
        if value is not None:
            options[name] = value
    return options


def _data_misfit(simulation, observed, settings):
    """The fit's data misfit: least squares, or Huber at ``inversion_huber_threshold`` standard
    deviations (the DC/IP fits' ``HuberDataMisfit``), as ``inversion_data_loss`` says."""

    from simpeg import data_misfit

    if getattr(settings, "inversion_data_loss", "l2") == "huber":
        from mining_pipeline.core.ip.misfit import HuberDataMisfit

        return HuberDataMisfit(
            simulation=simulation,
            data=observed,
            threshold=float(getattr(settings, "inversion_huber_threshold", 1.5)),
        )
    return data_misfit.L2DataMisfit(simulation=simulation, data=observed)


def _survey(prepared):
    from simpeg import data
    from simpeg.potential_fields import magnetics

    receiver = magnetics.receivers.Point(prepared["locations"], components=["tmi"])
    source = magnetics.sources.UniformBackgroundField(
        receiver_list=[receiver],
        amplitude=prepared["amplitude"],
        inclination=prepared["inclination"],
        declination=prepared["declination"],
    )
    survey = magnetics.survey.Survey(source)
    observed = data.Data(
        survey,
        dobs=prepared["observed"],
        standard_deviation=prepared["uncertainty"],
    )
    return survey, observed


def _scalar_inversion(
    mesh,
    active,
    prepared,
    *,
    diagnostics: dict | None = None,
    settings=None,
    reference_model: np.ndarray | None = None,
    initial_model: np.ndarray | None = None,
    norms: Sequence[float] = (1.0, 1.0, 1.0, 1.0),
    irls_iterations: int | None = None,
    max_iterations: int | None = None,
    lower=0.0,
    upper=1.0,
    sensitivity_weighting: bool = True,
    beta: float | None = None,
    on_fitted: Callable[[Any, np.ndarray], None] | None = None,
):
    tiles, entries = _forward_plan(mesh, active, prepared, settings, 1)
    storage = sensitivity_storage(
        len(prepared["observed"]), int(active.sum()), settings, kernel_entries=entries
    )
    storage["tiles"] = len(tiles) if tiles else 0
    with solver_resources(storage, settings) as resources:
        result = _scalar_fit(
            mesh,
            active,
            prepared,
            tiles=tiles,
            resources=resources,
            diagnostics=diagnostics,
            settings=settings,
            reference_model=reference_model,
            initial_model=initial_model,
            norms=norms,
            irls_iterations=irls_iterations,
            max_iterations=max_iterations,
            lower=lower,
            upper=upper,
            sensitivity_weighting=sensitivity_weighting,
            beta=beta,
            on_fitted=on_fitted,
        )
    if diagnostics is not None:
        diagnostics.update(storage)
    return result


def _scalar_fit(
    mesh,
    active,
    prepared,
    *,
    tiles=None,
    resources,
    diagnostics,
    settings,
    reference_model,
    initial_model,
    norms,
    irls_iterations,
    max_iterations,
    lower,
    upper,
    sensitivity_weighting=True,
    beta=None,
    on_fitted=None,
):
    """Scalar susceptibility inversion.

    ``norms`` of 1 (default) give the focused production model; ``norms`` of 2 with
    ``irls_iterations=0`` give a smooth model cooled to the target misfit, which is what the
    depth-of-investigation pair needs. ``lower`` and ``upper`` may be per-cell arrays from
    petrophysical constraints. ``sensitivity_weighting`` scales the regularisation by each
    cell's sensitivity, so the model can place sources at depth; the depth-of-investigation
    pair runs without it. ``beta`` fixes the trade-off instead of cooling it to the target
    misfit, and the fit runs until its objective settles. ``on_fitted(problem, model)`` is
    called with the kept fit's SimPEG problem while its kernel is still held, for what needs
    the Hessian the fit minimised (``core/linearised_posterior.py``).
    """

    from simpeg import (
        directives,
        inverse_problem,
        inversion,
        maps,
        optimization,
        regularization,
    )

    # SimPEG's problem/directive cycles can otherwise retain the previous scope's dense kernel.
    from mining_pipeline.core.inversion_directives import (
        CoolingPath,
        ObjectiveSettled,
        TargetMisfitIRLS,
        stop_reason,
    )
    from mining_pipeline.core.simpeg_runtime import (
        cache_constant_derivatives,
        without_evaluation_gc,
    )

    gc.collect()
    count = int(active.sum())
    storage = resources.storage
    mapping = maps.IdentityMap(nP=count)
    order = None
    if tiles:
        from mining_pipeline.core.magnetics.tiling import tiled_simulation

        simulation, observed, order = tiled_simulation(
            tiles, prepared, kind="scalar", parameters=resources.parameters, global_map=mapping
        )
        for local in simulation.simulations:
            resources.track(local)
    else:
        from mining_pipeline.core.magnetics.pooled_operator import tmi_simulation

        survey, observed = _survey(prepared)
        simulation = resources.track(
            tmi_simulation(
                "scalar",
                {
                    "survey": survey,
                    "mesh": mesh,
                    "chiMap": mapping,
                    "active_cells": active,
                    "engine": "choclo",
                    **resources.parameters,
                },
                prepared.get("pooled_readings"),
            )
        )
    misfit = _data_misfit(simulation, observed, settings)
    lengths = smoothing_lengths(settings, mesh, prepared)
    irls = _irls_iterations(settings, 2) if irls_iterations is None else int(irls_iterations)
    iterations = max_iterations or _iterations(settings, 8)

    def fit_at(trade_off, start, *, budget=iterations) -> _Run:
        regularizer = cache_constant_derivatives(
            regularization.Sparse(
                mesh,
                active_cells=active,
                mapping=mapping,
                reference_model=np.zeros(count)
                if reference_model is None
                else np.asarray(reference_model),
                norms=list(norms),
                **lengths,
            )
        )
        optimizer = optimization.ProjectedGNCG(
            maxIter=budget,
            lower=lower,
            upper=upper,
            **_optimizer_options(settings, vector=False),
        )
        problem = inverse_problem.BaseInvProblem(
            misfit,
            regularizer,
            optimizer,
            **({"beta": float(trade_off)} if trade_off is not None else {}),
        )
        path = None
        if trade_off is not None:
            # A bounded magnetic fit at a fixed trade-off creeps: the Skarn MAG_B01
            # zero-reference fit's misfit fell from NRMS 1.00 to 0.76 over 116 iterations by
            # changes of about 0.25 % each, which a 1 % test stops at once.
            schedule = [ObjectiveSettled(misfit_change=1e-3)]
        elif irls > 0:
            schedule = [TargetMisfitIRLS(max_irls_iterations=irls, f_min_change=1e-3)]
        else:
            # Smooth: cool beta until the target misfit is first met; the fit kept is then
            # converged at the trade-off that puts it there (``_landed``).
            path = CoolingPath()
            schedule = [
                path,
                directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
                directives.TargetMisfit(chifact=1.0),
            ]
        history = directives.SaveOutputEveryIteration(on_disk=False)
        runner = inversion.BaseInversion(
            problem,
            directiveList=[
                *([directives.UpdateSensitivityWeights()] if sensitivity_weighting else []),
                *(
                    [directives.BetaEstimate_ByEig(beta0_ratio=2.0, random_seed=0)]
                    if trade_off is None
                    else []
                ),
                *schedule,
                directives.UpdatePreconditioner(),
                history,
            ],
        )
        with without_evaluation_gc():
            fitted = runner.run(start)
        return _Run(fitted, optimizer, problem, schedule, history, path)

    start = np.full(count, 1e-4) if initial_model is None else np.asarray(initial_model, float)
    run = fit_at(beta, start)
    run, trade_off = _landed(
        partial(fit_at, budget=max(50, 2 * iterations)),
        run,
        float(observed.nD),
        start=start,
        reference_misfit=lambda: float(
            misfit(np.zeros(count) if reference_model is None else np.asarray(reference_model))
        ),
        fixed=beta is not None,
        sparse=irls > 0,
    )
    model, optimizer, problem, schedule = run.model, run.optimizer, run.problem, run.schedule
    predicted = _restore_order(simulation.dpred(model), order)
    sensitivity = _weighted_sensitivity(simulation, model, misfit)
    if on_fitted is not None:
        on_fitted(problem, model)
    if diagnostics is not None:
        diagnostics.update(_optimizer_diagnostics(optimizer, problem))
        diagnostics.update(stop_reason(optimizer, schedule))
        diagnostics.update(storage)
        diagnostics["norms"] = [float(value) for value in norms]
        diagnostics["bounds_si"] = _bounds_record(lower, upper)
        diagnostics["data_loss"] = getattr(settings, "inversion_data_loss", "l2")
        diagnostics["trade_off"] = trade_off
        diagnostics["history"] = run.history_record()
    return model, predicted, sensitivity


@dataclass
class _Run:
    """One run of a fit: its model and what its record is read from. ``path`` is the cooling
    path of a fit that halved its trade-off towards the target."""

    model: np.ndarray
    optimizer: Any
    problem: Any
    schedule: list
    history: Any
    path: Any = None

    def history_record(self) -> dict[str, list[float]]:
        """Per-iteration trade-off, data misfit and model norm of this run."""

        return _history(self.history)


def _landed(
    fit_at, run: _Run, target: float, *, start, reference_misfit, fixed=False, sparse=False
) -> tuple[_Run, dict]:
    """``run`` and the record of how its trade-off was chosen, with a smooth fit that has
    cooled replaced by the fit chosen among fits settled at fixed trade-offs, searched from the
    smooth side (``core/trade_off.py``): from the cooling's first trade-off and the model the
    fit started from (``start``), the smoothest settled fit at the target, or the corner of the
    settled fits' L-curve where the target lies past it.

    A cooling fit stops at the first iterate under the target, one step into a trade-off it has
    not settled at: the six Nudengiin Khar area models of 12 November 2026 ended between 0.71
    and 0.99 of their target, five of the twelve below the misfit floor. ``fit_at(trade_off,
    start)`` converges one fit. A fit at a fixed trade-off and a sparse fit stand as they are,
    and so does one whose reference model already fits the readings (``reference_misfit()`` is
    its misfit): however large the trade-off, that fit stays under its target.
    """

    if fixed or sparse:
        return run, {"rule": "fixed" if fixed else "irls"}
    if run.path is None or not run.path.phi_d:
        return run, {"rule": "cooled_to_target"}
    if float(run.problem.phi_d) <= target and reference_misfit() <= target:
        return run, {
            "rule": "cooled_to_target",
            "landing": "the reference model already fits the readings within their "
            "uncertainty, so no trade-off puts the fit at its target",
        }

    def settle(trial: float, begin) -> Settled:
        fitted = fit_at(trial, begin)
        phi_m = fitted.history_record().get("phi_m") or [float(fitted.problem.phi_m)]
        return Settled(
            beta=float(trial),
            phi_d=float(fitted.problem.phi_d),
            phi_m=float(phi_m[-1]),
            settled=int(fitted.optimizer.iter) < int(fitted.optimizer.maxIter),
            fit=fitted,
            model=fitted.model,
        )

    choice = smoothest_at_target(
        settle, float(run.path.beta[0]), np.asarray(start, dtype=float), target
    )
    if choice is None:
        return run, {"rule": "cooled_to_target", "landing": "no converged fit could be judged"}
    chosen, record = choice
    return chosen.fit, {
        **record,
        "cooled_normalised_rms": float(np.sqrt(run.path.phi_d[-1] / target)),
        "cooled": run.path.record(),
    }


def _bounds_record(lower, upper) -> list[float]:
    """The lowest floor and highest ceiling a fit was given; per-cell bounds from petrophysical
    constraints vary between cells."""

    return [float(np.min(lower)), float(np.max(upper))]


def _weighted_sensitivity(simulation, model, misfit, *, components: int = 1) -> np.ndarray:
    """Each cell's Jacobian column norm with every reading divided by its uncertainty.

    These are the weights the misfit and the sensitivity weighting already use, so the diagonal
    comes from the solver's cache rather than from another pass over the kernel. A vector
    model's three Cartesian components are combined per cell.
    """

    diagonal = np.maximum(simulation.getJtJdiag(model, W=misfit.W), 0.0)
    if components > 1:
        diagonal = diagonal.reshape((-1, components), order="F").sum(axis=1)
    return np.sqrt(diagonal)


def _history(directive) -> dict[str, list[float]]:
    """Per-iteration beta, data misfit and model norm, for the convergence sheet."""

    result: dict[str, list[float]] = {}
    for name in ("beta", "phi_d", "phi_m"):
        values = getattr(directive, name, None)
        try:
            result[name] = [float(v) for v in (values or [])]
        except TypeError, ValueError:
            result[name] = []
    return result


def _vector_inversion(
    mesh,
    active,
    prepared,
    *,
    diagnostics: dict | None = None,
    settings=None,
    amplitude_upper=None,
    on_fitted: Callable[[Any, np.ndarray], None] | None = None,
):
    tiles, entries = _forward_plan(mesh, active, prepared, settings, 3)
    storage = sensitivity_storage(
        len(prepared["observed"]), 3 * int(active.sum()), settings, kernel_entries=entries
    )
    storage["tiles"] = len(tiles) if tiles else 0
    with solver_resources(storage, settings) as resources:
        result = _vector_fit(
            mesh,
            active,
            prepared,
            tiles=tiles,
            resources=resources,
            diagnostics=diagnostics,
            settings=settings,
            amplitude_upper=amplitude_upper,
            on_fitted=on_fitted,
        )
    if diagnostics is not None:
        diagnostics.update(storage)
    return result


def _vector_fit(
    mesh,
    active,
    prepared,
    *,
    tiles=None,
    resources,
    diagnostics,
    settings,
    amplitude_upper,
    on_fitted=None,
):
    """Magnetisation vector inversion: a smooth Cartesian fit cooled to the target misfit, then a
    sparse spherical fit started from it when ``inversion_irls_iterations`` allows sparse cycles.

    With no sparse cycles the smooth Cartesian model is the vector model, converged at the
    trade-off that puts it at the target misfit (``_landed``), and the record's
    ``spherical`` entry says that stage did not run (``model_quality.mvi_model_stage`` reads the
    stage that made the model). ``amplitude_upper`` bounds the spherical amplitude, so it needs
    that stage. ``on_fitted(problem, model)`` is called with that smooth Cartesian fit's problem
    when it is the model; a spherical model's posterior is not estimated.
    """

    from simpeg import (
        directives,
        inverse_problem,
        inversion,
        maps,
        optimization,
        regularization,
    )

    from mining_pipeline.core.inversion_directives import (
        CoolingPath,
        ObjectiveSettled,
        stop_reason,
    )
    from mining_pipeline.core.magnetics.pooled_operator import tmi_simulation
    from mining_pipeline.core.simpeg_runtime import (
        cache_constant_derivatives,
        without_evaluation_gc,
    )

    irls = _irls_iterations(settings, 2)
    if irls == 0 and amplitude_upper is not None:
        raise ValueError(
            "an MVI amplitude bound applies to the sparse spherical stage, which does not run "
            "when inversion_irls_iterations is 0"
        )
    gc.collect()
    count = int(active.sum())
    storage = resources.storage
    identity = maps.IdentityMap(nP=3 * count)
    order = None
    if tiles:
        from mining_pipeline.core.magnetics.tiling import tiled_simulation

        simulation, observed, order = tiled_simulation(
            tiles, prepared, kind="vector", parameters=resources.parameters, global_map=identity
        )
        for local in simulation.simulations:
            resources.track(local)
    else:
        survey, observed = _survey(prepared)
        simulation = resources.track(
            tmi_simulation(
                "vector",
                {
                    "survey": survey,
                    "mesh": mesh,
                    "chiMap": identity,
                    "active_cells": active,
                    "engine": "choclo",
                    **resources.parameters,
                },
                prepared.get("pooled_readings"),
            )
        )
    misfit = _data_misfit(simulation, observed, settings)
    lengths = smoothing_lengths(settings, mesh, prepared)
    ceiling = float(getattr(settings, "inversion_mvi_amplitude_upper_si", 10.0))
    wires = maps.Wires(("x", count), ("y", count), ("z", count))
    reg_x = regularization.WeightedLeastSquares(
        mesh,
        active_cells=active,
        mapping=wires.x,  # ty: ignore[unresolved-attribute]
        **lengths,
    )
    reg_y = regularization.WeightedLeastSquares(
        mesh,
        active_cells=active,
        mapping=wires.y,  # ty: ignore[unresolved-attribute]
        **lengths,
    )
    reg_z = regularization.WeightedLeastSquares(
        mesh,
        active_cells=active,
        mapping=wires.z,  # ty: ignore[unresolved-attribute]
        **lengths,
    )
    regularizer = cache_constant_derivatives(reg_x + reg_y + reg_z)
    regularizer.reference_model = np.zeros(3 * count)
    iterations = _iterations(settings, 8)

    def fit_at(trade_off, start, *, budget=iterations) -> _Run:
        optimizer = optimization.ProjectedGNCG(
            maxIter=budget,
            lower=-ceiling,
            upper=ceiling,
            **_optimizer_options(settings, vector=True),
        )
        problem = inverse_problem.BaseInvProblem(
            misfit,
            regularizer,
            optimizer,
            **({"beta": float(trade_off)} if trade_off is not None else {}),
        )
        path = None
        if trade_off is not None:
            schedule = [ObjectiveSettled(misfit_change=1e-3)]
        else:
            path = CoolingPath()
            schedule = [
                path,
                directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
                directives.TargetMisfit(chifact=1.0),
            ]
        history = directives.SaveOutputEveryIteration(on_disk=False)
        runner = inversion.BaseInversion(
            problem,
            directiveList=[
                directives.UpdateSensitivityWeights(),
                *(
                    [directives.BetaEstimate_ByEig(beta0_ratio=10.0, random_seed=0)]
                    if trade_off is None
                    else []
                ),
                *schedule,
                directives.UpdatePreconditioner(),
                history,
            ],
        )
        with without_evaluation_gc():
            fitted = runner.run(start)
        return _Run(fitted, optimizer, problem, schedule, history, path)

    start = np.full(3 * count, 1e-4)
    run = fit_at(None, start)
    trade_off = {"rule": "cooled_to_target"}
    if irls == 0:
        # The smooth Cartesian fit is the model, so its trade-off is chosen among settled fits.
        # Before a sparse spherical stage it is only that stage's starting point and stays as
        # cooled.
        run, trade_off = _landed(
            partial(fit_at, budget=max(50, 2 * iterations)),
            run,
            float(observed.nD),
            start=start,
            reference_misfit=lambda: float(misfit(np.zeros(3 * count))),
        )
    cartesian, optimizer, problem = run.model, run.optimizer, run.problem
    cartesian_diagnostics = {
        **_optimizer_diagnostics(optimizer, problem),
        **stop_reason(optimizer, run.schedule),
        "trade_off": trade_off,
        "history": run.history_record(),
    }
    # Cartesian derivatives share physical units; spherical amplitude and angle derivatives do not.
    sensitivity = _weighted_sensitivity(simulation, cartesian, misfit, components=3)
    if irls == 0:
        vector = cartesian.reshape((count, 3), order="F")
        predicted = _restore_order(simulation.dpred(cartesian), order)
        if on_fitted is not None:
            on_fitted(problem, cartesian)
        spherical_record: dict = {
            "ran": False,
            "reason": "inversion_irls_iterations is 0: the smooth Cartesian fit is the model",
        }
    else:
        vector, predicted, spherical_record = _spherical_fit(
            mesh,
            active,
            simulation,
            misfit,
            cartesian,
            problem.beta,
            tiles=tiles,
            order=order,
            settings=settings,
            lengths=lengths,
            irls=irls,
            ceiling=ceiling,
            amplitude_upper=amplitude_upper,
        )
    if diagnostics is not None:
        diagnostics.update(
            {
                **storage,
                "cartesian": cartesian_diagnostics,
                "spherical": spherical_record,
                "sensitivity_diagonal": simulation.sensitivity_diagonal_metadata,
            }
        )
    return vector, predicted, sensitivity


def _spherical_fit(
    mesh,
    active,
    simulation,
    misfit,
    cartesian,
    beta,
    *,
    tiles,
    order,
    settings,
    lengths,
    irls,
    ceiling,
    amplitude_upper,
):
    """The sparse spherical stage of an MVI fit, started from the smooth Cartesian model at the
    trade-off that model reached; returns the vector model, its prediction and its record."""

    from simpeg import (
        directives,
        inverse_problem,
        inversion,
        maps,
        optimization,
        regularization,
        utils,
    )

    from mining_pipeline.core.inversion_directives import TargetMisfitIRLS, stop_reason
    from mining_pipeline.core.simpeg_runtime import (
        cache_constant_derivatives,
        without_evaluation_gc,
    )

    count = int(active.sum())
    spherical_map = maps.SphericalSystem()
    start = utils.mat_utils.cartesian2spherical(cartesian.reshape((count, 3), order="F")).reshape(
        -1, order="F"
    )
    if tiles:
        simulation.global_map = spherical_map
    else:
        simulation.chiMap = spherical_map
    simulation.model = start
    wires = maps.Wires(("amp", count), ("theta", count), ("phi", count))
    amplitude = regularization.Sparse(
        mesh,
        gradient_type="total",
        active_cells=active,
        mapping=wires.amp,  # ty: ignore[unresolved-attribute]
        norms=[0.0, 1.0, 1.0, 1.0],
        reference_model=np.zeros(3 * count),
        **lengths,
    )
    theta = regularization.Sparse(
        mesh,
        gradient_type="total",
        active_cells=active,
        mapping=wires.theta,  # ty: ignore[unresolved-attribute]
        alpha_s=0.0,
        norms=[0.0, 1.0, 1.0, 1.0],
        **lengths,
    )
    phi = regularization.Sparse(
        mesh,
        gradient_type="total",
        active_cells=active,
        mapping=wires.phi,  # ty: ignore[unresolved-attribute]
        alpha_s=0.0,
        norms=[0.0, 1.0, 1.0, 1.0],
        **lengths,
    )
    theta.units = "radian"
    phi.units = "radian"
    spherical_regularizer = cache_constant_derivatives(amplitude + theta + phi)
    spherical_regularizer.reference_model = np.zeros(3 * count)
    lower = np.kron(
        np.asarray([0.0, -np.inf, -np.inf], dtype=np.float64),
        np.ones(count, dtype=np.float64),
    ).astype(np.float64)
    upper = np.kron(
        np.asarray([ceiling, np.inf, np.inf], dtype=np.float64),
        np.ones(count, dtype=np.float64),
    ).astype(np.float64)
    if amplitude_upper is not None:
        # Only an independently supplied total-magnetisation amplitude bound belongs here.
        upper[:count] = np.minimum(upper[:count], np.asarray(amplitude_upper, dtype=float))
    optimizer = optimization.ProjectedGNCG(
        maxIter=_iterations(settings, 8),
        lower=lower,
        upper=upper,
        **_optimizer_options(settings, vector=True),
        active_set_grad_scale=1e-3,
    )
    optimizer.approxHinv = None
    spherical_problem = inverse_problem.BaseInvProblem(
        misfit, spherical_regularizer, optimizer, beta=beta
    )
    history = directives.SaveOutputEveryIteration(on_disk=False)
    sparse = TargetMisfitIRLS(max_irls_iterations=irls, f_min_change=1e-4)
    runner = inversion.BaseInversion(
        spherical_problem,
        directiveList=[
            directives.SphericalUnitsWeights(
                amplitude=wires.amp,  # ty: ignore[unresolved-attribute]
                angles=[theta, phi],
            ),
            directives.ProjectSphericalBounds(),
            sparse,
            directives.UpdateSensitivityWeights(every_iteration=True),
            directives.UpdatePreconditioner(),
            history,
        ],
    )
    with without_evaluation_gc():
        spherical = runner.run(start)
    predicted = _restore_order(simulation.dpred(spherical), order)
    vector = utils.mat_utils.spherical2cartesian(spherical.reshape((count, 3), order="F")).reshape(
        (count, 3), order="F"
    )
    return (
        vector,
        predicted,
        {
            "ran": True,
            **_optimizer_diagnostics(optimizer, spherical_problem),
            **stop_reason(optimizer, [sparse]),
            "data_loss": getattr(settings, "inversion_data_loss", "l2"),
            "amplitude_bounds_si": [0.0, ceiling],
            "history": _history(history),
        },
    )


def _optimizer_diagnostics(optimizer, problem) -> dict[str, float | int | bool | None]:
    iterations = int(getattr(optimizer, "iter", 0))
    maximum = int(getattr(optimizer, "maxIter", 0))

    function_change = None
    function_tolerance = None
    step_norm = None
    step_tolerance = None
    projected_gradient_norm = None
    try:
        if iterations:
            function_change = optional_finite(abs(optimizer.f - optimizer.f_last))
            function_tolerance = optional_finite(optimizer.tolF * (1.0 + abs(optimizer.f0)))
            step_norm = optional_finite(np.linalg.norm(optimizer.xc - optimizer.x_last))
            step_tolerance = optional_finite(optimizer.tolX * (1.0 + np.linalg.norm(optimizer.x0)))
        projected_gradient_norm = optional_finite(
            np.linalg.norm(optimizer.projection(optimizer.xc - optimizer.g) - optimizer.xc)
        )
    except AttributeError, TypeError, ValueError:
        pass
    function_tolerance_reached = bool(
        function_change is not None
        and function_tolerance is not None
        and function_change <= function_tolerance
    )
    step_tolerance_reached = bool(
        step_norm is not None and step_tolerance is not None and step_norm <= step_tolerance
    )
    gradient_tolerance = optional_finite(getattr(optimizer, "tolG", None))
    gradient_tolerance_reached = bool(
        projected_gradient_norm is not None
        and gradient_tolerance is not None
        and projected_gradient_norm <= gradient_tolerance
    )
    return {
        "cg_max_iterations": int(getattr(optimizer, "cg_maxiter", 0)),
        "cg_relative_tolerance": optional_finite(getattr(optimizer, "cg_rtol", None)),
        "line_search_max_iterations": int(getattr(optimizer, "maxIterLS", 0)),
        "iterations": iterations,
        "maximum_iterations": maximum,
        "iteration_limit_reached": bool(maximum and iterations >= maximum),
        "function_change": function_change,
        "function_tolerance": function_tolerance,
        "function_tolerance_reached": function_tolerance_reached,
        "step_norm": step_norm,
        "step_tolerance": step_tolerance,
        "step_tolerance_reached": step_tolerance_reached,
        "projected_gradient_norm": projected_gradient_norm,
        "gradient_tolerance": gradient_tolerance,
        "gradient_tolerance_reached": gradient_tolerance_reached,
        "optimizer_tolerance_reached": bool(
            function_tolerance_reached and step_tolerance_reached and gradient_tolerance_reached
        ),
        "phi_d": optional_finite(getattr(problem, "phi_d", None)),
        "phi_m": optional_finite(getattr(problem, "phi_m", None)),
        "beta": optional_finite(getattr(problem, "beta", None)),
    }
