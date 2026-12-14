"""Calibrated, quality-screened thermal surface products at their supplied spatial support."""

from __future__ import annotations

import json
import re
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import rasterio
from affine import Affine

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import UncertaintyDeclaration
from mining_pipeline.core.remote_sensing import area as satellite_area
from mining_pipeline.core.remote_sensing import satellite_common
from mining_pipeline.core.remote_sensing.aster_bands import (
    WAVELENGTH_RANGES_UM,
    WAVELENGTH_REFERENCE,
)
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
)
from mining_pipeline.core.spatial.raster_writers import write_cog

GED_GUIDE = "https://lpdaac.usgs.gov/documents/120/ASTERGED_User_Guide_V3.pdf"
ASTER_GUIDE = "https://asterweb.jpl.nasa.gov/content/03_data/01_Data_Products/release_surface_emissivity_product.htm"
ASTER_QA = "https://asterweb.jpl.nasa.gov/content/03_data/04_Documents/ASTER%20QA%20Plan%20v2.0.pdf"
ECO_GUIDE = (
    "https://ecostress.jpl.nasa.gov/downloads/userguides/2_ECOSTRESS_L2_UserGuide_06182019.pdf"
)
ECO_CLOUD = "https://nasa.github.io/VITALS/python/Exploring_ECOSTRESS_L2T_LSTE.html"
ECO_BANDS = "https://ecostress.jpl.nasa.gov/mission"
_ECO_CENTRES = (8.29, 8.78, 9.20, 10.49, 12.09)
_ECO_FWHM = (0.354, 0.310, 0.396, 0.410, 0.611)
_QUALITY_KEYS = {"quality", "quality2", "cloud", "observations", "valid_mask"}
#: ECOSTRESS acquired in three-band mode between these dates (end exclusive): only its bands
#: 2, 4 and 5 hold measurements then.
ECOSTRESS_THREE_BAND_PERIOD = (date(2019, 5, 15), date(2023, 4, 28))
#: Between these dates (end exclusive) it acquired in three- and five-band modes ("Transition
#: April 28, 2023 - May 17, 2023, Three and Five Band data", the mission page's Table 2), so the
#: date alone does not say whether bands 1 and 3 were measured.
ECOSTRESS_MIXED_PERIOD = (date(2023, 4, 28), date(2023, 5, 18))
ECOSTRESS_THREE_BANDS = frozenset({2, 4, 5})
ECOSTRESS_FIVE_BANDS = frozenset({1, 2, 3, 4, 5})


def ecostress_band_mode(day: date) -> str:
    """``three``, ``five`` or ``mixed``: the mode the mission history gives an acquisition date."""
    if ECOSTRESS_MIXED_PERIOD[0] <= day < ECOSTRESS_MIXED_PERIOD[1]:
        return "mixed"
    start, end = ECOSTRESS_THREE_BAND_PERIOD
    return "three" if start <= day < end else "five"


def ecostress_acquired_bands(day: date, mode: str | None = None) -> frozenset[int]:
    """The ECOSTRESS emissivity bands known to hold measurements on an acquisition date.

    In the mixed weeks only the three bands both modes measured are known, unless ``mode``, read
    from the granule itself, says which mode it was acquired in. A declared mode the date's own
    mode contradicts is refused.
    """
    dated = ecostress_band_mode(day)
    if mode is not None and mode not in {"three", "five"}:
        raise ValueError("an ECOSTRESS band_mode is three or five")
    if mode is not None and dated != "mixed" and mode != dated:
        raise ValueError(
            f"ECOSTRESS acquired in {dated}-band mode on {day}; a declared {mode}-band mode "
            "contradicts the mission history"
        )
    mode = dated if mode is None else mode
    return ECOSTRESS_FIVE_BANDS if mode == "five" else ECOSTRESS_THREE_BANDS


def source_paths(spec: dict, *, base: Path) -> tuple[Path, ...]:
    values = []
    if spec.get("source"):
        source = satellite_common.resolve_path(spec["source"], base=base)
        values.extend(sorted(source.glob("*SRE_TIR*.tif")) if source.is_dir() else [source])
    if spec.get("metadata_path"):
        values.append(spec["metadata_path"])
    for asset in spec.get("assets", {}).values():
        values.append(asset if isinstance(asset, str) else asset.get("path", spec.get("source")))
    return tuple(
        dict.fromkeys(satellite_common.resolve_path(value, base=base) for value in values if value)
    )


