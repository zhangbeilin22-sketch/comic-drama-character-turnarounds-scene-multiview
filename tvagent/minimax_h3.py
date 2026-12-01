"""The supplied MiniMax H3 Image workflow with optional image conditioning."""

import json
import math
from copy import deepcopy

from .config import ROOT
from .storage import MAX_REFERENCES
from .utils import AgentError

MODEL_ID = "minimax_h3_image"
QWEN_MODEL_ID = "qwen_image_21"
SAVE_NODE = "9"
RESOLUTION_NODE = "14"
CONDITIONING_NODE = "23:5"
PROMPT_PREVIEW_NODE = "23:18"
EDIT_PROMPT_PREVIEW_NODE = "37"
SAMPLER_NODE = "23:7"
PROMPT_NODE = "23:24"
SWITCH_NODE = "23:22"
EXPANSION_NODES = ("23:15", "23:16", "23:17", "23:19", "23:20", "23:26")
MODEL_INPUTS = {
    "UNet": ("23:1", "29", "unet_name", "diffusion_models"),
    "CLIP": ("23:2", "30", "clip_name", "text_encoders"),
    "VAE": ("23:3", "31", "vae_name", "vae"),
    "扩写": ("23:16", "35", "clip_name", "text_encoders"),
}
ASPECT_RATIOS = {
    "1:1 (Square)": (1, 1),
    "2:3 (Portrait Photo)": (2, 3),
    "3:2 (Photo)": (3, 2),
    "3:4 (Portrait Standard)": (3, 4),
    "4:3 (Standard)": (4, 3),
    "9:16 (Portrait Widescreen)": (9, 16),
    "16:9 (Widescreen)": (16, 9),
    "21:9 (Ultrawide)": (21, 9),
}
MEGAPIXELS = {"min": 0.1, "max": 16.0, "step": 0.01}
MULTIPLES = tuple(range(8, 129, 4))

with (ROOT / "config" / "minimax_h3_image_t2i.json").open(encoding="utf-8") as file:
    _WORKFLOW = json.load(file)
with (ROOT / "config" / "minimax_h3_image_edit.json").open(encoding="utf-8") as file:
    _EDIT_WORKFLOW = json.load(file)


def model_files(expand_prompt=True, *, edit=False):
    workflow = _EDIT_WORKFLOW if edit else _WORKFLOW
    return {
        role: (folder, workflow[edit_node if edit else node]["inputs"][key])
        for role, (node, edit_node, key, folder) in MODEL_INPUTS.items()
        if expand_prompt or role != "扩写"
    }


def controls():
    return {
        "id": MODEL_ID,
        "defaultModel": QWEN_MODEL_ID,
        "aspectRatios": ASPECT_RATIOS,
        "megapixels": MEGAPIXELS,
        "multiples": MULTIPLES,
        "models": {role: filename for role, (_, filename) in model_files().items()},
        "editModels": {role: filename for role, (_, filename) in model_files(edit=True).items()},
        "sampling": {
            key: _WORKFLOW[SAMPLER_NODE]["inputs"][key]
            for key in ("steps", "cfg", "sampler_name", "scheduler")
        },
    }


def resolve_options(overrides, defaults=None):
    options = {**_WORKFLOW[RESOLUTION_NODE]["inputs"], "expand_prompt": _WORKFLOW[SWITCH_NODE]["inputs"]["switch"]}
    for values in (defaults, overrides):
        if values is not None:
            if not isinstance(values, dict):
                raise AgentError("MiniMax H3 Image 生成参数格式有误")
            options.update({key: values[key] for key in options.keys() & values.keys()})
    ratio, megapixels, multiple = (options[key] for key in ("aspect_ratio", "megapixels", "multiple"))
    if not isinstance(ratio, str) or ratio not in ASPECT_RATIOS:
        raise AgentError("请选择工作流支持的宽高比")
    if (type(megapixels) not in (int, float) or not MEGAPIXELS["min"] <= megapixels <= MEGAPIXELS["max"]
            or round(megapixels, 2) != megapixels):
        raise AgentError("百万像素须在 0.10 至 16.00 之间，最多两位小数")
    if type(multiple) is not int or multiple not in MULTIPLES:
        raise AgentError("倍数须在 8 至 128 之间，且为 4 的倍数")
    if type(options["expand_prompt"]) is not bool:
        raise AgentError("请选择是否开启提示词扩写")
    w_ratio, h_ratio = ASPECT_RATIOS[ratio]
    scale = math.sqrt(megapixels * 1024 * 1024 / (w_ratio * h_ratio))
    size = (round(w_ratio * scale / multiple) * multiple, round(h_ratio * scale / multiple) * multiple)
    return options, size


