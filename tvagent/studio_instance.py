"""Reuse the running local installation and remember its last successful port."""

import hashlib
import json
import os
import time
import urllib.error
import urllib.request

from .storage import atomic_json, file_lock


def installation_id(root):
    return hashlib.sha256(os.path.normcase(str(root.resolve())).encode("utf-8")).hexdigest()


def remembered_port(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))["port"]
        if type(value) is int and 0 < value < 65536:
            return value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def window_url(port):
    return f"http://127.0.0.1:{port}"


def matches_instance(url, expected):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "/api/instance", timeout=.4) as response:
            return json.load(response).get("installation") == expected
    except (OSError, ValueError, AttributeError):
        return False


def choose_window(record, root, bind, *, configured=None, reuse=True):
    """Return the owned listener, or the URL of this installation's existing listener."""
    with file_lock(record):
        preferred = remembered_port(record)
        if reuse and configured != 0:
            choices = (configured,) if configured is not None else (preferred, 8766, 18766)
            expected = installation_id(root)
            for port in dict.fromkeys(port for port in choices if port):
                url = window_url(port)
                # A second launcher can arrive just before the first starts serving.
                for attempt in range(2 if port == preferred else 1):
                    if matches_instance(url, expected):
                        return None, url
                    if attempt == 0 and port == preferred:
                        time.sleep(.15)
        listener = bind(preferred=preferred)
        try:
            atomic_json(record, {"port": listener.server_port})
        except OSError:
            listener.server_close()
            raise
        return listener, window_url(listener.server_port)