def _identity(spec):
    name = str(spec.get("product", "")).upper().replace("AST_05", "AST05")
    embedded = re.fullmatch(r"(AG100|AG1KM)V(\d{3})", name)
    version = str(spec.get("version", embedded[2] if embedded else "")).removeprefix("v").zfill(3)
    name = embedded[1] if embedded else name
    if embedded and version != embedded[2]:
        raise ValueError("thermal product and declared version disagree")
    valid = {
        "AG100": {"003"},
        "AG1KM": {"003"},
        "AST05": {"003", "004"},
        "ECO_L2T_LSTE": {"002", "003"},
        "ECO_L2G_LSTE": {"002", "003"},
    }
    if name not in valid or version not in valid[name]:
        raise ValueError("unsupported or undeclared thermal product/version")
    sensor = "ASTER_GED" if name.startswith("AG") else "ASTER" if name == "AST05" else "ECOSTRESS"
    if str(spec.get("sensor", sensor)).upper().replace("-", "_") != sensor:
        raise ValueError("thermal sensor and product disagree")
    native = (
        100.0
        if name == "AG100"
        else 1000.0
        if name == "AG1KM"
        else 90.0
        if name == "AST05"
        else 70.0
    )
    if "native_resolution_m" in spec and float(spec["native_resolution_m"]) != native:
        raise ValueError("declared native resolution conflicts with the thermal product")
    if sensor != "ASTER_GED":
        if not spec.get("acquisition_time"):
            raise ValueError("a thermal scene requires its acquisition_time")
        datetime.fromisoformat(spec["acquisition_time"].replace("Z", "+00:00"))
    elif spec.get("temporal_extent", ["2000-01-01", "2008-12-31"]) != ["2000-01-01", "2008-12-31"]:
        raise ValueError("GED V003 is the 2000-2008 climatology, not a single-date scene")
    return sensor, name, version, native


def _hdf_names(handle):
    h5py = satellite_common.h5py_module("Native thermal HDF5")
    names = []
    handle.visititems(
        lambda name, item: names.append(name) if isinstance(item, h5py.Dataset) else None
    )
    return names


def _check_identity(metadata, product, version):
    for key in ("ShortName", "short_name", "product"):
        if key in metadata:
            value = metadata[key]
            value = str(value.decode() if isinstance(value, bytes) else value)
            if value.upper().replace("AST_05", "AST05") != product:
                raise ValueError("thermal source product metadata conflicts with the declaration")
    for key in ("VersionID", "VersionId", "version"):
        if key in metadata:
            value = metadata[key]
            value = (
                str(value.decode() if isinstance(value, bytes) else value)
                .removeprefix("v")
                .zfill(3)
            )
            if value != version:
                raise ValueError("thermal source version metadata conflicts with the declaration")


def _check_metadata(spec, assets, product, version, *, base):
    if spec.get("metadata_path"):
        metadata = json.loads(
            satellite_common.resolve_path(spec["metadata_path"], base=base).read_text(
                encoding="utf8"
            )
        )
        _check_identity(metadata.get("CollectionReference", metadata), product, version)
    for path in {Path(item["path"]) for item in assets.values()}:
        match = re.match(r"(AG100|AG1km)\.v(\d{3})\.", path.name, re.IGNORECASE)
        match = match or re.match(r"(AST_05)_(\d{3})", path.name, re.IGNORECASE)
        if match:
            _check_identity({"ShortName": match[1], "VersionID": match[2]}, product, version)
        eco = re.match(r"ECOv(\d{3})_(L2[GT]_LSTE)_", path.name, re.IGNORECASE)
        if eco:
            _check_identity({"ShortName": "ECO_" + eco[2], "VersionID": eco[1]}, product, version)


def _find(names, *wanted):
    for key in wanted:
        matched = [name for name in names if name.casefold() == key.casefold()]
        if not matched:
            matched = [
                name for name in names if name.rsplit("/", 1)[-1].casefold() == key.casefold()
            ]
        if len(matched) > 1:
            raise ValueError(f"ambiguous thermal dataset {key}; declare its full dataset path")
        if matched:
            return matched[0]
    return None


