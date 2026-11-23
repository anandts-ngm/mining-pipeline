"""A jointly sampled ensemble of geological models on a target grid, weighed by drill logs.

The geological map is read as the model reads it, logged contacts between mapped units
condition the models, and each model is scored by how well it predicts the classes logged in
the holes at many plausible hole positions. Log weights are kept only where they predict
held-out holes better than equal weights do; otherwise every model counts the same. Both are
also set against a forecast with no structure (the class frequencies the other holes logged),
and a set of models that beats it under neither weighting is reported as such.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.logged_holes import ClassRule, classify_map_code
from mining_pipeline.core.drilling.positions import position_draws
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = [
    "VoxelUnits",
    "geology_ensemble",
    "logged_unit_contacts",
    "map_frame",
    "map_reach",
    "map_sources",
    "model_drill_logs",
    "supported_extent",
]


#: The keys every map source declares.
MAP_SOURCE_KEYS = frozenset({"path", "layer", "code_column", "name_column", "age_tokens"})


def map_sources(spec, *, required=MAP_SOURCE_KEYS) -> list[dict[str, Any]]:
    """The ``geology.map`` declaration as an ordered list of map sources, first first.

    One source may be declared on its own. Each source names its file, layer and columns, and
    the age tokens of its own code system; a caller that only lists the files read requires
    ``{"path"}``. Either every source states its ``support_buffer_m`` or none does, because the
    unknown-rock mask is drawn around all of them together.
    """

    sources = list(spec) if isinstance(spec, list | tuple) else [spec]
    if not sources:
        raise ValueError("geology.map names no map source")
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            raise ValueError(f"geology.map source {index + 1} is not an object")
        missing = set(required) - set(source)
        if missing:
            raise ValueError(f"geology.map source {index + 1} must declare {sorted(missing)}")
    if len({"support_buffer_m" in source for source in sources}) > 1:
        raise ValueError("either every geology.map source declares support_buffer_m or none does")
    return sources


def map_frame(spec, extent, *, epsg: int, resolve, notes: list[str]):
    """The geological map as the model reads it: a code, an age term and a description.

    ``spec`` is the ``geology.map`` block, one map source or an ordered list of them; ``extent``
    is (xmin, ymin, xmax, ymax). A later source fills only the ground no earlier source has a
    polygon on, so where two maps overlap the earlier one wins outright: its units are never
    mixed with the later map's there. Each polygon keeps the source it came from
    (``map_source``, its position in the list from 1) and that source's ``support_buffer_m``.
    """

    import geopandas as gpd
    import pandas as pd
    import shapely
    from shapely.geometry import box

    frames = []
    covered = None
    for number, source in enumerate(map_sources(spec), start=1):
        frame = gpd.read_file(resolve(source["path"]), layer=source["layer"]).to_crs(int(epsg))
        frame = frame[frame.intersects(box(*extent))].copy()
        # The source's whole outline, coded or not and however small its units: a polygon
        # the model leaves out is still ground this map has drawn.
        outline = shapely.union_all(frame.geometry.to_numpy())
        own = _source_frame(source, frame, notes, prefix=f"map {number}: " if number > 1 else "")
        if covered is not None:
            own = own.assign(geometry=own.geometry.difference(covered))
            own = own[~own.geometry.is_empty]
            notes.append(
                f"map {number} ({Path(str(source['path'])).name}) fills "
                f"{own.geometry.area.sum() / 1e4:,.0f} ha where no earlier map has a polygon"
            )
        own = _without_small_units(own, source, notes)
        own["map_source"] = number
        own["support_buffer_m"] = float(source.get("support_buffer_m", np.nan))
        frames.append(own)
        covered = outline if covered is None else shapely.union(covered, outline)
    out = pd.concat(frames, ignore_index=True)
    return gpd.GeoDataFrame(out, geometry="geometry", crs=frames[0].crs)  # ty: ignore[no-matching-overload]


def _source_frame(source: dict[str, Any], frame, notes: list[str], *, prefix: str):
    import geopandas as gpd

    uncoded = frame[source["code_column"]].isna()
    if uncoded.any():
        notes.append(
            f"{prefix}{int(uncoded.sum())} map polygons carry no unit code and are not modelled"
        )
        frame = frame[~uncoded]
    # A "[?]" legend match stays its own code: those polygons were not confidently assigned to
    # the unit, and folding them in would lend that unit their description.
    codes = frame[source["code_column"]].astype(str).str.strip()

    def age(code: str) -> str:
        for token, term in source["age_tokens"]:
            if token in code:
                return term
        return ""

    out = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "code": codes,
            "age_value": [age(code) for code in codes],
            "lithology_description": frame[source["name_column"]].astype(str),
        },
        geometry=frame.geometry.to_numpy(),
        crs=frame.crs,
    )
    return out[out.geometry.notna() & ~out.geometry.is_empty]


def _without_small_units(frame, source: dict[str, Any], notes: list[str]):
    # A unit smaller than the model can resolve cannot shape it, and the oldest unit becomes
    # the basement that fills the block's base: a few hectares of outcrop must not do that.
    minimum = float(source.get("minimum_unit_area_ha", 0.0)) * 1e4
    area = frame.geometry.area.groupby(frame.code).sum()
    small = sorted(code for code, value in area.items() if value < minimum)
    if small:
        notes.append(
            "map units below the resolvable area left out of the geological model: "
            + ", ".join(f"{code} ({area[code] / 1e4:.1f} ha)" for code in small)
        )
        frame = frame[~frame.code.isin(small)]
    return frame


def map_reach(geology) -> np.ndarray | None:
    """Each polygon's support buffer, or None when the map declares none."""

    if "support_buffer_m" not in geology or not len(geology):
        return None
    reach = geology["support_buffer_m"].to_numpy(float)
    return None if np.isnan(reach).all() else reach


