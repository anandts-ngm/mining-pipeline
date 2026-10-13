"""Calculate ranked drill-hole designs from every independent line of evidence.

The stages run in order and each writes its tables before the next starts:

1. holes - align collars (field-located control points correct the map positions), classify
   the logs and composite the analyses, each with its uncertainty and reliability;
2. geology - a jointly sampled ensemble of geological models weighted by the logs;
3. geophysics - every accepted inversion ensemble member resampled to one voxel grid;
4. surface - indicator kriging of the surface screening geochemistry;
5. targets - realisations of combined belief, persistent target volumes;
6. designs - complete trajectories searched, ranked and assembled into a programme.

The scientific work lives in ``core``; this module resolves the specification, reads the
sources through their adapters, and records what was done.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.logged_holes import (
    ClassRule,
    classify_map_code,
    classify_text,
    favour,
    sample_reliability,
)
from mining_pipeline.core.drilling.positions import (
    HolePosition,
    control_matched_positions,
    position_draws,
)
from mining_pipeline.core.drilling.trajectories import DeviationModel
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = ["execute"]


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def _json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, allow_nan=False, default=str) + "\n", "utf-8")


@dataclass
class Context:
    spec: dict[str, Any]
    spec_dir: Path
    output: Path
    rng: np.random.Generator
    terrain: Any = None
    grid: VoxelGrid | None = None
    ground: np.ndarray | None = None
    notes: list[str] = field(default_factory=list)

    def path(self, value) -> Path:
        candidate = Path(value)
        return candidate if candidate.is_absolute() else (self.spec_dir / candidate).resolve()

    def stage(self, name: str) -> Path:
        folder = self.output / name
        folder.mkdir(parents=True, exist_ok=True)
        return folder


def _rules(items) -> tuple[ClassRule, ...]:
    return tuple(
        ClassRule(
            name=item["name"],
            tokens=tuple(item.get("tokens", ())),
            exclude=tuple(item.get("exclude", ())),
            map_codes=tuple(item.get("map_codes", ())),
        )
        for item in items
    )


def build_grid(ctx: Context) -> None:
    """The common voxel grid: the analysis box, from below the lowest ground to above the highest."""

    import geopandas as gpd

    from mining_pipeline.core.magnetics.bodies import terrain_sampler

    spec = ctx.spec
    epsg = int(spec["epsg"])
    ctx.terrain = terrain_sampler(
        ctx.path(spec["terrain"]), epsg=epsg, fallback_elevation=float("nan")
    )
    grid_spec = spec["grid"]
    area = gpd.read_file(ctx.path(grid_spec["extent"])).to_crs(epsg).geometry.union_all()
    cell = float(grid_spec["cell_m"])
    xmin, ymin, xmax, ymax = area.bounds
    nx, ny = int(math.ceil((xmax - xmin) / cell)), int(math.ceil((ymax - ymin) / cell))
    xs = xmin + (np.arange(nx) + 0.5) * cell
    ys = ymin + (np.arange(ny) + 0.5) * cell
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    ground = np.asarray(ctx.terrain(gx.ravel(), gy.ravel()), dtype=float).reshape(nx, ny)
    if not np.isfinite(ground).all():
        raise ValueError("terrain does not cover the whole analysis grid")
    z_top = float(np.ceil((ground.max() + cell) / cell) * cell)
    z_bottom = float(np.floor((ground.min() - float(grid_spec["depth_m"])) / cell) * cell)
    nz = int(round((z_top - z_bottom) / cell))
    ctx.grid = VoxelGrid(origin=(xmin, ymin, z_bottom), cell=cell, shape=(nx, ny, nz))
    ctx.ground = ground


# --------------------------------------------------------------------------- stage 1: holes


def prepare_holes(ctx: Context) -> dict[str, Any]:
    """Collar alignment, classified logs and composited analyses for every relevant hole."""

    import geopandas as gpd

    from mining_pipeline.core.drilling.drillholes import composites
    from mining_pipeline.core.drilling.register_readers import (
        _read_register,
        hole_number,
        read_collar_sheet,
        read_depth_log,
        sample_depth,
    )
    from mining_pipeline.core.spatial.control_correction import fit_planar_correction

    out = ctx.stage("01_holes")
    spec = ctx.spec["holes"]
    epsg = int(ctx.spec["epsg"])
    rules = _rules(ctx.spec["geology"]["classes"])
    historical = spec["historical"]
    holes_table, lithology, samples = _read_register(ctx.path(historical["register_workbook"]))
    prefix = historical["hole_prefix"]

    map_positions: dict[str, tuple[float, float]] = {}
    map_depths: dict[str, float] = {}
    for source in historical["map_positions"]:
        frame = (
            pd.read_csv(ctx.path(source["path"]))
            if str(source["path"]).casefold().endswith(".csv")
            else gpd.read_file(ctx.path(source["path"]), layer=source.get("layer")).to_crs(epsg)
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
    placemarks = gpd.read_file(
        ctx.path(controls_spec["path"]), layer=controls_spec["layer"]
    ).to_crs(epsg)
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
    assert ctx.grid is not None
    x0, y0, _ = ctx.grid.origin
    x1 = x0 + ctx.grid.shape[0] * ctx.grid.cell
    y1 = y0 + ctx.grid.shape[1] * ctx.grid.cell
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
            ctx.notes.append(f"{hole}: located but no recorded depth; not used")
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
        collars = read_collar_sheet(ctx.path(recent["collar_workbook"]), recent["collar_sheet"])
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
    holes.to_csv(out / "Holes.csv", index=False)
    included = {r["position"].hole_id for r in records}

    # Logged classes: historical lithology plus any recent log.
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
                "text": str(row.description)[:160],
            }
        )
    for record in records:
        recent = record.get("spec")
        if not recent or not recent.get("geology_log"):
            continue
        log = recent["geology_log"]
        table = read_depth_log(ctx.path(log["path"]), log["sheet"])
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
                    "source": "2026 log",
                    "text": words[:160],
                }
            )
    classes = pd.DataFrame(class_rows)
    classes.to_csv(out / "Logged_Classes.csv", index=False)

    # Analyses: historical composites with method and verification reliability.
    analysis = historical["analyses"]
    tiers = analysis["verification_tiers"]
    rows = []
    hist_samples = samples[samples.hole_id.isin(included)].copy()
    for hole, block in hist_samples.groupby("hole_id"):
        order = " ".join(str(v) for v in block.column_order.dropna().unique())
        for element, rule in analysis["elements"].items():
            columns = [c for c in rule["columns"] if c["column"] in block]
            if rule.get("requires_order_token") and not any(
                token in order for token in rule["requires_order_token"]
            ):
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
                        }
                    )
    for record in records:
        recent = record.get("spec")
        if not recent:
            continue
        for path in recent.get("core_pxrf", []):
            from mining_pipeline.core.geochemistry.pxrf_readers import (
                PXRFError,
                read_vanta_export,
            )

            try:
                export = read_vanta_export(ctx.path(path))
            except PXRFError as exc:
                ctx.notes.append(f"{recent['hole_id']} core pXRF {Path(path).name}: {exc}")
                continue
            readings = export.readings
            field_rows = readings[readings.control_kind.isin(["field", "unknown"])]
            depth = field_rows["sample_code"].map(sample_depth)
            belongs = (
                field_rows["sample_code"]
                .astype(str)
                .str.contains(recent["pxrf_id_token"], regex=False)
            )
            keep = field_rows[belongs & depth.notna()].assign(depth_m=depth)
            results = export.results.merge(
                keep[["reading_key", "depth_m", "sample_code"]], on="reading_key"
            )
            for element, rule in recent["pxrf_elements"].items():
                chosen = results[(results.element == element) & ~results.missing.astype(bool)]
                # A reading below detection is a measured low, kept as zero; a missing channel
                # was never measured and is dropped above.
                values = np.where(
                    chosen.censored.astype(bool).to_numpy(),
                    0.0,
                    pd.to_numeric(chosen.concentration_ppm, errors="coerce").to_numpy(float),
                )
                for sample_id, value, sample_at in zip(
                    chosen.sample_code.astype(str),
                    values,
                    chosen.depth_m.to_numpy(float),
                    strict=True,
                ):
                    if not math.isfinite(value):
                        continue
                    rows.append(
                        {
                            "hole_id": recent["hole_id"],
                            "sample_id": sample_id,
                            "from_m": sample_at - recent["pxrf_support_m"] / 2,
                            "to_m": sample_at + recent["pxrf_support_m"] / 2,
                            "element": element,
                            "value": value * float(rule.get("factor", 1.0)),
                            "unit": rule["unit"],
                            "method": "core pXRF screening",
                            "checked": False,
                            "flagged": False,
                            "reliability": float(rule["reliability"]),
                            "source": "2026 core pXRF",
                        }
                    )
    analyses = pd.DataFrame(rows)
    analyses.to_csv(out / "Analyses.csv", index=False)

    length = float(analysis["composite_length_m"])
    composite_rows = []
    for (_hole, element, source), block in analyses[analyses.reliability > 0].groupby(
        ["hole_id", "element", "source"]
    ):
        block = block.sort_values("from_m").drop_duplicates(["from_m", "to_m"])
        table = composites(
            block,
            columns=["value", "reliability"],
            length_m=length,
            minimum_coverage=float(analysis["minimum_coverage"]),
        )
        table = table[table.value.notna()]
        composite_rows.append(table.assign(element=element, source=source))
    composited = pd.concat(composite_rows, ignore_index=True) if composite_rows else pd.DataFrame()
    composited.to_csv(out / "Composites.csv", index=False)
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
        "composites": len(composited),
        "notes": ctx.notes,
    }
    _json(out / "Holes_Summary.json", summary)
    return {
        "records": records,
        "holes": holes,
        "classes": classes,
        "composites": composited,
        "rules": rules,
        "summary": summary,
    }


# --------------------------------------------------------------------------- stage 2: geology


def _map_frame(ctx: Context, extent):
    """The geological map as the model reads it: a code, an age term and a description."""

    import geopandas as gpd
    from shapely.geometry import box

    spec = ctx.spec["geology"]["map"]
    frame = gpd.read_file(ctx.path(spec["path"]), layer=spec["layer"]).to_crs(int(ctx.spec["epsg"]))
    frame = frame[frame.intersects(box(*extent))].copy()
    uncoded = frame[spec["code_column"]].isna()
    if uncoded.any():
        ctx.notes.append(
            f"{int(uncoded.sum())} map polygons carry no unit code and are not modelled"
        )
        frame = frame[~uncoded]
    # A "[?]" legend match stays its own code: those polygons were not confidently assigned to
    # the unit, and folding them in would lend that unit their description.
    codes = frame[spec["code_column"]].astype(str).str.strip()

    def age(code: str) -> str:
        for token, term in spec["age_tokens"]:
            if token in code:
                return term
        return ""

    out = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "code": codes,
            "age_value": [age(code) for code in codes],
            "lithology_description": frame[spec["name_column"]].astype(str),
        },
        geometry=frame.geometry.to_numpy(),
        crs=frame.crs,
    )
    out = out[out.geometry.notna() & ~out.geometry.is_empty]
    # A unit smaller than the model can resolve cannot shape it, and the oldest unit becomes
    # the basement that fills the block's base: a few hectares of outcrop must not do that.
    minimum = float(spec.get("minimum_unit_area_ha", 0.0)) * 1e4
    area = out.geometry.area.groupby(out.code).sum()
    small = sorted(code for code, value in area.items() if value < minimum)
    if small:
        ctx.notes.append(
            "map units below the resolvable area left out of the geological model: "
            + ", ".join(f"{code} ({area[code] / 1e4:.1f} ha)" for code in small)
        )
        out = out[~out.code.isin(small)]
    return out


def _logged_unit_contacts(ctx: Context, holes: dict[str, Any], geology, rules):
    """Contacts between mapped units logged in the holes, on each hole's nominal path.

    A logged class names a family of map units; the contact is given to the unit of that family
    whose outcrop is nearest the contact. Blind-test holes never condition the model.
    """

    import shapely

    from mining_pipeline.core.drilling.logged_holes import class_contacts
    from mining_pipeline.core.drilling.trajectories import desurvey

    spec = ctx.spec["geology"].get("logged_contacts")
    if not spec:
        return None
    blind = set(ctx.spec.get("holdout", {}).get("blind_holes", ()))
    ignore = [i for i, rule in enumerate(rules) if rule.name in spec["ignore_classes"]]
    bodies = geology.dissolve(by="code").geometry
    family: dict[int, list[str]] = {}
    for code in bodies.index:
        family.setdefault(classify_map_code(code, rules), []).append(str(code))
    positions = {r["position"].hole_id: r["position"] for r in holes["records"]}
    rows = []
    for hole_id, block in holes["classes"].groupby("hole_id"):
        position = positions.get(hole_id)
        if position is None or hole_id in blind:
            continue
        found = class_contacts(
            block[["from_m", "to_m", "class_index"]].itertuples(index=False, name=None),
            minimum_interval_m=float(spec["minimum_interval_m"]),
            maximum_gap_m=float(spec["maximum_gap_m"]),
            ignore=ignore,
        )
        if not found:
            continue
        ground = float(np.asarray(ctx.terrain([position.easting], [position.northing]))[0])
        path = desurvey(
            [[position.easting, position.northing, ground]],
            [0.0],
            [[position.azimuth_deg]],
            [[position.dip_deg]],
            [depth for depth, _, _ in found],
        )[0]
        for (depth, upper, lower), (x, y, z) in zip(found, path, strict=True):
            point = shapely.Point(x, y)
            units = [
                min(family.get(c, []), key=lambda code: bodies[code].distance(point), default=None)
                for c in (upper, lower)
            ]
            if None in units or units[0] == units[1]:
                continue
            rows.append(
                {
                    "hole_id": hole_id,
                    "depth_m": depth,
                    "easting": float(x),
                    "northing": float(y),
                    "elevation_m": float(z),
                    "upper": units[0],
                    "lower": units[1],
                    "nugget": float(spec["nugget"]),
                    "basis": f"{hole_id} at {depth:.1f} m: {rules[upper].name} over "
                    f"{rules[lower].name}, given to the nearest mapped units",
                }
            )
    return pd.DataFrame(rows)


class _Historical:
    """The collars and logs the geological model reads to pin its cover."""

    def __init__(self, collars, lithology):
        self.collars = collars
        self.lithology = lithology


def geology_ensemble(ctx: Context, holes: dict[str, Any], *, reuse: bool = False) -> dict[str, Any]:
    """Jointly sampled geological models, their loggable classes and their drill-log weights."""

    import geopandas as gpd
    import pyvista as pv

    from mining_pipeline.core.geology import geological_model as gm
    from mining_pipeline.core.geology.scenario_weighting import (
        OUTSIDE,
        LoggedClasses,
        drill_log_likelihood,
        leave_one_hole_out,
        posterior_weights,
    )

    out = ctx.stage("02_geology")
    spec = ctx.spec["geology"]
    rules = holes["rules"]
    assert ctx.grid is not None
    x0, y0, _ = ctx.grid.origin
    extent = (
        x0,
        y0,
        x0 + ctx.grid.shape[0] * ctx.grid.cell,
        y0 + ctx.grid.shape[1] * ctx.grid.cell,
    )
    settings = gm.ModelSettings(
        **{key: value for key, value in spec["model_settings"].items() if key != "basis"}
    )
    geology = _map_frame(
        ctx, (extent[0] - 2000, extent[1] - 2000, extent[2] + 2000, extent[3] + 2000)
    )
    hole_table = holes["holes"]
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": hole_table.hole_id,
            "label": hole_table.hole_id,
            "easting": hole_table.easting,
            "northing": hole_table.northing,
            "elevation_m": np.asarray(ctx.terrain(hole_table.easting, hole_table.northing)),
        },
        geometry=gpd.points_from_xy(hole_table.easting, hole_table.northing),
        crs=f"EPSG:{ctx.spec['epsg']}",
    )
    logs = holes["classes"].rename(columns={"text": "description"})
    unit_contacts = _logged_unit_contacts(ctx, holes, geology, rules)
    if unit_contacts is not None:
        unit_contacts.to_csv(out / "Geology_Logged_Contacts.csv", index=False)
    model = gm.load_geological_model(out, "Zuun") if reuse else None
    if model is not None:
        # The saved model is reused only if it was conditioned on exactly the contacts its own
        # units can take from today's logs.
        modelled = {unit.code for unit in model.units}
        assignable = (
            0
            if unit_contacts is None or not len(unit_contacts)
            else int(
                (
                    unit_contacts.upper.isin(modelled)
                    & unit_contacts.lower.isin(modelled)
                    & (unit_contacts.upper != unit_contacts.lower)
                ).sum()
            )
        )
        if (
            model.manifest.get("scenario_design", {}).get("samples_requested")
            != settings.scenario_samples
            or model.manifest.get("logged_bedrock_contacts", {}).get("points", 0) != assignable
        ):
            model = None
    if model is None:
        model = gm.build_geological_model(
            geology,
            out,
            data_prefix="Zuun",
            target_epsg=int(ctx.spec["epsg"]),
            extent_xy=extent,
            terrain_of=ctx.terrain,
            historical=_Historical(collars, logs),
            settings=settings,
            vertical_datum="EGM2008 (GEDTM30 v1.1)",
            logged_contacts=unit_contacts,
        )
    if model is None or model.voxels is None:
        raise ValueError("the geological model could not be built from the map")
    grid = pv.read(model.voxels)
    unit_class = np.array([classify_map_code(unit.code, rules) for unit in model.units])
    manifest = model.manifest
    fields = [item["field"] for item in manifest["scenarios"]]
    bounds = grid.bounds
    spacing = float(manifest["resolution"]["cell_m"])
    # The voxel block is stored as an unstructured grid in image order (x fastest), so its
    # shape comes from its bounds; the cell count confirms it.
    dims = np.rint(
        np.array([bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4]]) / spacing
    ).astype(int)
    if int(np.prod(dims)) != grid.n_cells:
        raise ValueError("the geological voxel block is not a regular grid of its stated cell")

    def lookup(points):
        ijk = np.floor((points - np.array([bounds[0], bounds[2], bounds[4]])) / spacing).astype(int)
        inside = ((ijk >= 0) & (ijk < dims)).all(axis=1)
        flat = np.where(inside, (ijk[:, 2] * dims[1] + ijk[:, 1]) * dims[0] + ijk[:, 0], -1)
        return flat

    def classes_of(field_name, flat):
        units = np.asarray(grid.cell_data[field_name])
        above = np.asarray(grid.cell_data["above_ground"]).astype(bool)
        safe = np.maximum(flat, 0)
        index = units[safe].astype(int)
        value = np.where(
            (index >= 0) & (index < len(unit_class)),
            unit_class[np.clip(index, 0, len(unit_class) - 1)],
            OUTSIDE,
        )
        return np.where((flat >= 0) & ~above[safe], value, OUTSIDE)

    # Logged classes sampled every step metres, each at many plausible positions.
    lik = spec["likelihood"]
    step = float(lik["sample_step_m"])
    draws = int(lik["position_draws"])
    positions = {r["position"].hole_id: r for r in holes["records"]}
    sample_holes, sample_classes, sample_points = [], [], []
    for hole_id, block in logs[logs.class_index >= 0].groupby("hole_id"):
        record = positions.get(hole_id)
        if record is None:
            continue
        depths, classes = [], []
        for row in block.itertuples():
            for depth in np.arange(row.from_m + step / 2, row.to_m, step):
                depths.append(depth)
                classes.append(int(row.class_index))
        if not depths:
            continue
        path = position_draws(
            record["position"], np.asarray(depths), terrain=ctx.terrain, draws=draws, rng=ctx.rng
        )
        sample_holes += [hole_id] * len(depths)
        sample_classes += classes
        sample_points.append(path)
    points = np.concatenate(sample_points, axis=1)  # (draws, samples, 3)
    logged = LoggedClasses(
        hole=np.asarray(sample_holes),
        observed=np.asarray(sample_classes),
        length_m=np.full(len(sample_holes), step),
    )
    flat = lookup(points.reshape(-1, 3))
    predicted = np.stack(
        [classes_of(name, flat).reshape(draws, -1) for name in fields]
    )  # (realisations, draws, samples)
    error = {
        hole: float(
            lik["recent_error_rate"]
            if positions[hole]["role"] != "historical"
            else lik["historical_error_rate"]
        )
        for hole in logged.holes
    }
    log_likelihood = drill_log_likelihood(
        predicted,
        logged,
        categories=len(rules),
        error_by_hole=error,
        correlation_length_m=float(lik["correlation_length_m"]),
    )
    fraction = float(lik["minimum_ess_fraction"])
    weights, ess, temperature = posterior_weights(log_likelihood, minimum_ess_fraction=fraction)
    loo = leave_one_hole_out(
        predicted, logged, log_likelihood, categories=len(rules), minimum_ess_fraction=fraction
    )
    conditioned = (
        sorted(set(unit_contacts.hole_id))
        if unit_contacts is not None and len(unit_contacts)
        else []
    )
    if len(loo):
        loo["conditioned"] = loo.hole_id.isin(conditioned)
    independent = loo[~loo.conditioned] if len(loo) else loo
    loo.to_csv(out / "Geology_Leave_One_Hole_Out.csv", index=False)
    # Log weights are used only if they predict held-out holes better than equal weights do.
    # The decision is scored on holes that conditioned nothing and are not blind tests, so
    # neither the conditioning nor the blind test grades its own input.
    blind = set(ctx.spec.get("holdout", {}).get("blind_holes", ()))
    scored = independent[~independent.hole_id.isin(blind)] if len(independent) else independent
    held_out_posterior = float(scored.brier_posterior.mean()) if len(scored) else None
    held_out_prior = float(scored.brier_prior.mean()) if len(scored) else None
    weighting_applied = (
        held_out_posterior is not None
        and held_out_prior is not None
        and held_out_posterior < held_out_prior
    )
    posterior = weights
    if not weighting_applied:
        weights = np.full(len(posterior), 1.0 / len(posterior))
    table = pd.DataFrame(
        [
            {
                "field": item["field"],
                "scenario": item["id"],
                **item.get("parameters", {}),
                "log_likelihood": float(log_likelihood[i].sum()),
                "posterior_weight": float(posterior[i]),
                "weight": float(weights[i]),
            }
            for i, item in enumerate(manifest["scenarios"])
        ]
    )
    table.to_csv(out / "Geology_Scenario_Weights.csv", index=False)

    # Each realisation's classes on the target grid.
    centres = np.column_stack(
        [axis.ravel() for axis in np.meshgrid(*ctx.grid.centres(), indexing="ij")]
    )
    target_flat = lookup(centres)
    target_classes = np.stack([classes_of(name, target_flat).astype(np.int8) for name in fields])
    np.savez_compressed(
        out / "Geology_Classes.npz",
        classes=target_classes,
        weights=weights,
        log_likelihood=log_likelihood,
        holes=np.asarray(logged.holes),
        weighting_applied=np.asarray(weighting_applied),
    )
    summary = {
        "realisations": len(fields),
        "effective_sample_size": ess if weighting_applied else float(len(fields)),
        "likelihood_temperature": temperature,
        "log_weighting_applied": weighting_applied,
        "held_out_brier_weighted": held_out_posterior,
        "held_out_brier_equal": held_out_prior,
        "weighting_basis": "log weights kept only if their held-out Brier score beats equal "
        "weights on holes that neither conditioned the models nor are blind tests",
        "class_names": [rule.name for rule in rules],
        "logged_samples": len(sample_holes),
        "holes": logged.holes,
        "mean_brier_skill": float(loo.brier_skill.mean()) if len(loo) else None,
        # A hole whose logged contacts shaped the models is not held out by reweighting alone;
        # only the holes that conditioned nothing give an independent score.
        "conditioned_holes": conditioned,
        "mean_brier_skill_independent": float(independent.brier_skill.mean())
        if len(independent)
        else None,
        "unit_classes": {
            unit.code: (rules[c].name if c >= 0 else "unclassified")
            for unit, c in zip(model.units, unit_class, strict=True)
        },
        "model_manifest": str(model.voxels),
    }
    _json(out / "Geology_Summary.json", summary)
    return {
        "classes": target_classes,
        "weights": weights,
        "log_likelihood": log_likelihood,
        "weighting_applied": weighting_applied,
        "holes": list(logged.holes),
        "fields": fields,
        "summary": summary,
        "table": table,
    }


# --------------------------------------------------------------------------- stage 3: geophysics


def _cell_centres(grid: VoxelGrid) -> np.ndarray:
    return np.column_stack([axis.ravel() for axis in np.meshgrid(*grid.centres(), indexing="ij")])


def _within_line_ranks(values, supported):
    """Each value's rank among the supported values of its own line, in (0, 1]."""

    from scipy.stats import rankdata

    out = np.full(len(values), np.nan)
    ok = supported & np.isfinite(values)
    if ok.any():
        out[ok] = rankdata(values[ok]) / ok.sum()
    return out


