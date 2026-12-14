"""Turn a folder of manually downloaded satellite files into processing specifications.

Products are recognised by their provider file names (``provider_names``) and grouped into
acquisitions. The written declarations follow the worked Nergui Undur specifications in
``config/satellite``: ``satellite.json`` for ``remote-sensing.process`` and, when ASTER L1B
scenes are present, ``aster_geology.json`` for ``interpretation.geological-mapping``. A file
whose name matches no pattern, or that a recognised product does not read, is listed with the
reason; nothing is declared from a guess.
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from mining_pipeline.core.remote_sensing import catalogue, provider_names
from mining_pipeline.core.remote_sensing.provider_names import ProviderName

SATELLITE_SPEC = "satellite.json"
SATELLITE_OPERATION = "satellite_operation.json"
GEOLOGY_SPEC = "aster_geology.json"
GEOLOGY_OPERATION = "aster_geology_operation.json"
README = "README.txt"
SPECIFICATIONS = (SATELLITE_SPEC, SATELLITE_OPERATION, GEOLOGY_SPEC, GEOLOGY_OPERATION)

# EMIT L2A mask bands read as pixel quality: the cloud, cirrus, water, spacecraft, dilated-cloud
# and aggregate flags of the version 001 mask (band 6 and 7 are aerosol optical depth and water
# vapour measurements, not Boolean flags).
EMIT_QUALITY_BANDS = (1, 2, 3, 4, 5, 8)
# The continuum band depths every EMIT L2A scene declares, as in the Nergui Undur
# specification; downstream mineral-system mapping reads them by these names. The cellulose
# depth at 2.10 um (the cellulose absorption index of Nagler et al. 2003 over its continuum) is
# the mapping's dry-vegetation screen: dry grass mimics the 2.165-2.335 um depths.
EMIT_L2A_FEATURES: tuple[dict[str, Any], ...] = tuple(
    {
        "name": name,
        "method": "continuum_band_depth",
        "product_name": "EMIT_reflectance",
        "left_um": left,
        "center_um": centre,
        "right_um": right,
        "max_distance_um": 0.012,
    }
    for name, left, centre, right in (
        ("EMIT_Ferric_0p88um", 0.75, 0.88, 1.05),
        ("EMIT_Kaolinite_2p165um", 2.12, 2.165, 2.185),
        ("EMIT_AlOH_Sericite_2p20um", 2.12, 2.2, 2.25),
        ("EMIT_FeOH_2p26um", 2.22, 2.26, 2.29),
        ("EMIT_MgOH_Carbonate_2p335um", 2.29, 2.335, 2.38),
        ("EMIT_Cellulose_2p10um", 2.03, 2.10, 2.21),
    )
)
# Product versions each adapter has been checked against.
_SUPPORTED_VERSIONS = {
    "EMIT_L2A": {"001"},
    "EMIT_L2B": {"001"},
    "AG100": {"003"},
    "AST_05": {"003", "004"},
    "AST_07XT": {"004"},
    "AST_L1B": {"003", "004"},
    "ECO_L2G_LSTE": {"002", "003"},
    "ECO_L2T_LSTE": {"002", "003"},
}
_FILE_SUFFIXES = {".SAFE.zip", ".zip", ".nc", ".h5", ".hdf", ".cmr.json"}
_AST05_PARTS = ("B10", "B11", "B12", "B13", "B14", "QA_DataPlane", "QA_DataPlane2")
_GCTP_WGS84 = "12"


@dataclass
class _Found:
    path: Path
    name: ProviderName


@dataclass
class _Plan:
    output: Path
    bounds: dict[str, Any]
    satellite: list[dict[str, Any]] = field(default_factory=list)
    geology: list[dict[str, Any]] = field(default_factory=list)
    described: list[dict[str, Any]] = field(default_factory=list)
    not_declared: list[dict[str, str]] = field(default_factory=list)
    used: set[Path] = field(default_factory=set)

    def relative(self, path: Path) -> str:
        """A path relative to the written specification, or absolute across drives."""
        try:
            return Path(os.path.relpath(path.resolve(), self.output.resolve())).as_posix()
        except ValueError:
            return path.resolve().as_posix()

    def skip(self, path: Path, reason: str) -> None:
        self.not_declared.append({"path": str(path), "reason": reason})

    def declare(
        self,
        scene: dict[str, Any],
        files: list[_Found],
        *,
        spec: str,
        title: str,
        notes: list[str] | None = None,
    ) -> None:
        (self.geology if spec == GEOLOGY_SPEC else self.satellite).append(scene)
        acquired = files[0].name.acquired
        self.described.append(
            {
                "id": scene["id"],
                "spec": spec,
                "product": title,
                "acquired": None if acquired is None else _instant(acquired),
                "files": [str(item.path) for item in files],
                "notes": list(notes or ()),
            }
        )
        self.used.update(item.path for item in files)


def _instant(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp(moment: datetime | None) -> str:
    return "" if moment is None else moment.strftime("%Y%m%dT%H%M%S")


def _walk(folder: Path, output: Path, plan: _Plan) -> list[Path]:
    files: list[Path] = []
    for root, directories, names in os.walk(folder):
        here = Path(root)
        kept = []
        for directory in sorted(directories):
            path = here / directory
            if path.resolve() == output.resolve():
                continue
            if directory.endswith(".SAFE"):
                plan.skip(
                    path,
                    "unzipped Sentinel-2 SAFE folder: the Sentinel-2 processing reads the zipped "
                    "archive, so keep the downloaded .SAFE.zip instead",
                )
                continue
            kept.append(directory)
        directories[:] = kept
        files.extend(here / name for name in sorted(names))
    return files


def _by_part(plan: _Plan, files: list[_Found]) -> dict[str | None, _Found]:
    """One file per granule role; a second copy of the same file name is listed, not used."""
    parts: dict[str | None, _Found] = {}
    for item in sorted(files, key=lambda found: str(found.path)):
        role = "metadata" if item.name.suffix == ".cmr.json" else item.name.part
        if role in parts:
            plan.skip(item.path, f"second copy of {parts[role].path.name}; the first is declared")
        else:
            parts[role] = item
    return parts


def _sentinel2(plan: _Plan, files: list[_Found]) -> None:
    item = _by_part(plan, files)[None]
    _, time, tile = item.name.acquisition
    plan.declare(
        {
            "id": f"S2_L2A_{time}_T{tile}",
            "sensor": "SENTINEL2",
            "source": plan.relative(item.path),
        },
        [item],
        spec=SATELLITE_SPEC,
        title="Sentinel-2 L2A",
    )


def _emit_quality(plan: _Plan, mask: _Found) -> dict[str, Any]:
    return {
        "source": plan.relative(mask.path),
        "dataset": "mask",
        "bands": list(EMIT_QUALITY_BANDS),
        "valid_values": [0],
        "band_axis": 2,
    }


def _emit_l2a(plan: _Plan, parts: dict[str | None, _Found]) -> None:
    reflectance = parts["RFL"]
    name = reflectance.name
    assert name.acquired is not None
    scene: dict[str, Any] = {
        "id": f"EMIT_L2A_{_stamp(name.acquired)}",
        "sensor": "EMIT",
        "product": "L2A",
        "source": plan.relative(reflectance.path),
    }
    notes = []
    if "RFLUNCERT" in parts:
        scene["uncertainty"] = {"source": plan.relative(parts["RFLUNCERT"].path)}
    else:
        notes.append("no EMIT_L2A_RFLUNCERT file: reflectance is declared without uncertainty")
    scene.update(acquisition_time=_instant(name.acquired), version=name.version)
    if "MASK" in parts:
        scene["quality"] = _emit_quality(plan, parts["MASK"])
    else:
        notes.append(
            "no EMIT_L2A_MASK file: cloud and water screening is unavailable; download the "
            "granule's MASK file and rebuild the specification"
        )
    scene.update(tile_size=128, working_memory_mb=64, bounds=plan.bounds)
    if "MASK" in parts:
        scene["band_mask"] = {"source": plan.relative(parts["MASK"].path), "dataset": "band_mask"}
    scene["products"] = [feature["name"] for feature in EMIT_L2A_FEATURES]
    scene["analysis"] = [dict(feature) for feature in EMIT_L2A_FEATURES]
    plan.declare(
        scene, list(parts.values()), spec=SATELLITE_SPEC, title="EMIT L2A reflectance", notes=notes
    )


def _emit_l2b(plan: _Plan, parts: dict[str | None, _Found], mask: _Found | None) -> None:
    minerals = parts["MIN"]
    name = minerals.name
    assert name.acquired is not None
    scene: dict[str, Any] = {
        "id": f"EMIT_L2B_{_stamp(name.acquired)}",
        "sensor": "EMIT",
        "product": "L2B",
        "source": plan.relative(minerals.path),
    }
    notes = []
    if "MINUNCERT" in parts:
        scene["uncertainty"] = {"source": plan.relative(parts["MINUNCERT"].path)}
    else:
        notes.append("no EMIT_L2B_MINUNCERT file: band depths have no fit or uncertainty")
    scene.update(acquisition_time=_instant(name.acquired), version=name.version)
    if mask is not None:
        scene["quality"] = _emit_quality(plan, mask)
    else:
        notes.append(
            "no EMIT_L2A_MASK file of this acquisition: mineral codes are declared without "
            "pixel quality; download the L2A granule's MASK file and rebuild the specification"
        )
    scene.update(tile_size=128, working_memory_mb=64, bounds=plan.bounds)
    files = [*parts.values(), *([mask] if mask is not None else [])]
    plan.declare(
        scene, files, spec=SATELLITE_SPEC, title="EMIT L2B mineral identification", notes=notes
    )


def _ged(plan: _Plan, files: list[_Found]) -> None:
    item = _by_part(plan, files)[None]
    _, latitude, longitude = item.name.acquisition
    plan.declare(
        {
            "id": f"AG100_{latitude}_{longitude}",
            "sensor": "ASTER_GED",
            "product": f"AG100V{item.name.version}",
            "source": plan.relative(item.path),
            "tile_size": 128,
        },
        [item],
        spec=SATELLITE_SPEC,
        title="ASTER GED AG100 (2000-2008 composite)",
    )


def _ast05(plan: _Plan, files: list[_Found]) -> None:
    parts = _by_part(plan, files)
    missing = [part for part in _AST05_PARTS if part not in parts]
    name = files[0].name
    assert name.acquired is not None
    if missing:
        for item in parts.values():
            plan.skip(
                item.path,
                f"AST_05 granule {name.granule} is incomplete (missing {', '.join(missing)}); "
                "download all five emissivity bands and both QA planes",
            )
        return
    bands = [parts[part] for part in _AST05_PARTS]
    scene: dict[str, Any] = {
        "id": f"AST05_{_stamp(name.acquired)}",
        "sensor": "ASTER",
        "product": "AST05",
        "version": name.version,
        "acquisition_time": _instant(name.acquired),
    }
    folder = bands[0].path.parent
    # The thermal processing finds a folder's bands by pattern, so a folder is declared only when
    # it holds this granule's bands and nothing else; otherwise each file is named.
    if {path.resolve() for path in folder.glob("*SRE_TIR*.tif")} == {
        item.path.resolve() for item in bands
    }:
        scene["source"] = plan.relative(folder)
    else:
        assets = {f"emissivity_{part[1:]}": parts[part] for part in _AST05_PARTS[:5]}
        assets |= {"quality": parts["QA_DataPlane"], "quality2": parts["QA_DataPlane2"]}
        scene["assets"] = {key: {"path": plan.relative(item.path)} for key, item in assets.items()}
    if "metadata" in parts:
        scene["metadata_path"] = plan.relative(parts["metadata"].path)
    scene["tile_size"] = 128
    plan.declare(scene, list(parts.values()), spec=SATELLITE_SPEC, title="ASTER AST_05 emissivity")


def _packed_dms(value: float) -> float:
    """An HDF-EOS packed angle, DDDMMMSSS.SS, in decimal degrees."""
    sign, value = (-1.0 if value < 0 else 1.0), abs(value)
    degrees = int(value // 1_000_000)
    minutes = int((value - degrees * 1_000_000) // 1_000)
    seconds = value - degrees * 1_000_000 - minutes * 1_000
    if minutes >= 60 or seconds >= 60:
        raise ValueError(f"{value} is not a packed degrees-minutes-seconds angle")
    return sign * (degrees + minutes / 60 + seconds / 3600)


def ecostress_hdf_grid(path: Path) -> tuple[dict[str, Any], str, set[int]]:
    """The provider grid, value encoding and emissivity bands of a gridded ECOSTRESS HDF5 file.

    The grid comes from the file's own HDF-EOS structural metadata: the geographic upper-left and
    lower-right corners as packed angles and the column and row counts, checked against the LST
    array. The thermal processing needs this declaration because the HDF5 arrays carry no
    georeference of their own.
    """
    import numpy as np

    try:
        import h5py
    except ImportError as error:
        raise ValueError("reading ECOSTRESS HDF5 needs h5py (the satellite extra)") from error

    with h5py.File(path, "r") as handle:
        names: list[str] = []
        handle.visititems(
            lambda name, item: names.append(name) if isinstance(item, h5py.Dataset) else None
        )
        leaves = {name.rsplit("/", 1)[-1]: name for name in names}
        if "StructMetadata.0" not in leaves:
            raise ValueError("no HDFEOS INFORMATION/StructMetadata.0 grid declaration")
        raw = handle[leaves["StructMetadata.0"]][()]
        if isinstance(raw, np.ndarray):
            raw = raw.reshape(-1)[0]
        text = raw.decode("utf8", errors="replace") if isinstance(raw, bytes) else str(raw)
        temperature = [name for name in names if name.rsplit("/", 1)[-1] == "LST"]
        if len(temperature) != 1:
            raise ValueError("the file holds no single LST array")
        shape = tuple(handle[temperature[0]].shape)
        kind = handle[temperature[0]].dtype.kind
    bands = {int(name[4:]) for name in leaves if re.fullmatch(r"Emis[1-5]", name)}

    def single(pattern: str) -> tuple[str, ...]:
        found = re.findall(pattern, text)
        if len(found) != 1:
            raise ValueError(f"the structural metadata does not declare one grid ({pattern})")
        return found[0] if isinstance(found[0], tuple) else (found[0],)

    (projection,) = single(r"\bProjection=(\w+)")
    if projection != "HE5_GCTP_GEO":
        raise ValueError(f"grid projection {projection} is not the geographic HE5_GCTP_GEO")
    spheres = re.findall(r"\bSphereCode=(\d+)", text)
    if any(code != _GCTP_WGS84 for code in spheres):
        raise ValueError(f"grid sphere code {spheres} is not WGS84 (GCTP code 12)")
    columns, rows = (int(single(rf"\b{key}=(\d+)")[0]) for key in ("XDim", "YDim"))
    if shape != (rows, columns):
        raise ValueError(f"grid of {rows} x {columns} cells differs from the LST array {shape}")
    upper_left = single(r"UpperLeftPointMtrs=\(([^,]+),([^)]+)\)")
    lower_right = single(r"LowerRightMtrs=\(([^,]+),([^)]+)\)")
    west, north = (_packed_dms(float(value)) for value in upper_left)
    east, south = (_packed_dms(float(value)) for value in lower_right)
    grid = {
        "crs": "+proj=longlat +datum=WGS84 +no_defs +type=crs",
        "transform": [(east - west) / columns, 0.0, west, 0.0, (south - north) / rows, north],
        "basis": (
            "HDFEOS INFORMATION/StructMetadata.0: HE5_GCTP_GEO upper-left/lower-right packed DMS "
            "corners decoded to degrees; XDim/YDim verified against the LST array; WGS84 "
            "geographic coordinates. Native metadata, no inferred nominal resolution."
        ),
    }
    return grid, "packed" if kind in "iu" else "physical", bands


def _raster_encoding(path: Path) -> str:
    import rasterio

    with rasterio.open(path) as raster:
        kind = raster.dtypes[0][0]
    return "physical" if kind == "f" else "packed"


def _ecostress_scene(name: ProviderName, identifier: str) -> tuple[dict[str, Any], list[int]]:
    """The scene's identity and the bands ECOSTRESS measured on its date."""
    from mining_pipeline.core.remote_sensing.thermal import ecostress_acquired_bands

    assert name.acquired is not None
    active = sorted(ecostress_acquired_bands(name.acquired.date()))
    scene: dict[str, Any] = {
        "id": identifier,
        "sensor": "ECOSTRESS",
        "product": name.product,
        "version": name.version,
        "active_bands": active,
    }
    return scene, active


