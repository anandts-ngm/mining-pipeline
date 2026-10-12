"""Optional spectral, magnetic-derivative and consolidated-traverse planning inputs."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.ip.consolidation import consolidated_lines
from mining_pipeline.core.ip.planning import dipole_schedule, electrode_stations, true_flags
from mining_pipeline.core.magnetics.tilt import tilt_grid
from mining_pipeline.core.remote_sensing.aster_products import resolve_products
from mining_pipeline.core.remote_sensing.aster_spectral import process_scene
from mining_pipeline.core.spatial.vector_io import read_boundary, to_target_crs


def prepare(
    spec, output, *, resolve, fingerprint, boundary, targets, terrain, settings, samples=None
):
    evidence = spec.get("planning_evidence", {})
    if not evidence:
        return None
    epsg = int(spec["epsg"])
    from mining_pipeline.core.ip import evidence_cache

    result: evidence_cache.StaticEvidence = {"rasters": [], "frames": {}, "metadata": {}}
    static_sources = []

    def static_fingerprint(path, role):
        fingerprint(path, role)
        static_sources.append({"path": str(path), "role": role, "sha256": sha256_file(Path(path))})

    if evidence.get("reuse_static_evidence"):
        result = evidence_cache.load(
            resolve(evidence["reuse_static_evidence"]), output, spec, fingerprint, resolve=resolve
        )
    elif evidence.get("aster"):
        config = evidence["aster"]
        scene, buffer_path = resolve(config["scene"]), resolve(config["analysis_boundary"])
        static_fingerprint(scene, "ASTER L1B source scene")
        static_fingerprint(buffer_path, "spectral analysis boundary")
        static_fingerprint(resolve(spec["boundary"]["path"]), "licence boundary")
        static_fingerprint(resolve(spec["samples"]["path"]), "located laboratory results")
        buffer = to_target_crs(read_boundary(buffer_path), epsg)
        if not buffer.geometry.union_all().buffer(1).covers(boundary.geometry.union_all()):
            raise ValueError("spectral analysis boundary does not contain the licence")
        rasters, alterations, metadata = process_scene(
            scene,
            output / "evidence" / "aster",
            buffer.geometry.union_all(),
            epsg=epsg,
            percentile=config.get("percentile", 95.0),
            min_area_m2=config.get("minimum_polygon_area_m2", 20000.0),
            corrected_products=resolve_products(
                config.get("corrected_products", []), resolve, static_fingerprint
            ),
        )
        alterations["within_licence"] = alterations.intersects(boundary.geometry.union_all())
        result["rasters"].extend(rasters)
        result["frames"].update(analysis_boundary=buffer, alteration_hypothesis=alterations)
        result["metadata"]["aster"] = metadata
        if evidence.get("geological_mapping"):
            from mining_pipeline.core.remote_sensing.aster_geology import build_mapping

            products, frames, geology = build_mapping(
                rasters,
                output / "evidence" / "geology",
                aoi=buffer.geometry.union_all(),
                epsg=epsg,
                spec=evidence["geological_mapping"],
                resolve=resolve,
                fingerprint=static_fingerprint,
                anomaly_samples=samples[
                    true_flags(samples.ip_metal_anomaly) & true_flags(samples.bedrock_sample)
                ]
                if samples is not None
                else None,
            )
            result["rasters"].extend(products)
            result["frames"].update(frames)
            result["metadata"]["geological_mapping"] = geology
        evidence_cache.save(output, result, spec, static_sources, resolve=resolve)
    elif evidence.get("geological_mapping"):
        raise ValueError("geological mapping requires configured ASTER source products")
    if "alteration_hypothesis" in result["frames"]:
        alterations = result["frames"]["alteration_hypothesis"]
        for index, target in targets.iterrows():
            intersecting = alterations[alterations.intersects(target.geometry)]
            targets.loc[index, "aster_hypotheses"] = len(intersecting)
            targets.loc[index, "aster_overlap_ha"] = (
                intersecting.geometry.intersection(target.geometry).area.sum() / 10000
            )
        targets["aster_role"] = (
            "Spectral reconnaissance context; not an independently validated alteration score"
        )
    if evidence.get("magnetic_grid"):
        source = resolve(evidence["magnetic_grid"])
        fingerprint(source, "measured magnetic residual grid for tilt derivative")
        descriptor = tilt_grid(
            source,
            output / "evidence" / "MagArrow_Tilt_Derivative.tif",
            edge_cells=evidence.get("tilt_edge_cells", 2),
        )
        result["rasters"].append(descriptor)
        result["metadata"]["tilt"] = descriptor
    if evidence.get("consolidated_lines", True):
        lines, coverage = consolidated_lines(
            targets[targets.selected],
            boundary.geometry.union_all(),
            settings,
            maximum_length_m=evidence.get("maximum_consolidated_length_m", 15000.0),
            strike_tolerance_deg=float(
                (spec.get("structural_trend") or {}).get("strike_tolerance_deg", 30.0)
            ),
        )
        stations = electrode_stations(lines, terrain)
        schedule = dipole_schedule(lines, settings)
        for line in lines.itertuples():
            group = stations[stations.line_id == line.line_id]
            lines.loc[lines.line_id == line.line_id, "terrain_coverage_fraction"] = np.isfinite(
                group.elevation_m
            ).mean()
        alteration = result["frames"].get("alteration_hypothesis")
        if alteration is not None:
            lines["alteration_areas_crossed"] = [
                int((alteration.geometry.intersection(g).length >= 30).sum())
                for g in lines.geometry
            ]
        for name, frame in [
            ("IP_Consolidated_Lines", lines),
            ("IP_Consolidated_Electrodes", stations),
        ]:
            frame.drop(columns="geometry").to_csv(
                output / f"{name}.csv", index=False, float_format="%.6f"
            )
        schedule.to_csv(output / "IP_Consolidated_ABMN_Schedule.csv", index=False)
        coverage.to_csv(output / "IP_Consolidated_Coverage.csv", index=False)
        result["frames"].update(consolidated_ip_line=lines, consolidated_electrode=stations)
        result["metadata"]["consolidated"] = {
            "line_count": len(lines),
            "line_km": float(lines.length_m.sum() / 1000),
            "targets_crossed": int(coverage.target_id.nunique()),
            "components_crossed": int(coverage.component_id.nunique()),
            "maximum_length_m": evidence.get("maximum_consolidated_length_m", 15000.0),
            "actual_minimum_length_m": float(lines.length_m.min()),
            "actual_maximum_length_m": float(lines.length_m.max()),
            "length_limited_lines": int(lines.length_limited.sum()),
            "boundary_limited_lines": int(lines.boundary_limited.sum()),
            "method": "Greedy actual-area crossing search with pairwise and orthogonal regression candidate directions; not a proven global optimum.",
            "role": (
                "Alternative reconnaissance profiles, capped at "
                f"{evidence.get('maximum_consolidated_length_m', 15000.0):g} m. "
                "They cross target areas but do not replace the lateral resolution or "
                "strike-normal geometry of the full grid. Endpoint support is recorded per line."
            ),
        }
        if "strike_compatible_fraction" in lines:
            result["metadata"]["consolidated"].update(
                method=result["metadata"]["consolidated"]["method"]
                + " Mapped-strike-normal candidates are added, and among equal-coverage options"
                " the strike-compatible line is preferred.",
                strike_compatible_lines=int((lines.strike_compatible_fraction == 1).sum()),
                lines_crossing_mapped_strike=int((lines.mapped_strike_components > 0).sum()),
            )
    (output / "IP_Evidence.json").write_text(
        json.dumps(result["metadata"], indent=2, allow_nan=False), encoding="utf-8"
    )
    return result


def validate_magnetic_campaign(spec, resolve, fingerprint):
    """Keep target picks and the tilt source tied to the same declared campaign."""
    magnetic = spec.get("magnetic", {})
    if not magnetic.get("campaign_manifest"):
        return None
    manifest_path = resolve(magnetic["campaign_manifest"])
    fingerprint(manifest_path, "magnetic planning campaign")
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    outputs = {(manifest_path.parent / p).resolve() for p in manifest["outputs"]}
    products = {"magnetic target evidence": resolve(magnetic["path"])}
    grid = spec.get("planning_evidence", {}).get("magnetic_grid")
    if grid:
        products["magnetic tilt source"] = resolve(grid)
    for role, path in products.items():
        if path not in outputs or not path.is_relative_to(manifest_path.parent):
            raise ValueError(f"{role} does not belong to the declared magnetic campaign: {path}")
    return {
        "manifest": str(manifest_path),
        "run_id": manifest.get("run_id"),
        "products": {role: str(path) for role, path in products.items()},
    }
