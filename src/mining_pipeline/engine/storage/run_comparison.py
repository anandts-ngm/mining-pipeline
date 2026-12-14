"""Two sealed runs compared: what each was asked and read, the code and software each ran on,
and how their outputs differ, value by value within a tolerance.

``mining-pipeline runs compare <new> <old>`` judges a rerun against the run it may replace (a
library swapped, a dependency upgraded, a setting changed) the same way every time. Both runs are
read through ``load_run_manifest``, which verifies every seal, and each must have finished and
sealed every phase it ran; runs of different operations are refused unless the caller asks for
them. A file sealed in both runs is byte-identical when both seals record one SHA-256; otherwise a
format ``value_comparison`` reads is compared value by value, and any other file (pictures,
documents, pages, QGIS projects, the 3-D view's exports) by its bytes alone. Those files are made
from the numbers the tables, grids, models and records hold, as the intake rule says of the files
it refuses, so they are listed but do not decide the verdict: a PDF's creation date alone would
otherwise make every package run differ. A computation's working state (the IP inversions'
checkpoints, ``package_lineage.WORKING_STATE_FOLDERS``) is listed and not compared either: its
folders are named by a hash of what each fit read, so a rerun's never pair with its original's.

The operation's own records are not outputs. Its invocation, its native specification and the
values it read over the processing standard (``Operation_Spec.json``) are compared field by field
as the runs' settings; of its facts (``Operation_Facts.json``) only the result is an output, the
rest restating the invocation, the inputs and the number of files written. Inputs are matched by
path, then by content (a file moved), then by file name. The code is told by the runs' code
identity (the hash of the modules each imported, ``core/datasets/code_identity.py``), since a run
records no commit, and the software by each package's version.

Nothing is written inside either run: the report is a folder of its own.
"""

from __future__ import annotations

import csv
import io
import os
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.package_lineage import WORKING_STATE_FOLDERS
from mining_pipeline.core.datasets.paths import accessible_path, comparison_key
from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
from mining_pipeline.core.datasets.value_comparison import (
    NOT_MATCHED,
    FileComparison,
    Quantity,
    Rules,
    Tolerance,
    compare_files,
    compare_records,
    value_form,
)
from mining_pipeline.engine.input_snapshot import InputSnapshotEntry
from mining_pipeline.engine.storage.run_inventory import RunFolder, is_run_folder, succeeded
from mining_pipeline.engine.storage.run_manifest import RunManifest, load_run_manifest
from mining_pipeline.products.map_sheets import MISSING
from mining_pipeline.strict_json import StrictJSONError, load_json

#: The exit status of ``runs compare``: the outputs the same, the outputs differ, or no comparison.
SAME, DIFFERENT, FAILED = 0, 1, 2

#: The records of what a sealed phase's operation was asked (``operations.OperationPhase.run``),
#: compared as the runs' settings under these names.
SETTINGS_RECORDS = {
    "Operation_Invocation.json": "invocation",
    "Operation_Native_Spec.json": "specification",
}
#: Of this record only ``native_source.read_over_standard`` is compared, as a setting.
SPEC_RECORD = "Operation_Spec.json"
STANDARD_SETTINGS = "read over the processing standard"
#: Of this record only ``result`` is compared, as an output.
FACTS_RECORD = "Operation_Facts.json"

IDENTICAL = "byte-identical"
WITHIN = "same within the tolerance"
CHANGED = "changed"
UNREADABLE = "could not be read"
BYTES = "bytes differ"
NEW_ONLY = "in the new run only"
OLD_ONLY = "in the old run only"
SETTINGS = "operation record (under Settings)"
#: A file in a working-state folder (``package_lineage.WORKING_STATE_FOLDERS``): the checkpoints a
#: later run may resume from, in folders named by a hash of what each fit read, so a rerun's are
#: in other folders than its original's. They are listed, not compared; the models they hold are
#: compared in the tables and grids the run delivers.
WORKING_STATE = "working state (checkpoints), not compared"
#: The file states that make two runs' outputs differ.
DIFFERING = (CHANGED, UNREADABLE, NEW_ONLY, OLD_ONLY)

#: How an input of one run compares with the other run's (``InputMatch.how``).
INPUT_SAME = "the same"
INPUT_CHANGED = "changed"
INPUT_MOVED = "same bytes in another folder"
INPUT_MOVED_CHANGED = "changed, in another folder"
INPUT_OLD_ONLY = "in the old run only"
INPUT_NEW_ONLY = "in the new run only"

#: The execution identity's fields, in words.
IDENTITY_NAMES = {
    "code_version": "code (the runner's import closure)",
    "workflow_code_sha256": "operation code (its import closure)",
    "environment_sha256": "software (the execution environment)",
    "parameters_sha256": "parameters",
    "project_configuration_sha256": "project configuration",
    "input_register_sha256": "input register",
    "methodology_contract_sha256": "methodology contract",
    "execution_policy_sha256": "execution policy",
    "phase_inputs_sha256": "inputs (every phase's snapshot)",
    "workflow_sha256": "operation binding",
}

