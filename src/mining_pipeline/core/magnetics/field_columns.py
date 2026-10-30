"""The measured total field of a raw magnetic export, found by its column aliases.

Flight exports and point files name the field differently (``Mag``, ``Mag_nT``,
``TotalField_nT``); every reader finds it here before renaming anything, so a file with two
disagreeing field columns, or a unit column that contradicts a column named in nT, is refused
the same way whichever reader meets it.
"""

from __future__ import annotations

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError


def measured_field_columns(frame):
    """Validate measured-field aliases and declared units before any adapter renames them."""
    import numpy as np
    import pandas as pd

    raw = frame
    aliases = {str(c).strip().casefold().replace("_", ""): c for c in raw}
    if not any(k in aliases for k in ("mag", "magnt", "totalfieldnt", "fieldnt")):
        raise MagneticCampaignError(
            "magnetic observations require a measured total field column in nT"
        )
    field_columns = [
        aliases[k] for k in ("mag", "magnt", "totalfieldnt", "fieldnt") if k in aliases
    ]
    if len(field_columns) > 1:
        first = pd.to_numeric(raw[field_columns[0]], errors="coerce").to_numpy(float)
        for name in field_columns[1:]:
            if not np.allclose(
                first,
                pd.to_numeric(raw[name], errors="coerce").to_numpy(float),
                rtol=0,
                atol=1e-8,
                equal_nan=True,
            ):
                raise MagneticCampaignError("conflicting measured total field columns")
    unit_column = aliases.get("magunit")
    if (
        unit_column is not None
        and any(str(c).strip().casefold().replace("_", "").endswith("nt") for c in field_columns)
        and not raw[unit_column]
        .astype("string")
        .str.strip()
        .str.casefold()
        .eq("nt")
        .fillna(False)
        .all()
    ):
        raise MagneticCampaignError("magnetic unit declaration conflicts with a field named in nT")
    return field_columns
