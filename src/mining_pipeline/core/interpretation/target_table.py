"""The drill-target table: 3-D MVI/scalar bodies, 2.5-D IP zones, and where they meet.

Reads a campaign's own inversion outputs - it re-inverts nothing - and writes one table per
source plus the body-to-IP-zone overlaps, as CSV, GeoPackage and JSON.

Two decisions carry most of the weight, and both are recorded in the JSON so a reader can
disagree with them:

**What counts as model worth interpreting.** The octree is masked before it is painted onto a
regular grid: sensitivity at or above the campaign's own 25th-percentile display cutoff, DOI
at or below the campaign's threshold so the cell is data and not regularisation, and depth
between the ground and the depth core. Without that mask the outer padding cells - up to
400 m across - paint over thousands of 25 m grid cells and a threshold returns one blob
covering the whole block.

**Where the body ends.** There is no contact in an inversion, so the level is the 90th
percentile of the masked population, bracketed by the 80th and 95th. Every geometric quantity
is reported as the span across those three, because that span is the estimate.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.scientific_contract import SpatialDeclaration
from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.magnetics.bodies import build_regular_grid
from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

__all__ = ["TargetTableResult", "write_target_table"]

log = logging.getLogger(__name__)

#: The inversion base cell, so the table claims the model's own resolution and no finer.
CELL_M = 25.0
SENSITIVITY_PERCENTILE = 25.0
LEVEL_PERCENTILE = 90.0
BRACKET_PERCENTILES = (80.0, 95.0)
#: Fewer connected grid cells than this is a couple of voxels, not a body.
MIN_BODY_CELLS = 8
#: 2,500 m2 in section: below that is a couple of refined cells, not a target.
MIN_SECTION_AREA_M2 = 2500.0

#: (model file stem, cell array, quantity, unit, tag) for each inversion the table reads.
QUANTITIES = (
    ("Scalar_Susceptibility_Model", "susceptibility_si", "susceptibility", "SI", "SCALAR"),
    (
        "MVI_Sparse_Spherical_Model",
        "magnetization_amplitude_a_per_m",
        "magnetisation amplitude",
        "A/m",
        "MVI",
    ),
)


@dataclass(frozen=True)
class TargetTableResult:
    """What was written, and the counts a caller will want to echo."""

    output_dir: Path
    document: Path
    bodies: int
    zones: int
    overlaps: int
    blocks: tuple[str, ...]


def _mesh(path: Path):
    import pyvista as pv

    mesh = pv.read(path)
    centres = np.asarray(mesh.cell_centers().points, dtype=float)
    edge = np.cbrt(np.abs(np.asarray(mesh.compute_cell_sizes()["Volume"], dtype=float)))
    widths = np.column_stack((edge, edge, edge))
    arrays = {name: np.asarray(mesh.cell_data[name], dtype=float) for name in mesh.cell_data}
    return centres, widths, arrays


def block_prefix(block: str) -> str:
    """The target-id prefix of an inverted block.

    ``MAG_B02`` (flown) becomes ``B02`` and ``GROUND_B02`` (walked) becomes ``G02``, so a body's
    id says which platform found it: ``B02-MVI-01`` sits under the UAV, ``G02-MVI-01`` under the
    walking magnetometer over the same ground.
    """

    stem = block.removeprefix("block_")
    if stem.startswith("GROUND_"):
        return "G" + stem.removeprefix("GROUND_").removeprefix("B")
    return stem.replace("MAG_", "")


def discover_blocks(deliverables: Path) -> tuple[str, ...]:
    """Every inverted block in a campaign folder, from its ``inversion/block_*`` directories."""

    root = deliverables / "inversion"
    if not root.is_dir():
        return ()
    # Only the magnetic block scopes; the joint IP scope lives beside them and is read by
    # ``ip3d_targets``, so treating it as a block would look for block_IP_3D and fail.
    return tuple(
        sorted(
            path.name.removeprefix("block_")
            for path in root.iterdir()
            if path.is_dir() and path.name.startswith("block_")
        )
    )


def _targets_for_model(
    *,
    centres: np.ndarray,
    widths: np.ndarray,
    values: np.ndarray,
    depth: np.ndarray,
    sensitivity: np.ndarray | None,
    doi: np.ndarray | None,
    doi_threshold: float,
    core_depth: float,
    scope: str,
    tag: str,
    quantity: str,
    unit: str,
    source: str,
    prefix: str,
    depth_caveat: str,
    core_mask: np.ndarray | None = None,
    spatial: SpatialDeclaration | None = None,
) -> tuple[list, dict, tuple | None, dict | None]:
    """Mask one voxel model to its interpretable core, grid it, and contour its bodies.

    Returns ``(targets, masks, lattice, facts)``; the lattice is ``None`` when nothing survives
    the mask, so the caller records the fact instead of contouring padding.
    """

    finite = np.isfinite(values)
    samples = sensitivity[finite & np.isfinite(sensitivity)] if sensitivity is not None else None
    floor = (
        float(np.percentile(samples, SENSITIVITY_PERCENTILE))
        if samples is not None and len(samples)
        else np.inf
        if samples is not None
        else -np.inf
    )
    keep = finite
    if core_mask is not None:
        keep = keep & np.isfinite(core_mask) & (core_mask == 1)
    if sensitivity is not None:
        keep = keep & (sensitivity >= floor)
    if doi is not None:
        keep = keep & np.isfinite(doi) & (doi >= 0) & (doi <= doi_threshold)
    keep = keep & np.isfinite(depth) & (depth >= 0.0) & (depth <= core_depth)
    if not keep.any():
        log.info("%s %s: nothing survives the interpretable-model mask", scope, tag)
        return (
            [],
            {},
            None,
            {
                "octree_cells_finite": int(finite.sum()),
                "octree_cells_interpretable": 0,
                "sensitivity_floor": floor if np.isfinite(floor) else None,
                "doi_applied": doi is not None,
                "doi_threshold": doi_threshold,
                "depth_core_m": core_depth,
                "grid_cells": 0,
                "level": float("nan"),
                "bracket": [],
                "body_count": 0,
                "minimum_body_cells": MIN_BODY_CELLS,
                "empty_reason": "No finite cells meet the source core, depth, sensitivity and DOI masks.",
            },
        )

    grid, origin, cell = build_regular_grid(
        centres, widths, np.where(keep, values, np.nan), cell=CELL_M
    )
    lattice = (origin, grid.shape)
    # A native centre depth changes when its voxel is painted at a different Z. The
    # source's local ground reference is invariant; refine that and derive each new depth.
    ground_cube = build_regular_grid(
        centres,
        widths,
        np.where(keep, centres[:, 2] + depth, np.nan),
        cell=CELL_M,
        lattice=lattice,
    )[0]
    z_centres = origin[2] + (np.arange(grid.shape[0]) + 0.5) * cell
    depth_cube = ground_cube - z_centres[:, None, None]
    doi_cube = (
        build_regular_grid(
            centres, widths, np.where(keep, doi, np.nan), cell=CELL_M, lattice=lattice
        )[0]
        if doi is not None
        else None
    )
    population = grid[np.isfinite(grid)]
    level = float(np.percentile(population, LEVEL_PERCENTILE))
    bracket = [float(np.percentile(population, q)) for q in BRACKET_PERCENTILES]
    doi_mask = f"DOI <= {doi_threshold}" if doi is not None else "no DOI mask"
    found = tg.volume_targets(
        grid,
        origin=origin,
        cell=cell,
        level=level,
        quantity=quantity,
        unit=unit,
        source=source,
        level_basis=(
            f"p{LEVEL_PERCENTILE:g} = {level:.5g} {unit} of the interpretable model "
            f"(sensitivity >= p{SENSITIVITY_PERCENTILE:g}, {doi_mask}, "
            f"0-{core_depth:g} m depth core), {population.size:,} cells; bracketed at "
            f"p{BRACKET_PERCENTILES[0]:g}/p{BRACKET_PERCENTILES[1]:g}"
        ),
        doi=doi_cube,
        doi_threshold=doi_threshold,
        depth_below_surface=depth_cube,
        bracket=bracket,
        min_cells=MIN_BODY_CELLS,
        prefix=prefix,
        depth_caveat=depth_caveat,
        spatial=spatial,
    )
    found = [
        replace(
            target,
            geometry_basis=(
                f"common-grid approximation at {cell:g} m: summed painted voxel volumes and "
                "volume-weighted voxel centroid; original variable-cell mesh support retained in model facts"
            ),
        )
        for target in found
    ]
    # volume_targets returns one target per connected body, in the same order
    # connected_bodies produced them, so the masks pair up positionally.
    bodies = tg.connected_bodies(grid, level, min_cells=MIN_BODY_CELLS)
    if len(bodies) != len(found):
        raise ValueError(f"{scope} {tag}: {len(bodies)} bodies but {len(found)} targets")
    masks = {target.target_id: mask for target, mask in zip(found, bodies, strict=True)}
    facts = {
        "octree_cells_finite": int(finite.sum()),
        "octree_cells_interpretable": int(keep.sum()),
        "sensitivity_floor": floor if np.isfinite(floor) else None,
        "doi_applied": doi is not None,
        "doi_threshold": doi_threshold,
        "depth_core_m": core_depth,
        "grid_cells": int(population.size),
        "level": level,
        "bracket": bracket,
        "body_count": len(found),
        "geometry_basis": "common-grid approximation; centre sampling of native cells",
        "native_cell_volume_above_level_m3": float(
            np.prod(widths[keep & (values >= level)], axis=1).sum()
        ),
        "painted_cell_volume_above_level_m3": float(np.count_nonzero(grid >= level) * cell**3),
        "ground_resampling_basis": "paint native centre elevation plus depth, then subtract each common-grid centre elevation",
        "minimum_body_cells": MIN_BODY_CELLS,
        "population_percentiles": {
            f"p{q:g}": float(np.percentile(population, q)) for q in (50, 80, 90, 95, 99)
        },
    }
    if not found:
        rejected = tg.connected_bodies(grid, level, min_cells=1)
        facts["largest_rejected_component_cells"] = max(
            (int(mask.sum()) for mask in rejected), default=0
        )
        facts["empty_reason"] = (
            "No threshold component meets the minimum body size inside the source core masks."
        )
    log.info(
        "%s %s: %s of %s octree cells interpretable; %d bodies at >= %.5g %s",
        scope,
        tag,
        f"{keep.sum():,}",
        f"{finite.sum():,}",
        len(found),
        level,
        unit,
    )
    return found, masks, (origin, cell, grid.shape), facts


def _volume_targets_for(deliverables: Path, block: str) -> tuple[list, dict, dict, dict]:
    directory = deliverables / "inversion" / f"block_{block}"
    meta = json.loads(
        (directory / f"block_{block}_Inversion_Metadata_v01.json").read_text(encoding="utf-8")
    )
    doi_threshold = float(meta["depth_of_investigation"].get("threshold", 0.2))
    core_depth = float(meta["mesh"].get("depth_core_m", 250.0))

    # The scalar model is the only one that carries per-cell depth below surface, and both
    # models are the same TreeMesh, so the MVI borrows it rather than re-deriving depth from
    # a DEM that would not agree with the mesh the inversion was actually built on.
    scalar_centres, _widths, scalar_arrays = _mesh(
        directory / f"block_{block}_Scalar_Susceptibility_Model_v01.vtu"
    )

    targets: list[tg.VolumeTarget] = []
    masks: dict[str, np.ndarray] = {}
    lattices: dict[str, tuple] = {}
    facts: dict[str, dict] = {}
    for stem, array_name, quantity, unit, tag in QUANTITIES:
        path = directory / f"block_{block}_{stem}_v01.vtu"
        if not path.is_file():
            log.info("%s %s: no %s, skipped", block, tag, path.name)
            continue
        centres, widths, arrays = _mesh(path)
        if array_name not in arrays:
            log.info("%s %s: no %s array, skipped", block, tag, array_name)
            continue
        depth = arrays.get("depth_below_surface_m")
        if depth is None:
            if centres.shape != scalar_centres.shape or not np.allclose(centres, scalar_centres):
                raise ValueError(
                    f"{block} {tag}: no depth array and its mesh is not the scalar model's, "
                    "so depth below ground cannot be established"
                )
            depth = scalar_arrays["depth_below_surface_m"]
        found, found_masks, lattice, found_facts = _targets_for_model(
            centres=centres,
            widths=widths,
            values=arrays[array_name],
            depth=depth,
            sensitivity=arrays.get("sensitivity"),
            doi=arrays.get("doi_index"),
            doi_threshold=doi_threshold,
            core_depth=core_depth,
            scope=block,
            tag=tag,
            quantity=quantity,
            unit=unit,
            source=f"{block} {tag} inversion",
            prefix=f"{block_prefix(block)}-{tag}-",
            depth_caveat=tg.MAGNETIC_DEPTH_CAVEAT,
        )
        if lattice is None or found_facts is None:
            if found_facts is not None:
                facts[f"{block}:{tag}"] = found_facts
            continue
        support = magnetic_model_support(meta, tag.casefold()).fields()
        qualification: tuple[str, ...] = ()
        if tag == "SCALAR":
            assumption = meta.get("scalar_assumption") or (
                "induced magnetisation along the inducing field (not recorded in the metadata)"
            )
            qualification = (
                f"The scalar model assumes {assumption}: induced magnetisation only; where "
                "remanence matters trust the MVI body.",
            )
        targets.extend(
            replace(
                target,
                acquisition_ids=(f"MAG:{block}",),
                qualification=(*target.qualification, *qualification),
                **support,
            )
            for target in found
        )
        masks.update(found_masks)
        lattices[f"{block}:{tag}"] = lattice
        facts[f"{block}:{tag}"] = found_facts
    return targets, masks, lattices, facts


#: The joint 3-D DC/IP scope, when the campaign folder holds one. Its chargeability bodies are
#: targets in their own right - electrical, so they carry the electrical depth caveat and never
#: the magnetic one - and its overlaps with the 2.5-D zones say where the two inversions agree.
IP3D_SCOPE = "IP_3D"
IP3D_TAG = "IP3D"


def ip3d_targets(deliverables: Path) -> tuple[list, dict, dict, dict]:
    """Chargeability bodies from the joint 3-D inversion, or nothing when it was not run.

    A model that missed its fit or lost its DOI still yields bodies, because they are how the
    failure is inspected, but each one carries the model's decision state with it.
    """

    from mining_pipeline.core.ip.model_support import (
        electrical_model_support,
        recorded_doi_threshold,
    )

    directory = deliverables / "inversion" / IP3D_SCOPE
    model = directory / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu"
    meta_path = directory / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    if not model.is_file() or not meta_path.is_file():
        return [], {}, {}, {}
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    support = electrical_model_support(meta)
    held_threshold = recorded_doi_threshold(meta)
    doi_threshold = held_threshold if held_threshold is not None else float("nan")
    core_depth = float(
        meta.get("depth_core_m") or (meta.get("mesh") or {}).get("depth_core_m", 300.0)
    )
    centres, widths, arrays = _mesh(model)
    core_mask = arrays.get("in_core")
    if core_mask is None and meta.get("footprint_wkt"):
        from shapely import contains_xy, from_wkt

        footprint = from_wkt(meta["footprint_wkt"])
        core_mask = contains_xy(footprint, centres[:, 0], centres[:, 1]).astype(float)
    if core_mask is None and support.eligible:
        support = replace(
            support,
            decision_use="diagnostic_only",
            decision_basis=support.decision_basis
            + " The model records no horizontal core footprint.",
        )
    depth = arrays.get("depth_below_surface_m")
    if depth is None or "chargeability_mv_v" not in arrays:
        return [], {}, {}, {}
    doi = arrays.get("doi_ip_index", arrays.get("doi_index"))
    if support.doi_state != "computed" or held_threshold is None:
        doi = None
    elif doi is None or not np.isfinite(doi).any():
        doi = None
        support = replace(
            support,
            decision_use="diagnostic_only",
            decision_basis=support.decision_basis
            + " Computed IP DOI cells are missing or non-finite; diagnostic extraction has no DOI mask.",
        )
    found, masks, lattice, facts = _targets_for_model(
        centres=centres,
        widths=widths,
        values=arrays["chargeability_mv_v"],
        depth=depth,
        sensitivity=arrays.get("sensitivity"),
        doi=doi,
        doi_threshold=doi_threshold,
        core_depth=core_depth,
        scope=IP3D_SCOPE,
        tag=IP3D_TAG,
        quantity="chargeability",
        unit="mV/V",
        source="joint 3-D DC/IP inversion",
        prefix=f"{IP3D_TAG}-",
        depth_caveat=tg.ELECTRICAL_DEPTH_CAVEAT,
        core_mask=core_mask,
    )
    if facts is None:
        return [], {}, {}, {}
    facts["chargeable_threshold_mv_v"] = meta.get("chargeable_threshold_mv_v")
    facts["lines"] = [line.get("line_id") for line in meta.get("lines", [])]
    facts["model_support"] = support.fields()
    facts["horizontal_core_applied"] = core_mask is not None
    key = f"{IP3D_SCOPE}:{IP3D_TAG}"
    return (
        [
            replace(
                target,
                acquisition_ids=tuple(f"IP:{line_id}" for line_id in facts["lines"] if line_id),
                **support.fields(),
            )
            for target in found
        ],
        masks,
        {key: lattice} if lattice is not None else {},
        {key: facts},
    )


def ip3d_line_geometry(deliverables: Path, data_prefix: str) -> tuple[dict, float, str]:
    """The measured lines of the joint 3-D IP inversion and how far each one senses sideways.

    Lines come from the stations the inversion itself recorded; a model written without them
    falls back to the campaign's IP line support. Returns ``(lines, reach_m, reach_basis)``.
    """

    from shapely.geometry import LineString

    meta_path = (
        deliverables / "inversion" / IP3D_SCOPE / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    )
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    lines: dict[str, object] = {}
    for record in meta.get("lines", ()):
        stations = sorted(
            (
                (float(item["station_m"]), float(item["easting"]), float(item["northing"]))
                for item in (record.get("stations") or ())
                if all(key in item for key in ("station_m", "easting", "northing"))
            ),
        )
        points = [(east, north) for _station, east, north in stations]
        if record.get("line_id") and len(points) >= 2:
            lines[str(record["line_id"])] = LineString(points)
    if not lines:
        from mining_pipeline.core.ip.survey import load_ip_support

        support = load_ip_support(deliverables, data_prefix)
        if support is not None and len(support.lines):
            lines = {
                str(row["line_id"]): row["geometry"]
                for row in support.lines.to_dict("records")
                if row.get("geometry") is not None
            }
    spacing = meta.get("electrode_spacing_m")
    if isinstance(spacing, int | float) and np.isfinite(spacing) and spacing > 0:
        reach = tg.IP_LINE_REACH_SPACINGS * float(spacing)
        basis = (
            f"{tg.IP_LINE_REACH_SPACINGS:g} x the recorded {float(spacing):g} m electrode spacing"
        )
    else:
        reach = tg.IP_LINE_REACH_FALLBACK_M
        basis = "no electrode spacing recorded; three spacings of a 50 m array assumed"
    return lines, reach, basis


def with_ip_line_relations(volume, overlaps, *, lines: dict, reach_m: float, reach_basis: str):
    """Joint 3-D IP bodies with the measured line each rests on, or the gap to the nearest one."""

    agreeing: dict[str, set[str]] = {}
    for item in overlaps:
        if item.volume_target_id and item.line_id:
            agreeing.setdefault(item.volume_target_id, set()).add(item.line_id)
    placed = []
    for target in volume:
        if not target.target_id.startswith(f"{IP3D_TAG}-"):
            placed.append(target)
            continue
        relation, distance, note = tg.ip_line_relation(
            (target.centroid_easting_m, target.centroid_northing_m),
            agreeing_lines=agreeing.get(target.target_id, ()),
            lines=lines,
            reach_m=reach_m,
        )
        qualification = target.qualification
        if relation == "between_lines":
            qualification = (
                *qualification,
                f"Between IP lines the joint inversion is regularisation: {note} ({reach_basis}).",
            )
        elif not relation:
            qualification = (*qualification, f"Line support unassessed: {note}.")
        placed.append(
            replace(
                target,
                ip_line_relation=relation,
                ip_line_distance_m=distance,
                ip_line_relation_note=note,
                qualification=qualification,
            )
        )
    return placed


@dataclass(frozen=True)
class _SectionProcessing:
    targets: list[tg.SectionTarget]
    cells: dict
    geometry: dict
    models: dict
    document: dict


def _section_targets_for(deliverables: Path, data_prefix: str) -> tuple[list, dict, dict]:
    result = _section_processing_for(deliverables, data_prefix)
    return result.targets, result.cells, result.geometry


def _section_processing_for(deliverables: Path, data_prefix: str) -> _SectionProcessing:
    """Chargeable zones from every inverted line, each carrying its own line's decision state.

    Lines are read through the IP package's own loader, which finds each line's products from
    its recorded metadata rather than rebuilding file names here, so a line id the writer
    tokenised differently still resolves.
    """

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.ip.inversion_2d import LINE_LAYER
    from mining_pipeline.core.ip.model_support import (
        electrical_cell_support,
        electrical_model_support,
        recorded_doi_threshold,
    )
    from mining_pipeline.core.ip.storage import read_collection
    from mining_pipeline.core.ip.workflow import load_ip_inversion

    targets: list[tg.SectionTarget] = []
    cells: dict[str, pd.DataFrame] = {}
    geometry: dict[str, object] = {}
    models: dict[str, pd.DataFrame] = {}
    document: dict = {
        "schema": "mining-pipeline.ip-model-coverage.v1",
        "status": "unavailable",
        "lines": [],
        "body_coverage": [],
        "producer": {
            "target_table_sha256": sha256_file(Path(__file__)),
            "target_geometry_sha256": sha256_file(Path(tg.__file__)),
            "versions": {
                "numpy": np.__version__,
                "pandas": pd.__version__,
                "geopandas": gpd.__version__,
            },
        },
        "basis": (
            "Coverage is the finite recovered model-cell domain and separately recorded local "
            "IP DOI support. Positive zones and intersections are separate results. It does not "
            "establish field-survey absence, geological uniqueness or surveyed vertical datum."
        ),
    }
    with read_collection(deliverables, data_prefix, "2D"):
        support = load_ip_inversion(deliverables, data_prefix)
        if support is None or support.geopackage is None:
            log.info("no IP inversion package under %s; no section targets", deliverables)
            return _SectionProcessing(targets, cells, geometry, models, document)
        lines = gpd.read_file(support.geopackage, layer=LINE_LAYER)
        lines["line_id"] = lines["line_id"].astype(str)
        lines = lines.set_index("line_id")
        identities = {
            str(path): {
                "path": str(path),
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
            }
            for path in support.outputs
        }
        metadata_paths = [
            path for path in support.outputs if path.name.endswith("_Metadata_v01.json")
        ]
        exports = {}
        for line, path in zip(support.lines, metadata_paths, strict=True):
            stem = str(path).removesuffix("_Metadata_v01.json")
            source_files = [
                identities[str(support.geopackage)],
                identities[str(path)],
                identities[f"{stem}_Data_v01.parquet"],
                identities[f"{stem}_Model_v01.parquet"],
            ]
            qc = identities.get(f"{stem}_QC_v01.parquet")
            if qc is not None:
                source_files.append(qc)
            exports.setdefault(line.line_id, []).append(
                {
                    "metadata_path": str(path),
                    "line_id": line.line_id,
                    "array": line.array,
                    "source_files": source_files,
                }
            )
        ambiguous = {
            line_id
            for line_id, group in exports.items()
            if len(group) != 1 or int((lines.index == line_id).sum()) != 1
        }
        for line_id in sorted(ambiguous):
            document["lines"].append(
                {
                    "line_id": line_id,
                    "processing_status": "ambiguous",
                    "source_exports": exports[line_id],
                    "source_files": [
                        item for export in exports[line_id] for item in export["source_files"]
                    ],
                    "dimensionality": "2.5-D model plane",
                    "decision_use": "not_assessed",
                    "decision_basis": "Ambiguous line identity: numerical and spatial assessments are withheld; every source export is retained.",
                    "finite_model_cells": None,
                    "supported_model_cells": None,
                    "above_threshold_cells": None,
                    "supported_above_threshold_cells": None,
                    "threshold_mv_v": None,
                    "threshold_bracket_mv_v": None,
                    "threshold_status": "unassessed",
                    "positive_zone_count": None,
                    "positive_status": "unassessed",
                    "model_geometry_status": "unassessed",
                    "model_domain": None,
                    "acquisition_ids": [],
                }
            )
        document["status"] = "loaded"
    for line in support.lines:
        line_id = line.line_id
        if line_id in ambiguous:
            continue
        model = line.cells
        threshold = tg.finite_section_threshold(lines.loc[line_id].get("chargeable_threshold_mv_v"))
        state = electrical_model_support(line.metadata)
        held_threshold = recorded_doi_threshold(line.metadata)
        doi_threshold = (
            held_threshold
            if state.doi_state == "computed" and held_threshold is not None
            else float("nan")
        )
        found = (
            []
            if threshold is None
            else tg.section_targets(
                model,
                line_id=line_id,
                level=threshold,
                quantity="chargeability_mv_v",
                unit="mV/V",
                source=f"{line_id} 2.5-D DC/IP inversion",
                level_basis=(
                    f"{threshold:.2f} mV/V, the line's own chargeable threshold from the "
                    "inversion; bracketed +/-20 % because the zone boundary is a choice"
                ),
                bracket=(threshold * 0.8, threshold * 1.2),
                min_area_m2=MIN_SECTION_AREA_M2,
                doi_threshold=doi_threshold,
                prefix=f"{line_id}-IP",
            )
        )
        held_model = model.copy()
        held_model["decision_supported"] = electrical_cell_support(model, line.metadata)
        models[line_id] = held_model
        finite = tg.finite_section_model_cells(model)
        supported = np.asarray(held_model["decision_supported"], dtype=bool) & finite
        positive = (
            finite & (np.asarray(model["chargeability_mv_v"], dtype=float) >= threshold)
            if threshold is not None
            else None
        )
        domain = {}
        for name in ("easting", "northing", "elevation_m", "along_m", "cell_m"):
            values = model.loc[finite, name].to_numpy(float) if name in model else np.array([])
            values = values[np.isfinite(values)]
            domain[name] = [float(values.min()), float(values.max())] if values.size else None
        document["lines"].append(
            {
                "line_id": line_id,
                "array": line.array,
                "dimensionality": "2.5-D model plane",
                "processing_status": "loaded",
                "source_files": exports[line_id][0]["source_files"],
                "crs": lines.crs.to_string() if lines.crs is not None else None,
                "vertical_datum": line.metadata.get("vertical_datum", "unrecorded"),
                "quantity": "chargeability_mv_v",
                "unit": "mV/V",
                "threshold_mv_v": threshold,
                "threshold_bracket_mv_v": [threshold * 0.8, threshold * 1.2]
                if threshold is not None
                else None,
                "threshold_status": "recorded" if threshold is not None else "unassessed",
                "doi_threshold": held_threshold,
                "finite_model_cells": int(finite.sum()),
                "finite_model_basis": "Finite along_m, elevation_m and chargeability values in the section plane.",
                "model_geometry_status": "complete"
                if tg.section_model_geometry_complete(model, finite)
                else "incomplete",
                "model_domain": domain,
                "supported_model_cells": int(supported.sum()),
                "above_threshold_cells": int(positive.sum()) if positive is not None else None,
                "supported_above_threshold_cells": int((positive & supported).sum())
                if positive is not None
                else None,
                "positive_zone_count": len(found) if threshold is not None else None,
                "positive_status": (
                    "unassessed"
                    if positive is None
                    else (
                        "no_finite_values"
                        if not finite.any()
                        else (
                            "below_threshold"
                            if not positive.any()
                            else ("zones_extracted" if found else "no_qualifying_zone")
                        )
                    )
                ),
                "acquisition_ids": [f"IP:{line_id}"],
                **state.fields(),
            }
        )
        for target in found:
            inside = (
                (model["chargeability_mv_v"] >= target.level)
                & model["along_m"].between(target.along_from_m, target.along_to_m)
                & model["elevation_m"].between(target.elevation_bottom_m, target.elevation_top_m)
            )
            held = model[inside].copy()
            held["decision_supported"] = electrical_cell_support(held, line.metadata)
            cells[target.target_id] = held
        geometry[line_id] = lines.loc[line_id, "geometry"]
        targets.extend(
            replace(target, acquisition_ids=(f"IP:{line_id}",), **state.fields())
            for target in found
        )
        if threshold is None:
            log.info(
                "%s: positive threshold is unrecorded or invalid; model coverage retained", line_id
            )
        else:
            log.info(
                "%s: %d chargeable zones at >= %.2f mV/V (%s)",
                line_id,
                len(found),
                threshold,
                state.decision_use,
            )
    return _SectionProcessing(targets, cells, geometry, models, document)


@dataclass(frozen=True)
class BodyCells:
    """The cells of one contoured body: centre coordinates (easting, northing, elevation) and
    the lattice cell size, so a figure can draw exactly the body a table row measures."""

    target_id: str
    points: np.ndarray
    cell: float


def write_body_archive(path: Path, targets, *, masks: dict, lattices: dict) -> Path:
    """Persist every body's cells so the figures draw what the tables measured.

    A mask lives on its model's lattice; the archive stores each body as the lattice indices
    of its cells with the lattice origin and cell size, which is small and exact. Keyed per
    target: ``<id>/ijk`` (nz, ny, nx order, as the masks are), ``<id>/origin``, ``<id>/cell``.
    """

    arrays: dict[str, np.ndarray] = {}
    for key, (origin, cell, _shape) in lattices.items():
        scope, tag = key.split(":")
        prefix = f"{IP3D_TAG}-" if scope == IP3D_SCOPE else f"{block_prefix(scope)}-{tag}-"
        for target in targets:
            if not target.target_id.startswith(prefix) or target.target_id not in masks:
                continue
            arrays[f"{target.target_id}/ijk"] = np.argwhere(masks[target.target_id]).astype(
                np.int32
            )
            arrays[f"{target.target_id}/origin"] = np.asarray(origin, dtype=float)
            arrays[f"{target.target_id}/cell"] = np.asarray([float(cell)])
    np.savez_compressed(path, **arrays)  # ty: ignore[invalid-argument-type]
    return path


def read_body_archive(path: Path) -> dict[str, BodyCells]:
    """Every body in an archive written by :func:`write_body_archive`, as cell centres."""

    bodies: dict[str, BodyCells] = {}
    with np.load(path) as archive:
        ids = sorted({name.split("/")[0] for name in archive.files})
        for target_id in ids:
            ijk = archive[f"{target_id}/ijk"]
            origin = archive[f"{target_id}/origin"]
            cell = float(archive[f"{target_id}/cell"][0])
            # ijk is (iz, iy, ix); centres follow _axis_centres: origin + (index + 0.5) * cell.
            points = np.column_stack(
                (
                    origin[0] + (ijk[:, 2] + 0.5) * cell,
                    origin[1] + (ijk[:, 1] + 0.5) * cell,
                    origin[2] + (ijk[:, 0] + 0.5) * cell,
                )
            )
            bodies[target_id] = BodyCells(target_id=target_id, points=points, cell=cell)
    return bodies


def target_row(target) -> dict:
    """One target flattened for a table: orientation and bands become columns."""

    record = asdict(target)
    orientation = record.pop("orientation", None)
    if orientation:
        for key, value in orientation.items():
            record[f"orientation_{key}" if key == "basis" else key] = value
        record["shape_class"] = target.orientation.shape_class
    for name, (low, high) in record.pop("bands", {}).items():
        record[f"{name}_low"] = low
        record[f"{name}_high"] = high
    record.pop("not_estimable", None)
    return {
        key: None if isinstance(value, (float, np.floating)) and not np.isfinite(value) else value
        for key, value in record.items()
    }


def write_target_table(
    deliverables: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    epsg: int,
    blocks: tuple[str, ...] | None = None,
) -> TargetTableResult:
    """Interpret one campaign folder's inversions into the target-geometry tables.

    ``deliverables`` is what `magnetics process` wrote; ``blocks`` defaults to every
    ``inversion/block_*`` directory in it. Output file names carry ``data_prefix`` so the
    tables sit beside the campaign's own products under the same name.
    """

    import geopandas as gpd
    import pandas as pd

    deliverables = Path(deliverables)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    interpreted = interpret_campaign(
        deliverables, data_prefix=data_prefix, epsg=epsg, blocks=blocks
    )
    chosen = interpreted.blocks
    volume = interpreted.volume
    masks, lattices, facts = interpreted.masks, interpreted.lattices, interpreted.facts
    ip3d = [target for target in volume if target.target_id.startswith(f"{IP3D_TAG}-")]
    section_processing = interpreted.section_processing
    sections = section_processing.targets
    found_overlaps = interpreted.overlaps

    volume_table = pd.DataFrame([target_row(target) for target in volume])
    section_table = pd.DataFrame([target_row(target) for target in sections])
    overlap_table = pd.DataFrame(
        [asdict(item) for item in found_overlaps],
        columns=list(tg.TargetOverlap.__dataclass_fields__),
    )
    for table in (volume_table, section_table, overlap_table):
        for column in table.columns:
            if column.endswith("acquisition_ids") or column == "qualification":
                table[column] = table[column].map(json.dumps)

    stem = f"{data_prefix}_Target_Geometry"
    archive = write_body_archive(
        output_dir / f"{stem}_Bodies.npz", volume, masks=masks, lattices=lattices
    )
    volume_table.to_csv(output_dir / f"{stem}_3D_Bodies.csv", index=False)
    section_table.to_csv(output_dir / f"{stem}_IP_Sections.csv", index=False)
    overlap_table.to_csv(output_dir / f"{stem}_MVI_IP_Overlap.csv", index=False)

    gpkg = output_dir / f"{stem}.gpkg"
    if gpkg.exists():
        gpkg.unlink()
    if len(volume_table):
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            volume_table,
            geometry=gpd.points_from_xy(
                volume_table["centroid_easting_m"], volume_table["centroid_northing_m"]
            ),
            crs=f"EPSG:{epsg}",
        ).to_file(gpkg, layer="target_body_centroid", driver="GPKG")
    if len(section_table):
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            section_table,
            geometry=gpd.points_from_xy(
                section_table["centroid_easting_m"], section_table["centroid_northing_m"]
            ),
            crs=f"EPSG:{epsg}",
        ).to_file(gpkg, layer="target_ip_zone_centroid", driver="GPKG")

    document = output_dir / f"{stem}.json"
    document.write_text(
        json.dumps(
            {
                "campaign_deliverables": str(deliverables),
                "blocks": list(chosen),
                "ip_3d_included": bool(ip3d),
                "cell_m": CELL_M,
                "bodies_archive": archive.name,
                "interpretable_model_mask": {
                    "sensitivity_percentile": SENSITIVITY_PERCENTILE,
                    "why": (
                        "the campaign's own voxel display cutoff; without it the outer "
                        "padding cells, up to 400 m across, paint over thousands of 25 m "
                        "grid cells and one threshold returns a blob covering the block"
                    ),
                },
                "doi_constrained_fraction_note": (
                    "1.0 for every body of a model whose per_model entry has doi_applied: the "
                    "interpretable-model mask keeps only cells with DOI at or below the "
                    "threshold, so such a body cannot contain an unconstrained cell. It is the "
                    "mask that earns the number, not the body. A model without doi_applied "
                    "was contoured with no DOI mask at all."
                ),
                "decision_use_note": (
                    "decision_use is 'eligible' only when the source model reached its fit "
                    "targets (DC and IP for an electrical model) and its requested DOI could be "
                    "computed; 'diagnostic_only' targets are drawn so the failure can be "
                    "inspected and must not drive a drill or sampling decision. A magnetic "
                    "block recorded before fit statuses existed is judged by its recorded "
                    "misfit, and the MVI model's depth support is never assessed because the "
                    "scalar reference-model DOI does not establish vector-model resolution."
                ),
                "attitude_note": (
                    "shape_class says whether dip and strike are worth reading. At this "
                    "resolution these smooth inversions recover near-equant bodies, so most "
                    "rows are blob-like and their dip/strike are arithmetic on a shape that "
                    "does not support them."
                ),
                "level_percentile": LEVEL_PERCENTILE,
                "bracket_percentiles": list(BRACKET_PERCENTILES),
                "per_model": facts,
                "ip_processing": section_processing.document,
                "what_3d_gives": [
                    "centroid and peak X/Y/Z",
                    "depth to top and bottom below ground",
                    "length, width, true thickness, vertical extent",
                    "strike, dip, dip azimuth, long-axis plunge",
                    "volume",
                ],
                "what_a_single_25d_section_cannot_give": list(tg.SectionTarget.not_estimable),
                "why": tg.SECTION_BLIND,
                "magnetic_depth_caveat": tg.MAGNETIC_DEPTH_CAVEAT,
                "electrical_depth_caveat": tg.ELECTRICAL_DEPTH_CAVEAT,
                "depth_to_top_meaning": tg.DEPTH_TO_TOP_MEANING,
                "ip_3d_note": IP3D_NOTE,
                "ip_3d_line_reach": {
                    "reach_m": interpreted.ip_line_reach_m,
                    "basis": interpreted.ip_line_reach_basis,
                },
                "bodies": [target_row(target) for target in volume],
                "ip_zones": [target_row(target) for target in sections],
                "overlaps": [asdict(item) for item in found_overlaps],
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return TargetTableResult(
        output_dir=output_dir,
        document=document,
        bodies=len(volume_table),
        zones=len(section_table),
        overlaps=len(overlap_table),
        blocks=chosen,
    )


IP3D_NOTE = (
    "IP3D-* bodies are chargeability from the joint 3-D DC/IP inversion, masked the same way as "
    "the magnetic bodies. Each carries ip_line_relation: on_line where a 2.5-D zone of the same "
    "readings agrees, beside_line within three electrode spacings of a measured line but with no "
    "agreeing zone, and between_lines beyond that, where the joint model is regularisation "
    "rather than measurement. Overlaps with the 2.5-D zones are consistency between two "
    "inversions of the same readings, not independent corroboration."
)


@dataclass(frozen=True)
class CampaignTargets:
    """Every interpreted body and zone of one campaign folder, before anything is written."""

    blocks: tuple[str, ...]
    volume: list
    masks: dict
    lattices: dict
    facts: dict
    section_processing: _SectionProcessing
    overlaps: list
    ip_line_reach_m: float
    ip_line_reach_basis: str

    def body_cells(self) -> dict[str, BodyCells]:
        """Each body's cells as centre coordinates, exactly as the tables measured them."""

        cells: dict[str, BodyCells] = {}
        for key, (origin, cell, _shape) in self.lattices.items():
            scope, tag = key.split(":")
            prefix = f"{IP3D_TAG}-" if scope == IP3D_SCOPE else f"{block_prefix(scope)}-{tag}-"
            for target in self.volume:
                mask = self.masks.get(target.target_id)
                if not target.target_id.startswith(prefix) or mask is None:
                    continue
                ijk = np.argwhere(mask)
                points = np.column_stack(
                    (
                        origin[0] + (ijk[:, 2] + 0.5) * cell,
                        origin[1] + (ijk[:, 1] + 0.5) * cell,
                        origin[2] + (ijk[:, 0] + 0.5) * cell,
                    )
                )
                cells[target.target_id] = BodyCells(target.target_id, points, float(cell))
        return cells


