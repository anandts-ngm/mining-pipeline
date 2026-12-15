"""The field identifier of a planned hole or trench: its drill calculation run's id and its name.

A design names its holes and trenches by their place in that design (``BT1DH-DB01``,
``BT1TR-DB03``), so one name can point to different ground in two designs: BT-1's designs of 8 and
14 December 2026 put BT1DH-DB01 1,516 m apart (audit REL-07). The owner decided on 15 December
2026 that every table and file listing a planned hole or trench carries the run-qualified
identifier ``<drill run id>/<name>`` beside the short name. It is unique by construction, since a
run's id is unique and a name is unique within its run. A drawing keeps the short name, with the
drill run's id in its title.

The name is the one the run itself gives a design, which the view and the hole-value run show: a
programme hole's drill-hole id, an option's or a declared hole's design id, a trench's id. A
package that renumbers its holes (``renumber_by``) draws them under new names but keeps the run's
in ``run_hole_id`` and in the field identifier, so a hole has one identifier in every product.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pandas as pd

__all__ = ["FIELD_ID", "drill_run_id", "field_id", "with_field_ids"]

#: The column (and key) holding a planned hole's or trench's field identifier.
FIELD_ID = "field_id"


def field_id(run_id: str, name: str) -> str:
    """``<run_id>/<name>``; refuses an empty part or a run id holding the separator, either of
    which would make two designs' identifiers collide or read ambiguously."""

    run_id, name = str(run_id).strip(), str(name).strip()
    if not run_id or not name:
        raise ValueError(
            f"a field identifier needs a drill run id and a name, not {run_id!r}/{name!r}"
        )
    if "/" in run_id:
        raise ValueError(f"a drill run id holds no '/', unlike {run_id!r}")
    return f"{run_id}/{name}"


def drill_run_id(folder: Path) -> str:
    """The id of the drill calculation run whose folder is ``folder`` or lies under it: the
    folder beneath ``runs`` in the run store, else the folder's own name."""

    parts = Path(folder).parts
    return parts[parts.index("runs") + 1] if "runs" in parts else Path(folder).name


def _named(value: Any) -> bool:
    """Whether a table's cell names something: not empty, blank or missing (NaN)."""

    if isinstance(value, str):
        return bool(value.strip())
    return value is not None and not pd.isna(value)


def with_field_ids(
    frame: pd.DataFrame, run_id: str, column: str, *, names: Mapping[str, str] | None = None
) -> pd.DataFrame:
    """``frame`` with :data:`FIELD_ID` right after ``column``: each row's field identifier,
    empty where the row names no hole or trench. Where ``column`` holds another key of each hole
    (a contingent plan's design ids), ``names`` gives the name each key stands for, and a key it
    does not hold (a plan's ``stop``) names no hole. The frame is not changed."""

    def name(value: Any) -> str | None:
        if not _named(value):
            return None
        return str(value) if names is None else names.get(str(value))

    ids = [field_id(run_id, found) if (found := name(value)) else "" for value in frame[column]]
    out = frame.drop(columns=FIELD_ID, errors="ignore")
    out.insert(list(out.columns).index(column) + 1, FIELD_ID, ids)
    return out
