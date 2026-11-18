"""How far a magnetic model's smoothing reaches across and down it.

SimPEG 0.25.2's least-squares regularisation weighs the model's smallness, ``alpha_s`` times
the volume integral of the model squared, against its first-order smoothness, ``alpha_x`` times
the volume integral of its squared x-derivative, and the same along y and z. With ``alpha_s``
of 1, a ``length_scale_x`` sets ``alpha_x = (length_scale_x * base_length) ** 2``, and
``base_length`` is the smallest cell edge of the whole mesh (``RegularizationMesh.base_length``,
read in the 0.25.2 source). The smoothing length in metres, ``sqrt(alpha_x / alpha_s)``, is
therefore the length scale times that one edge, whatever the size of the cells it acts on.

A scope's lengths are declared in model cells, the core cell its mesh is built from
(``numerical_inversion._mesh_resolution``), or the horizontal one in line spacings. On a mesh
whose smallest edge is that core cell a length of one cell is SimPEG's own default. Where the
ground cells are split finer (``inversion_surface_cell_m``) the smallest edge is a split cell,
and the length scale is raised by the core cell over that edge, so one cell is still one core
cell in metres and splitting the ground changes the discretisation, not the smoothing asked for.
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError

#: The settings that set a smoothing length; the sensitivity ensemble scales all of them alike.
LENGTH_SETTINGS = (
    "inversion_regularization_scale",
    "inversion_regularization_scale_horizontal",
    "inversion_regularization_scale_vertical",
    "inversion_regularization_horizontal_line_spacings",
)


def scaled(settings: CampaignSettings, factor: float) -> CampaignSettings:
    """``settings`` with every smoothing length they set multiplied by ``factor``."""

    return replace(
        settings,
        **{
            name: getattr(settings, name) * factor
            for name in LENGTH_SETTINGS
            if getattr(settings, name) is not None
        },
    )


def smoothing_lengths(settings, mesh, prepared) -> dict[str, float]:
    """The ``length_scale_x``, ``_y`` and ``_z`` a SimPEG regularisation of this fit takes."""

    scales = smoothing_record(settings, mesh, prepared)["simpeg_length_scales"]
    return {f"length_scale_{axis}": scales[axis] for axis in "xyz"}


def smoothing_record(settings, mesh, prepared) -> dict:
    """The smoothing lengths of a fit in metres and cells, and where each came from.

    ``prepared`` may carry ``model_cell_m`` (the scope's core cell) and ``line_spacing_m`` (its
    measured line spacing); without the first the mesh's smallest edge is the cell.
    """

    edge = float(np.min(mesh.edge_lengths))
    cell = float(prepared.get("model_cell_m") or edge)
    scale = _positive(settings, "inversion_regularization_scale", 1.0)
    vertical_cells = _positive(settings, "inversion_regularization_scale_vertical", scale)
    spacings = getattr(settings, "inversion_regularization_horizontal_line_spacings", None)
    if spacings is not None:
        spacing = prepared.get("line_spacing_m")
        if spacing is None or not math.isfinite(float(spacing)) or float(spacing) <= 0:
            raise MagneticCampaignError(
                "a horizontal smoothing length in line spacings needs the scope's measured "
                "line spacing"
            )
        horizontal_m = float(spacings) * float(spacing)
        horizontal_cells = None
        horizontal_basis = (
            f"inversion_regularization_horizontal_line_spacings {float(spacings):g} times the "
            f"scope's line spacing of {float(spacing):.1f} m"
        )
    else:
        horizontal_cells = _positive(settings, "inversion_regularization_scale_horizontal", scale)
        horizontal_m = horizontal_cells * cell
        horizontal_basis = (
            "inversion_regularization_scale_horizontal"
            if getattr(settings, "inversion_regularization_scale_horizontal", None) is not None
            else "inversion_regularization_scale"
        ) + f" {horizontal_cells:g} model cells"
    # A length in cells is scaled by the cell over the smallest edge, which is exactly one on
    # a mesh whose ground is not split, so the default fit keeps SimPEG's own length scales.
    ratio = cell / edge
    horizontal = horizontal_cells * ratio if horizontal_cells is not None else horizontal_m / edge
    vertical_basis = (
        "inversion_regularization_scale_vertical"
        if getattr(settings, "inversion_regularization_scale_vertical", None) is not None
        else "inversion_regularization_scale"
    ) + f" {vertical_cells:g} model cells"
    return {
        "horizontal_m": horizontal_m,
        "vertical_m": vertical_cells * cell,
        "horizontal_cells": horizontal_cells,
        "horizontal_cells_equivalent": horizontal_m / cell,
        "vertical_cells": vertical_cells,
        "horizontal_basis": horizontal_basis,
        "vertical_basis": vertical_basis,
        "model_cell_m": cell,
        "smallest_edge_m": edge,
        "simpeg_length_scales": {"x": horizontal, "y": horizontal, "z": vertical_cells * ratio},
        "reading": "smoothing length in metres = SimPEG length_scale times the mesh's smallest "
        "cell edge (SimPEG 0.25.2: alpha_x = (length_scale_x * base_length)**2 with alpha_s 1); "
        "x and y take the horizontal length, z the vertical",
    }


def _positive(settings, name: str, fallback: float | None = None) -> float:
    value = getattr(settings, name, None)
    if value is None:
        if fallback is None:
            raise MagneticCampaignError(f"{name} must be set")
        return float(fallback)
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("magnetic regularization scale must be positive and finite")
    return value
