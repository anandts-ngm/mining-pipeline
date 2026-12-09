"""Control-sample arithmetic: CRM recovery, blank contamination, duplicates, insertion rates.

Three campaigns need exactly this - pXRF field screening, rock-chip lab batches and the soil
grid - and the maths is identical in each: compare a measured control against what it is
certified to be, compare a duplicate against its original, and count whether enough controls
were inserted at all. What differs per campaign is only where the labels live, and the readers
own that.

Certified values arrive as prose. The project's sampling workbook records them the way a
certificate prints them - ``"Au 0.499 ppm; Cu 0.776 wt.%"`` with a tolerance line
``"2SD: Au 0.477-0.522; Cu 0.730-0.821"`` and ``IND`` where the certificate declines to state
one - so the parser here speaks that grammar and normalises everything to ppm.

Verdict conventions are stamped onto every row they produce, because neither is methodology:
the two-and-three-sigma CRM windows follow the certificates' own tolerance statements, and the
30% duplicate tolerance follows the campaign's ``BK26_CRM_30pct_QC`` convention. A consumer
reading a verdict can always see which rule made it: the certificate's window, the 2-2s rule
for two successive readings beyond 2SD on one side, or, where a certificate states no window,
the bias limit of a laboratory result or of a field pXRF reading (:class:`BiasLimit`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.geochemistry.units import PPM_PER_UNIT

__all__ = [
    "LABORATORY_BIAS_LIMIT",
    "PXRF_BIAS_LIMIT",
    "TWO_OF_TWO_RULE",
    "BiasLimit",
    "CertifiedValue",
    "CertifiedValueSource",
    "PrecisionModel",
    "blank_contamination",
    "certified_value_table",
    "crm_assessment",
    "duplicate_rpd",
    "insertion_rate",
    "read_certified_values",
    "repeat_precision",
]

#: ``"Au 0.499 ppm"`` / ``"Au <1 ppb"`` / ``"Cu 0.776 wt.%"`` inside a semicolon-separated list.
_CERTIFIED_TERM = re.compile(
    r"(?P<element>[A-Z][a-z]?)\s*(?P<censor><?)\s*(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>wt\.?%|ppm|ppb|%)?"
)

#: ``"Au 0.477-0.522"`` or ``"Au IND"`` inside the tolerance list, after its ``2SD:`` prefix.
_TOLERANCE_TERM = re.compile(
    r"(?P<element>[A-Z][a-z]?)\s+(?:(?P<low>\d+(?:\.\d+)?)\s*-\s*(?P<high>\d+(?:\.\d+)?)|IND)"
)


@dataclass(frozen=True)
class CertifiedValue:
    """One element of one reference material, in ppm.

    A blank's ``"<1 ppb"`` becomes an ``upper_limit_ppm`` with no value: the certificate is
    stating a bound, not a concentration, and carrying it as a value would let a blank check
    compute a recovery against a number that was never measured.
    """

    code: str
    element: str
    value_ppm: float | None
    upper_limit_ppm: float | None
    low_2sd_ppm: float | None
    high_2sd_ppm: float | None
    certificate: str | None

    @property
    def sd1_ppm(self) -> float | None:
        """One standard deviation, recovered from the certificate's own 2SD window."""

        if self.low_2sd_ppm is None or self.high_2sd_ppm is None:
            return None
        return (self.high_2sd_ppm - self.low_2sd_ppm) / 4.0


