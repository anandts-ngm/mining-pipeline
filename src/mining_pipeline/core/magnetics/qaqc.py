"""Flight geometry, terrain clearance, noise and crossover QA/QC."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.acquisition import read_export
from mining_pipeline.core.magnetics.contracts import (
    CampaignInputs,
    CampaignSettings,
    ExportSet,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.measurements import sample_raster
from mining_pipeline.core.magnetics.processing import (
    LineDetectionSettings,
    NoProductionSpeedError,
    _at_fix_times,
    _coverage_layers,
    _detect_production_lines,
    _fourth_difference_noise,
    _production_observations,
    _survey_axis,
    _true_groups,
)
from mining_pipeline.core.survey_lines import (
    Track,
    assign_blanking,
    classify_line_roles,
    cluster_axial_angles,
    dominant_axis,
    line_axis,
    track_crossings,
)

_CROSSOVER_COLUMNS = [
    "crossover_id",
    "line_a",
    "line_b",
    "line_mag_nt",
    "tie_mag_nt",
    "residual_nt",
    "uncertainty_nt",
    "noise_uncertainty_nt",
    "qa_only",
    "line_timestamp_utc",
    "tie_timestamp_utc",
    "line_latitude",
    "line_longitude",
    "tie_latitude",
    "tie_longitude",
    "line_altitude_m",
    "tie_altitude_m",
    "line_track_deg",
    "tie_track_deg",
    "line_interpolation_span_m",
    "tie_interpolation_span_m",
    "height_separation_m",
    "support_status",
    "uncertainty_basis",
    "geometry",
]


def stand_on_terrain(observations, raw_m, vertical_offset_m: float) -> None:
    """Give each reading its ground: ``raw_m`` as sampled from the terrain (NaN where there is
    none), the terrain's ``vertical_offset_m`` into the readings' vertical frame, the ground in
    that frame and the reading's clearance above it."""

    observations["terrain_raw_m"] = raw_m
    observations["terrain_vertical_offset_m"] = float(vertical_offset_m)
    observations["terrain_m"] = (
        observations["terrain_raw_m"] + observations["terrain_vertical_offset_m"]
    )
    observations["agl_m"] = observations["gps_altitude_m"] - observations["terrain_m"]


