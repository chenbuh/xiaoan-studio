<p align="center">
  <img src="skills/xiaoan-image/web/public/mascot.png" width="128" style="border-radius: 24px;" alt="小安 IP 形象" />
  <br />
  <img src="skills/xiaoan-image/web/public/logo.png" width="200" alt="小安工作台 Logo" />
</p>

<h1 align="center">小安工作台</h1>

<p align="center">在一个工作台里使用 AI 智能体、异步生图、视频生成和提示词库。</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-v1.1.0-111827" alt="Version v1.1.0" />
  <img src="https://img.shields.io/badge/Vue-3.5-42b883?logo=vuedotjs&logoColor=white" alt="Vue 3.5" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Docker-Multi--Arch-2496ED?logo=docker&logoColor=white" alt="Docker Ready" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-10b981" alt="MIT License" /></a>
</p>

<p align="center">
  <a href="https://github.com/chenbuh/xiaoan-studio">GitHub 仓库</a>
  &nbsp;|&nbsp; <a href="./docs/deploy.md">Docker 部署指南</a>
  &nbsp;|&nbsp; <a href="https://docs.22codex.xyz/">接口文档中心</a>
  &nbsp;|&nbsp; <a href="https://docs.22codex.xyz/xiaoan-seedream">Seedream 接口文档</a>
  &nbsp;|&nbsp; <a href="https://docs.22codex.xyz/async-image">OpenAI 和 Gemini 异步生图文档</a>
  &nbsp;|&nbsp; <a href="https://app.22codex.xyz">获取 API 密钥</a>
</p>

---

## 核心能力

