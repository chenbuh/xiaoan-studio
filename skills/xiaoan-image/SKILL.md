---
name: xiaoan-image
description: Launch 小安工作台, deploy it via Docker/1Panel, browse prompt libraries, generate and edit images with OpenAI, Gemini or Seedream, or create videos.
---

# 小安工作台 & 多模态创作 Skill

仓库地址：<https://github.com/yukkcat/xiaoan-studio>  
接口文档：<https://docs.22codex.xyz/>  
接口控制台：<https://app.22codex.xyz>  
模型参数速查：[references/models.md](references/models.md)

> **安全准则**：严禁将真实 API Key 写入提示词正文、源码或 Git 提交记录。命令行脚本（`generate.py`、`generate_video.py`）与本地工作台（`prompt_studio.py`）自动共享 `~/.xiaoan-image/settings.json` 中的已配置密钥与默认输出目录，也支持通过环境变量 `KLONG_API_KEY` 与 `KLONG_BASE_URL` 注入。

---

## 1. 启动本地工作台或服务器一键部署

- **当用户要求打开本地小安工作台时**：
  先检查 `http://127.0.0.1:8765` 是否已在运行；若未运行，直接后台拉起：
  ```bash
  python3 <skill-dir>/scripts/prompt_studio.py
  ```
  支持 `--port <端口>` 自定义端口、`--output-dir <目录>` 指定共享作品目录、`--no-browser` 无头启动。本地模式原生支持自动发现并连接本机 **Codex**、**Claude Code / Claude Desktop** 与 **Google Antigravity (`agy`)**。

- **当用户要求在 Linux 服务器 / 1Panel 上部署或更新上游 Xiaoan Studio 时**：
  优先使用仓库内置的一键脚本（详见仓库根目录 `docs/deploy.md`）：
  ```bash
  curl -fsSL https://raw.githubusercontent.com/yukkcat/xiaoan-studio/main/deploy/install.sh \
    | bash -s -- install --mode docker --install-dir /opt/xiaoan-studio --port 8765 --bind 127.0.0.1 --non-interactive
  ```
  配置 OpenResty / Nginx 反向代理时，务必设置 `proxy_read_timeout 600s;` 与 `proxy_send_timeout 600s;`。

---

## 2. 图像生成与编辑

