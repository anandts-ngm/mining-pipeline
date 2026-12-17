"""The ranked anomaly bodies of the 3-D view: a panel of the action bar, opened by its button or
the B key, lists every deposit-hypothesis body of the scene once, in one table, a group of rows
for each detail area in the scene's order and the bodies ranked outside every area last, each row
giving the body's rank, id, leading deposit model, support ratio, barren ground's weight, depth to
top and volume as the scene records them; a heading sorts the bodies of every area, a second
press the other way, ties kept in rank order; a row goes to its body as the search does; in
English and in Mongolian; and a view without deposit bodies offers no list."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_search import _view

#: Each body's area, its rank there, its depth to top and its volume (the bodies of
#: tests/test_scene_deposit_glow.BODIES in order). The last two outside every area have equal
#: support ratios (1.8), so their run ranks them alike, second, as deposit_bands.ranked_bodies
#: does.
PLACES = [
    ("West", 1, 50.0, 2.0e6),
    ("West", 2, 120.0, 1.0e6),
    (None, 1, 30.0, 5.0e5),
    (None, 2, 200.0, 7.5e5),
    ("East", 2, 80.0, 3.0e6),
    (None, 2, 10.0, 2.5e5),
    ("East", 1, 300.0, 4.0e6),
]

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  const button=document.querySelector('#action-bar [data-panel=bodies]'),host=document.getElementById('bodies');
  const key=(name,extra={})=>window.dispatchEvent(new KeyboardEvent('keydown',{key:name,bubbles:true,cancelable:true,...extra}));
  const tables=()=>[...host.querySelectorAll('tbody')].map(group=>({caption:group.querySelector('tr.area th').textContent,
   rows:[...group.querySelectorAll('tr[data-key]')].map(row=>row.dataset.key)}));
  result.button=[button.hidden,button.dataset.tip,button.dataset.key];
  panels.show(null);key('b',{ctrlKey:true});result.withControl=panels.open;
  key('b');result.opened=[panels.open,document.getElementById('dock-title').textContent,host.hidden];
  key('B');result.closed=panels.open;
  button.click();result.clicked=panels.open;
  result.headings=[...host.querySelectorAll('thead th')].map(th=>[th.textContent,th.getAttribute('aria-sort'),th.className]);
  result.tip=host.querySelector('th[data-column="factor"] button').getAttribute('aria-description');
  result.tables=tables();
  // The rank each row gives, under its group's heading, and the one each body's label carries,
  // every body named (Label every anomaly body; the page opens naming only those that glow).
  result.rowRanks=[...host.querySelectorAll('tbody')].flatMap(group=>[...group.querySelectorAll('tr[data-key]')].map(row=>[row.dataset.key,group.querySelector('tr.area th').textContent,row.cells[0].textContent]));
  const place=SceneLabels.place;
  const labelled=()=>{let asked=[];SceneLabels.place=(candidates,...rest)=>{asked=candidates;return place(candidates,...rest);};
   draw();SceneLabels.place=place;return asked.filter(c=>c.kind==='deposit').map(c=>[c.key,c.text]);};
  labelEverything=true;result.labelRanks=labelled();labelEverything=false;
  result.note=host.querySelector('.note').textContent;
  result.first=[...host.querySelector('tbody tr[data-key]').cells].map(cell=>cell.textContent);
  result.gold=[...host.querySelector('tr[data-key="body:6"]').cells].map(cell=>cell.textContent);
  const sort=name=>host.querySelector(`th[data-column="${name}"] button`).click();
  sort('top');result.shallowest=[tables(),host.querySelector('th[data-column="top"]').getAttribute('aria-sort'),document.activeElement?.closest('th')?.dataset.column];
  sort('top');result.deepest=tables();
  sort('factor');result.strongest=[tables(),host.querySelector('th[data-column="factor"]').getAttribute('aria-sort'),host.querySelectorAll('th[aria-sort]').length];
  // A row goes to its body as the search does: its details open, the view framing it.
  host.querySelector('tr[data-key="body:3"]').click();await sleep(100);
  result.went=[panels.open,document.getElementById('feature-inspector').dataset.feature,Math.round(camera.target[0]+O[0])];
  result.outsideRank=[...document.querySelectorAll('#feature-inspector dt')].filter(dt=>dt.textContent==='Rank').map(dt=>dt.nextElementSibling?.textContent??'');
  // Back returns to the list; Enter on a row goes too.
  document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));result.back=panels.open;
  panels.show('bodies');const row=host.querySelector('tr[data-key="body:0"]');row.focus();
  row.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}));await sleep(100);
  result.entered=document.getElementById('feature-inspector').dataset.feature;
  SceneI18n.set('mn');panels.show('bodies');
  result.mn=[document.getElementById('dock-title').textContent,[...host.querySelectorAll('tr.area th')].at(-1).textContent,
   [...host.querySelectorAll('thead th')].map(th=>th.textContent),host.querySelector('.note').textContent];
  // The labels in Mongolian, framed on an area's body and then on one outside every area.
  result.mnLabels=labelled();
  host.querySelector('tr[data-key="body:2"]').click();await sleep(100);
  result.mnLabels.push(...labelled());
  SceneI18n.set('en');
 }catch(error){result.error=String(error.stack||error);}
 const out=document.createElement('pre');out.id='body-list-result';out.textContent=JSON.stringify(result);document.body.append(out);
},50));
"""

