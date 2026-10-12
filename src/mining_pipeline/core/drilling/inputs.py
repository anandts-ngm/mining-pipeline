"""Complete file dependencies for reusable drill searches and publication."""

import csv
import json
from pathlib import Path

from mining_pipeline.core.datasets.environment_identity import computation_identity
from mining_pipeline.core.datasets.fingerprints import sha256_file as sha256_of
from mining_pipeline.core.datasets.run_artifacts import require_regular_file_under
from mining_pipeline.core.drilling.contracts import is_file_safe_hole_id
from mining_pipeline.core.spatial.sidecars import find_sidecars

SNAPSHOT_VERSION = 2


def resolve_input(value, *, base, replacements):
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    path = path.resolve()
    for old, new in sorted(
        replacements.items(), key=lambda pair: len(Path(pair[0]).parts), reverse=True
    ):
        old_path = Path(old).expanduser().resolve()
        if path.is_relative_to(old_path):
            return (Path(new).expanduser().resolve() / path.relative_to(old_path)).resolve()
    return path


def planner_identity():
    return computation_identity(
        (
            "mining_pipeline.core.drilling.planning",
            "mining_pipeline.core.drilling.evidence",
            "mining_pipeline.core.drilling.integrated_evidence",
            "mining_pipeline.core.drilling.scope",
            "mining_pipeline.core.drilling.design_comparison",
            "mining_pipeline.core.drilling.surface_scout",
            "mining_pipeline.core.terrain.terrain_sampling",
        )
    )


def source_records(spec, *, resolve):
    selected = {}
    expanded_rasters = set()
    expanded_scenes = {}

    def add(value, role):
        path = resolve(value).resolve(strict=True)
        if not path.is_file():
            raise ValueError(f"planning input is not a file: {path}")
        for item in (path, *find_sidecars(path)):
            selected.setdefault(item.resolve(), set()).add(role)
        if path.suffix.casefold() == ".html" or (
            path.suffix.casefold() == ".json" and role == "model_scenes"
        ):
            from mining_pipeline.core.datasets.scene_transport import (
                read_scene_payload,
                scene_asset_dependencies,
            )

            if path not in expanded_scenes:
                try:
                    scene = read_scene_payload(path, hydrate=False)
                except ValueError as exc:
                    if path.suffix.casefold() != ".html" or str(exc) != (
                        "page has no embedded scene JSON"
                    ):
                        raise
                    expanded_scenes[path] = []
                else:
                    # HTML identifies the transport manifest, while its referenced
                    # scripts carry the original display values consumed by readers.
                    expanded_scenes[path] = scene_asset_dependencies(scene, path.parent)
            for dependency in expanded_scenes[path]:
                add(dependency, role + " scene display asset")
        if path.suffix.casefold() == ".vrt" and path not in expanded_rasters:
            import rasterio

            # A VRT's bytes do not identify its pixels. Bind the files that its
            # actual GDAL reader resolves, including dependencies outside its folder.
            expanded_rasters.add(path)
            with rasterio.open(path) as source:
                dependencies = source.files
            for dependency in dependencies:
                component = Path(dependency).resolve(strict=True)
                if component != path:
                    add(component, role + " raster component")

    def paths(value, role):
        if isinstance(value, list):
            for item in value:
                paths(item, role)
        elif isinstance(value, dict):
            for key in (
                "path",
                "metadata_path",
                "dataset_manifest",
                "scientific_manifest",
                "canonical_dataset",
            ):
                if value.get(key):
                    reference = value[key]
                    if isinstance(reference, str | Path):
                        add(reference, role)
                    elif isinstance(reference, dict) and reference.get("path"):
                        add(reference["path"], role)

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
    paths(
        {key: spec[key] for key in ("dataset_manifest", "scientific_manifest") if spec.get(key)},
        "scientific contract",
    )
    for key in (
        "ip_lines",
        "magnetic_lines",
        "magnetic_footprints",
        "volumes",
        "geochemistry",
        "surface_context",
        "context_rasters",
        "context_vectors",
        "context_tables",
        "native_models",
        "model_scenes",
        "validation_observations",
        "committed_programme",
    ):
        paths(spec.get(key, []), key)
    from mining_pipeline.core.drilling.model_quality import metadata_path

    for item in spec.get("volumes", []):
        resolved = dict(item, path=resolve(item["path"]))
        if item.get("metadata_path"):
            resolved["metadata_path"] = resolve(item["metadata_path"])
        sidecar = metadata_path(resolved)
        if sidecar is not None:
            add(sidecar, "inversion quality")
    for key in ("collars", "samples"):
        if spec.get("historical", {}).get(key):
            add(spec["historical"][key], "historical " + key)
    for value in spec.get("magnetic_campaign_manifests", {}).values():
        add(value, "magnetic_campaign_manifest")
    for value in spec.get("magnetic_source_files", []):
        add(value, "selected magnetic acquisition")
    for value in spec.get("comparison_sources", []):
        add(value, "drill design comparison source")
    for value in spec.get("context_asset_sources", []):
        add(value, "context consumer dependency")
    manifests = [
        (value, "source_path") for value in spec.get("magnetic_campaign_manifests", {}).values()
    ]
    manifests += [
        (spec[key], source_key)
        for key, source_key in (
            ("magnetic_campaign_manifest", "source_path"),
            ("ip_campaign_manifest", "path"),
        )
        if spec.get(key)
    ]
    for value, source_key in manifests:
        campaign = json.loads(resolve(value).read_text(encoding="utf8"))
        for record in campaign["sources"]:
            add(record[source_key], "campaign acquisition")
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