def prepare_survey(
    inputs: CampaignInputs,
    exports: tuple[ExportSet, ...],
    *,
    boundary,
    dem_path,
    settings: CampaignSettings,
    normalized=None,
):
    point_records = []
    selection_metrics = {}
    if normalized is None:
        from mining_pipeline.core.magnetics.normalization import normalize_campaign

        normalized = normalize_campaign(inputs, exports)
    has_acquisition = bool(normalized.acquisition_sources)
    if has_acquisition:
        observations, lines, source_frames, gps_frames, source_axes = _native_geometry(
            exports,
            settings,
            point_paths=inputs.point_survey,
            point_records=point_records,
            normalized=normalized,
            selection_metrics=selection_metrics,
            dem_path=dem_path if dem_path is not None and dem_path.is_file() else None,
        )
        axis = dominant_axis(lines)
        normalized_tie_points = None
    else:
        observations, lines, normalized_tie_points = _normalized_geometry(
            inputs,
            settings,
            normalized=normalized,
            dem_path=dem_path,
            selection_metrics=selection_metrics,
        )
        source_frames, gps_frames = {}, {}
        axis = float(lines["azimuth_deg"].median() % 180.0)
    if has_acquisition and normalized.assigned_sources:
        import pandas as pd

        assigned, assigned_lines, normalized_tie_points = _normalized_geometry(
            inputs,
            settings,
            normalized=normalized,
            reserved_lines=set(lines.line_id),
            reserved_blocks=set(lines.block_id),
            dem_path=dem_path,
            selection_metrics=selection_metrics,
        )
        observations = pd.concat([observations, assigned], ignore_index=True)
        lines = pd.concat([lines, assigned_lines], ignore_index=True)
        axis = dominant_axis(lines)
    from mining_pipeline.core.magnetics.normalization import SCHEMA_VERSION

    point_records[:] = [r for r in normalized.records if Path(r["source"]) in inputs.point_survey]
    selection_metrics.update(
        normalized_schema_version=SCHEMA_VERSION,
        normalized_input_rows=sum(r["rows"] for r in normalized.records),
        normalized_unique_rows=sum(r["new_rows"] for r in normalized.records),
        normalized_cache_hits=sum(r["cache_reused"] for r in normalized.records),
        normalized_sources=json.dumps(normalized.records),
    )
    if observations.empty or lines.empty:
        raise MagneticCampaignError("no valid production readings survived flight-geometry QA")
    navigation_metrics = {}
    if inputs.navigation:
        observations, lines, navigation_metrics = _apply_precision_navigation(
            observations,
            lines,
            inputs.navigation,
            settings,
        )
    boundary_union = boundary.geometry.union_all()
    if settings.survey_selection == "all_valid":
        observations["acquisition_sequence"] = observations.groupby("line_id").cumcount()
    outside = ~observations.geometry.covered_by(boundary_union)
    observations = observations.loc[~outside].copy()
    if observations.empty:
        raise MagneticCampaignError("all retained magnetic readings are outside the licence")
    if settings.survey_selection == "all_valid":
        from mining_pipeline.core.magnetics.measurements import rebuild_acquisition_paths

        lines = rebuild_acquisition_paths(observations, lines, boundary_union, settings)
    else:
        lines = lines.copy()
        lines["geometry"] = lines.geometry.intersection(boundary_union)
    lines = lines[~lines.geometry.is_empty].copy()
    stand_on_terrain(
        observations,
        sample_raster(dem_path, observations)
        if dem_path is not None and dem_path.is_file()
        else np.nan,
        float(settings.dem_vertical_offset_m or 0.0),
    )
    lines = _noise_metrics(
        lines, observations, exports, source_labels((*inputs.survey, *inputs.point_survey))
    )
    observations["sensor_noise_nt"] = observations["line_id"].map(
        lines.set_index("line_id")["noise_100hz_nt"]
    )
    production_lines = lines.loc[lines["line_role"].ne("tie")] if "line_role" in lines else lines
    if normalized_tie_points is None:
        ties, crossovers = _tie_crossovers(
            source_frames,
            {} if settings.survey_selection == "all_valid" else gps_frames,
            production_lines,
            observations,
            source_axes,
            settings,
        )
    else:
        ties, crossovers = _normalized_tie_crossovers(
            normalized_tie_points,
            production_lines,
            observations,
            height_tolerance_m=settings.crossover_height_tolerance_m,
        )
        if has_acquisition and source_frames:
            import pandas as pd

            native_ties, native_crossovers = _tie_crossovers(
                source_frames,
                {} if settings.survey_selection == "all_valid" else gps_frames,
                production_lines,
                observations,
                source_axes,
                settings,
            )
            ties = pd.concat([native_ties, ties], ignore_index=True)
            crossovers = pd.concat([native_crossovers, crossovers], ignore_index=True)
    if "line_role" in lines and lines["line_role"].eq("tie").any():
        import pandas as pd

        line_ties, line_crossovers = _line_tie_crossovers(
            lines,
            observations,
            height_tolerance_m=settings.crossover_height_tolerance_m,
            start_index=len(crossovers),
        )
        ties = pd.concat([ties, line_ties], ignore_index=True) if len(ties) else line_ties
        crossovers = (
            pd.concat([crossovers, line_crossovers], ignore_index=True)
            if len(crossovers)
            else line_crossovers
        )
    legacy = LineDetectionSettings(
        target_epsg=settings.target_epsg,
        production_speed_min_knots=settings.production_speed_min_knots,
        production_speed_max_knots=settings.production_speed_max_knots,
        line_heading_tolerance_deg=settings.line_heading_tolerance_deg,
        line_min_duration_s=settings.line_min_duration_s,
        line_min_length_m=settings.line_min_length_m,
        line_buffer_m=settings.line_buffer_m,
    )
    # Acquisition-path centroids are not flight lines, so an all-valid survey has no spacing.
    lines, blanking = assign_blanking(
        lines,
        configured_m=settings.grid_blanking_distance_m,
        floor_m=settings.line_buffer_m,
        measure=settings.survey_selection == "production_lines",
    )
    coverage, gaps = _coverage_layers(lines, boundary_union, legacy, blanking)
    coverage["coverage_status"] = "OBSERVED"
    metrics = {
        "survey_selection": settings.survey_selection,
        "production_geometry_filter_applied": settings.survey_selection == "production_lines",
        "acquisition_paths": len(lines) if settings.survey_selection == "all_valid" else 0,
        "survey_axis_deg": axis if settings.survey_selection == "production_lines" else None,
        "survey_axes_deg": ",".join(
            f"{value:.2f}" for value in cluster_axial_angles(lines["azimuth_deg"].to_numpy(float))
        )
        if settings.survey_selection == "production_lines"
        else "",
        "production_lines": len(lines) if settings.survey_selection == "production_lines" else 0,
        "observations_10hz": len(observations),
        "observations_total": len(observations),
        "point_survey_retained_observations": int(
            observations.source_file.astype(str).str.contains("#", regex=False).sum()
        ),
        "outside_licence_removed": int(outside.sum()),
        "median_agl_m": _finite_median(observations["agl_m"]),
        "terrain_clearance_basis": settings.terrain_clearance_basis,
        "crossover_count": len(crossovers),
        "crossover_qa_only_count": int(crossovers["qa_only"].sum()) if not crossovers.empty else 0,
        "crossover_support_gaps": json.dumps(
            crossovers.loc[crossovers["qa_only"], "support_status"].value_counts().to_dict()
            if not crossovers.empty and "support_status" in crossovers
            else {}
        ),
        "qa_tie_count": len(ties),
        "tie_lines_from_block_directions": (
            int(lines["line_role"].eq("tie").sum()) if "line_role" in lines else 0
        ),
        "grid_blanking_by_block": json.dumps(blanking, sort_keys=True),
        "point_survey_input_rows": sum(r["rows"] for r in point_records),
        "point_survey_native_duplicates": sum(r["native_duplicates"] for r in point_records),
        "point_survey_duplicate_rows": sum(r["point_duplicates"] for r in point_records),
        "point_survey_new_rows": sum(r["new_rows"] for r in point_records),
        "point_survey_sources": json.dumps(point_records, default=str),
        **navigation_metrics,
        **selection_metrics,
    }
    return observations, lines, coverage, gaps, ties, crossovers, metrics


def _source_axes(gps, extra, settings: CampaignSettings, legacy: LineDetectionSettings):
    """Each recording's survey heading, measured from its steps at production speed.

    A native recording that never reaches production speed (the sensor left logging on the
    ground before or after a flight) has no heading and can hold no production line. It gets no
    heading here and so draws no line and no tie; its readings stay in the run's source frames
    and its manifest row says it gave no production line, as for a flight whose production
    segments were all too short. A campaign in which no recording reaches production speed
    still fails, because it then has no production line at all."""

    from mining_pipeline.core.magnetics import points

    axes = {}
    for source, frame in gps.items():
        if source in extra:
            axes[source] = points.survey_axis(frame, settings)
            continue
        try:
            axes[source] = _survey_axis({source: frame}, settings.target_epsg, legacy)
        except NoProductionSpeedError:
            continue
    return axes


