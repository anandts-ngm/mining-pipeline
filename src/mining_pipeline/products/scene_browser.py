"""Portable offline browser view of the scientific product scene."""

import json
import math
from pathlib import Path

import numpy as np


def _json_safe(value):
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Path):
        return str(value)
    return value


def render_scene_html(scene: dict) -> str:
    """Render existing models with shared drill symbols and source-preserving logs."""
    from mining_pipeline.core.drilling.interval_logs import build_scene_logs
    from mining_pipeline.products.drill_style import drillhole_path, drillhole_style

    if scene.get("coordinate_mode") == "local_hole":
        if scene.get("epsg") is not None:
            raise ValueError("local hole view cannot declare a geospatial CRS")
        if not str(scene.get("coordinate_basis") or "").strip():
            raise ValueError("local hole view requires an explicit spatial assumption basis")
        if any(
            scene.get(key)
            for key in ("bodies", "geology", "terrain", "surfaces", "overlays", "boundary")
        ):
            raise ValueError(
                "local hole view cannot contain geospatial model, terrain or overlay inputs"
            )
        for hole in scene.get("drillholes", []):
            if (
                hole.get("coordinate_mode") != "local_hole"
                or not str(hole.get("path_basis") or "").strip()
            ):
                raise ValueError(
                    "local hole geometry requires its own explicit local spatial path basis"
                )
    payload = json.dumps(_json_safe(scene), allow_nan=False).replace("</", "<\\/")
    inspection = (Path(__file__).parent / "scene_inspection.js").read_text(encoding="utf-8")
    camera = (Path(__file__).parent / "scene_camera.js").read_text(encoding="utf-8")
    transparency = (Path(__file__).parent / "scene_transparency.js").read_text(encoding="utf-8")
    logs = (Path(__file__).parent / "scene_drill_logs.js").read_text(encoding="utf-8")
    assets = (Path(__file__).parent / "scene_asset_loader.js").read_text(encoding="utf-8")
    logs_payload = build_scene_logs(scene)
    paths = {
        str(index): path
        for index, hole in enumerate(scene.get("drillholes", []))
        if (path := drillhole_path(hole)) is not None
    }
    logs_payload["paths"] = {index: path["points"] for index, path in paths.items()}
    logs_payload["path_basis"] = {index: path["path_basis"] for index, path in paths.items()}
    logs_payload["unlocated_hole_indices"] = [
        index for index in range(len(scene.get("drillholes", []))) if str(index) not in paths
    ]
    log_data = json.dumps(logs_payload, allow_nan=False).replace("<", "\\u003c")
    style_data = json.dumps(drillhole_style(scene), allow_nan=False).replace("<", "\\u003c")
    return (
        _SCENE_TEMPLATE.replace("__INSPECTION_JS__", inspection)
        .replace("__CAMERA_JS__", camera)
        .replace("__TRANSPARENCY_JS__", transparency)
        .replace("__DRILL_LOG_JS__", logs)
        .replace("__SCENE_ASSET_JS__", assets)
        .replace("__DRILL_LOG_DATA__", log_data)
        .replace("__DRILLHOLE_STYLE__", style_data)
        .replace("__SCENE_JSON__", payload)
    )


