"""Linked views: views of one coordinate system open in one browser, each with Link views pressed,
follow one another's camera, from disk and from a web site, through a BroadcastChannel or else
through storage events, without echoing each other."""

from __future__ import annotations

import contextlib

import pytest

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene

#: Run in each view: it answers the page holding it, counting the camera messages it sends. A
#: view asked for ``?channel=storage`` has no BroadcastChannel, as a browser without one.
VIEW = r"""
let linkedPosts=0;
{const count=message=>{if(message&&message.kind==='pose')linkedPosts++;};
 const post=BroadcastChannel.prototype.postMessage;BroadcastChannel.prototype.postMessage=function(message){count(message);return post.call(this,message);};
 const set=Storage.prototype.setItem;Storage.prototype.setItem=function(key,value){if(String(key).startsWith('mining-pipeline-3d-view'))try{count(JSON.parse(value));}catch{}return set.call(this,key,value);};
 if(new URLSearchParams(location.search).get('channel')==='storage')window.BroadcastChannel=undefined;}
window.addEventListener('message',event=>{const m=event.data;if(event.source!==parent||!m||m.k===undefined)return;let value=null;
 try{const button=document.getElementById('link-views');
  if(m.cmd==='ready')value=started&&!!button;
  else if(m.cmd==='link'){button.click();value=button.getAttribute('aria-pressed');}
  else if(m.cmd==='place'){camera.place(m.arg);draw();value=true;}
  else if(m.cmd==='pose'){const p=linkPose();value={world:[...p.pivot,p.yaw,p.pitch,p.distance,...p.shift],target:camera.target.slice(),posts:linkedPosts};}
 }catch(e){value={error:String(e&&e.stack||e)};}
 parent.postMessage({reply:m.k,value},'*');});
"""

#: The page holding four views side by side: A, B and D of one coordinate system, B with another
#: origin than A's and D's, and C of another. It links them, moves A, then B, unlinks B and moves
#: A again. It waits for a view to follow by yielding to the browser through a MessageChannel,
#: never through a timer: the test's browser runs on virtual time, which a pending timer lets run
#: ahead while a message is still on its way from one view to another through the browser.
HOST = r"""<!doctype html><meta charset="utf-8"><body style="margin:0;display:flex">
<iframe id="a" src="a.html?channel=CHANNEL" width="320" height="260"></iframe>
<iframe id="b" src="b.html?channel=CHANNEL" width="320" height="260"></iframe>
<iframe id="c" src="c.html?channel=CHANNEL" width="320" height="260"></iframe>
<iframe id="d" src="a.html?channel=CHANNEL" width="320" height="260"></iframe>
<script>
let seq=0;const waiting=new Map();
addEventListener('message',event=>{const m=event.data;const answer=m&&waiting.get(m.reply);if(answer){waiting.delete(m.reply);answer(m.value);}});
const ask=(name,cmd,arg,ms=5000)=>new Promise((resolve,reject)=>{const k=++seq;
 const timer=setTimeout(()=>{if(waiting.delete(k))reject(new Error(`${name} ${cmd} unanswered`));},ms);
 waiting.set(k,value=>{clearTimeout(timer);resolve(value);});
 document.getElementById(name).contentWindow.postMessage({k,cmd,arg},'*');});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const tick=()=>new Promise(r=>{const c=new MessageChannel();c.port1.onmessage=()=>{c.port1.close();r();};c.port2.postMessage(0);});
const ticks=async n=>{for(let j=0;j<n;j++)await tick();};
const same=(p,q)=>p.every((v,k)=>Math.abs(v-q[k])<=(k<3?0.01:1e-6));
// How many rounds ``name`` took to stand where ``other`` does, or -1.
const meet=async(name,other)=>{for(let k=0;k<3000;k++){const [p,q]=[await ask(name,'pose'),await ask(other,'pose')];if(same(p.world,q.world))return k;await ticks(20);}return -1;};
const poses=async()=>{const out={};for(const name of ['a','b','c','d'])out[name]=await ask(name,'pose');return out;};
const P0={target:[10,-20,5],yaw:0.7,pitch:0.8,distance:260,shift:[0,0]};
(async()=>{const result={met:[]};
 try{
  for(const name of ['a','b','c','d'])for(let k=0;;k++){if(k>400)throw new Error(`${name} never opened`);if(await ask(name,'ready',null,100).catch(()=>false)===true)break;await sleep(50);}
  await ask('a','place',P0);
  result.pressed=[await ask('a','link')];await ticks(500);
  result.pressed.push(await ask('b','link'));result.met.push(await meet('b','a'));
  result.pressed.push(await ask('c','link'),await ask('d','link'));result.met.push(await meet('d','a'));
  result.joined=await poses();
  await ask('a','place',{target:[-15,25,0],yaw:-1.1,pitch:1.0,distance:320,shift:[0.01,-0.02]});
  result.met.push(await meet('b','a'),await meet('d','a'));
  result.followed=await poses();
  await ask('b','place',{target:[5,5,5],yaw:2.0,pitch:0.6,distance:180,shift:[0,0]});
  result.met.push(await meet('a','b'),await meet('d','b'));
  result.back=await poses();
  result.unpressed=await ask('b','link');
  await ask('a','place',P0);result.met.push(await meet('d','a'));
  result.unlinked=await poses();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='linked-result';out.textContent=JSON.stringify(result);document.body.append(out);
})();
</script>
"""


