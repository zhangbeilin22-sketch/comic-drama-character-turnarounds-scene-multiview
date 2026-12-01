"""Run with python -m unittest discover -s tests (uses only local fixtures)."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tvagent.config import CONFIG_PATH, load_env, provider_config
from tvagent.provider_settings import discover_models, public_profile, save_profile
from tvagent.providers import generate_stability
from tvagent.utils import AgentError


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env = Path(folder.name) / ".env"
        self.env.write_text("# existing\nOTHER_SETTING=keep\n", encoding="utf-8")
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_independent_profiles_survive_restart(self):
        cloud = [name for name, p in self.cfg["providers"].items() if p.get("api_key_env")]
        for name in cloud:
            body = {"provider": name, "model": name + "/test", "apiKey": "private-" + name}
            if self.cfg["providers"][name].get("base_url_env"):
                body["baseUrl"] = "https://example.test"
            result = save_profile(self.cfg, body, self.env)
            self.assertNotIn("private-", json.dumps(result))
        os.environ.clear()
        load_env(self.env)
        for name in cloud:
            self.assertEqual(public_profile(self.cfg, name)["model"], name + "/test")
            self.assertTrue(public_profile(self.cfg, name)["keySet"])
        self.assertEqual(os.environ["OTHER_SETTING"], "keep")
        self.assertIn("# existing", self.env.read_text(encoding="utf-8"))

    def test_model_only_keeps_key_and_clear_is_explicit(self):
        save = lambda **fields: save_profile(self.cfg, {"provider": "openai", "model": "gpt-image-1", **fields}, self.env)
        save(apiKey="private-test-key")
        save(model="test-other", apiKey="")
        self.assertEqual(os.environ["OPENAI_API_KEY"], "private-test-key")
        self.assertFalse(save(clearKey=True)["keySet"])
        self.assertFalse(public_profile(self.cfg, "openai")["keySet"])

    def test_invalid_edits_are_not_partially_applied(self):
        original = self.env.read_bytes()
        for fields in ({"model": ""}, {"model": "a\nb"}, {"apiKey": "x\nY=z"}, {"provider": "unknown"},
                       {"baseUrl": "https://different.example"}, {"provider": "comfyui"}):
            with self.subTest(fields=fields), self.assertRaises(AgentError):
                save_profile(self.cfg, {"provider": "openai", "model": "test", **fields}, self.env)
        self.assertEqual(self.env.read_bytes(), original)

    def test_changed_destination_needs_its_own_credential(self):
        os.environ["CUSTOM_OPENAI_API_KEY"] = "existing"
        body = {"provider": "custom_openai", "baseUrl": "https://other.example/v1", "model": "test"}
        with self.assertRaises(AgentError):
            save_profile(self.cfg, body, self.env)
        with patch("tvagent.provider_settings.model_page") as query:
            with self.assertRaises(AgentError):
                discover_models(self.cfg, body)
            query.assert_not_called()
            query.return_value = {"data": [{"id": "image-A"}, {"id": "image-A"}]}
            self.assertEqual(discover_models(self.cfg, {**body, "apiKey": "new"}), ["image-A"])
            query.assert_called_once_with("https://other.example/v1/models", {"Authorization": "Bearer new"})
            self.assertEqual(os.environ["CUSTOM_OPENAI_API_KEY"], "existing")

    def test_vendor_lists_filter_and_paginate(self):
        with patch("tvagent.provider_settings.model_page") as query:
            query.side_effect = [
                {"models": [{"name": "models/text", "supportedGenerationMethods": ["generateContent"]}],
                 "nextPageToken": "next"},
                {"models": [{"name": "models/a-image", "supportedGenerationMethods": ["generateContent"]}]},
            ]
            self.assertEqual(discover_models(self.cfg, {"provider": "gemini", "apiKey": "fixture"}), ["a-image"])
            self.assertTrue(query.call_args.args[0].endswith("?pageToken=next"))
            self.assertEqual(query.call_args.args[1], {"x-goog-api-key": "fixture"})
        with patch("tvagent.provider_settings.model_page", return_value={"data": [{"id": "gpt-image-1"}, {"id": "text"}]}):
            self.assertEqual(discover_models(self.cfg, {"provider": "openai", "apiKey": "fixture"}), ["gpt-image-1"])

    def test_stability_uses_the_selected_engine(self):
        os.environ["STABILITY_API_KEY"] = "fixture"
        for model, route in (("ultra", "ultra"), ("core", "core"), ("sd3.5-medium", "sd3")):
            save_profile(self.cfg, {"provider": "stability", "model": model}, self.env)
            with patch("tvagent.providers.http_request", return_value=(b"image", {})) as request:
                generate_stability(provider_config(self.cfg, "stability"), "prompt", [], "")
                self.assertTrue(request.call_args.args[0].endswith("/" + route))
                self.assertEqual(b'name="model"' in request.call_args.kwargs["body"], route == "sd3")
