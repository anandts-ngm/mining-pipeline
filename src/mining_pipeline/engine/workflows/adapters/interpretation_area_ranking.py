"""``interpretation.area-ranking``: every area of one or more licences ranked on one basis, the
value with the chance of a deposit after drilling where its licence's holes were checked (the
value before drilling beside it), with its deposit models, their divergence from the priors, the
evidence observing it, its drill calculation, its drilled holes, its next hole and how stable its
place is under the drafted likelihoods and priors beside it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.workflows.operation_support import (
    ScientificOperation,
    native_path,
    refuse_parameters,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


def _run(operation: OperationPhase, ctx: RunContext, output: Path):
    from mining_pipeline.engine.workflows import area_ranking

    refuse_parameters(operation, "ranking settings belong in the native source_spec")
    return area_ranking.execute(
        native_path(operation),
        output,
        hypotheses_runs=operation.paths("hypotheses_runs"),
        value_runs=operation.paths("value_runs"),
        drill_runs=operation.paths("drill_runs"),
        check_runs=operation.paths("check_runs"),
        hole_value_runs=operation.paths("hole_value_runs"),
    )


def _sources(operation: OperationPhase, spec: dict[str, Any], base: Path):
    from mining_pipeline.engine.workflows import area_ranking

    return area_ranking.source_paths(spec, base)


INPUTS = ("hypotheses_runs", "value_runs", "drill_runs", "check_runs", "hole_value_runs")

OPERATION = ScientificOperation(
    id="interpretation.area-ranking",
    phase_id="11",
    run=_run,
    input_keys=INPUTS,
    run_folder_inputs=INPUTS,
    native_spec=True,
    native_keys=frozenset(
        {
            "standard_exceptions",
            "project",
            "epsg",
            "licences",
            "translations",
            "archive_root",
            "provenance",
            "prior_flag_share",
            "drilled_kind_weight",
            "stability",
        }
    ),
    native_sources=_sources,
    required_outputs=(
        "package/*_Area_Ranking.gpkg",
        "package/*_Area_Ranking.qgz",
        "package/*_Area_Ranking.xlsx",
        "package/*_Area_Ranking.html",
        "package/*_Area_Ranking_Map.png",
        "package/*_Area_Ranking_Facts.json",
        "package/*_Area_Ranking_Summary.md",
        "package/*_Area_Ranking_Index.json",
        "package/tables/area_ranking.csv",
        "package/tables/licences.csv",
        "package/tables/rank_stability.csv",
    ),
)
