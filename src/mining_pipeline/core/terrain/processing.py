"""Separate calibrated terrain products, local derivatives and datum-qualified comparisons."""

from __future__ import annotations

import math
import tempfile
from itertools import combinations
from pathlib import Path
from typing import Annotated, Any, Literal

import numpy as np
import rasterio
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from pyproj import CRS, Transformer
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    QuantityDeclaration,
    ScientificPrerequisiteError,
    canonical_parameters,
)
from mining_pipeline.core.methodology import DemProcessingProfile, load_phase02_processing_contract
from mining_pipeline.core.spatial import raster_writers
from mining_pipeline.core.terrain import drone_survey, global_dem
from mining_pipeline.strict_json import dump_json, load_json

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
#: A hillshade names its illumination azimuth in whole degrees (``hillshade_045``) and a local
#: relief model its window radius in metres (``lrm_300m``), spelled as the terrain stack writes them.
Derivative = Annotated[
    str,
    StringConstraints(
        pattern=r"^(slope|aspect|curvature_profile|curvature_plan|tpi|tri|roughness"
        r"|hillshade_(?:[0-2]\d\d|3[0-5]\d)|lrm_(?:0[1-9]|[1-9]\d+)m)$"
    ),
]
ROLES = {
    "COPERNICUS_GLO30": "regional_dsm",
    "GEDTM30": "modelled_ground_geomorphology",
    "ALOS_AW3D30": "independent_comparison",
    "DRONE_DTM": "local_ground",
    "DRONE_DSM": "local_surface",
}
LIMITATION = (
    "Terrain supports geomorphology and placement; it is not mineralisation evidence. "
    "DSM, estimated ground and surveyed terrain remain separate; differences are not accuracy "
    "estimates without independent ground truth. Resampling does not improve native support."
)


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("derivatives", check_fields=False)
    @classmethod
    def _unique_derivatives(cls, value):
        if value is not None and len(value) != len(set(value)):
            raise ValueError("terrain derivatives must be unique")
        return value


class TerrainSource(_Spec):
    id: Identifier
    path: Path
    product_id: Literal["COPERNICUS_GLO30", "GEDTM30", "ALOS_AW3D30", "DRONE_DTM", "DRONE_DSM"]
    declaration: dict[str, Any] | Path
    resolution_m: Positive | None = None
    derivatives: list[Derivative] | None = None


class _DatumShift(_Spec):
    offset_m: float
    source_datum: str
    target_datum: str
    uncertainty_m: Annotated[float, Field(ge=0)]


class _OffsetVerification(_DatumShift):
    status: Literal["verified"]
    crs: str
    bounds: tuple[float, float, float, float]


class VerticalOffset(_DatumShift):
    basis: Annotated[str, StringConstraints(min_length=1)]
    verification_path: Path
    verification_sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class Comparison(_Spec):
    reference: Identifier
    candidate: Identifier
    vertical_offset: VerticalOffset | None = None


class TerrainHydrology(_Spec):
    source: Identifier
    contour_interval_m: Positive = 20.0
    contour_resolution_m: Positive | None = None
    stream_threshold_cells: Annotated[int, Field(ge=1)] = 1000
    min_basin_area_ha: Annotated[float, Field(ge=0)] = 25.0
    #: Source terrain routed beyond the delivered area, so streams and catchments that cross its
    #: edge carry the ground draining into it. Contours and drainage are then cut to the area;
    #: a catchment that reaches into it is kept whole with the fraction lying inside.
    context_buffer_m: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.0


class TerrainProcessing(_Spec):
    target_crs: str
    sources: Annotated[list[TerrainSource], Field(min_length=1)]
    resolution_m: Positive = 30.0
    bounds: tuple[float, float, float, float] | None = None
    boundary: Path | None = None
    comparisons: list[Comparison] | None = None
    hydrology: TerrainHydrology | None = None
    workers: Annotated[int, Field(ge=1)] | None = None
    profile: Literal["essentials", "all"] = "essentials"
    derivatives: list[Derivative] | None = None


def _resolve(path: Path | str, base: Path) -> Path:
    path = Path(path)
    return (path if path.is_absolute() else base / path).resolve()


