"""Display terrain adapters retain source coverage independently of numerical fallback."""

import numpy as np

from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain


class SceneRasterTerrain:
    def __init__(self, path, *, epsg, fallback, offset=0):
        self.native = RasterTerrain(path, epsg=epsg, fallback=np.nan, offset=offset)
        self.fallback = float(fallback)
        self.source_metadata = [
            {
                "path": str(self.native.path.resolve()),
                "source_contract": self.source_contract,
                "processing_crs_epsg": epsg,
                "resolution_m": self.resolution_m,
                "elevation_shift_m": float(offset),
                "display_fallback_m": self.fallback,
                "resampling": "nearest source cell",
            }
        ]

    @property
    def source_contract(self):
        return self.native.source_contract

    @property
    def resolution_m(self):
        return self.native.resolution_m

    def __call__(self, eastings, northings):
        values = self.native(eastings, northings)
        return np.where(np.isfinite(values), values, self.fallback)

    def sample_metadata(self, eastings, northings):
        values = self.native(eastings, northings)
        finite = np.isfinite(values)
        return {
            "elevation": values,
            "observed_valid": finite,
            "derived_interpolated": np.zeros_like(finite),
            "source_index": np.where(finite, 0, -1),
        }
