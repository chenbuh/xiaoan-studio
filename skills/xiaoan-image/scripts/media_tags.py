"""阶段 3：作品自定义标签、组合筛选与可解释搜索。

设计取舍：

* 标签按 **asset_id** 存储（`.xiaoan/tags.json`），与作品归档的既有 id 体系一致；
  文件移动 / 删除时由 Gallery 回调做迁移与清理，避免标签挂在不存在的作品上。
* 标签本身不落进图片 EXIF 或任务清单，作品元数据仍由任务清单（唯一真相）提供；
  这里只维护「资产 → 标签」这一层用户标注。
* 筛选结果必须**可解释**：每个生效条件都以自然语言列出并附带匹配数，
  不允许出现"筛选后结果变了但说不清为什么"。
* 相似作品只基于提示词 / 模型 / 标签等**已有元数据**做候选，明确不宣称视觉相似。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

MAX_TAGS_PER_ASSET = 12
MAX_TAG_LENGTH = 20
MAX_TAG_COUNT = 500
MAX_BULK_ASSETS = 2000

ASSET_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")

#: 所有受支持的组合筛选条件（顺序即 UI 展示顺序）
FILTER_KEYS: tuple[str, ...] = (
    "keyword",
    "media_type",
    "project_id",
    "tags",
    "models",
    "starred_only",
    "created_after",
    "created_before",
)

FILTER_LABELS: dict[str, str] = {
    "keyword": "搜索",
    "media_type": "媒体类型",
    "project_id": "项目",
    "tags": "标签",
    "models": "模型",
    "starred_only": "仅收藏",
    "created_after": "起始时间",
    "created_before": "截止时间",
}

_DIGITS_RE = re.compile(r"[0-9]")


def clean(value: object) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())


def clean_multiline(value: object) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def normalize_tag(value: object) -> str:
    """Trim, collapse inner whitespace, and cap length. Case is preserved for display."""
    text = clean(value)
    if not text:
        return ""
    return text[:MAX_TAG_LENGTH]


def normalize_tags(values: object) -> list[str]:
    """Deduplicate case-insensitively while keeping the first spelling."""
    if not isinstance(values, (list, tuple, set)):
        return []
    seen: set[str] = set()
    result: list[str] = []
    for raw in values:
        tag = normalize_tag(raw)
        if not tag:
            continue
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(tag)
        if len(result) >= MAX_TAGS_PER_ASSET:
            break
    return result


def safe_asset_id(value: object) -> str:
    token = clean(value)
    if not token or not ASSET_ID_RE.match(token):
        raise ValueError("无效的作品标识")
    return token


def parse_iso_to_ts(value: object) -> float:
    """Accept ISO-8601 (with or without timezone) or a plain epoch number."""
    text = clean(value)
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


def format_ts_label(ts: float) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


class TagStore:
    """Per-workspace tag persistence with move/delete consistency hooks."""

    def __init__(self, gallery: Any) -> None:
        self.gallery = gallery
        private = Path(getattr(gallery, "private_dir", Path(".")))
        self.path = private / "tags.json"
        self._cache: dict[str, list[str]] | None = None

    # -- persistence ---------------------------------------------------------------
    def _load(self) -> dict[str, list[str]]:
        if self._cache is not None:
            return self._cache
        items: dict[str, list[str]] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._cache = items
            return items
        if isinstance(raw, dict):
            source = raw.get("items") if isinstance(raw.get("items"), dict) else raw
            if isinstance(source, dict):
                for asset_id, tags in source.items():
                    if not isinstance(asset_id, str) or not ASSET_ID_RE.match(asset_id):
                        continue
                    normalized = normalize_tags(tags)
                    if normalized:
                        items[asset_id] = normalized
        self._cache = items
        return items

    def _save(self, items: dict[str, list[str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "items": items}
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(self.path)
        self._cache = items

    # -- read ----------------------------------------------------------------------
    def items(self) -> dict[str, list[str]]:
        return {asset_id: list(tags) for asset_id, tags in self._load().items()}

    def get(self, asset_id: str) -> list[str]:
        return list(self._load().get(clean(asset_id), []))

    def all_tags(self) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        display: dict[str, str] = {}
        for tags in self._load().values():
            for tag in tags:
                key = tag.casefold()
                counts[key] = counts.get(key, 0) + 1
                display.setdefault(key, tag)
        rows = [
            {"name": display[key], "count": count}
            for key, count in counts.items()
        ]
        rows.sort(key=lambda row: (-row["count"], row["name"].casefold()))
        return rows[:MAX_TAG_COUNT]

    def tagged_count(self) -> int:
        return len(self._load())

    def filter_ids(self, tags: Iterable[str], mode: str = "any") -> set[str] | None:
        """Return the matching asset ids, or ``None`` when no tag filter is active."""
        wanted = [tag.casefold() for tag in normalize_tags(list(tags))]
        if not wanted:
            return None
        matcher = all if str(mode).lower() == "all" else any
        matched: set[str] = set()
        for asset_id, owned in self._load().items():
            owned_keys = {tag.casefold() for tag in owned}
            if matcher(tag in owned_keys for tag in wanted):
                matched.add(asset_id)
        return matched

    # -- write ---------------------------------------------------------------------
    def set_asset_tags(self, asset_id: str, tags: object) -> list[str]:
        target = safe_asset_id(asset_id)
        items = dict(self._load())
        normalized = normalize_tags(tags)
        if normalized:
            items[target] = normalized
        else:
            items.pop(target, None)
        self._save(items)
        return normalized

    def bulk_update(self, asset_ids: object, *, add: object = None, remove: object = None) -> dict[str, Any]:
        raw_ids = asset_ids if isinstance(asset_ids, list) else []
        if len(raw_ids) > MAX_BULK_ASSETS:
            raise ValueError(f"单次最多处理 {MAX_BULK_ASSETS} 件作品")
        targets = [safe_asset_id(value) for value in raw_ids if clean(value)]
        if not targets:
            raise ValueError("请先选择作品")
        add_tags = normalize_tags(add)
        remove_tags = [tag.casefold() for tag in normalize_tags(remove)]
        if not add_tags and not remove_tags:
            raise ValueError("请指定要添加或移除的标签")
        items = dict(self._load())
        changed = 0
        for asset_id in targets:
            current = items.get(asset_id, [])
            next_tags = normalize_tags([tag for tag in current if tag.casefold() not in remove_tags] + add_tags)
            if next_tags == current:
                continue
            changed += 1
            if next_tags:
                items[asset_id] = next_tags
            else:
                items.pop(asset_id, None)
        if changed:
            self._save(items)
        return {
            "action": "bulk",
            "affected": changed,
            "total": len(targets),
            "added": add_tags,
            "removed": [tag for tag in normalize_tags(remove)],
        }

    def rename_tag(self, old: object, new: object) -> dict[str, Any]:
        source = normalize_tag(old)
        target = normalize_tag(new)
        if not source:
            raise ValueError("请指定要重命名的标签")
        if not target:
            raise ValueError("新标签不能为空")
        if source.casefold() == target.casefold():
            return {"action": "rename", "affected": 0, "tag": target}
        items = dict(self._load())
        affected = 0
        for asset_id, tags in list(items.items()):
            if not any(tag.casefold() == source.casefold() for tag in tags):
                continue
            replaced = normalize_tags([target if tag.casefold() == source.casefold() else tag for tag in tags])
            items[asset_id] = replaced
            affected += 1
        if affected:
            self._save(items)
        return {"action": "rename", "affected": affected, "from": source, "tag": target}

    def delete_tag(self, name: object) -> dict[str, Any]:
        target = normalize_tag(name)
        if not target:
            raise ValueError("请指定要删除的标签")
        items = dict(self._load())
        affected = 0
        for asset_id, tags in list(items.items()):
            remaining = [tag for tag in tags if tag.casefold() != target.casefold()]
            if len(remaining) == len(tags):
                continue
            affected += 1
            if remaining:
                items[asset_id] = remaining
            else:
                items.pop(asset_id, None)
        if affected:
            self._save(items)
        return {"action": "delete", "affected": affected, "tag": target}

    def mutate(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = clean(payload.get("action")).lower() or "bulk"
        if action in {"set", "replace"}:
            asset_id = safe_asset_id(payload.get("id"))
            tags = self.set_asset_tags(asset_id, payload.get("tags"))
            return {"action": "set", "id": asset_id, "tags": tags}
        if action in {"add", "remove", "bulk"}:
            remove = payload.get("remove")
            add = payload.get("add")
            if action == "add":
                add, remove = payload.get("tags"), None
            elif action == "remove":
                remove = payload.get("tags")
            return self.bulk_update(payload.get("ids"), add=add, remove=remove)
        if action == "rename":
            return self.rename_tag(payload.get("from") or payload.get("old"), payload.get("to") or payload.get("new"))
        if action == "delete_tag":
            return self.delete_tag(payload.get("tag") or payload.get("name"))
        raise ValueError(f"不支持的标签操作：{action}")

    # -- consistency ---------------------------------------------------------------
    def migrate_ids(self, mapping: dict[str, str]) -> int:
        """Carry tags over when a file move changes the asset id."""
        if not mapping:
            return 0
        items = dict(self._load())
        changed = 0
        for old_id, new_id in mapping.items():
            if old_id == new_id:
                continue
            tags = items.pop(old_id, None)
            if not tags:
                continue
            items[new_id] = tags
            changed += 1
        if changed:
            self._save(items)
        return changed

    def prune(self, valid_ids: Iterable[str] | None) -> int:
        """Drop tags for assets that no longer exist."""
        if valid_ids is None:
            return 0
        allowed = set(valid_ids)
        items = dict(self._load())
        stale = [asset_id for asset_id in items if asset_id not in allowed]
        if not stale:
            return 0
        for asset_id in stale:
            items.pop(asset_id, None)
        self._save(items)
        return len(stale)

    def drop(self, asset_ids: Iterable[str]) -> int:
        """Drop tags for the given assets (used after a delete)."""
        targets = {clean(value) for value in asset_ids if clean(value)}
        if not targets:
            return 0
        items = dict(self._load())
        removed = [asset_id for asset_id in targets if asset_id in items]
        if not removed:
            return 0
        for asset_id in removed:
            items.pop(asset_id, None)
        self._save(items)
        return len(removed)


# --------------------------------------------------------------------------------------
# 组合筛选：把查询参数解析成结构化条件，并可回显为自然语言
# --------------------------------------------------------------------------------------


def parse_filter_request(params: dict[str, Any], query_get: Any = None) -> dict[str, Any]:
    """Normalize HTTP query values into the gallery filter structure."""
    def _one(key: str, default: str = "") -> str:
        if query_get is not None:
            values = query_get(key, [default])
            return clean(values[0]) if values else default
        return clean(params.get(key) or default)

    def _many(key: str) -> list[str]:
        raw: list[str] = []
        if query_get is not None:
            for value in query_get(key, []) or []:
                raw.extend(str(value).split(","))
            for value in query_get(f"{key}[]", []) or []:
                raw.extend(str(value).split(","))
        else:
            value = params.get(key)
            if isinstance(value, list):
                for item in value:
                    raw.extend(str(item).split(","))
            elif value:
                raw.extend(str(value).split(","))
        return [item.strip() for item in raw if item and item.strip()]

    media_type = _one("media_type", "all").lower()
    if media_type not in {"all", "image", "video"}:
        media_type = "all"
    tag_mode = _one("tag_mode", "any").lower()
    if tag_mode not in {"any", "all"}:
        tag_mode = "any"
    starred_raw = _one("starred", _one("starred_only", "")).lower()
    return {
        "keyword": _one("keyword")[:200],
        "media_type": media_type,
        "project_id": _one("project_id", "all") or "all",
        "tags": normalize_tags(_many("tags")),
        "tag_mode": tag_mode,
        "models": [clean(item)[:120] for item in _many("models")][:20],
        "starred_only": starred_raw in {"1", "true", "yes", "on"},
        "created_after": parse_iso_to_ts(_one("created_after")),
        "created_before": parse_iso_to_ts(_one("created_before")),
    }


def describe_filters(filters: dict[str, Any], *, matched: int, scanned: int) -> dict[str, Any]:
    """Human-readable explanation of exactly which conditions applied."""
    applied: list[dict[str, Any]] = []
    keyword = clean(filters.get("keyword"))
    if keyword:
        applied.append({"key": "keyword", "label": FILTER_LABELS["keyword"], "value": keyword})
    media_type = clean(filters.get("media_type")) or "all"
    if media_type in {"image", "video"}:
        applied.append({
            "key": "media_type",
            "label": FILTER_LABELS["media_type"],
            "value": "图片" if media_type == "image" else "视频",
        })
    project_id = clean(filters.get("project_id")) or "all"
    if project_id != "all":
        applied.append({"key": "project_id", "label": FILTER_LABELS["project_id"], "value": project_id})
    tags = filters.get("tags") or []
    if tags:
        mode_label = "同时包含" if str(filters.get("tag_mode")) == "all" else "任一"
        applied.append({
            "key": "tags",
            "label": FILTER_LABELS["tags"],
            "value": list(tags),
            "mode": mode_label,
            "text": f"{mode_label}标签 {'、'.join(tags)}",
        })
    models = filters.get("models") or []
    if models:
        applied.append({
            "key": "models",
            "label": FILTER_LABELS["models"],
            "value": list(models),
            "text": "、".join(models),
        })
    if filters.get("starred_only"):
        applied.append({"key": "starred_only", "label": FILTER_LABELS["starred_only"], "value": True})
    after = float(filters.get("created_after") or 0)
    if after:
        applied.append({
            "key": "created_after",
            "label": FILTER_LABELS["created_after"],
            "value": format_ts_label(after),
        })
    before = float(filters.get("created_before") or 0)
    if before:
        applied.append({
            "key": "created_before",
            "label": FILTER_LABELS["created_before"],
            "value": format_ts_label(before),
        })
    def _describe_item(item: dict[str, Any]) -> str:
        text = clean(item.get("text"))
        if text:
            return text
        value = item.get("value")
        if isinstance(value, list):
            return f"{item['label']}：{'、'.join(str(part) for part in value)}"
        if isinstance(value, bool):
            return item["label"]
        return f"{item['label']}：{value}"

    return {
        "applied": applied,
        "matched": matched,
        "scanned": scanned,
        "summary": "、".join(_describe_item(item) for item in applied) or "未应用任何筛选",
        "notes": [
            "结果只包含当前项目与媒体范围内的作品；标签筛选基于你为该作品打的标签。",
            "相似作品候选基于提示词、模型与标签，不代表视觉相似度。",
        ],
    }


# --------------------------------------------------------------------------------------
# 相似作品（元数据候选，不宣称视觉相似）
# --------------------------------------------------------------------------------------


def _prompt_tokens(text: object, limit: int = 12) -> set[str]:
    cleaned = clean_multiline(text).casefold()
    if not cleaned:
        return set()
    tokens: set[str] = set()
    for chunk in re.split(r"[\s,，。;；、/|()（）\[\]【】\"'“”‘’!！?？]+", cleaned):
        token = chunk.strip()
        if not token:
            continue
        # CJK 片段再按 2 字切分，避免中文整句无法匹配
        if _DIGITS_RE.search(token) and len(token) <= 4:
            tokens.add(token)
            continue
        if len(token) <= 2:
            tokens.add(token)
            continue
        for index in range(len(token) - 1):
            tokens.add(token[index:index + 2])
        tokens.add(token)
        if len(tokens) >= limit * 6:
            break
    return tokens


def similarity_score(target: dict[str, Any], candidate: dict[str, Any],
                     target_tags: set[str], candidate_tags: set[str]) -> tuple[float, list[str]]:
    """Explainable metadata-only similarity: model, prompt tokens, tags."""
    score = 0.0
    reasons: list[str] = []

    target_model = clean(target.get("model"))
    candidate_model = clean(candidate.get("model"))
    if target_model and candidate_model and target_model.casefold() == candidate_model.casefold():
        score += 40
        reasons.append(f"同模型 {target_model}")

    shared_tags = sorted(target_tags & candidate_tags)
    if shared_tags:
        score += min(36, 12 * len(shared_tags))
        reasons.append(f"共有标签 {'、'.join(shared_tags[:3])}")

    a_tokens = _prompt_tokens(target.get("prompt"))
    b_tokens = _prompt_tokens(candidate.get("prompt"))
    if a_tokens and b_tokens:
        overlap = a_tokens & b_tokens
        if overlap:
            ratio = len(overlap) / max(1, min(len(a_tokens), len(b_tokens)))
            score += min(24, round(24 * ratio))
            preview = "、".join(sorted(overlap)[:4])
            reasons.append(f"提示词重合 {preview}")

    target_ratio = clean(target.get("aspect_ratio") or target.get("submitted_aspect_ratio"))
    if target_ratio and target_ratio == clean(candidate.get("aspect_ratio") or candidate.get("submitted_aspect_ratio")):
        score += 4
        reasons.append(f"同比 {target_ratio}")

    if clean(target.get("media_type")) == clean(candidate.get("media_type")):
        score += 1

    return score, reasons
