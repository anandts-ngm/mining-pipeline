"""A finished ``drilling.database`` run, read once for everything that draws on it.

Every reader of a sealed drillhole database (its package, the deposit check and maps, the model
check, the geochemical zonation, the hole values' rig time and the licence 3-D view's drill logs)
takes the run through :func:`read_run`: the folder is checked to be a ``drilling.database`` run
holding its summary, and its summary and tables are read one way.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.run_folders import run_folder

__all__ = ["REFERENCE_SERIES", "SUMMARY", "TABLES", "DatabaseRun", "read_run"]

#: The run's summary, which marks its folder as a ``drilling.database`` run.
SUMMARY = "Drillhole_Database.json"
#: The tables under ``csv`` that :func:`read_run` reads with the run.
TABLES = (
    "Collars",
    "Geology_Intervals",
    "Log_Features",
    "Log_Structures",
    "Log_Assemblages",
    "Geotechnical_Intervals",
    "Sampling_Intervals",
    "pXRF_Composites",
    "pXRF_Instrument_Relation",
    "pXRF_Rock_Classes",
    "pXRF_Rock_Class_Test",
    "pXRF_Rock_Class_Untrained_Codes",
    "Logged_Rock_Intervals",
    "Log_Review",
)
#: The table of each labelled hole's logged rock (``rock_classes.logged_intervals``); a run
#: written before 15 December 2026 has none.
LOGGED_ROCK = "Logged_Rock_Intervals"
#: The table of a run's core pXRF readings on its reference instrument's scale.
REFERENCE_SERIES = "csv/pXRF_Reference_Scale.csv"


def _read_table(path: Path, **options) -> pd.DataFrame:
    """A table the run wrote, empty where it wrote none or wrote it empty."""

    if not path.is_file():
        return pd.DataFrame()
    try:
        return pd.read_csv(path, **options)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


@dataclass(frozen=True)
class DatabaseRun:
    """The summary and tables of one ``drilling.database`` run's scientific folder."""

    folder: Path
    run_id: str
    summary: dict[str, Any]
    tables: dict[str, pd.DataFrame]

    def table(self, name: str) -> pd.DataFrame:
        return self.tables.get(name, pd.DataFrame())

    def csv(self, name: str, **options) -> pd.DataFrame:
        """The run's table ``csv/<name>.csv`` read with ``options`` (``pandas.read_csv``'s),
        for a table :data:`TABLES` does not hold or one a reader needs read otherwise (each hole
        id as text); empty where the run wrote none."""

        return _read_table(self.folder / "csv" / f"{name}.csv", **options)

    @property
    def reference(self) -> str | None:
        return (self.summary.get("core_pxrf") or {}).get("reference")

    def reference_composites(self) -> pd.DataFrame:
        """The run's core pXRF composites on its reference scale: the series it names
        ``<reference> scale``, which holds the reference instrument's own readings and those of
        the other instruments converted to it. Every composite where the run has no reference
        scale."""

        composites = self.table("pXRF_Composites")
        if not len(composites) or self.reference is None:
            return composites
        return composites[composites["series"].astype(str) == f"{self.reference} scale"]

    @property
    def holes(self) -> list[dict[str, Any]]:
        return list(self.summary.get("holes") or [])

    @property
    def rock_classes(self) -> dict[str, Any] | None:
        return self.summary.get("rock_classes")

    def reference_series(self, columns: Sequence[str] | None = None) -> pd.DataFrame | None:
        """The run's core pXRF readings on its reference scale (:data:`REFERENCE_SERIES`), each
        hole id read as text and ``censored`` and ``converted`` as flags; ``columns`` (with
        ``scale``) where only those are wanted. ``None`` where the run holds no reference scale.
        """

        path = self.folder / REFERENCE_SERIES
        if self.reference is None or not path.is_file():
            return None
        wanted = None if columns is None else list(dict.fromkeys([*columns, "scale"]))
        frame = pd.read_csv(path, usecols=wanted, low_memory=False)
        frame = frame[frame["scale"].astype(str) == self.reference]
        flags = {
            name: frame[name].astype(str).str.lower().isin(("true", "1"))
            for name in ("censored", "converted")
            if name in frame
        }
        return frame.assign(hole_id=frame["hole_id"].astype(str), **flags).reset_index(drop=True)

    def native_spec(self) -> dict[str, Any]:
        """The native specification the run was made with, as the run keeps it."""

        from mining_pipeline.core.datasets.run_specification import NATIVE_SPEC

        path = self.folder / NATIVE_SPEC
        if not path.is_file():
            raise ValueError(f"{self.folder} keeps no {NATIVE_SPEC} to read its settings from")
        return json.loads(path.read_text(encoding="utf-8"))

    def reading_spacing(self) -> dict[str, float]:
        """Each hole's widest declared core pXRF reading spacing, by which the run gave every
        point reading the core it stands for."""

        return {
            str(hole["hole_id"]): float(hole["pxrf_maximum_spacing_m"])
            for hole in self.native_spec().get("holes") or []
            if hole.get("core_pxrf")
        }


def read_run(folder: Path) -> DatabaseRun:
    """The run in ``folder``: its :data:`SUMMARY` and the :data:`TABLES` under ``csv``.

    A folder without the summary, or whose ``Operation_Facts.json`` names another operation, or
    whose run holds no collars, is refused.
    """

    folder, run_id = run_folder(folder, "drilling.database", SUMMARY)
    tables = {}
    for name in TABLES:
        path = folder / "csv" / f"{name}.csv"
        if path.is_file():
            tables[name] = _read_table(path, low_memory=False)
    if tables.get("Collars", pd.DataFrame()).empty:
        raise ValueError(f"{folder} holds no collars")
    summary = json.loads((folder / SUMMARY).read_text(encoding="utf-8"))
    return DatabaseRun(folder, run_id, summary, tables)
