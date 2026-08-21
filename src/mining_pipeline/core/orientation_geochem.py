"""The orientation-geochemistry record: soil profiles, pans, and the pXRF-versus-lab question.

Phase 08 exists to answer method questions - which depth, which horizon, which mesh, whether a
handheld tracks the laboratory - and the honest answers live in what the campaign actually
varied. The soil journal registers 418 samples on 56 lines, one horizon throughout, no mesh
test, and no per-station depth profiles - depth varies row to row across the survey, which
confounds any depth comparison with location; the stream-sediment journal is an unfilled
template; the pan-concentrate journal holds six rows. This module reads those records as they are and computes the comparisons the data can
support, so the phase reports tested parameters with evidence and untested ones as decisions
still to be earned.

Identifiers, control classification and population statistics come from the shared engines -
``sample_ids``, the ``pxrf`` control patterns, ``geochem`` - so a soil CRM typed ``Oreos 502d``
means here exactly what it means in every other register.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core import sample_ids
from mining_pipeline.core.pxrf import classify_reading

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    pass

__all__ = [
    "OrientationGeochemError",
    "depth_response",
    "line_spacing",
    "pxrf_lab_comparison",
    "read_heavy_mineral_journal",
    "read_soil_journal",
    "read_stream_journal",
]


class OrientationGeochemError(Exception):
    """The workbook is not a readable orientation record."""


#: Soil journal header -> tidy name. The depth columns are headed "cm" but carry metres
#: (0.15-0.30); values are kept as written and the ambiguity is the caller's to report.
_SOIL_COLUMNS: dict[str, str] = {
    "QA_QC": "qa_qc",
    "Master Sample ID": "sample_id_raw",
    "Date": "date",
    "Sampler": "sampler",
    "Easting": "easting",
    "Northing": "northing",
    "RL": "elevation",
    "Sample weight kg": "weight_kg",
    "Grid/Line": "line_id",
    "Station": "station",
    "Soil horizon": "horizon",
    "Depth from cm": "depth_from",
    "Depth to cm": "depth_to",
    "Sieve fraction": "material_note",
    "Regolith": "regolith",
    "Colour": "colour",
    "Moisture": "moisture",
    "Photo IDs": "photo_ids",
    "Checked by": "checked_by",
    "Remarks": "remarks",
}

_STREAM_COLUMNS: dict[str, str] = {
    "Master Sample ID": "sample_id_raw",
    "Date": "date",
    "Sampler": "sampler",
    "Easting": "easting",
    "Northing": "northing",
    "RL": "elevation",
    "Sample weight kg": "weight_kg",
    "Stream/Drainage ID": "drainage_id",
    "Catchment area km2": "catchment_km2",
    "Sediment type": "sediment_type",
    "Mesh/sieve": "mesh",
    "Panned concentrate weight g": "concentrate_g",
    "Heavy mineral description": "heavy_minerals",
    "Water flow": "water_flow",
    "Contamination risk": "contamination_risk",
}

_HEAVY_COLUMNS: dict[str, str] = dict(_STREAM_COLUMNS) | {"Depth (м)": "depth_m"}

_SOIL_NUMERIC = ("easting", "northing", "elevation", "weight_kg", "depth_from", "depth_to")


def _header_row(frame, marker: str) -> int:
    for index in range(min(8, len(frame))):
        if any(str(value).strip() == marker for value in frame.iloc[index]):
            return index
    raise OrientationGeochemError(f"no header row carries {marker!r} in the first eight rows")


def _read_sheet(path: Path, sheet: str, columns: dict[str, str]):
    import pandas as pd

    try:
        raw = pd.read_excel(path, sheet_name=sheet, header=None)
    except ValueError as exc:
        raise OrientationGeochemError(f"{path.name} has no sheet {sheet!r}") from exc
    header = _header_row(raw, "Master Sample ID")
    frame = pd.read_excel(path, sheet_name=sheet, header=header)
    frame = frame[[c for c in frame.columns if str(c) in columns]]
    frame = frame.rename(columns={c: columns[str(c)] for c in frame.columns})
    frame = frame.dropna(subset=["sample_id_raw"])
    frame["sample_id"] = frame["sample_id_raw"].map(lambda v: sample_ids.normalise(str(v)))
    return frame


def read_soil_journal(path: str | Path):
    """The orientation soil register, with the profile design made explicit.

    Adds ``control_kind`` from the shared classifier, and ``station_id`` / ``subsample``
    parsed from the identifier so a ``-1S`` insert stays tied to its station. The sub-numbers
    are QC inserts and repeats, not depth positions: no identifier reaches ``-2``, so the
    campaign ran no per-station depth profile.
    """

    import pandas as pd

    journal = _read_sheet(Path(path), "05_Soil_Хөрс", _SOIL_COLUMNS)
    for column in _SOIL_NUMERIC:
        journal[column] = pd.to_numeric(journal[column], errors="coerce")
    journal["control_kind"] = journal["qa_qc"].map(lambda v: classify_reading(v).value)
    parsed = journal["sample_id"].map(sample_ids.parse)
    journal["station_id"] = [
        f"{p.campaign}-{p.sequence}" if p is not None else None for p in parsed
    ]
    journal["subsample"] = [p.subsample if p is not None else None for p in parsed]
    return journal


def read_stream_journal(path: str | Path):
    """The stream-sediment register - on this campaign, an unfilled template (zero rows)."""

    return _read_sheet(Path(path), "07b_УрсгалЛитогео_Stream", _STREAM_COLUMNS)


def read_heavy_mineral_journal(path: str | Path):
    """The pan-concentrate register: few rows, but every one a physical concentrate."""

    import pandas as pd

    journal = _read_sheet(Path(path), "07a_Шлих_HeavyConc", _HEAVY_COLUMNS)
    for column in ("easting", "northing", "weight_kg"):
        journal[column] = pd.to_numeric(journal[column], errors="coerce")
    return journal


def pxrf_lab_comparison(
    pxrf_wide,
    lab_tidy,
    *,
    elements: tuple[str, ...],
    suitable_rho: float = 0.8,
    conditional_rho: float = 0.5,
    minimum_pairs: int = 20,
):
    """Per element: does the handheld track the laboratory on the samples both measured.

    ``pxrf_wide`` carries ``sample_id`` and ``<El>_ppm`` columns; ``lab_tidy`` is the
    ``assay_lab`` shape. Pairing is by normalised identifier and never looser. The verdict
    vocabulary is the methodology's - ``suitable`` for field screening, ``conditional``,
    ``laboratory-only`` - and the criteria (Spearman rank correlation over the pairs, with a
    minimum pair count) are stamped on every row, because the cutoffs are conventions rather
    than physics. Gold is laboratory-only by policy whatever the numbers say: detection limits
    and the nugget effect make a handheld Au figure unusable as evidence even when it happens
    to correlate.
    """

    import numpy as np
    import pandas as pd

    lab = lab_tidy[~lab_tidy["censored"] & ~lab_tidy["not_analysed"]].copy()
    lab["sample_id"] = lab["sample_id"].map(lambda v: sample_ids.normalise(str(v)))
    rows = []
    for element in elements:
        lab_values = (
            lab[(lab["element"] == element) & (lab["analyte"] == element)]
            .set_index("sample_id")["value_ppm"]
            .dropna()
        )
        column = f"{element}_ppm"
        if column not in pxrf_wide.columns or lab_values.empty:
            rows.append(_comparison_row(element, 0, None, None, "no paired data"))
            continue
        field = (
            pxrf_wide.dropna(subset=[column]).set_index("sample_id")[column].groupby(level=0).mean()
        )
        paired = pd.concat([field, lab_values], axis=1, join="inner", keys=["pxrf", "lab"])
        paired = paired[(paired["pxrf"] > 0) & (paired["lab"] > 0)]
        if len(paired) < 3:
            rows.append(_comparison_row(element, len(paired), None, None, "too few pairs"))
            continue
        rho = float(paired["pxrf"].corr(paired["lab"], method="spearman"))
        bias = float(np.median((paired["pxrf"] - paired["lab"]) / paired["lab"] * 100.0))
        if element == "Au":
            verdict = "laboratory-only"
            reason = "policy: pXRF gold is not decision-grade whatever the correlation"
        elif len(paired) < minimum_pairs:
            verdict = "conditional"
            reason = f"only {len(paired)} pairs against a minimum of {minimum_pairs}"
        elif rho >= suitable_rho:
            verdict = "suitable"
            reason = f"Spearman rho {rho:.2f} at or above {suitable_rho:g}"
        elif rho >= conditional_rho:
            verdict = "conditional"
            reason = f"Spearman rho {rho:.2f} between {conditional_rho:g} and {suitable_rho:g}"
        else:
            verdict = "laboratory-only"
            reason = f"Spearman rho {rho:.2f} below {conditional_rho:g}"
        rows.append(_comparison_row(element, len(paired), rho, bias, reason, verdict))
    return pd.DataFrame(rows)


def _comparison_row(element, pairs, rho, bias, reason, verdict="not-assessable"):
    return {
        "element": element,
        "pairs": int(pairs),
        "spearman_rho": rho,
        "median_bias_pct": bias,
        "verdict": verdict,
        "criterion": reason,
    }


def depth_response(journal, values_wide, *, elements: tuple[str, ...]):
    """Median element response by sampling-depth band, across the whole survey.

    Weak evidence by construction, and said so: the campaign ran no per-station depth profiles,
    so depth varies *between places* rather than within one pit, and any response difference is
    confounded with geology. The bands are still worth tabulating - they are the only depth
    variation that exists - but the table answers "what was sampled where" and cannot answer
    "which depth performs best". That requires the orientation profiles the methodology asks for.
    """

    import pandas as pd

    banded = journal[journal["depth_from"].notna() & journal["depth_to"].notna()].copy()
    if banded.empty:
        return pd.DataFrame(
            columns=["depth_band", "samples", *[f"{e}_median_ppm" for e in elements]]
        )
    banded["depth_band"] = (
        banded["depth_from"].round(2).astype(str) + "-" + banded["depth_to"].round(2).astype(str)
    )
    merged = banded.merge(values_wide, on="sample_id", how="left")
    rows = []
    for band, group in merged.groupby("depth_band"):
        row: dict[str, object] = {"depth_band": band, "samples": int(len(group))}
        for element in elements:
            column = f"{element}_ppm"
            row[f"{element}_median_ppm"] = (
                float(group[column].median()) if column in group.columns else None
            )
        rows.append(row)
    return pd.DataFrame(rows).sort_values("depth_band", ignore_index=True)


def line_spacing(journal):
    """Per orientation line: samples, length, and the median distance between stations.

    The executed design, measured rather than recalled - the numbers the recommended-method
    decision starts from.
    """

    import numpy as np
    import pandas as pd

    located = journal[
        journal["line_id"].notna() & journal["easting"].notna() & journal["northing"].notna()
    ]
    rows = []
    for line, group in located.groupby("line_id"):
        # One point per station: profile sub-samples share a pit and would read as 0 m spacing.
        stations = group.groupby("station_id")[["easting", "northing"]].mean()
        ordered = stations.sort_values(["easting", "northing"])
        if len(ordered) < 2:
            rows.append(
                {
                    "line_id": line,
                    "stations": len(ordered),
                    "median_spacing_m": None,
                    "length_m": 0.0,
                }
            )
            continue
        deltas = np.sqrt(np.diff(ordered["easting"]) ** 2 + np.diff(ordered["northing"]) ** 2)
        rows.append(
            {
                "line_id": line,
                "stations": int(len(ordered)),
                "median_spacing_m": float(np.median(deltas)),
                "length_m": float(deltas.sum()),
            }
        )
    return pd.DataFrame(rows).sort_values("line_id", ignore_index=True)
