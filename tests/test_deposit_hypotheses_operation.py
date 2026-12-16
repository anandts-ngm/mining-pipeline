"""interpretation.deposit-hypotheses: every area and body of a licence scored end to end from
finished runs, through the registered operation."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.qaqc import Decision

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "config" / "methodology" / "deposit_models.json"
EPSG = 32649
STEM = "Test_licence_Deposit_Hypotheses"


def _polygon(path: Path, geometry) -> Path:
    gpd.GeoDataFrame({"name": [path.stem]}, geometry=[geometry], crs=EPSG).to_file(path)  # ty: ignore[no-matching-overload]
    return path


def _runs(tmp_path: Path) -> dict[str, Any]:
    """Synthetic finished runs from the existing test builders: a magnetic block over a dipping
    sheet and a joint 3-D IP block near 5,000,000 N; a soil assay run, a pXRF run and a 2.5-D IP
    line near 5,400,000 N; and a mineral-systems run with a porphyry block near 5,402,000 N."""

    import geopandas as gpd

    from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
    from mining_pipeline.core.remote_sensing import mineral_systems as ms
    from mining_pipeline.engine.workflows.assay_process import execute as assays
    from mining_pipeline.products import pxrf
    from tests.helpers.assays import laboratory
    from tests.helpers.pxrf_campaign import spec_for
    from tests.test_body_inventory import _write_scope
    from tests.test_deposit_evidence import _ip3d_run
    from tests.test_ip_package import _ip_run
    from tests.test_mineral_systems import CELL, LIBRARY, SIZE, X0, Y1, _scene, _spec

    _write_scope(tmp_path / "magnetics")
    ip3d, _metadata = _ip3d_run(tmp_path)
    line = _ip_run(tmp_path, "L1")
    assays(laboratory(tmp_path / "lab"), tmp_path / "assay_run")
    pxrf_inputs = tmp_path / "pxrf_inputs"
    pxrf_inputs.mkdir()
    pxrf.write_delivery(process_campaign(spec_for(pxrf_inputs)), tmp_path / "pxrf_run")
    scene = tmp_path / "scene"
    scene.mkdir()
    area = gpd.GeoDataFrame(geometry=[box(X0, Y1 - SIZE * CELL, X0 + SIZE * CELL, Y1)], crs=EPSG)  # ty: ignore[no-matching-overload]
    ms.map_mineral_systems(
        _spec(), ms.load_library(LIBRARY), area, _scene(scene), tmp_path / "ms", read_vector=None
    )
    return {
        "magnetic_runs": [str(tmp_path / "magnetics")],
        "ip_volume_runs": [str(ip3d)],
        "ip_runs": [str(line)],
        "assay_runs": [str(tmp_path / "assay_run")],
        "pxrf_runs": [str(tmp_path / "pxrf_run")],
        "mineral_systems_run": str(tmp_path / "ms"),
    }


def _specification(tmp_path: Path) -> Path:
    licence = tmp_path / "test_deposit_priors.json"
    licence.write_text(
        json.dumps(
            {
                "schema": "mining-pipeline.licence-deposit-hypotheses.v1",
                "project": "Test licence",
                "status": "test",
                "basis": "test",
                "catalogue": str(CATALOGUE),
                "models": {
                    key: {"prior": prior, "basis": "test", "basis_kind": ["uninformative"]}
                    for key, prior in (
                        ("porphyry_cu_mo", 0.2),
                        ("cu_au_skarn", 0.15),
                        ("polymetallic_vein", 0.15),
                        ("barren_lithology", 0.5),
                    )
                },
            }
        ),
        encoding="utf-8",
    )
    areas = {
        "Slab": box(599_950, 4_999_950, 600_800, 5_000_650),
        "Soils": box(599_900, 5_399_950, 600_600, 5_400_300),
        "Porphyry": box(600_600, 5_401_950, 601_050, 5_402_400),
    }
    for name, geometry in areas.items():
        _polygon(tmp_path / f"{name}.gpkg", geometry)
    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["γ₂C₂b", "D₁ul", "dpQ₁₋₂"]},
        geometry=[
            box(599_000, 5_399_000, 600_100, 5_401_000),
            box(600_100, 4_999_000, 602_000, 5_403_500),
            box(599_000, 4_999_000, 600_100, 5_001_000),
        ],
        crs=EPSG,
    )
    geology.to_file(tmp_path / "geology.gpkg")
    native = {
        "project": "Test licence",
        "epsg": EPSG,
        "hypotheses": licence.name,
        "detail_areas": [{"name": name, "path": f"{name}.gpkg"} for name in areas],
        "geology": [{"title": "Licence map", "path": "geology.gpkg", "unit": "code"}],
        "rock_units": {
            "units": [
                {"name": "cover", "tokens": ["Q"], "host": None},
                {"name": "granite", "tokens": ["γ"], "host": "felsic_intrusive", "intrusive": True},
                {"name": "volcanic", "tokens": ["D₁ul"], "host": "volcanic"},
            ],
            "basis": "test legend",
        },
        "geochemistry": {
            "soils": ["assay/soil"],
            "rock_chips": ["pxrf/area"],
            "basis": "the laboratory soils, and the pXRF readings as rock chips",
        },
    }
    path = tmp_path / "deposit_hypotheses.json"
    path.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def scored(tmp_path):
    from mining_pipeline.engine.workflows.deposit_hypotheses import execute

    runs = _runs(tmp_path)
    spec = _specification(tmp_path)
    out = tmp_path / "out"
    result = execute(
        spec,
        out,
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
        mineral_systems_run=Path(runs["mineral_systems_run"]),
        magnetic_runs=[Path(p) for p in runs["magnetic_runs"]],
        ip_volume_runs=[Path(p) for p in runs["ip_volume_runs"]],
        ip_runs=[Path(p) for p in runs["ip_runs"]],
    )
    return result, out / "package"


def _table(folder: Path, name: str) -> pd.DataFrame:
    return pd.read_csv(folder / "tables" / f"{name}.csv")


def test_every_area_and_body_is_ranked_from_all_the_evidence_its_runs_hold(scored):
    result, folder = scored
    assert {item["name"] for item in result["areas"]} == {"Slab", "Soils", "Porphyry"}
    assert result["bodies"] >= 2
    rankings = _table(folder, "area_rankings")
    assert set(rankings.target) == {"Slab", "Soils", "Porphyry"}
    for _target, group in rankings.groupby("target"):
        weight = group.relative_weight
        assert weight.sum() == pytest.approx(1.0)
        assert list(group.sort_values("rank").relative_weight) == sorted(weight, reverse=True)
        assert len(group) == 4
        # A model's weighted support ratio against barren ground is its posterior odds over its prior
        # odds against barren ground, so it does not depend on the priors.
        rows = group.set_index("model")
        barren = rows.loc["barren_lithology"]
        assert barren.support_ratio_vs_barren == 1.0
        for key, row in rows.iterrows():
            odds = (row.relative_weight / row.prior) / (barren.relative_weight / barren.prior)
            assert row.support_ratio_vs_barren == pytest.approx(odds), key
    bodies = _table(folder, "body_rankings")
    assert set(bodies.area.dropna()) == {"Slab"}
    observed = _table(folder, "evidence_observed").set_index(["target", "evidence"])
    # Each kind of evidence is read where its runs reach, and only there.
    assert observed.loc[("Slab", "magnetic"), "status"] == "observed"
    # The conductive block is an eighth of the 3-D model under the area, too little to call the
    # area conductive; with no resistor shell drawn the rest is resistive or neutral.
    assert observed.loc[("Slab", "resistivity"), "levels"] == "resistive or neutral"
    assert observed.loc[("Soils", "magnetic"), "status"] == "not observed"
    # The area holds the whole of its IP line, which leaves the line no ground outside the area
    # to judge it against.
    assert observed.loc[("Soils", "ip"), "status"] == "not observed"
    assert "more than half" in str(observed.loc[("Soils", "ip"), "reason"])
    assert observed.loc[("Soils", "resistivity"), "status"] == "not observed"
    assert observed.loc[("Soils", "geochemistry:porphyry_cu_mo"), "status"] == "observed"
    # The rock chips are read apart from the soils, and two chips are too few for percentiles.
    assert observed.loc[("Soils", "rock_geochemistry:porphyry_cu_mo"), "status"] == "not observed"
    assert observed.loc[("Soils", "host_rock"), "levels"] == "felsic_intrusive or volcanic"
    assert observed.loc[("Porphyry", "mineral_system:porphyry"), "levels"] == "expressed"
    assert observed.loc[("Slab", "shape"), "status"] == "not observed"
    # The chargeable block itself is a body, and lies in its run's conductor shell.
    body = observed.reset_index()
    assert "conductive" in set(
        body[(body.kind == "body") & (body.evidence == "resistivity")].levels
    )
    # Each body is scored given what it was drawn for: a magnetic body's magnetic level and a
    # chargeable body's chargeability are its selection, and only a finer level could count.
    drawn = body[(body.kind == "body") & body.drawn_as.notna()].set_index("target")
    assert set(drawn.evidence) == {"magnetic", "ip"}
    assert set(drawn[drawn.evidence == "magnetic"].drawn_as) == {"direct"}
    assert set(drawn[drawn.evidence == "ip"].drawn_as) == {
        "chargeable_conductive or chargeable_resistive"
    }
    # What each model expects stands beside what was observed.
    expected = str(observed.loc[("Soils", "ip"), "expected_by_model"])
    assert "barren_lithology: not_chargeable" in expected


def test_the_contributions_say_what_moved_each_ranking_and_unobserved_evidence_moves_none(scored):
    _result, folder = scored
    contributions = _table(folder, "contributions")
    observed = _table(folder, "evidence_observed")
    unseen = observed[observed.status == "not observed"][["target", "evidence"]]
    joined = contributions.merge(unseen, on=["target", "evidence"])
    assert joined.empty
    porphyry = contributions[contributions.target == "Porphyry"]
    assert len(porphyry) and porphyry.basis.notna().all() and porphyry.group.notna().all()
    scored = observed[(observed.target == "Porphyry") & (observed.status == "observed")]
    assert set(porphyry.evidence) == set(scored.evidence)
    assert scored.weight.between(0.0, 1.0, inclusive="right").all()
    # The satellite systems carry no reliability: each is recorded with the levels it read and
    # set aside, so none moves a ranking.
    systems = observed[
        (observed.target == "Porphyry") & observed.evidence.str.startswith("mineral_system:")
    ]
    assert set(systems.status) == {"set aside"}
    assert systems.levels.notna().all()
    assert systems.reliability.isna().all()
    assert systems.reliability_basis.str.contains("owner's decision").all()
    assert not contributions.evidence.str.startswith("mineral_system:").any()


def test_each_contribution_names_its_group_share_its_support_and_the_model_it_was_read_from(
    scored,
):
    _result, folder = scored
    contributions = _table(folder, "contributions").drop_duplicates(["target", "evidence"])
    observed = _table(folder, "evidence_observed")
    places = zip(observed["target"], observed["evidence"], strict=True)
    reliability = dict(zip(places, observed["reliability"], strict=True))
    keys = zip(contributions["target"], contributions["evidence"], strict=True)
    expected = (
        contributions["group_share"].to_numpy(float)
        * contributions["support_weight"].fillna(1.0).to_numpy(float)
        * pd.Series([reliability[key] for key in keys]).to_numpy(float)
    )
    assert contributions["weight"].to_numpy(float) == pytest.approx(expected)
    magnetic = contributions[contributions.evidence == "magnetic"]
    assert len(magnetic)
    assert magnetic.scored_representation.str.contains("3-D magnetic model").all()


def test_an_areas_observations_are_read_back_and_score_exactly_as_the_run_scored_them(
    scored, tmp_path
):
    """Every consumer of a finished run (the area ranking, the drilled update, the rank
    stability) reads the area's evidence back through the contract: the levels, support,
    source and reliability the run recorded, so the scorer gives back the run's own numbers."""

    from mining_pipeline.core.interpretation import evidence_contract
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.products import deposit_hypotheses

    _result, folder = scored
    (folder.parent / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.deposit-hypotheses"}), encoding="utf-8"
    )
    run = deposit_hypotheses.read_results(folder.parent)
    compiled = run.barren_rows(load_licence(tmp_path / "test_deposit_priors.json"))
    observed = _table(folder, "evidence_observed")
    supported = []
    for area in observed[observed.kind == "area"].target.unique():
        back = run.observations(area)
        rows = observed[(observed.target == area) & (observed.kind == "area")]
        assert {name: item.status for name, item in back.items()} == dict(
            zip(rows.evidence, rows.status, strict=True)
        )
        supported += [item for item in back.values() if item.support is not None]
        found = evidence_contract.score(compiled, back)["probabilities"]
        assert found == pytest.approx(run.posteriors(area, "area"), rel=1e-9)
    assert supported and all(item.source for item in supported)
    assert any(item.support.weight < 1 for item in supported)


