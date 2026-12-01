// scene_icons.js is generated from scene_icons.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The icons of the page's controls: each a filled path on a grid of 16 by 16 pixels, drawn in the
   colour of the text around it, so the page fetches nothing.

   All but two are Blueprint's icons. Their path data is copied unchanged from the npm package
   @blueprintjs/icons 6.17.0 (src/generated/16px/paths/<name>.ts), Copyright Palantir
   Technologies, Inc., licensed under the Apache License, Version 2.0; the licence is
   viewer/LICENSE-blueprint.txt and the notice of what the view takes from Blueprint is
   viewer/NOTICE-blueprint.txt, and every page carries both in a comment in its head. Blueprint
   has no icon for a section through a volume or for a ruler, so the slice and measure icons are
   drawn here on the same grid in the same manner: lines 2 pixels wide, corners rounded by 1
   pixel, the path filled even-odd as Blueprint fills its own.

   A control names its icon with a <scene-icon name="..."> element. This script is one of the few
   that run at the top of the page, before its data, so the element is defined before the parser
   reaches the toolbar and each icon is drawn as soon as it is read, while the data still loads.
   The style draws three icons of its own as backgrounds (a group's disclosure caret, the current
   licence's tick and a list's arrows); they are set here as custom properties of the document,
   --icon-<name>, each a picture of the icon in the colour of another custom property, since a
   background image cannot take its colour from the text. */
