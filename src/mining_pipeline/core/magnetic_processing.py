"""Reproducible processing for native Geometrics MagArrow trial acquisitions."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import shutil
import subprocess
import tempfile
import warnings
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core import processed_geophysics, vector_io
from mining_pipeline.products import magnetic_trial

if TYPE_CHECKING:
    from mining_pipeline.core.magnetics.support import CampaignSupport


class MagneticProcessingError(RuntimeError):
    """The configured magnetic acquisition cannot produce a defensible trial package."""


@dataclass(frozen=True)
class MagneticTrialSettings:
    target_epsg: int
    grid_spacing_m: float = 10.0
    block_reduce_m: float = 10.0
    equivalent_source_depth_m: float = 50.0
    equivalent_source_damping: float = 1.0
    production_speed_min_knots: float = 3.0
    production_speed_max_knots: float = 9.0
    fast_tie_speed_min_knots: float = 12.0
    line_heading_tolerance_deg: float = 25.0
    line_min_duration_s: float = 240.0
    line_min_length_m: float = 900.0
    line_buffer_m: float = 35.0


@dataclass(frozen=True)
class MagneticTrialResult:
    output_dir: Path
    source_files: tuple[Path, ...]
    exports_10hz: tuple[Path, ...]
    exports_100hz: tuple[Path, ...]
    geopackage: Path
    rasters: tuple[Path, ...]
    qaqc_workbook: Path
    report: Path
    map_pdf: Path
    qgis_project: Path
    manifest: Path
    production_line_count: int
    production_observation_count: int
    crossover_count: int
    invalid_record_count: int
    wmm_total_nt: float
    wmm_declination_deg: float
    wmm_inclination_deg: float
    inversion_ready: bool

    @property
    def outputs(self) -> tuple[Path, ...]:
        return (
            self.geopackage,
            *self.rasters,
            self.qaqc_workbook,
            self.report,
            self.map_pdf,
            self.qgis_project,
            self.manifest,
        )


@dataclass(frozen=True)
class _WmmField:
    total_nt: float
    declination_deg: float
    inclination_deg: float
    latitude: float
    longitude: float
    altitude_m: float
    date: str


_CSV_COLUMNS = (
    "Counter",
    "Date",
    "Time",
    "Latitude",
    "Longitude",
    "Mag",
    "MagValid",
    "CompassX",
    "CompassY",
    "CompassZ",
    "GyroscopeX",
    "GyroscopeY",
    "GyroscopeZ",
    "AccelerometerX",
    "AccelerometerY",
    "AccelerometerZ",
    "ImuTemperature",
    "Track",
    "LocationSource",
    "Hdop",
    "FixQuality",
    "SatellitesUsed",
    "Altitude",
    "HeightOverEllipsoid",
    "SpeedOverGround",
)


def run_magnetic_trial(
    *,
    source_root: Path,
    output_dir: Path,
    project_name: str,
    data_prefix: str,
    target_epsg: int,
    boundary,
    dem_path: Path | None,
    run_id: str,
    converter_path: Path | None = None,
    export_cache: Path | None = None,
    reuse_exports: bool = True,
    settings: MagneticTrialSettings | None = None,
) -> MagneticTrialResult:
    """Process every native file in one acquisition into a non-scoring Phase 10 trial."""

    source_root = Path(source_root)
    native_files = tuple(sorted(source_root.rglob("*.magdata")))
    if not native_files:
        raise MagneticProcessingError(f"no .magdata files found under {source_root}")
    if boundary is None or boundary.empty or boundary.crs is None:
        raise MagneticProcessingError("magnetic processing requires the authoritative boundary")

    settings = settings or MagneticTrialSettings(target_epsg=target_epsg)
    if settings.target_epsg != target_epsg:
        raise MagneticProcessingError("settings CRS does not match the requested target CRS")
    boundary = boundary.to_crs(epsg=target_epsg)
    boundary_union = _union_all(boundary.geometry)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    export_cache = Path(export_cache or output_dir.parent / "exports")
    export_cache.mkdir(parents=True, exist_ok=True)

    converter = discover_magarrow_converter(converter_path)
    exports_10hz, exports_100hz = export_magarrow_files(
        native_files,
        export_cache,
        converter,
        reuse=reuse_exports,
    )

    frames_10hz = {
        path.stem.removesuffix("_10Hz"): _read_converter_csv(path) for path in exports_10hz
    }
    gps_frames = {
        name: frame[frame["LocationSource"].eq("G")].copy() for name, frame in frames_10hz.items()
    }
    axis = _survey_axis(gps_frames, target_epsg, settings)
    lines = _detect_production_lines(gps_frames, axis, target_epsg, settings)
    if lines.empty:
        raise MagneticProcessingError("no production flight lines passed geometry and speed QA")
    observations = _production_observations(
        frames_10hz,
        gps_frames,
        lines,
        target_epsg,
        settings=settings,
    )
    if observations.empty:
        raise MagneticProcessingError("production lines were found but carried no valid readings")

    dem_note = "No elevation raster resolved; AGL was not calculated."
    if dem_path is not None and Path(dem_path).is_file():
        observations["terrain_m"] = _sample_raster(Path(dem_path), observations)
        observations["agl_m"] = observations["gps_altitude_m"] - observations["terrain_m"]
        dem_note = f"AGL sampled against {Path(dem_path).name}."
    else:
        observations["terrain_m"] = np.nan
        observations["agl_m"] = np.nan

    wmm = _wmm_field(observations)
    observations["wmm_total_nt"] = wmm.total_nt
    observations["tmi_residual_nt"] = observations["mag_nt"] - wmm.total_nt
    observations["diurnal_corrected"] = False
    observations["heading_compensated"] = False
    observations["levelled"] = False
    observations["processing_status"] = "PROVISIONAL_NON_SCORING"

    lines = _line_noise_metrics(lines, observations, exports_100hz)
    tie_line, crossovers = _crossover_qa(
        frames_10hz, gps_frames, lines, observations, target_epsg, settings
    )
    coverage, gaps = _coverage_layers(lines, boundary_union, settings)
    grids, transform = _grid_products(observations, lines, coverage, wmm, settings)
    rasters = magnetic_trial.write_rasters(
        output_dir, data_prefix, target_epsg, grids, transform, settings, wmm
    )

    source_rows = _source_rows(native_files, exports_10hz, exports_100hz, converter)
    readiness = _inversion_readiness(dem_path, crossovers)
    gpkg = magnetic_trial.write_geopackage(
        output_dir,
        data_prefix,
        observations,
        lines,
        coverage,
        gaps,
        tie_line,
        crossovers,
        source_rows,
        readiness,
    )
    workbook = magnetic_trial.write_qaqc_workbook(
        output_dir,
        data_prefix,
        observations,
        lines,
        crossovers,
        source_rows,
        readiness,
        grids,
        wmm,
        settings,
    )
    report = magnetic_trial.write_report(
        output_dir,
        project_name,
        data_prefix,
        run_id,
        observations,
        lines,
        crossovers,
        readiness,
        wmm,
        dem_note,
        settings,
    )
    map_pdf = magnetic_trial.write_map(
        output_dir,
        project_name,
        data_prefix,
        run_id,
        boundary,
        lines,
        coverage,
        gaps,
        tie_line,
        crossovers,
        target_epsg,
    )
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="You will likely lose important projection information.*",
            category=UserWarning,
        )
        project = magnetic_trial.write_qgis_project(
            output_dir, project_name, data_prefix, target_epsg, gpkg, rasters
        )

    invalid_count = sum(int((frame["MagValid"] != 1).sum()) for frame in frames_10hz.values())
    result_values: dict[str, Any] = {
        "format_version": "1.0.0",
        "generated_at": datetime.now(UTC).isoformat(),
        "run_id": run_id,
        "project": project_name,
        "status": "PROVISIONAL_NON_SCORING",
        "inversion_ready": False,
        "source_files": source_rows,
        "parameters": asdict(settings),
        "wmm": asdict(wmm),
        "counts": {
            "native_files": len(native_files),
            "production_lines": len(lines),
            "production_observations_10hz": len(observations),
            "crossovers": len(crossovers),
            "invalid_10hz_records": invalid_count,
        },
        "outputs": [path.name for path in (*rasters, gpkg, workbook, report, map_pdf, project)],
        "readiness": readiness.to_dict(orient="records"),
    }
    manifest = output_dir / f"{data_prefix}_Phase10_Magnetic_Trial_Manifest_v01.json"
    manifest.write_text(json.dumps(result_values, indent=2, default=str) + "\n", encoding="utf-8")

    return MagneticTrialResult(
        output_dir=output_dir,
        source_files=native_files,
        exports_10hz=exports_10hz,
        exports_100hz=exports_100hz,
        geopackage=gpkg,
        rasters=rasters,
        qaqc_workbook=workbook,
        report=report,
        map_pdf=map_pdf,
        qgis_project=project,
        manifest=manifest,
        production_line_count=len(lines),
        production_observation_count=len(observations),
        crossover_count=len(crossovers),
        invalid_record_count=invalid_count,
        wmm_total_nt=wmm.total_nt,
        wmm_declination_deg=wmm.declination_deg,
        wmm_inclination_deg=wmm.inclination_deg,
        inversion_ready=False,
    )


def resolve_registered_support(config, register) -> tuple[Any, Path | None]:
    """Resolve the registered boundary and terrain exactly as pipeline inputs bind them."""

    from mining_pipeline.core import raw_guard

    boundary_record = next(
        (record for record in register if record.no == config.boundary.input_no), None
    )
    if boundary_record is None:
        raise MagneticProcessingError("configured boundary input is absent from the register")
    dem_record = next(
        (
            record
            for record in register
            if "alos" in record.filename.casefold()
            and "dem" in record.filename.casefold()
            and record.filename.casefold().endswith((".tif", ".tiff"))
        ),
        None,
    )
    selected = [boundary_record]
    if dem_record is not None:
        selected.append(dem_record)
    index = raw_guard.registered_input_index(config.raw_root, selected)
    boundary_path = index.get(boundary_record.filename)
    if boundary_path is None:
        raise MagneticProcessingError(
            f"registered boundary does not resolve under {config.raw_root}: "
            f"{boundary_record.filename}"
        )
    boundary_source_epsg = config.boundary.source_epsg or config.crs.source_geographic_epsg
    boundary = vector_io.read_boundary(boundary_path, assume_epsg=boundary_source_epsg).to_crs(
        epsg=config.target_epsg
    )
    dem_path = index.get(dem_record.filename) if dem_record is not None else None
    return boundary, dem_path


def run_configured_phase10_trial(
    ctx, root: Path, boundary
) -> MagneticTrialResult | processed_geophysics.TmiSupportResult | CampaignSupport | None:
    from mining_pipeline.core.magnetics.support import load_campaign_support

    campaign = ctx.config.phase11_magnetic_deliverables_root
    if campaign is not None:
        return load_campaign_support(
            campaign,
            Path(root) / "09_Magnetics_Trial",
            target_epsg=ctx.config.target_epsg,
            boundary=boundary,
        )
    source_root = ctx.config.phase10_magnetic_root
    if source_root is None or not source_root.is_dir():
        return None
    if boundary is None or boundary.empty:
        raise MagneticProcessingError("magnetic trial requires the licence boundary")
    if not any(source_root.rglob("*.magdata")):
        return processed_geophysics.build_tmi_support(
            source_root,
            Path(root) / "09_Magnetics_Trial",
            data_prefix=ctx.config.data_prefix,
            register_prefix=ctx.config.register_prefix,
            target_epsg=ctx.config.target_epsg,
            boundary=boundary,
        )
    _registered_boundary, dem_path = resolve_registered_support(ctx.config, ctx.register)
    cache_root = (
        (ctx.config.project_root or ctx.config.runs_root)
        / "cache"
        / "magarrow_exports"
        / source_root.name
    )
    return run_magnetic_trial(
        source_root=source_root,
        output_dir=Path(root) / "09_Magnetics_Trial",
        project_name=ctx.config.project.name,
        data_prefix=ctx.config.data_prefix,
        target_epsg=ctx.config.target_epsg,
        boundary=boundary,
        dem_path=dem_path,
        run_id=ctx.run_id,
        export_cache=cache_root,
    )


def attach_configured_phase10_trial(
    ctx,
    root: Path,
    boundary,
    phase_result,
    sources: list[dict[str, str]],
    notes: list[str],
    gaps: list[str],
) -> MagneticTrialResult | processed_geophysics.TmiSupportResult | CampaignSupport | None:
    from mining_pipeline.core.magnetics.support import CampaignSupport

    campaign = ctx.config.phase11_magnetic_deliverables_root
    source_root = ctx.config.phase10_magnetic_root
    if campaign is None and source_root is None:
        return None
    if campaign is None and source_root is not None and not source_root.is_dir():
        gaps.append(f"configured Phase 10 magnetic source is absent: {source_root}")
        return None
    trial = run_configured_phase10_trial(ctx, root, boundary)
    if trial is None:
        return None
    phase_result.outputs.extend(trial.outputs)
    if isinstance(trial, CampaignSupport):
        sources.extend(
            {
                "source_phase": "10-external",
                "source_file": source.name,
                "role": "completed magnetic campaign with correction and inversion lineage",
                "support_kind": "geophysics_non_scoring",
            }
            for source in trial.source_files
        )
        notes.append(
            f"Completed magnetic campaign reused: {trial.production_line_count} production "
            f"lines, {trial.observation_count} observations; {trial.stage}, {trial.status}. "
            "Magnetic support does not add independent geological or assay score points."
        )
        gaps.extend(trial.data_gaps)
        return trial
    processed_only = isinstance(trial, processed_geophysics.TmiSupportResult)
    sources.extend(
        {
            "source_phase": "10-external",
            "source_file": source.name,
            "role": (
                "delivered processed TMI; provisional qualitative support only"
                if processed_only
                else "provisional UAV magnetic trial; qualitative support only"
            ),
            "support_kind": "geophysics_non_scoring",
        }
        for source in trial.source_files
    )
    if processed_only:
        notes.append(
            f"delivered TMI support: {trial.observation_count} accepted unique observation(s), "
            f"{trial.rejected_count} rejected row(s) "
            f"({trial.numeric_rejected_count} non-numeric, "
            f"{trial.physical_rejected_count} physically invalid), and "
            f"{trial.exact_duplicate_count} exact duplicate row(s) excluded; scoring remains "
            "disabled because native acquisition and correction lineage are absent."
        )
        gaps.append(
            "delivered TMI is processed support only: native magnetic acquisition, timestamps, "
            "base-station record, platform compensation and correction lineage are absent"
        )
    else:
        notes.append(
            f"magnetic trial: {trial.production_line_count} production lines and "
            f"{trial.production_observation_count} valid 10 Hz observations; target scoring "
            "remains disabled pending base, compensation, infill and tie acquisition."
        )
    return trial


def qgis_raster_layers(project_path: Path, directory: Path) -> list[Any]:
    return magnetic_trial.qgis_raster_layers(project_path, directory)


def add_phase10_qaqc(
    report,
    configured_root: Path | None,
    trial: MagneticTrialResult | processed_geophysics.TmiSupportResult | CampaignSupport | None,
) -> None:
    from mining_pipeline.core.magnetics.support import CampaignSupport

    if configured_root is None and trial is None:
        return
    from mining_pipeline.core.qaqc import Decision

    if isinstance(trial, CampaignSupport):
        report.add(
            "Completed magnetic campaign consumed",
            "Completed observations reconcile with the manifest and overlap the licence.",
            decision=Decision.PASS,
            note=(
                f"{trial.production_line_count} lines, {trial.observation_count} observations; "
                f"{trial.stage}, {trial.status}. Campaign limitations remain explicit."
            ),
        )
    elif isinstance(trial, processed_geophysics.TmiSupportResult):
        report.add(
            "Delivered TMI consumed without scoring",
            "Every registered redundant export reconciles and physically valid values produce "
            "inspectable support while missing native lineage contributes no target points.",
            decision=Decision.PASS,
            note=(
                f"{trial.observation_count} accepted unique observation(s), "
                f"{trial.inside_licence_count} inside the licence, "
                f"{trial.rejected_count} rejected row(s); production acceptance "
                "PENDING native acquisition and correction lineage."
            ),
        )
    else:
        report.add(
            "UAV magnetic trial consumed without scoring",
            "Resolved native magnetic data produces inspectable qualitative products while "
            "uncorrected evidence contributes no target points.",
            decision=Decision.PASS if trial is not None else Decision.PENDING,
            note=(
                f"{trial.production_line_count} production line(s), "
                f"{trial.production_observation_count} valid 10 Hz observation(s), "
                f"{trial.crossover_count} crossover(s); 3D inversion readiness: NOT READY."
                if trial is not None
                else "Configured source did not produce a native trial or delivered TMI package."
            ),
        )


def discover_magarrow_converter(explicit: Path | None = None) -> Path:
    """Resolve the official converter without coupling the repository to one installation."""

    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit))
    configured = os.environ.get("MINING_PIPELINE_MAGARROW_CONVERTER")
    if configured:
        candidates.append(Path(configured))
    located = shutil.which("MagArrowConverter.exe") or shutil.which("MagArrowConverter")
    if located:
        candidates.append(Path(located))
    work_root = os.environ.get("MINING_PIPELINE_WORK_ROOT")
    if work_root:
        candidates.extend(
            sorted(
                (Path(work_root).parent / "tools" / "geometrics").glob(
                    "MagArrowConverter-*/MagArrowConverter.exe"
                )
            )
        )
        candidates.extend(
            sorted(
                (Path(work_root) / "tools" / "geometrics").glob(
                    "MagArrowConverter-*/MagArrowConverter.exe"
                )
            )
        )
    candidates.extend(
        sorted(
            Path("C:/MINING_PIPELINE_WORK/tools/geometrics").glob(
                "MagArrowConverter-*/MagArrowConverter.exe"
            )
        )
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise MagneticProcessingError(
        "official MagArrowConverter was not found; set MINING_PIPELINE_MAGARROW_CONVERTER"
    )


def export_magarrow_files(
    native_files: tuple[Path, ...],
    export_dir: Path,
    converter: Path,
    *,
    reuse: bool,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    exports: dict[int, list[Path]] = {10: [], 100: []}
    for native in native_files:
        for rate in exports:
            output = export_dir / f"{native.stem}_{rate}Hz.csv"
            current = (
                reuse
                and output.is_file()
                and output.stat().st_size > 100
                and output.stat().st_mtime_ns >= native.stat().st_mtime_ns
            )
            if not current:
                _run_converter(converter, native, output, rate)
            _validate_export(output)
            exports[rate].append(output)
    return tuple(exports[10]), tuple(exports[100])


def _run_converter(converter: Path, source: Path, output: Path, rate_hz: int) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    private_runtime = converter.parent.parent / "dotnet-8"
    if private_runtime.is_dir():
        env["DOTNET_ROOT"] = str(private_runtime)
        env["PATH"] = str(private_runtime) + os.pathsep + env.get("PATH", "")
    with tempfile.TemporaryDirectory(prefix=".magarrow-", dir=output.parent) as temporary:
        staged = Path(temporary) / output.name
        command = [
            str(converter),
            "type=MA1",
            "format=csv1",
            f"input={source}",
            f"output={staged}",
            f"decimation={rate_hz}",
            "locationsOnly=yes",
            "invalid=yes",
        ]
        completed = subprocess.run(
            command,
            cwd=output.parent,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0 or not staged.is_file():
            detail = (completed.stderr or completed.stdout or "no converter message").strip()
            raise MagneticProcessingError(f"MagArrow export failed for {source.name}: {detail}")
        _validate_export(staged)
        os.replace(staged, output)


def _validate_export(path: Path) -> None:
    with path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        first = stream.readline()
    if "Counter" not in first or "Mag" not in first or "Latitude" not in first:
        raise MagneticProcessingError(f"converter output has an unexpected schema: {path}")


def _read_converter_csv(path: Path):
    import pandas as pd

    header = pd.read_csv(path, nrows=0, skipinitialspace=True).columns.str.strip().tolist()
    positions = [header.index(name) for name in _CSV_COLUMNS if name in header]
    frame = pd.read_csv(
        path,
        skipinitialspace=True,
        usecols=positions,
        index_col=False,
        low_memory=False,
    )
    frame.columns = frame.columns.str.strip()
    required = {"Date", "Time", "Latitude", "Longitude", "Mag", "MagValid", "LocationSource"}
    missing = required - set(frame.columns)
    if missing:
        raise MagneticProcessingError(f"{path.name} is missing columns: {sorted(missing)}")
    frame["timestamp"] = pd.to_datetime(
        frame["Date"].astype(str) + " " + frame["Time"].astype(str),
        format="%Y/%m/%d %H:%M:%S.%f",
        utc=True,
        errors="coerce",
    )
    for column in (
        "Latitude",
        "Longitude",
        "Mag",
        "MagValid",
        "Track",
        "Altitude",
        "HeightOverEllipsoid",
        "SpeedOverGround",
        "CompassX",
        "CompassY",
        "CompassZ",
        "GyroscopeX",
        "GyroscopeY",
        "GyroscopeZ",
        "AccelerometerX",
        "AccelerometerY",
        "AccelerometerZ",
        "ImuTemperature",
    ):
        if column in frame:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["source_stem"] = path.stem.removesuffix("_10Hz").removesuffix("_100Hz")
    return frame


def _survey_axis(
    gps_frames: dict[str, Any], target_epsg: int, settings: MagneticTrialSettings
) -> float:
    from pyproj import Transformer

    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    angles: list[np.ndarray] = []
    weights: list[np.ndarray] = []
    for frame in gps_frames.values():
        usable = frame.dropna(subset=["timestamp", "Latitude", "Longitude", "SpeedOverGround"])
        if len(usable) < 2:
            continue
        x, y = transformer.transform(usable["Longitude"], usable["Latitude"])
        dx = np.diff(x)
        dy = np.diff(y)
        distance = np.hypot(dx, dy)
        elapsed = usable["timestamp"].diff().dt.total_seconds().to_numpy()[1:]
        speed = usable["SpeedOverGround"].iloc[1:].to_numpy(dtype=float)
        # Navigation may be 1 Hz even when magnetic readings are 10 Hz. A fixed
        # step-length cutoff biases the axis toward slow turns on faster flights.
        keep = (
            (elapsed > 0)
            & (elapsed <= 14.0)
            & (distance >= 0.5)
            & (distance <= np.maximum(elapsed, 0.0) * 25.0)
            & _between(
                speed,
                settings.production_speed_min_knots,
                settings.production_speed_max_knots,
            )
        )
        angles.append(np.arctan2(dx[keep], dy[keep]))
        weights.append(distance[keep])
    if not angles or not any(values.size for values in angles):
        raise MagneticProcessingError("GPS carries no observations in the production speed range")
    values = np.concatenate(angles)
    sample_weights = np.concatenate(weights)
    doubled = 2.0 * values
    axis = (
        math.atan2(
            float(np.sum(sample_weights * np.sin(doubled))),
            float(np.sum(sample_weights * np.cos(doubled))),
        )
        / 2.0
    )
    return float(math.degrees(axis) % 180.0)


def _between(values: np.ndarray, lower: float, upper: float) -> np.ndarray:
    return (values >= lower) & (values <= upper)


def _detect_production_lines(
    gps_frames: dict[str, Any],
    axis_deg: float,
    target_epsg: int,
    settings: MagneticTrialSettings,
):
    import geopandas as gpd
    from pyproj import Transformer
    from shapely.geometry import LineString

    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    rows: list[dict[str, Any]] = []
    for source_stem, gps in gps_frames.items():
        gps = gps.dropna(subset=["timestamp", "Latitude", "Longitude", "Track", "SpeedOverGround"])
        if gps.empty:
            continue
        axial_delta = np.abs(((gps["Track"].to_numpy(dtype=float) - axis_deg + 90) % 180) - 90)
        mask = gps["SpeedOverGround"].between(
            settings.production_speed_min_knots,
            settings.production_speed_max_knots,
        ).to_numpy() & (axial_delta <= settings.line_heading_tolerance_deg)
        for indices in _directional_true_groups(
            gps["timestamp"],
            gps["Track"].to_numpy(dtype=float),
            mask,
            axis_deg=axis_deg,
            max_gap_s=14.0,
        ):
            segment = gps.iloc[indices]
            duration = (
                segment["timestamp"].iloc[-1] - segment["timestamp"].iloc[0]
            ).total_seconds()
            if duration < settings.line_min_duration_s:
                continue
            x, y = transformer.transform(
                segment["Longitude"].to_numpy(dtype=float),
                segment["Latitude"].to_numpy(dtype=float),
            )
            geometry = LineString(zip(x, y, strict=True))
            direct = math.hypot(x[-1] - x[0], y[-1] - y[0])
            if direct < settings.line_min_length_m or direct / max(geometry.length, 1.0) < 0.85:
                continue
            azimuth = math.degrees(math.atan2(x[-1] - x[0], y[-1] - y[0])) % 360
            cross = float(
                np.median(x) * math.cos(math.radians(axis_deg))
                - np.median(y) * math.sin(math.radians(axis_deg))
            )
            rows.append(
                {
                    "source_stem": source_stem,
                    "start_utc": segment["timestamp"].iloc[0],
                    "end_utc": segment["timestamp"].iloc[-1],
                    "duration_s": duration,
                    "length_m": geometry.length,
                    "straightness": direct / max(geometry.length, 1.0),
                    "azimuth_deg": azimuth,
                    "direction": "N" if y[-1] >= y[0] else "S",
                    "median_speed_knots": float(segment["SpeedOverGround"].median()),
                    "survey_axis_deg": axis_deg,
                    "accepted_gps_samples": len(segment),
                    "sample_coverage_fraction": len(segment)
                    / max(int(indices[-1] - indices[0] + 1), 1),
                    "cross_coordinate_m": cross,
                    "geometry": geometry,
                }
            )
    if not rows:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=["geometry"], geometry="geometry", crs=f"EPSG:{target_epsg}"
        )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry="geometry", crs=f"EPSG:{target_epsg}"
    )
    lines = lines.sort_values("cross_coordinate_m").reset_index(drop=True)
    spacing = np.diff(lines["cross_coordinate_m"].to_numpy(dtype=float))
    normal_spacing = float(np.median(spacing)) if spacing.size else 0.0
    block_ids: list[int] = []
    block = 1
    for index in range(len(lines)):
        if index and normal_spacing and spacing[index - 1] > normal_spacing * 1.75:
            block += 1
        block_ids.append(block)
    lines["line_id"] = [f"MAG-L{index:03d}" for index in range(1, len(lines) + 1)]
    lines["block_id"] = [f"MAG-B{value:02d}" for value in block_ids]
    lines["spacing_from_previous_m"] = np.r_[np.nan, spacing]
    lines["start_utc"] = lines["start_utc"].map(lambda value: value.isoformat())
    lines["end_utc"] = lines["end_utc"].map(lambda value: value.isoformat())
    return lines


def _true_groups(timestamps, mask: np.ndarray, *, max_gap_s: float) -> list[tuple[int, int]]:
    indices = np.flatnonzero(mask)
    if not indices.size:
        return []
    values = timestamps.reset_index(drop=True)
    groups: list[tuple[int, int]] = []
    start = int(indices[0])
    previous = start
    for raw_index in indices[1:]:
        index = int(raw_index)
        gap = (values.iloc[index] - values.iloc[previous]).total_seconds()
        if gap > max_gap_s:
            groups.append((start, previous))
            start = index
        previous = index
    groups.append((start, previous))
    return groups


def _directional_true_groups(
    timestamps,
    headings: np.ndarray,
    mask: np.ndarray,
    *,
    axis_deg: float,
    max_gap_s: float,
) -> list[np.ndarray]:
    """Group accepted line samples without joining opposite-direction traverses."""

    indices = np.flatnonzero(mask)
    if not indices.size:
        return []
    values = timestamps.reset_index(drop=True)
    along_direction = np.where(
        np.cos(np.radians(headings - axis_deg)) >= 0.0,
        1,
        -1,
    )
    groups: list[list[int]] = [[int(indices[0])]]
    previous = int(indices[0])
    for raw_index in indices[1:]:
        index = int(raw_index)
        gap = (values.iloc[index] - values.iloc[previous]).total_seconds()
        if gap > max_gap_s or along_direction[index] != along_direction[previous]:
            groups.append([])
        groups[-1].append(index)
        previous = index
    return [np.asarray(group, dtype=int) for group in groups if group]


def _production_observations(
    frames,
    gps_frames,
    lines,
    target_epsg: int,
    *,
    settings: MagneticTrialSettings | None = None,
):
    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.magnetics.navigation import interpolate_navigation_speed

    frames = {name: interpolate_navigation_speed(frame) for name, frame in frames.items()}
    selected: list[Any] = []
    for line in lines.itertuples():
        frame = frames[line.source_stem]
        start = pd.Timestamp(line.start_utc)
        end = pd.Timestamp(line.end_utc)
        retained = (
            frame["timestamp"].between(start, end)
            & frame["Latitude"].notna()
            & frame["Longitude"].notna()
            & frame["Mag"].notna()
            & frame["MagValid"].eq(1)
        )
        if settings is not None:
            track = frame["Track"].to_numpy(dtype=float)
            speed = frame["SpeedOverGround"].to_numpy(dtype=float)
            axis = float(getattr(line, "survey_axis_deg", line.azimuth_deg % 180.0))
            tolerance = float(
                getattr(line, "heading_tolerance_deg", settings.line_heading_tolerance_deg)
            )
            axial_delta = np.abs(((track - axis + 90.0) % 180.0) - 90.0)
            retained &= _between(
                speed,
                settings.production_speed_min_knots,
                settings.production_speed_max_knots,
            ) & (axial_delta <= tolerance)
        part = frame[retained].copy()
        if part.empty:
            continue
        gps = gps_frames[line.source_stem].dropna(subset=["timestamp", "Altitude"])
        part["gps_altitude_m"] = np.interp(
            part["timestamp"].astype("int64").to_numpy(dtype=float),
            gps["timestamp"].astype("int64").to_numpy(dtype=float),
            gps["Altitude"].to_numpy(dtype=float),
        )
        part["line_id"] = line.line_id
        part["block_id"] = line.block_id
        selected.append(part)
    if not selected:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=["geometry"], geometry="geometry", crs=f"EPSG:{target_epsg}"
        )
    return _observation_frame(pd.concat(selected, ignore_index=True), target_epsg)


def _observation_frame(frame, target_epsg):
    import geopandas as gpd
    from pyproj import Transformer

    frame = frame.copy()
    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    x, y = transformer.transform(
        frame["Longitude"].to_numpy(dtype=float),
        frame["Latitude"].to_numpy(dtype=float),
    )
    frame["easting_m"] = x
    frame["northing_m"] = y
    frame["mag_nt"] = frame["Mag"].astype(float)
    frame["timestamp_utc"] = frame["timestamp"].map(lambda value: value.isoformat())
    frame["source_file"] = frame["source_stem"] + ".magdata"
    frame["latitude"] = frame["Latitude"]
    frame["longitude"] = frame["Longitude"]
    frame["mag_valid"] = frame["MagValid"]
    frame["track_deg"] = frame.get("Track")
    frame["speed_knots"] = frame.get("SpeedOverGround")
    keep = [
        "line_id",
        "block_id",
        "source_file",
        "timestamp_utc",
        "easting_m",
        "northing_m",
        "gps_altitude_m",
        "mag_nt",
        "latitude",
        "longitude",
        "mag_valid",
        "track_deg",
        "speed_knots",
        "speed_interpolated",
    ]
    keep.extend(
        column
        for column in (
            "source_id",
            "source_record",
            "normalization_valid",
            "mag_valid_recorded",
            "vertical_reference",
            "field_kind",
            "correction_history",
            "instrument_id",
            "CompassX",
            "CompassY",
            "CompassZ",
            "GyroscopeX",
            "GyroscopeY",
            "GyroscopeZ",
            "AccelerometerX",
            "AccelerometerY",
            "AccelerometerZ",
            "ImuTemperature",
        )
        if column in frame
    )
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame[keep],
        geometry=gpd.points_from_xy(frame["easting_m"], frame["northing_m"]),
        crs=f"EPSG:{target_epsg}",
    )


def _sample_raster(path: Path, points) -> np.ndarray:
    import rasterio
    from pyproj import Transformer

    with rasterio.open(path) as source:
        coordinates = np.column_stack((points.geometry.x, points.geometry.y))
        if source.crs != points.crs:
            transformer = Transformer.from_crs(points.crs, source.crs, always_xy=True)
            x, y = transformer.transform(coordinates[:, 0], coordinates[:, 1])
            coordinates = np.column_stack((x, y))
        values = np.array([item[0] for item in source.sample(coordinates)], dtype=float)
        if source.nodata is not None:
            values[np.isclose(values, source.nodata)] = np.nan
    return values


def _wmm_field(observations) -> _WmmField:
    from wmm import wmm_calc

    first_date = min(observations["timestamp_utc"]).split("T", maxsplit=1)[0]
    year, month, day = (int(value) for value in first_date.split("-"))
    latitude = float(observations["latitude"].median())
    longitude = float(observations["longitude"].median())
    altitude = float(observations["gps_altitude_m"].median())
    model = wmm_calc()
    model.setup_time(year, month, day)
    model.setup_env(latitude, longitude, altitude, unit="m", msl=True)
    values = model.get_all()
    return _WmmField(
        total_nt=float(values["f"][0]),
        declination_deg=float(values["dec"][0]),
        inclination_deg=float(values["inc"][0]),
        latitude=latitude,
        longitude=longitude,
        altitude_m=altitude,
        date=first_date,
    )


def _line_noise_metrics(lines, observations, exports_100hz):
    import pandas as pd

    hundred_hz = {
        path.stem.removesuffix("_100Hz"): _read_converter_csv(path) for path in exports_100hz
    }
    lines = lines.copy()
    noise_10: list[float] = []
    noise_100: list[float] = []
    counts_100: list[int] = []
    for line in lines.itertuples():
        ten = observations.loc[observations["line_id"].eq(line.line_id), "mag_nt"].to_numpy(float)
        frame = hundred_hz[line.source_stem]
        start = pd.Timestamp(line.start_utc)
        end = pd.Timestamp(line.end_utc)
        values = frame.loc[
            frame["timestamp"].between(start, end) & frame["MagValid"].eq(1) & frame["Mag"].notna(),
            "Mag",
        ].to_numpy(float)
        noise_10.append(_fourth_difference_noise(ten))
        noise_100.append(_fourth_difference_noise(values))
        counts_100.append(len(values))
    lines["noise_10hz_nt"] = noise_10
    lines["noise_100hz_nt"] = noise_100
    lines["observations_100hz"] = counts_100
    return lines


def _fourth_difference_noise(values: np.ndarray) -> float:
    if values.size < 10:
        return float("nan")
    difference = np.diff(values, n=4)
    median = np.median(difference)
    mad = np.median(np.abs(difference - median))
    return float(1.4826 * mad / math.sqrt(70.0))


def _detect_fast_tie(gps_frames, lines, target_epsg: int, settings: MagneticTrialSettings):
    import geopandas as gpd
    from pyproj import Transformer
    from shapely.geometry import LineString

    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    candidates: list[dict[str, Any]] = []
    for source_stem, gps in gps_frames.items():
        gps = gps.dropna(subset=["timestamp", "Latitude", "Longitude", "SpeedOverGround"])
        mask = gps["SpeedOverGround"].ge(settings.fast_tie_speed_min_knots).to_numpy()
        for start_index, end_index in _true_groups(gps["timestamp"], mask, max_gap_s=6.0):
            segment = gps.iloc[start_index : end_index + 1]
            if len(segment) < 2:
                continue
            duration = (
                segment["timestamp"].iloc[-1] - segment["timestamp"].iloc[0]
            ).total_seconds()
            x, y = transformer.transform(segment["Longitude"], segment["Latitude"])
            geometry = LineString(zip(x, y, strict=True))
            if duration >= 60 and geometry.length >= 500:
                crossed_lines = int(sum(geometry.distance(line) <= 50 for line in lines.geometry))
                candidates.append(
                    {
                        "tie_id": "MAG-QA-TIE-01",
                        "source_stem": source_stem,
                        "start_utc": segment["timestamp"].iloc[0],
                        "end_utc": segment["timestamp"].iloc[-1],
                        "duration_s": duration,
                        "length_m": geometry.length,
                        "median_speed_knots": float(segment["SpeedOverGround"].median()),
                        "production_lines_crossed": crossed_lines,
                        "status": "QA_ONLY_SPEED_EXCEEDS_PRODUCTION_LIMIT",
                        "geometry": geometry,
                    }
                )
    if not candidates:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=["geometry"], geometry="geometry", crs=f"EPSG:{target_epsg}"
        )
    best = max(
        candidates,
        key=lambda item: (item["production_lines_crossed"], item["length_m"]),
    )
    best["start_utc"] = best["start_utc"].isoformat()
    best["end_utc"] = best["end_utc"].isoformat()
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [best], geometry="geometry", crs=f"EPSG:{target_epsg}"
    )


def _crossover_qa(frames, gps_frames, lines, observations, target_epsg, settings):
    import geopandas as gpd
    import pandas as pd

    tie_line = _detect_fast_tie(gps_frames, lines, target_epsg, settings)
    if tie_line.empty:
        return tie_line, gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=["geometry"], geometry="geometry", crs=lines.crs
        )
    tie = tie_line.iloc[0]
    frame = frames[tie["source_stem"]]
    tie_points = frame[
        frame["timestamp"].between(pd.Timestamp(tie["start_utc"]), pd.Timestamp(tie["end_utc"]))
        & frame["MagValid"].eq(1)
        & frame["Mag"].notna()
        & frame["Latitude"].notna()
        & frame["Longitude"].notna()
    ].copy()
    tie_points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        tie_points,
        geometry=gpd.points_from_xy(tie_points["Longitude"], tie_points["Latitude"]),
        crs="EPSG:4326",
    ).to_crs(lines.crs)
    rows: list[dict[str, Any]] = []
    for line in lines.itertuples():
        distances = tie_points.geometry.distance(line.geometry)
        tie_point = tie_points.loc[distances.idxmin()]
        distance = float(distances.min())
        if distance > 50:
            continue
        production = observations[observations["line_id"].eq(line.line_id)]
        nearest = production.loc[production.geometry.distance(tie_point.geometry).idxmin()]
        rows.append(
            {
                "crossover_id": f"MAG-X{len(rows) + 1:03d}",
                "line_id": line.line_id,
                "tie_id": tie["tie_id"],
                "separation_m": distance,
                "line_mag_nt": float(nearest["mag_nt"]),
                "tie_mag_nt": float(tie_point["Mag"]),
                "residual_nt": float(tie_point["Mag"] - nearest["mag_nt"]),
                "levelling_applied": False,
                "qa_status": "REVIEW",
                "geometry": tie_point.geometry,
            }
        )
    return tie_line, gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry="geometry", crs=lines.crs
    )


def _buffer_survey_paths(geometries, distance_m):
    from shapely import get_parts, union_all
    from shapely.geometry import LineString

    buffers = []
    for part in get_parts(np.array(geometries, dtype=object, copy=True)):
        if part.geom_type == "LineString" and len(part.coords) > 512:
            coordinates = np.asarray(part.coords)
            # Buffering the union of overlapping subpaths preserves the survey footprint
            # without constructing one enormous self-intersection graph for a winding flight.
            buffers.extend(
                LineString(coordinates[start : start + 512]).buffer(distance_m)
                for start in range(0, len(coordinates) - 1, 511)
            )
        else:
            buffers.append(part.buffer(distance_m))
    return union_all(buffers)


def _coverage_layers(lines, boundary_union, settings):
    import geopandas as gpd

    rows: list[dict[str, Any]] = []
    gap_rows: list[dict[str, Any]] = []
    for block_id, block_lines in lines.groupby("block_id"):
        buffered = _buffer_survey_paths(block_lines.geometry, settings.line_buffer_m)
        geometry = buffered.intersection(boundary_union)
        if geometry.is_empty:
            # A block flown wholly outside the licence contributes no in-licence coverage.
            # Record it as a gap so the field QA finding survives into the deliverables,
            # instead of dropping the block and letting _grid_products index a row that
            # does not exist.
            gap_rows.append(
                {
                    "gap_id": f"MAG-GAP-{len(gap_rows) + 1:03d}",
                    "gap_type": "flight_block_outside_licence",
                    "area_m2": buffered.area,
                    "status": "DATA_GAP",
                    "geometry": buffered,
                    "block_id": block_id,
                }
            )
            continue
        rows.append(
            {
                "block_id": block_id,
                "line_count": len(block_lines),
                "buffer_m": settings.line_buffer_m,
                "coverage_status": "LOCAL_QUALITATIVE_ONLY",
                "geometry": geometry,
            }
        )
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows,
        columns=["block_id", "line_count", "buffer_m", "coverage_status", "geometry"],
        geometry="geometry",
        crs=lines.crs,
    )
    envelope = _union_all(lines.geometry.convex_hull).convex_hull.intersection(boundary_union)
    uncovered = envelope.difference(_union_all(coverage.geometry)) if len(coverage) else envelope
    if not uncovered.is_empty:
        gap_rows.append(
            {
                "gap_id": f"MAG-GAP-{len(gap_rows) + 1:03d}",
                "gap_type": "unsurveyed_between_flight_blocks",
                "area_m2": uncovered.area,
                "status": "DATA_GAP",
                "geometry": uncovered,
                "block_id": None,
            }
        )
    gaps = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        gap_rows,
        columns=["gap_id", "gap_type", "area_m2", "status", "block_id", "geometry"],
        geometry="geometry",
        crs=lines.crs,
    )
    return coverage, gaps


def _grid_products(observations, lines, coverage, wmm, settings):
    import harmonica as hm
    import rasterio.features
    import xarray as xr
    import xrft
    from affine import Affine
    from shapely.geometry import mapping

    spacing = settings.grid_spacing_m
    xmin, ymin, xmax, ymax = lines.total_bounds
    xmin = math.floor((xmin - settings.line_buffer_m) / spacing) * spacing
    ymin = math.floor((ymin - settings.line_buffer_m) / spacing) * spacing
    xmax = math.ceil((xmax + settings.line_buffer_m) / spacing) * spacing
    ymax = math.ceil((ymax + settings.line_buffer_m) / spacing) * spacing
    eastings = np.arange(xmin + spacing / 2, xmax, spacing)
    northings = np.arange(ymin + spacing / 2, ymax, spacing)
    shape = (len(northings), len(eastings))
    output = {
        "tmi_residual": np.full(shape, np.nan, dtype=float),
        "reduced_to_pole": np.full(shape, np.nan, dtype=float),
        "total_gradient_amplitude": np.full(shape, np.nan, dtype=float),
        "tilt_angle": np.full(shape, np.nan, dtype=float),
    }
    prediction_height = math.ceil(float(observations["gps_altitude_m"].max()) / 10.0) * 10.0
    for block_id, block_lines in lines.groupby("block_id"):
        coverage_rows = coverage.loc[coverage["block_id"].eq(block_id), "geometry"]
        if coverage_rows.empty:
            # No in-licence coverage for this block (recorded as a gap by _coverage_layers):
            # every gridded cell would be masked away, so there is nothing to grid.
            continue
        block = observations[observations["block_id"].eq(block_id)].copy()
        block["bin_x"] = (
            np.floor(block["easting_m"] / settings.block_reduce_m) * settings.block_reduce_m
        )
        block["bin_y"] = (
            np.floor(block["northing_m"] / settings.block_reduce_m) * settings.block_reduce_m
        )
        reduced = (
            block.groupby(["bin_x", "bin_y"], as_index=False)
            .agg(
                easting_m=("easting_m", "median"),
                northing_m=("northing_m", "median"),
                altitude_m=("gps_altitude_m", "median"),
                residual_nt=("tmi_residual_nt", "median"),
            )
            .dropna()
        )
        if len(reduced) < 30:
            raise MagneticProcessingError(f"{block_id} has too few binned readings for gridding")
        block_bounds = block_lines.total_bounds
        x_indices = np.flatnonzero(
            (eastings >= block_bounds[0] - settings.line_buffer_m)
            & (eastings <= block_bounds[2] + settings.line_buffer_m)
        )
        y_indices = np.flatnonzero(
            (northings >= block_bounds[1] - settings.line_buffer_m)
            & (northings <= block_bounds[3] + settings.line_buffer_m)
        )
        block_x = eastings[x_indices]
        block_y = northings[y_indices]
        xx, yy = np.meshgrid(block_x, block_y)
        gridder = hm.EquivalentSources(
            depth=settings.equivalent_source_depth_m,
            damping=settings.equivalent_source_damping,
            parallel=False,
        )
        gridder.fit(
            (
                reduced["easting_m"].to_numpy(),
                reduced["northing_m"].to_numpy(),
                reduced["altitude_m"].to_numpy(),
            ),
            reduced["residual_nt"].to_numpy(),
        )
        predicted = gridder.predict((xx, yy, np.full_like(xx, prediction_height)))
        data = xr.DataArray(
            predicted,
            coords={"northing": block_y, "easting": block_x},
            dims=("northing", "easting"),
        )
        pad_width = {
            "northing": max(8, min(64, len(block_y) // 2)),
            "easting": max(8, min(64, len(block_x) // 2)),
        }
        block_mean = float(data.mean())
        padded = xrft.pad(data - block_mean, pad_width=pad_width)
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=FutureWarning, module=r"harmonica|xrft")
            rtp = (
                xrft.unpad(
                    hm.reduction_to_pole(
                        padded,
                        inclination=wmm.inclination_deg,
                        declination=wmm.declination_deg,
                    ),
                    pad_width=pad_width,
                )
                + block_mean
            )
            gradient = xrft.unpad(hm.total_gradient_amplitude(padded), pad_width=pad_width)
            tilt = xrft.unpad(hm.tilt_angle(padded), pad_width=pad_width)
        coverage_geometry = coverage.loc[coverage["block_id"].eq(block_id), "geometry"].iloc[0]
        block_transform = Affine(
            spacing, 0, block_x[0] - spacing / 2, 0, -spacing, block_y[-1] + spacing / 2
        )
        mask_top_down = rasterio.features.rasterize(
            [(mapping(coverage_geometry), 1)],
            out_shape=predicted.shape,
            transform=block_transform,
            fill=0,
            dtype="uint8",
        ).astype(bool)
        mask = np.flipud(mask_top_down)
        values = {
            "tmi_residual": np.asarray(data.values),
            "reduced_to_pole": np.asarray(rtp.values),
            "total_gradient_amplitude": np.asarray(gradient.values),
            "tilt_angle": np.degrees(np.asarray(tilt.values)),
        }
        selection = np.ix_(y_indices, x_indices)
        for name, array in values.items():
            target = output[name][selection]
            target[mask] = array[mask]
            output[name][selection] = target
    transform = Affine(spacing, 0, xmin, 0, -spacing, ymax)
    return output, transform


def _source_rows(native_files, exports_10hz, exports_100hz, converter):
    rows: list[dict[str, Any]] = []
    converter_sha = _sha256(converter)
    for native, ten, hundred in zip(native_files, exports_10hz, exports_100hz, strict=True):
        metadata = _native_header_metadata(native)
        rows.append(
            {
                "source_file": native.name,
                "source_sha256": _sha256(native),
                "source_bytes": native.stat().st_size,
                "instrument": metadata["instrument"],
                "serial_number": metadata["serial_number"],
                "firmware": metadata["firmware"],
                "export_10hz": ten.name,
                "export_10hz_sha256": _sha256(ten),
                "export_100hz": hundred.name,
                "export_100hz_sha256": _sha256(hundred),
                "converter": converter.name,
                "converter_sha256": converter_sha,
            }
        )
    return rows


def _native_header_metadata(path: Path) -> dict[str, str]:
    import re

    text = path.open("rb").read(256).decode("latin-1", errors="ignore")
    serial = re.search(r"\d{4}[A-Z]\d{9}", text)
    firmware = re.search(r"\d+\.\d+\.\d+", text)
    instrument = "Geometrics MagArrow" if "Geometrics MagArrow" in text else "MagArrow"
    return {
        "instrument": instrument,
        "serial_number": serial.group(0) if serial else "not decoded",
        "firmware": firmware.group(0) if firmware else "not decoded",
    }


def _inversion_readiness(dem_path: Path | None, crossovers):
    import pandas as pd

    max_crossover = (
        float(crossovers["residual_nt"].abs().max()) if not crossovers.empty else float("nan")
    )
    simpeg_available = importlib.util.find_spec("simpeg") is not None
    rows = [
        (
            "same_day_base_station",
            "MISSING",
            "Acquire a synchronized base station record and apply diurnal correction.",
        ),
        (
            "heading_compensation_calibration",
            "MISSING",
            "Fly and apply a valid compensation calibration for this aircraft/sensor configuration.",
        ),
        (
            "continuous_lateral_coverage",
            "MISSING",
            "Fill the three missing 50 m lines across the approximately 199 m centreline gap and extend coverage around inversion targets.",
        ),
        (
            "orthogonal_tie_lines",
            "MISSING",
            f"Acquire slow orthogonal ties; the QA-only fast crossing reaches {max_crossover:.2f} nT."
            if math.isfinite(max_crossover)
            else "Acquire slow orthogonal tie lines.",
        ),
        (
            "sensor_position_and_lag",
            "MISSING",
            "Record antenna/sensor/tether offsets and estimate magnetic lag.",
        ),
        (
            "terrain_surface",
            "AVAILABLE" if dem_path and Path(dem_path).is_file() else "MISSING",
            Path(dem_path).name
            if dem_path and Path(dem_path).is_file()
            else "Resolve a terrain raster.",
        ),
        (
            "petrophysical_susceptibility",
            "MISSING",
            "Measure representative susceptibility and density by lithology/alteration.",
        ),
        (
            "remanence_constraints",
            "MISSING",
            "Measure remanence where induced-only magnetization cannot be justified.",
        ),
        (
            "geological_voxel_model",
            "MISSING",
            "Build units, contacts, structures, topography, bounds and active cells.",
        ),
        (
            "uncertainty_model",
            "MISSING",
            "Estimate corrected repeatability and line/tie residual uncertainty.",
        ),
        (
            "simpeg_runtime",
            "AVAILABLE" if simpeg_available else "NOT_INSTALLED",
            "Software is installable; acquisition and physical constraints are the blocking items.",
        ),
    ]
    return pd.DataFrame(rows, columns=["requirement", "status", "required_action"])


def _union_all(series):
    return series.union_all() if hasattr(series, "union_all") else series.unary_union


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
