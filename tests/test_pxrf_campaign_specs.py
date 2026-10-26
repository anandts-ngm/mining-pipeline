"""The checked-in pXRF campaigns are valid and every population a specification names exists.

A drill calculation or a zonation run reads its surface population from a campaign by name, and
finds out only after hours of other stages that the name is wrong or the campaign does not load.
"""

import json
from pathlib import Path

import pytest

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import CampaignSpec
from mining_pipeline.strict_json import load_json

CONFIG = Path(__file__).resolve().parents[1] / "config"
CAMPAIGNS = sorted((CONFIG / "pxrf").glob("*.json"))
CONSUMERS = sorted((CONFIG / "drilling").glob("*.json")) + sorted(
    (CONFIG / "geochemistry").glob("*_zonation.json")
)


@pytest.mark.parametrize("path", CAMPAIGNS, ids=[path.stem for path in CAMPAIGNS])
def test_a_campaign_specification_validates(path):
    spec = CampaignSpec.model_validate(load_json(path))
    for population in spec.populations:
        for source in population.sources:
            if source.sheet is not None and source.native_unit is None:
                pytest.fail(f"{population.id}/{source.id} reads a native table of unknown scale")


def _named_populations(document):
    surface = document.get("surface")
    if isinstance(surface, dict):
        yield surface["pxrf_spec"], surface["population"]
    elif isinstance(surface, list):
        for item in surface:
            yield document["pxrf_spec"], item["population"]
        for population in document.get("calibration", {}).get("instruments", {}).values():
            yield document["pxrf_spec"], population


@pytest.mark.parametrize("path", CONSUMERS, ids=[path.stem for path in CONSUMERS])
def test_every_population_a_specification_names_exists(path):
    document = json.loads(path.read_text(encoding="utf-8"))
    for campaign_path, population in _named_populations(document):
        campaign = CampaignSpec.model_validate(load_json(path.parent / campaign_path))
        assert population in {p.id for p in campaign.populations}, (path.name, population)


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