def read_certified_values(
    path: str | Path, *, sheet: str = "03_QAQC_Эталон", header_row: int = 4
) -> tuple[CertifiedValue, ...]:
    """Every certified element the project's QA/QC register declares, normalised to ppm.

    Rows without a certified-value string (field duplicates, unfilled templates) contribute
    nothing rather than raising: the register mixes control declarations with bookkeeping rows,
    and the caller's question is "what standards exist", not "is every row a standard".
    """

    import pandas as pd

    frame = pd.read_excel(path, sheet_name=sheet, header=header_row)
    records: list[CertifiedValue] = []
    seen: set[tuple[str, str]] = set()
    for _, row in frame.iterrows():
        code = row.get("CRM/Blank code")
        value_text = row.get("Certified value")
        if not isinstance(code, str) or not isinstance(value_text, str):
            continue
        code = code.strip()
        certificate = row.get("Certificate No.")
        certificate = certificate.strip() if isinstance(certificate, str) else None
        tolerance_text = row.get("Tolerance / 2SD")
        tolerances = _parse_tolerances(tolerance_text if isinstance(tolerance_text, str) else "")
        for matched in _CERTIFIED_TERM.finditer(value_text):
            element = matched["element"]
            if (code, element) in seen:
                continue  # the register repeats a standard once per insertion; one truth each
            seen.add((code, element))
            factor = PPM_PER_UNIT[(matched["unit"] or "ppm").casefold()]
            quantity = float(matched["value"]) * factor
            low, high = tolerances.get(element, (None, None))
            records.append(
                CertifiedValue(
                    code=code,
                    element=element,
                    value_ppm=None if matched["censor"] else quantity,
                    upper_limit_ppm=quantity if matched["censor"] else None,
                    # The tolerance list omits units; the certificate states them in the same
                    # unit as the value, so the value's factor applies.
                    low_2sd_ppm=low * factor if low is not None else None,
                    high_2sd_ppm=high * factor if high is not None else None,
                    certificate=certificate,
                )
            )
    return tuple(records)


def certified_value_table(frame, *, code_prefix: str = "") -> tuple[CertifiedValue, ...]:
    """Certified values from a table with one row per material and element, normalised to ppm.

    ``frame`` carries ``code``, ``element``, ``unit``, ``value`` and optionally ``bounded`` (the
    certificate states only an upper bound, ``< value``), ``low`` and ``high`` (its 2SD window)
    and ``certificate``. A code loses ``code_prefix`` and is compared case-blind, so
    ``OREAS 502d`` and a register's ``502d`` name one material.
    """

    import pandas as pd

    from mining_pipeline.core.geochemistry.units import ppm_per_unit

    def bound(row, name, factor):
        return float(row[name]) * factor if pd.notna(row.get(name)) else None

    records = []
    for row in frame.to_dict("records"):
        code = str(row["code"]).removeprefix(code_prefix).strip().casefold()
        factor = ppm_per_unit(str(row["unit"]).strip(), accepted={"ppm", "ppb", "%", "wt.%"})
        if factor is None:
            raise ValueError(f"unsupported certificate unit for {code}: {row['unit']!r}")
        value = float(row["value"]) * factor
        bound_flag = str(row.get("bounded", False)).strip().casefold()
        if bound_flag not in {"true", "false", "0", "1", "0.0", "1.0"}:
            raise ValueError(f"invalid certificate bound flag for {code}: {bound_flag}")
        bounded = bound_flag in {"true", "1", "1.0"}
        records.append(
            CertifiedValue(
                code=code,
                element=str(row["element"]),
                value_ppm=None if bounded else value,
                upper_limit_ppm=value if bounded else None,
                low_2sd_ppm=None if bounded else bound(row, "low", factor),
                high_2sd_ppm=None if bounded else bound(row, "high", factor),
                certificate=str(row.get("certificate", "")),
            )
        )
    keys = [(r.code, r.element) for r in records]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate certificate element definitions")
    return tuple(records)


def _parse_tolerances(text: str) -> dict[str, tuple[float | None, float | None]]:
    out: dict[str, tuple[float | None, float | None]] = {}
    for matched in _TOLERANCE_TERM.finditer(text):
        if matched["low"] is None:  # IND - the certificate declines to state a window
            out[matched["element"]] = (None, None)
        else:
            out[matched["element"]] = (float(matched["low"]), float(matched["high"]))
    return out


@dataclass(frozen=True)
class BiasLimit:
    """How far a reference material may read from its certified value: ``pct`` per cent either
    side. A laboratory result is held to it only where its certificate states no standard
    deviation, a field pXRF reading always (:func:`crm_assessment`). ``basis`` says where the
    number comes from and is stamped on every verdict it makes."""

    pct: float
    basis: str


