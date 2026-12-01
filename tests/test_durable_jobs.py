import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image

import server


@pytest.fixture
def studio(tmp_path, monkeypatch):
    for attr, name in (("UPLOAD_DIR", "uploads"), ("OUTPUT_ROOT", "output"),
                       ("SCENE_CACHE_ROOT", "scenes"), ("WEB_CONFIG_PATH", "web.json")):
        monkeypatch.setattr(server, attr, tmp_path / name)
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "CANCEL_EVENTS", {})
    monkeypatch.setattr(server, "load_config", lambda: {"comfyui": {}})
    monkeypatch.setattr(server, "snapshot_provider", lambda cfg, name: {"kind": "test", "model": "fake"})
    png = io.BytesIO()
    Image.new("RGB", (64, 64), "blue").save(png, format="PNG")
    return png.getvalue()


def wait_until_finished(job_id):
    deadline = time.monotonic() + 5
    while job_id in server.CANCEL_EVENTS and time.monotonic() < deadline:
        time.sleep(0.02)
    assert job_id not in server.CANCEL_EVENTS
    return server.lookup_job(job_id, "chat")


def test_same_draft_across_two_submissions_starts_one_paid_job(studio, monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []

    def render(*args):
        calls.append(args)
        started.set()
        assert release.wait(5)
        return studio, {}

    monkeypatch.setattr(server, "cloud_request", render)
    base = dict(chatId="chat", draftId="shared", message="蓝天", mode="free",
                provider="openai", width=64, height=64)
    alias = dict(base, draftId="different-tab-draft-id", submissionId="tab-three")
    try:
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(
                lambda submission_id: server.submit_generation(dict(base, submissionId=submission_id)),
                ("tab-one", "tab-two"),
            )
        assert first == second and started.wait(5)
        assert server.submit_generation(alias) == first
        assert len(calls) == 1
        assert [item["id"] for item in server.list_jobs("chat")] == [first]
    finally:
        release.set()
    assert wait_until_finished(first)["status"] == "done"
    assert server.submit_generation(alias) == first
    repeat = server.submit_generation(dict(base, draftId="intentional-new-run", submissionId="next"))
    assert repeat != first and wait_until_finished(repeat)["status"] == "done"
    assert len(calls) == 2


def test_character_batch_restores_checkpoint_and_uses_first_identity(studio, monkeypatch):
    calls = []

    def render(event, provider, prompt, references, size):
        calls.append(references)
        if len(calls) == 2:
            raise RuntimeError("fixture interrupts second outfit")
        return studio, {}

    monkeypatch.setattr(server, "cloud_request", render)
    initial = server.submit_generation({
        "chatId": "chat", "submissionId": "original", "provider": "openai", "width": 64, "height": 64,
        "message": "同一位女教师，三套穿搭：蓝夹克、灰卫衣、绿裙子", "name": "教师",
    })
    state = wait_until_finished(initial)
    assert state["status"] == "error" and state["retryable"] and len(state["results"]) == 1
    saved_first = state["results"][0]
    first_path = Path(server.resolve_references([saved_first["imageUrl"]], server.UPLOAD_DIR, server.OUTPUT_ROOT)[0])
    receipt = server.load_job_receipt("chat", initial)
    receipt["job"].update(status="running", created=time.time() - 10)
    server.write_job_receipt("chat", initial, receipt)
    server.JOBS.clear()

    recovered = server.list_jobs("chat")[0]
    assert recovered["status"] == "error" and recovered["retryMode"] == "character"
    assert recovered["results"] == [saved_first]
    continued = server.submit_generation({
        "chatId": "chat", "submissionId": "continued", "retryOf": initial,
    })
    result = wait_until_finished(continued)
    assert result["status"] == "done", result.get("error")
    assert len(calls) == 4 and calls[2:] == [[first_path], [first_path]]
    assert len(result["results"]) == 3 and result["results"][0] == saved_first
    assert len(list(server.OUTPUT_ROOT.rglob("*.png"))) == 3
    assert server.submit_generation({"chatId": "chat", "submissionId": "again", "retryOf": initial}) == continued


def test_worker_observes_stop_record_from_another_window(studio, monkeypatch):
    started = threading.Event()

    def render(event, *args):
        started.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            server.checkpoint(event)
            time.sleep(0.02)
        raise RuntimeError("fixture never observed cancellation")

    monkeypatch.setattr(server, "cloud_request", render)
    job_id = server.submit_generation({
        "chatId": "chat", "submissionId": "working", "provider": "openai",
        "mode": "free", "message": "蓝天", "width": 64, "height": 64,
    })
    assert started.wait(5)
    server.chat_files().request_job_stop(job_id)
    assert wait_until_finished(job_id)["status"] == "cancelled"
    assert server.list_jobs("chat")[0]["status"] == "cancelled"
