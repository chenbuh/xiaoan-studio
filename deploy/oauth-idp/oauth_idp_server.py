#!/usr/bin/env python3
"""Lightweight OAuth 2.0 + PKCE (S256) sidecar Authorization Server for New API."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hashlib
import hmac
import html
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import ssl
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlparse
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def _clean(v: object) -> str:
    return str(v or "").strip()


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(text: str) -> bytes:
    s = str(text or "").strip()
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _load_master_key(data_dir: Path) -> bytes:
    env_val = _clean(os.environ.get("OAUTH_MASTER_KEY"))
    if env_val:
        try:
            raw = bytes.fromhex(env_val) if len(env_val) == 64 else _b64u_decode(env_val)
            if len(raw) >= 32:
                return raw[:32]
        except Exception:
            pass
    key_file = data_dir / ".idp.key"
    if key_file.is_file():
        try:
            raw = _b64u_decode(key_file.read_text(encoding="utf-8"))
            if len(raw) == 32:
                return raw
        except Exception:
            pass
    data_dir.mkdir(parents=True, exist_ok=True)
    fresh = secrets.token_bytes(32)
    tmp = key_file.with_name(f".idp.key.{secrets.token_hex(4)}.tmp")
    tmp.write_text(_b64u_encode(fresh), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
        tmp.replace(key_file)
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    finally:
        tmp.unlink(missing_ok=True)
    return fresh


class OAuthIdPStore:
    """Thread-safe SQLite store and AES-256-GCM secret wrapper for the OAuth 2.0 sidecar."""

    CODE_TTL_SECONDS = 60
    NONCE_TTL_SECONDS = 600
    ACCESS_TTL_SECONDS = 86400
    REFRESH_TTL_SECONDS = 30 * 86400

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "idp.db"
        self.master_key = _load_master_key(self.data_dir)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS consent_nonces (
                    nonce_hash TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    newapi_user_id TEXT NOT NULL,
                    query_json TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_codes (
                    code_hash TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    newapi_user_id TEXT NOT NULL,
                    newapi_username TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    scopes TEXT NOT NULL,
                    code_challenge TEXT NOT NULL,
                    code_challenge_method TEXT NOT NULL,
                    newapi_token_enc TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS oauth_tokens (
                    access_hash TEXT PRIMARY KEY,
                    refresh_hash TEXT NOT NULL UNIQUE,
                    client_id TEXT NOT NULL,
                    newapi_user_id TEXT NOT NULL,
                    newapi_username TEXT NOT NULL,
                    scopes TEXT NOT NULL,
                    newapi_token_enc TEXT NOT NULL,
                    access_expires_at REAL NOT NULL,
                    refresh_expires_at REAL NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS panel_access_tokens (
                    client_id TEXT NOT NULL,
                    newapi_user_id TEXT NOT NULL,
                    token_enc TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(client_id, newapi_user_id)
                );
                """
            )

    def _token_hash(self, raw: str) -> str:
        return hmac.new(self.master_key, f"xiaoan-idp-tok:{raw}".encode("utf-8"), hashlib.sha256).hexdigest()

    def _derive_dek(self, salt: bytes, aad: str) -> bytes:
        return HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            info=f"xiaoan-idp-aes256gcm:{aad}".encode("utf-8"),
        ).derive(self.master_key)

    def encrypt_token(self, plaintext: str, aad: str) -> str:
        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(12)
        ct = AESGCM(self._derive_dek(salt, aad)).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
        return "v1:" + _b64u_encode(salt + nonce + ct)

    def decrypt_token(self, envelope: str, aad: str) -> str:
        if not envelope.startswith("v1:"):
            raise ValueError("invalid token envelope")
        raw = _b64u_decode(envelope[3:])
        if len(raw) < 44:
            raise ValueError("corrupted token envelope")
        dek = self._derive_dek(raw[:16], aad)
        return AESGCM(dek).decrypt(raw[16:28], raw[28:], aad.encode("utf-8")).decode("utf-8")

    @staticmethod
    def _panel_token_aad(client_id: str, newapi_user_id: str) -> str:
        return f"panel:{client_id}:{newapi_user_id}"

    def has_panel_access_token(self, client_id: str, newapi_user_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM panel_access_tokens WHERE client_id=? AND newapi_user_id=?",
                (str(client_id), str(newapi_user_id)),
            ).fetchone()
            if not row:
                # Previous releases kept the PAT encrypted only alongside issued OAuth tokens.
                row = conn.execute(
                    "SELECT 1 FROM oauth_tokens WHERE client_id=? AND newapi_user_id=? LIMIT 1",
                    (str(client_id), str(newapi_user_id)),
                ).fetchone()
        return row is not None

    def get_panel_access_token(self, client_id: str, newapi_user_id: str) -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT token_enc FROM panel_access_tokens WHERE client_id=? AND newapi_user_id=?",
                (str(client_id), str(newapi_user_id)),
            ).fetchone()
            legacy = False
            if not row:
                row = conn.execute(
                    "SELECT newapi_token_enc AS token_enc FROM oauth_tokens "
                    "WHERE client_id=? AND newapi_user_id=? ORDER BY created_at DESC LIMIT 1",
                    (str(client_id), str(newapi_user_id)),
                ).fetchone()
                legacy = row is not None
        if not row:
            return ""
        try:
            return self.decrypt_token(
                row["token_enc"],
                f"tok:{newapi_user_id}" if legacy else self._panel_token_aad(client_id, newapi_user_id),
            )
        except (InvalidTag, ValueError):
            return ""

    def save_panel_access_token(self, client_id: str, newapi_user_id: str, raw_token: str) -> None:
        token = _clean(raw_token)
        if not token:
            raise ValueError("panel access token is required")
        uid = str(newapi_user_id)
        client = str(client_id)
        encrypted = self.encrypt_token(token, self._panel_token_aad(client, uid))
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO panel_access_tokens(client_id, newapi_user_id, token_enc, updated_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(client_id, newapi_user_id) DO UPDATE SET "
                "token_enc=excluded.token_enc, updated_at=excluded.updated_at",
                (client, uid, encrypted, time.time()),
            )

    def issue_consent_nonce(self, client_id: str, newapi_uid: str, query_payload: dict[str, Any]) -> str:
        raw = secrets.token_urlsafe(24)
        nh = self._token_hash(raw)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM consent_nonces WHERE expires_at <= ?", (now_ts,))
            conn.execute(
                "INSERT INTO consent_nonces(nonce_hash, client_id, newapi_user_id, query_json, expires_at) VALUES (?, ?, ?, ?, ?)",
                (nh, client_id, str(newapi_uid or ""), json.dumps(query_payload), now_ts + self.NONCE_TTL_SECONDS),
            )
        return raw

    def consume_consent_nonce(self, raw_nonce: str, newapi_uid: str = "") -> dict[str, Any] | None:
        if not raw_nonce:
            return None
        nh = self._token_hash(raw_nonce)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM consent_nonces WHERE nonce_hash=?", (nh,)).fetchone()
            conn.execute("DELETE FROM consent_nonces WHERE nonce_hash=?", (nh,))
            if not row or row["expires_at"] <= now_ts:
                return None
            if row["newapi_user_id"] and newapi_uid and row["newapi_user_id"] != str(newapi_uid):
                return None
            return json.loads(row["query_json"])

    def issue_auth_code(
        self,
        *,
        client_id: str,
        newapi_user_id: str,
        newapi_username: str,
        redirect_uri: str,
        scopes: str,
        code_challenge: str,
        code_challenge_method: str,
        newapi_token: str,
    ) -> str:
        raw_code = secrets.token_urlsafe(32)
        ch = self._token_hash(raw_code)
        uid = str(newapi_user_id)
        enc = self.encrypt_token(newapi_token, f"code:{uid}")
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM auth_codes WHERE expires_at <= ?", (now_ts,))
            conn.execute(
                "INSERT INTO auth_codes(code_hash, client_id, newapi_user_id, newapi_username, redirect_uri, scopes, code_challenge, code_challenge_method, newapi_token_enc, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ch, client_id, uid, newapi_username, redirect_uri, scopes, code_challenge, code_challenge_method, enc, now_ts + self.CODE_TTL_SECONDS),
            )
        return raw_code

    def exchange_auth_code(self, *, raw_code: str, client_id: str, redirect_uri: str, code_verifier: str) -> dict[str, Any]:
        ch = self._token_hash(raw_code)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM auth_codes WHERE code_hash=?", (ch,)).fetchone()
            conn.execute("DELETE FROM auth_codes WHERE code_hash=?", (ch,))
            if not row or row["expires_at"] <= now_ts:
                raise ValueError("授权码无效或已过期")
            if row["client_id"] != client_id or row["redirect_uri"] != redirect_uri:
                raise ValueError("client_id 或 redirect_uri 不匹配")
            if row["code_challenge_method"] != "S256" or not code_verifier:
                raise ValueError("PKCE 参数缺失")
            calc = _b64u_encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
            if not hmac.compare_digest(calc, row["code_challenge"]):
                raise ValueError("PKCE code_verifier 校验失败")
            newapi_tok = self.decrypt_token(row["newapi_token_enc"], f"code:{row['newapi_user_id']}")
            return self._issue_token_pair_conn(
                conn,
                client_id=client_id,
                newapi_user_id=row["newapi_user_id"],
                newapi_username=row["newapi_username"],
                scopes=row["scopes"],
                newapi_token=newapi_tok,
            )

    def refresh_token_pair(self, *, raw_refresh: str, client_id: str) -> dict[str, Any]:
        rh = self._token_hash(raw_refresh)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM oauth_tokens WHERE refresh_hash=?", (rh,)).fetchone()
            if not row or row["refresh_expires_at"] <= now_ts or row["client_id"] != client_id:
                raise ValueError("refresh_token 无效或已过期")
            newapi_tok = self.decrypt_token(row["newapi_token_enc"], f"tok:{row['newapi_user_id']}")
            conn.execute("DELETE FROM oauth_tokens WHERE refresh_hash=?", (rh,))
            return self._issue_token_pair_conn(
                conn,
                client_id=client_id,
                newapi_user_id=row["newapi_user_id"],
                newapi_username=row["newapi_username"],
                scopes=row["scopes"],
                newapi_token=newapi_tok,
            )

    def _issue_token_pair_conn(
        self,
        conn: sqlite3.Connection,
        *,
        client_id: str,
        newapi_user_id: str,
        newapi_username: str,
        scopes: str,
        newapi_token: str,
    ) -> dict[str, Any]:
        now_ts = time.time()
        access_tok = f"xao_{secrets.token_urlsafe(32)}"
        refresh_tok = f"xar_{secrets.token_urlsafe(32)}"
        enc = self.encrypt_token(newapi_token, f"tok:{newapi_user_id}")
        conn.execute("DELETE FROM oauth_tokens WHERE refresh_expires_at <= ?", (now_ts,))
        conn.execute(
            "INSERT INTO oauth_tokens(access_hash, refresh_hash, client_id, newapi_user_id, newapi_username, scopes, newapi_token_enc, access_expires_at, refresh_expires_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self._token_hash(access_tok),
                self._token_hash(refresh_tok),
                client_id,
                str(newapi_user_id),
                newapi_username,
                scopes,
                enc,
                now_ts + self.ACCESS_TTL_SECONDS,
                now_ts + self.REFRESH_TTL_SECONDS,
                now_ts,
            ),
        )
        return {
            "access_token": access_tok,
            "refresh_token": refresh_tok,
            "token_type": "Bearer",
            "expires_in": self.ACCESS_TTL_SECONDS,
            "scope": scopes,
        }

    def validate_access_token(self, raw_access: str, required_scope: str) -> dict[str, Any] | None:
        if not raw_access:
            return None
        ah = self._token_hash(raw_access)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM oauth_tokens WHERE access_hash=?", (ah,)).fetchone()
        if not row or row["access_expires_at"] <= now_ts:
            return None
        scopes = set(str(row["scopes"] or "").split())
        if required_scope and required_scope not in scopes:
            return None
        return {
            "client_id": row["client_id"],
            "newapi_user_id": row["newapi_user_id"],
            "newapi_username": row["newapi_username"],
            "scopes": scopes,
            "newapi_token": self.decrypt_token(row["newapi_token_enc"], f"tok:{row['newapi_user_id']}"),
        }


