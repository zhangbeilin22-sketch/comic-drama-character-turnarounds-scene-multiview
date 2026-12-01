"""Scene-conditioned camera prompts and deterministic contact sheets."""
import io
import json
import re
import shutil
import zipfile
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote

from PIL import Image, ImageOps, PngImagePlugin

from .storage import atomic_destination, atomic_json, file_lock
from .utils import AgentError

SCENE_STYLES = {
    "realistic": ("细腻写实", "真实材质微纹理、自然光照、细腻的空间层次"),
    "cinema": ("电影摄影", "电影感布光、克制的色彩分级、自然镜头透视"),
    "concept": ("游戏概念厚涂", "概念设定厚涂、清晰的大色块与有层次的环境笔触"),
    "anime": ("日系动画背景", "手绘动画美术背景、干净轮廓、柔和分层设色"),
    "ink": ("国风水墨", "墨色浓淡、留白与淡彩表现空间远近"),
    "watercolor": ("建筑水彩", "准确的建筑透视、铅笔轮廓与透明水彩叠色"),
    "animation": ("动画电影 3D", "风格化立体造型、柔和间接光与质感鲜明的材质"),
}
CAMERAS = (
    "全景主图，选择一个能同时展示三个固定地标的位置，交代空间的入口、纵深和布局",
    "相机走到主图最左侧地标旁，向右旋转约 70 度，横穿场景看向右侧边界，让原左侧地标成为近景",
    "相机走到主图最右侧地标旁，向左旋转约 70 度，横穿场景看向另一端，反转近远物件关系",
    "鸟瞰镜头：从场地上方近乎垂直向下拍摄，以地面和物体顶面为主体",
    "反打镜头：相机位于场地另一端，水平旋转 180 度。展现原镜头背后的环境，主图正前方的墙面或地标此刻在镜头背后",
    "沿左侧边界向前移动，朝中心横向观察",
    "沿右侧边界向前移动，朝中心横向观察",
    "向中心地标靠近，拍中景并保留后方地标",
    "降低到近地面，轻微仰视中心地标",
    "从侧后方较高处斜俯，交代前中后景遮挡",
)
H3_CAMERA_MOVES = (
    "Move next to the landmark at the left foreground and aim diagonally toward the far right of the scene. "
    "Keep the left landmark in extreme foreground and place the opposite landmarks in depth.",
    "Move next to the landmark at the right foreground and aim diagonally toward the far left of the scene. "
    "Keep the right landmark in extreme foreground and place the opposite landmarks in depth.",
    "Place the camera high overhead and tilt down almost vertically. Show the spatial layout and the top surfaces "
    "of the scene's landmarks. The surface beneath them occupies most of the frame.",
    "Turnaround shot. Move to the far end of the scene, then turn 180 degrees to face the opposite end. "
    "The distant landmark in the reference is now behind the camera. Show the surroundings that were behind "
    "the original photographer. The original left and right landmarks exchange screen positions.",
    "Move halfway along the left edge of the scene and aim laterally across its center.",
    "Move halfway along the right edge of the scene and aim laterally across its center.",
    "Move close to the main landmark for a medium-distance composition. Keep the background landmarks visible beyond it.",
    "Place the camera low beside the nearest landmark and tilt up slightly. Show objects rising above the lens.",
    "Raise the camera high in a rear corner and aim diagonally downward. Show the near, middle and far areas overlapping in depth.",
)


def scene_style_options():
    return [dict(id=k, label=v[0], description=v[1]) for k, v in SCENE_STYLES.items()] + [
        dict(id="custom", label="自定义画风", description="填写场景的绘制或摄影风格。")]


