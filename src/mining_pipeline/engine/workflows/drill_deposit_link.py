"""The drill calculation's link from its realisations to the deposit models
(``targets.deposit_types``): resolving the runs a specification names, checking the sources
and variants it governs, and recording each realisation's deposit type and deposit.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_context import Context, _with_overrides


def deposit_type_link(ctx: Context):
    """The specification's deposit-type link (``targets.deposit_types``) resolved against the
    runs it names, or ``None`` where it declares none; each block is read once per run."""

    from mining_pipeline.engine.workflows.drill_dependence import source_readings

    block = ctx.spec.get("targets", {}).get("deposit_types")
    if block is None:
        return None
    # The prior is checked against the survey files the calculation's own sources read, so a
    # variant reading other models resolves its link again.
    readings = source_readings(ctx.spec, ctx.path)
    key = json.dumps([block, readings], sort_keys=True, default=str)
    if key not in ctx.links:
        ctx.links[key] = _resolve_link(block, ctx.path, readings)
    link = ctx.links[key]
    _check_linked_sources(link.block, ctx.spec["targets"]["sources"])
    shared = link.evidence.get("shares_readings_with_sources")
    if shared and link.block.prior_evidence == "all":
        note = (
            f"The deposit-type prior is {link.hypotheses_run}'s weights, scored from observations "
            "that read survey files this calculation's sources read ("
            + "; ".join(f"{name}: {', '.join(sources)}" for name, sources in shared.items())
            + "): the same measurements weigh the deposit types and score the target again "
            "(targets.deposit_types.prior_evidence leave_sources_out scores the prior without "
            "them)."
        )
        if note not in ctx.notes:
            ctx.notes.append(note)
    return link


def _check_linked_sources(block, sources_spec: dict[str, Any]) -> None:
    """Refuse a linked source the specification does not declare (or declares null), and for a
    source whose groups are its declared readings (the magnetics and the IP) a linked source
    that declares no ``hypothesis_prior`` or names groups other than those its readings give
    it. Any other source's groups are known only once it is built, and are checked then
    (``DepositTypes.option_weights``)."""

    from mining_pipeline.core.interpretation.evidence_sources import ip_groups, magnetic_groups

    readings = {"magnetics": magnetic_groups, "ip": ip_groups}
    for name, source in block.sources.items():
        declared = sources_spec.get(name)
        if declared is None:
            raise ValueError(
                f"targets.deposit_types.sources names {name}, which targets.sources does not "
                "declare"
            )
        groups_of = readings.get(name)
        if groups_of is None:
            continue
        prior = declared.get("hypothesis_prior")
        if prior is None:
            raise ValueError(
                f"targets.deposit_types.sources names {name}, but targets.sources.{name} "
                "declares no hypothesis_prior: without one the source reads its survey one way "
                "and has no option groups for the deposit types to draw"
            )
        groups = groups_of(prior)
        if set(source.groups) != set(groups):
            raise ValueError(
                f"targets.deposit_types.sources.{name} names the groups "
                f"{sorted(source.groups)}; under its hypothesis_prior the {name} source has "
                f"{list(groups)}"
            )


def _resolve_link(block: dict[str, Any], resolve, readings: dict[str, tuple[str, ...]]):
    """The link read through the repository's own loaders: the licence's hypotheses compiled
    against their catalogue, the deposit-hypotheses run (refused where it was scored with other
    priors), and, with economics on, the deposit-value run (refused where it valued another
    run), with the value run's valuation and draws of each type at the linked target. The
    prior is read from the target's evidence by the link's ``prior_evidence`` against the survey
    files each of the calculation's sources reads (``readings``, :func:`_prior_weights`)."""

    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.interpretation.deposit_type_link import (
        DRAW_COLUMNS,
        DepositTypeLink,
        TypeValuation,
        linked_types,
    )
    from mining_pipeline.products.deposit_hypotheses import read_results as read_hypotheses
    from mining_pipeline.products.deposit_value import read_results as read_values

    link = DepositTypeLink.model_validate(block)
    compiled = load_licence(resolve(link.hypotheses))
    hypotheses = read_hypotheses(resolve(link.hypotheses_run))
    hypotheses.check_licence(compiled)
    kind, name = link.target.kind, link.target.name
    weights = hypotheses.posteriors(name, kind)
    if not weights:
        ranked = hypotheses.rankings[hypotheses.rankings["kind"] == kind]
        raise ValueError(
            f"targets.deposit_types: {hypotheses.run_id} ranks no {kind} {name!r}; its "
            f"{kind}s are {sorted(ranked['target'].astype(str).unique())}"
        )
    weights, evidence = _prior_weights(link, compiled, hypotheses, weights, readings)
    if link.economics == "off":
        return linked_types(
            link,
            compiled,
            weights,
            {},
            hypotheses_run=hypotheses.run_id,
            value_run=None,
            evidence=evidence,
        )
    values = read_values(resolve(link.value_run))
    if values.facts.get("hypotheses_run") != hypotheses.run_id:
        raise ValueError(
            f"targets.deposit_types: {values.run_id} valued "
            f"{values.facts.get('hypotheses_run')}, not {hypotheses.run_id}"
        )
    from mining_pipeline.core.economics.mine_economics import BASE_RATES

    base_rate = values.base_rate()
    types = values.target_types
    mine = types[(types["kind"] == kind) & (types["target"].astype(str) == name)]
    draws = values.draws(DRAW_COLUMNS)
    valuations = {}
    for row in mine.to_dict("records"):
        existence = (
            {}
            if row["valued"] == "worthless"
            else {rate: float(row[f"existence_given_type_{rate}"]) for rate in BASE_RATES}
        )
        if row["valued"] != "valued":
            valuations[str(row["type"])] = TypeValuation(str(row["valued"]), existence=existence)
            continue
        chosen = draws[(draws["type"] == row["type"]) & (draws["method"] == row["method"])]
        if chosen.empty:
            raise ValueError(
                f"targets.deposit_types: {values.run_id} holds no draw of {row['type']} by "
                f"{row['method']}"
            )
        valuations[str(row["type"])] = TypeValuation(
            "valued", str(row["method"]), chosen.reset_index(drop=True), existence
        )
    return linked_types(
        link,
        compiled,
        weights,
        valuations,
        hypotheses_run=hypotheses.run_id,
        value_run=values.run_id,
        base_rate=base_rate,
        evidence=evidence,
    )


