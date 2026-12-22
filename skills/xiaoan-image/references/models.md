# 小安多模态模型参考手册（图像 + 视频）

接口文档：<https://docs.22codex.xyz/>（涵盖异步生图、Seedream、HappyWan 与视频分组接口说明）。实际可用模型以当前 API Key 的 `GET /v1/models` 返回列表及控制台分组授权为准。

---

## 一、图片任务

> 客户端请求头说明：本机 Python 脚本与工作台后端访问网关及下载素材时统一携带 `User-Agent: xiaoan-studio/1.0`，避免默认 `Python-urllib` 标识触发 Cloudflare 1010 拦截。

### OpenAI 和 Gemini

| OpenAI 常规 | OpenAI 官渠 |
| --- | --- |
| `gpt-image-2` | `[官渠]gpt-image-2` |
| `gpt-image-2.5-flare` | `[官渠]gpt-image-2.5-flare` |
| `gpt-image-2.5-sunburst` | `[官渠]gpt-image-2.5-sunburst` |
| `gpt-image-2.6-flare` | `[官渠]gpt-image-2.6-flare` |
| `gpt-image-2.6-sunburst` | `[官渠]gpt-image-2.6-sunburst` |

OpenAI 文生图向 `/v1/images/generations?async=true` 提交 JSON，参考图编辑向 `/v1/images/edits?async=true` 提交表单，每次可请求 1–10 张：
- **尺寸规格（`auto` / 官方比例 / 清晰度 / 自定义像素）**：画面比例网格首位直接提供 `auto`（自适应）选项，末尾（`1:3` 旁）直接提供 `自定义` 按钮展开 `宽x高` 输入框；同时支持官方 12 种画面比例（`1:1`、`16:9`、`9:16`、`4:3`、`3:4`、`3:2`、`2:3`、`21:9`、`5:4`、`4:5`、`3:1`、`1:3` 搭配 `1K` / `2K` / `4K` 换算为官方像素）及自定义 `宽x高`（宽高须均为 `16` 的倍数、单边 `<= 3840`、总像素 `655,360–8,294,400`、宽高比 `1:3–3:1`）。
- **质量档位 (`quality`)**：`gpt-image-2` 支持 `auto` / `low` / `medium` / `high`；`gpt-image-2.5` 与 `gpt-image-2.6` 系列额外支持 `xhigh` / `max`。
- **透明背景 (`background`)**：全部 OpenAI 2 / 2.5 / 2.6 模型支持 `auto` / `transparent` / `opaque`（`transparent` 不适用于 `jpeg` 与 `svg` 格式）。
- **输出格式 (`output_format`)**：常规支持 `auto` / `png` / `jpeg` / `webp`；`gpt-image-2.6` 系列额外支持 **GIF 动图**（可选 `frame_count` `2–16` 帧、单帧间隔 `frame_duration_ms` `20–2000` ms）与 **SVG 矢量图**（仅文生图且单次 `n=1`）。

Gemini 支持 `gemini-3.1-flash-lite-image`、`gemini-nano-banana-2.1`、`gemini-3-pro-image-preview`、`gemini-nano-banana-3`。工作台通过 `/v1beta/models/{model}:generateContent` 提交非流式请求，每次请求一张；画面比例网格直接包含 `auto`、12 种常用比例与 `自定义` 卡片按钮，搭配 `1K` / `2K` / `4K` 清晰度规格，以及自定义 `宽x高` 像素（通用范围 `64–8192`、比例 `1:8–8:1`，自动映射为最接近的 `imageConfig.aspectRatio` 与 `imageSize` 档位）；其中 **`gemini-nano-banana-3` 单独支持 `8K` 档位及 `64–16384` 自定义像素自动映射**。

