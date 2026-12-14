"""GSM walking-survey observations before survey selection and field corrections."""

from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns


def _valid(frame):
    """A reading located in projected metres or in geographic degrees, with a field and a time."""

    projected = np.isfinite(frame[["easting_m", "northing_m"]]).all(axis=1)
    geographic = np.isfinite(frame[["latitude_deg", "longitude_deg"]]).all(axis=1)
    return (projected | geographic) & np.isfinite(frame["mag_nt"]) & frame.timestamp_utc.notna()


def _validate(data: NormalizedData) -> None:
    frame = data.tables["observations"]
    require_columns(
        frame,
        {
            "source_line",
            "timestamp_utc",
            "easting_m",
            "northing_m",
            "latitude_deg",
            "longitude_deg",
            "mag_nt",
            "signal_quality_code",
            "satellite_count",
            "declared_utm_zone",
            "normalization_valid",
        },
        "ground observations",
    )
    if data.metadata.get("magnetic_unit") != "nT" or data.metadata.get("distance_unit") != "m":
        raise ValueError("unsupported ground magnetic units")
    if (
        frame.source_line.duplicated().any()
        or not frame.normalization_valid.eq(_valid(frame)).all()
    ):
        raise ValueError("invalid normalized ground measurement identity/validity")
    if str(frame.timestamp_utc.dt.tz) != "UTC":
        raise ValueError("ground acquisition timestamps must be UTC")
    _rejections_agree(data)


def _rejections_agree(data: NormalizedData) -> None:
    """The rejected records are a table every magnetic dataset holds, empty where nothing was
    rejected, and the count the observations record is the number of its rows (REP-06)."""

    rejected = data.tables.get("rejected_records")
    if rejected is None:
        raise ValueError("normalized magnetic dataset lacks its rejected_records table")
    recorded = data.tables["observations"].attrs.get("malformed_rows")
    if recorded is not None and int(recorded) != len(rejected):
        raise ValueError(
            f"normalized magnetic dataset records {recorded} malformed rows but holds "
            f"{len(rejected)} rejected records"
        )


def normalize_ground(source: Path, *, cache_root: Path | None = None) -> NormalizedData:
    from . import ground_readers as ground

    def read():
        frame = ground._read_gsm_walking_file(source)
        rejects = frame.attrs.pop("rejected_records", [])
        frame = frame.drop(columns=["source_file"])
        frame["normalization_valid"] = _valid(frame)
        return {
            "observations": frame,
            "rejected_records": pd.DataFrame(
                rejects, columns=["source_line", "raw_text", "reason"]
            ),
        }, {
            "magnetic_unit": "nT",
            "distance_unit": "m",
            "time_reference": "UTC",
            "coordinate_reference": "easting_m/northing_m in the declared_utm_zone or, undeclared, "
            "the project CRS; or latitude_deg/longitude_deg in WGS 84, projected by the campaign",
            "vertical_reference": "unspecified",
            "validity_scope": "finite coordinates and magnetic value with parsed timestamp; survey QC is separate",
        }

    return normalize(
        source,
        family="ground_magnetic_observations",
        reader=read,
        validator=_validate,
        cache_root=cache_root,
    )


def base_date_parameters(source: Path, record_date: tuple[str, str] | None = None) -> dict:
    from .base_readers import gsm_date_from_path

    inferred = gsm_date_from_path(source)
    parameters: dict = {
        "path_date_hint": [inferred[0].isoformat(), inferred[1]] if inferred else None
    }
    if record_date is not None:
        parameters["declared_record_date"] = list(record_date)
    return parameters


def normalize_base(
    source: Path,
    *,
    cache_root: Path | None = None,
    record_date: tuple[str, str] | None = None,
) -> NormalizedData:
    from . import base_readers as corrections

    def read():
        frame = corrections._read_base_file_raw(source, pd, record_date=record_date)
        rejects = frame.attrs.pop("rejected_records", [])
        require_columns(frame, {"timestamp_utc", "mag_nt"}, "magnetic base observations")
        frame["timestamp_recorded"] = frame.timestamp_utc.astype(str)
        frame["field_recorded"] = frame.mag_nt.astype(str)
        frame["timestamp_utc"] = pd.to_datetime(
            frame.timestamp_utc, utc=True, errors="coerce", format="mixed"
        )
        frame["mag_nt"] = pd.to_numeric(frame.mag_nt, errors="coerce")
        frame["normalization_valid"] = frame.timestamp_utc.notna() & np.isfinite(frame.mag_nt)
        return {
            "observations": frame,
            "rejected_records": pd.DataFrame(
                rejects, columns=["source_line", "raw_text", "reason"]
            ),
        }, {
            "magnetic_unit": "nT",
            "time_reference": "UTC",
            "coordinate_reference": "not_supplied",
        }

    def validate(data):
        frame = data.tables["observations"]
        require_columns(
            frame,
            {"timestamp_utc", "mag_nt", "normalization_valid", "base_time_basis"},
            "magnetic base observations",
        )
        if data.metadata.get("magnetic_unit") != "nT" or str(frame.timestamp_utc.dt.tz) != "UTC":
            raise ValueError("unsupported base magnetic units or time reference")
        if not frame.normalization_valid.eq(
            frame.timestamp_utc.notna() & np.isfinite(frame.mag_nt)
        ).all():
            raise ValueError("invalid normalized base measurement validity")
        _rejections_agree(data)

    return normalize(
        source,
        family="base_magnetic_observations",
        reader=read,
        validator=validate,
        parameters=None if source.is_dir() else base_date_parameters(source, record_date),
        cache_root=cache_root,
    )
