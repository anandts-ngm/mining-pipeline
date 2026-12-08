"""How the 3-D view opens: on the licence filling four fifths of the screen beside the panels at
the oblique angle, turning about its middle, Reset returning there; on a ground that is the
terrain wherever it is drawn, opaque where nothing lies beneath it and see-through over what does,
its image and grey relief faded alike by the ground opacity; over a slate backdrop rather than a
black one; with sections filtered far off as the ground images are; with a shell's small
pieces hidden, one switch away from shown; and, in a browser without WebGL 2, not at all, saying
why."""

from __future__ import annotations

import base64

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image, textured_mesh
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene


def _result(tmp_path, scene, script, name, window="1200,800", head=""):
    """Run ``script`` in the page once it has loaded; it calls ``done()`` when it has written
    what it found into ``result``, possibly after waiting for a texture. ``context`` is the
    canvas's WebGL 2 context. ``head`` opens the page's head, ahead of every script of its own."""

    browser = require_browser("the view's opening")
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const context=canvas.getContext('webgl2');
 const done=()=>{result.glError=context.getError();const out=document.createElement('pre');out.id='__NAME__';out.textContent=JSON.stringify(result);document.body.append(out);};
 const guard=step=>()=>{try{step();}catch(e){result.error=String(e&&e.stack||e);done();}};
 const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
 const rgb=(data,x,y)=>{const i=4*((canvas.height-1-Math.round(y))*canvas.width+Math.round(x));return [data[i],data[i+1],data[i+2]];};
 const at=(data,[e,n,z])=>{const p=project(e,n,z);return rgb(data,p.x,p.y);};
 guard(()=>{__SCRIPT__})();
},400));
""".replace("__SCRIPT__", script).replace("__NAME__", name)
    page = before_first_draw(render_scene_html(scene), checks)
    if head:
        assert page.count("<head>") == 1
        page = page.replace("<head>", "<head>" + head)
    result = browser_result(browser, tmp_path, page, name, window=window, budget_ms=5000)
    assert "error" not in result and result["glError"] == 0, result
    return result


def _licence():
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    scene["bounds"].update(emin=-1000, emax=1000, nmin=-500, nmax=500, zmin=-60, zmax=20)
    scene["view_span_m"] = 2000
    scene["boundary"] = [[[-1000, -500], [1000, -500], [1000, 500], [-1000, 500], [-1000, -500]]]
    return scene


FRAMING = r"""
  draw();
  const share=()=>{const rect=openArea(),points=S.boundary[0].map(([e,n])=>{const p=mulVec(currentMvp,[e-O[0],n-O[1],(GZ(e,n)-O[2])*vexag,1]);return [p[0]/p[3],p[1]/p[3]];});
   const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]);
   return {across:(Math.max(...xs)-Math.min(...xs))/(rect[2]-rect[0]),up:(Math.max(...ys)-Math.min(...ys))/(rect[3]-rect[1]),
    middle:[((Math.max(...xs)+Math.min(...xs))/2-(rect[0]+rect[2])/2),((Math.max(...ys)+Math.min(...ys))/2-(rect[1]+rect[3])/2)],
    left:(Math.min(...xs)+1)/2*canvas.clientWidth,dock:document.getElementById('dock').getBoundingClientRect().right};};
  result.opening={...share(),yaw:camera.yaw,pitch:camera.pitch,target:camera.target};
  camera.rotate(120,-40);camera.pan(30,10,canvas.clientHeight);camera.zoom(-500);draw();result.moved=share();
  document.getElementById('view-reset').click();result.reset={...share(),target:camera.target};
  done();
