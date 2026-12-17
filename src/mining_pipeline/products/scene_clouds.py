"""The drone point clouds the licence's 3-D view draws over its dug trenches.

Each cloud is the display copy a sealed ``interpretation.scene-clouds`` run made of a cloud the
drone photogrammetry pipeline (DPP) delivered, placed over the dug trench the view's
specification names (``trench_clouds``). A cloud is drawn only where its footprint overlaps that
trench's, where it is in the view's horizontal coordinate system and where the view's heights are
EGM2008, since DPP measured each cloud's step to EGM2008 alone; its heights are lifted by that
step once, here. The page reads a cloud's points from files beside it only when its trench is
first opened (``scene_assets``), never as it opens. The copy is a picture of the ground: the view
writes it into no model and no OMF, and says how many of the recorded points it draws.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

#: Points of a cloud each file beside the page holds: at 12 bytes a point before meshoptimizer's
#: codec and 4/3 of that as base64, at most about 9 MB a file, inside the transport's 16 MiB a
#: file whatever the codec saves.
POINTS_PER_PART = 2**19
#: How the ground is cut open over a cloud shown: in rows of this height, each the stretches of
#: its middle line inside the cloud's footprint. DPP traces a footprint from whole cells of 2 m,
#: so rows of 1 m at whole metres follow it exactly.
CUT_ROW_M = 1.0
#: The datum a cloud's heights are lifted to, the only one DPP measures a step to.
CLOUD_DATUM = "EGM2008"
CLOUD_NOTE = (
    "A dug trench flown by drone carries the point cloud the drone photogrammetry pipeline (DPP) "
    "delivered for it. The cloud is read from its files only when it is first shown: opening the "
    "trench's details shows it, and a switch there or its tick under the trench in Drilling hides "
    "or shows it. It is drawn in its recorded colours, one point in each cube of the display "
    "spacing (the recorded point nearest the cube's centre), and its details say how many of the "
    "recorded points are drawn: a picture of the ground, not a measurement the view reads. Its "
    "heights are the cloud's raised by the step DPP measured from them to EGM2008, the view's "
    "heights. The ground is cut away over the cloud's footprint while it is shown, so where the "
    "cloud and the view's terrain model differ its edge shows a step. Its difference from DPP's "
    "control points is given as DPP measured it; the cloud is not moved to fit them."
)


class TrenchCloud(BaseModel):
    """A cloud of the cloud run (its DPP block id) and the dug trench it is drawn over."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    block_id: str = Field(min_length=1)
    trench: str = Field(min_length=1)


def _trench_outline(trench: dict[str, Any]):
    """The ground a dug trench opens: each of its openings' centre-lines widened by its half
    width, square at the ends, as the page cuts it."""

    from shapely.geometry import LineString
    from shapely.ops import unary_union

    openings = trench.get("openings") or ([trench["footprint"]] if trench.get("footprint") else [])
    shapes = [
        LineString([point[:2] for point in item["line"]]).buffer(
            float(item["half_width_m"]), cap_style="flat"
        )
        for item in openings
        if len(item.get("line") or []) >= 2 and float(item.get("half_width_m") or 0) > 0
    ]
    return unary_union(shapes) if shapes else None


def cut_rows(footprint) -> list[list[float]]:
    """The rows (``CUT_ROW_M`` high, at whole multiples of it) the ground is cut in over
    ``footprint``: each its middle line's northing and the eastings where that line enters and
    leaves the footprint, in pairs, west to east."""

    from shapely.geometry import LineString

    west, south, east, north = footprint.bounds
    rows = []
    for k in range(int(np.floor(south / CUT_ROW_M)), int(np.ceil(north / CUT_ROW_M))):
        y = (k + 0.5) * CUT_ROW_M
        crossing = LineString([(west - 1, y), (east + 1, y)]).intersection(footprint)
        pieces = getattr(crossing, "geoms", [crossing])
        spans = sorted(
            (min(xs), max(xs))
            for piece in pieces
            if piece.geom_type == "LineString" and piece.length > 0
            for xs in [[point[0] for point in piece.coords]]
        )
        if spans:
            rows.append([round(y, 2), *(round(x, 2) for span in spans for x in span)])
    return rows


def _parts(steps: np.ndarray, colours: np.ndarray) -> list[dict[str, Any]]:
    """The display copy in files of ``POINTS_PER_PART`` points: each point's three 16-bit steps
    and two bytes of zeros, and its colour and a byte of zeros, each in meshoptimizer's vertex
    codec, which takes rows of a multiple of four bytes."""

    from mining_pipeline.core.spatial.meshopt import encode_vertices

    parts = []
    for start in range(0, len(steps), POINTS_PER_PART):
        chunk = steps[start : start + POINTS_PER_PART]
        rows = np.zeros((len(chunk), 4), dtype="<u2")
        rows[:, :3] = chunk
        rgb = np.zeros((len(chunk), 4), dtype=np.uint8)
        rgb[:, :3] = colours[start : start + POINTS_PER_PART]
        parts.append(
            {
                "count": len(chunk),
                "positions": base64.b64encode(
                    encode_vertices(rows.view(np.uint8).reshape(len(chunk), 8))
                ).decode("ascii"),
                "colours": base64.b64encode(encode_vertices(rgb)).decode("ascii"),
            }
        )
    return parts


