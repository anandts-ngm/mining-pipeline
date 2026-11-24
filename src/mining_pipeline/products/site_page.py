"""The look and the two languages of the static pages the site serves beside its 3-D views: the
documents page of ``site documents`` and the area ranking's page.

A page's own words are in English and Mongolian, each phrase followed by its Mongolian on the
same line (:func:`both`); names and numbers taken from the data stay as recorded.

A page a site shelf serves says so in its head (:func:`page_head`): the shelf it belongs on and
its names by language, which ``site publish`` reads (:func:`page_marks`) to put it on that shelf
and list it in the site's manifest.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping

__all__ = ["PAGE_STYLE", "RANKING", "both", "page_head", "page_marks"]

PAGE_STYLE = (
    "body{margin:24px;background:#101418;color:#e6e6e6;font:14px/1.45 system-ui,Segoe UI,Arial}"
    "a{color:#8dd8ff}h1{font-size:20px;margin:0 0 4px}.mn{margin:0 0 12px;color:#c9d6e2}"
    "table{border-collapse:collapse;margin-top:12px}"
    "th,td{padding:6px 10px;text-align:left;vertical-align:top;"
    "border-bottom:1px solid rgba(255,255,255,.12)}"
    "th{color:#9fb4c7;font-weight:600}td.size{white-space:nowrap;text-align:right}"
    "tbody th{padding-top:18px;color:#e6e6e6;font-size:15px;"
    "border-bottom:1px solid rgba(255,255,255,.3)}"
    "small{display:block;color:#9fb4c7}code{font:12px Consolas,monospace;word-break:break-all}"
)
#: The shelf of an area ranking's page.
RANKING = "ranking"
_SHELF = "mining-pipeline:shelf"
_NAMES = "mining-pipeline:names"


def both(english: str, mongolian: str) -> str:
    """``english`` followed by its ``mongolian``, both escaped, the Mongolian marked as such."""

    return f'{html.escape(english)} <span lang="mn">· {html.escape(mongolian)}</span>'


def page_head(shelf: str, names: Mapping[str, str]) -> str:
    """The marks a page's head carries for a site: its ``shelf`` and its ``names`` by language
    (``{"en": ..., "mn": ...}``)."""

    encoded = html.escape(json.dumps(dict(names), ensure_ascii=False), quote=True)
    return (
        f'<meta name="{_SHELF}" content="{html.escape(shelf)}">\n'
        f'<meta name="{_NAMES}" content="{encoded}">\n'
    )


def page_marks(text: str) -> tuple[str | None, dict[str, str]]:
    """The shelf and names a page's head carries (:func:`page_head`); ``(None, {})`` for a page
    that carries none."""

    def meta(name: str) -> str | None:
        found = re.search(rf'<meta name="{re.escape(name)}" content="([^"]*)">', text)
        return html.unescape(found.group(1)) if found else None

    shelf = meta(_SHELF)
    names = json.loads(meta(_NAMES) or "{}")
    if not isinstance(names, dict):
        raise ValueError("a page's names must be a mapping of language to name")
    return shelf, {str(key): str(value) for key, value in names.items()}
