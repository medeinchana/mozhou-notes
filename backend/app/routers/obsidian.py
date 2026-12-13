"""墨舟笔记 Obsidian 直连导入与便携打包路由。"""
from __future__ import annotations

from typing import List, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from app.services.companion_manager import is_loopback_host
from app.services.obsidian_service import ObsidianManager
from app.utils.response import ResponseWrapper as R

router = APIRouter()


class ObsidianConfigUpdateRequest(BaseModel):
    vault_path: Optional[str] = None
    subfolder: Optional[str] = None
    group_as_folder: Optional[bool] = None
    assets_dir: Optional[str] = None
    link_style: Optional[Literal["markdown", "wikilink"]] = None
    include_frontmatter: Optional[bool] = None
    include_transcript: Optional[bool] = None
    overwrite_mode: Optional[Literal["overwrite", "rename"]] = None
    auto_open: Optional[bool] = None


class ObsidianExportRequest(BaseModel):
    note_id: Optional[str] = None
    note_ids: Optional[List[str]] = None
    group_id: Optional[str] = None
    mindmap_svg: Optional[str] = None
    plain_only: bool = False


def _strip_vision_images(source: str) -> str:
    import re

    if not source:
        return ""
    cleaned = re.sub(r"^[ \t]*!\[[^\]]*\]\(\s*/media/vision/[^)]+\)[ \t]*$", "", source, flags=re.I | re.M)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


@router.get("/obsidian/status")
def get_obsidian_status():
    """轻量状态接口（不暴露本机磁盘绝对路径，供前端与已配对手机端判断是否可直接导入电脑 Obsidian）。"""
    payload = ObsidianManager().get_config_payload()
    return R.success(
        data={
            "vault_ready": payload["vault_ready"],
            "vault_name": payload["vault_name"],
            "subfolder": payload["subfolder"],
            "is_obsidian_vault": payload["is_obsidian_vault"],
            "auto_open": payload["auto_open"],
        }
    )


@router.get("/obsidian/config")
def get_obsidian_config(request: Request):
    client_host = request.client.host if request.client else None
    if not is_loopback_host(client_host):
        return JSONResponse(status_code=403, content={"code": 403, "msg": "Obsidian 仓库路径配置仅限电脑本机查看", "data": None})
    return R.success(data=ObsidianManager().get_config_payload())


@router.post("/obsidian/config")
def update_obsidian_config(data: ObsidianConfigUpdateRequest, request: Request):
    client_host = request.client.host if request.client else None
    if not is_loopback_host(client_host):
        return JSONResponse(status_code=403, content={"code": 403, "msg": "Obsidian 仓库路径配置仅限电脑本机修改", "data": None})
    try:
        updates = data.model_dump(exclude_none=True)
        updated = ObsidianManager().update_config(updates)
        return R.success(data=updated, msg="Obsidian 仓库设置已保存")
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    except Exception as exc:
        return R.error(msg=f"保存 Obsidian 配置失败：{exc}", code=500)


@router.post("/obsidian/export")
def export_to_obsidian(data: ObsidianExportRequest, request: Request):
    from app.db import library_dao

    mgr = ObsidianManager()
    markdown_override: Optional[str] = None
    if data.plain_only and data.note_id:
        single = library_dao.get_note(data.note_id.strip())
        if single and single.get("markdown"):
            markdown_override = _strip_vision_images(str(single["markdown"]))

    try:
        result = mgr.export_to_vault(
            note_id=data.note_id,
            note_ids=data.note_ids,
            group_id=data.group_id,
            mindmap_svg=data.mindmap_svg,
            markdown_override=markdown_override,
        )
        client_host = request.client.host if request.client else None
        if not is_loopback_host(client_host):
            # 对局域网手机端隐藏本机绝对磁盘路径
            result = {
                **result,
                "vault_path": "",
                "items": [{k: v for k, v in item.items() if k != "full_path"} for item in result.get("items", [])],
            }
        return R.success(
            data=result,
            msg=f"已导入 Obsidian「{result['vault_name']}」（共 {result['exported_count']} 篇）",
        )
    except LookupError as exc:
        return R.error(msg=str(exc), code=404)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    except Exception as exc:
        return R.error(msg=f"导入 Obsidian 失败：{exc}", code=500)


@router.post("/obsidian/bundle")
def download_obsidian_bundle(data: ObsidianExportRequest):
    """打包下载含 YAML 属性与关键帧附件的 Obsidian 便携包（.zip），便于跨设备导入。"""
    from app.db import library_dao

    mgr = ObsidianManager()
    markdown_override: Optional[str] = None
    if data.plain_only and data.note_id:
        single = library_dao.get_note(data.note_id.strip())
        if single and single.get("markdown"):
            markdown_override = _strip_vision_images(str(single["markdown"]))

    try:
        buf, filename = mgr.build_obsidian_bundle_zip(
            note_id=data.note_id,
            note_ids=data.note_ids,
            group_id=data.group_id,
            mindmap_svg=data.mindmap_svg,
            markdown_override=markdown_override,
        )
        encoded = quote(filename)
        return StreamingResponse(
            buf,
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
        )
    except LookupError as exc:
        return R.error(msg=str(exc), code=404)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    except Exception as exc:
        return R.error(msg=f"打包 Obsidian 便携包失败：{exc}", code=500)
