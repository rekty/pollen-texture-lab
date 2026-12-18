"""Pollen Texture Lab — prompt to PBR material for Blender.

Sign in with Pollinations (device flow) so requests are paid from your own
balance, describe a texture, and the extension generates it in the background
and builds a Principled material (base colour, derived normal and roughness
maps) on the selected mesh.
"""

from __future__ import annotations

import json
import os
import queue
import random
import threading
import time
import webbrowser

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Menu, Operator, Panel, PropertyGroup

from . import materials
from .pollinations import (
    DEFAULT_MODELS,
    PollinationsError,
    SIZES,
    build_prompt,
    fetch_free_image_models,
    generate_image,
    poll_device_token,
    request_device_code,
)

_TOKEN_FILE = "pollen_texture_lab.json"
_JOB_QUEUE: "queue.Queue[tuple[str, object]]" = queue.Queue()
_STATE = {
    "busy": False,
    "timer_on": False,
    "models_refreshing": False,
    "models_live": False,
    "models_error": "",
}
_AUTH = {"state": "idle", "session": 0, "user_code": "", "verify_url": "", "error": ""}
_MODELS: list[dict] = [dict(item) for item in DEFAULT_MODELS]


# ── Token storage (Blender user config, never the .blend file) ──────────────


def _token_file() -> str:
    return bpy.utils.user_resource("CONFIG", path=_TOKEN_FILE)


def get_token() -> str:
    """The user's key: env override for tests, else the signed-in token."""
    env_token = (os.environ.get("POLLEN_TEXTURE_LAB_API_KEY") or "").strip()
    if env_token.startswith("sk_"):
        return env_token
    try:
        with open(_token_file(), encoding="utf-8") as stream:
            token = (json.load(stream).get("api_key") or "").strip()
    except (OSError, ValueError, AttributeError):
        return ""
    return token if token.startswith("sk_") else ""


def _save_token(token: str) -> None:
    path = _token_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        json.dump({"api_key": token}, stream)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _clear_token() -> None:
    try:
        os.remove(_token_file())
    except OSError:
        pass


# ── Status + main-thread event pump ─────────────────────────────────────────


def _tag_redraw() -> None:
    try:
        window_manager = bpy.context.window_manager
        for window in window_manager.windows:
            for area in window.screen.areas:
                area.tag_redraw()
    except Exception:
        pass


def _set_status(text: str, level: str = "NONE") -> None:
    try:
        settings = bpy.context.scene.pollen
        settings.status = text
        settings.status_level = level
    except Exception:
        pass
    _tag_redraw()


def _ensure_timer() -> None:
    try:
        if not bpy.app.timers.is_registered(_drain_events):
            bpy.app.timers.register(_drain_events, first_interval=0.15, persistent=True)
        _STATE["timer_on"] = True
    except Exception:
        pass


def _handle_event(kind: str, payload: object) -> None:
    global _MODELS
    if kind == "status":
        _set_status(str(payload), "INFO")
    elif kind == "auth_code":
        info = payload if isinstance(payload, dict) else {}
        _AUTH.update(
            state="waiting",
            user_code=str(info.get("user_code") or ""),
            verify_url=str(info.get("url") or ""),
            error="",
        )
        _set_status("Waiting for you to approve the sign-in in your browser…", "INFO")
        _tag_redraw()
    elif kind == "auth_token":
        _save_token(str(payload))
        _AUTH.update(state="idle", user_code="", verify_url="", error="")
        _set_status("Signed in with Pollinations.", "INFO")
    elif kind == "auth_error":
        _AUTH.update(state="error", error=str(payload), user_code="", verify_url="")
        _set_status(str(payload), "ERROR")
    elif kind == "models":
        models = payload if isinstance(payload, list) else []
        _STATE["models_refreshing"] = False
        if models:
            _MODELS = models
            _STATE["models_live"] = True
            _STATE["models_error"] = ""
            # The model choice is stored by id, so a refresh keeps it when the
            # model is still offered; otherwise fall back to the cheapest one.
            try:
                settings = bpy.context.scene.pollen
                if not any(item["id"] == settings.model for item in models):
                    settings.model = models[0]["id"]
            except Exception:
                pass
            _set_status(f"Loaded {len(models)} free image models.", "INFO")
        else:
            _STATE["models_error"] = "No free image models were returned."
            _set_status("No free image models were returned; using the built-in list.", "ERROR")
    elif kind == "models_error":
        _STATE["models_refreshing"] = False
        _STATE["models_error"] = str(payload)
        _set_status(f"Could not load models: {payload}", "ERROR")
    elif kind == "done":
        _finish_material(payload if isinstance(payload, dict) else {})
    elif kind == "error":
        _STATE["busy"] = False
        _set_status(str(payload), "ERROR")


