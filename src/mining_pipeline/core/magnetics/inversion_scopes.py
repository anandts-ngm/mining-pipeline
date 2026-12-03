"""Which readings each magnetic inversion fits: the flown and walked blocks, targets or
declared areas with the readings around them, each with the settings of its kind of survey and
the level removed from its readings."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings


@dataclass(frozen=True)
class Scope:
    """One inversion: its readings, the ground its products are drawn over and its settings.

    ``settings`` are the campaign's laid out for the scope's kind of survey
    (``CampaignSettings.for_kind``). ``level`` is the level removed from every reading of that
    kind (:func:`campaign_level`), or ``None`` where the scope's own median is. ``area``
    describes a declared inversion area: its name, its margin and how many readings lie in each.
    """

    name: str
    frame: Any
    depth: float
    regional: bool
    geometry: Any
    settings: CampaignSettings
    level: dict | None = None
    area: dict | None = None

    @property
    def walked(self) -> bool:
        """Whether the scope holds walked readings, which its name says."""

        return self.name.startswith(GROUND_SCOPE_PREFIX)


def campaign_level(frame, settings: CampaignSettings, *, kind: str) -> dict | None:
    """The one level removed from every reading of ``kind`` under ``campaign_median``: the
    median of all of them, so scopes inverted apart share their zero. ``None`` under
    ``scope_median``, where each scope removes its own."""

    if settings.inversion_data_reference != "campaign_median" or frame is None or not len(frame):
        return None
    values = frame["levelled_nt"].to_numpy(float)
    values = values[np.isfinite(values)]
    return {
        "method": "campaign_median",
        "level_nt": float(np.median(values)),
        "readings": int(values.size),
        "survey_kind": kind,
        "basis": f"median of every {kind} reading the campaign holds",
    }


def inversion_scopes(
    observations,
    targets,
    settings: CampaignSettings,
    *,
    coverage=None,
    ground_observations=None,
    ground_coverage=None,
    dem_path: Path | None = None,
    areas: Sequence[tuple[str, Any]] = (),
) -> tuple[list[Scope], tuple[str, ...]]:
    """Every scope a campaign inverts and the blocks set aside for too few lines.

    Without ``areas`` a scope is a flown block (or the one regional scope), a target, or a
    walked block. With them a scope is an area of each kind of survey that reached it.
    """

    flown_settings = settings.for_kind("airborne")
    walked_settings = settings.for_kind("ground")
    airborne = observations is not None and len(observations) > 0
    walked = None
    if (
        settings.invert_ground_survey
        and ground_observations is not None
        and len(ground_observations) > 0
    ):
        walked = ground_inversion_frame(
            ground_observations, dem_path=dem_path, settings=walked_settings
        )
    flown_level = campaign_level(
        observations if airborne else None, flown_settings, kind="airborne"
    )
    walked_level = campaign_level(walked, walked_settings, kind="ground")
    if areas:
        scopes: list[Scope] = []
        skipped: list[str] = []
        for frame, cover, kind_settings, level, is_walked in (
            (observations if airborne else None, coverage, flown_settings, flown_level, False),
            (walked, ground_coverage, walked_settings, walked_level, True),
        ):
            found, short = area_scopes(
                frame, cover, kind_settings, areas, walked=is_walked, level=level
            )
            scopes.extend(found)
            skipped.extend(short)
        return scopes, tuple(skipped)
    scopes = []
    skipped_blocks: tuple[str, ...] = ()
    if airborne:
        flown, skipped_blocks = _regional_inversion_scopes(observations, coverage, flown_settings)
        scopes.extend(Scope(*item, settings=flown_settings, level=flown_level) for item in flown)
    if airborne and targets is not None and not targets.empty:
        regional_geometry = None
        if coverage is not None and not coverage.empty:
            framed = (
                coverage.to_crs(observations.crs) if coverage.crs != observations.crs else coverage
            )
            regional_geometry = framed.geometry.union_all()
        targets = targets.to_crs(observations.crs)
        for target in targets.itertuples():
            if getattr(target, "decision", "GO") not in {"GO", "CONDITIONAL_GO"}:
                continue
            selection = observations.geometry.within(
                target.geometry.buffer(flown_settings.target_depth_m)
            )
            part = observations.loc[selection].copy()
            if len(part) >= 40:
                geometry = target.geometry
                if regional_geometry is not None:
                    geometry = geometry.intersection(regional_geometry)
                scopes.append(
                    Scope(
                        f"target_{_safe_token(str(target.target_id))}",
                        part,
                        flown_settings.target_depth_m,
                        False,
                        geometry,
                        settings=flown_settings,
                        level=flown_level,
                    )
                )
    if walked is not None:
        ground_scopes, ground_skipped = _ground_inversion_scopes(
            walked, ground_coverage, walked_settings
        )
        scopes.extend(
            Scope(*item, settings=walked_settings, level=walked_level) for item in ground_scopes
        )
        skipped_blocks = (*skipped_blocks, *ground_skipped)
    return scopes, skipped_blocks


def area_scopes(frame, coverage, settings: CampaignSettings, areas, *, walked: bool, level):
    """One scope per declared area holding every reading of ``frame`` within
    ``inversion_area_margin_m`` of it, its products drawn over its readings' coverage inside the
    area. An area the survey did not reach, or reached with too few lines, is set aside."""

    import shapely

    scopes: list[Scope] = []
    skipped: list[str] = []
    if frame is None or not len(frame):
        return scopes, skipped
    margin = float(settings.inversion_area_margin_m)
    x = frame.geometry.x.to_numpy(float)
    y = frame.geometry.y.to_numpy(float)
    covered = None
    if coverage is not None and not coverage.empty:
        covered = (coverage.to_crs(frame.crs) if coverage.crs != frame.crs else coverage).geometry
        covered = covered.union_all()
    prefix = GROUND_SCOPE_PREFIX if walked else "block_"
    for name, polygon in areas:
        reach = polygon.buffer(margin)
        shapely.prepare(reach)
        chosen = shapely.contains_xy(reach, x, y)
        inside = shapely.contains_xy(polygon, x, y)
        part = frame.loc[chosen].copy()
        part.attrs = dict(frame.attrs)
        label = f"{name} ({'walked' if walked else 'flown'})"
        if (
            not inside.any()
            or int(part["line_id"].nunique()) < settings.inversion_min_lines_per_scope
        ):
            skipped.append(label)
            continue
        geometry = polygon if covered is None else polygon.intersection(covered)
        scopes.append(
            Scope(
                f"{prefix}{_safe_token(name)}",
                part,
                settings.target_depth_m,
                True,
                geometry,
                settings=settings,
                level=level,
                area={
                    "name": name,
                    "margin_m": margin,
                    "readings_in_area": int(inside.sum()),
                    "readings_in_margin": int((chosen & ~inside).sum()),
                    "published_within": "the area, where the readings cover it",
                },
            )
        )
    return scopes, skipped


#: Where a scope's footprint (its ``geometry``) came from, as its record names it.
SURVEY_FOOTPRINT = "survey coverage of the inversion scope"
AREA_FOOTPRINT = "the declared inversion area, where its survey covers it"
TARGET_FOOTPRINT = "the target, where its survey covers it"


def footprint_basis(scope: Scope) -> str | None:
    """Where ``scope``'s footprint came from, or ``None`` where it has none."""

    if scope.geometry is None or scope.geometry.is_empty:
        return None
    if scope.area is not None:
        return AREA_FOOTPRINT
    return TARGET_FOOTPRINT if scope.name.startswith("target_") else SURVEY_FOOTPRINT


