"""Cloud image provider adapters.

Each provider is configured in config/agent.json. New OpenAI-compatible vendors
can be added by copying an existing entry and changing base_url/model/api_key_env.
"""

from __future__ import annotations

import base64
import json
import math
import mimetypes
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .config import get_api_key
from .utils import AgentError, build_multipart, decode_image_response, http_json, http_request


def _auth_headers(cfg: Dict[str, Any], api_key: str) -> Dict[str, str]:
    scheme = str(cfg.get("auth_scheme", "bearer")).lower()
    if scheme == "api-key":
        return {"api-key": api_key}
    if scheme == "x-api-key":
        return {"x-api-key": api_key}
    if scheme == "none":
        return {}
    return {"Authorization": f"Bearer {api_key}"}


def _image_to_data_url(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def _ratio(size: str, choices: str) -> str:
    w, h = map(int, size.lower().split("x"))
    def distance(r):
        a, b = map(int, r.split(":"))
        return abs(math.log((a * h) / (b * w)))
    return min(choices.split(), key=distance)


def _fit_area(width, height, smallest, largest):
    area = width * height
    target = min(largest, max(smallest, area))
    if target == area:
        return width, height
    scale = math.sqrt(target / area)
    snap = math.ceil if target > area else math.floor
    return max(1, snap(width * scale)), max(1, snap(height * scale))


def _openai_size(cfg, size):
    size = size or cfg.get("size", "1024x1024")
    name, model = cfg.get("name"), cfg.get("model", "")
    if model == "dall-e-2" and name in ("openai", "azure_openai"):
        return "1024x1024"
    if model == "dall-e-3" and name in ("openai", "azure_openai"):
        choices = "1024:1024 1792:1024 1024:1792"
    elif name in ("openai", "azure_openai") or model.startswith("gpt-image-"):
        choices = "1024:1024 1536:1024 1024:1536"
    elif name == "zhipu" and model.startswith("cogview-"):
        choices = "1024:1024 1344:768 768:1344 1152:864 864:1152 1440:720 720:1440"
    elif name == "volcengine" and model.startswith(("doubao-seedream-3-0", "doubao-seedream-4-0")):
        width, height = map(int, size.split("x"))
        bounds = (512**2, 2048**2) if model.startswith("doubao-seedream-3") else (1280*720, 4096**2)
        width, height = _fit_area(width, height, *bounds)
        return f"{width}x{height}"
    else:
        return size
    return _ratio(size, choices).replace(":", "x")


def supports_transparency(cfg):
    if "supports_transparency" in cfg:
        return bool(cfg["supports_transparency"])
    if cfg.get("kind") != "openai_compatible":
        return False
    # Azure deployment names can be user-defined; verify transparency on the actual response.
    model = str(cfg.get("model", "")).lower()
    if cfg.get("name") == "azure_openai":
        return not model.startswith("dall-e-")
    return model.startswith(("gpt-image-", "chatgpt-image-"))


def generate_openai_compatible(
    cfg: Dict[str, Any], prompt: str, references: List[Path], size: str
) -> Tuple[bytes, Dict[str, Any]]:
    api_key = get_api_key(cfg)
    if not api_key:
        raise AgentError(f"Provider '{cfg.get('name')}' needs {cfg.get('api_key_env')} in .env")
    base_url = str(cfg.get("base_url", "")).rstrip("/")
    if not base_url:
        raise AgentError(f"Provider '{cfg.get('name')}' has no base_url")
    endpoint = str(cfg.get("endpoint", "/images/generations"))
    model = str(cfg.get("model", ""))
    native = cfg.get("qwen_edit_routes", {}).get(base_url)
    if native and references and model.startswith(("qwen-image-2.", "qwen-image-3.")):
        # Only route this gateway's Qwen edits; never reuse a key on another host.
        if not native.startswith("/") or native.startswith("//"):
            raise AgentError("千问原生编辑地址必须是当前网关的路径")
        return generate_dashscope({**cfg, "base_url": urllib.parse.urljoin(base_url, native)},
                                  prompt, references, size)
    edits = bool(references and cfg.get("edit_endpoint"))
    if edits:
        endpoint = cfg["edit_endpoint"]
    url = base_url + endpoint.replace("{model}", urllib.parse.quote(model, safe=""))
    if "?" not in url and cfg.get("api_version"):
        url += f"?api-version={cfg['api_version']}"

    body: Dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "n": int(cfg.get("n", 1)),
        "size": _openai_size(cfg, size),
    }
    if not cfg.get("omit_response_format", False):
        body["response_format"] = "b64_json"
    name = cfg.get("name")
    if name in ("volcengine", "zhipu"):
        body.pop("n")
    if references and not edits:
        if name == "zhipu" or (name == "volcengine" and model.startswith("doubao-seedream-3-0")):
            raise AgentError(f"{model} 的当前接口只支持文生图，请移除参考图或更换模型。")
        if len(references) > 1 and name != "volcengine":
            raise AgentError("此接口未配置多参考图上传，请选择支持多图的编辑接口。")
        images = [_image_to_data_url(ref) for ref in references]
        body["image"] = images[0] if len(images) == 1 else images
    body.update(cfg.get("extra_body") or {})
    if cfg.get("require_transparency"):
        body.update(background="transparent", output_format="png")

    headers = _auth_headers(cfg, api_key)
    headers.update(cfg.get("extra_headers") or {})
    timeout = int(cfg.get("timeout", 300))
    if edits:
        fields = {k: str(v) for k, v in body.items()}
        payload, headers["Content-Type"] = build_multipart(fields, [("image[]", p) for p in references])
        raw, _ = http_request(url, method="POST", headers=headers, body=payload, timeout=timeout)
        try:
            result = json.loads(raw)
        except ValueError:
            raise AgentError("图片编辑接口未返回 JSON，请检查网关是否支持 /images/edits。") from None
    else:
        result = http_json(url, method="POST", headers=headers, payload=body, timeout=timeout)
    data = decode_image_response(result, base_url)
    return data, {"provider": cfg.get("name"), "model": model}