#: Rows a table of the summary shows before it points to the CSV.
SHOWN = 25


@dataclass(frozen=True)
class SealedRun:
    """A finished run read through its verified manifest, with its sealed files by path."""

    folder: RunFolder
    manifest: RunManifest
    files: dict[str, RunOutputArtifact]

    @property
    def run_id(self) -> str:
        return self.folder.run_id

    @property
    def path(self) -> Path:
        return self.folder.path

    @property
    def workflow(self) -> str:
        return str((self.manifest.workflow or {}).get("id") or "")

    @property
    def hours(self) -> float | None:
        try:
            started = datetime.fromisoformat(self.manifest.started_at)
            finished = datetime.fromisoformat(self.manifest.finished_at)
        except ValueError:
            return None
        return (finished - started).total_seconds() / 3600

    def file(self, relative: str) -> Path:
        return self.path / relative

    @property
    def scientific(self) -> Path:
        """The scientific folder of the one phase an operation run seals."""

        phases = [phase.phase_id for phase in self.manifest.phases]
        if len(phases) != 1:
            raise ValueError(f"{self.run_id} ran {len(phases)} phases; one is expected")
        return self.path / "phases" / phases[0] / "scientific"


def run_path(text: str, new_run: Path) -> Path:
    """The run folder ``text`` names: a folder, else a run id in the runs root of ``new_run``."""

    path = Path(text)
    if path.is_dir() or path.name != text:
        return path
    return Path(os.path.abspath(new_run)).parent / text


def read_sealed_run(path: Path, workflow: str | None = None) -> SealedRun:
    """The run at ``path``, its seals verified; it must have finished with every phase sealed
    and, where ``workflow`` is given, be a run of that operation."""

    path = Path(os.path.abspath(path))
    if not is_run_folder(path):
        raise ValueError(f"{path} is not a run folder: it holds no run_manifest.json and phases/")
    folder = RunFolder(path.parent, path.name)
    manifest = load_run_manifest(folder.layout)
    if not succeeded(manifest):
        reason = manifest.error or "unfinished, failed or a dry run"
        raise ValueError(
            f"run {folder.run_id} did not finish with every phase sealed ({reason}); it has no "
            "outputs to compare"
        )
    files = {item.path: item for phase in manifest.phases for item in phase.sealed_files}
    run = SealedRun(folder, manifest, files)
    if workflow is not None and run.workflow != workflow:
        raise ValueError(f"{run.run_id} is a {run.workflow} run, not a {workflow} run")
    return run


@dataclass(frozen=True)
class Field:
    """One field of the runs' identity or software, with each run's value."""

    name: str
    old: str
    new: str

    @property
    def same(self) -> bool:
        return self.old == self.new


@dataclass(frozen=True)
class InputMatch:
    """An input of either run, matched with the other run's: ``how`` says how they compare."""

    how: str
    old: InputSnapshotEntry | None = None
    new: InputSnapshotEntry | None = None

    @property
    def path(self) -> str:
        entry = self.new or self.old
        return entry.configured_path if entry else ""


@dataclass
class FileResult:
    """A file sealed in either run and how it compares with the other run's."""

    path: str
    status: str
    old: RunOutputArtifact | None = None
    new: RunOutputArtifact | None = None
    comparison: FileComparison | None = None
    note: str = ""

    @property
    def form(self) -> str:
        if self.comparison is not None:
            return self.comparison.form
        return value_form(self.path) or "bytes"


@dataclass
class RunComparison:
    """Two runs compared: ``old`` is the run judged against, ``new`` the run judged."""

    old: SealedRun
    new: SealedRun
    rules: Rules
    identity: list[Field]
    software: list[Field]
    settings: list[Quantity]
    setting_notes: list[str]
    inputs: list[InputMatch]
    files: list[FileResult] = field(default_factory=list)

    @property
    def differs(self) -> bool:
        return any(item.status in DIFFERING for item in self.files)

    @property
    def status(self) -> int:
        return DIFFERENT if self.differs else SAME

    def counts(self) -> dict[str, int]:
        found = Counter(item.status for item in self.files)
        states = (
            IDENTICAL,
            WITHIN,
            CHANGED,
            UNREADABLE,
            BYTES,
            SETTINGS,
            NEW_ONLY,
            OLD_ONLY,
            WORKING_STATE,
        )
        return {state: found.get(state, 0) for state in states}


