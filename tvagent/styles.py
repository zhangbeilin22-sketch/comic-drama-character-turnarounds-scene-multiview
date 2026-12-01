"""Shared style presets for Web, CLI and prompt generation."""

DEFAULT_STYLE = (
    "high-end realistic digital character portrait with subtle idealization, "
    "lifelike facial anatomy and natural age-appropriate eye size and body proportions, "
    "soft translucent skin with fine pores and delicate tonal variation, "
    "individual fine hair strands, realistic fabric weave, seams and folds, "
    "soft bright neutral studio lighting, gentle shading, faint contact shadows, "
    "crisp photographic detail with restrained digital polish; avoid exaggerated anime eyes, "
    "doll-like faces, plastic or waxy skin and cartoon-like sculpted features"
)

STYLE_PRESETS = {
    'realistic': {"label": '细腻偏写实（当前默认）', "description": '自然五官、皮肤微纹理、真实发丝与衣料。', "prompt": DEFAULT_STYLE},
    'anime': {"label": '日漫二次元', "description": '清晰线稿、赛璐璐分层阴影、平涂色块。', "prompt": 'Japanese 2D anime character design, clean precise line art, crisp cel shading, controlled flat color regions, expressive anime eyes, carefully drawn hair locks and garment folds, age-appropriate anatomy; no photographic skin pores or volumetric 3D rendering'},
    'anime_muted_cel': {
        "label": '低饱和赛璐璐',
        "description": '深色粗外轮廓、纤细内线、低饱和色块与柔和的赛璐璐阴影。',
        "prompt": (
            "2D anime character illustration with bold dark outer contours and fine tapered interior lines, "
            "a muted low-saturation palette with cool gray-violet shadow tones, matte flat base colors and "
            "clean-edged cel shadows with restrained soft transitions. Draw expressive anime eyes with crisp "
            "upper lashes and small highlights, subtle cheek tint where appropriate, hair grouped into broad "
            "graphic locks, and fabric folds defined by sparse fine lines and simple shadow shapes. Preserve "
            "the character's specified age, anatomy, hairstyle, clothing and base colors. Keep the finish flat "
            "and hand-drawn, without photographic texture, glossy 3D lighting or heavy painterly blending"
        ),
    },
    'guofeng': {"label": '国风工笔插画', "description": '细线勾勒、工笔设色、柔和晕染，保留原服装。', "prompt": 'Chinese gongbi-inspired character illustration, delicate controlled contour lines, layered mineral-pigment colors, subtle ink washes and elegant restrained tonal transitions, finely painted hair and fabric, age-appropriate facial structure; flat painted illustration rather than photographic or 3D rendering'},
    'anime_painterly': {"label": '精细二次元厚涂', "description": '通透动漫眼睛、细腻厚涂、轻柔体积与精致材质。', "prompt": 'polished painterly anime fantasy character illustration, delicate anime facial proportions, luminous layered irises, fine tapered linework blended with rich digital painting, softly modeled volumes, intricate individual hair locks, translucent fabric shading and precise material highlights, luminous clean colors; illustrative 2.5D finish rather than photorealism or hard cel shading'},
    'fantasy_3d': {"label": '梦幻半写实 3D', "description": '柔润肌肤、精致理想化五官、细发丝与柔光材质。', "prompt": 'dreamlike semi-realistic 3D fantasy character render, delicately idealized age-appropriate facial anatomy and expressive eyes, luminous softly translucent skin, soft subsurface scattering, silky individual hair strands, physically detailed cloth and subtle glossy material highlights, airy high-key studio lighting and gentle volume shading; refined digital beauty rather than flat anime linework'},
    'animation_3d': {"label": '动画电影 3D', "description": '简洁体块、表现力五官、柔和立体光影。', "prompt": 'stylized 3D animated feature-film character design, appealing expressive facial shapes, simplified sculptural forms, coherent age-appropriate stylized proportions, soft global illumination, tactile materials and controlled hair clumps, readable garment folds; no photorealistic skin pores or 2D line art'},
    'photographic': {"label": '真人摄影写实', "description": '真实人体比例、自然肤质、棚拍摄影感。', "prompt": 'photorealistic studio character photography, anatomically natural face and body, true-to-life age cues, realistic skin pores and subtle imperfections, individual hairs, physically accurate fabric texture, neutral softbox lighting, crisp focus and natural color response; no anime, cartoon or doll-like stylization'},
    'watercolor': {"label": '水彩插画', "description": '轻盈透明叠色、柔软边缘与淡彩笔触。', "prompt": 'hand-painted watercolor character illustration, transparent layered pigment washes, delicate pencil contours, soft edge variation, controlled paper-grain texture within the character, lightly modeled age-appropriate faces and flowing fabric brushwork; keep the surrounding background clean, no 3D rendering or photographic textures'},
    'ink': {"label": '国风水墨', "description": '墨线、浓淡层次、克制淡彩，轮廓清楚。', "prompt": 'Chinese ink-and-wash character illustration, expressive controlled ink contours, varied ink density, restrained pale color washes, readable facial features and garment construction, age-appropriate anatomy, clean silhouettes across all views; no scenery, calligraphy, seals, photographic detail or 3D rendering'},
}

