"""Config-driven geospatial exploration pipeline: one engine, many licence areas."""

import os

__version__ = "0.8.1"

# Every figure the pipeline draws is saved to a file and never shown. Left to choose, matplotlib
# takes an interactive backend where one imports (Tk on Windows), which fails in a worker thread,
# in a scheduled task without a display and in a Python whose Tk files are incomplete. A backend the
# caller set in MPLBACKEND is kept.
os.environ.setdefault("MPLBACKEND", "Agg")
