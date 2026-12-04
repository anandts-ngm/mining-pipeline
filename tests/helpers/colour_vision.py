"""Colour distances as readers with and without a colour-vision deficiency see them."""

from __future__ import annotations

import numpy as np

#: Machado, Oliveira and Fernandes (2009, IEEE TVCG 15(6), 1291-1298) at full severity, on
#: linear RGB.
MACHADO = {
    "protan": [
        [0.152286, 1.052583, -0.204868],
        [0.114503, 0.786281, 0.099216],
        [-0.003882, -0.048116, 1.051998],
    ],
    "deutan": [
        [0.367322, 0.860646, -0.227968],
        [0.280085, 0.672501, 0.047413],
        [-0.011820, 0.042940, 0.968881],
    ],
    "tritan": [
        [1.255528, -0.076749, -0.178779],
        [-0.078411, 0.930809, 0.147602],
        [0.004733, 0.691367, 0.303900],
    ],
}


def simulated(rgb, kind: str) -> np.ndarray:
    """An sRGB colour (0 to 1) as a reader of ``kind`` sees it, in sRGB."""

    rgb = np.asarray(rgb, float)
    linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    seen = np.clip(np.array(MACHADO[kind]) @ linear, 0, 1)
    return np.where(seen <= 0.0031308, 12.92 * seen, 1.055 * seen ** (1 / 2.4) - 0.055)


def ciede2000(first, second) -> float:
    """CIEDE2000 between two sRGB colours (0 to 1)."""

    from skimage.color import deltaE_ciede2000, rgb2lab

    lab = [rgb2lab(np.asarray(item, float).reshape(1, 1, 3)).reshape(3) for item in (first, second)]
    return float(deltaE_ciede2000(*lab))
