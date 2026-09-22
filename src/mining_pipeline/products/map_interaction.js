"use strict";

const MapInteraction = (() => {
    function geometryPath(geometry) {
        if (!geometry) return "";
        const line = points => points.length ? "M" + points.map(p => `${p[0]},${-p[1]}`).join("L") : "";
        switch (geometry.type) {
            case "LineString": return line(geometry.coordinates);
            case "MultiLineString": return geometry.coordinates.map(line).join(" ");
            case "Polygon": return geometry.coordinates.map(ring => ring.length ? line(ring) + "Z" : "").join(" ");
            case "MultiPolygon": return geometry.coordinates.map(coordinates => geometryPath({type: "Polygon", coordinates})).join(" ");
            case "GeometryCollection": return geometry.geometries.map(geometryPath).join(" ");
            default: return "";
        }
    }

    function enablePan(svg, getView, setView) {
        let drag = null, suppressClick = false;
        svg.addEventListener("pointerdown", event => {
            if (event.button !== 0 || event.isPrimary === false) return;
            suppressClick = false;
            drag = {x: event.clientX, y: event.clientY, view: getView().slice(), id: event.pointerId, moved: false};
        });
        svg.addEventListener("pointermove", event => {
            if (!drag || drag.id !== event.pointerId) return;
            const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
            if (!drag.moved && Math.hypot(dx, dy) < 4) return;
            if (!drag.moved) {
                drag.moved = true;
                svg.setPointerCapture(event.pointerId);
            }
            const rect = svg.getBoundingClientRect();
            const scale = Math.min(rect.width / drag.view[2], rect.height / drag.view[3]);
            setView([drag.view[0] - dx / scale, drag.view[1] - dy / scale, drag.view[2], drag.view[3]]);
            event.preventDefault();
        });
        const finish = event => {
            if (!drag || drag.id !== event.pointerId) return;
            suppressClick = drag.moved && event.type === "pointerup";
            drag = null;
            if (svg.hasPointerCapture(event.pointerId)) svg.releasePointerCapture(event.pointerId);
        };
        svg.addEventListener("pointerup", finish);
        svg.addEventListener("pointercancel", finish);
        svg.addEventListener("lostpointercapture", () => { drag = null; });
        // Capture only after movement, so ordinary feature clicks keep their original target.
        svg.addEventListener("click", event => {
            if (!suppressClick) return;
            suppressClick = false;
            event.preventDefault();
            event.stopImmediatePropagation();
        }, true);
    }

    function setUnified(layers, enabled, setVisible) {
        layers.filter(layer => layer.unified).forEach(layer => setVisible(layer.id, enabled));
    }

    function unifiedState(layers, isVisible) {
        const members = layers.filter(layer => layer.unified);
        const selected = members.filter(layer => isVisible(layer.id)).length;
        return {checked: members.length > 0 && selected === members.length,
            indeterminate: selected > 0 && selected < members.length};
    }

    return {geometryPath, enablePan, setUnified, unifiedState};
})();
