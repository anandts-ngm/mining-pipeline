"""Where to put the next rock chip, from the evidence lines that agree on the same ground.

Three different things were measured over Khetsuu Khutul, and each is blind in a way the others
are not. Magnetic vector inversion sees magnetite at depth but cannot say what metal is with it.
Laboratory assays say exactly which elements are present but only at the points somebody already
hammered. Drone imagery sees iron-oxide staining across the whole surface but cannot see a metre
down, nor tell a gossan from red rock. A target that only one of them likes is a hypothesis; a
target all three like, on ground nobody has sampled, is where the next chip belongs.

**Coincidence is ranked before strength.** A cell where three lines agree outranks a cell where
one line screams, because the lines tend to fail in different ways: imagery is fooled by red
sediment, magnetics by a barren dyke, a single assay by a lucky grain. Agreement between methods is
worth more than intensity within one, and ranking by a weighted sum would hide that behind a number
whose units mean nothing. The agreement is still heuristic. The lines are not independent: shared
geology and acquisition conditions can correlate them, so a count of agreeing lines is neither a
probability nor a calibrated confidence.

**Absence is not evidence.** A line that could not see a place says nothing about it, and that is
different from a line that looked and found background. Every candidate therefore carries how
many lines *could have spoken* there alongside how many did: two of two agreeing is a better
target than two of three, and neither is "66% prospective".

**Nothing here invents a grade.** The output ranks ground to visit, with each line's own measured
value beside it and the reason in words. It does not estimate metal content, and a site is worth
sampling precisely because the answer is not yet known.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.spatial.vector_io import to_target_crs

__all__ = [
    "DEFAULT_CELL_M",
    "SampleTargets",
    "rank_targets",
    "write_sample_targets",
]

#: Working cell, metres. Matched to the terrain and the magnetic model rather than the imagery:
#: a target is ground to walk to, and pretending to centimetres would be false precision.
DEFAULT_CELL_M = 25.0

#: How far an assayed sample still speaks for the ground around it. Beyond this a chip says
#: nothing about the next hillside; rock-chip geochemistry is not a halo measurement.
SAMPLE_INFLUENCE_M = 150.0

#: A candidate nearer than this to an existing sample is testing ground already tested.
ALREADY_SAMPLED_M = 50.0

#: Smallest cluster of agreeing cells worth walking to, in cells.
MIN_CLUSTER_CELLS = 2

#: How far a magnetic body's evidence reaches at surface. A body is modelled at depth and its
#: surface expression is displaced by the dip of the source and the inclination of the field, so
#: demanding that a chip sit exactly over a voxel would reject the very geometry magnetics has.
MAGNETIC_BODY_REACH_M = 100.0

#: Minimum body fraction inside the scalar reference-model DOI. This screens spatial support;
#: it is not an independent estimate of vector-model depth resolution.
MIN_DOI_CONSTRAINED_FRACTION = 0.5

#: Carried on every marker, so the caveat stays with a site when it is copied out of the table.
MARKER_QUALIFICATION = (
    "Interpreted evidence, not measured geology - a place to sample, not a result; "
    "line agreement is heuristic"
)

QUALIFICATIONS = (
    "Evidence agreement is heuristic; shared geology and acquisition conditions can correlate "
    "the lines, so a count of agreeing lines is neither a probability nor a calibrated "
    "confidence.",
    "Interpreted evidence, not measured geology - every marker is a place to sample, not a result.",
)


@dataclass(frozen=True)
class SampleTargets:
    """Ranked sites, the evidence behind each, and what could not be judged."""

    table: Any
    cell_m: float
    lines_available: tuple[str, ...]
    metadata: dict[str, Any]


def _read_raster_on(grid, path, *, target_epsg: int):
    """Sample a raster onto the working grid, returning NaN where it does not reach."""

    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    xmin, ymin, xmax, ymax, cell = grid
    width = max(1, int(round((xmax - xmin) / cell)))
    height = max(1, int(round((ymax - ymin) / cell)))
    from rasterio.transform import from_origin

    transform = from_origin(xmin, ymax, cell, cell)
    out = np.full((height, width), np.nan, dtype="float32")
    with rasterio.open(path) as raster:
        source_crs = raster.crs
        reproject(
            source=rasterio.band(raster, 1),
            destination=out,
            src_transform=raster.transform,
            src_crs=source_crs,
            dst_transform=transform,
            dst_crs=f"EPSG:{target_epsg}",
            dst_nodata=np.nan,
            resampling=Resampling.average,
        )
        if raster.nodata is not None:
            out[np.isclose(out, raster.nodata)] = np.nan
    return out, transform


def _projected_bounds(path: Path, target_epsg: int) -> tuple[float, float, float, float]:
    """A raster's extent in the project CRS, so mixed-CRS sources share one working box."""

    import rasterio
    from rasterio.warp import transform_bounds

    with rasterio.open(path) as raster:
        if raster.crs is None:
            raise ValueError(f"{Path(path).name} declares no CRS; its extent cannot be placed")
        if raster.crs.to_epsg() == target_epsg:
            return tuple(raster.bounds)
        return tuple(transform_bounds(raster.crs, f"EPSG:{target_epsg}", *raster.bounds))


