"""The layers a package specification names: the terrain, the licence boundary and the areas.

Every package workflow reads them alike, so a package draws the files its run binds. A package
that draws a run reaches the runs that run read through its record of its inputs
(``bound_input``, ``bound_inputs``).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, overload

from mining_pipeline.core.datasets.paths import beside

__all__ = [
    "background",
    "bound_input",
    "bound_inputs",
    "package_lineage",
    "presentation_layers",
    "source_paths",
]


def background(satellite_run: Path | None, *, boundary=None, terrain: Path | None = None):
    """The satellite background a package draws from the ``remote-sensing.process`` run it
    names (``satellite_run``, its scientific folder): the run's natural colour clearest over the
    licence ``boundary`` (a GeoDataFrame), shaded by ``terrain``
    (``satellite_background.read_background``). ``None`` where the package names no run, so it
    draws as it does without one."""

    from mining_pipeline.products.satellite_background import read_background

    if satellite_run is None:
        return None
    return read_background(Path(satellite_run).resolve(), within=boundary, terrain=terrain)


def presentation_layers(spec, base: Path) -> dict[str, Any]:
    """``boundary`` (a GeoDataFrame or ``None``), ``areas`` ((name, geometry) pairs) and
    ``terrain`` (a path or ``None``) of a ``sheet_package.PresentationSpec``, in its EPSG, and
    ``geology`` (``geology_map.GeologyLayer``s) where the specification declares a map."""

    from mining_pipeline.core.spatial.vector_io import read_boundary_in, read_layer_in
    from mining_pipeline.products import geology_map

    geology = geology_map.read_all(getattr(spec, "geology", ()), base, spec.epsg)
    return ({"geology": geology} if geology else {}) | {
        "boundary": None
        if spec.boundary is None
        else read_boundary_in(beside(spec.boundary, base), spec.epsg),
        "areas": [
            (
                item.name,
                read_layer_in(
                    beside(item.path, base), item.layer, spec.epsg, feature=item.feature
                ).geometry.union_all(),
            )
            for item in spec.areas
        ],
        "terrain": beside(spec.terrain, base) if spec.terrain else None,
    }


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the terrain, the boundary, the area outlines (its
    ``areas`` or ``detail_areas``), the geological maps and the governance records its Sources
    read."""

    from mining_pipeline.core.datasets.package_lineage import origin_tables

    found = [beside(spec[key], base) for key in ("terrain", "boundary") if spec.get(key)]
    found += [
        beside(item["path"], base)
        for key in ("areas", "detail_areas")
        for item in spec.get(key, [])
    ]
    found += [beside(item["path"], base) for item in spec.get("geology", [])]
    for register in spec.get("provenance", []):
        found += origin_tables(beside(register["folder"], base))
    return [path for path in dict.fromkeys(found) if path.exists()]


def package_lineage(spec, base: Path, runs, own: Sequence[Path] = ()):
    """The runs behind ``runs`` and every file behind the package (``package_lineage.lineage``)
    with its archive path and Drive origin: the files the runs read, back to the raw data, and
    the files the package reads itself (``own``: its terrain, outlines and specification).
    Returns the run records and the files."""

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.package_lineage import (
        SourceFile,
        drive_origins,
        lineage,
        with_origins,
    )

    records, files = lineage(Path(run) for run in runs)
    held = {(str(item.path).casefold(), item.sha256) for item in files}
    mine = []
    for path in dict.fromkeys(Path(item) for item in own):
        if not path.is_file():
            continue
        digest = sha256_file(path)
        if (str(path).casefold(), digest) not in held:
            mine.append(
                SourceFile(
                    path=str(path),
                    sha256=digest,
                    size_bytes=path.stat().st_size,
                    role="package",
                    read_by="this package",
                )  # fmt: skip
            )
    origins = {}
    for register in spec.provenance:
        origins.update(drive_origins(beside(register.folder, base), beside(register.root, base)))
    archive = beside(spec.archive_root, base) if spec.archive_root else None
    return records, with_origins([*mine, *files], archive_root=archive, origins=origins)


@overload
def bound_input(folder: Path, key: str, *, optional: Literal[False] = False) -> Path: ...


@overload
def bound_input(folder: Path, key: str, *, optional: bool) -> Path | None: ...


def bound_input(folder: Path, key: str, *, optional: bool = False) -> Path | None:
    """The folder the run whose scientific folder is ``folder`` read as its input ``key``, as its
    operation recorded it (``Operation_Spec.json``); None where ``optional`` and the run read
    none. Where that input was a sealed run, its manifest must still be the one the run bound,
    so a rewritten or removed run is never read in its place."""

    found = bound_inputs(folder, key)
    if not found:
        if optional:
            return None
        raise ValueError(f"{Path(folder)} records no input {key}")
    if len(found) != 1:
        raise ValueError(f"{Path(folder)} read {len(found)} folders as its {key}, not one")
    return found[0]


def bound_inputs(folder: Path, key: str) -> list[Path]:
    """Every folder the run whose scientific folder is ``folder`` read as its input ``key``
    (one, or a list), as its operation recorded it (``Operation_Spec.json``); none where it read
    none. Each one that was a sealed run must still have the manifest the run bound, so a
    rewritten or removed run is never read in its place."""

    import json

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.engine.storage.run_storage import RunLayout

    folder = Path(folder)
    record_path = folder / "Operation_Spec.json"
    if not record_path.is_file():
        raise ValueError(f"{folder} holds no record of its inputs (Operation_Spec.json)")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    paths = (record.get("resolved_inputs") or {}).get(key) or []
    sealed = (record.get("sealed_run_inputs") or {}).get(key) or []
    for item in sealed if isinstance(sealed, list) else [sealed]:
        if not isinstance(item, dict):
            continue
        manifest = RunLayout(Path(str(item["runs_root"])), str(item["run_id"])).manifest_path
        if not manifest.is_file() or sha256_file(manifest) != item["manifest_sha256"]:
            raise ValueError(
                f"run {item['run_id']}, which {folder} read as its {key}, has changed or gone since"
            )
    return [Path(str(path)) for path in (paths if isinstance(paths, list) else [paths])]