def _set_canvas(workflow, conditioning, options, size):
    if size is None:
        resolution = workflow[RESOLUTION_NODE]["inputs"]
        resolution.update({key: options[key] for key in resolution})
    else:
        # H3's image latent uses a 16-pixel scale. The Agent saves to the requested canvas.
        conditioning["width"], conditioning["height"] = (max(16, round(side / 16) * 16) for side in size)
        del workflow[RESOLUTION_NODE]


def build_edit_workflow(prompt, seed, save_prefix, options, image_files, *, size=None, reference_latents=True):
    if not 1 <= len(image_files) <= MAX_REFERENCES:
        raise AgentError(f"图片编辑需要 1 至 {MAX_REFERENCES} 张图片（含底图）")
    workflow = deepcopy(_EDIT_WORKFLOW)
    workflow["45"]["inputs"]["files_json"] = json.dumps(list(image_files), ensure_ascii=False)
    conditioning = workflow["32"]["inputs"]
    _set_canvas(workflow, conditioning, options, size)
    if not reference_latents:
        # A new camera view uses the master's visual features without anchoring its composition.
        del conditioning["vae"]
    if size is None:
        workflow["56"]["inputs"]["resize_type.megapixels"] = options["megapixels"]
        workflow["48"]["inputs"]["resize_type.multiple"] = options["multiple"]
    else:
        # The fixed-size sheet already supplies the base image. The H3 encoders
        # handle reference scaling independently of the fixed output canvas.
        for node in ("32", "34"):
            workflow[node]["inputs"]["first_image"] = ["45", 0]
        del workflow["56"], workflow["48"]
    workflow["43"]["inputs"]["value"] = prompt
    workflow["38"]["inputs"]["seed"] = seed
    workflow[SAVE_NODE]["inputs"]["filename_prefix"] = save_prefix
    if not options["expand_prompt"]:
        workflow["61"]["inputs"]["value"] = False
        del workflow["41"]["inputs"]["on_true"]
        for node in ("34", "35", "36", "39", "40", "44"):
            del workflow[node]
    elif not reference_latents:
        # Camera frames have a fixed canvas. The editor only consumes the caption,
        # so generate it directly instead of parsing the general editor's JSON.
        enhancer = workflow["34"]["inputs"]
        enhancer.update(prompt=["43", 0], thinking=False, max_length=768)
        workflow["36"]["inputs"]["value"] = (
            "Write one concrete English caption for an image editor that will show the location "
            "in <Picture 1> from the requested camera position. Examine the master image. "
            "Describe the target view, identifying visible landmarks by their actual appearance, "
            "and the changes in perspective, foreground, background and occlusion. For a 180-degree "
            "turnaround the master image's distant landmarks and everything attached to its far wall "
            "are now behind the lens. Omit them entirely from the caption. Show the backs of freestanding "
            "objects in the foreground and infer the previously unseen opposite boundary in the distance. "
            "Keep each object's own material and color, including the original ground color. "
            "Output only the finished visual description as plain text."
        )
        workflow["41"]["inputs"]["on_true"] = ["34", 0]
        for node in ("39", "40", "44"):
            del workflow[node]
    return workflow


def build_workflow(prompt, seed, save_prefix, options, *, size=None, image_files=(), reference_latents=True):
    workflow = deepcopy(_WORKFLOW)
    conditioning = workflow[CONDITIONING_NODE]["inputs"]
    _set_canvas(workflow, conditioning, options, size)
    for index, name in enumerate(image_files, start=1):
        node_id = str(100 + index)
        workflow[node_id] = {"class_type": "LoadImage", "inputs": {"image": name}}
        conditioning[f"images.image_{index}"] = [node_id, 0]
    if image_files and not reference_latents:
        # Keep visual conditioning through CLIP while allowing the camera to move off the source view.
        del conditioning["vae"]
    workflow[PROMPT_NODE]["inputs"]["value"] = prompt
    workflow[SAMPLER_NODE]["inputs"]["seed"] = seed
    workflow[SAVE_NODE]["inputs"]["filename_prefix"] = save_prefix
    if not options["expand_prompt"]:
        switch = workflow[SWITCH_NODE]["inputs"]
        switch["switch"] = False
        del switch["on_true"]
        for node in EXPANSION_NODES:
            del workflow[node]
    return workflow
