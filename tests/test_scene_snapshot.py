"""The 3-D view's snapshot at the screen's size and larger for print: a larger one is the same
picture drawn finer, in tiles that meet without a seam, with its band and marks scaled to it."""

from __future__ import annotations

import numpy as np

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene

#: Run in the page once it has drawn: the size menu, a snapshot at the screen's size and one at
#: twice it, each decoded with its chunks, and the screen's canvas.
CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  showGround=showFloor=false;
  camera.place({target:[0,-3,0],yaw:0,pitch:0.9,distance:400,shift:[0,0]});draw();
  const shots=[];
  HTMLAnchorElement.prototype.click=function(){const name=this.download;fetch(this.href).then(r=>r.arrayBuffer()).then(buffer=>shots.push({name,buffer}));};
  const wait=async n=>{for(let k=0;k<500&&shots.length<n;k++)await new Promise(r=>setTimeout(r,20));};
  const more=document.getElementById('tool-snapshot-size'),menu=document.getElementById('snapshot-menu');
  more.click();
  result.menu=[menu.hidden,more.getAttribute('aria-expanded'),[...menu.querySelectorAll('button')].map(b=>[+b.dataset.scale,b.textContent])];
  result.canvas=[canvas.width,canvas.height,canvas.getBoundingClientRect().width];
  document.getElementById('tool-snapshot').click();await wait(1);
  menu.querySelector('[data-scale="2"]').click();result.closed=[menu.hidden,more.getAttribute('aria-expanded')];await wait(2);
  const chunks=buffer=>{const v=new DataView(buffer),out=[];let i=8;
   while(i<buffer.byteLength){const n=v.getUint32(i),type=String.fromCharCode(...new Uint8Array(buffer,i+4,4));
    out.push(type==='pHYs'?[type,v.getUint32(i+8),v.getUint32(i+12),v.getUint8(i+16)]:type==='IHDR'?[type,v.getUint32(i+8),v.getUint32(i+12),v.getUint8(i+16),v.getUint8(i+17)]:[type]);i+=12+n;}
   return out;};
  const decode=async buffer=>{const bitmap=await createImageBitmap(new Blob([buffer],{type:'image/png'}));const c=document.createElement('canvas');c.width=bitmap.width;c.height=bitmap.height;
   const x=c.getContext('2d');x.drawImage(bitmap,0,0);return {width:c.width,height:c.height,data:x.getImageData(0,0,c.width,c.height).data};};
  result.names=shots.map(s=>s.name);result.chunks=shots.map(s=>chunks(s.buffer));
  const [one,two]=await Promise.all(shots.map(s=>decode(s.buffer)));
  result.sizes=[[one.width,one.height],[two.width,two.height]];
  // The view below the band: each pixel of the screen's picture against the four of the larger
  // one it covers, averaged; by row and by column, the largest and the mean difference.
  const W=canvas.width,H=canvas.height,top1=one.height-H,top2=two.height-2*H;
  const rows=new Float64Array(H),columns=new Float64Array(W);let total=0,large=0;
  for(let y=0;y<H;y++)for(let x=0;x<W;x++){let d=0;
   for(let c=0;c<3;c++){const a=one.data[4*((top1+y)*W+x)+c];let b=0;
    for(const [dx,dy] of [[0,0],[1,0],[0,1],[1,1]])b+=two.data[4*((top2+2*y+dy)*2*W+2*x+dx)+c];d+=Math.abs(a-b/4);}
   d/=3;rows[y]+=d/W;columns[x]+=d/H;total+=d;if(d>48)large++;}
  result.mean=total/(W*H);result.large=large/(W*H);
  result.seam=[rows[H/2-1],rows[H/2],columns[W/2-1],columns[W/2]];
  result.typical=[[...rows].sort((a,b)=>a-b)[Math.floor(0.9*H)],[...columns].sort((a,b)=>a-b)[Math.floor(0.9*W)]];
  // The band's colour and the title's size: the larger one's title as many times taller as the
  // picture is larger.
  const ink=(image,band)=>{let first=-1,last=-1;for(let y=0;y<band;y++){let lit=false;for(let x=0;x<image.width/3;x++){const i=4*(y*image.width+x);if(image.data[i]>150){lit=true;break;}}if(lit){if(first<0)first=y;last=y;}}return last-first+1;};
  result.bands=[top1,top2,[...one.data.slice(4*(4*one.width+one.width-60),4*(4*one.width+one.width-60)+3)]];
  result.title=[ink(one,top1),ink(two,top2)];
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='snapshot-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def _rectangle(corners):
    return np.array(corners, float), np.array([[0, 1, 2], [0, 2, 3]])


