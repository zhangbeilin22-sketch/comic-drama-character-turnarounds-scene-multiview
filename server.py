#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人物三视图 Agent —— 本地 Web 服务（仅用 Python 标准库）。

启动: python server.py --open-browser  -> 浏览器打开实际监听地址
功能:
  - 网页输入人物描述 / 上传参考图，生成白底横版三视图
  - 本地 ComfyUI + Qwen-Image-2.1，或云端多家厂商 API
  - 后台任务 + 轮询进度，长任务不阻塞浏览器
  - 网页内配置各家 API Key（只写本机 .env）
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import mimetypes
import os
import random
import re
import socket
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from contextlib import ExitStack, nullcontext
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from tvagent import minimax_h3
from tvagent.character_plan import Sheet, character_sheets, requested_layout
from tvagent.chat_files import ChatBusy, ChatFiles
from tvagent.comfy_cleanup import reclaim_job_files, resume_comfy_cleanup
from tvagent.comfyui import ComfyUIBackend
from tvagent.config import get_api_key, load_config
from tvagent.scenes import generate_sheet, load_completed_scene, load_scene_request, scene_prompts, scene_style_options, start_scene_attempt
from tvagent.storage import MAX_ATTACHMENT_BYTES, MAX_REFERENCES, atomic_destination, atomic_json, file_lock, resolve_references, save_attachment
from tvagent.styles import free_style_options, resolve_free_style, resolve_style, style_options
from tvagent.prompt_builder import build_prompt, short_name_from_spec
from tvagent.web_jobs import JobStopped, checkpoint, cloud_request
from tvagent.provider_settings import PROFILE_LOCK, discover_models, probe_connection, public_profile, save_profile, snapshot_provider
from tvagent.utils import AgentError, save_image_bytes, versioned_path, write_prompt_log

INDEX_PATH = BASE_DIR / "index.html"
WEB_CONFIG_PATH = BASE_DIR / "config" / "web.json"
ENV_PATH = BASE_DIR / ".env"
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_ROOT = BASE_DIR / "output"
SCENE_CACHE_ROOT = BASE_DIR / ".scene-jobs"
CHAT_STATE_ROOT = BASE_DIR / ".agent-state" / "chats"

JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
CANCEL_EVENTS: Dict[str, threading.Event] = {}
LOCAL_MODEL_KEYS = ("character_local_model", "scene_local_model", "free_local_model")


def chat_files():
    return ChatFiles(CHAT_STATE_ROOT, UPLOAD_DIR, OUTPUT_ROOT, SCENE_CACHE_ROOT)


def receipt_dir(chat_id):
    if not isinstance(chat_id, str) or not chat_id:
        raise AgentError("聊天编号无效")
    return CHAT_STATE_ROOT / "receipts" / hashlib.sha256(chat_id.encode()).hexdigest()


def receipt_path(chat_id, job_id):
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise AgentError("任务编号无效")
    return receipt_dir(chat_id) / (job_id + ".json")


class ChatCancellation(threading.Event):
    """A deleting window can live in a different studio process."""
    def __init__(self, store, chat_id):
        super().__init__()
        self.store = store
        self.chat_id = chat_id
        self.next_check = 0.0

    def is_set(self):
        if not super().is_set() and time.monotonic() >= self.next_check:
            self.next_check = time.monotonic() + 0.25
            if self.store.is_closed(self.chat_id):
                self.set()
        return super().is_set()


# ------------------------------------------------------------- config helpers

