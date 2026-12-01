"""Small helpers shared by provider backends and the CLI."""

from __future__ import annotations

import base64
import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .prompt_records import TITLE, encode_record

DEFAULT_UA = "three-views-agent/1.0"


class AgentError(RuntimeError):
    pass


def _origin(url: str):
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or {"https": 443, "http": 80}.get(parts.scheme)


class _SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(req.full_url) != _origin(newurl):
            raise AgentError("服务返回了跨站重定向，已中止带认证信息的请求。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_request(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: int = 120,
) -> Tuple[bytes, Dict[str, str]]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    req.add_header("User-Agent", DEFAULT_UA)
    # Public CDN downloads have no credential headers and may redirect between hosts.
    open_url = urllib.request.build_opener(_SameOriginRedirect()).open if headers else urllib.request.urlopen
    try:
        with open_url(req, timeout=timeout) as resp:
            return resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        with exc:
            detail = exc.read(8000).decode("utf-8", errors="replace")[:2000]
        raise AgentError(f"HTTP {exc.code} from {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise AgentError(f"Cannot reach {url}: {exc.reason}") from exc


def http_json(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 120,
) -> Dict[str, Any]:
    headers = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    raw, _ = http_request(url, method=method, headers=headers, body=data, timeout=timeout)
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise AgentError(f"Non-JSON response from {url}: {raw[:300]!r}") from exc


def build_multipart(fields: Dict[str, str], files: List[Tuple[str, Path]]) -> Tuple[bytes, str]:
    boundary = "----threeviews" + uuid.uuid4().hex
    chunks: List[bytes] = []
    for key, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )
    for key, path in files:
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        chunks.append(
            (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"; "
                f"filename=\"{path.name}\"\r\nContent-Type: {mime}\r\n\r\n"
            ).encode("utf-8")
        )
        chunks.append(path.read_bytes())
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def decode_image_response(data: Dict[str, Any], url_base: str = "") -> bytes:
    """Extract the first image from common JSON image API shapes."""
    if not isinstance(data, dict):
        raise AgentError(f"Unexpected image response: {type(data)!r}")

    for field in ("images", "data"):
        items = data.get(field)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str) and field == "images":
                return _decode_or_download(item, url_base)
            if not isinstance(item, dict):
                continue
            for key in ("b64_json", "base64"):
                if item.get(key):
                    return base64.b64decode(item[key])
            if item.get("url"):
                return _decode_or_download(item["url"], url_base)
            if field == "images" and isinstance(item.get("image"), str):
                return _decode_or_download(item["image"], url_base)

    for candidate in data.get("candidates") or []:
        content = candidate.get("content") or {}
        for part in content.get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"])

    results = data.get("output", {}).get("results") if isinstance(data.get("output"), dict) else None
    for result in results or []:
        if result.get("url"):
            return _decode_or_download(result["url"], url_base)
        if result.get("b64_json"):
            return base64.b64decode(result["b64_json"])

    for key in ("image", "output", "result"):
        value = data.get(key)
        if isinstance(value, str):
            return _decode_or_download(value, url_base)

    raise AgentError(f"No image found in API response keys: {list(data)[:12]}")


def _decode_or_download(value: str, url_base: str = "") -> bytes:
    value = value.strip()
    if value.startswith("data:image/"):
        value = value.split(",", 1)[1]
        return base64.b64decode(value)
    if value.startswith("http://") or value.startswith("https://"):
        raw, _ = http_request(value, timeout=180)
        return raw
    try:
        return base64.b64decode(value, validate=True)
    except ValueError:
        if url_base and value and not urllib.parse.urlsplit(value).scheme:
            address = urllib.parse.urljoin(url_base.rstrip("/") + "/", value)
            return http_request(address, timeout=180)[0]
        raise AgentError("接口返回的图片既不是下载地址，也不是有效的 Base64。") from None


