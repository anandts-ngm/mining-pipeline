"""Refresh drill logs in an existing scene, retaining completed scientific models."""

import json
from importlib.metadata import version
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pyproj import CRS

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.core.drilling import interval_logs, trajectories
from mining_pipeline.core.drilling.interval_logs import LogChannel, PointChannel, build_scene_logs
from mining_pipeline.core.magnetics import bodies
from mining_pipeline.products.scene_assets import write_scene_document
from mining_pipeline.products.scene_update import copy_scene_links


class SurveyStation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    depth_m: float = Field(ge=0)
    azimuth_deg: float = Field(ge=0, lt=360)
    dip_deg_below_horizontal: float = Field(ge=-90, le=90)


class MeasuredHole(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(min_length=1)
    kind: Literal["current", "historical"] = "current"
    e: float
    n: float
    z: float
    depth_m: float = Field(gt=0)
    position_basis: str = Field(min_length=1)
    elevation_basis: str = Field(min_length=1)
    survey_record: str = Field(min_length=1)
    path_basis: str = ""
    azimuth_reference: Literal["grid"] = "grid"
    surveys: list[SurveyStation] = Field(min_length=1)

    @model_validator(mode="after")
    def survey_depths(self):
        if any(station.depth_m > self.depth_m for station in self.surveys):
            raise ValueError("survey station exceeds recorded hole depth")
        return self


class HoleLogs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hole_id: str
    channels: list[LogChannel] = Field(default_factory=list)
    point_channels: list[PointChannel] = Field(default_factory=list)
    trajectory: Literal["recorded", "planned_projection", "local_illustration"] = "recorded"
    projection_basis: str = ""

    @model_validator(mode="after")
    def projection(self):
        if self.trajectory != "recorded" and not self.projection_basis.strip():
            raise ValueError(
                "planned projections and local illustrations require an explicit basis"
            )
        return self


class LogSpecification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    coordinate_mode: Literal["projected", "local_hole"] = "projected"
    epsg: int | None = None
    holes: list[MeasuredHole] = Field(default_factory=list)
    logs: list[HoleLogs] = Field(default_factory=list)

    @model_validator(mode="after")
    def coordinates(self):
        if self.coordinate_mode == "local_hole":
            if self.epsg is not None or self.holes:
                raise ValueError(
                    "local illustrations cannot declare an EPSG or supplied measured collars"
                )
            if any(item.trajectory != "local_illustration" for item in self.logs):
                raise ValueError(
                    "local hole logs require an explicitly labelled local illustration"
                )
        else:
            if self.epsg is None:
                raise ValueError("projected drill logs require an EPSG")
            if any(item.trajectory == "local_illustration" for item in self.logs):
                raise ValueError("local illustrations cannot be attached to projected scenes")
        return self


def _apply_spec(scene, spec):
    if spec.coordinate_mode != scene.get("coordinate_mode", "projected"):
        raise ValueError("drill log and scene coordinate modes must agree")
    if spec.epsg != scene["epsg"]:
        raise ValueError("drill log and scene CRS must agree")
    if spec.coordinate_mode == "projected":
        crs = CRS.from_epsg(spec.epsg)
        if not crs.is_projected or any(
            axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2]
        ):
            raise ValueError("drill trajectories require a projected CRS in metres")
    holes = scene.setdefault("drillholes", [])
    supplied = [h.id for h in spec.holes]
    if len(supplied) != len(set(supplied)):
        raise ValueError("duplicate supplied collar identifiers")
    for item in spec.holes:
        matches = [h for h in holes if h["id"] == item.id and h.get("kind") != "proposed"]
        if len(matches) > 1:
            raise ValueError("ambiguous existing collar identity")
        record = item.model_dump() | {
            "label": item.id,
            "path_basis": item.path_basis
            or "Minimum-curvature display from supplied grid-north stations; "
            "the final supplied tangent is extended for display. "
            + item.survey_record,
        }
        if matches:
            matches[0].update(record)
        else:
            holes.append(record)
    supplied_logs = [h.hole_id for h in spec.logs]
    if len(supplied_logs) != len(set(supplied_logs)):
        raise ValueError("duplicate supplied hole logs")
    for item in spec.logs:
        proposed = item.trajectory == "planned_projection"
        matches = [
            h
            for h in holes
            if h["id"] == item.hole_id and (h.get("kind") == "proposed") == proposed
        ]
        if len(matches) != 1:
            raise ValueError(
                f"logs need one {'planned' if proposed else 'measured or historical'} collar: {item.hole_id}"
            )
        channels = [c.model_dump() for c in item.channels]
        point_channels = [c.model_dump() for c in item.point_channels]
        if proposed:
            for channel in channels:
                channel["key"] = "projected_" + channel["key"]
                channel["label"] += " · projected onto plan"
                for row in channel["intervals"]:
                    row["method"] = (
                        "Provisional projection onto planned trajectory; " + row["method"]
                    )
                    row["notes"] = item.projection_basis + " " + row["notes"]
            for channel in point_channels:
                channel["key"] = "projected_" + channel["key"]
                channel["label"] += " · projected onto plan"
                for row in channel["points"]:
                    row["method"] = (
                        "Provisional projection onto planned trajectory; " + row["method"]
                    )
                    row["notes"] = item.projection_basis + " " + row["notes"]
        if item.trajectory == "local_illustration":
            hole = matches[0]
            if hole.get("surveys") or not hole.get("path_basis"):
                raise ValueError(
                    "local logs need an existing explicitly assumed display path, not measured surveys"
                )
            hole["log_projection_basis"] = item.projection_basis
        matches[0]["logs"] = channels
        matches[0]["point_logs"] = point_channels


