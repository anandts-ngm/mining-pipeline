"""Image retrieval contracts use synthetic colours and local random weights, never network models."""

import json

import numpy as np
import pytest
from PIL import Image

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.drilling.core_images.features import FrozenVision, nearest_references
from mining_pipeline.core.drilling.core_images.segmentation import (
    appearance_metrics,
    core_mask,
    row_tiles,
)
from mining_pipeline.engine.workflows.core_logging import execute as catalogue
from mining_pipeline.engine.workflows.core_prediction import PredictionSpecification, execute


def test_tray_mask_removes_border_black_but_preserves_dark_inclusions():
    pixels = np.full((40, 40, 3), 210, np.uint8)
    pixels[:, :5] = 0
    pixels[15:20, 15:20] = 0
    image = Image.fromarray(pixels)
    mask = core_mask(image)
    assert not mask[:, :5].any()
    assert mask[15:20, 15:20].all()
    metrics = appearance_metrics(image, mask)
    assert metrics["dark_fraction"] == pytest.approx(25 / 1400)
    assert metrics["pale_neutral_fraction"] == pytest.approx(1375 / 1400)


def test_tiles_preserve_pixels_and_never_infer_depth():
    image = Image.new("RGB", (40, 120), "orange")
    tiles = list(row_tiles(image, (0, 0, 1, 1), overlap=0))
    assert len(tiles) == 3
    assert tiles[-1][2] == (0, 2 / 3, 1, 1)
    assert tiles[0][0].getpixel((0, 0)) == (255, 165, 0)
    assert appearance_metrics(tiles[0][0], tiles[0][1])["orange_brown_fraction"] == 1
    with pytest.raises(ValueError, match="vertical"):
        list(row_tiles(image, (0, 0, 1, 0.1)))


def test_cosine_retrieval_rejects_ambiguous_and_unfamiliar_features():
    result = nearest_references(
        [[10, 0], [0, 5], [1, 1], [-1, -1]],
        [[1, 0], [0, 1]],
        ["A", "B"],
        minimum_similarity=0.6,
        minimum_margin=0.04,
    )
    assert [r["prediction"] for r in result] == ["A", "B", "unknown", "unknown"]
    assert result[0]["similarity"] == pytest.approx(1)
    with pytest.raises(ValueError, match="zero embeddings"):
        nearest_references(
            [[0, 0]], [[1, 0], [0, 1]], ["A", "B"], minimum_similarity=0.6, minimum_margin=0.04
        )


def tiny_model(tmp_path):
    torch = pytest.importorskip("torch", reason="optional core-vision extra")
    transformers = pytest.importorskip("transformers", reason="optional core-vision extra")
    model = tmp_path / "model"
    torch.manual_seed(42)
    config = transformers.Dinov2Config(
        image_size=28,
        patch_size=14,
        hidden_size=12,
        num_hidden_layers=1,
        num_attention_heads=3,
        intermediate_size=24,
    )
    transformers.Dinov2Model(config).save_pretrained(model, safe_serialization=True)
    (model / "preprocessor_config.json").write_text(
        json.dumps(
            {
                "do_resize": True,
                "do_center_crop": True,
                "do_rescale": True,
                "do_normalize": True,
                "size": {"shortest_edge": 28},
                "crop_size": {"height": 28, "width": 28},
                "resample": 3,
                "image_mean": [0.485, 0.456, 0.406],
                "image_std": [0.229, 0.224, 0.225],
                "rescale_factor": 1 / 255,
            }
        )
    )
    return model, {
        name: sha256_file(model / name)
        for name in ("config.json", "preprocessor_config.json", "model.safetensors")
    }


def test_local_frozen_inference_is_repeatable_and_hash_checked(tmp_path):
    path, hashes = tiny_model(tmp_path)
    model = FrozenVision(path, hashes)
    images = [Image.new("RGB", (40, 60), color) for color in ("grey", "orange")]
    singles, batch = model.encode(images, batch_size=1), model.encode(images, batch_size=2)
    np.testing.assert_allclose(singles, batch, atol=2e-6)
    np.testing.assert_allclose(np.linalg.norm(batch, axis=1), 1, atol=1e-6)
    assert all(not p.requires_grad for p in model.model.parameters())
    (path / "config.json").write_text("{}")
    with pytest.raises(ValueError, match="checksum"):
        FrozenVision(path, hashes)


def test_prediction_workflow_accounts_for_inputs_and_invalidates_changes(tmp_path):
    path, hashes = tiny_model(tmp_path)
    raw = tmp_path / "photos"
    raw.mkdir()
    for name, color in (("pale", "white"), ("brown", "orange")):
        Image.new("RGB", (80, 160), color).save(raw / f"{name}.png")
    cat = tmp_path / "catalogue"
    catalogue(raw, cat, hole_id="H1")
    spec = {
        "version": 1,
        "hole_id": "H1",
        "model_source": "synthetic random fixture",
        "model_revision": "fixture",
        "model_hashes": hashes,
        "regions": [
            {"annotation_id": p.stem, "photo_id": sha256_file(p), "rectangle": [0, 0, 1, 1]}
            for p in sorted(raw.glob("*.png"))
        ],
        "reference_labels": {"pale": "Pale", "brown": "Brown"},
        "label_basis": {"Pale": "test colour", "Brown": "test colour"},
        "threshold_basis": "test thresholds",
    }
    source = tmp_path / "spec.json"
    source.write_text(json.dumps(spec))
    output = tmp_path / "prediction"
    result = execute(raw, cat, source, path, output)
    assert result["tiles"] > 0
    assert execute(raw, cat, source, path, output)["cache_reused"]
    (output / "Core_Tile_Predictions.csv").write_text("changed")
    assert not execute(raw, cat, source, path, output)["cache_reused"]
    (path / "preprocessor_config.json").write_text("{}")
    with pytest.raises(ValueError, match="model identity"):
        execute(raw, cat, source, path, output)
    spec["reference_labels"]["absent"] = "Pale"
    with pytest.raises(ValueError, match="selected regions"):
        PredictionSpecification.model_validate(spec)
