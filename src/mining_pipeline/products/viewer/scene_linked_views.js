// scene_linked_views.js is generated from scene_linked_views.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Linked views (the owner's request of 8 December 2026): views open in one browser, each with
   Link views pressed, follow one another's camera, so two views of a licence (its whole view and
   an area's, or a view built before a change and after it) can be compared side by side, turned
   and zoomed as one. Only the camera is shared: each view keeps its own layers, exaggeration,
   slice and language.

   A view says where its camera stands as the link to it records it (SceneLink's pose: the point
   it turns about in eastings, northings and RL, its yaw, tilt, distance and lens shift), in the
   coordinate system's own metres, so two views whose scenes take different origins still meet;
   views are linked only within one coordinate system (the channel is named by its EPSG code). A
   view placing its camera where another's message puts it says nothing while it draws it, and
   takes the camera as it then stands for its own last word, so it says nothing back and two
   views never echo each other, even where its own limits keep its camera a little elsewhere. A
   view says its camera each time it draws a camera that moved, so as often as it is drawn and
   no more (not on the next animation frame, which a page in a tab behind others or a frame
   the browser holds back may never get). A view pressing Link
   views asks the views already linked for their camera and takes it, so the second view joins
   the first.

   The views talk through a BroadcastChannel, which reaches every page of the same origin in the
   browser, and else through the storage event a page hears when another of its origin writes to
   localStorage. Both carry messages between pages opened from disk in Chrome (their origin is
   file://, wherever the files lie) and between pages of one web site (measured with two tabs of
   headless Chrome, 8 December 2026); a page on the site and a page from disk are of different
   origins and never link. */
const SceneLinkedViews = (() => {
    const say = SceneI18n.t;
    /** A channel named ``name`` among the pages of this origin, calling ``receive`` with what
        another page posts. */
    function open(name, receive) {
        if (typeof BroadcastChannel === "function") {
            try {
                const channel = new BroadcastChannel(name);
                channel.onmessage = event => receive(event.data);
                return { post: message => channel.postMessage(message), close: () => channel.close() };
            }
            catch { /* a page the browser gives no channel falls back on storage */ }
        }
        const heard = (event) => {
            if (event.key !== name || !event.newValue)
                return;
            try {
                receive(JSON.parse(event.newValue));
            }
            catch { /* not a message of this channel */ }
        };
        window.addEventListener("storage", heard);
        return {
            // The time makes each message a change, which alone raises the storage event.
            post: message => { try {
                localStorage.setItem(name, JSON.stringify({ ...message, at: Date.now() }));
            }
            catch { /* storage refused: the view stays unlinked */ } },
            close: () => window.removeEventListener("storage", heard),
        };
    }
    /** A pose as the link writes it, rounded as it is: two poses the same here are one camera. */
    const written = (pose) => SceneLink.encode({ pose, on: [], off: [] });
    function install(o) {
        const self = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
        let channel = null, last = "", applying = false;
        function send(always = false) {
            if (!channel)
                return;
            const pose = o.read(), text = written(pose);
            if (!always && text === last)
                return;
            last = text;
            channel.post({ kind: "pose", from: self, pose });
        }
        function receive(message) {
            if (!channel || !message || message.from === self)
                return;
            if (message.kind === "ask")
                send(true);
            else if (message.kind === "pose" && message.pose) {
                applying = true;
                try {
                    o.apply(message.pose);
                }
                finally {
                    applying = false;
                }
                last = written(o.read());
            }
        }
        /** The view was drawn: a camera moved here is said to the others. */
        function changed() { if (channel && !applying)
            send(); }
        function link(on) {
            if (on === !!channel)
                return;
            o.button?.setAttribute("aria-pressed", String(on));
            if (!on) {
                channel.close();
                channel = null;
                return;
            }
            channel = open(`mining-pipeline-3d-view:EPSG:${o.crs ?? "none"}`, receive);
            last = written(o.read());
            channel.post({ kind: "ask", from: self });
        }
        o.button?.addEventListener("click", () => {
            link(!channel);
            o.toast(channel ? say("Views linked: the views of this coordinate system open in this browser with Link views pressed follow one another's camera") : say("Views unlinked"), "duplicate");
        });
        return { changed, link, linked: () => !!channel };
    }
    return { install };
})();
