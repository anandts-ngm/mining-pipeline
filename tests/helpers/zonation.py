"""A small soil pXRF campaign and the zonation run drawn from it.

The soil grid is 12 by 12 stations at 100 m: copper rises eastwards and lead falls northwards
over a steady zinc, so Cu/Zn and Zn/Pb map with skill and the proximity index has highs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


def vanta_export(path: Path, rows) -> None:
    """A Vanta export of ``rows`` (sample id, Cu, Zn, Pb, easting, northing) in ppm."""

    frame = pd.DataFrame(
        {
            "Instrument Serial Num": [801119] * len(rows),
            "Reading #": range(1, len(rows) + 1),
            "Date": ["2026-09-01"] * len(rows),
            "Time": [f"11:{i:02d}:00" for i in range(len(rows))],
            "Units": ["PPM"] * len(rows),
            "Sample ID": [r[0] for r in rows],
            "Cu Concentration": [r[1] for r in rows],
            "Cu Error1s": [1.0] * len(rows),
            "Zn Concentration": [r[2] for r in rows],
            "Zn Error1s": [1.0] * len(rows),
            "Pb Concentration": [r[3] for r in rows],
            "Pb Error1s": [2.0] * len(rows),
            "Easting_UTM49N": [r[4] for r in rows],
            "Northing_UTM49N": [r[5] for r in rows],
        }
    )
    frame.to_excel(path, index=False)


def soil_campaign(root: Path) -> None:
    """The campaign (``pxrf.json``, population ``soil``), its export, a licence around it and
    the laboratory run (``assay_run``, population ``lab_soil``) whose results of the same
    samples agree with the pXRF, so the laboratory gate passes Cu, Zn and Pb."""

    import geopandas as gpd
    from shapely.geometry import box

    from tests.helpers.laboratory import laboratory_run, results

    rng = np.random.default_rng(3)
    rows = []
    for i in range(12):
        for j in range(12):
            east = 600000.0 + i * 100.0
            north = 5400000.0 + j * 100.0
            cu = 20.0 * np.exp(i / 6.0) * rng.lognormal(0, 0.1)
            zn = 50.0 * rng.lognormal(0, 0.1)
            pb = 20.0 * np.exp(-j / 8.0) * rng.lognormal(0, 0.1)
            rows.append((f"S{i:02d}{j:02d}", round(cu, 1), round(zn, 1), round(pb, 1), east, north))
    vanta_export(root / "soil.xlsx", rows)
    laboratory_run(
        root / "assay_run",
        results(
            "lab_soil",
            {
                element: {row[0]: row[column] for row in rows}
                for column, element in ((1, "Cu"), (2, "Zn"), (3, "Pb"))
            },
        ),
    )
    (root / "pxrf.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": "Test",
                "epsg": 32649,
                "elements": ["Cu", "Zn", "Pb"],
                "populations": [
                    {
                        "id": "soil",
                        "name": "Soil",
                        "sources": [{"id": "a", "path": "soil.xlsx"}],
                        "laboratory_populations": ["lab_soil"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]}, geometry=[box(599900, 5399900, 601200, 5401200)], crs=32649
    ).to_file(root / "boundary.gpkg", driver="GPKG")


def zonation_spec() -> dict[str, Any]:
    """A zonation of the soil campaign: Cu/Zn and Zn/Pb, both proximal where high."""

    return {
        "project": "Test",
        "epsg": 32649,
        "boundary": "boundary.gpkg",
        "pxrf_spec": "pxrf.json",
        "input_root": ".",
        "calibration": {"instruments": {"Vanta": "soil"},
                        "basis": "test"},
        "surface": [
            {"population": "soil", "label": "Soil, Vanta", "medium": "soil", "instrument": "Vanta"}
        ],
        "quantities": [
            {"name": "Cu_Zn", "numerator": "Cu", "denominator": "Zn", "proximal": "high",
             "basis": "Cu nearer the source than Zn."},
            {"name": "Zn_Pb", "numerator": "Zn", "denominator": "Pb", "proximal": "high",
             "basis": "Zn nearer the source than Pb."},
        ],
        # On the 100 m test grid: 50 m cells, a variogram to 900 m and no declustering.
        "grid": {"cell_spacing_fraction": 0.5, "max_lag_spacing_factor": 9.0,
                 "declustering_spacing_factor": None, "minimum_index_skill": 0.0,
                 "minimum_index_quantities": 1},
        "standard_exceptions": {
            "grid.cell_spacing_fraction": "a coarse grid keeps the test quick",
            "grid.max_lag_spacing_factor": "the test grid is 1.2 km across",
            "grid.declustering_spacing_factor": "the test grid is regular",
            "grid.minimum_index_skill": "every surface steers the test index",
            "grid.minimum_index_quantities": "the test's two ratios share Zn, so one steers",
        },
    }  # fmt: skip


def zonation_run(root: Path, **changes: Any) -> Path:
    """A finished zonation run of the soil campaign in ``root/zonation_run``, marked as the
    operation's run; ``changes`` replace keys of :func:`zonation_spec`."""

    from mining_pipeline.engine.workflows import geochemical_zonation

    inputs = root / "zonation_inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    soil_campaign(inputs)
    spec = inputs / "zonation.json"
    spec.write_text(json.dumps(zonation_spec() | changes), encoding="utf-8")
    folder = root / "zonation_run"
    geochemical_zonation.execute(
        spec,
        folder,
        data_prefix="T",
        project_name="Test",
        run_id="zonation_run",
        assay_run=inputs / "assay_run",
    )
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.geochemical-zonation"}), encoding="utf-8"
    )
    return folder
