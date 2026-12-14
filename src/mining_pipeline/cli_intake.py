"""The ``intake`` commands: bring received files, satellite scenes, terrain and IP lines in.

Every command plans by default. ``intake raw --copy``, ``intake satellite --download``,
``intake terrain --download`` and ``intake ip-lines --extract`` are the only ways they add
anything to an archive, and then only add: nothing the archive holds is overwritten, moved or
deleted. ``intake ip-lines --write`` appends declarations to a licence's IP specification.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Never

import typer

intake_app = typer.Typer(
    no_args_is_help=True,
    help="Bring received files, satellite scenes, terrain and IP lines into a licence's raw "
    "archive and specifications, add-only.",
)


def _echo(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _abort(exc: Exception) -> Never:
    typer.echo(f"{type(exc).__name__}: {exc}", err=True)
    raise typer.Exit(2) from exc


def _progress(message: str) -> None:
    typer.echo(message, err=True)


@contextmanager
def _drive_index(mapping, database: Path | None, disabled: bool, scratch: Path) -> Iterator[Any]:
    from mining_pipeline.core.intake import drivefs

    root_id = mapping.source.drive_folder_id
    if disabled or not root_id:
        yield None
        return
    databases = [database] if database else drivefs.account_databases()
    with drivefs.account_index(databases, root_id, scratch) as index:
        if index is None:
            _progress(
                "No Drive for Desktop metadata database knows the source folder; Drive ids "
                "and shortcut targets are left blank."
            )
        yield index


def _registered_names(config: Path, archive_root: Path) -> tuple[str, ...]:
    """File names by which the project's registered inputs resolve within this archive."""

    import os

    from mining_pipeline.pipeline import load_project

    project, register = load_project(config)
    raw_root = Path(os.path.abspath(project.raw_root))
    if not Path(os.path.abspath(archive_root)).is_relative_to(raw_root):
        return ()
    return tuple(record.filename for record in register if not record.relative_path)


@intake_app.command("raw")
def intake_raw(
    mapping: Path = typer.Option(
        ..., "--mapping", exists=True, dir_okay=False, help="The pull's declared mapping (JSON)."
    ),
    out: Path = typer.Option(
        ...,
        "--out",
        file_okay=False,
        help="Work folder for the plan, the listings and the staging copies; never the archive.",
    ),
    source: Path | None = typer.Option(
        None, "--source", help="Source folder; the mapping's source.root when not given."
    ),
    copy: bool = typer.Option(
        False, "--copy", help="Copy the planned files into the archive and write the manifest."
    ),
    exports: Path | None = typer.Option(
        None,
        "--exports",
        exists=True,
        file_okay=False,
        help="Google-native files exported by hand, laid out as the source tree and named as "
        "their stubs with the export's suffix (register.gsheet.xlsx); each is filed as if it lay "
        "beside its stub.",
    ),
    drivefs_db: Path | None = typer.Option(
        None,
        "--drivefs-db",
        exists=True,
        dir_okay=False,
        help="Drive for Desktop metadata database; by default every signed-in account's is tried.",
    ),
    no_drive_ids: bool = typer.Option(
        False, "--no-drive-ids", help="Leave Drive ids and shortcut targets blank."
    ),
    config: Path | None = typer.Option(
        None,
        "--config",
        exists=True,
        dir_okay=False,
        help="Project configuration: a file filed under a name a registered input resolves by "
        "is refused when the archive already holds different bytes under that name.",
    ),
) -> None:
    """Inventory a source tree, classify every file, and copy what it takes into the archive.

    Without --copy nothing is written to the archive: the plan, the archive files no source
    file matches and a summary go to the work folder.
    """

    from mining_pipeline.core.intake.mapping import load_mapping
    from mining_pipeline.core.intake.raw_pull import (
        IntakeError,
        carry_out,
        plan_pull,
        refuse_inside_archive,
        summary,
        write_plan,
    )

    today = date.today()
    manifest = None
    try:
        declared = load_mapping(mapping)
        refuse_inside_archive(out, declared)
        registered = _registered_names(config, declared.archive.root) if config else ()
        with _drive_index(declared, drivefs_db, no_drive_ids, out / "drivefs") as index:
            plan = plan_pull(
                declared,
                source,
                drive_index=index,
                registered_names=registered,
                exports=exports,
                today=today,
            )
        try:
            if copy:
                manifest = carry_out(plan, out / "staging", today=today)
        finally:
            written = write_plan(plan, out, today=today)
    except (IntakeError, ValueError, OSError) as exc:
        _abort(exc)
    report = summary(plan)
    report["copied"] = copy
    report["manifest"] = str(manifest) if manifest else None
    report["outputs"] = {name: str(path) for name, path in written.items()}
    _echo(report)
    if plan.blocking:
        typer.echo("The pull would overwrite or confuse archive files; see blocking.", err=True)
        raise typer.Exit(1)


