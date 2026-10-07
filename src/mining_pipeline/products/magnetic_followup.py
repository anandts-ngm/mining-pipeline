"""Trench and scout-hole proposals drawn from the magnetics alone.

Phase 11 follow-up (``phases/phase11_followup.py``) takes its geometry from Phase 10 decided
targets. A licence whose magnetics ran ahead of its geochemistry has none, so this module lets
the magnetic campaign say where it *would* trench and drill, on the methodology's own rules
(``core/followup_planning``: cross the interpreted trend at right angles, stand off the target,
stamp everything only the ground or a manager can answer UNVERIFIED / PENDING) while saying on
every row that the evidence is magnetics only. The output is a review proposal, not a plan.

Evidence used
- ``magnetic_anomaly_picks``: the ranked surface expressions of the residual field;
- ``inversion_body_parts`` per inversion scope: where the modelled magnetisation reaches the
  surface (the p90 halo) a trench can expose the rock that carries it; the tight cores (p97)
  sit tens of metres down and are drill questions, not trench questions.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.body_model_support import body_model_support
from mining_pipeline.core.drilling.followup_geometry import (
    MeshIntersection,
    mesh_intervals,
    solve_collar,
)
from mining_pipeline.core.interpretation import followup_planning
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.products import pdf_map

if TYPE_CHECKING:  # pragma: no cover - typing only
    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.drilling.historical_workings import ConfiguredHistoricalSources

PROPOSAL_SUFFIX = "_Phase11_Magnetic_Followup_Proposal_v01"
TRENCH_LAYER = "proposed_trench"
COLLAR_LAYER = "proposed_collar"
TRACE_LAYER = "proposed_trace"
PICKS_LAYER = "magnetic_anomaly_picks"
PARTS_LAYER = "inversion_body_parts"
BODIES_LAYER = "inversion_bodies"

BASIS_ANOMALY = "anomaly pick"
OWN_STRIKE = "inversion halo strike (principal axis of the part footprint)"
BASIS_HALO = "surface-reaching halo"
#: Stamped on every feature: the evidence behind it and what is still missing.
MAGNETICS_ONLY = (
    "MAGNETICS_ONLY_PROPOSAL - no Phase 10 decided target; geochemistry, mapping, access, HSE, "
    "permit and budget all open"
)
CAVEAT = (
    "Drawn from a provisional, non-unique inversion and the residual field alone: magnetisation "
    "contrast, not mineralisation. Every feature is a candidate for field review, not an "
    "approved site."
)
TRENCH_STROKE = (0.85, 0.45, 0.05)
DRILL_STROKE = (0.00, 0.45, 0.12)

Record = dict[Any, Any]


@dataclass(frozen=True)
class ProposalSettings:
    """The sizing rules, kept in one place so the sheet can print them."""

    #: A halo part whose modelled top lies within this of the ground reaches the surface at the
    #: model's own resolution; defaults to one base mesh cell when the inversion recorded it.
    surface_tolerance_m: float = 25.0
    #: An anomaly pick earns a trench only if surface-reaching halo lies within this distance.
    halo_search_m: float = 400.0
    #: Trenches closer than this to an earlier trench are dropped as duplicates.
    trench_spacing_m: float = 300.0
    trench_min_m: float = 60.0
    trench_max_m: float = 200.0
    #: Halo parts shorter than this along strike are too small to trench on their own.
    min_halo_strike_length_m: float = 100.0
    dip_deg: float = -60.0
    max_holes: int = 4
    #: Cores whose top is deeper than this are not scout-drill candidates.
    max_target_depth_m: float = 200.0
    #: Cores of the two model quantities whose tops lie within this are one body seen twice.
    merge_distance_m: float = 250.0
    #: The hole continues this far past its aim point to establish the body's width.
    hole_through_m: float = 100.0
    hole_min_m: float = 150.0
    hole_max_m: float = 350.0
    #: Cores with fewer triangles than this are mesh crumbs, not bodies.
    min_core_faces: int = 100

    def __post_init__(self):
        for name, value in asdict(self).items():
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
            if name == "dip_deg":
                if not -90 <= value < 0:
                    raise ValueError("dip_deg must be downward, from -90 up to but excluding 0")
            elif value < 0 or (
                name in {"trench_min_m", "trench_max_m", "hole_min_m", "hole_max_m"} and value == 0
            ):
                raise ValueError(f"{name} must be nonnegative, and length limits must be positive")
        if self.trench_min_m > self.trench_max_m or self.hole_min_m > self.hole_max_m:
            raise ValueError("minimum lengths must not exceed maximum lengths")
        if int(self.max_holes) != self.max_holes or int(self.min_core_faces) != self.min_core_faces:
            raise ValueError("hole and face counts must be integers")


@dataclass(frozen=True)
class FollowupProposal:
    """The three proposal layers plus the reasons some candidates were not drawn."""

    trenches: Any
    collars: Any
    traces: Any
    notes: tuple[str, ...] = ()
    settings: ProposalSettings | None = field(default_factory=ProposalSettings)

    @property
    def is_empty(self) -> bool:
        return not len(self.trenches) and not len(self.collars)

    def summary(self) -> dict[str, Any]:
        trench_m = float(self.trenches["length_m"].sum()) if len(self.trenches) else 0.0
        drill_m = float(self.collars["planned_depth_m"].sum()) if len(self.collars) else 0.0
        return {
            "trenches": int(len(self.trenches)),
            "trench_metres": round(trench_m, 0),
            "scout_holes": int(len(self.collars)),
            "drill_metres": round(drill_m, 0),
            "notes": list(self.notes),
            "settings": asdict(self.settings) if self.settings is not None else None,
            "decision": MAGNETICS_ONLY,
            "caveat": CAVEAT,
        }


# --------------------------------------------------------------------------- inputs


def proposal_path(directory: Path, prefix: str) -> Path:
    return Path(directory) / f"{prefix}{PROPOSAL_SUFFIX}.gpkg"


def load_parts(directory: Path) -> pd.DataFrame:
    """Every inversion body part under ``directory/inversion`` with its body's PLY path."""

    import fiona
    import geopandas as gpd
    import pandas as pd

    frames = []
    for package in sorted(Path(directory).glob("inversion/**/*_Inversion_Bodies_v01.gpkg")):
        layers = set(fiona.listlayers(package))
        if PARTS_LAYER not in layers or BODIES_LAYER not in layers:
            continue
        parts = pd.DataFrame(gpd.read_file(package, layer=PARTS_LAYER))
        bodies = pd.DataFrame(gpd.read_file(package, layer=BODIES_LAYER))
        if parts.empty:
            continue
        from mining_pipeline.core.magnetics.bodies import scope_metadata

        metadata = scope_metadata(package.parent)
        body_records = {str(record["body"]): record for record in _records(bodies)}
        states = [
            body_model_support(metadata, str(record.get("quantity", ""))).fields()
            if metadata
            else ModelSupport.from_fields(
                {**body_records.get(str(record["body"]), {}), **record}
            ).fields()
            for record in _records(parts)
        ]
        for key in ("fit_status", "doi_state", "decision_use", "decision_basis"):
            parts[key] = [state[key] for state in states]
        ply_by_body = {
            str(record["body"]): str(package.parent / str(record.get("ply", "")))
            for record in _records(bodies)
        }
        parts = parts.drop(columns=[c for c in ("geometry",) if c in parts.columns])
        if "level_kind" in parts.columns:
            # Absolute-susceptibility shells are display levels, not the percentile bodies
            # the proposal and the sections are defined on.
            parts = parts[parts["level_kind"].fillna("percentile") == "percentile"]
        if parts.empty:
            continue
        parts["ply_path"] = parts["body"].map(ply_by_body)
        if "doi_constrained_fraction" in bodies.columns:
            # A part inherits its body's constrained share so a hole proposed into it can say
            # how much of the target the data actually resolved.
            parts["doi_constrained_fraction"] = parts["body"].map(
                {
                    str(record["body"]): record.get("doi_constrained_fraction")
                    for record in _records(bodies)
                }
            )
        parts["part_id"] = [_part_id(record) for record in _records(parts)]
        frames.append(parts)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def base_cell_m(directory: Path) -> float | None:
    """The inversion's base mesh cell: the resolution at which "reaches the surface" means anything."""

    for metadata in sorted(Path(directory).glob("inversion/**/*_Inversion_Metadata_v01.json")):
        try:
            value = json.loads(metadata.read_text(encoding="utf-8")).get("base_cell_m")
        except (OSError, ValueError):
            continue
        if isinstance(value, int | float) and math.isfinite(value) and value > 0:
            return float(value)
    return None


