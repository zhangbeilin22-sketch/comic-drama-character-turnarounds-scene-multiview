"""Durable ownership records for files shared with the local ComfyUI process."""
import errno
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .config import ROOT
from .storage import atomic_json, file_lock
from .utils import AgentError, http_json


REGISTRY = ROOT / ".agent-state" / "comfy"
RAW_FILENAME = "image_0_00001_.png"
_sweeping = set()
_sweep_lock = threading.Lock()


def _job_dir(job_id, registry):
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", job_id):
        raise ValueError("无效的工作室任务编号")
    return Path(registry or REGISTRY) / job_id


def _identity(path):
    stat = path.lstat()
    return [stat.st_dev, stat.st_ino]


def _matches(path, identity):
    return path.resolve() == path and path.exists() and identity[1] and _identity(path) == identity


def _erase(record, data):
    """Unlink only the exact filesystem objects reserved before the generation."""
    token = record.stem
    for entry in data["files"]:
        path = Path(entry["path"])
        is_input = re.fullmatch(rf"tvagent_{token}_(canvas\.png|ref\d+\.[a-z0-9]+)", path.name)
        is_raw = path.name == RAW_FILENAME and path.parent.name == "tvagent-" + token
        if (is_input or is_raw) and _matches(path.parent, entry["parent"]) and _matches(path, entry["id"]):
            path.unlink()
    folder = data.get("output_folder")
    if folder:
        path = Path(folder["path"])
        if path.name == "tvagent-" + token and _matches(path, folder["id"]):
            try:
                path.rmdir()
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
    record.unlink(missing_ok=True)


def _discard_lock(record):
    # The unique record ID is never reused. Consumers skip an absent record.
    if not record.exists():
        try:
            record.with_name("." + record.name + ".lock").unlink(missing_ok=True)
            record.parent.rmdir()
        except OSError:
            pass


class ComfyLease:
    def __init__(self, owner, base_url, registry=None):
        self.owner, self.registry = owner, registry
        self.token = uuid.uuid4().hex
        self.record = _job_dir(owner, registry) / (self.token + ".json")
        self.guard = file_lock(self.record)
        self.guard.__enter__()
        self.data = {"base_url": base_url, "files": [], "submitted_at": None}
        try:
            atomic_json(self.record, self.data)
        except BaseException:
            self.guard.__exit__(None, None, None)
            _discard_lock(self.record)
            raise

    def reserve(self, path):
        path = Path(path)
        with path.open("xb"):
            pass
        try:
            self.data["files"].append({"path": str(path), "id": _identity(path), "parent": _identity(path.parent)})
            atomic_json(self.record, self.data)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path

    def reserve_output(self, root):
        folder = Path(root).resolve() / ("tvagent-" + self.token)
        folder.mkdir(exist_ok=False)
        self.data["output_folder"] = {"path": str(folder), "id": _identity(folder)}
        atomic_json(self.record, self.data)
        return self.reserve(folder / RAW_FILENAME)

    def submitted(self, prompt_id, confirmed=False):
        self.data.update(prompt_id=prompt_id, confirmed=confirmed, submitted_at=time.time())
        atomic_json(self.record, self.data)

    def close(self, terminal):
        if self.guard is None:
            return
        try:
            if terminal:
                _erase(self.record, self.data)
        except OSError:
            # For example, a temporarily held Windows image handle.
            self.data["submitted_at"] = None
            atomic_json(self.record, self.data)
        finally:
            self.guard.__exit__(None, None, None)
            self.guard = None
            _discard_lock(self.record)
        if self.record.exists():
            schedule_cleanup(self.owner, self.registry)


def _terminal(data):
    if data.get("submitted_at") is None:
        return True
    url = data["base_url"].rstrip("/") + "/api/jobs/" + data["prompt_id"]
    try:
        status = http_json(url, timeout=2).get("status")
        if status in ("completed", "failed", "cancelled"):
            return True
        if status in ("pending", "in_progress"):
            # No live studio holds this record. Stop only the abandoned UUID.
            http_json(url + "/cancel", method="POST", payload={}, timeout=2)
    except (AgentError, OSError) as exc:
        absent = getattr(exc.__cause__, "code", None) == 404
        cause = getattr(exc.__cause__, "reason", exc)
        if (urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1") and
                (isinstance(cause, ConnectionRefusedError) or getattr(cause, "winerror", None) == 10061)):
            if os.name == "nt":
                from ctypes import windll
                # UNC shares and mapped network drives may outlive a local proxy.
                if any(windll.kernel32.GetDriveTypeW(Path(entry["path"]).anchor) != 3 for entry in data["files"]):
                    return False
            return True
        if absent and (data.get("confirmed") or time.time() - data["submitted_at"] >= 60):
            # Older servers can also answer 404 when the per-job API is absent.
            try:
                queue = http_json(data["base_url"].rstrip("/") + "/queue", timeout=2)
                rows = queue["queue_running"] + queue["queue_pending"]
                return all(row[1] != data["prompt_id"] for row in rows)
            except (AgentError, OSError, KeyError, IndexError, TypeError):
                return False
        return False
    return False


def _sweep(owner, registry):
    directory = _job_dir(owner, registry)
    for record in directory.glob("*.json"):
        if not re.fullmatch(r"[a-f0-9]{32}", record.stem) or record.resolve() != record:
            continue
        try:
            with file_lock(record, wait=False):
                if record.exists():
                    data = json.loads(record.read_text(encoding="utf8"))
                    if _terminal(data):
                        _erase(record, data)
        except (AgentError, OSError, ValueError, KeyError, TypeError):
            continue
        finally:
            _discard_lock(record)
    return not any(directory.glob("*.json"))


def schedule_cleanup(owner, registry=None):
    key = _job_dir(owner, registry)
    with _sweep_lock:
        if key in _sweeping:
            return
        _sweeping.add(key)
    def clean():
        try:
            delay = 1
            while True:
                if _sweep(owner, registry):
                    with _sweep_lock:
                        if not any(key.glob("*.json")):
                            _sweeping.discard(key)
                            return
                time.sleep(delay)
                delay = min(30, delay * 2)
        except BaseException:
            with _sweep_lock:
                _sweeping.discard(key)
            raise
    threading.Thread(target=clean, daemon=True).start()


def reclaim_job_files(job_id, registry=None):
    complete = _sweep(job_id, registry)
    if not complete:
        schedule_cleanup(job_id, registry)
    return complete


def resume_comfy_cleanup(registry=None):
    for directory in Path(registry or REGISTRY).glob("*"):
        if directory.is_dir() and directory.resolve() == directory and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", directory.name):
            schedule_cleanup(directory.name, registry)
