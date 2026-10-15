"""Drone terrain products made by the drone photogrammetry pipeline (DPP), adopted as delivered.

This pipeline processes no drone data. DPP, run on the processing workstation, grids the LiDAR
exports into terrain and surface models, derives the terrain stack, drainage and the structure,
outcrop and field-planning drafts, and writes ``terrain_manifest.json`` last. The manifest lists
every product by key with its path, size and SHA-256, so a folder holding one holds everything
it lists (DPP decision 2.73; its ``docs/terrain-products.md`` is the contract). Paths may change
between DPP releases and keys may not; a change of meaning comes with a new ``schema_version``,
which is why only the versions read here are accepted.

This module reads the manifest, checks that each listed file is the one it describes, and links
the products into a run unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MANIFEST_NAME = "terrain_manifest.json"
SCHEMA_VERSIONS = frozenset({1})
KIND = "dpp.terrain"

#: Elevation models DPP delivers and the fourteen derivatives of its terrain model, by key.
RASTER_KEYS = (
    "dtm",
    "dsm",
    "object_height",
    "hillshade_000",
    "hillshade_045",
    "hillshade_090",
    "hillshade_315",
    "slope",
    "aspect",
    "curvature_profile",
    "curvature_plan",
    "tpi",
    "lrm_10m",
    "lrm_25m",
    "lrm_50m",
    "tri",
    "roughness",
)
VECTOR_KEYS = ("drainage", "interpretation", "coverage")
INTERPRETATION_LAYERS = (
    "structure_interpretation_line",
    "outcrop_interpretation_polygon",
    "field_observation_point",
    "sample_planning_point",
)


class DeliveryError(ValueError):
    """A DPP terrain delivery that cannot be adopted as it stands."""


class _Record(BaseModel):
    # Keys added by a later DPP release without a schema change carry no new meaning for the
    # keys read here, so they are ignored rather than refused.
    model_config = ConfigDict(extra="ignore", frozen=True)


class Frame(_Record):
    horizontal_name: str
    horizontal_epsg: int | None
    vertical_name: str | None
    vertical_epsg: int | None
    height_type: str
    wkt: str


class Lattice(_Record):
    left: float
    top: float
    width: int
    height: int
    resolution_m: float


class Comparison(_Record):
    reference: str
    cells: int
    median_m: float
    nmad_m: float
    p95_abs_m: float
    coverage: float


class Block(_Record):
    block_id: str
    sensor: str
    cloud: str
    points: int
    ground_fraction: float
    classification: Literal["classified", "absent", "no_ground"]
    terrain_cells: int
    surface_cells: int
    ground_noise_m: float | None
    area_ha: float
    frame: Frame
    terrain_comparison: Comparison | None = None
    data_gaps: list[str] = Field(default_factory=list)


class FailedBlock(_Record):
    block_id: str
    cloud: str
    error: str


class Product(_Record):
    path: str
    kind: Literal["raster", "vector"]
    description: str
    sha256: str
    bytes: int
    unit: str | None = None
    cog: bool | None = None
    layers: dict[str, int] = Field(default_factory=dict)


class Check(_Record):
    name: str
    status: Literal["pass", "review", "fail"]
    note: str


class TerrainDelivery(_Record):
    schema_version: int
    kind: str
    pipeline_version: str
    created_utc: str
    fingerprint: str
    crs: Frame | None
    grid: Lattice | None
    blocks: list[Block]
    failed_blocks: list[FailedBlock] = Field(default_factory=list)
    products: dict[str, Product]
    checks: list[Check]
    data_gaps: list[str] = Field(default_factory=list)
    method: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @property
    def status(self) -> Literal["pass", "review", "fail"]:
        statuses = {check.status for check in self.checks}
        if "fail" in statuses:
            return "fail"
        return "review" if "review" in statuses else "pass"

    def layer_counts(self, key: str) -> dict[str, int]:
        product = self.products.get(key)
        return dict(product.layers) if product is not None else {}


def manifest_path(root: Path) -> Path:
    """The manifest of the delivery at ``root``, which may name the folder or the file."""

    root = Path(root)
    return root if root.name == MANIFEST_NAME else root / MANIFEST_NAME


def read_delivery(root: Path) -> TerrainDelivery:
    path = manifest_path(root)
    if not path.is_file():
        raise DeliveryError(
            f"no {MANIFEST_NAME} in {path.parent}: point the Phase 05 source at a DPP terrain "
            "delivery (the folder `drone-photo terrain` writes)"
        )
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise DeliveryError(f"{path} is not a readable JSON manifest: {error}") from error
    if not isinstance(document, dict):
        raise DeliveryError(f"{path} is not a manifest object")
    if document.get("kind") != KIND:
        raise DeliveryError(f"{path} is a {document.get('kind')!r} manifest, not {KIND!r}")
    if document.get("schema_version") not in SCHEMA_VERSIONS:
        raise DeliveryError(
            f"{path} has terrain manifest schema {document.get('schema_version')!r}; this pipeline "
            f"reads {sorted(SCHEMA_VERSIONS)}. A new schema can change what a key means, so it "
            "has to be adopted deliberately."
        )
    try:
        return TerrainDelivery.model_validate(document)
    except ValidationError as error:
        raise DeliveryError(f"{path} does not match terrain manifest schema 1: {error}") from error


def product_files(delivery: TerrainDelivery, root: Path) -> dict[str, Path]:
    """Every listed product's file, refusing a path that leaves the delivery folder."""

    folder = manifest_path(root).parent.resolve()
    files = {}
    for key, product in delivery.products.items():
        path = (folder / product.path).resolve()
        if not path.is_relative_to(folder):
            raise DeliveryError(f"product {key!r} lies outside the delivery: {product.path}")
        files[key] = path
    return files


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(16 * 2**20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_products(delivery: TerrainDelivery, root: Path) -> dict[str, str]:
    """Problems with the listed files, by product key; empty when each is the file described."""

    problems = {}
    for key, path in product_files(delivery, root).items():
        product = delivery.products[key]
        if not path.is_file():
            problems[key] = f"missing: {path}"
        elif path.stat().st_size != product.bytes:
            problems[key] = f"{path.stat().st_size} bytes, manifest lists {product.bytes}"
        elif sha256_of(path) != product.sha256:
            problems[key] = "SHA-256 differs from the manifest"
    return problems


def adopt_file(source: Path, destination: Path) -> Literal["hardlink", "copy"]:
    """Place ``source`` at ``destination`` without changing a byte.

    A hard link costs no space and keeps the run self-contained; it needs both on one volume.
    Elsewhere the file is copied. Neither ever writes to ``source``.
    """

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    try:
        os.link(source, destination)
        return "hardlink"
    except OSError:
        shutil.copy2(source, destination)
        return "copy"
