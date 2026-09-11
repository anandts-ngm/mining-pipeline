"""One delivery for a licence that was worked as several areas.

Nergui Undur is surveyed as four areas that do not share a dataset. Sant has a soil grid,
a walking magnetic survey and its own laboratory stream; Zuun has airborne magnetics and the
two IP lines and no geochemistry at all; Kheseg Uul has magnetics and samples submitted but
not yet assayed; Urtiin Gol has a contractor's finished geochemistry package. Each is run on
its own terms, and each produces its own folder.

What a reader wants is neither four deliveries nor one average of them: it is the licence
first - what was surveyed, by what, and what it found - and then each area on its own ground,
stated in the same order every time so two areas can be compared line by line. This module
assembles that, and says plainly where an area has nothing rather than leaving a reader to
infer it from a missing heading.

Nothing here interprets: the counts, thresholds and gaps are read from the manifests and
registers the phases and campaigns already sealed.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from mining_pipeline.products.report_docx import (
    Bullets,
    Paragraph,
    Report,
    Section,
    Table,
    write_report,
)

__all__ = [
    "AreaContribution",
    "LicenceView",
    "build_licence_view",
]

#: Folder each area occupies in the delivery, numbered so the order is the reading order.
_AREA_DIRECTORY = "{index:02d}_{slug}"
_LICENCE_DIRECTORY = "00_Licence"
#: The interactive viewers, kept together and kept apart from the reports. A QGIS project and
#: a WebGL scene both need software and a working archive to be worth anything, while the PDFs
#: and the report in 00_Licence stand on their own - so a reader who has only a laptop and a
#: deadline should not have to work out which of seven top-level folders they can open.
_VIEWER_DIRECTORY = "90_Interactive_Viewers"
_GIS_DIRECTORY = f"{_VIEWER_DIRECTORY}/QGIS_Projects"
_SCENE_DIRECTORY = f"{_VIEWER_DIRECTORY}/WebGL_3D_Scenes"
_VIEWER_NOTE = """Interactive viewers - not the deliverable itself
================================================

Everything in this folder needs software to open and, in the case of the QGIS projects, the
working archive the campaign was run from. Nothing here carries a finding that is not also in
the reports.

The deliverable that stands on its own is in 00_Licence:
  - the drill-target reports (PDF), one for the licence and one per area
  - the licence report (DOCX)
  - the magnetic anomaly atlas and the MVI and IP reports (PDF)

