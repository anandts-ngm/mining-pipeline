"""The top-level keys of a drill calculation specification.

``drilling.calculate`` reads them, and ``drilling.package`` draws a run from the specification
it was made with, so both refuse the same unknown keys. They live apart from either adapter so
that neither operation's code identity takes in the other's workflow.
"""

NATIVE_KEYS = frozenset(
    {
        "boundary",
        "designs",
        "epsg",
        "equipment",
        "geology",
        "geophysics",
        "grade_model",
        "grid",
        "holdout",
        "holes",
        "hypothesis",
        "limits",
        "project",
        "seed",
        "sensitivity",
        "structure",
        "surface",
        "targets",
        "terrain",
        "vertical_datum",
    }
)