def _with_settings(spec: Path, **settings) -> None:
    """Set the evidence settings ``settings`` in the specification ``spec``: one the standard
    sets otherwise named under ``standard_exceptions`` as a run departing from the standard
    must, and one at the standard's value left to it, since a restatement is refused."""

    from mining_pipeline.core.processing_standard import operation_standard

    standard = operation_standard("interpretation.deposit-hypotheses")
    native = json.loads(spec.read_text(encoding="utf-8"))
    exceptions = dict(native.get("standard_exceptions", {}))
    for name, value in settings.items():
        if value == standard[name]:
            native.pop(name, None)
            exceptions.pop(name, None)
        else:
            native[name] = value
            exceptions[name] = "The method before the owner's decision of 15 December 2026."
    native["standard_exceptions"] = exceptions
    spec.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")


def test_a_model_its_run_judged_diagnostic_only_gives_no_evidence(tmp_path):
    from mining_pipeline.engine.workflows.deposit_hypotheses import execute
    from tests.test_deposit_evidence import _ip3d_run

    run, _ = _ip3d_run(tmp_path)
    path = run / "inversion" / "IP_3D" / "IP_3D_Inversion_Metadata_v01.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**metadata, "dc": {"status": "ITERATION_LIMIT"}}), "utf-8")
    spec = _specification(tmp_path)
    native = json.loads(spec.read_text(encoding="utf-8"))
    del native["geochemistry"]
    spec.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    for setting in (False, True):
        _with_settings(spec, resistivity_without_chargeability=setting)
        out = tmp_path / f"out-{setting}"
        result = execute(spec, out, ip_volume_runs=[run])

        folder = out / "package"
        observed = _table(folder, "evidence_observed").set_index(["target", "evidence"])
        assert observed.loc[("Slab", "ip"), "status"] == "not observed"
        assert observed.loc[("Slab", "resistivity"), "status"] == "not observed"
        assert result["bodies"] == 0
        facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
        fit, resistivity = facts["inputs"]["ip_models"]
        assert resistivity["model"] == "resistivity" and resistivity["read"] is False
        assert (fit["read"], fit["decision_use"]) == (False, "diagnostic_only")
        notes = facts["inputs"]["notes"]
        assert any("diagnostic only (DC fit ITERATION_LIMIT" in n for n in notes)
        if setting:
            # Each judged by its own fit and DOI: the DC fit fails both.
            assert resistivity["decision_use"] == "diagnostic_only"
        else:
            # The method before 15 December 2026 admits the resistivity with its model's fits.
            assert "decision_use" not in resistivity


