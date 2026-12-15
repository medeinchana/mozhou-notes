"""每篇笔记共享素材，当前版本仍在顶层，其他版本只保存正文和风格。"""
import hashlib
import json
import time
from pathlib import Path

from app.db import library_dao
from app.utils.atomic_file import atomic_json, atomic_text
from app.utils.note_helper import extract_embedded_vision_images, latest_markdown
from app.utils.task_locks import task_submission_lock


def _versions(path: Path, data: dict) -> list[dict]:
    style = data.get("style")
    if not style and not data.get("active_version_id"):
        try:
            style = json.loads(path.with_suffix(".request.json").read_bytes()).get("style")
        except (OSError, ValueError, AttributeError):
            pass
    active = {
        "id": data.get("active_version_id", "original"),
        "style": style or "",
        "markdown": data.get("markdown", ""),
    }
    if data.get("author_agent"):
        active["author_agent"] = data["author_agent"]
    versions = [*(data.get("versions") or []), active]
    return sorted(versions, key=lambda v: (v["id"] != "original", v["id"]))


def version_info(path: Path, data: dict) -> dict:
    rows = _versions(path, data)
    active_id = data.get("active_version_id", "original")
    active = next(row for row in rows if row["id"] == active_id)
    summaries = [{"id": row["id"], "style": row["style"]} for row in rows]
    revision = hashlib.sha256(json.dumps([active_id, rows], ensure_ascii=False).encode()).hexdigest()
    return dict(markdown=latest_markdown(active["markdown"]), style=active["style"], versions=summaries,
                active_version_id=active_id, version_count=len(rows), revision=revision)


def reading_versions(path: Path, data: dict) -> list[dict]:
    """单版本正文只在顶层传一次。多版本沿用旧版手机支持的完整列表。"""
    from app.gpt.style_prompts import BUILTIN_STYLE_CATALOG

    rows = _versions(path, data)
    labels = {item["value"]: item["label"].removesuffix("（推荐）") for item in BUILTIN_STYLE_CATALOG}
    if any(row.get("style") and row["style"] not in labels for row in rows):
        from app.services.note_style_manager import NoteStyleConfigManager

        labels.update({item["value"]: item["label"] for item in NoteStyleConfigManager().list_all()["custom"]})
    versions = []
    for row in rows:
        style = row.get("style") or ""
        item = dict(id=row["id"], style=style, label=labels.get(style, style or "原始笔记"))
        if len(rows) > 1:
            item["markdown"] = latest_markdown(row.get("markdown"))
        versions.append(item)
    return versions


def check_revision(info: dict, revision: str | None) -> None:
    if revision != info["revision"]:
        raise ValueError("笔记已在其他窗口更新，请刷新后重试。")


def new_version_fields(path: Path, data: dict, style: str) -> dict:
    rows = _versions(path, data)
    if any(row["style"] == style for row in rows):
        raise ValueError("该风格已有笔记，请先切换到对应版本。")
    return {"active_version_id": str(time.time_ns()), "style": style, "versions": rows}


def save_version(path: Path, data: dict, *, select: str = "", delete: str = "",
                 markdown: str | None = None, new_style: str | None = None) -> dict:
    """生成和编辑都基于读取时的快照。加锁后再次比较，防止慢请求覆盖更新。"""
    from app.services.vector_store import refresh_index

    result = data.copy()
    result.pop("author_agent", None)
    if new_style is not None and latest_markdown(data.get("markdown")).strip():
        result.update(new_version_fields(path, data, new_style))
    else:
        rows = _versions(path, data)
        selected = select or data.get("active_version_id", "original")
        if delete:
            if not any(row["id"] == delete for row in rows):
                raise ValueError("该版本已不存在，请刷新。")
            rows = [row for row in rows if row["id"] != delete]
            if not rows:
                raise ValueError("请至少保留一个版本。")
            if selected == delete:
                selected = rows[0]["id"]
        active = next((row for row in rows if row["id"] == selected), None)
        if not active:
            raise ValueError("该版本已不存在，请刷新。")
        previous = active["markdown"]
        if markdown is None:
            markdown = latest_markdown(previous)
            result["markdown"] = previous
        elif isinstance(previous, list) and previous and isinstance(previous[-1], dict):
            result["markdown"] = [*previous, {"content": markdown}]
        else:
            result["markdown"] = markdown
        result.update(active_version_id=selected, style=new_style or active["style"],
                      versions=[row for row in rows if row["id"] != selected])
        if active.get("author_agent"):
            result["author_agent"] = active["author_agent"]
    if not markdown or not markdown.strip():
        raise ValueError("笔记正文不能为空。")
    if new_style is not None:
        result["markdown"] = markdown
    result["embedded_images"] = extract_embedded_vision_images(path.stem, markdown)

    with task_submission_lock:
        if not path.is_file() or json.loads(path.read_bytes()) != data:
            raise ValueError("笔记已更新或删除，本次未覆盖，请刷新后重试。")
        cache = path.with_name(f"{path.stem}_markdown.md")
        atomic_json(path, result)
        try:
            atomic_text(cache, markdown)
            if (new_style is not None or delete) and path.parent.resolve() == library_dao.NOTE_OUTPUT_DIR.resolve():
                library_dao.set_version_count(path.stem, len(result["versions"]) + 1)
        except Exception:
            atomic_json(path, data)
            atomic_text(cache, latest_markdown(data.get("markdown")))
            raise
    refresh_index(path.stem)
    return version_info(path, result)
