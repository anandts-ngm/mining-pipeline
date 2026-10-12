"""One QGIS project holding every evidence line behind the rock-chip targets.

The targeting argument is only checkable if the reader can see all of it at once: the markers,
the assays that back them, the magnetic bodies beneath them, the imagery over them, and the
ground nobody measured. Those products are written by different phases into different folders,
and opening them one at a time is how a reader ends up trusting a marker without ever seeing that
one of its evidence lines does not reach it.

Layer order is the argument, top to bottom: the targets, then the evidence that made them, then
the context they sit on. Everything is switched on except the layers that would obscure what
matters, because a project that opens with forty visible layers is a project nobody reads.

Only layers that exist are included, and the project records which were missing, so a licence
part-way through its programme opens cleanly rather than with a row of broken sources.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mining_pipeline.products.color_ramps import ROLES, stops, stretch_limits
from mining_pipeline.products.qgis_project import (
    Point3DStyle,
    Polygon3DStyle,
    QgzExtent,
    QgzLayer,
    RasterStyle,
    write_layered_qgz,
)

__all__ = ["CombinedProject", "write_combined_project"]

#: Groups in the order QGIS shows them, top first.
TARGETS = "1 Rock-chip targets"
GEOCHEMISTRY = "2 Geochemistry (SGS)"
MAGNETICS = "3 Magnetics (MVI)"
IMAGERY = "4 Drone imagery"
TERRAIN = "5 Terrain"
CONTEXT = "6 Context"


@dataclass(frozen=True)
class CombinedProject:
    """The written project, what went into it, and what was not there to include."""

    path: Path
    layers: tuple[str, ...]
    missing: tuple[str, ...]


def _marker(colour: str, size: str, *, outline: str = "255,255,255,255", width: str = "0.4"):
    """A point symbol. A point layer given a fill symbol draws nothing at all in QGIS.

    ``SimpleFill`` has no geometry to fill on a point, so the layer loads, reports its features,
    and renders as empty space - which reads exactly like a layer whose data failed to load.
    """

    return (
        "marker",
        {
            "name": "circle",
            "color": colour,
            "outline_color": outline,
            "outline_width": width,
            "outline_width_unit": "MM",
            "size": size,
            "size_unit": "MM",
            "angle": "0",
            "offset": "0,0",
            "scale_method": "diameter",
            "horizontal_anchor_point": "1",
            "vertical_anchor_point": "1",
            "joinstyle": "bevel",
        },
    )


def _line(colour: str, width: str = "0.6"):
    """A line symbol, for the same reason: a fill symbol on a LineString draws nothing."""

    return (
        "line",
        {
            "line_color": colour,
            "line_width": width,
            "line_width_unit": "MM",
            "line_style": "solid",
            "capstyle": "square",
            "joinstyle": "bevel",
            "use_custom_dash": "0",
        },
    )


def _ramp(name: str, minimum: float, maximum: float) -> tuple[tuple[float, str], ...]:
    """A named ramp rescaled onto a real data range, which is what QGIS wants written out."""

    span = maximum - minimum
    return tuple((minimum + position * span, colour) for position, colour in stops(name))


def _raster_range(path: Path, ramp: str) -> tuple[float, float] | None:
    """The shared display stretch for a raster drawn with ``ramp``; None leaves QGIS defaults."""

    import numpy as np
    import rasterio

    try:
        with rasterio.open(path) as raster:
            scale = max(1, max(raster.width, raster.height) // 1024)
            band = raster.read(
                1,
                out_shape=(max(1, raster.height // scale), max(1, raster.width // scale)),
                masked=True,
            )
    except Exception:  # noqa: BLE001 - an unreadable raster simply gets QGIS defaults
        return None
    values = np.asarray(band.compressed(), dtype="float64")
    values = values[np.isfinite(values)]
    if values.size < 16 or values.min() == values.max():
        return None
    return stretch_limits(values, "signed" if ramp == ROLES["signed"] else "magnitude")


def _source_epsg(path: Path, layer: str | None, project_epsg: int) -> int | None:
    """The CRS a vector source is really in, so QGIS reprojects it instead of misplacing it.

    A layer inherits the project CRS unless told otherwise, and a source in another projection is
    then drawn as though its numbers were project coordinates. A licence exported through Google
    Earth is in EPSG:4326, so its degrees land within a degree of the origin - off the map, which
    on screen is indistinguishable from a layer that failed to load.

    The declared CRS is authoritative. Coordinate magnitude alone cannot distinguish
    geographic degrees from projected coordinates near the origin.

    Returns ``None`` when the source already matches the project, so nothing is written.
    """

    import geopandas as gpd

    from mining_pipeline.core.spatial.vector_io import source_epsg

    try:
        frame = gpd.read_file(path, layer=layer, rows=64) if layer else gpd.read_file(path, rows=64)
    except Exception:  # noqa: BLE001 - an unreadable source is left to QGIS to complain about
        return None
    epsg = source_epsg(frame)
    if epsg is None:
        raise ValueError(f"vector source CRS needs an explicit EPSG declaration: {path}")
    return epsg if epsg != project_epsg else None


def _relative(path: Path, project: Path) -> str:
    """A source path relative to the project file, so the folder can be moved as a unit."""

    import os

    return os.path.relpath(str(path), str(project.parent)).replace("\\", "/")


def write_combined_project(
    output_path: Path,
    *,
    title: str,
    target_epsg: int,
    targets: Path | None = None,
    sample_points: Path | None = None,
    ferric_anomalies: Path | None = None,
    magnetic_bodies: Path | None = None,
    magnetic_bodies_3d: Path | None = None,
    magnetic_voxels_3d: Path | None = None,
    magnetic_amplitude: Path | None = None,
    residual_tmi: Path | None = None,
    euler_solutions: Path | None = None,
    terrain: Path | None = None,
    drone_hillshade: Path | None = None,
    orthomosaic: Path | None = None,
    orthomosaic_detail: Path | None = None,
    block_coverage: Path | None = None,
    boundary: Path | None = None,
    boundary_layer: str = "license_boundary",
    basemap_url: str | None = None,
    basemap_name: str = "Esri World Imagery",
) -> CombinedProject:
    """Assemble whichever of the evidence products exist into one project."""

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    layers: list[QgzLayer] = []
    missing: list[str] = []

    def vector(
        label: str,
        path: Path | None,
        layer_name: str,
        geometry: str,
        group: str,
        symbol=None,
        visible: bool = True,
        subset: str | None = None,
    ) -> None:
        if path is None or not Path(path).is_file():
            missing.append(label)
            return
        layers.append(
            QgzLayer(
                name=label,
                source=f"{_relative(Path(path), output_path)}|layername={layer_name}",
                geometry=geometry,
                group=group,
                symbol=symbol,
                visible=visible,
                subset_string=subset,
                epsg=_source_epsg(Path(path), layer_name, target_epsg),
                read_only=True,
            )
        )

    def raster(
        label: str,
        path: Path | None,
        group: str,
        *,
        kind: str = "pseudocolor",
        ramp: str = "spectral",
        visible: bool = True,
        opacity: float = 1.0,
    ) -> None:
        if path is None or not Path(path).is_file():
            missing.append(label)
            return
        style: RasterStyle | None = None
        # An RGB layer needs no stretch, so its data is never read. That matters: an orthomosaic
        # VRT can be a hundred gigapixels across tens of gigabytes on a slow disk, and computing
        # percentiles it will not use would dominate the cost of writing the project.
        bounds = None if kind == "rgb" else _raster_range(Path(path), ramp)
        if kind == "rgb":
            style = RasterStyle(kind="rgb", opacity=opacity)
        elif bounds is not None:
            low, high = bounds
            style = RasterStyle(
                kind="pseudocolor",
                minimum=low,
                maximum=high,
                ramp=_ramp(ramp, low, high),
                opacity=opacity,
                continuous_legend=True,
            )
        layers.append(
            QgzLayer(
                name=label,
                source=_relative(Path(path), output_path),
                geometry="Raster",
                group=group,
                provider="gdal",
                visible=visible,
                raster_style=style,
                read_only=True,
            )
        )

    # The markers themselves, and the assays and bodies that argue for them.
    vector(
        "Rock-chip targets (ranked)",
        targets,
        "rock_chip_target",
        "Point",
        TARGETS,
        symbol=_marker("214,26,26,255", "3.4"),
    )
    vector(
        "Assayed samples, anomalous",
        sample_points,
        "sample_element_point",
        "Point",
        GEOCHEMISTRY,
        symbol=_marker("242,184,13,255", "2.4", outline="60,40,0,255", width="0.3"),
        subset="anomalous_count > 0",
    )
    # The same points again, unfiltered: what was sampled and found nothing is evidence too.
    if sample_points is not None and Path(sample_points).is_file():
        layers.append(
            QgzLayer(
                name="Assayed samples, all",
                source=f"{_relative(Path(sample_points), output_path)}|layername=sample_element_point",
                geometry="Point",
                group=GEOCHEMISTRY,
                symbol=_marker("150,150,150,200", "1.6", outline="90,90,90,255", width="0.2"),
                visible=False,
                epsg=_source_epsg(Path(sample_points), "sample_element_point", target_epsg),
                read_only=True,
            )
        )

    vector(
        "Magnetic bodies (MVI)",
        magnetic_bodies,
        "magnetic_body",
        "Polygon",
        MAGNETICS,
        symbol=(
            "fill",
            {"color": "180,60,200,90", "outline_color": "120,0,150,255", "outline_width": "0.4"},
        ),
    )
    # The 3-D members: these are what make the QGIS 3D map show anything. A MultiPolygon Z
    # surface and a PointZ cloud both stay invisible in a 3D view until the project carries a
    # separate 3D renderer for them, which is why they are added with explicit 3D styles rather
    # than relying on the 2D symbology above.
    if magnetic_bodies_3d is not None and Path(magnetic_bodies_3d).is_file():
        layers.append(
            QgzLayer(
                name="Magnetic bodies, 3-D surfaces",
                source=f"{_relative(Path(magnetic_bodies_3d), output_path)}|layername=inversion_bodies",
                geometry="MultiPolygon",
                group=MAGNETICS,
                visible=True,
                read_only=True,
                polygon_3d_style=Polygon3DStyle(
                    diffuse_color="180,60,200,255", ambient_color="90,30,100,255", opacity=0.85
                ),
            )
        )
    else:
        missing.append("Magnetic bodies, 3-D surfaces")
    if magnetic_voxels_3d is not None and Path(magnetic_voxels_3d).is_file():
        layers.append(
            QgzLayer(
                name="Magnetic voxels, 3-D",
                source=f"{_relative(Path(magnetic_voxels_3d), output_path)}|layername=inversion_voxels",
                geometry="Point",
                group=MAGNETICS,
                visible=False,
                read_only=True,
                point_3d_style=Point3DStyle(
                    shape="cube", size_x_m=25.0, size_y_m=25.0, size_z_m=25.0
                ),
            )
        )
    else:
        missing.append("Magnetic voxels, 3-D")
    vector(
        "Euler depth solutions",
        euler_solutions,
        "euler_solutions",
        "Point",
        MAGNETICS,
        visible=False,
    )
    raster("MVI amplitude, 50 m depth", magnetic_amplitude, MAGNETICS, ramp="spectral")
    raster("Residual TMI (merged)", residual_tmi, MAGNETICS, ramp="diverging", visible=False)

    vector(
        "Ferric-oxide anomalies",
        ferric_anomalies,
        "ferric_oxide_anomaly",
        "Polygon",
        IMAGERY,
        symbol=(
            "fill",
            {"color": "200,80,20,160", "outline_color": "120,40,0,255", "outline_width": "0.3"},
        ),
    )
    raster("Orthomosaic (harmonised, display)", orthomosaic, IMAGERY, kind="rgb", visible=False)
    # The full-resolution masters carry no overviews, so a licence-scale draw reads most of them.
    # They are offered for zooming in on an outcrop, switched off, beneath the display copy.
    raster(
        "Orthomosaic (harmonised, full resolution)",
        orthomosaic_detail,
        IMAGERY,
        kind="rgb",
        visible=False,
    )

    raster("Survey terrain (drape-derived)", terrain, TERRAIN, ramp="terrain", visible=True)
    raster("Drone hillshade", drone_hillshade, TERRAIN, kind="gray", visible=False)

    vector(
        "Drone block coverage",
        block_coverage,
        "drone_block_coverage",
        "Polygon",
        CONTEXT,
        symbol=("fill", {"color": "0,0,0,0", "outline_color": "0,120,200,255"}),
        visible=False,
    )
    vector(
        "Licence boundary",
        boundary,
        boundary_layer,
        "LineString",
        CONTEXT,
        symbol=_line("20,20,20,255", "0.7"),
    )

    # The basemap goes last so it sits at the bottom of the tree, under everything else.
    if basemap_url:
        layers.append(
            QgzLayer(
                name=basemap_name,
                # QGIS reads an XYZ service through its WMS provider with a type=xyz URI. The
                # tile pyramid is EPSG:3857, which QGIS reprojects into the project CRS as it
                # draws; zoomLevel bounds keep it from requesting tiles no server has.
                source=(
                    "type=xyz&zmin=0&zmax=19&url="
                    + basemap_url.replace("&", "%26").replace("=", "%3D")
                ),
                geometry="Raster",
                group=CONTEXT,
                provider="wms",
                visible=False,
                epsg=3857,
                read_only=True,
            )
        )

    if not layers:
        raise ValueError("none of the evidence products exist; there is nothing to assemble")

    extent = _extent(targets, magnetic_bodies, sample_points)
    names = {layer.name for layer in layers}
    terrain_name = (
        "Survey terrain (drape-derived)" if "Survey terrain (drape-derived)" in names else None
    )
    write_layered_qgz(
        output_path,
        epsg=target_epsg,
        title=title,
        layers=layers,
        initial_extent=extent,
        terrain_layer_name=terrain_name,
        # Exaggeration stays at 1: the bodies and voxels carry true elevations and QGIS
        # exaggerates only the terrain, so anything above 1 would float the ground off the
        # very model it is meant to sit under.
        terrain_exaggeration=1.0,
        terrain_view_name="Targets, bodies and terrain in 3D",
    )
    return CombinedProject(
        path=output_path,
        layers=tuple(layer.name for layer in layers),
        missing=tuple(missing),
    )


def _extent(*candidates: Path | None) -> QgzExtent | None:
    """Open on the targets where they exist, so the project lands on the argument, not the map."""

    import geopandas as gpd

    for candidate in candidates:
        if candidate is None or not Path(candidate).is_file():
            continue
        try:
            frame = gpd.read_file(candidate)
        except Exception:  # noqa: BLE001 - fall through to the next candidate
            continue
        if not len(frame):
            continue
        xmin, ymin, xmax, ymax = (float(v) for v in frame.total_bounds)
        pad = max(500.0, 0.15 * max(xmax - xmin, ymax - ymin))
        return QgzExtent(xmin - pad, ymin - pad, xmax + pad, ymax + pad)
    return None
