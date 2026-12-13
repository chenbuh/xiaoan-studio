"""Shared secure connection storage and group keyring routing for CLI and Xiaoan Studio."""

from __future__ import annotations

import base64
import hashlib
import json
import os

# Xiaoan-branded configuration takes precedence; retain legacy KLONG_* as compatible aliases.
for _legacy_name in (
    "API_KEY", "KEY_NAME", "MODELS", "BASE_URL", "DEFAULT_MODEL", "OUTPUT_DIR", "STUDIO_HOME",
    "PRESET_RPM", "PRESET_CONCURRENCY", "PUBLIC_BASE_URL", "PUBLIC_REF_TTL", "PUBLIC_REF_MAX_BYTES",
    "M2A_PROTOCOL", "CODEX_BIN", "CLAUDE_BIN", "AGY_BIN", "STUDIO_IMAGE",
):
    _new_name = "XIAOAN_" + _legacy_name
    _old_name = "KLONG_" + _legacy_name
    if os.environ.get(_new_name) and not os.environ.get(_old_name):
        os.environ[_old_name] = os.environ[_new_name]
for _idx in range(1, 21):
    for _suffix in ("KEY", "NAME", "URL", "MODELS"):
        _new_name = f"XIAOAN_PRESET_{_idx}_{_suffix}"
        _old_name = f"KLONG_PRESET_{_idx}_{_suffix}"
        if os.environ.get(_new_name) and not os.environ.get(_old_name):
            os.environ[_old_name] = os.environ[_new_name]
import re
import secrets
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse


SKILL_DIR = Path(__file__).resolve().parent.parent
DOTENV_KEYS = {
    "KLONG_API_KEY",
    "KLONG_KEY_NAME",
    "KLONG_MODELS",
    "KLONG_BASE_URL",
    "KLONG_DEFAULT_MODEL",
    "KLONG_OUTPUT_DIR",
    "KLONG_STUDIO_HOME",
    "KLONG_PRESET_RPM",
    "KLONG_PRESET_CONCURRENCY",
}
for _preset_idx in range(1, 21):
    for _preset_suffix in ("NAME", "KEY", "URL", "MODELS", "CONCURRENCY"):
        DOTENV_KEYS.add(f"KLONG_PRESET_{_preset_idx}_{_preset_suffix}")


def _dotenv_value(raw: str) -> str:
    value = raw.strip()
    quote = ""
    escaped = False
    for index, character in enumerate(value):
        if quote:
            if quote == '"' and character == "\\" and not escaped:
                escaped = True
                continue
            if character == quote and not escaped:
                quote = ""
            escaped = False
            continue
        if character in {"'", '"'}:
            quote = character
        elif character == "#" and (index == 0 or value[index - 1].isspace()):
            value = value[:index].rstrip()
            break
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        if value[0] == "'":
            return value[1:-1]
        try:
            decoded = json.loads(value)
            return decoded if isinstance(decoded, str) else value[1:-1]
        except ValueError:
            return value[1:-1]
    return value


def load_dotenv(
    paths: list[Path] | None = None,
    environ: dict[str, str] | None = None,
) -> list[Path]:
    """Load supported KLONG_* values without overriding the process environment."""
    environment = os.environ if environ is None else environ
    if paths is None:
        candidates = [Path.cwd() / ".env", SKILL_DIR / ".env"]
        repository_root = SKILL_DIR.parents[1] if len(SKILL_DIR.parents) >= 2 else SKILL_DIR
        if (repository_root / ".env.example").is_file():
            candidates.append(repository_root / ".env")
    else:
        candidates = paths
    loaded: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        path = candidate.expanduser().resolve()
        if path in seen:
            continue
        seen.add(path)
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        loaded.append(path)
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            if "=" not in line:
                continue
            key, raw_value = line.split("=", 1)
            key = key.strip()
            if key in DOTENV_KEYS and key not in environment:
                environment[key] = _dotenv_value(raw_value)
    return loaded


load_dotenv()

from seedream import DEFAULT_MODEL