FREE_STYLE_DESCRIPTIONS = {
    "realistic": "细腻的半写实数字绘画，自然光影，细致的材质纹理与色调过渡。",
    "anime": "日漫二次元，清晰线稿、分层赛璐璐阴影与干净色块。",
    "anime_muted_cel": "低饱和赛璐璐，深色粗外轮廓、纤细内线、低饱和色块与柔和阴影。",
    "guofeng": "国风工笔插画，精细线描、层叠矿物颜料与柔和晕染。",
    "anime_painterly": "精细二次元厚涂，细线与丰富笔触交融，色彩通透，材质高光细致。",
    "fantasy_3d": "梦幻半写实 3D，空气感柔光、细腻立体材质与轻盈的体积光。",
    "animation_3d": "动画电影 3D，简洁洗练的体块、柔和间接光和触感鲜明的表面材质。",
    "photographic": "真实摄影质感，自然光色、准确的材质细节与光学成像。",
    "watercolor": "手绘水彩，透明叠色、柔软晕染边缘、可见的纸纹与淡彩笔触。",
    "ink": "国风水墨，富有变化的墨线、浓淡墨色与克制的淡彩。",
}


def free_style_options():
    return [
        {"id": "none", "label": "仅用提示词", "description": "原样提交输入的提示词。"},
        *({"id": key, "label": STYLE_PRESETS[key]["label"].removesuffix("（当前默认）"), "description": description}
          for key, description in FREE_STYLE_DESCRIPTIONS.items()),
        {"id": "custom", "label": "自定义画风", "description": "把填写的画风追加到提示词末尾。"},
    ]


def resolve_free_style(preset, custom):
    if preset == "none":
        return "", ""
    if preset == "custom":
        if not custom.strip():
            raise ValueError("选择自定义画风后，请填写画风描述")
        return custom.strip(), "自定义画风"
    if preset not in FREE_STYLE_DESCRIPTIONS:
        raise ValueError(f"未知画风预设: {preset}")
    return FREE_STYLE_DESCRIPTIONS[preset], STYLE_PRESETS[preset]["label"].removesuffix("（当前默认）")


def style_options():
    return [{"id": key, "label": value["label"], "description": value["description"]}
            for key, value in STYLE_PRESETS.items()] + [
                {"id": "custom", "label": "自定义画风", "description": "填写自己的画风要求，整体替换预设。"}]


def resolve_style(spec):
    custom = str(spec.get("style") or "").strip()
    preset = str(spec.get("style_preset") or "realistic")
    if custom:
        return custom, "自定义画风"
    if preset == "custom":
        raise ValueError("选择自定义画风后，请填写画风描述")
    if preset not in STYLE_PRESETS:
        raise ValueError(f"未知画风预设: {preset}")
    item = STYLE_PRESETS[preset]
    prompt = item["prompt"]
    if preset == "realistic":
        prompt = "Default only when no style is explicitly requested: " + prompt + ". Any explicit style in the character description or requested changes replaces this default entirely."
    prompt += ". Apply only the rendering style; retain the requested identity, age, gender, hairstyle, clothing and colors. Do not add costumes, ornaments or props merely because of the style."
    return prompt, item["label"]
