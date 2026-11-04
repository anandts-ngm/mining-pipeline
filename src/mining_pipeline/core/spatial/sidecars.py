"""Sidecar detection.

Sidecar metadata travels with its parent raster or vector file and is never orphaned: an
operation binds a parent file's sidecars as inputs with it. A sidecar shares its parent's stem
(``.tfw``, ``.aux.xml``, ``.ovr`` ...) in the same directory.
"""

from __future__ import annotations

from pathlib import Path

# Sidecar suffixes recognised by the methodology.
SIDECAR_SUFFIXES: tuple[str, ...] = (
    ".terrain-source.json",
    ".terrain.json",
    ".tif.aux.xml",
    ".tif.ovr",
    ".aux.xml",
    ".msk",
    ".ovr",
    ".tfw",
    ".jgw",
    ".pgw",
    ".wld",
    ".rpc",
    ".eph",
    ".rrd",
    ".prj",
    ".txt",
    # ESRI shapefile components. The list above grew around one area's raster inputs, where .prj
    # was the only companion that mattered. A shapefile is not one file: without .shx and .dbf it
    # does not open at all, so copying the .shp alone produced a working copy of nothing.
    ".shx",
    ".dbf",
    ".cpg",
    ".sbn",
    ".sbx",
    ".qix",
    ".shp.xml",
    ".qmd",
)


def is_sidecar(path: str | Path) -> bool:
    """True if ``path``'s name ends with a known sidecar suffix."""
    name = Path(path).name.lower()
    return any(name.endswith(s) for s in SIDECAR_SUFFIXES)


def find_sidecars(parent: Path) -> list[Path]:
    """Return sibling sidecar files that belong to ``parent`` (same dir, same stem)."""
    parent = Path(parent)
    folder = parent.parent
    if not folder.exists():
        return []
    stem = parent.stem  # e.g. "X" for "X.tif"
    full = parent.name  # e.g. "X.tif"
    found: list[Path] = []
    for sib in sorted(folder.iterdir()):
        if sib == parent or not sib.is_file() or not is_sidecar(sib):
            continue
        sib_name = sib.name
        # Match either "<full>.<sidecarext>" (X.tif.ovr) or "<stem>.<sidecarext>" (X.tfw).
        if sib_name.startswith(full + ".") or Path(sib_name).stem == stem:
            found.append(sib)
    return found