def _ecostress_l2g(plan: _Plan, files: list[_Found]) -> None:
    item = _by_part(plan, files)[None]
    name = item.name
    assert name.acquired is not None
    try:
        grid, encoding, bands = ecostress_hdf_grid(item.path)
    except (ValueError, OSError) as error:
        plan.skip(item.path, f"ECOSTRESS L2G grid could not be established: {error}")
        return
    scene, active = _ecostress_scene(name, f"ECO_L2G_{_stamp(name.acquired)}")
    scene.update(
        source=plan.relative(item.path),
        encoding=encoding,
        acquisition_time=_instant(name.acquired),
        grid=grid,
        bounds=plan.bounds,
        tile_size=128,
    )
    notes = []
    if not bands & set(active):
        scene["products"] = ["temperature"]
        notes.append("no band emissivity arrays: declared for temperature context only")
    plan.declare(
        scene, [item], spec=SATELLITE_SPEC, title="ECOSTRESS L2G LST and emissivity", notes=notes
    )


def _ecostress_l2t(plan: _Plan, files: list[_Found]) -> None:
    parts = _by_part(plan, files)
    name = files[0].name
    assert name.acquired is not None
    scene, active = _ecostress_scene(name, f"ECO_L2T_{_stamp(name.acquired)}_{name.acquisition[3]}")
    roles = {"LST": "temperature", "LST_err": "uncertainty_temperature", "QC": "quality"}
    roles["cloud"] = "cloud"
    for band in active:
        roles[f"Emis{band}"] = f"emissivity_{band}"
        roles[f"Emis{band}_err"] = f"uncertainty_emissivity_{band}"
    chosen = {
        roles[part]: item for part, item in parts.items() if part is not None and part in roles
    }
    missing = [key for key in ("quality", "cloud") if key not in chosen]
    science = [key for key in chosen if key == "temperature" or key.startswith("emissivity_")]
    if missing or not science:
        reason = (
            f"ECOSTRESS tile {name.granule} lacks its "
            + (" and ".join(f"{key} layer" for key in missing) if missing else "LST or Emis layers")
            + "; the thermal processing needs the QC and cloud layers and a science layer"
        )
        for item in parts.values():
            plan.skip(item.path, reason)
        return
    from mining_pipeline.core.remote_sensing.thermal import ecostress_band_mode

    mixed = ecostress_band_mode(name.acquired.date()) == "mixed"
    for part, item in parts.items():
        if part not in roles:
            plan.skip(
                item.path,
                f"ECOSTRESS {part} layer: acquired in the weeks of mixed three- and five-band "
                "modes, so whether its band was measured needs the granule's own record of its "
                "mode (declare band_mode and band_mode_basis)"
                if mixed and re.fullmatch(r"Emis[13](_err)?", str(part))
                else f"ECOSTRESS {part} layer: not read by the thermal processing",
            )
    encodings = {
        key: _raster_encoding(item.path)
        for key, item in chosen.items()
        if key not in {"quality", "cloud"}
    }
    encoding = encodings.get("temperature") or next(iter(encodings.values()))
    scene.update(encoding=encoding, acquisition_time=_instant(name.acquired))
    scene["assets"] = {
        key: {"path": plan.relative(item.path)}
        | ({"encoding": encodings[key]} if encodings.get(key, encoding) != encoding else {})
        for key, item in chosen.items()
    }
    scene.update(bounds=plan.bounds, tile_size=128)
    notes = []
    if not any(key.startswith("emissivity_") for key in chosen):
        scene["products"] = ["temperature"]
        notes.append(
            "no band emissivity layers (version 002 tiles carry broadband EmisWB only): "
            "declared for temperature context only"
        )
    plan.declare(
        scene,
        list(chosen.values()),
        spec=SATELLITE_SPEC,
        title="ECOSTRESS L2T LST and emissivity",
        notes=notes,
    )


