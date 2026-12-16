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


def hypotheses_run(
    folder: Path,
    licence_path: Path,
    targets,
    selected=None,
    cells=None,
    project: str = "Test licence",
    models=None,
    epsg: int = EPSG,
    variant_cells=(),
    vertical_reference: tuple[str | None, str] = (None, "the test's models record none"),
) -> Path:
    """A deposit-hypotheses run of ``targets`` (``(kind, name, area, polygon, top, base,
    {evidence: levels})``), written by the operation's own product writer, with the operation
    facts a sealed run carries. ``selected`` names, for a body, the kind of evidence it was
    drawn for and the levels that implies; what it shows of that kind is scored given them, as
    the operation scores it. ``cells`` gives a body its own cells, by name: the cell centres
    (easting, northing, elevation), their size and, optionally, each centre's depth below
    ground; a body it does not name has none. ``project`` names the licence the run records and
    ``epsg`` its coordinate system, ``vertical_reference`` the reference its body cells'
    elevations are heights on, with its basis. ``models`` gives a body, by name, the method and model key
    the operation records for the model it drew the body from; a body it does not name has the
    method ``test`` and none. ``variant_cells`` are the bodies' cells in their variants
    (``body_inventory.VARIANT_CELL_COLUMNS``), as the package records them."""

    from mining_pipeline.core.interpretation.evidence_inputs import Target

    held = cells or {}
    recorded = models or {}
    return _scored_run(
        folder,
        licence_path,
        [
            (
                Target(
                    f"{kind}:{name}",
                    kind,
                    name,
                    area,
                    polygon,
                    top,
                    base,
                    dict(zip(("method", "model"), recorded[name], strict=True))
                    if name in recorded
                    else {"method": "test"},
                    points=held[name][0] if name in held else None,
                    cell_m=held[name][1] if name in held else 0.0,
                    selected=(selected or {}).get(name, {}),
                    depths=held[name][2] if len(held.get(name, ())) > 2 else None,
                ),
                levels,
            )
            for kind, name, area, polygon, top, base, levels in targets
        ],
        project,
        epsg,
        variant_cells,
        vertical_reference,
    )


def body_hypotheses_run(
    folder: Path,
    licence_path: Path,
    *,
    magnetic_runs=(),
    ip_volume_runs=(),
    areas=(),
    levels: dict[str, dict[str, list[str]]],
) -> Path:
    """A deposit-hypotheses run of ``areas`` (name, polygon) and of the bodies the operation
    draws in ``magnetic_runs`` and ``ip_volume_runs`` (its own readers), each body named and
    assigned to the area its footprint shares most, as the operation names and assigns it; each
    target scored on ``levels`` (by area name or body id, ``{evidence: levels}``), a body given
    what it was drawn for."""

    import math
    from dataclasses import replace

    from mining_pipeline.core.interpretation.deposit_sources import body_target
    from mining_pipeline.core.interpretation.evidence_inputs import AREA, Target
    from mining_pipeline.engine.workflows.deposit_hypotheses import read_ip, read_magnetics

    notes: list[str] = []
    _cells, magnetic, _facts = read_magnetics(magnetic_runs, ("SCALAR",), notes)
    _cells, _resistivity, electrical, _facts = read_ip(ip_volume_runs, (), EPSG, notes)
    scored = [
        (Target(f"area:{name}", AREA, name, name, polygon, 0.0, math.inf), levels.get(name, {}))
        for name, polygon in areas
    ]
    for label, run_id, body in (*magnetic, *electrical):
        target = body_target(body, f"body:{label}/{body.body_id}", None)
        shared = max(
            ((target.footprint.intersection(polygon).area, name) for name, polygon in areas),
            default=(0.0, None),
        )
        target = replace(
            target, name=f"{run_id} {body.body_id}", area=shared[1] if shared[0] > 0 else None
        )
        scored.append((target, levels.get(body.body_id, {})))
    return _scored_run(folder, licence_path, scored)