"""


def test_the_view_opens_on_the_licence_filling_four_fifths_beside_the_panels(tmp_path):
    result = _result(tmp_path, _licence(), FRAMING, "framing-result")
    opening = result["opening"]
    # The licence's larger extent on the screen is four fifths of the part no panel covers, its
    # other within it, in the middle of that part with the box drawn beneath it (which shifts
    # it up a little), wholly right of the action bar and the layer tree open beside it.
    assert abs(max(opening["across"], opening["up"]) - 0.8) < 0.01, opening
    assert min(opening["across"], opening["up"]) <= 0.81
    across, up = opening["middle"]
    assert abs(across) < 0.01 and 0 <= up < 0.05, opening
    assert opening["left"] > opening["dock"] > 40, opening
    # At the oblique angle, turning about the licence's middle.
    assert (opening["yaw"], opening["pitch"]) == (0.6, 0.9)
    east, north, _ = opening["target"]
    assert abs(east) < 1e-6 and abs(north) < 1e-6
    # Reset (and R) comes back to it from wherever the reader went.
    assert abs(result["moved"]["across"] - opening["across"]) > 0.05
    for key in ("across", "up"):
        assert abs(result["reset"][key] - opening[key]) < 1e-6
    assert result["reset"]["target"] == opening["target"]


def _terrain(scene, height=0.0, cells=41):
    """A flat terrain over the licence and 200 m beyond it."""

    scene["terrain"] = {
        "nx": cells,
        "ny": cells,
        "extent": [-1200, -700, 1200, 700],
        "z": base64.b64encode(np.full(cells * cells, height, dtype="<f4").tobytes()).decode(),
        "observed_valid": [True] * (cells * cells),
        "derived_interpolated": [False] * (cells * cells),
        "min": height,
        "max": height,
    }


GROUND = r"""
  const wait=guard(()=>{const ground=surfaces[surfaceIndex];if(!ground||ground.status!=='ready'){draw();setTimeout(wait,20);return;}
   showGround=showFloor=false;camera.orient(0,0);draw();
   // In the image, clear of the body; in the strip the image leaves clear; beyond the image's
   // extent on the terrain; and over the body beneath the ground.
   const read=()=>{const data=pixels();return {image:at(data,[-500,300,0]),slit:at(data,[50,300,0]),beyond:at(data,[1100,300,0]),body:at(data,[-500,-170,0])};};
   Object.assign(result,read());
   const data=pixels();result.backdrop=[rgb(data,canvas.width/2,2),rgb(data,canvas.width/2,canvas.height-3)];
   const slider=document.getElementById('alp');result.opacity=[groundOpacity,groundOverSolids,slider.value];
   const grounded=()=>{const p=project(-500,300,0);return threePick(p.x,p.y)?.key==='ground';};
   result.label=slider.closest('label').textContent.trim();result.picked=[grounded()];
   // The ground opacity control, as the reader moves it: half way, then to nothing.
   const slide=value=>{slider.value=String(value);slider.dispatchEvent(new Event('input'));};
   slide(0.5);result.half=read();result.picked.push(grounded());
   slide(0);result.none=read();result.picked.push(grounded());
   // None in the image list: the grey relief alone, faded by the same control.
   slide(1);const list=document.getElementById('drape');list.value='-1';list.dispatchEvent(new Event('change'));
   result.relief=read();result.picked.push(grounded());slide(0.5);result.reliefHalf=read();slide(0);result.reliefNone=read();
   result.picked.push(grounded());done();});
  wait();
