"""Execute offline review controls without substituting a browser for geological validation."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_row_selection_depth_validation_and_export_roundtrip(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node for review control tests")
        pytest.skip("Node is needed for review control tests")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/core_photo_review.js"
    script = tmp_path / "controls.cjs"
    script.write_text(
        r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
class Element {
  constructor(){this.children=[];this.value='';this.textContent='';this.classList={toggle(){}};}
  append(...items){this.children.push(...items);}
  replaceChildren(){this.children=[];}
  setAttribute(k,v){this[k]=v;}
  getBoundingClientRect(){return {left:100,top:50,width:400,height:800};}
  click(){this.onclick?.({});}
}
const elements = {};
const get = id => elements[id] || (elements[id] = new Element());
const photo = {photo_id:'a'.repeat(64),relative_path:'source.jpg',preview:'previews/a.jpg',width_px:1000,height_px:2000,captured_at_camera:''};
get('core-data').textContent=JSON.stringify({hole_id:'H1',photos:[photo,{...photo,photo_id:'b'.repeat(64)}],annotations:{version:1,rows:[]}});
global.document = {getElementById:get,createElement:()=>new Element(),createElementNS:()=>new Element()};
const listeners={};global.window={addEventListener:(key,fn)=>listeners[key]=fn};
global.crypto=require('node:crypto').webcrypto;
let downloaded;URL.createObjectURL=blob=>{downloaded=blob;return 'blob:example';};URL.revokeObjectURL=()=>{};
"""
        + f"\nvm.runInThisContext(fs.readFileSync({json.dumps(str(source))},'utf8'));\n"
        + r"""
async function check(){
  get('save').click();assert.match(get('message').textContent,/Select a non-empty/);
  get('overlay').onclick({clientX:140,clientY:130});
  get('overlay').onclick({clientX:300,clientY:690});
  get('from').value='0';get('save').click();assert.match(get('message').textContent,/both depth/);
  get('to').value='3.1';get('save').click();assert.match(get('message').textContent,/record reference/);
  get('direction').value='top_to_bottom';get('reference').value='run 001';
  get('weathering').value='Orange-brown staining';get('logged_by').value='Field recorder';
  get('notes').value='<img onerror=alert(1)> pale core';get('save').click();
  assert.equal(get('rows').children.length,1);
  let prevented=false;listeners.beforeunload({preventDefault(){prevented=true;}});assert.equal(prevented,true);
  get('export').click();const exported=JSON.parse(await downloaded.text());
  assert.deepEqual(exported.rows[0].rectangle,[.1,.1,.5,.8]);
  assert.equal(exported.rows[0].from_m,0);assert.equal(exported.rows[0].to_m,3.1);
  assert.equal(exported.rows[0].notes,'<img onerror=alert(1)> pale core');
  assert.equal(exported.rows[0].weathering,'Orange-brown staining');assert.equal(exported.rows[0].logged_by,'Field recorder');
  get('next').click();assert.equal(get('rows').children.length,0);
  get('previous').click();assert.equal(get('rows').children.length,1);
  get('rows').children[0].children[1].click();
  assert.equal(get('from').value,0);assert.equal(get('to').value,3.1);
  get('rows').children[0].children[2].click();assert.equal(get('rows').children.length,0);
  const imported=value=>get('import').onchange({target:{files:[{text:async()=>JSON.stringify(value)}],value:''}});
  await imported(exported);assert.equal(get('rows').children.length,1);
  const bad=structuredClone(exported);bad.rows[0].photo_id='c'.repeat(64);
  await imported(bad);assert.match(get('message').textContent,/outside this collection/);assert.equal(get('rows').children.length,1);
  await imported({version:1,rows:[exported.rows[0],exported.rows[0]]});assert.match(get('message').textContent,/Duplicate/);
  get('export').click();assert.deepEqual(JSON.parse(await downloaded.text()),exported);
  console.log('controls passed');
}
check().catch(error=>{console.error(error);process.exitCode=1;});
""",
        encoding="utf8",
    )
    result = subprocess.run(
        [node, str(script)],
        capture_output=True,
        text=True,
        timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert result.returncode == 0, result.stdout + result.stderr
