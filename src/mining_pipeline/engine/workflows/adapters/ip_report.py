"""``ip.report``: an IP delivery's report rebuilt from its saved numerical results."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    clone_input,
    invocation_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.workflows.operations import OperationPhase
    from mining_pipeline.phases.base import RunContext


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.core.ip import campaign, survey, workflow
    from mining_pipeline.products import ip
    from mining_pipeline.strict_json import load_json

    cfg = ctx.config
    # A report rebuild renders saved numerical results; the numerical checkpoints stay with
    # the delivery that produced them.
    clone_input(operation, operation.path("previous_delivery"), output, exclude=(".ip_cache",))
    support = survey.load_ip_support(output, cfg.data_prefix)
    if support is None:
        raise ValueError("the previous IP delivery holds no located IP line support")
    paths = ip.write_delivery(
        output,
        prefix=cfg.data_prefix,
        project_name=cfg.project.name,
        epsg=cfg.target_epsg,
        support=support,
        sections=workflow.load_ip_inversion(output, cfg.data_prefix),
        **invocation_parameters(operation),
    )
    inventory = campaign.write_run_inventory(output, cfg.data_prefix)
    return {
        "outputs": paths,
        "run_inventory": inventory,
        "fit_status": cast(dict[str, Any], load_json(inventory)).get("fit_status", {}),
        "qualification": "Rebuilt from saved numerical results without re-inversion; fit "
        "status and depth support are those recorded by the original inversion.",
    }


OPERATION = ScientificOperation(
    id="ip.report",
    phase_id="11",
    run=_run,
    input_keys=("previous_delivery",),
    run_folder_inputs=("previous_delivery",),
    # A report rebuild never reads the numerical checkpoints, so they are neither copied nor
    # bound as inputs.
    unbound_children=(("previous_delivery", ".ip_cache"),),
    required_outputs=("*_IP_Run.json",),
)
