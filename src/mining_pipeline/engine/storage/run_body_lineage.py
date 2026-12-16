"""``runs body-lineage``: the bodies of two sealed deposit-hypotheses runs matched by their cells.

Both runs are read through their verified seals (``run_comparison.read_sealed_run``) and must be
``interpretation.deposit-hypotheses`` runs that recorded each body's cells (every run since 20
November 2026). Each body's cells are the ones its run sealed (``HypothesesRun.body_cells``) and
its depths, bearing, area, rank and leading deposit model the ones its run's dimension table gives
(``HypothesesRun.dimensions``); the matching itself is :mod:`core.interpretation.body_lineage`.
The report (``body_lineage.csv``, ``.json`` and ``.md``) goes to a new or empty folder outside
both runs; nothing is written inside a run.
"""

from __future__ import annotations

import csv
import io
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.paths import comparison_key
from mining_pipeline.core.interpretation import body_lineage as lineage
from mining_pipeline.engine.storage.run_comparison import (
    SealedRun,
    prepare_output,
    read_sealed_run,
)
from mining_pipeline.engine.storage.run_scorecard import HYPOTHESES, identity
from mining_pipeline.strict_json import write_json

__all__ = ["FILES", "LineageReport", "compare", "write_report"]

FILES = ("body_lineage.csv", "body_lineage.json", "body_lineage.md")
SIDES = (lineage.BEFORE, lineage.AFTER)
DIMENSIONS_BASIS = (
    "each body's depths below ground, long-axis bearing, area, rank among its area's bodies, "
    "leading deposit model and its weighted support ratio against barren ground are those its run sealed "
    "in tables/body_dimensions.csv (HypothesesRun.dimensions); the bearing change is the turn "
    "between the two bearings taken as lines, 0 to 90 degrees"
)


@dataclass(frozen=True)
class LineageReport:
    """The two runs, read through their seals, and the lineage record of their bodies."""

    runs: dict[str, SealedRun]
    record: dict[str, Any]

    @property
    def changed(self) -> bool:
        return any(item["status"] != lineage.SAME for item in self.record["lineages"])


def _read(run: SealedRun):
    from mining_pipeline.products.deposit_hypotheses import read_results

    found = read_results(run.scientific)
    if found.body_cells is None:
        raise ValueError(
            f"{run.run_id} recorded no body cells (a run written before 20 November 2026): its "
            "bodies cannot be matched by their cells, and their footprints are drawn outlines"
        )
    return found


def compare(before: Path, after: Path, *, declared: dict[str, Any] | None = None) -> LineageReport:
    """The lineage of the bodies of the deposit-hypotheses run ``before`` into those of
    ``after``; ``declared`` names the vertical reference of a run that records none
    (``body_lineage.common_frame``)."""

    runs = {
        lineage.BEFORE: read_sealed_run(Path(before), HYPOTHESES),
        lineage.AFTER: read_sealed_run(Path(after), HYPOTHESES),
    }
    if comparison_key(str(runs[lineage.BEFORE].path)) == comparison_key(
        str(runs[lineage.AFTER].path)
    ):
        raise ValueError(f"{runs[lineage.BEFORE].run_id} is compared with itself")
    read = {side: _read(run) for side, run in runs.items()}
    frame = lineage.common_frame(
        read[lineage.BEFORE].facts, read[lineage.AFTER].facts, declared=declared
    )
    tables, bodies = {}, {}
    for side, found in read.items():
        tables[side] = found.dimensions()
        bodies[side] = lineage.bodies(found.body_cells, lineage.families(tables[side]))
    result = lineage.match(bodies[lineage.BEFORE], bodies[lineage.AFTER])
    families = sorted({body.family for group in bodies.values() for body in group})
    record = {
        "statement": lineage.MATCH_STATEMENT,
        "frame": frame,
        "basis": {
            "frame": lineage.FRAME_BASIS,
            "family": lineage.FAMILY_BASIS,
            "cells": lineage.LATTICE_BASIS,
            "face_tolerance_m": lineage.FACE_TOLERANCE_M,
            "thresholds": lineage.THRESHOLD_BASIS,
            "statuses": lineage.STATUS_BASIS,
            "dimensions": DIMENSIONS_BASIS,
        },
        "runs": {
            side: {**identity(run), "dimensions": tables[side].attrs.get("basis")}
            for side, run in runs.items()
        },
        "families": [
            {
                "family": family,
                **{side: sum(body.family == family for body in bodies[side]) for side in SIDES},
            }
            for family in families
        ],
        "counts": result.counts(),
        "lineages": [item.record() for item in result.lineages],
        "links": lineage.rows(
            result, tables[lineage.BEFORE], tables[lineage.AFTER], grade=frame["match_grade"]
        ),
        "overlaps": [asdict(item) for item in result.overlaps],
    }
    return LineageReport(runs, record)