def _scored_run(
    folder: Path,
    licence_path: Path,
    targets,
    project: str = "Test licence",
    epsg: int = EPSG,
    variant_cells=(),
    vertical_reference: tuple[str | None, str] = (None, "the test's models record none"),
) -> Path:
    """A deposit-hypotheses run of ``targets`` (each a ``Target`` with ``{evidence: levels}``),
    what a body shows of the kind of evidence it was drawn for scored given its selection, as the
    operation scores it, written by the operation's own product writer with the operation facts a
    sealed run carries."""

    from mining_pipeline.core.interpretation.deposit_evidence import (
        given_selection,
    )
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.interpretation.evidence_contract import (
        Observation,
        score,
    )
    from mining_pipeline.products.deposit_hypotheses import write_results

    compiled = load_licence(licence_path)
    results = []
    for target, levels in targets:
        observations = {key: Observation(tuple(value), "test") for key, value in levels.items()}
        for drawn, drawn_levels in target.selected.items():
            if drawn in observations:
                observations[drawn] = given_selection(observations[drawn], drawn, drawn_levels)
        results.append((target, observations, score(compiled, observations)))
    folder.mkdir(parents=True, exist_ok=True)
    write_results(
        folder,
        project=project,
        epsg=epsg,
        compiled=compiled,
        results=results,
        provenance=([], []),
        record={},
        vertical_reference=vertical_reference,
        variant_cells=variant_cells,
    )
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.deposit-hypotheses"}), encoding="utf-8"
    )
    return folder


AREA = box(684_000, 5_451_000, 688_000, 5_454_000)


#: What every core pXRF reading of the database run records besides its value: read by the
#: reference instrument itself, so on its scale without conversion.
READING = {
    "scale": "Vanta T",
    "instrument": "Vanta T",
    "mode": "GeoChem",
    "source_file": "core.csv",
    "converted": False,
    "conversion_factor": 1.0,
    "conversion_log_sd": 0.0,
}


def _readings(hole: str, depths, values: dict[str, float], seed: int) -> list[dict]:
    rng = np.random.default_rng(seed)
    rows = []
    for depth in depths:
        for element, centre in values.items():
            rows.append(
                {
                    "hole_id": hole,
                    "sample_id": f"{hole}-{depth:g}",
                    "depth_m": float(depth),
                    "element": element,
                    "value_ppm": float(rng.lognormal(np.log(centre), 0.2)),
                    "censored": False,
                    "detection_limit_ppm": np.nan,
                }
                | READING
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
            "position_sd_m": [5.0, 5.0, 5.0],
            "elevation_sd_m": [3.0, 3.0, 3.0],
            "position_basis": ["set-out collar, not surveyed"] * 3,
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
                    "sample_id": f"{hole}-{depth:g}",
                    "depth_m": float(depth),
                    "element": "W",
                    "value_ppm": 40.0 if depth < 3 else np.nan,
                    "censored": depth >= 3,
                    "detection_limit_ppm": np.nan if depth < 3 else 1_000.0,
                }
                | READING
            )
    pd.DataFrame(rows).to_csv(csv / "pXRF_Reference_Scale.csv", index=False)
    (folder / "Drillhole_Database.json").write_text(
        json.dumps({"project": "Test licence", "holes": [], "core_pxrf": {"reference": "Vanta T"}}),
        encoding="utf-8",
    )
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.database"}), encoding="utf-8"
    )
    holes = [
        {"hole_id": hole, "core_pxrf": True, "pxrf_maximum_spacing_m": 1.0}
        for hole in ("SKARN", "GRANITE", "BLIND")
    ]
    (folder / "Operation_Native_Spec.json").write_text(
        json.dumps(
            {
                "project": "Test licence",
                "composite_length_m": 2.0,
                "minimum_coverage": 0.5,
                "holes": holes,
            }
        ),
        encoding="utf-8",
    )
    return folder


