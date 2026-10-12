"""Resolve a portable planning specification and execute the drill-target search."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

import geopandas as gpd
import pandas as pd

from mining_pipeline.core.drilling.contracts import Rig, Settings
from mining_pipeline.core.drilling.evidence import (
    UnsupportedVolumeError,
    read_geochemistry,
    read_volume,
)
from mining_pipeline.core.drilling.inputs import (
    SNAPSHOT_VERSION,
    owned_profile_artifacts,
    planner_identity,
    resolve_input,
    search_artifacts,
    source_records,
    validate_cached_inputs,
    validate_cached_search,
    verify_magnetic_campaigns,
)
from mining_pipeline.core.drilling.planning import plan_holes
from mining_pipeline.core.magnetics.bodies import terrain_sampler
from mining_pipeline.core.spatial.vector_io import read_boundary, to_target_crs


def resolve_context_descriptor(item, *, resolve):
    resolved = dict(item, path=resolve(item["path"]))
    for key in (
        "dataset_manifest",
        "scientific_manifest",
        "metadata_path",
        "canonical_dataset",
    ):
        reference = item.get(key)
        if isinstance(reference, str):
            resolved[key] = resolve(reference)
        elif isinstance(reference, dict) and reference.get("path"):
            resolved[key] = dict(reference, path=resolve(reference["path"]))
    return resolved


def resolve_context_inputs(spec, *, resolve):
    """Resolve the context declarations used by both execution and input snapshots."""

    def descriptor(item):
        return resolve_context_descriptor(item, resolve=resolve)

    model_scenes = [descriptor(item) for item in spec.get("model_scenes", [])]
    context_tables = [descriptor(item) for item in spec.get("context_tables", [])]
    native_models = [descriptor(item) for item in spec.get("native_models", [])]
    context_vectors = {}
    for item in (*spec.get("surface_context", []), *spec.get("context_vectors", [])):
        resolved = descriptor(item)
        context_vectors[(resolved["path"], resolved["layer"])] = resolved
    assets = [resolve(value) for value in spec.get("context_asset_sources", [])]
    if model_scenes or context_vectors:
        from mining_pipeline.products.scene_surfaces import (
            context_vector_dependencies,
            model_scene_dependencies,
        )

        assets.extend(model_scene_dependencies(model_scenes))
        assets.extend(context_vector_dependencies(context_vectors.values()))
    if context_tables or native_models:
        from mining_pipeline.products.context_tables import context_table_dependencies

        assets.extend(context_table_dependencies([*context_tables, *native_models]))
    return model_scenes, context_tables, native_models, context_vectors, assets


def programme_qualifications(*, volumes, integrated) -> list[str]:
    """Caveats that apply to this programme's rendered models and historical evidence."""

    qualifications = []
    if volumes:
        qualifications.append(
            "Supported model contours are display surfaces of the native model cells; refining a "
            "display mesh does not improve the underlying measurement resolution, and planning "
            "uses the original cells."
        )
    if integrated is not None and (len(integrated.historical) or len(integrated.collars)):
        qualifications.append(
            "Nearby historical holes are analogues: their collar positions and missing downhole "
            "surveys limit spatial transfer, and their recorded values are measured historical "
            "values, not predicted grades in a proposed hole."
        )
    return qualifications


