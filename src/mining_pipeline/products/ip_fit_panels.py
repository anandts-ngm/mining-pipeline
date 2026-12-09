"""The six panels that show how a 2.5-D DC/IP line's models fit its readings.

Apparent resistivity and apparent chargeability, each observed, predicted by the line's models
and their misfit over the reading's uncertainty, every reading a mark of its own at its
pseudo-location (``data_marks``). The run's figure (``inversion_figures``) and the IP package's
diagnostics sheet (``ip_package_diagnostics``) draw these same panels, each on its own page, so
what a reader sees of a fit is the same in both. Nothing here computes a scientific quantity.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from mining_pipeline.products import color_ramps, data_marks

__all__ = ["MISFIT_LIMIT", "FitPanel", "FitPanels", "fit_panels"]

#: The misfit panels run from this many uncertainties below to as many above zero: a reading
#: beyond 3 is one the robust fit weighs down (``core.ip.solvers``, ``large_residuals``).
MISFIT_LIMIT = 3.0


@dataclass(frozen=True)
class FitPanel:
    """One panel: its title, its readings' values as they are coloured (log10 of apparent
    resistivity) on ``ramp`` from ``limits``, and ``scale``, the colour scale in the readings'
    own units for a colour bar."""

    title: str
    values: np.ndarray
    ramp: str
    limits: tuple[float, float]
    scale: color_ramps.ColorScale

    def colours(self) -> np.ndarray:
        return data_marks.ramp_colours(self.values, self.ramp, *self.limits)


@dataclass(frozen=True)
class FitPanels:
    """The six panels of one line in their reading order (resistivity observed, predicted and
    misfit, then the same of chargeability) and the readings' marks they share."""

    panels: tuple[FitPanel, ...]
    marks: data_marks.Marks


def fit_panels(readings) -> FitPanels:
    """The panels of a line's fitted readings (a section run's per-reading table): observed and
    predicted on one pooled 2nd-98th percentile stretch per quantity, misfit on
    +-``MISFIT_LIMIT``."""

    rho = readings["rho_a_ohm_m"].to_numpy(float)
    rho_predicted = readings["rho_a_predicted_ohm_m"].to_numpy(float)
    rho_scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("resistivity", unit="ohm-m"),
        rho,
        comparison_values=(rho_predicted,),
    )
    m = readings["m_mv_v"].to_numpy(float)
    m_predicted = readings["m_predicted_mv_v"].to_numpy(float)
    charge_scale = color_ramps.resolve_scale(
        color_ramps.quantity_style(
            "chargeability", unit="mV/V", signed=bool(np.any(np.r_[m, m_predicted] < 0))
        ),
        m,
        comparison_values=(m_predicted,),
    )
    rho_limits = (float(np.log10(rho_scale.minimum)), float(np.log10(rho_scale.maximum)))
    charge_limits = (charge_scale.minimum, charge_scale.maximum)
    panels = [
        FitPanel(title, _log10(values), rho_scale.palette, rho_limits, rho_scale)
        for title, values in (
            ("Apparent resistivity, observed (log10 ohm-m)", rho),
            ("Apparent resistivity, predicted (log10 ohm-m)", rho_predicted),
        )
    ]
    panels.append(_misfit("Resistivity misfit / uncertainty", readings, "dc_normalised_residual"))
    panels += [
        FitPanel(title, values, charge_scale.palette, charge_limits, charge_scale)
        for title, values in (
            ("Apparent chargeability, observed (mV/V)", m),
            ("Apparent chargeability, predicted (mV/V)", m_predicted),
        )
    ]
    panels.append(_misfit("Chargeability misfit / uncertainty", readings, "ip_normalised_residual"))
    marks = data_marks.pseudosection_marks(
        readings["pseudo_x_m"].to_numpy(float),
        readings["pseudo_depth_m"].to_numpy(float),
        order=readings["reading"].to_numpy() if "reading" in readings else None,
    )
    return FitPanels(tuple(panels), marks)


def _log10(values: np.ndarray) -> np.ndarray:
    return np.log10(np.where(values > 0, values, np.nan))


def _misfit(title: str, readings, column: str) -> FitPanel:
    values = readings[column].to_numpy(float)
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style(column, unit="uncertainties"),
        values,
        limits=(-MISFIT_LIMIT, MISFIT_LIMIT),
    )
    return FitPanel(title, values, scale.palette, (-MISFIT_LIMIT, MISFIT_LIMIT), scale)
