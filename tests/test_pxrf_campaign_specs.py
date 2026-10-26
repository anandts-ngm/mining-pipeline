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


def test_the_nergui_undur_bruker_areas_are_populations_of_one_calibration_each():
    spec = CampaignSpec.model_validate(load_json(CONFIG / "pxrf" / "nergui_undur.json"))
    populations = {population.id: population for population in spec.populations}
    sant = [populations["sant_geoexploration"], populations["sant_geomining"]]
    assert [p.sources[0].select for p in sant] == [
        {"application": ("GeoExploration",)},
        {"application": ("GeoMining",)},
    ]
    # Calibration bias is judged per instrument, so the GeoMining calibration is its own.
    assert [p.sources[0].instrument for p in sant] == ["Bruker", "Bruker GeoMining"]
    urtiin = populations["urtiin_gol"].sources[0]
    assert urtiin.path.name == "NU26_XRF_Urtiin_gol_QAQC_FIX_20260813.xlsx"
    assert (urtiin.sheet, urtiin.measurement_sheet) == ("Нэгдсэн_хүснэгт", "Бүх_хэмжилт_raw")