def _assets(spec, sensor, *, base):
    assets = {
        key: {"path": value} if isinstance(value, str) else dict(value)
        for key, value in spec.get("assets", {}).items()
    }
    source = (
        satellite_common.resolve_path(spec["source"], base=base) if spec.get("source") else None
    )
    if source and source.is_dir() and sensor == "ASTER":
        for number in range(10, 15):
            matches = list(source.glob(f"*SRE_TIR_B{number}.tif"))
            if len(matches) != 1:
                raise ValueError("AST05 directory must contain one scene's five emissivity bands")
            assets.setdefault(f"emissivity_{number}", {"path": str(matches[0])})
        for key, suffix in (("quality", "QA_DataPlane"), ("quality2", "QA_DataPlane2")):
            matches = list(source.glob(f"*SRE_TIR_{suffix}.tif"))
            if len(matches) == 1:
                assets.setdefault(key, {"path": str(matches[0])})
    if source and source.suffix.lower() in {".h5", ".hdf5", ".he5"}:
        with satellite_common.h5py_module("Native thermal HDF5").File(source, "r") as handle:
            names = _hdf_names(handle)
            if sensor == "ASTER_GED":
                candidates = {
                    "temperature": ("Temperature/Mean",),
                    "uncertainty_temperature": ("Temperature/SDev",),
                    "observations": ("Observations/Number", "Observations", "NumObs", "Number"),
                }
                for number in range(10, 15):
                    for prefix, dataset in (
                        ("emissivity", "Emissivity/Mean"),
                        ("uncertainty_emissivity", "Emissivity/SDev"),
                    ):
                        if _find(names, dataset):
                            assets.setdefault(
                                f"{prefix}_{number}",
                                {
                                    "path": str(source),
                                    "dataset": _find(names, dataset),
                                    "index": number - 9,
                                },
                            )
            else:
                candidates = {
                    "temperature": ("LST",),
                    "uncertainty_temperature": ("LST_err",),
                    "quality": ("QC",),
                    "cloud": ("cloud_mask", "cloud"),
                }
                for number in spec.get("active_bands", []):
                    candidates[f"emissivity_{number}"] = (f"Emis{number}",)
                    candidates[f"uncertainty_emissivity_{number}"] = (f"Emis{number}_err",)
            for key, candidates_for_key in candidates.items():
                found = _find(names, *candidates_for_key)
                if found:
                    assets.setdefault(key, {"path": str(source), "dataset": found})
    for asset in assets.values():
        value = asset.get("path", source)
        if value is None:
            raise ValueError("every thermal asset requires a source path")
        asset["path"] = str(satellite_common.resolve_path(value, base=base))
    return assets


def _declared_grid(grid):
    if not grid or not grid.get("basis"):
        raise ValueError(
            "an ungeoreferenced thermal dataset requires a grid with CRS, affine transform and basis"
        )
    transform = Affine(*map(float, grid["transform"]))
    if transform.determinant == 0 or transform.is_identity:
        raise ValueError("thermal grid must have a nondegenerate georeference")
    return rasterio.crs.CRS.from_user_input(grid["crs"]), transform


def _scalar_attribute(value, name):
    if value is None:
        return None
    values = np.asarray(value)
    if values.size != 1:
        raise ValueError(f"thermal {name} must be a scalar attribute")
    return values.reshape(-1)[0].item()


def _ged_grid(handle):
    names = _hdf_names(handle)
    latitude, longitude = (
        _find(names, "Geolocation/Latitude"),
        _find(names, "Geolocation/Longitude"),
    )
    if not latitude or not longitude:
        return None
    lat, lon = handle[latitude], handle[longitude]
    if lat.ndim != 2 or lat.shape != lon.shape or min(lat.shape) < 2:
        raise ValueError("GED geolocation must be a two-dimensional regular grid")
    dx = float(lon[0, -1] - lon[0, 0]) / (lon.shape[1] - 1)
    dy = float(lat[-1, 0] - lat[0, 0]) / (lat.shape[0] - 1)
    transform = Affine(dx, 0, float(lon[0, 0]) - dx / 2, 0, dy, float(lat[0, 0]) - dy / 2)
    if dx <= 0 or dy >= 0:
        raise ValueError("GED geolocation must be eastward and north-up")
    for window in satellite_common.windows(lat.shape[1], lat.shape[0]):
        r, c, h, w = map(int, (window.row_off, window.col_off, window.height, window.width))
        ys = transform.f + (np.arange(r, r + h) + 0.5) * dy
        xs = transform.c + (np.arange(c, c + w) + 0.5) * dx
        if not np.allclose(
            lat[r : r + h, c : c + w], ys[:, None], rtol=0, atol=2e-5
        ) or not np.allclose(lon[r : r + h, c : c + w], xs[None, :], rtol=0, atol=2e-5):
            raise ValueError("GED geolocation is not the declared regular grid")
    return rasterio.crs.CRS.from_epsg(4326), transform


