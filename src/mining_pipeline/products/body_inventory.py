"""The body inventory product: one table, one GeoPackage, one manifest and the report sheets.

``Body_Inventory.csv`` has one row per body with every geometric quantity as its base value and
the lowest and highest value over the variants that test something (a 3-D body's volume among
them, with its cells and their size: the geophysical anomaly's on the model's cells, as
``core.interpretation.body_dimensions`` measures it), how many variants detect it and how far its
geometry holds across them (``body_stability.stability``), the plane of a tabular body, the
relation to the other method, how far the other representation of the same magnetic readings
holds a magnetic body (``representation_*``, ``body_coincidence.representation_overlap``), the
rock-class shares, the deposit-model posterior and the elements crossing their fences nearby. ``Body_Inventory.gpkg`` carries the same rows on the 3-D bodies' plan
footprints (``volume_bodies``) and the 2.5-D zones' plan traces (``section_zones``), with every
variant (``body_variants``), every overlapping or adjacent pair (``body_relations``) and every
classed IP section cell (``rock_class_cells``). ``Body_Inventory_Cells.parquet`` holds each
body's cell centres, the cells ``drilling.calculate`` reads to find the bodies inside a target
region. ``Body_Inventory.json`` holds everything with its basis, and
``Body_Inventory_Scientific_Figures.json`` one sheet for each body the declared sheet rule
selects (``sheet`` in the table and the manifest says why), for the run report. Every other
body is in the table, the GeoPackage and the cells alone.

Nothing written here multiplies a body by a density or a grade (``NO_RESOURCE_STATEMENT``).
"""

from __future__ import annotations

import json
import math
import textwrap
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.body_inventory import (
    NO_RESOURCE_STATEMENT,
    plan_footprint,
    plan_trace,
)
from mining_pipeline.core.interpretation.body_stability import (
    persistence,
    stability,
    tested_variants,
)
from mining_pipeline.core.interpretation.rock_classes import ROCK_CLASSES
from mining_pipeline.products import map_sheets, pdf_map
from mining_pipeline.strict_json import write_json

__all__ = [
    "CELLS",
    "FIGURES",
    "MANIFEST",
    "PACKAGE",
    "SCHEMA",
    "TABLE",
    "inventory_row",
    "read_inventory_cells",
    "write_inventory",
]