def scene_prompts(message, detail, preset, custom, count, refs, revision, reference_syntax):
    if count not in (4, 9):
        raise ValueError("请选择四宫格或九宫格")
    if preset == "custom" and custom.strip():
        label, style = "自定义画风", custom.strip()
    elif preset in SCENE_STYLES:
        label, style = SCENE_STYLES[preset]
    else:
        raise ValueError("请填写有效的场景画风")
    if reference_syntax == "minimax_h3":
        single_view = f"画风：{style}。输出一张独立的场景画面，画面连续且无分格、标题和水印。"
        if revision:
            master = (
                f"修改 <Picture 1> 中的场景主图。此次修改要求：{message}。"
                "保留其余可见地标、空间位置与比例。沿用原主图的观察位置，除非此次明确要求更换机位。"
            )
        else:
            master = f"绘制这个地点的全景主图。场景要求：{message}。"
            if refs:
                master += "以 <Picture 1> 定义地点，复现可见的空间结构、物件的数量和相对位置，落实文字中明确要求的变化。"
            master += "选择能辨认现有地标的机位，交代它们的近远、朝向与遮挡关系。"
        for i in range(2, len(refs) + 1):
            master += f"<Picture {i}> 补充此次要求所涉及的可见细节。"
        if detail:
            master += f"场景补充（与此次修改冲突时以修改为准）：{detail}。" if revision else f"场景补充：{detail}。"
        master += single_view

        setting = ("This master already contains the requested scene edits. Carry them into each new view "
                   "where visible. " if revision else f"场景：{message}。")
        if detail and not revision:
            setting += f"场景补充：{detail}。"
        views = [
            f"Rephotograph the location in <Picture 1> from this new camera position: {move} "
            "Move the camera through the scene. Change sightlines, parallax, visible surfaces and occlusions. "
            "Keep landmarks and light sources in their world positions. Match the master's materials, colors, "
            "weather and time of day. Extend unseen areas continuously. "
            + setting + single_view for move in H3_CAMERA_MOVES[:count]
        ]
        return label, [master, *views]

    first = {"comfyui": "<image1>", "minimax_h3_legacy": "<Picture 1>"}.get(reference_syntax, "第一张输入图")
    source = ""
    if refs:
        source = f"以{first}为场景依据，保留可见地标和布局。其他参考图补充同一地点的可见细节。"
    if revision:
        source += "从上一版设定图中提取场景，按修改要求重新绘制单幅主图。"
    description = "；".join(part for part in (message, detail) if part)
    base = f"场景：{description}。画风：{style}。单一连续画面，无拼贴、标题或水印。"
    match = f"以{first}中的主图为唯一空间基准，仅移动相机。固定物件数目、世界方位、材质、天气、光源和色温。根据机位改变透视与遮挡，合理延伸原图未显示的空间。"
    if reference_syntax == "minimax_h3_legacy":
        # In-progress jobs have an exact copy of these prompts in their checkpoint manifest.
        master = "机位：" + CAMERAS[0] + "。重建这一机位实际可见的视野。" + source + base
        views = [
            "Photograph the same physical location shown in <Picture 1> from a distinctly new camera position. "
            f"{move} Keep the camera upright. Change perspective and occlusion while preserving the "
            "layout, materials, landmark colors, light direction and time of day. "
            + base for move in H3_CAMERA_MOVES[:count]
        ]
        return label, [master, *views]
    return label, ["机位：" + camera + "。重建这一机位实际可见的视野。" + (source if i == 0 else match) + base
                   for i, camera in enumerate(CAMERAS[:count + 1])]