def _prior_weights(link, compiled, hypotheses, weights, readings):
    """The linked target's weights the prior is read from and how
    (``deposit_type_link.evidence_prior``): as the run scored them, with the observations that
    share survey files with the calculation's sources recorded, or, with ``prior_evidence``
    ``leave_sources_out``, scored again without them under the licence and catalogue the run
    was scored with (refused under another catalogue), or with ``declared`` the licence's
    declared priors under that catalogue. A run that recorded no observations of the target
    keeps its weights, and its record says the sharing could not be checked."""

    from mining_pipeline.core.interpretation.deposit_type_link import evidence_prior

    kind, name = link.target.kind, link.target.name
    leave = link.prior_evidence != "all"
    if leave:
        version = str((hypotheses.facts.get("catalogue") or {}).get("version"))
        if compiled.catalogue.version != version:
            raise ValueError(
                f"targets.deposit_types.prior_evidence: {link.hypotheses} compiles against "
                f"catalogue {compiled.catalogue.version}, while {hypotheses.run_id} was scored "
                f"with {version}"
            )
    try:
        observations = hypotheses.observations(name, kind)
    except ValueError as error:
        if leave:
            raise
        return weights, {"prior_evidence": "all", "observations_not_read": str(error)}
    return evidence_prior(
        hypotheses.scored_as(compiled),
        observations,
        weights,
        linked_kinds=[source.kind for source in link.sources.values()],
        readings=readings,
        reading=link.prior_evidence,
    )


