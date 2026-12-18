"""Blender side: turned the generated image into packed images and a material."""

from __future__ import annotations

import os
import tempfile

import bpy
import numpy as np

from .maps import derive_maps


def slug_from_prompt(prompt: str, words: int = 3) -> str:
    """A short readable name for datablocks, e.g. 'Weathered Basalt Lichen'."""
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in prompt)
    parts = [part for part in cleaned.split() if part and part not in {"a", "an", "the", "of", "with"}]
    if not parts:
        return "Texture"
    return " ".join(part.capitalize() for part in parts[:words])


def _load_base_image(name: str, data: bytes, ext: str) -> bpy.types.Image:
    """Write the bytes once, load them as a packed Blender image."""
    handle, path = tempfile.mkstemp(prefix="pollen_", suffix=f".{ext}")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        image = bpy.data.images.load(path, check_existing=False)
        # Pack while the file still exists: the .blend keeps its own copy and
        # the temporary file can be removed right after.
        image.pack()
        image.name = name
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return image


def _image_from_pixels(name: str, pixels: np.ndarray, width: int, height: int) -> bpy.types.Image:
    image = bpy.data.images.new(name, width=width, height=height, alpha=False, float_buffer=False)
    image.colorspace_settings.name = "Non-Color"
    image.pixels.foreach_set(np.ascontiguousarray(pixels, dtype=np.float32))
    image.pack()
    return image


def build_material(
    context: bpy.types.Context,
    data: bytes,
    ext: str,
    prompt: str,
    *,
    model: str,
    seed: int,
    relief: float = 1.0,
    uv_scale: float = 1.0,
    rough_min: float = 0.25,
    rough_max: float = 0.9,
    assign: bool = True,
) -> dict:
    """Create base/normal/roughness images and a Principled material.

    Returns a summary dict: material, images, object, width, height, has_uv.
    """
    slug = slug_from_prompt(prompt)
    suffix = f"{slug} {seed}"

    base_image = _load_base_image(f"Pollen {suffix} BaseColor", data, ext)
    width, height = int(base_image.size[0]), int(base_image.size[1])
    if width < 1 or height < 1:
        raise RuntimeError("The downloaded file is not an image Blender can read.")

    pixels = np.empty(width * height * 4, dtype=np.float32)
    base_image.pixels.foreach_get(pixels)
    maps = derive_maps(
        pixels, width, height, relief=relief, rough_min=rough_min, rough_max=rough_max
    )
    normal_image = _image_from_pixels(
        f"Pollen {suffix} Normal", maps["normal"], width, height
    )
    roughness_image = _image_from_pixels(
        f"Pollen {suffix} Roughness", maps["roughness"], width, height
    )

    material = bpy.data.materials.new(name=f"Pollen {suffix}")
    material.use_nodes = True
    material["pollen_prompt"] = prompt
    material["pollen_model"] = model
    material["pollen_seed"] = int(seed)

    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()

    output = nodes.new("ShaderNodeOutputMaterial")
    output.location = (620, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (280, 0)

    coords = nodes.new("ShaderNodeTexCoord")
    coords.location = (-900, 0)
    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (-700, 0)
    mapping.label = "UV Scale"
    mapping.inputs["Scale"].default_value = (float(uv_scale), float(uv_scale), 1.0)
    links.new(coords.outputs["UV"], mapping.inputs["Vector"])

    def add_texture(image: bpy.types.Image, label: str, y: float):
        node = nodes.new("ShaderNodeTexImage")
        node.image = image
        node.label = label
        node.location = (-420, y)
        links.new(mapping.outputs["Vector"], node.inputs["Vector"])
        return node

    base_node = add_texture(base_image, "Base Color", 280)
    normal_node = add_texture(normal_image, "Normal (derived)", -60)
    rough_node = add_texture(roughness_image, "Roughness (derived)", -360)

    normal_map = nodes.new("ShaderNodeNormalMap")
    normal_map.location = (-100, -60)
    normal_map.inputs["Strength"].default_value = 1.0

    links.new(base_node.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(normal_node.outputs["Color"], normal_map.inputs["Color"])
    links.new(normal_map.outputs["Normal"], bsdf.inputs["Normal"])
    links.new(rough_node.outputs["Color"], bsdf.inputs["Roughness"])
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])

    target = None
    has_uv = False
    if assign:
        obj = context.active_object
        if obj is not None and obj.type == "MESH":
            mesh = obj.data
            has_uv = bool(mesh.uv_layers)
            mesh.materials.append(material)
            slot = len(mesh.materials) - 1
            for polygon in mesh.polygons:
                polygon.material_index = slot
            target = obj

    return {
        "material": material,
        "images": {
            "base": base_image,
            "normal": normal_image,
            "roughness": roughness_image,
        },
        "object": target,
        "width": width,
        "height": height,
        "has_uv": has_uv,
    }