def _native_geometry(
    exports: tuple[ExportSet, ...],
    settings: CampaignSettings,
    *,
    normalized,
    point_paths=(),
    point_records=None,
    selection_metrics=None,
    dem_path=None,
):
    import geopandas as gpd
    import pandas as pd

    labels = source_labels([s.source for s in normalized.sources])
    frames, extra = {}, {}
    native_paths = {item.source for item in exports}
    for source in normalized.acquisition_sources:
        frame = source.navigation_frame()
        label = labels[source.source]
        if source.source in native_paths:
            frame["source_stem"] = label
            frames[label] = frame
        else:
            if frame.timestamp.isna().any():
                raise MagneticCampaignError(
                    f"{int(frame.timestamp.isna().sum())} point timestamps cannot be resolved from {source.source}"
                )
            if source.source.suffix.casefold() in {".gpkg", ".shp", ".geojson"}:
                frame["LocationSource"] = "G"
            frame["LocationSource"] = frame.LocationSource.fillna("G")
            for day, part in frame.sort_values("timestamp").groupby(
                frame.timestamp.dt.strftime("%Y%m%d")
            ):
                name = label + "#" + str(day)
                part = part.copy()
                part["source_stem"] = name
                extra[name] = part
    if point_records is not None:
        point_records.extend(r for r in normalized.records if Path(r["source"]) in point_paths)
    frames.update(extra)
    gps = {name: frame[frame["LocationSource"].eq("G")].copy() for name, frame in frames.items()}
    legacy = LineDetectionSettings(
        target_epsg=settings.target_epsg,
        production_speed_min_knots=settings.production_speed_min_knots,
        production_speed_max_knots=settings.production_speed_max_knots,
        line_heading_tolerance_deg=settings.line_heading_tolerance_deg,
        line_min_duration_s=settings.line_min_duration_s,
        line_min_length_m=settings.line_min_length_m,
        line_buffer_m=settings.line_buffer_m,
    )
    try:
        if settings.survey_selection == "all_valid":
            from mining_pipeline.core.magnetics.measurements import (
                observations_from_paths,
                select_measurements,
            )

            frames, detected, records = select_measurements(
                frames, settings, dem_path=dem_path, deduplicate=False
            )
            lines = _assign_spatial_blocks(
                detected, maximum_distance_m=settings.line_buffer_m * 3.25
            )
            observations = observations_from_paths(frames, lines, settings.target_epsg)
            lines = lines.drop(columns=["selection_start_row", "selection_end_row"])
            source_axes = {}
            _record_selection(selection_metrics, records)
        else:
            source_axes = _source_axes(gps, extra, settings, legacy)
            gps = {source: gps[source] for source in source_axes}
            detected = [
                _detect_source_lines(source, gps[source], source_axes[source], legacy)
                for source in gps
            ]
            detected = [frame for frame in detected if not frame.empty]
            if not detected:
                raise MagneticCampaignError("no valid production lines survived flight-geometry QA")
            lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat(detected, ignore_index=True),
                geometry="geometry",
                crs=f"EPSG:{settings.target_epsg}",
            )
            lines = _assign_spatial_blocks(lines, maximum_distance_m=settings.line_buffer_m * 3.25)
            lines = classify_line_roles(lines, settings.line_heading_tolerance_deg)
            observations = _production_observations(
                frames,
                gps,
                lines,
                settings.target_epsg,
                settings=legacy,
            )
        observations["sampling_rate_hz"] = 10.0
        lines["sampling_rate_hz"] = 10.0
        for source, frame in extra.items():
            owned_lines = lines.source_stem.eq(source)
            owned = observations.line_id.isin(lines.loc[owned_lines, "line_id"])
            cadence = frame.timestamp.sort_values().diff().dt.total_seconds()
            rate = 1 / float(cadence[cadence > 0].median())
            observations.loc[owned, "source_file"] = source
            observations.loc[owned, "sampling_rate_hz"] = rate
            lines.loc[owned_lines, "sampling_rate_hz"] = rate
    except Exception as exc:
        if isinstance(exc, MagneticCampaignError):
            raise
        raise MagneticCampaignError(str(exc)) from exc
    return observations, lines, frames, gps, source_axes


def _detect_source_lines(source, gps, axis_deg: float, settings: LineDetectionSettings):
    """Detect lines without allowing broad turn headings to merge clean traverses."""

    heading_tolerances = tuple(
        dict.fromkeys(
            value
            for value in (
                settings.line_heading_tolerance_deg,
                15.0,
                8.0,
                5.0,
                3.0,
            )
            if value <= settings.line_heading_tolerance_deg
        )
    )
    for tolerance in heading_tolerances:
        trial = replace(settings, line_heading_tolerance_deg=tolerance)
        lines = _detect_production_lines({source: gps}, axis_deg, settings.target_epsg, trial)
        if not lines.empty:
            lines["line_acceptance"] = (
                "CONFIGURED"
                if tolerance == settings.line_heading_tolerance_deg
                else "STRICT_HEADING_SEGMENTATION"
            )
            lines["heading_tolerance_deg"] = tolerance
            return lines

    relaxed = replace(
        settings,
        line_min_duration_s=min(settings.line_min_duration_s, 120.0),
        line_min_length_m=min(settings.line_min_length_m, 500.0),
    )
    for tolerance in heading_tolerances:
        trial = replace(relaxed, line_heading_tolerance_deg=tolerance)
        lines = _detect_production_lines({source: gps}, axis_deg, settings.target_epsg, trial)
        if not lines.empty:
            lines["line_acceptance"] = "PROVISIONAL_SHORT_LINE"
            lines["heading_tolerance_deg"] = tolerance
            return lines
    return _detect_production_lines({source: gps}, axis_deg, settings.target_epsg, settings)


def source_labels(sources) -> dict[Path, str]:
    """A unique, readable name per flight, because the stem alone is not one.

    MagArrow writes the same filenames on every flight of every day - ``SRVY0-ACQU1.magdata`` and
    its siblings - and the campaign keeps them apart only by the dated folder they sit in. At
    Khetsuu Khutul one stem repeats across fourteen days. Keying a flight by its stem therefore
    silently collapses those fourteen into one: the last read wins, the rest never reach line
    detection, and the survey arrives at the inversion as a scatter of disconnected days that no
    longer has enough lines in any block to invert.

    The label is the shortest tail of the path that is unique across the campaign, so a
    campaign with distinct filenames is unaffected and one with repeats gains only the dated
    folder it needed all along.
    """

    paths = [Path(source) for source in sources]
    depth = 1
    while depth <= 6:
        labels = {path: "/".join(path.parts[-depth:]) for path in paths}
        trimmed = {path: label.removesuffix(path.suffix) for path, label in labels.items()}
        if len(set(trimmed.values())) == len(paths):
            return trimmed
        depth += 1
    return {path: str(path) for path in paths}


