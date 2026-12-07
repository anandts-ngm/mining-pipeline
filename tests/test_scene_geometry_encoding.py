"""The 3-D view's meshes: positions as 16-bit steps of at most 5 cm within each mesh's box, or
float32 where a mesh is too long for that, and triangle indices as varints of their changes, as
the scene is made; a page and every scene document hold them in meshoptimizer's codecs, which the
page and the pipeline's readers decode with meshoptimizer's own decoder to the same geometry."""

from __future__ import annotations

import base64
import copy
import json

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import (
    MAX_QUANTIZATION_STEP_M,
    compressed_geometry,
    compressed_surface,
    decode_display_surface,
    encode_display_surface,
)
from mining_pipeline.core.spatial.model_surfaces import pack_indices, unpack_indices
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene, corner_cycles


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
    compressed = compressed_surface(record)
    with pytest.raises(ValueError, match="hash differs"):
        decode_display_surface({**compressed, "faces": record["faces"]})
    with pytest.raises(ValueError, match="malformed or holds another count"):
        decode_display_surface({**compressed, "vertex_count": compressed["vertex_count"] + 1})


def _b64(array) -> str:
    return base64.b64encode(np.ascontiguousarray(array).tobytes()).decode("ascii")


def _legacy(points, faces) -> dict:
    """A surface as views before either encoding held it: absolute float32 and uint32 faces."""

    return {"vertices": _b64(points.astype("<f4")), "faces": _b64(np.asarray(faces, "<u4"))}


def test_a_compressed_surface_holds_the_same_triangles_at_the_same_positions():
    """meshoptimizer's codecs keep each vertex's stored numbers, so a quantised, a float32 and an
    older absolute float32 surface decode to exactly the positions they held. The triangles are
    reordered for the vertex cache, each may start at another corner and turns the same way, and
    a vertex no triangle uses is left out. A compressed record is left as it is."""

    rng = np.random.default_rng(13)
    points, faces = _mesh(2_000.0, rng)
    records = [
        encode_display_surface(points, faces),
        encode_display_surface(*_mesh(5_000.0, rng)),
        _legacy(points, faces),
    ]
    assert [record.get("encoding") for record in records] == [
        "quantized_uint16",
        "local_float32",
        None,
    ]
    for record in records:
        compressed = compressed_surface(record)
        assert compressed["geometry_codec"] == "meshopt" and "face_encoding" not in compressed
        before, after = decode_display_surface(record), decode_display_surface(compressed)
        assert sorted(corner_cycles(*before)) == sorted(corner_cycles(*after))
        assert compressed["vertex_count"] == len(np.unique(before[1])) == len(after[0])
        assert compressed["triangle_count"] == len(before[1])
        assert compressed_surface(compressed) == compressed
    quantised = compressed_surface(records[0])
    assert len(quantised["vertices"]) + len(quantised["faces"]) < len(records[0]["vertices"]) + len(
        records[0]["faces"]
    )


def test_each_run_keeps_its_triangles_and_the_vertices_they_use_together():
    """A shell's solid lists its pieces as runs of its triangles and of the vertices they use
    (scene_solids.solid_pieces). Compression reorders within each run alone, so each piece's
    triangles and vertices stay one run, in the pieces' order; runs that do not count the
    triangles are no pieces of the surface, and nothing is moved."""

    rng = np.random.default_rng(17)
    first, second = _mesh(800.0, rng), _mesh(600.0, rng)
    points = np.vstack([first[0], second[0] + [1_000.0, 0.0, 0.0]])
    faces = np.vstack([first[1], second[1] + len(first[0])])
    record = encode_display_surface(points, faces)
    before = decode_display_surface(record)
    compressed = compressed_surface(record, runs=[len(first[1]), len(second[1])])
    after_points, after_faces = decode_display_surface(compressed)
    head, tail = after_faces[: len(first[1])], after_faces[len(first[1]) :]
    assert sorted(corner_cycles(after_points, head)) == sorted(
        corner_cycles(before[0], before[1][: len(first[1])])
    )
    assert sorted(corner_cycles(after_points, tail)) == sorted(
        corner_cycles(before[0], before[1][len(first[1]) :])
    )
    assert head.max() + 1 == len(np.unique(head)) and tail.min() == len(np.unique(head))
    kept_points, kept_faces = decode_display_surface(compressed_surface(record, runs=[1, 2]))
    assert (kept_points == before[0]).all()
    assert corner_cycles(kept_points, kept_faces) == corner_cycles(*before)


