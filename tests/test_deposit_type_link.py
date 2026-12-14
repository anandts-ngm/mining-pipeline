"""A drill calculation linked to the deposit models: every realisation is drawn as a deposit
type of a deposit-hypotheses run, the magnetic readings follow the type's catalogue row, and each
realisation holds a deposit of its type drawn from the deposit-value run that valued that run."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling.hole_evidence import no_hole_evidence
from mining_pipeline.core.interpretation import evidence_sources
from mining_pipeline.core.interpretation.deposit_models import load_licence
from mining_pipeline.core.interpretation.evidence_sources import IP_GROUPS, MAGNETIC_GROUPS
from mining_pipeline.core.interpretation.target_model import SourceModel
from mining_pipeline.core.interpretation.target_sources import depth_below_ground
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer
from mining_pipeline.engine.workflows import drill_deposit_link, drill_holdout, drill_targeting
from tests.helpers import deposit_runs
from tests.test_deposit_value import PRIORS
from tests.test_grade_model import GRID, GROUND, _terrain
from tests.test_hole_value import _economics

AREA = "Porphyry ground"
TARGETS = [
    ("area", AREA, AREA, box(0, 0, 1000, 1000), 0.0, 200.0,
     {"intrusion_proximity": ["inside"], "host_rock": ["felsic_intrusive"]}),
    ("area", "Open ground", "Open ground", box(2000, 0, 3000, 1000), 0.0, 200.0,
     {"intrusion_proximity": ["proximal"]}),
    ("body", "open body", "Open ground", box(2300, 300, 2700, 700), 50.0, 250.0,
     {"ip": ["chargeable_resistive"]}),
]  # fmt: skip
#: The catalogue's magnetic levels each reading stands for, as the Nudengiin Khar script reads
#: them: a magnetic high is the direct level, a magnetic low beside a high the halo and the
#: adjacent levels, and a target the field does not mark the absent level.
GROUPS = {
    MAGNETIC_GROUPS["direct"]: ["direct"],
    MAGNETIC_GROUPS["halo"]: ["halo", "adjacent"],
    MAGNETIC_GROUPS["non_magnetic"]: ["absent"],
}


def _runs(
    tmp_path: Path, priors=PRIORS, library: dict | None = None, economics: dict | None = None
) -> dict[str, Path]:
    """A licence file, a deposit-hypotheses run of two areas and its valuation, by the test
    grade-tonnage library and economic inputs unless others are given."""

    from mining_pipeline.engine.workflows.deposit_value import execute as value

    catalogue = deposit_runs.catalogue_with_library(tmp_path, library)
    licence = deposit_runs.licence(tmp_path, priors, catalogue)
    hypotheses = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, TARGETS)
    inputs = tmp_path / "mine_economics.json"
    inputs.write_text(json.dumps(economics or _economics()), encoding="utf-8")
    spec = {
        "project": "Test licence",
        "epsg": deposit_runs.EPSG,
        "hypotheses": licence.name,
        "economics": inputs.name,
        "draws": 2_000,
        "seed": 7,
    }
    (tmp_path / "deposit_value.json").write_text(json.dumps(spec), encoding="utf-8")
    valued = tmp_path / "value"
    value(tmp_path / "deposit_value.json", valued, hypotheses_run=hypotheses)
    (valued / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.deposit-value"}), encoding="utf-8"
    )
    return {"licence": licence, "hypotheses": hypotheses, "value": valued}


def _deposit_weights(runs) -> dict[str, float]:
    """The area's relative weights over the deposit models, barren ground left out."""

    from mining_pipeline.products.deposit_hypotheses import read_results

    weights = read_results(runs["hypotheses"]).posteriors(AREA, "area")
    deposits = {k: w for k, w in weights.items() if k != "barren_lithology"}
    return {k: w / sum(deposits.values()) for k, w in deposits.items()}


