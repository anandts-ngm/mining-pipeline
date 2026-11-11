"""``assays.process``: every laboratory population of an assay specification, as one run.

Each population is read from its certificates and sample register and judged by its own controls
(``core.geochemistry.assay_populations``), and each element gets its background fence over the
routine results the controls kept. The workflow only orchestrates and writes the tables; a drill
calculation reads the same populations through its surface stage, the geochemistry package
draws this run, and ``pxrf.process`` and the zonation judge pXRF populations against its results
(:func:`laboratory_results`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

__all__ = ["TABLES", "execute", "laboratory_results"]

#: The population tables written, each with a ``population`` column, as ``Assay_<name>.csv``.
TABLES = ("Samples", "QC_Controls", "QC_Batches", "QC_Materials", "QC_Duplicates", "Set_Aside")


def execute(spec_path: Path, output: Path, *, input_root: Path | None = None) -> dict[str, Any]:
    """Write every population of the assay specification at ``spec_path`` into ``output``."""

    from mining_pipeline.core.geochemistry.assay_populations import (
        element_fences,
        load_assay_spec,
        read_assay_population,
        screen_results,
    )
    from mining_pipeline.strict_json import dump_json, finite_or_none

    spec = load_assay_spec(Path(spec_path), input_root=input_root)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    observations, fences, facts = [], [], {}
    tables: dict[str, list[pd.DataFrame]] = {name: [] for name in TABLES}
    for population in spec.populations:
        data = read_assay_population(spec, population)
        fence = element_fences(data.observations, spec.fence_rule)
        kept = data.observations.assign(
            population=population.id, anomalous=screen_results(data.observations, fence)
        )
        fence = fence.assign(population=population.id)
        observations.append(kept)
        fences.append(fence)
        for name in TABLES:
            tables[name].append(data.tables[name].assign(population=population.id))
        facts[population.id] = data.facts | {
            "fences": [
                {
                    "element": element,
                    "method": method,
                    "threshold_ppm": threshold,
                    "reason": reason,
                }
                for element, method, threshold, reason in zip(
                    fence.element, fence.method, fence.threshold_ppm, fence.reason, strict=True
                )
            ]
        }
    _write(output / "Assay_Observations.csv", observations)
    _write(output / "Assay_Fences.csv", fences)
    for name, frames in tables.items():
        _write(output / f"Assay_{name}.csv", frames)
    summary = {"name": spec.name, "epsg": spec.epsg, "populations": facts}
    (output / "Assay_Summary.json").write_text(dump_json(finite_or_none(summary)), encoding="utf-8")
    return {
        "populations": [population.id for population in spec.populations],
        "routine_samples": {key: value["routine_located"] for key, value in facts.items()},
        "qualification": "Laboratory results as the certificates report them, placed and typed "
        "by the declared sample registers; a batch failing a judging control sets its results "
        "of that element and method aside. A fence is a screening level, not a grade.",
    }


def _write(path: Path, frames: list[pd.DataFrame]) -> None:
    frames = [frame for frame in frames if len(frame.columns)]
    table = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if "population" in table:
        table = table[["population", *(c for c in table.columns if c != "population")]]
    table.to_csv(path, index=False)


def laboratory_results(folder: Path):
    """The kept routine results of a finished ``assays.process`` run (its scientific folder) as
    the laboratory reference pXRF populations are judged against
    (``core.geochemistry.pxrf_accuracy.Laboratory``), identifiers read as text."""

    from mining_pipeline.core.geochemistry.pxrf_accuracy import Laboratory
    from mining_pipeline.products.sheet_package import run_folder

    folder, run_id = run_folder(Path(folder), "assays.process", "Assay_Summary.json")
    observations = pd.read_csv(
        folder / "Assay_Observations.csv",
        low_memory=False,
        dtype={"population": str, "sample_id": str, "element": str, "method": str},
    )
    return Laboratory(run_id, observations)