def _drain_events():
    """Timer: move results from worker threads onto the main thread."""
    try:
        while True:
            kind, payload = _JOB_QUEUE.get_nowait()
            try:
                _handle_event(kind, payload)
            except Exception as exc:  # keep the timer alive on surprises
                _STATE["busy"] = False
                _set_status(f"Unexpected error: {exc}", "ERROR")
    except queue.Empty:
        pass
    active = (
        _STATE["busy"]
        or _AUTH["state"] in ("pending", "waiting")
        or _STATE["models_refreshing"]
    )
    if active:
        return 0.2
    _STATE["timer_on"] = False
    return None


def _finish_material(payload: dict) -> None:
    result = materials.build_material(
        bpy.context,
        payload["data"],
        payload["ext"],
        payload["prompt"],
        model=payload["model"],
        seed=payload["seed"],
        relief=payload["relief"],
        uv_scale=payload["uv_scale"],
        rough_min=payload["rough_min"],
        rough_max=payload["rough_max"],
        assign=payload["assign"],
    )
    _STATE["busy"] = False
    try:
        bpy.context.scene.pollen.last_seed = int(payload["seed"])
    except Exception:
        pass
    material_name = result["material"].name
    target = result.get("object")
    if target is not None:
        headline = f"Applied '{material_name}' to {target.name}"
    elif payload.get("assign"):
        headline = f"Created '{material_name}' (no mesh was active, so it is unassigned)"
    else:
        headline = f"Created '{material_name}' (not assigned)"
    parts = [headline, f"seed {payload['seed']}", f"{result['width']}×{result['height']}"]
    if target is not None and not result.get("has_uv"):
        parts.append("no UV map on this mesh")
    _set_status(" · ".join(parts), "INFO")
    if not bpy.app.background:
        try:
            bpy.ops.ed.undo_push(message="Pollen Texture")
        except Exception:
            pass


# ── Worker threads (no bpy calls here) ──────────────────────────────────────


def _auth_worker(session: int) -> None:
    try:
        data = request_device_code()
        if _AUTH["session"] != session:
            return
        _JOB_QUEUE.put(
            (
                "auth_code",
                {
                    "user_code": data.get("user_code", ""),
                    "url": data.get("verification_uri_complete") or data.get("verification_uri", ""),
                },
            )
        )
        device_code = data["device_code"]
        try:
            interval = max(1.0, min(float(data.get("interval") or 5), 15.0))
        except (TypeError, ValueError):
            interval = 5.0
        deadline = time.time() + float(data.get("expires_in") or 1800)
        while time.time() < deadline and _AUTH["session"] == session:
            time.sleep(interval)
            if _AUTH["session"] != session:
                return
            token = poll_device_token(device_code)
            if token:
                if _AUTH["session"] == session:
                    _JOB_QUEUE.put(("auth_token", token))
                return
        if _AUTH["session"] == session:
            _JOB_QUEUE.put(("auth_error", "Timed out waiting for approval. Please try again."))
    except PollinationsError as exc:
        if _AUTH["session"] == session:
            _JOB_QUEUE.put(("auth_error", str(exc)))
    except Exception as exc:
        if _AUTH["session"] == session:
            _JOB_QUEUE.put(("auth_error", f"Sign-in failed: {exc}"))


def _generate_worker(args: dict) -> None:
    try:
        _JOB_QUEUE.put(("status", "Contacting Pollinations…"))
        data, ext = generate_image(
            args["token"],
            args["prompt"],
            model=args["model"],
            width=args["size"],
            height=args["size"],
            seed=args["seed"],
        )
        _JOB_QUEUE.put(
            (
                "status",
                f"Texture received ({max(1, len(data) // 1024)} KB). Building the PBR material…",
            )
        )
        _JOB_QUEUE.put(("done", {**args, "data": data, "ext": ext}))
    except PollinationsError as exc:
        _JOB_QUEUE.put(("error", str(exc)))
    except Exception as exc:
        _JOB_QUEUE.put(("error", f"Unexpected error: {exc}"))


def _models_worker() -> None:
    try:
        _JOB_QUEUE.put(("models", fetch_free_image_models()))
    except PollinationsError as exc:
        _JOB_QUEUE.put(("models_error", str(exc)))
    except Exception as exc:
        _JOB_QUEUE.put(("models_error", f"Unexpected error: {exc}"))