#: AST_07XT version 004 bands by file part, and the ASTER band each is (LP DAAC: int16, scale
#: 0.001, no offset, valid 0-1000). The files write 0 where there is no data, so the declared
#: valid range starts at 1.
_AST07XT_BANDS = {
    "VNIR_B01": "1", "VNIR_B02": "2", "VNIR_B03N": "3N", "SWIR_B04": "4", "SWIR_B05": "5",
    "SWIR_B06": "6", "SWIR_B07": "7", "SWIR_B08": "8", "SWIR_B09": "9",
}  # fmt: skip
_AST07XT_SCALING = {"scale": 0.001, "offset": 0.0, "valid_range": [1, 1000]}


def _surface_reflectance(
    plan: _Plan, files: list[_Found], swir_usable: bool
) -> tuple[dict[str, Any] | None, list[_Found], list[str]]:
    """The AST_07XT declaration of an L1B acquisition: each complete telescope group, SWIR only
    where the acquisition's SWIR is usable; the QA data planes are bit flags, not the binary
    valid mask the reader takes, and are listed, not read."""

    parts = _by_part(plan, files)
    groups = {
        "VNIR": [p for p in _AST07XT_BANDS if p.startswith("VNIR")],
        "SWIR": [p for p in _AST07XT_BANDS if p.startswith("SWIR")],
    }
    bands, used, notes = {}, [], []
    for telescope, wanted in groups.items():
        found = [parts[p] for p in wanted if p in parts]
        reason = None
        if len(found) != len(wanted):
            reason = f"AST_07XT {telescope} lacks bands {[p for p in wanted if p not in parts]}"
        elif telescope == "SWIR" and not swir_usable:
            reason = "AST_07XT SWIR acquired after the SWIR detectors failed is not read"
        if reason is not None:
            for item in found:
                plan.skip(item.path, reason)
            continue
        for item in found:
            assert item.name.part is not None
            bands[_AST07XT_BANDS[item.name.part]] = {"path": plan.relative(item.path)}
            bands[_AST07XT_BANDS[item.name.part]].update(_AST07XT_SCALING)
            used.append(item)
        notes.append(
            f"AST_07XT {telescope} surface reflectance is read in place of the L1B "
            f"{telescope}" + (" (crosstalk corrected)" if telescope == "SWIR" else "")
        )
    for part, item in parts.items():
        if part is not None and part.endswith(("QA_DataPlane", "QA_DataPlane2")):
            plan.skip(
                item.path,
                "AST_07XT QA data plane: bit flags, not the binary valid mask the reader takes",
            )
    if not bands:
        return None, used, notes
    acquired = files[0].name.acquired
    assert acquired is not None
    declaration = {
        "product": "AST_07XT",
        "version": files[0].name.version,
        "acquisition_date": acquired.date().isoformat(),
        "bands": bands,
    }
    return declaration, used, notes


