"""Unified Xiaoan Creative Agent: real-time SSE streaming, thinking extraction, cancelable turns, tool calling, and auto-titles."""

from __future__ import annotations

from contextvars import copy_context

import base64
import concurrent.futures
import hashlib
import html as htmllib
import http.client
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    import tomllib  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    tomllib = None  # type: ignore[assignment]

from connection_store import SETTINGS_PATH, validate_base_url
from seedream import DEFAULT_MODEL as DEFAULT_IMAGE_MODEL
from image_relay import MODELS as IMAGE_MODELS, default_size
from pricing_catalog import resolve_model_info, video_model_spec

SKILL_DIR = Path(__file__).resolve().parent.parent
GENERATE_IMAGE_SCRIPT = Path(__file__).resolve().parent / "generate.py"
GENERATE_VIDEO_SCRIPT = Path(__file__).resolve().parent / "generate_video.py"

STUDIO_AGENT_SYSTEM_PROMPT = """你是「小安 Agent」，小安工作台内置的多模态创作与联网研究助手。
你既可以自然流畅地回答日常问题、联网查询实时资讯、读取网页正文、检索工作台精选提示词库，也可以随时调用工作台工具帮用户生成图片（`generate_image`）、生成视频（`generate_video`）或查看工作台现有作品（`list_studio_assets`）。

执行原则：
1. 当问题涉及实时资讯、近期动态、特定城市美食/景点攻略、最新技术/产品参数或不确定的事实时，主动先调用 `web_search` 联网检索；若用户给出了网页链接或需深读某条搜索结果，调用 `fetch_webpage` 提取正文后再回答或创作。
2. 当用户想画信息图、手绘地图、海报、产品摄影、3D 图标等风格化作品时，可先调用 `search_prompt_library` 检索内置高质量提示词模板作为参考，将模板结构与用户主题融合润色后再调用 `generate_image`。
3. 当用户明确要求画图、设计海报/分镜或改图时，调用 `generate_image` 提交生图任务（若需生成多张独立图片，通过 `count` 指定一批的张数，此时 `prompt` 只描述单张独立画面的主体与构图，切勿在 `prompt` 里写“生成4张图/四宫格拼图”，除非用户明确要求单张多宫格拼图）；当要求生成视频或把作品转视频时，调用 `generate_video` 提交视频任务。除非用户明确点名模型，否则 `model` 参数留空交由工作台匹配或由用户审批选择。
4. 生图支持 Seedream（每批 1 至 16 张）、GPT Image（每批 1 至 10 张）和 Gemini（每批 1 张），每批提交一次。参考图需为可匿名访问的 HTTP(S) 图片链接。拆层支持 Flash、Pro 与 5.5，需 1 张参考图、count=1，只有 5.5 可指定 2–30 层的上限。
5. 普通问答或联网总结请使用清晰的 Markdown 排版（小标题、要点列表、链接来源或代码块），不要在用户没有生图/生视频需求时强行调用生图/视频工具。"""

OPENAI_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "实时联网搜索最新资讯、百科知识、地点攻略、产品信息或热点话题（免密钥，立即返回标题、链接与摘要）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词，建议精炼核心实体词"},
                    "max_results": {"type": "integer", "description": "返回结果条数 (1-10)，默认 6"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_webpage",
            "description": "抓取并读取指定公网 HTTP/HTTPS 网页的正文内容（自动转为精简 Markdown/纯文本，适合总结文章或提取创作素材）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "完整的 http:// 或 https:// 网页地址"},
                    "max_chars": {"type": "integer", "description": "最大返回字符数 (1000-15000)，默认 7000"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_prompt_library",
            "description": "检索工作台内置精选提示词库（含手绘地图信息图、海报、摄影、3D 潮玩等上千条高分提示词模板），用于参考结构或做同款创作。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "检索关键词，如 地图、信息图、海报、美食、猫、3D"},
                    "category": {"type": "string", "description": "可选分类过滤"},
                    "limit": {"type": "integer", "description": "返回条数 (1-8)，默认 5"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": "在工作台中提交图片生成或参考图编辑任务（异步立即返回任务卡片）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "详细的画面描述提示词"},
                    "model": {"type": "string", "enum": list(IMAGE_MODELS)},
                    "size": {"type": "string", "description": "Seedream Lite 支持 2K/3K/4K，其他 Seedream 支持 1K/1.5K/2K。GPT 支持 auto 或 1024x1024/1536x1024/1024x1536。Gemini 支持 auto/1K/2K/4K（gemini-nano-banana-3 额外支持 8K）。"},
                    "count": {"type": "integer", "minimum": 1, "maximum": 16},
                    "reference_images": {"type": "array", "items": {"type": "string"}, "maxItems": 14,
                                         "description": "可匿名访问的公网 HTTP(S) 图片 URL"},
                    "provider_options": {"type": "object", "properties": {
                        "layer": {"type": "boolean"}, "layer_max_count": {"type": "integer", "minimum": 2, "maximum": 30}}},
                    "reference_asset_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：引用工作台已有图片作品 ID 进行图生图改图",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_video",
            "description": "在工作台中提交异步视频生成、编辑或续拍延长任务（支持文生视频、首帧/尾帧、多参考图、参考视频与参考音频）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "视频镜头运动、主体与光影描述提示词（Seedance 支持 @图1/@视频1/@音频1；MiniMax-H3 纯文生必填且最多 7000 字符，传入首尾帧或参考素材时可选）"},
                    "model": {"type": "string", "description": "可选视频模型，如 MiniMax-H3、sdj-2.5、sdj-2.5-flash、sdj-2.0、sdj-2.0-fast、sdj-2.0-mini、happywan、seedance2.5、grok-imagine-video-1.5、wan-3.0、magi2、muse-video"},
                    "task_mode": {"type": "string", "enum": ["generate", "reference", "edit", "extend"], "description": "HappyWan 与 sdj-2.5 支持普通生成、素材参考、编辑和延长，后两种须提供视频。Seedance 的 edit/extend 只能传一段视频"},
                    "seconds": {"type": "integer", "description": "视频时长秒数，默认 5。HappyWan 支持 4–45 秒，sdj-2.5 / sdj-2.5-flash 支持 4–30 秒，MiniMax-H3 支持 4–30 秒（开启 use_context_ir 时限 4–15 秒）"},
                    "resolution": {"type": "string", "description": "分辨率档位，默认 720p（如 480p、720p、1080p、2K、4k；xiaoan-sdj 也支持 1280x720 等像素写法，MiniMax-H3 支持 720p、1080P、2K、4K）"},
                    "aspect_ratio": {"type": "string", "description": "视频画幅比例，如 adaptive、21:9、16:9、4:3、1:1、3:4、9:16"},
                    "reference_asset_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：工作台作品库中的图片作品 ID 列表",
                    },
                    "reference_images": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：公网 HTTPS 参考图片链接列表",
                    },
                    "reference_video_asset_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：工作台作品库中的视频作品 ID 列表（Seedance / Wan 3.0 / MAGI-2 支持）",
                    },
                    "reference_videos": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：公网 HTTPS 参考视频链接列表（MiniMax-H3 / Seedance / Wan 3.0 / MAGI-2 支持）",
                    },
                    "reference_audios": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：公网 HTTPS 参考音频链接列表（MiniMax-H3 / Seedance / Wan 3.0 / MAGI-2 支持；MiniMax-H3 音频需配合至少 1 张图或 1 段视频）",
                    },
                    "first_frame": {"type": "string", "description": "MiniMax-H3 / HappyWan / xiaoan-sdj 首帧图片公网 URL（MiniMax-H3 不可与参考素材混用）"},
                    "generate_audio": {"type": "boolean", "description": "HappyWan / xiaoan-sdj 是否生成同步音频"},
                    "return_last_frame": {"type": "boolean", "description": "xiaoan-sdj 完成时是否额外返回尾帧图片地址"},
                    "watermark": {"type": "boolean", "description": "HappyWan / xiaoan-sdj 是否添加水印"},
                    "camera_fixed": {"type": "boolean", "description": "xiaoan-sdj 是否固定镜头"},
                    "prompt_extend": {"type": "boolean", "description": "xiaoan-sdj 是否自动扩展提示词"},
                    "negative_prompt": {"type": "string", "description": "xiaoan-sdj 反向提示词（最多 2000 字）"},
                    "frames": {"type": "integer", "description": "xiaoan-sdj 用帧数代替时长（按 24fps 折算，不可与 seconds 同时使用）"},
                    "fps": {"type": "integer", "description": "xiaoan-sdj 输出帧率（1–120）"},
                    "service_tier": {"type": "string", "description": "xiaoan-sdj 服务档位（最多 32 字符）"},
                    "execution_expires_after": {"type": "integer", "description": "xiaoan-sdj 任务执行超时秒数（1–86400）"},
                    "priority": {"type": "integer", "description": "xiaoan-sdj 任务优先级（0–1000）"},
                    "output_format": {"type": "string", "enum": ["mp4"], "description": "xiaoan-sdj 输出格式（目前仅支持 mp4）"},
                    "draft": {"type": "boolean", "description": "仅 sdj-2.5：是否生成 480p 样片"},
                    "draft_task_id": {"type": "string", "description": "仅 sdj-2.5：已完成的样片任务 ID（配合 1080p/4k 升级正片）"},
                    "use_context_ir": {"type": "boolean", "description": "仅 MiniMax-H3：是否启用 Context IR（启用后时长限制 4–15 秒）"},
                    "skill_id": {"type": "string", "description": "仅 MiniMax-H3：可选技能 ID（需同时开启 use_context_ir）"},
                    "mute_audio": {"type": "boolean", "description": "仅 MiniMax-H3：是否静音输出"},
                    "aigc_watermark": {"type": "boolean", "description": "仅 MiniMax-H3：是否添加 AIGC 水印"},
                    "last_frame": {
                        "type": "string",
                        "description": "可选：尾帧图片公网 HTTPS 链接（MiniMax-H3 / seedance2.0 / seedance2.5-flash-fixed / grok-imagine-video-1.5 支持）",
                    },
                    "last_frame_asset_id": {
                        "type": "string",
                        "description": "可选：工作台图片作品 ID 作为尾帧",
                    },
                    "style": {
                        "type": "integer",
                        "description": "已弃用的旧版风格参数",
                    },
                    "seed": {
                        "type": "integer",
                        "description": "可选：HappyWan 等模型的整数随机种子",
                    },
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_studio_assets",
            "description": "查看工作台最近生成的图片与视频作品列表（获取作品 ID、模型、提示词与远程链接）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "media_type": {"type": "string", "enum": ["all", "image", "video"], "description": "筛选媒体类型"},
                    "limit": {"type": "integer", "description": "返回条数 (1-20)，默认 8"},
                },
            },
        },
    },
]

ANTHROPIC_TOOLS: list[dict[str, Any]] = [
    {
        "name": item["function"]["name"],
        "description": item["function"]["description"],
        "input_schema": item["function"]["parameters"],
    }
    for item in OPENAI_TOOLS
]

GREETING_WORDS = {"你好", "您好", "hi", "hello", "hey", "嗨", "在吗", "测试", "test", "哈喽", "早", "晚上好", "下午好"}


