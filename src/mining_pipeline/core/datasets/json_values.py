"""JSON for the records numerical code builds, whose values are often NumPy scalars."""

from __future__ import annotations

import numpy as np


def numpy_values(value: object) -> object:
    """``json.dumps``'s ``default``: a NumPy scalar as its Python value.

    Any other object is refused as ``json.dumps`` refuses it. A comparison with a NumPy float
    on either side gives a NumPy bool, which the standard encoder rejects; converting it here
    means a record written hours into a fit is not lost to the type of one flag.
    """

    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def numpy_values_or_text(value: object) -> object:
    """``numpy_values``, with any other object written as its text, for records that name
    objects such as paths by their text. A NumPy bool is still written as a JSON bool, never as
    the text ``"False"``, which a reader would take as true."""

    try:
        return numpy_values(value)
    except TypeError:
        return str(value)
