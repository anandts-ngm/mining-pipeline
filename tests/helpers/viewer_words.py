"""The 3-D view's dictionary (``products/viewer/scene_i18n.ts``) as Python reads it, for tests
that hold other words to the words the view shows.

The dictionary is TypeScript, which the installed pipeline never ships, so it is read from the
source: the string literals of its ``MN`` table (English key, Mongolian value) and of its
``PATTERNS`` list (English sentence with ``{0}`` slots, Mongolian sentence), comments skipped.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

DICTIONARY = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "mining_pipeline"
    / "products"
    / "viewer"
    / "scene_i18n.ts"
)

#: A comment, a quoted string or a separator of the tables, in the order the source writes them.
_TOKEN = re.compile(
    r"""//[^\n]*|/\*.*?\*/|'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|[:,\[\]{}]""", re.S
)
_ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|.)", re.S)
_ESCAPED = {"n": "\n", "t": "\t", "r": "\r", "0": "\0"}


def _decoded(literal: str) -> str:
    def one(found: re.Match[str]) -> str:
        code = found.group(1)
        if code.startswith("u") and len(code) == 5:
            return chr(int(code[1:], 16))
        return _ESCAPED.get(code, code)

    return _ESCAPE.sub(one, literal[1:-1])


def _block(source: str, opening: str) -> str:
    """The text of the table that ``opening`` begins, to the bracket that closes it."""

    start = source.index(opening) + len(opening)
    depth, closing = 1, {"{": "}", "[": "]"}[opening[-1]]
    for token in _TOKEN.finditer(source, start):
        text = token.group(0)
        if text in "{[":
            depth += 1
        elif text in "}]":
            depth -= 1
            if depth == 0 and text == closing:
                return source[start : token.start()]
    raise ValueError(f"{DICTIONARY.name}: {opening!r} is never closed")


def _strings(block: str) -> list[str]:
    return [
        _decoded(token.group(0)) for token in _TOKEN.finditer(block) if token.group(0)[0] in "'\""
    ]


@cache
def viewer_words() -> tuple[tuple[str, str], ...]:
    """Every pair of the view's dictionary, English first: the words of its ``MN`` table, then
    the sentences of its ``PATTERNS``."""

    source = DICTIONARY.read_text(encoding="utf-8")
    words = _strings(_block(source, "const MN: Record<string, string> = {"))
    patterns = _strings(_block(source, "const PATTERNS: [string, string][] = ["))
    if len(words) % 2 or len(patterns) % 2:
        raise ValueError(f"{DICTIONARY.name}: a key has no Mongolian beside it")
    return tuple(zip(words[::2], words[1::2], strict=True)) + tuple(
        zip(patterns[::2], patterns[1::2], strict=True)
    )
