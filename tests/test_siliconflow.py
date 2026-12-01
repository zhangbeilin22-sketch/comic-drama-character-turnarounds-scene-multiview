import os
import unittest
from pathlib import Path
from unittest.mock import patch

from tvagent.config import load_config, provider_config
from tvagent.providers import generate_cloud
from tvagent.utils import AgentError, decode_image_response


class SiliconFlowTests(unittest.TestCase):
    def setUp(self):
        self.cfg = provider_config(load_config(), "siliconflow")
        self.cfg["model"] = "Tongyi-MAI/Z-Image-Turbo"

    @patch.dict(os.environ, SILICONFLOW_API_KEY="fixture")
    def test_image_url_is_downloaded_once_without_auth(self):
        url = "https://cdn.example.test/output.png?signature=fixture"
        with patch("tvagent.providers.http_json", return_value={"images": [{"url": url}]}) as submit, \
             patch("tvagent.utils.http_request", return_value=(b"png", {})) as download:
            image, _ = generate_cloud(self.cfg, "test prompt", [], "1024x576")
        self.assertEqual(image, b"png")
        self.assertEqual(submit.call_args.kwargs["payload"],
                         {"model": self.cfg["model"], "prompt": "test prompt", "image_size": "1024x576"})
        self.assertEqual(submit.call_count, 1)
        download.assert_called_once_with(url, timeout=180)

    @patch.dict(os.environ, SILICONFLOW_API_KEY="fixture")
    def test_turbo_rejects_reference_before_submission(self):
        with patch("tvagent.providers.http_json") as submit, self.assertRaises(AgentError):
            generate_cloud(self.cfg, "edit", [Path("ref.png")], "1536x864")
        submit.assert_not_called()

    def test_openai_style_image_is_still_decoded(self):
        self.assertEqual(decode_image_response({"data": [{"b64_json": "cG5n"}]}), b"png")
