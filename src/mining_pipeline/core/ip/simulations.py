"""DC/IP simulations with source-cache lifetimes suited to dense 3-D sensitivities."""

from __future__ import annotations

from functools import cache
from typing import Any


def _get_j_without_source_cache(simulation: Any, get_j, model, fields):
    simulation.model = model
    if getattr(simulation, "_Jmatrix", None) is None and fields is None:
        fields = simulation.fields(model)
    # Nodal RHS sources are model-independent. Jacobian assembly uses solved fields
    # and the factorization; keeping the regenerable source matrix overlaps a large J.
    simulation._q = None
    return get_j(model, f=fields)


def simulation_classes(dimension: int, *, sensitivity_mode="dense"):
    if sensitivity_mode not in ("dense", "bounded"):
        raise ValueError("sensitivity_mode must be dense or bounded")
    if dimension == 2:
        if sensitivity_mode != "dense":
            raise ValueError("Bounded sensitivities require a 3-D DC/IP simulation")
        from simpeg.electromagnetics.static import induced_polarization as ip
        from simpeg.electromagnetics.static import resistivity as dc

        return dc.Simulation2DNodal, ip.Simulation2DNodal
    if dimension != 3:
        raise ValueError("DC/IP simulation requires a 2-D or 3-D mesh")
    return _bounded_classes() if sensitivity_mode == "bounded" else _three_dimensional_classes()


@cache
def _bounded_classes():
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    from .sensitivities import BoundedSensitivityMixin

    class BoundedConductivitySimulation(BoundedSensitivityMixin, dc.Simulation3DNodal):
        pass

    # SimPEG's IP fields narrows its DC signature; this adapter inherits it unchanged.
    class BoundedChargeabilitySimulation(  # ty: ignore[invalid-method-override]
        BoundedSensitivityMixin, ip.Simulation3DNodal
    ):
        _is_ip = True

    return BoundedConductivitySimulation, BoundedChargeabilitySimulation


@cache
def _three_dimensional_classes():
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    class ConductivitySimulation(dc.Simulation3DNodal):
        def getJ(self, m, f=None):
            return _get_j_without_source_cache(self, super().getJ, m, f)

    class ChargeabilitySimulation(ip.Simulation3DNodal):
        def getJ(self, m, f=None):
            return _get_j_without_source_cache(self, super().getJ, m, f)

    return ConductivitySimulation, ChargeabilitySimulation