_SCENE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Geophysical inversion 3-D scene</title>
<style>
html,body{margin:0;height:100%;background:#101418;color:#e6e6e6;font:13px/1.4 system-ui,Segoe UI,Arial}
#c{display:block;width:100vw;height:100vh}
#hud{position:fixed;left:12px;top:12px;background:rgba(16,20,24,.86);padding:10px 12px;border-radius:6px;max-width:360px;max-height:calc(100vh - 24px);overflow-y:auto;box-sizing:border-box;overflow-wrap:anywhere}
#hud h1{font-size:14px;margin:0 0 6px}
#hud label{display:block;margin:4px 0}
#hud .row{display:flex;gap:8px;align-items:center}
#hud .row>label{min-width:0;max-width:100%}
#hud select{min-width:0;max-width:100%}
#hud input[type=range]{width:150px}
#hud .sw{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:6px;vertical-align:middle}
#hud .grp{margin:10px 0 2px;font-weight:600;border-top:1px solid rgba(255,255,255,.2);padding-top:6px}
#hud .grpnote{font-size:11px;opacity:.85;margin:0 0 4px}
#hud details{margin-top:8px;border-top:1px solid rgba(255,255,255,.2);padding-top:6px}
#hud summary{cursor:pointer;font-weight:600}
#hud summary:focus-visible{outline:2px solid #8dd8ff;outline-offset:3px}
#hud details .grpnote{margin-top:6px;overflow-wrap:anywhere}
#coords{position:fixed;right:12px;bottom:12px;background:rgba(16,20,24,.86);padding:8px 10px;border-radius:6px;font-family:Consolas,monospace;font-size:12px}
#labels{position:fixed;inset:0;pointer-events:none;overflow:hidden;z-index:1}
#labels div{position:absolute;transform:translate(-50%,-50%);white-space:nowrap;font-family:Consolas,monospace;font-size:11px;text-shadow:0 0 3px #000,0 0 6px #000}
#labels .tick{color:#9fb4c7}
#labels .depth{color:#ffe08a;background:rgba(16,20,24,.7);padding:1px 4px;border-radius:3px}
#labels .strike{color:#8ef0a4;background:rgba(16,20,24,.7);padding:1px 4px;border-radius:3px}
#labels .hole{color:#f6b5f0;background:rgba(16,20,24,.72);padding:1px 4px;border-radius:3px;cursor:help}
#labels .hole.proposed{color:#ff9d93}
#labels .floor{color:#e6b98f;background:rgba(16,20,24,.7);padding:1px 4px;border-radius:3px}
#labels .ground{color:#cfe6ff}
#labels .line{color:#e9c4ff;background:rgba(16,20,24,.72);padding:1px 4px;border-radius:3px;cursor:help}
#labels [data-inspect]{pointer-events:auto;cursor:pointer}
#feature-inspector{font:12px/1.4 system-ui,Segoe UI,Arial}
#feature-inspector .inspection-header{position:sticky;top:-8px;background:#141a20;margin:-8px -10px 8px;padding:8px 10px;z-index:2;border-bottom:1px solid rgba(255,255,255,.15)}
#feature-inspector .inspection-header h2{margin-right:60px}
#feature-inspector button{position:absolute;right:10px;top:8px;cursor:pointer;background:transparent;color:#e6e6e6;border:1px solid rgba(255,255,255,.2);border-radius:4px;padding:3px 9px;font:inherit}
#feature-inspector dl{display:grid;grid-template-columns:110px 1fr;gap:4px 12px;margin:8px 0 12px}
#feature-inspector dt{color:#9fb4c7}#feature-inspector dd{margin:0;overflow-wrap:anywhere}
#feature-inspector details{border-top:1px solid rgba(255,255,255,.15);margin-top:8px;padding-top:6px}#feature-inspector summary{cursor:pointer;font-weight:600}
#feature-inspector .inspection-table{overflow:auto;max-height:340px;margin-top:6px}
#feature-inspector table{width:max-content;min-width:100%}#panel #feature-inspector th,#panel #feature-inspector td{text-align:left;vertical-align:top;white-space:nowrap;overflow-wrap:normal;min-width:84px}
#panel #feature-inspector td.description{font:12px/1.5 system-ui,Segoe UI,Arial;white-space:normal;overflow-wrap:break-word;min-width:280px;max-width:420px}
#panel #feature-inspector td[data-field=source],#panel #feature-inspector td[data-field=source_locator],#panel #feature-inspector td[data-field=source_sha256],#panel #feature-inspector td[data-field=depth_basis]{white-space:normal;overflow-wrap:anywhere;min-width:220px;max-width:300px}
#panel #feature-inspector td[data-field=notes]{white-space:normal;overflow-wrap:anywhere;min-width:220px;max-width:320px}
#panel #feature-inspector td[data-field=notes] details{border:0;margin:0;padding:0;width:280px}#panel #feature-inspector td[data-field=notes] details div{white-space:pre-wrap;margin-top:6px}
#panel{position:fixed;right:12px;top:12px;background:rgba(16,20,24,.94);padding:8px 10px;border-radius:6px;width:min(560px,calc(100vw - 48px));max-height:calc(100vh - 65px);overflow:auto;z-index:3;box-sizing:border-box}
#hud{z-index:3}
#panel tbody tr.tgt td{background:rgba(255,140,90,.16)}
#panel h2{font-size:12px;margin:0 0 6px;font-weight:600}
#panel table{border-collapse:collapse;font-size:11px;font-family:Consolas,monospace}
#panel th,#panel td{padding:2px 6px;text-align:right;border-bottom:1px solid rgba(255,255,255,.08)}
#panel th{color:#9fb4c7;font-weight:600;position:sticky;top:0;background:#141a20}
#panel td.l,#panel th.l{text-align:left}
#panel tr.sel td{background:rgba(255,224,138,.14)}
#panel .sw{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px}
#panel a{color:#8dd8ff}
#panel .note{color:#9fb4c7;margin-top:6px;font-size:11px;max-width:44em;font-family:system-ui,Segoe UI,Arial}
#toggle{position:fixed;left:12px;bottom:12px;z-index:4;background:rgba(16,20,24,.9);color:#e6e6e6;border:1px solid rgba(255,255,255,.2);border-radius:6px;padding:5px 10px;font:12px system-ui,Segoe UI,Arial;cursor:pointer}
#toggle:hover{background:rgba(44,54,64,.95)}
#warn{position:fixed;left:12px;bottom:12px;background:rgba(120,30,30,.9);padding:8px 10px;border-radius:6px;max-width:420px}
</style></head><body>
<canvas id="c"></canvas>
<div id="hud"></div><div id="panel"></div><div id="labels"></div><div id="coords"></div>
<button id="toggle" type="button">Hide panels</button><div id="warn" hidden></div>
<script id="scene" type="application/json">__SCENE_JSON__</script>
<script id="drill-log-data" type="application/json">__DRILL_LOG_DATA__</script>
<script id="drillhole-style" type="application/json">__DRILLHOLE_STYLE__</script>
<script>
__INSPECTION_JS__
__CAMERA_JS__
__TRANSPARENCY_JS__
__DRILL_LOG_JS__
__SCENE_ASSET_JS__
(function(){
const S=JSON.parse(document.getElementById('scene').textContent);
const drillLogData=JSON.parse(document.getElementById('drill-log-data').textContent);
const drillStyle=JSON.parse(document.getElementById('drillhole-style').textContent);
const localHole=S.coordinate_mode==='local_hole';
const ipOnly=S.method==='ip';document.title=localHole?'Illustrative local hole log':(S.title||((ipOnly?'DC/IP':'Magnetic')+' inversion 3-D scene'));
const canvas=document.getElementById('c');const gl=canvas.getContext('webgl',{antialias:true,powerPreference:'high-performance'});
let inspector=null,sceneRevision=0;
if(!gl){document.getElementById('warn').hidden=false;document.getElementById('warn').textContent='WebGL is not available in this viewer.';return;}
let contextLost=false,applyingRestoredState=false,textureGeneration=0;
const restoreKey='mining-pipeline.scene.restore:'+window.location.href;
let restoredState=null;
try{const saved=sessionStorage.getItem(restoreKey);sessionStorage.removeItem(restoreKey);if(saved){const state=JSON.parse(saved);if(state.run_id===S.run_id&&state.project===S.project)restoredState=state;}}catch{}
function b64f(s){const b=atob(s);const u=new Uint8Array(b.length);for(let i=0;i<b.length;i++)u[i]=b.charCodeAt(i);return new Float32Array(u.buffer);}
function b64u(s){const b=atob(s);const u=new Uint8Array(b.length);for(let i=0;i<b.length;i++)u[i]=b.charCodeAt(i);return new Uint32Array(u.buffer);}
const O=S.origin;const B=S.bounds;
const span=S.view_span_m||Math.max(B.emax-B.emin,B.nmax-B.nmin,1);
const camera=SceneCamera.create(span);
const cameraActions=[];
for(const method of ['rotate','pan','zoom','reset']){const operation=camera[method];camera[method]=(...args)=>{if(method==='reset')cameraActions.length=0;else cameraActions.push([method,args]);return operation(...args);};}
for(const [method,args] of restoredState?.cameraActions||[])if(['rotate','pan','zoom'].includes(method)&&Array.isArray(args)&&args.every(Number.isFinite))camera[method](...args);
let vexag=1.0,surfaceAlpha=0.6,bodyAlpha=1.0;const visible={};
let showGround=true,showDepths=true,showStrikes=true,labelAll=false;
function shown(p,i){if(!visible[p.body])return false;if(selected>=0)return selected===i;
 return labelAll||p.major;}
const vsrc=`attribute vec3 p;attribute vec3 nrm;attribute vec2 uv;uniform mat4 mvp;uniform mat3 nm;uniform float vex;uniform vec3 org;varying vec3 vn;varying vec2 vuv;varying float vz;
void main(){vec3 q=vec3(p.x-org.x,p.y-org.y,(p.z-org.z)*vex);gl_Position=mvp*vec4(q,1.0);vn=nm*vec3(nrm.x,nrm.y,nrm.z/vex);vuv=uv;vz=p.z;}`;
const fsrc=`precision mediump float;uniform vec4 col;uniform sampler2D tex;uniform int useTex;uniform int unlit;uniform int transparencyPass;uniform float alpha;varying vec3 vn;varying vec2 vuv;
void main(){vec3 L=normalize(vec3(0.4,0.3,0.85));float d=abs(dot(normalize(vn),L));vec4 c=col;if(useTex==1){c=texture2D(tex,vuv);}float a=clamp(alpha*c.a,0.,1.);if(a<=0.)discard;vec3 rgb=unlit==1?c.rgb:c.rgb*(0.45+0.55*d);if(transparencyPass==1){gl_FragColor=vec4(rgb*a,a);}else if(transparencyPass==2){gl_FragColor=vec4(a);}else{gl_FragColor=vec4(rgb,transparencyPass==3?1.:a);}}`;
function shader(t,s){const sh=gl.createShader(t);gl.shaderSource(sh,s);gl.compileShader(sh);return sh;}
const prog=gl.createProgram();gl.attachShader(prog,shader(gl.VERTEX_SHADER,vsrc));gl.attachShader(prog,shader(gl.FRAGMENT_SHADER,fsrc));gl.linkProgram(prog);gl.useProgram(prog);
const transparency=SceneTransparency.create(gl),transparencyPass=gl.getUniformLocation(prog,'transparencyPass');
const A={p:gl.getAttribLocation(prog,'p'),n:gl.getAttribLocation(prog,'nrm'),uv:gl.getAttribLocation(prog,'uv')};
const U={mvp:gl.getUniformLocation(prog,'mvp'),nm:gl.getUniformLocation(prog,'nm'),vex:gl.getUniformLocation(prog,'vex'),org:gl.getUniformLocation(prog,'org'),col:gl.getUniformLocation(prog,'col'),tex:gl.getUniformLocation(prog,'tex'),useTex:gl.getUniformLocation(prog,'useTex'),unlit:gl.getUniformLocation(prog,'unlit'),alpha:gl.getUniformLocation(prog,'alpha')};
function localPositions(arr){const out=new Float32Array(arr.length);for(let i=0;i<arr.length;i++)out[i]=arr[i]-O[i%3];return out;}
function positionBuffer(arr){return buf(localPositions(arr));}
function surfaceVertices(record){const local=b64f(record.vertices),out=new Float64Array(local.length),o=record.encoding==='local_float32'?record.render_origin_m:[0,0,0];for(let i=0;i<local.length;i++)out[i]=local[i]+o[i%3];return out;}
function buf(arr,target){const b=gl.createBuffer();gl.bindBuffer(target||gl.ARRAY_BUFFER,b);gl.bufferData(target||gl.ARRAY_BUFFER,arr,gl.STATIC_DRAW);return b;}
function normals(v,f){const n=new Float32Array(v.length);for(let i=0;i<f.length;i+=3){const a=f[i]*3,b=f[i+1]*3,c=f[i+2]*3;const ux=v[b]-v[a],uy=v[b+1]-v[a+1],uz=v[b+2]-v[a+2];const wx=v[c]-v[a],wy=v[c+1]-v[a+1],wz=v[c+2]-v[a+2];const nx=uy*wz-uz*wy,ny=uz*wx-ux*wz,nz=ux*wy-uy*wx;for(const k of[a,b,c]){n[k]+=nx;n[k+1]+=ny;n[k+2]+=nz;}}return n;}
const meshes=[];
// Geological model unit surfaces (GemPy): translucent, toggled per unit.
const geoMeshes=[];const geoVisible=[];
(S.geology||[]).forEach((gd,i)=>{const v=surfaceVertices(gd);const f=b64u(gd.faces);const idx=new Uint16Array(f.length);let ok=v.length/3<65536;for(let k=0;k<f.length;k++)idx[k]=f[k];
 if(!ok){gl.getExtension('OES_element_index_uint');}
 geoMeshes.push({name:gd.name,colour:gd.colour,vb:positionBuffer(v),nb:buf(normals(v,f)),ib:buf(ok?idx:f,gl.ELEMENT_ARRAY_BUFFER),count:f.length,type:ok?gl.UNSIGNED_SHORT:gl.UNSIGNED_INT});geoVisible[i]=gd.visible_default!==false;});
S.bodies.forEach((bd,i)=>{const v=surfaceVertices(bd);const f=b64u(bd.faces);const idx=new Uint16Array(f.length);let ok=v.length/3<65536;for(let k=0;k<f.length;k++)idx[k]=f[k];
 const m={name:bd.name,colour:bd.colour,bounds:SceneInspection.vertexBounds(v),vb:positionBuffer(v),nb:buf(normals(v,f)),ib:buf(ok?idx:f,gl.ELEMENT_ARRAY_BUFFER),count:f.length,type:ok?gl.UNSIGNED_SHORT:gl.UNSIGNED_INT,visible:true,uint:!ok};
 if(!ok){gl.getExtension('OES_element_index_uint');}meshes.push(m);visible[i]=bd.visible_default!==false&&!bd.planning_excluded;});
const SZ=S.surface_elevation_m;
// The ground. With a terrain grid every drape, outline and grid line follows the real
// topography, so a body's depth below ground is what the eye measures; without one they fall
// back to a single flat sheet at the median elevation, and the panel says so.
const TER=S.terrain||null;const TZ=TER?b64f(TER.z):null;
function terrainQuadSupported(xmin,ymin,xmax,ymax){
 if(!TER||!TER.display_fallback)return true;const e=TER.extent;
 if(xmin<e[0]||xmax>e[2]||ymin<e[1]||ymax>e[3])return false;
 const sx=(TER.nx-1)/(e[2]-e[0]),sy=(TER.ny-1)/(e[3]-e[1]);
 const x0=Math.max(0,Math.floor((xmin-e[0])*sx)),x1=Math.min(TER.nx-1,Math.ceil((xmax-e[0])*sx));
 const y0=Math.max(0,Math.floor((ymin-e[1])*sy)),y1=Math.min(TER.ny-1,Math.ceil((ymax-e[1])*sy));
 for(let y=y0;y<=y1;y++)for(let x=x0;x<=x1;x++)if(TER.display_fallback[y*TER.nx+x])return false;
 return true;}
function terrainZ(x,y){if(!TER)return SZ;const e=TER.extent;
 const fx=Math.max(0,Math.min(TER.nx-1,(x-e[0])/(e[2]-e[0])*(TER.nx-1)));
 const fy=Math.max(0,Math.min(TER.ny-1,(y-e[1])/(e[3]-e[1])*(TER.ny-1)));
 const x0=Math.floor(fx),y0=Math.floor(fy),x1=Math.min(TER.nx-1,x0+1),y1=Math.min(TER.ny-1,y0+1);
 const tx=fx-x0,ty=fy-y0;
 const z=(TZ[y0*TER.nx+x0]*(1-tx)+TZ[y0*TER.nx+x1]*tx)*(1-ty)
        +(TZ[y1*TER.nx+x0]*(1-tx)+TZ[y1*TER.nx+x1]*tx)*ty;
 return isFinite(z)?z:SZ;}
// One terrain cell: the step anything drawn on the ground is densified to.
const TSTEP=TER?Math.max((TER.extent[2]-TER.extent[0])/(TER.nx-1),(TER.extent[3]-TER.extent[1])/(TER.ny-1)):0;
const DRAPE_N=TER?160:1;
// Drapes with the same footprint share one terrain mesh; image pixels stay in their
// embedded source until the user selects that drape.
const drapeMeshes={};
const surfaces=(S.surfaces||[]).map(sd=>{const ex=sd.extent;const n1=DRAPE_N+1;
 const support=TER?[Math.max(ex[0],TER.extent[0]),Math.max(ex[1],TER.extent[1]),Math.min(ex[2],TER.extent[2]),Math.min(ex[3],TER.extent[3])]:ex;
 if(support[2]<=support[0]||support[3]<=support[1])return {name:sd.name,count:0,tex:null,image:null,status:'unsupported'};
 const key=ex.join(',');const shared=drapeMeshes[key];
 if(shared)return {name:sd.name,vb:shared.vb,nb:shared.nb,uvb:shared.uvb,ib:shared.ib,count:shared.count,tex:null,image:null,status:shared.count?'idle':'unsupported'};
 const v=new Float64Array(n1*n1*3),uv=new Float32Array(n1*n1*2),nrm=new Float32Array(n1*n1*3);
 for(let j=0;j<n1;j++)for(let i=0;i<n1;i++){const u=i/DRAPE_N,w=j/DRAPE_N,k=j*n1+i;
  const x=support[0]+(support[2]-support[0])*u,y=support[1]+(support[3]-support[1])*w;
  // Clipping changes only the supported mesh footprint. UV remains relative to
  // the full source image, so a remote tile is never stretched over local terrain.
  v[k*3]=x;v[k*3+1]=y;v[k*3+2]=terrainZ(x,y);uv[k*2]=(x-ex[0])/(ex[2]-ex[0]);uv[k*2+1]=1-(y-ex[1])/(ex[3]-ex[1]);}
 // Finite-difference normals, so the relief is shaded and the drape reads as ground.
 const dx=(support[2]-support[0])/DRAPE_N,dy=(support[3]-support[1])/DRAPE_N;
 for(let j=0;j<n1;j++)for(let i=0;i<n1;i++){const k=j*n1+i;
  const zl=v[(j*n1+Math.max(0,i-1))*3+2],zr=v[(j*n1+Math.min(n1-1,i+1))*3+2];
  const zd=v[(Math.max(0,j-1)*n1+i)*3+2],zu=v[(Math.min(n1-1,j+1)*n1+i)*3+2];
  const ax=-(zr-zl)/(2*dx),ay=-(zu-zd)/(2*dy),L=Math.hypot(ax,ay,1);
  nrm[k*3]=ax/L;nrm[k*3+1]=ay/L;nrm[k*3+2]=1/L;}
 const ids=[];
 for(let j=0;j<DRAPE_N;j++)for(let i=0;i<DRAPE_N;i++){const a=j*n1+i,b=a+1,c=a+n1,d=c+1;
  if(terrainQuadSupported(v[a*3],v[a*3+1],v[d*3],v[d*3+1]))ids.push(a,b,d,a,d,c);}
 const idx=new Uint16Array(ids);
 const o={name:sd.name,vb:positionBuffer(v),nb:buf(nrm),uvb:buf(uv),ib:buf(idx,gl.ELEMENT_ARRAY_BUFFER),count:idx.length,tex:null,image:null,status:idx.length?'idle':'unsupported'};
 drapeMeshes[key]={vb:o.vb,nb:o.nb,uvb:o.uvb,ib:o.ib,count:o.count};
 return o;});
let surfaceIndex=surfaces.findIndex((_,i)=>S.surfaces[i].visible_default!==false);
let requestedSurfaceIndex=-1;
function surfaceTextureStatus(){const panel=document.getElementById('surface-status');if(!panel)return;const status=surfaces[surfaceIndex]?.status;panel.textContent=status==='unsupported'?'No supported local terrain overlaps this raster. Inspect its full native extent in QGIS or the native viewer.':status==='loading'?'Loading draped image…':status==='error'?'The selected draped image could not be displayed. Select it again to retry.':'';}
function releaseSurfaceTexture(index){const surface=surfaces[index];if(!surface)return;surface.loadToken=null;if(surface.image){surface.image.onload=surface.image.onerror=null;surface.image.removeAttribute('src');surface.image=null;}if(surface.tex&&!contextLost)gl.deleteTexture(surface.tex);surface.tex=null;surface.status=surface.count?'idle':'unsupported';}
function ensureSurfaceTexture(index){const surface=surfaces[index];if(!surface||!surface.count||surface.tex||surface.image||surface.status==='loading'||surface.status==='error'||contextLost)return;
 const generation=textureGeneration,token={};surface.loadToken=token;surface.status='loading';surfaceTextureStatus();
 const selected=()=>!contextLost&&!gl.isContextLost()&&generation===textureGeneration&&surface.loadToken===token&&surfaceIndex===index&&surfaceAlpha>0;
 function loadImage(source){if(!selected())return;const image=new Image();surface.image=image;
 image.onload=()=>{
  // A cancelled load may finish after a selection change or context loss. It must
  // never allocate a hidden texture or bind objects from the previous context.
  if(contextLost||gl.isContextLost()||generation!==textureGeneration||surface.image!==image||surfaceIndex!==index||surfaceAlpha<=0)return;
  let texture=null;try{texture=gl.createTexture();if(!texture)throw Error('Texture unavailable');gl.bindTexture(gl.TEXTURE_2D,texture);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,0);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,image);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);surface.tex=texture;surface.status='ready';}
  catch{if(texture&&!gl.isContextLost())gl.deleteTexture(texture);surface.status='error';}
  image.onload=image.onerror=null;image.removeAttribute('src');surface.image=null;surfaceTextureStatus();draw();
 };
 image.onerror=()=>{if(surface.image!==image)return;image.onload=image.onerror=null;image.removeAttribute('src');surface.image=null;surface.status='error';surfaceTextureStatus();};
 image.src=source;
 }
 const source=S.surfaces[index].image;
 if(source&&typeof source==='object')SceneAssets.load(source).then(loadImage).catch(()=>{if(!selected())return;surface.loadToken=null;surface.status='error';surfaceTextureStatus();});
 else loadImage(source);
}
function syncSurfaceTexture(){const index=surfaceAlpha>0?surfaceIndex:-1;if(requestedSurfaceIndex!==index){releaseSurfaceTexture(requestedSurfaceIndex);requestedSurfaceIndex=index;}if(index>=0)ensureSurfaceTexture(index);surfaceTextureStatus();}
// Textured meshes carry their own colours in an image: a section hung below its line, or sample
// points indexing a colour strip. Each toggles with its group, and its image is decoded only
// while that group is shown.
const texturedGroups={};
const textured=(S.textured||[]).map((td,i)=>{const v=surfaceVertices(td);const f=b64u(td.faces);const wide=v.length/3>65535;if(wide)gl.getExtension('OES_element_index_uint');
 const m={name:td.name,group:td.group||td.name,vb:positionBuffer(v),nb:buf(normals(v,f)),uvb:buf(b64f(td.uv)),ib:buf(wide?f:new Uint16Array(f),gl.ELEMENT_ARRAY_BUFFER),count:f.length,type:wide?gl.UNSIGNED_INT:gl.UNSIGNED_SHORT,tex:null,image:null,status:'idle',index:i,alpha:td.alpha==null?1:td.alpha};
 (texturedGroups[m.group]=texturedGroups[m.group]||[]).push(i);return m;});
