import io
import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

import server
from tvagent import minimax_h3
from tvagent.comfyui import ComfyUIBackend
from tvagent.storage import save_attachment
from tvagent.styles import free_style_options, style_options
from tvagent.workflows import build_qwen21_workflow


def run_job(**body):
    with (
        patch.object(server, "JOBS", {"test": {}}),
        patch.object(server, "CANCEL_EVENTS", {"test": threading.Event()}),
        patch.object(server, "load_web_config", return_value={"free_style_preset": "none", "free_style": ""}),
    ):
        server.run_job("test", {"mode": "free", "provider": "comfyui", **body})
        return server.JOBS["test"]


def test_raw_prompt_bypasses_both_skills():
    prompt = "  雨夜街角的唱片店\n\n宽镜头，暖黄色灯光。  "
    job = run_job(message=prompt, promptOnly=True, layout="three_only", background="white",
                  outfit="忽略的服装描述", extra="忽略的模板字段")
    assert job["status"] == "done", job
    assert job["prompt"] == prompt
    assert job["style_preset"] == "none"
    assert {style["id"] for style in free_style_options()} == {"none", *(style["id"] for style in style_options())}


def test_free_presets_only_append_style():
    job = run_job(message="给唱片店设计一张海报", promptOnly=True, style_preset="watercolor")
    assert job["status"] == "done", job
    assert job["prompt"].startswith("给唱片店设计一张海报\n\n画风：手绘水彩")
    assert job["style_label"] == "水彩插画"
    assert "character" not in job["prompt"]


def test_free_revision_passes_raw_instruction_and_references(tmp_path):
    output_root = tmp_path / "output"
    previous = output_root / "imagegen" / "previous.png"
    upload_dir = tmp_path / "uploads"
    reference = upload_dir / "reference.png"
    previous.parent.mkdir(parents=True)
    upload_dir.mkdir()
    png = io.BytesIO()
    Image.new("RGBA", (64, 64), (0, 10, 20, 125)).save(png, format="PNG")
    previous.write_bytes(png.getvalue())
    reference.write_bytes(png.getvalue())
    with patch.object(server, "UPLOAD_DIR", upload_dir), patch.object(server, "OUTPUT_ROOT", output_root), patch.object(
        server, "cloud_request", return_value=(png.getvalue(), {})
    ) as render:
        job = run_job(provider="openai", message="把招牌改成红色", width=64, height=64,
                      revisionOf="previous-job", revisionImage="/output/imagegen/previous.png",
                      references=[str(reference)])
    assert job["status"] == "done", job
    assert render.call_args.args[2:] == ("把招牌改成红色", [previous, reference], "64x64")
    assert job["image_path"].endswith("01_作品_自由生图.png")
    with Image.open(job["image_path"]) as image:
        assert image.getpixel((0, 0)) == (0, 10, 20, 125)


def test_free_comfy_text_generation_does_not_load_a_white_reference(tmp_path):
    png = io.BytesIO()
    Image.new("RGB", (64, 64), "blue").save(png, format="PNG")
    with patch.object(server, "OUTPUT_ROOT", tmp_path), patch.object(server, "ComfyUIBackend") as factory:
        backend = factory.return_value
        backend.check_models.return_value = []
        backend.generate.return_value = (png.getvalue(), {})
        job = run_job(message="蓝色天空", width=64, height=64)
    assert job["status"] == "done", job
    backend.prepare_images.assert_not_called()
    assert backend.generate.call_args.kwargs["negative_prompt"] == ""
    workflow = build_qwen21_workflow(
        prompt="蓝色天空", negative_prompt="", models={"unet": "u", "clip": "c", "vae": "v"},
        image_files=[], width=1024, height=1536, seed=1, steps=25, cfg=1,
        sampler="euler", scheduler="simple", denoise=1,
    )
    assert not any(node["class_type"] == "LoadImage" for node in workflow.values())
    sampler = next(node for node in workflow.values() if node["class_type"] == "KSampler")
    latent_id, _ = sampler["inputs"]["latent_image"]
    assert workflow[latent_id]["class_type"] == "EmptySD3LatentImage"
    assert workflow[latent_id]["inputs"] == {"width": 1024, "height": 1536, "batch_size": 1}


def test_minimax_h3_switch_preserves_workflow_defaults_and_skips_expansion_models():
    defaults, size = minimax_h3.resolve_options(None)
    assert size == (2048, 2048)
    assert defaults["expand_prompt"] is True
    expanded = minimax_h3.build_workflow("夜景", 7, "test", defaults)
    options, size = minimax_h3.resolve_options({
        "aspect_ratio": "9:16 (Portrait Widescreen)", "megapixels": 0.25,
        "multiple": 64, "expand_prompt": False,
    })
    assert size == (384, 704)
    raw = minimax_h3.build_workflow("夜景", 7, "test", options)
    assert raw["14"]["inputs"] == {"aspect_ratio": "9:16 (Portrait Widescreen)", "megapixels": 0.25, "multiple": 64}
    assert raw["23:24"]["inputs"]["value"] == "夜景"
    assert raw["23:22"]["inputs"] == {"switch": False, "on_false": ["23:24", 0]}
    assert not any(node["class_type"] == "TextGenerateV2" for node in raw.values())
    assert expanded["23:22"]["inputs"]["switch"] is True
    assert expanded["23:16"]["inputs"]["clip_name"].endswith("qwen3.5_9b_w4a8_gptq.safetensors")
    sampler = raw["23:7"]["inputs"]
    assert (sampler["steps"], sampler["cfg"], sampler["sampler_name"], sampler["scheduler"]) == (6, 1, "euler", "simple")


