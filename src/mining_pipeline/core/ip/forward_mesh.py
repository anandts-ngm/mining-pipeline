"""The mesh a joint 3-D model's potential is solved on, finer than the model's own cells at its
electrodes.

The potential of a current electrode is singular. On the model's core cells alone (25 m for
50 m electrode spacing) a reading at the nearest separations is modelled 13 % (pole-dipole) to
18 % (dipole-dipole) above uniform ground's, and an inversion explains that error with false
structure beside the electrodes. The potential is therefore solved on the same octree with the
cells at each electrode split further, and every split cell takes the value of the model cell
it lies in. The model's parameters, its regularisation, sensitivities and depths of
investigation stay on the model's own cells: only the readings are modelled more finely.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

__all__ = ["ForwardMesh", "solved_on"]


@dataclass(frozen=True, eq=False)
class ForwardMesh:
    """A refinement of a model's mesh and the model cell each of its active cells lies in.

    ``active`` marks the cells inside an active model cell, so the ground modelled is the
    model's own, cell for cell; ``parents`` gives, for each of them in order, the index among
    the model's ``model_cells`` active cells of the cell it lies in.
    """

    mesh: Any
    active: np.ndarray
    parents: np.ndarray
    model_cells: int

    @classmethod
    def nested(cls, model_mesh, model_active, mesh) -> ForwardMesh:
        """``mesh``, which must refine ``model_mesh``, tied to the model's active cells.

        A refinement only splits cells, so each of its cells lies inside one model cell and
        those inside a model cell fill it; a mesh that does not is refused, since a model cell
        would then reach ground it does not hold.
        """

        model_active = np.asarray(model_active, dtype=bool)
        parent = np.asarray(model_mesh.get_containing_cells(mesh.cell_centers)).reshape(-1)
        within = (mesh.h_gridded <= model_mesh.h_gridded[parent] * (1 + 1e-9)).all()
        filled = np.bincount(parent, weights=mesh.cell_volumes, minlength=model_mesh.n_cells)
        if not within or not np.allclose(filled, model_mesh.cell_volumes, rtol=1e-9):
            raise ValueError("the forward mesh does not refine the model's mesh")
        index = np.full(model_mesh.n_cells, -1, dtype=np.int64)
        index[model_active] = np.arange(int(model_active.sum()))
        active = model_active[parent]
        return cls(mesh, active, index[parent[active]], int(model_active.sum()))

    def inject(self, value: float):
        """The map from the model's active cells to every forward cell, ``value`` in the cells
        outside the model's ground (the air)."""

        from simpeg import maps

        return maps.InjectActiveCells(self.mesh, self.active, value) * maps.Projection(
            self.model_cells, self.parents
        )

    def identity(self) -> list[np.ndarray]:
        """The arrays a fit through this mesh is keyed on, beside the model mesh's own."""

        return [self.mesh.cell_centers, self.mesh.h_gridded, self.active]


def solved_on(mesh, active, forward: ForwardMesh | None):
    """The mesh and active cells the potential is solved on: ``forward``'s where there is one,
    else the model's own."""

    return (mesh, active) if forward is None else (forward.mesh, forward.active)
