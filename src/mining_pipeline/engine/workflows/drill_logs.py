"""Refresh drill logs in an existing scene, retaining completed scientific models."""

import json
from importlib.metadata import version
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pyproj import CRS

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.code_identity import asset_path
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.renamed_keys import current_keys
from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.core.drilling import interval_logs, trajectories
from mining_pipeline.core.drilling.interval_logs import (
    ElementTrack,
    LogChannel,
    PointChannel,
    build_scene_logs,
)
from mining_pipeline.core.magnetics import bodies
from mining_pipeline.products.scene_assets import write_scene_document
from mining_pipeline.products.scene_update import copy_scene_links

#: The viewer scripts that draw and explain the logs on the page, bound into the run's code
#: identity and listed among the report's implementation hashes.
PROVENANCE_ASSETS = (
    "../../products/viewer/scene_asset_loader.js",
    "../../products/viewer/scene_drill_logs.js",
    "../../products/viewer/scene_inspection.js",
    "../../products/viewer/scene_page.js",
)


class SurveyStation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    depth_m: float = Field(ge=0)
    azimuth_deg: float = Field(ge=0, lt=360)
    dip_deg_below_horizontal: float = Field(ge=-90, le=90)


class DepositCrossing(BaseModel):
    """A stretch of a hole inside a deposit-hypothesis body the view draws
    (``scene_deposits.hole_crossings``): its depths along the hole, the body, the colour the
    page draws the stretch in and the body's node, whose visibility the stretch follows."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    from_m: float = Field(ge=0)
    to_m: float = Field(ge=0)
    target: str = Field(min_length=1)
    body: str = Field(min_length=1)
    rank: int = Field(ge=1)
    ranked: int = Field(ge=1)
    area: str | None = None
    leading_model: str | None = None
    colour: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    node_id: str = Field(min_length=1)
    read_by: str = Field(min_length=1)

    @model_validator(mode="after")
    def ordered(self):
        if not self.to_m > self.from_m:
            raise ValueError("a crossing ends below where it starts")
        return self


class MeasuredHole(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(min_length=1)
    kind: Literal["current", "historical"] = "current"
    e: float
    n: float
    z: float
    depth_m: float | None = Field(default=None, gt=0)
    position_basis: str = Field(min_length=1)
    elevation_basis: str = Field(min_length=1)
    survey_record: str = Field(min_length=1)
    path_basis: str = ""
    azimuth_reference: Literal["grid"] = "grid"
    surveys: list[SurveyStation] = Field(default_factory=list)
    #: The sub-area of the licence a licence view lists the hole under; none where no single area
    #: holds its collar or the view has no areas.
    area: str | None = None
    #: A historical hole located but never given a depth: it has a collar and no path, and the
    #: page marks the collar (``drill_style.drillhole_path``).
    collar_only: Literal[True] | None = None
    #: The stretches of the hole inside the view's deposit-hypothesis bodies, none where it
    #: passes through none.
    deposit_crossings: list[DepositCrossing] | None = None

    @model_validator(mode="after")
    def survey_depths(self):
        if self.collar_only:
            if (
                self.depth_m is not None
                or self.surveys
                or self.kind != "historical"
                or self.deposit_crossings
            ):
                raise ValueError("a collar-only hole is historical and has no depth or survey")
            return self
        if self.deposit_crossings and any(
            item.to_m > (self.depth_m or 0) + 1e-6 for item in self.deposit_crossings
        ):
            raise ValueError("a deposit crossing reaches below the hole's recorded depth")
        if self.depth_m is None or not self.surveys:
            raise ValueError("a measured hole needs its depth and at least one survey station")
        if any(station.depth_m > self.depth_m for station in self.surveys):
            raise ValueError("survey station exceeds recorded hole depth")
        return self


class HoleLogs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hole_id: str
    channels: list[LogChannel] = Field(default_factory=list)
    point_channels: list[PointChannel] = Field(default_factory=list)
    #: The hole's core pXRF on the fixed element scales, one track per element drawn.
    element_tracks: list[ElementTrack] = Field(default_factory=list)
    trajectory: Literal["recorded", "planned_projection", "local_illustration"] = "recorded"
    projection_basis: str = ""

    @model_validator(mode="after")
    def projection(self):
        if self.trajectory != "recorded" and not self.projection_basis.strip():
            raise ValueError(
                "planned projections and local illustrations require an explicit basis"
            )
        if self.element_tracks and self.trajectory != "recorded":
            raise ValueError("core pXRF tracks are drawn on recorded holes only")
        return self


class LogSpecification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    coordinate_mode: Literal["projected", "local_hole"] = "projected"
    epsg: int | None = None
    holes: list[MeasuredHole] = Field(default_factory=list)
    logs: list[HoleLogs] = Field(default_factory=list)
    #: The fixed element scales the holes' element tracks are classed on
    #: (``drill_pxrf_tracks.scale_record``), which the page draws and explains them by.
    element_scales: dict | None = None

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
        if any(item.element_tracks for item in self.logs) and self.element_scales is None:
            raise ValueError("core pXRF tracks need the element scales they are classed on")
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
        record = item.model_dump(exclude_none=True) | {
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
        matches[0]["element_tracks"] = [track.model_dump() for track in item.element_tracks]
    if spec.element_scales is not None:
        scene["element_scales"] = spec.element_scales


def carried_scene(scene_path: Path, folder: Path) -> tuple[dict, str, dict[str, str]]:
    """The scene of ``scene_path`` (a scene's JSON or a page) as a page written into ``folder``
    carries it, the digest of its value as read, and the files it links to that were copied."""

    scene = read_scene_payload(scene_path)
    original = sha256_value(scene)
    # The scene is written again with today's viewer, which reads its keys under their current
    # names; one written before a key was renamed holds it under the old name.
    scene = current_keys(scene)
    # Written to another folder, the scene takes copies of everything it links to, so the
    # export does not depend on the folder it came from.
    scene, linked = copy_scene_links(scene, scene_path.parent, folder)
    return scene, original, linked


def execute(
    scene_path: Path,
    output: Path,
    *,
    specification: Path | None = None,
):
    assets = scene_asset_dependencies(
        read_scene_payload(scene_path, hydrate=False), scene_path.parent
    )
    input_hash = sha256_file(scene_path)
    scene, original_scene, linked = carried_scene(scene_path, output.parent)
    if specification:
        _apply_spec(
            scene, LogSpecification.model_validate_json(specification.read_text(encoding="utf8"))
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
        "element_tracks": len(logs["element_tracks"]),
        "element_track_spans": sum(len(t["spans"]) for t in logs["element_tracks"]),
        "point_records": sum(len(p["records"]) for t in logs["point_tracks"] for p in t["points"]),
        "located_point_records": sum(
            len(p["records"])
            for t in logs["point_tracks"]
            for p in t["points"]
            if p["point"] is not None
        ),
        "coordinate_mode": scene.get("coordinate_mode", "projected"),
        "issues": logs["issues"],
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
                *(asset_path(Path(__file__), asset) for asset in PROVENANCE_ASSETS),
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
