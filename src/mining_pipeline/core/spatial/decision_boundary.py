"""A reproducible decision area kept separate from the authoritative licence."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.datasets.files import dataset_sha256
from mining_pipeline.core.datasets.fingerprints import sha256_value

if TYPE_CHECKING:
    import geopandas as gpd


def _polygon_union(frame: gpd.GeoDataFrame, epsg: int):
    if frame.crs is None:
        raise ValueError("Decision boundaries require a declared source CRS")
    if frame.empty or frame.geometry.isna().any() or frame.geometry.is_empty.any():
        raise ValueError("Decision boundaries require nonempty polygon geometry")
    if not frame.geometry.geom_type.isin(("Polygon", "MultiPolygon")).all():
        raise ValueError("Decision boundaries must contain only polygons")
    if not frame.geometry.is_valid.all():
        raise ValueError("Decision boundaries contain invalid polygon geometry")
    projected = frame.to_crs(epsg=epsg)
    geometry = projected.geometry.union_all()
    if geometry.is_empty or not geometry.is_valid:
        raise ValueError("Decision boundary reprojection produced unusable geometry")
    return geometry


def geometry_sha256(geometry, epsg: int) -> str:
    from shapely import force_2d, normalize, to_wkb

    return sha256_value(
        {"epsg": epsg, "geometry_wkb": to_wkb(normalize(force_2d(geometry)), byte_order=1).hex()}
    )


def resolve_decision_boundary(
    licence: gpd.GeoDataFrame,
    *,
    epsg: int,
    path: Path | None = None,
    layer: str | None = None,
) -> gpd.GeoDataFrame:
    import geopandas as gpd
    from pyproj import CRS
    from shapely import get_parts, union_all

    crs = CRS.from_epsg(epsg)
    if not crs.is_projected or any(axis.unit_conversion_factor != 1.0 for axis in crs.axis_info):
        raise ValueError("Decision geometry requires a projected CRS with metre axes")
    official = _polygon_union(licence, epsg)
    selected_layer = ""
    source_hash = ""
    source_path = ""
    effective = official
    if path is not None:
        path = Path(path).resolve()
        if path.suffix.casefold() == ".gpkg":
            layers = list(gpd.list_layers(path)["name"])
            if layer is None:
                if len(layers) != 1:
                    raise ValueError("A multi-layer decision boundary requires an explicit layer")
                selected_layer = str(layers[0])
            elif layer not in layers:
                raise ValueError(f"Decision boundary layer is unavailable: {layer}")
            else:
                selected_layer = layer
        else:
            selected_layer = layer or ""
        requested = gpd.read_file(path, layer=selected_layer or None)
        effective = official.intersection(_polygon_union(requested, epsg))
        source_hash = dataset_sha256(path)
        source_path = path.as_posix()
    if effective.geom_type == "GeometryCollection":
        effective = union_all(
            [part for part in get_parts(effective) if part.geom_type in {"Polygon", "MultiPolygon"}]
        )
    if (
        effective.is_empty
        or effective.area <= 0
        or effective.geom_type not in {"Polygon", "MultiPolygon"}
    ):
        raise ValueError("Decision boundary has no polygon area within the licence")
    identity = {
        "scope_kind": "requested" if path is not None else "licence",
        "source_path": source_path,
        "source_sha256": source_hash,
        "source_layer": selected_layer,
        "effective_geometry_sha256": geometry_sha256(effective, epsg),
        "epsg": epsg,
    }
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [{**identity, "scope_sha256": sha256_value(identity), "geometry": effective}],
        geometry="geometry",
        crs=crs,
    )


def clip_evidence(frame: gpd.GeoDataFrame, boundary: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Select point observations and clip extended support without rewriting attributes."""
    if frame.crs is None:
        raise ValueError("Spatial decision evidence requires a declared CRS")
    mask = boundary.to_crs(frame.crs).geometry.union_all()
    if frame.empty:
        return frame.copy()
    if frame.geometry.geom_type.isin(("Point", "MultiPoint")).all():
        clipped = frame.loc[frame.geometry.covered_by(mask)].copy()
    else:
        clipped = frame.clip(mask, keep_geom_type=True)
    clipped.attrs = frame.attrs.copy()
    return clipped


def verify_decision_boundary(bound: gpd.GeoDataFrame | None, current: gpd.GeoDataFrame) -> None:
    """Reject changed or omitted domains rather than widening already scored targets."""
    if bound is None:
        if current.iloc[0]["scope_kind"] == "requested":
            raise ValueError("Phase 10 has no bound decision area; rerun Phase 10 before planning")
        return
    identity_fields = (
        "scope_kind",
        "source_path",
        "source_sha256",
        "source_layer",
        "effective_geometry_sha256",
        "epsg",
    )
    required = {"scope_sha256", *identity_fields}
    if len(bound) != 1 or not required.issubset(bound.columns):
        raise ValueError("Phase 10 decision area is invalid; rerun Phase 10 before planning")
    bound_row = bound.iloc[0].fillna("")
    actual = geometry_sha256(
        _polygon_union(bound, int(current.iloc[0]["epsg"])), int(current.iloc[0]["epsg"])
    )
    if (
        actual != str(bound_row["effective_geometry_sha256"])
        or actual != str(current.iloc[0]["effective_geometry_sha256"])
        or str(bound_row["scope_sha256"]) != str(current.iloc[0]["scope_sha256"])
        or any(str(bound_row[field]) != str(current.iloc[0][field]) for field in identity_fields)
    ):
        raise ValueError("Decision area differs from Phase 10; rerun Phase 10 before planning")


def read_bound_decision_boundary(path: Path | None) -> gpd.GeoDataFrame | None:
    import geopandas as gpd

    if path is None:
        return None
    if "decision_boundary" not in set(gpd.list_layers(path)["name"]):
        return None
    return gpd.read_file(path, layer="decision_boundary")
