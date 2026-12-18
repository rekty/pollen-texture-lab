"""Offline tests for the Pollinations client (no network, no Blender)."""

import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pollinations as client  # noqa: E402


class FakeResponse:
    def __init__(self, body: bytes, headers: dict | None = None, status: int = 200):
        self._body = body
        self.status = status
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(status: int, body: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://example.test", status, "error", {}, __import__("io").BytesIO(json.dumps(body).encode())
    )


class PromptAndUrlTests(unittest.TestCase):
    def test_build_prompt_appends_style(self):
        prompt = client.build_prompt("mossy rock.", append_style=True)
        self.assertTrue(prompt.startswith("mossy rock. seamless tileable PBR texture"))
        self.assertEqual(client.build_prompt("mossy  rock", append_style=False), "mossy rock")

    def test_image_url_encodes_prompt_and_params(self):
        url = client.image_url("a b/c", model="m", width=512, height=512, seed=7)
        self.assertIn("/image/a%20b%2Fc?", url)
        self.assertIn("model=m", url)
        self.assertIn("width=512", url)
        self.assertIn("seed=7", url)

    def test_sniff_image_type(self):
        self.assertEqual(client.sniff_image_type(b"\x89PNG\r\n\x1a\nrest"), "png")
        self.assertEqual(client.sniff_image_type(b"\xff\xd8\xffrest"), "jpg")
        self.assertEqual(client.sniff_image_type(b"RIFF1234WEBPrest"), "webp")
        self.assertEqual(client.sniff_image_type(b"unknown", "image/webp"), "webp")


class DeviceFlowTests(unittest.TestCase):
    def test_request_device_code(self):
        body = {
            "device_code": "dev-123",
            "user_code": "ABCD1234",
            "verification_uri": "https://enter.pollinations.ai/device",
            "verification_uri_complete": "https://enter.pollinations.ai/device?user_code=ABCD1234",
            "interval": 10,
            "expires_in": 1800,
        }
        with mock.patch.object(client.urllib.request, "urlopen", return_value=FakeResponse(json.dumps(body).encode())) as open_mock:
            data = client.request_device_code()
        self.assertEqual(data["user_code"], "ABCD1234")
        request = open_mock.call_args.args[0]
        self.assertEqual(request.full_url, "https://enter.pollinations.ai/api/device/code")
        self.assertEqual(request.get_method(), "POST")
        payload = json.loads(request.data)
        self.assertEqual(payload["models"], "image")
        self.assertEqual(payload["scope"], "profile usage")
        self.assertEqual(payload["budget"], 5)

    def test_poll_pending_returns_none(self):
        pending = http_error(400, {"error": "authorization_pending"})
        with mock.patch.object(client.urllib.request, "urlopen", side_effect=pending):
            self.assertIsNone(client.poll_device_token("dev-123"))

    def test_poll_pending_object_error_returns_none(self):
        pending = http_error(400, {"error": {"code": "authorization_pending", "message": "waiting"}})
        with mock.patch.object(client.urllib.request, "urlopen", side_effect=pending):
            self.assertIsNone(client.poll_device_token("dev-123"))

    def test_poll_success_returns_token(self):
        with mock.patch.object(
            client.urllib.request,
            "urlopen",
            return_value=FakeResponse(json.dumps({"access_token": "sk_test"}).encode()),
        ):
            self.assertEqual(client.poll_device_token("dev-123"), "sk_test")

    def test_poll_expired_raises_readable_error(self):
        expired = http_error(400, {"error": "expired_token"})
        with mock.patch.object(client.urllib.request, "urlopen", side_effect=expired):
            with self.assertRaises(client.PollinationsError) as ctx:
                client.poll_device_token("dev-123")
            self.assertEqual(ctx.exception.code, "expired_token")
            self.assertIn("expired", str(ctx.exception).lower())

    def test_http_error_message_is_parsed(self):
        denied = http_error(401, {"error": {"message": "Invalid API key"}})
        with mock.patch.object(client.urllib.request, "urlopen", side_effect=denied):
            with self.assertRaises(client.PollinationsError) as ctx:
                client.poll_device_token("dev-123")
            self.assertEqual(ctx.exception.status, 401)
            self.assertIn("Invalid API key", str(ctx.exception))

    def test_missing_device_code_is_an_error(self):
        with mock.patch.object(client.urllib.request, "urlopen", return_value=FakeResponse(b"{}")):
            with self.assertRaises(client.PollinationsError):
                client.request_device_code()


class GenerateTests(unittest.TestCase):
    def test_generate_requires_token(self):
        with self.assertRaises(client.PollinationsError):
            client.generate_image("", "moss")

    def test_generate_returns_bytes_and_extension(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 10
        with mock.patch.object(
            client.urllib.request,
            "urlopen",
            return_value=FakeResponse(png, {"Content-Type": "image/png"}),
        ) as open_mock:
            data, ext = client.generate_image("sk_x", "moss rock", model="m", seed=5)
        self.assertEqual((data, ext), (png, "png"))
        request = open_mock.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer sk_x")
        self.assertIn("model=m", request.full_url)


class CatalogueTests(unittest.TestCase):
    def model(self, **overrides):
        item = {
            "name": "vendor/texture-model",
            "paid_only": False,
            "category": "image",
            "output_modalities": ["image"],
            "input_modalities": ["text"],
            "supported_endpoints": ["/image/{prompt}", "/v1/images/generations"],
            "pricing": {"completionImageTokens": 0.004},
        }
        item.update(overrides)
        return item

    def test_filters_and_sorts_free_flat_priced_text_to_image(self):
        catalogue = [
            self.model(name="vendor/slow-pro", pricing={"completionImageTokens": 0.03}),
            self.model(name="vendor/cheap", pricing={"completionImageTokens": 0.002}),
            self.model(name="vendor/paid", paid_only=True),
            self.model(name="vendor/video", category="video", output_modalities=["video"]),
            self.model(name="vendor/token-priced", pricing={"completionImageTokens": 0.01, "promptTextTokens": 0.0001}),
            self.model(
                name="community/alice/painter",
                pricing={"completionImageTokens": 0.25},
            ),
        ]
        models = client.parse_free_image_models(catalogue)
        ids = [m["id"] for m in models]
        self.assertEqual(ids, ["vendor/cheap", "vendor/slow-pro", "community/alice/painter"])
        self.assertEqual(models[0]["label"], "cheap · $0.002/img")
        self.assertEqual(models[2]["label"], "painter by alice · $0.25/img")

    def test_bad_catalogue_shapes(self):
        self.assertEqual(client.parse_free_image_models(None), [])
        self.assertEqual(client.parse_free_image_models({"data": []}), [])
        self.assertEqual(client.parse_free_image_models([{"name": "x"}]), [])


if __name__ == "__main__":
    unittest.main()