def _job_dir(cache_root, job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", job_id):
        raise AgentError("场景任务编号无效。")
    return Path(cache_root) / ("job-" + job_id)


def _read_record(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError) as exc:
        raise AgentError("找不到可读取的场景断点，请新建场景任务。") from exc


def _original_dir(cache_root, attempt_id):
    attempt = _job_dir(cache_root, attempt_id)
    origin = _read_record(attempt / "attempt.json")["origin"]
    return _job_dir(cache_root, origin), origin


def load_scene_request(cache_root, attempt_id, *, output_root=None):
    folder, _ = _original_dir(cache_root, attempt_id)
    if output_root is not None and load_completed_scene(cache_root, attempt_id, output_root=output_root):
        raise AgentError("该场景任务已经完成。")
    if _read_record(folder / "state.json").get("status") == "completed":
        raise AgentError("该场景任务已经完成。")
    return _read_record(folder / "request.json")


def load_completed_scene(cache_root, attempt_id, *, output_root=None):
    """Find a committed result after service restart, including through any retry ID."""
    try:
        folder, _ = _original_dir(cache_root, attempt_id)
        result = _read_record(folder / "result.json")
        if not isinstance(result, dict):
            return None
        state = _read_record(folder / "state.json")
        if isinstance(state, dict) and state.get("status") == "completed":
            return result
        if output_root is None:
            return None
        with file_lock(folder / "state.json", wait=False):
            state = _read_record(folder / "state.json")
            result = _read_record(folder / "result.json")
            if not isinstance(state, dict) or not isinstance(result, dict):
                return None
            if state.get("status") != "completed":
                with Image.open(scene_output_path(result, output_root)) as image:
                    if image.format != "PNG" or image.size != (result.get("width"), result.get("height")):
                        return None
                    image.load()
                _finish_scene_attempt(folder, state)
            return result
    except (AgentError, OSError, TypeError, KeyError, RecursionError):
        return None


def _finish_scene_attempt(folder, state):
    atomic_json(folder / "state.json", {**state, "status": "completed"})
    cleanup = [f"frame-{i:02d}.png" for i in range(10)]
    if not (folder / "originals").is_dir():
        cleanup.extend(("plan.json", "request.json"))
    for name in cleanup:
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError:
            pass


def scene_output_path(result, output_root):
    url = result.get("imageUrl", "")
    if not isinstance(url, str) or not url.startswith("/output/imagegen/"):
        raise AgentError("找不到场景设定图")
    root = (Path(output_root) / "imagegen").resolve()
    path = (root / unquote(url.removeprefix("/output/imagegen/"))).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".png" or not path.is_file():
        raise AgentError("找不到场景设定图")
    return path


def scene_frame_path(folder, index):
    return folder / "originals" / f"{index:02d}.png"


def load_scene_originals(cache_root, attempt_id, chat_id):
    folder, _ = _original_dir(cache_root, attempt_id)
    result = load_completed_scene(cache_root, attempt_id)
    if not result or not result.get("sceneFrames"):
        raise AgentError("这个场景尚未保存独立机位")
    request = _read_record(folder / "request.json")
    if request.get("chatId") != chat_id:
        raise AgentError("找不到这个聊天的场景")
    return folder, request, result


def load_scene_rerender(cache_root, attempt_id, chat_id, frame_index):
    folder, request, result = load_scene_originals(cache_root, attempt_id, chat_id)
    count = len(result["sceneFrames"])
    if type(frame_index) is not int or not 1 <= frame_index < count:
        raise AgentError("请选择一个可重做的场景机位")
    for index in range(count):
        if index != frame_index and not scene_frame_path(folder, index).is_file():
            raise AgentError("场景原图缺失，请重新生成场景设定图")
    return request


def copy_scene_frames(source, target, count, frame_index):
    for index in range(count):
        if index == frame_index:
            continue
        destination = target / f"frame-{index:02d}.png"
        if _read_frame(destination) is None:
            original = scene_frame_path(source, index)
            if _read_frame(original) is None:
                raise AgentError("场景原图缺失或损坏，请重新生成场景设定图")
            with atomic_destination(destination) as staged:
                shutil.copyfile(original, staged)


def archive_scene_frames(folder, frames, prompts, job_id, chat_id):
    images = []
    for index, metadata in enumerate(frames):
        with atomic_destination(scene_frame_path(folder, index)) as staged:
            shutil.copyfile(folder / f"frame-{index:02d}.png", staged)
        query = f"id={job_id}&index={index}" + (f"&chatId={chat_id}" if chat_id else "")
        images.append({"index": index, "imageUrl": "/api/scene-frame?" + query,
                       "prompt": metadata.get("effective_prompt") or prompts[index], "seed": metadata["seed"],
                       "width": metadata["size"][0], "height": metadata["size"][1]})
    return images


def write_scene_zip(output, folder, result, output_root):
    with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(scene_output_path(result, output_root), "场景设定图.png")
        prompt_records = []
        for frame in result["sceneFrames"]:
            index = frame["index"]
            label = "主图" if index == 0 else f"机位{index:02d}"
            archive.write(scene_frame_path(folder, index), f"原图/{label}.png")
            seed = f" · seed {frame['seed']}" if frame["seed"] is not None else ""
            prompt_records.append(f"{label} · {frame['width']}×{frame['height']}{seed}\n{frame['prompt']}")
        archive.writestr("实际提示词.txt", "\n\n".join(prompt_records) + "\n")


@contextmanager
def start_scene_attempt(cache_root, job_id, effective_body, *, retry_of=None):
    """Grant one writer access to an original scene and its committed camera frames."""
    attempt = _job_dir(cache_root, job_id)
    folder, origin = _original_dir(cache_root, retry_of) if retry_of else (attempt, job_id)
    try:
        attempt.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise AgentError("该编号的场景任务已存在。") from exc
    atomic_json(attempt / "attempt.json", {"origin": origin})
    with file_lock(folder / "state.json", wait=False):
        if retry_of:
            if _read_record(folder / "state.json").get("status") == "completed":
                raise AgentError("该场景任务已经完成。")
        else:
            atomic_json(folder / "request.json", effective_body)
        state = {"attempt": job_id, "status": "running"}
        atomic_json(folder / "state.json", state)
        try:
            yield folder
        except BaseException:
            atomic_json(folder / "state.json", {**state, "status": "failed"})
            raise
        else:
            _finish_scene_attempt(folder, state)


def _read_frame(path):
    try:
        with Image.open(path) as source:
            metadata = json.loads(source.info["scene_frame"])
            if (not isinstance(metadata, dict) or metadata.get("size") != list(source.size) or
                    "seed" not in metadata or not isinstance(metadata.get("effective_prompt", ""), str)):
                return None
            return source.convert("RGB"), metadata
    except (OSError, ValueError, KeyError, SyntaxError, Image.DecompressionBombError):
        return None


def _scene_frame(path, render, prompt, inputs, index, cached=None):
    if cached is None:
        cached = _read_frame(path)
    if cached is not None:
        return cached
    raw, metadata = render(prompt, inputs, index)
    with Image.open(io.BytesIO(raw)) as source:
        frame = source.convert("RGB")
    info = {"size": list(frame.size), "seed": metadata.get("seed")}
    if metadata.get("effective_prompt"):
        info["effective_prompt"] = metadata["effective_prompt"]
    pnginfo = PngImagePlugin.PngInfo()
    pnginfo.add_itxt("scene_frame", json.dumps(info, ensure_ascii=False))
    with atomic_destination(path) as staged:
        frame.save(staged, format="PNG", pnginfo=pnginfo)
    return frame, info


def _master_box(width, height):
    return 0, 0, width // 2 - 1, height


def generate_sheet(prompts, refs, width, height, render, *, checkpoint_dir=None, revision_sheet=False):
    """Each novel view sees the original master, never a previous prediction."""
    side = 2 if len(prompts) == 5 else 3
    split = width // 2
    sheet = Image.new("RGB", (width, height), "white")
    frames = []
    workspace = nullcontext(checkpoint_dir) if checkpoint_dir is not None else TemporaryDirectory(prefix="beibei-scene-")
    with workspace as folder:
        folder = Path(folder)
        plan = {"prompts": prompts, "width": width, "height": height, "references": list(map(str, refs))}
        if revision_sheet:
            plan["revision_source"] = "master_panel"
        manifest = folder / "plan.json"
        if manifest.exists():
            if _read_record(manifest) != plan:
                raise AgentError("场景参数或提示词已改变，请新建任务以免混用旧机位。")
        else:
            atomic_json(manifest, plan)
        master = folder / "frame-00.png"
        cached_master = _read_frame(master)
        if cached_master is None:
            # Existing camera frames describe the old master.
            for index in range(1, len(prompts)):
                (folder / f"frame-{index:02d}.png").unlink(missing_ok=True)
        # A saved revision source is the finished contact sheet. Feed its master
        # panel to the editor so the grid and camera thumbnails never enter the image prompt.
        if revision_sheet and cached_master is None:
            with TemporaryDirectory(prefix="beibei-master-", dir=folder) as staging:
                base = Path(staging) / "previous-master.png"
                with Image.open(refs[0]) as previous:
                    previous.crop(_master_box(*previous.size)).save(base, format="PNG")
                first_frame = _scene_frame(master, render, prompts[0], [str(base), *refs[1:]], 0)
        else:
            first_frame = _scene_frame(master, render, prompts[0], refs, 0, cached_master)
        for i, prompt in enumerate(prompts):
            frame, metadata = first_frame if i == 0 else _scene_frame(
                folder / f"frame-{i:02d}.png", render, prompt, [str(master)], i)
            frames.append(metadata)
            if i == 0:
                box = _master_box(width, height)
            else:
                row, col = divmod(i - 1, side)
                box = (split + col * (width - split) // side + 1, row * height // side,
                       split + (col + 1) * (width - split) // side, (row + 1) * height // side)
            tile = ImageOps.fit(frame, (box[2] - box[0], box[3] - box[1]), method=Image.Resampling.LANCZOS)
            sheet.paste(tile, box[:2])
    encoded = io.BytesIO()
    sheet.save(encoded, format="PNG")
    effective = "\n\n".join(
        ("主图" if i == 0 else f"机位 {i}") + "\n" + (frame.get("effective_prompt") or prompts[i])
        for i, frame in enumerate(frames)
    )
    return encoded.getvalue(), {"frames": frames, "seed": frames[0]["seed"], "effective_prompt": effective}
