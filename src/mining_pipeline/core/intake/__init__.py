"""Intake of received files into a licence's raw archive, before any processing reads them.

A pull inventories a source tree (a local folder or a Google Drive for Desktop mount), decides
for every file whether it is taken or excluded and why, and copies what it takes into the
archive without ever overwriting, moving or deleting anything there.
"""
