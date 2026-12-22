# 小安语音合成与配音功能 (`xiaoan-tts`)

本文档说明小安工作台新增的语音合成与全能配音功能，接口遵循 [xiaoan-tts 文档](https://docs.22codex.xyz/xiaoan-tts)。

## 支持的模型

| 模型 | 场景 | 文本长度限制 | 音色要求 | 参考媒体 | 计费口径 |
| --- | --- | --- | --- | --- | --- |
| `seed-tts-3.0` | 文本朗读 | 1 ~ 10,000 Unicode 码点（emoji 算 1 字） | 必填（50 款官方音色，`voice_id` 字符串） | 严禁传递 `scenario`、`callback_url`、`image_urls`、`audio_urls`、`video_urls` | 按 `ceil(字符数 / 1000)` 档计费 |
| `seed-audio-1.5` | `text-reading` | 1 ~ 300 Unicode 码点 | 必填（`voice_id` 字符串） | 不传媒体字段 | 按输出秒数计费 |
| `seed-audio-1.5` | `omni-dubbing` | 1 ~ 10,000 Unicode 码点 | 可选 | 公网 `image_urls`（≤1）、`audio_urls`（≤6）、`video_urls`（≤1） | 按输出秒数计费（含视频按视频档） |

> 重要：`voice_id` 为 19 位数字 ID，前后端全程使用字符串传递，避免 JS Number 精度丢失；同名音色（如「天津小哥」「猴哥」「活泼女孩」「开朗学长」）通过 `voice_id` 后缀区分。

## 后端实现

- 模块：[xiaoan_tts.py](../skills/xiaoan-image/scripts/xiaoan_tts.py)
  - `build_payload()`：严格校验模型参数，自动剔除 `seed-tts-3.0` 禁止字段，并对 `omni-dubbing` 媒体链接做公网 HTTP(S) 校验（拒绝内网地址）。
  - `submit_task()`：`POST {BASE_URL}/v1/audio/generations`，读取 `data[0].task_id`。
  - `poll_task()`：`GET {BASE_URL}/v1/audio/tasks/{task_id}`，每 3 秒轮询任务状态。
  - `download_audio()`：
    - 若上游返回完整 `http(s)://` 签名直链（如 Cloudflare R2），**原样下载并保留查询参数，且不携带 `Authorization` 头**，防止泄露用户 API Key。
    - 若上游返回相对路径 `/v1/audio/tasks/{task_id}/content`，则拼接 `{BASE_URL}` 并携带 `Authorization: Bearer {API_KEY}` 下载。
  - `AudioJobStore`：按用户工作区目录（`<user_output_dir>/audio/`）隔离存储 `jobs.json` 与音频文件，不保存任何明文 API Key。
- CLI：[generate_audio.py](../skills/xiaoan-image/scripts/generate_audio.py)
- API 路由（[prompt_studio.py](../skills/xiaoan-image/scripts/prompt_studio.py)）：
  - `GET /api/tts/voices`：返回模型列表、50 款 `seed-tts-3.0` 音色及 6 款 `seed-audio-1.5` 常用音色。
  - `GET /api/tts/jobs`：返回当前用户的语音任务记录及保留期倒计时（`expires_at`）。
  - `GET /api/tts/audio?id=<id>[&download=1]`：支持 HTTP Range 拖拽播放与下载，带枚举防护与用户隔离。
  - `POST /api/tts/generate`：提交后台异步语音合成任务（返回 `202`）。
  - `POST /api/tts/jobs/delete`：删除当前用户的指定语音记录及文件。

## 前端实现

- 组件：[AudioStudio.vue](../skills/xiaoan-image/web/src/components/AudioStudio.vue)
- 导航入口：顶部与移动端新增「语音」标签页（`#/audio`），按需懒加载。
- 顶部栏响应式适配：在 [styles.css](../skills/xiaoan-image/web/src/styles.css) 中将 `.ka-navbar` 调整为 `auto minmax(0, 1fr) auto` 三列布局；当窗口宽度处于 `901px–1480px` 时自动切换为两行顶栏（第一行品牌与右侧操作，第二行完整展示全部主导航与工具图标），避免任何菜单项被隐藏、截断或重叠。
- 密钥用途选项扩展：在「设置 → 密钥」与后端校验（`auth_db.py` / `user_workspace.py`）中补齐 `仅语音`（`audio`）、`仅对话`（`chat`）、`图像 + 视频`（`image_video`）与 `全部用途`（`all`）。
- 特性：
  - 模型与场景动态切换（仅在 `seed-audio-1.5` `omni-dubbing` 下展示 `image_urls` / `audio_urls` / `video_urls`）。
  - 实时 Unicode 码点计数与 `seed-tts-3.0` 千字档位预估。
  - 音色搜索与同名 `voice_id` 后缀区分，`seed-audio-1.5` 默认展示常用 6 款并支持展开全部 50 款。
  - 内置 `<audio>` 播放器、自动轮询进度、复用参数、复制链接、下载与删除。

## 单元测试

运行命令：

```bash
cd skills/xiaoan-image/scripts
python -X utf8 -B -m unittest -v test_xiaoan_tts.py
```

覆盖 50 音色完整性与去重、`seed-tts-3.0` 禁传字段与 Unicode 码点限制、`seed-audio-1.5` 参数校验、签名直链不带 Authorization 头下载、相对路径带 Bearer 下载、以及 `AudioJobStore` 端到端流程。