Open these viewers to interrogate the data. Read the reports to know what it says.
"""


@dataclass(frozen=True)
class AreaContribution:
    """One area's finished work, as folders that already exist.

    ``magnetics`` and ``geochemistry`` are sealed output folders - a magnetic campaign's
    deliverables and a composed phase view. ``delivered`` is a contractor package carried
    across as received, for an area whose geochemistry was not run through the phases.
    """

    slug: str
    name: str
    magnetics: Path | None = None
    geochemistry: Path | None = None
    delivered: Path | None = None
    #: Geophysics that arrived already interpreted rather than as an acquisition the pipeline
    #: can process - a historical profile reconstructed from a report figure, say. Carried as
    #: received, because re-deriving it would assert an acquisition nobody recovered.
    delivered_geophysics: Path | None = None
    #: Anything else this area contributes, as ``(folder name, source)``. Prior exploration and
    #: decision studies belong to an area without being this round's geochemistry or
    #: geophysics, and naming a slot per kind would need a new field for every licence.
    supporting: tuple[tuple[str, Path], ...] = ()
    #: Stated in the area's section verbatim: what is outstanding and why.
    gaps: tuple[str, ...] = ()


@dataclass(frozen=True)
class LicenceView:
    """Where the delivery landed and what went into it."""

    root: Path
    report: Path
    areas: tuple[str, ...]
    files: int
    bytes: int
    qgis_projects: tuple[Path, ...] = field(default_factory=tuple)
    scenes: tuple[Path, ...] = field(default_factory=tuple)
    #: Source files the platform could not read, by absolute path. A caller with a
    #: long-path-capable copier places these; the report states them either way.
    uncarried: tuple[str, ...] = field(default_factory=tuple)


#: Written into every delivery root. A rebuild replaces a folder only if it finds this, so
#: an output_dir aimed by accident at an archive or a results root is refused rather than
#: recursively deleted before anything has been validated.
_MARKER = ".licence-view"


def _refuse_unsafe_destination(root: Path, sources: Sequence[Path]) -> None:
    """Refuse to build into anything but an empty folder or a previous delivery.

    The first act of building is to remove what is there. That is safe for a folder this
    function wrote and unsafe for everything else, so the two are told apart by a marker
    rather than by hoping the caller passed the right path.
    """

    resolved = root.expanduser().resolve(strict=False)
    for source in sources:
        other = Path(source).expanduser().resolve(strict=False)
        if resolved == other or resolved in other.parents or other in resolved.parents:
            raise ValueError(
                f"delivery root overlaps a source it is being built from: {resolved} ; {other}"
            )
    if not resolved.exists():
        return
    if not resolved.is_dir():
        raise ValueError(f"delivery root is not a directory: {resolved}")
    if any(resolved.iterdir()) and not (resolved / _MARKER).is_file():
        raise ValueError(
            f"delivery root is not empty and was not written by this product: {resolved}. "
            "Remove it deliberately, or build into a new folder."
        )


def _copy_tree(source: Path, destination: Path) -> tuple[int, tuple[str, ...]]:
    """Copy a folder, carrying what the platform can read and naming what it cannot.

    A contractor package nests deeply enough that its own paths pass Windows' 260-character
    limit, and ``shutil.copytree`` aborts the whole tree on the first one. A delivery that
    stops because of a path length is worse than one that states which files it could not
    carry, so the unreadable ones are returned to be reported and placed by a caller that
    has a long-path-capable copier.
    """

    if not source.is_dir():
        return (0, ())
    copied = 0
    unreadable: list[str] = []

    def _unwalkable(error: OSError) -> None:
        # An over-length path fails during traversal, not during the copy, so a walk that
        # materialises its whole tree first defeats the tolerance this function is for.
        unreadable.append(str(getattr(error, "filename", "") or source))

    for directory, _subdirs, names in os.walk(source, onerror=_unwalkable):
        for name in sorted(names):
            item = Path(directory) / name
            try:
                target = destination / item.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                copied += 1
            except OSError:
                unreadable.append(str(item))
    return (copied, tuple(unreadable))


def _area_readme(
    area: AreaContribution, counts: dict[str, int], *, covered_by_licence: bool
) -> str:
    """What this folder holds, and where the rest of the area's work is."""

    lines = [f"{area.name} ({area.slug})", "=" * len(f"{area.name} ({area.slug})"), ""]
    if counts:
        lines.append("Held here:")
        lines.extend(f"  {label}: {count} file(s)" for label, count in sorted(counts.items()))
    else:
        lines.append("Nothing is held in this folder.")
    lines.append("")
    if covered_by_licence:
        lines.append(
            "This area's magnetic lines belong to the licence-wide campaign and are delivered"
        )
        lines.append("once, in 00_Licence, rather than copied into each area they cover.")
        lines.append("")
    if area.gaps:
        lines.append("Outstanding:")
        lines.extend(f"  - {gap}" for gap in area.gaps)
        lines.append("")
    lines.append("The licence report in 00_Licence carries this area's section in full.")
    return "\n".join(lines) + "\n"


def _write_index(path: Path, title: str, targets: Sequence[Path], root: Path, note: str) -> None:
    lines = [title, "=" * len(title), "", note, ""]
    if targets:
        lines.extend(f"  {target.relative_to(root)}" for target in targets)
    else:
        lines.append("  (none)")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _manifest(folder: Path | None) -> dict:
    """The campaign manifest a magnetic deliverables folder carries, if it has one."""

    if folder is None or not folder.is_dir():
        return {}
    for path in sorted(folder.glob("*_Magnetic_Campaign_Manifest_v01.json")):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return {}


def _covered_slugs(manifest: dict) -> frozenset[str]:
    """Which areas a campaign covers, taken from the roots it was actually run over.

    A campaign built from three sub-area folders belongs to the licence, not to whichever
    area happens to be listed first. Saying otherwise would report the other two as having
    no magnetic survey when their lines are in this very campaign.
    """

    return frozenset(
        Path(root).name.casefold() for root in (manifest.get("source_roots") or ()) if root
    )


