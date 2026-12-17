"""Measurement quality and uncertainty for DC and IP observations."""

from __future__ import annotations

import json
from itertools import combinations
from typing import NamedTuple

import numpy as np

from .contracts import FULL_SCALE_FIELD
from .iris_binary import CHARGEABILITY_LIMITS_MV_V

MONOTONE_FRACTION_FLOOR = 0.5

#: The columns a reading's decay windows arrive in, in the order they are looked for: an IRIS
#: file's chargeability of each window in mV/V, and a GDP-32 dump's window values in the
#: receiver's own unit, which the dump does not state. The decay test reads only the order and
#: the signs of a curve's values, which no unit or window time changes, so one rule judges both.
DECAY_WINDOW_COLUMNS = ("window_m_mv_v", "window_values")

_DECAY_MEASURES = (
    "windows",
    "monotone_fraction",
    "early",
    "late",
    "decay_ratio",
    "has_negative_window",
    "rises",
    "physical",
)

#: The QC columns holding each reading's spread among its quadripole's readings
#: (``judge_repeats``), written where ``repeat_uncertainty`` is set: the resistance in ohm and
#: the chargeability in mV/V. The error model takes each as the least uncertainty of the reading.
REPEAT_SPREAD_DC = "r_repeat_spread_ohm"
REPEAT_SPREAD_IP = "m_repeat_spread_mv_v"

#: The QC columns holding the chargeability noise floor of each reading's line in mV/V, which
#: rule gave it (one of the ``FLOOR_*`` bases below) and how many repeat pairs of chargeability the line has,
#: written where ``repeat_uncertainty`` is set (``chargeability_floors``).
IP_NOISE_FLOOR = "m_noise_floor_mv_v"
IP_NOISE_FLOOR_BASIS = "m_noise_floor_basis"
IP_REPEAT_PAIRS = "m_repeat_pairs"

#: The columns of a line's readings the DC fit reads: its resistances and what
#: ``dc_standard_deviation`` makes their uncertainty of. A fit is handed only those of these the
#: readings hold, and its checkpoint is keyed on them (``inversion.fitted_readings``), so a
#: column no fit reads, such as a note or where a reading came from, never keys a fit. A column
#: read by the error model must be listed here, or the fit would not be handed it.
DC_FIT_COLUMNS = ("line_id", "r_ohm", REPEAT_SPREAD_DC, "r_std_ohm")
#: The columns the IP fit reads: the chargeabilities and what ``_ip_standard_deviation`` makes
#: their uncertainty of.
IP_FIT_COLUMNS = (
    "m_mv_v",
    IP_NOISE_FLOOR,
    "q",
    "q_unit",
    "stacks",
    REPEAT_SPREAD_IP,
    "ip_error_factor",
)

#: Where a line's chargeability noise floor came from: its own repeat pairs, or the standard's
#: floor because the line has too few pairs, because its pairs are as noisy as the standard's
#: floor or noisier, or because more than half of them are identical, which leaves their median
#: difference at zero and their scatter hidden by the resolution the values are stored to.
FLOOR_FROM_REPEATS = "repeat_pairs"
FLOOR_STANDARD = "standard"
FLOOR_STANDARD_CAP = "standard_cap"
FLOOR_STANDARD_IDENTICAL = "standard_identical_pairs"

#: A median absolute deviation times 1.4826 is the standard deviation of normally distributed
#: values: half of them lie within 0.6745 standard deviations of their median, and 1 / 0.6745 is
#: 1.4826. Unlike the standard deviation, it does not move when a few of the values are wrong.
ROBUST_SIGMA = 1.4826

#: Judgement: a repeat is set aside when it lies further from the median of its quadripole's
#: readings than this many times the larger of their robust spread and the error model's own
#: uncertainty. Three is the usual cut for a gross error; no published source was checked for
#: it here.
REPEAT_OUTLIER_SPREADS = 3.0

#: The fewest readings of a quadripole that are judged against each other. Two that differ have
#: no majority and no median apart from both, so a pair keeps its standard deviation.
REPEATS_TO_JUDGE = 3

#: Judgement: the fewest repeat pairs of chargeability from which a line's own noise floor is
#: taken. A median of fewer differences moves too much with each one to stand for the line.
FLOOR_REPEAT_PAIRS = 10

