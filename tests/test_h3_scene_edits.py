import io

import pytest
from PIL import Image

from tvagent.scenes import generate_sheet, scene_prompts


def test_scene_edit_prompts_distinguish_establishing_view_and_revised_location():
    def prompts(refs, revision):
        return scene_prompts("把墙漆成蓝色", "窗户在东侧", "custom", "水彩", 9,
                             refs, revision, "minimax_h3")[1]

    assert "<Picture" not in prompts([], "")[0]
    uploaded, *_ = prompts(["地点.png"], "")
    assert "<Picture 1> 定义地点" in uploaded and "<Picture 2>" not in uploaded
    edited, *cameras = prompts(["上一版.png", "墙漆样例.png"], "job")
    assert "把墙漆成蓝色" in edited.split("其余可见地标")[0]
    assert "<Picture 2>" in edited and "窗户在东侧" in edited
    assert len(set(cameras)) == 9
    assert "overhead" in cameras[2] and "turn 180 degrees" in cameras[3]
    for prompt in cameras:
        assert "<Picture 1>" in prompt and "<Picture 2>" not in prompt
        assert "already contains the requested scene edits" in prompt
        assert "把墙漆成蓝色" not in prompt
        assert "水彩" in prompt


def test_scene_revision_edits_just_the_master_and_reuses_new_master_on_retry(tmp_path):
    # Use an odd-width old sheet and a different new canvas. The separator is
    # two pixels wide and neither it nor the right-hand views belong in the edit.
    sheet = tmp_path / "old.png"
    source = Image.new("RGB", (193, 109), "blue")
    source.paste("red", (0, 0, 95, 109))
    source.paste("white", (95, 0, 97, 109))
    source.save(sheet)
    reference = tmp_path / "墙漆样例.png"
    Image.new("RGB", (30, 35), "yellow").save(reference)
    refs = [str(sheet), str(reference)]
    prompts = [f"camera {i}" for i in range(5)]
    checkpoint = tmp_path / "cache"
    checkpoint.mkdir()
    rendered = []
    revised = io.BytesIO()
    Image.new("RGB", (100, 80), "green").save(revised, "PNG")

    def render(prompt, inputs, i):
        rendered.append(i)
        if i == 0:
            with Image.open(inputs[0]) as master:
                assert master.size == (95, 109)
                assert master.getcolors() == [(95 * 109, (255, 0, 0))]
            assert inputs[1:] == refs[1:]
        else:
            assert inputs == [str(checkpoint / "frame-00.png")]
            with Image.open(inputs[0]) as master:
                assert master.size == (100, 80) and master.getpixel((0, 0)) == (0, 128, 0)
        if rendered == [0, 1]:
            raise RuntimeError("interrupted")
        metadata = {"seed": 100 + i}
        if i in (0, 2):
            metadata["effective_prompt"] = f"expanded {i}"
        return revised.getvalue(), metadata

    def run():
        return generate_sheet(prompts, refs, 240, 150, render, checkpoint_dir=checkpoint, revision_sheet=True)

    with pytest.raises(RuntimeError, match="interrupted"):
        run()
    assert not list(checkpoint.rglob("previous-master.png"))
    plan = (checkpoint / "plan.json").read_text(encoding="utf-8")
    assert "previous-master.png" not in plan
    encoded, metadata = run()
    assert rendered == [0, 1, 1, 2, 3, 4]
    assert metadata["effective_prompt"] == ("主图\nexpanded 0\n\n机位 1\ncamera 1\n\n机位 2\nexpanded 2"
                                           "\n\n机位 3\ncamera 3\n\n机位 4\ncamera 4")
    with Image.open(io.BytesIO(encoded)) as result:
        assert result.size == (240, 150)