def ip_section_members(ctx: Context) -> dict[str, Any]:
    """Every accepted 2.5-D section member, lifted onto the grid beside its own line only.

    A section says nothing about ground away from its line, so cells farther than the declared
    lateral distance stay unsupported. Chargeability is replaced by its rank within the line and
    member: lines whose instruments state no chargeability unit, or whose levels differ, are then
    compared on where a cell stands in its own line, not on absolute numbers.
    """

    import glob

    from scipy.spatial import KDTree
    from shapely import distance as shapely_distance
    from shapely import points as shapely_points
    from shapely.geometry import LineString

    from mining_pipeline.core.interpretation.target_sources import GridMember

    spec = ctx.spec["geophysics"]["ip"]
    assert ctx.grid is not None
    centres = _cell_centres(ctx.grid)
    below = (centres[:, 2] < _ground_of_cells(ctx)).ravel()
    lateral_limit = float(spec["lateral_support_m"])
    doi_limit = float(spec["doi_threshold"])
    per_line: list[tuple[np.ndarray, np.ndarray, list[np.ndarray], np.ndarray]] = []
    lines_used = []
    for pattern in spec["section_models"]:
        for path in sorted(glob.glob(str(ctx.path(pattern)))):
            model = pd.read_parquet(path)
            line_id = str(model.line_id.iloc[0])
            meta = json.loads(
                Path(path.replace("_Model_v01.parquet", "_Metadata_v01.json")).read_text("utf-8")
            )
            fit = {quantity: meta[quantity]["status"] for quantity in ("dc", "ip")}
            accepted_members = [
                item
                for item in meta.get("sensitivity_ensemble", {}).get("members", [])
                if item.get("accepted") and item.get("member_field_suffix")
            ]
            # A line whose base model misses its target under the assumed error can still be
            # fitted by members with a larger error scale: that says the assumed error was too
            # small, not that the line carries no information. Only accepted members are used.
            if not accepted_members:
                ctx.notes.append(f"IP {line_id}: no ensemble member reached its fit; not used")
                continue
            if any(status != "FIT_TARGET_REACHED" for status in fit.values()):
                ctx.notes.append(
                    f"IP {line_id}: base fit {fit}; {len(accepted_members)} accepted members used"
                )
            line = LineString(model.sort_values("along_m")[["easting", "northing"]].to_numpy())
            near = shapely_distance(line, shapely_points(centres[:, 0], centres[:, 1])) <= (
                lateral_limit
            )
            near &= below
            tree = KDTree(model[["easting", "northing", "elevation_m"]].to_numpy(float))
            gap, nearest = tree.query(centres[near])
            # A cell farther from every section cell than one section cell width is outside the
            # section's own extent (below its depth or past its ends), not merely beside the line.
            inside = (
                gap <= np.maximum(model.cell_m.to_numpy(float)[nearest], 1.0) * 1.5 + lateral_limit
            )
            section_ok = (
                model.in_core.astype(bool).to_numpy()
                & (model.doi_ip_index.to_numpy(float) <= doi_limit)
                & (model.doi_dc_index.to_numpy(float) <= doi_limit)
            )
            ranks = [
                _within_line_ranks(
                    model[f"chargeability_mv_v_{item['member_field_suffix']}"].to_numpy(float),
                    section_ok,
                )
                for item in accepted_members
            ]
            cells = np.flatnonzero(near)[inside]
            picked = nearest[inside]
            per_line.append((cells, picked, ranks, section_ok))
            lines_used.append({"line_id": line_id, "members": len(ranks), "fit": fit})
    # Lines are independent inversions, so an option pairs one accepted member of every line;
    # a line with fewer accepted members cycles through them rather than dropping out.
    options = max((len(ranks) for _, _, ranks, _ in per_line), default=0)
    grid_members = []
    for number in range(options):
        value = np.full(ctx.grid.count, np.nan)
        support = np.zeros(ctx.grid.count, dtype=bool)
        for cells, picked, ranks, section_ok in per_line:
            chosen = ranks[number % len(ranks)]
            value[cells] = chosen[picked]
            support[cells] = section_ok[picked] & np.isfinite(chosen[picked])
        grid_members.append(GridMember(f"ip-option-{number + 1:02d}", value, support))
    return {"members": grid_members, "lines": lines_used}


