/* Camera coordinates are relative to the scene origin, in displayed metres. */
const SceneCamera = (() => {
    const FOV = 0.7;
    function multiply(a, b) {
        return [
            a[3]*b[0]+a[0]*b[3]+a[1]*b[2]-a[2]*b[1],
            a[3]*b[1]-a[0]*b[2]+a[1]*b[3]+a[2]*b[0],
            a[3]*b[2]+a[0]*b[1]-a[1]*b[0]+a[2]*b[3],
            a[3]*b[3]-a[0]*b[0]-a[1]*b[1]-a[2]*b[2]
        ];
    }
    function create(span) {
        if (!Number.isFinite(span) || span <= 0) throw Error('Camera span must be positive');
        let rotation, target, distance;
        function reset() {
            rotation = multiply([Math.sin(-0.45),0,0,Math.cos(-0.45)], [0,0,Math.sin(0.3),Math.cos(0.3)]);
            target = [0,0,0]; distance = span*1.6;
        }
        function turn(x, y, z, angle) {
            const length = Math.hypot(x,y,z);
            if (!length || !Number.isFinite(angle)) return;
            const s = Math.sin(angle/2)/length;
            const next = multiply([x*s,y*s,z*s,Math.cos(angle/2)], rotation);
            const norm = Math.hypot(...next);
            rotation = next.map(value => value/norm);
        }
        function rotate(dx, dy, height) {
            turn(dy,dx,0,Math.hypot(dx,dy)*2*Math.PI/Math.max(height,1));
        }
        function roll(dx, height) { turn(0,0,1,dx*2*Math.PI/Math.max(height,1)); }
        function view() {
            const [x,y,z,w] = rotation;
            const m = [
                1-2*(y*y+z*z),2*(x*y+z*w),2*(x*z-y*w),0,
                2*(x*y-z*w),1-2*(x*x+z*z),2*(y*z+x*w),0,
                2*(x*z+y*w),2*(y*z-x*w),1-2*(x*x+y*y),0,
                0,0,0,1
            ];
            for (let i=0;i<3;i++) m[12+i] = -m[i]*target[0]-m[4+i]*target[1]-m[8+i]*target[2];
            m[14] -= distance;
            return m;
        }
        function pan(dx, dy, height) {
            const units = 2*distance*Math.tan(FOV/2)/Math.max(height,1), m = view();
            // Move the orbit centre too: the point under the centre stays there on the next rotation.
            target = target.map((value,i) => value-dx*units*m[i*4]+dy*units*m[i*4+1]);
        }
        function zoom(delta, mode=0, height=1) {
            const pixels = delta*(mode===1?16:mode===2?height:1);
            if (!Number.isFinite(pixels)) return;
            // These guards protect floating-point arithmetic, not a viewing region or tilt range.
            distance = Math.max(span*1e-8,Math.min(span*1e8,distance*Math.exp(Math.max(-20,Math.min(20,pixels*0.001)))));
        }
        reset();
        return {view, rotate, roll, pan, zoom, reset, get distance() { return distance; }, fov: FOV};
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
            if (drag.button===1 || drag.button===2 || event.shiftKey) camera.pan(dx,dy,canvas.clientHeight);
            else if (event.altKey) camera.roll(dx,canvas.clientHeight);
            else camera.rotate(dx,dy,canvas.clientHeight);
            draw();
        });
        window.addEventListener('pointerup',stop);
        window.addEventListener('pointercancel',stop);
        canvas.addEventListener('lostpointercapture',stop);
        window.addEventListener('blur',()=>stop());
    }
    return {create, install};
})();
