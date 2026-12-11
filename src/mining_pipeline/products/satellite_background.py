"""A satellite natural-colour image as the faded background of a package's maps and QGIS project,
so the ground beneath the data can be recognised, and as the picture the 3-D view lays on its
terrain.

A package or a view draws the image only from a sealed ``remote-sensing.process`` run it names
(``satellite_run``); one that names none draws as before. The image is the run's Sentinel-2 L2A
natural colour of the scene clearest over the licence (:func:`natural_colour_scene`): bands B4,
B3 and B2 from 0 to ``NATURAL_COLOUR_MAXIMUM`` reflectance with one sRGB gamma
(:func:`natural_rgba`). A package's background is multiplied by the terrain's relief shading and
kept subordinate to the data: its saturation is cut to ``BACKGROUND_SATURATION`` and it is drawn
at ``BACKGROUND_OPACITY``. The 3-D view's picture keeps the natural colour whole
(:meth:`Background.picture`), and the page lights it by the relief it is laid on. It is a picture,
not data (``image_kinds.ImageKind.PICTURE``): moved between coordinate systems, shaded and drawn
bilinearly on the sheets and in QGIS; the 3-D view draws it pixel by pixel, each pixel a block of
its own colour, as it draws every image (the owner's decision of 11 December 2026). Nothing here
computes a scientific quantity.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from mining_pipeline.products import map_sheets
from mining_pipeline.products.image_kinds import ImageKind

__all__ = [
    "BACKGROUND_OPACITY",
    "BACKGROUND_SATURATION",
    "NATURAL_COLOUR_LAYER",
    "NATURAL_COLOUR_MAXIMUM",
    "Background",
    "NaturalColourScene",
    "natural_colour_scene",
    "natural_rgba",
    "read_background",
    "scene_date",
    "srgb_image",
]

#: The name a ``remote-sensing.process`` run gives its natural-colour layer in its style record.
NATURAL_COLOUR_LAYER = "NaturalRGB"
#: The natural colour's display: surface reflectance from 0 to ``NATURAL_COLOUR_MAXIMUM`` mapped
#: onto the display range and sRGB-encoded (IEC 61966-2-1), the same for the red, green and blue
#: bands, so the colours stay as the eye sees the ground. A stretch per band, as the run's
#: composites take, would shift the hues.
NATURAL_COLOUR_MAXIMUM = 0.3
#: The share of the natural colour's saturation a background keeps, and how opaque it is drawn
#: over the hillshade on a sheet and over what lies beneath it in QGIS. Both are judgement:
#: thematic cartography keeps base information visually below the theme it carries (Dent,
#: Torguson and Hodler 2009, Cartography: Thematic Map Design, on visual hierarchy; Brewer 2016,
#: Designing Better Maps), and together they leave a quarter of the image's chroma, so its greens
#: and browns cannot be read as a value on any data palette while fields, tracks and outcrop stay
#: recognisable.
BACKGROUND_SATURATION = 0.5
BACKGROUND_OPACITY = 0.5
#: Rec. 709 luma weights, the grey a colour is desaturated towards.
LUMA = (0.2126, 0.7152, 0.0722)
#: How far beyond a project's opening extent its background reaches on every side, as a share of
#: the extent's longer side, so ground is still found when the view is moved a little.
PROJECT_MARGIN = 0.5


@dataclass(frozen=True)
class NaturalColourScene:
    """The Sentinel-2 natural-colour layer of a satellite run chosen to be drawn: its scene id, its
    file, every scene's usable share, the basis of the choice and the date it was acquired
    (ISO 8601), ``None`` where neither the run nor the scene id records one."""

    scene: str
    path: Path
    file: str
    usable_share: dict[str, float | None]
    basis: str
    acquired: str | None = None

    def selection(self) -> dict[str, Any]:
        return {
            "scene": self.scene,
            "file": self.file,
            "acquired": self.acquired,
            "usable_share": dict(self.usable_share),
            "basis": self.basis,
        }


def natural_colour_scene(run: Path, within=None) -> NaturalColourScene | None:
    """The Sentinel-2 L2A natural-colour layer (``NaturalRGB``) of a ``remote-sensing.process``
    run whose usable-pixel mask is clearest of cloud and shadow over ``within`` (a GeoDataFrame;
    the whole scene where none is given), the later scene where two are as clear; ``None`` where
    the run holds none. Every package draws this one scene."""

    import rasterio
    from rasterio.features import geometry_mask

    from mining_pipeline.products.satellite import LAYER_STYLES

    run = Path(run)
    layers = json.loads((run / LAYER_STYLES).read_text(encoding="utf-8")).get("layers", [])
    scenes = []
    for layer in layers:
        scene = str(layer.get("scene_id") or "")
        if layer.get("name") != NATURAL_COLOUR_LAYER or not scene.startswith("S2"):
            continue
        mask = next(
            (
                run / other["path"]
                for other in layers
                if other.get("scene_id") == scene and other.get("name") == "UsablePixelMask"
            ),
            None,
        )
        share = None
        if mask is not None and mask.is_file():
            with rasterio.open(mask) as dataset:
                usable = dataset.read(1, masked=True)
                counted = ~np.ma.getmaskarray(usable)
                if within is not None:
                    shapes = within.to_crs(dataset.crs.to_wkt()).geometry
                    counted &= ~geometry_mask(
                        [shape for shape in shapes if shape is not None],
                        out_shape=usable.shape,
                        transform=dataset.transform,
                    )
                share = float((usable.filled(0)[counted] == 1).mean()) if counted.any() else None
        scenes.append((scene, layer, share))
    if not scenes:
        return None
    scene, layer, _share = max(
        scenes, key=lambda item: (item[2] if item[2] is not None else -1.0, item[0])
    )
    return NaturalColourScene(
        scene=scene,
        path=run / layer["path"],
        file=str(layer["path"]),
        usable_share={item[0]: item[2] for item in scenes},
        basis="the scene whose usable-pixel mask (bare ground: cloud, shadow, snow, water and green "
        "vegetation screened out) is clearest "
        + ("over the licence" if within is not None else "over the scene"),
        acquired=_declared_dates(run).get(scene) or scene_date(scene),
    )


def _declared_dates(run: Path) -> dict[str, str]:
    """The acquisition date (ISO 8601) the run's specification declares for each scene, by
    scene id; a scene the run took from a provider's search carries its acquisition time
    there."""

    from mining_pipeline.core.remote_sensing.processing import MANIFEST

    manifest = Path(run) / MANIFEST
    if not manifest.is_file():
        return {}
    specification = json.loads(manifest.read_text(encoding="utf-8")).get("specification") or {}
    out = {}
    for item in specification.get("scenes") or []:
        found = _iso_date(str(item.get("acquisition_time") or "")[:10].replace("-", ""))
        if item.get("id") and found:
            out[str(item["id"])] = found
    return out


def scene_date(scene: str) -> str | None:
    """The acquisition date (ISO 8601, ``2025-10-11``) a satellite scene id carries: the first
    valid calendar date written as eight digits, with or without its time of day, as in
    ``S2_L2A_20261004T043231_T46TGR``, ``S2_L2A_20251011`` or the provider's
    ``S2B_MSIL2A_20250819T040551_N0511_R047_T47TPN_20250819T075113`` (sensing time first,
    processing time last). ``None`` where it carries none, so no id is ever printed as a date."""

    for found in re.finditer(r"(?<!\d)(\d{8})(?:T\d{6})?(?!\d)", scene):
        date = _iso_date(found.group(1))
        if date is not None:
            return date
    return None


def _iso_date(digits: str) -> str | None:
    from datetime import date

    if len(digits) != 8 or not digits.isdigit():
        return None
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:])).isoformat()
    except ValueError:
        return None


def srgb(linear: np.ndarray) -> np.ndarray:
    """Linear display values (0 to 1) sRGB-encoded (IEC 61966-2-1)."""

    return np.where(linear <= 0.0031308, 12.92 * linear, 1.055 * np.power(linear, 1 / 2.4) - 0.055)


def srgb_image(linear: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Three bands of linear display values (0 to 1) as an sRGB image, clear where ``valid`` is
    not."""

    image = np.zeros((*linear.shape[1:], 4), dtype=np.uint8)
    image[..., :3] = np.round(255 * np.moveaxis(srgb(linear), 0, -1))
    image[..., 3] = np.where(valid, 255, 0)
    return image