def _mixture(runs) -> dict[str, float]:
    """The magnetic readings' prior as the Nudengiin Khar script derives it: the catalogue's
    magnetic rows weighted by the area's relative weights over the deposit models."""

    rows = load_licence(runs["licence"]).model.likelihoods["magnetic"]
    weights = _deposit_weights(runs)
    direct = sum(w * rows[k]["direct"] for k, w in weights.items())
    halo = sum(w * (rows[k]["halo"] + rows[k]["adjacent"]) for k, w in weights.items())
    return {"direct": direct, "halo": halo, "non_magnetic": 1.0 - direct - halo}


def _link(runs, **changes) -> dict:
    return {
        "hypotheses": runs["licence"].name,
        "hypotheses_run": "hypotheses",
        "value_run": "value",
        "target": {"kind": "area", "name": AREA},
        "include_barren": False,
        "sources": {
            "magnetics": {
                "kind": "magnetic",
                "groups": GROUPS,
                "basis": "test: the readings the catalogue's levels stand for",
            }
        },
        "economics": "on",
        "basis": "test",
        **changes,
    }


def _context(
    tmp_path: Path, runs, *, link=None, prior=None, sources=None
) -> drill_targeting.Context:
    sources = sources or {
        "magnetics": {"hypothesis_prior": prior or _mixture(runs), "reliability": 0.7}
    }
    targets = {
        "realisations": 600,
        "belief_threshold": 0.5,
        "persistence_threshold": 0.4,
        "minimum_cells": 4,
        "sources": sources,
    }
    if link is not False:
        targets["deposit_types"] = link or _link(runs)
    return drill_targeting.Context(
        spec={"seed": 3, "targets": targets},
        spec_dir=tmp_path,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
        terrain=_terrain,
        grid=GRID,
    )


#: Where the magnetite core and the halo of every magnetic option put the target.
BLOCK = (
    (np.arange(GRID.shape[0])[:, None, None] >= 4)
    & (np.arange(GRID.shape[0])[:, None, None] < 9)
    & (np.arange(GRID.shape[1])[None, :, None] >= 6)
    & (np.arange(GRID.shape[1])[None, :, None] < 12)
    & (np.arange(GRID.shape[2])[None, None, :] < 6)
).ravel()


def _shared(ctx, fixed=None) -> drill_targeting.SharedEvidence:
    """The magnetic source as ``evidence_sources.fixed_sources`` merges it: two options of each
    reading that marks the target, both over one block, and the silent reading; or the fixed
    sources ``fixed`` builds from the ground's depth below the surface."""

    nx, ny = GRID.shape[:2]
    depth = depth_below_ground(GRID, np.full((nx, ny), GROUND))
    below = depth > 0
    empty = np.zeros(GRID.count)
    if fixed is not None:
        return _evidence(ctx, fixed(depth), depth, below)
    prior = evidence_sources.magnetic_hypothesis_prior(
        ctx.spec["targets"]["sources"]["magnetics"]["hypothesis_prior"]
    )

    def reading(name, strength):
        labels = [f"{name}{k}" for k in range(len(strength))]
        layers = [
            BeliefLayer(label, "magnetics", "volume", np.where(BLOCK, s, 0.0), empty)
            for label, s in zip(labels, strength, strict=True)
        ]
        return SourceModel("magnetics", layers, np.ones(len(layers)), labels)

    silent = SourceModel(
        "magnetics",
        [BeliefLayer("non-magnetic", "magnetics", "volume", empty, empty)],
        np.ones(1),
        ["non-magnetic"],
    )
    parts = [
        (reading("direct", (0.6, 0.7)), prior["direct"], MAGNETIC_GROUPS["direct"]),
        (reading("halo", (0.55, 0.65)), prior["halo"], MAGNETIC_GROUPS["halo"]),
    ]
    if prior["non_magnetic"] > 0:
        parts.append((silent, prior["non_magnetic"], MAGNETIC_GROUPS["non_magnetic"]))
    return _evidence(ctx, [evidence_sources.merged_source("magnetics", parts)], depth, below)


