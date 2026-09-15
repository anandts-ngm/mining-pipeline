"""Assemble a licence delivery from the work that is already sealed.

The product writer takes plain data and a path, which is what keeps it reusable by the next
licence worked this way; this module's job is to turn a licence's configuration into that
plain data - one ``AreaContribution`` per area, with every folder resolved and checked.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mining_pipeline.products.licence_view import (
    AreaContribution,
    LicenceView,
    build_licence_view,
)

__all__ = ["AreaSources", "LicenceViewPlan", "assemble_licence_view", "plan_licence_view"]

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AreaSources:
    """Where one area's contributions were resolved to, before anything is copied."""

    slug: str
    name: str
    raw_root: Path | None
    magnetics: Path | None
    geochemistry: Path | None
    delivered: Path | None
    delivered_geophysics: Path | None
    supporting: tuple[tuple[str, Path], ...]
    gaps: tuple[str, ...]

    def missing(self) -> tuple[tuple[str, Path], ...]:
        """Declared folders that do not exist - reported, because the writer would skip them."""

        named = [
            ("magnetics", self.magnetics),
            ("geochemistry", self.geochemistry),
            ("delivered", self.delivered),
            ("delivered_geophysics", self.delivered_geophysics),
            *self.supporting,
        ]
        return tuple(
            (label, path) for label, path in named if path is not None and not path.is_dir()
        )

    def contribution(self) -> AreaContribution:
        return AreaContribution(
            slug=self.slug,
            name=self.name,
            magnetics=self.magnetics,
            geochemistry=self.geochemistry,
            delivered=self.delivered,
            delivered_geophysics=self.delivered_geophysics,
            supporting=self.supporting,
            gaps=self.gaps,
        )


@dataclass(frozen=True)
class LicenceViewPlan:
    areas: tuple[AreaSources, ...]
    licence_magnetics: Path | None
    interpretation: tuple[tuple[str, Path], ...]
    skipped_interpretation: tuple[tuple[str, Path], ...]


def _resolve(base: Path | None, path: Path | None) -> Path | None:
    if path is None:
        return None
    path = Path(path).expanduser()
    if path.is_absolute() or base is None:
        return path
    return base / path


def plan_licence_view(
    *,
    areas: dict[
        str,
        tuple[str, Path | None, Path | None, Path | None, Path | None, dict[str, Path], list[str]],
    ],
    own_campaigns: dict[str, Path],
    licence_magnetics: Path | None,
    interpretation_root: Path,
    interpretation_products: list[tuple[str, str]],
) -> LicenceViewPlan:
    """Resolve every declared source without copying anything.

    ``areas`` maps slug -> ``(name, raw_root, geochemistry_root, delivered, delivered_geophysics,
    supporting, gaps)`` with the relative paths still relative; they are resolved against the
    area's ``raw_root`` here.
    """

    resolved: list[AreaSources] = []
    for slug, (
        name,
        raw_root,
        geochemistry,
        delivered,
        geophysics,
        supporting,
        gaps,
    ) in areas.items():
        resolved.append(
            AreaSources(
                slug=slug,
                name=name,
                raw_root=raw_root,
                magnetics=own_campaigns.get(slug),
                geochemistry=geochemistry
                if geochemistry is not None and geochemistry.is_dir()
                else None,
                delivered=_resolve(raw_root, delivered),
                delivered_geophysics=_resolve(raw_root, geophysics),
                supporting=tuple(
                    (label, _resolve(raw_root, path)) for label, path in supporting.items()
                ),  # ty: ignore[invalid-argument-type]
                gaps=tuple(gaps),
            )
        )
    present: list[tuple[str, Path]] = []
    skipped: list[tuple[str, Path]] = []
    for label, subfolder in interpretation_products:
        folder = interpretation_root / subfolder
        (present if folder.is_dir() else skipped).append((label, folder))
    return LicenceViewPlan(
        areas=tuple(resolved),
        licence_magnetics=licence_magnetics,
        interpretation=tuple(present),
        skipped_interpretation=tuple(skipped),
    )


def assemble_licence_view(
    plan: LicenceViewPlan,
    output_dir: Path,
    *,
    licence_name: str,
    project_code: str,
    generated_at: str | None = None,
) -> LicenceView:
    """Write the delivery folder and its combined report from a resolved plan."""

    for area in plan.areas:
        for label, path in area.missing():
            log.warning("%s %s missing: %s", area.slug, label, path)
    for label, folder in plan.skipped_interpretation:
        log.info("interpretation product %s not built yet, skipped: %s", label, folder)
    return build_licence_view(
        licence_name=licence_name,
        project_code=project_code,
        areas=[area.contribution() for area in plan.areas],
        output_dir=Path(output_dir),
        generated_at=generated_at or datetime.now(UTC).strftime("%Y-%m-%d"),
        licence_magnetics=plan.licence_magnetics,
        licence_interpretation=plan.interpretation,
    )