def generate_minimax(cfg, prompt, references, size):
    key = get_api_key(cfg)
    if not key:
        raise AgentError("MiniMax 未配置 API Key")
    if len(prompt) > 1500:
        raise AgentError(f"MiniMax image-01 提示词最多 1500 字符，当前 {len(prompt)}。请精简描述后提交。")
    if len(references) > 1:
        raise AgentError("MiniMax image-01 仅接收一张人物主体参考图，请移除额外参考图。")
    body = {"model": cfg["model"], "prompt": prompt, "n": 1, "response_format": "base64",
            "aspect_ratio": _ratio(size, "1:1 16:9 4:3 3:2 2:3 3:4 9:16 21:9")}
    if references:
        if references[0].suffix.lower() not in (".png", ".jpeg", ".jpg") or references[0].stat().st_size >= 10 * 1024**2:
            raise AgentError("MiniMax 参考图须为小于 10 MB 的 PNG 或 JPEG。")
        body["subject_reference"] = [{"type": "character", "image_file": _image_to_data_url(references[0])}]
    result = http_json(cfg["base_url"].rstrip("/") + cfg["endpoint"], method="POST",
                       headers=_auth_headers(cfg, key), payload=body, timeout=int(cfg.get("timeout", 300)))
    status = result.get("base_resp") or {}
    if status.get("status_code", 0) != 0:
        raise AgentError(f"MiniMax {status['status_code']}: {status.get('status_msg', '')}")
    data = result.get("data") or {}
    for field, mapped in (("image_base64", "b64_json"), ("image_urls", "url")):
        if data.get(field):
            return decode_image_response({"data": [{mapped: data[field][0]}]}), {"model": cfg["model"]}
    raise AgentError("MiniMax 未返回图片，请查看该次请求的生成状态。")


def generate_siliconflow(cfg: Dict[str, Any], prompt: str, references: List[Path], size: str) -> Tuple[bytes, Dict[str, Any]]:
    api_key = get_api_key(cfg)
    if not api_key:
        raise AgentError("硅基流动未配置 API Key")
    model = cfg["model"]
    edit_model = model in ("Qwen/Qwen-Image-Edit", "Qwen/Qwen-Image-Edit-2509")
    if references and model == "Tongyi-MAI/Z-Image-Turbo":
        raise AgentError("Z-Image-Turbo 只支持文生图。请移除参考图，或选择支持图片编辑的模型。")
    if edit_model and not references:
        raise AgentError(f"{model} 需要参考图，请上传图片或选择文生图模型。")
    max_refs = 3 if model == "Qwen/Qwen-Image-Edit-2509" else 1
    if len(references) > max_refs:
        raise AgentError(f"当前接口对 {model} 最多支持 {max_refs} 张参考图，已取消提交。")
    body = {"model": model, "prompt": prompt}
    if not edit_model:
        body["image_size"] = size or cfg["size"]
    for i, ref in enumerate(references, 1):
        body["image" if i == 1 else f"image{i}"] = _image_to_data_url(ref)
    base = cfg["base_url"].rstrip("/")
    result = http_json(base + cfg["endpoint"], method="POST", headers=_auth_headers(cfg, api_key),
                       payload=body, timeout=int(cfg.get("timeout", 300)))
    return decode_image_response(result, base), {"provider": cfg.get("name"), "model": model}