|       | 领域           | 能力说明                                                                                                                               |
| :---: | :------------- | :------------------------------------------------------------------------------------------------------------------------------------- |
|  🤖   | 多智能体工作台 | 内置小安 IP 形象（`mascot.png` / `mascot-avatar.png` / `app-icon.png` / `favicon.ico`）与联网「小安 Agent」，本地模式自动发现并桥接本机 **Codex**、**Claude Code / Claude Desktop**、**Google Antigravity**，同步模型与思考档位 |
| 🏷️ | 作品整理与检索 | 支持**自定义标签**（批量添加/移除、重命名、整标签删除），并把**标签 + 模型 + 时间区间 + 项目 + 收藏 + 媒体类型 + 关键词**组合成一次查询；搜索同时覆盖文件名、提示词、模型与标签名。结果**可解释**：响应逐条列出生效条件与「匹配 / 扫描」数量。作品移动时标签按新旧 id **自动迁移**、删除时自动清理。另提供**相似作品候选**（基于提示词/模型/标签，明确不代表视觉相似） |
| 👥 | 团队协作 | 顶栏「团队」：团队与成员邀请（待接受制），**所有者 / 管理员 / 编辑者 / 查看者**四角色，权限矩阵在**服务端逐接口校验**（非成员一律 403 且不泄露团队是否存在）。共享提示词采用**只追加版本史**——每次编辑记录修改人、时间与**逐字段差异**，「恢复旧版」是新增一个内容等于旧版的新版本，历史永不覆盖；审核历史（审核人 / 意见 / 决定 / 时间）只追加可查 |
| 📈 | 运行与用量分析 | 顶栏「分析」：**成功率、失败率、中断率、取消率分开统计**（进行中不算分母），平均与 P90 耗时，按模型与按天趋势图。用量与费用**只在任务结果里确实带有 `usage` 时展示**，缺失即写「上游未提供」，绝不推算账单。支持 **CSV 导出**，报告同时回传口径说明与参与统计的任务编号，可逐条回到任务中心核对 |
| 🧭 | 可视化创作流程 | 顶栏「创作流程」（`#/flow`）把 **提示词 → 生图 → 挑选 → 转视频 → 归档** 串成一条可见、可续的步骤式创作链：每步保存输入参数并关联真实任务，**步骤状态由任务中心实时派生**（流程不会声称任务未达到的结果），失败可**只重试单步**而不必重跑整条流程；支持批量生图结果网格挑图、把选中作品传下一步、按项目归档，以及**复制流程**与**存为模板**复用参数。中途退出或重启后原样恢复，从第一个待办步骤继续 |
| 📋 | 可靠的任务中心 | 顶栏「任务中心」集中查看**排队中 / 运行中 / 已完成 / 失败 / 已中断 / 已取消**六态任务，展示模型、输入摘要、创建时间、耗时、进度与结果，并按状态、媒体类型、关键词筛选。服务重启后自动把 `queued` / `running` 标为**已中断**并保留上游任务号，绝不擅自重投。按**模型与连接**分别限并发（超限排队而非报错），失败按**错误分类 + 有界指数退避**自动重试，且**上游已受理时禁止自动重试**（避免重复扣费）。取消会真实终止本地生成进程，并尽力调用上游取消接口；上游无此接口时明确告知「本地已停止、远端可能仍在生成」，不伪造成功 |
| 🎨 | 异步生图 | 支持 10 款 OpenAI 模型（含 5 款官渠）、4 款 Gemini 和 4 款 Seedream。支持参考图**本地上传 / 拖拽 / 粘贴**、作品选图与公网链接混排；生成、舞台与归档卡片支持**一键复制 PNG 原图到剪贴板**（内置单次拉取去重、最近 6 张内存缓存与即时复制提示，受限环境自动降级复制链接），并在卡片、视频舞台与检视弹窗统一展示**剩余自动清理倒计时 / 永久保留**标识；OpenAI / Gemini 原生直传本地图，Seedream 在点击生成后使用本项目域名生成一次性临时回源链接（生成结束或报错即销毁）。[模型清单](skills/xiaoan-image/references/models.md) |
| 🎬 | 视频生成 | HappyWan 支持文生视频、首尾帧、多素材参考、视频编辑和延长。支持 `xiaoan-sdj` 全系 5 款（`sdj-2.0` / `2.0-fast` / `2.0-mini` / `2.5` / `2.5-flash`，支持可选「服务端默认」画幅、自定义像素分辨率如 `1280x720`、`content` 多模态数组、高级控制参数 `service_tier`/`execution_expires_after`/`priority`/`output_format`、签名成片直链 `video_url` 与尾帧直链 `last_frame_url` 下载及 `sdj-2.5` 样片升级）及官方 **`MiniMax-H3`**（`720p`/`1080P`/`2K`/`4K`、4–30s、首尾帧与图/视频/音频参考、`use_context_ir` / `skill_id` / `mute_audio` / `aigc_watermark`），也可选择 Seedance 2.5 / 2.0、Grok Video 1.5、Wan 3.0、MAGI-2 和 Muse Video。**支持一键复制视频链接及在预览/检视弹窗截取复制当前画面帧为 PNG**。**所有视频模型的参考图、参考视频、参考音频与首尾帧均支持公网链接与本地文件上传**：本机或浏览器提交后由服务端（`/api/video-relay/` 与 `ephemeral_refs` 内存回源，支持 HTTP Range 分片）自动转为仅对上游可见的隐藏临时公网 URL，前端与历史记录绝不暴露该地址且任务结束即销毁，防止站点被当作公网图床/存储桶。 |
|  📚   | 提示词模板与投稿审核 | **管理员**可直接新增/编辑/删除/批量导入导出提示词模板；**普通用户**支持查看与「投稿模板」（含封面上传/图库选图），由管理员在后台审核通过或驳回（通过后卡片与详情页展示投稿人署名）；内置 **AI 提示词助手**。提示词封面采用**前端预压缩 + 服务端双规格 WebP（480px 瀑布流缩略图 + 1440px 详情图）+ SHA-256 内容去重**，大幅节省存储空间与带宽 |
|  🔒   | 零明文密钥保险箱与后台 | 平台不提供公共密钥，每位用户登录后配置并保存自己的 API Key：服务端采用 **Argon2id + Pepper** 口令哈希与 **AES-256-GCM + HKDF + AAD** 落库加密（严格零 MD5），前端零明文且隔离会话；内置完整 **管理员后台**（`#/admin`）支持开放/邀请码/关闭注册切换、**主站 New API OAuth 2.0 授权登录、实时额度查看与个人 Key 一键加密同步**、独立 **个人资料页**（`#/profile`）、普通用户作品默认 **2 天自动清理（管理员硬豁免永久保留）**、防爬虫防逆向加固 |
|  ⚡   | 部署与版本管理 | 支持管理员通过 GitHub Actions 一键更新；更新前备份用户数据并保留 Docker 持久化数据 |

