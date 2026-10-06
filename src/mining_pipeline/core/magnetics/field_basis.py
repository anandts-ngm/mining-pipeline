"""Geographic geomagnetic directions expressed in the projected magnetic model axes."""

import numpy as np
from pyproj import CRS, Proj, Transformer

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError


def _angular_summary(values):
    radians = np.radians((values + 180.0) % 360.0 - 180.0)
    anchor = float(np.degrees(np.arctan2(np.mean(np.sin(radians)), np.mean(np.cos(radians)))))
    unwrapped = anchor + (values - anchor + 180.0) % 360.0 - 180.0
    if np.ptp(unwrapped) >= 180.0 - 1e-9:
        raise MagneticCampaignError(
            "a uniform field needs declinations spanning less than 180 degrees"
        )
    median = float((np.median(unwrapped) + 180.0) % 360.0 - 180.0)
    return median, [float(unwrapped.min()), float(unwrapped.max())]


def grid_declination(
    frame, target_epsg: int, *, true_declination=None, source_model: str = "IGRF-14"
) -> dict:
    """Rotate each geographic declination before forming the uniform median field.

    The projected geometry defines the forward kernel's x/y axes. A conformal projection
    rotates horizontal directions by meridian convergence; it does not change inclination
    or field strength. Angular ranges are unwrapped around the circular mean direction.
    Geographic geomagnetic directions were evaluated on WGS 84; a different datum needs an explicit
    direction transformation rather than assuming its local north is identical.
    """
    if frame.crs is None:
        raise MagneticCampaignError("magnetic field preparation needs a declared CRS")
    crs = CRS(frame.crs)
    if crs != CRS.from_epsg(target_epsg):
        raise MagneticCampaignError("magnetic observation CRS differs from the configured target")
    if not crs.is_projected:
        raise MagneticCampaignError("magnetic forward geometry requires a projected CRS")
    axes = crs.axis_info[:2]
    if len(axes) != 2 or any(axis.unit_conversion_factor != 1.0 for axis in axes):
        raise MagneticCampaignError("magnetic forward geometry requires metre coordinates")
    if [axis.direction for axis in axes] != ["east", "north"]:
        raise MagneticCampaignError("magnetic forward geometry requires easting/northing axes")
    geodetic = crs.geodetic_crs
    if geodetic is None or not geodetic.equals(CRS.from_epsg(4326), ignore_axis_order=True):
        raise MagneticCampaignError("geomagnetic field preparation requires a WGS 84 projected CRS")
    operation = crs.coordinate_operation
    if operation is not None and operation.method_code == "1024":
        raise MagneticCampaignError(
            "geomagnetic field rotation requires an ellipsoidal conformal projection"
        )
    x, y = frame.geometry.x.to_numpy(float), frame.geometry.y.to_numpy(float)
    if not len(frame) or not (np.isfinite(x).all() and np.isfinite(y).all()):
        raise MagneticCampaignError("every magnetic field reading needs a finite position")
    true_declination = (
        frame["igrf_declination_deg"].to_numpy(float)
        if true_declination is None
        else np.broadcast_to(np.asarray(true_declination, dtype=float), (len(frame),))
    )
    if not np.isfinite(true_declination).all():
        raise MagneticCampaignError("every inducing-field declination must be finite")
    longitude, latitude = Transformer.from_crs(crs, 4326, always_xy=True).transform(
        x, y, errcheck=True
    )
    factors = Proj(crs).get_factors(longitude, latitude, errcheck=True)
    convergence = np.asarray(factors.meridian_convergence, dtype=float)
    distortion = np.asarray(factors.angular_distortion, dtype=float)
    if not (np.isfinite(convergence).all() and np.isfinite(distortion).all()):
        raise MagneticCampaignError("magnetic field projection factors must be finite")
    if np.any(np.abs(distortion) > 1e-4):
        raise MagneticCampaignError("magnetic field rotation requires a conformal projection")
    true_median, true_range = _angular_summary(true_declination)
    grid_median, grid_range = _angular_summary(true_declination - convergence)
    return {
        "declination": grid_median,
        "field_metadata": {
            "declination_reference": "projected grid north",
            "grid_declination_deg": grid_median,
            "true_declination_deg": true_median,
            "true_declination_reference": f"geographic north ({source_model})",
            "meridian_convergence_deg": float(np.median(convergence)),
            "meridian_convergence_range_deg": [float(convergence.min()), float(convergence.max())],
            "true_declination_unwrapped_range_deg": true_range,
            "grid_declination_unwrapped_range_deg": grid_range,
            "crs": crs.to_string(),
            "coordinate_axes": "x grid easting; y grid northing; z up",
            "rotation": "grid declination = true declination - meridian convergence",
            "spatial_approximation": "Uniform field from medians of the contributing readings; local field variation is not modelled",
            "contributing_readings": len(frame),
        },
    }


def uniform_grid_field(frame, target_epsg: int) -> dict:
    """Preserve field-strength and inclination medians while rotating geographic declination."""
    amplitude = frame["igrf_total_nt"].to_numpy(float)
    inclination = frame["igrf_inclination_deg"].to_numpy(float)
    if not (np.isfinite(amplitude).all() and np.isfinite(inclination).all()):
        raise MagneticCampaignError("every inducing-field observation must be finite")
    if np.any(amplitude <= 0) or np.any(np.abs(inclination) > 90):
        raise MagneticCampaignError("inducing-field strength or inclination is outside its domain")
    return {
        **grid_declination(frame, target_epsg),
        "amplitude": float(np.median(amplitude)),
        "inclination": float(np.median(inclination)),
    }
