"""One page of a package: its name and how to draw it.

Kept apart from ``sheet_package``, which writes the pages, so that a module making pages for a
package (``terms_page``) can name the type without importing the writer that calls it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Sheet:
    """One page of a package: its name and how to draw it."""

    name: str
    draw: Callable[[], Any]