def load_web_config() -> Dict[str, Any]:
    default = {
        "provider": "comfyui",
        "layout": "default",
        "style_preset": "realistic",
        "style": "",
        "free_style_preset": "none",
        "free_style": "",
        **dict.fromkeys(LOCAL_MODEL_KEYS, minimax_h3.QWEN_MODEL_ID),
        "minimax_h3": minimax_h3.resolve_options(None)[0],
        "background": "white",
        "width": 1672,
        "height": 941,
        "steps": 25,
        "cfg": 1.0,
        "sampler": "euler",
        "scheduler": "simple",
    }
    if WEB_CONFIG_PATH.exists():
        try:
            default.update(json.loads(WEB_CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    return default


def save_web_config(data: Dict[str, Any]) -> Dict[str, Any]:
    with file_lock(WEB_CONFIG_PATH):
        return _save_web_config(data)


def _save_web_config(data: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_web_config()
    for key in default_keys():
        if key in data:
            cfg[key] = data[key]
    resolve_style(cfg)
    if "free_style_preset" in data or "free_style" in data:
        resolve_free_style(cfg["free_style_preset"], str(cfg["free_style"] or ""))
    if any(cfg[key] not in (minimax_h3.QWEN_MODEL_ID, minimax_h3.MODEL_ID) for key in LOCAL_MODEL_KEYS):
        raise ValueError("请选择有效的本地生图模型")
    if "minimax_h3" in data:
        cfg["minimax_h3"], _ = minimax_h3.resolve_options(data["minimax_h3"], cfg["minimax_h3"])
    if "scene_views" in data and data["scene_views"] not in (4, 9):
        raise ValueError("请选择四宫格或九宫格")
    if "scene_style_preset" in data:
        preset = data["scene_style_preset"]
        if preset not in {s["id"] for s in scene_style_options()} or (preset == "custom" and not cfg.get("scene_style", "").strip()):
            raise ValueError("请填写有效的场景画风")
    atomic_json(WEB_CONFIG_PATH, cfg)
    return cfg


def default_keys() -> List[str]:
    return ["scene_style_preset", "scene_style", "scene_views", "free_style_preset", "free_style",
            *LOCAL_MODEL_KEYS,
            "style_preset", "style", "provider", "layout", "background", "width", "height", "steps", "cfg", "sampler", "scheduler"]


def safe_name(value: Any) -> str:
    value = re.sub(r'[\\/:*?"<>|\s]+', "_", str(value or "")).strip("_")
    return value[:40] or "角色"


def parse_multipart(raw: bytes, content_type: str) -> List[tuple]:
    match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type or "")
    if not match:
        return []
    boundary = (match.group(1) or match.group(2)).strip()
    delimiter = b"--" + boundary.encode("utf-8")
    files: List[tuple] = []
    for part in raw.split(delimiter):
        if not part or part in (b"--", b"--\r\n"):
            continue
        head, sep, data = part.partition(b"\r\n\r\n")
        if not sep:
            continue
        data = data[:-2] if data.endswith(b"\r\n") else data
        header_text = head.decode("utf-8", errors="replace")
        name_match = re.search(r'\bname="([^"]*)"', header_text)
        file_match = re.search(r'\bfilename="([^"]*)"', header_text)
        if name_match and file_match:
            files.append((name_match.group(1), Path(file_match.group(1)).name, data))
    return files


# ------------------------------------------------------------------ generation

def previous_result(body):
    with JOBS_LOCK:
        job = dict(JOBS.get(str(body["revisionOf"]), {}))
    url = body.get("revisionImage") or job.get("imageUrl")
    if not isinstance(url, str) or not url.startswith("/output/imagegen/"):
        raise AgentError("找不到这段聊天的上一张图，请重新上传参考图")
    found = next((r for r in job.get("results", [job]) if r.get("imageUrl") == url), {})
    if job.get("imageUrl") and not found:
        raise AgentError("选择的图片不属于这次生成任务")
    path, = resolve_references([url], UPLOAD_DIR, OUTPUT_ROOT)
    return path, found.get("settings", {})


def run_job(job_id: str, body: Dict[str, Any]) -> None:
    event = CANCEL_EVENTS.get(job_id)
    if event is None:
        return
    chat_id = body.get("chatId")
    store = chat_files()
    def update(status: str, **extra: Any) -> None:
        checkpoint(event)
        with JOBS_LOCK:
            JOBS[job_id].update(status=status, **extra)

    try:
        with store.job_lease(chat_id, job_id) if chat_id else nullcontext():
            try:
                with ExitStack() as resources:
                    result = _generate_job(job_id, body, event, update, resources)
                update("done", **result)
            except JobStopped:
                with JOBS_LOCK:
                    JOBS[job_id].update(status="cancelled", progress="已停止")
            except Exception as exc:
                progress = "未能确认任务已停止" if event.is_set() else "生成失败"
                with JOBS_LOCK:
                    JOBS[job_id].update(status="error", error=str(exc), progress=progress)
            if chat_id:
                with JOBS_LOCK:
                    terminal = public_job(JOBS[job_id])
                path = receipt_path(chat_id, job_id)
                receipt = json.loads(path.read_text(encoding="utf-8"))
                atomic_json(path, {**receipt, "job": terminal})
    except (AgentError, OSError, ValueError) as exc:
        # Deletion can close a queued task before it acquires its lease.
        with JOBS_LOCK:
            if job_id in JOBS and JOBS[job_id].get("status") in ("queued", "running"):
                JOBS[job_id].update(status="error", error=str(exc), progress="任务未能启动")
    finally:
        with JOBS_LOCK:
            CANCEL_EVENTS.pop(job_id, None)


def _generate_job(job_id, body, event, update, resources):
    chat_id = body.get("chatId")
    retry_of = body.get("retryOf")
    if retry_of:
        body = load_scene_request(SCENE_CACHE_ROOT, retry_of)
    previous_settings = {}
    previous_image = None
    if body.get("revisionOf"):
        previous_image, previous_settings = previous_result(body)
        body = {**previous_settings, **body}
    update("running", progress="正在读取配置…")
    cfg = load_config()
    web = load_web_config()
    provider_name = str(body.get("provider") or web.get("provider") or cfg.get("default_provider", "comfyui"))
    provider = snapshot_provider(cfg, provider_name)

    scene = body.get("mode") == "scene"
    free = body.get("mode") == "free"
    local = provider.get("kind") == "comfyui"
    model_key = "scene_local_model" if scene else "free_local_model" if free else "character_local_model"
    local_model = body.get("local_model", body.get(model_key, web.get(model_key, minimax_h3.QWEN_MODEL_ID)))
    if local and local_model not in (minimax_h3.QWEN_MODEL_ID, minimax_h3.MODEL_ID):
        raise AgentError("请选择有效的本地生图模型")
    refs = resolve_references(body.get("references"), UPLOAD_DIR, OUTPUT_ROOT)
    message = str(body.get("message") or "")
    if not free:
        message = message.strip()
        if refs and not message:
            message = "依照上传的场景参考图生成多机位设定" if scene else "依照身份参考图保留人物的脸型、年龄、发型、体型和衣装"
    if previous_image:
        refs = [previous_image, *refs]
        if len(refs) > MAX_REFERENCES:
            raise AgentError(f"包含上一张成品后，参考图最多 {MAX_REFERENCES} 张")
    if local and free and refs:
        local_model = minimax_h3.MODEL_ID
    use_h3 = local and local_model == minimax_h3.MODEL_ID
    h3_free = use_h3 and free
    # A partially rendered scene resumes with the same prompts and conditioning as its saved frames.
    legacy_h3_scene = scene and use_h3 and bool(retry_of) and not body.get("h3_image_edit")
    outfit = str(body.get("outfit") or "").strip()
    name = safe_name(body.get("name") or ("作品" if free else short_name_from_spec({"character": message})))
    layout = requested_layout(message, str(body.get("layout") or web.get("layout", "default")))
    background = str(body.get("background") or web.get("background", "white"))
    if h3_free:
        h3_options, (width, height) = minimax_h3.resolve_options(body.get("minimax_h3"), web.get("minimax_h3"))
    else:
        width = int(body.get("width") or web.get("width", 1672))
        height = int(body.get("height") or web.get("height", 941))
    if not use_h3:
        steps = int(body.get("steps") or web.get("steps", 25))
        cfg_scale = float(body.get("cfg") if body.get("cfg") is not None else web.get("cfg", 1.0))
        sampler = str(body.get("sampler") or web.get("sampler", "euler"))
        scheduler = str(body.get("scheduler") or web.get("scheduler", "simple"))
    seed = int(body.get("seed") or 0) or random.randint(1, 2**31 - 1)
    prompt_only = bool(body.get("promptOnly"))
    changes = str(body.get("changes") or "").strip()

    revision_of = str(body.get("revisionOf") or "")
    if previous_image and not free:
        if not changes:
            changes = message
        message = changes if scene else (previous_settings.get("character") or body.get("revisionCharacter") or
                                         "Same person as the previous approved reference sheet.")

    if h3_free and refs and not prompt_only and not message.strip():
        message = "以第一张图为底图，保留主体和整体风格。"
        if len(refs) > 1:
            message += "结合后续参考图的内容，使画面自然协调。"
    if free and not message.strip():
        raise AgentError("请先写下生图提示词")
    if not message:
        raise AgentError("请描述场景或上传参考图" if scene else "请先写下人物描述")

    reference_syntax = "minimax_h3" if use_h3 else "comfyui" if local else "plain"
    if legacy_h3_scene:
        reference_syntax = "minimax_h3_legacy"
    if provider.get("kind") == "minimax":
        reference_syntax = "compact"
    if not (64 <= width <= 8192 and 64 <= height <= 8192):
        raise ValueError("生成尺寸须在 64 至 8192 像素之间")
    if not (scene or free) and background not in ("transparent", "white"):
        raise ValueError("请选择纯白或透明背景")
    transparent = not (scene or free) and background == "transparent"
    if transparent:
        provider["require_transparency"] = True
    sheets = [Sheet(name, message, outfit)]
    looks = False
    if scene:
        preset = body.get("style_preset") or web.get("scene_style_preset", "realistic")
        count = int(body.get("scene_views") or web.get("scene_views", 4))
        style_label, prompts = scene_prompts(message, outfit, preset, body.get("style", web.get("scene_style", "")),
                                            count, refs, revision_of, reference_syntax)
        prompt = "\n\n".join(f"{'主图' if i == 0 else f'机位 {i}'}\n{item}" for i, item in enumerate(prompts))
    elif free:
        preset = str(body.get("style_preset") or web["free_style_preset"])
        custom = str(body.get("style", "" if body.get("style_preset") else web["free_style"]) or "")
        style, style_label = resolve_free_style(preset, custom)
        prompt = f"{message}\n\n画风：{style}" if style else message
    else:
        preset = str(body.get("style_preset") or web.get("style_preset") or "realistic")
        spec = {
            "style": str(body.get("style", "" if body.get("style_preset") else web.get("style", "")) or ""),
            "style_preset": preset,
            "width": width, "height": height,
            "layout": layout,
            "background": background,
            "revision": bool(revision_of),
            "changes": changes,
            "extra": str(body.get("extra") or ""),
        }
        _, style_label = resolve_style(spec)
        if revision_of:
            sheets = [Sheet(name, message, outfit or "Preserve the previous sheet's wardrobe except for the requested changes.")]
        else:
            sheets, looks = character_sheets(message, outfit, name)
    update("running", style_label=style_label, style_preset=preset)

    if use_h3 and transparent and not prompt_only:
        raise AgentError("MiniMax H3 Image 三视图输出白底，请将背景设为纯白")

    model_name = str(provider.get("model", ""))
    if use_h3:
        model_name = minimax_h3.model_files()["UNet"][1]
    if local and not prompt_only:
        comfy_cfg = cfg.get("comfyui", {})
        backend = ComfyUIBackend(comfy_cfg, owner_job_id=job_id)
        if use_h3:
            variants = {bool(refs) and not legacy_h3_scene}
            if scene and not legacy_h3_scene:
                variants.add(True)  # Every camera view receives the generated master.
            elif len(sheets) > 1:
                # Later outfits use the same identity. Different people use only optional style references.
                variants.add(looks or bool(refs[1:]))
            missing = []
            for edit in sorted(variants):
                expand = h3_options["expand_prompt"] if h3_free else edit
                missing.extend(backend.check_minimax_h3_models(expand, **({"edit": True} if edit else {})))
        else:
            missing = backend.check_models()
            model_name = str(comfy_cfg.get("models", {}).get("unet", ""))
        if missing:
            raise AgentError("本地模型缺失: " + ", ".join(dict.fromkeys(missing)))
    panel_width = max(64, round(width / 2 / 16) * 16) if scene else width

    def render(item, inputs, index):
        progress = f"正在生成场景 {index + 1}/{len(prompts)}…" if scene else "正在生成图片…"
        update("running", progress=progress)
        if not local:
            return cloud_request(event, provider, item, [Path(p) for p in inputs], f"{panel_width}x{height}")
        if use_h3:
            edit = bool(inputs) and not legacy_h3_scene
            options = h3_options if h3_free else {"expand_prompt": edit}
            variant = {"edit": True} if edit else {}
            prefix = "minimax_h3_image_edit" if edit else "minimax_h3_image_t2i"
            return backend.generate_minimax_h3(
                item, seed + index, options, f"{prefix}_{name}", cancel_event=event,
                size=None if h3_free else (panel_width, height), references=inputs,
                reference_latents=not scene or index == 0, **variant,
            )
        image_files = [] if free and not inputs else backend.prepare_images(inputs, panel_width, height)
        return backend.generate(
            prompt=item,
            negative_prompt="" if scene or free else str(cfg.get("negative_prompt", "")),
            image_files=image_files,
            seed=seed + index,
            steps=steps,
            cfg_scale=cfg_scale,
            sampler=sampler,
            scheduler=scheduler,
            denoise=float(body.get("denoise") or 1.0),
            width=panel_width,
            height=height,
            save_prefix=f"{comfy_cfg.get('save_prefix', 'TVAGENT')}_{name}",
            cancel_event=event,
        )

    settings = dict(mode="scene" if scene else "free" if free else "character",
                    name=name, provider=provider_name, layout=layout, background=background,
                    width=width, height=height, style_preset=preset, outfit=outfit)
    if scene:
        settings.update(scene_views=count, style=body.get("style", web.get("scene_style", "")))
    else:
        settings["style"] = custom if free else spec["style"]
    if local:
        settings["local_model"] = local_model
        if h3_free:
            settings["minimax_h3"] = h3_options
    if not use_h3:
        settings.update(steps=steps, cfg=cfg_scale, sampler=sampler, scheduler=scheduler)
    kind, model = provider.get("kind"), model_name.lower()
    t2i_only = (provider_name == "zhipu" or model.startswith("doubao-seedream-3-0")
                or (kind == "dashscope" and not model.startswith(("qwen-image-2.", "qwen-image-3.")))
                or (kind == "stability" and model == "core") or model == "tongyi-mai/z-image-turbo")
    if not prompt_only and ((scene and (t2i_only or kind == "minimax")) or (looks and t2i_only)):
        raise ValueError("此任务需要支持参考图的模型，请选择本地 ComfyUI 或支持图像编辑的接口")

    cache_dir = None
    if scene and not prompt_only:
        # Persist only rendering inputs. Re-resolve credentials from the matching profile on retry.
        signature = hashlib.sha256(json.dumps(
            [provider_name, model_name, provider.get("base_url"), cfg["comfyui"]["models"] if local else None],
            ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if retry_of and body.get("profileSignature") != signature:
            raise AgentError("原任务的模型或接口地址已更改，请恢复该配置后继续")
        request = {**settings, "message": message, "seed": seed, "profileSignature": signature,
                   "references": body.get("references", []), "changes": changes,
                   "denoise": body.get("denoise", 1.0)}
        if use_h3 and not legacy_h3_scene:
            request["h3_image_edit"] = True
        if previous_image:
            request.update(revisionOf=revision_of, revisionImage="/output/" +
                           urllib.parse.quote(Path(previous_image).relative_to(OUTPUT_ROOT).as_posix()))
        with chat_files().locked(chat_id) as tx:
            cache_dir = resources.enter_context(start_scene_attempt(SCENE_CACHE_ROOT, job_id, request, retry_of=retry_of))
            if chat_id:
                tx.add_scene(job_id)
        update("running", retryable=True)

    category = "场景多视图" if scene else "自由生图" if free else "人物三视图"
    out_dir = OUTPUT_ROOT / "imagegen" / f"{category}_{name}_{datetime.now():%Y%m%d}"
    results = []
    first_image = None
    for index, sheet in enumerate(sheets):
        checkpoint(event)
        inputs = refs
        item_settings = dict(settings, name=sheet.name)
        reference_use = "上传的参考图" if refs else "无"
        if revision_of:
            reference_use = "上一版成品及本轮上传的修改参考" if len(refs) > 1 else "上一版成品"
        if not (scene or free):
            style_only = bool(index and not looks)
            if looks and index and not refs:
                inputs = [first_image or "本批首张成品"]
            elif style_only:
                # In a different-face batch only the first character uses the identity photo.
                inputs = refs[1:]
            item_settings.update(character=sheet.character, outfit=sheet.outfit)
            item_spec = dict(spec, character=sheet.character, outfit=sheet.outfit,
                             reference_images=inputs, style_reference_only=style_only)
            if inputs and looks:
                item_spec["changes"] = "Apply the outfit specified for this sheet; keep facial identity and body proportions."
            prompt = build_prompt(item_spec, reference_syntax)
            if inputs and not revision_of:
                reference_use = "仅画风或版式参考" if style_only else "第一张为身份参考，其余仅供画风或版式参考"
        h3_edit = use_h3 and bool(inputs) and not legacy_h3_scene
        if h3_edit:
            if free:
                reference_use = "上一版成品为底图" if revision_of else "第一张为底图"
                if len(inputs) > 1:
                    reference_use += "，其余按上传顺序作为参考"
            reference_use = "MiniMax H3 图片编辑；" + reference_use
        if use_h3:
            model_name = minimax_h3.model_files(edit=h3_edit)["UNet"][1]
        result = dict(name=sheet.name, settings=item_settings, prompt=prompt, style_label=style_label,
                      style_preset=preset, provider=provider_name, model=model_name)
        if not prompt_only:
            if scene:
                revision_sheet = bool(revision_of and use_h3 and not legacy_h3_scene and
                                      previous_settings.get("mode", "scene") == "scene")
                raw, meta = generate_sheet(prompts, inputs, width, height, render, checkpoint_dir=cache_dir,
                                           revision_sheet=revision_sheet)
                if revision_sheet:
                    reference_use = "取上一版设定图左侧主图按本轮要求修改；新机位均使用修改后的同一主图"
                else:
                    reference_use = "新机位均使用同一主图；上传图用于建立场景" if refs else "新机位均使用同一主图"
            else:
                raw, meta = render(prompt, inputs, index)
            update("saving", progress=f"正在保存第 {index+1}/{len(sheets)} 张图片与提示词…")
            effective = meta.get("effective_prompt", prompt)
            result.update(prompt=effective, width=width, height=height, seed=meta.get("seed", seed + index if local else None))
            entry = {"provider": provider_name, "model": model_name, "reference_images": inputs,
                     "reference_use": reference_use, "frames": meta.get("frames"),
                     "width": width, "height": height, "seed": result["seed"], "style_label": style_label,
                     "prompt": effective, "original_prompt": prompt if prompt != effective else None,
                     "revision_prompt": (message if free and revision_of else changes) or None}
            suffix = category if scene or free else "三视图"
            path, log = save_result(out_dir / f"{index + 1:02d}_{safe_name(sheet.name)}_{suffix}.png",
                                    raw, meta, entry, transparent=transparent,
                                    keep_alpha=free or bool(body.get("keepAlpha")), chat_id=chat_id)
            result.update(imageUrl="/output/" + urllib.parse.quote(path.relative_to(OUTPUT_ROOT).as_posix()),
                          logPath=str(log))
            if first_image is None:
                first_image = str(path)
        results.append(result)
        if len(sheets) > 1:
            update("running", results=list(results), progress=f"已完成 {len(results)}/{len(sheets)} 张")
    public_result = {**results[0], "results": results, "retryable": False,
                     "progress": "提示词已生成" if prompt_only else "生成完成"}
    if cache_dir is not None:
        atomic_json(cache_dir / "result.json", {**public_result, "status": "done"})
    return {**public_result, "image_path": first_image}


def save_result(target, raw, meta, entry, *, transparent, keep_alpha, chat_id=None):
    log = target.parent / "生成提示词.txt"
    with chat_files().locked(chat_id) as tx, file_lock(log):
        image_path = versioned_path(target)
        with atomic_destination(image_path) as staged:
            save_image_bytes(raw, staged, flatten_alpha=not (transparent or keep_alpha),
                             require_transparency=transparent, target_size=(entry["width"], entry["height"]), metadata=meta)
        try:
            write_prompt_log(log, [{**entry, "time": datetime.now().isoformat(timespec="seconds"),
                                    "file": image_path.name, "source_size": meta.get("source_size")}], append=True)
            if chat_id:
                tx.add_output(image_path)
        except Exception:
            image_path.unlink(missing_ok=True)
            raise
    return image_path, log


# --------------------------------------------------------------------- handler

def public_job(job):
    return {k: v for k, v in job.items() if k not in ("image_path", "chatId") and v is not None}


def submit_generation(body):
    if not isinstance(body, dict) or not body:
        raise AgentError("生成设置格式无效")
    chat_id = body.get("chatId")
    submission_id = body.get("submissionId")
    if submission_id is not None and (not chat_id or not isinstance(submission_id, str)
                                      or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", submission_id)):
        raise AgentError("提交编号无效")
    job_id = (uuid.uuid5(uuid.NAMESPACE_URL, f"studio-chat/{chat_id}/{submission_id}").hex
              if submission_id else uuid.uuid4().hex)
    store = chat_files()
    with store.locked(chat_id) as tx:
        queued = {"status": "queued", "progress": "排队中…", "created": time.time()}
        if chat_id:
            digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            path = receipt_path(chat_id, job_id)
            if path.is_file():
                receipt = json.loads(path.read_text(encoding="utf-8"))
                if receipt.get("digest") != digest:
                    raise AgentError("该次提交的参数已经改变，请重新提交")
                return job_id
            effective = body
            if body.get("retryOf"):
                effective = load_scene_request(SCENE_CACHE_ROOT, body["retryOf"])
                tx.add_scene(body["retryOf"])
            refs = resolve_references(effective.get("references"), UPLOAD_DIR, OUTPUT_ROOT)
            if effective.get("revisionOf"):
                prior, _ = previous_result(effective)
                refs.append(prior)
            for reference in refs:
                tx.add_reference(reference)
            tx.add_job(job_id)
            atomic_json(path, {"digest": digest, "job": queued})
        with JOBS_LOCK:
            JOBS[job_id] = {**queued, "chatId": chat_id}
            CANCEL_EVENTS[job_id] = ChatCancellation(store, chat_id) if chat_id else threading.Event()
    worker = threading.Thread(target=run_job, args=(job_id, body), daemon=True)
    try:
        worker.start()
    except RuntimeError as exc:
        with JOBS_LOCK:
            CANCEL_EVENTS.pop(job_id, None)
            JOBS[job_id].update(status="error", progress="未能启动生成任务", error=str(exc))
        if chat_id:
            with store.locked(chat_id):
                atomic_json(path, {"digest": digest, "job": public_job(JOBS[job_id])})
        raise AgentError("未能启动生成任务") from exc
    return job_id


def lookup_job(job_id, chat_id=None):
    store = chat_files()
    with JOBS_LOCK:
        job = dict(JOBS.get(job_id, {}))
    if chat_id and job.get("chatId") and job["chatId"] != chat_id:
        return None
    owner = job.get("chatId") or chat_id
    if owner and store.is_closed(owner):
        return None
    if job:
        return public_job(job)
    completed = load_completed_scene(SCENE_CACHE_ROOT, job_id)
    if completed or not chat_id:
        return completed
    path = receipt_path(chat_id, job_id)
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))["job"]
        if record.get("status") == "queued" and time.time() - record["created"] > 5 and not store.job_active(job_id):
            # The serving process may have exited after accepting a paid request.
            # Preserve the receipt and let the user explicitly decide on a new run.
            record = json.loads(path.read_text(encoding="utf-8"))["job"]
            if record.get("status") == "queued":
                return {"status": "error", "progress": "上次服务已退出，生成结果未确认",
                        "retryable": (SCENE_CACHE_ROOT / ("job-" + job_id) / "attempt.json").is_file()}
        return record
    except FileNotFoundError:
        return None  # An overlapping deletion committed.


def delete_chat_files(chat_id, histories=None):
    store = chat_files()
    if histories:
        if not isinstance(histories, list) or any(not isinstance(row, dict) for row in histories):
            raise AgentError("聊天资源清单格式无效")
        store.import_legacy([{"chatId": row.get("chatId"), "uploads": row.get("uploads", []),
                              "outputs": row.get("images", []), "jobs": row.get("jobs", [])}
                             for row in histories])
    job_ids = store.begin_delete(chat_id)
    with JOBS_LOCK:
        owned = [j for j, record in JOBS.items() if record.get("chatId") == chat_id
                 or (j in job_ids and record.get("chatId") is None)]
        for job_id in owned:
            if job_id in CANCEL_EVENTS:
                CANCEL_EVENTS[job_id].set()
        local_busy = any(j in CANCEL_EVENTS for j in owned)
    if local_busy or any(store.job_active(j) for j in job_ids):
        raise ChatBusy("正在停止该聊天的生成任务")
    for job_id in job_ids:
        if not reclaim_job_files(job_id):
            raise ChatBusy("正在等待 ComfyUI 释放临时文件")
    # Receipts contain prompts and result metadata, and belong to exactly one chat.
    # The closing marker already rejects new submissions and producers.
    folder = receipt_dir(chat_id)
    if folder.is_dir():
        if folder.resolve().parent != (CHAT_STATE_ROOT / "receipts").resolve():
            raise AgentError("聊天记录目录已改变，无法安全清理")
        try:
            for path in folder.iterdir():
                if re.fullmatch(r"[0-9a-f]{32}\.json|\.writing-[\w-]+\.tmp", path.name):
                    path.unlink(missing_ok=True)
            folder.rmdir()
        except FileNotFoundError:
            pass
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise
    stats = store.purge(chat_id)
    with JOBS_LOCK:
        for job_id in owned:
            JOBS.pop(job_id, None)
    return stats


def resume_chat_deletions(stop):
    # A browser can close between the first delete request and its next poll.
    while not stop.is_set():
        try:
            for chat_id in chat_files().pending_deletions():
                try:
                    delete_chat_files(chat_id)
                except ChatBusy:
                    pass
                except (AgentError, OSError) as exc:
                    print(f"聊天文件清理待重试：{exc}", file=sys.stderr)
        except OSError as exc:
            print(f"聊天文件索引暂时不可用：{exc}", file=sys.stderr)
        stop.wait(5)

class Handler(BaseHTTPRequestHandler):
    server_version = "ThreeViewsAgent/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, status: int, body: Any, ctype: str = "application/json; charset=utf-8", extra: Optional[Dict[str, str]] = None) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.path.startswith(("/uploads/", "/output/")):
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj: Any, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False))

    def _body_bytes(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _body_json(self) -> Dict[str, Any]:
        raw = self._body_bytes()
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return {}

    def _watch_window(self):
        studio = self.server
        with studio.window_lock:
            studio.window_count += 1
            studio.last_window_closed = None
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while True:
                self.wfile.write(b": open\n\n")
                self.wfile.flush()
                time.sleep(1)
        except OSError:
            pass  # Closing or refreshing the tab disconnects this stream.
        finally:
            with studio.window_lock:
                studio.window_count -= 1
                if studio.window_count == 0:
                    studio.last_window_closed = time.monotonic()

    def do_OPTIONS(self) -> None:
        self._send(204, b"")

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/window":
            if self.headers.get("Accept") != "text/event-stream" or self.headers.get("Sec-Fetch-Site") != "same-origin":
                self._json({"error": "请在工作室页面操作"}, 403)
                return
            self._watch_window()
            return
        if path in ("/", "/index.html"):
            self._send(200, INDEX_PATH.read_text(encoding="utf-8"), "text/html; charset=utf-8")
            return
        if path in ("/web/settings.css", "/web/settings.js", "/web/studio.css", "/web/chat-store.js", "/web/chats.js", "/web/sample.webp", "/web/scene-sample.webp", "/web/scene-nine.webp"):
            asset = BASE_DIR / path[1:]
            mime = "text/css" if asset.suffix == ".css" else "application/javascript"
            self._send(200, asset.read_bytes(), "image/webp" if asset.suffix == ".webp" else mime + "; charset=utf-8")
            return
        if path == "/favicon.ico":
            self._send(204, b"")
            return
        if path == "/api/comfy-status":
            self._json(ComfyUIBackend(load_config().get("comfyui", {})).describe())
            return
        if path == "/api/state":
            cfg = load_config()
            web = load_web_config()
            with PROFILE_LOCK:
                providers = [public_profile(cfg, name) for name in cfg["providers"]]
            self._json({
                "studioVersion": 3,
                "providers": providers,
                "defaults": web,
                "maxReferences": MAX_REFERENCES,
                "styles": style_options(),
                "sceneStyles": scene_style_options(),
                "freeStyles": free_style_options(),
                "minimaxH3": minimax_h3.controls(),
                "skill": {
                    "loaded": (BASE_DIR / "SKILL.md").exists(),
                    "path": str(BASE_DIR),
                },
                "envPath": str(ENV_PATH),
            })
            return
        if path == "/api/job":
            params = urllib.parse.parse_qs(parsed.query)
            try:
                job = lookup_job(params.get("id", [""])[0], params.get("chatId", [None])[0])
            except (AgentError, ValueError):
                job = None
            if not job:
                self._json({"error": "任务不存在"}, 404)
                return
            self._json(job)
            return
        if path.startswith("/uploads/"):
            name = Path(urllib.parse.unquote(path[len("/uploads/"):])).name
            target = UPLOAD_DIR / name
            if not target.exists() or not target.is_file():
                self._json({"error": "not found"}, 404)
                return
            guessed, _ = mimetypes.guess_type(target.name)
            mime = guessed if guessed and guessed.startswith("image/") else "application/octet-stream"
            self._send(200, target.read_bytes(), mime)
            return
        if path.startswith("/output/"):
            relative = urllib.parse.unquote(path[len("/output/"):])
            target = (OUTPUT_ROOT / relative).resolve()
            try:
                target.relative_to(OUTPUT_ROOT.resolve())
            except ValueError:
                self._json({"error": "forbidden"}, 403)
                return
            if not target.exists() or not target.is_file():
                self._json({"error": "not found"}, 404)
                return
            mime = "image/png" if target.suffix.lower() == ".png" else "application/octet-stream"
            self._send(200, target.read_bytes(), mime)
            return
        self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        origin = self.headers.get("Origin")
        local_hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if self.headers.get("Host") not in local_hosts or (origin and origin not in {"http://" + host for host in local_hosts}):
            self._json({"error": "请在本机 Agent 页面操作"}, 403)
            return
        if path == "/api/upload":
            saved = []
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_ATTACHMENT_BYTES + 1024 * 1024:
                    self._json({"error": "请分次上传图片，每张最多 32 MiB"}, 413)
                    return
                files = parse_multipart(self.rfile.read(length), self.headers.get("Content-Type", ""))
                if not 1 <= len(files) <= MAX_REFERENCES:
                    raise AgentError(f"请上传 1 至 {MAX_REFERENCES} 张参考图")
                chat_id = urllib.parse.parse_qs(parsed.query).get("chatId", [None])[0]
                with chat_files().locked(chat_id) as tx:
                    for _field, filename, data in files:
                        item = save_attachment(UPLOAD_DIR, filename, data)
                        saved.append(item)
                        if chat_id:
                            tx.add_upload(item["id"])
            except (AgentError, ValueError, OSError) as exc:
                for attachment in saved:
                    Path(attachment["path"]).unlink(missing_ok=True)
                self._json({"error": str(exc)}, 400)
                return
            self._json({"ok": True, "files": saved})
            return

        if path == "/api/generate":
            body = self._body_json()
            try:
                job_id = submit_generation(body)
            except (ValueError, AgentError, OSError) as exc:
                self._json({"error": str(exc)}, 400)
                return
            self._json({"ok": True, "jobId": job_id})
            return

        if path == "/api/chat/delete":
            if self.headers.get_content_type() != "application/json":
                self._json({"error": "需要 JSON 请求"}, 415)
                return
            body = self._body_json()
            try:
                if not isinstance(body, dict) or not body.get("chatId"):
                    raise AgentError("请选择要删除的聊天")
                stats = delete_chat_files(body["chatId"], body.get("chats"))
                self._json({"ok": True, "removed": stats})
            except ChatBusy as exc:
                self._json({"pending": True, "progress": str(exc)}, 202)
            except (ValueError, AgentError, OSError) as exc:
                self._json({"error": str(exc)}, 400)
            return

        if path == "/api/cancel":
            job_id = str(self._body_json().get("jobId") or "")
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                if job and job["status"] in ("queued", "running"):
                    CANCEL_EVENTS[job_id].set()
                    job.update(status="cancelling", progress="正在停止…")
                status = job and job["status"]
            self._json({"status": status} if job else {"error": "任务不存在"}, 200 if job else 404)
            return
        if path == "/api/settings":
            try:
                cfg = save_web_config(self._body_json())
                self._json({"ok": True, "defaults": cfg})
            except (ValueError, AgentError) as exc:
                self._json({"error": str(exc)}, 400)
            return

        if path in ("/api/provider", "/api/provider-models", "/api/provider-test", "/api/provider-key"):
            if self.headers.get_content_type() != "application/json":
                self._json({"error": "需要 JSON 请求"}, 415)
                return
            body = self._body_json()
            try:
                if not isinstance(body, dict):
                    raise AgentError("配置格式无效")
                cfg = load_config()
                if path == "/api/provider-key":
                    from tvagent.provider_settings import cloud_profile
                    result = {"key": get_api_key(cloud_profile(cfg, body.get("provider")))}
                elif path == "/api/provider":
                    result = {"provider": save_profile(cfg, body, ENV_PATH)}
                elif path == "/api/provider-test":
                    result = probe_connection(cfg, body)
                else:
                    result = {"models": discover_models(cfg, body)}
                self._json(result)
            except AgentError as exc:
                self._json({"error": str(exc)}, 400)
            except OSError:
                self._json({"error": "无法读写本机配置，请检查文件权限"}, 500)
            return

        self._json({"error": "not found"}, 404)


class LastWindowClosed(Exception):
    pass


class AgentHTTPServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR can bind two live HTTP servers to the same port.
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    def __init__(self, *args, **kwargs):
        self.window_lock = threading.Lock()
        self.window_count = 0
        self.last_window_closed = None
        super().__init__(*args, **kwargs)

    def service_actions(self):
        with self.window_lock:
            closed = self.last_window_closed
            if closed is not None and time.monotonic() - closed >= 5:
                raise LastWindowClosed()

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def create_server() -> ThreadingHTTPServer:
    host = "127.0.0.1"
    configured = os.environ.get("TV_AGENT_PORT")
    if configured is not None:
        return AgentHTTPServer((host, int(configured)), Handler)
    for port in (8766, 18766):
        try:
            return AgentHTTPServer((host, port), Handler)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EADDRINUSE) and getattr(exc, "winerror", None) not in (10013, 10048):
                raise
            print(f"端口 {port} 不可用，正在选择其他端口。", flush=True)
    return AgentHTTPServer((host, 0), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="北北工作室 Web Agent")
    parser.add_argument("--open-browser", action="store_true", help="服务就绪后打开浏览器")
    args = parser.parse_args()
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    httpd = create_server()
    url = f"http://127.0.0.1:{httpd.server_port}"
    print(f"北北工作室已启动: {url}", flush=True)
    print(f"工作目录: {BASE_DIR}")
    print(f"生成结果: {OUTPUT_ROOT}")
    stop_recovery = threading.Event()
    try:
        if args.open_browser and not webbrowser.open(url):
            print(f"请在浏览器中打开 {url}", flush=True)
        # Open the external browser first: only backend workers belong to this job.
        if os.name == "nt":
            from tvagent.windows_job import own_process_tree
            own_process_tree()
        resume_comfy_cleanup()
        threading.Thread(target=resume_chat_deletions, args=(stop_recovery,), daemon=True).start()
        httpd.serve_forever()
    except (KeyboardInterrupt, LastWindowClosed):
        print("\n已停止")
    finally:
        stop_recovery.set()
        httpd.server_close()


if __name__ == "__main__":
    main()