def save_image_bytes(data: bytes, path: Path, flatten_alpha: bool = True,
                     target_size: Optional[Tuple[int, int]] = None,
                     metadata: Optional[Dict[str, Any]] = None,
                     *, require_transparency: bool = False) -> Path:
    """Save PNG bytes. Qwen 2.1 VAE emits RGBA; flatten to opaque white unless requested."""
    path.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image, ImageOps, UnidentifiedImageError
    import io

    try:
        decoded = Image.open(io.BytesIO(data))
        decoded.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise AgentError("服务返回的内容不是可读取的图片，未保存文件。") from exc
    with decoded:
        img = ImageOps.exif_transpose(decoded)
        if metadata is not None:
            metadata["source_size"] = list(img.size)
        if target_size and img.size != target_size:
            img = ImageOps.contain(img.convert("RGBA"), target_size, Image.Resampling.LANCZOS)
        if require_transparency:
            flatten_alpha = False
            img = img.convert("RGBA")
            minimum, maximum = img.getchannel("A").getextrema()
            if minimum != 0 or maximum == 0:
                raise AgentError("模型返回的图像缺少透明背景或可见主体，请重试或更换支持透明输出的模型。")
        if target_size and img.size != target_size:
            canvas = Image.new("RGBA", target_size, (255, 255, 255, 255 if flatten_alpha else 0))
            canvas.alpha_composite(img, ((target_size[0] - img.width) // 2,
                                         (target_size[1] - img.height) // 2))
            img = canvas
        if not flatten_alpha:
            img.save(path, format="PNG")
        elif img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            background.alpha_composite(rgba)
            background.convert("RGB").save(path, format="PNG")
        else:
            img.convert("RGB").save(path, format="PNG")
    return path


def versioned_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    index = 2
    while True:
        candidate = path.with_name(f"{stem}_v{index}{suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def write_prompt_log(path: Path, entries: List[Dict[str, Any]], append: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    chunks = [] if append and path.exists() and path.stat().st_size else [TITLE]
    if not chunks:
        with path.open("rb") as existing:
            existing.seek(-1, 2)
            if existing.read(1) != b"\n":
                chunks.append(b"\n")
    for entry in entries:
        lines = []
        lines.append(f"## {entry.get('file', '(未保存)')}")
        lines.append(f"- 时间: {entry.get('time', '')}")
        lines.append(f"- 工具/接口: {entry.get('provider', '')} / {entry.get('model', '')}")
        if entry.get("style_label"):
            lines.append(f"- 画风: {entry['style_label']}")
        refs = entry.get("reference_images") or []
        lines.append(f"- 参考图: {'; '.join(refs) if refs else '无'}")
        lines.append(f"- 参考图用途: {entry.get('reference_use', '无')}")
        seed_text = f"; seed={entry['seed']}" if entry.get("seed") is not None else ""
        lines.append(f"- 尺寸: {entry.get('width', '')}x{entry.get('height', '')}{seed_text}")
        for index, frame in enumerate(entry.get("frames") or []):
            view = "主图" if index == 0 else f"机位 {index}"
            width, height = frame["size"]
            seed = frame.get("seed")
            lines.append(f"- {view}原始像素: {width}×{height}" + (f"，seed={seed}" if seed is not None else ""))
        if entry.get("source_size"):
            lines.append(f"- 模型原始尺寸: {entry['source_size']}; 成品按目标尺寸等比适配补边（尺寸一致则不处理）")
        lines.append(f"- 提示词类型: {entry.get('prompt_type', '实际发送的完整提示词')}")
        lines.append("")
        lines.append("```text")
        lines.append(str(entry.get("prompt", "")))
        lines.append("```")
        lines.append("")
        if entry.get("original_prompt"):
            lines.extend(["扩写前提示词:", "```text", str(entry["original_prompt"]), "```", ""])
        if entry.get("revision_prompt"):
            lines.append("修正提示词:")
            lines.append("```text")
            lines.append(str(entry["revision_prompt"]))
            lines.append("```")
            lines.append("")
        chunks.append(encode_record(str(entry.get("file", "(未保存)")), "\n".join(lines)))
    with path.open("ab" if append else "wb") as f:
        f.writelines(chunks)
    return path


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path
