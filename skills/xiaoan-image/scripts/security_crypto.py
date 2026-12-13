"""GPU-resistant password hashing (Argon2id/scrypt), AES-256-GCM secret vault, CSRF, captcha, and rate limiting.

Strictly avoids weak hashes such as MD5 or SHA-1.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

try:
    from argon2 import PasswordHasher as _Argon2Hasher
    from argon2.exceptions import VerifyMismatchError as _Argon2Mismatch, InvalidHashError as _Argon2Invalid
    _HAS_ARGON2 = True
except ImportError:
    _Argon2Hasher = None
    _Argon2Mismatch = ValueError
    _Argon2Invalid = ValueError
    _HAS_ARGON2 = False

try:
    from cryptography.hazmat.primitives import hashes as _crypto_hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF as _HKDF
    _HAS_CRYPTOGRAPHY = True
except ImportError as exc:  # pragma: no cover - required dependency in runtime and Docker
    raise RuntimeError("cryptography library is required for AES-256-GCM secret encryption") from exc


ARGON2_MEMORY_KIB = 65536  # 64 MiB memory-hard cost against GPU/ASIC cracking
ARGON2_TIME_COST = 3
ARGON2_PARALLELISM = 2
ARGON2_HASH_LEN = 32
ARGON2_SALT_LEN = 16

SCRYPT_N = 32768
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 64 * 1024 * 1024
SCRYPT_DKLEN = 32


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(text: str) -> bytes:
    padded = text + ("=" * ((4 - len(text) % 4) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _decode_key_material(raw_value: str) -> bytes | None:
    val = str(raw_value or "").strip()
    if not val:
        return None
    if len(val) == 64 and all(c in "0123456789abcdefABCDEF" for c in val):
        return bytes.fromhex(val)
    try:
        decoded = _b64u_decode(val)
        if len(decoded) >= 32:
            return hashlib.sha256(decoded).digest() if len(decoded) != 32 else decoded
    except Exception:
        pass
    return hashlib.sha256(val.encode("utf-8")).digest()


def _load_or_create_key_file(path: Path) -> bytes:
    path = path.expanduser().resolve()
    if path.is_file():
        existing = _decode_key_material(path.read_text(encoding="utf-8"))
        if existing and len(existing) == 32:
            return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = secrets.token_bytes(32)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(_b64u_encode(fresh), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
        tmp.replace(path)
        os.chmod(path, 0o600)
    except OSError:
        pass
    finally:
        tmp.unlink(missing_ok=True)
    return fresh


class KeyMaterial:
    """Server-side cryptographic vault and GPU-resistant password hasher."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        env_master = _decode_key_material(os.environ.get("XIAOAN_MASTER_KEY", ""))
        self.master_key = env_master or _load_or_create_key_file(self.data_dir / ".master.key")
        env_pepper = _decode_key_material(os.environ.get("XIAOAN_PEPPER", ""))
        self.pepper = env_pepper or _load_or_create_key_file(self.data_dir / ".pepper.key")
        self._argon2 = (
            _Argon2Hasher(
                time_cost=ARGON2_TIME_COST,
                memory_cost=ARGON2_MEMORY_KIB,
                parallelism=ARGON2_PARALLELISM,
                hash_len=ARGON2_HASH_LEN,
                salt_len=ARGON2_SALT_LEN,
            )
            if _HAS_ARGON2
            else None
        )

    def _pepper_bind(self, password: str) -> bytes:
        # Domain-separated HMAC-SHA256 binding with server-only pepper before memory-hard KDF.
        return hmac.new(self.pepper, f"xiaoan-pw-v1:{password}".encode("utf-8"), hashlib.sha256).digest()

    def hash_password(self, password: str, *, force_scrypt: bool = False) -> str:
        if not isinstance(password, str) or len(password) < 6 or len(password) > 256:
            raise ValueError("密码长度须在 6 到 256 个字符之间")
        peppered = self._pepper_bind(password)
        if self._argon2 is not None and not force_scrypt:
            return self._argon2.hash(peppered)
        salt = secrets.token_bytes(16)
        derived = hashlib.scrypt(
            peppered,
            salt=salt,
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            maxmem=SCRYPT_MAXMEM,
            dklen=SCRYPT_DKLEN,
        )
        return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64u_encode(salt)}${_b64u_encode(derived)}"

    def verify_password(self, password: str, stored_hash: str) -> bool:
        if not isinstance(password, str) or not isinstance(stored_hash, str) or not stored_hash:
            return False
        peppered = self._pepper_bind(password)
        if stored_hash.startswith("$argon2id$") and self._argon2 is not None:
            try:
                return bool(self._argon2.verify(stored_hash, peppered))
            except (_Argon2Mismatch, _Argon2Invalid, ValueError):
                return False
        if stored_hash.startswith("scrypt$"):
            parts = stored_hash.split("$")
            if len(parts) != 6:
                return False
            try:
                n = int(parts[1])
                r = int(parts[2])
                p = int(parts[3])
                salt = _b64u_decode(parts[4])
                expected = _b64u_decode(parts[5])
                if n < 16384 or r < 1 or p < 1 or len(salt) < 16 or len(expected) != SCRYPT_DKLEN:
                    return False
                actual = hashlib.scrypt(
                    peppered,
                    salt=salt,
                    n=n,
                    r=r,
                    p=p,
                    maxmem=max(SCRYPT_MAXMEM, 128 * n * r * 2),
                    dklen=len(expected),
                )
                return hmac.compare_digest(actual, expected)
            except Exception:
                return False
        return False

    def _derive_aes_key(self, salt: bytes, aad: str) -> bytes:
        hkdf = _HKDF(
            algorithm=_crypto_hashes.SHA256(),
            length=32,
            salt=salt,
            info=f"xiaoan-aes256gcm-v1:{aad}".encode("utf-8"),
        )
        return hkdf.derive(self.master_key)

    def encrypt_secret(self, plaintext: str, aad: str) -> str:
        if not isinstance(plaintext, str) or not plaintext:
            return ""
        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(12)
        dek = self._derive_aes_key(salt, aad)
        ciphertext = _AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
        return "v1:" + _b64u_encode(salt + nonce + ciphertext)

    def decrypt_secret(self, envelope: str, aad: str) -> str:
        if not isinstance(envelope, str) or not envelope.startswith("v1:"):
            raise ValueError("密文格式无效或版本不支持")
        raw = _b64u_decode(envelope[3:])
        if len(raw) < 16 + 12 + 16:
            raise ValueError("密文长度无效")
        salt = raw[:16]
        nonce = raw[16:28]
        ciphertext = raw[28:]
        dek = self._derive_aes_key(salt, aad)
        try:
            plain = _AESGCM(dek).decrypt(nonce, ciphertext, aad.encode("utf-8"))
        except Exception as exc:
            raise ValueError("密钥解密校验失败") from exc
        return plain.decode("utf-8")

    @staticmethod
    def generate_token(nbytes: int = 32) -> str:
        return secrets.token_urlsafe(nbytes)

    def hash_token(self, token: str) -> str:
        return hmac.new(self.master_key, f"xiaoan-tok-v1:{token}".encode("utf-8"), hashlib.sha256).hexdigest()

    @staticmethod
    def mask_api_key(api_key: str) -> str:
        text = str(api_key or "").strip()
        if not text:
            return ""
        if len(text) <= 8:
            return f"{text[:2]}****{text[-2:]}" if len(text) >= 4 else "****"
        return f"{text[:4]}****{text[-4:]}"