SCHEMA = "mining-pipeline.body-inventory.v1"
TABLE = "Body_Inventory.csv"
PACKAGE = "Body_Inventory.gpkg"
MANIFEST = "Body_Inventory.json"
CELLS = "Body_Inventory_Cells.parquet"
FIGURES = "Body_Inventory_Scientific_Figures.json"
_LABELS = {key: label for key, label, _meaning in ROCK_CLASSES}
_FAMILY = {"cutoff": "cutoffs", "doi": "DOI", "member": "members"}


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | np.integer | np.floating):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def inventory_row(item: Mapping[str, Any], hypothesis_keys: Sequence[str]) -> dict[str, Any]:
    """One body flattened into a table row: base, low and high of every ranged quantity."""

    body = item["body"]
    record = body.record
    attitude = body.attitude
    relation = item["relation"]
    representation = item.get("representation") or {}
    shares = item["rock_classes"]
    scored = item["hypotheses"]
    row: dict[str, Any] = {
        "body_id": body.body_id,
        "kind": body.kind,
        "method": body.method,
        "model": body.model,
        "scope": body.scope,
        "source": record.get("source"),
        "quantity": record.get("quantity"),
        "unit": record.get("unit"),
        "decision_use": record.get("decision_use"),
        "fit_status": record.get("fit_status"),
        "doi_state": record.get("doi_state"),
        "decision_basis": record.get("decision_basis"),
        "level": _number(record.get("level")),
        "level_basis": record.get("level_basis"),
        "doi_constrained_fraction_reference_pair": _number(
            record.get("doi_constrained_fraction_reference_pair")
        ),
        "doi_constrained_fraction_sensitivity": _number(
            record.get("doi_constrained_fraction_sensitivity")
        ),
        "centroid_easting_m": _number(record.get("centroid_easting_m")),
        "centroid_northing_m": _number(record.get("centroid_northing_m")),
        "centroid_elevation_m": _number(record.get("centroid_elevation_m")),
        "value_max": _number(record.get("value_max")),
        "value_median": _number(record.get("value_median")),
        "peak_depth_m": _number(record.get("peak_depth_m")),
        "cells_above_ground": record.get("cells_above_ground"),
        "cells_below_core": record.get("cells_below_core"),
        "supporting_lines": "; ".join(record.get("supporting_lines") or ()),
        "shape": attitude.get("shape"),
        "shape_class": attitude.get("shape_class"),
        "open_at_depth": attitude.get("open_at_depth"),
        "base_open_fraction": _number(attitude.get("base_open_fraction")),
        "strike_deg": _number(attitude.get("strike_deg")),
        "dip_azimuth_deg": _number(attitude.get("dip_azimuth_deg")),
        "long_axis_azimuth_deg": _number(attitude.get("long_axis_azimuth_deg")),
        "long_axis_plunge_deg": _number(attitude.get("long_axis_plunge_deg")),
        "apparent_dip_deg_section": _number(attitude.get("apparent_dip_deg")),
        "plane_spread_deg_p50": _number(attitude.get("plane_spread_deg_p50")),
        "plane_spread_deg_p90": _number(attitude.get("plane_spread_deg_p90")),
        "attitude_basis": attitude.get("basis"),
        # A 2.5-D zone has no volume (``section_geometry.SECTION_BLIND``), so no cells are counted.
        "cells": record.get("cell_count") if body.kind == "3-D volume" else None,
        "cell_m": _number(body.cell) if body.kind == "3-D volume" else None,
    }
    for name, span in body.ranges.items():
        row[name] = _number(span.get("base"))
        row[f"{name}_low"] = _number(span.get("low"))
        row[f"{name}_high"] = _number(span.get("high"))
    held = stability(body)
    tested = tested_variants(body.variants)
    row.update(
        variants=len(body.variants),
        variants_tested=held["variants_tested"],
        variants_present=sum(1 for variant in tested if variant.get("present")),
        persistence=persistence(body),
        variants_coinciding="; ".join(
            f"{variant['name']} (= {variant['coincides_with']})"
            for variant in body.variants
            if variant.get("coincides_with")
        ),
        variants_absent="; ".join(
            variant["name"] for variant in tested if not variant.get("present")
        ),
        kept_share_min=_number(held["kept_share_min"]),
        jaccard_min=_number(held["jaccard_min"]),
        jaccard_median=_number(held["jaccard_median"]),
        size_ratio_low=_number(held["size_ratio_low"]),
        size_ratio_high=_number(held["size_ratio_high"]),
        centroid_shift_max_m=_number(held["centroid_shift_max_m"]),
        long_axis_turn_max_deg=_number(held["long_axis_turn_max_deg"]),
        plunge_change_max_deg=_number(held["plunge_change_max_deg"]),
        dip_change_max_deg=_number(held["dip_change_max_deg"]),
        strike_change_max_deg=_number(held["strike_change_max_deg"]),
        variants_split=held["variants_split"],
        variants_merged=held["variants_merged"],
        merged_with="; ".join(held["merged_with"]),
        threshold_extent_status=record.get("threshold_extent_status"),
        threshold_volume_ratio=_number(record.get("threshold_volume_ratio")),
        relation=relation.get("relation"),
        relation_partners="; ".join(relation.get("partners", [])),
        relation_adjacent="; ".join(relation.get("adjacent_partners", [])),
        relation_gap_m=_number(relation.get("gap_m")),
        relation_covering="; ".join(relation.get("covering_models", [])),
        representation_other=representation.get("other_model"),
        representation_body_share=_number(representation.get("share_in_other_bodies")),
        representation_bodies="; ".join(representation.get("other_bodies", [])),
        representation_level_share=_number(representation.get("share_above_other_level")),
        representation_unread_share=_number(representation.get("share_outside_other_support")),
        rock_class_dominant=shares.get("dominant"),
        rock_classed_cells=shares.get("classed_cells", 0),
        rock_class_lines="; ".join(shares.get("lines", [])),
        **{
            f"rock_{key}": _number(shares.get("shares", {}).get(key))
            for key, _label, _meaning in ROCK_CLASSES
            if key != "unconstrained"
        },
    )
    for key in hypothesis_keys:
        row[f"p_{key}"] = _number(scored["probabilities"].get(key))
        span = scored.get("variant_span", {}).get(key)
        row[f"p_{key}_low"] = _number(span[0]) if span else None
        row[f"p_{key}_high"] = _number(span[1]) if span else None
    row.update(
        top_hypothesis=scored.get("top"),
        hypothesis_summary=scored.get("summary"),
        evidence=_evidence_text(item.get("observations", {})),
        element_association=item.get("element_association"),
        depth_caveat=record.get("depth_caveat"),
        qualification=" ".join(str(text) for text in record.get("qualification", ()) or ()),
        sheet="; ".join(item.get("sheet") or ()),
        no_resource_statement=NO_RESOURCE_STATEMENT,
    )
    return row


