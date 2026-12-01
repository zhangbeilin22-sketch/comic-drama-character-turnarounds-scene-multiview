import io
import multiprocessing
import os
import threading

import pytest
from PIL import Image

import server
from tvagent.scenes import generate_sheet, load_completed_scene, load_scene_request, scene_prompts, start_scene_attempt
from tvagent.storage import atomic_json
from tvagent.utils import AgentError


def test_scene_retries_resume_committed_frames_and_keep_seeds(tmp_path):
    calls = []
    fail_at = 3
    _, prompts = scene_prompts("峡谷", "", "realistic", "", 4, [], "", "minimax_h3")
    request = {"message": "峡谷", "seed": 70, "width": 193, "height": 109}

    def render(prompt, inputs, index):
        calls.append(index)
        if index == fail_at:
            raise RuntimeError("模拟单机位失败")
        if index:
            with Image.open(inputs[0]) as master:
                assert master.getpixel((0, 0)) == (0, 0, 100)
        frame = io.BytesIO()
        Image.new("RGB", (48, 54), (index * 50, 0, 100)).save(frame, "PNG")
        return frame.getvalue(), {"seed": 70 + index, "effective_prompt": prompt}

    def run(job_id, retry_of=None):
        with start_scene_attempt(tmp_path, job_id, request, retry_of=retry_of) as directory:
            return generate_sheet(prompts, [], 193, 109, render, checkpoint_dir=directory)

    with pytest.raises(RuntimeError):
        run("first")
    assert calls == [0, 1, 2, 3]
    assert load_scene_request(tmp_path, "first") == request
    calls.clear()
    fail_at = 4
    with pytest.raises(RuntimeError):
        run("second", "first")
    assert calls == [3, 4]
    assert load_scene_request(tmp_path, "second") == request
    calls.clear()
    fail_at = None
    raw, metadata = run("third", "second")
    assert calls == [4]
    assert [frame["seed"] for frame in metadata["frames"]] == list(range(70, 75))
    assert [frame["effective_prompt"] for frame in metadata["frames"]] == prompts
    assert not list(tmp_path.rglob("frame-*.png"))
    with Image.open(io.BytesIO(raw)) as sheet:
        assert sheet.size == (193, 109)
    with pytest.raises(AgentError, match="已经完成"):
        run("fourth", "first")
    calls.clear()
    run("new")
    assert calls == [0, 1, 2, 3, 4]


def _exit_while_checkpoint_locked(folder):
    with start_scene_attempt(folder, "crashed", {"seed": 41}):
        os._exit(0)


def test_completed_result_lookup_follows_retries_and_hides_uncommitted_results(tmp_path):
    result = {"status": "done", "imageUrl": "/output/imagegen/成品.png", "seed": 17}
    assert load_completed_scene(tmp_path, "unrelated") is None
    with pytest.raises(RuntimeError):
        with start_scene_attempt(tmp_path, "original", {"seed": 17}) as folder:
            atomic_json(folder / "result.json", result)
            assert load_completed_scene(tmp_path, "original") is None
            raise RuntimeError("未提交")
    assert load_completed_scene(tmp_path, "original") is None
    with start_scene_attempt(tmp_path, "resumed", {"seed": 17}, retry_of="original"):
        assert load_completed_scene(tmp_path, "resumed") is None
    assert load_completed_scene(tmp_path, "resumed") == result
    assert load_completed_scene(tmp_path, "original") == result
    (folder / "result.json").write_text("{", encoding="utf-8")
    assert load_completed_scene(tmp_path, "original") is None
    assert load_completed_scene(tmp_path, "") is None


def test_active_scene_rejects_second_writer_and_crash_releases_claim(tmp_path):
    request = {"seed": 41}
    with start_scene_attempt(tmp_path, "original", request) as directory:
        with pytest.raises(AgentError, match="正在"):
            with start_scene_attempt(tmp_path, "parallel", request, retry_of="original"):
                pytest.fail("并发重试获得了同一组机位")
    ctx = multiprocessing.get_context("spawn")
    child = ctx.Process(target=_exit_while_checkpoint_locked, args=(tmp_path,))
    child.start()
    try:
        child.join(10)
        assert child.exitcode == 0
    finally:
        if child.is_alive():
            child.terminate()
            child.join()
        child.close()
    assert load_scene_request(tmp_path, "crashed") == request
    with start_scene_attempt(tmp_path, "after-restart", request, retry_of="crashed") as resumed:
        assert resumed.name == "job-crashed"


def test_h3_outdoor_camera_prompts_preserve_landmarks():
    _, prompts = scene_prompts("高山湖泊，远岸有一座石桥", "", "realistic", "", 9, [], "", "minimax_h3")
    assert all("高山湖泊" in prompt for prompt in prompts)
    for prompt in prompts[1:]:
        assert "<Picture 1>" in prompt
        assert not any(noun in prompt.lower() for noun in (" wall", " room", "furniture", "floor plan"))


@pytest.mark.parametrize("failure_mode", ["error", "cancelled"])
def test_cloud_job_resumes_only_missing_frames_after_server_restart(tmp_path, monkeypatch, failure_mode):
    config = {"providers": {"stub": {"kind": "openai_compatible", "model": "scene-model"}}}
    monkeypatch.setattr(server, "load_config", lambda: config)
    monkeypatch.setattr(server, "WEB_CONFIG_PATH", tmp_path / "web.json")
    monkeypatch.setattr(server, "SCENE_CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(server, "OUTPUT_ROOT", tmp_path / "output")
    png = io.BytesIO()
    Image.new("RGB", (64, 64), "navy").save(png, "PNG")
    calls = []
    failure = True

    def render(event, profile, prompt, refs, size):
        calls.append(prompt)
        if failure and len(calls) == 4 and failure_mode == "cancelled":
            event.set()
        if failure and len(calls) == 5 and failure_mode == "error":
            raise RuntimeError("最后一个机位失败")
        return png.getvalue(), {"seed": len(calls)}

    monkeypatch.setattr(server, "cloud_request", render)

    def submit(job_id, body):
        # Losing both maps simulates restarting the service between attempts.
        monkeypatch.setattr(server, "JOBS", {job_id: {}})
        monkeypatch.setattr(server, "CANCEL_EVENTS", {job_id: threading.Event()})
        server.run_job(job_id, body)
        return server.JOBS[job_id]

    first = submit("cloud-first", {"mode": "scene", "message": "雪地", "provider": "stub",
                                   "width": 128, "height": 128, "scene_views": 4})
    assert first["status"] == failure_mode and first["retryable"]
    before_retry = 5 if failure_mode == "error" else 4
    assert len(calls) == before_retry
    failure = False
    config["providers"]["stub"]["model"] = "different-model"
    wrong_model = submit("changed", {"retryOf": "cloud-first"})
    assert wrong_model["status"] == "error" and "已更改" in wrong_model["error"]
    assert len(calls) == before_retry
    config["providers"]["stub"]["model"] = "scene-model"
    retry = submit("cloud-retry", {"retryOf": "cloud-first"})
    assert retry["status"] == "done", retry
    assert len(calls) == before_retry + 1
    if failure_mode == "error":
        assert calls[4] == calls[5]
    path = tmp_path / "output" / "imagegen"
    assert len(list(path.rglob("*.png"))) == 1
    assert not list((tmp_path / "cache").rglob("frame-*.png"))
    assert len(list((tmp_path / "cache").rglob("originals/*.png"))) == 5
