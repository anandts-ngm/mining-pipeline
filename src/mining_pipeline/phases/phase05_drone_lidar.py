"""Phase 05 — adopt the drone photogrammetry pipeline's terrain delivery.

This pipeline processes no drone data. The drone photogrammetry pipeline (DPP) grids the LiDAR
exports, derives the terrain stack, drainage and the interpretation drafts, and lists them in
``terrain_manifest.json``. Phase 05 checks that delivery against its manifest and links its
products into the run unchanged, under this pipeline's names, so later phases find them.
"""

from __future__ import annotations

import json
from pathlib import Path

from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.core.terrain import dpp_delivery
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext

#: This pipeline's name for each adopted DPP product key, and the folder it goes in.
_STACK_LABELS = {
    "slope": "SlopeDeg",
    "aspect": "Aspect",
    "curvature_profile": "Curvature_Profile",
    "curvature_plan": "Curvature_Plan",
    "tpi": "TPI",
    "tri": "TRI",
    "roughness": "Roughness",
}
_VECTOR_NAMES = {
    "drainage": "Drone_Drainage",
    "interpretation": "Drone_Structure_Outcrop_Interpretation",
    "coverage": "Drone_Block_Coverage",
}


class Phase05Error(RuntimeError):
    """A Phase 05 source that cannot be adopted."""


def adopted_name(key: str) -> tuple[str, str, str] | None:
    """(folder, description, extension) for a DPP product key, or None for a key not adopted."""

    if key in _VECTOR_NAMES:
        return "05_GIS_and_3D", _VECTOR_NAMES[key], "gpkg"
    if key == "dtm":
        return "03_Raster_Products", "Drone_DTM", "tif"
    if key == "dsm":
        return "03_Raster_Products", "Drone_DSM", "tif"
    if key == "object_height":
        return "03_Raster_Products", "Drone_Object_Height", "tif"
    if key.startswith("hillshade_"):
        return "03_Raster_Products", f"Drone_DTM_Hillshade_{key[10:]}deg", "tif"
    if key.startswith("lrm_"):
        return "03_Raster_Products", f"Drone_DTM_LRM_{key[4:]}", "tif"
    if key in _STACK_LABELS:
        return "03_Raster_Products", f"Drone_DTM_{_STACK_LABELS[key]}", "tif"
    return None