def verify_magnetic_campaigns(spec, *, resolve):
    manifests = dict(spec.get("magnetic_campaign_manifests", {}))
    if spec.get("magnetic_campaign_manifest"):
        if "default" in manifests:
            raise ValueError("duplicate default magnetic campaign")
        manifests["default"] = spec["magnetic_campaign_manifest"]
    if not manifests:
        return 0
    campaigns = {
        name: json.loads(resolve(value).read_text(encoding="utf8"))
        for name, value in manifests.items()
    }
    represented = {}
    for campaign in campaigns.values():
        for source in campaign["sources"]:
            source_path = resolve(source["source_path"])
            expected = source["sha256"]
            if source_path in represented and represented[source_path] != expected:
                raise ValueError(f"conflicting magnetic acquisition hashes: {source_path}")
            represented[source_path] = expected
    acquired = (
        {resolve(p) for p in spec["magnetic_source_files"]}
        if "magnetic_source_files" in spec
        else {
            p.resolve() for root in spec["source_roots"] for p in resolve(root).rglob("*.magdata")
        }
    )
    if "magnetic_source_files" in spec and not acquired:
        raise ValueError("explicit magnetic acquisition selection must not be empty")
    if acquired - represented.keys():
        raise ValueError(
            f"{len(acquired - represented.keys())} magnetic acquisitions are absent from "
            "the selected campaigns; refresh them before planning"
        )
    for source_path, expected in represented.items():
        if sha256_of(source_path) != expected:
            raise ValueError(f"magnetic acquisition changed since inversion: {source_path}")
    default = next(iter(campaigns)) if len(campaigns) == 1 else "default"
    for volume in spec["volumes"]:
        if volume["family"] != "magnetic":
            continue
        name = volume.get("magnetic_campaign", default)
        if name not in campaigns:
            raise ValueError(f"unknown magnetic campaign for {volume['name']}: {name}")
        metrics = campaigns[name]["metrics"]
        applied = (
            metrics.get("dem_vertical_offset_m", 0)
            if metrics.get("dem_vertical_offset_applied")
            else 0
        )
        if float(volume.get("elevation_shift_m", 0)) != -float(applied):
            raise ValueError(
                f"magnetic mesh shift does not undo the campaign DEM reference offset: {volume['name']}"
            )
    return len(represented)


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
    if metadata.get("computation_identity") != planner_identity():
        raise ValueError("planning computation changed or was not recorded; run a new search")


def search_artifacts(output):
    with (output / "Drill_Collars.csv").open(encoding="utf-8-sig", newline="") as stream:
        table = csv.DictReader(stream)
        if "drill_hole_id" not in (table.fieldnames or ()):
            raise ValueError("drill collar table lacks hole IDs")
        hole_ids = [row["drill_hole_id"] for row in table]
    if len(set(hole_ids)) != len(hole_ids) or any(
        not is_file_safe_hole_id(hole) for hole in hole_ids
    ):
        raise ValueError("drill collar table requires unique file-safe hole IDs")
    paths = [
        output / "Drill_Collars.csv",
        output / "Drill_Candidates.csv",
        *(output / f"{hole}_Model_Profile.csv" for hole in sorted(hole_ids)),
    ]
    return [
        {
            "path": p.name,
            "sha256": sha256_of(
                require_regular_file_under(output, p, description="drill search artifact")
            ),
        }
        for p in paths
    ]


def owned_profile_artifacts(output):
    """Capture prior programme profiles before a new search replaces the collar table."""
    owner = output / "Drill_Programme.json"
    if not owner.is_file():
        return ()
    try:
        metadata = json.loads(owner.read_text(encoding="utf-8"))
        validate_cached_search(metadata, output)
    except (OSError, ValueError, TypeError, KeyError):
        return ()
    profiles = []
    for item in metadata["search_artifacts"]:
        if not item["path"].endswith("_Model_Profile.csv"):
            continue
        profiles.append(item)
        image = output / (item["path"].removesuffix("_Model_Profile.csv") + "_Profile.png")
        if image.is_file():
            path = require_regular_file_under(
                output, image, description="owned drill profile image"
            )
            profiles.append({"path": path.name, "sha256": sha256_of(path)})
    return tuple(profiles)


def validate_cached_search(metadata, output):
    recorded = metadata.get("search_artifacts")
    if not recorded or recorded != search_artifacts(output):
        raise ValueError(
            "cached drill search files changed or lack integrity records; run a new search"
        )