const texturedVisible={};Object.keys(texturedGroups).forEach(g=>{texturedVisible[g]=texturedGroups[g].some(i=>S.textured[i].visible_default!==false);});
function releaseTexturedTexture(m){m.loadToken=null;if(m.image){m.image.onload=m.image.onerror=null;m.image.removeAttribute('src');m.image=null;}if(m.tex&&!contextLost)gl.deleteTexture(m.tex);m.tex=null;m.status='idle';}
function ensureTexturedTexture(m){if(m.tex||m.image||m.status==='loading'||m.status==='error'||contextLost)return;
 const record=S.textured[m.index],generation=textureGeneration,token={};m.status='loading';m.loadToken=token;
 function loadImage(source){if(m.loadToken!==token||contextLost||generation!==textureGeneration)return;if(!texturedVisible[m.group]){m.loadToken=null;m.status='idle';return;}const image=new Image();m.image=image;
  image.onload=()=>{if(contextLost||gl.isContextLost()||generation!==textureGeneration||m.image!==image)return;let texture=null;
   try{texture=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,texture);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,0);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,image);const filter=record.interpolation==='nearest'?gl.NEAREST:gl.LINEAR;gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,filter);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,filter);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);m.tex=texture;m.status='ready';}
   catch{if(texture&&!gl.isContextLost())gl.deleteTexture(texture);m.status='error';}
   image.onload=image.onerror=null;image.removeAttribute('src');m.image=null;draw();};
  image.onerror=()=>{if(m.image!==image)return;image.onload=image.onerror=null;m.image=null;m.status='error';};
  image.src=source;}
 const source=record.image;
 if(source&&typeof source==='object')SceneAssets.load(source).then(loadImage).catch(()=>{if(m.loadToken!==token)return;m.loadToken=null;m.status='error';});else loadImage(source);}