def generate_gemini(cfg: Dict[str, Any], prompt: str, references: List[Path], size: str) -> Tuple[bytes, Dict[str, Any]]:
    api_key = get_api_key(cfg)
    if not api_key:
        raise AgentError(f"Provider '{cfg.get('name')}' needs {cfg.get('api_key_env')} in .env")
    model = str(cfg.get("model", "gemini-2.5-flash-image"))
    url = (
        f"{str(cfg.get('base_url', '')).rstrip('/')}/models/{urllib.parse.quote(model)}"
        ":generateContent"
    )
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    for ref in references:
        mime = mimetypes.guess_type(ref.name)[0]
        if mime not in ("image/png", "image/jpeg", "image/webp", "image/heic", "image/heif"):
            raise AgentError("Gemini 参考图格式不支持，请使用 PNG、JPEG 或 WebP。")
        parts.append({"inlineData": {"mimeType": mime, "data": base64.b64encode(ref.read_bytes()).decode("ascii")}})
    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseModalities": ["TEXT", "IMAGE"],
                             "imageConfig": {"aspectRatio": _ratio(size, "1:1 2:3 3:2 3:4 4:3 4:5 5:4 9:16 16:9 21:9")}},
    }
    result = http_json(url, method="POST", headers={"x-goog-api-key": api_key}, payload=body, timeout=int(cfg.get("timeout", 300)))
    return decode_image_response(result), {"provider": cfg.get("name"), "model": model}


def generate_stability(cfg: Dict[str, Any], prompt: str, references: List[Path], size: str) -> Tuple[bytes, Dict[str, Any]]:
    api_key = get_api_key(cfg)
    if not api_key:
        raise AgentError(f"Provider '{cfg.get('name')}' needs {cfg.get('api_key_env')} in .env")
    model = str(cfg.get("model", "core"))
    endpoint = str(cfg.get("endpoint", "/v2beta/stable-image/generate/core"))
    if endpoint.startswith("/v2beta/stable-image/generate/"):
        endpoint = "/v2beta/stable-image/generate/" + (model if model in ("core", "ultra") else "sd3")
    url = str(cfg.get("base_url", "")).rstrip("/") + endpoint
    fields = {
        "prompt": prompt,
        "output_format": "png",
        "aspect_ratio": _ratio(size or cfg.get("size", "1536x864"), "1:1 16:9 21:9 2:3 3:2 4:5 5:4 9:16 9:21"),
        "model": model if model not in ("core", "ultra") else "",
    }
    fields = {k: v for k, v in fields.items() if v}
    if references:
        if model == "core" or len(references) > 1:
            raise AgentError("Stability Core 只支持文生图；Ultra 和 SD3 接收一张参考图。")
        fields.pop("aspect_ratio", None)
        fields["strength"] = "0.65"
        if model != "ultra":
            fields["mode"] = "image-to-image"
    body, content_type = build_multipart(fields, [("image", ref) for ref in references])
    raw, _ = http_request(
        url,
        method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "image/*", "Content-Type": content_type},
        body=body,
        timeout=int(cfg.get("timeout", 300)),
    )
    if raw.startswith(b"{"):
        raise AgentError(f"Stability API returned JSON instead of an image: {raw[:1000]!r}")
    return raw, {"provider": cfg.get("name"), "model": cfg.get("model")}