def test_a_withheld_chargeability_fit_is_not_read_and_its_models_resistivity_is(tmp_path):
    from mining_pipeline.engine.workflows.deposit_hypotheses import execute
    from tests.test_deposit_evidence import _ip3d_run

    run, _ = _ip3d_run(tmp_path)
    path = run / "inversion" / "IP_3D" / "IP_3D_Inversion_Metadata_v01.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**metadata, "ip": {"status": "ITERATION_LIMIT"}}), "utf-8")
    spec = _specification(tmp_path)
    native = json.loads(spec.read_text(encoding="utf-8"))
    del native["geochemistry"]
    spec.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    statuses = {}
    for setting in (False, True):
        _with_settings(spec, resistivity_without_chargeability=setting)
        out = tmp_path / f"out-{setting}"
        execute(spec, out, ip_volume_runs=[run])

        folder = out / "package"
        observed = _table(folder, "evidence_observed").set_index(["target", "evidence"])
        # The chargeability its fit failed is read as nothing: not observed, never not
        # chargeable.
        assert observed.loc[("Slab", "ip"), "status"] == "not observed"
        assert pd.isna(observed.loc[("Slab", "ip"), "levels"])
        statuses[setting] = observed.loc[("Slab", "resistivity"), "status"]
        facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
        fit, resistivity = facts["inputs"]["ip_models"]
        assert (fit["read"], fit["decision_use"]) == (False, "diagnostic_only")
        assert resistivity["read"] is setting
    # With the setting the resistivity stands on the DC fit, which reached its target, and its
    # own DOI; the method before 15 December 2026 admits it only with a chargeability fit of its
    # model.
    assert statuses == {False: "not observed", True: "observed"}
    assert resistivity["decision_use"] == "eligible"