class _Asset:
    def __init__(self, declaration, stack, *, grid, sensor, grid_cache):
        self.declaration = declaration
        self.path = Path(declaration["path"])
        self.index = int(declaration.get("index", 1))
        if self.index < 1:
            raise ValueError("thermal band indexes are one-based")
        self.dataset = declaration.get("dataset")
        self.column_offset = self.row_offset = 0
        self.hdf = None
        self.raster = None
        if self.dataset:
            self.hdf = stack.enter_context(
                satellite_common.h5py_module("Native thermal HDF5").File(self.path, "r")
            )
            self.array = self.hdf[self.dataset]
            self.axis = int(declaration.get("band_axis", 0))
            if self.array.ndim == 3:
                if self.axis not in {0, 2} or self.index > self.array.shape[self.axis]:
                    raise ValueError("invalid thermal HDF band dimension/index")
                self.height, self.width = tuple(
                    n for i, n in enumerate(self.array.shape) if i != self.axis
                )
            elif self.array.ndim == 2 and self.index == 1:
                self.height, self.width = self.array.shape
            else:
                raise ValueError("thermal HDF asset must be a 2D band or declared band cube")
            self.tags = {**dict(self.hdf.attrs), **dict(self.array.attrs)}
            if sensor == "ASTER_GED" and self.path not in grid_cache:
                grid_cache[self.path] = _ged_grid(self.hdf)
            native_grid = grid_cache.get(self.path)
            self.crs, self.transform = native_grid or _declared_grid(grid)
            if native_grid and grid and _declared_grid(grid) != native_grid:
                raise ValueError("declared grid conflicts with GED geolocation")
            self.scale = _scalar_attribute(self.tags.get("scale_factor"), "scale_factor")
            self.offset = _scalar_attribute(self.tags.get("add_offset"), "add_offset")
            self.nodata = _scalar_attribute(self.tags.get("_FillValue"), "_FillValue")
            self.unit = _scalar_attribute(self.tags.get("units", ""), "units")
        else:
            if "subdataset" in declaration:
                container = stack.enter_context(rasterio.open(self.path))
                selectors = [
                    value
                    for value in container.subdatasets
                    if value == declaration["subdataset"]
                    or value.rsplit(":", 1)[-1] == declaration["subdataset"]
                ]
                if len(selectors) != 1:
                    raise ValueError("thermal GDAL subdataset must identify one native dataset")
                raster_source = selectors[0]
            else:
                raster_source = self.path
            self.raster = stack.enter_context(rasterio.open(raster_source))
            if self.index > self.raster.count:
                raise ValueError("thermal band index exceeds the source band count")
            self.height, self.width = self.raster.height, self.raster.width
            self.crs, self.transform = self.raster.crs, self.raster.transform
            if self.crs is None or self.transform.is_identity:
                self.crs, self.transform = _declared_grid(grid)
            elif grid and _declared_grid(grid) != (self.crs, self.transform):
                raise ValueError("declared thermal grid conflicts with raster metadata")
            self.tags = {**self.raster.tags(), **self.raster.tags(self.index)}
            self.scale = self.tags.get("scale_factor")
            self.offset = self.tags.get("add_offset")
            if self.raster.scales[self.index - 1] != 1 or self.raster.offsets[self.index - 1] != 0:
                self.scale, self.offset = (
                    self.raster.scales[self.index - 1],
                    self.raster.offsets[self.index - 1],
                )
            self.nodata = self.raster.nodatavals[self.index - 1]
            self.unit = self.raster.units[self.index - 1] or self.tags.get("units", "")
        if self.transform.determinant == 0:
            raise ValueError("degenerate thermal raster grid")

    def read(self, window, *, fill):
        from rasterio.windows import Window

        window = Window.from_slices(
            (
                int(window.row_off) + self.row_offset,
                int(window.row_off + window.height) + self.row_offset,
            ),
            (
                int(window.col_off) + self.column_offset,
                int(window.col_off + window.width) + self.column_offset,
            ),
        )
        if self.raster is not None:
            values = (
                self.raster.read(self.index, window=window, masked=True)
                .astype("float64")
                .filled(np.nan)
            )
        else:
            r, c, h, w = map(int, (window.row_off, window.col_off, window.height, window.width))
            section = (slice(r, r + h), slice(c, c + w))
            if self.array.ndim == 3:
                section = (
                    (self.index - 1, *section) if self.axis == 0 else (*section, self.index - 1)
                )
            values = np.asarray(self.array[section], dtype="float64")
        for missing in (self.nodata, self.declaration.get("nodata"), fill):
            if missing is not None:
                values = np.where(values == float(missing), np.nan, values)
        return values


def _calibration(key, asset, *, sensor, spec):
    if key in _QUALITY_KEYS:
        return {
            "scale": 1.0,
            "offset": 0.0,
            "encoding": "flags_or_counts",
            "fill": -9999.0 if key == "observations" else 255.0 if key == "cloud" else None,
        }
    encoding = asset.declaration.get("encoding", spec.get("encoding"))
    if sensor == "ECOSTRESS" and encoding not in {"packed", "physical"}:
        raise ValueError(
            "ECOSTRESS encoding must explicitly distinguish packed and physical values"
        )
    encoding = encoding or "packed"
    if encoding not in {"packed", "physical"}:
        raise ValueError("unknown thermal value encoding")
    uncertainty = key.startswith("uncertainty_")
    temperature = key.endswith("temperature")
    if encoding == "physical":
        scale, offset = 1.0, 0.0
    elif sensor == "ECOSTRESS":
        scale, offset = (
            ((0.04 if uncertainty else 0.02), 0.0)
            if temperature
            else ((0.0001, 0.0) if uncertainty else (0.002, 0.49))
        )
    else:
        scale, offset = (0.01, 0.0) if temperature else (0.0001 if uncertainty else 0.001, 0.0)
    for field, expected, recorded in (
        ("scale", scale, asset.scale),
        ("offset", offset, asset.offset),
    ):
        explicit = asset.declaration.get(field)
        if explicit is not None and not np.isclose(
            float(explicit), expected, rtol=1e-8, atol=1e-12
        ):
            raise ValueError(f"{key}: declared {field} conflicts with the product/encoding")
        if recorded is not None and not np.isclose(
            float(recorded), expected, rtol=1e-8, atol=1e-12
        ):
            raise ValueError(f"{key}: source metadata {field} conflicts with the product/encoding")
    unit = str(asset.unit.decode() if isinstance(asset.unit, bytes) else asset.unit).strip().lower()
    if unit in {"k", "kelvin", "degrees_kelvin"} and not temperature:
        raise ValueError("temperature cannot be used as surface emissivity")
    if temperature and unit and unit not in {"k", "kelvin", "degrees_kelvin"}:
        raise ValueError("thermal temperature units must be Kelvin")
    return {
        "scale": scale,
        "offset": offset,
        "encoding": encoding,
        "fill": -9999.0 if sensor == "ASTER_GED" else 0.0 if encoding == "packed" else None,
    }