def _records(frame) -> list[Record]:
    return list(frame.to_dict("records")) if len(frame) else []


def _decision_parts(parts):
    if parts.empty:
        return parts, []
    records = _records(parts)
    states = [ModelSupport.from_fields(record) for record in records]
    eligible = np.array([state.eligible for state in states], dtype=bool)
    notes = [
        f"{record.get('part_id', record.get('body', 'body'))}: diagnostic-only inversion; "
        f"{state.decision_basis}; not used for planning."
        for record, state in zip(records, states, strict=True)
        if not state.eligible
    ]
    return parts.loc[eligible].copy(), notes


def _part_id(record: Record) -> str:
    scope = str(record.get("scope", "")).removeprefix("block_").replace("_", "-")
    quantity = {"mvi_amplitude": "MVI", "susceptibility": "SUS"}.get(
        str(record.get("quantity")), str(record.get("quantity"))
    )
    percentile = record.get("percentile")
    if percentile is not None and math.isfinite(float(percentile)):
        level = f"p{int(float(percentile))}"
    else:
        # An absolute-susceptibility shell: its level is in the body stem (…_si0p020_…).
        match = re.search(r"_(si\d+p\d+)_", str(record.get("body", "")))
        level = match.group(1) if match else "abs"
    return f"{scope}-{quantity}-{level}-{int(record['part'])}"


def _num(record: Record, key: str) -> float | None:
    value = record.get(key)
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _size_proxy(record: Record) -> float:
    """Rank bodies the model truncated at its base (open, no volume) alongside closed ones."""

    box = 1.0
    for name in ("strike_length_m", "across_strike_width_m", "vertical_extent_m"):
        value = _num(record, name)
        box *= value if value is not None and value > 0 else 0.0
    volume = _num(record, "volume_m3")
    return max(box, volume or 0.0)


def _inside(line, boundary):
    """The longest piece of ``line`` inside ``boundary`` (None when nothing is)."""

    from shapely import get_parts
    from shapely.geometry import LineString

    if boundary is None:
        return line
    clipped = line.intersection(boundary)
    pieces = [
        piece for piece in get_parts(clipped) if isinstance(piece, LineString) and piece.length
    ]
    return max(pieces, key=lambda piece: piece.length) if pieces else None


def _direction(azimuth_deg: float) -> tuple[float, float]:
    theta = math.radians(azimuth_deg % 360.0)
    return math.sin(theta), math.cos(theta)


def _azimuth(dx: float, dy: float) -> float:
    return math.degrees(math.atan2(dx, dy)) % 360.0


def _xy(geometry) -> tuple[float, float]:
    return float(geometry.x), float(geometry.y)


# --------------------------------------------------------------------------- trenches


def propose_trenches(
    picks: gpd.GeoDataFrame,
    parts: pd.DataFrame,
    boundary,
    settings: ProposalSettings = ProposalSettings(),
) -> tuple[gpd.GeoDataFrame, tuple[str, ...]]:
    """Trenches across the strike of magnetisation that reaches the surface.

    First one per ranked anomaly pick that has surface-reaching halo within reach, centred on the
    pick and oriented across that halo's strike; then one over each remaining surface-reaching
    halo part long enough to matter, centred on its shallowest point. A pick whose source is
    modelled tens of metres down and whose halo stays buried gets no trench: a trench there would
    dig soil over a drill question, and the note says so.
    """

    import geopandas as gpd
    import pandas as pd

    crs = getattr(picks, "crs", None)
    parts, notes = _decision_parts(parts)
    halos = _surface_halos(parts, settings)
    rows: list[Record] = []
    centres: list[tuple[float, float]] = []

    def too_close(x: float, y: float) -> bool:
        return any(math.hypot(x - cx, y - cy) < settings.trench_spacing_m for cx, cy in centres)

    ordered = picks.sort_values("rank") if "rank" in picks.columns else picks
    for pick in _records(ordered):
        x, y = _xy(pick["geometry"])
        anomaly_id = str(pick.get("anomaly_id", ""))
        residual = _num(pick, "residual_tmi_nt")
        if str(pick.get("polarity", "positive")).casefold().startswith("neg"):
            # A low says magnetite is missing or reversed there; the magnetics alone give no
            # rock to expose, so the pick is recorded, not trenched.
            notes.append(
                f"{anomaly_id}: magnetic low"
                + (f" ({residual:+.0f} nT)" if residual is not None else "")
                + "; a low marks missing or reversed magnetisation, not a body to trench on "
                "the magnetics alone; no trench."
            )
            continue
        halo = _nearest_halo(halos, x, y, settings.halo_search_m)
        if halo is None:
            depth = _nearest_core_depth(parts, x, y)
            notes.append(
                f"{anomaly_id}: no surface-reaching magnetisation within "
                f"{settings.halo_search_m:.0f} m"
                + (f" (nearest core top {depth:.0f} m down)" if depth is not None else "")
                + "; no trench - a drill question, not a trench question."
            )
            continue
        if too_close(x, y):
            continue
        footprint = _num(pick, "footprint_m") or settings.trench_min_m
        length = min(max(footprint * 0.3, settings.trench_min_m), settings.trench_max_m)
        strike = float(halo["strike_azimuth_deg"])
        geometry = _inside(
            followup_planning.line_at(x, y, followup_planning.crossing_azimuth(strike), length),
            boundary,
        )
        if geometry is None or geometry.length < settings.trench_min_m:
            notes.append(f"{anomaly_id}: trench would fall outside the licence; not drawn.")
            continue
        reason = f"expose the ground over anomaly {anomaly_id}"
        if residual is not None:
            reason += f" ({pick.get('strength', '')}, residual {residual:+.0f} nT)"
        reason += (
            f" across the strike of the {halo['quantity']} halo, whose modelled top is "
            f"{float(halo['depth_to_top_m']):.0f} m down"
        )
        rows.append(
            _trench_row(
                geometry,
                strike,
                number=len(rows) + 1,
                target_id=anomaly_id,
                basis=BASIS_ANOMALY,
                anomaly_id=anomaly_id,
                halo=halo,
                reason=reason,
            )
        )
        centres.append((x, y))

    for halo in _records(halos):
        if (_num(halo, "strike_length_m") or 0.0) < settings.min_halo_strike_length_m:
            continue
        x, y = float(halo["top_easting_m"]), float(halo["top_northing_m"])
        if too_close(x, y):
            continue
        width = _num(halo, "across_strike_width_m") or settings.trench_min_m
        length = min(max(width * 0.5, settings.trench_min_m), settings.trench_max_m)
        strike = float(halo["strike_azimuth_deg"])
        geometry = _inside(
            followup_planning.line_at(x, y, followup_planning.crossing_azimuth(strike), length),
            boundary,
        )
        if geometry is None or geometry.length < settings.trench_min_m:
            continue
        rows.append(
            _trench_row(
                geometry,
                strike,
                number=len(rows) + 1,
                target_id=str(halo["part_id"]),
                basis=BASIS_HALO,
                anomaly_id="",
                halo=halo,
                reason=(
                    f"expose the surface-reaching {halo['quantity']} halo {halo['part_id']} "
                    f"(top {float(halo['depth_to_top_m']):.0f} m down, "
                    f"{float(halo['strike_length_m']):.0f} m along strike) at its shallowest "
                    "point"
                ),
            )
        )
        centres.append((x, y))

    if not rows:
        return _empty_frame(_trench_columns(), crs), tuple(notes)
    frame = gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
    return frame, tuple(notes)