def _evidence_text(observations: Mapping[str, Any]) -> str:
    parts = []
    for name, levels in observations.items():
        if levels is None:
            parts.append(f"{name}: not observed")
        else:
            value = (levels,) if isinstance(levels, str) else tuple(levels)
            parts.append(f"{name}: {' or '.join(value)}")
    return "; ".join(parts)


def _variant_rows(assessed) -> list[dict[str, Any]]:
    rows = []
    for item in assessed:
        body = item["body"]
        for variant in body.variants:
            rows.append(
                {
                    "body_id": body.body_id,
                    **{
                        key: (
                            None if isinstance(value, float) and not math.isfinite(value) else value
                        )
                        for key, value in variant.items()
                        if key != "normal" and not isinstance(value, np.ndarray | list | tuple)
                    },
                    "merged_with": "; ".join(variant.get("merged_with") or ()),
                }
            )
    return rows


def write_inventory(
    output: Path,
    assessed: Sequence[Mapping[str, Any]],
    *,
    pairs: Sequence[Mapping[str, Any]],
    classes,
    document: Mapping[str, Any],
    epsg: int,
) -> tuple[Path, ...]:
    """Write the table, GeoPackage, cells, manifest and per-body sheets into ``output``."""

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.spatial import vector_io

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    hypothesis_keys = tuple(document["hypotheses"]["document"]["hypotheses"])
    rows = [inventory_row(item, hypothesis_keys) for item in assessed]
    sheeted = [item for item in assessed if item.get("sheet")]
    table = pd.DataFrame(rows)
    table.to_csv(output / TABLE, index=False)
    written: list[Path] = [output / TABLE]

    package = output / PACKAGE
    package.unlink(missing_ok=True)
    crs = f"EPSG:{int(epsg)}"
    volumes = [
        (row, item)
        for row, item in zip(rows, assessed, strict=True)
        if item["body"].kind == "3-D volume"
    ]
    zones = [
        (row, item)
        for row, item in zip(rows, assessed, strict=True)
        if item["body"].kind != "3-D volume"
    ]
    if volumes:
        vector_io.write_layer(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                [row for row, _item in volumes],
                geometry=[
                    plan_footprint(item["body"].points, item["body"].cell) for _row, item in volumes
                ],
                crs=crs,
            ),
            package,
            "volume_bodies",
        )
    if zones:
        vector_io.write_layer(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                [row for row, _item in zones],
                geometry=[plan_trace(item["body"].points) for _row, item in zones],
                crs=crs,
            ),
            package,
            "section_zones",
        )
    variant_rows = _variant_rows(assessed)
    if variant_rows:
        vector_io.write_attribute_table(pd.DataFrame(variant_rows), package, "body_variants")
    if pairs:
        vector_io.write_attribute_table(pd.DataFrame(list(pairs)), package, "body_relations")
    if classes is not None and len(classes):
        from shapely import points as shapely_points

        vector_io.write_layer(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                classes.drop(columns=["row"]),
                geometry=shapely_points(
                    classes[["easting", "northing", "elevation_m"]].to_numpy(float)
                ),
                crs=crs,
            ),
            package,
            "rock_class_cells",
        )
    if package.is_file():
        written.append(package)

    cells = (
        pd.concat(
            [
                pd.DataFrame(
                    {
                        "body_id": item["body"].body_id,
                        "kind": item["body"].kind,
                        "easting": item["body"].points[:, 0],
                        "northing": item["body"].points[:, 1],
                        "elevation_m": item["body"].points[:, 2],
                        "cell_m": item["body"].cell,
                    }
                )
                for item in assessed
            ],
            ignore_index=True,
        )
        if assessed
        else pd.DataFrame(
            columns=["body_id", "kind", "easting", "northing", "elevation_m", "cell_m"]
        )
    )
    cells.to_parquet(output / CELLS, index=False)
    written.append(output / CELLS)

    manifest = {
        "schema": SCHEMA,
        **document,
        "files": {
            "table": TABLE,
            "geopackage": PACKAGE,
            "cells": CELLS,
            "sheets": FIGURES if sheeted else None,
        },
        "sheets": {
            **document.get("sheet_rule", {}),
            "count": len(sheeted),
            "bodies": {item["body"].body_id: item["sheet"] for item in sheeted},
            "without_sheet": len(assessed) - len(sheeted),
        },
        "variant_families": {
            "cutoff": (
                "the level moved to each model's 80th and 95th percentiles, never below its "
                "physical floor but free of its nominal level (sections: 0.8 and 1.2 times the "
                "line's chargeable threshold, never below its floor); the levels each model "
                "drew are its variants' level, and a cutoff whose level coincides with the base "
                "level or another cutoff's is marked coincides_with and tests nothing"
            ),
            "doi": "the other depth-of-investigation measure, at the base level",
            "member": "each accepted sensitivity-ensemble member at its own level, never below the model's physical floor, judged by the base model's DOI",
        },
        "bodies": [
            {
                "body_id": item["body"].body_id,
                "kind": item["body"].kind,
                "record": item["body"].record,
                "attitude": item["body"].attitude,
                "ranges": item["body"].ranges,
                "variants": item["body"].variants,
                "stability": stability(item["body"]),
                "relation": item["relation"],
                "representation": item.get("representation"),
                "rock_classes": item["rock_classes"],
                "elements": item["elements"],
                "element_association": item["element_association"],
                "observations": item["observations"],
                "hypotheses": item["hypotheses"],
                "sheet": item["sheet"],
            }
            for item in assessed
        ],
        "relations": list(pairs),
        "no_resource_statement": NO_RESOURCE_STATEMENT,
    }
    write_json(output / MANIFEST, manifest)
    written.append(output / MANIFEST)
    pages = [_sheet(item, document, number) for number, item in enumerate(sheeted, start=1)]
    if pages:
        written.extend(
            pdf_map.write_figure_bundle(
                output / FIGURES,
                pages,
                qualifications=(
                    "One sheet per interpreted body: its geometry as the range over the cutoffs, "
                    "ensemble members and depth-of-investigation measures, its relation to the "
                    "other method, its rock classes and the declared deposit-model hypotheses.",
                    NO_RESOURCE_STATEMENT,
                ),
            )
        )
    return tuple(written)