DEFAULT_BASE_URL = "https://app.22codex.xyz"
LEGACY_BASE_URL = "https://api.xiaoan.lat"
ADDRESS_FIELDS = {"baseurl", "url", "apiurl", "apibase", "apibaseurl", "endpoint", "apiendpoint", "endpointurl",
                  "baseaddress", "apiaddress", "address", "apihost", "host", "serverurl", "gatewayurl",
                  "interfaceaddress", "displayurl", "proxybaseurl", "proxyurl", "upstreamurl"}
ENVIRONMENT_CONNECTION_ID = "environment"
CACHE_DIR = Path(os.environ.get("KLONG_STUDIO_HOME", Path.home() / ".xiaoan-image")).expanduser()
SETTINGS_PATH = CACHE_DIR / "settings.json"
POSIX_MASTER_KEY_PATH = CACHE_DIR / ".master.key"


def resolve_output_directory(
    settings_path: Path = SETTINGS_PATH,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    explicit: str | Path | None = None,
) -> dict[str, object]:
    """Resolve command, environment, saved, and default output locations in priority order."""
    environment = os.environ if environ is None else environ
    working_directory = (cwd or Path.cwd()).expanduser().resolve()
    default_path = (working_directory / "outputs" / "prompt-studio").resolve()

    raw_path: object
    if str(explicit or "").strip():
        raw_path, source, locked = explicit, "command", True
    elif str(environment.get("KLONG_OUTPUT_DIR", "")).strip():
        raw_path, source, locked = environment["KLONG_OUTPUT_DIR"], "environment", True
    else:
        data = _load_settings(settings_path)
        saved = str(data.get("output_dir", "")).strip()
        if saved:
            raw_path, source, locked = saved, "saved", False
        else:
            raw_path, source, locked = default_path, "default", False

    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute():
        path = working_directory / path
    return {
        "path": path.resolve(),
        "default_path": default_path,
        "source": source,
        "locked": locked,
    }


def clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def validate_api_key(value: str) -> str:
    """Check a bearer credential before storage or use in an HTTP header."""
    if re.search(r"[^\x21-\x7e]", value):
        raise ValueError("API Key 格式有误，请从接口平台重新复制完整密钥，粘贴到设置的 API Key 栏（仅密钥，不含备注或空格）。")
    return value


def validate_base_url(value: object) -> str:
    url = clean(value or DEFAULT_BASE_URL).rstrip("/")
    parsed = urlparse(url)
    is_local_http = parsed.scheme == "http" and (parsed.hostname or "").lower() in {
        "127.0.0.1",
        "localhost",
        "::1",
    }
    if not parsed.hostname or (parsed.scheme != "https" and not is_local_http):
        raise ValueError("API 地址必须使用 HTTPS；本机 localhost 可使用 HTTP")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("API 地址不能包含账号、查询参数或片段")
    if parsed.path.rstrip("/").lower().endswith("/v1"):
        url = url[:-3].rstrip("/")
    return url


def protect_windows_secret(value: str) -> str:
    if os.name != "nt":
        raise OSError("Windows DPAPI is unavailable on this platform")
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    raw = value.encode("utf-8")
    buffer = ctypes.create_string_buffer(raw)
    input_blob = DataBlob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output_blob = DataBlob()
    crypt32 = ctypes.windll.crypt32
    if not crypt32.CryptProtectData(
        ctypes.byref(input_blob),
        "小安工作台",
        None,
        None,
        None,
        0x1,
        ctypes.byref(output_blob),
    ):
        raise ctypes.WinError()
    try:
        encrypted = ctypes.string_at(output_blob.data, output_blob.size)
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.data)
    return base64.b64encode(encrypted).decode("ascii")


def unprotect_windows_secret(value: str) -> str:
    if os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    raw = base64.b64decode(value, validate=True)
    buffer = ctypes.create_string_buffer(raw)
    input_blob = DataBlob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output_blob = DataBlob()
    crypt32 = ctypes.windll.crypt32
    if not crypt32.CryptUnprotectData(
        ctypes.byref(input_blob),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(output_blob),
    ):
        raise ctypes.WinError()
    try:
        decrypted = ctypes.string_at(output_blob.data, output_blob.size)
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.data)
    return decrypted.decode("utf-8")