def _mask_key(raw_key: str) -> str:
    s = str(raw_key or "").strip()
    if not s:
        return ""
    if not s.startswith("sk-") and "*" not in s:
        s = f"sk-{s}"
    if "*" in s:
        return s
    if len(s) <= 10:
        return f"{s[:3]}****{s[-2:]}"
    return f"{s[:6]}****{s[-4:]}"


def _normalize_raw_sk(raw_key: str) -> str:
    s = str(raw_key or "").strip()
    if not s:
        return ""
    if not s.startswith("sk-"):
        return f"sk-{s}"
    return s


class _SlidingRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter with bounded bucket count."""

    def __init__(self, max_buckets: int = 4096) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, list[float]] = {}
        self._max_buckets = max(256, int(max_buckets))

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        cutoff = now - max(1, int(window_seconds))
        with self._lock:
            hits = [t for t in self._buckets.get(key, []) if t > cutoff]
            if len(hits) >= max(1, int(limit)):
                self._buckets[key] = hits
                return False
            hits.append(now)
            self._buckets[key] = hits
            if len(self._buckets) > self._max_buckets:
                stale = [k for k, v in self._buckets.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    self._buckets.pop(k, None)
                if len(self._buckets) > self._max_buckets:
                    for k in list(self._buckets.keys())[: len(self._buckets) - self._max_buckets]:
                        self._buckets.pop(k, None)
            return True


class OAuthIdPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        *,
        store: OAuthIdPStore,
        newapi_internal_url: str,
        newapi_public_url: str,
        client_id: str,
        client_secret: str,
        allowed_redirect_uris: list[str],
    ) -> None:
        super().__init__(address, OAuthIdPHandler)
        self.store = store
        self.newapi_internal_url = newapi_internal_url.rstrip("/")
        self.newapi_public_url = newapi_public_url.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.allowed_redirect_uris = [u.strip() for u in allowed_redirect_uris if u.strip()]
        self.rate_limiter = _SlidingRateLimiter()


class OAuthIdPHandler(BaseHTTPRequestHandler):
    server: OAuthIdPServer
    server_version = "XiaoAnOAuthIdP"
    sys_version = ""

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _client_ip(self) -> str:
        peer = _clean(self.client_address[0] if self.client_address else "")
        if peer in {"127.0.0.1", "::1"}:
            for hdr in ("CF-Connecting-IP", "X-Real-IP"):
                val = _clean(self.headers.get(hdr))
                if val:
                    return val[:64]
            xff = _clean(self.headers.get("X-Forwarded-For"))
            if xff:
                return _clean(xff.split(",", 1)[0])[:64]
        return peer[:64] or "unknown"

    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        self.end_headers()
        self.wfile.write(body)

    def _is_https(self) -> bool:
        proto = _clean(self.headers.get("X-Forwarded-Proto")).split(",", 1)[0].strip().lower()
        return proto == "https" or isinstance(self.connection, ssl.SSLSocket)

    def _read_cookie(self, name: str) -> str:
        raw = str(self.headers.get("Cookie") or "")
        for part in raw.split(";"):
            k, sep, v = part.strip().partition("=")
            if sep and k.strip() == name:
                return v.strip().strip('"')
        return ""

    def _consent_cookie(self, nonce: str = "") -> str:
        sec = "; Secure" if self._is_https() else ""
        if not nonce:
            return f"xiaoan_oauth_consent=; Path=/oauth2/authorize; HttpOnly; SameSite=Lax; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT{sec}"
        return f"xiaoan_oauth_consent={nonce}; Path=/oauth2/authorize; HttpOnly; SameSite=Lax; Max-Age=600{sec}"

    def _html(self, body_html: str, status: int = 200, *, set_cookies: list[str] | None = None) -> None:
        raw = body_html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        for sc in (set_cookies or []):
            if sc:
                self.send_header("Set-Cookie", sc)
        self.end_headers()
        self.wfile.write(raw)

    def _js(self, body_js: str) -> None:
        raw = body_js.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/javascript; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        self.end_headers()
        self.wfile.write(raw)

    def _redirect(self, location: str, *, set_cookies: list[str] | None = None) -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        for sc in (set_cookies or []):
            if sc:
                self.send_header("Set-Cookie", sc)
        self.end_headers()

    def _newapi_call(
        self,
        path: str,
        *,
        method: str = "GET",
        cookie_header: str = "",
        bearer_token: str = "",
        newapi_uid: str = "",
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.server.newapi_internal_url}{path}"
        headers = {"Accept": "application/json"}
        data = None
        if cookie_header:
            headers["Cookie"] = cookie_header
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"
        if newapi_uid:
            headers["New-Api-User"] = str(newapi_uid)
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(url, data=data, method=method, headers=headers)
        ctx = ssl.create_default_context() if url.startswith("https://") else None
        try:
            with urlopen(req, timeout=12, context=ctx) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            try:
                raw = err.read().decode("utf-8", "replace")
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = {"success": False, "message": raw}
                parsed["_http_status"] = err.code
                return parsed
            finally:
                err.close()
        except URLError as exc:
            raise ValueError(f"无法连接主站 New API: {exc}") from exc

    def _validate_panel_access_token(self, raw_token: str, expected_uid: str) -> tuple[str, str]:
        """Validate a user-created, read-only New API PAT for Xiaoan integration."""
        token = _clean(raw_token)
        if not token:
            return "", "scoped_access_token_required"
        profile_res = self._newapi_call(
            "/api/user/self",
            bearer_token=token,
            newapi_uid=expected_uid,
        )
        profile = profile_res.get("data") if isinstance(profile_res.get("data"), dict) else {}
        if not profile_res.get("success") or str(profile.get("id") or "") != str(expected_uid):
            return "", "invalid_scoped_access_token"
        keys_res = self._newapi_call(
            "/api/token/?p=1&size=1&page_size=1",
            bearer_token=token,
            newapi_uid=expected_uid,
        )
        if not keys_res.get("success"):
            return "", "api_key_read_scope_required"
        # Probe a deliberately nonexistent key ID; middleware checks the reveal scope before
        # controller lookup, so no real API key is ever read during consent.
        reveal_probe = self._newapi_call(
            "/api/token/0/key",
            method="POST",
            bearer_token=token,
            newapi_uid=expected_uid,
        )
        if int(reveal_probe.get("_http_status") or 200) == 403:
            return "", "api_key_reveal_scope_required"
        if reveal_probe.get("success"):
            return "", "api_key_scope_probe_unexpected_result"
        return token, ""

    def _parse_bearer(self) -> str:
        auth = _clean(self.headers.get("Authorization"))
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return ""

    def _extract_newapi_tokens(self, resp_data: Any) -> list[dict[str, Any]]:
        if isinstance(resp_data, list):
            return [x for x in resp_data if isinstance(x, dict)]
        if isinstance(resp_data, dict):
            items = resp_data.get("items") or resp_data.get("data") or []
            if isinstance(items, list):
                return [x for x in items if isinstance(x, dict)]
        return []

    def _check_redirect_uri(self, uri: str) -> bool:
        if not uri:
            return False
        if self.server.allowed_redirect_uris:
            return uri in self.server.allowed_redirect_uris
        parsed = urlparse(uri)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and parsed.path == "/api/auth/oauth/callback"

    _AUTHORIZE_BRIDGE_JS = r"""(function () {
  var root = document.getElementById('xa-auth-root');
  if (!root || root.getAttribute('data-preauthed') === '1') return;
  var loadingEl = document.getElementById('xa-loading');
  var unauthEl = document.getElementById('xa-unauth');
  var consentEl = document.getElementById('xa-consent');
  var userLabelEl = document.getElementById('xa-user-label');
  var tokenInput = document.getElementById('xa-access-token');
  var panelTokenInput = document.getElementById('xa-panel-token');
  var panelTokenStatusEl = document.getElementById('xa-panel-token-status');
  var approveBtn = document.getElementById('xa-approve-btn');
  var retryBtn = document.getElementById('xa-retry-btn');
  var errMsgEl = document.getElementById('xa-login-hint');
  var checking = false;
  var authed = false;

  function showState(state, msg) {
    loadingEl.classList.toggle('hidden', state !== 'loading');
    unauthEl.classList.toggle('hidden', state !== 'unauth');
    consentEl.classList.toggle('hidden', state !== 'authed');
    if (errMsgEl && msg) {
      errMsgEl.textContent = msg;
    }
  }

  async function checkPanelTokenBinding(accessToken) {
    var details = document.getElementById('xa-panel-token-details');
    var summary = document.getElementById('xa-panel-token-summary');
    if (!panelTokenInput || !panelTokenStatusEl || !details || !summary) return;
    if (panelTokenStatusEl.getAttribute('role') === 'alert') return;
    var bound = null;
    try {
      var bindingRes = await fetch('/oauth2/panel-token/status', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Accept': 'application/json',
          'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'
        },
        body: new URLSearchParams({ access_token: accessToken }).toString()
      });
      if (bindingRes.ok) {
        var bindingData = await bindingRes.json();
        if (bindingData && typeof bindingData.bound === 'boolean') bound = bindingData.bound;
      }
    } catch (_) {
      // A failed status check is not proof of a missing PAT. Approval still validates it.
    }
    panelTokenInput.required = bound === false;
    details.open = bound === false;
    if (bound === true) {
      panelTokenStatusEl.textContent = panelTokenStatusEl.dataset.saved;
      summary.textContent = '更换令牌';
    } else if (bound === null) {
      panelTokenStatusEl.textContent = '暂时无法确认令牌状态。已绑定可直接授权，首次使用请展开填写。';
      summary.textContent = '填写或更换令牌';
    }
  }

  async function checkSession(attempt) {
    if (checking) return;
    checking = true;
    showState('loading');
    try {
      var res = await fetch('/api/user/auth/refresh', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Accept': 'application/json' }
      });
      var data = null;
      try { data = await res.json(); } catch (_) {}
      if (res.status === 409 && data && data.code === 'AUTH_REFRESH_RACE' && attempt < 2) {
        checking = false;
        setTimeout(function () { checkSession(attempt + 1); }, 350);
        return;
      }
      var bundle = data && data.data;
      if (res.ok && data && data.success && bundle && bundle.access_token) {
        var u = bundle.user || {};
        var name = String(u.display_name || u.username || '主站用户');
        var uid = String(u.id || '');
        userLabelEl.textContent = uid ? (name + ' (UID: ' + uid + ')') : name;
        tokenInput.value = String(bundle.access_token);
        await checkPanelTokenBinding(tokenInput.value);
        approveBtn.disabled = false;
        authed = true;
        showState('authed');
        checking = false;
        return;
      }
      authed = false;
      showState('unauth', '未检测到有效的主站登录会话，请先登录小安主站后再继续授权。');
    } catch (_) {
      authed = false;
      showState('unauth', '检测主站登录状态失败，请确认主站已登录后点击重新检测。');
    }
    checking = false;
  }

  if (retryBtn) {
    retryBtn.addEventListener('click', function () { checkSession(0); });
  }
  window.addEventListener('focus', function () {
    if (!authed && !checking) checkSession(0);
  });
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden && !authed && !checking) checkSession(0);
  });
  checkSession(0);
})();
"""

    def _render_authorize_page(
        self,
        *,
        scopes: list[str],
        nonce: str,
        user: dict[str, Any] | None = None,
        panel_token_bound: bool = False,
        panel_token_error: str = "",
    ) -> str:
        preauthed = user is not None
        uname = html.escape(_clean(user.get("display_name")) or _clean(user.get("username")) or "用户") if user else ""
        uid = html.escape(str(user.get("id") or "")) if user else ""
        user_label = f"{uname} (UID: {uid})" if preauthed else "检测中..."
        scope_desc = {
            "profile": "读取您的主站基础资料（用户 ID、用户名、显示名称、邮箱）",
            "quota": "实时查询您的主站可用余额、已用额度与所属分组",
            "tokens": "读取您的主站 API Key 名称清单，并允许您一键同步密钥至小安工作台加密保险箱",
        }
        items_html = "".join(
            f"<li><span class='dot'></span><span>{html.escape(scope_desc.get(s, s))}</span></li>"
            for s in scopes
        )
        signin_url = html.escape(f"{self.server.newapi_public_url}/sign-in")
        token_page_url = html.escape(self.server.newapi_public_url.rstrip("/") + "/")
        escaped_nonce = html.escape(nonce)
        loading_cls = "hidden" if preauthed else ""
        consent_cls = "" if preauthed else "hidden"
        script_tag = "" if preauthed else '<script src="/oauth2/authorize.js" defer></script>'
        panel_token_required = "" if panel_token_bound else "required"
        panel_details_open = "" if panel_token_bound else " open"
        panel_summary = "更换令牌" if panel_token_bound else "填写个人访问令牌"
        saved_status = "此主站账号已保存个人访问令牌，无需重复填写。点击「同意授权并登录」即可。"
        panel_token_status = (
            saved_status if panel_token_bound
            else "首次授权请填写个人访问令牌。验证通过后将按账号加密保存，后续登录可直接授权。"
        )
        panel_status_role = "status"
        if panel_token_error:
            panel_status_role = "alert"
            panel_token_status = html.escape(panel_token_error)
            panel_details_open = " open"
            panel_summary = "更换令牌"
        return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>授权登录 · 小安工作台</title>
<style>
  body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:#0b101b; color:#e2e8f0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; padding:20px; }}
  .card {{ width:100%; max-width:440px; background:#121a2b; border:1px solid rgba(148,163,184,0.18); border-radius:18px; padding:26px; box-shadow:0 24px 64px rgba(0,0,0,0.45); }}
  h1 {{ margin:0 0 6px; font-size:18px; }}
  .sub {{ margin:0 0 18px; font-size:13px; color:#94a3b8; line-height:1.5; }}
  .acct {{ padding:10px 12px; border-radius:10px; background:rgba(59,130,246,0.12); border:1px solid rgba(59,130,246,0.28); font-size:13px; margin-bottom:16px; }}
  .warn {{ padding:12px 14px; border-radius:10px; background:rgba(245,158,11,0.12); border:1px solid rgba(245,158,11,0.3); font-size:13px; color:#fde68a; line-height:1.55; margin-bottom:16px; }}
  .token-box {{ margin:0 0 18px; padding:12px; border-radius:10px; background:rgba(15,23,42,0.75); border:1px solid rgba(148,163,184,0.2); }}
  .token-box summary {{ cursor:pointer; color:#7dd3fc; font-size:13px; font-weight:600; }}
  .token-box details[open] summary {{ margin-bottom:10px; }}
  .token-box label {{ display:block; margin:10px 0 8px; font-size:13px; font-weight:600; }}
  .token-box p {{ margin:0 0 10px; color:#94a3b8; font-size:12px; line-height:1.55; }}
  .token-help {{ margin:0 0 8px; color:#cbd5e1; font-size:12px; line-height:1.6; }}
  .token-help-link {{ display:inline-block; color:#7dd3fc; font-size:12px; line-height:1.6; text-decoration:none; }}
  .token-help-link:hover {{ text-decoration:underline; }}
  .token-box input {{ width:100%; box-sizing:border-box; height:40px; padding:0 11px; border:1px solid rgba(148,163,184,0.3); border-radius:8px; background:#0b101b; color:#e2e8f0; font-size:13px; }}
  ul {{ list-style:none; padding:0; margin:0 0 20px; display:grid; gap:10px; }}
  li {{ display:flex; align-items:flex-start; gap:9px; font-size:13px; color:#cbd5e1; line-height:1.45; }}
  .dot {{ width:7px; height:7px; border-radius:50%; background:#38bdf8; margin-top:6px; flex-shrink:0; }}
  .actions {{ display:flex; gap:10px; flex-wrap:wrap; }}
  button, a.btn {{ flex:1; min-width:120px; height:40px; border-radius:10px; border:1px solid transparent; font-size:14px; font-weight:600; cursor:pointer; display:inline-flex; align-items:center; justify-content:center; text-decoration:none; box-sizing:border-box; }}
  .approve {{ background:#2563eb; color:#fff; }}
  .approve:hover {{ background:#1d4ed8; }}
  .approve:disabled {{ opacity:0.55; cursor:not-allowed; }}
  .deny {{ background:transparent; color:#94a3b8; border-color:rgba(148,163,184,0.25); }}
  .hidden {{ display:none !important; }}
  .mt10 {{ margin-top:10px; }}
</style>
</head>
<body>
  <div id="xa-auth-root" class="card" data-preauthed="{'1' if preauthed else '0'}">
    <h1>授权登录小安工作台</h1>
    <p class="sub">您正在使用 <strong>{html.escape(self.server.newapi_public_url)}</strong> 的主站账号授权接入「小安工作台」。</p>

    <div id="xa-loading" class="acct {loading_cls}">正在检测您的主站登录状态，请稍候…</div>

    <div id="xa-unauth" class="hidden">
      <div id="xa-login-hint" class="warn">未检测到有效的主站登录会话，请先登录小安主站后再继续授权。</div>
      <div class="actions">
        <a href="{signin_url}" target="_blank" rel="noopener noreferrer" class="btn approve">前往主站登录</a>
        <button type="button" id="xa-retry-btn" class="deny">我已登录，重新检测</button>
      </div>
      <form method="post" action="/oauth2/authorize" class="actions mt10">
        <input type="hidden" name="nonce" value="{escaped_nonce}" />
        <button type="submit" name="decision" value="deny" class="deny">取消并返回工作台</button>
      </form>
    </div>

    <div id="xa-consent" class="{consent_cls}">
      <div class="acct">当前登录主站账号：<strong id="xa-user-label">{user_label}</strong></div>
      <ul>{items_html}</ul>
      <form method="post" action="/oauth2/authorize" class="actions">
        <input type="hidden" name="nonce" value="{escaped_nonce}" />
        <input type="hidden" id="xa-access-token" name="access_token" value="" />
        <div class="token-box" style="flex-basis:100%">
          <p id="xa-panel-token-status" role="{panel_status_role}" class="token-help" data-saved="{saved_status}">{panel_token_status}</p>
          <details id="xa-panel-token-details"{panel_details_open}>
            <summary id="xa-panel-token-summary">{panel_summary}</summary>
            <p class="token-help">打开主站，进入「个人 → 安全与访问 → 访问令牌」，点击「创建访问令牌」。令牌必须属于上方显示的账号。</p>
            <p class="token-help">为启用实时额度和 API Key 同步，仅授予 <code>profile:read</code>、<code>api_key:read</code>、<code>api_key:reveal</code>。建议设置有效期，创建后立即复制。不要填写主站密码或普通 API Key。</p>
            <a class="token-help-link" href="{token_page_url}" target="_blank" rel="noopener noreferrer">打开主站创建访问令牌（新标签页）</a>
            <label for="xa-panel-token">小安专用个人访问令牌</label>
            <input id="xa-panel-token" name="panel_access_token" type="password" autocomplete="off" spellcheck="false" placeholder="粘贴个人访问令牌" {panel_token_required} />
          </details>
        </div>
        <button type="submit" name="decision" value="deny" class="deny" formnovalidate>取消</button>
        <button type="submit" id="xa-approve-btn" name="decision" value="approve" class="approve" {'' if preauthed else 'disabled'}>同意授权并登录</button>
      </form>
    </div>
  </div>
  {script_tag}
</body>
</html>"""

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in {"/oauth2/health", "/health"}:
            self._json({"ok": True, "service": "xiaoan-oauth-idp"}); return

        if parsed.path == "/oauth2/authorize.js":
            self._js(self._AUTHORIZE_BRIDGE_JS); return

        if parsed.path == "/oauth2/authorize":
            if not self.server.rate_limiter.allow(f"auth:{self._client_ip()}", 30, 300):
                self._html("<h1>429 授权请求过于频繁，请稍后再试</h1>", HTTPStatus.TOO_MANY_REQUESTS); return
            q = parse_qs(parsed.query)
            client_id = _clean(q.get("client_id", [""])[0])
            redirect_uri = _clean(q.get("redirect_uri", [""])[0])
            response_type = _clean(q.get("response_type", [""])[0])
            state = _clean(q.get("state", [""])[0])
            scope_raw = _clean(q.get("scope", ["profile quota tokens"])[0]) or "profile quota tokens"
            code_challenge = _clean(q.get("code_challenge", [""])[0])
            code_method = _clean(q.get("code_challenge_method", [""])[0])

            if client_id != self.server.client_id or not self._check_redirect_uri(redirect_uri):
                self._html("<h1>400 Invalid OAuth client_id or redirect_uri</h1>", HTTPStatus.BAD_REQUEST); return
            if response_type != "code" or code_method != "S256" or not code_challenge or not state:
                self._html("<h1>400 Invalid OAuth PKCE/state request</h1>", HTTPStatus.BAD_REQUEST); return

            scopes = [s for s in scope_raw.split() if s in {"profile", "quota", "tokens"}] or ["profile"]
            cookie_hdr = self.headers.get("Cookie", "")
            user: dict[str, Any] | None = None
            if cookie_hdr:
                self_res = self._newapi_call("/api/user/self", cookie_header=cookie_hdr)
                if self_res.get("success") and isinstance(self_res.get("data"), dict) and self_res["data"].get("id"):
                    user = self_res["data"]

            uid = str(user.get("id") or "") if user else ""
            uname = _clean(user.get("username")) if user else ""
            nonce = self.server.store.issue_consent_nonce(
                client_id,
                uid,
                {
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "state": state,
                    "scopes": " ".join(scopes),
                    "code_challenge": code_challenge,
                    "code_challenge_method": code_method,
                    "newapi_user_id": uid,
                    "newapi_username": uname,
                },
            )
            panel_token_bound = bool(
                user
                and self.server.store.has_panel_access_token(client_id, str(user.get("id") or ""))
            )
            self._html(
                self._render_authorize_page(
                    scopes=scopes,
                    nonce=nonce,
                    user=user,
                    panel_token_bound=panel_token_bound,
                ),
                set_cookies=[self._consent_cookie(nonce)],
            )
            return

        bearer = self._parse_bearer()
        if parsed.path in {"/oauth2/userinfo", "/oauth2/quota", "/oauth2/tokens"}:
            if not self.server.rate_limiter.allow(f"api:{self._client_ip()}", 120, 60):
                self._json({"error": "rate_limit_exceeded"}, HTTPStatus.TOO_MANY_REQUESTS); return
        if parsed.path == "/oauth2/userinfo":
            tok = self.server.store.validate_access_token(bearer, "profile")
            if not tok:
                self._json({"error": "invalid_token"}, HTTPStatus.UNAUTHORIZED); return
            res = self._newapi_call("/api/user/self", bearer_token=tok["newapi_token"], newapi_uid=tok["newapi_user_id"])
            if not res.get("success") or not isinstance(res.get("data"), dict):
                self._json({"error": "upstream_user_unavailable"}, HTTPStatus.BAD_GATEWAY); return
            u = res["data"]
            self._json({
                "sub": str(u.get("id") or tok["newapi_user_id"]),
                "username": _clean(u.get("username") or tok["newapi_username"]),
                "display_name": _clean(u.get("display_name")),
                "email": _clean(u.get("email")),
                "group": _clean(u.get("group") or "default"),
                "quota": int(u.get("quota") or 0),
                "used_quota": int(u.get("used_quota") or 0),
                "request_count": int(u.get("request_count") or 0),
            }); return

        if parsed.path == "/oauth2/quota":
            tok = self.server.store.validate_access_token(bearer, "quota")
            if not tok:
                self._json({"error": "invalid_token"}, HTTPStatus.UNAUTHORIZED); return
            u_res = self._newapi_call("/api/user/self", bearer_token=tok["newapi_token"], newapi_uid=tok["newapi_user_id"])
            if not u_res.get("success") or not isinstance(u_res.get("data"), dict):
                self._json({"error": "upstream_quota_unavailable"}, HTTPStatus.BAD_GATEWAY); return
            s_res = self._newapi_call("/api/status")
            s_data = s_res.get("data") if isinstance(s_res.get("data"), dict) else {}
            u = u_res["data"]
            q_per_unit = float(s_data.get("quota_per_unit") or 500000)
            usd_rate = float(s_data.get("usd_exchange_rate") or 7.3)
            rem = int(u.get("quota") or 0)
            used = int(u.get("used_quota") or 0)
            rem_usd = round(rem / q_per_unit, 4) if q_per_unit else 0.0
            used_usd = round(used / q_per_unit, 4) if q_per_unit else 0.0
            self._json({
                "sub": str(u.get("id") or tok["newapi_user_id"]),
                "username": _clean(u.get("username") or tok["newapi_username"]),
                "group": _clean(u.get("group") or "default"),
                "quota": rem,
                "used_quota": used,
                "request_count": int(u.get("request_count") or 0),
                "quota_per_unit": int(q_per_unit),
                "usd_exchange_rate": usd_rate,
                "remaining_usd": rem_usd,
                "used_usd": used_usd,
                "remaining_cny": round(rem_usd * usd_rate, 2),
                "used_cny": round(used_usd * usd_rate, 2),
            }); return

        if parsed.path == "/oauth2/tokens":
            tok = self.server.store.validate_access_token(bearer, "tokens")
            if not tok:
                self._json({"error": "invalid_token"}, HTTPStatus.UNAUTHORIZED); return
            res = self._newapi_call("/api/token/?p=1&size=100&page_size=100", bearer_token=tok["newapi_token"], newapi_uid=tok["newapi_user_id"])
            if not res.get("success"):
                self._json({"error": _clean(res.get("message")) or "upstream_tokens_unavailable"}, HTTPStatus.BAD_GATEWAY); return
            raw_tokens = self._extract_newapi_tokens(res.get("data"))
            out = [
                {
                    "id": str(t.get("id") or ""),
                    "name": _clean(t.get("name") or f"Token #{t.get('id', '')}"),
                    "masked_key": _mask_key(str(t.get("key") or "")),
                    "status": int(t.get("status") or 0),
                    "remain_quota": int(t.get("remain_quota") or 0),
                    "used_quota": int(t.get("used_quota") or 0),
                    "unlimited_quota": bool(t.get("unlimited_quota")),
                    "expired_time": int(t.get("expired_time") or -1),
                    "group": _clean(t.get("group") or ""),
                    "models": _clean(t.get("models") or ""),
                }
                for t in raw_tokens
                if str(t.get("id") or "")
            ]
            self._json({"items": out}); return

        self._json({"error": "not_found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 256 * 1024:
            self._json({"error": "payload_too_large"}, HTTPStatus.BAD_REQUEST); return
        raw_body = self.rfile.read(length) if length > 0 else b""

        if parsed.path == "/oauth2/panel-token/status":
            if not self.server.rate_limiter.allow(f"panel-status:{self._client_ip()}", 60, 300):
                self._json({"error": "rate_limit_exceeded"}, HTTPStatus.TOO_MANY_REQUESTS); return
            form = parse_qs(raw_body.decode("utf-8", "replace"))
            access_token = _clean(form.get("access_token", [""])[0])
            if not access_token:
                self._json({"error": "invalid_token"}, HTTPStatus.UNAUTHORIZED); return
            self_res = self._newapi_call("/api/user/self", bearer_token=access_token)
            if not self_res.get("success") or not isinstance(self_res.get("data"), dict):
                self._json({"error": "invalid_token"}, HTTPStatus.UNAUTHORIZED); return
            uid = str(self_res["data"].get("id") or "")
            if not uid:
                self._json({"error": "invalid_token"}, HTTPStatus.UNAUTHORIZED); return
            self._json({
                "bound": self.server.store.has_panel_access_token(self.server.client_id, uid),
            })
            return

        if parsed.path == "/oauth2/authorize":
            if not self.server.rate_limiter.allow(f"auth:{self._client_ip()}", 30, 300):
                self._html("<h1>429 授权请求过于频繁，请稍后再试</h1>", HTTPStatus.TOO_MANY_REQUESTS); return
            form = parse_qs(raw_body.decode("utf-8", "replace"))
            nonce = _clean(form.get("nonce", [""])[0])
            decision = _clean(form.get("decision", ["deny"])[0])
            access_token = _clean(form.get("access_token", [""])[0])
            panel_access_token = _clean(form.get("panel_access_token", [""])[0])
            cookie_nonce = self._read_cookie("xiaoan_oauth_consent")
            clear_cookies = [self._consent_cookie("")]
            if not nonce or not cookie_nonce or not hmac.compare_digest(cookie_nonce, nonce):
                self._html("<h1>403 授权会话校验失败（CSRF Cookie 不匹配），请返回工作台重试</h1>", HTTPStatus.FORBIDDEN, set_cookies=clear_cookies); return

            ctx = self.server.store.consume_consent_nonce(nonce)
            if not ctx:
                self._html("<h1>400 授权会话已过期或无效，请返回工作台重试</h1>", HTTPStatus.BAD_REQUEST, set_cookies=clear_cookies); return

            redirect_uri = ctx["redirect_uri"]
            sep = "&" if "?" in redirect_uri else "?"
            if decision != "approve":
                self._redirect(f"{redirect_uri}{sep}{urlencode({'error': 'access_denied', 'state': ctx['state']})}", set_cookies=clear_cookies)
                return

            cookie_hdr = self.headers.get("Cookie", "")
            if access_token:
                self_res = self._newapi_call("/api/user/self", bearer_token=access_token)
            else:
                self_res = self._newapi_call("/api/user/self", cookie_header=cookie_hdr)

            if not self_res.get("success") or not isinstance(self_res.get("data"), dict):
                self._html("<h1>401 主站登录状态已失效，请返回工作台重新发起授权</h1>", HTTPStatus.UNAUTHORIZED, set_cookies=clear_cookies); return

            user = self_res["data"]
            uid = str(user.get("id") or "")
            expected_uid = str(ctx.get("newapi_user_id") or "")
            if not uid or (expected_uid and uid != expected_uid):
                self._html("<h1>401 主站账号身份不匹配，请重新发起授权</h1>", HTTPStatus.UNAUTHORIZED, set_cookies=clear_cookies); return
            username = _clean(user.get("username") or ctx.get("newapi_username"))

            if panel_access_token:
                panel_tok, panel_err = self._validate_panel_access_token(panel_access_token, uid)
                if not panel_err:
                    self.server.store.save_panel_access_token(ctx["client_id"], uid, panel_tok)
            else:
                stored_panel_token = self.server.store.get_panel_access_token(ctx["client_id"], uid)
                if not stored_panel_token:
                    panel_tok, panel_err = "", "scoped_access_token_required"
                else:
                    panel_tok, panel_err = self._validate_panel_access_token(stored_panel_token, uid)
                    if panel_err:
                        panel_tok, panel_err = "", "saved_panel_access_token_invalid"
                    else:
                        # Re-encrypt any legacy per-OAuth PAT as an account-level binding.
                        self.server.store.save_panel_access_token(ctx["client_id"], uid, panel_tok)
            if panel_err:
                panel_err_desc = {
                    "scoped_access_token_required": "请先在主站创建个人访问令牌，并授予 profile:read、api_key:read、api_key:reveal 后重新授权。",
                    "invalid_scoped_access_token": "个人访问令牌无效，或不属于当前登录的主站账号。",
                    "api_key_read_scope_required": "个人访问令牌缺少 api_key:read 权限；请在主站重新创建并授予所需权限。",
                    "api_key_reveal_scope_required": "个人访问令牌缺少 api_key:reveal 权限；请在主站重新创建并授予查看完整 Key 的权限。",
                    "api_key_scope_probe_unexpected_result": "主站访问令牌权限检查未得到预期结果，请稍后重试。",
                    "saved_panel_access_token_invalid": "已保存的个人访问令牌校验失败。可直接重试，或在下方更换令牌后再次授权。",
                }.get(panel_err, "个人访问令牌校验失败，请检查令牌权限后重试。")
                if panel_err == "saved_panel_access_token_invalid" or ctx.get("replacing_panel_token"):
                    # Repeat consent for the same account, retaining the original PKCE/state.
                    # Never reuse the consumed nonce or embed credentials in the page.
                    retry_ctx = dict(ctx, newapi_user_id=uid, replacing_panel_token=True)
                    fresh_nonce = self.server.store.issue_consent_nonce(ctx["client_id"], uid, retry_ctx)
                    self._html(
                        self._render_authorize_page(
                            scopes=ctx["scopes"].split(), nonce=fresh_nonce,
                            user=None if access_token else user,
                            panel_token_bound=True, panel_token_error=panel_err_desc,
                        ),
                        set_cookies=[self._consent_cookie(fresh_nonce)],
                    )
                    return
                self._redirect(f"{redirect_uri}{sep}{urlencode({'error': panel_err, 'error_description': panel_err_desc, 'state': ctx['state']})}", set_cookies=clear_cookies)
                return
            code = self.server.store.issue_auth_code(
                client_id=ctx["client_id"],
                newapi_user_id=uid,
                newapi_username=username,
                redirect_uri=redirect_uri,
                scopes=ctx["scopes"],
                code_challenge=ctx["code_challenge"],
                code_challenge_method=ctx["code_challenge_method"],
                newapi_token=panel_tok,
            )
            self._redirect(f"{redirect_uri}{sep}{urlencode({'code': code, 'state': ctx['state']})}", set_cookies=clear_cookies)
            return

        if parsed.path == "/oauth2/token":
            if not self.server.rate_limiter.allow(f"token:{self._client_ip()}", 40, 300):
                self._json({"error": "rate_limit_exceeded"}, HTTPStatus.TOO_MANY_REQUESTS); return
            ctype = _clean(self.headers.get("Content-Type")).lower()
            if "application/json" in ctype:
                try:
                    params = json.loads(raw_body.decode("utf-8") or "{}")
                except ValueError:
                    self._json({"error": "invalid_request"}, HTTPStatus.BAD_REQUEST); return
            else:
                parsed_form = parse_qs(raw_body.decode("utf-8", "replace"))
                params = {k: v[0] for k, v in parsed_form.items() if v}

            cid = _clean(params.get("client_id"))
            csec = str(params.get("client_secret") or "")
            if cid != self.server.client_id or not hmac.compare_digest(csec, self.server.client_secret):
                self._json({"error": "invalid_client"}, HTTPStatus.UNAUTHORIZED); return

            grant_type = _clean(params.get("grant_type"))
            try:
                if grant_type == "authorization_code":
                    res = self.server.store.exchange_auth_code(
                        raw_code=_clean(params.get("code")),
                        client_id=cid,
                        redirect_uri=_clean(params.get("redirect_uri")),
                        code_verifier=_clean(params.get("code_verifier")),
                    )
                    self._json(res); return
                if grant_type == "refresh_token":
                    res = self.server.store.refresh_token_pair(
                        raw_refresh=_clean(params.get("refresh_token")),
                        client_id=cid,
                    )
                    self._json(res); return
                self._json({"error": "unsupported_grant_type"}, HTTPStatus.BAD_REQUEST); return
            except ValueError as exc:
                self._json({"error": "invalid_grant", "error_description": str(exc)}, HTTPStatus.BAD_REQUEST); return

        if parsed.path == "/oauth2/tokens/reveal":
            if not self.server.rate_limiter.allow(f"reveal:{self._client_ip()}", 60, 300):
                self._json({"error": "rate_limit_exceeded"}, HTTPStatus.TOO_MANY_REQUESTS); return
            bearer = self._parse_bearer()
            tok = self.server.store.validate_access_token(bearer, "tokens")
            if not tok:
                self._json({"error": "invalid_token"}, HTTPStatus.UNAUTHORIZED); return
            supplied_sec = str(self.headers.get("X-OAuth-Client-Secret") or "")
            if not hmac.compare_digest(supplied_sec, self.server.client_secret):
                self._json({"error": "invalid_client_secret"}, HTTPStatus.FORBIDDEN); return
            try:
                body = json.loads(raw_body.decode("utf-8") or "{}")
            except ValueError:
                self._json({"error": "invalid_json"}, HTTPStatus.BAD_REQUEST); return
            target_id = _clean(body.get("token_id"))
            if not target_id:
                self._json({"error": "token_id is required"}, HTTPStatus.BAD_REQUEST); return

            res = self._newapi_call("/api/token/?p=1&size=100&page_size=100", bearer_token=tok["newapi_token"], newapi_uid=tok["newapi_user_id"])
            if not res.get("success"):
                self._json({"error": "upstream_tokens_unavailable"}, HTTPStatus.BAD_GATEWAY); return
            items = self._extract_newapi_tokens(res.get("data"))
            hit = next((it for it in items if str(it.get("id") or "") == target_id), None)
            if not hit:
                self._json({"error": "token not found"}, HTTPStatus.NOT_FOUND); return

            raw_key = str(hit.get("key") or "").strip()
            if not raw_key or "*" in raw_key or len(raw_key) < 16:
                rev = self._newapi_call(
                    f"/api/token/{quote(target_id, safe='')}/key",
                    method="POST",
                    bearer_token=tok["newapi_token"],
                    newapi_uid=tok["newapi_user_id"],
                )
                rev_data = rev.get("data")
                if isinstance(rev_data, dict):
                    raw_key = str(rev_data.get("key") or "").strip()
                elif isinstance(rev_data, str):
                    raw_key = rev_data.strip()

            full_key = _normalize_raw_sk(raw_key)
            if not full_key or "*" in full_key:
                self._json({"error": "无法从主站获取完整密钥明文"}, HTTPStatus.BAD_GATEWAY); return

            self._json({
                "id": target_id,
                "name": _clean(hit.get("name") or f"Token #{target_id}"),
                "key": full_key,
                "status": int(hit.get("status") or 0),
                "remain_quota": int(hit.get("remain_quota") or 0),
                "unlimited_quota": bool(hit.get("unlimited_quota")),
                "group": _clean(hit.get("group") or ""),
            }); return

        self._json({"error": "not_found"}, HTTPStatus.NOT_FOUND)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default=os.environ.get("OAUTH_BIND_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("OAUTH_PORT", "8780")))
    p.add_argument("--data-dir", default=os.environ.get("OAUTH_DATA_DIR", "/app/data"))
    return p.parse_args()


def main() -> int:
    args = parse_args()
    client_id = _clean(os.environ.get("OAUTH_CLIENT_ID")) or "xiaoan-studio"
    client_secret = _clean(os.environ.get("OAUTH_CLIENT_SECRET"))
    if not client_secret:
        raise SystemExit("ERROR: OAUTH_CLIENT_SECRET must be set")
    internal_url = _clean(os.environ.get("NEWAPI_INTERNAL_URL")) or "http://127.0.0.1:3000"
    public_url = _clean(os.environ.get("NEWAPI_PUBLIC_URL")) or "https://app.22codex.xyz"
    redirects = [
        u.strip()
        for u in str(os.environ.get("OAUTH_ALLOWED_REDIRECT_URIS") or "").split(",")
        if u.strip()
    ]
    store = OAuthIdPStore(Path(args.data_dir))
    server = OAuthIdPServer(
        (args.host, args.port),
        store=store,
        newapi_internal_url=internal_url,
        newapi_public_url=public_url,
        client_id=client_id,
        client_secret=client_secret,
        allowed_redirect_uris=redirects,
    )
    print(f"xiaoan-oauth-idp listening on http://{args.host}:{args.port} -> {internal_url}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