function syncTexturedTextures(){textured.forEach(m=>{if(texturedVisible[m.group])ensureTexturedTexture(m);else if(m.tex||m.image||m.status==='loading')releaseTexturedTexture(m);});}
// Ground elevation for anything drawn on the surface; without terrain or a drape, the model top.
const GZ=(TER||surfaces.length)?terrainZ:function(){return B.zmax;};
// A trace on the ground is densified to about one terrain cell, so it follows the relief
// instead of cutting through the hill between its vertices.
function densify(pts){const out=[];for(let i=0;i<pts.length;i++){const p=pts[i];
 if(i>0&&TSTEP>0){const q=pts[i-1],d=Math.hypot(p[0]-q[0],p[1]-q[1]),n=Math.min(300,Math.floor(d/TSTEP));
  for(let k=1;k<=n;k++){const t=k/(n+1);out.push([q[0]+(p[0]-q[0])*t,q[1]+(p[1]-q[1])*t]);}}
 out.push([p[0],p[1]]);}return out;}
function onGround(pts,lift){const d=densify(pts),arr=[];
 d.forEach(p=>arr.push(p[0],p[1],GZ(p[0],p[1])+lift));
 return {vb:positionBuffer(arr),count:d.length};}
const LIFT=Math.max(4,span/700);
const lines=[];(S.boundary||[]).forEach(ring=>{lines.push(onGround(ring,LIFT*0.5));});
// Delivered interpretation outlines (a digitised anomaly map, mapped bodies) sit just above the ground image.
// Outlines are ribbons, not lines: WebGL caps line width at one pixel on most platforms, and a
// one-pixel trace over a coloured drape - or under a body drawn at its true elevation - is
// hard to see. Narrow ribbons preserve the colour without obscuring nearby measurements.
const RIBBON_M=Math.max(1.5,span/1200);
function ribbon(pts,lift){const d=densify(pts),v=[],half=RIBBON_M/2;
 for(let i=1;i<d.length;i++){const a=d[i-1],b=d[i];
  const ux=b[0]-a[0],uy=b[1]-a[1],L=Math.hypot(ux,uy);if(L<1e-6)continue;
  const nx=-uy/L*half,ny=ux/L*half,az=GZ(a[0],a[1])+lift,bz=GZ(b[0],b[1])+lift;
  v.push(a[0]-nx,a[1]-ny,az, a[0]+nx,a[1]+ny,az, b[0]+nx,b[1]+ny,bz,
         a[0]-nx,a[1]-ny,az, b[0]+nx,b[1]+ny,bz, b[0]-nx,b[1]-ny,bz);}
 return v.length?{vb:positionBuffer(v),count:v.length/3,tri:true}:null;}
// One set per source - the IP lines, the walked ground, a delivered interpretation - each with
// its own toggle, because they answer different questions and a reader wants one of them at a
// time.
const overlayBufs=[],overlayVisible=[],overlayRings=[],overlayLoads=[],overlayStatus=[];
function overlayLoadStatus(oi){const label=document.getElementById('overlay-status-'+oi);if(!label)return;label.textContent=overlayStatus[oi]==='loading'?'Loading selected context…':overlayStatus[oi]==='error'?'The selected context could not be loaded or verified. Toggle it off and on to retry.':'';}
function releaseOverlay(oi){overlayLoads[oi]=null;for(let i=overlayBufs.length-1;i>=0;i--){const mesh=overlayBufs[i];if(mesh.ov!==oi)continue;if(!contextLost)gl.deleteBuffer(mesh.vb);overlayBufs.splice(i,1);}overlayRings[oi]=null;overlayStatus[oi]='idle';overlayLoadStatus(oi);if(inspector)inspector.setOverlays(overlayBufs);}
function ensureOverlay(oi){if(!overlayVisible[oi]||overlayRings[oi]||overlayLoads[oi]||overlayStatus[oi]==='error'||contextLost)return;
 const ov=S.overlays[oi],token={},generation=textureGeneration;overlayLoads[oi]=token;overlayStatus[oi]='loading';overlayLoadStatus(oi);
 const selected=()=>overlayVisible[oi]&&!contextLost&&generation===textureGeneration&&overlayLoads[oi]===token;
 function installRings(rings){if(!selected())return;const cols={};ov.classes.forEach(c=>{cols[c.key]=c.colour;});
  overlayRings[oi]=rings;rings.forEach((r,ri)=>{const o=ribbon(r.pts,LIFT*(r.lift||1));if(o){o.col=cols[r.cls]||[0.9,0.5,0.1];o.ov=oi;o.ri=ri;o.feature=r;overlayBufs.push(o);}});
  overlayLoads[oi]=null;overlayStatus[oi]='ready';overlayLoadStatus(oi);if(inspector){inspector.setOverlays(overlayBufs);draw();}
 }
 if(Array.isArray(ov.rings))installRings(ov.rings);
 else SceneAssets.load(ov.rings).then(installRings).catch(()=>{if(!selected())return;releaseOverlay(oi);overlayStatus[oi]='error';overlayLoadStatus(oi);});
}
(S.overlays||[]).forEach((ov,oi)=>{overlayVisible[oi]=ov.visible_default!==false;ensureOverlay(oi);});
// Ground reference: a grid at the median ground elevation, so depth below surface is readable.
const GEXT=(surfaces.length?surfaces[0]:null)?S.surfaces[0].extent:[B.emin,B.nmin,B.emax,B.nmax];
function niceStep(span){const raw=span/6;const p=Math.pow(10,Math.floor(Math.log10(raw)));const n=raw/p;return (n>=5?5:n>=2?2:1)*p;}
const STEP=niceStep(Math.max(GEXT[2]-GEXT[0],GEXT[3]-GEXT[1]));
const gridE=[],gridN=[];
for(let x=Math.ceil(GEXT[0]/STEP)*STEP;x<=GEXT[2];x+=STEP)gridE.push(x);
for(let y=Math.ceil(GEXT[1]/STEP)*STEP;y<=GEXT[3];y+=STEP)gridN.push(y);
// The grid follows the ground, one segment per terrain cell, so it reads as a surface.
function gridOn(drop){const arr=[];
 function seg(x0,y0,x1,y1){const d=Math.hypot(x1-x0,y1-y0);
  const n=Math.max(1,TSTEP>0?Math.min(400,Math.ceil(d/TSTEP)):1);
  let px=x0,py=y0,pz=GZ(x0,y0)-drop;
  for(let k=1;k<=n;k++){const t=k/n,x=x0+(x1-x0)*t,y=y0+(y1-y0)*t,z=GZ(x,y)-drop;
   arr.push(px,py,pz, x,y,z);px=x;py=y;pz=z;}}
 gridE.forEach(x=>seg(x,GEXT[1],x,GEXT[3]));
 gridN.forEach(y=>seg(GEXT[0],y,GEXT[2],y));
 seg(GEXT[0],GEXT[1],GEXT[2],GEXT[1]);seg(GEXT[2],GEXT[1],GEXT[2],GEXT[3]);
 seg(GEXT[2],GEXT[3],GEXT[0],GEXT[3]);seg(GEXT[0],GEXT[3],GEXT[0],GEXT[1]);
 return {vb:positionBuffer(arr),count:arr.length/3};}
const groundGrid=gridOn(0);
// Body contouring stops about this far below the ground: a flat base is that cut, not a
// geological contact, so the cut itself is drawn.
const FLOOR_M=(S.core_depth_m!=null&&isFinite(S.core_depth_m))?S.core_depth_m:0;
// The contouring floor hangs below the ground, so it follows the terrain like the ground does.
const floorGrid=FLOOR_M>0?gridOn(FLOOR_M):null;
let showFloor=true;
// One dropper per measured part: a vertical line from its shallowest point up to the ground.
const parts=[];
S.bodies.forEach((bd,bi)=>{if(bd.level_kind==='absolute')return;(bd.parts||[]).forEach(pt=>{
  if(pt.top_elevation_m==null||pt.ground_elevation_m==null)return;
  const label=`${bd.quantity||bd.name} ${bd.level_tag||''} #${pt.part}`;
  parts.push({body:bi,name:bd.name,label:label,colour:bd.colour,p:pt,
              size:(pt.strike_length_m||0)*(pt.across_strike_width_m||0)*(pt.vertical_extent_m||0)});});});
// Every part is listed, but labelling all of them buries the model; rank by size and mark the
// biggest few as the ones worth a dropper until the reader asks for the rest or picks a row.
const ranked=parts.map((p,i)=>i).sort((a,b)=>parts[b].size-parts[a].size);
const LABELLED=8;
ranked.slice(0,LABELLED).forEach(i=>{parts[i].major=true;});
const dropVerts=[];
parts.forEach(p=>{dropVerts.push(p.p.top_easting_m,p.p.top_northing_m,p.p.top_elevation_m,
                                 p.p.top_easting_m,p.p.top_northing_m,p.p.ground_elevation_m);});