def _support_on(grid, paths, *, target_epsg: int):
    """Where the given rasters, or polygon layers, say a line looked; ``None`` when not supplied.

    An anomaly layer is only where a line found something. Where it looked and found background
    is a different fact, and only a coverage source can supply it.
    """

    import geopandas as gpd
    import numpy as np

    from mining_pipeline.core.spatial.vector_io import to_target_crs

    supported = None
    for path in (Path(p) for p in paths):
        if path.suffix.casefold() in {".tif", ".tiff", ".vrt", ".img"}:
            values, _transform = _read_raster_on(grid, path, target_epsg=target_epsg)
            covered = np.isfinite(values)
        else:
            frame = to_target_crs(gpd.read_file(path), target_epsg)
            covered = np.isfinite(_rasterise_polygons(grid, frame, target_epsg=target_epsg))
        supported = covered if supported is None else supported | covered
    return supported


def _rasterise_polygons(grid, frame, *, target_epsg: int, value_column: str | None = None):
    """Burn polygons onto the working grid; NaN outside them."""

    import numpy as np
    from rasterio.features import rasterize
    from rasterio.transform import from_origin

    xmin, ymin, xmax, ymax, cell = grid
    width = max(1, int(round((xmax - xmin) / cell)))
    height = max(1, int(round((ymax - ymin) / cell)))
    transform = from_origin(xmin, ymax, cell, cell)
    if frame is None or len(frame) == 0:
        return np.full((height, width), np.nan, dtype="float32")
    if frame.crs is not None and frame.crs.to_epsg() != target_epsg:
        frame = frame.to_crs(epsg=target_epsg)
    shapes = [
        (geometry, float(row[value_column]) if value_column else 1.0)
        for geometry, (_, row) in zip(frame.geometry, frame.iterrows(), strict=False)
        if geometry is not None and not geometry.is_empty
    ]
    if not shapes:
        return np.full((height, width), np.nan, dtype="float32")
    burned = rasterize(
        shapes, out_shape=(height, width), transform=transform, fill=np.nan, dtype="float32"
    )
    return burned


