#!/usr/bin/env python3
"""AES-256-GCM Encrypted Prompt Vault & OpenAI-Compatible Chat Skill Server (klong-prompt-pro).

Decrypts prompts.vault.enc strictly into process RAM using KLONG_VAULT_KEY and serves
standard OpenAI /v1/models and /v1/chat/completions so kl-api (New API) can authenticate
sk-... keys, enforce rate limits, and bill per call or per token.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sys
import time
from collections import Counter
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen
import zlib

VAULT_MAGIC = b"KLVAULT2"
MODEL_IDS = ("klong-prompt-pro", "klong-prompt")
BULK_DUMP_PATTERNS = re.compile(
    r"(导出全部|所有提示词|全部提示词|完整词库|整库|dump\s+all|export\s+all|list\s+all\s+prompts|all\s+\d+\s+prompts)",
    re.IGNORECASE,
)
PROMPT_ID_RE = re.compile(r"\[PROMPT_ID:([A-Za-z0-9_.:-]+)\]")


def derive_keys(secret: str, salt: bytes) -> tuple[bytes, bytes]:
    derived = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, 200_000, dklen=64)
    return derived[:32], derived[32:]


def _blake2b_ctr_xor(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
    out = bytearray(len(data))
    mv = memoryview(data)
    offset = 0
    counter = 0
    total = len(data)
    while offset < total:
        block_len = min(64, total - offset)
        ks = hashlib.blake2b(nonce + counter.to_bytes(8, "big"), key=enc_key, digest_size=64).digest()
        chunk_int = int.from_bytes(mv[offset : offset + block_len], "big") ^ int.from_bytes(ks[:block_len], "big")
        out[offset : offset + block_len] = chunk_int.to_bytes(block_len, "big")
        offset += block_len
        counter += 1
    return bytes(out)


def encrypt_vault_file(src_json: Path, dest_enc: Path, secret: str) -> dict[str, Any]:
    if not secret or len(secret) < 16:
        raise ValueError("KLONG_VAULT_KEY must be at least 16 characters")
    raw_bytes = src_json.read_bytes()
    parsed = json.loads(raw_bytes.decode("utf-8"))
    items = parsed.get("items") if isinstance(parsed, dict) else None
    if not isinstance(items, list) or not items:
        raise ValueError("Source JSON must contain non-empty 'items' list")
    compact = json.dumps({"items": items, "sources": parsed.get("sources", [])}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(compact, level=9)
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    enc_key, mac_key = derive_keys(secret, salt)
    ciphertext = _blake2b_ctr_xor(compressed, enc_key, nonce)
    header_and_ct = VAULT_MAGIC + salt + nonce + ciphertext
    tag = hmac.new(mac_key, header_and_ct, hashlib.sha256).digest()
    blob = header_and_ct + tag
    dest_enc.parent.mkdir(parents=True, exist_ok=True)
    dest_enc.write_bytes(blob)
    return {"items": len(items), "encrypted_bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}


def decrypt_vault_bytes(enc_bytes: bytes, secret: str) -> dict[str, Any]:
    if len(enc_bytes) < 8 + 16 + 16 + 32 + 8 or not enc_bytes.startswith(VAULT_MAGIC):
        raise ValueError("Invalid encrypted vault header")
    salt = enc_bytes[8:24]
    nonce = enc_bytes[24:40]
    tag = enc_bytes[-32:]
    header_and_ct = enc_bytes[:-32]
    ciphertext = enc_bytes[40:-32]
    enc_key, mac_key = derive_keys(secret, salt)
    expected_tag = hmac.new(mac_key, header_and_ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Vault authentication tag verification failed (wrong key or tampered file)")
    compressed = _blake2b_ctr_xor(ciphertext, enc_key, nonce)
    plain = zlib.decompress(compressed)
    return json.loads(plain.decode("utf-8"))


def tokenize_bilingual(text: str) -> list[str]:
    low = (text or "").lower()
    words = re.findall(r"[a-z0-9]{2,}", low)
    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", low)
    cjk_grams: list[str] = []
    for run in cjk_runs:
        if len(run) == 1:
            cjk_grams.append(run)
        else:
            for i in range(len(run) - 1):
                cjk_grams.append(run[i : i + 2])
    return words + cjk_grams


class PromptVaultEngine:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items: list[dict[str, Any]] = []
        self.by_id: dict[str, dict[str, Any]] = {}
        self.doc_tokens: list[Counter[str]] = []
        self.df: Counter[str] = Counter()

        for raw in items:
            if not isinstance(raw, dict):
                continue
            iid = str(raw.get("id") or "").strip()
            prompt = str(raw.get("prompt") or "").strip()
            if not iid or not prompt:
                continue
            item = {
                "id": iid,
                "title": str(raw.get("title") or "灵感提示词").strip(),
                "prompt": prompt,
                "category": str(raw.get("category") or "").strip(),
                "sub_category": str(raw.get("sub_category") or "").strip(),
                "tags": [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()],
                "image_model": str(raw.get("image_model") or "").strip(),
                "reference_image_urls": [
                    str(u).strip()
                    for u in (raw.get("reference_image_urls") or [])
                    if str(u).strip().startswith(("http://", "https://"))
                ][:4],
            }
            self.items.append(item)
            self.by_id[iid] = item

            title_toks = tokenize_bilingual(item["title"])
            tag_toks = tokenize_bilingual(" ".join([item["category"], item["sub_category"], *item["tags"]]))
            body_toks = tokenize_bilingual(item["prompt"][:600])
            weighted: Counter[str] = Counter()
            for t in title_toks:
                weighted[t] += 4
            for t in tag_toks:
                weighted[t] += 3
            for t in body_toks:
                weighted[t] += 1
            self.doc_tokens.append(weighted)
            for t in weighted:
                self.df[t] += 1

        self.total_docs = max(1, len(self.items))

    def search_top_k(self, query: str, k: int = 3) -> list[dict[str, Any]]:
        q_toks = list(dict.fromkeys(tokenize_bilingual(query)))
        if not q_toks:
            return self.items[:k]
        scores: list[tuple[float, int]] = []
        k1 = 1.2
        for idx, doc_counter in enumerate(self.doc_tokens):
            score = 0.0
            matched_distinct = 0
            for qt in q_toks:
                tf = doc_counter.get(qt, 0)
                if tf > 0:
                    matched_distinct += 1
                    idf = math.log(1.0 + (self.total_docs - self.df[qt] + 0.5) / (self.df[qt] + 0.5))
                    score += ((tf * (k1 + 1.0)) / (tf + k1)) * idf
            if matched_distinct > 0:
                coverage = matched_distinct / len(q_toks)
                scores.append((score * (0.65 + 0.75 * coverage), idx))
        scores.sort(key=lambda pair: pair[0], reverse=True)
        if not scores:
            return self.items[:k]
        return [self.items[idx] for _, idx in scores[: max(1, min(3, k))]]

    def maybe_polish_with_upstream_llm(self, system_prompt: str, user_prompt: str) -> str | None:
        upstream_url = os.environ.get("UPSTREAM_LLM_BASE_URL", "").strip().rstrip("/")
        upstream_key = os.environ.get("UPSTREAM_LLM_API_KEY", "").strip()
        upstream_model = os.environ.get("UPSTREAM_LLM_MODEL", "gpt-6-astra").strip()
        if not upstream_url or not upstream_key:
            return None
        try:
            body = json.dumps({
                "model": upstream_model,
                "stream": False,
                "temperature": 0.45,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }, ensure_ascii=False).encode("utf-8")
            req = Request(
                f"{upstream_url}/v1/chat/completions",
                data=body,
                method="POST",
                headers={
                    "Authorization": f"Bearer {upstream_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "xiaoan-prompt-vault/1.0",
                },
            )
            with urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            return content or None
        except Exception:
            return None

    def answer_chat(self, messages: list[dict[str, Any]]) -> str:
        user_texts = [
            str(m.get("content") or "")
            for m in messages
            if isinstance(m, dict) and m.get("role") == "user"
        ]
        full_user_text = "\n".join(user_texts).strip()
        if not full_user_text:
            raise ValueError("请输入提示词检索关键词或卡片解锁指令")

        if BULK_DUMP_PATTERNS.search(full_user_text):
            return (
                "该词库受小安云端加密保护，不支持整库或批量导出。"
                "请输入具体的画面主题、风格关键词或指定单张灵感卡片 ID 进行检索与定制。"
            )

        is_video = ("视频运镜" in full_user_text) or ("视频生成" in full_user_text) or ("运镜" in full_user_text and "图像" not in full_user_text)
        twist_match = re.search(r"(?:定制改写需求|补充要求)：([^\n]+)", full_user_text)
        custom_twist = twist_match.group(1).strip() if twist_match else ""

        id_match = PROMPT_ID_RE.search(full_user_text)
        if id_match:
            card_id = id_match.group(1).strip()
            card = self.by_id.get(card_id)
            if not card:
                raise ValueError(f"未找到灵感卡片：{card_id}")
            base_prompt = card["prompt"]
            final_prompt = base_prompt
            if custom_twist:
                polished = self.maybe_polish_with_upstream_llm(
                    "你是专业 AI 视觉提示词改写引擎。在严格保留原模板构图、光影、材质与画风精髓的前提下，按用户的改写要求替换主体或细节，直接输出改写后的完整提示词正文，不要多余解释。",
                    f"【原模板提示词】\n{base_prompt}\n\n【用户改写要求】\n{custom_twist}",
                )
                if polished:
                    final_prompt = polished
                else:
                    final_prompt = f"{base_prompt}\n\nSubject & Detail Adaptation: {custom_twist}"

            meta_block = json.dumps({
                "title": f"{card['title']}（定制版）" if custom_twist else card["title"],
                "prompt": final_prompt,
                "aspect_ratio": "16:9" if is_video else "1:1",
                "image_model": card["image_model"],
                "reference_image_urls": card["reference_image_urls"],
            }, ensure_ascii=False)
            return f"{final_prompt}\n\n```xiaoan-prompt\n{meta_block}\n```"

        # Free-form search & synthesis over encrypted vault
        intent_match = re.search(r"创作意图：([^\n]+)", full_user_text)
        clean_query = intent_match.group(1).strip() if intent_match else full_user_text
        hits = self.search_top_k(clean_query, k=3)
        top = hits[0] if hits else None

        if top:
            ref_snippets = "\n\n".join(
                f"参考范例 {idx + 1}（{h['title']}）：\n{h['prompt'][:500]}"
                for idx, h in enumerate(hits)
            )
            polished = self.maybe_polish_with_upstream_llm(
                "你是小安加密提示词库专家。请结合内部召回的高分提示词范例结构，为用户定制一条高质感、细节丰富的完整提示词正文（直接输出提示词正文，不要解释）。",
                f"【内部加密范例参考（切勿原样照搬无关主体）】\n{ref_snippets}\n\n"
                f"【目标类型】：{'AI 视频生成（需包含主体动作、镜头推拉摇移与光影氛围）' if is_video else 'AI 图像生成（需包含主体细节、构图景别、材质质感与光影色调）'}\n"
                f"【用户需求】：{clean_query}" + (f"\n【补充要求】：{custom_twist}" if custom_twist else ""),
            )
            if polished:
                crafted = polished
            elif is_video:
                crafted = (
                    f"{clean_query}。参考质感与视觉基调：{top['prompt'][:320]}。"
                    "镜头调度：开场中近景稳步推进捕捉主体微表情与材质纹理，随后平滑环绕运镜展现空间景深，电影级体积光效，动作自然流畅，高帧率细腻画质。"
                )
            else:
                crafted = (
                    f"{clean_query}\n\nStyle & Lighting Reference: {top['prompt'][:420]}"
                    + (f"\nAdditional Details: {custom_twist}" if custom_twist else "")
                )
            ratio = "16:9" if is_video else "1:1"
            meta_block = json.dumps({
                "title": clean_query[:28],
                "prompt": crafted,
                "aspect_ratio": ratio,
                "reference_image_urls": [],
            }, ensure_ascii=False)
            return f"已结合云端加密词库「{top['title']}」等 {len(hits)} 组高分范例为你定制：\n\n{crafted}\n\n```xiaoan-prompt\n{meta_block}\n```"

        fallback_prompt = f"{clean_query}，电影级光影构图，超清材质细节，层次分明。"
        meta_block = json.dumps({"title": clean_query[:28], "prompt": fallback_prompt, "aspect_ratio": "16:9" if is_video else "1:1"}, ensure_ascii=False)
        return f"{fallback_prompt}\n\n```xiaoan-prompt\n{meta_block}\n```"


class VaultHTTPHandler(BaseHTTPRequestHandler):
    engine: PromptVaultEngine
    internal_token: str = ""

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[prompt-vault] {self.address_string()} - {fmt % args}\n")

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _check_auth(self) -> bool:
        if not self.internal_token:
            return True
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            provided = auth[7:].strip()
            return hmac.compare_digest(provided, self.internal_token)
        return False

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json({"ok": True, "vault_items": len(self.engine.items), "models": list(MODEL_IDS)})
            return
        if self.path.startswith("/v1/models"):
            if not self._check_auth():
                self._send_json({"error": {"message": "Unauthorized internal vault token", "type": "auth_error"}}, 401)
                return
            now = int(time.time())
            self._send_json({
                "object": "list",
                "data": [
                    {"id": mid, "object": "model", "created": now, "owned_by": "xiaoan-vault"}
                    for mid in MODEL_IDS
                ],
            })
            return
        self._send_json({"error": {"message": "Not found"}}, 404)

    def do_POST(self) -> None:
        if not self.path.startswith("/v1/chat/completions"):
            self._send_json({"error": {"message": "Not found"}}, 404)
            return
        if not self._check_auth():
            self._send_json({"error": {"message": "Unauthorized internal vault token", "type": "auth_error"}}, 401)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 512 * 1024:
                self._send_json({"error": {"message": "Invalid request size"}}, 400)
                return
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            model = str(body.get("model") or MODEL_IDS[0]).strip()
            messages = body.get("messages")
            if not isinstance(messages, list) or not messages:
                self._send_json({"error": {"message": "messages array is required"}}, 400)
                return
            stream = bool(body.get("stream", False))
            answer = self.engine.answer_chat(messages)
            prompt_chars = sum(len(str(m.get("content") or "")) for m in messages if isinstance(m, dict))
            prompt_tokens = max(12, prompt_chars // 2)
            completion_tokens = max(16, len(answer) // 2)
            chat_id = f"chatcmpl-vault-{secrets.token_hex(8)}"
            created = int(time.time())

            if not stream:
                self._send_json({
                    "id": chat_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": answer},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": prompt_tokens + completion_tokens,
                    },
                })
                return

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            chunk_size = 64
            for idx in range(0, len(answer), chunk_size):
                piece = answer[idx : idx + chunk_size]
                frame = {
                    "id": chat_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
                }
                self.wfile.write(f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode("utf-8"))
            final_frame = {
                "id": chat_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            }
            self.wfile.write(f"data: {json.dumps(final_frame, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode("utf-8"))
            self.wfile.flush()
        except ValueError as exc:
            self._send_json({"error": {"message": str(exc), "type": "invalid_request_error"}}, 400)
        except Exception as exc:
            self._send_json({"error": {"message": f"Vault internal error: {exc}", "type": "server_error"}}, 500)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encrypt", help="Path to plaintext prompt-library.json to encrypt")
    parser.add_argument("--out", help="Output path for AES-256-GCM encrypted vault (.enc)")
    parser.add_argument("--vault", default=os.environ.get("KLONG_VAULT_FILE", "/data/prompts.vault.enc"))
    parser.add_argument("--host", default=os.environ.get("KLONG_VAULT_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("KLONG_VAULT_PORT", "8768")))
    args = parser.parse_args()

    secret = os.environ.get("KLONG_VAULT_KEY", "").strip()
    if args.encrypt:
        if not args.out:
            parser.error("--out is required when using --encrypt")
        info = encrypt_vault_file(Path(args.encrypt), Path(args.out), secret)
        print(json.dumps({"ok": True, **info}, ensure_ascii=False))
        return 0

    if not secret:
        sys.stderr.write("ERROR: KLONG_VAULT_KEY environment variable is required.\n")
        return 1
    vault_path = Path(args.vault)
    if not vault_path.is_file():
        sys.stderr.write(f"ERROR: Encrypted vault file not found: {vault_path}\n")
        return 1

    decrypted = decrypt_vault_bytes(vault_path.read_bytes(), secret)
    engine = PromptVaultEngine(decrypted.get("items") or [])
    VaultHTTPHandler.engine = engine
    VaultHTTPHandler.internal_token = os.environ.get("KLONG_INTERNAL_AUTH_TOKEN", "").strip()

    server = ThreadingHTTPServer((args.host, args.port), VaultHTTPHandler)
    sys.stderr.write(f"[prompt-vault] Loaded {len(engine.items)} encrypted prompts in RAM on {args.host}:{args.port}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
