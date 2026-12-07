"""Source components required to identify an observation dataset, and placing a file in a run."""

import glob
import os
import shutil
from pathlib import Path
from typing import Literal


def dataset_files(path: Path) -> list[Path]:
    """Files that determine a vector dataset's coordinates, attributes and CRS.

    The sidecars are looked for through the extended-length spelling of the folder, because a
    raw archive's folders can lie past Windows' 260-character limit, and with the name escaped,
    because a delivered name can hold glob characters ("Lines [2].shp"). They are named as the
    caller spelt the path.
    """
    from mining_pipeline.core.datasets.paths import accessible_path

    path = Path(path)
    if path.suffix.casefold() != ".shp":
        return [path]
    return [
        path.with_name(p.name)
        for p in sorted(accessible_path(path.parent).glob(glob.escape(path.stem) + ".*"))
        if p.suffix.casefold() in {".shp", ".shx", ".dbf", ".prj", ".cpg"}
    ]


def dataset_components(path: Path) -> list[dict[str, str]]:
    """Each file of a dataset (:func:`dataset_files`) by its suffix and SHA-256, in order."""
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    return [{"suffix": p.suffix.casefold(), "sha256": sha256_file(p)} for p in dataset_files(path)]


def components_sha256(components: list[dict[str, str]]) -> str:
    """The digest of a dataset from its :func:`dataset_components`: a single file's own SHA-256,
    so a one-file dataset is named as the register and the Sources sheets name its file, else
    one digest over every component."""
    from mining_pipeline.core.datasets.fingerprints import sha256_value

    return components[0]["sha256"] if len(components) == 1 else sha256_value(components)


def dataset_sha256(path: Path) -> str:
    """One digest for a dataset: its file's own, every component's when it has several, or, for
    a folder dataset (a file geodatabase), every member's under its path in the folder.

    A shapefile's geometry lives in the .shp, but its attributes, CRS and text encoding live in
    the sidecars, so two deliveries with an identical .shp can still say different things.
    """
    from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
    from mining_pipeline.core.datasets.paths import iter_file_paths

    path = Path(path)
    if path.is_dir():
        root = path.resolve()
        return sha256_value(
            [
                {"path": member.relative_to(root).as_posix(), "sha256": sha256_file(member)}
                for member in iter_file_paths(root)
            ]
        )
    return components_sha256(dataset_components(path))


def adopt_file(source: Path, destination: Path) -> Literal["hardlink", "copy"]:
    """Place ``source`` at ``destination`` without changing a byte.

    A hard link costs no space and keeps the run self-contained; it needs both on one volume.
    Elsewhere the file is copied. Neither ever writes to ``source``.
    """

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    try:
        os.link(source, destination)
        return "hardlink"
    except OSError:
        shutil.copy2(source, destination)
        return "copy"
