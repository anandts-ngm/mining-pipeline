/* Camera coordinates are relative to the scene origin, in displayed metres. */
const SceneCamera = (() => {
    const FOV = 0.7;
    function create(span) {
        if (!Number.isFinite(span) || span <= 0) throw Error('Camera span must be positive');
        let yaw, pitch, target, distance;
        function reset() {
            yaw=0.6;pitch=0.9;target=[0,0,0];distance=span*1.6;
        }
        function rotate(dx, dy) {
            if (!Number.isFinite(dx) || !Number.isFinite(dy)) return;
            yaw+=dx*0.01;
            pitch=Math.max(-1.5707,Math.min(1.5707,pitch+dy*0.01));
        }
        function view() {
            const c=Math.cos(yaw),s=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch);
            return [
                c,cp*s,-sp*s,0,-s,cp*c,-sp*c,0,0,sp,cp,0,
                -(c*target[0]-s*target[1])||0,
                -(cp*s*target[0]+cp*c*target[1]+sp*target[2])||0,
                sp*s*target[0]+sp*c*target[1]-cp*target[2]-distance,1
            ];
        }
        function pan(dx, dy) {
            if (!Number.isFinite(dx) || !Number.isFinite(dy)) return;
            const m=view(), x=dx*distance*0.0015, y=-dy*distance*0.0015;
            // Panning moves the world-space orbit pivot, so close-up rotation keeps
            // the inspected location centred instead of swinging about the licence origin.
            target=target.map((value,i)=>value-m[i*4]*x-m[i*4+1]*y);
        }
        function zoom(delta, mode=0, height=1) {
            const pixels = delta*(mode===1?16:mode===2?height:1);
            if (!Number.isFinite(pixels)) return;
            distance = Math.max(span*1e-4,Math.min(span*1e4,distance*Math.exp(Math.max(-20,Math.min(20,pixels*0.001)))));
        }
        // A preset turns the camera about the point it looks at: yaw 0 looks north, pi/2 east;
        // pitch 0 looks straight down, pi/2 level.
        function orient(nextYaw, nextPitch) {
            if (!Number.isFinite(nextYaw) || !Number.isFinite(nextPitch)) return;
            yaw=nextYaw;pitch=Math.max(-1.5707,Math.min(1.5707,nextPitch));
        }
        // Look at a point (scene-relative, displayed metres) from far enough to see ``extent``.
        function frame(point, extent) {
            if (!point.every(Number.isFinite) || !Number.isFinite(extent) || extent <= 0) return;
            target=point.slice();distance=extent*1.6;
        }
        reset();
        return {view, rotate, pan, zoom, reset, orient, frame, get distance() { return distance; },
            get yaw() { return yaw; }, get pitch() { return pitch; }, get target() { return target.slice(); }, fov: FOV};
    }
    function install(camera, canvas, labels, draw) {
        let drag = null;
        function stop(event) {
            if (event?.pointerId !== undefined && drag && event.pointerId !== drag.id) return;
            const id = drag?.id;
            drag = null;
            if (id !== undefined && canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id);
        }
        function start(event) {
            if (event.button > 2 || drag) return;
            drag = {id:event.pointerId,x:event.clientX,y:event.clientY,startX:event.clientX,startY:event.clientY,button:event.button,moved:false};
            if (event.isTrusted && event.target === canvas) canvas.setPointerCapture(event.pointerId);
            event.preventDefault();
        }
        for (const element of [canvas,labels]) {
            element.style.touchAction = 'none';
            element.addEventListener('pointerdown',start);
            element.addEventListener('contextmenu',event=>event.preventDefault());
            element.addEventListener('wheel',event=>{
                event.preventDefault();camera.zoom(event.deltaY,event.deltaMode,canvas.clientHeight);draw();
            },{passive:false});
        }
        window.addEventListener('pointermove',event=>{
            if (!drag || event.pointerId !== drag.id) return;
            if (!drag.moved && Math.hypot(event.clientX-drag.startX,event.clientY-drag.startY)<=4) return;
            const dx=event.clientX-drag.x,dy=event.clientY-drag.y;
            drag.x=event.clientX;drag.y=event.clientY;drag.moved=true;
            if (drag.button===1 || drag.button===2 || event.shiftKey) camera.pan(dx,dy);
            else camera.rotate(dx,dy);
            draw();
        });
        window.addEventListener('pointerup',stop);
        window.addEventListener('pointercancel',stop);
        canvas.addEventListener('lostpointercapture',stop);
        window.addEventListener('blur',()=>stop());
    }
    return {create, install};
})();
