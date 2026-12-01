import io
import multiprocessing
import uuid

import pytest
from PIL import Image

from tvagent.chat_files import ChatBusy, ChatFiles
from tvagent.scenes import start_scene_attempt
from tvagent.storage import file_lock, save_attachment
from tvagent.utils import AgentError, write_prompt_log


def store_at(root):
    return ChatFiles(root / "private", root / "uploads", root / "output", root / "scenes")


def make_upload(store, chat):
    data = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(data, "PNG")
    with store.locked(chat) as tx:
        ref = save_attachment(store.roots["upload"], "人物.png", data.getvalue())
        tx.add_upload(ref["id"])
    return ref


def make_output(store, chat, name, prompt):
    file = store.roots["output"] / "人物三视图_测试_20261201" / name
    log = file.parent / "生成提示词.txt"
    with store.locked(chat) as tx:
        with file_lock(log):
            Image.new("RGB", (8, 8), "blue").save(file)
            write_prompt_log(log, [dict(file=name, prompt=prompt)], append=True)
        tx.add_output(file)
    return file, log


def test_shared_asset_deleted_only_after_last_holder_and_prompt_frames_are_safe(tmp_path):
    store = store_at(tmp_path)
    ref = make_upload(store, "a")
    path, log = make_output(store, "a", "01_A_三视图.png", "A的设定")
    fake_heading = "\n```\n## 01_A_三视图.png\n- 时间: now\n```text\n保留此文本"
    other, _ = make_output(store, "b", "01_B_三视图.png", "B的设定" + fake_heading)
    with store.locked("b") as tx:
        tx.add_reference(ref["url"])
    store.begin_delete("a")
    store.purge("a")
    assert not path.exists()
    assert other.exists()
    assert (store.roots["upload"] / ref["id"]).exists()
    remaining = log.read_text(encoding="utf-8")
    assert "A的设定" not in remaining and "B的设定" + fake_heading in remaining
    assert store.is_closed("a")
    with pytest.raises(AgentError):
        with store.locked("a"):
            pytest.fail("删除后的聊天被重新打开")
    store.begin_delete("b")
    store.purge("b")
    assert not other.parent.exists()
    assert not (store.roots["upload"] / ref["id"]).exists()


def _keep_job_running(root, chat, job_id, started, finish):
    with store_at(root).job_lease(chat, job_id):
        started.set()
        finish.wait(10)


def test_active_process_and_pending_delete_can_resume_after_restart(tmp_path):
    store = store_at(tmp_path)
    assert store.pending_deletions() == []
    assert not store.private.exists()
    job_id = uuid.uuid4().hex
    ctx = multiprocessing.get_context("spawn")
    started, finish = ctx.Event(), ctx.Event()
    child = ctx.Process(target=_keep_job_running, args=(tmp_path, "busy", job_id, started, finish))
    child.start()
    try:
        assert started.wait(8)
        assert store.job_active(job_id)
        assert store.begin_delete("busy") == [job_id]
        with pytest.raises(ChatBusy):
            store.purge("busy")
        assert store_at(tmp_path).pending_deletions() == ["busy"]
    finally:
        finish.set()
        child.join(10)
        if child.is_alive():
            child.terminate()
            child.join()
        child.close()
    reopened = store_at(tmp_path)
    reopened.purge("busy")
    assert reopened.pending_deletions() == [] and not reopened.job_active(job_id)
    with pytest.raises(AgentError):
        with reopened.job_lease("busy", job_id):
            pytest.fail("已删除聊天的任务开始运行")


def test_legacy_migration_requires_output_evidence_and_preserves_shared_new_owner(tmp_path):
    store = store_at(tmp_path)
    ref = make_upload(store, "creator")
    path, log = make_output(store, "creator", "01_A_三视图.png", "这是已登记的作品")
    old = path.with_name("02_B_三视图.png")
    manual = path.with_name("03_C_三视图.png")
    old.write_bytes(path.read_bytes())
    manual.write_bytes(old.read_bytes())
    # Prefix a genuine older record to the mixed-format log.
    old_text = (f"# 生成记录\r\n\r\n## {old.name}\r\n- 时间: 2026\r\n- 工具/接口: 本地\r\n"
                "- 尺寸: 8x8\r\n- 提示词类型: 原文\r\n\r\n```text\r\n旧提示词\r\n```\r\n")
    from tvagent.prompt_records import TITLE
    log.write_bytes(old_text.encode() + log.read_bytes().removeprefix(TITLE))
    def url(p):
        return "/output/imagegen/" + p.relative_to(store.roots["output"]).as_posix()
    rows = [dict(chatId="legacy", uploads=[ref["id"]], outputs=[url(path), url(old), url(manual), str(tmp_path)])]
    store.import_legacy(rows)
    store.begin_delete("legacy")
    store.purge("legacy")
    assert not old.exists() and manual.exists() and path.exists()
    assert "旧提示词" not in log.read_text(encoding="utf-8")
    assert (store.roots["upload"] / ref["id"]).exists()
    store.import_legacy(rows)
    assert store.is_closed("legacy")