#: A field pXRF reading. US EPA Method 6200 (Revision 0, February 2007) accepts an instrument's
#: check on a reference material within 20 per cent of its value: section 9.4, "The measured
#: value for each target analyte should be within ±20 percent (%D) of the true value for the
#: calibration verification check to be acceptable", and section 10.2.1, "The %D should be
#: within ±20 percent of the certified value for each analyte". The method sets this for every
#: check, whatever the certificate's window: a certificate's 2SD window is the spread of the
#: laboratories that certified the material by digestion and laboratory finish, which a field
#: instrument reading the material dry through a window is not held to (Nudengiin Khar's soil
#: pXRF failed 654 of 793 readings against those windows).
PXRF_BIAS_LIMIT = BiasLimit(20.0, "US EPA Method 6200 calibration check, sections 9.4 and 10.2.1")
#: A laboratory result. Judgement: no published limit is held for a laboratory control whose
#: certificate states no standard deviation, so 30 per cent stands as the field programme's own
#: QC convention, which is not a standard.
LABORATORY_BIAS_LIMIT = BiasLimit(30.0, "campaign convention")

#: What the criterion of a reading failed by the 2-2s rule starts with, so a consumer can tell
#: that failure from one beyond the 3SD window.
TWO_OF_TWO_RULE = "Westgard 2-2s rule"


def crm_assessment(
    measured,
    certified: tuple[CertifiedValue, ...],
    *,
    bias_limit: BiasLimit = LABORATORY_BIAS_LIMIT,
    certificate_windows: bool = True,
):
    """Per control insertion: recovery against the certificate, with the rule that judged it.

    ``measured`` is one row per control reading with ``code``, ``element`` and ``value_ppm``,
    in the order the readings were made. Verdicts follow the certificate where it speaks:
    inside the 2SD window is PASS, inside 3SD is WARNING, beyond is FAIL - the convention the
    methodology's laboratory guide states. A WARNING also fails where the reading before it of
    the same material and element (and ``method``, where ``measured`` has that column) lies
    beyond 2SD on the same side. That is the 2-2s rule of Westgard, Barry, Hunt and Groth (1981,
    Clinical Chemistry 27(3), 493-501): "the run is rejected when two consecutive control
    observations exceed the same limit", the mean plus two standard deviations or the mean
    minus two, a rule that "can also be applied to two consecutive observations on the same
    control material, one from each of two consecutive runs". One reading beyond 2SD is random
    scatter about one time in twenty; two running on one side are a shift of the whole method.
    The earlier reading stays a WARNING, as the rule rejects the run that completes the pair,
    and the failure's ``criterion`` starts with :data:`TWO_OF_TWO_RULE`.

    Where the certificate gives no window, ``bias_limit`` applies, the laboratory's unless the
    caller passes the field pXRF one. Without ``certificate_windows`` the bias limit judges
    every reading of a certified value, inside it PASS and beyond it FAIL, and the 2-2s rule
    does not apply: a field pXRF reading is held to the limit of its own method
    (:data:`PXRF_BIAS_LIMIT`), not to the certificate's laboratory window. Where the
    certificate gives only an upper bound (a blank), staying under it is the whole test. An element measured against a standard that never certified it
    is NOT_CERTIFIED, not silently dropped - reading a control for the wrong analyte is itself
    a finding.

    A reading below detection or over range carries its limit or ceiling in ``value_ppm``, as
    the laboratory reader holds it. It fails where that bound alone puts it beyond the
    acceptance window (a limit under its low end, a ceiling over its high end or over a blank's
    certified bound), passes where a limit lies within a blank's certified bound, and is
    otherwise unassessable, because it could fall on either side.
    """

    import math

    import pandas as pd

    by_key = {(item.code.casefold(), item.element): item for item in certified}
    rows = []
    # Which side of its certificate's 2SD window each reading lies on (1 above, -1 below, 0
    # inside), NaN where a bounded reading leaves that open, and None where the reading is no
    # observation against such a window.
    sides: list[float | None] = []
    for source in measured.to_dict("records"):
        code, element = source["code"], source["element"]
        value = pd.to_numeric(source["value_ppm"], errors="coerce")
        valid = pd.notna(value) and math.isfinite(value)
        censored, over = _flagged(source, "censored"), _flagged(source, "over_limit")
        mean = float(value) if valid and not (censored or over) else None
        record = by_key.get((str(code).casefold(), str(element)))
        row = {
            **source,
            "code": code,
            "element": element,
            "readings": 1,
            "mean_ppm": mean,
            "certified_ppm": record.value_ppm if record else None,
            "bias_pct": None,
            "verdict": "NOT_CERTIFIED",
            "criterion": "no certified value for this element on this standard",
        }
        absent = _flagged(source, "not_analysed") or _flagged(source, "missing")
        rows.append(row)
        sides.append(None)
        if not valid or absent or ((censored or over) and record is None):
            row["verdict"] = "UNASSESSABLE"
            row["criterion"] = "a finite measured control concentration is required"
            continue
        if record is None:
            continue
        windowed = certificate_windows and record.value_ppm is not None and bool(record.sd1_ppm)
        if censored or over:
            row["verdict"], row["criterion"] = _bounded_verdict(
                record, float(value), above=over, bias_limit=bias_limit, windowed=windowed
            )
            if windowed:
                failed = row["verdict"] == "FAIL"
                sides[-1] = (1.0 if over else -1.0) if failed else math.nan
            continue
        if record.value_ppm is not None:
            assert mean is not None
            row["bias_pct"] = (
                (mean - record.value_ppm) / record.value_ppm * 100.0
                if record.value_ppm != 0
                else None
            )
            sd1 = record.sd1_ppm if windowed else None
            if sd1:
                assert record.low_2sd_ppm is not None and record.high_2sd_ppm is not None
                if record.low_2sd_ppm <= mean <= record.high_2sd_ppm:
                    row["verdict"] = "PASS"
                elif record.low_2sd_ppm - sd1 <= mean <= record.high_2sd_ppm + sd1:
                    row["verdict"] = "WARNING"
                else:
                    row["verdict"] = "FAIL"
                row["criterion"] = "certificate 2SD window; 2-3SD warning, beyond 3SD failure"
                sides[-1] = float((mean > record.high_2sd_ppm) - (mean < record.low_2sd_ppm))
            else:
                within = (
                    abs(row["bias_pct"]) <= bias_limit.pct
                    if row["bias_pct"] is not None
                    else mean == record.value_ppm
                )
                row["verdict"] = "PASS" if within else "FAIL"
                row["criterion"] = f"±{bias_limit.pct:g}% bias ({bias_limit.basis}" + (
                    "; certificate states no 2SD)" if certificate_windows else ")"
                )
        elif record.upper_limit_ppm is not None:
            assert mean is not None
            row["verdict"] = "PASS" if mean <= record.upper_limit_ppm else "FAIL"
            row["criterion"] = (
                f"certified upper bound {record.upper_limit_ppm:g} ppm (blank contamination)"
            )
    _fail_two_of_two(rows, sides)
    return pd.DataFrame(rows)