#: Why a reading's repeats set it aside (``qc_reason``): its apparent resistivity is negative
#: where other readings of its quadripole have the same magnitude with a positive one, as a
#: reversed connection gives; its resistance is far from theirs for another reason; or its
#: chargeability alone is.
POLARITY_REVERSED = "repeat_polarity_reversed"
RESISTANCE_OUTLIER = "resistance_repeat_outlier"
CHARGEABILITY_OUTLIER = "chargeability_repeat_outlier"


def decay_diagnostics(frame):
    """Describe decay shape; the legacy ``physical`` column is a heuristic QC flag.

    Rising or negative windows can have instrumental, noise or physical causes. These
    diagnostics alone neither identify an artefact nor justify deleting a measurement.

    Each reading's curve is read from the first of ``DECAY_WINDOW_COLUMNS`` that holds one for
    it, named in ``source``. ``early`` and ``late`` are in that column's unit: mV/V for an IRIS
    reading, the receiver's window unit for a GDP-32 reading.
    """

    import numpy as np
    import pandas as pd

    if frame is None or not len(frame) or not any(c in frame for c in DECAY_WINDOW_COLUMNS):
        return pd.DataFrame(columns=["reading", *_DECAY_MEASURES, "source"])
    # Each curve is assessed at its own length. Truncating every reading to the shortest one
    # in the file would compute a twenty-window decay from two windows, collapsing its ratio
    # toward 1.0 and turning a clean decay into a borderline call; and one blank window cell
    # would make the stack ragged and lose the diagnostic for every other reading.
    curves, sources = _decay_curves(frame)
    if not any(len(curve) >= 2 for curve in curves):
        raise ValueError("decay windows are absent or too short to assess")
    rows = []
    for curve in curves:
        values = np.asarray(curve, dtype=float)
        if values.size < 2:
            # A reading whose windows are missing or unreadable is reported as unassessable
            # rather than dropped: the count of readings has to keep matching the file.
            rows.append((values.size, np.nan, np.nan, np.nan, np.nan, False, False, False))
            continue
        steps = np.diff(values)
        span = max(1, min(3, values.size // 2))
        early = float(values[:span].mean())
        late = float(values[-span:].mean())
        monotone = float((steps <= 0).sum() / steps.size)
        negative = bool((values < 0).any())
        rises = bool(late > early)
        rows.append(
            (
                int(values.size),
                monotone,
                early,
                late,
                float(early / late) if late != 0 else np.nan,
                negative,
                rises,
                (not negative) and (not rises) and monotone >= MONOTONE_FRACTION_FLOOR,
            )
        )
    table = pd.DataFrame(rows, columns=list(_DECAY_MEASURES))
    table.insert(0, "reading", list(frame.get("reading", pd.RangeIndex(len(frame)))))
    table["source"] = sources
    return table


def _decay_curves(frame) -> tuple[list[list[float]], list[str]]:
    """Each reading's decay curve and the column it was read from, empty where it has none.

    A frame of one receiver carries one of ``DECAY_WINDOW_COLUMNS``. A joint frame of both
    receivers carries both, each blank on the other receiver's readings.
    """

    curves: list[list[float]] = [[] for _ in range(len(frame))]
    sources = [""] * len(frame)
    for name in DECAY_WINDOW_COLUMNS:
        if name not in frame:
            continue
        for row, value in enumerate(frame[name]):
            if not curves[row] and (curve := _windows(value)):
                curves[row], sources[row] = curve, name
    return curves, sources


def _windows(value) -> list[float]:
    """The receiver's per-window chargeabilities, however they were carried.

    ``read_elrec_bin`` serialises them as JSON so the frame stays writable to parquet, so a
    reader that has been through a round trip holds text where the parser held floats.
    """

    if isinstance(value, str):
        try:
            return [float(v) for v in json.loads(value)]
        except TypeError, ValueError:
            return []
    try:
        return [float(v) for v in value]
    except TypeError:
        return []


def _lines(frame, line_id=None) -> np.ndarray:
    """Each reading's line: its ``line_id`` column, or ``line_id`` where the frame is one line."""

    if "line_id" in frame:
        return frame["line_id"].astype(str).to_numpy(dtype=object)
    return np.full(len(frame), "" if line_id is None else str(line_id), dtype=object)


def _ip_error_model(frame, eta_obs, settings) -> np.ndarray:
    """The chargeability error model in V/V, before a reading's repeats and its QC factor: the
    relative error plus the larger of the receiver's standard error and the noise floor.

    The floor is the reading's line's own where QC found one (``IP_NOISE_FLOOR``), else the
    standard's. The receiver's ``q`` counts only in verified mV/V. An IRIS ``q`` is the standard
    deviation between the reading's stacks (``iris_binary.CHARGEABILITY_LIMITS_MV_V``), so it is
    divided by the square root of their number (``stacks``, a column only the IRIS reader
    writes) to give the standard error of their mean, which is what a GDP-32 ``q`` already is.
    A reading without a stack count keeps its ``q``.
    """

    standard = settings.ip_noise_floor_mv_v / 1000.0
    floor = np.full(np.shape(eta_obs), standard)
    if IP_NOISE_FLOOR in frame:
        own = frame[IP_NOISE_FLOOR].to_numpy(float) / 1000.0
        floor = np.where(np.isfinite(own) & (own > 0), own, standard)
    error = floor
    if "q" in frame and "q_unit" in frame:
        q = np.abs(frame["q"].to_numpy(float)) / 1000.0
        if "stacks" in frame:
            stacks = frame["stacks"].to_numpy(float)
            counted = np.isfinite(stacks) & (stacks >= 1)
            q = np.where(counted, q / np.sqrt(np.where(counted, stacks, 1.0)), q)
        verified = np.isfinite(q) & (frame["q_unit"].to_numpy() == "mV/V")
        error = np.where(verified, np.maximum(q, floor), floor)
    return settings.ip_relative_error * np.abs(eta_obs) + error


def _ip_standard_deviation(frame, eta_obs, settings):
    """Each reading's chargeability uncertainty in V/V: the error model, at least the spread of
    the reading's repeats, times its QC factor."""

    uncertainty = _ip_error_model(frame, eta_obs, settings)
    if REPEAT_SPREAD_IP in frame:
        # ``fmax`` keeps the error model where a reading has no repeat (a NaN spread).
        uncertainty = np.fmax(uncertainty, frame[REPEAT_SPREAD_IP].to_numpy(float) / 1000.0)
    scale = frame["ip_error_factor"].to_numpy(float) if "ip_error_factor" in frame else 1.0
    return uncertainty * scale


def _dc_error_model(values, lines, settings) -> tuple[np.ndarray, np.ndarray]:
    """The DC error model in ohm, before a reading's repeats, and the noise floor it stands on.

    The floor is ``dc_noise_floor_fraction`` of the median magnitude of the readings of the
    reading's own line (``values`` that are not NaN), as each line has when it is inverted
    alone. One floor from the median of all the readings of a joint model weights its lines
    unequally where their signals differ: over Tsagaan Del's ten lines it is 6.4-7.3 % of the
    median reading of each GDP-32 line and 1.4-1.7 % of each IRIS line's.
    """

    import pandas as pd

    magnitude = np.abs(np.asarray(values, dtype=float))
    medians = pd.Series(magnitude).groupby(np.asarray(lines)).transform("median").to_numpy(float)
    floor = np.maximum(settings.dc_noise_floor_fraction * medians, 1e-12)
    return np.hypot(settings.dc_relative_error * magnitude, floor), floor


def dc_standard_deviation(frame, settings):
    """Each reading's resistance uncertainty in ohm and the noise floor under it: one number
    for a frame of one line, each line's own by line id for a joint frame of several."""

    lines = _lines(frame)
    uncertainty, floor = _dc_error_model(frame["r_ohm"].to_numpy(float), lines, settings)
    if REPEAT_SPREAD_DC in frame:
        uncertainty = np.fmax(uncertainty, frame[REPEAT_SPREAD_DC].to_numpy(float))
    if "r_std_ohm" in frame:
        supplied = frame["r_std_ohm"].to_numpy(float)
        uncertainty = np.where(np.isfinite(supplied) & (supplied > 0), supplied, uncertainty)
    by_line = {str(line): float(value) for line, value in zip(lines, floor, strict=True)}
    return uncertainty, next(iter(by_line.values())) if len(by_line) == 1 else by_line


class RepeatJudgement(NamedTuple):
    """What the repeats of each reading's quadripole say of it (``judge_repeats``)."""

    #: The spread of the reading's resistance among its repeats in ohm and of its chargeability
    #: in mV/V, NaN for a reading measured once or set aside.
    dc_spread: np.ndarray
    ip_spread: np.ndarray
    #: Readings whose resistance is set aside, as a reversed polarity or as another outlier,
    #: and readings whose chargeability alone is.
    polarity_reversed: np.ndarray
    resistance_outlier: np.ndarray
    chargeability_outlier: np.ndarray
    #: The chargeability noise floor of the reading's line (``chargeability_floors``).
    floor_mv_v: np.ndarray
    floor_basis: np.ndarray
    repeat_pairs: np.ndarray


def _quadripole_groups(keys, used) -> list[np.ndarray]:
    """The rows of each quadripole among the ``used`` readings, in the order they were read."""

    groups: dict[str, list[int]] = {}
    for row in np.flatnonzero(used):
        groups.setdefault(keys[row], []).append(int(row))
    return [np.asarray(rows, dtype=int) for rows in groups.values()]


def _repeat_limit(values, model) -> tuple[float, float, float]:
    """The median of one quadripole's repeats, their robust spread and how far from the median
    a repeat may lie.

    The robust spread is ``ROBUST_SIGMA`` times the median absolute deviation, and the limit
    ``REPEAT_OUTLIER_SPREADS`` times the larger of that spread and the error model's uncertainty
    (``model``, its median over the repeats). The error model is in the limit because the robust
    spread of a few repeats is often zero or nearly so: of three readings it is 1.4826 times the
    smaller of their two gaps, and values stored to a coarse step repeat exactly. On the spread
    alone, 983 of the 12,001 chargeabilities of Nudengiin Khar's thirty lines would be outliers;
    with the error model in the limit, 41 are.
    """

    centre = float(np.median(values))
    robust = ROBUST_SIGMA * float(np.median(np.abs(values - centre)))
    return centre, robust, REPEAT_OUTLIER_SPREADS * max(robust, float(np.median(model)))


def _reversed_polarity(apparent, used, keys, model) -> np.ndarray:
    """Readings taken with a reversed connection, as their quadripole's other readings show.

    ``apparent`` is each resistance with the sign of its apparent resistivity. Where some
    repeats of a quadripole are positive and others negative, a negative one that agrees with
    the positive ones once its sign is turned is reversed. The sign decides and not the count:
    the ground cannot give one quadripole both signs at one magnitude, and a negative apparent
    resistivity is the one a turned connection gives. At Nudengiin Khar's Line-5 (A 500 m,
    M 600 m) four of six repeats are the reversed ones, each against the other channels of its
    own record, so a count would have kept them and set the two sound readings aside.
    """

    turned = np.zeros(len(apparent), dtype=bool)
    for rows in _quadripole_groups(keys, used):
        own = apparent[rows]
        if len(rows) < REPEATS_TO_JUDGE or not (own > 0).any() or not (own < 0).any():
            continue
        centre, _robust, limit = _repeat_limit(own[own > 0], model[rows])
        turned[rows] = (own < 0) & (np.abs(own + centre) <= limit)
    return turned


def _judge(values, used, keys, model) -> tuple[np.ndarray, np.ndarray]:
    """Each used reading's spread among its quadripole's readings, and which are outliers.

    Three or more repeats are judged against their median (``_repeat_limit``): one further from
    it than the limit is an outlier, and the others take the robust spread. Two repeats keep
    their standard deviation, since neither can be told from the other.
    """

    spread = np.full(len(values), np.nan)
    outlier = np.zeros(len(values), dtype=bool)
    for rows in _quadripole_groups(keys, used):
        own = values[rows]
        if len(rows) < 2:
            continue
        if len(rows) < REPEATS_TO_JUDGE:
            spread[rows] = np.std(own, ddof=1)
            continue
        centre, robust, limit = _repeat_limit(own, model[rows])
        outlier[rows] = np.abs(own - centre) > limit
        spread[rows] = robust
    spread[outlier] = np.nan
    return spread, outlier


def chargeability_floors(values, used, keys, lines, settings):
    """Each reading's chargeability noise floor in mV/V, its basis (one of the ``FLOOR_*`` bases) and
    the number of repeat pairs of its line.

    A repeat pair is two successive ``used`` readings of one quadripole. Their difference has
    the variance of two readings, so the robust standard deviation of one reading is
    ``ROBUST_SIGMA`` times the median absolute difference over the square root of two. A line
    with at least ``FLOOR_REPEAT_PAIRS`` pairs takes it as its floor where it is below the
    standard's floor (``ip_noise_floor_mv_v``), which is several times the repeatability of a
    quiet line. Every other line keeps the standard's floor.
    """

    standard = float(settings.ip_noise_floor_mv_v)
    floor = np.full(len(values), standard)
    basis = np.full(len(values), FLOOR_STANDARD, dtype=object)
    pairs = np.zeros(len(values), dtype=int)
    differences: dict[str, list[float]] = {}
    for rows in _quadripole_groups(keys, used):
        differences.setdefault(lines[rows[0]], []).extend(np.abs(np.diff(values[rows])).tolist())
    for line, found in differences.items():
        own = lines == line
        pairs[own] = len(found)
        if len(found) < FLOOR_REPEAT_PAIRS:
            continue
        robust = ROBUST_SIGMA * float(np.median(found)) / np.sqrt(2.0)
        if robust >= standard:
            basis[own] = FLOOR_STANDARD_CAP
        elif robust > 0:
            floor[own], basis[own] = robust, FLOOR_FROM_REPEATS
        else:
            basis[own] = FLOOR_STANDARD_IDENTICAL
    return floor, basis, pairs


def judge_repeats(frame, settings, *, line_id=None) -> RepeatJudgement:
    """Judge each reading against the other readings of its quadripole on its line.

    Among the readings in the DC fit (``use_dc``), those taken with a reversed connection are
    found first (``_reversed_polarity``) and the resistances of the rest are judged against
    their median (``_judge``). A reversed reading and a resistance outlier leave the DC fit and,
    with their resistance, the IP fit. The chargeabilities of the readings left in the IP fit
    (``use_ip``) are then judged the same way against the error model on the line's own floor
    (``chargeability_floors``), and an outlier leaves the IP fit only. A frame without a
    ``line_id`` column is one line, ``line_id``.
    """

    from .geometry import geometric_factor
    from .repeats import quadripoles

    lines = _lines(frame, line_id)
    keys = np.asarray(
        [str((line, *position)) for line, position in zip(lines, quadripoles(frame), strict=True)],
        dtype=object,
    )
    use_dc = frame["use_dc"].to_numpy(bool)
    resistance = frame["r_ohm"].to_numpy(float)
    dc_model, _floor = _dc_error_model(np.where(use_dc, resistance, np.nan), lines, settings)
    # An array's geometric factor can be negative, and its sound resistances are then negative
    # too, so a reading's sign is read on its apparent resistivity.
    factor_sign = np.where(geometric_factor(frame) < 0, -1.0, 1.0)
    reversed_polarity = _reversed_polarity(resistance * factor_sign, use_dc, keys, dc_model)
    dc_spread, dc_outlier = _judge(resistance, use_dc & ~reversed_polarity, keys, dc_model)

    aside = reversed_polarity | dc_outlier
    use_ip = frame["use_ip"].to_numpy(bool) & ~aside
    chargeability = frame["m_mv_v"].to_numpy(float)
    floor, basis, pairs = chargeability_floors(chargeability, use_ip, keys, lines, settings)
    ip_model = 1000.0 * _ip_error_model(
        frame.assign(**{IP_NOISE_FLOOR: floor}), chargeability / 1000.0, settings
    )
    ip_spread, ip_outlier = _judge(chargeability, use_ip, keys, ip_model)
    return RepeatJudgement(
        dc_spread=dc_spread,
        ip_spread=ip_spread,
        polarity_reversed=reversed_polarity,
        resistance_outlier=dc_outlier,
        chargeability_outlier=ip_outlier,
        floor_mv_v=floor,
        floor_basis=basis,
        repeat_pairs=pairs,
    )


def full_scale_chargeability(frame) -> np.ndarray:
    """Readings their receiver's reader marked at a limit of its range (``FULL_SCALE_FIELD``),
    an overload the flag can miss. The limits are a receiver's own, so only a reader that knows
    them marks any: a line read from another receiver, or several lines of which only some are
    IRIS lines, keeps every reading it did not mark."""

    if FULL_SCALE_FIELD not in frame:
        return np.zeros(len(frame), bool)
    return frame[FULL_SCALE_FIELD].fillna(False).to_numpy(bool)


def declared_exclusions(frame, settings, line_id=None):
    """Readings whose current injection is excluded by declaration, and each one's reason.

    A reading belongs to the line in its ``line_id`` column, or to ``line_id`` when the frame
    holds one line. Its injection is matched by the chainage of current electrode A, and where
    the declaration names potential electrodes, the reading by the chainage of M as well.
    """

    excluded = np.zeros(len(frame), bool)
    reasons = np.full(len(frame), "", dtype=object)
    if not settings.excluded_injections:
        return excluded, reasons
    lines = _lines(frame, line_id)
    current = frame["x_a"].to_numpy(float)
    for declaration in settings.excluded_injections:
        own = lines == declaration.line
        if not own.any():
            continue
        for position in declaration.current_electrodes_m:
            matched = own & np.isclose(current, position, rtol=0.0, atol=0.01)
            if not matched.any():
                raise ValueError(
                    f"{declaration.line}: no reading has its current electrode at "
                    f"{position:g} m, so the declared exclusion does not describe this line"
                )
            if declaration.potential_electrodes_m is not None:
                matched = _at_potential_electrodes(frame, matched, declaration, position)
            excluded |= matched
            reasons[matched] = declaration.reason
    return excluded, reasons


def _at_potential_electrodes(frame, injection, declaration, position) -> np.ndarray:
    """The readings of ``injection`` whose potential electrode M is one ``declaration`` names;
    each named M must hold one, as each named A must."""

    potential = frame["x_m"].to_numpy(float)
    chosen = np.zeros(len(frame), bool)
    for receiver in declaration.potential_electrodes_m:
        matched = injection & np.isclose(potential, receiver, rtol=0.0, atol=0.01)
        if not matched.any():
            raise ValueError(
                f"{declaration.line}: no reading of the injection at A = {position:g} m has its "
                f"potential electrode at {receiver:g} m, so the declared exclusion does not "
                "describe this line"
            )
        chosen |= matched
    return chosen


def assess_readings(readings, settings, *, line_id=None):
    """Record QC decisions for every datum; decay-shape warnings increase IP uncertainty.

    ``line_id`` names the line of a frame without a ``line_id`` column, for the declared
    exclusions (`InversionSettings.excluded_injections`) and the repeats, which are matched
    within their own line (``judge_repeats``, where ``repeat_uncertainty`` is set).
    """
    frame = readings.copy().reset_index(drop=True)
    valid_dc = np.isfinite(frame["r_ohm"].to_numpy(float))
    if "iab_ma" in frame:
        current = frame["iab_ma"].to_numpy(float)
        valid_dc &= np.isfinite(current) & (np.abs(current) > 0)
    overload = (
        frame["overload"].fillna(False).to_numpy(bool)
        if "overload" in frame
        else np.zeros(len(frame), bool)
    )
    # The primary voltage of a reading whose decay hit a limit was taken in the same
    # overloaded cycle, so its resistance is excluded with its chargeability.
    full_scale = full_scale_chargeability(frame) & ~overload
    valid_dc &= ~overload & ~full_scale
    mapped = any(f"e_{end}" in frame for end in "abmn")
    coordinates = ("e_{}", "n_{}", "z_{}_terrain") if mapped else ("x_{}", "y_{}", "z_{}")
    if mapped and any(
        template.format(end) not in frame for end in "abmn" for template in coordinates
    ):
        raise ValueError("Incomplete mapped electrode coordinates")
    for end in "abmn":
        remote = (
            frame[f"remote_{end}"].to_numpy(bool) if end in "bn" else np.zeros(len(frame), bool)
        )
        for template in coordinates:
            column = template.format(end)
            if column in frame:
                valid_dc &= remote | np.isfinite(frame[column].to_numpy(float))
    # Distinct chainages can map to identical surveyed positions. Use the forward
    # problem's geometry: collocated pairs are singular or define a zero-length dipole.
    coincident = np.zeros(len(frame), bool)
    for first, second in combinations("abmn", 2):
        remote = np.zeros(len(frame), bool)
        for end in (first, second):
            if end in "bn":
                remote |= frame[f"remote_{end}"].to_numpy(bool)
        distance2 = sum(
            (
                frame[template.format(first)].to_numpy(float)
                - frame[template.format(second)].to_numpy(float)
            )
            ** 2
            for template in coordinates
            if template.format(first) in frame and template.format(second) in frame
        )
        coincident |= ~remote & (distance2 <= 1e-12)
    valid_dc &= ~coincident
    low_voltage = np.zeros(len(frame), bool)
    if "vp_mv" in frame:
        voltage = np.abs(frame["vp_mv"].to_numpy(float))
        low_voltage = np.isfinite(voltage) & (voltage <= settings.minimum_primary_voltage_mv)
        # The resistance is this voltage over the current, so a voltage too small to trust
        # removes the resistance with the chargeability. Sant ST-L1's eight readings below 1 mV
        # give 0.006 to 2.6 ohm m on a line that reads about 200 ohm m elsewhere.
        valid_dc &= np.isfinite(voltage) & ~low_voltage
    declared, declared_reasons = declared_exclusions(frame, settings, line_id)
    valid_dc &= ~declared
    valid_ip = valid_dc & np.isfinite(frame["m_mv_v"].to_numpy(float))
    frame["use_dc"], frame["use_ip"] = valid_dc, valid_ip
    frame["qc_reason"] = np.where(
        ~valid_dc,
        "invalid_dc_or_geometry",
        np.where(~valid_ip, "invalid_chargeability", ""),
    )
    frame.loc[low_voltage, "qc_reason"] = "primary_voltage_below_minimum"
    frame.loc[overload, "qc_reason"] = "receiver_overload"
    frame.loc[full_scale, "qc_reason"] = "chargeability_full_scale"
    frame.loc[coincident, "qc_reason"] = "coincident_electrodes"
    frame.loc[declared, "qc_reason"] = "declared_exclusion"
    frame["declared_exclusion_reason"] = declared_reasons
    frame["decay_assessed"] = False
    frame["decay_warning"] = False
    try:
        decay = decay_diagnostics(frame)
    except ValueError:
        decay = None
    if decay is not None and len(decay):
        assessed = (decay["windows"].to_numpy() >= 2) & np.isfinite(decay["early"].to_numpy())
        if "windows_ms" in frame:
            # An IRIS reading states the length of each window, and one with fewer than two
            # windows of any length has no decay to judge. A GDP-32 reading states no lengths,
            # so its curve stands as it was read.
            timed = decay["source"].to_numpy() == "window_m_mv_v"
            measured = [sum(v > 0 for v in _windows(w)) >= 2 for w in frame["windows_ms"]]
            assessed &= ~timed | np.asarray(measured)
        frame["decay_assessed"] = assessed
        frame["decay_warning"] = assessed & ~decay["physical"].to_numpy(bool)
        frame["decay_monotone_fraction"] = decay["monotone_fraction"].to_numpy(float)
    frame["ip_error_factor"] = np.where(
        frame["decay_warning"], settings.decay_warning_error_factor, 1.0
    )
    if settings.repeat_uncertainty:
        repeats = judge_repeats(frame, settings, line_id=line_id)
        aside = repeats.polarity_reversed | repeats.resistance_outlier
        frame["use_dc"] &= ~aside
        frame["use_ip"] &= ~(aside | repeats.chargeability_outlier)
        frame.loc[repeats.chargeability_outlier, "qc_reason"] = CHARGEABILITY_OUTLIER
        frame.loc[repeats.resistance_outlier, "qc_reason"] = RESISTANCE_OUTLIER
        frame.loc[repeats.polarity_reversed, "qc_reason"] = POLARITY_REVERSED
        frame[REPEAT_SPREAD_DC], frame[REPEAT_SPREAD_IP] = repeats.dc_spread, repeats.ip_spread
        frame[IP_NOISE_FLOOR] = repeats.floor_mv_v
        frame[IP_NOISE_FLOOR_BASIS] = repeats.floor_basis
        frame[IP_REPEAT_PAIRS] = repeats.repeat_pairs
    frame.loc[frame["decay_warning"] & frame["use_ip"], "qc_reason"] = (
        "decay_shape_warning_downweighted"
    )
    return frame


def _window_closure_summary(frame) -> dict:
    """How the readings' stored totals compare with the mean of their stored windows
    (``iris_binary.window_closure``), naming each reading that does not close; nothing where
    the reader made no such comparison."""

    from .iris_binary import WINDOW_CLOSURE_FIELDS, WINDOW_CLOSURE_TOLERANCE_MV_V

    mean_field, difference_field, disposition_field = WINDOW_CLOSURE_FIELDS
    if disposition_field not in frame:
        return {}
    disposition = frame[disposition_field].astype(str)
    compared = frame[disposition_field].notna()
    open_rows = frame[compared & (disposition != "closes")]
    return {
        "chargeability_window_closure": {
            "tolerance_mv_v": WINDOW_CLOSURE_TOLERANCE_MV_V,
            "readings": {
                str(key): int(count)
                for key, count in sorted(disposition[compared].value_counts().items())
            },
            "not_closing": [
                {
                    "line": str(row.get("line_id")) if "line_id" in frame else None,
                    "reading": int(row["reading"]) if "reading" in frame else None,
                    "recorded_mv_v": float(row["m_mv_v"]),
                    "window_mean_mv_v": float(row[mean_field]),
                    "difference_mv_v": float(row[difference_field]),
                    "disposition": str(row[disposition_field]),
                    "used_in_ip_fit": bool(row["use_ip"]),
                    "qc_reason": str(row["qc_reason"]),
                }
                for row in open_rows.to_dict("records")
            ],
            "use": (
                "Diagnostic only: the stored total stays each reading's chargeability; why a "
                "total and its windows disagree is not known from the file."
            ),
        }
    }


def qc_summary(frame):
    reasons = frame["qc_reason"].astype(str)
    declared = []
    if "declared_exclusion_reason" in frame:
        excluded = frame[reasons == "declared_exclusion"]
        injections = frame.assign(_line=_lines(frame)).groupby(["_line", "x_a"]).size()
        for reason, group in excluded.groupby("declared_exclusion_reason", sort=False):
            item = {
                "lines": (
                    sorted(group["line_id"].astype(str).unique()) if "line_id" in group else []
                ),
                "current_electrodes_m": sorted(float(x) for x in group["x_a"].unique()),
                "readings": len(group),
                "reason": str(reason),
            }
            # A declaration that names potential electrodes sets aside only some readings of
            # its injections; naming them keeps the summary from reading as whole injections.
            aside = group.assign(_line=_lines(group)).groupby(["_line", "x_a"]).size()
            if (aside != injections.loc[aside.index]).any():
                item["potential_electrodes_m"] = sorted(float(x) for x in group["x_m"].unique())
            declared.append(item)
    repeats = {}
    for column, used, unit in (
        (REPEAT_SPREAD_DC, "use_dc", "ohm"),
        (REPEAT_SPREAD_IP, "use_ip", "mV/V"),
    ):
        if column in frame:
            spread = frame.loc[frame[used].astype(bool), column].to_numpy(float)
            spread = spread[np.isfinite(spread)]
            repeats[column] = {
                "readings_with_repeats": int(spread.size),
                "unit": unit,
                "p50": float(np.median(spread)) if spread.size else None,
                "p95": float(np.percentile(spread, 95)) if spread.size else None,
            }
    floors = []
    if IP_NOISE_FLOOR in frame:
        lines = _lines(frame)
        for line in dict.fromkeys(lines):
            first = frame[lines == line].iloc[0]
            floors.append(
                {
                    "line": str(line) if "line_id" in frame else None,
                    "floor_mv_v": float(first[IP_NOISE_FLOOR]),
                    "basis": str(first[IP_NOISE_FLOOR_BASIS]),
                    "repeat_pairs": int(first[IP_REPEAT_PAIRS]),
                }
            )
    return {
        **({"repeat_spreads": repeats} if repeats else {}),
        **({"chargeability_noise_floor": floors} if floors else {}),
        **_window_closure_summary(frame),
        "input_readings": len(frame),
        "dc_used": int(frame["use_dc"].sum()),
        "ip_used": int(frame["use_ip"].sum()),
        "decays_assessed": int(frame["decay_assessed"].sum()),
        "decay_warnings": int(frame["decay_warning"].sum()),
        "readings_by_reason": {
            str(reason): int(count)
            for reason, count in sorted(reasons[reasons != ""].value_counts().items())
        },
        "declared_exclusions": declared,
        "policy": (
            "Invalid numerical data/geometry, primary voltages at or below the minimum, receiver "
            "overload, chargeability at either limit of an IRIS receiver's "
            f"{CHARGEABILITY_LIMITS_MV_V[0]} to {CHARGEABILITY_LIMITS_MV_V[1]} mV/V range and "
            "injections excluded by declaration, with their stated reason, are excluded; decay "
            "warnings retained with increased IP uncertainty; negative values alone are not "
            "rejected."
            + (
                " Among three or more repeats of a quadripole, a reading with a negative "
                "apparent resistivity at the magnitude of the positive ones is excluded as a "
                "reversed polarity, and a reading further from the repeats' median than "
                f"{REPEAT_OUTLIER_SPREADS:g} times the larger of their robust spread and the "
                "error model's uncertainty as an outlier: a resistance with its chargeability, "
                "a chargeability from the IP fit alone."
                if repeats
                else ""
            )
        ),
    }
