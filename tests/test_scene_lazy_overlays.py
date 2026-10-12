"""Dynamic mapped evidence keeps compact picking IDs and original source records."""

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import browser_result, require_browser
from tests.helpers.scenes import _scene


def _overlay_scene():
    scene = _scene()
    scene["bodies"][0]["parts"] = [
        {
            "part": 1,
            "top_easting_m": 50,
            "top_northing_m": 20,
            "top_elevation_m": -10,
            "ground_elevation_m": 100,
            "centroid_easting_m": 50,
            "centroid_northing_m": 20,
            "centroid_elevation_m": 0,
            "volume_m3": 1,
            "closed": True,
        }
    ]
    scene["overlays"] = [
        {
            "name": "Visible survey line",
            "visible_default": True,
            "classes": [
                {"value": "line", "label": "Survey line", "colour": [0.9, 0.6, 0.2], "count": 1}
            ],
            "rings": [
                {
                    "cls": "line",
                    "pts": [[40, 50], [75, 50]],
                    "label": "Visible original",
                    "attributes": {"record_id": "LINE-01"},
                }
            ],
        },
        {
            "name": "Hidden field observations",
            "visible_default": False,
            "role": "observation",
            "qualification": "FIELD_SCREENING_ONLY; units and uncertainty retained",
            "scientific_metadata": {"original_table": "soil_samples", "resolution_m": 1},
            "classes": [
                {"value": "sample", "label": "Field sample", "colour": [0.2, 0.8, 0.4], "count": 1}
            ],
            "rings": [
                {
                    "cls": "sample",
                    "pts": [[-75, -50], [-35, -50]],
                    "label": "HU original sample",
                    "attributes": {
                        "sample_id": "HU-original-42",
                        "Cu_ppm": 23.5,
                        "_source_id": "immutable-source-id",
                        "_source_record": "soil_samples:42",
                        "source_sha256": "original-source-sha256",
                        "qa_notes": "Original provider uncertainty pending",
                    },
                }
            ],
        },
    ]
    scene["drillholes"].append(
        {
            "id": "H2",
            "e": -60,
            "n": 0,
            "z": 100,
            "e1": -60,
            "n1": 0,
            "z1": -100,
            "depth_m": 200,
            "kind": "historical",
            "path_basis": "Vertical display assumption",
            "logs": [
                {
                    "key": "cu",
                    "label": "Copper",
                    "unit": "%",
                    "type": "numeric",
                    "intervals": [
                        {"from_m": 20, "to_m": 60, "value": 1, "sample_id": "Interval-original"}
                    ],
                }
            ],
        }
    )
    return scene


def _run_browser(tmp_path, checks):
    browser = require_browser(" run browser")
    page = render_scene_html(_overlay_scene())
    instrumentation = r"""
<script>
window.overlayProbe={uploads:0,deleted:0,live:new Set()};
const upload=WebGLRenderingContext.prototype.bufferData,remove=WebGLRenderingContext.prototype.deleteBuffer;
const create=WebGLRenderingContext.prototype.createBuffer;
WebGLRenderingContext.prototype.createBuffer=function(){const buffer=create.call(this);overlayProbe.live.add(buffer);return buffer;};
WebGLRenderingContext.prototype.bufferData=function(...args){overlayProbe.uploads++;return upload.apply(this,args);};
WebGLRenderingContext.prototype.deleteBuffer=function(buffer){overlayProbe.live.delete(buffer);overlayProbe.deleted++;return remove.call(this,buffer);};
</script>
"""
    page = page.replace('<script id="scene"', instrumentation + '<script id="scene"', 1)
    script = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 try{__CHECKS__;result.passed=true;}catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='overlay-result';output.textContent=JSON.stringify(result);document.body.append(output);
},100));
""".replace("__CHECKS__", checks)
    page = page.replace(
        "window.addEventListener('resize',draw);draw();",
        script + "window.addEventListener('resize',draw);draw();",
    )
    path = tmp_path / "lazy_overlay.html"
    path.write_text(page, encoding="utf8")
    report = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "overlay-result",
        path=path,
        window="1200,900",
        budget_ms=4000,
        timeout=50,
        headless="--headless",
    )
    assert report == {"passed": True}, report


def test_dynamic_picking_refresh_preserves_static_keys_and_interval_update_orders(tmp_path):
    checks = r"""
