"""A continuous grid in the 3-D view drawn from its values (``scene_value_drape``): coloured
after its value is interpolated between the cell centres, so a centre takes its cell's colour and
every colour drawn is the palette's; contoured at its sheets' levels with lines of a constant
width on the screen, dashed where its sheets dash them, which a switch turns off; edged half way
between a mapped and an unmapped centre; and read by the status bar as it is drawn, under the
page's own WebGL and under three.js alike."""

from __future__ import annotations

import json

import numpy as np
import pytest
from shapely.geometry import box
from skimage import color as skimage_color

from mining_pipeline.products import color_ramps, magnetic_grids
from mining_pipeline.products.licence_scene import legend, outline_overlay
from mining_pipeline.products.scene_value_drape import (
    MOST_LEVELS,
    RAMP_SIZE,
    DrapeContours,
    drape_summary,
    quantisation_share,
    surface_drape,
)
from mining_pipeline.products.scene_values import read_value_grid
from tests.helpers.value_drapes import colours_at
from tests.test_scene_opening import _licence, _result, _terrain

#: The largest CIEDE2000 between what the page draws at a point and the palette's table at the
#: value there: the 8-bit rounding of the table and of the screen.
DRAWN_DELTA_E00 = 1.0
#: The largest CIEDE2000 between the palette's table, read linearly between its 256 entries as the
#: page reads it, and the palette itself, over every legend palette: the table's colours are the
#: palette's to 8 bits, and between them the table is linear where the palette bends at a stop
#: lying between two entries. Measured 0.63 at most on 3 December 2026 (RdBu_r, the
#: derivatives' palette).
TABLE_DELTA_E00 = 0.8

EXTENT = (-400.0, -300.0, 400.0, 300.0)
#: Four cells across and three up, 200 m each, rising eastwards only so each contour is a
#: straight north-south line; the south-western cell is unmapped.
GRID = np.array([[0.0, 20.0, 40.0, 60.0]] * 3)
GRID[2, 0] = np.nan
CENTRES_E = (-300.0, -100.0, 100.0, 300.0)
CENTRES_N = (200.0, 0.0, -200.0)


def _delta_e(first, second) -> np.ndarray:
    first, second = np.asarray(first, float) / 255, np.asarray(second, float) / 255
    return skimage_color.deltaE_ciede2000(
        skimage_color.rgb2lab(first), skimage_color.rgb2lab(second)
    )


def _drape():
    scale = magnetic_grids.scale("residual_tmi", GRID)
    contours = DrapeContours(
        (25.0, 45.0),
        (False, True),
        colour="#000000",
        heavier_colour="#000000",
        dashed_below=30.0,
        interval=20.0,
        heavier_interval=40.0,
        unit=" nT",
    )
    drape = surface_drape(GRID, EXTENT, scale, contours=contours, key="grid")
    return scale, {
        "name": "Residual (nT)",
        "category": "magnetics",
        "extent": list(EXTENT),
        **drape,
        "legend": legend(scale),
    }


def test_a_surface_reaches_the_page_as_its_values_its_palette_and_its_contours():
    scale, drape = _drape()
    assert "image" not in drape and drape["image_kind"] == "surface"
    back = read_value_grid(drape["values"])
    assert np.isnan(back[2, 0]) and np.nanmax(np.abs(back - GRID)) <= drape["values"]["step"]
    record = drape["value_drape"]
    assert (
        record["palette"] == color_ramps.PALETTE_NAMES[scale.palette] == drape["legend"]["palette"]
    )
    assert (record["minimum"], record["maximum"]) == (scale.minimum, scale.maximum)
    assert record["key"] == "grid"
    contours = record["contours"]
    assert contours["levels"] == [25.0, 45.0] and contours["heavier"] == [False, True]
    assert contours["colour"] == [0.0, 0.0, 0.0] and contours["dashed_below"] == 30.0
    # A step of the values is a small share of one colour of the table: the colours are the
    # palette's, never the steps'.
    summary = drape_summary(drape)
    assert summary is not None
    assert summary["step_share_of_a_colour"] == pytest.approx(
        drape["values"]["step"] / ((scale.maximum - scale.minimum) / (RAMP_SIZE - 1))
    )
    assert summary["step_share_of_a_colour"] < 0.01
    # More levels than the page holds, or none, draw no contours on the page (the outline layer
    # keeps them); a logarithmic scale drops a level not above zero.
    many = DrapeContours(tuple(range(MOST_LEVELS + 1)), (False,) * (MOST_LEVELS + 1))
    assert many.record(log=False) is None
    logarithmic = DrapeContours((0.0, 10.0), (False, True)).record(log=True)
    assert logarithmic is not None and logarithmic["levels"] == [10.0]
    with pytest.raises(ValueError, match="heavier"):
        DrapeContours((1.0,), ())


