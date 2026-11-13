"""Small finished runs for the operations that read a licence's deposit hypotheses: a licence
file, a catalogue that names a grade-tonnage library of the test's own, a deposit-hypotheses run
written by its own product writer, and a drillhole database run of three holes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from shapely.geometry import box

ROOT = Path(__file__).resolve().parents[2]
CATALOGUE = ROOT / "config" / "methodology" / "deposit_models.json"
LIBRARY = ROOT / "config" / "methodology" / "mineral_systems.json"
EPSG = 32649


def licence(folder: Path, priors: dict[str, float], catalogue: Path = CATALOGUE) -> Path:
    path = folder / "test_deposit_priors.json"
    path.write_text(
        json.dumps(
            {
                "schema": "mining-pipeline.licence-deposit-hypotheses.v1",
                "project": "Test licence",
                "status": "test",
                "basis": "test",
                "catalogue": str(catalogue),
                "models": {
                    key: {"prior": p, "basis": "test", "basis_kind": ["uninformative"]}
                    for key, p in priors.items()
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def _distribution(unit, p10, p50, p90, source="Figure 1", **extra) -> dict[str, Any]:
    return {"unit": unit, "p10": p10, "p50": p50, "p90": p90, "percentiles_source": source, **extra}


def grade_tonnage_document() -> dict[str, Any]:
    """Three models under the keys the catalogue names for its porphyry Cu-Mo and polymetallic
    vein models, with test numbers: a large low-grade pit model and two small rich vein models,
    one with a by-product a third of its deposits report, given by Appendix-B-like statistics."""

    def grade(unit, p10, p50, p90, reporting, **extra):
        return {
            **_distribution(unit, p10, p50, p90, **extra),
            "deposits_reporting": reporting,
            "deposits_reporting_source": "test count",
        }

    def model(label, tonnage, grades, deposits=30):
        return {
            "label": label,
            "usgs_model": "test",
            "source": "test",
            "citation": "test",
            "deposits": deposits,
            "deposits_source": "test",
            "tonnage": _distribution("Mt", *tonnage),
            "grades": grades,
        }

    pit = model("pit", (50.0, 200.0, 800.0), {"Cu": grade("%", 0.3, 0.5, 0.8, 30)})
    # The pit's largest deposit is recorded; every other ceiling is the declared percentile.
    pit["tonnage"]["maximum"] = {"value": 5000.0, "source": "test largest deposit"}
    return {
        "schema": "mining-pipeline.grade-tonnage-models.v2",
        "status": "test numbers",
        "truncation": {"percentile": 0.99, "basis": "test"},
        "sources": {"test": {"citation": "test", "url": "https://example.org"}},
        "models": {
            "porphyry_cu_mo_2008": pit,
            "polymetallic_veins": model(
                "vein",
                (0.01, 0.1, 1.0),
                {
                    "Ag": grade("g/t", 100.0, 400.0, 1600.0, 30),
                    "Pb": grade(
                        "%",
                        None,
                        None,
                        8.0,
                        10,
                        statistics={
                            "scale": "log10",
                            "unit": "%",
                            "mean": 0.6,
                            "sd": 0.3,
                            "source": "test",
                        },
                    ),
                },
            ),
            "polymetallic_replacement": model(
                "replacement", (0.2, 1.0, 5.0), {"Pb": grade("%", 1.0, 4.0, 12.0, 30)}
            ),
        },
        "no_model": {
            "intrusion_related_gold": {"label": "IRG", "reason": "no published model"},
            "not_a_deposit": {"label": "barren", "reason": "holds no deposit"},
        },
    }


def catalogue_with_library(folder: Path, document: dict[str, Any] | None = None) -> Path:
    """The repository's catalogue, copied beside a grade-tonnage library of test numbers."""

    library = folder / "grade_tonnage_models.json"
    library.write_text(json.dumps(document or grade_tonnage_document()), encoding="utf-8")
    catalogue = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    catalogue["mineral_systems"] = str(LIBRARY)
    catalogue["grade_tonnage_models"] = library.name
    path = folder / "deposit_models.json"
    path.write_text(json.dumps(catalogue, ensure_ascii=False), encoding="utf-8")
    return path


def hypotheses_run(folder: Path, licence_path: Path, targets, selected=None) -> Path:
    """A deposit-hypotheses run of ``targets`` (``(kind, name, area, polygon, top, base,
    {evidence: levels})``), written by the operation's own product writer, with the operation
    facts a sealed run carries. ``selected`` names, for a body, the kind of evidence it was
    drawn for and the levels that implies; what it shows of that kind is scored given them, as
    the operation scores it."""

    from mining_pipeline.core.interpretation.deposit_evidence import (
        Observation,
        Target,
        given_selection,
        score,
    )
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.products.deposit_hypotheses import write_results

    compiled = load_licence(licence_path)
    results = []
    for kind, name, area, polygon, top, base, levels in targets:
        observations = {key: Observation(tuple(value), "test") for key, value in levels.items()}
        drawn_for = (selected or {}).get(name, {})
        for drawn, drawn_levels in drawn_for.items():
            if drawn in observations:
                observations[drawn] = given_selection(observations[drawn], drawn, drawn_levels)
        target = Target(
            f"{kind}:{name}",
            kind,
            name,
            area,
            polygon,
            top,
            base,
            {"method": "test"},
            selected=drawn_for,
        )
        results.append((target, observations, score(compiled, observations)))
    folder.mkdir(parents=True, exist_ok=True)
    write_results(
        folder,
        project="Test licence",
        epsg=EPSG,
        compiled=compiled,
        results=results,
        provenance=([], []),
        record={},
    )
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.deposit-hypotheses"}), encoding="utf-8"
    )
    return folder