# ── Settings ────────────────────────────────────────────────────────────────


def _model_label(model_id: str) -> str:
    for item in _MODELS:
        if item["id"] == model_id:
            return item["label"]
    for item in DEFAULT_MODELS:
        if item["id"] == model_id:
            return item["label"]
    return model_id or "Choose a model"


def _price_for(model_id: str) -> float | None:
    for item in _MODELS:
        if item["id"] == model_id:
            return item.get("price")
    return None


def _format_price(price: float | None) -> str:
    if price is None:
        return ""
    text = f"${price:.4f}".rstrip("0")
    if text.endswith("."):
        text += "00"
    elif len(text.split(".")[-1]) < 3 and price < 0.01:
        text = f"${price:.4f}"
    return text


class PollenSettings(PropertyGroup):
    prompt: StringProperty(
        name="Prompt",
        description="What the texture shows, e.g. 'weathered basalt rock with lichen'",
        default="weathered volcanic basalt with pale lichen and moss veins",
        maxlen=2000,
    )
    model: StringProperty(
        name="Model",
        description="Free Pollinations image model id; quest credit can pay for these",
        default=DEFAULT_MODELS[0]["id"],
    )
    size: EnumProperty(
        name="Size",
        description="Square texture size in pixels",
        items=[
            ("512", "512 px", "Quicker drafts"),
            ("768", "768 px", "Middle size"),
            ("1024", "1024 px", "Default texture size"),
            ("1536", "1536 px", "Large, for close-ups"),
        ],
        default="1024",
    )
    seed: IntProperty(
        name="Seed",
        description="0 picks a random seed (a new image every run)",
        default=0,
        min=0,
        max=2147483647,
    )
    relief: FloatProperty(
        name="Relief",
        description="Normal-map strength derived from the texture's brightness",
        default=1.0,
        min=0.0,
        max=3.0,
        soft_max=2.0,
    )
    uv_scale: FloatProperty(
        name="UV Scale",
        description="Tiling of the maps across the object's UVs",
        default=1.0,
        min=0.05,
        max=50.0,
    )
    rough_min: FloatProperty(
        name="Min Roughness",
        description="Roughness of the brightest painted areas",
        default=0.25,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )
    rough_max: FloatProperty(
        name="Max Roughness",
        description="Roughness of the darkest painted areas",
        default=0.9,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )
    append_style: BoolProperty(
        name="Add texture style to prompt",
        description="Append 'seamless tileable PBR texture, top-down, flat even lighting'",
        default=True,
    )
    assign_to_object: BoolProperty(
        name="Apply to selected object",
        description="Add the new material to the active mesh and assign it to all faces",
        default=True,
    )
    show_advanced: BoolProperty(
        name="Material controls",
        description="Show the relief, UV scale and roughness controls",
        default=False,
    )
    status: StringProperty(name="Status", default="", options={"SKIP_SAVE"})
    status_level: StringProperty(name="Status level", default="NONE", options={"SKIP_SAVE"})
    last_seed: IntProperty(name="Last seed", default=0, min=0, options={"SKIP_SAVE"})


# ── Operators ───────────────────────────────────────────────────────────────


class POLLEN_OT_sign_in(Operator):
    bl_idname = "pollen.sign_in"
    bl_label = "Sign in with Pollinations"
    bl_description = "Open a device sign-in: approve the code in your browser, then this panel finishes on its own"
    bl_options = {"REGISTER"}

    def execute(self, context):
        if get_token():
            self.report({"INFO"}, "Already signed in with Pollinations.")
            return {"CANCELLED"}
        if _AUTH["state"] in ("pending", "waiting"):
            return {"CANCELLED"}
        _AUTH["session"] += 1
        session = _AUTH["session"]
        _AUTH.update(state="pending", user_code="", verify_url="", error="")
        _set_status("Requesting a sign-in code…", "INFO")
        threading.Thread(target=_auth_worker, args=(session,), daemon=True).start()
        _ensure_timer()
        return {"FINISHED"}


class POLLEN_OT_open_verify(Operator):
    bl_idname = "pollen.open_verify"
    bl_label = "Open sign-in page"
    bl_description = "Open the Pollinations device approval page in your browser"

    def execute(self, context):
        url = _AUTH.get("verify_url") or ""
        if not url:
            self.report({"ERROR"}, "No sign-in page yet. Press Sign in first.")
            return {"CANCELLED"}
        try:
            webbrowser.open(url)
        except Exception:
            self.report({"ERROR"}, f"Could not open the browser. Open this link: {url}")
            return {"CANCELLED"}
        return {"FINISHED"}


