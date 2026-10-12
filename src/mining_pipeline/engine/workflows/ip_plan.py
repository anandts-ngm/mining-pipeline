"""Resolve reusable evidence products and assemble an IP survey design."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict
from numbers import Integral
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely import force_2d, get_parts, make_valid
from shapely.ops import unary_union

from mining_pipeline.core.ip.planning import (
    PlanSettings,
    coverage_audit,
    design_lines,
    dipole_schedule,
    electrode_stations,
    metric_crs,
    structural_trend,
    true_flags,
)
from mining_pipeline.core.magnetics.bodies import terrain_sampler
from mining_pipeline.core.magnetics.model_quality import doi_support_mask
from mining_pipeline.core.spatial.vector_io import read_boundary, to_target_crs


def assess_targets(targets, samples, magnetic, *, metal_elements, rock_types):
    samples = samples.copy()
    flags = [
        true_flags(samples[c + "_anomalous"]) for c in metal_elements if c + "_anomalous" in samples
    ]
    if not flags:
        raise ValueError("no anomaly flags for the configured metal suite in the sample layer")
    samples["ip_metal_anomaly"] = pd.concat(flags, axis=1).any(axis=1)
    samples["bedrock_sample"] = samples.sample_type.isin(rock_types)
    records = []
    for target in targets.to_dict("records"):
        selected = samples[samples.intersects(target["geometry"])]
        rocks = selected[selected.bedrock_sample & selected.ip_metal_anomaly]
        streams = selected[~selected.bedrock_sample & selected.ip_metal_anomaly]
        other = selected[pd.to_numeric(selected.anomalous_count, errors="coerce").fillna(0) > 0]
        bodies = (
            magnetic[magnetic.intersects(target["geometry"])] if not magnetic.empty else magnetic
        )
        if len(rocks):
            tier, purpose = (
                1,
                "Test whether bedrock metal anomalies continue as a chargeable sulphide system; compare with resistivity.",
            )
        elif len(bodies):
            tier, purpose = (
                2,
                "Test an independently mapped magnetic source for chargeability; a magnetic body need not contain sulphides.",
            )
        elif len(streams):
            tier, purpose = (
                3,
                "Reconnaissance across a stream-geochemistry hypothesis; sediment locations do not locate the bedrock source.",
            )
        elif len(other):
            tier, purpose = (
                4,
                "Resistivity-led reconnaissance of a geochemical target; rare-metal enrichment alone does not predict IP response.",
            )
        else:
            tier, purpose = (
                5,
                "No intersecting analytical anomaly or selected magnetic body supports an IP test at this location.",
            )
        records.append(
            dict(
                target,
                tier=tier,
                purpose=purpose,
                selected=tier < 5,
                independent_families=int(bool(len(rocks) or len(streams) or len(other)))
                + int(bool(len(bodies))),
                bedrock_metal_samples=len(rocks),
                sediment_metal_samples=len(streams),
                other_anomalous_samples=len(other),
                magnetic_bodies=len(bodies),
                sample_ids=";".join(selected.sample_id.astype(str)),
                anomalous_sample_ids=";".join(other.sample_id.astype(str)),
                max_cu_ppm=float(
                    pd.to_numeric(
                        selected.get("Cu_ppm", pd.Series(dtype=float)), errors="coerce"
                    ).max()
                ),
                max_au_ppm=float(
                    pd.to_numeric(
                        selected.get("Au_ppm", pd.Series(dtype=float)), errors="coerce"
                    ).max()
                ),
            )
        )
    result = gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=targets.crs)  # ty: ignore[no-matching-overload]
    result = result.sort_values(
        ["tier", "independent_families", "bedrock_metal_samples", "target_id"],
        ascending=[True, False, False, True],
    ).reset_index(drop=True)
    result["priority"] = np.arange(1, len(result) + 1)
    return result, samples


def structural_trend_parameters(config):
    parameters = {
        "search_radius_m": float(config.get("search_radius_m", 750.0)),
        "minimum_traces": config.get("minimum_traces", 1),
        "minimum_consistency": float(config.get("minimum_consistency", 0.4)),
        "minimum_support_length_m": float(config.get("minimum_support_length_m", 1000.0)),
    }
    tolerance = float(config.get("strike_tolerance_deg", 30.0))
    if not config.get("sources"):
        raise ValueError("structural_trend needs at least one trace source")
    if not math.isfinite(parameters["search_radius_m"]) or parameters["search_radius_m"] <= 0:
        raise ValueError("structural_trend search_radius_m must be positive and finite")
    if (
        not isinstance(parameters["minimum_traces"], Integral)
        or isinstance(parameters["minimum_traces"], bool)
        or parameters["minimum_traces"] < 1
    ):
        raise ValueError("structural_trend minimum_traces must be a positive integer")
    if not 0 <= parameters["minimum_consistency"] <= 1:
        raise ValueError("structural_trend minimum_consistency must be between zero and one")
    support = parameters["minimum_support_length_m"]
    if not math.isfinite(support) or support < 0:
        raise ValueError("structural_trend minimum_support_length_m must be finite and nonnegative")
    if not 0 < tolerance <= 90:
        raise ValueError("structural_trend strike_tolerance_deg must be in (0, 90]")
    return parameters, tolerance


def assign_structural_trends(targets, traces, parameters):
    """Mapped strike for selected targets that have no supplied trend.

    A trend supplied by a target source stays authoritative. Trends are computed on the final
    planning footprint, so a district zone is judged by the ground its lines will cross.
    """
    supplied = targets.trend_deg.notna()
    numeric = pd.to_numeric(targets.trend_deg.where(supplied), errors="coerce")
    if (supplied & ~np.isfinite(numeric.astype(float))).any():
        bad = targets.loc[supplied & ~np.isfinite(numeric.astype(float)), "target_id"].tolist()
        raise ValueError(f"supplied target trends must be finite numbers: {bad}")
    targets["trend_deg"] = numeric.astype(float)
    targets["trend_basis"] = np.where(supplied, "supplied geological trend", "")
    targets["trend_traces"] = 0
    targets["trend_segments"] = 0
    targets["trend_support_m"] = 0.0
    targets["trend_consistency"] = np.nan
    for index, target in targets[targets.selected & ~supplied].iterrows():
        result = structural_trend(target.geometry, traces, **parameters)
        targets.at[index, "trend_deg"] = np.nan if result.trend_deg is None else result.trend_deg
        targets.at[index, "trend_basis"] = result.basis
        targets.at[index, "trend_traces"] = result.traces
        targets.at[index, "trend_segments"] = result.segments
        targets.at[index, "trend_support_m"] = result.support_m
        targets.at[index, "trend_consistency"] = result.consistency
    mapped = targets.selected & ~supplied & targets.trend_deg.notna()
    return int(mapped.sum()), int((targets.selected & supplied).sum())


def assign_geological_units(targets, units, columns):
    """Attributes of the mapped unit covering most of each planning footprint.

    Every unit the footprint touches is listed too, because a line placed on a contact tests
    both rocks. A footprint outside the map keeps empty values rather than a guessed unit.
    """
    for column in columns:
        targets[f"geology_{column}"] = ""
    targets["geology_cover_fraction"] = np.nan
    targets["geology_units_touched"] = ""
    for index, target in targets.iterrows():
        overlap = units.geometry.intersection(target.geometry).area
        if not len(overlap) or overlap.max() <= 0:
            continue
        best = overlap.idxmax()
        for column in columns:
            targets.at[index, f"geology_{column}"] = str(units.at[best, column])
        targets.at[index, "geology_cover_fraction"] = float(overlap[best] / target.geometry.area)
        touched = units.loc[overlap[overlap > 0].sort_values(ascending=False).index, columns[0]]
        targets.at[index, "geology_units_touched"] = ";".join(dict.fromkeys(touched.astype(str)))
    return int((targets.geology_cover_fraction.notna() & targets.selected).sum())


def execute(spec_path: Path, output: Path, *, input_root: Path, work_root: Path, render=True):
    from mining_pipeline.products.ip_plan import write_delivery

    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    epsg = int(spec["epsg"])
    metric_crs(epsg)
    settings = PlanSettings(**spec.get("settings", {}))
    inventory = []

    def resolve(value):
        p = Path(value.format(input=input_root, work=work_root)).expanduser()
        return p.resolve() if p.is_absolute() else (spec_path.parent / p).resolve()

    def fingerprint(p, role):
        with p.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        inventory.append(
            {"path": str(p), "role": role, "bytes": p.stat().st_size, "sha256": digest}
        )

    def read(item, role):
        p = resolve(item["path"])
        fingerprint(p, role)
        frame = gpd.read_file(p, layer=item.get("layer"))
        if frame.empty:
            raise ValueError(f"resolved {role} layer is empty: {p}")
        return to_target_crs(frame, epsg)

    fingerprint(spec_path, "planning specification")
    from mining_pipeline.core.ip.plan_evidence import validate_magnetic_campaign

    magnetic_campaign = validate_magnetic_campaign(spec, resolve, fingerprint)
    boundary_path = resolve(spec["boundary"]["path"])
    fingerprint(boundary_path, "licence boundary")
    boundary = to_target_crs(read_boundary(boundary_path), epsg)
    outline = make_valid(force_2d(boundary.geometry.union_all()))
    samples = read(spec["samples"], "located laboratory results")
    records = []
    for item in spec["targets"]:
        frame = read(item, "target hypothesis")
        for i, row in enumerate(frame.to_dict("records"), 1):
            geometry = make_valid(force_2d(row["geometry"]))
            if geometry.geom_type in {"Point", "MultiPoint"}:
                geometry = geometry.buffer(settings.point_radius_m)
            records.append(
                {
                    "target_id": f"{item['id_prefix']}-{i:02d}",
                    "name": str(
                        row.get(item.get("name_column", "target_id"), f"{item['id_prefix']} {i}")
                    ),
                    "source": item["path"],
                    "source_layer": item.get("layer", ""),
                    "source_rank": str(row.get(item.get("rank_column", "rank"), "")),
                    "trend_deg": row.get(item.get("trend_column", "trend_deg")),
                    "geometry": geometry,
                }
            )
    magnetic = (
        read(spec["magnetic"], "magnetic interpretation")
        if spec.get("magnetic")
        else gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=epsg)  # ty: ignore[no-matching-overload]
    )
    magnetic_input_count = len(magnetic)
    if not magnetic.empty:
        selection = spec["magnetic"].get("selection", {})
        for column, value in selection.items():
            magnetic = magnetic[magnetic[column] == value]
        if "doi_constrained_fraction" in magnetic:
            magnetic = magnetic[
                doi_support_mask(
                    pd.to_numeric(magnetic.doi_constrained_fraction, errors="coerce"),
                    minimum_fraction=spec["magnetic"].get("minimum_doi_constrained_fraction", 0.5),
                )
            ]
        magnetic = magnetic.copy()
        magnetic.geometry = magnetic.geometry.map(force_2d)
    targets = gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=epsg)  # ty: ignore[no-matching-overload]
    targets, samples = assess_targets(
        targets,
        samples,
        magnetic,
        metal_elements=spec["metal_elements"],
        rock_types=spec["rock_sample_types"],
    )
    if spec.get("include_uncovered_bedrock_anomalies", True):
        covered = targets.geometry.union_all()
        extra = samples[
            samples.bedrock_sample
            & samples.ip_metal_anomaly
            & ~samples.intersects(covered)
            & samples.intersects(outline)
        ]
        clusters = unary_union(tuple(extra.geometry.buffer(settings.point_radius_m)))
        for i, geometry in enumerate(
            sorted(get_parts(clusters), key=lambda g: (g.centroid.x, g.centroid.y)), 1
        ):
            if geometry.is_empty:
                continue
            records.append(
                {
                    "target_id": f"ASSAY-{i:02d}",
                    "name": f"Additional bedrock anomaly cluster {i}",
                    "source": spec["samples"]["path"],
                    "source_layer": spec["samples"].get("layer", ""),
                    "source_rank": "",
                    "trend_deg": None,
                    "geometry": geometry,
                }
            )
        targets = gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=epsg)  # ty: ignore[no-matching-overload]
        targets, samples = assess_targets(
            targets,
            samples,
            magnetic,
            metal_elements=spec["metal_elements"],
            rock_types=spec["rock_sample_types"],
        )
    if spec.get("include_uncovered_magnetic_anomalies", False) and not magnetic.empty:
        uncovered = magnetic[
            ~magnetic.intersects(targets.geometry.union_all()) & magnetic.intersects(outline)
        ]
        areas = [
            geometry.buffer(settings.point_radius_m)
            if geometry.geom_type in {"Point", "MultiPoint"}
            else geometry
            for geometry in uncovered.geometry
        ]
        clusters = unary_union(areas).intersection(outline)
        for i, geometry in enumerate(
            sorted(get_parts(clusters), key=lambda g: (g.centroid.x, g.centroid.y)), 1
        ):
            if geometry.is_empty or geometry.area == 0:
                continue
            records.append(
                {
                    "target_id": f"MAG-{i:02d}",
                    "name": f"Additional magnetic anomaly cluster {i}",
                    "source": spec["magnetic"]["path"],
                    "source_layer": spec["magnetic"].get("layer", ""),
                    "source_rank": "",
                    "trend_deg": None,
                    "geometry": geometry,
                }
            )
        targets = gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=epsg)  # ty: ignore[no-matching-overload]
        targets, samples = assess_targets(
            targets,
            samples,
            magnetic,
            metal_elements=spec["metal_elements"],
            rock_types=spec["rock_sample_types"],
        )
    targets["within_licence"] = targets.intersects(outline)
    targets["selected"] &= targets.within_licence
    hypotheses = targets.copy()
    focus_distance = float(spec.get("focus_to_support_distance_m", 0))
    if not np.isfinite(focus_distance) or focus_distance < 0:
        raise ValueError("focus_to_support_distance_m must be finite and nonnegative")
    targets["hypothesis_area_ha"] = targets.geometry.area / 10000
    if focus_distance:
        for index, target in targets[targets.selected].iterrows():
            local = samples[samples.intersects(target.geometry)]
            if target.bedrock_metal_samples:
                local = local[local.bedrock_sample & local.ip_metal_anomaly]
            else:
                local = local[pd.to_numeric(local.anomalous_count, errors="coerce").fillna(0) > 0]
            supports = list(local.geometry.buffer(focus_distance))
            if not magnetic.empty:
                supports += list(
                    magnetic[magnetic.intersects(target.geometry)].geometry.buffer(focus_distance)
                )
            focused = unary_union(supports).intersection(target.geometry).intersection(outline)
            if focused.is_empty:
                raise ValueError(f"selected target has no located support: {target.target_id}")
            targets.at[index, "geometry"] = focused
    targets["planning_area_ha"] = targets.geometry.area / 10000
    structural_metadata = None
    if spec.get("structural_trend"):
        config = spec["structural_trend"]
        parameters, tolerance = structural_trend_parameters(config)
        frames, source_records = [], []
        for item in config["sources"]:
            weight = float(item.get("weight", 1.0))
            if not math.isfinite(weight) or weight <= 0:
                raise ValueError("structural trace weight must be positive and finite")
            frame = read(item, "structural trace")[["geometry"]].copy()
            frame["weight"] = weight
            frames.append(frame)
            source_records.append(
                {
                    "path": str(resolve(item["path"])),
                    "layer": item.get("layer", ""),
                    "description": item.get("description", ""),
                    "weight": weight,
                    "features": len(frame),
                }
            )
        traces = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=epsg)  # ty: ignore[no-matching-overload]
        mapped, supplied = assign_structural_trends(targets, traces, parameters)
        structural_metadata = {
            "sources": source_records,
            "parameters": dict(parameters, strike_tolerance_deg=tolerance),
            "trace_features": len(traces),
            "targets_selected": int(targets.selected.sum()),
            "targets_with_mapped_trend": mapped,
            "targets_with_supplied_trend": supplied,
            "method": (
                "Length-weighted axial (doubled-angle) mean of mapped trace segments within the "
                "search radius of each planning footprint; traverses cross that strike at right "
                "angles. Footprints with too little trace length or disagreeing traces keep the "
                "long-axis rule."
            ),
        }
    geology_metadata = None
    if spec.get("geological_units"):
        config = spec["geological_units"]
        columns = list(config.get("columns", []))
        units = read(config, "geological unit map")
        if not columns or any(column not in units for column in columns):
            raise ValueError(f"geological_units columns must name unit-map fields: {columns}")
        matched = assign_geological_units(targets, units, columns)
        geology_metadata = {
            "path": str(resolve(config["path"])),
            "layer": config.get("layer", ""),
            "description": config.get("description", ""),
            "columns": columns,
            "units": len(units),
            "targets_selected": int(targets.selected.sum()),
            "targets_with_unit": matched,
            "method": "Unit covering the largest share of each planning footprint; every touched unit listed.",
        }
    chosen = targets[targets.selected].copy()
    if chosen.empty:
        raise ValueError("no target intersects both the licence and the configured evidence")
    # Smaller local targets already inside a district grid are covered by that grid first.
    # Add local lines only if that grid does not actually cross their footprints.
    design_order = chosen.loc[chosen.geometry.area.sort_values(ascending=False).index]
    designed = []
    audit_records = []
    for _, target in design_order.iterrows():
        if designed:
            previous = pd.concat(designed, ignore_index=True)
            nominal_coverage = unary_union(
                tuple(previous.geometry.buffer(settings.line_spacing_m / 2))
            )
            clipped_target = target.geometry.intersection(outline)
            if nominal_coverage.buffer(0.01).covers(clipped_target) and any(
                line.intersects(clipped_target) for line in previous.geometry
            ):
                audit_records.append(
                    {
                        "target_id": target.target_id,
                        "status": "COVERED_BY_EXISTING_GRID",
                        "lines": 0,
                    }
                )
                continue
        for component in get_parts(target.geometry):
            component_frame = chosen[chosen.target_id == target.target_id].copy()
            component_frame.geometry = [component]
            new_lines, audit = design_lines(component_frame, outline, settings)
            if not new_lines.empty:
                new_lines["line_id"] = [
                    f"IP-{sum(len(x) for x in designed) + i + 1:03d}" for i in range(len(new_lines))
                ]
                designed.append(new_lines)
            audit_records.extend(audit.to_dict("records"))
    if not designed:
        raise ValueError("licence geometry cannot accommodate any proposed IP line")
    lines = gpd.GeoDataFrame(pd.concat(designed, ignore_index=True), crs=epsg)  # ty: ignore[no-matching-overload]
    lines = lines.sort_values(["priority", "target_id", "role", "line_id"]).reset_index(drop=True)
    lines["line_id"] = [f"IP-{i + 1:03d}" for i in range(len(lines))]
    coverage = coverage_audit(chosen, lines, settings)
    if not coverage.all_components_crossed.all():
        failed = coverage.loc[~coverage.all_components_crossed, "target_id"].tolist()
        raise ValueError(f"supported targets have no feasible crossing line: {failed}")
    output.mkdir(parents=True, exist_ok=True)
    dem_path = resolve(spec["terrain"]) if spec.get("terrain") else None
    if dem_path:
        fingerprint(dem_path, "ground DEM; no flight-altitude terrain")
    terrain = terrain_sampler(dem_path, epsg=epsg, fallback_elevation=float("nan"))
    stations = electrode_stations(lines, terrain)
    schedule = dipole_schedule(lines, settings)
    for line_id, group in stations.groupby("line_id", sort=False):
        z = group.elevation_m.to_numpy(float)
        have = np.isfinite(z)
        index = lines.line_id == line_id
        lines.loc[index, "terrain_coverage_fraction"] = have.mean()
        lines.loc[index, "terrain_length_m"] = (
            float(np.hypot(np.diff(z), settings.electrode_spacing_m).sum())
            if have.all()
            else np.nan
        )
        lines.loc[index, "maximum_station_slope_deg"] = (
            float(np.degrees(np.arctan2(np.abs(np.diff(z)), settings.electrode_spacing_m)).max())
            if have.all()
            else np.nan
        )
        lines.loc[index, "scheduled_readings"] = int((schedule.line_id == line_id).sum())
    from mining_pipeline.core.ip.plan_evidence import prepare

    evidence = prepare(
        spec,
        output,
        resolve=resolve,
        fingerprint=fingerprint,
        boundary=boundary,
        samples=samples,
        targets=targets,
        terrain=terrain,
        settings=settings,
    )
    boundary_limited = sorted(lines.loc[lines.boundary_limited.astype(bool), "line_id"])
    aperture_limited = sorted(lines.loc[~lines.deep_aperture_at_target.astype(bool), "line_id"])
    terrain_fraction = float(np.isfinite(stations.elevation_m).mean())
    metadata = {
        "project": spec["project"],
        "epsg": epsg,
        "status": "PLANNED_NOT_ACQUIRED",
        "output_profile": spec.get("output_profile", "essentials"),
        "settings": asdict(settings),
        "focus_to_support_distance_m": focus_distance,
        "targets_assessed": len(targets),
        "targets_selected": len(chosen),
        "supported_targets_crossed": int(coverage.crossed.sum()),
        "target_components_crossed": int(coverage.crossed_components.sum()),
        "line_count": len(lines),
        "line_km": float(lines.length_m.sum() / 1000),
        "electrode_stations": len(stations),
        "scheduled_readings": len(schedule),
        "located_lab_samples": len(samples),
        "selected_magnetic_footprints": len(magnetic),
        "input_magnetic_footprints": magnetic_input_count,
        "terrain_station_coverage_fraction": terrain_fraction,
        "boundary_limited_lines": boundary_limited,
        "deep_aperture_limited_lines": aperture_limited,
        "qualifications": [
            "Loke's homogeneous-earth median sensitivity depths (Loke, Table 2) for the "
            "scheduled dipole lengths and n levels are scale indicators, not a depth of "
            "investigation for this ground; pilot signal levels and inversion sensitivity "
            "determine the usable depth.",
            "The ABMN schedule is an acquisition plan, not an instrument upload file. Record "
            "measured electrode XYZ, injected current, primary voltage, stacking errors, complete "
            "decay windows and timings, contact resistance and repeats; no voltage or "
            "chargeability is fabricated.",
            f"{len(boundary_limited)} line(s) are boundary-limited and {len(aperture_limited)} "
            "lack the full deep aperture at their target (flags in IP_Lines.csv); do not "
            "extrapolate full depth beneath their edges.",
            "Traverses cross a supplied geological trend or the target polygon's long axis; the "
            "long axis is a geometry proxy, not measured strike.",
            f"Ground DEM elevations exist at {terrain_fraction:.1%} of electrode stations; blank "
            "elevations remain unknown, and DEM heights, slopes, access and cable routes require "
            "field surveying.",
        ],
        "sources": inventory,
        "notes": spec.get("notes", []),
        "references": spec.get("references", []),
        "gaps": spec.get("gaps", []),
        "live_ai_used": False,
        "external_delivery_used": False,
        "ranking": "bedrock metal support, magnetic hypothesis, sediment reconnaissance, other geochemistry; independent evidence families then sample counts within tier, not a probability",
    }
    if structural_metadata:
        metadata["structural_trend"] = structural_metadata
    if magnetic_campaign:
        metadata["magnetic_campaign"] = magnetic_campaign
    if geology_metadata:
        metadata["geological_units"] = geology_metadata
    if evidence:
        metadata["additional_evidence"] = evidence["metadata"]
    for name, frame in [
        ("IP_Lines", lines),
        ("IP_Electrodes", stations),
        ("IP_Target_Assessment", targets),
    ]:
        frame.drop(columns="geometry").to_csv(
            output / f"{name}.csv", index=False, float_format="%.6f"
        )
    schedule.to_csv(output / "IP_ABMN_Schedule.csv", index=False)
    coverage.to_csv(output / "IP_Target_Coverage.csv", index=False)
    pd.DataFrame(audit_records).to_csv(output / "IP_Design_Audit.csv", index=False)
    (output / "IP_Plan.json").write_text(
        json.dumps(metadata, indent=2, allow_nan=False), encoding="utf-8"
    )
    if render:
        write_delivery(
            output,
            lines=lines,
            stations=stations,
            targets=targets,
            samples=samples,
            magnetic=magnetic,
            boundary=boundary,
            metadata=metadata,
            terrain_path=dem_path,
            hypotheses=hypotheses,
            evidence=evidence,
        )
    return metadata
