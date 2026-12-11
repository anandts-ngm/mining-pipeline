"""One unit-to-ppm table serves every geochemistry reader, each within its own spellings."""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import units
from mining_pipeline.core.geochemistry.pxrf_campaign import CampaignSpec
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import TableSource
from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import certificates


@pytest.mark.parametrize(
    ("spelling", "factor"),
    [("ppm", 1.0), ("PPM", 1.0), ("mg/kg", 1.0), ("ppb", 0.001), ("%", 1e4), ("wt.%", 1e4)],
)
def test_recognised_spellings_convert_to_ppm(spelling, factor):
    assert units.ppm_per_unit(spelling) == pytest.approx(factor)


def test_a_spelling_outside_a_readers_vocabulary_is_not_a_concentration():
    assert units.ppm_per_unit("g/t") is None
    # SGS certificates write PCT, never wt.%; their reader does not adopt the other dialect.
    assert units.ppm_per_unit("wt.%", accepted={"ppm", "ppb", "%", "pct"}) is None
    assert units.canonical_unit(" WT% ") == "%"
    assert units.canonical_unit("counts") is None


def test_campaign_certificates_convert_by_the_one_table(tmp_path):
    pd.DataFrame(
        [
            {"code": "21f", "element": "Au", "unit": "ppb", "value": 5, "bounded": True},
            {"code": "21f", "element": "Cu", "unit": "wt.%", "value": 0.5, "bounded": False},
        ]
    ).to_csv(tmp_path / "certificates.csv", index=False)
    spec = CampaignSpec.model_validate(
        {
            "name": "Units",
            "epsg": 32647,
            "input_root": str(tmp_path),
            "populations": [{"id": "a", "name": "A", "sources": [{"id": "s", "path": "s.xlsx"}]}],
        }
    ).model_copy(update={"certificates": TableSource(path=tmp_path / "certificates.csv")})

    campaign = {c.element: c for c in certificates(spec)}

    # A bound stays a bound, at its ppm value.
    assert campaign["Au"].value_ppm is None
    assert campaign["Au"].upper_limit_ppm == pytest.approx(0.005)
    assert campaign["Cu"].value_ppm == pytest.approx(5000.0)


def test_grams_per_tonne_is_a_ppm_only_where_a_reader_names_it():
    """Only the historical drill registers write g/t; a pXRF or laboratory reader that meets it
    does not take it as a concentration, and the registers' own vocabulary converts it."""

    assert units.PPM_PER_UNIT["g/t"] == 1.0
    assert units.canonical_unit("g/t") == "ppm"
    assert units.ppm_per_unit("g/t") is None
    assert units.ppm_per_unit("g/t", accepted={"%", "g/t", "ppm"}) == 1.0
