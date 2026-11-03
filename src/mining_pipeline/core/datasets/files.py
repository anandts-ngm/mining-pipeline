"""Source components required to identify an observation dataset, and placing a file in a run."""

import os
import shutil
from pathlib import Path
from typing import Literal


def dataset_files(path: Path) -> list[Path]:
    """Files that determine a vector dataset's coordinates, attributes and CRS."""
    path = Path(path)
    if path.suffix.casefold() != ".shp":
        return [path]
    return [
        p
        for p in sorted(path.parent.glob(path.stem + ".*"))
        if p.suffix.casefold() in {".shp", ".shx", ".dbf", ".prj", ".cpg"}
    ]


def dataset_sha256(path: Path) -> str:
    """One digest for a dataset: its file's own, or every component's when it has several.

    A shapefile's geometry lives in the .shp, but its attributes, CRS and text encoding live in
    the sidecars, so two deliveries with an identical .shp can still say different things.
    """
    from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value

    components = dataset_files(path)
    if len(components) == 1:
        return sha256_file(components[0])
    return sha256_value(
        [{"suffix": p.suffix.casefold(), "sha256": sha256_file(p)} for p in components]
    )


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