def supported_extent(geology, extent):
    """``extent`` cut to the mapped ground and its support buffers, the only ground modelled.

    Rock beyond the map's reach is reported unknown, so the models need not be built there:
    computing them over unmapped ground only costs time.
    """

    import shapely

    reach = map_reach(geology)
    if reach is None:
        return extent
    mx0, my0, mx1, my1 = shapely.union_all(
        shapely.buffer(geology.geometry.to_numpy(), reach)
    ).bounds
    return (max(extent[0], mx0), max(extent[1], my0), min(extent[2], mx1), min(extent[3], my1))


def logged_unit_contacts(
    spec: dict[str, Any] | None,
    holes: HoleEvidence,
    geology,
    rules: tuple[ClassRule, ...],
    *,
    terrain,
    blind_holes: Iterable[str],
):
    """Contacts between mapped units logged in the holes, on each hole's nominal path.

    A logged class names a family of map units; the contact is given to the unit of that family
    whose outcrop is nearest the contact. Blind-test holes never condition the model. ``spec``
    is the ``geology.logged_contacts`` block; without it no contacts are used.
    """

    import shapely

    from mining_pipeline.core.drilling.logged_holes import class_contacts
    from mining_pipeline.core.drilling.trajectories import desurvey

    if not spec:
        return None
    blind = set(blind_holes)
    ignore = [i for i, rule in enumerate(rules) if rule.name in spec["ignore_classes"]]
    bodies = geology.dissolve(by="code").geometry
    family: dict[int, list[str]] = {}
    for code in bodies.index:
        family.setdefault(classify_map_code(code, rules), []).append(str(code))
    positions = holes.positions()
    rows = []
    for hole_id, block in holes.classes.groupby("hole_id"):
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
        ground = float(np.asarray(terrain([position.easting], [position.northing]))[0])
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


def beyond_map(geology, points, reach_m) -> np.ndarray:
    """Which points lie farther than its reach from every mapped polygon.

    ``reach_m`` is one distance or one per polygon (each map source's own support buffer).
    Beyond the mapped ground a geological model only extrapolates the map's units, so what
    rock is there is unknown rather than whatever the interpolation reaches.
    """

    import shapely

    xy = np.asarray(points, dtype=float)
    reach = np.broadcast_to(np.asarray(reach_m, dtype=float), (len(geology),))
    mapped = shapely.union_all(shapely.buffer(geology.geometry.to_numpy(), reach))
    return ~shapely.contains_xy(mapped, xy[:, 0], xy[:, 1])


def built_elsewhere(manifest, extent, *, margin_m: float, cell_m: float) -> bool:
    """Whether a saved ensemble covers other ground than ``extent`` plus its margin.

    A saved model is reused only for the ground it was built over, however well its contacts
    match; a difference of more than one model cell on any side means another extent.
    """

    built = manifest.get("extent", {})
    wanted = {
        "xmin": extent[0] - margin_m,
        "ymin": extent[1] - margin_m,
        "xmax": extent[2] + margin_m,
        "ymax": extent[3] + margin_m,
    }
    return any(abs(float(built.get(key, np.inf)) - value) > cell_m for key, value in wanted.items())


