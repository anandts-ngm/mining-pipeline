"""Whether an image a product draws is data or a picture, and how each is resampled.

Data (a grid of measured or modelled values, a class map, a model's drape or depth slice) is
drawn cell for cell wherever it is shown: on a sheet each pixel takes the cell beneath it, in
QGIS a layer is resampled by nearest cell, in the 3-D view an image is magnified by nearest
pixel, and between coordinate systems a cell is moved, never blended. A value between two cells
is one no run holds.

A picture is context the data are read against, never read itself: the terrain's hillshade and
the satellite natural colour beneath the maps and on the 3-D view's ground. Drawn cell for cell
its pixels show as blocks that are not in the ground, so it is resampled bilinearly in every
step (the owner's exception of 18 November 2026): moved between coordinate systems, sampled to
shade another image, drawn on a sheet, in QGIS and magnified in the 3-D view. Nothing a product
quotes is read from a picture.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["ImageKind"]


class ImageKind(StrEnum):
    """What an image is, which fixes how every product resamples it."""

    DATA = "data"
    PICTURE = "picture"

    @property
    def sheet_interpolation(self) -> str:
        """Matplotlib's ``interpolation`` for the image on a sheet: ``none`` keeps a data raster
        at its own cells in a PDF and takes each PNG pixel from the cell beneath it."""

        return "bilinear" if self is ImageKind.PICTURE else "none"

    @property
    def warp(self):
        """The ``rasterio`` resampling that moves the image between coordinate systems."""

        from rasterio.enums import Resampling

        return Resampling.bilinear if self is ImageKind.PICTURE else Resampling.nearest

    @property
    def qgis_resampling(self) -> str:
        """The resampling of the image's QGIS layer (``qgis_project.RasterStyle``)."""

        return "bilinear" if self is ImageKind.PICTURE else "nearest"

    @property
    def texture_filter(self) -> str:
        """How the 3-D view magnifies the image (``scene_compose.ground_image``): ``linear``
        between pixels for a picture, ``nearest`` pixel for data."""

        return "linear" if self is ImageKind.PICTURE else "nearest"