def write_report(report: LineageReport, output: Path) -> list[Path]:
    """``body_lineage.csv`` (one row per link), ``.json`` (everything, with its basis) and
    ``.md`` (the summary) in ``output``, a new or empty folder outside both runs."""

    folder = prepare_output(report.runs.values(), output)
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=list(lineage.ROW_COLUMNS), lineterminator="\n")
    writer.writeheader()
    writer.writerows(report.record["links"])
    paths = [folder / name for name in FILES]
    atomic_bytes(paths[0], text.getvalue().encode("utf-8"))
    write_json(paths[1], report.record)
    atomic_bytes(paths[2], _markdown(report.record).encode("utf-8"))
    return paths


def _number(value: Any, digits: int) -> str:
    return "–" if value is None else f"{value:,.{digits}f}"


def _pair(row: dict[str, Any], name: str, digits: int) -> str:
    before, after = row[f"before_{name}"], row[f"after_{name}"]
    return f"{_number(before, digits)} → {_number(after, digits)}"


def _leading(row: dict[str, Any], side: str) -> str:
    if row[side] is None:
        return "–"
    model = row[f"{side}_leading_deposit_model"]
    factor = _number(row[f"{side}_leading_support_ratio"], 2)
    rank = row[f"{side}_area_rank"]
    ranked = row[f"{side}_area_ranked"]
    place = f"rank {rank} of {ranked}" if rank is not None else "unranked"
    return f"{model or 'none'} (SR {factor}, {place})"


def _markdown(record: dict[str, Any]) -> str:
    runs = record["runs"]
    lines = [
        f"# Body lineage: {runs['before']['run_id']} → {runs['after']['run_id']}",
        "",
        record["statement"],
        "",
        f"Match grade: {record['frame']['match_grade']}"
        + (
            ""
            if record["frame"]["match_grade"] == lineage.DECISION
            else " only: the runs' elevations are on no checked common vertical reference, so "
            "no match below is decision-grade"
        )
        + ".",
        "",
        "## How the bodies are matched",
        "",
        f"- Frame: {record['basis']['frame']}. Here {record['frame']['project']}, "
        f"EPSG:{record['frame']['epsg']}; vertical reference "
        f"{record['frame']['vertical_reference'] or 'none'} "
        f"({record['frame']['vertical_basis']}).",
        f"- Families: {record['basis']['family']}.",
        f"- Cells: {record['basis']['cells']} ({record['basis']['face_tolerance_m']} m).",
        f"- Statuses: {record['basis']['thresholds']}.",
        *(f"  - {status}: {words}." for status, words in record["basis"]["statuses"].items()),
        f"- Dimensions and ranking: {record['basis']['dimensions']}.",
        "",
        "## Runs",
        "",
        "| Side | Run | Finished | Dimensions |",
        "|---|---|---|---|",
        *(
            f"| {side} | {item['run_id']} | {str(item['finished_at'])[:16]} | "
            f"{item['dimensions']} |"
            for side, item in runs.items()
        ),
        "",
        "## Counts",
        "",
        "| Status | Lineages | Before bodies | After bodies |",
        "|---|---|---|---|",
        *(
            f"| {status} | {item['lineages']} | {item['before']} | {item['after']} |"
            for status, item in record["counts"].items()
        ),
        "",
    ]
    overlaps = record["overlaps"]
    if overlaps:
        lines += [
            "## Bodies of one run and family sharing ground",
            "",
            "Two models of one family over common ground: their bodies join one lineage, so a "
            "split or merge there may join bodies of different models.",
            "",
            *(
                f"- {item['side']}: {item['first']} and {item['second']} share "
                f"{item['shared_volume_m3']:,.0f} m3 ({item['family']})"
                for item in overlaps
            ),
            "",
        ]
    offset = sum(row["same_lattice"] is False for row in record["links"])
    if offset:
        lines += [
            f"{offset} links join bodies on lattices offset from each other; their shared "
            "volume is the part of each cube the other covers.",
            "",
        ]
    for family in record["families"]:
        rows = [row for row in record["links"] if row["family"] == family["family"]]
        lines += [
            f"## {family['family']}",
            "",
            f"{family['before']} bodies before, {family['after']} after.",
            "",
            "| Lineage | Status | Before | After | IoU | Centroid shift (m) | Volume ratio | "
            "Top (m) | Base (m) | Bearing change (°) | Leading model before | Leading model "
            "after |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
            *(
                f"| {row['lineage']} | {row['status']} | {row['before'] or '–'} | "
                f"{row['after'] or '–'} | {_number(row['iou'], 3)} | "
                f"{_number(row['centroid_shift_m'], 1)} | {_number(row['volume_ratio'], 3)} | "
                f"{_pair(row, 'depth_to_top_m', 1)} | {_pair(row, 'depth_to_base_m', 1)} | "
                f"{_number(row['bearing_change_deg'], 1)} | {_leading(row, 'before')} | "
                f"{_leading(row, 'after')} |"
                for row in rows
            ),
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"
