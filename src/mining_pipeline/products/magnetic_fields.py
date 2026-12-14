"""The licence field of a finished ``magnetics.process`` run as the magnetics package's licence
sheets draw it: a grid of the run's widest field (the merged field, else the flown survey's, else
the walking survey's), the cells the run marked inferred left blank in a merged field, its colour
scale, the name of its survey and the notes its sheet gives it.

The package's licence sheets (``magnetics_package``) and the 3-D view's magnetic ground pictures
(``licence_scene.magnetic_pictures``) both read a field here, so the two draw a grid alike.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.products import magnetic_grids, magnetic_maps
from mining_pipeline.products.magnetics_package_notes import (
    _merged_label,
    _rtp_note,
    _surface_note,
)
from mining_pipeline.products.magnetics_run import MagneticRun

__all__ = ["SCOPES", "SCOPE_LABELS", "LicenceGrid", "licence_grid", "licence_scope"]

#: A run's fields, in the order the licence sheets take the first the run gridded.
SCOPES = ("merged", "airborne", "ground")
#: What a block of a flown or walked field is called; its whole field is that survey's, and a
#: merged field is called by what it merges (``magnetics_package_notes._merged_label``).
SCOPE_LABELS = {"airborne": "Airborne block", "ground": "Walking block"}


def licence_scope(run: MagneticRun) -> str | None:
    """The field the licence sheets draw: the first of :data:`SCOPES` the run gridded."""

    return next((scope for scope in SCOPES if scope in run.grids), None)


@dataclass(frozen=True)
class LicenceGrid:
    """One grid of a run's licence field as its sheet draws it: the field (``scope``) and the
    product (``name``), the file, its values (NaN where it holds none or, in a merged field, where
    the run marked the cell inferred), its georeferencing and tags, its colour scale
    over the values drawn (``magnetic_grids.scale``), its survey's name and the notes its sheet
    gives it, in order: where it was predicted and how it meets that surface, the inferred cells
    left blank, and the reduction to the pole's inclination and assumption (blank where none
    applies)."""

    scope: str
    name: str
    path: Path
    values: np.ndarray
    transform: Any
    crs: Any
    tags: dict[str, str]
    scale: Any
    survey: str
    notes: tuple[str, ...]


def licence_grid(run: MagneticRun, name: str, scope: str | None = None) -> LicenceGrid:
    """Grid ``name`` of ``run``'s licence field (``scope``, :func:`licence_scope` where none is
    given)."""

    import rasterio

    scope = scope or licence_scope(run)
    if scope is None:
        raise ValueError(f"{run.folder} holds no magnetic grid")
    path = run.grids[scope][name]
    with rasterio.open(path) as dataset:
        values = dataset.read(1, masked=True).filled(np.nan).astype(float)
        transform, tags, crs = dataset.transform, dataset.tags(), dataset.crs
    merged = scope == "merged"
    blank = (
        magnetic_maps.inferred_cells(run.inferred_mask, values.shape, transform) if merged else None
    )
    if blank is not None:
        values[blank] = np.nan
    notes = (
        _surface_note(tags, name, prefix="merged_" if merged else ""),
        magnetic_maps.inferred_note(tags) if blank is not None else "",
        *_rtp_note(run, scope, name),
    )
    return LicenceGrid(
        scope=scope,
        name=name,
        path=path,
        values=values,
        transform=transform,
        crs=crs,
        tags=tags,
        scale=magnetic_grids.scale(name, values),
        survey=(
            _merged_label(run) if merged else f"{SCOPE_LABELS[scope].removesuffix(' block')} survey"
        ),
        notes=notes,
    )
