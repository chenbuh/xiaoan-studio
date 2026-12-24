# 多用户认证、零明文服务端密钥保险箱与管理员后台架构（V4）

本文档说明小安工作台（XiaoAn Studio）公网多用户部署下的账号认证、加密密钥存储、提示词投稿审核、作品保留与自动清理、防爬虫/防逆向加固及 Docker 部署配置。

---

## 1. 核心安全原则

1. **零公共密钥**：平台不提供公共/福利 API Key，所有登录用户各自配置并加密保存自己的服务连接与密钥，彼此 workspace 与连接配置完全隔离。
2. **前端零明文与零弱哈希**：
   - 前端不在源码、`localStorage` 或 `IndexedDB` 中持久化任何 API Key 明文；所有接口响应仅返回掩码（`key_hint`）与配置状态（`key_configured`）。
   - 全栈严禁使用 MD5、SHA-1 等弱哈希算法存储口令、派生密钥或生成内部标识（已全量收敛至 SHA-256 / Argon2id / scrypt / HKDF-SHA256）。
3. **管理员硬豁免（Hard Exemption）**：管理员资产在数据库策略与清理执行逻辑两层永久豁免自动清理，即使管理员误触清理或修改策略参数，管理员的图片、视频与提示词也不会被自动删除，仅支持管理员本人手动删除。

---

## 2. 密码学与服务端加密保险箱

相关实现位于 [`skills/xiaoan-image/scripts/security_crypto.py`](../skills/xiaoan-image/scripts/security_crypto.py)。

| 场景 | 算法与参数 | 说明 |
| --- | --- | --- |
| 用户密码哈希 | **Argon2id**（64 MiB `memory_cost=65536`、`time_cost=3`、`parallelism=2`）+ Server Pepper | 密码先经由 `XIAOAN_PEPPER` / `.pepper.key` 的 HMAC-SHA256 域分离预绑定，再进入 Argon2id；当运行环境缺少 `argon2-cffi` 时自动降级至 **scrypt**（`N=32768, r=8, p=1`） |
| API Key 落库 | **AES-256-GCM** + **HKDF-SHA256** + **AAD** | 每个连接通过独立 16 字节随机盐 + HKDF-SHA256 从 `XIAOAN_MASTER_KEY` / `.master.key` 派生数据加密密钥（DEK），并使用 `user_id:connection_id` 作为 AAD 绑定，防跨用户密文替换与篡改，密文格式为 `v1:<base64url>` |
| 会话与验证码令牌 | **HMAC-SHA256** | Session Token、CSRF Token 与图形验证码答案均不存明文，仅在服务端比对 HMAC-SHA256 摘要（使用 `hmac.compare_digest` 防计时侧信道） |

---

## 3. 账号体系、注册模式与旧数据自动迁移

相关实现位于 [`skills/xiaoan-image/scripts/auth_db.py`](../skills/xiaoan-image/scripts/auth_db.py) 与 [`skills/xiaoan-image/scripts/user_workspace.py`](../skills/xiaoan-image/scripts/user_workspace.py)。

1. **首次管理员初始化与迁移**：
   - 当数据库 `users` 表为空时，界面弹出管理员初始化向导（或通过环境变量 `XIAOAN_ADMIN_USER` / `XIAOAN_ADMIN_PASS` 自动引导）。
   - 创建首个管理员时，自动把本地遗留的提示词模板、连接配置与 `outputs/prompt-studio` 中的历史图片/视频迁移至该管理员名下，且所有迁移作品均标记为永久保留（`keep_forever = 1`、`exempt_cleanup = 1`）。
2. **注册模式实时切换**：
   - 默认模式为 `open`（开放自助注册 + 算术图形验证码）。
   - 管理员可在管理后台「站点与注册」随时切换为 `invite`（仅允许有效邀请码注册，支持设置最大使用次数、有效期和手动停用）或 `closed`（关闭新用户注册）。
   - **并发上限独立配置**：普通用户受 `max_user_concurrency`（1–16，同时作用于总并发/同模型/同连接）限制；管理员使用独立且可持久化的 `max_job_concurrency`（总并发，默认 4）、`max_model_concurrency`（同模型，默认 2）、`max_connection_concurrency`（同连接，默认 2），范围均为 `1–64`，保存后实时刷新各工作区。
3. **账号安全自管理**：
   - 用户可在「个人资料」（`#/profile`）或设置弹窗编辑昵称/简介/邮箱/头像、补设或修改登录密码（校验后除当前会话外其余设备全部吊销）、绑定/解绑主站 New API OAuth 2.0 账号（含查看主站实时额度与一键加密同步自有 API Key，详见 [docs/oauth-newapi-and-profile.md](oauth-newapi-and-profile.md)）、查看活跃会话并踢出其他设备或安全退出。

