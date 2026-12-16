"""Offline asset scripts preserve scientific values without a global payload cache."""

import hashlib
import json
from pathlib import Path

import pytest

from tests.helpers.browser import browser_result, require_browser, require_node, run_node

_LOADER = (
    Path(__file__).resolve().parents[1]
    / "src/mining_pipeline/products/viewer/scene_asset_loader.js"
)

_HARNESS = r"""
const assert=require('node:assert/strict');
const {webcrypto,createHash}=require('node:crypto');
globalThis.window=globalThis;globalThis.crypto=webcrypto;
const timers=new Set(),requests=[],active=new Set();
globalThis.setTimeout=(handler,delay)=>{assert.equal(delay,30000);const id={handler};timers.add(id);return id;};
globalThis.clearTimeout=id=>timers.delete(id);
const document={baseURI:'file:///C:/delivery/scene.html',currentScript:null,
 createElement:tag=>{assert.equal(tag,'script');return {remove(){active.delete(this);}};},
 head:{appendChild(script){requests.push(script);active.add(script);}}};
globalThis.document=document;
const digest=text=>createHash('sha256').update(text,'utf8').digest('hex');
const ref=(kind,value,path='../assets/selected.js')=>{const text=JSON.stringify(value);return {
 reference:{scene_asset:{kind,path,sha256:'a'.repeat(64),payload_sha256:digest(text)}},text};};
function deliver(script,hash,text){document.currentScript=script;
 try{SceneAssets.receive(hash,text);}finally{document.currentScript=null;}
 if(script.onload)script.onload();}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function clean(){assert.equal(active.size,0,'Completed scripts remain attached');
 assert.equal(timers.size,0,'Completed requests retain timeouts');
 for(const script of requests){assert.equal(script.onload,null);assert.equal(script.onerror,null);}}
"""


def _node_checks(tmp_path, checks, page="file:///C:/delivery/scene.html"):
    node = require_node(" node checks")
    script = tmp_path / "asset_contract.js"
    source = _LOADER.read_text(encoding="utf8") if _LOADER.exists() else ""
    script.write_text(
        _HARNESS.replace("file:///C:/delivery/scene.html", page)
        + source
        + "\nassert.ok(globalThis.SceneAssets?.load, 'Offline asset loader API is missing');\n"
        # Node exits as soon as nothing is left to wait for, even while a check awaits a promise
        # that never settles; such a check would pass unseen without this record of finishing.
        + "let finished=false;process.on('exit',code=>{if(!code&&!finished){"
        + "console.error('The checks stopped before their end');process.exitCode=1;}});\n"
        + "(async()=>{"
        + checks
        + "\nfinished=true;})().catch(error=>{console.error(error);process.exitCode=1;});",
        encoding="utf8",
    )
    run_node(node, script.parent, script.read_text(encoding="utf8"), name=script.name, timeout=20)


def test_verified_payload_preserves_types_unicode_and_releases_after_each_selection(tmp_path):
    _node_checks(
        tmp_path,
        r"""
const rings=[{cls:'boundary',pts:[[500000,5400000,921.25],[500001,5400002,922]],
 attributes:{nullable:null,empty:'',unicode:'Хэсэг уул \u2028',number:1.0000000000000002,
 flag:false,nested:{values:[null,1,'2']}}}];
const declared=ref('vector_rings',rings),image=ref('raster_image','data:image/png;base64,YWJj');
assert.equal(await SceneAssets.load(rings),rings);assert.equal(await SceneAssets.load('data:image/png;base64,YWJj'),'data:image/png;base64,YWJj');
assert.equal(requests.length,0,'Legacy inline values require scripts');
for(let selection=0;selection<3;selection++){
 const first=SceneAssets.load(declared.reference),second=SceneAssets.load(declared.reference);
 assert.equal(first,second,'Concurrent identical requests are duplicated');
 assert.equal(requests.length,selection+1,'Completed payload is retained in a global cache');
 const script=requests.at(-1);assert.equal(script.src,'file:///C:/assets/selected.js');
 deliver(script,declared.reference.scene_asset.payload_sha256,declared.text);
 assert.deepEqual(await first,rings);clean();}
const imagePending=SceneAssets.load(image.reference),script=requests.at(-1);
deliver(script,image.reference.scene_asset.payload_sha256,image.text);
assert.equal(await imagePending,'data:image/png;base64,YWJj');clean();
assert.deepEqual(rings[0].pts,[[500000,5400000,921.25],[500001,5400002,922]]);
""",
    )


