import io
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from tvagent.comfy_cleanup import ComfyLease, RAW_FILENAME, reclaim_job_files, resume_comfy_cleanup
from tvagent.comfyui import ComfyUIBackend
from tvagent.utils import AgentError


def test_success_delivers_in_memory_and_cleans_verified_output(tmp_path):
    shared = tmp_path / "shared output"
    shared.mkdir()
    user_file = shared / "tvagent_previous.png"
    user_file.write_bytes(b"existing")
    cfg = {"registry_dir": tmp_path / "records", "input_dir": str(tmp_path / "input"),
           "models": {"unet": "u", "clip": "c", "vae": "v"}}
    backend = ComfyUIBackend(cfg, owner_job_id="test-job")
    images = backend.prepare_images([], 64, 64)
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), "navy").save(buffer, format="PNG")
    final_png = buffer.getvalue()
    info = {}
    def api(url, **kwargs):
        if url.endswith("/system_stats"):
            return {"system": {"argv": ["main.py", "--output-directory", str(shared)]}}
        if url.endswith("/prompt"):
            request = kwargs["payload"]
            node, save = next((k, v) for k, v in request["prompt"].items() if v["class_type"] == "SaveImage")
            folder, prefix = save["inputs"]["filename_prefix"].split("/")
            assert prefix == "image_%batch_num%"
            name = prefix.replace("%batch_num%", "0") + "_00001_.png"
            (shared / folder / name).write_bytes(final_png)
            info.update(folder=folder, name=name, prompt=request["prompt_id"], node=node)
            return {"prompt_id": info["prompt"]}
        return {info["prompt"]: {"status": {"completed": True}, "outputs": {
            info["node"]: {"images": [{"filename": info["name"], "type": "output", "subfolder": info["folder"]}]},
        }}}
    def view(url, **kwargs):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        return (shared / query["subfolder"][0] / query["filename"][0]).read_bytes(), {}
    with patch("tvagent.comfyui.http_json", side_effect=api), patch("tvagent.comfyui.http_request", side_effect=view):
        raw, meta = backend.generate("draw", "", images, 1, 1, 1, "euler", "simple", 1, 64, 64, "user-prefix")
    assert raw == final_png and meta["prompt_id"] == info["prompt"]
    assert list(shared.iterdir()) == [user_file]
    assert not list(backend.input_dir.iterdir())
    assert not list((tmp_path / "records").rglob("*.json"))


def test_interrupted_lease_cleans_partial_raw_and_keeps_an_unregistered_file(tmp_path):
    registry = tmp_path / "records"
    lease = ComfyLease("job", "http://127.0.0.1:8188", registry)
    raw = lease.reserve_output(tmp_path)
    raw.write_bytes(b"partial")
    other = raw.with_name("private.png")
    other.touch()
    lease.submitted("prompt", confirmed=True)
    with patch("tvagent.comfy_cleanup.schedule_cleanup"):
        assert not reclaim_job_files("job", registry)  # Live generation holds its record.
        lease.close(terminal=False)
    refused = AgentError("connection failed")
    refused.__cause__ = urllib.error.URLError(ConnectionRefusedError())
    with patch("tvagent.comfy_cleanup.http_json", side_effect=refused):
        assert reclaim_job_files("job", registry)
    assert not raw.exists() and other.is_file()
    assert reclaim_job_files("job", registry)


def test_replaced_file_is_never_deleted(tmp_path):
    lease = ComfyLease("job", "http://127.0.0.1:8188", tmp_path / "records")
    raw = lease.reserve_output(tmp_path)
    replacement = tmp_path / "replacement.png"
    replacement.write_bytes(b"mine")
    replacement.replace(raw)
    lease.close(terminal=True)
    assert raw.read_bytes() == b"mine" and raw.name == RAW_FILENAME


def test_restart_recovers_files_from_a_terminated_worker(tmp_path):
    script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tvagent.comfy_cleanup import ComfyLease
root = Path(sys.argv[2])
lease = ComfyLease("crashed", "http://127.0.0.1:8188", root / "registry")
lease.reserve_output(root)
lease.reserve(root / ("tvagent_" + lease.token + "_ref1.png"))
os._exit(0)
"""
    subprocess.run([sys.executable, "-B", "-c", script, str(Path(__file__).resolve().parents[1]), str(tmp_path)],
                   timeout=15, check=True)
    assert len(list(tmp_path.rglob("*.png"))) == 2
    registry = tmp_path / "registry"
    resume_comfy_cleanup(registry)
    end = time.monotonic() + 5
    while any(registry.rglob("*.json")) and time.monotonic() < end:
        time.sleep(.02)
    assert not list(tmp_path.rglob("*.png")) and not list(registry.rglob("*.json"))


@pytest.mark.parametrize("url,error", [
    ("http://127.0.0.1:8188", TimeoutError()),
    ("http://remote.example:8188", ConnectionRefusedError()),
])
def test_uncertain_connection_preserves_intermediates(tmp_path, url, error):
    registry = tmp_path / "records"
    lease = ComfyLease("job", url, registry)
    raw = lease.reserve_output(tmp_path)
    lease.submitted("prompt", confirmed=True)
    failed = AgentError("network error")
    failed.__cause__ = urllib.error.URLError(error)
    with patch("tvagent.comfy_cleanup.schedule_cleanup"), patch("tvagent.comfy_cleanup.http_json", side_effect=failed):
        lease.close(terminal=False)
        assert not reclaim_job_files("job", registry)
    assert raw.is_file()
