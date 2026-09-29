"""Refresh a delivered exploration programme while reusing its processed evidence."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.engine.publication.delivery_refresh import (
    clone_delivery,
    inventory,
    seal_refresh,
)
from mining_pipeline.engine.workflows.drill_programme import execute


def planning_spec(base: Path, options: dict) -> dict:
    previous = json.loads((base / options["previous_programme"]).read_text(encoding="utf8"))
    spec = previous["input_spec"]
    old_root = Path(spec["terrain"]).parent.parent

    def rebase(value):
        if isinstance(value, dict):
            return {k: rebase(v) for k, v in value.items()}
        if isinstance(value, list):
            return [rebase(v) for v in value]
        if isinstance(value, str):
            p = Path(value)
            if p.is_absolute() and p.is_relative_to(old_root):
                return str(base / p.relative_to(old_root))
        return value

    spec = rebase(spec)
    for key in (
        "planning_boundary",
        "planning_magnetic_blocks",
        "input_path_replacements",
        "magnetic_source_files",
        "source_roots",
        "volumes",
        "magnetic_lines",
        "magnetic_footprints",
        "magnetic_campaign_manifests",
        "ip_lines",
        "ip_campaign_manifest",
        "ip_source_roots",
        "processing_summary",
        "limits",
        "comparison_designs",
        "comparison_sources",
        "comparison_budgets_m",
        "comparison_notes",
        "comparison_maximum_target_depth_m",
        "committed_programme",
    ):
        if key in options:
            spec[key] = rebase(options[key])
    if options.get("planning_boundary"):
        spec["planning_boundary"] = str(base / options["planning_boundary"])
    for key in ("project", "integrated_evidence", "trenching"):
        spec[key] = options[key]
    spec["settings"].update(options.get("settings", {}))
    spec["historical"] = dict(options["historical"])
    for key in ("collars", "samples"):
        spec["historical"][key] = str(base / options["historical"][key])
    specs_path = base / options["pxrf_specs"]
    new_specs = json.loads(specs_path.read_text(encoding="utf8"))
    for item in new_specs:
        item["path"] = str((specs_path.parent / item["path"]).resolve())
    names = {s["name"] for s in new_specs}
    spec["geochemistry"] = [s for s in spec["geochemistry"] if s["name"] not in names] + new_specs
    for item in spec.get("surface_context", []):
        item["target_weight"] = options.get("surface_weights", {}).get(item["layer"], 0)
        if item["layer"] in {"aster_alteration", "aster_mineralization"}:
            item["positive_class_column"] = "class_id"
    return spec


def refresh(
    base: Path,
    output: Path,
    options_path: Path,
    work: Path,
    *,
    reuse_search=False,
    publish_only=False,
):
    from mining_pipeline.products.programme_delivery import update_delivery

    base, output, work = base.resolve(), output.resolve(), work.resolve()
    if base == output or base.is_relative_to(output) or output.is_relative_to(base):
        raise ValueError("source and updated delivery must be separate directory trees")
    if output.exists() and not publish_only:
        raise ValueError("a refreshed delivery requires a new output directory")
    options = json.loads(options_path.read_text(encoding="utf8"))
    work.mkdir(parents=True, exist_ok=True)
    spec = planning_spec(base, options)
    spec_path = work / "Planning_Spec.json"
    spec_path.write_text(json.dumps(spec, indent=2), encoding="utf8")
    products = work / "products"
    if not publish_only:
        execute(spec_path, products, reuse_search=reuse_search)
    else:
        metadata = json.loads((products / "Drill_Programme.json").read_text(encoding="utf8"))
        from mining_pipeline.core.drilling.inputs import (
            resolve_input,
            source_records,
            validate_cached_inputs,
            validate_cached_search,
        )

        def resolve(value):
            return resolve_input(
                value, base=spec_path.parent, replacements=spec.get("input_path_replacements", {})
            )

        validate_cached_inputs(metadata, spec, source_records(spec, resolve=resolve))
        validate_cached_search(metadata, products)
    previous = inventory(base) if output.exists() else clone_delivery(base, output)
    by_path = {r["path"]: r["sha256"] for r in previous}
    for record in json.loads((base / "Delivery_Manifest.json").read_text(encoding="utf8"))["files"]:
        if by_path.get(record["path"]) != record["sha256"]:
            raise ValueError("source delivery no longer matches its verified manifest")
    destination = output / options["product_directory"]
    if destination.exists() and not publish_only:
        raise ValueError("new programme directory already exists in the source delivery")
    if destination.exists():
        for source in products.rglob("*"):
            if source.is_file():
                atomic_bytes(destination / source.relative_to(products), source.read_bytes())
    else:
        shutil.copytree(products, destination)
    changed = update_delivery(base, output, destination, options)
    result = seal_refresh(
        base,
        output,
        previous,
        changed=changed,
        details={
            "operation": "Integrated trench and drill planning",
            "processing_reused": [
                "magnetics",
                "IP",
                "ASTER",
                "terrain",
                "pXRF",
                "historical drilling",
            ],
            "live_ai_provider_used": False,
            "external_delivery_used": False,
        },
    )
    print(json.dumps(result, indent=2), flush=True)
    return result
