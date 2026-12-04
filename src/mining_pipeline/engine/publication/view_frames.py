"""Draw a 3-D view's canvas from fixed camera positions, with the camera at rest, and compare two
drawings of the same view pixel by pixel.

A change to how the view draws (its code, not its data) is meant to leave what the reader sees
unchanged unless it sets out to change it. ``capture`` copies a view's page and the geometry
files beside it into a temporary folder, splices a short script into the copy (never the run's
own page) and opens it in headless Chrome or Edge. The script waits until every layer the view
opens with has loaded, then draws the canvas from each of ``VIEWS`` in turn and reads it back as
a PNG. ``compare`` counts the pixels two drawings differ in and by how much. ``with_viewer``
gives a page the viewer scripts of another checkout, so one view's data can be drawn by the code
before a change and by the code after it.

The drawings are made on the graphics adapter ANGLE is given: ``swiftshader``, the software
renderer the tests use, draws alike on every machine; ``d3d11`` draws on the machine's own
adapter, as a reader's browser does.
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

__all__ = ["VIEWS", "capture", "compare", "with_viewer"]

#: The camera positions drawn, each with the camera at rest. ``opening`` is the view as the page
#: opens on the licence. The others start from the area framed as Go to frames it (the licence
#: where no area is named): ``area`` that framing itself; ``shell`` closed in on the area's
#: largest shell shown; ``trench`` on the area's first dug trench, the ground cut open over it,
#: with the holes beside it; ``holes`` on the hole nearest the middle of the holes collared in the
#: area's frame. A view without a shell, trench or hole in the area draws nothing for that
#: position.
VIEWS = ("opening", "area", "shell", "trench", "holes")
#: The statements the compiled scene_page.js ends its start-up with (tests/helpers/browser.py).
FIRST_DRAW = "window.addEventListener('resize', draw);\n    draw();"
#: The first line of each viewer script, compiled or vendored, which ``with_viewer`` finds them
#: by.
_GENERATED = re.compile(r"// ((?:scene|vendor)_[a-z0-9_]+\.js) is generated from")

#: Put at the top of the page: collects the errors the page raises, and reports them where the
#: page never reaches the capture (an error in its start-up) or the capture does not finish.
_COLLECTOR = r"""<script>window.__viewFrameErrors=[];
addEventListener('error',e=>__viewFrameErrors.push('error: '+(e.message||e.type)));
addEventListener('unhandledrejection',e=>__viewFrameErrors.push('rejection: '+((e.reason&&(e.reason.message||e.reason))||'unknown')));
addEventListener('load',()=>setTimeout(()=>{if(document.getElementById('view-frames'))return;
 const pre=document.createElement('pre');pre.id='view-frames';pre.textContent=JSON.stringify({frames:{},cameras:{},notes:{},errors:['the view did not finish drawing',...__viewFrameErrors]});document.body.append(pre);},__GIVE_UP__));