def _identity(old: SealedRun, new: SealedRun) -> list[Field]:
    def hours(run: SealedRun) -> str:
        return f"{run.hours:.2f}" if run.hours is not None else ""

    def binding(run: SealedRun, key: str) -> str:
        return str((run.manifest.workflow or {}).get(key) or "")

    fields = [
        Field("run", old.run_id, new.run_id),
        Field("runs root", str(old.folder.runs_root), str(new.folder.runs_root)),
        Field("operation", old.workflow, new.workflow),
        Field("invocation", binding(old, "spec"), binding(new, "spec")),
        Field("invocation SHA-256", binding(old, "spec_sha256"), binding(new, "spec_sha256")),
        Field("started", old.manifest.started_at, new.manifest.started_at),
        Field("finished", old.manifest.finished_at, new.manifest.finished_at),
        Field("hours", hours(old), hours(new)),
        Field(
            "phases",
            ", ".join(old.manifest.selected_phases),
            ", ".join(new.manifest.selected_phases),
        ),
        Field("sealed files", str(len(old.files)), str(len(new.files))),
    ]
    old_identity = old.manifest.execution_identity
    new_identity = new.manifest.execution_identity
    for key in dict.fromkeys([*old_identity, *new_identity]):
        fields.append(
            Field(
                IDENTITY_NAMES.get(key, key), old_identity.get(key, ""), new_identity.get(key, "")
            )
        )
    return fields


def _software(old: SealedRun, new: SealedRun) -> list[Field]:
    left = old.manifest.execution_environment
    right = new.manifest.execution_environment
    return [
        Field(key.removeprefix("package:"), left.get(key, ""), right.get(key, ""))
        for key in sorted(dict.fromkeys([*left, *right]))
    ]


def _record(run: SealedRun, relative: str) -> object:
    try:
        return load_json(accessible_path(run.file(relative)), label=relative)
    except StrictJSONError:
        import json

        # A record written with NaN is read by Python's reader rather than not compared.
        return json.loads(accessible_path(run.file(relative)).read_bytes())


def _standard_settings(record: object) -> object:
    source = record.get("native_source") if isinstance(record, dict) else None
    return source.get("read_over_standard") if isinstance(source, dict) else None


def compare_settings(
    old: SealedRun, new: SealedRun, rules: Rules
) -> tuple[list[Quantity], list[str]]:
    """Each phase's invocation, native specification and values read over the processing
    standard, field by field; also notes of the records only one run holds, and of a
    methodology contract that differs where neither run records the standard's values."""

    phases = {*old.manifest.selected_phases, *new.manifest.selected_phases}
    found: list[Quantity] = []
    notes: list[str] = []
    standard_read = False
    for relative in sorted({*old.files, *new.files}):
        name = PurePosixPath(relative).name
        if name not in SETTINGS_RECORDS and name != SPEC_RECORD:
            continue
        label = SETTINGS_RECORDS.get(name, STANDARD_SETTINGS)
        if len(phases) > 1:
            label = f"{label} (phase {PurePosixPath(relative).parts[1]})"
        records = [run.files.get(relative) for run in (old, new)]
        if None in records:
            side = "old" if records[0] is not None else "new"
            notes.append(f"the {label} is recorded in the {side} run only ({relative})")
            continue
        if records[0] == records[1] and name != SPEC_RECORD:
            continue
        values = [_record(run, relative) for run in (old, new)]
        if name == SPEC_RECORD:
            values = [_standard_settings(value) for value in values]
            standard_read = standard_read or any(value is not None for value in values)
            if records[0] == records[1] or (values[0] is None and values[1] is None):
                continue
        compared = compare_records(values[0], values[1], rules)
        for quantity in compared.quantities:
            quantity.part = label
        found += compared.quantities
    contract = "methodology_contract_sha256"
    if not standard_read and old.manifest.execution_identity.get(
        contract
    ) != new.manifest.execution_identity.get(contract):
        notes.append(
            "the methodology contract differs, but neither run records the values its operation "
            "read over the processing standard, so whether that change reached the operation is "
            "not shown here"
        )
    return found, notes


def _file_name(text: str) -> str:
    return re.split(r"[\\/]", text)[-1]