def _evidence(ctx, fixed, depth, below) -> drill_targeting.SharedEvidence:
    empty = np.zeros(GRID.count)
    evidence = no_hole_evidence(())
    targets = ctx.spec["targets"]
    intervals = evidence_sources.outcome_intervals(evidence, targets)
    cells = evidence_sources.interval_cells(
        evidence, intervals, GRID, terrain=_terrain, draws=2, rng=np.random.default_rng(1)
    )
    return drill_targeting.SharedEvidence(
        geology={"classes": np.zeros((1, GRID.count), dtype=np.int8)},
        geology_layer=SourceModel(
            "geology", [BeliefLayer("g", "geology", "volume", empty, empty)], np.ones(1), ["g"]
        ),
        fixed=fixed,
        depth=depth,
        below=below,
        intervals=intervals,
        cells=cells,
    )


def _targets(ctx, fixed=None):
    evidence = no_hole_evidence(())
    return drill_targeting.target_model(
        ctx, evidence, _shared(ctx, fixed), rng=np.random.default_rng(5)
    )


def test_every_realisation_holds_a_deposit_type_and_a_deposit_of_it(tmp_path):
    from mining_pipeline.products.deposit_value import read_results

    runs = _runs(tmp_path)
    ctx = _context(tmp_path, runs)
    found = _targets(ctx)
    model = found["model"]
    weights = _deposit_weights(runs)
    # The prior over types is the area's relative weights over the deposit models.
    assert model.deposit_types == tuple(weights)
    # The run draws the realisations the persistence rule asks for at its bar of 0.4.
    count = model.count
    assert count == 2400
    counts = np.bincount(model.deposit_type, minlength=len(weights))
    assert np.abs(counts - count * np.array(list(weights.values()))).max() <= 1
    table = pd.read_csv(ctx.output / "05_targets" / "Realisations.csv")
    assert len(table) == count and (table["realisation"] == np.arange(count)).all()
    assert (table["deposit_type"] == [model.deposit_types[k] for k in model.deposit_type]).all()
    assert table["group"].str.startswith("deposit type=").all()
    assert {"option_geology", "option_magnetics"} <= set(table.columns)
    # Each deposit is a draw of its own type's grade-tonnage models, as the value run drew and
    # valued it at the area's mining method.
    draws = read_results(runs["value"]).draws()
    drawn = table[table["valued"] == "valued"].merge(
        draws, on=["grade_tonnage_model", "draw", "method"], suffixes=("", "_run")
    )
    assert len(drawn) == (table["valued"] == "valued").sum() > 0
    assert (drawn["type"] == drawn["deposit_type"]).all()
    assert drawn["value_usd"].to_numpy() == pytest.approx(drawn["value_usd_run"].to_numpy())
    models = table.groupby("deposit_type")["grade_tonnage_model"].unique()
    assert set(models["porphyry_cu_mo"]) == {"porphyry_cu_mo_2008"}
    assert set(models["polymetallic_vein"]) <= {"polymetallic_veins", "polymetallic_replacement"}
    # Every type explaining the test area here holds a deposit with chance one.
    assert table["holds_deposit"].all()
    # A type the value run does not value is worth nothing, and recorded so.
    gold = table[table["deposit_type"] == "intrusion_related_gold"]
    assert len(gold) and (gold["valued"] == "not valued").all()
    assert (gold["value_usd"] == 0.0).all()
    # Only the realisations that put the target in the volume hold a deposit there.
    summary = json.loads((ctx.output / "05_targets" / "Target_Summary.json").read_text())
    block = summary["deposit_types"]
    (region,) = block["regions"]
    held = table[f"target_in_{region}"]
    silent = table["option_magnetics"] == "non-magnetic"
    assert silent.any() and not held[silent].any() and held[~silent].all()
    worth = table[f"value_in_{region}_usd"]
    assert (worth[~held] == 0.0).all()
    assert worth[held].to_numpy() == pytest.approx(table["value_usd"][held].to_numpy())
    assert block["regions"][region]["mean_value_usd"] == pytest.approx(worth.mean())
    assert block["regions"][region]["share_holding_target"] == pytest.approx(held.mean())
    # The record says what the run read and what the groups now are.
    assert block["hypotheses_run"] == "hypotheses" and block["value_run"] == "value"
    assert block["prior"] == pytest.approx(weights)
    assert block["realisations_by_type"] == dict(zip(weights, counts.tolist(), strict=True))
    assert "deposit type first" in block["groups"]
    assert block["file"] == "Realisations.csv"
    magnetics = block["sources"]["magnetics"]
    # Over all realisations the readings are drawn as the declared shares draw them, since the
    # shares are the types' mixture of the catalogue's rows.
    assert magnetics["marginal"] == pytest.approx(magnetics["declared_shares"])
    assert not any("declared shares are not read" in note for note in ctx.notes)
    rows = load_licence(runs["licence"]).model.likelihoods["magnetic"]
    porphyry = magnetics["given_type"]["porphyry_cu_mo"]
    assert porphyry[MAGNETIC_GROUPS["halo"]] == pytest.approx(
        rows["porphyry_cu_mo"]["halo"] + rows["porphyry_cu_mo"]["adjacent"]
    )


