import io
import threading
import time
import zipfile
from unittest.mock import Mock

import pytest
from PIL import Image

import server
from tvagent import scenes
from tvagent.character_plan import character_sheets, requested_layout


def png(color):
    encoded = io.BytesIO()
    Image.new("RGB", (64, 72), color).save(encoded, "PNG")
    return encoded.getvalue()


@pytest.fixture
def studio(tmp_path, monkeypatch):
    config = {
        "providers": {"stub": {"kind": "openai_compatible", "model": "test"}},
        "comfyui": {"base_url": "http://first.test", "models": {"unet": "test"}},
    }
    monkeypatch.setattr(server, "load_config", lambda: config)
    monkeypatch.setattr(server, "WEB_CONFIG_PATH", tmp_path / "web.json")
    monkeypatch.setattr(server, "SCENE_CACHE_ROOT", tmp_path / "scenes")
    monkeypatch.setattr(server, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "CANCEL_EVENTS", {})
    return config


def run_direct(job_id, **body):
    server.JOBS[job_id] = {}
    server.CANCEL_EVENTS[job_id] = threading.Event()
    server.run_job(job_id, body)
    return server.JOBS[job_id]


@pytest.mark.parametrize(("message", "count"), [
    ("请给这三个角色中的第二位单独做三视图", 1),
    ("只画一个女医生，她是三个角色之一", 1),
    ("只画一个角色。故事里她会与两个不同人物互动。", 1),
    ("做三名女性角色，分别是医生、教师、警察", 3),
])
def test_intent_does_not_treat_a_group_as_a_batch_or_miss_gender(message, count):
    sheets, _ = character_sheets(message, "", "人物")
    assert len(sheets) == count
    assert requested_layout("只要正侧背，不需要两张细节特写", "default") == "three_only"


def test_edited_plan_controls_generated_descriptions(studio):
    body = {"mode": "character", "provider": "stub", "message": "做三个角色，分别为医生、教师、记者",
            "width": 128, "height": 80, "promptOnly": True}
    plan = server.preview_generation_plan(body)
    assert (plan["count"], plan["requestCount"], plan["cloud"]) == (3, 0, True)
    plan["sheets"] = [{"name": "店员", "character": "书店店员", "outfit": "绿色上衣"}]
    plan["layout"] = "three_only"
    job = run_direct("edited", **body, characterPlan=plan)
    assert job["status"] == "done"
    assert len(job["results"]) == 1
    assert "书店店员" in job["prompt"] and "绿色上衣" in job["prompt"]
    assert "Exactly THREE depictions" in job["prompt"]


@pytest.mark.parametrize(("broken_index", "expected"), [(0, [0, 1, 2, 3, 4]), (1, [1, 3, 4])])
def test_scene_reuses_healthy_frames_and_invalidates_old_master_dependents(tmp_path, broken_index, expected):
    prompts = [str(index) for index in range(5)]
    calls = []
    fail = True

    def render(prompt, inputs, index):
        calls.append(index)
        if fail and index == 3:
            raise RuntimeError("interrupted")
        return png("blue"), {"seed": index}

    with pytest.raises(RuntimeError, match="interrupted"):
        scenes.generate_sheet(prompts, [], 128, 144, render, checkpoint_dir=tmp_path)
    (tmp_path / f"frame-{broken_index:02d}.png").write_bytes(b"not a complete image")
    fail = False
    calls.clear()
    scenes.generate_sheet(prompts, [], 128, 144, render, checkpoint_dir=tmp_path)
    assert calls == expected


def test_scene_recovers_saved_result_after_state_write_failure(studio, monkeypatch):
    render = Mock(return_value=(png("navy"), {}))
    monkeypatch.setattr(server, "cloud_request", render)
    atomic_json = scenes.atomic_json
    fail = True

    def save(path, value):
        if fail and path.name == "state.json" and value["status"] == "completed":
            raise OSError("completion marker failed")
        atomic_json(path, value)

    monkeypatch.setattr(scenes, "atomic_json", save)
    original = run_direct("original", mode="scene", provider="stub", message="山谷", width=128, height=144)
    assert original["status"] == "error" and render.call_count == 5
    fail = False
    resumed = run_direct("retry", retryOf="original")
    assert resumed["status"] == "done" and render.call_count == 5
    assert len(list(server.OUTPUT_ROOT.rglob("*.png"))) == 1
    assert len(resumed["sceneFrames"]) == 5


def test_scene_retry_validates_actual_comfy_address(studio, monkeypatch):
    studio["providers"]["comfyui"] = {"kind": "comfyui"}
    backend = Mock()
    backend.check_models.return_value = []
    backend.generate.side_effect = [(png("navy"), {}), RuntimeError("interrupted")]
    mock_factory = Mock(return_value=backend)
    monkeypatch.setattr(server, "ComfyUIBackend", mock_factory)
    original = run_direct("original", mode="scene", provider="comfyui", message="山谷", width=128, height=144)
    assert original["status"] == "error" and original["retryable"]
    studio["comfyui"]["base_url"] = "http://second.test"
    resumed = run_direct("retry", retryOf="original")
    assert resumed["status"] == "error" and "已更改" in resumed["error"]
    assert backend.generate.call_count == 2


def test_only_selected_scene_view_changes_and_zip_contains_originals(studio, monkeypatch):
    rendered = []

    def render(event, profile, prompt, refs, size):
        rendered.append(refs)
        return png((len(rendered), 0, 0)), {"effective_prompt": f"rendered prompt {len(rendered)}"}

    monkeypatch.setattr(server, "cloud_request", render)
    chat_id = "new-scene-chat"

    def submit(**body):
        job = server.submit_generation({"chatId": chat_id, **body})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = server.lookup_job(job, chat_id)
            if result and result["status"] in ("done", "error"):
                assert result["status"] == "done", result
                return job, result
            time.sleep(0.01)
        pytest.fail("scene job did not finish")

    initial_id, initial = submit(mode="scene", provider="stub", message="小镇", width=128, height=144)
    assert len(rendered) == len(initial["sceneFrames"]) == 5
    new_id, redone = submit(mode="scene", rerenderOf=initial_id, sceneFrame=2)
    assert len(rendered) == 6 and initial["imageUrl"] != redone["imageUrl"]
    assert [frame["prompt"] for frame in redone["sceneFrames"]] == [
        "rendered prompt 1", "rendered prompt 2", "rendered prompt 6", "rendered prompt 4", "rendered prompt 5"]
    assert len(rendered[-1]) == 1 and rendered[-1][0].name == "frame-00.png"
    folder, _, result = scenes.load_scene_originals(server.SCENE_CACHE_ROOT, new_id, chat_id)
    packed = io.BytesIO()
    scenes.write_scene_zip(packed, folder, result, server.OUTPUT_ROOT)
    with zipfile.ZipFile(packed) as archive:
        assert len(archive.namelist()) == 7
        assert "场景设定图.png" in archive.namelist()
        assert "rendered prompt 6" in archive.read("实际提示词.txt").decode()
