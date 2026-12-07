"""The joint 3-D DC/IP models of a drill design package, drawn where the drill calculation reads
them (``core.drilling.package_volumes``).

A long section along an IP line that a joint model holds draws the joint model's chargeability
and resistivity below the line's own 2.5-D panel of each, on the same page at one scale
(``drill_package_long.panels_of``), on the line's own colour stretch, so one colour is one value
in both. A hole section draws a joint model continuously in its IP panels wherever the model's
lines reach the plane, in place of the 2.5-D lines there, each 2.5-D line crossing it marked
with a dash-dotted vertical (``Section.crossings``), and the 2.5-D lines elsewhere; the values the
hole's text quotes are the drill calculation's own readings (``drill_package_ip``), each named
with its model. A long section through a target volume draws one only where no 2.5-D line
reaches it at all. Each fit is drawn on its own stretch over the cells the package draws inside
its depth of investigation. The model is drawn as the IP 3-D package draws it
(``ip_section_display.volume_fields``): interpolated in three dimensions between the centres of
the model's cells, resistivity in log10, each column's uppermost cell drawn up to the ground,
and the ground past its last cells hatched over no colour as on every panel
(``drill_package_sections.draw_panel``).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.package_volumes import (
    JointModel,
    bridged_columns,
    joint_columns,
)
from mining_pipeline.products.drill_package_long import LongSection
from mining_pipeline.products.drill_package_section_marks import line_crossings
from mining_pipeline.products.drill_package_sections import (
    PackageDrawing,
    Section,
    chargeable_marks,
    doi_ramp,
    ip_note,
    ip_scales,
)
from mining_pipeline.products.ip_section_display import (
    resolved_base,
    section_points,
    stretch_cells,
    threshold_words,
    volume_fields,
)

__all__ = ["JointSource", "joint_facts", "joint_methods", "joint_source", "take_joint_models"]

#: The joint model's quantities, by the names the IP panels give the 2.5-D lines' fields.
PANEL_NAMES = {
    "chargeability": "chargeability_mv_v",
    "resistivity": "resistivity_ohm_m",
    "doi_ip": "doi_ip_index",
    "doi_dc": "doi_dc_index",
}
#: Each DOI index and the drawn quantity it bounds.
DOI_OF = {"doi_ip_index": "doi_ip", "doi_dc_index": "doi_dc"}


@dataclass(eq=False)
class JointSource:
    """A joint 3-D model's chargeability fit as an IP panel draws it in a 2.5-D line's place
    (``Section.ip_sources``): its name on the colour bar (``line_id``), its chargeable threshold
    and its colour stretches (``display``), with the words its pages and panels carry."""

    model: JointModel
    volume: Any
    line_id: str
    chargeable: float
    display: dict[str, Any] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    caption: dict[str, str] = field(default_factory=dict)
    note: str = ""
    threshold: str = ""

    #: Why a stretch of a hole quotes no value of it.
    unresolved = "cells its run held at an inversion bound"

    @property
    def model_name(self) -> str:
        """The model as the package's statements name it."""

        return f"{self.line_id} IP model"

    @property
    def title(self) -> str:
        """The fit as the notes name it: ``joint 3-D <run>``, and its scope where the run fits
        several."""

        return _name(self.model, self.volume)

    @property
    def strip_name(self) -> str:
        """The fit as a section names the strip it draws: the panel's title gives its run."""

        return "joint 3-D" + (f" {self.volume.scope}" if self.volume.fits > 1 else "")

    @property
    def weak_recorded(self) -> bool:
        """Whether the fit's run recorded its weakly chargeable threshold; a run written before
        20 November 2026 did not."""

        return bool(np.isfinite(self.volume.weak_mv_v))

    @property
    def weak(self) -> float:
        """The fit's weakly chargeable threshold as its run recorded it, or, for a run that
        recorded none, half its chargeable threshold, as for a section that records none
        (``package_models.read_ip_line``)."""

        return float(self.volume.weak_mv_v) if self.weak_recorded else self.chargeable / 2


@dataclass
class _Job:
    """A section's columns to draw from one joint model, and what they are drawn into."""

    sec: Section
    model: int
    columns: np.ndarray
    sources: np.ndarray
    stations: np.ndarray
    below: np.ndarray = field(default_factory=lambda: np.zeros((0, 0), bool))
    points: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))


def _name(model: JointModel, volume) -> str:
    return f"joint 3-D {model.run_id}" + (f" {volume.scope}" if volume.fits > 1 else "")