def _declaration(source: TerrainSource, base: Path) -> dict:
    metadata = (
        load_json(_resolve(source.declaration, base))
        if isinstance(source.declaration, Path)
        else source.declaration
    )
    if not isinstance(metadata, dict):
        raise ValueError("terrain source declaration must be an object")
    if metadata.get("product_id") != source.product_id:
        raise ScientificPrerequisiteError("terrain source product does not match its declaration")
    return metadata


def source_paths(spec: dict, *, base: Path) -> tuple[Path, ...]:
    settings = TerrainProcessing.model_validate(spec)
    found = []
    if settings.boundary is not None:
        from mining_pipeline.core.spatial.sidecars import find_sidecars

        boundary = _resolve(settings.boundary, base)
        if not boundary.is_file():
            raise FileNotFoundError(boundary)
        found.extend((boundary, *find_sidecars(boundary)))
    for source in settings.sources:
        path = _resolve(source.path, base)
        found.extend(global_dem.source_files(path))
        if global_dem.contract_path(path).is_file():
            found.append(global_dem.contract_path(path))
        if isinstance(source.declaration, Path):
            found.append(_resolve(source.declaration, base))
        metadata = _declaration(source, base)
        for asset in metadata.get("related_assets", []):
            related = _resolve(asset["path"], path.parent)
            if sha256_file(related) != asset["sha256"]:
                raise ValueError("terrain related source changed")
            found.append(related)
        control = metadata.get("control", {})
        if control.get("report_path"):
            report = _resolve(control["report_path"], base)
            if sha256_file(report) != control.get("report_sha256"):
                raise ValueError("drone control report changed or has no declared hash")
            found.append(report)
    for comparison in settings.comparisons or ():
        if comparison.vertical_offset:
            evidence = comparison.vertical_offset
            path = _resolve(evidence.verification_path, base)
            if sha256_file(path) != evidence.verification_sha256:
                raise ValueError("vertical transformation verification changed")
            record = _OffsetVerification.model_validate(load_json(path))
            if any(
                getattr(record, key) != getattr(evidence, key)
                for key in ("source_datum", "target_datum", "offset_m", "uncertainty_m")
            ):
                raise ScientificPrerequisiteError(
                    "vertical offset verification must establish the declared transformation"
                )
            found.append(path)
    return tuple(dict.fromkeys(found))


def _profile(source: TerrainSource, metadata: dict) -> DemProcessingProfile:
    if source.product_id in global_dem.PRODUCTS:
        return next(
            profile
            for profile in load_phase02_processing_contract().dem_profiles
            if profile.product_id == source.product_id
        )
    if not metadata.get("product_version") or not metadata.get("source_record_locator"):
        raise ScientificPrerequisiteError("drone terrain needs source version and record locator")
    if metadata.get("elevation_unit") != "m":
        raise ScientificPrerequisiteError("drone elevation declaration must use metres")
    return DemProcessingProfile(
        profile_id=f"{source.product_id.lower()}-declared-v1",
        product_id=source.product_id,
        surface_type=metadata["surface_type"],
        native_resolution_m=metadata["native_resolution_m"],
        nominal_resolution_m=metadata["native_resolution_m"],
        vertical_datum=metadata.get("vertical_datum", "unknown"),
        source_qualification="Drone source retains its declared support, controls and vertical datum.",
        clip_buffer_m=1,
        raster_derivatives=True,
        vector_hydrology=False,
        sink_treatment="not-applied",
        rationale="Local terrain products do not replace regional or independent terrain sources.",
    )


def _grid(bounds, resolution):
    left, bottom, right, top = bounds
    if not np.isfinite(bounds).all() or right <= left or top <= bottom:
        raise ScientificPrerequisiteError(
            "terrain processing bounds must have positive finite area"
        )
    left, top = math.floor(left / resolution) * resolution, math.ceil(top / resolution) * resolution
    width, height = math.ceil((right - left) / resolution), math.ceil((top - bottom) / resolution)
    return from_origin(left, top, resolution, resolution), width, height


def _intersect(first, second):
    return (
        max(first[0], second[0]),
        max(first[1], second[1]),
        min(first[2], second[2]),
        min(first[3], second[3]),
    )


def _raster_profile(crs, transform, width, height):
    return {
        "driver": "GTiff",
        "count": 1,
        "dtype": "float32",
        "nodata": np.nan,
        "crs": crs,
        "transform": transform,
        "width": width,
        "height": height,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "compress": "DEFLATE",
        "predictor": 3,
    }


