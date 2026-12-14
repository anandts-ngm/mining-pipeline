"""The 3-D view's chrome follows Blueprint's dark theme: the style's palette is Blueprint's, the
icons are Blueprint's except five drawn for the view, every page carries Blueprint's notice and
licence and About credits it, every control shows Blueprint's focus ring to the keyboard, the
checkboxes, sliders and lists are the browser's own drawn as Blueprint draws its own, and the
overview map and the snapshot draw in Blueprint's colours rather than the old light blue and
near-black."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from mining_pipeline.products import scene_browser
from mining_pipeline.products.scene_browser import CREDITS, VIEWER, render_scene_html
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)
from tests.helpers.scenes import _scene

#: Blueprint's palette as @blueprintjs/colors 5.1.16 defines it (src/_colors.scss), for the
#: entries the style uses.
BLUEPRINT_PALETTE = {
    "--bp-black": "#111418",
    "--bp-dark-gray-1": "#1c2127",
    "--bp-dark-gray-2": "#252a31",
    "--bp-dark-gray-3": "#2f343c",
    "--bp-dark-gray-5": "#404854",
    "--bp-gray-1": "#5f6b7c",
    "--bp-gray-2": "#738091",
    "--bp-gray-3": "#8f99a8",
    "--bp-gray-4": "#abb3bf",
    "--bp-gray-5": "#c5cbd3",
    "--bp-light-gray-3": "#e5e8eb",
    "--bp-light-gray-5": "#f6f7f9",
    "--bp-white": "#fff",
    "--bp-blue-1": "#184a90",
    "--bp-blue-2": "#215db0",
    "--bp-blue-3": "#2d72d2",
    "--bp-blue-4": "#4c90f0",
    "--bp-blue-5": "#8abbff",
    "--bp-red-3": "#cd4246",
    "--bp-red-5": "#fa999c",
    "--bp-gold-5": "#fbd065",
}


def _tokens() -> dict[str, str]:
    root = re.search(r":root\{(.*?)\}", scene_browser._SCENE_TEMPLATE, re.S)
    assert root
    return dict(re.findall(r"(--[\w-]+):([^;]+);?", root.group(1)))


def test_the_style_takes_its_colours_and_sizes_from_blueprints_dark_theme() -> None:
    tokens = _tokens()
    assert {name: tokens[name] for name in BLUEPRINT_PALETTE} == BLUEPRINT_PALETTE
    # The view's own names for each use, on Blueprint's dark theme: text, muted text and icons,
    # links, the card, the navbar and popover surfaces, the pressed (primary) control.
    assert tokens["--text"] == "var(--bp-light-gray-5)"
    assert tokens["--muted"] == tokens["--icon"] == "var(--bp-gray-4)"
    assert tokens["--accent"] == "var(--bp-blue-5)"
    assert tokens["--surface-solid"] == "var(--bp-dark-gray-2)"
    assert tokens["--popover"] == "var(--bp-dark-gray-3)"
    assert tokens["--pressed"] == "var(--bp-blue-3)"
    assert tokens["--pressed-text"] == "var(--bp-white)"
    # $pt-dark-focus-indicator-color, blue 5 at 75.2 %, 2 px, 2 px off the control.
    assert tokens["--focus"] == "rgba(138,187,255,.752)"
    assert ":focus-visible{outline:2px solid var(--focus);outline-offset:2px}" in (
        scene_browser._SCENE_TEMPLATE
    )
    # Blueprint's 4 px corner, its small control height, and the system font with Segoe UI first,
    # which draws Mongolian's Cyrillic letters.
    assert tokens["--radius"] == "4px" and tokens["--control-h"] == "24px"
    assert tokens["--font-ui"].startswith("'Segoe UI',")
    # Blueprint's dark checkbox and slider: a gray 3 edge, a black track at half, a gray 4 handle;
    # the overview map's camera in blue 5 and the point it looks at in gold 5.
    assert tokens["--check-edge"] == "var(--bp-gray-3)" and tokens["--track"] == "rgba(17,20,24,.5)"
    assert tokens["--handle"] == "var(--bp-gray-4)"
    assert tokens["--map-camera"] == "var(--bp-blue-5)"
    assert tokens["--map-target"] == "var(--bp-gold-5)"
    # Every colour of the chrome is set at the top; no rule sets the old palette, and neither the
    # overview map nor the snapshot draws it into its canvas.
    canvases = ("scene_minimap.js", "scene_page.js")
    drawn = "".join((VIEWER / name).read_text(encoding="utf-8") for name in canvases)
    for old in ("#8dd8ff", "#181f27", "#101418", "rgba(141,216,255", "#e6e6e6"):
        assert old not in scene_browser._SCENE_TEMPLATE
        assert old not in drawn, old


def test_every_page_carries_blueprints_notice_and_licence(tmp_path: Path) -> None:
    page = render_scene_html(_scene())
    head = page[: page.index("<style>")]
    comment = re.search(r"<!--\n(.*?)\n-->", head, re.S)
    assert comment, "the page's head carries no credits"
    texts = [(VIEWER / name).read_text(encoding="utf-8").strip() for name in CREDITS]
    assert comment.group(1) == "\n\n".join(texts)
    notice, licence, three, bvh, meshopt = texts
    assert "@blueprintjs/icons 6.17.0" in notice and "@blueprintjs/core 6.23.3" in notice
    assert licence.startswith("Apache License") and "Version 2.0, January 2004" in licence
    # three.js, three-mesh-bvh and meshoptimizer, whose decoder reads the page's surfaces, all
    # three held by the page's vendor_three.js, under the MIT licence.
    assert three.startswith("The MIT License") and "three.js authors" in three
    assert bvh.startswith("MIT License") and "Garrett Johnson" in bvh
    assert meshopt.startswith("MIT License") and "Arseny Kapoulkine" in meshopt
    # The icons' own header names their source, its version and its licence in the inlined code.
    script = page[page.index("// scene_icons.js is generated") :]
    header = " ".join(script[: script.index("*/")].split())
    assert "@blueprintjs/icons 6.17.0" in header
    assert "licensed under the Apache License, Version 2.0" in header


def test_a_credit_that_would_end_its_comment_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in VIEWER.iterdir():
        if name.is_file():
            shutil.copyfile(name, tmp_path / name.name)
    (tmp_path / CREDITS[0]).write_text("Blueprint -->", encoding="utf-8")
    monkeypatch.setattr(scene_browser, "VIEWER", tmp_path)
    with pytest.raises(ValueError, match="cannot be put in an HTML comment"):
        render_scene_html({})


def test_the_notice_names_every_icon_taken_from_blueprint(tmp_path: Path) -> None:
    node = require_node("the icons' names")
    result = run_product_script(
        node,
        tmp_path,
        "viewer/scene_icons.js",
        "\nconsole.log(JSON.stringify({blueprint:SceneIcons.blueprint,drawn:SceneIcons.drawn}));\n",
    )
    names = json.loads(result.stdout)
    notice = (VIEWER / CREDITS[0]).read_text(encoding="utf-8")
    listed = re.search(r"copied unchanged into scene_icons.ts: (.*?)\.\n", notice, re.S)
    assert listed
    credited = re.split(r",\s*(?:and\s+)?|\s+and\s+", " ".join(listed.group(1).split()))
    assert sorted(credited) == sorted(names["blueprint"])
    assert names["drawn"] == ["slice", "volume", "surface", "measure", "hole"]
    # Every icon the page's markup names is one the module draws.
    named = set(re.findall(r'<scene-icon[^>]*name="([^"]+)"', scene_browser._SCENE_TEMPLATE))
    assert named <= {*names["blueprint"], *names["drawn"]}


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='blueprint-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 try{
  // Each icon of the toolbar, the action bar and its panel drawn as its path, in the current
  // colour, hidden from a screen reader; the layer tree's (its filter's and its rows' actions')
  // apart, since they follow the layers.
  const drawn=icon=>{const path=icon.querySelector('svg>path');
   return [icon.getAttribute('name'),!!path&&path.getAttribute('fill-rule')==='evenodd'&&path.getAttribute('d').length>20,icon.getAttribute('aria-hidden')];};
  result.icons=[...document.querySelectorAll('#toolbar scene-icon,#action-bar scene-icon,#dock scene-icon')].filter(icon=>!icon.closest('#hud')).map(drawn);
  result.treeIcons=[...new Set([...document.querySelectorAll('#hud scene-icon')].map(icon=>JSON.stringify(drawn(icon))))].map(text=>JSON.parse(text));
  result.styled=['caret-right','small-tick','double-caret-vertical','tick-pressed'].map(name=>document.documentElement.style.getPropertyValue('--icon-'+name).startsWith('url("data:image/svg+xml,'));
  // Blueprint's ring on every kind of control the keyboard reaches.
  for(const d of document.querySelectorAll('#hud details'))d.open=true;
  const ring=element=>{element.focus();const style=getComputedStyle(element);
   return [element.matches(':focus-visible'),style.outlineStyle,style.outlineWidth,style.outlineColor,style.outlineOffset];};
  const controls={toolbar:'#view-reset',word:'#tool-slice',letter:'[data-view="n"]',language:'[data-language="mn"]',select:'#goto',
   group:'#hud>details>summary',tick:'#hud input[type=checkbox]',range:'#vex',strip:'#action-bar [data-panel=legend]',close:'#dock-close',search:'#search'};
  result.rings={};
  for(const [kind,selector] of Object.entries(controls)){const element=document.querySelector(selector);result.rings[kind]=element?ring(element):null;}
  document.activeElement.blur();
  // The browser's own checkbox, slider and list, drawn as Blueprint's: a 16-pixel box with a gray
  // 3 edge, blue 3 with a white tick when ticked; a slider's track filled in blue 3 up to its
  // handle, the share kept as it moves; a list whose choices open as Blueprint's menu.
  const tick=document.querySelector('#hud input[type=checkbox]'),box=()=>{const style=getComputedStyle(tick);return [style.appearance,style.width,style.height,style.borderRadius,style.backgroundColor,style.backgroundImage.startsWith('url("data:image/svg+xml'),style.boxShadow];};
  tick.checked=false;const unticked=box();tick.checked=true;result.ticks=[unticked,box()];
  const range=document.getElementById('vex');range.value='4';range.dispatchEvent(new Event('input',{bubbles:true}));
  result.range=[getComputedStyle(range).appearance,getComputedStyle(range).height,range.style.getPropertyValue('--fill')];
  range.value='1';range.dispatchEvent(new Event('input',{bubbles:true}));result.range.push(range.style.getPropertyValue('--fill'));
  result.list=CSS.supports('appearance','base-select')?getComputedStyle(document.getElementById('goto')).appearance:'base-select';
  // About credits Blueprint, in English and in Mongolian.
  const about=document.getElementById('about');document.getElementById('about-open').click();
  const credit=()=>about.querySelector('.credits').textContent;
  result.credits=[credit(),ring(document.getElementById('about-close'))];
  about.close();SceneI18n.set('mn');document.getElementById('about-open').click();result.credits.push(credit());about.close();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();
},300));
"""


