import io
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

import server
from tvagent import minimax_h3
from tvagent.comfyui import ComfyUIBackend
from tvagent.scenes import generate_sheet, scene_prompts


class SceneSheetTests(unittest.TestCase):
    def test_each_tile_uses_master_and_occupies_its_own_cell(self):
        for side in (2, 3):
            with self.subTest(side=side):
                refs = ["uploaded.png"]
                _, prompts = scene_prompts("候车室", "", "realistic", "", side**2, refs, "", "comfyui")

                def render(prompt, inputs, index):
                    if index == 0:
                        self.assertEqual(inputs, refs)
                    else:
                        with Image.open(inputs[0]) as master:
                            self.assertEqual(master.getpixel((3, 3)), (0, 0, 0))
                    frame = Image.new("RGB", (48, 54), (index * 20, 0, 0))
                    data = io.BytesIO()
                    frame.save(data, format="PNG")
                    return data.getvalue(), {"seed": 123 + index}

                raw, meta = generate_sheet(prompts, refs, 193, 109, render)
                self.assertEqual(len(meta["frames"]), side**2 + 1)
                with Image.open(io.BytesIO(raw)) as sheet:
                    self.assertEqual(sheet.size, (193, 109))
                    for i in range(side**2):
                        row, col = divmod(i, side)
                        pixel = (int(96 + (col + 0.5) * 97 / side), int((row + 0.5) * 109 / side))
                        self.assertEqual(sheet.getpixel(pixel), ((i + 1) * 20, 0, 0))


@pytest.mark.parametrize(("source", "count"), [("text", 4), ("uploads", 9), ("revision", 4)])
def test_minimax_h3_routes_scene_frames_using_their_own_inputs(tmp_path, source, count):
    base = io.BytesIO()
    Image.new("RGB", (64, 80), "navy").save(base, format="PNG")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    request = {"mode": "scene", "provider": "comfyui", "local_model": minimax_h3.MODEL_ID,
               "message": "候车室", "scene_views": count, "width": 128, "height": 80, "seed": 4200}
    master_refs = []
    if source != "text":
        scene_ref = uploads / "place.png"
        Image.new("RGB", (128, 80), "white").save(scene_ref)
        master_refs.append(str(scene_ref))
        request["references"] = [str(scene_ref)]
    if source == "revision":
        previous_sheet = tmp_path / "imagegen" / "previous.png"
        previous_sheet.parent.mkdir()
        old = Image.new("RGB", (128, 80), "magenta")
        old.paste("green", (0, 0, 63, 80))
        old.paste("white", (63, 0, 65, 80))
        old.save(previous_sheet)
        request.update(revisionOf="original", revisionImage="/output/imagegen/previous.png",
                       message="把候车室墙壁改为蓝色")
    renders = []

    def render(prompt, seed, options, prefix, *, cancel_event, size, references, reference_latents, edit=False):
        index = seed - request["seed"]
        assert edit is bool(references)
        assert options["expand_prompt"] is edit
        assert size == (64, 80)
        if index:
            assert not reference_latents
            assert "<Picture 1>" in prompt
            master, = references
            assert Path(master).name == "frame-00.png"
            with Image.open(master) as image:
                assert image.getpixel((0, 0)) == (0, 0, 128)
        else:
            assert reference_latents
            if source == "revision":
                crop, *supplementary = references
                assert supplementary == master_refs
                with Image.open(crop) as extracted:
                    assert extracted.height == 80 and extracted.width in (63, 64)
                    assert extracted.getpixel((0, 0)) == (0, 128, 0)
                    assert extracted.getpixel((62, 79)) == (0, 128, 0)
                assert request["message"] in prompt
            else:
                assert references == master_refs
        renders.append((seed, references))
        if source == "text" and index == 2 and len(renders) == 3:
            raise RuntimeError("模拟机位生成中断")
        return base.getvalue(), {"seed": seed, "effective_prompt": prompt}

    jobs = {"scene": {}, "retry": {}}
    with (
        patch.object(server, "JOBS", jobs),
        patch.object(server, "CANCEL_EVENTS", {job: threading.Event() for job in jobs}),
        patch.object(server, "WEB_CONFIG_PATH", tmp_path / "web.json"),
        patch.object(server, "OUTPUT_ROOT", tmp_path),
        patch.object(server, "UPLOAD_DIR", uploads),
        patch.object(server, "SCENE_CACHE_ROOT", tmp_path / "scene-jobs"),
        patch.object(server, "ComfyUIBackend") as factory,
    ):
        backend = factory.return_value
        backend.check_minimax_h3_models.return_value = []
        backend.generate_minimax_h3.side_effect = render
        server.run_job("scene", request)
        result = jobs["scene"]
        if source == "text":
            assert result["status"] == "error" and result["retryable"], result
            assert [seed for seed, _ in renders] == [4200, 4201, 4202]
            server.run_job("retry", {"retryOf": "scene"})
            result = jobs["retry"]
    assert result["status"] == "done", result
    with Image.open(result["image_path"]) as sheet:
        assert sheet.size == (128, 80)
    expected_seeds = list(range(4200, 4200 + count + 1))
    if source == "text":
        expected_seeds.insert(2, 4202)
    assert [seed for seed, _ in renders] == expected_seeds
    assert len({refs[0] for _, refs in renders[1:]}) == 1
    assert not list((tmp_path / "scene-jobs").rglob("frame-*.png"))