def cloud_records(
    declared: Sequence[TrenchCloud],
    run: dict[str, Any] | None,
    run_id: str | None,
    dug: Sequence[dict[str, Any]],
    *,
    epsg: int,
    vertical_datum: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Each declared cloud's record for the page and what the view's facts record of it, from
    ``run``, the record of the ``interpretation.scene-clouds`` run ``run_id`` with its display
    copies read back (``scene_clouds.read_run``).

    ``dug`` are the dug trenches the view draws (``scene_trenches.past_trenches``). A cloud the
    run did not prepare, a trench the view does not draw (or draws twice), a trench whose ground
    the cloud's footprint does not overlap, a cloud in another horizontal system than the view's
    and a view whose heights are not EGM2008 are refused, as is a run given without clouds to
    draw from it or clouds declared without a run."""

    from shapely import wkt

    from mining_pipeline.core.terrain.global_dem import canonical_vertical_datum

    if not declared:
        if run is not None:
            raise ValueError("cloud_run is given, but trench_clouds names no cloud to draw")
        return [], []
    if run is None:
        raise ValueError("trench_clouds names clouds, but no cloud_run is given to draw them from")
    if len({item.block_id for item in declared}) != len(declared) or len(
        {item.trench for item in declared}
    ) != len(declared):
        raise ValueError("trench_clouds names each cloud and each trench once")
    if vertical_datum is None or canonical_vertical_datum(vertical_datum) != CLOUD_DATUM:
        raise ValueError(
            f"the view's heights are {vertical_datum or 'of no declared datum'}; a cloud is "
            f"lifted to {CLOUD_DATUM} alone, the datum DPP measures its step to"
        )
    clouds = {cloud["block_id"]: cloud for cloud in run["clouds"]}
    trenches: dict[str, list[dict[str, Any]]] = {}
    for layer in dug:
        trench = layer.get("trench") or {}
        trenches.setdefault(str(trench.get("id")), []).append(trench)
    records, facts = [], []
    for item in declared:
        cloud = clouds.get(item.block_id)
        if cloud is None:
            raise ValueError(f"the cloud run prepared no cloud of block {item.block_id}")
        found = trenches.get(item.trench, [])
        if len(found) != 1:
            raise ValueError(
                f"trench_clouds draws block {item.block_id} over trench {item.trench}, which the "
                f"view draws {len(found)} times as a dug trench"
            )
        horizontal = cloud["frame"]["horizontal_epsg"]
        if horizontal != epsg:
            raise ValueError(
                f"block {item.block_id} is in EPSG:{horizontal}, the view in EPSG:{epsg}; a "
                "cloud is drawn as recorded, never reprojected"
            )
        footprint = wkt.loads(cloud["footprint_wkt"])
        outline = _trench_outline(found[0])
        overlap = outline.intersection(footprint).area if outline is not None else 0.0
        if not overlap > 0:
            raise ValueError(
                f"block {item.block_id}'s footprint does not overlap trench {item.trench}'s "
                "ground; a cloud is drawn over the trench it was flown over"
            )
        display, step = cloud["display"], cloud["egm2008"]["add_for_egm2008_m"]
        # The one place the step to EGM2008 is applied: the run keeps the cloud's own heights.
        origin = np.asarray(display["quantization_origin_m"], float) + [0.0, 0.0, step]
        manifest = run["manifest"]
        records.append(
            {
                "block_id": item.block_id,
                "trench": item.trench,
                "run": run_id,
                "flown_utc": cloud.get("flown_utc"),
                "points_recorded": cloud["points_recorded"],
                "points_drawn": cloud["points_drawn"],
                "points_withheld": cloud["points_withheld"],
                "points_noise": cloud["points_noise"],
                "spacing_m": display["spacing_m"],
                "frame": cloud["frame"],
                "datum": {"to": CLOUD_DATUM, **cloud["egm2008"]},
                "ppk": cloud["ppk"],
                "markers": cloud["markers"],
                "source": {
                    "manifest": Path(manifest["path"]).name,
                    "manifest_sha256": manifest["sha256"],
                    "cloud_sha256": cloud["cloud"]["sha256"],
                    "producer": f"DPP {manifest.get('pipeline_version')}",
                },
                "quantization_origin_m": origin.tolist(),
                "quantization_step_m": display["quantization_step_m"],
                "cut": {"row_m": CUT_ROW_M, "rows": cut_rows(footprint)},
                "visible_default": False,
                "points": _parts(cloud["positions"], cloud["colours"]),
            }
        )
        facts.append(
            {
                "block_id": item.block_id,
                "trench": item.trench,
                "run": run_id,
                "manifest_sha256": manifest["sha256"],
                "cloud_sha256": cloud["cloud"]["sha256"],
                "points_recorded": cloud["points_recorded"],
                "points_drawn": cloud["points_drawn"],
                "spacing_m": display["spacing_m"],
                "add_for_egm2008_m": step,
                "trench_overlap_m2": round(float(overlap), 1),
                "trench_inside_share": round(float(overlap / outline.area), 3),
            }
        )
    return records, facts