def _assign_spatial_blocks(lines, *, maximum_distance_m: float):
    from shapely import STRtree

    result = lines.copy().reset_index(drop=True)
    parents = list(range(len(result)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def join(left: int, right: int) -> None:
        a, b = root(left), root(right)
        if a != b:
            parents[b] = a

    geometries = result.geometry.to_numpy()
    index = STRtree(geometries)
    for left, geometry in enumerate(geometries):
        for right in index.query(geometry, predicate="dwithin", distance=maximum_distance_m):
            if right > left:
                join(left, int(right))
    components: dict[int, list[int]] = {}
    for index in range(len(result)):
        components.setdefault(root(index), []).append(index)
    ordered = sorted(
        components.values(),
        key=lambda indices: tuple(result.geometry.iloc[indices].total_bounds[:2]),
    )
    block_by_index = {
        index: block_number
        for block_number, indices in enumerate(ordered, start=1)
        for index in indices
    }
    result["block_id"] = [f"MAG-B{block_by_index[index]:02d}" for index in result.index]
    result["cross_coordinate_m"] = np.nan
    for _block_id, indices in result.groupby("block_id", sort=False).groups.items():
        part = result.loc[indices]
        axis = line_axis(part)
        # A block of paths without an axis (isolated points) has no across-line direction: its
        # paths keep no cross coordinate or spacing and are ordered by their start times.
        if math.isnan(axis):
            continue
        axis = math.radians(axis)
        normal = np.array((-math.cos(axis), math.sin(axis)))
        centres = np.column_stack((part.geometry.centroid.x, part.geometry.centroid.y))
        result.loc[indices, "cross_coordinate_m"] = centres @ normal
    result = result.sort_values(["block_id", "cross_coordinate_m", "start_utc"], ignore_index=True)
    result["line_id"] = [f"MAG-L{index:03d}" for index in range(1, len(result) + 1)]
    result["spacing_from_previous_m"] = result.groupby("block_id")["cross_coordinate_m"].diff()
    return result


def _line_tie_crossovers(lines, observations, *, height_tolerance_m: float, start_index: int):
    """Ties and crossovers from the tie-role lines of :func:`survey_lines.classify_line_roles`.

    Each tie is crossed with the production lines of its own block, from the readings both
    lines hold at the crossing, as a tie found in a flight's GPS track is.
    """

    import geopandas as gpd

    tie_rows = []
    rows: list[dict] = []
    production = lines.loc[lines["line_role"].ne("tie")]
    for tie in lines.loc[lines["line_role"].eq("tie")].itertuples():
        points = observations.loc[observations["line_id"].eq(tie.line_id)]
        crossed = production.loc[production["block_id"].eq(tie.block_id)]
        rows.extend(
            _geometric_crossovers(
                str(tie.line_id),
                points,
                crossed,
                observations,
                False,
                start_index + len(rows),
                height_tolerance_m=height_tolerance_m,
            )
        )
        tie_rows.append(
            {
                "tie_id": str(tie.line_id),
                "source_stem": str(tie.source_stem),
                "start_utc": tie.start_utc,
                "end_utc": tie.end_utc,
                "length_m": float(tie.length_m),
                "production_lines_crossed": int(
                    sum(tie.geometry.intersects(item) for item in crossed.geometry)
                ),
                "qa_only": False,
                "geometry": tie.geometry,
            }
        )
    ties = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        tie_rows,
        columns=[
            "tie_id",
            "source_stem",
            "start_utc",
            "end_utc",
            "length_m",
            "production_lines_crossed",
            "qa_only",
            "geometry",
        ],
        geometry="geometry",
        crs=lines.crs,
    )
    crossovers = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, columns=_CROSSOVER_COLUMNS, geometry="geometry", crs=lines.crs
    )
    return ties, crossovers


def _record_selection(metrics, records):
    if metrics is not None:
        combined = json.loads(metrics.get("measurement_selection_sources", "[]")) + records
        metrics["measurement_selection_sources"] = json.dumps(combined)
        metrics["below_minimum_terrain_clearance_removed"] = sum(
            record["below_minimum_terrain_clearance"] for record in combined
        )


def _normalized_geometry(
    inputs: CampaignInputs,
    settings: CampaignSettings,
    *,
    normalized,
    reserved_lines=(),
    reserved_blocks=(),
    dem_path=None,
    selection_metrics=None,
):
    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString, Point

    from mining_pipeline.core.magnetics.measurements import usable_readings

    labels = source_labels([s.source for s in normalized.sources])
    frames = []
    if settings.survey_selection == "all_valid":
        from mining_pipeline.core.magnetics.measurements import filter_measurements

        navigation = {}
        for source in normalized.assigned_sources:
            frame = source.navigation_frame()
            frame["LocationSource"] = frame.LocationSource.fillna("G")
            navigation[labels[source.source]] = frame
        selected, records = filter_measurements(
            navigation,
            settings,
            dem_path=dem_path if dem_path is not None and dem_path.is_file() else None,
            deduplicate=False,
        )
        _record_selection(selection_metrics, records)
        for source in normalized.assigned_sources:
            label = labels[source.source]
            selected_frame = selected.get(label, navigation[label].iloc[:0])
            frames.append(
                source.observations.loc[selected_frame.index].assign(
                    source_file=label,
                    gps_altitude_m=selected_frame.Altitude,
                    geoid_separation_m=selected_frame.geoid_separation_m,
                    speed_knots=selected_frame.SpeedOverGround,
                )
            )
    else:
        frames = [
            s.observations.assign(source_file=labels[s.source]) for s in normalized.assigned_sources
        ]
    if not frames:
        raise MagneticCampaignError("no observations with supplied line IDs")
    frame = pd.concat(frames, ignore_index=True)
    collision = frame.groupby("line_id").source_id.nunique().gt(1)
    owned = frame.line_id.isin(collision[collision].index)
    frame.loc[owned, "line_id"] = (
        "SOURCE_" + frame.loc[owned, "source_id"].str[:12] + "_" + frame.loc[owned, "line_id"]
    )
    frame.loc[frame.line_id.isin(reserved_lines), "line_id"] = (
        "SUPPLIED_" + frame.loc[frame.line_id.isin(reserved_lines), "line_id"]
    )
    frame["block_id"] = frame.block_id.fillna("MAG-B01")
    frame.loc[frame.block_id.isin(reserved_blocks), "block_id"] = (
        "SUPPLIED_" + frame.loc[frame.block_id.isin(reserved_blocks), "block_id"]
    )
    frame = frame.loc[
        usable_readings(
            frame,
            time="timestamp_utc",
            field="mag_nt",
            quality="mag_valid",
            latitude="latitude",
            longitude="longitude",
        )
    ].copy()
    frame["line_kind"] = frame.line_kind.fillna("production")
    required = {"line_id", "latitude", "longitude", "timestamp_utc", "mag_nt"}
    missing = required - set(frame.columns)
    if missing:
        raise MagneticCampaignError(
            f"normalized survey input is missing production fields: {sorted(missing)}"
        )
    frame = frame.dropna(subset=list(required))
    all_points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame,
        geometry=gpd.points_from_xy(frame["longitude"], frame["latitude"]),
        crs="EPSG:4326",
    ).to_crs(epsg=settings.target_epsg)
    all_points["line_kind"] = all_points.get("line_kind", "production")
    tie_points = all_points[all_points["line_kind"].astype(str).str.casefold().eq("tie")].copy()
    observations = all_points.drop(index=tie_points.index).copy()
    observations["easting_m"] = observations.geometry.x
    observations["northing_m"] = observations.geometry.y
    observations["block_id"] = observations.get("block_id", "MAG-B01")
    rows = []
    for line_id, part in observations.sort_values("timestamp_utc").groupby("line_id"):
        coordinates = [(point.x, point.y) for point in part.geometry]
        geometry = Point(coordinates[0]) if len(set(coordinates)) == 1 else LineString(coordinates)
        dx = coordinates[-1][0] - coordinates[0][0]
        dy = coordinates[-1][1] - coordinates[0][1]
        rows.append(
            {
                "line_id": line_id,
                "block_id": str(part["block_id"].iloc[0]),
                "source_stem": str(part["source_file"].iloc[0]),
                "start_utc": str(part["timestamp_utc"].min()),
                "end_utc": str(part["timestamp_utc"].max()),
                "length_m": geometry.length,
                "azimuth_deg": math.degrees(math.atan2(dx, dy)) % 360,
                "direction": "N" if dy >= 0 else "S",
                "spacing_from_previous_m": np.nan,
                "geometry": geometry,
            }
        )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows,
        columns=[
            "line_id",
            "block_id",
            "source_stem",
            "start_utc",
            "end_utc",
            "length_m",
            "azimuth_deg",
            "direction",
            "spacing_from_previous_m",
            "geometry",
        ],
        geometry="geometry",
        crs=observations.crs,
    )
    if settings.survey_selection == "all_valid":
        lines["line_acceptance"] = "ALL_VALID_MEASUREMENTS"
        lines["geometry_role"] = "SUPPLIED_PATH"
    return observations, lines, tie_points


