"""Portable offline browser view of the scientific product scene."""

import html
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mining_pipeline.core.datasets.scene_transport import CONTINUES
from mining_pipeline.core.datasets.scientific_scene import compressed_geometry
from mining_pipeline.strict_json import finite_or_none

#: The viewer's JavaScript, compiled from the TypeScript beside it and committed, so rendering a
#: page never needs Node.
VIEWER = Path(__file__).parent / "viewer"

#: The scripts the page runs before its data, in order, in one script element at the top of its
#: body: the dictionary the load bar speaks in, the load bar, which the data's parts report to as
#: the page is read, and the icons, so the toolbar shows them while the data loads. They are
#: classic scripts sharing one global scope with the others.
EARLY_SCRIPTS = (
    "scene_i18n.js",
    "scene_loading.js",
    "scene_icons.js",
)

#: The order the page runs the scripts after its data in. Each defines a global (THREE,
#: SceneTools, SceneInspection, ...) that the later ones use, and scene_page.js, last, starts the
#: page. vendor_three.js is three.js and three-mesh-bvh, built from the pinned packages by
#: ``npm run vendor``, which the page draws with (scene_three.js); every page carries it, since a
#: page is one file that fetches nothing.
VIEWER_SCRIPTS = (
    "vendor_three.js",
    "scene_tools.js",
    "scene_glossary.js",
    "scene_inspection.js",
    "scene_body_characteristics.js",
    "scene_camera.js",
    "scene_shading.js",
    "scene_lines.js",
    "scene_cell_bodies.js",
    "scene_labels.js",
    "scene_minimap.js",
    "scene_toolbar.js",
    "scene_panels.js",
    "scene_drill_logs.js",
    "scene_asset_loader.js",
    "scene_site.js",
    "scene_model_cells.js",
    "scene_section.js",
    "scene_volume.js",
    "scene_clouds.js",
    "scene_search.js",
    "scene_link.js",
    "scene_linked_views.js",
    "scene_hover.js",
    "scene_body_list.js",
    "scene_guide.js",
    "scene_legend.js",
    "scene_toast.js",
    "scene_sketch.js",
    "scene_snapshot.js",
    "scene_three.js",
    "scene_page.js",
)

#: The scripts the page inlines that are not compiled from the viewer's TypeScript: three.js and
#: three-mesh-bvh as ``npm run vendor`` builds them from the pinned packages
#: (tools/vendor_three_build.mjs), which tests/test_viewer_vendor.py and CI hold equal to a fresh
#: build.
VENDORED_SCRIPTS = ("vendor_three.js",)

#: The files every page inlines, bound into the code identity of each run that renders one
#: (core/datasets/code_identity): the scripts and the notices and licences (``CREDITS``).
#: That scan reads this literal without importing the module, so it repeats the files of
#: EARLY_SCRIPTS, VIEWER_SCRIPTS and CREDITS, which alone give their order; a test holds them
#: equal.
PROVENANCE_ASSETS = (
    "viewer/scene_i18n.js",
    "viewer/scene_loading.js",
    "viewer/scene_icons.js",
    "viewer/vendor_three.js",
    "viewer/scene_tools.js",
    "viewer/scene_glossary.js",
    "viewer/scene_inspection.js",
    "viewer/scene_body_characteristics.js",
    "viewer/scene_camera.js",
    "viewer/scene_shading.js",
    "viewer/scene_lines.js",
    "viewer/scene_cell_bodies.js",
    "viewer/scene_labels.js",
    "viewer/scene_minimap.js",
    "viewer/scene_toolbar.js",
    "viewer/scene_panels.js",
    "viewer/scene_drill_logs.js",
    "viewer/scene_asset_loader.js",
    "viewer/scene_site.js",
    "viewer/scene_model_cells.js",
    "viewer/scene_section.js",
    "viewer/scene_volume.js",
    "viewer/scene_clouds.js",
    "viewer/scene_search.js",
    "viewer/scene_link.js",
    "viewer/scene_linked_views.js",
    "viewer/scene_hover.js",
    "viewer/scene_body_list.js",
    "viewer/scene_guide.js",
    "viewer/scene_legend.js",
    "viewer/scene_toast.js",
    "viewer/scene_sketch.js",
    "viewer/scene_snapshot.js",
    "viewer/scene_three.js",
    "viewer/scene_page.js",
    "viewer/NOTICE-blueprint.txt",
    "viewer/LICENSE-blueprint.txt",
    "viewer/LICENSE-three.txt",
    "viewer/LICENSE-three-mesh-bvh.txt",
    "viewer/LICENSE-meshoptimizer.txt",
)

#: The notices and licences every page carries in a comment in its head, since the page passes
#: what they cover on to whoever opens it and each licence asks that its copy go with it:
#: Blueprint's notice and its licence, the Apache License 2.0, for its icons and the values of its
#: dark theme; and the MIT licences of three.js, three-mesh-bvh and meshoptimizer (whose decoder
#: reads the page's surfaces), all three of which vendor_three.js holds.
CREDITS = (
    "NOTICE-blueprint.txt",
    "LICENSE-blueprint.txt",
    "LICENSE-three.txt",
    "LICENSE-three-mesh-bvh.txt",
    "LICENSE-meshoptimizer.txt",
)


#: The most characters one script element of the page's data holds. The scene's JSON and the
#: drill logs' are cut into parts of this size, each followed by a short script telling the load
#: bar the share of the page's bytes before it (``_READ``), which the browser runs once it has
#: read that far; the page joins the parts before it parses them. A part of a million characters
#: is about 1.4 % of a 70 MB page.
DATA_PART_CHARS = 1_000_000
#: The script after each part of the data. Its share has a fixed number of decimals, so the
#: page's size, which the shares are taken of, does not depend on them.
_READ = "<script>SceneLoading.read({share:.4f})</script>\n"
#: The script after the last of the data: the view is now prepared.
_PREPARE = "<script>SceneLoading.prepare()</script>\n"


def _inlined(names: tuple[str, ...]) -> str:
    """The viewer scripts ``names``, in order, as one text the page inlines in a single script
    element.

    Inside that element the HTML parser ends the script at the first ``</script`` in any case, and
    ``<!--`` puts it in a state where a later ``<script`` can keep it from ending at all; either
    would cut the page where the script holds it, so a script holding one is refused.
    """

    scripts = []
    for name in names:
        text = (VIEWER / name).read_text(encoding="utf-8")
        folded = text.casefold()
        for marker in ("</script", "<!--"):
            if marker in folded:
                raise ValueError(
                    f"viewer/{name} holds {marker!r}, which would cut the page it is inlined in"
                )
        scripts.append(text)
    return "\n".join(scripts)


def _credits() -> str:
    """The notices and licences (``CREDITS``) as one HTML comment.

    A comment ends at the first ``--`` followed by ``>`` and must not hold ``<!--``; no file
    holds two hyphens in a row, and a text that does is refused rather than altered.
    """

    texts = [(VIEWER / name).read_text(encoding="utf-8").strip() for name in CREDITS]
    for name, text in zip(CREDITS, texts, strict=True):
        if "--" in text or "<!" in text:
            raise ValueError(f"viewer/{name} cannot be put in an HTML comment")
    return "<!--\n" + "\n\n".join(texts) + "\n-->"


def licence_names(scene: Mapping) -> dict[str, str]:
    """The name of the scene's project (its licence, in a licence's view) in each language the
    view offers: the project in English and its own entry in the scene's translations; none for a
    scene without a project."""

    project = scene.get("project")
    if not isinstance(project, str) or not project.strip():
        return {}
    names: dict[str, str] = {"en": project.strip()}
    for language, table in (scene.get("translations") or {}).items():
        own = table.get(project) if isinstance(table, dict) else None
        if isinstance(own, str) and own.strip():
            names.setdefault(str(language), own.strip())
    return names


def _data(element: str, text: str) -> list[str | None]:
    """``text`` as script elements of ``element``'s data, each of at most ``DATA_PART_CHARS``:
    the first with ``element`` as its id, each later one continuing it, each followed by None
    where the page reports to its load bar."""

    parts = [text[at : at + DATA_PART_CHARS] for at in range(0, len(text), DATA_PART_CHARS)]
    pieces: list[str | None] = []
    for index, part in enumerate(parts or [""]):
        opening = f'id="{element}"' if index == 0 else f'{CONTINUES}="{element}"'
        pieces += [f'<script {opening} type="application/json">{part}</script>\n', None]
    return pieces


def _assemble(before: str, after: list[str | None]) -> str:
    """The page: ``before``, then the page's size in bytes (where its head gives it), then
    ``after``, each None in it the script telling the load bar the share of the page's bytes
    before that point."""

    marker = len(_READ.format(share=0).encode("utf8"))
    lengths = [marker if piece is None else len(piece.encode("utf8")) for piece in after]
    known = len(before.encode("utf8")) + sum(lengths)
    # The size counts its own digits: one more than the rest of the page's count has only where
    # adding them carries into another digit.
    digits = len(str(known))
    if len(str(known + digits)) > digits:
        digits += 1
    size = known + digits
    page, done = [before, str(size)], size - sum(lengths)
    for piece, length in zip(after, lengths, strict=True):
        page.append(_READ.format(share=done / size) if piece is None else piece)
        done += length
    return "".join(page)


@dataclass(frozen=True)
class PageData:
    """What a page holds of its scene, written once: the scene as the page carries it, its JSON
    and its drill logs' JSON. Everything else on the page comes from the code that draws it
    (:func:`scene_page`)."""

    scene: dict
    payload: str
    logs: str