"""


def test_the_ground_has_no_holes_and_its_opacity_fades_all_of_it(tmp_path):
    """A ground image clear along a strip (a satellite scene masked to a licence's excluded
    corridor) and short of the terrain's edge: the strip and the terrain beyond show the
    terrain's grey relief, not the background; the page opens at ground opacity 1, the image
    drawn in its own colour where nothing lies beneath it and at the view's 30 % over a body
    under the ground; the backdrop is a slate gradient, lighter at the top. The ground opacity
    control fades the whole ground, image and relief alike (the owner's report of 25 November
    2026 that at 0 the ground still showed): at 0.5 every pixel of the ground lies half way
    between its colour and the backdrop's, at 0 no ground is drawn or picked and the body shows
    whole. With None chosen the ground is the grey relief, faded by the same control."""

    scene = _licence()
    _terrain(scene)
    rgba = np.zeros((10, 20, 4), np.uint8)
    rgba[...] = (200, 60, 30, 255)
    rgba[:, 10, 3] = 0
    scene["surfaces"] = [{"name": "Natural colour", "extent": [-1000, -500, 1000, 500], **ground_image(rgba, (-1000, -500, 1000, 500))}]  # fmt: skip
    scene["ground_opacity_over_solids"] = 0.3
    body = np.array(
        [[-560, -260, -40], [-440, -260, -40], [-440, -140, -40], [-560, -140, -40]], float
    )
    scene["bodies"][0].update(encode_display_surface(body, np.array([[0, 1, 2], [0, 2, 3]])))
    scene["bodies"][0]["colour"] = [0.1, 0.3, 0.9]
    result = _result(tmp_path, scene, GROUND, "ground-result")
    assert result["opacity"] == [1, 0.3, "1"] and result["label"] == "Ground opacity"
    assert result["image"] == [200, 60, 30], result
    # The relief: a neutral grey, lit from the north-west at 45 degrees.
    for grey in (result["slit"], result["beyond"]):
        assert max(grey) - min(grey) < 20 and 80 < np.mean(grey) < 140, result
    # Over the body the ground is 30 % of its colour: the body's blue shows through it.
    red, green, blue = result["body"]
    assert blue > 90 and red < 200 and blue - 30 > green / 2, result
    top, bottom = result["backdrop"]
    assert np.mean(top) > np.mean(bottom) + 15 and np.mean(bottom) > 20, result
    # At nothing no ground is drawn: the image, the strip and the terrain beyond show the
    # backdrop (one row of the screen, so one shade of its gradient).
    half, none = result["half"], result["none"]
    backdrop = np.array(none["image"])
    for point in ("slit", "beyond"):
        assert np.abs(np.array(none[point]) - backdrop).max() <= 3, result
    assert np.abs(backdrop - np.array(result["image"])).max() > 60, result
    # Half way every pixel of the ground, image and relief alike, lies half way between its
    # colour and the backdrop's.
    for point in ("image", "slit", "beyond"):
        expected = (np.array(result[point]) + np.array(none[point])) / 2
        assert np.abs(np.array(half[point]) - expected).max() <= 3, (point, result)
    # The body shows through more as the ground opacity is lowered, and whole at nothing.
    blueness = [pixel[2] - pixel[0] for pixel in (result["body"], half["body"], none["body"])]
    assert blueness[0] < blueness[1] < blueness[2], result
    assert none["body"][2] > 150 and none["body"][0] < 60, result
    # The cursor, the measure and the camera pick the ground where it is drawn, not at nothing.
    assert result["picked"] == [True, True, False, True, False], result
    # None: the grey relief alone over the whole terrain, faded by the same control.
    relief = np.array(result["beyond"])
    for point in ("image", "slit", "beyond"):
        assert np.abs(np.array(result["relief"][point]) - relief).max() <= 3, (point, result)
        expected = (relief + np.array(none[point])) / 2
        assert np.abs(np.array(result["reliefHalf"][point]) - expected).max() <= 3, result
        assert np.abs(np.array(result["reliefNone"][point]) - none[point]).max() <= 3, result


SECTIONS = r"""
  // The licence boundary is left out: seen from the side far off, its line, a few pixels wide on
  // the screen however far, lies over the section.
  S.bodies.forEach((_,i)=>{visible[i]=false;});groundOpacity=0;showGround=showFloor=showBoundary=false;
  const wait=guard(()=>{if(three?.pending()!==0||!textured.every(m=>m.geometry==='ready')){draw();setTimeout(wait,20);return;}
   camera.orient(0,1.5);
   const read=points=>{const data=pixels();return points.map(point=>at(data,point));};
   camera.frame([0-O[0],0-O[1],(-20-O[2])*vexag],100);result.close=read(__CLOSE__);
   camera.frame([50-O[0],0-O[1],(-20-O[2])*vexag],6000);result.far=read(__FAR__);
   done();});
  wait();