def _normalized_tie_crossovers(tie_points, lines, observations, *, height_tolerance_m=0.0):
    import geopandas as gpd
    from shapely.geometry import LineString

    tie_rows = []
    crossover_rows = []
    for tie_id, points in tie_points.sort_values("timestamp_utc").groupby("line_id"):
        if len(points) < 2:
            continue
        geometry = LineString((point.x, point.y) for point in points.geometry)
        tie_rows.append(
            {
                "tie_id": tie_id,
                "source_stem": str(points["source_file"].iloc[0]),
                "start_utc": points["timestamp_utc"].min(),
                "end_utc": points["timestamp_utc"].max(),
                "length_m": geometry.length,
                "production_lines_crossed": int(
                    sum(geometry.intersects(item) for item in lines.geometry)
                ),
                "qa_only": False,
                "geometry": geometry,
            }
        )
        crossover_rows.extend(
            _geometric_crossovers(
                str(tie_id),
                points,
                lines,
                observations,
                False,
                len(crossover_rows),
                height_tolerance_m=height_tolerance_m,
            )
        )
    ties = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        tie_rows,
        columns=[
            "tie_id",
            "source_stem",
            "start_utc",
            "end_utc",
            "length_m",
            "production_lines_crossed",
            "qa_only",
            "geometry",
        ],
        geometry="geometry",
        crs=lines.crs,
    )
    crossovers = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        crossover_rows,
        columns=_CROSSOVER_COLUMNS,
        geometry="geometry",
        crs=lines.crs,
    )
    return ties, crossovers


def _noise_metrics(lines, observations, exports: tuple[ExportSet, ...], labels=None):
    import pandas as pd

    labels = labels if labels is not None else source_labels([item.source for item in exports])
    hundred = {labels[Path(item.source)]: item.parquet_100hz for item in exports}
    result = lines.copy()
    result["noise_10hz_nt"] = np.nan
    result["noise_100hz_nt"] = np.nan
    result["observations_100hz"] = 0
    for source, source_lines in result.groupby("source_stem", sort=False):
        path = hundred.get(source)
        frame = read_export(path) if path is not None else None
        for line in source_lines.itertuples():
            ten = observations.loc[observations["line_id"].eq(line.line_id), "mag_nt"].to_numpy(
                float
            )
            if frame is None:
                values = np.array([], dtype=float)
            else:
                start, end = pd.Timestamp(line.start_utc), pd.Timestamp(line.end_utc)
                values = frame.loc[
                    frame["timestamp_utc"].between(start, end)
                    & frame["mag_valid"].eq(1)
                    & frame["mag_nt"].notna(),
                    "mag_nt",
                ].to_numpy(float)
            result.loc[line.Index, "noise_10hz_nt"] = _fourth_difference_noise(ten)
            result.loc[line.Index, "noise_100hz_nt"] = _fourth_difference_noise(values)
            result.loc[line.Index, "observations_100hz"] = len(values)
    return result