def _photo_collection(directory, output_parent):
    manifest = json.loads((directory / "Core_Photo_Manifest.json").read_text(encoding="utf8"))
    if manifest.get("status") != "complete":
        raise ValueError("core-photo publication is incomplete")
    if "Core_Interval_Logs.json" not in manifest["files"]:
        raise ValueError("republish the core-photo catalogue with interval logs")
    folder = "Core_Logging/" + sha256_value(manifest["hole_id"])[:12]
    copied = {}
    for relative, expected in manifest["files"].items():
        source = (directory / relative).resolve()
        if not source.is_relative_to(directory.resolve()):
            raise ValueError("core-photo asset is outside the collection")
        if sha256_file(source) != expected:
            raise ValueError(f"core-photo asset changed; republish the catalogue: {relative}")
        if source.suffix.lower() in {".html", ".js", ".jpg", ".png", ".pdf", ".csv", ".json"}:
            target = output_parent / folder / relative
            if not target.exists() or sha256_file(target) != expected:
                atomic_bytes(target, source.read_bytes())
            copied[relative] = expected
    logs = json.loads((directory / "Core_Interval_Logs.json").read_text(encoding="utf8"))
    if logs.get("hole_id") != manifest["hole_id"] or logs.get("version") != 1:
        raise ValueError("core-photo interval identity disagrees with catalogue")
    channels = [LogChannel.model_validate(c).model_dump() for c in logs["channels"]]
    for channel in channels:
        for row in channel["intervals"]:
            if row["photo"] not in copied:
                raise ValueError("interval image is absent from the verified catalogue")
            row["photo"] = f"{folder}/{row['photo']}"
    reference = {
        "hole_id": manifest["hole_id"],
        "photos": manifest["unique_photos"],
        "depth_referenced_rows": manifest["depth_referenced_rows"],
        "url": f"{folder}/Core_Photo_Review.html",
        "source_manifest_sha256": sha256_file(directory / "Core_Photo_Manifest.json"),
    }
    atomic_bytes(
        output_parent / folder / "Portable_Photo_Manifest.json",
        json.dumps(reference | {"files": copied}, indent=2).encode(),
    )
    return reference, channels