def generate_dashscope(cfg: Dict[str, Any], prompt: str, references: List[Path], size: str) -> Tuple[bytes, Dict[str, Any]]:
    api_key = get_api_key(cfg)
    if not api_key:
        raise AgentError(f"Provider '{cfg.get('name')}' needs {cfg.get('api_key_env')} in .env")
    base_url = str(cfg.get("base_url", "")).rstrip("/")
    model = str(cfg.get("model", "wanx2.1-t2i-plus"))
    width, height = map(int, (size or cfg["size"]).replace("*", "x").split("x"))
    if model.startswith(("wanx2.", "wan2.2-")):
        scale = min(1440 / max(width, height), max(1, 512 / min(width, height)))
        width, height = (max(512, round(side * scale)) for side in (width, height))
    elif model.startswith(("qwen-image-2.", "qwen-image-3.")):
        width, height = _fit_area(width, height, 512**2, 2048**2)
    image_size = f"{width}*{height}"
    if model.startswith(("qwen-image-2.", "qwen-image-3.")):
        content = [{"image": _image_to_data_url(ref)} for ref in references]
        content.append({"text": prompt})
        result = http_json(
            f"{base_url}/services/aigc/multimodal-generation/generation",
            method="POST", headers=_auth_headers(cfg, api_key),
            payload={"model": model, "input": {"messages": [{"role": "user", "content": content}]},
                     "parameters": {"size": image_size, "n": 1}},
            timeout=int(cfg.get("timeout", 600)),
        )
        for choice in (result.get("output") or {}).get("choices", []):
            for part in (choice.get("message") or {}).get("content", []):
                url = part.get("image") if isinstance(part, dict) else None
                if isinstance(url, str) and url.startswith("https://"):
                    raw, _ = http_request(url, timeout=180)
                    return raw, {"provider": cfg.get("name"), "model": model}
        raise AgentError(f"百炼未返回图片：{result.get('code') or '无图片地址'}；"
                         f"request_id={result.get('request_id') or '未知'}")
    if references:
        raise AgentError("当前百炼文生图接口不支持参考图，请选择千问图像 2.x 或 3.x 编辑模型，或移除参考图。")
    body: Dict[str, Any] = {
        "model": model,
        "input": {"prompt": prompt},
        "parameters": {"size": image_size, "n": 1},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-DashScope-Async": "enable",
    }
    submitted = http_json(
        f"{base_url}/services/aigc/text2image/image-synthesis",
        method="POST",
        headers=headers,
        payload=body,
        timeout=60,
    )
    task_id = (submitted.get("output") or {}).get("task_id")
    if not task_id:
        raise AgentError(f"DashScope did not return task_id: {submitted}")
    deadline = time.time() + int(cfg.get("timeout", 600))
    while time.time() < deadline:
        status = http_json(
            f"{base_url}/tasks/{task_id}",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=60,
        )
        output = status.get("output") or {}
        task_status = output.get("task_status")
        if task_status == "SUCCEEDED":
            image_url = (output.get("results") or [{}])[0].get("url")
            if not image_url:
                raise AgentError(f"DashScope succeeded without an image URL: {status}")
            raw, _ = http_request(image_url, timeout=180)
            return raw, {"provider": cfg.get("name"), "model": model, "task_id": task_id}
        if task_status in ("FAILED", "CANCELLED"):
            raise AgentError(f"DashScope task {task_status}: {json.dumps(status, ensure_ascii=False)}")
        time.sleep(2)
    raise AgentError(f"DashScope task {task_id} timed out")


GENERATORS = {
    "minimax": generate_minimax,
    "openai_compatible": generate_openai_compatible,
    "siliconflow": generate_siliconflow,
    "gemini": generate_gemini,
    "stability": generate_stability,
    "dashscope": generate_dashscope,
}


def generate_cloud(
    provider_cfg: Dict[str, Any], prompt: str, references: List[Path], size: str
) -> Tuple[bytes, Dict[str, Any]]:
    kind = str(provider_cfg.get("kind", "openai_compatible"))
    if kind not in GENERATORS:
        raise AgentError(f"Unsupported provider kind '{kind}'. Supported: {', '.join(GENERATORS)}")
    if provider_cfg.get("require_transparency") and not supports_transparency(provider_cfg):
        raise AgentError("所选云端模型尚未接入透明背景输出，请选择白底或支持透明输出的模型。")
    try:
        return GENERATORS[kind](provider_cfg, prompt, references, size)
    except Exception as exc:
        # Some gateways echo a rejected key in their error detail.
        secret = get_api_key(provider_cfg)
        if secret and secret in str(exc):
            raise AgentError(str(exc).replace(secret, "[已隐藏]")) from None
        raise
