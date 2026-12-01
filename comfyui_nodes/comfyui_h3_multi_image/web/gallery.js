import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const LIMIT = 50;
const imageExtension = /\.(png|jpe?g|webp|bmp|gif|tiff?|avif)$/i;
const styles = document.createElement("style");
styles.textContent = `
.h3-images { box-sizing:border-box; width:100%; height:100%; min-height:0; display:flex; flex-direction:column; gap:7px; padding:8px; border-radius:8px; border:1px solid var(--border-color,#555); background:var(--comfy-input-bg,#252525); color:var(--input-text,#eee); font:13px/1.4 system-ui,sans-serif }
.h3-images.h3-over { outline:2px solid #63c8b7; outline-offset:-2px }
.h3-images header,.h3-images footer { display:flex; align-items:center; gap:6px }
.h3-images header { justify-content:space-between }
.h3-images button { color:inherit; font:inherit; background:var(--comfy-menu-bg,#393939); border:1px solid var(--border-color,#666); border-radius:4px; padding:3px 8px; cursor:pointer }
.h3-images button:hover:enabled { border-color:#71baad }
.h3-images button:disabled { opacity:.35; cursor:default }
.h3-images .h3-error { color:#ffb5a3; overflow-wrap:anywhere; max-height:54px; overflow:auto }
.h3-images .h3-list { flex:1; min-height:0; overflow:auto; overscroll-behavior:contain; display:grid; grid-template-columns:repeat(auto-fill,minmax(126px,1fr)); align-content:start; gap:7px }
.h3-images .h3-tile { min-width:0; border:1px solid var(--border-color,#555); border-radius:5px; padding:4px }
.h3-images .h3-tile img { display:block; width:100%; height:80px; object-fit:contain; background:#181818; border-radius:2px }
.h3-images .h3-name { display:block; white-space:nowrap; text-overflow:ellipsis; overflow:hidden; font-size:11px; padding:3px 0 }
.h3-images .h3-label { flex:1; white-space:nowrap; font-size:11px }
.h3-images footer { gap:2px }
.h3-images footer button { font-size:12px; padding:1px 4px }
.h3-images .h3-help { color:var(--descrip-text,#bbb); font-size:12px }
`;
document.head.append(styles);

function element(tag, text, className) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (className) el.className = className;
    return el;
}

function button(text, label, action) {
    const el = element("button", text);
    el.type = "button";
    el.title = label;
    el.setAttribute("aria-label", label);
    el.addEventListener("click", action);
    return el;
}

function previewUrl(path) {
    const parts = path.replaceAll("\\", "/").split("/");
    const filename = parts.pop();
    const params = new URLSearchParams({ filename, subfolder: parts.join("/"), type: "input" });
    // Browsers can display common formats directly. Ask ComfyUI to convert TIFF.
    if (/\.tiff?$/i.test(filename)) params.set("preview", "webp;70");
    return api.apiURL("/view?" + params);
}

async function uploadImage(file) {
    const data = new FormData();
    data.set("image", file, file.name);
    data.set("type", "input");
    data.set("subfolder", "h3_multi_image");
    const response = await api.fetchApi("/upload/image", { method: "POST", body: data });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const saved = await response.json();
    if (typeof saved.name !== "string" || !saved.name) throw new Error("服务器未返回文件名");
    return [saved.subfolder, saved.name].filter(Boolean).join("/").replaceAll("\\", "/");
}

