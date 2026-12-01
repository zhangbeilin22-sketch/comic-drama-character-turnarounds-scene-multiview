"""Exercise provider wire formats without using account credentials."""
import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from tvagent.config import CONFIG_PATH, provider_config
from tvagent.prompt_builder import build_prompt
from tvagent.providers import generate_cloud
from tvagent.utils import AgentError, save_image_bytes


class CloudContracts(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(CONFIG_PATH.read_text(encoding="utf8"))
        env = {p["api_key_env"]: "fixture" for p in self.config["providers"].values() if "api_key_env" in p}
        self.enter = patch.dict(os.environ, env, clear=True)
        self.enter.start()
        self.addCleanup(self.enter.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ref = Path(tmp.name) / "sample.jpg"
        Image.new("RGB", (12, 9)).save(self.ref)

    def generate(self, name, refs=(), prompt="draw", **overrides):
        p = {**provider_config(self.config, name), **overrides}
        return generate_cloud(p, prompt, list(refs), "1536x864")[0]

    def test_openai_azure_and_compatible_multipart(self):
        for name in ("openai", "azure_openai", "custom_openai"):
            with self.subTest(name=name), patch("tvagent.providers.http_request",
                    return_value=(b'{"data":[{"b64_json":"cG5n"}]}', {})) as send:
                self.assertEqual(self.generate(name, [self.ref, self.ref], base_url="https://api.example",
                                               model="deployment-name"), b"png")
                url = send.call_args.args[0]
                args = send.call_args.kwargs
                self.assertIn("/images/edits", url)
                self.assertEqual(args["body"].count(b'name="image[]"'), 2)
                if name == "azure_openai":
                    self.assertIn("/deployments/deployment-name/", url)
                    self.assertIn("api-version=", url)
                    self.assertIn("api-key", args["headers"])

    def test_minimax_prompt_and_response(self):
        prompt = build_prompt({"character":"adult potter", "outfit":"gray apron",
                               "reference_images":["unused"]}, reference_syntax="compact")
        with patch("tvagent.providers.http_json", return_value={"data":{"image_base64":["cG5n"]},
                    "base_resp":{"status_code":0}}) as send:
            self.assertEqual(self.generate("minimax", [self.ref], prompt), b"png")
            body = send.call_args.kwargs["payload"]
            self.assertEqual(body["aspect_ratio"], "16:9")
            self.assertTrue(body["subject_reference"][0]["image_file"].startswith("data:image/jpeg;"))
            send.return_value = {"base_resp":{"status_code":1008,"status_msg":"balance"}}
            with self.assertRaisesRegex(AgentError,"1008"):
                self.generate("minimax")
            with self.assertRaisesRegex(AgentError,"1500"):
                self.generate("minimax", prompt="x"*1501)
            self.assertEqual(send.call_count, 2)

    def test_ark_and_cogview(self):
        with patch("tvagent.providers.http_json", return_value={"data":[{"b64_json":"cG5n"}]}) as send:
            for name in ("volcengine", "zhipu"):
                self.assertEqual(self.generate(name), b"png")
                self.assertNotIn("n", send.call_args.kwargs["payload"])
                with self.assertRaises(AgentError):
                    self.generate(name, [self.ref])
            self.generate("volcengine", [self.ref, self.ref], model="doubao-seedream-4-0-250828")
            self.assertEqual(len(send.call_args.kwargs["payload"]["image"]), 2)

    def test_gemini_reference_and_response(self):
        result = {"candidates":[{"content":{"parts":[{"text":"image follows"},
                  {"inlineData":{"mimeType":"image/png","data":"cG5n"}}]}}]}
        with patch("tvagent.providers.http_json", return_value=result) as send:
            self.assertEqual(self.generate("gemini", [self.ref]), b"png")
            body = send.call_args.kwargs["payload"]
            self.assertEqual(body["contents"][0]["parts"][1]["inlineData"]["mimeType"], "image/jpeg")
            self.assertEqual(body["generationConfig"]["imageConfig"]["aspectRatio"], "16:9")

    def test_stability_image_to_image(self):
        with patch("tvagent.providers.http_request", return_value=(b"png", {})) as send:
            for model in ("ultra", "sd3.5-medium"):
                self.generate("stability", [self.ref], model=model)
                body = send.call_args.kwargs["body"]
                self.assertIn(self.ref.read_bytes(), body)
                self.assertIn(b'name="strength"', body)
                self.assertEqual(b'image-to-image' in body, model != "ultra")
            with self.assertRaises(AgentError):
                self.generate("stability", [self.ref], model="core")
            self.assertEqual(send.call_count, 2)

    def test_png_is_valid_even_with_keep_alpha(self):
        out = self.ref.with_suffix(".png")
        save_image_bytes(self.ref.read_bytes(), out, flatten_alpha=False)
        with Image.open(out) as im:
            self.assertEqual((im.format, im.size), ("PNG", (12, 9)))
        bad = out.with_name("bad.png")
        with self.assertRaises(AgentError):
            save_image_bytes(b"<html>expired</html>", bad, flatten_alpha=False)
        self.assertFalse(bad.exists())