def _ground_of_cells(ctx: Context) -> np.ndarray:
    assert ctx.grid is not None and ctx.ground is not None
    nz = ctx.grid.shape[2]
    return np.repeat(ctx.ground.reshape(-1, 1), nz, axis=1).ravel()


def magnetic_members(ctx: Context) -> dict[str, Any]:
    """Every accepted magnetic ensemble member resampled onto the grid with its support.

    A cell is supported where it lies inside the inversion's core, below ground, above the
    stated depth limit, inside the scalar depth-of-investigation threshold and above the
    sensitivity floor. The scalar DOI is applied to the vector models too: no vector DOI exists,
    and the scalar one is the only measure of reference-model dependence the run provides.
    """

    import glob

    import pyvista as pv

    from mining_pipeline.core.interpretation.target_sources import GridMember

    spec = ctx.spec["geophysics"]["magnetics"]
    assert ctx.grid is not None
    centres = _cell_centres(ctx.grid)
    ground = _ground_of_cells(ctx)
    depth = ground - centres[:, 2]
    merged: dict[tuple[str, str], tuple[np.ndarray, np.ndarray]] = {}
    scopes = []
    for item in spec["models"]:
        for path in sorted(glob.glob(str(ctx.path(item["pattern"])))):
            mesh = pv.read(path)
            if item["quantity"] not in mesh.cell_data:
                continue
            index = np.asarray(mesh.find_containing_cell(centres)).reshape(-1)
            inside = index >= 0
            safe = np.maximum(index, 0)
            support = inside & (depth > 0) & (depth <= float(spec["maximum_depth_m"]))
            doi_mesh = mesh
            if item.get("doi_from_replace"):
                old, new = item["doi_from_replace"]
                doi_path = Path(path.replace(old, new))
                doi_mesh = pv.read(doi_path) if doi_path.is_file() else mesh
            if "doi_index" in doi_mesh.cell_data:
                doi = np.asarray(doi_mesh.cell_data["doi_index"], dtype=float)
                support &= np.where(inside, doi[safe] <= float(spec["doi_threshold"]), False)
            sensitivity_field = item.get("sensitivity_field")
            if sensitivity_field and sensitivity_field in mesh.cell_data:
                sensitivity = np.asarray(mesh.cell_data[sensitivity_field], dtype=float)
                floor = np.nanpercentile(sensitivity, float(spec["sensitivity_percentile"]))
                support &= np.where(inside, sensitivity[safe] >= floor, False)
            # A block whose ensemble kept no member still has its base model: one reading, not
            # none.
            fields = sorted(
                name for name in mesh.cell_data if name.startswith(f"{item['quantity']}_member_")
            ) or [item["quantity"]]
            for name in fields:
                values = np.where(
                    inside, np.asarray(mesh.cell_data[name], dtype=float)[safe], np.nan
                )
                ok = support & np.isfinite(values)
                # One realisation uses member n of every block, so blocks are merged per member;
                # where blocks overlap, the first block listed keeps its cells.
                value, kept = merged.setdefault(
                    (item["kind"], name),
                    (np.full(ctx.grid.count, np.nan), np.zeros(ctx.grid.count, dtype=bool)),
                )
                fresh = ok & ~kept
                value[fresh] = values[fresh]
                kept |= fresh
            scopes.append(
                {
                    "path": path,
                    "kind": item["kind"],
                    "members": len(fields),
                    "supported_cells": int(support.sum()),
                }
            )
    out: dict[str, list] = {"scalar": [], "mvi": []}
    for (kind, name), (value, kept) in sorted(merged.items()):
        out[kind].append(GridMember(f"{kind}:{name}", value, kept))
    return {"members": out, "scopes": scopes}


