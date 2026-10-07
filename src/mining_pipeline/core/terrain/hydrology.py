"""DEM vector hydrology — contours, drainage network, watersheds (WhiteboxTools).

Closes the Doc A p.39 "Terrain_Derivatives (vector)" gap that was previously a method note:
fill depressions → D8 pointer/accumulation → stream raster (cell threshold) → vector streams,
basins → watershed polygons, plus vector contours. WhiteboxTools is the optional ``[dem]``
extra already declared in ``pyproject.toml``; callers must degrade gracefully (keep the
method note) when :func:`find_whitebox` returns ``None`` or :class:`HydrologyError` is raised.

Support evidence only — never ore proof (invariant #8).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
import zipfile
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MethodType

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.raw_guard import compute_sha256
from mining_pipeline.core.toolchain import command, subprocess_environment


class HydrologyError(RuntimeError):
    """Raised when the hydrology chain cannot run (whitebox missing/failed, bad DEM)."""


#: Nodata for the working copy handed to WhiteboxTools. Negative and far below any real elevation,
#: so a tool that ignored the tag entirely would produce visibly wrong output rather than quietly
#: plausible output - which is exactly how the 32767 defect survived (see :func:`_working_dem`).
_WORKING_NODATA = -9999.0

WHITEBOX_WINDOWS_SHA256 = "1212c668f89048e3189b9ad73f2670e60f8cd4b7a976272fc27f502c5157c925"
WHITEBOX_WINDOWS_URLS = (
    "https://www.whiteboxgeo.com/WBT_Windows/WhiteboxTools_win_amd64.zip",
    "https://github.com/giswqs/whitebox-bin/raw/master/WhiteboxTools_win_amd64.zip",
)


@dataclass(frozen=True)
class HydrologyParams:
    """Deterministic defaults; the stream threshold follows the DEM guide's 12.5 m row
    (500–2000 cells → 1000)."""

    contour_interval_m: float = 20.0
    #: Cell size the contours are traced on, in metres; ``None`` keeps the DEM's own.
    #:
    #: Flow routing wants every cell it can get, but contouring does not. On a 0.5 m drone DTM a
    #: line traced at native resolution follows vehicle ruts and gridding noise, and costs an hour
    #: to yield a layer too dense to draw. Coarsening only the contour surface leaves the
    #: hydrology exact and makes the cartography legible.
    contour_resolution_m: float | None = None
    stream_threshold_cells: int = 1000
    #: Smallest catchment worth recording. Below roughly this a subbasin is a headwater sliver
    #: between two adjacent stream links, not an area anyone would sample.
    min_basin_area_ha: float = 25.0


def _aggregation_factor(native_m: float, target_m: float | None) -> int:
    """Cells to average into one before contouring; 1 contours the DEM as it stands."""

    if not target_m or native_m <= 0:
        return 1
    return max(1, round(target_m / native_m))


def find_whitebox():
    """Find an already provisioned tool without downloads or installation changes."""
    try:
        whitebox = import_module("whitebox")
        configured = os.environ.get("WBT_PATH")
        if configured is not None:
            if not configured.strip():
                return None
            binary_directory = Path(configured.strip()).expanduser().resolve()
        else:
            binary_directory = Path(whitebox.__file__).resolve().parent
            # The vendor constructor downloads its executable, opens a website and downloads
            # examples when these directories are absent. Discovery cannot provision any of them.
            if not all((binary_directory / name).is_dir() for name in ("WBT", "testdata")):
                return None
        if not (binary_directory / "whitebox_tools.exe").is_file():
            return None
        wbt = whitebox.WhiteboxTools()
        # WBT_PATH only disables the vendor downloader; it does not choose the executable.
        wbt.set_whitebox_dir(str(binary_directory))
        # set_verbose_mode launches the binary and rewrites shared settings.json. Assigning
        # the flag keeps discovery read-only for separate runs inspecting the same installation.
        wbt.verbose = False
        return wbt
    except Exception:  # noqa: BLE001 - optional dependency, any failure -> unavailable
        return None


def provision_whitebox(
    directory: Path,
    *,
    expected_sha256: str = WHITEBOX_WINDOWS_SHA256,
    urls: tuple[str, ...] = WHITEBOX_WINDOWS_URLS,
    existing_binary: Path | None = None,
) -> Path:
    """Explicitly provision a verified Windows executable, separately from discovery.

    The URLs are the wrapper's official distribution and transport fallback. They are not
    versioned, so changed content must fail the checksum instead of upgrading the solver.
    """
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ValueError("WhiteboxTools provisioning requires a lowercase SHA-256 pin")
    executable = Path(directory).resolve() / "whitebox_tools.exe"
    if executable.is_file():
        if compute_sha256(executable) != expected_sha256:
            raise HydrologyError("Cached WhiteboxTools executable does not match the SHA-256 pin")
        return executable
    payload = None
    if existing_binary is not None and Path(existing_binary).is_file():
        candidate = Path(existing_binary).read_bytes()
        if hashlib.sha256(candidate).hexdigest() == expected_sha256:
            payload = candidate
    if payload is None:
        failures = []
        for url in urls:
            if not url.startswith("https://"):
                raise ValueError("WhiteboxTools provisioning requires HTTPS distribution URLs")
            try:
                with urllib.request.urlopen(url, timeout=120) as response:
                    archive = response.read(256 * 1024 * 1024 + 1)
            except (urllib.error.URLError, TimeoutError) as exc:
                failures.append(f"{url}: {exc}")
                continue
            if len(archive) > 256 * 1024 * 1024:
                raise HydrologyError("WhiteboxTools archive exceeds the supported download size")
            try:
                with zipfile.ZipFile(io.BytesIO(archive)) as package:
                    members = [
                        item
                        for item in package.infolist()
                        if not item.is_dir()
                        and item.filename.replace("\\", "/").rsplit("/", 1)[-1]
                        == "whitebox_tools.exe"
                    ]
                    if len(members) != 1 or members[0].file_size > 128 * 1024 * 1024:
                        raise HydrologyError(
                            "WhiteboxTools archive must contain one bounded executable"
                        )
                    payload = package.read(members[0])
            except zipfile.BadZipFile as exc:
                raise HydrologyError("WhiteboxTools distribution is not a valid ZIP") from exc
            break
        if payload is None:
            raise HydrologyError(f"WhiteboxTools download failed: {'; '.join(failures)}")
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise HydrologyError("WhiteboxTools distribution does not match the SHA-256 pin")
    atomic_bytes(executable, payload)
    return executable


def _working_dem(dem_path: Path, destination: Path) -> tuple[float, float]:
    """Write a float32 copy with an unmistakable nodata, and return the true elevation range.

    The clipped DEM arrives as int16 with nodata 32767, and roughly a third of the bounding box is
    nodata because the clip follows the licence polygon rather than a rectangle. WhiteboxTools read
    those 32767s as terrain: the real ground then looked like one enormous depression walled in at
    32767, ``FillDepressions`` flooded it, and the filled surface came back spanning 1673 to 98303 m
    against a true 1509 to 2170. Every product downstream of the fill inherited that - contours came
    out 98.6% spurious and took seventeen minutes to trace, and the flow directions behind the
    drainage network and watersheds were computed on a valley floor flooded 164 m deep.

    Casting to float32 with a negative nodata removes the ambiguity: 32767 is a plausible elevation
    in millimetres or centimetres and -9999 is not plausible as anything.
    """

    import numpy as np
    import rasterio

    from mining_pipeline.core.spatial import raster_writers

    with rasterio.open(dem_path) as source:
        band = raster_writers.read_elevation(source)
        profile = source.profile.copy()
        lineage = raster_writers.source_contract(source)
    mask = np.ma.getmaskarray(band)
    if mask.all():
        raise HydrologyError(f"DEM {Path(dem_path).name} has no valid cells")
    values = np.asarray(band.data, dtype="float32")
    # Untiled: this is a scratch copy WhiteboxTools reads once, and a COG profile inherited from
    # the source carries a tile size that GDAL rejects on small rasters.
    profile.update(driver="GTiff", dtype="float32", nodata=_WORKING_NODATA, compress="DEFLATE")
    for key in ("tiled", "blockxsize", "blockysize", "interleave"):
        profile.pop(key, None)
    with rasterio.open(destination, "w", **profile) as target:
        target.write(np.where(mask, _WORKING_NODATA, values).astype("float32"), 1)
        target.set_band_unit(1, "m")
        target.update_tags(source_raster_contract=lineage)
    valid = values[~mask]
    return float(valid.min()), float(valid.max())


def _assert_fill_preserved_terrain(filled: Path, low: float, high: float) -> None:
    """Fail loudly if depression filling left the surface outside its own DEM's range.

    Filling raises sinks, so the minimum may rise and the maximum must not move. A result outside
    the source range means nodata was consumed as terrain - the defect this guard exists for was
    invisible for as long as nothing checked, because a corrupted surface still produces contours
    and catchments that look like contours and catchments.
    """

    import numpy as np
    import rasterio

    with rasterio.open(filled) as source:
        band = source.read(1, masked=True)
    valid = np.asarray(band.compressed(), dtype="float64")
    if valid.size == 0:
        raise HydrologyError("FillDepressions produced no valid cells")
    # One interval of headroom: filling is allowed to raise sinks, not to invent new summits.
    if valid.max() > high + 1.0 or valid.min() < low - 1.0:
        raise HydrologyError(
            f"FillDepressions left the DEM outside its source range: "
            f"filled {valid.min():.0f}..{valid.max():.0f} vs source {low:.0f}..{high:.0f} "
            "(nodata almost certainly read as terrain)"
        )


@contextmanager
def _isolated_whitebox(wbt, workdir: Path):
    directory = getattr(wbt, "exe_path", None)
    name = getattr(wbt, "exe_name", None)
    if directory is None or name is None:
        yield wbt, {"status": "unrecorded", "max_procs": None}
        return
    source = Path(directory) / name
    if not source.is_file():
        raise HydrologyError(f"WhiteboxTools executable is missing: {source}")

    # FillDepressions receives equal-elevation pits in worker arrival order and
    # retains that order when sorting ties. One worker makes its flat gradients
    # repeatable. Whitebox stores settings beside its executable, so isolate the
    # executable rather than changing a shared installation's processor budget.
    with TemporaryDirectory(prefix=".whitebox-", dir=workdir) as temporary:
        binary_dir = Path(temporary)
        executable = binary_dir / source.name
        shutil.copy2(source, executable)
        for library in source.parent.glob("*.dll"):
            shutil.copy2(library, binary_dir / library.name)
        settings = {
            "verbose_mode": False,
            "working_directory": "",
            "compress_rasters": False,
            "max_procs": 1,
        }
        (binary_dir / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        env = subprocess_environment(executable)

        def inspect_binary(option):
            try:
                return subprocess.run(
                    command(executable, (option,)),
                    cwd=binary_dir,
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                ).stdout
            except (OSError, subprocess.SubprocessError) as exc:
                raise HydrologyError(
                    f"WhiteboxTools initialization failed ({option}): {type(exc).__name__}: {exc}"
                ) from exc

        version = inspect_binary("--version").strip()
        license_text = inspect_binary("--license")
        (binary_dir / "LICENSE.txt").write_text(license_text, encoding="utf-8")
        isolated = copy(wbt)
        isolated.exe_path = str(binary_dir)

        def run_tool(tool, tool_name, args, callback=None):
            completed = subprocess.run(
                command(executable, (f"--run={tool_name}", "-v=false", *args)),
                cwd=binary_dir,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            report = callback or tool.default_callback
            for line in (completed.stdout + completed.stderr).splitlines()[-20:]:
                report(line)
            return completed.returncode

        # The SDK's default runner temporarily changes the Python process's cwd.
        # Keep its argument builders, with a subprocess-local cwd and real exit status.
        isolated.run_tool = MethodType(run_tool, isolated)
        metadata = {
            "status": "recorded",
            "solver": "WhiteboxTools FillDepressions+D8Pointer+D8FlowAccumulation+Subbasins",
            "binary_sha256": compute_sha256(executable),
            "binary_version": version.splitlines()[0] if version else "unknown",
            "max_procs": 1,
            "fill_fix_flats": True,
            "flat_increment": "WhiteboxTools automatic",
            "repeatability_scope": "Same executable, inputs and numerical parameters; not scientific terrain validation",
        }
        yield isolated, metadata


def build_hydrology(
    dem_path: Path,
    workdir: Path,
    *,
    wbt,
    params: HydrologyParams = HydrologyParams(),
):
    """DEM hydrology with reproducible routing and isolated Whitebox settings."""
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    with _isolated_whitebox(wbt, workdir) as (tool, execution):
        execution["tool_attempts"] = []
        execution["execution_outcome"] = "failed"
        try:
            frames = _build_hydrology(
                dem_path,
                workdir,
                wbt=tool,
                params=params,
                tool_attempts=execution["tool_attempts"],
            )
            execution["execution_outcome"] = "completed"
        finally:
            (workdir / "hydrology_execution.json").write_text(
                json.dumps(execution, indent=2) + "\n", encoding="utf-8"
            )
    for frame in frames:
        frame.attrs["hydrology_execution"] = execution
        frame["routing_max_procs"] = execution["max_procs"]
        frame["routing_binary_sha256"] = execution.get("binary_sha256")
        frame["routing_solver_version"] = execution.get("binary_version")
    return frames


def _build_hydrology(
    dem_path: Path,
    workdir: Path,
    *,
    wbt,
    params: HydrologyParams = HydrologyParams(),
    tool_attempts: list[dict] | None = None,
):
    """Contour lines, stream lines and watershed polygons from a (clipped) DEM.

    Returns ``(contours_gdf, streams_gdf, basins_gdf)`` — GeoDataFrames in the DEM's CRS.
    WhiteboxTools writes intermediates (filled DEM, D8 pointer/accumulation, stream raster,
    basin raster, shapefiles) into ``workdir``; the caller writes the GPKG deliverables.
    """
    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio.features import shapes as rio_shapes
    from shapely.geometry import shape as shp_shape

    dem_path = Path(dem_path).resolve()
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    with rasterio.open(dem_path) as ds:
        crs = ds.crs
        native_res_m = float(max(abs(ds.res[0]), abs(ds.res[1])))

    filled = workdir / "dem_filled.tif"
    d8ptr = workdir / "d8_pointer.tif"
    facc = workdir / "flow_accum.tif"
    streams_r = workdir / "streams.tif"
    basins_r = workdir / "basins.tif"
    streams_shp = workdir / "streams.shp"
    contours_shp = workdir / "contours.shp"

    def _run(tool: str, call, out: Path) -> None:
        from collections import deque

        diagnostics = []
        for attempt in range(1, 4):
            messages = deque(maxlen=20)
            restored = {}
            for attribute, replacement in (
                ("verbose", True),
                (
                    "default_callback",
                    lambda message, messages=messages: messages.append(str(message)[-500:]),
                ),
            ):
                if hasattr(wbt, attribute):
                    restored[attribute] = getattr(wbt, attribute)
                    setattr(wbt, attribute, replacement)
            ret = None
            error = None
            try:
                ret = call()
            except Exception as exc:  # noqa: BLE001 - retain SDK diagnostics and restore its state
                error = f"{type(exc).__name__}: {exc}"
                raise HydrologyError(
                    f"WhiteboxTools {tool} raised {type(exc).__name__}: {exc}; "
                    f"output_present={out.exists()}\n" + "\n".join([*diagnostics, *messages])
                ) from exc
            finally:
                for attribute, original in restored.items():
                    setattr(wbt, attribute, original)
                if tool_attempts is not None:
                    tool_attempts.append(
                        {
                            "tool": tool,
                            "attempt": attempt,
                            "exit_code": ret,
                            "error": error,
                            "output_present": out.exists(),
                            "diagnostics": list(messages),
                        }
                    )
            if ret == 0 and out.exists():
                return
            diagnostics.append(f"Attempt {attempt}:\n" + "\n".join(messages))
            # Whitebox 2.4.0 receives the worker's message before its Arc is always
            # released. Repeat the identical fill only for that pre-output race.
            worker_race = (
                tool == "FillDepressions"
                and ret == 101
                and not out.exists()
                and any(
                    "thread 'main' panicked" in message and "fill_depressions.rs" in message
                    for message in messages
                )
                and any(message.strip() == "Error unwrapping 'output'" for message in messages)
            )
            if worker_race and attempt < 3:
                continue
            raise HydrologyError(
                f"WhiteboxTools {tool} failed (ret={ret}, output_present={out.exists()}, {out.name})\n"
                + "\n".join(diagnostics)
            )

    # Every tool below reads the filled surface, so the nodata normalization has to happen before
    # the fill rather than anywhere later.
    working = workdir / "dem_input.tif"
    low, high = _working_dem(dem_path, working)
    _run("FillDepressions", lambda: wbt.fill_depressions(str(working), str(filled)), filled)
    _assert_fill_preserved_terrain(filled, low, high)
    _run("D8Pointer", lambda: wbt.d8_pointer(str(filled), str(d8ptr)), d8ptr)
    _run(
        "D8FlowAccumulation",
        lambda: wbt.d8_flow_accumulation(str(filled), str(facc), out_type="cells"),
        facc,
    )
    _run(
        "ExtractStreams",
        lambda: wbt.extract_streams(
            str(facc), str(streams_r), float(params.stream_threshold_cells)
        ),
        streams_r,
    )
    _run(
        "RasterStreamsToVector",
        lambda: wbt.raster_streams_to_vector(str(streams_r), str(d8ptr), str(streams_shp)),
        streams_shp,
    )
    # Subbasins, not Basins. ``Basins`` delineates areas draining to the edge of the grid, so on
    # a clipped DEM it returns one catchment covering almost the whole clip (258 km2 of a 259 km2
    # area here) plus slivers - which cannot attribute a stream-sediment anomaly to anywhere.
    # ``Subbasins`` partitions the same area at stream junctions, giving one catchment per stream
    # link, which is the unit follow-up sampling actually works in.
    _run("Subbasins", lambda: wbt.subbasins(str(d8ptr), str(streams_r), str(basins_r)), basins_r)
    contour_source = filled
    factor = _aggregation_factor(native_res_m, params.contour_resolution_m)
    if factor > 1:
        coarse = workdir / "dem_for_contours.tif"
        _run(
            "AggregateRaster",
            lambda: wbt.aggregate_raster(str(filled), str(coarse), agg_factor=factor, type="mean"),
            coarse,
        )
        contour_source = coarse
    _run(
        "ContoursFromRaster",
        lambda: wbt.contours_from_raster(
            str(contour_source), str(contours_shp), interval=params.contour_interval_m
        ),
        contours_shp,
    )

    # WBT shapefiles often lack a .prj — assign the DEM CRS explicitly.
    streams = gpd.read_file(streams_shp).set_crs(crs, allow_override=True)
    contours = gpd.read_file(contours_shp).set_crs(crs, allow_override=True)

    # basins raster -> polygons (drop the raster nodata region)
    with rasterio.open(basins_r) as ds:
        arr = ds.read(1)
        nodata = ds.nodata
        transform = ds.transform
    mask = np.isfinite(arr) if nodata is None else (arr != nodata) & np.isfinite(arr)
    records: list[dict[str, object]] = []
    geoms = []
    for geom, value in rio_shapes(arr.astype("float32"), mask=mask, transform=transform):
        records.append({"basin_id": int(value)})
        geoms.append(shp_shape(geom))
    basins = gpd.GeoDataFrame(records, geometry=geoms, crs=crs)  # ty: ignore[no-matching-overload]
    # dissolve pixel-polygons of the same subbasin into single catchment polygons, then drop
    # headwater slivers (see HydrologyParams.min_basin_area_ha)
    if len(basins):
        basins = basins.dissolve(by="basin_id", as_index=False)
        basins["area_ha"] = (basins.geometry.area / 10_000.0).round(2)
        basins = basins[basins["area_ha"] >= params.min_basin_area_ha].reset_index(drop=True)

    return contours, streams, basins
