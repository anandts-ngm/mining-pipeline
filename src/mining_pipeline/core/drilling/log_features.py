"""Alteration, mineral and state intensities and structure angles, read from geology logs.

Typed logs write the same observation under different headers: one template writes
``Silica (sil)`` over two lines, another ``SIL``, a third ``Silica (sil)`` on one line. A
specification therefore declares each feature once, with every header text a log writes it
under, and the scale its values are written on; a log's column is the one whose whole header, or
one line of it, equals a declared text, compared with whitespace collapsed and case ignored. A
value off the declared scale is refused rather than read as an intensity.

A structure angle is the logged angle between a structure and the core axis. The core is not
oriented, so it is kept as logged, never turned into a dip or a strike.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["LogFeature", "LogFeatureSpec", "read_log_features"]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LogFeature(_Contract):
    """One logged observation: its ``name``, its ``group`` and the header texts it is written
    under."""

    name: str = Field(min_length=1)
    group: Literal["alteration", "mineral", "state"]
    headers: tuple[str, ...] = Field(min_length=1)


class LogFeatureSpec(_Contract):
    """The features a database reads from its holes' geology logs.

    ``levels`` names each value of the intensity scale (``0`` none to ``3`` strong), with the
    ``basis`` for reading the logs on it. ``structure_angle`` lists the header texts of the
    column that holds a structure's angle to the core axis.
    """

    levels: dict[int, str] = Field(min_length=2)
    basis: str = Field(min_length=1)
    features: tuple[LogFeature, ...] = Field(min_length=1)
    structure_angle: tuple[str, ...] = ()

    @model_validator(mode="after")
    def distinct(self) -> LogFeatureSpec:
        names = [feature.name for feature in self.features]
        if len(set(names)) != len(names):
            raise ValueError(f"a log feature is declared more than once: {names}")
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
    geology: pd.DataFrame, spec: LogFeatureSpec
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """``(features, structures)`` of every hole in ``geology`` (the database's geology table).

    ``features`` has one row per interval and feature its log writes (``hole_id``, ``from_m``,
    ``to_m``, ``feature``, ``group``, ``intensity``, ``level``, ``source_column``); a blank cell
    is not read. ``structures`` has one row per interval with a logged angle (``hole_id``,
    ``from_m``, ``to_m``, ``angle_to_core_axis_deg``).
    """

    features, structures = [], []
    for hole, rows in geology.groupby("hole_id", sort=False):
        columns = [str(column) for column in rows.columns if rows[column].notna().any()]
        for feature in spec.features:
            column = _column(columns, feature.headers)
            if column is None:
                continue
            values = pd.to_numeric(rows[column], errors="coerce")
            written = rows[column].notna()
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