const SceneIcons = (() => {
    const SVG = "http://www.w3.org/2000/svg";
    // Blueprint's 16-pixel icons, by Blueprint's names.
    const BLUEPRINT: Record<string, string> = {
        "camera": "M15 3h-2.59L10.7 1.29A.96.96 0 0 0 10 1H6c-.28 0-.53.11-.71.29L3.59 3H1c-.55 0-1 .45-1 1v7c0 .55.45 1 1 1h2.56c1.1 1.22 2.67 2 4.44 2s3.34-.78 4.44-2H15c.55 0 1-.45 1-1V4c0-.55-.45-1-1-1M3 6H1V5h2zm5 6c-2.21 0-4-1.79-4-4s1.79-4 4-4 4 1.79 4 4-1.79 4-4 4m0-6c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2",
        "caret-down": "M12 6.5c0-.28-.22-.5-.5-.5h-7a.495.495 0 0 0-.37.83l3.5 4c.09.1.22.17.37.17s.28-.07.37-.17l3.5-4c.08-.09.13-.2.13-.33",
        "caret-right": "M11 8c0-.15-.07-.28-.17-.37l-4-3.5A.495.495 0 0 0 6 4.5v7a.495.495 0 0 0 .83.37l4-3.5c.1-.09.17-.22.17-.37",
        "cube": "M14.194 3.54 8 7.41 1.806 3.54 7.504.283a1 1 0 0 1 .992 0zm.75.71a1 1 0 0 1 .056.33v6.84a1 1 0 0 1-.504.868L8.5 15.714V8.277zm-13.888 0L7.5 8.277v7.437l-5.996-3.426A1 1 0 0 1 1 11.42V4.58a1 1 0 0 1 .056-.33",
        "document": "M9 0H3c-.55 0-1 .45-1 1v14c0 .55.45 1 1 1h10c.55 0 1-.45 1-1V5zm3 14H4V2h4v4h4z",
        "double-caret-vertical": "M5 7h6a1.003 1.003 0 0 0 .71-1.71l-3-3C8.53 2.11 8.28 2 8 2s-.53.11-.71.29l-3 3A1.003 1.003 0 0 0 5 7m6 2H5a1.003 1.003 0 0 0-.71 1.71l3 3c.18.18.43.29.71.29s.53-.11.71-.29l3-3A1.003 1.003 0 0 0 11 9",
        "home": "M2 10v5c0 .55.45 1 1 1h3v-5h4v5h3c.55 0 1-.45 1-1v-5L8 4zm13.71-2.71L14 5.59V2c0-.55-.45-1-1-1s-1 .45-1 1v1.59L8.71.29C8.53.11 8.28 0 8 0s-.53.11-.71.29l-7 7a1.003 1.003 0 0 0 1.42 1.42L8 2.41l6.29 6.29c.18.19.43.3.71.3a1.003 1.003 0 0 0 .71-1.71",
        "info-sign": "M8 0C3.58 0 0 3.58 0 8s3.58 8 8 8 8-3.58 8-8-3.58-8-8-8M7 3h2v2H7zm3 10H6v-1h1V7H6V6h3v6h1z",
        "map": "m15.55 3.17-4.49-3A.98.98 0 0 0 9.99.15L5.53 2.82 1.56.17A1.003 1.003 0 0 0 0 1v11c0 .35.18.65.45.83l4.49 3a.98.98 0 0 0 1.07.02l4.46-2.67 3.97 2.65A1.003 1.003 0 0 0 16 15V4c0-.35-.18-.65-.45-.83M5 13.46l-3-2v-8.6l2.94 1.96c.02.02.04.03.06.04zm5-2.32s-.01 0-.01.01L6 13.53V4.86s.01 0 .01-.01L10 2.47zm4 1.99-2.94-1.96c-.02-.01-.04-.02-.05-.03v-8.6l3 2v8.59z",
        "menu-closed": "M14.99 6.99h-9c-.55 0-1 .45-1 1s.45 1 1 1h9c.55 0 1-.45 1-1s-.45-1-1-1m-12-2c-.28 0-.53.11-.71.29l-2 2a1.014 1.014 0 0 0 0 1.42l2 2a1.003 1.003 0 0 0 1.71-.71v-4c0-.55-.45-1-1-1m3-1h9c.55 0 1-.45 1-1s-.45-1-1-1h-9c-.55 0-1 .45-1 1s.45 1 1 1m9 8h-9c-.55 0-1 .45-1 1s.45 1 1 1h9c.55 0 1-.45 1-1s-.45-1-1-1",
        "menu-open": "M9.99 11.99h-9c-.55 0-1 .45-1 1s.45 1 1 1h9c.55 0 1-.45 1-1s-.45-1-1-1m0-5h-9c-.55 0-1 .45-1 1s.45 1 1 1h9c.55 0 1-.45 1-1s-.45-1-1-1m0-5h-9c-.55 0-1 .45-1 1s.45 1 1 1h9c.55 0 1-.45 1-1s-.45-1-1-1m5.71 5.3-2-2a1.003 1.003 0 0 0-1.71.71v4a1.003 1.003 0 0 0 1.71.71l2-2c.18-.18.29-.43.29-.71s-.11-.53-.29-.71",
        "small-tick": "M12 5c-.28 0-.53.11-.71.29L7 9.59l-2.29-2.3a1.003 1.003 0 0 0-1.42 1.42l3 3c.18.18.43.29.71.29s.53-.11.71-.29l5-5A1.003 1.003 0 0 0 12 5",
    };
    // The view's own icons, drawn on Blueprint's grid.
    const DRAWN: Record<string, string> = {
        // A box cut through by a plane that stands out of it above and below: the vertical
        // section or the horizontal cut of the Slice tool.
        "slice": "M6 2H1a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h5v-2H2V4h4zm1-2h2v16H7zm3 2h5a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-5v-2h4V4h-4z",
        // A ruler with a long tick in the middle and a short one either side, for the Measure tool.
        "measure": "M1 4h14a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H1a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1zm1 2v4h12V6h-2v2h-1V6H9v3H7V6H5v2H4V6z",
    };
    const PATHS: Record<string, string> = {...BLUEPRINT, ...DRAWN};

    function pathOf(name: string) {
        const path = PATHS[name];
        if (path === undefined) throw new Error(`no icon is named ${name}`);
        return path;
    }

    /** The icon ``name`` as an SVG element, filled in the current colour. */
    function draw(name: string): SVGSVGElement {
        const svg = document.createElementNS(SVG, "svg"), path = document.createElementNS(SVG, "path");
        svg.setAttribute("viewBox", "0 0 16 16");
        svg.setAttribute("aria-hidden", "true");
        svg.setAttribute("focusable", "false");
        path.setAttribute("d", pathOf(name));
        path.setAttribute("fill-rule", "evenodd");
        svg.append(path);
        return svg;
    }

    /** The icon ``name`` drawn in ``colour``, as a CSS image. */
    function image(name: string, colour: string) {
        const svg = `<svg xmlns="${SVG}" viewBox="0 0 16 16"><path fill="${colour}" fill-rule="evenodd" d="${pathOf(name)}"/></svg>`;
        return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
    }

    // The icons the style draws as backgrounds, each with the custom property it takes its colour from.
    const STYLED: [string, string][] = [["caret-right", "--icon"], ["small-tick", "--accent"], ["double-caret-vertical", "--icon"]];
    if (typeof document !== "undefined") {
        const root = document.documentElement, style = getComputedStyle(root);
        for (const [name, colour] of STYLED) root.style.setProperty(`--icon-${name}`, image(name, style.getPropertyValue(colour).trim()));
    }
    if (typeof customElements !== "undefined" && !customElements.get("scene-icon")) {
        customElements.define("scene-icon", class extends HTMLElement {
            connectedCallback() {
                if (this.firstChild) return;
                this.setAttribute("aria-hidden", "true");
                this.append(draw(this.getAttribute("name") || ""));
            }
        });
    }
    return {names: Object.keys(PATHS), blueprint: Object.keys(BLUEPRINT), drawn: Object.keys(DRAWN), draw, image};
})();