class _Logins:
    """Logins asked for once, before any download starts, and kept in memory only."""

    def __init__(self, needed: set[str]):
        from mining_pipeline.core import logins
        from mining_pipeline.core.remote_sensing import downloads

        self._senders: dict[str, Callable[[], downloads.Sender]] = {}
        if "earthdata" in needed:
            _progress("NASA Earthdata (ASTER, EMIT, ECOSTRESS) asks for your login.")
            nasa = downloads.earthdata_sender(logins.earthdata_login())
            self._senders["earthdata"] = lambda: nasa
        if "copernicus" in needed:
            self._senders["copernicus"] = downloads.cdse_senders(logins.copernicus_login())

    @property
    def senders(self):
        return self._senders


@intake_app.command("satellite")
def intake_satellite(
    area: Path = typer.Option(
        ..., "--area", exists=True, help="Area polygons in a vector file with a declared CRS."
    ),
    archive: Path = typer.Option(
        ...,
        "--archive",
        exists=True,
        file_okay=False,
        help="The licence's raw archive folder the filing layout is relative to.",
    ),
    out: Path = typer.Option(
        ..., "--out", file_okay=False, help="Work folder for the plan and the download staging."
    ),
    filing: Path = typer.Option(
        Path("config/intake/satellite_filing_v10.json"),
        "--filing",
        exists=True,
        dir_okay=False,
        help="Declared archive folder per product.",
    ),
    start: datetime | None = typer.Option(None, "--start", formats=["%Y-%m-%d"]),
    end: datetime | None = typer.Option(None, "--end", formats=["%Y-%m-%d"]),
    sensors: list[str] | None = typer.Option(
        None,
        "--sensors",
        help="SENTINEL2, ASTER, ASTER_GED, EMIT, ECOSTRESS or a product key such as AST_L1B; "
        "comma-separated or repeated. Default: all.",
    ),
    scene: list[str] | None = typer.Option(
        None, "--scene", help="Select exactly these scene ids (repeat the option)."
    ),
    per_product: int = typer.Option(1, "--per-product", min=1, help="Scenes chosen per product."),
    max_cloud: float | None = typer.Option(
        None, "--max-cloud", min=0, max=100, help="Largest scene-wide cloud cover, percent."
    ),
    min_coverage: float = typer.Option(
        0.0, "--min-coverage", min=0, max=1, help="Smallest share of the area a scene covers."
    ),
    max_per_product: int = typer.Option(500, "--max-per-product", min=1, max=2000),
    screen_masks: bool = typer.Option(
        False,
        "--screen-emit-masks",
        help="Download the cloud masks (about 50 MB each) of the best EMIT L2A candidates to "
        "the work folder and choose EMIT scenes by the clear ground they show over the area. "
        "Asks for an Earthdata login.",
    ),
    mask_limit: int = typer.Option(10, "--mask-limit", min=1, help="EMIT masks screened."),
    download: bool = typer.Option(
        False,
        "--download",
        help="Download the planned files, verify them against the catalogue and file them into "
        "the archive with a provenance record each. Asks for the logins it needs.",
    ),
    spectral: bool = typer.Option(
        False,
        "--spectral-report",
        help="For each selected EMIT L2A scene already downloaded, report NDVI and absorption "
        "features over the clear pixels of the area.",
    ),
) -> None:
    """Plan satellite scenes over an area and, with --download, fetch and file them.

    Without --download (and --screen-emit-masks) nothing is downloaded and no login is asked
    for: the search tables and Acquisition_Plan.json/.csv list what would be fetched and where
    each file would be filed.
    """

    from mining_pipeline.core.intake.add_only import AddOnlyError
    from mining_pipeline.core.logins import CredentialError
    from mining_pipeline.core.remote_sensing import acquisition, catalogue, emit_screening
    from mining_pipeline.core.remote_sensing.downloads import DownloadError, fetch_all

    today = date.today()
    staging = out / "staging"
    filed: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    covers: list[dict[str, Any]] = []
    looks: list[dict[str, Any]] = []
    try:
        layout = acquisition.load_layout(filing)
        if Path(out).resolve().is_relative_to(Path(archive).resolve()):
            raise ValueError("the work folder must lie outside the archive")
        search_area = catalogue.read_area(area)
        search = catalogue.search_scenes(
            search_area,
            start=start.date() if start else None,
            end=end.date() if end else None,
            sensors=[part for value in sensors or () for part in value.split(",")],
            max_per_product=max_per_product,
        )
        catalogue.write_search(search, out)

        def screen(measured=None):
            return acquisition.screen_scenes(
                search,
                scene_ids=tuple(scene or ()),
                per_product=per_product,
                max_cloud=max_cloud,
                min_coverage=min_coverage,
                mask_clear=measured,
            )

        screened = screen()
        if screen_masks:
            candidates = acquisition.emit_mask_candidates(screened, mask_limit)
            listed, _, failures = acquisition.scene_files(candidates, layout, filed=today)
            masks = [item for item in listed if "_L2A_MASK_" in item.name]
            got = fetch_all(masks, staging, _Logins({"earthdata"}).senders, report=_progress)
            by_id = {candidate.id: candidate for candidate in candidates}
            measured = {}
            for item in masks:
                cover = emit_screening.mask_cover(got[item.name].path, search_area)
                covers.append({"scene": item.scene, **vars(cover)})
                key = acquisition.acquisition_key(by_id[item.scene])
                if key is not None:
                    measured[key] = cover.clear_of_area
            covers.extend(failures)
            screened = screen(measured)
        settings = {
            "scene_ids": list(scene or ()),
            "per_product": per_product,
            "max_cloud": max_cloud,
            "min_coverage": min_coverage,
            "emit_masks": covers,
        }
        plan = acquisition.plan_acquisition(
            search, screened, layout, filed=today, settings=settings
        )
        written = acquisition.write_plan(plan, out)
        if download:
            if search.errors or plan.errors:
                raise ValueError(
                    "the search or the file listing is incomplete (see the plan's errors); "
                    "nothing was downloaded"
                )
            pending = []
            for item in plan.files:
                how = acquisition.archive_holding(item, archive)
                if how is None:
                    pending.append(item)
                else:
                    held.append(
                        {"file": str(acquisition.filed_copy(item, archive)), "verified": how}
                    )
            asked = _Logins({item.login for item in pending})
            got = fetch_all(pending, staging, asked.senders, report=_progress)
            filed = acquisition.file_downloads(pending, got, archive, plan.records)
        if spectral:
            looks = _spectral_looks(plan, archive, staging, search_area)
    except (
        ValueError,
        OSError,
        RuntimeError,
        CredentialError,
        DownloadError,
        AddOnlyError,
    ) as exc:
        _abort(exc)
    selected = [item for item in plan.screened if item.selected]
    _echo(
        {
            "outputs": {name: str(path) for name, path in written.items()},
            "selected": [
                {
                    "id": item.scene.id,
                    "product": item.scene.product,
                    "estimated_clear": item.estimated_clear,
                    "mask_clear": item.mask_clear,
                    "reason": item.reason,
                }
                for item in selected
            ],
            "files": len(plan.files),
            "bytes": sum(item.size or 0 for item in plan.files),
            "emit_masks": covers,
            "downloaded": download,
            "held": held,
            "filed": filed,
            "spectral_report": looks,
            "errors": [*search.errors, *plan.errors],
        }
    )
    if search.errors or plan.errors:
        typer.echo("Some catalogue requests failed; see errors.", err=True)
        raise typer.Exit(1)