def test_texture_coordinates_follow_their_vertices_and_markers_keep_their_order():
    """A textured mesh's coordinates are reordered with its vertices; a layer of sample markers,
    which the page reads in fours (scene_page.markerOffsets), keeps every vertex and triangle
    where it is."""

    rng = np.random.default_rng(19)
    points, faces = _mesh(900.0, rng)
    uv = rng.uniform(0, 1, (len(points), 2)).astype("<f4")
    record = {**encode_display_surface(points, faces), "uv": _b64(uv)}
    decoded = decode_display_surface(record)[0]
    compressed = compressed_surface(record)
    moved = decode_display_surface(compressed)[0]
    moved_uv = np.frombuffer(base64.b64decode(compressed["uv"]), "<f4").reshape(-1, 2)
    original = {tuple(p): tuple(t) for p, t in zip(decoded, uv, strict=True)}
    assert all(original[tuple(p)] == tuple(t) for p, t in zip(moved, moved_uv, strict=True))
    kept = compressed_surface(record, keep_order=True)
    kept_points, kept_faces = decode_display_surface(kept)
    assert (kept_points == decoded).all() and kept["uv"] == record["uv"]
    assert corner_cycles(kept_points, kept_faces) == corner_cycles(*decode_display_surface(record))


def test_every_surface_a_scene_holds_is_compressed_for_its_page():
    """A page and every scene document hold their surfaces in meshoptimizer's codecs: a shell's
    own surface and its solid, its part beyond the depth of investigation and its faint whole,
    each textured mesh and geological unit. A shell's solid keeps its pieces' runs and a marker
    layer its order; the scene given is not changed."""

    rng = np.random.default_rng(23)
    first, second = _mesh(700.0, rng), _mesh(500.0, rng)
    solid = encode_display_surface(
        np.vstack([first[0], second[0]]), np.vstack([first[1], second[1] + len(first[0])])
    )
    markers = encode_display_surface(*_mesh(300.0, rng))
    scene = _scene()
    scene["bodies"][0] |= {
        "doi_solid": solid,
        "beyond_doi": encode_display_surface(*_mesh(400.0, rng)),
        "solid_pieces": {"faces": [len(first[1]), len(second[1])]},
    }
    scene["textured"] = [{"name": "Samples", "marker_radius_m": 2.0, **markers}]
    original = copy.deepcopy(scene)
    compressed = compressed_geometry(scene)
    assert scene == original
    body = compressed["bodies"][0]
    surfaces = [body, body["doi_solid"], body["beyond_doi"], *compressed["textured"]]
    surfaces += compressed["geology"]
    assert all(surface["geometry_codec"] == "meshopt" for surface in surfaces)
    pieces = decode_display_surface(body["doi_solid"])[1]
    assert pieces[: len(first[1])].max() < len(np.unique(pieces[: len(first[1])]))
    kept = decode_display_surface(compressed["textured"][0])[0]
    assert (kept == decode_display_surface(markers)[0]).all()
    assert compressed_geometry(compressed) == compressed


def test_the_page_decodes_what_the_pipeline_reads(tmp_path):
    """The page reads a quantised shell, a float32 one and an older absolute float32 surface,
    each compressed for its page, with meshoptimizer's decoder to exactly the positions and
    triangles the pipeline's readers decode from the same bytes."""

    browser = require_browser("decoding compressed geometry")
    rng = np.random.default_rng(5)
    scene = _scene()
    scene["drillholes"] = []
    base = scene["bodies"][0]
    scene["bodies"] = [
        {**base, "name": f"Body {k}", **encode_display_surface(*_mesh(span, rng))}
        for k, span in enumerate((2_000.0, 5_000.0))
    ]
    page_scene = compressed_geometry(scene)
    records = [*page_scene["bodies"], page_scene["geology"][0]]
    assert [record.get("encoding") for record in records] == [
        "quantized_uint16",
        "local_float32",
        None,
    ]
    expected = []
    for record in records:
        points, faces = decode_display_surface(record)
        expected.append({"points": points.ravel().tolist(), "faces": faces.ravel().tolist()})
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={points:[],faces:[]};
 try {
  const expected=__EXPECTED__,records=[...S.bodies,S.geology[0]];
  records.forEach((record,k)=>{const points=surfaceVertices(record),faces=meshFaces(record),want=expected[k];
   result.points.push(points.length===want.points.length&&points.every((v,i)=>v===want.points[i]));
   result.faces.push(faces.length===want.faces.length&&faces.every((v,i)=>v===want.faces[i]));});
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='decode-result';out.textContent=JSON.stringify(result);document.body.append(out);
},50));
""".replace("__EXPECTED__", json.dumps(expected))
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    result = browser_result(browser, tmp_path, page, "decode-result")
    assert result == {"points": [True, True, True], "faces": [True, True, True]}, result
