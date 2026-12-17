"""Hold the current deliverables to one run of each design step.

A licence's deliverables register (``config/deliverables/<licence>.json``) lists the runs handed
over or drawn on. The entries not marked ``historical`` are its current set, and the current sets
of every register in the folder together are what the company acts on: the drill calculations,
their hole values, the drill and trench packages, the 3-D views, the licence projects, the ranking
across licences, and the deposit hypotheses and values they rest on. Such a set may not combine
products made from different runs of one design step, since the same hole or trench name then
names different ground in different products (REL-07: BT1DH-DB01 moved 1.5 km between the BT-1
designs of 8 and 14 December 2026) and a view can show one interpretation's bodies beside another
interpretation's proposals (REL-01).

What a product binds is read from its run's manifest, never from a file name or a register's
words: every run folder its input snapshot holds a file of, at any depth (``update.runs_read``),
each run named by its series, the producer ``update.Producer`` gives (runs root, operation and
invocation file). Of the runs of one series a product reaches, those another of them read are
left out, since a run reading an earlier run of its own series (a drill calculation reusing an
earlier one's geology, or trenching it again) replaces it. Every product's remaining runs of a
series in ``RELEASE_OPERATIONS`` must be one run across the set.

Each planned hole and trench is listed by its field identifier, ``<drill run id>/<name>``
(``core/drilling/field_ids``), unique while no two drill calculations the set stands on share an
id. A run id is unique only within its runs root, so a set standing on drill runs of one id in two
work roots is refused too (``shared_ids``).

A run that cannot be traced (no readable manifest, or a sealed run input whose folder is gone) is
refused rather than passed, since what it binds is then unknown. An entry kept on purpose beside
the current set, as a delivered view of an earlier round kept to compare, says so in its entry
(``"historical": "<why>"``) and leaves the current set; nothing marks an entry historical but the
register's own text.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from mining_pipeline.engine.chain.update import Producer, RunReader, runs_read
from mining_pipeline.engine.storage.run_inventory import RunFolder, is_run_folder
from mining_pipeline.engine.storage.run_manifest import bound_run_folders
from mining_pipeline.strict_json import StrictJSONError, load_json

#: Where each licence's register of final deliverables is, named by the licence with underscores.
DELIVERABLES = Path("config/deliverables")
#: The operations whose runs make up a drill design and what it is shown and decided with
#: (REL-07, REL-01, REL-02). Other series (an inversion recut, a processing run drawn again with
#: equal data) may legitimately appear in two runs of one set and are not held here.
RELEASE_OPERATIONS = frozenset(
    {
        "drilling.calculate",
        "drilling.hole-value",
        "drilling.package",
        "drilling.trench-package",
        "interpretation.deposit-hypotheses",
        "interpretation.deposit-value",
        "interpretation.scene",
        "interpretation.scene-reissue",
        "interpretation.licence-project",
        "interpretation.area-ranking",
    }
)
#: The operations whose runs prefix the field identifiers of the holes and trenches they design
#: (``core/drilling/field_ids``): a current set may stand on no two of their runs of one id.
FIELD_ID_OPERATIONS = frozenset({"drilling.calculate"})
#: How the refusal tells the owner to keep an entry beside the current set on purpose.
HISTORICAL = '"historical": "<why it is kept>"'


class ReleaseError(ValueError):
    """A current set that combines two runs of one design step, or cannot be traced."""


@dataclass(frozen=True)
class Product:
    """A run in a current set, and the register (or command) that puts it there."""

    run: RunFolder
    source: str


@dataclass(frozen=True)
class Mixture:
    """Two or more runs of one series that products of one current set stand on.

    ``runs`` gives each run the products standing on it (by run id, with its register where it is
    another licence's), and ``routes`` each product's chain of reads to it.
    """

    producer: Producer
    runs: dict[str, tuple[str, ...]]
    routes: dict[str, tuple[str, ...]]

    def describe(self) -> str:
        bound = " and ".join(
            f"{run_id} (bound by {', '.join(products)})" for run_id, products in self.runs.items()
        )
        routes = "; ".join(route for routes in self.routes.values() for route in routes)
        return f"{self.producer.describe()}: {bound} [reads: {routes}]"


def _historical(entry: dict[str, Any], path: Path) -> bool:
    if "historical" not in entry:
        return False
    reason = entry["historical"]
    if not isinstance(reason, str) or not reason.strip():
        raise ReleaseError(
            f"{path} marks {entry.get('run_id')} historical without saying why; write "
            f"{HISTORICAL} or leave the key out"
        )
    return True


def _entries(path: Path) -> list[dict[str, Any]]:
    try:
        document = load_json(path, label="deliverables")
    except (OSError, StrictJSONError) as exc:
        raise ReleaseError(f"the deliverables register {path} cannot be read: {exc}") from exc
    entries = document.get("deliverables") if isinstance(document, dict) else None
    if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
        raise ReleaseError(f"{path} holds no list of deliverables")
    return cast(list[dict[str, Any]], entries)


def current_products(path: Path, entries: Sequence[dict[str, Any]]) -> list[Product]:
    """The products of ``entries`` (register ``path``'s, as written or about to be) that are not
    marked historical."""

    found = []
    for entry in entries:
        if _historical(entry, path):
            continue
        folder = Path(os.path.abspath(str(entry.get("run", ""))))
        found.append(Product(RunFolder(folder.parent, folder.name), path.name))
    return found


def registered_products(
    path: Path, entries: Sequence[dict[str, Any]] | None = None
) -> tuple[list[Product], list[Product]]:
    """The current products of register ``path`` (or of ``entries``, written in its place) and of
    every other register in its folder."""

    path = Path(path)
    own = current_products(path, _entries(path) if entries is None else entries)
    others: list[Product] = []
    for other in sorted(path.parent.glob("*.json")):
        if os.path.normcase(os.path.abspath(other)) != os.path.normcase(os.path.abspath(path)):
            others += current_products(other, _entries(other))
    return own, others


def folder_products(folder: Path | None = None) -> list[Product]:
    """The current products of every register in ``folder`` (``DELIVERABLES`` by default); none
    where there is no such folder."""

    found: list[Product] = []
    for path in sorted(Path(DELIVERABLES if folder is None else folder).glob("*.json")):
        found += current_products(path, _entries(path))
    return found


class _Reads:
    """Every run a run reads, at any depth, read once from its manifest."""

    def __init__(self) -> None:
        self.reader = RunReader()
        self._direct: dict[RunFolder, tuple[RunFolder, ...]] = {}
        self._closures: dict[RunFolder, frozenset[RunFolder]] = {}

    def direct(self, run: RunFolder) -> tuple[RunFolder, ...]:
        if run in self._direct:
            return self._direct[run]
        manifest = self.reader.manifest(run)
        if manifest is None:
            raise ReleaseError(
                f"run {run.run_id} in {run.runs_root} has no readable manifest, so what it binds "
                "cannot be traced"
            )
        phases = [{"facts": phase.facts} for phase in manifest.phases]
        for run_id, runs_root in bound_run_folders(phases):
            if not is_run_folder(Path(str(runs_root)) / str(run_id)):
                raise ReleaseError(
                    f"run {run.run_id} binds run {run_id} of {runs_root}, which no longer exists, "
                    "so what it binds cannot be traced"
                )
        reads = tuple(sorted(runs_read(run, manifest, self.reader)))
        self._direct[run] = reads
        return reads

    def routes(self, start: RunFolder) -> dict[RunFolder, tuple[RunFolder, ...]]:
        """Each run ``start`` reaches, with the shortest chain of reads to it."""

        found = {start: (start,)}
        level = [start]
        while level:
            following = []
            for run in level:
                for read in self.direct(run):
                    if read not in found:
                        found[read] = (*found[run], read)
                        following.append(read)
            level = following
        return found

    def closure(self, run: RunFolder) -> frozenset[RunFolder]:
        if run not in self._closures:
            self._closures[run] = frozenset(self.routes(run))
        return self._closures[run]

    def producer(self, run: RunFolder) -> Producer | None:
        return self.reader.producer(run)


def _heads(
    product: RunFolder, reads: _Reads, operations: frozenset[str]
) -> dict[Producer, dict[RunFolder, tuple[RunFolder, ...]]]:
    """The runs of each design series ``product`` stands on, with the reads leading to each: of
    the runs of a series it reaches, those that another of them read are left out."""

    routes = reads.routes(product)
    series: dict[Producer, list[RunFolder]] = {}
    for run in routes:
        producer = reads.producer(run)
        if producer is not None and producer.workflow in operations:
            series.setdefault(producer, []).append(run)
    heads: dict[Producer, dict[RunFolder, tuple[RunFolder, ...]]] = {}
    for producer, runs in series.items():
        kept = [
            run
            for run in runs
            if not any(other != run and run in reads.closure(other) for other in runs)
        ]
        heads[producer] = {run: routes[run] for run in sorted(kept)}
    return heads


def mixtures(
    own: Sequence[Product], others: Sequence[Product] = (), *, reads: _Reads | None = None
) -> list[Mixture]:
    """Every design series the products of ``own`` and ``others`` stand on in more than one run,
    where a product of ``own`` is among those standing on it."""

    operations = RELEASE_OPERATIONS
    reads = reads or _Reads()
    standing: dict[Producer, dict[RunFolder, list[tuple[Product, bool, tuple[RunFolder, ...]]]]]
    standing = {}
    seen: set[RunFolder] = set()
    for product, mine in [*((item, True) for item in own), *((item, False) for item in others)]:
        if product.run in seen and not mine:
            continue
        seen.add(product.run)
        for producer, heads in _heads(product.run, reads, operations).items():
            for run, route in heads.items():
                standing.setdefault(producer, {}).setdefault(run, []).append((product, mine, route))
    found = []
    for producer, by_run in standing.items():
        if len(by_run) < 2:
            continue
        if not any(mine for products in by_run.values() for _product, mine, _route in products):
            continue
        runs = {
            run.run_id: tuple(
                product.run.run_id if mine else f"{product.run.run_id} in {product.source}"
                for product, mine, _route in products
            )
            for run, products in sorted(by_run.items())
        }
        routes = {
            run.run_id: tuple(
                " > ".join(item.run_id for item in route) for _product, _mine, route in products
            )
            for run, products in sorted(by_run.items())
        }
        found.append(Mixture(producer, runs, routes))
    return sorted(found, key=lambda item: (item.producer.workflow, item.producer.spec))


def shared_ids(
    own: Sequence[Product], others: Sequence[Product] = (), *, reads: _Reads | None = None
) -> dict[str, list[RunFolder]]:
    """Each run id naming two or more runs of :data:`FIELD_ID_OPERATIONS`, in different work
    roots, that the products of ``own`` and ``others`` stand on, where a product of ``own`` stands
    on one of them, with those runs.

    A field identifier is ``<drill run id>/<name>`` and a run id is unique only within its runs
    root, so two work roots can each hold a drill run of one id, and one identifier would then
    name different ground in one set (audit REL-07). Their products are of different series, so
    :func:`mixtures` does not find them."""

    reads = reads or _Reads()
    by_id: dict[str, dict[str, RunFolder]] = {}
    held: set[str] = set()
    for product, mine in [*((item, True) for item in own), *((item, False) for item in others)]:
        for run in reads.routes(product.run):
            producer = reads.producer(run)
            if producer is None or producer.workflow not in FIELD_ID_OPERATIONS:
                continue
            key = os.path.normcase(run.run_id)
            by_id.setdefault(key, {})[os.path.normcase(os.path.abspath(run.runs_root))] = run
            if mine:
                held.add(key)
    return {
        next(iter(runs.values())).run_id: sorted(runs.values())
        for key, runs in sorted(by_id.items())
        if len(runs) > 1 and key in held
    }


def check_release(own: Sequence[Product], others: Sequence[Product] = (), *, refusal: str) -> None:
    """Refuse a current set in which a product of ``own`` stands on another run of a design step
    than another product of the set does, or on a drill run whose id a drill run of another work
    root in the set shares (:func:`shared_ids`); ``refusal`` says what is then not done."""

    reads = _Reads()
    shared = shared_ids(own, others, reads=reads)
    if shared:
        raise ReleaseError(
            "the current set would stand on drill runs of one id in different work roots, so one "
            f"field identifier would name two designs, {refusal}: "
            + "; ".join(
                f"{run_id} in " + " and ".join(str(run.runs_root) for run in runs)
                for run_id, runs in shared.items()
            )
            + ". Make one of the designs again under a new run id, or mark an entry kept only to "
            f"compare with {HISTORICAL} in its register"
        )
    found = mixtures(own, others, reads=reads)
    if found:
        raise ReleaseError(
            "the current set would combine products made from different runs of one design step, "
            f"{refusal}: "
            + "; ".join(item.describe() for item in found)
            + ". Bring the products onto one run of each step, or mark an entry kept only to "
            f"compare with {HISTORICAL} in its register"
        )


def check_publication(run: Path, *, refusal: str) -> None:
    """Refuse to publish ``run`` where it, or it beside the current set every register holds,
    stands on two runs of a design step."""

    folder = Path(os.path.abspath(run))
    product = Product(RunFolder(folder.parent, folder.name), "the run published")
    check_release([product], folder_products(), refusal=refusal)