def _metric(manifest: dict, name: str, default: str = "-") -> str:
    value = (manifest.get("metrics") or {}).get(name)
    if value is None:
        return default
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _lines(manifest: dict) -> str:
    """Production lines where the survey flew, ground lines where it walked."""

    flown = (manifest.get("metrics") or {}).get("production_lines")
    return _metric(manifest, "production_lines" if flown else "ground_lines")


def _observations(manifest: dict) -> str:
    flown = (manifest.get("metrics") or {}).get("production_lines")
    return _metric(manifest, "observations_10hz" if flown else "ground_observations")


def _survey_table(
    areas: Sequence[AreaContribution],
    manifests: dict[str, dict],
    licence_manifest: dict | None = None,
    covered: frozenset[str] = frozenset(),
) -> Table:
    rows = []
    if licence_manifest:
        rows.append(
            (
                f"Licence-wide ({', '.join(sorted(covered))})",
                licence_manifest.get("stage", "-"),
                _lines(licence_manifest),
                _observations(licence_manifest),
                _metric(licence_manifest, "anomaly_picks"),
                _metric(licence_manifest, "anomaly_threshold"),
            )
        )
    for area in areas:
        manifest = manifests.get(area.slug, {})
        if not manifest and area.slug.casefold() in covered:
            rows.append((area.name, "in the licence-wide campaign", "-", "-", "-", "-"))
            continue
        rows.append(
            (
                area.name,
                manifest.get("stage", "-"),
                _lines(manifest),
                _observations(manifest),
                _metric(manifest, "anomaly_picks"),
                _metric(manifest, "anomaly_threshold"),
            )
        )
    return Table(
        header=("Area", "Stage", "Lines", "Observations", "Picks", "Pick threshold (nT)"),
        rows=tuple(rows),
    )


def _licence_section(
    areas: Sequence[AreaContribution],
    manifests: dict[str, dict],
    uncarried: Sequence[str] = (),
    licence_manifest: dict | None = None,
    covered: frozenset[str] = frozenset(),
    interpretation: dict[str, int] | None = None,
) -> Section:
    surveyed = [a.name for a in areas if a.magnetics is not None or a.slug.casefold() in covered]
    assayed = [a.name for a in areas if a.geochemistry is not None or a.delivered is not None]
    blocks: list = [
        Paragraph(
            "The licence is worked as separate areas. Magnetic coverage exists over "
            f"{len(surveyed)} of {len(areas)} ({', '.join(surveyed) or 'none'}); geochemistry "
            f"exists for {len(assayed)} ({', '.join(assayed) or 'none'}). The areas are not "
            "averaged together: a pick threshold set by the loudest ground would bury the "
            "quietest, so each area is picked against its own background and reported on its "
            "own sheet below."
        ),
    ]
    if licence_manifest:
        blocks.append(
            Paragraph(
                "One magnetic campaign spans "
                f"{', '.join(sorted(covered)) or 'several areas'}: "
                f"{_lines(licence_manifest)} production line(s), "
                f"{_observations(licence_manifest)} reading(s), "
                f"{_metric(licence_manifest, 'anomaly_picks')} anomaly pick(s) against a "
                f"{_metric(licence_manifest, 'anomaly_threshold')} nT threshold, and "
                f"{_metric(licence_manifest, 'ip_inverted_lines')} inverted IP line(s). "
                "Its products are in 00_Licence; the areas it covers do not repeat them."
            )
        )
    blocks.append(_survey_table(areas, manifests, licence_manifest, covered))
    if interpretation:
        blocks.append(
            Paragraph(
                "Licence-wide interpretation derived from the sealed area work, in 00_Licence. "
                "These are model-derived estimates over ground the surveys covered, not "
                "measurements of geological boundaries, and each product states the threshold "
                "it was cut at and the band that threshold is worth:"
            )
        )
        blocks.append(
            Bullets(
                items=tuple(
                    f"{label.replace('_', ' ')}: {count} file(s)"
                    for label, count in sorted(interpretation.items())
                )
            )
        )
    gaps = [f"{area.name}: {gap}" for area in areas for gap in area.gaps]
    if uncarried:
        gaps.append(
            f"{len(uncarried)} delivered file(s) exceed the platform path limit and are "
            "placed separately; they are listed in the delivery manifest."
        )
    if gaps:
        blocks.append(Paragraph("Outstanding across the licence:"))
        blocks.append(Bullets(items=tuple(gaps)))
    return Section(heading="The licence", blocks=tuple(blocks), level=1)


