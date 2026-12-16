"""Shared classes for spectral geological interpretations and their map legends.

The TIR classes say which ASTER thermal radiance index lies in the top of its own values in the
area (``lithology_percentile``), not which rock is there: the indices follow surface temperature,
grain size and mixed pixels as well as composition. The coincidence classes count spectral
responses that fall together, not mineralisation. Code 0 is ground where no class is mapped:
no high response, or a high response whose patch is smaller than the mapping area (the
mapping's response-state grids tell the two apart), so it is not negative ground.
"""

LITHOLOGY = {
    0: ("No TIR index high mapped (none, or below the mapping area)", "#ddd8ca"),
    1: ("High TIR quartz index", "#f5c777"),
    2: ("High TIR carbonate index", "#6bcad0"),
    3: ("High TIR mafic index", "#8caa73"),
    4: ("Several TIR indices high", "#ba9acb"),
}
ALTERATION = {
    0: ("No high response mapped (none, or below the mapping area)", "#eeeade"),
    1: ("Ferric response", "#cc6048"),
    2: ("Al-OH / argillic response", "#efc345"),
    3: ("Mg-OH / carbonate response", "#65b6ac"),
    4: ("Mixed alteration responses", "#b277ba"),
}
MINERALIZATION = {
    0: ("No coincident responses mapped (none, or below the mapping area)", "#eeeade"),
    1: ("Coincident spectral responses", "#ed9b45"),
    2: ("Coincident responses near a mapped or spectral trace", "#bd3b59"),
}
#: The coincidence classes where only a supplied trace sets code 2 (``near_trace_origin``
#: ``supplied``, audit SAT-15): an edge traced in the same ASTER scene places the responses but
#: does not corroborate them, so it no longer lifts them to code 2.
MINERALIZATION_SUPPLIED_TRACES = {
    **MINERALIZATION,
    2: ("Coincident responses near a supplied mapped trace", "#bd3b59"),
}
#: The coincidence classes where only a supplied trace its specification declares mapped on the
#: ground sets code 2 (``near_trace_origin`` ``field``, review of 16 December 2026, SAT-15).
MINERALIZATION_FIELD_TRACES = {
    **MINERALIZATION,
    2: ("Coincident responses near a field-mapped trace", "#bd3b59"),
}
