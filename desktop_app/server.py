from __future__ import annotations

import asyncio
import os
import sys
import threading
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from .browser_utils import detect_available_browsers, open_folder_in_os
from .config import AppSettings, ConfigStore
from .exporter import export_result_to_excel
from .models import (
    BatchDownloadRequest,
    CommentListRequest,
    CommentRepliesRequest,
    ExportExcelRequest,
    HashtagRequest,
    OpenFolderRequest,
    PlaylistRequest,
    SearchRequest,
    SoundRequest,
    TrendingRequest,
    UserRequest,
    VideoInfoRequest,
    VideoRelatedRequest,
)
from .service import TikTokService, format_tiktok_error


def get_static_dir() -> Path:
    """获取静态资源目录，兼容开发环境与 PyInstaller 打包环境。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "desktop_app" / "static"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / "static"


def create_app(
    config_store: Optional[ConfigStore] = None,
    service: Optional[TikTokService] = None,
    shutdown_callback=None,
) -> FastAPI:
    store = config_store or ConfigStore()
    svc = service or TikTokService(store)

    app = FastAPI(title="TikTok 数据工具箱", version=__version__)
    app.state.config_store = store
    app.state.service = svc

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1",
            "http://localhost",
        ],
        allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    static_dir = get_static_dir()
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/")
    async def index():
        index_file = static_dir / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="前端界面文件缺失")
        return FileResponse(str(index_file))

    @app.get("/api/health")
    async def health():
        status = svc.get_status()
        return {
            "ok": True,
            "version": __version__,
            "connected": status["connected"],
            "has_ms_token": status["has_ms_token"],
            "has_storage_state": status["has_storage_state"],
            "proxy_enabled": status["proxy_enabled"],
            "browser": status["browser"],
        }

    # -------------------- 设置与浏览器 --------------------

    @app.get("/api/settings")
    async def get_settings():
        return store.settings.model_dump()

    @app.post("/api/settings")
    async def save_settings(payload: AppSettings):
        saved = store.save(payload)
        # 配置变更后断开旧会话，下次请求自动使用新配置重连
        await svc.disconnect()
        return {"ok": True, "settings": saved.model_dump()}

    @app.get("/api/browser/status")
    async def browser_status():
        return detect_available_browsers(store.settings.browser_executable_path)

    @app.post("/api/browser/install")
    async def browser_install():
        return svc.start_browser_install_task()

    # -------------------- 会话与凭证向导 --------------------

    @app.post("/api/session/connect")
    async def session_connect():
        try:
            await svc.ensure_session()
            return {"ok": True, "status": svc.get_status()}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=format_tiktok_error(exc))

    @app.post("/api/session/disconnect")
    async def session_disconnect():
        await svc.disconnect()
        return {"ok": True, "status": svc.get_status()}

    @app.post("/api/session/clear-cookies")
    async def session_clear_cookies():
        await svc.clear_storage_state()
        return {"ok": True, "status": svc.get_status()}

    @app.post("/api/token/capture/start")
    async def token_capture_start():
        try:
            return await svc.start_token_capture()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.get("/api/token/capture/status")
    async def token_capture_status():
        return svc.get_token_capture_status()

    @app.post("/api/token/capture/finish")
    async def token_capture_finish():
        return await svc.finish_token_capture()

    @app.post("/api/token/capture/cancel")
    async def token_capture_cancel():
        return await svc.cancel_token_capture()

    # -------------------- 8 大 TikTok 业务模块 --------------------

    async def _run_module(coro):
        try:
            return await coro
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=format_tiktok_error(exc))

    @app.post("/api/modules/trending")
    async def module_trending(payload: TrendingRequest):
        return await _run_module(svc.get_trending_videos(count=payload.count))

    @app.post("/api/modules/video/info")
    async def module_video_info(payload: VideoInfoRequest):
        return await _run_module(svc.get_video_info(payload.inputs))

    @app.post("/api/modules/video/related")
    async def module_video_related(payload: VideoRelatedRequest):
        return await _run_module(svc.get_related_videos(payload.video, count=payload.count))

    @app.post("/api/modules/user")
    async def module_user(payload: UserRequest):
        return await _run_module(
            svc.user_action(
                payload.username,
                action=payload.action,
                count=payload.count,
                cursor=payload.cursor,
            )
        )

    @app.post("/api/modules/comment/list")
    async def module_comment_list(payload: CommentListRequest):
        return await _run_module(
            svc.get_video_comments(payload.video, count=payload.count, cursor=payload.cursor)
        )

    @app.post("/api/modules/comment/replies")
    async def module_comment_replies(payload: CommentRepliesRequest):
        return await _run_module(
            svc.get_comment_replies(
                payload.video_id,
                payload.comment_id,
                count=payload.count,
                cursor=payload.cursor,
            )
        )

    @app.post("/api/modules/hashtag")
    async def module_hashtag(payload: HashtagRequest):
        return await _run_module(
            svc.hashtag_action(
                payload.name,
                action=payload.action,
                count=payload.count,
                cursor=payload.cursor,
            )
        )

    @app.post("/api/modules/sound")
    async def module_sound(payload: SoundRequest):
        return await _run_module(
            svc.sound_action(
                payload.sound,
                action=payload.action,
                count=payload.count,
                cursor=payload.cursor,
            )
        )

    @app.post("/api/modules/playlist")
    async def module_playlist(payload: PlaylistRequest):
        return await _run_module(
            svc.playlist_action(
                payload.playlist,
                action=payload.action,
                count=payload.count,
                cursor=payload.cursor,
            )
        )

    @app.post("/api/modules/search")
    async def module_search(payload: SearchRequest):
        return await _run_module(
            svc.search(
                payload.keyword,
                target=payload.target,
                count=payload.count,
                cursor=payload.cursor,
            )
        )

    # -------------------- 导出 Excel / 下载 MP4 / 系统工具 --------------------

    @app.post("/api/export/excel")
    async def export_excel(payload: ExportExcelRequest):
        try:
            entry = svc.get_cached_result(payload.result_id)
            xlsx_bytes, filename = export_result_to_excel(
                entry, selected_indices=payload.selected_indices
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"导出 Excel 失败：{exc}")

        if payload.save_to_disk:
            download_dir = store.ensure_download_dir()
            dest = download_dir / filename
            dest.write_bytes(xlsx_bytes)
            return {
                "ok": True,
                "path": str(dest),
                "filename": filename,
                "size": len(xlsx_bytes),
            }

        encoded_name = quote(filename)
        headers = {
            "Content-Disposition": f"attachment; filename=\"export.xlsx\"; filename*=UTF-8''{encoded_name}"
        }
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=headers,
        )

    @app.post("/api/download/videos")
    async def download_videos(payload: BatchDownloadRequest):
        try:
            return svc.start_video_download_task(
                payload.result_id, selected_indices=payload.selected_indices
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/tasks/{task_id}")
    async def get_task(task_id: str):
        task = svc.tasks.get(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        return task

    @app.post("/api/system/open-folder")
    async def open_folder(payload: OpenFolderRequest):
        try:
            target = payload.path or str(store.ensure_download_dir())
            open_folder_in_os(target)
            return {"ok": True, "path": target}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"打开文件夹失败：{exc}")

    @app.post("/api/shutdown")
    async def shutdown():
        async def _graceful_exit():
            await asyncio.sleep(0.25)
            try:
                await svc.shutdown()
            finally:
                if shutdown_callback:
                    shutdown_callback()
                else:
                    threading.Thread(target=lambda: os._exit(0), daemon=True).start()

        asyncio.create_task(_graceful_exit())
        return {"ok": True, "message": "正在安全关闭服务..."}

    @app.on_event("shutdown")
    async def on_shutdown():
        await svc.shutdown()

    return app