class _Historical:
    """The collars and logs the geological model reads to pin its cover."""

    def __init__(self, collars, lithology):
        self.collars = collars
        self.lithology = lithology


def _blind_holes_of(folder: Path) -> list[str] | None:
    """The blind holes a saved ensemble left out of its pins, or ``None`` if it did not say."""

    import json

    summary = folder / "Geology_Summary.json"
    if not summary.is_file():
        return None
    return json.loads(summary.read_text(encoding="utf-8")).get("blind_holes")


def model_drill_logs(
    holes: HoleEvidence, *, terrain, epsg: int, exclude: Iterable[str] = ()
) -> _Historical | None:
    """The collars and logged descriptions the geological model pins its cover and checks itself on.

    Collars stand on ``terrain``; the model classifies each logged description itself. Holes in
    ``exclude`` (blind tests) are left out, so a blind hole's logged cover never pins the model it
    is tested against. ``None`` when no hole was read.
    """

    import geopandas as gpd

    excluded = set(exclude)
    table = holes.holes
    if len(table) and excluded:
        table = table[~table.hole_id.isin(excluded)]
    if not len(table):
        return None
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": table.hole_id,
            "label": table.hole_id,
            "easting": table.easting,
            "northing": table.northing,
            "elevation_m": np.asarray(terrain(table.easting, table.northing)),
        },
        geometry=gpd.points_from_xy(table.easting, table.northing),
        crs=f"EPSG:{epsg}",
    )
    logs = holes.classes
    if excluded and len(logs):
        logs = logs[~logs.hole_id.isin(excluded)]
    return _Historical(collars, logs.rename(columns={"text": "description"}))


def measured_structures(declaration, *, resolve: Callable[[Any], Path], epsg: int):
    """The attitudes a ``geology.structures`` declaration names, in ``epsg``, for the model's
    contacts; None without a declaration."""

    if not declaration:
        return None
    from mining_pipeline.core.geology import structures

    path = resolve(declaration)
    return structures.read_measurements(structures.load(path), path.parent, epsg).frame


def _saved_model_current(
    model, out: Path, *, blind, unit_contacts, extent, settings, measured, structure
) -> bool:
    """Whether a saved model may be reused: built over this extent, with this scenario count,
    on exactly the logged contacts its own units can take from today's logs, the same measured
    attitudes and structure, and with the same holes left out as blind."""

    from mining_pipeline.core.geology import measured_orientations
    from mining_pipeline.core.geology.structural_model import structure_unchanged

    # A saved model's cover was pinned by every hole except its own run's blind holes, so it is
    # reused only where the same holes are blind. A model that records none was pinned by every
    # hole.
    if (_blind_holes_of(out) or []) != sorted(blind):
        return False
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
    return not (
        built_elsewhere(model.manifest, extent, margin_m=settings.margin_m, cell_m=settings.cell_m)
        or model.manifest.get("scenario_design", {}).get("samples_requested")
        != settings.scenario_samples
        or model.manifest.get("logged_bedrock_contacts", {}).get("points", 0) != assignable
        or not measured_orientations.measured_unchanged(model.manifest, measured, settings)
        or not structure_unchanged(model.manifest, structure)
    )


@dataclass(frozen=True)
class VoxelUnits:
    """The geological models' units on their voxel block, as a magnetic mesh reads them.

    ``locate`` gives each point's voxel (flat index) or -1 where no model describes its rock:
    outside the block, below its base or beyond the map's reach. ``units(s, located)`` is the
    unit index scenario ``s`` puts in each located voxel, -1 where it puts none.
    """

    locate: Callable[[np.ndarray], np.ndarray]
    units: Callable[[int, np.ndarray], np.ndarray]
    scenarios: int
    cell_m: float
    bounds: tuple[float, float, float, float, float, float]


