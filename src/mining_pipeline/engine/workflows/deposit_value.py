"""``interpretation.deposit-value``: what each area and body of a finished deposit-hypotheses run
would be worth if it held a deposit of the types it ranks, before any drilling.

The workflow only orchestrates. The ranking is the run's; the licence's hypotheses are compiled
again (``deposit_models.load_licence``) to name each type's grade-tonnage models, and the run is
refused if it ranked another licence's models or priors. The draws, the mine model and the
mixture over a target's types are ``core.economics.deposit_value``'s, the declared economic
inputs ``core.economics.mine_economics``', and the outputs ``products.deposit_value``'s.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = ["DepositValueSpec", "execute", "source_paths"]


class DepositValueSpec(BaseModel):
    """The native specification: the licence's hypotheses (the file the run was scored with),
    the declared economic inputs (which hold the go/no-go rule too), how many deposits are drawn
    of each grade-tonnage model and the seed they are drawn from, and the ``archive_root`` and
    ``provenance`` of the Sources (``sheet_package.PresentationSpec``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    hypotheses: str = Field(min_length=1)
    economics: str = Field(min_length=1)
    draws: int = Field(ge=1000)
    seed: int
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _rule_in_the_economics(cls, data):
        if isinstance(data, dict) and "decision" in data:
            raise ValueError(
                "the go/no-go rule is declared in the economic inputs (decision), beside the "
                "capital and discount rate its value depends on, not in the specification"
            )
        return data


def _library_path(hypotheses: Path) -> tuple[Path, Path]:
    """The catalogue the licence file names and the grade-tonnage library the catalogue names."""

    catalogue = beside(json.loads(hypotheses.read_text("utf-8"))["catalogue"], hypotheses.parent)
    library = json.loads(catalogue.read_text("utf-8")).get("grade_tonnage_models")
    if not library:
        raise ValueError(f"{catalogue} names no grade-tonnage library")
    return catalogue, beside(library, catalogue.parent)


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification names: the licence's hypotheses, the catalogue and the
    grade-tonnage library behind them, the economic inputs and the governance records."""

    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    found.append(beside(spec["economics"], base))
    hypotheses = beside(spec["hypotheses"], base)
    found.append(hypotheses)
    if hypotheses.is_file():
        found += list(_library_path(hypotheses))
    return [path for path in dict.fromkeys(found) if path.exists()]


def execute(spec_path: Path, output: Path, *, hypotheses_run: Path) -> dict[str, Any]:
    """Value every area and body of ``hypotheses_run`` and write the outputs into ``output``."""

    from mining_pipeline.core.economics import deposit_value as value
    from mining_pipeline.core.economics.grade_tonnage import load_grade_tonnage
    from mining_pipeline.core.economics.mine_economics import load_economics
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.engine.workflows.package_layers import package_lineage
    from mining_pipeline.products import deposit_value as product
    from mining_pipeline.products.deposit_hypotheses import read_results
    from mining_pipeline.strict_json import load_json

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = DepositValueSpec.model_validate(load_json(spec_path))
    hypotheses = beside(spec.hypotheses, base)
    compiled = load_licence(hypotheses)
    _catalogue, library_path = _library_path(hypotheses)
    library = load_grade_tonnage(library_path)
    economics = load_economics(beside(spec.economics, base))
    run = read_results(Path(hypotheses_run))
    run.check_licence(compiled)

    mapped = value.type_models(compiled.model.hypotheses, library)
    worthless = {key for key, item in compiled.model.hypotheses.items() if not item["commodities"]}
    types = {
        key: value.value_type(key, models, economics, count=spec.draws, seed=spec.seed)
        for key, (models, _basis) in mapped.items()
        if models
    }
    rule = value.Decision(**economics.decision.thresholds())
    depths = {
        str(row.target): float(row.depth_from_m)
        for row in run.bodies.itertuples()
        if row.depth_from_m is not None and math.isfinite(float(row.depth_from_m))
    }
    targets = []
    for (target, kind), _rows in run.rankings.groupby(["target", "kind"], sort=False):
        depth = depths.get(str(target)) if kind == "body" else None

        def method_of(key: str, depth=depth) -> str:
            return economics.method(key, depth)

        weights = run.posteriors(str(target))
        row = value.target_value(weights, types, worthless, method_of)
        decision, basis = rule.judge(row)
        targets.append(
            {
                "target": str(target),
                "kind": str(kind),
                "depth_to_top_m": depth,
                "weights": weights,
                "bayes_factors": run.bayes_factors(str(target), compiled.barren),
                "methods": {key: method_of(key) for key in types},
                **row,
                "decision": decision,
                "decision_basis": basis,
            }
        )
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = product.write_values(
        Path(output),
        project=spec.project,
        epsg=spec.epsg,
        run=run,
        compiled=compiled,
        library=library,
        economics=economics,
        mapped=mapped,
        worthless=worthless,
        types=types,
        targets=targets,
        settings={
            "draws": spec.draws,
            "seed": spec.seed,
            "decision": economics.decision.model_dump(mode="json"),
            "decision_rule": rule.describe(),
        },
        provenance=package_lineage(spec, base, [Path(hypotheses_run)], own),
    )
    return {
        "areas": facts["areas"],
        "bodies": len([item for item in targets if item["kind"] == "body"]),
        "status": facts["status"],
        "outputs": facts["outputs"],
        "qualification": product.QUALIFICATION,
    }