def test_hash_callback_and_transport_failures_are_explicit_and_release_requests(tmp_path):
    _node_checks(
        tmp_path,
        r"""
const declared=ref('vector_rings',[{pts:[[1,2],[3,4]],attributes:{value:null}}]);
let pending=SceneAssets.load(declared.reference),script=requests.at(-1);
deliver(script,declared.reference.scene_asset.payload_sha256,declared.text.replace('3,4','3,5'));
await assert.rejects(pending,/hash|SHA-256/i);clean();
pending=SceneAssets.load(declared.reference);script=requests.at(-1);script.onerror();
await assert.rejects(pending,/load/i);clean();
pending=SceneAssets.load(declared.reference);script=requests.at(-1);script.onload();
await assert.rejects(pending,/callback/i);clean();
pending=SceneAssets.load(declared.reference);[...timers][0].handler();
await assert.rejects(pending,/timed out/i);clean();
pending=SceneAssets.load(declared.reference);script=requests.at(-1);
deliver(script,'b'.repeat(64),declared.text);
await assert.rejects(pending,/unexpected|hash|callback/i);clean();
pending=SceneAssets.load(declared.reference);script=requests.at(-1);
document.currentScript=script;SceneAssets.receive(declared.reference.scene_asset.payload_sha256,declared.text);
SceneAssets.receive(declared.reference.scene_asset.payload_sha256,declared.text);document.currentScript=null;
await assert.rejects(pending,/duplicate/i);await tick();clean();
assert.throws(()=>SceneAssets.receive(declared.reference.scene_asset.payload_sha256,declared.text),/unexpected/i);
""",
    )


def test_only_local_scripts_and_declared_payload_shapes_are_accepted(tmp_path):
    _node_checks(
        tmp_path,
        r"""
const valid=ref('vector_rings',[]);
for(const path of ['https://example.com/asset.js','http://localhost/asset.js',
 '//remotehost/share/asset.js','file://remotehost/share/asset.js','data:text/javascript,alert(1)',
 'asset.js?changed=1','asset.js#changed','asset.txt']){
 const bad=structuredClone(valid.reference);bad.scene_asset.path=path;
 await assert.rejects(SceneAssets.load(bad),/local|script|URL/i);}
for(const value of [{},null,5,{scene_asset:{kind:'unknown'}}])await assert.rejects(SceneAssets.load(value));
for(const field of ['sha256','payload_sha256']){
 const bad=structuredClone(valid.reference);bad.scene_asset[field]='invalid';
 await assert.rejects(SceneAssets.load(bad),/SHA-256|hash/i);}
assert.equal(requests.length,0,'Invalid declarations request assets');
for(const [kind,value] of [['raster_image',[]],['raster_image','https://example.com/image.png'],
 ['raster_image','//host/image.png'],['raster_image','file://host/image.png'],
 ['raster_image','data:text/html;base64,YWJj'],['vector_rings','not rings'],
 ['vector_rings',[{pts:[[1,2],[3,null]]}]],['vector_rings',[{pts:[[1]]}]],
 ['vector_rings',[{attributes:{}}]]]){
 const declared=ref(kind,value),pending=SceneAssets.load(declared.reference),script=requests.at(-1);
 deliver(script,declared.reference.scene_asset.payload_sha256,declared.text);
 await assert.rejects(pending,/shape|image|rings/i);clean();}
const invalid=ref('vector_rings',[]);invalid.text='{broken';invalid.reference.scene_asset.payload_sha256=digest(invalid.text);
const pending=SceneAssets.load(invalid.reference),script=requests.at(-1);
deliver(script,invalid.reference.scene_asset.payload_sha256,invalid.text);
await assert.rejects(pending,/JSON|Unexpected/i);clean();
""",
    )


