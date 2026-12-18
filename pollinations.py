"""Small Pollinations API client for Pollen Texture Lab.

Only the Python standard library is used, so this module can be imported and
tested outside Blender. It covers the three calls the extension needs:

* device-flow sign in (enter.pollinations.ai) so users spend their own balance,
* image generation (gen.pollinations.ai) with a bearer key,
* the public model catalogue, to list free image models.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API_BASE = "https://gen.pollinations.ai"
ENTER_BASE = "https://enter.pollinations.ai"
USER_AGENT = "PollenTextureLab/0.1.0 (Blender extension; +https://github.com/rekty/pollen-texture-lab)"

TEXTURE_STYLE_SUFFIX = (
    "seamless tileable PBR texture, top-down orthographic view, flat even "
    "lighting, no shadows, no border, no vignette, fills the whole frame, "
    "high detail"
)

# Built-in fallback list (free image models, flat price per image, USD) when
# the live catalogue cannot be reached. The extension refreshes this from
# /models, which is the source of truth.
DEFAULT_MODELS: list[dict[str, Any]] = [
    {
        "id": "black-forest-labs/flux.1-schnell",
        "label": "flux.1-schnell · $0.002/img",
        "price": 0.002,
    },
    {
        "id": "tongyi-mai/z-image-turbo",
        "label": "z-image-turbo · $0.004/img",
        "price": 0.004,
    },
    {
        "id": "openmoss/moss-image",
        "label": "moss-image · $0.004/img",
        "price": 0.004,
    },
    {
        "id": "black-forest-labs/flux.2-klein-4b",
        "label": "flux.2-klein-4b · $0.005/img",
        "price": 0.005,
    },
    {
        "id": "black-forest-labs/flux.1.1-pro",
        "label": "flux.1.1-pro · $0.03/img",
        "price": 0.03,
    },
]

# Size choices (square textures). 1536 is within the 2,359,296 px cap of
# z-image-turbo and flux.2-klein-4b.
SIZES = (512, 768, 1024, 1536)


class PollinationsError(Exception):
    """An error worth showing to the user, with the HTTP status if any."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


def _error_message(body: bytes) -> str:
    """Pull a readable message out of a Pollinations error body."""
    text = body.decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except ValueError:
        return text[:300] or "empty response"
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code") or err
        else:
            msg = err or data.get("message") or text
        return str(msg)[:300]
    return text[:300]


def _request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 30,
) -> tuple[int, dict[str, str], bytes]:
    all_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        all_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        all_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=all_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:  # pragma: no cover - defensive
            pass
        code = None
        try:
            parsed = json.loads(body.decode("utf-8"))
            err = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(err, dict):
                code = err.get("code")
            elif isinstance(err, str):
                code = err
        except (ValueError, AttributeError):
            pass
        raise PollinationsError(_error_message(body), status=exc.code, code=code) from None
    except urllib.error.URLError as exc:
        raise PollinationsError(f"Network error: {exc.reason}") from None
    except TimeoutError:
        raise PollinationsError("The request timed out. Please try again.") from None


def _json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:
        raise PollinationsError("Unexpected non-JSON response from Pollinations") from None


# ── Device-flow sign in (for desktop apps and extensions) ───────────────────


def request_device_code(
    *,
    client_id: str | None = None,
    scope: str = "profile usage",
    models: str = "image",
    budget: int = 5,
    expiry: int = 7,
) -> dict[str, Any]:
    """Start a device-flow sign in. Returns the device code and user code."""
    payload: dict[str, Any] = {
        "scope": scope,
        "models": models,
        "budget": budget,
        "expiry": expiry,
    }
    if client_id:
        payload["client_id"] = client_id
    _, _, body = _request(f"{ENTER_BASE}/api/device/code", method="POST", payload=payload)
    data = _json(body)
    if not isinstance(data, dict) or not data.get("device_code") or not data.get("user_code"):
        raise PollinationsError("Pollinations did not return a device code")
    return data


def poll_device_token(device_code: str) -> str | None:
    """Poll once for the key. Returns the sk_ token, or None while pending."""
    try:
        _, _, body = _request(
            f"{ENTER_BASE}/api/device/token",
            method="POST",
            payload={"device_code": device_code},
        )
    except PollinationsError as exc:
        # RFC 8628 device errors use 400 + {"error": "authorization_pending"}.
        if exc.code in ("authorization_pending", "slow_down"):
            return None
        if exc.code in ("expired_token", "access_denied"):
            raise PollinationsError(
                "Sign-in was denied or the code expired. Please try again.",
                status=exc.status,
                code=exc.code,
            ) from None
        raise
    data = _json(body)
    token = data.get("access_token") if isinstance(data, dict) else None
    if token:
        return token
    error = data.get("error") if isinstance(data, dict) else None
    if error in ("authorization_pending", "slow_down"):
        return None
    if error in ("expired_token", "access_denied"):
        raise PollinationsError(
            "Sign-in was denied or the code expired. Please try again.", code=error
        )
    raise PollinationsError(f"Sign-in failed: {error or 'unknown response'}")


