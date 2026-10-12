"""Synthetic magnetic acquisitions, instrument files and inversion problems."""

from __future__ import annotations

GSM19W_V7_HEADER = (
    "\n\n/Gem Systems GSM-19W 1124847 v7.0 12 IX 2011 M ew3fl.v7o\n"
    "/ID 1 file 01survey.wm  02 XI 25\n"
    "/\n"
    "/X Y elevation nT sq cor-nT sat time picket-x picket-y \n"
    "line  000000\n"
)


GSM19W_V9_HEADER = (
    "\n\n/Gem Systems GSM-19W 5091715 v9.0 3 IV 2024 A ew3fl.v9o\n"
    "/ID 2 file 01survey.wm  02 XI 25\n"
    "/UTC\n"
    "/{zone}\n"
    "/00000000 0018\n"
    "/GPS version 2018/Aug/24\n"
    "/50Hz AC filter\n"
    "/12.5V\n"
    "/tune initialize N auto-tune Y 059.1uT\n"
    "/115200bps\n"
    "/Easting Northing elevation nT sq cor-nT sat position-type time picket-x picket-y \n"
    "/line  000004\n"
)


# Verbatim shapes seen in the field: a truncated final line, and two records fused by a serial
# glitch with control bytes between them.
GSM_MALFORMED_ROWS = (
    " 0567218.89  4938917.10  001781  58394.45 99  000000.0",
    " 0561699.80  4948536.64  001702  58403.27 99  000000.00`10`R\x02R\x02~C? 0561708.09  "
    "4947776.23  001706  58391.33 99  000000.0",
)
