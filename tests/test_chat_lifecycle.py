"""Exercise send, acknowledgement recovery and deletion via a temporary HTTP studio."""
import io
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

import server
from tvagent.web_jobs import JobStopped


@pytest.fixture
def studio(tmp_path, monkeypatch):
    for attr, name in (("CHAT_STATE_ROOT", "private"), ("OUTPUT_ROOT", "output"),
                       ("UPLOAD_DIR", "uploads"), ("SCENE_CACHE_ROOT", "scenes"),
                       ("WEB_CONFIG_PATH", "config/web.json")):
        monkeypatch.setattr(server, attr, tmp_path / name)
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "CANCEL_EVENTS", {})
    image = io.BytesIO()
    Image.new("RGB", (64, 64), "navy").save(image, format="PNG")
    data = image.getvalue()
    monkeypatch.setattr(server, "cloud_request", lambda *args: (data, {}))
    with server.AgentHTTPServer(("127.0.0.1", 0), server.Handler) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        def request(route, body=None, mime="application/json"):
            payload = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else None)
            req = urllib.request.Request(f"http://127.0.0.1:{http.server_port}" + route, data=payload,
                                         headers={"Content-Type": mime})
            try:
                reply = urllib.request.urlopen(req, timeout=10)
            except urllib.error.HTTPError as exc:
                reply = exc
            with reply:
                return reply.status, json.load(reply)
        try:
            yield request, data
        finally:
            http.shutdown()
            thread.join()


def generate(request, owner, submission, **extra):
    body = {"chatId": owner, "submissionId": submission, "provider": "openai", "mode": "free",
            "message": "海岸", "name": "同名作品", "width": 64, "height": 64, **extra}
    code, reply = request("/api/generate", body)
    assert code == 200, reply
    return reply["jobId"]


def terminal(request, job, chat):
    for _ in range(100):
        _, result = request(f"/api/job?id={job}&chatId={chat}")
        if result.get("status") in ("done", "error", "cancelled"):
            return result
        time.sleep(.03)
    pytest.fail("任务未结束")


def test_delete_owned_files_shared_assets_and_recover_lost_ack(studio):
    request, data = studio
    def upload():
        payload = b'--abc\r\nContent-Disposition: form-data; name="files"; filename="sample.png"\r\n\r\n' + data + b'\r\n--abc--\r\n'
        status, reply = request("/api/upload?chatId=first", payload, "multipart/form-data; boundary=abc")
        assert status == 200, reply
        return reply["files"][0]
    shared, exclusive = upload(), upload()
    inputs = [shared["id"], exclusive["id"]]
    first = generate(request, "first", "one", references=inputs)
    assert generate(request, "first", "one", references=inputs) == first
    one = terminal(request, first, "first")
    assert one["status"] == "done", one
    second = generate(request, "first", "two")
    two = terminal(request, second, "first")
    third = generate(request, "second", "three", references=[shared["id"], two["imageUrl"]])
    three = terminal(request, third, "second")
    assert three["status"] == "done", three
    outputs = sorted(server.OUTPUT_ROOT.rglob("*.png"))
    assert len(outputs) == 3
    log = Path(one["logPath"])
    # Simulate the next server process, without access to in-memory messages.
    server.JOBS.clear()
    assert generate(request, "first", "one", references=inputs) == first
    assert terminal(request, first, "first")["imageUrl"] == one["imageUrl"]
    assert request("/api/chat/delete", {"chatId": "first"})[1]["ok"]
    assert Path(shared["path"]).is_file() and not Path(exclusive["path"]).exists()
    remaining = sorted(server.OUTPUT_ROOT.rglob("*.png"))
    assert len(remaining) == 2 and all(p.name in log.read_text(encoding="utf8") for p in remaining)
    removed = (set(outputs) - set(remaining)).pop()
    assert f"## {removed.name}\n" not in log.read_text(encoding="utf8")
    assert not server.receipt_dir("first").exists()
    assert request(f"/api/job?id={first}&chatId=first")[0] == 404
    assert request("/api/chat/delete", {"chatId": "first"})[1]["ok"]
    assert request("/api/chat/delete", {"chatId": "second"})[1]["ok"]
    assert not log.exists() and not any(server.OUTPUT_ROOT.rglob("*.png"))
    assert not Path(shared["path"]).exists()


def test_delete_running_job_and_failed_scene_checkpoint(studio, monkeypatch):
    request, data = studio
    started, release = threading.Event(), threading.Event()
    def slow(event, *args):
        started.set()
        assert release.wait(8)
        if event.is_set():
            raise JobStopped()
        return data, {}
    monkeypatch.setattr(server, "cloud_request", slow)
    job = generate(request, "working", "one", mode="scene")
    assert started.wait(5)
    try:
        status, resp = request("/api/chat/delete", {"chatId": "working"})
        assert status == 202 and resp["pending"]
        assert request("/api/generate", {"chatId": "working", "message": "stale"})[0] == 400
    finally:
        release.set()
    for _ in range(100):
        code, reply = request("/api/chat/delete", {"chatId": "working"})
        if code == 200:
            assert reply["ok"]
            break
        time.sleep(.03)
    else:
        pytest.fail("取消后的聊天未清理")
    assert not (server.SCENE_CACHE_ROOT / ("job-" + job)).exists()
    assert not list(server.OUTPUT_ROOT.rglob("*.png"))