def _surface_halos(parts: pd.DataFrame, settings: ProposalSettings) -> pd.DataFrame:
    import pandas as pd

    if parts.empty:
        return pd.DataFrame()
    halos = parts[
        (parts["percentile"] < 97.0) & (parts["depth_to_top_m"] <= settings.surface_tolerance_m)
    ].copy()
    if halos.empty:
        return halos
    halos["size_proxy"] = [_size_proxy(record) for record in _records(halos)]
    halos = halos.sort_values("size_proxy", ascending=False)
    halos["trend_source"] = OWN_STRIKE
    striking = halos[halos["strike_azimuth_deg"].notna()]
    if striking.empty:
        # Every surface-reaching part is round: nothing says which way to cross, so no halo
        # trench is defensible from the magnetics alone.
        return halos.iloc[:0]
    dominant = float(striking.iloc[0]["strike_azimuth_deg"])
    rounds = halos["strike_azimuth_deg"].isna()
    halos.loc[rounds, "strike_azimuth_deg"] = dominant
    halos.loc[rounds, "trend_source"] = (
        f"dominant surface halo strike ({dominant:.0f} deg); the part itself is too round for one"
    )
    return halos


def _nearest_halo(halos: pd.DataFrame, x: float, y: float, within_m: float) -> Record | None:
    """The surface-reaching halo part the point sits over, or the nearest one within reach.

    A part is described in plan by its centroid, strike and principal-axis extents, so the test
    is against that oriented rectangle grown by ``within_m``, not against the centroid alone: a
    three-kilometre halo has one centroid, and a pick a kilometre along it still sits on it.
    Ties go to the part the point is deepest inside (smallest excess over its own extent).
    """

    best: tuple[float, Record] | None = None
    for halo in _records(halos):
        excess = _plan_excess(halo, x, y)
        if excess <= within_m and (best is None or excess < best[0]):
            best = (excess, halo)
    return best[1] if best else None


def _plan_excess(halo: Record, x: float, y: float) -> float:
    """How far the point lies outside the part's oriented plan rectangle; 0 when inside."""

    along_unit = _direction(float(halo["strike_azimuth_deg"]))
    across_unit = _direction(float(halo["strike_azimuth_deg"]) + 90.0)
    dx = x - float(halo["centroid_easting_m"])
    dy = y - float(halo["centroid_northing_m"])
    along = abs(dx * along_unit[0] + dy * along_unit[1])
    across = abs(dx * across_unit[0] + dy * across_unit[1])
    half_length = (_num(halo, "strike_length_m") or 0.0) / 2.0
    half_width = (_num(halo, "across_strike_width_m") or 0.0) / 2.0
    return math.hypot(max(along - half_length, 0.0), max(across - half_width, 0.0))


def _nearest_core_depth(parts: pd.DataFrame, x: float, y: float) -> float | None:
    if parts.empty:
        return None
    cores = parts[parts["percentile"] >= 97.0]
    if cores.empty:
        return None
    distances = np.hypot(cores["top_easting_m"] - x, cores["top_northing_m"] - y)
    return _num(cores.loc[distances.idxmin()].to_dict(), "depth_to_top_m")


def _trench_row(
    geometry,
    strike: float,
    *,
    number: int,
    target_id: str,
    basis: str,
    anomaly_id: str,
    halo: Record,
    reason: str,
) -> Record:
    start, end = geometry.coords[0], geometry.coords[-1]
    return {
        "trench_id": f"MT-{number:02d}",
        "target_id": target_id,
        "target_basis": basis,
        "anomaly_id": anomaly_id,
        "source_body": str(halo.get("body", "")),
        "source_part": str(halo.get("part_id", "")),
        "halo_depth_to_top_m": round(float(halo["depth_to_top_m"]), 1),
        "start_easting": round(start[0], 1),
        "start_northing": round(start[1], 1),
        "end_easting": round(end[0], 1),
        "end_northing": round(end[1], 1),
        "length_m": round(float(geometry.length), 0),
        "azimuth_deg": round(followup_planning.crossing_azimuth(strike), 1),
        "trend_azimuth_deg": round(strike % 180.0, 1),
        "trend_source": str(halo.get("trend_source", OWN_STRIKE)),
        "crossing_angle_deg": 90.0,
        "reason_for_trench": reason,
        "expected_mineralization": "magnetite-bearing lithology or alteration; UNKNOWN until dug",
        "access_condition": followup_planning.UNVERIFIED,
        "slope_class": followup_planning.UNVERIFIED,
        "hse_risk": followup_planning.UNVERIFIED,
        "environment_risk": followup_planning.UNVERIFIED,
        "rehabilitation_method": followup_planning.REHABILITATION,
        "priority": number,
        "approval_status": followup_planning.PENDING_APPROVAL,
        "decision": MAGNETICS_ONLY,
        "geometry": geometry,
    }


def _trench_columns() -> tuple[str, ...]:
    from shapely.geometry import LineString

    sample = _trench_row(
        LineString([(0.0, 0.0), (1.0, 0.0)]),
        0.0,
        number=1,
        target_id="",
        basis="",
        anomaly_id="",
        halo={"depth_to_top_m": 0.0},
        reason="",
    )
    return tuple(sample)


def _empty_frame(columns: tuple[str, ...], crs):
    import geopandas as gpd

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {column: [] for column in columns}, geometry="geometry", crs=crs
    )


# --------------------------------------------------------------------------- scout holes

_COLLAR_COLUMNS = (
    "drill_hole_id",
    "target_id",
    "source_body",
    "source_part",
    "companion_parts",
    "easting",
    "northing",
    "rl_m",
    "rl_basis",
    "azimuth_deg",
    "dip_deg",
    "planned_depth_m",
    "end_easting",
    "end_northing",
    "end_elevation_m",
    "aim_easting",
    "aim_northing",
    "aim_depth_m",
    "aim_elevation_m",
    "aim_elevation_basis",
    "aim_depth_reference",
    "aim_downhole_m",
    "aim_residual_m",
    "core_depth_to_top_m",
    "core_strike_azimuth_deg",
    "target_doi_constrained_fraction",
    "target_intercept_from_m",
    "target_intercept_to_m",
    "target_intervals_m",
    "intercept_status",
    "intercept_basis",
    "nearest_anomaly",
    "nearest_anomaly_distance_m",
    "nearest_historical_hole",
    "nearest_historical_distance_m",
    "nearest_historical_depth_m",
    "nearest_ip_zone",
    "nearest_ip_zone_distance_m",
    "nearest_ip_zone_depth_m",
    "nearest_ip_zone_mv_v",
    "modelled_unit_collar",
    "modelled_unit_target",
    "target_rationale",
    "expected_mineralization",
    "section_line",
    "access_condition",
    "drill_pad_condition",
    "water_source",
    "hse_risk",
    "permit_status",
    "rehabilitation_plan",
    "estimated_cost",
    "priority",
    "drill_readiness",
    "decision",
    "geometry",
)
_TRACE_COLUMNS = (
    "drill_hole_id",
    "target_id",
    "planned_depth_m",
    "dip_deg",
    "azimuth_deg",
    "geometry",
)


