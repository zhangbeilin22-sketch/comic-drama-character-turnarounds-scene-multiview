import base64
import io
import json
import os
import subprocess
import sys
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageChops

from tvagent.comfyui import ComfyUIBackend
from tvagent.comfy_cleanup import ComfyLease, reclaim_job_files
from tvagent.config import CONFIG_PATH, get_api_key
from tvagent.provider_settings import public_profile, snapshot_provider
from tvagent.providers import generate_cloud
from tvagent.utils import AgentError, _SameOriginRedirect, save_image_bytes


def png_bytes(image):
    data = io.BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


def test_private_connection_remains_bound_after_profile_change(monkeypatch):
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    monkeypatch.setenv("CUSTOM_OPENAI_BASE_URL", "https://first.example/v1")
    monkeypatch.setenv("CUSTOM_OPENAI_API_KEY", "test-first")
    provider = snapshot_provider(cfg, "custom_openai")
    monkeypatch.setenv("CUSTOM_OPENAI_BASE_URL", "https://second.example/v1")
    monkeypatch.setenv("CUSTOM_OPENAI_API_KEY", "test-second")
    assert provider["base_url"] == "https://first.example/v1"
    assert get_api_key(dict(provider)) == "test-first"
    assert "test-first" not in repr(provider)
    assert "_credential" not in public_profile(cfg, "custom_openai")
    monkeypatch.delenv("CUSTOM_OPENAI_API_KEY")
    missing = snapshot_provider(cfg, "custom_openai")
    monkeypatch.setenv("CUSTOM_OPENAI_API_KEY", "test-third")
    assert get_api_key(missing) == ""


def test_two_studios_can_save_independent_profiles(tmp_path):
    script = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tvagent.config import CONFIG_PATH
