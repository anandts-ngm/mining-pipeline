"""Ferric-oxide staining mapped from radiometrically harmonised drone imagery.

Iron oxides - haematite, goethite, jarosite - absorb strongly in the blue and reflect in the red.
That is why a gossan looks rust-coloured, and it is the one mineralogical statement ordinary RGB
imagery can support: the ratio of red to blue reflectance rises where ferric iron coats the rock.
This computes that ratio over the drone orthomosaics and reports where it stands above the
ground's own background.

**What the index is.** ``(R - B) / (R + B)`` on linearised reflectance, bounded to [-1, 1]. The
linearisation matters: an sRGB ortho is gamma-encoded, and ratioing the encoded values compresses
exactly the bright end where staining lives. The normalised form is preferred over a plain R/B
because it is bounded, is stable as brightness varies, and does not divide by a near-zero blue in
shadow.

**Why harmonised imagery is required.** The index is a ratio, so it survives a uniform exposure
change - but not a per-block one. Blocks flown at different times of day differ in illumination
colour, and an unharmonised mosaic would show block seams as ferric anomalies. The radiometric
harmonisation that equalises the blocks is what makes one threshold meaningful across all of them.

**What it is not.** This is ferric-oxide *staining*, not mineralogy. It cannot separate haematite
from goethite, nor weathering stain on barren rock from a true gossan, and it responds to any
red-brown material including some sedimentary units and disturbed ground. It is one evidence line
among several, which is the whole reason it is fused with magnetics and assays rather than read
alone.

**Vegetation and shadow are excluded**, not thresholded around. Green vegetation has its own
red-blue relationship and would otherwise read as moderately ferric; deep shadow has almost no
signal to ratio and produces noise that the fence would happily call anomalous.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "FerricLayer",
    "DEFAULT_CELL_M",
    "block_ferric_index",
    "ferric_index",
    "write_ferric_layer",
]

#: Working cell for the anomaly layer, metres. The orthos are ~3 cm, which is far finer than any
#: rock-chip decision needs and would make a 50-gigapixel raster; a metre still resolves a vein.
DEFAULT_CELL_M = 1.0

#: Excess green above which a pixel is treated as vegetation rather than rock.
VEGETATION_EXG = 0.06

#: Linear reflectance bounds outside which a pixel carries too little or too much signal to ratio.
SHADOW_BELOW = 0.02
GLARE_ABOVE = 0.97

#: An anomaly smaller than this is below what a field party could relocate and sample.
MIN_ANOMALY_AREA_M2 = 25.0


@dataclass(frozen=True)
class FerricLayer:
    """The ferric index raster, its anomaly polygons, and how the threshold was set."""

    raster: Path
    polygons: Path | None
    fence: float
    reason: str
    blocks: int
    anomaly_count: int
    anomaly_area_m2: float
    masked_fraction: float
    metadata: dict[str, Any]


def _linearise(channel):
    """sRGB electro-optical transfer function, inverted, to get linear reflectance."""

    import numpy as np

    value = np.clip(channel.astype("float32") / 255.0, 0.0, 1.0)
    return np.where(value <= 0.04045, value / 12.92, ((value + 0.055) / 1.055) ** 2.4)


def ferric_index(red, green, blue, *, alpha=None):
    """``(R - B) / (R + B)`` on linear reflectance, with vegetation, shadow and glare removed.

    Returns the index with NaN wherever the pixel cannot honestly carry one.
    """

    import numpy as np

    r, g, b = _linearise(red), _linearise(green), _linearise(blue)
    brightness = (r + g + b) / 3.0
    # Excess green separates living vegetation from rock far more cleanly than any single band.
    excess_green = 2.0 * g - r - b

    total = r + b
    with np.errstate(invalid="ignore", divide="ignore"):
        index = np.where(total > 0, (r - b) / total, np.nan)

    usable = (
        np.isfinite(index)
        & (excess_green < VEGETATION_EXG)
        & (brightness > SHADOW_BELOW)
        & (brightness < GLARE_ABOVE)
    )
    if alpha is not None:
        usable &= alpha > 0
    return np.where(usable, index, np.nan).astype("float32")


def _horizontal_epsg(crs) -> int | None:
    """The horizontal EPSG of a raster whose CRS may be compound (projected plus vertical)."""

    if crs is None:
        return None
    from pyproj import CRS

    try:
        parsed = CRS.from_user_input(crs.to_wkt() if hasattr(crs, "to_wkt") else crs)
    except Exception:  # noqa: BLE001 - an unparseable CRS is simply unusable here
        return None
    code = parsed.to_epsg()
    if code is not None:
        return int(code)
    for component in parsed.sub_crs_list or ():
        if component.is_projected or component.is_geographic:
            sub = component.to_epsg()
            if sub is not None:
                return int(sub)
    return None


def block_ferric_index(ortho_path: Path, *, cell_m: float = DEFAULT_CELL_M):
    """The ferric index for one ortho block, read decimated to ``cell_m``.

    The ortho is read at the working cell rather than in full: a 3 cm mosaic of one block is well
    over a gigapixel, and averaging to a metre before ratioing also suppresses the per-pixel noise
    that a fence would otherwise pick up as a rash of tiny anomalies.
    """

    import numpy as np
    import rasterio
    from rasterio.enums import Resampling

    with rasterio.open(ortho_path) as raster:
        scale = max(1, int(round(cell_m / abs(raster.transform.a))))
        height = max(1, raster.height // scale)
        width = max(1, raster.width // scale)
        bands = min(raster.count, 4)
        data = raster.read(
            indexes=list(range(1, bands + 1)),
            out_shape=(bands, height, width),
            resampling=Resampling.average,
        )
        transform = raster.transform * raster.transform.scale(
            raster.width / width, raster.height / height
        )
        epsg = _horizontal_epsg(raster.crs)

    alpha = data[3] if bands >= 4 else None
    index = ferric_index(data[0], data[1], data[2], alpha=alpha)
    return index, transform, epsg, float(np.isnan(index).mean())


def write_ferric_layer(
    ortho_paths,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    cell_m: float = DEFAULT_CELL_M,
    nodata: float = -9999.0,
) -> FerricLayer:
    """Write the ferric index for every block and the anomaly polygons above the campaign fence.

    The threshold is a Tukey upper fence taken over every block together, not per block: one
    campaign-wide background is what makes a polygon in one block comparable with a polygon in
    another, and it is only defensible because the imagery was harmonised first. The same fence
    the geochemistry uses, for the same reason - a percentile would promote a fixed share of any
    scene whether or not the ground carries anything.
    """

    import json

    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio.features import shapes
    from scipy import ndimage
    from shapely.geometry import shape

    from mining_pipeline.core.geochemistry.geochem import background_fence

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{data_prefix}_Ferric_Oxide"

    blocks: list[tuple[Path, Any, Any, int]] = []
    sample: list[np.ndarray] = []
    masked_total = 0.0
    for path in [Path(p) for p in ortho_paths]:
        if not path.is_file():
            continue
        index, transform, epsg, masked = block_ferric_index(path, cell_m=cell_m)
        if epsg is not None and epsg != target_epsg:
            raise ValueError(
                f"{path.name} is in EPSG:{epsg}, not the project's EPSG:{target_epsg}; "
                "reproject it rather than mixing grids"
            )
        blocks.append((path, index, transform, epsg or target_epsg))
        masked_total += masked
        finite = index[np.isfinite(index)]
        if finite.size:
            # A bounded sample per block keeps the fence from being dominated by the largest one.
            sample.append(np.random.default_rng(0).choice(finite, size=min(200_000, finite.size)))
    if not blocks:
        raise ValueError("no readable orthomosaic was given")

    pooled = np.concatenate(sample) if sample else np.array([], dtype="float32")
    # The fence engine works on positive, lognormal populations; the index spans [-1, 1], so it
    # is shifted into positive territory and the fence shifted back, leaving the shape untouched.
    fence, reason = background_fence(pooled + 1.0, ceiling_ppm=2.0)
    threshold = float(fence - 1.0) if fence is not None else float("nan")

    rows: list[dict[str, Any]] = []
    written_raster: Path | None = None
    for path, index, transform, _epsg in blocks:
        block_id = path.stem.replace("_ORTHO_MASTER", "")
        profile = {
            "driver": "GTiff",
            "width": index.shape[1],
            "height": index.shape[0],
            "count": 1,
            "dtype": "float32",
            "crs": f"EPSG:{target_epsg}",
            "transform": transform,
            "nodata": nodata,
            "compress": "DEFLATE",
            "predictor": 3,
            "tiled": True,
        }
        block_raster = output_dir / f"{stem}_{block_id}.tif"
        with rasterio.open(block_raster, "w", **profile) as sink:
            sink.write(np.where(np.isfinite(index), index, nodata).astype("float32"), 1)
        written_raster = written_raster or block_raster

        if not np.isfinite(threshold):
            continue
        anomalous = np.isfinite(index) & (index > threshold)
        if not anomalous.any():
            continue
        # Label first, so each polygon's statistics come from its own pixels rather than the
        # block's: a patch is worth visiting for how strong it is, not for its neighbours.
        labels, count = ndimage.label(anomalous)
        if not count:
            continue
        maxima = ndimage.maximum(index, labels=labels, index=range(1, count + 1))
        means = ndimage.mean(index, labels=labels, index=range(1, count + 1))
        for geometry, value in shapes(labels.astype("int32"), mask=anomalous, transform=transform):
            label = int(value)
            if label < 1:
                continue
            polygon = shape(geometry)
            if polygon.area < MIN_ANOMALY_AREA_M2:
                continue
            rows.append(
                {
                    "block_id": block_id,
                    "area_m2": float(polygon.area),
                    "ferric_index_max": float(np.atleast_1d(maxima)[label - 1]),
                    "ferric_index_mean": float(np.atleast_1d(means)[label - 1]),
                    "geometry": polygon,
                }
            )

    polygons_path: Path | None = None
    if rows:
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            rows, geometry="geometry", crs=f"EPSG:{target_epsg}"
        )
        polygons_path = output_dir / f"{stem}_Anomalies.gpkg"
        if polygons_path.exists():
            polygons_path.unlink()
        frame.to_file(polygons_path, layer="ferric_oxide_anomaly", driver="GPKG")

    metadata = {
        "index": "(R - B) / (R + B) on linearised sRGB reflectance",
        "blocks": len(blocks),
        "cell_m": cell_m,
        "fence": threshold,
        "fence_reason": reason,
        "fence_basis": "Tukey upper fence over all blocks pooled, valid only because the "
        "orthomosaics were radiometrically harmonised to a common reference",
        "vegetation_excess_green_above": VEGETATION_EXG,
        "shadow_reflectance_below": SHADOW_BELOW,
        "glare_reflectance_above": GLARE_ABOVE,
        "masked_fraction_mean": masked_total / len(blocks),
        "anomalies": len(rows),
        "caveat": (
            "ferric-oxide staining, not mineralogy: this cannot separate haematite from goethite, "
            "nor a true gossan from weathering stain or red lithology, and is intended as one "
            "evidence line to be read with the magnetics and the assays"
        ),
    }
    (output_dir / f"{stem}.json").write_text(
        json.dumps(metadata, indent=2, default=str) + "\n", encoding="utf-8"
    )
    return FerricLayer(
        raster=written_raster or output_dir,
        polygons=polygons_path,
        fence=threshold,
        reason=reason,
        blocks=len(blocks),
        anomaly_count=len(rows),
        anomaly_area_m2=float(sum(row["area_m2"] for row in rows)),
        masked_fraction=masked_total / len(blocks),
        metadata=metadata,
    )
