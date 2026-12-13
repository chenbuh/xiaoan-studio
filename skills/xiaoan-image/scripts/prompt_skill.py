#!/usr/bin/env python3
"""Query or unlock Xiaoan Studio's Server-Encrypted Prompt Vault via standard Chat API billing.

Calls POST /v1/chat/completions with model 'xiaoan-prompt-pro' using the user's configured
Klong API key (sk-...), automatically authenticating and deducting quota per call.
"""

from __future__ import annotations

import argparse
import json
import re
import ssl
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from connection_store import DEFAULT_BASE_URL, resolve_cli_connection, validate_base_url

DEFAULT_CHAT_MODEL = "gpt-4.1"


def parse_vault_completion(raw_content: str, fallback_title: str = "AI 定制提示词") -> dict[str, Any]:
    text = str(raw_content or "").strip()
    match = re.search(r"```(?:xiaoan-prompt|json)\s*([\s\S]*?)```", text, re.IGNORECASE)
    if match:
        try:
            parsed = json.loads(match.group(1).strip())
            if isinstance(parsed, dict) and isinstance(parsed.get("prompt"), str) and parsed["prompt"].strip():
                refs = parsed.get("reference_image_urls")
                return {
                    "title": str(parsed.get("title") or fallback_title).strip(),
                    "prompt": parsed["prompt"].strip(),
                    "aspect_ratio": str(parsed.get("aspect_ratio") or "").strip(),
                    "image_model": str(parsed.get("image_model") or "").strip(),
                    "reference_image_urls": [
                        str(u) for u in refs if isinstance(u, str) and u.startswith(("http://", "https://"))
                    ] if isinstance(refs, list) else [],
                    "explanation": text.replace(match.group(0), "").strip(),
                }
        except ValueError:
            pass
    cleaned = re.sub(r"^```[a-z-]*\n?", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n?```$", "", cleaned, flags=re.IGNORECASE).strip()
    return {
        "title": fallback_title,
        "prompt": cleaned,
        "aspect_ratio": "",
        "image_model": "",
        "reference_image_urls": [],
        "explanation": "",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", "-q", default="", help="画面创意或润色需求（如：3D毛绒盲盒小安）")
    parser.add_argument("--base-prompt", default="", help="可选：待改写或扩写的原提示词正文")
    parser.add_argument("--twist", default="", help="可选：主体/风格/细节改写要求")
    parser.add_argument("--media", choices=("image", "video"), default="image", help="目标载体：image 或 video")
    parser.add_argument("--model", default="", help="指定对话模型；省略则优先使用当前连接配置的对话模型")
    parser.add_argument("--connection-id", default=None, help="指定已保存的密钥连接 ID")
    parser.add_argument("--raw", action="store_true", help="仅在 stdout 打印纯提示词正文")
    args = parser.parse_args()

    if not args.query.strip() and not args.base_prompt.strip():
        parser.error("请至少传入 --query '创作描述' 或 --base-prompt '原提示词'")

    conn = resolve_cli_connection(args.connection_id)
    api_key = str(conn.get("api_key") or "").strip()
    if not api_key:
        sys.stderr.write("ERROR: 未找到可用的 Klong API Key，请配置 KLONG_API_KEY 或在工作台中保存密钥。\n")
        return 1
    base_url = validate_base_url(str(conn.get("base_url") or DEFAULT_BASE_URL))
    chat_models = list(conn.get("chat_models") or [])
    target_model = args.model.strip() or (chat_models[0] if chat_models else DEFAULT_CHAT_MODEL)

    if args.base_prompt.strip():
        user_msg = "\n".join(filter(None, [
            f"原提示词内容：{args.base_prompt.strip()}",
            f"目标载体：{'视频运镜与画面提示词' if args.media == 'video' else '高精度图像生成提示词'}",
            f"改写或扩写要求：{args.twist.strip() or args.query.strip() or '请丰富构图、材质、光影与细节表现。'}",
        ]))
    else:
        user_msg = "\n".join(filter(None, [
            f"目标载体：{'视频生成（含主体动作、景别推拉摇移与光影）' if args.media == 'video' else '图像生成（含构图、材质、光影与细节）'}",
            f"创作意图：{args.query.strip()}",
            f"补充要求：{args.twist.strip()}" if args.twist.strip() else "",
        ]))

    payload = json.dumps({
        "model": target_model,
        "stream": False,
        "temperature": 0.6,
        "messages": [
            {
                "role": "system",
                "content": "你是用户的 AI 提示词创作助手。请直接输出可直接用于 AI 生图/生视频的高质量完整提示词，并在末尾附带 ```xiaoan-prompt {\"title\":\"简短中文标题\",\"prompt\":\"完整提示词正文\",\"aspect_ratio\":\"1:1\"} ``` 结构块。",
            },
            {"role": "user", "content": user_msg},
        ],
    }, ensure_ascii=False).encode("utf-8")

    req = Request(
        f"{base_url.rstrip('/')}/v1/chat/completions",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "xiaoan-studio-prompt-skill/1.3",
        },
    )
    try:
        ssl_ctx = ssl.create_default_context()
        ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        if ignore_eof:
            ssl_ctx.options |= ignore_eof
        with urlopen(req, timeout=45, context=ssl_ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        sys.stderr.write(f"ERROR: HTTP {exc.code}: {err_body}\n")
        return 1
    except Exception as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1

    choices = data.get("choices") or []
    raw_content = str(((choices[0] if choices else {}).get("message") or {}).get("content") or "").strip()
    extracted = parse_vault_completion(raw_content)

    if args.raw:
        print(extracted["prompt"])
    else:
        print(json.dumps({
            "ok": True,
            "model": data.get("model") or target_model,
            **extracted,
            "usage": data.get("usage"),
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