根据指定的模型调用 `scripts/generate.py`。OpenAI 使用图片生成或编辑接口；模型名以 `[官渠]` 开头时请保留前缀。Gemini（支持 `gemini-3.1-flash-lite-image`、`gemini-nano-banana-2.1`、`gemini-3-pro-image-preview`、`gemini-nano-banana-3`，其中 `gemini-nano-banana-3` 单独支持 `8K`）使用原生 `generateContent`。网关受理后，工作台按任务 ID 轮询并保存图片。[异步生图接入文档](https://docs.22codex.xyz/async-image)

```bash
python3 <skill-dir>/scripts/generate.py --model '[官渠]gpt-image-2' --prompt "玻璃杯中的薄荷" --size 1024x1024
python3 <skill-dir>/scripts/generate.py --model gemini-nano-banana-3 --prompt "玻璃杯中的薄荷" --size 8K
```

Seedream 支持 `seedream-5.0-flash`、`seedream-5.0-lite`、`seedream-5.0-pro`、`seedream-5.5`。用 `Seedream官方` 分组的令牌访问 `https://app.22codex.xyz`。生成任务可一次请求 1–16 张图，参考图可使用最多 14 个可匿名下载的公网 HTTP(S) 链接。

```bash
python3 <skill-dir>/scripts/generate.py --model seedream-5.5 --prompt "夏日溪边的小橘猫" --size 1K --count 2
```

尺寸、拆层与计费见 [Seedream 接口文档](https://docs.22codex.xyz/xiaoan-seedream)。

## 3. 视频生成、多模态参考、编辑与延长 (`scripts/generate_video.py`)

通过 `POST /v1/videos` 创建任务，按返回的 ID 查询进度和下载成片。

- **HappyWan（`happywan`）** 支持 4–45 秒、480p / 720p / 1080p。文生视频和首尾帧使用固定画幅，带参考视频时可选择 `adaptive`。编辑与延长使用 `--task-mode edit` 或 `--task-mode extend` 并提供参考视频；延长返回新增片段。[HappyWan 接口文档](https://docs.22codex.xyz/xiaoan-happywan-video-api)
- **xiaoan-sdj 全系 5 款**（`sdj-2.0`、`sdj-2.0-fast`、`sdj-2.0-mini` 支持 `4-15s`；`sdj-2.5`、`sdj-2.5-flash` 支持 `4-30s`）：支持可选画幅（不传由服务端决定，首尾帧模式须显式传画幅）、像素分辨率写法（如 `1280x720`）、`content` 多模态数组与公网 HTTP(S) 直链参考、`--frames`/`--fps`、`--negative-prompt`、`--return-last-frame`、`--camera-fixed`、`--prompt-extend`、`--service-tier`、`--execution-expires-after`、`--priority`、`--output-format`；仅 `sdj-2.5` 支持 `--task-mode reference|edit|extend`、480p 样片（`--draft`）及 1080p/4k 正片升级（`--draft-task-id`）；完成后自动使用签名直链 `video_url`（无 Bearer 令牌）或 `/v1/videos/{id}/content` 下载并展示 `last_frame_url` 尾帧直链。[xiaoan-sdj 接口文档](https://docs.22codex.xyz/sdj-video-api)
- **Seedance 全系 6 款**（`seedance2.5`、`seedance2.5-flash`、`seedance2.5-flash-fixed` 支持 `4-30s`；`seedance2.0`、`seedance2.0-fast`、`seedance2.0-mini` 支持 `4-15s`）：
  - 支持多模态参考：`--reference-image`（`2.5`/`2.5-flash` 最多 30 张，`2.5-flash-fixed` 10 张，`2.0*` 9 张）、`--reference-video`（`2.5`/`2.5-flash` 最多 10 段，`2.5-flash-fixed` 5 段，`2.0*` 3 段）、`--reference-audio`（同上），提示词可用 `@图1`、`@视频1`、`@音频1` 引用；
  - 支持 `--task-mode generate|edit|extend`（`edit` 视频编辑与 `extend` 续拍延长必须且只能传 1 段 `--reference-video`，自动适配 `720p`/`480p`）；
  - `seedance2.0` 与 `seedance2.5-flash-fixed` 支持 `--first-frame` + `--last-frame` 首尾帧精准控制；`seedance2.0` 与 `seedance2.5` 常规文/图/音频生成最高支持 `1080p` 与 `4k`。
- **Grok Imagine Video 1.5**（`grok-imagine-video-1.5`，`1-15s`）：支持首帧 + `--last-frame` 尾帧、最多 14 张 `--reference-image`（仅传单张首帧时提示词可省略且支持 `1080p`；传尾帧或多参考图最高 `720p`）。
- **Wan 3.0**（`wan-3.0`，`2-30s`，`480p/720p/1080p`）：支持最多 10 张 `--reference-image`、5 段 `--reference-video`、5 段 `--reference-audio`。
- **MAGI-2**（`magi2`，`4-30s`，固定 `1080p` 按次一口价）：支持最多 10 张 `--reference-image`、5 段 `--reference-video`、5 段 `--reference-audio`。
- **MiniMax-H3**（`MiniMax-H3`，`4-30s`，`720p/1080P/2K/4K`，比例 `adaptive/21:9/16:9/4:3/1:1/3:4/9:16`）：仅支持 `application/json` 与公网 HTTP(S) 素材链接（最多 9 图 + 3 视频 + 3 音频且合计 ≤ 12 个，或首尾帧；不可混用，音频不可单独使用）；纯文生 `prompt` 必填（≤ 7000 字符），含媒体时可选；支持 `--use-context-ir`（启用后限 `4-15s`）、`--skill-id`（需开启 `--use-context-ir`）、`--mute-audio`、`--aigc-watermark`，并在轮询时处理 `unknown` 状态与 2 小时 `warning` 提示。[MiniMax-H3 接口文档](https://docs.22codex.xyz/xiaoan-h3-video-api)
- **Muse Video**（`muse-video`，`720p/1080p` 按次计费）：支持最多 10 张 `--reference-image`，自动检测 `muse_status` 防盲目重提。

在**小安工作台**网页端中，`HappyWan`、`xiaoan-sdj` 与 `MiniMax-H3` 均提供「创作模式」切换，并同时支持粘贴公网链接与直接选择本地图片（≤32 MiB）/视频（≤200 MiB）/音频（≤32 MiB）上传：本地文件会通过服务端内存临时回源（支持 HTTP Range，前端与响应均隐藏不暴露、防被当作存储桶、任务结束即销毁）转为上游可访问地址（需通过公网域名访问或配置 `XIAOAN_PUBLIC_BASE_URL`）。命令行直调 `generate_video.py` 时，HappyWan 参考视频和音频与 `MiniMax-H3` / `xiaoan-sdj` 均需传入公网 HTTP(S) 直链（HappyWan 图片支持 `data:image`）。其他通用模型的媒体参数可使用本地文件路径、公网 HTTPS URL 或 Data URL。

```bash
# 多模态参考（图 + 参考视频 + 参考音频）
python3 <skill-dir>/scripts/generate_video.py \
  --model seedance2.5 \
  --prompt "让 @图1 中的主角按照 @视频1 的运镜节奏行走，卡点贴合 @音频1" \
  --reference-image ./character.png \
  --reference-video ./camera_motion.mp4 \
  --reference-audio ./beat.mp3 \
  --seconds 8 \
  --resolution 720p \
  --aspect-ratio 16:9

# Seedance 视频续拍延长 (extend)
python3 <skill-dir>/scripts/generate_video.py \
  --model seedance2.5 \
  --task-mode extend \
  --reference-video ./source.mp4 \
  --prompt "沿用 @视频1 的画面风格与镜头运动，从结尾自然续拍 5 秒" \
  --seconds 5 \
  --resolution 720p
```

脚本会在 `stderr` 实时汇报排队与渲染进度，完成后在 `stdout` 输出结构化任务 JSON 并将 `.mp4` 归档至共享作品目录。

---

## 4. 自有提示词集与 AI 提示词助手 (`scripts/prompt_skill.py`)

工作台内置纯本地明文自有提示词集（初始附带 8 条可自由编辑或清空的中英文生图/视频示例，6 条生图示例均内置 `prompt-covers/` 实拍效果封面图），支持新建/编辑/删除词卡、上传本地封面图、从生图/视频工作台或作品详情一键「存为词卡」，以及 JSON 批量导入导出；并通过命令行脚本或顶部「AI 提示词助手」调用你当前配置的任意对话模型润色或改写提示词：

```bash
# 按创作需求生成或润色生图提示词（使用当前配置的对话模型，或通过 --model 指定）
python3 <skill-dir>/scripts/prompt_skill.py \
  --query "3D 毛绒盲盒小恐龙，柔和摄影棚布光，多角度表情包" \
  --media image

# 生成专业视频镜头运动与光影提示词
python3 <skill-dir>/scripts/prompt_skill.py \
  --query "赛博朋克雨夜霓虹街头滑板少年一镜到底跟拍" \
  --media video

# 基于已有提示词内容定制改写主体或画风
python3 <skill-dir>/scripts/prompt_skill.py \
  --base-prompt "极近景半身人像，年轻女性站在黄昏咖啡馆玻璃窗前" \
  --twist "改为暴雨赛博朋克霓虹街头风格"
```
