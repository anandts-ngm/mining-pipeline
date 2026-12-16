"""A drill calculation (``drilling.calculate``) from its specification to its results.

The stages run in order: holes, geology, surface, then the targets (``drill_targeting``), the
hold-out tests (``drill_holdout``) with the target model's test against the null and the renewal
of its deposit types where the holes falsify the leading ones (``drill_falsification``), the
designs, which read the hold-out and repeat the test's verdict, the near-miss holes beside
the target holes or in their place, the deposit-body holes through the deposit-hypothesis
bodies that glow and the best exploration holes where none of these gives one
(``drill_tiers``), the holes the specification declares, each scored on the ground it names as
the run's own designs there were (``drill_declared``), the trenches over the target volumes, the near misses, the
glowing deposit-hypothesis bodies and the shared surface anomalies that reach the ground
(``drill_trenches``), the contingent plans over the target holes
and the economic layer (``drill_adaptive``, ``drill_economics``) and the surveys that would
settle the ground that came close (``drill_surveys``), and the sensitivity variants
(``drill_holdout``). A run asks for some of them (``stages``); a run without designs designs
nothing, in its variants either, and a run that asks for any stage after the geology runs the
geology stage too, so no stage reads a geology this run did not make or check. A run of the
``trenches`` stage alone designs the trenches of an earlier run again from the layer it stored
(``drill_trenches.retrench``), without its targets stage. A run given an earlier sealed run as
``previous`` (``reuse``) takes that run's geological models in place of building them, only
where they are the ones this run would build (``drill_ensemble.saved_model``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.engine.workflows.drill_adaptive import adaptive_programme
from mining_pipeline.engine.workflows.drill_backtest import check_backtest
from mining_pipeline.engine.workflows.drill_body_holes import check_body_source
from mining_pipeline.engine.workflows.drill_context import declared_sites
from mining_pipeline.engine.workflows.drill_declared import check_declared, declared_holes
from mining_pipeline.engine.workflows.drill_deposit_link import deposit_type_link
from mining_pipeline.engine.workflows.drill_falsification import rejuvenate, target_model_test
from mining_pipeline.engine.workflows.drill_geophysics import geophysical_members
from mining_pipeline.engine.workflows.drill_holdout import (
    blind_tests,
    check_variants,
    historical_holdout,
    sensitivity_runs,
)
from mining_pipeline.engine.workflows.drill_surveys import survey_options
from mining_pipeline.engine.workflows.drill_targeting import (
    Context,
    build_grid,
    design_programme,
    geology_ensemble,
    prepare_holes,
    satellite_evidence,
    shared_evidence,
    surface_geochemistry,
    target_model,
)
from mining_pipeline.engine.workflows.drill_tiers import hole_tiers
from mining_pipeline.engine.workflows.drill_trenches import retrench, trench_programme
from mining_pipeline.strict_json import write_json

__all__ = ["execute"]


def check_halo_ground(spec: dict[str, Any]) -> None:
    """Refuse a ``targets.halo_ground`` the calculation could not apply, before the hours of
    geology rather than at the targets (``target_sources.HaloGround.read``)."""

    from mining_pipeline.core.interpretation.geophysical_members import physical_floor_reading
    from mining_pipeline.core.interpretation.target_sources import HaloGround

    HaloGround.read(
        spec.get("targets", {}).get("halo_ground"),
        floored=physical_floor_reading(spec.get("geophysics")),
    )


def execute(spec_path: Path, output: Path, *, stages=None, reuse=(), reused_from=None):
    """Run the asked ``stages`` of the specification at ``spec_path`` into ``output``.

    ``reuse`` names the stages whose results an earlier run supplies (only ``geology``: its
    geological models, copied into ``output`` beforehand), and ``reused_from`` that run's sealed
    record, which the geology summary keeps.
    """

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
    if wanted & {"targets", "designs", "holdout"}:
        wanted.add("geology")
    if set(reuse) - {"geology"}:
        raise ValueError(f"only the geology stage is reused from an earlier run, not {reuse}")
    if reuse and "geology" not in wanted:
        raise ValueError("an earlier run supplies the geology, but no stage asked for reads it")
    # The deposit-type link reads two finished runs; one it cannot resolve is refused here,
    # before the hours of geology rather than after them.
    deposit_type_link(ctx)
    check_halo_ground(spec)
    check_body_source(ctx)
    check_backtest(spec)
    if "designs" in wanted:
        from mining_pipeline.core.drilling.hole_tiers import HoleTiers
        from mining_pipeline.core.drilling.survey_design import check_surveys

        check_surveys(spec)
        check_declared(spec.get("designs", {}).get("declared") or [])
        HoleTiers.declared(spec.get("designs", {}).get("tiers"))
    if "sensitivity" in wanted:
        check_variants(ctx)
    build_grid(ctx)
    if wanted & {"designs", "trenches"}:
        # A site terrain that covers none of the grid is refused here, before the hours of
        # geology rather than at the designs.
        declared_sites(ctx)
    holes = prepare_holes(ctx)
    result: dict[str, Any] = {"holes": holes.summary}
    if "trenches" in wanted and "designs" not in wanted:
        if wanted - {"trenches"}:
            raise ValueError(
                "the trenches stage runs alone, on an earlier run's stored layer, or within the "
                "designs stage"
            )
        found = retrench(ctx)
        result["trenches"] = found["programme"].to_dict("records")
        write_json(
            output / "Targeting_Run.json",
            {
                "stages": sorted(wanted),
                "hypothesis": spec.get("hypothesis"),
                "limits": spec.get("limits", []),
                "notes": ctx.notes,
                "trenches": found["trenches"],
            },
        )
        return result
    satellite = None
    if wanted & {"surface", "targets", "designs", "holdout"}:
        satellite = satellite_evidence(ctx)
        if satellite is not None:
            result["satellite"] = satellite["summary"]
    geology = None
    if "geology" in wanted:
        geology = geology_ensemble(ctx, holes, reuse="geology" in reuse, reused_from=reused_from)
        result["geology"] = geology["summary"]
    surface = None
    if wanted & {"surface", "targets", "designs", "holdout"}:
        surface = surface_geochemistry(ctx)
        result["surface"] = surface["summary"]
    if wanted & {"targets", "designs", "holdout"}:
        assert geology is not None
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
            "physical_floor": geophysics["physical_floor"],
            "negative_support": geophysics["negative_support"],
            "cell_states": geophysics["cell_states"],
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
            # A run always proposes holes, each labelled with its tier: the near misses are
            # drilled beside the target holes or in their place, and where neither gives a
            # hole the ground closest to being a target (owner, 24 November 2026); beside any
            # of them, the deposit-hypothesis bodies that glow (owner, 30 November 2026). The
            # base run alone, so the hold-out, the back-test's plan and the variants compare
            # target holes only.
            tiers = hole_tiers(ctx, targets, designs)
            result["hole_tiers"] = tiers["hole_tiers"]
            # A declared hole is scored on the ground it names, which the tiers may have made.
            designs |= declared_holes(ctx, targets, designs, tiers["regions"])
            # The trenches follow the tiers, which hand them the near misses and the glowing
            # deposit-hypothesis bodies; on the base run alone.
            trenches = trench_programme(
                ctx, targets, designs, tiers["near_misses"], tiers["deposit_bodies"]
            )
            result["trenches"] = trenches["programme"].to_dict("records")
            result["trench_record"] = trenches["trenches"]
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
    write_json(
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
            # Only a run that designs (the tiers, the trenches and the surveys it declares)
            # or has a deposit-type link (the economics) records these.
            **{
                key: result[key]
                for key in ("adaptive_programme_economic", "economics", "surveys", "hole_tiers")
                if key in result
            },
            **({"trenches": result["trench_record"]} if "trench_record" in result else {}),
        },
    )
    return result
