"""One ordered image picker for the MiniMax H3 Image edit workflow."""

import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps
import torch

import folder_paths
from comfy_api.latest import ComfyExtension, io
from comfy_extras.nodes_minimax_h3 import MiniMaxH3ImageConditioning
from comfy_extras.nodes_textgen import TextGenerateV2


WEB_DIRECTORY = "./web"
MAX_IMAGES = 50  # TextGenerateV2 provides 50 native image slots.
ReferenceImages = io.Custom("H3_REFERENCE_IMAGES")


def input_files(files_json):
    try:
        names = json.loads(files_json)
    except (TypeError, ValueError) as exc:
        raise ValueError("图片清单无效，请重新添加图片。") from exc
    if not isinstance(names, list) or not names:
        raise ValueError("请先在多图窗口添加一张底图。")
    if len(names) > MAX_IMAGES:
        raise ValueError(f"最多可添加 {MAX_IMAGES} 张图片（含底图）。")
    root = Path(folder_paths.get_input_directory()).resolve()
    paths = []
    for number, name in enumerate(names, 1):
        if not isinstance(name, str) or not name or "\x00" in name or ":" in name:
            raise ValueError(f"第 {number} 张图片的文件名无效。")
        relative = Path(name.replace("\\", "/"))
        if relative.anchor or ".." in relative.parts:
            raise ValueError(f"第 {number} 张图片必须来自 ComfyUI 的 input 目录。")
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"找不到第 {number} 张图片 {name}，请重新上传。")
        paths.append(path)
    return paths


def load_still(path, number):
    try:
        with Image.open(path) as source:
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError(f"第 {number} 张图片 {path.name} 含有多帧，请添加静态图片。")
            frame = ImageOps.exif_transpose(source)
            if frame.mode.startswith("I;16") or (frame.mode == "I" and source.format == "PNG"):
                # Preserve grayscale levels when a 16-bit PNG is converted to RGB.
                frame = frame.convert("F").point(lambda value: value / 257).convert("L")
            rgb = np.array(frame.convert("RGB"), dtype=np.float32)
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f"无法读取第 {number} 张图片 {path.name}。") from exc
    rgb /= 255.0
    return torch.from_numpy(rgb).unsqueeze(0)


class H3MultiImageInput(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="H3MultiImageInput",
            display_name="H3 多图输入",
            category="image/MiniMax H3",
            inputs=[io.String.Input("files_json", default="[]")],
            outputs=[
                io.Image.Output("first_image", display_name="底图"),
                ReferenceImages.Output("other_images", display_name="参考图"),
            ],
        )

    @classmethod
    def validate_inputs(cls, files_json):
        try:
            input_files(files_json)
        except (OSError, ValueError) as exc:
            return str(exc)
        return True

    @classmethod
    def fingerprint_inputs(cls, files_json):
        hashes = []
        for path in input_files(files_json):
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
            hashes.append(digest.hexdigest())
        return hashes

    @classmethod
    def execute(cls, files_json):
        pictures = [
            load_still(path, number)
            for number, path in enumerate(input_files(files_json), 1)
        ]
        return io.NodeOutput(pictures[0], tuple(pictures[1:]))


def multi_image_schema(schema, node_id, display_name):
    schema.node_id = node_id
    schema.display_name = display_name
    slot = next(i for i, entry in enumerate(schema.inputs) if entry.id == "images")
    schema.inputs[slot:slot + 1] = [
        io.Image.Input("first_image", display_name="底图"),
        ReferenceImages.Input("other_images", display_name="参考图"),
    ]
    return schema


def ordered_slots(first_image, other_images, prefix):
    return {
        f"{prefix}{i}": picture
        for i, picture in enumerate((first_image, *other_images), 1)
    }


class H3MultiImageConditioning(MiniMaxH3ImageConditioning):
    @classmethod
    def define_schema(cls):
        return multi_image_schema(super().define_schema(), "H3MultiImageConditioning", "MiniMax H3 多图条件")

    @classmethod
    def execute(cls, first_image, other_images, **kwargs):
        return super().execute(images=ordered_slots(first_image, other_images, "image_"), **kwargs)


class H3MultiImageTextGenerate(TextGenerateV2):
    @classmethod
    def define_schema(cls):
        return multi_image_schema(super().define_schema(), "H3MultiImageTextGenerate", "H3 多图提示词增强")

    @classmethod
    def execute(cls, first_image, other_images, **kwargs):
        return super().execute(images=ordered_slots(first_image, other_images, "image"), **kwargs)


class H3MultiImageExtension(ComfyExtension):
    async def get_node_list(self):
        return [H3MultiImageInput, H3MultiImageConditioning, H3MultiImageTextGenerate]


async def comfy_entrypoint():
    return H3MultiImageExtension()