AREA = box(684_000, 5_451_000, 688_000, 5_454_000)


def _readings(hole: str, depths, values: dict[str, float], seed: int) -> list[dict]:
    rng = np.random.default_rng(seed)
    rows = []
    for depth in depths:
        for element, centre in values.items():
            rows.append(
                {
                    "hole_id": hole,
                    "depth_m": float(depth),
                    "element": element,
                    "value_ppm": float(rng.lognormal(np.log(centre), 0.2)),
                    "censored": False,
                    "detection_limit_ppm": np.nan,
                    "scale": "Vanta T",
                }
            )
    return rows


def database_run(folder: Path) -> Path:
    """A ``drilling.database`` run of three holes: SKARN logs skarn under granodiorite with
    magnetite, sulphide and skarn alteration and carries Zn, Pb and Fe; GRANITE logs barren
    granodiorite with silica; BLIND has no log, only core pXRF and a rock class. Every hole's Mo
    is read but is declared unusable, and its W lies below a limit far above any fence."""

    csv = folder / "csv"
    csv.mkdir(parents=True)
    collars = pd.DataFrame(
        {
            "hole_id": ["SKARN", "GRANITE", "BLIND"],
            "easting": [685_000.0, 686_000.0, 687_000.0],
            "northing": [5_452_000.0, 5_452_500.0, 5_453_000.0],
            "elevation_m": [900.0, 920.0, 940.0],
            "azimuth_deg": [90.0, 90.0, 90.0],
            "dip_deg": [90.0, 60.0, 60.0],
            "length_m": [100.0, 100.0, 100.0],
        }
    )
    collars.to_csv(csv / "Collars.csv", index=False)
    classes = []
    for hole in ("SKARN", "GRANITE", "BLIND"):
        for start in range(0, 100, 2):
            skarn = hole == "SKARN" and start < 50
            classes.append(
                {
                    "hole_id": hole,
                    "from_m": float(start),
                    "to_m": float(start + 2),
                    "logged_code": None if hole == "BLIND" else ("SK" if skarn else "GD"),
                    "rock_class": "skarn" if skarn else "granitoid",
                }
            )
    pd.DataFrame(classes).to_csv(csv / "pXRF_Rock_Classes.csv", index=False)
    features = []
    for hole in ("SKARN", "GRANITE"):
        for start in range(0, 100, 5):
            skarn = hole == "SKARN" and start < 50
            levels = {
                "magnetite": 3 if skarn else 0,
                "pyrite": 2 if skarn else 0,
                "chlorite": 2 if skarn else 0,
                "epidote": 2 if skarn else 0,
                "carbonate": 2 if skarn else 0,
                "hematite": 2 if skarn else 0,
                "silica": 0 if skarn else 2,
                "sericite": 0,
                "clay": 0,
            }
            features += [
                {
                    "hole_id": hole,
                    "from_m": float(start),
                    "to_m": float(start + 5),
                    "feature": feature,
                    "group": "test",
                    "intensity": level,
                    "level": "test",
                    "source_column": feature,
                }
                for feature, level in levels.items()
            ]
    pd.DataFrame(features).to_csv(csv / "Log_Features.csv", index=False)
    background = {"Zn": 80.0, "Pb": 15.0, "Fe": 30_000.0, "Cu": 30.0, "Cd": 1.0, "Mo": 5.0}
    rich = {"Zn": 4_000.0, "Pb": 600.0, "Fe": 250_000.0, "Cu": 30.0, "Cd": 1.0, "Mo": 5.0}
    rows = _readings("SKARN", np.arange(0.5, 50, 1), rich, 1)
    rows += _readings("SKARN", np.arange(50.5, 100, 1), background, 2)
    rows += _readings("GRANITE", np.arange(0.5, 100, 1), background, 3)
    rows += _readings("BLIND", np.arange(0.5, 100, 1), background, 4)
    for hole in ("SKARN", "GRANITE", "BLIND"):
        for depth in np.arange(0.5, 100, 1):
            rows.append(
                {
                    "hole_id": hole,
                    "depth_m": float(depth),
                    "element": "W",
                    "value_ppm": 40.0 if depth < 3 else np.nan,
                    "censored": depth >= 3,
                    "detection_limit_ppm": np.nan if depth < 3 else 1_000.0,
                    "scale": "Vanta T",
                }
            )
    pd.DataFrame(rows).to_csv(csv / "pXRF_Reference_Scale.csv", index=False)
    (folder / "Drillhole_Database.json").write_text(
        json.dumps({"project": "Test licence", "holes": [], "core_pxrf": {"reference": "Vanta T"}}),
        encoding="utf-8",
    )
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.database"}), encoding="utf-8"
    )
    return folder