def _doi_of(core) -> float | None:
    """The constrained share of the body a hole targets, where the inversion measured one."""

    import math

    value = core.get("doi_constrained_fraction") if hasattr(core, "get") else None
    if not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 3) if math.isfinite(number) else None


def propose_collars(
    parts: pd.DataFrame,
    boundary,
    settings: ProposalSettings = ProposalSettings(),
    *,
    crs=None,
    terrain_of=None,
    picks=None,
) -> tuple[gpd.GeoDataFrame, tuple[str, ...]]:
    """One scout hole per inversion core, largest first.

    A core of the vector model and a core of the scalar model whose tops lie together are one
    body seen twice and get one hole. The hole aims between the core's modelled top and its
    centroid, drills across strike at the conventional scout dip from the shallow side toward
    the body's mass, and runs on past the aim point to establish the width. Where the body's
    own isosurface is on disk the planned trace is ray-traced through it, so the intercept
    depths are read off the model rather than assumed.
    """

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString, Point

    rows: list[Record] = []
    notes: list[str] = []
    if parts.empty:
        return _empty_frame(_COLLAR_COLUMNS, crs), (
            "No inversion bodies on disk; no hole proposed.",
        )
    parts, notes = _decision_parts(parts)
    if parts.empty:
        return _empty_frame(_COLLAR_COLUMNS, crs), tuple(notes)
    cores = parts[
        (parts["percentile"] >= 97.0)
        & (parts["face_count"] >= settings.min_core_faces)
        & parts["depth_to_top_m"].notna()
    ].copy()
    cores["size_proxy"] = [_size_proxy(record) for record in _records(cores)]
    core_records = sorted(_records(cores), key=lambda r: -float(r["size_proxy"]))
    taken: list[tuple[float, float]] = []
    dip = abs(float(settings.dip_deg))
    for core in core_records:
        part_id = str(core["part_id"])
        top = (float(core["top_easting_m"]), float(core["top_northing_m"]))
        depth_top = float(core["depth_to_top_m"])
        if any(
            math.hypot(top[0] - tx, top[1] - ty) < settings.merge_distance_m for tx, ty in taken
        ):
            continue
        if depth_top > settings.max_target_depth_m:
            notes.append(
                f"{part_id}: core top {depth_top:.0f} m down exceeds the "
                f"{settings.max_target_depth_m:.0f} m scout limit; not proposed."
            )
            continue
        if len(rows) >= settings.max_holes:
            notes.append(f"{part_id}: beyond the {settings.max_holes}-hole cap; not drawn.")
            taken.append(top)
            continue
        ground_top = _num(core, "ground_elevation_m")
        centroid_z = _num(core, "centroid_elevation_m")
        centroid = (float(core["centroid_easting_m"]), float(core["centroid_northing_m"]))
        if ground_top is None or centroid_z is None:
            continue
        depth_centroid = ground_top - centroid_z
        aim = ((top[0] + centroid[0]) / 2.0, (top[1] + centroid[1]) / 2.0)
        aim_depth = (depth_top + max(depth_centroid, depth_top)) / 2.0
        aim_z = ground_top - aim_depth
        strike = _num(core, "strike_azimuth_deg")
        crossing = (
            followup_planning.crossing_azimuth(strike)
            if strike is not None
            else _azimuth(centroid[0] - top[0], centroid[1] - top[1])
        )
        dx, dy = _direction(crossing)
        # Drill from the shallow side toward the body's mass: the sense along the crossing line
        # that points from the modelled top toward the centroid.
        if dx * (centroid[0] - top[0]) + dy * (centroid[1] - top[1]) < 0.0:
            dx, dy = -dx, -dy
        azimuth = _azimuth(dx, dy)
        try:
            design = solve_collar((*aim, aim_z), azimuth, settings, terrain_of, ground_top)
        except (ValueError, TypeError, IndexError) as exc:
            notes.append(f"{part_id}: collar not proposed: {exc}.")
            continue
        collar = design.collar[:2]
        rl = design.collar[2]
        planned = design.planned_depth_m
        end, end_z = design.end[:2], design.end[2]
        collar_point = Point(collar)
        if boundary is not None and not boundary.covers(LineString([collar, end])):
            notes.append(
                f"{part_id}: collar or planned drill trace extends outside the planning "
                "boundary; not proposed."
            )
            taken.append(top)
            continue
        intercepts = hole_intercepts(
            core.get("ply_path"), (collar[0], collar[1], rl), (end[0], end[1], end_z)
        )
        # Scalar fields represent one continuous interval only. The JSON field preserves
        # every interval, so disconnected bodies never become one apparently solid span.
        intercept_from, intercept_to = (
            intercepts.intervals[0] if len(intercepts.intervals) == 1 else (None, None)
        )
        intercept_basis = f"{intercepts.status}: {intercepts.detail}; {core['body']}"
        nearest_id, nearest_distance = _nearest_pick(picks, aim)
        strike_text = f" at {strike:.0f} deg" if strike is not None else ""
        rows.append(
            {
                "drill_hole_id": f"MSC-{len(rows) + 1:02d}",
                "target_id": part_id,
                "source_body": str(core["body"]),
                "source_part": part_id,
                "companion_parts": _companions(core_records, core, settings),
                "easting": collar[0],
                "northing": collar[1],
                "rl_m": rl,
                "rl_basis": design.terrain_basis,
                "azimuth_deg": azimuth,
                "dip_deg": -dip,
                "planned_depth_m": planned,
                "end_easting": end[0],
                "end_northing": end[1],
                "end_elevation_m": end_z,
                "aim_easting": aim[0],
                "aim_northing": aim[1],
                "aim_depth_m": aim_depth,
                "aim_elevation_m": aim_z,
                "aim_elevation_basis": "inversion model elevation; vertical datum inherited, not independently verified",
                "aim_depth_reference": "ground elevation above the modelled top",
                "aim_downhole_m": design.aim_downhole_m,
                "aim_residual_m": design.aim_residual_m,
                "core_depth_to_top_m": round(depth_top, 1),
                # How much of the body this hole is aimed at the survey actually resolved.
                # A collar listed without it invites the reader to assume all of it.
                "target_doi_constrained_fraction": _doi_of(core),
                "core_strike_azimuth_deg": round(strike, 1) if strike is not None else None,
                "target_intercept_from_m": intercept_from,
                "target_intercept_to_m": intercept_to,
                "target_intervals_m": json.dumps(intercepts.intervals),
                "intercept_status": intercepts.status,
                "intercept_basis": intercept_basis,
                "nearest_anomaly": nearest_id,
                "nearest_anomaly_distance_m": (
                    round(nearest_distance, 0) if nearest_distance is not None else None
                ),
                "target_rationale": (
                    f"test the {core['quantity']} core {part_id}: modelled top "
                    f"{depth_top:.0f} m down, {float(core['strike_length_m']):.0f} m along "
                    f"strike{strike_text}; the hole aims at model elevation {aim_z:.0f} m between "
                    "the top and the centroid and drills across strike from the shallow side"
                ),
                "expected_mineralization": (
                    "magnetite-bearing source of the anomaly; UNKNOWN until intersected"
                ),
                "section_line": "",
                "access_condition": followup_planning.UNVERIFIED,
                "drill_pad_condition": followup_planning.UNVERIFIED,
                "water_source": followup_planning.UNVERIFIED,
                "hse_risk": followup_planning.UNVERIFIED,
                "permit_status": followup_planning.PENDING_APPROVAL,
                "rehabilitation_plan": followup_planning.REHABILITATION,
                "estimated_cost": None,
                "priority": len(rows) + 1,
                "drill_readiness": "HOLD",
                "decision": MAGNETICS_ONLY,
                "geometry": collar_point,
            }
        )
        taken.append(top)
    if not rows:
        return _empty_frame(_COLLAR_COLUMNS, crs), tuple(notes)
    frame = gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
    return frame, tuple(notes)