两种接口收到 HTTP 202 后均使用当前连接轮询 `GET /v1/images/generations/{id}`。成功后，工作台从 OpenAI 的 `result.data` 或 Gemini 的 `result.candidates` 取图。Gemini 异步模式由网关开关和模型支持情况决定。[异步生图接入文档](https://docs.22codex.xyz/async-image)

### Seedream

| 模型 | `resolution` 预设（默认） | 自定义总像素 `宽 × 高` | 宽高比 | 图层拆解 |
| --- | --- | --- | --- | --- |
| `seedream-5.0-flash` | `1K`（默认）、`1.5K`、`2K` | `921,600～4,624,220` | `1:16～16:1` | 支持（`layer: true`，自动决定层数） |
| `seedream-5.0-lite` | `2K`（默认）、`3K`、`4K` | `3,686,400～16,777,216` | `1:16～16:1` | 不支持 |
| `seedream-5.0-pro` | `1K`（默认）、`1.5K`、`2K` | `921,600～4,624,220` | `1:16～16:1` | 支持（`layer: true`，自动决定层数） |
| `seedream-5.5` | `1K`（默认）、`1.5K`、`2K` | `921,600～4,624,220` | `1:16～16:1` | 支持，可设总层数上限 `layer_max_count` (`2–30`) |

- **接口约定**：使用 `POST /xiaoan-seedream/v1/images/tasks` 提交任务（不发送 `ratio`/`aspect_ratio` 字段，画幅通过 `resolution` 或 `size` 直接传入档位或 `宽x高` 像素），工作台在「画面比例」网格中直接提供 `auto`、12 种常用比例和 `自定义` 卡片按钮，搭配「清晰度规格（`1K / 1.5K / 2K` 或 Lite 的 `2K / 3K / 4K`）」联动换算为合规像素值（如 Flash/Pro/5.5 的 1.5K `16:9` → `1920x1080`，Lite 的 4K `1:1` → `4096x4096`）。
- **5.5 拆层单独尺寸规则**：开启 `seedream-5.5` 的 `layer: true` 时，`resolution` 仅允许 `auto`、`1K`（默认）、`1.5K`、`2K`，不可填自定义像素宽高；普通生图与参考图编辑仍支持自定义 `宽x高`。
- **计费分档参考**：`seedream-5.0-lite` 以 `P <= 6,500,000` 区分 `2K` 档与 `3K/4K` 档；`seedream-5.0-pro` 与 `seedream-5.5` 以 `P <= 2,601,123` 区分小档与 `2K` 档；`seedream-5.0-flash` 输入参考图免费、所有支持尺寸统一计费。详见 [小安 Seedream 接口文档](https://docs.22codex.xyz/xiaoan-seedream)。
- **本地上传参考图处理**：工作台生图页支持点击上传、拖拽、剪贴板粘贴或直接点选本地历史作品（最多 14 张，可与公网 URL 混排）：
  - **OpenAI / Gemini**：原生直传图片二进制（`multipart` / `inlineData`），本机与公网均零配置可用。
  - **Seedream**：选图与预览阶段纯本地、不生成任何链接；点击「立即生成」后仅在服务端内存生成带 256-bit 随机令牌的一次性回源链接（`https://<项目域名>/api/public-ref/<token>.<ext>`），仅发给 Seedream 上游且绝不返回给用户；默认 TTL 300s、限制拉取次数、上游拒收或任务终态立即销毁（本机无公网域名时会提示配置 `XIAOAN_PUBLIC_BASE_URL` 或切换 OpenAI / Gemini）。

## 二、视频生成、多模态参考、编辑与延长模型 (`scripts/generate_video.py`)

下表列出的视频模型通过以下接口提交、查询和下载（详见 [视频分组文档](https://docs.22codex.xyz/video-group) 与各独立接口文档：[HappyWan](https://docs.22codex.xyz/xiaoan-happywan-video-api)、[xiaoan-sdj 视频生成](https://docs.22codex.xyz/sdj-video-api)、[Seedance 官渠](https://docs.22codex.xyz/xiaoan-sd-official-video-api)、[Seedance 2.5 按次](https://docs.22codex.xyz/xiaoan-sd25-per-call-video-api)、[Grok 视频](https://docs.22codex.xyz/grok-video)、[Wan 3.0](https://docs.22codex.xyz/xiaoan-wan30-video-api)、[MiniMax H3](https://docs.22codex.xyz/xiaoan-h3-video-api)、[Muse Video](https://docs.22codex.xyz/xiaoan-muse-per-call-video-api)）。
1. 创建任务：`POST /v1/videos`
2. 轮询状态：`GET /v1/videos/{id}`
3. 下载成片：`GET /v1/videos/{id}/content`（携带 `Authorization: Bearer <API_KEY>` 请求头）

| 模型 ID | 计费方式 | 时长范围 | 分辨率档位 | 多模态参考上限（图 / 视频 / 音频） | 专属参数与注意事项 |
| --- | --- | --- | --- | --- | --- |
| `happywan` | 按分辨率、输出与参考视频时长计费 | 4–45 秒，默认 5 秒 | 480p / 720p / 1080p，默认 720p | 50 图 / 10 视频 / 10 音频 | 支持首尾帧、素材参考、编辑和延长，以及同步音频、水印、随机种子。 |
| `sdj-2.0` | 按模型与分辨率档位计费 | 4–15 秒，默认 5 秒 | 480p / 720p / 1080p / 4k（支持宽x高），默认 720p | 9 图 / 3 视频 / 3 音频 | 仅支持公网 HTTP(S) 直链（不可重复），支持固定画幅、首尾帧、同步音频、`frames`/`fps`、负向提示词与随机种子。 |
| `sdj-2.0-fast` | 按模型与分辨率档位计费 | 4–15 秒，默认 5 秒 | 480p / 720p（支持宽x高），默认 720p | 9 图 / 3 视频 / 3 音频 | 极速版参数同 `sdj-2.0`，分辨率上限为 720p。 |
| `sdj-2.0-mini` | 按模型与分辨率档位计费 | 4–15 秒（含参考视频需 5–15 秒），默认 5 秒 | 480p / 720p（支持宽x高），默认 720p | 9 图 / 3 视频 / 3 音频 | 轻量版不支持 1080p/4k；携带参考视频时时长须 ≥ 5 秒。 |
| `sdj-2.5` | 按模型与分辨率档位计费 | 4–30 秒，默认 5 秒 | 480p / 720p / 1080p / 4k（支持宽x高），默认 720p | 30 图 / 10 视频 / 10 音频 | 支持 `omni_reference_task_type`（自动/参考/编辑/延长）及 480p 样片（`draft`）生成与 1080p/4k 正片升级（`draft_task_id`）。 |
| `sdj-2.5-flash` | 按模型与分辨率档位计费 | 4–30 秒，默认 5 秒 | 480p / 720p（支持宽x高），默认 720p | 无参考视频：30 图 / 0 视频 / 10 音频；含参考视频：10 图 / 5 视频 / 5 音频 | 上限随是否传参考视频动态切换，不支持编辑/延长或样片模式。 |
| `seedance2.5` | 按秒 | `4-30s` | `480p` / `720p` / `1080p` / `4k` | `30 图 / 10 视频 / 10 音频`（合计 <= 50） | 提示词支持 `@图1`、`@视频1`、`@音频1`；支持 `task_mode=generate\|edit\|extend`；`1080p`/`4k` 不支持参考视频及 `edit`/`extend` |
| `seedance2.5-flash` | 按秒 | `4-30s` | `480p` / `720p` | `30 图 / 10 视频 / 10 音频`（合计 <= 50） | 30s 高速长镜头；支持 `task_mode=generate\|edit\|extend` |
| `seedance2.5-flash-fixed` | 按次一口价 | `4-30s` 同价 | `720p` | `10 图 / 5 视频 / 5 音频` + **`last_frame` 尾帧** | 按次固定计费；支持首尾帧过渡控制与 `edit`/`extend` |
| `seedance2.0` | 按秒 | `4-15s` | `480p` / `720p` / `1080p` / `4k` | `9 图 / 3 视频 / 3 音频`（合计 <= 12）+ **`last_frame` 尾帧** | 支持首尾帧精准过渡与最高 4K；`1080p`/`4k` 不支持参考视频及 `edit`/`extend` |
| `seedance2.0-fast` | 按秒 | `4-15s` | `480p` / `720p` | `9 图 / 3 视频 / 3 音频`（合计 <= 12） | 快速生成版；支持多参考与 `edit`/`extend` |
| `seedance2.0-mini` | 按秒 | `4-15s` | `480p` / `720p` | `9 图 / 3 视频 / 3 音频`（合计 <= 12） | 轻量高性价比版；支持多参考与 `edit`/`extend` |
| `grok-imagine-video-1.5` | 按秒 | `1-15s` | `480p` / `720p` / `1080p` | `14 图` + **`last_frame` 尾帧**（不支持参考视频/音频） | 1) 仅传单张首帧时 `prompt` 可留空且支持 `1080p`；<br>2) 传入尾帧或主体多参考图时分辨率最高自动收敛至 `720p` |
| `wan-3.0` | 按秒 | `2-30s` | `480p` / `720p` / `1080p` | `10 图 / 5 视频 / 5 音频` | 通义万相 3.0 全模态视频（参考视频/音频合计建议 <= 15s） |
| `magi2` | 按次一口价 | `4-30s` 同价 | `1080p` | `10 图 / 5 视频 / 5 音频` | MAGI-2 固定 1080P 长镜头按次一口价，支持图/视频/音频全模态参考 |
| `MiniMax-H3` | 按秒 | `4-30s`（开启 `use_context_ir` 限 `4-15s`，默认 `5s`） | `720p` / `1080P` / `2K` / `4K` | `9 图 / 3 视频 / 3 音频`（总计 ≤ `12` 个，支持首尾帧） | 严格纯 JSON，仅支持公网 HTTP(S) 链接；支持 `use_context_ir`、`skill_id`、`mute_audio`、`aigc_watermark` 与 2 小时超时预警，详见下方说明 |
| `muse-video` | 按次一口价 | `1-30s`（默认 `6s`） | `720p` / `1080p` | `10 图 / 0 视频 / 0 音频` | 严格字段白名单；轮询自动检查 `muse_status`（`unknown`/`needs_review` 不盲目重提） |

### HappyWan 的素材与计费

提示词必填，最多 20,000 字符。首尾帧模式使用固定画幅，尾帧需要首帧，且与参考素材分开使用。音频参考需要搭配图片或视频。编辑或延长时提供参考视频，可选 `adaptive` 跟随其画幅。延长任务中的时长指新增片段的秒数。

图片每张最大 30 MB、边长 240–8,000 像素。参考视频为 MP4 或 MOV，每段 2–45 秒、最大 200 MiB。费用按输出秒数加上全部参考视频合计时长四舍五入后的秒数计算，最终以返回的 `usage.billing_seconds` 为准。[HappyWan 视频生成 API](https://docs.22codex.xyz/xiaoan-happywan-video-api)

### xiaoan-sdj 参数与样片升级说明

- **模型列表**：`sdj-2.0`、`sdj-2.0-fast`、`sdj-2.0-mini`、`sdj-2.5`、`sdj-2.5-flash`。[xiaoan-sdj 视频生成接口文档](https://docs.22codex.xyz/sdj-video-api)
- **画幅、分辨率与素材限制**：常规生成与参考素材模式可不传 `ratio`（默认由服务端决定，工作台可选「服务端默认」）；支持 `16:9`、`4:3`、`1:1`、`3:4`、`9:16`、`21:9`（不支持 `adaptive`）；使用 `first_frame` / `last_frame` 时必须显式传入固定 `ratio` 且不可与 `reference_images` 混用。`resolution` 除档位写法（`480p`/`720p`/`1080p`/`4k`）外，也支持像素写法（如 `1280x720`，按高度归档且未传 `ratio` 时自动换算比例）。接口支持 `prompt` 或标准 `content` 多模态数组（`text`、`image_url`、`video_url`、`audio_url`、`draft_task`，不可与快捷字段混用）及官方字段别名（`first_image`/`start_frame`/`image`、`last_image`/`end_frame`、`referenceImages` 等、`generateAudio`/`audio`、`video_format`）；所有参考图、视频、音频和首尾帧仅支持可匿名访问的公网 `http(s)` 直链（拒绝 `data:` URL，且同一请求内链接不可重复）。不开放 `callback_url`、`metadata`、`extra`、`tools` 和单独的 `size` 字段。
- **动态约束与高级参数**：`sdj-2.0-mini` 携带参考视频时要求时长 `>= 5` 秒；`sdj-2.5-flash` 在无参考视频时支持最多 `30 图 / 10 音频`，携带参考视频时切换为 `10 图 / 5 视频 / 5 音频`。`frames` 与 `duration`/`seconds` 互斥，可选传 `fps`（1–120）、`negative_prompt`（≤ 2000 字）、`return_last_frame`、`camera_fixed`、`prompt_extend`、`seed`、`service_tier`（≤ 32 字）、`execution_expires_after`（1–86400 秒）、`priority`（0–1000）、`output_format=mp4`（别名 `video_format`）。仅 `sdj-2.5` 支持 `omni_reference_task_type`（`auto`/`reference`/`edit`/`extend`），其中 `edit`/`extend` 必须传至少 1 段参考视频。
- **样片升级与直链下载**：仅 `sdj-2.5` 支持传入 `draft=true` 且分辨率选 `480p` 生成样片；获得样片任务 ID 后，仅传 `model="sdj-2.5"`、`draft_task_id`（或 `content: [{"type":"draft_task",...}]`）和目标分辨率（`1080p` 或 `4k`）即可升级正片（不可重复传 `prompt`、`content`、素材、时长、画幅、音频或 `omni_reference_task_type`）。任务完成后，五个模型统一返回带有效期的 HTTPS 成片直链 `video_url`（兼容 `url`）以及可选尾帧直链 `last_frame_url`（下载直链时不附带本站 API Bearer 令牌且保留签名参数，若直链失效可回退 `/v1/videos/{id}/content` 携带令牌下载）。

### MiniMax-H3 官方参数与素材规则

- **模型名称**：`MiniMax-H3`（严格区分大小写，[MiniMax-H3 接口文档](https://docs.22codex.xyz/xiaoan-h3-video-api)）。
- **界面按需展示与本地隐藏临时回源**：小安工作台视频页会根据所选模型及当前创作模式按需显示对应的输入项与动作按钮——例如 `MiniMax-H3`、`xiaoan-sdj` 与 `happywan` 均提供「创作模式」切换，且不支持续拍延长/编辑的模型不显示对应动作入口。针对仅支持公网 URL 的上游视频接口，用户在工作台选择的本地参考图（≤32 MiB）、参考视频（≤200 MiB）和参考音频（≤32 MiB）会在提交时由服务端转为隐藏的内存临时公网链接（支持 `Accept-Ranges: bytes` / `206 Partial Content` 分片拉取），前端界面、任务元数据与接口返回均不可见，任务完成/失败或超期/次数耗尽即自动销毁。
- **分辨率与比例**：分辨率支持 `720p`（默认，兼容别名 `720`/`720P`/`768p`/`768P`）、`1080P`、`2K`、`4K`；画幅比例支持 `adaptive`、`21:9`、`16:9`（默认）、`4:3`、`1:1`、`3:4`、`9:16`。
- **时长与扩展控制**：默认 `5` 秒，支持 `4–30` 秒（同时传入 `duration` 与 `seconds` 时须一致）；支持 `--use-context-ir`（启用后时长限制 `4–15` 秒）、`--skill-id`（仅在开启 `use_context_ir` 时可用）、`--mute-audio`、`--aigc-watermark`。
- **素材与请求规范**：仅支持 `application/json`（拒绝 multipart、本地文件、`data:` URL 与内网/回环链接）；不开放 `callback_url`/`callback_token`。纯文生模式 `prompt` 必填（≤ 7,000 字符）；传入首尾帧（`first_frame`/`last_frame`）或参考素材（最多 9 图 + 3 视频 + 3 音频、合计 ≤ 12 个）时自动组装为 `content` 数组且提示词可选；首尾帧不可与参考素材混用，参考音频不可单独使用。
- **轮询与 2 小时预警**：轮询 `queued` / `in_progress` / `unknown` 状态；若任务超过 2 小时返回 `warning` / `metadata.warning`（如 `suspected_content_violation`），工作台与 CLI 会展示告警信息但继续轮询直至完成或失败；成片优先通过 `metadata.url`（支持相对路径）或 `/v1/videos/{id}/content` 下载。

### 其他视频模型的素材规则

- **多模态单字段约束**：当同一次请求同时包含图片、视频或音频多模态素材时，客户端与脚本自动统一组装为标准 `references: [{ "type": "image"|"video"|"audio", "source": "..." }]` 数组，避免 `reference_images` 与 `reference_videos` / `reference_audios` 多字段并存冲突。
- **`edit` / `extend` 编辑与续拍规则**：仅 `seedance*` 系列支持，且**必须且只能传入 1 段参考视频**（不可同时混传图片或音频），分辨率自动限制在 `720p` / `480p`。
- **`last_frame` 尾帧控制**：仅对 `seedance2.0`、`seedance2.5-flash-fixed` 与 `grok-imagine-video-1.5` 开放。
- **本地文件体积上限**：单张参考图 <= `30 MiB`、单段参考视频 <= `100 MiB`、单段参考音频 <= `20 MiB`，单次请求上传总计 <= `100 MiB`。默认轮询超时上限为 `900` 秒（15 分钟）。

---

## 三、语音合成与全能配音模型 (`scripts/xiaoan_tts.py` / `scripts/generate_audio.py`)

详见 [xiaoan-tts 接口文档](https://docs.22codex.xyz/xiaoan-tts) 与工作台文档 [docs/xiaoan-tts.md](../../../docs/xiaoan-tts.md)。

- **接口流程**：
  1. 创建任务：`POST /v1/audio/generations`
  2. 轮询状态：`GET /v1/audio/tasks/{task_id}`（每 3–5 秒）
  3. 下载音频：外部 `https://` 签名直链（如 Cloudflare R2）原样下载且**不携带 `Authorization` 头**；相对路径 `/v1/audio/tasks/{task_id}/content` 拼接 `{BASE_URL}` 并携带 `Authorization: Bearer <API_KEY>`。

| 模型 ID | 场景 (`scenario`) | 文本限制（Unicode 码点） | 音色 (`voice_id` 字符串) | 参考媒体上限 | 计费口径 |
| --- | --- | --- | --- | --- | --- |
| `seed-tts-3.0` | 不可传（禁传） | `1–10,000` | 必填（50 款官方音色） | 严禁传 `image_urls` / `audio_urls` / `video_urls` / `callback_url` | `ceil(字符数 / 1000)` 档 |
| `seed-audio-1.5` | `text-reading` | `1–300` | 必填 | 不传媒体字段 | 按输出秒数计费 |
| `seed-audio-1.5` | `omni-dubbing` | `1–10,000` | 可选 | 公网 `image_urls` ≤ 1、`audio_urls` ≤ 6、`video_urls` ≤ 1 | 按输出秒数计费 |