def _natural_linear(values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Three bands of Sentinel-2 surface reflectance (north row first) as linear display values,
    0 at no reflectance and 1 at ``NATURAL_COLOUR_MAXIMUM`` or above, the same for every band, and
    where every band holds a value."""

    return (
        np.clip(np.nan_to_num(values / NATURAL_COLOUR_MAXIMUM), 0.0, 1.0),
        np.isfinite(values).all(axis=0),
    )


def natural_rgba(values: np.ndarray) -> np.ndarray:
    """Three bands of Sentinel-2 surface reflectance as the natural colour the satellite sheets
    and the 3-D view draw: 0 to ``NATURAL_COLOUR_MAXIMUM`` with one sRGB gamma, an 8-bit RGBA
    image clear where a band holds no value."""

    return srgb_image(*_natural_linear(values))


def _shading(light: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """What an image of ``shape`` is multiplied by to shade it by the terrain: ``light`` (a
    hillshade, 0 to 1, sun 315/45, ``map_sheets.hillshade``) over the light flat ground receives,
    taken onto ``shape`` by the nearest cell; one where it holds no value. A Lambertian surface
    reflects in proportion to that light, so flat ground keeps its colour, a slope facing the sun
    brightens and one facing away darkens; it is a display of relief, not a correction of the
    reflectance."""

    light = np.ma.filled(np.ma.asarray(light, dtype=float), np.nan)
    for axis, size in enumerate(shape):
        if light.shape[axis] != size:
            held = light.shape[axis]
            index = np.minimum(((np.arange(size) + 0.5) * held / size).astype(int), held - 1)
            light = np.take(light, index, axis=axis)
    flat = float(map_sheets.hillshade(np.zeros((3, 3)), 1.0)[1, 1])
    return np.where(np.isfinite(light), light / flat, 1.0)


def _faded(values: np.ndarray, shading: np.ndarray | None) -> np.ndarray | None:
    """The natural colour ``values`` (three bands of reflectance, north row first), multiplied
    by ``shading`` where given, as the faded RGBA background (0 to 1), clear where a band holds
    no value; ``None`` where none holds one."""

    linear, valid = _natural_linear(values)
    if not valid.any():
        return None
    if shading is not None:
        linear = np.clip(linear * shading, 0.0, 1.0)
    encoded = srgb(linear)
    grey = np.tensordot(np.asarray(LUMA), encoded, axes=1)
    faded = grey + BACKGROUND_SATURATION * (encoded - grey)
    return np.dstack([*np.clip(faded, 0.0, 1.0), valid.astype(float)])


@dataclass(frozen=True)
class Background:
    """A package's background: the natural colour of ``scene`` from the run ``run_id``, shaded
    by ``terrain`` where one is given."""

    run_id: str
    scene: NaturalColourScene
    terrain: Path | None = None

    @property
    def title(self) -> str:
        return f"Sentinel-2 natural colour, {self.scene.acquired or 'date not recorded'}"

    @property
    def attribution(self) -> str:
        """The attribution the Copernicus data licence asks of modified Sentinel data, with the
        year the scene was acquired; without a year where its date is not recorded, rather than
        a year guessed or cut from the scene id."""

        year = f" {self.scene.acquired[:4]}" if self.scene.acquired else ""
        return f"Contains modified Copernicus Sentinel data{year}"

    @property
    def credit(self) -> str:
        """What a map drawn on the background prints in its corner: the image and its
        attribution."""

        return f"Background: {self.title}\n{self.attribution}"

    @property
    def statement(self) -> str:
        """What a package's Methods sheet says of its background."""

        shaded = (
            f", multiplied by the relief shading of {self.terrain.name} (sun 315/45) as the 3-D "
            "view's opening image is"
            if self.terrain is not None
            else ""
        )
        return (
            f"Background: the Sentinel-2 L2A natural colour (bands B4, B3 and B2) of "
            f"{self.scene.acquired or 'an unrecorded date'}, scene {self.scene.scene} of run "
            f"{self.run_id}, "
            f"{self.scene.basis}: reflectance 0 to {NATURAL_COLOUR_MAXIMUM:g} with one sRGB gamma"
            f"{shaded}, its saturation cut to {BACKGROUND_SATURATION:.0%} and drawn at "
            f"{BACKGROUND_OPACITY:.0%} opacity over the hillshade, so it shows the ground without "
            "competing with the data's colours (the saturation and opacity are judgement). It is "
            "context, not evidence: a picture, resampled and drawn bilinearly as the hillshade "
            f"beneath it is, while every data layer is drawn cell for cell. {self.attribution}."
        )

    def record(self) -> dict[str, Any]:
        """What a package's facts record of its background."""

        return {
            "run_id": self.run_id,
            "title": self.title,
            **self.scene.selection(),
            "saturation": BACKGROUND_SATURATION,
            "opacity": BACKGROUND_OPACITY,
            "shaded_by": None if self.terrain is None else self.terrain.name,
        }

    def image(
        self, frame, epsg: int, *, pixels: int = map_sheets.TERRAIN_PIXELS, light=None
    ) -> np.ndarray | None:
        """The background over ``frame`` (west, east, south, north) in ``epsg`` as an RGBA image
        (0 to 1, north row first, clear where the scene holds no value), ``pixels`` across, each
        pixel the scene interpolated bilinearly at its centre; ``light`` is the frame's hillshade
        on the same pixels, which shades it. ``None`` where the scene holds no value in the
        frame."""

        bounds = SimpleNamespace(xmin=frame[0], xmax=frame[1], ymin=frame[2], ymax=frame[3])
        values, _cell = map_sheets.raster_to_frame(
            self.scene.path, bounds, epsg, bands=[1, 2, 3], pixels=pixels, kind=ImageKind.PICTURE
        )
        shading = None if light is None else _shading(light, values.shape[1:])
        return _faded(values, shading)

    def picture(
        self, frame, epsg: int, *, most_side: int
    ) -> tuple[np.ndarray, tuple[float, float, float, float]] | None:
        """The natural colour over ``frame`` (west, east, south, north) in ``epsg``, neither faded
        nor shaded (:func:`natural_rgba`), on the scene's own cells (moved bilinearly from
        another CRS), with its extent (west, south, east, north); ``None`` where the scene holds
        no value in the frame. The 3-D view lays it on its terrain, whose page draws each of its
        pixels as a block of its own colour and lights it by the relief.

        Where the cells over the frame number more than ``most_side`` along a side, square
        blocks of them are drawn as one pixel each, the mean of the block's reflectance, clear
        where any of its cells holds no value; the cells left over at the east and south edges
        are left out. A mean is how a picture is made smaller without its finer detail aliasing
        into patterns the ground does not hold."""

        read = map_sheets.raster_window(
            self.scene.path, [1, 2, 3], frame, epsg, kind=ImageKind.PICTURE
        )
        if read is None:
            return None
        values, (west, east, south, north) = read
        rows, columns = values.shape[1:]
        block = math.ceil(max(rows, columns) / most_side)
        if block > 1:
            cell_x, cell_y = (east - west) / columns, (north - south) / rows
            rows, columns = rows // block, columns // block
            values = (
                values[:, : rows * block, : columns * block]
                .reshape(3, rows, block, columns, block)
                .mean(axis=(2, 4))
            )
            east, south = west + columns * block * cell_x, north - rows * block * cell_y
        if not np.isfinite(values).all(axis=0).any():
            return None
        return natural_rgba(values), (west, south, east, north)

    def ground(
        self, frame, epsg: int, relief: map_sheets.Relief | None = None
    ) -> map_sheets.Ground | None:
        """What a map panel over ``frame`` (west, east, south, north) draws beneath its data: the
        terrain's ``relief`` (or ``None``) with the background over it on the scene's own cells,
        moved bilinearly from another CRS, each shaded by the hillshade at its centre
        (``Relief.at``); both are pictures, drawn bilinearly (``ImageKind.PICTURE``). ``None``
        where the scene holds no value in the frame, so the panel draws its hillshade alone and
        names no background."""

        read = map_sheets.raster_window(
            self.scene.path, [1, 2, 3], frame, epsg, kind=ImageKind.PICTURE
        )
        if read is None:
            return None
        values, extent = read
        shading = None
        if relief is not None:
            rows, columns = values.shape[1:]
            west, east, south, north = extent
            x = west + (np.arange(columns) + 0.5) * (east - west) / columns
            y = north - (np.arange(rows) + 0.5) * (north - south) / rows
            shading = _shading(relief.at(x[None, :], y[:, None]), (rows, columns))
        image = _faded(values, shading)
        if image is None:
            return None
        return map_sheets.Ground(
            relief=relief, image=image, extent=extent, opacity=BACKGROUND_OPACITY,
            credit=self.credit,
        )  # fmt: skip

    def draw(
        self, axes, frame, epsg: int, relief: map_sheets.Relief | None = None, *, credit=True
    ) -> None:
        """Draw the background over ``frame`` (west, east, south, north) on ``axes``, above the
        terrain's ``relief`` the caller has drawn there itself, with its credit where
        ``credit``."""

        from dataclasses import replace

        ground = self.ground(frame, epsg, relief)
        if ground is not None:
            map_sheets.draw_relief(axes, replace(ground, relief=None), frame, credit=credit)

    def write_raster(self, path: Path, extent, epsg: int) -> Path | None:
        """The background over ``extent`` (west, south, east, north) widened by
        ``PROJECT_MARGIN`` and cut to the scene, at the scene's own cell, as an 8-bit RGB GeoTIFF
        at ``path``: 0 is no data, so a cell outside the scene is clear in QGIS. ``None`` where
        the scene does not reach the extent."""

        import rasterio
        from affine import Affine
        from rasterio.warp import transform_bounds

        from mining_pipeline.core.spatial.raster_writers import write_cog
        from mining_pipeline.products.sheet_package import padded

        with rasterio.open(self.scene.path) as dataset:
            crs = f"EPSG:{int(epsg)}"
            left, bottom, right, top = transform_bounds(dataset.crs, crs, *dataset.bounds)
            cell = min((right - left) / dataset.width, (top - bottom) / dataset.height)
        west, east, south, north = padded(
            (extent[0], extent[2], extent[1], extent[3]), PROJECT_MARGIN
        )
        west, south, east, north = (
            max(west, left),
            max(south, bottom),
            min(east, right),
            min(north, top),
        )
        if east - west < cell or north - south < cell:
            return None
        pixels = max(1, round((east - west) / cell))
        light = (
            map_sheets.frame_hillshade(
                self.terrain, (west, east, south, north), epsg, pixels=pixels
            )
            if self.terrain is not None
            else None
        )
        image = self.image((west, east, south, north), epsg, pixels=pixels, light=light)
        if image is None:
            return None
        valid = image[..., 3] > 0
        rgb = np.where(valid, np.clip(np.round(255 * image[..., :3].transpose(2, 0, 1)), 1, 255), 0)
        height, width = valid.shape
        transform = Affine((east - west) / width, 0.0, west, 0.0, -(north - south) / height, north)
        profile = {
            "driver": "GTiff", "height": height, "width": width, "count": 3, "dtype": "uint8",
            "crs": crs, "nodata": 0, "photometric": "RGB", "transform": transform,
        }  # fmt: skip
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = path.with_suffix(".tmp.tif")
        try:
            with rasterio.open(staging, "w", **profile) as target:
                target.write(rgb.astype("uint8"))
                for band, name in enumerate(("Red B04", "Green B03", "Blue B02"), start=1):
                    target.set_band_description(band, name)
                target.update_tags(
                    description=f"{self.title}, the background drawn beneath the data",
                    scene=self.scene.scene, run=self.run_id, selection=self.scene.basis,
                    reflectance_maximum=f"{NATURAL_COLOUR_MAXIMUM:g}",
                    saturation=f"{BACKGROUND_SATURATION:g}", opacity=f"{BACKGROUND_OPACITY:g}",
                    shaded_by="" if self.terrain is None else self.terrain.name,
                    attribution=self.attribution,
                )  # fmt: skip
            write_cog(staging, path, compress="DEFLATE", overview_resampling="AVERAGE")
        finally:
            staging.unlink(missing_ok=True)
        return path

    def style(self):
        """The QGIS style the background is drawn with: its stored colours at
        ``BACKGROUND_OPACITY``, resampled bilinearly as the picture it is."""

        from mining_pipeline.products.qgis_project import RasterStyle

        return RasterStyle(
            kind="rgb",
            minimum=0.0,
            maximum=255.0,
            opacity=BACKGROUND_OPACITY,
            resampling=ImageKind.PICTURE.qgis_resampling,
        )


def read_background(
    run: Path | None, *, within=None, terrain: Path | None = None
) -> Background | None:
    """The background of a package that names the satellite run ``run`` (its scientific folder):
    its natural colour clearest over ``within`` (the licence), shaded by ``terrain``. ``None``
    where no run is named or the run holds no Sentinel-2 natural colour, so the package draws as
    it does without one."""

    if run is None:
        return None
    from mining_pipeline.core.datasets.run_folders import run_folder
    from mining_pipeline.products.satellite import LAYER_STYLES

    folder, run_id = run_folder(Path(run), "remote-sensing.process", LAYER_STYLES)
    scene = natural_colour_scene(folder, within=within)
    if scene is None:
        return None
    return Background(
        run_id=run_id, scene=scene, terrain=None if terrain is None else Path(terrain)
    )