def test_the_ownership_rule_is_chosen_in_the_specification_and_recorded(tmp_path):
    from mining_pipeline.engine.workflows.deposit_hypotheses import execute
    from tests.test_deposit_evidence import _ip3d_run

    run, _ = _ip3d_run(tmp_path)
    spec = _specification(tmp_path)
    native = json.loads(spec.read_text(encoding="utf-8"))
    del native["geochemistry"]
    from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSettings

    facts = {}
    for ownership in (None, "off", "reversed"):
        if ownership is not None:
            # A run that departs from the standard (provisional: one model reads a place) says
            # why.
            native["ownership"] = ownership
            native["standard_exceptions"] = {"ownership": "The sensitivity to the rule."}
        spec.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
        out = tmp_path / f"out-{ownership}"
        execute(spec, out, ip_volume_runs=[run])
        path = out / "package" / f"{STEM}_Facts.json"
        settings = json.loads(path.read_text(encoding="utf-8"))["inputs"]["evidence_settings"]
        facts[ownership] = settings["ownership"]
        assert set(settings) == set(EvidenceSettings.model_fields)
    assert facts == {None: "provisional", "off": "off", "reversed": "reversed"}
    native["ownership"] = "provisional"
    spec.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="restates"):
        execute(spec, tmp_path / "out-restated", ip_volume_runs=[run])
    native["ownership"] = "finest cell"
    spec.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="ownership"):
        execute(spec, tmp_path / "out-wrong", ip_volume_runs=[run])