def _fail_two_of_two(rows: list[dict], sides: list[float | None]) -> None:
    """Fail each warning whose predecessor in its series lies beyond 2SD on the same side.

    A series is the readings of one material and element (and method, where the rows carry
    one) in their given order. A reading that is no observation against a 2SD window is passed
    over; one whose side a bound leaves open breaks the succession, since nothing shows that
    two running readings exceeded the limit.
    """

    before: dict[tuple[str, str, str], tuple[float, dict]] = {}
    for row, side in zip(rows, sides, strict=True):
        if side is None:
            continue
        series = (str(row["code"]).casefold(), str(row["element"]), str(row.get("method", "")))
        previous = before.get(series)
        before[series] = (side, row)
        if previous is None or side == 0 or previous[0] != side or row["verdict"] != "WARNING":
            continue
        row["verdict"] = "FAIL"
        named = previous[1].get("sample_id")
        row["criterion"] = (
            f"{TWO_OF_TWO_RULE}: this reading and the one before it of the same material"
            + (f" ({named})" if isinstance(named, str) and named else "")
            + f" both lie {'above' if side > 0 else 'below'} the certificate's 2SD window"
        )


def _flagged(source, flag: str) -> bool:
    import pandas as pd

    value = source.get(flag)
    return bool(pd.notna(value) and bool(value))