def test_a_larger_snapshot_is_the_screens_picture_drawn_finer_in_tiles_without_a_seam(tmp_path):
    """The owner's request of 8 December 2026: a snapshot for an A3 to A1 print at about 300
    dots an inch. A floor with a wall on it, whose inside corner the ambient occlusion darkens,
    lies under the middle of the view, where the four tiles of a snapshot at twice the screen's
    size meet."""

    browser = require_browser("the snapshot at twice the screen's size")
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    base = scene["bodies"][0]
    floor = _rectangle([[-40, -80, 0], [40, -80, 0], [40, 0, 0], [-40, 0, 0]])
    wall = _rectangle([[-40, 0, 0], [40, 0, 0], [40, 0, 60], [-40, 0, 60]])
    scene["bodies"] = [
        {**base, "name": name, "colour": [0.7, 0.7, 0.7], **encode_display_surface(*shape)}
        for name, shape in (("Floor", floor), ("Wall", wall))
    ]
    page = render_scene_html(scene).replace(FIRST_DRAW, CHECKS + FIRST_DRAW)
    path = tmp_path / "snapshot.html"
    result = browser_result(
        browser, tmp_path, page, "snapshot-result", path=path, url=path.as_uri(),
        window="1200,900", budget_ms=8000, timeout=120,
    )  # fmt: skip
    assert "error" not in result and result["glError"] == 0, result
    width, height, css = result["canvas"]
    assert width == css
    # The menu offers each scale a strip as wide as the picture can be drawn at, with its pixels
    # and the largest A sheet it prints at 300 dots an inch or finer.
    band = 54
    hidden, expanded, items = result["menu"]
    assert (hidden, expanded) == (False, "true")
    assert items == [
        [1, f"1× · {width} × {band + height} px"],
        [2, f"2× · {2 * width} × {2 * (band + height)} px"],
        [4, f"4× · {4 * width} × {4 * (band + height)} px · A4 at 300 dpi"],
        [8, f"8× · {8 * width} × {8 * (band + height)} px · A2 at 300 dpi"],
    ]
    assert result["closed"] == [True, "false"]
    assert result["names"][0].startswith("Inspection_test_3D_View_")
    assert result["names"][1] == result["names"][0].replace(".png", "_2x.png")
    # Opaque 8-bit RGB; the print size records 300 dots an inch (11811 a metre), the screen's
    # size none, as before.
    one, two = result["chunks"]
    assert one == [["IHDR", width, band + height, 8, 2], ["IDAT"], ["IEND"]]
    assert two == [
        ["IHDR", 2 * width, 2 * (band + height), 8, 2],
        ["pHYs", 11811, 11811, 1],
        ["IDAT"],
        ["IEND"],
    ]
    assert result["sizes"] == [[width, band + height], [2 * width, 2 * (band + height)]]
    # The band in Blueprint's dark gray 1, twice as tall and its title twice as large.
    top1, top2, colour = result["bands"]
    assert (top1, top2, colour) == (band, 2 * band, [28, 33, 39])
    small, large = result["title"]
    assert abs(large - 2 * small) <= 2, result["title"]
    # The larger picture is the screen's, finer: averaged four pixels to one it differs from the
    # screen's by little more than the edges each draws at its own resolution (0.08 of 255 on
    # average, measured), and no more where the tiles meet (the middle row and column) than
    # across the rest of the view. A tile reading the occlusion at its own corner, not at its
    # place in the frame, darkens the corner's row by 2.4 there (measured 8 December 2026).
    assert result["mean"] < 0.5, result["mean"]
    assert result["large"] < 0.005, result["large"]
    seam, typical = result["seam"], result["typical"]
    assert max(seam[:2]) <= max(3 * typical[0], 0.5), (seam, typical)
    assert max(seam[2:]) <= max(3 * typical[1], 0.5), (seam, typical)
