import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tvagent.providers import generate_dashscope


@patch.dict(os.environ, DASHSCOPE_API_KEY="fixture")
class DashScopeTests(unittest.TestCase):
    cfg = {"name": "dashscope", "base_url": "https://example.test/api/v1",
           "api_key_env": "DASHSCOPE_API_KEY", "size": "1536*864"}

    @patch("tvagent.providers.http_request", return_value=(b"image", {}))
    @patch("tvagent.providers.http_json")
    def test_qwen_sync_reference_and_download(self, api, download):
        url = "https://cdn.example.test/result.png"
        api.return_value = {"output": {"choices": [{"message": {"content": [{"image": url}]}}]}}
        with tempfile.TemporaryDirectory() as folder:
            ref = Path(folder) / "ref.png"
            ref.write_bytes(b"ref")
            image, _ = generate_dashscope(dict(self.cfg, model="qwen-image-3.0"),
                                          "draw", [ref], "1280x720")
        self.assertEqual(image, b"image")
        api.assert_called_once()
        self.assertTrue(api.call_args.args[0].endswith("/multimodal-generation/generation"))
        self.assertNotIn("X-DashScope-Async", api.call_args.kwargs["headers"])
        body = api.call_args.kwargs["payload"]
        self.assertEqual(body["input"]["messages"][0]["content"],
                         [{"image": "data:image/png;base64,cmVm"}, {"text": "draw"}])
        self.assertEqual(body["parameters"]["size"], "1280*720")
        download.assert_called_once_with(url, timeout=180)

    @patch("tvagent.providers.http_request", return_value=(b"image", {}))
    @patch("tvagent.providers.http_json")
    def test_wanx_still_polls_task(self, api, download):
        api.side_effect = [{"output": {"task_id": "fixture"}},
                           {"output": {"task_status": "SUCCEEDED",
                                       "results": [{"url": "https://cdn.example.test/w.png"}]}}]
        image, _ = generate_dashscope(dict(self.cfg, model="wanx2.1-t2i-plus"), "draw", [], "1280x720")
        self.assertEqual(image, b"image")
        submit, poll = api.call_args_list
        self.assertTrue(submit.args[0].endswith("/text2image/image-synthesis"))
        self.assertEqual(submit.kwargs["headers"]["X-DashScope-Async"], "enable")
        self.assertTrue(poll.args[0].endswith("/tasks/fixture"))