---

## 界面展示

<table width="100%">
  <tr>
    <td width="50%" align="center">
      <img src="docs/img/studio-agent.png" alt="多引擎 Agent 对话工作台" />
      <br /><sub><strong>多引擎 Agent 台</strong> — 内置联网检索 + 无缝切换 Codex / Claude Code / Antigravity 模型与思考档位</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/img/studio-image.png" alt="全系图像创作工作台" />
      <br /><sub><strong>图像创作台</strong> — OpenAI、Gemini 和 Seedream 异步生图，支持任意比例竖图弹窗完整自适应缩放及卡片悬浮操作栏防遮挡</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/img/studio-video.png" alt="全系视频生成工作台" />
      <br /><sub><strong>视频放映台</strong> — 按所选模型与创作模式按需展示支持的输入控件及动作按钮（`MiniMax-H3`、`xiaoan-sdj` 与 `happywan` 均提供「创作模式」切换，支持公网链接与本地上传隐藏临时回源）</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/img/studio-prompts.png" alt="精选提示词画廊" />
      <br /><sub><strong>提示词模板</strong> — 从历史作品提取提示词，复用模板或通过 AI 提示词助手改写</sub>
    </td>
  </tr>
</table>

---

## 运行小安工作台

在本项目根目录运行 `python skills/xiaoan-image/scripts/prompt_studio.py`，浏览器会打开本机工作台。使用 Docker 时，在同一目录运行 `docker compose up --build -d`，然后打开 `http://127.0.0.1:8765`。切换顶部「Agent / 图片 / 视频 / 语音 / 提示词模板 / 作品归档」视图时会自动通过 URL Hash（如 `#/create`、`#/video`、`#/audio`、`#/prompts`、`#/gallery`）与浏览器本地存储记住当前页面，刷新浏览器后仍保持停留在当前视图。

新增**语音合成与全能配音**功能（`seed-tts-3.0` / `seed-audio-1.5`），支持 50 款官方音色、Unicode 码点实时计数、全能配音多模态参考链接、异步轮询与内置播放器；详见 [docs/xiaoan-tts.md](docs/xiaoan-tts.md)。

首次启动或打开公网地址后，首先进入**初始管理员设置向导**（创建首个管理员账号后，自动将本地历史提示词模板、连接配置与 `outputs/prompt-studio` 中的图片/视频迁入该管理员名下并设为永久保留）；此后普通用户默认可自助注册，管理员可在「管理后台 → 站点与注册」随时切换为邀请码注册或关闭注册。

登录后打开「设置 → 密钥」，填入个人 API Key 并点击「保存」，密钥将经服务端 **AES-256-GCM** 加密存入用户专属保险箱（前端不保留明文）；个人连接的接口地址固定为 `https://app.22codex.xyz`。Seedream 使用 **Seedream官方** 分组。在「图片」里选好模型并提交，工作台会自动查询进度、保存结果并在作品归档展示保留倒计时（普通用户默认保留 2 天，管理员作品硬豁免自动删除）。如需详细的安全密码学与公网部署说明，请阅读 [docs/auth-admin-security.md](docs/auth-admin-security.md)。

## 本仓库与维护信息