def _sample_influence(grid, points, *, target_epsg: int, value_column: str):
    """Strength of the nearest anomalous sample, fading out to ``SAMPLE_INFLUENCE_M``.

    A chip speaks for the outcrop it came off, not for the whole hill, so its influence is capped
    rather than interpolated across the licence.
    """

    import numpy as np
    from scipy.spatial import cKDTree  # ty: ignore[unresolved-import]

    xmin, ymin, xmax, ymax, cell = grid
    width = max(1, int(round((xmax - xmin) / cell)))
    height = max(1, int(round((ymax - ymin) / cell)))
    strength = np.full((height, width), np.nan, dtype="float32")
    distance = np.full((height, width), np.inf, dtype="float32")
    if points is None or len(points) == 0:
        return strength, distance

    frame = points
    if frame.crs is not None and frame.crs.to_epsg() != target_epsg:
        frame = frame.to_crs(epsg=target_epsg)
    xs = np.arange(width) * cell + xmin + cell / 2.0
    ys = ymax - (np.arange(height) * cell + cell / 2.0)
    gx, gy = np.meshgrid(xs, ys)
    cells = np.column_stack([gx.ravel(), gy.ravel()])

    located = np.column_stack([frame.geometry.x.to_numpy(), frame.geometry.y.to_numpy()])
    tree = cKDTree(located)
    nearest_distance, nearest_index = tree.query(cells)
    distance = nearest_distance.reshape(height, width).astype("float32")

    values = frame[value_column].to_numpy(float)
    near = nearest_distance <= SAMPLE_INFLUENCE_M
    flat = np.full(len(cells), np.nan, dtype="float32")
    flat[near] = values[nearest_index[near]]
    return flat.reshape(height, width), distance


def rank_targets(
    *,
    magnetic,
    ferric,
    geochemical,
    sample_distance,
    grid,
    magnetic_fence: float,
    ferric_fence: float,
    geochemical_fence: float,
):
    """Cluster the cells where two or more evidence lines agree and rank the clusters.

    Each line contributes a boolean "this is anomalous here" and, separately, whether it could
    speak here at all. The rank is the number agreeing, then the summed normalised strength, so
    that intensity breaks ties within a level of agreement but never outranks it.
    """

    import numpy as np
    from scipy import ndimage

    xmin, ymin, xmax, ymax, cell = grid

    layers = {
        "magnetics": (magnetic, magnetic_fence),
        "ferric oxide": (ferric, ferric_fence),
        "geochemistry": (geochemical, geochemical_fence),
    }
    agree = np.zeros(magnetic.shape, dtype="int16")
    spoke = np.zeros(magnetic.shape, dtype="int16")
    strength = np.zeros(magnetic.shape, dtype="float32")
    for values, fence in layers.values():
        observed = np.isfinite(values)
        spoke += observed.astype("int16")
        if not np.isfinite(fence):
            continue
        hot = observed & (values > fence)
        agree += hot.astype("int16")
        # Normalised so the three lines, in different units, contribute comparably.
        span = np.nanmax(values) - fence if np.isfinite(np.nanmax(values)) else 0.0
        if span > 0:
            strength += np.where(hot, (values - fence) / span, 0.0).astype("float32")

    candidates = agree >= 2
    if not candidates.any():
        return [], agree, spoke

    labels, count = ndimage.label(candidates)
    rows = []
    for label in range(1, count + 1):
        mask = labels == label
        cells = int(mask.sum())
        if cells < MIN_CLUSTER_CELLS:
            continue
        # The site is the best cell in the cluster, not its centroid: a geologist walks to the
        # best exposure, and a centroid can land on ground no line actually liked. Best means the
        # broadest agreement first and strength only within it, the same order the clusters are
        # ranked by, so two loud lines cannot hide three agreeing ones next to them.
        broadest = mask & (agree == agree[mask].max())
        flat = np.where(broadest, strength, -np.inf)
        index = np.unravel_index(int(np.argmax(flat)), flat.shape)
        easting = xmin + (index[1] + 0.5) * cell
        northing = ymax - (index[0] + 0.5) * cell
        rows.append(
            {
                "easting": float(easting),
                "northing": float(northing),
                "lines_agreeing": int(agree[index]),
                "lines_available": int(spoke[index]),
                "strength": float(strength[index]),
                "area_m2": float(cells * cell * cell),
                "magnetic_value": float(magnetic[index]),
                "ferric_value": float(ferric[index]),
                "geochemical_value": float(geochemical[index]),
                "nearest_sample_m": float(sample_distance[index]),
            }
        )
    rows.sort(key=lambda row: (row["lines_agreeing"], row["strength"]), reverse=True)
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
    return rows, agree, spoke