const droppers=dropVerts.length?{vb:positionBuffer(dropVerts),count:dropVerts.length/3}:null;
const holes=(S.drillholes||[]).map((h,i)=>({h,z:h.z,d:h.depth_m,e1:h.e1,n1:h.n1,z1:h.z1,kind:h.kind||'historical',path:drillLogData.paths[String(i)]||null,path_basis:drillLogData.path_basis[String(i)]||null}));
function drillMesh(geometry,colour){
 let {positions:P,normals:N,indices:I}=geometry;if(!I.length)return null;
 const wide=P.length/3>65535,indexed=!wide||gl.getExtension('OES_element_index_uint');
 if(!indexed){const vertices=[],normals=[];for(const index of I){vertices.push(...P.slice(index*3,index*3+3));normals.push(...N.slice(index*3,index*3+3));}P=vertices;N=normals;}
 return {vb:positionBuffer(P),nb:buf(new Float32Array(N)),ib:indexed?buf(wide?new Uint32Array(I):new Uint16Array(I),gl.ELEMENT_ARRAY_BUFFER):null,count:indexed?I.length:P.length/3,type:wide?gl.UNSIGNED_INT:gl.UNSIGNED_SHORT,mode:gl.TRIANGLES,tri:true,colour};
}
function holeMesh(list,colour,radius=drillStyle.radius_m){
 return drillMesh(SceneDrillLogs.tubeGeometry(list.filter(o=>o.path).map(o=>o.path),radius,drillStyle.tube_sides),colour);
}
function pointMesh(point,colour){
 return drillMesh(SceneDrillLogs.pointGeometry(point,drillStyle.point_radius_m,drillStyle.sphere_theta_resolution,drillStyle.sphere_phi_resolution),colour);
}
const histMesh=holeMesh(holes.filter(o=>o.kind!=='proposed'),drillStyle.actual_color);const propMesh=holeMesh(holes.filter(o=>o.kind==='proposed'),drillStyle.planned_color);const holeBuf=(histMesh||propMesh)?true:null;let showHoles=true;
const drillLogs=SceneDrillLogs.create(drillLogData,S,holeMesh,gl,pointMesh,drillStyle);
// The PCA long axis is an unoriented geometric axis. Its bar runs both ways;
// it does not supply a measured geological strike or a directed bearing.
const strikeVerts=[];
parts.forEach(p=>{const q=p.p;const az=q.strike_azimuth_deg,len=q.strike_length_m;
 p.strikeOk=az!=null&&isFinite(az)&&len!=null&&len>0&&q.centroid_elevation_m!=null;
 const r=(p.strikeOk?len:0)/2,a=(az||0)*Math.PI/180;
 const dx=Math.sin(a)*r,dy=Math.cos(a)*r,z=q.centroid_elevation_m||0;
 strikeVerts.push(q.centroid_easting_m-dx,q.centroid_northing_m-dy,z,
                  q.centroid_easting_m+dx,q.centroid_northing_m+dy,z);});
const strikes=strikeVerts.length?{vb:positionBuffer(strikeVerts),count:strikeVerts.length/3}:null;
const ARROW_M=150;
// Magnetisation direction: one arrow per part of the vector model, from the centroid along the
// part's mean magnetisation (inclination down-positive), with a small head; induced bodies point
// along the inducing field; remanence may point along or across it.
const arrowVerts=[];parts.forEach(p=>{const q=p.p;p.arrowOk=q.mean_inclination_deg!=null&&q.mean_declination_deg!=null&&q.centroid_elevation_m!=null;if(!p.arrowOk)return;
 const inc=q.mean_inclination_deg*Math.PI/180,dec=q.mean_declination_deg*Math.PI/180;const L=ARROW_M;
 const dx=Math.cos(inc)*Math.sin(dec)*L,dy=Math.cos(inc)*Math.cos(dec)*L,dz=-Math.sin(inc)*L;const cx=q.centroid_easting_m,cy=q.centroid_northing_m,cz=q.centroid_elevation_m;
 const tx=cx+dx,ty=cy+dy,tz=cz+dz;const hx=cx+dx*0.8,hy=cy+dy*0.8,hz=cz+dz*0.8;const s=L*0.08;
 arrowVerts.push(cx,cy,cz,tx,ty,tz, tx,ty,tz,hx+s,hy,hz, tx,ty,tz,hx-s,hy,hz);});
const arrows=arrowVerts.length?{vb:positionBuffer(arrowVerts),count:arrowVerts.length/3}:null;let showArrows=false;
let selected=-1;let currentMvp=null,viewW=1,viewH=1;
function mulVec(m,v){const o=[0,0,0,0];for(let i=0;i<4;i++){let s=0;for(let j=0;j<4;j++)s+=m[j*4+i]*v[j];o[i]=s;}return o;}
function project(e,n,z){if(!currentMvp)return null;const c=mulVec(currentMvp,[e-O[0],n-O[1],(z-O[2])*vexag,1]);
 if(c[3]<=0)return null;return {x:(c[0]/c[3]*0.5+0.5)*viewW,y:(1-(c[1]/c[3]*0.5+0.5))*viewH};}