def _companions(core_records: list[Record], core: Record, settings: ProposalSettings) -> str:
    """The other quantity's core(s) at the same place, named on the hole that tests them."""

    names = []
    for other in core_records:
        if other is core:
            continue
        distance = math.hypot(
            float(other["top_easting_m"]) - float(core["top_easting_m"]),
            float(other["top_northing_m"]) - float(core["top_northing_m"]),
        )
        if distance < settings.merge_distance_m:
            names.append(f"{other['part_id']} (top {float(other['depth_to_top_m']):.0f} m)")
    return "; ".join(names)


def _nearest_pick(picks, point: tuple[float, float]) -> tuple[str, float | None]:
    if picks is None or not len(picks):
        return "", None
    distances = [
        (math.hypot(*(np.subtract(_xy(record["geometry"]), point))), str(record["anomaly_id"]))
        for record in _records(picks)
    ]
    distance, anomaly = min(distances)
    return anomaly, float(distance)


def hole_intercepts(
    ply_path, collar: tuple[float, float, float], end: tuple[float, float, float]
) -> MeshIntersection:
    """Explicit mesh hit/miss/unavailable/error, with all continuous downhole intervals."""
    return mesh_intervals(ply_path, collar, end)


def drill_traces(collars) -> gpd.GeoDataFrame:
    """Plan-view trace of each hole, collar to planned end."""

    import geopandas as gpd
    from shapely.geometry import LineString

    rows = [
        {
            "drill_hole_id": record["drill_hole_id"],
            "target_id": record["target_id"],
            "planned_depth_m": record["planned_depth_m"],
            "dip_deg": record["dip_deg"],
            "azimuth_deg": record["azimuth_deg"],
            "geometry": LineString(
                [_xy(record["geometry"]), (record["end_easting"], record["end_northing"])]
            ),
        }
        for record in _records(collars)
    ]
    if not rows:
        return _empty_frame(_TRACE_COLUMNS, collars.crs)
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=collars.crs)  # ty: ignore[no-matching-overload]


# --------------------------------------------------------------------------- folder in, folder out


def _with_nearest_historical(frame, historical):
    """Name the nearest historical hole within 300 m of each proposed trench or collar."""

    from mining_pipeline.core.drilling import historical_workings

    if frame is None:
        return frame
    frame = frame.copy()
    # The three columns sit with the other "nearest" facts, ahead of the decision columns
    # that close every schedule.
    columns = list(frame.columns)
    if "nearest_anomaly_distance_m" in columns:
        at = columns.index("nearest_anomaly_distance_m") + 1
    elif "priority" in columns:
        at = columns.index("priority")
    else:
        at = len(columns)
    for offset, (name, value) in enumerate(
        (
            ("nearest_historical_hole", ""),
            ("nearest_historical_distance_m", float("nan")),
            ("nearest_historical_depth_m", float("nan")),
        )
    ):
        if name in frame.columns:
            frame = frame.drop(columns=[name])
        frame.insert(min(at + offset, len(frame.columns)), name, value)
    if historical is None or not len(frame) or not len(historical.collars):
        return frame
    centres = frame.geometry.centroid
    matches = historical_workings.nearest_holes(
        historical, centres.x.to_numpy(float), centres.y.to_numpy(float), radius_m=300.0
    )
    for position, match in enumerate(matches):
        if match is None:
            continue
        label, distance, depth = match
        frame.iloc[position, frame.columns.get_loc("nearest_historical_hole")] = label
        frame.iloc[position, frame.columns.get_loc("nearest_historical_distance_m")] = round(
            distance, 1
        )
        if depth is not None:
            frame.iloc[position, frame.columns.get_loc("nearest_historical_depth_m")] = depth
    return frame


def _decision_lines(ip_model) -> list:
    from mining_pipeline.core.ip.model_support import electrical_model_support

    if ip_model is None or ip_model.is_empty:
        return []
    return [line for line in ip_model.lines if electrical_model_support(line.metadata).eligible]


def _ip_support_notes(ip_model) -> list[str]:
    """Say which inverted lines the proposal set aside, and the line's own reason."""

    from mining_pipeline.core.ip.model_support import electrical_model_support

    if ip_model is None or ip_model.is_empty:
        return []
    notes = []
    for line in ip_model.lines:
        state = electrical_model_support(line.metadata)
        if not state.eligible:
            notes.append(f"IP line {line.line_id} not used for proposals: {state.decision_basis}")
    return notes


def _with_nearest_ip_zone(frame, ip_model, radius_m: float = 300.0):
    """Name the nearest decision-eligible chargeable zone within reach of each work item.

    A zone from a line whose inversion missed its fit or lost its requested DOI is not cited:
    naming it beside a collar would read as support the model cannot give.
    """

    if frame is None:
        return frame
    frame = frame.copy()
    columns = list(frame.columns)
    at = columns.index("priority") if "priority" in columns else len(columns)
    if "nearest_historical_depth_m" in columns:
        at = columns.index("nearest_historical_depth_m") + 1
    for offset, (name, value) in enumerate(
        (
            ("nearest_ip_zone", ""),
            ("nearest_ip_zone_distance_m", float("nan")),
            ("nearest_ip_zone_depth_m", float("nan")),
            ("nearest_ip_zone_mv_v", float("nan")),
        )
    ):
        if name in frame.columns:
            frame = frame.drop(columns=[name])
        frame.insert(min(at + offset, len(frame.columns)), name, value)
    if ip_model is None or ip_model.is_empty or not len(frame):
        return frame
    zones = [
        zone
        for line in _decision_lines(ip_model)
        if line.zones is not None and len(line.zones)
        for zone in line.zones.to_dict("records")
        if "easting" in zone and math.isfinite(float(zone.get("easting", float("nan"))))
    ]
    if not zones:
        return frame
    zx = np.array([float(z["easting"]) for z in zones])
    zy = np.array([float(z["northing"]) for z in zones])
    centres = frame.geometry.centroid
    for position, (x, y) in enumerate(zip(centres.x, centres.y, strict=True)):
        distance = np.hypot(zx - float(x), zy - float(y))
        index = int(distance.argmin())
        if distance[index] > radius_m:
            continue
        zone = zones[index]
        frame.iloc[position, frame.columns.get_loc("nearest_ip_zone")] = str(zone["zone_id"])
        frame.iloc[position, frame.columns.get_loc("nearest_ip_zone_distance_m")] = round(
            float(distance[index]), 1
        )
        frame.iloc[position, frame.columns.get_loc("nearest_ip_zone_depth_m")] = float(
            zone["depth_from_m"]
        )
        frame.iloc[position, frame.columns.get_loc("nearest_ip_zone_mv_v")] = float(
            zone["chargeability_max_mv_v"]
        )
    return frame