def read_inventory_cells(path: Path):
    """The cell centres of every inventory body, as ``drilling.calculate`` reads them."""

    import pandas as pd

    path = Path(path)
    if path.is_dir():
        path = path / CELLS
    elif path.suffix.casefold() != ".parquet":
        path = path.parent / CELLS
    cells = pd.read_parquet(path)
    manifest = path.parent / MANIFEST
    if manifest.is_file():
        document = json.loads(manifest.read_text(encoding="utf-8"))
        if document.get("schema") != SCHEMA:
            raise ValueError(f"{manifest.name} is not a {SCHEMA} inventory")
        summary = {
            body["body_id"]: {
                "top_hypothesis": body["hypotheses"].get("top"),
                "hypothesis_summary": body["hypotheses"].get("summary"),
                "relation": body["relation"].get("relation"),
                "rock_class_dominant": body["rock_classes"].get("dominant"),
                "shape": body["attitude"].get("shape"),
                "dip_deg": body["attitude"].get("dip_deg"),
                "decision_use": body["record"].get("decision_use"),
            }
            for body in document.get("bodies", [])
        }
        cells.attrs["bodies"] = summary
    return cells


# --------------------------------------------------------------------------- sheets

PAGE_WIDTH, PAGE_HEIGHT = 842.0, 595.0
_DRAWING = (48.0, 290.0, 640.0, 243.2)
_CHART = (48.0, 40.0, 600.0, 144.0)


