"""Whether an image a product draws is data, a surface or a picture, and how each is resampled.

Data (a grid of measured or modelled values, a class map, a model's drape or depth slice) is
drawn cell for cell wherever it is shown: on a sheet each pixel takes the cell beneath it, in
QGIS a layer is resampled by nearest cell, in the 3-D view an image is magnified by nearest
pixel, and between coordinate systems a cell is moved, never blended. A value between two cells
is one no run holds.

A surface is data whose cells are finer than what they resolve, or a grid that is an
interpolated continuous surface already, which the owner agreed on 2 December 2026 to draw
between the centres of its cells: the deposit maps, the geochemical zonation's surfaces and the
magnetic grids (``between_centres``). On a sheet it is drawn by
``map_sheets.draw_surface``, which interpolates the values themselves between the centres at
the page's resolution; the 3-D view does the same at every screen pixel from the cells' values,
colouring the interpolated value and contouring it there (``scene_value_drape``), its edge where
the cells' validity interpolated alike falls to one half. Its raster stays data: moved between
coordinate systems by cell and drawn in QGIS by nearest cell, the values every number is quoted
from.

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
    SURFACE = "surface"
    PICTURE = "picture"

    @property
    def sheet_interpolation(self) -> str:
        """Matplotlib's ``interpolation`` for the image on a sheet: ``none`` keeps a data raster
        at its own cells in a PDF and takes each PNG pixel from the cell beneath it, and a
        surface arrives already drawn between its centres (``map_sheets.draw_surface``)."""

        return "bilinear" if self is ImageKind.PICTURE else "none"

    @property
    def warp(self):
        """The ``rasterio`` resampling that moves the image between coordinate systems: a
        surface's cells are moved as data's are, and drawn between their centres afterwards."""

        from rasterio.enums import Resampling

        return Resampling.bilinear if self is ImageKind.PICTURE else Resampling.nearest

    @property
    def qgis_resampling(self) -> str:
        """The resampling of the image's QGIS layer (``qgis_project.RasterStyle``): a surface's
        raster is its cells, the values, beside the contour layers drawn between them."""

        return "bilinear" if self is ImageKind.PICTURE else "nearest"

    @property
    def texture_filter(self) -> str:
        """How the 3-D view magnifies the image (``scene_compose.ground_image``): ``linear``
        between pixels for a picture and for a surface, whose pixels are its cells' centres
        (a surface drawn from its values interpolates them, not colours:
        ``scene_value_drape``), ``nearest`` pixel for data."""

        return "nearest" if self is ImageKind.DATA else "linear"