NONE = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const button=document.querySelector('#action-bar [data-panel=bodies]');
 panels.show(null);window.dispatchEvent(new KeyboardEvent('keydown',{key:'b',bubbles:true}));
 const out=document.createElement('pre');out.id='body-list-result';
 out.textContent=JSON.stringify({hidden:button.hidden,open:panels.open,rows:document.querySelectorAll('#bodies tr').length});
 document.body.append(out);
},50));
"""


def _ranked() -> dict:
    scene = _view()
    for body, (area, rank, top, volume) in zip(scene["bodies"], PLACES, strict=True):
        ranked = sum(1 for place in PLACES if place[0] == area)
        body["deposit"].update(
            area=area, rank=rank, ranked=ranked, depth_from_m=top, volume_m3=volume
        )
    return scene


def test_the_ranked_bodies_are_listed_by_area_sorted_and_reached_from_their_rows(tmp_path):
    browser = require_browser("the ranked body list")
    page = before_first_draw(render_scene_html(_ranked()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "body-list-result", window="1400,900", budget_ms=8000, timeout=120
    )
    assert "error" not in result, result["error"]
    assert result["button"] == [False, "Ranked anomaly bodies", "B"]
    # B, never with Ctrl, opens the panel and closes it again; the bar's button opens it too.
    assert result["withControl"] is None
    assert result["opened"] == ["bodies", "Ranked anomaly bodies", False]
    assert result["closed"] is None and result["clicked"] == "bodies"
    assert result["headings"] == [
        ["Rank", "ascending", "numeric"], ["Body", None, ""], ["Leading model", None, ""],
        ["Support ratio", None, "numeric"], ["Barren weight", None, "numeric"],
        ["Top depth", None, "numeric"], ["Volume", None, "numeric"],
    ]  # fmt: skip
    # A heading's tooltip says what its column holds.
    assert (
        result["tip"] == "The leading deposit model's weighted support ratio against barren ground"
    )
    # Every deposit body once: the areas in the scene's order, then those outside every area,
    # each by its rank.
    assert result["tables"] == [
        {"caption": "West · 2 bodies", "rows": ["body:0", "body:1"]},
        {"caption": "East · 2 bodies", "rows": ["body:6", "body:4"]},
        {"caption": "Outside the detail areas · 3 bodies", "rows": ["body:2", "body:3", "body:5"]},
    ]
    assert sorted(key for table in result["tables"] for key in table["rows"]) == [
        f"body:{k}" for k in range(len(PLACES))
    ]
    # Each body's label carries the rank its row gives, in the same grouping: the rank its run
    # gave it in its area, or among the bodies outside every area, bodies of equal support ratio
    # sharing one (here the last two outside, both second); the note says so. A body outside
    # every area says so after its rank, as its group's heading does, so its "#2" never reads
    # as an area's; a body in an area carries its rank alone.
    rows = {key: (heading, rank) for key, heading, rank in result["rowRanks"]}
    labels = dict(result["labelRanks"])
    assert sorted(labels) == sorted(rows), (labels, rows)
    for key, (heading, rank) in rows.items():
        area, place = PLACES[int(key.split(":")[1])][:2]
        label = labels[key]
        assert label.split(" ", 1)[0] == f"#{rank}" == f"#{place}", (key, label, rank)
        assert heading.startswith(area or "Outside the detail areas"), (key, heading)
        if area is None:
            assert label.startswith(f"#{rank} outside the areas · "), (key, label)
        else:
            assert "outside" not in label, (key, label)
    # In Mongolian in the words of its group's heading ("Нарийвчилсан талбайнуудаас гадна").
    mongolian = dict(result["mnLabels"])
    assert {"body:0", "body:2"} <= set(mongolian), mongolian
    for key, label in mongolian.items():
        area, place = PLACES[int(key.split(":")[1])][:2]
        if area is None:
            assert label.startswith(f"#{place} талбайнуудаас гадна · "), (key, label)
        else:
            assert label.startswith(f"#{place} ") and "гадна" not in label, (key, label)
    assert [rows[f"body:{k}"][1] for k in (2, 3, 5)] == ["1", "2", "2"]
    assert "Bodies of equal ratio share a rank, and the next rank skips as many" in result["note"]
    assert "a body's label carries the same rank" in result["note"]
    # The row says what the scene records.
    assert result["first"] == ["1", "B0", "Porphyry Cu-Mo", "180", "25 %", "50 m", "2,000,000 m³"]
    assert result["gold"] == [
        "1", "B6", "Intrusion-related Au", "180", "25 %", "300 m", "4,000,000 m³"
    ]  # fmt: skip
    # A heading sorts the bodies of every area, the shallowest first, and again the other way; the support ratio
    # the largest first, a tie kept in rank order.
    shallowest, sorted_by, focused = result["shallowest"]
    assert [table["rows"] for table in shallowest] == [
        ["body:0", "body:1"], ["body:4", "body:6"], ["body:5", "body:2", "body:3"]
    ]  # fmt: skip
    assert (sorted_by, focused) == ("ascending", "top")
    assert [table["rows"] for table in result["deepest"]] == [
        ["body:1", "body:0"], ["body:6", "body:4"], ["body:3", "body:2", "body:5"]
    ]  # fmt: skip
    strongest, sorted_by, marked = result["strongest"]
    assert [table["rows"] for table in strongest] == [
        ["body:0", "body:1"], ["body:6", "body:4"], ["body:2", "body:3", "body:5"]
    ]  # fmt: skip
    assert (sorted_by, marked) == ("descending", 1)
    # A row opens its body's details and frames it; Esc goes back to the list.
    assert result["went"] == ["details", "body:3", -720 + 240 * 3]
    # The details of a body outside every area say which bodies its rank counts among.
    assert all(" of 3 outside the detail areas" in rank for rank in result["outsideRank"]), result
    assert result["outsideRank"] and not any(
        "in its area" in rank for rank in result["outsideRank"]
    )
    assert result["back"] == "bodies"
    assert result["entered"] == "body:0"
    assert result["mn"] == [
        "Эрэмбэлсэн гажлын биетүүд",
        "Нарийвчилсан талбайнуудаас гадна · 3 биет",
        ["Эрэмбэ", "Биет", "Тэргүүлэх загвар", "Дэмжлэгийн харьцаа", "Хүдэржилтгүйн жин", "Оройн гүн", "Эзлэхүүн"],
        "Ажиллагааны эрэмбэлсэн ордын таамаглалын биетүүд: биетийн ул мөр хамгийн их давхцсан нарийвчилсан талбай бүрийн дотор, аль нэг талбайтай давхцаагүй биетүүдийг хамтад нь, тэргүүлэх ордын загварын хүдэржилтгүй чулуулагтай харьцуулсан жинлэсэн дэмжлэгийн харьцаагаар. Ижил харьцаатай биетүүд нэг эрэмбэтэй бөгөөд дараагийн эрэмбэ тэдний тоогоор алгасна; биетийн шошго ижил эрэмбийг заана. Тэдгээрийн дэмжлэгийн харьцаа ба жин нь хайгуулын үр дүн бөгөөд орд байх магадлал биш. Гарчиг дээр дарвал талбай бүрийн биетүүдийг эрэмбэлнэ; мөр дээр дарвал биет рүү нь очно.",
    ]  # fmt: skip


def test_a_view_without_deposit_bodies_offers_no_list(tmp_path):
    from tests.test_scene_opening import _licence, _terrain

    browser = require_browser("the ranked body list")
    scene = _licence()
    _terrain(scene)
    page = before_first_draw(render_scene_html(scene), NONE)
    result = browser_result(browser, tmp_path, page, "body-list-result", budget_ms=3000)
    assert result == {"hidden": True, "open": None, "rows": 0}
