"""How a raster is stretched for display."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.spatial import raster_writers


def display_range(
    path: Path,
    *,
    lower: float = 2.0,
    upper: float = 98.0,
    bands: tuple[int, ...] = (1,),
) -> tuple[float, float]:
    """Percentile bounds for displaying a raster, read from its coarsest overview.

    A min/max stretch is at the mercy of a single interpolation spike, which is exactly what a
    mosaic of independently-processed blocks produces at its seams; the result is a layer whose
    whole real range sits in one or two shades. Percentiles clip the tails instead.

    The coarsest overview is enough for this — it is a decimated average of the same surface, and
    reading it costs a few megabytes rather than the whole raster.
    """

    import numpy as np
    import rasterio

    if not bands:
        raise ValueError("display range needs at least one raster band")
    with rasterio.open(path) as reader:
        if any(index < 1 or index > reader.count for index in bands):
            raise ValueError(f"display-range bands {bands} exceed raster band count {reader.count}")
        overviews = reader.overviews(bands[0])
        factor = overviews[-1] if overviews else 1
        data = raster_writers.read_physical(
            reader,
            list(bands),
            out_shape=(
                len(bands),
                max(1, reader.height // factor),
                max(1, reader.width // factor),
            ),
        )
    values = np.ma.compressed(data.astype("float64"))
    values = values[np.isfinite(values)]
    if values.size == 0:
        return 0.0, 1.0
    low = float(np.percentile(values, lower))
    high = float(np.percentile(values, upper))
    if high <= low:
        # A constant or near-constant band still has to produce a valid stretch.
        high = low + max(abs(low) * 1e-6, 1e-6)
    return low, high