def _area(settings, boundary, margin_m=0.0):
    """The declared bounds and boundary's extent, widened by ``margin_m``; None covers the source."""

    area = settings.bounds
    if boundary is not None:
        area = boundary.bounds if area is None else _intersect(area, boundary.bounds)
    if area is None:
        return None
    left, bottom, right, top = area
    return (left - margin_m, bottom - margin_m, right + margin_m, top + margin_m)


def _stage(source: Path, destination: Path, *, settings, resolution, area=None, boundary=None):
    """Warp ``source`` onto the grid over ``area`` and keep only cells inside ``boundary``."""

    with rasterio.open(source) as original:
        global_dem.validate_terrain_source(original)
        if original.crs is None or original.count != 1:
            raise ScientificPrerequisiteError("terrain requires one georeferenced elevation band")
        source_crs = CRS(original.crs)
        horizontal = source_crs.sub_crs_list[0] if source_crs.is_compound else source_crs
        bounds = transform_bounds(horizontal, settings.target_crs, *original.bounds, densify_pts=21)
        if area is not None:
            bounds = _intersect(bounds, area)
        transform, width, height = _grid(bounds, resolution)
        profile = _raster_profile(settings.target_crs, transform, width, height)
        with (
            raster_writers.warp_source(original) as view,
            WarpedVRT(
                view,
                src_crs=horizontal,
                crs=settings.target_crs,
                transform=transform,
                width=width,
                height=height,
                dtype="float32",
                nodata=np.nan,
                resampling=Resampling.bilinear,
            ) as warped,
            rasterio.open(destination, "w", **profile) as output,
        ):
            raster_writers.copy_metadata(original, output, grid_changed=True)
            for _, window in output.block_windows(1):
                values = warped.read(1, masked=True, window=window)
                if boundary is not None:
                    from rasterio.features import geometry_mask

                    inside = geometry_mask(
                        [boundary.__geo_interface__],
                        out_shape=values.shape,
                        transform=output.window_transform(window),
                        invert=True,
                    )
                    values = np.ma.array(values, mask=np.ma.getmaskarray(values) | ~inside)
                raster_writers.write_masked(output, values, window=window)
        transformer = Transformer.from_crs(horizontal, settings.target_crs, always_xy=True)
        points = [
            original.transform * p
            for p in (
                (original.width / 2, original.height / 2),
                (original.width / 2 + 1, original.height / 2),
                (original.width / 2, original.height / 2 + 1),
            )
        ]
        projected = np.array([transformer.transform(*p) for p in points])
        return tuple(float(np.linalg.norm(projected[i] - projected[0])) for i in (1, 2))


def _drone_qualification(metadata, *, native_resolution, supplied_resolution, output_resolution):
    control = metadata.get("control", {})
    reasons = []
    if metadata.get("vertical_datum") in {None, "unknown", "unrecorded"}:
        reasons.append("drone vertical datum is unresolved")
    if control.get("status") != "pass" or not control.get("report_path"):
        reasons.append("independent drone control validation is unavailable")
    if (
        not isinstance(control.get("independent_checkpoints"), int)
        or control["independent_checkpoints"] < 3
    ):
        reasons.append("at least three independent surveyed checkpoints are required")
    for axis in ("horizontal", "vertical"):
        measured, limit = control.get(f"{axis}_rmse_m"), control.get(f"maximum_{axis}_rmse_m")
        if (
            not all(
                isinstance(v, int | float) and math.isfinite(v) and v >= 0
                for v in (measured, limit)
            )
            or measured > limit
        ):
            reasons.append(f"{axis} control RMSE does not meet a declared acceptance bound")
    support = max(native_resolution, *supplied_resolution, output_resolution)
    if support >= 30:
        reasons.append("drone source does not provide finer than 30 m support on this output grid")
    return {
        "preferred_for_local_features": not reasons,
        "effective_support_m": support,
        "limitations": reasons,
    }


def _stack_options(keys):
    """Hillshade azimuths and local-relief radii named by the requested derivatives."""

    azimuths = tuple(float(key[10:]) for key in keys if key.startswith("hillshade_"))
    radii = tuple(float(key[4:-1]) for key in keys if key.startswith("lrm_"))
    return azimuths, radii