def _span_text(span: Mapping[str, Any] | None, unit: str = "m", digits: int = 0) -> str:
    if not span or span.get("base") is None:
        return map_sheets.MISSING
    fmt = f"{{:,.{digits}f}}"
    text = fmt.format(span["base"]) + f" {unit}"
    if span.get("low") is not None and span.get("high") is not None:
        text += f" ({fmt.format(span['low'])}-{fmt.format(span['high'])})"
    families = span.get("families") or {}
    if families:
        text += (
            " ["
            + "; ".join(
                f"{_FAMILY.get(name, name)} {fmt.format(low)}-{fmt.format(high)}"
                for name, (low, high) in families.items()
            )
            + "]"
        )
    return text


def _long_axis_text(attitude: Mapping[str, Any]) -> str:
    """A body's long axis in words: its plunge and the bearing of its lower end, a level axis by
    its bearing (0-180 degrees) and a vertical one without one (``target_geometry.line_attitude``)."""

    plunge = _number(attitude.get("long_axis_plunge_deg"))
    trend = _number(attitude.get("long_axis_azimuth_deg"))
    if plunge is None:
        return "no long axis"
    if trend is None:
        return f"long axis vertical (plunge {plunge:.0f} deg), so it has no trend"
    if round(plunge) == 0:
        return f"long axis level, bearing {trend:03.0f}-{(trend + 180.0) % 360.0:03.0f} deg"
    return f"long axis plunging {plunge:.0f} deg towards {trend:03.0f} deg"


def _held_text(body) -> str:
    """Which variants detect a body and how far its geometry holds across them, in words."""

    tested = tested_variants(body.variants)
    coinciding = [
        f"{variant['name']} coincides with "
        + ("the body's level" if variant["coincides_with"] == "base" else variant["coincides_with"])
        for variant in body.variants
        if variant.get("coincides_with")
    ]
    tail = (
        f" ({'; '.join(coinciding)}, so {'they test' if len(coinciding) > 1 else 'it tests'} "
        "nothing)"
        if coinciding
        else ""
    )
    if not tested:
        return f"No variant tests anything{tail}: its persistence and stability are unknown."
    present = sum(1 for variant in tested if variant.get("present"))
    absent = [variant["name"] for variant in tested if not variant.get("present")]
    held = stability(body)
    counted = (
        f"the {len(tested)} variants that test something"
        if len(tested) > 1
        else "the one variant that tests something"
    )
    text = (
        f"Detected in {present} of {counted}"
        + (f" (absent in {', '.join(absent)})" if absent else "")
        + tail
        + "; a detection is one shared cell."
    )
    parts = [f"keeps at least {100 * held['kept_share_min']:.0f} % of its cells"]
    if held["jaccard_min"] is not None:
        parts.append(
            f"intersection over union {held['jaccard_min']:.2f} at least, "
            f"{held['jaccard_median']:.2f} median"
        )
    if held["size_ratio_low"] is not None:
        parts.append(f"size {held['size_ratio_low']:.2f}-{held['size_ratio_high']:.2f} times")
    if held["centroid_shift_max_m"] is not None:
        parts.append(f"centroid moves up to {held['centroid_shift_max_m']:.0f} m")
    if held["long_axis_turn_max_deg"] is not None:
        parts.append(f"long axis turns up to {held['long_axis_turn_max_deg']:.0f} deg")
    if held["dip_change_max_deg"] is not None:
        parts.append(f"dip changes up to {held['dip_change_max_deg']:.0f} deg")
    if held["variants_split"]:
        parts.append(f"split in {held['variants_split']}")
    if held["variants_merged"]:
        parts.append(f"merged in {held['variants_merged']} (with {', '.join(held['merged_with'])})")
    return f"{text} Across them it {'; '.join(parts)}."


