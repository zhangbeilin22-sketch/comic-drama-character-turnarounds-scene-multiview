---
name: character-three-views
description: 根据角色描述或参考图生成人物三视图与短剧角色设定图，沿用用户素材库的白底横版、大特写加正侧背全身布局，支持同角色换装和多人批量差异化。用户说“使用人物三视图skill”“用三视图技能”或要求人物转面设定时使用；仅写提示词时不自动出图。
local_adapter: 本目录 AGENTS.md 和 Web Agent
---

# 人物三视图

把用户的人物设定变成可供短剧、漫剧和角色一致性参考使用的图片。默认样式见下文，用户本轮要求优先。

## 默认成品

- 一名角色、一套服装、一张横版 16:9 PNG，纯白不透明背景。
- **左侧约 42%：一张头肩大特写，头脸与头发占满该区，裁至胸口；右侧约 58%：正面、严格 90° 侧面、严格 180° 背面三个全身像。整张图共四个人像，都是同一个人。** “三视图”指右侧三个转面，不是整张图只能出现三个人像。
- 特写正面或轻微三分之四角度，脸部清楚，尽量保留完整发型；裁至胸口，不使用腰部或大腿以上中景。全身像从头发/冠饰最高处到鞋底/裙摆完整入画，等比例、同基线、头顶对齐，保留上下白边，互不遮挡。
- 侧面默认鼻尖朝画面左边，头、肩、躯干与脚一起转到侧面，不能仅把头转过去；背面不回头，不出现正脸。
- 自然直立，双臂放松且略离躯干，双手自然，站姿便于辨认服装。近正交视角，无夸张透视。
- 默认细腻偏写实的数字角色肖像，轻度理想化但保留自然五官与眼睛比例、皮肤微纹理、独立发丝和真实衣料纹理，避免娃娃脸、夸张动漫大眼和塑料感、柔和中性棚光、微弱接触阴影。年龄与体型服从角色设定，不把中老年人画成年轻偶像。
- 无文字、标签、水印、边框、环境和额外人物；没有要求就不添加手提包、电脑或其他手持道具。

这些是惯用值，不是不可更改的限制。用户要求“只要正侧背”时去掉特写，整张图恰好三个全身像；指定两张细节特写时使用左侧上下两张＋右侧三全身，共五个人像；指定写实、二维、扁平或其他画风时整体替换画风描述，不能同时保留相冲突的 3D 词语。用户要求透明背景时使用真正的透明背景。

## 执行流程

1. **读取已有设定。** 优先使用当前对话、用户指定文件和参考图。提取角色数量、身份、年龄、脸型五官、发型发色、肤色、体型、服装鞋饰、画风和输出位置。有足够信息就生成，不逐项追问；完全没有角色描述且上下文也没有目标时，只询问要画哪个人物。
2. **区分身份关系。** “五个人物/五个不同角色”要设计五张不同面孔；“同一个人五套穿搭”要锁定同一张脸与身体。不要将换衣服当作五个新人物。含糊的“做五款”结合上下文判断并简短说明采用的理解。
3. **建立角色锚点。** 用具体可见特征写身份，例如长方脸、灰鬓侧分短发、轻微眼角纹、偏瘦身形，避免仅用“帅气/漂亮”。衣服注明颜色、材质、领型、袖长、长度、开合方式、鞋款与关键饰物位置。同批不同人物在脸型、五官、发型、体型和配色上形成可辨差异，不能只换颜色。
4. **参考图先看再用。** 查看本地参考图；标清哪些是身份参考、哪些仅提供画风或版式。保留身份图中的脸型、年龄、发型与体型，不把版式样图的人脸复制给新角色。参考图没显示的背部结构可以合理补全，但不声称原图已有这些细节。同角色换装优先携带已认可的原图，明确只改变衣装。
5. **写完整提示词并出图。** 按下方模板填充，每张图都携带完整公共版式和独立角色描述，不依赖上一张提示词。实际出图时使用可用的图像生成工具，遵循当前工具参数。不要因为目录名含 minimax 就改用视频工具或 Coze。用户仅要求提示词或创建/修改本技能时，不额外生成图片。
6. **逐张检查并定向修正。** 检查下述质量标准。修改时同时重述身份、服装和版式不变量，只改失败部分。一次针对性修正后仍有明显问题，再做一次有依据的修正；若同一缺陷持续存在，交付可用版本并明确限制，避免无止境重抽。
7. **保存与交付。** 保存所需张数的图片及实际使用的完整提示词；简洁报告完成数量、保存路径和仍有的明显缺陷。不能用提示词中写了“4K”来宣称实际文件是 4K。

## 提示词模板

以下占位符应替换为本次设定；中英文均可，已有详细提示词不必机械翻译。