def _output_resolution(
    source: TerrainSource, settings: TerrainProcessing, profile: DemProcessingProfile
) -> float:
    resolution = source.resolution_m or (
        profile.native_resolution_m
        if source.product_id.startswith("DRONE_")
        else settings.resolution_m
    )
    if resolution is None:
        raise ScientificPrerequisiteError(f"{source.id}: no native terrain resolution is declared")
    return resolution


def _requested(source: TerrainSource, settings: TerrainProcessing) -> list[str] | None:
    return source.derivatives if source.derivatives is not None else settings.derivatives


def _method(key):
    if key.startswith("lrm_"):
        return f"Local relief: elevation minus its mean over a {key[4:-1]} m radius square window"
    return f"Horn/Zevenbergen-Thorne terrain operator: {key}; complete observed neighbourhood"


def _products(elevation, source, role, destinations):
    products = [
        {
            "name": f"{source.id}:elevation",
            "path": str(elevation),
            "contract": str(global_dem.contract_path(elevation)),
            "quantity": "elevation",
            "evidence_role": "terrain_support",
            "role": role,
        }
    ]
    for key, path in destinations.items():
        quantity = global_dem.derivative_quantity(
            key.replace("curvature_profile", "profile_curvature").replace(
                "curvature_plan", "plan_curvature"
            )
        )
        global_dem.bind_terrain_derivative(elevation, path, quantity=quantity, method=_method(key))
        products.append(
            {
                "name": f"{source.id}:{key}",
                "path": str(path),
                "contract": str(global_dem.contract_path(path)),
                "quantity": quantity,
                "evidence_role": "terrain_support",
                "role": role,
            }
        )
    return products