def test_a_run_records_the_vertical_reference_its_body_cells_are_heights_on(tmp_path):
    """GEO-10: a run names the reference its bodies' elevations are on only where every 3-D model
    that gave a body records the same one, so two runs' bodies can be compared on it."""

    from mining_pipeline.engine.workflows.deposit_hypotheses import execute
    from tests.test_deposit_evidence import _ip3d_run

    run, _ = _ip3d_run(tmp_path)
    path = run / "inversion" / "IP_3D" / "IP_3D_Inversion_Metadata_v01.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    spec = _specification(tmp_path)
    native = json.loads(spec.read_text(encoding="utf-8"))
    del native["geochemistry"]
    spec.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    found = {}
    for datum in ("EGM08", "unspecified", None):
        recorded = {**metadata, "vertical_datum": datum} if datum else metadata
        path.write_text(json.dumps(recorded), encoding="utf-8")
        out = tmp_path / f"out-{datum}"
        result = execute(spec, out, ip_volume_runs=[run])

        assert result["bodies"] > 0
        facts = json.loads((out / "package" / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
        found[datum] = facts["vertical_reference"]
        fit = facts["inputs"]["ip_models"][0]
        assert fit["vertical_datum"] == found[datum]
        if found[datum] is None:
            assert "not recorded by" in facts["vertical_reference_basis"]
    assert found == {"EGM08": "EGM2008", "unspecified": None, None: None}


def test_the_reference_of_a_run_s_body_cells_is_the_one_every_body_model_records():
    from mining_pipeline.engine.workflows.deposit_hypotheses import body_vertical_reference

    def model(source, bodies, datum):
        return {"source": source, "bodies": bodies, "vertical_datum": datum}

    assert body_vertical_reference([]) == (None, "no 3-D model gave a body")
    # A model that gave no body, or a 2.5-D line, puts no cell among the bodies.
    reference, basis = body_vertical_reference(
        [model("ip:IP_3D", 3, "EGM2008"), model("mag:block_A", 0, None), {"source": "ip:L1"}]
    )
    assert (reference, basis) == ("EGM2008", "recorded by every 3-D model that gave bodies (1)")
    reference, basis = body_vertical_reference(
        [model("ip:IP_3D", 3, "EGM2008"), model("mag:block_A", 2, None)]
    )
    assert reference is None and "mag:block_A" in basis
    reference, basis = body_vertical_reference(
        [model("ip:IP_3D", 3, "EGM2008"), model("ip2:IP_3D", 1, "EGM96")]
    )
    assert reference is None and "EGM2008, EGM96" in basis


def test_the_outputs_are_a_package_of_layers_tables_facts_and_a_summary(scored):
    _result, folder = scored
    for name in (".gpkg", ".xlsx", ".qgz", "_Facts.json", "_Summary.md", "_Index.json"):
        assert (folder / f"{STEM}{name}").is_file(), name
    areas = gpd.read_file(folder / f"{STEM}.gpkg", layer="areas")
    assert set(areas.target) == {"Slab", "Soils", "Porphyry"}
    assert {"top_model", "top_support_ratio", "top_weight", "leading_deposit_model"} <= set(
        areas.columns
    )
    assert not any("posterior" in column for column in areas.columns)
    assert len(gpd.read_file(folder / f"{STEM}.gpkg", layer="bodies")) >= 2
    # Each model's areas and bodies take the model's own colour, the one every view and sheet
    # draws it in, and barren ground its grey.
    import sqlite3

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.qgis_project import qgis_rgba

    with sqlite3.connect(folder / f"{STEM}.gpkg") as connection:
        styles = dict(connection.execute("SELECT f_table_name, styleQML FROM layer_styles"))
    for layer in ("areas", "bodies"):
        assert qgis_rgba(color_ramps.deposit_colour("porphyry_cu_mo")) in styles[layer]
        assert qgis_rgba(color_ramps.DEPOSIT_BARREN_COLOUR) in styles[layer]
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    assert "owner's review" in facts["catalogue"]["status"]
    assert all(cut["basis"] for cuts in facts["cuts"].values() for cut in cuts.values())
    assert facts["licence"]["priors"]["barren_lithology"]["basis"]
    assert facts["licence"]["priors"]["barren_lithology"]["basis_kind"] == ["uninformative"]
    assert facts["licence"]["barren"] == "barren_lithology"
    ranking = facts["areas"][0]["ranking"]
    assert {"rank", "support_ratio_vs_barren", "relative_weight"} <= set(ranking[0])
    assert "posterior" not in ranking[0]
    roles = {item["population"]: item["role"] for item in facts["inputs"]["populations"]}
    assert roles == {"assay/soil": "soil", "pxrf/area": "rock chip"}
    assert facts["cuts"]["geochemistry"]["rock_family_weight"]["value"] == 0.5
    # No laboratory result supports the pXRF copper, so it is held out of the evidence and the
    # notes say why.
    notes = facts["inputs"]["notes"]
    assert any(n.startswith("pxrf/area: Cu held out by the pXRF laboratory gate") for n in notes)
    assert not any("rock-chip results not judged" in note for note in notes)
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "## Porphyry" in summary and "Not observed" in summary
    # Each model reads as a weighted support ratio against barren ground and a rank; the posterior reads
    # only as a relative weight, conditional on the drafted likelihoods, never as a percentage.
    assert (
        "| Rank | Model | Weighted support ratio against barren ground | Relative weight | Prior |"
        in (summary)
    )
    assert "| Barren rock unit | reference (1) |" in summary
    assert "conditional on the drafted likelihoods" in summary
    assert " %" not in summary.split("## ", 1)[1]
    sheets = pd.ExcelFile(folder / f"{STEM}.xlsx").sheet_names
    assert {"area_rankings", "body_rankings", "evidence_observed", "contributions"} <= set(sheets)


def test_barren_ground_scores_the_maps_by_their_own_shares_and_the_run_keeps_them(scored, tmp_path):
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.products.deposit_hypotheses import read_results

    _result, folder = scored
    facts = json.loads((folder / f"{STEM}_Facts.json").read_text(encoding="utf-8"))
    record = facts["licence"]["barren_from_map"]
    # The test map draws a granite of 1.1 by 2 km and a volcanic strip of 1.9 by 404.5 km; with
    # no licence outline declared, all of it is read.
    assert "over all the ground drawn" in record["source"]
    volcanic, granite = 1_900 * 404_500, 1_100 * 2_000
    assert record["shares"]["host_rock"]["volcanic"] == pytest.approx(
        volcanic / (volcanic + granite)
    )
    contributions = _table(folder, "contributions")
    host = contributions[
        (contributions["evidence"] == "host_rock") & (contributions["model"] == "barren_lithology")
    ]
    assert host["basis"].str.startswith("The licence's own mapped shares").all()
    summary = (folder / f"{STEM}_Summary.md").read_text(encoding="utf-8")
    assert "by the licence's own mapped shares" in summary
    # An operation reading the run scores barren ground as the run did.
    compiled = load_licence(tmp_path / "test_deposit_priors.json")
    (folder.parent / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.deposit-hypotheses"}), encoding="utf-8"
    )
    run = read_results(folder.parent)
    local = run.barren_rows(compiled)
    assert local.model.likelihoods["host_rock"]["barren_lithology"] == pytest.approx(
        record["rows"]["host_rock"]
    )
    assert (
        local.model.likelihoods["host_rock"]["porphyry_cu_mo"]
        == (compiled.model.likelihoods["host_rock"]["porphyry_cu_mo"])
    )


def test_each_bodys_cells_in_its_variants_are_recorded_and_change_no_evidence(
    scored, tmp_path, monkeypatch
):
    """The package records each 3-D body's cells in each of its variants beside its own cells,
    and read back the run holds them; drawn without them, the run scores, ranks and writes every
    table and body cell exactly as it does with them (audit finding GEO-04: a record only)."""

    from mining_pipeline.core.interpretation.body_inventory import VARIANT_CELL_COLUMNS
    from mining_pipeline.engine.workflows import deposit_hypotheses as operation
    from mining_pipeline.products.deposit_hypotheses import read_results

    def read(package: Path):
        (package.parent / "Operation_Facts.json").write_text(
            json.dumps({"operation": "interpretation.deposit-hypotheses"}), encoding="utf-8"
        )
        return read_results(package.parent)

    _result, folder = scored
    run = read(folder)
    table, own = run.body_variant_cells, run.body_cells
    assert table is not None and own is not None
    assert tuple(table.columns) == VARIANT_CELL_COLUMNS
    assert set(table["target"]) == set(own["target"]) and len(set(table["target"])) >= 2
    for _target, part in table.groupby("target"):
        assert "cutoff" in set(part["family"])
        absent = part[~part["present"]]
        assert absent.groupby("variant").size().eq(1).all()
        assert absent["easting"].isna().all() and part[part["present"]]["easting"].notna().all()
        assert part["cell_m"].eq(25.0).all()

    assembled = operation.assemble_evidence

    def without(spec, base, **kwargs: Any):
        kwargs["variants"] = False
        return assembled(spec, base, **kwargs)

    monkeypatch.setattr(operation, "assemble_evidence", without)
    again = tmp_path / "again"
    again.mkdir()
    runs = _runs(again)
    out = again / "out"
    operation.execute(
        _specification(again),
        out,
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
        mineral_systems_run=Path(runs["mineral_systems_run"]),
        magnetic_runs=[Path(p) for p in runs["magnetic_runs"]],
        ip_volume_runs=[Path(p) for p in runs["ip_volume_runs"]],
        ip_runs=[Path(p) for p in runs["ip_runs"]],
    )
    plain = out / "package"
    recorded = read(plain).body_variant_cells
    assert recorded is not None and recorded.empty
    tables = sorted(path.name for path in (folder / "tables").glob("*.csv"))
    assert tables == sorted(path.name for path in (plain / "tables").glob("*.csv"))

    def text(path: Path, root: Path) -> str:
        # The tables name the runs they read by path, and the two runs read copies in two
        # folders.
        found = path.read_text(encoding="utf-8")
        return found.replace(str(root), "<root>").replace(root.as_posix(), "<root>")

    for name in tables:
        assert text(folder / "tables" / name, tmp_path) == text(plain / "tables" / name, again)
    pd.testing.assert_frame_equal(
        pd.read_parquet(folder / f"{STEM}_Body_Cells.parquet"),
        pd.read_parquet(plain / f"{STEM}_Body_Cells.parquet"),
        check_exact=True,
    )


def test_the_licence_project_files_the_package_under_targeting(scored):
    from mining_pipeline.products import licence_project

    _result, folder = scored
    package = licence_project.read_package(folder)
    assert (package.kind, package.category) == ("deposit hypotheses", "Targeting")
    assert package.files() == [f"{STEM}.gpkg"]


def test_the_operation_binds_its_runs_and_specification_and_writes_its_outputs(project, tmp_path):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.deposit_hypotheses import DepositHypothesesSpec
    from mining_pipeline.engine.workflows.operations import resolve_operation

    assert operation_spec("interpretation.deposit-hypotheses").native_keys == set(
        DepositHypothesesSpec.model_fields
    )
    cfg, register, work = project
    runs = _runs(tmp_path)
    spec = _specification(tmp_path)
    invocation = work / "operation.json"
    invocation.write_text(json.dumps({"source_spec": str(spec), "inputs": runs}), encoding="utf-8")
    operation = resolve_operation("interpretation.deposit-hypotheses", invocation)
    operation.bind_context(cfg, register)
    bound = {Path(item.path).resolve() for item in operation.input_candidates() if item.path}
    assert (tmp_path / "test_deposit_priors.json").resolve() in bound
    assert CATALOGUE.resolve() in bound
    assert (tmp_path / "Slab.gpkg").resolve() in bound and (
        tmp_path / "geology.gpkg"
    ).resolve() in bound
    assert (tmp_path / "ms" / "systems" / "porphyry.tif").resolve() in bound
    ctx = RunContext(cfg, register, run_id="operation-test")
    operation.run(ctx)
    assert all(item.decision is Decision.PASS for item in operation.qaqc(ctx).items)
    native = json.loads(spec.read_text(encoding="utf-8"))
    spec.write_text(json.dumps({**native, "score_bodies": True}), encoding="utf-8")
    with pytest.raises(ValueError, match="no consumer reads"):
        resolve_operation("interpretation.deposit-hypotheses", invocation)


def test_a_specification_with_maps_needs_the_table_classing_their_units(tmp_path):
    from mining_pipeline.engine.workflows.deposit_hypotheses import (
        DepositHypothesesSpec,
        execute,
    )

    native = json.loads(_specification(tmp_path).read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="rock_units"):
        DepositHypothesesSpec.model_validate({**native, "rock_units": None})
    with pytest.raises(ValueError, match="at least one finished run"):
        execute(tmp_path / "deposit_hypotheses.json", tmp_path / "out")


#: The evidence settings as the owner's decision of 15 December 2026 set them: the external
#: review's set and CHEM-02 and CHEM-04 on, the rest off.
DECIDED_20261215 = {
    "ownership": "provisional",
    "ground_weighting": True,
    "ip_partial_coverage": True,
    "resistivity_without_chargeability": True,
    "resistivity_sensitivity_floor": True,
    "acquisition_group": True,
    "morphology_group": True,
    "rock_identified_tails": True,
    "pxrf_explained_weight": True,
    "accepted_failures_set_aside": False,
    "exact_coverage": False,
    "geology_support_weight": False,
    "suite_group": False,
}


def test_the_evidence_settings_are_the_owners_of_15_december_in_one_default_for_both_operations():
    """The processing standard holds the evidence settings the owner decided on 15 December
    2026, the same under both operations that read the evidence, each with a basis; every
    default in the code (the settings, the reading rule, the resistivity's floor) is the
    standard's, so a specification that names none reads as the standard says."""

    from mining_pipeline.core.interpretation import deposit_sources
    from mining_pipeline.core.interpretation.evidence_inputs import ReadingRule
    from mining_pipeline.core.processing_standard import operation_standard, processing_standard
    from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSettings

    # The body support's method of record (GEO-07) and the negative support's (HYP-04) are named,
    # not flags; their alternatives stay off.
    expected = DECIDED_20261215 | {"body_support": "model_cell", "negative_support": "value"}
    assert set(EvidenceSettings.model_fields) == set(expected)
    assert EvidenceSettings().evidence_settings() == expected
    sections = processing_standard()["operations"]
    for operation in ("interpretation.deposit-hypotheses", "interpretation.deposit-maps"):
        standard = operation_standard(operation)
        assert {name: standard[name] for name in expected} == expected
        assert set(expected) <= set(sections[operation]["basis"])
    basis = sections["interpretation.deposit-hypotheses"]["basis"]
    undecided = {"exact_coverage", "geology_support_weight", "suite_group"}
    for name in set(DECIDED_20261215) - undecided:
        assert "15 December 2026" in basis[name], name
    assert "provisional" in basis["ownership"].lower()
    assert ReadingRule() == EvidenceSettings().reading_rule()
    assert (
        inspect.signature(deposit_sources.resistivity_keep).parameters["sensitivity_floor"].default
        is None
    )


@pytest.mark.parametrize("name", [n for n, v in DECIDED_20261215.items() if v is True])
def test_a_specification_turning_a_decided_setting_off_says_why_and_one_restating_it_is_refused(
    name,
):
    from mining_pipeline.core.processing_standard import standard_specification

    for operation in ("interpretation.deposit-hypotheses", "interpretation.deposit-maps"):
        with pytest.raises(ValueError, match="standard_exceptions"):
            standard_specification(operation, {name: False})
        with pytest.raises(ValueError, match="restates"):
            standard_specification(operation, {name: True})
        reason = {"standard_exceptions": {name: "An ablation of the setting."}}
        laid = standard_specification(operation, {name: False, **reason})
        assert laid[name] is False
        assert standard_specification(operation, {})[name] is True


def test_a_run_is_scored_again_with_the_dependency_groups_its_specification_applied(tmp_path):
    from mining_pipeline.core.interpretation import evidence_contract
    from mining_pipeline.products.deposit_hypotheses import HypothesesRun
    from tests.test_deposit_evidence import CUTS

    def run(facts):
        return HypothesesRun(tmp_path, "run", facts, pd.DataFrame(), None, None)

    assert run({}).scored_as(CUTS).dependence == frozenset()
    settings = {"acquisition_group": True, "morphology_group": False, "ownership": "off"}
    found = run({"inputs": {"evidence_settings": settings}}).scored_as(CUTS)
    assert found.dependence == frozenset({evidence_contract.ACQUISITION})
    settings["morphology_group"] = True
    found = run({"inputs": {"evidence_settings": settings}}).scored_as(CUTS)
    assert found.dependence == {evidence_contract.ACQUISITION, evidence_contract.MORPHOLOGY}