from tvagent.provider_settings import save_profile
cfg = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
name = sys.argv[3]
save_profile(cfg, {'provider':name, 'model':'test', 'apiKey':'test-'+name}, Path(sys.argv[2]))
"""
    destination = tmp_path / ".env"
    destination.write_text("# user settings\nOTHER=keep\n", encoding="utf-8")
    base = [sys.executable, "-B", "-c", script, str(Path(__file__).resolve().parents[1]), str(destination)]
    with subprocess.Popen([*base, "openai"]) as first, subprocess.Popen([*base, "gemini"]) as second:
        assert first.wait(timeout=15) == second.wait(timeout=15) == 0
    saved = destination.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY=test-openai" in saved and "GOOGLE_API_KEY=test-gemini" in saved
    assert "# user settings\nOTHER=keep\n" in saved


def test_authenticated_redirects_require_the_same_origin():
    req = urllib.request.Request("https://service.example/path")
    handler = _SameOriginRedirect()
    assert handler.redirect_request(req, None, 302, "", {}, "https://service.example:443/next")
    with pytest.raises(AgentError, match="跨站"):
        handler.redirect_request(req, None, 302, "", {}, "https://elsewhere.example/next")


def test_transparency_and_portrait_size_reach_provider(monkeypatch):
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    provider = dict(snapshot_provider(cfg, "openai"), require_transparency=True)
    reply = {"data": [{"b64_json": base64.b64encode(b"image").decode()}]}
    with patch("tvagent.providers.http_json", return_value=reply) as send:
        raw, meta = generate_cloud(provider, "draw", [], "1024x1536")
        payload = send.call_args.kwargs["payload"]
        assert raw == b"image" and payload["size"] == "1024x1536"
        assert payload["background"] == "transparent" and payload["output_format"] == "png"
        assert "raw" not in meta and "test-only" not in repr(meta)
        with pytest.raises(AgentError, match="透明"):
            generate_cloud(dict(provider, kind="stability"), "draw", [], "1024x1536")
        assert send.call_count == 1
        send.side_effect = AgentError("denied key test-only")
        with pytest.raises(AgentError, match="已隐藏") as raised:
            generate_cloud(provider, "draw", [], "1024x1536")
        assert "test-only" not in str(raised.value)


def test_alpha_validation_precedes_transparent_padding(tmp_path):
    dest = tmp_path / "saved.png"
    img = Image.new("RGBA", (32, 24), (128, 128, 128, 255))
    for source in [img, img.convert("RGB"), Image.new("RGBA", img.size, (0, 0, 0, 0))]:
        with pytest.raises(AgentError, match="透明"):
            save_image_bytes(png_bytes(source), dest, target_size=(64, 64), require_transparency=True)
        assert not dest.exists()
    img.paste((0, 0, 0, 0), (0, 0, 12, 24))
    save_image_bytes(png_bytes(img), dest, target_size=(64, 64), require_transparency=True)
    with Image.open(dest) as saved:
        assert saved.size == (64, 64) and saved.getchannel("A").getextrema() == (0, 255)


def test_reference_orientation_and_cleanup_on_success_and_failure(tmp_path):
    source = tmp_path / "phone.jpg"
    im = Image.new("RGB", (80, 40), "red")
    exif = im.getexif()
    exif[274] = 6
    im.save(source, exif=exif)
    backend = ComfyUIBackend({"input_dir": str(tmp_path / "input"), "registry_dir": str(tmp_path / "records"),
                              "models": {"unet": "u", "clip": "c", "vae": "v"}})
    for fail in (False, True):
        names = backend.prepare_images([str(source)], 100, 100)
        with Image.open(backend.input_dir / names[0]) as loaded:
            assert loaded.format == "PNG"
            assert ImageChops.difference(loaded, Image.new("RGB", loaded.size, "white")).getbbox() == (30, 10, 70, 90)
        existing = backend.input_dir / "user.png"
        existing.touch()
        with patch.object(backend, "_run_workflow", return_value=(b"ok", {}),
                          side_effect=AgentError("failed") if fail else None):
            def run():
                return backend.generate("draw", "", [*names, existing.name], 0, 1, 1,
                                        "euler", "simple", 1, 100, 100, "prefix")
            if fail:
                with pytest.raises(AgentError, match="failed"):
                    run()
            else:
                assert run()[0] == b"ok"
        assert list(backend.input_dir.iterdir()) == [existing]
    with pytest.raises(AgentError, match="not found"):
        backend.prepare_images([str(source), str(tmp_path / "missing.png")], 100, 100)
    assert list(backend.input_dir.iterdir()) == [existing]


def test_cold_start_shares_one_process_per_address(tmp_path):
    main = tmp_path / "main.py"
    main.touch()
    cfg = {"auto_start": True, "base_url": "http://127.0.0.1:12233",
           "python": str(main), "main_py": str(main), "cwd": str(tmp_path),
           "log_file": str(tmp_path / "startup.log")}
    owners = [ComfyUIBackend(cfg) for _ in range(2)]
    ready = threading.Event()
    started = threading.Event()
    def launch():
        started.set()
        assert release.wait(5)
        ready.set()
    release = threading.Event()
    with patch.dict("tvagent.comfyui._STARTING", {}, clear=True), \
         patch.object(ComfyUIBackend, "_alive", lambda self: ready.is_set()), \
         patch.object(ComfyUIBackend, "_launch_and_wait", side_effect=launch) as spawn, \
         ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(owners[0].ensure_server)
        assert started.wait(5)
        second = executor.submit(owners[1].ensure_server)
        release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert spawn.call_count == 1


def test_two_studio_processes_share_the_startup_lock(tmp_path):
    # A private file stands in for the ready endpoint; no GPU process or sockets.
    script = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tvagent.comfyui import ComfyUIBackend
folder = Path(sys.argv[2])
ready = folder / 'ready'
def launch(self):
    with (folder / 'launches').open('a') as f:
        f.write('x')
    time.sleep(.4)
    ready.touch()
ComfyUIBackend._alive = lambda self: ready.exists()
ComfyUIBackend._launch_and_wait = launch
ComfyUIBackend({'base_url':'http://127.0.0.1:12234','auto_start':True}).ensure_server()
"""
    args = [sys.executable, "-B", "-c", script, str(Path(__file__).resolve().parents[1]), str(tmp_path)]
    env = {**os.environ, "TMP": str(tmp_path), "TEMP": str(tmp_path), "TMPDIR": str(tmp_path)}
    with subprocess.Popen(args, env=env) as first, subprocess.Popen(args, env=env) as second:
        assert first.wait(timeout=15) == second.wait(timeout=15) == 0
    assert (tmp_path / "launches").read_text() == "x"


def test_deferred_cleanup_waits_for_terminal_status(tmp_path):
    registry = tmp_path / "registry"
    lease = ComfyLease("job", "http://127.0.0.1:8188", registry)
    input_path = lease.reserve(tmp_path / ("tvagent_" + lease.token + "_ref1.png"))
    lease.submitted("owned-job", confirmed=True)
    with patch("tvagent.comfy_cleanup.schedule_cleanup"):
        lease.close(terminal=False)
    statuses = iter(["in_progress", "cancelled"])
    def request(url, **kwargs):
        assert input_path.is_file()
        if url.endswith("/cancel"):
            return {"cancelled": True}
        return {"status": next(statuses)}
    with patch("tvagent.comfy_cleanup.http_json", side_effect=request), patch("tvagent.comfy_cleanup.schedule_cleanup"):
        assert not reclaim_job_files("job", registry)
        assert input_path.is_file()
        assert reclaim_job_files("job", registry)
    assert not input_path.exists()
