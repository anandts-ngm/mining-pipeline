"""Where a package's numbers came from: the runs it draws, the runs behind them, and every file
those runs read, with each file's place in the archive and on Drive.

A sealed run's manifest lists every file the run read with its size and SHA-256. A file inside
another run's folder is that run's output, so the lineage follows it into that run's manifest in
turn, until it reaches files outside any run: the raw data, the reference layers and the
configuration. A file in a folder a computation keeps its working state in
(``WORKING_STATE_FOLDERS``) is not a source and is not listed. A licence's governance folder records where each file in the archive was pulled
from: its file inventory (``NU_File_Inventory.csv`` and its kind) gives the Drive tree and path of
each file it placed, joined on the file's archive path, and every intake's manifest (Drive pulls,
deltas, relocations) gives Drive file ids and paths beside the SHA-256 of what landed, joined on
the bytes. Nothing here reads a data file's contents.
"""

from __future__ import annotations

import csv
import json
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

__all__ = [
    "RunRecord",
    "SourceFile",
    "drive_origins",
    "lineage",
    "origin_tables",
    "run_root",
    "with_origins",
]


@dataclass(frozen=True)
class RunRecord:
    """One run behind a package: its id, workflow, when it finished, its code version, its folder
    and the method statement it recorded (``qualification`` in its facts), if any."""

    run_id: str
    workflow: str
    finished_at: str
    code_version: str
    folder: str
    qualification: str = ""


@dataclass(frozen=True)
class SourceFile:
    """One file a run read: the path it was read at, its size and SHA-256, the input that bound
    it (``role``) and the run that read it; with its archive path and Drive origin once known."""

    path: str
    sha256: str
    size_bytes: int
    role: str
    read_by: str
    archive_path: str = ""
    drive_folder_id: str = ""
    drive_tree: str = ""
    drive_path: str = ""
    drive_file_id: str = ""

    @property
    def drive_link(self) -> str:
        if self.drive_file_id:
            return f"https://drive.google.com/file/d/{self.drive_file_id}/view"
        if self.drive_folder_id:
            return f"https://drive.google.com/drive/folders/{self.drive_folder_id}"
        return ""


def run_root(path: Path) -> Path | None:
    """The run folder holding ``path`` (the folder named under a ``runs`` folder, with its
    ``run_manifest.json``), or ``None`` for a path in no run."""

    parts = Path(path).parts
    for index in range(len(parts) - 1, 0, -1):
        if parts[index - 1].casefold() == "runs":
            root = Path(*parts[: index + 1])
            if (root / "run_manifest.json").is_file():
                return root
    return None


def lineage(runs: Iterable[Path]) -> tuple[list[RunRecord], list[SourceFile]]:
    """The runs behind ``runs`` (sealed run folders or folders inside them) and every file
    outside any run they read, each file listed once, as the first run to read it recorded it."""

    queue = [run_root(Path(run)) or Path(run) for run in runs]
    seen: set[str] = set()
    records: list[RunRecord] = []
    files: dict[tuple[str, str], SourceFile] = {}
    while queue:
        root = queue.pop(0)
        key = os.path.normcase(str(root))
        if key in seen:
            continue
        seen.add(key)
        # A folder outside the sealed layout has no manifest: it is listed, with no inputs.
        record = root / "run_manifest.json"
        manifest = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
        run_id = str(manifest.get("run_id") or root.name)
        records.append(
            RunRecord(
                run_id=run_id,
                workflow=str((manifest.get("workflow") or {}).get("id") or ""),
                finished_at=str(manifest.get("finished_at") or ""),
                code_version=str(
                    (manifest.get("execution_identity") or {}).get("code_version") or ""
                ),
                folder=str(root),
                qualification=_qualification(root),
            )
        )
        for snapshot in manifest.get("input_snapshots") or []:
            for entry in snapshot.get("entries") or []:
                if entry.get("status") != "consumed" or not entry.get("configured_path"):
                    continue
                path = Path(str(entry["configured_path"]))
                if _working_state(path):
                    continue
                upstream = run_root(path)
                if upstream is not None:
                    if os.path.normcase(str(upstream)) != key:
                        queue.append(upstream)
                    continue
                identity = (os.path.normcase(os.path.normpath(str(path))), str(entry.get("sha256")))
                files.setdefault(
                    identity,
                    SourceFile(
                        path=str(path),
                        sha256=str(entry.get("sha256") or ""),
                        size_bytes=int(entry.get("size_bytes") or 0),
                        role=", ".join(str(item) for item in entry.get("source_keys") or ()),
                        read_by=run_id,
                    ),
                )
    return records, sorted(files.values(), key=lambda item: item.path.casefold())


#: The folders a computation keeps its working state in: the IP inversions' checkpoints
#: (``core/ip/workflow.py`` and ``core/ip/inversion_3d.py``), from which a later run may resume.
#: Their numbers come from the raw data the run itself lists, so they are not sources.
WORKING_STATE_FOLDERS = frozenset({".ip_cache"})