</script>"""

_CAPTURE = r"""
window.addEventListener('load',()=>{
 const out={frames:{},cameras:{},notes:{},errors:window.__viewFrameErrors},AREA=__AREA__,pending=[...__VIEWS__];
 try{const x=gl.getExtension('WEBGL_debug_renderer_info');out.renderer=x?gl.getParameter(x.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.RENDERER);}catch(e){out.renderer=null;}
 const loading=()=>meshes.some((m,i)=>visible[i]&&m.geometry==='loading')||textured.some(m=>texturedVisible[m.toggle]&&(m.geometry==='loading'||m.status==='loading'))
  ||surfaces.some(s=>s.status==='loading')||overlayStatus.includes('loading');
 const inArea=record=>AREA===null||layerArea(record)===AREA;
 function opening(){document.getElementById('view-reset').click();}
 function area(){opening();if(AREA===null)return;const k=(S.focus_areas||[]).findIndex(a=>a.name===AREA);
  if(k<0)throw Error('the view has no area '+AREA);const go=document.getElementById('goto');go.value=String(k);go.dispatchEvent(new Event('change'));}
 function frameOn(e,n,z,extent){camera.frame([e-O[0],n-O[1],(z-O[2])*vexag],extent);}
 const VIEW={opening,area,
  shell(){area();let best=-1,most=0;meshes.forEach((m,i)=>{if(!visible[i]||S.bodies[i].deposit||!inArea(S.bodies[i])||!m.bounds)return;const g=drawnBody(m);if(g.count>most){most=g.count;best=i;}});
   if(best<0)return false;const b=meshes[best].bounds;frameOn((b[0]+b[3])/2,(b[1]+b[4])/2,(b[2]+b[5])/2,Math.max(b[3]-b[0],b[4]-b[1])*0.6);},
  trench(){area();const t=textured.find(m=>S.textured[m.index].trench&&texturedVisible[m.toggle]&&inArea(m));if(!t)return false;
   const x=S.textured[t.index].extent_m;frameOn((x[0]+x[3])/2,(x[1]+x[4])/2,(x[2]+x[5])/2,Math.max(60,1.5*Math.max(x[3]-x[0],x[4]-x[1])));},
  holes(){area();const box=AREA===null?null:S.focus_areas.find(a=>a.name===AREA).bounds;
   const own=(S.drillholes||[]).filter(h=>Number.isFinite(h.e)&&Number.isFinite(h.n)&&Number.isFinite(h.z)&&(!box||(h.e>=box[0]&&h.e<=box[2]&&h.n>=box[1]&&h.n<=box[3])));if(!own.length)return false;
   const e=own.reduce((s,h)=>s+h.e,0)/own.length,n=own.reduce((s,h)=>s+h.n,0)/own.length;
   const h=own.reduce((a,b)=>Math.hypot(b.e-e,b.n-n)<Math.hypot(a.e-e,a.n-n)?b:a);frameOn(h.e,h.n,h.z-100,300);}};
 let calm=0;
 function next(){
  if(loading()){calm=0;draw();setTimeout(next,250);return;}
  if(++calm<3){draw();setTimeout(next,250);return;}
  const name=pending.shift();
  if(name===undefined){const pre=document.createElement('pre');pre.id='view-frames';pre.textContent=JSON.stringify(out);document.body.append(pre);return;}
  try{if(VIEW[name]()===false){out.frames[name]=null;}else{draw();out.frames[name]=canvas.toDataURL('image/png');
   out.cameras[name]={yaw:camera.yaw,pitch:camera.pitch,target:camera.target,distance:camera.distance,canvas:[canvas.width,canvas.height]};
   out.notes[name]=window.__viewFrameNotes?JSON.parse(JSON.stringify(window.__viewFrameNotes)):null;}}
  catch(e){out.errors.push(name+': '+String(e&&e.stack||e));}
  calm=0;setTimeout(next,0);}
 setTimeout(next,0);
});
"""


def with_viewer(page: str, viewer: Path) -> str:
    """``page`` with the viewer scripts it inlines taken from ``viewer``, a folder of compiled
    viewer scripts (a checkout's ``src/mining_pipeline/products/viewer``).

    The page inlines its scripts in two script elements, the early scripts and the viewer's
    (``scene_browser.EARLY_SCRIPTS`` and ``VIEWER_SCRIPTS``), each script starting with the line
    that says it is generated. Each element is given those of its list that ``viewer`` holds, in
    the list's order, so the page keeps its data and takes the other checkout's code, including
    a script one checkout has and the other does not.
    """

    from mining_pipeline.products.scene_browser import EARLY_SCRIPTS, VIEWER_SCRIPTS

    def replaced(element: re.Match[str]) -> str:
        body = element.group(2)
        starts = list(_GENERATED.finditer(body))
        if not starts:
            return element.group(0)
        names = EARLY_SCRIPTS if starts[0].group(1) in EARLY_SCRIPTS else VIEWER_SCRIPTS
        scripts = [
            (viewer / name).read_text(encoding="utf-8")
            for name in names
            if (viewer / name).is_file()
        ]
        return element.group(1) + body[: starts[0].start()] + "\n".join(scripts) + element.group(3)

    return re.sub(r"(<script>)(.*?)(</script>)", replaced, page, flags=re.S)


def _stage(page: Path, folder: Path, text: str) -> Path:
    """A copy of ``page`` holding ``text`` in ``folder``, beside a copy of its geometry files."""

    assets = page.parent / "Scene_Assets"
    if assets.is_dir() and not (folder / "Scene_Assets").exists():
        shutil.copytree(assets, folder / "Scene_Assets")
    staged = folder / page.name
    staged.write_text(text, encoding="utf-8")
    return staged


def capture(
    page: Path,
    *,
    browser: str,
    area: str | None = None,
    views: Sequence[str] = VIEWS,
    angle: str = "swiftshader",
    window: tuple[int, int] = (1280, 800),
    viewer: Path | None = None,
    splice: str = "",
    early: str = "",
    budget_ms: int = 120_000,
    timeout: float = 600,
) -> dict[str, Any]:
    """The canvas of the view ``page`` drawn from each of ``views`` (:data:`VIEWS`), as RGBA
    arrays under ``frames`` (``None`` for a position the view has nothing to frame), with the
    camera of each, the renderer that drew them and any error the page raised.

    ``area`` names the area the positions are framed in, as the page's Go to lists it. ``viewer``
    draws the view with another checkout's viewer scripts (:func:`with_viewer`). ``splice`` is
    further script run before the page's first draw, inside the page, to set it up; what it
    leaves in ``window.__viewFrameNotes`` is copied under ``notes`` once each position is drawn.
    ``early`` is script run before any of the page's own, to change what the browser offers it
    (an extension of WebGL hidden, say).
    """

    unknown = sorted(set(views) - set(VIEWS))
    if unknown:
        raise ValueError(f"unknown camera positions: {', '.join(unknown)}")
    text = Path(page).read_text(encoding="utf-8")
    if viewer is not None:
        text = with_viewer(text, Path(viewer))
    if text.count(FIRST_DRAW) != 1:
        raise ValueError(f"{page} is not a 3-D view page this check can draw")
    script = _CAPTURE.replace("__AREA__", json.dumps(area)).replace(
        "__VIEWS__", json.dumps(list(views))
    )
    text = text.replace(FIRST_DRAW, splice + script + FIRST_DRAW)
    head = re.search(r"<head[^>]*>", text, re.IGNORECASE)
    at = head.end() if head else 0
    collector = _COLLECTOR.replace("__GIVE_UP__", str(int(budget_ms * 0.9)))
    first = f"<script>{early}</script>" if early else ""
    text = text[:at] + collector + first + text[at:]
    flags = (
        ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        if angle == "swiftshader"
        else [f"--use-angle={angle}", "--ignore-gpu-blocklist"]
    )
    with tempfile.TemporaryDirectory(prefix="view-frames-") as temporary:
        folder = Path(temporary)
        staged = _stage(Path(page), folder, text)
        result = subprocess.run(
            [
                browser,
                "--headless=new",
                "--no-sandbox",
                "--no-first-run",
                "--disable-background-networking",
                "--hide-scrollbars",
                *flags,
                f"--user-data-dir={folder / 'profile'}",
                f"--window-size={window[0]},{window[1]}",
                f"--virtual-time-budget={int(budget_ms)}",
                "--dump-dom",
                staged.as_uri(),
            ],
            capture_output=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=False,
        )
    found = re.search(
        r'<pre id="view-frames">(.*?)</pre>', result.stdout.decode("utf8", "replace"), re.S
    )
    if result.returncode != 0 or not found:
        raise RuntimeError(
            "the view did not finish drawing in the browser: "
            + result.stderr.decode("utf8", "replace")[-1500:]
        )
    drawn = json.loads(html.unescape(found.group(1)))
    drawn["frames"] = {
        name: None if uri is None else _pixels(uri) for name, uri in drawn["frames"].items()
    }
    return drawn


def _pixels(uri: str) -> np.ndarray:
    from PIL import Image

    data = base64.b64decode(uri.split(",", 1)[1])
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGBA"))


def compare(before: np.ndarray | None, after: np.ndarray | None) -> dict[str, Any]:
    """How two drawings of one position differ: the pixels whose colour differs in any channel
    (``pixels``, and as a share of the canvas), the largest difference of a channel in levels of
    255 and the pixels that differ by more than 2 levels, a difference a driver's rounding can
    make but no change of colour a reader could see."""

    if before is None or after is None:
        return {"identical": before is None and after is None, "drawn": False}
    if before.shape != after.shape:
        return {"shape": [list(before.shape), list(after.shape)], "identical": False}
    difference = np.abs(before.astype(np.int16) - after.astype(np.int16)).max(axis=-1)
    changed = int((difference > 0).sum())
    return {
        "identical": changed == 0,
        "pixels": changed,
        "share": changed / difference.size,
        "max_levels": int(difference.max()),
        "over_2_levels": int((difference > 2).sum()),
    }


def _save(frames: dict[str, np.ndarray | None], folder: Path, tag: str) -> None:
    from PIL import Image

    folder.mkdir(parents=True, exist_ok=True)
    for name, pixels in frames.items():
        if pixels is not None:
            Image.fromarray(pixels).save(folder / f"{name}_{tag}.png")


def main(argv: Sequence[str] | None = None) -> int:
    """Draw one view by two viewers (or two pages) and report how their drawings differ."""

    from mining_pipeline.engine.publication.view_check import find_browser

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("before", type=Path, help="the view's page as drawn before")
    parser.add_argument("after", type=Path, nargs="?", help="the page after (default: before)")
    parser.add_argument("--before-viewer", type=Path, help="compiled viewer scripts for before")
    parser.add_argument("--after-viewer", type=Path, help="compiled viewer scripts for after")
    parser.add_argument("--area", help="the area the positions are framed in")
    parser.add_argument("--angle", default="swiftshader", help="swiftshader, d3d11, ...")
    parser.add_argument("--window", default="1280,800")
    parser.add_argument("--out", type=Path, help="a folder to write the drawings to")
    args = parser.parse_args(argv)
    browser = find_browser()
    if browser is None:
        parser.error("no Chrome or Edge on this machine")
    assert browser is not None
    width, height = (int(value) for value in args.window.split(","))

    def drawn(page: Path, viewer: Path | None) -> dict[str, Any]:
        return capture(
            page,
            browser=browser,
            area=args.area,
            angle=args.angle,
            window=(width, height),
            viewer=viewer,
        )

    first = drawn(args.before, args.before_viewer)
    second = drawn(args.after or args.before, args.after_viewer)
    report = {
        "renderer": [first.get("renderer"), second.get("renderer")],
        "errors": first["errors"] + second["errors"],
        "views": {
            name: compare(first["frames"].get(name), second["frames"].get(name))
            for name in first["frames"]
        },
        "cameras": first["cameras"],
    }
    if args.out is not None:
        _save(first["frames"], args.out, "before")
        _save(second["frames"], args.out, "after")
        (args.out / "view_frames.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
