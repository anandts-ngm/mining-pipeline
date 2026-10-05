"""Receiver data readers, preserving measurements and acquisition metadata."""

from __future__ import annotations

import json
from pathlib import Path

from mining_pipeline.core.ip.iris_binary import (
    _EXTRA1 as _EXTRA1,
)
from mining_pipeline.core.ip.iris_binary import (
    _EXTRA2 as _EXTRA2,
)
from mining_pipeline.core.ip.iris_binary import (
    _EXTRA3 as _EXTRA3,
)
from mining_pipeline.core.ip.iris_binary import (
    _HEADER as _HEADER,
)
from mining_pipeline.core.ip.iris_binary import (
    _RECORD as _RECORD,
)
from mining_pipeline.core.ip.iris_binary import (
    REMOTE_M as REMOTE_M,
)
from mining_pipeline.core.ip.iris_binary import (
    _read_elrec_bin as _read_elrec_bin,
)


def read_elrec_bin(
    path: Path, *, cache_root: Path | None = None, preserve_provenance: bool = False
):
    """Read native receiver values; opt in to original byte locators and transport IDs."""
    from .normalization import ip_scientific_contract, normalize_ip

    data = normalize_ip(Path(path), cache_root=cache_root)
    frame = (
        data.frame_with_provenance("readings")
        if preserve_provenance
        else data.frame("readings").drop(
            columns=["source_byte_start", "source_byte_end"], errors="ignore"
        )
    )
    for name in ("windows_ms", "window_m_mv_v"):
        frame[name] = [json.dumps(list(values)) for values in frame[name]]
    frame.attrs["normalized_dataset"] = str(data.directory)
    contract = ip_scientific_contract(data)
    frame.attrs["scientific_contract"] = contract.model_dump(mode="json")
    frame.attrs["scientific_contract_fingerprint"] = contract.fingerprint()
    frame.attrs["scientific_contract_scope"] = (
        "native normalized readings payload; public JSON window serialization is presentation"
    )
    return dict(data.metadata["instrument"]), frame


def receiver_file(line):
    """Resolve the acquisition recorded during discovery, retaining legacy support tables."""
    source = line.get("source_file")
    folder = Path(str(line.get("source_folder") or ""))
    if isinstance(source, str) and source:
        path = Path(source)
        path = path if path.is_absolute() else folder / path
        if not path.is_file():
            raise FileNotFoundError(path)
        return path
    line_id = str(line["line_id"]).casefold()
    candidates = (
        [p for p in folder.iterdir() if p.suffix.casefold() == ".bin"] if folder.is_dir() else []
    )
    exact = [p for p in candidates if p.stem.casefold() == line_id]
    if len(exact) == 1:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        raise ValueError(f"{line['line_id']}: ambiguous receiver files in {folder}")
    return None
