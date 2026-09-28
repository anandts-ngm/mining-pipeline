"""Stable text fields at spreadsheet boundaries without coercing numeric measurements."""

import pandas as pd


def text_fields(frame, columns):
    for name in set(columns).intersection(frame.columns):
        frame[name] = frame[name].map(lambda value: str(value) if pd.notna(value) else None)
    return frame


def spreadsheet_fields(frame, identifiers=()):
    text_fields(frame, identifiers)
    for name in frame:
        if frame[name].dtype == object and frame[name].map(lambda v: isinstance(v, str)).any():
            text_fields(frame, [name])
    return frame