class POLLEN_OT_cancel_sign_in(Operator):
    bl_idname = "pollen.cancel_sign_in"
    bl_label = "Cancel sign in"
    bl_description = "Stop waiting for the Pollinations sign-in approval"

    def execute(self, context):
        _AUTH["session"] += 1
        _AUTH.update(state="idle", user_code="", verify_url="", error="")
        _set_status("Sign-in cancelled.", "NONE")
        _tag_redraw()
        return {"FINISHED"}


class POLLEN_OT_sign_out(Operator):
    bl_idname = "pollen.sign_out"
    bl_label = "Sign out"
    bl_description = "Forget the Pollinations key stored by this extension"

    def execute(self, context):
        _AUTH["session"] += 1
        _AUTH.update(state="idle", user_code="", verify_url="", error="")
        _clear_token()
        _set_status("Signed out. The key was removed from this computer.", "NONE")
        _tag_redraw()
        return {"FINISHED"}


class POLLEN_MT_model(Menu):
    bl_idname = "POLLEN_MT_model"
    bl_label = "Choose Model"

    def draw(self, context):
        layout = self.layout
        current = context.scene.pollen.model
        for item in _MODELS:
            op = layout.operator(
                "pollen.set_model",
                text=item["label"],
                icon="CHECKMARK" if item["id"] == current else "NONE",
            )
            op.model_id = item["id"]


class POLLEN_OT_set_model(Operator):
    bl_idname = "pollen.set_model"
    bl_label = "Set Model"
    bl_description = "Use this free image model for the next texture"
    bl_options = {"INTERNAL"}

    model_id: StringProperty()

    def execute(self, context):
        if any(item["id"] == self.model_id for item in _MODELS):
            context.scene.pollen.model = self.model_id
            _tag_redraw()
        return {"FINISHED"}


class POLLEN_OT_refresh_models(Operator):
    bl_idname = "pollen.refresh_models"
    bl_label = "Refresh models"
    bl_description = "Reload the free image models from gen.pollinations.ai/models"

    def execute(self, context):
        if _STATE["models_refreshing"]:
            return {"CANCELLED"}
        _STATE["models_refreshing"] = True
        _set_status("Loading free image models…", "INFO")
        threading.Thread(target=_models_worker, daemon=True).start()
        _ensure_timer()
        return {"FINISHED"}


class POLLEN_OT_generate_texture(Operator):
    bl_idname = "pollen.generate_texture"
    bl_label = "Generate PBR Texture"
    bl_description = "Generate a texture with Pollinations and build a Principled material on the selected mesh"
    bl_options = {"REGISTER"}

    def execute(self, context):
        settings = context.scene.pollen
        token = get_token()
        if not token:
            self.report({"ERROR"}, "Sign in with Pollinations first.")
            return {"CANCELLED"}
        if _STATE["busy"]:
            self.report({"WARNING"}, "A texture is already being generated.")
            return {"CANCELLED"}
        prompt = (settings.prompt or "").strip()
        if not prompt:
            self.report({"ERROR"}, "Enter a prompt first.")
            return {"CANCELLED"}
        obj = context.active_object
        if settings.assign_to_object and (obj is None or obj.type != "MESH"):
            self.report({"ERROR"}, "Select a mesh object first (or turn off 'Apply to selected object').")
            return {"CANCELLED"}

        size = int(settings.size)
        seed = settings.seed if settings.seed > 0 else random.randint(1, 2147483647)
        args = {
            "token": token,
            "prompt": build_prompt(prompt, settings.append_style),
            "model": settings.model,
            "size": size,
            "seed": seed,
            "assign": bool(settings.assign_to_object),
            "relief": float(settings.relief),
            "uv_scale": float(settings.uv_scale),
            "rough_min": float(settings.rough_min),
            "rough_max": float(settings.rough_max),
        }
        _STATE["busy"] = True
        _set_status(f"Generating a {size}×{size} texture…", "INFO")
        threading.Thread(target=_generate_worker, args=(args,), daemon=True).start()
        _ensure_timer()
        return {"FINISHED"}


# ── Panel ───────────────────────────────────────────────────────────────────


