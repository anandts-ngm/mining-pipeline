"""Geochemical deliveries in the shapes laboratories and instruments write them."""

from __future__ import annotations

import pandas as pd


def write_vanta_export(path, *, cu, cu_error, extra=None):
    """A minimal Vanta-shaped workbook: reading metadata plus element septets."""

    frame = pd.DataFrame(
        {
            "Instrument Serial Num": [840502] * len(cu),
            "Reading #": range(1, len(cu) + 1),
            "Method Name": ["Geochem(3-Beam)"] * len(cu),
            "Test Label": range(1, len(cu) + 1),
            " Units": ["PPM"] * len(cu),
            "Latitude": [46.5] * len(cu),
            "Longitude": [107.5] * len(cu),
            "Cu Concentration": cu,
            "Cu Error1s": cu_error,
        }
    )
    for name, values in (extra or {}).items():
        frame[name] = values
    frame.to_excel(path, index=False)
    return path


#: The delivered shape: job line, dates, analyte header, METHOD/LDETECTION/UDETECTION/UNITS,
#: then samples. Values censored with their limit, over-range with their ceiling, "-" not run.
SGS_CERTIFICATE = """\
"UB999999      3              42"
Received 17-Jun-26,
Reported 05-Jul-26,
"260617-9","-75um","Au","Au(R)","Fe","Cu"
"METHOD","SCR34","FAA505","FAA505","IC40A","IC40A"
"LDETECTION","0.01","0.01","0.01","0.01","0.5"
"UDETECTION","100","1000","1000","15","10000"
"UNITS","%","PPM","PPM","%","PPM"
"BK26-227SS","-",<0.01,"-",4.51,67.9
"BK26-228SS",98.21,0.51,0.49,>15,I.S.
"BK26-229SS","-",0.02,"-",3.66,<0.5
"""
