"""Shared classes for spectral geological interpretations and their map legends."""

LITHOLOGY = {
    0: ("Mixed / unresolved surface composition", "#ddd8ca"),
    1: ("Quartz-rich spectral domain", "#f5c777"),
    2: ("Carbonate-rich spectral domain", "#6bcad0"),
    3: ("Mafic-rich spectral domain", "#8caa73"),
    4: ("Overlapping lithologic responses", "#ba9acb"),
}
ALTERATION = {
    0: ("No mapped high response", "#eeeade"),
    1: ("Ferric response", "#cc6048"),
    2: ("Al-OH / argillic response", "#efc345"),
    3: ("Mg-OH / carbonate response", "#65b6ac"),
    4: ("Mixed alteration responses", "#b277ba"),
}
MINERALIZATION = {
    0: ("No selected spectral coincidence", "#eeeade"),
    1: ("Coincident spectral indicators", "#ed9b45"),
    2: ("Coincidence near mapped / spectral trace", "#bd3b59"),
}