---

## 4. 提示词模板权限与投稿审核流程

- **管理员权限**：可直接新增、编辑、删除、批量导入（`/api/prompts/import`）和导出（`/api/prompts/export`）公共提示词模板。
- **普通用户权限**：直接调用写入/更新/删除接口会返回 `403 Forbidden`；普通用户可通过页面上的「投稿模板」弹窗（`PromptSubmissionModal`）提交标题、分类、模型、提示词与封面图片（本地上传或引用自己图库中的图片）。
- **审核流**：
  1. 投稿进入 `prompt_submissions` 表（状态 `pending`），封面暂存于 `data/submissions/`。
  2. 管理员在管理后台「提示词审核」查看预览并选择**通过**（可选微调字段、写入正式提示词库 `Library` 并清理暂存封面）或**驳回**（填写驳回原因）。审核通过后，词条卡片与详情弹窗会向所有登录用户展示真实投稿人署名（`author`）；管理员直接新建的词条也会自动记录当前管理员署名。
  3. 投稿人在「我的投稿」中可实时查看状态、撤回待审申请或基于驳回意见修改后重新提交。

- **封面双规格 WebP 压缩与去重存储（[cover_optimizer.py](../skills/xiaoan-image/scripts/cover_optimizer.py)）**：
  - 前端上传封面时先经 Canvas 等比预压缩为 WebP（最长边 `<= 1440px`；GIF 保留动图），服务端再由 Pillow 自动纠正 EXIF 旋转、剥离元数据并生成 **480px 瀑布流缩略图（`?variant=thumb`）** 与 **1440px 详情高清 WebP（`quality=82`）**，待审投稿封面同步压缩落盘。
  - 正式词库封面按内容 SHA-256 哈希落盘于 `prompt-covers/blobs/` 实现引用计数去重与回收；管理员可在「管理后台 → 保留与清理」一键压缩优化历史存量原图封面。

---

## 5. 作品自动保留与管理员硬豁免

- **默认保留期限**：普通用户生成的图片与视频默认各保留 **2 天**（可在管理后台「保留与清理」统一修改，也可针对单个用户单独覆盖保留天数或开启豁免）。
- **单条置顶保护**：用户或管理员可将特定作品标记为永久保留（`keep_forever`），自动清理时会跳过该作品。
- **管理员双层硬豁免**：清理 SQL 查询条件强制限定 `u.role != 'admin' AND u.exempt_cleanup = 0 AND m.keep_forever = 0`，Python 执行层再次复核角色，确保任何自动或手动全局清理任务**绝不删除管理员账号的作品**。
- **后台清理工具**：后台守护线程 `RetentionWorker` 按配置间隔（默认 60 分钟）自动执行过期清理，管理后台同时提供 **Dry-Run 预览清理** 与 **立即执行** 按钮，并保留 `cleanup_logs` 审计记录。

---

## 6. 防逆向与防爬虫加固

1. **会话与请求校验**：
   - 会话令牌下发在 `HttpOnly`、`SameSite=Lax`（HTTPS 代理下自动附带 `Secure`）的 Cookie 中，前端 JS 无法读取。
   - 写操作与受保护接口校验 `X-CSRF-Token`、`Origin` / `Sec-Fetch-Site` 同源校验，以及 `X-Request-Timestamp`（默认允许 300 秒窗口，防止抓包重放）。
2. **验证码、限流与防爆破**：
   - 算术图形验证码以无明文答案的 SVG 位移旋转文本下发，**一次一密（验证无论成功或失败均立即作废）**，有效阻断暴力枚举与 OCR 批量破解。
   - 登录连续失败触发算术验证码及按 IP / 账号的滑动窗口退避锁定。
