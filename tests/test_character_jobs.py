import io
import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

import server
from tvagent.character_plan import character_sheets
from tvagent import minimax_h3
from tvagent.comfyui import ComfyUIBackend
from tvagent.storage import save_attachment


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(server, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(server, "WEB_CONFIG_PATH", tmp_path / "web.json")
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "CANCEL_EVENTS", {})

    def run(**body):
        job_id = str(len(server.JOBS))
        server.JOBS[job_id] = {}
        server.CANCEL_EVENTS[job_id] = threading.Event()
        server.run_job(job_id, {"provider": "openai", "width": 96, "height": 144, **body})
        return job_id, server.JOBS[job_id]
    return run


def png():
    data = io.BytesIO()
    Image.new("RGB", (64, 64), "blue").save(data, format="PNG")
    return data.getvalue()


def test_reference_only_and_verbal_layout(studio):
    ref = save_attachment(server.UPLOAD_DIR, "本人.png", png())
    _, result = studio(references=[ref["id"]], promptOnly=True)
    assert result["status"] == "done" and "identity reference" in result["prompt"]
    _, job = studio(message="只要正侧背，不要特写", layout="default", promptOnly=True)
    assert "Exactly THREE depictions" in job["prompt"] and "vertical 2:3" in job["prompt"]
    assert "horizontal" not in job["prompt"]
    _, job = studio(message="左侧上下两张细节特写", promptOnly=True)
    assert "Exactly FIVE depictions" in job["prompt"]


def test_independent_characters_and_outfits(studio):
    _, job = studio(message="生成五个不同角色，分别为医生、教师、厨师、工人和记者，每人单独一张", promptOnly=True)
    roles = ["医生", "教师", "厨师", "工人", "记者"]
    assert len(job["results"]) == len(roles)
    for role, result in zip(roles, job["results"]):
        assert role in result["prompt"]
        assert sum(other in result["prompt"] for other in roles) == 1
    sheets, looks = character_sheets("同一位女教师，三套穿搭", "蓝夹克、灰卫衣和绿裙子", "老师")
    assert looks and [s.outfit for s in sheets] == ["蓝夹克", "灰卫衣", "绿裙子"]


@pytest.mark.parametrize("message", [
    "画一个女工程师，背景里不要出现三个人", "画一个三人乐队的女主唱", "三个角色中的一位教师",
])
def test_incidental_counts_do_not_create_billable_sheets(message):
    sheets, _ = character_sheets(message, "", "角色")
    assert len(sheets) == 1


def test_batch_identity_and_selected_result_revision(studio):
    with patch.object(server, "cloud_request", return_value=(png(), {})) as render:
        job_id, batch = studio(message="同一名教师，两套穿搭：黑夹克、蓝衬衫", layout="three_only")
        assert batch["status"] == "done", batch
        first_path, = render.call_args_list[1].args[3]
        assert render.call_args_list[0].args[3] == [] and first_path == Path(batch["image_path"])
        assert "蓝衬衫" in render.call_args_list[1].args[2]
        second = batch["results"][1]
        ref = save_attachment(server.UPLOAD_DIR, "围巾.png", png())
        _, edit = studio(message="加上新图里的围巾", revisionOf=job_id, revisionImage=second["imageUrl"],
                         references=[ref["id"]])
        assert edit["status"] == "done", edit
        prior, scarf = render.call_args.args[3]
        assert prior != first_path and prior.is_file() and scarf == Path(ref["path"])
        assert "Exactly THREE depictions" in edit["prompt"] and "蓝衬衫" in edit["prompt"]
        assert "supplies details for the requested edit" in edit["prompt"]


def test_character_minimax_revision_uses_selected_sheet_as_edit_base(studio, tmp_path):
    with patch.object(server, "cloud_request", return_value=(png(), {})):
        previous_id, previous = studio(message="生成餐厅女服务员", width=1672, height=941)
    base = Path(previous["image_path"])
    reference = save_attachment(server.UPLOAD_DIR, "制服.png", png())
    cfg = server.load_config()
    input_dir = tmp_path / "comfy_input"
    cfg["comfyui"].update(input_dir=str(input_dir), registry_dir=str(tmp_path / "leases"))

    def render(backend, graph, save_node, seed, cancel_event, prompt_preview_node):
        nodes = {node["class_type"]: node["inputs"] for node in graph.values()}
        files = json.loads(nodes["H3MultiImageInput"]["files_json"])
        assert [(input_dir / name).read_bytes() for name in files] == [base.read_bytes(), png()]
        conditioning = nodes["H3MultiImageConditioning"]
        assert (conditioning["width"], conditioning["height"]) == (1664, 944)
        enhancer = nodes["H3MultiImageTextGenerate"]
        for key in ("first_image", "other_images"):
            assert enhancer[key] == conditioning[key]
        assert graph[prompt_preview_node]["class_type"] == "PreviewAny"
        assert nodes["KSampler"]["seed"] == seed == 123
        return png(), {"seed": seed}

    with (patch.object(server, "load_config", return_value=cfg),
          patch.object(ComfyUIBackend, "_run_workflow", render),
          patch.object(ComfyUIBackend, "check_minimax_h3_models", return_value=[]) as check):
        _, edited = studio(message="要穿裙子，餐厅制服", revisionOf=previous_id,
                          revisionImage=previous["imageUrl"], references=[reference["id"]],
                          provider="comfyui", local_model=minimax_h3.MODEL_ID, seed=123,
                          width=1672, height=941)
    assert edited["status"] == "done", edited
    check.assert_called_once_with(True, edit=True)
    with Image.open(edited["image_path"]) as image:
        assert image.size == (1672, 941)
    assert "要穿裙子，餐厅制服" in edited["prompt"]


def test_batch_preserves_completed_items_when_next_item_fails(studio):
    with patch.object(server, "cloud_request", side_effect=[(png(), {}), RuntimeError("temporary")]):
        _, batch = studio(message="两个不同角色：教师、医生")
    assert batch["status"] == "error"
    assert len(batch["results"]) == 1 and batch["results"][0]["imageUrl"]


def test_transparency_error_leaves_no_completed_image(studio):
    with patch.object(server, "cloud_request", return_value=(png(), {})) as render:
        _, job = studio(message="医生", background="transparent")
    assert render.call_args.args[1]["require_transparency"] is True
    assert job["status"] == "error" and not list(server.OUTPUT_ROOT.rglob("*.png"))
