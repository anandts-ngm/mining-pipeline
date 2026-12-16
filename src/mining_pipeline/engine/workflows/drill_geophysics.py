"""Stage 3 of a drill calculation (``drill_targeting``): every accepted geophysical member
resampled to the calculation's voxel grid, with how the inversions' posteriors, physical floors
and quiet ground are read."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mining_pipeline.engine.workflows.drill_context import Context

__all__ = ["geophysical_members"]


def geophysical_members(ctx: Context) -> dict[str, Any]:
    """Every accepted geophysical member on the grid, how the inversions' posteriors were read
    (``posterior``, ``posterior_weight.posterior_summary``, with the specification's
    ``geophysics.posterior`` and ``geophysics.posterior_unknown``), whether the members are held to
    their physical floors (``physical_floor``, the specification's ``geophysics.physical_floor``),
    how their quiet ground counts against a target (``negative_support``, the specification's
    ``geophysics.negative_support``, ``target_sources.NEGATIVE_SUPPORT``) and how many grid
    cells each member reads in each state of its floor (``cell_states``,
    ``target_sources.member_cell_states``)."""

    from mining_pipeline.core.interpretation.detection_capability import drill_capability
    from mining_pipeline.core.interpretation.geophysical_members import physical_floor_reading
    from mining_pipeline.core.interpretation.ip_members import ip_members
    from mining_pipeline.core.interpretation.magnetic_members import magnetic_members
    from mining_pipeline.core.interpretation.posterior_weight import (
        posterior_note,
        posterior_reading,
        posterior_summary,
        posterior_unknown_reading,
    )
    from mining_pipeline.core.interpretation.target_sources import (
        member_cell_states,
        negative_support_reading,
    )

    assert ctx.grid is not None and ctx.ground is not None
    spec = ctx.spec["geophysics"]
    reading = posterior_reading(spec)
    unknown = posterior_unknown_reading(spec)
    floored = physical_floor_reading(spec)
    negatives = negative_support_reading(spec)
    members = {
        "ip": ip_members(
            spec.get("ip"),
            ctx.grid,
            ctx.ground,
            resolve=ctx.path,
            notes=ctx.notes,
            active=ctx.active,
            posterior=reading,
            cache=ctx.body_tests,
            floored=floored,
            negatives=negatives,
            posterior_unknown=unknown,
        ),
        "magnetics": magnetic_members(
            spec["magnetics"],
            ctx.grid,
            ctx.ground,
            resolve=ctx.path,
            active=ctx.active,
            posterior=reading,
            cache=ctx.body_tests,
            floored=floored,
            negatives=negatives,
            posterior_unknown=unknown,
        ),
    }
    members["physical_floor"] = floored
    members["negative_support"] = negatives
    for method, scopes in (
        ("ip", [*members["ip"]["lines"], *members["ip"].get("volumes", [])]),
        ("magnetic", members["magnetics"]["scopes"]),
    ):
        for scope in scopes:
            if "body_test" in scope:
                scope["detection_capability"] = drill_capability(method, scope)
    if negatives == "detection":
        ctx.notes.append(
            "Geophysics: quiet ground counts against a target only where a body test shows a "
            "target would have been seen (geophysics.negative_support detection, off in the "
            "processing standard): a cell a member reads at most as far as the test rules out a "
            "body at the option's threshold, a halo or adjacent reading in a high its member "
            "reads and in low ground as far as the test rules out a high within its distance; "
            "every other cell stays uncommitted"
        )
    members["cell_states"] = {
        "ip": member_cell_states(members["ip"]["members"]),
        "magnetics": {
            kind: member_cell_states(found)
            for kind, found in members["magnetics"]["members"].items()
        },
    }
    ip_states = members["cell_states"]["ip"].values()
    if not floored:
        ctx.notes.append(
            "Geophysics: members are not held to their physical floors "
            "(geophysics.physical_floor is off, the method before 15 December 2026); each line, "
            "joint model and magnetic block records the floor, background and cell states it "
            "would apply"
        )
    elif ip_states:

        def listed(key: str) -> str:
            return "/".join(str(state[key]) for state in ip_states)

        ctx.notes.append(
            f"IP: per option, grid cells that may be a target {listed('may_be_target')}; seen "
            "above the chargeable floor without standing out of their line and tested for a "
            f"body {listed('above_floor_not_standing_out_tested')} or untested, so uncommitted, "
            f"{listed('above_floor_not_standing_out_inconclusive')}; seen under the floor and "
            f"tested {listed('below_floor_tested')} or untested "
            f"{listed('below_floor_inconclusive')}"
        )
    members["posterior"] = posterior_summary(
        reading,
        members["ip"]["lines"],
        members["magnetics"]["scopes"],
        members["ip"].get("volumes"),
        unknown,
    )
    ctx.notes.append(posterior_note(members["posterior"]))
    for line in members["ip"]["lines"]:
        if "body_test" in line:
            test = line["body_test"]
            ctx.notes.append(
                f"IP {line['line_id']}: ground the members cannot see is tested for a "
                f"{test['body_size_m']:g} m cube against the line's readings (background "
                f"Matern {test['smoothness']:g}, ranges {test['ranges_m'][0]:.0f} m along and "
                f"{test['ranges_m'][1]:.0f} m in pseudo-depth); bounded grid cells per member "
                f"{'/'.join(str(n) for n in test['bounded_grid_cells_per_member'])}"
            )
    for scope in members["magnetics"]["scopes"]:
        if "body_test" in scope:
            test = scope["body_test"]
            ctx.notes.append(
                f"Magnetics {Path(scope['path']).name}: {test['tested_cells']} cells the model "
                f"cannot see are tested for a {test['body_size_m']:g} m cube magnetised "
                f"{test['magnetisation']} against the block's readings (background Matern "
                f"{test['smoothness']:g}, range {test['ranges_m'][0]:.0f} m)"
            )
    return members
