"""Portable-XRF field screening readings, in both the shapes this project receives them.

The instrument writes one row per reading and seven columns per element, so a routine 40-element
geochemistry method arrives as roughly 300 columns of which most are calibration bookkeeping. A
processed workbook of the same campaign arrives quite differently - one ``<El>_ppm`` column per
element, coordinates already projected, and a ``QA_Type`` column naming the control samples. Both
are pXRF results and both have to be readable, because between them they carry things neither has
alone: the raw export holds the per-channel counting error, and the processed workbook holds the
QA/QC classification without which none of the methodology's section 7 checks can run at all.

Two judgements live here.

A non-detect is not a measurement of zero. The instrument reports it as a concentration of exactly
zero while still reporting the counting error for that channel, so zero is censored data and
averaging it as zero ppm drags every summary statistic toward the floor. A *blank* cell is a third
state again - the channel was not reported - and collapsing it into "below detection" understates
how much of an element column is real.

A control reading is not ground. Calibration checks, CRMs and blanks are measurements of known
material, and leaving them in the population both inflates the background and manufactures
anomalies out of the check standard itself.
"""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.geochemistry.pxrf_readers import (
    ControlKind,
    PXRFError,
    VantaExport,
    classify_reading,
)

__all__ = [
    "SCREENING_ELEMENTS",
    "ControlKind",
    "PXRFError",
    "VantaExport",
    "acquisition_identity",
    "classify_reading",
    "read_native_element_table",
    "read_pxrf",
]

#: Elements the methodology maps individually (guide section 12.3). Deliberately the guide's list
#: and not a superset: adding elements here would publish screening the methodology never asked
#: for. Sb and Ag are measured without being promoted to standalone maps.
SCREENING_ELEMENTS: tuple[str, ...] = ("Cu", "Pb", "Zn", "As", "Mo", "W", "Sn", "Mn", "Fe", "S")
#: The chemical elements to uranium. An instrument also writes columns that are no element (the
#: Vanta's light-element balance, ``LE``), which a campaign taking every element leaves out.
ELEMENT_SYMBOLS = frozenset((
    "H", "He", "Li", "Be", "B", "C", "N", "O", "F", "Ne", "Na", "Mg", "Al", "Si", "P",
    "S", "Cl", "Ar", "K", "Ca", "Sc", "Ti", "V", "Cr", "Mn", "Fe", "Co", "Ni", "Cu", "Zn",
    "Ga", "Ge", "As", "Se", "Br", "Kr", "Rb", "Sr", "Y", "Zr", "Nb", "Mo", "Tc", "Ru", "Rh",
    "Pd", "Ag", "Cd", "In", "Sn", "Sb", "Te", "I", "Xe", "Cs", "Ba", "La", "Ce", "Pr", "Nd",
    "Pm", "Sm", "Eu", "Gd", "Tb", "Dy", "Ho", "Er", "Tm", "Yb", "Lu", "Hf", "Ta", "W", "Re",
    "Os", "Ir", "Pt", "Au", "Hg", "Tl", "Pb", "Bi", "Po", "At", "Rn", "Fr", "Ra", "Ac", "Th",
    "Pa", "U",
))  # fmt: skip


def acquisition_identity(row, *, fallback: str | None = None) -> str:
    """Use the instrument acquisition key, otherwise the content-addressed source row.

    Sample names and concentrations are never acquisition identifiers: the same material can
    be measured twice, and unrelated samples can have identical rounded results.
    """
    import json
    import re

    import pandas as pd

    values = [row.get(key) for key in ("instrument_serial", "reading_number", "measured_at")]
    if all(pd.notna(value) and str(value).strip() for value in values):
        recorded = str(values[2]).strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", recorded):
            try:
                timestamp = pd.Timestamp(recorded)
            except ValueError, TypeError:
                pass
            else:
                if timestamp.tzinfo is not None:
                    timestamp = timestamp.tz_convert("UTC")
                # A naive instrument clock stays naive; no local timezone is inferred.
                return "acquisition:" + json.dumps(
                    [str(value).strip() for value in values[:2]] + [timestamp.isoformat()]
                )
    return "source:" + (fallback if fallback is not None else str(row["reading_key"]))


def read_native_element_table(
    path: str | Path,
    *,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    sheet_name: str | None = None,
    metadata_columns: dict[str, str] | None = None,
    measurement_sheet: str | None = None,
    blank_below_detection: tuple[str, ...] = (),
    unmatched_readings: dict[str, str] | None = None,
    cache_root: Path | None = None,
) -> VantaExport:
    from mining_pipeline.core.geochemistry.normalization import normalize_pxrf

    data = normalize_pxrf(
        Path(path),
        projected_epsg=projected_epsg,
        native_unit=native_unit,
        sheet_name=sheet_name,
        metadata_columns=metadata_columns,
        native_table=True,
        measurement_sheet=measurement_sheet,
        blank_below_detection=blank_below_detection,
        unmatched_readings=unmatched_readings,
        cache_root=cache_root,
    )
    return _normalized_export(Path(path), data)


def read_pxrf(
    path: str | Path,
    *,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    cache_root: Path | None = None,
) -> VantaExport:
    """Normalize supported pXRF exports before screening or population reconciliation."""
    from mining_pipeline.core.geochemistry.normalization import normalize_pxrf

    data = normalize_pxrf(
        Path(path), projected_epsg=projected_epsg, native_unit=native_unit, cache_root=cache_root
    )
    return _normalized_export(Path(path), data)


def _normalized_export(path: Path, data) -> VantaExport:
    from mining_pipeline.core.geochemistry.normalization import pxrf_scientific_contract

    readings = data.frame("readings")
    results = data.frame("results")
    readings["source"] = data.manifest["source_name"] if path.is_dir() else path.name
    readings["source_path"] = str(path.resolve())
    readings.attrs["normalized_dataset"] = str(data.directory)
    contract = pxrf_scientific_contract(data).model_dump(mode="json")
    readings.attrs["scientific_contract"] = contract
    results.attrs["normalized_dataset"] = str(data.directory)
    results.attrs["scientific_contract"] = contract
    return VantaExport(path, readings, results)
