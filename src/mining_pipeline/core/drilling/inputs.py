"""Complete file dependencies for reusable drill searches and publication."""

from pathlib import Path

from mining_pipeline.core.deliverables import sha256_of
from mining_pipeline.core.sidecars import find_sidecars

SNAPSHOT_VERSION = 1


def source_records(spec, *, resolve):
    selected = {}

    def add(value, role):
        path = resolve(value).resolve(strict=True)
        if not path.is_file():
            raise ValueError(f"planning input is not a file: {path}")
        for item in (path, *find_sidecars(path)):
            selected.setdefault(item.resolve(), set()).add(role)

    def paths(value, role):
        if isinstance(value, list):
            for item in value:
                paths(item, role)
        elif isinstance(value, dict):
            for key in ("path", "metadata_path"):
                if value.get(key):
                    add(value[key], role)

    for key in (
        "terrain",
        "boundary",
        "planning_boundary",
        "equipment",
        "ip_campaign_manifest",
        "magnetic_campaign_manifest",
    ):
        if spec.get(key):
            add(spec[key], key)
    for key in (
        "ip_lines",
        "magnetic_lines",
        "magnetic_footprints",
        "volumes",
        "geochemistry",
        "surface_context",
        "context_rasters",
    ):
        paths(spec.get(key, []), key)
    for key in ("collars", "samples"):
        if spec.get("historical", {}).get(key):
            add(spec["historical"][key], "historical " + key)
    for value in set(spec.get("source_roots", []) + spec.get("ip_source_roots", [])):
        root = resolve(value)
        if not root.is_dir():
            raise FileNotFoundError(root)
        for path in root.rglob("*"):
            if path.is_file() and path.suffix.lower() in {
                ".csv",
                ".xlsx",
                ".gpkg",
                ".bin",
                ".magdata",
                ".stn",
                ".dat",
            }:
                add(path, "acquisition/archive")
    return [
        {
            "path": str(path),
            "role": "; ".join(sorted(roles)),
            "sha256": sha256_of(path),
            "bytes": path.stat().st_size,
        }
        for path, roles in sorted(selected.items())
    ]


def validate_cached_inputs(metadata, spec, current):
    if metadata.get("input_snapshot_version") != SNAPSHOT_VERSION:
        raise ValueError("cached search lacks a complete input snapshot; run a new search")
    if metadata["input_spec"] != spec:
        raise ValueError("planning specification changed; run a new search")
    before = {Path(r["path"]).resolve(): r["sha256"] for r in metadata["sources"]}
    after = {Path(r["path"]).resolve(): r["sha256"] for r in current}
    if before != after:
        changed = sorted(
            str(p) for p in before.keys() | after.keys() if before.get(p) != after.get(p)
        )
        raise ValueError("planning input changed; run a new search: " + ", ".join(changed))