def _spectral_looks(plan, archive: Path, staging: Path, search_area) -> list[dict[str, Any]]:
    from mining_pipeline.core.remote_sensing import acquisition, emit_screening

    def local(item) -> Path | None:
        for candidate in (
            acquisition.filed_copy(item, archive),
            staging / item.granule / item.name,
        ):
            if candidate.is_file():
                return candidate
        return None

    looks = []
    for granule in sorted({item.granule for item in plan.files if item.product == "EMIT_L2A"}):
        parts = {
            kind: local(item)
            for item in plan.files
            if item.granule == granule
            for kind in ("RFL", "MASK")
            if f"_L2A_{kind}_" in item.name
        }
        reflectance, mask = parts.get("RFL"), parts.get("MASK")
        if reflectance is None or mask is None:
            looks.append({"granule": granule, "note": "reflectance or mask not downloaded"})
            continue
        report = emit_screening.spectral_look(reflectance, mask, search_area)
        looks.append({"granule": granule, **report})
    return looks


@intake_app.command("terrain")
def intake_terrain(
    area: Path = typer.Option(
        ..., "--area", exists=True, help="Area polygons in a vector file with a declared CRS."
    ),
    archive: Path = typer.Option(
        ..., "--archive", exists=True, file_okay=False, help="The licence's raw archive folder."
    ),
    out: Path = typer.Option(
        ..., "--out", file_okay=False, help="Work folder for the plan and the staging copies."
    ),
    name: str = typer.Option(
        ..., "--name", help="The licence's name in the file names (Buduunkhad, Nudengiin_Khar)."
    ),
    buffer_m: float = typer.Option(
        5000.0, "--buffer-m", min=0, help="Metres the area is widened by before the window."
    ),
    epsg: int | None = typer.Option(
        None,
        "--epsg",
        help="Projected CRS in metres the buffer is drawn in; by default the area's own where "
        "it is one, else the area's UTM zone.",
    ),
    product: str = typer.Option("gedtm30", "--product", help="The terrain model: gedtm30."),
    folder: str | None = typer.Option(
        None,
        "--folder",
        help="Archive folder the windows are filed under, as <folder>/<date>/<product>/; by "
        "default '1. Geospatial Framework & Historical Data/1.1 Project Spatial Reference/"
        "Global Terrain Sources'.",
    ),
    download: bool = typer.Option(
        False,
        "--download",
        help="Read the planned windows and file them into the archive with their retrieval "
        "records and terrain-source declaration.",
    ),
) -> None:
    """Plan a global terrain model's window over an area and, with --download, file it.

    Without --download only the provider's file headers are read, no login is needed, and
    Terrain_Plan.json/.csv in the work folder give each file's window and destination. A window
    whose retrieval record the archive already holds is not read again.
    """

    from mining_pipeline.core.intake.add_only import AddOnlyError
    from mining_pipeline.core.terrain import acquisition

    filed: list[dict[str, Any]] = []
    try:
        if product not in acquisition.PRODUCTS:
            raise ValueError(f"unknown terrain product {product!r}: {sorted(acquisition.PRODUCTS)}")
        if Path(out).resolve().is_relative_to(Path(archive).resolve()):
            raise ValueError("the work folder must lie outside the archive")
        terrain_area = acquisition.read_area(area, buffer_m=buffer_m, epsg=epsg)
        plan = acquisition.plan_terrain(
            acquisition.PRODUCTS[product],
            terrain_area,
            label=name,
            archive=archive,
            filed=date.today(),
            folder=folder or acquisition.TERRAIN_SOURCES,
        )
        written = acquisition.write_plan(plan, out)
        if download:
            filed = acquisition.acquire(plan, archive, out / "staging")
    except (ValueError, OSError, RuntimeError, AddOnlyError) as exc:
        _abort(exc)
    _echo(
        {
            "outputs": {key: str(path) for key, path in written.items()},
            **acquisition.summary(plan),
            "downloaded": download,
            "filed": filed,
        }
    )