def joint_source(D: PackageDrawing, k: int, volume) -> JointSource:
    """The package's one ``JointSource`` of the ``k``-th joint model's fit ``volume``, which
    every section drawing it and every hole quoting it share, so it has one name and one
    stretch."""

    key = (k, volume.scope)
    if key not in D.joint_sources:
        model = D.scene.joint_models[k]
        D.joint_sources[key] = JointSource(
            model, volume, _name(model, volume), volume.chargeable_mv_v
        )
    return D.joint_sources[key]


def take_joint_models(D: PackageDrawing, sections: list[Section], longs: list[LongSection]) -> None:
    """Draw the specification's joint 3-D models into the package's sections: a joint page per
    model holding each long section's IP line (``LongSection.joints``), the IP panels of each
    hole's section where a joint model's lines reach it and no 2.5-D line's electrode spread
    does, and those of a long section through a target volume that no 2.5-D line reaches. Each
    model's cells are read once for every section, as the drill calculation reads them."""

    S = D.scene
    if not S.joint_models:
        return
    jobs: list[_Job] = []
    for ls in longs:
        if ls.line is None:
            jobs += _section_jobs(D, ls.sec, beside_lines=False)
        else:
            jobs += _line_jobs(D, ls, ls.line)
    for sec in sections:
        jobs += _section_jobs(D, sec, beside_lines=True)
    _sample(D, jobs)
    _shared_norms(D, sections + [ls.sec for ls in longs], list(D.joint_sources.values()))
    for ls in longs:
        for joint in ls.joints:
            if joint.joint is not None:
                joint.joint.threshold = _threshold_note(joint)


def _plane_xy(sec: Section) -> tuple[np.ndarray, np.ndarray]:
    e, n = sec.plane.xy(sec.fxs)
    return np.asarray(e, float), np.asarray(n, float)


def _section_jobs(D: PackageDrawing, sec: Section, *, beside_lines: bool) -> list[_Job]:
    """A section takes its IP from the joint models in the columns their lines reach, each fit
    on one stretch for the whole package (:func:`joint_source`). A hole's section
    (``beside_lines``) draws a joint model whole wherever it holds the plane, in place of the
    2.5-D lines there, so its panels show one model continuously rather than a patchwork of
    models whose values step at every seam (the owner's decision of 7 December 2026); the 2.5-D
    lines keep the columns no joint model holds, and each one crossing the joint model's
    columns is marked where it crosses (``Section.crossings``). Its columns are those the drill
    calculation reads the model in, a strip narrower than a cell between two of its lines' reach
    included (``package_volumes.bridged_columns``). A long section through a target
    volume draws one only where no 2.5-D line reaches it at all. The section's sources are then
    the package's 2.5-D lines followed by the fits it draws."""

    S = D.scene
    lines = np.asarray(sec.fine_pick) >= 0
    if lines.any() and not beside_lines:
        return []
    pick, found = joint_columns(S.joint_models, S.lateral, *_plane_xy(sec))
    if beside_lines:
        pick = bridged_columns(pick, found, S.joint_models, sec.fxs)
    used = sorted(set(pick[pick >= 0].tolist()))
    if not used:
        return []
    # The 2.5-D lines give up every column a joint model holds; ``_draw`` names the source of
    # each such column its cells reach.
    held = pick >= 0
    sec.fine_pick = np.where(held, -1, np.asarray(sec.fine_pick))
    sec.crossings = line_crossings(D, sec, held)
    sources, owner = [], np.full(len(found), -1)
    for index in used:
        k, line_id, volume = found[index]
        source = joint_source(D, k, volume)
        if line_id not in source.lines:
            source.lines.append(line_id)
        if source not in sources:
            sources.append(source)
        owner[index] = len(S.ip_lines) + sources.index(source)
    picks = np.where(held, owner[np.maximum(pick, 0)], -1)
    sec.ip_words = _panel_words(D, sec, sources, [found[index][1] for index in used])
    sec.ip_sources = [*S.ip_lines, *sources]
    jobs = []
    for k in sorted({found[index][0] for index in used}):
        columns = np.flatnonzero(np.isin(pick, [i for i in used if found[i][0] == k]))
        jobs.append(_Job(sec, k, columns, picks, sec.xs))
    return jobs