def deposit_link_source_paths(spec: dict[str, Any], resolve) -> list[Path]:
    """The files the deposit-type link reads, in the run and in every sensitivity variant that
    declares another: the licence's hypotheses with the catalogue and mineral-systems library
    behind them, and what the two runs' packages are read back from (the value run's only where
    the link's economics is on), the deposit-hypotheses run's body cells among them, through
    which the deposit-body holes are drilled; and, where no link names one, the
    deposit-hypotheses run the deposit-body tier names for itself
    (``drill_body_holes.body_source``)."""

    from mining_pipeline.engine.workflows import deposit_hypotheses
    from mining_pipeline.engine.workflows.drill_body_holes import (
        DECLARED,
        HYPOTHESES_FILES,
        body_source,
    )
    from mining_pipeline.products.deposit_hypotheses import FOLDER

    found: list[Path] = []
    # A run the deposit-body tier reads for itself, where no link names one, is bound as the
    # link's run is; naming two runs is refused here, at binding.
    source = body_source(spec, resolve)
    if source is not None and source["from"] == DECLARED:
        folder = Path(source["folder"])
        found.append(folder / "Operation_Facts.json")
        for pattern in HYPOTHESES_FILES:
            found += sorted((folder / FOLDER).glob(pattern))
    blocks = [spec.get("targets", {}).get("deposit_types")]
    for variant in spec.get("sensitivity", {}).get("variants", []):
        if any(_touches(dotted, "targets.deposit_types") for dotted in variant["overrides"]):
            changed = _with_overrides(spec, variant["overrides"])
            blocks.append(changed.get("targets", {}).get("deposit_types"))
    for block in blocks:
        if block is None:
            continue
        licence = resolve(block["hypotheses"])
        found += deposit_hypotheses.source_paths(
            {"hypotheses": str(licence), "detail_areas": []}, licence.parent
        )
        runs = (
            # With the bodies' own cells, which the deposit-body holes are drilled through.
            ("hypotheses_run", HYPOTHESES_FILES),
            (
                "value_run",
                (
                    "*_Deposit_Value_Facts.json",
                    "*_Deposit_Value_Draws.parquet",
                    "tables/area_values.csv",
                    "tables/body_values.csv",
                    "tables/target_types.csv",
                    "tables/economic_inputs.csv",
                ),
            ),
        )
        for key, patterns in runs[:1] if block.get("economics") == "off" else runs:
            # The run's record is named whether or not it is there, so a run folder that is
            # missing is refused with the calculation's other missing inputs.
            folder = resolve(block[key])
            found.append(folder / "Operation_Facts.json")
            for pattern in patterns:
                found += sorted((folder / FOLDER).glob(pattern))
    return found


def _touches(dotted: str, block: str) -> bool:
    """Whether an override at ``dotted`` changes ``block`` or something inside it."""

    return dotted == block or dotted.startswith(f"{block}.") or block.startswith(f"{dotted}.")


def check_link_overrides(spec: dict[str, Any], overrides: dict[str, Any]) -> None:
    """Refuse a change of a linked source's declared reading shares while the deposit-type link
    is declared: the link draws that source's groups by the types, so the shares would be set and
    never read. A variant that means them sets ``targets.deposit_types`` to null too."""

    changed = _with_overrides(spec, overrides)
    link = changed.get("targets", {}).get("deposit_types")
    if link is None:
        return
    for name in link.get("sources", {}):
        before = spec["targets"]["sources"].get(name, {}).get("hypothesis_prior")
        after = changed["targets"]["sources"].get(name, {}).get("hypothesis_prior")
        if before != after:
            raise ValueError(
                f"it changes targets.sources.{name}.hypothesis_prior, which the deposit-type "
                "link replaces; set targets.deposit_types to null in the same variant to draw "
                "by those shares"
            )


#: What a realisation's interpretation group names once the realisations carry deposit types.
TYPE_GROUPS = (
    "Each realisation's interpretation group names its deposit type first, then the reading of "
    "each source that weighs competing readings, so a hole's information gain is about the "
    "deposit type as well as the readings."
)


