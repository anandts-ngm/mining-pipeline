"""Shared classes for spectral geological interpretations and their map legends.

The TIR classes say which ASTER thermal radiance index lies in the top of its own values in the
area (``lithology_percentile``), not which rock is there: the indices follow surface temperature,
grain size and mixed pixels as well as composition. The coincidence classes count spectral
responses that fall together, not mineralisation.
"""

LITHOLOGY = {
    0: ("No TIR index high", "#ddd8ca"),
    1: ("High TIR quartz index", "#f5c777"),
    2: ("High TIR carbonate index", "#6bcad0"),
    3: ("High TIR mafic index", "#8caa73"),
    4: ("Several TIR indices high", "#ba9acb"),
}
ALTERATION = {
    0: ("No mapped high response", "#eeeade"),
    1: ("Ferric response", "#cc6048"),
    2: ("Al-OH / argillic response", "#efc345"),
    3: ("Mg-OH / carbonate response", "#65b6ac"),
    4: ("Mixed alteration responses", "#b277ba"),
}
MINERALIZATION = {
    0: ("No coincident spectral responses", "#eeeade"),
    1: ("Coincident spectral responses", "#ed9b45"),
    2: ("Coincident responses near a mapped or spectral trace", "#bd3b59"),
}
