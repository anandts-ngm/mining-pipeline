"""Public magnetic inversion entry points and compatibility imports."""

from mining_pipeline.core.magnetics import numerical_inversion
from mining_pipeline.core.magnetics.numerical_inversion import (
    GROUND_ELEVATION_NOTE as GROUND_ELEVATION_NOTE,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    GROUND_SCOPE_PREFIX as GROUND_SCOPE_PREFIX,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _base_cell as _base_cell,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _doi_reference as _doi_reference,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _doi_smooth_run as _doi_smooth_run,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _full_model as _full_model,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _ground_inversion_scopes as _ground_inversion_scopes,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _history as _history,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _irls_iterations as _irls_iterations,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _iterations as _iterations,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _mesh as _mesh,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _mesh_resolution as _mesh_resolution,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _off_node_planes as _off_node_planes,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _optimizer_diagnostics as _optimizer_diagnostics,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _prepare as _prepare,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _prepare_block_averaged as _prepare_block_averaged,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _regional_inversion_scopes as _regional_inversion_scopes,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _representative_parallel_line_spacing as _representative_parallel_line_spacing,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _safe_token as _safe_token,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _scalar_inversion as _scalar_inversion,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _survey as _survey,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _terrain_values as _terrain_values,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _vector_inversion as _vector_inversion,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _write_model as _write_model,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    _write_residuals as _write_residuals,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    depth_of_investigation_index as depth_of_investigation_index,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    doi_depth_summary as doi_depth_summary,
)
from mining_pipeline.core.magnetics.numerical_inversion import (
    ground_inversion_frame as ground_inversion_frame,
)
from mining_pipeline.products.magnetic_inversion import (
    _write_depth_slices as _write_depth_slices,
)
from mining_pipeline.products.magnetic_inversion import (
    _write_qgis_products as _write_qgis_products,
)
from mining_pipeline.products.magnetic_inversion import (
    _write_voxel_geopackage as _write_voxel_geopackage,
)


def run_inversions(*args, **kwargs):
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    return numerical_inversion.run_inversions(*args, render_products=_write_qgis_products, **kwargs)