def _area_section(
    area: AreaContribution,
    manifest: dict,
    holdings: dict[str, int],
    *,
    covered_by_licence: bool = False,
) -> Section:
    blocks: list = []
    if manifest:
        blocks.append(
            Paragraph(
                f"Magnetics: {manifest.get('stage', 'unknown stage')}, "
                f"{_metric(manifest, 'anomaly_picks')} anomaly pick(s) against a "
                f"{_metric(manifest, 'anomaly_threshold')} nT threshold. "
                f"Status {manifest.get('status', 'unknown')}."
            )
        )
    elif covered_by_licence:
        blocks.append(
            Paragraph(
                "Magnetics: this area's lines are part of the licence-wide campaign, which is "
                "reported under The licence above and delivered in 00_Licence. They are not "
                "repeated here, and the area is not separately picked."
            )
        )
    elif area.magnetics is None:
        blocks.append(Paragraph("Magnetics: no survey covers this area."))
    if area.delivered_geophysics is not None:
        blocks.append(
            Paragraph(
                "Geophysics carried as delivered: an interpretation that arrived finished "
                "rather than as an acquisition. It is reproduced unchanged and its own "
                "metadata states its limits; the pipeline does not re-derive it."
            )
        )
    if area.geochemistry is not None:
        blocks.append(
            Paragraph(
                "Geochemistry: run through the pipeline phases; the sealed products are in "
                "this folder and carry their own QA/QC logs."
            )
        )
    elif area.delivered is not None:
        blocks.append(
            Paragraph(
                "Geochemistry: carried across as the contractor delivered it. The package is "
                "reproduced unchanged; its interpretation is the contractor's, not this "
                "pipeline's."
            )
        )
    else:
        blocks.append(Paragraph("Geochemistry: none held for this area."))
    if holdings:
        blocks.append(
            Table(
                header=("Folder", "Files"),
                rows=tuple((name, f"{count:,}") for name, count in sorted(holdings.items())),
            )
        )
    if area.gaps:
        blocks.append(Paragraph("Outstanding:"))
        blocks.append(Bullets(items=area.gaps))
    return Section(heading=area.name, blocks=tuple(blocks), level=1)


