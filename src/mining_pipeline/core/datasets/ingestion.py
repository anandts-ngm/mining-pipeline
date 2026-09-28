"""Structured records for inputs that were discovered but could not be consumed."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class IngestFailure:
    """One real input candidate whose parsing failed."""

    source: Path
    input_kind: str
    stage: str
    error: str
    layer: str | None = None

    @classmethod
    def from_exception(
        cls,
        source: str | Path,
        *,
        input_kind: str,
        stage: str,
        error: BaseException,
        layer: str | None = None,
    ) -> IngestFailure:
        message = str(error).strip() or error.__class__.__name__
        return cls(
            source=Path(source),
            input_kind=input_kind,
            stage=stage,
            error=message,
            layer=layer,
        )

    def as_dict(self) -> dict[str, str | None]:
        """Return a JSON-ready failure record."""

        return {
            "source": str(self.source),
            "input_kind": self.input_kind,
            "stage": self.stage,
            "layer": self.layer,
            "error": self.error,
        }

    def note(self) -> str:
        """Return a concise human-readable representation for reports and QA/QC."""

        layer = f", layer {self.layer}" if self.layer is not None else ""
        return f"{self.input_kind} {self.source.name} ({self.stage}{layer}): {self.error}"
