"""The 3-D view's key of marks heads the legend and says what each way the view marks a thing
means: a row for each mark, with the swatch the legend draws that mark with, shown only while a
layer on the screen draws the mark, its drawing row following Show bodies as blocks; what a mark
means is said there alone, not again in the entries below; in English and in Mongolian (the
owner's request of 10 December 2026)."""

from __future__ import annotations

import numpy as np

from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_mask, shell_colour, shell_scale_place
from mining_pipeline.products.scene_solids import cell_surface
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_colour_bars import colour_bar_view
from tests.test_scene_deposit_glow import ball_cells

#: The rows of the key in the order it lists them, by the words of each.
ROWS = {
    "plain": "Plain fill: a model shell or a deposit-hypothesis body",
    "stripes": "Diagonal stripes: magnetisation amplitude (MVI, smooth Cartesian)",
    "faint": "Faint: cells beyond the depth of investigation",
    "see-through": "See-through: a shell's certain core or widest extent",
    "glow": "White glow, in three strengths: a deposit-hypothesis body's evidence",
    "dot": "Coloured dot on a label: the body's leading deposit model",
    "sky blue": "Sky blue: ground both magnetic and chargeable",
    "surface": "Bodies drawn as the surface between the cell centres",
    "cells": "Bodies drawn as their model's raw cells",
    "boundary": "Solid black line: the licence boundary",
    "ip line": "Ticks and an arrow on an IP line: its stations and the way its chainage runs",
    "section doi": "Thin black line on an IP section: the depth of investigation",
    "section contour": "Dashed black line on an IP section: its run's chargeable threshold",
}
MONGOLIAN = [
    "Энгийн будаг: загварын бүрхүүл эсвэл ордын таамаглалын биет",
    "Ташуу судал: соронзлолын далайц (MVI, гөлгөр Декартын шат)",
    "Бүдэг: судалгааны гүнээс цаашх нүднүүд",
    "Нэвт харагдах: бүрхүүлийн тодорхой цөм эсвэл хамгийн өргөн хүрээ",
    "Цагаан гэрэлтэлт, гурван хүчээр: ордын таамаглалын биетийн нотолгоо",
    "Шошгон дээрх өнгөт цэг: биетийн тэргүүлэх ордын загвар",
    "Цэнхэр: соронзон бөгөөд цэнэглэгдэх газар",
    "Биетүүдийг нүднүүдийн төв хоорондох гадаргуугаар зурсан",
    "Биетүүдийг загварынх нь түүхий нүднүүдээр зурсан",
    "Хар тасралтгүй шугам: тусгай зөвшөөрлийн хил",
    "ӨТ шугам дээрх хөндлөн зураас ба сум: шугамын цэгүүд ба зай өсөх чиглэл",
    "ӨТ-ийн огтлол дээрх нарийн хар шугам: судалгааны гүн",
    "ӨТ-ийн огтлол дээрх хар тасархай шугам: ажиллагааных нь цэнэглэгдэх босго",
]
#: The bodies the key is tested on, by index: the magnetisation amplitude shell, inserted after
#: the seven deposit bodies, the colour bars' susceptibility shell, its certain core and the
#: coincidence volume.
MVI, SUSCEPTIBILITY, CORE, COINCIDENCE = 7, 10, 12, 13


def _shell_beyond(centre, radius: float = 60.0, cell: float = 10.0) -> dict:
    """A ball of cells about ``centre`` whose cells below 20 m under it lie beyond the depth of
    investigation."""

    steps = np.arange(-radius + cell / 2, radius, cell)
    z, y, x = np.meshgrid(steps, steps, steps, indexing="ij")
    held = np.sqrt(x**2 + y**2 + z**2) <= radius
    origin = np.asarray(centre, float) - radius
    mask = cell_mask(held, origin, cell, beyond=held & (z < -20.0))
    assert mask is not None
    return mask


