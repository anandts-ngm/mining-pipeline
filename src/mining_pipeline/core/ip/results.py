"""Numerical tables and provenance shared by section and volume inversions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict

import numpy as np

from mining_pipeline.core.linearised_posterior import RATIO_READING, prior_scale, spread_summary
from mining_pipeline.core.sensitivity_doi import doi_agreement

from .depth_of_investigation import volume_fraction
from .geometry import remote_located
from .model_support import held_core_cells

_DOI_METHODS = {
    "reference_pair": "reference-model comparison",
    "sensitivity": "data-weighted sensitivity cut relative to the model's own core "
    "(the measure after Christiansen & Auken 2012)",
}


#: How a run treats a remote electrode whose position its line does not declare.
REMOTE_AT_INFINITY = "taken to lie at infinity, an assumption: no position was delivered for it"
#: How a joint 3-D model treats a remote electrode its line placed.
REMOTE_MODELLED = (
    "modelled as an electrode at its declared position, standing on the model's ground there: "
    "the source is the dipole A-B (the receiver the dipole M-N), on a mesh extended to hold it "
    "with the model's padding beyond"
)
#: How a 2.5-D section treats one, and what that leaves out.
REMOTE_CORRECTED = (
    "a section cannot hold an electrode off its line, so it models a pole and fits each "
    "reading's V/I times the ratio of its geometric factor with the remote at its declared "
    "place to the factor with it at infinity; the readings, predictions and uncertainties are "
    "written as measured. Uniform ground then reads its own resistivity. Ground between the "
    "remote and the line that differs from the reading's apparent resistivity is not accounted "
    "for: the error is about that relative difference times the remote's share of the reading "
    "(the ratio less one). The chargeability is not corrected, which takes the remote's share "
    "to be as chargeable as the rest of the reading"
)
#: What the recorded ratio of a placed remote electrode is.
REMOTE_RATIO = (
    "geometric factor with the remote electrode at its declared place over the factor with it "
    "at infinity, over the fitted readings that use it"
)


def remote_electrodes_record(placed, frame, ratio, *, treatment: str) -> dict:
    """What a run records of a line's remote electrodes: ``placed``
    (``geometry.PlacedRemotes.record``) with how each is treated and, for one standing at a
    declared position, the size of its effect on the line's fitted readings. ``frame`` holds
    those readings and ``ratio`` each one's geometric factor with its remote electrodes placed
    over the factor with them at infinity."""

    record = {}
    for end, item in placed.items():
        if not item["placed"]:
            record[end] = {**item, "treatment": REMOTE_AT_INFINITY}
            continue
        values = np.asarray(ratio, dtype=float)[remote_located(frame, end)]
        record[end] = {
            **item,
            "treatment": treatment,
            "geometric_factor_ratio": {
                "definition": REMOTE_RATIO,
                "readings": int(values.size),
                **(
                    {
                        "min": float(values.min()),
                        "median": float(np.median(values)),
                        "max": float(values.max()),
                    }
                    if values.size
                    else {}
                ),
            },
        }
    return record


def attach_fit(frame, models, ip_indices, geometric_factors, *, pole_ratio=None):
    """The fit of ``models`` beside the readings it was made to.

    ``pole_ratio`` is given for a section whose remote electrode stands at a declared position:
    the section fitted each V/I times that ratio (``REMOTE_CORRECTED``), so its predictions and
    uncertainties are divided by it to stand beside the V/I as measured."""

    predicted, uncertainty = models.dc.predicted, models.dc_uncertainty
    if pole_ratio is not None:
        predicted, uncertainty = predicted / pole_ratio, uncertainty / pole_ratio
    frame["k_geometric"] = geometric_factors
    frame["rho_a_ohm_m"] = geometric_factors * frame["r_ohm"].to_numpy(float)
    frame["r_predicted_ohm"] = predicted
    frame["rho_a_predicted_ohm_m"] = geometric_factors * predicted
    frame["r_uncertainty_ohm"] = uncertainty
    frame["dc_normalised_residual"] = (frame["r_ohm"] - predicted) / uncertainty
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


#: The model fields holding each base fit's posterior standard deviation. Resistivity and
#: conductivity share it on a log10 scale; the chargeability's is in its own unit.
POSTERIOR_SD_CONDUCTIVITY = "posterior_sd_log10_conductivity"
POSTERIOR_SD_CHARGEABILITY = "posterior_sd_chargeability_mv_v"
#: The fields holding each standard deviation over the regularisation's own, read as a prior:
#: 1 where the readings add nothing, towards 0 where they fix the value.
POSTERIOR_RATIO_CONDUCTIVITY = "posterior_sd_ratio_log10_conductivity"
POSTERIOR_RATIO_CHARGEABILITY = "posterior_sd_ratio_chargeability"
#: Each fit's fields and the factor from the scale it is fitted on (natural log conductivity,
#: chargeability in V/V) to the standard deviation's.
_POSTERIOR_SCALES = {
    "dc": (
        POSTERIOR_SD_CONDUCTIVITY,
        POSTERIOR_RATIO_CONDUCTIVITY,
        1.0 / np.log(10.0),
        "log10 S/m (the same for log10 ohm m)",
    ),
    "ip": (POSTERIOR_SD_CHARGEABILITY, POSTERIOR_RATIO_CHARGEABILITY, 1000.0, "mV/V"),
}


def posterior_fields(models) -> dict[str, np.ndarray]:
    """The posterior standard deviation fields of ``models`` and their ratios to the prior's on
    its active cells, for each base fit that estimated one; NaN in the cells that fit held at a
    bound."""

    fields = {}
    for kind, spread in (("dc", models.dc_posterior), ("ip", models.ip_posterior)):
        if spread is not None:
            name, ratio, factor, _unit = _POSTERIOR_SCALES[kind]
            fields[name] = spread.standard_deviation * factor
            fields[ratio] = spread.ratio
    return fields


def posterior_record(models, core, ip_core) -> dict | None:
    """What a run records of its posterior standard deviations: per fit the field, its unit,
    the trade-off, its spread over the fit's core and the estimate's own record."""

    record = {}
    for kind, spread, fit, ground in (
        ("dc", models.dc_posterior, models.dc, core),
        ("ip", models.ip_posterior, models.ip, ip_core),
    ):
        if spread is None:
            continue
        name, ratio, factor, unit = _POSTERIOR_SCALES[kind]
        lower, upper = fit.metadata["bounds"]
        record[kind] = {
            "field": name,
            "unit": unit,
            "ratio_field": ratio,
            "ratio": RATIO_READING,
            "solved_scale": "natural log conductivity" if kind == "dc" else "chargeability V/V",
            "applies_to": "resistivity_ohm_m and conductivity_s_m"
            if kind == "dc"
            else "chargeability_mv_v, the smooth fit; a sparse model has none",
            "beta": fit.metadata.get("beta"),
            "trade_off_rule": (fit.metadata.get("trade_off") or {}).get("rule"),
            "core": spread_summary(spread.standard_deviation * factor, ground),
            "core_ratio": spread_summary(spread.ratio, ground),
            **prior_scale(
                spread.prior_standard_deviation * factor, ground, (upper - lower) * factor
            ),
            "estimate": spread.record,
        }
    return record or None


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
    posterior = posterior_record(models, core, ip_core)
    return {
        **({"linearised_posterior": posterior} if posterior is not None else {}),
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
