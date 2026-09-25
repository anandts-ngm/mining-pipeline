"""DC resistivity and induced-polarization processing and inversion."""

from importlib import import_module

from .contracts import InversionSettings as InversionSettings
from .contracts import IpInversionSupport as IpInversionSupport
from .contracts import LineInversion as LineInversion
from .contracts import Settings3D as Settings3D
from .geometry import POLE_POLE_DEPTH_FRACTION as POLE_POLE_DEPTH_FRACTION
from .geometry import chainage_mapper as chainage_mapper
from .geometry import classify_array as classify_array
from .geometry import geometric_factor as geometric_factor
from .geometry import pseudo_positions as pseudo_positions
from .quality import decay_diagnostics as decay_diagnostics
from .readers import REMOTE_M as REMOTE_M
from .readers import read_elrec_bin as read_elrec_bin

_LAZY_EXPORTS = {
    "CAVEAT": "mining_pipeline.core.ip.inversion_2d",
    "DOI_DISPLAY_THRESHOLD": "mining_pipeline.core.ip.contracts",
    "invert_line": "mining_pipeline.core.ip.inversion_2d",
    "invert_delivered_lines": "mining_pipeline.core.ip.workflow",
    "load_ip_inversion": "mining_pipeline.core.ip.workflow",
}


def __getattr__(name):
    if name not in _LAZY_EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module(_LAZY_EXPORTS[name]), name)
    globals()[name] = value
    return value
