"""The IP models a drill design package reads, as the drill calculation reads them.

A specification lists 2.5-D sections (``geophysics.ip.section_models``) and joint 3-D models
(``geophysics.ip.volume_models``). The calculation's IP reader reads one as decision evidence only
where its run records it eligible for decisions (``model_support.decision_use``), or where the
specification admits it all the same with a basis (``geophysics.ip.admit_diagnostic``), and only
where an inversion of it reached its fit: a model whose sensitivity ensemble kept no member, or a
joint model without an ensemble whose base fit missed, gives no member. The package decides by
the same rule (``geophysical_members.ip_evidence``), so nothing is drawn or quoted beside the
designs that the targets were not made from. Each model left out is recorded as the calculation
records it (``left_out``), and the package's Facts and Methods name it with why. A section whose
run made no ensemble at all is read: the calculation refuses a specification listing one, so no
sealed run read it, and the package draws it as before.
"""

from __future__ import annotations

import glob
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from mining_pipeline.core.drilling.package_models import read_ip_line
from mining_pipeline.core.drilling.package_volumes import read_joint_model
from mining_pipeline.core.sensitivity_doi import ELECTRICAL_DOI_THRESHOLD

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = ["read_ip_models"]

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


def read_ip_models(S: PackageScene) -> None:
    """The specification's IP sections and joint 3-D models the drill calculation reads
    (``S.ip_lines``, ``S.joint_models``), each with its decision state, and those it leaves out
    with why (``S.ip_left_out``: ``line_id`` or ``volume_id``, ``path``, ``decision_use``,
    ``decision_basis`` and ``reason``, the calculation's own record of them), with the reading's
    settings (lateral support, DOI rule and level)."""

    import pyogrio

    from mining_pipeline.core.interpretation.geophysical_members import ip_evidence
    from mining_pipeline.core.interpretation.ip_volume_members import (
        volume_model_files,
        volume_model_patterns,
    )

    ip = S.spec.get("geophysics", {}).get("ip", {})
    S.lateral = float(ip.get("lateral_support_m", 50.0))
    S.ip_doi_level = float(ip.get("doi_threshold", ELECTRICAL_DOI_THRESHOLD))
    S.ip_member_doi = str(ip.get("member_doi", "member_sensitivity"))
    S.ip_doi_label = DOI_LABELS.get(S.ip_member_doi, S.ip_member_doi)
    S.ip_doi_words = DOI_WORDS.get(S.ip_member_doi, f"{S.ip_member_doi} index is")
    admitted = ip.get("admit_diagnostic")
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
            evidence = ip_evidence(meta, name, admitted, line_id=line_id)
            S.notes.extend(evidence.notes)
            if evidence.reason is not None:
                S.inputs.append((f"IP metadata ({line_id})", record, False))
                S.ip_left_out.append(evidence.left_out)
                continue
            line = read_ip_line(path, S.ground, S.lateral, S.ip_doi_level, read_stations)
            line.decision = evidence.state
            S.ip_lines.append(line)
            S.inputs += [
                (f"IP model ({line.line_id}, 2.5-D)", path, True),
                (f"IP metadata ({line.line_id})", record, False),
            ]
    for pattern in volume_model_patterns(ip):
        for name in sorted(glob.glob(str(S.resolve(pattern)))):
            record, _ = volume_model_files(name)
            evidence = ip_evidence(json.loads(record.read_text(encoding="utf-8")), name, admitted)
            S.notes.extend(evidence.notes)
            if evidence.reason is not None:
                S.inputs.append((f"IP joint 3-D record ({evidence.name})", record, True))
                S.ip_left_out.append(evidence.left_out)
                continue
            model = read_joint_model(Path(name), S.inputs)
            model.decision = evidence.state
            S.joint_models.append(model)
