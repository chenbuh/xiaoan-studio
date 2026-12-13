# 小安工作台部署与自动更新指南

本文档提供 **复制发给 AI 自动部署**、**一行命令交互式部署/更新**、**1Panel 面板编排与反代配置** 以及 **本机多智能体联动部署** 四种上手方式。

---

本地定制版请在本项目根目录运行 `docker compose up --build -d` 或 `python skills/xiaoan-image/scripts/prompt_studio.py`。下文以 GitHub 远程脚本及 GHCR 镜像安装的示例对应上游发行版。

## 一、复制文案发给 AI 一键部署（最省心）

如果你正在使用 **Antigravity / Claude Code / Codex / Cursor / 宝塔或 1Panel 助手**，直接复制对应场景的提示词发给 AI，AI 会自动帮你完成安装、启动与反代检查。

### 1. 发给 AI：在 Linux 服务器 / 1Panel 上部署（Docker 容器版）

```text
请帮我在当前服务器上部署「小安工作台」，不要影响现有的任何容器或站点：
1. 创建目录 /opt/xiaoan-studio（如果我指定了其他目录则以我指定的为准），拉取官方多架构镜像 ghcr.io/yukkcat/xiaoan-studio:latest。
2. 直接执行官方无交互安装命令（若 8765 端口已被占用则自动换一个空闲端口，绑定 127.0.0.1 供反代使用）：
   curl -fsSL https://raw.githubusercontent.com/yukkcat/xiaoan-studio/main/deploy/install.sh | bash -s -- install --mode docker --install-dir /opt/xiaoan-studio --port 8765 --bind 127.0.0.1 --non-interactive
3. 如果服务器上有 OpenResty / Nginx / 1Panel 站点反代，请将自定义域名反向代理到 http://127.0.0.1:8765，并务必设置 proxy_read_timeout 600s; 和 proxy_send_timeout 600s; 防止高分辨率生图或长思考超过 60 秒断连。
4. 验证容器健康运行并告诉我最终访问地址与一键更新命令。
```

### 2. 发给 AI：在自己个人电脑（macOS / Windows / Linux）部署并联动 CLI 智能体

> **安全边界提醒**：本地 Python 模式会直接桥接本机 `Codex / Claude Code / Antigravity` 命令行（具备本机文件读写与命令执行权限），**仅限在个人电脑 `127.0.0.1` 本机回环自用**，严禁通过反向代理或内网穿透暴露到公网；公网服务器部署请一律使用上方第一种 **Docker 容器版**。

```text
请帮我在当前个人电脑上部署并启动「小安工作台」桌面联动版，并遵守以下安全约束：
- 先向我列出将要创建的目录、软链路径与启动命令，经我确认后再执行，全程不使用 sudo 或管理员提权；
- 仅绑定本机回环地址 127.0.0.1:8765 供本机浏览器访问，严禁绑定 0.0.0.0 或配置公网反代/内网穿透（若当前为远程服务器，请停止并改用 Docker 容器版）。

步骤：
1. 将 https://github.com/yukkcat/xiaoan-studio.git 克隆到 ~/xiaoan-studio（若已存在则先确认后 git pull 更新）。
2. 按需将 ~/xiaoan-studio/skills/xiaoan-image 软链或同步到本机已安装的智能体技能目录（~/.codex/skills/xiaoan-image、~/.claude/skills/xiaoan-image、~/.gemini/antigravity/skills/xiaoan-image）。
3. 启动本地服务：python3 ~/xiaoan-studio/skills/xiaoan-image/scripts/prompt_studio.py --host 127.0.0.1 --port 8765
4. 确认 http://127.0.0.1:8765/api/health 返回正常后告诉我本机访问链接。
```

---

## 二、一行命令交互式安装与一键更新

宿主机只需安装 `curl` 与 `Docker`（本机桌面模式只需 `git` 与 `Python 3.10+`），执行下面同一条命令即可唤起中文交互菜单：

```bash
curl -fsSL https://raw.githubusercontent.com/yukkcat/xiaoan-studio/main/deploy/install.sh | bash
```

菜单内可通过数字直接选择：
- **`1` 一键安装部署（Docker 容器版）**：交互确认安装目录、监听端口、绑定范围与镜像地址，30 秒内完成拉取与自检。
- **`2` 一键安装启动（本机 Python 完整版）**：自动克隆代码、挂载 `Codex / Claude Code / Antigravity` 技能并后台启动。
- **`3` 一键无缝更新至最新版**：自动识别已有安装目录，拉取最新镜像重建容器或更新代码，**保留全部配置与本地数据**。

也可以在脚本或定时任务中直接调用无交互更新命令：

```bash
curl -fsSL https://raw.githubusercontent.com/yukkcat/xiaoan-studio/main/deploy/install.sh \
  | bash -s -- update --install-dir /opt/xiaoan-studio --non-interactive
```