本项目由 GitHub 用户 [@chenbuh](https://github.com/chenbuh) 维护，仓库地址为 [chenbuh/xiaoan-studio](https://github.com/chenbuh/xiaoan-studio)。这是在保留原有开源与第三方许可声明基础上的定制版本；请一并阅读仓库中的 [LICENSE](LICENSE) 及 `skills/xiaoan-image/LICENSES/`。

## 从 GitHub 源码部署与更新

服务器需安装 Docker Engine、Docker Compose V2 和 Git。首次部署：

```bash
git clone https://github.com/chenbuh/xiaoan-studio.git
cd xiaoan-studio
cp .env.example .env
# 编辑 .env，设置稳定的 XIAOAN_MASTER_KEY、XIAOAN_PEPPER 等配置
docker compose up -d --build
```

### 管理员一键在线更新

应用内「设置 → 更新」仅对管理员显示。触发后，应用服务端仅向固定的 GitHub Actions `deploy.yml` 工作流发送请求；工作流先构建并推送 `ghcr.io/chenbuh/xiaoan-studio:latest`，再通过 SSH 登录服务器拉取仓库 `main`，执行 `deploy/host-update.sh`。该脚本将 `data/` 和 `.env` 备份并验证归档，然后只执行 `docker compose pull xiaoan-studio` 与 `docker compose up -d --no-deps xiaoan-studio`。它不执行 `down -v`，不删除或重建 `data/`，也不覆盖 `.env`。更新备份存放于 `backups/`，需要额外磁盘空间（约为数据目录大小）。

首次启用需要一次性配置：

1. GitHub 仓库 Settings → Secrets and variables → Actions 添加 `DEPLOY_SSH_HOST`、`DEPLOY_SSH_PORT`、`DEPLOY_SSH_USER`、`DEPLOY_SSH_KEY`、`DEPLOY_SSH_KNOWN_HOSTS`、`DEPLOY_PROJECT_PATH`。SSH 私钥应使用专用部署账户；`KNOWN_HOSTS` 必须是你核实过的服务器主机密钥，工作流启用严格主机密钥校验，不接受未知主机。GHCR 镜像包需设为 Public，或在服务器预先以可读包的凭据登录 `ghcr.io`。
2. 部署目录须是本仓库的 Git checkout，且部署账户可运行 Docker Compose。`data/` 与 `.env` 留在项目目录；工作流仅 `git pull --ff-only origin main`，不会删除未跟踪数据。
3. 在服务器 `.env` 设置 `XIAOAN_UPDATE_REPOSITORY=chenbuh/xiaoan-studio` 和 `XIAOAN_UPDATE_GITHUB_TOKEN`。令牌用 Fine-grained PAT，仅授权该仓库并授予 `Actions: write`；不要把 token、SSH 私钥或服务器密码提交到 GitHub。修改后运行 `docker compose up -d --build` 使容器读取配置。
4. 以管理员登录，在「设置 → 更新」检查版本并提交更新。普通用户、匿名用户在服务端 API 上同样会被拒绝；更新任务在 GitHub Actions 页面查看。

更新失败不会清理用户数据；归档备份可用于人工恢复。若尚未完成在线更新配置，可手动执行 `git pull --ff-only origin main` 后运行 `docker compose up -d --build`。首次使用前建议手动备份 `data/` 与 `.env`。

## RustFS 对象存储（可选）

工作台默认沿用本地媒体目录；配置 `XIAOAN_S3_*` 后，会将生成图片、视频和用户上传参考图按 `users/<user_id>/<相对路径>` 镜像到 RustFS S3 API，并在本地缓存缺失时回读。RustFS 控制台地址（例如 `imag.22codex.xyz`）不是 S3 API 地址；请为 API 配置独立的 HTTPS 域名/反向代理并填写 `XIAOAN_S3_ENDPOINT`。创建私有桶 `xiaoan-media`，给单独的项目 Access Key 仅授予该桶对象的读、写、列举、删除权限，不要使用 root 控制台密码。

Compose 配置 `.env`：`XIAOAN_S3_ENDPOINT`、`XIAOAN_S3_BUCKET`、`XIAOAN_S3_ACCESS_KEY`、`XIAOAN_S3_SECRET_KEY`、可选 `XIAOAN_S3_REGION`。应用数据库仍控制每位用户、图片/视频类别、收藏、豁免和过期时间；后台清理会删除相同租户对象。建议 RustFS 生命周期规则只兜底清理临时前缀（若另有临时对象写入），不要给 `users/` 整体设置固定天数，以免误删管理员或用户永久保留作品。

现有媒体不会自动批量迁移；初次启用后新生成/新上传文件会同步到对象存储。迁移历史作品需先做备份并单独执行带 SHA-256 校验的迁移流程。

## 作为 Agent Skill 挂载给 AI 助手

仓库内置 `skills/xiaoan-image`，可直接挂载给 **Codex**、**Claude Code** 或 **Antigravity**，让 AI 在日常编程与创作对话中直接生图、修图与生成视频。

将本目录的 `skills/xiaoan-image` 挂载到对应助手的技能目录。

或在本机启动桌面工作台后，点击顶部导航栏的 **「AI 配置」**，一键复制专属自动配置文案粘贴给对应智能体即可。不熟悉 CC Switch 配置可参考：[Codex + CC Switch 接入教程](docs/codex-cc-switch.md)。

---

## 命令行直调示例

```bash
# 查看当前密钥已开放的图像 / 视频 / 对话模型
python3 skills/xiaoan-image/scripts/generate.py --list-models

# OpenAI 官渠和 Gemini 原生接口使用同一条 CLI 命令
python3 skills/xiaoan-image/scripts/generate.py --model '[官渠]gpt-image-2.6-flare' --prompt "窗边的绿植" --size 1024x1024
python3 skills/xiaoan-image/scripts/generate.py --model gemini-3-pro-image-preview --prompt "窗边的绿植"
# gemini-nano-banana-3 单独支持 8K 清晰度档位
python3 skills/xiaoan-image/scripts/generate.py --model gemini-nano-banana-3 --prompt "窗边的绿植" --size 8K

# Seedream 异步文生图
python3 skills/xiaoan-image/scripts/generate.py \
  --model seedream-5.5 \
  --prompt "夏日溪边戴草帽的小橘猫钓鱼，治愈系插画" \
  --size 1K \
  --count 2

# HappyWan 异步文生视频
python3 skills/xiaoan-image/scripts/generate_video.py --model happywan --prompt "白鹭从芦苇丛中飞起，镜头缓慢跟随" --resolution 720p --seconds 5

# xiaoan-sdj 480p 样片生成与 1080p 正片升级（sdj-2.5）
python3 skills/xiaoan-image/scripts/generate_video.py --model sdj-2.5 --prompt "金色沙漠日落，镜头推进" --resolution 480p --aspect-ratio 16:9 --seconds 5 --draft
python3 skills/xiaoan-image/scripts/generate_video.py --model sdj-2.5 --draft-task-id <样片任务ID> --resolution 1080p

# MiniMax-H3 官方异步视频生成（纯 JSON + 公网链接）
python3 skills/xiaoan-image/scripts/generate_video.py --model MiniMax-H3 --prompt "霓虹雨夜街头漫步" --resolution 1080P --aspect-ratio 16:9 --seconds 6 --use-context-ir --aigc-watermark

# Grok 视频
python3 skills/xiaoan-image/scripts/generate_video.py \
  --model grok-imagine-video-1.5 \
  --prompt "海面金色日出，海鸥掠过波光浪花，镜头缓慢推进" \
  --seconds 6 \
  --resolution 720p \
  --aspect-ratio 16:9
```

---

## 网络与 TLS 兼容性说明

- 针对 Windows / OpenSSL 3.x 环境及代理或边缘网关偶发的 `[SSL: UNEXPECTED_EOF_WHILE_READING]` 与 `[WinError 10054]` 连接中断问题，所有生图、生视频、提示词及目录请求均已启用 `ssl.OP_IGNORE_UNEXPECTED_EOF` 与 `Connection: close`。
- 生图与视频接口底层的 `seedream._ResilientHTTPSConnection` 会在 **HTTP 请求体发出之前** 对瞬断的 TCP/TLS 握手自动重试（最多 3 次；证书校验错误不重试），既避免偶发握手失败，又严格保证不会重复提交付费任务。

---

## 相关链接与开源协议

- 接口文档中心：<https://docs.22codex.xyz/>
- GitHub 源码仓库：[chenbuh/xiaoan-studio](https://github.com/chenbuh/xiaoan-studio)
- Docker 部署与运维说明：[docs/deploy.md](docs/deploy.md)
- 多用户安全、加密保险箱与管理后台架构：[docs/auth-admin-security.md](docs/auth-admin-security.md)
- 主站 OAuth 2.0 授权登录、额度/Key 同步与个人资料说明：[docs/oauth-newapi-and-profile.md](docs/oauth-newapi-and-profile.md)
- 接口控制台：<https://app.22codex.xyz>
- Seedream 接口文档：<https://docs.22codex.xyz/xiaoan-seedream>
- 安全反馈说明：[SECURITY.md](SECURITY.md)
- 开源协议：[MIT License](LICENSE)