def _facts(item: Mapping[str, Any], document: Mapping[str, Any]) -> list[str]:
    body = item["body"]
    ranges = body.ranges
    attitude = body.attitude
    facts = []
    if body.kind == "3-D volume":
        facts.append(
            f"Depth to top {_span_text(ranges.get('depth_to_top_m'))}; depth to bottom "
            f"{_span_text(ranges.get('depth_to_bottom_m'))}; length {_span_text(ranges.get('length_m'))}; "
            f"width {_span_text(ranges.get('width_m'))}; plan area "
            f"{_span_text(ranges.get('plan_area_m2'), 'm2')}; volume "
            f"{_span_text(ranges.get('volume_m3'), 'm3')}, the anomaly's on the model's cells, "
            "not an orebody's."
        )
        if attitude.get("shape") == "tabular":
            facts.append(
                f"Tabular: dip {_span_text(ranges.get('dip_deg'), 'deg')} towards "
                f"{attitude.get('dip_azimuth_deg', 0.0):.0f} deg (strike {attitude.get('strike_deg', 0.0):.0f}); "
                f"plane spread over the variants P50 {attitude.get('plane_spread_deg_p50') or 0:.0f} deg, "
                f"P90 {attitude.get('plane_spread_deg_p90') or 0:.0f} deg; true thickness "
                f"{_span_text(ranges.get('true_thickness_m'))}, {attitude.get('basis')}."
            )
        elif attitude.get("shape") == "open":
            facts.append(f"{attitude.get('shape_class')}; {attitude.get('basis')}.")
        else:
            facts.append(
                f"{attitude.get('shape_class')}: no plane, so no dip or true thickness; "
                f"{_long_axis_text(attitude)}."
            )
    else:
        facts.append(
            f"Depth to top {_span_text(ranges.get('depth_to_top_m'))}; depth to bottom "
            f"{_span_text(ranges.get('depth_to_bottom_m'))}; apparent width along the line "
            f"{_span_text(ranges.get('apparent_width_m'))}; apparent dip in the section "
            f"{_span_text(ranges.get('apparent_dip_deg'), 'deg')}. {attitude.get('basis')}."
        )
    if attitude.get("open_at_depth"):
        facts.append(
            f"Open at depth: {100 * attitude['base_open_fraction']:.0f} % of its columns end where "
            "the interpretable ground ends, so its depth to bottom is where the data stop "
            "seeing, not where the body closes."
        )
    facts.append(
        f"{_held_text(body)} {body.record.get('threshold_extent_qualification') or ''}".strip()
    )
    relation = item["relation"]
    other = "IP" if body.method == "magnetic" else "magnetics"
    partners = ", ".join(relation.get("partners", [])) or "none"
    facts.append(
        f"Relation to {other}: {relation.get('relation')} (partners {partners}"
        + (
            f", gap {relation['gap_m']:.0f} m"
            if isinstance(relation.get("gap_m"), int | float)
            else ""
        )
        + f"). Rule: {document.get('relation_rule', '')}"
    )
    shares = item["rock_classes"]
    if shares.get("classed_cells"):
        facts.append(
            "Rock classes of the IP section cells it holds ("
            + ", ".join(shares.get("lines", []))
            + "): "
            + ", ".join(
                f"{_LABELS[key]} {100 * value:.0f} %"
                for key, value in sorted(shares["shares"].items(), key=lambda pair: -pair[1])
                if value > 0
            )
            + f" of {shares['classed_cells']} classed cells."
        )
    else:
        facts.append("Rock classes: no classed IP section cell lies in this body.")
    scored = item["hypotheses"]
    span = scored.get("variant_span", {}).get(scored.get("top"))
    facts.append(
        f"Deposit-model hypotheses (declared priors and likelihoods): {scored.get('summary')}"
        + (
            f"; the leading one spans {100 * span[0]:.0f}-{100 * span[1]:.0f} % over the geometry variants"
            if span
            else ""
        )
        + f". Evidence: {_evidence_text(item.get('observations', {}))}."
    )
    facts.append(f"Drilled elements near it: {item.get('element_association')}.")
    facts.append(
        f"Decision use: {body.record.get('decision_use') or 'not assessed'}. "
        f"{body.record.get('decision_basis') or ''}"
    )
    facts.append(str(body.record.get("depth_caveat") or ""))
    facts.append(NO_RESOURCE_STATEMENT)
    return [fact for fact in facts if fact.strip()]