def match_inputs(
    old: Sequence[InputSnapshotEntry], new: Sequence[InputSnapshotEntry]
) -> list[InputMatch]:
    """Each run's inputs matched: by path, then an unmatched pair by its bytes (one file
    elsewhere), then by a file name that only one unmatched input of each run has."""

    def by_path(entries: Sequence[InputSnapshotEntry]) -> dict[str, InputSnapshotEntry]:
        found: dict[str, InputSnapshotEntry] = {}
        for entry in entries:
            found.setdefault(comparison_key(entry.configured_path) or entry.configured_path, entry)
        return found

    left, right = by_path(old), by_path(new)
    matches: list[InputMatch] = []
    for key in [key for key in left if key in right]:
        a, b = left.pop(key), right.pop(key)
        same = (a.sha256, a.status) == (b.sha256, b.status)
        matches.append(InputMatch(INPUT_SAME if same else INPUT_CHANGED, a, b))
    by_bytes: dict[str, list[str]] = defaultdict(list)
    for key, entry in right.items():
        if entry.sha256:
            by_bytes[entry.sha256].append(key)
    for key, entry in list(left.items()):
        candidates = by_bytes.get(entry.sha256 or "") or []
        if candidates:
            matches.append(InputMatch(INPUT_MOVED, left.pop(key), right.pop(candidates.pop(0))))
    names_left = Counter(_file_name(entry.configured_path).casefold() for entry in left.values())
    names_right = Counter(_file_name(entry.configured_path).casefold() for entry in right.values())
    by_name = {_file_name(entry.configured_path).casefold(): key for key, entry in right.items()}
    for key, entry in list(left.items()):
        name = _file_name(entry.configured_path).casefold()
        if names_left[name] == 1 and names_right[name] == 1:
            matches.append(InputMatch(INPUT_MOVED_CHANGED, left.pop(key), right.pop(by_name[name])))
    matches += [InputMatch(INPUT_OLD_ONLY, old=entry) for entry in left.values()]
    matches += [InputMatch(INPUT_NEW_ONLY, new=entry) for entry in right.values()]
    return matches


def _facts_result(run: SealedRun, relative: str) -> object:
    record = _record(run, relative)
    return record.get("result") if isinstance(record, dict) else None


def compare_outputs(old: SealedRun, new: SealedRun, rules: Rules) -> list[FileResult]:
    """Every file sealed in either run, compared with the other run's file of the same path."""

    results: list[FileResult] = []
    for relative in sorted({*old.files, *new.files}):
        a, b = old.files.get(relative), new.files.get(relative)
        if not WORKING_STATE_FOLDERS.isdisjoint(PurePosixPath(relative).parts[:-1]):
            results.append(FileResult(relative, WORKING_STATE, a, b))
            continue
        if a is None or b is None:
            results.append(FileResult(relative, NEW_ONLY if a is None else OLD_ONLY, a, b))
            continue
        if a.sha256 == b.sha256:
            results.append(FileResult(relative, IDENTICAL, a, b))
            continue
        name = PurePosixPath(relative).name
        if name in SETTINGS_RECORDS or name == SPEC_RECORD:
            results.append(FileResult(relative, SETTINGS, a, b))
            continue
        if name != FACTS_RECORD and value_form(relative) is None:
            results.append(FileResult(relative, BYTES, a, b))
            continue
        try:
            if name == FACTS_RECORD:
                comparison = compare_records(
                    _facts_result(old, relative), _facts_result(new, relative), rules, "result"
                )
            else:
                comparison = compare_files(old.file(relative), new.file(relative), rules)
        except Exception as exc:
            # Readers of a dozen formats raise their own errors; one file that cannot be read is
            # reported with its reason and counted as a difference, since nothing shows it the
            # same, rather than ending the comparison of every other file.
            results.append(
                FileResult(relative, UNREADABLE, a, b, note=f"{type(exc).__name__}: {exc}")
            )
            continue
        status = CHANGED if comparison.differs else WITHIN
        results.append(FileResult(relative, status, a, b, comparison))
    return results


def compare_runs(
    new_path: Path, old_path: Path, *, tolerance: Tolerance, other_workflow: bool = False
) -> RunComparison:
    """The run at ``new_path`` compared with the run at ``old_path``."""

    new = read_sealed_run(new_path)
    old = read_sealed_run(old_path)
    if comparison_key(str(new.path)) == comparison_key(str(old.path)):
        raise ValueError(f"{new.path} is compared with itself")
    if new.workflow != old.workflow and not other_workflow:
        raise ValueError(
            f"{new.run_id} is a run of {new.workflow or 'no operation'} and {old.run_id} of "
            f"{old.workflow or 'no operation'}; compare runs of different operations only with "
            "--other-workflow"
        )
    rules = Rules(tolerance, (str(old.path), old.run_id), (str(new.path), new.run_id))
    settings, notes = compare_settings(old, new, rules)
    entries = [
        [entry for snapshot in run.manifest.input_snapshots for entry in snapshot.entries]
        for run in (old, new)
    ]
    return RunComparison(
        old=old,
        new=new,
        rules=rules,
        identity=_identity(old, new),
        software=_software(old, new),
        settings=settings,
        setting_notes=notes,
        inputs=match_inputs(entries[0], entries[1]),
        files=compare_outputs(old, new, rules),
    )


def default_output(comparison: RunComparison, now: datetime | None = None) -> Path:
    """``comparisons/<new>_vs_<old>_<UTC time>`` in the work root of the new run's runs root."""

    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    name = f"{comparison.new.run_id}_vs_{comparison.old.run_id}_{stamp}"
    return comparison.new.folder.runs_root.parent / "comparisons" / name


