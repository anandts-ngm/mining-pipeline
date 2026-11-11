"""The grade-tonnage reference: sourced, unit-declared, ordered, and reached by every hypothesis."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.economics import grade_tonnage
from mining_pipeline.core.interpretation import deposit_hypotheses

CONFIG = Path(__file__).resolve().parents[1] / "config"
REFERENCE = CONFIG / "methodology" / "grade_tonnage_models.json"
HYPOTHESES = sorted((CONFIG / "interpretation").glob("*_deposit_hypotheses.json"))
#: The standard normal quantile of the 90th percentile: the USGS curves are lognormals, so
#: their printed 10th and 90th percentiles lie this many log standard deviations from the mean.
Z90 = 1.2816


def _document() -> dict:
    return json.loads(REFERENCE.read_text(encoding="utf-8"))


def test_every_model_declares_units_sources_and_increasing_percentiles():
    library = grade_tonnage.load_grade_tonnage(REFERENCE)
    assert {"zn_pb_skarn", "fe_skarn", "polymetallic_veins", "sn_greisen", "w_veins"} <= set(
        library.models
    )
    assert "intrusion_related_gold" in library.no_model
    for model in library.models.values():
        assert model.source in library.sources
        low, middle, high = (model.tonnage.percentiles[name] for name in grade_tonnage.PERCENTILES)
        assert low is not None and middle is not None and high is not None
        assert model.tonnage.unit == "Mt" and 0 < low < middle < high
        for grade in model.grades.values():
            assert grade.unit in grade_tonnage.GRADE_UNITS
            present = [value for value in grade.percentiles.values() if value is not None]
            assert present == sorted(present)
            assert 0 < grade.deposits_reporting <= model.deposits


def test_every_distribution_has_a_ceiling_from_its_largest_deposit_or_the_declared_percentile():
    library = grade_tonnage.load_grade_tonnage(REFERENCE)
    rule = library.document["truncation"]
    found = 0
    for model in library.models.values():
        for item in (model.tonnage, *model.grades.values()):
            ceiling = item.ceiling
            if ceiling.maximum is None:
                assert ceiling.percentile == rule["percentile"], model.key
                continue
            found += 1
            assert ceiling.maximum >= (item.percentiles["p50"] or 0.0) and ceiling.source, model.key
    # Every distribution has its largest deposit transcribed but Sado's Pb and Zn, which
    # Bulletin 1693 draws no figure of.
    assert found == 73


def test_the_share_of_deposits_with_a_by_product_comes_from_the_reported_counts():
    library = grade_tonnage.load_grade_tonnage(REFERENCE)
    skarn = library.models["zn_pb_skarn"]
    assert skarn.share_reporting("Zn") == 1.0
    assert skarn.share_reporting("Ag") == pytest.approx(22 / 34)
    assert library.models["porphyry_cu_general_2008"].share_reporting("Au") == pytest.approx(
        256 / 422
    )


def test_the_printed_percentiles_agree_with_the_lognormal_they_were_drawn_from():
    """A transcription check: Bulletin 1693 draws each tonnage curve, and each grade every
    deposit reports, as the lognormal of its Appendix B mean and standard deviation, so a
    misread label or a misplaced decimal stands out against it."""

    library = grade_tonnage.load_grade_tonnage(REFERENCE)
    checked = 0
    for model in library.models.values():
        statistics = model.tonnage.statistics
        if statistics is not None:
            assert statistics["unit"] == "t"
            for name, z in zip(grade_tonnage.PERCENTILES, (-Z90, 0.0, Z90), strict=True):
                curve = 10 ** (statistics["mean"] + z * statistics["sd"]) / 1e6
                assert model.tonnage.percentiles[name] == pytest.approx(curve, rel=0.05), model.key
                checked += 1
        for commodity, grade in model.grades.items():
            statistics = grade.statistics
            if (
                statistics is None
                or statistics["scale"] != "log10"
                or grade.deposits_reporting != model.deposits
            ):
                continue
            median = 10 ** statistics["mean"]
            assert grade.percentiles["p50"] == pytest.approx(median, rel=0.1), (
                model.key,
                commodity,
            )
            checked += 1
    assert checked > 40


def _drop_percentile_source(document: dict) -> None:
    document["models"]["zn_pb_skarn"]["grades"]["Zn"].pop("percentiles_source")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda doc: doc["models"]["zn_pb_skarn"]["tonnage"].update(p90=0.1), "increase"),
        (lambda doc: doc["models"]["zn_pb_skarn"]["grades"]["Zn"].pop("unit"), "unit"),
        (lambda doc: doc["models"]["fe_skarn"]["tonnage"].update(unit="t"), "unit"),
        (_drop_percentile_source, "percentiles_source"),
        (
            lambda doc: doc["models"]["zn_pb_skarn"]["grades"]["Ag"].update(deposits_reporting=35),
            "more deposits",
        ),
        (
            lambda doc: doc["models"]["zn_pb_skarn"]["grades"]["Ag"].pop(
                "deposits_reporting_source"
            ),
            "deposits_reporting_source",
        ),
        (lambda doc: doc["models"]["zn_pb_skarn"]["tonnage"]["statistics"].pop("source"), "source"),
        (lambda doc: doc["models"]["zn_pb_skarn"].update(source="unknown"), "source"),
        (lambda doc: doc["models"]["zn_pb_skarn"].pop("deposits_source"), "deposits_source"),
        (lambda doc: doc["no_model"]["intrusion_related_gold"].pop("reason"), "reason"),
        (lambda doc: doc.pop("truncation"), "truncation"),
        (lambda doc: doc["truncation"].update(percentile=1.0), "percentile"),
        (lambda doc: doc["truncation"].pop("basis"), "basis"),
        (
            lambda doc: doc["models"]["zn_pb_skarn"]["tonnage"].update(maximum={"value": 1000.0}),
            "maximum source",
        ),
        (
            lambda doc: doc["models"]["zn_pb_skarn"]["tonnage"].update(
                maximum={"value": 0.5, "source": "test"}
            ),
            "not below its printed median",
        ),
    ],
)
def test_an_unsourced_unitless_or_disordered_model_is_refused(change, message):
    document = _document()
    change(document)
    with pytest.raises(ValueError, match=message):
        grade_tonnage.grade_tonnage_from(document)


@pytest.mark.parametrize("path", HYPOTHESES, ids=lambda path: path.stem)
def test_every_hypothesis_maps_to_a_model_or_to_no_model(path):
    model = deposit_hypotheses.load_hypotheses(path)
    library = grade_tonnage.load_grade_tonnage(
        beside(model.document["grade_tonnage_models"], path.parent)
    )
    mapped = grade_tonnage.hypothesis_models(model.hypotheses, library)
    assert set(mapped) == set(model.keys)
    for key, models in mapped.items():
        declared = model.hypotheses[key]["grade_tonnage"]
        assert bool(models) != ("no_model" in declared), key


@pytest.mark.licence_config
def test_the_nergui_undur_hypotheses_map_to_their_deposit_models():
    path = CONFIG / "interpretation" / "nergui_undur_deposit_hypotheses.json"
    model = deposit_hypotheses.load_hypotheses(path)
    library = grade_tonnage.load_grade_tonnage(REFERENCE)
    mapped = {
        key: [item.key for item in models]
        for key, models in grade_tonnage.hypothesis_models(model.hypotheses, library).items()
    }
    assert mapped["skarn_lens"] == ["zn_pb_skarn", "fe_skarn"]
    assert "creede_epithermal_veins" in mapped["epithermal_ag_au"]
    assert mapped["intrusion_related_gold"] == [] and mapped["barren_lithology"] == []
    assert model.hypotheses["intrusion_related_gold"]["grade_tonnage"]["no_model"] in (
        library.no_model
    )


@pytest.mark.licence_config
@pytest.mark.parametrize(
    ("grade_tonnage_block", "message"),
    [
        (None, "maps to no grade-tonnage model"),
        ({"models": ["zn_pb_skarn"]}, "basis"),
        ({"models": ["no_such_model"], "basis": "b"}, "does not hold"),
        ({"models": [], "basis": "b"}, "either"),
        ({"models": ["zn_pb_skarn"], "no_model": "w_greisen", "basis": "b"}, "either"),
        ({"models": [], "no_model": "no_such_entry", "basis": "b"}, "does not hold"),
    ],
)
def test_a_hypothesis_without_a_proper_mapping_is_refused(grade_tonnage_block, message):
    library = grade_tonnage.load_grade_tonnage(REFERENCE)
    item: dict = {"label": "test"}
    if grade_tonnage_block is not None:
        item["grade_tonnage"] = copy.deepcopy(grade_tonnage_block)
    with pytest.raises(ValueError, match=message):
        grade_tonnage.hypothesis_models({"test": item}, library)