def _drawing(item: Mapping[str, Any]) -> pdf_map.PdfImage:
    body = item["body"]
    if body.kind == "3-D volume":
        from mining_pipeline.core.interpretation.target_table import BodyCells
        from mining_pipeline.products.body_figures import body_figure

        method = "IP3D" if body.method == "electrical" else body.model
        return body_figure(
            body.record, BodyCells(body.body_id, body.points, body.cell), method=method
        )
    return _section_drawing(body)


def _section_drawing(body) -> pdf_map.PdfImage:
    from matplotlib.collections import PolyCollection
    from matplotlib.figure import Figure

    from mining_pipeline.products.body_figures import DPI, figure_to_image

    fig = Figure(figsize=(10.0, 3.8), dpi=DPI, facecolor="white")
    ax = fig.add_subplot(1, 1, 1)
    along = np.asarray(body.along if body.along is not None else body.points[:, 0], dtype=float)
    elevation = body.points[:, 2]
    half = body.cell / 2.0
    squares = np.stack(
        [
            np.column_stack((along - half, elevation - half)),
            np.column_stack((along + half, elevation - half)),
            np.column_stack((along + half, elevation + half)),
            np.column_stack((along - half, elevation + half)),
        ],
        axis=1,
    )
    ax.add_collection(
        PolyCollection(list(squares), facecolors="#6c3483", edgecolors="none", alpha=0.8)
    )
    ax.set_xlim(float(along.min()) - 4 * body.cell, float(along.max()) + 4 * body.cell)
    ax.set_ylim(float(elevation.min()) - 4 * body.cell, float(elevation.max()) + 4 * body.cell)
    ax.set_aspect("equal")
    ax.set_xlabel(f"chainage along {body.model} (m)", fontsize=7)
    ax.set_ylabel("elevation (m)", fontsize=7)
    ax.tick_params(labelsize=6)
    ax.set_title(f"{body.body_id}: chargeable cells in the section plane", fontsize=8)
    fig.subplots_adjust(left=0.08, right=0.98, bottom=0.15, top=0.9)
    return figure_to_image(fig)