def _marks_view() -> dict:
    """The colour bars' view (seven deposit bodies, chargeability and susceptibility shells, a
    hidden resistivity shell and the hung IP sections, which carry their depth of investigation
    and the chargeability's contour as lines), its susceptibility shell with cells beyond the depth of investigation and a surface,
    and, hidden, a magnetisation amplitude shell before the other shells, with cells beyond the
    depth of investigation too, the susceptibility shell's certain core and a coincidence volume;
    its IP line carries its stations."""

    scene = colour_bar_view()
    hidden = {"level_kind": "absolute", "visible_default": False}
    scene["bodies"].insert(
        MVI,
        {**hidden, "name": "MVI amplitude 0.01", "quantity": "mvi_amplitude", "level": 0.01,
         "model_stage": "smooth_cartesian",
         "unit": "SI", "colour": list(shell_colour("mvi_amplitude", 0.01, "SI")), "pattern": "stripes",
         "category": "magnetics", "scope": "West model", "scope_area": "West", "scope_method": "MVI",
         **shell_scale_place("mvi_amplitude", 0.01, "SI"), "cell_mask": _shell_beyond((-300.0, -250.0, -150.0))},
    )  # fmt: skip
    shell = scene["bodies"][SUSCEPTIBILITY]
    assert shell["quantity"] == "susceptibility"
    mask = _shell_beyond((-500.0, 250.0, -150.0))
    shell.update(node_id="shell:susceptibility", cell_mask=mask, surface=cell_surface(mask))
    scene["bodies"] += [
        {**hidden, "name": "Certain core", "quantity": "susceptibility", "level": 0.01, "unit": "SI",
         "colour": shell["colour"], "category": "magnetics", "scope": "West model", "scope_area": "West",
         "scope_method": "3-D", "certainty": "core", "certainty_of": "shell:susceptibility",
         "node_id": "shell:susceptibility:certainty:core", "cell_mask": ball_cells((-500.0, 250.0, -150.0), 30.0)},
        {**hidden, "name": "Coincidence", "quantity": "coincidence", "level": None, "unit": "",
         "colour": list(shell_colour("coincidence", None, "")), "category": "coincidence",
         "scope": "Coincidence: East", "scope_area": "East", "scope_method": "coincidence",
         "cell_mask": ball_cells((100.0, -250.0, -150.0), 30.0)},
    ]  # fmt: skip
    scene["overlays"][0]["rings"][0]["stations"] = [0.0, 600.0]
    assert [scene["bodies"][i]["quantity"] for i in (CORE, COINCIDENCE)] == [
        "susceptibility",
        "coincidence",
    ]
    assert all(layer["doi_paths"] for layer in scene["textured"])
    assert [bool(layer.get("threshold_paths")) for layer in scene["textured"]] == [True, False]
    return scene


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  document.querySelector('[data-panel=legend]').click();await sleep(50);
  const key=()=>document.getElementById('legend-marks');
  const rows=()=>key()?[...key().children].filter(e=>e.tagName==='DIV'):[];
  const words=()=>rows().map(row=>row.textContent);
  const set=(tick,on)=>{if(tick&&tick.checked!==on){tick.checked=on;tick.dispatchEvent(new Event('change'));}};
  const layers=()=>[...document.querySelectorAll('#hud input[data-i],#hud input[data-tx],#hud input[data-ov]'),document.getElementById('bnd')];
  const only=async selectors=>{for(const tick of layers())set(tick,false);for(const s of selectors)for(const tick of document.querySelectorAll(s))set(tick,true);await sleep(50);return words();};
  const deposits=[0,1,2,3,4,5,6].map(i=>`#hud input[data-i="${i}"]`);
  result.opening=words();
  result.first=document.querySelector('#legend-layers').firstElementChild?.id;
  // Each layer alone: the rows of the marks it draws, and none else.
  result.nothing=[await only([]),key()];
  result.alone={
   deposits:await only(deposits),
   susceptibility:await only(['#hud input[data-i="__SUSCEPTIBILITY__"]']),
   mvi:await only(['#hud input[data-i="__MVI__"]']),
   core:await only(['#hud input[data-i="__CORE__"]']),
   coincidence:await only(['#hud input[data-i="__COINCIDENCE__"]']),
   sections:await only(['#hud input[data-tx]']),
   lines:await only(['#hud input[data-ov="0"]']),
   boundary:await only(['#bnd']),
  };
  // The drawing row follows Show bodies as blocks.
  await only(['#hud input[data-i="__SUSCEPTIBILITY__"]']);
  const blocks=document.getElementById('body-blocks');
  set(blocks,true);await sleep(50);
  const cellsRow=rows().find(row=>row.querySelector('[data-icon="volume"]'));
  result.blocksOn=[words(),cellsRow?.title];
  set(blocks,false);await sleep(50);result.blocksOff=words();
  // Everything on: every row, and the swatches each draws.
  await only(['#hud input[data-i]','#hud input[data-tx]','#hud input[data-ov]','#bnd']);
  result.all=words();
  const swatchOf=text=>rows().find(row=>row.textContent===text);
  const striped=swatchOf('Diagonal stripes: magnetisation amplitude (MVI, smooth Cartesian)').querySelector('.sw');
  const treeStripes=document.querySelector('#hud input[data-i="__MVI__"]').parentElement.querySelector('.sw');
  result.stripes=[getComputedStyle(striped).backgroundImage.startsWith('repeating-linear-gradient('),striped.style.background===treeStripes.style.background];
  const opacity=text=>+getComputedStyle(swatchOf(text).querySelector('.sw')).opacity;
  // The faint swatch is a plain body's, though the striped shell before it has faint cells too.
  result.faintPlain=!getComputedStyle(swatchOf('Faint: cells beyond the depth of investigation').querySelector('.sw')).backgroundImage.includes('repeating');
  result.faint=[opacity('Faint: cells beyond the depth of investigation'),FAINT_BEYOND];
  result.seeThrough=[opacity("See-through: a shell's certain core or widest extent"),FAINT_ENSEMBLE];
  result.glow=[...swatchOf("White glow, in three strengths: a deposit-hypothesis body's evidence").querySelectorAll('.sw')].map(sw=>sw.classList.contains('glow'));
  result.dot=swatchOf("Coloured dot on a label: the body's leading deposit model").querySelector('.sw').classList.contains('dot');
  // Each row's words beside its swatches, the glow's three included, not wrapped under them.
  result.beside=rows().filter(row=>{const swatches=row.querySelectorAll('.sw'),last=swatches[swatches.length-1].getBoundingClientRect(),words=row.querySelector(':scope>span:not(.sw)').getBoundingClientRect();
   return !(words.left>=last.right&&words.top<last.bottom);}).map(row=>row.textContent);
  result.symbols=rows().map(row=>{const sw=row.querySelector('.sw');return sw.dataset.icon||[...sw.classList].filter(c=>!['sw','chip'].includes(c)).join(' ');});
  // What a mark means is said in the key alone: the entries below it keep their names and values.
  const said=host=>{const clone=host.cloneNode(true);clone.querySelector('#legend-marks')?.remove();
   return [clone.textContent,...[...clone.querySelectorAll('[title]')].map(e=>e.title)].join(' | ');};
  result.elsewhere=said(document.getElementById('legend-layers'));
  result.inKey=[key().textContent,...[...key().querySelectorAll('[title]')].map(e=>e.title)].join(' | ');
  result.entries=[...document.querySelectorAll('#legend-layers .entry>b')].map(b=>b.textContent);
  // In Mongolian.
  SceneI18n.set('mn');await sleep(50);
  result.mongolian=[key().querySelector('b').textContent,words(),rows().every(row=>!row.title||!/[a-z]{4}/.test(row.title.replace(/MVI|IP/g,'')))];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='marks-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""


