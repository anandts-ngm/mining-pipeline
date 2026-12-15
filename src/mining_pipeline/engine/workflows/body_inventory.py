"""Build the standard body inventory from sealed magnetic and IP inversion results.

The operation reads models already inverted and re-inverts nothing. It draws every magnetic
body and every chargeable zone with its geometry as a range over the cutoffs, the ensemble
members and both depth-of-investigation measures (``core/interpretation/body_inventory.py``),
relates the two methods (``body_relations.py``), classes the IP sections by their joint
magnetic and IP properties (``rock_classes.py``), records how far each magnetic body's other
representation of the same readings (scalar or MVI) holds it (``body_coincidence.py``), reads which elements the drilled composites
near each body carry above their fences (``body_geochemistry.py``) and scores the declared
deposit-model hypotheses (``body_assessment.py``, ``deposit_hypotheses.py``). The product is
written by ``products/body_inventory.py``. This module only resolves the specification and runs
those steps in order.
"""

from __future__ import annotations

import glob
import json
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.interpretation import body_inventory as inventory
from mining_pipeline.core.interpretation import inventory_volumes
from mining_pipeline.core.interpretation.inventory_sections import section_model
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.strict_json import finite_or_none

__all__ = ["execute", "source_paths"]


def _section_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    found = []
    for pattern in spec.get("ip", {}).get("section_models", []):
        found.extend(Path(path) for path in sorted(glob.glob(str(beside(pattern, base)))))
    return found


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification reads, so a sealed run binds and hashes its real inputs."""

    from mining_pipeline.engine.workflows.drill_targeting import hole_source_paths

    found: list[Path] = []
    for scope in spec.get("magnetics", {}).get("scopes", []):
        found.extend(
            beside(scope[key], base) for key in ("scalar", "mvi", "metadata") if scope.get(key)
        )
    for path in _section_paths(spec, base):
        found.extend(
            Path(str(path).replace("_Model_v01.parquet", suffix))
            for suffix in ("_Model_v01.parquet", "_Metadata_v01.json", "_Data_v01.parquet")
        )
    volume = spec.get("ip", {}).get("volume")
    if volume:
        found.extend(beside(volume[key], base) for key in ("model", "metadata"))
    found.append(beside(spec["hypotheses"], base))
    geochemistry = spec.get("geochemistry")
    if geochemistry:
        drill_spec = beside(geochemistry["drill_spec"], base)
        found.append(drill_spec)
        drill = json.loads(drill_spec.read_text(encoding="utf-8"))
        found.append(beside(drill["terrain"], drill_spec.parent))
        found.extend(hole_source_paths(drill, drill_spec.parent))
    unique = list(dict.fromkeys(path.resolve() for path in found))
    missing = [str(path) for path in unique if not path.exists()]
    if missing:
        raise FileNotFoundError(f"body inventory inputs are missing: {missing}")
    return unique


def _magnetic(spec: dict[str, Any], base: Path):
    found = []
    for scope in spec.get("magnetics", {}).get("scopes", []):
        metadata = json.loads(beside(scope["metadata"], base).read_text(encoding="utf-8"))
        paths = {kind: beside(scope[kind], base) for kind in ("scalar", "mvi") if scope.get(kind)}
        for model in inventory_volumes.magnetic_models(
            str(scope["scope"]), paths, metadata, reference_pair=scope.get("reference_pair")
        ):
            found.append((model, inventory.volume_inventory(model)))
    return found


def _electrical(spec: dict[str, Any], base: Path):
    sections = [section_model(path) for path in _section_paths(spec, base)]
    results = [inventory.section_inventory(section) for section in sections]
    volume = spec.get("ip", {}).get("volume")
    if volume:
        metadata = json.loads(beside(volume["metadata"], base).read_text(encoding="utf-8"))
        for model in inventory_volumes.ip_volume_models(beside(volume["model"], base), metadata):
            results.append(inventory.volume_inventory(model))
    return sections, results


def _composites(spec: dict[str, Any], base: Path, results, reach: float, notes: list[str]):
    """The drilled composites near the bodies, from the declared drilling specification."""

    from mining_pipeline.core.drilling.hole_support import read_drill_holes
    from mining_pipeline.core.interpretation.body_geochemistry import composite_points
    from mining_pipeline.core.terrain.terrain_sampling import terrain_sampler

    geochemistry = spec.get("geochemistry")
    points = [body.points for result in results for body in result.bodies]
    if not geochemistry or not points:
        return None
    stacked = np.concatenate(points)
    low, high = stacked.min(axis=0) - reach, stacked.max(axis=0) + reach
    drill_spec = beside(geochemistry["drill_spec"], base)
    drill = json.loads(drill_spec.read_text(encoding="utf-8"))
    terrain = terrain_sampler(
        beside(drill["terrain"], drill_spec.parent),
        epsg=int(spec["epsg"]),
        fallback_elevation=float("nan"),
    )
    support = read_drill_holes(
        drill_spec,
        epsg=int(spec["epsg"]),
        bounds=(float(low[0]), float(low[1]), float(high[0]), float(high[1])),
        terrain=terrain,
        notes=notes,
    )
    return composite_points(support.evidence, terrain)


def execute(spec_path: Path, output: Path) -> dict[str, Any]:
    """Build the inventory the specification declares and write it to ``output``."""

    import pandas as pd

    from mining_pipeline.core.interpretation import deposit_hypotheses, rock_classes
    from mining_pipeline.core.interpretation.body_assessment import SheetRule, assess_bodies
    from mining_pipeline.core.interpretation.body_coincidence import (
        REPRESENTATION_OVERLAP,
        representation_overlap,
    )
    from mining_pipeline.core.interpretation.body_relations import RelationRule, relate_bodies
    from mining_pipeline.products import body_inventory as product

    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    base = spec_path.parent
    spec = read_specification(spec_path, "interpretation.body-inventory")
    output.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    hypotheses = deposit_hypotheses.load_hypotheses(beside(spec["hypotheses"], base))
    magnetic = _magnetic(spec, base)
    sections, electrical = _electrical(spec, base)
    magnetic_results = [result for _model, result in magnetic]
    results = [*magnetic_results, *electrical]
    rule = RelationRule(**spec["relation"])
    sheets = SheetRule.from_spec(spec["sheets"])
    pairs, relations = relate_bodies(magnetic_results, electrical, rule)

    declared = spec.get("rock_classes", {})
    split = rock_classes.resistivity_split(sections, declared.get("resistivity_split_ohm_m"))
    sampled_tags = tuple(declared.get("magnetic_models", ["SCALAR"]))
    sampled = [result for model, result in magnetic if model.tag in sampled_tags]
    tables = [
        rock_classes.line_classes(section, sampled, split_ohm_m=split["resistivity_split_ohm_m"])
        for section in sections
    ]
    classes = pd.concat(tables, ignore_index=True) if tables else None

    geochemistry = spec.get("geochemistry") or {}
    reach = float(geochemistry.get("reach_m", 0.0))
    composites = _composites(spec, base, results, reach, notes)
    assessed = assess_bodies(
        results,
        relations,
        classes=classes,
        composites=composites,
        fences=geochemistry.get("fences", {}),
        reach_m=reach,
        split_ohm_m=split["resistivity_split_ohm_m"],
        model=hypotheses,
        sheets=sheets,
    )
    overlap = representation_overlap(magnetic)
    for item in assessed:
        item["representation"] = overlap.get(item["body"].body_id)
    document = {
        "project": spec.get("project", ""),
        "epsg": int(spec["epsg"]),
        "specification": str(spec_path),
        "sources": {
            "magnetics": spec.get("magnetics", {}).get("basis", ""),
            "magnetic_models": [str(model.path) for model, _result in magnetic],
            "ip": spec.get("ip", {}).get("basis", ""),
            # A line whose run has not written its model matches nothing; listing every
            # pattern with what it found keeps that absence visible.
            "ip_section_patterns": [
                {
                    "pattern": str(pattern),
                    "matched": sorted(glob.glob(str(beside(pattern, base)))),
                }
                for pattern in spec.get("ip", {}).get("section_models", [])
            ],
        },
        "relation_rule": rule.statement(),
        "representation_overlap": REPRESENTATION_OVERLAP,
        "rock_classes": {
            "classes": [
                {"key": key, "label": label, "meaning": meaning}
                for key, label, meaning in rock_classes.ROCK_CLASSES
            ],
            "magnetic_models": list(sampled_tags),
            "resistivity_split": split,
            "basis": declared.get("basis", ""),
        },
        "geochemistry": {
            "drill_spec": geochemistry.get("drill_spec"),
            "fences": geochemistry.get("fences", {}),
            "reach_m": reach,
            "basis": geochemistry.get("basis", ""),
            "composites_read": 0 if composites is None else int(len(composites)),
        },
        "hypotheses": {"path": str(hypotheses.path), "document": hypotheses.document},
        "sheet_rule": {
            "minimum_persistence": sheets.minimum_persistence,
            "decision_use": list(sheets.decision_uses),
            "basis": sheets.basis,
            "statement": sheets.statement(),
        },
        "models": [finite_or_none(result.facts) for result in results],
        "notes": notes,
    }
    written = product.write_inventory(
        output, assessed, pairs=pairs, classes=classes, document=document, epsg=int(spec["epsg"])
    )
    return {
        "bodies": len(assessed),
        "magnetic_bodies": sum(1 for item in assessed if item["body"].method == "magnetic"),
        "chargeable_bodies": sum(1 for item in assessed if item["body"].method == "electrical"),
        "sheets": sum(1 for item in assessed if item["sheet"]),
        "magnetic_ip_pairs": len(pairs),
        "outputs": [path.name for path in written if path.parent == output],
        "sheet_images": sum(1 for path in written if path.parent != output),
        "qualification": inventory.NO_RESOURCE_STATEMENT,
    }