def test_a_models_cells_load_whole_and_a_record_of_another_shape_is_refused(tmp_path):
    """A 3-D model's cells (scene_transport.MODEL_CELL_FIELDS) load as written, with their DOI
    index or, written before they carried it, without; a record missing a field, holding one the
    cells no longer carry (an earlier view's tent reaches), with an unknown encoding or with an
    array that is not base64 is refused."""

    _node_checks(
        tmp_path,
        r"""
const cells={encoding:'octree_cells',origin:[683000,5452000,600.5],finest_m:25,roots:[2,1,3],depth:2,count:9,
 tree:'eJxjYAAAAAEAAQ==',values:'eJxjYAAAAAEAAQ==',flags:''};
const good=ref('model_cells',cells),pending=SceneAssets.load(good.reference);
deliver(requests.at(-1),good.reference.scene_asset.payload_sha256,good.text);
assert.deepEqual(await pending,cells);clean();
const indexed={...cells,doi:'AA=='},carried=ref('model_cells',indexed),arriving=SceneAssets.load(carried.reference);
deliver(requests.at(-1),carried.reference.scene_asset.payload_sha256,carried.text);
assert.deepEqual(await arriving,indexed);clean();
const {flags,...missing}=cells;
for(const value of [missing,{...cells,reach:'AA=='},{...cells,encoding:'grid'},{...cells,values:'not base64!'},{...cells,doi:'not base64!'},{...cells,roots:[2,0,3]},
 {...cells,origin:[1,2]},{...cells,finest_m:0}]){
 const declared=ref('model_cells',value),loading=SceneAssets.load(declared.reference);
 deliver(requests.at(-1),declared.reference.scene_asset.payload_sha256,declared.text);
 await assert.rejects(loading,/shape/i);clean();}
""",
    )


def test_a_hidden_bodys_surface_parts_load_whole_and_another_shape_is_refused(tmp_path):
    """The file of a body that opens hidden holds each part of its surface's points and
    triangles (``surface.inside``, ``surface.beyond``) as its reference names them; a part with
    another field, its arrays in another order or not base64, or a part its reference does not
    name, is refused."""

    _node_checks(
        tmp_path,
        r"""
const geometry=(value,fields=Object.keys(value))=>{const declared=ref('layer_geometry',value);declared.reference.scene_asset.fields=fields;return declared;};
const parts={'surface.inside':{vertices:'AAEC',faces:'AwQF'},'surface.beyond':{vertices:'BgcI',faces:'CQoL'}};
const good=geometry(parts),pending=SceneAssets.load(good.reference);
deliver(requests.at(-1),good.reference.scene_asset.payload_sha256,good.text);
assert.deepEqual(await pending,parts);clean();
for(const value of [{'surface.inside':{vertices:'AAEC',faces:'AwQF',encoding:'x'}},{'surface.inside':{faces:'AwQF',vertices:'AAEC'}},
 {'surface.inside':{vertices:'not base64!',faces:'AwQF'}},{'surface.inside':'AAEC'},{'surface.whole':{vertices:'AAEC',faces:'AwQF'}}]){
 const declared=geometry(value,['surface.inside']),loading=SceneAssets.load(declared.reference);
 deliver(requests.at(-1),declared.reference.scene_asset.payload_sha256,declared.text);
 await assert.rejects(loading,/shape|fields/i);clean();}
const undeclared=geometry(parts,['surface.inside']),refused=SceneAssets.load(undeclared.reference);
deliver(requests.at(-1),undeclared.reference.scene_asset.payload_sha256,undeclared.text);
await assert.rejects(refused,/fields/i);clean();
""",
    )