def interpret_campaign(
    deliverables: Path,
    *,
    data_prefix: str,
    epsg: int,
    blocks: tuple[str, ...] | None = None,
) -> CampaignTargets:
    """Contour every inverted block and the joint IP model, and relate them to the IP lines."""

    deliverables = Path(deliverables)
    chosen = tuple(blocks) if blocks else discover_blocks(deliverables)
    if not chosen:
        raise ValueError(f"no inverted blocks under {deliverables / 'inversion'}")

    volume: list[tg.VolumeTarget] = []
    masks: dict[str, np.ndarray] = {}
    lattices: dict[str, tuple] = {}
    facts: dict[str, dict] = {}
    for block in chosen:
        found, block_masks, block_lattices, block_facts = _volume_targets_for(deliverables, block)
        volume.extend(found)
        masks.update(block_masks)
        lattices.update(block_lattices)
        facts.update(block_facts)

    ip3d, ip3d_masks, ip3d_lattices, ip3d_facts = ip3d_targets(deliverables)
    volume.extend(ip3d)
    masks.update(ip3d_masks)
    lattices.update(ip3d_lattices)
    facts.update(ip3d_facts)

    section_processing = _section_processing_for(deliverables, data_prefix)
    sections, section_cells, line_geometry = (
        section_processing.targets,
        section_processing.cells,
        section_processing.geometry,
    )

    found_overlaps: list[tg.TargetOverlap] = []
    body_coverage: list[dict] = []
    for key, (origin, cell, shape) in lattices.items():
        scope, tag = key.split(":")
        prefix = f"{IP3D_TAG}-" if scope == IP3D_SCOPE else f"{block_prefix(scope)}-{tag}-"
        subset = [target for target in volume if target.target_id.startswith(prefix)]
        found_overlaps.extend(
            tg.overlaps_with_sections(
                subset,
                sections,
                masks=masks,
                origin=origin,
                cell=cell,
                shape=shape,
                section_cells=section_cells,
                line_geometry=line_geometry,
            )
        )
        body_coverage.extend(
            tg.section_model_coverage(
                subset,
                masks=masks,
                origin=origin,
                cell=cell,
                shape=shape,
                line_models=section_processing.models,
                line_facts=section_processing.document["lines"],
                comparison_crs=f"EPSG:{epsg}",
            )
        )
    for record in body_coverage:
        record["qualifying_overlap_count"] = (
            None
            if record.get("positive_status") == "unassessed"
            else sum(
                item.volume_target_id == record["volume_target_id"]
                and item.line_id == record["line_id"]
                and item.decision_use == "eligible"
                for item in found_overlaps
            )
        )
    section_processing.document["body_coverage"] = body_coverage

    lines, reach, reach_basis = ip3d_line_geometry(deliverables, data_prefix)
    volume = with_ip_line_relations(
        volume, found_overlaps, lines=lines, reach_m=reach, reach_basis=reach_basis
    )
    return CampaignTargets(
        blocks=chosen,
        volume=volume,
        masks=masks,
        lattices=lattices,
        facts=facts,
        section_processing=section_processing,
        overlaps=found_overlaps,
        ip_line_reach_m=reach,
        ip_line_reach_basis=reach_basis,
    )
