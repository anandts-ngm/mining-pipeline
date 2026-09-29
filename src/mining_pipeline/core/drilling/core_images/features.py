"""Frozen local vision features; downloading models is a separate explicit operation."""

import json
from pathlib import Path

import numpy as np
from PIL import Image

from mining_pipeline.core.datasets.fingerprints import sha256_file


def unit_vectors(values):
    values = np.asarray(values, dtype=np.float32)
    if values.ndim != 2 or not np.isfinite(values).all():
        raise ValueError("embeddings must be a finite matrix")
    lengths = np.linalg.norm(values, axis=1, keepdims=True)
    if (lengths <= 1e-12).any():
        raise ValueError("zero embeddings do not define a cosine similarity")
    return values / lengths


def nearest_references(embeddings, references, labels, *, minimum_similarity, minimum_margin):
    """Similarity is a retrieval score, never a calibrated geological probability."""
    query, reference = unit_vectors(embeddings), unit_vectors(references)
    if len(reference) != len(labels) or len(set(labels)) < 2:
        raise ValueError("reference features need at least two distinct labels")
    if not -1 <= minimum_similarity <= 1 or not 0 <= minimum_margin <= 2:
        raise ValueError("invalid cosine acceptance thresholds")
    classes = sorted(set(labels))
    similarities = query @ reference.T
    scores = np.column_stack(
        [similarities[:, np.asarray(labels) == label].max(axis=1) for label in classes]
    )
    order = np.argsort(-scores, axis=1, kind="stable")
    result = []
    for i, ranking in enumerate(order):
        first, second = ranking[:2]
        score, margin = float(scores[i, first]), float(scores[i, first] - scores[i, second])
        result.append(
            {
                "nearest_label": classes[first],
                "alternative_label": classes[second],
                "similarity": score,
                "margin": margin,
                "prediction": classes[first]
                if score >= minimum_similarity and margin > 0 and margin >= minimum_margin
                else "unknown",
            }
        )
    return result


class FrozenVision:
    def __init__(self, directory: Path, expected_hashes: dict[str, str]):
        import torch
        from transformers import AutoModel

        required = {"config.json", "preprocessor_config.json", "model.safetensors"}
        if set(expected_hashes) != required:
            raise ValueError("model identity must include config, preprocessing and safetensors")
        for name, expected in expected_hashes.items():
            if sha256_file(directory / name) != expected:
                raise ValueError(f"model checksum differs: {name}")
        self.preprocessing = json.loads((directory / "preprocessor_config.json").read_text())
        processor = self.preprocessing
        if not all(
            processor.get(k) for k in ("do_resize", "do_center_crop", "do_rescale", "do_normalize")
        ):
            raise ValueError("unsupported preprocessing contract")
        self.model = AutoModel.from_pretrained(
            str(directory), local_files_only=True, trust_remote_code=False, use_safetensors=True
        ).eval()
        if self.model.config.model_type not in {"dinov2", "dinov2_with_registers"}:
            raise ValueError("expected a supported DINO vision backbone")
        self.model.requires_grad_(False)
        self.torch = torch

    def encode(self, images, *, batch_size=8):
        if batch_size <= 0:
            raise ValueError("batch size must be positive")
        config = self.preprocessing
        arrays = []
        mean, std = np.asarray(config["image_mean"]), np.asarray(config["image_std"])
        edge = config["size"]["shortest_edge"]
        height, width = config["crop_size"]["height"], config["crop_size"]["width"]
        for image in images:
            image = image.convert("RGB")
            scale = edge / min(image.size)
            image = image.resize(
                (int(image.width * scale), int(image.height * scale)),
                Image.Resampling(config["resample"]),
            )
            left, top = (image.width - width) // 2, (image.height - height) // 2
            if left < 0 or top < 0:
                raise ValueError("centre crop exceeds resized image")
            pixels = np.asarray(image.crop((left, top, left + width, top + height)), dtype=float)
            arrays.append(((pixels * config["rescale_factor"] - mean) / std).transpose(2, 0, 1))
        if not arrays:
            raise ValueError("no images were supplied")
        result = []
        with self.torch.inference_mode():
            for start in range(0, len(arrays), batch_size):
                pixels = self.torch.tensor(
                    np.asarray(arrays[start : start + batch_size]), dtype=self.torch.float32
                )
                output = self.model(pixel_values=pixels)
                result.append(output.last_hidden_state[:, 0].cpu().numpy())
        return unit_vectors(np.concatenate(result))