def test_a_scale_the_page_does_not_draw_from_values_keeps_its_picture():
    style = color_ramps.quantity_style("aspect", unit="degrees")
    values = np.array([[10.0, 200.0], [90.0, 300.0]])
    scale = color_ramps.resolve_scale(style, values)
    assert scale.normalization == "cyclic"
    drape = surface_drape(values, EXTENT, scale)
    assert "image" in drape and "value_drape" not in drape and drape["image_kind"] == "surface"


def test_the_palettes_table_keeps_the_legends_colours():
    """The page colours a value from a table of 256 of its palette's colours, read linearly
    between them; for every palette a legend may carry, that is the palette's own colour within
    ``TABLE_DELTA_E00`` (CIEDE2000) at every position, and the legend's bar, a gradient of the
    palette's stops, the same."""

    positions = np.linspace(0.0, 1.0, 1001)
    worst = {}
    for key in color_ramps.PALETTES:
        table = color_ramps.lut(key, RAMP_SIZE).astype(float)
        place = positions * (RAMP_SIZE - 1)
        low = np.floor(place).astype(int)
        high = np.minimum(low + 1, RAMP_SIZE - 1)
        share = (place - low)[:, None]
        drawn = table[low] * (1 - share) + table[high] * share
        exact = np.array([color_ramps.sample(key, float(t)) for t in positions]) * 255
        worst[key] = float(_delta_e(drawn, exact).max())
    assert max(worst.values()) <= TABLE_DELTA_E00, worst
    # The quantisation is far finer than the table: 65,534 steps over a grid's range.
    assert quantisation_share(1 / 65534, "linear", 0.0, 1.0) == pytest.approx(255 / 65534)
    assert quantisation_share(0.0001, "log", 1.0, 1000.0) == pytest.approx(0.0001 / (3 / 255))


