import io
import threading
from contextlib import ExitStack
from unittest.mock import Mock

import pytest
from PIL import Image

import server
from tvagent import minimax_h3
from tvagent.storage import save_attachment


@pytest.fixture
def generate(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(server, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(server, "WEB_CONFIG_PATH", tmp_path / "web.json")
    backend = Mock()
    backend.check_minimax_h3_models.return_value = []
    png = io.BytesIO()
    Image.new("RGB", (96, 64), "navy").save(png, "PNG")
    backend.generate_minimax_h3.return_value = (png.getvalue(), {})
    monkeypatch.setattr(server, "ComfyUIBackend", Mock(return_value=backend))

    def run(message, uploads=()):
        files = [save_attachment(server.UPLOAD_DIR, name, png.getvalue()) for name in uploads]
        body = {
            "provider": "comfyui", "mode": "character", "local_model": minimax_h3.MODEL_ID,
            "width": 96, "height": 64, "seed": 123, "message": message,
            "references": [f["id"] for f in files],
        }
        with ExitStack() as resources:
            result = server._generate_job("test", body, threading.Event(), Mock(), resources)
        return result, backend, [f["path"] for f in files]

    return run


def assert_routes(backend, expected_inputs):
    calls = backend.generate_minimax_h3.call_args_list
    assert len(calls) == len(expected_inputs)
    for call, inputs in zip(calls, expected_inputs):
        assert call.kwargs["references"] == inputs
        assert call.kwargs.get("edit", False) is bool(inputs)
        assert call.args[2]["expand_prompt"] is bool(inputs)
        assert call.kwargs["size"] == (96, 64)
    # A mixed batch needs both sets of weights. An edit-only installation
    # should also work without the text-to-image weights, and vice versa.
    checked = {
        (check.kwargs.get("edit", False), check.args[0])
        for check in backend.check_minimax_h3_models.call_args_list
    }
    assert checked == {(bool(inputs), bool(inputs)) for inputs in expected_inputs}


def test_text_only_character_uses_text_to_image(generate):
    _, backend, _ = generate("穿着衬衫的教师")
    assert_routes(backend, [[]])


def test_first_sheet_with_uploaded_references_uses_edit(generate):
    _, backend, files = generate("", ["身份.png", "画风.png"])
    assert_routes(backend, [files])


def test_same_person_outfits_use_first_generated_sheet_as_edit_base(generate):
    result, backend, _ = generate("同一位教师，三套穿搭：蓝夹克、灰卫衣和绿裙子")
    first_sheet = result["image_path"]
    assert_routes(backend, [[], [first_sheet], [first_sheet]])
    for call, outfit in zip(backend.generate_minimax_h3.call_args_list, ["蓝夹克", "灰卫衣", "绿裙子"]):
        assert outfit in call.args[0]


def test_different_people_without_remaining_references_return_to_text_to_image(generate):
    _, backend, files = generate("两个不同角色：教师、医生", ["首个角色.png"])
    assert_routes(backend, [files, []])
