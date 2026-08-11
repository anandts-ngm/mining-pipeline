"""First-pass lineament extraction from multi-azimuth hillshades (deterministic CV).

Canny edge detection on each azimuth hillshade, a consensus stack across *independent*
illumination axes (an edge must appear under >= 2 of them — single-axis edges are mostly
illumination artefacts), then a probabilistic Hough transform to straight segments,
georeferenced via the raster transform and filtered by length.

Independence is the load-bearing word. Hillshades lit from opposite azimuths are one
computation with the sign flipped: a slope break is bright-then-dark under 135 and
dark-then-bright under 315, and an edge detector finds it in both. Counting those as two
confirmations satisfies the consensus rule without meeting it, so azimuths are folded modulo
180 into illumination *families* and corroboration must come from a genuinely different look
direction. See :func:`illumination_family`.

**Every output is a MACHINE DRAFT of an interpretive product** — the parameters are
deterministic, but "is this line a fault or a road?" is geology. Outputs are stamped
"Machine draft — requires geologist review" and must never feed scoring without that review.
scikit-image is an optional ``[dem]``-extra dependency; callers degrade gracefully (skip with
a note) when :class:`LineamentError` is raised.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import cast

import numpy as np

DRAFT_VALIDATION = "Machine draft — requires geologist review"
DRAFT_LIMITATION = (
    "Automated edge/Hough extraction; may include roads/rivers/artefacts — not a structural "
    "interpretation until reviewed; never ore proof"
)


class LineamentError(RuntimeError):
    """Raised when lineament extraction cannot run (scikit-image missing, bad inputs)."""


@dataclass(frozen=True)
class LineamentParams:
    canny_sigma: float = 2.0
    min_family_support: int = 2  # edge must appear under >= this many independent look directions
    hough_threshold: int = 10
    hough_line_length_px: int = 40  # ~500 m at 12.5 m pixels
    hough_line_gap_px: int = 3
    min_length_m: float = 500.0


_AZIMUTH_IN_NAME = re.compile(r"(?:az|azimuth)[_-]?(\d{1,3})|_(\d{1,3})deg", re.IGNORECASE)


def illumination_family(path: Path) -> str:
    """The independent illumination axis a hillshade belongs to.

    Azimuths 180 degrees apart light the same slope break from opposite sides and are not
    independent evidence of it, so they fold to one family. A filename carrying no recognisable
    azimuth is treated as its own family: unknown provenance must not silently merge with
    another raster's evidence, and the conservative direction here is to keep them separate.
    """

    match = _AZIMUTH_IN_NAME.search(path.stem)
    if match is None:
        return f"file:{path.stem}"
    azimuth = int(match.group(1) or match.group(2))
    return f"axis:{azimuth % 180:03d}"


def extract_lineaments(hillshade_paths: list[Path], *, params: LineamentParams = LineamentParams()):
    """Draft lineament segments from >= 2 co-registered azimuth hillshades.

    Returns a GeoDataFrame of LineStrings (length_m, azimuth_deg, n_azimuths + draft stamps)
    in the hillshades' CRS.
    """
    try:
        canny = import_module("skimage.feature").canny
        probabilistic_hough_line = import_module("skimage.transform").probabilistic_hough_line
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise LineamentError("scikit-image not installed (pip install scikit-image)") from exc

    import geopandas as gpd
    import rasterio
    from affine import Affine
    from shapely.geometry import LineString

    if len(hillshade_paths) < 2:
        raise LineamentError(f"need >= 2 azimuth hillshades, got {len(hillshade_paths)}")

    # Edges are accumulated per illumination family, not per file: two reciprocal azimuths
    # contribute one mask between them, so the consensus threshold counts independent looks.
    family_edges: dict[str, np.ndarray] = {}
    transform: Affine | None = None
    crs = None
    shape: tuple[int, int] | None = None
    for path in sorted(hillshade_paths):
        with rasterio.open(path) as ds:
            arr = ds.read(1).astype("float32")
            nodata = ds.nodata
            if transform is None:
                transform, crs, shape = ds.transform, ds.crs, arr.shape
            elif arr.shape != shape:
                raise LineamentError(f"hillshade grids differ: {path.name} is {arr.shape}")
        invalid = np.isnan(arr) if nodata is None else (arr == nodata) | np.isnan(arr)
        arr[invalid] = float(np.nanmedian(arr[~invalid])) if (~invalid).any() else 0.0
        lo, hi = np.percentile(arr, (2, 98))
        norm = np.clip((arr - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
        edges = canny(norm, sigma=params.canny_sigma)
        edges[invalid] = False
        family = illumination_family(path)
        previous = family_edges.get(family)
        family_edges[family] = edges if previous is None else (previous | edges)

    if len(family_edges) < params.min_family_support:
        raise LineamentError(
            f"need >= {params.min_family_support} independent illumination axes, got "
            f"{len(family_edges)} from {len(hillshade_paths)} hillshade(s): "
            f"{sorted(family_edges)}"
        )

    assert transform is not None
    support = np.zeros(next(iter(family_edges.values())).shape, dtype="uint8")
    for mask in family_edges.values():
        support += mask.astype("uint8")
    consensus = support >= params.min_family_support
    segments = probabilistic_hough_line(
        consensus,
        threshold=params.hough_threshold,
        line_length=params.hough_line_length_px,
        line_gap=params.hough_line_gap_px,
    )

    draw_line = import_module("skimage.draw").line

    records: list[dict[str, object]] = []
    geoms = []
    for (c0, r0), (c1, r1) in segments:
        x0, y0 = cast(tuple[float, float], transform * (c0 + 0.5, r0 + 0.5))
        x1, y1 = cast(tuple[float, float], transform * (c1 + 0.5, r1 + 0.5))
        line = LineString([(x0, y0), (x1, y1)])
        if line.length < params.min_length_m:
            continue
        azimuth = (math.degrees(math.atan2(x1 - x0, y1 - y0))) % 180.0
        # How many independent looks actually saw *this* segment, sampled along it. The median
        # rather than the maximum: one strongly-lit pixel should not speak for the whole line.
        rows, cols = draw_line(int(r0), int(c0), int(r1), int(c1))
        families_here = int(np.median(support[rows, cols]))
        records.append(
            {
                "length_m": round(line.length, 1),
                "azimuth_deg": round(azimuth, 1),
                # Breadth of the input, then the support this segment earned from it. The second
                # is the honest number: the first is identical for every row.
                "n_azimuths": int(len(hillshade_paths)),
                "n_illumination_axes": int(len(family_edges)),
                "evidence_axes": families_here,
                "validation_status": DRAFT_VALIDATION,
                "limitation": DRAFT_LIMITATION,
                "source": "multi-azimuth hillshade Canny+Hough (deterministic first pass)",
            }
        )
        geoms.append(line)
    return gpd.GeoDataFrame(records, geometry=geoms, crs=crs)  # ty: ignore[no-matching-overload]
