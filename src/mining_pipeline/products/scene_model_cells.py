"""The cells of each 3-D model a licence's 3-D view draws shells from, carried with the view for
its sections at any angle and its volumes (``viewer/scene_model_cells.ts``).

A model is carried as its own cells, never resampled: the octree of its mesh (which cells it
holds, at their own sizes), each cell's value of the shell's quantity as the model holds it, and
what the view's solids judge of each cell (:data:`FLAG_VALUE` and the flags after it). The page
draws a section through the model between the centres of its cells by the rule the packages draw
their model sections by (``section_interpolation.between``), so each cell also carries how far
its tent reaches along each axis on each side and which cells' tents cut its own: both are
worked out here, once, by ``section_interpolation.tents`` itself, and the page only reads them.
Which cells touch which the page finds from the octree.

What the view's solids judge is read as they read it (``scene_models.shell_reading`` and
``shell_values``): a cell is inside (:data:`FLAG_INSIDE`) where the shell's own values hold it
(not held at a bound of the inversion, not below the sensitivity floor its run cut the model at),
its depth-of-investigation index is at most the level its inversion judged it at, and its centre
lies under the ground, above the core depth and inside the footprint the run drew its bodies
within (``bodies.column_limits``). A cell held by all but the depth of investigation is beyond
it (:data:`FLAG_BEYOND`): a volume draws a magnetic model's only on the reader's demand, as the
view draws a magnetic shell's part beyond it, and an IP model's not at all, as it draws no part
of an IP shell beyond it.

A section is drawn as the packages draw a model (``ip_section_display.volume_section``, the IP
package's depth slices, ``drill_package_sections``), not as the solids are cut: over every cell
holding a value in the run's footprint reaching above its core depth (:data:`FLAG_SECTION`),
whatever its depth of investigation, its sensitivity or a bound of the inversion, from the core
depth below the ground the view draws up to that ground, both smooth as the packages' are, with the depth of investigation a line across it where resolved cells
(:data:`FLAG_RESOLVED`) meet unresolved ones. Cut at each cell's own judgement, a section's
outline was a field of notches and holes wherever a cell or its neighbour was left out, and on a
dipping plane each cell's corner cut off became a triangle.

Each model carries its own colour stretch (``stretch``): the shared 2nd-98th percentile stretch
(``color_ramps.resolve_scale``, ``stretch_limits``) of the values of its cells inside, in its
quantity's palette's full colour (``quantity_style``: plasma for chargeability, viridis on a log
for resistivity, the geophysics rainbow for susceptibility and magnetisation amplitude), with the
legend and colour band the page draws a section or a volume of it with. On the shells' fixed
scale a model whose values span a few units is drawn in nearly one colour.

The octree is written depth first from a grid of root cells, a byte a node (:data:`LEAF`,
:data:`SPLIT`, :data:`EMPTY`), the root cells easting fastest, then northing, then elevation, and
a node's eight children in the same order; every per-cell array follows the order the leaves are
met in. Arrays are little-endian, deflated (RFC 1950, which the browser undoes with its
``DecompressionStream``) and written as base64 text. A model's record is moved beside the page
into a file of its own (``scene_assets``, kind ``model_cells``) and read only when the reader
asks for a section or a volume of it.
"""

from __future__ import annotations

import base64
import hashlib
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.scene_transport import (
    MAX_SCENE_ASSET_PAYLOAD_BYTES,
    MODEL_CELLS_ENCODING,
)

__all__ = [
    "EMPTY",
    "FLAG_BEYOND",
    "FLAG_INSIDE",
    "FLAG_RESOLVED",
    "FLAG_SECTION",
    "FLAG_VALUE",
    "LEAF",
    "MODEL_CELLS_NOTE",
    "MODEL_QUANTITIES",
    "MODEL_STRETCH_NOTE",
    "REACH_EIGHTHS",
    "SPLIT",
    "ModelCells",
    "Octree",
    "model_cells",
    "model_stretch",
    "octree",
    "read_model_cells",
]