check(typeof inspector.setOverlays==='function','Dynamic overlay refresh API is missing');
const evidence=overlayBufs.find(mesh=>mesh.ov===1);
// This API check supplies a borrowed mesh independent of the browser's lazy loader.
const borrowed=evidence||(()=>{const mesh=ribbon(S.overlays[1].rings[0].pts,LIFT);return Object.assign(mesh,{ov:1,ri:0,feature:S.overlays[1].rings[0],col:[.2,.8,.4]});})();
overlayVisible[1]=true;const meshList=[...overlayBufs.filter(mesh=>mesh.ov!==1),borrowed];
const location=project(-55,-50,GZ(-55,-50)+LIFT),intervalLocation=project(-60,0,70);
inspector.setOverlays(meshList);draw();
let entry=inspector.pick(location.x,location.y);check(entry?.key==='overlay:1:0','New overlay cannot be picked');
const stableId=entry.id,baselineBuffers=overlayProbe.live.size;
inspector.inspect(entry.key);const details=document.getElementById('feature-inspector');
check(details.textContent.includes('HU-original-42')&&details.textContent.includes('23.5'),'Original attributes were lost');
check(details.textContent.includes('EPSG:'+S.epsg)&&details.textContent.includes('immutable-source-id')&&details.textContent.includes('soil_samples:42')&&details.textContent.includes('original-source-sha256'),'Source identity or CRS was lost');
check(details.textContent.includes('FIELD_SCREENING_ONLY')&&details.textContent.includes('Original provider uncertainty pending'),'Qualification or provider notes were lost');
for(let i=0;i<20;i++){inspector.setOverlays(meshList);draw();entry=inspector.pick(location.x,location.y);check(entry?.id===stableId,'Repeated overlay refresh leaked numeric IDs');check(overlayProbe.live.size===baselineBuffers,'Inspector refresh allocated or leaked mesh buffers');}
inspector.setIntervals([]);check(!details.hidden&&details.dataset.feature==='overlay:1:0','Interval update cleared unrelated pinned overlay');
inspector.setOverlays(meshList);inspector.setIntervals(drillLogs.picks);draw();
check(inspector.pick(intervalLocation.x,intervalLocation.y)?.key==='interval:0','Overlay then interval update lost intervals');
inspector.inspect('interval:0');inspector.setOverlays(meshList);check(!details.hidden&&details.dataset.feature==='interval:0','Overlay refresh cleared pinned interval');
inspector.setIntervals(drillLogs.picks);check(details.hidden,'Replacing intervals retained stale interval details');
inspector.setIntervals(drillLogs.picks);inspector.setOverlays(meshList);draw();
check(inspector.pick(intervalLocation.x,intervalLocation.y)?.key==='interval:0','Interval then overlay update lost intervals');
inspector.inspect('hole:0');check(details.textContent.includes('DDH-01'),'Static hole key disappeared');
inspector.inspect('body:0');check(details.textContent.includes('12.5 mV/V'),'Static body key disappeared');
inspector.inspect('part:0');check(details.dataset.feature==='part:0'&&details.textContent.includes('Part 1'),'Static part key disappeared');
geoVisible[0]=true;inspector.inspect('geology:0');check(details.textContent.includes('Granodiorite'),'Static geology key disappeared');
inspector.inspect('overlay:1:0');inspector.setOverlays(meshList.filter(mesh=>mesh.ov!==1));draw();
check(details.hidden,'Removed pinned overlay stayed visible');
check(inspector.pick(location.x,location.y)?.key!=='overlay:1:0','Removed overlay retained a picking entry');
check(inspector.pick(intervalLocation.x,intervalLocation.y)?.key==='interval:0','Removing an overlay discarded the independent interval collection');
const visibleDetails=details.textContent;inspector.inspect('overlay:1:0');check(details.hidden&&details.textContent===visibleDetails,'Stale overlay key remained registered');
check(gl.getError()===0,'Dynamic picker changed WebGL state');
"""
    _run_browser(tmp_path, checks)


def test_browser_hidden_overlays_allocate_only_when_visible_and_release_on_hide(tmp_path):
    checks = r"""
check(overlayBufs.filter(mesh=>mesh.ov===1).length===0,'Hidden overlay allocated geometry at startup');
check(overlayBufs.filter(mesh=>mesh.ov===0).length===1,'Default visible overlay missing');
const control=document.querySelector('input[data-ov="1"]'),details=document.getElementById('feature-inspector');
const baselineLive=overlayProbe.live.size,baselineUploads=overlayProbe.uploads;
const location=project(-55,-50,GZ(-55,-50)+LIFT);
let stableId=null;
for(let i=0;i<12;i++){
 control.checked=true;control.dispatchEvent(new Event('change'));
 check(overlayBufs.filter(mesh=>mesh.ov===1).length===1,'Visible overlay missing or duplicated');
 check(overlayProbe.uploads===baselineUploads+i+1,'Hidden geometry reuploaded or duplicate buffers created');
 check(overlayProbe.live.size===baselineLive+1,'Visible overlay buffer count changed');
 const entry=inspector.pick(location.x,location.y);check(entry?.key==='overlay:1:0','Lazy overlay not registered for picking');
 if(stableId==null)stableId=entry.id;check(entry.id===stableId,'Overlay toggles accumulated stale picking IDs');
 inspector.inspect(entry.key);check(details.textContent.includes('HU-original-42')&&details.textContent.includes('soil_samples:42'),'Lazy inspection lost original source records');
 control.checked=false;control.dispatchEvent(new Event('change'));
 check(overlayBufs.filter(mesh=>mesh.ov===1).length===0,'Hidden overlay retained geometry');
 check(overlayProbe.live.size===baselineLive,'Hidden overlay leaked GPU buffers');
 check(details.hidden&&inspector.pick(location.x,location.y)?.key!=='overlay:1:0','Hidden overlay retained a picking registration');
}
check(overlayProbe.deleted>=12,'Hide did not release buffer ownership');
check(inspector.pick(project(0,0,50).x,project(0,0,50).y)?.key==='hole:0','Overlay lifecycle damaged static hole picking');
check(gl.getError()===0,'Lazy overlay lifecycle left a WebGL error');
"""
    _run_browser(tmp_path, checks)
