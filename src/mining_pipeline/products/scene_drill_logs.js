"use strict";

const SceneDrillLogs = (() => {
    const grey = [0.48,0.51,0.55], conflict = [0.95,0.65,0.95], qualified = [0.7,0.7,0.48];
    const anchors = [[0.19,0.07,0.23],[0.16,0.47,0.98],[0.13,0.89,0.63],[0.77,0.9,0.17],[0.99,0.49,0.11],[0.48,0.02,0.01]];
    const css = c => `rgb(${c.map(v=>Math.round(v*255)).join(',')})`;
    const number = v => Number(v).toLocaleString('en-US',{maximumSignificantDigits:5});
    function ramp(t) {
        const x=Math.max(0,Math.min(1,t))*(anchors.length-1), i=Math.min(anchors.length-2,Math.floor(x)), f=x-i;
        return anchors[i].map((v,k)=>v*(1-f)+anchors[i+1][k]*f);
    }
    function category(value) {
        let hash=2166136261;for(const c of value)hash=Math.imul(hash^c.codePointAt(0),16777619)>>>0;
        const hue=(hash%360)/60, x=0.7*(1-Math.abs(hue%2-1));
        return [[0.7,x,0],[x,0.7,0],[0,0.7,x],[0,x,0.7],[x,0,0.7],[0.7,0,x]][Math.floor(hue)].map(v=>v+0.18);
    }
    function colour(channel, span) {
        if(span.status==='conflict')return conflict;
        if(span.status==='qualified')return qualified;
        if(span.status!=='value')return grey;
        if(channel.type==='categorical')return category(span.value);
        const range=channel.maximum-channel.minimum;
        const fraction=range?(span.value-channel.minimum)/range:0.5;
        return ramp(Math.round(fraction*63)/63);
    }
    function pieces(span, hole) {
        return span.points.slice(1).map((point,i)=>({h:{...hole,e:span.points[i][0],n:span.points[i][1]},z:span.points[i][2],e1:point[0],n1:point[1],z1:point[2]}));
    }
    function details(hole, channel, span) {
        const status={conflict:'Overlapping results',qualified:'Qualified result',missing:'No recorded value'};
        const rows=[['Depth along hole',`${number(span.from_m)}–${number(span.to_m)} m`],
            [channel.label,span.status==='value'?`${span.value}${channel.unit?' '+channel.unit:''}`:status[span.status]],
            ['Trajectory',hole.path_basis||''],['Collar elevation',hole.elevation_basis||'']];
        const records=span.records.map(r=>({...r,depth:`${number(r.from_m)}–${number(r.to_m)} m`,result:`${r.qualifier||(r.value??'Unknown')}${channel.unit?' '+channel.unit:''}`}));
        return {title:hole.id,subtitle:channel.label,rows,links:span.records.filter(r=>r.photo).map(r=>({label:'Core photograph',url:r.photo})),sections:[{title:'Source intervals',open:true,table:{columns:[['sample_id','Sample'],['depth','Depth'],['result','Result'],['method','Method'],['source','Source'],['notes','Notes']],records}}]};
    }
    function create(data, scene, holeMesh, gl) {
        let active=data.channels.find(c=>c.key===scene.drill_log_channel&&data.tracks.some(t=>t.channel===c.key))?.key || data.channels.find(c=>c.label==='Cu (copper)'&&data.tracks.some(t=>t.channel===c.key))?.key || data.channels.find(c=>data.tracks.some(t=>t.channel===c.key))?.key || '', meshes=[], picks=[];
        const dispose=mesh=>{if(mesh)for(const k of ['vb','nb','ib'])if(mesh[k])gl.deleteBuffer(mesh[k]);};
        function select(key) {
            meshes.forEach(dispose);picks.forEach(p=>dispose(p.mesh));meshes=[];picks=[];active=key;
            const channel=data.channels.find(c=>c.key===key);if(!channel)return;
            const groups=new Map();
            for(const track of data.tracks.filter(t=>t.channel===key))for(const span of track.spans){
                const hole=scene.drillholes[track.hole_index], c=colour(channel,span), segments=pieces(span,hole), k=c.join(',');
                if(!groups.has(k))groups.set(k,{colour:c,segments:[]});
                groups.get(k).segments.push(...segments);
                picks.push({key:`interval:${picks.length}`,mesh:holeMesh(segments,c),details:()=>details(hole,channel,span)});
            }
            // Bound each index buffer below WebGL 1's 16-bit vertex limit.
            for(const group of groups.values())for(let i=0;i<group.segments.length;i+=2000)meshes.push(holeMesh(group.segments.slice(i,i+2000),group.colour));
        }
        select(active);
        function controls(parent, changed) {
            for(const item of scene.drill_documents||[]){
                const url=SceneInspection.safeLink(item.url);if(!url)continue;
                const link=document.createElement('a');link.href=url;link.target='_blank';link.rel='noopener';link.style.cssText='color:#78c7ed;display:block;margin:8px 0';link.textContent=item.label;parent.append(link);
            }
            for(const item of scene.core_collections||[]){
                const url=SceneInspection.safeLink(item.url);if(!url)continue;
                const link=document.createElement('a');link.href=url;link.target='_blank';link.rel='noopener';link.style.cssText='color:#78c7ed;display:block;margin:8px 0';link.textContent=`${item.hole_id} · ${item.photos} core photographs`;parent.append(link);
                const note=document.createElement('div');note.style.fontSize='11px';note.textContent=item.depth_referenced_rows?`${item.depth_referenced_rows} depth-referenced rows`:'Depth registration pending';parent.append(note);
            }
            if(!data.channels.length)return;
            const label=document.createElement('label');label.textContent='Drillhole colour log';
            const selector=document.createElement('select');selector.id='drill-log-channel';selector.style.cssText='width:100%;background:#1c2630;color:inherit;padding:5px';
            for(const c of [{key:'',label:'Hole status'},...data.channels]){const option=document.createElement('option');option.value=c.key;option.textContent=SceneInspection.translate(c.label)+(c.unit?' ('+c.unit+')':'');selector.append(option);}
            selector.value=active;label.append(selector);parent.append(label);
            const legend=document.createElement('div');legend.id='drill-log-legend';legend.style.cssText='font-size:11px;margin:6px 0;line-height:1.4';parent.append(legend);
            const swatch=(c,text,container=legend)=>{const row=document.createElement('div'), sw=document.createElement('span');sw.className='sw';sw.style.background=css(c);row.append(sw,document.createTextNode(SceneInspection.translate(text)));container.append(row);};
            function update(){
                legend.replaceChildren();const c=data.channels.find(c=>c.key===active);
                if(c?.type==='numeric'&&c.minimum!=null){const bar=document.createElement('div');bar.style.cssText='height:12px;background:linear-gradient(to right,'+anchors.map(css).join(',')+')';legend.append(bar);const range=document.createElement('div');range.textContent=`${number(c.minimum)} to ${number(c.maximum)} ${c.unit} · linear scale`;legend.append(range);}
                if(c?.type==='categorical'){
                    const box=document.createElement('details'), summary=document.createElement('summary');summary.textContent=`${c.categories.length} recorded descriptions / categories`;box.append(summary);
                    const list=document.createElement('div');list.style.cssText='max-height:220px;overflow:auto';box.append(list);
                    c.categories.forEach(v=>swatch(category(v),v,list));legend.append(box);
                }
                swatch(c?grey:[0.96,0.55,0.95],c?'No value recorded / gap':'Historical / current hole');swatch([0.95,0.25,0.2],'Planned hole');
                if(c&&data.tracks.some(t=>t.channel===active&&t.spans.some(s=>s.status==='conflict')))swatch(conflict,'Overlapping results — click for records');
                if(c&&data.tracks.some(t=>t.channel===active&&t.spans.some(s=>s.status==='qualified')))swatch(qualified,'Qualified result — click for qualifier');
            }
            selector.addEventListener('change',()=>{select(selector.value);update();changed();});update();
        }
        return {get active(){return active},get meshes(){return meshes},get picks(){return picks},controls};
    }
    return {create,colour,details,pieces};
})();
