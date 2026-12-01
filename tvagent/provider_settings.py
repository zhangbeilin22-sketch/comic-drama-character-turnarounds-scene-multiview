"""Local provider profiles and on-demand model discovery for the web UI."""
import json
import os
import re
import socket
import ssl
import threading
import http.client
import urllib.error
import urllib.parse
import urllib.request

from .config import BoundCredential, get_api_key, provider_config
from .providers import _auth_headers, supports_transparency
from .storage import atomic_destination, file_lock
from .utils import AgentError

PROFILE_LOCK = threading.RLock()


def snapshot_provider(cfg, name):
    """Pin the destination, model and credential to the same profile revision."""
    with PROFILE_LOCK:
        provider = provider_config(cfg, name)
        if provider.get("api_key_env"):
            provider["_credential"] = BoundCredential(get_api_key(provider))
        return provider


def public_profile(cfg, name):
    p = provider_config(cfg, name)
    local = p.get("kind") == "comfyui"
    model = cfg.get("comfyui", {}).get("models", {}).get("unet", "") if local else p.get("model", "")
    return {
        "id": name, "label": p.get("label", name), "kind": p["kind"],
        "keySet": bool(get_api_key(p)), "model": model,
        "models": list(dict.fromkeys(filter(None, [cfg["providers"][name].get("model"), *p.get("models", [])]))),
        "canList": bool(p.get("model_list")), "editUrl": bool(p.get("base_url_env")),
        "baseUrl": p.get("base_url", ""),
        "supportsTransparency": local or supports_transparency(p),
    }


def cloud_profile(cfg, name):
    if not isinstance(name, str) or name not in cfg["providers"]:
        raise AgentError("请选择有效的厂商")
    p = snapshot_provider(cfg, name)
    if not p.get("api_key_env"):
        raise AgentError("本地接口不需要云端配置")
    return p


def field(body, name, limit=4096):
    value = body.get(name, "")
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise AgentError("字段过长或含有换行等无效字符")
    return value.strip()


def connection(p, body):
    old_url = p.get("base_url", "").rstrip("/")
    url = field(body, "baseUrl").rstrip("/") if "baseUrl" in body else old_url
    if url != old_url and not p.get("base_url_env"):
        raise AgentError("这个厂商的接口地址不可修改")
    try:
        parts = urllib.parse.urlsplit(url)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if not (parts.scheme == "https" or (local and parts.scheme == "http")) or not parts.hostname or parts.username is not None or parts.query or parts.fragment or "\\" in url or any(c.isspace() for c in url):
            raise ValueError()
        _ = parts.port
    except ValueError:
        raise AgentError("请填写完整的 HTTPS 接口地址；本机接口也可以使用 HTTP") from None
    new_key = field(body, "apiKey")
    if url != old_url and get_api_key(p) and not new_key and not body.get("clearKey"):
        raise AgentError("更换接口地址时，请重新填写该地址的 Key，或移除原 Key")
    return url, new_key


def write_env(path, updates, *, update_process=True):
    """Replace all fields together, retaining unrelated settings and comments."""
    if not updates:
        return
    if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) for k in updates):
        raise AgentError("配置中的环境变量名无效")
    remaining = dict(updates)
    lines = []
    for line in path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []:
        key, sep, _ = line.partition("=")
        key = key.strip()
        if sep and key in updates:
            if key in remaining:
                lines.append(f"{key}={remaining.pop(key)}")
        else:
            lines.append(line)
    lines.extend(f"{key}={value}" for key, value in remaining.items())
    with atomic_destination(path) as tmp_path:
        tmp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if update_process:
        os.environ.update(updates)


def save_profile(cfg, body, env_path):
    with PROFILE_LOCK, file_lock(env_path):
        persistent = cfg.get('_env_path') is not None
        if persistent:
            cfg = {**cfg, '_env_path': env_path}
        name = body.get("provider")
        p = cloud_profile(cfg, name)
        url, key = connection(p, body)
        model = field(body, "model", 256)
        if not model or any(c.isspace() for c in model):
            raise AgentError("请选择模型或输入有效的模型 ID")
        updates = {}
        if model != p.get("model"):
            updates[p["model_env"]] = model
        changed_url = url != p.get("base_url")
        if body.get("clearKey") and key:
            raise AgentError("请在更换和移除 Key 中选择一项")
        if key or body.get("clearKey") or changed_url:
            updates[p["api_key_env"]] = key
            if p.get("base_url_env"):
                # Another running studio may have saved a different destination.
                # Commit the key with the URL the user actually saw in this window.
                updates[p["base_url_env"]] = url
        write_env(env_path, updates, update_process=not persistent)
        return public_profile(cfg, name)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _probe_target(cfg, body):
    name = field(body, "provider", 128)
    if name in cfg["providers"] and cfg["providers"][name].get("kind") == "comfyui":
        return cfg["comfyui"]["base_url"].rstrip("/") + "/system_stats", {}, "comfy"
    provider = cloud_profile(cfg, name)
    base, key = connection(provider, body)
    if name == "minimax":
        # Test the image route without submitting a generation request.
        return base + provider["endpoint"], {}, "head"
    if not key and not body.get("clearKey"):
        key = get_api_key(provider)
    if not key:
        raise AgentError("请先填写 API Key，再测试连接。")
    if not key.isascii():
        raise AgentError("API Key 含有无效字符，请重新复制。")
    headers = _auth_headers(provider, key)
    if provider["kind"] == "gemini":
        return base + "/models?pageSize=1", {"x-goog-api-key": key}, "gemini"
    if provider["kind"] == "stability":
        return base + "/v1/user/balance", headers, "balance"
    if name == "azure_openai":
        return base + "/openai/models?api-version=2024-10-21", headers, "models"
    if provider["kind"] == "dashscope" and base.endswith("/api/v1"):
        base = base[:-len("/api/v1")] + "/compatible-mode/v1"
    return base + "/models", headers, "models"