"""
#: Where the section test reads the view (east, north, RL): close up, the middles of two
#: neighbouring pixels of the section's checker, a black one and a white one.
SECTION_CLOSE = [(-0.625, 0.0, -19.6875), (0.625, 0.0, -19.6875)]
#: Far off, the middles of the section and of the strip.
SECTION_FAR = [(0.0, 0.0, -20.0), (100.0, 0.0, -20.0)]


def test_a_section_is_filtered_far_off_as_a_ground_image_and_a_colour_strip_is_not(tmp_path):
    """A section of a black and white checker, 64 pixels by 64 over 80 m by 40 m: close up each
    of its pixels is drawn whole, by nearest pixel; far off, many of its pixels to each of the
    screen's, it is filtered between its mipmap levels to grey. A colour strip a sample marker
    takes one swatch of, its swatches alternating, is read pixel by pixel alone: far off it is
    its swatch's colour exactly, blended with no neighbour."""

    scene = _licence()
    square = np.array([[-40, 0, -40], [40, 0, -40], [40, 0, 0], [-40, 0, 0]], float)
    uv = np.array([[0, 1], [1, 1], [1, 0], [0, 0]], float)
    checker = (np.add.outer(np.arange(64), np.arange(64)) % 2).astype(np.uint8) * 255
    section = np.dstack([checker, checker, checker, np.full_like(checker, 255)])
    strip = np.zeros((1, 5, 4), np.uint8)
    strip[...] = (30, 90, 200, 255)
    strip[0, 1::2] = (240, 200, 30, 255)
    scene["textured"] = [
        textured_mesh(
            "Section",
            "IP sections: chargeability",
            square,
            [[0, 1, 2], [0, 2, 3]],
            uv,
            section,
            legend={},
            visible=True,
            nearest=True,
        ),  # fmt: skip
        textured_mesh(
            "Samples",
            "Surface samples: Cu",
            square + [100, 0, 0],
            [[0, 1, 2], [0, 2, 3]],
            np.full((4, 2), 0.5),
            strip,
            legend={},
            visible=True,
            nearest=True,
        ),  # fmt: skip
    ]
    checks = SECTIONS.replace("__CLOSE__", str([list(p) for p in SECTION_CLOSE]))
    checks = checks.replace("__FAR__", str([list(p) for p in SECTION_FAR]))
    result = _result(tmp_path, scene, checks, "section-result")
    black, white = (np.array(pixel) for pixel in result["close"])
    assert black.max() < 30 and white.min() > 225, result["close"]
    far_section, far_strip = (np.array(pixel) for pixel in result["far"])
    assert np.all((far_section > 60) & (far_section < 196)), result["far"]
    assert np.abs(far_strip - [30, 90, 200]).max() <= 2, result["far"]


def _cube(centre, half):
    corners = np.array([[x, y, z] for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)], float)
    faces = [[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4],
             [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]]  # fmt: skip
    return np.asarray(centre) + half * corners, np.array(faces)


def _sheet(centre, half):
    """An open, flat square piece of side 2 x ``half``: two triangles, no volume."""

    corners = np.array([[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0]], float)
    return np.asarray(centre) + half * corners, np.array([[0, 1, 2], [0, 2, 3]])


PIECES = r"""
  draw();result.opened=hideSmallPieces;
  const tick=document.getElementById('pieces');result.label=tick.parentElement.textContent.trim();
  const small=project(300,0,-30);
  result.pickedBefore=inspector.pick(small.x,small.y)?.key||null;
  tick.click();draw();result.shown=hideSmallPieces;
  result.pickedAfter=inspector.pick(small.x,small.y)?.key||null;
  result.notes=document.getElementById('scene-qualifications').textContent.includes('Hide pieces smaller than 8 model cells');
  tick.click();draw();result.hidden=hideSmallPieces;
  done();
"""