#: The catalogue's IP levels each IP reading stands for: chargeable ground at the target is
#: either chargeable level, since the drill calculation reads no resistivity to tell them apart.
IP_LEVELS = {
    IP_GROUPS["direct"]: ["chargeable_conductive", "chargeable_resistive"],
    IP_GROUPS["adjacent"]: ["adjacent_chargeable"],
    IP_GROUPS["not_chargeable"]: ["not_chargeable"],
}


def _ip_mixture(runs) -> dict[str, float]:
    """The IP readings' prior as the catalogue's IP rows weighted by the area's relative
    weights over the deposit models."""

    rows = load_licence(runs["licence"]).model.likelihoods["ip"]
    weights = _deposit_weights(runs)
    direct = sum(
        w * (rows[k]["chargeable_conductive"] + rows[k]["chargeable_resistive"])
        for k, w in weights.items()
    )
    adjacent = sum(w * rows[k]["adjacent_chargeable"] for k, w in weights.items())
    return {"direct": direct, "adjacent": adjacent, "not_chargeable": 1.0 - direct - adjacent}


def test_an_area_surveyed_by_ip_alone_links_its_realisations_to_the_deposit_types(tmp_path):
    """An area with IP and no magnetic survey (Buduunkhad's BT-1) links its realisations by
    the IP readings: each type draws them by its catalogue IP row, and each realisation holds a
    deposit of its type."""

    from mining_pipeline.core.interpretation.target_sources import GridMember

    runs = _runs(tmp_path)
    ip = {
        "reliability": 0.7,
        "threshold_percentiles": [85.0, 90.0, 95.0],
        "width_fraction": 0.25,
        "hypothesis_prior": _ip_mixture(runs),
        "adjacent": {"high_percentile": 90.0, "low_percentile": 90.0, "distance_m": 50.0},
    }
    sources = {"ip": ip, "magnetics": None}
    link = _link(runs, sources={"ip": {"kind": "ip", "groups": IP_LEVELS, "basis": "test"}})
    ctx = _context(tmp_path, runs, link=link, sources=sources)

    def fixed(depth):
        # One section's within-line ranks: the block ranks highest in the line.
        below = depth > 0
        ranks = np.where(BLOCK, 1.0, 0.3)
        member = GridMember("ip-01", np.where(below, ranks, np.nan), below)
        return evidence_sources.fixed_sources(
            sources,
            GRID,
            depth=depth,
            geophysics={
                "ip": {"members": [member]},
                "magnetics": {"members": {"scalar": [], "mvi": []}},
            },
            surface={"results": {}},
        )

    found = _targets(ctx, fixed)
    model = found["model"]
    assert model.deposit_types == tuple(_deposit_weights(runs))
    table = pd.read_csv(ctx.output / "05_targets" / "Realisations.csv")
    assert set(table["option_ip"]) >= {"ip-01@P90", "ip-01:adjacent", "not-chargeable"}
    assert table["valued"].isin(["valued", "not valued"]).all()
    summary = json.loads((ctx.output / "05_targets" / "Target_Summary.json").read_text())
    block = summary["deposit_types"]
    record = block["sources"]["ip"]
    rows = load_licence(runs["licence"]).model.likelihoods["ip"]
    for kind, given in record["given_type"].items():
        for group, levels in IP_LEVELS.items():
            assert given[group] == pytest.approx(sum(rows[kind][level] for level in levels))
    # The declared shares are the types' mixture of the catalogue's rows, so over all
    # realisations the readings are drawn as the shares draw them.
    assert record["marginal"] == pytest.approx(record["declared_shares"])
    assert not any("declared shares are not read" in note for note in ctx.notes)
    # The block is the target wherever a realisation reads chargeable ground at it, and
    # nowhere where it reads the IP as silent.
    held = table[[column for column in table.columns if str(column).startswith("target_in_")]]
    direct = table["option_ip"].str.startswith("ip-01@")
    silent = table["option_ip"] == "not-chargeable"
    assert held.shape[1] and held[direct].all(axis=None)
    assert silent.any() and not held[silent].any(axis=None)


