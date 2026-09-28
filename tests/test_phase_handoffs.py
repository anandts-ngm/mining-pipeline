"""The cross-phase seams, checked as a contract rather than one phase at a time.

Per-phase audits ask whether a phase produced its own deliverables. They cannot see the seams:
every cross-phase read in this pipeline is written defensively, so a producer that renames an
output leaves the consumer resolving ``None`` and carrying on with a quietly degraded result.
Both halves of each seam build their filenames independently through :mod:`naming`, which means
nothing compares the two constructions until runtime.

These tests are that comparison.
"""

from __future__ import annotations

import re
from pathlib import Path

from mining_pipeline import phases as phases_package
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases import handoffs
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.handoffs import HANDOFFS
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit
from mining_pipeline.phases.phase03_geology_synthesis import Phase03GeologySynthesis
from mining_pipeline.phases.phase04_prospect_ranking import Phase04ProspectRanking

#: A cross-phase read: ``phase_dir("03")`` or ``PHASE_DIRS["02"]`` with a literal phase id.
_CROSS_PHASE_READ = re.compile(r'(?:phase_dir\(\s*"(\d{2})"|PHASE_DIRS\[\s*"(\d{2})"\s*\])')

#: Modules that name phase directories without being a consumer of them.
_NOT_CONSUMERS = {"base.py", "handoffs.py", "__init__.py"}


def _phase_modules() -> list[Path]:
    """Every phase implementation module, which is where a cross-phase read can appear."""

    package = Path(phases_package.__file__).parent
    return sorted(path for path in package.glob("phase*.py") if path.name not in _NOT_CONSUMERS)


def _declared_pairs() -> set[tuple[str, str]]:
    return {(handoff.consumer, handoff.producer) for handoff in HANDOFFS}


def test_every_cross_phase_read_is_declared():
    """A new seam must be declared, not discovered later by a geologist reading a thin deliverable.

    Adding a read of another phase's output tree without a matching :data:`HANDOFFS` entry means
    nothing records whether its absence is acceptable, and nothing checks the two filename
    constructions still agree.
    """

    declared = _declared_pairs()
    undeclared: set[tuple[str, str, str]] = set()
    for module in _phase_modules():
        consumer = module.name[5:7]
        for match in _CROSS_PHASE_READ.finditer(module.read_text(encoding="utf-8")):
            producer = match.group(1) or match.group(2)
            if producer == consumer:
                continue  # a phase addressing its own directory is not a seam
            if (consumer, producer) not in declared:
                undeclared.add((consumer, producer, module.name))

    assert not undeclared, (
        "undeclared cross-phase reads (add a PhaseHandoff for each): "
        + ", ".join(f"{c} <- {p} in {m}" for c, p, m in sorted(undeclared))
    )


def test_declared_seams_all_point_backwards():
    """A phase may only depend on an earlier one; a forward dependency is a cycle waiting to run."""

    for handoff in HANDOFFS:
        assert handoff.producer < handoff.consumer, (
            f"{handoff.consumer} declares a dependency on later phase {handoff.producer}"
        )


