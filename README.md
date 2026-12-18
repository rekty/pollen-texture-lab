# Pollen Texture Lab

[![Made with pollinations.ai](https://raw.githubusercontent.com/pollinations/pollinations/main/packages/ui/src/brand/badge-made-with.svg)](https://pollinations.ai/?ref=badge)

A Blender extension that turns one prompt into a ready-to-render PBR material on
the selected mesh. Sign in with Pollinations (device flow), describe the surface
you need, and the add-on generates a seamless texture in the background and
builds a Principled BSDF material with **Base Color**, **Normal** and
**Roughness** maps.

![Pollen Texture Lab in Blender 4.5 with two generated materials](docs/screenshot.png)

## Install

Needs **Blender 4.2 or newer** (tested on 4.5.4).

### From the built extension (recommended)

1. Download `pollen_texture_lab-0.1.0.zip` from the
   [latest release](https://github.com/rekty/pollen-texture-lab/releases/latest)
   (or build it yourself, below).
2. In Blender open **Edit → Preferences → Add-ons** (or **Get Extensions**).
3. Open the **⌄** menu in the top right and choose **Install from Disk…**.
4. Pick the `.zip`. **Pollen Texture Lab** is enabled and a **Pollen** tab
   appears in the 3D Viewport sidebar (press `N`).

### Build it yourself

```bash
blender --command extension build --source-dir . --output-dir dist
# writes dist/pollen_texture_lab-0.1.0.zip
```

## Complete workflow in Blender

1. Select a mesh (for example the default cube) and press `N` in the 3D
   Viewport, then open the **Pollen** tab.
2. Press **Sign in with Pollinations**. A short code appears in the panel and
   the approval page opens in your browser (`enter.pollinations.ai/device`).
   Approve it once; the key is stored in Blender's user config folder (never in
   the `.blend` file) and can be removed with **Sign out**.
3. Type a prompt, e.g. *weathered volcanic basalt with pale lichen and moss
   veins*. Pick a free model from the menu (the list is loaded live from
   `gen.pollinations.ai/models`, with the price per image shown).
4. Press **Generate PBR Texture**. The panel shows progress and the status line
   at the bottom reports the material, seed and resolution. Blender stays
   responsive while the request runs on a worker thread.
5. The new material is applied to every face of the selected object. Its node
   tree has the generated image as Base Color, a tiled normal map derived from
   the texture's brightness (wrapped Sobel filter, no seam), a roughness map,
   and a Mapping node driven by **UV Scale**.
6. Open **Material controls** to tune **Relief**, **UV Scale**, **Min/Max
   Roughness**, choose 512–1536 px, or fix a seed to reproduce a texture.

Every generation is paid from **your own** Pollinations balance (Quest credit
works with the free models listed). The cost shown in the panel is the live
per-image price, from $0.002 to about $0.03 depending on the model.

## Models

Free image models are fetched from `GET https://gen.pollinations.ai/models`
(the extension filters for `paid_only: false`, flat price per image, text to
image) and sorted by price. Built-in fallback list:

| Model | Price / image |
|---|---|
| `black-forest-labs/flux.1-schnell` | $0.002 |
| `tongyi-mai/z-image-turbo` | $0.004 |
| `openmoss/moss-image` | $0.004 |
| `black-forest-labs/flux.2-klein-4b` | $0.005 |
| `black-forest-labs/flux.1.1-pro` | $0.03 |

Images come from `GET https://gen.pollinations.ai/image/{prompt}` with
`Authorization: Bearer <key>` plus `model`, `width`, `height` and `seed`.

## How it works

| File | Role |
|---|---|
| `pollinations.py` | Standard-library client: device-flow sign in (`POST /api/device/code`, poll `/api/device/token`), model catalogue, `GET /image/{prompt}` with bearer key and readable error messages. No `bpy`, so it runs in a worker thread and in plain-Python tests. |
| `__init__.py` | Blender UI: `Pollen` sidebar panel, sign-in/generate/refresh operators, worker threads, a `bpy.app.timers` pump that moves events back to the main thread, settings in `scene.pollen`, token in Blender's config folder. |
| `maps.py` | Pure NumPy derivation of the normal map (wrapped Sobel gradients of luminance) and roughness map (bright = polished, dark = rough) from the generated albedo. |
| `materials.py` | Builds the Principled BSDF node tree, packs the three images, optionally assigns the material to the selected mesh, adds a UV Map node if the mesh has no UVs. |
| `tests/` | 18 offline unit tests for the client, URL/prompt building, device-flow polling, catalogue filtering and map derivation. |
| `docs/` | Real Blender screenshot, demo render and the vendored “Made with pollinations.ai” badge. |

## Demo scene

`docs/demo-render.png` is a real Cycles/Eevee render of the demo scene built
headlessly with the extension: two generated textures (weathered basalt on a
beveled cube, blue ceramic with copper flowers on a sphere), each producing its
own PBR material. The screenshot above is the Blender 4.5.4 window with the
add-on panel open and 11 live free image models loaded.

## Tests

```bash
python -m unittest discover -s tests -v
```

The extension is **GPL-3.0-or-later**, the licence Blender add-ons use (see
`LICENSE`).
