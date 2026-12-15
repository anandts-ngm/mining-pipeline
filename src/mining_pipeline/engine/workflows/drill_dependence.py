"""Which of a drill calculation's sources must be combined as dependent, checked before a run
exists.

Dempster's rule combines distinct bodies of evidence (Shafer 1976); sources that share readings
are grouped in ``targets.dependent_sources`` and combined by Denoeux's cautious rule first
(``volume_stack.combine_sources``). This module refuses a specification whose groups cannot do
that: a source named in two groups, or a magnetic likelihood reading the run the magnetic source
reads without the two grouped. It also names the survey files each geophysical source reads
(:func:`source_readings`), by which the deposit-type link finds the evidence its prior shares
with them (``deposit_type_link.evidence_prior``).
"""

from __future__ import annotations

import glob
import json
from pathlib import Path
from typing import Any

__all__ = ["check_dependent_sources", "source_readings"]


def source_readings(spec: dict[str, Any], resolve) -> dict[str, tuple[str, ...]]:
    """The survey files each geophysical source of a drill specification reads, by their
    hashes as the deposit evidence names them (``deposit_sources``): ``magnetics`` the files
    each magnetic model's scope was inverted from, as its run's campaign manifest records them
    (``magnetic_readings``), and ``ip`` the source file of each 2.5-D section and of each line
    a joint 3-D model fitted (``line_readings``). A model whose record is not there names none."""

    from mining_pipeline.core.interpretation.deposit_sources import (
        line_readings,
        magnetic_readings,
    )
    from mining_pipeline.core.interpretation.ip_volume_members import volume_model_files
    from mining_pipeline.products.magnetics_run import MANIFEST_SUFFIX

    geophysics = spec.get("geophysics") or {}
    magnetic: set[str] = set()
    for item in (geophysics.get("magnetics") or {}).get("models", []):
        for path in sorted(glob.glob(str(resolve(item["pattern"])))):
            scope = Path(path).parent
            manifests = sorted(scope.parent.parent.glob(f"*{MANIFEST_SUFFIX}"))
            if len(manifests) == 1:
                manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
                magnetic.update(magnetic_readings(manifest, scope.name))
    ip_spec = geophysics.get("ip") or {}
    lines: list[dict[str, Any]] = []
    for pattern in ip_spec.get("section_models", []):
        for path in sorted(glob.glob(str(resolve(pattern)))):
            record = Path(path.replace("_Model_v01.parquet", "_Metadata_v01.json"))
            if record.is_file():
                lines.append(json.loads(record.read_text(encoding="utf-8")))
    for pattern in ip_spec.get("volume_models", []):
        for path in sorted(glob.glob(str(resolve(pattern)))):
            record = volume_model_files(path)[0]
            if record.is_file():
                lines += json.loads(record.read_text(encoding="utf-8")).get("lines") or []
    return {"magnetics": tuple(sorted(magnetic)), "ip": tuple(sorted(set(line_readings(lines))))}


def _runs_read(patterns, resolve) -> set[Path]:
    """The runs whose model files ``patterns`` match: each file's folder above its
    ``inversion`` folder, else its own folder."""

    found = set()
    for pattern in patterns:
        for path in glob.glob(str(resolve(pattern))):
            path = Path(path).resolve()
            parts = path.parts
            found.add(
                Path(*parts[: len(parts) - 1 - parts[::-1].index("inversion")])
                if "inversion" in parts
                else path.parent
            )
    return found


def check_dependent_sources(spec: dict[str, Any], resolve) -> None:
    """Refuse a specification whose ``targets.dependent_sources`` cannot treat the dependence it
    must: a source named in two groups (the cautious rule takes each source once, so the second
    group would silently lose it), or a ``geology.magnetic_likelihood`` that reads a magnetic run
    the magnetic source also reads without the two grouped. The magnetic readings would then
    weigh the geological scenarios and count again as the magnetic source, and Dempster's rule
    needs distinct bodies of evidence (Shafer 1976): grouped, they combine by Denoeux's cautious
    rule as one piece of evidence (``volume_stack.cautious_combination``). ``resolve`` turns a
    declared path or pattern into the path it names."""

    targets = spec.get("targets", {})
    groups = [list(group) for group in targets.get("dependent_sources") or ()]
    seen: dict[str, int] = {}
    for index, group in enumerate(groups):
        for name in dict.fromkeys(group):
            if name in seen:
                raise ValueError(
                    f"targets.dependent_sources names {name!r} in two groups ({groups[seen[name]]}"
                    f" and {group}); the cautious rule takes each source once, so put every "
                    "source that depends on it in one group"
                )
            seen[name] = index
    block = spec.get("geology", {}).get("magnetic_likelihood")
    if block is None or targets.get("sources", {}).get("magnetics") is None:
        return
    shared = _runs_read(block.get("models", []), resolve) & _runs_read(
        [
            item["pattern"]
            for item in spec.get("geophysics", {}).get("magnetics", {}).get("models", [])
        ],
        resolve,
    )
    if not shared:
        return
    together = any({"geology", "magnetics"} <= set(group) for group in groups)
    if not together:
        runs = ", ".join(sorted(str(path) for path in shared))
        raise ValueError(
            f"geology.magnetic_likelihood reads the magnetic run that targets.sources.magnetics "
            f"reads ({runs}): its readings would weigh the geological scenarios and count again "
            "as the magnetic source. Declare the two dependent in targets.dependent_sources (a "
            'group holding "geology" and "magnetics", with any other source that depends on '
            "either, such as modelled_structure), so they combine as one piece of evidence"
        )
