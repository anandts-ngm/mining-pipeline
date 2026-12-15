"""What changed between a drill design package's run and another run of the same area: the
comparison page and table ``drill_package.write_package`` draws when it is given a second run.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.renamed_keys import read_table
from mining_pipeline.core.drilling.field_ids import drill_run_id, field_id
from mining_pipeline.core.drilling.package_models import num
from mining_pipeline.core.drilling.package_scene import PackageScene
from mining_pipeline.core.drilling.target_volumes import region_ranks
from mining_pipeline.products.package_pages import table_pages

__all__ = ["compare_runs", "comparison_pages", "paired_regions"]


def compare_runs(S: PackageScene, other: Path) -> pd.DataFrame:
    """What changed from another run of the same area: its surface source, its target volumes and
    the drawn holes, as rows of (part, item, quantity, this run, other run)."""

    rows = []

    def add(part, item, quantity, this, that):
        rows.append(
            {"part": part, "item": item, "quantity": quantity, "this_run": this, "other_run": that}
        )

    def load(path):
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    mine = load(S.run / "04_surface/Surface_Summary.json").get("elements", {})
    theirs = load(other / "04_surface/Surface_Summary.json").get("elements", {})
    for el in sorted(set(mine) | set(theirs)):
        a, b = mine.get(el, {}), theirs.get(el, {})
        for quantity, pick in (
            ("fence (ppm)", lambda r: r.get("fence_ppm")),
            ("stations", lambda r: r.get("samples")),
            ("stations above the fence", lambda r: r.get("above_fence")),
            ("indicator range (m)", lambda r: r.get("variogram", {}).get("range_m")),
            (
                "leave-one-out Brier score, laboratory stations",
                lambda r: r.get("loo_brier_measured"),
            ),
            (
                "Brier score of the constant share, laboratory stations",
                lambda r: r.get("loo_brier_measured_constant"),
            ),
            # Runs before 15 December 2026 recorded only this score, under the name loo_brier.
            (
                "leave-one-out squared error, converted readings included",
                lambda r: r.get("loo_squared_error_all_rows", r.get("loo_brier")),
            ),
            (
                "squared error of the constant share, converted readings included",
                lambda r: r.get(
                    "loo_squared_error_all_rows_constant", r.get("loo_brier_climatology")
                ),
            ),
            ("share of columns supported", lambda r: r.get("supported_columns_fraction")),
            ("pXRF infill readings", lambda r: (r.get("infill") or {}).get("readings")),
        ):
            add("surface", el, quantity, pick(a), pick(b))

    def regions(root):
        path = root / "05_targets/Target_Regions.csv"
        return pd.read_csv(path).set_index("region_id") if path.is_file() else pd.DataFrame()

    other_root = other / "08_sensitivity" / S.variant if S.variant else other
    a, b = regions(S.design_root), regions(other_root)
    for mine, theirs, shared in paired_regions(S, other, other_root):
        item = mine or f"{theirs} (other run only)"
        add("target volumes", item, "volume in the other run", mine, theirs)
        add("target volumes", item, "cells shared", shared, shared)
        for quantity in (
            "cells",
            "volume_m3",
            "centroid_easting",
            "centroid_northing",
            "centroid_elevation_m",
            "persistence_mean",
            "evidence_surface",
        ):
            add(
                "target volumes",
                item,
                quantity,
                a.at[mine, quantity] if mine in a.index and quantity in a else None,
                b.at[theirs, quantity] if theirs in b.index and quantity in b else None,
            )
    name = "Declared_Designs.csv" if S.settings.declared else "Drill_Programme.csv"
    key = "design_id" if S.settings.declared else "drill_hole_id"
    path = other_root / "06_designs" / name
    previous = read_table(path).set_index(key) if path.is_file() else pd.DataFrame()
    for d in [d for d in S.designs if d["programme"]]:
        wanted = d["design_id"] if S.settings.declared else d["run_hole_id"]
        before = previous.loc[wanted].to_dict() if wanted in previous.index else {}
        # The holes are paired by name, which each design numbers within itself, so the same
        # name may stand for another hole in the other run: each side's field id says which.
        theirs = str(before.get("drill_hole_id") or wanted)
        add("holes", d["name"], "field id", d["field_id"],
            field_id(drill_run_id(other), theirs) if before else None)  # fmt: skip
        for quantity in (
            "hit_fraction",
            "deviated_hit_fraction",
            "expected_target_m",
            "entry_m_p50",
            "exit_m_p50",
            "easting",
            "northing",
            "azimuth_deg",
            "dip_deg",
            "planned_depth_m",
        ):
            add("holes", d["name"], quantity, d["row"].get(quantity), before.get(quantity))
    return pd.DataFrame(rows)


def paired_regions(S: PackageScene, other: Path, other_root: Path) -> list[tuple]:
    """This run's target volumes paired with another run's by the cells they share, as
    (this run's id, the other run's id, shared cells).

    Volume ids are ranks by size, so one id can name different bodies in two runs. Each volume is
    paired with the other run's volume it shares most cells with; a volume sharing no cell with
    any, or every volume when the two runs' grids differ, stands alone with None beside it.
    """

    mine = S.region.reshape(S.grid.shape) if S.region.ndim == 1 else S.region
    path = other_root / "05_targets/Target_Model.npz"
    theirs = None
    if path.is_file():
        model = np.load(path)
        if tuple(int(v) for v in model["shape"]) == S.grid.shape and np.allclose(
            model["origin"], S.grid.origin
        ):
            spec = json.loads((other / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
            overrides = {
                v["name"]: v.get("overrides", {})
                for v in spec.get("sensitivity", {}).get("variants", [])
            }.get(S.variant or "", {})
            table = other_root / "05_targets/Target_Regions.csv"
            theirs = region_ranks(
                spec,
                model,
                pd.read_csv(table) if table.is_file() else pd.DataFrame(),
                overrides,
            ).reshape(S.grid.shape)
    mine_ids = [int(v) for v in np.unique(mine) if v > 0]
    if theirs is None:
        their_ids = []
        if (other_root / "05_targets/Target_Regions.csv").is_file():
            their_ids = [
                int(str(r)[2:])
                for r in pd.read_csv(other_root / "05_targets/Target_Regions.csv").region_id
            ]
        return [(f"TV{r:02d}", None, None) for r in mine_ids] + [
            (None, f"TV{r:02d}", None) for r in their_ids
        ]
    pairs, matched = [], set()
    for r in mine_ids:
        counts = np.bincount(theirs[mine == r].astype(int), minlength=1)
        counts[0] = 0
        best = int(counts.argmax())
        if counts[best] > 0:
            pairs.append((f"TV{r:02d}", f"TV{best:02d}", int(counts[best])))
            matched.add(best)
        else:
            pairs.append((f"TV{r:02d}", None, 0))
    pairs += [
        (None, f"TV{r:02d}", 0)
        for r in (int(v) for v in np.unique(theirs) if v > 0)
        if r not in matched
    ]
    return pairs


def comparison_pages(S: PackageScene, comparison: pd.DataFrame, other: Path) -> list:
    def show(value):
        number = num(value)
        if np.isfinite(number):
            return (
                f"{number:,.3f}".rstrip("0").rstrip(".") if abs(number) < 1000 else f"{number:,.0f}"
            )
        return (
            "" if value is None or (isinstance(value, float) and math.isnan(value)) else str(value)
        )

    changed = comparison[
        [show(a) != show(b) for a, b in zip(comparison.this_run, comparison.other_run, strict=True)]
    ]
    rows = [
        {
            "part": r.part,
            "item": r.item,
            "quantity": r.quantity,
            "this": show(r.this_run),
            "other": show(r.other_run),
        }
        for r in changed.itertuples()
    ]
    parts = other.parts
    other_id = parts[parts.index("runs") + 1] if "runs" in parts else other.name
    columns = [
        ("Part", 0.12, "part"),
        ("Item", 0.14, "item"),
        ("Quantity", 0.28, "quantity"),
        (f"This run ({S.run_id})", 0.2, "this"),
        (f"Run {other_id}", 0.2, "other"),
    ]
    return table_pages(
        f"{S.title}: what changed from run {other_id}",
        columns,
        rows,
        size=7.0,
        subtitle="Only the values that differ. Surface: each element's fence, stations and indicator from the runs' "
        "Surface_Summary.json; target volumes from their Target_Regions.csv, each paired with the other run's volume "
        "it shares most cells with (ids are ranks by size in each run); holes "
        "from the drawn holes' rows in each run's design tables.",
    )
