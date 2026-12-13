"""Prompt cover compression, dual-variant WebP encoding, and content-hash helper."""
from __future__ import annotations

import hashlib
import io
from typing import Any

try:
    from PIL import Image, ImageOps, features as _pil_features

    _HAS_PILLOW = True
    _HAS_WEBP = bool(_pil_features.check("webp"))
except Exception:  # pragma: no cover - optional runtime dependency fallback
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    _HAS_PILLOW = False
    _HAS_WEBP = False


_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def _detect_image_mime(payload: bytes, fallback_mime: str = "") -> str:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if payload.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    fb = str(fallback_mime or "").strip().lower()
    return fb if fb in _MIME_TO_EXT else ""


def _resize_to_max_side(img: Any, max_side: int) -> Any:
    w, h = img.size
    longest = max(w, h)
    if longest <= max_side or max_side <= 0:
        return img
    scale = max_side / float(longest)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    return img.resize((new_w, new_h), resampling)


def _prepare_webp_mode(img: Any) -> Any:
    if img.mode in {"RGBA", "LA"}:
        return img.convert("RGBA")
    if img.mode == "P":
        if "transparency" in img.info:
            return img.convert("RGBA")
        return img.convert("RGB")
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _encode_webp(img: Any, *, quality: int) -> bytes:
    buf = io.BytesIO()
    prepared = _prepare_webp_mode(img)
    prepared.save(buf, format="WEBP", quality=quality, method=4)
    return buf.getvalue()


def optimize_cover_image(
    raw_bytes: bytes,
    *,
    fallback_mime: str = "",
    max_full_side: int = 1440,
    max_thumb_side: int = 480,
    full_quality: int = 82,
    thumb_quality: int = 78,
) -> dict[str, Any]:
    """Compress static cover images to dual-variant WebP while preserving animated GIFs cleanly."""
    if not raw_bytes:
        raise ValueError("封面图片数据为空")

    mime = _detect_image_mime(raw_bytes, fallback_mime)
    ext = _MIME_TO_EXT.get(mime)
    if not ext:
        raise ValueError("封面图片仅支持 PNG、JPEG、WebP 或 GIF")

    orig_size = len(raw_bytes)
    width = 0
    height = 0

    if not _HAS_PILLOW or not _HAS_WEBP:
        digest = hashlib.sha256(raw_bytes).hexdigest()[:24]
        return {
            "full_bytes": raw_bytes,
            "full_ext": ext,
            "full_mime": mime,
            "thumb_bytes": None,
            "thumb_ext": "",
            "content_hash": digest,
            "width": width,
            "height": height,
            "original_bytes": orig_size,
            "compressed_bytes": orig_size,
            "optimized": False,
        }

    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            width, height = opened.size
            n_frames = int(getattr(opened, "n_frames", 1) or 1)
            is_animated = bool(getattr(opened, "is_animated", False) or n_frames > 1)
            if mime == "image/gif" and is_animated:
                digest = hashlib.sha256(raw_bytes).hexdigest()[:24]
                return {
                    "full_bytes": raw_bytes,
                    "full_ext": ".gif",
                    "full_mime": "image/gif",
                    "thumb_bytes": None,
                    "thumb_ext": "",
                    "content_hash": digest,
                    "width": width,
                    "height": height,
                    "original_bytes": orig_size,
                    "compressed_bytes": orig_size,
                    "optimized": False,
                }

            transposed = ImageOps.exif_transpose(opened)
            full_img = _resize_to_max_side(transposed, max_full_side)
            full_w, full_h = full_img.size
            full_webp = _encode_webp(full_img, quality=full_quality)

            # Only keep smaller WebP or always convert oversized/non-WebP images
            if mime == "image/webp" and len(full_webp) >= orig_size and max(width, height) <= max_full_side:
                full_bytes = raw_bytes
                full_w, full_h = width, height
            else:
                full_bytes = full_webp

            thumb_img = _resize_to_max_side(transposed, max_thumb_side)
            thumb_bytes = _encode_webp(thumb_img, quality=thumb_quality)
            digest = hashlib.sha256(full_bytes).hexdigest()[:24]
            return {
                "full_bytes": full_bytes,
                "full_ext": ".webp",
                "full_mime": "image/webp",
                "thumb_bytes": thumb_bytes,
                "thumb_ext": ".thumb.webp",
                "content_hash": digest,
                "width": full_w,
                "height": full_h,
                "original_bytes": orig_size,
                "compressed_bytes": len(full_bytes),
                "optimized": True,
            }
    except Exception:
        digest = hashlib.sha256(raw_bytes).hexdigest()[:24]
        return {
            "full_bytes": raw_bytes,
            "full_ext": ext,
            "full_mime": mime,
            "thumb_bytes": None,
            "thumb_ext": "",
            "content_hash": digest,
            "width": width,
            "height": height,
            "original_bytes": orig_size,
            "compressed_bytes": orig_size,
            "optimized": False,
        }
