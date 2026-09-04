"""Isolated adapter boundary for optional QGIS Processing execution."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mining_pipeline.core import toolchain


class QgisProcessError(RuntimeError):
    """A requested QGIS Processing operation could not be executed safely."""


SUPPORTED_ALGORITHMS = frozenset(
    {
        "native:checkvalidity",
        "native:fixgeometries",
        "native:reprojectlayer",
        "native:clip",
        "native:createspatialindex",
        "native:package",
    }
)


class QgisProcessAdapter(Protocol):
    def run(self, algorithm: str, parameters: Mapping[str, str]) -> Mapping[str, object]: ...


@dataclass(frozen=True)
class SubprocessQgisProcessAdapter:
    """Optional local adapter; ordinary imports and tests never require QGIS."""

    executable: Path | None = None
    timeout_seconds: float = 600.0

    def run(self, algorithm: str, parameters: Mapping[str, str]) -> Mapping[str, object]:
        if algorithm not in SUPPORTED_ALGORITHMS:
            raise QgisProcessError(f"unsupported QGIS Processing algorithm: {algorithm}")
        executable = self.executable or toolchain.find_qgis_process()
        if executable is None:
            raise QgisProcessError("qgis_process is unavailable")
        inputs = _inputs(parameters)
        arguments = ["run", algorithm, "--json", "-"]
        process_command = toolchain.command(executable, arguments)
        try:
            completed = subprocess.run(
                process_command,
                check=False,
                capture_output=True,
                input=json.dumps({"inputs": inputs}, ensure_ascii=False),
                text=True,
                timeout=self.timeout_seconds,
                env=toolchain.subprocess_environment(executable),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise QgisProcessError("qgis_process is unavailable or timed out") from exc
        if completed.returncode != 0:
            detail = _process_error_detail(completed.stdout, completed.stderr)
            suffix = f": {detail}" if detail else ""
            raise QgisProcessError(
                f"qgis_process failed with exit status {completed.returncode}{suffix}"
            )
        try:
            payload = json.loads(completed.stdout.lstrip("\ufeff"))
        except json.JSONDecodeError as exc:
            raise QgisProcessError("qgis_process returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise QgisProcessError("qgis_process returned an unsupported result")
        return payload


def _inputs(parameters: Mapping[str, str]) -> dict[str, str]:
    inputs: dict[str, str] = {}
    for name in sorted(parameters):
        if not name or name.startswith("-"):
            raise QgisProcessError("invalid QGIS Processing parameter name")
        inputs[name] = parameters[name]
    return inputs


def _process_error_detail(stdout: str, stderr: str) -> str:
    detail = (stderr or stdout).strip()
    if not detail:
        return ""
    return " ".join(detail.split())[-1000:]
