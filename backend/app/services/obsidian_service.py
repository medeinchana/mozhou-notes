"""墨舟笔记 → Obsidian 直连导入与便携打包服务。

特性：
1. 自动扫描本机 Obsidian 已注册仓库（Windows / macOS / Linux `obsidian.json`），零配置即用。
2. 自动提取笔记中的本地关键帧配图（`/media/...`、`/static/...`、`/uploads/...`），拷入仓库附件目录并改写为相对路径或双链。
3. 自动生成 Obsidian Properties（YAML Frontmatter：标题、原视频链接、作者、平台、专题、标签、时长与日期）。
4. 严格的路径越界防护（所有落盘文件均校验位于目标 Vault 目录内部）与本机管理接口隔离。
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, Tuple
from urllib.parse import quote, unquote

from app.db import library_dao
from app.services.note_style_manager import NoteStyleConfigManager
from app.services.note_versions import check_revision
from app.utils.note_helper import latest_markdown
from app.utils.path_helper import PROJECT_ROOT, get_data_dir

_LOCK = threading.Lock()

LinkStyle = Literal["markdown", "wikilink"]
OverwriteMode = Literal["overwrite", "rename"]

PLATFORM_LABELS: Dict[str, str] = {
    "bilibili": "B站",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "wechat": "微信公众号",
    "youtube": "YouTube",
    "kuaishou": "快手",
    "x": "X",
    "tiktok": "TikTok",
    "generic": "网页图文",
    "local": "本地素材",
}

FORBIDDEN_VAULT_PREFIXES_WIN: Tuple[str, ...] = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
)

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
_FRONTMATTER_RE = re.compile(r"\A---\r?\n[\s\S]*?\r?\n---\r?\n*")
_SOURCE_LINE_RE = re.compile(r"https?://[^\s)>\]\"']+")


def _obsidian_registry_candidates() -> List[Path]:
    paths: List[Path] = []
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        paths.append(Path(appdata) / "obsidian" / "obsidian.json")
    home = Path.home()
    if sys.platform == "darwin":
        paths.append(home / "Library" / "Application Support" / "obsidian" / "obsidian.json")
    else:
        paths.append(home / ".config" / "obsidian" / "obsidian.json")
    return paths


def discover_obsidian_vaults() -> List[Dict[str, Any]]:
    """从本机 Obsidian 全局配置文件自动发现所有已注册仓库。"""
    discovered: List[Dict[str, Any]] = []
    seen_paths: set[str] = set()

    for cfg_path in _obsidian_registry_candidates():
        if not cfg_path.is_file():
            continue
        try:
            payload = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        vaults = payload.get("vaults") if isinstance(payload, dict) else None
        if not isinstance(vaults, dict):
            continue
        for vault_id, meta in vaults.items():
            if not isinstance(meta, dict):
                continue
            raw_path = str(meta.get("path") or "").strip()
            if not raw_path:
                continue
            norm_key = raw_path.lower() if os.name == "nt" else raw_path
            if norm_key in seen_paths:
                continue
            seen_paths.add(norm_key)
            p = Path(raw_path)
            exists = p.is_dir()
            has_dot_obsidian = exists and (p / ".obsidian").is_dir()
            discovered.append(
                {
                    "id": str(vault_id),
                    "name": p.name or raw_path,
                    "path": str(p),
                    "open": bool(meta.get("open", False)),
                    "ts": int(meta.get("ts") or 0),
                    "exists": exists,
                    "is_obsidian_vault": has_dot_obsidian,
                }
            )

    discovered.sort(
        key=lambda item: (
            1 if item["exists"] else 0,
            1 if item["open"] else 0,
            item["ts"],
        ),
        reverse=True,
    )
    return discovered


def sanitize_filename(raw: str, fallback: str = "未命名笔记", max_len: int = 110) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", str(raw or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".")
    if not cleaned:
        cleaned = fallback
    return cleaned[:max_len].strip() or fallback


def sanitize_rel_subpath(raw: str) -> str:
    """清洗仓库内部子目录配置（剔除 `..`、盘符及非法文件名字符）。"""
    text = str(raw or "").replace("\\", "/").strip().strip("/")
    if not text:
        return ""
    parts: List[str] = []
    for seg in text.split("/"):
        seg = seg.strip()
        if not seg or seg in (".", ".."):
            continue
        safe_seg = sanitize_filename(seg, fallback="", max_len=64)
        if safe_seg and safe_seg not in (".", ".."):
            parts.append(safe_seg)
    return "/".join(parts)


def clean_export_title(raw: str) -> str:
    text = re.sub(r"《([^》]+)》", r"\1", str(raw or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text or "未命名笔记"


def validate_vault_directory(raw_path: str) -> Path:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        raise ValueError("请先选择或填写 Obsidian 仓库目录")
    target = Path(cleaned).expanduser()
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise ValueError(f"无效的仓库路径：{exc}") from exc

    if os.name == "nt":
        lower_str = str(resolved).lower()
        if any(lower_str == p or lower_str.startswith(p + "\\") for p in FORBIDDEN_VAULT_PREFIXES_WIN):
            raise ValueError("安全限制：不允许将系统核心目录设为 Obsidian 仓库")
        if resolved.parent == resolved:
            raise ValueError("安全限制：请选择具体的仓库文件夹，不要直接选磁盘根目录")
    else:
        if str(resolved) in ("/", "/etc", "/usr", "/bin", "/sbin", "/var", "/proc", "/sys"):
            raise ValueError("安全限制：不允许将系统目录设为 Obsidian 仓库")

    if not resolved.exists():
        raise ValueError(f"目录不存在：{resolved}")
    if not resolved.is_dir():
        raise ValueError(f"路径不是文件夹：{resolved}")
    return resolved


def _ensure_inside_vault(vault_root: Path, candidate: Path) -> Path:
    resolved_root = vault_root.resolve()
    resolved_target = candidate.resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"路径越界拦截：{resolved_target} 不在仓库 {resolved_root} 内") from exc
    return resolved_target


def _yaml_scalar(value: str) -> str:
    escaped = str(value or "").replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    return f'"{escaped.strip()}"'


def _format_duration(seconds: int | float | None) -> str:
    total = int(seconds or 0)
    if total <= 0:
        return ""
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _extract_source_url(note: Dict[str, Any], markdown: str) -> str:
    audio_meta = note.get("audio_meta") or {}
    raw_info = audio_meta.get("raw_info") or {}
    for candidate in (
        audio_meta.get("webpage_url"),
        audio_meta.get("source_url"),
        raw_info.get("webpage_url"),
        note.get("source_url"),
    ):
        if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
            return candidate.strip()

    platform = str(note.get("platform") or "").lower()
    vid = str(note.get("video_id") or "").strip()
    if platform == "bilibili" and vid.startswith("BV"):
        return f"https://www.bilibili.com/video/{vid}"
    if platform == "youtube" and len(vid) == 11:
        return f"https://www.youtube.com/watch?v={vid}"
    if platform == "douyin" and vid.isdigit():
        is_img = bool((raw_info or {}).get("is_image_post"))
        return f"https://www.douyin.com/{'note' if is_img else 'video'}/{vid}"

    for line in (markdown or "").splitlines()[:15]:
        if "来源" in line or "原视频" in line:
            m = _SOURCE_LINE_RE.search(line)
            if m:
                return m.group(0)
    return ""


def _resolve_local_media_file(raw_url: str) -> Optional[Path]:
    """将笔记中的 `/media/...`、`/static/...`、`/uploads/...` 映射为本地真实图片路径。"""
    clean = unquote(str(raw_url or "").strip().split("?", 1)[0].split("#", 1)[0])
    if not clean.startswith("/"):
        return None

    data_root = Path(get_data_dir()).resolve()
    project_root = Path(PROJECT_ROOT).resolve()
    cwd_root = Path(".").resolve()

    candidates: List[Tuple[Path, str]] = []
    if clean.startswith("/media/"):
        rel = clean[len("/media/") :]
        candidates.append((data_root, rel))
    elif clean.startswith("/static/"):
        rel = clean[len("/static/") :]
        candidates.append((cwd_root / "static", rel))
        candidates.append((project_root / "static", rel))
    elif clean.startswith("/uploads/"):
        rel = clean[len("/uploads/") :]
        candidates.append((cwd_root / "uploads", rel))
        candidates.append((project_root / "uploads", rel))
    else:
        return None

    for base_dir, rel_part in candidates:
        if not rel_part or ".." in Path(rel_part).parts:
            continue
        try:
            base_resolved = base_dir.resolve()
            full = (base_resolved / rel_part).resolve()
            full.relative_to(base_resolved)
        except Exception:
            continue
        if full.is_file():
            return full
    return None


def build_frontmatter(
    note: Dict[str, Any],
    *,
    title: str,
    group_name: Optional[str],
    source_url: str,
) -> str:
    platform_raw = str(note.get("platform") or "").strip().lower()
    platform_label = PLATFORM_LABELS.get(platform_raw, platform_raw or "视频笔记")
    audio_meta = note.get("audio_meta") or {}
    raw_info = audio_meta.get("raw_info") or {}
    author = str(raw_info.get("uploader") or audio_meta.get("uploader") or "").strip()
    duration_str = _format_duration(note.get("duration") or audio_meta.get("duration"))
    created_raw = str(note.get("created_at") or "").strip()
    created_date = created_raw[:10] if len(created_raw) >= 10 else datetime.now().strftime("%Y-%m-%d")
    exported_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    tags: List[str] = ["墨舟笔记"]
    if platform_label:
        tags.append(re.sub(r"\s+", "", platform_label))
    if group_name and group_name != "未分组":
        safe_tag = re.sub(r"[\s#\\/:*?\"<>|]+", "_", group_name).strip("_")
        if safe_tag and safe_tag not in tags:
            tags.append(safe_tag)

    lines = [
        "---",
        f"title: {_yaml_scalar(title)}",
    ]
    if source_url:
        lines.append(f"source: {_yaml_scalar(source_url)}")
    if author:
        lines.append(f"author: {_yaml_scalar(author)}")
    lines.append(f"platform: {_yaml_scalar(platform_label)}")
    if group_name:
        lines.append(f"category: {_yaml_scalar(group_name)}")
    if duration_str:
        lines.append(f"duration: {_yaml_scalar(duration_str)}")
    lines.append(f"created: {created_date}")
    lines.append(f"synced_at: {_yaml_scalar(exported_at)}")
    lines.append(f"mozhou_id: {_yaml_scalar(str(note.get('id') or ''))}")
    lines.append("tags:")
    for t in tags:
        lines.append(f"  - {_yaml_scalar(t)}")
    lines.append("---")
    return "\n".join(lines)


def _build_transcript_callout(note: Dict[str, Any]) -> str:
    transcript = note.get("transcript") or {}
    segments = transcript.get("segments") if isinstance(transcript, dict) else None
    if not isinstance(segments, list) or not segments:
        return ""
    is_img_post = bool(((note.get("audio_meta") or {}).get("raw_info") or {}).get("is_image_post"))
    lines = ["", "> [!quote]- 原文正文摘录（点击展开）" if is_img_post else "> [!quote]- 原始时间戳逐字稿（点击展开）"]
    count = 0
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        if is_img_post:
            for ln in text.splitlines():
                if ln.strip():
                    lines.append(f"> {ln.strip()}")
        else:
            ts = _format_duration(seg.get("start")) or "00:00"
            lines.append(f"> - `{ts}` {text}")
        count += 1
        if count >= 400:
            lines.append("> - *(逐字稿较长，其余部分已省略)*")
            break
    return "\n".join(lines) if count > 0 else ""


class ObsidianManager:
    """管理 Obsidian 仓库路径与导出格式偏好（持久化到 `config/obsidian.json`）。"""

    DEFAULT_CONFIG: Dict[str, Any] = {
        "vault_path": "",
        "subfolder": "墨舟笔记",
        "group_as_folder": True,
        "assets_dir": "assets",
        "link_style": "markdown",
        "include_frontmatter": True,
        "include_transcript": False,
        "overwrite_mode": "overwrite",
        "auto_open": True,
    }

    def __init__(self, filepath: str | Path | None = None):
        if filepath is not None:
            self.path = Path(filepath)
        else:
            data_root = os.environ.get("SHIZHI_DATA_ROOT", "").strip()
            base = Path(data_root) if data_root else Path(".")
            self.path = base / "config" / "obsidian.json"

    def _normalize_dict(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        link_style = str(raw.get("link_style") or "markdown").strip().lower()
        if link_style not in ("markdown", "wikilink"):
            link_style = "markdown"
        overwrite_mode = str(raw.get("overwrite_mode") or "overwrite").strip().lower()
        if overwrite_mode not in ("overwrite", "rename"):
            overwrite_mode = "overwrite"
        assets_dir = sanitize_rel_subpath(raw.get("assets_dir") if raw.get("assets_dir") is not None else "assets") or "assets"
        subfolder = sanitize_rel_subpath(raw.get("subfolder") if raw.get("subfolder") is not None else "墨舟笔记")
        return {
            "vault_path": str(raw.get("vault_path") or "").strip(),
            "subfolder": subfolder,
            "group_as_folder": bool(raw.get("group_as_folder", True)),
            "assets_dir": assets_dir,
            "link_style": link_style,
            "include_frontmatter": bool(raw.get("include_frontmatter", True)),
            "include_transcript": bool(raw.get("include_transcript", False)),
            "overwrite_mode": overwrite_mode,
            "auto_open": bool(raw.get("auto_open", True)),
        }

    def _read_unlocked(self) -> Dict[str, Any]:
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return self._normalize_dict(loaded)
            except Exception:
                pass
        return dict(self.DEFAULT_CONFIG)

    def _write_unlocked(self, cfg: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def get_config_payload(self, discover_fn=discover_obsidian_vaults) -> Dict[str, Any]:
        with _LOCK:
            cfg = self._read_unlocked()
        detected = discover_fn()

        effective_path = cfg["vault_path"]
        auto_detected = False
        if not effective_path:
            first_valid = next((v for v in detected if v.get("exists")), None)
            if first_valid:
                effective_path = first_valid["path"]
                auto_detected = True

        vault_ready = False
        is_obsidian_vault = False
        vault_name = ""
        vault_error = ""
        if effective_path:
            try:
                resolved = validate_vault_directory(effective_path)
                vault_ready = True
                is_obsidian_vault = (resolved / ".obsidian").is_dir()
                vault_name = resolved.name or str(resolved)
                effective_path = str(resolved)
            except ValueError as exc:
                vault_error = str(exc)

        return {
            **cfg,
            "vault_path": effective_path,
            "configured_vault_path": cfg["vault_path"],
            "auto_detected": auto_detected,
            "vault_ready": vault_ready,
            "is_obsidian_vault": is_obsidian_vault,
            "vault_name": vault_name,
            "vault_error": vault_error,
            "detected_vaults": detected,
        }

    def update_config(self, updates: Dict[str, Any], discover_fn=discover_obsidian_vaults) -> Dict[str, Any]:
        with _LOCK:
            current = self._read_unlocked()
            merged = {**current}
            for key in self.DEFAULT_CONFIG:
                if key in updates and updates[key] is not None:
                    merged[key] = updates[key]
            normalized = self._normalize_dict(merged)
            if normalized["vault_path"]:
                resolved = validate_vault_directory(normalized["vault_path"])
                normalized["vault_path"] = str(resolved)
            self._write_unlocked(normalized)
        return self.get_config_payload(discover_fn=discover_fn)

    def _prepare_note_artifact(
        self,
        note: Dict[str, Any],
        *,
        group_map: Dict[str, str],
        cfg: Dict[str, Any],
        mindmap_svg: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        raw_md = latest_markdown(note.get("markdown")).strip()
        if not raw_md:
            return None

        note_id = str(note.get("id") or "note").strip()
        short_id = re.sub(r"[^a-zA-Z0-9_-]", "", note_id)[:8] or "note"
        title = clean_export_title(note.get("title") or note_id)
        asset_dir = f"{cfg['assets_dir'] or 'assets'}/{short_id}"
        version_id = note.get("active_version_id")
        suffix = ""
        # 删除原稿后，剩下的改写稿仍须沿用自己的文件名和附件目录。
        if version_id and version_id != "original":
            styles = NoteStyleConfigManager().list_all()["all"]
            label = next((s["label"] for s in styles if s["value"] == note.get("style")), "版本")
            key = sanitize_filename(version_id, max_len=24)
            suffix = f"-{sanitize_filename(label.removesuffix('（推荐）'), max_len=32)}-{key}"
            asset_dir += f"-{key}"
        safe_title = sanitize_filename(title, fallback=short_id, max_len=110 - len(suffix)) + suffix

        group_id = note.get("group_id")
        group_name = group_map.get(str(group_id)) if group_id else None

        rel_dir_parts: List[str] = []
        if cfg["subfolder"]:
            rel_dir_parts.extend(cfg["subfolder"].split("/"))
        if cfg["group_as_folder"] and group_name:
            safe_group = sanitize_filename(group_name, fallback="未分组", max_len=64)
            rel_dir_parts.append(safe_group)

        body = _FRONTMATTER_RE.sub("", raw_md).strip()
        source_url = _extract_source_url(note, body)

        copied_assets: List[Tuple[str, Optional[Path], Optional[bytes]]] = []
        used_asset_names: Dict[str, str] = {}

        def _replace_img(match: re.Match) -> str:
            alt_text = (match.group(1) or "").strip()
            img_url = (match.group(2) or "").strip()
            local_img = _resolve_local_media_file(img_url)
            if local_img is None:
                return match.group(0)

            key = str(local_img)
            if key not in used_asset_names:
                raw_name = sanitize_filename(local_img.stem, fallback="frame", max_len=48)
                suffix = local_img.suffix.lower() or ".jpg"
                candidate_name = f"{raw_name}{suffix}"
                existing_names = set(used_asset_names.values())
                idx = 2
                while candidate_name in existing_names:
                    candidate_name = f"{raw_name}_{idx}{suffix}"
                    idx += 1
                used_asset_names[key] = candidate_name
                rel_asset_posix = f"{asset_dir}/{candidate_name}"
                copied_assets.append((rel_asset_posix, local_img, None))
            else:
                candidate_name = used_asset_names[key]
                rel_asset_posix = f"{asset_dir}/{candidate_name}"

            if cfg["link_style"] == "wikilink":
                vault_rel_prefix = "/".join(rel_dir_parts + [rel_asset_posix]) if rel_dir_parts else rel_asset_posix
                clean_alt = alt_text.replace("|", "·").replace("]", "")
                return f"![[{vault_rel_prefix}|{clean_alt}]]" if clean_alt else f"![[{vault_rel_prefix}]]"

            encoded_rel = "/".join(quote(seg, safe="._-") for seg in rel_asset_posix.split("/"))
            return f"![{alt_text}]({encoded_rel})"

        rewritten_body = _MD_IMAGE_RE.sub(_replace_img, body)

        if mindmap_svg and mindmap_svg.strip().startswith("<svg"):
            svg_name = f"{safe_title}-思维导图.svg"
            rel_svg_posix = f"{asset_dir}/{svg_name}"
            copied_assets.append((rel_svg_posix, None, mindmap_svg.encode("utf-8")))
            if cfg["link_style"] == "wikilink":
                vault_svg_path = "/".join(rel_dir_parts + [rel_svg_posix]) if rel_dir_parts else rel_svg_posix
                rewritten_body += f"\n\n## 思维导图\n\n![[{vault_svg_path}]]\n"
            else:
                encoded_svg = "/".join(quote(seg, safe="._-") for seg in rel_svg_posix.split("/"))
                rewritten_body += f"\n\n## 思维导图\n\n![{title} 思维导图]({encoded_svg})\n"

        if cfg["include_transcript"]:
            callout = _build_transcript_callout(note)
            if callout:
                rewritten_body += "\n" + callout

        sections: List[str] = []
        if cfg["include_frontmatter"]:
            sections.append(
                build_frontmatter(
                    note,
                    title=title,
                    group_name=group_name,
                    source_url=source_url,
                )
            )
        sections.append(rewritten_body.strip())
        final_markdown = "\n\n".join(sections).strip() + "\n"

        return {
            "note_id": note_id,
            "short_id": short_id,
            "title": title,
            "safe_title": safe_title,
            "bundle_title": sanitize_filename(title, max_len=80 - len(suffix)) + suffix,
            "rel_dir_parts": rel_dir_parts,
            "markdown": final_markdown,
            "assets": copied_assets,
        }

    def _collect_target_notes(
        self,
        *,
        note_id: Optional[str] = None,
        note_ids: Optional[List[str]] = None,
        group_id: Optional[str] = None,
        revision: Optional[str] = None,
        plain_only: bool = False,
    ) -> List[Dict[str, Any]]:
        if note_id and note_id.strip():
            single = library_dao.get_note(note_id.strip())
            if not single:
                raise LookupError("笔记不存在")
            if revision is not None:
                check_revision(single, revision)
            if plain_only and single.get("markdown"):
                body = re.sub(r"^[ \t]*!\[[^\]]*\]\(\s*/media/vision/[^)]+\)[ \t]*$", "", latest_markdown(single["markdown"]), flags=re.I | re.M)
                single = {**single, "markdown": re.sub(r"\n{3,}", "\n\n", body).strip()}
            return [single]

        if note_ids:
            collected: List[Dict[str, Any]] = []
            for nid in dict.fromkeys(note_ids):
                clean_id = str(nid or "").strip()
                if not clean_id:
                    continue
                item = library_dao.get_note(clean_id)
                if item:
                    collected.append(item)
            return collected

        query_group: Optional[str]
        if group_id in (None, "", "all"):
            query_group = None
        elif group_id == "ungrouped":
            query_group = "ungrouped"
        else:
            query_group = group_id

        summaries: List[Dict[str, Any]] = []
        page = 1
        while True:
            page_items, total = library_dao.list_notes(None, query_group, None, page, 200)
            summaries.extend(page_items)
            if len(summaries) >= total or not page_items:
                break
            page += 1

        notes: List[Dict[str, Any]] = []
        for s in summaries:
            full = library_dao.get_note(s["id"])
            if full:
                notes.append(full)
        return notes

    def export_to_vault(
        self,
        *,
        note_id: Optional[str] = None,
        note_ids: Optional[List[str]] = None,
        group_id: Optional[str] = None,
        mindmap_svg: Optional[str] = None,
        revision: Optional[str] = None,
        plain_only: bool = False,
        discover_fn=discover_obsidian_vaults,
    ) -> Dict[str, Any]:
        payload = self.get_config_payload(discover_fn=discover_fn)
        if not payload["vault_ready"] or not payload["vault_path"]:
            err = payload.get("vault_error") or "尚未配置本机 Obsidian 仓库目录，请先在「设置 → Obsidian」中选择仓库文件夹。"
            raise ValueError(err)

        vault_root = validate_vault_directory(payload["vault_path"])
        vault_name = vault_root.name or str(vault_root)

        notes = self._collect_target_notes(
            note_id=note_id, note_ids=note_ids, group_id=group_id, revision=revision, plain_only=plain_only,
        )
        if not notes:
            raise ValueError("没有找到可导入的笔记")

        group_map = {str(g["id"]): str(g["name"]) for g in library_dao.list_groups()}

        exported_items: List[Dict[str, Any]] = []
        skipped_count = 0
        total_images = 0
        batch_used_paths: set[str] = set()

        for note in notes:
            artifact = self._prepare_note_artifact(
                note,
                group_map=group_map,
                cfg=payload,
                mindmap_svg=mindmap_svg if len(notes) == 1 else None,
            )
            if artifact is None:
                skipped_count += 1
                continue

            note_dir = vault_root.joinpath(*artifact["rel_dir_parts"]) if artifact["rel_dir_parts"] else vault_root
            _ensure_inside_vault(vault_root, note_dir)
            note_dir.mkdir(parents=True, exist_ok=True)

            base_stem = artifact["safe_title"]
            md_path = note_dir / f"{base_stem}.md"
            norm_candidate = str(md_path).lower() if os.name == "nt" else str(md_path)

            if payload["overwrite_mode"] == "rename":
                suffix_idx = 2
                while md_path.exists() or norm_candidate in batch_used_paths:
                    md_path = note_dir / f"{base_stem} ({suffix_idx}).md"
                    norm_candidate = str(md_path).lower() if os.name == "nt" else str(md_path)
                    suffix_idx += 1
            else:
                if norm_candidate in batch_used_paths:
                    md_path = note_dir / f"{base_stem}-{artifact['short_id']}.md"
                    norm_candidate = str(md_path).lower() if os.name == "nt" else str(md_path)
                elif md_path.exists():
                    # 若已有文件带有不同的 mozhou_id，则避免误覆盖另一篇同名视频笔记
                    try:
                        existing_head = md_path.read_text(encoding="utf-8", errors="ignore")[:1200]
                        m_id = re.search(r'^mozhou_id:\s*"?([^"\r\n]+)"?', existing_head, flags=re.M)
                        if m_id and m_id.group(1).strip() and m_id.group(1).strip() != artifact["note_id"]:
                            md_path = note_dir / f"{base_stem}-{artifact['short_id']}.md"
                            norm_candidate = str(md_path).lower() if os.name == "nt" else str(md_path)
                    except OSError:
                        pass

            batch_used_paths.add(norm_candidate)
            _ensure_inside_vault(vault_root, md_path)

            note_img_count = 0
            for rel_asset_posix, src_file, raw_bytes in artifact["assets"]:
                dest_asset = note_dir.joinpath(*rel_asset_posix.split("/"))
                _ensure_inside_vault(vault_root, dest_asset)
                dest_asset.parent.mkdir(parents=True, exist_ok=True)
                if src_file is not None and src_file.is_file():
                    shutil.copy2(src_file, dest_asset)
                    note_img_count += 1
                elif raw_bytes is not None:
                    dest_asset.write_bytes(raw_bytes)
                    note_img_count += 1

            md_path.write_text(artifact["markdown"], encoding="utf-8")
            total_images += note_img_count

            rel_to_vault = md_path.relative_to(vault_root).as_posix()
            rel_no_ext = rel_to_vault[:-3] if rel_to_vault.lower().endswith(".md") else rel_to_vault
            obsidian_uri = (
                f"obsidian://open?vault={quote(vault_name, safe='')}"
                f"&file={quote(rel_no_ext, safe='/')}"
            )
            exported_items.append(
                {
                    "note_id": artifact["note_id"],
                    "title": artifact["title"],
                    "relative_path": rel_to_vault,
                    "full_path": str(md_path),
                    "image_count": note_img_count,
                    "obsidian_uri": obsidian_uri,
                }
            )

        if not exported_items:
            raise ValueError("所选笔记尚无正文内容，请等待生成完成后再导入 Obsidian")

        first = exported_items[0]
        return {
            "exported_count": len(exported_items),
            "skipped_count": skipped_count,
            "image_count": total_images,
            "vault_name": vault_name,
            "vault_path": str(vault_root),
            "auto_open": bool(payload["auto_open"]),
            "first_relative_path": first["relative_path"],
            "obsidian_uri": first["obsidian_uri"],
            "items": exported_items,
        }

    def build_obsidian_bundle_zip(
        self,
        *,
        note_id: Optional[str] = None,
        note_ids: Optional[List[str]] = None,
        group_id: Optional[str] = None,
        mindmap_svg: Optional[str] = None,
        revision: Optional[str] = None,
        plain_only: bool = False,
    ) -> Tuple[io.BytesIO, str]:
        with _LOCK:
            cfg = self._read_unlocked()

        notes = self._collect_target_notes(
            note_id=note_id, note_ids=note_ids, group_id=group_id, revision=revision, plain_only=plain_only,
        )
        if not notes:
            raise ValueError("没有找到可导出的笔记")

        group_map = {str(g["id"]): str(g["name"]) for g in library_dao.list_groups()}

        buf = io.BytesIO()
        written = 0
        used_md_paths: set[str] = set()
        written_assets: set[str] = set()

        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for note in notes:
                artifact = self._prepare_note_artifact(
                    note,
                    group_map=group_map,
                    cfg=cfg,
                    mindmap_svg=mindmap_svg if len(notes) == 1 else None,
                )
                if artifact is None:
                    continue
                dir_prefix = "/".join(artifact["rel_dir_parts"])
                md_rel = f"{dir_prefix}/{artifact['safe_title']}.md" if dir_prefix else f"{artifact['safe_title']}.md"
                if md_rel in used_md_paths:
                    stem = f"{artifact['safe_title']}-{artifact['short_id']}"
                    md_rel = f"{dir_prefix}/{stem}.md" if dir_prefix else f"{stem}.md"
                used_md_paths.add(md_rel)
                zf.writestr(md_rel, artifact["markdown"])

                for rel_asset_posix, src_file, raw_bytes in artifact["assets"]:
                    asset_zip_path = f"{dir_prefix}/{rel_asset_posix}" if dir_prefix else rel_asset_posix
                    if asset_zip_path in written_assets:
                        continue
                    if src_file is not None and src_file.is_file():
                        zf.write(src_file, asset_zip_path)
                        written_assets.add(asset_zip_path)
                    elif raw_bytes is not None:
                        zf.writestr(asset_zip_path, raw_bytes)
                        written_assets.add(asset_zip_path)
                written += 1

        if not written:
            raise ValueError("所选笔记尚无正文内容，无法打包")

        buf.seek(0)
        if len(notes) == 1:
            zip_filename = f"{artifact['bundle_title']}-Obsidian包.zip"
        elif group_id and group_id in group_map:
            zip_filename = f"{sanitize_filename(group_map[group_id], max_len=60)}-Obsidian专题包.zip"
        else:
            zip_filename = "墨舟笔记-Obsidian同步包.zip"
        return buf, zip_filename
