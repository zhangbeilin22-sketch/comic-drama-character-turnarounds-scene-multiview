"""Durable ownership of studio files. All mutations take the registry lock before file locks."""
import json
import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from urllib.parse import unquote

from .prompt_records import TITLE, find_record, just_written_record
from .storage import atomic_destination, file_lock
from .utils import AgentError


class ChatBusy(AgentError):
    pass


_CHAT = re.compile(r"[A-Za-z0-9_-]{1,96}")
_JOB = re.compile(r"[0-9a-f]{32}")
_UPLOAD = re.compile(r"ref_(?:[0-9a-f]{32}|[0-9a-f]{10}_[1-9][0-9]?)\.(?:png|jpe?g|webp|gif|tiff?|bmp|avif|heic|heif|ico)", re.I)
_OLD_FOLDER = re.compile(r"(?:人物三视图|场景多视图|自由生图)_.+_[0-9]{8}")
_SCENE_ITEM = re.compile(r"(?:attempt|state|request|result|plan)\.json|frame-0[0-9]\.png|\.state\.json\.lock|\.writing-[A-Za-z0-9_-]+\.tmp")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, chat TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS job_stops (id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS job_intents (chat TEXT, digest TEXT, job TEXT, PRIMARY KEY(chat,digest));
CREATE TABLE IF NOT EXISTS assets (
 kind TEXT NOT NULL, name TEXT NOT NULL, owner TEXT, stamp TEXT, record TEXT,
 PRIMARY KEY(kind,name));
CREATE TABLE IF NOT EXISTS holders (
 chat TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY(chat,kind,name));
CREATE INDEX IF NOT EXISTS holders_asset ON holders(kind,name);
CREATE TABLE IF NOT EXISTS cleanup (chat TEXT PRIMARY KEY, deleted INTEGER, shared INTEGER, retained INTEGER);
CREATE TABLE IF NOT EXISTS inspected_scenes (job TEXT PRIMARY KEY);
"""


def _identifier(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise AgentError("聊天或任务标识无效。")
    return value


def _stamp(path):
    stat = path.stat()
    return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"


def _safe_path(root, name):
    """Only plain descendants, with no redirects, can be enrolled or unlinked."""
    path = root / name
    if path == root or not path.is_relative_to(root) or ".." in path.parts:
        raise AgentError("文件位置不属于工作室。")
    if any(":" in part for part in path.relative_to(root).parts):
        raise AgentError("文件名无效。")
    if path.resolve() != path:
        raise AgentError("工作室文件位置已经改变。")
    return path


class ChatFiles:
    def __init__(self, private_root, upload_dir, output_root, scene_root):
        self.private = Path(private_root).resolve()
        self.db = self.private / "ownership.sqlite3"
        self.roots = {"upload": Path(upload_dir).resolve(), "output": (Path(output_root).resolve() / "imagegen"),
                      "scene": Path(scene_root).resolve()}

    @contextmanager
    def locked(self, chat_id=None):
        if chat_id is not None:
            _identifier(chat_id, _CHAT)
        with file_lock(self.db), closing(sqlite3.connect(self.db)) as conn:
            conn.executescript(_SCHEMA)
            with conn:
                if chat_id is not None:
                    row = conn.execute("SELECT state FROM chats WHERE id=?", (chat_id,)).fetchone()
                    if row and row[0] != "open":
                        raise AgentError("此聊天正在删除或已经删除。")
                    conn.execute("INSERT OR IGNORE INTO chats VALUES (?, 'open')", (chat_id,))
                yield _ChatTransaction(self, conn, chat_id)

    def _read(self, query, params=()):
        if not self.db.is_file():
            return []
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='chats'").fetchone():
                return []
            return conn.execute(query, params).fetchall()

    def is_closed(self, chat_id):
        return bool(self._read("SELECT 1 FROM chats WHERE id=? AND state!='open'", (chat_id,)))

    def pending_deletions(self):
        return [row[0] for row in self._read("SELECT id FROM chats WHERE state='closing'")]

    def open_jobs(self, chat_id=None):
        if chat_id is not None:
            _identifier(chat_id, _CHAT)
        query = "SELECT jobs.id,jobs.chat FROM jobs JOIN chats ON chats.id=jobs.chat WHERE chats.state='open'"
        return self._read(query) if chat_id is None else self._read(query + " AND jobs.chat=?", (chat_id,))

    def job_owner(self, job_id):
        _identifier(job_id, _JOB)
        rows = self._read("SELECT jobs.chat FROM jobs JOIN chats ON chats.id=jobs.chat "
                          "WHERE jobs.id=? AND chats.state='open'", (job_id,))
        return rows[0][0] if rows else None

    def request_job_stop(self, job_id):
        _identifier(job_id, _JOB)
        with self.locked() as tx:
            tx.conn.execute("INSERT OR IGNORE INTO job_stops SELECT jobs.id FROM jobs JOIN chats "
                            "ON chats.id=jobs.chat WHERE jobs.id=? AND chats.state='open'", (job_id,))

    def job_should_stop(self, chat_id, job_id):
        try:
            return bool(self._read("SELECT 1 FROM chats WHERE id=? AND state!='open' "
                                   "UNION ALL SELECT 1 FROM job_stops WHERE id=?", (chat_id, job_id)))
        except sqlite3.OperationalError as exc:
            if "no such table: job_stops" not in str(exc):
                raise
            return self.is_closed(chat_id)

    def deletion_result(self, chat_id):
        if not self._read("SELECT 1 FROM chats WHERE id=? AND state='deleted'", (chat_id,)):
            return None
        rows = []
        if self._read("SELECT 1 FROM sqlite_master WHERE name='cleanup'"):
            rows = self._read("SELECT deleted,shared,retained FROM cleanup WHERE chat=?", (chat_id,))
        return dict(zip(("deleted", "shared", "retained"), rows[0] if rows else (0, 0, 0)))

    def _lease_path(self, job_id):
        return self.private / "leases" / _identifier(job_id, _JOB)

    @contextmanager
    def job_lease(self, chat_id, job_id):
        with ExitStack() as lease:
            with self.locked(chat_id) as tx:
                tx.add_job(job_id)
                lease.enter_context(file_lock(self._lease_path(job_id), wait=False))
            yield

    def job_active(self, job_id):
        path = self._lease_path(job_id)
        try:
            with file_lock(path, wait=False, create=False):
                return False
        except FileNotFoundError:
            return False
        except AgentError:
            return True

    def begin_delete(self, chat_id):
        _identifier(chat_id, _CHAT)
        with self.locked() as tx:
            tx.conn.execute("INSERT INTO chats VALUES (?, 'closing') ON CONFLICT(id) DO UPDATE SET state='closing' "
                            "WHERE state='open'", (chat_id,))
            return [row[0] for row in tx.conn.execute("SELECT id FROM jobs WHERE chat=?", (chat_id,))]

    def purge(self, chat_id):
        _identifier(chat_id, _CHAT)
        with self.locked() as tx:
            row = tx.conn.execute("SELECT state FROM chats WHERE id=?", (chat_id,)).fetchone()
            if not row or row[0] == "open":
                raise AgentError("请先登记删除聊天。")
            totals = tx.conn.execute("SELECT deleted,shared,retained FROM cleanup WHERE chat=?", (chat_id,)).fetchone()
            counts = dict(zip(("deleted", "shared", "retained"), totals or (0, 0, 0)))
            if row[0] == "deleted":
                return counts
            jobs = [r[0] for r in tx.conn.execute("SELECT id FROM jobs WHERE chat=?", (chat_id,))]
            if any(self.job_active(job_id) for job_id in jobs):
                raise ChatBusy("正在等待该聊天的任务退出。")
            # A process can exit after creating an attempt but before enrolling it.
            # Check each issuance once so a later cleanup retry cannot re-add a shared holder.
            tx.chat = chat_id
            for job_id in jobs:
                if not tx.conn.execute("SELECT 1 FROM inspected_scenes WHERE job=?", (job_id,)).fetchone():
                    tx.recover_issued_scene(job_id)
                    tx.conn.execute("INSERT INTO inspected_scenes VALUES (?)", (job_id,))
            tx.conn.commit()
            assets = tx.conn.execute("SELECT a.kind,a.name,a.owner,a.stamp,a.record FROM assets a JOIN holders h "
                                     "USING(kind,name) WHERE h.chat=?", (chat_id,)).fetchall()
            for kind, name, owner, stamp, record in assets:
                if tx.conn.execute("SELECT 1 FROM holders WHERE kind=? AND name=? AND chat!=?",
                                   (kind, name, chat_id)).fetchone():
                    counts["shared"] += 1
                else:
                    removed = owner is not None and self._remove(kind, name, stamp, record)
                    counts["deleted" if removed else "retained"] += 1
                    tx.conn.execute("DELETE FROM assets WHERE kind=? AND name=?", (kind, name))
                tx.conn.execute("DELETE FROM holders WHERE chat=? AND kind=? AND name=?", (chat_id, kind, name))
                tx.conn.execute("INSERT OR REPLACE INTO cleanup VALUES (?,?,?,?)",
                                (chat_id, counts["deleted"], counts["shared"], counts["retained"]))
                # Keep a finished file and its counters committed if a later file needs a retry.
                tx.conn.commit()
            for job_id in jobs:
                path = self._lease_path(job_id)
                path.with_name("." + path.name + ".lock").unlink(missing_ok=True)
                tx.conn.execute("DELETE FROM inspected_scenes WHERE job=?", (job_id,))
                tx.conn.execute("DELETE FROM job_stops WHERE id=?", (job_id,))
            tx.conn.execute("DELETE FROM holders WHERE chat=?", (chat_id,))
            tx.conn.execute("DELETE FROM jobs WHERE chat=?", (chat_id,))
            tx.conn.execute("DELETE FROM job_intents WHERE chat=?", (chat_id,))
            tx.conn.execute("UPDATE chats SET state='deleted' WHERE id=?", (chat_id,))
        return counts

    def _remove(self, kind, name, stamp, token):
        path = _safe_path(self.roots[kind], name)
        if kind == "scene":
            if path.is_dir():
                try:
                    with file_lock(path / "state.json", wait=False):
                        for member in path.iterdir():
                            if member.name == ".state.json.lock":
                                continue
                            if _SCENE_ITEM.fullmatch(member.name) and not member.is_symlink() and member.is_file():
                                member.unlink()
                except AgentError as exc:
                    raise ChatBusy("正在等待该场景任务退出。") from exc
                (path / ".state.json.lock").unlink(missing_ok=True)
                if any(path.iterdir()):
                    return False
                path.rmdir()
            return True
        existed = path.exists()
        replaced = existed and (not path.is_file() or _stamp(path) != stamp)
        unpruned_log = False
        if replaced and kind == "upload":
            return False
        if kind == "output":
            log = _safe_path(self.roots[kind], Path(name).parent / "生成提示词.txt")
            if log.is_file():
                with file_lock(log):
                    data = log.read_bytes()
                    row = find_record(data, path.name, token) if token else None
                    if row:
                        remainder = data[:row[2]] + data[row[3]:]
                        if remainder.strip() in (b"", TITLE.strip()):
                            log.unlink()
                        else:
                            with atomic_destination(log) as staged:
                                staged.write_bytes(remainder)
                    else:
                        # An already removed image and record are idempotent. Keep an edited
                        # record intact and report it even if the image was removed earlier.
                        heading = ("## " + path.name).encode()
                        unpruned_log = existed or heading in data.splitlines() or bool(token and token.encode() in data)
            elif log.exists():
                unpruned_log = True
        if replaced:
            return False
        path.unlink(missing_ok=True)
        if kind == "output" and path.parent != self.roots["output"] and path.parent.exists():
            sidecar = path.parent / ".生成提示词.txt.lock"
            if not any(item != sidecar for item in path.parent.iterdir()):
                sidecar.unlink(missing_ok=True)
                path.parent.rmdir()
        return not unpruned_log

    def import_legacy(self, rows):
        """Enroll only complete server-issued identifiers found in surviving chat history."""
        if not isinstance(rows, list):
            raise AgentError("旧聊天文件索引格式无效。")
        with self.locked() as tx:
            for row in rows:
                if not isinstance(row, dict):
                    continue
                chat = row.get("chatId")
                if not isinstance(chat, str) or not _CHAT.fullmatch(chat):
                    continue
                state = tx.conn.execute("SELECT state FROM chats WHERE id=?", (chat,)).fetchone()
                if state and state[0] != "open":
                    continue
                tx.conn.execute("INSERT OR IGNORE INTO chats VALUES (?, 'open')", (chat,))
                tx.chat = chat
                for field in ("uploads", "outputs", "jobs"):
                    values = row.get(field)
                    for value in values if isinstance(values, list) else []:
                        if not isinstance(value, str):
                            continue
                        try:
                            if field == "jobs":
                                if _JOB.fullmatch(value):
                                    tx.add_scene(value)
                            elif field == "uploads":
                                tx.add_upload(value)
                            elif value.startswith("/output/imagegen/"):
                                tx._legacy_output(value)
                        except (AgentError, FileNotFoundError):
                            continue


class _ChatTransaction:
    def __init__(self, store, conn, chat):
        self.store, self.conn, self.chat = store, conn, chat

    def add_job(self, job_id):
        if self.chat is None:
            return
        _identifier(job_id, _JOB)
        row = self.conn.execute("SELECT chat FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row and row[0] != self.chat:
            raise AgentError("任务编号已经关联到其他聊天。")
        self.conn.execute("INSERT OR IGNORE INTO jobs VALUES (?,?)", (job_id, self.chat))

    def job_for_intent(self, digest):
        row = self.conn.execute("SELECT job FROM job_intents WHERE chat=? AND digest=?",
                                (self.chat, digest)).fetchone()
        return row[0] if row else None

    def set_job_intent(self, digest, job_id):
        self.conn.execute("INSERT OR REPLACE INTO job_intents VALUES (?,?,?)",
                          (self.chat, digest, job_id))

    def _key(self, value):
        if not isinstance(value, (str, Path)):
            raise AgentError("聊天文件标识无效。")
        value = str(value)
        if value.startswith("/uploads/"):
            value = unquote(value[len("/uploads/"):])
        if _UPLOAD.fullmatch(value):
            return "upload", value
        if value.startswith("/output/imagegen/"):
            path = self.store.roots["output"] / unquote(value[len("/output/imagegen/"):])
        else:
            path = Path(value)
        if path.is_absolute() and path.parent == self.store.roots["upload"] and _UPLOAD.fullmatch(path.name):
            return "upload", path.name
        if path.is_absolute() and path.is_relative_to(self.store.roots["output"]) and path.suffix.lower() == ".png":
            return "output", path.relative_to(self.store.roots["output"]).as_posix()
        raise AgentError("只能登记工作室生成的图片和上传附件。")

    def _hold(self, kind, name, owner=False, token=None):
        if self.chat is None:
            return
        path = _safe_path(self.store.roots[kind], name)
        if not (path.is_dir() if kind == "scene" else path.is_file()):
            raise AgentError("登记的工作室文件不存在。")
        stamp = None if kind == "scene" else _stamp(path)
        self.conn.execute("INSERT INTO assets VALUES (?,?,?,?,?) ON CONFLICT(kind,name) DO UPDATE SET "
                          "owner=excluded.owner, stamp=excluded.stamp, record=excluded.record "
                          "WHERE assets.owner IS NULL AND excluded.owner IS NOT NULL",
                          (kind, name, self.chat if owner else None, stamp, token))
        self.conn.execute("INSERT OR IGNORE INTO holders VALUES (?,?,?)", (self.chat, kind, name))

    def add_upload(self, attachment_id):
        kind, name = self._key(attachment_id)
        if kind != "upload":
            raise AgentError("上传附件标识无效。")
        self._hold(kind, name, True)

    def add_output(self, path):
        kind, name = self._key(path)
        if kind != "output":
            raise AgentError("生成结果位置无效。")
        path = _safe_path(self.store.roots[kind], name)
        log = _safe_path(self.store.roots[kind], Path(name).parent / "生成提示词.txt")
        row = just_written_record(log.read_bytes(), path.name) if log.is_file() else None
        self._hold(kind, name, True, row[1] if row else None)

    def _legacy_output(self, url):
        kind, name = self._key(url)
        path = _safe_path(self.store.roots[kind], name)
        if not _OLD_FOLDER.fullmatch(path.parent.name) or not re.fullmatch(r"\d{2}_.+\.png", path.name):
            return
        log = _safe_path(self.store.roots[kind], Path(name).parent / "生成提示词.txt")
        row = find_record(log.read_bytes(), path.name) if log.is_file() else None
        self._hold(kind, name, bool(row), row[1] if row else None)

    def add_reference(self, value):
        kind, name = self._key(value)
        self._hold(kind, name)

    def _origin(self, directory):
        root = self.store.roots["scene"]
        record = _safe_path(root, directory.relative_to(root) / "attempt.json")
        try:
            metadata = json.loads(record.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError) as exc:
            raise AgentError("没有可核实的场景断点。") from exc
        return _identifier(metadata.get("origin") if isinstance(metadata, dict) else None, _JOB)

    def add_scene(self, job_id):
        _identifier(job_id, _JOB)
        root = self.store.roots["scene"]
        attempt = _safe_path(root, "job-" + job_id)
        origin = self._origin(attempt)
        original = _safe_path(root, "job-" + origin)
        if self._origin(original) != origin:
            raise AgentError("断点的原任务不一致。")
        self._hold("scene", original.name, True)
        if original != attempt:
            self._hold("scene", attempt.name, True)

    def recover_issued_scene(self, job_id):
        root = self.store.roots["scene"]
        attempt = _safe_path(root, "job-" + _identifier(job_id, _JOB))
        if not attempt.is_dir():
            return
        try:
            origin = self._origin(attempt)
        except AgentError:
            # Only an empty directory or the atomic writer's scratch files precede
            # the attempt identity. Leave any other unverifiable contents alone.
            if not (attempt / "attempt.json").exists() and all(
                re.fullmatch(r"\.writing-[A-Za-z0-9_-]+\.tmp", child.name) for child in attempt.iterdir()
            ):
                self._hold("scene", attempt.name, True)
            return
        self._hold("scene", attempt.name, True)
        original_name = "job-" + origin
        if original_name != attempt.name and self.conn.execute(
            "SELECT 1 FROM assets WHERE kind='scene' AND name=? AND owner IS NOT NULL", (original_name,)
        ).fetchone():
            original = _safe_path(root, original_name)
            if original.is_dir() and self._origin(original) == origin:
                self._hold("scene", original_name)