def build_licence_view(
    *,
    licence_name: str,
    project_code: str,
    areas: Sequence[AreaContribution],
    output_dir: Path,
    generated_at: str,
    licence_magnetics: Path | None = None,
    licence_interpretation: Sequence[tuple[str, Path]] = (),
) -> LicenceView:
    """Assemble one delivery folder for a licence and write its combined report.

    ``licence_interpretation`` carries licence-wide products derived from the sealed area work
    - a target-geometry table, a coincidence stack, the historical drilling in 3-D - into
    ``00_Licence``. They have to be named here rather than written into the delivery by hand,
    because the first act of a rebuild is to delete the folder.
    """

    root = Path(output_dir)
    sources = [
        Path(path)
        for area in areas
        for path in (area.magnetics, area.geochemistry, area.delivered, area.delivered_geophysics)
        if path is not None
    ]
    sources.extend(Path(path) for area in areas for _label, path in area.supporting)
    sources.extend(Path(path) for _label, path in licence_interpretation)
    if licence_magnetics is not None:
        sources.append(Path(licence_magnetics))
    _refuse_unsafe_destination(root, sources)
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    (root / _MARKER).write_text(
        "Written by mining_pipeline.products.licence_view. Its presence is what allows "
        "a rebuild to replace this folder; without it the delivery refuses to delete "
        "anything.\n",
        encoding="utf-8",
    )

    licence_manifest = _manifest(licence_magnetics)
    covered = _covered_slugs(licence_manifest)
    manifests: dict[str, dict] = {}
    holdings: dict[str, dict[str, int]] = {}
    qgis: list[Path] = []
    scenes: list[Path] = []
    uncarried: list[str] = []

    for index, area in enumerate(areas, start=1):
        folder = root / _AREA_DIRECTORY.format(index=index, slug=area.slug)
        folder.mkdir()
        counts: dict[str, int] = {}
        for label, source in (
            ("magnetics", area.magnetics),
            ("geochemistry", area.geochemistry),
            ("delivered_geochemistry", area.delivered),
            ("delivered_geophysics", area.delivered_geophysics),
            *area.supporting,
        ):
            if source is None:
                continue
            files, unreadable = _copy_tree(Path(source), folder / label)
            if files:
                counts[label] = files
            uncarried.extend(unreadable)
        holdings[area.slug] = counts
        manifests[area.slug] = _manifest(area.magnetics)
        # An area whose work is all licence-wide owns an empty folder otherwise, which reads
        # as a packaging fault rather than as the fact it is.
        (folder / "README.txt").write_text(
            _area_readme(area, counts, covered_by_licence=area.slug.casefold() in covered),
            encoding="utf-8",
        )

    # The GIS projects and the 3-D scenes are indexed from one place so they need not be
    # hunted for - and that place is deliberately apart from the reports, because a viewer
    # needs software and an archive while a report needs neither.
    gis_dir = root / _GIS_DIRECTORY
    scene_dir = root / _SCENE_DIRECTORY
    gis_dir.mkdir(parents=True)
    scene_dir.mkdir(parents=True)
    # A QGIS project addresses its layers relative to itself, and a campaign project also
    # reaches out to the licence's imagery, geology and terrain. Copying one into an index
    # folder silently invalidates every layer outside the tree that moved with it - 21 of
    # 157 here - so the projects stay where their data is and this folder points at them.
    for index, area in enumerate(areas, start=1):
        folder = root / _AREA_DIRECTORY.format(index=index, slug=area.slug)
        qgis.extend(sorted(folder.rglob("*.qgz")))
        scenes.extend(sorted(folder.rglob("*_3D_Scene_*.html")))

    licence_dir = root / _LICENCE_DIRECTORY
    licence_dir.mkdir()
    if licence_magnetics is not None:
        _, unreadable = _copy_tree(Path(licence_magnetics), licence_dir / "magnetics")
        uncarried.extend(unreadable)
        qgis.extend(sorted((licence_dir / "magnetics").rglob("*.qgz")))
        scenes.extend(sorted((licence_dir / "magnetics").rglob("*_3D_Scene_*.html")))
    interpretation: dict[str, int] = {}
    for label, source in licence_interpretation:
        carried, unreadable = _copy_tree(Path(source), licence_dir / label)
        uncarried.extend(unreadable)
        interpretation[label] = carried
        qgis.extend(sorted((licence_dir / label).rglob("*.qgz")))
        scenes.extend(sorted((licence_dir / label).rglob("*_3D_Scene_*.html")))
    report = Report(
        title=f"{licence_name} - geochemistry and geophysics across {len(areas)} areas",
        subtitle=(
            f"Licence {project_code}",
            f"Assembled {generated_at}",
            "Each area is reported on its own ground; nothing is averaged across areas.",
        ),
        sections=(
            _licence_section(
                areas, manifests, uncarried, licence_manifest, covered, interpretation
            ),
            *(
                _area_section(
                    area,
                    manifests.get(area.slug, {}),
                    holdings.get(area.slug, {}),
                    covered_by_licence=area.slug.casefold() in covered,
                )
                for area in areas
            ),
        ),
    )
    report_path = write_report(report, licence_dir / f"{project_code}_Licence_Report_v01.docx")

    (root / _VIEWER_DIRECTORY / "README.txt").write_text(_VIEWER_NOTE, encoding="utf-8")
    _write_index(
        gis_dir / "README.txt",
        "QGIS projects in this delivery",
        qgis,
        root,
        "Each project is left beside the data it addresses; opening a copy from elsewhere "
        "invalidates every layer it reaches by a relative path. A magnetic campaign "
        "project additionally drapes the licence's imagery, geology and terrain, which "
        "are Phase 02 and 03 products and are not carried in this delivery: those layers "
        "resolve only against the working archive the campaign was run from. The "
        "magnetic layers themselves are complete here.",
    )
    _write_index(
        scene_dir / "README.txt",
        "3-D scenes in this delivery",
        scenes,
        root,
        "A scene is a self-contained page; it is listed here and left with its campaign.",
    )
    files = [path for path in root.rglob("*") if path.is_file()]
    return LicenceView(
        root=root,
        report=report_path,
        areas=tuple(area.slug for area in areas),
        files=len(files),
        bytes=sum(path.stat().st_size for path in files),
        qgis_projects=tuple(qgis),
        scenes=tuple(scenes),
        uncarried=tuple(uncarried),
    )
