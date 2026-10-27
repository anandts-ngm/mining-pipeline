"""The checked-in pXRF campaigns and assay populations are valid and every population named exists.

A drill calculation or a zonation run reads its surface population from a campaign by name, and
finds out only after hours of other stages that the name is wrong or the campaign does not load.
"""

import json
from pathlib import Path

import pytest

from mining_pipeline.core.geochemistry.assay_populations import AssaySpec
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import CampaignSpec
from mining_pipeline.core.geochemistry.surface_indicators import SurfaceSpec
from mining_pipeline.strict_json import load_json

CONFIG = Path(__file__).resolve().parents[1] / "config"
CAMPAIGNS = sorted((CONFIG / "pxrf").glob("*.json"))
ASSAYS = sorted((CONFIG / "assays").glob("*.json"))
DRILLING = sorted((CONFIG / "drilling").glob("*.json"))
CONSUMERS = DRILLING + sorted((CONFIG / "geochemistry").glob("*_zonation.json"))
SPECIFICATIONS = {"pxrf_spec": CampaignSpec, "assay_spec": AssaySpec}


@pytest.mark.parametrize("path", CAMPAIGNS, ids=[path.stem for path in CAMPAIGNS])
def test_a_campaign_specification_validates(path):
    spec = CampaignSpec.model_validate(load_json(path))
    for population in spec.populations:
        for source in population.sources:
            if source.sheet is not None and source.native_unit is None:
                pytest.fail(f"{population.id}/{source.id} reads a native table of unknown scale")


@pytest.mark.parametrize("path", ASSAYS, ids=[path.stem for path in ASSAYS])
def test_an_assay_specification_validates(path):
    AssaySpec.model_validate(load_json(path))


@pytest.mark.parametrize("path", DRILLING, ids=[path.stem for path in DRILLING])
def test_a_drill_surface_block_reads_each_element_from_one_named_population(path):
    surface = json.loads(path.read_text(encoding="utf-8")).get("surface")
    if surface is not None:
        SurfaceSpec.model_validate(surface)


@pytest.mark.parametrize("path", DRILLING, ids=[path.stem for path in DRILLING])
def test_a_drill_surface_element_is_one_its_pxrf_campaign_reads(path):
    # The surface stage refuses an element its campaign does not read, but only after the
    # holes and geology stages have run; the campaign's element list is known beforehand.
    surface = json.loads(path.read_text(encoding="utf-8")).get("surface")
    if surface is None:
        return
    plan = SurfaceSpec.model_validate(surface)
    for key, declared in plan.populations.items():
        if declared.pxrf_spec is None:
            continue
        campaign = CampaignSpec.model_validate(load_json(path.parent / declared.pxrf_spec))
        unread = set(plan.elements_of(key)) - set(campaign.elements)
        assert not unread, (path.name, key, sorted(unread))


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
        spec = SPECIFICATIONS[key].model_validate(load_json(path.parent / spec_path))
        assert population in {p.id for p in spec.populations}, (path.name, population)


def test_the_nergui_undur_soil_assays_read_each_area_from_its_own_certificates():
    spec = AssaySpec.model_validate(load_json(CONFIG / "assays" / "nergui_undur.json"))
    populations = {population.id: population for population in spec.populations}
    urtiin, sant = populations["urtiin_gol"], populations["sant"]
    assert [path.name for path in urtiin.certificates] == ["UB125399.CSV", "UB125400.CSV"]
    assert [path.name for path in sant.certificates] == [f"UB12547{n}.CSV" for n in range(6, 10)]
    assert set(urtiin.sample_register.materials.values()) == {"502d", "21f"}
    # The Sant controls are identified by composition only; CRD-A and HIGH-MATRIX match no
    # certificate held and stay unjudged.
    assert sant.sample_register.materials == {"CRD-B": "502d", "LOW-MATRIX": "21f"}
    assert set(urtiin.accepted_failures) == set(sant.accepted_failures) == {"Mo"}


@pytest.mark.parametrize("path", CAMPAIGNS, ids=[path.stem for path in CAMPAIGNS])
def test_each_calibration_split_off_a_sheet_is_judged_as_its_own_instrument(path):
    # CRM bias is measured and applied per instrument label, so two calibrations of one sheet
    # under one label would be judged by each other's reference readings.
    spec = CampaignSpec.model_validate(load_json(path))
    labels: dict[tuple, list[str | None]] = {}
    for population in spec.populations:
        for source in population.sources:
            if (group := source.selection_group()) is not None:
                labels.setdefault(group, []).append(source.instrument)
    for group, named in labels.items():
        assert len(set(named)) == len(named), (group, named)