def _aster_l1b(plan: _Plan, files: list[_Found], surface: list[_Found] | None = None) -> None:
    item = _by_part(plan, files)[None]
    assert item.name.acquired is not None
    usable, notes = catalogue.aster_swir_notes(item.name.acquired.date())
    scene: dict[str, Any] = {
        "id": f"ASTER_{_stamp(item.name.acquired)}",
        "path": plan.relative(item.path),
    }
    used = [item]
    if surface:
        declaration, read, surface_notes = _surface_reflectance(plan, surface, usable)
        notes = [*notes, *surface_notes]
        if declaration is not None:
            scene["corrected_products"] = [declaration]
            used += read
    plan.declare(
        scene,
        used,
        spec=GEOLOGY_SPEC,
        title="ASTER L1B radiance"
        + (" with AST_07XT surface reflectance" if "corrected_products" in scene else ""),
        notes=notes,
    )


def _newest(plan: _Plan, versions: dict[tuple[str, ...], list[_Found]]) -> list[_Found]:
    """The newest processing of one acquisition; older ones are listed as superseded."""
    newest = max(versions)
    for processing, items in versions.items():
        if processing != newest:
            for item in items:
                plan.skip(
                    item.path,
                    "older processing of an acquisition whose newer processing is declared",
                )
    return versions[newest]