DRAWN = r"""
  const wait=guard(()=>{const ground=surfaces[surfaceIndex];if(!ground||ground.status!=='ready'||!overlayBufs.length){draw();setTimeout(wait,20);return;}
   showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(GZ(0,0)-O[2])*vexag],900);
   const POINTS=__POINTS__;
   const sample=data=>Object.fromEntries(POINTS.map(([key,e,n])=>[key,at(data,[e,n,GZ(e,n)])]));
   // The brightest channel of the darkest of three pixels across, down a line of the screen
   // running north from (e, n0) to (e, n1).
   const column=(data,e,n0,n1)=>{const a=project(e,n0,GZ(e,n0)),b=project(e,n1,GZ(e,n1)),rows=[];
    for(let y=Math.ceil(Math.min(a.y,b.y));y<=Math.floor(Math.max(a.y,b.y));y++){let dark=255;for(let dx=-1;dx<=1;dx++)dark=Math.min(dark,Math.max(...rgb(data,a.x+dx,y)));rows.push(dark);}return rows;};
   const words=()=>[...document.querySelectorAll('#surface-legend .contour-words')].map(item=>item.textContent);
   // The pixels within a few of where the ribbon runs, across it.
   const across=data=>{const p=project(0,150,GZ(0,150)),out=[];for(let dy=-4;dy<=4;dy++)out.push(rgb(data,p.x,p.y+dy));return out;};
   const read=()=>{const data=pixels();return {points:sample(data),dashed:column(data,-50,-150,150),solid:column(data,150,-150,150),
    covered:valueDrape.covers(S.overlays[0],surfaceIndex),words:words(),ribbon:across(data),shown:overlayVisible[0]};};
   result.on=read();result.supported=valueDrape.supported;
   // The uniform vectors the page's own ground shader holds, each matrix a vector a row.
   if(engineName!=='three'){const rows={[gl.FLOAT_MAT2]:2,[gl.FLOAT_MAT3]:3,[gl.FLOAT_MAT4]:4};let vectors=0;
    for(let k=0;k<gl.getProgramParameter(prog,gl.ACTIVE_UNIFORMS);k++){const u=gl.getActiveUniform(prog,k);vectors+=u.size*(rows[u.type]||1);}
    result.uniformVectors=vectors;}
   result.metresPerPixel=800/(project(400,0,0).x-project(-400,0,0).x);
   const shown=[...document.querySelectorAll('input[data-contours]')].find(box=>!box.closest('[data-contours-row]').hidden);
   result.switch=shown?shown.closest('label').textContent.trim():null;
   shown.click();result.off=read();
   const reader=SceneProbe.drapeReader(S.surfaces,()=>{});
   const probe=guard(()=>{const reading=reader.read(surfaceIndex,10,200);if(reading.kind==='loading'){setTimeout(probe,20);return;}
    result.probe=reading;result.blank=reader.read(surfaceIndex,-230,-200);done();});
   probe();
  });
  wait();
"""


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_the_page_draws_a_surface_from_its_values(tmp_path, engine):
    scale, drape = _drape()
    scene = _licence()
    _terrain(scene)
    # Nothing beneath the ground, which is see-through over a body.
    scene["bodies"] = []
    scene["surfaces"] = [drape]
    ribbon = outline_overlay("Ribbon", [("edge", box(-250, 50, 250, 150))], "#ff0000")
    assert ribbon is not None
    scene["overlays"] = [
        {**ribbon, "category": "magnetics", "visible_default": True, "contours_of": "grid"}
    ]
    centres = {
        f"centre {row} {column}": (east, north, GRID[row, column])
        for row, north in enumerate(CENTRES_N)
        for column, east in enumerate(CENTRES_E)
        if np.isfinite(GRID[row, column])
    }
    points = [[key, east, north] for key, (east, north, _value) in centres.items()]
    points += [["between", 0, 200], ["outside", -230, -200], ["inside", -170, -200]]
    script = DRAWN.replace("__POINTS__", json.dumps(points))
    result = _result(tmp_path, scene, script, "drape-result", engine=engine)
    assert result["supported"], result
    # The page's own ground shader with the levels stays within the uniform vectors a device
    # must offer before the page draws from values (scene_value_drape.ts,
    # LEAST_UNIFORM_VECTORS); three.js draws from values on every WebGL 2 device.
    if engine == "webgl":
        assert result["uniformVectors"] < 128, result["uniformVectors"]
    on, off = result["on"], result["off"]
    # Each cell centre is drawn in its own cell's colour.
    for key, (_east, _north, value) in centres.items():
        expected = colours_at(drape, value)
        assert _delta_e(on["points"][key], expected) <= DRAWN_DELTA_E00, (key, on["points"][key])
    # Half way between two centres the value half way between them is coloured, not the two
    # colours mixed: on the rainbow they differ by far more than the rounding.
    halfway = colours_at(drape, 30.0)
    mixed = (colours_at(drape, 20.0) + colours_at(drape, 40.0)) / 2
    assert _delta_e(halfway, mixed) > 5
    assert _delta_e(on["points"]["between"], halfway) <= DRAWN_DELTA_E00, on["points"]
    # The edge lies half way between a mapped and an unmapped centre: short of it the ground's
    # grey relief, beyond it the mapped cell's value.
    outside = np.array(on["points"]["outside"])
    assert outside.max() - outside.min() < 15, outside
    assert _delta_e(on["points"]["inside"], colours_at(drape, GRID[2, 1])) <= DRAWN_DELTA_E00

    # The contour at 25 is dashed (below 30, as asked), the heavier one at 45 solid, each a
    # black line along the whole of its north-south run, anti-aliased, so a one-pixel line lying
    # between two pixels darkens both by half; the switch takes both off.
    def darkened(line):
        return np.array(on[line], float) < 0.75 * min(off[line])

    changes = int(np.count_nonzero(np.diff(darkened("dashed"))))
    assert 0.4 <= darkened("dashed").mean() <= 0.85 and changes >= 10, on["dashed"]
    assert darkened("solid").all() and max(on["solid"]) < 40, on["solid"]
    assert min(off["dashed"]) > 150 and min(off["solid"]) > 150, off
    assert result["switch"] == "Contours on the ground image"
    assert on["words"] == ["Contours every 20 nT, every 40 nT heavier; dashed below 30 nT"]
    assert off["words"] == []
    # While the page draws the grid's contours, the outline layer of the same contours is left
    # undrawn; switched off, it is drawn again.
    assert on["covered"] is True and off["covered"] is False
    # The ribbon is about a pixel wide, which three.js's multisampling spreads over two pixels
    # of the ground's colours, so it is found by how much redder it makes the pixels across it.
    redness = lambda rgb: rgb[0] - rgb[1]  # noqa: E731
    assert on["shown"] and off["shown"]
    assert max(map(redness, on["ribbon"])) < 100, on["ribbon"]
    gain = sum(
        max(0, redness(a) - redness(b)) for a, b in zip(off["ribbon"], on["ribbon"], strict=True)
    )
    assert gain > 200, (on["ribbon"], off["ribbon"])
    # The status bar reads the value drawn at the point, interpolated between the centres, and
    # the value of the cell holding it; where nothing is drawn, nothing.
    probe = result["probe"]
    assert probe["kind"] == "value" and probe["unit"] == "nT"
    assert float(probe["value"]) == pytest.approx(20 + 20 * 110 / 200, abs=0.01)
    assert float(probe["cell"]) == pytest.approx(40.0, abs=0.01)
    assert result["blank"] == {"kind": "none"}