def _science_keys(assets, sensor, spec):
    science = [
        key for key in assets if key == "temperature" or re.fullmatch(r"emissivity_\d+", key)
    ]
    if not science:
        raise ValueError("thermal processing requires emissivity or temperature assets")
    numbers = {int(key.rsplit("_", 1)[1]) for key in science if key.startswith("emissivity_")}
    if sensor == "ECOSTRESS":
        active = {int(value) for value in spec.get("active_bands", [])}
        if not active or not active <= {1, 2, 3, 4, 5} or not numbers <= active:
            raise ValueError("ECOSTRESS emissivity requires valid declared active_bands")
        acquired = date.fromisoformat(spec["acquisition_time"][:10])
        mode = spec.get("band_mode")
        if mode is not None and not str(spec.get("band_mode_basis") or "").strip():
            raise ValueError(
                "a declared ECOSTRESS band_mode needs its band_mode_basis: the granule's own "
                "record of the mode it was acquired in"
            )
        if not active <= ecostress_acquired_bands(acquired, mode):
            raise ValueError(
                "inactive ECOSTRESS bands 1/3 cannot supply this acquisition"
                + (
                    " (acquired in the weeks of mixed three- and five-band modes: declare the "
                    "granule's band_mode with its basis)"
                    if ecostress_band_mode(acquired) == "mixed" and mode is None
                    else ""
                )
            )
        if not {"cloud", "quality"} <= assets.keys():
            raise ValueError("ECOSTRESS requires a separate cloud mask and quality flags")
    elif numbers and numbers != {10, 11, 12, 13, 14}:
        raise ValueError("ASTER emissivity requires the complete five-band telescope group")
    if sensor == "ASTER_GED" and "observations" not in assets:
        raise ValueError("GED requires its observation-count layer")
    if sensor == "ASTER" and not (
        {"quality", "quality2"} <= assets.keys()
        or "valid_mask" in assets
        and spec.get("quality_basis")
    ):
        raise ValueError(
            "AST05 requires both native QA planes or a declared cloud-screened valid_mask and quality_basis"
        )
    if sensor == "ASTER" and "temperature" in science:
        raise ValueError("AST05 is an emissivity product, not a temperature product")
    return sorted(science)


def _quality(readers, window, sensor, spec):
    valid = np.ones((int(window.height), int(window.width)), dtype=bool)
    if sensor == "ECOSTRESS":
        cloud = readers["cloud"].read(window, fill=255)
        quality = readers["quality"].read(window, fill=None)
        valid &= np.isfinite(cloud) & (cloud == 0)
        valid &= (
            np.isfinite(quality)
            & (quality >= 0)
            & (quality <= 65535)
            & (quality == np.floor(quality))
        )
        codes = np.where(valid, quality, 3).astype("uint16")
        valid &= (codes & 3) == 0
    elif sensor == "ASTER_GED":
        observations = readers["observations"].read(window, fill=-9999)
        minimum = spec.get("minimum_observations", 3)
        if not isinstance(minimum, int) or minimum < 1:
            raise ValueError("minimum_observations must be a positive integer")
        valid &= (
            np.isfinite(observations)
            & (observations >= minimum)
            & (observations == np.floor(observations))
        )
    elif "valid_mask" in readers:
        mask = readers["valid_mask"].read(window, fill=None)
        if not np.isin(mask[np.isfinite(mask)], [0, 1]).all():
            raise ValueError("AST05 valid_mask must contain only binary 0/1 values")
        valid &= mask == 1
    else:
        quality = readers["quality"].read(window, fill=None)
        valid &= (
            np.isfinite(quality)
            & (quality >= 0)
            & (quality <= 255)
            & (quality == np.floor(quality))
        )
        codes = np.where(valid, quality, 255).astype("uint8")
        valid &= (codes >> 4) == 0
    return valid


