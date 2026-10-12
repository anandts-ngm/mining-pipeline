"""Validated, immutable JSON records whose identity is a hash of their own content."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, ClassVar, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.datasets.run_artifacts import (
    canonical_relative_path,
    require_regular_file_under,
    sha256_file,
)
from mining_pipeline.strict_json import load_json

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StrictRecord(BaseModel):
    """A frozen record that is validated on every construction and every reuse.

    Unvalidated construction is refused because a record's validators are what make its
    recorded facts and its sealed identity trustworthy.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        revalidate_instances="always",
        allow_inf_nan=False,
    )

    @classmethod
    def model_construct(cls, _fields_set: set[str] | None = None, **values: object) -> Self:
        del _fields_set, values
        raise TypeError("model_construct is unsupported; use validated construction")

    @classmethod
    def construct(cls, _fields_set: set[str] | None = None, **values: object) -> Self:
        del _fields_set, values
        raise TypeError("construct is unsupported; use validated construction")


class SealedIdentity(StrictRecord):
    """A record whose ``identity_field`` is the SHA-256 of its ``identity_model`` content.

    A sealed class lists this base before its identity model, as in
    ``class Record(SealedRecord, _RecordIdentity)``. That order runs the identity model's own
    validators before the seal is checked, and keeps the identity field last in the written JSON.
    The hash covers the identity model's fields exactly, so records written before this base
    existed keep validating.

    Records whose ``create`` names its parameters subclass this directly and call ``_seal``;
    :class:`SealedRecord` adds a ``create`` that accepts any identity field by keyword.
    """

    identity_model: ClassVar[type[StrictRecord]]
    identity_field: ClassVar[str]
    identity_error: ClassVar[str]

    @classmethod
    def identity_value(cls, identity: StrictRecord) -> object:
        """The value whose canonical hash is the identity; a format may narrow it."""

        return identity

    @model_validator(mode="after")
    def _verify_sealed_identity(self) -> Self:
        identity = self.identity_model.model_validate(
            self.model_dump(mode="python", exclude={self.identity_field})
        )
        if getattr(self, self.identity_field) != sha256_value(self.identity_value(identity)):
            raise ValueError(self.identity_error)
        return self

    @classmethod
    def _seal(cls, **values: object) -> Self:
        identity = cls.identity_model.model_validate(values)
        digest = sha256_value(cls.identity_value(identity))
        return cls(**identity.model_dump(mode="python"), **{cls.identity_field: digest})


class SealedRecord(SealedIdentity):
    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate the identity fields and attach the identity they hash to."""

        return cls._seal(**values)


class FileIdentity(StrictRecord):
    """The exact bytes of one file, located relative to a declared root."""

    path: str
    sha256: Sha256
    size_bytes: int = Field(ge=0)

    _portable_path = field_validator("path")(canonical_relative_path)


def file_bytes_match(path: Path, sha256: str, size_bytes: int) -> bool:
    """Whether a file still holds exactly the recorded bytes; the free size check runs first."""

    return path.stat().st_size == size_bytes and sha256_file(path) == sha256


def _regular_file(path: Path) -> tuple[str, int]:
    return sha256_file(path), path.stat().st_size


def capture_file_identity[Identity: FileIdentity](
    root: Path,
    path: Path,
    identity_type: type[Identity],
    *,
    description: str,
    require: Callable[..., Path] = require_regular_file_under,
    measure: Callable[[Path], tuple[str, int]] = _regular_file,
    **fields: object,
) -> Identity:
    """Record a contained file's relative path, hash and size."""

    safe = require(root, path, description=description)
    digest, size = measure(safe)
    relative = safe.relative_to(Path(root).absolute().resolve()).as_posix()
    return identity_type(path=relative, sha256=digest, size_bytes=size, **fields)


def verify_file_identity(
    root: Path,
    identity: FileIdentity,
    *,
    description: str,
    error: type[Exception],
    require: Callable[..., Path] = require_regular_file_under,
    measure: Callable[[Path], tuple[str, int]] = _regular_file,
) -> None:
    """Fail unless the file still holds exactly the recorded bytes."""

    safe = require(root, Path(root) / identity.path, description=description)
    if measure(safe) != (identity.sha256, identity.size_bytes):
        raise error(f"{description} bytes changed: {identity.path}")


def load_record[Record: BaseModel](
    path: Path, model: type[Record], *, error: type[Exception], message: str
) -> Record:
    """Strictly parse and validate one record, reporting any failure as ``error(message)``."""

    try:
        return model.model_validate(load_json(Path(path), label=message))
    except (OSError, ValueError) as exc:
        raise error(message) from exc


def write_record(record: BaseModel, path: Path, *, immutable: Exception | None = None) -> Path:
    """Atomically write a record as indented UTF-8 JSON.

    With ``immutable`` the file is write-once: a file already holding the same record is left as
    it is, and one holding anything else raises ``immutable`` instead of being replaced.
    """

    target = Path(path)
    payload = record.model_dump_json(indent=2) + "\n"
    if immutable is not None and target.exists():
        if target.read_text(encoding="utf-8") != payload:
            raise immutable
        return target
    atomic_bytes(target, payload.encode("utf-8"))
    return target