def prepare_output(runs: Iterable[SealedRun], folder: Path) -> Path:
    """``folder``, made: never inside any of ``runs``, and new or empty, so no report is
    replaced."""

    folder = Path(os.path.abspath(folder))
    key = comparison_key(str(folder)) or str(folder)
    for run in runs:
        inside = comparison_key(str(run.path)) or str(run.path)
        if key == inside or key.startswith(inside.rstrip(os.sep) + os.sep):
            raise ValueError(f"{folder} lies inside run {run.run_id}; a run is never written to")
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ValueError(f"{folder} exists and is not an empty folder; name a new one")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


#: The columns of ``comparison.csv``, one row per compared quantity.
COLUMNS = (
    "section",
    "item",
    "part",
    "quantity",
    "status",
    "kind",
    "alignment",
    "count_old",
    "count_new",
    "compared",
    "changed",
    "share_changed",
    "mean_old",
    "mean_new",
    "min_old",
    "min_new",
    "max_old",
    "max_new",
    "largest_difference",
    "largest_relative_difference",
    "mean_relative_difference",
    "old",
    "new",
    "note",
)


def _quantity_row(section: str, item: str, quantity: Quantity) -> dict[str, object]:
    return {
        "section": section,
        "item": item,
        "part": quantity.part,
        "quantity": quantity.name,
        "status": "changed" if quantity.changed else "same within the tolerance",
        "kind": quantity.kind,
        "alignment": quantity.alignment,
        "count_old": quantity.count_old,
        "count_new": quantity.count_new,
        "compared": quantity.compared,
        "changed": quantity.changed,
        "share_changed": quantity.share_changed,
        "mean_old": quantity.mean_old,
        "mean_new": quantity.mean_new,
        "min_old": quantity.min_old,
        "min_new": quantity.min_new,
        "max_old": quantity.max_old,
        "max_new": quantity.max_new,
        "largest_difference": quantity.largest_difference,
        "largest_relative_difference": quantity.largest_relative,
        "mean_relative_difference": quantity.mean_relative,
        "old": quantity.old,
        "new": quantity.new,
        "note": quantity.note,
    }


def table_rows(comparison: RunComparison) -> Iterator[dict[str, object]]:
    """Every compared quantity: the runs' fields, settings, inputs, software, files and values."""

    for section, fields in (("run", comparison.identity), ("software", comparison.software)):
        for item in fields:
            status = "same" if item.same else "different"
            yield {
                "section": section,
                "item": item.name,
                "status": status,
                "old": item.old,
                "new": item.new,
            }
    for quantity in comparison.settings:
        yield _quantity_row("setting", quantity.part, quantity)
    for note in comparison.setting_notes:
        yield {"section": "setting", "status": "note", "note": note}
    for match in comparison.inputs:
        paths = [entry.configured_path if entry else "" for entry in (match.old, match.new)]
        yield {
            "section": "input",
            "item": match.path,
            "status": match.how,
            "old": match.old.sha256 if match.old else "",
            "new": match.new.sha256 if match.new else "",
            "note": "" if paths[0] == paths[1] else f"{paths[0]} -> {paths[1]}",
        }
    for result in comparison.files:
        yield {
            "section": "file",
            "item": result.path,
            "status": result.status,
            "kind": result.form,
            "old": result.old.sha256 if result.old else "",
            "new": result.new.sha256 if result.new else "",
            "note": result.note
            or (
                f"{result.comparison.values} record values compared"
                if result.comparison and result.comparison.form == "record"
                else ""
            ),
        }
        if result.comparison is None:
            continue
        for shape in result.comparison.shape:
            yield {"section": "shape", "item": result.path, "status": "differs", "note": shape}
        for quantity in result.comparison.quantities:
            yield _quantity_row("value", result.path, quantity)


def _csv(comparison: RunComparison) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in table_rows(comparison):
        writer.writerow({key: "" if value is None else value for key, value in row.items()})
    return buffer.getvalue()


_HEX = re.compile(r"\b[0-9a-f]{40,}\b")
_MOMENT = re.compile(r"^\d{4}-\d{2}-\d{2}T")
#: Groups of files a table of the summary shows: folders are merged upwards until this few remain.
FOLDER_GROUPS = 12


def _number(value: float | None, digits: int = 4) -> str:
    return MISSING if value is None else f"{value:.{digits}g}"


def _share(value: float | None) -> str:
    if value is None:
        return MISSING
    if 0 < value < 0.001:
        return f"{100 * value:.2g} %"
    return f"{100 * value:.1f} %"


def _flat(value: object) -> str:
    return " ".join(str(value).split())


def _cell(value: object, limit: int) -> str:
    text = _flat(value).replace("|", "\\|")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _tail(value: object, limit: int = 60) -> str:
    """A path cut from the left, so the end that tells it apart stays."""

    text = _flat(value)
    return text if len(text) <= limit else "…" + text[-(limit - 1) :]


