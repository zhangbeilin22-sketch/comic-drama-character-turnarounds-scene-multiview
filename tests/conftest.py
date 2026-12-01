import pytest

import server
from tvagent import comfy_cleanup


@pytest.fixture(autouse=True)
def isolate_file_ownership(tmp_path, monkeypatch):
    # Even old API calls take the same file locks as chat-aware generation.
    monkeypatch.setattr(server, "CHAT_STATE_ROOT", tmp_path / "private" / "chats")
    monkeypatch.setattr(comfy_cleanup, "REGISTRY", tmp_path / "private" / "comfy")