def _bounded_verdict(
    record: CertifiedValue, bound: float, *, above: bool, bias_limit: BiasLimit, windowed: bool
):
    """The verdict a limit (``above`` False) or ceiling (``above`` True) alone settles, against
    the certificate's window where ``windowed`` and otherwise the bias limit."""

    if record.value_ppm is not None:
        sd1 = record.sd1_ppm if windowed else None
        if sd1:
            assert record.low_2sd_ppm is not None and record.high_2sd_ppm is not None
            low, high = record.low_2sd_ppm - sd1, record.high_2sd_ppm + sd1
            window = "the certificate's 3SD window"
        else:
            low = record.value_ppm * (1.0 - bias_limit.pct / 100.0)
            high = record.value_ppm * (1.0 + bias_limit.pct / 100.0)
            window = f"±{bias_limit.pct:g}% of the certified value ({bias_limit.basis})"
        if above and bound >= high:
            return "FAIL", f"over range at {bound:g} ppm, above {window} ({high:g} ppm)"
        if not above and bound <= low:
            return "FAIL", f"below detection at {bound:g} ppm, under {window} ({low:g} ppm)"
    elif record.upper_limit_ppm is not None:
        if above and bound >= record.upper_limit_ppm:
            return "FAIL", f"over range at {bound:g} ppm, above the certified upper bound"
        if not above and bound <= record.upper_limit_ppm:
            return "PASS", f"below detection at {bound:g} ppm, within the certified upper bound"
    return "UNASSESSABLE", "a bounded reading that could fall on either side of the certificate"


def blank_contamination(
    measured,
    certified: tuple[CertifiedValue, ...],
    *,
    detection_multiple: float,
    limit_column: str = "lower_detection_ppm",
):
    """Per blank insertion: whether it carries more than its own material and the instrument's noise.

    A blank tests contamination, not accuracy. Its ceiling is the larger of what its material may
    hold itself (its certified upper bound, the top of its 3SD window, or failing a window its
    certified value) and ``detection_multiple`` times the detection limit (``limit_column``),
    below which a reading is not told from noise. A reading above the ceiling fails and one at or
    below it passes; a result below detection passes where its limit lies within the ceiling, and
    an over-range one fails where its ceiling lies above it. A result below detection with no
    limit stated (a pXRF ``<LOD``) passes where ``detection_multiple`` is at least one, since it
    lies under the instrument's limit and so under any multiple of it. A detected reading above
    the material's own level with no limit known is UNASSESSABLE: nothing tells its noise from
    contamination. Where the blank's material has no certified value for the element, a result
    at or below ``detection_multiple`` times its limit still passes, since the ceiling is never
    lower; one above it is NOT_CERTIFIED, because the material's own content cannot be told
    from contamination. ``measured``
    carries ``code``, ``element``, ``value_ppm`` (a limit or ceiling where the result is
    bounded), the bounding flags and ``limit_column``.
    """

    import math

    import pandas as pd

    by_key = {(item.code.casefold(), item.element): item for item in certified}
    rows = []
    for source in measured.to_dict("records"):
        value = pd.to_numeric(source["value_ppm"], errors="coerce")
        valid = pd.notna(value) and math.isfinite(value)
        censored, over = _flagged(source, "censored"), _flagged(source, "over_limit")
        record = by_key.get((str(source["code"]).casefold(), str(source["element"])))
        row = {
            **source,
            "readings": 1,
            "mean_ppm": float(value) if valid and not (censored or over) else None,
            "certified_ppm": None,
            "bias_pct": None,
            "contamination_ceiling_ppm": None,
            "verdict": "NOT_CERTIFIED",
            "criterion": "no certified value for this element on this blank",
        }
        rows.append(row)
        absent = _flagged(source, "not_analysed") or _flagged(source, "missing")
        unstated = censored and not valid and detection_multiple >= 1
        if absent or not (valid or unstated):
            row["verdict"] = "UNASSESSABLE"
            row["criterion"] = "a finite measured control concentration is required"
            continue
        limit = pd.to_numeric(source.get(limit_column), errors="coerce")
        known = bool(pd.notna(limit) and limit > 0)
        if record is None:
            # The ceiling is never below the multiple of the limit, whatever the material holds,
            # so a reading at or under that multiple passes without a certificate; above it the
            # material's own content cannot be told from contamination.
            noise = detection_multiple * float(limit) if known else None
            if unstated or (noise is not None and not over and value <= noise):
                row["verdict"] = "PASS"
                row["criterion"] = (
                    f"at or below {detection_multiple:g} times the detection limit, under any "
                    "level the material may hold"
                )
            continue
        if record.upper_limit_ppm is not None:
            own = record.upper_limit_ppm
        elif record.sd1_ppm and record.high_2sd_ppm is not None:
            own = record.high_2sd_ppm + record.sd1_ppm
        else:
            own = float(record.value_ppm or 0.0)
        ceiling = max(own, detection_multiple * float(limit)) if known else own
        row["certified_ppm"] = record.value_ppm if record.value_ppm is not None else own
        row["contamination_ceiling_ppm"] = ceiling if known else None
        row["criterion"] = (
            f"contamination ceiling {ceiling:g} ppm: the larger of the material's certified "
            f"upper level {own:g} ppm and {detection_multiple:g} times the detection limit"
            if known
            else f"the material's certified upper level {own:g} ppm; no detection limit known"
        )
        if unstated:
            row["verdict"] = "PASS"
            row["criterion"] = (
                f"below detection, so under {detection_multiple:g} times the detection limit"
            )
        elif censored:
            row["verdict"] = "PASS" if value <= ceiling else "UNASSESSABLE"
        elif over:
            row["verdict"] = "FAIL" if value >= ceiling else "UNASSESSABLE"
        elif value <= ceiling:
            row["verdict"] = "PASS"
        else:
            row["verdict"] = "FAIL" if known else "UNASSESSABLE"
    return pd.DataFrame(rows)