function addGallery(node) {
    const field = node.widgets.find(w => w.name === "files_json");
    if (!field) return;
    field.hidden = true;
    field.computeSize = () => [0, -4];
    if (field.element) field.element.style.display = "none";

    const box = element("section", "", "h3-images");
    const picker = element("input");
    picker.type = "file";
    picker.accept = ".png,.jpg,.jpeg,.webp,.bmp,.gif,.tif,.tiff,.avif";
    picker.multiple = true;
    picker.hidden = true;
    const choose = button("＋ 添加图片", "选择一张或多张图片", () => picker.click());
    const count = element("span");
    const header = element("header");
    header.append(choose, count);
    const message = element("div");
    message.setAttribute("role", "status");
    const help = element("div", "可拖入多张图片。图 1 为底图，其余为参考图。", "h3-help");
    const list = element("div", "", "h3-list");
    box.append(header, help, message, list, picker);
    const gallery = node.addDOMWidget("h3_gallery", "h3_gallery", box, {
        serialize: false, hideOnZoom: false, getMinHeight: () => 210,
    });
    gallery.serialize = false;
    node.setSize([Math.max(node.size[0], 320), Math.max(node.size[1], 310)]);

    let busy = false;
    let revision = 0;

    function paths() {
        const result = JSON.parse(field.value || "[]");
        if (!Array.isArray(result) || result.some(v => typeof v !== "string" || !v)) {
            throw new Error("工作流中的图片列表格式有误");
        }
        return result;
    }

    function status(text, error = false) {
        message.textContent = text;
        message.className = error ? "h3-error" : "";
        message.hidden = !text;
    }

    function save(value) {
        node.graph?.beforeChange?.();
        field.value = JSON.stringify(value);
        field.callback?.(field.value);
        node.graph?.afterChange?.();
        node.setDirtyCanvas?.(true, true);
        render();
    }

    function edit(index, action) {
        if (busy) return;
        const value = paths();
        if (action === 0) value.splice(index, 1);
        else [value[index], value[index + action]] = [value[index + action], value[index]];
        status("");
        save(value);
    }

    function render() {
        choose.disabled = busy;
        list.replaceChildren();
        let names;
        try {
            names = paths();
        } catch (err) {
            count.textContent = "";
            status(err.message, true);
            return;
        }
        count.textContent = `共 ${names.length} 张`;
        names.forEach((path, i) => {
            const file = path.replaceAll("\\", "/").split("/").pop();
            const tile = element("div", "", "h3-tile");
            const img = element("img");
            img.loading = "lazy";
            img.draggable = false;
            img.alt = `图 ${i + 1} · ${file}`;
            img.src = previewUrl(path);
            const name = element("span", file, "h3-name");
            name.title = path;
            const footer = element("footer");
            const label = element("span", i === 0 ? "图 1 · 底图" : `图 ${i + 1}`, "h3-label");
            const left = button("←", `前移图 ${i + 1}`, () => edit(i, -1));
            const right = button("→", `后移图 ${i + 1}`, () => edit(i, 1));
            const remove = button("×", `移除图 ${i + 1}`, () => edit(i, 0));
            left.disabled = busy || i === 0;
            right.disabled = busy || i === names.length - 1;
            remove.disabled = busy;
            footer.append(label, left, right, remove);
            tile.append(img, name, footer);
            list.append(tile);
        });
    }

    async function append(files) {
        if (!files.length || busy) return;
        let existing;
        try { existing = paths(); } catch (err) { status(err.message, true); return; }
        if (existing.length + files.length > LIMIT) {
            status(`最多可放 ${LIMIT} 张（含底图），已选 ${existing.length} 张，本次添加 ${files.length} 张。`, true);
            return;
        }
        const invalid = files.find(file => !imageExtension.test(file.name));
        if (invalid) {
            status(`无法添加「${invalid.name}」。请选择 PNG、JPEG、WebP、BMP、GIF、TIFF 或 AVIF 图片。`, true);
            return;
        }
        busy = true;
        render();
        const started = revision;
        const added = [];
        const errors = [];
        try {
            for (const [index, file] of files.entries()) {
                if (revision !== started) return;
                status(`正在上传 ${index + 1} / ${files.length} · ${file.name}`);
                try { added.push(await uploadImage(file)); }
                catch (err) { errors.push(`${file.name}（${err.message}）`); }
            }
            if (revision !== started) return;
            if (added.length) save([...existing, ...added]);
            status(errors.length ? "上传失败：" + errors.join("、") : "", errors.length > 0);
        } finally {
            if (revision === started) {
                busy = false;
                render();
            }
        }
    }

    picker.addEventListener("change", () => {
        const files = Array.from(picker.files);
        picker.value = "";
        void append(files);
    });
    // Consume file drops over both the DOM controls and the node's canvas area.
    function drop(event) {
        const files = Array.from(event.dataTransfer?.files ?? []);
        if (!files.length) return false;
        event.preventDefault();
        event.stopPropagation();
        box.classList.remove("h3-over");
        if (busy) status("正在上传，请等本次上传完成后再添加。");
        else void append(files);
        return true;
    }
    box.addEventListener("dragover", event => {
        if (!event.dataTransfer?.types.includes("Files")) return;
        event.preventDefault();
        event.stopPropagation();
        box.classList.add("h3-over");
    });
    box.addEventListener("dragleave", event => {
        if (!box.contains(event.relatedTarget)) box.classList.remove("h3-over");
    });
    box.addEventListener("drop", drop);
    node.onDragOver = event => event.dataTransfer?.types.includes("Files") ?? false;
    node.onDragDrop = drop;

    // A queue action during a transfer must never execute an earlier selection.
    field.serializeValue = () => {
        if (busy) throw new Error("多图输入正在上传，请等待上传完成后运行。");
        return field.value;
    };
    const originalConfigure = node.onConfigure;
    node.onConfigure = function (...args) {
        const result = originalConfigure?.apply(this, args);
        ++revision;
        busy = false;
        status("");
        render();
        return result;
    };
    const originalRemove = node.onRemoved;
    node.onRemoved = function (...args) {
        ++revision;
        busy = false;
        return originalRemove?.apply(this, args);
    };
    status("");
    render();
}

app.registerExtension({
    name: "h3.multi_image.gallery",
    beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "H3MultiImageInput") return;
        const previous = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function (...args) {
            const result = previous?.apply(this, args);
            addGallery(this);
            return result;
        };
    },
});
