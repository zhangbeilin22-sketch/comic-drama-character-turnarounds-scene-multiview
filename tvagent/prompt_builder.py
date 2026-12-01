"""Prompt builder for the character three-view skill.

The text follows the local skill at C:/Users/14192/.codex/skills/character-three-views.
It produces a complete, self-contained prompt for every generation request.
"""

from __future__ import annotations

from math import gcd
from typing import Any, Dict, List

from .styles import DEFAULT_STYLE, STYLE_PRESETS, resolve_style

LAYOUT_DEFAULT = """\
Layout: LEFT approximately 42% contains ONE large head-and-shoulders close-up,
the head and hair fill most of this region, face is the visual focus, cropped at the chest,
clear facial details and complete hair silhouette; do not show a waist-up or thigh-up portrait.
RIGHT approximately 58% contains exactly THREE separated full-body views,
ordered direct FRONT, strict 90-degree SIDE PROFILE with nose pointing toward
the left edge of the image, and direct 180-degree BACK facing fully away.
All three full-body figures have identical scale, aligned heads and foot baseline,
complete headwear, hands, clothing silhouette and shoes inside the frame with margins.
Neutral standing pose, arms relaxed slightly away from torso, near-orthographic camera.
No overlap. The back view does not turn its head toward the viewer.
Exactly FOUR depictions of ONE and the SAME character, not four different people."""

LAYOUT_THREE_ONLY = """\
Layout: ONE horizontal sheet containing exactly THREE separated full-body views,
ordered direct FRONT, strict 90-degree SIDE PROFILE with nose pointing toward
the left edge of the image, and direct 180-degree BACK facing fully away.
All three full-body figures have identical scale, aligned heads and foot baseline,
complete headwear, hands, clothing silhouette and shoes inside the frame with margins.
Neutral standing pose, arms relaxed slightly away from torso, near-orthographic camera.
No overlap. The back view does not turn its head toward the viewer.
Exactly THREE depictions of ONE and the SAME character, not three different people.
No close-up portrait on this sheet."""

LAYOUT_TWO_CLOSEUPS = """\
Layout: LEFT approximately 35% contains TWO separate stacked close-up portraits
(face and upper body), clear facial details and complete hair silhouette.
RIGHT approximately 65% contains exactly THREE separated full-body views,
ordered direct FRONT, strict 90-degree SIDE PROFILE with nose pointing toward
the left edge of the image, and direct 180-degree BACK facing fully away.
All three full-body figures have identical scale, aligned heads and foot baseline,
complete headwear, hands, clothing silhouette and shoes inside the frame with margins.
Neutral standing pose, arms relaxed slightly away from torso, near-orthographic camera.
No overlap. The back view does not turn its head toward the viewer.
Exactly FIVE depictions of ONE and the SAME character, not five different people."""

LAYOUTS = {
    "default": LAYOUT_DEFAULT,
    "three_only": LAYOUT_THREE_ONLY,
    "two_closeups": LAYOUT_TWO_CLOSEUPS,
}


def _join_char(character: Any) -> str:
    if isinstance(character, str):
        return character.strip()
    if isinstance(character, dict):
        parts = []
        for key, value in character.items():
            if value in (None, "", [], {}):
                continue
            parts.append(f"{key}: {value}" if isinstance(value, str) else f"{key}: {value}")
        return "; ".join(parts)
    return str(character or "").strip()


