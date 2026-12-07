"""meshoptimizer's vertex cache order and its vertex and triangle codecs, run in Python.

The 3-D view's pages hold their surfaces in meshoptimizer's codecs and decode them with
meshoptimizer's own decoder. Python encodes them and reads them back with the same code: the
WebAssembly modules that meshoptimizer's JavaScript packages carry, which ``npm run vendor``
(``tools/vendor_meshopt.mjs``) writes beside this module from the version ``package.json`` pins,
and which wasmtime runs. meshoptimizer is MIT-licensed (``products/viewer/LICENSE-meshoptimizer.txt``).
"""

from __future__ import annotations

import functools
import threading
from pathlib import Path

import numpy as np

PROVENANCE_ASSETS = ("meshopt_encoder.wasm", "meshopt_decoder.wasm")

#: The codec versions written: version 1 of each, as meshoptimizer's JavaScript encoder writes
#: them, which its decoder has read since 0.23.
_VERTEX_VERSION = 1
_INDEX_VERSION = 1


class _Module:
    """One of the modules, instantiated once a process. Every call holds a lock, since a wasmtime
    store is not safe to use from two threads at once; the module's heap is grown with its own
    ``sbrk`` and given back after each call."""

    def __init__(self, name: str) -> None:
        from wasmtime import Engine, Func, Instance, Memory, Module, Store

        engine = Engine()
        self.store = Store(engine)
        module = Module(engine, Path(__file__).with_name(name).read_bytes())
        exports = Instance(self.store, module, []).exports(self.store)
        memory = exports["memory"]
        if not isinstance(memory, Memory):
            raise TypeError(f"{name} exports no memory")
        self.memory = memory
        self.functions = {key: item for key, item in exports.items() if isinstance(item, Func)}
        self.lock = threading.Lock()
        self.call("__wasm_call_ctors")

    def call(self, name: str, *arguments: int) -> int:
        """The function ``name`` called with ``arguments``; 0 for one that returns nothing."""

        result = self.functions[name](self.store, *arguments)
        return result if isinstance(result, int) else 0

    def allocate(self, size: int) -> int:
        return self.call("sbrk", size)

    def release(self, pointer: int) -> None:
        self.call("sbrk", pointer - self.call("sbrk", 0))

    def write(self, pointer: int, data: bytes) -> None:
        self.memory.write(self.store, data, pointer)

    def read(self, pointer: int, size: int) -> bytes:
        return bytes(self.memory.read(self.store, pointer, pointer + size))


@functools.cache
def _encoder() -> _Module:
    module = _Module("meshopt_encoder.wasm")
    module.call("meshopt_encodeVertexVersion", _VERTEX_VERSION)
    module.call("meshopt_encodeIndexVersion", _INDEX_VERSION)
    return module


@functools.cache
def _decoder() -> _Module:
    return _Module("meshopt_decoder.wasm")


def _indices(indices) -> np.ndarray:
    values = np.ascontiguousarray(indices, dtype="<u4").ravel()
    if values.size % 3:
        raise ValueError("triangle indices must come in threes")
    return values


def vertex_cache_order(indices, vertex_count: int) -> np.ndarray:
    """The triangles ``indices`` (three a triangle) in meshoptimizer's order for the graphics
    card's vertex cache (``meshopt_optimizeVertexCache``): the same triangles, each with its
    corners in the same order, so the triangle codec finds most corners in its recent ones."""

    values = _indices(indices)
    if not values.size:
        return values
    module = _encoder()
    with module.lock:
        source = module.allocate(values.nbytes)
        target = module.allocate(values.nbytes)
        try:
            module.write(source, values.tobytes())
            module.call("meshopt_optimizeVertexCache", target, source, values.size, vertex_count)
            return np.frombuffer(module.read(target, values.nbytes), dtype="<u4")
        finally:
            module.release(source)


def encode_vertices(vertices) -> bytes:
    """``vertices``, one row of bytes a vertex, a multiple of four bytes long, in meshoptimizer's
    vertex codec (``meshopt_encodeVertexBuffer``)."""

    data = np.ascontiguousarray(vertices, dtype=np.uint8)
    if data.ndim != 2 or data.shape[1] % 4 or not 0 < data.shape[1] <= 256:
        raise ValueError("meshopt vertices must be rows of 4 to 256 bytes, a multiple of four")
    count, size = data.shape
    module = _encoder()
    with module.lock:
        bound = module.call("meshopt_encodeVertexBufferBound", count, size)
        target = module.allocate(bound)
        source = module.allocate(max(data.nbytes, 1))
        try:
            module.write(source, data.tobytes())
            written = module.call("meshopt_encodeVertexBuffer", target, bound, source, count, size)
            if not written:
                raise ValueError("meshopt could not encode the vertices")
            return module.read(target, written)
        finally:
            module.release(target)


def encode_triangles(indices, vertex_count: int) -> bytes:
    """The triangles ``indices`` in meshoptimizer's triangle codec (``meshopt_encodeIndexBuffer``),
    which keeps their order and may start a triangle at another of its corners, keeping the way
    it turns."""

    values = _indices(indices)
    module = _encoder()
    with module.lock:
        bound = module.call("meshopt_encodeIndexBufferBound", values.size, vertex_count)
        target = module.allocate(bound)
        source = module.allocate(max(values.nbytes, 1))
        try:
            module.write(source, values.tobytes())
            written = module.call("meshopt_encodeIndexBuffer", target, bound, source, values.size)
            if not written:
                raise ValueError("meshopt could not encode the triangles")
            return module.read(target, written)
        finally:
            module.release(target)


def _decode(function: str, data: bytes, count: int, size: int) -> bytes:
    module = _decoder()
    # meshoptimizer's JavaScript gives the decoder room for a multiple of four elements; so does
    # this.
    room = ((count + 3) & ~3) * size
    with module.lock:
        target = module.allocate(max(room, 1))
        source = module.allocate(max(len(data), 1))
        try:
            module.write(source, data)
            if module.call(function, target, count, size, source, len(data)) != 0:
                raise ValueError("meshopt data is malformed or holds another count")
            return module.read(target, count * size)
        finally:
            module.release(target)


def decode_vertices(data: bytes, count: int, size: int) -> np.ndarray:
    """The ``count`` vertices of ``size`` bytes each that :func:`encode_vertices` wrote, one row a
    vertex."""

    raw = _decode("meshopt_decodeVertexBuffer", data, count, size)
    return np.frombuffer(raw, dtype=np.uint8).reshape(count, size)


def decode_triangles(data: bytes, index_count: int) -> np.ndarray:
    """The ``index_count`` triangle indices :func:`encode_triangles` wrote."""

    if index_count % 3:
        raise ValueError("triangle indices must come in threes")
    return np.frombuffer(_decode("meshopt_decodeIndexBuffer", data, index_count, 4), dtype="<u4")