def _plan(folder: Path, output: Path, bounds: dict[str, Any]) -> _Plan:
    plan = _Plan(output=output, bounds=bounds)
    groups: dict[tuple[str, ...], dict[tuple[str, ...], list[_Found]]] = defaultdict(
        lambda: defaultdict(list)
    )
    others: list[Path] = []
    for path in _walk(folder, output, plan):
        name = provider_names.parse(path.name)
        if name is None or (name.part is None and name.suffix not in _FILE_SUFFIXES):
            others.append(path)
            continue
        supported = _SUPPORTED_VERSIONS.get(name.product)
        if supported is not None and name.version not in supported:
            plan.skip(
                path,
                f"{name.product} version {name.version} has not been checked against the "
                f"processing, which reads versions {', '.join(sorted(supported))}",
            )
            continue
        groups[name.acquisition][name.processing].append(_Found(path, name))
    chosen = {key: _newest(plan, versions) for key, versions in groups.items()}
    masks: dict[tuple[str, ...], _Found] = {}
    for key, files in chosen.items():
        if key[0] == "EMIT_L2A":
            parts = _by_part(plan, files)
            if "MASK" in parts:
                masks[key[1:]] = parts["MASK"]
            if "RFL" in parts:
                _emit_l2a(plan, parts)
            elif not any(other[0] == "EMIT_L2B" and other[1:] == key[1:] for other in chosen):
                for item in parts.values():
                    plan.skip(item.path, f"the EMIT_L2A_RFL file of {item.name.granule} is missing")
    surface = {key[1:]: files for key, files in chosen.items() if key[0] == "AST_07XT"}
    for key, files in chosen.items():
        product = key[0]
        if product == "AST_L1B":
            _aster_l1b(plan, files, surface.pop(key[1:], None))
        elif product == "AST_07XT":
            continue
        elif product == "EMIT_L2B":
            parts = _by_part(plan, files)
            if "MIN" in parts:
                _emit_l2b(plan, parts, masks.get(key[1:]))
            else:
                for item in parts.values():
                    plan.skip(item.path, f"the EMIT_L2B_MIN file of {item.name.granule} is missing")
        elif product != "EMIT_L2A":
            {
                "S2_L2A": _sentinel2,
                "AG100": _ged,
                "AST_05": _ast05,
                "ECO_L2G_LSTE": _ecostress_l2g,
                "ECO_L2T_LSTE": _ecostress_l2t,
            }[product](plan, files)
    for files in surface.values():
        for item in files:
            plan.skip(
                item.path,
                "AST_07XT without the AST_L1B of its acquisition: the geological mapping reads "
                "the L1B for its thermal bands and geometry and takes the surface reflectance "
                "in place of its VNIR and SWIR",
            )
    known = [found.name.granule for versions in chosen.values() for found in versions]
    for path in others:
        if any(path.name.startswith(granule) for granule in known):
            plan.skip(path, "provider metadata or browse file; the processing does not read it")
        elif path.name.startswith("EMIT_"):
            plan.skip(
                path,
                "EMIT file name is not in the version 001 layout (EMIT_<level>_<kind>_001_<time>_"
                "<orbit>_<scene>.nc) that the processing reads",
            )
        else:
            plan.skip(path, "no provider file-name pattern matched")
    listed = {row["path"] for row in plan.not_declared}
    for found in (item for versions in chosen.values() for item in versions):
        if found.path not in plan.used and str(found.path) not in listed:
            plan.skip(found.path, "recognised but not read by the declared processing")
    plan.satellite.sort(key=lambda scene: scene["id"])
    plan.geology.sort(key=lambda scene: scene["id"])
    plan.described.sort(key=lambda row: (row["spec"], row["id"]))
    plan.not_declared.sort(key=lambda row: row["path"])
    return plan


