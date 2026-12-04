"""Two files of one format compared value by value, within a stated tolerance.

A table (CSV, Parquet, each sheet of a workbook, each layer of a GeoPackage or GeoJSON file with
its geometries), a grid (each band of a GeoTIFF), a mesh (a VTK unstructured grid, read as a table
of its cells' centres and values and a table of its points) and a NumPy archive (each array) are
compared quantity by quantity: a column, a band or an array. A JSON record is compared key by key.
Any other format is left to its bytes, which the caller compares.

Two numbers are the same when they differ by no more than the absolute tolerance plus the
relative tolerance times the larger of the two in size. A number stored in single or half
precision cannot hold a change finer than its last binary digit, so its relative tolerance is
never below two units of that digit (twice its type's machine epsilon). Two missing values are
the same; a value present on one side only is a change, as is a text that differs and a geometry
that moved by more than the tolerance. The relative difference of two numbers is their difference
over the larger of the two in size (0 when both are 0); a value on one side only, a text or a
geometry that differs counts 1. It lies between 0 and 2 whatever the quantity's units, so changes
of different quantities can be ranked together.

Two tables' rows are matched on the shortest run of their shared leading columns, at most
``KEY_COLUMNS``, that is complete and unique in both: an IP section's line, station and
elevation, a reading's line and number, a mesh's cell centre. Tables of equal length are compared
row by row unless those columns hold the same rows in another order; tables of different length
are matched on those columns, and the rows only one holds are counted. Texts that name a file's
own origin (a run's folder and id, say) are read with that name replaced by ``OWN_NAME`` on both
sides, so two runs' records of their own names are not changes.

Files are only read: a GeoPackage is opened immutable and a GeoTIFF without GDAL's auxiliary
files, so a sealed run's folder is left as it was.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.datasets.paths import accessible_path

if TYPE_CHECKING:
    import pandas as pd
    from numpy.typing import DTypeLike

__all__ = [
    "DEFAULT_ABSOLUTE_TOLERANCE",
    "DEFAULT_RELATIVE_TOLERANCE",
    "FORMS",
    "NOT_MATCHED",
    "OWN_NAME",
    "FileComparison",
    "Quantity",
    "Rules",
    "Tolerance",
    "compare_files",
    "compare_records",
    "compare_tables",
    "value_form",
]

#: Far above the rounding of double-precision arithmetic (about 2e-16 a step, which a changed
#: summation order or library can add up to 1e-13 or so) and far below any physical change: one
#: part in a billion is 5 mm of a UTM northing and 1e-5 of 10,000 ohm-m.
DEFAULT_RELATIVE_TOLERANCE = 1e-9
#: For values that are zero or nearly so on both sides, where a relative tolerance holds nothing.
#: No quantity the pipeline writes (nT, m, ohm-m, mV/V, SI susceptibility near 1e-5, ppm) carries
#: meaning at 1e-12 of its unit.
DEFAULT_ABSOLUTE_TOLERANCE = 1e-12

#: How a file is compared, by its suffix. Every other file is compared by its bytes alone.
FORMS: Mapping[str, str] = {
    ".csv": "table",
    ".parquet": "table",
    ".xlsx": "table",
    ".xlsm": "table",
    ".xls": "table",
    ".ods": "table",
    ".gpkg": "table",
    ".geojson": "table",
    ".tif": "grid",
    ".tiff": "grid",
    ".vtu": "mesh",
    ".npz": "arrays",
    ".npy": "arrays",
    ".json": "record",
}

#: What a text naming a file's own origin reads as on both sides.
OWN_NAME = "<own>"
#: The alignment of values that could not be paired: a grid of another shape, rows with no key.
NOT_MATCHED = "not matched"
#: Rows are matched on at most this many leading columns.
KEY_COLUMNS = 4
#: A grid is read in windows of whole rows of about this many cells, so it is never held whole.
WINDOW_CELLS = 4_000_000
#: A record value shown longer than this is cut, so one whole subtree cannot fill a report.
LONGEST_VALUE = 2000
#: Two shapes whose vertex counts multiply past this are measured through a tree of segments.
HAUSDORFF_TREE_PAIRS = 1_000_000

_ABSENT = object()


@dataclass(frozen=True)
class Tolerance:
    """When two numbers are the same: their difference at most ``absolute`` plus ``relative``
    times the larger of the two in size."""

    absolute: float = DEFAULT_ABSOLUTE_TOLERANCE
    relative: float = DEFAULT_RELATIVE_TOLERANCE

    def __post_init__(self) -> None:
        for value in (self.absolute, self.relative):
            if not (math.isfinite(value) and value >= 0):
                raise ValueError(f"a tolerance is a finite number of at least 0, not {value}")

    def relative_for(self, *dtypes: DTypeLike) -> float:
        """The relative tolerance for numbers stored in ``dtypes``: never below two units of the
        last binary digit of the coarsest floating type below double precision among them."""

        floor = 0.0
        for dtype in dtypes:
            kind = np.dtype(dtype)
            if kind.kind == "f" and kind.itemsize < 8:
                floor = max(floor, 2.0 * float(np.finfo(kind.type).eps))
        return max(self.relative, floor)


@lru_cache(maxsize=64)
def _names_pattern(names: tuple[str, ...]) -> re.Pattern[str] | None:
    spellings = {
        spelling
        for name in names
        if name
        for spelling in (name, name.replace("\\", "/"), name.replace("/", "\\"))
    }
    if not spellings:
        return None
    # A run id is letters, digits, dots, hyphens and underscores, so a name is replaced only where
    # none of those continues it: run-r1 is not a part of run-r12.
    alternatives = "|".join(re.escape(text) for text in sorted(spellings, key=len, reverse=True))
    return re.compile(rf"(?<![\w.-])(?:{alternatives})(?![\w.-])", re.IGNORECASE)


@dataclass(frozen=True)
class Rules:
    """How two files are compared: the tolerance, and the texts naming each side's own origin
    (``old_names`` for the old file's, ``new_names`` for the new file's)."""

    tolerance: Tolerance = field(default_factory=Tolerance)
    old_names: tuple[str, ...] = ()
    new_names: tuple[str, ...] = ()

    def text(self, value: str, side: int) -> str:
        """``value`` of the old (``side`` 0) or new (1) file, its own names read as one."""

        pattern = _names_pattern(self.new_names if side else self.old_names)
        return value if pattern is None else pattern.sub(OWN_NAME, value)


@dataclass
class Quantity:
    """One quantity of two files compared: a column, band or array, or one value of a record.

    ``count_*`` are the values each file holds and ``compared`` those of matched rows or cells
    present on either side; ``changed`` of them differ beyond the tolerance. ``mean_*``, ``min_*``
    and ``max_*`` are each file's own, over its finite values. ``largest_difference`` is the
    largest difference of two matched values (for geometries the largest distance between their
    shapes), ``largest_relative`` and ``mean_relative`` the largest and the mean relative
    difference over the values compared. ``old`` and ``new`` are a record's two values, or the
    first changed pair of a column of texts or numbers.
    """

    part: str
    name: str
    kind: str
    alignment: str = ""
    count_old: int = 0
    count_new: int = 0
    compared: int = 0
    changed: int = 0
    mean_old: float | None = None
    mean_new: float | None = None
    min_old: float | None = None
    min_new: float | None = None
    max_old: float | None = None
    max_new: float | None = None
    largest_difference: float | None = None
    largest_relative: float | None = None
    mean_relative: float | None = None
    old: str = ""
    new: str = ""
    note: str = ""

    @property
    def share_changed(self) -> float | None:
        return self.changed / self.compared if self.compared else None


@dataclass
class FileComparison:
    """Two files of one format compared: ``form`` is ``table``, ``grid``, ``mesh``, ``arrays`` or
    ``record``.

    ``shape`` says how their shapes differ: parts (sheets, layers, bands, arrays), columns or rows
    that only one holds, grids or arrays of other dimensions, other coordinate systems. A record
    keeps as quantities only the values that are not equal, and counts every value it compared in
    ``values``.
    """

    form: str
    quantities: list[Quantity] = field(default_factory=list)
    shape: list[str] = field(default_factory=list)
    values: int = 0

    @property
    def differs(self) -> bool:
        return bool(self.shape) or any(item.changed for item in self.quantities)


def value_form(path: Path | str) -> str | None:
    """How a file is compared by value (a key of ``FORMS``' values), None for its bytes alone."""

    return FORMS.get(Path(path).suffix.casefold())


class _Numbers:
    """Running statistics of one quantity's numbers on each side and of their differences, so a
    grid read window by window is never held whole."""

    def __init__(self, tolerance: Tolerance, relative: float) -> None:
        self.absolute = tolerance.absolute
        self.relative = relative
        self.count = [0, 0]
        self.finite = [0, 0]
        self.total = [0.0, 0.0]
        self.low = [math.inf, math.inf]
        self.high = [-math.inf, -math.inf]
        self.compared = 0
        self.changed = 0
        self.relative_total = 0.0
        self.largest_relative: float | None = None
        self.largest: float | None = None
        self.example: tuple[float, float] | None = None

    def side(self, index: int, values: np.ndarray) -> None:
        finite = values[np.isfinite(values)]
        self.count[index] += int((~np.isnan(values)).sum())
        if finite.size:
            self.finite[index] += int(finite.size)
            self.total[index] += float(finite.sum())
            self.low[index] = min(self.low[index], float(finite.min()))
            self.high[index] = max(self.high[index], float(finite.max()))

    def pair(self, old: np.ndarray, new: np.ndarray) -> None:
        has_old, has_new = ~np.isnan(old), ~np.isnan(new)
        both = has_old & has_new
        one_side = has_old ^ has_new
        with np.errstate(invalid="ignore", over="ignore", divide="ignore"):
            equal = old == new
            difference = np.where(both & ~equal, np.abs(new - old), 0.0)
            scale = np.where(both, np.maximum(np.abs(old), np.abs(new)), 0.0)
            relative = np.where(difference == 0.0, 0.0, difference / scale)
            # Two infinities of other signs, or one beside a finite value, changed completely.
            relative = np.where(np.isnan(relative), 1.0, relative)
            relative = np.where(one_side, 1.0, relative)
            beyond = both & ~equal
            beyond &= ~np.isfinite(difference) | (
                difference > self.absolute + self.relative * scale
            )
        changed = beyond | one_side
        compared = has_old | has_new
        self.compared += int(compared.sum())
        self.changed += int(changed.sum())
        self.relative_total += float(relative[compared].sum())
        if compared.any():
            largest = float(relative[compared].max())
            self.largest_relative = max(self.largest_relative or 0.0, largest)
        finite = both & np.isfinite(difference)
        if finite.any():
            self.largest = max(self.largest or 0.0, float(difference[finite].max()))
        if self.example is None and changed.any():
            first = int(np.flatnonzero(changed)[0])
            self.example = (float(old[first]), float(new[first]))

    def quantity(self, part: str, name: str, alignment: str) -> Quantity:
        def mean(index: int) -> float | None:
            return self.total[index] / self.finite[index] if self.finite[index] else None

        def bound(values: list[float], index: int) -> float | None:
            return values[index] if self.finite[index] else None

        return Quantity(
            part=part,
            name=name,
            kind="number",
            alignment=alignment,
            count_old=self.count[0],
            count_new=self.count[1],
            compared=self.compared,
            changed=self.changed,
            mean_old=mean(0),
            mean_new=mean(1),
            min_old=bound(self.low, 0),
            min_new=bound(self.low, 1),
            max_old=bound(self.high, 0),
            max_new=bound(self.high, 1),
            largest_difference=self.largest,
            largest_relative=self.largest_relative,
            mean_relative=self.relative_total / self.compared if self.compared else None,
            old=_shown(self.example[0]) if self.example else "",
            new=_shown(self.example[1]) if self.example else "",
        )


def _shown(value: object) -> str:
    if isinstance(value, float):
        text = repr(value)
    elif isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= LONGEST_VALUE else text[: LONGEST_VALUE - 1] + "…"


def _texts(
    old: np.ndarray,
    new: np.ndarray,
    rows: _Rows | None,
    part: str,
    name: str,
    kind: str = "text",
) -> Quantity:
    """Texts (``None`` for missing) compared for equality: a differing one counts 1."""

    has_old = np.array([value is not None for value in old], dtype=bool)
    has_new = np.array([value is not None for value in new], dtype=bool)
    quantity = Quantity(
        part,
        name,
        kind,
        alignment=rows.how if rows else NOT_MATCHED,
        count_old=int(has_old.sum()),
        count_new=int(has_new.sum()),
    )
    if rows is None:
        return quantity
    left, right = old[rows.old], new[rows.new]
    compared = has_old[rows.old] | has_new[rows.new]
    differ = np.asarray(np.not_equal(left, right), dtype=bool) & compared
    quantity.compared = int(compared.sum())
    quantity.changed = int(differ.sum())
    if quantity.compared:
        quantity.mean_relative = quantity.changed / quantity.compared
        quantity.largest_relative = 1.0 if quantity.changed else 0.0
    if quantity.changed:
        first = int(np.flatnonzero(differ)[0])
        quantity.old = _shown("" if left[first] is None else left[first])
        quantity.new = _shown("" if right[first] is None else right[first])
    return quantity


@dataclass(frozen=True)
class _Rows:
    """Which rows of two tables are compared: ``old[i]`` with ``new[i]``."""

    old: np.ndarray
    new: np.ndarray
    how: str


def _complete_and_unique(frame: pd.DataFrame, columns: list[Any]) -> bool:
    try:
        values = frame[columns]
        return not values.isna().to_numpy().any() and not values.duplicated().any()
    except TypeError:
        return False


def _key_columns(old: pd.DataFrame, new: pd.DataFrame, common: list[Any]) -> list[Any] | None:
    for width in range(1, min(KEY_COLUMNS, len(common)) + 1):
        columns = common[:width]
        if _is_geometry(old[columns[-1]]) or _is_geometry(new[columns[-1]]):
            return None
        if _complete_and_unique(old, columns) and _complete_and_unique(new, columns):
            return columns
    return None


def _merged_rows(
    old: pd.DataFrame, new: pd.DataFrame, key: list[Any]
) -> tuple[np.ndarray, np.ndarray] | None:
    names = [f"key_{index}" for index in range(len(key))]
    left = old[key].set_axis(names, axis=1).reset_index(drop=True)
    right = new[key].set_axis(names, axis=1).reset_index(drop=True)
    left["row_old"] = np.arange(len(left))
    right["row_new"] = np.arange(len(right))
    try:
        merged = left.merge(right, on=names, how="inner", sort=False)
    except TypeError, ValueError:
        return None
    return merged["row_old"].to_numpy(), merged["row_new"].to_numpy()


def _match_rows(
    old: pd.DataFrame, new: pd.DataFrame, common: list[Any]
) -> tuple[_Rows | None, str]:
    """The rows of ``old`` and ``new`` to compare, and how their row counts differ if they do."""

    key = _key_columns(old, new, common)
    named = ", ".join(str(column) for column in key or ())
    if len(old) == len(new):
        everything = np.arange(len(old))
        if key is None:
            return _Rows(everything, everything, "row by row"), ""
        if all(
            old[column].reset_index(drop=True).equals(new[column].reset_index(drop=True))
            for column in key
        ):
            return _Rows(everything, everything, f"row by row, {named} alike"), ""
        matched = _merged_rows(old, new, key)
        if matched is not None and len(matched[0]) == len(old):
            return _Rows(*matched, f"by {named}, rows in another order"), ""
        return _Rows(everything, everything, f"row by row, {named} not alike"), ""
    counts = f"{len(old)} rows against {len(new)}"
    if key is None:
        return None, f"{counts}, and no leading columns unique in both to match them on"
    matched = _merged_rows(old, new, key)
    if matched is None or not len(matched[0]):
        return None, f"{counts}, none matched on {named}"
    held = len(matched[0])
    return _Rows(*matched, f"by {named}"), (
        f"{counts} matched on {named}: {held} in both, {len(old) - held} in the old file only, "
        f"{len(new) - held} in the new file only"
    )


def _is_geometry(series: pd.Series) -> bool:
    return getattr(series.dtype, "name", "") == "geometry"


def _linework(geometry: Any) -> np.ndarray:
    """A shape's points and its lines' and rings' segments, each its own geometry."""

    import shapely

    pieces: list[Any] = []
    stack = [geometry]
    while stack:
        shape = stack.pop()
        kind = int(shapely.get_type_id(shape))
        if kind in (4, 5, 6, 7):
            stack.extend(shapely.get_parts(shape))
        elif kind == 3:
            stack.extend(shapely.get_rings(shape))
        elif shapely.is_empty(shape):
            continue
        elif kind == 0:
            pieces.append(shape)
        else:
            xy = shapely.get_coordinates(shape)
            if len(xy) == 1:
                pieces.append(shapely.points(xy[0]))
            else:
                pieces.extend(shapely.linestrings(np.stack([xy[:-1], xy[1:]], axis=1)))
    return np.asarray(pieces, dtype=object)


def _directed_hausdorff(source: Any, target: Any) -> float:
    import shapely

    points = shapely.points(shapely.get_coordinates(source))
    if not len(points):
        return math.nan
    tree = shapely.STRtree(_linework(target))
    _, distances = tree.query_nearest(points, return_distance=True, all_matches=False)
    return float(np.max(distances)) if len(distances) else math.nan


def _hausdorff(
    left: np.ndarray, right: np.ndarray, tree_pairs: int = HAUSDORFF_TREE_PAIRS
) -> np.ndarray:
    """GEOS's discrete Hausdorff distance of each pair: the farthest any vertex of one shape lies
    from the other's points and segments, the larger of the two ways, in two dimensions.

    GEOS measures every vertex against every segment, so two model shells of 160,000 vertices
    each would take it some 2.6e10 distance checks. A pair whose vertex counts multiply past
    ``tree_pairs`` is measured the same way through a tree of the other shape's segments, which
    finds each vertex's nearest segment in logarithmic time and gives GEOS's distance."""

    import shapely

    sizes = shapely.get_num_coordinates(left).astype(float) * shapely.get_num_coordinates(right)
    large = sizes > tree_pairs
    distance = np.empty(len(left))
    if (~large).any():
        distance[~large] = shapely.hausdorff_distance(left[~large], right[~large])
    for index in np.flatnonzero(large):
        distance[index] = max(
            _directed_hausdorff(left[index], right[index]),
            _directed_hausdorff(right[index], left[index]),
        )
    return distance


def _number_type(series: pd.Series) -> np.dtype | None:
    """The numeric type a column's values are stored in, None for texts, times and the like."""

    # A nullable column (pandas' Int64, Float32, Arrow types) names its numbers' type apart.
    kind = getattr(series.dtype, "numpy_dtype", series.dtype)
    return kind if isinstance(kind, np.dtype) and kind.kind in "biuf" else None


def _text_values(series: pd.Series, rules: Rules, side: int) -> np.ndarray:
    import pandas as pd

    values = series.astype("string").tolist()
    return np.array(
        [None if value is pd.NA else rules.text(str(value), side) for value in values],
        dtype=object,
    )


def _geometries(
    old: pd.Series, new: pd.Series, rows: _Rows | None, part: str, name: str, rules: Rules
) -> Quantity:
    """Geometries compared by the largest distance between their shapes (Hausdorff), in the
    layer's units: moved when that exceeds the tolerance on their coordinates."""

    import shapely

    left_all = np.asarray(old.array, dtype=object)
    right_all = np.asarray(new.array, dtype=object)
    present_old = ~shapely.is_missing(left_all)
    present_new = ~shapely.is_missing(right_all)
    quantity = Quantity(
        part,
        name,
        "geometry",
        alignment=rows.how if rows else NOT_MATCHED,
        count_old=int(present_old.sum()),
        count_new=int(present_new.sum()),
    )
    if rows is None:
        return quantity
    left, right = left_all[rows.old], right_all[rows.new]
    has_old, has_new = present_old[rows.old], present_new[rows.new]
    both = has_old & has_new
    distance = np.zeros(len(left))
    moved = has_old ^ has_new
    if both.any():
        same = shapely.equals_exact(left[both], right[both], tolerance=0.0)
        apart = np.zeros(len(same))
        if not same.all():
            apart[~same] = _hausdorff(left[both][~same], right[both][~same])
        corners = np.abs(
            np.concatenate([shapely.bounds(left[both]), shapely.bounds(right[both])], 1)
        )
        with np.errstate(invalid="ignore"):
            scale = np.nanmax(np.where(np.isfinite(corners), corners, np.nan), axis=1)
        scale = np.where(np.isfinite(scale), scale, 0.0)
        tolerance = rules.tolerance
        beyond = ~same & (
            ~np.isfinite(apart) | (apart > tolerance.absolute + tolerance.relative * scale)
        )
        distance[both] = np.where(np.isfinite(apart), apart, 0.0)
        moved[both] = beyond
    compared = has_old | has_new
    quantity.compared = int(compared.sum())
    quantity.changed = int(moved.sum())
    if quantity.compared:
        quantity.mean_relative = quantity.changed / quantity.compared
        quantity.largest_relative = 1.0 if quantity.changed else 0.0
        quantity.largest_difference = float(distance.max()) if both.any() else None
    return quantity


def _column(
    old: pd.Series, new: pd.Series, rows: _Rows | None, part: str, name: str, rules: Rules
) -> Quantity:
    if _is_geometry(old) or _is_geometry(new):
        return _geometries(old, new, rows, part, name, rules)
    old_type, new_type = _number_type(old), _number_type(new)
    if old_type is None or new_type is None:
        return _texts(_text_values(old, rules, 0), _text_values(new, rules, 1), rows, part, name)
    numbers = _Numbers(rules.tolerance, rules.tolerance.relative_for(old_type, new_type))
    left = old.to_numpy(dtype="float64", na_value=np.nan)
    right = new.to_numpy(dtype="float64", na_value=np.nan)
    numbers.side(0, left)
    numbers.side(1, right)
    if rows is not None:
        numbers.pair(left[rows.old], right[rows.new])
    return numbers.quantity(part, name, rows.how if rows else NOT_MATCHED)


def compare_tables(
    old: pd.DataFrame, new: pd.DataFrame, rules: Rules, part: str = ""
) -> tuple[list[Quantity], list[str]]:
    """Two tables compared column by column over their matched rows; also how their shapes
    differ (columns or rows only one holds, another coordinate system)."""

    where = f"{part}: " if part else ""
    shape: list[str] = []
    new_columns = set(new.columns)
    old_columns = set(old.columns)
    common = [column for column in old.columns if column in new_columns]
    for side, columns in (
        ("old", [column for column in old.columns if column not in new_columns]),
        ("new", [column for column in new.columns if column not in old_columns]),
    ):
        if columns:
            shape.append(f"{where}columns in the {side} file only: {_listed(columns)}")
    old_crs, new_crs = getattr(old, "crs", None), getattr(new, "crs", None)
    if old_crs != new_crs:
        shape.append(f"{where}the coordinate systems differ: {old_crs} against {new_crs}")
    rows, unmatched = _match_rows(old, new, common)
    if unmatched:
        shape.append(f"{where}{unmatched}")
    quantities = [
        _column(old[column], new[column], rows, part, str(column), rules) for column in common
    ]
    return quantities, shape


def _listed(names: Sequence[object], limit: int = 12) -> str:
    shown = ", ".join(str(name) for name in names[:limit])
    return shown if len(names) <= limit else f"{shown} and {len(names) - limit} more"


def _tables(path: Path) -> dict[str, pd.DataFrame]:
    """A table file's parts: its one table, each sheet of a workbook, each layer of a vector
    file."""

    import pandas as pd

    suffix = path.suffix.casefold()
    if suffix == ".csv":
        return {"": pd.read_csv(accessible_path(path), low_memory=False, encoding_errors="replace")}
    if suffix == ".parquet":
        return {"": pd.read_parquet(accessible_path(path))}
    if suffix in {".gpkg", ".geojson"}:
        from mining_pipeline.core.spatial import vector_io

        return {
            layer: vector_io.read_layer_as_written(path, layer)
            for layer in vector_io.layer_names(path)
        }
    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    with open_workbook(accessible_path(path)) as book:
        return {str(sheet): pd.read_excel(book, sheet_name=sheet) for sheet in book.sheet_names}


def _mesh_tables(path: Path) -> dict[str, pd.DataFrame]:
    """A VTK grid as a table of its cells (their centres, then each cell array, a vector array
    one column per component) and a table of its points (their coordinates and point arrays)."""

    import pandas as pd
    import pyvista

    grid = pyvista.read(path)

    def table(positions: np.ndarray, prefix: str, arrays) -> pd.DataFrame:
        columns: dict[str, np.ndarray] = {
            f"{prefix}{axis}": positions[:, index] for index, axis in enumerate("xyz")
        }
        for name in arrays:
            values = np.asarray(arrays[name])
            if values.ndim == 1:
                columns[str(name)] = values
            else:
                flat = values.reshape(len(values), -1)
                for component in range(flat.shape[1]):
                    columns[f"{name}[{component}]"] = flat[:, component]
        return pd.DataFrame(columns)

    centres = np.asarray(grid.cell_centers().points, dtype=float)
    points = np.asarray(grid.points, dtype=float)
    return {
        "cells": table(centres, "centre_", grid.cell_data),
        "points": table(points, "", grid.point_data),
    }


def _compare_parts(
    old: Mapping[str, pd.DataFrame], new: Mapping[str, pd.DataFrame], form: str, rules: Rules
) -> FileComparison:
    result = FileComparison(form)
    for part in dict.fromkeys([*old, *new]):
        if part not in new or part not in old:
            side = "old" if part in old else "new"
            result.shape.append(f"{part!r} in the {side} file only")
            continue
        quantities, shape = compare_tables(old[part], new[part], rules, part)
        result.quantities += quantities
        result.shape += shape
    return result


def _grid_text(source) -> str:
    x_size, y_size = source.res
    return (
        f"{source.width} by {source.height} cells of {x_size:g} by {y_size:g} from "
        f"({source.bounds.left:g}, {source.bounds.top:g}) in {source.crs}"
    )


def _band_chunks(source, band: int) -> Iterator[np.ndarray]:
    from rasterio.windows import Window

    rows = max(1, WINDOW_CELLS // max(source.width, 1))
    for top in range(0, source.height, rows):
        window = Window.from_slices((top, min(top + rows, source.height)), (0, source.width))
        data = source.read(band, window=window, masked=True)
        yield np.ma.filled(data.astype("float64"), np.nan).ravel()


def _compare_grids(old: Path, new: Path, rules: Rules) -> FileComparison:
    """Two GeoTIFFs band by band: cell by cell where their grids are the same, else each band's
    own statistics. A cell its file marks as no data is missing."""

    import rasterio

    result = FileComparison("grid")
    with (
        rasterio.Env(GDAL_PAM_ENABLED="NO"),
        rasterio.open(old) as left,
        rasterio.open(new) as right,
    ):
        same_grid = (
            (left.width, left.height) == (right.width, right.height)
            and left.crs == right.crs
            and left.transform.almost_equals(right.transform)
        )
        if not same_grid:
            result.shape.append(f"the grids differ: {_grid_text(left)} against {_grid_text(right)}")
        if left.count != right.count:
            result.shape.append(f"{left.count} bands against {right.count}")
        for band in range(1, max(left.count, right.count) + 1):
            held = [
                (index, source)
                for index, source in enumerate((left, right))
                if band <= source.count
            ]
            named = held[0][1].descriptions[band - 1] or f"band {band}"
            numbers = _Numbers(
                rules.tolerance,
                rules.tolerance.relative_for(*(source.dtypes[band - 1] for _, source in held)),
            )
            if same_grid and len(held) == 2:
                for old_values, new_values in zip(
                    _band_chunks(left, band), _band_chunks(right, band), strict=True
                ):
                    numbers.side(0, old_values)
                    numbers.side(1, new_values)
                    numbers.pair(old_values, new_values)
                alignment = "cell by cell"
            else:
                for index, source in held:
                    for values in _band_chunks(source, band):
                        numbers.side(index, values)
                alignment = NOT_MATCHED
            quantity = numbers.quantity("", named, alignment)
            if len(held) == 2 and left.nodatavals[band - 1] != right.nodatavals[band - 1]:
                quantity.note = (
                    f"no-data value {left.nodatavals[band - 1]} against "
                    f"{right.nodatavals[band - 1]}"
                )
            result.quantities.append(quantity)
    return result


def _arrays(path: Path) -> dict[str, np.ndarray | str]:
    """A NumPy file's arrays by name; an array of Python objects, which is not read, as the
    reason."""

    source = accessible_path(path)
    if path.suffix.casefold() == ".npy":
        return {"": np.load(source, allow_pickle=False)}
    found: dict[str, np.ndarray | str] = {}
    with np.load(source, allow_pickle=False) as archive:
        for name in archive.files:
            try:
                found[name] = archive[name]
            except ValueError:
                found[name] = "holds Python objects, which are not read"
    return found


def _compare_arrays(old: Path, new: Path, rules: Rules) -> FileComparison:
    """Two NumPy files array by array, element by element where an array keeps its shape."""

    result = FileComparison("arrays")
    left, right = _arrays(old), _arrays(new)
    for name in dict.fromkeys([*left, *right]):
        if name not in left or name not in right:
            result.shape.append(
                f"array {name!r} in the {'old' if name in left else 'new'} file only"
            )
            continue
        a, b = left[name], right[name]
        if isinstance(a, str) or isinstance(b, str):
            result.quantities.append(
                Quantity("", name, "array", note=str(a if isinstance(a, str) else b))
            )
            continue
        aligned = a.shape == b.shape
        if not aligned:
            result.shape.append(f"array {name!r}: shape {a.shape} against {b.shape}")
        if a.dtype.kind in "biuf" and b.dtype.kind in "biuf":
            numbers = _Numbers(rules.tolerance, rules.tolerance.relative_for(a.dtype, b.dtype))
            flat_a, flat_b = a.astype("float64").ravel(), b.astype("float64").ravel()
            numbers.side(0, flat_a)
            numbers.side(1, flat_b)
            if aligned:
                numbers.pair(flat_a, flat_b)
            result.quantities.append(
                numbers.quantity("", name, "element by element" if aligned else NOT_MATCHED)
            )
            continue
        rows = None
        if aligned:
            everything = np.arange(a.size)
            rows = _Rows(everything, everything, "element by element")
        texts = [
            np.array([rules.text(str(value), side) for value in array.ravel()], dtype=object)
            for side, array in enumerate((a, b))
        ]
        result.quantities.append(_texts(texts[0], texts[1], rows, "", name))
    return result


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _numeric_array(value: list[Any]) -> np.ndarray | None:
    """A JSON list holding only numbers (or nulls), at any depth, as an array; None otherwise."""

    pending: list[object] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif item is not None and not _is_number(item):
            return None
    try:
        array = np.array(value, dtype="float64")
    except TypeError, ValueError:
        return None
    return array if array.size else None


def _list_key(old: list[Any], new: list[Any]) -> str | None:
    """The key a list of objects is matched on: the first of its first item's keys named ``id``
    or ``name`` or ending in ``_id`` whose texts or whole numbers are unique on both sides."""

    if not old or not new or not all(isinstance(item, dict) for item in (*old, *new)):
        return None
    for key in old[0]:
        if key not in {"id", "name"} and not str(key).endswith("_id"):
            continue
        sides = [[item.get(key) for item in side] for side in (old, new)]
        if all(
            all(isinstance(value, str | int) and not isinstance(value, bool) for value in values)
            and len(set(values)) == len(values)
            for values in sides
        ):
            return key
    return None


class _Records:
    """Two JSON values walked together; the values that are not equal are kept."""

    def __init__(self, rules: Rules) -> None:
        self.rules = rules
        self.values = 0
        self.found: list[Quantity] = []

    def pair(self, old: object, new: object, path: str) -> None:
        if old is _ABSENT or new is _ABSENT:
            self.values += 1
            side = "new" if old is _ABSENT else "old"
            self.found.append(
                Quantity(
                    "",
                    path,
                    "text",
                    compared=1,
                    changed=1,
                    largest_relative=1.0,
                    mean_relative=1.0,
                    old="" if old is _ABSENT else _shown(old),
                    new="" if new is _ABSENT else _shown(new),
                    note=f"in the {side} record only",
                )
            )
        elif isinstance(old, dict) and isinstance(new, dict):
            for key in dict.fromkeys([*old, *new]):
                name = f"{path}.{key}" if path else str(key)
                self.pair(old.get(key, _ABSENT), new.get(key, _ABSENT), name)
        elif isinstance(old, list) and isinstance(new, list):
            self._lists(old, new, path)
        elif _is_number(old) and _is_number(new):
            self._numbers(np.array([old], dtype="float64"), np.array([new], dtype="float64"), path)
        else:
            self.values += 1
            left = self.rules.text(_shown(old), 0)
            right = self.rules.text(_shown(new), 1)
            if left != right:
                self.found.append(
                    Quantity(
                        "",
                        path,
                        "text",
                        compared=1,
                        changed=1,
                        largest_relative=1.0,
                        mean_relative=1.0,
                        old=left,
                        new=right,
                    )
                )

    def _lists(self, old: list[Any], new: list[Any], path: str) -> None:
        left, right = _numeric_array(old), _numeric_array(new)
        if left is not None and right is not None:
            self._numbers(left, right, path)
            return
        key = _list_key(old, new)
        if key is None:
            for index in range(max(len(old), len(new))):
                self.pair(
                    old[index] if index < len(old) else _ABSENT,
                    new[index] if index < len(new) else _ABSENT,
                    f"{path}[{index}]",
                )
            return
        items_old = {item[key]: item for item in old}
        items_new = {item[key]: item for item in new}
        for name in dict.fromkeys([*items_old, *items_new]):
            self.pair(
                items_old.get(name, _ABSENT), items_new.get(name, _ABSENT), f"{path}[{key}={name}]"
            )

    def _numbers(self, old: np.ndarray, new: np.ndarray, path: str) -> None:
        self.values += max(old.size, new.size)
        if old.shape == new.shape and np.array_equal(old, new, equal_nan=True):
            return
        tolerance = self.rules.tolerance
        numbers = _Numbers(tolerance, tolerance.relative)
        numbers.side(0, old.ravel())
        numbers.side(1, new.ravel())
        if old.shape == new.shape:
            numbers.pair(old.ravel(), new.ravel())
            quantity = numbers.quantity("", path, "")
        else:
            quantity = numbers.quantity("", path, NOT_MATCHED)
            quantity.compared = quantity.changed = max(old.size, new.size)
            quantity.largest_relative = quantity.mean_relative = 1.0
            quantity.note = f"{old.size} numbers against {new.size}"
        if old.size == 1 and new.size == 1:
            quantity.old, quantity.new = _shown(float(old.item())), _shown(float(new.item()))
        self.found.append(quantity)


def compare_records(old: object, new: object, rules: Rules, path: str = "") -> FileComparison:
    """Two JSON values compared key by key. A list of numbers is one quantity; a list of objects
    is matched item by item on its naming key (``_list_key``) where it has one, else by place."""

    records = _Records(rules)
    records.pair(old, new, path)
    return FileComparison("record", records.found, values=records.values)


def _record(path: Path) -> object:
    # Python's reader, not the strict one: a record written with NaN must still be compared.
    return json.loads(accessible_path(path).read_bytes())


def compare_files(old: Path, new: Path, rules: Rules) -> FileComparison:
    """Two files of one value format (``value_form``) compared value by value."""

    form = value_form(new)
    if form is None or value_form(old) != form:
        raise ValueError(f"{new.name} is not a format compared by value")
    if form == "record":
        return compare_records(_record(old), _record(new), rules)
    if form == "grid":
        return _compare_grids(old, new, rules)
    if form == "arrays":
        return _compare_arrays(old, new, rules)
    read = _mesh_tables if form == "mesh" else _tables
    return _compare_parts(read(old), read(new), form, rules)