def test_a_shells_small_pieces_open_hidden_one_switch_away_from_shown(tmp_path):
    """A shell of four pieces on a 25 m model: closed blocks of 100 m and 20 m and open sheets
    of 100 m and 20 m square, a shell cut by the ground. The 20 m pieces are under the eight cells
    (125,000 m3) the switch leaves out, the open sheet by its bounding box with each side at least
    one cell, as it bounds no volume. It opens without the small pieces, the small block not
    picked (the owner's decision of 3 December 2026); switched off, the small block is picked,
    and About says what the switch does. What is drawn either way is test_scene_three_engine's."""

    scene = _licence()
    big, big_faces = _cube((-300, 0, -40), 50.0)
    small, small_faces = _cube((300, 0, -30), 10.0)
    pieces = [(big, big_faces), (small, small_faces), _sheet((0, 300, -20), 50.0)]
    pieces.append(_sheet((0, -300, -20), 10.0))
    points, faces, offset = [], [], 0
    for piece_points, piece_faces in pieces:
        points.append(piece_points)
        faces.append(piece_faces + offset)
        offset += len(piece_points)
    points, faces = np.vstack(points), np.vstack(faces)
    scene["bodies"][0].update(encode_display_surface(points, faces))
    scene["bodies"][0]["display_cell_m"] = 25.0
    result = _result(tmp_path, scene, PIECES, "pieces-result")
    assert result["opened"] is True, result
    assert result["label"] == "Hide pieces smaller than 8 model cells"
    assert result["pickedBefore"] != "body:0", result
    assert result["shown"] is False and result["pickedAfter"] == "body:0", result
    assert result["notes"] is True and result["hidden"] is True


#: Put before the page's first frame: counts the frames the page draws, and records what three.js
#: holds as the surface decoder becomes ready, and once every shown layer is in.
DECODER_WAIT = r"""
const __seen={draws:0};{const first=draw;draw=function(){__seen.draws++;return first();};}
decoderReady.then(()=>{__seen.ready={draws:__seen.draws,pending:three.pending(),states:meshes.map((_,i)=>three.state(`body:${i}`))};
 const settle=()=>{if(three.pending()!==0){setTimeout(settle,20);return;}
  setTimeout(()=>{const out=document.createElement('pre');out.id='decoder-wait';
   out.textContent=JSON.stringify({...__seen,drawn:__seen.draws-__seen.ready.draws,states:meshes.map((_,i)=>three.state(`body:${i}`)),ready:__seen.ready});
   document.body.append(out);},200);};
 settle();});
"""


def test_the_surfaces_written_into_the_page_are_drawn_in_one_frame_once_the_decoder_is_ready(
    tmp_path,
):
    """Forty bodies written into the page wait for meshoptimizer's decoder, shown as loading and
    counted among the loads in flight, and are all drawn in the one frame drawn once it is ready,
    not a frame each (which made Nudengiin Khar's view a second slower to open)."""

    browser = require_browser("the surfaces waiting for the decoder")
    scene = _licence()
    body = scene["bodies"][0]
    cubes = [encode_display_surface(*_cube((40.0 * k - 800, 0, -30), 10.0)) for k in range(40)]
    scene["bodies"] = [{**body, "name": f"Body {k}", **cube} for k, cube in enumerate(cubes)]
    page = before_first_draw(render_scene_html(scene), DECODER_WAIT)
    result = browser_result(browser, tmp_path, page, "decoder-wait", budget_ms=5000)
    ready = result["ready"]
    assert ready["pending"] == 1 and ready["states"] == ["loading"] * 40, result
    assert result["states"] == ["ready"] * 40, result
    assert 1 <= result["drawn"] <= 3, result


#: Put at the top of the page's head: the browser lacks what ``__TAKE__`` takes away, and the
#: reader last chose ``__LANGUAGE__``; once the page has loaded, what it says and any error it
#: raised.
WITHOUT = r"""<script>
__TAKE__
localStorage.setItem('mining-pipeline.scene.language','__LANGUAGE__');
const raised=[];addEventListener('error',e=>raised.push(String(e.message)));addEventListener('unhandledrejection',e=>raised.push(String(e.reason)));
addEventListener('load',()=>setTimeout(()=>{const warning=document.getElementById('warn'),out=document.createElement('pre');
 out.id='without';out.textContent=JSON.stringify({shown:!warning.hidden,text:warning.textContent,missing:warning.dataset.missing,raised});document.body.append(out);},300));
</script>"""
NO_WEBGL2 = "HTMLCanvasElement.prototype.getContext=(get=>function(kind,...rest){return kind==='webgl2'?null:get.call(this,kind,...rest);})(HTMLCanvasElement.prototype.getContext);"
NO_WEBASSEMBLY = "delete globalThis.WebAssembly;"


