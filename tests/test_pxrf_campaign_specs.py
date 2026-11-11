"""The checked-in pXRF campaigns and assay populations are valid and every population named exists.

A drill calculation or a zonation run reads its surface population from a campaign by name, and
finds out only after hours of other stages that the name is wrong or the campaign does not load.
Each specification is loaded as its operation loads it, laid over the processing standard, since
the standard holds the values (bases and tolerances) a licence's file leaves out.
"""

import json
import re
from pathlib import Path

import pytest

from mining_pipeline.core.geochemistry.assay_populations import AssaySpec
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import CampaignSpec
from mining_pipeline.core.geochemistry.pxrf_readers import ControlKind
from mining_pipeline.core.geochemistry.surface_indicators import SurfaceSpec
from mining_pipeline.core.processing_standard import standard_specification

CONFIG = Path(__file__).resolve().parents[1] / "config"
CAMPAIGNS = sorted((CONFIG / "pxrf").glob("*.json"))
ASSAYS = sorted((CONFIG / "assays").glob("*.json"))
DRILLING = sorted((CONFIG / "drilling").glob("*.json"))
CONSUMERS = DRILLING + sorted((CONFIG / "geochemistry").glob("*_zonation.json"))
SPECIFICATIONS = {"pxrf_spec": CampaignSpec, "assay_spec": AssaySpec}


@pytest.mark.parametrize("path", CAMPAIGNS, ids=[path.stem for path in CAMPAIGNS])
def test_a_campaign_specification_validates(path):
    spec = CampaignSpec.load(path)
    for population in spec.populations:
        for source in population.sources:
            if source.sheet is not None and source.native_unit is None:
                pytest.fail(f"{population.id}/{source.id} reads a native table of unknown scale")


@pytest.mark.parametrize("path", ASSAYS, ids=[path.stem for path in ASSAYS])
def test_an_assay_specification_validates(path):
    AssaySpec.load(path)


@pytest.mark.parametrize("path", DRILLING, ids=[path.stem for path in DRILLING])
def test_a_drill_surface_block_reads_each_element_from_one_named_population(path):
    surface = json.loads(path.read_text(encoding="utf-8")).get("surface")
    if surface is not None:
        SurfaceSpec.model_validate(surface)


def _named_populations(document):
    surface = document.get("surface")
    if isinstance(surface, dict):
        for declared in surface["populations"].values():
            for key in SPECIFICATIONS:
                if key in declared:
                    yield key, declared[key], declared["population"]
    elif isinstance(surface, list):
        for item in surface:
            yield "pxrf_spec", document["pxrf_spec"], item["population"]
        for population in document.get("calibration", {}).get("instruments", {}).values():
            yield "pxrf_spec", document["pxrf_spec"], population


@pytest.mark.parametrize("path", CONSUMERS, ids=[path.stem for path in CONSUMERS])
def test_every_population_a_specification_names_exists(path):
    document = json.loads(path.read_text(encoding="utf-8"))
    for key, spec_path, population in _named_populations(document):
        spec = SPECIFICATIONS[key].load(path.parent / spec_path)
        assert population in {p.id for p in spec.populations}, (path.name, population)


@pytest.mark.licence_config
def test_the_nergui_undur_soil_assays_read_each_area_from_its_own_certificates():
    spec = AssaySpec.load(CONFIG / "assays" / "nergui_undur.json")
    populations = {population.id: population for population in spec.populations}
    urtiin, sant = populations["urtiin_gol"], populations["sant"]
    assert [path.name for path in urtiin.certificates] == ["UB125399.CSV", "UB125400.CSV"]
    assert [path.name for path in sant.certificates] == [f"UB12547{n}.CSV" for n in range(6, 10)]
    assert set(urtiin.sample_register.materials.values()) == {"502d", "21f"}
    # The Sant controls are identified by composition only; CRD-A and HIGH-MATRIX match no
    # certificate held and stay unjudged.
    assert sant.sample_register.materials == {"CRD-B": "502d", "LOW-MATRIX": "21f"}
    assert set(urtiin.accepted_failures) == set(sant.accepted_failures) == {"Mo"}