def _brief(value: str) -> str:
    """A run's field for the summary: a hash cut to its first 12 digits, a time to the minute."""

    if _MOMENT.match(value):
        try:
            return datetime.fromisoformat(value).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        except ValueError:
            pass
    if "\\" in value or "/" in value:
        return _tail(value)
    return _HEX.sub(lambda match: match.group()[:12] + "…", value)


def _apart(old: str, new: str, limit: int = 60) -> tuple[str, str]:
    """Two texts shown from a little before where they first differ, so the change is seen."""

    left, right = _flat(old), _flat(new)
    common = 0
    for a, b in zip(left, right, strict=False):
        if a != b:
            break
        common += 1
    start = max(0, common - 20)
    if start:
        left, right = "…" + left[start:], "…" + right[start:]
    return _cell(left, limit), _cell(right, limit)


def _table(headers: Sequence[str], rows: Iterable[Sequence[object]], limit: int = 60) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(_cell(value, limit) for value in row) + " |" for row in rows]
    return lines


def _more(total: int, shown: int) -> list[str]:
    return ["", f"{total - shown} more in comparison.csv."] if total > shown else []


def _verdict(comparison: RunComparison) -> list[str]:
    counts = comparison.counts()
    both = sum(counts[state] for state in (IDENTICAL, WITHIN, CHANGED, UNREADABLE, BYTES, SETTINGS))
    one_run = counts[NEW_ONLY] + counts[OLD_ONLY]
    if comparison.differs:
        head = "**The outputs differ.**"
    else:
        head = "**The outputs are the same within the tolerance.**"
    parts = [
        f"Of {both} files in both runs {counts[IDENTICAL]} are byte-identical, "
        f"{counts[WITHIN]} the same within the tolerance and {counts[CHANGED]} changed beyond it"
    ]
    if counts[UNREADABLE]:
        parts.append(f"{counts[UNREADABLE]} could not be read")
    if counts[BYTES]:
        parts.append(f"{counts[BYTES]} compared by their bytes only differ")
    if one_run:
        parts.append(f"{one_run} are in one run only")
    if counts[WORKING_STATE]:
        parts.append(
            f"{counts[WORKING_STATE]} of working state (checkpoints) are listed, not compared"
        )
    text = "; ".join(parts) + "."
    return [f"{head} {text} Exit status {comparison.status}."]


def _reading(comparison: RunComparison) -> list[str]:
    tolerance = comparison.rules.tolerance
    return [
        f"Two values are the same when they differ by no more than {tolerance.absolute:g} plus "
        f"{tolerance.relative:g} of the larger of the two (a value stored in single precision: "
        "at least two units of its last digit). The relative difference is the difference over "
        "the larger value, 0 to 2 whatever the units; a value in one run only, a text or a "
        "geometry that differs counts 1. The mean relative difference averages it over every "
        "value compared, so 0.05 means the values moved by 5 % on average. Pictures, documents, "
        "pages and projects are made from the numbers compared here; they are listed where "
        "their bytes differ and do not decide the verdict.",
    ]


def _runs_section(comparison: RunComparison) -> list[str]:
    rows = [
        (item.name, _brief(item.old), _brief(item.new), "yes" if item.same else "no")
        for item in comparison.identity
        if item.name != "started"
    ]
    return [
        "## The two runs",
        "",
        *_table(("", "old", "new", "same"), rows),
        "",
        "A run records no commit: its code is told by the hash of the modules it imported. "
        "Hashes are cut to their first 12 digits here; comparison.csv holds them whole.",
    ]


def _settings_section(comparison: RunComparison) -> list[str]:
    lines = ["## Settings", ""]
    differing = comparison.settings
    if not differing:
        lines.append("The invocations, specifications and standard values read are the same.")
    else:
        changed = sum(1 for item in differing if item.changed)
        lines += [f"{changed} {'setting differs' if changed == 1 else 'settings differ'}.", ""]
        rows = [(item.part, item.name, *_apart(item.old, item.new)) for item in differing]
        lines += _table(("record", "setting", "old", "new"), rows[:SHOWN])
        lines += _more(len(differing), SHOWN)
    for note in comparison.setting_notes:
        lines += ["", f"Note: {note}."]
    return lines


def _folder(path: str) -> str:
    return _tail("\\".join(re.split(r"[\\/]", path)[:-1]) or ".", 50)


def _inputs_section(comparison: RunComparison) -> list[str]:
    found = Counter(match.how for match in comparison.inputs)
    lines = [
        "## Inputs",
        "",
        f"{sum(found.values())} inputs: "
        + "; ".join(f"{count} {how}" for how, count in found.most_common())
        + ".",
    ]
    differing = [match for match in comparison.inputs if match.how != INPUT_SAME]
    if not differing:
        return lines
    groups: dict[tuple[str, str, str], list[InputMatch]] = defaultdict(list)
    for match in differing:
        folders = [
            _folder(entry.configured_path) if entry else "" for entry in (match.old, match.new)
        ]
        groups[(match.how, folders[0], folders[1])].append(match)
    rows = [
        (
            how,
            old,
            new,
            _file_name(members[0].path) if len(members) == 1 else f"{len(members)} files",
        )
        for (how, old, new), members in groups.items()
    ]
    lines += [
        "",
        *_table(("how", "old folder", "new folder", "input"), rows[:SHOWN]),
        *_more(len(rows), SHOWN),
    ]
    return lines


