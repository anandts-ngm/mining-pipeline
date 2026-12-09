"""The 3-D view's layer tree as Blueprint's tree: every group, the categories included, has a
tick that is on, off or a dash and a count of the layers it shows; the deposit bodies are listed
by their band of evidence, then by area, and the models by area, then by level, a licence-wide
model in a group of its own; the arrow keys move through it; a filter box at its head keeps the
rows whose name holds what is typed, in English or in Mongolian, and says when none does; and
each row's actions (frame, isolate, opacity, details) show while the pointer or the keyboard is
on the row; in English and in Mongolian."""

from __future__ import annotations

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import shell_colour, shell_scale_place
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_colour_bars import colour_bar_view
from tests.test_scene_deposit_glow import _sphere

#: The index of the licence-wide magnetic shell the view adds after colour_bar_view's seven
#: deposit bodies and four shells.
LICENCE_WIDE = 11


def _view() -> dict:
    scene = colour_bar_view()
    # The deposit bodies in the two areas, as scene_deposits places them.
    for k, body in enumerate(scene["bodies"][:7]):
        body["deposit"]["area"] = body["scope_area"] = "West" if k < 4 else "East"
    # One level of the East chargeability model shown at opening, as the view opens it.
    scene["bodies"][8]["visible_default"] = False
    points, faces = _sphere((0.0, -300.0, -200.0), 60.0)
    scene["bodies"].append(
        {"name": "licence susceptibility", "quantity": "susceptibility", "level": 0.01, "unit": "SI",
         "level_kind": "absolute", "colour": list(shell_colour("susceptibility", 0.01, "SI")),
         "category": "magnetics", "scope": "Licence model", "scope_method": "3-D", "licence_wide": True,
         "visible_default": True, "parts": [], **shell_scale_place("susceptibility", 0.01, "SI"),
         **encode_display_surface(points, faces)}
    )  # fmt: skip
    return scene


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  panels.show('layers');await sleep(50);
  const title=details=>details.querySelector(':scope>summary>.title').textContent;
  const state=details=>{const tick=details.querySelector(':scope>summary>input[data-group-switch]');return tick?(tick.checked?'all':tick.indeterminate?'some':'none'):null;};
  const count=details=>details.querySelector(':scope>summary').dataset.count;
  const groups=selector=>[...document.querySelectorAll(selector)].map(details=>[title(details),state(details),count(details)]);
  const rowName=row=>[...row.querySelector('label').childNodes].filter(node=>node.nodeType===3).map(node=>node.textContent).join('').trim();
  // Every category and group with a tick and a count, the dash where some of its layers show.
  result.categories=groups('#hud>details.layer-group');
  result.untickable=[...document.querySelectorAll('#hud details.layer-group')].filter(details=>!details.querySelector(':scope>summary>input[data-group-switch]')).map(details=>details.id);
  // The deposit bodies by band, strongest first, then by area.
  result.bands=[...document.querySelectorAll('#layers-deposits>details.band-group')].map(band=>[title(band),[...band.querySelectorAll(':scope>details.area-group')].map(area=>[title(area),[...area.querySelectorAll('.layer-row')].map(rowName)])]);
  // The models by area, then by level; the licence-wide model in its own group.
  result.models=['magnetics','ip'].map(method=>[...document.querySelectorAll(`#layers-${method} details.area-group`)].map(area=>[title(area),[...area.querySelectorAll(':scope>details.level-group')].map(level=>[title(level),[...level.querySelectorAll('.layer-row')].map(rowName)])]));
  result.charge=[...document.querySelectorAll('#layers-ip details.level-group')][0].querySelectorAll('.layer-row>label.shell').length&&[...[...document.querySelectorAll('#layers-ip details.level-group')][0].querySelectorAll('.layer-row>label.shell')].map(label=>label.textContent.trim());
  result.licenceWide=document.querySelector(`#hud input[data-i="${__LICENCE_WIDE__}"]`).closest('details.area-group').id;
  // A group's tick: pressed while some of its layers show it hides them all; pressed again it
  // shows them again.
  const ip=document.getElementById('layers-ip'),ipTick=ip.querySelector(':scope>summary>input');
  const shown=()=>S.bodies.map((_,i)=>visible[i]);const before=shown();
  result.ipBefore=[state(ip),count(ip)];
  ipTick.click();result.ipOff=[state(ip),count(ip),[7,8,10].map(i=>visible[i])];
  ipTick.click();result.ipBack=[state(ip),count(ip),JSON.stringify(shown())===JSON.stringify(before)];
  // A layer ticked by hand: its groups' ticks and counts follow at once.
  const west=document.querySelector('#hud input[data-i="9"]');west.click();
  result.westOff=[state(west.closest('details.area-group')),count(west.closest('details.area-group')),state(document.getElementById('layers-magnetics'))];
  west.click();
  // The arrow keys: down to the next heading, right to open a group and into it, left out to
  // its heading and to fold it.
  const press=key=>document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true,cancelable:true}));
  const at=()=>{const e=document.activeElement;return e.tagName==='SUMMARY'?'summary:'+e.parentElement.id:e.matches('input[data-group-switch]')?'tick:'+e.closest('details').id:e.tagName.toLowerCase()+(e.dataset.i!=null?':'+e.dataset.i:'');};
  const deposits=document.getElementById('layers-deposits');deposits.open=false;deposits.querySelector(':scope>summary').focus();
  const keys=[];keys.push(at());
  press('ArrowRight');keys.push([at(),deposits.open]);press('ArrowRight');keys.push(at());press('ArrowLeft');keys.push(at());press('ArrowLeft');keys.push([at(),deposits.open]);
  press('ArrowDown');keys.push(at());press('ArrowUp');keys.push(at());
  result.keys=keys;
  // The filter box: what is typed keeps its rows and the groups holding them, opened.
  const filter=document.getElementById('layer-filter'),empty=document.getElementById('layer-filter-empty');
  const type=text=>{filter.focus();filter.value=text;filter.dispatchEvent(new Event('input'));};
  const kept=()=>[...document.querySelectorAll('#hud .layer-row')].filter(row=>row.getClientRects().length).map(rowName);
  const opened=()=>[...document.querySelectorAll('#hud details.layer-group')].filter(details=>details.open&&details.getClientRects().length).map(details=>details.id);
  const openBefore=[...document.querySelectorAll('#hud details.layer-group')].map(details=>details.open);
  result.box=[filter.getAttribute('aria-label'),filter.placeholder,filter.type];
  type('resistivity');result.english=[kept(),opened().filter(id=>id.startsWith('layers-ip')).length>0,empty.hidden];
  type('Хувийн цахилгаан');result.mongolianName=[kept(),empty.hidden];
  type('zzzz');result.nothing=[kept(),empty.hidden,empty.textContent];
  filter.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
  result.cleared=[filter.value,empty.hidden,JSON.stringify([...document.querySelectorAll('#hud details.layer-group')].map(details=>details.open))===JSON.stringify(openBefore)];
  // A row's actions: hidden until the pointer or the keyboard is in the row.
  const row=document.querySelector('#hud input[data-i="9"]').closest('.layer-row'),actions=row.querySelector('.row-actions');
  for(let details=row.closest('details');details;details=details.parentElement.closest('details'))details.open=true;
  result.actions=[[...actions.querySelectorAll('button')].map(b=>[b.dataset.rowAction,b.getAttribute('aria-label')]),
   [...document.querySelector('#hud input[data-i="0"]').closest('.layer-row').querySelectorAll('button')].map(b=>b.dataset.rowAction)];
  document.activeElement.blur();result.hidden=getComputedStyle(actions).opacity;
  // They lie over the end of the row, so the row's name keeps the row's width.
  const rowBox=row.getBoundingClientRect(),nameBox=row.querySelector(':scope>label').getBoundingClientRect(),actionsBox=actions.getBoundingClientRect();
  result.overlay=[Math.round(rowBox.right-nameBox.right),Math.round(rowBox.right-actionsBox.right),Math.round(actionsBox.top-rowBox.top)];
  const button=action=>row.querySelector(`button[data-row-action="${action}"]`);
  button('frame').focus();result.focused=[getComputedStyle(actions).opacity,document.activeElement===button('frame')];
  // Frame: the view centred on the shell (easting -500, northing 250).
  button('frame').click();await sleep(150);result.framed=[Math.round(camera.target[0]+O[0]),Math.round(camera.target[1]+O[1])];
  // Isolate, and again to show all.
  button('isolate').click();result.isolated=[isolated&&isolated.kind,isolated&&isolated.index,button('isolate').getAttribute('aria-pressed'),visible[7]];
  button('isolate').click();result.unisolated=[isolated,button('isolate').getAttribute('aria-pressed')];
  // The shell's own opacity, on a slider beneath its row.
  const slider=row.querySelector('.layer-alpha');result.sliderBefore=[slider.hidden,button('opacity').getAttribute('aria-expanded'),bodyOpacity(9)];
  button('opacity').click();const range=slider.querySelector('input');range.value='0.5';range.dispatchEvent(new Event('input'));
  result.slider=[slider.hidden,button('opacity').getAttribute('aria-expanded'),document.activeElement===range,bodyOpacity(9)/bodyAlpha,bodyOpacity(8)/bodyAlpha];
  // Details.
  button('details').click();await sleep(50);result.details=[panels.open,document.getElementById('feature-inspector').dataset.feature];
  // In Mongolian: the groups, the counts, the filter and the actions' names.
  panels.show('layers');SceneI18n.set('mn');await sleep(50);
  result.mongolian=[groups('#hud>details.layer-group').slice(0,2),
   [...document.querySelectorAll('#layers-deposits>details.band-group')].map(title),
   document.getElementById('layer-filter').getAttribute('aria-label'),
   [...document.querySelector('#hud input[data-i="9"]').closest('.layer-row').querySelectorAll('button')].map(b=>b.getAttribute('aria-label')),
   document.querySelector(`#hud input[data-i="${__LICENCE_WIDE__}"]`).closest('details.area-group').querySelector(':scope>summary>.title').textContent];
  type('resistivity');result.mongolianFilter=kept();
  type('zzzz');result.mongolianNothing=[...document.querySelectorAll('#layer-filter-empty :is(b,span)')].map(e=>e.textContent).filter(Boolean);
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='tree-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
""".replace("__LICENCE_WIDE__", str(LICENCE_WIDE))


def test_the_layer_tree_groups_ticks_counts_filters_and_acts_on_its_layers(tmp_path):
    browser = require_browser("the layer tree")
    page = before_first_draw(render_scene_html(_view()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "tree-result", window="1400,900", budget_ms=10000, timeout=120
    )
    assert "error" not in result, (result.get("error"), result)
    # Every category and group holding a layer has a tick and a count of the layers it shows; a
    # group of only a choice of ground image (Maps) or of the view's aids (Display, which holds
    # the licence boundary and the sub-areas among them) has neither.
    assert result["categories"] == [
        ["Deposit hypotheses", "all", "7 of 7"],
        ["Drilling", "all", "1 of 1"],
        ["Geophysics", "some", "4 of 7"],
        ["Maps and remote sensing", None, None],
        ["Display", None, None],
    ]
    assert result["untickable"] == ["layers-maps", "layers-display"]
    # The deposit bodies by band, strongest first, then by area, each in its rank order; a body
    # whose run ranks barren ground first in the band of its leading model's evidence.
    porphyry = "Porphyry Cu-Mo(-Au) stockwork · weight"
    barren = f"{porphyry} 0.20 · barren ground first, weight 0.68"
    assert result["bands"] == [
        ["Very strong evidence", [["West", [f"#1 B0 · {porphyry} 0.70"]],
                                  ["East", ["#7 B6 · Intrusion-related gold (reduced) · weight 0.70"]]]],
        ["Strong evidence", [["West", [f"#2 B1 · {porphyry} 0.70"]]]],
        ["Positive evidence", [["West", [f"#3 B2 · {porphyry} 0.70"]], ["East", [f"#5 B4 · {barren}"]]]],
        ["Weak evidence", [["West", [f"#4 B3 · {porphyry} 0.70"]], ["East", [f"#6 B5 · {barren}"]]]],
    ]  # fmt: skip
    # The models by area, then by level, each shell named by its inversion; the licence-wide
    # model under Licence-wide, after the areas. The two chargeability shells of one inversion
    # share the level group of its chargeable thresholds, each with its own threshold.
    susceptibility = "Magnetic susceptibility ≥ 0.01 SI (fixed cutoff)"
    assert result["models"] == [
        [["West", [[susceptibility, ["3-D"]]]], ["Licence-wide", [[susceptibility, ["3-D"]]]]],
        [["East", [["Chargeability (chargeable threshold)", ["3-D", "3-D"]],
                   ["Resistivity ≥ 3,000 ohm m (fixed cutoff)", ["3-D"]]]]],
    ]  # fmt: skip
    assert result["charge"] == [
        "3-D Chargeability ≥ 12.5 mV/V (chargeable threshold)",
        "3-D Chargeability ≥ 30 mV/V (chargeable threshold)",
    ]
    assert result["licenceWide"] == "layers-magnetics-area-2"
    # A group's tick hides all its layers and shows again those it hid; a layer ticked by hand
    # moves its groups' ticks and counts at once.
    assert result["ipBefore"] == ["some", "2 of 5"]
    assert result["ipOff"] == ["none", "0 of 5", [False, False, False]]
    assert result["ipBack"] == ["some", "2 of 5", True]
    assert result["westOff"] == ["none", "0 of 1", "some"]
    # Right opens a group, then enters it; left leaves to its heading, then folds it; down and up
    # move through the headings and ticks shown.
    assert result["keys"] == [
        "summary:layers-deposits",
        ["summary:layers-deposits", True],
        "summary:layers-deposits-band-0",
        "summary:layers-deposits",
        ["summary:layers-deposits", False],
        "tick:layers-deposits",
        "summary:layers-deposits",
    ]
    # The filter keeps the rows of a group whose name holds what is typed, in English or in
    # Mongolian, opening the groups holding them; nothing found, it says so; Escape clears it and
    # the groups are folded as they were.
    assert result["box"] == ["Filter layers", "Filter layers", "search"]
    assert result["english"] == [["3-D"], True, True]
    assert result["mongolianName"] == [["3-D"], True]
    assert result["nothing"] == [
        [],
        False,
        "No layer matchesTry another name, in English or in Mongolian.",
    ]
    assert result["cleared"] == ["", True, True]
    # A shell's row and a deposit body's alike: frame, isolate, opacity and details (the owner's
    # request of 9 December 2026, where a deposit body, always solid, had no opacity of its own).
    # Faded out until the row is in use, and reached by the keyboard.
    assert result["actions"] == [
        [
            ["frame", "Zoom to the layer"],
            ["isolate", "Isolate"],
            ["opacity", "Opacity"],
            ["details", "Show details"],
        ],
        ["frame", "isolate", "opacity", "details"],
    ]
    assert result["hidden"] == "0" and result["focused"] == ["1", True]
    # The actions lie over the end of the row, at its top right, and take no width from its name.
    assert result["overlay"] == [0, 0, 0]
    assert result["framed"] == [-500, 250]
    assert result["isolated"][:3] == ["body", 9, "true"]
    assert result["unisolated"] == [None, "false"]
    assert result["sliderBefore"] == [True, "false", 1]
    # The slider opens focused and sets the shell's own opacity on top of the shells' opacity,
    # and no other shell's.
    assert result["slider"] == [False, "true", True, 0.5, 1]
    assert result["details"] == ["details", "body:9"]
    # In Mongolian.
    assert result["mongolian"] == [
        [["Ордын таамаглал", "all", "7-ээс 7"], ["Өрөмдлөг", "all", "1-ээс 1"]],
        ["Нотолгоо маш хүчтэй", "Нотолгоо хүчтэй", "Нотолгоо эерэг", "Нотолгоо сул"],
        "Давхарга шүүх",
        ["Давхарга руу ойртуулах", "Тусгаарлах", "Тод байдал", "Дэлгэрэнгүйг харуулах"],
        "Тусгай зөвшөөрлийн хэмжээнд",
    ]
    assert result["mongolianFilter"] == ["3D"]
    assert result["mongolianNothing"] == [
        "Тохирох давхарга алга",
        "Өөр нэрээр, англи эсвэл монголоор хайна уу.",
    ]


OUTSIDE_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  panels.show('layers');
  const title=details=>details.querySelector(':scope>summary>.title').textContent;
  const rowName=row=>[...row.querySelector('label').childNodes].filter(node=>node.nodeType===3).map(node=>node.textContent).join('').trim();
  const band=document.querySelector('#layers-deposits>details.band-group');
  result.band=[title(band),[...band.querySelectorAll(':scope>details.area-group')].map(area=>[title(area),[...area.querySelectorAll('.layer-row')].map(row=>[rowName(row),row.querySelector('small').textContent])])];
  SceneI18n.set('mn');
  const again=document.querySelector('#layers-deposits>details.band-group');
  result.mongolian=[...again.querySelectorAll('.layer-row small')].map(small=>small.textContent);
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='outside-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""


def test_a_body_ranked_in_no_area_is_listed_under_the_area_whose_survey_made_it(tmp_path):
    """A deposit body its run ranks in no area of the view's is listed under the area heading
    the inversion it was found in (``scope_area``, scene_deposits.deposit_bodies), after that
    area's own bodies whatever its rank, since its rank counts among other bodies than theirs,
    its row saying where it is ranked; in English and in Mongolian (the consistency audit of 7
    December 2026, F03)."""

    browser = require_browser("a body ranked in no area")
    scene = _view()
    outside = scene["bodies"][6]
    outside["scope_area"] = "West"
    outside["deposit"] |= {"area": None, "rank": 1, "ranked": 2}
    page = before_first_draw(render_scene_html(scene), OUTSIDE_CHECKS)
    result = browser_result(
        browser, tmp_path, page, "outside-result", window="1400,900", budget_ms=10000, timeout=120
    )
    assert "error" not in result, (result.get("error"), result)
    porphyry = "Porphyry Cu-Mo(-Au) stockwork · weight"
    assert result["band"] == [
        "Very strong evidence",
        [["West", [[f"#1 B0 · {porphyry} 0.70", "Magnetic body"],
                   ["#1 B6 · Intrusion-related gold (reduced) · weight 0.70",
                    "Chargeable body · ranked outside the detail areas"]]]],
    ]  # fmt: skip
    assert result["mongolian"][1].endswith(" · нарийвчилсан талбайнуудаас гадна эрэмбэлэгдсэн")