class CaptchaStore:
    """Self-contained SVG arithmetic captcha with single-use HMAC-SHA256 verification."""

    TTL_SECONDS = 300
    MAX_ENTRIES = 2000

    def __init__(self, crypto: KeyMaterial) -> None:
        self._crypto = crypto
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[str, float]] = {}

    def _purge(self, now: float) -> None:
        expired = [cid for cid, (_, exp) in self._entries.items() if exp <= now]
        for cid in expired:
            self._entries.pop(cid, None)
        while len(self._entries) >= self.MAX_ENTRIES:
            oldest = next(iter(self._entries))
            self._entries.pop(oldest, None)

    def issue(self) -> dict[str, Any]:
        now = time.monotonic()
        a = secrets.randbelow(18) + 2
        b = secrets.randbelow(9) + 1
        op = "+" if secrets.randbelow(2) == 0 else "-"
        if op == "-" and a < b:
            a, b = b, a
        answer = str(a + b if op == "+" else a - b)
        expr = f"{a} {op} {b} = ?"
        captcha_id = secrets.token_urlsafe(16)
        answer_hash = self._crypto.hash_token(f"cap:{captcha_id}:{answer}")
        with self._lock:
            self._purge(now)
            self._entries[captcha_id] = (answer_hash, now + self.TTL_SECONDS)

        svg = self._render_svg(expr)
        return {
            "captcha_id": captcha_id,
            "svg_data_url": "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii"),
            "expires_in": self.TTL_SECONDS,
        }

    def verify(self, captcha_id: str, answer: object) -> bool:
        cid = str(captcha_id or "").strip()
        ans = str(answer or "").strip()
        if not cid or not ans:
            return False
        now = time.monotonic()
        with self._lock:
            record = self._entries.pop(cid, None)
        if not record:
            return False
        expected_hash, expires_at = record
        if expires_at <= now:
            return False
        actual_hash = self._crypto.hash_token(f"cap:{cid}:{ans}")
        return hmac.compare_digest(expected_hash, actual_hash)

    @staticmethod
    def _render_svg(expr: str) -> str:
        lines = []
        for _ in range(4):
            x1 = secrets.randbelow(136) + 2
            y1 = secrets.randbelow(40) + 2
            x2 = secrets.randbelow(136) + 2
            y2 = secrets.randbelow(40) + 2
            lines.append(
                f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#4f6ef7" stroke-opacity="0.32" stroke-width="1.3"/>'
            )
        dots = []
        for _ in range(14):
            cx = secrets.randbelow(136) + 2
            cy = secrets.randbelow(40) + 2
            dots.append(f'<circle cx="{cx}" cy="{cy}" r="1.2" fill="#94a3b8" fill-opacity="0.45"/>')
        chars = []
        x = 12
        for ch in expr:
            if ch == " ":
                x += 7
                continue
            rot = secrets.randbelow(19) - 9
            y = 28 + (secrets.randbelow(5) - 2)
            chars.append(
                f'<text x="{x}" y="{y}" transform="rotate({rot} {x} {y})" font-family="monospace" font-size="18" font-weight="700" fill="#e2e8f0">{html.escape(ch)}</text>'
            )
            x += 13
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="144" height="44" viewBox="0 0 144 44">'
            '<rect width="144" height="44" rx="8" fill="#131926"/>'
            + "".join(lines)
            + "".join(dots)
            + "".join(chars)
            + "</svg>"
        )


