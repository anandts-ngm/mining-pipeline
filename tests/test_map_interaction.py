"""Execute the embedded map controls, including feature drags and multipart paths."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_geometry_pan_click_and_unified_layer_interactions(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to execute the offline map controls")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/map_interaction.js"
    checks = r"""
const assert=require('node:assert/strict');
assert.equal(MapInteraction.geometryPath({type:'MultiLineString',coordinates:[[[1,2],[3,4]],[[5,6],[7,8]]]}),'M1,-2L3,-4 M5,-6L7,-8');
assert.equal(MapInteraction.geometryPath({type:'GeometryCollection',geometries:[{type:'LineString',coordinates:[[1,2],[3,4]]}]}),'M1,-2L3,-4');
assert.equal(MapInteraction.geometryPath({type:'LineString',coordinates:[]}),'');
assert.equal(MapInteraction.geometryPath({type:'Polygon',coordinates:[[[0,0],[1,0],[1,1],[0,0]],[[.2,.2],[.4,.2],[.2,.4],[.2,.2]]]}).split('Z').length,3);
const listeners=new Map();let captured=false,view=[0,0,1000,1000];
const svg={addEventListener:(name,fn)=>listeners.set(name,fn),getBoundingClientRect:()=>({width:500,height:500}),setPointerCapture:()=>{captured=true;},hasPointerCapture:()=>captured,releasePointerCapture:()=>{captured=false;}};
MapInteraction.enablePan(svg,()=>view,v=>{view=v;});
function fire(type,extra={}){const e={type,button:0,isPrimary:true,pointerId:1,clientX:100,clientY:100,preventDefault(){this.prevented=true;},stopImmediatePropagation(){this.stopped=true;},...extra};listeners.get(type)(e);return e;}
fire('pointerdown',{target:{classList:{contains:()=>true}}});
assert.equal(captured,false); // A point click must retain the original DOM target.
fire('pointermove',{clientX:102});fire('pointerup',{clientX:102});
assert.deepEqual(view,[0,0,1000,1000]);assert.equal(fire('click').stopped,undefined);
for(const feature of ['geology-feature','line']){
    view=[0,0,1000,1000];fire('pointerdown',{target:{classList:{contains:c=>c===feature}}});
    fire('pointermove',{clientX:150});assert.equal(captured,true);fire('pointerup',{clientX:150});
    assert.deepEqual(view,[-100,0,1000,1000]);assert.equal(captured,false);
    assert.equal(fire('click').stopped,true);
    fire('pointerdown');fire('pointerup');assert.equal(fire('click').stopped,undefined);
}
fire('pointerdown');fire('pointercancel');const after=view.slice();fire('pointermove',{clientX:500});assert.deepEqual(view,after);
fire('pointerdown',{button:2});fire('pointermove',{clientX:500});assert.deepEqual(view,after);
const layers=[{id:'lithology',unified:true},{id:'alteration',unified:true},{id:'mineralization',unified:true},{id:'structure',unified:true},{id:'comparison',unified:false}];
const visible=new Map(layers.map(l=>[l.id,true]));const isVisible=id=>visible.get(id),setVisible=(id,value)=>visible.set(id,value);
MapInteraction.setUnified(layers,false,setVisible);assert.equal(layers.filter(l=>l.unified).some(l=>isVisible(l.id)),false);assert.equal(isVisible('comparison'),true);
MapInteraction.setUnified(layers,true,setVisible);assert.deepEqual(MapInteraction.unifiedState(layers,isVisible),{checked:true,indeterminate:false});
visible.set('structure',false);assert.deepEqual(MapInteraction.unifiedState(layers,isVisible),{checked:false,indeterminate:true});
"""
    script = tmp_path / "map_checks.cjs"
    script.write_text(source.read_text(encoding="utf-8") + "\n" + checks, encoding="utf-8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
