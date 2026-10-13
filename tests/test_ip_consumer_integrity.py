"""Every managed IP consumer rejects a changed collection before interpreting it."""

import pytest

from mining_pipeline.core.ip.storage import publish_collection


@pytest.mark.parametrize(
    "consumer", ["section_targets", "evidence", "figures", "qgis_2d", "qgis_3d"]
)
def test_ip_consumers_reject_changed_managed_collection(tmp_path, consumer):
    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows import evidence_stack
    from mining_pipeline.products import body_figures, magnetics

    method = "3D" if consumer in {"figures", "qgis_3d"} else "2D"
    stage = tmp_path / "stage"
    stage.mkdir()
    member = stage / "numerical-product.bin"
    member.write_bytes(b"verified numerical product")
    output = tmp_path / "output"
    scope = publish_collection(stage, output, "Test", method, ["A"])
    (scope / member.name).write_bytes(b"changed numerical product")

    with pytest.raises(ValueError, match="member changed"):
        if consumer == "section_targets":
            target_table._section_processing_for(output, "Test")
        elif consumer == "evidence":
            evidence_stack._ip_layers(
                output, VoxelGrid((0, 0, 0), 1, (1, 1, 1)), data_prefix="Test"
            )
        elif consumer == "figures":
            body_figures.FigureSources(output, "Test").graphs_for("IP3D-01")
        elif consumer == "qgis_2d":
            magnetics._ip_inversion_qgis_layers(output / "project.qgz", output, "Test")
        else:
            magnetics._ip_3d_qgis_layers(output / "project.qgz", output, "Test")


@pytest.mark.parametrize("method", ["2D", "3D"])
def test_qgis_inspection_holds_collection_stable_during_multiple_reads(
    tmp_path, monkeypatch, method
):
    from mining_pipeline.core.datasets.directory_transaction import DirectoryTransactionError
    from mining_pipeline.products import magnetics

    output = tmp_path / "output"
    stage = tmp_path / "stage"
    stage.mkdir()
    suffix = "_Phase11_IP_Inversion_3D" if method == "3D" else "_Phase11_IP_Inversion"
    package = stage / f"Test{suffix}_v01.gpkg"
    package.write_bytes(b"original collection")
    scope = publish_collection(stage, output, "Test", method, ["A"])
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / package.name).write_bytes(b"replacement collection")
    inspected = []

    def inspect(project, entries):
        inspected.append(entries)
        with pytest.raises(DirectoryTransactionError, match="writer"):
            publish_collection(replacement, output, "Test", method, ["B"])
        assert (scope / package.name).read_bytes() == b"original collection"
        return (), None

    monkeypatch.setattr(magnetics.qgis_project, "layers_from_geopackages", inspect)
    consumer = (
        magnetics._ip_3d_qgis_layers if method == "3D" else magnetics._ip_inversion_qgis_layers
    )
    assert consumer(output / "project.qgz", output, "Test") == ()
    assert len(inspected) == 1
