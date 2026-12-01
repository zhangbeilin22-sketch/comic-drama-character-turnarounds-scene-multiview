"""ComfyUI API-format workflows for the local Qwen-Image-2.1 backend."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any, Dict, List


def make_white_png(width: int, height: int, path: Path) -> Path:
    """Write a solid white RGBA PNG with stdlib only (no Pillow required)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = bytearray()
    row = b"\xff\xff\xff\xff" * width
    for _ in range(height):
        raw.append(0)  # filter type 0
        raw.extend(row)

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 6))
    png += chunk(b"IEND", b"")
    path.write_bytes(png)
    return path


def fit_reference_to_canvas(src: Path, dst: Path, width: int, height: int) -> Path:
    """Letterbox a display-oriented reference onto an opaque white canvas."""
    from PIL import Image, ImageOps
    with Image.open(src) as original:
        img = ImageOps.exif_transpose(original).convert("RGBA")
        img.thumbnail((width, height), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (width, height), (255, 255, 255, 255))
        canvas.alpha_composite(img, ((width - img.width) // 2, (height - img.height) // 2))
        canvas.convert("RGB").save(dst, format="PNG")
    return dst


def build_qwen21_workflow(
    prompt: str,
    negative_prompt: str,
    models: Dict[str, str],
    image_files: List[str],
    width: int,
    height: int,
    seed: int,
    steps: int,
    cfg: float,
    sampler: str,
    scheduler: str,
    denoise: float,
    clip_type: str = "qwen_image",
    weight_dtype: str = "default",
    save_prefix: str = "TVAGENT_Qwen21",
    resolution: int = 0,
) -> Dict[str, Any]:
    """Build a flat API-format workflow.

    Use the encoder's size-matched latent for reference images. For text-only
    generation, KSampler adapts an empty latent to Qwen Image 2.1's 64 channels
    and 16x spatial downscale using the empty node's scale metadata.
    """
    workflow: Dict[str, Any] = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": models["unet"], "weight_dtype": weight_dtype},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": models["clip"], "type": clip_type, "device": "default"},
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": models["vae"]}},
    }

    next_id = 4
    load_nodes: List[str] = []
    for filename in image_files[:16]:
        node_id = str(next_id)
        workflow[node_id] = {"class_type": "LoadImage", "inputs": {"image": filename}}
        load_nodes.append(node_id)
        next_id += 1

    encode_id = str(next_id)
    encode_inputs: Dict[str, Any] = {
        "clip": ["2", 0],
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "vae": ["3", 0],
        "resolution": resolution,
    }
    for index, node_id in enumerate(load_nodes, start=1):
        encode_inputs[f"images.image_{index}"] = [node_id, 0]
    workflow[encode_id] = {"class_type": "TextEncodeQwenImage21", "inputs": encode_inputs}

    latent = [encode_id, 2]
    if not image_files:
        next_id += 1
        latent_id = str(next_id)
        workflow[latent_id] = {
            "class_type": "EmptySD3LatentImage",
            "inputs": {"width": max(32, round(width / 32) * 32),
                       "height": max(32, round(height / 32) * 32), "batch_size": 1},
        }
        latent = [latent_id, 0]

    sampler_id = str(next_id + 1)
    workflow[sampler_id] = {
        "class_type": "KSampler",
        "inputs": {
            "model": ["1", 0],
            "seed": int(seed),
            "steps": int(steps),
            "cfg": float(cfg),
            "sampler_name": sampler,
            "scheduler": scheduler,
            "positive": [encode_id, 0],
            "negative": [encode_id, 1],
            "latent_image": latent,
            "denoise": float(denoise),
        },
    }

    decode_id = str(next_id + 2)
    workflow[decode_id] = {
        "class_type": "VAEDecode",
        "inputs": {"samples": [sampler_id, 0], "vae": ["3", 0]},
    }

    save_id = str(next_id + 3)
    workflow[save_id] = {
        "class_type": "SaveImage",
        "inputs": {"images": [decode_id, 0], "filename_prefix": save_prefix},
    }
    return workflow