def _compare(comparison, records, output, base):
    reference, candidate = records[comparison.reference], records[comparison.candidate]
    datum, candidate_datum = reference["vertical_datum"], candidate["vertical_datum"]
    facts = {
        "reference": comparison.reference,
        "candidate": comparison.candidate,
        "quantity": "candidate_minus_reference_elevation_m",
        "surface_types": [reference["surface_type"], candidate["surface_type"]],
        "status": "blocked",
    }
    offset = comparison.vertical_offset
    if datum in {None, "unknown"} or candidate_datum in {None, "unknown"}:
        return {**facts, "reason": "vertical datum is unresolved"}, None
    if datum != candidate_datum and offset is None:
        return {
            **facts,
            "reason": "vertical datums differ; a verified transformation is required",
        }, None
    if offset is not None and (
        offset.source_datum != candidate_datum or offset.target_datum != datum
    ):
        raise ScientificPrerequisiteError(
            "verified vertical offset does not match comparison datums"
        )
    shift = offset.offset_m if offset is not None else 0.0
    path = output / f"{comparison.candidate}_minus_{comparison.reference}.tif"
    count, total, squares, low, high = 0, 0.0, 0.0, math.inf, -math.inf
    with rasterio.open(reference["path"]) as first, rasterio.open(candidate["path"]) as second:
        resolution = max(*first.res, *second.res)
        bounds = _intersect(first.bounds, second.bounds)
        if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            return {**facts, "reason": "terrain products have no common spatial coverage"}, None
        if offset is not None:
            verification = _OffsetVerification.model_validate(
                load_json(_resolve(offset.verification_path, base))
            )
            coverage = verification.bounds
            if (
                CRS(verification.crs) != CRS(first.crs)
                or coverage[0] > bounds[0]
                or coverage[1] > bounds[1]
                or coverage[2] < bounds[2]
                or coverage[3] < bounds[3]
            ):
                raise ScientificPrerequisiteError(
                    "vertical offset verification does not cover the comparison area and CRS"
                )
        transform, width, height = _grid(bounds, resolution)
        profile = _raster_profile(first.crs, transform, width, height)
        with (
            WarpedVRT(
                first,
                crs=first.crs,
                transform=transform,
                width=width,
                height=height,
                nodata=np.nan,
                dtype="float64",
                resampling=Resampling.average,
            ) as a,
            WarpedVRT(
                second,
                crs=first.crs,
                transform=transform,
                width=width,
                height=height,
                nodata=np.nan,
                dtype="float64",
                resampling=Resampling.average,
            ) as b,
            rasterio.open(path, "w", **profile) as destination,
        ):
            destination.set_band_unit(1, "m")
            destination.update_tags(
                comparison="candidate minus reference; separate surfaces; no averaging across sources",
                vertical_offset_m=shift,
            )
            for _, window in destination.block_windows(1):
                first_values = (
                    a.read(1, masked=True, window=window) * first.scales[0] + first.offsets[0]
                )
                second_values = (
                    b.read(1, masked=True, window=window) * second.scales[0] + second.offsets[0]
                )
                difference = np.ma.masked_invalid(second_values + shift - first_values)
                raster_writers.write_masked(
                    destination, difference.astype("float32"), window=window
                )
                values = difference.compressed()
                if len(values):
                    count += len(values)
                    total += float(values.sum())
                    squares += float(values @ values)
                    low, high = min(low, float(values.min())), max(high, float(values.max()))
    facts.update(
        status="completed",
        valid_cells=count,
        mean_difference_m=total / count if count else None,
        rms_difference_m=math.sqrt(squares / count) if count else None,
        minimum_difference_m=low if count else None,
        maximum_difference_m=high if count else None,
        resolution_m=resolution,
        vertical_offset=offset.model_dump(mode="json") if offset else None,
        interpretation=LIMITATION,
    )
    parent = global_dem.read_terrain_contract(Path(reference["path"]))
    other = global_dem.read_terrain_contract(Path(candidate["path"]))
    assert parent is not None and other is not None
    assets = [
        HashedAsset(
            name="reference_terrain",
            sha256=sha256_file(Path(reference["path"])),
            path=reference["path"],
        ),
        HashedAsset(
            name="candidate_terrain",
            sha256=sha256_file(Path(candidate["path"])),
            path=candidate["path"],
        ),
    ]
    if offset:
        assets.append(
            HashedAsset(
                name="vertical_offset_verification",
                sha256=offset.verification_sha256,
                path=str(_resolve(offset.verification_path, base)),
            )
        )
    contract = parent.model_copy(
        update={
            "family": "terrain_comparison",
            "quantities": (QuantityDeclaration(name="elevation_difference", unit="m"),),
            "provenance": parent.provenance.model_copy(
                update={
                    "source_components": tuple(assets),
                    "payloads": (
                        HashedAsset(
                            name="elevation_difference", path=path.name, sha256=sha256_file(path)
                        ),
                    ),
                    "parameters_json": canonical_parameters(
                        {
                            "comparison": facts,
                            "parent_contracts": [parent.fingerprint(), other.fingerprint()],
                        }
                    ),
                }
            ),
        }
    )
    declaration = Path(str(path) + ".scientific.json")
    declaration.write_text(contract.model_dump_json(indent=2) + "\n", encoding="utf8")
    return facts, {
        "name": path.stem,
        "path": str(path),
        "contract": str(declaration),
        "quantity": "elevation_difference",
        "evidence_role": "terrain_support",
        "role": "independent_comparison",
    }


def _hydrology(request, records, output, *, settings, boundary):
    from shapely.geometry import box

    from mining_pipeline.core.terrain.hydrology import (
        HydrologyParams,
        build_hydrology,
        find_whitebox,
    )

    record = records[request.source]
    tool = find_whitebox()
    if tool is None:
        return {
            "status": "blocked",
            "reason": "WhiteboxTools is not provisioned; no download attempted",
        }, []
    folder = output / request.source / "hydrology"
    params = HydrologyParams(**request.model_dump(exclude={"source", "context_buffer_m"}))
    area = _area(settings, boundary)
    dem, cut = Path(record["path"]), None
    if request.context_buffer_m and area is not None:
        folder.mkdir(parents=True, exist_ok=True)
        dem = folder / "context_elevation.tif"
        _stage(
            Path(record["source"]),
            dem,
            settings=settings,
            resolution=record["output_resolution_m"],
            area=_area(settings, boundary, request.context_buffer_m),
        )
        cut = boundary if boundary is not None else box(*area)
    frames = build_hydrology(dem, folder, wbt=tool, params=params)
    if cut is not None:
        contours, drainage, watersheds = frames
        watersheds = watersheds[watersheds.intersects(cut)].copy()
        watersheds["inside_fraction"] = (
            watersheds.geometry.intersection(cut).area / watersheds.geometry.area
        ).round(4)
        frames = (contours.clip(cut), drainage.clip(cut), watersheds)
    products = []
    for name, frame in zip(("contours", "drainage", "watersheds"), frames, strict=True):
        path = folder / f"{name}.gpkg"
        frame.to_file(path, layer=name, driver="GPKG")
        products.append(
            {
                "name": f"{request.source}:{name}",
                "path": str(path),
                "quantity": name,
                "evidence_role": "terrain_support",
                "role": record["role"],
            }
        )
    return {
        "status": "completed",
        "source": request.source,
        "surface_type": record["surface_type"],
        "parameters": request.model_dump(mode="json"),
        "limitations": "Conditional DEM drainage; no field validation of catchments or connectivity.",
    }, products


