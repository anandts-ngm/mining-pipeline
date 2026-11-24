"""The look and the two languages of the static pages the site serves beside its 3-D views: the
documents page of ``site documents`` and the area ranking's page.

A page's own words are in English and Mongolian, each phrase followed by its Mongolian on the
same line (:func:`both`); names and numbers taken from the data stay as recorded.
"""

from __future__ import annotations

import html

__all__ = ["PAGE_STYLE", "both"]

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


def both(english: str, mongolian: str) -> str:
    """``english`` followed by its ``mongolian``, both escaped, the Mongolian marked as such."""

    return f'{html.escape(english)} <span lang="mn">· {html.escape(mongolian)}</span>'