def _with_modelled_units(collars, geomodel):
    """The modelled unit at each proposed collar and at its aim depth (GemPy model)."""

    from mining_pipeline.core.geology import geological_model

    if collars is None:
        return collars
    collars = collars.copy()
    columns = list(collars.columns)
    at = columns.index("priority") if "priority" in columns else len(columns)
    if "nearest_ip_zone_mv_v" in columns:
        at = columns.index("nearest_ip_zone_mv_v") + 1
    names = ("modelled_unit_collar", "modelled_unit_target", "modelled_unit_target_scenarios")
    for offset, name in enumerate(names):
        if name in collars.columns:
            collars = collars.drop(columns=[name])
        collars.insert(min(at + offset, len(collars.columns)), name, "")
    if geomodel is None or not len(collars):
        return collars
    lookup = geological_model.unit_lookup(geomodel)
    alternatives = geological_model.scenario_lookup(geomodel)
    for position, record in enumerate(_records(collars)):
        geometry = record.get("geometry")
        rl = _num(record, "rl_m")
        if geometry is None or rl is None:
            continue
        at_collar = lookup([geometry.x], [geometry.y], [rl - 5.0])[0]
        aim = [_num(record, name) for name in ("aim_easting", "aim_northing", "aim_elevation_m")]
        known = all(v is not None for v in aim)
        at_target = lookup([aim[0]], [aim[1]], [aim[2]])[0] if known else None
        collars.iloc[position, collars.columns.get_loc("modelled_unit_collar")] = (
            at_collar.code if at_collar else ""
        )
        collars.iloc[position, collars.columns.get_loc("modelled_unit_target")] = (
            at_target.code if at_target else ""
        )
        if known and at_target is not None:
            target_code = at_target.code
            scenarios = alternatives([aim[0]], [aim[1]], [aim[2]])[0]
            if scenarios:
                same = sum(1 for unit in scenarios if unit is not None and unit.code == target_code)
                collars.iloc[
                    position, collars.columns.get_loc("modelled_unit_target_scenarios")
                ] = f"{same} of {len(scenarios)}"
    return collars


def _geomodel_notes(collars) -> list[str]:
    notes = []
    if collars is None or "modelled_unit_target" not in collars.columns:
        return notes
    for record in _records(collars):
        target = record.get("modelled_unit_target")
        if not target:
            continue
        agreement = record.get("modelled_unit_target_scenarios")
        notes.append(
            f"scout hole {record.get('drill_hole_id', '')}: the geological model puts the collar in "
            f"{record.get('modelled_unit_collar') or 'no unit'} and the aim in {target}"
            + (
                f" (the same unit in {agreement} alternative-assumption models)."
                if agreement
                else " (not tested against alternative assumptions)."
            )
        )
    return notes


def _ip_zone_notes(collars, trenches) -> list[str]:
    notes = []
    for kind, frame, id_column in (
        ("scout hole", collars, "drill_hole_id"),
        ("trench", trenches, "trench_id"),
    ):
        if frame is None or "nearest_ip_zone" not in frame.columns:
            continue
        for record in _records(frame):
            zone = record.get("nearest_ip_zone")
            if not zone:
                continue
            notes.append(
                f"{kind} {record.get(id_column, '')}: inverted chargeable zone {zone} "
                f"(from {float(record['nearest_ip_zone_depth_m']):.0f} m, up to "
                f"{float(record['nearest_ip_zone_mv_v']):.0f} mV/V) lies "
                f"{float(record['nearest_ip_zone_distance_m']):.0f} m away."
            )
    return notes


def _historical_notes(collars, trenches) -> list[str]:
    notes = []
    for kind, frame, id_column in (
        ("scout hole", collars, "drill_hole_id"),
        ("trench", trenches, "trench_id"),
    ):
        if frame is None or "nearest_historical_hole" not in frame.columns:
            continue
        for record in _records(frame):
            hole = record.get("nearest_historical_hole")
            if not hole:
                continue
            depth = record.get("nearest_historical_depth_m")
            notes.append(
                f"{kind} {record.get(id_column, '')}: historical hole {hole} "
                f"({f'{float(depth):.0f} m deep' if depth is not None and math.isfinite(float(depth)) else 'depth unrecorded'}) "
                f"lies {float(record['nearest_historical_distance_m']):.0f} m away; read its log before "
                "committing the metres."
            )
    return notes