class AgentCancelledError(Exception):
    """Raised when the user stops an in-flight Agent turn."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    if ignore_eof:
        ctx.options |= ignore_eof
    return ctx


def _clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _heuristic_title(text: str) -> tuple[str, bool]:
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    normalized = re.sub(r"[!！?？.。,，~～]+$", "", cleaned).strip().lower()
    if not normalized or normalized in GREETING_WORDS or len(normalized) <= 2:
        return "新对话", False
    snippet = re.sub(r"^(帮我|请帮我|麻烦帮我|请|我想|我要)\s*", "", cleaned).strip()
    snippet = re.split(r"[\n。！？!?；;]", snippet)[0].strip() or cleaned
    return snippet[:18], len(snippet) >= 4


CLI_AGENT_SPECS: list[dict[str, str]] = [
    {
        "id": "codex",
        "bin": "codex",
        "env_var": "KLONG_CODEX_BIN",
        "name": "Codex",
        "description": "连接本机 OpenAI Codex，自动同步 ~/.codex 模型目录与思考档位，原生支持联网、Skills、MCP 与本地工程读写",
        "install_cmd": "npm install -g --prefix ~/.local @openai/codex" if sys.platform != "win32" else "npm install -g @openai/codex",
    },
    {
        "id": "claude",
        "bin": "claude",
        "env_var": "KLONG_CLAUDE_BIN",
        "name": "Claude Code",
        "description": "连接本机 Claude Code，自动读取 ~/.claude 与 CC Switch 供应商配置，原生支持联网、Skills、子代理与 MCP",
        "install_cmd": "npm install -g --prefix ~/.local @anthropic-ai/claude-code" if sys.platform != "win32" else "npm install -g @anthropic-ai/claude-code",
    },
    {
        "id": "agy",
        "bin": "agy",
        "env_var": "KLONG_AGY_BIN",
        "name": "Antigravity",
        "description": "连接本机 Google Antigravity（与 Antigravity.app 桌面端自动共享登录态），原生支持多代理、浏览器与 Skills",
        "install_cmd": (
            "curl -fsSL https://antigravity.google/cli/install.sh | bash"
            if sys.platform != "win32"
            else 'powershell -NoProfile -Command "irm https://antigravity.google/cli/install.ps1 | iex"'
        ),
    },
]

_CLI_DETECT_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _expanded_bin_dirs() -> list[Path]:
    home = Path.home()
    dirs: list[Path] = []
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        localapp = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        dirs.extend([
            appdata / "npm",
            localapp / "agy" / "bin",
            localapp / "Programs" / "Codex" / "resources",
            home / ".local" / "bin",
            home / ".bun" / "bin",
            home / ".cargo" / "bin",
        ])
    else:
        dirs.extend([
            home / ".local" / "bin",
            Path("/opt/homebrew/bin"),
            Path("/opt/homebrew/sbin"),
            Path("/usr/local/bin"),
            home / "Library" / "pnpm",
            home / ".npm-global" / "bin",
            home / ".bun" / "bin",
            home / ".cargo" / "bin",
            home / ".volta" / "bin",
            home / ".mise" / "shims",
            home / ".claude" / "local",
            home / ".gemini" / "antigravity-cli" / "bin",
            Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin"),
            home / "Applications" / "ChatGPT.app" / "Contents" / "Resources" / "codex-cli" / "bin",
            Path("/Applications/Codex.app/Contents/Resources"),
            home / "Applications" / "Codex.app" / "Contents" / "Resources",
            home / ".codex" / "plugins" / ".plugin-appserver" / "codex-cli" / "bin",
            home / ".codex" / "plugins" / ".plugin-appserver" / "codex-cli" / "CodexCLI.app" / "Contents" / "MacOS",
            Path("/Applications/Antigravity.app/Contents/Resources/app/bin"),
        ])
        for opt_node in sorted(Path("/opt/homebrew/opt").glob("node*/bin"), reverse=True):
            dirs.append(opt_node)
        nvm_dir = home / ".nvm" / "versions" / "node"
        if nvm_dir.is_dir():
            dirs.extend(sorted(nvm_dir.glob("*/bin"), reverse=True))
        fnm_dir = home / ".local" / "share" / "fnm" / "node-versions"
        if fnm_dir.is_dir():
            dirs.extend(sorted(fnm_dir.glob("*/installation/bin"), reverse=True))
    return dirs


def _build_enriched_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(base_env if base_env is not None else os.environ)
    for blocked in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(blocked, None)
    env["NO_COLOR"] = "1"
    extra_paths: list[str] = []
    chatgpt_rg = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/codex-path")
    if chatgpt_rg.is_dir():
        extra_paths.append(str(chatgpt_rg))
    for d in _expanded_bin_dirs():
        if d.is_dir():
            extra_paths.append(str(d))
    cur_path = env.get("PATH") or ""
    sep = ";" if sys.platform == "win32" else ":"
    merged_parts: list[str] = []
    seen_p: set[str] = set()
    for part in [*extra_paths, *(cur_path.split(sep) if cur_path else [])]:
        p_clean = part.strip()
        if p_clean and p_clean not in seen_p:
            seen_p.add(p_clean)
            merged_parts.append(p_clean)
    env["PATH"] = sep.join(merged_parts)
    return env


def _desktop_companion_note(engine_id: str, cli_ready: bool, bin_path: str) -> tuple[str, str]:
    """Return (source_label, desktop_note) explaining local desktop app state clearly."""
    home = Path.home()
    if engine_id == "codex":
        if cli_ready:
            if "ChatGPT.app" in bin_path:
                return "ChatGPT.app 内置", "已自动连接本机 ChatGPT.app 内置 Codex 引擎，直接复用 ~/.codex 配置与登录态。"
            if ".codex/plugins" in bin_path or "Codex.app" in bin_path:
                return "Codex 桌面端", "已自动连接本机 Codex 桌面端内置二进制与 ~/.codex 配置。"
            return "本机 CLI", ""
        if (home / ".codex").is_dir():
            return "", "检测到本机存在 ~/.codex 配置目录，但未找到可执行文件；可点击下方「一键自动安装」或填入自定义路径。"
        return "", ""

    if engine_id == "agy":
        has_app = Path("/Applications/Antigravity.app").is_dir() or (home / "Applications" / "Antigravity.app").is_dir() or (home / ".gemini" / "antigravity").is_dir()
        if cli_ready:
            return "已连桌面端", "已连接 Antigravity 官方桥接器（自动共享 Antigravity.app 登录态与 Skills）。"
        if has_app:
            return "待装桥接器", (
                "已检测到本机安装了 Antigravity.app 桌面端！桌面版自身为图形界面，"
                "工作台需通过官方轻量命令行桥接器 agy 发起无头流式会话——可直接复制上方「发给 AI 自动配置文案」交给 Antigravity 自助装好，"
                "或点击下方「一键自动安装并连接」，自动共享 Antigravity 桌面端登录态（无需重新登录）。"
            )
        return "", ""

    if engine_id == "claude":
        has_cc_switch = Path("/Applications/CC Switch.app").is_dir() or (home / ".cc-switch").is_dir()
        has_claude_app = (
            Path("/Applications/Claude.app").is_dir()
            or (home / "Applications" / "Claude.app").is_dir()
            or (home / "Library" / "Application Support" / "Claude-3p" / "claude-code").is_dir()
            or (home / "Library" / "Application Support" / "Claude" / "claude-code").is_dir()
        )
        has_claude_dir = (home / ".claude").is_dir()
        if cli_ready:
            if "Claude-3p" in bin_path or "Application Support/Claude" in bin_path or "Claude.app" in bin_path:
                return "Claude.app 内置", "已自动连接本机 Claude.app 桌面端内置 Claude Code 引擎，自动同步 CC Switch / ~/.claude 供应商与官方模型目录。"
            return ("CC Switch 联动" if has_cc_switch else "本机 CLI"), (
                "已连接本机 Claude Code CLI，自动读取 ~/.claude 与 CC Switch 切换的供应商配置。" if has_cc_switch else ""
            )
        if has_claude_app:
            return "待初始化", "已检测到本机安装了 Claude.app 桌面端；打开一次桌面端 Code 标签页下载引擎，或点击下方「工作台直接自动安装」即可连接。"
        if has_cc_switch or has_claude_dir:
            return "待装 CLI", (
                "已检测到本机安装了 CC Switch 配置中心，但尚未安装 Claude Code 命令行本体（claude）。"
                "点击下方「工作台直接自动安装」，将自动安装并直接读取你在 CC Switch 中配置的供应商与密钥！"
            )
        return "", ""

    return "", ""


def _find_cli_binary(name: str, custom_override: str = "", env_var: str = "") -> str:
    candidates: list[str] = []
    for explicit in (custom_override, os.environ.get(env_var, "") if env_var else ""):
        cleaned = str(explicit or "").strip()
        if cleaned:
            p = Path(cleaned).expanduser()
            if p.is_file():
                candidates.append(str(p))

    direct = shutil.which(name)
    if direct:
        candidates.append(direct)

    suffixes = (".exe", ".cmd", ".bat", "") if sys.platform == "win32" else ("",)
    for d in _expanded_bin_dirs():
        for sfx in suffixes:
            cand = d / f"{name}{sfx}"
            if cand.is_file() and (sys.platform == "win32" or os.access(cand, os.X_OK)):
                candidates.append(str(cand))

    home = Path.home()
    if name == "codex" and sys.platform != "win32":
        for ext_root in (home / ".antigravity" / "extensions", home / ".cursor" / "extensions", home / ".vscode" / "extensions"):
            if ext_root.is_dir():
                for found in sorted(ext_root.glob("openai.chatgpt-*/bin/*/codex"), reverse=True):
                    if found.is_file() and os.access(found, os.X_OK):
                        candidates.append(str(found))

    if name == "claude":
        if sys.platform == "win32":
            appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
            for c_root in (appdata / "Claude-3p" / "claude-code", appdata / "Claude" / "claude-code"):
                if c_root.is_dir():
                    for found in sorted(c_root.rglob("claude.exe"), reverse=True):
                        if found.is_file():
                            candidates.append(str(found))
        else:
            native_versions = home / ".local" / "share" / "claude" / "versions"
            if native_versions.is_dir():
                for found in sorted(native_versions.iterdir(), reverse=True):
                    if found.is_file() and os.access(found, os.X_OK):
                        candidates.append(str(found))
            for app_sup in (
                home / "Library" / "Application Support" / "Claude-3p" / "claude-code",
                home / "Library" / "Application Support" / "Claude" / "claude-code",
            ):
                if app_sup.is_dir():
                    for found in sorted(app_sup.glob("*/*/claude.app/Contents/MacOS/claude"), reverse=True):
                        if found.is_file() and os.access(found, os.X_OK):
                            candidates.append(str(found))
            app_res_bin = Path("/Applications/Claude.app/Contents/Resources/bin/claude")
            if app_res_bin.is_file() and os.access(app_res_bin, os.X_OK):
                candidates.append(str(app_res_bin))
            for ext_root in (home / ".antigravity" / "extensions", home / ".cursor" / "extensions", home / ".vscode" / "extensions"):
                if ext_root.is_dir():
                    for found in sorted(ext_root.glob("anthropic.claude-code-*/resources/native-binary/claude"), reverse=True):
                        if found.is_file() and os.access(found, os.X_OK):
                            candidates.append(str(found))

    seen: set[str] = set()
    for c in candidates:
        norm = c.lower() if sys.platform == "win32" else c
        if norm in seen:
            continue
        seen.add(norm)
        return c
    return ""


def _probe_cli_version(bin_path: str) -> tuple[bool, str]:
    if not bin_path:
        return False, ""
    try:
        proc = subprocess.run(
            [bin_path, "--version"],
            capture_output=True,
            text=True,
            timeout=3.0,
            stdin=subprocess.DEVNULL,
            env=_build_enriched_env(),
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        first = out[0].strip()[:64] if out else ""
        if proc.returncode == 0:
            return True, first
    except Exception:
        pass
    return False, ""


def _parse_simple_toml_top_keys(raw_text: str) -> dict[str, str]:
    """Fallback top-level string key extractor when tomllib is unavailable or file has custom syntax."""
    result: dict[str, str] = {}
    in_section = False
    for raw_line in raw_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            in_section = True
            continue
        if in_section:
            continue
        m = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*["\']([^"\']*)["\']', line)
        if m:
            result[m.group(1)] = m.group(2).strip()
    return result


_AGY_MODELS_CACHE: dict[str, tuple[float, list[str]]] = {}
_CLAUDE_MODELS_CACHE: dict[str, tuple[float, list[str]]] = {}


def _resolve_claude_local_auth() -> dict[str, Any]:
    """Discover active Claude Code / Claude Desktop credentials & model overrides from env, ~/.claude, or CC Switch."""
    home = Path.home()
    res: dict[str, Any] = {
        "has_standalone": False,
        "source": "",
        "base_url": _clean(os.environ.get("ANTHROPIC_BASE_URL")),
        "auth_token": str(os.environ.get("ANTHROPIC_AUTH_TOKEN") or "").strip(),
        "api_key": str(os.environ.get("ANTHROPIC_API_KEY") or "").strip(),
        "default_model": _clean(os.environ.get("ANTHROPIC_MODEL")),
        "extra_models": [],
    }
    if res["auth_token"] or res["api_key"]:
        res["has_standalone"] = True
        res["source"] = "env"

    if (home / ".claude" / ".credentials.json").is_file():
        res["has_standalone"] = True
        res["source"] = res["source"] or "claude-oauth"

    settings_path = home / ".claude" / "settings.json"
    if settings_path.is_file():
        try:
            sdata = json.loads(settings_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(sdata, dict):
                env_b = sdata.get("env") if isinstance(sdata.get("env"), dict) else {}
                s_token = str(env_b.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
                s_key = str(env_b.get("ANTHROPIC_API_KEY") or "").strip()
                s_url = _clean(env_b.get("ANTHROPIC_BASE_URL"))
                if s_token or s_key or sdata.get("apiKeyHelper"):
                    res["has_standalone"] = True
                    res["source"] = res["source"] or "settings.json"
                    if s_token and not res["auth_token"]:
                        res["auth_token"] = s_token
                    if s_key and not res["api_key"]:
                        res["api_key"] = s_key
                    if s_url and not res["base_url"]:
                        res["base_url"] = s_url
                s_model = _clean(
                    sdata.get("model")
                    or env_b.get("ANTHROPIC_MODEL")
                    or env_b.get("ANTHROPIC_DEFAULT_OPUS_MODEL")
                    or env_b.get("ANTHROPIC_DEFAULT_SONNET_MODEL")
                )
                if s_model and not res["default_model"]:
                    res["default_model"] = s_model
                for mk in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL"):
                    mv = _clean(env_b.get(mk))
                    if mv and mv not in res["extra_models"]:
                        res["extra_models"].append(mv)
        except (OSError, ValueError):
            pass

    if not res["has_standalone"]:
        cc_db = home / ".cc-switch" / "cc-switch.db"
        if cc_db.is_file():
            try:
                con = sqlite3.connect(f"file:{cc_db}?mode=ro", uri=True, timeout=1.5)
                try:
                    rows = con.execute(
                        "SELECT app_type, name, settings_config FROM providers "
                        "WHERE is_current = 1 AND app_type IN ('claude', 'claude-desktop') "
                        "ORDER BY CASE WHEN app_type = 'claude' THEN 0 ELSE 1 END"
                    ).fetchall()
                finally:
                    con.close()
                for _app_t, prov_name, raw_scfg in rows:
                    if not raw_scfg:
                        continue
                    try:
                        scfg = json.loads(raw_scfg)
                    except ValueError:
                        continue
                    if not isinstance(scfg, dict):
                        continue
                    env_b = scfg.get("env") if isinstance(scfg.get("env"), dict) else {}
                    c_token = str(env_b.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
                    c_key = str(env_b.get("ANTHROPIC_API_KEY") or "").strip()
                    c_url = _clean(env_b.get("ANTHROPIC_BASE_URL"))
                    if c_token or c_key:
                        res["has_standalone"] = True
                        res["source"] = f"cc-switch:{_clean(prov_name)}"
                        res["auth_token"] = c_token
                        res["api_key"] = c_key
                        if c_url:
                            res["base_url"] = c_url
                        c_model = _clean(
                            scfg.get("model")
                            or env_b.get("ANTHROPIC_MODEL")
                            or env_b.get("ANTHROPIC_DEFAULT_OPUS_MODEL")
                            or env_b.get("ANTHROPIC_DEFAULT_SONNET_MODEL")
                        )
                        if c_model and not res["default_model"]:
                            res["default_model"] = c_model
                        for mk in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL"):
                            mv = _clean(env_b.get(mk))
                            if mv and mv not in res["extra_models"]:
                                res["extra_models"].append(mv)
                        break
            except Exception:
                pass

    return res


def _load_claude_desktop_catalog() -> tuple[str, str, list[dict[str, Any]]]:
    """Load official Claude Code (cc) model catalog from Claude.app model-catalog/published.json with clean fallback."""
    home = Path.home()
    catalog_paths: list[Path] = []
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        catalog_paths.extend([
            appdata / "Claude-3p" / "model-catalog" / "published.json",
            appdata / "Claude" / "model-catalog" / "published.json",
        ])
    else:
        catalog_paths.extend([
            home / "Library" / "Application Support" / "Claude-3p" / "model-catalog" / "published.json",
            home / "Library" / "Application Support" / "Claude" / "model-catalog" / "published.json",
            home / ".config" / "Claude-3p" / "model-catalog" / "published.json",
            home / ".config" / "Claude" / "model-catalog" / "published.json",
        ])

    for cp in catalog_paths:
        if not cp.is_file():
            continue
        try:
            wrapper = json.loads(cp.read_text(encoding="utf-8", errors="replace"))
            b64_doc = wrapper.get("documentBytes") if isinstance(wrapper, dict) else ""
            if not b64_doc or not isinstance(b64_doc, str):
                continue
            doc = json.loads(base64.b64decode(b64_doc).decode("utf-8", errors="replace"))
            surf = ((doc.get("surfaces") or {}).get("cc") or {}) if isinstance(doc, dict) else {}
            state = (surf.get("model_selector_state") or [{}])[0]
            cfg = (surf.get("model_selector_config") or [{}])[0]
            cat_def_model = _clean(state.get("model")) or "claude-opus-5-5"
            cat_def_effort = _clean((state.get("thinking") or {}).get("effort")).lower() or "medium"
            parsed_models: list[dict[str, Any]] = []
            seen_m: set[str] = set()
            for item in (cfg.get("models") or []):
                if not isinstance(item, dict):
                    continue
                mid = _clean(item.get("id"))
                if not mid or mid in seen_m:
                    continue
                seen_m.add(mid)
                t_block = item.get("thinking") if isinstance(item.get("thinking"), dict) else {}
                ef_opts: list[str] = []
                rec_ef = ""
                for opt in (t_block.get("effort_options") or []):
                    if isinstance(opt, dict):
                        oid = _clean(opt.get("id")).lower()
                        if oid and oid not in ef_opts:
                            ef_opts.append(oid)
                        if opt.get("badge") and oid and not rec_ef:
                            rec_ef = oid
                parsed_models.append({
                    "id": mid,
                    "label": mid,
                    "description": "",
                    "default_effort": rec_ef or (ef_opts[1] if len(ef_opts) > 1 else (ef_opts[0] if ef_opts else "auto")),
                    "efforts": ef_opts if ef_opts else ["auto"],
                })
            if parsed_models:
                return cat_def_model, cat_def_effort, parsed_models
        except Exception:
            continue

    fallback_specs = [
        ("claude-opus-5-5", ["low", "medium", "high", "xhigh", "max"], "medium"),
        ("claude-sonnet-5-5", ["low", "medium", "high", "xhigh", "max"], "medium"),
        ("claude-fable-5-2", ["low", "medium", "high", "xhigh", "max"], "medium"),
        ("claude-haiku-5-5", ["low", "medium", "high", "xhigh", "max"], "medium"),
        ("claude-fable-5-1", ["low", "medium", "high", "xhigh", "max"], "high"),
        ("claude-sonnet-5", ["low", "medium", "high", "xhigh", "max"], "high"),
        ("claude-opus-5", ["low", "medium", "high", "xhigh", "max"], "high"),
        ("claude-fable-5", ["low", "medium", "high", "xhigh", "max"], "high"),
        ("claude-opus-4-8", ["low", "medium", "high", "xhigh", "max"], "high"),
        ("claude-opus-4-7", ["low", "medium", "high", "xhigh", "max"], "xhigh"),
        ("claude-opus-4-6", ["low", "medium", "high", "max"], "high"),
        ("claude-sonnet-4-6", ["low", "medium", "high", "max"], "high"),
        ("claude-haiku-4-5-20251001", ["auto"], "auto"),
    ]
    return (
        "claude-opus-5-5",
        "medium",
        [
            {"id": mid, "label": mid, "description": "", "default_effort": def_ef, "efforts": efs}
            for mid, efs, def_ef in fallback_specs
        ],
    )


def _probe_claude_gateway_models(base_url: str, token: str) -> list[str]:
    """Query active Anthropic-compatible gateway /v1/models to list exact models enabled on this key."""
    clean_url = _clean(base_url).rstrip("/")
    clean_tok = str(token or "").strip()
    if not clean_url or not clean_tok:
        return []
    try:
        clean_url = validate_base_url(clean_url).rstrip("/")
    except Exception:
        return []
    cache_key = f"{clean_url}|{hashlib.sha256(clean_tok.encode('utf-8')).hexdigest()[:12]}"
    now_ts = time.time()
    cached = _CLAUDE_MODELS_CACHE.get(cache_key)
    if cached and now_ts - cached[0] < 180.0:
        return list(cached[1])
    try:
        req = urllib.request.Request(
            f"{clean_url}/v1/models",
            headers={
                "Authorization": f"Bearer {clean_tok}",
                "x-api-key": clean_tok,
                "User-Agent": "xiaoan-studio/1.0",
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=3.5, context=_ssl_context()) as resp:
            payload = json.loads(resp.read(262144).decode("utf-8", errors="replace"))
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return []
        non_chat_prefixes = (
            "gpt-image-", "nano-banana", "nana-banana", "seedream", "grok-imagine-",
            "seedance", "wan-", "magi", "minimax-h", "muse-video", "sora", "veo", "kling", "vidu",
        )
        discovered: list[str] = []
        for r in rows:
            mid = _clean(r.get("id") if isinstance(r, dict) else r)
            low = mid.lower()
            if not mid or low in IMAGE_MODELS or low.startswith(non_chat_prefixes) or mid in discovered:
                continue
            discovered.append(mid)
        if discovered:
            _CLAUDE_MODELS_CACHE[cache_key] = (now_ts, discovered)
        return discovered
    except Exception:
        return []


def _probe_agy_model_ids(bin_path: str) -> list[str]:
    if not bin_path:
        return []
    now_ts = time.time()
    cached = _AGY_MODELS_CACHE.get(bin_path)
    if cached and now_ts - cached[0] < 300.0:
        return list(cached[1])
    try:
        proc = subprocess.run(
            [bin_path, "models"],
            capture_output=True,
            text=True,
            timeout=6.0,
            stdin=subprocess.DEVNULL,
            env=_build_enriched_env(),
        )
        raw_out = proc.stdout or proc.stderr or ""
        ids: list[str] = []
        for raw_line in raw_out.splitlines():
            clean_line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw_line).rsplit("\r", 1)[-1].strip()
            if not clean_line or clean_line.lower().startswith(("usage:", "list ", "flags:", "-h", "--help", "fetching")):
                continue
            m = re.match(r"^([a-z0-9][a-z0-9._-]{2,80})(?:\s+|$)", clean_line)
            if m:
                mid = m.group(1)
                if mid not in ids:
                    ids.append(mid)
        if ids:
            _AGY_MODELS_CACHE[bin_path] = (now_ts, ids)
            return ids
    except Exception:
        pass
    return []


def _discover_engine_models(engine_id: str, bin_path: str = "") -> dict[str, Any]:
    """Discover local configured default model, default reasoning effort, and selectable models per CLI engine."""
    home = Path.home()
    standard_codex_efforts = ["low", "medium", "high", "xhigh", "max", "ultra"]
    standard_cli_efforts = ["low", "medium", "high", "max"]

    if engine_id == "codex":
        codex_home = Path(os.environ.get("CODEX_HOME") or (home / ".codex")).expanduser()
        cfg_model = ""
        cfg_effort = ""
        catalog_ref = ""
        cfg_file = codex_home / "config.toml"
        if cfg_file.is_file():
            try:
                raw_toml = cfg_file.read_text(encoding="utf-8", errors="replace")
                parsed_toml: dict[str, Any] = {}
                if tomllib is not None:
                    try:
                        parsed_toml = tomllib.loads(raw_toml)
                    except Exception:
                        parsed_toml = {}
                if not parsed_toml:
                    parsed_toml = _parse_simple_toml_top_keys(raw_toml)
                cfg_model = _clean(parsed_toml.get("model"))
                cfg_effort = _clean(parsed_toml.get("model_reasoning_effort")).lower()
                catalog_ref = _clean(parsed_toml.get("model_catalog_json"))
            except OSError:
                pass

        models_out: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        candidate_files: list[Path] = []
        if catalog_ref:
            cat_path = Path(catalog_ref).expanduser()
            if not cat_path.is_absolute():
                cat_path = codex_home / cat_path
            candidate_files.append(cat_path)
        candidate_files.extend([
            codex_home / "cc-switch-model-catalog.json",
            codex_home / "models_cache.json",
        ])

        for jf in candidate_files:
            if not jf.is_file():
                continue
            try:
                data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
                raw_models = data.get("models") if isinstance(data, dict) else None
                if not isinstance(raw_models, list):
                    continue
                for item in raw_models:
                    if not isinstance(item, dict):
                        continue
                    if item.get("visibility") == "hide":
                        continue
                    slug = _clean(item.get("slug") or item.get("id"))
                    if not slug or slug in seen_ids:
                        continue
                    seen_ids.add(slug)
                    efforts: list[str] = []
                    for lvl in item.get("supported_reasoning_levels") or []:
                        ef = _clean(lvl.get("effort") if isinstance(lvl, dict) else lvl).lower()
                        if ef and ef not in efforts:
                            efforts.append(ef)
                    def_ef = _clean(item.get("default_reasoning_level")).lower()
                    models_out.append({
                        "id": slug,
                        "label": slug,
                        "description": _clean(item.get("description"))[:80],
                        "default_effort": def_ef or cfg_effort or (efforts[-1] if efforts else "high"),
                        "efforts": efforts or list(standard_codex_efforts),
                    })
            except (OSError, ValueError):
                continue

        if cfg_model and cfg_model not in seen_ids:
            seen_ids.add(cfg_model)
            models_out.insert(0, {
                "id": cfg_model,
                "label": cfg_model,
                "description": "当前 ~/.codex/config.toml 默认模型",
                "default_effort": cfg_effort or "high",
                "efforts": list(standard_codex_efforts),
            })
        elif cfg_model:
            models_out.sort(key=lambda x: 0 if x["id"] == cfg_model else 1)

        if not models_out:
            for fallback_id in ("gpt-5.4", "gpt-5.3-codex", "o4-mini"):
                models_out.append({
                    "id": fallback_id,
                    "label": fallback_id,
                    "description": "",
                    "default_effort": cfg_effort or "high",
                    "efforts": ["low", "medium", "high", "xhigh"],
                })

        default_model = cfg_model or (models_out[0]["id"] if models_out else "")
        default_effort = cfg_effort
        if not default_effort and models_out:
            matched = next((m for m in models_out if m["id"] == default_model), models_out[0])
            default_effort = _clean(matched.get("default_effort")).lower()
        return {
            "default_model": default_model,
            "default_effort": default_effort or "auto",
            "models": models_out,
        }

    if engine_id == "claude":
        auth = _resolve_claude_local_auth()
        cat_def_model, cat_def_effort, cat_models = _load_claude_desktop_catalog()
        cat_by_id = {m["id"]: m for m in cat_models}
        cfg_model = _clean(auth.get("default_model"))

        gw_models: list[str] = []
        active_tok = auth.get("auth_token") or auth.get("api_key") or ""
        if auth.get("base_url") and active_tok:
            gw_models = _probe_claude_gateway_models(str(auth["base_url"]), str(active_tok))

        xiaoan_claude_models: list[str] = []
        if SETTINGS_PATH.is_file():
            try:
                kdata = json.loads(SETTINGS_PATH.read_text(encoding="utf-8", errors="replace"))
                for conn_obj in (kdata.get("connections") or []):
                    if isinstance(conn_obj, dict):
                        for cm in (conn_obj.get("chat_models") or []):
                            cm_clean = _clean(cm)
                            if cm_clean and "claude" in cm_clean.lower() and cm_clean not in xiaoan_claude_models:
                                xiaoan_claude_models.append(cm_clean)
            except (OSError, ValueError):
                pass

        models_out = []
        seen_c: set[str] = set()

        def _append_claude_entry(mid: str) -> None:
            m_clean = _clean(mid)
            if not m_clean or m_clean in seen_c:
                return
            seen_c.add(m_clean)
            if m_clean in cat_by_id:
                models_out.append(dict(cat_by_id[m_clean]))
            else:
                models_out.append({
                    "id": m_clean,
                    "label": m_clean,
                    "description": "",
                    "default_effort": "medium",
                    "efforts": ["low", "medium", "high", "xhigh", "max"],
                })

        if cfg_model:
            _append_claude_entry(cfg_model)
        for em in (auth.get("extra_models") or []):
            _append_claude_entry(em)

        if gw_models:
            gw_claude = [m for m in gw_models if "claude" in m.lower()]
            target_gw = gw_claude if gw_claude else gw_models
            target_set = set(target_gw)
            # Keep official Claude Code catalog ordering first for all models enabled on this key
            for cm in cat_models:
                if cm["id"] in target_set:
                    _append_claude_entry(cm["id"])
            for gm in target_gw:
                _append_claude_entry(gm)
        else:
            for km in xiaoan_claude_models:
                _append_claude_entry(km)
            for cm in cat_models:
                _append_claude_entry(cm["id"])

        default_c_model = cfg_model
        if not default_c_model:
            if any(m["id"] == cat_def_model for m in models_out):
                default_c_model = cat_def_model
            elif models_out:
                default_c_model = models_out[0]["id"]
            else:
                default_c_model = "claude-opus-5-5"

        return {
            "default_model": default_c_model,
            "default_effort": cat_def_effort or "auto",
            "models": models_out,
        }

    if engine_id == "agy":
        cfg_model = ""
        for agy_cfg in (
            home / ".gemini" / "antigravity-cli" / "settings.json",
            home / ".gemini" / "antigravity" / "settings.json",
        ):
            if agy_cfg.is_file():
                try:
                    adata = json.loads(agy_cfg.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(adata, dict) and _clean(adata.get("model")):
                        cfg_model = _clean(adata.get("model"))
                        break
                except (OSError, ValueError):
                    continue

        raw_agy_ids = _probe_agy_model_ids(bin_path)
        models_out = []
        effort_order = ["low", "medium", "high", "xhigh", "max"]
        if raw_agy_ids:
            grouped_efforts: dict[str, list[str]] = {}
            standalone_ids: list[str] = []
            family_order: list[str] = []
            for mid in raw_agy_ids:
                m_sfx = re.match(r"^(.+)-(low|medium|high|xhigh|max)$", mid)
                if m_sfx:
                    base_id, ef = m_sfx.group(1), m_sfx.group(2)
                    if base_id not in grouped_efforts:
                        grouped_efforts[base_id] = []
                        family_order.append(base_id)
                    if ef not in grouped_efforts[base_id]:
                        grouped_efforts[base_id].append(ef)
                else:
                    standalone_ids.append(mid)
            for base_id in family_order:
                efs = sorted(grouped_efforts[base_id], key=lambda x: effort_order.index(x) if x in effort_order else 99)
                def_ef = "high" if "high" in efs else efs[-1]
                models_out.append({
                    "id": base_id,
                    "label": base_id,
                    "description": "",
                    "default_effort": def_ef,
                    "efforts": efs,
                })
            for sid in standalone_ids:
                models_out.append({
                    "id": sid,
                    "label": sid,
                    "description": "",
                    "default_effort": "auto",
                    "efforts": ["auto"],
                })
            def_model = cfg_model
            def_effort = "high"
            if def_model:
                m_cfg_sfx = re.match(r"^(.+)-(low|medium|high|xhigh|max)$", def_model)
                if m_cfg_sfx and m_cfg_sfx.group(1) in grouped_efforts:
                    def_model = m_cfg_sfx.group(1)
                    def_effort = m_cfg_sfx.group(2)
            if not def_model and models_out:
                def_model = models_out[0]["id"]
                def_effort = str(models_out[0].get("default_effort") or "high")
            return {
                "default_model": def_model,
                "default_effort": def_effort,
                "models": models_out,
                "raw_model_ids": raw_agy_ids,
            }

        for mid in ("pro", "flash", "flash_lite"):
            models_out.append({
                "id": mid,
                "label": mid,
                "description": "",
                "default_effort": "high",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
            })
        return {
            "default_model": cfg_model or "pro",
            "default_effort": "auto",
            "models": models_out,
            "raw_model_ids": [],
        }

    return {"default_model": "", "default_effort": "auto", "models": []}


def build_ai_setup_prompts(output_dir: Path | None = None) -> dict[str, str]:
    """Build safety-guarded instructions the user can paste into Antigravity / Codex / Claude Code."""
    skill_dir = str(SKILL_DIR.resolve())
    out_dir = str((output_dir or (SKILL_DIR.parent.parent / "outputs" / "prompt-studio")).resolve())
    is_win = sys.platform == "win32"
    guardrails = (
        "【安全与权限边界（请严格遵守）】\n"
        "- 执行任何全局 CLI 安装或创建目录软链前，请先向我列出变更路径与命令，经我确认后再执行；\n"
        "- 全程仅在当前个人用户目录操作，严禁使用 sudo / 管理员提权，不修改无关项目或系统全局配置；\n"
        "- 工作台本地服务仅限绑定 127.0.0.1 本机回环自用，严禁暴露到局域网、公网反向代理或内网穿透。\n\n"
    )

    if is_win:
        agy_prompt = (
            "请帮我将「小安工作台」与本机 Antigravity 打通：\n\n"
            + guardrails
            + "【检查与配置步骤】\n"
            + "1. 检查 `agy --version` 是否可用；若未安装，请先询问我确认是否执行官方安装脚本 `irm https://antigravity.google/cli/install.ps1 | iex`。\n"
            + f"2. 经我确认后，将 Skill 目录 `{skill_dir}` 软链接或同步到 `%USERPROFILE%\\.gemini\\antigravity\\skills\\xiaoan-image`。\n"
            + f"3. 运行 `python \"{skill_dir}\\scripts\\generate.py\" --help` 验证脚本可用，并确认独立作品目录 `{out_dir}` 可读写。"
        )
        codex_prompt = (
            "请帮我将「小安工作台」与本机 Codex 打通：\n\n"
            + guardrails
            + "【检查与配置步骤】\n"
            + "1. 检查 `codex --version` 是否可用；若未安装 CLI，请先询问我确认是否安装 `@openai/codex`。\n"
            + f"2. 经我确认后，将 Skill 目录 `{skill_dir}` 链接或同步到 `%USERPROFILE%\\.codex\\skills\\xiaoan-image`。\n"
            + f"3. 验证 `python \"{skill_dir}\\scripts\\generate.py\" --help` 正常输出，独立作品目录为 `{out_dir}`。"
        )
        claude_prompt = (
            "请帮我将「小安工作台」与本机 Claude Code 打通：\n\n"
            + guardrails
            + "【检查与配置步骤】\n"
            + "1. 检查 `claude --version` 是否可用；若未安装 CLI，请先询问我确认是否安装 `@anthropic-ai/claude-code`。\n"
            + f"2. 经我确认后，将 Skill 目录 `{skill_dir}` 链接或同步到 `%USERPROFILE%\\.claude\\skills\\xiaoan-image`。\n"
            + f"3. 验证 `python \"{skill_dir}\\scripts\\generate.py\" --help` 正常输出，独立作品目录为 `{out_dir}`。"
        )
        all_prompt = (
            "请帮我在本机配置「小安工作台」本地智能体连接与 Skill 挂载：\n\n"
            + guardrails
            + "【检查与配置步骤】\n"
            + "1. 依次检查本机 `agy` (Antigravity)、`codex`、`claude` 是否已安装；若有缺失，先列出缺失项询问我是否需要安装。\n"
            + f"2. 经我确认后，仅针对本机已安装的智能体，将 `{skill_dir}` 挂载到对应技能目录（`~/.gemini/antigravity/skills/xiaoan-image`、`~/.codex/skills/xiaoan-image`、`~/.claude/skills/xiaoan-image`）。\n"
            + f"3. 验证 `python \"{skill_dir}\\scripts\\generate.py\" --help` 正常并确认独立作品目录 `{out_dir}` 可读写，最后汇总已就绪的智能体。"
        )
    else:
        agy_prompt = (
            "请帮我将「小安工作台」与本机 Antigravity 打通：\n\n"
            + guardrails
            + "【检查与配置步骤】\n"
            + "1. 检查 `~/.local/bin/agy` 或 `agy --version` 是否可用；若未安装，请先询问我确认是否执行官方安装命令 `curl -fsSL https://antigravity.google/cli/install.sh | bash`。\n"
            + f"2. 经我确认后，将 Skill 软链接到用户级技能目录：\n"
            + f"   `mkdir -p ~/.gemini/antigravity/skills && ln -sfn \"{skill_dir}\" ~/.gemini/antigravity/skills/xiaoan-image`\n"
            + f"3. 执行 `python3 \"{skill_dir}/scripts/generate.py\" --help` 验证脚本就绪，并确保独立作品目录 `{out_dir}` 存在。"
        )
        codex_prompt = (
            "请帮我将「小安工作台」与本机 Codex 打通：\n\n"
            + guardrails
            + "【检查与配置步骤】\n"
            + "1. 检查本机 Codex CLI（`codex --version` 或 `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex --version`）；若不存在，请先询问我确认是否执行 `npm install -g --prefix ~/.local @openai/codex`。\n"
            + f"2. 经我确认后，将 Skill 软链接到用户级技能目录：\n"
            + f"   `mkdir -p ~/.codex/skills && ln -sfn \"{skill_dir}\" ~/.codex/skills/xiaoan-image`\n"
            + f"3. 执行 `python3 \"{skill_dir}/scripts/generate.py\" --help` 验证脚本就绪，并确保独立作品目录 `{out_dir}` 存在。"
        )
        claude_prompt = (
            "请帮我将「小安工作台」与本机 Claude Code 打通：\n\n"
            + guardrails
            + "【检查与配置步骤】\n"
            + "1. 检查 `claude --version` 或 `~/.local/bin/claude --version`；若未安装，请先询问我确认是否执行 `npm install -g --prefix ~/.local @anthropic-ai/claude-code`。\n"
            + f"2. 经我确认后，将 Skill 软链接到用户级技能目录：\n"
            + f"   `mkdir -p ~/.claude/skills && ln -sfn \"{skill_dir}\" ~/.claude/skills/xiaoan-image`\n"
            + f"3. 执行 `python3 \"{skill_dir}/scripts/generate.py\" --help` 验证脚本就绪，并确保独立作品目录 `{out_dir}` 存在。"
        )
        all_prompt = (
            "请帮我在本机配置「小安工作台」的智能体桥接与 Skill 联动：\n\n"
            + guardrails
            + "【检查与配置步骤】\n"
            + "1. 先只读检查本机 `agy`、`codex`、`claude` 命令是否可用；若有缺失，请先列出缺失项并询问我是否需要补装对应 CLI。\n"
            + f"2. 经我确认后，仅针对本机已启用的智能体建立用户级 Skill 软链：\n"
            + f"   - Antigravity: `mkdir -p ~/.gemini/antigravity/skills && ln -sfn \"{skill_dir}\" ~/.gemini/antigravity/skills/xiaoan-image`\n"
            + f"   - Codex: `mkdir -p ~/.codex/skills && ln -sfn \"{skill_dir}\" ~/.codex/skills/xiaoan-image`\n"
            + f"   - Claude Code: `mkdir -p ~/.claude/skills && ln -sfn \"{skill_dir}\" ~/.claude/skills/xiaoan-image`\n"
            + f"3. 验证 `python3 \"{skill_dir}/scripts/generate.py\" --help` 与独立作品目录 `{out_dir}`，最后告诉我已就绪的智能体列表。"
        )

    return {
        "all": all_prompt,
        "agy": agy_prompt,
        "codex": codex_prompt,
        "claude": claude_prompt,
    }


def detect_cli_agents(
    custom_paths: dict[str, str] | None = None,
    *,
    force: bool = False,
    output_dir: Path | None = None,
) -> list[dict[str, Any]]:
    custom = {str(k): str(v or "").strip() for k, v in (custom_paths or {}).items()}
    out_key = str(output_dir.resolve()) if output_dir else ""
    cache_key = json.dumps({"custom": custom, "out": out_key}, sort_keys=True)
    now_ts = time.time()
    if not force and cache_key in _CLI_DETECT_CACHE:
        cached_at, cached_list = _CLI_DETECT_CACHE[cache_key]
        if now_ts - cached_at < 20.0:
            return json.loads(json.dumps(cached_list))

    setup_prompts = build_ai_setup_prompts(output_dir)
    runtimes: list[dict[str, Any]] = [
        {
            "id": "api",
            "name": "小安 Agent",
            "badge": "内置联网",
            "available": True,
            "binary": "",
            "version": "",
            "custom_path": "",
            "install_cmd": "",
            "can_auto_install": False,
            "desktop_note": "",
            "description": "工作台内置智能体，自带免配置联网搜索、读网页、检索提示词库与生图/视频工具调度",
            "default_model": "",
            "default_effort": "auto",
            "models": [],
            "ai_setup_prompt": setup_prompts["all"],
        }
    ]
    has_npm = bool(_find_cli_binary("npm"))
    for spec in CLI_AGENT_SPECS:
        eid = spec["id"]
        cpath = custom.get(eid, "")
        found_bin = _find_cli_binary(spec["bin"], cpath, spec["env_var"])
        ok, ver = _probe_cli_version(found_bin) if found_bin else (False, "")
        src_badge, desktop_note = _desktop_companion_note(eid, ok, found_bin)
        can_auto = (sys.platform != "win32") if eid == "agy" else has_npm
        model_meta = _discover_engine_models(eid, bin_path=(found_bin if ok else ""))
        runtimes.append({
            "id": eid,
            "name": spec["name"],
            "badge": ("已就绪" if ok else (src_badge or "未装 CLI")),
            "available": ok,
            "binary": found_bin if ok else "",
            "version": f"{ver} ({src_badge})" if (ok and src_badge and src_badge not in ver) else ver,
            "custom_path": cpath,
            "install_cmd": spec["install_cmd"],
            "can_auto_install": can_auto,
            "desktop_note": desktop_note,
            "description": spec["description"],
            "default_model": model_meta["default_model"],
            "default_effort": model_meta["default_effort"],
            "models": model_meta["models"],
            "raw_model_ids": model_meta.get("raw_model_ids", []),
            "ai_setup_prompt": setup_prompts.get(eid, setup_prompts["all"]),
        })

    _CLI_DETECT_CACHE[cache_key] = (now_ts, runtimes)
    return json.loads(json.dumps(runtimes))


def install_cli_agent(engine_id: str, custom_paths: dict[str, str] | None = None) -> dict[str, Any]:
    eid = _clean(engine_id).lower()
    if eid not in {"codex", "claude", "agy"}:
        raise ValueError("不支持自动安装该引擎")
    env = _build_enriched_env()
    home = Path.home()

    if eid == "agy":
        if sys.platform == "win32":
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "irm https://antigravity.google/cli/install.ps1 | iex"],
                capture_output=True,
                text=True,
                timeout=180,
                env=env,
            )
        else:
            req = urllib.request.Request(
                "https://antigravity.google/cli/install.sh",
                headers={"User-Agent": "KlongStudio/1.0", "Connection": "close"},
            )
            with urllib.request.urlopen(req, timeout=20, context=_ssl_context()) as resp:
                script_bytes = resp.read(524288)
            proc = subprocess.run(
                ["/bin/bash"],
                input=script_bytes.decode("utf-8", errors="replace"),
                capture_output=True,
                text=True,
                timeout=180,
                env=env,
            )
    else:
        npm_bin = _find_cli_binary("npm")
        if not npm_bin:
            raise ValueError("未在本机检测到 Node.js / npm，请先安装 Node.js 或手动运行安装命令")
        pkg = "@openai/codex" if eid == "codex" else "@anthropic-ai/claude-code"
        if sys.platform == "win32":
            cmd = [npm_bin, "install", "-g", pkg]
        else:
            prefix_dir = home / ".local"
            prefix_dir.mkdir(parents=True, exist_ok=True)
            cmd = [npm_bin, "install", "-g", "--prefix", str(prefix_dir), pkg]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=240,
            stdin=subprocess.DEVNULL,
            env=env,
        )

    runtimes = detect_cli_agents(custom_paths, force=True)
    matched = next((r for r in runtimes if r["id"] == eid), None)
    if proc.returncode != 0 and not (matched and matched.get("available")):
        err_tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-500:]
        raise ValueError(f"自动安装未完成：{err_tail or f'退出码 {proc.returncode}'}")
    return {
        "ok": bool(matched and matched.get("available")),
        "engine": eid,
        "runtimes": runtimes,
        "log": ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-600:],
    }


def _strip_html_to_text(raw_html: str) -> str:
    cleaned = re.sub(r"(?is)<(script|style|noscript|svg|iframe|header|footer|nav)[^>]*>.*?</\1>", " ", raw_html)
    cleaned = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>|</tr>", "\n", cleaned)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = htmllib.unescape(cleaned)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in cleaned.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _validate_public_web_url(url_str: str) -> str:
    raw = str(url_str or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("仅支持公网 http:// 或 https:// 网页链接")
    host = parsed.hostname.strip().lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("出于安全保护，禁止访问本地或内网地址")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme.lower() == "https" else 80), proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise ValueError(f"域名解析失败：{host}") from exc
    for info in infos:
        addr_str = info[4][0]
        ip_obj = ipaddress.ip_address(addr_str.split("%")[0])
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError("出于安全保护，禁止访问内网或保留网段地址")
    return raw


def execute_web_search(query: str, max_results: int = 6) -> dict[str, Any]:
    q = _clean(query)[:200]
    if not q:
        return {"error": "query is required"}
    limit = max(1, min(10, int(max_results or 6)))
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", q))
    encoded = urllib.parse.quote(q)
    ctx = _ssl_context()

    def _fetch_gnews() -> list[dict[str, str]]:
        hl = "zh-CN&gl=CN&ceid=CN:zh-Hans" if has_cjk else "en-US&gl=US&ceid=US:en"
        url = f"https://news.google.com/rss/search?q={encoded}&hl={hl}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Connection": "close"})
        with urllib.request.urlopen(req, timeout=6.5, context=ctx) as resp:
            root = ET.fromstring(resp.read(262144))
        items: list[dict[str, str]] = []
        for it in root.findall("./channel/item")[:limit]:
            title = _clean(it.findtext("title"))
            link = _clean(it.findtext("link"))
            pub = _clean(it.findtext("pubDate"))
            src = _clean(it.findtext("source")) or "Google News"
            desc = _strip_html_to_text(it.findtext("description") or "")[:240]
            if title and link:
                items.append({"title": title, "url": link, "snippet": desc, "source": src, "published_at": pub})
        return items

    def _fetch_wiki() -> list[dict[str, str]]:
        wiki_host = "zh.wikipedia.org" if has_cjk else "en.wikipedia.org"
        url = f"https://{wiki_host}/w/api.php?action=query&list=search&srsearch={encoded}&srlimit=4&utf8=1&format=json"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "XiaoAnStudio/1.0 (https://docs.22codex.xyz; creative-studio)", "Connection": "close"},
        )
        with urllib.request.urlopen(req, timeout=6.0, context=ctx) as resp:
            data = json.loads(resp.read(131072).decode("utf-8", errors="replace"))
        items: list[dict[str, str]] = []
        for s in (data.get("query") or {}).get("search") or []:
            title = _clean(s.get("title"))
            snippet = _strip_html_to_text(str(s.get("snippet") or ""))[:240]
            if title:
                page_url = f"https://{wiki_host}/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
                items.append({"title": f"{title} - Wikipedia", "url": page_url, "snippet": snippet, "source": "Wikipedia", "published_at": ""})
        return items

    def _fetch_bing_rss() -> list[dict[str, str]]:
        lang = "zh-CN" if has_cjk else "en-US"
        url = f"https://www.bing.com/search?format=rss&setlang={lang}&q={encoded}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Connection": "close"})
        with urllib.request.urlopen(req, timeout=6.0, context=ctx) as resp:
            root = ET.fromstring(resp.read(196608))
        items: list[dict[str, str]] = []
        for it in root.findall("./channel/item")[:limit]:
            title = _clean(it.findtext("title"))
            link = _clean(it.findtext("link"))
            desc = _strip_html_to_text(it.findtext("description") or "")[:240]
            if title and link:
                items.append({"title": title, "url": link, "snippet": desc, "source": "Web", "published_at": _clean(it.findtext("pubDate"))})
        return items

    merged: list[dict[str, str]] = []
    seen_titles: set[str] = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(fn) for fn in (_fetch_gnews, _fetch_wiki, _fetch_bing_rss)]
        for fut in futs:
            try:
                for row in fut.result(timeout=7.5):
                    key = row["title"].casefold()[:48]
                    if key in seen_titles:
                        continue
                    seen_titles.add(key)
                    merged.append(row)
                    if len(merged) >= limit:
                        break
            except Exception:
                continue
            if len(merged) >= limit:
                break

    return {
        "ok": True,
        "query": q,
        "count": len(merged),
        "results": merged[:limit],
    }


class _PublicWebRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_web_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def execute_fetch_webpage(url_str: str, max_chars: int = 7000) -> dict[str, Any]:
    safe_url = _validate_public_web_url(url_str)
    cap = max(1000, min(15000, int(max_chars or 7000)))
    ctx = _ssl_context()

    # Primary: Jina Reader clean Markdown extraction
    try:
        jina_url = f"https://r.jina.ai/{safe_url}"
        req = urllib.request.Request(
            jina_url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; KlongStudio/1.0)",
                "X-Return-Format": "markdown",
                "Connection": "close",
            },
        )
        with urllib.request.urlopen(req, timeout=9.0, context=ctx) as resp:
            text = resp.read(524288).decode("utf-8", errors="replace").strip()
        if len(text) >= 80:
            title_match = re.search(r"^Title:\s*(.+)$", text, re.M)
            title = _clean(title_match.group(1)) if title_match else safe_url
            return {
                "ok": True,
                "url": safe_url,
                "title": title[:160],
                "content": text[:cap],
                "truncated": len(text) > cap,
            }
    except Exception:
        pass

    # Fallback: Direct HTTP fetch & HTML text extraction (with redirect SSRF validation)
    try:
        req = urllib.request.Request(
            safe_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
                "Connection": "close",
            },
        )
        opener = urllib.request.build_opener(
            _PublicWebRedirectHandler(),
            urllib.request.HTTPSHandler(context=ctx),
        )
        with opener.open(req, timeout=8.5) as resp:
            _validate_public_web_url(resp.geturl())
            raw = resp.read(524288).decode("utf-8", errors="replace")
        t_match = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
        title = _clean(_strip_html_to_text(t_match.group(1))) if t_match else safe_url
        body_text = _strip_html_to_text(raw)
        return {
            "ok": True,
            "url": safe_url,
            "title": title[:160],
            "content": body_text[:cap],
            "truncated": len(body_text) > cap,
        }
    except Exception as exc:
        return {"error": f"网页读取失败：{exc}"}


def _split_inline_think(raw_text: str) -> tuple[str, str, bool]:
    """Split leading <think>...</think> blocks from content if present."""
    if not raw_text.lstrip().startswith("<think>"):
        return "", raw_text, True
    stripped = raw_text.lstrip()
    end_idx = stripped.find("</think>")
    if end_idx == -1:
        return stripped[len("<think>"):], "", False
    think_part = stripped[len("<think>"):end_idx].strip()
    rest_part = stripped[end_idx + len("</think>"):].lstrip()
    return think_part, rest_part, True


class _ProcessStreamHandle:
    """Adapter allowing cancel_session() to terminate an active CLI subprocess."""

    def __init__(self, proc: subprocess.Popen[Any]) -> None:
        self.proc = proc

    def close(self) -> None:
        if self.proc.poll() is not None:
            return
        try:
            self.proc.terminate()
            self.proc.wait(timeout=1.5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


class AgentManager:
    """Persist chat sessions and execute streaming tool-calling turns with live thinking and cancellation."""

    def __init__(
        self,
        output_dir: Path,
        *,
        dispatch_job: Callable[[dict[str, Any]], dict[str, Any]],
        list_assets: Callable[[str, int], list[dict[str, Any]]],
        resolve_chat_connection: Callable[[str, str], dict[str, Any]],
        default_image_model: Callable[[], str],
        default_video_model: Callable[[], str],
        available_image_models: Callable[[], list[str]] | None = None,
        available_video_models: Callable[[], list[str]] | None = None,
        resolve_asset_vision: Callable[[str], tuple[str, str] | None] | None = None,
        resolve_asset_path: Callable[[str], Path | None] | None = None,
        search_prompts: Callable[[str, str, int], list[dict[str, Any]]] | None = None,
        cli_agent_paths: Callable[[], dict[str, str]] | None = None,
        allow_host_cli: bool = True,
    ) -> None:
        self.lock = threading.RLock()
        self.output_dir = output_dir.resolve()
        self.dispatch_job = dispatch_job
        self.list_assets = list_assets
        self.resolve_chat_connection = resolve_chat_connection
        self.default_image_model = default_image_model
        self.default_video_model = default_video_model
        self.available_image_models = available_image_models or (lambda: [])
        self.available_video_models = available_video_models or (lambda: [])
        self.resolve_asset_vision = resolve_asset_vision
        self.resolve_asset_path = resolve_asset_path
        self.search_prompts = search_prompts or (lambda _kw, _cat, _lim: [])
        self.cli_agent_paths = cli_agent_paths or (lambda: {})
        self.allow_host_cli = bool(allow_host_cli)
        self.sessions: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._active_streams: dict[str, Any] = {}
        self._pending_approvals: dict[str, dict[str, Any]] = {}
        self.load()

    @property
    def storage_path(self) -> Path:
        return self.output_dir / ".xiaoan" / "agent_sessions.json"

    def set_output_dir(self, output_dir: Path) -> None:
        with self.lock:
            self.output_dir = output_dir.resolve()
            self.sessions = {}
            self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.storage_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("sessions"), list):
                loaded: dict[str, dict[str, Any]] = {}
                for item in raw["sessions"]:
                    if isinstance(item, dict) and _clean(item.get("id")):
                        if item.get("status") == "running":
                            item["status"] = "idle"
                        cur_title = _clean(item.get("title"))
                        if not cur_title or cur_title.lower() in GREETING_WORDS or cur_title in {"新对话", "新创作对话"}:
                            for m in item.get("messages") or []:
                                if isinstance(m, dict) and m.get("role") == "user":
                                    cand, ok = _heuristic_title(str(m.get("content") or ""))
                                    if ok:
                                        item["title"] = cand
                                        item["has_topic"] = True
                                        break
                        loaded[_clean(item["id"])] = item
                self.sessions = loaded
        except (OSError, ValueError):
            self.sessions = {}

    def persist(self) -> None:
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(
            self.sessions.values(),
            key=lambda s: str(s.get("updated_at") or s.get("created_at") or ""),
            reverse=True,
        )[:60]
        temp = self.storage_path.with_name(f".{self.storage_path.name}.{secrets.token_hex(4)}.tmp")
        temp.write_text(json.dumps({"sessions": ordered}, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            temp.replace(self.storage_path)
        finally:
            temp.unlink(missing_ok=True)

    def list_runtimes(self, *, force: bool = False) -> list[dict[str, Any]]:
        if not self.allow_host_cli:
            return [
                {
                    "id": "api",
                    "name": "小安 Agent",
                    "badge": "内置联网",
                    "available": True,
                    "binary": "",
                    "version": "",
                    "custom_path": "",
                    "install_cmd": "",
                    "can_auto_install": False,
                    "desktop_note": "",
                    "description": "工作台内置智能体，自带免配置联网搜索、读网页、检索提示词库与生图/视频工具调度",
                    "default_model": "",
                    "default_effort": "auto",
                    "models": [],
                    "ai_setup_prompt": "",
                }
            ]
        return detect_cli_agents(self.cli_agent_paths(), force=force, output_dir=self.output_dir)

    def setup_prompts(self) -> dict[str, str]:
        if not self.allow_host_cli:
            return {}
        return build_ai_setup_prompts(self.output_dir)

    def install_runtime(self, engine_id: str) -> dict[str, Any]:
        if not self.allow_host_cli:
            raise ValueError("当前账号无权操作宿主机 CLI")
        res = install_cli_agent(engine_id, self.cli_agent_paths())
        res["runtimes"] = self.list_runtimes(force=True)
        res["setup_prompts"] = self.setup_prompts()
        return res

    def list_sessions(self) -> dict[str, Any]:
        with self.lock:
            ordered = sorted(
                self.sessions.values(),
                key=lambda s: str(s.get("updated_at") or s.get("created_at") or ""),
                reverse=True,
            )
            summaries = [
                {
                    "id": s["id"],
                    "title": s.get("title") or "新对话",
                    "engine": s.get("engine") or "api",
                    "model": s.get("model") or "",
                    "status": s.get("status") or "idle",
                    "created_at": s.get("created_at") or "",
                    "updated_at": s.get("updated_at") or "",
                    "message_count": len(s.get("messages") or []),
                }
                for s in ordered
            ]
        return {
            "sessions": summaries,
            "runtimes": self.list_runtimes(force=False),
            "setup_prompts": self.setup_prompts(),
        }

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.lock:
            session = self.sessions.get(_clean(session_id))
            return json.loads(json.dumps(session)) if session else None

    def replace_session_job(self, session_id: str, old_job_id: str, new_job: dict[str, Any]) -> None:
        sid = _clean(session_id)
        old_id = _clean(old_job_id)
        new_id = _clean(new_job.get("id"))
        if not sid or not old_id or not new_id:
            return
        with self.lock:
            sess = self.sessions.get(sid)
            if not sess:
                return
            changed = False
            for m in sess.get("messages") or []:
                for jref in m.get("jobs") or []:
                    if _clean(jref.get("id")) == old_id:
                        jref["id"] = new_id
                        jref["model"] = new_job.get("model") or jref.get("model")
                        changed = True
                for tc in m.get("tool_calls") or []:
                    out = tc.get("output")
                    if isinstance(out, dict) and _clean(out.get("job_id")) == old_id:
                        out["job_id"] = new_id
                        out["model"] = new_job.get("model") or out.get("model")
                        out["status"] = new_job.get("status") or "queued"
                        tc["status"] = "done"
                        changed = True
            if changed:
                sess["updated_at"] = _now_iso()
                self.persist()

    def cancel_session(self, session_id: str) -> dict[str, Any]:
        sid = _clean(session_id)
        with self.lock:
            session = self.sessions.get(sid)
            if not session:
                raise ValueError("对话不存在")
            ev = self._cancel_events.get(sid)
            if ev:
                ev.set()
            for p_key, p_val in list(self._pending_approvals.items()):
                if p_val.get("session_id") == sid:
                    p_val["decision"] = "cancel"
                    p_val["event"].set()
                    self._pending_approvals.pop(p_key, None)
            stream = self._active_streams.pop(sid, None)
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        with self.lock:
            session = self.sessions.get(sid)
            if session:
                session["status"] = "idle"
                session["updated_at"] = _now_iso()
                msgs = session.get("messages") or []
                if msgs and msgs[-1].get("role") == "assistant" and msgs[-1].get("status") == "streaming":
                    msgs[-1]["status"] = "stopped"
                    msgs[-1]["stopped"] = True
                    msgs[-1]["thinking_done"] = True
                    if not msgs[-1].get("content") and not msgs[-1].get("jobs"):
                        msgs[-1]["content"] = "已停止生成"
                self.persist()
                return json.loads(json.dumps(session))
        return {"id": sid, "cancelled": True}

    def delete_session(self, session_id: str) -> dict[str, Any]:
        sid = _clean(session_id)
        with self.lock:
            if sid not in self.sessions:
                raise ValueError("对话不存在")
            ev = self._cancel_events.pop(sid, None)
            if ev:
                ev.set()
            for p_key, p_val in list(self._pending_approvals.items()):
                if p_val.get("session_id") == sid:
                    p_val["decision"] = "cancel"
                    p_val["event"].set()
                    self._pending_approvals.pop(p_key, None)
            stream = self._active_streams.pop(sid, None)
            self.sessions.pop(sid, None)
            self.persist()
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        return {"id": sid, "deleted": True}

    def send_message(self, payload: dict[str, Any]) -> dict[str, Any]:
        message_text = str(payload.get("message") or "").strip()
        if not message_text or len(message_text) > 32_000:
            raise ValueError("请输入对话内容（不超过 32,000 字）")
        raw_engine = _clean(payload.get("engine")).lower() or "api"
        engine = raw_engine if raw_engine in {"api", "codex", "claude", "agy"} else "api"
        model = _clean(payload.get("model"))
        raw_effort = _clean(payload.get("reasoning_effort")).lower()
        reasoning_effort = raw_effort if raw_effort in {"auto", "low", "medium", "high", "xhigh", "max", "ultra"} else "auto"
        connection_id = _clean(payload.get("connection_id"))
        auto_approve = bool(payload.get("auto_approve"))
        preferred_img = _clean(payload.get("preferred_image_model"))
        preferred_img_conn = _clean(payload.get("preferred_image_connection_id"))
        preferred_vid = _clean(payload.get("preferred_video_model"))
        preferred_vid_conn = _clean(payload.get("preferred_video_connection_id"))
        attached_assets = [
            _clean(item) for item in (payload.get("asset_ids") or []) if _clean(item)
        ][:8]
        if engine == "api" and not model:
            raise ValueError("请先选择一个对话模型")
        if engine != "api":
            if not self.allow_host_cli:
                raise ValueError("当前账号仅允许使用内置「小安 Agent」，禁止调用宿主机本地 CLI")
            rt_map = {r["id"]: r for r in self.list_runtimes(force=False)}
            rt = rt_map.get(engine)
            if not rt or not rt.get("available"):
                hint = (rt or {}).get("install_cmd") or engine
                raise ValueError(f"本机尚未检测到 {(rt or {}).get('name', engine)} CLI，请先安装（{hint}）或在连接配置中复制 AI 自动配置文案")
            if not model or model in {"native", "default"} or "codex-cli" in model.lower() or "claude-code" in model.lower():
                model = str(rt.get("default_model") or ((rt.get("models") or [{}])[0].get("id")) or "")
            if reasoning_effort == "auto" and _clean(rt.get("default_effort")).lower() not in {"", "auto"}:
                reasoning_effort = _clean(rt.get("default_effort")).lower()

        with self.lock:
            sid = _clean(payload.get("session_id"))
            session = self.sessions.get(sid) if sid else None
            if session and session.get("status") in {"running", "awaiting_approval"}:
                raise ValueError("当前对话正在处理或等待审批中，请先完成审批或点击停止")
            now = _now_iso()
            if not session:
                sid = secrets.token_hex(8)
                initial_title, has_topic = _heuristic_title(message_text)
                session = {
                    "id": sid,
                    "title": initial_title,
                    "title_generated": False,
                    "has_topic": has_topic,
                    "engine": engine,
                    "cli_session_id": "",
                    "model": model,
                    "reasoning_effort": reasoning_effort,
                    "connection_id": connection_id,
                    "status": "running",
                    "created_at": now,
                    "updated_at": now,
                    "error": "",
                    "messages": [],
                }
                self.sessions[sid] = session
            else:
                if session.get("engine") != engine:
                    session["cli_session_id"] = ""
                session["engine"] = engine
                if model:
                    session["model"] = model
                session["reasoning_effort"] = reasoning_effort
                if connection_id:
                    session["connection_id"] = connection_id
                if not session.get("has_topic"):
                    cand_title, has_topic = _heuristic_title(message_text)
                    if has_topic:
                        session["title"] = cand_title
                        session["has_topic"] = True
                session["status"] = "running"
                session["updated_at"] = now
                session["error"] = ""

            user_msg: dict[str, Any] = {
                "id": secrets.token_hex(6),
                "role": "user",
                "content": message_text,
                "asset_ids": attached_assets,
                "created_at": now,
            }
            assistant_msg_id = secrets.token_hex(6)
            assistant_msg: dict[str, Any] = {
                "id": assistant_msg_id,
                "role": "assistant",
                "engine": engine,
                "model": model,
                "reasoning_effort": reasoning_effort,
                "status": "streaming",
                "thinking": "",
                "has_reasoning": False,
                "reasoning_tokens": 0,
                "thinking_done": False,
                "thinking_seconds": 0,
                "content": "",
                "tool_calls": [],
                "jobs": [],
                "stopped": False,
                "created_at": now,
            }
            session["messages"].append(user_msg)
            session["messages"].append(assistant_msg)
            cancel_ev = threading.Event()
            self._cancel_events[sid] = cancel_ev
            self.persist()
            snapshot = json.loads(json.dumps(session))

        threading.Thread(
            target=copy_context().run,
            args=(
                self._run_turn, sid,
                assistant_msg_id,
                engine,
                model,
                reasoning_effort,
                connection_id,
                attached_assets,
                cancel_ev,
                auto_approve,
                preferred_img,
                preferred_vid,
                preferred_img_conn,
                preferred_vid_conn,
            ),
            daemon=True,
        ).start()
        return snapshot

    def _prepare_tool_proposal(
        self,
        name: str,
        raw_args: dict[str, Any],
        preferred_img: str = "",
        preferred_vid: str = "",
        preferred_img_conn: str = "",
        preferred_vid_conn: str = "",
        attached_assets: list[str] | None = None,
    ) -> dict[str, Any]:
        args = dict(raw_args or {})
        if attached_assets and name == "generate_image" and not args.get("reference_asset_ids"):
            args["reference_asset_ids"] = list(attached_assets)
        elif attached_assets and name == "generate_video":
            att_imgs: list[str] = []
            att_vids: list[str] = []
            for aid in attached_assets:
                asset = self.gallery.get_asset(_clean(aid)) if getattr(self, "gallery", None) else None
                if asset and asset.get("media_type") == "video":
                    att_vids.append(_clean(aid))
                else:
                    att_imgs.append(_clean(aid))
            if att_imgs and not args.get("reference_asset_ids"):
                args["reference_asset_ids"] = att_imgs
            if att_vids and not args.get("reference_video_asset_ids"):
                args["reference_video_asset_ids"] = att_vids
        if name == "generate_image":
            img_pool = self.available_image_models()
            req_m = _clean(args.get("model"))
            if req_m not in IMAGE_MODELS or (img_pool and req_m not in img_pool):
                req_m = preferred_img if (preferred_img in IMAGE_MODELS and (not img_pool or preferred_img in img_pool)) else self.default_image_model()
            args["model"] = req_m
            if not _clean(args.get("connection_id")) and preferred_img_conn and (not preferred_img or req_m == preferred_img):
                args["connection_id"] = preferred_img_conn
            args["size"] = _clean(args.get("size") or args.get("resolution")) or default_size(req_m)
            args["resolution"] = args["size"]
            args.setdefault("count", 1)
        elif name == "generate_video":
            vid_pool = self.available_video_models()
            req_m = _clean(args.get("model"))
            if not req_m or (vid_pool and req_m not in vid_pool):
                req_m = preferred_vid if (preferred_vid and (not vid_pool or preferred_vid in vid_pool)) else self.default_video_model()
            if req_m == "happywan":
                args["model"] = req_m
                args.setdefault("resolution", "720p")
                args.setdefault("seconds", 5)
                args.setdefault("aspect_ratio", "adaptive" if args.get("reference_videos") or args.get("reference_video_asset_ids") else "16:9")
                args.setdefault("task_mode", "generate")
                if not _clean(args.get("connection_id")) and preferred_vid_conn and (not preferred_vid or req_m == preferred_vid):
                    args["connection_id"] = preferred_vid_conn
                return args
            spec = video_model_spec(req_m)
            allowed_res = [str(r).lower() for r in (spec.get("resolutions") or ["720p"])]
            req_res = _clean(args.get("resolution")).lower() or allowed_res[0]
            if req_res not in allowed_res:
                req_res = "768p" if (req_res == "720p" and "768p" in allowed_res) else ("720p" if "720p" in allowed_res else allowed_res[0])
            allowed_ratios = list(spec.get("ratios") or ["16:9"])
            req_ratio = _clean(args.get("aspect_ratio")) or allowed_ratios[0]
            if req_ratio not in allowed_ratios:
                req_ratio = allowed_ratios[0]
            min_s = int(spec.get("min_seconds") or 2)
            max_s = int(spec.get("max_seconds") or 30)
            def_s = int(spec.get("default_seconds") or 5)
            args["model"] = req_m
            if not _clean(args.get("connection_id")) and preferred_vid_conn and (not preferred_vid or req_m == preferred_vid):
                args["connection_id"] = preferred_vid_conn
            args["resolution"] = req_res
            args["aspect_ratio"] = req_ratio
            args["seconds"] = max(min_s, min(max_s, int(args.get("seconds") or def_s)))
        return args

    def approve_tool_call(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        sid = _clean(session_id)
        call_id = _clean(payload.get("call_id"))
        decision = _clean(payload.get("decision")).lower()
        if decision not in {"approve", "reject"}:
            raise ValueError("decision must be approve or reject")
        overrides = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
        auto_approve_rest = bool(payload.get("auto_approve"))

        with self.lock:
            session = self.sessions.get(sid)
            if not session:
                raise ValueError("对话不存在")
            pending = self._pending_approvals.get(call_id) if call_id else None
            if pending and pending.get("session_id") != sid:
                raise ValueError("审批所属的对话不匹配")
            if not pending and not call_id:
                for p_val in self._pending_approvals.values():
                    if p_val.get("session_id") == sid:
                        pending = p_val
                        break
            if pending:
                pending["decision"] = decision
                pending["arguments"] = overrides
                pending["approval_context"] = copy_context()
                pending["auto_approve_rest"] = auto_approve_rest
                session["status"] = "running"
                session["updated_at"] = _now_iso()
                pending["event"].set()
                return json.loads(json.dumps(session))

            # Fallback for offline/restarted sessions whose thread is no longer active
            for m in reversed(session.get("messages") or []):
                if m.get("role") != "assistant":
                    continue
                for tc in m.get("tool_calls") or []:
                    if tc.get("status") == "awaiting_approval" and (not call_id or tc.get("id") == call_id):
                        merged = {**(tc.get("arguments") or {}), **{k: v for k, v in overrides.items() if v is not None}}
                        tc["arguments"] = merged
                        if decision == "reject":
                            tc["status"] = "rejected"
                            tc["output"] = {"rejected": True, "note": "已取消本次工具调用"}
                            m["content"] = m.get("content") or "已取消本次工具调用，如需调整模型或创意请随时告诉我。"
                        else:
                            created_jobs = list(m.get("jobs") or [])
                            t_out = self._execute_tool(str(tc.get("name") or ""), merged, created_jobs)
                            tc["status"] = "error" if t_out.get("error") else "done"
                            tc["output"] = t_out
                            m["jobs"] = created_jobs
                            m["content"] = m.get("content") or f"已按所选模型 `{merged.get('model', '')}` 提交任务，可在右侧工具执行台实时查看进度。"
                        m["status"] = "done"
                        session["status"] = "idle"
                        session["updated_at"] = _now_iso()
                        self.persist()
                        return json.loads(json.dumps(session))
            raise ValueError("当前没有待审批的工具调用")

    def _run_or_await_tool(
        self,
        session_id: str,
        msg_id: str,
        call_id: str,
        t_name: str,
        raw_args: dict[str, Any],
        tool_traces: list[dict[str, Any]],
        created_jobs: list[dict[str, Any]],
        cancel_ev: threading.Event,
        approval_state: dict[str, Any],
    ) -> dict[str, Any]:
        proposed = self._prepare_tool_proposal(
            t_name,
            raw_args,
            approval_state.get("preferred_img", ""),
            approval_state.get("preferred_vid", ""),
            approval_state.get("preferred_img_conn", ""),
            approval_state.get("preferred_vid_conn", ""),
            approval_state.get("attached_assets"),
        )
        needs_approval = t_name in {"generate_image", "generate_video"} and not approval_state.get("auto_approve", False)

        if not needs_approval:
            trace_entry: dict[str, Any] = {"id": call_id, "name": t_name, "arguments": proposed, "status": "running", "output": None}
            tool_traces.append(trace_entry)
            self._update_live_msg(session_id, msg_id, lambda m: m.update({"tool_calls": list(tool_traces)}))
            t_out = self._execute_tool(t_name, proposed, created_jobs)
            trace_entry["status"] = "error" if t_out.get("error") else "done"
            trace_entry["output"] = t_out
            self._update_live_msg(session_id, msg_id, lambda m: m.update({
                "tool_calls": list(tool_traces),
                "jobs": list(created_jobs),
            }))
            return t_out

        # Pause and wait for user approval & model selection in AgentInspector
        ev = threading.Event()
        trace_entry = {"id": call_id, "name": t_name, "arguments": proposed, "status": "awaiting_approval", "output": None}
        tool_traces.append(trace_entry)
        with self.lock:
            self._pending_approvals[call_id] = {
                "session_id": session_id,
                "event": ev,
                "decision": "",
                "arguments": {},
                "auto_approve_rest": False,
            }
            sess = self.sessions.get(session_id)
            if sess:
                sess["status"] = "awaiting_approval"
            self._update_live_msg(session_id, msg_id, lambda m: m.update({"tool_calls": list(tool_traces)}))
            self.persist()

        try:
            while not ev.wait(timeout=0.5):
                if cancel_ev.is_set():
                    raise AgentCancelledError()
                if ev.is_set():
                    break
        finally:
            with self.lock:
                resolved = self._pending_approvals.pop(call_id, None) or {}

        if cancel_ev.is_set() or resolved.get("decision") == "cancel":
            raise AgentCancelledError()

        if resolved.get("auto_approve_rest"):
            approval_state["auto_approve"] = True

        overrides = resolved.get("arguments") if isinstance(resolved.get("arguments"), dict) else {}
        final_args = self._prepare_tool_proposal(
            t_name,
            {**proposed, **{k: v for k, v in overrides.items() if v is not None and v != ""}},
            str(overrides.get("model") or approval_state.get("preferred_img", "")),
            str(overrides.get("model") or approval_state.get("preferred_vid", "")),
        )
        if overrides.get("model"):
            final_args["model"] = _clean(overrides["model"])
        if overrides.get("prompt"):
            final_args["prompt"] = str(overrides["prompt"]).strip()

        with self.lock:
            sess = self.sessions.get(session_id)
            if sess:
                sess["status"] = "running"

        if resolved.get("decision") == "reject":
            trace_entry["arguments"] = final_args
            trace_entry["status"] = "rejected"
            t_out = {"rejected": True, "note": "用户取消了本次工具调用，请简短回应用户并询问是否需要调整方案。"}
            trace_entry["output"] = t_out
            self._update_live_msg(session_id, msg_id, lambda m: m.update({"tool_calls": list(tool_traces)}))
            return t_out

        trace_entry["arguments"] = final_args
        trace_entry["status"] = "running"
        self._update_live_msg(session_id, msg_id, lambda m: m.update({"tool_calls": list(tool_traces)}))
        t_out = resolved["approval_context"].run(self._execute_tool, t_name, final_args, created_jobs)
        trace_entry["status"] = "error" if t_out.get("error") else "done"
        trace_entry["output"] = t_out
        self._update_live_msg(session_id, msg_id, lambda m: m.update({
            "tool_calls": list(tool_traces),
            "jobs": list(created_jobs),
        }))
        return t_out

    def _update_live_msg(self, session_id: str, msg_id: str, mutator: Callable[[dict[str, Any]], None]) -> None:
        with self.lock:
            session = self.sessions.get(session_id)
            if not session:
                return
            for m in reversed(session.get("messages") or []):
                if m.get("id") == msg_id:
                    mutator(m)
                    session["updated_at"] = _now_iso()
                    break

    def _execute_tool(self, name: str, args: dict[str, Any], created_jobs: list[dict[str, Any]]) -> dict[str, Any]:
        if name == "web_search":
            return execute_web_search(
                str(args.get("query") or ""),
                int(args.get("max_results") or 6),
            )

        if name == "fetch_webpage":
            try:
                return execute_fetch_webpage(
                    str(args.get("url") or ""),
                    int(args.get("max_chars") or 7000),
                )
            except Exception as exc:
                return {"error": str(exc)}

        if name == "search_prompt_library":
            kw = _clean(args.get("keyword"))
            cat = _clean(args.get("category"))
            lim = max(1, min(8, int(args.get("limit") or 5)))
            items = self.search_prompts(kw, cat, lim)
            return {
                "ok": True,
                "keyword": kw,
                "count": len(items),
                "prompts": items,
            }

        if name == "list_studio_assets":
            mtype = _clean(args.get("media_type")) or "all"
            limit = max(1, min(20, int(args.get("limit") or 8)))
            assets = self.list_assets(mtype, limit)
            return {
                "count": len(assets),
                "assets": [
                    {
                        "id": a["id"],
                        "media_type": a.get("media_type", "image"),
                        "name": a.get("name", ""),
                        "model": a.get("model", ""),
                        "prompt": (a.get("prompt") or "")[:160],
                        "remote_url": a.get("remote_url", ""),
                    }
                    for a in assets
                ],
            }

        if name == "generate_image":
            prompt = str(args.get("prompt") or "").strip()
            img_model = _clean(args.get("model")) or self.default_image_model()
            size = _clean(args.get("size") or args.get("resolution"))
            count = args.get("count", 1)
            job_payload = {
                "media_type": "image", "model": img_model, "prompt": prompt, "size": size,
                "connection_id": _clean(args.get("connection_id")), "count": count,
                "reference_images": args.get("reference_images") or [],
                "reference_asset_ids": args.get("reference_asset_ids") or [],
                "provider_options": args.get("provider_options") or {}, "filename": "agent-image",
            }
            try:
                job = self.dispatch_job(job_payload)
            except Exception as exc:
                return {"error": str(exc)}
            created_jobs.append({
                "id": job["id"],
                "media_type": "image",
                "model": job["model"],
                "connection_id": job.get("connection_id", ""),
                "connection_name": job.get("connection_name", ""),
                "prompt": prompt,
                "resolution": job.get("size") or size,
                "provider_options": job.get("provider_options") or {},
                "reference_images": job.get("reference_images") or [],
                "size": size or job.get("size") or "",
                "count": count,
            })
            return {
                "ok": True,
                "job_id": job["id"],
                "media_type": "image",
                "model": job["model"],
                "connection_id": job.get("connection_id", ""),
                "connection_name": job.get("connection_name", ""),
                "resolution": job.get("size") or size,
                "provider_options": job.get("provider_options") or {},
                "reference_images": job.get("reference_images") or [],
                "count": count,
                "status": job["status"],
                "note": "生图任务已在后台启动，右侧执行台与对话卡片已同步实时渲染状态。",
            }

        if name == "generate_video":
            prompt = str(args.get("prompt") or "").strip()
            vid_model = _clean(args.get("model")) or self.default_video_model()
            if not vid_model:
                return {"error": "当前密钥下未检测到视频模型，请在右上角「设置 → 密钥」中添加包含视频模型的密钥。"}
            is_h3 = vid_model.lower() == "minimax-h3"
            if is_h3:
                vid_model = "MiniMax-H3"
            if not prompt and not is_h3:
                return {"error": "prompt is required"}
            if vid_model == "happywan" or vid_model.startswith("sdj-") or is_h3:
                resolution = args.get("resolution") or "720p"
                if vid_model == "happywan":
                    ratio = args.get("aspect_ratio") or ("adaptive" if args.get("reference_videos") or args.get("reference_video_asset_ids") else "16:9")
                elif vid_model.startswith("sdj-"):
                    ratio = _clean(args.get("aspect_ratio"))
                else:
                    ratio = args.get("aspect_ratio") or "16:9"
                seconds = args.get("seconds", 5)
            else:
                spec = video_model_spec(vid_model)
                allowed_res = [str(r).lower() for r in (spec.get("resolutions") or ["720p"])]
                req_res = _clean(args.get("resolution")).lower() or allowed_res[0]
                if req_res not in allowed_res:
                    if req_res == "720p" and "768p" in allowed_res:
                        resolution = "768p"
                    elif req_res == "1080p" and "1088p" in allowed_res:
                        resolution = "1088p"
                    elif "720p" in allowed_res:
                        resolution = "720p"
                    elif "1080p" in allowed_res:
                        resolution = "1080p"
                    else:
                        resolution = allowed_res[0]
                else:
                    resolution = req_res
                allowed_ratios = list(spec.get("ratios") or ["16:9"])
                req_ratio = _clean(args.get("aspect_ratio")) or allowed_ratios[0]
                ratio = req_ratio if req_ratio in allowed_ratios else allowed_ratios[0]
                min_s = int(spec.get("min_seconds") or 2)
                max_s = int(spec.get("max_seconds") or 30)
                def_s = int(spec.get("default_seconds") or 5)
                seconds = max(min_s, min(max_s, int(args.get("seconds") or def_s)))
            ref_ids = [_clean(x) for x in (args.get("reference_asset_ids") or []) if _clean(x)]
            ref_urls = [_clean(x) for x in (args.get("reference_images") or []) if _clean(x)]
            ref_vid_ids = [_clean(x) for x in (args.get("reference_video_asset_ids") or []) if _clean(x)]
            ref_vid_urls = [_clean(x) for x in (args.get("reference_videos") or []) if _clean(x)]
            ref_aud_urls = [_clean(x) for x in (args.get("reference_audios") or []) if _clean(x)]
            task_mode = _clean(args.get("task_mode")).lower() or "generate"
            if vid_model not in ("happywan", "sdj-2.5") and task_mode not in {"generate", "edit", "extend"}:
                task_mode = "generate"
            elif vid_model.startswith("sdj-") and vid_model != "sdj-2.5":
                task_mode = "generate"
            last_frame = _clean(args.get("last_frame"))
            last_frame_asset_id = _clean(args.get("last_frame_asset_id"))
            style_val = int(args.get("style") or 0) if args.get("style") else 0
            seed_val = args.get("seed")
            try:
                sdj_extra = {
                    k: args[k]
                    for k in (
                        "first_frame",
                        "generate_audio",
                        "return_last_frame",
                        "watermark",
                        "camera_fixed",
                        "prompt_extend",
                        "negative_prompt",
                        "frames",
                        "fps",
                        "service_tier",
                        "execution_expires_after",
                        "priority",
                        "output_format",
                        "draft",
                        "draft_task_id",
                    )
                    if k in args
                } if vid_model.startswith("sdj-") else {}
                h3_extra = {
                    k: args[k]
                    for k in ("first_frame", "use_context_ir", "skill_id", "mute_audio", "aigc_watermark")
                    if k in args
                } if is_h3 else {}
                extra_fields = (
                    {k: args[k] for k in ("first_frame", "generate_audio", "watermark") if k in args}
                    if vid_model == "happywan"
                    else (sdj_extra if vid_model.startswith("sdj-") else h3_extra)
                )
                job = self.dispatch_job({
                    "media_type": "video",
                    "model": vid_model,
                    "connection_id": _clean(args.get("connection_id")),
                    "prompt": prompt,
                    "task_mode": task_mode,
                    "seconds": seconds,
                    "resolution": resolution,
                    "aspect_ratio": ratio,
                    "reference_asset_ids": ref_ids,
                    "reference_images": ref_urls,
                    "reference_video_asset_ids": ref_vid_ids,
                    "reference_videos": ref_vid_urls,
                    "reference_audios": ref_aud_urls,
                    **extra_fields,
                    **({"last_frame": last_frame} if last_frame else {}),
                    **({"last_frame_asset_id": last_frame_asset_id} if last_frame_asset_id else {}),
                    **({"seed": seed_val if (vid_model == "happywan" or vid_model.startswith("sdj-")) else int(seed_val)} if (not is_h3 and seed_val is not None and str(seed_val).strip() != "") else {}),
                    "filename": "agent-video",
                })
            except Exception as exc:
                return {"error": str(exc)}
            created_jobs.append({
                "id": job["id"],
                "media_type": "video",
                "model": job["model"],
                "connection_id": job.get("connection_id", ""),
                "connection_name": job.get("connection_name", ""),
                "prompt": prompt,
                "aspect_ratio": ratio,
                "resolution": resolution,
                "seconds": seconds,
                **({"task_mode": task_mode} if (vid_model == "happywan" or vid_model == "sdj-2.5") else {}),
            })
            return {
                "ok": True,
                "job_id": job["id"],
                "media_type": "video",
                "model": job["model"],
                "connection_id": job.get("connection_id", ""),
                "connection_name": job.get("connection_name", ""),
                "aspect_ratio": ratio,
                "resolution": resolution,
                "seconds": seconds,
                **({"task_mode": task_mode} if (vid_model == "happywan" or vid_model == "sdj-2.5") else {}),
                "status": job["status"],
                "note": "视频任务已在后台启动，右侧执行台与对话卡片已同步实时渲染进度。",
            }

        return {"error": f"Unknown tool: {name}"}

    def _open_stream(
        self,
        session_id: str,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        cancel_ev: threading.Event,
        timeout: int = 120,
    ) -> Any:
        if cancel_ev.is_set():
            raise AgentCancelledError()
        m2a_headers = {}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_exc: Exception | None = None
        resp = None
        for attempt in range(2):
            if cancel_ev.is_set():
                raise AgentCancelledError()
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "User-Agent": "xiaoan-studio-agent/1.0",
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream, application/json",
                    **m2a_headers,
                    **headers,
                },
                method="POST",
            )
            try:
                resp = urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())
                break
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, ssl.SSLError, http.client.RemoteDisconnected, ConnectionResetError, OSError) as exc:
                last_exc = exc
                if attempt == 0 and not cancel_ev.is_set():
                    time.sleep(0.5)
                    continue
                raise
        assert resp is not None
        with self.lock:
            self._active_streams[session_id] = resp
        if cancel_ev.is_set():
            resp.close()
            raise AgentCancelledError()
        return resp

    def _stream_openai_step(
        self,
        session_id: str,
        msg_id: str,
        base_url: str,
        headers: dict[str, str],
        model: str,
        oai_messages: list[dict[str, Any]],
        cancel_ev: threading.Event,
        *,
        include_tools: bool = True,
        reasoning_effort: str = "",
        prior_content: str = "",
        prior_thinking: str = "",
    ) -> tuple[str, str, list[dict[str, Any]]]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": oai_messages,
            "stream": True,
        }
        if include_tools:
            payload["tools"] = OPENAI_TOOLS
            payload["tool_choice"] = "auto"
        eff_norm = _clean(reasoning_effort).lower()
        if eff_norm and eff_norm not in {"auto", "default"}:
            payload["reasoning_effort"] = "xhigh" if eff_norm in {"xhigh", "max", "ultra"} else eff_norm

        try:
            resp = self._open_stream(session_id, f"{base_url}/v1/chat/completions", headers, payload, cancel_ev)
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace")
            low_detail = detail.lower()
            if payload.get("reasoning_effort") and exc.code in {400, 422} and any(
                k in low_detail for k in ("reasoning_effort", "reasoning", "effort", "unsupported", "unknown", "unrecognized", "extra_forbidden")
            ):
                return self._stream_openai_step(
                    session_id, msg_id, base_url, headers, model, oai_messages, cancel_ev,
                    include_tools=include_tools, reasoning_effort="", prior_content=prior_content, prior_thinking=prior_thinking,
                )
            if include_tools and exc.code in {400, 422} and any(k in low_detail for k in ("tool", "function", "unsupported")):
                return self._stream_openai_step(
                    session_id, msg_id, base_url, headers, model, oai_messages, cancel_ev,
                    include_tools=False, reasoning_effort=reasoning_effort, prior_content=prior_content, prior_thinking=prior_thinking,
                )
            raise ValueError(f"对话接口返回 HTTP {exc.code}: {detail[:500]}") from exc
        except urllib.error.URLError as exc:
            if cancel_ev.is_set():
                raise AgentCancelledError() from exc
            raise ValueError(f"对话接口网络错误: {exc.reason}") from exc

        ctype = (resp.headers.get("Content-Type") or "").lower()
        step_raw_content = ""
        step_reasoning = ""
        tool_accum: dict[int, dict[str, Any]] = {}
        think_start: float | None = None

        try:
            if "text/event-stream" not in ctype:
                raw_bytes = resp.read(8 * 1024 * 1024)
                data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                choice = (data.get("choices") or [{}])[0] if isinstance(data, dict) else {}
                msg = choice.get("message") or {}
                step_reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or msg.get("thinking") or "")
                step_raw_content = str(msg.get("content") or "")
                inline_think, clean_body, _done = _split_inline_think(step_raw_content)
                full_think = "\n\n".join(p for p in [prior_thinking, step_reasoning, inline_think] if p).strip()
                full_body = "\n\n".join(p for p in [prior_content, clean_body] if p).strip()
                self._update_live_msg(session_id, msg_id, lambda m: m.update({
                    "thinking": full_think,
                    "thinking_done": True,
                    "content": full_body,
                }))
                calls = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
                return clean_body, full_think, calls

            while True:
                if cancel_ev.is_set():
                    raise AgentCancelledError()
                line_bytes = resp.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except ValueError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    err_obj = chunk["error"]
                    err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                    raise ValueError(f"流式响应错误: {err_msg}")

                choices = chunk.get("choices")
                if not isinstance(choices, list) or not choices:
                    continue
                delta = choices[0].get("delta") if isinstance(choices[0], dict) else None
                if not isinstance(delta, dict):
                    continue

                r_piece = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking") or ""
                if isinstance(r_piece, str) and r_piece:
                    if think_start is None:
                        think_start = time.time()
                    if step_reasoning.rstrip().endswith("**") and r_piece.lstrip().startswith("**"):
                        step_reasoning = step_reasoning.rstrip() + "\n\n" + r_piece.lstrip()
                    else:
                        step_reasoning += r_piece

                c_piece = delta.get("content")
                if isinstance(c_piece, str) and c_piece:
                    step_raw_content += c_piece

                tc_deltas = delta.get("tool_calls")
                if isinstance(tc_deltas, list):
                    for tc in tc_deltas:
                        if not isinstance(tc, dict):
                            continue
                        idx = int(tc.get("index") or 0)
                        entry = tool_accum.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        if tc.get("id"):
                            entry["id"] = str(tc["id"])
                        fn = tc.get("function")
                        if isinstance(fn, dict):
                            if fn.get("name"):
                                entry["function"]["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                entry["function"]["arguments"] += str(fn["arguments"])

                inline_think, clean_body, inline_done = _split_inline_think(step_raw_content)
                if inline_think and think_start is None:
                    think_start = time.time()
                combined_think = "\n\n".join(p for p in [prior_thinking, step_reasoning, inline_think] if p)
                combined_body = "\n\n".join(p for p in [prior_content, clean_body] if p.strip()) if clean_body else prior_content
                is_think_done = bool(clean_body or tool_accum) and inline_done
                elapsed_s = round(time.time() - think_start, 1) if think_start is not None else 0

                def _apply(
                    m: dict[str, Any],
                    t_val: str = combined_think,
                    b_val: str = combined_body,
                    t_done: bool = is_think_done,
                    t_sec: float = elapsed_s,
                ) -> None:
                    m["thinking"] = t_val
                    if t_sec and not m.get("thinking_done"):
                        m["thinking_seconds"] = t_sec
                    if t_done:
                        m["thinking_done"] = True
                    m["content"] = b_val

                self._update_live_msg(session_id, msg_id, _apply)
        except (ssl.SSLError, http.client.RemoteDisconnected, ConnectionResetError, urllib.error.URLError) as exc:
            if cancel_ev.is_set():
                raise AgentCancelledError() from exc
            if not step_raw_content and not step_reasoning and not tool_accum:
                raise ValueError(f"对话连接中断，请重试 ({exc})") from exc
            # Partial content already streamed before upstream closed EOF; preserve it cleanly
        except Exception as exc:
            if cancel_ev.is_set() or isinstance(exc, AgentCancelledError):
                raise AgentCancelledError() from exc
            raise
        finally:
            with self.lock:
                self._active_streams.pop(session_id, None)
            try:
                resp.close()
            except Exception:
                pass

        inline_think, clean_body, _ = _split_inline_think(step_raw_content)
        final_think = "\n\n".join(p for p in [prior_thinking, step_reasoning, inline_think] if p).strip()
        self._update_live_msg(session_id, msg_id, lambda m: m.update({"thinking": final_think, "thinking_done": True}))
        ordered_calls = [tool_accum[k] for k in sorted(tool_accum.keys()) if tool_accum[k]["function"]["name"]]
        for c in ordered_calls:
            if not c["id"]:
                c["id"] = f"call_{secrets.token_hex(6)}"
        return clean_body.strip(), final_think, ordered_calls

    def _stream_anthropic_step(
        self,
        session_id: str,
        msg_id: str,
        base_url: str,
        headers: dict[str, str],
        model: str,
        anth_messages: list[dict[str, Any]],
        cancel_ev: threading.Event,
        *,
        reasoning_effort: str = "",
        prior_content: str = "",
        prior_thinking: str = "",
    ) -> tuple[str, str, list[dict[str, Any]], list[dict[str, Any]]]:
        eff_norm = _clean(reasoning_effort).lower()
        budget_map = {"low": 1024, "medium": 4096, "high": 8192, "xhigh": 12000, "max": 16000, "ultra": 16000}
        think_budget = budget_map.get(eff_norm, 0)
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": (think_budget + 4096) if think_budget else 4096,
            "system": STUDIO_AGENT_SYSTEM_PROMPT,
            "messages": anth_messages,
            "tools": ANTHROPIC_TOOLS,
            "stream": True,
        }
        if think_budget:
            payload["thinking"] = {"type": "enabled", "budget_tokens": think_budget}
        try:
            resp = self._open_stream(session_id, f"{base_url}/v1/messages", headers, payload, cancel_ev)
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace")
            if think_budget and exc.code in {400, 422} and any(
                k in detail.lower() for k in ("thinking", "budget", "unsupported", "unknown", "invalid")
            ):
                return self._stream_anthropic_step(
                    session_id, msg_id, base_url, headers, model, anth_messages, cancel_ev,
                    reasoning_effort="", prior_content=prior_content, prior_thinking=prior_thinking,
                )
            raise ValueError(f"对话接口返回 HTTP {exc.code}: {detail[:500]}") from exc
        except urllib.error.URLError as exc:
            if cancel_ev.is_set():
                raise AgentCancelledError() from exc
            raise ValueError(f"对话接口网络错误: {exc.reason}") from exc

        ctype = (resp.headers.get("Content-Type") or "").lower()
        blocks_by_idx: dict[int, dict[str, Any]] = {}
        think_start: float | None = None

        try:
            if "text/event-stream" not in ctype:
                raw_bytes = resp.read(8 * 1024 * 1024)
                data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                blocks = data.get("content") if isinstance(data, dict) and isinstance(data.get("content"), list) else []
                think_parts = [str(b.get("thinking") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "thinking"]
                text_parts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
                tool_uses = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
                full_think = "\n\n".join(p for p in [prior_thinking, *think_parts] if p).strip()
                clean_text = "\n".join(p for p in text_parts if p).strip()
                full_body = "\n\n".join(p for p in [prior_content, clean_text] if p).strip()
                self._update_live_msg(session_id, msg_id, lambda m: m.update({
                    "thinking": full_think,
                    "thinking_done": True,
                    "content": full_body,
                }))
                return clean_text, full_think, blocks, tool_uses

            while True:
                if cancel_ev.is_set():
                    raise AgentCancelledError()
                line_bytes = resp.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    ev = json.loads(data_str)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                etype = ev.get("type")
                if etype == "error":
                    err_obj = ev.get("error") or {}
                    raise ValueError(f"流式响应错误: {err_obj.get('message') or err_obj}")
                if etype == "content_block_start":
                    idx = int(ev.get("index") or 0)
                    cb = ev.get("content_block") or {}
                    btype = cb.get("type")
                    if btype == "thinking":
                        if think_start is None:
                            think_start = time.time()
                        blocks_by_idx[idx] = {"type": "thinking", "thinking": str(cb.get("thinking") or "")}
                    elif btype == "text":
                        blocks_by_idx[idx] = {"type": "text", "text": str(cb.get("text") or "")}
                    elif btype == "tool_use":
                        blocks_by_idx[idx] = {
                            "type": "tool_use",
                            "id": str(cb.get("id") or f"toolu_{secrets.token_hex(6)}"),
                            "name": str(cb.get("name") or ""),
                            "_raw_json": "",
                            "input": cb.get("input") if isinstance(cb.get("input"), dict) else {},
                        }
                elif etype == "content_block_delta":
                    idx = int(ev.get("index") or 0)
                    delta = ev.get("delta") or {}
                    dtype = delta.get("type")
                    blk = blocks_by_idx.get(idx)
                    if blk and dtype == "thinking_delta":
                        if think_start is None:
                            think_start = time.time()
                        blk["thinking"] = blk.get("thinking", "") + str(delta.get("thinking") or "")
                    elif blk and dtype == "text_delta":
                        blk["text"] = blk.get("text", "") + str(delta.get("text") or "")
                    elif blk and dtype == "input_json_delta":
                        blk["_raw_json"] = blk.get("_raw_json", "") + str(delta.get("partial_json") or "")

                ordered = [blocks_by_idx[k] for k in sorted(blocks_by_idx.keys())]
                think_now = "\n\n".join(
                    p for p in [prior_thinking, *[b.get("thinking", "") for b in ordered if b.get("type") == "thinking"]] if p
                )
                text_now = "\n".join(b.get("text", "") for b in ordered if b.get("type") == "text").strip()
                body_now = "\n\n".join(p for p in [prior_content, text_now] if p)
                has_non_think = any(b.get("type") in {"text", "tool_use"} for b in ordered)
                elapsed_s = round(time.time() - think_start, 1) if think_start is not None else 0

                def _apply_anth(
                    m: dict[str, Any],
                    t_val: str = think_now,
                    b_val: str = body_now,
                    t_done: bool = has_non_think,
                    t_sec: float = elapsed_s,
                ) -> None:
                    m["thinking"] = t_val
                    if t_sec and not m.get("thinking_done"):
                        m["thinking_seconds"] = t_sec
                    if t_done:
                        m["thinking_done"] = True
                    m["content"] = b_val

                self._update_live_msg(session_id, msg_id, _apply_anth)
        except (ssl.SSLError, http.client.RemoteDisconnected, ConnectionResetError, urllib.error.URLError) as exc:
            if cancel_ev.is_set():
                raise AgentCancelledError() from exc
            if not blocks_by_idx:
                raise ValueError(f"对话连接中断，请重试 ({exc})") from exc
        except Exception as exc:
            if cancel_ev.is_set() or isinstance(exc, AgentCancelledError):
                raise AgentCancelledError() from exc
            raise
        finally:
            with self.lock:
                self._active_streams.pop(session_id, None)
            try:
                resp.close()
            except Exception:
                pass

        final_blocks: list[dict[str, Any]] = []
        tool_uses: list[dict[str, Any]] = []
        for k in sorted(blocks_by_idx.keys()):
            b = blocks_by_idx[k]
            if b.get("type") == "tool_use":
                raw_j = b.pop("_raw_json", "")
                if raw_j:
                    try:
                        parsed = json.loads(raw_j)
                        if isinstance(parsed, dict):
                            b["input"] = parsed
                    except ValueError:
                        pass
                tool_uses.append(b)
            if b.get("type") != "thinking":
                final_blocks.append(b)
        think_final = "\n\n".join(
            p for p in [prior_thinking, *[blocks_by_idx[k].get("thinking", "") for k in sorted(blocks_by_idx.keys()) if blocks_by_idx[k].get("type") == "thinking"]] if p
        ).strip()
        text_final = "\n".join(b.get("text", "") for b in final_blocks if b.get("type") == "text").strip()
        self._update_live_msg(session_id, msg_id, lambda m: m.update({"thinking": think_final, "thinking_done": True}))
        return text_final, think_final, final_blocks, tool_uses

    def _run_api_agent(
        self,
        session_id: str,
        msg_id: str,
        history_msgs: list[dict[str, Any]],
        model: str,
        reasoning_effort: str,
        connection_id: str,
        attached_assets: list[str],
        cancel_ev: threading.Event,
        approval_state: dict[str, Any],
    ) -> None:
        conn = self.resolve_chat_connection(connection_id, model)
        base_url = validate_base_url(conn["base_url"]).rstrip("/")
        api_key = conn["api_key"]
        extra_headers: dict[str, str] = {}
        if conn.get("m2a_protocol"):
            extra_headers["X-Media2API-Protocol"] = "MEDIA2API"

        info = resolve_model_info(model, base_url) or {}
        use_anthropic = info.get("protocol") == "anthropic" or model.lower().startswith("claude-")

        created_jobs: list[dict[str, Any]] = []
        tool_traces: list[dict[str, Any]] = []

        attachment_note = ""
        if attached_assets:
            attachment_note = f"\n\n[用户附带了工作台作品 ID: {', '.join(attached_assets)}，可直接作为 reference_asset_ids 传给生图或生视频工具]"

        valid_history = [
            m for m in history_msgs
            if m.get("id") != msg_id and str(m.get("content") or "").strip() and not m.get("is_error")
        ][-16:]

        accumulated_text = ""
        accumulated_thinking = ""

        def _vision_blocks(msg_obj: dict[str, Any]) -> list[tuple[str, str]]:
            if not self.resolve_asset_vision or msg_obj.get("role") != "user":
                return []
            out: list[tuple[str, str]] = []
            for aid in (msg_obj.get("asset_ids") or [])[:4]:
                resolved = self.resolve_asset_vision(_clean(aid))
                if resolved:
                    out.append(resolved)
            return out

        if use_anthropic:
            anth_messages: list[dict[str, Any]] = []
            for idx, m in enumerate(valid_history):
                role = "assistant" if m.get("role") == "assistant" else "user"
                text = str(m.get("content") or "")
                if idx == len(valid_history) - 1 and role == "user" and attachment_note:
                    text += attachment_note
                vis = _vision_blocks(m)
                if vis and role == "user":
                    anth_messages.append({
                        "role": "user",
                        "content": [
                            *[{"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}} for mime, b64 in vis],
                            {"type": "text", "text": text},
                        ],
                    })
                else:
                    anth_messages.append({"role": role, "content": text})

            headers = {
                "x-api-key": api_key,
                "Authorization": f"Bearer {api_key}",
                "anthropic-version": "2023-06-01",
                **extra_headers,
            }
            for _step in range(7):
                try:
                    step_text, accumulated_thinking, assistant_blocks, tool_uses = self._stream_anthropic_step(
                        session_id, msg_id, base_url, headers, model, anth_messages, cancel_ev,
                        reasoning_effort=reasoning_effort, prior_content=accumulated_text, prior_thinking=accumulated_thinking,
                    )
                except ValueError:
                    if _step >= 1 and (created_jobs or tool_traces):
                        break
                    raise
                if step_text:
                    accumulated_text = "\n\n".join(p for p in [accumulated_text, step_text] if p).strip()
                if not tool_uses:
                    break
                anth_messages.append({"role": "assistant", "content": assistant_blocks})
                tool_results = []
                for tu in tool_uses:
                    if cancel_ev.is_set():
                        raise AgentCancelledError()
                    t_name = str(tu.get("name") or "")
                    t_input = tu.get("input") if isinstance(tu.get("input"), dict) else {}
                    call_id = str(tu.get("id") or secrets.token_hex(6))
                    t_out = self._run_or_await_tool(
                        session_id, msg_id, call_id, t_name, t_input,
                        tool_traces, created_jobs, cancel_ev, approval_state,
                    )
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tu.get("id"),
                        "content": json.dumps(t_out, ensure_ascii=False),
                    })
                anth_messages.append({"role": "user", "content": tool_results})
                if (
                    all(str(tu.get("name") or "") in {"generate_image", "generate_video"} for tu in tool_uses)
                    and created_jobs
                    and not any(t.get("status") in {"error", "rejected"} for t in tool_traces[-len(tool_uses):])
                ):
                    break
        else:
            oai_messages: list[dict[str, Any]] = [{"role": "system", "content": STUDIO_AGENT_SYSTEM_PROMPT}]
            for idx, m in enumerate(valid_history):
                role = "assistant" if m.get("role") == "assistant" else "user"
                text = str(m.get("content") or "")
                if idx == len(valid_history) - 1 and role == "user" and attachment_note:
                    text += attachment_note
                vis = _vision_blocks(m)
                if vis and role == "user":
                    oai_messages.append({
                        "role": "user",
                        "content": [
                            {"type": "text", "text": text},
                            *[{"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}} for mime, b64 in vis],
                        ],
                    })
                else:
                    oai_messages.append({"role": role, "content": text})

            headers = {"Authorization": f"Bearer {api_key}", **extra_headers}
            for _step in range(7):
                try:
                    step_text, accumulated_thinking, tool_calls = self._stream_openai_step(
                        session_id, msg_id, base_url, headers, model, oai_messages, cancel_ev,
                        include_tools=True, reasoning_effort=reasoning_effort, prior_content=accumulated_text, prior_thinking=accumulated_thinking,
                    )
                except ValueError:
                    if _step >= 1 and (created_jobs or tool_traces):
                        break
                    raise
                if step_text:
                    accumulated_text = "\n\n".join(p for p in [accumulated_text, step_text] if p).strip()
                if not tool_calls:
                    break
                oai_messages.append({
                    "role": "assistant",
                    "content": step_text or "",
                    "tool_calls": tool_calls,
                })
                for tc in tool_calls:
                    if cancel_ev.is_set():
                        raise AgentCancelledError()
                    fn = tc.get("function") or {}
                    t_name = str(fn.get("name") or "")
                    try:
                        t_args = json.loads(fn.get("arguments") or "{}")
                        if not isinstance(t_args, dict):
                            t_args = {}
                    except ValueError:
                        t_args = {}
                    call_id = str(tc.get("id") or secrets.token_hex(6))
                    t_out = self._run_or_await_tool(
                        session_id, msg_id, call_id, t_name, t_args,
                        tool_traces, created_jobs, cancel_ev, approval_state,
                    )
                    oai_messages.append({
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(t_out, ensure_ascii=False),
                    })
                if (
                    all(str((tc.get("function") or {}).get("name") or "") in {"generate_image", "generate_video"} for tc in tool_calls)
                    and created_jobs
                    and not any(t.get("status") in {"error", "rejected"} for t in tool_traces[-len(tool_calls):])
                ):
                    break

        any_rejected = any(t.get("status") == "rejected" for t in tool_traces)
        default_fallback = (
            "已为你提交创作任务，可在右侧工具执行台实时查看进度。"
            if created_jobs
            else ("已取消本次工具调用，如需调整模型或方案请随时告诉我。" if any_rejected else "")
        )
        final_reply = accumulated_text or default_fallback
        self._update_live_msg(session_id, msg_id, lambda m: m.update({
            "status": "done",
            "thinking": accumulated_thinking,
            "thinking_done": True,
            "content": final_reply,
            "tool_calls": tool_traces,
            "jobs": created_jobs,
        }))

    def _maybe_generate_title(self, session_id: str, model: str, connection_id: str) -> None:
        with self.lock:
            session = self.sessions.get(session_id)
            if not session or session.get("title_generated"):
                return
            msgs = [m for m in (session.get("messages") or []) if not m.get("is_error") and str(m.get("content") or "").strip()]
            user_texts = [str(m.get("content") or "").strip() for m in msgs if m.get("role") == "user"]
            meaningful_users = [t for t in user_texts if _heuristic_title(t)[1]]
            if not meaningful_users:
                return
            sample_user = meaningful_users[0][:240]
            sample_assistant = next((str(m.get("content") or "").strip()[:200] for m in msgs if m.get("role") == "assistant"), "")

        try:
            conn = self.resolve_chat_connection(connection_id, model)
            base_url = validate_base_url(conn["base_url"]).rstrip("/")
            api_key = conn["api_key"]
            info = resolve_model_info(model, base_url) or {}
            use_anthropic = info.get("protocol") == "anthropic" or model.lower().startswith("claude-")
            prompt = (
                "请将以下对话概括为一个简短的中文标题（4 到 12 个字），只输出标题文字本身，不要引号、句号或任何前缀解释。\n\n"
                f"用户：{sample_user}\n助手：{sample_assistant}"
            )
            if use_anthropic:
                req = urllib.request.Request(
                    f"{base_url}/v1/messages",
                    data=json.dumps({
                        "model": model,
                        "max_tokens": 32,
                        "messages": [{"role": "user", "content": prompt}],
                    }, ensure_ascii=False).encode("utf-8"),
                    headers={
                        "User-Agent": "xiaoan-studio-agent/1.0",
                        "Content-Type": "application/json",
                        "x-api-key": api_key,
                        "Authorization": f"Bearer {api_key}",
                        "anthropic-version": "2023-06-01",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=18, context=_ssl_context()) as resp:
                    data = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
                    blocks = data.get("content") if isinstance(data, dict) and isinstance(data.get("content"), list) else []
                    raw_title = "".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
            else:
                req = urllib.request.Request(
                    f"{base_url}/v1/chat/completions",
                    data=json.dumps({
                        "model": model,
                        "max_tokens": 40,
                        "messages": [{"role": "user", "content": prompt}],
                    }, ensure_ascii=False).encode("utf-8"),
                    headers={
                        "User-Agent": "xiaoan-studio-agent/1.0",
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {api_key}",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=18, context=_ssl_context()) as resp:
                    data = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
                    choice = (data.get("choices") or [{}])[0] if isinstance(data, dict) else {}
                    raw_title = str((choice.get("message") or {}).get("content") or "")

            _, raw_title, _ = _split_inline_think(raw_title)
            title = re.sub(r'^[\s"“”\'‘’《》【】\[\]标题：:]+|[\s"“”\'‘’《》【】\[\]。！？!?.]+$', "", raw_title).splitlines()[0].strip()[:20]
            if len(title) >= 2:
                with self.lock:
                    sess = self.sessions.get(session_id)
                    if sess:
                        sess["title"] = title
                        sess["title_generated"] = True
                        self.persist()
        except Exception:
            with self.lock:
                sess = self.sessions.get(session_id)
                if sess:
                    sess["title_generated"] = True
                    self.persist()

    def _collect_new_studio_jobs(self, since_ts: float, existing_ids: set[str]) -> list[dict[str, Any]]:
        jobs_dir = self.output_dir / ".xiaoan" / "jobs"
        if not jobs_dir.is_dir():
            return []
        discovered: list[dict[str, Any]] = []
        try:
            manifests = sorted(jobs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
        except OSError:
            return []
        for mf in manifests:
            try:
                if mf.stat().st_mtime < since_ts - 1.5:
                    continue
                data = json.loads(mf.read_text(encoding="utf-8"))
                jid = _clean(data.get("id") or data.get("job_id") or mf.stem)
                if not jid or jid in existing_ids:
                    continue
                existing_ids.add(jid)
                mtype = "video" if (data.get("media_type") == "video" or data.get("videos") or (data.get("result") or {}).get("videos")) else "image"
                discovered.append({
                    "id": jid,
                    "media_type": mtype,
                    "model": _clean(data.get("model")) or ("seedance2.5" if mtype == "video" else DEFAULT_IMAGE_MODEL),
                    "connection_id": _clean(data.get("connection_id")),
                    "connection_name": _clean(data.get("connection_name")),
                    "prompt": str(data.get("prompt") or "")[:500],
                    "aspect_ratio": _clean(data.get("aspect_ratio")) or ("16:9" if mtype == "video" else "1:1"),
                    "resolution": _clean(data.get("resolution") or data.get("size")) or ("720p" if mtype == "video" else "1K"),
                    "seconds": data.get("seconds"),
                    "count": int(data.get("count") or 1),
                })
            except (OSError, ValueError):
                continue
        return discovered

    def _run_cli_agent(
        self,
        session_id: str,
        msg_id: str,
        engine: str,
        model: str,
        reasoning_effort: str,
        history_msgs: list[dict[str, Any]],
        attached_assets: list[str],
        cancel_ev: threading.Event,
        approval_state: dict[str, Any],
    ) -> None:
        rt_map = {r["id"]: r for r in self.list_runtimes(force=False)}
        rt = rt_map.get(engine)
        bin_path = str((rt or {}).get("binary") or "")
        if not bin_path:
            hint = (rt or {}).get("install_cmd") or engine
            raise ValueError(f"未找到 {(rt or {}).get('name', engine)} 可执行文件，请先安装：{hint}")

        with self.lock:
            sess = self.sessions.get(session_id) or {}
            cli_session_id = _clean(sess.get("cli_session_id"))

        user_prompt = ""
        for m in reversed(history_msgs):
            if m.get("role") == "user" and str(m.get("content") or "").strip():
                user_prompt = str(m.get("content") or "").strip()
                break
        if not user_prompt:
            raise ValueError("消息内容为空")

        attached_paths: list[str] = []
        if self.resolve_asset_path:
            for aid in attached_assets[:4]:
                p = self.resolve_asset_path(_clean(aid))
                if p and p.is_file():
                    attached_paths.append(str(p))

        # On first turn of a CLI session, attach concise Studio context so native Skills/CLI can generate into Studio
        full_prompt = user_prompt
        if not cli_session_id:
            studio_ctx = (
                f"[小安工作台联动上下文]\n"
                f"- 共享作品目录 (KLONG_OUTPUT_DIR): {self.output_dir}\n"
                f"- 如需生成图片可调用: python3 \"{GENERATE_IMAGE_SCRIPT}\" --model \"{approval_state.get('preferred_img') or self.default_image_model()}\" --prompt \"...\"\n"
                f"- 如需生成视频可调用: python3 \"{GENERATE_VIDEO_SCRIPT}\" --model \"{approval_state.get('preferred_vid') or self.default_video_model()}\" --prompt \"...\"\n"
            )
            if attached_paths:
                studio_ctx += "- 用户附带的参考图片本地路径:\n" + "\n".join(f"  * {ap}" for ap in attached_paths) + "\n"
            full_prompt = f"{studio_ctx}\n用户请求：\n{user_prompt}"
        elif attached_paths:
            full_prompt = f"[附带参考图路径: {', '.join(attached_paths)}]\n\n{user_prompt}"

        # Isolate CLI working directory strictly to the dedicated output folder rather than the git repository root
        self.output_dir.mkdir(parents=True, exist_ok=True)
        workspace_dir = self.output_dir
        env = _build_enriched_env()
        env["KLONG_OUTPUT_DIR"] = str(self.output_dir)

        clean_model = _clean(model)
        if clean_model in {"native", "default"} or "codex-cli" in clean_model.lower() or "claude-code" in clean_model.lower():
            clean_model = ""
        eff_norm = _clean(reasoning_effort).lower()
        cli_effort_map = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "max", "ultra": "max"}

        auto_mode = bool(approval_state.get("auto_approve"))
        cmd: list[str]
        if engine == "codex":
            codex_flags: list[str] = ["-c", 'model_reasoning_summary="auto"']
            if clean_model:
                codex_flags.extend(["-m", clean_model])
            if eff_norm and eff_norm not in {"auto", "default"}:
                codex_flags.extend(["-c", f'model_reasoning_effort="{eff_norm}"'])
            for ap in attached_paths:
                codex_flags.extend(["-i", ap])
            if cli_session_id:
                cmd = [bin_path, "exec", "resume", "--json", "--skip-git-repo-check", *codex_flags, cli_session_id, full_prompt]
            else:
                cmd = [bin_path, "exec", "--json", "--skip-git-repo-check", "-s", "workspace-write", "-C", str(workspace_dir), *codex_flags, full_prompt]
        elif engine == "claude":
            auth = _resolve_claude_local_auth()
            if auth.get("base_url"):
                env["ANTHROPIC_BASE_URL"] = validate_base_url(str(auth["base_url"])).rstrip("/")
            if auth.get("auth_token") and not env.get("ANTHROPIC_AUTH_TOKEN"):
                env["ANTHROPIC_AUTH_TOKEN"] = str(auth["auth_token"])
            if auth.get("api_key") and not env.get("ANTHROPIC_API_KEY"):
                env["ANTHROPIC_API_KEY"] = str(auth["api_key"])
            if not auth.get("has_standalone"):
                conn = self.resolve_chat_connection(str(approval_state.get("connection_id") or ""), clean_model)
                env["ANTHROPIC_BASE_URL"] = validate_base_url(conn["base_url"]).rstrip("/")
                env["ANTHROPIC_AUTH_TOKEN"] = conn["api_key"]

            cmd = [bin_path, "-p", full_prompt, "--output-format", "stream-json", "--verbose"]
            if clean_model:
                cmd.extend(["--model", clean_model])
            claude_effort_map = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max", "ultra": "max"}
            mapped_ef = claude_effort_map.get(eff_norm, "")
            if mapped_ef:
                cmd.extend(["--effort", mapped_ef])
            if cli_session_id:
                cmd.extend(["--resume", cli_session_id])
            if auto_mode:
                cmd.extend(["--permission-mode", "acceptEdits"])
        elif engine == "agy":
            cmd = [
                bin_path,
                "-p",
                full_prompt,
                "--output-format",
                "stream-json",
                "--add-dir",
                str(SKILL_DIR),
                "--add-dir",
                str(self.output_dir),
            ]
            raw_agy_set = set((rt or {}).get("raw_model_ids") or [])
            agy_effort_map = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max", "ultra": "xhigh"}
            mapped_agy_ef = agy_effort_map.get(eff_norm, "")
            resolved_agy_model = clean_model
            used_suffixed_model = False
            if clean_model and raw_agy_set and clean_model not in raw_agy_set:
                target_ef = mapped_agy_ef or "high"
                for cand_ef in ([target_ef, "high", "medium", "low"] if target_ef else ["high", "medium", "low"]):
                    if f"{clean_model}-{cand_ef}" in raw_agy_set:
                        resolved_agy_model = f"{clean_model}-{cand_ef}"
                        used_suffixed_model = True
                        break
            if resolved_agy_model:
                cmd.extend(["--model", resolved_agy_model])
            if mapped_agy_ef and not used_suffixed_model:
                cmd.extend(["--effort", mapped_agy_ef])
            if cli_session_id:
                cmd.extend(["--conversation", cli_session_id])
            if auto_mode:
                cmd.extend(["--mode", "auto"])
        else:
            raise ValueError(f"Unsupported engine: {engine}")

        turn_started_ts = time.time()
        think_started_ts = time.time()
        first_output_ts: float | None = None
        saw_reasoning_item = False
        reasoning_tokens = 0
        known_job_ids: set[str] = set()
        created_jobs: list[dict[str, Any]] = []
        tool_traces: list[dict[str, Any]] = []
        trace_by_id: dict[str, dict[str, Any]] = {}
        accumulated_thinking = ""
        accumulated_text = ""
        stderr_lines: list[str] = []

        proc = subprocess.Popen(
            cmd,
            cwd=str(workspace_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        handle = _ProcessStreamHandle(proc)
        with self.lock:
            self._active_streams[session_id] = handle

        def _drain_stderr() -> None:
            if not proc.stderr:
                return
            try:
                for line in proc.stderr:
                    s = line.strip()
                    if s:
                        stderr_lines.append(s[:300])
                        if len(stderr_lines) > 30:
                            stderr_lines.pop(0)
            except Exception:
                pass

        threading.Thread(target=_drain_stderr, daemon=True).start()

        def _sync_live(done: bool = False) -> None:
            for jb in self._collect_new_studio_jobs(turn_started_ts, known_job_ids):
                created_jobs.append(jb)
            has_reasoning = bool(accumulated_thinking or saw_reasoning_item or reasoning_tokens > 0)
            if first_output_ts is not None:
                t_sec = max(1, round(first_output_ts - think_started_ts)) if has_reasoning else 0
            elif done:
                t_sec = max(1, round(time.time() - think_started_ts)) if has_reasoning else 0
            else:
                t_sec = max(1, round(time.time() - think_started_ts))
            self._update_live_msg(session_id, msg_id, lambda m: m.update({
                "status": "done" if done else "streaming",
                "thinking": accumulated_thinking,
                "has_reasoning": has_reasoning,
                "reasoning_tokens": reasoning_tokens,
                "thinking_done": done or bool(accumulated_text) or first_output_ts is not None,
                "thinking_seconds": t_sec or m.get("thinking_seconds", 0),
                "content": accumulated_text,
                "tool_calls": list(tool_traces),
                "jobs": list(created_jobs),
            }))

        def _save_cli_sid(new_sid: str) -> None:
            cleaned_sid = _clean(new_sid)
            if not cleaned_sid:
                return
            with self.lock:
                s_obj = self.sessions.get(session_id)
                if s_obj:
                    s_obj["cli_session_id"] = cleaned_sid

        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if cancel_ev.is_set():
                    handle.close()
                    raise AgentCancelledError()
                line = raw_line.strip()
                if not line:
                    continue
                if not line.startswith("{"):
                    accumulated_text = f"{accumulated_text}\n{line}".strip() if accumulated_text else line
                    _sync_live(False)
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue

                # --- 1. Codex NDJSON Events ---
                if engine == "codex":
                    ev_type = str(ev.get("type") or "")
                    if ev_type == "thread.started":
                        _save_cli_sid(str(ev.get("thread_id") or ev.get("session_id") or ""))
                    elif ev_type == "turn.started":
                        think_started_ts = time.time()
                    elif ev_type == "turn.completed":
                        usage_obj = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
                        r_toks = int(usage_obj.get("reasoning_output_tokens") or 0)
                        if r_toks > 0:
                            reasoning_tokens += r_toks
                            saw_reasoning_item = True
                    elif ev_type in {"item.started", "item.completed"}:
                        item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
                        itype = str(item.get("type") or "")
                        iid = _clean(item.get("id")) or secrets.token_hex(5)
                        if itype == "reasoning":
                            saw_reasoning_item = True
                            if ev_type == "item.completed":
                                r_txt = str(item.get("text") or "").strip()
                                if not r_txt and isinstance(item.get("summary"), list):
                                    r_txt = "\n".join(str(x.get("text") or "") for x in item["summary"] if isinstance(x, dict)).strip()
                                if r_txt:
                                    accumulated_thinking = f"{accumulated_thinking}\n\n{r_txt}".strip() if accumulated_thinking else r_txt
                        elif itype == "agent_message" and ev_type == "item.completed":
                            if first_output_ts is None:
                                first_output_ts = time.time()
                            m_txt = str(item.get("text") or "").strip()
                            if m_txt:
                                accumulated_text = f"{accumulated_text}\n\n{m_txt}".strip() if accumulated_text else m_txt
                        elif itype in {"command_execution", "web_search", "mcp_tool_call", "file_change"}:
                            if first_output_ts is None:
                                first_output_ts = time.time()
                            t_name = "web_search" if itype == "web_search" else (str(item.get("tool") or "mcp_tool") if itype == "mcp_tool_call" else itype)
                            args_obj: dict[str, Any] = {}
                            if itype == "command_execution":
                                args_obj = {"command": str(item.get("command") or "")[:400]}
                            elif itype == "web_search":
                                args_obj = {"query": str(item.get("query") or "")[:200]}
                            elif itype == "mcp_tool_call":
                                args_obj = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
                            entry = trace_by_id.get(iid)
                            if not entry:
                                entry = {"id": iid, "name": t_name, "arguments": args_obj, "status": "running", "output": None}
                                trace_by_id[iid] = entry
                                tool_traces.append(entry)
                            if ev_type == "item.completed":
                                failed = item.get("status") == "failed" or (item.get("exit_code") not in (None, 0))
                                entry["status"] = "error" if failed else "done"
                                out_preview = str(item.get("aggregated_output") or item.get("output") or "")[:1200]
                                entry["output"] = {"ok": not failed, "log": out_preview}
                    _sync_live(False)

                # --- 2. Claude Code stream-json Events ---
                elif engine == "claude":
                    ev_type = str(ev.get("type") or "")
                    if ev_type == "system" and ev.get("subtype") == "init":
                        _save_cli_sid(str(ev.get("session_id") or ""))
                    elif ev_type == "assistant":
                        msg_obj = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                        for blk in msg_obj.get("content") or []:
                            if not isinstance(blk, dict):
                                continue
                            btype = blk.get("type")
                            if btype == "thinking":
                                saw_reasoning_item = True
                                if blk.get("thinking"):
                                    t_chunk = str(blk["thinking"]).strip()
                                    if t_chunk and t_chunk not in accumulated_thinking:
                                        accumulated_thinking = f"{accumulated_thinking}\n\n{t_chunk}".strip() if accumulated_thinking else t_chunk
                            elif btype == "text" and blk.get("text"):
                                if first_output_ts is None:
                                    first_output_ts = time.time()
                                c_chunk = str(blk["text"]).strip()
                                if c_chunk:
                                    accumulated_text = c_chunk
                            elif btype == "tool_use":
                                if first_output_ts is None:
                                    first_output_ts = time.time()
                                tid = _clean(blk.get("id")) or secrets.token_hex(5)
                                if tid not in trace_by_id:
                                    t_raw = str(blk.get("name") or "tool")
                                    t_norm = "web_search" if t_raw.lower() == "websearch" else ("fetch_webpage" if t_raw.lower() == "webfetch" else t_raw)
                                    entry = {
                                        "id": tid,
                                        "name": t_norm,
                                        "arguments": blk.get("input") if isinstance(blk.get("input"), dict) else {},
                                        "status": "running",
                                        "output": None,
                                    }
                                    trace_by_id[tid] = entry
                                    tool_traces.append(entry)
                    elif ev_type == "user":
                        msg_obj = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                        for blk in msg_obj.get("content") or []:
                            if isinstance(blk, dict) and blk.get("type") == "tool_result":
                                tid = _clean(blk.get("tool_use_id"))
                                entry = trace_by_id.get(tid)
                                if entry:
                                    is_err = bool(blk.get("is_error"))
                                    entry["status"] = "error" if is_err else "done"
                                    entry["output"] = {"ok": not is_err, "log": str(blk.get("content") or "")[:1200]}
                    elif ev_type == "result":
                        _save_cli_sid(str(ev.get("session_id") or ""))
                        u_obj = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
                        u_det = u_obj.get("output_tokens_details") if isinstance(u_obj.get("output_tokens_details"), dict) else {}
                        t_toks = int(u_det.get("thinking_tokens") or u_obj.get("thinking_tokens") or 0)
                        if t_toks > 0:
                            reasoning_tokens += t_toks
                            saw_reasoning_item = True
                        res_txt = str(ev.get("result") or "").strip()
                        if ev.get("is_error") and not accumulated_text:
                            raise ValueError(res_txt or str(ev.get("api_error") or "Claude Code 请求失败"))
                        if res_txt and not accumulated_text:
                            if first_output_ts is None:
                                first_output_ts = time.time()
                            accumulated_text = res_txt
                    _sync_live(False)

                # --- 3. Antigravity (agy) stream-json Events ---
                elif engine == "agy":
                    ev_name = str(ev.get("event") or "")
                    if ev_name == "init":
                        _save_cli_sid(str(ev.get("conversation_id") or ""))
                    elif ev_name == "step_update":
                        su = ev.get("step_update") if isinstance(su := ev.get("step_update"), dict) else {}
                        _save_cli_sid(str(su.get("conversation_id") or ""))
                        stype = str(su.get("step_type") or "")
                        state = str(su.get("state") or "")
                        if stype in {"thinking", "thought", "reasoning"}:
                            saw_reasoning_item = True
                            t_delta = str(su.get("text_delta") or su.get("thinking") or "")
                            if t_delta:
                                accumulated_thinking += t_delta
                        elif stype == "agent_response" and su.get("text_delta"):
                            if first_output_ts is None:
                                first_output_ts = time.time()
                            accumulated_text += str(su["text_delta"])
                        elif stype == "tool":
                            if first_output_ts is None:
                                first_output_ts = time.time()
                            sidx = str(su.get("step_index") if su.get("step_index") is not None else secrets.token_hex(4))
                            tinfo = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                            tname = str(su.get("tool_name") or tinfo.get("name") or "tool")
                            if tname == "search_web":
                                tname = "web_search"
                            entry = trace_by_id.get(sidx)
                            if not entry:
                                entry = {
                                    "id": sidx,
                                    "name": tname,
                                    "arguments": tinfo.get("parameters") if isinstance(tinfo.get("parameters"), dict) else {},
                                    "status": "running",
                                    "output": None,
                                }
                                trace_by_id[sidx] = entry
                                tool_traces.append(entry)
                            if state == "DONE":
                                err_obj = tinfo.get("error")
                                entry["status"] = "error" if err_obj else "done"
                                entry["output"] = {"error": str(err_obj)} if err_obj else {"ok": True, "log": str(tinfo.get("output") or "")[:1200]}
                    elif ev_name == "result":
                        res_obj = ev.get("result") if isinstance(ev.get("result"), dict) else {}
                        _save_cli_sid(str(res_obj.get("conversation_id") or ""))
                        u_obj = res_obj.get("usage") if isinstance(res_obj.get("usage"), dict) else {}
                        t_tok = int(u_obj.get("thinking_tokens") or u_obj.get("reasoning_tokens") or 0)
                        if t_tok > 0:
                            reasoning_tokens += t_tok
                            saw_reasoning_item = True
                        if res_obj.get("error") and not accumulated_text:
                            raise ValueError(str(res_obj["error"]))
                        resp_txt = str(res_obj.get("response") or "").strip()
                        if resp_txt and not accumulated_text.strip():
                            if first_output_ts is None:
                                first_output_ts = time.time()
                            accumulated_text = resp_txt
                    _sync_live(False)

            ret = proc.wait(timeout=10)
            if cancel_ev.is_set():
                raise AgentCancelledError()
            if ret != 0 and not accumulated_text.strip() and not created_jobs:
                err_tail = "\n".join(stderr_lines[-4:]) or f"{engine} 退出码 {ret}"
                raise ValueError(err_tail)
        finally:
            handle.close()

        for tc in tool_traces:
            if tc.get("status") == "running":
                tc["status"] = "done"
        if not accumulated_text.strip() and created_jobs:
            accumulated_text = "已通过本地智能体生成媒体作品，可在当前卡片或右侧执行台查看。"
        _sync_live(True)

    def _run_turn(
        self,
        session_id: str,
        msg_id: str,
        engine: str,
        model: str,
        reasoning_effort: str,
        connection_id: str,
        attached_assets: list[str],
        cancel_ev: threading.Event,
        auto_approve: bool = False,
        preferred_img: str = "",
        preferred_vid: str = "",
        preferred_img_conn: str = "",
        preferred_vid_conn: str = "",
    ) -> None:
        try:
            with self.lock:
                session = self.sessions.get(session_id)
                if not session:
                    return
                history_copy = json.loads(json.dumps(session.get("messages") or []))

            approval_state = {
                "auto_approve": auto_approve,
                "connection_id": connection_id,
                "preferred_img": preferred_img,
                "preferred_vid": preferred_vid,
                "preferred_img_conn": preferred_img_conn,
                "preferred_vid_conn": preferred_vid_conn,
                "attached_assets": list(attached_assets),
            }
            if engine in {"codex", "claude", "agy"}:
                self._run_cli_agent(
                    session_id, msg_id, engine, model, reasoning_effort, history_copy,
                    attached_assets, cancel_ev, approval_state,
                )
            else:
                self._run_api_agent(
                    session_id, msg_id, history_copy, model, reasoning_effort, connection_id,
                    attached_assets, cancel_ev, approval_state,
                )

            with self.lock:
                session = self.sessions.get(session_id)
                if session:
                    session["status"] = "idle"
                    session["updated_at"] = _now_iso()
                    session["error"] = ""
                    self.persist()

            if engine == "api" and model:
                threading.Thread(
                    target=copy_context().run,
                    args=(self._maybe_generate_title, session_id, model, connection_id),
                    daemon=True,
                ).start()
        except AgentCancelledError:
            with self.lock:
                session = self.sessions.get(session_id)
                if session:
                    session["status"] = "idle"
                    session["updated_at"] = _now_iso()
                    for m in reversed(session.get("messages") or []):
                        if m.get("id") == msg_id:
                            m["status"] = "stopped"
                            m["stopped"] = True
                            m["thinking_done"] = True
                            if not m.get("content") and not m.get("jobs"):
                                m["content"] = "已停止生成"
                            break
                    self.persist()
        except Exception as exc:
            err = str(exc)[:600]
            with self.lock:
                session = self.sessions.get(session_id)
                if session:
                    session["status"] = "error"
                    session["updated_at"] = _now_iso()
                    session["error"] = err
                    for m in reversed(session.get("messages") or []):
                        if m.get("id") == msg_id:
                            m["status"] = "error"
                            m["is_error"] = True
                            m["thinking_done"] = True
                            m["content"] = m["content"] or f"请求失败：{err}"
                            break
                    self.persist()
        finally:
            with self.lock:
                self._cancel_events.pop(session_id, None)
                self._active_streams.pop(session_id, None)