def _voxel_units(voxels, fields, dims, bounds, spacing, *, geology, reach) -> VoxelUnits:
    """The models' units as a magnetic mesh reads them (:class:`VoxelUnits`).

    The voxel block is stored in image order (x fastest). A magnetic cell's ground follows the
    terrain more coarsely than the block's, so a point of it above the block's ground takes the
    rock at the top of that voxel column; ground beyond the map's reach is unknown rock, as the
    ensemble's own classes call it (:func:`beyond_map`).
    """

    nx, ny, nz = (int(n) for n in dims)
    above = np.asarray(voxels.cell_data["above_ground"]).astype(bool)
    rock = ~above.reshape(nz, ny, nx)
    top = np.where(rock.any(axis=0), nz - 1 - np.argmax(rock[::-1], axis=0), -1)
    units = np.stack([np.asarray(voxels.cell_data[name]).astype(np.int64) for name in fields])
    origin = np.array([bounds[0], bounds[2], bounds[4]])

    def locate(points):
        ijk = np.floor((np.asarray(points, dtype=float) - origin) / spacing).astype(np.int64)
        inside = ((ijk >= 0) & (ijk < np.array([nx, ny, nz]))).all(axis=1)
        i, j, k = (np.clip(ijk[:, axis], 0, size - 1) for axis, size in enumerate((nx, ny, nz)))
        k = np.where(above[(k * ny + j) * nx + i], top[j, i], k)
        flat = np.where(inside & (k >= 0), (k * ny + j) * nx + i, -1)
        if reach is not None and (flat >= 0).any():
            known = np.flatnonzero(flat >= 0)
            flat[known[beyond_map(geology, points[known, :2], reach)]] = -1
        return flat

    x0, x1, y0, y1, z0, z1 = (float(value) for value in bounds)
    return VoxelUnits(
        locate=locate,
        units=lambda scenario, located: units[scenario][located],
        scenarios=len(fields),
        cell_m=float(spacing),
        bounds=(x0, x1, y0, y1, z0, z1),
    )


def _weigh_scenarios(spec, weights, magnetic, notes: list[str], names, voxels):
    """The weights after the magnetic likelihood, where the caller gives one, and the record of
    how far the evidence moved them.

    ``weights`` holds the drill logs' log-likelihood, their posterior weights, its temperature
    and whether the run applies them (``logs_applied``); the weights the run applies, the
    posterior's or even ones, are added to it as ``applied``. ``magnetic`` is called with the
    voxel units ``voxels()`` gives and the units' codes and classes from ``names`` (the models'
    units, each unit's class index and the class rules); its log-likelihood weighs the scenarios
    beside the logs', raised to the power the logs' rule allows
    (``scenario_weighting.tempered_update``), and the power is recorded in what it returned.
    Returns the weights, what ``magnetic`` returned (``None`` without one) and the record of
    ``scenario_weighting.effective_size_record``; the record's sentences join the notes.
    """

    from mining_pipeline.core.geology.scenario_weighting import (
        effective_size,
        effective_size_record,
        posterior_weights,
        tempered_update,
    )

    lik = spec["likelihood"]
    posterior = weights["posterior"]
    even = np.full(len(posterior), 1.0 / len(posterior))
    weights["applied"] = posterior if weights["logs_applied"] else even
    stages, untempered = {"drill_logs": weights["applied"]}, {}
    if weights["logs_applied"]:
        untempered["drill_logs"] = (
            effective_size(posterior_weights(weights["log_likelihood"])[0]),
            weights["temperature"],
        )
    record = None
    if magnetic is not None:
        model_units, unit_class, rules = names
        record = magnetic(
            voxels=voxels(),
            notes=notes,
            units=[unit.code for unit in model_units],
            unit_classes=[rules[c].name if c >= 0 else None for c in unit_class],
            class_names=[rule.name for rule in rules],
        )
    final = weights["applied"]
    if record is not None and record["log_likelihood"] is not None:
        final, _, record["temperature"], unweighed = tempered_update(
            final, record["log_likelihood"], minimum_ess_fraction=float(lik["minimum_ess_fraction"])
        )
        stages["with_magnetics"] = final
        untempered["with_magnetics"] = (unweighed, record["temperature"])
        negative = int((np.asarray(record["fitted_si"]) < 0).any(axis=1).sum())
        if negative:
            notes.append(
                f"Magnetic likelihood: {negative} of {len(final)} scenarios fit the readings "
                "best with a negative susceptibility for some unit, which no rock has "
                "(Geology_Magnetic_Susceptibilities.csv); the Gaussian prior allows it, and "
                "those scenarios' weights lean on it"
            )
    effective = effective_size_record(
        stages, untempered, flag_fraction=float(spec["effective_sample_size_flag_fraction"])
    )
    notes.extend(effective[key] for key in ("reading", "finding") if effective[key])
    return final, record, effective


