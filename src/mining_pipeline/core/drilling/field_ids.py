"""The field identifier of a planned hole or trench: its drill calculation run's id and its name.

A design names its holes and trenches by their place in that design (``BT1DH-DB01``,
``BT1TR-DB03``), so one name can point to different ground in two designs: BT-1's designs of 8 and
14 December 2026 put BT1DH-DB01 1,516 m apart (audit REL-07). The owner decided on 15 December
2026 that every table and file listing a planned hole or trench carries the run-qualified
identifier ``<drill run id>/<name>`` beside the short name. It is unique by construction, since a
run's id is unique within its runs root and a name is unique within its run, and the release
check refuses a set standing on two drill runs of one id in different work roots. A drawing keeps
the short name, with the drill run's id in its title.

The run's id is the one the drill calculation operation was run under, which writes it into the
run's own tables (:func:`write_field_ids`), and which every reader takes from the run's own
manifest (``run_folders.run_identity``), never from the folders above the run.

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

__all__ = ["FIELD_ID", "field_id", "with_field_ids", "write_field_ids"]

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


def _named(value: Any) -> bool:
    """Whether a table's cell names something: not empty, blank or missing (NaN)."""

    if isinstance(value, str):
        return bool(value.strip())
    return value is not None and not pd.isna(value)


def with_field_ids(
    frame: pd.DataFrame,
    run_id: str,
    column: str,
    *,
    names: Mapping[str, str] | None = None,
    fallback: str | None = None,
) -> pd.DataFrame:
    """``frame`` with :data:`FIELD_ID` right after ``column``: each row's field identifier,
    empty where the row names no hole or trench. Where ``column`` holds another key of each hole
    (a contingent plan's design ids), ``names`` gives the name each key stands for, and a key it
    does not hold (a plan's ``stop``) names no hole. A row that ``column`` leaves unnamed (an
    option outside the programme, which has no trench id) is named by its ``fallback`` column.
    The frame is not changed."""

    def name(value: Any) -> str | None:
        if not _named(value):
            return None
        return str(value) if names is None else names.get(str(value))

    fallback = fallback if fallback in frame else None
    ids = []
    for index in range(len(frame)):
        found = name(frame[column].iloc[index])
        if found is None and fallback is not None and _named(frame[fallback].iloc[index]):
            found = str(frame[fallback].iloc[index])
        ids.append(field_id(run_id, found) if found else "")
    out = frame.drop(columns=FIELD_ID, errors="ignore")
    out.insert(list(out.columns).index(column) + 1, FIELD_ID, ids)
    return out


#: The trench layers of ``Trench_Designs.gpkg``, each naming a trench by its id, or an option
#: outside the programme by its design id.
TRENCH_LAYERS = ("trench_designs", "trench_pits")


def write_field_ids(designs: Path, run_id: str) -> list[Path]:
    """Write each design's field identifier into every table of a drill calculation's
    ``06_designs`` folder that lists its planned holes or trenches one to a row, right after the
    column naming it, and return the files written. A table the run did not write, or without
    the column naming its designs, is passed by.

    A run trenching an earlier run's designs again holds copies of that run's hole tables; they
    are named here by this run, so every table a run holds names its designs by one run's id.
    """

    designs = Path(designs)
    written: list[Path] = []

    def read(name: str) -> pd.DataFrame | None:
        path = designs / name
        return pd.read_csv(path, dtype=str, keep_default_na=False) if path.is_file() else None

    def save(name: str, frame: pd.DataFrame) -> None:
        frame.to_csv(designs / name, index=False)
        written.append(designs / name)

    programme = read("Drill_Programme.csv")
    holes: dict[str, str] = {}
    if programme is not None and {"design_id", "drill_hole_id"} <= set(programme):
        holes = dict(zip(programme["design_id"], programme["drill_hole_id"], strict=True))
    options = read("Design_Options.csv")
    every = (
        dict.fromkeys(options["design_id"])
        if options is not None and "design_id" in options
        else {}
    )
    designed = {design: holes.get(design, design) for design in (*every, *holes)}
    rules: tuple[tuple[str, str, dict[str, Any]], ...] = (
        ("Drill_Programme.csv", "drill_hole_id", {}),
        ("Predicted_Logs.csv", "drill_hole_id", {}),
        ("Predicted_Grades.csv", "drill_hole_id", {}),
        ("Predicted_Grade_Intervals.csv", "drill_hole_id", {}),
        # A programme hole by its drill-hole id, an option by its design id.
        ("Design_Options.csv", "design_id", {"names": holes, "fallback": "design_id"}),
        # A declared hole is named by its design id (design_records.design_tables).
        ("Declared_Designs.csv", "design_id", {}),
        ("Declared_Predicted_Logs.csv", "drill_hole_id", {}),
        ("Declared_Predicted_Grades.csv", "drill_hole_id", {}),
        ("Declared_Predicted_Grade_Intervals.csv", "drill_hole_id", {}),
        ("Deposit_Body_Holes.csv", "hole", {}),
        ("Deposit_Body_Hole_Variants.csv", "hole", {}),
        # A contingent plan names its holes by design id and a step that drills nothing "stop".
        ("Adaptive_Programme.csv", "hole", {"names": designed}),
        ("Adaptive_Programme_Economic.csv", "hole", {"names": designed}),
        ("Trench_Designs.csv", "trench_id", {"fallback": "design_id"}),
    )
    for name, column, how in rules:
        frame = read(name)
        if frame is not None and column in frame:
            save(name, with_field_ids(frame, run_id, column, **how))
    layers = designs / "Trench_Designs.gpkg"
    if layers.is_file():
        import geopandas as gpd
        import pyogrio

        # Every layer is read and written to a new file, which then replaces the old one.
        found = {
            name: gpd.read_file(layers, layer=name) for name, *_ in pyogrio.list_layers(layers)
        }
        fresh = layers.with_name(f".{layers.stem}.new{layers.suffix}")
        fresh.unlink(missing_ok=True)
        for layer, frame in found.items():
            if layer in TRENCH_LAYERS and "trench_id" in frame:
                frame = gpd.GeoDataFrame(
                    with_field_ids(frame, run_id, "trench_id", fallback="design_id")
                )
            frame.to_file(fresh, layer=layer, driver="GPKG")
        fresh.replace(layers)
        written.append(layers)
    return written