def test_free_minimax_h3_saves_the_resolved_dimensions_and_expanded_prompt(tmp_path):
    png = io.BytesIO()
    Image.new("RGB", (320, 320), "blue").save(png, format="PNG")
    h3 = {"megapixels": 0.1}
    with patch.object(server, "OUTPUT_ROOT", tmp_path), patch.object(server, "ComfyUIBackend") as factory:
        backend = factory.return_value
        backend.check_minimax_h3_models.return_value = []
        backend.generate_minimax_h3.return_value = (png.getvalue(), {"effective_prompt": "A blue sky."})
        job = run_job(message="蓝色天空", width=64, height=64, free_local_model=minimax_h3.MODEL_ID, minimax_h3=h3)
    assert job["status"] == "done", job
    assert (job["width"], job["height"], job["prompt"]) == (320, 320, "A blue sky.")
    backend.check_models.assert_not_called()
    backend.prepare_images.assert_not_called()
    backend.check_minimax_h3_models.assert_called_once_with(True)
    log = Path(job["logPath"]).read_text(encoding="utf-8")
    assert "蓝色天空" in log and "A blue sky." in log


@pytest.mark.parametrize("revision", [False, True])
def test_free_uploads_use_ordered_h3_edit_graph_and_preserve_options(tmp_path, revision):
    upload_dir = tmp_path / "uploads"
    output_dir = tmp_path / "output"
    input_dir = tmp_path / "comfy_input"
    cfg = server.load_config()
    cfg["comfyui"].update(input_dir=str(input_dir), registry_dir=str(tmp_path / "leases"))
    buf = io.BytesIO()
    Image.new("RGB", (80, 64), "navy").save(buf, "PNG")
    blue = buf.getvalue()
    buf = io.BytesIO()
    Image.new("RGB", (64, 80), "cyan").save(buf, "PNG")
    cyan = buf.getvalue()
    upload = save_attachment(upload_dir, "颜色参考.png", cyan)
    body = {"references": [upload["id"]], "message": ""}
    if revision:
        previous = output_dir / "imagegen" / "previous.png"
        previous.parent.mkdir(parents=True)
        previous.write_bytes(blue)
        body.update(revisionImage="/output/imagegen/previous.png", revisionOf="first-job",
                    message="把图一的背景改为图二的颜色", style_preset="watercolor")

    def render(backend, graph, save_node, seed, cancel_event, prompt_preview_node):
        inputs = {node["class_type"]: node["inputs"] for node in graph.values()}
        names = json.loads(inputs["H3MultiImageInput"]["files_json"])
        assert [(input_dir / name).read_bytes() for name in names] == ([blue, cyan] if revision else [cyan])
        conditioning = inputs["H3MultiImageConditioning"]
        assert conditioning["first_image"] != conditioning["other_images"]
        if revision:
            expansion = inputs["H3MultiImageTextGenerate"]
            assert expansion["first_image"] == conditioning["first_image"]
            assert expansion["other_images"] == conditioning["other_images"]
        else:
            assert "H3MultiImageTextGenerate" not in inputs
        assert inputs["KSampler"]["seed"] == seed == 123
        assert graph[save_node]["class_type"] == "SaveImage"
        assert graph[prompt_preview_node]["class_type"] == "PreviewAny"
        effective = "Edited blue background." if revision else None
        return blue, {"effective_prompt": effective} if effective else {}

    with (patch.object(server, "UPLOAD_DIR", upload_dir), patch.object(server, "OUTPUT_ROOT", output_dir),
          patch.object(server, "load_config", return_value=cfg),
          patch.object(ComfyUIBackend, "check_minimax_h3_models", return_value=[]) as check_models,
          patch.object(ComfyUIBackend, "_run_workflow", render)):
        job = run_job(**body, free_local_model=minimax_h3.QWEN_MODEL_ID, seed=123,
                      minimax_h3={"aspect_ratio": "9:16 (Portrait Widescreen)", "megapixels": 0.25,
                                  "multiple": 64, "expand_prompt": revision})
    assert job["status"] == "done", job
    check_models.assert_called_once_with(revision, edit=True)
    assert job["prompt"].strip()
    assert (job["width"], job["height"]) == (384, 704)
    assert not list(input_dir.iterdir())
    if revision:
        log = Path(job["logPath"]).read_text(encoding="utf-8")
        assert "图一的背景" in log and "画风：手绘水彩" in log and "Edited blue background." in log
