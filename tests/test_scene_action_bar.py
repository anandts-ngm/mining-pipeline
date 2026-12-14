"""The 3-D view's action bar: a strip of icon buttons along the left edge, each opening one panel
beside it (the layers, the legend, the overview map, the details and, where the scene has
deposit bodies, the ranked anomaly bodies), one at a time; operated by the keyboard as a toolbar, named in English and Mongolian; the scene's labels keep clear of the open
panel and the opening view frames the licence beside it; a feature picked opens its details, and
closing them returns to the panel open before."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_record
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene
from tests.test_scene_labels import _crowded_scene
from tests.test_scene_toolbar import _view


def _checks(body: str) -> str:
    """``body`` run in the page once it has loaded, what it finds in ``result``, which the page
    then writes out for the test."""

    return (
        "window.addEventListener('load',()=>setTimeout(()=>{\n const result={};\n try{\n"
        + body
        + " }catch(e){result.error=String(e&&e.stack||e);}\n"
        " const out=document.createElement('pre');out.id='bar-result';"
        "out.textContent=JSON.stringify(result);document.body.append(out);\n},300));\n"
    )


PANELS = _checks(r"""
  const bar=document.getElementById('action-bar'),dock=document.getElementById('dock');
  const buttons=[...bar.querySelectorAll('button[data-panel]')];
  const ids=['hud','legend','minimap','panel','bodies'];
  // What shows: each panel's own element, the strip's pressed buttons and the panel's title.
  const state=()=>({open:panels.open,shown:ids.filter(id=>document.getElementById(id).checkVisibility()),dock:dock.checkVisibility(),
   expanded:buttons.filter(b=>b.getAttribute('aria-expanded')==='true').map(b=>b.dataset.panel),title:document.getElementById('dock-title').textContent});
  result.bar=[bar.getAttribute('role'),bar.getAttribute('aria-orientation'),bar.getAttribute('aria-label')];
  result.buttons=buttons.map(b=>[b.dataset.panel,b.getAttribute('aria-controls'),b.getAttribute('aria-label'),b.querySelector('scene-icon').getAttribute('name'),b.hidden]);
  result.opening=state();
  result.each={};
  for(const button of [...buttons.slice(1),buttons[0]]){if(button.hidden)continue;button.click();result.each[button.dataset.panel]=state();}
  // A press on the open panel's button closes it, and the scene is clear of panels.
  buttons[0].click();result.closed=state();
  // The close button closes the open panel too; H opens again the one last open, and closes it.
  buttons[1].click();document.getElementById('dock-close').click();result.closeButton=state();
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'h'}));result.reopened=state();
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'H'}));result.hidden=state();
  result.closeName=[document.getElementById('dock-close').getAttribute('aria-label'),document.getElementById('dock-close').getAttribute('aria-keyshortcuts')];
  // The overview map is drawn when its panel opens.
  buttons[2].click();const map=document.querySelector('#minimap canvas'),data=map.getContext('2d').getImageData(0,0,map.width,map.height).data;
  let painted=0;for(let i=3;i<data.length;i+=4)if(data[i])painted++;result.mapPainted=painted>50;
  // The legend says so when nothing shown has an entry, rather than open empty.
  buttons[1].click();for(const tick of document.querySelectorAll('#hud input[type=checkbox]:checked')){tick.checked=false;tick.dispatchEvent(new Event('change'));}
  updateLegend();result.emptyLegend=[document.getElementById('legend-empty').checkVisibility(),document.getElementById('legend-empty').textContent];