def test_required_and_optional_split_is_deliberate():
    """Flipping a seam between required and optional changes what a silent absence means.

    Pinned so that reclassifying one is an explicit edit here rather than a side effect of
    softening a call site.
    """

    optional = {
        (handoff.consumer, handoff.producer, handoff.label)
        for handoff in HANDOFFS
        if not handoff.required
    }
    assert optional == {
        ("03", "02", "Remote-sensing support layers"),
        ("04", "00", "Sealed analytical geochemistry grids"),
        ("04", "02", "Remote-sensing support layers"),
        ("05", "04", "Prospect candidate polygons"),
        # The soil dataset stands alone; the ranking update simply waits for a chained run.
        ("09", "04", "Prospect candidate polygons for the soil-updated ranking"),
        # Phase 10 requires only the Phase 04 geometry; every other evidence stream downgrades
        # to a named data gap so a partial archive still yields an honest decision package.
        ("10", "02", "Remote-sensing support products"),
        ("10", "03", "Geological evidence layers"),
        ("10", "05", "Drone structural interpretation"),
        ("10", "06", "Recon field observations"),
        ("10", "07", "Rock-chip sampling database and assay import"),
        ("10", "08", "pXRF-versus-laboratory verdicts"),
        ("10", "09", "Systematic soil anomaly database"),
        ("11", "09", "Soil anomaly corridors for trench and infill placement"),
        ("11", "03", "Licence boundary for the work-plan map"),
        # Phase 99 collects from everything; only the decision and follow-up packages are
        # required, so the other nine producers are pinned here as optional seams.
        *(
            ("99", producer, f"Phase {producer} final products for hand-over")
            for producer in ("01", "02", "03", "04", "05", "06", "07", "08", "09")
        ),
        # Recon can be walked before any desktop ranking exists, and does not depend on a drone
        # survey having flown - but where either is present, Phase 06 is what validates it.
        ("06", "04", "Preliminary prospect polygons"),
        ("06", "05", "Drone structural and outcrop interpretation"),
    }
    # Every optional seam must say why its absence is acceptable.
    for handoff in HANDOFFS:
        assert handoff.rationale, f"{handoff.consumer} <- {handoff.producer} has no rationale"


def test_declared_handoffs_resolve_after_a_real_chain_run(raw_archive):
    """Producer and consumer must agree on the filename, and the declared layer must exist.

    This is the only place the two independent ``naming`` constructions are compared. Phase 02 is
    not run here — it is the long pole and its own seams are into Phase 00 and Phase 01, both of
    which this chain produces — so seams whose producer did not run are skipped rather than failed.
    """

    config, register, _raw = raw_archive
    ctx = RunContext(config=config, register=register, run_id="handoffs")
    Phase00Archive().run(ctx)
    phase01 = Phase01DataAudit()
    phase01.prepare(ctx)
    phase01.run(ctx)
    Phase03GeologySynthesis().run(ctx)
    phase04 = Phase04ProspectRanking()
    phase04.prepare(ctx)
    phase04.run(ctx)
    ran = {"00", "01", "03", "04"}

    failures: list[str] = []
    for handoff in HANDOFFS:
        if handoff.producer not in ran:
            continue
        resolved = handoff.resolve(config)
        if resolved is None:
            if handoff.required:
                failures.append(
                    f"{handoff.consumer} <- {handoff.producer} '{handoff.label}': expected at "
                    f"{handoff.directory(config)} but nothing matched"
                )
            continue
        if handoff.layer is not None and resolved.suffix == ".gpkg":
            layers = vector_io.list_gpkg_layers(resolved)
            if handoff.layer not in layers:
                failures.append(
                    f"{handoff.consumer} <- {handoff.producer} '{handoff.label}': "
                    f"{resolved.name} has no layer {handoff.layer!r} (has {sorted(layers)})"
                )

    assert not failures, "broken phase handoffs:\n  " + "\n  ".join(failures)


def test_broken_reports_only_required_gaps(raw_archive):
    """``broken()`` is the operator-facing view and must not cry wolf over optional seams."""

    config, register, _raw = raw_archive
    ctx = RunContext(config=config, register=register, run_id="handoffs-broken")
    Phase00Archive().run(ctx)
    phase01 = Phase01DataAudit()
    phase01.prepare(ctx)
    phase01.run(ctx)

    # Phase 02 and 03 have not run, so their products are genuinely absent.
    statuses = handoffs.audit(config, consumers=("02", "03"))
    assert any(not status.satisfied for status in statuses), "fixture produced no absent seam"

    reported = handoffs.broken(config, consumers=("02", "03"))
    assert all(status.handoff.required for status in reported)
    # The optional Phase 02 support seam is absent but must not be reported as broken.
    assert not any(
        status.handoff.producer == "02" and not status.handoff.required for status in reported
    )
