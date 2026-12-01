"""Turn explicit character counts and outfit lists into individual sheets."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Sheet:
    name: str
    character: str
    outfit: str


_NUM = r"[零一二两三四五六七八九十百\d]+"
_COUNT = re.compile(
    rf"(?P<count>{_NUM})\s*(?:(?:个|位|名|种)?\s*(?:不同的?|独立的?)?\s*"
    r"(?P<traits>(?:(?:男性|女性|成年|未成年|年轻|年长|中年|老年|儿童|少年|男|女)(?:的)?\s*)*)"
    r"(?P<people>人物|角色|人(?!像|物|设))|套\s*(?:不同的?)?\s*(?P<looks>穿搭|服装|衣服|造型|衣装|装扮|搭配))"
)
_DIGITS = dict(zip("零一二三四五六七八九", range(10)), 两=2)
_FACES = ("长方脸、平直眉", "圆脸、弧形眉", "宽颌方脸、浓眉", "椭圆脸、细长眉", "高颧骨、窄下颌", "心形脸、短眉")
_HAIR = ("侧分短发", "齐耳碎发", "后梳发型", "微卷中长发", "松散低束发")
_CLOTHES = ("棉质衬衫、直筒长裤、系带皮鞋", "针织上衣、阔腿裤、帆布鞋", "短夹克、工装长裤、短靴",
            "亚麻长外套、束腰长裤、平底鞋", "圆领卫衣、运动裤、跑鞋", "立领风衣、窄脚裤、便鞋")
_COLORS = ("靛蓝", "浅灰绿", "焦糖棕", "暗红", "米白", "墨绿", "藏青")


def _number(text):
    if text.isdecimal():
        return int(text)
    total = digit = 0
    for char in text:
        if char in "十百":
            total += (digit or 1) * (10 if char == "十" else 100)
            digit = 0
        else:
            digit = _DIGITS.get(char, 0)
    return total + digit


def requested_layout(message, selected):
    closeups = r"(?:双|[两二2](?:张|个|幅|处)?)\s*(?:细节|局部|面部)?特写"
    pattern = (r"(?P<three>(?:只(?:需要|保留|画|要|做)|仅(?:需|要|画)?)[正面侧背、和与及\s/]+[背面]"
               r"|(?:不要|去掉|取消|别加|不(?:需要|用|要画|加|画))\s*(?:大|面部|细节|局部)?特写)"
               r"|(?P<negated_two>(?:不需要|不要|不用|不加|不画|去掉|取消|别加)\s*" + closeups + r")"
               r"|(?P<two>" + closeups + r")"
               r"|(?P<one>(?:保留|加上?|恢复|要)\s*(?:一张|一个)大?特写)")
    for match in re.finditer(pattern, message):
        if match.lastgroup == "negated_two":
            if selected == "two_closeups":
                selected = "default"
        else:
            selected = {"three": "three_only", "two": "two_closeups", "one": "default"}[match.lastgroup]
    return selected


def _split_items(text, count):
    """Prefer explicit list separators so commas inside a character stay intact."""
    text = text.strip(" ：:，,。；;\n")
    for sep in (r"[；;\n]+", r"、", r"[,，]", r"(?:[、,，]|以及|和|与)"):
        items = [v.strip(" ，,。.") for v in re.split(sep, text) if v.strip(" ，,。.")]
        if len(items) == count:
            return items
    return []


def _target_count(message):
    only_one = re.search(
        r"(?:\A|[。；;\n])\s*(?:请)?(?:只|仅)\s*(?:需要|需|要|画|做|生成|绘制|设计|出|选){0,2}"
        r"\s*(?:[一1]|单)\s*(?:个|位|名|张)", message
    )
    for match in _COUNT.finditer(message):
        if _number(match["count"]) <= 1 or (only_one and match["people"]):
            continue
        before = re.split(r"[，,；;。\n：:]", message[:match.start()])[-1]
        after = message[match.end():].lstrip()
        if re.search(r"不要|避免|并非|而非|不是|不画|不含|禁止|(?:背景|身后|远处|身旁)(?:中|有|里|的|站|出现|\s)*$", before):
            continue
        if re.match(rf"(?:中的?|之中的?|里面的?)\s*(?:任意|任一|其中|第)?\s*(?:{_NUM}|其一)"
                    r"|之[一二三四五六七八九]|的一员", after):
            continue
        # A group in a biography (e.g. 三人乐队的主唱) does not request more sheets.
        if match["people"] == "人" and after and not re.match(
            r"[，,；;。\n：:、！!？?]|分别|每|各|的(?:三视图|设定图)|三视图", after
        ):
            continue
        return match
    return None


def character_sheets(message, outfit, name):
    default_outfit = outfit or "as described above, identical in every view"
    match = _target_count(message)
    if not match:
        return [Sheet(name, message, default_outfit)], False
    count = _number(match["count"])
    if count > 99:
        raise ValueError("单次最多处理 99 张人物设定图，请将更大的批次拆分提交")
    looks = bool(match["looks"])
    # Keep common descriptions and remove only batch instructions and the parsed list.
    before, after = message[:match.start()], message[match.end():]
    after = re.sub(r"(?:每[人套个]|各)(?:物|角色)?(?:分别|单独|各自)?(?:出|画|生成)?[一1]张(?:设定图|图)?", "", after)
    listing = re.search(r"(?:分别(?:为以下|是|为|穿着|穿)?|依次(?:是|为)?|[：:])\s*[：:]?", after)
    labels = []
    if listing or after.lstrip().startswith(("，", ",", "\n", "；", ";", "、")):
        offset = listing.end() if listing else 0
        list_text, _, remainder = after[offset:].partition("。")
        labels = _split_items(list_text, count)
        if labels:
            after = (after[:listing.start()] if listing else "") + remainder
    if looks and not labels and outfit:
        labels = _split_items(outfit, count)
        if labels:
            default_outfit = ""
    common = (before + after).strip(" ：:，,。；;\n")
    common = re.sub(r"^(?:请)?(?:生成|绘制|画出|制作|设计|画|做)\s*[,，：:]?\s*", "", common)
    if traits := (match["traits"] or "").strip().removesuffix("的"):
        common = "。".join(filter(None, (common, f"共同人物特征：{traits}")))
    sheets = []
    for i in range(count):
        label = labels[i] if labels else ""
        short = f"{name}_{'穿搭' if looks else '人物'}{i+1:02d}"
        if looks:
            character = common or "同一名短剧角色，后续各套保持第一张的脸型、年龄、发型与体型"
            clothes = label or f"{_COLORS[i % len(_COLORS)]}为主色，{_CLOTHES[i % len(_CLOTHES)]}"
            if outfit and default_outfit:
                clothes = f"{outfit}。本套造型：{clothes}"
        else:
            character = "。".join(filter(None, [common, label, "未指定的外观细节可采用" +
                                  _FACES[i % len(_FACES)] + "、" + _HAIR[i % len(_HAIR)]]))
            clothes = outfit or f"服装以本角色的身份和已描述的衣着为准。未指定时采用{_COLORS[i % len(_COLORS)]}色系"
        sheets.append(Sheet(short, character, clothes))
    return sheets, looks


def resolve_character_plan(message, outfit, name, selected, edited=None, *, revision=False, layout_message=None):
    layout = requested_layout(message if layout_message is None else layout_message, selected)
    if edited is None:
        if revision:
            return layout, [Sheet(name, message, outfit or "Preserve the previous sheet's wardrobe except for the requested changes.")], False
        sheets, looks = character_sheets(message, outfit, name)
        return layout, sheets, looks

    if not isinstance(edited, dict):
        raise ValueError("人物生成计划格式无效，请重新预览")
    layout, looks, rows = (edited.get(key) for key in ("layout", "looks", "sheets"))
    if layout not in ("default", "three_only", "two_closeups") or type(looks) is not bool:
        raise ValueError("请为人物生成计划选择有效的版式和身份关系")
    if not isinstance(rows, list) or not 1 <= len(rows) <= (1 if revision else 99):
        raise ValueError("人物生成计划的张数无效")
    sheets = []
    for row in rows:
        fields = [row.get(key) for key in ("name", "character", "outfit")] if isinstance(row, dict) else []
        if not fields or not all(isinstance(value, str) for value in fields):
            raise ValueError("生成计划中每张图的描述格式无效")
        item_name, character, clothes = (value.strip() for value in fields)
        if not item_name or not character:
            raise ValueError("请填写生成计划中每张图的短名和人物描述")
        sheets.append(Sheet(item_name, character, clothes or "as described above, identical in every view"))
    return layout, sheets, looks and len(sheets) > 1
