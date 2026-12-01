"""Filesystem boundaries shared by the studio's request handlers."""

import errno
import io
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote

from PIL import Image

from .utils import AgentError

MAX_ATTACHMENT_BYTES = 32 * 1024 * 1024
MAX_REFERENCE_PIXELS = 64 * 1024 * 1024
MAX_REFERENCES = 16
IMAGE_SUFFIXES = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif",
                  "BMP": ".bmp", "TIFF": ".tif", "AVIF": ".avif", "HEIF": ".heif", "ICO": ".ico"}


@contextmanager
def file_lock(resource, *, wait=True, create=True):
    """Lock a stable sidecar across processes. The OS releases it on worker exit."""
    resource = Path(resource)
    if create:
        resource.parent.mkdir(parents=True, exist_ok=True)
    with resource.with_name("." + resource.name + ".lock").open("a+b" if create else "r+b") as handle:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if not wait:
                        raise AgentError("同一任务正在另一个窗口运行。") from exc
                    time.sleep(0.05)
        else:
            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError as exc:
                raise AgentError("同一任务正在另一个窗口运行。") from exc
        yield


@contextmanager
def atomic_destination(path):
    """Make a complete replacement visible only after the caller finishes writing."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(prefix=".writing-", suffix=".tmp", dir=path.parent, delete=False) as f:
        staged = Path(f.name)
    try:
        yield staged
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def atomic_json(path, value):
    with atomic_destination(path) as staged:
        staged.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def _validate_image(source):
    try:
        with Image.open(source) as image:
            if image.format not in IMAGE_SUFFIXES:
                raise AgentError("参考图格式不受支持，请选择 PNG、JPEG 或 WebP 等位图。")
            if image.width * image.height > MAX_REFERENCE_PIXELS:
                raise AgentError("参考图超过 64 兆像素，请缩小后上传。")
            suffix = IMAGE_SUFFIXES[image.format]
            image.verify()
        if isinstance(source, io.BytesIO):
            source.seek(0)
        with Image.open(source) as image:
            image.load()
        return suffix
    except AgentError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise AgentError("参考图无法完整解码，请重新上传可读取的图片。") from exc


def save_attachment(upload_dir, filename, data):
    if not data or len(data) > MAX_ATTACHMENT_BYTES:
        raise AgentError("参考图须为非空图片，每张上限 32 MiB。")
    suffix = _validate_image(io.BytesIO(data))
    attachment_id = f"ref_{uuid.uuid4().hex}{suffix}"
    target = Path(upload_dir).resolve() / attachment_id
    with atomic_destination(target) as staged:
        staged.write_bytes(data)
    return {"id": attachment_id, "name": Path(filename).name,
            "path": str(target), "url": "/uploads/" + attachment_id}


def resolve_references(values, upload_dir, output_root):
    """Resolve attachment IDs and compatible legacy paths before backend dispatch."""
    if values is None:
        return []
    if not isinstance(values, list) or len(values) > MAX_REFERENCES:
        raise AgentError(f"参考图须为列表，最多 {MAX_REFERENCES} 张。")
    uploads = Path(upload_dir).resolve()
    outputs = (Path(output_root) / "imagegen").resolve()
    def allowed_location(candidate):
        return candidate.parent == uploads or (
            candidate.is_relative_to(outputs) and candidate.suffix.lower() == ".png")

    result = []
    for value in values:
        if not isinstance(value, str) or not value or "\x00" in value:
            raise AgentError("参考图标识无效，请重新上传。")
        if value.startswith("/uploads/"):
            path = uploads / unquote(value[len("/uploads/"):])
        elif value.startswith("/output/imagegen/"):
            path = outputs / unquote(value[len("/output/imagegen/"):])
        elif re.fullmatch(r"ref_[a-zA-Z0-9_]+\.[a-zA-Z0-9]+", value):
            path = uploads / value
        else:
            path = Path(value)
            if not path.is_absolute():
                raise AgentError("无法识别参考图，请重新上传。")
        # Check normalized spelling before resolving symlinks, so an unrelated
        # absolute path never initiates filesystem I/O (including a network share).
        path = Path(os.path.normpath(path))
        if not allowed_location(path):
            raise AgentError("参考图必须来自工作室上传记录或已生成的图片。")
        path = path.resolve()
        if not allowed_location(path):
            raise AgentError("参考图必须来自工作室上传记录或已生成的图片。")
        saved = path.is_relative_to(outputs)
        if not path.is_file():
            raise AgentError("找不到参考图，请重新上传。")
        if not saved and path.stat().st_size > MAX_ATTACHMENT_BYTES:
            raise AgentError("参考图超过 32 MiB，请缩小后上传。")
        actual_suffix = _validate_image(path)
        matching = {".jpeg": ".jpg", ".jpe": ".jpg", ".tiff": ".tif", ".heic": ".heif"}
        suffix = path.suffix.lower()
        if matching.get(suffix, suffix) != actual_suffix:
            raise AgentError("参考图的文件类型和扩展名不一致，请重新上传。")
        result.append(str(path))
    return result
