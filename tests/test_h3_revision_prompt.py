import pytest

from tvagent.prompt_builder import build_prompt


@pytest.mark.parametrize(("layout", "view_count"), [
    ("default", "Exactly FOUR"),
    ("three_only", "Exactly THREE"),
    ("two_closeups", "Exactly FIVE"),
])
def test_h3_character_revision_prioritizes_the_requested_change(layout, view_count):
    spec = {
        "character": "餐厅女服务员", "outfit": "白色 T 恤和牛仔裤",
        "revision": True, "changes": "换成红色制服裙", "layout": layout,
        "reference_images": ["上张成品.png", "制服剪裁.png", "配饰.png"],
        "style": "水彩淡彩", "extra": "胸牌别在左胸",
    }
    prompt = build_prompt(spec, "minimax_h3")
    assert "<Picture 1>" in prompt.splitlines()[0]
    assert spec["changes"] in prompt.splitlines()[0]
    assert "every view where it is visible" in prompt
    assert prompt.index("<Picture 2>") < prompt.index("<Picture 3>")
    assert "<Picture 4>" not in prompt
    assert view_count in prompt
    for field in ("character", "outfit", "style", "extra"):
        assert spec[field] in prompt
    assert prompt.index("only where they still match the base image") < prompt.index(spec["outfit"])


def test_h3_single_image_revision_names_only_the_base_image():
    spec = {"character": "女服务员", "outfit": "制服", "revision": True,
            "changes": "只调整侧面姿势", "reference_images": ["上张成品.png"]}
    prompt = build_prompt(spec, "minimax_h3")
    assert "<Picture 1>" in prompt and "<Picture 2>" not in prompt
    assert "specific view" in prompt


def test_h3_first_upload_recomposes_identity_photo_into_requested_views():
    prompt = build_prompt({"character": "按上传照片中的人物生成三视图", "outfit": "参考照片中的衣装",
                           "reference_images": ["证件照.png"]}, "minimax_h3")
    assert "Recompose the subject" in prompt.splitlines()[0]
    assert "<Picture 1> is the identity reference" in prompt
    assert "<Picture 2>" not in prompt
    assert "Exactly FOUR depictions" in prompt
    assert "Requested changes:" not in prompt


def test_h3_outfit_uses_identity_and_separate_style_reference():
    prompt = build_prompt({"character": "同一名教师", "outfit": "蓝衬衫",
                           "reference_images": ["人物照片.png", "画风样例.png"],
                           "changes": "Apply the outfit specified for this sheet."}, "minimax_h3")
    assert "<Picture 1> is the identity reference" in prompt
    assert "<Picture 2> is layout/style reference only" in prompt
    assert prompt.index("Apply the outfit") < prompt.index("Layout:")
    assert prompt.index("Outfit: 蓝衬衫") < prompt.index("Layout:")


def test_h3_style_only_reference_creates_a_different_person():
    prompt = build_prompt({"character": "第二位演员", "outfit": "灰色针织衫",
                           "reference_images": ["画风样例.png"], "style_reference_only": True}, "minimax_h3")
    assert "new person" in prompt.splitlines()[0]
    assert "<Picture 1> is layout/style reference only" in prompt
    assert "identity reference" not in prompt