def _chart(item: Mapping[str, Any], document: Mapping[str, Any]) -> pdf_map.PdfImage:
    """The posterior with its spread over the variants, and the main ranges by family."""

    from matplotlib.figure import Figure

    from mining_pipeline.products.body_figures import DPI, figure_to_image

    body = item["body"]
    scored = item["hypotheses"]
    labels = {
        key: str(value.get("label", key))
        for key, value in document["hypotheses"]["document"]["hypotheses"].items()
    }
    fig = Figure(figsize=(10.0, 2.4), dpi=DPI, facecolor="white")
    left, right = fig.add_subplot(1, 2, 1), fig.add_subplot(1, 2, 2)
    keys = list(scored["probabilities"])
    values = [scored["probabilities"][key] for key in keys]
    spans = [
        scored.get("variant_span", {}).get(key, [value, value])
        for key, value in zip(keys, values, strict=True)
    ]
    positions = np.arange(len(keys))
    left.barh(positions, values, color="#2e86c1")
    left.errorbar(
        values,
        positions,
        xerr=[
            [max(0.0, value - span[0]) for value, span in zip(values, spans, strict=True)],
            [max(0.0, span[1] - value) for value, span in zip(values, spans, strict=True)],
        ],
        fmt="none",
        ecolor="#1b2631",
        capsize=2,
        lw=0.8,
    )
    left.set_yticks(positions, [labels.get(key, key) for key in keys], fontsize=6.5)
    left.invert_yaxis()
    left.set_xlim(0, 1)
    left.set_xlabel("posterior probability (bars: base; whiskers: geometry variants)", fontsize=6.5)
    left.tick_params(labelsize=6)
    names = (
        ("depth_to_top_m", "depth to top"),
        ("depth_to_bottom_m", "depth to bottom"),
        (
            "length_m" if body.kind == "3-D volume" else "apparent_width_m",
            "length" if body.kind == "3-D volume" else "apparent width",
        ),
        (
            "true_thickness_m" if body.kind == "3-D volume" else "apparent_thickness_m",
            "true thickness" if body.kind == "3-D volume" else "apparent thickness",
        ),
    )
    colours = {"cutoff": "#ca6f1e", "doi": "#117a65", "member": "#7d3c98"}
    for row, (name, _label) in enumerate(names):
        span = body.ranges.get(name) or {}
        if span.get("base") is None:
            continue
        right.plot(
            [span["low"], span["high"]], [row, row], color="#909497", lw=4, solid_capstyle="butt"
        )
        for offset, (family, (low, high)) in enumerate((span.get("families") or {}).items()):
            right.plot(
                [low, high],
                [row + 0.18 + 0.1 * offset] * 2,
                color=colours.get(family, "#555555"),
                lw=1.6,
                label=_FAMILY.get(family, family) if row == 0 else None,
            )
        right.plot([span["base"]], [row], "o", color="black", ms=3)
    right.set_yticks(range(len(names)), [label for _name, label in names], fontsize=6.5)
    right.invert_yaxis()
    right.set_xlabel("metres (grey: all variants; dot: base)", fontsize=6.5)
    right.tick_params(labelsize=6)
    right.legend(fontsize=6, frameon=False, loc="lower right")
    fig.subplots_adjust(left=0.16, right=0.98, bottom=0.22, top=0.95, wspace=0.55)
    return figure_to_image(fig)


def _sheet(item: Mapping[str, Any], document: Mapping[str, Any], number: int) -> pdf_map.PdfPage:
    body = item["body"]
    content = [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        pdf_map.pdf_text(
            48, 560, f"Body {body.body_id}: {body.record.get('source', '')} ({body.kind})", 14
        ),
        pdf_map.pdf_text(
            48,
            544,
            f"{document.get('project', '')} | EPSG:{document.get('epsg', '')} | body inventory sheet",
            8,
        ),
        pdf_map.pdf_text(
            48, 30, "Interpreted inversion body; geometry as ranges, never a resource.", 8
        ),
        pdf_map.pdf_text(760, 30, f"Sheet {number}", 8),
    ]
    images = {"Body": _drawing(item), "Chart": _chart(item, document)}
    for name, (x, y, width, height) in (("Body", _DRAWING), ("Chart", _CHART)):
        content.extend(
            ("q", f"{width:.3f} 0 0 {height:.3f} {x:.3f} {y:.3f} cm", f"/{name} Do", "Q")
        )
    lines = [line for fact in _facts(item, document) for line in textwrap.wrap(fact, 200)]
    room = int((282.0 - 190.0) / 7.0)
    if len(lines) > room:
        lines = [*lines[: room - 1], "Further facts are in Body_Inventory.json."]
    for index, text in enumerate(lines):
        content.append(pdf_map.pdf_text(48, 282.0 - index * 7.0, text, 5.6))
    return pdf_map.PdfPage("\n".join(content), images)