def build_proposal(
    directory: Path,
    *,
    boundary,
    epsg: int,
    terrain_of=None,
    settings: ProposalSettings | None = None,
) -> tuple[str, FollowupProposal]:
    """Read a campaign folder and propose; returns the deliverable prefix and the proposal."""

    import fiona
    import geopandas as gpd

    directory = Path(directory)
    manifests = sorted(directory.glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json"))
    if not manifests:
        raise MagneticCampaignError(f"no Phase 11 campaign manifest under {directory}")
    prefix = manifests[0].name.removesuffix("_Phase11_Magnetic_Campaign_Manifest_v01.json")
    gpkg = directory / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    if not gpkg.is_file():
        raise MagneticCampaignError(f"campaign GeoPackage is missing: {gpkg}")
    if PICKS_LAYER in fiona.listlayers(gpkg):
        picks = gpd.read_file(gpkg, layer=PICKS_LAYER)
    else:
        # The atlas writes the layer only when a pick exists; no pick means no anomaly trench.
        picks = _empty_frame(
            ("anomaly_id", "rank", "footprint_m", "residual_tmi_nt", "strength", "geometry"),
            f"EPSG:{epsg}",
        )
    if picks.crs is not None and picks.crs.to_epsg() != epsg:
        picks = picks.to_crs(epsg=epsg)
    boundary_geom = boundary.to_crs(epsg=epsg).union_all() if boundary is not None else None
    parts = load_parts(directory)
    if settings is None:
        cell = base_cell_m(directory)
        settings = ProposalSettings(surface_tolerance_m=cell) if cell else ProposalSettings()
    trenches, trench_notes = propose_trenches(picks, parts, boundary_geom, settings)
    collars, collar_notes = propose_collars(
        parts,
        boundary_geom,
        settings,
        crs=picks.crs or f"EPSG:{epsg}",
        terrain_of=terrain_of,
        picks=picks,
    )
    notes = [*trench_notes, *collar_notes]
    from mining_pipeline.core.drilling import historical_workings

    historical = historical_workings.load_historical_workings(directory, prefix)
    collars = _with_nearest_historical(collars, historical)
    trenches = _with_nearest_historical(trenches, historical)
    notes.extend(_historical_notes(collars, trenches))
    from mining_pipeline.core import ip_inversion

    ip_model = ip_inversion.load_ip_inversion(directory, prefix)
    collars = _with_nearest_ip_zone(collars, ip_model)
    trenches = _with_nearest_ip_zone(trenches, ip_model)
    notes.extend(_ip_zone_notes(collars, trenches))
    notes.extend(_ip_support_notes(ip_model))
    from mining_pipeline.core.geology import geological_model

    geomodel = geological_model.load_geological_model(directory, prefix)
    collars = _with_modelled_units(collars, geomodel)
    notes.extend(_geomodel_notes(collars))
    if not len(picks):
        notes.append("No anomaly pick in the campaign package: no anomaly-based trench.")
    if parts.empty:
        notes.append("No inversion bodies under inversion/: trenches rest on the picks alone.")
    proposal = FollowupProposal(
        trenches=trenches,
        collars=collars,
        traces=drill_traces(collars),
        notes=tuple(notes),
        settings=settings,
    )
    return prefix, proposal


def write_followup_proposal(
    directory: Path,
    *,
    boundary,
    epsg: int,
    terrain_of=None,
    settings: ProposalSettings | None = None,
) -> tuple[Path, ...]:
    """Write ``<prefix>_Phase11_Magnetic_Followup_Proposal_v01.{gpkg,json}`` and two CSVs."""

    directory = Path(directory)
    prefix, proposal = build_proposal(
        directory, boundary=boundary, epsg=epsg, terrain_of=terrain_of, settings=settings
    )
    return _write_proposal_files(directory, prefix, proposal)


def _write_proposal_files(
    directory: Path, prefix: str, proposal: FollowupProposal
) -> tuple[Path, ...]:
    import pandas as pd

    package = proposal_path(directory, prefix)
    package.unlink(missing_ok=True)
    outputs: list[Path] = []
    wrote = False
    for frame, layer in (
        (proposal.trenches, TRENCH_LAYER),
        (proposal.collars, COLLAR_LAYER),
        (proposal.traces, TRACE_LAYER),
    ):
        if len(frame):
            vector_io.write_layer(frame, package, layer=layer, mode="a" if wrote else "w")
            wrote = True
    if wrote:
        outputs.append(package)
    for frame, name in (
        (proposal.trenches, "Proposed_Trenches"),
        (proposal.collars, "Proposed_Collars"),
    ):
        csv_path = directory / f"{prefix}_Phase11_Magnetic_{name}_v01.csv"
        table = pd.DataFrame(frame.drop(columns="geometry", errors="ignore"))
        table.to_csv(csv_path, index=False, lineterminator="\n", float_format="%.1f")
        outputs.append(csv_path)
    summary_path = directory / f"{prefix}{PROPOSAL_SUFFIX}.json"
    summary_path.write_text(
        json.dumps(
            {"format_version": "2.0.0", "geopackage": package.name if wrote else None}
            | proposal.summary(),
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    outputs.append(summary_path)
    return tuple(outputs)


def run_followup(
    campaign_dir: Path,
    *,
    boundary,
    decision_boundary=None,
    epsg: int,
    project_name: str,
    dem_path=None,
    context=None,
    settings: ProposalSettings | None = None,
    link_external_context: bool = True,
    source_root=None,
    previous_exploration_root: Path | None = None,
    historical_source_selection: ConfiguredHistoricalSources | None = None,
    ip_station_options: dict | None = None,
) -> tuple[FollowupProposal, tuple[Path, ...]]:
    """Propose, then refresh the campaign's atlas and QGIS project so both carry the proposal.

    This is the one sequence the CLI and Phase 11 both run: the proposal is the last product of
    the magnetics chain, so the sheets and the project that ship with the campaign must show it.
    A campaign whose atlas never wrote a picks layer gets the atlas first, so the picks exist.
    ``link_external_context`` is False for a published deliverable, whose project may reference
    only files that travel with it. ``source_root`` is the campaign's geophysics source; when
    given, delivered IP lines found there are (re)built into the campaign folder first, so the
    atlas and project carry them too.
    """

    import fiona

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.core.magnetics.acquisition import as_roots
    from mining_pipeline.products import magnetic_atlas
    from mining_pipeline.products import magnetics as magnetic_products

    campaign_dir = Path(campaign_dir)
    prefix, gpkg = _campaign_package(campaign_dir)
    outputs: list[Path] = []
    source_roots = as_roots(source_root)
    if source_roots:
        from mining_pipeline.core import ip_survey

        ip_support = ip_survey.build_ip_line_support(
            source_roots,
            campaign_dir,
            data_prefix=prefix,
            target_epsg=epsg,
            boundary=boundary,
            **(ip_station_options or {}),
        )
        if ip_support is not None:
            outputs.extend(ip_support.outputs)
            from mining_pipeline.core import ip_inversion

            ip_model = ip_inversion.invert_delivered_lines(
                ip_support, campaign_dir, data_prefix=prefix, target_epsg=epsg
            )
            if ip_model is not None:
                outputs.extend(ip_model.outputs)
        from mining_pipeline.core.interpretation import delivered_vectors

        delivered = delivered_vectors.build_delivered_vector_support(
            source_roots, campaign_dir, data_prefix=prefix, target_epsg=epsg
        )
        if delivered is not None:
            outputs.extend(delivered.outputs)
    if PICKS_LAYER not in fiona.listlayers(gpkg):
        outputs.extend(
            magnetic_atlas.build_atlas_from_deliverables(
                campaign_dir,
                boundary=boundary,
                epsg=epsg,
                project_name=project_name,
                context=context,
                dem_path=dem_path,
            )
        )
    terrain = bodies.terrain_sampler(
        dem_path,
        epsg=epsg,
        fallback_elevation=float("nan"),
        vertical_offset_m=bodies.campaign_dem_vertical_offset(campaign_dir),
    )
    from mining_pipeline.core.drilling import historical_workings

    selection = historical_source_selection or historical_workings.ConfiguredHistoricalSources(
        (), (), ()
    )
    historical_roots = sorted(
        {
            Path(r)
            for r in (*source_roots, previous_exploration_root, *selection.roots)
            if r is not None
        }
    )
    if historical_roots or selection.records or selection.diagnostics:
        historical = historical_workings.build_historical_workings(
            [Path(r) for r in historical_roots],
            campaign_dir,
            data_prefix=prefix,
            target_epsg=epsg,
            terrain_of=terrain,
            extent_xy=_campaign_block(campaign_dir, prefix),
            registered_sources=selection.records,
            source_diagnostics=selection.diagnostics,
        )
        if historical is not None:
            outputs.extend(historical.outputs)
    from mining_pipeline.core.geology import geological_model

    geology = magnetic_atlas.geology_frame(context)
    if geology is not None:
        from mining_pipeline.core.drilling import historical_workings

        residual = magnetic_atlas.residual_raster(campaign_dir, prefix)
        if residual is not None:
            import rasterio

            with rasterio.open(residual) as dataset:
                block = tuple(float(v) for v in dataset.bounds)
            geomodel = geological_model.build_geological_model(
                geology.to_crs(epsg=epsg) if geology.crs is not None else geology,
                campaign_dir,
                data_prefix=prefix,
                target_epsg=epsg,
                extent_xy=block,
                terrain_of=terrain,
                dem_path=dem_path,
                historical=historical_workings.load_historical_workings(campaign_dir, prefix),
            )
            if geomodel is not None:
                outputs.extend(geomodel.outputs)
    if settings is None:
        cell = base_cell_m(campaign_dir)
        settings = ProposalSettings(surface_tolerance_m=cell) if cell else ProposalSettings()
    prefix, proposal = build_proposal(
        campaign_dir,
        boundary=decision_boundary if decision_boundary is not None else boundary,
        epsg=epsg,
        terrain_of=terrain if dem_path is not None else None,
        settings=settings,
    )
    outputs.extend(_write_proposal_files(campaign_dir, prefix, proposal))
    outputs.extend(
        magnetic_atlas.build_atlas_from_deliverables(
            campaign_dir,
            boundary=boundary,
            epsg=epsg,
            project_name=project_name,
            context=context,
            dem_path=dem_path,
        )
    )
    outputs.append(
        magnetic_products.rebuild_qgis_from_deliverables(
            campaign_dir,
            project_name=project_name,
            epsg=epsg,
            dem_path=dem_path if link_external_context else None,
            context=context if link_external_context else None,
        )
    )
    return proposal, tuple(outputs)


def _campaign_block(campaign_dir: Path, prefix: str):
    """The airborne residual grid's bounds (xmin, ymin, xmax, ymax), or None without a grid."""

    from mining_pipeline.products import magnetic_atlas

    residual = magnetic_atlas.residual_raster(Path(campaign_dir), prefix)
    if residual is None:
        return None
    import rasterio

    with rasterio.open(residual) as dataset:
        return tuple(float(v) for v in dataset.bounds)


def _campaign_package(directory: Path) -> tuple[str, Path]:
    manifests = sorted(Path(directory).glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json"))
    if not manifests:
        raise MagneticCampaignError(f"no Phase 11 campaign manifest under {directory}")
    prefix = manifests[0].name.removesuffix("_Phase11_Magnetic_Campaign_Manifest_v01.json")
    gpkg = Path(directory) / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    if not gpkg.is_file():
        raise MagneticCampaignError(f"campaign GeoPackage is missing: {gpkg}")
    return prefix, gpkg


# --------------------------------------------------------------------------- Phase 11 hand-over


def write_phase11_products(
    root: Path, data_prefix: str, proposal: FollowupProposal
) -> tuple[Path, ...]:
    """The proposal in Phase 11's execution folders, beside the target-driven trenches and collars.

    Separate files and layer names keep the two provenances apart: a reviewer sees at once which
    line rests on a Phase 10 decision and which on the magnetics alone.
    """

    import pandas as pd

    root = Path(root)
    outputs: list[Path] = []
    if len(proposal.trenches):
        folder = root / "01_Trench_Planning"
        folder.mkdir(parents=True, exist_ok=True)
        package = folder / f"{data_prefix}_Proposed_Magnetic_Trenches_v01.gpkg"
        package.unlink(missing_ok=True)
        vector_io.write_layer(
            proposal.trenches, package, layer="proposed_magnetic_trench", mode="w"
        )
        table = folder / f"{data_prefix}_Proposed_Magnetic_Trenches_v01.csv"
        pd.DataFrame(proposal.trenches.drop(columns="geometry")).to_csv(
            table, index=False, lineterminator="\n", float_format="%.1f"
        )
        outputs.extend((package, table))
    if len(proposal.collars):
        folder = root / "04_Scout_Drilling"
        folder.mkdir(parents=True, exist_ok=True)
        package = folder / f"{data_prefix}_Proposed_Magnetic_Scout_Collars_v01.gpkg"
        package.unlink(missing_ok=True)
        vector_io.write_layer(proposal.collars, package, layer="proposed_magnetic_collar", mode="w")
        vector_io.write_layer(proposal.traces, package, layer="proposed_magnetic_trace", mode="a")
        table = folder / f"{data_prefix}_Proposed_Magnetic_Scout_Collars_v01.csv"
        pd.DataFrame(proposal.collars.drop(columns="geometry")).to_csv(
            table, index=False, lineterminator="\n", float_format="%.1f"
        )
        outputs.extend((package, table))
    return tuple(outputs)


def map_layers(proposal: FollowupProposal | None) -> tuple[pdf_map.MapLayer, ...]:
    """Work-plan map layers for the proposal, in the atlas's trench orange and drill green."""

    if proposal is None:
        return ()
    layers: list[pdf_map.MapLayer] = []
    if len(proposal.trenches):
        layers.append(
            pdf_map.MapLayer(
                name="Proposed trenches (magnetics only)",
                geometries=tuple(proposal.trenches.geometry),
                stroke=TRENCH_STROKE,
                line_width=1.6,
            )
        )
    if len(proposal.traces):
        layers.append(
            pdf_map.MapLayer(
                name="Proposed scout holes (magnetics only)",
                geometries=tuple(proposal.traces.geometry),
                stroke=DRILL_STROKE,
                line_width=1.0,
            )
        )
    if len(proposal.collars):
        layers.append(
            pdf_map.MapLayer(
                name="Proposed collars (magnetics only)",
                geometries=tuple(proposal.collars.geometry.buffer(30.0)),
                stroke=DRILL_STROKE,
                fill=(0.55, 0.85, 0.60),
                line_width=1.0,
            )
        )
    return tuple(layers)


def frames(proposal: FollowupProposal | None) -> tuple:
    """The proposal's geometry layers, for checks that run over every proposed feature."""

    if proposal is None:
        return ()
    return tuple(
        frame for frame in (proposal.trenches, proposal.collars, proposal.traces) if len(frame)
    )


def phase_notes(proposal: FollowupProposal) -> tuple[str, ...]:
    summary = proposal.summary()
    return (
        f"magnetics-only proposal: {summary['trenches']} trench(es), "
        f"{summary['trench_metres']:.0f} m; {summary['scout_holes']} scout hole(s), "
        f"{summary['drill_metres']:.0f} m. Every feature is stamped MAGNETICS_ONLY and "
        "PENDING; drill readiness stays HOLD because no Phase 10 target stands behind it.",
        *proposal.notes,
    )


def all_stamped(proposal: FollowupProposal) -> bool:
    """True when every proposed row carries the magnetics-only stamp and no hole reads ready."""

    for frame in (proposal.trenches, proposal.collars):
        if len(frame) and not (frame["decision"] == MAGNETICS_ONLY).all():
            return False
    collars = proposal.collars
    return not len(collars) or bool((collars["drill_readiness"] == "HOLD").all())


def combined(frame, extra):
    """``frame`` with the proposal's rows appended, for quantities that count both provenances."""

    import geopandas as gpd
    import pandas as pd

    if extra is None or not len(extra):
        return frame
    if frame is None or not len(frame):
        return extra
    joined = pd.concat([pd.DataFrame(frame), pd.DataFrame(extra)], ignore_index=True, sort=False)
    return gpd.GeoDataFrame(joined, geometry="geometry", crs=frame.crs)  # ty: ignore[no-matching-overload]


def load_proposal(directory: Path, prefix: str) -> FollowupProposal | None:
    """The proposal written beside a campaign, for the atlas and the QGIS project; None if absent."""

    import fiona
    import geopandas as gpd

    package = proposal_path(directory, prefix)
    if not package.is_file():
        return None
    layers = set(fiona.listlayers(package))
    crs = None
    frames = {}
    for layer in (TRENCH_LAYER, COLLAR_LAYER, TRACE_LAYER):
        if layer in layers:
            frames[layer] = gpd.read_file(package, layer=layer)
            crs = crs or frames[layer].crs
    trenches = frames.get(TRENCH_LAYER, _empty_frame(_trench_columns(), crs))
    collars = frames.get(COLLAR_LAYER, _empty_frame(_COLLAR_COLUMNS, crs))
    traces = frames.get(TRACE_LAYER, drill_traces(collars))
    notes: tuple[str, ...] = ()
    settings = None
    summary = Path(directory) / f"{prefix}{PROPOSAL_SUFFIX}.json"
    if summary.is_file():
        try:
            document = json.loads(summary.read_text(encoding="utf-8"))
            notes = tuple(document.get("notes", ()))
            recorded = document.get("settings")
            if (
                isinstance(recorded, dict)
                and document.get("format_version") in {"1.0.0", "2.0.0"}
                and set(recorded) == set(ProposalSettings.__dataclass_fields__)
            ):
                settings = ProposalSettings(**recorded)
        except (OSError, ValueError, TypeError, AttributeError):
            settings = None
    if settings is None:
        notes += (
            "Proposal settings unavailable: metadata missing, incomplete or invalid; defaults not inferred.",
        )
    if len(collars) and "intercept_status" not in collars:
        for name in ("target_intercept_from_m", "target_intercept_to_m"):
            if name in collars:
                collars[f"legacy_{name}"] = collars[name]
            collars[name] = None
        collars["intercept_status"] = "LEGACY_UNVERIFIED"
        collars["target_intervals_m"] = "[]"
        collars["intercept_basis"] = (
            "Legacy interval unsupported: mesh hit/miss status was not recorded"
        )
    return FollowupProposal(
        trenches=trenches, collars=collars, traces=traces, notes=notes, settings=settings
    )


def interval_label(record) -> str:
    """Compact atlas text without inventing a span for absent or disconnected support."""
    status = getattr(record, "intercept_status", "LEGACY_UNVERIFIED")
    if status != "HIT":
        return {"MISS": "MISS", "ERROR": "ERROR", "UNAVAILABLE": "unavailable"}.get(
            status, "unverified"
        )
    try:
        intervals = json.loads(record.target_intervals_m)
        label = "; ".join(f"{a:.0f}-{b:.0f}" for a, b in intervals)
        return (f"{len(intervals)} spans (CSV)" if len(label) > 18 else label) or "unverified"
    except (TypeError, ValueError, AttributeError):
        return "unverified"