def _line_jobs(D: PackageDrawing, ls: LongSection, line) -> list[_Job]:
    """For each joint model holding the long section's IP line, a copy of the section whose IP
    is the joint model's, on the line's own stretch, drawn where the model reads beside the
    line (``LongSection.joints``)."""

    S = D.scene
    jobs = []
    for k, model in enumerate(S.joint_models):
        volume = model.fit_of(line.line_id)
        if volume is None:
            continue
        pick, found = joint_columns([model], S.lateral, *_plane_xy(ls.sec))
        on_line = [i for i, item in enumerate(found) if item[1] == line.line_id]
        columns = np.flatnonzero(np.isin(pick, on_line))
        source = JointSource(
            model, volume, _name(model, volume), volume.chargeable_mv_v,
            display={key: line.display[key] for key in ("charge_scale", "rho_scale")},
            lines=[line.line_id],
        )  # fmt: skip
        source.caption, source.note = _page_words(D, source, line)
        view = copy.copy(ls.sec)
        view.fine = {
            key: (np.full_like(values, np.nan) if _ip_key(key) else values)
            for key, values in ls.sec.fine.items()
        }
        view.fine_pick = np.full(len(view.fxs), -1)
        view.ip_sources, view.labels = [source], []
        ls.joints.append(
            LongSection(ls.name, ls.label, ls.axis, view, ls.views, joint=source, line=line)
        )
        if len(columns):
            stations = np.asarray(line.display["doi_surface"]["stations"], float)
            jobs.append(_Job(view, k, columns, np.zeros(len(view.fxs), int), stations))
    return jobs


def _ip_key(key: str) -> bool:
    """Whether a section's field is one its IP panels draw or read."""

    return key.split(":")[-1].removesuffix("_display") in PANEL_NAMES.values()


def _sample(D: PackageDrawing, jobs: list[_Job]) -> None:
    """Read every job's pixels from its model, each model once, and draw them into its section:
    the cells under the pixels, the drawing between their centres, each fit's depth of
    investigation and the fade below it."""

    from mining_pipeline.core.drilling.package_models import sample_cells
    from mining_pipeline.core.interpretation.geophysical_members import (
        CHARGEABILITY_AT_BOUND,
        RESISTIVITY_AT_BOUND,
    )
    from mining_pipeline.core.ip.package import VOLUME_FIELDS

    S = D.scene
    fields = {
        **VOLUME_FIELDS,
        "held": (RESISTIVITY_AT_BOUND,),
        "ceiling": (CHARGEABILITY_AT_BOUND,),
    }
    for job in jobs:
        sec, columns = job.sec, job.columns
        e, n = _plane_xy(sec)
        job.below, job.points = section_points(
            sec.fxs[columns], sec.fzs, sec.fground[columns], e[columns], n[columns]
        )
    for k, model in enumerate(S.joint_models):
        own = [job for job in jobs if job.model == k]
        if not own:
            continue
        requests = {str(i): job.points for i, job in enumerate(own)}
        found = sample_cells([model.path], requests, fields, cells=True)
        for i, job in enumerate(own):
            _draw(D, job, found[str(i)])


def _draw(D: PackageDrawing, job: _Job, found: dict[str, Any]) -> None:
    S = D.scene
    sec, columns = job.sec, job.columns
    x, ground = sec.fxs[columns], sec.fground[columns]
    shown, cells = volume_fields(found, sec.fzs, ground, job.below, job.points)
    for name, values in cells.items():
        sec.fine[PANEL_NAMES[name]][:, columns] = values
    for name in ("chargeability", "resistivity"):
        sec.fine[f"{PANEL_NAMES[name]}_display"][:, columns] = shown[name]
    held = np.full(job.below.shape, False)
    held[job.below] = (np.nan_to_num(found["held"]) > 0.5) | (np.nan_to_num(found["ceiling"]) > 0.5)
    sec.fine.setdefault("joint_held", np.zeros(sec.fine["chargeability_mv_v"].shape, bool))
    sec.fine["joint_held"][:, columns] = held
    if not len(columns):
        return
    stations = job.stations[(job.stations >= x.min()) & (job.stations <= x.max())]
    stations = stations if len(stations) else x[[0, -1]]
    depth = ground[None, :] - sec.fzs[:, None]
    for key, index in DOI_OF.items():
        top, pale = (
            ground - resolved_base(x, sec.fzs, ground, stations, cells[index], level)
            for level in (S.ip_doi_level, S.ip_doi_level + S.settings.doi_fade_band)
        )
        sec.fine[f"alpha:{key}"][:, columns] = doi_ramp(
            depth, top[None, :], pale[None, :], S.settings.doi_fade_floor
        )
        sec.fine[f"line:{key}"][columns] = ground - top
    # A column the model's cells do not reach is named by no source, and its panel hatches it as
    # holding no model, as past a line's ends.
    held_values = np.isfinite(cells["chargeability"]) & np.isfinite(cells["resistivity"])
    reached = columns[held_values.any(axis=0)]
    sec.fine_pick[reached] = job.sources[reached]