""")


def test_the_action_bar_opens_one_panel_at_a_time(tmp_path):
    browser = require_browser("the action bar's panels")
    page = before_first_draw(render_scene_html(_view()), PANELS)
    result = browser_result(browser, tmp_path, page, "bar-result", window="1400,900")
    assert "error" not in result, result["error"]
    assert result["bar"] == ["toolbar", "vertical", "Panels"]
    assert result["buttons"] == [
        ["layers", "hud", "Layers", "layers", False],
        ["legend", "legend", "Legend", "properties", False],
        ["map", "minimap", "Overview map", "path-search", False],
        ["details", "panel", "Details", "panel-stats", False],
        # A scene without deposit bodies offers no list of them (tests/test_scene_body_list.py).
        ["bodies", "bodies", "Ranked anomaly bodies", "numbered-list", True],
    ]
    # The page opens with the layer tree beside the strip.
    assert result["opening"] == {
        "open": "layers",
        "shown": ["hud"],
        "dock": True,
        "expanded": ["layers"],
        "title": "Layers",
    }
    # Each button opens its own panel and closes the one open before.
    for name, element, title in (
        ("layers", "hud", "Layers"),
        ("legend", "legend", "Legend"),
        ("map", "minimap", "Overview map"),
        ("details", "panel", "Details"),
    ):
        assert result["each"][name] == {
            "open": name,
            "shown": [element],
            "dock": True,
            "expanded": [name],
            "title": title,
        }, name
    clear = {"open": None, "shown": [], "dock": False, "expanded": [], "title": ""}
    assert result["closed"] == clear and result["closeButton"] == clear
    assert result["reopened"]["open"] == "legend" and result["hidden"] == clear
    assert result["closeName"] == ["Close the panel", "H"]
    assert result["mapPainted"] is True
    assert result["emptyLegend"] == [True, "No layer shown has a legend."]


KEYBOARD = _checks(r"""
  const bar=document.getElementById('action-bar'),tooltip=document.getElementById('tooltip');
  const buttons=[...bar.querySelectorAll('button[data-panel]')];
  const key=(target,name)=>target.dispatchEvent(new KeyboardEvent('keydown',{key:name,bubbles:true}));
  // One stop of the Tab key: the open panel's button.
  result.stops=buttons.map(b=>b.tabIndex);
  buttons[0].focus();
  const own=buttons[0].getBoundingClientRect(),tip=tooltip.getBoundingClientRect();
  result.focus=[buttons[0].matches(':focus-visible'),getComputedStyle(buttons[0]).outlineStyle,tooltip.hidden?null:tooltip.textContent,tip.left>=own.right,Math.abs((tip.top+tip.bottom)/2-(own.top+own.bottom)/2)<2];
  // The arrow keys, Home and End move along the strip, wrapping at its ends.
  const at=()=>buttons.indexOf(document.activeElement);
  const moves=[];
  for(const name of ['ArrowDown','ArrowDown','ArrowUp','End','ArrowDown','Home','ArrowUp']){key(document.activeElement,name);moves.push(at());}
  result.moves=moves;result.movedStops=buttons.map(b=>b.tabIndex);
  // Enter presses the focused button as a click does; Esc on the strip closes its panel.
  document.activeElement.click();result.opened=panels.open;
  key(document.activeElement,'Escape');result.escaped=[panels.open,document.activeElement===buttons[3]];
  // Esc inside a panel closes it and gives the focus back to its button.
  buttons[0].click();const summary=document.querySelector('#hud>details>summary');summary.focus();
  key(summary,'Escape');result.fromPanel=[panels.open,document.activeElement===buttons[0],document.getElementById('hud').hidden];
  // Esc in a list closes the list's choices, not the panel.
  buttons[0].click();for(const group of document.querySelectorAll('#hud details'))group.open=true;
  const list=document.querySelector('#hud select');if(list){list.focus();key(list,'Escape');}result.fromList=panels.open;
  // A panel closed from code while the focus is inside it hands the focus to the strip.
  summary.focus();panels.show(null);result.handedBack=document.activeElement===buttons[0];
  // In Mongolian: the strip, its buttons, the panel's title and its close button.
  buttons[0].click();SceneI18n.set('mn');
  result.mongolian=[bar.getAttribute('aria-label'),...buttons.map(b=>b.getAttribute('aria-label')),document.getElementById('dock-title').textContent,document.getElementById('dock-close').getAttribute('aria-label')];
  buttons[1].focus();result.mongolianTip=tooltip.textContent;
""")


def test_the_action_bar_is_a_toolbar_for_the_keyboard_and_speaks_mongolian(tmp_path):
    browser = require_browser("the action bar's keyboard")
    page = before_first_draw(render_scene_html(_view()), KEYBOARD)
    result = browser_result(browser, tmp_path, page, "bar-result", window="1400,900")
    assert "error" not in result, result["error"]
    assert result["stops"] == [0, -1, -1, -1, -1]
    # The keyboard's focus shows Blueprint's ring and the button's name beside it, on its right.
    assert result["focus"] == [True, "solid", "Layers", True, True]
    # The keys pass over a button the scene does not offer.
    assert result["moves"] == [1, 2, 1, 3, 0, 0, 3]
    assert result["movedStops"] == [-1, -1, -1, 0, -1]
    assert result["opened"] == "details"
    assert result["escaped"] == [None, True]
    assert result["fromPanel"] == [None, True, True]
    assert result["fromList"] == "layers"
    assert result["handedBack"] is True
    assert result["mongolian"] == [
        "Самбарууд",
        "Давхаргууд",
        "Тэмдэглэгээ",
        "Тойм зураг",
        "Дэлгэрэнгүй",
        "Эрэмбэлсэн гажлын биетүүд",
        "Давхаргууд",
        "Самбарыг хаах",
    ]
    assert result["mongolianTip"] == "Тэмдэглэгээ"


DETAILS = _checks(r"""
  draw();
  const details=document.getElementById('feature-inspector'),back=()=>details.querySelector('.inspection-header>button');
  const click=(x,y)=>{for(const [name,kind] of [['pointerdown','PointerEvent'],['pointerup','PointerEvent'],['click','MouseEvent']])canvas.dispatchEvent(new window[kind](name,{bubbles:true,clientX:x,clientY:y,button:0}));};
  // A click on the body opens its details in place of the layer tree.
  const point=project(65,55,0);click(point.x,point.y);
  result.picked=[panels.open,details.hidden,details.dataset.feature];
  // Back returns to the layer tree, which was open before.
  back().click();result.back=[panels.open,details.hidden];
  // From the legend: Esc returns to the legend; with no panel open, closing leaves none.
  document.querySelector('[data-panel=legend]').click();inspector.inspect('body:0');result.fromLegend=panels.open;
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));result.escToLegend=panels.open;
  document.getElementById('dock-close').click();inspector.inspect('hole:0');result.fromNone=panels.open;
  back().click();result.backToNone=panels.open;
  // Details opened from the strip stay open when the reader goes back from a feature.
  document.querySelector('[data-panel=details]').click();inspector.inspect('body:0');back().click();
  result.ownDetails=[panels.open,document.getElementById('scene-overview').checkVisibility()];
  // A click on empty ground closes a feature's details as Back does.
  document.querySelector('[data-panel=layers]').click();inspector.inspect('body:0');click(4,innerHeight-40);result.emptyGround=panels.open;
