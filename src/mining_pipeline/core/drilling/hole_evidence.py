"""Drilled evidence for target modelling: aligned collars, classified logs and composites.

The adapter reads the declared historical register, its map positions and field controls,
and any recent holes, and returns them in one canonical form: each hole as a
:class:`HolePosition` with its uncertainty, every logged interval with its class, and the
composited analyses with their reliability. What is read and how it is weighted is declared in
the specification; nothing here names a project.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.logged_holes import (
    ClassRule,
    classify_text,
    sample_reliability,
)
from mining_pipeline.core.drilling.positions import HolePosition, control_matched_positions
from mining_pipeline.core.drilling.trajectories import DeviationModel

__all__ = [
    "CorePXRFSource",
    "HoleEvidence",
    "class_rules",
    "core_pxrf_sources",
    "method_precedence",
    "preferred_analyses",
    "read_hole_evidence",
]


@dataclass(frozen=True)
class CorePXRFSource:
    """One declared core pXRF workbook of a recent hole.

    ``sheet`` names the sheet that holds the readings where it is not the first: a field team's
    consolidated workbook opens on a summary. ``depth_range_m`` keeps only readings from its
    first depth up to (not including) its second, so a workbook that repeats readings other
    listed files already hold can add just the core those files never read.
    """

    path: Any
    sheet: str | None = None
    depth_range_m: tuple[float, float] | None = None

    def keeps(self, depth: float) -> bool:
        if self.depth_range_m is None:
            return True
        start, end = self.depth_range_m
        return start <= depth < end


def core_pxrf_sources(recent: dict[str, Any]) -> list[CorePXRFSource]:
    """A recent hole's ``core_pxrf`` entries, each a path or an object.

    An object takes ``path`` and optionally ``sheet`` and ``depth_range_m`` (``[from, to]``).
    """

    sources = []
    for entry in recent.get("core_pxrf", []):
        if not isinstance(entry, dict):
            sources.append(CorePXRFSource(entry))
            continue
        unknown = set(entry) - {"path", "sheet", "depth_range_m"}
        if unknown or "path" not in entry:
            raise ValueError(
                f"{recent.get('hole_id')}: a core_pxrf object takes path, sheet and "
                f"depth_range_m; got {sorted(entry)}"
            )
        window = entry.get("depth_range_m")
        if window is not None:
            start, end = (float(value) for value in window)
            if not (math.isfinite(start) and math.isfinite(end) and start < end):
                raise ValueError(
                    f"{recent.get('hole_id')}: depth_range_m must run from a shallower to a "
                    f"deeper depth; got {window}"
                )
            window = (start, end)
        sources.append(CorePXRFSource(entry["path"], entry.get("sheet"), window))
    return sources


@dataclass
class HoleEvidence:
    """Every hole the calculation may use, in the form the evidence sources consume.

    ``records`` hold each hole's :class:`HolePosition` under ``position``, its ``role`` and, for
    a recent hole, its declaration under ``spec``. ``classes`` are logged intervals with their
    class index and full description; ``analyses`` are individual values and ``composites``
    their fixed-length composites, each with a reliability. Where a sample interval was analysed
    by several methods only the declared preferred one is composited (:func:`preferred_analyses`);
    ``composited`` marks the analyses that entered.

    A reading below detection is kept as a zero ``value`` with ``censored`` set and its
    ``detection_limit`` (in the value's unit) beside it. In a composite, ``censored`` is the
    share of the analysed length below detection and ``censored_bound`` that share times the
    limits, so the composite's true value lies between ``value`` and ``value + censored_bound``
    (unbounded above where a limit was not recorded).
    """

    records: list[dict[str, Any]]
    holes: pd.DataFrame
    classes: pd.DataFrame
    analyses: pd.DataFrame
    composites: pd.DataFrame
    rules: tuple[ClassRule, ...]
    summary: dict[str, Any] = field(default_factory=dict)

    def positions(self) -> dict[str, HolePosition]:
        return {record["position"].hole_id: record["position"] for record in self.records}


def class_rules(items) -> tuple[ClassRule, ...]:
    """Declared loggable classes, in the order their tokens are checked."""

    return tuple(
        ClassRule(
            name=item["name"],
            tokens=tuple(item.get("tokens", ())),
            exclude=tuple(item.get("exclude", ())),
            map_codes=tuple(item.get("map_codes", ())),
        )
        for item in items
    )


def method_precedence(analysis: dict[str, Any]) -> tuple[str, ...]:
    """The declared order in which analytical methods are preferred, checked against the columns.

    ``analysis`` is the ``holes.historical.analyses`` block. An element read from columns of more
    than one method needs every one of them in ``method_precedence``: which analysis of a sample
    counts must be a declared choice, never the order the columns happen to be listed in.
    """

    precedence = tuple(analysis.get("method_precedence", ()))
    for element, rule in analysis["elements"].items():
        methods = {item["method"] for item in rule["columns"]}
        missing = sorted(methods - set(precedence))
        if len(methods) > 1 and missing:
            raise ValueError(
                f"{element} is analysed by {sorted(methods)}; declare their order in "
                f"holes.historical.analyses.method_precedence (missing {missing})"
            )
    return precedence


def preferred_analyses(analyses: pd.DataFrame, precedence) -> pd.DataFrame:
    """One analysis per hole, element, source and interval: that of the most preferred method.

    A sample interval analysed by several methods (a chemical and a spectral reading of one
    pulp) keeps the method earliest in ``precedence``; another method's value enters only where
    the preferred one gave none. Methods not in ``precedence`` come after those that are. Within
    one method the first analysis in input order is kept, and the result is sorted by depth with
    a stable sort, so the choice never depends on how a sort happens to order equal depths.
    """

    if analyses.empty:
        return analyses
    rank = {method: index for index, method in enumerate(precedence)}
    ranked = analyses.assign(_rank=analyses.method.map(rank).fillna(len(rank)).to_numpy(float))
    ranked = ranked.sort_values(
        ["hole_id", "element", "source", "from_m", "to_m", "_rank"], kind="stable"
    )
    return ranked.drop_duplicates(["hole_id", "element", "source", "from_m", "to_m"]).drop(
        columns="_rank"
    )


def _number(value) -> float:
    try:
        return float(value)
    except TypeError, ValueError:
        return float("nan")


def read_hole_evidence(
    spec: dict[str, Any],
    *,
    rules: Sequence[ClassRule],
    epsg: int,
    bounds: tuple[float, float, float, float],
    resolve: Callable[[Any], Path],
    notes: list[str],
) -> HoleEvidence:
    """Collar alignment, classified logs and composited analyses for every hole within ``bounds``.

    ``spec`` is the specification's ``holes`` block; ``resolve`` turns a declared path into a
    file. Historical map positions are corrected by the field-located control holes, and every
    hole carries the scatter of that correction as its position uncertainty.
    """

    import geopandas as gpd

    from mining_pipeline.core.drilling.drillholes import composites
    from mining_pipeline.core.drilling.normalization import read_register
    from mining_pipeline.core.drilling.register_readers import (
        hole_number,
        read_collar_sheet,
        read_depth_log,
        sample_depth,
    )
    from mining_pipeline.core.spatial.control_correction import fit_planar_correction

    historical = spec["historical"]
    holes_table, lithology, samples = read_register(
        resolve(historical["register_workbook"]), columns=historical.get("register_columns")
    )
    prefix = historical["hole_prefix"]

    map_positions: dict[str, tuple[float, float]] = {}
    map_depths: dict[str, float] = {}
    for source in historical["map_positions"]:
        frame = (
            pd.read_csv(resolve(source["path"]))
            if str(source["path"]).casefold().endswith(".csv")
            else gpd.read_file(resolve(source["path"]), layer=source.get("layer")).to_crs(epsg)
        )
        for row in frame.to_dict("records"):
            number = hole_number(row.get(source["id_column"]))
            if number is None:
                continue
            if "geometry" in row and row["geometry"] is not None:
                x, y = float(row["geometry"].x), float(row["geometry"].y)
            else:
                x, y = float(row.get("easting", np.nan)), float(row.get("northing", np.nan))
            hole = f"{prefix}{number}"
            # Sources are listed in order of authority: the first position found for a hole
            # stands, and a later source only fills holes the earlier ones never located.
            if math.isfinite(x) and math.isfinite(y) and hole not in map_positions:
                map_positions[hole] = (x, y)
                depth = _number(row.get(source.get("depth_column", "")))
                if math.isfinite(depth) and depth > 0:
                    map_depths[hole] = depth

    controls_spec = historical["field_controls"]
    placemarks = gpd.read_file(resolve(controls_spec["path"]), layer=controls_spec["layer"]).to_crs(
        epsg
    )
    pattern = controls_spec["name_pattern"]
    field_positions: dict[str, tuple[float, float, float]] = {}
    for row in placemarks.to_dict("records"):
        matched = re.fullmatch(pattern, str(row.get("name", "")).strip())
        if not matched:
            continue
        accuracy = pd.to_numeric(row.get(controls_spec["accuracy_column"]), errors="coerce")
        hole = f"{prefix}{int(matched.group(1))}"
        if hole in map_positions and pd.notna(accuracy):
            field_positions[hole] = (
                float(row["geometry"].x),
                float(row["geometry"].y),
                float(accuracy),
            )
    paired = sorted(field_positions)
    correction = fit_planar_correction(
        np.array([map_positions[h] for h in paired]),
        np.array([field_positions[h][:2] for h in paired]),
        model=historical.get("correction_model", "translation"),
    )
    alternative = fit_planar_correction(
        np.array([map_positions[h] for h in paired]),
        np.array([field_positions[h][:2] for h in paired]),
        model="similarity" if correction.model == "translation" else "translation",
    )
    positions = control_matched_positions(
        map_positions,
        field_positions,
        correction,
        identification_sd_m=float(historical["identification_sd_m"]),
    )
    # Evidence is taken from the whole analysis grid, including ground just outside the
    # licence; only proposed collars are confined to the licence.
    x0, y0, x1, y1 = bounds
    depth_by_hole = {
        f"{prefix}{int(r.hole_number)}": float(r.depth_m)
        for r in holes_table.itertuples()
        if r.hole_number is not None and pd.notna(r.depth_m)
    }
    deviation_spec = historical["deviation"]
    deviation = DeviationModel(
        float(deviation_spec["sd_azimuth_deg_per_100m"]),
        float(deviation_spec["sd_dip_deg_per_100m"]),
    )
    hole_rows, records = [], []
    for hole, (x, y, sd_e, sd_n, basis) in sorted(positions.items()):
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            continue
        length = depth_by_hole.get(hole, map_depths.get(hole))
        if length is None:
            sample_ends = samples.loc[samples.hole_id == hole, "to_m"]
            length = float(sample_ends.max()) if len(sample_ends) else float("nan")
        if not (math.isfinite(length) and length > 0):
            notes.append(f"{hole}: located but no recorded depth; not used")
            continue
        position = HolePosition(
            hole,
            x,
            y,
            sd_e,
            sd_n,
            float(historical["elevation_sd_m"]),
            0.0,
            90.0,
            length,
            deviation,
            basis + "; trajectory unsurveyed, vertical with random-walk deviation",
        )
        records.append({"position": position, "role": "historical"})
        hole_rows.append(
            {
                "hole_id": hole,
                "role": "historical",
                "easting": x,
                "northing": y,
                "sd_easting_m": sd_e,
                "sd_northing_m": sd_n,
                "map_easting": map_positions[hole][0],
                "map_northing": map_positions[hole][1],
                "field_controlled": hole in field_positions,
                "length_m": length,
                "position_basis": position.basis,
            }
        )

    for recent in spec.get("recent", []):
        collars = read_collar_sheet(resolve(recent["collar_workbook"]), recent["collar_sheet"])
        match = collars[collars.hole_id == recent["hole_id"]]
        if match.empty:
            raise ValueError(f"{recent['hole_id']} is absent from its collar sheet")
        row = match.iloc[0]
        # The collar sheets leave drilled depth blank while a hole is in progress, so the
        # specification states the length the logs and samples actually reach.
        length = float(recent["length_m"])
        dev = recent.get("deviation")
        position = HolePosition(
            recent["hole_id"],
            float(row.easting),
            float(row.northing),
            float(recent["position_sd_m"]),
            float(recent["position_sd_m"]),
            float(recent["elevation_sd_m"]),
            float(row.azimuth_deg),
            float(row.dip_deg),
            length,
            DeviationModel(float(dev["sd_azimuth_deg_per_100m"]), float(dev["sd_dip_deg_per_100m"]))
            if dev
            else None,
            recent["position_basis"],
        )
        records.append({"position": position, "role": recent.get("role", "recent"), "spec": recent})
        hole_rows.append(
            {
                "hole_id": recent["hole_id"],
                "role": recent.get("role", "recent"),
                "easting": position.easting,
                "northing": position.northing,
                "sd_easting_m": position.sd_easting_m,
                "sd_northing_m": position.sd_northing_m,
                "length_m": length,
                "position_basis": position.basis,
            }
        )
    holes = pd.DataFrame(hole_rows)
    included = {r["position"].hole_id for r in records}

    class_rows = []
    hist_lith = lithology[lithology.hole_id.isin(included)]
    for row in hist_lith.itertuples():
        index = classify_text(row.description, rules)
        class_rows.append(
            {
                "hole_id": row.hole_id,
                "from_m": row.from_m,
                "to_m": row.to_m,
                "class_index": index,
                "class_name": rules[index].name if index >= 0 else "unknown",
                "source": "historical log",
                "text": str(row.description) if pd.notna(row.description) else "",
            }
        )
    for record in records:
        recent = record.get("spec")
        if not recent or not recent.get("geology_log"):
            continue
        log = recent["geology_log"]
        table = read_depth_log(resolve(log["path"]), log["sheet"])
        text = [
            " ".join(str(row[name]) for name in log["text_columns"] if pd.notna(row[name]))
            for row in table.to_dict("records")
        ]
        for (start, end), words in zip(table[["from_m", "to_m"]].to_numpy(), text, strict=True):
            index = classify_text(words, rules)
            class_rows.append(
                {
                    "hole_id": recent["hole_id"],
                    "from_m": float(start),
                    "to_m": float(end),
                    "class_index": index,
                    "class_name": rules[index].name if index >= 0 else "unknown",
                    "source": recent.get("log_source", "recent log"),
                    "text": words,
                }
            )
    classes = pd.DataFrame(class_rows)

    analysis = historical["analyses"]
    precedence = method_precedence(analysis)
    analyses = pd.DataFrame(
        _historical_analyses(samples[samples.hole_id.isin(included)], analysis)
        + _core_pxrf_analyses(records, resolve=resolve, notes=notes, sample_depth=sample_depth)
    )
    preferred = preferred_analyses(analyses[analyses.reliability > 0], precedence)
    analyses = analyses.assign(composited=analyses.index.isin(preferred.index))
    length = float(analysis["composite_length_m"])
    composite_rows = []
    for (_hole, element, source), block in preferred.groupby(["hole_id", "element", "source"]):
        censored = block.censored.astype(bool)
        block = block.assign(
            censored=censored.astype(float),
            censored_bound=block.detection_limit.where(censored, 0.0),
        )
        table = composites(
            block,
            columns=["value", "reliability", "censored", "censored_bound"],
            length_m=length,
            minimum_coverage=float(analysis["minimum_coverage"]),
        )
        table = table[table.value.notna()]
        # A limit missing from part of a composite leaves its upper bound open, not lower.
        open_bound = table.censored_bound_coverage < table.value_coverage
        table = table.assign(censored_bound=table.censored_bound.where(~open_bound, np.nan)).drop(
            columns=["censored_coverage", "censored_bound_coverage"]
        )
        composite_rows.append(table.assign(element=element, source=source))
    composited = pd.concat(composite_rows, ignore_index=True) if composite_rows else pd.DataFrame()
    summary = {
        "correction": {
            "model": correction.model,
            "parameters": correction.parameters,
            "controls": correction.controls,
            "control_holes": paired,
            "residual_rms_m": correction.residual_rms_m,
            "prediction_sd_m": correction.prediction_sd_m,
            "loo_rms_m": correction.loo_rms_m,
            "alternative": {"model": alternative.model, "loo_rms_m": alternative.loo_rms_m},
            "basis": "field GPS fixes of historical holes against their digitised map positions",
        },
        "holes": len(holes),
        "historical_holes": int((holes.role == "historical").sum()),
        "logged_intervals": len(classes),
        "unclassified_intervals": int((classes.class_index < 0).sum()) if len(classes) else 0,
        "analyses": len(analyses),
        "withheld_analyses": int(analyses.flagged.sum()) if len(analyses) else 0,
        "superseded_analyses": int(len(analyses[analyses.reliability > 0]) - len(preferred)),
        "composites": len(composited),
    }
    return HoleEvidence(
        records=records,
        holes=holes,
        classes=classes,
        analyses=analyses,
        composites=composited,
        rules=tuple(rules),
        summary=summary,
    )


def _historical_analyses(samples: pd.DataFrame, analysis: dict[str, Any]) -> list[dict]:
    """Historical values with their method weight and transcription verification."""

    tiers = analysis["verification_tiers"]
    rows = []
    for hole, block in samples.groupby("hole_id"):
        order = " ".join(str(v) for v in block.column_order.dropna().unique())
        for element, rule in analysis["elements"].items():
            columns = [c for c in rule["columns"] if c["column"] in block]
            if rule.get("requires_order_token") and not any(
                token in order for token in rule["requires_order_token"]
            ):
                continue
            # The register keeps one column per element. Where a hole's analysis order also names
            # a method the rule must not read (a spectral Ag, in per cent, beside a fire assay),
            # that one column may hold the other method's value, so the element is not read.
            if any(token in order for token in rule.get("excludes_order_token", ())):
                continue
            for item in columns:
                values = pd.to_numeric(block[item["column"]], errors="coerce") * float(
                    item.get("factor", 1.0)
                )
                for sample, value in zip(block.to_dict("records"), values, strict=True):
                    if not np.isfinite(value):
                        continue
                    note = str(sample.get("qa_note") or "")
                    checked_text = str(sample.get("checked") or "")
                    factor = float(tiers["default"])
                    flagged = any(token in note for token in tiers["withheld_tokens"])
                    for tier in tiers["notes"]:
                        if any(token in note for token in tier["tokens"]):
                            factor = min(factor, float(tier["factor"]))
                    checked = any(
                        token in checked_text or token in note for token in tiers["checked_tokens"]
                    )
                    reliability = sample_reliability(
                        float(item["method_weight"]) * (1.0 if checked else factor),
                        checked=True,
                        unchecked_factor=1.0,
                        flagged=flagged,
                    )
                    rows.append(
                        {
                            "hole_id": hole,
                            "sample_id": sample.get("sample_id"),
                            "from_m": sample.get("from_m"),
                            "to_m": sample.get("to_m"),
                            "element": element,
                            "value": float(value),
                            "unit": rule["unit"],
                            "method": item["method"],
                            "checked": checked,
                            "flagged": flagged,
                            "reliability": reliability,
                            "source": "historical analysis",
                            "censored": False,
                            "detection_limit": float("nan"),
                        }
                    )
    return rows


def _core_pxrf_analyses(records, *, resolve, notes, sample_depth) -> list[dict]:
    """Recent core screening readings at the depth written in each sample ID.

    Each reading stands for the core halfway to its neighbouring readings of the same hole and
    element, whichever file they come from (:func:`point_supports`), so files read at different
    spacings and re-reads of the same core tile the hole instead of overlapping.
    """

    from mining_pipeline.core.drilling.drillholes import point_supports
    from mining_pipeline.core.geochemistry.pxrf_readers import PXRFError, read_vanta_export

    rows = []
    for record in records:
        recent = record.get("spec")
        if not recent or not recent.get("core_pxrf"):
            continue
        if "pxrf_support_m" in recent:
            raise ValueError(
                f"{recent['hole_id']}: pxrf_support_m is replaced by pxrf_maximum_spacing_m, the "
                "widest spacing at which the core was read; each reading now stands for the core "
                "halfway to its neighbours"
            )
        spacing = float(recent["pxrf_maximum_spacing_m"])
        hole_rows: list[dict] = []
        for source in core_pxrf_sources(recent):
            path = source.path
            try:
                export = read_vanta_export(resolve(path), sheet=source.sheet)
            except PXRFError as exc:
                notes.append(f"{recent['hole_id']} core pXRF {Path(path).name}: {exc}")
                continue
            readings = export.readings
            field_rows = readings[readings.control_kind.isin(["field", "unknown"])]
            depth = field_rows["sample_code"].map(sample_depth)
            belongs = (
                field_rows["sample_code"]
                .astype(str)
                .str.contains(recent["pxrf_id_token"], regex=False)
            )
            within = [pd.notna(value) and source.keeps(float(value)) for value in depth]
            keep = field_rows[belongs & np.array(within, dtype=bool)].assign(depth_m=depth)
            rock = recent.get("pxrf_rock_element")
            if rock:
                # Every rock carries this element above the instrument's limit, so a shot that
                # reads it below detection did not read core (a misfire or a shot into air)
                # and its other values are not grades either.
                read_rock = export.results[
                    (export.results.element == rock)
                    & ~export.results.missing.astype(bool)
                    & ~export.results.censored.astype(bool)
                ].reading_key
                misfired = keep[~keep.reading_key.isin(read_rock)]
                if len(misfired):
                    notes.append(
                        f"{recent['hole_id']} core pXRF {Path(path).name}: "
                        f"{len(misfired)} shot(s) without {rock} above detection left out at "
                        f"{', '.join(f'{d:g}' for d in misfired.depth_m)} m"
                    )
                keep = keep[keep.reading_key.isin(read_rock)]
            results = export.results.merge(
                keep[["reading_key", "depth_m", "sample_code"]], on="reading_key"
            )
            for element, rule in recent["pxrf_elements"].items():
                chosen = results[(results.element == element) & ~results.missing.astype(bool)]
                # A reading below detection is a measured low, kept as zero with its limit; a
                # missing channel was never measured and is dropped above.
                below = chosen.censored.astype(bool).to_numpy()
                values = np.where(
                    below,
                    0.0,
                    pd.to_numeric(chosen.concentration_ppm, errors="coerce").to_numpy(float),
                )
                limits = pd.to_numeric(chosen.detection_limit_ppm, errors="coerce").to_numpy(float)
                factor = float(rule.get("factor", 1.0))
                for sample_id, value, sample_at, censored, limit in zip(
                    chosen.sample_code.astype(str),
                    values,
                    chosen.depth_m.to_numpy(float),
                    below,
                    limits,
                    strict=True,
                ):
                    if not math.isfinite(value):
                        continue
                    hole_rows.append(
                        {
                            "hole_id": recent["hole_id"],
                            "sample_id": sample_id,
                            "source_file": Path(path).name,
                            "depth_m": sample_at,
                            "element": element,
                            "value": value * factor,
                            "unit": rule["unit"],
                            "method": "core pXRF screening",
                            "checked": False,
                            "flagged": False,
                            "reliability": float(rule["reliability"]),
                            "source": recent.get("pxrf_source", "recent core pXRF"),
                            "censored": bool(censored),
                            "detection_limit": limit * factor if censored else float("nan"),
                        }
                    )
        for element in dict.fromkeys(row["element"] for row in hole_rows):
            chosen_rows = [row for row in hole_rows if row["element"] == element]
            starts, ends = point_supports(
                [row["depth_m"] for row in chosen_rows], maximum_spacing_m=spacing
            )
            for row, start, end in zip(chosen_rows, starts, ends, strict=True):
                row["from_m"], row["to_m"] = float(start), float(end)
        rows.extend(hole_rows)
    return rows