def _write_weights(out: Path, manifest, weights: dict[str, Any], final, magnetic):
    """``Geology_Scenario_Weights.csv`` and, where the readings weighed the models,
    ``Geology_Magnetic_Susceptibilities.csv``; returns the first as a table and the arrays the
    classes file keeps beside the weights for the magnetic likelihood.

    Only a run whose readings weighed the models has the magnetic columns and arrays, so every
    other run writes the tables it always wrote.
    """

    weighed = magnetic is not None and magnetic["log_likelihood"] is not None
    rows = []
    for i, item in enumerate(manifest["scenarios"]):
        row = {
            "field": item["field"],
            "scenario": item["id"],
            **item.get("parameters", {}),
            "log_likelihood": float(weights["log_likelihood"][i].sum()),
            "posterior_weight": float(weights["posterior"][i]),
            "weight": float(final[i]),
        }
        if weighed:
            row.update(
                weight_drill_logs=float(weights["applied"][i]),
                magnetic_log_likelihood=float(magnetic["log_likelihood"][i]),
                magnetic_normalised_rms=float(magnetic["normalised_rms"][i]),
            )
        rows.append(row)
    table = pd.DataFrame(rows)
    table.to_csv(out / "Geology_Scenario_Weights.csv", index=False)
    if not weighed:
        return table, {}
    pd.DataFrame(
        [
            {
                "field": item["field"],
                "scenario": item["id"],
                "unit": unit,
                "rock_class": magnetic["unit_classes"][u],
                "prior_mean_si": magnetic["prior_mean_si"][u],
                "prior_sd_si": magnetic["prior_sd_si"][u],
                "fitted_si": float(magnetic["fitted_si"][i, u]),
                "fitted_sd_si": float(magnetic["fitted_sd_si"][i, u]),
            }
            for i, item in enumerate(manifest["scenarios"])
            for u, unit in enumerate(magnetic["units"])
        ]
    ).to_csv(out / "Geology_Magnetic_Susceptibilities.csv", index=False)
    return table, {
        "magnetic_log_likelihood": magnetic["log_likelihood"],
        "weights_drill_logs": weights["applied"],
    }


def _magnetic_summary(magnetic: dict[str, Any]) -> dict[str, Any]:
    """What ``Geology_Summary.json`` records of the magnetic likelihood."""

    from mining_pipeline.core.geology.scenario_weighting import TEMPERING_BASIS

    record = {
        key: magnetic[key]
        for key in (
            "scopes",
            "units",
            "unit_classes",
            "prior_mean_si",
            "prior_sd_si",
            "regional",
            "method",
        )
    }
    contributes = magnetic["log_likelihood"] is not None
    record["contributes"] = contributes
    if not contributes:
        return record
    fitted = np.asarray(magnetic["fitted_si"])
    ll = np.asarray(magnetic["log_likelihood"])
    record.update(
        readings=magnetic["readings"],
        temperature=magnetic["temperature"],
        tempering_basis=TEMPERING_BASIS,
        log_likelihood_range=[float(ll.min()), float(ll.max())],
        normalised_rms_range=[
            float(np.min(magnetic["normalised_rms"])),
            float(np.max(magnetic["normalised_rms"])),
        ],
        # A Gaussian prior lets a fit go below zero, which no rock does; such a scenario's
        # weight leans on a susceptibility it cannot have.
        scenarios_with_negative_susceptibility=int((fitted < 0).any(axis=1).sum()),
    )
    return record