#: Why a scope's models carry no posterior although its settings ask for one.
POSTERIOR_AREAS_ONLY = (
    "inversion_posterior_scopes is areas: the linearised posterior is estimated only for the "
    "scopes of declared inversion areas, and this scope is not one (a run over a whole licence "
    "cannot hold the posterior's kept directions beside its fit)"
)


def posterior_withheld(scope: Scope) -> str | None:
    """Why the scope's settings ask for a posterior its models will not carry, or ``None``."""

    settings = scope.settings
    if (
        settings.inversion_posterior_sd != "off"
        and settings.inversion_posterior_scopes == "areas"
        and scope.area is None
    ):
        return POSTERIOR_AREAS_ONLY
    return None


#: Scope names of the walked blocks: ``ground.py`` names them ``GROUND-B<n>``.
GROUND_SCOPE_PREFIX = "block_GROUND_"
GROUND_ELEVATION_NOTE = "terrain plus the carried sensor height"


def ground_inversion_frame(observations, *, dem_path: Path | None, settings: CampaignSettings):
    """The walking survey as the inverter expects it: terrain under every reading, the sensor a
    fixed height above it.

    The GSM-19W reads at about 2 m on a staff. Its handheld GPS altitude is noisy by metres and
    would put the sensor inside the ground on one reading and 5 m up on the next, so the DEM
    (shifted by the campaign's datum offset, the same as the flown blocks use) is the terrain and
    the sensor sits ``ground_sensor_height_m`` over it. Without a DEM the GPS altitude less the
    sensor height stands in for the terrain, and the metadata says which was used.
    """

    frame = observations.copy()
    height = float(settings.ground_sensor_height_m)
    # The recorded altitude stays in the frame under its own name, so the residual file the
    # inverter writes keeps the measurement beside the elevation the model was actually given.
    frame["gps_altitude_recorded_m"] = frame["gps_altitude_m"].to_numpy(float)
    frame = frame.loc[np.isfinite(frame["gps_altitude_recorded_m"].to_numpy(float))].copy()
    frame["terrain_m"] = frame["gps_altitude_m"].to_numpy(float) - height
    basis = f"handheld GPS altitude less the {height:g} m sensor height (no DEM)"
    if dem_path is not None and Path(dem_path).is_file():
        frame["terrain_m"] = _terrain_values(
            frame.geometry.x.to_numpy(float),
            frame.geometry.y.to_numpy(float),
            frame,
            dem_path,
            settings,
        )
        offset = float(settings.dem_vertical_offset_m or 0.0)
        basis = f"DEM terrain (datum offset {offset:+.1f} m) plus the {height:g} m sensor height"
    frame = frame.loc[np.isfinite(frame["terrain_m"].to_numpy(float))].copy()
    frame["gps_altitude_m"] = frame["terrain_m"].to_numpy(float) + height
    frame["agl_m"] = height
    if settings.inversion_noise_floor_nt is not None and "uncertainty_nt" in frame:
        frame["uncertainty_nt"] = np.maximum(
            frame["uncertainty_nt"].to_numpy(float), float(settings.inversion_noise_floor_nt)
        )
    frame.attrs["observation_elevation_basis"] = basis
    return frame