def _realisation_types(
    ctx: Context, out: Path, model, regions, sources, link, *, minimum_cells: int, note: bool
) -> dict[str, Any]:
    """Each realisation's deposit type, interpretation group, option of every source and, with
    the link's economics on, its deposit, and whether it holds the target in each target volume
    and what that is worth there (``Realisations.csv``), with the summary the run records of
    them. With economics off no deposit is drawn and nothing is valued.

    The deposits are drawn from a generator of their own, so they change no other draw of the
    run, nor does leaving them out. Where a linked source's own declared reading shares stand apart from what the types
    draw (they are not read), a run note says so."""

    from mining_pipeline.core.interpretation.deposit_type_link import (
        HELD_RULE,
        VALUE_RULE,
        held_in_regions,
        realisation_deposits,
    )

    names = model.deposit_types
    kinds = model.deposit_type
    valued = link.value_run is not None
    deposits = (
        realisation_deposits(
            kinds,
            names,
            link.valuations,
            np.random.default_rng((ctx.seed, 81)),
            base_rate=link.base_rate,
        )
        if valued
        else pd.DataFrame({"deposit_type": [names[k] for k in kinds]})
    )
    table = pd.DataFrame(
        {
            "realisation": np.arange(model.count),
            "deposit_type": deposits["deposit_type"],
            "group": [model.group_names[g] for g in model.groups],
            **{
                f"option_{source.name}": [source.option_labels[k] for k in model.draws[source.name]]
                for source in sources
            },
        }
    )
    table = pd.concat([table, deposits.drop(columns="deposit_type")], axis=1)
    weights = model.weights
    held = {}
    for region, flags in held_in_regions(model.target, regions, minimum_cells).items():
        table[f"target_in_{region}"] = flags
        held[region] = {
            "share_holding_target": float(weights @ flags),
            "share_holding_target_by_type": model.share_by_type(flags),
        }
        if valued:
            worth = np.where(flags, deposits["value_usd"].to_numpy(float), 0.0)
            table[f"value_in_{region}_usd"] = worth
            held[region]["mean_value_usd"] = float(weights @ worth)
            held[region]["share_worth_more_than_nothing"] = float(weights @ (worth > 0))
    table.to_csv(out / "Realisations.csv", index=False)
    record = link.record()
    for source in sources:
        if source.name not in link.types.linked:
            continue
        labels = np.asarray(source.option_groups, dtype=object)
        declared = {
            group: float(np.asarray(source.option_weights)[labels == group].sum())
            for group in dict.fromkeys(source.option_groups)
        }
        drawn = record["sources"][source.name]["marginal"]
        record["sources"][source.name]["declared_shares"] = declared
        if note and max(abs(declared[g] - drawn.get(g, 0.0)) for g in declared) > 0.01:
            ctx.notes.append(
                f"The deposit-type link draws {source.name}'s readings by the deposit types, "
                f"{_shares(drawn)} over all realisations, where the specification declares "
                f"{_shares(declared)}; the declared shares are not read."
            )
    return {
        **record,
        "realisations_by_type": dict(
            zip(names, np.bincount(kinds, minlength=len(names)).tolist(), strict=True)
        ),
        "groups": TYPE_GROUPS,
        "group_names": list(model.group_names),
        "value_rule": VALUE_RULE if valued else ECONOMICS_OFF,
        **(
            {
                "share_holding_deposit": float(
                    np.asarray(weights) @ deposits["holds_deposit"].to_numpy(dtype=float)
                )
            }
            if valued
            else {}
        ),
        "held_rule": HELD_RULE,
        "regions": held,
        "file": "Realisations.csv",
    }


#: What the realisations hold where the link's economics is off, as the records state it.
ECONOMICS_OFF = (
    "The link's economics is off: the realisations carry their deposit types alone, the value "
    "run is not read and no realisation holds a deposit or a value."
)


def _shares(shares: dict[str, float]) -> str:
    return ", ".join(f"{group} {share:.2f}" for group, share in shares.items())