@pytest.mark.parametrize("reference_latents", [False, True])
def test_h3_edit_camera_conditioning_keeps_visual_input(tmp_path, reference_latents):
    reference = tmp_path / "master.png"
    Image.new("RGB", (80, 64), "navy").save(reference)
    input_dir = tmp_path / "comfy-input"
    backend = ComfyUIBackend({"input_dir": str(input_dir), "registry_dir": str(tmp_path / "leases")})

    def render(graph, save_node, seed, cancel_event, prompt_preview_node):
        condition = graph["32"]["inputs"]
        enhancer = graph["34"]["inputs"]
        assert ("vae" in condition) is reference_latents
        source = graph["41"]["inputs"]["on_true"][0]
        if reference_latents:
            assert graph[source]["class_type"] == "JsonExtractString"
        else:
            assert graph[source]["class_type"] == "H3MultiImageTextGenerate"
            assert enhancer["thinking"] is False
        assert graph[condition["clip"][0]]["class_type"] == "CLIPLoader"
        assert graph["42"]["inputs"]["vae"] == ["31", 0]
        assert enhancer["first_image"] == condition["first_image"] == ["45", 0]
        assert enhancer["other_images"] == condition["other_images"] == ["45", 1]
        filename, = json.loads(graph["45"]["inputs"]["files_json"])
        assert (input_dir / filename).read_bytes() == reference.read_bytes()
        return b"", {}

    with patch.object(backend, "_run_workflow", side_effect=render):
        backend.generate_minimax_h3(
            "Move to the opposite side of the lake.", 42, {"expand_prompt": True}, "scene",
            size=(80, 64), references=[reference], edit=True, reference_latents=reference_latents,
        )
    assert not list(input_dir.iterdir())


def test_h3_scene_retry_reads_pre_edit_workflow_checkpoint(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setattr(server, "SCENE_CACHE_ROOT", cache)
    monkeypatch.setattr(server, "OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr(server, "WEB_CONFIG_PATH", tmp_path / "web.json")
    monkeypatch.setattr(server, "JOBS", {"original": {}, "resumed": {}})
    monkeypatch.setattr(server, "CANCEL_EVENTS", {key: threading.Event() for key in server.JOBS})
    data = io.BytesIO()
    Image.new("RGB", (64, 80), "olive").save(data, "PNG")
    png = data.getvalue()

    with patch.object(server, "ComfyUIBackend") as factory:
        backend = factory.return_value
        backend.check_minimax_h3_models.return_value = []
        backend.generate_minimax_h3.side_effect = [(png, {"seed": 120}), RuntimeError("stop")]
        server.run_job("original", {"provider": "comfyui", "local_model": minimax_h3.MODEL_ID,
                                    "mode": "scene", "message": "山谷", "width": 128, "height": 80,
                                    "seed": 120, "scene_views": 4})
        assert server.JOBS["original"]["status"] == "error"

        # Old requests used the reference-conditioned T2I graph for every camera.
        # The saved master, frame plan, and absence of a routing flag identify such a checkpoint.
        folder = cache / "job-original"
        request_file = folder / "request.json"
        request = json.loads(request_file.read_text(encoding="utf-8"))
        del request["h3_image_edit"]
        request_file.write_text(json.dumps(request), encoding="utf-8")
        _, prompts = scene_prompts("山谷", "", "realistic", "", 4, [], "", "minimax_h3_legacy")
        plan_file = folder / "plan.json"
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        plan_file.write_text(json.dumps({**plan, "prompts": prompts}), encoding="utf-8")

        backend.generate_minimax_h3.reset_mock(side_effect=True)
        backend.generate_minimax_h3.return_value = (png, {})
        server.run_job("resumed", {"retryOf": "original"})
        calls = backend.generate_minimax_h3.call_args_list
    assert server.JOBS["resumed"]["status"] == "done", server.JOBS["resumed"]
    assert [call.args[1] for call in calls] == [121, 122, 123, 124]
    for call, prompt in zip(calls, prompts[1:]):
        assert call.args[0] == prompt and call.args[2]["expand_prompt"] is False
        assert call.kwargs.get("edit", False) is False
        assert call.kwargs["references"] == [str(folder / "frame-00.png")]
        assert call.kwargs["reference_latents"] is False
