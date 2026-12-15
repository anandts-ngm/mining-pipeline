"""``interpretation.deposit-value``: what each area and body of a finished deposit-hypotheses run
is worth before any drilling, with the chance that it holds a deposit of the types it ranks at
all, and what it would be worth if it held one (the conditional value).

The workflow only orchestrates. The ranking is the run's; the licence's hypotheses are compiled
again (``deposit_models.load_licence``) to name each type's grade-tonnage models and priors, and
the run is refused if it ranked another licence's models or priors. The draws, the mine model,
the chance of a deposit and the mixture over a target's types are
``core.economics.deposit_value``'s, the declared economic inputs and deposit densities
``core.economics.mine_economics``', and the outputs ``products.deposit_value``'s.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = ["DepositValueSpec", "GradeDependenceSpec", "execute", "source_paths"]


class GradeDependenceSpec(BaseModel):
    """A grade a run draws against tonnage (``deposit_value.GradeDependence``): the
    grade-tonnage model, the commodity, the correlation of their logs over the deposits
    reporting it and the source it is read from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(min_length=1)
    commodity: str = Field(min_length=1)
    log_correlation: float = Field(gt=-1.0, lt=1.0)
    source: str = Field(min_length=1)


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
    # Both change the draws, so both stay off unless a run sets them (audit ECO-04, ECO-03).
    draw_streams: Literal["shared", "per_quantity"] = "shared"
    grade_dependence: tuple[GradeDependenceSpec, ...] = ()
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()

    def draw_options(self):
        """How the run draws its deposits (``deposit_value.DrawOptions``)."""

        from mining_pipeline.core.economics import deposit_value as value

        return value.DrawOptions(
            streams=self.draw_streams,
            dependence=tuple(
                value.GradeDependence(**item.model_dump()) for item in self.grade_dependence
            ),
        )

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


def _outlines(run, epsg: int) -> dict[tuple[str, str], Any]:
    """Each target's plan outline by ``(kind, name)``: an area's outline and a body's footprint,
    in the run's coordinates, which must be in metres for their areas to be measured."""

    found: dict[tuple[str, str], Any] = {}
    for kind, layer in (("area", run.areas), ("body", run.bodies)):
        if not len(layer):
            continue
        crs = layer.crs
        if crs is None or not crs.is_projected or crs.axis_info[0].unit_conversion_factor != 1:
            raise ValueError(
                f"{run.run_id}'s {kind} outlines are not in metres ({crs}, the specification "
                f"names EPSG:{epsg}), so the ground a deposit could lie in cannot be measured"
            )
        found.update({(kind, str(row.target)): row.geometry for row in layer.itertuples()})
    unknown = sorted(
        f"{kind} {name}"
        for name, kind in run.rankings[["target", "kind"]].astype(str).itertuples(index=False)
        if (kind, name) not in found
    )
    if unknown:
        raise ValueError(f"{run.run_id} ranks targets it draws no outline of: {unknown}")
    return found


def _existence(outline, weights, priors, worthless, economics) -> dict[str, dict[str, Any]]:
    """Each deposit type's chance of holding a deposit at the target whose plan ``outline`` is
    given, under each base rate (``mine_economics.BASE_RATES``): the ground the deposit's
    counted location may lie in (the outline grown by the type's reach), the type's published
    deposit density over it (``existence_chance``) and that given the type explains the target
    (``existence_given_type``, over the licence's ``priors``), with the base rate over the prior
    before its cap and whether the cap applies (``existence_ratio``, ``existence_capped``)."""

    from mining_pipeline.core.economics import deposit_value as value
    from mining_pipeline.core.economics.mine_economics import BASE_RATES

    found: dict[str, dict[str, Any]] = {rate: {} for rate in BASE_RATES}
    for key in weights:
        if key in worthless:
            continue
        reach = economics.existence.reach_km(key)
        ground = value.reach_area_km2(outline, reach)
        for rate in BASE_RATES:
            density = economics.existence.density(key, rate)
            chance = value.existence_chance(density, ground)
            found[rate][key] = {
                "prior": priors[key],
                "density_per_km2": density,
                "reach_km": reach,
                "reach_area_km2": ground,
                "deposit_chance": chance,
                "given_type": value.existence_given_type(chance, priors[key]),
                "ratio_to_prior": value.existence_ratio(chance, priors[key]),
                "capped": value.existence_capped(chance, priors[key]),
            }
    return found


def _valued(weights, existence, types, worthless, method_of, rule, decided) -> dict[str, Any]:
    """A target's conditional value and decision, and its value and decision under each base
    rate (``existence``, from ``_existence``), the go rule judging each by ``decision_row``;
    ``decided`` names the base rate the decision of record is taken at."""

    from mining_pipeline.core.economics import deposit_value as value

    conditional = value.target_value(weights, types, worthless, method_of)
    decision, basis = rule.judge(conditional)
    by_rate = {}
    for rate, chances in existence.items():
        given = {key: item["given_type"] for key, item in chances.items()}
        row = value.target_value(weights, types, worthless, method_of, given)
        judged, why = rule.judge(value.decision_row(conditional, row))
        by_rate[rate] = {**row, "decision": judged, "decision_basis": why, "types": chances}
    return {
        "conditional": {**conditional, "decision": decision, "decision_basis": basis},
        "existence": by_rate,
        "base_rate": decided,
    }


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
    economics.require_existence(key for key in compiled.model.hypotheses if key not in worthless)
    options = spec.draw_options()
    drawn = {model.key for models, _basis in mapped.values() for model in models}
    undrawn = sorted({item.model for item in options.dependence} - drawn)
    if undrawn:
        raise ValueError(
            f"a grade dependence is declared on {', '.join(undrawn)}, which no valued type draws"
        )
    types = {
        key: value.value_type(
            key, models, economics, count=spec.draws, seed=spec.seed, options=options
        )
        for key, (models, _basis) in mapped.items()
        if models
    }
    rule = value.Decision(**economics.decision.thresholds())
    priors = {key: float(item.prior) for key, item in compiled.licence.models.items()}
    outlines = _outlines(run, spec.epsg)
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
        outline = outlines[str(kind), str(target)]
        targets.append(
            {
                "target": str(target),
                "kind": str(kind),
                "depth_to_top_m": depth,
                "area_km2": float(outline.area) / 1e6,
                "weights": weights,
                "support_ratios": run.support_ratios(str(target), compiled.barren),
                "methods": {key: method_of(key) for key in types},
                **_valued(
                    weights,
                    _existence(outline, weights, priors, worthless, economics),
                    types,
                    worthless,
                    method_of,
                    rule,
                    str(economics.existence.decided_by.value),
                ),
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
            "draw_streams": spec.draw_streams,
            "grade_dependence": [item.model_dump() for item in spec.grade_dependence],
            "decision": economics.decision.model_dump(mode="json"),
            "decision_rule": rule.describe(),
            "existence": economics.existence.model_dump(mode="json"),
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
