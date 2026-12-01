"""Offline smoke tests: no ComfyUI server or API key required."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tvagent import minimax_h3
from tvagent.prompt_builder import build_prompt
from tvagent.workflows import build_qwen21_workflow, make_white_png


def test_prompt_contains_skill_invariants():
    spec = {
        "character": {"age": "49岁", "identity": "程序员", "face": "长方脸，灰鬓"},
        "outfit": "橄榄灰夹克，米白Polo",
    }
    prompt = build_prompt(spec)
    for phrase in (
        "horizontal 16:9",
        "LEFT approximately 42%",
        "exactly THREE separated full-body views",
        "Exactly FOUR depictions",
        "strict 90-degree SIDE PROFILE",
        "direct 180-degree BACK",
        "No text, labels, logos, watermarks",
    ):
        assert phrase in prompt, phrase
    assert not any(line.startswith(" ") for line in prompt.splitlines())


def test_three_only_layout():
    prompt = build_prompt({"character": "男孩", "outfit": "冬装", "layout": "three_only"})
    assert "Exactly THREE depictions" in prompt
    assert "No close-up portrait" in prompt


def test_workflow_links():
    wf = build_qwen21_workflow(
        prompt="test",
        negative_prompt="bad",
        models={"unet": "u.safetensors", "clip": "c.safetensors", "vae": "v.safetensors"},
        image_files=["identity.png", "style.png"],
        width=1536,
        height=864,
        seed=42,
        steps=25,
        cfg=1.0,
        sampler="euler",
        scheduler="simple",
        denoise=1.0,
    )
    assert wf["1"]["class_type"] == "UNETLoader"
    assert wf["2"]["inputs"]["type"] == "qwen_image"
    inputs = wf["6"]["inputs"]
    assert inputs["images.image_1"] == ["4", 0]
    assert inputs["images.image_2"] == ["5", 0]
    assert not any(key.startswith("image_") for key in inputs)
    assert wf["7"]["inputs"]["positive"] == ["6", 0]
    assert wf["7"]["inputs"]["negative"] == ["6", 1]
    assert wf["7"]["inputs"]["latent_image"] == ["6", 2]
    assert wf["9"]["class_type"] == "SaveImage"


def test_white_png(tmp_path):
    path = make_white_png(64, 32, tmp_path / "white.png")
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(data) > 100


def test_minimax_h3_character_reference_slots_keep_their_roles():
    refs = ["identity.png", "style.png"]
    prompt = build_prompt({"character": "成年自行车技师", "outfit": "橙色围裙", "reference_images": refs},
                          reference_syntax="minimax_h3")
    assert "<Picture 1> is the identity reference" in prompt
    assert "<Picture 2> is layout/style reference only" in prompt
    workflow = minimax_h3.build_workflow(prompt, 42, "character", {"expand_prompt": False},
                                         size=(1672, 941), image_files=refs)
    condition = workflow[minimax_h3.CONDITIONING_NODE]["inputs"]
    assert (condition["width"], condition["height"]) == (1664, 944)
    assert minimax_h3.RESOLUTION_NODE not in workflow
    for index, ref in enumerate(refs, 1):
        node, output = condition[f"images.image_{index}"]
        assert output == 0
        assert workflow[node] == {"class_type": "LoadImage", "inputs": {"image": ref}}


if __name__ == "__main__":
    import tempfile

    test_prompt_contains_skill_invariants()
    test_three_only_layout()
    test_workflow_links()
    with tempfile.TemporaryDirectory() as td:
        test_white_png(Path(td))
    print("all smoke tests passed")
