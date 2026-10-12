"""One unit-to-ppm table serves every geochemistry reader, each within its own spellings."""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import qc_controls, units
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


def test_certified_values_and_campaign_certificates_use_the_same_factor(tmp_path):
    register = tmp_path / "journal.xlsx"
    with pd.ExcelWriter(register) as writer:
        pd.DataFrame(
            [{"CRM/Blank code": "OREAS 21f", "Certified value": "Au <5 ppb; Cu 0.5 wt.%"}]
        ).to_excel(writer, sheet_name="03_QAQC_Эталон", index=False, startrow=4)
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

    journal = {c.element: c for c in qc_controls.read_certified_values(register)}
    campaign = {c.element: c for c in certificates(spec)}

    # A bound stays a bound in both readers, at the same ppm value.
    assert journal["Au"].value_ppm is None and campaign["Au"].value_ppm is None
    assert journal["Au"].upper_limit_ppm == pytest.approx(campaign["Au"].upper_limit_ppm)
    assert journal["Au"].upper_limit_ppm == pytest.approx(0.005)
    assert journal["Cu"].value_ppm == pytest.approx(campaign["Cu"].value_ppm)
    assert journal["Cu"].value_ppm == pytest.approx(5000.0)