#: The quantities a model is carried for: those its shells are coloured on a fixed scale by
#: (``color_ramps.SHELL_SCALE_OF``), each read from its own field. A conductivity shell and a
#: joint model's chargeable classes are drawn from the same models' resistivity and
#: chargeability.
MODEL_QUANTITIES = ("susceptibility", "mvi_amplitude", "chargeability", "resistivity")
#: The quantities whose sections are drawn between centres in log10, as the packages draw them
#: (``ip_section_display.LOG_INTERPOLATED``).
LOG_QUANTITIES = frozenset({"resistivity"})
#: A node of the octree: a cell of the model, a cell split into eight, or ground no cell holds.
LEAF, SPLIT, EMPTY = 0, 1, 2
#: A cell's flags: it holds a value it is weighed by between centres (a resistivity above zero);
#: it is inside what the view's solids hold; it is beyond the depth of investigation but held by
#: every other limit; its depth-of-investigation index is at most the level its inversion judged
#: it at, which the section's line of the depth of investigation follows; a section draws it, a
#: cell holding a value with its centre in its run's footprint and its top above its core depth,
#: the ground and the core depth left to the section, which stops at the ground the view draws
#: and at the core depth below it.
FLAG_VALUE, FLAG_INSIDE, FLAG_BEYOND, FLAG_RESOLVED, FLAG_SECTION = 1, 2, 4, 8, 16
#: A tent's reach along an axis on one side, in eighths of its cell's side: where cells across a
#: face differ in size by at most a factor of two, as an inversion's octree's do, each reach is
#: 6, 8 or 12 eighths (``section_interpolation.tents``). The page packs each in four bits, so a
#: model whose reaches need more is not carried.
REACH_EIGHTHS = 8
_MOST_REACH = 15
#: What the page says of its sections and volumes, behind About.
MODEL_CELLS_NOTE = (
    "Sections through the 3-D models (Slice) and their volumes (Volume) are drawn from the "
    "models' own cells, each on its model's own 2nd-98th percentile stretch in its palette's "
    "full colour, as the packages draw them, or, with Stretch each section switched off in "
    "the legend, on the shells' fixed scale. A section is drawn as the packages draw "
    "their model sections: linearly between the centres of its model's cells, at each centre "
    "that cell's value, between centres never beyond the values of the cells around, over "
    "every cell holding a value in its run's footprint above its core depth, up to the ground, "
    "its black line the depth of investigation, below which it goes on. A volume draws each "
    "cell at or above its cutoff whole, at its own size, and leaves out what the shells leave "
    "out: cells beyond the depth of investigation (a magnetic model's are drawn dotted on "
    "demand, as its shells' are), above the ground, below the core depth, outside the "
    "footprint, below the sensitivity floor or held at a bound of the inversion. A volume's "
    "count of cells and cubic metres measure model cells, not tonnage or a resource."
)
#: What a model's stretch says beside its colour bar.
MODEL_STRETCH_NOTE = (
    "The model's own 2nd-98th percentile stretch over its cells inside the depth of "
    "investigation that the view's solids hold, in its palette's full colour, as the packages "
    "draw it; values beyond it take its end colours."
)


@dataclass(frozen=True)
class Octree:
    """A model's cells as an octree (:func:`octree`): its lowest corner (``origin``), its finest
    cell's side (``finest``), its root cells along each axis (``roots``), how many times a root
    cell may split (``depth``), one code a node depth first (``codes``) and the model's cell met
    at each leaf (``order``)."""

    origin: np.ndarray
    finest: float
    roots: tuple[int, int, int]
    depth: int
    codes: np.ndarray
    order: np.ndarray


@dataclass(frozen=True)
class ModelCells:
    """A model's cells as the page reads them back (:func:`read_model_cells`), in the octree's
    order: each cell's lowest corner and side, its value, its flags, its depth-of-investigation
    index (NaN where it has none), its tent's reach below and above its centre along each axis
    in metres, and the pairs (cell, cutting cell) of the cells whose tents cut another's."""

    low: np.ndarray
    side: np.ndarray
    values: np.ndarray
    flags: np.ndarray
    doi: np.ndarray
    below: np.ndarray
    above: np.ndarray
    cuts: np.ndarray