def _said_without(tmp_path, take: str, language: str):
    browser = require_browser("a browser that cannot draw the view")
    page = render_scene_html(_licence())
    assert page.count("<head>") == 1
    head = WITHOUT.replace("__TAKE__", take).replace("__LANGUAGE__", language)
    return browser_result(
        browser, tmp_path, page.replace("<head>", "<head>" + head), "without", language=None
    )


@pytest.mark.parametrize(
    ("language", "words"),
    [
        (
            "en",
            "This view needs WebGL 2, which this browser does not offer. Open it in a current "
            "Chrome, Edge, Firefox or Safari.",
        ),
        (
            "mn",
            "Энэ харагдацад WebGL 2 шаардлагатай боловч энэ хөтөч үүнийг дэмждэггүй. Chrome, "
            "Edge, Firefox эсвэл Safari-ийн шинэ хувилбараар нээнэ үү.",
        ),
    ],
)
def test_a_browser_without_webgl2_is_told_the_view_needs_it(tmp_path, language, words):
    """three.js draws the view with WebGL 2. A browser that gives none (Safari before 15, or one
    with WebGL switched off) draws no view: the page says so in the reader's language, names the
    browsers that draw it, and raises no error. The notice is marked, so the site's check before
    publishing (``view_check``) knows it in either language."""

    result = _said_without(tmp_path, NO_WEBGL2, language)
    assert result == {"shown": True, "text": words, "missing": "webgl2", "raised": []}, result


#: Once the page has loaded: the language it names itself in, its title, the words of its layer
#: panel's title and of its measuring button, and the language it keeps as the reader's choice.
FRESH_READER = r"""
window.addEventListener('load',()=>setTimeout(()=>{const out=document.createElement('pre');out.id='fresh';
 out.textContent=JSON.stringify({lang:document.documentElement.lang,language:SceneI18n.language,
  layers:document.querySelector('[data-panel=layers]').getAttribute('aria-label'),
  saved:localStorage.getItem('mining-pipeline.scene.language')});document.body.append(out);},400));
"""


def test_a_reader_who_has_never_chosen_reads_the_view_in_mongolian(tmp_path):
    """A fresh browser, with no language chosen and none in the link, opens the view in Mongolian
    (the owner's request of 7 December 2026); a reader's own choice is kept and wins."""

    browser = require_browser("the view's language for a new reader")
    page = before_first_draw(render_scene_html(_licence()), FRESH_READER)
    (tmp_path / "fresh").mkdir()
    (tmp_path / "chosen").mkdir()
    fresh = browser_result(browser, tmp_path / "fresh", page, "fresh", language=None)
    assert fresh["lang"] == "mn" and fresh["language"] == "mn" and fresh["saved"] is None, fresh
    assert fresh["layers"] == "Давхаргууд", fresh

    chosen = "<script>localStorage.setItem('mining-pipeline.scene.language','en');</script>"
    page = page.replace("<head>", "<head>" + chosen, 1)
    english = browser_result(browser, tmp_path / "chosen", page, "fresh", language=None)
    assert english["lang"] == "en" and english["layers"] == "Layers", english


@pytest.mark.parametrize(
    ("language", "words"),
    [
        (
            "en",
            "This view needs WebAssembly, which this browser has switched off (Lockdown Mode on "
            "an iPhone, iPad or Mac does). Open it where WebAssembly is on.",
        ),
        (
            "mn",
            "Энэ харагдацад WebAssembly шаардлагатай боловч энэ хөтөч үүнийг унтраасан байна "
            "(iPhone, iPad, Mac-ийн Lockdown Mode үүнийг унтраадаг). WebAssembly асаалттай "
            "хөтчөөр нээнэ үү.",
        ),
    ],
)
def test_a_browser_without_webassembly_is_told_the_view_needs_it(tmp_path, language, words):
    """The page reads its surfaces with meshoptimizer's decoder, which is WebAssembly. A browser
    with WebAssembly switched off draws no view: the page says so in the reader's language and
    raises no error."""

    result = _said_without(tmp_path, NO_WEBASSEMBLY, language)
    assert result == {"shown": True, "text": words, "missing": "webassembly", "raised": []}, result
