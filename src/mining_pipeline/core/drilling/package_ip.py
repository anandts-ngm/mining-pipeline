"""The IP models a drill design package reads, as the drill calculation reads them.

A specification lists 2.5-D sections (``geophysics.ip.section_models``) and joint 3-D models
(``geophysics.ip.volume_models``). The calculation's IP reader (``geophysical_members``) reads one
as decision evidence only where its run records it eligible for decisions
(``model_support.decision_use``), or where the specification admits it all the same with a basis
(``geophysics.ip.admit_diagnostic``), and only where an inversion of it reached its fit: a model
whose sensitivity ensemble kept no member, or a joint model without an ensemble whose base fit
missed, gives no member. The package leaves out what the calculation leaves out, for the same
reasons, so nothing is drawn or quoted beside the designs that the targets were not made from.
Each model left out is recorded as the calculation records it (``left_out``), and the package's
Facts and Methods name it with why.
"""

from __future__ import annotations

import glob
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

from mining_pipeline.core.drilling.package_models import read_ip_line
from mining_pipeline.core.drilling.package_volumes import read_joint_model

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = ["decision", "read_ip_models"]

#: What each ``geophysics.ip.member_doi`` choice is called on the pages, and what it reads.
DOI_LABELS = {
    "base_judged_ip": "chargeability index",
    "base_judged": "both indices",
    "member_sensitivity": "sensitivity DOI",
}
DOI_WORDS = {
    "base_judged_ip": "chargeability-pair index is",
    "base_judged": "chargeability and DC indices are",
    "member_sensitivity": "sensitivity indices are",
}


def _reached(meta: dict[str, Any]) -> bool:
    """Whether every fit a joint model's record holds reached its target."""

    from mining_pipeline.core.ip.contracts import chargeability_views
    from mining_pipeline.core.ip.model_support import FIT_TARGET_REACHED

    statuses = [meta["dc"]["status"], *(view["ip"]["status"] for view in chargeability_views(meta))]
    return all(status == FIT_TARGET_REACHED for status in statuses)


def decision(
    meta: dict[str, Any],
    name: str,
    admissions: dict[str, str],
    notes: list[str],
    label: str,
    *,
    joint: bool = False,
) -> tuple[dict[str, Any], str | None]:
    """A model's decision state as its run recorded it (``decision_use``, ``decision_basis``,
    and ``admitted_diagnostic`` with the specification's basis where it admits a diagnostic
    model by ``name``, a section's line id or a joint model's run id), and the reason the drill
    calculation leaves it out, ``None`` where it reads it, noting why in ``notes`` as the
    calculation's run notes do.

    The decision state is the calculation's own reading of the record
    (``geophysical_members._decision_state``, ``_read_as_evidence``). A section whose run made
    no ensemble at all is read: the calculation refuses a specification listing one, so no
    sealed run read it, and the package draws it as before."""

    from mining_pipeline.core.interpretation.geophysical_members import (
        _decision_state,
        _read_as_evidence,
    )

    state = _decision_state(meta, name, admissions)
    if not _read_as_evidence(state, label, notes):
        return state, "diagnostic only"
    ensemble = meta.get("sensitivity_ensemble") or {}
    accepted = [
        item
        for item in ensemble.get("members", [])
        if item.get("accepted") and item.get("member_field_suffix")
    ]
    if ensemble and not accepted:
        notes.append(f"{label}: no ensemble member reached its fit; not used")
        return state, "no accepted member"
    if joint and not ensemble and not _reached(meta):
        notes.append(f"{label}: its base fit missed its target and it has no ensemble; not used")
        return state, "base fit missed and no ensemble"
    return state, None


def read_ip_models(S: PackageScene) -> None:
    """The specification's IP sections and joint 3-D models the drill calculation reads
    (``S.ip_lines``, ``S.joint_models``), each with its decision state, and those it leaves out
    with why (``S.ip_left_out``: ``line_id`` or ``volume_id``, ``path``, ``decision_use``,
    ``decision_basis`` and ``reason``, the calculation's own record of them), with the reading's
    settings (lateral support, DOI rule and level)."""

    import pyogrio

    from mining_pipeline.core.interpretation.geophysical_members import (
        _admissions,
        _volume_id,
        volume_model_files,
        volume_model_patterns,
    )

    ip = S.spec.get("geophysics", {}).get("ip", {})
    S.lateral = float(ip.get("lateral_support_m", 50.0))
    S.ip_doi_level = float(ip.get("doi_threshold", 0.4))
    S.ip_member_doi = str(ip.get("member_doi", "member_sensitivity"))
    S.ip_doi_label = DOI_LABELS.get(S.ip_member_doi, S.ip_member_doi)
    S.ip_doi_words = DOI_WORDS.get(S.ip_member_doi, f"{S.ip_member_doi} index is")
    admissions = _admissions(ip)
    S.ip_lines, S.joint_models, S.ip_left_out = [], [], []

    def read_stations(path, layer):
        S.inputs.append(("IP line support", Path(path), False))
        return pyogrio.read_dataframe(S.private_copy(Path(path)), layer=layer)

    for pattern in ip.get("section_models", []):
        for name in sorted(glob.glob(str(S.resolve(pattern)))):
            path = Path(name)
            record = path.with_name(path.name.replace("_Model_v01.parquet", "_Metadata_v01.json"))
            meta = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
            line_id = str(pd.read_parquet(path, columns=["line_id"]).line_id.iloc[0])
            state, reason = decision(meta, line_id, admissions, S.notes, f"IP {line_id}")
            if reason is not None:
                S.inputs.append((f"IP metadata ({line_id})", record, False))
                S.ip_left_out.append({"line_id": line_id, "path": name, **state, "reason": reason})
                continue
            line = read_ip_line(path, S.ground, S.lateral, S.ip_doi_level, read_stations)
            line.decision = state
            S.ip_lines.append(line)
            S.inputs += [
                (f"IP model ({line.line_id}, 2.5-D)", path, True),
                (f"IP metadata ({line.line_id})", record, False),
            ]
    for pattern in volume_model_patterns(ip):
        for name in sorted(glob.glob(str(S.resolve(pattern)))):
            record, _ = volume_model_files(name)
            meta = json.loads(record.read_text(encoding="utf-8"))
            volume_id = _volume_id(Path(name))
            label = f"IP joint model {volume_id}"
            state, reason = decision(meta, volume_id, admissions, S.notes, label, joint=True)
            if reason is not None:
                S.inputs.append((f"IP joint 3-D record ({volume_id})", record, True))
                S.ip_left_out.append(
                    {"volume_id": volume_id, "path": name, **state, "reason": reason}
                )
                continue
            model = read_joint_model(Path(name), S.inputs)
            model.decision = state
            S.joint_models.append(model)