3. **爬虫与扫描器拦截**：
   - 内置 `/robots.txt` 返回 `Disallow: /`，所有响应统一附带 `X-Robots-Tag: noindex, nofollow, noarchive`、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer` 与严格的 `Content-Security-Policy`。
   - 对 `/.env`、`/.git`、`*.db`、`*.key`、`/wp-admin`、`/phpinfo` 等扫描路径直接拦截并返回 `403`。
4. **前端构建剥离**：
   - [`skills/xiaoan-image/web/vite.config.ts`](../skills/xiaoan-image/web/vite.config.ts) 强制关闭 `sourcemap`，生产构建剥离 `console` 与 `debugger`。
5. **登录后严格多租户隔离与反枚举防线**：
   - **工作区强制隔离**：所有登录用户在 `GET /api/gallery`、`GET /api/gallery/image`、`POST /api/gallery/*`、`GET/POST /api/connections*`、`GET/POST /api/jobs*`、`GET/POST /api/agent/sessions*`、`GET/POST /api/prompts/submissions*` 上均由服务端根据 HttpOnly Session 强绑定 `session["user"]["id"]`，跨用户资源访问返回 `404` / `400`。
   - **宿主机 CLI 权限收敛**：普通用户与公网反代托管工作台禁用本机 CLI（`codex` / `claude` / `agy`）探测、路径修改、安装与执行，`GET /api/agent/runtimes` 仅返回内置 `小安 Agent`，防止普通用户探测或调用宿主机命令。
   - **路径与缓存防泄露**：任务返回中的宿主机绝对路径 `output` 自动脱敏为仅文件名；已审核通过的提示词模板与详情向登录用户展示完整投稿人署名（未通过/待审投稿及个人作品/密钥/对话仍严格按账号隔离）；未登录 `/api/auth/status` 不暴露单账号锁定状态以防账号枚举；私有原图响应（`/api/gallery/image`）保持 `Cache-Control: private, no-store, max-age=0` 与 `Vary: Cookie` 禁止代理缓存串图，缩略图（`/api/gallery/thumb`）与提示词封面使用 `Cache-Control: private, max-age=86400` + `Vary: Cookie` 减少跨境重复拉取；前端生成舞台、Agent 引用缩略图与详情参考图列表统一优先加载 WebP 缩略图（`960px / 720px / 240px`），放大查看弹窗（Lightbox）先瞬开 `960px` WebP 预览并在后台静默加载高清原图无缝切换（附带「高清原图加载中…」状态提示）；Nginx 对媒体接口单独放宽限流（`600r/m`, `burst 120`）并启用缓冲；媒体文件及投稿封面解析拒绝符号链接并校验防 SSRF 重定向与自反弹。
   - **登录后异常枚举熔断**：同一登录账号在 `/api/gallery/image`、`/api/jobs/*`、`/api/agent/sessions/*`、`/api/prompts/submissions/cover` 或越权 `/api/admin/*` 上连续触发 25 次未命中/越权时自动熔断并返回 `429 Too Many Requests`，同时记录 `security.enum_blocked` 审计日志；针对 `/api/public-ref/` 无效枚举、`/api/prompts`、`/api/download-remote`、`/api/gallery/archive` 以及 OAuth 回调与主站额度/密钥同步接口（`/api/auth/oauth/callback`、`/api/user/newapi/quota?refresh=1`、`/api/user/newapi/tokens`、`/api/user/newapi/tokens/import`）均实施独立滑动窗口限流；跨站 API GET（`Sec-Fetch-Site: cross-site`）与常见漏洞扫描/爬虫 UA 统一返回 `403`。

---

## 7. 公网 Docker 部署与环境变量

可直接使用根目录 [`Dockerfile`](../Dockerfile)、[`docker-compose.yml`](../docker-compose.yml) 与 [`deploy/docker-entrypoint-presets.sh`](../deploy/docker-entrypoint-presets.sh) 部署（内置 Nginx 隐藏版本头、拦截扫描探针、屏蔽常见恶意爬虫 UA，并对 `/api/auth/` 与 `/api/` 施加连接速率限制，后端服务绑定回环 `127.0.0.1:8766`）。

常用环境变量（参考 [`.env.example`](../.env.example)）：

| 变量名 | 用途 |
| --- | --- |
| `XIAOAN_DATA_DIR` | SQLite、主密钥文件与用户作品持久化目录（默认 `/app/data`） |
| `XIAOAN_TRUST_PROXY` | 设为 `1` 时信任反代传入的 `X-Forwarded-For` / `X-Forwarded-Proto` |
| `XIAOAN_MASTER_KEY` | 服务端主密钥（建议 32 字节 Base64URL/Hex；未配置时自动生成于 `.master.key`） |
| `XIAOAN_PEPPER` | 口令预绑定 Pepper 密钥（未配置时自动生成于 `.pepper.key`） |
| `XIAOAN_PUBLIC_BASE_URL` | 对外公网访问基址，用于生成视频/图床参考代理公开地址 |
| `XIAOAN_S3_ENDPOINT` / `XIAOAN_S3_BUCKET` | RustFS 的 S3 API HTTPS 端点与私有媒体桶 |
| `XIAOAN_S3_ACCESS_KEY` / `XIAOAN_S3_SECRET_KEY` / `XIAOAN_S3_REGION` | 项目专用最小权限对象存储凭据与区域 |
| `XIAOAN_ADMIN_USER` / `XIAOAN_ADMIN_PASS` | 可选的无交互初始管理员预设账号密码 |