class VIEW3D_PT_pollen_texture_lab(Panel):
    bl_label = "Pollen Texture Lab"
    bl_idname = "VIEW3D_PT_pollen_texture_lab"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Pollen"

    def draw(self, context):
        layout = self.layout
        settings = context.scene.pollen
        signed_in = bool(get_token())

        if not signed_in:
            box = layout.box()
            state = _AUTH["state"]
            if state == "waiting":
                col = box.column(align=True)
                col.label(text="Approve this code online:", icon="INFO")
                row = col.row()
                row.alignment = "CENTER"
                row.label(text=f"Code: {_AUTH['user_code'] or '…'}")
                col.operator("pollen.open_verify", icon="WORLD", text="Open sign-in page")
                col.operator("pollen.cancel_sign_in", icon="CANCEL", text="Cancel")
                col.label(text="This panel updates on its own.", icon="TIME")
            elif state == "pending":
                box.label(text="Requesting a sign-in code…", icon="TIME")
            else:
                box.label(text="Use your own Pollinations balance.", icon="USER")
                box.label(text="Quest credit works with free models.")
                box.operator("pollen.sign_in", icon="USER", text="Sign in with Pollinations")
                if state == "error" and _AUTH.get("error"):
                    alert = box.row()
                    alert.alert = True
                    alert.label(text=_AUTH["error"])
            layout.separator()

        if signed_in:
            row = layout.row(align=True)
            row.label(text="Signed in", icon="CHECKMARK")
            row.operator("pollen.sign_out", text="Sign out", emboss=False)
        else:
            layout.label(text="Not signed in", icon="X")

        col = layout.column(align=True)
        col.enabled = signed_in and not _STATE["busy"]
        col.prop(settings, "prompt", text="Prompt")

        row = layout.row(align=True)
        row.enabled = signed_in and not _STATE["busy"]
        row.menu("POLLEN_MT_model", text=_model_label(settings.model))
        row.operator("pollen.refresh_models", text="", icon="FILE_REFRESH")

        price = _format_price(_price_for(settings.model))
        if _STATE["models_live"]:
            layout.label(text=f"{len(_MODELS)} free image models (live)", icon="INFO")
        else:
            layout.label(text="Free image models (built-in list)", icon="INFO")
        if price:
            layout.label(text=f"About {price} per texture")

        row = layout.row(align=True)
        row.enabled = signed_in and not _STATE["busy"]
        row.prop(settings, "size", text="Size")
        row.prop(settings, "seed", text="Seed")

        col = layout.column(align=True)
        col.enabled = signed_in and not _STATE["busy"]
        col.prop(settings, "append_style")
        col.prop(settings, "assign_to_object")

        box = layout.box()
        box.enabled = signed_in and not _STATE["busy"]
        row = box.row()
        row.prop(
            settings,
            "show_advanced",
            text="Material controls",
            icon="TRIA_DOWN" if settings.show_advanced else "TRIA_RIGHT",
            emboss=False,
        )
        if settings.show_advanced:
            col = box.column(align=True)
            col.prop(settings, "relief")
            col.prop(settings, "uv_scale")
            col.prop(settings, "rough_min")
            col.prop(settings, "rough_max")

        row = layout.row()
        row.scale_y = 1.4
        row.enabled = signed_in and not _STATE["busy"]
        label = "Generate PBR Texture"
        if price:
            label += f" · {price}"
        row.operator("pollen.generate_texture", icon="TEXTURE", text=label)

        status = settings.status or ""
        if status:
            icon = "ERROR" if settings.status_level == "ERROR" else "INFO"
            if _STATE["busy"]:
                icon = "TIME"
            col = layout.column(align=True)
            # Wrap long status text so it stays inside the panel.
            for index, line in enumerate(_wrap(status, 38)):
                if index == 0:
                    col.label(text=line, icon=icon)
                else:
                    col.label(text=line)


def _wrap(text: str, width: int) -> list[str]:
    words = str(text).split()
    lines: list[str] = []
    current = ""
    for word in words:
        if not current:
            current = word
        elif len(current) + 1 + len(word) <= width:
            current += " " + word
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


# ── Registration ────────────────────────────────────────────────────────────


CLASSES = (
    PollenSettings,
    POLLEN_MT_model,
    POLLEN_OT_set_model,
    POLLEN_OT_sign_in,
    POLLEN_OT_open_verify,
    POLLEN_OT_cancel_sign_in,
    POLLEN_OT_sign_out,
    POLLEN_OT_refresh_models,
    POLLEN_OT_generate_texture,
    VIEW3D_PT_pollen_texture_lab,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.pollen = PointerProperty(type=PollenSettings)


def unregister() -> None:
    _AUTH["session"] += 1
    try:
        if bpy.app.timers.is_registered(_drain_events):
            bpy.app.timers.unregister(_drain_events)
    except Exception:
        pass
    try:
        del bpy.types.Scene.pollen
    except Exception:
        pass
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