def octree(low, high) -> Octree:
    """The octree of a model whose cells span ``low`` to ``high`` (each a corner per cell).

    Every cell must be a cube whose side is the finest side times a power of two, standing on
    the lattice of its own side from the model's lowest corner, as an inversion's octree's
    cells do; anything else is refused (``ValueError``)."""

    low, high = np.asarray(low, dtype=float), np.asarray(high, dtype=float)
    side = high - low
    if not len(side):
        raise ValueError("a model with no cells has no octree")
    if not np.allclose(side, side[:, :1], rtol=1e-6, atol=0.0):
        raise ValueError("a model's cells are not cubes")
    size = side[:, 0]
    finest = float(size.min())
    level = np.round(np.log2(size / finest)).astype(np.int64)
    if not np.allclose(finest * 2.0**level, size, rtol=1e-6, atol=0.0):
        raise ValueError("a model's cells are not its finest cell's side times a power of two")
    origin = low.min(axis=0)
    at = np.round((low - origin) / finest).astype(np.int64)
    if not np.allclose(origin + at * finest, low, rtol=0.0, atol=1e-3 * finest) or np.any(
        at % (np.int64(1) << level)[:, None]
    ):
        raise ValueError("a model's cells do not stand on the lattice of their own side")
    depth = int(level.max())
    root = np.int64(1) << depth
    roots = np.ceil(((high.max(axis=0) - origin) / finest) / root - 1e-9).astype(np.int64)
    counts = [roots * (np.int64(1) << (depth - lv)) for lv in range(depth + 1)]

    def key(lv: int, ijk: np.ndarray) -> np.ndarray:
        n = counts[lv]
        return (ijk[..., 2] * n[1] + ijk[..., 1]) * n[0] + ijk[..., 0]

    leaves: list[dict[int, int]] = []
    split: list[set[int]] = []
    for lv in range(depth + 1):
        own = np.flatnonzero(level == lv)
        leaves.append(dict(zip(key(lv, at[own] >> lv).tolist(), own.tolist(), strict=True)))
        below = at[level < lv] >> lv
        split.append(set(np.unique(key(lv, below)).tolist()) if len(below) else set())
    codes: list[int] = []
    order: list[int] = []
    stack = [
        (depth, i, j, k)
        for k in reversed(range(int(roots[2])))
        for j in reversed(range(int(roots[1])))
        for i in reversed(range(int(roots[0])))
    ]
    children = [(dx, dy, dz) for dz in (1, 0) for dy in (1, 0) for dx in (1, 0)]
    while stack:
        lv, i, j, k = stack.pop()
        n = counts[lv]
        code = int((k * n[1] + j) * n[0] + i)
        found = leaves[lv].get(code)
        if found is not None:
            codes.append(LEAF)
            order.append(found)
        elif code in split[lv]:
            codes.append(SPLIT)
            stack.extend((lv - 1, 2 * i + dx, 2 * j + dy, 2 * k + dz) for dx, dy, dz in children)
        else:
            codes.append(EMPTY)
    if len(order) != len(low):
        raise ValueError("a model's cells overlap")
    return Octree(
        origin,
        finest,
        (int(roots[0]), int(roots[1]), int(roots[2])),
        depth,
        np.asarray(codes, dtype=np.uint8),
        np.asarray(order, dtype=np.int64),
    )