def test_every_nudengiin_khar_type_but_intrusion_related_gold_holds_a_valued_deposit(tmp_path):
    """By the published grade-tonnage models and the declared economic inputs, a realisation of
    each of Nudengiin Khar's deposit types that holds a deposit holds one of that type that the
    value run valued, but intrusion-related gold's, for which no grade-tonnage model is
    published."""

    methodology = Path(__file__).resolve().parents[1] / "config" / "methodology"
    library = json.loads((methodology / "grade_tonnage_models.json").read_text(encoding="utf-8"))
    economics = json.loads((methodology / "mine_economics.json").read_text(encoding="utf-8"))
    types = [
        "intrusion_related_gold",
        "cu_au_skarn",
        "porphyry_mo",
        "polymetallic_vein",
        "pyritic_silicified_replacement",
        "cu_zn_vms",
    ]
    priors = dict.fromkeys(types, 0.08) | {"barren_lithology": 0.52}
    runs = _runs(tmp_path, priors, library, economics)
    ctx = _context(tmp_path, runs)
    _targets(ctx)
    table = pd.read_csv(ctx.output / "05_targets" / "Realisations.csv")
    assert set(table["deposit_type"]) == set(types)
    not_valued = table[table["valued"] == "not valued"]
    assert set(not_valued["deposit_type"]) == {"intrusion_related_gold"}
    assert (
        table.loc[table["deposit_type"] != "intrusion_related_gold", "valued"] == "valued"
    ).all()
    # By the declared deposit densities a realisation holds a deposit only with its type's
    # chance, and one that holds none is worth nothing.
    holds = table["holds_deposit"]
    assert holds.any() and not holds.all()
    assert (table.loc[~holds, "value_usd"] == 0.0).all()
    assert table.loc[~holds, "grade_tonnage_model"].isna().all()
    models = table[holds].groupby("deposit_type")["grade_tonnage_model"].unique()
    assert set(models["cu_au_skarn"]) == {"cu_skarn"}
    assert set(models["cu_zn_vms"]) <= {"vms_bimodal_mafic_2009", "vms_mafic_2009"}
    assert set(models["pyritic_silicified_replacement"]) == {"distal_disseminated_ag_au"}