def _software_section(comparison: RunComparison) -> list[str]:
    differing = [item for item in comparison.software if not item.same]
    lines = ["## Software", ""]
    if not differing:
        return [*lines, "The same Python, packages and libraries, at the same versions."]
    count = len(differing)
    lines += [f"{count} {'version differs' if count == 1 else 'versions differ'}.", ""]
    lines += _table(
        ("package", "old", "new"), [(item.name, item.old, item.new) for item in differing]
    )
    return lines


def _changed(
    comparison: RunComparison, *, texts: bool, records: bool | None = None
) -> list[tuple[FileResult, Quantity]]:
    """The quantities that changed: texts or numbers and geometries, of records or of the other
    forms (``records`` None for both), in the order the files were compared."""

    found: list[tuple[FileResult, Quantity]] = []
    for result in comparison.files:
        if result.comparison is None:
            continue
        if records is not None and (result.comparison.form == "record") != records:
            continue
        found += [
            (result, quantity)
            for quantity in result.comparison.quantities
            if quantity.changed and (quantity.kind == "text") == texts
        ]
    return found


def _by_size(found: list[tuple[FileResult, Quantity]]) -> list[tuple[FileResult, Quantity]]:
    """The changes largest first. Values that could not be paired (a list of numbers that grew
    or shrank) count 1 by convention rather than by measure, so they follow the measured ones."""

    return sorted(
        found,
        key=lambda pair: (
            pair[1].alignment == NOT_MATCHED,
            -(pair[1].mean_relative or 0.0),
            -(pair[1].largest_relative or 0.0),
            pair[0].path,
            pair[1].part,
            pair[1].name,
        ),
    )


def _largest_changes(comparison: RunComparison) -> list[str]:
    ranked = _by_size(_changed(comparison, texts=False, records=False))
    if not ranked:
        return []
    rows = [
        (
            _tail(_file_name(result.path), 40),
            quantity.part,
            quantity.name,
            quantity.compared,
            _share(quantity.share_changed),
            _number(quantity.mean_relative),
            _number(quantity.largest_relative),
            _number(quantity.largest_difference),
            f"{_number(quantity.mean_old, 6)} → {_number(quantity.mean_new, 6)}"
            if quantity.kind == "number"
            else "",
        )
        for result, quantity in ranked[:SHOWN]
    ]
    return [
        "",
        "### Largest changes in tables, grids and models",
        "",
        "Numbers and geometries, ranked by the mean relative difference; the share is of the "
        "values compared, and a geometry's largest difference is how far it moved.",
        "",
        *_table(
            (
                "file",
                "part",
                "quantity",
                "values",
                "changed",
                "mean relative difference",
                "largest relative difference",
                "largest difference",
                "mean old → new",
            ),
            rows,
        ),
        *_more(len(ranked), SHOWN),
    ]


def _record_numbers(comparison: RunComparison) -> list[str]:
    ranked = _by_size(_changed(comparison, texts=False, records=True))
    if not ranked:
        return []

    def value(mean: float | None, count: int) -> str:
        return f"mean {_number(mean, 6)}" if count > 1 else _number(mean, 6)

    rows = [
        (
            _tail(_file_name(result.path), 40),
            _tail(quantity.name, 50),
            value(quantity.mean_old, quantity.count_old),
            value(quantity.mean_new, quantity.count_new),
            _number(quantity.mean_relative),
            quantity.note,
        )
        for result, quantity in ranked[:SHOWN]
    ]
    return [
        "",
        "### Numbers that changed in records",
        "",
        "Ranked by the relative difference (of a list of numbers, the mean).",
        "",
        *_table(("file", "value", "old", "new", "relative difference", "note"), rows),
        *_more(len(ranked), SHOWN),
    ]


def _texts_changed(comparison: RunComparison) -> list[str]:
    found = _changed(comparison, texts=True)
    if not found:
        return []
    rows = [
        (
            _tail(_file_name(result.path), 40),
            quantity.part,
            _tail(quantity.name, 40),
            f"{quantity.changed} of {quantity.compared}",
            *_apart(quantity.old, quantity.new, 50),
        )
        for result, quantity in found[:SHOWN]
    ]
    return [
        "",
        "### Texts that changed",
        "",
        "Each shown from a little before its first change; a column's first changed text.",
        "",
        *_table(("file", "part", "text", "changed", "old", "new"), rows),
        *_more(len(found), SHOWN),
    ]


