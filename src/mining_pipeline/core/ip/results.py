"""Numerical tables and provenance shared by section and volume inversions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict

import numpy as np

from mining_pipeline.core.sensitivity_doi import doi_agreement

from .depth_of_investigation import volume_fraction
from .model_support import held_core_cells

_DOI_METHODS = {
    "reference_pair": "reference-model comparison",
    "sensitivity": "data-weighted sensitivity cut relative to the model's own core "
    "(the measure after Christiansen & Auken 2012)",
}


def attach_fit(frame, models, ip_indices, geometric_factors):
    frame["k_geometric"] = geometric_factors
    frame["rho_a_ohm_m"] = geometric_factors * frame["r_ohm"].to_numpy(float)
    frame["r_predicted_ohm"] = models.dc.predicted
    frame["rho_a_predicted_ohm_m"] = geometric_factors * models.dc.predicted
    frame["r_uncertainty_ohm"] = models.dc_uncertainty
    frame["dc_normalised_residual"] = (frame["r_ohm"] - models.dc.predicted) / models.dc_uncertainty
    for column in ("m_predicted_mv_v", "m_uncertainty_mv_v", "ip_normalised_residual"):
        frame[column] = np.nan
    attach_chargeability(frame, models, ip_indices)


def attach_chargeability(frame, models, ip_indices):
    """The chargeability fit of ``models`` on the readings at ``ip_indices``, beside the fit
    ``attach_fit`` wrote; a model whose readings cover more than one decay window has one fit
    per window, each on its own readings."""

    rows = ip_indices
    frame.loc[rows, "m_predicted_mv_v"] = models.ip.predicted * 1000
    frame.loc[rows, "m_uncertainty_mv_v"] = models.ip_uncertainty * 1000
    frame.loc[rows, "ip_normalised_residual"] = (
        frame.loc[rows, "m_mv_v"] - frame.loc[rows, "m_predicted_mv_v"]
    ) / frame.loc[rows, "m_uncertainty_mv_v"]
    if models.sparse_ip is not None:
        for column in ("m_sparse_predicted_mv_v", "ip_sparse_normalised_residual"):
            if column not in frame:
                frame[column] = np.nan
        frame.loc[rows, "m_sparse_predicted_mv_v"] = models.sparse_ip.predicted * 1000
        frame.loc[rows, "ip_sparse_normalised_residual"] = (
            frame.loc[rows, "m_mv_v"] - frame.loc[rows, "m_sparse_predicted_mv_v"]
        ) / frame.loc[rows, "m_uncertainty_mv_v"]


def inversion_metadata(models, settings, background_rho, core, volumes, *, ip_core=None):
    """The fit's record. ``core`` is the ground the resistivity speaks for and ``ip_core`` the
    ground the chargeability does, the same unless some lines are inverted for resistivity
    only."""

    from importlib.metadata import PackageNotFoundError, version

    ip_core = core if ip_core is None else ip_core
    versions = {}
    for package in ("simpeg", "discretize", "numpy", "pymatsolver", "pypardiso", "mkl"):
        try:
            versions[package] = version(package)
        except PackageNotFoundError:
            continue
    judged = {quantity: models.judged_doi(quantity) for quantity in ("dc", "ip")}
    bases = {quantity: basis for quantity, (_values, basis) in judged.items()}
    doi = {
        **models.doi_metadata,
        "threshold": settings.doi_threshold,
        "method": (
            "Separate DC and conditional IP reference-model comparisons"
            if set(bases.values()) == {"reference_pair"}
            else "; ".join(
                f"{quantity.upper()}: {_DOI_METHODS.get(str(basis), 'not estimated')}"
                for quantity, basis in bases.items()
            )
        ),
        "doi_method": settings.doi_method,
        "basis": bases,
        "sensitivity": models.sensitivity_doi_metadata,
        "constrained_fraction_of_core": volume_fraction(
            judged["ip"][0], ip_core, volumes, settings.doi_threshold
        ),
        "dc_constrained_fraction_of_core": volume_fraction(
            judged["dc"][0], core, volumes, settings.doi_threshold
        ),
    }
    agreement = {
        quantity: doi_agreement(
            values,
            sensitivity,
            threshold=settings.doi_threshold,
            weights=volumes,
            mask=ip_core if quantity == "ip" else core,
        )
        for quantity, (values, basis), sensitivity in (
            ("dc", judged["dc"], models.dc_sensitivity_doi),
            ("ip", judged["ip"], models.ip_sensitivity_doi),
        )
        if basis == "reference_pair" and sensitivity is not None
    }
    if agreement:
        doi["agreement"] = agreement
    # The cells each fit held at a bound are counted here, where a section and a joint model both
    # take their record, so the decision state reads one count for either
    # (``model_support.electrical_model_support``).
    held = held_core_cells(
        models.dc.metadata,
        models.ip.metadata,
        1.0 / np.exp(models.dc.model),
        models.ip.model * 1000.0,
        core,
        ip_core,
    )
    # A joint model's readings stand on the floor of their own line, so it has no one floor.
    joint_floor = isinstance(models.dc_floor, Mapping)
    return {
        "sensitivity_ensemble": models.ensemble_metadata,
        "software_versions": versions,
        "settings": asdict(settings),
        "computational_resources": models.resources,
        "dc": {
            **models.dc.metadata,
            "background_resistivity_ohm_m": background_rho,
            "uncertainty": "sqrt((relative * |V/I|)^2 + floor^2), the floor a fraction of the "
            "median |V/I| of the reading's own line"
            + (
                ", at least the robust spread of the repeats of its quadripole"
                if settings.repeat_uncertainty
                else ""
            )
            + ", unless per-reading errors supplied",
            "noise_floor_ohm": None if joint_floor else models.dc_floor,
            **({"noise_floor_by_line_ohm": dict(models.dc_floor)} if joint_floor else {}),
            **({"held_at_bound": held["dc"]} if held else {}),
        },
        "ip": {
            **models.ip.metadata,
            "uncertainty": "relative * |M| + max(standard error of M from the receiver's "
            "verified mV/V q, floor)"
            + (
                ", the floor the line's own where its repeat pairs give one, at least the "
                "robust spread of the repeats of its quadripole"
                if settings.repeat_uncertainty
                else ""
            )
            + ", multiplied by recorded QC factor",
            **({"held_at_bound": held["ip"]} if held else {}),
            "uncertainty_mv_v_median": float(np.median(models.ip_uncertainty) * 1000)
            if len(models.ip_uncertainty)
            else None,
            "reference_mv_v": models.ip.metadata["reference_min"] * 1000,
            "sparse_model": models.sparse_ip is not None,
            "sparse_norms": list(settings.sparse_norms) if models.sparse_ip is not None else None,
        },
        "ip_sparse": models.sparse_ip.metadata if models.sparse_ip is not None else None,
        "depth_of_investigation": doi,
        "interpretation_limits": [
            "A reference-model DOI index is a regularization-sensitivity diagnostic, not a resolution or uniqueness test.",
            "A sensitivity DOI says how strongly the data see a cell, not that its value is unique.",
            "IP DOI is conditional on the recovered conductivity. Conductivity uncertainty is not propagated.",
            "The reference-model DOI is the smooth chargeability model's; it must not be attributed to the sparse model. The IP sensitivity DOI holds for both, because the conductivity is fixed and the IP Jacobian is the same.",
            "Inter-line continuity requires geological corroboration and survey-specific resolution experiments.",
        ],
    }
