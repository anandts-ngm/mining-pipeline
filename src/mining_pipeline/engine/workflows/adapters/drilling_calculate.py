"""``drilling.calculate``: targets and drill designs from the combined evidence of an area."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.adapters._drill_specification import NATIVE_KEYS
from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    clone_input,
    invocation_parameters,
    native_path,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.core.drilling.field_ids import write_field_ids
    from mining_pipeline.engine.workflows import drill_calculation

    params = invocation_parameters(operation)
    declared = sorted({"reuse", "reused_from"} & set(params))
    if declared:
        raise ValueError(
            f"{', '.join(declared)} is not a parameter: a drill calculation reuses the geological "
            "models of the sealed run its previous input names"
        )
    previous = operation.path("previous", optional=True)
    if previous is not None and set(params.get("stages") or ()) == {"trenches"}:
        # A run of the trenches stage alone trenches the earlier run again from the layer it
        # stored: every stage folder of it but its sensitivity variants is taken as it was, an
        # input, and only the trench designs are made here (its tables then name every design
        # by this run, write_field_ids).
        for stage in sorted(previous.glob("0[0-7]_*")):
            if stage.is_dir():
                clone_input(operation, stage, output / stage.name)
    elif previous is not None:
        # Only the geological models cross runs, and only from a sealed run, whose record the
        # geology summary keeps; the geology stage takes them where they are the ones this run
        # would build and refuses them otherwise, and computes everything after them here.
        record = operation.sealed_run_inputs.get("previous")
        if not isinstance(record, dict):
            raise ValueError(
                f"previous names {previous}, which is no sealed run: geological models are "
                "reused only from a sealed run"
            )
        clone_input(operation, previous / "02_geology", output / "02_geology")
        params.update(reuse=("geology",), reused_from=record)
    result = drill_calculation.execute(native_path(operation), output, **params)
    # The run's own tables name each design by the run it is made under (audit REL-07).
    write_field_ids(output / "06_designs", ctx.run_id)
    return result


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import drill_backtest, drill_targeting

    # Binding the invocation reads the specification first, so a back-test that could not
    # run is refused before a run exists.
    drill_backtest.check_backtest(spec)
    return drill_targeting.source_paths(spec, base)


OPERATION = ScientificOperation(
    id="drilling.calculate",
    phase_id="11",
    run=_run,
    input_keys=("previous",),
    run_folder_inputs=("previous",),
    native_spec=True,
    native_keys=NATIVE_KEYS,
    native_sources=_sources,
    required_outputs=("Targeting_Run.json",),
    result_artifacts=(
        "Targeting_Run.json",
        "01_holes/Holes_Summary.json",
        "02_geology/Geology_Summary.json",
        "04_surface/Surface_Summary.json",
        "04_surface/Satellite_Summary.json",
        "05_targets/Target_Regions.csv",
        "06_designs/Drill_Programme.csv",
        "06_designs/Design_Options.csv",
        "06_designs/Collar_Sites.csv",
        "06_designs/Adaptive_Programme.json",
        "06_designs/Trench_Designs.csv",
        "06_designs/Trench_Grounds.csv",
        "06_designs/Hole_Tier_Grounds.csv",
        "06_designs/Deposit_Body_Holes.csv",
        "06_designs/Deposit_Body_Hole_Variants.csv",
        "06_designs/Survey_Options.csv",
        "07_holdout/Historical_Holdout_Summary.json",
        "07_holdout/Target_Model_Test.json",
        "07_holdout/Backtest_Summary.json",
    ),
)
