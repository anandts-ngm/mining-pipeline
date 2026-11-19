"""The saved views of a QGIS project: its spatial bookmarks and its map themes.

A spatial bookmark is a named extent that QGIS's Spatial Bookmarks panel zooms to. A map theme
is a named set of layers that the layer panel's theme menu shows, hiding every other layer. Both
are written as QGIS writes them itself, the bookmarks under ``<Bookmarks>`` and the themes under
``<visibility-presets>``, so the panels list them as soon as the project opens.

The module builds the XML only; ``qgis_project.write_layered_qgz`` adds it to the projects it
writes, which is why it imports nothing from that module.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Sequence
from dataclasses import dataclass
from xml.etree import ElementTree as ET

__all__ = ["QgzBookmark", "QgzTheme", "append_views"]


@dataclass(frozen=True)
class QgzBookmark:
    """A named extent, (west, south, east, north) in the project's CRS."""

    name: str
    extent: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        west, south, east, north = self.extent
        if not all(math.isfinite(value) for value in self.extent):
            raise ValueError(f"bookmark {self.name!r} needs a finite extent")
        if east <= west or north <= south:
            raise ValueError(f"bookmark {self.name!r} needs an extent of positive width and height")


@dataclass(frozen=True)
class QgzTheme:
    """A named map theme: whether it shows each layer of the project, in the order the project
    is given its layers."""

    name: str
    visible: tuple[bool, ...]


def append_views(
    project: ET.Element,
    *,
    bookmarks: Sequence[QgzBookmark],
    themes: Sequence[QgzTheme],
    layer_ids: Sequence[str],
    crs: ET.Element,
) -> None:
    """Add ``bookmarks`` and ``themes`` to ``project``, a ``<qgis>`` element whose layers have
    ``layer_ids``, in the order the project was given them. ``crs`` is the project CRS's
    ``<spatialrefsys>``; each bookmark carries a copy. Nothing is added where neither is given.

    A theme lists only the layers it shows: applying it hides every layer it does not list.
    Group states are left out, so applying a theme opens or closes no group, and checks only
    the groups that hold a layer it shows.
    """

    if bookmarks:
        element = ET.SubElement(project, "Bookmarks")
        for number, bookmark in enumerate(bookmarks, start=1):
            west, south, east, north = (str(float(value)) for value in bookmark.extent)
            corners = ((west, south), (east, south), (east, north), (west, north), (west, south))
            entry = ET.SubElement(
                element,
                "Bookmark",
                {
                    "id": f"bookmark_{number}",
                    "name": bookmark.name,
                    "group": "",
                    "extent": f"POLYGON(({', '.join(f'{x} {y}' for x, y in corners)}))",
                    "rotation": "0",
                },
            )
            entry.append(copy.deepcopy(crs))
    names = [theme.name for theme in themes]
    if len(set(names)) != len(names):
        raise ValueError(f"map themes named more than once: {sorted(names)}")
    if themes:
        element = ET.SubElement(project, "visibility-presets")
        for theme in themes:
            if len(theme.visible) != len(layer_ids):
                raise ValueError(
                    f"map theme {theme.name!r} names {len(theme.visible)} layers; the project "
                    f"holds {len(layer_ids)}"
                )
            preset = ET.SubElement(element, "visibility-preset", {"name": theme.name})
            for layer_id, shown in zip(layer_ids, theme.visible, strict=True):
                if shown:
                    ET.SubElement(preset, "layer", {"id": layer_id, "visible": "1"})