def geology_ensemble(
    spec: dict[str, Any],
    holes: HoleEvidence,
    grid: VoxelGrid,
    *,
    terrain,
    epsg: int,
    out: Path,
    resolve: Callable[[Any], Path],
    notes: list[str],
    rng,
    blind_holes: Iterable[str] = (),
    vertical_datum: str = "unrecorded",
    reuse: bool = False,
    magnetic: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Jointly sampled geological models, their loggable classes and their weights.

    ``spec`` is the ``geology`` block; the models and their tables are written to ``out``. A
    saved ensemble there is reused only when it was conditioned on exactly the contacts its own
    units can take from today's logs and sampled with today's scenario count. ``magnetic`` is
    ``magnetic_likelihood.magnetic_likelihood`` with the specification's block bound, given by
    the caller: the magnetic operators' configuration reads this module's map sources.
    """

    import pyvista as pv

    from mining_pipeline.core.geology import geological_model as gm
    from mining_pipeline.core.geology.scenario_weighting import (
        OUTSIDE,
        LoggedClasses,
        drill_log_likelihood,
        held_out_scores,
        leave_one_hole_out,
        posterior_weights,
    )
    from mining_pipeline.core.geology.structural_model import (
        fault_draws,
        model_structure,
        structure_summary,
    )

    rules = holes.rules
    blind = set(blind_holes)
    prefix = str(spec.get("model_prefix", "Model"))
    x0, y0, _ = grid.origin
    extent = (x0, y0, x0 + grid.shape[0] * grid.cell, y0 + grid.shape[1] * grid.cell)
    settings = gm.ModelSettings(
        **{key: value for key, value in spec["model_settings"].items() if key != "basis"}
    )
    geology = map_frame(
        spec["map"],
        (extent[0] - 2000, extent[1] - 2000, extent[2] + 2000, extent[3] + 2000),
        epsg=epsg,
        resolve=resolve,
        notes=notes,
    )
    reach = map_reach(geology)
    model_extent = supported_extent(geology, extent)
    logs = holes.classes.rename(columns={"text": "description"})
    unit_contacts = logged_unit_contacts(
        spec.get("logged_contacts"), holes, geology, rules, terrain=terrain, blind_holes=blind
    )
    if unit_contacts is not None:
        unit_contacts.to_csv(out / "Geology_Logged_Contacts.csv", index=False)
    measured = measured_structures(spec.get("structures"), resolve=resolve, epsg=int(epsg))
    structure = model_structure(
        spec,
        measured=measured,
        resolve=resolve,
        epsg=int(epsg),
        terrain=terrain,
        extent=model_extent,
        settings=settings,
    )
    model = gm.load_geological_model(out, prefix) if reuse else None
    if model is not None and not _saved_model_current(
        model,
        out,
        blind=blind,
        unit_contacts=unit_contacts,
        extent=model_extent,
        settings=settings,
        measured=measured,
        structure=structure,
    ):
        model = None
    if model is None:
        model = gm.build_geological_model(
            geology,
            out,
            data_prefix=prefix,
            target_epsg=int(epsg),
            extent_xy=model_extent,
            terrain_of=terrain,
            historical=model_drill_logs(holes, terrain=terrain, epsg=int(epsg), exclude=blind),
            settings=settings,
            vertical_datum=vertical_datum,
            logged_contacts=unit_contacts,
            measured_orientations=measured,
            structure=structure,
        )
    if model is None or model.voxels is None:
        raise ValueError("the geological model could not be built from the map")
    faults = fault_draws(model.manifest)
    if structure is not None:
        faults.to_csv(out / "Geology_Faults.csv", index=False)
    voxels = pv.read(model.voxels)
    unit_class = np.array([classify_map_code(unit.code, rules) for unit in model.units])
    manifest = model.manifest
    fields = [item["field"] for item in manifest["scenarios"]]
    bounds = voxels.bounds
    spacing = float(manifest["resolution"]["cell_m"])
    # The voxel block is stored as an unstructured grid in image order (x fastest), so its
    # shape comes from its bounds; the cell count confirms it.
    dims = np.rint(
        np.array([bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4]]) / spacing
    ).astype(int)
    if int(np.prod(dims)) != voxels.n_cells:
        raise ValueError("the geological voxel block is not a regular grid of its stated cell")

    def lookup(points):
        ijk = np.floor((points - np.array([bounds[0], bounds[2], bounds[4]])) / spacing).astype(int)
        inside = ((ijk >= 0) & (ijk < dims)).all(axis=1)
        return np.where(inside, (ijk[:, 2] * dims[1] + ijk[:, 1]) * dims[0] + ijk[:, 0], -1)

    def classes_of(field_name, flat):
        units = np.asarray(voxels.cell_data[field_name])
        above = np.asarray(voxels.cell_data["above_ground"]).astype(bool)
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
    positions = {r["position"].hole_id: r for r in holes.records}
    sample_holes, sample_classes, sampled = [], [], []
    for hole_id, block in logs[logs.class_index >= 0].groupby("hole_id"):
        record = positions.get(hole_id)
        if record is None:
            continue
        depths, classes = [], []
        for start, end, index in block[["from_m", "to_m", "class_index"]].to_numpy(float):
            for depth in np.arange(start + step / 2, end, step):
                depths.append(depth)
                classes.append(int(index))
        if not depths:
            continue
        sample_holes += [hole_id] * len(depths)
        sample_classes += classes
        sampled.append((record["position"], depths))
    # Where no hole is logged (an area never drilled) nothing weighs the models: the
    # likelihood has no column and every model counts the same.
    paths = position_draws(sampled, terrain=terrain, draws=draws, rng=rng)
    points = (
        np.concatenate(paths, axis=1) if paths else np.zeros((draws, 0, 3))
    )  # (draws, samples, 3)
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
    scored = independent[~independent.hole_id.isin(blind)] if len(independent) else independent
    held_out = held_out_scores(scored)
    held_out_posterior, held_out_prior = held_out["weighted"], held_out["equal"]
    if held_out["finding"]:
        notes.append(held_out["finding"])
    weighting_applied = (
        held_out_posterior is not None
        and held_out_prior is not None
        and held_out_posterior < held_out_prior
    )
    drill_logs = {"log_likelihood": log_likelihood, "posterior": weights}
    drill_logs.update(logs_applied=weighting_applied, temperature=temperature)
    weights, magnetic, effective = _weigh_scenarios(
        spec,
        drill_logs,
        magnetic,
        notes,
        (model.units, unit_class, rules),
        partial(_voxel_units, voxels, fields, dims, bounds, spacing, geology=geology, reach=reach),
    )
    table, magnetic_arrays = _write_weights(out, manifest, drill_logs, weights, magnetic)

    centres = np.column_stack(
        [axis.ravel() for axis in np.meshgrid(*grid.centres(), indexing="ij")]
    )
    target_flat = lookup(centres)
    target_classes = np.stack([classes_of(name, target_flat).astype(np.int8) for name in fields])
    if reach is not None:
        unmapped = beyond_map(geology, centres, reach)
        target_classes[:, unmapped] = OUTSIDE
        buffers = " or ".join(f"{value:g}" for value in sorted(set(reach.tolist())))
        notes.append(
            f"{float(unmapped.mean()):.0%} of the grid lies farther than {buffers} m from "
            "the geological map; its rock class is unknown"
        )
    np.savez_compressed(
        out / "Geology_Classes.npz",
        classes=target_classes,
        weights=weights,
        log_likelihood=log_likelihood,
        holes=np.asarray(logged.holes),
        weighting_applied=np.asarray(weighting_applied),
        **magnetic_arrays,
    )
    summary = {
        "realisations": len(fields),
        "effective_sample_size": ess if weighting_applied else float(len(fields)),
        "scenario_weights_effective_size": effective,
        "likelihood_temperature": temperature,
        "log_weighting_applied": weighting_applied,
        "held_out_brier_weighted": held_out_posterior,
        "held_out_brier_equal": held_out_prior,
        "held_out_brier_structure_free": held_out["structure_free"],
        "weighting_basis": "log weights kept only if their held-out Brier score beats equal "
        "weights on holes that neither conditioned the models nor are blind tests",
        "beats_structure_free": held_out["beats"],
        "structure_free_basis": "on the same holes, each held-out hole is also forecast by the "
        "class frequencies of the other holes' logged samples (length-weighted, no position or "
        "structure); the models beat it where either weighting's mean Brier score is lower "
        "(after Mern et al. 2024, arXiv:2410.10610, where a geological hypothesis that explains "
        "the holes worse than a structure-free one is falsified). It is reported only and does "
        "not change the weighting",
        "structure_free_finding": held_out["finding"],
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
        "blind_holes": sorted(blind),
        # Only a model built with structure records it, so other summaries stay as they were.
        **({} if structure is None else {"structure": structure_summary(model.manifest)}),
        **({} if magnetic is None else {"magnetic_likelihood": _magnetic_summary(magnetic)}),
    }
    return {
        "classes": target_classes,
        "weights": weights,
        "log_likelihood": log_likelihood,
        "magnetic_log_likelihood": None if magnetic is None else magnetic["log_likelihood"],
        "weighting_applied": weighting_applied,
        "holes": list(logged.holes),
        "fields": fields,
        "summary": summary,
        "table": table,
        "faults": faults,
    }
