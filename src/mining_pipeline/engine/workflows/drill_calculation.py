"""A drill calculation (``drilling.calculate``) from its specification to its results.

The stages run in order: holes, geology, surface, then the targets (``drill_targeting``), the
hold-out tests (``drill_holdout``) with the target model's test against the null and the renewal
of its deposit types where the holes falsify the leading ones (``drill_falsification``), the
designs, which read the hold-out and repeat the test's verdict, with the trenches
beside them (``drill_trenches``), the near-miss or best exploration holes where the target
volumes give no hole (``drill_tiers``), the contingent plans over them and the economic layer
(``drill_adaptive``, ``drill_economics``) and the surveys that would settle the ground that came
close (``drill_surveys``), and the sensitivity variants (``drill_holdout``). A run asks for some
of them (``stages``); a run without designs designs nothing, in its variants either.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.engine.workflows.drill_adaptive import adaptive_programme
from mining_pipeline.engine.workflows.drill_backtest import check_backtest
from mining_pipeline.engine.workflows.drill_deposit_link import deposit_type_link
from mining_pipeline.engine.workflows.drill_falsification import rejuvenate, target_model_test
from mining_pipeline.engine.workflows.drill_holdout import (
    blind_tests,
    check_variants,
    historical_holdout,
    sensitivity_runs,
)
from mining_pipeline.engine.workflows.drill_surveys import survey_options
from mining_pipeline.engine.workflows.drill_targeting import (
    Context,
    _json,
    build_grid,
    design_programme,
    geology_ensemble,
    geophysical_members,
    load_geology,
    prepare_holes,
    satellite_evidence,
    shared_evidence,
    surface_geochemistry,
    target_model,
)
from mining_pipeline.engine.workflows.drill_tiers import hole_tiers

__all__ = ["execute"]


def execute(spec_path: Path, output: Path, *, stages=None, reuse=()):
    from mining_pipeline.core.processing_standard import read_specification

    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    spec = read_specification(spec_path, "drilling.calculate")
    output.mkdir(parents=True, exist_ok=True)
    ctx = Context(
        spec=spec,
        spec_dir=spec_path.parent,
        output=output,
        rng=np.random.default_rng(int(spec.get("seed", 20261012))),
    )
    wanted = set(stages or ("holes", "geology", "surface", "targets", "designs", "holdout"))
    # The deposit-type link reads two finished runs; one it cannot resolve is refused here,
    # before the hours of geology rather than after them.
    deposit_type_link(ctx)
    check_backtest(spec)
    if "designs" in wanted:
        from mining_pipeline.core.drilling.survey_design import check_surveys

        check_surveys(spec)
    if "sensitivity" in wanted:
        check_variants(ctx)
    build_grid(ctx)
    holes = prepare_holes(ctx)
    result: dict[str, Any] = {"holes": holes.summary}
    satellite = None
    if wanted & {"surface", "targets", "designs", "holdout"}:
        satellite = satellite_evidence(ctx)
        if satellite is not None:
            result["satellite"] = satellite["summary"]
    geology = None
    if "geology" in wanted:
        geology = geology_ensemble(ctx, holes, reuse="geology" in reuse)
        result["geology"] = geology["summary"]
    surface = None
    if wanted & {"surface", "targets", "designs", "holdout"}:
        surface = surface_geochemistry(ctx)
        result["surface"] = surface["summary"]
    if wanted & {"targets", "designs", "holdout"}:
        if geology is None:
            geology = load_geology(ctx)
        geophysics = geophysical_members(ctx)
        result["geophysics"] = {
            "ip_lines": geophysics["ip"]["lines"],
            **(
                {"ip_volumes": geophysics["ip"]["volumes"]} if "volumes" in geophysics["ip"] else {}
            ),
            "ip_left_out": geophysics["ip"]["left_out"],
            "ip_members": len(geophysics["ip"]["members"]),
            "magnetic_scopes": geophysics["magnetics"]["scopes"],
            "posterior": geophysics["posterior"],
        }
        assert surface is not None
        shared = shared_evidence(ctx, holes, geology, geophysics, surface, satellite)
        targets = target_model(ctx, holes, shared, rng=ctx.rng)
        result["targets"] = targets["summary"]
        # The hold-out runs before the designs because they read from it how often ground the
        # realisations call target proves mineralised in a hole the model has not seen. It
        # draws from generators of its own, so running it first changes no design's draws.
        historical = blind = None
        if "holdout" in wanted:
            blind = blind_tests(ctx, holes, shared)
            historical = historical_holdout(ctx, holes, shared, out=ctx.stage("07_holdout"))
            tested = target_model_test(ctx, holes, blind, historical)
            # Where the holes falsify every leading deposit type the realisations are drawn
            # again from the next types, and the designs are searched in those.
            renewed = rejuvenate(ctx, holes, shared, targets, tested)
            if renewed is not targets:
                targets = renewed
                result["targets"] = targets["summary"]
            result["holdout"] = {
                "blind": blind["holes"],
                "blind_summary": blind["summary"],
                "historical": historical["summary"],
                "target_model_test": tested["summary"],
            }
        if "designs" in wanted:
            designs = design_programme(
                ctx, holes, targets, holdout=None if historical is None else historical["table"]
            )
            result["designs"] = (
                designs["programme"].to_dict("records") if len(designs["programme"]) else []
            )
            result["trenches"] = designs["trenches"].to_dict("records")
            # A run always proposes holes: where the target volumes give none, the near misses
            # or the ground closest to being a target are drilled, each hole labelled with its
            # tier (owner, 24 November 2026). The base run alone, so the hold-out, the
            # back-test's plan and the variants compare target holes only.
            result.update(hole_tiers(ctx, targets, designs))
            # The contingent plans re-weight the base run's realisations; a sensitivity
            # variant's designs are compared by their programme alone and get none, nor values.
            result.update(adaptive_programme(ctx, targets, designs))
            # Surveys are valued on the base run's realisations, after its holes and plans, and
            # also where it designed no hole: settling such ground is what they are for.
            result.update(survey_options(ctx, targets, geophysics))
        if "sensitivity" in wanted and historical is not None and blind is not None:
            result["sensitivity"] = sensitivity_runs(
                ctx,
                holes,
                {"geology": geology, "holdout": historical, "blind": blind},
                geophysics,
                surface,
                satellite,
                designs="designs" in wanted,
            )
    _json(
        output / "Targeting_Run.json",
        {
            "stages": sorted(wanted),
            "hypothesis": spec.get("hypothesis"),
            "limits": spec.get("limits", []),
            "notes": ctx.notes,
            "targets": result.get("targets", {}).get("regions"),
            "holdout": result.get("holdout", {}).get("historical"),
            "blind": result.get("holdout", {}).get("blind_summary"),
            # What the drilled holes say of the target model, which the designs repeat; null
            # where the run held nothing out.
            "target_model_test": ctx.target_test,
            "rejuvenation": result.get("holdout", {})
            .get("target_model_test", {})
            .get("rejuvenation"),
            "sensitivity": result.get("sensitivity"),
            "adaptive_programme": result.get("adaptive_programme"),
            # Only a run that designs (the tiers, and the surveys it declares) or has a
            # deposit-type link (the economics) records these.
            **{
                key: result[key]
                for key in ("adaptive_programme_economic", "economics", "surveys", "hole_tiers")
                if key in result
            },
        },
    )
    return result
