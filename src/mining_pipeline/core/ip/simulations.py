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


def simulation_classes(dimension: int):
    if dimension == 2:
        from simpeg.electromagnetics.static import induced_polarization as ip
        from simpeg.electromagnetics.static import resistivity as dc

        return dc.Simulation2DNodal, ip.Simulation2DNodal
    if dimension != 3:
        raise ValueError("DC/IP simulation requires a 2-D or 3-D mesh")
    return _three_dimensional_classes()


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
