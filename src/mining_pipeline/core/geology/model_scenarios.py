"""The alternatives to a geological model's base assumptions (``geological_model``): either
one assumption varied at a time, each named so its effect can be read (``assumption_scenarios``),
or a Latin-hypercube sample of complete assumption sets that drill logs reweight afterwards
(``joint_scenarios``)."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from mining_pipeline.core.geology import chronostratigraphy

if TYPE_CHECKING:
    from mining_pipeline.core.geology.geological_model import ModelSettings

__all__ = ["Scenario", "assumption_scenarios", "joint_scenarios"]


@dataclass(frozen=True)
class Scenario:
    """One alternative to the base assumptions, varied alone so its effect can be named."""

    id: str
    assumption: str
    settings: ModelSettings
    #: Bedrock unit codes, youngest first, when the stack order is the assumption varied.
    order: tuple[str, ...] | None = None
    #: Every mapped contact moved within its positional uncertainty.
    jitter: bool = False
    #: Only the reach or the cover changes, so GemPy's fields from the base run are reused.
    reuse_fields: bool = False
    #: Seed of this scenario's contact jitter; jointly sampled scenarios each get their own.
    jitter_seed: int | None = None
    #: The sampled value of every assumption, recorded with the model.
    parameters: tuple[tuple[str, float | str], ...] = ()


def joint_scenarios(bedrock_units, settings: ModelSettings) -> tuple[Scenario, ...]:
    """A Latin-hypercube sample of complete assumption sets.

    Each scenario draws, together: the intrusive contact dip (uniform over its range), the
    unconformity attitude (one of the base and alternative attitudes, equally likely), the
    reach and cover factors (log-uniform), the order of each neighbouring pair of units whose
    ages overlap (swapped with the stated probability), whether the sheet candidates are sheets
    (with the stated probability; dip uniform over its range, dip direction uniform), and an
    independent jitter of every mapped contact. These are the priors; drill logs reweight the
    sample afterwards.
    """

    count = int(settings.scenario_samples)
    if count < 1:
        raise ValueError("joint scenario sampling needs at least one sample")
    rng = np.random.default_rng(settings.scenario_seed)

    def stratified(low: float, high: float, log: bool = False) -> np.ndarray:
        u = (rng.permutation(count) + rng.random(count)) / count
        if log:
            return np.exp(np.log(low) + u * (np.log(high) - np.log(low)))
        return low + u * (high - low)

    dips = stratified(*settings.scenario_intrusive_dip_range_deg)
    reach = stratified(*settings.scenario_reach_factor_range, log=True)
    cover = stratified(*settings.scenario_cover_factor_range, log=True)
    attitudes = [
        (settings.unconformity_dip_deg, settings.unconformity_dip_azimuth_deg),
        *settings.scenario_unconformities,
    ]
    attitude_index = rng.permutation(np.arange(count) % len(attitudes))
    sheets = tuple(
        unit.code for unit in bedrock_units[:-1] if unit.code in settings.sheet_candidates
    )
    as_sheet = np.zeros(count, dtype=bool)
    sheet_dips = np.full(count, settings.sheet_dip_deg)
    sheet_azimuths = np.full(count, settings.sheet_dip_azimuth_deg)
    # Drawn only when there is a candidate, so a stack without one samples as it always did.
    if sheets:
        as_sheet = rng.permutation(
            np.arange(count) < round(settings.scenario_sheet_probability * count)
        )
        sheet_dips = stratified(*settings.scenario_sheet_dip_range_deg)
        sheet_azimuths = stratified(0.0, 360.0)
    codes = [unit.code for unit in bedrock_units]
    swappable = [
        index
        for index in range(len(bedrock_units) - 1)
        if chronostratigraphy.intervals_overlap(
            bedrock_units[index].age_interval_ma, bedrock_units[index + 1].age_interval_ma
        )
    ][: settings.max_order_scenarios]
    out = []
    for number in range(count):
        order = codes.copy()
        swapped = []
        previous = -2
        for index in swappable:
            # Pairs sharing a unit are not both swapped: that would carry one unit two places,
            # an order no single overlapping-age pair justifies.
            if index == previous + 1:
                continue
            if rng.random() < settings.scenario_order_swap_probability:
                order[index], order[index + 1] = order[index + 1], order[index]
                swapped.append(f"{codes[index + 1]}>{codes[index]}")
                previous = index
        dip_u, azimuth_u = attitudes[int(attitude_index[number])]
        sheet_units = sheets if sheets and as_sheet[number] else ()
        scenario_settings = dataclasses.replace(
            settings,
            intrusive_dip_deg=float(dips[number]),
            unconformity_dip_deg=float(dip_u),
            unconformity_dip_azimuth_deg=float(azimuth_u),
            reach_factor=settings.reach_factor * float(reach[number]),
            cover_thickness_m=settings.cover_thickness_m * float(cover[number]),
            sheet_units=sheet_units,
            sheet_dip_deg=float(sheet_dips[number]),
            sheet_dip_azimuth_deg=float(sheet_azimuths[number]),
        )
        parameters = (
            ("intrusive_dip_deg", round(float(dips[number]), 3)),
            ("unconformity_dip_deg", float(dip_u)),
            ("unconformity_dip_azimuth_deg", float(azimuth_u)),
            ("reach_factor", round(float(reach[number]), 4)),
            ("cover_factor", round(float(cover[number]), 4)),
            ("order_swaps", ",".join(swapped) or "none"),
        )
        if sheets:
            parameters += (
                ("sheet_units", ",".join(sheet_units) or "none"),
                ("sheet_dip_deg", round(float(sheet_dips[number]), 3) if sheet_units else 0.0),
                (
                    "sheet_dip_azimuth_deg",
                    round(float(sheet_azimuths[number]), 3) if sheet_units else 0.0,
                ),
            )
        out.append(
            Scenario(
                f"joint {number + 1:03d}",
                "; ".join(f"{name} {value}" for name, value in parameters),
                scenario_settings,
                order=tuple(order) if swapped else None,
                jitter=settings.contact_position_sd_m > 0,
                jitter_seed=int(rng.integers(0, 2**31 - 1)),
                parameters=parameters,
            )
        )
    return tuple(out)


def assumption_scenarios(bedrock_units, settings: ModelSettings) -> tuple[Scenario, ...]:
    """The geologist-bounded alternatives for this stack: dips, order, contact position, reach,
    cover. A choice the stack does not make (no intrusion, no stratified surface, no pair of units
    whose order the ages leave open) produces no scenario."""

    replace = dataclasses.replace
    surfaced = bedrock_units[:-1]
    out: list[Scenario] = []
    if any(unit.kind == "intrusive" for unit in surfaced):
        for dip in settings.scenario_intrusive_dips_deg:
            if dip != settings.intrusive_dip_deg:
                out.append(
                    Scenario(
                        f"intrusive dip {dip:g}",
                        f"intrusive contacts dip {dip:g} deg outward, not {settings.intrusive_dip_deg:g}",
                        replace(settings, intrusive_dip_deg=dip),
                    )
                )
    if any(unit.kind != "intrusive" for unit in surfaced):
        for dip, azimuth in settings.scenario_unconformities:
            if (dip, azimuth) != (
                settings.unconformity_dip_deg,
                settings.unconformity_dip_azimuth_deg,
            ):
                out.append(
                    Scenario(
                        f"unconformity {dip:g} to {azimuth:g}",
                        f"unconformities dip {dip:g} deg towards {azimuth:g} deg, not "
                        f"{settings.unconformity_dip_deg:g} towards {settings.unconformity_dip_azimuth_deg:g}",
                        replace(
                            settings, unconformity_dip_deg=dip, unconformity_dip_azimuth_deg=azimuth
                        ),
                    )
                )
    codes = [unit.code for unit in bedrock_units]
    swaps = 0
    for index in range(len(bedrock_units) - 1):
        younger, older = bedrock_units[index], bedrock_units[index + 1]
        if swaps >= settings.max_order_scenarios:
            break
        if chronostratigraphy.intervals_overlap(younger.age_interval_ma, older.age_interval_ma):
            order = codes.copy()
            order[index], order[index + 1] = order[index + 1], order[index]
            out.append(
                Scenario(
                    f"{older.key} above {younger.key}",
                    f"{older.code} younger than {younger.code}: their ages overlap or one is unknown",
                    settings,
                    order=tuple(order),
                )
            )
            swaps += 1
    if settings.contact_position_sd_m > 0:
        out.append(
            Scenario(
                "contacts moved",
                f"every mapped contact moved by its positional uncertainty "
                f"(standard deviation {settings.contact_position_sd_m:g} m)",
                settings,
                jitter=True,
            )
        )
    for factor in settings.scenario_reach_factors:
        if factor != 1.0:
            out.append(
                Scenario(
                    f"reach x{factor:g}",
                    f"each unit modelled to {factor:g} times its reach from its own outcrop",
                    replace(settings, reach_factor=settings.reach_factor * factor),
                    reuse_fields=True,
                )
            )
    for factor in settings.scenario_cover_factors:
        if factor != 1.0:
            out.append(
                Scenario(
                    f"cover x{factor:g}",
                    f"assumed cover thickness {settings.cover_thickness_m * factor:g} m, not "
                    f"{settings.cover_thickness_m:g}",
                    replace(settings, cover_thickness_m=settings.cover_thickness_m * factor),
                    reuse_fields=True,
                )
            )
    return tuple(out)