def _tie_crossovers(frames, gps_frames, lines, observations, source_axes, settings):
    import geopandas as gpd
    from pyproj import Transformer
    from shapely.geometry import LineString

    if not gps_frames:
        empty = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=["geometry"], geometry="geometry", crs=lines.crs
        )
        return empty, empty.copy()
    transformer = Transformer.from_crs(4326, settings.target_epsg, always_xy=True)
    tie_rows = []
    tie_samples = []
    for source, gps in gps_frames.items():
        usable = gps.dropna(
            subset=["timestamp", "Latitude", "Longitude", "Track", "SpeedOverGround"]
        ).reset_index(drop=True)
        axis = source_axes[source] if isinstance(source_axes, dict) else source_axes
        axial_delta = np.abs(((usable["Track"].to_numpy(float) - axis + 90) % 180) - 90)
        perpendicular = np.abs(axial_delta - 90.0) <= settings.line_heading_tolerance_deg
        speed = (
            usable["SpeedOverGround"]
            .between(
                settings.production_speed_min_knots,
                15.0,
            )
            .to_numpy()
        )
        for start_index, end_index in _true_groups(
            usable["timestamp"], perpendicular & speed, max_gap_s=14.0
        ):
            segment = usable.iloc[start_index : end_index + 1]
            if len(segment) < 2:
                continue
            duration = (
                segment["timestamp"].iloc[-1] - segment["timestamp"].iloc[0]
            ).total_seconds()
            x, y = transformer.transform(
                segment["Longitude"].to_numpy(float),
                segment["Latitude"].to_numpy(float),
            )
            geometry = LineString(zip(x, y, strict=True))
            crossed = sum(geometry.intersects(item) for item in lines.geometry)
            if duration < 45 or geometry.length < 500 or crossed < 2:
                continue
            tie_id = f"MAG-T{len(tie_rows) + 1:03d}"
            qa_only = bool(float(segment["SpeedOverGround"].median()) > 12.0)
            tie_rows.append(
                {
                    "tie_id": tie_id,
                    "source_stem": source,
                    "start_utc": segment["timestamp"].iloc[0],
                    "end_utc": segment["timestamp"].iloc[-1],
                    "length_m": geometry.length,
                    "production_lines_crossed": crossed,
                    "qa_only": qa_only,
                    "geometry": geometry,
                }
            )
            raw = frames[source]
            part = raw[
                raw["timestamp"].between(
                    segment["timestamp"].iloc[0], segment["timestamp"].iloc[-1]
                )
                & raw["MagValid"].eq(1)
                & raw["Mag"].notna()
            ].copy()
            # The receiver gives a height once a second and the magnetometer reads ten times a
            # second, so most readings carry none. Without heights taken at their own times, as
            # the production lines' readings are, every crossover of a tie flown within a
            # production flight was kept for QA only: at Sant 2 four of the five ties.
            if "Altitude" in gps and gps["Altitude"].notna().any() and not part.empty:
                part["gps_altitude_m"] = _at_fix_times(gps, "Altitude", part["timestamp"])
            tie_samples.append((tie_id, qa_only, part))
    ties = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        tie_rows,
        columns=[
            "tie_id",
            "source_stem",
            "start_utc",
            "end_utc",
            "length_m",
            "production_lines_crossed",
            "qa_only",
            "geometry",
        ],
        geometry="geometry",
        crs=lines.crs,
    )
    rows = []
    for tie_id, qa_only, frame in tie_samples:
        points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            frame,
            geometry=gpd.points_from_xy(frame["Longitude"], frame["Latitude"]),
            crs="EPSG:4326",
        ).to_crs(lines.crs)
        rows.extend(
            _geometric_crossovers(
                tie_id,
                points,
                lines,
                observations,
                qa_only,
                len(rows),
                height_tolerance_m=float(getattr(settings, "crossover_height_tolerance_m", 0.0)),
            )
        )
    crossovers = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows,
        columns=_CROSSOVER_COLUMNS,
        geometry="geometry",
        crs=lines.crs,
    )
    return ties, crossovers


def _crossover_profile(points):
    """A line's readings in time order with their track, or ``None`` when it crosses nothing."""

    import pandas as pd

    aliases = {
        "timestamp": "timestamp_utc",
        "Mag": "mag_nt",
        "Altitude": "gps_altitude_m",
        "Track": "track_deg",
    }
    points = points.rename(
        columns={key: value for key, value in aliases.items() if value not in points}
    )
    points = points.copy()
    points["timestamp_utc"] = pd.to_datetime(points["timestamp_utc"], utc=True, format="mixed")
    points = points.sort_values("timestamp_utc")
    if len(points) < 2 or points["timestamp_utc"].isna().any():
        return None
    if not np.isfinite(points["mag_nt"].to_numpy(float)).all():
        return None
    track = Track(points.geometry.x, points.geometry.y)
    if track.path is None:
        return None
    return points, track


def _interpolate_crossover(profile, side, position, inverse):
    """The readings interpolated to ``position``, which lies at ``side`` along the profile."""

    import pandas as pd

    points, track = profile
    left, fraction = side.segment, side.fraction
    span = track.travelled[left + 1] - track.travelled[left]
    first, second = points.iloc[left], points.iloc[left + 1]
    moment = first.timestamp_utc + (second.timestamp_utc - first.timestamp_utc) * fraction
    longitude, latitude = inverse.transform(position.x, position.y)
    row = {
        "timestamp_utc": moment,
        "longitude": longitude,
        "latitude": latitude,
        "geometry": position,
    }
    for column in ("mag_nt", "gps_altitude_m", "track_deg"):
        a = float(first.get(column, np.nan))
        b = float(second.get(column, np.nan))
        if fraction == 0 or fraction == 1:
            row[column] = a if fraction == 0 else b
            continue
        difference = ((b - a + 180) % 360) - 180 if column == "track_deg" else b - a
        row[column] = a + fraction * difference
    return pd.Series(row), float(span), (1 - fraction) ** 2 + fraction**2


#: How close a crossing must lie to the line's stored geometry to count as on the line. The
#: stored line is rebuilt from the flight's GPS track and clipped to the licence, and it sits
#: centimetres off the polyline of the line's own readings; a crossing in a clipped-out gap is
#: metres away from it.
_ON_LINE_TOLERANCE_M = 0.1