def process_scene(spec: dict, output_dir: Path, *, base: Path, aoi=None) -> dict:
    """Normalize physical bands and uncertainty into qualified COGs, in bounded windows.

    HDF assets name their dataset and one-based index; GeoTIFF assets name their raster band.
    Native grids are retained. A supplied HDF grid must carry its coordinate-control basis.
    """
    sensor, product, version, native = _identity(spec)
    assets = _assets(spec, sensor, base=base)
    _check_metadata(spec, assets, product, version, base=base)
    available_science = _science_keys(assets, sensor, spec)
    available = {
        *available_science,
        *(f"uncertainty_{key}" for key in available_science if f"uncertainty_{key}" in assets),
        *(_QUALITY_KEYS & assets.keys()),
    }
    requested = satellite_common.select_products(
        spec, available, [key for key in available_science if key.startswith("emissivity_")]
    )
    if not requested:
        raise satellite_common.NoUsableData(
            "no emissivity products available under the essentials profile; request temperature explicitly for thermal context"
        )
    science = [
        key for key in available_science if key in requested or f"uncertainty_{key}" in requested
    ]
    sources = tuple(
        dict.fromkeys(
            (*source_paths(spec, base=base), *(Path(asset["path"]) for asset in assets.values()))
        )
    )
    hashes = {path: sha256_file(path) for path in sources}
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    keys = [
        *science,
        *(f"uncertainty_{key}" for key in science if f"uncertainty_{key}" in assets),
        *sorted(_QUALITY_KEYS & requested),
    ]
    if any((output_dir / f"{key}.tif").exists() for key in keys):
        raise ValueError("thermal outputs already exist; use a new output directory")
    limitations = [
        "Surface emissivity measures a mixed surface, not mineral abundance or a subsurface ore body.",
        "Temperature depends on acquisition time and surface energy balance; it is not emissivity or mineral identity.",
        "ASTER radiance-based lithologic indices are not applicable to these emissivity/temperature products.",
        "Native support and supplied grid spacing are retained; resampling does not improve spatial resolution.",
    ]
    if sensor == "ASTER_GED":
        limitations.append(
            "GED is a 2000-2008 mean climatology. Its standard deviation measures temporal dispersion, not standard error or mineral confidence."
        )
    missing_uncertainty = [key for key in science if f"uncertainty_{key}" not in assets]
    if missing_uncertainty:
        limitations.append(
            "Per-pixel uncertainty is unrecorded for: " + ", ".join(missing_uncertainty)
        )
    if sensor == "ECOSTRESS":
        limitations.append(
            "Cloud screening uses the separate cloud layer; Collection 2 QC alone does not contain the cloud mask. Recorded provider uncertainty does not establish geological confidence."
        )
    products = []
    with TemporaryDirectory(dir=output_dir) as temporary, ExitStack() as stack:
        grid_cache = {}
        readers = {
            key: _Asset(
                asset,
                stack,
                grid=asset.get("grid", spec.get("grid")),
                sensor=sensor,
                grid_cache=grid_cache,
            )
            for key, asset in assets.items()
        }
        reference = readers[available_science[0]]
        sampling = satellite_common.metric_sampling(
            reference.crs, reference.transform, reference.width, reference.height
        )
        if not np.isfinite(sampling).all() or min(sampling) <= 0:
            raise ValueError("thermal source grid has no valid metric sampling")
        for reader in readers.values():
            _check_identity(reader.tags, product, version)
        expected_grid = (reference.crs, reference.transform, reference.width, reference.height)
        if any((r.crs, r.transform, r.width, r.height) != expected_grid for r in readers.values()):
            raise ValueError("thermal science, quality and uncertainty grids must align exactly")
        source_grid = {
            "crs": reference.crs.to_wkt(),
            "transform": list(reference.transform)[:6],
            "width": reference.width,
            "height": reference.height,
        }
        selected_area = satellite_area.prepare_area(
            aoi,
            reference.crs,
            reference.transform,
            reference.width,
            reference.height,
            bounds=spec.get("bounds"),
        )
        window = selected_area.window
        source_window = [
            int(window.col_off),
            int(window.row_off),
            int(window.width),
            int(window.height),
        ]
        for reader in readers.values():
            reader.column_offset, reader.row_offset = int(window.col_off), int(window.row_off)
            reader.width, reader.height = int(window.width), int(window.height)
            reader.transform = selected_area.transform
        calibration = {
            key: _calibration(key, readers[key], sensor=sensor, spec=spec) for key in keys
        }
        counts = dict.fromkeys(keys, 0)
        temporary_paths = {key: Path(temporary) / f"{key}.tif" for key in keys}
        writers = {
            key: stack.enter_context(
                rasterio.open(
                    path,
                    "w",
                    driver="GTiff",
                    width=reference.width,
                    height=reference.height,
                    count=1,
                    dtype="float64" if key in _QUALITY_KEYS else "float32",
                    crs=reference.crs,
                    transform=reference.transform,
                    nodata=np.nan,
                    tiled=True,
                    blockxsize=256,
                    blockysize=256,
                    compress="deflate",
                )
            )
            for key, path in temporary_paths.items()
        }
        for window in satellite_common.windows(
            reference.width, reference.height, tile_size=int(spec.get("tile_size", 256))
        ):
            inside = satellite_area.valid_pixels(selected_area, window)
            valid = _quality(readers, window, sensor, spec) & inside
            science_support = {}
            for key in keys:
                record = calibration[key]
                raw = readers[key].read(window, fill=record["fill"])
                values = raw * record["scale"] + record["offset"]
                support = valid & np.isfinite(values)
                if key in _QUALITY_KEYS:
                    support = np.isfinite(values) & inside
                elif key.startswith("uncertainty_"):
                    support &= values >= 0
                    support &= science_support[key.removeprefix("uncertainty_")]
                elif key.startswith("emissivity_"):
                    support &= (values > 0) & (values <= 1)
                    if sensor == "ASTER" and "quality2" in readers:
                        qa = readers["quality2"].read(window, fill=None)
                        integral = (
                            np.isfinite(qa) & (qa >= 0) & (qa <= 2**32 - 1) & (qa == np.floor(qa))
                        )
                        codes = np.where(integral, qa, 2**32 - 1).astype("uint32")
                        shift = 8 + 3 * (int(key.rsplit("_", 1)[1]) - 10)
                        support &= integral & (((codes >> shift) & 7) == 0)
                else:
                    support &= (values >= 150) & (values <= 1310.7)
                counts[key] += int(np.count_nonzero(support))
                if key in science:
                    science_support[key] = support
                writers[key].write(
                    np.where(support, values, np.nan).astype(
                        "float64" if key in _QUALITY_KEYS else "float32"
                    ),
                    1,
                    window=window,
                )
        if not any(counts[key] for key in (science or keys)):
            raise satellite_common.NoUsableData(
                "requested thermal products have no quality-screened physical measurements in the area"
            )
        for key, writer in writers.items():
            writer.update_tags(
                product=product,
                version=version,
                sensor=sensor,
                calibration=json.dumps(calibration[key]),
                uncertainty_status="reported" if key.startswith("uncertainty_") else "see_contract",
                decision_use="support_evidence_only",
                active_bands=json.dumps(spec.get("active_bands", [10, 11, 12, 13, 14])),
            )
            writer.close()
            if not counts[key]:
                if key.startswith("uncertainty_"):
                    limitations.append(
                        f"{key} contains no valid provider uncertainty; uncertainty remains unrecorded."
                    )
                    continue
                limitations.append(
                    f"{key} has no quality-screened physical measurements in the area and was omitted."
                )
                continue
            write_cog(
                temporary_paths[key], output_dir / f"{key}.tif", compress="DEFLATE", num_threads="2"
            )
        if any(sha256_file(path) != digest for path, digest in hashes.items()):
            raise ValueError("thermal source changed during processing")
        for key in keys:
            if not counts[key]:
                continue
            asset = readers[key]
            quality = key in _QUALITY_KEYS
            uncertainty = key.startswith("uncertainty_")
            temperature = key.endswith("temperature")
            quantity = (
                "observation_count"
                if key == "observations"
                else "quality_flags"
                if quality
                else (
                    ("thermal_uncertainty" if temperature else "emissivity_uncertainty")
                    if uncertainty
                    else ("surface_temperature" if temperature else "surface_emissivity")
                )
            )
            band = None if temperature or quality else int(key.rsplit("_", 1)[1])
            wavelength = {}
            if band is not None:
                if sensor == "ECOSTRESS":
                    wavelength = {
                        "wavelength_center_um": _ECO_CENTRES[band - 1],
                        "fwhm_um": _ECO_FWHM[band - 1],
                        "wavelength_basis": ECO_BANDS,
                    }
                else:
                    wavelength = {
                        "wavelength_range_um": WAVELENGTH_RANGES_UM[str(band)],
                        "wavelength_basis": WAVELENGTH_REFERENCE["url"],
                    }
            inputs = (
                SpectralBand.model_validate(
                    {
                        "band_id": key,
                        "region": None if quality else "TIR",
                        "role": "quality" if quality else "science",
                        "radiometric_quantity": quantity,
                        "source_asset_sha256": hashes[asset.path],
                        "source_record_locator": f"{asset.dataset or 'raster'}:band:{asset.index}",
                        "native_resolution_m": native,
                        "source_resolution_m": sampling,
                        "source_resolution_basis": "Affine pixel step in metres; for geographic grids the maximum geodesic step at the diagonal corners and centre",
                        **wavelength,
                    }
                ),
            )
            processing = SpectralProcessing(
                sensor=sensor,
                source_product=product,
                processing_version=version,
                acquisition_time=spec.get("acquisition_time"),
                output_quantity=quantity,
                bands=inputs,
                stages=(
                    SpectralStage(
                        name="calibration",
                        status="applied",
                        basis="Declared product/encoding scale and offset; checked against supplied source metadata",
                    ),
                    SpectralStage(
                        name="quality_mask",
                        status="applied",
                        basis="Separate cloud and mandatory QA"
                        if sensor == "ECOSTRESS"
                        else "Provider cloud-screened composite plus observation count"
                        if sensor == "ASTER_GED"
                        else spec.get(
                            "quality_basis",
                            "ASTER first-plane good category and second-plane per-band good-from-good-input code; "
                            + ASTER_QA,
                        ),
                    ),
                    SpectralStage(
                        name="alignment",
                        status="not_applied",
                        basis="Exact common source grid verified; native grid retained",
                    ),
                    SpectralStage(
                        name="atmospheric_correction",
                        status="not_applicable" if quality else "provider_applied",
                        basis="Level-2 TES source product",
                    ),
                    SpectralStage(
                        name="emissivity_retrieval",
                        status="not_applicable" if quality else "provider_applied",
                        basis="Provider temperature-emissivity separation; no local substitution of temperature",
                    ),
                ),
                method="Windowed physical calibration and quality screening of provider thermal retrieval",
                limitations=tuple(limitations),
            )
            companion = output_dir / f"uncertainty_{key}.tif"
            declaration = UncertaintyDeclaration()
            if not uncertainty and companion.is_file():
                declaration = UncertaintyDeclaration(
                    kind="standard_deviation" if sensor == "ASTER_GED" else "reported",
                    unit="K" if temperature else "1",
                    field=companion.name,
                    basis="Provider temporal standard deviation across the climatology"
                    if sensor == "ASTER_GED"
                    else "Provider reported per-pixel retrieval uncertainty; coverage probability unrecorded",
                )
            products.append(
                satellite_common.publish_product(
                    output_dir / f"{key}.tif",
                    processing=processing,
                    sources=sources,
                    name=key,
                    unit="bitfield"
                    if key in {"quality", "quality2"}
                    else "K"
                    if temperature
                    else "1",
                    native_resolution_m=max(native, *sampling),
                    parameters={
                        "product": product,
                        "version": version,
                        "calibration": calibration[key],
                        "active_bands": spec.get("active_bands", [10, 11, 12, 13, 14]),
                        **(
                            {
                                "band_mode": {
                                    "mode": spec["band_mode"],
                                    "basis": spec["band_mode_basis"],
                                }
                            }
                            if spec.get("band_mode")
                            else {}
                        ),
                        "source_asset": assets[key],
                        "quality_assets": {
                            name: assets[name] for name in sorted(_QUALITY_KEYS & assets.keys())
                        },
                        "source_grid_sampling_m": list(sampling),
                        "area": satellite_area.declaration(selected_area),
                        "source_grid": source_grid,
                        "source_window": source_window,
                        "requested_bounds": spec.get("bounds"),
                        "quality_basis": spec.get("quality_basis"),
                        "minimum_observations": spec.get("minimum_observations", 3)
                        if sensor == "ASTER_GED"
                        else None,
                        "temporal_extent": ["2000-01-01", "2008-12-31"]
                        if sensor == "ASTER_GED"
                        else None,
                        "valid_pixels": counts[key],
                        "references": [
                            GED_GUIDE
                            if sensor == "ASTER_GED"
                            else ASTER_GUIDE
                            if sensor == "ASTER"
                            else ECO_GUIDE,
                            ECO_CLOUD,
                        ]
                        if sensor == "ECOSTRESS"
                        else [GED_GUIDE if sensor == "ASTER_GED" else ASTER_GUIDE],
                    },
                    evidence_role="quality_context"
                    if quality
                    else "uncertainty"
                    if uncertainty
                    else "thermal_context"
                    if temperature
                    else "surface_composition",
                    uncertainty=declaration,
                    additional_payloads=(companion,)
                    if not uncertainty and companion.is_file()
                    else (),
                    reader_paths=(Path(__file__), Path(satellite_area.__file__)),
                    source_hashes={str(path.resolve()): digest for path, digest in hashes.items()},
                )
            )
    return {
        "sensor": sensor,
        "product": product,
        "version": version,
        "products": products,
        "limitations": limitations,
        "native_resolution_m": native,
        "facts": {
            "dependency_plan": {
                "requested": sorted(requested),
                "computed": keys,
                "profile": spec.get("product_profile", "all"),
                "basis": "Emissivity and its available uncertainty are essential; temperature and standalone QA rasters are opt-in.",
            }
        },
    }