function fmt(v,d){return v==null||!isFinite(v)?'-':v.toFixed(d===undefined?0:d);}
function mat4(){return new Float32Array(16);}
function persp(fov,asp,near,far){const f=1/Math.tan(fov/2),m=mat4();m[0]=f/asp;m[5]=f;m[10]=(far+near)/(near-far);m[11]=-1;m[14]=2*far*near/(near-far);return m;}
function mul(a,b){const o=mat4();for(let i=0;i<4;i++)for(let j=0;j<4;j++){let s=0;for(let k=0;k<4;k++)s+=a[k*4+j]*b[i*4+k];o[i*4+j]=s;}return o;}
function draw(){if(contextLost||applyingRestoredState||gl.isContextLost())return;syncSurfaceTexture();syncTexturedTextures();sceneRevision++;if(inspector)inspector.changed();gl.useProgram(prog);gl.bindFramebuffer(gl.FRAMEBUFFER,null);const w=canvas.clientWidth,h=canvas.clientHeight;if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;}transparency.begin(w,h);
 // Near and far follow the camera distance, so zooming to a metre or out to orbit both
 // still render instead of clipping the model away.
 const dist=camera.distance;const near=Math.max(span*1e-10,dist*1e-3),far=Math.max(span*40,dist*20);
 const view=camera.view();const mvp=mul(persp(camera.fov,w/h,near,far),view);
 currentMvp=mvp;viewW=w;viewH=h;
 gl.uniformMatrix4fv(U.mvp,false,mvp);gl.uniformMatrix3fv(U.nm,false,new Float32Array([view[0],view[1],view[2],view[4],view[5],view[6],view[8],view[9],view[10]]));gl.uniform1f(U.vex,vexag);gl.uniform3f(U.org,0,0,0);gl.uniform1i(U.unlit,0);
 function drawMesh(m,alpha){gl.uniform1i(U.useTex,0);gl.uniform4f(U.col,m.colour[0],m.colour[1],m.colour[2],1);gl.uniform1f(U.alpha,alpha);gl.bindBuffer(gl.ARRAY_BUFFER,m.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,m.nb);gl.enableVertexAttribArray(A.n);gl.vertexAttribPointer(A.n,3,gl.FLOAT,false,0,0);gl.disableVertexAttribArray(A.uv);gl.vertexAttrib2f(A.uv,0,0);gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,m.ib);gl.drawElements(gl.TRIANGLES,m.count,m.type,0);}
 gl.uniform1i(transparencyPass,0);gl.disable(gl.BLEND);gl.depthMask(true);
 if(bodyAlpha===1)meshes.forEach((m,i)=>{if(visible[i])drawMesh(m,1);});
 transparency.blend(pass=>{
  gl.uniform1i(transparencyPass,pass);
  if(bodyAlpha<1)meshes.forEach((m,i)=>{if(visible[i])drawMesh(m,bodyAlpha);});
  geoMeshes.forEach((m,i)=>{if(geoVisible[i])drawMesh(m,0.45);});
  const surf=surfaceIndex>=0?surfaces[surfaceIndex]:null;
  if(surf&&surf.tex&&surfaceAlpha>0){gl.uniform1i(U.useTex,1);gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,surf.tex);gl.uniform1i(U.tex,0);gl.uniform1f(U.alpha,surfaceAlpha);gl.bindBuffer(gl.ARRAY_BUFFER,surf.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,surf.nb);gl.enableVertexAttribArray(A.n);gl.vertexAttribPointer(A.n,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,surf.uvb);gl.enableVertexAttribArray(A.uv);gl.vertexAttribPointer(A.uv,2,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,surf.ib);gl.drawElements(gl.TRIANGLES,surf.count,gl.UNSIGNED_SHORT,0);}
  // Sections and sample points keep the colours of their images: no shading.
  gl.uniform1i(U.unlit,1);
  textured.forEach(m=>{if(!texturedVisible[m.group]||!m.tex)return;gl.uniform1i(U.useTex,1);gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,m.tex);gl.uniform1i(U.tex,0);gl.uniform1f(U.alpha,m.alpha);gl.bindBuffer(gl.ARRAY_BUFFER,m.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,m.nb);gl.enableVertexAttribArray(A.n);gl.vertexAttribPointer(A.n,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,m.uvb);gl.enableVertexAttribArray(A.uv);gl.vertexAttribPointer(A.uv,2,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,m.ib);gl.drawElements(gl.TRIANGLES,m.count,m.type,0);});
  gl.uniform1i(U.unlit,0);gl.disableVertexAttribArray(A.uv);gl.vertexAttrib2f(A.uv,0,0);
 });
 gl.uniform1i(transparencyPass,0);gl.depthMask(true);gl.enable(gl.BLEND);gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
 gl.uniform1i(U.useTex,0);gl.uniform4f(U.col,0.95,0.2,0.2,1);gl.uniform1f(U.alpha,1.0);gl.disableVertexAttribArray(A.n);gl.vertexAttrib3f(A.n,0,0,1);lines.forEach(l=>{gl.bindBuffer(gl.ARRAY_BUFFER,l.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(gl.LINE_STRIP,0,l.count);});
 {gl.uniform1f(U.alpha,0.95);overlayBufs.forEach(l=>{if(!overlayVisible[l.ov])return;gl.uniform4f(U.col,l.col[0],l.col[1],l.col[2],1);gl.bindBuffer(gl.ARRAY_BUFFER,l.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(l.tri?gl.TRIANGLES:gl.LINE_STRIP,0,l.count);});}
 if(showGround){gl.uniform4f(U.col,0.55,0.72,0.88,1);gl.uniform1f(U.alpha,0.5);gl.bindBuffer(gl.ARRAY_BUFFER,groundGrid.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(gl.LINES,0,groundGrid.count);}
 if(floorGrid&&showFloor){gl.uniform4f(U.col,0.90,0.72,0.55,1);gl.uniform1f(U.alpha,0.35);gl.bindBuffer(gl.ARRAY_BUFFER,floorGrid.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(gl.LINES,0,floorGrid.count);}
 if(arrows&&showArrows){gl.uniform4f(U.col,0.10,0.95,1.0,1);gl.uniform1f(U.alpha,0.95);gl.bindBuffer(gl.ARRAY_BUFFER,arrows.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(gl.LINES,0,arrows.count);}
 if(droppers&&showDepths){gl.uniform4f(U.col,1.0,0.88,0.54,1);gl.uniform1f(U.alpha,0.95);gl.bindBuffer(gl.ARRAY_BUFFER,droppers.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);
  parts.forEach((p,i)=>{if(shown(p,i))gl.drawArrays(gl.LINES,i*2,2);});}
 if(strikes&&showStrikes){gl.uniform4f(U.col,0.35,0.94,0.55,1);gl.uniform1f(U.alpha,1.0);gl.bindBuffer(gl.ARRAY_BUFFER,strikes.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);
  parts.forEach((p,i)=>{if(p.strikeOk&&shown(p,i))gl.drawArrays(gl.LINES,i*2,2);});}
 if(showHoles)[histMesh,propMesh,...drillLogs.meshes].forEach(m=>{if(!m)return;gl.depthFunc(m===histMesh||m===propMesh?gl.LESS:gl.LEQUAL);gl.uniform1i(U.useTex,0);const hc=m===histMesh&&drillLogs.active?drillStyle.inactive_color:m.colour;gl.uniform4f(U.col,hc[0],hc[1],hc[2],1);gl.uniform1f(U.alpha,1.0);gl.bindBuffer(gl.ARRAY_BUFFER,m.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,m.nb);gl.enableVertexAttribArray(A.n);gl.vertexAttribPointer(A.n,3,gl.FLOAT,false,0,0);gl.disableVertexAttribArray(A.uv);gl.vertexAttrib2f(A.uv,0,0);if(m.ib){gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,m.ib);gl.drawElements(m.mode,m.count,m.type,0);}else gl.drawArrays(m.mode,0,m.count);gl.disableVertexAttribArray(A.n);gl.vertexAttrib3f(A.n,0,0,1);});
 gl.depthFunc(gl.LESS);
 document.getElementById('coords').textContent=localHole?`LOCAL metres | X ${B.emin.toFixed(0)}..${B.emax.toFixed(0)} Y ${B.nmin.toFixed(0)}..${B.nmax.toFixed(0)} Z ${B.zmin.toFixed(0)}..${B.zmax.toFixed(0)} | Relative origin, not surveyed RL | vertical x${vexag.toFixed(1)}`:`EPSG:${S.epsg}  E ${B.emin.toFixed(0)}..${B.emax.toFixed(0)}  N ${B.nmin.toFixed(0)}..${B.nmax.toFixed(0)}  Z ${B.zmin.toFixed(0)}..${B.zmax.toFixed(0)} m  | ground ${SZ.toFixed(0)} m  | vertical x${vexag.toFixed(1)}`;
 transparency.present();document.getElementById('transparency-status').textContent=transparency.supported?'':'Opaque surfaces: this device does not support blended transparency.';drawLabels();}
function drawLabels(){const host=document.getElementById('labels');const out=[];
 function put(cls,text,pos,title,key){if(!pos||pos.x<-80||pos.y<-40||pos.x>viewW+80||pos.y>viewH+40)return;
  const safe=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  out.push(`<div class="${cls}"${key?` data-inspect="${safe(key)}"`:''} style="left:${pos.x.toFixed(1)}px;top:${pos.y.toFixed(1)}px">${safe(SceneInspection.value(text)).replace(/&amp;deg;/g,'&deg;')}</div>`);}
 if(showGround){
  gridE.forEach(x=>put('tick',(localHole?'X ':'E ')+x.toFixed(0),project(x,GEXT[1],GZ(x,GEXT[1]))));
  gridN.forEach(y=>put('tick',(localHole?'Y ':'N ')+y.toFixed(0),project(GEXT[0],y,GZ(GEXT[0],y))));
  const mx=(GEXT[0]+GEXT[2])/2;
  put('ground',localHole?'Relative origin plane — not observed ground':TER?`ground surface (${TER.min.toFixed(0)}-${TER.max.toFixed(0)} m)`:`ground ${SZ.toFixed(0)} m`,
   project(mx,GEXT[3],GZ(mx,GEXT[3])));}
 if(floorGrid&&showFloor){const mx=(GEXT[0]+GEXT[2])/2;
  put('floor',`contouring stops ${FLOOR_M.toFixed(0)} m below ground`,
   project(mx,GEXT[3],GZ(mx,GEXT[3])-FLOOR_M),'Bodies are contoured inside the configured display footprint and depth. A part whose base is flat here was cut by this floor, not by geology.');}
 if(showDepths)parts.forEach((p,i)=>{if(!shown(p,i))return;
  const mid=(p.p.top_elevation_m+p.p.ground_elevation_m)/2;
  put('depth',`${fmt(p.p.depth_to_top_m)} m`,project(p.p.top_easting_m,p.p.top_northing_m,mid),null,`part:${i}`);});
 if(showStrikes)parts.forEach((p,i)=>{if(!p.strikeOk||!shown(p,i))return;const q=p.p;
  const a=q.strike_azimuth_deg*Math.PI/180,r=q.strike_length_m/2;
  put('strike',`${fmt(q.strike_azimuth_deg)}&deg;`,
      project(q.centroid_easting_m+Math.sin(a)*r,q.centroid_northing_m+Math.cos(a)*r,q.centroid_elevation_m));});
 if(showHoles)holes.forEach((o,i)=>{if(o.path)put(o.kind==='proposed'?'hole proposed':'hole',o.h.label||o.h.id,project(o.h.e,o.h.n,o.z+6),o.h.title,`hole:${i}`);});
 // An outline that carries a label (an IP line) is named on the ground at its midpoint.
 (S.overlays||[]).forEach((ov,oi)=>{if(!overlayVisible[oi])return;(overlayRings[oi]||[]).forEach((r,ri)=>{if(!r.label)return;const m=r.pts[Math.floor(r.pts.length/2)];put('line',r.label,project(m[0],m[1],GZ(m[0],m[1])+LIFT),r.title,`overlay:${oi}:${ri}`);});});
 host.innerHTML=out.join('');}
SceneCamera.install(camera,canvas,document.getElementById('labels'),draw);
// Which proposed hole tests which part, so a surface and a row can say so.
const targets=holes.filter(o=>o.kind==='proposed'&&o.h.body);
const targetsByBody={};const targetsByPart={};
targets.forEach(o=>{(targetsByBody[o.h.body]=targetsByBody[o.h.body]||[]).push(o.h.id);
 targetsByPart[o.h.body+'#'+o.h.part]=o.h.id;});
function vol(v){return v==null||!isFinite(v)?'-':Math.round(v).toLocaleString('en-US');}
// A base within one base cell of the extraction floor was cut by it rather than by geology.
function onFloor(v){return FLOOR_M>0&&v!=null&&isFinite(v)&&v>=FLOOR_M-30;}
function escapeHTML(value){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
const hud=document.getElementById('hud');let html=`<h1>${escapeHTML(S.project)}</h1><div>${escapeHTML(S.status)}</div><div class="grpnote">Drag: rotate · Shift-drag: pan · Wheel: zoom<br>R: reset · H: panels · Click: inspect</div>`;
let qualifications=`<div class="grpnote">${localHole?'Illustrative local hole log':escapeHTML(S.title||((ipOnly?'DC/IP':'Magnetic')+' inversion bodies'))} · Run ${escapeHTML(S.run_id)}</div><div class="grpnote">Left-drag: rotate | Right-drag / Shift-drag / middle-drag: pan | Wheel: zoom | R: reset view | H: panels</div><div class="grpnote">Click a feature for details in the right sidebar. Esc returns to the overview.</div>`;
for(const note of S.scene_notes||[])qualifications+=`<div class="grpnote" data-scene-note>${escapeHTML(note)}</div>`;
if(S.bodies.some(body=>body.planning_excluded))html+='<div id="scene-status-cue" class="grpnote">Diagnostic models excluded from planning</div>';
if(localHole){html+='<div class="grpnote"><b>LOCAL metres · no geospatial alignment</b></div>';qualifications+=`<div class="grpnote"><b>LOCAL metres; no licence or model alignment.</b> ${escapeHTML(S.coordinate_basis)}<br>Point pXRF observations are not interval grades; logged lengths are not true widths. Path and display extent are assumptions or recorded log coverage, not an end-of-hole declaration.</div>`;}
if(drillLogData.unlocated_hole_indices.length)html+=`<div class="grpnote">No display trajectory: collar or trajectory coordinates are incomplete. Inspect source records: ${drillLogData.unlocated_hole_indices.map(i=>`<button type="button" data-inspect="hole:${i}">${escapeHTML(S.drillholes[i].id)}</button>`).join(' ')}</div>`;
html+=`<div class="row"><label>Vertical exaggeration <input id="vex" type="range" min="1" max="4" step="0.1" value="1"></label></div>`;
html+=`<div class="row"><label>Image opacity <input id="alp" type="range" min="0" max="1" step="0.05" value="0.6"></label></div>`;
html+=`<div class="row"><label>Body opacity <input id="body-alpha" type="range" min="0.05" max="1" step="0.05" value="${bodyAlpha}"></label></div>`;
qualifications+='<div class="grpnote">Shells show alternative thresholds of each model. Flat caps can mark the terrain or model limits.</div>';
html+='<div id="transparency-status" class="grpnote" role="status"></div>';
function drapeOptions(){let out='',current='';S.surfaces.forEach((sd,i)=>{const g=sd.group||'';if(g!==current){if(current)out+='</optgroup>';if(g)out+=`<optgroup label="${escapeHTML(g)}">`;current=g;}out+=`<option value="${i}">${escapeHTML(sd.name)}</option>`;});if(current)out+='</optgroup>';return out;}
if(S.surfaces&&S.surfaces.length){html+=`<div class="row"><label>Draped image <select id="drape">${drapeOptions()}<option value="-1">None</option></select></label></div><div id="surface-status" class="grpnote" role="status"></div>`;
 if(TER&&TER.display_fallback){const unsupported=TER.display_fallback.filter(Boolean).length,filled=(TER.derived_interpolated||[]).filter(Boolean).length;qualifications+=`<div class="grpnote">Terrain support: ${TER.observed_valid.filter(Boolean).length}/${TER.nx*TER.ny} cells within source coverage; ${filled} nearest-value display fills; ${unsupported} unsupported cells omitted. Display terrain is not planning evidence.</div>`;}
 html+=`<div id="surface-legend" class="grpnote"></div><div class="grpnote">${TER?`Terrain: ${TER.min.toFixed(0)}–${TER.max.toFixed(0)} m elevation`:`Surface elevation: ${SZ.toFixed(0)} m`}</div>`;}
// Bodies grouped by the flight block they were inverted from. Colour carries the quantity and
// the threshold and repeats in every block by design, so the block heading is what tells two
// identical-looking surfaces apart.
const blockInfo={};(S.blocks||[]).forEach(b=>{blockInfo[b.scope]=b;});
const byScope={};S.bodies.forEach((bd,i)=>{const k=bd.scope||'';(byScope[k]=byScope[k]||[]).push(i);});
if(S.bodies.length)html+=`<details id="model-layer-controls"><summary>Model layers (${S.bodies.length})</summary>`;
Object.keys(byScope).forEach(scope=>{const info=blockInfo[scope];
 if(info){html+=`<div class="grp">${escapeHTML(info.title)}</div>`;qualifications+=`<div class="grpnote"><b>${escapeHTML(info.title)}</b><br>${escapeHTML(info.facts)}</div>`;}
 else if(scope){html+=`<div class="grp">${escapeHTML(scope.replace(/_/g,' '))}</div>`;}
 byScope[scope].forEach(i=>{const bd=S.bodies[i];const c=bd.colour.map(v=>Math.round(v*255));
  const tested=targetsByBody[bd.stem||''];
  html+=`<label><input type="checkbox" data-i="${i}" ${visible[i]?'checked':''}><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${escapeHTML(bd.name)}${bd.depth_to_top_m!=null&&isFinite(bd.depth_to_top_m)?` · top ${bd.depth_to_top_m.toFixed(0)} m below ground`:''}${bd.doi_constrained_fraction!=null&&isFinite(bd.doi_constrained_fraction)?` · within ${bd.doi_basis==='sensitivity'?'sensitivity ':''}DOI ${(100*bd.doi_constrained_fraction).toFixed(0)}%`:''}${tested?` · ${escapeHTML(tested.join(', '))}`:''}${bd.planning_excluded?'<strong style="display:block;color:#efba78">Excluded from planning — diagnostic model</strong>':''}</label>`;});});
if(S.bodies.length)html+='</details>';
(S.blocks||[]).filter(b=>!byScope[b.scope]).forEach(b=>{qualifications+=`<div class="grpnote"><b>${escapeHTML(b.title)}</b><br>${escapeHTML(b.facts)} ${escapeHTML(b.note||'Too few lines to invert on their own, so this block has no bodies.')}</div>`;});
if(targets.length){qualifications+=`<div class="grp">Where this survey says to test (${targets.length})</div>`;
 targets.forEach(o=>{const idx=parts.findIndex(p=>(S.bodies[p.body].stem||'')===o.h.body&&p.p.part===o.h.part);
  const q=idx>=0?parts[idx].p:null;
  qualifications+=`<div class="grpnote"><b>${escapeHTML(o.h.id)}</b>${o.h.depth_m?` ${fmt(o.h.depth_m)} m planned`:''}${q?`, into ${escapeHTML(parts[idx].label)}: top ${fmt(q.depth_to_top_m)} m below ground, ${vol(q.volume_m3)} m3`:''}.</div>`;});}
// A group's limits are stated only where its members share one stretch; a line or population on
// its own stretch says so instead of quoting the first member's numbers for all.
function legendHTML(members){const legends=members.map(i=>S.textured[i].legend||{}),legend=legends[0];if(!legend)return '';const colours=(legend.colours||[]).filter(c=>/^#[0-9a-f]{6}$/i.test(c));let out='';
 if(colours.length>1)out+=`<div style="height:10px;margin:4px 0 2px;background:linear-gradient(to right,${colours.join(',')})"></div>`;
 const shared=legends.every(l=>l.minimum===legend.minimum&&l.maximum===legend.maximum);
 out+=`<div>${shared&&legend.minimum!=null?`${Number(legend.minimum).toLocaleString('en',{maximumFractionDigits:3})} to ${Number(legend.maximum).toLocaleString('en',{maximumFractionDigits:3})} ${escapeHTML(legend.units||'')} · `:`low to high, each on its own stretch · `}${escapeHTML(legend.normalization||'linear')} · ${escapeHTML(legend.palette||'')}</div>`;
 if(legend.note)out+=`<div>${escapeHTML(legend.note)}</div>`;return out;}
const groupNames=Object.keys(texturedGroups);
if(groupNames.length){html+=`<details id="textured-layer-controls" open><summary>Sections and samples (${textured.length})</summary>`;
 groupNames.forEach(g=>{html+=`<div class="row"><label><input type="checkbox" data-tx="${escapeHTML(g)}" ${texturedVisible[g]?'checked':''}> ${escapeHTML(g)} (${texturedGroups[g].length})</label></div><div class="grpnote">${legendHTML(texturedGroups[g])}</div>`;});
 html+='</details>';}
html+=`<div class="row"><label><input id="grd" type="checkbox" checked> ${localHole?'Relative origin grid (not ground)':'Ground grid and coordinates'}</label></div>`;
if(floorGrid){html+=`<div class="row"><label><input id="flr" type="checkbox" checked> Model floor: ${FLOOR_M.toFixed(0)} m below ground</label></div>`;}
if(S.overlays&&S.overlays.length){html+=`<details id="mapped-layer-controls"><summary>Mapped layers (${S.overlays.length})</summary>`;
 S.overlays.forEach((ov,oi)=>{
  html+=`<div class="row"><label><input type="checkbox" data-ov="${oi}" ${overlayVisible[oi]?'checked':''}> ${escapeHTML(ov.name||ov.title)}</label></div>`;
  html+=`<div id="overlay-status-${oi}" class="grpnote" role="status"></div>`;

  ov.classes.forEach(c=>{const k=c.colour.map(v=>Math.round(v*255));html+=`<div class="row" style="font-size:11px;padding-left:16px"><span class="sw" style="background:rgb(${k[0]},${k[1]},${k[2]})"></span>${escapeHTML(c.label)} (${escapeHTML(c.count)})</div>`;});});html+='</details>';}
html+=`<div class="row"><label><input id="dep" type="checkbox" checked> Depth-to-top droppers</label></div>`;
if(holeBuf){const nh=holes.filter(o=>o.kind!=='proposed').length,np=holes.filter(o=>o.kind==='proposed').length;html+=`<div class="row"><label><input id="hol" type="checkbox" checked> Drill holes: ${nh} recorded${np?` / ${np} proposed`:''}</label></div>`;}
if(geoMeshes.length){html+=`<details><summary>Geology layers (${geoMeshes.length})</summary>`;geoMeshes.forEach((m,i)=>{const c=m.colour.map(v=>Math.round(v*255));html+=`<label><input type="checkbox" data-g="${i}" ${geoVisible[i]?'checked':''}><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${escapeHTML(m.name)}</label>`;});html+='</details>';qualifications+='<div class="grpnote">Geological model unit surfaces (GemPy, translucent).</div>';}
html+=`<div class="row"><label><input id="stk" type="checkbox" checked> Geometric axes</label></div>`;
qualifications+='<div class="grpnote">Geometric long-axis bars and bearing describe the extracted surface, not a measured geological strike.</div>';
if(arrows){html+=`<div class="row"><label><input id="arw" type="checkbox"><span class="sw" style="background:rgb(26,242,255)"></span> MVI directions</label></div>`;qualifications+=`<div class="grpnote">Magnetisation direction (MVI): a ${ARROW_M} m cyan arrow from each part centroid along the part's mean magnetisation; a body magnetised by induction alone points along the Earth's field, remanent magnetisation may point along or across that field.</div>`;}
html+=`<div class="row"><label><input id="all" type="checkbox"> Label all parts</label></div>`;
qualifications+=`<div class="grpnote">By default, labels show the largest ${LABELLED} parts. Label every part to inspect the remaining extracted components.</div>`;
html+=`<details id="scene-qualifications"><summary>Qualifications and notes${S.scene_notes?.length?` (${S.scene_notes.length})`:''}</summary>${qualifications}</details>`;
hud.innerHTML=html;
const drillControl=document.createElement('div');hud.querySelector('h1').insertAdjacentElement('afterend',drillControl);drillLogs.controls(drillControl,()=>{if(inspector)inspector.setIntervals(drillLogs.picks);draw();});
document.getElementById('vex').addEventListener('input',e=>{vexag=parseFloat(e.target.value);draw();});document.getElementById('alp').addEventListener('input',e=>{surfaceAlpha=parseFloat(e.target.value);draw();});
document.getElementById('body-alpha').addEventListener('input',e=>{bodyAlpha=parseFloat(e.target.value);draw();});
function updateSurfaceLegend(){
 const panel=document.getElementById('surface-legend');if(!panel)return;panel.replaceChildren();
 const legend=S.surfaces?.[surfaceIndex]?.legend;if(!legend)return;
 if(legend.kind==='classes'){(legend.classes||[]).forEach(c=>{if(!/^#[0-9a-f]{6}$/i.test(c.colour||''))return;const row=document.createElement('div'),swatch=document.createElement('span');swatch.className='sw';swatch.style.background=c.colour;swatch.style.opacity=String(c.opacity??1);row.append(swatch,document.createTextNode(c.label||''));panel.append(row);});
  if(legend.version){const policy=document.createElement('div');policy.textContent=`Classes (colour standard ${legend.version})`;panel.append(policy);}
  if(legend.note){const note=document.createElement('div');note.textContent=legend.note;panel.append(note);}return;}
 const colours=(legend.colours||[]).filter(c=>/^#[0-9a-f]{6}$/i.test(c));
 if(colours.length>1){const bar=document.createElement('div');bar.style.cssText='height:12px;margin:6px 0 2px;background:linear-gradient(to right,'+colours.join(',')+')';panel.append(bar);}
 const values=document.createElement('div');values.textContent=legend.kind==='rgb'?`RGB source bands ${legend.bands.join(', ')} | separate display stretches`: `${Number(legend.minimum).toLocaleString('en',{maximumFractionDigits:2})} to ${Number(legend.maximum).toLocaleString('en',{maximumFractionDigits:2})} ${legend.units||legend.unit||''} | ${legend.normalization||'linear'} scale${legend.center===0?' | centre 0':''}`;panel.append(values);
 if(legend.palette){const policy=document.createElement('div');policy.textContent=`Palette: ${legend.palette}${legend.version?' (colour standard '+legend.version+')':''}`;panel.append(policy);}
 const surface=S.surfaces[surfaceIndex];if(legend.note||surface.scientific_metadata||surface.qualification||surface.dataset_manifest){const details=document.createElement('details'),summary=document.createElement('summary');summary.textContent='Source, bands and qualification';details.append(summary);if(legend.note){const note=document.createElement('div');note.textContent=legend.note;details.append(note);}if(surface.scientific_metadata||surface.qualification||surface.dataset_manifest){const record=document.createElement('pre');record.style.cssText='white-space:pre-wrap;overflow-wrap:anywhere;font-size:10px';record.textContent=JSON.stringify({role:surface.role||'unrecorded',qualification:surface.qualification,dataset_manifest:surface.dataset_manifest,scientific_metadata:surface.scientific_metadata},null,2);details.append(record);}panel.append(details);}
}
const drape=document.getElementById('drape');if(drape){drape.value=String(surfaceIndex);drape.addEventListener('change',e=>{const index=parseInt(e.target.value,10);if(index===surfaceIndex&&surfaces[index]?.status==='error')releaseSurfaceTexture(index);surfaceIndex=index;updateSurfaceLegend();draw();});updateSurfaceLegend();}
document.getElementById('grd').addEventListener('change',e=>{showGround=e.target.checked;draw();});
const flr=document.getElementById('flr');if(flr){flr.addEventListener('change',e=>{showFloor=e.target.checked;draw();});}
document.querySelectorAll('input[data-ov]').forEach(cb=>cb.addEventListener('change',e=>{const oi=+e.target.dataset.ov;overlayVisible[oi]=e.target.checked;if(overlayVisible[oi])ensureOverlay(oi);else releaseOverlay(oi);draw();}));
document.getElementById('dep').addEventListener('change',e=>{showDepths=e.target.checked;draw();});
const hol=document.getElementById('hol');if(hol){hol.addEventListener('change',e=>{showHoles=e.target.checked;draw();});}

document.querySelectorAll('input[data-g]').forEach(cb=>cb.addEventListener('change',e=>{geoVisible[parseInt(e.target.dataset.g,10)]=e.target.checked;draw();}));
document.querySelectorAll('input[data-tx]').forEach(cb=>cb.addEventListener('change',e=>{texturedVisible[e.target.dataset.tx]=e.target.checked;draw();}));
document.getElementById('stk').addEventListener('change',e=>{showStrikes=e.target.checked;draw();});
const arw=document.getElementById('arw');if(arw){arw.addEventListener('change',e=>{showArrows=e.target.checked;draw();});}
document.getElementById('all').addEventListener('change',e=>{labelAll=e.target.checked;draw();});
const panel=document.getElementById('panel');
if(parts.length){
 const rows=parts.map((p,i)=>{const c=p.colour.map(v=>Math.round(v*255));const q=p.p;
  const test=targetsByPart[(S.bodies[p.body].stem||'')+'#'+q.part]||'';
  return `<tr data-i="${i}"${test?' class="tgt"':''}><td class="l"><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${escapeHTML(p.label)}</td><td>${escapeHTML(test||'-')}</td>`
   +`<td>${vol(q.volume_m3)}${q.closed?'':'*'}</td><td>${fmt(q.strike_length_m)}</td><td>${fmt(q.across_strike_width_m)}</td><td>${fmt(q.vertical_extent_m)}</td>`
   +`<td>${fmt(q.depth_to_top_m)}</td><td>${fmt(q.depth_to_base_m)}${onFloor(q.depth_to_base_m)?' cut':''}</td><td>${q.strike_azimuth_deg==null?'-':fmt(q.strike_azimuth_deg)}</td><td>${fmt(q.elongation,1)}</td>`
   +`<td>${q.mean_inclination_deg==null?'-':fmt(q.mean_inclination_deg)+'/'+fmt(q.mean_declination_deg)}</td><td>${q.transverse_ratio==null?'-':fmt(q.transverse_ratio,2)}</td>`
   +`<td>${fmt(q.centroid_easting_m)}</td><td>${fmt(q.centroid_northing_m)}</td></tr>`;}).join('');
 panel.innerHTML=`<h2>Model bodies (${parts.length} parts) — click for details</h2>`
  +`<table><thead><tr><th class="l">Body / part</th><th>Test hole</th><th>Volume m3</th><th>Length m</th><th>Width m</th><th>Height m</th><th>Top m below ground</th><th>Base m below ground</th><th>Geometric axis deg</th><th>L:W</th><th>Mag dir</th><th>Transverse ratio</th><th>Easting</th><th>Northing</th></tr></thead><tbody>${rows}</tbody></table>`;
 if(ipOnly)panel.querySelectorAll('tr').forEach(tr=>{[11,10].forEach(i=>tr.children[i].remove());});
 panel.querySelectorAll('tbody tr').forEach(tr=>tr.addEventListener('click',()=>{
  const i=parseInt(tr.dataset.i,10);selected=selected===i?-1:i;
  panel.querySelectorAll('tbody tr').forEach(o=>o.classList.remove('sel'));
  if(selected>=0)tr.classList.add('sel');draw();if(inspector)inspector.inspect(`part:${i}`);}));
}else{panel.hidden=true;}
// One button clears both panels out of the way, for a screenshot or a closer look at the model.
const hasPanel=true;let panelsOn=true;const toggle=document.getElementById('toggle');
function applyPanels(){hud.hidden=!panelsOn;panel.hidden=!(panelsOn&&hasPanel);
 toggle.textContent=panelsOn?'Hide panels':'Show panels';}
toggle.addEventListener('click',()=>{panelsOn=!panelsOn;applyPanels();});
window.addEventListener('keydown',e=>{if(e.key==='h'||e.key==='H'){panelsOn=!panelsOn;applyPanels();}
 // Unlimited zoom makes it easy to end up nowhere; R comes back to the opening view.
 if(e.key==='r'||e.key==='R'){camera.reset();draw();}});
applyPanels();
hud.querySelectorAll('input[data-i]').forEach(cb=>cb.addEventListener('change',e=>{visible[+e.target.dataset.i]=e.target.checked;draw();}));
inspector=SceneInspection.install({canvas,gl,scene:S,meshes,geoMeshes,holes,holeMesh,overlayBufs,parts,intervals:drillLogs.picks,state:()=>({mvp:currentMvp,vexag,revision:sceneRevision,gpuLocal:true,visible,geoVisible,showHoles,overlayVisible}),sidebar:panel,onOpen:()=>{panelsOn=true;applyPanels();}});
if(restoredState){
 applyingRestoredState=true;
 for(const item of restoredState.controls||[]){const control=document.querySelector(item.selector);if(!control)continue;if(control.type==='checkbox')control.checked=!!item.checked;else control.value=item.value;control.dispatchEvent(new Event(control.type==='range'?'input':'change'));}
 if(Number.isInteger(restoredState.selected)&&restoredState.selected>=0&&restoredState.selected<parts.length){selected=restoredState.selected;panel.querySelector(`tbody tr[data-i="${selected}"]`)?.classList.add('sel');}
 panelsOn=restoredState.panelsOn!==false;applyPanels();
 applyingRestoredState=false;
}
canvas.addEventListener('webglcontextlost',event=>{event.preventDefault();contextLost=true;textureGeneration++;surfaces.forEach((_,index)=>releaseSurfaceTexture(index));(S.overlays||[]).forEach((_,index)=>releaseOverlay(index));requestedSurfaceIndex=-1;const warning=document.getElementById('warn');warning.hidden=false;warning.textContent='The graphics context was lost. The view will recover when the device is available.';});
canvas.addEventListener('webglcontextrestored',()=>{
 // Shaders, picking targets and mesh buffers are invalid too. A fresh document
 // rebuilds all GPU objects and event handlers from the unchanged shared payload.
 const controls=Array.from(hud.querySelectorAll('input,select')).map(control=>({selector:control.id?'#'+control.id:['i','g','ov','tx'].filter(key=>control.dataset[key]!=null).map(key=>`input[data-${key}="${control.dataset[key]}"]`)[0],value:control.value,checked:control.checked})).filter(item=>item.selector);
 controls.sort((a,b)=>(b.selector==='#drape')-(a.selector==='#drape'));
 try{sessionStorage.setItem(restoreKey,JSON.stringify({run_id:S.run_id,project:S.project,controls,cameraActions,selected,panelsOn}));}catch{}
 window.location.reload();
});
window.addEventListener('resize',draw);draw();
})();
</script></body></html>
"""