def test_the_toolbar_draws_its_icons_and_every_control_shows_the_focus_ring(tmp_path):
    browser = require_browser("the chrome's icons and focus ring")
    scene = _scene()
    # An area to go to, so the toolbar shows its list.
    scene["focus_areas"] = [{"name": "West", "bounds": [-1000, -500, 0, 500]}]
    page = before_first_draw(render_scene_html(scene), CHECKS)
    result = browser_result(browser, tmp_path, page, "blueprint-result", window="1400,900")
    assert "error" not in result, result["error"]
    assert result["icons"] == [
        [name, True, "true"]
        for name in (
            "caret-down",
            "search",
            "map",
            "cube",
            "home",
            "slice",
            "volume",
            "measure",
            "hole",
            "camera",
            "caret-down",
            "link",
            "duplicate",
            "document",
            "book",
            "info-sign",
            "layers",
            "properties",
            "path-search",
            "panel-stats",
            "numbered-list",
            "small-cross",
        )
    ]
    assert sorted(result["treeIcons"]) == [
        [name, True, "true"] for name in ("eye-open", "info-sign", "search", "tint", "zoom-to-fit")
    ]
    assert result["styled"] == [True, True, True, True]
    # The browser keeps a colour's alpha in 8 bits: 0.752 is held as 192/255.
    ring = [True, "solid", "2px", "rgba(138, 187, 255, 0.753)", "2px"]
    kinds = (
        "toolbar",
        "word",
        "letter",
        "language",
        "select",
        "group",
        "tick",
        "range",
        "strip",
        "search",
    )
    assert result["rings"] == dict.fromkeys((*kinds, "close"), ring)
    unticked, ticked = result["ticks"]
    edge = "rgb(143, 153, 168) 0px 0px 0px 1px inset"
    assert unticked == ["none", "16px", "16px", "4px", "rgba(0, 0, 0, 0)", False, edge]
    assert ticked[:6] == ["none", "16px", "16px", "4px", "rgb(45, 114, 210)", True]
    assert result["range"] == ["none", "16px", "1", "0"]
    assert result["list"] == "base-select"
    english, close, mongolian = result["credits"]
    assert english == (
        "Icons and interface colours: Blueprint, by Palantir Technologies, "
        "under the Apache License 2.0."
    )
    assert close == ring
    assert mongolian.startswith("Дүрс тэмдэг ба интерфейсийн өнгө")