@pytest.mark.licence_config
def test_the_nudengiin_khar_soil_assays_leave_the_pit_contract_jobs_out():
    spec = AssaySpec.load(CONFIG / "assays" / "nudengiin_khar.json")
    jobs = {
        population.id: {path.stem.rsplit("_", 1)[-1] for path in population.certificates}
        for population in spec.populations
    }
    assert jobs["soil_2025"] == {
        *(f"UB11592{n}" for n in range(5, 10)),
        "UB115919",
        "UB115920",
        "UB115921",
        "UB116495",
    }
    # UB117922 and UB117988 are pit intervals of the pit contract, filed beside the soil jobs.
    assert not {"UB117922", "UB117988"} & set().union(*jobs.values())
    assert jobs["soil_2026"] == {"UB124199", "UB124200"}
    assert jobs["channel_2026"] == {"UB124408"}
    assert jobs["rock_chip_2026"] == {"UB124408", "UB125185"}
    # The 2025 rock-chip jobs and their ore-grade re-assays; the continuous sampling is its own job.
    assert jobs["rock_chip_2025"] == {
        "UB115358",
        "UB115512",
        "UB115779",
        "UB115923",
        "UB116153",
        "UB116408",
    }
    assert jobs["continuous_rock_chip_2025"] == {"UB115924"}
    # No register names KH001, L-1 to L-7 or RC0816-RC0822 (UB116778, also filed as Khetsuu
    # Khutul's), so no population reads their jobs.
    assert not {"UB115780", "UB117369", "UB116778"} & set().union(*jobs.values())
    populations = {population.id: population for population in spec.populations}
    # The 2025 rock-chip registers list routine samples only; the reference materials inserted
    # among them are named by no register, so they take no material and judge nothing.
    for name in ("rock_chip_2025", "continuous_rock_chip_2025"):
        register = populations[name].sample_register
        assert set(register.kind_values.values()) == {ControlKind.FIELD}
        assert not register.materials and register.blank_kind is None
    # UB116495 spells SL0740-SL0822 'SL-0740'; the respelling is declared, not guessed.
    rewrite = populations["soil_2025"].sample_register.laboratory_id_rewrite
    assert rewrite is not None and re.fullmatch(rewrite.pattern, "SL-0740")
    # The 2026 registers write a kind for their controls alone.
    assert {
        name for name, population in populations.items() if population.sample_register.blank_kind
    } == {"soil_2026", "channel_2026", "rock_chip_2026", "silicate_2026"}
    # The owner accepts the OREAS 21f Mo and Nb offset in every 2026 batch it judges.
    for name in ("soil_2026", "channel_2026", "rock_chip_2026"):
        assert set(populations[name].accepted_failures) == {"Mo", "Nb"}
    # Duplicates take a parent only where the data justified a rule.
    for name, sample in (("soil_2026", "NK26-120-1SS"), ("channel_2026", "NK26-CH003-08-1")):
        rule = populations[name].sample_register.duplicate_parent_rule
        assert rule is not None and re.fullmatch(rule.pattern, sample)
    assert populations["rock_chip_2026"].sample_register.duplicate_parent_rule is None


@pytest.mark.licence_config
def test_a_control_basis_explains_only_a_declared_control():
    spec = json.loads((CONFIG / "pxrf" / "nudengiin_khar.json").read_text(encoding="utf-8"))
    validated = CampaignSpec.model_validate(standard_specification(CampaignSpec.STANDARD, spec))
    soil = {population.id: population for population in validated.populations}["soil"]
    assert soil.control_aliases["nk26-370-1ss"] == "600c"
    assert "nk26-370-1ss" in soil.control_basis
    declared = next(population for population in spec["populations"] if population["id"] == "soil")
    declared["control_basis"] = {"nk26-999-1ss": "A reading no declaration names."}
    with pytest.raises(ValueError, match="undeclared"):
        CampaignSpec.model_validate(standard_specification(CampaignSpec.STANDARD, spec))


@pytest.mark.licence_config
def test_the_nudengiin_khar_soil_logs_keep_rock_chips_and_rejected_readings_out():
    spec = CampaignSpec.load(CONFIG / "pxrf" / "nudengiin_khar.json")
    soil = {population.id: population for population in spec.populations}["soil"]
    assert len(soil.sources) == 14
    declared = {sample for source in soil.sources for sample in source.unselected_readings}
    assert {name for name in declared if name.casefold().endswith("rc")} == {
        "Nk26-016rc",
        "Nk26-027rc",
        "Nk26-80-1rc",
        "Nk26-85-1rc",
        "Nk26-107-1rc",
        "Nk26-107-2rc",
        "Nk26-113-1rc",
    }
    assert "Nk26-009ss" in declared


@pytest.mark.parametrize("path", CAMPAIGNS, ids=[path.stem for path in CAMPAIGNS])
def test_each_calibration_split_off_a_sheet_is_judged_as_its_own_instrument(path):
    # CRM bias is measured and applied per instrument label, so two calibrations of one sheet
    # under one label would be judged by each other's reference readings.
    spec = CampaignSpec.load(path)
    labels: dict[tuple, list[str | None]] = {}
    for population in spec.populations:
        for source in population.sources:
            if (group := source.selection_group()) is not None:
                labels.setdefault(group, []).append(source.instrument)
    for group, named in labels.items():
        assert len(set(named)) == len(named), (group, named)
