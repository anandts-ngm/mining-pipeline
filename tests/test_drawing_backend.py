"""The pipeline draws with a non-interactive backend, which a caller's own choice overrides."""

from __future__ import annotations

import os
import subprocess
import sys


def _backend(environment: dict[str, str]) -> str:
    probe = "import mining_pipeline, matplotlib.pyplot as plt; print(plt.get_backend().lower())"
    done = subprocess.run(
        [sys.executable, "-c", probe], env=environment, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def test_the_package_draws_without_an_interactive_backend() -> None:
    environment = {key: value for key, value in os.environ.items() if key != "MPLBACKEND"}
    assert _backend(environment) == "agg"


def test_a_backend_the_caller_chose_is_kept() -> None:
    environment = {key: value for key, value in os.environ.items() if key != "MPLBACKEND"}
    environment["MPLBACKEND"] = "svg"
    assert _backend(environment) == "svg"
