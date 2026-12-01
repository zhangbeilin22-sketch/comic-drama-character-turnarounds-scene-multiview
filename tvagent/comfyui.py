"""Local ComfyUI workflows and job execution."""

from __future__ import annotations

import json
import io
import os
import shutil
import subprocess
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import Future
from pathlib import Path
from tempfile import gettempdir
from typing import Any, Dict, List, Tuple

from . import minimax_h3
from .comfy_cleanup import ComfyLease, RAW_FILENAME
from .config import resolve_path
from .storage import file_lock
from .web_jobs import checkpoint
from .utils import AgentError, http_json, http_request
from .workflows import build_qwen21_workflow, fit_reference_to_canvas, make_white_png


_START_LOCK = threading.Lock()
_STARTING = {}


class ComfyUIBackend:
    def __init__(self, cfg: Dict[str, Any], *, owner_job_id=None):
        self.cfg = cfg
        self.base_url = str(cfg.get("base_url", "http://127.0.0.1:8188")).rstrip("/")
        self.input_dir = resolve_path(str(cfg.get("input_dir", "")))
        self.models = dict(cfg.get("models", {}))
        self.auto_start = bool(cfg.get("auto_start", False))
        self.startup_timeout = int(cfg.get("startup_timeout_seconds", 180))
        self.poll_interval = float(cfg.get("poll_interval_seconds", 1.0))
        self.request_timeout = int(cfg.get("request_timeout_seconds", 1800))
        self.owner = owner_job_id or uuid.uuid4().hex
        self._lease = None
        self._output_root = None

    def _file_lease(self):
        if self._lease is None:
            self._lease = ComfyLease(self.owner, self.base_url, self.cfg.get("registry_dir"))
        return self._lease

    def _alive(self) -> bool:
        try:
            http_json(f"{self.base_url}/system_stats", timeout=3)
            return True
        except AgentError:
            return False

    def ensure_server(self, cancel_event=None) -> None:
        checkpoint(cancel_event)
        if self._alive():
            return
        if not self.auto_start:
            raise AgentError(
                f"ComfyUI is not running at {self.base_url}. Start it or set "
                "comfyui.auto_start=true in config/agent.json."
            )
        # A cancelled caller can leave immediately. The starter keeps the cross-process
        # lock until Comfy is ready, so other windows never launch a second copy.
        with _START_LOCK:
            startup = _STARTING.get(self.base_url)
            if startup is None:
                startup = Future()
                _STARTING[self.base_url] = startup
                threading.Thread(target=self._start_server, args=(startup,), daemon=True).start()
        while not startup.done():
            checkpoint(cancel_event)
            if cancel_event is not None:
                cancel_event.wait(0.1)
            else:
                time.sleep(0.1)
        checkpoint(cancel_event)
        startup.result()

    def _start_server(self, startup):
        address = urllib.parse.urlparse(self.base_url)
        resource = Path(gettempdir()) / f"beibei-comfy-port-{address.port or 8188}"
        try:
            with file_lock(resource):
                if not self._alive():
                    self._launch_and_wait()
            startup.set_result(None)
        except Exception as exc:
            startup.set_exception(exc)
        finally:
            with _START_LOCK:
                _STARTING.pop(self.base_url, None)

    def _launch_and_wait(self):
        python = resolve_path(str(self.cfg.get("python", "")))
        main_py = resolve_path(str(self.cfg.get("main_py", "")))
        cwd = resolve_path(str(self.cfg.get("cwd", "")))
        for label, path in (("python", python), ("main.py", main_py), ("cwd", cwd)):
            if not path.exists():
                raise AgentError(f"ComfyUI {label} not found: {path}")

        log_path = resolve_path(str(self.cfg.get("log_file", "./logs/comfyui_agent.log")))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        host = urllib.parse.urlparse(self.base_url).hostname or "127.0.0.1"
        port = urllib.parse.urlparse(self.base_url).port or 8188
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with log_path.open("ab") as log:
            process = subprocess.Popen(
                [str(python), str(main_py), "--listen", host, "--port", str(port)],
                cwd=str(cwd), stdout=log, stderr=subprocess.STDOUT, creationflags=flags,
            )
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if self._alive():
                return
            if process.poll() is not None:
                raise AgentError(
                    f"ComfyUI exited during startup (code {process.returncode}). "
                    f"See {log_path}"
                )
            time.sleep(1)
        if process.poll() is None:
            process.kill()
            process.wait()
        raise AgentError(f"ComfyUI did not start within {self.startup_timeout}s. See {log_path}")

    def check_models(self) -> List[str]:
        missing = []
        for key in ("unet", "clip", "vae"):
            name = self.models.get(key)
            if not name:
                missing.append(f"models.{key} is not configured")
                continue
            folder = {"unet": "diffusion_models", "clip": "text_encoders", "vae": "vae"}[key]
            if not (resolve_path(str(self.cfg.get("cwd", ""))) / "models" / folder / name).exists():
                missing.append(f"{folder}/{name}")
        return missing

    def check_minimax_h3_models(self, expand_prompt: bool, *, edit=False) -> List[str]:
        models_dir = resolve_path(str(self.cfg.get("cwd", ""))) / "models"
        return [
            f"{folder}/{name}" for folder, name in minimax_h3.model_files(expand_prompt, edit=edit).values()
            if not (models_dir / folder / name.replace("\\", "/")).is_file()
        ]

    def prepare_images(self, references: List[str], width: int, height: int, *, fit_canvas: bool = True) -> List[str]:
        self.input_dir.mkdir(parents=True, exist_ok=True)
        names: List[str] = []
        def reserve(suffix):
            lease = self._file_lease()
            path = lease.reserve(self.input_dir / f"tvagent_{lease.token}_{suffix}")
            names.append(path.name)
            return path
        try:
            if not references and fit_canvas:
                make_white_png(width, height, reserve("canvas.png"))
            for index, ref in enumerate(references[:16], start=1):
                src = Path(os.path.expandvars(os.path.expanduser(str(ref)))).resolve()
                if not src.is_file():
                    raise AgentError(f"Reference image not found: {src}")
                if fit_canvas:
                    dst = reserve(f"ref{index}.png")
                    fit_reference_to_canvas(src, dst, width, height)
                else:
                    dst = reserve(f"ref{index}{src.suffix.lower() or '.png'}")
                    shutil.copyfile(src, dst)
            return names
        except BaseException:
            self._cleanup_images()
            raise

    def _cleanup_images(self):
        if self._lease is not None:
            lease, self._lease = self._lease, None
            lease.close(terminal=True)

    def _output_directory(self):
        if self._output_root is not None:
            return self._output_root
        if self.cfg.get("output_dir"):
            return resolve_path(self.cfg["output_dir"])
        cwd = resolve_path(self.cfg.get("cwd", "."))
        argv = http_json(self.base_url + "/system_stats", timeout=5).get("system", {}).get("argv") or []
        flags = {}
        for index, arg in enumerate(argv):
            key, equal, value = arg.partition("=")
            if key in ("--output-directory", "--base-directory") and (equal or index + 1 < len(argv)):
                flags[key] = Path(value if equal else argv[index + 1])
        base = flags.get("--base-directory", Path(argv[0]).parent if argv else cwd)
        candidate = flags.get("--output-directory", base / "output")
        if not candidate.is_absolute():
            # A separately launched server may have a different working directory.
            # Comfy registers its effective output subfolders after its model paths.
            try:
                folders = http_json(self.base_url + "/internal/folder_paths", timeout=5)
                clips = folders.get("text_encoders", []) + folders.get("clip", [])
                clip_roots = {Path(p).parent for p in clips if Path(p).name == "clip"}
                for folder in reversed(folders.get("checkpoints", [])):
                    parent = Path(folder).parent
                    if parent.is_absolute() and parent in clip_roots and Path(folder).name == "checkpoints":
                        return parent
            except (AgentError, OSError):
                pass
        return resolve_path(str(candidate), cwd)

    def _reserve_output(self, workflow, save_node):
        from PIL import Image, PngImagePlugin
        root = self._output_directory()
        root.mkdir(parents=True, exist_ok=True)
        lease = self._file_lease()
        path = lease.reserve_output(root)
        # Bind this filesystem root to the actual /view endpoint, including for an
        # already-running instance using a custom --output-directory.
        probe = io.BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text("ownership", uuid.uuid4().hex)
        Image.new("RGB", (1, 1)).save(probe, "PNG", pnginfo=info)
        path.write_bytes(probe.getvalue())
        query = urllib.parse.urlencode({"filename": path.name, "subfolder": path.parent.name, "type": "output"})
        try:
            received, _ = http_request(self.base_url + "/view?" + query, timeout=10)
        except AgentError as exc:
            raise AgentError("无法核实 ComfyUI 输出目录，请在 comfyui.output_dir 填写当前实例实际使用的本地目录。") from exc
        if received != probe.getvalue():
            raise AgentError("无法核实 ComfyUI 输出目录，请在 comfyui.output_dir 填写当前实例实际使用的本地目录。")
        self._output_root = root
        # Core SaveImage assigns the counter against the literal prefix *before*
        # expanding %batch_num%. Our single-image workflow therefore writes into
        # the very file handle identity reserved above, including on partial failure.
        workflow[save_node]["inputs"]["filename_prefix"] = path.parent.name + "/image_%batch_num%"
        return path

    def generate(
        self,
        prompt: str,
        negative_prompt: str,
        image_files: List[str],
        seed: int,
        steps: int,
        cfg_scale: float,
        sampler: str,
        scheduler: str,
        denoise: float,
        width: int,
        height: int,
        save_prefix: str,
        cancel_event=None,
    ) -> Tuple[bytes, Dict[str, Any]]:
        try:
            workflow = build_qwen21_workflow(
                prompt=prompt, negative_prompt=negative_prompt, models=self.models,
                image_files=image_files, width=width, height=height, seed=seed,
                steps=steps, cfg=cfg_scale, sampler=sampler, scheduler=scheduler, denoise=denoise,
                clip_type=str(self.cfg.get("clip_type", "qwen_image")),
                weight_dtype=str(self.cfg.get("weight_dtype", "default")),
                save_prefix=save_prefix,
            )
            save_node = str(max(map(int, workflow)))
            return self._run_workflow(workflow, save_node, seed, cancel_event)
        finally:
            self._cleanup_images()

    def generate_minimax_h3(
        self, prompt, seed, options, save_prefix, cancel_event=None, *, size=None, references=(),
        reference_latents=True, edit=False,
    ):
        image_files = self.prepare_images(references, *(size or (0, 0)), fit_canvas=False) if references else []
        try:
            if edit:
                workflow = minimax_h3.build_edit_workflow(
                    prompt, seed, save_prefix, options, image_files, size=size, reference_latents=reference_latents,
                )
                preview_node = minimax_h3.EDIT_PROMPT_PREVIEW_NODE
            else:
                workflow = minimax_h3.build_workflow(
                    prompt, seed, save_prefix, options, size=size, image_files=image_files, reference_latents=reference_latents,
                )
                preview_node = minimax_h3.PROMPT_PREVIEW_NODE
            return self._run_workflow(
                workflow, minimax_h3.SAVE_NODE, seed, cancel_event,
                prompt_preview_node=preview_node,
            )
        finally:
            self._cleanup_images()

    def _run_workflow(self, workflow, save_node, seed, cancel_event=None, prompt_preview_node=None):
        self.ensure_server(cancel_event)
        checkpoint(cancel_event)
        prompt_id = str(uuid.uuid4())
        confirmed = False
        output = self._reserve_output(workflow, save_node) if workflow[save_node].get("class_type") == "SaveImage" else None
        lease = self._lease
        try:
            if lease:
                lease.submitted(prompt_id)
            result = http_json(f"{self.base_url}/prompt", method="POST", timeout=60, payload={
                "prompt": workflow, "prompt_id": prompt_id, "client_id": "three-views-agent",
            })
            if not result.get("prompt_id"):
                raise AgentError("ComfyUI 未返回任务编号")
            prompt_id = result["prompt_id"]
            confirmed = True
            if lease:
                lease.submitted(prompt_id, confirmed=True)
            return self._wait_for_output(prompt_id, workflow, save_node, seed, cancel_event, prompt_preview_node, output)
        except Exception as exc:
            # Validation errors reject the submission synchronously. A timeout or
            # lost reply can leave the job using its files even after our UI stops.
            rejected = not confirmed and getattr(exc.__cause__, "code", None) == 400
            if lease and not rejected:
                self._lease = None
                lease.close(terminal=False)
            raise

    def _wait_for_output(self, prompt_id, workflow, save_node, seed, cancel_event, prompt_preview_node, output):
        deadline = time.monotonic() + self.request_timeout
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                http_json(f"{self.base_url}/api/jobs/{prompt_id}/cancel",
                          method="POST", payload={}, timeout=10)
                checkpoint(cancel_event)
            history = http_json(f"{self.base_url}/history/{prompt_id}", timeout=30)
            entry = history.get(prompt_id)
            if entry:
                status = entry.get("status", {})
                if status.get("completed"):
                    outputs = entry.get("outputs", {})
                    node_output = outputs.get(save_node, {})
                    images = node_output.get("images") or []
                    if not images:
                        raise AgentError(f"No image returned by ComfyUI: {entry}")
                    metadata = {"prompt_id": prompt_id, "workflow": workflow, "seed": seed}
                    if prompt_preview_node is not None:
                        texts = outputs.get(prompt_preview_node, {}).get("text") or []
                        if not texts or not texts[0].strip():
                            raise AgentError("MiniMax H3 Image 工作流未返回有效提示词，请重试或关闭提示词扩写")
                        metadata["effective_prompt"] = texts[0]
                    image = images[0]
                    if output and (image.get("filename") != RAW_FILENAME or image.get("subfolder") != output.parent.name
                                   or image.get("type") != "output"):
                        raise AgentError("ComfyUI 返回的文件与本次任务预留的位置不一致。")
                    query = urllib.parse.urlencode(
                        {
                            "filename": image["filename"],
                            "subfolder": image.get("subfolder", ""),
                            "type": image.get("type", "output"),
                        }
                    )
                    raw, _ = http_request(f"{self.base_url}/view?{query}", timeout=120)
                    return raw, {**metadata, "output_image": image}
                messages = status.get("messages") or []
                for message in messages:
                    if isinstance(message, list) and message[0] == "execution_error":
                        raise AgentError(f"ComfyUI execution error: {json.dumps(message[1], ensure_ascii=False)}")
                if status.get("status_str") == "error":
                    raise AgentError(f"ComfyUI failed: {json.dumps(status, ensure_ascii=False)}")
            if cancel_event is None:
                time.sleep(self.poll_interval)
            else:
                cancel_event.wait(self.poll_interval)
        raise AgentError(f"ComfyUI generation timed out after {self.request_timeout}s (prompt_id={prompt_id})")

    def describe(self) -> Dict[str, Any]:
        return {
            "base_url": self.base_url,
            "running": self._alive(),
            "models": self.models,
            "missing_models": self.check_models(),
        }
