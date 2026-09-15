"""Interpretation of a licence's inversion products into drill targets and reports.

Everything here reads what `magnetics process` and the IP inversion already wrote and
re-inverts nothing. The modules are orchestration over ``core.target_geometry`` and
``products.target_report``: they know the campaign folder's layout and the licence's own
facts, and nothing about runs.
"""

from mining_pipeline.core.interpretation.target_reports import (
    AreaFacts,
    TargetReportsResult,
    write_target_reports,
)
from mining_pipeline.core.interpretation.target_table import (
    TargetTableResult,
    write_target_table,
)

__all__ = [
    "AreaFacts",
    "TargetReportsResult",
    "TargetTableResult",
    "write_target_reports",
    "write_target_table",
]
