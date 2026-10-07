"""Resolve measured inversion fit for the quantity consumed by the planner."""

import json
import math
from pathlib import Path
from typing import Any


def _source_support(metadata, family, quantity):
    from mining_pipeline.core.model_support import ModelSupport

    recorded = metadata.get("model_support")
    support = None
    declared_ip_support = family == "ip" and "model_support" in metadata
    if declared_ip_support or isinstance(recorded, dict) and "decision_use" in recorded:
        support = ModelSupport.from_fields(recorded if isinstance(recorded, dict) else {})
        if not support.eligible:
            return support.fields()
    has_geometry = (
        "stations" in metadata
        or "station_geometry" in metadata
        or any(
            isinstance(line, dict) and ("stations" in line or "station_geometry" in line)
            for line in (metadata.get("lines") or ())
        )
    )
    if family == "ip" and has_geometry:
        from mining_pipeline.core.ip.model_support import electrical_model_support

        support = electrical_model_support(metadata)
    if family == "magnetic" and any(
        key in metadata
        for key in (
            "campaign_status",
            "model_quality",
            "convergence",
            "depth_of_investigation",
            "mvi_depth_of_investigation",
        )
    ):
        from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

        # Fit-only legacy sidecars cannot establish whether DOI was requested. Preserve
        # that limited numerical path, but honor every explicit domain qualification.
        support = magnetic_model_support(
            metadata, "mvi" if "magnetization" in quantity else "scalar"
        )
    return support.fields() if support is not None else None


def metadata_path(spec):
    if spec.get("metadata_path"):
        return Path(spec["metadata_path"])
    paths = sorted(Path(spec["path"]).parent.glob("*Inversion_Metadata*.json"))
    if len(paths) > 1:
        raise ValueError(f"ambiguous inversion metadata for {spec['name']}")
    return paths[0] if paths else None


def model_fit(spec):
    path = metadata_path(spec)
    metadata = json.loads(path.read_text(encoding="utf8")) if path else {}
    fits = {}
    raw = {}
    if spec["family"] == "ip":
        # Chargeability is conditional on the DC solution; both fits must be checked.
        for kind in ("dc", "ip"):
            item = metadata.get(kind, {})
            fits[kind] = item.get("objective_normalised_rms", item.get("normalised_rms"))
            raw[kind] = item.get("normalised_rms")
    elif spec["family"] == "magnetic":
        kind = "mvi" if "magnetization" in spec["quantity"] else "scalar"
        fits[kind] = metadata.get("fit", {}).get(f"{kind}_normalized_rmse")
    if metadata and spec.get("fit_keys"):
        value: Any = metadata
        for key in spec["fit_keys"]:
            value = value[key]
        fits["configured"] = value
    if spec.get("normalized_rms") is not None:
        fits["declared"] = spec["normalized_rms"]
    known = {key: float(value) for key, value in fits.items() if value is not None}
    ceiling = float(spec.get("maximum_normalized_rms", 1.5))
    if not math.isfinite(ceiling) or ceiling <= 0:
        raise ValueError("maximum normalized RMS must be finite and positive")
    failed = {
        key: value
        for key, value in known.items()
        if not math.isfinite(value) or value < 0 or value > ceiling
    }
    missing = [key for key, value in fits.items() if value is None]
    status = "FIT_REJECTED" if failed else "FIT_UNKNOWN" if missing or not known else "FIT_ACCEPTED"
    return {
        "status": status,
        "normalized_rms": max(known.values()) if known else None,
        "fits": known,
        "raw_normalized_rms": raw,
        "maximum_normalized_rms": ceiling,
        "missing_fit": missing,
        "metadata_path": str(path) if path else None,
        "source_model_support": _source_support(metadata, spec["family"], spec["quantity"]),
    }