def _ground_inversion_scopes(observations, coverage, settings: CampaignSettings):
    """One scope per walked block with enough lines.

    A walk is never folded into one regional scope the way a single flown block is: its blocks
    are separate days on separate ground, and the field between them was never measured.
    """

    if observations is None or not len(observations) or "block_id" not in observations:
        return [], ()
    coverage_frame = coverage
    if (
        coverage_frame is not None
        and not coverage_frame.empty
        and coverage_frame.crs != observations.crs
    ):
        coverage_frame = coverage_frame.to_crs(observations.crs)
    scopes = []
    skipped = []
    for block_id in sorted(observations["block_id"].dropna().astype(str).unique()):
        part = observations.loc[observations["block_id"].astype(str).eq(block_id)].copy()
        part.attrs = dict(observations.attrs)
        if int(part["line_id"].nunique()) < settings.inversion_min_lines_per_scope:
            skipped.append(block_id)
            continue
        geometry = None
        if coverage_frame is not None and not coverage_frame.empty and "block_id" in coverage_frame:
            selected = coverage_frame.loc[coverage_frame["block_id"].astype(str).eq(block_id)]
            if not selected.empty:
                geometry = selected.geometry.union_all()
        scopes.append(
            (f"block_{_safe_token(block_id)}", part, settings.target_depth_m, True, geometry)
        )
    return scopes, tuple(skipped)


def _regional_inversion_scopes(observations, coverage, settings: CampaignSettings):
    block_ids = (
        sorted(observations["block_id"].dropna().astype(str).unique())
        if "block_id" in observations
        else []
    )
    if len(block_ids) <= 1:
        if int(observations["line_id"].nunique()) < settings.inversion_min_lines_per_scope:
            return [], tuple(block_ids) or ("regional",)
        geometry = None
        if coverage is not None and not coverage.empty:
            frame = (
                coverage.to_crs(observations.crs) if coverage.crs != observations.crs else coverage
            )
            geometry = frame.geometry.union_all()
        return [("regional", observations, settings.target_depth_m, True, geometry)], ()

    coverage_frame = coverage
    if (
        coverage_frame is not None
        and not coverage_frame.empty
        and coverage_frame.crs != observations.crs
    ):
        coverage_frame = coverage_frame.to_crs(observations.crs)
    scopes = []
    skipped = []
    for block_id in block_ids:
        part = observations.loc[observations["block_id"].astype(str).eq(block_id)].copy()
        line_count = int(part["line_id"].nunique())
        if line_count < settings.inversion_min_lines_per_scope:
            skipped.append(block_id)
            continue
        geometry = None
        if coverage_frame is not None and not coverage_frame.empty and "block_id" in coverage_frame:
            selected = coverage_frame.loc[coverage_frame["block_id"].astype(str).eq(block_id)]
            if not selected.empty:
                geometry = selected.geometry.union_all()
        scopes.append(
            (
                f"block_{_safe_token(block_id)}",
                part,
                settings.target_depth_m,
                True,
                geometry,
            )
        )
    return scopes, tuple(skipped)


def _safe_token(value: str) -> str:
    return "".join(character if character.isalnum() else "_" for character in value).strip("_")


def _terrain_values(eastings, northings, frame, dem_path: Path | None, settings):
    values = np.full(len(eastings), np.nan, dtype=float)
    if dem_path is not None and Path(dem_path).is_file():
        from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain

        values[:] = RasterTerrain(
            dem_path,
            epsg=settings.target_epsg,
            fallback=np.nan,
            offset=float(settings.dem_vertical_offset_m or 0.0),
        )(eastings, northings)
    missing = ~np.isfinite(values)
    if missing.any():
        from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

        valid = frame["terrain_m"].notna()
        coordinates = np.column_stack((frame.geometry.x[valid], frame.geometry.y[valid]))
        if len(coordinates):
            tree = cKDTree(coordinates)
            _, indices = tree.query(np.column_stack((eastings[missing], northings[missing])))
            values[missing] = frame.loc[valid, "terrain_m"].to_numpy(float)[indices]
    return values