def _probe_http_error(code):
    if code in (401, 403):
        raise AgentError(f"接口已响应（HTTP {code}），请求未获授权。请检查 Key、访问权限和地区限制。")
    if code == 429:
        raise AgentError("接口已响应（HTTP 429），请求受限。请检查配额或稍后重试。")
    if code in (404, 405, 501):
        return {"status": "limited", "message": f"服务已响应（HTTP {code}），但该地址不支持此只读检查。请核对接口地址，Key 和生图权限尚未验证。"}
    raise AgentError(f"检测请求未成功（HTTP {code}），请检查接口地址和服务状态。")


def probe_connection(cfg, body):
    url, headers, kind = _probe_target(cfg, body)
    method = "HEAD" if kind == "head" else "GET"
    request = urllib.request.Request(url, headers={**headers, "Accept": "application/json"}, method=method)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=8) as response:
            if kind == "head":
                return {"status": "limited", "message": "已连到生图接口。此检查仅验证地址可达，Key 和生图权限尚未验证。"}
            data = response.read(2_000_001)
    except urllib.error.HTTPError as exc:
        exc.close()
        if kind == "head" and exc.code in (401, 403, 405):
            return {"status": "limited", "message": f"生图接口已响应（HTTP {exc.code}）。此检查仅验证地址可达，Key 和生图权限尚未验证。"}
        return _probe_http_error(exc.code)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        cause = getattr(exc, "reason", exc)
        if isinstance(cause, (TimeoutError, socket.timeout)):
            raise AgentError("连接超时，请稍后重试或检查网络。") from None
        if isinstance(cause, ssl.SSLError):
            raise AgentError("HTTPS 安全连接失败，请检查服务端证书和代理设置。") from None
        if kind == "comfy":
            raise AgentError("未连上 ComfyUI，请确认本地服务已启动且地址正确。") from None
        raise AgentError("无法连接接口，请检查地址、网络和代理设置。") from None
    try:
        payload = json.loads(data) if len(data) <= 2_000_000 else None
    except (ValueError, UnicodeError):
        payload = None
    expected, value_type = {"models": ("data", list), "gemini": ("models", list),
                            "balance": ("credits", (int, float)), "comfy": ("system", dict)}[kind]
    if not isinstance(payload, dict) or "error" in payload or not isinstance(payload.get(expected), value_type):
        return {"status": "limited", "message": "服务已响应，但返回内容与预期的 API 格式不符。请检查接口地址。"}
    message = "连接成功，已读取 ComfyUI 运行状态。" if kind == "comfy" else "连接成功，接口已接受只读查询。所选模型的生图权限需在生成时确认。"
    return {"status": "ok", "message": message}


def model_page(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=10) as resp:
            data = resp.read(2_000_001)
        if len(data) <= 2_000_000:
            result = json.loads(data)
            if isinstance(result, dict):
                return result
    except urllib.error.HTTPError as exc:
        raise AgentError(f"读取列表失败（HTTP {exc.code}），请检查接口地址和 Key 权限。") from None
    except (OSError, ValueError, UnicodeError):
        pass
    raise AgentError("接口未返回有效的模型列表，仍可选择预设或手动填写")


def discover_models(cfg, body):
    p = cloud_profile(cfg, body.get("provider"))
    mode = p.get("model_list")
    if not mode:
        raise AgentError("该接口请使用预设模型或手动输入")
    base, key = connection(p, body)
    key = key or ("" if body.get("clearKey") else get_api_key(p))
    if not key:
        raise AgentError("请先填写 API Key")
    headers = {"x-goog-api-key": key} if mode == "gemini" else {"Authorization": "Bearer " + key}
    url = base + "/models"
    if mode == "siliconflow":
        url += "?type=image"
    ids = []
    for _ in range(6):
        data = model_page(url, headers)
        rows = data.get("models" if mode == "gemini" else "data")
        if not isinstance(rows, list):
            raise AgentError("接口未提供模型列表，仍可选择预设或手动填写")
        for row in rows:
            if not isinstance(row, dict):
                continue
            ident = row.get("name" if mode == "gemini" else "id")
            if not isinstance(ident, str) or not ident or len(ident) > 256:
                continue
            if mode == "gemini":
                ident = ident.removeprefix("models/")
                if "image" not in ident or "generateContent" not in row.get("supportedGenerationMethods", []):
                    continue
            if mode == "openai" and not ident.startswith(("gpt-image-", "chatgpt-image-", "dall-e-")):
                continue
            ids.append(ident)
        token = data.get("nextPageToken")
        if mode != "gemini" or not token:
            break
        url = base + "/models?" + urllib.parse.urlencode({"pageToken": token})
    return sorted(set(ids))