def _same(got, wanted):
    """One camera: the pivot to the centimetre, the angles, distance and lens shift to 1e-6."""

    return all(
        abs(g - w) <= (0.01 if k < 3 else 1e-6)
        for k, (g, w) in enumerate(zip(got, wanted, strict=True))
    )


@pytest.mark.parametrize("channel", ["broadcast", "storage"])
@pytest.mark.parametrize("origin", ["file", "site"])
def test_linked_views_follow_one_anothers_camera_in_world_coordinates_without_echo(
    tmp_path, origin, channel
):
    """The owner's request of 8 December 2026. B's scene takes another origin than A's, so the
    cameras meet in the coordinate system's metres, not in the scenes' own; C is of another
    coordinate system and never follows."""

    browser = require_browser("linked views")
    for name, shift in (("a", {}), ("b", {"origin": [30, -20, 5]}), ("c", {"epsg": 32648})):
        page = before_first_draw(render_scene_html({**_scene(), **shift}), VIEW)
        (tmp_path / f"{name}.html").write_text(page, encoding="utf8")
    host = tmp_path / "host.html"
    with contextlib.ExitStack() as stack:
        if origin == "site":
            from mining_pipeline.engine.publication.headless import served

            url = f"{stack.enter_context(served(tmp_path))}/host.html"
        else:
            url = host.as_uri()
        result = browser_result(
            browser, tmp_path, HOST.replace("CHANNEL", channel), "linked-result",
            window="1300,400", budget_ms=20000, timeout=180, path=host, url=url, language=None,
        )  # fmt: skip
    assert "error" not in result, result["error"]
    assert result["pressed"] == ["true"] * 4 and result["unpressed"] == "false"
    assert all(rounds >= 0 for rounds in result["met"]), result["met"]
    joined, followed, back, unlinked = (
        result[k] for k in ("joined", "followed", "back", "unlinked")
    )
    for poses in (joined, followed, back, unlinked):
        assert all("error" not in pose for pose in poses.values()), poses
    # B, linked after A, takes A's camera: the same point in eastings and northings, which in
    # B's own scene lies 30 m west and 20 m north of where it lies in A's.
    assert _same(joined["b"]["world"], joined["a"]["world"])
    a_target, b_target = joined["a"]["target"], joined["b"]["target"]
    assert abs(b_target[0] - (a_target[0] - 30)) < 0.01
    assert abs(b_target[1] - (a_target[1] + 20)) < 0.01
    # A moved, B and D follow; B moved, A and D follow; C stays where it opened.
    assert not _same(followed["a"]["world"], joined["a"]["world"])
    assert not _same(back["b"]["world"], followed["b"]["world"])
    for poses in (joined, followed, back, unlinked):
        assert not _same(poses["c"]["world"], poses["d"]["world"])
        assert _same(poses["c"]["world"], joined["c"]["world"])
    # Unlinked, B keeps its camera while A moves on and D follows A.
    assert _same(unlinked["a"]["world"], joined["a"]["world"])
    assert _same(unlinked["b"]["world"], back["b"]["world"])
    # Each move is said once, by the view moved: A's answers to B's and D's joining and its two
    # moves, B's answer to D's joining and its one move; a view that follows says nothing back.
    assert [unlinked[name]["posts"] for name in "abcd"] == [4, 2, 0, 0]
