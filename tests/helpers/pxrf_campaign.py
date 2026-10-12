"""Shared synthetic fixtures for pxrf campaign tests."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    CampaignSpec,
    Population,
    Source,
)


def export(path, *, values=(10, 30, 0, 200, 5), ids=("A", "A", "B", "502d", "21f")):
    count = len(values)
    frame = pd.DataFrame(
        {
            "Instrument Serial Num": [801119] * count,
            "Reading #": range(1, count + 1),
            "Date": ["2026-09-01"] * count,
            "Time": ["11:00:00"] * count,
            "Units": ["PPM"] * count,
            "Sample ID": ids,
            "Cu Concentration": values,
            "Cu Error1s": [1.0] * count,
            "Easting_UTM49N": [600000.0] * count,
            "Northing_UTM49N": [5400000.0] * count,
        }
    )
    frame.to_excel(path, index=False)
    return frame


def spec_for(tmp_path, *, sources=None, **population):
    if sources is None:
        export(tmp_path / "vanta.xlsx")
        sources = (Source(id="main", path=Path("vanta.xlsx")),)
    return CampaignSpec(
        name="Test campaign",
        epsg=32649,
        input_root=tmp_path,
        elements=("Cu",),
        populations=(
            Population(
                id="area",
                name="Area",
                sources=sources,
                control_codes={"21f": "blank", "502d": "crm"},
                **population,
            ),
        ),
    )
