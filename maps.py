"""Derive PBR helper maps from a generated albedo texture.

Pure numpy, no bpy, so it can be unit-tested with plain Python. The albedo
stays the artist's generated image; the normal and roughness maps are a
heuristic pass over its luminance (Sobel normals + a smooth-to-rough ramp)
so one image becomes a usable Principled material right away.
"""

from __future__ import annotations

import numpy as np


def _wrap_shift(array: np.ndarray, dy: int, dx: int) -> np.ndarray:
    """Shift with wrap-around, so tiled textures have no seam at the edges."""
    return np.roll(np.roll(array, dy, axis=0), dx, axis=1)


def derive_maps(
    rgba: np.ndarray,
    width: int,
    height: int,
    *,
    relief: float = 1.0,
    rough_min: float = 0.25,
    rough_max: float = 0.9,
) -> dict[str, np.ndarray]:
    """Build normal and roughness RGBA float arrays from albedo pixels.

    `rgba` is the Blender `image.pixels` layout: width * height * 4 floats,
    bottom row first. Returns {"normal": float32[N,4], "roughness": float32[N,4]}.
    """
    pixels = np.asarray(rgba, dtype=np.float32).reshape(height, width, 4)
    r, g, b = pixels[..., 0], pixels[..., 1], pixels[..., 2]
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b

    lo, hi = np.percentile(lum, [2.0, 98.0])
    span = float(hi - lo)
    rel = np.clip((lum - lo) / span, 0.0, 1.0) if span > 1e-6 else np.zeros_like(lum)

    # Sobel gradients over the wrapped height field.
    left = _wrap_shift(rel, 0, -1)
    right = _wrap_shift(rel, 0, 1)
    up = _wrap_shift(rel, -1, 0)
    down = _wrap_shift(rel, 1, 0)
    up_left = _wrap_shift(rel, -1, -1)
    up_right = _wrap_shift(rel, -1, 1)
    down_left = _wrap_shift(rel, 1, -1)
    down_right = _wrap_shift(rel, 1, 1)

    gx = (up_left + 2.0 * left + down_left) - (up_right + 2.0 * right + down_right)
    gy = (up_left + 2.0 * up + up_right) - (down_left + 2.0 * down + down_right)

    # A little gain makes a painted texture read as relief at default 1.0.
    strength = max(0.0, float(relief)) * 4.0
    nx = -gx * strength
    ny = gy * strength
    nz = np.ones_like(nx)
    length = np.sqrt(nx * nx + ny * ny + nz * nz)
    normal = np.stack(
        (nx / length * 0.5 + 0.5, ny / length * 0.5 + 0.5, nz / length * 0.5 + 0.5),
        axis=-1,
    )

    # Bright painted areas read as smoother (polished), dark recesses as rough.
    rmin = float(np.clip(rough_min, 0.0, 1.0))
    rmax = float(np.clip(rough_max, rmin, 1.0))
    rough = rmax - (rmax - rmin) * rel

    def pack(rgb: np.ndarray) -> np.ndarray:
        out = np.empty((height, width, 4), dtype=np.float32)
        out[..., :3] = rgb
        out[..., 3] = 1.0
        return out.reshape(-1)

    return {"normal": pack(normal), "roughness": pack(np.repeat(rough[..., None], 3, axis=-1))}


def roughness_at(rel: float, rough_min: float, rough_max: float) -> float:
    """Roughness for a normalized luminance value in [0, 1] (for tests/docs)."""
    rmin = float(np.clip(rough_min, 0.0, 1.0))
    rmax = float(np.clip(rough_max, rmin, 1.0))
    return rmax - (rmax - rmin) * float(np.clip(rel, 0.0, 1.0))