def _working_state(path: Path) -> bool:
    return not WORKING_STATE_FOLDERS.isdisjoint(path.parent.parts)


def _qualification(root: Path) -> str:
    for facts in sorted(root.glob("phases/*/scientific/Operation_Facts.json")):
        result = json.loads(facts.read_text(encoding="utf-8")).get("result") or {}
        if isinstance(result, dict) and isinstance(result.get("qualification"), str):
            return result["qualification"]
    return ""


_TREE = re.compile(r"^\s*Drive\s+([A-Za-z0-9_-]{10,})\s*(?:\((.*)\))?\s*$")
_URL_ID = re.compile(r"(?:/d/|/folders/|[?&]id=)([A-Za-z0-9_-]{10,})")
#: The names the governance manifests give each field, in order of preference.
_SHA = ("sha256", "local_sha256")
_FILE_ID = ("drive_file_id", "drive_id")
_URL = ("drive_url", "link")
_DRIVE_PATH = (
    "drive_path",
    "drive_relative_path",
    "remote_path",
    "source_relative_path",
    "drive_path_in_gda",
    "drive_path_from_9_drilling_01_field_data_acquisition",
)
_FOLDER = ("source_drive_folder_id",)
#: Copies of earlier register versions kept for the record; the current register supersedes them.
_SUPERSEDED = "previous register versions"


@dataclass(frozen=True)
class _Origin:
    drive_folder_id: str = ""
    drive_tree: str = ""
    drive_path: str = ""
    drive_file_id: str = ""


def origin_tables(folder: Path) -> list[Path]:
    """The governance ``folder``'s CSV records, without the copies of superseded register
    versions."""

    return [
        table
        for table in sorted(Path(folder).rglob("*.csv"))
        if _SUPERSEDED not in (part.casefold() for part in table.parts)
    ]


def drive_origins(folder: Path, licence_root: Path) -> dict[str, _Origin]:
    """Every Drive origin the governance ``folder`` records, keyed by SHA-256 and by the archive
    path a file inventory gives (relative to ``licence_root``)."""

    found: dict[str, _Origin] = {}
    for table in origin_tables(folder):
        with table.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            names = {name.strip().casefold(): name for name in reader.fieldnames or ()}
            if not ({*_FILE_ID, *_URL, *_DRIVE_PATH, *_FOLDER, "source_tree"} & names.keys()):
                continue
            for row in reader:
                tree = _TREE.match(_pick(names, ("source_tree",), row))
                url = _URL_ID.search(_pick(names, _URL, row))
                origin = _Origin(
                    drive_folder_id=(tree.group(1) if tree else _pick(names, _FOLDER, row)),
                    drive_tree=(tree.group(2) or "") if tree else "",
                    drive_path=(
                        _pick(names, ("source_path",), row)
                        if tree
                        else _pick(names, _DRIVE_PATH, row)
                    ).replace("\\", "/"),
                    drive_file_id=_pick(names, _FILE_ID, row) or (url.group(1) if url else ""),
                )
                if not any(vars(origin).values()):
                    continue
                sha = _pick(names, _SHA, row).casefold()
                if re.fullmatch(r"[0-9a-f]{64}", sha):
                    found[sha] = _merge(found.get(sha), origin)
                current = _pick(names, ("current_path",), row)
                if current:
                    key = _key(Path(licence_root) / current)
                    found[key] = _merge(found.get(key), origin)
    return found


def _pick(names: dict[str, str], options: Sequence[str], row: dict) -> str:
    """The first of ``options`` (column names, lower case) a row gives a value for."""

    return next((str(row[names[o]]).strip() for o in options if o in names and row[names[o]]), "")


def _merge(old: _Origin | None, new: _Origin) -> _Origin:
    """Fill what an earlier record left blank; a field two records both give keeps the first."""

    if old is None:
        return new
    return _Origin(**{name: getattr(old, name) or getattr(new, name) for name in vars(old)})


def with_origins(
    files: Sequence[SourceFile],
    *,
    archive_root: Path | None,
    origins: dict[str, _Origin] | None = None,
) -> list[SourceFile]:
    """``files`` with their path relative to ``archive_root`` and their Drive origin from
    ``origins`` (``drive_origins``), found by the file's bytes first and its archive path second."""

    out = []
    for item in files:
        relative = ""
        if archive_root is not None:
            try:
                relative = (
                    Path(item.path).resolve().relative_to(Path(archive_root).resolve()).as_posix()
                )
            except ValueError:
                relative = ""
        origin = (origins or {}).get(item.sha256.casefold()) or (origins or {}).get(
            _key(Path(item.path))
        )
        out.append(replace(item, archive_path=relative, **(vars(origin) if origin else {})))
    return out


def _key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))
