"""Canonical satellite raster publication shared by optical and thermal adapters."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Literal, cast

from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.run_artifacts import (
    canonical_relative_path,
    require_regular_file_under,
)
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificProvenance,
    SoftwareVersion,
    SpatialDeclaration,
    UncertaintyDeclaration,
    canonical_parameters,
)
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralProcessing,
    bind_spectral_processing,
    read_spectral_processing,
)

#: The NDVI above which a pixel is vegetation, not exposed ground, and is left out of the
#: geological products: the ASTER VNIR quality flag (bit 2), the Sentinel-2 vegetation mask and
#: the mineral-system mapping's ASTER mask (the owner's decision of 11 November 2026: one cut-off
#: everywhere). The processing standard states it for each operation that masks vegetation
#: (``vegetation_ndvi``); this value applies only where a caller states none.
VEGETATION_NDVI = 0.3


class NoUsableData(ValueError):
    """A valid acquisition has no observed, qualified pixels in the requested area."""


def h5py_module(reader: str):
    """h5py, which native HDF5 satellite readers need and the ``satellite`` extra installs."""

    try:
        import h5py
    except ImportError as exc:
        raise ValueError(f"{reader} requires the satellite extra (h5py)") from exc
    return h5py


def select_products(spec: dict, available, essentials) -> set[str]:
    """Resolve requested outputs before their pixel reads; absent profile preserves direct calls."""
    available = set(available)
    profile = spec.get("product_profile", "all")
    if profile not in {"all", "essentials"}:
        raise ValueError("product_profile must be all or essentials")
    requested = spec.get("products")
    if requested is not None:
        if (
            not isinstance(requested, list)
            or not requested
            or any(not isinstance(name, str) for name in requested)
        ):
            raise ValueError("products must be a nonempty list of product names")
        requested = cast(list[str], requested)
        if len(set(requested)) != len(requested) or set(requested) - available:
            raise ValueError(
                f"unknown or repeated requested products: {sorted(set(requested) - available)}"
            )
        return set(requested)
    return available if profile == "all" else set(essentials)


def resolve_path(value: str | Path, *, base: Path) -> Path:
    path = Path(value)
    return (path if path.is_absolute() else base / path).resolve()


def metric_sampling(crs, transform, width: int, height: int) -> tuple[float, float]:
    """Conservative metric affine spacing sampled at scene corners and centre."""
    import math

    from pyproj import CRS

    reference = CRS(crs)
    if reference.is_projected:
        x_unit, y_unit = (axis.unit_conversion_factor for axis in reference.axis_info[:2])
        result = (
            math.hypot(transform.a * x_unit, transform.d * y_unit),
            math.hypot(transform.b * x_unit, transform.e * y_unit),
        )
    elif reference.is_geographic:
        geod = reference.get_geod()
        if geod is None:
            raise ValueError("geographic CRS has no ellipsoid for metric sampling")
        spacings = []
        for column, row in (
            (0.5, 0.5),
            (width - 0.5, 0.5),
            (0.5, height - 0.5),
            (width - 0.5, height - 0.5),
            (width / 2, height / 2),
        ):
            centre = transform * (column, row)
            across, down = transform * (column + 1, row), transform * (column, row + 1)
            spacings.append((abs(geod.inv(*centre, *across)[2]), abs(geod.inv(*centre, *down)[2])))
        result = tuple(max(spacing[axis] for spacing in spacings) for axis in (0, 1))
    else:
        raise ValueError("satellite sampling requires a projected or geographic CRS")
    if not all(math.isfinite(value) and value > 0 for value in result):
        raise ValueError("satellite grid does not establish finite metric sampling")
    return result[0], result[1]


def windows(width: int, height: int, *, tile_size: int = 256) -> Iterator:
    from rasterio.windows import Window

    if not 1 <= tile_size <= 1024 or width < 1 or height < 1:
        raise ValueError("positive raster dimensions and a tile size in 1..1024 are required")
    for row in range(0, height, tile_size):
        for column in range(0, width, tile_size):
            yield Window.from_slices(
                (row, min(row + tile_size, height)), (column, min(column + tile_size, width))
            )


def publish_product(
    path: Path,
    *,
    processing: SpectralProcessing,
    sources: Sequence[Path],
    name: str,
    unit: str,
    native_resolution_m: float,
    parameters: dict,
    evidence_role: str,
    evidence_kind: Literal["observation", "derived", "interpretation"] = "derived",
    uncertainty: UncertaintyDeclaration | None = None,
    additional_payloads: Sequence[Path] = (),
    reader_paths: Sequence[Path] = (),
    source_hashes: Mapping[str, str] | None = None,
) -> dict:
    """Bind a finished raster and its auxiliary payloads to the existing scientific contract."""
    import math

    import rasterio
    from pyproj import CRS

    path = Path(path).resolve()
    source_paths = tuple(dict.fromkeys(Path(source).resolve() for source in sources))
    if not source_paths or not all(source.is_file() for source in source_paths):
        raise ValueError("every satellite source must exist when its contract is published")
    if path in source_paths or not math.isfinite(native_resolution_m) or native_resolution_m <= 0:
        raise ValueError("satellite output must differ from its sources and declare native support")
    with rasterio.open(path) as raster:
        if raster.crs is None or raster.transform.is_identity or raster.transform.determinant == 0:
            raise ValueError("satellite output requires an established nondegenerate georeference")
        grid = {
            "crs": raster.crs.to_wkt(),
            "transform": list(raster.transform)[:6],
            "width": raster.width,
            "height": raster.height,
            "count": raster.count,
        }
        horizontal_unit = (
            "degree" if CRS(raster.crs).is_geographic else CRS(raster.crs).axis_info[0].unit_name
        )
    assets = tuple(
        HashedAsset(
            name=f"source-{index:03}-{source.name}",
            path=str(source),
            sha256=source_hashes[str(source)] if source_hashes is not None else sha256_file(source),
        )
        for index, source in enumerate(source_paths)
    )
    payloads = tuple(dict.fromkeys((path, *(Path(p).resolve() for p in additional_payloads))))
    if any(p.parent != path.parent for p in payloads):
        raise ValueError("satellite companion payloads must be beside the main raster")
    stages = {stage.name: stage.status for stage in processing.stages}
    contract = ScientificDatasetContract(
        family="satellite",
        representation="raster",
        evidence_kind=evidence_kind,
        quantities=(
            QuantityDeclaration(
                name=name, unit=unit, uncertainty=uncertainty or UncertaintyDeclaration()
            ),
        ),
        spatial=SpatialDeclaration(
            source_crs=grid["crs"],
            processing_crs=grid["crs"],
            coordinate_convention="Raster affine maps pixel edges to x,y; values represent pixel centres",
            horizontal_unit=horizontal_unit,
            native_resolution=(float(native_resolution_m),) * 2,
            support_kind="grid",
        ),
        quality=QualityDeclaration(
            validity_fields=("finite_data", "raster_nodata"),
            support_fields=("native_resolution_m",),
            support_status="recorded",
            decision_qualification="diagnostic_only",
            data_validation="conditional",
            limitations=processing.limitations,
        ),
        acquisition_ids=(processing.acquisition_time or source_paths[0].stem,),
        provenance=ScientificProvenance(
            source_id=sha256_value({asset.name: asset.sha256 for asset in assets}),
            source_components=assets,
            payloads=tuple(
                HashedAsset(name=p.name, path=p.name, sha256=sha256_file(p)) for p in payloads
            ),
            reader_code=tuple(
                HashedAsset(name=p.name, sha256=sha256_file(p))
                for p in dict.fromkeys((Path(__file__), *reader_paths))
            ),
            software=(SoftwareVersion(name="rasterio", version=rasterio.__version__),),
            parameters_json=canonical_parameters(
                {
                    **parameters,
                    "grid": grid,
                    "evidence_role": evidence_role,
                    "quality_mask_status": stages.get("quality_mask", "unrecorded"),
                }
            ),
        ),
    )
    contract = bind_spectral_processing(contract, processing)
    contract_path = path.with_suffix(".contract.json")
    contract_path.write_text(contract.model_dump_json(indent=2), encoding="utf8")
    return {
        "path": str(path),
        "contract": str(contract_path),
        "name": name,
        "quantity": processing.output_quantity,
        "evidence_role": evidence_role,
        "sha256": sha256_file(path),
        "contract_sha256": sha256_file(contract_path),
    }


def verify_product(record: dict) -> ScientificDatasetContract:
    """Verify recorded bytes and grid before a published product enters evidence processing."""
    import rasterio

    path, contract_path = Path(record["path"]), Path(record["contract"])
    for candidate, expected in (
        (path, record["sha256"]),
        (contract_path, record["contract_sha256"]),
    ):
        if sha256_file(candidate) != expected:
            raise ValueError(f"satellite product identity changed: {candidate.name}")
    contract = ScientificDatasetContract.model_validate_json(
        contract_path.read_text(encoding="utf8")
    )
    processing = read_spectral_processing(contract)
    if processing.output_quantity != record["quantity"]:
        raise ValueError("satellite product quantity disagrees with its contract")
    main_bound = False
    for asset in contract.provenance.payloads:
        if not asset.path:
            raise ValueError("satellite payload lacks a path")
        payload = require_regular_file_under(
            contract_path.parent,
            contract_path.parent / canonical_relative_path(asset.path),
            description="satellite payload",
        )
        if sha256_file(payload) != asset.sha256:
            raise ValueError("satellite companion payload identity or location changed")
        main_bound |= payload == path.resolve()
    if not main_bound:
        raise ValueError("satellite raster is absent from canonical payloads")
    with rasterio.open(path) as raster:
        actual = {
            "crs": raster.crs.to_wkt() if raster.crs else None,
            "transform": list(raster.transform)[:6],
            "width": raster.width,
            "height": raster.height,
            "count": raster.count,
        }
    if actual != contract.provenance.parameters["grid"]:
        raise ValueError("satellite raster grid disagrees with its contract")
    return contract
