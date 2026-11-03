"""The strict record base and the hash type that sealed run records are built from."""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, StringConstraints

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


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