class Phase05DroneLidar(Phase):
    id = "05"
    name = "DJI Matrice 400 Drone / LiDAR / Photogrammetry Survey"
    mode = "orchestrate"
    input_numbers = [*range(9, 23), *range(75, 79)]
    consumes_raw_archive = False
    gate_condition = (
        "The drone photogrammetry pipeline's terrain delivery verifies against its manifest, is in "
        "the project's horizontal system and holds this project's blocks; its products are linked "
        "into the run unchanged."
    )
    required_products = (
        RequiredProduct("adoption record", "01_Source_Inventory/*_Drone_Terrain_Adoption.json"),
        RequiredProduct("drone DTM", "03_Raster_Products/*_Drone_DTM_EPSG*_v*.tif"),
        RequiredProduct("drone DSM", "03_Raster_Products/*_Drone_DSM_EPSG*_v*.tif"),
        RequiredProduct("block coverage", "05_GIS_and_3D/*_Drone_Block_Coverage_EPSG*_v*.gpkg"),
    )

    def __init__(self) -> None:
        super().__init__()
        self._delivery: dpp_delivery.TerrainDelivery | None = None
        self._problems: dict[str, str] = {}
        self._adopted: dict[str, dict[str, str]] = {}
        self._imagery: dict[str, str] | None = None

    def execute(self, ctx: RunContext, result: PhaseResult) -> None:
        self.__init__()
        source = ctx.config.phase05_source_root
        if source is None:
            raise Phase05Error(
                "Phase 05 adopts a drone photogrammetry pipeline terrain delivery: set "
                "paths.phase05_source (or MINING_PIPELINE_PHASE05_SOURCE_ROOT) to the folder "
                "holding its terrain_manifest.json"
            )
        delivery = dpp_delivery.read_delivery(source)
        epsg = ctx.config.target_epsg
        delivered_epsg = delivery.crs.horizontal_epsg if delivery.crs is not None else None
        if delivered_epsg != epsg:
            raise Phase05Error(
                f"the delivery is in EPSG:{delivered_epsg}, the project in EPSG:{epsg}; this "
                "pipeline adopts drone products as delivered and does not reproject them"
            )
        self._delivery = delivery
        self._problems = dpp_delivery.verify_products(delivery, source)
        root = ctx.phase_dir(self.id)
        for key, path in dpp_delivery.product_files(delivery, source).items():
            name = adopted_name(key)
            if name is None:
                self._notes.append(f"DPP product {key!r} has no Phase 05 name and was not adopted")
                continue
            if key in self._problems:
                continue
            folder, description, extension = name
            destination = (
                root
                / folder
                / ctx.data_name(description, crs_or_param=f"EPSG{epsg}", ext=extension)
            )
            placement = dpp_delivery.adopt_file(path, destination)
            self._adopted[key] = {
                "path": destination.relative_to(root).as_posix(),
                "source": str(path),
                "sha256": delivery.products[key].sha256,
                "bytes": str(delivery.products[key].bytes),
                "placement": placement,
            }
            result.outputs.append(destination)
        if ctx.config.phase05_imagery is not None:
            self._imagery = self._adopt_imagery(ctx, root, ctx.config.phase05_imagery)
            result.outputs.append(root / self._imagery["path"])

        record = (
            root
            / "01_Source_Inventory"
            / f"{ctx.config.register_prefix}_Drone_Terrain_Adoption.json"
        )
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(
            json.dumps(
                {
                    "format_version": "2.0.0",
                    "project": ctx.config.project.name,
                    "run_id": ctx.run_id,
                    "source": str(dpp_delivery.manifest_path(source)),
                    "manifest_sha256": dpp_delivery.sha256_of(dpp_delivery.manifest_path(source)),
                    "producer": f"drone photogrammetry pipeline {delivery.pipeline_version}",
                    "created_utc": delivery.created_utc,
                    "fingerprint": delivery.fingerprint,
                    "status": delivery.status,
                    "crs": delivery.crs.model_dump() if delivery.crs is not None else None,
                    "grid": delivery.grid.model_dump() if delivery.grid is not None else None,
                    "blocks": [block.block_id for block in delivery.blocks],
                    "failed_blocks": [block.model_dump() for block in delivery.failed_blocks],
                    "products": self._adopted,
                    "product_problems": self._problems,
                    "imagery": self._imagery,
                    "checks": [check.model_dump() for check in delivery.checks],
                    "data_gaps": delivery.data_gaps,
                    "notes": delivery.notes,
                    "limitations": [
                        "Products are the producer's, linked unchanged; this pipeline processed no "
                        "drone data.",
                        "Interpretation layers are machine drafts that require geologist review.",
                    ],
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        result.outputs.insert(0, record)
        counts = delivery.layer_counts("interpretation")
        result.log(
            f"adopted {len(self._adopted)} of {len(delivery.products)} DPP product(s) from "
            f"{len(delivery.blocks)} block(s); delivery status {delivery.status}"
        )
        result.facts.update(
            {
                "acquired_blocks": len(delivery.blocks),
                "structure_candidates": counts.get("structure_interpretation_line", 0),
                "outcrop_candidates": counts.get("outcrop_interpretation_polygon", 0),
                "field_observation_targets": counts.get("field_observation_point", 0),
                "sample_planning_targets": counts.get("sample_planning_point", 0),
                "notes": list(self._notes),
                "limitations": [
                    "Drone products are adopted from the drone photogrammetry pipeline as "
                    "delivered; interpretations and field-planning candidates are its machine "
                    "drafts, not surveyed mineralization or operational approvals."
                ],
            }
        )

    def _adopt_imagery(self, ctx: RunContext, root: Path, source: Path) -> dict[str, str]:
        import rasterio
        from pyproj import CRS

        if not source.is_file():
            raise Phase05Error(f"configured drone imagery is missing: {source}")
        with rasterio.open(source) as raster:
            if raster.crs is None:
                raise Phase05Error(f"drone imagery has no CRS: {source}")
            crs = CRS(raster.crs)
        epsg = (crs.sub_crs_list[0] if crs.is_compound else crs).to_epsg()
        if epsg != ctx.config.target_epsg:
            raise Phase05Error(
                f"drone imagery is in EPSG:{epsg}, the project in EPSG:{ctx.config.target_epsg}"
            )
        destination = (
            root
            / "03_Raster_Products"
            / ctx.data_name(
                "Drone_Orthomosaic", crs_or_param=f"EPSG{ctx.config.target_epsg}", ext="tif"
            )
        )
        placement = dpp_delivery.adopt_file(source, destination)
        return {
            "path": destination.relative_to(root).as_posix(),
            "source": str(source),
            "sha256": dpp_delivery.sha256_of(destination),
            "placement": placement,
        }

    def assess(self, ctx: RunContext, report: QAQCReport) -> None:
        delivery = self._delivery
        assert delivery is not None
        flagged = [check for check in delivery.checks if check.status != "pass"]
        report.add(
            "Drone terrain delivery",
            "The producer's own checks pass on the delivered terrain.",
            decision={
                "pass": Decision.PASS,
                "review": Decision.PENDING,
                "fail": Decision.FAIL,
            }[delivery.status],
            note=(
                f"drone photogrammetry pipeline {delivery.pipeline_version}, created "
                f"{delivery.created_utc}; "
                + (
                    "; ".join(f"{check.name}: {check.status} ({check.note})" for check in flagged)
                    or "every check passed"
                )
            ),
        )
        report.add(
            "Product integrity",
            "Every listed product is present with the size and SHA-256 its manifest records.",
            decision=Decision.FAIL if self._problems else Decision.PASS,
            note=(
                "; ".join(f"{key}: {problem}" for key, problem in sorted(self._problems.items()))
                or f"{len(delivery.products)} product(s) verified"
            ),
        )
        missing = [key for key in dpp_delivery.RASTER_KEYS if key not in self._adopted]
        report.add(
            "Terrain product set",
            "Terrain, surface, object height and all fourteen derivatives were adopted.",
            decision=Decision.FAIL if missing else Decision.PASS,
            note=f"missing: {', '.join(missing)}" if missing else "all adopted",
        )
        decision, note = self._block_decision(ctx, delivery)
        report.add(
            "Project blocks",
            "The delivery holds this project's blocks, and every export was gridded.",
            decision=decision,
            note=note,
        )
        unclassified = [
            f"{block.block_id} ({block.classification})"
            for block in delivery.blocks
            if block.classification != "classified"
        ]
        report.add(
            "Ground classification",
            "Every block's export carries ground-classified returns, so it has a terrain model.",
            decision=Decision.PENDING if unclassified else Decision.PASS,
            note=(
                "no terrain model where the export was not ground-classified: "
                + ", ".join(unclassified)
                if unclassified
                else f"{len(delivery.blocks)} block(s) classified"
            ),
        )
        counts = delivery.layer_counts("interpretation")
        report.add(
            "Interpretation drafts",
            "The producer's structure, outcrop and field-planning drafts were adopted.",
            decision=Decision.PASS if "interpretation" in self._adopted else Decision.FAIL,
            note="; ".join(
                f"{layer}={counts.get(layer, 0)}" for layer in dpp_delivery.INTERPRETATION_LAYERS
            ),
        )
        report.add(
            "Drone imagery",
            "Configured imagery is in the project's horizontal system and was adopted.",
            decision=Decision.NA if self._imagery is None else Decision.PASS,
            note="not configured" if self._imagery is None else self._imagery["path"],
        )
        self.apply_product_contract(report, ctx)

    @staticmethod
    def _block_decision(ctx: RunContext, delivery) -> tuple[Decision, str]:
        survey = ctx.config.phase05_survey
        pattern = survey.block_regex
        problems = []
        for block in delivery.blocks:
            match = pattern.match(block.block_id)
            if match is None:
                problems.append(f"{block.block_id} does not match {survey.block_pattern!r}")
                continue
            if survey.block_range is not None:
                number = int(match.group(1))
                first, last = survey.block_range
                if not first <= number <= last:
                    problems.append(f"{block.block_id} is outside blocks {first}-{last}")
        expected = survey.expected_block_count
        if expected is not None and len(delivery.blocks) != expected:
            problems.append(f"{len(delivery.blocks)} block(s), {expected} expected")
        problems.extend(
            f"{block.block_id} could not be gridded: {block.error}"
            for block in delivery.failed_blocks
        )
        return (
            Decision.FAIL if problems else Decision.PASS,
            "; ".join(problems) or f"{len(delivery.blocks)} block(s)",
        )


PHASE = Phase05DroneLidar