# --------------------------------------------------------------------------- stage 4: surface


def surface_geochemistry(ctx: Context) -> dict[str, Any]:
    """Indicator kriging of surface screening: the chance each column's soil exceeds the fence.

    Repeat readings set the measurement precision (Thompson-Howarth); its misclassification
    variance at the fence is the floor of the indicator nugget, so the interpolation cannot claim
    the screening is more repeatable than its own repeats. Columns the variogram says the data
    do not reach stay unsupported.
    """

    from mining_pipeline.core.geochemistry import geochem
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import load_spec
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import (
        certificates,
        read_population,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import (
        aggregate_samples,
        quality_tables,
    )
    from mining_pipeline.core.geochemistry.qc_controls import repeat_precision
    from mining_pipeline.core.geostatistics import (
        censored_indicator,
        cross_validate,
        experimental_variogram,
        fit_variogram,
        krige,
    )

    out = ctx.stage("04_surface")
    spec = ctx.spec["surface"]
    campaign = load_spec(ctx.path(spec["pxrf_spec"]), input_root=ctx.path(spec["input_root"]))
    population = next(p for p in campaign.populations if p.id == spec["population"])
    readings = read_population(campaign, population)
    samples = aggregate_samples(readings, campaign.elements)
    _, crm_table, blank_table, duplicate_table, insertion_table = quality_tables(
        readings, campaign, certificates(campaign)
    )
    for name, table in (
        ("CRM", crm_table),
        ("Blanks", blank_table),
        ("Duplicates", duplicate_table),
        ("Insertion", insertion_table),
    ):
        table.to_csv(out / f"Surface_QC_{name}.csv", index=False)
    samples.to_csv(out / "Surface_Samples.csv", index=False)
    assert ctx.grid is not None
    xs, ys, _ = ctx.grid.centres()
    columns = np.column_stack([a.ravel() for a in np.meshgrid(xs, ys, indexing="ij")])
    results = {}
    reports = {}
    for element in spec["elements"]:
        values = pd.to_numeric(samples[f"{element}_ppm"], errors="coerce")
        censored = samples[f"{element}_raw"].astype(str).eq("<LOD").to_numpy()
        limits = pd.to_numeric(samples[f"{element}_detection_limit_ppm"], errors="coerce")
        detected = values.dropna()
        fence, reason = geochem.background_fence(detected)
        if fence is None or len(detected) < int(spec["minimum_detections"]):
            reports[element] = {"status": "unsupported", "reason": reason or "too few detections"}
            continue
        # Precision from field duplicates (resampled beside the original, so they carry the
        # sampling scatter too) and from stations read twice: the first two readings of each.
        tidy = readings.primary.results[readings.primary.results.element == element]
        keyed = readings.primary.readings[["reading_key", "canonical_sample_id"]]
        tidy = tidy.merge(keyed, on="reading_key")
        tidy = tidy[~tidy.censored & ~tidy.missing & tidy.concentration_ppm.notna()]
        repeats = (
            tidy.groupby("canonical_sample_id")["concentration_ppm"]
            .apply(lambda s: s.to_numpy()[:2] if len(s) >= 2 else None)
            .dropna()
        )
        duplicates = duplicate_table[duplicate_table.element == element][
            ["original_ppm", "duplicate_ppm"]
        ].dropna()
        frame = pd.DataFrame(
            {
                "first": [p[0] for p in repeats] + duplicates.original_ppm.tolist(),
                "second": [p[1] for p in repeats] + duplicates.duplicate_ppm.tolist(),
            }
        )
        frame.attrs["element"] = element
        precision = repeat_precision(frame, pairs_per_bin=int(spec["pairs_per_bin"]))
        precision_pairs = len(frame)
        indicator = censored_indicator(
            values.to_numpy(float),
            fence,
            detection_limits=limits.to_numpy(float),
            censored=censored,
        )
        keep = np.isfinite(indicator)
        xy = samples.loc[keep, ["easting", "northing"]].to_numpy(float)
        z = indicator[keep]
        noise = 0.0
        if precision is not None:
            flips = precision.misclassification(values[keep].fillna(0.0).to_numpy(float), fence)
            noise = float(np.mean(flips * (1.0 - flips)))
        experimental = experimental_variogram(
            xy, z, lag_m=float(spec["lag_m"]), max_distance_m=float(spec["max_distance_m"])
        )
        model = fit_variogram(experimental, kind=spec["variogram"], nugget_floor=noise)
        estimate = krige(xy, z, columns, model)
        probability = np.clip(estimate.estimate, 0.0, 1.0)
        supported = estimate.relative_variance < float(spec["support_relative_variance"])
        cv = cross_validate(xy, z, model)
        cv.to_csv(out / f"Surface_{element}_Indicator_CV.csv", index=False)
        experimental.to_csv(out / f"Surface_{element}_Variogram.csv", index=False)
        results[element] = {
            "probability": probability.reshape(ctx.grid.shape[:2]),
            "supported": supported.reshape(ctx.grid.shape[:2]),
        }
        reports[element] = {
            "status": "estimated",
            "fence_ppm": fence,
            "fence_basis": reason,
            "samples": int(keep.sum()),
            "above_fence": int(z.sum()),
            "variogram": {
                "kind": model.kind,
                "nugget": model.nugget,
                "sill": model.sill,
                "range_m": model.range_m,
                "nugget_floor_from_precision": noise,
            },
            "precision": {"pairs_available": precision_pairs, "status": "too few pairs"}
            if precision is None
            else {"s0_ppm": precision.s0_ppm, "k": precision.k, "pairs": precision.pairs},
            "loo_brier": float(np.mean((np.clip(cv.predicted, 0, 1) - cv.observed) ** 2)),
            "loo_brier_climatology": float(np.mean((z.mean() - z) ** 2)),
            "supported_columns_fraction": float(supported.mean()),
        }
    arrays = {f"{k}_probability": v["probability"] for k, v in results.items()}
    arrays.update({f"{k}_supported": v["supported"] for k, v in results.items()})
    np.savez_compressed(out / "Surface_Indicators.npz", **arrays)  # ty: ignore[invalid-argument-type]
    _json(out / "Surface_Summary.json", reports)
    return {"results": results, "summary": reports}


# --------------------------------------------------------------------------- stage 5: targets


def _merged_source(name, parts):
    """One source from several groups of options, each group given a share of the prior."""

    from mining_pipeline.core.interpretation.target_model import SourceModel

    options, weights, labels, groups = [], [], [], []
    for source, share, group in parts:
        options.extend(source.options)
        weights.extend(np.asarray(source.option_weights) * share)
        labels.extend(source.option_labels)
        groups.extend([group] * len(source.options))
    return SourceModel(name, options, np.asarray(weights), labels, option_groups=groups)


def _downhole_cells(ctx: Context, holes: dict[str, Any], table, draws: int):
    """Cell indices of every composite's position draws: (composites, draws)."""

    from mining_pipeline.core.interpretation.target_model import grid_cell_index

    assert ctx.grid is not None
    grid = ctx.grid

    def lookup(points):
        return grid_cell_index(grid, points)

    positions = {r["position"].hole_id: r["position"] for r in holes["records"]}
    cells = np.full((len(table), draws), -1, dtype=np.int64)
    for hole, block in table.groupby("hole_id"):
        if hole not in positions:
            continue
        depths = ((block.from_m + block.to_m) / 2).to_numpy(float)
        path = position_draws(
            positions[hole], depths, terrain=ctx.terrain, draws=draws, rng=ctx.rng
        )
        flat = lookup(path.transpose(1, 0, 2).reshape(-1, 3)).reshape(len(depths), draws)
        cells[block.index.to_numpy()] = flat
    return cells


def downhole_favour(table, elements: dict[str, Any]):
    """Per composited interval: the strongest favour among its target metals and its reliability."""

    rows = []
    for (hole, start, end), block in table.groupby(["hole_id", "from_m", "to_m"]):
        best, reliability = -1.0, 0.0
        for row in block.itertuples():
            rule = elements.get(row.element)
            if rule is None:
                continue
            value = float(favour([row.value], rule["threshold"], rule["width_log10"])[0])
            if np.isfinite(value) and value > best:
                best, reliability = value, float(row.reliability)
        if best >= 0:
            rows.append(
                {
                    "hole_id": hole,
                    "from_m": start,
                    "to_m": end,
                    "favour": best,
                    "reliability": reliability,
                }
            )
    return pd.DataFrame(rows)


def target_model(
    ctx: Context,
    holes: dict[str, Any],
    geology: dict[str, Any],
    geophysics: dict[str, Any],
    surface: dict[str, Any],
    *,
    exclude_holes=(),
    label: str = "",
    realisations: int | None = None,
    write: bool = True,
):
    """Realisations of combined belief and the persistent target volumes they define."""

    from mining_pipeline.core.interpretation.target_model import build_realisations, target_regions
    from mining_pipeline.core.interpretation.target_sources import (
        depth_below_ground,
        downhole_source,
        geophysical_source,
        halo_values,
        host_rock_source,
        surface_source,
    )

    out = ctx.stage(f"05_targets{label}") if write else ctx.output
    spec = ctx.spec["targets"]
    sources_spec = spec["sources"]
    assert ctx.grid is not None
    grid = ctx.grid
    assert ctx.ground is not None
    depth = depth_below_ground(grid, ctx.ground)
    below = depth > 0
    rules = holes["rules"]
    host = [i for i, rule in enumerate(rules) if rule.name in ctx.spec["geology"]["host_classes"]]
    geo_spec = sources_spec["geology"]
    labels = [f"geology-{i:03d}" for i in range(len(geology["weights"]))]
    geology_source = host_rock_source(
        "geology",
        geology["classes"],
        geology["weights"],
        labels,
        grid,
        host_classes=host,
        supported=below & (geology["classes"][0] >= 0),
        contact_distance_m=float(ctx.spec["geology"]["host_contact_distance_m"]),
        reliability=float(geo_spec["reliability"]),
        absence_reliability=float(geo_spec["absence_reliability"]),
        groups=labels,
    )
    sources = []
    ip_spec = sources_spec["ip"]
    if geophysics["ip"]["members"]:
        sources.append(
            geophysical_source(
                "ip",
                geophysics["ip"]["members"],
                threshold_percentiles=ip_spec["threshold_percentiles"],
                reliability=float(ip_spec["reliability"]),
                width_fraction=float(ip_spec["width_fraction"]),
            )
        )
    mag_spec = sources_spec["magnetics"]
    magnetic_members = [
        m for kind in ("scalar", "mvi") for m in geophysics["magnetics"]["members"][kind]
    ]
    if magnetic_members:
        direct = geophysical_source(
            "magnetics",
            magnetic_members,
            threshold_percentiles=mag_spec["threshold_percentiles"],
            reliability=float(mag_spec["reliability"]),
            width_fraction=float(mag_spec["width_fraction"]),
        )
        halo_spec = mag_spec["halo"]
        halos = [
            halo_values(
                member,
                grid,
                high_percentile=float(halo_spec["high_percentile"]),
                low_percentile=float(halo_spec["low_percentile"]),
                distance_m=float(halo_spec["distance_m"]),
            )
            for member in magnetic_members
        ]
        halo = geophysical_source(
            "magnetics",
            halos,
            threshold_percentiles=[50.0],
            reliability=float(mag_spec["reliability"]),
            width_fraction=1.0,
        )
        sources.append(
            _merged_source(
                "magnetics",
                [
                    (
                        direct,
                        float(mag_spec["hypothesis_prior"]["direct"]),
                        "magnetite-bearing core",
                    ),
                    (
                        halo,
                        float(mag_spec["hypothesis_prior"]["halo"]),
                        "magnetite-destructive halo",
                    ),
                ],
            )
        )
    surface_spec = sources_spec["surface"]
    for element, result in surface["results"].items():
        sources.append(
            surface_source(
                f"surface_{element}",
                grid,
                depth=depth,
                probability=result["probability"],
                supported=result["supported"],
                reliability=float(surface_spec["reliability"]),
                decay_lengths_m=surface_spec["decay_lengths_m"],
            )
        )
    downhole_spec = sources_spec["downhole"]
    composites_table = holes["composites"]
    composites_table = composites_table[~composites_table.hole_id.isin(exclude_holes)]
    for name, source_names in downhole_spec["groups"].items():
        chosen = composites_table[composites_table.source.isin(source_names)]
        intervals = downhole_favour(chosen, downhole_spec["elements"]).reset_index(drop=True)
        if not len(intervals):
            continue
        cells = _downhole_cells(ctx, holes, intervals, int(downhole_spec["position_draws"]))
        sources.append(
            downhole_source(
                name,
                grid,
                cell_draws=cells,
                favour=intervals.favour.to_numpy(float),
                reliability=intervals.reliability.to_numpy(float),
                continuity_m=[float(v) for v in downhole_spec.get("continuity_m", [0.0])],
            )
        )
        if write:
            intervals.to_csv(out / f"Downhole_{name}.csv", index=False)
    model = build_realisations(
        grid,
        below_ground=below,
        geology=geology_source,
        classes=geology["classes"],
        class_names=[rule.name for rule in rules],
        sources=sources,
        count=int(realisations or spec["realisations"]),
        belief_threshold=float(spec["belief_threshold"]),
        rng=ctx.rng,
    )
    regions, table = target_regions(
        model,
        persistence_threshold=float(spec["persistence_threshold"]),
        minimum_cells=int(spec["minimum_cells"]),
    )
    if not write:
        return {"model": model, "regions": regions, "table": table, "summary": {}}
    table.to_csv(out / "Target_Regions.csv", index=False)
    np.savez_compressed(
        out / "Target_Model.npz",
        persistence=model.persistence.astype(np.float32),
        belief=model.belief_mean.astype(np.float32),
        plausibility=model.plausibility_mean.astype(np.float32),
        conflict=model.conflict_mean.astype(np.float32),
        origin=np.asarray(grid.origin),
        cell=grid.cell,
        shape=np.asarray(grid.shape),
    )
    sensitivity = []
    for threshold in spec.get("persistence_sensitivity", []):
        _, alt = target_regions(
            model, persistence_threshold=float(threshold), minimum_cells=int(spec["minimum_cells"])
        )
        sensitivity.append(
            {
                "persistence_threshold": threshold,
                "regions": len(alt),
                "cells": int(alt.cells.sum()) if len(alt) else 0,
            }
        )
    summary = {
        "realisations": model.count,
        "sources": [s.name for s in [geology_source, *sources]],
        "regions": len(regions),
        "region_table": table.to_dict("records"),
        "persistence_sensitivity": sensitivity,
        "interpretation_groups": len(model.group_names),
        "basis": "Persistence is the share of the stated plausible realisations in which a cell's combined belief reaches the threshold; it is not a probability of mineralisation.",
    }
    _json(out / "Target_Summary.json", summary)
    return {"model": model, "regions": regions, "table": table, "summary": summary}


# --------------------------------------------------------------------------- stage 6: designs


def design_programme(
    ctx: Context, holes: dict[str, Any], targets: dict[str, Any], *, label: str = ""
):
    """Complete trajectories searched per target region, ranked, and assembled into a programme."""

    import geopandas as gpd

    from mining_pipeline.core.drilling.contracts import Rig, TrajectorySearch
    from mining_pipeline.core.drilling.planning import (
        deviation_intervals,
        rank_designs,
        search_region,
        select_programme,
    )

    out = ctx.stage(f"06_designs{label}")
    epsg = int(ctx.spec["epsg"])
    spec = ctx.spec["designs"]
    search = TrajectorySearch(**{k: v for k, v in spec["search"].items() if k != "basis"})
    equipment = json.loads(ctx.path(ctx.spec["equipment"]).read_text(encoding="utf-8"))
    rigs = [Rig(**item) for item in equipment["rigs"]]
    licence = gpd.read_file(ctx.path(ctx.spec["boundary"])).to_crs(epsg).geometry.union_all()
    area = gpd.read_file(ctx.path(ctx.spec["grid"]["extent"])).to_crs(epsg).geometry.union_all()
    boundary = licence.intersection(area)
    existing = []
    for record in holes["records"]:
        position = record["position"]
        depths = np.arange(0.0, position.length_m + 5.0, 5.0)
        path = position_draws(position, depths, terrain=ctx.terrain, draws=1, rng=ctx.rng)[0]
        existing.append(path)
    for planned in spec.get("context_holes", []):
        hole = HolePosition(
            planned["hole_id"],
            planned["easting"],
            planned["northing"],
            0.0,
            0.0,
            0.0,
            planned["azimuth_deg"],
            planned["dip_deg"],
            planned["length_m"],
            None,
            planned["basis"],
        )
        depths = np.arange(0.0, hole.length_m + 5.0, 5.0)
        existing.append(position_draws(hole, depths, terrain=ctx.terrain, draws=1, rng=ctx.rng)[0])
    existing_points = np.concatenate(existing) if existing else None
    model = targets["model"]
    all_designs, all_outcomes = [], {}
    # Ground within a few tens of metres of surface is tested by trenching, not drilling; a
    # region with nothing below that depth is reported as a trench target and not drilled.
    depth = _ground_of_cells(ctx) - _cell_centres(model.grid)[:, 2]
    minimum_depth = float(spec["minimum_target_depth_m"])
    trench_targets = []
    drill_regions = []
    for region in targets["regions"][: int(spec["maximum_regions"])]:
        deep = region["cells"][depth[region["cells"]] >= minimum_depth]
        if len(deep) < int(ctx.spec["targets"]["minimum_cells"]):
            trench_targets.append(region["region_id"])
            continue
        drill_regions.append(dict(region, cells=deep))
    for region in drill_regions:
        designs, outcomes = search_region(
            model,
            region,
            terrain=ctx.terrain,
            boundary=boundary,
            rigs=rigs,
            search=search,
            existing=existing_points,
            rng=ctx.rng,
        )
        if len(designs):
            ranked = rank_designs(designs, search).head(int(spec["designs_per_region"]))
            all_designs.append(ranked)
            all_outcomes.update({k: outcomes[k] for k in ranked.design_id})
    if not all_designs:
        _json(out / "Designs_Summary.json", {"designs": 0, "notes": ctx.notes})
        return {"programme": pd.DataFrame(), "designs": pd.DataFrame()}
    pooled = rank_designs(pd.concat(all_designs, ignore_index=True), search)
    pooled.to_csv(out / "Design_Options.csv", index=False)
    programme = select_programme(pooled, all_outcomes, model, search, rng=ctx.rng)
    region_cells = {r["region_id"]: r["cells"] for r in drill_regions}
    rows, logs = [], []
    for row in programme.to_dict("records"):
        mask = np.zeros(model.grid.count, dtype=bool)
        mask[region_cells[row["region_id"]]] = True
        row.update(deviation_intervals(model, row, mask, search, rng=ctx.rng))
        rows.append(row)
        outcome = all_outcomes[row["design_id"]]
        classes = outcome // 2
        flags = outcome % 2
        for b in range(outcome.shape[1]):
            entry = {
                "drill_hole_id": row["drill_hole_id"],
                "from_m": b * search.bin_m,
                "to_m": (b + 1) * search.bin_m,
                "target_fraction": float(model.weights @ flags[:, b]),
            }
            for c, name in enumerate([*model.class_names, "outside model"]):
                entry[f"class_{name}"] = float(model.weights @ (classes[:, b] == c))
            logs.append(entry)
    programme = pd.DataFrame(rows)
    programme.to_csv(out / "Drill_Programme.csv", index=False)
    pd.DataFrame(logs).to_csv(out / "Predicted_Logs.csv", index=False)
    _json(
        out / "Designs_Summary.json",
        {
            "designs_evaluated": int(len(pooled)),
            "programme_holes": int(len(programme)),
            "trench_targets": trench_targets,
            "minimum_target_depth_m": minimum_depth,
            "search": spec["search"],
            "basis": "Hit fraction and interval quantiles are over the weighted plausible realisations and the declared drilling deviation; information gain is the mutual information between the logged outcome and the competing interpretations. None is a probability of discovery.",
            "notes": ctx.notes,
        },
    )
    return {"programme": programme, "designs": pooled, "outcomes": all_outcomes}


# --------------------------------------------------------------------------- stage 7: hold-out


def _path_cells(ctx: Context, position: HolePosition, depths, draws: int):
    from mining_pipeline.core.interpretation.target_model import grid_cell_index

    assert ctx.grid is not None
    paths = position_draws(position, depths, terrain=ctx.terrain, draws=draws, rng=ctx.rng)
    return grid_cell_index(ctx.grid, paths.reshape(-1, 3)).reshape(draws, len(depths))


def blind_hole_test(ctx, holes, geology, geophysics, surface, *, hole_id: str):
    """Predict a drilled hole from everything except that hole, freeze it, then score it.

    The hole's log leaves the geology weights and its analyses leave the downhole evidence.
    The forecast along its recorded collar and nominal path - class and target in each bin -
    is written before the comparison is made, so the comparison cannot shape it.
    """

    from mining_pipeline.core.drilling.validation import brier_score, interval_iou, log_score
    from mining_pipeline.core.geology.scenario_weighting import posterior_weights

    out = ctx.stage("07_holdout")
    spec = ctx.spec["holdout"]
    record = next(r for r in holes["records"] if r["position"].hole_id == hole_id)
    position = record["position"]
    weights = geology["weights"]
    if (
        geology.get("weighting_applied", True)
        and geology.get("log_likelihood") is not None
        and hole_id in geology["holes"]
    ):
        weights, _, _ = posterior_weights(
            geology["log_likelihood"],
            exclude=geology["holes"].index(hole_id),
            minimum_ess_fraction=float(ctx.spec["geology"]["likelihood"]["minimum_ess_fraction"]),
        )
    blind = target_model(
        ctx,
        holes,
        dict(geology, weights=weights),
        geophysics,
        surface,
        exclude_holes=(hole_id,),
        label=f"_blind_{hole_id}",
        realisations=int(spec["realisations"]),
    )
    model = blind["model"]
    step = float(spec["bin_m"])
    edges = np.arange(0.0, position.length_m + step, step)
    centres = (edges[:-1] + edges[1:]) / 2
    cells = _path_cells(ctx, position, centres, int(spec["position_draws"]))
    rules = holes["rules"]
    forecast_rows = []
    for b in range(len(centres)):
        column = cells[:, b]
        inside = column >= 0
        safe = np.where(inside, column, 0)
        target = model.target[:, safe].mean(axis=1) * inside.mean()
        classes = model.classes[:, safe][model.geology_index]
        entry = {
            "hole_id": hole_id,
            "from_m": edges[b],
            "to_m": edges[b + 1],
            "target_fraction": float(model.weights @ target),
        }
        for c, rule in enumerate(rules):
            entry[f"class_{rule.name}"] = float(model.weights @ (classes == c).mean(axis=1))
        forecast_rows.append(entry)
    forecast = pd.DataFrame(forecast_rows)
    forecast.to_csv(out / f"Model_Prognosis_{hole_id}.csv", index=False)

    # Only now the hole's own record: logged class and screened target per bin.
    logged = holes["classes"]
    logged = logged[(logged.hole_id == hole_id) & (logged.class_index >= 0)]
    observed_class = np.full(len(centres), -1)
    for row in logged.itertuples():
        observed_class[(centres >= row.from_m) & (centres < row.to_m)] = int(row.class_index)
    composites_table = holes["composites"]
    analyses = downhole_favour(
        composites_table[composites_table.hole_id == hole_id],
        ctx.spec["targets"]["sources"]["downhole"]["elements"],
    )
    observed_target = np.full(len(centres), np.nan)
    for row in analyses.itertuples():
        hit = (centres >= row.from_m - step / 2) & (centres < row.to_m + step / 2)
        observed_target[hit] = np.fmax(observed_target[hit], float(row.favour >= 0.5))
    class_columns = [f"class_{rule.name}" for rule in rules]
    known = observed_class >= 0
    probabilities = forecast[class_columns].to_numpy(float)
    probabilities = probabilities / np.maximum(probabilities.sum(axis=1, keepdims=True), 1e-12)
    prior = np.full(len(rules), 1.0 / len(rules))
    scores: dict[str, Any] = {"hole_id": hole_id, "bins": int(len(centres))}
    if known.any():
        scores["class_brier"] = brier_score(probabilities[known], observed_class[known])
        scores["class_brier_uniform"] = brier_score(
            np.tile(prior, (int(known.sum()), 1)), observed_class[known]
        )
        scores["class_log_score"] = log_score(probabilities[known], observed_class[known])
    measured = np.isfinite(observed_target)
    if measured.any():
        predicted = forecast.target_fraction.to_numpy(float)
        truth = observed_target[measured]
        scores["target_brier"] = float(np.mean((predicted[measured] - truth) ** 2))
        scores["target_brier_climatology"] = float(np.mean((truth.mean() - truth) ** 2))

        def spans(flags):
            runs, start = [], None
            for b, flag in enumerate(flags):
                if flag and start is None:
                    start = b
                if not flag and start is not None:
                    runs.append((edges[start], edges[b]))
                    start = None
            if start is not None:
                runs.append((edges[start], edges[len(flags)]))
            return runs

        scores["target_interval_iou"] = interval_iou(
            spans((predicted >= 0.5) & measured), spans(observed_target == 1)
        )
        scores["measured_bins"] = int(measured.sum())
        scores["observed_target_bins"] = int(np.nansum(observed_target))
    _json(out / f"Blind_Test_{hole_id}.json", scores)
    return scores


def historical_holdout(ctx, holes, geology, geophysics, surface):
    """Leave each historical hole's analyses out and ask whether the rest ranks them.

    For every withheld composite the mean combined belief at its cells is the score and
    whether its favour reaches one half is the label; the pooled ROC-AUC says whether the other
    evidence puts mineralised intervals above barren ones. With a dozen holes this is an
    indicative check, not a calibration.
    """

    from mining_pipeline.core.drilling.validation import roc_auc

    out = ctx.stage("07_holdout")
    spec = ctx.spec["holdout"]
    composites_table = holes["composites"]
    historical = composites_table[composites_table.source == "historical analysis"]
    rows = []
    positions = {r["position"].hole_id: r["position"] for r in holes["records"]}
    for hole_id in sorted(historical.hole_id.unique()):
        withheld = downhole_favour(
            historical[historical.hole_id == hole_id],
            ctx.spec["targets"]["sources"]["downhole"]["elements"],
        )
        if not len(withheld):
            continue
        fold = target_model(
            ctx,
            holes,
            geology,
            geophysics,
            surface,
            exclude_holes=(hole_id,),
            label=f"_fold_{hole_id}",
            realisations=int(spec["fold_realisations"]),
            write=False,
        )
        depths = ((withheld.from_m + withheld.to_m) / 2).to_numpy(float)
        cells = _path_cells(ctx, positions[hole_id], depths, int(spec["position_draws"]))
        belief = fold["model"].belief_mean
        for i, row in enumerate(withheld.itertuples()):
            column = cells[:, i]
            score = float(np.mean(np.where(column >= 0, belief[np.maximum(column, 0)], np.nan)))
            rows.append(
                {
                    "hole_id": hole_id,
                    "from_m": row.from_m,
                    "to_m": row.to_m,
                    "favour": row.favour,
                    "mineralised": bool(row.favour >= 0.5),
                    "belief_without_hole": score,
                }
            )
    table = pd.DataFrame(rows)
    table.to_csv(out / "Historical_Holdout.csv", index=False)
    valid = table.belief_without_hole.notna() if len(table) else []
    summary = {
        "composites": int(len(table)),
        "mineralised": int(table.mineralised.sum()) if len(table) else 0,
        "roc_auc": roc_auc(table.belief_without_hole[valid], table.mineralised[valid])
        if len(table)
        else None,
        "basis": "Pooled over held-out historical holes; within-hole composites are correlated, so this is indicative only.",
    }
    _json(out / "Historical_Holdout_Summary.json", summary)
    return summary


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification reads, so a sealed run binds and hashes its real inputs."""

    import glob

    def resolve(value) -> Path:
        candidate = Path(value)
        return candidate if candidate.is_absolute() else (base / candidate).resolve()

    found: list[Path] = [
        resolve(spec[key]) for key in ("terrain", "boundary", "equipment") if key in spec
    ]
    found.append(resolve(spec["grid"]["extent"]))
    historical = spec["holes"]["historical"]
    found.append(resolve(historical["register_workbook"]))
    found.extend(resolve(item["path"]) for item in historical["map_positions"])
    found.append(resolve(historical["field_controls"]["path"]))
    for recent in spec["holes"].get("recent", []):
        found.append(resolve(recent["collar_workbook"]))
        if recent.get("geology_log"):
            found.append(resolve(recent["geology_log"]["path"]))
        found.extend(resolve(path) for path in recent.get("core_pxrf", []))
    found.append(resolve(spec["geology"]["map"]["path"]))
    surface = spec.get("surface")
    if surface:
        from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import load_spec
        from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import resolve as resolve_pxrf

        campaign_path = resolve(surface["pxrf_spec"])
        found.append(campaign_path)
        campaign = load_spec(campaign_path, input_root=resolve(surface["input_root"]))
        for population in campaign.populations:
            if population.id != surface["population"]:
                continue
            found.extend(resolve_pxrf(campaign, source.path) for source in population.sources)
            for table in (population.control_register, population.reference_samples):
                if table is not None:
                    found.append(resolve_pxrf(campaign, table.path))
        if campaign.certificates is not None:
            found.append(resolve_pxrf(campaign, campaign.certificates.path))
    geophysics = spec.get("geophysics", {})
    for pattern in geophysics.get("ip", {}).get("section_models", []):
        for path in sorted(glob.glob(str(resolve(pattern)))):
            found.append(Path(path))
            found.append(Path(path.replace("_Model_v01.parquet", "_Metadata_v01.json")))
    for item in geophysics.get("magnetics", {}).get("models", []):
        found.extend(Path(path) for path in sorted(glob.glob(str(resolve(item["pattern"])))))
    unique = list(dict.fromkeys(path.resolve() for path in found))
    missing = [str(path) for path in unique if not path.exists()]
    if missing:
        raise FileNotFoundError(f"drill calculation inputs are missing: {missing}")
    return unique


def execute(spec_path: Path, output: Path, *, stages=None, reuse=()):
    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    ctx = Context(
        spec=spec,
        spec_dir=spec_path.parent,
        output=output,
        rng=np.random.default_rng(int(spec.get("seed", 20261012))),
    )
    build_grid(ctx)
    wanted = set(stages or ("holes", "geology", "surface", "targets", "designs", "holdout"))
    holes = prepare_holes(ctx)
    result: dict[str, Any] = {"holes": holes["summary"]}
    geology = None
    if "geology" in wanted:
        geology = geology_ensemble(ctx, holes, reuse="geology" in reuse)
        result["geology"] = geology["summary"]
    surface = None
    if wanted & {"surface", "targets", "designs", "holdout"}:
        surface = surface_geochemistry(ctx)
        result["surface"] = surface["summary"]
    if wanted & {"targets", "designs", "holdout"}:
        if geology is None:
            geology = load_geology(ctx)
        geophysics = {"ip": ip_section_members(ctx), "magnetics": magnetic_members(ctx)}
        result["geophysics"] = {
            "ip_lines": geophysics["ip"]["lines"],
            "ip_members": len(geophysics["ip"]["members"]),
            "magnetic_scopes": geophysics["magnetics"]["scopes"],
        }
        assert surface is not None
        targets = target_model(ctx, holes, geology, geophysics, surface)
        result["targets"] = targets["summary"]
        if "designs" in wanted:
            designs = design_programme(ctx, holes, targets)
            result["designs"] = (
                designs["programme"].to_dict("records") if len(designs["programme"]) else []
            )
        if "holdout" in wanted:
            result["holdout"] = {
                "blind": [
                    blind_hole_test(ctx, holes, geology, geophysics, surface, hole_id=hole)
                    for hole in ctx.spec["holdout"]["blind_holes"]
                ],
                "historical": historical_holdout(ctx, holes, geology, geophysics, surface),
            }
    _json(
        output / "Targeting_Run.json",
        {
            "stages": sorted(wanted),
            "hypothesis": spec.get("hypothesis"),
            "limits": spec.get("limits", []),
            "notes": ctx.notes,
        },
    )
    return result


def load_geology(ctx: Context) -> dict[str, Any]:
    """The geology ensemble a previous stage wrote, without rebuilding the models."""

    folder = ctx.output / "02_geology"
    saved = np.load(folder / "Geology_Classes.npz")
    summary = json.loads((folder / "Geology_Summary.json").read_text(encoding="utf-8"))
    return {
        "classes": saved["classes"],
        "weights": saved["weights"],
        "log_likelihood": saved.get("log_likelihood"),
        "weighting_applied": bool(saved["weighting_applied"])
        if "weighting_applied" in saved
        else True,
        "holes": [str(h) for h in saved["holes"]] if "holes" in saved else [],
        "summary": summary,
    }
