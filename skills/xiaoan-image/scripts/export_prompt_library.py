#!/usr/bin/env python3
"""Export a desensitized public showcase snapshot (zero full raw prompts) from the master vault JSON."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

DEFAULT_MASTER = Path.home() / ".xiaoan-image" / "prompt-library-master.backup.json"
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "web" / "public" / "prompt-showcase.json"


def build_teaser(raw_prompt: str) -> str:
    compact = re.sub(r"\s+", " ", str(raw_prompt or "")).strip()
    if not compact:
        return "云端加密提示词，点击调用密钥解锁完整内容…"
    head = compact[:18].rstrip(" ,，。.;；:")
    return f"{head}… [云端加密词库]"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_MASTER, help="Master prompt JSON (local private backup)")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Desensitized browser showcase JSON")
    args = parser.parse_args()

    payload = json.loads(args.input.expanduser().read_text(encoding="utf-8"))
    items = payload.get("items")
    sources = payload.get("sources")
    if not isinstance(items, list) or not items:
        raise ValueError("master prompt JSON contains no items")
    if not isinstance(sources, list) or not sources:
        raise ValueError("master prompt JSON contains no sources")

    showcase_items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        showcase_items.append({
            "id": str(item.get("id") or ""),
            "title": str(item.get("title") or "灵感范例")[:120],
            "prompt": "",
            "prompt_teaser": build_teaser(str(item.get("prompt") or "")),
            "locked": True,
            "category": str(item.get("category") or "")[:60],
            "sub_category": str(item.get("sub_category") or "")[:60],
            "preview": str(item.get("preview") or "")[:1000],
            "source_id": str(item.get("source_id") or "")[:60],
            "source_name": str(item.get("source_name") or "")[:80],
            "tags": [str(t)[:40] for t in (item.get("tags") or [])[:8] if str(t).strip()],
            "image_mode": str(item.get("image_mode") or "generate"),
            "image_model": str(item.get("image_model") or "")[:60],
        })

    clean_sources = [
        {
            "id": str(s.get("id") or ""),
            "name": str(s.get("name") or ""),
            "count": int(s.get("count") or 0),
            "status": "ready",
        }
        for s in sources
        if isinstance(s, dict) and s.get("id")
    ]

    snapshot = {
        "items": showcase_items,
        "sources": clean_sources,
        "synced_at": str(payload.get("synced_at") or ""),
        "encrypted_vault": True,
        "registry": {"revision": "vault-v1", "generated_at": str((payload.get("registry") or {}).get("generated_at") or "")},
    }
    output = args.output.expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps({"output": str(output.resolve()), "showcase_cards": len(showcase_items), "sources": len(clean_sources)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