def scene_page_data(scene: dict) -> PageData:
    """The data of the page of ``scene``: the scene with its surfaces compressed, as the page
    reads them, and the scene's and its drill logs' JSON."""
    from mining_pipeline.core.drilling.interval_logs import build_scene_logs
    from mining_pipeline.products.drill_style import drillhole_path, drillhole_style

    if scene.get("coordinate_mode") == "local_hole":
        if scene.get("epsg") is not None:
            raise ValueError("local hole view cannot declare a geospatial CRS")
        if not str(scene.get("coordinate_basis") or "").strip():
            raise ValueError("local hole view requires an explicit spatial assumption basis")
        if any(
            scene.get(key)
            for key in ("bodies", "geology", "terrain", "surfaces", "overlays", "boundary")
        ):
            raise ValueError(
                "local hole view cannot contain geospatial model, terrain or overlay inputs"
            )
        for hole in scene.get("drillholes", []):
            if (
                hole.get("coordinate_mode") != "local_hole"
                or not str(hole.get("path_basis") or "").strip()
            ):
                raise ValueError(
                    "local hole geometry requires its own explicit local spatial path basis"
                )
    # The page reads its surfaces with meshoptimizer's decoder alone (scene_page.ts).
    scene = compressed_geometry(scene)
    payload = json.dumps(finite_or_none(scene), allow_nan=False).replace("</", "<\\/")
    logs_payload = build_scene_logs(scene)
    style = drillhole_style(scene)
    paths = {
        str(index): path
        for index, hole in enumerate(scene.get("drillholes", []))
        if (path := drillhole_path(hole, post_m=style["collar_post_m"])) is not None
    }
    logs_payload["paths"] = {index: path["points"] for index, path in paths.items()}
    logs_payload["path_basis"] = {index: path["path_basis"] for index, path in paths.items()}
    logs_payload["unlocated_hole_indices"] = [
        index for index in range(len(scene.get("drillholes", []))) if str(index) not in paths
    ]
    logs = json.dumps(logs_payload, allow_nan=False).replace("<", "\\u003c")
    return PageData(scene, payload, logs)


def scene_page(data: PageData) -> str:
    """The page of ``data``: the viewer's template, scripts, notices and licences, the drill
    holes' and the scene's styles and the glossary, as the code reads them now, around the
    scene's data."""
    from mining_pipeline.products import glossary
    from mining_pipeline.products.color_ramps import scene_style
    from mining_pipeline.products.drill_style import drillhole_style

    style_data = json.dumps(drillhole_style(data.scene), allow_nan=False).replace("<", "\\u003c")
    scene_style_data = json.dumps(scene_style(), allow_nan=False)
    glossary_data = json.dumps(glossary.payload(), ensure_ascii=False, allow_nan=False).replace(
        "<", "\\u003c"
    )
    names = html.escape(json.dumps(licence_names(data.scene), ensure_ascii=False), quote=True)
    filled = {
        "PAGE_NAMES": names,
        "CREDITS": _credits(),
        "EARLY_JS": _inlined(EARLY_SCRIPTS),
        "VIEWER_JS": _inlined(VIEWER_SCRIPTS),
    }

    def fill(text: str) -> str:
        # One pass over the template alone, so nothing put in it is read as a placeholder.
        return re.sub(r"__([A-Z_]+)__", lambda found: filled[found[1]], text)

    before, rest = _SCENE_TEMPLATE.split("__PAGE_BYTES__")
    head, tail = rest.split("__DATA__")
    parts = [
        *_data("scene", data.payload),
        *_data("drill-log-data", data.logs),
        f'<script id="drillhole-style" type="application/json">{style_data}</script>\n',
        f'<script id="scene-style" type="application/json">{scene_style_data}</script>\n',
        # The glossary the page explains its words by (scene_glossary.ts), written as every page
        # is rendered, as the scene's style is, so a page holds the glossary of the code that
        # drew it.
        f'<script id="glossary-data" type="application/json">{glossary_data}</script>\n',
        _PREPARE,
    ]
    return _assemble(before, [fill(head), *parts, fill(tail)])


def render_scene_html(scene: dict) -> str:
    """Render existing models with shared drill symbols and source-preserving logs."""
    return scene_page(scene_page_data(scene))


#: The page around the viewer scripts. Its chrome (toolbar, action bar and panel, menus, tooltip,
#: dialog, status bar, checkboxes, sliders and lists) follows Blueprint's dark theme (Blueprint 6:
#: @blueprintjs/core 6.23.3, @blueprintjs/colors 5.1.16; viewer/NOTICE-blueprint.txt). The style
#: keeps Blueprint's palette in the ``--bp-*`` custom properties at its top and names each use of
#: it in the view's own properties after them (``--text``, ``--surface``, ``--control``, ...), so
#: every colour, size and font is set in one place. What Blueprint's style sheet computes with
#: ``color-mix`` is written as the colour it comes to, since the page's tests read the colours
#: the browser computes. Nothing of the scene changes: its colour scales, the bodies', holes' and
#: trenches' colours, the backdrop, the labels over it and the legend's swatches are the
#: pipeline's own.
#:
#: The panels share one type scale (13, 12 and 11 px, the licence's name 14), one system font,
#: the one the labels over the scene are written in, Segoe UI first since it draws Mongolian's
#: Cyrillic letters, and one tone, Blueprint's dark card semi-opaque on the slate backdrop: at
#: 92 % opaque a panel keeps its text above WCAG AA contrast (4.5:1) even over the brightest
#: ground, which a glass blur over the moving canvas would not guarantee and would cost every
#: frame. Controls are Blueprint's small size, 24 px, so the page stays as dense as it was.
#: Every control shows Blueprint's focus ring when the keyboard reaches it (``:focus-visible``).
#: The icons are Blueprint's but for two drawn in its manner (``scene_icons.ts``), each in the
#: text's colour, so the page fetches nothing; the head carries Blueprint's notice and licence in
#: a comment (``CREDITS``).
#:
#: The panels take Calcite's layout, its code none: a strip of icon buttons along the left edge
#: (``#action-bar``) opens one panel at a time in the frame beside it (``#dock``: the layer tree
#: ``#hud``, ``#legend``, the overview map ``#minimap``, the details ``#panel`` and the ranked
#: anomaly bodies ``#bodies``, scene_body_list.ts), each element
#: keeping the id the page's scripts and tests know it by (``scene_panels.ts``). Checkboxes,
#: sliders and lists stay the browser's own controls, so they keep its keyboard and screen-reader
#: behaviour, drawn as Blueprint draws its checkbox, slider and menu; a list's open choices take
#: Blueprint's menu where the browser lets a page style them (``appearance: base-select``) and
#: are the browser's own elsewhere.
#:
#: The head gives the page's own size in bytes first (``mining-pipeline:page-bytes``), which the
#: licence switcher of another page reads to measure this one's download (``scene_site.ts``).
#: The load bar (``#page-load``, ``scene_loading.ts``) and the scripts it needs come first in the
#: body, before the data, so the bar shows from the first bytes drawn; its moving parts move by
#: transform alone, which the browser animates apart from the page's own work, so they keep
#: moving while the page starts.
_SCENE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="mining-pipeline:page-bytes" content="__PAGE_BYTES__"><title>Geophysical inversion 3-D scene</title>
__CREDITS__
<style>
:root{color-scheme:dark;
 --bp-black:#111418;--bp-dark-gray-1:#1c2127;--bp-dark-gray-2:#252a31;--bp-dark-gray-3:#2f343c;--bp-dark-gray-4:#383e47;--bp-dark-gray-5:#404854;
 --bp-gray-1:#5f6b7c;--bp-gray-2:#738091;--bp-gray-3:#8f99a8;--bp-gray-4:#abb3bf;--bp-gray-5:#c5cbd3;--bp-light-gray-3:#e5e8eb;--bp-light-gray-5:#f6f7f9;--bp-white:#fff;
 --bp-blue-1:#184a90;--bp-blue-2:#215db0;--bp-blue-3:#2d72d2;--bp-blue-4:#4c90f0;--bp-blue-5:#8abbff;--bp-red-3:#cd4246;--bp-red-5:#fa999c;--bp-gold-5:#fbd065;
 --font-ui:'Segoe UI',-apple-system,BlinkMacSystemFont,Roboto,Oxygen,Ubuntu,Cantarell,'Open Sans','Helvetica Neue',sans-serif;
 --fs-title:14px;--fs-group:13px;--fs-body:12px;--fs-note:11px;
 --text:var(--bp-light-gray-5);--text-2:var(--bp-gray-5);--muted:var(--bp-gray-4);--icon:var(--bp-gray-4);--accent:var(--bp-blue-5);--danger:var(--bp-red-5);
 --surface:rgba(37,42,49,.92);--surface-solid:var(--bp-dark-gray-2);--bar:rgba(28,33,39,.94);--popover:var(--bp-dark-gray-3);--dialog:var(--bp-dark-gray-1);
 --control:#303740;--control-hover:var(--bp-dark-gray-2);--control-down:#1d2126;--control-edge:rgba(255,255,255,.1);
 --minimal-hover:rgba(95,107,124,.24);--minimal-down:rgba(95,107,124,.49);--item-hover:rgba(143,153,168,.15);--item-down:rgba(143,153,168,.3);--row-hover:rgba(95,107,124,.3);
 --pressed:var(--bp-blue-3);--pressed-hover:var(--bp-blue-2);--pressed-down:var(--bp-blue-1);--pressed-text:var(--bp-white);--pressed-edge:var(--bp-blue-4);
 --edge:rgba(255,255,255,.2);--rule:rgba(255,255,255,.1);--popover-edge:#5e6064;--focus:rgba(138,187,255,.752);
 --check-edge:var(--bp-gray-3);--track:rgba(17,20,24,.5);--handle:var(--bp-gray-4);--handle-hover:var(--bp-gray-3);--handle-down:var(--bp-gray-2);
 --map-camera:var(--bp-blue-5);--map-target:var(--bp-gold-5);--line-chip:#d8d2c4;
 --radius:4px;--control-h:24px;--rail-button:30px;
 --shadow:0 4px 6px -4px rgba(0,0,0,.5),0 10px 30px -5px rgba(0,0,0,.5);
 --shadow-popover:0 20px 25px -5px rgba(0,0,0,.3),0 10px 30px -5px rgba(0,0,0,.3);
 --shadow-control:0 1px 2px rgba(17,20,24,.2);--shadow-tooltip:0 2px 4px rgba(17,20,24,.4),0 8px 24px rgba(17,20,24,.4);
 --ease:cubic-bezier(.4,1,.75,.9);
 --toolbar-h:40px;--status-h:24px;--rail-w:40px;--gap:8px;--indent:16px}
