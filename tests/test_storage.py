import io
import json
import multiprocessing
import time
from pathlib import Path

import pytest
from PIL import Image

from tvagent.storage import atomic_json, file_lock, resolve_references, save_attachment
from tvagent.utils import AgentError, versioned_path


def _write_shared_outputs(directory, field, gate):
    directory = Path(directory)
    gate.wait(10)
    config = directory / "web.json"
    with file_lock(config):
        current = json.loads(config.read_text()) if config.exists() else {}
        time.sleep(0.05)
        atomic_json(config, {**current, field: 1})
    log = directory / "生成提示词.txt"
    with file_lock(log):
        image = versioned_path(directory / "同一人物.png")
        time.sleep(0.05)
        image.write_text(field)
        with log.open("a", encoding="utf-8") as f:
            f.write(image.name + "\n")


def test_multiple_processes_keep_config_updates_and_same_name_outputs(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    gate = ctx.Barrier(2)
    children = [ctx.Process(target=_write_shared_outputs, args=(tmp_path, field, gate))
                for field in ("steps", "width")]
    try:
        for child in children:
            child.start()
        for child in children:
            child.join(15)
            assert child.exitcode == 0
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
            if child.pid is not None:
                child.join()
                child.close()
    assert json.loads((tmp_path / "web.json").read_text()) == {"steps": 1, "width": 1}
    names = (tmp_path / "生成提示词.txt").read_text(encoding="utf-8").splitlines()
    assert set(names) == {"同一人物.png", "同一人物_v2.png"}
    assert {(tmp_path / name).read_text() for name in names} == {"steps", "width"}


def test_attachment_ids_old_paths_and_output_selection(tmp_path):
    uploads = tmp_path / "uploads"
    outputs = tmp_path / "output"
    data = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(data, "PNG")
    saved = save_attachment(uploads, "选图.jpg", data.getvalue())
    assert saved["id"].endswith(".png")
    for value in (saved["id"], saved["url"], saved["path"]):
        assert resolve_references([value], uploads, outputs) == [saved["path"]]
    previous = outputs / "imagegen" / "上一张.png"
    previous.parent.mkdir(parents=True)
    previous.write_bytes(data.getvalue())
    assert resolve_references(["/output/imagegen/上一张.png"], uploads, outputs) == [str(previous)]
    outside = tmp_path / "未上传的图.png"
    outside.write_bytes(data.getvalue())
    with pytest.raises(AgentError, match="工作室"):
        resolve_references([str(outside)], uploads, outputs)
    with pytest.raises(AgentError, match="解码"):
        save_attachment(uploads, "损坏图片.png", b"unreadable image")
