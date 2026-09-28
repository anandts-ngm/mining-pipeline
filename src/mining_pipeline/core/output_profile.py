"""Presentation scope; numerical models, provenance and scientific QA are independent."""

from enum import StrEnum


class OutputProfile(StrEnum):
    ESSENTIALS = "essentials"
    TECHNICAL = "technical"