def _geometric_crossovers(
    tie_id, tie_points, lines, observations, qa_only, start_index, *, height_tolerance_m=0.0
):
    """Crossovers of one tie with ``lines``, each compared at a common position.

    Two readings at one position but different heights see different fields. A crossover counts
    as levelling evidence only when the heights agree to within ``height_tolerance_m``; beyond
    it, or with a height unknown, it is kept for QA only.
    """

    from pyproj import Transformer
    from shapely.geometry import Point

    tie_profile = _crossover_profile(tie_points)
    if tie_profile is None:
        return []
    inverse = Transformer.from_crs(lines.crs, 4326, always_xy=True)
    tie_noise = _fourth_difference_noise(tie_profile[0]["mag_nt"].to_numpy(float))
    rows = []
    for line in lines.itertuples():
        profile = _crossover_profile(observations.loc[observations["line_id"].eq(line.line_id)])
        if profile is None:
            continue
        for crossing in track_crossings(profile[1], tie_profile[1]):
            position = Point(crossing.x, crossing.y)
            if line.geometry.distance(position) > _ON_LINE_TOLERANCE_M:
                continue
            line_point, line_span, line_weight = _interpolate_crossover(
                profile, crossing.first, position, inverse
            )
            tie_point, tie_span, tie_weight = _interpolate_crossover(
                tie_profile, crossing.second, position, inverse
            )
            separation = abs(line_point.gps_altitude_m - tie_point.gps_altitude_m)
            if not np.isfinite(separation):
                support = "unknown_height_comparison"
            elif separation <= 1e-6:
                support = "common_position_and_height"
            elif separation <= height_tolerance_m:
                support = "height_within_tolerance"
            else:
                support = "different_height_comparison"
            line_noise = float(getattr(line, "noise_100hz_nt", np.nan))
            uncertainty = math.sqrt(
                np.nan_to_num(line_noise, nan=1.0) ** 2 * line_weight
                + np.nan_to_num(tie_noise, nan=1.0) ** 2 * tie_weight
            )
            row = _crossover_row(
                f"MAG-X{start_index + len(rows) + 1:03d}",
                line.line_id,
                tie_id,
                line_point,
                tie_point,
                max(uncertainty, 0.01),
                qa_only or support not in {"common_position_and_height", "height_within_tolerance"},
            )
            row.update(
                {
                    "line_interpolation_span_m": line_span,
                    "tie_interpolation_span_m": tie_span,
                    "height_separation_m": separation,
                    "support_status": support,
                    "uncertainty_basis": "interpolated sensor noise; interpolation and "
                    "position uncertainty unquantified; the height-separation term is added "
                    "once the levelled field's vertical gradient is known",
                }
            )
            rows.append(row)
    return rows


def _crossover_row(identifier, line_id, tie_id, line_point, tie_point, uncertainty, qa_only):
    line_mag = float(_value(line_point, "mag_nt", "Mag"))
    tie_mag = float(_value(tie_point, "mag_nt", "Mag"))
    line_altitude = float(_value(line_point, "gps_altitude_m", "Altitude", default=np.nan))
    return {
        "crossover_id": identifier,
        "line_a": line_id,
        "line_b": tie_id,
        "line_mag_nt": line_mag,
        "tie_mag_nt": tie_mag,
        "residual_nt": line_mag - tie_mag,
        "uncertainty_nt": uncertainty,
        "noise_uncertainty_nt": uncertainty,
        "qa_only": qa_only,
        "line_timestamp_utc": _value(line_point, "timestamp_utc", "timestamp"),
        "tie_timestamp_utc": _value(tie_point, "timestamp_utc", "timestamp"),
        "line_latitude": float(_value(line_point, "latitude", "Latitude")),
        "line_longitude": float(_value(line_point, "longitude", "Longitude")),
        "tie_latitude": float(_value(tie_point, "latitude", "Latitude")),
        "tie_longitude": float(_value(tie_point, "longitude", "Longitude")),
        "line_altitude_m": line_altitude,
        "tie_altitude_m": float(_value(tie_point, "gps_altitude_m", "Altitude", default=np.nan)),
        "line_track_deg": float(_value(line_point, "track_deg", "Track", default=np.nan)),
        "tie_track_deg": float(_value(tie_point, "track_deg", "Track", default=np.nan)),
        "geometry": tie_point.geometry,
    }


def _value(row, *names, default=None):
    for name in names:
        if name in row.index and row[name] is not None:
            value = row[name]
            if not (isinstance(value, float) and np.isnan(value)):
                return value
    return default


def _finite_median(values) -> float:
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    return float(np.median(finite)) if finite.size else float("nan")


