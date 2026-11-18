"""The surveys a drill calculation valued, read for its drill package.

They are the run's ``06_designs/Survey_Options.csv`` (``engine.workflows.drill_surveys``): over
each ground that came close to a target, the best candidate IP lines, magnetic infill and soil
infill, each with the chance it would change where and whether to drill, the recommended one of
each ground first. Nothing is recalculated; a run made before surveys were valued, or without a
``designs.surveys`` block, has none.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = ["read_survey_designs"]


def read_survey_designs(S: PackageScene) -> None:
    """``S.survey_designs``: each surveyed option with its geometry, its infill block and its
    row, ground by ground, the recommended survey of each ground first."""

    from shapely import wkt

    S.survey_designs = []
    path = S.design_root / "06_designs" / "Survey_Options.csv"
    if not path.is_file():
        return
    S.inputs.append(("designs: Survey_Options.csv", path, True))
    try:
        table = pd.read_csv(path, dtype={"survey_id": str, "focus_id": str})
    except pd.errors.EmptyDataError:
        return
    if table.empty:
        return
    table["_first"] = ~table["recommended"].astype(str).str.lower().eq("true")
    table = table.sort_values(["focus_id", "_first", "kind", "option_rank"], kind="stable")
    for row in table.drop(columns="_first").to_dict("records"):
        block = row.get("block_wkt")
        S.survey_designs.append(
            {
                "name": str(row["survey_id"]),
                "kind": str(row["kind"]),
                "focus_id": str(row["focus_id"]),
                "recommended": str(row["recommended"]).lower() == "true",
                "option_rank": int(row["option_rank"]),
                "geometry": wkt.loads(str(row["geometry_wkt"])),
                "block": wkt.loads(str(block))
                if isinstance(block, str) and block.strip()
                else None,
                "row": {
                    key: (None if isinstance(value, float) and not np.isfinite(value) else value)
                    for key, value in row.items()
                },
            }
        )
