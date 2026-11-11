"""Alteration, mineral and state intensities and structure angles, read from geology logs.

Typed logs write the same observation under different headers: one template writes
``Silica (sil)`` over two lines, another ``SIL``, a third ``Silica (sil)`` on one line. A
specification therefore declares each feature once, with every header text a log writes it
under, and the scale its values are written on; a log's column is the one whose whole header, or
one line of it, equals a declared text, compared with whitespace collapsed and case ignored. A
value off the declared scale is refused rather than read as an intensity, unless it is a
declared unrated mark (a 'P' for present at an intensity the log does not record): a feature a
hole's log writes only with such marks is read as not logged there, and said so.

A structure angle is the logged angle between a structure and the core axis. The core is not
oriented, so it is kept as logged, never turned into a dip or a strike.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "ASSEMBLAGE_STATUS",
    "Assemblage",
    "LogFeature",
    "LogFeatureSpec",
    "read_log_assemblages",
    "read_log_features",
]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LogFeature(_Contract):
    """One logged observation: its ``name``, its ``group`` and the header texts it is written
    under."""

    name: str = Field(min_length=1)
    group: Literal["alteration", "mineral", "state"]
    headers: tuple[str, ...] = Field(min_length=1)


class Assemblage(_Contract):
    """An alteration assemblage read from logged intensities.

    An interval holds it where every feature of ``all_of`` reaches its level and, where
    ``any_of`` is given, at least one of its features reaches its own.
    """

    name: str = Field(min_length=1)
    label: str = Field(min_length=1)
    all_of: dict[str, int] = Field(default_factory=dict)
    any_of: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def stated(self) -> Assemblage:
        if not self.all_of and not self.any_of:
            raise ValueError(f"assemblage {self.name} names no feature")
        return self


class LogFeatureSpec(_Contract):
    """The features a database reads from its holes' geology logs.

    ``levels`` names each value of the intensity scale (``0`` none to ``3`` strong), with the
    ``basis`` for reading the logs on it. ``structure_angle`` lists the header texts of the
    column that holds a structure's angle to the core axis. ``assemblages`` are alteration
    assemblages read from the features, with the ``assemblage_basis`` for their rules.
    ``unrated`` names marks a log writes for a feature it saw without rating it, each with its
    meaning; they are never read as an intensity.
    """

    levels: dict[int, str] = Field(min_length=2)
    basis: str = Field(min_length=1)
    unrated: dict[str, str] = Field(default_factory=dict)
    features: tuple[LogFeature, ...] = Field(min_length=1)
    structure_angle: tuple[str, ...] = ()
    assemblages: tuple[Assemblage, ...] = ()
    assemblage_basis: str = ""

    @model_validator(mode="after")
    def distinct(self) -> LogFeatureSpec:
        names = [feature.name for feature in self.features]
        if len(set(names)) != len(names):
            raise ValueError(f"a log feature is declared more than once: {names}")
        assemblages = [assemblage.name for assemblage in self.assemblages]
        if len(set(assemblages)) != len(assemblages):
            raise ValueError(f"an assemblage is declared more than once: {assemblages}")
        if self.assemblages and not self.assemblage_basis.strip():
            raise ValueError("alteration assemblages need their assemblage_basis")
        for assemblage in self.assemblages:
            unknown = sorted((set(assemblage.all_of) | set(assemblage.any_of)) - set(names))
            if unknown:
                raise ValueError(f"assemblage {assemblage.name} names undeclared {unknown}")
            levels = {*assemblage.all_of.values(), *assemblage.any_of.values()}
            if not levels <= set(self.levels):
                raise ValueError(f"assemblage {assemblage.name} names a level off the scale")
        return self


def _label(text) -> str:
    return " ".join(str(text).split()).casefold()


def _column(columns: list[str], texts) -> str | None:
    """The column whose whole header equals one of ``texts``, else one with a line that does."""

    wanted = [_label(text) for text in texts]
    for text in wanted:
        for column in columns:
            if _label(column) == text:
                return column
    for text in wanted:
        for column in columns:
            if text in {_label(line) for line in str(column).splitlines()}:
                return column
    return None


def read_log_features(
    geology: pd.DataFrame, spec: LogFeatureSpec, notes: list[str] | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """``(features, structures)`` of every hole in ``geology`` (the database's geology table).

    ``features`` has one row per interval and feature its log writes (``hole_id``, ``from_m``,
    ``to_m``, ``feature``, ``group``, ``intensity``, ``level``, ``source_column``); a blank cell
    is not read. ``structures`` has one row per interval with a logged angle (``hole_id``,
    ``from_m``, ``to_m``, ``angle_to_core_axis_deg``). A feature written only with ``unrated``
    marks is left out and named in ``notes``.
    """

    features, structures = [], []
    marks = {mark.strip().casefold(): meaning for mark, meaning in spec.unrated.items()}
    for hole, rows in geology.groupby("hole_id", sort=False):
        columns = [str(column) for column in rows.columns if rows[column].notna().any()]
        for feature in spec.features:
            column = _column(columns, feature.headers)
            if column is None:
                continue
            values = pd.to_numeric(rows[column], errors="coerce")
            written = rows[column].notna()
            unrated = written & rows[column].map(lambda v: str(v).strip().casefold() in marks)
            if unrated.any():
                found = sorted({str(value).strip() for value in rows[column][unrated]})
                # Where the log rates some intervals, a blank one reads as none; beside unrated
                # marks a blank could as well be an unrated feature left unmarked.
                if (written & ~unrated).any():
                    raise ValueError(
                        f"{hole}: {feature.name} ({column!r}) mixes intensities with the unrated "
                        f"mark(s) {found}, so its blank intervals cannot be read as none"
                    )
                if notes is not None:
                    meaning = "; ".join(marks[mark.casefold()] for mark in found)
                    notes.append(
                        f"{hole}: {feature.name} ({' '.join(column.split())!r}) is marked "
                        f"{'/'.join(found)} in {int(unrated.sum())} interval(s) ({meaning}) and "
                        "rated nowhere, so it is read as not logged"
                    )
                continue
            off_scale = written & ~values.isin(list(spec.levels))
            if off_scale.any():
                bad = sorted({str(value) for value in rows[column][off_scale]})
                raise ValueError(
                    f"{hole}: {feature.name} ({column!r}) holds {bad}, off the declared scale "
                    f"{sorted(spec.levels)}"
                )
            kept = rows[written]
            intensity = values[written].astype(int)
            features.append(
                pd.DataFrame(
                    {
                        "hole_id": hole,
                        "from_m": kept.from_m.astype(float).to_numpy(),
                        "to_m": kept.to_m.astype(float).to_numpy(),
                        "feature": feature.name,
                        "group": feature.group,
                        "intensity": intensity.to_numpy(),
                        "level": intensity.map(spec.levels).to_numpy(),
                        "source_column": " ".join(column.split()),
                    }
                )
            )
        column = _column(columns, spec.structure_angle) if spec.structure_angle else None
        if column is not None:
            written = rows[column].notna()
            angles = pd.to_numeric(rows[column], errors="coerce")
            unread = written & (angles.isna() | (angles < 0) | (angles > 90))
            if unread.any():
                bad = sorted({str(value) for value in rows[column][unread]})
                raise ValueError(
                    f"{hole}: structure angle ({column!r}) holds {bad}, not one angle of 0-90 "
                    "degrees to the core axis"
                )
            kept = rows[written]
            structures.append(
                pd.DataFrame(
                    {
                        "hole_id": hole,
                        "from_m": kept.from_m.astype(float).to_numpy(),
                        "to_m": kept.to_m.astype(float).to_numpy(),
                        "angle_to_core_axis_deg": angles[angles.notna()].to_numpy(np.float64),
                    }
                )
            )
    feature_columns = [
        "hole_id", "from_m", "to_m", "feature", "group", "intensity", "level", "source_column"
    ]  # fmt: skip
    return (
        pd.concat(features, ignore_index=True)
        if features
        else pd.DataFrame(columns=feature_columns),
        pd.concat(structures, ignore_index=True)
        if structures
        else pd.DataFrame(columns=["hole_id", "from_m", "to_m", "angle_to_core_axis_deg"]),
    )


#: What a logged interval says of an assemblage. ``not_logged``: the minerals that would decide
#: it are not written in the hole's log, so it can be neither seen nor ruled out.
ASSEMBLAGE_STATUS = ("present", "absent", "not_logged")


def _term(wide: pd.DataFrame, name: str, level: int) -> tuple[np.ndarray, np.ndarray]:
    """Where a feature is known to reach its level in each interval of ``wide``, and where it is
    known to fall short; neither where the log never writes it."""

    if name not in wide:
        return np.zeros(len(wide), bool), np.zeros(len(wide), bool)
    reached = (wide[name].fillna(-1) >= level).to_numpy(bool)
    return reached, ~reached


def read_log_assemblages(features: pd.DataFrame, spec: LogFeatureSpec) -> pd.DataFrame:
    """What each logged interval of each hole says of each declared assemblage (``status``, one
    of :data:`ASSEMBLAGE_STATUS`).

    A feature the hole's log writes reaches its level in an interval or does not; a blank cell
    of a written column does not reach it. A feature the log never writes is unknown. The rule
    is then read with unknowns carried through: an assemblage is absent where one ``all_of``
    feature falls short or every ``any_of`` feature does, present where every ``all_of`` feature
    and one ``any_of`` feature reach their levels, and not logged otherwise.
    """

    columns = ["hole_id", "from_m", "to_m", "assemblage", "status"]
    rows = []
    for hole, logged in features.groupby("hole_id", sort=False):
        wide = logged.pivot_table(
            index=["from_m", "to_m"], columns="feature", values="intensity", aggfunc="max"
        )
        for assemblage in spec.assemblages:
            holds = np.ones(len(wide), bool)
            fails = np.zeros(len(wide), bool)
            for name, level in assemblage.all_of.items():
                reached, short = _term(wide, name, level)
                holds &= reached
                fails |= short
            if assemblage.any_of:
                terms = [_term(wide, name, level) for name, level in assemblage.any_of.items()]
                holds &= np.logical_or.reduce([reached for reached, _ in terms])
                fails |= np.logical_and.reduce([short for _, short in terms])
            rows.append(
                pd.DataFrame(
                    {
                        "hole_id": hole,
                        "from_m": wide.index.get_level_values("from_m").astype(float),
                        "to_m": wide.index.get_level_values("to_m").astype(float),
                        "assemblage": assemblage.name,
                        "status": np.where(
                            fails, "absent", np.where(holds, "present", "not_logged")
                        ),
                    }
                )
            )
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=columns)