def _pairs(values: list[str] | None, option: str) -> list[tuple[str, str]]:
    pairs = []
    for value in values or ():
        key, equals, rest = value.partition("=")
        if not equals or not key.strip() or not rest.strip():
            raise typer.BadParameter(f"{option} takes NAME=VALUE, not {value!r}")
        pairs.append((key.strip(), rest.strip()))
    return pairs


@intake_app.command("ip-lines")
def intake_ip_lines(
    delivery: Path = typer.Option(
        ...,
        "--delivery",
        exists=True,
        file_okay=False,
        help="Folder the contractor's IP delivery is in: line folders, station tables, archives.",
    ),
    spec: Path = typer.Option(
        ...,
        "--spec",
        exists=True,
        dir_okay=False,
        help="The licence's IP specification (the native specification of ip.process).",
    ),
    config: Path = typer.Option(
        ...,
        "--config",
        exists=True,
        dir_okay=False,
        help="Area configuration: its target CRS and ip_survey station CRS place the lines.",
    ),
    area: list[str] | None = typer.Option(
        None,
        "--area",
        help="PREFIX=Name: lines whose id begins with PREFIX lie in the area Name (repeat it).",
    ),
    receiver: list[str] | None = typer.Option(
        None,
        "--receiver",
        help="LINE=FILE: the receiver file to declare for a line holding several (repeat it).",
    ),
    extract: bool = typer.Option(
        False,
        "--extract",
        help="Extract the delivery's .rar and .zip archives beside themselves, add-only, first.",
    ),
    write: bool = typer.Option(
        False, "--write", help="Append the lines that are ready to the specification."
    ),
) -> None:
    """Read a delivered IP survey, report every line, and with --write declare the ready ones.

    Without --extract and --write nothing is written: archives are listed, each line is read
    and placed in a temporary folder, and the report goes to standard output as JSON and to
    standard error as a table. A line is declared only with one receiver file, a station table
    that places every electrode on a station, and an area.
    """

    from mining_pipeline.config import load_config
    from mining_pipeline.core.intake import archives
    from mining_pipeline.core.intake.ip_lines import (
        DECLARED,
        READY,
        inspect_delivery,
        report_table,
    )
    from mining_pipeline.core.intake.ip_specification import (
        StationFrame,
        append_declarations,
        load_specification,
    )

    areas = dict(_pairs(area, "--area"))
    choices: dict[str, list[str]] = defaultdict(list)
    for line_id, name in _pairs(receiver, "--receiver"):
        choices[line_id].append(name)
    extracted: list[str] = []
    written: list[str] = []
    try:
        cfg = load_config(config)
        frame = StationFrame(
            cfg.target_epsg,
            cfg.ip_survey.source_crs,
            cfg.ip_survey.elevation_unit,
            cfg.ip_survey.vertical_datum,
        )
        if extract:
            plans, extracted = archives.extract_pending(delivery)
        else:
            plans = archives.plan_archives(delivery)
        specification = load_specification(spec, frame)
        reports = inspect_delivery(
            delivery,
            specification,
            frame=frame,
            areas=areas,
            choices=choices,
            archives=plans,
            today=date.today(),
        )
        ready = [report for report in reports if report.status == READY]
        if write and ready:
            append_declarations(
                spec, [report.declaration for report in ready if report.declaration]
            )
            written = [report.line_id for report in ready]
    except (ValueError, OSError, archives.ArchiveError) as exc:
        _abort(exc)
    typer.echo(report_table(reports), err=True)
    for plan in plans:
        if plan.status != archives.EXTRACTED:
            typer.echo(f"{plan.archive.name}: {plan.status}, {plan.reason}", err=True)
    flagged = [report.line_id for report in reports if report.status not in (READY, DECLARED)]
    _echo(
        {
            "delivery": str(delivery),
            "specification": str(spec),
            "target_epsg": frame.target_epsg,
            "station_crs": frame.source_crs_name,
            "archives": [plan.record() for plan in plans],
            "extracted": extracted,
            "lines": [report.record() for report in reports],
            "summary": {
                "lines": len(reports),
                "ready": len(ready),
                "declared": sum(report.status == DECLARED for report in reports),
                "flagged": len(flagged),
                "pending_archives": sum(plan.status == archives.PENDING for plan in plans),
            },
            "written": written,
        }
    )
    refused = [plan.archive.name for plan in plans if plan.status == archives.REFUSED]
    if flagged or refused:
        typer.echo(
            f"Not declared: {', '.join(flagged) or 'none'}; refused archives: "
            f"{', '.join(refused) or 'none'}. See their flags and reasons.",
            err=True,
        )
        raise typer.Exit(1)
