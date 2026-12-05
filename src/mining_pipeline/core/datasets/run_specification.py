"""Whether a specification is the one a sealed run was made with.

A run keeps the native specification it read (``Operation_Native_Spec.json``), the folder its
relative paths resolved in (``native_source.resolved_input_base`` in ``Operation_Spec.json``) and
the SHA-256 of every file it read (the input snapshot of its manifest). A specification handed
back to draw or test the run is the run's own when it sets every value as the run's does and
every file it names holds the bytes the run read.

Where the two name a file at different paths, the file is compared by its bytes, not its path:
a run made on the workstation names the workstation's clone of the configuration, and the same
file lies elsewhere on the laptop. The run's side is read from its record, so it holds where the
run's path is not on this machine; this specification's side is the file as it lies here, which
is the file a reader of the run will open. A reader that opens a file the run's own specification
names (``run_file``) is refused the file unless it still holds the bytes the run read.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.package_lineage import run_root
from mining_pipeline.core.datasets.paths import accessible_path, beside, comparison_key

__all__ = ["NATIVE_SPEC", "run_file", "run_specification", "specification_differences"]

#: The run's copy of the native specification it read, in its scientific folder.
NATIVE_SPEC = "Operation_Native_Spec.json"
#: Differences a refusal lists before it counts the rest.
SHOWN = 12

_ABSENT = object()


def run_specification(spec_path: Path, run: Path) -> dict[str, Any]:
    """The specification at ``spec_path``, refused unless it is the one the run whose scientific
    folder is ``run`` was made with (:func:`specification_differences`).

    It is returned as given, so a reader opens each file where this specification names it on
    this machine; its values are the run's.
    """

    spec_path, run = Path(spec_path), Path(run)
    given = json.loads(spec_path.read_text(encoding="utf-8"))
    differences = specification_differences(given, spec_path.parent, run)
    if differences:
        shown = "; ".join(differences[:SHOWN])
        if len(differences) > SHOWN:
            shown += f"; and {len(differences) - SHOWN} more"
        raise ValueError(
            f"{spec_path} is not the specification run {run} was made with ({NATIVE_SPEC}): {shown}"
        )
    return given


def run_file(run: Path, named: str) -> Path:
    """The file the run whose scientific folder is ``run`` read where its specification names
    ``named``, as it lies on this machine (a relative name beside the folder the run resolved it
    in). Refused unless the run recorded reading it and it still holds those bytes."""

    run = Path(run)
    base = _recorded_base(run)
    key = comparison_key(named) or (comparison_key(os.path.join(base, named)) if base else None)
    digest = _files_read(run).get(key) if key else None
    if digest is None:
        raise ValueError(f"run {run} records no file it read at {named}")
    path = beside(named, Path(base)) if base else Path(named)
    reason = _bytes_apart(digest, path)
    if reason is not None:
        raise ValueError(
            f"{path}, which run {run} read (SHA-256 {digest[:12]}), {reason}: the run must be "
            "made again to read it"
        )
    return path


def specification_differences(given: Any, base: Path, run: Path) -> list[str]:
    """How ``given``, a specification whose relative paths resolve beside ``base``, differs from
    the one the run whose scientific folder is ``run`` recorded; empty when it is the run's.

    Values are compared field by field. Two texts that differ are the same setting only when the
    run's names a file the run read and the given one names a file here with the same SHA-256;
    a folder or a pattern the run read files under is not a file, so it must be named as the run
    named it. Each difference names its field and both values.
    """

    recorded = json.loads((Path(run) / NATIVE_SPEC).read_text(encoding="utf-8"))
    if given == recorded:
        return []
    read: dict[str, str] | None = None
    recorded_base: str | None = None
    found: list[str] = []
    for field, theirs, ours in _apart(recorded, given):
        if isinstance(theirs, str) and isinstance(ours, str):
            if read is None:
                read, recorded_base = _files_read(Path(run)), _recorded_base(Path(run))
            key = comparison_key(theirs) or (
                comparison_key(os.path.join(recorded_base, theirs)) if recorded_base else None
            )
            digest = read.get(key) if key else None
            if digest is not None:
                reason = _bytes_apart(digest, beside(ours, Path(base)))
                if reason is None:
                    continue
                found.append(
                    f"{field}: the run read {theirs} (SHA-256 {digest[:12]}), and {ours}, which "
                    f"this specification names instead, {reason}"
                )
                continue
        found.append(
            f"{field}: {_shown(theirs)} in the run's specification, {_shown(ours)} in this one"
        )
    return found


def _apart(theirs: Any, ours: Any, field: str = "") -> Iterator[tuple[str, Any, Any]]:
    """Every field whose value differs, with the run's value and the given one."""

    if isinstance(theirs, dict) and isinstance(ours, dict):
        for key in dict.fromkeys([*theirs, *ours]):
            yield from _apart(theirs.get(key, _ABSENT), ours.get(key, _ABSENT), _field(field, key))
    elif isinstance(theirs, list) and isinstance(ours, list) and len(theirs) == len(ours):
        for index, (one, other) in enumerate(zip(theirs, ours, strict=True)):
            yield from _apart(one, other, f"{field}[{index}]")
    elif theirs != ours:
        yield field or "the specification", theirs, ours


def _field(parent: str, key: str) -> str:
    # A sensitivity variant keys its overrides by dotted field names, quoted whole so the field
    # named reads as one key.
    if "." in key:
        return f'{parent}["{key}"]'
    return f"{parent}.{key}" if parent else key


def _shown(value: Any) -> str:
    if value is _ABSENT:
        return "not set"
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 160 else text[:157] + "..."


def _bytes_apart(digest: str, path: Path) -> str | None:
    """Why the file at ``path`` is not the one the run read with SHA-256 ``digest``; None when
    it holds the same bytes."""

    if not accessible_path(path).is_file():
        return "is not a file on this machine"
    here = sha256_file(path)
    return None if here == digest else f"holds other bytes (SHA-256 {here[:12]})"


def _files_read(run: Path) -> dict[str, str]:
    """The SHA-256 of every file the run's phase read, by the path it read it at
    (``paths.comparison_key``); empty for a folder outside a sealed run."""

    root = run_root(run)
    if root is None:
        return {}
    manifest = json.loads((root / "run_manifest.json").read_text(encoding="utf-8"))
    phase = run.parent.name if run.name == "scientific" else None
    found: dict[str, str] = {}
    for snapshot in manifest.get("input_snapshots") or []:
        if phase is not None and snapshot.get("phase_id") not in (None, phase):
            continue
        for entry in snapshot.get("entries") or []:
            if entry.get("status") != "consumed" or not entry.get("sha256"):
                continue
            for text in (entry.get("configured_path"), entry.get("resolved_path")):
                key = comparison_key(str(text)) if text else None
                if key:
                    found[key] = str(entry["sha256"])
    return found


def _recorded_base(run: Path) -> str | None:
    """The folder the run resolved its specification's relative paths in, as the run spelt it."""

    record = run / "Operation_Spec.json"
    if not record.is_file():
        return None
    source = json.loads(record.read_text(encoding="utf-8")).get("native_source") or {}
    if source.get("resolved_input_base"):
        return str(source["resolved_input_base"])
    return os.path.dirname(str(source["path"])) if source.get("path") else None
