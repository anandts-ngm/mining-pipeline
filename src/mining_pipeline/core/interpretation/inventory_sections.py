"""The 2.5-D DC/IP sections as the body inventory reads them (:mod:`body_inventory`); the 3-D
models are read by ``inventory_volumes``.

A section is read from its model table and the metadata written beside it: its in-core cells,
its chargeable threshold, its depth-of-investigation measures and its accepted ensemble members.
Only the cells its readings determine are read as evidence: those between the first and last
electrode with chargeability readings and off every bound its inversion was given, in the base
model and in each member by its own bounds (:mod:`section_cells`, the rules the drill
calculation and the IP target table read a section by).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.section_cells import (
    SectionSetAside,
    read_electrode_span,
    section_set_aside,
)
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.sensitivity_doi import ELECTRICAL_DOI_THRESHOLD

__all__ = ["SectionModel", "ip_doi_fields", "section_doi", "section_model"]


@dataclass
class SectionModel:
    """One 2.5-D DC/IP line: its cells, chargeable threshold and depth-of-investigation fields,
    and the cells its readings do not determine (``set_aside``)."""

    line_id: str
    path: Path
    metadata: dict
    cells: Any
    threshold_mv_v: float
    chargeable_min_mv_v: float
    dois: dict[str, str]
    judged: str | None
    doi_threshold: float
    members: tuple[str, ...]
    support: ModelSupport
    electrode_spacing_m: float
    resistivity_split_ohm_m: float | None
    set_aside: SectionSetAside
    doi_notes: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"IP2D:{self.line_id}"


def ip_doi_fields(basis: str | None, fields) -> tuple[dict[str, str], str | None]:
    """The chargeability DOI measures among a DC/IP model's ``fields`` (a volume's arrays or a
    section's columns) and the one it is judged by, from the ``basis`` its record names."""

    dois: dict[str, str] = {}
    judged_field = "doi_ip_index" if "doi_ip_index" in fields else "doi_index"
    if basis == "reference_pair" and judged_field in fields:
        dois["reference_pair"] = judged_field
    if "sensitivity_doi_ip_index" in fields:
        dois["sensitivity"] = "sensitivity_doi_ip_index"
    elif basis == "sensitivity" and judged_field in fields:
        dois["sensitivity"] = judged_field
    return dois, "reference_pair" if "reference_pair" in dois else next(iter(dois), None)


def section_model(path: Path) -> SectionModel:
    """One 2.5-D line from its model table, the metadata written beside it and the electrode
    columns of the fitted readings written beside it."""

    import pandas as pd

    from mining_pipeline.core.ip.contracts import recorded_chargeable_floor
    from mining_pipeline.core.ip.model_support import (
        electrical_model_support,
        ip_doi_basis,
        recorded_doi_threshold,
    )

    path = Path(path)
    cells = pd.read_parquet(path).reset_index(drop=True)
    metadata = json.loads(
        Path(str(path).replace("_Model_v01.parquet", "_Metadata_v01.json")).read_text("utf-8")
    )
    line_id = str(metadata.get("line_id") or cells["line_id"].iloc[0])
    if "in_core" in cells:
        cells = cells[cells["in_core"].eq(True)].reset_index(drop=True)
    dois, judged = ip_doi_fields(ip_doi_basis(metadata), cells)
    classes = metadata.get("class_section") or {}
    threshold = (metadata.get("chargeable_zones") or {}).get("threshold_mv_v")
    if threshold is None:
        threshold = classes.get("chargeable_threshold_mv_v")
    if threshold is None:
        raise ValueError(f"{line_id}: the section records no chargeable threshold")
    members = tuple(
        str(item["member_field_suffix"])
        for item in (metadata.get("sensitivity_ensemble") or {}).get("members", [])
        if item.get("accepted")
        and item.get("member_field_suffix")
        and f"chargeability_mv_v_{item['member_field_suffix']}" in cells
    )
    held = recorded_doi_threshold(metadata)
    return SectionModel(
        line_id=line_id,
        path=path,
        metadata=metadata,
        cells=cells,
        threshold_mv_v=float(threshold),
        chargeable_min_mv_v=recorded_chargeable_floor(metadata) or 0.0,
        dois=dois,
        judged=judged,
        doi_threshold=held if held is not None else ELECTRICAL_DOI_THRESHOLD,
        members=members,
        support=electrical_model_support(metadata),
        electrode_spacing_m=float(metadata.get("electrode_spacing_m") or float("nan")),
        resistivity_split_ohm_m=classes.get("resistivity_split_ohm_m"),
        set_aside=section_set_aside(cells, metadata, read_electrode_span(path), members),
    )


def section_doi(section: SectionModel, basis: str | None) -> np.ndarray:
    """Cells of the line within one of its chargeability DOI measures (all without one)."""

    cells = section.cells
    if basis is None:
        return np.ones(len(cells), dtype=bool)
    index = cells[section.dois[basis]].to_numpy(float)
    return np.isfinite(index) & (index >= 0) & (index <= section.doi_threshold)
