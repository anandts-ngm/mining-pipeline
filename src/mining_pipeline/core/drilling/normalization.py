"""Historical hole registers retain unlocated holes and original interval assays."""

from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns


def _valid(frame, table):
    if table == "holes":
        return frame.hole_id.notna() & np.isfinite(frame.depth_m) & frame.depth_m.ge(0)
    return (
        frame.hole_id.notna()
        & np.isfinite(frame.from_m)
        & np.isfinite(frame.to_m)
        & frame.from_m.ge(0)
        & frame.to_m.gt(frame.from_m)
    )


def _validate(data: NormalizedData) -> None:
    if data.metadata.get("units") != {
        "depth": "m",
        "percent_assays": "%",
        "precious_metal_assays": "g/t",
    }:
        raise ValueError("unsupported drilling units")
    for name in ("holes", "lithology", "samples"):
        frame = data.tables[name]
        if not len(frame):
            continue
        columns = {"hole_id", "depth_m"} if name == "holes" else {"hole_id", "from_m", "to_m"}
        require_columns(frame, columns | {"normalization_valid"}, name)
        if not frame.normalization_valid.eq(_valid(frame, name)).all():
            raise ValueError(f"{name}: invalid drilling normalization flags")


def normalize_drilling(source: Path, *, cache_root: Path | None = None) -> NormalizedData:
    from mining_pipeline.core.drilling import register_readers as historical_workings

    def read():
        frames = historical_workings._read_register(source)
        tables = dict(zip(("holes", "lithology", "samples"), frames, strict=True))
        for name, frame in tables.items():
            if not len(frame):
                continue
            for column in frame:
                if frame[column].dtype == object:
                    frame[column] = frame[column].map(
                        lambda value: str(value) if pd.notna(value) else None
                    )
            frame["normalization_valid"] = _valid(frame, name)
        return tables, {
            "units": {"depth": "m", "percent_assays": "%", "precious_metal_assays": "g/t"},
            "coordinate_reference": "not_supplied; location joined from separately surveyed or digitised sources",
            "vertical_reference": "unspecified",
            "depth_reference": "downhole",
            "validity_scope": "identifier and interval/depth validity; OCR and assay review flags retained",
        }

    return normalize(
        source,
        family="drilling_register",
        reader=read,
        validator=_validate,
        code_paths=[Path(__file__), Path(historical_workings.__file__)],
        cache_root=cache_root,
    )