def _posix_master_key(master_path: Path = POSIX_MASTER_KEY_PATH) -> bytes:
    master_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        raw = base64.b64decode(master_path.read_text(encoding="ascii").strip(), validate=True)
        if len(raw) == 32:
            return raw
    except (OSError, ValueError):
        pass
    key = secrets.token_bytes(32)
    temp = master_path.with_name(f".{master_path.name}.{secrets.token_hex(4)}.tmp")
    temp.write_text(base64.b64encode(key).decode("ascii"), encoding="ascii")
    try:
        os.chmod(temp, 0o600)
        temp.replace(master_path)
    finally:
        temp.unlink(missing_ok=True)
    return key


def _stream_xor(data: bytes, master_key: bytes, nonce: bytes) -> bytes:
    out = bytearray(len(data))
    counter = 0
    offset = 0
    while offset < len(data):
        block = hashlib.sha256(master_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk = data[offset:offset + len(block)]
        for idx, b in enumerate(chunk):
            out[offset + idx] = b ^ block[idx]
        offset += len(chunk)
        counter += 1
    return bytes(out)


def protect_local_secret(value: str, master_path: Path = POSIX_MASTER_KEY_PATH) -> tuple[str, str]:
    """Persistently protect an API key on Windows (DPAPI) or macOS/Linux (0600 local keybox)."""
    if os.name == "nt":
        return "dpapi", protect_windows_secret(value)
    master = _posix_master_key(master_path)
    nonce = secrets.token_bytes(16)
    plaintext = value.encode("utf-8")
    cipher = _stream_xor(plaintext, master, nonce)
    mac = hashlib.sha256(master + b"mac" + nonce + cipher).digest()[:16]
    envelope = base64.b64encode(nonce + mac + cipher).decode("ascii")
    return "keybox", envelope


def unprotect_local_secret(connection: Mapping[str, Any], master_path: Path = POSIX_MASTER_KEY_PATH) -> str:
    """Recover a persisted API key from connection metadata."""
    if connection.get("key_storage") == "browser":
        return ""
    if os.name == "nt" and connection.get("api_key_dpapi"):
        return unprotect_windows_secret(clean(connection.get("api_key_dpapi"))).strip()
    envelope = clean(connection.get("api_key_keybox"))
    if not envelope:
        return ""
    raw = base64.b64decode(envelope, validate=True)
    if len(raw) <= 32:
        raise ValueError("corrupted local secret envelope")
    nonce, mac, cipher = raw[:16], raw[16:32], raw[32:]
    master = _posix_master_key(master_path)
    expected_mac = hashlib.sha256(master + b"mac" + nonce + cipher).digest()[:16]
    if not secrets.compare_digest(mac, expected_mac):
        raise ValueError("local secret authentication failed")
    return _stream_xor(cipher, master, nonce).decode("utf-8").strip()


def persistent_storage_supported() -> bool:
    return True


def _load_settings(settings_path: Path) -> dict:
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def saved_base_url(connection: Mapping[str, Any]) -> str:
    # Credentials from a legacy record with an implicit host belong to the old service.
    if connection.get("base_url"):
        return validate_base_url(connection["base_url"])
    if connection.get("api_key_dpapi") or connection.get("api_key_keybox"):
        return LEGACY_BASE_URL
    return DEFAULT_BASE_URL


def address_keys(record):
    return [key for key in record if re.sub(r"[-_\s]", "", key).lower() in ADDRESS_FIELDS]


def require_connection_address(payload, allowed_url):
    for key in address_keys(payload):
        value = payload[key]
        if not isinstance(value, str) or not value.strip() or validate_base_url(value) != allowed_url:
            raise ValueError("连接的接口地址由工作台配置，无法更改")


def needs_personal_key(record):
    try:
        require_connection_address(record, DEFAULT_BASE_URL)
        if not address_keys(record):
            return saved_base_url(record) != DEFAULT_BASE_URL
        return False
    except (TypeError, ValueError):
        return True


def _stored_connections(data: dict) -> list[dict]:
    raw_connections = data.get("connections")
    if isinstance(raw_connections, list):
        return [item for item in raw_connections if isinstance(item, dict)]
    legacy_fields = {"default_model", "api_key_dpapi", "api_key_keybox"}
    if not legacy_fields.intersection(data) and not address_keys(data):
        return []
    return [{
        "id": "default",
        "name": "默认连接",
        "base_url": LEGACY_BASE_URL if needs_personal_key(data) else DEFAULT_BASE_URL,
        "default_model": data.get("default_model") or DEFAULT_MODEL,
        "api_key_dpapi": data.get("api_key_dpapi", ""),
        "api_key_keybox": data.get("api_key_keybox", ""),
    }]


def preset_environment_connections(environ: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Parse numbered KLONG_PRESET_1..20_* environment variables."""
    environment = os.environ if environ is None else environ
    global_url = clean(environment.get("KLONG_BASE_URL") or DEFAULT_BASE_URL)
    items: list[dict[str, Any]] = []
    for idx in range(1, 21):
        key = str(environment.get(f"KLONG_PRESET_{idx}_KEY", "")).strip()
        if not key:
            continue
        name = clean(environment.get(f"KLONG_PRESET_{idx}_NAME")) or f"官方福利 {idx}"
        raw_url = clean(environment.get(f"KLONG_PRESET_{idx}_URL")) or global_url
        try:
            base_url = validate_base_url(raw_url)
        except ValueError:
            continue
        raw_models = str(environment.get(f"KLONG_PRESET_{idx}_MODELS", "")).strip()
        patterns = [m.strip() for m in re.split(r"[,，;]+", raw_models) if m.strip()]
        items.append({
            "id": f"preset-{idx}",
            "name": name[:60],
            "api_key": key,
            "base_url": base_url,
            "allowed_models": patterns,
        })
    return items


def matches_allowed_models(model_id: str, patterns: list[str]) -> bool:
    if not patterns:
        return True
    target = model_id.strip()
    if not target:
        return False
    for pat in patterns:
        regex = "^" + re.escape(pat.strip()).replace(r"\*", ".*") + "$"
        if re.match(regex, target, flags=re.IGNORECASE):
            return True
    return False


def environment_connection_available(environ: Mapping[str, str] | None = None) -> bool:
    environment = os.environ if environ is None else environ
    return bool(
        str(environment.get("KLONG_API_KEY", "")).strip()
        or str(environment.get("KLONG_BASE_URL", "")).strip()
    )


def active_connection_id(
    data: dict,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Return the connection selected by both Xiaoan Studio and direct CLI calls."""
    environment = os.environ if environ is None else environ
    connections = _stored_connections(data)
    selected_id = clean(data.get("active_connection_id"))
    if selected_id == ENVIRONMENT_CONNECTION_ID and environment_connection_available(environment):
        return selected_id
    if selected_id and any(clean(item.get("id")) == selected_id for item in connections):
        return selected_id
    if environment_connection_available(environment):
        return ENVIRONMENT_CONNECTION_ID
    return clean(connections[0].get("id")) if connections else ""


def _connection_has_model(connection: Mapping[str, Any], model: str) -> bool:
    target = model.strip().lower()
    if not target:
        return False
    for field in ("all_models", "models", "video_models", "chat_models"):
        items = connection.get(field)
        if isinstance(items, list) and any(clean(item).lower() == target for item in items):
            return True
    return False


def resolve_cli_connection(
    settings_path: Path = SETTINGS_PATH,
    environ: Mapping[str, str] | None = None,
    process_connection_id: object = "",
    process_connection_name: object = "",
    target_model: object = "",
) -> dict[str, Any]:
    """Resolve the active connection or auto-match across the saved Klong group keyring."""
    environment = os.environ if environ is None else environ
    snapshot_id = clean(process_connection_id)
    if snapshot_id:
        process_key = str(environment.get("KLONG_API_KEY", "")).strip()
        if not process_key:
            raise ValueError("网页任务连接快照缺少 API Key")
        return {
            "id": snapshot_id[:80],
            "name": clean(process_connection_name)[:60] or "任务连接",
            "api_key": validate_api_key(process_key),
            "base_url": validate_base_url(environment.get("KLONG_BASE_URL") or DEFAULT_BASE_URL),
            "default_model": clean(environment.get("KLONG_DEFAULT_MODEL") or DEFAULT_MODEL)[:120],
            "m2a_protocol": os.environ.get("KLONG_M2A_PROTOCOL", "") == "1",
            "source": "process_snapshot",
        }

    data = _load_settings(settings_path)
    connections = _stored_connections(data)
    selected_id = active_connection_id(data, environment)
    model_name = clean(target_model)
    auto_route = data.get("auto_route_groups", True) is not False

    if selected_id == ENVIRONMENT_CONNECTION_ID:
        environment_key = str(environment.get("KLONG_API_KEY", "")).strip()
        if not environment_key:
            raise ValueError("环境变量连接缺少 KLONG_API_KEY")
        env_models = data.get("environment_all_models") or data.get("environment_models") or []
        if not (auto_route and model_name and env_models and not any(clean(m).lower() == model_name.lower() for m in env_models)):
            return {
                "id": ENVIRONMENT_CONNECTION_ID,
                "name": "环境变量",
                "api_key": validate_api_key(environment_key),
                "base_url": validate_base_url(environment.get("KLONG_BASE_URL") or DEFAULT_BASE_URL),
                "default_model": clean(environment.get("KLONG_DEFAULT_MODEL") or DEFAULT_MODEL)[:120],
                "m2a_protocol": False,
                "source": "environment",
            }

    active = next((item for item in connections if clean(item.get("id")) == selected_id), None)

    # Auto-route across saved group keyring if active connection lacks target_model
    if auto_route and model_name:
        active_synced = bool(active and (active.get("all_models") or active.get("models")))
        if not active or (active_synced and not _connection_has_model(active, model_name)):
            for candidate in connections:
                if _connection_has_model(candidate, model_name) and not needs_personal_key(candidate):
                    try:
                        if unprotect_local_secret(candidate):
                            active = candidate
                            break
                    except (OSError, ValueError):
                        continue

    if not active:
        if environment_connection_available(environment) and str(environment.get("KLONG_API_KEY", "")).strip():
            return {
                "id": ENVIRONMENT_CONNECTION_ID,
                "name": "环境变量",
                "api_key": validate_api_key(str(environment.get("KLONG_API_KEY", "")).strip()),
                "base_url": validate_base_url(environment.get("KLONG_BASE_URL") or DEFAULT_BASE_URL),
                "default_model": clean(environment.get("KLONG_DEFAULT_MODEL") or DEFAULT_MODEL)[:120],
                "m2a_protocol": False,
                "source": "environment",
            }
        raise ValueError("未找到 API Key，请先在小安工作台中添加连接")

    if needs_personal_key(active):
        raise ValueError("该个人连接的旧密钥绑定了其他接口，请重新填写小安 API Key")
    try:
        api_key = unprotect_local_secret(active)
    except (OSError, ValueError) as exc:
        raise ValueError("无法解密当前连接的 API Key，请在工作台中重新保存") from exc
    if not api_key:
        raise ValueError("当前连接没有已保存的 API Key，请在工作台中配置或设置 KLONG_API_KEY")

    return {
        "id": clean(active.get("id")) or "default",
        "name": clean(active.get("name")) or "默认连接",
        "api_key": validate_api_key(api_key),
        "base_url": DEFAULT_BASE_URL,
        "default_model": clean(active.get("default_model") or DEFAULT_MODEL)[:120],
        "m2a_protocol": bool(active.get("m2a_protocol")),
        "source": "secure_storage",
    }
