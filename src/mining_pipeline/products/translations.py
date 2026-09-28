"""Mongolian labels for the products a field team reads.

The glossary lives in ``config/glossary_mn.csv`` so a geologist can correct the wording without
touching code: one file, three columns, and the note says what each term means. Corrections there
reach every product the next time one is written.

Two scopes, because the risk is not the same in both places. A QGIS layer name is a field of its
own, so a term is substituted wherever it appears inside one, longest phrase first. The 3-D view is
a page of JavaScript, where a bare word like ``line`` or ``body`` is as likely to be an identifier
as a label, so only multi-word phrases are substituted there, and only where the page has them
quoted or between tags. Names the pipeline derives from a file name -- ``block MAG B01 MVI
Amplitude Depth 050m v01`` -- are left alone: they identify a file, and half-translating one makes
it harder to match against the folder, not easier.
"""

from __future__ import annotations

import csv
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

LANGUAGES = ("mn",)
#: Layer names the pipeline builds out of a file name; translating them helps nobody.
_FILE_DERIVED = re.compile(r"\bDepth \d+m\b|\bv01\b|block_MAG", re.I)


def glossary_path(language: str = "mn") -> Path:
    """Where the reviewable term list for ``language`` lives."""

    return Path(__file__).resolve().parents[3] / "config" / f"glossary_{language}.csv"


def load_glossary(language: str = "mn", path: Path | None = None) -> list[tuple[str, str]]:
    """``(english, mongolian)`` pairs, longest English first so a phrase beats its own words.

    Comment lines and rows with no translation yet are skipped, so a half-finished glossary
    leaves the untranslated labels in English rather than blanking them.
    """

    source = Path(path) if path is not None else glossary_path(language)
    if not source.is_file():
        raise FileNotFoundError(f"no glossary for {language!r} at {source}")
    pairs: list[tuple[str, str]] = []
    with source.open(encoding="utf-8", newline="") as handle:
        for row in csv.reader(handle):
            if not row or not row[0] or row[0].lstrip().startswith("#"):
                continue
            if row[0].strip().casefold() == "english":
                continue
            english, mongolian = row[0].strip(), (row[1].strip() if len(row) > 1 else "")
            if english and mongolian:
                pairs.append((english, mongolian))
    pairs.sort(key=lambda pair: -len(pair[0]))
    return pairs


def translate_name(text: str, glossary: list[tuple[str, str]]) -> str:
    """A layer or group name with every glossary term replaced, longest phrase first.

    Matching ignores case, because the same term is written ``susceptibility`` in one label and
    ``Susceptibility`` in the next, and Mongolian has no capital form to preserve.
    """

    if not text or _FILE_DERIVED.search(text):
        return text
    out = text
    for english, mongolian in glossary:
        out = re.sub(re.escape(english), mongolian.replace("\\", r"\\"), out, flags=re.I)
    # A term is listed in the case it reads best mid-sentence, so a name that opened with a
    # capital keeps one: a layer list of lowercase headings looks like a mistake, not a language.
    if out is not text and text[:1].isupper() and out[:1].islower():
        out = out[0].upper() + out[1:]
    return out


def translate_scene_html(html: str, glossary: list[tuple[str, str]]) -> tuple[str, int]:
    """The 3-D page with its interface phrases in Mongolian, and how many were replaced.

    Only multi-word phrases, and only where the page quotes them or wraps them in tags, so the
    substitution cannot reach a JavaScript identifier or the base64 payload.
    """

    replaced = 0
    for english, mongolian in glossary:
        if " " not in english:
            continue
        for opener, closer in (
            ("&gt;", "&lt;"),
            (">", "<"),
            (">", " <"),  # a label with a control after it: <label>Draped image <select ...>
            ("'", "'"),
            ('"', '"'),
        ):
            needle = f"{opener}{english}{closer}"
            if needle in html:
                replaced += html.count(needle)
                html = html.replace(needle, f"{opener}{mongolian}{closer}")

    # The block headings travel as data, not markup: the page is handed a title and a line of
    # facts per survey block and writes them into the sidebar, so they are translated in place.
    def _value(match: re.Match[str]) -> str:
        nonlocal replaced
        translated = translate_name(match.group(2), glossary)
        if translated != match.group(2):
            replaced += 1
        return f'"{match.group(1)}": "{translated}"'

    html = re.sub(r'"(title|facts|note)": "([^"\\]{4,400})"', _value, html)

    # Phrases the page splits around an interpolated number -- "Measured parts (74) by body ..."
    # -- never line up with a delimiter. A phrase this long, carrying a space, cannot collide with
    # an identifier or with the base64 payload, so the last pass replaces it wherever it sits.
    for english, mongolian in glossary:
        if len(english) >= 12 and " " in english and english in html:
            replaced += html.count(english)
            html = html.replace(english, mongolian)
    return html, replaced


def translate_qgis_project(source: Path, destination: Path, glossary) -> tuple[Path, int]:
    """Write ``destination``: the same project with its layer and group names in Mongolian.

    Only names are touched. Every datasource, style, extent and 3-D setting is carried over
    untouched, so the translated project opens on exactly the same data as the original.
    """

    source, destination = Path(source), Path(destination)
    with zipfile.ZipFile(source) as archive:
        inner = archive.namelist()[0]
        root = ET.fromstring(archive.read(inner).decode("utf-8"))

    renamed = 0
    for element in root.iter("layername"):
        translated = translate_name((element.text or "").strip(), glossary)
        if translated != (element.text or "").strip():
            element.text = translated
            renamed += 1
    for tag in ("layer-tree-layer", "layer-tree-group", "legendlayer", "legendgroup"):
        for element in root.iter(tag):
            name = element.get("name")
            if name:
                translated = translate_name(name, glossary)
                if translated != name:
                    element.set("name", translated)
                    renamed += 1

    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(inner, ET.tostring(root, encoding="unicode"))
    return destination, renamed


def translate_deliverables(
    directory: Path, prefix: str, *, language: str = "mn", glossary_file: Path | None = None
) -> tuple[Path, ...]:
    """Write Mongolian copies of the QGIS project and the 3-D view beside the originals.

    The English originals stay where they are: a translated copy is a second reader's version,
    not a replacement, and the provenance chain still points at the English names.
    """

    directory = Path(directory)
    glossary = load_glossary(language, glossary_file)
    written: list[Path] = []

    project = directory / f"{prefix}_Phase11_Magnetic_Interpretation.qgz"
    if project.is_file():
        target, renamed = translate_qgis_project(
            project,
            directory / f"{prefix}_Phase11_Magnetic_Interpretation_{language}.qgz",
            glossary,
        )
        written.append(target)
        print(f"  {target.name}: {renamed} name(s) translated")

    scene = directory / f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html"
    if scene.is_file():
        html, replaced = translate_scene_html(
            scene.read_text(encoding="utf-8", errors="replace"), glossary
        )
        target = directory / f"{prefix}_Phase11_Magnetic_3D_Scene_{language}_v01.html"
        target.write_text(html, encoding="utf-8")
        written.append(target)
        print(f"  {target.name}: {replaced} phrase(s) translated")

    return tuple(written)