def test_a_realisation_holds_a_deposit_only_with_its_types_chance(tmp_path):
    """At the value run's base rate of record a realisation holds a deposit of its type with the
    type's chance of holding one at the linked target, and the economic layer values each
    realisation at its type's mean value times that chance, at each base rate."""

    from mining_pipeline.core.interpretation.deposit_type_link import realisation_deposits
    from mining_pipeline.engine.workflows.drill_economics import economic_layer
    from mining_pipeline.products.deposit_value import read_results

    runs = _runs(tmp_path, economics=_economics(sure=False))
    ctx = _context(tmp_path, runs)
    found = _targets(ctx)
    model = found["model"]
    types = read_results(runs["value"]).target_types
    area = types[(types["kind"] == "area") & (types["target"] == "Porphyry ground")]
    chance = area.set_index("type")["existence_given_type_low"]
    table = pd.read_csv(ctx.output / "05_targets" / "Realisations.csv")
    assert not table["holds_deposit"].all()
    assert (table.loc[~table["holds_deposit"], "value_usd"] == 0.0).all()
    summary = json.loads((ctx.output / "05_targets" / "Target_Summary.json").read_text())
    block = summary["deposit_types"]
    assert block["base_rate"] == "low"
    assert block["valuation"]["polymetallic_vein"]["existence_given_type"]["low"] == (
        pytest.approx(chance["polymetallic_vein"])
    )
    # Drawn many times, each type's share holding a deposit is its chance.
    link = drill_deposit_link.deposit_type_link(ctx)
    kinds = np.repeat(np.arange(len(link.types.names)), 20_000)
    drawn = realisation_deposits(
        kinds, link.types.names, link.valuations, np.random.default_rng(3), base_rate="low"
    )
    shares = drawn.groupby("deposit_type")["holds_deposit"].mean()
    for name in link.types.names:
        assert shares[name] == pytest.approx(chance[name], abs=0.01)
    # The economic layer values each realisation at its type's mean value times its chance.
    layer = economic_layer(ctx, link, model, found)
    assert layer is not None and set(layer.rewards) == {"low", "high"}
    assert layer.record["base_rate"] == "low" and set(layer.record["now_by_base_rate"]) == {
        "low",
        "high",
    }
    assert layer.reward is layer.rewards["low"]
    low, high = layer.rewards["low"].value_usd, layer.rewards["high"].value_usd
    assert (low <= high + 1e-9).all() and (low < high).any()
    assert (layer.rewards["low"].paying == layer.rewards["high"].paying).all()


def test_the_same_seed_repeats_the_types_and_the_deposits(tmp_path):
    runs = _runs(tmp_path)
    tables = []
    for name in ("first", "again"):
        ctx = _context(tmp_path, runs)
        ctx.output = tmp_path / name
        _targets(ctx)
        tables.append(pd.read_csv(ctx.output / "05_targets" / "Realisations.csv"))
    pd.testing.assert_frame_equal(tables[0], tables[1])


def test_barren_ground_is_a_type_only_where_declared_and_shares_apart_are_noted(tmp_path):
    runs = _runs(tmp_path)
    ctx = _context(tmp_path, runs, link=_link(runs, include_barren=True))
    found = _targets(ctx)
    assert "barren_lithology" in found["model"].deposit_types
    table = pd.read_csv(ctx.output / "05_targets" / "Realisations.csv")
    barren = table[table["deposit_type"] == "barren_lithology"]
    assert len(barren) and (barren["valued"] == "worthless").all()
    assert (barren["value_usd"] == 0.0).all()
    # With barren ground among the types, the readings are no longer drawn as the declared
    # shares (the deposit models' mixture) draw them, and a note says the shares are not read.
    assert any("declared shares are not read" in note for note in ctx.notes)


def test_a_specification_without_the_link_builds_the_realisations_it_always_built(tmp_path):
    runs = _runs(tmp_path)
    plain = _context(tmp_path, runs, link=False)
    found = _targets(plain)
    assert found["model"].deposit_type is None
    assert not (plain.output / "05_targets" / "Realisations.csv").exists()
    summary = json.loads((plain.output / "05_targets" / "Target_Summary.json").read_text())
    assert "deposit_types" not in summary
    assert drill_deposit_link.deposit_link_source_paths(plain.spec, plain.path) == []