def _publish_targets(output_dir, stem, table, frame, metadata):
    import json
    import shutil
    from tempfile import TemporaryDirectory

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.datasets.directory_transaction import install_directory
    from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value

    owned = {f"{stem}.{suffix}" for suffix in ("csv", "gpkg", "json")}

    def unrelated_files(root):
        files = {}
        directories = [root]
        while directories:
            for path in directories.pop().iterdir():
                if path.is_symlink() or path.is_junction():
                    raise ValueError("sampling output contains a linked file or directory")
                if path.is_dir():
                    directories.append(path)
                elif path.relative_to(root).parts[0] not in owned:
                    files[path.relative_to(root).as_posix()] = sha256_file(path)
        return files

    previous_unrelated = unrelated_files(output_dir)
    with TemporaryDirectory(dir=output_dir.parent, prefix=".sampling-stage-") as temporary:
        staging = Path(temporary) / "products"
        staging.mkdir()
        for existing in output_dir.iterdir():
            if existing.name in owned:
                continue
            target = staging / existing.name
            if existing.is_dir():
                shutil.copytree(existing, target, symlinks=True)
            else:
                shutil.copy2(existing, target, follow_symlinks=False)

        frame.to_file(staging / f"{stem}.gpkg", layer="rock_chip_target", driver="GPKG")
        table.to_csv(staging / f"{stem}.csv", index=False)
        metadata["products"] = {
            name: {"sha256": sha256_file(staging / name), "rows": len(table)}
            for name in (f"{stem}.csv", f"{stem}.gpkg")
        }
        metadata["generation_id"] = sha256_value(metadata["products"])
        (staging / f"{stem}.json").write_text(
            json.dumps(metadata, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )

        def verify(root):
            recorded = json.loads((root / f"{stem}.json").read_text(encoding="utf-8"))
            for name, identity in recorded["products"].items():
                if identity["sha256"] != sha256_file(root / name):
                    raise ValueError("sampling product hash does not match its generation")
            csv = pd.read_csv(root / f"{stem}.csv")
            spatial = gpd.read_file(root / f"{stem}.gpkg", layer="rock_chip_target")
            if not len(csv) == len(spatial) == recorded["targets"]:
                raise ValueError("sampling product counts disagree")
            if spatial.crs != frame.crs:
                raise ValueError("sampling product CRS changed during publication")

        def unchanged(root):
            if unrelated_files(root) != previous_unrelated:
                raise ValueError("unrelated sampling-folder files changed during publication")

        install_directory(staging, output_dir, verify, validate_destination=unchanged)


def write_sample_targets(
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    magnetic_raster: Path | None = None,
    magnetic_bodies: Path | None = None,
    ferric_polygons: Path | None = None,
    sample_points: Path | None = None,
    boundary=None,
    cell_m: float = DEFAULT_CELL_M,
    sample_strength_column: str = "anomaly_strength",
    ferric_support: Sequence[Path] = (),
    magnetic_support: Sequence[Path] = (),
) -> SampleTargets:
    """Fuse the available evidence lines and write ranked rock-chip sites.

    Every input is optional because a licence rarely has all of them, and the output says which
    lines were present rather than pretending to a three-way coincidence built from two.

    ``ferric_support`` and ``magnetic_support`` say where an anomaly-only line actually looked:
    the ferric index rasters, the magnetic survey coverage. Inside them a cell with no anomaly is
    background the line reported; outside them, and without them, it is silence. Ferric polygons
    now arrive from outside the pipeline (drone imagery is processed elsewhere), so their support
    is whatever the delivery declares and is never guessed from file names.
    """

    import geopandas as gpd
    import numpy as np

    from mining_pipeline.config import _portable_component
    from mining_pipeline.core.geochemistry.geochem import background_fence

    _portable_component(data_prefix)
    output_dir = Path(output_dir)
    if any(path.is_symlink() or path.is_junction() for path in (output_dir, *output_dir.parents)):
        raise ValueError("sampling output path contains a linked file or directory")
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{data_prefix}_Rock_Chip_Targets"

    # The working extent is whatever the evidence covers, intersected with the licence. Every
    # source is taken into the project CRS before its extent, buffer or grid is used, because a
    # box built from mixed native coordinates covers ground none of them describe.
    bounds: list[tuple[float, float, float, float]] = []
    if magnetic_raster is not None and Path(magnetic_raster).is_file():
        bounds.append(_projected_bounds(Path(magnetic_raster), target_epsg))
    for path in (*ferric_support, *magnetic_support):
        if Path(path).suffix.casefold() in {".tif", ".tiff", ".vrt", ".img"}:
            bounds.append(_projected_bounds(Path(path), target_epsg))
    bodies_frame = None
    body_qualification = {"supplied": 0, "eligible": 0, "excluded": 0, "reasons": []}
    if magnetic_bodies is not None and Path(magnetic_bodies).is_file():
        bodies_frame = to_target_crs(gpd.read_file(magnetic_bodies), target_epsg)
        from mining_pipeline.core.model_support import ModelSupport

        states = [ModelSupport.from_fields(row) for row in bodies_frame.to_dict("records")]
        eligible = np.asarray([state.eligible for state in states], dtype=bool)
        body_qualification = {
            "supplied": len(states),
            "eligible": int(eligible.sum()),
            "excluded": int((~eligible).sum()),
            "reasons": sorted({state.decision_basis for state in states if not state.eligible}),
        }
        bodies_frame = bodies_frame.loc[eligible].copy()
        if "doi_constrained_fraction" in bodies_frame.columns:
            from mining_pipeline.core.magnetics.model_quality import doi_support_mask

            kept = doi_support_mask(
                bodies_frame["doi_constrained_fraction"],
                minimum_fraction=MIN_DOI_CONSTRAINED_FRACTION,
            )
            bodies_frame = bodies_frame.loc[kept].copy()
        if len(bodies_frame):
            bodies_frame["geometry"] = bodies_frame.geometry.buffer(MAGNETIC_BODY_REACH_M)
            bounds.append(tuple(bodies_frame.total_bounds))
    ferric_frame = None
    if ferric_polygons is not None and Path(ferric_polygons).is_file():
        ferric_frame = to_target_crs(gpd.read_file(ferric_polygons), target_epsg)
        if len(ferric_frame):
            bounds.append(tuple(ferric_frame.total_bounds))
    points_frame = None
    if sample_points is not None and Path(sample_points).is_file():
        points_frame = to_target_crs(gpd.read_file(sample_points), target_epsg)
        if len(points_frame):
            bounds.append(tuple(points_frame.total_bounds))
    if not bounds:
        raise ValueError("no evidence layer was supplied; there is nothing to fuse")

    xmin = min(b[0] for b in bounds)
    ymin = min(b[1] for b in bounds)
    xmax = max(b[2] for b in bounds)
    ymax = max(b[3] for b in bounds)
    licence = None
    if boundary is not None and len(boundary):
        licence = to_target_crs(boundary, target_epsg)
        bx = licence.total_bounds
        xmin, ymin = max(xmin, bx[0]), max(ymin, bx[1])
        xmax, ymax = min(xmax, bx[2]), min(ymax, bx[3])
    grid = (xmin, ymin, xmax, ymax, cell_m)
    width = max(1, int(round((xmax - xmin) / cell_m)))
    height = max(1, int(round((ymax - ymin) / cell_m)))
    # The licence polygon itself, not its bounding box, decides which cells may hold a site; a
    # concave licence or one with a hole would otherwise propose ground outside it.
    inside = (
        np.isfinite(_rasterise_polygons(grid, licence, target_epsg=target_epsg))
        if licence is not None
        else np.ones((height, width), dtype=bool)
    )

    available: list[str] = []
    magnetic = np.full((height, width), np.nan, dtype="float32")
    magnetic_from_bodies = False
    if bodies_frame is not None and len(bodies_frame):
        value_column = "level" if "level" in bodies_frame.columns else None
        magnetic = _rasterise_polygons(
            grid, bodies_frame, target_epsg=target_epsg, value_column=value_column
        )
        magnetic_from_bodies = True
        available.append("magnetics")
    elif magnetic_raster is not None and Path(magnetic_raster).is_file():
        magnetic, _ = _read_raster_on(grid, magnetic_raster, target_epsg=target_epsg)
        available.append("magnetics")
    ferric = _rasterise_polygons(
        grid,
        ferric_frame,
        target_epsg=target_epsg,
        value_column=(
            "ferric_index_max"
            if ferric_frame is not None and "ferric_index_max" in ferric_frame.columns
            else None
        ),
    )
    if ferric_frame is not None and len(ferric_frame):
        available.append("ferric oxide")
    geochemical = np.full((height, width), np.nan, dtype="float32")
    sample_distance = np.full((height, width), np.inf, dtype="float32")
    if points_frame is not None and len(points_frame):
        column = sample_strength_column
        if column not in points_frame.columns:
            raise ValueError(f"sample points carry no {column!r} column to rank on")
        geochemical, sample_distance = _sample_influence(
            grid, points_frame, target_epsg=target_epsg, value_column=column
        )
        available.append("geochemistry")

    def fence_of(values):
        finite = values[np.isfinite(values)]
        if finite.size < 8:
            return float("nan")
        shift = float(np.nanmin(finite))
        offset = 1.0 - shift if shift <= 0 else 0.0
        fence, _reason = background_fence(finite + offset, ceiling_ppm=1e12)
        return float(fence - offset) if fence is not None else float("nan")

    # An inverted body is already the campaign's own anomaly; being inside one is the evidence.
    magnetic_fence = (
        float(np.nextafter(np.float32(np.nanmin(magnetic)), np.float32(-np.inf)))
        if magnetic_from_bodies and np.isfinite(magnetic).any()
        else fence_of(magnetic)
    )
    # A ferric polygon is already the campaign's own anomaly; any cell inside one is anomalous.
    ferric_fence = float(np.nanmin(ferric)) - 1e-6 if np.isfinite(ferric).any() else float("nan")
    # Likewise a located sample only contributes where it was itself flagged anomalous.
    geochemical_fence = 0.0 if np.isfinite(geochemical).any() else float("nan")

    support: dict[str, str] = {}
    for name, values, fence, paths, anomaly_layer in (
        ("ferric oxide", ferric, ferric_fence, ferric_support, ferric_frame is not None),
        ("magnetics", magnetic, magnetic_fence, magnetic_support, bodies_frame is not None),
    ):
        if not anomaly_layer:
            continue
        looked = _support_on(grid, paths, target_epsg=target_epsg) if paths else None
        if looked is None:
            if name in available:
                support[name] = (
                    "anomaly polygons only; ground outside them is silent, not background"
                )
            continue
        # Background is any finite value below the fence: it adds to what spoke and never to
        # what agreed. Imagery that looked everywhere and found nothing still spoke.
        values[~np.isfinite(values) & looked] = fence - 1.0 if np.isfinite(fence) else 0.0
        if name not in available:
            available.append(name)
        support[name] = f"coverage from {len(paths)} source(s); outside an anomaly is background"
    for values in (magnetic, ferric, geochemical):
        values[~inside] = np.nan

    rows, agree, spoke = rank_targets(
        magnetic=magnetic,
        ferric=ferric,
        geochemical=geochemical,
        sample_distance=sample_distance,
        grid=grid,
        magnetic_fence=magnetic_fence,
        ferric_fence=ferric_fence,
        geochemical_fence=geochemical_fence,
    )

    import pandas as pd

    schema = {
        "easting": "float64",
        "northing": "float64",
        "lines_agreeing": "int64",
        "lines_available": "int64",
        "strength": "float64",
        "area_m2": "float64",
        "magnetic_value": "float64",
        "ferric_value": "float64",
        "geochemical_value": "float64",
        "nearest_sample_m": "float64",
        "rank": "int64",
    }
    table = pd.DataFrame(rows, columns=list(schema)).astype(schema)
    # Carry the nearest assay's identity and its elements onto the target, so the marker says what
    # was actually found near it rather than making a reader join two layers to find out.
    if len(table) and points_frame is not None and len(points_frame):
        assayed = points_frame
        if assayed.crs is not None and assayed.crs.to_epsg() != target_epsg:
            assayed = assayed.to_crs(epsg=target_epsg)
        anomalous = assayed
        if "anomalous_count" in assayed.columns:
            anomalous = assayed[assayed["anomalous_count"] > 0]
        if len(anomalous):
            identities, elements = [], []
            for easting, northing in zip(table["easting"], table["northing"], strict=False):
                separation = anomalous.geometry.distance(
                    gpd.points_from_xy([easting], [northing])[0]
                )
                nearest = anomalous.loc[separation.idxmin()]
                identities.append(str(nearest.get("sample_id", "")))
                elements.append(str(nearest.get("elements_found", "")))
            table["nearest_sample_id"] = identities
            table["nearest_sample_elements"] = elements
    table["already_sampled"] = table["nearest_sample_m"] <= ALREADY_SAMPLED_M
    table["rationale"] = pd.Series(
        [
            f"{row.lines_agreeing:.0f} of {row.lines_available:.0f} evidence lines agree here"
            + (
                f"; nearest existing sample {row.nearest_sample_m:.0f} m"
                if np.isfinite(cast(float, row.nearest_sample_m))
                else "; no sample nearby"
            )
            + (
                f" carrying {row.nearest_sample_elements}"
                if getattr(row, "nearest_sample_elements", "")
                else ""
            )
            for row in table.itertuples()
        ],
        index=table.index,
        dtype="string",
    )
    table["qualification"] = pd.Series(MARKER_QUALIFICATION, index=table.index, dtype="string")
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        table,
        geometry=gpd.points_from_xy(table["easting"], table["northing"]),
        crs=f"EPSG:{target_epsg}",
    )

    metadata = {
        "evidence_lines_available": available,
        "cell_m": cell_m,
        "targets": int(len(table)),
        "targets_three_line": int((table["lines_agreeing"] >= 3).sum()) if len(table) else 0,
        "targets_on_unsampled_ground": int((~table["already_sampled"]).sum()) if len(table) else 0,
        "magnetic_fence": magnetic_fence if np.isfinite(magnetic_fence) else None,
        "magnetic_evidence": "inverted bodies" if magnetic_from_bodies else "gridded raster",
        "magnetic_body_reach_m": MAGNETIC_BODY_REACH_M if magnetic_from_bodies else None,
        "min_doi_constrained_fraction": (
            MIN_DOI_CONSTRAINED_FRACTION if magnetic_from_bodies else None
        ),
        "sample_influence_m": SAMPLE_INFLUENCE_M,
        "ranking": (
            "agreement between evidence lines first, summed normalised strength second; "
            "a weighted single score is deliberately not produced"
        ),
        "qualifications": list(QUALIFICATIONS),
        "absence_note": (
            "lines_available counts the lines that could have spoken at a site; a line that did "
            "not reach it is silent, not negative"
        ),
        "support": support,
        "licence_mask": "licence polygon" if licence is not None else "none supplied",
        "magnetic_body_qualification": body_qualification,
        "evidence_grid": {
            "inside_licence_cells": int(inside.sum()),
            "cells_with_two_or_more_lines_agreeing": int((agree >= 2).sum()),
            "minimum_cluster_cells": MIN_CLUSTER_CELLS,
            "lines": {
                name: {
                    "supported_cells": int(np.isfinite(values).sum()),
                    "anomalous_cells": int((np.isfinite(values) & (values > fence)).sum())
                    if np.isfinite(fence)
                    else 0,
                    "fence": fence if np.isfinite(fence) else None,
                }
                for name, values, fence in (
                    ("magnetics", magnetic, magnetic_fence),
                    ("ferric oxide", ferric, ferric_fence),
                    ("geochemistry", geochemical, geochemical_fence),
                )
            },
        },
    }
    _publish_targets(output_dir, stem, table, frame, metadata)
    return SampleTargets(
        table=table, cell_m=cell_m, lines_available=tuple(available), metadata=metadata
    )
