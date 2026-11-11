"""A finished ``assays.process`` run holding given results, the laboratory reference a pXRF
campaign or a zonation is judged against."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd


def laboratory_run(folder: Path, observations: pd.DataFrame) -> Path:
    """``folder`` as an assays run whose kept results are ``observations`` (``population``,
    ``sample_id``, ``element``, ``method``, ``value_ppm``, ``censored``)."""

    folder.mkdir(parents=True, exist_ok=True)
    observations.to_csv(folder / "Assay_Observations.csv", index=False)
    populations = {str(p): {} for p in dict.fromkeys(observations.population)}
    (folder / "Assay_Summary.json").write_text(
        json.dumps({"name": "Laboratory", "epsg": 32649, "populations": populations}),
        encoding="utf-8",
    )
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "assays.process"}), encoding="utf-8"
    )
    return folder


def passing_gate(folder: Path, population: str, elements: list[str]) -> None:
    """A hand-built pXRF run's gate table, its laboratory supporting every one of ``elements``
    of ``population``, as ``pxrf.process`` writes it."""

    pd.DataFrame(
        {
            "element": elements,
            "passes": True,
            "judging_comparisons": 1,
            "pairs": 30,
            "r": 0.95,
            "r2": 0.9025,
            "level": "screening",
            "reason": "r 0.95 (r2 0.90) on 30 pairs (lab IC40A, log10), reaching 0.7",
            "pxrf_population": population,
        }
    ).to_csv(folder / "pXRF_element_gate.csv", index=False)


def results(population: str, readings: dict[str, dict[str, float]], method: str = "IC40A"):
    """Laboratory results of ``population``: ``readings`` maps each element to its value per
    sample id, every one detected."""

    rows = [
        {
            "population": population,
            "sample_id": sample,
            "element": element,
            "method": method,
            "value_ppm": value,
            "censored": False,
        }
        for element, values in readings.items()
        for sample, value in values.items()
    ]
    return pd.DataFrame(rows)
