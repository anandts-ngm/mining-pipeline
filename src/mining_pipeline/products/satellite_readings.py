"""What each product of a satellite run measures, and what it does not, in words already declared.

A product's sheet says how the run made it (its formula or bands, their wavelengths and the
support of its pixels, from its spectral declaration) and what it is read for. Where the
mineral-system library (``config/methodology/mineral_systems.json``) reads the product as an
indicator, the sheet quotes that indicator's basis, the absorption feature it is built to measure
with that feature's basis, and every other feature its formula rises on; where the library names
the product in its dry-vegetation screen or its ASTER crosstalk rule, it quotes those rules; and
it repeats the limitations the run recorded with the product. A product the library does not read
says so, with the library's reason where it gives one. A product's title says what it measures
in plain words (:func:`title`). No claim is written here that the library or the run does not
already make, so the publications behind the words are the library's references.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

__all__ = [
    "indicator_of",
    "measure",
    "not_read",
    "reading",
    "recorded",
    "sentences",
    "title",
    "wavelengths",
]

#: Sensors whose shortwave infrared does not sample the cellulose absorption at 2.10 um, so a
#: SWIR product of theirs carries the library's ``dry_vegetation.unscreened`` statement.
UNSCREENED_SENSORS = ("SENTINEL2", "ASTER")


def indicator_of(name: str, library) -> tuple[str, Any, Any] | None:
    """The library group and indicator that read the product ``name``, as (group key, group,
    indicator), the first the library lists; ``None`` where no indicator reads it."""

    for key, group in library.groups.items():
        for indicator in group.indicators:
            if indicator.source == "satellite" and indicator.product == name:
                return key, group, indicator
    return None


def not_read(name: str, library) -> Any:
    """The library group that names the product ``name`` among the products it does not read,
    with its reason (``Group.unmapped``); ``None`` where none does."""

    return next((group for group in library.groups.values() if name in group.not_read), None)


#: A band ratio as the run describes it: ``B11/B08``.
_RATIO = re.compile(r"^B\w+/B\w+$")


def measure(product) -> str:
    """What a product measures in plain words: ``Absorption depth at 2.20 um`` for a continuum
    band depth, at its centre band's wavelength, ``Band ratio B11/B08`` for a ratio of two
    bands, else its name with its words apart."""

    spectral = product.spectral
    bands = product.formula_bands
    shown = [text for text in product.descriptions if text]
    if (
        spectral.formula
        and spectral.formula.startswith("1 - R_center")
        and len(bands) == 3
        and bands[1].wavelength_center_um is not None
    ):
        return f"Absorption depth at {bands[1].wavelength_center_um:.2f} um"
    if len(shown) == 1 and _RATIO.match(shown[0]):
        return f"Band ratio {shown[0]}"
    return product.name.replace("_", " ")


def title(product, library) -> str:
    """A product's page title: what it measures (:func:`measure`) and the mineral group the
    library reads it for, its dry-vegetation screen, or that the library does not read it."""

    found = indicator_of(product.name, library)
    if found is not None:
        return f"{measure(product)} ({_head(found[1].label)})"
    if product.name == library.dry_vegetation.product:
        return f"{measure(product)} (dry-vegetation screen)"
    if not_read(product.name, library) is not None:
        return f"{measure(product)} (not read by the mineral-system mapping)"
    return measure(product)


def _head(label: str) -> str:
    """A group's label before its qualifications: ``White mica, sericite, illite``."""

    return label.split(" (")[0].split(":")[0].strip()


def wavelengths(bands: Sequence[Any]) -> str:
    """The bands as the contract declares them: ``B11 1.553-1.670 um`` for a band known by its
    range, ``2.197 um`` for one known by its centre, each with its native pixel."""

    parts = []
    for band in bands:
        if band.wavelength_range_um is not None:
            low, high = band.wavelength_range_um
            where = f"{low:.3f}-{high:.3f} um"
        elif band.wavelength_center_um is not None:
            where = f"{band.wavelength_center_um:.3f} um"
        else:
            where = ""
        support = f", {band.native_resolution_m:g} m" if band.native_resolution_m else ""
        parts.append(f"{band.band_id} {where}{support}".replace("  ", " ").strip())
    return "; ".join(parts)


