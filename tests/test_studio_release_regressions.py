from pathlib import Path
from unittest.mock import Mock

import pytest

import server
from tvagent import config
from tvagent.provider_settings import save_profile, snapshot_provider
from tvagent.studio_instance import choose_window, installation_id
from tvagent.utils import AgentError


def test_running_instance_reuses_remembered_port(tmp_path, monkeypatch):
    record = tmp_path / "studio.json"
    bind = Mock(return_value=Mock(server_port=18766))
    monkeypatch.setattr("tvagent.studio_instance.matches_instance", lambda *_: False)
    listener, url = choose_window(record, tmp_path, bind)
    assert listener.server_port == 18766 and url.endswith(":18766")
    assert record.is_file()
    signature = installation_id(tmp_path)
    monkeypatch.setattr(
        "tvagent.studio_instance.matches_instance",
        lambda address, expected: address.endswith(":18766") and signature == expected,
    )
    bind.reset_mock()
    assert choose_window(record, tmp_path, bind) == (None, url)
    bind.assert_not_called()


def test_existing_config_rereads_persisted_profile_and_removal(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("CUSTOM_OPENAI_API_KEY", "synthetic-environment")
    first = config.load_config(config.CONFIG_PATH)
    second = config.load_config(config.CONFIG_PATH)
    body = {"provider": "custom_openai", "baseUrl": "https://example.invalid/v1", "model": "image-first"}
    env_file = tmp_path / ".env"
    save_profile(first, {**body, "apiKey": "synthetic-new"}, env_file)
    pinned = snapshot_provider(second, "custom_openai")
    assert pinned["model"] == "image-first"
    assert config.get_api_key(pinned) == "synthetic-new"
    save_profile(first, {**body, "model": "image-second", "clearKey": True}, env_file)
    current = snapshot_provider(second, "custom_openai")
    assert current["model"] == "image-second"
    assert config.get_api_key(current) == ""
    assert config.get_api_key(pinned) == "synthetic-new"


def test_replay_uses_persisted_parameters_and_optional_original_seed(monkeypatch):
    chat = "fixture"
    job = "a" * 32
    stored = {"message": "原提示词", "width": 1024, "seed": 381}
    fingerprint = "stored profile"
    old = {"status": "done", "replayRequest": stored, "replaySupported": True,
           "replaySeed": 381, "replayFingerprint": fingerprint}
    monkeypatch.setattr(server, "lookup_job", lambda *_: old)
    monkeypatch.setattr(server, "load_job_receipt", lambda owner, *_: {"chatId": chat} if owner == chat else None)
    replay = server.replay_source(chat, {"replayOf": job, "replayExact": True, "width": 4096})
    assert replay == {**stored, "chatId": chat, "_resumeFingerprint": fingerprint}
    assert server.replay_source(chat, {"replayOf": job})["seed"] == 0
    with pytest.raises(AgentError, match="找不到"):
        server.replay_source("different", {"replayOf": job})
    old["replaySupported"] = False
    with pytest.raises(AgentError, match="种子"):
        server.replay_source(chat, {"replayOf": job, "replayExact": True})


def test_replay_profile_changes_when_cloud_model_or_comfy_address_changes():
    cloud = {"kind": "openai_compatible", "base_url": "https://example.invalid/v1", "model": "a"}
    assert server.replay_fingerprint({}, "fixture", cloud, "") != server.replay_fingerprint(
        {}, "fixture", {**cloud, "model": "b"}, ""
    )
    local = {"comfyui": {"base_url": "http://127.0.0.1:8188", "models": {"unet": "test"}}}
    before = server.replay_fingerprint(local, "comfyui", {"kind": "comfyui"}, "qwen")
    local["comfyui"]["base_url"] = "http://127.0.0.1:8189"
    assert before != server.replay_fingerprint(local, "comfyui", {"kind": "comfyui"}, "qwen")


def test_original_seed_replays_end_to_end_and_changed_destination_is_blocked(tmp_path, monkeypatch):
    import io
    import time
    from PIL import Image

    cfg = config.load_config(config.CONFIG_PATH)
    monkeypatch.setattr(server, "load_config", lambda: cfg)
    monkeypatch.setattr(server, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(server, "UPLOAD_DIR", tmp_path / "uploads")
    payload = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(payload, format="PNG")
    backend = Mock()
    backend.check_models.return_value = []
    seeds = []

    def render(**request):
        seeds.append(request["seed"])
        return payload.getvalue(), {"seed": request["seed"]}

    backend.generate.side_effect = render
    monkeypatch.setattr(server, "ComfyUIBackend", Mock(return_value=backend))
    chat_id = "replay-studio"
    initial = server.submit_generation({
        "chatId": chat_id, "submissionId": "first", "mode": "free", "provider": "comfyui",
        "local_model": server.minimax_h3.QWEN_MODEL_ID, "seed": 137, "width": 64, "height": 64,
        "message": "一只蓝色杯子",
    })

    def wait(job_id):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = server.lookup_job(job_id, chat_id)
            if row and row["status"] in ("done", "error"):
                return row
            time.sleep(.02)
        pytest.fail("任务未在时限内结束")

    assert wait(initial)["replaySeed"] == 137
    exact = server.submit_generation({
        "chatId": chat_id, "submissionId": "exact", "replayOf": initial, "replayExact": True,
    })
    assert wait(exact)["status"] == "done"
    assert seeds == [137, 137]
    cfg["comfyui"]["base_url"] = "http://127.0.0.1:9188"
    changed = server.submit_generation({
        "chatId": chat_id, "submissionId": "changed", "replayOf": initial,
    })
    assert "原任务的模型或接口地址已更改" in wait(changed)["error"]
    assert seeds == [137, 137]
