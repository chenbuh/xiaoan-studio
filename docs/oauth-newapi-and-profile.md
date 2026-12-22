# 主站 New API OAuth 2.0 授权登录、额度/Key 同步与独立个人资料架构

本文档说明如何通过**主站同域旁挂轻量 OAuth 2.0 授权服务（`xiaoan-oauth-idp`）**，在不修改主站 New API 源码的前提下，实现小安工作台（XiaoAn Studio）的标准 OAuth 2.0 授权登录、主站实时额度查看、用户自有 Key 加密拉取及独立个人资料页（`#/profile`）。

---

## 1. 整体架构（主站零侵入）

```
浏览器 ──▶ https://app.22codex.xyz/        ──▶ 主站 New API（无需任何改动）
       └─▶ https://app.22codex.xyz/oauth2/ ──▶ Nginx 反代 ──▶ 127.0.0.1:8780 (xiaoan-oauth-idp)

小安工作台 ◀── OAuth2 + PKCE(S256) / HTTPS直连 ──▶ https://app.22codex.xyz/oauth2/*
```

- **标准协议**：工作台实现完整的 RFC 6749 Authorization Code + RFC 7636 PKCE（`S256`）客户端，强制 `state` 服务端+`HttpOnly` Cookie 双重防 CSRF 校验，无 MD5/SHA-1。
- **新版 New API 同源桥接授权**：新版 New API 的刷新 Cookie（`new_api_refresh`）限定 `Path=/api/user/auth`、`SameSite=Strict`，`/oauth2/authorize` 不直接收 Cookie；`/oauth2/authorize` 与主站同源加载外部脚本 `/oauth2/authorize.js`（满足 CSP `default-src 'self'`），同源请求 `POST /api/user/auth/refresh` 获取当前账号信息与短期 `access_token`（未登录时直接引导新标签打开 `/sign-in` 登录后重试，避免跳转到 SPA 不存在的 `/oauth2/authorize` 前端路由引发 404）；提交授权时强制校验 `xiaoan_oauth_consent` 双重防 CSRF Cookie，并由 IdP 服务端用该 `access_token` 二次向内网校验 `/api/user/self` 真实身份与换取 `/api/user/token`。
- **前端零明文与旁挂安全响应头**：主站 `sk-` 密钥由工作台后端带着 `X-OAuth-Client-Secret` 与用户 OAuth Token 直接向主站旁挂服务拉取并写入用户自己的 `user_connections` 表（**AES-256-GCM + HKDF-SHA256 + `user_id:conn_id` AAD 加密**），浏览器网络抓包与前端存储全程无明文密钥。旁挂服务（`xiaoan-oauth-idp`）统一发送 `Referrer-Policy: no-referrer`、`X-Content-Type-Options: nosniff` 与 `X-Robots-Tag: noindex, nofollow, noarchive`，并对 `/oauth2/authorize`、`/oauth2/token`、`/oauth2/tokens/reveal` 与 `/oauth2/userinfo|quota|tokens` 按真实客户端 IP 施加滑动窗口限流（超限返回 `429`）。

---

### 首次登录与账号绑定

已绑定的主站账号直接进入原工作台。首次授权后，用户选择「绑定已有账号」验证工作台密码，或选择「注册新账号」并在注册成功时完成绑定。不会按同名账号或邮箱自动合并。

- 开启快捷注册后，用户可确认使用主站资料建号。关闭快捷注册仍可按站点设置用账号密码注册。仅 OAuth 登录模式隐藏账号密码注册。
- 关闭自助注册后只能绑定已有账号。验证码、邀请码要求对两种注册方式均有效。
- 待绑定的授权加密保存在工作台，最长有效 10 分钟。可刷新继续、取消或重新发起授权。令牌不会出现在回跳地址中。

## 2. 主站服务器旁挂部署步骤（`deploy/oauth-idp/`）

将仓库内的 [`deploy/oauth-idp/`](../deploy/oauth-idp/) 目录复制到你的主站服务器（如 `/opt/xiaoan-oauth-idp`）：

1. 复制 `.env.example` 为 `.env` 并修改：
   - `NEWAPI_INTERNAL_URL=http://127.0.0.1:3000`（主站服务器本机跑 New API 的端口）
   - `NEWAPI_PUBLIC_URL=https://app.22codex.xyz`
   - `OAUTH_CLIENT_ID=xiaoan-studio`
   - `OAUTH_CLIENT_SECRET=<随机 32+ 位高强度密钥>`
   - `OAUTH_ALLOWED_REDIRECT_URIS=https://<你的工作台域名>/api/auth/oauth/callback`
