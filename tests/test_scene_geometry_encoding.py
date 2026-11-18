"""The 3-D view's meshes as the page stores them: positions as 16-bit steps of at most 5 cm within
each mesh's box, or float32 where a mesh is too long for that, and triangle indices as varints of
their changes; the page and the pipeline's readers decode them to the same geometry."""

from __future__ import annotations

import base64
import json

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import (
    MAX_QUANTIZATION_STEP_M,
    decode_display_surface,
    encode_display_surface,
)
from mining_pipeline.core.spatial.model_surfaces import pack_indices, unpack_indices
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene


@pytest.mark.parametrize(
    "indices",
    [[], [0], [5, 3, 0, 70_000, 4_294_967_295, 0, 128, 127, 16_384, 16_383, 2_097_152]],
)
def test_indices_survive_their_varint_coding(indices):
    assert unpack_indices(pack_indices(indices)).tolist() == indices


def test_neighbouring_indices_take_a_byte_each_and_bad_varints_are_refused():
    rng = np.random.default_rng(3)
    scattered = rng.integers(0, 2**32, 5_000)
    assert (unpack_indices(pack_indices(scattered)) == scattered).all()
    # A strip of triangles over neighbouring vertices: every change is under 64 either way.
    strip = np.array([[k, k + 1, k + 2] for k in range(1_000)]).ravel()
    assert len(pack_indices(strip)) == strip.size
    with pytest.raises(ValueError, match="end inside a varint"):
        unpack_indices(bytes([0x81]))
    with pytest.raises(ValueError, match="longer than a uint32 needs"):
        unpack_indices(bytes([0xFF] * 5 + [0x01]))
    with pytest.raises(ValueError, match="outside uint32"):
        unpack_indices(pack_indices([0]) + bytes([0x01]))
    with pytest.raises(ValueError, match="fit in uint32"):
        pack_indices([2**32])


def _mesh(span_m: float, rng: np.random.Generator):
    low = np.array([451_000.0, 5_100_000.0, 900.0])
    points = low + rng.uniform(0, 1, (400, 3)) * [span_m, span_m * 0.6, 350.0]
    return points, rng.integers(0, len(points), (700, 3))


def test_a_mesh_takes_steps_of_at_most_five_centimetres_or_keeps_float32():
    rng = np.random.default_rng(7)
    points, faces = _mesh(3_000.0, rng)
    record = encode_display_surface(points, faces)
    step = np.asarray(record["quantization_step_m"])
    assert record["encoding"] == "quantized_uint16" and record["face_encoding"] == "delta_varint"
    assert (step <= MAX_QUANTIZATION_STEP_M).all()
    # The box's corner and the step lie on a 2^-10 m grid, within a millimetre of the box's own.
    origin = np.asarray(record["quantization_origin_m"])
    assert (np.ldexp(origin, 10) % 1 == 0).all() and (np.ldexp(step, 10) % 1 == 0).all()
    offset = points.min(axis=0) - origin
    assert (offset >= 0).all() and (offset < 2**-10).all()
    decoded, decoded_faces = decode_display_surface(record)
    error = np.abs(decoded - points)
    assert (error <= step / 2 + 1e-9).all() and (decoded_faces == faces).all()
    # So every decoded position is exact: origin + steps x step has no rounding.
    assert (np.ldexp(decoded, 10) % 1 == 0).all()
    assert record["coordinate_rounding_m"] == pytest.approx(error.max())
    assert len(base64.b64decode(record["vertices"])) == 6 * len(points)
    # 4 km along one axis would need steps of 6.1 cm: the mesh keeps float32 offsets.
    points, faces = _mesh(4_000.0, rng)
    record = encode_display_surface(points, faces)
    assert record["encoding"] == "local_float32" and "quantization_step_m" not in record
    decoded, decoded_faces = decode_display_surface(record)
    assert np.abs(decoded - points).max() < 1e-3 and (decoded_faces == faces).all()


def test_a_reader_refuses_geometry_it_cannot_trust():
    rng = np.random.default_rng(11)
    record = encode_display_surface(*_mesh(500.0, rng))
    with pytest.raises(ValueError, match="outside its tolerance"):
        decode_display_surface({**record, "quantization_step_m": [0.06, 0.01, 0.01]})
    with pytest.raises(ValueError, match="triangle encoding"):
        decode_display_surface({**record, "face_encoding": "strips"})
    with pytest.raises(ValueError, match="hash differs"):
        decode_display_surface(
            {**record, "faces": base64.b64encode(pack_indices([0, 1, 1])).decode()}
        )


def test_the_page_decodes_each_vertex_within_half_its_step(tmp_path):
    """The page reads a quantised shell, a float32 one and a uint32 view written before either
    back to their positions (each within half its step) and their triangles exactly; a quantised
    shell to exactly the positions the pipeline's readers decode."""

    browser = require_browser("decoding quantised geometry")
    rng = np.random.default_rng(5)
    scene = _scene()
    scene["drillholes"] = []
    base = scene["bodies"][0]
    meshes = [_mesh(2_000.0, rng), _mesh(5_000.0, rng)]
    scene["bodies"] = [
        {**base, "name": f"Body {k}", **encode_display_surface(*mesh)}
        for k, mesh in enumerate(meshes)
    ]
    assert [body["encoding"] for body in scene["bodies"]] == ["quantized_uint16", "local_float32"]
    expected = [
        {
            "points": mesh[0].ravel().tolist(),
            "faces": mesh[1].ravel().tolist(),
            "step": body.get("quantization_step_m", [0, 0, 0]),
        }
        for mesh, body in zip(meshes, scene["bodies"], strict=True)
    ]
    expected[0]["decoded"] = decode_display_surface(scene["bodies"][0])[0].ravel().tolist()
    legacy = scene["geology"][0]
    expected.append({"points": np.frombuffer(base64.b64decode(legacy["vertices"]), "<f4").astype(float).tolist(),
                     "faces": np.frombuffer(base64.b64decode(legacy["faces"]), "<u4").tolist(), "step": [0, 0, 0]})  # fmt: skip
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={errors:[],faces:[]};
 try {
  const expected=__EXPECTED__,records=[...S.bodies,S.geology[0]];
  records.forEach((record,k)=>{const decoded=surfaceVertices(record),want=expected[k];let worst=0,over=0;
   for(let i=0;i<want.points.length;i++){const error=Math.abs(decoded[i]-want.points[i]);worst=Math.max(worst,error);
    if(error>want.step[i%3]/2+(record.encoding==='quantized_uint16'?1e-9:1e-3))over++;}
   result.errors.push([worst,over,decoded.length===want.points.length]);
   if(want.decoded)result.same=decoded.every((v,i)=>v===want.decoded[i]);
   result.faces.push(Array.from(meshFaces(record)).every((v,i)=>v===want.faces[i])&&meshFaces(record).length===want.faces.length);});
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='decode-result';out.textContent=JSON.stringify(result);document.body.append(out);
},50));
""".replace("__EXPECTED__", json.dumps(expected))
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    result = browser_result(browser, tmp_path, page, "decode-result")
    assert "error" not in result, result
    assert result["faces"] == [True, True, True] and result["same"] is True
    for _, over, complete in result["errors"]:
        assert over == 0 and complete, result
    # The quantised mesh's 2 km take steps of 3.1 cm, so a vertex moves at most 1.5 cm.
    assert 0 < result["errors"][0][0] <= MAX_QUANTIZATION_STEP_M / 2
