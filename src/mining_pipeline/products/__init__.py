"""Deliverable writers shared by the phases.

``core/`` transforms data and ``phases/`` orchestrate a run; this layer renders the documents,
maps and workbooks a phase hands to a person. It exists because five phases had each grown their
own copy of the same rendering - raw ``python-docx`` calls interleaved with geological content -
and a rendering bug or style decision then had to be found and fixed five times.

The rule of the layer: a product writer takes plain data and a path, and knows nothing about
``RunContext``, phases, or where its input came from. The phase keeps the judgement - what the
report says - and this layer keeps the typography. ``tests/test_architecture.py`` holds the
boundary.
"""