def duplicate_rpd(pairs, *, good_pct: float = 30.0, investigate_pct: float = 50.0):
    """Relative percent difference per duplicate pair: ``200|a-b| / (a+b)``.

    ``pairs`` carries ``element``, ``original_ppm`` and ``duplicate_ppm``. Pairs where either
    side is missing, or both are zero, get a null RPD and an UNASSESSABLE verdict - dividing by
    the pair's own sum makes both cases arithmetic nonsense, not evidence of repeatability
    either way. Verdict bands follow the methodology's duplicate guidance: to ``good_pct`` GOOD,
    to ``investigate_pct`` WARNING, beyond INVESTIGATE.

    Inter-method comparisons retain descriptive RPD but are NOT_COMPARABLE for precision:
    different digestions or measurement procedures need not measure the same measurand.
    """

    import pandas as pd

    frame = pairs.copy()
    original = pd.to_numeric(frame["original_ppm"], errors="coerce")
    duplicate = pd.to_numeric(frame["duplicate_ppm"], errors="coerce")
    total = original + duplicate
    rpd = (200.0 * (original - duplicate).abs() / total).where(total > 0)
    frame["rpd_pct"] = rpd
    frame["verdict"] = pd.Series(pd.NA, index=frame.index, dtype="object").mask(
        rpd.notna() & (rpd <= good_pct), "GOOD"
    )
    frame["verdict"] = frame["verdict"].mask(
        rpd.notna() & (rpd > good_pct) & (rpd <= investigate_pct), "WARNING"
    )
    frame["verdict"] = frame["verdict"].mask(rpd.notna() & (rpd > investigate_pct), "INVESTIGATE")
    frame["verdict"] = frame["verdict"].fillna("UNASSESSABLE")
    if "comparison_kind" in frame:
        frame.loc[frame.comparison_kind.eq("inter_method_comparison"), "verdict"] = "NOT_COMPARABLE"
    return frame


def insertion_rate(primaries: int, controls: dict[str, int], *, one_in: int = 20):
    """Per control kind: how the insertion rate compares to the one-in-N the methodology asks.

    Each kind is reported against its own denominator rather than blended into one percentage,
    because "10% QA/QC overall" can hide a campaign that inserted duplicates faithfully and no
    blanks at all.
    """

    import math

    import pandas as pd

    rows = []
    for kind, count in sorted(controls.items()):
        required = math.ceil(primaries / one_in) if primaries else 0
        rows.append(
            {
                "control_kind": kind,
                "inserted": int(count),
                "primaries": int(primaries),
                "rate_pct": (count / primaries * 100.0) if primaries else None,
                "required_at_one_in": required,
                "meets_rate": count >= required,
                "criterion": f"one control per {one_in} primary samples",
            }
        )
    return pd.DataFrame(rows)


