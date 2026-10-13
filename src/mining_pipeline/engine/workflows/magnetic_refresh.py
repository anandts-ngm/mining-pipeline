"""Refresh changed inversion scopes while retaining demonstrably identical inputs."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import cast

import geopandas as gpd
import numpy as np

from mining_pipeline.core.magnetics import cache
from mining_pipeline.core.magnetics import numerical_inversion as inversion
from mining_pipeline.core.magnetics.cache import prepared_digest as prepared_digest
from mining_pipeline.core.magnetics.constraints import discover_constraints
from mining_pipeline.core.magnetics.contracts import CampaignSettings


def equivalent_prepared(left, right):
    """Allow only floating-point cancellation, far below sensor/coordinate precision."""
    if left.get("removed_median_nt") != right.get("removed_median_nt"):
        return False
    for key in ("original_observation_sha256", "field_metadata"):
        if left.get(key) != right.get(key):
            return False
    for key in ("source_row_to_observation", "source_weights"):
        if (key in left) != (key in right):
            return False
        if key in left and not np.array_equal(left[key], right[key]):
            return False
    for key in (
        "locations",
        "topography",
        "observed",
        "uncertainty",
        "amplitude",
        "inclination",
        "declination",
    ):
        a, b = np.asarray(left[key]), np.asarray(right[key])
        if a.shape != b.shape or not np.allclose(a, b, atol=1e-7, rtol=0):
            return False
    return True


def _copy_scope(source, destination, old_name, new_name):
    shutil.copytree(source, destination, dirs_exist_ok=True)
    if old_name != new_name:
        for item in sorted(destination.rglob("*")):
            if item.is_file() and item.suffix == ".json":
                item.write_text(
                    item.read_text(encoding="utf-8").replace(old_name, new_name), encoding="utf-8"
                )
            if item.is_file() and old_name in item.name:
                item.replace(item.with_name(item.name.replace(old_name, new_name)))


def _carry_reused_metrics(document, old_document, decisions):
    """Reused scopes keep the fit and support metrics their inversion produced.

    ``run_inversions`` writes those metrics only for the scopes it inverts, so a refresh that
    reuses every scope would deliver models whose manifest says nothing about their fit. The
    old values are carried under the scope's current name; anything this run inverted has
    already written its own values, which stay.
    """

    metrics, old_metrics = document["metrics"], old_document["metrics"]
    for decision in decisions:
        if decision["action"] != "REUSED":
            continue
        old_prefix, new_prefix = decision["previous_scope"] + "_", decision["scope"] + "_"
        for key, value in old_metrics.items():
            if key.startswith(old_prefix):
                metrics.setdefault(new_prefix + key[len(old_prefix) :], value)


def _campaign(root):
    manifests = list(Path(root).glob("*_Magnetic_Campaign_Manifest_v01.json"))
    if len(manifests) != 1:
        raise ValueError(f"expected one magnetic campaign manifest in {root}")
    document = json.loads(manifests[0].read_text(encoding="utf-8"))
    package = Path(root) / (
        manifests[0].name.replace("Campaign_Manifest_v01.json", "Campaign_Data_v01.gpkg")
    )
    layers = set(gpd.list_layers(package).name)
    frames = {
        name: gpd.read_file(package, layer=name) if name in layers else None
        for name in (
            "magnetic_observations_10hz",
            "survey_coverage",
            "ground_magnetic_observations",
            "ground_magnetic_coverage",
        )
    }
    return manifests[0], document, frames


def _scopes(frames, settings, dem):
    scopes, skipped = [], ()
    air = frames["magnetic_observations_10hz"]
    if air is not None and len(air):
        scopes, skipped = inversion._regional_inversion_scopes(
            air, frames["survey_coverage"], settings
        )
    ground = frames["ground_magnetic_observations"]
    if settings.invert_ground_survey and ground is not None and len(ground):
        ground = inversion.ground_inversion_frame(ground, dem_path=dem, settings=settings)
        ground_scopes, ground_skipped = inversion._ground_inversion_scopes(
            ground, frames["ground_magnetic_coverage"], settings
        )
        scopes.extend(ground_scopes)
        skipped = (*skipped, *ground_skipped)
    return scopes, skipped


def refresh(campaign: Path, *, previous: Path | None, dem: Path, maximum_observations=4000):
    manifest_path, document, frames = _campaign(campaign)
    settings = replace(
        CampaignSettings(**document["settings"]),
        inversion_mode="both",
        max_inversion_observations=maximum_observations,
        depth_of_investigation=True,
        inversion_observation_selection="block",
    )
    # Preparation or product rebuilding can fail before the numerical solver starts.
    document["checks"]["inversion_completed"] = False
    if document.get("stage") in {"INVERSION_READY", "INTEGRATED"}:
        document["stage"] = "INTERPRETATION_READY"
    document["metrics"]["inversion_scopes"] = 0
    document["inversion_refresh"] = []
    document["data_gaps"] = [
        gap
        for gap in document.get("data_gaps", [])
        if not gap.startswith("Inversion refresh incomplete:")
    ] + ["Inversion refresh incomplete: refresh in progress."]
    manifest_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    air = frames["magnetic_observations_10hz"]
    if air is not None and len(air) and document["status"].startswith("PROVISIONAL"):
        from mining_pipeline.engine.workflows.magnetics import _provisional_inversion_uncertainty

        floor, basis = (
            (settings.inversion_noise_floor_nt, "explicit inversion noise floor")
            if settings.inversion_noise_floor_nt is not None
            else _provisional_inversion_uncertainty(air, document["metrics"])
        )
        air["uncertainty_nt"] = np.maximum(air.uncertainty_nt.to_numpy(float), floor)
        document["metrics"]["provisional_inversion_uncertainty_floor_nt"] = floor
        document["metrics"]["provisional_inversion_uncertainty_basis"] = basis
        package = manifest_path.with_name(
            manifest_path.name.replace("Campaign_Manifest_v01.json", "Campaign_Data_v01.gpkg")
        )
        air.to_file(package, layer="magnetic_observations_10hz", driver="GPKG")
    old_scopes = {}
    old_settings = None
    if previous is not None:
        _, old_document, old_frames = _campaign(previous)
        old_settings = CampaignSettings(**old_document["settings"])
        old_scopes = {s[0]: s for s in _scopes(old_frames, old_settings, dem)[0]}
    constraint_paths = discover_constraints(document.get("source_roots", ()))
    identity = cache.solver_identity(dem, constraint_paths=constraint_paths, settings=settings)
    decisions = []
    selected = []
    numerical_settings = (
        "target_depth_m",
        "dem_vertical_offset_m",
        "inversion_noise_floor_nt",
        "inversion_max_iterations",
        "inversion_irls_iterations",
        "inversion_regularization_scale",
        "inversion_sensitivity_ensemble",
        "inversion_tile_size_m",
        "inversion_tile_buffer_m",
        "inversion_sensitivity_memory_gib",
        "inversion_sensitivity_storage",
        "inversion_sensitivity_directory",
        "inversion_sensitivity_disk_reserve_gib",
        "inversion_scalar_cg_max_iterations",
        "inversion_vector_cg_max_iterations",
        "inversion_cg_relative_tolerance",
        "inversion_line_search_max_iterations",
        "inversion_gradient_tolerance",
        "inversion_function_tolerance",
        "inversion_step_tolerance",
        "inversion_numba_threads",
        "inversion_validate_original_response",
        "inversion_validation_batch_size",
        "depth_of_investigation",
        "doi_reference_susceptibility_si",
        "doi_threshold",
        "ground_sensor_height_m",
    )
    old_prepared = (
        {name: inversion._prepare(scope[1], old_settings) for name, scope in old_scopes.items()}
        if old_settings is not None
        else {}
    )
    current_scopes, skipped_blocks = _scopes(frames, settings, dem)
    for name, frame, depth, regional, geometry in current_scopes:
        prepared = inversion._prepare(frame, settings)
        resolution = inversion._mesh_resolution(frame, regional=regional)
        current_hash = prepared_digest(prepared, resolution, depth, geometry)
        old_hash = None
        # Block numbering can change when new flights connect formerly separate blocks.
        old = next(
            (
                candidate
                for candidate in old_scopes.values()
                if candidate[2] == depth
                and candidate[3] == regional
                and candidate[4].equals_exact(geometry, tolerance=1e-6, normalize=True)
                and equivalent_prepared(prepared, old_prepared[candidate[0]])
            ),
            None,
        )
        if old is not None and old_settings is not None:
            old_hash = prepared_digest(
                old_prepared[old[0]],
                inversion._mesh_resolution(old[1], regional=old[3]),
                old[2],
                old[4],
            )
        old_dir = (
            Path(previous) / "inversion" / old[0]
            if previous is not None and old is not None
            else None
        )
        reusable = (
            old is not None
            and np.allclose(
                resolution, inversion._mesh_resolution(old[1], regional=old[3]), atol=1e-7, rtol=0
            )
            and old_settings is not None
            and all(getattr(settings, k) == getattr(old_settings, k) for k in numerical_settings)
            and old_dir is not None
            and old_hash is not None
            and cache.verified_scope(old_dir, prepared_sha256=old_hash, identity=identity)
        )
        if reusable:
            from mining_pipeline.products.magnetic_inversion import rebuild_scope

            destination = Path(campaign) / "inversion" / name
            _copy_scope(old_dir, destination, old[0], name)
            rebuild_scope(destination, frame, geometry, settings, dem)
            cache.seal_scope(destination, prepared_sha256=current_hash, identity=identity)
        else:
            selected.append(name)
        decisions.append(
            {
                "scope": name,
                "previous_scope": old[0] if old is not None else None,
                "action": "REUSED" if reusable else "PENDING_INVERSION",
                "prepared_sha256": current_hash,
                "previous_prepared_sha256": old_hash,
                "observations": len(prepared["observed"]),
            }
        )
        print(
            f"{name}: {'reuse' if reusable else 'invert'} {len(prepared['observed'])} observations",
            flush=True,
        )
    (Path(campaign) / "Inversion_Refresh.json").write_text(
        json.dumps(decisions, indent=2) + "\n", encoding="utf-8"
    )
    document["inversion_refresh"] = decisions
    manifest_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    if selected:
        from mining_pipeline.products.magnetic_inversion import _write_qgis_products

        outputs, metrics = inversion.run_inversions(
            frames["magnetic_observations_10hz"],
            None,
            Path(campaign) / "inversion",
            settings,
            mode="both",
            constraint_paths=constraint_paths,
            coverage=frames["survey_coverage"],
            dem_path=dem,
            ground_observations=frames["ground_magnetic_observations"],
            ground_coverage=frames["ground_magnetic_coverage"],
            scope_names=selected,
            render_products=_write_qgis_products,
            context={
                "campaign_status": document["status"],
                "inversion_uncertainty_basis": "block-averaged observations; explicit error floor",
                "data_gaps": [
                    gap
                    for gap in document.get("data_gaps", [])
                    if not gap.startswith("No inversion was run:")
                ],
            },
        )
        document["metrics"].update(metrics)
        output_directories = {Path(output).parent.resolve() for output in outputs}
        for decision in decisions:
            if decision["scope"] in selected:
                scope_dir = Path(campaign) / "inversion" / cast(str, decision["scope"])
                completed = scope_dir.resolve() in output_directories and cache.verified_scope(
                    scope_dir,
                    prepared_sha256=cast(str, decision["prepared_sha256"]),
                    identity=identity,
                )
                decision["action"] = "REINVERTED" if completed else "NOT_COMPLETED"
    (Path(campaign) / "Inversion_Refresh.json").write_text(
        json.dumps(decisions, indent=2) + "\n", encoding="utf-8"
    )
    if old_settings is not None:
        _carry_reused_metrics(document, old_document, decisions)
    completed_count = sum(d["action"] in {"REUSED", "REINVERTED"} for d in decisions)
    completed = bool(decisions) and completed_count == len(decisions)
    document["metrics"].update(
        inversion_mode=settings.inversion_mode,
        inversion_scopes=completed_count,
        inversion_skipped_blocks=",".join(skipped_blocks),
    )
    document["settings"] = settings.to_dict()
    document["data_gaps"] = [
        gap
        for gap in document.get("data_gaps", [])
        if not gap.startswith("Inversion refresh incomplete:")
        and not (completed_count and gap.startswith("No inversion was run:"))
    ]
    if not completed:
        reason = (
            "no eligible scopes"
            if not decisions
            else "no verified completion for "
            + ", ".join(cast(str, d["scope"]) for d in decisions if d["action"] == "NOT_COMPLETED")
        )
        document["data_gaps"].append(f"Inversion refresh incomplete: {reason}.")
    document["checks"]["inversion_completed"] = completed
    if completed:
        document["stage"] = "INVERSION_READY"
    document["inversion_refresh"] = decisions
    manifest_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return decisions