def _rows(*names: str) -> list[str]:
    return [ROWS[name] for name in names]


def test_the_key_of_marks_says_what_each_mark_shown_means(tmp_path):
    browser = require_browser("the legend's key of marks")
    checks = CHECKS
    for name, index in (
        ("MVI", MVI),
        ("SUSCEPTIBILITY", SUSCEPTIBILITY),
        ("CORE", CORE),
        ("COINCIDENCE", COINCIDENCE),
    ):
        checks = checks.replace(f"__{name}__", str(index))
    page = before_first_draw(render_scene_html(_marks_view()), checks)
    path = tmp_path / "marks.html"
    result = browser_result(
        browser,
        tmp_path,
        page,
        "marks-result",
        window="1400,900",
        budget_ms=12000,
        timeout=150,
        path=path,
        url=path.as_uri(),
    )
    assert "error" not in result, result["error"]
    # At opening the key heads the legend, its rows those of the layers shown: the deposit bodies
    # and the shells, the susceptibility shell's faint cells and its surface, the deposit bodies'
    # glow, dots and cells, the boundary and the chargeability section's two lines.
    assert result["first"] == "legend-marks"
    assert result["opening"] == _rows(
        "plain", "faint", "glow", "dot", "surface", "cells", "boundary", "section doi", "section contour"
    )  # fmt: skip
    # Nothing shown, no key.
    assert result["nothing"] == [[], None]
    # Each layer alone brings the rows of the marks it draws and no other.
    assert result["alone"] == {
        "deposits": _rows("plain", "glow", "dot", "cells"),
        "susceptibility": _rows("plain", "faint", "surface"),
        "mvi": _rows("stripes", "faint", "cells"),
        "core": _rows("see-through", "cells"),
        "coincidence": _rows("sky blue", "cells"),
        "sections": _rows("section doi", "section contour"),
        "lines": _rows("ip line"),
        "boundary": _rows("boundary"),
    }
    # Show bodies as blocks draws the shell as its cells, and the drawing row says so.
    words, tip = result["blocksOn"]
    assert words == _rows("plain", "faint", "cells")
    assert tip == "Show bodies as blocks (raw, true cells), under Display, is on."
    assert result["blocksOff"] == _rows("plain", "faint", "surface")
    # Everything shown: every row, each with the swatch the legend draws its mark with; the
    # stripes are the striped swatch the layer tree draws the shell with.
    assert result["all"] == list(ROWS.values())
    assert result["stripes"] == [True, True]
    assert result["faintPlain"] is True
    faint, at = result["faint"]
    assert abs(faint - at) < 1e-6
    see_through, at = result["seeThrough"]
    assert abs(see_through - at) < 1e-6
    assert result["glow"] == [True, True, True]
    assert result["dot"] is True
    assert result["beside"] == []
    assert result["symbols"] == [
        "", "", "", "", "glow", "dot", "", "surface", "volume",
        "line solid", "line ticked", "line solid", "line dashed",
    ]  # fmt: skip
    # Each explanation is said once, in the key: not in the deposit bodies' entry, the certainty
    # entry or an entry of the depth of investigation of its own, nor in a section's note.
    for words in (
        "Kass and Raftery",
        "see-through",
        "beyond the depth of investigation",
        "black line",
        "stripes",
    ):
        assert words.casefold() not in result["elsewhere"].casefold(), words
        assert words.casefold() in result["inKey"].casefold(), words
    assert "Depth of investigation" not in result["entries"]
    assert result["entries"][0] == "What the marks mean"
    # In Mongolian, the heading, the rows and their tips.
    heading, rows, tips = result["mongolian"]
    assert heading == "Тэмдгийн тайлбар"
    assert rows == MONGOLIAN
    assert tips is True