```text
Use case: character reference.
Generate ONE finished character reference sheet for a short drama.
Canvas: horizontal 16:9, pure solid white opaque background.
Style: high-end realistic digital character portrait with subtle idealization, lifelike facial anatomy and natural age-appropriate eye size and body proportions, soft translucent skin with fine pores and delicate tonal variation, individual fine hair strands, realistic fabric weave, seams and folds, soft bright neutral studio lighting, gentle shading, faint contact shadows, crisp photographic detail with restrained digital polish; avoid exaggerated anime eyes, doll-like faces, plastic or waxy skin and cartoon-like sculpted features.

Layout: LEFT approximately 42% contains ONE large head-and-shoulders close-up,
clear facial details and complete hair silhouette, cropped at the chest, head and hair fill most of the left region.
RIGHT approximately 58% contains exactly THREE separated full-body views,
ordered direct FRONT, strict 90-degree SIDE PROFILE with nose pointing toward
the left edge of the image, and direct 180-degree BACK facing fully away.
All three full-body figures have identical scale, aligned heads and foot baseline,
complete headwear, hands, clothing silhouette and shoes inside the frame with margins.
Neutral standing pose, arms relaxed slightly away from torso, near-orthographic camera.
No overlap. The back view does not turn its head toward the viewer.
Exactly FOUR depictions of ONE and the SAME character, not four different people.

Character: {age, identity, face shape, eyebrows, eyes, nose, skin tone,
hair silhouette and color, body shape, restrained expression}.
Outfit: {specific garments, colors, materials, closures, lengths, footwear,
accessories and their anatomical left/right positions}.
Consistency: preserve the same face, apparent age, body proportions, hair,
outfit construction, colors and accessories across all views. Show their physically
correct visibility as the body turns; do not mirror asymmetric accessories.
No text, labels, logos, watermarks, borders, scenery, unrequested props,
extra people, duplicate angles, cropped full-body heads or feet, or malformed limbs.
```

参考图模式追加：`Input image 1 is the identity reference. Preserve its facial structure, apparent age, hair and body proportions. Change only {requested changes}. Input image 2, if provided, is layout/style reference only; do not copy its person's identity.` 只有真实提供了第二张图才写第二句。ComfyUI Qwen-Image-2.1 插槽模式使用 `<image1>` / `<image2>` 标记，含义相同。

## 验收重点与常见修正

- **数量和角度：** 默认四个人像，其中只有三个全身；侧面必须是侧面，背面必须是背面。三分之四角度只允许用于左边特写。
- **同一性：** 大特写和右侧正面不能换脸；眉眼、发际线、头身比、年龄、衣服领口袖长裙长、鞋子和饰品一致。以角色自身左右定义手表、发饰等位置，不按画面左右镜像搬动。背面不必凭空展示正面才能看到的饰物。
- **全身完整：** 不能切脚、鞋、头发、冠饰或衣摆。长裙自然遮住鞋时，以裙摆完整且长度合理为准，不强行露脚破坏服装。
- **大型服装留白：** 宽袖、冠饰、裙撑和拖尾需要更宽栏位；适当减小三个全身像的统一比例或压缩特写区，不让裙摆跨栏遮住相邻人物。不要用拉伸图片解决版式问题。
- **风格与年龄：** 一张图所有视图画风统一；中年保留自然成熟面部结构与细纹，老人保留相应年龄特征；不把所有人物美化成同一张年轻脸。普通职业人物不自动加入职业道具。
- **输出诚实：** 视觉检查与图片尺寸检查分开，实际像素以文件为准；未看过的图不能声称已验收，无法满足精确尺寸时说明。

## 文件约定

用户指定的目录优先，否则存到当前工作区 `output/imagegen/人物三视图_<主题>_<YYYYMMDD>/`。图片使用 `01_<角色或服装短名>_三视图.png`，已有同名文件则新增版本，不覆盖旧图。内置工具未直接保存到目标目录时，从工具返回的真实文件位置复制；不能猜测生成路径。

同目录保存 `生成提示词.txt`：逐张记录文件名、实际完整提示词、所用工具、参考图路径与用途、必要的修正提示词。如果提示词只是中文整理版，应明确标注，不能冒充实际请求正文。保存失败时如实报告，不能声称已落盘。

画风预设见 `tvagent/styles.py`，特殊版式按本文的成品规则和提示词模板执行。

## 用户默认偏好（2026-11-30）

未指定时使用图 2/3/4 的细腻偏写实数字角色风格，成品尺寸为 **1672×941**（接近 16:9，三个参考文件实测相同）。参考图只定义画风与版式，不默认复制人物身份、性别或服装。明确指定的画风、尺寸与版式优先。模型返回尺寸可能受接口或 latent 对齐限制；保存时等比适配并补边到目标尺寸，不拉伸、不裁掉人物，并记录原始像素与成品像素。

## 可选画风

网页输入框上方的「画风」可选择：细腻偏写实（保留原默认）、日漫二次元、低饱和赛璐璐、国风工笔插画、精细二次元厚涂（蓝紫发参考图 1）、梦幻半写实 3D（银发参考图 2）、动画电影 3D、真人摄影写实、水彩插画、国风水墨、自定义画风。选择会随聊天草稿保存，可用「生成参数 → 设为默认」保存为网页默认。画风不改变默认 1672×941 尺寸或三视图版式。

「低饱和赛璐璐」采用深色粗外轮廓、纤细内线、低饱和色块和带少量柔和过渡的赛璐璐阴影。

画风参考图仅作为提取绘制风格的依据，不默认作为身份图发送，不复制发色、服装或饰品；每次只使用所选画风，避免叠加写实与二次元等冲突要求。预设定义集中在 `tvagent/styles.py`。