class RateLimiter:
    """Thread-safe sliding-window rate limiter and failed-attempt lockout guard."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._windows: dict[str, list[float]] = {}
        self._failures: dict[str, tuple[int, float]] = {}

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = [ts for ts in self._windows.get(key, []) if ts > cutoff]
            if len(bucket) >= limit:
                self._windows[key] = bucket
                return False
            bucket.append(now)
            self._windows[key] = bucket
            if len(self._windows) > 10_000:
                stale = [k for k, vals in self._windows.items() if not vals or vals[-1] <= cutoff]
                for k in stale[:2000]:
                    self._windows.pop(k, None)
            return True

    def failure_state(self, key: str) -> tuple[int, float]:
        now = time.monotonic()
        with self._lock:
            count, lock_until = self._failures.get(key, (0, 0.0))
            if lock_until and lock_until <= now:
                # Lockout elapsed; keep decayed count so next failure escalates cleanly.
                return count, 0.0
            return count, max(0.0, lock_until - now)

    def record_failure(self, key: str, *, max_free_attempts: int = 5) -> tuple[int, int]:
        now = time.monotonic()
        with self._lock:
            count, _ = self._failures.get(key, (0, 0.0))
            count += 1
            lock_secs = 0
            if count >= max_free_attempts:
                power = min(5, count - max_free_attempts)
                lock_secs = min(900, 30 * (2 ** power))
            self._failures[key] = (count, now + lock_secs if lock_secs else 0.0)
            return count, lock_secs

    def clear_failures(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def verify_request_timestamp(raw_header: str | None, *, window_seconds: int = 300) -> bool:
    """Validate optional X-Request-Timestamp (epoch ms or s) against replay window."""
    if raw_header is None or not str(raw_header).strip():
        return True
    try:
        val = float(str(raw_header).strip())
    except ValueError:
        return False
    if val > 1e12:
        val /= 1000.0
    return abs(time.time() - val) <= window_seconds