def _derive(source, record, keys, destinations, settings, boundary, base):
    """Write the requested derivatives on the delivered elevation's cells.

    When the delivered area is cut from a larger source, each neighbourhood is read from the
    source's own terrain beyond the cut, so only cells whose window leaves the source itself
    lose a derivative.
    """

    azimuths, radii = _stack_options(keys)
    elevation = Path(record["path"])
    area = _area(settings, boundary)
    with tempfile.TemporaryDirectory(prefix="terrain-context-") as scratch:
        surface, grid = elevation, None
        if area is not None:
            resolution = record["output_resolution_m"]
            halo = drone_survey.terrain_stack_halo_cells(keys, resolution, lrm_radii_m=radii)
            surface, grid = Path(scratch) / "context_elevation.tif", elevation
            source_path = _resolve(source.path, base)
            _stage(
                source_path,
                surface,
                settings=settings,
                resolution=resolution,
                area=_area(settings, boundary, halo * resolution),
            )
            global_dem.bind_terrain_product(
                source_path,
                surface,
                profile=_profile(source, record["source_declaration"]),
                source_metadata=record["source_declaration"],
                processing_parameters={"role": "neighbourhood context for derivatives"},
            )
        drone_survey.write_terrain_stack(
            surface,
            destinations,
            azimuths=azimuths,
            lrm_radii_m=radii,
            workers=settings.workers,
            grid=grid,
        )