def _apply_precision_navigation(observations, lines, paths, settings: CampaignSettings):
    import geopandas as gpd
    import pandas as pd
    from pyproj import Transformer
    from shapely.geometry import LineString

    frames = []
    for path in paths:
        raw = (
            pd.read_parquet(path)
            if path.suffix.casefold() == ".parquet"
            else pd.read_csv(path, sep="\t" if path.suffix.casefold() == ".txt" else ",")
        )
        aliases = {
            str(column).strip().casefold().replace("_", ""): column for column in raw.columns
        }

        def field(*names, _aliases=aliases, _raw=raw):
            for name in names:
                column = _aliases.get(name.casefold().replace("_", ""))
                if column is not None:
                    return _raw[column]
            return pd.Series(np.nan, index=_raw.index)

        timestamp = field("timestamp_utc", "timestamp")
        if timestamp.isna().all() and "Date" in raw and "Time" in raw:
            timestamp = raw["Date"].astype(str) + " " + raw["Time"].astype(str)
        sensor_latitude = field("sensor_latitude")
        sensor_longitude = field("sensor_longitude")
        sensor_altitude = field("sensor_altitude_m", "sensor_elevation_m")
        explicit_columns = not (
            sensor_latitude.isna().all()
            or sensor_longitude.isna().all()
            or sensor_altitude.isna().all()
        )
        if not explicit_columns:
            sensor_latitude = field("latitude", "lat")
            sensor_longitude = field("longitude", "lon", "long")
            sensor_altitude = field("gps_altitude_m", "altitude", "elevation_m")
        role = field("position_role", "trajectory_role").astype("string").str.casefold()
        applied = field("sensor_offset_applied")
        applied = applied.astype("string").str.casefold().isin({"1", "true", "yes", "sensor"})
        explicit = (
            pd.Series(explicit_columns, index=raw.index) | role.eq("sensor").fillna(False) | applied
        )
        frames.append(
            pd.DataFrame(
                {
                    "timestamp_utc": pd.to_datetime(
                        timestamp, utc=True, errors="coerce", format="mixed"
                    ),
                    "nav_latitude": pd.to_numeric(sensor_latitude, errors="coerce"),
                    "nav_longitude": pd.to_numeric(sensor_longitude, errors="coerce"),
                    "nav_altitude_m": pd.to_numeric(sensor_altitude, errors="coerce"),
                    "sensor_position_explicit": explicit,
                }
            )
        )
    navigation = pd.concat(frames, ignore_index=True).dropna(
        subset=["timestamp_utc", "nav_latitude", "nav_longitude"]
    )
    if navigation.empty:
        raise MagneticCampaignError("precision-navigation files contain no usable UTC coordinates")
    navigation = (
        navigation.sort_values("timestamp_utc")
        .groupby("timestamp_utc", as_index=False)
        .agg(
            nav_latitude=("nav_latitude", "median"),
            nav_longitude=("nav_longitude", "median"),
            nav_altitude_m=("nav_altitude_m", "median"),
            sensor_position_explicit=("sensor_position_explicit", "all"),
        )
    )
    query = observations[["timestamp_utc"]].copy()
    query["_row_order"] = np.arange(len(query))
    query["timestamp_utc"] = pd.to_datetime(
        query["timestamp_utc"], utc=True, errors="coerce", format="mixed"
    )
    matched = pd.merge_asof(
        query.sort_values("timestamp_utc"),
        navigation,
        on="timestamp_utc",
        direction="nearest",
        tolerance=pd.Timedelta(seconds=settings.navigation_tolerance_s),
    ).sort_values("_row_order")
    valid = matched[["nav_latitude", "nav_longitude"]].notna().all(axis=1).to_numpy()
    coverage = float(np.mean(valid))
    transformer = Transformer.from_crs(4326, settings.target_epsg, always_xy=True)
    nav_x = np.full(len(matched), np.nan)
    nav_y = np.full(len(matched), np.nan)
    nav_x[valid], nav_y[valid] = transformer.transform(
        matched.loc[valid, "nav_longitude"].to_numpy(float),
        matched.loc[valid, "nav_latitude"].to_numpy(float),
    )
    horizontal = np.hypot(
        nav_x[valid] - observations.geometry.x.to_numpy()[valid],
        nav_y[valid] - observations.geometry.y.to_numpy()[valid],
    )
    onboard_altitude = observations["gps_altitude_m"].to_numpy(float)
    nav_altitude = matched["nav_altitude_m"].to_numpy(float)
    vertical_valid = valid & np.isfinite(onboard_altitude) & np.isfinite(nav_altitude)
    vertical = np.abs(nav_altitude[vertical_valid] - onboard_altitude[vertical_valid])
    explicit = (
        coverage == 1.0
        and bool(matched.loc[valid, "sensor_position_explicit"].all())
        and bool(np.isfinite(nav_altitude[valid]).all())
    )
    result = observations.copy()
    rebuilt = lines.copy()
    if explicit:
        result["onboard_latitude"] = result["latitude"]
        result["onboard_longitude"] = result["longitude"]
        result["onboard_altitude_m"] = result["gps_altitude_m"]
        result["latitude"] = matched["nav_latitude"].to_numpy(float)
        result["longitude"] = matched["nav_longitude"].to_numpy(float)
        result["gps_altitude_m"] = nav_altitude
        result = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            result.drop(columns="geometry"),
            geometry=gpd.points_from_xy(result["longitude"], result["latitude"]),
            crs="EPSG:4326",
        ).to_crs(epsg=settings.target_epsg)
        result["easting_m"] = result.geometry.x
        result["northing_m"] = result.geometry.y
        geometries = {
            line_id: LineString(
                (point.x, point.y) for point in part.sort_values("timestamp_utc").geometry
            )
            for line_id, part in result.groupby("line_id")
            if len(part) >= 2
        }
        rebuilt = rebuilt[rebuilt["line_id"].isin(geometries)].copy()
        rebuilt["geometry"] = rebuilt["line_id"].map(geometries)
        rebuilt["length_m"] = rebuilt.geometry.length
    metrics = {
        "navigation_files": len(paths),
        "navigation_match_fraction": coverage,
        "navigation_sensor_position_applied": explicit,
        "navigation_horizontal_delta_median": (
            float(np.median(horizontal)) if horizontal.size else float("nan")
        ),
        "navigation_horizontal_delta_p95": (
            float(np.percentile(horizontal, 95)) if horizontal.size else float("nan")
        ),
        "navigation_vertical_delta_median": (
            float(np.median(vertical)) if vertical.size else float("nan")
        ),
    }
    return result, rebuilt, metrics


def target_coverage_evidence(
    targets, coverage, production: bool
) -> dict[str, dict[str, float | str | bool]]:
    """Each target's share of area inside the survey's coverage, by ``target_id``: geometric
    overlap with the union of the acquisition footprints, interpreted as covered only for a
    production campaign. Not survey resolution or model support."""

    if targets is None or targets.empty:
        return {}
    crs = coverage.crs
    if (
        crs is None
        or not crs.is_projected
        or len(crs.axis_info) < 2
        or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2])
    ):
        raise MagneticCampaignError("Magnetic coverage requires a declared projected CRS in metres")
    if targets.crs is None:
        raise MagneticCampaignError("Magnetic coverage targets require a declared CRS")
    if (
        "target_id" not in targets
        or targets["target_id"].isna().any()
        or targets["target_id"].astype(str).str.strip().eq("").any()
        or targets["target_id"].astype(str).duplicated().any()
    ):
        raise MagneticCampaignError(
            "Magnetic coverage targets require unique nonempty target_id values"
        )
    if targets.crs != coverage.crs:
        targets = targets.to_crs(coverage.crs)
    for label, geometries in (("targets", targets.geometry), ("coverage", coverage.geometry)):
        if any(
            geometry is None
            or geometry.geom_type not in {"Polygon", "MultiPolygon"}
            or geometry.is_empty
            or not geometry.is_valid
            or not np.isfinite(geometry.area)
            or geometry.area <= 0
            for geometry in geometries
        ):
            raise MagneticCampaignError(
                f"Magnetic {label} must contain valid nonempty polygons with finite positive area"
            )
    observed = coverage.geometry.union_all()
    evidence = {}
    for row in targets.itertuples():
        target_area = float(row.geometry.area)
        overlap_area = min(target_area, float(row.geometry.intersection(observed).area))
        evidence[str(row.target_id)] = {
            "target_area_m2": target_area,
            "overlap_area_m2": overlap_area,
            "coverage_fraction": overlap_area / target_area,
            "processing_production": bool(production),
            "interpreted_coverage": bool(production and overlap_area > 0),
            "area_crs": crs.to_string(),
            "support_basis": "geometric overlap with the union of survey_coverage magnetic "
            "acquisition footprints; not survey resolution, model support or general geophysics completion",
        }
    return evidence