def execute(spec_path: Path, output: Path, *, render=True, reuse_search=False, input_base=None):
    from mining_pipeline.products.drill_programme import write_delivery

    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    previous_profile_artifacts = owned_profile_artifacts(output)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    epsg = int(spec["epsg"])
    from pyproj import CRS

    crs = CRS.from_epsg(epsg)
    if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info):
        raise ValueError("drill planning requires a projected CRS with metre units")
    settings = Settings(**spec.get("settings", {}))
    planning_mode = spec.get("planning_mode", "model_supported")
    if planning_mode not in ("model_supported", "conceptual_surface"):
        raise ValueError("planning_mode must be model_supported or conceptual_surface")
    conceptual_surface = planning_mode == "conceptual_surface"
    if conceptual_surface and spec.get("comparison_designs"):
        raise ValueError("model-intersection design comparisons require model_supported planning")
    readiness_records = spec.get("readiness_gates", [])
    if not isinstance(readiness_records, list):
        raise ValueError("readiness_gates must be a list of recorded prerequisites")
    readiness_notes = []
    for gate in readiness_records:
        if isinstance(gate, str):
            readiness_notes.append(gate)
        elif isinstance(gate, dict) and all(
            isinstance(gate.get(key), str) for key in ("gate", "state", "basis")
        ):
            readiness_notes.append(
                f"{gate['gate'].replace('_', ' ')}: {gate['state']}. {gate['basis']}"
            )
        else:
            raise ValueError("each readiness gate requires text or recorded gate/state/basis")

    def path(value):
        return resolve_input(
            value,
            base=Path(input_base) if input_base is not None else spec_path.parent,
            replacements=spec.get("input_path_replacements", {}),
        )

    def frame(item):
        if isinstance(item, list):
            return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat([frame(x) for x in item], ignore_index=True), crs=f"EPSG:{epsg}"
            )
        return to_target_crs(gpd.read_file(path(item["path"]), layer=item["layer"]), epsg)

    model_scenes, context_tables, native_models, context_vectors, context_asset_sources = (
        resolve_context_inputs(spec, resolve=path)
    )
    sources = source_records(dict(spec, context_asset_sources=context_asset_sources), resolve=path)
    committed = []
    if spec.get("committed_programme"):
        item = spec["committed_programme"]
        existing = pd.read_csv(path(item["path"]))
        ids = item["hole_ids"]
        if not ids or len(set(ids)) != len(ids) or existing.drill_hole_id.duplicated().any():
            raise ValueError("committed programme must select unique hole IDs")
        if set(ids) - set(existing.drill_hole_id):
            raise ValueError("committed hole is absent from the recorded programme")
        committed = existing[existing.drill_hole_id.isin(ids)].to_dict("records")
    previous = None
    if reuse_search:
        previous = json.loads((output / "Drill_Programme.json").read_text(encoding="utf8"))
        validate_cached_inputs(previous, spec, sources)
        validate_cached_search(previous, output)
    output.mkdir(parents=True, exist_ok=True)
    equipment = json.loads(path(spec["equipment"]).read_text(encoding="utf-8"))
    rigs = [Rig(**item) for item in equipment["rigs"]]
    boundary = to_target_crs(read_boundary(path(spec["boundary"])), epsg)
    planning_boundary = None
    if spec.get("planning_boundary"):
        planning_boundary = to_target_crs(read_boundary(path(spec["planning_boundary"])), epsg)
    terrain = terrain_sampler(path(spec["terrain"]), epsg=epsg, fallback_elevation=float("nan"))
    ip_lines = frame(spec["ip_lines"])
    magnetic_lines = frame(spec["magnetic_lines"])
    footprints = frame(spec["magnetic_footprints"])
    from mining_pipeline.core.drilling.scope import planning_area

    resolved_area = planning_area(
        boundary,
        boundary=planning_boundary,
        footprints=footprints,
        blocks=spec.get("planning_magnetic_blocks"),
        column=spec.get("magnetic_scope_column", "block_id"),
    )
    search_area = resolved_area.geometry.union_all()
    if planning_boundary is not None or spec.get("planning_magnetic_blocks") is not None:
        planning_boundary = resolved_area
    verified_magnetic_sources = 0
    verified_ip_sources = 0
    if spec.get("ip_campaign_manifest"):
        ip_campaign = json.loads(path(spec["ip_campaign_manifest"]).read_text(encoding="utf-8"))
        represented = {path(s["path"]) for s in ip_campaign["sources"]}
        acquired = {
            p.resolve()
            for root in spec.get("ip_source_roots", spec["source_roots"])
            for p in path(root).rglob("*.bin")
        }
        if acquired - represented:
            raise ValueError(
                "IP acquisitions are absent from the selected campaign; refresh it before planning"
            )
        for source in ip_campaign["sources"]:
            source_path = path(source["path"])
            with source_path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest != source["sha256"]:
                raise ValueError(f"IP source changed since inversion: {source_path}")
            verified_ip_sources += 1
    verified_magnetic_sources = verify_magnetic_campaigns(spec, resolve=path)
    model_specs = []
    for item in spec["volumes"]:
        item = dict(item, path=path(item["path"]))
        item.setdefault("require_measured_fit", True)
        item["processing_crs"] = f"EPSG:{epsg}"
        if planning_boundary is not None:
            item["planning_area"] = search_area
        if item.get("metadata_path"):
            item["metadata_path"] = path(item["metadata_path"])
        if isinstance(item.get("dataset_manifest"), str):
            item["dataset_manifest"] = path(item["dataset_manifest"])
        if item["family"] == "magnetic":
            subset = footprints[
                footprints[spec.get("magnetic_scope_column", "block_id")] == item["scope"]
            ]
            if subset.empty:
                raise ValueError(f"no acquired magnetic footprint for {item['scope']}")
            item["footprint"] = subset.geometry.union_all()
        model_specs.append(item)
    geochem_specs = [dict(item, path=path(item["path"])) for item in spec["geochemistry"]]
    for item in geochem_specs:
        if isinstance(item.get("dataset_manifest"), str):
            item["dataset_manifest"] = path(item["dataset_manifest"])
    chemistry, thresholds = read_geochemistry(geochem_specs, target_epsg=epsg)
    integrated = None
    if spec.get("integrated_evidence"):
        from mining_pipeline.core.drilling.integrated_evidence import load_integrated

        integrated = load_integrated(spec, chemistry, resolve=path, epsg=epsg)
        if len(integrated.historical):
            integrated.historical.to_csv(output / "Historical_Evidence.csv", index=False)
    volumes, excluded_models = [], []
    for item in model_specs:
        try:
            volumes.append(
                read_volume(
                    item, terrain=terrain, settings=settings, ip_lines=ip_lines.geometry.union_all()
                )
            )
        except UnsupportedVolumeError as exc:
            excluded_models.append({"model": item["name"], "reason": str(exc)})
    if not volumes and not conceptual_surface:
        raise ValueError("none of the model volumes meets the requested evidence support")
    from mining_pipeline.core.drilling.validation import validate_observations

    training_ids = set(chemistry.sample_id.astype(str))
    if integrated is not None and len(integrated.historical):
        training_ids.update(integrated.historical.sample_id.astype(str))
    validation_table, scientific_validation = validate_observations(
        spec.get("validation_observations", []),
        volumes,
        resolve=path,
        epsg=epsg,
        training_sample_ids=training_ids,
    )
    if len(validation_table):
        validation_table.to_csv(output / "Independent_Model_Validation.csv", index=False)
    sample_description = "field-screening" if conceptual_surface else "analytical"
    print(
        f"Loaded {len(volumes)} model volumes, "
        f"{chemistry.sample_id.nunique()} located {sample_description} samples",
        flush=True,
    )
    if reuse_search:
        assert previous is not None
        holes = pd.read_csv(output / "Drill_Collars.csv")
        candidates = pd.read_csv(output / "Drill_Candidates.csv")
        profiles = {
            row.candidate_id: pd.read_csv(output / f"{row.drill_hole_id}_Model_Profile.csv")
            for row in holes.itertuples()
        }
        rejected = previous["rejected_candidates"]
    else:
        if conceptual_surface:
            from mining_pipeline.core.drilling.surface_scout import plan_surface_scout_holes

            holes, candidates, profiles, rejected = plan_surface_scout_holes(
                chemistry,
                assumptions=spec.get("surface_scout_assumptions", {}),
                terrain=terrain,
                boundary=search_area,
                epsg=epsg,
                rigs=rigs,
                settings=settings,
                integrated=integrated,
                committed_holes=committed,
            )
        else:
            holes, candidates, profiles, rejected = plan_holes(
                volumes,
                chemistry,
                terrain=terrain,
                boundary=search_area,
                epsg=epsg,
                rigs=rigs,
                settings=settings,
                integrated=integrated,
                committed_holes=committed,
            )
    screening_thresholds = (
        previous.get("screening_thresholds", [])
        if reuse_search and previous is not None
        else holes.attrs.get("screening_thresholds", [])
    )
    if conceptual_surface:
        thresholds = pd.DataFrame(screening_thresholds)
        if holes.empty:
            abstention = output / "Conceptual_Planning_Abstention.json"
            abstention.write_text(
                json.dumps(
                    {
                        "processing_completed": True,
                        "planning_mode": planning_mode,
                        "readiness": "HOLD",
                        "qualified_proposals": 0,
                        "located_screening_samples": int(chemistry.sample_id.nunique()),
                        "screening_thresholds": screening_thresholds,
                        "rejected_candidates": rejected,
                        "sources": sources,
                        "computation_identity": planner_identity(),
                    },
                    indent=2,
                    allow_nan=False,
                )
                + "\n",
                encoding="utf-8",
            )
            raise ValueError(
                f"No conceptual collar meets the recorded support and feasibility rules; "
                f"completed processing and abstention evidence: {abstention}"
            )
    if integrated is not None:
        from mining_pipeline.core.drilling.prognosis import describe_intersections

        for table in (holes, candidates):
            for index, row in table.iterrows():
                for key, value in integrated.describe_hole(row).items():
                    table.loc[index, key] = value
        if not conceptual_surface:
            forecast = describe_intersections(holes, volumes, profiles)
            forecast.to_csv(output / "Model_Prognosis.csv", index=False)
    holes.to_csv(output / "Drill_Collars.csv", index=False)
    if committed:
        pd.DataFrame(committed).to_csv(output / "Committed_Drill_Collars.csv", index=False)
    surface_context = []
    if spec.get("surface_context"):
        from mining_pipeline.core.drilling.context import summarize

        context = summarize(holes, spec["surface_context"], resolve=path, epsg=epsg)
        context.to_csv(output / "Drill_Surface_Context.csv", index=False)
        surface_context = context.to_dict("records")
    candidates.to_csv(output / "Drill_Candidates.csv", index=False)
    chemistry.to_csv(output / "Geochemistry_Results.csv", index=False)
    thresholds.to_csv(output / "Geochemistry_Thresholds.csv", index=False)
    for row in holes.to_dict("records"):
        profiles[row["candidate_id"]].to_csv(
            output / f"{row['drill_hole_id']}_Model_Profile.csv", index=False
        )
    metadata = {
        "project": spec["project"],
        "epsg": epsg,
        "planning_mode": planning_mode,
        "readiness": "HOLD" if conceptual_surface else "SUBJECT_TO_RECORDED_PREREQUISITES",
        "surface_scout_assumptions": spec.get("surface_scout_assumptions", {}),
        "screening_thresholds": screening_thresholds,
        "readiness_gate_records": readiness_records,
        "readiness_gates": readiness_notes
        or (
            [
                "Returned laboratory confirmation and field validation remain unavailable.",
                "Geological structure, continuity and subsurface target depth remain unverified.",
                "Collar survey, vertical datum, access, pad, water, permits and mobilisation require verification.",
            ]
            if conceptual_surface
            else []
        ),
        "settings": asdict(settings),
        "committed_hole_ids": [r["drill_hole_id"] for r in committed],
        "programme_scope": "Remaining proposals; committed holes retain their recorded design"
        if committed
        else "New drill programme",
        "equipment": equipment,
        "coordinate_convention": "Easting/northing in project CRS; azimuth clockwise from grid north, dip negative below horizontal; length measured downhole",
        "elevation_convention": (
            "Actual collar elevation remains unrecorded. Separate display elevations use the explicitly declared terrain scenario."
            if conceptual_surface
            else "Input terrain and model coordinate references as declared; any configured elevation shifts are assumptions unless independently validated."
        ),
        "terrain_metadata": spec.get("terrain_metadata", {}),
        "sources": sources,
        "geochemistry_contracts": chemistry.attrs.get("scientific_contracts", []),
        "design_assumptions": {
            "trajectory": "Straight, undeviated proposed hole; downhole length is not true geological width",
            "terrain": "Finite source terrain required along collar-to-toe path; slope uses a 25 m baseline",
            "subsurface": "Model cell response and orientation are predictions, with nonunique geological causes",
            "field_constraints": "Pad, access, water, permits and hole deviation remain unverified",
            "uncertainty": "Unknown unless supplied; deterministic perturbations are sensitivity scenarios, not probabilities",
        },
        "input_snapshot_version": SNAPSHOT_VERSION,
        "computation_identity": planner_identity(),
        "search_artifacts": search_artifacts(output),
        "scientific_validation": scientific_validation,
        "input_spec": spec,
        "rejected_candidates": rejected,
        "excluded_models": excluded_models,
        "surface_context": surface_context,
        "model_thresholds": [
            {
                "name": v.name,
                "family": v.family,
                "quantity": v.quantity,
                "threshold": v.threshold,
                "supported_cells": int(v.valid.sum()),
                "doi_available": v.doi_available,
                "doi_threshold": v.doi_threshold,
                "normalized_rms": v.normalized_rms,
                "fit_assessment": v.fit_assessment,
                "qualification": v.qualification,
                "scientific_metadata": v.scientific_metadata,
                "unit": v.unit,
                "threshold_basis": "physical-volume-weighted inverse CDF of supported native model cells",
                "support_masks": sorted(v.support_masks or {}),
            }
            for v in volumes
        ],
        "initial_metres": float(holes.loc[holes.stage == "INITIAL", "planned_depth_m"].sum()),
        "reserve_metres": float(holes.loc[holes.stage == "RESERVE", "planned_depth_m"].sum()),
        "score": "drill-search-v1; relative utility only; not Phase 10 merit, ore probability or economic value",
        "limits": spec.get("limits", []),
        "qualifications": programme_qualifications(volumes=volumes, integrated=integrated),
        "live_ai_provider_used": False,
        "external_delivery_used": False,
        "verified_magnetic_sources": verified_magnetic_sources,
        "verified_ip_sources": verified_ip_sources,
        "integrated_evidence": bool(integrated is not None),
        "source_diagnostics": chemistry.attrs.get("source_diagnostics", []),
        "scoring_policy": {
            "pxrf_contributes": integrated is not None,
            "pxrf_weight": 10.0 if integrated is not None else 0.0,
            "laboratory_weight": 20.0,
            "station_saturation_count": 3,
            "same_station_combination": "maximum of laboratory and pXRF contributions",
            "calibration_state": "heuristic_relative_utility; not a probability",
        },
    }
    if integrated is not None and not conceptual_surface:
        from mining_pipeline.core.drilling.integrated_evidence import ranking_sensitivity
        from mining_pipeline.core.drilling.surfaces import intersection_sensitivity

        ranking_sensitivity(candidates).to_csv(output / "Ranking_Sensitivity.csv", index=False)
        pd.DataFrame(
            intersection_sensitivity(
                holes,
                volumes,
                terrain=terrain,
                elevation_offsets_m=spec["integrated_evidence"].get(
                    "elevation_scenarios_m", [-25, 0, 25]
                ),
            )
        ).to_csv(output / "Intersection_Scenarios.csv", index=False)
        metadata["score"] = (
            "drill-search-v2; IP 40, magnetics 25, surface chemistry max(laboratory 20, pXRF 10), nearby historical 15 quality/distance weighted, mapped context max configured weight. Relative utility, not discovery probability."
        )
    if conceptual_surface:
        metadata["score"] = (
            "Relative field-screening site priority within declared populations; "
            "not a GO decision, mineralisation probability, assay grade or subsurface prediction."
        )
        metadata["scoring_policy"] = {
            "purpose": "conceptual_surface",
            "decision_use": "diagnostic_only",
            "readiness": "HOLD",
            "subsurface_model_contribution": False,
            "independent_assay_confirmation": False,
            "calibration_state": "relative_field_screening; not a probability",
        }
        metadata["design_assumptions"]["subsurface"] = (
            "Target depth, orientation and length are explicit design assumptions. "
            "No supported model intersection or mineralisation interval is predicted."
        )
    (output / "Drill_Programme.json").write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
    )
    if render:
        write_delivery(
            output,
            holes=holes,
            chemistry=chemistry,
            volumes=volumes,
            profiles=profiles,
            metadata=metadata,
            terrain=terrain,
            terrain_path=path(spec["terrain"]),
            boundary=boundary,
            planning_boundary=planning_boundary,
            ip_lines=ip_lines,
            magnetic_lines=magnetic_lines,
            context_rasters=[
                resolve_context_descriptor(item, resolve=path)
                for item in spec.get("context_rasters", [])
            ],
            context_vectors=list(context_vectors.values()),
            model_scenes=model_scenes,
            context_tables=context_tables,
            native_models=native_models,
            previous_profile_artifacts=previous_profile_artifacts,
        )
    if integrated is not None and not conceptual_surface and spec.get("trenching") is not None:
        from mining_pipeline.core.trenching.planning import TrenchSettings, plan_trenches
        from mining_pipeline.products.exploration_programme import write_programme

        trenches, stations, rejected_trenches = plan_trenches(
            integrated,
            boundary=search_area,
            terrain=terrain,
            epsg=epsg,
            settings=TrenchSettings(**spec["trenching"]),
            holes=holes,
            volumes=volumes,
        )
        trenches.drop(columns="geometry").to_csv(output / "Trench_Schedule.csv", index=False)
        rejected_trenches.to_csv(output / "Trench_Alternatives.csv", index=False)
        metadata["trench_status"] = "PLANNED" if len(trenches) else "NO_ELIGIBLE_TRENCHES"
        metadata["trench_screening"] = rejected_trenches.to_dict("records")
        (output / "Drill_Programme.json").write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf8"
        )
        write_programme(
            output,
            holes=holes,
            trenches=trenches,
            stations=stations,
            evidence=integrated,
            volumes=volumes,
            terrain=terrain,
            metadata=metadata,
            boundary=search_area,
            render=render,
        )
    print(
        holes[
            [
                "drill_hole_id",
                "stage",
                "easting",
                "northing",
                "azimuth_deg",
                "dip_deg",
                "planned_depth_m",
            ]
        ].to_string(index=False),
        flush=True,
    )
    if spec.get("comparison_designs"):
        from mining_pipeline.core.drilling.design_comparison import evaluate_designs
        from mining_pipeline.products.drill_comparison import write_comparison

        designs = list(spec["comparison_designs"])
        designs.extend(
            {
                "design_id": "UPDATED-" + row["drill_hole_id"],
                "easting": row["easting"],
                "northing": row["northing"],
                "azimuth_deg": row["azimuth_deg"],
                "dip_deg": row["dip_deg"],
                "length_m": row["planned_depth_m"],
                "hypothesis": row["target_rationale"],
                "source": "Current model and integrated-evidence search",
                "group": "Updated initial programme",
            }
            for row in holes.loc[holes.stage == "INITIAL"].to_dict("records")
        )
        comparison_volumes = volumes
        comparison_metadata = metadata
        if "comparison_maximum_target_depth_m" in spec:
            from dataclasses import replace

            comparison_settings = replace(
                settings, maximum_target_depth_m=float(spec["comparison_maximum_target_depth_m"])
            )
            comparison_volumes, comparison_excluded = [], []
            for item in model_specs:
                try:
                    comparison_volumes.append(
                        read_volume(
                            item,
                            terrain=terrain,
                            settings=comparison_settings,
                            ip_lines=ip_lines.geometry.union_all(),
                        )
                    )
                except UnsupportedVolumeError as exc:
                    comparison_excluded.append({"model": item["name"], "reason": str(exc)})
            if not comparison_volumes:
                raise ValueError("none of the model volumes supports the design comparison")
            comparison_metadata = dict(
                metadata,
                comparison_maximum_target_depth_m=comparison_settings.maximum_target_depth_m,
                comparison_excluded_models=comparison_excluded,
                model_thresholds=[
                    {
                        "model": v.name,
                        "quantity": v.quantity,
                        "threshold": v.threshold,
                        "doi_available": v.doi_available,
                    }
                    for v in comparison_volumes
                ],
            )
        design_rows, model_rows, design_profiles = evaluate_designs(
            designs,
            comparison_volumes,
            terrain=terrain,
            boundary=search_area,
            rigs=rigs,
            settings=settings,
            integrated=integrated,
        )
        write_comparison(
            output,
            design_rows,
            model_rows,
            design_profiles,
            metadata=comparison_metadata,
            budgets_m=spec.get("comparison_budgets_m", []),
            notes=spec.get("comparison_notes", []),
            render=render,
        )
    return holes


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
