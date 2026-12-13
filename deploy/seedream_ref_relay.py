#!/usr/bin/env python3
"""Lightweight Docker sidecar relay for Seedream temporary public reference URLs."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener

_SELF_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _SELF_DIR.parent / "skills" / "xiaoan-image" / "scripts"
for _cand in (_SELF_DIR, _SCRIPTS_DIR):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

import happywan  # noqa: E402
import h3_video  # noqa: E402
import sdj_video  # noqa: E402
import seedream  # noqa: E402
from ephemeral_refs import (  # noqa: E402
    EphemeralRefStore,
    decode_data_url_image,
    decode_data_url_media,
    detect_media_mime,
    parse_byte_range,
    resolve_public_base_url,
)

MAX_BODY_BYTES = 320 * 1024 * 1024
UPLOAD_MARKER_PREFIX = "__upload__:"
DEFAULT_UPSTREAM_BASE = "https://app.22codex.xyz"
PRESET_PATH_RE = re.compile(r"^/api/preset/(\d{1,2})$")


def _clean_upstream_base(raw: str) -> str:
    value = str(raw or DEFAULT_UPSTREAM_BASE).strip().rstrip("/")
    if value.lower().endswith("/v1"):
        value = value[:-3].rstrip("/")
    return value or DEFAULT_UPSTREAM_BASE


def _resolve_upstream_target(payload: dict, env_upstream: str = "") -> tuple[str, dict[str, str]]:
    """Allow only configured gateway base URL or internal Nginx /api/preset/<N> proxy."""
    preset = str(payload.get("upstream_preset") or "").strip()
    if preset:
        if not PRESET_PATH_RE.fullmatch(preset):
            raise ValueError("不支持的内置福利通道地址")
        return f"http://127.0.0.1:80{preset}", {"X-Klong-Preset": "1"}
    configured = _clean_upstream_base(env_upstream or os.environ.get("KLONG_BASE_URL", DEFAULT_UPSTREAM_BASE))
    seedream._public_url(configured + "/", {"http", "https"})
    return configured, {}


def _parse_multipart_form(content_type: str, raw: bytes) -> tuple[dict, dict[str, tuple[bytes, str]]]:
    """Parse multipart/form-data without relying on removed stdlib cgi."""
    match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.IGNORECASE)
    if not match:
        raise ValueError("multipart/form-data 缺少 boundary")
    boundary = (match.group(1) or match.group(2) or "").encode("latin-1")
    if not boundary:
        raise ValueError("multipart/form-data boundary 无效")
    delimiter = b"--" + boundary
    payload_obj: dict = {}
    files: dict[str, tuple[bytes, str]] = {}
    for part in raw.split(delimiter):
        if not part or part.startswith(b"--"):
            continue
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        sep = part.find(b"\r\n\r\n")
        if sep < 0:
            continue
        header_block = part[:sep].decode("utf-8", errors="replace")
        body = part[sep + 4 :]
        disp_match = re.search(r'name="([^"]+)"', header_block, re.IGNORECASE)
        if not disp_match:
            continue
        field_name = disp_match.group(1)
        type_match = re.search(r"^Content-Type:\s*([^\r\n;]+)", header_block, re.IGNORECASE | re.MULTILINE)
        part_mime = type_match.group(1).strip().lower() if type_match else ""
        if field_name == "payload":
            parsed = json.loads(body.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("payload 须为 JSON 对象")
            payload_obj = parsed
        else:
            files[field_name] = (body, part_mime)
    return payload_obj, files


def _submit_upstream_task(url: str, body: dict, headers: dict[str, str], timeout: int = 30) -> tuple[int, dict]:
    raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = Request(
        url,
        data=raw_body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": seedream.USER_AGENT,
            "Connection": "close",
            **headers,
        },
    )
    opener = build_opener(seedream._RedirectHandler(), seedream._ResilientHTTPSHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw_resp = resp.read(4 * 1024 * 1024)
            code = resp.status
    except HTTPError as exc:
        with exc:
            err_bytes = exc.read(1024 * 1024) if exc.fp else b""
        try:
            err_json = json.loads(err_bytes.decode("utf-8", errors="replace") or "{}")
            if isinstance(err_json, dict):
                return exc.code, err_json
        except ValueError:
            pass
        return exc.code, {"error": {"message": err_bytes.decode("utf-8", errors="replace") or f"HTTP {exc.code}"}}
    except URLError as exc:
        raise RuntimeError(f"连接 Seedream 上游失败：{exc.reason}") from exc
    parsed = json.loads(raw_resp.decode("utf-8", errors="replace") or "{}")
    if not isinstance(parsed, dict):
        parsed = {"raw": parsed}
    return code, parsed


class RelayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], store: EphemeralRefStore | None = None, upstream_base: str = ""):
        super().__init__(address, RelayHandler)
        self.store = store or EphemeralRefStore()
        self.upstream_base = upstream_base


class RelayHandler(BaseHTTPRequestHandler):
    server: RelayServer

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[seedream-relay] {self.address_string()} {fmt % args}", file=sys.stderr)

    def _json_response(self, payload: object, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def _serve_public_ref(self, token_with_ext: str, *, head_only: bool = False) -> None:
        item = self.server.store.fetch(token_with_ext, consume=not head_only)
        if not item:
            self.send_error(HTTPStatus.NOT_FOUND, "reference not found")
            return
        data, mime = item
        total = len(data)
        range_hdr = self.headers.get("Range", "").strip()
        if range_hdr and not head_only:
            byte_range = parse_byte_range(range_hdr, total)
            if byte_range is None:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "no-store, private, max-age=0")
                self.send_header("X-Robots-Tag", "noindex, nofollow")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                return
            start, end = byte_range
            chunk = data[start : end + 1]
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Cache-Control", "no-store, private, max-age=0")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(chunk)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(total))
        self.send_header("Cache-Control", "no-store, private, max-age=0")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def do_HEAD(self) -> None:
        parsed_path = urlparse(self.path)
        if parsed_path.path.startswith("/api/public-ref/"):
            self._serve_public_ref(parsed_path.path[len("/api/public-ref/"):], head_only=True)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_GET(self) -> None:
        parsed_path = urlparse(self.path)
        if parsed_path.path.startswith("/api/public-ref/"):
            self._serve_public_ref(parsed_path.path[len("/api/public-ref/"):], head_only=False)
            return
        if parsed_path.path == "/api/seedream-relay/health":
            self._json_response({"ok": True, "active_refs": self.server.store.active_count()})
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def _handle_video_relay_submit(self, payload: dict, uploaded_files: dict[str, tuple[bytes, str]]) -> None:
        registered_tokens: list[str] = []
        try:
            model = str(payload.get("model") or "").strip()
            is_h3 = h3_video.is_h3_model(model)
            is_sdj = sdj_video.is_sdj_model(model)
            is_happy = model == "happywan"
            if not (is_h3 or is_sdj or is_happy):
                raise ValueError(f"视频中继仅支持 MiniMax-H3、xiaoan-sdj 与 happywan 模型：{model}")
            validator = h3_video.body if is_h3 else (sdj_video.body if is_sdj else happywan.body)

            probe = dict(payload)
            if is_h3:
                probe["model"] = h3_video.MODEL
            staged_entries: list[tuple[str, bytes, str, str]] = []

            def replace_item(raw_val: object, category: str, slot: str) -> object:
                text = str(raw_val or "").strip()
                if text.startswith(UPLOAD_MARKER_PREFIX):
                    key = text[len(UPLOAD_MARKER_PREFIX) :]
                    if key not in uploaded_files:
                        raise ValueError(f"缺少上传的参考文件字段：{key}")
                    raw_bytes, part_mime = uploaded_files[key]
                    actual_mime, ext = detect_media_mime(raw_bytes, category)
                    placeholder = f"https://placeholder.example/{slot}-{len(staged_entries)}{ext}"
                    staged_entries.append((placeholder, raw_bytes, actual_mime or part_mime, category))
                    return placeholder
                if text.lower().startswith("data:"):
                    if is_happy and category == "image":
                        return text
                    raw_bytes, actual_mime, ext = decode_data_url_media(text, category)
                    placeholder = f"https://placeholder.example/{slot}-{len(staged_entries)}{ext}"
                    staged_entries.append((placeholder, raw_bytes, actual_mime, category))
                    return placeholder
                return raw_val

            for frame_key in ("first_frame", "last_frame"):
                if probe.get(frame_key):
                    probe[frame_key] = replace_item(probe[frame_key], "image", frame_key)
            for list_key, cat in (
                ("reference_images", "image"),
                ("reference_videos", "video"),
                ("reference_audios", "audio"),
            ):
                raw_list = probe.get(list_key)
                if isinstance(raw_list, list) and raw_list:
                    probe[list_key] = [replace_item(x, cat, list_key) for x in raw_list]

            # Validate full model constraints before minting any ephemeral URLs.
            validator(probe)

            upstream_base, upstream_headers = _resolve_upstream_target(payload, self.server.upstream_base)
            auth_header = self.headers.get("Authorization", "").strip()
            if auth_header:
                upstream_headers["Authorization"] = auth_header
            elif "X-Klong-Preset" not in upstream_headers:
                raise ValueError("缺少认证凭据，请先配置 API 密钥")

            final_payload = dict(probe)
            if staged_entries:
                public_base = resolve_public_base_url(dict(self.headers))
                if not public_base:
                    raise ValueError(
                        "当前未检测到公网域名，无法将本地上传的参考素材转为临时公网链接。"
                        "请通过公网域名访问或配置 KLONG_PUBLIC_BASE_URL，或直接使用公网 http/https 链接"
                    )
                url_map: dict[str, str] = {}
                for placeholder, raw_bytes, mime, cat in staged_entries:
                    tok, rel_path = self.server.store.register_media(raw_bytes, mime, category=cat)
                    registered_tokens.append(tok)
                    url_map[placeholder] = f"{public_base}{rel_path}"

                for frame_key in ("first_frame", "last_frame"):
                    val = str(final_payload.get(frame_key) or "")
                    if val in url_map:
                        final_payload[frame_key] = url_map[val]
                for list_key in ("reference_images", "reference_videos", "reference_audios"):
                    raw_list = final_payload.get(list_key)
                    if isinstance(raw_list, list):
                        final_payload[list_key] = [url_map.get(str(x), x) for x in raw_list]

            final_body = validator(final_payload)
            upstream_url = f"{upstream_base.rstrip('/')}/v1/videos"
            status_code, resp_json = _submit_upstream_task(upstream_url, final_body, upstream_headers, timeout=120)
            if not 200 <= status_code < 300:
                self.server.store.revoke_tokens(registered_tokens)
                self._json_response(resp_json, status_code)
                return

            task_id = str(resp_json.get("id") or resp_json.get("task_id") or (resp_json.get("data") or {}).get("id") or "").strip()
            if task_id:
                self.server.store.bind_job(registered_tokens, task_id)
            else:
                self.server.store.revoke_tokens(registered_tokens)
            self._json_response(resp_json, status_code)
        except Exception as exc:
            self.server.store.revoke_tokens(registered_tokens)
            self._json_response({"error": {"message": str(exc)}}, HTTPStatus.BAD_REQUEST)

    def do_POST(self) -> None:
        sec_site = self.headers.get("Sec-Fetch-Site", "").strip().lower()
        if sec_site == "cross-site":
            self._json_response({"error": {"message": "拒绝跨站调用"}}, HTTPStatus.FORBIDDEN)
            return
        parsed_path = urlparse(self.path)
        content_type = self.headers.get("Content-Type", "").strip()
        uploaded_files: dict[str, tuple[bytes, str]] = {}
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError("请求体超出大小限制")
            raw_bytes = self.rfile.read(length) if length else b""
            if parsed_path.path == "/api/video-relay/submit" and content_type.lower().startswith("multipart/form-data"):
                payload, uploaded_files = _parse_multipart_form(content_type, raw_bytes)
            else:
                payload = json.loads((raw_bytes or b"{}").decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("请求体须为 JSON 对象")
        except (ValueError, json.JSONDecodeError) as exc:
            self._json_response({"error": {"message": str(exc)}}, HTTPStatus.BAD_REQUEST)
            return

        if parsed_path.path in ("/api/seedream-relay/revoke", "/api/video-relay/revoke"):
            task_id = str(payload.get("task_id") or "").strip()
            revoked = self.server.store.revoke_job(task_id) if task_id else 0
            self._json_response({"ok": True, "revoked": revoked})
            return

        if parsed_path.path == "/api/video-relay/submit":
            self._handle_video_relay_submit(payload, uploaded_files)
            return

        if parsed_path.path != "/api/seedream-relay/submit":
            self._json_response({"error": {"message": "not found"}}, HTTPStatus.NOT_FOUND)
            return

        registered_tokens: list[str] = []
        try:
            model = str(payload.get("model") or "").strip()
            prompt = str(payload.get("prompt") or "")
            size = payload.get("size") or payload.get("resolution")
            count = payload.get("count", payload.get("n", 1))
            opts = payload.get("provider_options")
            raw_refs = payload.get("reference_images") or []
            if not isinstance(raw_refs, list) or len(raw_refs) > 14:
                raise ValueError("最多支持 14 张参考图")

            decoded_entries: list[tuple[str, bytes | None, str]] = []
            placeholder_refs: list[str] = []
            has_data_url = False
            for idx, item in enumerate(raw_refs):
                raw_str = str(item or "").strip()
                if raw_str.lower().startswith("data:image/"):
                    has_data_url = True
                    img_bytes, img_mime = decode_data_url_image(raw_str)
                    decoded_entries.append(("data", img_bytes, img_mime))
                    placeholder_refs.append(f"https://placeholder.example/ref-{idx}.png")
                else:
                    decoded_entries.append(("url", None, raw_str))
                    placeholder_refs.append(raw_str)

            # Validate full Seedream rules before creating any ephemeral URLs.
            seedream.task_body(model, prompt, size, count, placeholder_refs, opts)
            upstream_base, upstream_headers = _resolve_upstream_target(payload, self.server.upstream_base)
            auth_header = self.headers.get("Authorization", "").strip()
            if auth_header:
                upstream_headers["Authorization"] = auth_header
            elif "X-Klong-Preset" not in upstream_headers:
                raise ValueError("缺少认证凭据，请先配置 API 密钥")

            final_refs: list[str] = []
            if has_data_url:
                public_base = resolve_public_base_url(dict(self.headers))
                if not public_base:
                    raise ValueError(
                        "Seedream 仅接受公网参考图链接；当前未检测到公网域名。"
                        "请通过公网域名访问或配置 KLONG_PUBLIC_BASE_URL，或切换 OpenAI / Gemini 模型直传本地图"
                    )
                for kind, img_bytes, meta in decoded_entries:
                    if kind == "url":
                        final_refs.append(meta)
                    else:
                        assert img_bytes is not None
                        tok, rel_path = self.server.store.register(img_bytes, meta)
                        registered_tokens.append(tok)
                        final_refs.append(f"{public_base}{rel_path}")
            else:
                final_refs = placeholder_refs

            final_body = seedream.task_body(model, prompt, size, count, final_refs, opts)
            upstream_url = f"{upstream_base.rstrip('/')}{seedream.TASK_PATH}"
            status_code, resp_json = _submit_upstream_task(upstream_url, final_body, upstream_headers)
            if not 200 <= status_code < 300:
                self.server.store.revoke_tokens(registered_tokens)
                self._json_response(resp_json, status_code)
                return

            task_id = str(resp_json.get("task_id") or resp_json.get("id") or "").strip()
            if task_id:
                self.server.store.bind_job(registered_tokens, task_id)
            else:
                self.server.store.revoke_tokens(registered_tokens)
            # Return upstream JSON verbatim without exposing any /api/public-ref/ links.
            self._json_response(resp_json, status_code)
        except Exception as exc:
            self.server.store.revoke_tokens(registered_tokens)
            self._json_response({"error": {"message": str(exc)}}, HTTPStatus.BAD_REQUEST)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    server = RelayServer((args.host, args.port))
    print(f"[seedream-relay] listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