def _how_made(product, *, bands: bool = True) -> str:
    spectral = product.spectral
    shown = [text for text in product.descriptions if text]
    if spectral.formula:
        made = f"Made as {spectral.formula}"
    elif shown and product.quantity not in {"quality_flags", "mineral_identification"}:
        made = f"Made as {', '.join(shown)}"
    else:
        made = spectral.method
    listed = wavelengths(product.formula_bands) if bands else ""
    source = f", from {listed}" if listed else ""
    support = f"; pixels of {product.native_m:.3g} m" if product.native_m else ""
    return f"{made.rstrip('.')}{source}{support}."


def _first_sentence(text: str) -> str:
    head, _, _ = text.partition(". ")
    return head if head.endswith(".") else f"{head}."


def _uses_swir(product) -> bool:
    return any(band.region == "SWIR" for band in product.formula_bands)


def reading(product, library, *, bands: bool = True) -> list[str]:
    """The notes of a product's sheet: how it was made (with the bands it reads, unless the sheet
    lists them panel by panel), what the library reads it for and what it does not measure, and
    the run's own limitations."""

    notes = [_how_made(product, bands=bands)]
    found = indicator_of(product.name, library)
    dry = library.dry_vegetation
    if found is not None:
        _, group, indicator = found
        feature = library.features[indicator.feature]
        notes.append(
            f"Read by the mineral-system library {library.version} for {group.label}: "
            f"{indicator.basis.rstrip('.')}."
        )
        notes.append(f"It is built to measure {feature.label}: {feature.basis}")
        if indicator.also_responds_to:
            notes.append(
                "Its formula also rises on "
                + "; ".join(library.features[name].label for name in indicator.also_responds_to)
                + ", so a response there is not this feature alone."
            )
    elif product.quantity == "surface_emissivity":
        indices = [
            f"{group.label}: {indicator.basis.rstrip('.')}"
            for group in library.groups.values()
            for indicator in group.indicators
            if indicator.emissivity_index is not None
        ]
        notes.append(
            f"The mineral-system library {library.version} reads ASTER-band emissivity through "
            "indices of several bands, not one band alone: " + "; ".join(indices) + "."
        )
    elif product.name == dry.product:
        notes.append(
            f"The mineral-system library {library.version} reads it as its dry-vegetation "
            "screen, not as an indicator of a mineral group."
        )
    elif (unread := not_read(product.name, library)) is not None:
        notes.append(
            f"The mineral-system library {library.version} does not read {product.name} for "
            f"{unread.label}: {unread.unmapped}"
        )
    else:
        notes.append(
            f"The mineral-system library {library.version} declares no indicator read from "
            f"{product.name}, so the mineral-system mapping does not read it."
        )
    if product.name == dry.product:
        notes.append(f"Dry vegetation screen: {dry.basis}")
    elif product.name in dry.masks:
        notes.append(
            f"Dry vegetation: {_first_sentence(dry.basis)} The mineral-system mapping reads this "
            f"depth only where the same scene's {dry.product} stays within its floor; this sheet "
            "draws it as the run delivered it, unscreened."
        )
    if product.sensor in UNSCREENED_SENSORS and _uses_swir(product):
        notes.append(dry.unscreened)
    if product.name in library.crosstalk.products:
        notes.append(f"ASTER SWIR crosstalk: {library.crosstalk.basis}")
    notes += recorded(product)
    return notes


def sentences(items: Sequence[str]) -> str:
    """Statements joined as sentences, each closed by a full stop."""

    return " ".join(item if item.rstrip().endswith(".") else f"{item.rstrip()}." for item in items)


def recorded(product) -> list[str]:
    """The limitations the run recorded with the product, as one note; none where it recorded
    none."""

    limitations = product.spectral.limitations
    return [f"Recorded by the run: {sentences(limitations)}"] if limitations else []