def _shared_norms(D: PackageDrawing, sections: list[Section], sources: list[JointSource]) -> None:
    """Each fit drawn in place of the 2.5-D lines takes one stretch over the cells the package
    draws of it inside its depth of investigation, as a line's stretch spans its cells inside
    its DOI: chargeability and resistivity over their 2nd to 98th percentiles, the cells the run
    marked held at a bound left out, and every drawn cell where the DOI admits too few."""

    S = D.scene
    for source in sources:
        found: dict[str, list[np.ndarray]] = {"charge": [], "rho": [], "held": [], "inside": []}
        for sec in sections:
            if source not in sec.ip_sources:
                continue
            own = (np.asarray(sec.fine_pick) == sec.ip_sources.index(source))[None, :]
            charge, rho = sec.fine["chargeability_mv_v"], sec.fine["resistivity_ohm_m"]
            drawn = own & np.isfinite(charge) & np.isfinite(rho)
            found["charge"].append(charge[drawn])
            found["rho"].append(rho[drawn])
            found["held"].append(sec.fine["joint_held"][drawn])
            doi = np.nan_to_num(sec.fine["doi_ip_index"][drawn], nan=np.inf)
            found["inside"].append(doi <= S.ip_doi_level)
        if not found["charge"]:
            continue
        charge, rho, held, inside = (np.concatenate(found[key]) for key in found)
        if not len(charge):
            continue
        keep = ~held if (~held).any() else np.ones(len(held), bool)
        chosen = stretch_cells(keep, inside)
        source.display["stretch"] = (charge[chosen], rho[chosen])
        source.display["charge_scale"], source.display["rho_scale"] = ip_scales(
            *source.display["stretch"]
        )


def _panel_words(D: PackageDrawing, sec: Section, sources, lines: list[str]) -> dict[str, str]:
    """What a section's IP panels say they draw where joint models fill them, beside the 2.5-D
    lines the section still draws, if any, and the 2.5-D lines whose crossings are drawn
    dash-dotted."""

    S = D.scene
    names = ", ".join(source.line_id for source in sources)
    drawn = np.asarray(sec.fine_pick)
    own = sorted(set(drawn[(drawn >= 0) & (drawn < len(S.ip_lines))].tolist()))
    beside = ", ".join(S.ip_lines[k].line_id for k in own)
    crossing = list(dict.fromkeys(line_id for _, line_id in sec.crossings))
    several = len(crossing) > 1
    dotted = (
        f"; dash-dotted: where 2.5-D line{'s' if several else ''} {', '.join(crossing)} "
        f"cross{'' if several else 'es'} it"
        if crossing
        else ""
    )
    where = (
        f"{names} drawn wherever it holds the plane, within {S.lateral:.0f} m of the electrodes "
        f"of {', '.join(dict.fromkeys(lines))}"
    )
    if not beside:
        return {
            "charge": f"a. Chargeability (mV/V), {names} model{dotted}; DOI: the 3-D model's IP "
            "index",
            "rho": f"b. Resistivity (ohm m, log10), {names} model{dotted}; DOI: the 3-D model's "
            "DC index",
            "note": where,
        }
    return {
        "charge": f"a. Chargeability (mV/V), {names} model and {beside} 2.5-D model{dotted}; "
        f"DOI: the IP index on the 3-D model, {S.ip_doi_label} on the 2.5-D",
        "rho": f"b. Resistivity (ohm m, log10), {names} model and {beside} 2.5-D model{dotted}; "
        "DOI: DC index",
        "note": "; ".join([where, *ip_note(D, sec)]),
    }


def _page_words(D: PackageDrawing, source: JointSource, line) -> tuple[dict[str, str], str]:
    """A joint model's panel captions by quantity, below the line's 2.5-D panel of each, and the
    sentence the package's section notes say of it (``drill_package_long.notes_figure``)."""

    S = D.scene
    volume, model = source.volume, source.model
    where = (
        f"joint 3-D model {model.run_id} of {', '.join(volume.lines)}, where the drill "
        f"calculation reads it: within {S.lateral:.0f} m of {line.line_id}'s electrodes"
    )
    caption = {
        "charge": f"Chargeability (mV/V, linear over {line.line_id}'s 2nd-98th percentiles as the "
        f"2.5-D model above), {where}",
        "rho": f"Resistivity (ohm m, log10 over {line.line_id}'s 2nd-98th percentiles as the "
        f"2.5-D model above), {where}",
    }
    # The chargeable threshold's words are written once the model's cells are drawn into the
    # section (:func:`_threshold_note`), since they name only the marks its panel draws.
    note = (
        "drawn on the vertical plane through each line's stations, interpolated in three "
        "dimensions between the centres of its cells, on the line's own colour stretch, so one "
        "colour is one value in it and in the 2.5-D model above it; its depth of investigation "
        f"by the 3-D model's own index at {S.ip_doi_level:g}"
    )
    return caption, note


