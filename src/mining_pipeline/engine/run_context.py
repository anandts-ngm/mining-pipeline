"""What a scientific operation reads while it runs, and what it returns to the runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from mining_pipeline.config import InputRecord, ProjectConfig


@dataclass
class RunContext:
    """The project, its input register and the run an operation writes into."""

    config: ProjectConfig
    register: list[InputRecord]
    run_id: str
    dry_run: bool = False

    @property
    def run_dir(self) -> Path:
        return self.config.runs_root / self.run_id

    def phase_dir(self, phase_id: str) -> Path:
        """The staging folder the operation of ``phase_id`` writes into.

        The runner moves it to ``phases/<phase id>`` when it seals the operation's outputs.
        """

        return self.run_dir / "staging" / phase_id


@dataclass
class PhaseResult:
    """What an operation's ``run`` returns: its outputs, messages and facts."""

    phase_id: str
    status: str = "ok"  # ok | dry-run
    outputs: list[Path] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    facts: dict[str, object] = field(default_factory=dict)