2. 启动容器：
   ```bash
   cd /opt/xiaoan-oauth-idp
   docker compose up --build -d
   ```
3. 在 `app.22codex.xyz` 的 Nginx 站点配置（位于 `location /` 之前）加入 [`nginx-oauth2.conf.example`](../deploy/oauth-idp/nginx-oauth2.conf.example) 的反代规则并重载 Nginx。
   - **宝塔面板环境说明**：可在站点配置引用的 `extension/<站点名>/oauth2-idp.conf` 中直接放入上述 `location ^~ /oauth2/` 片段实现无侵入挂载；若主站采用蓝绿部署（如 `upstream newapi_main` 指向动态容器端口），可新增仅监听本机回环的 `127.0.0.1:3099 -> http://newapi_main` server 块，并将 `NEWAPI_INTERNAL_URL` 指向 `http://127.0.0.1:3099`，随蓝绿切换自动生效。

---

## 3. 工作台后台启用配置

1. 用管理员账号登录小安工作台，进入 **「管理后台 → 站点与注册」**；
2. 找到 **「主站 New API OAuth 2.0 授权登录与密钥同步」** 卡片：
   - 勾选 **启用 OAuth 登录**；
   - **主站 OAuth 基础地址** 填 `https://app.22codex.xyz/oauth2`；
   - 填入与主站 `.env` 一致的 `Client ID` 和 `Client Secret`（服务端自动以 AES-256-GCM 加密保存）；
   - 按需勾选「允许首次 OAuth 登录用主站资料快捷注册并绑定」、「允许拉取并同步用户主站 Key」以及「仅允许主站 OAuth 登录」；
   - 点击 **保存 OAuth 配置** 后，登录页即自动展示 OAuth 授权按钮。

---

## 4. 独立个人资料页（`#/profile`）

- 点击顶部导航栏右上角头像/昵称或实时余额徽章即可进入 `#/profile`（支持浏览器刷新保持页面）：
  1. **个人档案**：上传头像（自动压缩为 `256×256` WebP）、设置展示昵称（提示词投稿通过后卡片优先显示该昵称）、个人简介、联系邮箱。
  2. **主站账号与额度**：绑定/解绑主站 OAuth（纯 OAuth 账号解绑前必须先设本地密码防锁死）、实时刷新剩余/已用额度（USD + 人民币换算）、跳转主站充值；支持列出自己在主站创建的全部 Key 名称/分组/状态/剩余额度并单条或一键同步全部启用中的 Key 到个人加密保险箱。
  3. **创作统计**：个人图/视频数、配额进度条、保留策略说明与提示词投稿统计。
  4. **账号安全与设备管理**：补设/修改本地密码（修改后自动下线其他设备）、踢出指定设备或安全退出。

---

## 5. 常见问题：未绑定账号首次登录与 Cookie 兼容性

- **未绑定账号如何登录**：点击「使用小安主站账号登录」并完成主站授权后，系统会跳回工作台 `/#/agent?oauth_link=1` 并弹出 **「绑定工作台账号」** 引导卡片（待绑定票据 `xiaoan_oauth_link` 有效期 **10 分钟**），用户可选择：
  - **绑定已有账号**：输入工作台现有用户名和密码完成绑定并登录；
  - **注册新账号**：在开放/邀请码注册模式下新建工作台账号（开启「允许首次 OAuth 登录用主站资料快捷注册并绑定」时可直接使用主站资料快捷注册）。
- **出现「绑定请求已过期，请重新使用主站登录。」的常见原因**：
  1. **浏览器缓存了旧版前端 JS**（旧版将所有 `oauth_link` 异常统一显示为“已过期”），请强制刷新（`Ctrl + F5`）或清理站点缓存后重试；
  2. **待绑定票据超过 10 分钟（`OAUTH_LINK_TTL = 600s`）**，重新点击「使用小安主站账号登录」即可；
  3. **同域 Cookie 解析异常**：服务端 `prompt_studio.py` 已改用安全分号拆分（`_read_cookie`）读取 `xiaoan_session`、`xiaoan_oauth_link` 与 `xiaoan_oauth_state`，避免父域 `22codex.xyz` 上的其他异常 Cookie 触发 `SimpleCookie` 报错而丢弃绑定票据。