def test_a_link_that_cannot_be_resolved_is_refused_before_anything_is_calculated(tmp_path):
    runs = _runs(tmp_path)

    def refused(match, *, link=None, prior=None):
        ctx = _context(tmp_path, runs, link=link, prior=prior)
        with pytest.raises(ValueError, match=match):
            drill_deposit_link.deposit_type_link(ctx)

    refused("ranks no area 'Nowhere'", link=_link(runs, target={"kind": "area", "name": "Nowhere"}))
    sources = copy.deepcopy(_link(runs)["sources"])
    sources["magnetics"]["groups"] = {**GROUPS, MAGNETIC_GROUPS["halo"]: ["halo"]}
    refused(r"no group stands for magnetic's \['adjacent'\]", link=_link(runs, sources=sources))
    sources["magnetics"]["groups"] = {**GROUPS, MAGNETIC_GROUPS["halo"]: ["halo", "absent"]}
    refused("more than one option group", link=_link(runs, sources=sources))
    sources["magnetics"] = {**sources["magnetics"], "kind": "gravity", "groups": GROUPS}
    refused("scores no 'gravity'", link=_link(runs, sources=sources))
    renamed = {"ip": copy.deepcopy(_link(runs)["sources"]["magnetics"])}
    refused("targets.sources does not declare", link=_link(runs, sources=renamed))
    # Without a non-magnetic reading the source has no group for the absent level.
    refused("under its hypothesis_prior", prior={"direct": 0.5, "halo": 0.5})
    with pytest.raises(ValueError, match="include_barren"):
        drill_deposit_link.deposit_type_link(
            _context(
                tmp_path, runs, link={k: v for k, v in _link(runs).items() if k != "include_barren"}
            )
        )
    # A value run that valued another deposit-hypotheses run is refused.
    facts = next((runs["value"] / "package").glob("*_Deposit_Value_Facts.json"))
    record = json.loads(facts.read_text(encoding="utf-8"))
    facts.write_text(json.dumps({**record, "hypotheses_run": "other"}), encoding="utf-8")
    refused("valued other, not hypotheses")


def test_the_run_binds_what_the_link_reads_and_a_variant_cannot_set_shares_it_replaces(tmp_path):
    runs = _runs(tmp_path)
    ctx = _context(tmp_path, runs)
    bound = {
        path.resolve() for path in drill_deposit_link.deposit_link_source_paths(ctx.spec, ctx.path)
    }
    package = runs["value"] / "package"
    assert {
        runs["licence"].resolve(),
        (tmp_path / "deposit_models.json").resolve(),
        (runs["hypotheses"] / "package" / "tables" / "area_rankings.csv").resolve(),
        (package / "tables" / "target_types.csv").resolve(),
        next(package.glob("*_Deposit_Value_Draws.parquet")).resolve(),
    } <= bound
    shares = {"targets.sources.magnetics.hypothesis_prior": {"direct": 0.5, "halo": 0.5}}
    with pytest.raises(ValueError, match="which the deposit-type link replaces"):
        drill_deposit_link.check_link_overrides(ctx.spec, shares)
    drill_deposit_link.check_link_overrides(ctx.spec, {**shares, "targets.deposit_types": None})
    drill_deposit_link.check_link_overrides(ctx.spec, {"targets.belief_threshold": 0.4})
    ctx.spec["sensitivity"] = {"variants": [{"name": "own_shares", "overrides": shares}]}
    with pytest.raises(ValueError, match="own_shares"):
        drill_holdout.check_variants(ctx)


def test_with_economics_off_the_realisations_carry_their_types_alone(tmp_path):
    import shutil

    runs = _runs(tmp_path)
    on = _context(tmp_path, runs)
    on.output = tmp_path / "on"
    _targets(on)
    # The value run is not read: the link resolves without it.
    shutil.rmtree(runs["value"])
    ctx = _context(tmp_path, runs, link=_link(runs, economics="off"))
    found = _targets(ctx)
    assert found["model"].deposit_type is not None
    table = pd.read_csv(ctx.output / "05_targets" / "Realisations.csv")
    assert "value_usd" not in table and not any(str(c).startswith("value_in_") for c in table)
    # The types and every source's option are those drawn with economics on.
    drawn = pd.read_csv(on.output / "05_targets" / "Realisations.csv")
    for column in ("deposit_type", "group", "option_magnetics"):
        assert (table[column] == drawn[column]).all()
    summary = json.loads((ctx.output / "05_targets" / "Target_Summary.json").read_text())
    block = summary["deposit_types"]
    assert block["economics"] == "off" and block["value_run"] is None
    assert block["valuation"] == {} and "economics is off" in block["value_rule"]
    assert all("mean_value_usd" not in region for region in block["regions"].values())
    bound = drill_deposit_link.deposit_link_source_paths(ctx.spec, ctx.path)
    assert bound and not any(runs["value"] in path.parents for path in bound)