def build_prompt(spec: Dict[str, Any], reference_syntax: str = "plain") -> str:
    """Build a full English prompt from a structured character spec.

    reference_syntax:
      - "plain": use the skill's wording (Input image 1 ...)
      - "comfyui": add <image1>/<image2> slot markers for Qwen Image 2.1
      - "minimax_h3": use <Picture 1>/<Picture 2> for MiniMax H3 Image
    """
    layout = spec.get("layout", "default")
    if layout not in LAYOUTS:
        raise ValueError(f"unknown layout: {layout}; choose from {', '.join(LAYOUTS)}")

    background = str(spec.get("background", "white")).lower()
    width, height = spec.get("width", 1672), spec.get("height", 941)
    orientation = "horizontal" if width > height else "vertical" if width < height else "square"
    divisor = gcd(width, height)
    ratio = "16:9" if (width, height) == (1672, 941) else f"{width // divisor}:{height // divisor}"
    fill = "pure solid white opaque background" if background == "white" else "truly transparent background"
    background_line = f"Canvas: {orientation} {ratio}, {fill}."
    layout_text = LAYOUTS[layout].replace("ONE horizontal sheet", f"ONE {orientation} sheet")

    style, _ = resolve_style(spec)
    character = _join_char(spec.get("character"))
    outfit = _join_char(spec.get("outfit"))
    if not character:
        raise ValueError("spec.character is required (a description string or a structured object)")
    if not outfit:
        raise ValueError("spec.outfit is required (a description string or a structured object)")

    refs: List[str] = list(spec.get("reference_images") or [])
    if reference_syntax == "minimax_h3" and spec.get("revision") and refs:
        lines = [
            f"Edit the character sheet in <Picture 1>. Requested changes: {spec.get('changes') or ''}",
            "Apply the edit in every view where it is visible, unless the request names a specific view. "
            "Keep the same person and preserve the visible details outside the edit, including earlier edits.",
        ]
        for number in range(2, len(refs) + 1):
            lines.append(f"<Picture {number}> supplies reference details for the requested edit.")
        if spec.get("extra"):
            lines.append(str(spec["extra"]).strip())
        lines.extend([
            background_line, layout_text, f"Style: {style}",
            "Use the earlier character and outfit descriptions only where they still match the base image "
            "and agree with the requested changes:",
            f"Character: {character}", f"Outfit: {outfit}",
            "Deliver one finished character sheet with clean margins and no labels or watermark.",
        ])
        if spec.get("consistency"):
            lines.append(f"Consistency outside the requested edit: {spec['consistency']}")
        return "\n".join(lines)

    consistency = str(
        spec.get(
            "consistency",
            "preserve the same face, apparent age, body proportions, hair, "
            "outfit construction, colors and accessories across all views. Show their physically "
            "correct visibility as the body turns; do not mirror asymmetric accessories.",
        )
    ).strip()
    if not spec.get("revision") and ("短发" in character or "短碎发" in character) and not any(
        hairstyle in character for hairstyle in ("发髻", "马尾", "发辫", "束发", "扎发")
    ):
        consistency += " Keep the short haircut at the nape in profile and back views, with no bun, ponytail or braid."

    if reference_syntax == "compact":
        if not str(spec.get("style") or "").strip():
            style = STYLE_PRESETS[str(spec.get("style_preset") or "realistic")]["prompt"]
        layout_text = {
            "default": "4 depictions: left 42% one large head-and-shoulders close-up cropped at chest; right 58% three full bodies",
            "three_only": "3 full bodies only, no close-up",
            "two_closeups": "5 depictions: left 35% two stacked close-ups; right 65% three full bodies",
        }[layout]
        lines = [background_line, layout_text + ": front, strict 90° side (nose left), 180° back (no head turn).",
                 "Equal scale, aligned heads and feet, clear margins. Neutral orthographic pose, arms apart. "
                 "Show complete hair, hands, clothing and shoes. No overlap, text, borders, watermarks or props.",
                 f"Character: {character}", f"Outfit: {outfit}", f"Style: {style}", f"Consistency: {consistency}"]
        if spec.get("reference_images"):
            lines.append("Image 1: use style/layout only." if spec.get("style_reference_only")
                         else "Image 1: preserve facial identity, age, hair and proportions.")
        lines.extend(str(spec[k]) for k in ("changes", "extra") if spec.get(k))
        return "\n".join(lines)

    intro = "Use case: character reference.\nGenerate ONE finished character reference sheet for a short drama."
    slot = {"comfyui": "<image{}>", "minimax_h3": "<Picture {}>"}.get(reference_syntax, "Input image {}")
    references = []
    for i in range(1, len(refs) + 1):
        if i == 1 and not spec.get("style_reference_only"):
            note = "is the identity reference. Preserve its facial structure, apparent age, hair and body proportions."
        elif spec.get("revision"):
            note = "supplies details for the requested edit (such as clothing or accessories). Keep the identity from image 1."
        else:
            note = "is layout/style reference only; do not copy its person's identity."
        references.append(f"{slot.format(i)} {note}")
    if spec.get("changes"):
        references.append("Requested changes: " + str(spec["changes"]))

    appearance = [f"Character: {character}", f"Outfit: {outfit}"]
    sheet = [background_line, f"Style: {style}", "", layout_text]
    if reference_syntax == "minimax_h3" and refs:
        if spec.get("style_reference_only"):
            intro = "Create one character sheet for the new person described below, with their own face and wardrobe."
        else:
            intro = ("Transform the identity reference into one character sheet. Recompose the subject in the "
                     "requested views, inferring unseen angles. Keep their clothing unless a new outfit is specified.")
        lines = [intro, *references, *appearance, *sheet, f"Consistency: {consistency}"]
    else:
        base = "\n".join([intro, *sheet, "", *appearance, f"Consistency: {consistency}"])
        lines = [*(line.strip() for line in base.splitlines()), *references]
    prompt = "\n".join(lines)

    extra = str(spec.get("extra") or "").strip()
    if extra:
        prompt += "\n" + extra

    prompt += (
        "\nNo text, labels, logos, watermarks, borders, scenery, unrequested props, "
        "extra people, duplicate angles, cropped full-body heads or feet, or malformed limbs."
    )
    return prompt


def short_name_from_spec(spec: Dict[str, Any]) -> str:
    for key in ("short_name", "name", "subject"):
        value = spec.get(key)
        if value:
            return str(value).strip()
    character = spec.get("character")
    if isinstance(character, dict):
        for key in ("identity", "name", "role"):
            if character.get(key):
                return str(character[key]).strip()
    return "角色"
