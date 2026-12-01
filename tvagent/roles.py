"""Store user-approved character references independently of their source chat."""

import json
import re
import shutil
import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qs

from .storage import MAX_ATTACHMENT_BYTES, atomic_destination, atomic_json, file_lock, resolve_references, save_attachment
from .utils import AgentError


class RoleArchive:
    def __init__(self, root):
        self.root = root
        self.index = root / "roles.json"

    def list(self):
        try:
            return json.loads(self.index.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []

    def _image_path(self, version_id):
        if not isinstance(version_id, str) or not re.fullmatch(r"[0-9a-f]{32}", version_id):
            raise AgentError("角色版本无效。")
        return self.root / "images" / (version_id + ".png")

    def get_version(self, role_id, version_id):
        role = next((item for item in self.list() if item["id"] == role_id), None)
        if role:
            for version in role["versions"]:
                if version["id"] == version_id:
                    return role, version, self._image_path(version_id)
        raise AgentError("找不到角色版本。")

    def add(self, name, role_id, source, result):
        name = name.strip() if isinstance(name, str) else ""
        if not role_id and not 1 <= len(name) <= 80:
            raise AgentError("请输入 1 至 80 个字符的角色名称。")
        with file_lock(self.index):
            roles = self.list()
            role = next((item for item in roles if item["id"] == role_id), None)
            if role is None:
                if role_id:
                    raise AgentError("找不到该角色，请重新选择。")
                role = {"id": uuid.uuid4().hex, "name": name, "versions": []}
                roles.insert(0, role)
            version_id = uuid.uuid4().hex
            settings = result.get("settings") or {}
            version = {
                "id": version_id,
                "number": len(role["versions"]) + 1,
                "created": datetime.now(timezone.utc).isoformat(),
                "name": result.get("name") or role["name"],
                "imageUrl": f'/api/role-image?roleId={role["id"]}&versionId={version_id}',
                "settings": {key: settings[key] for key in ("character", "outfit", "style_preset", "style", "layout")
                             if key in settings},
            }
            path = self._image_path(version_id)
            with atomic_destination(path) as staged:
                shutil.copyfile(source, staged)
            role["versions"].insert(0, version)
            try:
                atomic_json(self.index, roles)
            except (ValueError, OSError):
                path.unlink(missing_ok=True)
                raise
            return role


def role_get(handler, path, query, archive):
    if path not in ("/api/roles", "/api/role-image"):
        return False
    local_hosts = {f"127.0.0.1:{handler.server.server_port}", f"localhost:{handler.server.server_port}"}
    if handler.headers.get("Host") not in local_hosts or handler.headers.get("Sec-Fetch-Site") == "cross-site":
        handler._json({"error": "请在本机工作室操作。"}, 403)
        return True
    try:
        if path == "/api/roles":
            handler._json({"roles": archive.list()})
        else:
            fields = parse_qs(query)
            _, _, image = archive.get_version(fields.get("roleId", [""])[0], fields.get("versionId", [""])[0])
            handler._send(200, image.read_bytes(), "image/png")
    except (AgentError, FileNotFoundError):
        handler._json({"error": "找不到该角色版本。"}, 404)
    except (OSError, ValueError):
        handler._json({"error": "无法读取角色档案。"}, 500)
    return True


def role_post(handler, path, archive, chat_files, lookup_job, uploads, output):
    if path not in ("/api/roles", "/api/roles/use"):
        return False
    if handler.headers.get_content_type() != "application/json":
        handler._json({"error": "需要 JSON 请求。"}, 415)
        return True
    body = handler._body_json()
    try:
        if not isinstance(body, dict) or not isinstance(body.get("chatId"), str) or not body["chatId"]:
            raise AgentError("请选择要使用的聊天。")
        chat_id = body["chatId"]
        if path == "/api/roles":
            job_id, url = body.get("jobId"), body.get("imageUrl")
            if not isinstance(job_id, str) or not job_id or not isinstance(url, str) or not url:
                raise AgentError("请选择一张人物成品。")
            job = lookup_job(job_id, chat_id)
            result = next((item for item in (job or {}).get("results", [job]) if item and item.get("imageUrl") == url), None)
            if not result or (result.get("settings") or {}).get("mode") != "character":
                raise AgentError("找不到这张人物成品。")
            with chat_files().locked(chat_id):
                source, = resolve_references([url], uploads, output)
                role = archive.add(body.get("name"), body.get("roleId"), source, result)
            handler._json({"role": role})
        else:
            role, version, source = archive.get_version(body.get("roleId"), body.get("versionId"))
            with chat_files().locked(chat_id) as tx:
                with source.open("rb") as image:
                    data = image.read(MAX_ATTACHMENT_BYTES + 1)
                attachment = save_attachment(uploads, role["name"] + ".png", data)
                tx.add_upload(attachment["id"])
            handler._json({"files": [attachment], "role": role, "version": version})
    except (AgentError, ValueError) as exc:
        handler._json({"error": str(exc)}, 400)
    except OSError:
        handler._json({"error": "无法保存角色档案，请检查本机存储。"}, 500)
    return True