@dataclass(frozen=True)
class PrecisionModel:
    """Measurement standard deviation as a straight line in concentration: ``s0 + k * c``.

    Fitted by Thompson and Howarth's method (1976, 1978): duplicate pairs sorted by their mean,
    grouped into bins, each bin's median absolute difference converted to a standard deviation,
    and a line fitted through those bin estimates. Medians make each bin robust to the odd
    mislabelled pair. The conversion assumes normal errors: a pair difference has variance
    ``2 s^2``, so its median absolute value is ``z(0.75) * sqrt(2) * s``.
    """

    element: str
    s0_ppm: float
    k: float
    pairs: int
    bins: int
    basis: str

    def sd_ppm(self, concentration_ppm) -> np.ndarray:
        c = np.maximum(np.asarray(concentration_ppm, dtype=float), 0.0)
        return np.maximum(self.s0_ppm + self.k * c, 0.0)

    def misclassification(self, concentration_ppm, threshold_ppm: float) -> np.ndarray:
        """Chance that one reading lands on the other side of ``threshold_ppm``.

        Its ``q (1 - q)`` averaged over the data is the variance an indicator at that threshold
        inherits from measurement error alone, which is the floor for an indicator nugget.
        """

        from scipy.stats import norm

        c = np.asarray(concentration_ppm, dtype=float)
        sd = np.maximum(self.sd_ppm(c), 1e-12)
        return norm.cdf(-np.abs(c - threshold_ppm) / sd)


def repeat_precision(pairs, *, pairs_per_bin: int = 11) -> PrecisionModel | None:
    """A Thompson-Howarth precision line from one element's pairs in ``first`` and ``second``.

    The element name, if any, is read from ``pairs.attrs["element"]``. Returns ``None`` with
    fewer than two bins: a line through one point is not a precision model.
    Only the first two readings of a repeated sample should be supplied; more readings of one
    sample are not independent pairs.
    """

    from scipy.stats import norm

    first = np.asarray(pairs["first"], dtype=float)
    second = np.asarray(pairs["second"], dtype=float)
    keep = np.isfinite(first) & np.isfinite(second) & (first >= 0) & (second >= 0)
    first, second = first[keep], second[keep]
    count = len(first)
    if count < 2 * pairs_per_bin:
        return None
    mean = (first + second) / 2.0
    difference = np.abs(first - second)
    order = np.argsort(mean, kind="stable")
    mean, difference = mean[order], difference[order]
    bins = count // pairs_per_bin
    edges = np.linspace(0, count, bins + 1).astype(int)
    to_sd = norm.ppf(0.75) * np.sqrt(2.0)
    centres = np.array([mean[a:b].mean() for a, b in zip(edges[:-1], edges[1:], strict=True)])
    sds = np.array(
        [np.median(difference[a:b]) / to_sd for a, b in zip(edges[:-1], edges[1:], strict=True)]
    )
    k, s0 = np.polyfit(centres, sds, 1)
    if s0 < 0:
        # A negative intercept is a fitting artefact at the low end; refit through the origin.
        s0, k = 0.0, float(np.sum(centres * sds) / np.sum(centres**2))
    return PrecisionModel(
        element=str(pairs.attrs.get("element", "")),
        s0_ppm=float(s0),
        k=float(max(k, 0.0)),
        pairs=int(count),
        bins=int(bins),
        basis=(
            f"Thompson-Howarth: {count} pairs in {bins} bins of about {pairs_per_bin}, bin "
            "median |difference| / (z0.75 * sqrt 2), least-squares line through bin estimates"
        ),
    )


@dataclass(frozen=True)
class CertifiedValueSource:
    """The certified CRM values a sampling journal declares, or why it declares none."""

    values: tuple[CertifiedValue, ...] = ()
    gap: str | None = None
    failure: IngestFailure | None = None

    @property
    def ingest_failures(self) -> tuple[IngestFailure, ...]:
        return (self.failure,) if self.failure is not None else ()

    def notes(self) -> list[str]:
        """What a phase records about this source beyond the values it read."""

        if self.gap:
            return [self.gap]
        return [f"configured input failed: {failure.note()}" for failure in self.ingest_failures]