def _leaves(record: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """The lowest corner and side of each cell of a carried octree, in its order."""

    codes = _unpacked(record["tree"], np.uint8)
    origin = np.asarray(record["origin"], dtype=float)
    finest, depth = float(record["finest_m"]), int(record["depth"])
    nx, ny, nz = (int(n) for n in record["roots"])
    corners: list[tuple[int, int, int]] = []
    sides: list[int] = []
    position = 0
    stack = [
        (depth, i, j, k)
        for k in reversed(range(nz))
        for j in reversed(range(ny))
        for i in reversed(range(nx))
    ]
    children = [(dx, dy, dz) for dz in (1, 0) for dy in (1, 0) for dx in (1, 0)]
    while stack:
        lv, i, j, k = stack.pop()
        code = int(codes[position])
        position += 1
        if code == LEAF:
            corners.append((i << lv, j << lv, k << lv))
            sides.append(1 << lv)
        elif code == SPLIT:
            stack.extend((lv - 1, 2 * i + dx, 2 * j + dy, 2 * k + dz) for dx, dy, dz in children)
    return origin + np.asarray(corners, dtype=float).reshape(-1, 3) * finest, np.asarray(
        sides, dtype=float
    ) * finest


def _packed(array: np.ndarray) -> str:
    return base64.b64encode(zlib.compress(np.ascontiguousarray(array).tobytes(), 6)).decode("ascii")


def _unpacked(text: str, dtype) -> np.ndarray:
    return np.frombuffer(zlib.decompress(base64.b64decode(text)), dtype=np.dtype(dtype))


def read_model_cells(record: dict[str, Any]) -> ModelCells:
    """A model's carried cells (``record``: the ``cells`` of a model of a scene), read back as the
    page reads them (``scene_model_cells.ts``)."""

    if record.get("encoding") != MODEL_CELLS_ENCODING:
        raise ValueError(f"model cells are written as {MODEL_CELLS_ENCODING}")
    low, side = _leaves(record)
    count = len(side)
    reach = _unpacked(record["reach"], np.uint8).reshape(count, 6) * side[:, None] / REACH_EIGHTHS
    return ModelCells(
        low=low,
        side=side,
        values=_unpacked(record["values"], "<f4").astype(float),
        flags=_unpacked(record["flags"], np.uint8),
        doi=_unpacked(record["doi"], "<f4").astype(float),
        below=reach[:, :3],
        above=reach[:, 3:],
        cuts=_unpacked(record["cuts"], "<u4").astype(np.int64).reshape(-1, 2),
    )


def _cells_record(
    tree: Octree,
    side: np.ndarray,
    tents,
    values: np.ndarray,
    flags: np.ndarray,
    doi: np.ndarray,
) -> dict[str, Any]:
    """A model's cells as the page reads them: its octree with each cell's value, flags,
    depth-of-investigation index (``doi``) and tent (``tents``: ``section_interpolation.Tents``
    over every cell of the model, whose sides are ``side``), in the octree's order. The page
    draws a section's line of the depth of investigation from the index as the packages draw
    theirs (``scene_section.ts``)."""

    order = tree.order
    reach = np.concatenate([tents.below[order], tents.above[order]], axis=1)
    eighths = reach / side[order, None] * REACH_EIGHTHS
    codes = np.round(eighths)
    if (
        not np.allclose(eighths, codes, rtol=0.0, atol=1e-6)
        or codes.min() < 1
        or codes.max() > _MOST_REACH
    ):
        raise ValueError("a model's tents reach further than the page reads")
    rank = np.empty(len(order), dtype=np.int64)
    rank[order] = np.arange(len(order))
    owner = np.repeat(np.arange(len(order)), np.diff(tents.cut_indptr))
    pairs = np.column_stack((rank[owner], rank[tents.cut_indices])).reshape(-1, 2)
    pairs = pairs[np.lexsort((pairs[:, 1], pairs[:, 0]))]
    return {
        "encoding": MODEL_CELLS_ENCODING,
        "origin": [float(value) for value in tree.origin],
        "finest_m": tree.finest,
        "roots": list(tree.roots),
        "depth": tree.depth,
        "count": len(order),
        "tree": _packed(tree.codes),
        "values": _packed(np.asarray(values, dtype="<f4")[order]),
        "flags": _packed(np.asarray(flags, dtype=np.uint8)[order]),
        "doi": _packed(np.asarray(doi, dtype="<f4")[order]),
        "reach": _packed(codes.astype(np.uint8)),
        "cuts": _packed(pairs.astype("<u4")),
    }


def model_stretch(quantity: str, unit: str, values) -> dict[str, Any]:
    """A model's own colour stretch as the page draws a section or a volume of it on it: the
    legend record of the shared standard's scale of ``values`` (``color_ramps.resolve_scale``
    under the quantity's style, its 2nd-98th percentiles, ``stretch_limits``) with
    :data:`MODEL_STRETCH_NOTE`, and its ``band``, the palette's full colours as the scale's
    lookup table holds them (``color_ramps.colourize``), red, green and blue bytes as base64
    text, which a value's place on the stretch indexes."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.licence_scene import legend

    style = color_ramps.quantity_style(quantity, unit=unit)
    scale = color_ramps.resolve_scale(style, np.asarray(values, dtype=float))
    band = color_ramps.lut(scale.palette, color_ramps.SHELL_BAND_SIZE)
    return {
        **legend(scale, note=MODEL_STRETCH_NOTE),
        "basis": scale.limits_basis,
        "band": base64.b64encode(band.tobytes()).decode("ascii"),
    }


def model_cells(
    shells: Sequence[dict],
    terrain,
    *,
    magnetic: float | None = None,
    ip: float | None = None,
    notes: list[str] | None = None,
) -> list[dict[str, Any]]:
    """The cells of each model the view's ``shells`` were contoured from, one record per model
    and quantity of :data:`MODEL_QUANTITIES` (a joint 3-D IP model's chargeability fits apart, as
    their shells' scopes part them): its ``key`` (scope and quantity, as its shells record them),
    the unit of its values (its shell scale's: the models hold them in the scales' units), shell
    scale, whether it is drawn between centres in log10, the index and level its depth of
    investigation is judged by, whether a volume draws its part beyond it (a magnetic model's),
    the count of its cells inside, the core depth its run drew its bodies to (None for none),
    its own colour stretch over its cells inside (:func:`model_stretch`) and its ``cells``
    (``scene_transport.MODEL_CELL_FIELDS``).

    Each model is read as its first shell's solid reads it (``scene_models.shell_reading``;
    ``magnetic`` and ``ip`` stand for a level its model does not record, as for the solids),
    within that shell's core depth and footprint under ``terrain``. A certainty shell and a
    deposit body add no model. A model that is no octree the page can read, or whose record would
    not fit one of the page's assets, is not carried, and ``notes`` says so."""

    import pyvista as pv
    from shapely import wkt

    from mining_pipeline.core.datasets.values import optional_finite
    from mining_pipeline.core.magnetics.bodies import column_limits
    from mining_pipeline.core.spatial.model_cells import CellsAround, cell_boxes
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.ip_section_display import DOI_MEDIAN_HALF_WIDTH_M
    from mining_pipeline.products.licence_scene import MAGNETIC_QUANTITIES
    from mining_pipeline.products.scene_models import shell_model, shell_reading, shell_values
    from mining_pipeline.products.section_interpolation import tents

    told = notes if notes is not None else []
    groups: dict[str, dict[tuple[str, str], dict]] = {}
    for shell in shells:
        quantity = str(shell.get("quantity") or "").casefold()
        if quantity not in MODEL_QUANTITIES or "certainty" in shell or shell.get("deposit"):
            continue
        path = shell_model(shell)
        if path is not None:
            groups.setdefault(str(path), {}).setdefault(
                (str(shell.get("scope") or ""), quantity), shell
            )
    # A run's scalar and MVI models share one mesh, whose octree and tents are worked out once.
    shapes: dict[str, tuple[Octree, Any] | str] = {}
    records: list[dict[str, Any]] = []
    for path, models in groups.items():
        mesh = pv.read(path)
        low, high = cell_boxes(mesh)
        digest = hashlib.sha256(low.tobytes() + high.tobytes()).hexdigest()
        if digest not in shapes:
            try:
                shapes[digest] = (
                    octree(low, high),
                    tents(CellsAround(np.arange(len(low)), low, high, {})),
                )
            except ValueError as error:
                shapes[digest] = str(error)
        shaped = shapes[digest]
        if isinstance(shaped, str):
            told.append(f"{Path(path).name}: its cells are not carried for sections ({shaped}).")
            continue
        tree, shape = shaped
        side = (high - low)[:, 0]
        centres = (low + high) / 2.0
        for (scope, quantity), shell in models.items():
            reading = shell_reading(shell, mesh.cell_data, Path(path), magnetic=magnetic, ip=ip)
            if reading is None:
                continue
            raw = np.asarray(mesh.cell_data[reading.values_field], dtype=float)
            outline = shell.get("drawn_within_wkt") or shell.get("footprint_wkt") or None
            limits = column_limits(
                centres[:, 0],
                centres[:, 1],
                terrain,
                optional_finite(shell.get("core_depth_m")),
                None if outline is None else wkt.loads(outline),
            )
            held = np.isfinite(shell_values(shell, mesh.cell_data, reading))
            held &= limits.holds(centres[:, 2])
            index = np.asarray(mesh.cell_data[reading.doi_field], dtype=float)
            resolved = np.isfinite(index) & (index <= reading.doi_level)
            with np.errstate(invalid="ignore"):
                weighed = raw > 0 if quantity in LOG_QUANTITIES else np.isfinite(raw)
            beyond = held & ~resolved
            inside = held & resolved
            drawn = weighed & limits.inside & (centres[:, 2] + side / 2.0 > limits.floor)
            flags = (
                np.where(weighed, FLAG_VALUE, 0)
                | np.where(inside, FLAG_INSIDE, 0)
                | np.where(beyond, FLAG_BEYOND, 0)
                | np.where(resolved, FLAG_RESOLVED, 0)
                | np.where(drawn, FLAG_SECTION, 0)
            )
            unit = color_ramps.SHELL_SCALES[color_ramps.SHELL_SCALE_OF[quantity]].unit
            record = {
                "key": f"{scope}|{quantity}",
                "scope": scope,
                "quantity": quantity,
                "unit": unit,
                "scale": color_ramps.SHELL_SCALE_OF[quantity],
                "log": quantity in LOG_QUANTITIES,
                "doi_basis": f"{reading.doi_field} at most {reading.doi_level:g}",
                "doi_level": float(reading.doi_level),
                "doi_median_m": DOI_MEDIAN_HALF_WIDTH_M,
                "beyond_doi": quantity in MAGNETIC_QUANTITIES,
                "inside": int(inside.sum()),
                "core_depth_m": optional_finite(shell.get("core_depth_m")),
                "stretch": model_stretch(quantity, unit, raw[inside & weighed]),
                "cells": _cells_record(tree, side, shape, raw, flags, index),
            }
            size = sum(len(str(value)) for value in record["cells"].values())
            if size > MAX_SCENE_ASSET_PAYLOAD_BYTES - 4096:
                told.append(f"{scope} {quantity}: its cells are too many to carry for sections.")
                continue
            records.append(record)
        del mesh
    return records