def process(spec: dict, output_dir: Path, *, base: Path) -> dict:
    settings = TerrainProcessing.model_validate(spec)
    crs = CRS(settings.target_crs)
    if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2]):
        raise ScientificPrerequisiteError("terrain processing requires a projected metric CRS")
    ids = [source.id for source in settings.sources]
    if len(ids) != len(set(ids)):
        raise ValueError("terrain source IDs must be unique")
    if settings.hydrology and settings.hydrology.source not in ids:
        raise ValueError("hydrology must name a declared terrain source")
    comparisons = settings.comparisons
    if comparisons is None:
        comparisons = (
            [Comparison(reference=a, candidate=b) for a, b in combinations(ids, 2)]
            if settings.profile == "all"
            else []
        )
    if any(
        c.reference not in ids or c.candidate not in ids or c.reference == c.candidate
        for c in comparisons
    ):
        raise ValueError("terrain comparisons must name two different declared sources")
    for source in settings.sources:
        resolution = _output_resolution(
            source, settings, _profile(source, _declaration(source, base))
        )
        _, radii = _stack_options(_requested(source, settings) or ())
        if any(radius < resolution for radius in radii):
            raise ScientificPrerequisiteError(
                f"{source.id}: a local relief radius must span at least one {resolution:g} m cell"
            )
    source_files = source_paths(spec, base=base)
    boundary, boundary_files = None, ()
    if settings.boundary is not None:
        import geopandas as gpd

        from mining_pipeline.core.spatial.sidecars import find_sidecars

        boundary_path = _resolve(settings.boundary, base)
        frame = gpd.read_file(boundary_path)
        if frame.crs is None or frame.empty or not frame.geometry.is_valid.all():
            raise ScientificPrerequisiteError(
                "terrain boundary needs valid geometry and a declared CRS"
            )
        boundary = frame.to_crs(settings.target_crs).geometry.union_all()
        if boundary.is_empty or boundary.area <= 0:
            raise ScientificPrerequisiteError("terrain boundary must enclose a positive area")
        boundary_files = (boundary_path, *find_sidecars(boundary_path))
    output = Path(output_dir).resolve()
    if any(path == output or path.is_relative_to(output) for path in source_files):
        raise ValueError("terrain outputs must be separate from immutable source files")
    output.mkdir(parents=True, exist_ok=True)
    products, records, limitations = [], {}, [LIMITATION]
    for source in settings.sources:
        metadata = _declaration(source, base)
        profile = _profile(source, metadata)
        folder = output / source.id
        folder.mkdir(exist_ok=True)
        elevation = folder / "elevation.tif"
        resolution = _output_resolution(source, settings, profile)
        source_path = _resolve(source.path, base)
        supplied = _stage(
            source_path,
            elevation,
            settings=settings,
            resolution=resolution,
            area=_area(settings, boundary),
            boundary=boundary,
        )
        global_dem.bind_terrain_product(
            source_path,
            elevation,
            profile=profile,
            source_metadata=metadata,
            processing_parameters={
                "resampling": "bilinear stored values, original scale/offset retained",
                "resolution_m": resolution,
                "bounds": list(settings.bounds) if settings.bounds is not None else None,
                "boundary": str(_resolve(settings.boundary, base)) if settings.boundary else None,
                "boundary_mask": "cell centre inside declared polygon"
                if boundary is not None
                else None,
            },
            processing_sources=boundary_files,
        )
        records[source.id] = {
            "id": source.id,
            "path": str(elevation),
            "source": str(source_path),
            "source_sha256": sha256_file(source_path),
            "product_id": source.product_id,
            "role": ROLES[source.product_id],
            "surface_type": profile.surface_type,
            "vertical_datum": profile.vertical_datum,
            "native_resolution_m": profile.native_resolution_m,
            "supplied_resolution_m": supplied,
            "output_resolution_m": resolution,
            "source_declaration": metadata,
        }
        if source.product_id.startswith("DRONE_"):
            records[source.id]["local_qualification"] = _drone_qualification(
                metadata,
                native_resolution=profile.native_resolution_m,
                supplied_resolution=supplied,
                output_resolution=resolution,
            )
    priority = {
        "GEDTM30": 1,
        "COPERNICUS_GLO30": 2,
        "ALOS_AW3D30": 3,
        "DRONE_DTM": 4,
        "DRONE_DSM": 5,
    }
    primary = min(
        records,
        key=lambda key: (
            0
            if records[key]["product_id"] == "DRONE_DTM"
            and records[key].get("local_qualification", {}).get("preferred_for_local_features")
            else priority[records[key]["product_id"]],
            records[key]["output_resolution_m"],
            key,
        ),
    )
    for source in settings.sources:
        elevation = Path(records[source.id]["path"])
        requested = _requested(source, settings)
        keys = (
            requested
            if requested is not None
            else (
                list(drone_survey.terrain_stack_keys(azimuths=(315.0,), lrm_radii_m=()))
                if settings.profile == "all"
                else ["slope", "hillshade_315"]
                if source.id == primary
                else []
            )
        )
        destinations = {key: elevation.parent / f"{key}.tif" for key in keys}
        if destinations:
            _derive(source, records[source.id], keys, destinations, settings, boundary, base)
        products.extend(_products(elevation, source, ROLES[source.product_id], destinations))
        records[source.id]["derivatives"] = list(keys)
    comparison_facts = []
    for comparison in comparisons:
        facts, product = _compare(comparison, records, output, base)
        comparison_facts.append(facts)
        if product is not None:
            products.append(product)
        else:
            limitations.append(
                f"{comparison.candidate} versus {comparison.reference}: {facts['reason']}"
            )
    hydrology = None
    if settings.hydrology is not None:
        hydrology, vectors = _hydrology(
            settings.hydrology, records, output, settings=settings, boundary=boundary
        )
        products.extend(vectors)
        if hydrology["status"] != "completed":
            limitations.append(hydrology["reason"])
    result = {
        "profile": settings.profile,
        "default_derivative_source": primary,
        "products": products,
        "sources": list(records.values()),
        "comparisons": comparison_facts,
        "hydrology": hydrology,
        "preferred_local_sources": [
            key
            for key, value in records.items()
            if value.get("local_qualification", {}).get("preferred_for_local_features")
        ],
        "limitations": limitations,
    }
    (output / "Terrain_Processing.json").write_text(dump_json(result), encoding="utf8")
    return result