# ── Image generation ────────────────────────────────────────────────────────


def build_prompt(prompt: str, append_style: bool = True) -> str:
    """The prompt sent to the model: the user's words plus the texture style."""
    clean = " ".join(prompt.split())
    if append_style and clean:
        return f"{clean.rstrip('.')}. {TEXTURE_STYLE_SUFFIX}"
    return clean


def image_url(
    prompt: str,
    *,
    model: str,
    width: int = 1024,
    height: int = 1024,
    seed: int | None = None,
) -> str:
    """The GET /image/{prompt} URL for one generation."""
    params: dict[str, Any] = {"model": model, "width": int(width), "height": int(height)}
    if seed is not None:
        params["seed"] = int(seed)
    query = urllib.parse.urlencode(params)
    return f"{API_BASE}/image/{urllib.parse.quote(prompt, safe='')}?{query}"


def sniff_image_type(data: bytes, content_type: str = "") -> str:
    """File extension from the bytes (PNG/JPEG/WebP/GIF), not the header."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if "png" in content_type:
        return "png"
    if "webp" in content_type:
        return "webp"
    if "jpeg" in content_type or "jpg" in content_type:
        return "jpg"
    return "png"


def generate_image(
    token: str,
    prompt: str,
    *,
    model: str = "tongyi-mai/z-image-turbo",
    width: int = 1024,
    height: int = 1024,
    seed: int | None = None,
    timeout: float = 240,
) -> tuple[bytes, str]:
    """Generate one image. Returns (bytes, extension); raises PollinationsError."""
    if not token:
        raise PollinationsError("Sign in with Pollinations first.")
    url = image_url(prompt, model=model, width=width, height=height, seed=seed)
    _, headers, body = _request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "image/*"},
        timeout=timeout,
    )
    if not body:
        raise PollinationsError("Pollinations returned an empty image.")
    content_type = ""
    for key, value in headers.items():
        if key.lower() == "content-type":
            content_type = value
            break
    return body, sniff_image_type(body, content_type)


# ── Model catalogue ─────────────────────────────────────────────────────────


def parse_free_image_models(catalogue: Any) -> list[dict[str, Any]]:
    """Free image models with a flat price per image and text-to-image support.

    `catalogue` is the decoded /models response (a list of model objects).
    """
    if isinstance(catalogue, dict):
        catalogue = catalogue.get("data") or catalogue.get("models") or []
    if not isinstance(catalogue, list):
        return []
    models: list[dict[str, Any]] = []
    for item in catalogue:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("id")
        if not name or item.get("paid_only") is not False:
            continue
        outputs = item.get("output_modalities") or []
        category = item.get("category")
        if category != "image" and "image" not in outputs:
            continue
        inputs = item.get("input_modalities") or []
        if inputs and "text" not in inputs:
            continue
        endpoints = item.get("supported_endpoints") or []
        if endpoints and "/image/{prompt}" not in endpoints:
            continue
        pricing = item.get("pricing") or {}
        price = pricing.get("completionImageTokens")
        # Skip token-priced models: their cost depends on output tokens and
        # cannot be shown as one clear price per texture.
        if price is None or pricing.get("promptTextTokens"):
            continue
        try:
            price_value = float(price)
        except (TypeError, ValueError):
            continue
        if price_value <= 0:
            continue
        short = name.split("/")[-1]
        if name.startswith("community/"):
            parts = name.split("/")
            if len(parts) >= 3:
                short = f"{parts[2]} by {parts[1]}"
        price_text = f"${price_value:.4f}".rstrip("0").rstrip(".")
        if len(price_text.split(".")[-1]) < 3 and price_value < 0.01:
            price_text = f"${price_value:.4f}"
        models.append(
            {
                "id": name,
                "label": f"{short} · {price_text}/img",
                "price": price_value,
            }
        )
    models.sort(key=lambda m: (m["price"], m["id"]))
    return models


def fetch_free_image_models(timeout: float = 30) -> list[dict[str, Any]]:
    """Read the live catalogue and return the free image models."""
    _, _, body = _request(f"{API_BASE}/models", timeout=timeout)
    return parse_free_image_models(_json(body))