""")


def test_a_picked_feature_opens_its_details_and_closing_them_returns(tmp_path):
    browser = require_browser("the details panel")
    scene = _scene()
    # The body: a slab of 20 m cells under the whole square, its top at the ground's height.
    centres = [[x, y, -10.0] for x in range(-90, 100, 20) for y in range(-90, 100, 20)]
    scene["bodies"][0]["cell_mask"] = cell_record(centres, 20.0)
    page = before_first_draw(render_scene_html(scene), DETAILS)
    result = browser_result(browser, tmp_path, page, "bar-result", window="1200,800")
    assert "error" not in result, result["error"]
    assert result["picked"] == ["details", False, "body:0"]
    assert result["back"] == ["layers", True]
    assert result["fromLegend"] == "details" and result["escToLegend"] == "legend"
    assert result["fromNone"] == "details" and result["backToNone"] is None
    assert result["ownDetails"] == ["details", True]
    assert result["emptyGround"] == "layers"


LABELS = _checks(r"""
  const dock=document.getElementById('dock'),bar=document.getElementById('action-bar');
  // Carry the crowded area to the left of the screen, where the panels stand.
  camera.pan(-canvas.clientWidth*0.3,0,canvas.clientHeight);draw();
  const covered=()=>{const boxes=[dock,bar].filter(e=>e.checkVisibility()).map(e=>e.getBoundingClientRect());
   const labels=[...document.querySelectorAll('#labels div')].map(l=>l.getBoundingClientRect());
   return [labels.length,labels.filter(l=>boxes.some(b=>l.left<b.right&&b.left<l.right&&l.top<b.bottom&&b.top<l.bottom)).length];};
  result.panels={};
  for(const name of ['layers','legend','map','details',null]){panels.show(name);if(name==='layers')for(const d of document.querySelectorAll('#hud details'))d.open=true;draw();
   result.panels[String(name)]=[...covered(),Math.round(dock.checkVisibility()?dock.getBoundingClientRect().right:bar.getBoundingClientRect().right)];}
""")


def test_the_labels_keep_clear_of_the_open_panel(tmp_path):
    browser = require_browser("the labels beside the panels")
    page = before_first_draw(render_scene_html(_crowded_scene()), LABELS)
    result = browser_result(
        browser, tmp_path, page, "bar-result", window="1200,800", budget_ms=5000
    )
    assert "error" not in result, result["error"]
    edges = []
    for name, (written, covered, edge) in result["panels"].items():
        assert written > 0 and covered == 0, (name, result)
        edges.append(edge)
    # Each panel takes its own width; closed, only the strip remains.
    layers, legend, overview, details, closed = edges
    assert details > layers > legend > overview > closed == 40, edges


SMALL = _checks(r"""
  const box=id=>document.getElementById(id).getBoundingClientRect();
  const status=box('coords'),toolbar=document.getElementById('toolbar');
  result.toolbar=[toolbar.scrollWidth<=toolbar.clientWidth,[...toolbar.querySelectorAll('button')].filter(b=>b.checkVisibility()).every(b=>{const r=b.getBoundingClientRect();return r.right<=innerWidth&&r.left>=0;})];
  result.fits={};
  for(const name of ['layers','legend','map','details']){panels.show(name);if(name==='layers')for(const d of document.querySelectorAll('#hud details'))d.open=true;
   if(name==='details')inspector.inspect('hole:0');
   const dock=box('dock');result.fits[name]=[dock.bottom<=status.top,dock.right<=innerWidth,dock.top>=box('toolbar').bottom];}
  // The opening view still frames the licence beside the panel at this size.
  panels.show('layers');openingView();draw();const rect=openArea();
  result.openLeft=(rect[0]+1)/2*canvas.clientWidth>box('dock').right;
""")


def test_a_small_screen_keeps_every_control_and_panel_in_view(tmp_path):
    browser = require_browser("the view on a small screen")
    page = before_first_draw(render_scene_html(_view()), SMALL)
    result = browser_result(browser, tmp_path, page, "bar-result", window="1280,720")
    assert "error" not in result, result["error"]
    assert result["toolbar"] == [True, True]
    assert result["fits"] == dict.fromkeys(("layers", "legend", "map", "details"), [True] * 3)
    assert result["openLeft"] is True