def _readme(
    plan: _Plan, *, project: str, epsg: int, area: Path, folder: Path, written: dict[str, Path]
) -> str:
    lines = [
        "Satellite processing specifications written by `mining-pipeline satellite specs`.",
        f"Project: {project}    EPSG: {epsg}",
        f"Area: {plan.relative(area)}",
        f"Downloads: {folder}",
        "",
    ]
    for spec, operation in (
        (SATELLITE_SPEC, "remote-sensing.process"),
        (GEOLOGY_SPEC, "interpretation.geological-mapping"),
    ):
        rows = [row for row in plan.described if row["spec"] == spec]
        if not rows:
            continue
        lines.append(f"{spec} ({operation}): {len(rows)} scene(s)")
        for row in rows:
            lines.append(f"  {row['id']}  {row['product']}  {row['acquired'] or 'undated'}")
            lines.extend(f"      {plan.relative(Path(path))}" for path in row["files"])
            lines.extend(f"      NOTE: {note}" for note in row["notes"])
        lines.append("")
    lines.append("Run them with the project's configuration, for example:")
    for key, operation in (
        (SATELLITE_OPERATION, "remote-sensing.process"),
        (GEOLOGY_OPERATION, "interpretation.geological-mapping"),
    ):
        if key in written:
            lines.append(
                "  mining-pipeline run --config <area config> --workflow "
                f"{operation} --spec {written[key].as_posix()}"
            )
    if GEOLOGY_SPEC in written:
        lines.append(
            "Mapped faults or veins can be added to aster_geology.json under "
            "geological_mapping.structures (see config/satellite/nergui_undur_aster_geology.json)."
        )
    lines.append("")
    lines.append(f"Files not declared ({len(plan.not_declared)}):")
    lines.extend(
        f"  {plan.relative(Path(row['path']))}: {row['reason']}" for row in plan.not_declared
    )
    return "\n".join(lines) + "\n"


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf8"
    )


