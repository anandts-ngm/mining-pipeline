"""Measure prospect polygons and apply explicitly attributed scientific score judgments."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import Field, model_validator

from mining_pipeline.core.datasets.evidence import (
    EvidenceManifestBinding,
    EvidenceRole,
    ResolvedEvidence,
    evidence_bindings,
)
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.datasets.sealed_records import (
    NonEmpty,
    SealedRecord,
    Sha256,
    StrictRecord,
    load_record,
    write_record,
)
from mining_pipeline.core.methodology import load_phase04_migration_contract

PHASE04_SCORECARD_FORMAT_VERSION = "1.0.0"

CRITERION_MAXIMA: tuple[tuple[str, int], ...] = (
    ("geology", 20),
    ("occurrence", 15),
    ("geochemistry", 20),
    ("remote_sensing", 15),
    ("structure", 10),
    ("deposit_model_fit", 10),
    ("access", 5),
    ("confidence", 5),
)
MEASURED_ROLES: tuple[EvidenceRole, ...] = (
    EvidenceRole.ACCESS,
    EvidenceRole.ALTERATION_SUPPORT,
    EvidenceRole.GEOCHEMICAL_ANOMALY,
    EvidenceRole.GEOLOGY,
    EvidenceRole.OCCURRENCE,
    EvidenceRole.STRUCTURE,
)


class Phase04AuthoritativeError(RuntimeError):
    """The authoritative prospect workflow cannot trust an input or output."""


class CriterionScore(StrictRecord):
    criterion_id: NonEmpty
    awarded_points: int = Field(ge=0, le=100)
    rationale: NonEmpty
    evidence_ids: tuple[NonEmpty, ...]
    data_gap: bool

    @model_validator(mode="after")
    def _ordered_evidence(self) -> CriterionScore:
        if tuple(sorted(set(self.evidence_ids))) != self.evidence_ids:
            raise ValueError("criterion evidence IDs must be unique and ordered")
        if self.data_gap and self.awarded_points > 0:
            raise ValueError("a criterion with a data gap cannot receive positive points")
        if self.awarded_points > 0 and not self.evidence_ids:
            raise ValueError("a positive criterion score requires exact evidence identities")
        return self


class ProspectScore(StrictRecord):
    prospect_id: NonEmpty
    scores: tuple[CriterionScore, ...]
    dominant_deposit_model: NonEmpty
    model_confidence: NonEmpty
    missing_model_evidence: tuple[NonEmpty, ...]
    validation_priority: NonEmpty
    confidence: NonEmpty
    limitations: tuple[NonEmpty, ...]
    data_gaps: tuple[NonEmpty, ...]
    next_action: NonEmpty

    @model_validator(mode="after")
    def _complete_score(self) -> ProspectScore:
        actual = tuple((item.criterion_id, item.awarded_points) for item in self.scores)
        if tuple(item[0] for item in actual) != tuple(item[0] for item in CRITERION_MAXIMA):
            raise ValueError("prospect criteria must exactly follow the adopted order")
        maxima = dict(CRITERION_MAXIMA)
        if any(points > maxima[criterion] for criterion, points in actual):
            raise ValueError("prospect criterion score exceeds its adopted maximum")
        for values, description in (
            (self.missing_model_evidence, "missing model evidence"),
            (self.limitations, "limitations"),
            (self.data_gaps, "data gaps"),
        ):
            if tuple(sorted(set(values))) != values:
                raise ValueError(f"prospect {description} must be unique and ordered")
        return self

    @property
    def total_score(self) -> int:
        return sum(item.awarded_points for item in self.scores)


class _Phase04ScorecardIdentity(StrictRecord):
    format_version: Literal["1.0.0"] = PHASE04_SCORECARD_FORMAT_VERSION
    prospect_source_sha256: Sha256
    prospect_layer: NonEmpty
    reviewer: NonEmpty
    reviewer_role: Literal["project-geologist"] = "project-geologist"
    reviewer_authorization_id: NonEmpty
    reviewed_at: datetime
    geometry_review_decision: Literal["accepted"]
    scores: tuple[ProspectScore, ...] = Field(min_length=1)
    limitations: tuple[NonEmpty, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _coherent_scorecard(self) -> _Phase04ScorecardIdentity:
        if self.reviewed_at.tzinfo is None or self.reviewed_at.utcoffset() is None:
            raise ValueError("Phase 04 score review time must be timezone-aware")
        if self.reviewed_at.utcoffset() != UTC.utcoffset(None):
            raise ValueError("Phase 04 score review time must be recorded in UTC")
        ids = tuple(item.prospect_id for item in self.scores)
        if tuple(sorted(set(ids))) != ids:
            raise ValueError("prospect score records must be unique and ordered")
        if tuple(sorted(set(self.limitations))) != self.limitations:
            raise ValueError("scorecard limitations must be unique and ordered")
        return self


class Phase04Scorecard(SealedRecord, _Phase04ScorecardIdentity):
    identity_model = _Phase04ScorecardIdentity
    identity_field = "scorecard_id"
    identity_error = "Phase 04 scorecard identity is invalid"

    scorecard_id: Sha256


def create_phase04_scorecard(
    prospect_path: Path,
    *,
    prospect_layer: str,
    reviewer: str,
    reviewer_authorization_id: str,
    reviewed_at: datetime,
    scores: tuple[ProspectScore, ...],
    limitations: tuple[str, ...],
) -> Phase04Scorecard:
    """Bind human geometry acceptance and score judgments to exact prospect bytes."""

    return Phase04Scorecard.create(
        prospect_source_sha256=sha256_file(Path(prospect_path)),
        prospect_layer=prospect_layer,
        reviewer=reviewer,
        reviewer_authorization_id=reviewer_authorization_id,
        reviewed_at=reviewed_at,
        geometry_review_decision="accepted",
        scores=tuple(sorted(scores, key=lambda item: item.prospect_id)),
        limitations=tuple(sorted(set(limitations))),
    )


@dataclass(frozen=True)
class ProspectRanking:
    """Spatial measurements remain separate from attributed score judgments."""

    ranked: Any
    measurements: Any
    scorecard: Phase04Scorecard
    evidence_manifest_bindings: tuple[EvidenceManifestBinding, ...]


def measure_and_rank_prospects(
    *,
    prospect_path: Path,
    prospect_layer: str,
    scorecard_path: Path,
    evidence: tuple[ResolvedEvidence, ...],
    target_epsg: int,
    supporting_record_ids: tuple[str, ...] = (),
) -> ProspectRanking:
    """Evaluate exact geometry and evidence without an administrative activation lifecycle.

    The caller verifies supporting review records before supplying their identities. Their
    presence records the basis of a judgment; it cannot turn support evidence into observations.
    """

    import geopandas as gpd
    import pandas as pd
    from pyproj import CRS

    crs = CRS.from_epsg(target_epsg)
    if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info):
        raise Phase04AuthoritativeError("prospect measurements require a projected metre CRS")
    scorecard = load_phase04_scorecard(scorecard_path)
    if (
        scorecard.prospect_source_sha256 != sha256_file(prospect_path)
        or scorecard.prospect_layer != prospect_layer
    ):
        raise Phase04AuthoritativeError("scorecard does not bind the exact prospect geometry")
    evidence_ids = {item.record.evidence_id for item in evidence}
    if len(evidence_ids) != len(evidence):
        raise Phase04AuthoritativeError("prospect evidence identities must be unique")
    allowed = evidence_ids | set(supporting_record_ids)
    for item in evidence:
        item.verify_current_artifact()
    for score in scorecard.scores:
        for criterion in score.scores:
            unknown = set(criterion.evidence_ids) - allowed
            if unknown:
                raise Phase04AuthoritativeError(
                    f"prospect score cites evidence outside the selected inputs: {sorted(unknown)}"
                )

    prospects = gpd.read_file(prospect_path, layer=prospect_layer)
    _validate_prospects(prospects, target_epsg)
    prospect_ids = tuple(sorted(str(value).strip() for value in prospects["prospect_id"]))
    if prospect_ids != tuple(item.prospect_id for item in scorecard.scores):
        raise Phase04AuthoritativeError(
            "scorecard prospect identities do not match reviewed geometry"
        )
    prospects = prospects.set_index(prospects["prospect_id"].astype(str).str.strip(), drop=False)
    role_frames = _evidence_frames(evidence, target_epsg)
    measurements: list[dict[str, object]] = []
    ranked_rows: list[dict[str, object]] = []
    by_id = {item.prospect_id: item for item in scorecard.scores}
    for prospect_id in prospect_ids:
        geometry = prospects.loc[prospect_id].geometry
        score = by_id[prospect_id]
        row: dict[str, object] = {
            "prospect_id": prospect_id,
            "area_m2": float(geometry.area),
            "perimeter_m": float(geometry.length),
        }
        for role in MEASURED_ROLES:
            row.update(_measure_role(geometry, role_frames.get(role), role.value))
        measurements.append(row)
        ranked_rows.append(
            {
                "prospect_id": prospect_id,
                **{f"score_{item.criterion_id}": item.awarded_points for item in score.scores},
                "total_score": score.total_score,
                "prospect_class": _class_for_score(score.total_score),
                "dominant_deposit_model": score.dominant_deposit_model,
                "model_confidence": score.model_confidence,
                "missing_model_evidence": _json_list(score.missing_model_evidence),
                "validation_priority": score.validation_priority,
                "confidence": score.confidence,
                "limitations": _json_list(score.limitations),
                "data_gaps": _json_list(score.data_gaps),
                "next_action": score.next_action,
                "reviewer": scorecard.reviewer,
                "review_timestamp": scorecard.reviewed_at.isoformat(),
                "scorecard_id": scorecard.scorecard_id,
            }
        )
    ranked = cast(Any, gpd.GeoDataFrame)(
        ranked_rows,
        geometry=[prospects.loc[item["prospect_id"]].geometry for item in ranked_rows],
        crs=prospects.crs,
    ).sort_values(["total_score", "prospect_id"], ascending=[False, True], kind="stable")
    ranked.insert(1, "rank", range(1, len(ranked) + 1))
    return ProspectRanking(
        ranked, pd.DataFrame(measurements), scorecard, evidence_bindings(evidence)
    )


def _validate_prospects(frame, target_epsg: int) -> None:
    if "prospect_id" not in frame.columns or frame.empty:
        raise Phase04AuthoritativeError("prospect layer requires non-empty prospect_id geometry")
    ids = tuple(str(value).strip() for value in frame["prospect_id"])
    if any(not value for value in ids) or len(set(ids)) != len(ids):
        raise Phase04AuthoritativeError("prospect identities must be non-empty and unique")
    if frame.crs is None or frame.crs.to_epsg() != target_epsg:
        raise Phase04AuthoritativeError("prospect geometry must use the configured target CRS")
    if any(
        geometry is None
        or geometry.is_empty
        or not geometry.is_valid
        or geometry.geom_type not in {"Polygon", "MultiPolygon"}
        for geometry in frame.geometry
    ):
        raise Phase04AuthoritativeError("prospect geometry must be valid non-empty polygons")


def _evidence_frames(
    evidence: tuple[ResolvedEvidence, ...],
    target_epsg: int,
) -> dict[EvidenceRole, Any]:
    import geopandas as gpd
    import pandas as pd

    by_role: dict[EvidenceRole, list[Any]] = {}
    for item in evidence:
        frame = gpd.read_file(item.artifact, layer=item.record.layer_name)
        if frame.crs is None:
            raise Phase04AuthoritativeError(
                f"accepted evidence has no CRS: {item.record.evidence_id}"
            )
        if frame.crs.to_epsg() != target_epsg:
            frame = frame.to_crs(epsg=target_epsg)
        by_role.setdefault(item.record.evidence_role, []).append(frame[["geometry"]])
    geo_frame = cast(Any, gpd.GeoDataFrame)
    concat = cast(Any, pd.concat)
    return {
        role: geo_frame(
            concat(frames, ignore_index=True),
            geometry="geometry",
            crs=f"EPSG:{target_epsg}",
        )
        for role, frames in by_role.items()
    }


def _measure_role(prospect, frame, prefix: str) -> dict[str, object]:
    columns = {
        f"{prefix}_available": False,
        f"{prefix}_feature_count": 0,
        f"{prefix}_overlap_area_m2": 0.0,
        f"{prefix}_overlap_length_m": 0.0,
        f"{prefix}_point_count": 0,
        f"{prefix}_nearest_distance_m": "",
    }
    if frame is None or frame.empty:
        return columns
    geometries = [item for item in frame.geometry if item is not None and not item.is_empty]
    if not geometries:
        return columns
    intersections = [
        item.intersection(prospect) for item in geometries if item.intersects(prospect)
    ]
    columns[f"{prefix}_available"] = True
    columns[f"{prefix}_feature_count"] = len(intersections)
    columns[f"{prefix}_overlap_area_m2"] = float(sum(item.area for item in intersections))
    columns[f"{prefix}_overlap_length_m"] = float(
        sum(item.length for item in intersections if item.geom_type not in {"Point", "MultiPoint"})
    )
    columns[f"{prefix}_point_count"] = sum(
        1
        for geometry in geometries
        if geometry.geom_type in {"Point", "MultiPoint"} and geometry.intersects(prospect)
    )
    columns[f"{prefix}_nearest_distance_m"] = float(
        min(geometry.distance(prospect) for geometry in geometries)
    )
    return columns


def _class_for_score(score: int) -> Literal["A", "B", "C", "D"]:
    contract = load_phase04_migration_contract()
    for band in contract.class_bands:
        if band.minimum_score <= score <= band.maximum_score:
            return band.class_id
    raise Phase04AuthoritativeError(f"score does not fit the adopted class bands: {score}")


def _json_list(values: tuple[str, ...]) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def write_phase04_record(record: Phase04Scorecard, path: Path) -> Path:
    return write_record(
        record,
        path,
        immutable=Phase04AuthoritativeError("Phase 04 authority record already exists and differs"),
    )


def load_phase04_scorecard(path: Path) -> Phase04Scorecard:
    return load_record(
        path,
        Phase04Scorecard,
        error=Phase04AuthoritativeError,
        message="Phase 04 scorecard is invalid",
    )
