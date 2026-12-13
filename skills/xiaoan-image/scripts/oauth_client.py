"""Standard OAuth 2.0 + PKCE (S256) client for main-site New API authorization, quota, and token sync."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import ssl
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


def _clean(value: object) -> str:
    return str(value or "").strip()


def generate_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge)."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def validate_oauth_url(raw_url: object, *, label: str = "OAuth URL") -> str:
    text = _clean(raw_url).rstrip("/")
    if not text:
        return ""
    parsed = urlparse(text)
    host = (parsed.hostname or "").strip("[]").lower()
    if parsed.scheme == "https" and host:
        return text
    if parsed.scheme == "http" and host in {"127.0.0.1", "localhost", "::1"}:
        return text
    raise ValueError(f"{label} 须为 https:// 地址（仅本机调试允许 http://127.0.0.1 或 localhost）")


def derive_oauth_endpoints(cfg: dict[str, Any]) -> dict[str, str]:
    base = validate_oauth_url(cfg.get("oauth_base_url") or "https://app.22codex.xyz/oauth2", label="OAuth 基础地址")
    auth_url = validate_oauth_url(cfg.get("oauth_authorize_url"), label="Authorize 地址") or (f"{base}/authorize" if base else "")
    token_url = validate_oauth_url(cfg.get("oauth_token_url"), label="Token 地址") or (f"{base}/token" if base else "")
    userinfo_url = validate_oauth_url(cfg.get("oauth_userinfo_url"), label="UserInfo 地址") or (f"{base}/userinfo" if base else "")
    quota_url = validate_oauth_url(cfg.get("oauth_quota_url"), label="额度查询地址") or (f"{base}/quota" if base else "")
    tokens_url = validate_oauth_url(cfg.get("oauth_tokens_url"), label="密钥列表地址") or (f"{base}/tokens" if base else "")
    reveal_url = validate_oauth_url(cfg.get("oauth_token_reveal_url"), label="密钥同步地址") or (f"{base}/tokens/reveal" if base else "")
    return {
        "base_url": base,
        "authorize_url": auth_url,
        "token_url": token_url,
        "userinfo_url": userinfo_url,
        "quota_url": quota_url,
        "tokens_url": tokens_url,
        "token_reveal_url": reveal_url,
    }


def build_authorize_url(
    *,
    authorize_url: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    scopes: str,
) -> str:
    sep = "&" if "?" in authorize_url else "?"
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": scopes or "profile quota tokens",
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{authorize_url}{sep}{query}"


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    form_data: dict[str, str] | None = None,
    json_data: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    req_headers = {
        "Accept": "application/json",
        "User-Agent": "XiaoAn-Studio/1.0.0 (+https://image.22codex.xyz)",
        **(headers or {}),
    }
    body: bytes | None = None
    if form_data is not None:
        body = urlencode(form_data).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif json_data is not None:
        body = json.dumps(json_data).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = Request(url, data=body, method=method, headers=req_headers)
    ctx = ssl.create_default_context() if url.startswith("https://") else None
    try:
        with urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {}
    except HTTPError as err:
        try:
            raw = err.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw)
                msg = _clean(parsed.get("error_description") or parsed.get("error") or parsed.get("message"))
            except ValueError:
                msg = raw[:200]
            raise OAuthRemoteError(msg or f"HTTP {err.code}", status=err.code) from err
        finally:
            err.close()
    except URLError as exc:
        raise OAuthRemoteError(f"无法连接主站 OAuth 服务：{exc.reason}", status=502) from exc


class OAuthRemoteError(ValueError):
    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


def exchange_code_for_token(
    *,
    token_url: str,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    code_verifier: str,
) -> dict[str, Any]:
    res = _http_json(
        token_url,
        method="POST",
        form_data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        },
    )
    if not _clean(res.get("access_token")):
        raise OAuthRemoteError("主站 OAuth 未返回有效的 access_token", status=502)
    return res


def refresh_oauth_token(
    *,
    token_url: str,
    client_id: str,
    client_secret: str,
    refresh_token: str,
) -> dict[str, Any]:
    res = _http_json(
        token_url,
        method="POST",
        form_data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        },
    )
    if not _clean(res.get("access_token")):
        raise OAuthRemoteError("刷新主站 OAuth 令牌失败", status=401)
    return res


def fetch_oauth_userinfo(userinfo_url: str, access_token: str) -> dict[str, Any]:
    res = _http_json(userinfo_url, headers={"Authorization": f"Bearer {access_token}"})
    sub = _clean(res.get("sub") or res.get("id"))
    if not sub:
        raise OAuthRemoteError("主站 OAuth 用户信息缺少 sub 标识", status=502)
    return {
        "sub": sub,
        "username": _clean(res.get("username") or res.get("preferred_username") or f"user_{sub}"),
        "display_name": _clean(res.get("display_name") or res.get("name")),
        "email": _clean(res.get("email")),
        "group": _clean(res.get("group") or "default"),
        "quota": int(res.get("quota") or 0),
        "used_quota": int(res.get("used_quota") or 0),
        "request_count": int(res.get("request_count") or 0),
    }


def fetch_oauth_quota(quota_url: str, access_token: str) -> dict[str, Any]:
    return _http_json(quota_url, headers={"Authorization": f"Bearer {access_token}"})


def fetch_oauth_tokens(tokens_url: str, access_token: str) -> list[dict[str, Any]]:
    res = _http_json(tokens_url, headers={"Authorization": f"Bearer {access_token}"})
    items = res.get("items") or res.get("data") or []
    return [x for x in items if isinstance(x, dict)]


def reveal_oauth_token(
    reveal_url: str,
    access_token: str,
    *,
    client_secret: str,
    token_id: str,
) -> dict[str, Any]:
    return _http_json(
        reveal_url,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "X-OAuth-Client-Secret": client_secret,
        },
        json_data={"token_id": str(token_id)},
    )