def test_ordered_vector_parts_are_verified_individually_without_bulk_text_joining(tmp_path):
    _node_checks(
        tmp_path,
        r"""
const first=ref('vector_rings',[{pts:[[1,2],[3,4]],attributes:{order:1}}],'parts/first.js');
const second=ref('vector_rings',[{pts:[[5,6],[7,8]],attributes:{order:2}},{pts:[],attributes:{order:3}}],'parts/second.js');
const reference={scene_asset:{kind:'vector_rings',parts:[first.reference.scene_asset,second.reference.scene_asset]}};
let pending=SceneAssets.load(reference);assert.equal(requests.length,1,'Parts are loaded eagerly');
deliver(requests[0],first.reference.scene_asset.payload_sha256,first.text);
for(let attempt=0;attempt<100&&requests.length<2;attempt++)await tick();
assert.equal(requests.length,2);assert.equal(active.size,1,'Earlier part retains a script');
deliver(requests[1],second.reference.scene_asset.payload_sha256,second.text);
assert.deepEqual((await pending).map(row=>row.attributes.order),[1,2,3]);clean();
pending=SceneAssets.load(reference);deliver(requests.at(-1),first.reference.scene_asset.payload_sha256,first.text);
for(let attempt=0;attempt<100&&requests.length<4;attempt++)await tick();
deliver(requests.at(-1),second.reference.scene_asset.payload_sha256,second.text.replace('7,8','7,9'));
await assert.rejects(pending,/hash|SHA-256/i);clean();
for(const invalid of [[],null,[{path:'first.js'}]]){
 await assert.rejects(SceneAssets.load({scene_asset:{kind:'vector_rings',parts:invalid}}));}
await assert.rejects(SceneAssets.load({scene_asset:{kind:'raster_image',parts:reference.scene_asset.parts}}));
""",
    )


def test_utf8_bound_conflicts_and_unrelated_callbacks_do_not_keep_payloads(tmp_path):
    _node_checks(
        tmp_path,
        r"""
const declared=ref('vector_rings',[]),pending=SceneAssets.load(declared.reference),script=requests.at(-1);
for(const [field,value] of [['path','other.js'],['sha256','b'.repeat(64)],['kind','raster_image']]){
 const changed=structuredClone(declared.reference);changed.scene_asset[field]=value;
 await assert.rejects(SceneAssets.load(changed),/conflict/i);}
document.currentScript={};
assert.throws(()=>SceneAssets.receive(declared.reference.scene_asset.payload_sha256,declared.text),/unexpected/i);
document.currentScript=null;deliver(script,declared.reference.scene_asset.payload_sha256,declared.text);
assert.deepEqual(await pending,[]);clean();
for(const text of ['x'.repeat(16*1024*1024+1),'é'.repeat(8*1024*1024+1)]){
 const reference={scene_asset:{kind:'raster_image',path:'oversized.js',sha256:'a'.repeat(64),payload_sha256:digest(text)}};
 const oversized=SceneAssets.load(reference);deliver(requests.at(-1),reference.scene_asset.payload_sha256,text);
 await assert.rejects(oversized,/bounded.*size|exceeds/i);clean();}
""",
    )


def test_assets_are_checked_by_the_pages_own_sha256_where_crypto_subtle_is_absent(tmp_path):
    # A page sent over plain HTTP has no crypto.subtle. Every payload length from empty to past
    # two blocks, multibyte text and a large payload must hash as node's SHA-256 does.
    _node_checks(
        tmp_path,
        r"""
delete globalThis.crypto;assert.equal(globalThis.crypto,undefined);
const texts=[];for(let length=0;length<=140;length++)texts.push('x'.repeat(length));
texts.push('Хэсэг уул \u2028 🜲'.repeat(50),'0123456789'.repeat(120000));
for(const text of texts){
 const declared=ref('vector_rings',[{pts:[[1,2]],attributes:{text}}]);
 let pending=SceneAssets.load(declared.reference),script=requests.at(-1);
 deliver(script,declared.reference.scene_asset.payload_sha256,declared.text);
 assert.equal((await pending)[0].attributes.text,text);clean();
 pending=SceneAssets.load(declared.reference);script=requests.at(-1);
 deliver(script,declared.reference.scene_asset.payload_sha256,declared.text.replace('[1,2]','[1,3]'));
 await assert.rejects(pending,/SHA-256/);clean();}
""",
        page="http://mining.example/index.html",
    )


