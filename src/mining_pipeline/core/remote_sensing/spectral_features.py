"""Declared spectral features from verified calibrated cubes, without inferred mineral names."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.remote_sensing import satellite_common as common
from mining_pipeline.core.remote_sensing.spectral_contract import require_spectral_processing


def continuum_depth(
    left: np.ndarray, centre: np.ndarray, right: np.ndarray, fraction: float
) -> np.ndarray:
    """``1 - R_centre / R_continuum``, the continuum the straight line between the shoulders at
    ``fraction`` of the way from the left one; NaN where a reflectance is missing or negative or
    the continuum is not positive."""

    continuum = left + (right - left) * fraction
    valid = np.isfinite(left) & np.isfinite(centre) & np.isfinite(right)
    valid &= (left >= 0) & (centre >= 0) & (right >= 0) & (continuum > 0)
    depth = np.full(np.shape(left), np.nan)
    depth[valid] = 1 - centre[valid] / continuum[valid]
    return depth


def continuum_depth_sigma(
    reflectance: tuple[np.ndarray, np.ndarray, np.ndarray],
    sigma: tuple[np.ndarray, np.ndarray, np.ndarray],
    fraction: float,
) -> np.ndarray:
    """The standard deviation of :func:`continuum_depth` from the standard deviations ``sigma``
    of its left, centre and right reflectances, to first order with the bands' errors taken as
    independent (JCGM 100:2008, the Guide to the expression of uncertainty in measurement,
    5.1.2): the depth falls by 1/R_continuum for a rise in the centre and rises by
    R_centre (1 - fraction) / R_continuum^2 and R_centre fraction / R_continuum^2 for a rise in
    the left and right shoulders. NaN where the depth is."""

    left, centre, right = reflectance
    sigma_left, sigma_centre, sigma_right = sigma
    continuum = left + (right - left) * fraction
    with np.errstate(invalid="ignore", divide="ignore"):
        variance = (sigma_centre / continuum) ** 2 + (centre / continuum**2) ** 2 * (
            ((1 - fraction) * sigma_left) ** 2 + (fraction * sigma_right) ** 2
        )
    out = np.sqrt(variance)
    return np.where(np.isfinite(continuum_depth(left, centre, right, fraction)), out, np.nan)


def feature_bands(centres, good, definition: dict) -> tuple[tuple[int, int, int], float]:
    """The good bands nearest a declared feature's left, centre and right wavelengths, and the
    centre's fraction of the way from the left shoulder to the right.

    ``centres`` are the bands' centre wavelengths in micrometres (NaN where unrecorded) and
    ``good`` whether each may be read. The three must be distinct, increasing and each within
    the definition's ``max_distance_um`` of its request; the processed feature and the
    acquisition's spectral look both choose their bands here.
    """

    requested = np.array(
        [definition[key] for key in ("left_um", "center_um", "right_um")], dtype=float
    )
    tolerance = float(definition["max_distance_um"])
    if (
        not np.isfinite(requested).all()
        or not np.all(np.diff(requested) > 0)
        or not np.isfinite(tolerance)
        or tolerance <= 0
    ):
        raise ValueError(
            "feature wavelengths must increase and their matching tolerance must be positive"
        )
    centres = np.asarray(centres, dtype=float)
    candidates = [
        index
        for index in range(len(centres))
        if bool(np.asarray(good)[index]) and np.isfinite(centres[index])
    ]
    if len(candidates) < 3:
        raise ValueError(
            "continuum removal needs three good bands with recorded centre wavelengths"
        )
    left, centre, right = (
        min(candidates, key=lambda index: abs(centres[index] - wanted)) for wanted in requested
    )
    wavelengths = centres[[left, centre, right]]
    if (
        len({left, centre, right}) != 3
        or not np.all(np.diff(wavelengths) > 0)
        or np.any(np.abs(wavelengths - requested) > tolerance)
    ):
        raise ValueError(
            "good source bands cannot resolve the declared feature within its tolerance"
        )
    return (left, centre, right), float(
        (wavelengths[1] - wavelengths[0]) / (wavelengths[2] - wavelengths[0])
    )


def continuum_band_depth(record: dict, definition: dict, output_dir: Path) -> dict:
    """Measure a declared three-band absorption against its linear reflectance continuum.

    The caller supplies the left, centre and right wavelengths and the maximum permitted
    wavelength mismatch. Band selection uses the provider's centres and excludes bad bands;
    no default absorption or mineral identity is assigned.
    """
    import rasterio

    contract = common.verify_product(record)
    processing = require_spectral_processing(contract, output_quantities=("surface_reflectance",))
    name = definition["name"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise ValueError("spectral feature name must be a portable identifier")
    chosen, fraction = feature_bands(
        [
            np.nan if band.wavelength_center_um is None else band.wavelength_center_um
            for band in processing.bands
        ],
        [not band.bad_band for band in processing.bands],
        definition,
    )
    selected = [(index, processing.bands[index]) for index in chosen]
    wavelengths = np.array([band.wavelength_center_um for _, band in selected], dtype=float)
    path = Path(record["path"])
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / f"{name}.tif"
    if destination == path.resolve():
        raise ValueError("a spectral feature cannot replace its source cube")
    valid_pixels = 0
    with rasterio.open(path) as source:
        if source.count != len(processing.bands):
            raise ValueError("feature extraction needs one declared source band per cube band")
        profile = source.profile.copy()
        profile.update(count=1, dtype="float32", nodata=-9999)
        with rasterio.open(destination, "w", **profile) as target:
            for window in common.windows(source.width, source.height):
                data = source.read(
                    [index + 1 for index, _ in selected], window=window, masked=True
                ).astype(float)
                left, centre, right = data.filled(np.nan)
                depth = continuum_depth(left, centre, right, fraction)
                valid = np.isfinite(depth)
                target.write(np.where(valid, depth, -9999).astype("float32"), 1, window=window)
                valid_pixels += int(valid.sum())
            target.set_band_unit(1, "1")
            target.set_band_description(1, name)
    limitations = (
        *processing.limitations,
        "Continuum band depth is an absorption proxy, not a mineral identification, abundance or calibrated targeting score.",
        "Band uncertainty and cross-band covariance are not propagated into this feature.",
    )
    derived = processing.model_copy(
        update={
            "output_quantity": "spectral_index",
            "bands": tuple(band for _, band in selected),
            "method": "Three-band linear-continuum absorption depth at explicitly declared wavelengths",
            "formula": "1 - R_center / (R_left + (R_right - R_left) * (lambda_center - lambda_left) / (lambda_right - lambda_left))",
            "limitations": limitations,
        }
    )
    sources = tuple(
        Path(asset.path) for asset in contract.provenance.source_components if asset.path
    ) + (path,)
    return common.publish_product(
        destination,
        processing=derived,
        sources=sources,
        name=name,
        unit="1",
        native_resolution_m=max(contract.spatial.native_resolution[:2]),
        parameters={
            "definition": definition,
            "selected_bands": [index + 1 for index, _ in selected],
            "selected_wavelengths_um": wavelengths.tolist(),
            "parent_contract_sha256": record["contract_sha256"],
            "parent_payload_sha256": sha256_file(path),
            "valid_pixels": valid_pixels,
        },
        evidence_role="spectral_feature",
        reader_paths=(Path(__file__),),
    )
