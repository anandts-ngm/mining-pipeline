"""Read a contractor field-data delivery without altering its source files."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class FieldDeliveryError(ValueError):
    """A configured field delivery cannot be used safely."""


@dataclass(frozen=True, slots=True)
class DeliveredFieldLayer:
    source: Path
    relative_path: str
    support_layer: str
    evidence_role: str
    frame: Any
    source_features: int
    invalid_geometries: int
    null_geometries: int
    retained_features: int
    clipped_features: int


_ROLE_BY_STEM: tuple[tuple[str, str], ...] = (
    ("interpretedlithology", "geology_units_50k_polygon"),
    ("interpretedmajorfoliation", "faults_structures_line"),
    ("interpretedfoliation", "faults_structures_line"),
    ("interpretedfault", "faults_structures_line"),
    ("veindykefault", "mixed_structure_line"),
    ("outcropmineralisation", "mineral_occurrences_point"),
    ("outcropstructures", "source_material_observation_point"),
    ("outcropalteration", "source_material_observation_point"),
    ("outcropoxidation", "source_material_observation_point"),
    ("tracklogs", "source_material_route_line"),
    ("prospectoutlines", "prospectivity_target_zones_polygon"),
    ("interpretedalteration_asd", "mapped_alteration_polygon"),
    ("interpretedalteration", "mapped_alteration_polygon"),
)

_GEOCHEM_CONTOUR = re.compile(
    r"(?:^|_)dsh_(?P<element>[a-z]{1,3})_(?P<threshold>\d+(?:\.\d+)?)"
    r"(?P<unit>ppm|ppb|pct)(?:_|$)",
    re.IGNORECASE,
)


def _folded_stem(path: Path) -> str:
    return re.sub(r"[^a-z0-9]+", "", path.stem.casefold())


def evidence_role(path: Path) -> str:
    folded = _folded_stem(path)
    for marker, role in _ROLE_BY_STEM:
        if marker in folded:
            return role
    if _GEOCHEM_CONTOUR.search(path.stem.replace("WM_", "")):
        return "mapped_geochemical_anomaly_polygon"
    return "support_only"


def geochemical_identity(path: Path) -> tuple[str, float, str] | None:
    match = _GEOCHEM_CONTOUR.search(path.stem.replace("WM_", ""))
    if match is None:
        return None
    return (
        match.group("element").title(),
        float(match.group("threshold")),
        match.group("unit").casefold(),
    )


def _support_layer_name(path: Path, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", path.stem.casefold()).strip("_")
    base = re.sub(r"^(wm_)?dsh_", "", base)
    base = re.sub(r"_2025$", "", base)
    candidate = f"source_{base}"[:60]
    suffix = 2
    while candidate in used:
        tail = f"_{suffix}"
        candidate = f"source_{base[: 60 - len(tail)]}{tail}"
        suffix += 1
    used.add(candidate)
    return candidate


def _parts_of_dimension(geometry: Any, dimension: int) -> list[Any]:
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == "GeometryCollection" or geometry.geom_type.startswith("Multi"):
        return [part for child in geometry.geoms for part in _parts_of_dimension(child, dimension)]
    geometry_dimension = (
        0 if geometry.geom_type == "Point" else 1 if geometry.geom_type == "LineString" else 2
    )
    return [geometry] if geometry_dimension == dimension else []


def _clean_geometry(geometry: Any, boundary: Any, dimension: int) -> Any:
    from shapely import make_valid
    from shapely.geometry import MultiLineString, MultiPoint, MultiPolygon

    if geometry is None or geometry.is_empty:
        return None
    clipped = make_valid(geometry).intersection(boundary)
    parts = _parts_of_dimension(clipped, dimension)
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    if dimension == 0:
        return MultiPoint(parts)
    if dimension == 1:
        return MultiLineString(parts)
    return MultiPolygon(parts)


def read_field_delivery(
    root: str | Path,
    *,
    target_epsg: int,
    boundary: Any,
) -> tuple[DeliveredFieldLayer, ...]:
    """Read, repair and licence-clip every shapefile below ``root``."""

    import geopandas as gpd

    root = Path(root)
    if not root.is_dir():
        raise FieldDeliveryError(f"configured field delivery does not exist: {root}")
    if boundary is None or len(boundary) == 0:
        raise FieldDeliveryError("field delivery needs a non-empty licence boundary")
    aligned_boundary = boundary.to_crs(epsg=target_epsg)
    boundary_union = aligned_boundary.geometry.union_all()
    sources = sorted(root.rglob("*.shp"))
    if not sources:
        return ()

    delivered: list[DeliveredFieldLayer] = []
    used_layers: set[str] = set()
    for source in sources:
        try:
            frame = gpd.read_file(source)
        except Exception as exc:
            raise FieldDeliveryError(f"field layer is unreadable: {source}: {exc}") from exc
        if frame.crs is None:
            raise FieldDeliveryError(f"field layer has no CRS: {source}")
        frame = frame.to_crs(epsg=target_epsg)
        source_features = len(frame)
        null_geometries = int(frame.geometry.isna().sum())
        usable = frame[frame.geometry.notna() & ~frame.geometry.is_empty].copy()
        invalid_geometries = int((~usable.geometry.is_valid).sum())
        nonempty_types = [value for value in usable.geom_type if isinstance(value, str)]
        dimension = (
            0
            if any("Point" in value for value in nonempty_types)
            else 1
            if any("LineString" in value for value in nonempty_types)
            else 2
        )
        before = usable.geometry.copy()
        usable.geometry = usable.geometry.map(
            lambda geometry, dimension=dimension: _clean_geometry(
                geometry, boundary_union, dimension
            )
        )
        usable = usable[usable.geometry.notna() & ~usable.geometry.is_empty].copy()
        clipped_features = sum(
            not original.equals(cleaned)
            for original, cleaned in zip(before.loc[usable.index], usable.geometry, strict=True)
        )
        usable["source_file"] = source.relative_to(root).as_posix()
        usable["source_role"] = evidence_role(source)
        usable["validation_status"] = "Contractor field campaign"
        usable["source_limitation"] = (
            "Derived copy repaired and clipped to the licence; received source remains unchanged"
        )
        delivered.append(
            DeliveredFieldLayer(
                source=source,
                relative_path=source.relative_to(root).as_posix(),
                support_layer=_support_layer_name(source, used_layers),
                evidence_role=evidence_role(source),
                frame=usable.reset_index(drop=True),
                source_features=source_features,
                invalid_geometries=invalid_geometries,
                null_geometries=null_geometries,
                retained_features=len(usable),
                clipped_features=clipped_features,
            )
        )
    return tuple(delivered)
