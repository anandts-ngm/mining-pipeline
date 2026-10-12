"""Portable products and orchestration for magnetic trench and drill proposals."""

from __future__ import annotations

import json
from pathlib import Path

from mining_pipeline.core.interpretation.magnetic_followup import (
    _COLLAR_COLUMNS,
    COLLAR_LAYER,
    MAGNETICS_ONLY,
    PROPOSAL_SUFFIX,
    TRACE_LAYER,
    TRENCH_LAYER,
    FollowupProposal,
    ProposalSettings,
    _empty_frame,
    _trench_columns,
    drill_traces,
)
from mining_pipeline.core.spatial import vector_io


def proposal_path(directory: Path, prefix: str) -> Path:
    return Path(directory) / f"{prefix}{PROPOSAL_SUFFIX}.gpkg"


def write_proposal(directory: Path, prefix: str, proposal: FollowupProposal) -> tuple[Path, ...]:
    import pandas as pd

    package = proposal_path(directory, prefix)
    package.unlink(missing_ok=True)
    outputs: list[Path] = []
    wrote = False
    for frame, layer in (
        (proposal.trenches, TRENCH_LAYER),
        (proposal.collars, COLLAR_LAYER),
        (proposal.traces, TRACE_LAYER),
    ):
        if len(frame):
            vector_io.write_layer(frame, package, layer=layer, mode="a" if wrote else "w")
            wrote = True
    if wrote:
        outputs.append(package)
    for frame, name in (
        (proposal.trenches, "Proposed_Trenches"),
        (proposal.collars, "Proposed_Collars"),
    ):
        csv_path = directory / f"{prefix}_Phase11_Magnetic_{name}_v01.csv"
        table = pd.DataFrame(frame.drop(columns="geometry", errors="ignore"))
        table.to_csv(csv_path, index=False, lineterminator="\n", float_format="%.1f")
        outputs.append(csv_path)
    summary_path = directory / f"{prefix}{PROPOSAL_SUFFIX}.json"
    summary_path.write_text(
        json.dumps(
            {"format_version": "2.0.0", "geopackage": package.name if wrote else None}
            | proposal.summary(),
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    outputs.append(summary_path)
    return tuple(outputs)


def write_phase11_products(
    root: Path, data_prefix: str, proposal: FollowupProposal
) -> tuple[Path, ...]:
    """The proposal in Phase 11's execution folders, beside the target-driven trenches and collars.

    Separate files and layer names keep the two provenances apart: a reviewer sees at once which
    line rests on a Phase 10 decision and which on the magnetics alone.
    """

    import pandas as pd

    root = Path(root)
    outputs: list[Path] = []
    if len(proposal.trenches):
        folder = root / "01_Trench_Planning"
        folder.mkdir(parents=True, exist_ok=True)
        package = folder / f"{data_prefix}_Proposed_Magnetic_Trenches_v01.gpkg"
        package.unlink(missing_ok=True)
        vector_io.write_layer(
            proposal.trenches, package, layer="proposed_magnetic_trench", mode="w"
        )
        table = folder / f"{data_prefix}_Proposed_Magnetic_Trenches_v01.csv"
        pd.DataFrame(proposal.trenches.drop(columns="geometry")).to_csv(
            table, index=False, lineterminator="\n", float_format="%.1f"
        )
        outputs.extend((package, table))
    if len(proposal.collars):
        folder = root / "04_Scout_Drilling"
        folder.mkdir(parents=True, exist_ok=True)
        package = folder / f"{data_prefix}_Proposed_Magnetic_Scout_Collars_v01.gpkg"
        package.unlink(missing_ok=True)
        vector_io.write_layer(proposal.collars, package, layer="proposed_magnetic_collar", mode="w")
        vector_io.write_layer(proposal.traces, package, layer="proposed_magnetic_trace", mode="a")
        table = folder / f"{data_prefix}_Proposed_Magnetic_Scout_Collars_v01.csv"
        pd.DataFrame(proposal.collars.drop(columns="geometry")).to_csv(
            table, index=False, lineterminator="\n", float_format="%.1f"
        )
        outputs.extend((package, table))
    return tuple(outputs)


def frames(proposal: FollowupProposal | None) -> tuple:
    """The proposal's geometry layers, for checks that run over every proposed feature."""

    if proposal is None:
        return ()
    return tuple(
        frame for frame in (proposal.trenches, proposal.collars, proposal.traces) if len(frame)
    )


def phase_notes(proposal: FollowupProposal) -> tuple[str, ...]:
    summary = proposal.summary()
    return (
        f"magnetics-only proposal: {summary['trenches']} trench(es), "
        f"{summary['trench_metres']:.0f} m; {summary['scout_holes']} scout hole(s), "
        f"{summary['drill_metres']:.0f} m. Every feature is stamped MAGNETICS_ONLY and "
        "PENDING; drill readiness stays HOLD because no Phase 10 target stands behind it.",
        *proposal.notes,
    )


def all_stamped(proposal: FollowupProposal) -> bool:
    """True when every proposed row carries the magnetics-only stamp and no hole reads ready."""

    for frame in (proposal.trenches, proposal.collars):
        if len(frame) and not (frame["decision"] == MAGNETICS_ONLY).all():
            return False
    collars = proposal.collars
    return not len(collars) or bool((collars["drill_readiness"] == "HOLD").all())


def combined(frame, extra):
    """``frame`` with the proposal's rows appended, for quantities that count both provenances."""

    import geopandas as gpd
    import pandas as pd

    if extra is None or not len(extra):
        return frame
    if frame is None or not len(frame):
        return extra
    joined = pd.concat([pd.DataFrame(frame), pd.DataFrame(extra)], ignore_index=True, sort=False)
    return gpd.GeoDataFrame(joined, geometry="geometry", crs=frame.crs)  # ty: ignore[no-matching-overload]


def load_proposal(directory: Path, prefix: str) -> FollowupProposal | None:
    """The proposal written beside a campaign, for the atlas and the QGIS project; None if absent."""

    import fiona
    import geopandas as gpd

    package = proposal_path(directory, prefix)
    if not package.is_file():
        return None
    layers = set(fiona.listlayers(package))
    crs = None
    frames = {}
    for layer in (TRENCH_LAYER, COLLAR_LAYER, TRACE_LAYER):
        if layer in layers:
            frames[layer] = gpd.read_file(package, layer=layer)
            crs = crs or frames[layer].crs
    trenches = frames.get(TRENCH_LAYER, _empty_frame(_trench_columns(), crs))
    collars = frames.get(COLLAR_LAYER, _empty_frame(_COLLAR_COLUMNS, crs))
    traces = frames.get(TRACE_LAYER, drill_traces(collars))
    notes: tuple[str, ...] = ()
    settings = None
    summary = Path(directory) / f"{prefix}{PROPOSAL_SUFFIX}.json"
    if summary.is_file():
        try:
            document = json.loads(summary.read_text(encoding="utf-8"))
            notes = tuple(document.get("notes", ()))
            recorded = document.get("settings")
            if (
                isinstance(recorded, dict)
                and document.get("format_version") in {"1.0.0", "2.0.0"}
                and set(recorded) == set(ProposalSettings.__dataclass_fields__)
            ):
                settings = ProposalSettings(**recorded)
        except (OSError, ValueError, TypeError, AttributeError):
            settings = None
    if settings is None:
        notes += (
            "Proposal settings unavailable: metadata missing, incomplete or invalid; defaults not inferred.",
        )
    if len(collars) and "intercept_status" not in collars:
        for name in ("target_intercept_from_m", "target_intercept_to_m"):
            if name in collars:
                collars[f"legacy_{name}"] = collars[name]
            collars[name] = None
        collars["intercept_status"] = "LEGACY_UNVERIFIED"
        collars["target_intervals_m"] = "[]"
        collars["intercept_basis"] = (
            "Legacy interval unsupported: mesh hit/miss status was not recorded"
        )
    return FollowupProposal(
        trenches=trenches, collars=collars, traces=traces, notes=notes, settings=settings
    )