def deposit_maps_run(
    folder: Path,
    bounds: tuple[float, float, float, float],
    models: tuple[str, ...] = ("porphyry_cu_mo",),
    *,
    epsg: int = EPSG,
    barren: str = "barren_lithology",
    cell: float = 50.0,
) -> Path:
    """A deposit-maps run over ``bounds`` (west, south, east, north) as the operation records it
    (``Deposit_Maps.json``, its rasters under ``package/rasters``): each of ``models``' log10
    support ratios against the others and against barren ground and its relative weight, barren
    ground's weight, the model ranked first and the families observing each cell. The grid's
    northern row is outside the licence: no value, no class."""

    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.deposit_maps import NO_EVIDENCE, OUTSIDE

    catalogue = json.loads(CATALOGUE.read_text(encoding="utf-8"))["models"]
    west, south, east, north = bounds
    width, height = int(round((east - west) / cell)), int(round((north - south) / cell))
    profile = {
        "driver": "GTiff", "width": width, "height": height, "count": 1,
        "crs": f"EPSG:{epsg}", "transform": from_origin(west, north, cell, cell),
    }  # fmt: skip
    rasters = folder / "package" / "rasters"
    rasters.mkdir(parents=True)

    def written(name: str, values: np.ndarray, dtype: str, nodata) -> str:
        with rasterio.open(rasters / name, "w", dtype=dtype, nodata=nodata, **profile) as target:
            target.write(values.astype(dtype), 1)
        return f"package/rasters/{name}"

    ramp = np.linspace(-3.0, 3.0, width)[None, :].repeat(height, axis=0)
    ramp[0] = np.nan
    factor = color_ramps.quantity_style("log10_support_ratio", unit="log10", signed=True)
    styles = {
        "against_others": (factor, (-2.0, 2.0)),
        "against_barren": (factor, (-2.0, 2.0)),
        "weight": (color_ramps.quantity_style("relative_weight", unit="1"), (0.0, 1.0)),
    }
    record: dict[str, Any] = {}
    for model in (*models, barren):
        for quantity, (style, limits) in styles.items():
            if model == barren and quantity != "weight":
                continue
            values = ramp if quantity != "weight" else (ramp + 3.0) / 6.0
            record.setdefault(model, {})[quantity] = {
                "path": written(f"{model}_{quantity}.tif", values, "float32", float("nan")),
                "colour_scale": color_ramps.resolve_scale(style, values, limits=limits).as_dict(),
            }
    leading = np.where(ramp > 0, 1, 0)
    leading[:, :2] = NO_EVIDENCE
    leading[0] = OUTSIDE
    families = np.clip(np.round(np.nan_to_num(ramp) + 3.0), 0, 7)
    families[0] = OUTSIDE
    record["coverage"] = {
        "leading_model": written("leading_model.tif", leading, "uint8", OUTSIDE),
        "families_observed": written("families_observed.tif", families, "uint8", OUTSIDE),
        "bands": [
            "magnetics", "chargeability", "resistivity", "soils", "rock_chips", "geology",
            "satellite",
        ],
        "leading_classes": [
            [0, catalogue[barren]["label"], "#d9d9d9"],
            [1, catalogue[models[0]]["label"], "#1f77b4"],
            [NO_EVIDENCE, "no family observes the cell", "#ffffff"],
        ],
    }  # fmt: skip
    summary = {
        "project": "Test licence",
        "epsg": epsg,
        "operation": "interpretation.deposit-maps",
        "models": [
            {"model": model, "label": catalogue[model]["label"]} for model in (*models, barren)
        ],
        "rasters": record,
    }
    (folder / "Deposit_Maps.json").write_text(json.dumps(summary), encoding="utf-8")
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "interpretation.deposit-maps"}), encoding="utf-8"
    )
    return folder