@pytest.mark.parametrize(
    ("page", "accepted", "refused"),
    [
        (
            "https://mining.example/view/index.html",
            {
                "Scene_Assets/a.js": "https://mining.example/view/Scene_Assets/a.js",
                "/b.js": "https://mining.example/b.js",
                "https://mining.example/c.js": "https://mining.example/c.js",
            },
            ["http://mining.example/c.js", "https://mining.example:8443/c.js"],
        ),
        (
            "http://mining.example/index.html",
            {
                "Scene_Assets/a.js": "http://mining.example/Scene_Assets/a.js",
                "http://mining.example/c.js": "http://mining.example/c.js",
            },
            ["https://mining.example/c.js", "http://mining.example:8080/c.js"],
        ),
    ],
)
def test_a_page_a_web_server_sends_loads_scripts_from_its_own_server_only(
    tmp_path, page, accepted, refused
):
    refused = [
        *refused,
        "https://other.example/c.js",
        "//other.example/c.js",
        "file:///C:/delivery/c.js",
        "data:text/javascript,alert(1)",
        "c.js?changed=1",
        "c.js#changed",
        "c.txt",
    ]
    _node_checks(
        tmp_path,
        f"const accepted={json.dumps(accepted)},refused={json.dumps(refused)};"
        + r"""
const valid=ref('vector_rings',[]);
for(const [path,url] of Object.entries(accepted)){
 const reference=structuredClone(valid.reference);reference.scene_asset.path=path;
 const pending=SceneAssets.load(reference),script=requests.at(-1);assert.equal(script.src,url);
 deliver(script,reference.scene_asset.payload_sha256,valid.text);
 assert.deepEqual(await pending,[]);clean();}
for(const path of refused){
 const reference=structuredClone(valid.reference);reference.scene_asset.path=path;
 await assert.rejects(SceneAssets.load(reference),/script file beside the page/);}
assert.equal(requests.length,Object.keys(accepted).length,'A refused script was requested');
""",
        page=page,
    )


def test_classic_asset_script_loads_from_file_url_without_cors_or_server(tmp_path):
    browser = require_browser("classic asset script loads from file url without cors or server")
    payload = [{"pts": [[500000, 5400000], [500001, 5400002]], "label": "Хэсэг уул"}]
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    payload_hash = hashlib.sha256(text.encode("utf8")).hexdigest()
    asset_script = (
        "window.SceneAssets.receive("
        + json.dumps([payload_hash, text], ensure_ascii=True, separators=(",", ":"))[1:-1]
        + ");\n"
    )
    asset = tmp_path / "asset.js"
    asset.write_text(asset_script, encoding="utf8")
    tampered_asset = tmp_path / "tampered_asset.js"
    tampered_asset.write_text(asset_script.replace("500001", "500003"), encoding="utf8")
    reference = {
        "scene_asset": {
            "kind": "vector_rings",
            "path": asset.name,
            "sha256": hashlib.sha256(asset.read_bytes()).hexdigest(),
            "payload_sha256": payload_hash,
        }
    }
    tampered_reference = {
        "scene_asset": {
            **reference["scene_asset"],
            "path": tampered_asset.name,
            "sha256": hashlib.sha256(tampered_asset.read_bytes()).hexdigest(),
        }
    }
    page = tmp_path / "offline.html"
    page.write_text(
        "<!doctype html><meta charset='utf-8'><body><script>"
        + _LOADER.read_text(encoding="utf8")
        + "\nconst reference="
        + json.dumps(reference)
        + ";const tamperedReference="
        + json.dumps(tampered_reference)
        + ";SceneAssets.load(reference).then(async value=>{"
        + "let tamperRejected=false;try{await SceneAssets.load(tamperedReference);}"
        + "catch(error){tamperRejected=/SHA-256/.test(String(error));}"
        + "const result={passed:true,local:location.protocol==='file:',secure:isSecureContext,"
        + "value,tamperRejected,remaining:document.querySelectorAll('script[src]').length};"
        + "const pre=document.createElement('pre');pre.id='asset-result';"
        + "pre.textContent=JSON.stringify(result);document.body.append(pre);"
        + "}).catch(error=>{const pre=document.createElement('pre');pre.id='asset-result';"
        + "pre.textContent=JSON.stringify({error:String(error)});document.body.append(pre);});"
        + "</script></body>",
        encoding="utf8",
    )
    _browser_report = browser_result(
        browser,
        tmp_path,
        page.read_text(encoding="utf8"),
        "asset-result",
        path=page,
        window="900,700",
        budget_ms=10000,
        timeout=30,
    )
    assert _browser_report == {
        "passed": True,
        "local": True,
        "secure": True,
        "value": payload,
        "tamperRejected": True,
        "remaining": 0,
    }