def test_the_processing_standard_turns_economics_on_where_a_link_is_declared():
    from types import SimpleNamespace

    from mining_pipeline.core.processing_standard import standard_specification
    from mining_pipeline.engine.workflows.drill_economics import economic_layer

    def laid(targets, **document):
        return standard_specification("drilling.calculate", {"targets": targets, **document})

    link = {"hypotheses": "licence.json"}
    assert laid({"deposit_types": link})["targets"]["deposit_types"]["economics"] == "on"
    assert laid({"deposit_types": None})["targets"]["deposit_types"] is None
    assert "deposit_types" not in laid({})["targets"]
    with pytest.raises(ValueError, match="restates"):
        laid({"deposit_types": {**link, "economics": "on"}})
    with pytest.raises(ValueError, match="standard_exceptions"):
        laid({"deposit_types": {**link, "economics": "off"}})
    reason = "test: the owner reviews the geology alone first"
    spec = laid(
        {"deposit_types": {**link, "economics": "off"}},
        standard_exceptions={"targets.deposit_types.economics": reason},
    )
    off = SimpleNamespace(block=SimpleNamespace(economics="off"))
    layer = economic_layer(SimpleNamespace(spec=spec), off, None, {})  # ty: ignore[invalid-argument-type]
    assert layer is not None and layer.reward is None
    assert layer.record == {"mode": "off", "why": reason}
    assert economic_layer(SimpleNamespace(spec=spec), None, None, {}) is None  # ty: ignore[invalid-argument-type]


def test_the_link_record_says_which_runs_its_declared_prose_names_but_did_not_bind():
    """REL-04: a declared basis is free text and names runs by hand, so after a rebind it names
    the runs it was written for. The record states the lineage from the runs actually bound and
    lists every run the prose names that is not one of them."""

    from mining_pipeline.core.interpretation.deposit_type_link import DepositTypeLink, lineage

    stale = (
        "Each realisation is a deposit of a type drawn by run bkh-deposit-hypotheses-colour6-"
        "20261130-r1's relative weights; each deposit is a draw of run "
        "bkh-deposit-value-holes-20261201-r1's values."
    )
    block = DepositTypeLink.model_validate(
        {
            "hypotheses": "hypotheses.json",
            "hypotheses_run": "hypotheses",
            "value_run": "value",
            "target": {"kind": "area", "name": AREA},
            "include_barren": False,
            "sources": {
                "ip": {
                    "kind": "ip",
                    "groups": {"chargeable": ["chargeable_conductive"]},
                    "basis": "the IP of bkh-ip-3d-bt1a-20261120-r3, as the catalogue reads it",
                }
            },
            "economics": "on",
            "basis": stale,
        }
    )
    bound = lineage(
        block,
        hypotheses_run="bkh-deposit-hypotheses-mag02-20261214-r1",
        value_run="bkh-deposit-value-mag02-20261214-r1",
    )
    assert "bkh-deposit-hypotheses-mag02-20261214-r1" in bound["lineage"]
    assert "bkh-deposit-value-mag02-20261214-r1" in bound["lineage"] and AREA in bound["lineage"]
    assert bound["basis_names_other_runs"] == [
        "bkh-deposit-hypotheses-colour6-20261130-r1",
        "bkh-deposit-value-holes-20261201-r1",
        "bkh-ip-3d-bt1a-20261120-r3",
    ]
    # Prose naming only the bound runs lists none; with economics off no value run is read.
    same = block.model_copy(update={"basis": "weights of bkh-deposit-hypotheses-mag02-20261214-r1"})
    current = lineage(
        same.model_copy(update={"sources": {}}),
        hypotheses_run="bkh-deposit-hypotheses-mag02-20261214-r1",
        value_run=None,
    )
    assert current["basis_names_other_runs"] == []
    assert "no deposit-value run" in current["lineage"]
