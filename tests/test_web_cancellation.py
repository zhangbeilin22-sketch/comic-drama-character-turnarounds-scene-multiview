import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from tvagent.comfyui import ComfyUIBackend
from tvagent.web_jobs import JobStopped, cloud_request


class CancellationTests(unittest.TestCase):
    def test_cancel_during_submission_targets_returned_prompt(self):
        event = threading.Event()
        calls = []

        def request(url, **kwargs):
            calls.append(url)
            if url.endswith("/prompt"):
                event.set()
                return {"prompt_id": "own-job"}
            return {"cancelled": True}

        backend = ComfyUIBackend({})
        with patch.object(backend, "ensure_server"), patch("tvagent.comfyui.http_json", request), \
                patch("tvagent.comfyui.build_qwen21_workflow", return_value={"8": {}}):
            with self.assertRaises(JobStopped):
                backend.generate("test", "", [], 1, 1, 1, "euler", "simple", 1, 64, 64, "test", event)
        self.assertEqual(calls, [backend.base_url + "/prompt", backend.base_url + "/api/jobs/own-job/cancel"])

    def test_cloud_worker_stops_while_waiting_for_response(self):
        received, release, cancel = threading.Event(), threading.Event(), threading.Event()

        class SlowAPI(BaseHTTPRequestHandler):
            def do_POST(self):
                received.set()
                cancel.set()
                release.wait(8)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), SlowAPI) as httpd:
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                provider = {"kind": "openai_compatible", "api_key_env": "TV_AGENT_TEST_TOKEN",
                            "model": "test", "base_url": "http://127.0.0.1:" + str(httpd.server_port)}
                with patch.dict("os.environ", TV_AGENT_TEST_TOKEN="dummy"), self.assertRaises(JobStopped):
                    cloud_request(cancel, provider, "test", [], "1024x1024")
                self.assertTrue(received.is_set())
            finally:
                release.set()
                httpd.shutdown()

