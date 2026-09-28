/* Camera coordinates are relative to the scene origin, in displayed metres. */
const SceneCamera = (() => {
    const FOV = 0.7;
    function create(span) {
        if (!Number.isFinite(span) || span <= 0) throw Error('Camera span must be positive');
        let yaw, pitch, panX, panY, distance;
        function reset() {
            yaw=0.6;pitch=0.9;panX=0;panY=0;distance=span*1.6;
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
                panX,panY,-distance,1
            ];
        }
        function pan(dx, dy) {
            if (!Number.isFinite(dx) || !Number.isFinite(dy)) return;
            panX+=dx*distance*0.0015;panY-=dy*distance*0.0015;
        }
        function zoom(delta, mode=0, height=1) {
            const pixels = delta*(mode===1?16:mode===2?height:1);
            if (!Number.isFinite(pixels)) return;
            distance = Math.max(span*1e-4,Math.min(span*1e4,distance*Math.exp(Math.max(-20,Math.min(20,pixels*0.001)))));
        }
        reset();
        return {view, rotate, pan, zoom, reset, get distance() { return distance; }, fov: FOV};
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