def _shapes(comparison: RunComparison) -> list[str]:
    rows = [
        (_tail(_file_name(result.path), 40), result.note)
        for result in comparison.files
        if result.status == UNREADABLE
    ]
    rows += [
        (_tail(_file_name(result.path), 40), shape)
        for result in comparison.files
        if result.comparison
        for shape in result.comparison.shape
    ]
    if not rows:
        return []
    return [
        "",
        "### Shapes that differ and files not read",
        "",
        *_table(("file", "how"), rows[:SHOWN], limit=200),
        *_more(len(rows), SHOWN),
    ]


def folder_groups(paths: Sequence[str], limit: int = FOLDER_GROUPS) -> dict[str, list[str]]:
    """``paths`` grouped by folder, folders merged into their parents until at most ``limit``
    groups remain (or only the top folders do), so a cache of a hundred hashed folders reads as
    one line."""

    parts = [PurePosixPath(path).parent.parts for path in paths]
    depth = max((len(folder) for folder in parts), default=0)
    while True:
        groups: dict[str, list[str]] = defaultdict(list)
        for path, folder in zip(paths, parts, strict=True):
            groups["/".join(folder[:depth]) or "."].append(path)
        if len(groups) <= limit or depth <= 1:
            return dict(groups)
        depth -= 1


def _files_by_folder(comparison: RunComparison) -> list[str]:
    lines: list[str] = []
    for status, title in (
        (BYTES, "Files compared by their bytes only that differ"),
        (NEW_ONLY, "Files in the new run only"),
        (OLD_ONLY, "Files in the old run only"),
        (WORKING_STATE, "Working state (checkpoints), listed and not compared"),
    ):
        members = [result.path for result in comparison.files if result.status == status]
        if not members:
            continue
        rows = []
        groups = sorted(folder_groups(members).items(), key=lambda item: -len(item[1]))
        for folder, paths in groups:
            folders = len({str(PurePosixPath(path).parent) for path in paths})
            if len(paths) == 1:
                named = _file_name(paths[0])
            elif folders > 1:
                named = f"{len(paths)} files in {folders} folders"
            else:
                named = f"{len(paths)} files"
            rows.append((_tail(folder), named))
        lines += ["", f"### {title}", "", *_table(("folder", "files"), rows)]
    return lines


def _outputs_section(comparison: RunComparison) -> list[str]:
    counts = comparison.counts()
    return [
        "## Outputs",
        "",
        *_table(("files", "count"), [(state, count) for state, count in counts.items() if count]),
        *_largest_changes(comparison),
        *_record_numbers(comparison),
        *_texts_changed(comparison),
        *_shapes(comparison),
        *_files_by_folder(comparison),
    ]


def summary(comparison: RunComparison) -> str:
    """The comparison for a reader: what changed and by how much, the largest changes first."""

    new, old = comparison.new, comparison.old
    lines = [f"# {new.run_id} against {old.run_id}", ""]
    if new.workflow != old.workflow:
        lines += [
            f"**These are runs of different operations: {old.workflow} (old) and "
            f"{new.workflow} (new).** Their files are compared by path all the same.",
            "",
        ]
    else:
        lines += [f"Both are runs of `{new.workflow}`.", ""]
    lines += [*_verdict(comparison), "", *_reading(comparison), ""]
    for section in (
        _runs_section,
        _settings_section,
        _inputs_section,
        _software_section,
        _outputs_section,
    ):
        lines += [*section(comparison), ""]
    return "\n".join(lines).rstrip() + "\n"


def write_report(comparison: RunComparison, folder: Path) -> dict[str, Path]:
    """``comparison.md`` (the summary) and ``comparison.csv`` (every compared quantity) in
    ``folder``, made by ``prepare_output``."""

    folder = prepare_output((comparison.old, comparison.new), folder)
    written = {"summary": folder / "comparison.md", "table": folder / "comparison.csv"}
    atomic_bytes(written["summary"], summary(comparison).encode("utf-8"))
    atomic_bytes(written["table"], _csv(comparison).encode("utf-8"))
    return written


def report_facts(comparison: RunComparison, written: dict[str, Path]) -> dict[str, Any]:
    """What the command prints: the verdict, the counts and where the report is."""

    return {
        "new": str(comparison.new.path),
        "old": str(comparison.old.path),
        "operation": comparison.new.workflow,
        "outputs": "differ" if comparison.differs else "same within the tolerance",
        "exit_status": comparison.status,
        "files": comparison.counts(),
        "settings_differing": sum(1 for item in comparison.settings if item.changed),
        "inputs_differing": sum(1 for item in comparison.inputs if item.how != INPUT_SAME),
        "software_differing": sum(1 for item in comparison.software if not item.same),
        "tolerance": {
            "absolute": comparison.rules.tolerance.absolute,
            "relative": comparison.rules.tolerance.relative,
        },
        **{name: str(path) for name, path in written.items()},
    }