html,body{margin:0;height:100%;background:var(--bp-black);color:var(--text);font:var(--fs-body)/1.4 var(--font-ui);font-variant-numeric:tabular-nums}
[hidden]{display:none!important}
#c{display:block;width:100vw;height:100vh}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
input[type=checkbox]{appearance:none;flex:none;width:16px;height:16px;margin:0;border-radius:var(--radius);background:transparent center/16px no-repeat;box-shadow:inset 0 0 0 1px var(--check-edge);cursor:pointer;vertical-align:-3px}
:is(label:hover>input,input:hover)[type=checkbox]{background-color:var(--item-hover)}:is(label:active>input,input:active)[type=checkbox]{background-color:var(--item-down)}
input[type=checkbox]:checked{background-color:var(--pressed);background-image:var(--icon-tick-pressed,none);box-shadow:inset 0 0 0 1px var(--control-edge)}
input[type=checkbox]:indeterminate{background-color:var(--pressed);background-image:var(--icon-minus-pressed,none);box-shadow:inset 0 0 0 1px var(--control-edge)}
:is(label:hover>input,input:hover)[type=checkbox]:indeterminate{background-color:var(--pressed-hover)}
label.switch{display:flex;align-items:center;gap:8px;min-height:20px;cursor:pointer}
label.switch>input[type=checkbox]{position:relative;width:28px;height:16px;border-radius:8px;background:var(--track);box-shadow:inset 0 0 0 1px var(--control-edge)}
label.switch>input[type=checkbox]::before{content:'';position:absolute;top:2px;left:2px;width:12px;height:12px;border-radius:50%;background:var(--handle);box-shadow:0 1px 2px rgba(17,20,24,.4);transition:left .1s var(--ease)}
label.switch>input[type=checkbox]:checked{background:var(--pressed)}label.switch>input[type=checkbox]:checked::before{left:14px;background:var(--bp-white)}
label.switch:hover>input[type=checkbox]:not(:checked){background:var(--item-down)}label.switch:hover>input[type=checkbox]:checked{background:var(--pressed-hover)}
:is(label:hover>input,input:hover)[type=checkbox]:checked{background-color:var(--pressed-hover)}:is(label:active>input,input:active)[type=checkbox]:checked{background-color:var(--pressed-down)}
input[type=range]{appearance:none;height:16px;margin:0;background:transparent;cursor:pointer}
input[type=range]::-webkit-slider-runnable-track{height:6px;border-radius:var(--radius);background:linear-gradient(to right,var(--pressed) calc(8px + (100% - 16px) * var(--fill,0)),var(--track) 0)}
input[type=range]::-webkit-slider-thumb{appearance:none;width:16px;height:16px;margin-top:-5px;border:0;border-radius:var(--radius);background:var(--handle);box-shadow:inset 0 0 0 1px var(--control-edge),0 1px 2px rgba(17,20,24,.2)}
input[type=range]:hover::-webkit-slider-thumb{background:var(--handle-hover);box-shadow:inset 0 0 0 1px var(--control-edge),0 1px 2px rgba(17,20,24,.4)}input[type=range]:active::-webkit-slider-thumb{background:var(--handle-down)}
input[type=range]::-moz-range-track{height:6px;border-radius:var(--radius);background:var(--track)}input[type=range]::-moz-range-progress{height:6px;border-radius:var(--radius);background:var(--pressed)}
input[type=range]::-moz-range-thumb{width:16px;height:16px;border:0;border-radius:var(--radius);background:var(--handle);box-shadow:inset 0 0 0 1px var(--control-edge),0 1px 2px rgba(17,20,24,.2)}
input[type=range]:hover::-moz-range-thumb{background:var(--handle-hover)}input[type=range]:active::-moz-range-thumb{background:var(--handle-down)}
scene-icon{display:block;flex:none;width:16px;height:16px}scene-icon>svg{display:block;width:100%;height:100%;fill:currentColor}
select{appearance:none;height:var(--control-h);max-width:100%;padding:0 24px 0 8px;border:1px solid var(--control-edge);border-radius:var(--radius);background:var(--control) var(--icon-double-caret-vertical,none) right 4px center/16px no-repeat;color:var(--text);font:var(--fs-body) var(--font-ui);box-shadow:var(--shadow-control);cursor:pointer}
select:hover{background-color:var(--control-hover)}
select option,select optgroup{background:var(--popover);color:var(--text)}
@supports (appearance:base-select){
select,::picker(select){appearance:base-select}
select{display:inline-flex;align-items:center;min-width:0}select::picker-icon{display:none}
:is(#toolbar,#hud,#slice-panel,#measure-panel,#volume-panel,#sketch-panel) select>button.choice{display:flex;align-items:center;flex:1;gap:0;min-width:0;height:100%;min-height:0;padding:0;border:0;border-radius:0;background:none;box-shadow:none;color:inherit;font:inherit;cursor:inherit}
select>button.choice>selectedcontent{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
::picker(select){box-sizing:border-box;max-width:min(440px,calc(100vw - 16px));max-height:min(440px,60vh);margin:4px 0;padding:4px;border:1px solid var(--popover-edge);border-radius:var(--radius);background:var(--popover);color:var(--text);box-shadow:var(--shadow-popover);overflow-y:auto}
select option{position:relative;display:block;box-sizing:border-box;min-block-size:0;padding:4px 12px 4px 32px;border-radius:var(--radius);background:none;color:var(--text);font:var(--fs-body)/20px var(--font-ui);white-space:normal;overflow-wrap:anywhere;cursor:pointer}
select option::checkmark{display:none}
select option:is(:hover,:focus-visible){background:var(--item-hover);outline-offset:-2px}
select option:checked{color:var(--accent);font-weight:600}select option:checked::before{content:'';position:absolute;left:8px;top:6px;width:16px;height:16px;background:var(--icon-small-tick,none) center/16px no-repeat}
select optgroup{padding:4px 0 0;background:none;color:var(--muted);font:600 var(--fs-note)/16px var(--font-ui)}select optgroup+optgroup{margin-top:4px;border-top:1px solid var(--rule)}
}
.button,#about button,#glossary button,#shortcuts button,#slice-panel button,#measure-panel button,#volume-panel button,#isolation button,#hud button:not([data-inspect]),#feature-inspector button,#documents-panel [role=tab]{display:inline-flex;align-items:center;gap:8px;min-height:var(--control-h);padding:0 8px;border:1px solid var(--control-edge);border-radius:var(--radius);background:var(--control);color:var(--text);font:var(--fs-body)/1.2 var(--font-ui);cursor:pointer;text-align:left;box-shadow:var(--shadow-control)}
:is(.button,#about button,#glossary button,#shortcuts button,#slice-panel button,#measure-panel button,#volume-panel button,#isolation button,#hud button:not([data-inspect]),#feature-inspector button,#documents-panel [role=tab]):hover{background:var(--control-hover);color:var(--bp-white)}
:is(.button,#about button,#glossary button,#shortcuts button,#slice-panel button,#measure-panel button,#volume-panel button,#isolation button,#hud button:not([data-inspect]),#feature-inspector button,#documents-panel [role=tab]):active{background:var(--control-down)}
:is(#hud button,#documents-panel [role=tab])[aria-pressed=true],#documents-panel [role=tab][aria-selected=true]{background:var(--pressed);border-color:var(--pressed);color:var(--pressed-text)}
:is(:is(#hud button,#documents-panel [role=tab])[aria-pressed=true],#documents-panel [role=tab][aria-selected=true]):hover{background:var(--pressed-hover)}
:is(:is(#hud button,#documents-panel [role=tab])[aria-pressed=true],#documents-panel [role=tab][aria-selected=true]):active{background:var(--pressed-down)}
#toolbar{position:fixed;left:0;right:0;top:0;height:var(--toolbar-h);display:flex;align-items:center;gap:8px;padding:0 12px;background:var(--bar);border-bottom:1px solid var(--edge);z-index:5;box-sizing:border-box;white-space:nowrap;overflow-x:auto;scrollbar-width:none}
#toolbar .lead{display:flex;align-items:center;gap:2px;min-width:0;margin-right:4px}
#toolbar-title{font-size:var(--fs-title);font-weight:600;letter-spacing:.01em;padding:0 4px 0 2px}
#toolbar-title.switchable{cursor:pointer}
#toolbar .goto{display:flex;align-items:center;gap:8px;margin-left:8px;color:var(--muted)}
#toolbar .goto select{max-width:220px}
#toolbar .search{position:relative;display:flex;align-items:center;flex:0 1 auto;width:240px;min-width:120px;margin-left:8px}
#toolbar .search scene-icon{position:absolute;left:6px;color:var(--icon);pointer-events:none}
#search{box-sizing:border-box;width:100%;height:var(--control-h);padding:0 8px 0 28px;border:0;border-radius:var(--radius);background:rgba(17,20,24,.3);box-shadow:inset 0 0 0 1px var(--edge);color:var(--text);font:var(--fs-body) var(--font-ui)}
#search::placeholder{color:var(--muted)}
#search-results{position:fixed;z-index:7;box-sizing:border-box;width:min(360px,calc(100vw - 16px));max-height:min(420px,60vh);overflow-y:auto;margin:0;padding:4px;list-style:none;background:var(--popover);border:1px solid var(--popover-edge);border-radius:var(--radius);box-shadow:var(--shadow-popover)}
#search-results [role=option]{display:flex;align-items:baseline;justify-content:space-between;gap:12px;padding:4px 8px;border-radius:var(--radius);line-height:20px;cursor:pointer}
#search-results [role=option]:hover,#search-results [role=option][aria-selected=true]{background:var(--item-hover)}
#search-results [role=option][aria-selected=true]{box-shadow:inset 0 0 0 2px var(--focus)}
#search-results .name{overflow-wrap:anywhere}#search-results small{flex:none;max-width:55%;color:var(--muted);font-size:var(--fs-note);text-align:right}
#search-results .none{padding:4px 8px;color:var(--muted)}
#toolbar .group{display:flex;align-items:center;gap:2px;padding:2px;border-radius:var(--radius);background:var(--surface-solid)}
#toolbar .spacer{flex:1 0 8px}
#toolbar button{display:inline-flex;align-items:center;justify-content:center;gap:8px;height:var(--control-h);min-width:var(--control-h);padding:0 8px;border:0;border-radius:var(--radius);background:transparent;color:var(--text);font:var(--fs-body)/1 var(--font-ui);cursor:pointer}
#toolbar button.icon,#toolbar button.letter{width:var(--control-h);padding:0}
#toolbar button.letter{font-weight:600}
#toolbar button scene-icon{color:var(--icon)}
#toolbar button:hover{background:var(--minimal-hover)}#toolbar button:hover scene-icon{color:var(--text)}
#toolbar button:active{background:var(--minimal-down)}
#toolbar button:is([aria-pressed=true],[aria-expanded=true]){background:var(--pressed);color:var(--pressed-text)}
#toolbar button:is([aria-pressed=true],[aria-expanded=true]):hover{background:var(--pressed-hover)}
#toolbar button:is([aria-pressed=true],[aria-expanded=true]):active{background:var(--pressed-down)}
#toolbar button:is([aria-pressed=true],[aria-expanded=true]) scene-icon{color:inherit}
#action-bar{position:fixed;left:0;top:var(--toolbar-h);bottom:var(--status-h);z-index:5;width:var(--rail-w);display:flex;flex-direction:column;align-items:center;gap:4px;padding:5px 0;box-sizing:border-box;background:var(--bar);border-right:1px solid var(--edge);overflow-y:auto;scrollbar-width:none}
#action-bar button,#dock-close{display:flex;flex:none;align-items:center;justify-content:center;width:var(--rail-button);height:var(--rail-button);padding:0;border:0;border-radius:var(--radius);background:transparent;color:var(--icon);cursor:pointer}
#dock-close{width:var(--control-h);height:var(--control-h)}
:is(#action-bar button,#dock-close):hover{background:var(--minimal-hover);color:var(--text)}:is(#action-bar button,#dock-close):active{background:var(--minimal-down)}
#action-bar button[aria-expanded=true]{background:var(--pressed);color:var(--pressed-text)}
#action-bar button[aria-expanded=true]:hover{background:var(--pressed-hover)}#action-bar button[aria-expanded=true]:active{background:var(--pressed-down)}
#dock{position:fixed;left:calc(var(--rail-w) + var(--gap));top:calc(var(--toolbar-h) + var(--gap));z-index:3;display:flex;flex-direction:column;max-height:calc(100vh - var(--toolbar-h) - var(--status-h) - 2 * var(--gap));background:var(--surface);border:1px solid var(--edge);border-radius:var(--radius);box-shadow:var(--shadow);box-sizing:border-box}
#dock .dock-header{flex:none;display:flex;align-items:center;gap:8px;min-height:36px;padding:0 6px 0 12px;border-bottom:1px solid var(--rule)}
#dock-title{flex:1;min-width:0;margin:0;font-size:var(--fs-group);font-weight:600;overflow-wrap:anywhere}
#hud,#legend,#minimap,#panel,#bodies{flex:0 1 auto;min-height:0;box-sizing:border-box;overflow:auto}
#tooltip{position:fixed;left:0;top:0;z-index:9;max-width:280px;display:flex;align-items:baseline;gap:8px;padding:4px 8px;border-radius:var(--radius);background:var(--bp-light-gray-3);color:var(--bp-dark-gray-5);font:var(--fs-body)/16px var(--font-ui);box-shadow:var(--shadow-tooltip);white-space:normal}
#hover-card{position:fixed;left:0;top:0;z-index:8;max-width:300px;padding:6px 10px;border:1px solid var(--popover-edge);border-radius:var(--radius);background:var(--popover);color:var(--text);font:var(--fs-note)/1.4 var(--font-ui);box-shadow:var(--shadow-popover);pointer-events:none}
#hover-card b{display:block;font-size:var(--fs-body);font-weight:600;overflow-wrap:anywhere}#hover-card small{display:block;color:var(--muted)}
#hover-card dl{display:grid;grid-template-columns:auto minmax(0,1fr);gap:1px 8px;margin:4px 0 0}#hover-card dt{color:var(--muted)}#hover-card dd{margin:0;overflow-wrap:anywhere}
#hover-card ol.under{margin:6px 0 0;padding:4px 0 0 18px;border-top:1px solid var(--popover-edge);color:var(--muted)}#hover-card ol.under li{overflow-wrap:anywhere}#hover-card ol.under li[aria-current]{color:var(--text);font-weight:600}#hover-card small.hint{margin-top:2px}
#tooltip kbd{flex:none;min-width:8px;padding:0 4px;border-radius:var(--radius);background:var(--bp-white);color:var(--bp-gray-1);font:600 var(--fs-note)/16px var(--font-ui);text-align:center;box-shadow:0 0 0 1px rgba(17,20,24,.1),0 1px 3px rgba(17,20,24,.1)}
#licence-menu,#snapshot-menu,#documents-panel,#context-menu{background:var(--popover);border:1px solid var(--popover-edge);box-shadow:var(--shadow-popover)}
#licence-menu{position:fixed;top:var(--toolbar-h);left:12px;min-width:200px;padding:4px;border-radius:0 0 var(--radius) var(--radius);z-index:7}
#licence-menu a{position:relative;display:block;padding:4px 12px 4px 32px;border-radius:var(--radius);color:var(--text);text-decoration:none;white-space:nowrap;font-size:var(--fs-group);line-height:20px}
#licence-menu a:hover,#licence-menu a:focus-visible{background:var(--item-hover)}
#licence-menu a:focus-visible{outline-offset:-2px}
#licence-menu a[aria-current=page]{color:var(--accent);font-weight:600}#licence-menu a[aria-current=page]::before{content:'';position:absolute;left:8px;top:6px;width:16px;height:16px;background:var(--icon-small-tick,none) center/16px no-repeat}
#documents-panel{position:fixed;top:var(--toolbar-h);right:12px;width:min(440px,calc(100vw - 24px));max-height:calc(100vh - 100px);overflow:auto;padding:8px 0;border-radius:0 0 var(--radius) var(--radius);z-index:7;box-sizing:border-box;display:flex;flex-direction:column}
#documents-panel h2{font-size:var(--fs-group);font-weight:600;margin:0 12px 8px}#documents-panel ul{list-style:none;margin:0;padding:0}
#documents-panel .tabs{display:flex;flex-wrap:wrap;gap:4px;margin:0 12px 8px}
#documents-panel [role=tab] small{color:var(--muted)}#documents-panel [role=tab][aria-selected=true] small{color:var(--pressed-text)}
#documents-panel [role=tabpanel]{min-height:0;overflow-y:auto}
#documents-panel a.document{display:flex;justify-content:space-between;gap:12px;padding:4px 12px;color:var(--text);text-decoration:none;overflow-wrap:anywhere}
#documents-panel a.document:hover,#documents-panel a.document:focus-visible{background:var(--item-hover)}#documents-panel a.document:focus-visible{outline-offset:-2px}#documents-panel a.document small{color:var(--muted);white-space:nowrap}
#documents-panel a.all{display:block;margin:8px 12px 0;color:var(--accent)}
#slice-panel,#measure-panel,#volume-panel,#isolation{background:var(--surface);border:1px solid var(--edge);border-radius:var(--radius);box-shadow:var(--shadow);box-sizing:border-box}
#hud,#panel,#legend,#bodies{scrollbar-width:thin;scrollbar-color:var(--edge) transparent}
#hud{width:330px;padding:2px 12px 8px;overflow-wrap:anywhere}
#hud details{padding-left:var(--indent)}
#hud summary,#legend summary,#panel summary,#about summary{display:flex;align-items:center;cursor:pointer;list-style:none;border-radius:var(--radius)}
#hud summary::-webkit-details-marker,#legend summary::-webkit-details-marker,#panel summary::-webkit-details-marker,#about summary::-webkit-details-marker{display:none}
#hud summary::before,#legend summary::before,#panel summary::before,#about summary::before{content:'';flex:0 0 var(--indent);align-self:stretch;min-height:16px;background:var(--icon-caret-right,none) center/16px no-repeat;transition:transform .1s var(--ease)}
:is(#hud,#legend,#panel,#about) details[open]>summary::before{transform:rotate(90deg)}
#hud summary{margin-left:calc(-1 * var(--indent))}
:is(#hud,#legend,#panel) summary:hover{color:var(--bp-white)}
#hud>details{border-top:1px solid var(--rule)}#hud>details:first-of-type{border-top:0}
#hud>details>summary{padding:8px 0;font-size:var(--fs-group);font-weight:600}
#hud>details[open]>summary{padding-bottom:4px}
#hud>details[open]{padding-bottom:6px}
#hud details.method-group>summary{padding:4px 0;font-weight:600;color:var(--text-2)}
#hud details:is(.area-group,.level-group)>summary{padding:4px 0;font-weight:400}#hud details.band-group>summary{padding:4px 0;font-weight:600;color:var(--text-2)}
#hud .tree-filter{position:sticky;top:-2px;z-index:1;display:flex;align-items:center;margin:0 -12px 4px;padding:8px 12px;background:var(--surface-solid);border-bottom:1px solid var(--rule)}
#hud .tree-filter scene-icon{position:absolute;left:18px;color:var(--icon);pointer-events:none}
#hud #layer-filter{box-sizing:border-box;width:100%;height:var(--control-h);padding:0 8px 0 28px;border:0;border-radius:var(--radius);background:rgba(17,20,24,.3);box-shadow:inset 0 0 0 1px var(--edge);color:var(--text);font:var(--fs-body) var(--font-ui)}
#hud #layer-filter::placeholder{color:var(--muted)}#hud .filtered-out{display:none!important}
#hud .non-ideal{display:flex;flex-direction:column;align-items:center;gap:8px;padding:24px 8px;color:var(--muted);text-align:center}#hud .non-ideal[hidden]{display:none}
#hud .non-ideal scene-icon{width:48px;height:48px;color:var(--icon);opacity:.6}#hud .non-ideal b{color:var(--text);font-size:var(--fs-group);font-weight:600}
#hud .layer-row{position:relative;display:flex;align-items:flex-start;flex-wrap:wrap;column-gap:4px}#hud .layer-row>label{flex:1 1 0;min-width:0}
#hud .row-actions{position:absolute;top:0;right:0;display:flex;opacity:0;background:var(--surface-solid);border-radius:var(--radius)}#hud :is(.layer-row,.row):is(:hover,:focus-within)>.row-actions,#hud .row-actions:has([aria-pressed=true],[aria-expanded=true]){opacity:1}
@media (hover:none){#hud .row-actions{position:static;flex:none;opacity:1}}
#hud .row-actions button{width:24px;height:24px;min-height:0;padding:4px;border:0;border-radius:var(--radius);background:none;box-shadow:none;color:var(--icon)}
#hud .row-actions button:hover{background:var(--minimal-hover);color:var(--text)}#hud .row-actions button:is([aria-pressed=true],[aria-expanded=true]){background:var(--pressed);color:var(--pressed-text)}
#hud [data-load=loading]>label::after{content:'';display:inline-block;width:10px;height:10px;margin-left:6px;vertical-align:-1px;border:2px solid var(--bp-gray-1);border-top-color:var(--bp-gray-4);border-radius:50%;animation:layer-spin .8s linear infinite}
#hud [data-load=error]>label{color:var(--danger)}@keyframes layer-spin{to{transform:rotate(1turn)}}@media (prefers-reduced-motion:reduce){#hud [data-load=loading]>label::after{animation-duration:3s}}
#hud .tree-note{padding:2px 0 6px 24px;color:var(--muted);font-size:var(--fs-note)}#hud .layer-alpha{flex:1 0 100%;display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;column-gap:8px;padding:2px 0 4px 24px;color:var(--muted);font-size:var(--fs-note)}#hud .layer-alpha[hidden]{display:none}
#hud summary>input[data-group-switch]{flex:none;margin:0 8px 0 0}#hud summary>.title{flex:1 1 auto;min-width:0}
#hud summary[data-count]::after{content:attr(data-count);flex:none;margin-left:8px;color:var(--muted);font-size:var(--fs-note);font-weight:400;font-variant-numeric:tabular-nums}
#hud .row{position:relative;display:flex;align-items:center;flex-wrap:wrap;gap:4px 8px;min-height:24px}
#hud .row>label{flex:1 1 auto;min-width:0}#hud .row>label:has(>input[type=checkbox]:only-child){flex:none}
#hud label{display:block}
#hud label:has(>input[type=checkbox]:first-child){display:grid;grid-template-columns:16px minmax(0,1fr);column-gap:8px;align-items:start;padding:3px 0;cursor:pointer}
#hud label:has(>input[type=checkbox]:first-child):has(>.sw){grid-template-columns:16px 12px minmax(0,1fr)}
#hud label:has(>input[type=checkbox]:first-child)>:not(input,.sw){grid-column:-2}
#hud label:has(>input[type=checkbox]:only-child){display:block;padding:0}
#hud label>input[type=checkbox]{vertical-align:top}
#hud label:has(>select){display:grid;gap:4px;padding:4px 0;color:var(--muted);font-size:var(--fs-note)}
#hud label:has(>input[type=range]){display:grid;grid-template-columns:minmax(0,1fr) 120px;align-items:center;column-gap:8px;padding:4px 0}
#hud input[type=range]{width:100%;margin:0}
#hud select{width:100%}
#hud .sw,#legend .sw,#panel .sw{display:inline-block;flex:none;width:12px;height:12px;margin-top:2px;border-radius:3px;box-shadow:inset 0 0 0 1px rgba(255,255,255,.18);vertical-align:-1px}
#legend .sw.glow{box-shadow:0 0 6px 1px var(--glow),inset 0 0 0 1px rgba(255,255,255,.35)}
#legend .sw.line{--bar:linear-gradient(var(--dash),var(--dash));background:var(--bar) 0 50%/100% 1.5px no-repeat}
#legend .sw.line.dashed{background:linear-gradient(90deg,var(--dash) 0 5px,transparent 0) 0 50%/8px 1.5px repeat-x}
#legend .sw.line.ticked{background:linear-gradient(90deg,transparent 1.25px,var(--dash) 0 2.75px,transparent 0) 0 50%/4px 7px repeat-x,var(--bar) 0 50%/100% 1.5px no-repeat}
#legend .sw.line.stepped{background:var(--bar) 0 3px/7px 1.5px no-repeat,var(--bar) 5.5px 3px/1.5px 6px no-repeat,var(--bar) 100% 7.5px/6.5px 1.5px no-repeat}
#legend .sw.line.chip{background-color:var(--line-chip)}
#legend .sw.icon{box-shadow:none;border-radius:0;background:var(--icon);-webkit-mask:var(--icon-image) center/12px no-repeat;mask:var(--icon-image) center/12px no-repeat}
#hud .proposed-hole,#hud .trench-cloud{padding-left:24px}#hud .proposed-hole .sw{margin:0}
#hud small,#legend small{color:var(--muted);font-size:var(--fs-note)}
#hud label.shell small{display:block;margin-top:1px}
#hud button[data-inspect]{padding:0;border:0;border-radius:2px;background:none;color:var(--accent);font:inherit;cursor:pointer;text-align:left;text-decoration:underline transparent;text-underline-offset:2px}
#hud button[data-inspect]:hover{text-decoration-color:currentColor}
#hud .grp,#about .grp,#glossary .grp{display:flex;align-items:center;gap:8px;margin:10px 0 3px;color:var(--muted);font-size:var(--fs-note);font-weight:600;letter-spacing:.02em}
#hud .grp::after,#about .grp::after,#glossary .grp::after{content:'';flex:1;height:1px;background:var(--rule)}
#hud .grpnote{margin:2px 0 4px;color:var(--muted);font-size:var(--fs-note);overflow-wrap:anywhere}
#hud .grpnote b{display:block;margin-top:6px;color:var(--text-2);font-weight:600}
#hud [role=status]:empty{display:none}
#hud #layer-status{position:sticky;bottom:-8px;margin:6px -12px -8px;padding:6px 12px;background:var(--surface-solid);border-top:1px solid var(--rule)}
#hud a{color:var(--accent)}#hud .link{display:block;margin:8px 0}
#drill-log-legend{margin:6px 0;font-size:var(--fs-note)}#drill-log-channel{margin-top:4px}
#legend{width:300px;padding:0 12px 10px;font-size:var(--fs-body)}
#legend .note{margin-top:8px;color:var(--muted);font-size:var(--fs-note)}
#legend .entry{margin:8px 0 0}#legend .entry:has(>b){margin-top:10px}
#legend .entry>b{display:block;margin-bottom:3px;font-weight:600}
#legend :is(.entry,.entry>div):has(>.sw:first-child){display:grid;grid-template-columns:12px minmax(0,1fr);column-gap:8px;align-items:start;margin:2px 0}
#legend :is(.entry,.entry>div):has(>.sw:first-child)>:not(.sw){grid-column:2}
#legend :is(.entry,.entry>div):has(>.sw+.sw){display:flex;flex-wrap:wrap;align-items:flex-start;column-gap:6px}
#legend #legend-marks>div:has(>.sw+.sw){display:grid;grid-template-columns:repeat(3,12px) minmax(0,1fr);column-gap:6px}
#legend #legend-marks>div>:not(.sw){grid-column:-2}
#legend .sw{margin-right:0}
#legend .ramp{height:10px;margin:6px 0 4px;border-radius:3px;box-shadow:inset 0 0 0 1px rgba(255,255,255,.15)}
#legend .scale-bar{margin:4px 0 6px}#legend .scale-bar .ramp{position:relative;margin:2px 0 0}
#legend .scale-levels{position:relative;height:18px}
#legend .scale-levels>.level{position:absolute;bottom:0;width:1px;height:5px;margin-left:-.5px;background:var(--text-2)}
#legend .scale-levels>.level>span{position:absolute;bottom:6px;left:0;transform:translateX(-50%);color:var(--text-2);font-size:var(--fs-note);line-height:12px;white-space:nowrap}
#legend .scale-levels>.level.start>span{transform:none}#legend .scale-levels>.level.end>span{transform:translateX(-100%)}
#legend .scale-levels>.level.marked{width:2px;margin-left:-1px;background:var(--text)}#legend .scale-levels>.level.marked>span{color:var(--text);font-weight:600}
#legend .scale-marker{position:absolute;top:-3px;bottom:-3px;width:2px;margin-left:-1px;border-radius:1px;background:var(--bp-white);box-shadow:0 0 0 1px var(--bp-black)}
#legend .scale-decades{position:relative;height:16px;margin-top:1px}
#legend .scale-decades>span{position:absolute;top:4px;transform:translateX(-50%);color:var(--muted);font-size:var(--fs-note);line-height:12px;white-space:nowrap}
#legend .scale-decades>span::before{content:'';position:absolute;left:50%;top:-4px;width:1px;height:3px;background:var(--muted)}
#legend .scale-decades>span.start{transform:none}#legend .scale-decades>span.start::before{left:0}
#legend .scale-decades>span.end{transform:translateX(-100%)}#legend .scale-decades>span.end::before{left:auto;right:0}
#legend .range{color:var(--text-2);font-size:var(--fs-note);overflow-wrap:anywhere}
#legend details{margin-top:4px}#legend details>summary{font-size:var(--fs-note);color:var(--muted)}
#legend:has(table.classes){width:min(480px,46vw)}
#legend table.classes{border-collapse:collapse;margin:4px 0}#legend table.classes th,#legend table.classes td{padding:1px 6px 1px 0;text-align:left;font-weight:400;vertical-align:top}
#legend table.classes td{white-space:nowrap}#legend table.classes td:nth-child(n+3),#legend table.classes th:nth-child(n+3){text-align:right}#legend table.classes th{color:var(--muted);font-size:var(--fs-note)}
#legend .entry.ghost{opacity:.45}
#legend-layers>:is(.legend-item,.entry){margin:8px 0 0;padding:8px 10px;background:var(--bp-dark-gray-3);border-radius:var(--radius);box-shadow:inset 0 0 0 1px var(--edge)}
#legend-layers>.legend-item>.entry{margin:0}
#legend-layers>.legend-item>.entry>b:first-child,#legend-layers>.entry>b:first-child{margin:-8px -10px 8px;padding:7px 10px;border-bottom:1px solid var(--rule);font-size:var(--fs-group)}
#legend .legend-item{cursor:pointer}#legend .legend-item:hover{background:var(--bp-dark-gray-4)}#legend .legend-item:focus-visible{outline-offset:-2px}
#legend .legend-item.off>.entry{opacity:.45}#legend .legend-item.off>.entry>b{text-decoration:line-through}
#legend #legend-away{margin-top:10px}#legend #legend-layers>.entry{margin-top:8px}
#legend-actions{margin-top:8px}
#compass{position:fixed;right:12px;bottom:calc(var(--status-h) + 12px);display:flex;flex-direction:column;align-items:flex-end;gap:4px;pointer-events:none;z-index:2;color:var(--text);font:var(--fs-note)/1.2 var(--font-ui);text-shadow:0 0 2px rgba(9,12,16,.95),0 0 5px rgba(9,12,16,.7)}
#compass svg{width:44px;height:44px}
#scale-bar{height:5px;border:1px solid var(--text);border-top:0;background:linear-gradient(to right,var(--text) 50%,transparent 50%);box-shadow:0 0 3px rgba(9,12,16,.8)}
#minimap{padding:12px}
#minimap canvas{display:block;border-radius:var(--radius);background:rgba(17,20,24,.3);cursor:crosshair}
#minimap .note{max-width:200px;margin-top:6px;color:var(--muted);font-size:var(--fs-note)}
#tool-panels{position:fixed;left:calc((var(--free-left,0px) + 100vw) / 2);transform:translateX(-50%);top:calc(var(--toolbar-h) + 8px);z-index:4;display:flex;flex-direction:column;align-items:center;gap:8px;pointer-events:none}
#tool-panels>*{pointer-events:auto}
#slice-panel,#measure-panel,#volume-panel{min-width:340px;padding:8px 12px}
#slice-panel label,#measure-panel label,#volume-panel label{display:grid;grid-template-columns:96px minmax(140px,1fr) minmax(64px,max-content);align-items:center;gap:8px;margin:4px 0}
#slice-panel label>span,#measure-panel label>span,#volume-panel label>span{text-align:right;color:var(--text-2)}
#slice-panel button,#measure-panel button,#volume-panel button{margin:4px 4px 0 0}
:is(#measure-panel,#volume-panel)>b{font-size:var(--fs-group)}#measure-panel #measure-prompt{margin:6px 0;color:var(--muted)}
:is(#measure-panel,#volume-panel) dl{display:grid;grid-template-columns:140px 1fr;gap:3px 12px;margin:8px 0 0}:is(#measure-panel,#volume-panel) dt{color:var(--muted)}:is(#measure-panel,#volume-panel) dd{margin:0}
:is(#slice-panel,#volume-panel) .note,#volume-basis{margin:6px 0;max-width:440px;color:var(--muted)}#volume-presets{display:flex;flex-wrap:wrap}
#volume-presets button[aria-pressed=true]{background:var(--pressed);border-color:var(--pressed);color:var(--pressed-text)}
#sketch-panel{position:fixed;right:12px;top:calc(var(--toolbar-h) + 8px);z-index:4;width:400px;max-width:calc(100vw - 24px);max-height:calc(100vh - var(--toolbar-h) - var(--status-h) - 100px);overflow-y:auto;padding:8px 12px;background:var(--surface);border:1px solid var(--edge);border-radius:var(--radius);box-shadow:var(--shadow);box-sizing:border-box}
#sketch-panel .head,#sketch-panel .actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:6px 0}#sketch-panel .head>b{flex:1;font-size:var(--fs-group)}#sketch-panel #sketch-prompt{margin:6px 0;color:var(--muted)}
#sketch-panel label{display:grid;grid-template-columns:112px minmax(0,1fr);align-items:center;gap:8px;margin:4px 0}#sketch-panel label.angle{grid-template-columns:112px minmax(0,1fr) 72px 14px}#sketch-panel label.angle>span{color:var(--text-2)}
#sketch-panel input:is([type=text],[type=number]){box-sizing:border-box;width:100%;min-width:0;height:var(--control-h);padding:0 8px;border:0;border-radius:var(--radius);background:rgba(17,20,24,.3);box-shadow:inset 0 0 0 1px var(--edge);color:var(--text);font:var(--fs-body) var(--font-ui)}
#sketch-panel dl{display:grid;grid-template-columns:112px minmax(0,1fr);gap:3px 8px;margin:8px 0 0}#sketch-panel dt{color:var(--muted)}#sketch-panel dd{margin:0}
#sketch-panel table{width:100%;margin:8px 0 0;border-collapse:collapse;font-size:var(--fs-note)}#sketch-panel th{color:var(--muted);font-weight:400;text-align:left}#sketch-panel :is(th,td){padding:3px 8px 3px 0;border-bottom:1px solid var(--rule);vertical-align:top}#sketch-panel td+td{white-space:nowrap}
#sketch-panel .note{margin:8px 0 0;color:var(--muted);font-size:var(--fs-note)}#sketch-panel #sketch-verdict{margin:10px 0 0}#sketch-panel #sketch-verdict:empty{display:none}#sketch-panel button:disabled{opacity:.5;cursor:not-allowed}
#about{max-width:720px;max-height:80vh;padding:16px 20px;background:var(--dialog);color:var(--text);border:1px solid var(--edge);border-radius:var(--radius);box-shadow:var(--shadow-popover);font:var(--fs-body)/1.5 var(--font-ui)}
#about::backdrop{background:rgba(17,20,24,.7)}#about h2{font-size:var(--fs-title);font-weight:600;margin:0 0 8px}#about .grpnote{margin:0 0 8px;color:var(--text-2)}#about .grpnote b{color:var(--text)}
#about .credits{color:var(--muted)}
#glossary{width:min(640px,calc(100vw - 48px));max-height:80vh;box-sizing:border-box;padding:16px 20px;overflow:hidden;background:var(--dialog);color:var(--text);border:1px solid var(--edge);border-radius:var(--radius);box-shadow:var(--shadow-popover);font:var(--fs-body)/1.5 var(--font-ui)}
#glossary::backdrop{background:rgba(17,20,24,.7)}#glossary h2{font-size:var(--fs-title);font-weight:600;margin:0 0 8px}
#glossary .callout{margin:0 0 8px;padding:8px 10px;border-radius:var(--radius);background:rgba(143,153,168,.15);color:var(--text)}
#glossary[open]{display:flex;flex-direction:column}#glossary-list{flex:1 1 auto;min-height:0;overflow:auto}
#glossary-search{box-sizing:border-box;flex:none;width:100%;height:var(--control-h);margin:0 0 4px;padding:0 8px;border:0;border-radius:var(--radius);background:rgba(17,20,24,.3);box-shadow:inset 0 0 0 1px var(--edge);color:var(--text);font:var(--fs-body) var(--font-ui)}
#glossary details{border-bottom:1px solid var(--rule)}#glossary summary{padding:4px 0;cursor:pointer;list-style:none}#glossary summary::-webkit-details-marker{display:none}
#glossary summary small{color:var(--muted)}#glossary .glossary-what{display:block;color:var(--text-2)}
#glossary .tag{display:inline-flex;padding:0 6px;border-radius:var(--radius);background:var(--bp-gray-1);color:var(--bp-light-gray-5);font-size:var(--fs-note)}
#glossary dl{margin:0 0 6px}#glossary dt{color:var(--muted);font-weight:600}#glossary dd{margin:0 0 4px}#glossary-close{flex:none;align-self:flex-start;margin-top:8px}
.term{text-decoration:underline dotted;text-decoration-thickness:1px;text-underline-offset:2px;cursor:help}.term[data-open]{cursor:pointer}
/* A label's halo is a text shadow, which Chrome draws under a text decoration too, blurring every dot of it again
   each frame the labels are written; a dotted border is drawn without it (Buduunkhad's view: 300 ms a frame, 24 without). */
#labels .term{text-decoration:none;border-bottom:1px dotted currentColor}
#hover-card p.meaning{margin:4px 0 0;color:var(--text-2)}
#shortcuts{width:min(440px,calc(100vw - 48px));max-height:80vh;box-sizing:border-box;padding:16px 20px;background:var(--dialog);color:var(--text);border:1px solid var(--edge);border-radius:var(--radius);box-shadow:var(--shadow-popover);font:var(--fs-body)/1.5 var(--font-ui)}
#shortcuts::backdrop{background:rgba(17,20,24,.7)}#shortcuts h2{font-size:var(--fs-title);font-weight:600;margin:0 0 8px}
#shortcuts .grp{display:flex;align-items:center;gap:8px;margin:12px 0 4px;color:var(--muted);font-size:var(--fs-note);font-weight:600;letter-spacing:.02em}#shortcuts .grp::after{content:'';flex:1;height:1px;background:var(--rule)}
#shortcuts .hotkey{display:flex;align-items:center;justify-content:space-between;gap:16px;min-height:30px}#shortcuts .combo{display:flex;flex:none;gap:4px}
#shortcuts kbd{display:inline-flex;align-items:center;justify-content:center;min-width:24px;height:24px;box-sizing:border-box;padding:0 6px;border-radius:var(--radius);background:var(--bp-dark-gray-3);color:var(--text-2);font:var(--fs-body)/1 var(--font-ui);box-shadow:inset 0 0 0 1px var(--edge),0 1px 1px rgba(17,20,24,.4)}
#shortcuts button{margin-top:12px}#shortcuts button+button{margin-left:8px}
#about-close{margin-top:8px}#about #about-guide{margin:8px 0 0 8px}
#guide{position:fixed;right:12px;top:calc(var(--toolbar-h) + 12px);z-index:6;width:min(380px,calc(100vw - var(--rail-w) - 24px));max-height:calc(100vh - var(--toolbar-h) - var(--status-h) - 24px);overflow-y:auto;box-sizing:border-box;padding:12px 16px;background:var(--dialog);color:var(--text);border:1px solid var(--edge);border-radius:var(--radius);box-shadow:var(--shadow-popover);font:var(--fs-body)/1.5 var(--font-ui)}
#guide .guide-header{display:flex;align-items:flex-start;gap:8px}#guide h2{flex:1;margin:0;font-size:var(--fs-title);font-weight:600}
#guide-close{display:flex;flex:none;align-items:center;justify-content:center;width:var(--control-h);height:var(--control-h);padding:0;border:0;border-radius:var(--radius);background:transparent;color:var(--icon);cursor:pointer}#guide-close:hover{background:var(--minimal-hover);color:var(--text)}#guide-close:active{background:var(--minimal-down)}
#guide dl{margin:8px 0 0}#guide dt{font-weight:600}#guide dd{margin:0 0 8px;color:var(--text-2)}
#guide .guide-footer{display:flex;align-items:center;justify-content:flex-end;gap:8px;margin-top:4px}#guide .guide-step{flex:1;color:var(--muted);font-size:var(--fs-note)}
#guide .guide-footer button{display:inline-flex;align-items:center;min-height:var(--control-h);padding:0 8px;border:1px solid var(--control-edge);border-radius:var(--radius);background:var(--control);color:var(--text);font:var(--fs-body)/1.2 var(--font-ui);cursor:pointer;box-shadow:var(--shadow-control)}#guide .guide-footer button:hover{background:var(--control-hover);color:var(--bp-white)}#guide .guide-footer button:active{background:var(--control-down)}
#coords{position:fixed;left:0;right:0;bottom:0;height:var(--status-h);line-height:var(--status-h);padding:0 12px;background:var(--bar);border-top:1px solid var(--edge);color:var(--muted);font:var(--fs-note)/var(--status-h) var(--font-ui);z-index:5;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;box-sizing:border-box}
#coords span+span::before{content:'';display:inline-block;width:1px;height:12px;margin:0 8px;background:var(--edge);vertical-align:-2px}
#coords .here{color:var(--text)}
#coords .value{display:inline-block;max-width:45vw;overflow:hidden;text-overflow:ellipsis;vertical-align:top}
#labels{position:fixed;inset:0;pointer-events:none;overflow:hidden;z-index:1}
#labels div{position:absolute;transform:translate(-50%,-50%);white-space:nowrap;font:500 11px/1.25 var(--font-ui);font-variant-numeric:tabular-nums;color:#eef2f6;text-shadow:0 0 1px rgba(9,12,16,.95),0 0 3px rgba(9,12,16,.85),0 0 6px rgba(9,12,16,.5)}
#labels .tick{color:#b9c6d3;font-size:10px;font-weight:400}
#labels .tick.floor{color:#e8c6a3}
#labels .area{font-size:13px;font-weight:650;letter-spacing:.02em;color:#fff}
#labels .deposit{font-size:11.5px;font-weight:600;color:#fff2de}
#labels svg.leaders{position:absolute;left:0;top:0;overflow:visible}
#labels svg.leaders path{fill:none;stroke:#fff2de;stroke-width:1;stroke-opacity:.85}
#labels svg.leaders path.under{stroke:rgba(9,12,16,.85);stroke-width:3;stroke-opacity:1}
#labels svg.leaders circle{fill:#fff2de;stroke:rgba(9,12,16,.85);stroke-width:1}
#labels .deposit::before{content:'';display:inline-block;width:7px;height:7px;margin-right:5px;border-radius:50%;vertical-align:1px;background:var(--swatch,#e0a0c0);box-shadow:0 0 0 1px rgba(9,12,16,.85)}
#labels .line{color:#e4d3ff;font-size:10.5px}
#labels .station{color:#d8c3e0;font-size:9.5px;font-weight:400}
#labels .feature{color:#d4dce5;font-size:10px;font-weight:400}
#labels .depth{color:#ffe08a}
#labels .strike{color:#8ef0a4}
#labels .hole{color:#f6b5f0;cursor:help}
#labels .hole.proposed{color:#d8fffb}
#labels .hole.proposed.best{font-weight:700;font-size:12px}
#labels .track{color:#f2f2f2;font-size:10px;transform:translate(-50%,-140%)}
#labels .ground{color:#cfe6ff}
#labels .measure{color:#d7ff5a;font-weight:600}
#labels [data-inspect]{pointer-events:auto;cursor:pointer}
#panel{width:min(560px,36vw,calc(100vw - var(--rail-w) - 3 * var(--gap)));padding:0 12px 12px}
#bodies{width:min(780px,calc(100vw - var(--rail-w) - 3 * var(--gap)));padding:0 12px 12px;font-size:var(--fs-body)}
#bodies .note{margin:10px 0 4px;color:var(--muted);font-size:var(--fs-note)}
#bodies table.ranked{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
#bodies th,#bodies td{padding:4px 6px;text-align:left;box-shadow:inset 0 -1px 0 var(--rule);white-space:nowrap}#bodies :is(th,td).numeric{text-align:right}
#bodies thead th{position:sticky;top:0;z-index:1;background:var(--surface-solid);color:var(--muted);font-weight:600}
#bodies tr.area th{padding-top:12px;color:var(--text);font-weight:600}
#bodies th button{display:inline-flex;align-items:center;gap:2px;padding:0;border:0;background:none;color:inherit;font:inherit;cursor:pointer}#bodies th[aria-sort] button{color:var(--text)}
#bodies tbody tr[data-key]{cursor:pointer}#bodies tbody tr[data-key]:hover td{background:var(--row-hover)}#bodies tbody tr[data-key]:focus-visible{outline:2px solid var(--focus);outline-offset:-2px}
#scene-overview{padding-top:12px}
#panel h2{font-size:var(--fs-group);font-weight:600;margin:0 0 8px}
#panel table{border-collapse:collapse;font-size:var(--fs-note)}
#panel th,#panel td{padding:3px 6px;text-align:right;border-bottom:1px solid var(--rule)}
#panel th{color:var(--muted);font-weight:600;position:sticky;top:0;background:var(--surface-solid)}
#panel tbody tr:hover td{background:var(--row-hover)}
#panel .sw{width:9px;height:9px;margin:0 6px 0 0;vertical-align:0}
#panel a,#panel .link{color:var(--accent)}
#panel .link{display:block;margin:8px 0}
#panel .note{margin-top:6px;max-width:44em;color:var(--muted);font-size:var(--fs-note)}
#feature-inspector{font-size:var(--fs-body)}
#feature-inspector .inspection-header{position:sticky;top:0;z-index:2;margin:0 -12px 10px;padding:12px 12px 8px;background:var(--surface-solid);border-bottom:1px solid var(--rule)}
#feature-inspector .inspection-header h2{margin:0 76px 0 0;font-size:var(--fs-title);font-weight:600;overflow-wrap:anywhere}
#feature-inspector .inspection-header .note{margin-top:3px}
#feature-inspector .inspection-header>button{position:absolute;right:12px;top:10px}
#feature-inspector dl{display:grid;grid-template-columns:120px minmax(0,1fr);gap:4px 12px;margin:8px 0 12px}
#feature-inspector dt{color:var(--muted)}#feature-inspector dd{margin:0;overflow-wrap:anywhere}
#feature-inspector details{border-top:1px solid var(--rule);margin-top:8px;padding-top:8px}#feature-inspector summary{font-weight:600;padding:2px 0}
#feature-inspector details.more>summary{font-weight:400;font-size:var(--fs-note);color:var(--muted)}#feature-inspector details.more>details{margin-left:var(--indent)}
#feature-inspector .inspection-table{overflow:auto;max-height:340px;margin-top:6px}#feature-inspector .inspection-table:focus-visible{outline-offset:-2px}
#feature-inspector table{width:max-content;min-width:100%}#panel #feature-inspector th,#panel #feature-inspector td{text-align:left;vertical-align:top;white-space:nowrap;overflow-wrap:normal;min-width:84px}
#panel #feature-inspector td.description{font-size:var(--fs-body);line-height:1.5;white-space:normal;overflow-wrap:break-word;min-width:280px;max-width:420px}
#panel #feature-inspector td[data-field=source],#panel #feature-inspector td[data-field=source_locator],#panel #feature-inspector td[data-field=source_sha256],#panel #feature-inspector td[data-field=depth_basis]{white-space:normal;overflow-wrap:anywhere;min-width:220px;max-width:300px}
#panel #feature-inspector td[data-field=notes]{white-space:normal;overflow-wrap:anywhere;min-width:220px;max-width:320px}
#panel #feature-inspector td[data-field=notes] details{border:0;margin:0;padding:0;width:280px}#panel #feature-inspector td[data-field=notes] details div{white-space:pre-wrap;margin-top:6px}
#feature-inspector .actions{margin:-2px 0 8px}#feature-inspector .actions button{margin-right:4px}
#feature-inspector :is(dd,td){font-variant-numeric:tabular-nums}#feature-inspector .unit{color:var(--muted)}
#feature-inspector .sw{display:inline-block;width:10px;height:10px;margin:0 6px 0 0;border-radius:3px;vertical-align:0;box-shadow:inset 0 0 0 1px rgba(255,255,255,.18)}
#hud .sw.dot,#legend .sw.dot,#panel .sw.dot,#feature-inspector .sw.dot{border-radius:50%}
#feature-inspector .tag{display:inline-flex;align-items:center;min-height:20px;box-sizing:border-box;padding:2px 6px;border-radius:var(--radius);background:var(--bp-gray-1);color:var(--bp-light-gray-5);font-size:var(--fs-body);line-height:16px;vertical-align:middle}
#feature-inspector button.copy{display:inline-flex;width:20px;height:20px;min-height:0;margin:0 0 0 4px;padding:2px;border:0;background:none;box-shadow:none;color:var(--icon);vertical-align:middle}
#feature-inspector button.copy:hover{background:var(--minimal-hover);color:var(--text)}#feature-inspector .inspection-header h2 button.copy{vertical-align:-3px}
#feature-inspector .callout{display:flex;align-items:flex-start;gap:8px;margin:0 0 10px;padding:8px 10px;border-radius:var(--radius);background:rgba(143,153,168,.15);color:var(--text)}#feature-inspector .callout scene-icon{color:var(--icon)}
#toasts{position:fixed;left:50%;top:calc(var(--toolbar-h) + 12px);z-index:12;transform:translateX(-50%);display:flex;flex-direction:column;align-items:center;gap:8px;pointer-events:none}
#toasts .toast{display:flex;align-items:center;min-width:300px;max-width:min(500px,calc(100vw - 32px));box-sizing:border-box;padding-left:12px;border-radius:var(--radius);background:var(--bp-dark-gray-3);color:var(--text);box-shadow:var(--shadow-popover),inset 0 0 0 1px var(--edge);font:var(--fs-title)/18px var(--font-ui);pointer-events:auto;animation:toast-in .2s var(--ease)}
#toasts .toast>scene-icon{color:var(--icon)}#toasts .toast-message{flex:1;padding:11px 12px;overflow-wrap:anywhere}
#toasts .toast button{flex:none;width:30px;height:30px;margin:4px;padding:7px;border:0;border-radius:var(--radius);background:none;color:var(--icon)}#toasts .toast button:hover{background:var(--minimal-hover);color:var(--text)}
@keyframes toast-in{from{opacity:0;transform:translateY(-12px)}}@media (prefers-reduced-motion:reduce){#toasts .toast{animation:none}}
#warn{position:fixed;left:calc(var(--rail-w) + 12px);bottom:calc(var(--status-h) + 12px);z-index:6;max-width:420px;padding:8px 12px;border-radius:var(--radius);background:var(--bp-red-3);color:var(--bp-white);box-shadow:var(--shadow-popover)}
#isolation{position:fixed;left:calc((var(--free-left,0px) + 100vw) / 2);transform:translateX(-50%);bottom:calc(var(--status-h) + 10px);z-index:4;max-width:70vw;display:flex;align-items:center;gap:8px;padding:4px 4px 4px 12px;border-color:var(--pressed-edge)}
#context-menu{position:fixed;z-index:8;display:flex;flex-direction:column;min-width:150px;max-width:280px;padding:4px;border-radius:var(--radius)}
#snapshot-menu{position:fixed;top:var(--toolbar-h);z-index:7;display:flex;flex-direction:column;padding:4px;border-radius:0 0 var(--radius) var(--radius)}
#snapshot-menu button{display:block;min-height:var(--control-h);padding:4px 8px;border:0;border-radius:var(--radius);background:none;color:var(--text);font:var(--fs-body)/16px var(--font-ui);font-variant-numeric:tabular-nums;text-align:left;white-space:nowrap;cursor:pointer}
#snapshot-menu button:hover{background:var(--item-hover)}#snapshot-menu button:active{background:var(--minimal-down)}#snapshot-menu button:focus-visible{outline-offset:-2px}
#context-menu .name{padding:2px 8px 4px;color:var(--muted);font-size:var(--fs-note);overflow-wrap:anywhere}
#context-menu button{display:block;width:100%;min-height:var(--control-h);padding:4px 8px;border:0;border-radius:var(--radius);background:none;color:var(--text);font:var(--fs-body)/16px var(--font-ui);text-align:left;cursor:pointer}
#context-menu button:hover{background:var(--item-hover)}#context-menu button:active{background:var(--minimal-down)}#context-menu button:focus-visible{outline-offset:-2px}
#page-load{position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);z-index:10;width:min(360px,calc(100vw - 48px));box-sizing:border-box;padding:12px 16px;background:var(--surface-solid);border:1px solid var(--edge);border-radius:var(--radius);box-shadow:var(--shadow)}
#page-load-name{display:block;min-height:18px;margin-bottom:8px;font-size:var(--fs-group);font-weight:600;overflow-wrap:anywhere}
#page-load-bar{position:relative;height:8px;border-radius:40px;background:rgba(17,20,24,.5);overflow:hidden}
#page-load-bar>div{position:relative;height:100%;width:calc(var(--share,0)*100%);border-radius:inherit;background:var(--pressed);overflow:hidden}
#page-load-bar>div::after{content:'';position:absolute;inset:0;background:linear-gradient(90deg,transparent,rgba(255,255,255,.5),transparent);animation:page-load-sheen 1.6s linear infinite}
#page-load-bar.indeterminate>div{width:30%;animation:page-load-slide 1.5s ease-in-out infinite}
#page-load-bar.indeterminate>div::after{display:none}
@keyframes page-load-slide{from{transform:translateX(-100%)}to{transform:translateX(335%)}}
@keyframes page-load-sheen{from{transform:translateX(-100%)}to{transform:translateX(100%)}}
@media (prefers-reduced-motion:reduce){#page-load-bar>div::after{display:none;animation:none}#page-load-bar.indeterminate>div{width:100%;opacity:.35;animation:none}:is(#hud,#legend,#panel,#about) summary::before{transition:none}}
#page-load .foot{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:16px;margin-top:8px;color:var(--muted)}
</style></head><body>
<div id="page-load" data-names="__PAGE_NAMES__"><span id="page-load-name"></span><div id="page-load-bar" class="indeterminate" role="progressbar" aria-labelledby="page-load-name" aria-valuemin="0" aria-valuemax="100"><div></div></div><div class="foot"><span id="page-load-status"></span><button type="button" id="page-load-cancel" class="button" aria-describedby="page-load-name" hidden></button></div></div>
<script>
__EARLY_JS__</script>
<canvas id="c"></canvas>
<div id="toolbar" role="toolbar"><span class="lead"><strong id="toolbar-title"></strong><button type="button" id="licence-switch" class="icon" hidden aria-haspopup="menu" aria-expanded="false" aria-controls="licence-menu" data-tip="Change licence"><scene-icon name="caret-down"></scene-icon></button><label class="goto"><span data-say="Go to">Go to</span><select id="goto"></select></label><span class="search"><scene-icon name="search"></scene-icon><input id="search" type="search" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="search-results" autocomplete="off" spellcheck="false" data-label="Search the view" data-placeholder="Find a hole, trench, body or line"></span></span>
<span class="group"><button type="button" class="icon" data-view="plan" data-tip="Plan view, north up"><scene-icon name="map"></scene-icon></button><button type="button" class="letter" data-view="n" data-letter="N" data-tip="Look north">N</button><button type="button" class="letter" data-view="s" data-letter="S" data-tip="Look south">S</button><button type="button" class="letter" data-view="e" data-letter="E" data-tip="Look east">E</button><button type="button" class="letter" data-view="w" data-letter="W" data-tip="Look west">W</button><button type="button" class="icon" data-view="oblique" data-tip="Oblique view"><scene-icon name="cube"></scene-icon></button><button type="button" class="icon" id="view-reset" data-tip="Back to the opening view" data-key="R"><scene-icon name="home"></scene-icon></button></span>
<span class="group"><button type="button" id="tool-slice" aria-pressed="false" data-tip="A section at any angle, a horizontal cut, or a 3-D model drawn on either or a depth below the ground"><scene-icon name="slice"></scene-icon><span data-say="Slice">Slice</span></button><button type="button" id="tool-volume" aria-pressed="false" data-tip="A 3-D model's cells at or above a cutoff"><scene-icon name="volume"></scene-icon><span data-say="Volume">Volume</span></button><button type="button" id="tool-measure" aria-pressed="false" data-tip="Distance, azimuth and plunge between two points"><scene-icon name="measure"></scene-icon><span data-say="Measure">Measure</span></button><button type="button" id="tool-sketch" aria-pressed="false" data-tip="Sketch a proposed hole and preview what it passes through"><scene-icon name="hole"></scene-icon><span data-say="Sketch">Sketch</span></button><button type="button" id="tool-snapshot" data-tip="Save the view as a PNG image with its title, scale and north arrow"><scene-icon name="camera"></scene-icon><span data-say="Snapshot">Snapshot</span></button><button type="button" id="tool-snapshot-size" class="icon" aria-haspopup="menu" aria-expanded="false" aria-controls="snapshot-menu" data-tip="Save a larger snapshot, for print"><scene-icon name="caret-down"></scene-icon></button></span>
<span class="spacer"></span>
<span class="group"><button type="button" data-language="en" aria-pressed="true" data-tip="Show the page in English">EN</button><button type="button" data-language="mn" aria-pressed="false" data-tip="Show the page in Mongolian">MN</button></span>
<span class="group"><button type="button" id="copy-link" class="icon" data-tip="Copy a link to this view"><scene-icon name="link"></scene-icon></button><button type="button" id="link-views" class="icon" aria-pressed="false" data-tip="Link views: views of this coordinate system open in this browser follow one another's camera"><scene-icon name="duplicate"></scene-icon></button><button type="button" id="documents-open" hidden aria-haspopup="dialog" aria-expanded="false" aria-controls="documents-panel" data-tip="The licence's QGIS project to download and its reports to read"><scene-icon name="document"></scene-icon><span data-say="Documents">Documents</span></button><button type="button" id="glossary-open" class="icon" aria-haspopup="dialog" aria-controls="glossary" data-tip="Glossary: what the view's words mean"><scene-icon name="book"></scene-icon></button><button type="button" id="about-open" class="icon" data-tip="About this view"><scene-icon name="info-sign"></scene-icon></button></span></div>
<div id="action-bar" role="toolbar" aria-orientation="vertical" aria-label="Panels" data-label="Panels"><button type="button" class="icon" data-panel="layers" aria-controls="hud" aria-expanded="false" data-tip="Layers"><scene-icon name="layers"></scene-icon></button><button type="button" class="icon" data-panel="legend" aria-controls="legend" aria-expanded="false" data-tip="Legend"><scene-icon name="properties"></scene-icon></button><button type="button" class="icon" data-panel="map" aria-controls="minimap" aria-expanded="false" data-tip="Overview map"><scene-icon name="path-search"></scene-icon></button><button type="button" class="icon" data-panel="details" aria-controls="panel" aria-expanded="false" data-tip="Details"><scene-icon name="panel-stats"></scene-icon></button><button type="button" class="icon" data-panel="bodies" aria-controls="bodies" aria-expanded="false" data-tip="Ranked anomaly bodies" data-key="B"><scene-icon name="numbered-list"></scene-icon></button></div>
<div id="dock" hidden><div class="dock-header"><h2 id="dock-title"></h2><button type="button" id="dock-close" class="icon" data-tip="Close the panel" data-key="H"><scene-icon name="small-cross"></scene-icon></button></div>
<div id="hud" role="region" aria-labelledby="dock-title" hidden></div>
<div id="legend" role="region" aria-labelledby="dock-title" hidden><div id="legend-body"></div></div>
<div id="minimap" role="region" aria-labelledby="dock-title" hidden></div>
<div id="panel" role="region" aria-labelledby="dock-title" hidden></div>
<div id="bodies" role="region" aria-labelledby="dock-title" hidden></div></div>
<div id="tooltip" role="tooltip" hidden></div><div id="toasts"></div><div id="hover-card" hidden></div>
<div id="licence-menu" role="menu" hidden></div><div id="snapshot-menu" role="menu" hidden></div><div id="documents-panel" role="dialog" aria-labelledby="documents-heading" hidden></div><ul id="search-results" role="listbox" data-label="Matches" hidden></ul>
<div id="labels"></div>
<div id="compass"><svg viewBox="-22 -22 44 44" role="img" aria-label="North arrow" data-label="North arrow"><circle r="20" fill="rgba(37,42,49,.82)" stroke="rgba(255,255,255,.2)"/><g id="north-arrow"><path d="M0,-17 L6,4 L0,0 L-6,4 Z" fill="#f6f7f9"/><text y="15" text-anchor="middle" fill="#f6f7f9" font-size="9" font-weight="600" data-letter="N">N</text></g></svg><div id="scale-bar"></div><div id="scale-text"></div></div>
<div id="coords"></div>
<div id="tool-panels"><div id="slice-panel" hidden></div><div id="volume-panel" hidden></div><div id="measure-panel" hidden></div></div><div id="sketch-panel" hidden></div>
<div id="isolation" role="status" hidden></div><div id="context-menu" role="menu" hidden></div>
<dialog id="about"></dialog><dialog id="glossary" aria-labelledby="glossary-title"></dialog><dialog id="shortcuts" aria-labelledby="shortcuts-title"></dialog><section id="guide" role="dialog" aria-modal="false" aria-labelledby="guide-title" hidden></section><div id="warn" hidden></div>
__DATA__<script>
__VIEWER_JS__</script></body></html>
"""
