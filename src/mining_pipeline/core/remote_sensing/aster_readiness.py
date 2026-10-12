"""Exact-source technical readiness evidence for the Phase 02 ASTER HDF workflow."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Self, cast

from pydantic import Field, model_validator

from mining_pipeline.core.datasets.run_artifacts import ArtifactSealError
from mining_pipeline.core.datasets.sealed_records import (
    FileIdentity,
    NonEmpty,
    SealedRecord,
    Sha256,
    StrictRecord,
    capture_file_identity,
    load_record,
    verify_file_identity,
    write_record,
)
from mining_pipeline.strict_json import parse_json

#: ASTER L1B swath subdatasets the readiness record requires: band name -> (swath, subdataset).
BAND_SUBDATASETS: dict[str, tuple[str, str]] = {
    "B01": ("VNIR_Swath", "ImageData1"),
    "B02": ("VNIR_Swath", "ImageData2"),
    "B3N": ("VNIR_Swath", "ImageData3N"),
    "B04": ("SWIR_Swath", "ImageData4"),
    "B05": ("SWIR_Swath", "ImageData5"),
    "B06": ("SWIR_Swath", "ImageData6"),
    "B07": ("SWIR_Swath", "ImageData7"),
    "B08": ("SWIR_Swath", "ImageData8"),
    "B12": ("TIR_Swath", "ImageData12"),
    "B13": ("TIR_Swath", "ImageData13"),
    "B14": ("TIR_Swath", "ImageData14"),
}

ASTER_READINESS_FORMAT_VERSION = "1.1.0"
ASTER_READINESS_COMPONENT = "buduunkhad.phase02.aster-readiness-v1"
_ARTIFACT = "ASTER readiness artifact"


class AsterReadinessError(RuntimeError):
    """An ASTER readiness record or one of its bound files cannot be trusted."""


class AsterReadinessStatus(StrEnum):
    READY = "ready"
    UNAVAILABLE = "unavailable"


class AsterSubdatasetInspection(StrictRecord):
    """Portable inspection of one HDF subdataset; source paths are never persisted."""

    logical_name: NonEmpty
    description: NonEmpty
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    band_types: tuple[NonEmpty, ...] = Field(min_length=1)
    geolocation_evidence: tuple[NonEmpty, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered_values(self) -> AsterSubdatasetInspection:
        if tuple(sorted(set(self.band_types))) != self.band_types:
            raise ValueError("ASTER band types must be unique and ordered")
        if tuple(sorted(set(self.geolocation_evidence))) != self.geolocation_evidence:
            raise ValueError("ASTER geolocation evidence must be unique and ordered")
        return self


class AsterRasterValidation(StrictRecord):
    artifact: FileIdentity
    epsg: int = Field(gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    band_count: int = Field(gt=0)
    nodata_values: tuple[float | None, ...]
    finite_pixel_count: int = Field(ge=0)

    @model_validator(mode="after")
    def _band_metadata_matches(self) -> AsterRasterValidation:
        if len(self.nodata_values) != self.band_count:
            raise ValueError("ASTER output nodata values must match its band count")
        return self


class _AsterReadinessIdentity(StrictRecord):
    format_version: Literal["1.0.0", "1.1.0"] = "1.1.0"
    source_run_id: NonEmpty
    processing_run_id: NonEmpty
    source_input_no: int = Field(default=73, ge=1)
    source: FileIdentity
    target_epsg: int = Field(gt=0)
    gdal_version: NonEmpty | None = None
    source_opened: bool
    subdatasets: tuple[AsterSubdatasetInspection, ...] = ()
    required_logical_subdatasets: tuple[NonEmpty, ...]
    required_subdatasets_present: bool
    geolocation_evidence_complete: bool
    reprojection_test_passed: bool
    outputs: tuple[AsterRasterValidation, ...] = ()
    expected_output_count: int = Field(default=0, ge=0)
    status: AsterReadinessStatus
    findings: tuple[NonEmpty, ...] = Field(min_length=1)
    limitations: tuple[NonEmpty, ...] = Field(min_length=1)
    validator_component: Literal["buduunkhad.phase02.aster-readiness-v1"] = (
        ASTER_READINESS_COMPONENT
    )

    @model_validator(mode="after")
    def _coherent_status(self) -> _AsterReadinessIdentity:
        logical_names = tuple(item.logical_name for item in self.subdatasets)
        if tuple(sorted(set(logical_names))) != logical_names:
            raise ValueError("ASTER subdataset inspections must be unique and ordered")
        if tuple(sorted(set(self.required_logical_subdatasets))) != (
            self.required_logical_subdatasets
        ):
            raise ValueError("ASTER required subdataset identities must be unique and ordered")
        present = set(self.required_logical_subdatasets) <= set(logical_names)
        if self.required_subdatasets_present != present:
            raise ValueError("ASTER required-subdataset result is inconsistent")
        geolocation_complete = bool(self.subdatasets) and all(
            "none" not in item.geolocation_evidence for item in self.subdatasets
        )
        if self.geolocation_evidence_complete != geolocation_complete:
            raise ValueError("ASTER geolocation result is inconsistent")
        output_ready = bool(self.outputs) and all(
            item.epsg == self.target_epsg and item.finite_pixel_count > 0 for item in self.outputs
        )
        if self.format_version == "1.1.0":
            output_ready &= self.expected_output_count == len(self.outputs)
        if self.reprojection_test_passed != output_ready:
            raise ValueError("ASTER reprojection result is inconsistent")
        ready = all(
            (
                self.source_opened,
                self.required_subdatasets_present,
                self.geolocation_evidence_complete,
                self.reprojection_test_passed,
            )
        )
        expected = AsterReadinessStatus.READY if ready else AsterReadinessStatus.UNAVAILABLE
        if self.status is not expected:
            raise ValueError("ASTER readiness status does not match its validation results")
        if tuple(sorted(set(self.findings))) != self.findings:
            raise ValueError("ASTER readiness findings must be unique and ordered")
        if tuple(sorted(set(self.limitations))) != self.limitations:
            raise ValueError("ASTER readiness limitations must be unique and ordered")
        return self


class AsterReadinessRecord(SealedRecord, _AsterReadinessIdentity):
    identity_model = _AsterReadinessIdentity
    identity_field = "readiness_id"
    identity_error = "ASTER readiness identity is invalid"

    readiness_id: Sha256

    @classmethod
    def identity_value(cls, identity: StrictRecord) -> object:
        # Format 1.0.0 records were sealed before ``expected_output_count`` existed, so their
        # identity is the hash of every other field.
        if cast(_AsterReadinessIdentity, identity).format_version == "1.1.0":
            return identity
        return identity.model_dump(mode="python", exclude={"expected_output_count"})

    @classmethod
    def create(cls, **values: object) -> Self:
        if "expected_output_count" not in values:
            output_values = values.get("outputs", ())
            if not isinstance(output_values, (tuple, list)):
                raise ValueError("ASTER readiness outputs must be a sequence")
            values["expected_output_count"] = len(output_values)
        return super().create(**values)


def validate_aster_readiness(
    *,
    source_run_id: str,
    processing_run_id: str,
    source_phase_root: Path,
    source_path: Path,
    phase_root: Path,
    target_epsg: int,
    gdalwarp: Path | None,
    output_rasters: Iterable[Path] = (),
    processing_finding: str | None = None,
    source_input_no: int = 73,
    required_logical_subdatasets: Iterable[str] | None = None,
) -> AsterReadinessRecord:
    """Inspect one exact HDF and its produced rasters without changing either."""

    source = capture_file_identity(
        source_phase_root, source_path, FileIdentity, description=_ARTIFACT
    )
    required = (
        tuple(sorted(set(required_logical_subdatasets)))
        if required_logical_subdatasets is not None
        else tuple(
            sorted(f"{swath}:{subdataset}" for swath, subdataset in BAND_SUBDATASETS.values())
        )
    )
    if not required:
        raise ValueError("ASTER readiness requires explicit nonempty consumed bands")
    inspections: tuple[AsterSubdatasetInspection, ...] = ()
    gdal_version: str | None = None
    source_opened = False
    findings: list[str] = []

    gdalinfo = _gdalinfo_path(gdalwarp)
    if gdalinfo is None:
        findings.append("HDF4-capable gdalinfo is unavailable.")
    else:
        try:
            gdal_version = _gdal_version(gdalinfo)
            inspections = _inspect_hdf(gdalinfo, source_path)
            source_opened = True
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            findings.append(f"HDF inspection failed: {type(exc).__name__}: {str(exc)[:240]}")

    outputs: list[AsterRasterValidation] = []
    requested_outputs = tuple(
        sorted((Path(item) for item in output_rasters), key=lambda item: item.as_posix())
    )
    for output in requested_outputs:
        try:
            outputs.append(_validate_output(phase_root, output))
        except (OSError, ValueError, ArtifactSealError) as exc:
            findings.append(
                f"Output validation failed for {output.name}: {type(exc).__name__}: {str(exc)[:200]}"
            )

    logical_names = {item.logical_name for item in inspections}
    required_present = set(required) <= logical_names
    geolocation_complete = bool(inspections) and all(
        "none" not in item.geolocation_evidence for item in inspections
    )
    reprojection_passed = (
        bool(outputs)
        and all(item.epsg == target_epsg and item.finite_pixel_count > 0 for item in outputs)
        and len(outputs) == len(requested_outputs)
    )
    if processing_finding:
        findings.append(processing_finding)
    if source_opened:
        findings.append(f"Inspected {len(inspections)} HDF subdataset(s).")
    if not required_present:
        missing = sorted(set(required) - logical_names)
        findings.append(f"Required ASTER subdatasets missing: {', '.join(missing) or 'all'}.")
    if not geolocation_complete:
        findings.append("One or more ASTER subdatasets lack geolocation or CRS evidence.")
    if not reprojection_passed:
        findings.append("No complete target-CRS raster validation set was produced.")
    status = (
        AsterReadinessStatus.READY
        if source_opened and required_present and geolocation_complete and reprojection_passed
        else AsterReadinessStatus.UNAVAILABLE
    )
    if status is AsterReadinessStatus.READY:
        findings.append("Exact-source ASTER technical readiness checks passed.")

    return AsterReadinessRecord.create(
        source_run_id=source_run_id,
        processing_run_id=processing_run_id,
        source_input_no=source_input_no,
        source=source,
        target_epsg=target_epsg,
        gdal_version=gdal_version,
        source_opened=source_opened,
        subdatasets=inspections,
        required_logical_subdatasets=required,
        required_subdatasets_present=required_present,
        geolocation_evidence_complete=geolocation_complete,
        reprojection_test_passed=reprojection_passed,
        outputs=tuple(sorted(outputs, key=lambda item: item.artifact.path)),
        expected_output_count=len(requested_outputs),
        status=status,
        findings=tuple(sorted(set(findings))),
        limitations=tuple(
            sorted(
                {
                    "Technical readiness does not establish geological interpretation or mineralization.",
                    "Project-geologist acceptance remains separate from deterministic HDF validation.",
                }
            )
        ),
    )


def write_aster_readiness_record(record: AsterReadinessRecord, path: Path) -> Path:
    return write_record(record, path)


def load_aster_readiness_record(path: Path) -> AsterReadinessRecord:
    return load_record(
        path,
        AsterReadinessRecord,
        error=AsterReadinessError,
        message="ASTER readiness record is invalid",
    )


def verify_aster_readiness_files(
    record: AsterReadinessRecord,
    *,
    source_phase_root: Path,
    phase_root: Path,
) -> None:
    try:
        for root, identity in (
            (source_phase_root, record.source),
            *((phase_root, output.artifact) for output in record.outputs),
        ):
            verify_file_identity(root, identity, description=_ARTIFACT, error=AsterReadinessError)
    except (ArtifactSealError, OSError) as exc:
        raise AsterReadinessError("ASTER readiness file identity is invalid") from exc


def _gdalinfo_path(gdalwarp: Path | None) -> Path | None:
    if gdalwarp is None:
        return None
    suffix = ".exe" if Path(gdalwarp).suffix.casefold() == ".exe" else ""
    candidate = Path(gdalwarp).with_name(f"gdalinfo{suffix}")
    return candidate if candidate.is_file() else None


def _gdal_version(gdalinfo: Path) -> str:
    result = subprocess.run(
        [str(gdalinfo), "--version"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    value = (result.stdout or result.stderr).strip()
    if not value:
        raise ValueError("gdalinfo returned an empty version")
    return value[:256]


def _inspect_hdf(gdalinfo: Path, source: Path) -> tuple[AsterSubdatasetInspection, ...]:
    container = _gdalinfo_json(gdalinfo, str(source))
    metadata = container.get("metadata", {})
    subdataset_metadata = metadata.get("SUBDATASETS", {}) if isinstance(metadata, dict) else {}
    names = [
        str(value)
        for key, value in sorted(subdataset_metadata.items())
        if key.startswith("SUBDATASET_") and key.endswith("_NAME")
    ]
    if not names:
        raise ValueError("gdalinfo reported no HDF subdatasets")
    inspections = [_inspect_subdataset(gdalinfo, name) for name in names]
    return tuple(sorted(inspections, key=lambda item: item.logical_name))


def _inspect_subdataset(gdalinfo: Path, name: str) -> AsterSubdatasetInspection:
    data = _gdalinfo_json(gdalinfo, name)
    size = data.get("size")
    bands = data.get("bands")
    if (
        not isinstance(size, list)
        or len(size) != 2
        or not all(isinstance(value, int) and value > 0 for value in size)
        or not isinstance(bands, list)
        or not bands
    ):
        raise ValueError("ASTER subdataset dimensions or bands are invalid")
    types = tuple(sorted({str(item.get("type", "")).strip() for item in bands if item.get("type")}))
    if not types:
        raise ValueError("ASTER subdataset has no band data type")
    evidence: set[str] = set()
    coordinate_system = data.get("coordinateSystem")
    if isinstance(coordinate_system, dict) and coordinate_system:
        evidence.add("coordinate-system")
    if data.get("geoTransform"):
        evidence.add("geotransform")
    if data.get("gcps"):
        evidence.add("gcps")
    metadata = data.get("metadata")
    if isinstance(metadata, dict) and any(
        str(key).casefold() in {"geolocation", "rpc"} for key in metadata
    ):
        evidence.add("geolocation-metadata")
    if not evidence:
        evidence.add("none")
    return AsterSubdatasetInspection(
        logical_name=_logical_subdataset_name(name),
        description=_portable_subdataset_name(str(data.get("description") or name)),
        width=size[0],
        height=size[1],
        band_types=types,
        geolocation_evidence=tuple(sorted(evidence)),
    )


def _gdalinfo_json(gdalinfo: Path, dataset: str) -> dict[str, Any]:
    result = subprocess.run(
        [str(gdalinfo), "-json", dataset],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    value = parse_json(result.stdout, label="gdalinfo JSON")
    if not isinstance(value, dict):
        raise ValueError("gdalinfo JSON root is invalid")
    return cast(dict[str, Any], value)


def _logical_subdataset_name(value: str) -> str:
    match = re.search(r":([^:\"]+):([^:\"]+)$", value)
    if match is None:
        raise ValueError("ASTER subdataset name has no portable swath identity")
    return f"{match.group(1)}:{match.group(2)}"


def _portable_subdataset_name(value: str) -> str:
    return re.sub(r'"[^"]+"', '"<source>"', value)


def _validate_output(root: Path, path: Path) -> AsterRasterValidation:
    import numpy as np
    import rasterio

    artifact = capture_file_identity(root, path, FileIdentity, description=_ARTIFACT)
    with rasterio.open(Path(path)) as dataset:
        epsg = dataset.crs.to_epsg() if dataset.crs is not None else None
        if epsg is None:
            raise ValueError("output CRS cannot be expressed as EPSG")
        finite_count = 0
        for band in dataset.read(masked=True):
            values = band.compressed()
            finite_count += int(np.isfinite(values).sum())
        return AsterRasterValidation(
            artifact=artifact,
            epsg=epsg,
            width=dataset.width,
            height=dataset.height,
            band_count=dataset.count,
            nodata_values=tuple(dataset.nodatavals),
            finite_pixel_count=finite_count,
        )