---

## 三、1Panel 面板手动部署与反向代理要点

如果你习惯直接在 **1Panel 面板** 图形界面操作，只需两步：

### 第一步：创建编排（容器 -> 编排 -> 创建编排）

例如目录填 `/AI/studio`，粘贴以下 `docker-compose.yml`：

```yaml
services:
  xiaoan-studio:
    image: ghcr.io/yukkcat/xiaoan-studio:latest
    container_name: xiaoan-studio
    ports:
      - "127.0.0.1:8765:80"
    restart: unless-stopped
    # 可选：服务端内置多组免费体验密钥（真实 sk-... 仅保留在容器内存代付，前端 F12 零泄露）
    # environment:
    #   KLONG_BASE_URL: "https://app.22codex.xyz"
    #   KLONG_PRESET_RPM: "15"                   # 福利通道每访客 IP 每分钟 POST 请求上限
    #   KLONG_PRESET_CONCURRENCY: "2"            # 福利通道单批生图最大并发数
    #   KLONG_PRESET_1_NAME: "官方对话 Agent"
    #   KLONG_PRESET_1_KEY: "sk-xxxxxx"
    #   KLONG_PRESET_2_NAME: "Seedream 生图"
    #   KLONG_PRESET_2_KEY: "sk-yyyyyy"
    #   KLONG_PRESET_2_MODELS: "seedream-*"     # 可选：支持通配符过滤只开放指定模型
    #   KLONG_PRESET_3_NAME: "官方视频 Muse"
    #   KLONG_PRESET_3_KEY: "sk-zzzzzz"
    #   KLONG_PRESET_3_MODELS: "muse-video"
```

> 说明：
> 1. **访客自有密钥零落盘隔离**：每位访问者自行添加的 API Key 通过浏览器不可导出 AES-GCM 密钥加密保存在其个人浏览器的 IndexedDB 中，多人同时访问物理隔离；且系统**自动优先调用访客自有密钥**（不限速、全并发），未覆盖的模型自动回退到内置福利通道。
> 2. **内置福利通道零泄露代付**：通过 `KLONG_PRESET_1..20_*` 注入的内置密钥由容器内 Nginx 反向代理自动补全鉴权头并附带单 IP 速率限制与防跨站校验，前端永远拿不到明文 `sk-...`。

### 第二步：创建反向代理网站并调大超时（关键！）

1. 在 **1Panel -> 网站 -> 创建网站 -> 反向代理** 中：
   - 主域名填你的域名（例如 `studio.example.com`）
   - 代理地址填 `http://127.0.0.1:8765`
2. 创建完成后，进入该网站 **配置 -> 反向代理 -> 配置文件（或高级设置）**，将超时从默认的 `60s` 调至 **`600s`（10 分钟）**：

```nginx
proxy_connect_timeout 60s;
proxy_send_timeout 600s;
proxy_read_timeout 600s;
```

> 为什么要调成 `600s`？OpenResty / Nginx 默认 `proxy_read_timeout` 为 `60s`；当浏览器通过网关请求高分辨率 4K 生图、GIF 多帧动图或深度思考模型超过 60 秒时，保持 `600s` 可彻底避免连接被网关提前断开（如果你自己的 API 网关也由 OpenResty 反代，建议同样将该网关站点的 `proxy_read_timeout` 设为 `600s`）。

### 第三步：生图本地参考图与 Seedream 临时回源域名配置（可选）

- 工作台生图页的 **OpenAI / Gemini** 模型可原生直传本地图片，无需额外配置。
- **Seedream** 模型在公网部署时支持通过内置 `seedream_ref_relay`（容器内 `127.0.0.1:8766`）自动生成一次性的临时回源链接（`https://<你的域名>/api/public-ref/<token>.<ext>`）：
  - 仅在用户点击「立即生成」后由服务端生成，不返回给浏览器且无法作为公开图床使用；上游报错或任务结束即自动销毁。
  - 请确保外层反代正确透传 `Host` 与 `X-Forwarded-Proto https` 请求头（1Panel 默认反代均自动携带），也可在容器环境变量显式指定 `XIAOAN_PUBLIC_BASE_URL: "https://studio.example.com"`（可选 `KLONG_PUBLIC_REF_TTL: "300"` 调整 30–600 秒有效期）。

---

## 四、本机桌面模式的一键自动更新

使用本机 Python 模式启动时，工作台内置了热更新中心：
1. 每 12 小时自动静默检查 `yukkcat/xiaoan-studio` 最新版本标签；发现新版时左上角版本号旁会亮起 **「可更新」** 徽标。
2. 点击右上角密钥胶囊进入 **设置 -> 更新 -> 一键更新**，工作台会自动下载最新发行包、校验完整性、同步更新本机 Skill 副本并自动平滑重启，不会触碰你已保存的 API Key 与本地作品库。
