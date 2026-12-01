# 北北工作室 · 漫剧人物三视图与场景多视图

**Comic Drama Character Turnarounds & Multi-View Scenes**

在本机浏览器里，把人物描述或参考图变成角色设定图，也可以为同一地点生成多个机位，或直接进行文生图和图片编辑。生图可选本地 ComfyUI 或云端 API。

![人物三视图示例](web/sample.webp)

## 第一次启动（Windows）

1. 安装带 `py` 启动器的 Python 3，推荐 Python 3.11 或更新版本。下载并解压本项目，在含有 `server.py` 的文件夹里打开 PowerShell。[Python for Windows](https://www.python.org/downloads/windows/)
2. 为工作室创建独立的 Python 环境并安装依赖。

   ```powershell
   py -3 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

3. 双击 `启动Web Agent.bat`。浏览器会打开工作室，启动窗口会显示实际访问地址。默认端口为 `8766`。也可在 PowerShell 中启动。

   ```powershell
   .\.venv\Scripts\python.exe server.py --open-browser
   ```

4. 第一次可以先试「只写提示词」。选择「人物三视图」，输入「一位短灰发的中年钟表匠，戴圆框眼镜，穿深绿围裙」，勾选「只写提示词」并提交。页面返回包含正、侧、背三个角度的完整提示词。这一步无需 GPU、ComfyUI 或 API Key。

## 选择生图方式

| 你要做什么 | 准备什么 |
| --- | --- |
| 用云端生成图片 | 打开「接口与模型设置」，选一家支持所需功能的厂商，填写自己的 Key 和模型，点「保存并使用」。自定义兼容接口还要填写服务商提供的地址。 |
| 用本地 Qwen 生成人物或场景 | 按模型安装指南配置 ComfyUI 和三份 Qwen 权重，在生成参数里选本地 ComfyUI 和 Qwen-Image-2.1。 |
| 用本地 MiniMax H3 文生图或编辑参考图 | 按用途下载 H3 权重。本地「自由生图」一旦带图，会走 H3 编辑流程，需要编辑编码器和随包提供的多图节点。 |

本地模型指南包含逐文件下载链接、放置目录、已有 ComfyUI 的配置示例和排错方法。[模型下载与 ComfyUI 安装](docs/模型安装.md)

云端也可以复制 `.env.example` 为 `.env` 再填写所用厂商的环境变量。选择云端后，提交的提示词和参考图会发往所选接口。Key 由使用者保存在自己的电脑上。

## 三种工作模式

- **人物三视图**默认输出一张 1672 × 941 的设定图，左侧是特写，右侧是同一人物的正面、侧面和背面。第一张参考图用于锁定身份，第二张用于参考画风或版式。输入「只要正侧背」可省去特写。「三位不同角色」和「同一人三套穿搭」都支持批量生成。
- **场景多视图**先生成主图，再绘制同一场景的 4 或 9 个新机位，最后拼成一张设定图。一次完整任务分别执行 5 或 10 次生图。任务中断后可从已完成的机位继续。
- **自由生图**直接使用输入的提示词。编辑时第一张图作为底图，其余图片作为参考。点「基于上张修改」可在当前聊天里继续调整成品。

生成结果与实际提示词保存在 `output/imagegen/`。可在网页预览或下载 PNG。默认设计风格、画布尺寸和生成参数都可以在页面中调整。

## 项目文件

| 位置 | 内容 |
| --- | --- |
| `server.py`、`tvagent/` | 本机 Web 服务、提示词、生成任务和后端接口 |
| `index.html`、`web/` | 工作室界面和内置示例 |
| `config/agent.json` | ComfyUI 路径、Qwen 文件名和云端接口模板 |
| `config/minimax_h3_image_*.json` | H3 文生图与编辑使用的 ComfyUI API 工作流 |
| `comfyui_nodes/comfyui_h3_multi_image/` | H3 图片编辑所用的多图节点 |
| `SKILL.md`、`skills/scene-multiview/SKILL.md` | 人物设定图与场景多视图的生成规则 |
| `tests/` | 后端与浏览器界面测试 |

工作室在运行时创建上传、输出、日志和任务状态目录。「设为默认」会写入 `config/web.json`。仓库的 `.gitignore` 已包含这些本机文件及 `.env`。

如需发布自己的源码仓库，请参阅[上传 GitHub 的步骤](docs/发布到GitHub.md)。

## 许可证

本项目的原创代码和文档采用 [MIT 许可证](LICENSE)。第三方模型、上游工作流内容和外部依赖适用各自的许可条款。随附的 H3 多图节点未附独立许可声明，其授权以权利人的声明为准。