def build_specs(area: Path, folder: Path, output: Path, *, project: str, epsg: int) -> dict:
    """Recognise the downloaded products and write their processing specifications.

    Specification files already in ``output`` are never replaced: they may have been edited by
    hand. The README is a listing and is rewritten. Returns what was written, every declared
    scene and every file left undeclared.
    """
    from pyproj import CRS

    from mining_pipeline.core.remote_sensing import processing

    area, folder, output = Path(area), Path(folder), Path(output)
    if not project.strip():
        raise ValueError("a project name is required")
    if not CRS.from_epsg(int(epsg)).is_projected:
        raise ValueError(f"EPSG:{epsg} is not a projected CRS; the processing measures in metres")
    if not folder.is_dir():
        raise ValueError(f"download folder {folder} does not exist")
    existing = [name for name in SPECIFICATIONS if (output / name).exists()]
    if existing:
        raise ValueError(
            f"{output} already holds {existing}; write the specifications to a new folder"
        )
    region = catalogue.read_area(area)
    bounds = {"crs": "EPSG:4326", "coordinates": list(region.bounds)}
    plan = _plan(folder, output, bounds)
    output.mkdir(parents=True, exist_ok=True)
    common = {"project": project, "epsg": int(epsg), "boundary": plan.relative(area)}
    written: dict[str, Path] = {}
    if plan.satellite:
        # The profile, like the ASTER mapping's settings below, is the processing standard's.
        satellite = {**common, "scenes": plan.satellite}
        processing.plan_scenes(satellite)
        processing.source_paths(satellite, base=output)
        _write_json(output / SATELLITE_SPEC, satellite)
        _write_json(output / SATELLITE_OPERATION, {"source_spec": SATELLITE_SPEC})
        written |= {
            SATELLITE_SPEC: output / SATELLITE_SPEC,
            SATELLITE_OPERATION: output / SATELLITE_OPERATION,
        }
    if plan.geology:
        geology = {
            **common,
            "analysis_boundary": common["boundary"],
            "scenes": plan.geology,
        }
        _write_json(output / GEOLOGY_SPEC, geology)
        _write_json(output / GEOLOGY_OPERATION, {"source_spec": GEOLOGY_SPEC})
        written |= {
            GEOLOGY_SPEC: output / GEOLOGY_SPEC,
            GEOLOGY_OPERATION: output / GEOLOGY_OPERATION,
        }
    readme = output / README
    readme.write_text(
        _readme(plan, project=project, epsg=int(epsg), area=area, folder=folder, written=written),
        encoding="utf8",
    )

    def written_path(name: str) -> str | None:
        return str(written[name]) if name in written else None

    return {
        "satellite_spec": written_path(SATELLITE_SPEC),
        "satellite_operation": written_path(SATELLITE_OPERATION),
        "aster_geology_spec": written_path(GEOLOGY_SPEC),
        "aster_geology_operation": written_path(GEOLOGY_OPERATION),
        "readme": str(readme),
        "scenes": plan.described,
        "not_declared": plan.not_declared,
    }