def execute(
    scene_path: Path,
    output: Path,
    *,
    specification: Path | None = None,
    core_photos: list[Path] | None = None,
):
    scene = read_scene_payload(scene_path)
    assets = scene_asset_dependencies(
        read_scene_payload(scene_path, hydrate=False), scene_path.parent
    )
    original_scene = sha256_value(scene)
    input_hash = sha256_file(scene_path)
    # Written to another folder, the scene takes copies of everything it links to, so the
    # export does not depend on the folder it came from.
    scene, linked = copy_scene_links(scene, scene_path.parent, output.parent)
    if specification:
        _apply_spec(
            scene, LogSpecification.model_validate_json(specification.read_text(encoding="utf8"))
        )
    for directory in core_photos or []:
        reference, channels = _photo_collection(directory, output.parent)
        scene["core_collections"] = [
            r for r in scene.get("core_collections", []) if r["hole_id"] != reference["hole_id"]
        ] + [reference]
        matches = [
            h
            for h in scene.get("drillholes", [])
            if h["id"] == reference["hole_id"] and h.get("kind") != "proposed"
        ]
        if len(matches) > 1:
            raise ValueError("core-photo hole has ambiguous spatial identity")
        if matches:
            hole = matches[0]
            hole["core_photos"] = reference["url"]
            hole["logs"] = [
                c for c in hole.get("logs", []) if not c["key"].startswith("photo_")
            ] + channels
        reference["spatial_status"] = (
            "linked_to_local_illustration"
            if matches and scene.get("coordinate_mode") == "local_hole"
            else "linked_to_recorded_collar"
            if matches
            else "awaiting_actual_collar"
        )
    logs = build_scene_logs(scene)
    report = {
        "input_sha256": input_hash,
        "input_assets_sha256": {str(path): sha256_file(path) for path in assets},
        "original_scene_sha256": original_scene,
        "scene_sha256": sha256_value(scene),
        "holes": len(scene.get("drillholes", [])),
        "channels": len(logs["channels"]),
        "interval_spans": sum(len(t["spans"]) for t in logs["tracks"]),
        "point_records": sum(len(p["records"]) for t in logs["point_tracks"] for p in t["points"]),
        "located_point_records": sum(
            len(p["records"])
            for t in logs["point_tracks"]
            for p in t["points"]
            if p["point"] is not None
        ),
        "coordinate_mode": scene.get("coordinate_mode", "projected"),
        "issues": logs["issues"],
        "core_collections": scene.get("core_collections", []),
        "linked_assets_sha256": linked,
        "specification_sha256": sha256_file(specification) if specification else None,
        "processing": "Drill interval and point-observation display only; existing inversion and geological model geometry retained",
        "software": {name: version(name) for name in ("mining-pipeline", "numpy", "pydantic")},
        "implementation_sha256": {
            str(path.relative_to(Path(__file__).parents[2])): sha256_file(path)
            for path in [
                Path(__file__),
                Path(interval_logs.__file__),
                Path(trajectories.__file__),
                Path(bodies.__file__),
                Path(__file__).parents[2] / "products" / "scene_browser.py",
                Path(__file__).parents[2] / "products" / "scene_assets.py",
                Path(__file__).parents[2] / "products" / "scene_update.py",
                Path(__file__).parents[2] / "core" / "datasets" / "scene_transport.py",
                Path(__file__).parents[2] / "products" / "scene_asset_loader.js",
                Path(__file__).parents[2] / "products" / "scene_drill_logs.js",
                Path(__file__).parents[2] / "products" / "scene_inspection.js",
            ]
        },
        "overlap_spans": sum(s["status"] == "conflict" for t in logs["tracks"] for s in t["spans"]),
    }
    write_scene_document(output, scene)
    report["output_sha256"] = sha256_file(output)
    atomic_bytes(
        output.with_suffix(".drill_logs.json"),
        json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2).encode("utf8"),
    )
    return report
