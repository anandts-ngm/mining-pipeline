"""DC resistivity and induced-polarization processing and inversion."""

from importlib import import_module

from .geometry import POLE_POLE_DEPTH_FRACTION as POLE_POLE_DEPTH_FRACTION

# The section caveat is resolved lazily so that importing any IP submodule does not pull the
# 2.5-D inversion into the code identity that keys the numerical checkpoints.
_LAZY_EXPORTS = {"CAVEAT": "mining_pipeline.core.ip.inversion_2d"}


def __getattr__(name):
    if name not in _LAZY_EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module(_LAZY_EXPORTS[name]), name)
    globals()[name] = value
    return value
