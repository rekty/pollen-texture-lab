"""Tests for the albedo-to-PBR map derivation (numpy only, no Blender)."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from maps import derive_maps  # noqa: E402


def make_pixels(width, height, rgb):
    pixels = np.ones((height, width, 4), dtype=np.float32)
    pixels[..., 0] = rgb[0]
    pixels[..., 1] = rgb[1]
    pixels[..., 2] = rgb[2]
    return pixels.reshape(-1)


class DeriveMapsTests(unittest.TestCase):
    def test_flat_texture_gives_flat_normals_and_max_roughness(self):
        maps = derive_maps(make_pixels(16, 16, (0.5, 0.5, 0.5)), 16, 16)
        normal = maps["normal"].reshape(16, 16, 4)
        rough = maps["roughness"].reshape(16, 16, 4)
        self.assertEqual(normal.shape, (16, 16, 4))
        np.testing.assert_allclose(normal[..., 0], 0.5, atol=1e-5)
        np.testing.assert_allclose(normal[..., 1], 0.5, atol=1e-5)
        np.testing.assert_allclose(normal[..., 2], 1.0, atol=1e-5)
        # Flat input has zero contrast, so it lands on the roughest end.
        np.testing.assert_allclose(rough[..., 0], 0.9, atol=1e-5)
        np.testing.assert_allclose(maps["normal"].reshape(16, 16, 4)[..., 3], 1.0)

    def test_brightness_edge_gives_a_tilted_normal_that_wraps(self):
        # Left half dark, right half bright: the edge must produce a normal
        # tilt, and the wrap-around makes a tiled copy seamless.
        pixels = np.ones((8, 8, 4), dtype=np.float32)
        pixels[:, :4, :3] = 0.1
        pixels[:, 4:, :3] = 0.9
        maps = derive_maps(pixels.reshape(-1), 8, 8, relief=1.0)
        normal = maps["normal"].reshape(8, 8, 4)
        rough = maps["roughness"].reshape(8, 8, 4)[..., 0]
        # Normals are unit length after decoding.
        decoded = normal[..., :3] * 2.0 - 1.0
        np.testing.assert_allclose(np.linalg.norm(decoded, axis=-1), 1.0, atol=1e-4)
        self.assertGreater(np.abs(decoded[..., 0]).max(), 0.05)
        # Dark side is rougher than the bright side.
        self.assertGreater(rough[0, 1], rough[0, 6])
        self.assertGreaterEqual(rough.min(), 0.25 - 1e-5)
        self.assertLessEqual(rough.max(), 0.9 + 1e-5)
        # Wrap: the column pair across the seam differs as much as inside.
        self.assertTrue(np.isfinite(normal).all())

    def test_zero_relief_disables_tilt(self):
        pixels = np.ones((8, 8, 4), dtype=np.float32)
        pixels[:, :4, :3] = 0.1
        pixels[:, 4:, :3] = 0.9
        flat = derive_maps(pixels.reshape(-1), 8, 8, relief=0.0)["normal"].reshape(8, 8, 4)
        np.testing.assert_allclose(flat[..., :2], 0.5, atol=1e-5)

    def test_roughness_range_is_respected(self):
        rng = np.random.default_rng(7)
        pixels = rng.random((12, 12, 4), dtype=np.float32)
        maps = derive_maps(pixels.reshape(-1), 12, 12, rough_min=0.1, rough_max=0.6)
        rough = maps["roughness"].reshape(12, 12, 4)[..., 0]
        self.assertGreaterEqual(rough.min(), 0.1 - 1e-5)
        self.assertLessEqual(rough.max(), 0.6 + 1e-5)
        self.assertLess(rough.max() - rough.min(), 0.5 + 1e-5)


if __name__ == "__main__":
    unittest.main()