def test_scene_aliases_retain_shared_original_and_keep_unknown_files(tmp_path):
    store = store_at(tmp_path)
    first, retry = uuid.uuid4().hex, uuid.uuid4().hex
    with pytest.raises(RuntimeError):
        with start_scene_attempt(store.roots["scene"], first, {}):
            with store.locked("a") as tx:
                tx.add_scene(first)
            raise RuntimeError("中断")
    with start_scene_attempt(store.roots["scene"], retry, {}, retry_of=first) as original:
        with store.locked("b") as tx:
            tx.add_scene(retry)
    store.begin_delete("a")
    store.purge("a")
    assert original.is_dir()
    unrelated = original / "用户笔记.txt"
    unrelated.write_text("保留", encoding="utf-8")
    store.begin_delete("b")
    store.purge("b")
    assert unrelated.exists() and not (original / "state.json").exists()
    assert not (store.roots["scene"] / ("job-" + retry)).exists()


def test_partial_cleanup_can_retry_and_replaced_output_survives(tmp_path, monkeypatch):
    store = store_at(tmp_path)
    refs = [make_upload(store, "a") for _ in range(2)]
    work, log = make_output(store, "a", "01_三视图.png", "移除这段原始记录")
    work.write_bytes(b"user replacement")
    store.begin_delete("a")
    remove = store._remove
    calls = []
    def fail_once(*args):
        if len(calls) == 1:
            raise PermissionError("暂时无法写入")
        calls.append(args[1])
        return remove(*args)
    monkeypatch.setattr(store, "_remove", fail_once)
    with pytest.raises(PermissionError):
        store.purge("a")
    reopened = store_at(tmp_path)
    assert reopened.pending_deletions() == ["a"]
    counts = reopened.purge("a")
    assert counts == {"retained": 1, "deleted": 2, "shared": 0}
    assert reopened.purge("a") == reopened.deletion_result("a") == counts
    assert work.read_bytes() == b"user replacement" and not log.exists()
    assert not any((store.roots["upload"] / ref["id"]).exists() for ref in refs)


def test_edited_prompt_log_is_preserved_and_counted_in_tombstone(tmp_path):
    store = store_at(tmp_path)
    image, log = make_output(store, "edited", "01_三视图.png", "original prompt")
    log.write_bytes(log.read_bytes().replace(b"original prompt", b"edited prompt"))
    store.begin_delete("edited")
    assert store.deletion_result("edited") is None
    first = store.purge("edited")
    assert first["retained"] == 1
    assert not image.exists() and b"edited prompt" in log.read_bytes()
    assert store_at(tmp_path).deletion_result("edited") == first


@pytest.mark.parametrize("registered_origin", [False, True])
def test_missing_checkpoint_registration_recovers_only_issued_attempt(tmp_path, registered_origin):
    store = store_at(tmp_path)
    root = store.roots["scene"]
    first, retry = uuid.uuid4().hex, uuid.uuid4().hex
    with pytest.raises(RuntimeError):
        with start_scene_attempt(root, first, {}) as origin:
            if registered_origin:
                with store.locked("original-chat") as tx:
                    tx.add_scene(first)
            raise RuntimeError("第一次失败")
    with store.locked("retry-chat") as tx:
        tx.add_job(retry)
    with pytest.raises(RuntimeError):
        with start_scene_attempt(root, retry, {}, retry_of=first):
            raise RuntimeError("作业在绑定场景前退出")
    store.begin_delete("retry-chat")
    result = store.purge("retry-chat")
    assert result["deleted"] == 1 and result["shared"] == int(registered_origin)
    assert store.purge("retry-chat") == result
    assert not (root / ("job-" + retry)).exists() and (origin / "attempt.json").exists()
    if registered_origin:
        store.begin_delete("original-chat")
        store.purge("original-chat")
        assert not origin.exists()
