"""Compatibility imports for the modular DC/IP package."""

from .ip.contracts import InversionSettings as InversionSettings
from .ip.contracts import IpInversionSupport as IpInversionSupport
from .ip.contracts import LineInversion as LineInversion
from .ip.geometry import POLE_POLE_DEPTH_FRACTION as POLE_POLE_DEPTH_FRACTION
from .ip.geometry import chainage_mapper as chainage_mapper
from .ip.geometry import classify_array as classify_array
from .ip.geometry import geometric_factor as geometric_factor
from .ip.geometry import pseudo_positions as pseudo_positions
from .ip.inversion_2d import CAVEAT as CAVEAT
from .ip.inversion_2d import CELL_LAYER as CELL_LAYER
from .ip.inversion_2d import DOI_DISPLAY_THRESHOLD as DOI_DISPLAY_THRESHOLD
from .ip.inversion_2d import IP_INVERSION_SUFFIX as IP_INVERSION_SUFFIX
from .ip.inversion_2d import LINE_LAYER as LINE_LAYER
from .ip.inversion_2d import ZONE_LAYER as ZONE_LAYER
from .ip.inversion_2d import chargeable_zones as chargeable_zones
from .ip.inversion_2d import invert_line as invert_line
from .ip.quality import _ip_standard_deviation as _ip_standard_deviation
from .ip.quality import decay_diagnostics as decay_diagnostics
from .ip.readers import REMOTE_M as REMOTE_M
from .ip.readers import read_elrec_bin as read_elrec_bin
from .ip.workflow import invert_delivered_lines as invert_delivered_lines
from .ip.workflow import load_ip_inversion as load_ip_inversion