def _threshold_note(joint: LongSection) -> str:
    """How a joint model's panel on the long section ``joint`` shows the 3-D fit's chargeable
    threshold (``drill_package_sections.chargeable_marks``), as the panel draws it; nothing where
    the panel draws none of the model."""

    source = joint.joint
    if source is None or not (np.asarray(joint.sec.fine_pick) >= 0).any():
        return ""
    marks = chargeable_marks(joint.sec, 0)
    return threshold_words(source.chargeable, marks, "the 3-D fit's chargeable threshold")


def joint_methods(D: PackageDrawing) -> list[str]:
    """The Methods statement on the joint 3-D models, where the specification lists any."""

    S = D.scene
    if not S.joint_models:
        return []
    named = "; ".join(
        f"{model.run_id} ({', '.join(model.volumes[0].lines)})" for model in S.joint_models
    )
    return [
        f"Joint 3-D DC/IP models ({named}): drawn where the drill calculation reads them, "
        f"within {S.lateral:.0f} m of the grounded electrodes of a line whose chargeability a "
        "fit holds and between the perpendiculars at its first and last, interpolated in three "
        "dimensions between the centres of the model's cells (resistivity in log10), the ground "
        "past their last cells hatched over no colour as on every panel. A long section along a "
        "line the model holds draws the model's chargeability below the line's 2.5-D "
        "chargeability and its resistivity below the line's resistivity, on one page at one "
        "scale and on the line's own stretch; a hole's section draws the model continuously in "
        "its IP panels wherever the model's lines reach the plane, in place of the 2.5-D lines "
        "there, each 2.5-D line crossing it a thin dash-dotted vertical named with its id, and the "
        "2.5-D lines elsewhere; a long section through a target volume draws it where no 2.5-D "
        "line reaches it. The values a hole's text quotes are the drill calculation's readings "
        "along the hole, each named with the model it is read from: a 2.5-D line's within its "
        "electrode spread, the joint model's elsewhere. Each fit is drawn on "
        "one stretch over the 2nd to 98th percentiles of the cells the package draws inside its "
        "DOI, the cells the run marked held at a bound left out. The DOI line is the 3-D "
        f"model's own index (sensitivity where written) at {S.ip_doi_level:g}, by the sections' "
        "rule; each model's columns are contoured at its own chargeable threshold."
    ]


def joint_facts(D: PackageDrawing, longs: list[LongSection], sections: list[Section]) -> list:
    """What the package drew of each joint 3-D model: its fits and their thresholds, and each
    drawing of it with its colour stretches: the pages of the long sections along its lines
    (``long_sections``) and the sections whose IP panels it fills (``sections``)."""

    def drawing(name: str, source: JointSource) -> dict[str, Any]:
        charge, rho = source.display["charge_scale"], source.display["rho_scale"]
        return {
            "name": name,
            "fit": source.volume.scope,
            "lines": source.lines,
            "charge_stretch_mv_v": [float(charge.minimum), float(charge.maximum)],
            "resistivity_stretch_ohm_m": [float(rho.minimum), float(rho.maximum)],
        }

    S = D.scene
    filled = [*sections, *(ls.sec for ls in longs)]
    return [
        {
            "run": model.run_id,
            "path": str(model.path),
            **model.decision,
            "fits": [
                {
                    "scope": volume.scope,
                    "chargeable_mv_v": volume.chargeable_mv_v,
                    "weakly_chargeable_mv_v": (
                        float(volume.weak_mv_v) if np.isfinite(volume.weak_mv_v) else None
                    ),
                    "chargeability_lines": list(volume.chargeability_lines),
                }
                for volume in model.volumes
            ],
            "long_sections": [
                drawing(ls.name, joint.joint)
                for ls in longs
                for joint in ls.joints
                if joint.joint.model is model
            ],
            "sections": [
                drawing(sec.name, source)
                for sec in filled
                for source in sec.ip_sources
                if isinstance(source, JointSource) and source.model is model and source.display
            ],
        }
        for model in S.joint_models
    ]
