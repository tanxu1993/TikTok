from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from playwright.async_api import async_playwright

from TikTokApi import TikTokApi
from TikTokApi.exceptions import (
    CaptchaException,
    EmptyResponseException,
    InvalidJSONException,
    InvalidResponseException,
    NotFoundException,
    SoundRemovedException,
    TikTokException,
)
from TikTokApi.helpers import extract_video_id_from_url

from .browser_utils import detect_available_browsers, install_playwright_chromium
from .config import ConfigStore
from .models import (
    normalize_comment_row,
    normalize_hashtag_info,
    normalize_playlist_row,
    normalize_sound_info,
    normalize_user_row,
    normalize_video_row,
)

logger = logging.getLogger("tiktok_toolkit.service")

MAX_CACHE_ITEMS = 50


# -------------------- 输入标准化工具函数 --------------------


def normalize_username(raw: str) -> str:
    """支持 therock / @therock / https://www.tiktok.com/@therock?lang=en。"""
    text = (raw or "").strip()
    if not text:
        raise ValueError("请输入 TikTok 用户名或主页链接")
    if text.startswith(("http://", "https://")) or "tiktok.com" in text:
        parsed = urlparse(text if "://" in text else f"https://{text}")
        path = unquote(parsed.path or "")
        match = re.search(r"/@([^/?#]+)", path)
        if match:
            return match.group(1).strip()
        seg = path.strip("/").split("/")[0] if path.strip("/") else ""
        if seg:
            return seg.lstrip("@").strip()
    return text.lstrip("@").split("?")[0].split("/")[0].strip()


def normalize_hashtag(raw: str) -> str:
    """支持 funny / #funny / https://www.tiktok.com/tag/funny。"""
    text = (raw or "").strip()
    if not text:
        raise ValueError("请输入话题标签名称或链接")
    if text.startswith(("http://", "https://")) or "tiktok.com" in text:
        parsed = urlparse(text if "://" in text else f"https://{text}")
        path = unquote(parsed.path or "")
        match = re.search(r"/tag/([^/?#]+)", path)
        if match:
            return match.group(1).strip().lstrip("#")
    return text.lstrip("#").split("?")[0].split("/")[0].strip()


def normalize_sound_id(raw: str) -> str:
    """支持纯数字 ID 或 https://www.tiktok.com/music/original-sound-7016547803243022337。"""
    text = (raw or "").strip()
    if not text:
        raise ValueError("请输入音频 ID 或音频链接")
    if text.isdigit():
        return text
    if "tiktok.com" in text or text.startswith(("http://", "https://")):
        parsed = urlparse(text if "://" in text else f"https://{text}")
        path = unquote(parsed.path or "")
        match = re.search(r"(\d{10,})$", path.rstrip("/"))
        if match:
            return match.group(1)
        qs = parse_qs(parsed.query)
        for key in ("musicId", "music_id", "id"):
            if qs.get(key) and qs[key][0].isdigit():
                return qs[key][0]
    match = re.search(r"(\d{10,})", text)
    if match:
        return match.group(1)
    raise ValueError("无法从输入中识别有效的音频 ID，请输入纯数字 ID 或完整的 TikTok 音频链接")


def normalize_playlist_id(raw: str) -> str:
    """支持纯数字 ID 或 https://www.tiktok.com/@user/playlist/Name-7426714779919797038。"""
    text = (raw or "").strip()
    if not text:
        raise ValueError("请输入合集 ID 或合集链接")
    if text.isdigit():
        return text
    if "tiktok.com" in text or text.startswith(("http://", "https://")):
        parsed = urlparse(text if "://" in text else f"https://{text}")
        path = unquote(parsed.path or "")
        match = re.search(r"(\d{10,})$", path.rstrip("/"))
        if match:
            return match.group(1)
        qs = parse_qs(parsed.query)
        for key in ("mixId", "mix_id", "id"):
            if qs.get(key) and qs[key][0].isdigit():
                return qs[key][0]
    match = re.search(r"(\d{10,})", text)
    if match:
        return match.group(1)
    raise ValueError("无法从输入中识别有效的合集 ID，请输入纯数字 ID 或完整的 TikTok 合集链接")


def parse_video_input(raw: str) -> tuple[Optional[str], Optional[str]]:
    """
    解析视频输入，返回 (video_id, video_url)。
    支持：
    - 纯数字 ID：7106686413101468970
    - 完整桌面/网页链接：https://www.tiktok.com/@user/video/123456 或 /photo/123456
    - 短链接：https://vm.tiktok.com/... 或 https://vt.tiktok.com/...
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("请输入视频 ID 或视频链接")
    if text.isdigit():
        return text, f"https://www.tiktok.com/@tiktok/video/{text}"

    url = text if text.startswith(("http://", "https://")) else f"https://{text}"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "tiktok.com" not in host:
        # 尝试从任意文本中提取长数字 ID
        match = re.search(r"(\d{15,})", text)
        if match:
            vid = match.group(1)
            return vid, f"https://www.tiktok.com/@tiktok/video/{vid}"
        raise ValueError(f"不支持的视频链接格式：{text}")

    match = re.search(r"/(?:video|photo)/(\d+)", parsed.path or "")
    if match:
        vid = match.group(1)
        clean_url = f"https://www.tiktok.com{parsed.path}"
        return vid, clean_url

    # 短链接（如 vm.tiktok.com / vt.tiktok.com），交由运行时跳转解析
    if host.startswith(("vm.", "vt.")) or "/t/" in (parsed.path or ""):
        return None, url

    raise ValueError(f"无法从链接中提取视频 ID：{text}")


def _safe_file_segment(text: str, max_len: int = 40) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", text or "").strip(" ._")
    return cleaned[:max_len] or "video"


def format_tiktok_error(exc: Exception) -> str:
    """将 TikTokApi 异常映射为对小白友好的中文提示。"""
    if isinstance(exc, ValueError):
        return str(exc)
    if isinstance(exc, CaptchaException):
        return "TikTok 触发了人机验证码。请点击右上角「一键获取凭证」在浏览器中完成验证，或在设置中关闭无头模式后重试。"
    if isinstance(exc, EmptyResponseException):
        return (
            "TikTok 返回了空响应（可能触发风控拦截）。建议：\n"
            "1. 在「设置」中开启代理并填写可用的 HTTP/SOCKS5 代理地址；\n"
            "2. 点击右上角「一键获取凭证」更新 ms_token；\n"
            "3. 尝试在设置中关闭「无头模式」，手动通过页面验证后重试。"
        )
    if isinstance(exc, InvalidJSONException):
        return "TikTok 返回了非 JSON 内容（常见于网络被拦截或需要验证）。请检查代理设置并尝试重新获取凭证。"
    if isinstance(exc, SoundRemovedException):
        return "该音频已被 TikTok 下架或移除，无法获取信息。"
    if isinstance(exc, NotFoundException):
        return "未找到对应内容，请检查输入的用户名、ID 或链接是否正确。"
    if isinstance(exc, InvalidResponseException):
        return "TikTok 返回了异常或无法识别的数据结构（该内容可能为私密、已删除或需要登录）。"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "请求超时，请检查网络连接或代理配置后重试。"
    if isinstance(exc, TikTokException):
        return f"TikTok 请求失败：{exc.message}"
    return f"操作失败：{exc}"


# -------------------- 字段中文标签 --------------------

USER_INFO_LABELS = {
    "user_id": "用户 ID",
    "username": "用户名",
    "nickname": "昵称",
    "sec_uid": "secUid",
    "signature": "个人简介",
    "verified": "蓝V认证",
    "follower_count": "粉丝数",
    "following_count": "关注数",
    "heart_count": "获赞总数",
    "video_count": "视频数",
    "avatar_url": "头像链接",
    "profile_url": "主页链接",
}

HASHTAG_INFO_LABELS = {
    "id": "话题 ID",
    "name": "话题名称",
    "desc": "话题描述",
    "video_count": "视频数量",
    "view_count": "总播放量",
    "is_commerce": "商业话题",
    "url": "话题链接",
    "cover_url": "封面链接",
}

SOUND_INFO_LABELS = {
    "id": "音频 ID",
    "title": "音频标题",
    "author": "音频作者",
    "duration": "时长(秒)",
    "original": "是否原创",
    "video_count": "使用视频数",
    "play_url": "试听链接",
    "cover_url": "封面链接",
    "url": "音频页面链接",
}


class TikTokService:
    """封装 TikTokApi 生命周期、8 大业务模块、凭证捕获、结果缓存与批量视频下载。"""

    def __init__(self, config_store: ConfigStore):
        self.config_store = config_store
        self._api: Optional[TikTokApi] = None
        self._session_lock = asyncio.Lock()
        self._session_connected = False
        self._last_error: str = ""

        # 最近查询结果缓存（FIFO，最多保留 50 条）
        self.results_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()

        # 后台任务状态（下载视频 / 安装 Chromium）
        self.tasks: dict[str, dict[str, Any]] = {}

        # 一键获取 ms_token 辅助浏览器状态
        self._capture_lock = asyncio.Lock()
        self._capture_state: dict[str, Any] = {
            "active": False,
            "status": "idle",  # idle | waiting | captured | cancelled | error
            "message": "",
            "token_preview": "",
        }
        self._capture_pw = None
        self._capture_browser = None
        self._capture_context = None
        self._capture_task: Optional[asyncio.Task] = None

    @property
    def is_connected(self) -> bool:
        return self._session_connected and self._api is not None and len(self._api.sessions) > 0

    def get_status(self) -> dict[str, Any]:
        browser_info = detect_available_browsers(self.config_store.settings.browser_executable_path)
        return {
            "connected": self.is_connected,
            "session_count": len(self._api.sessions) if self._api else 0,
            "has_ms_token": bool(self.config_store.settings.ms_token.strip()),
            "proxy_enabled": self.config_store.settings.proxy_enabled,
            "last_error": self._last_error,
            "browser": browser_info,
        }

    # -------------------- 会话管理 --------------------

    async def ensure_session(self) -> TikTokApi:
        async with self._session_lock:
            if self._api is not None and self._api.sessions:
                health = await self._api.health_check()
                if health.get("healthy_sessions", 0) > 0:
                    self._session_connected = True
                    return self._api
                await self._disconnect_unlocked()

            settings = self.config_store.settings
            executable_path = settings.browser_executable_path.strip() or None
            if not executable_path and settings.browser == "chromium":
                browser_info = detect_available_browsers("")
                if browser_info["ready"]:
                    executable_path = browser_info["recommended_path"]

            proxy = self.config_store.to_playwright_proxy()
            proxies = [proxy] if proxy else None
            ms_token = settings.ms_token.strip() or None
            ms_tokens = [ms_token] if ms_token else None

            api = TikTokApi()
            try:
                await api.create_sessions(
                    num_sessions=1,
                    headless=settings.headless,
                    ms_tokens=ms_tokens,
                    proxies=proxies,
                    sleep_after=settings.sleep_after,
                    browser=settings.browser,
                    executable_path=executable_path,
                    timeout=45000,
                    enable_session_recovery=True,
                )
                self._api = api
                self._session_connected = True
                self._last_error = ""
                return api
            except Exception as exc:
                self._last_error = format_tiktok_error(exc)
                try:
                    await api.close_sessions()
                except Exception:
                    pass
                raise RuntimeError(self._last_error) from exc

    async def disconnect(self) -> None:
        async with self._session_lock:
            await self._disconnect_unlocked()

    async def _disconnect_unlocked(self) -> None:
        api = self._api
        self._api = None
        self._session_connected = False
        if api is not None:
            try:
                await api.close_sessions()
            except Exception as exc:
                logger.warning("关闭会话时出现警告: %s", exc)

    # -------------------- 缓存管理 --------------------

    def _store_result(
        self,
        module: str,
        data_type: str,
        title: str,
        rows: list[dict[str, Any]],
        raw_items: Optional[list[dict[str, Any]]] = None,
        info: Optional[dict[str, Any]] = None,
        info_labels: Optional[dict[str, str]] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        result_id = uuid.uuid4().hex[:12]
        entry: dict[str, Any] = {
            "result_id": result_id,
            "module": module,
            "data_type": data_type,
            "title": title,
            "rows": rows,
            "raw_items": raw_items or [],
            "info": info or {},
            "info_labels": info_labels or {},
            "meta": meta or {},
            "count": len(rows) if data_type != "info" else 1,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.results_cache[result_id] = entry
        while len(self.results_cache) > MAX_CACHE_ITEMS:
            self.results_cache.popitem(last=False)
        # 返回前端时去掉过大的 raw_items
        return {k: v for k, v in entry.items() if k != "raw_items"}

    def get_cached_result(self, result_id: str) -> dict[str, Any]:
        entry = self.results_cache.get(result_id)
        if not entry:
            raise KeyError("查询结果已过期或不存在，请重新执行一次查询")
        return entry

    # -------------------- 辅助：短链接解析 --------------------

    async def _resolve_video_id_and_url(self, api: TikTokApi, raw: str) -> tuple[str, str]:
        vid, url = parse_video_input(raw)
        if vid and url:
            return vid, url
        assert url is not None
        _, session = await api._get_valid_session_index()
        req_proxy = self.config_store.to_requests_proxy()
        resolved_id = await asyncio.to_thread(
            extract_video_id_from_url,
            url,
            headers=session.headers or {},
            proxy=req_proxy,
        )
        return str(resolved_id), url

    # -------------------- 8 大业务模块 --------------------

    async def get_trending_videos(self, count: int = 20) -> dict[str, Any]:
        api = await self.ensure_session()
        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        async for video in api.trending.videos(count=count):
            data = getattr(video, "as_dict", {}) or {}
            raw_items.append(data)
            rows.append(normalize_video_row(data))
            if len(rows) >= count:
                break
        return self._store_result("trending", "videos", "热门趋势视频", rows, raw_items)

    async def get_video_info(self, inputs: list[str]) -> dict[str, Any]:
        api = await self.ensure_session()
        req_proxy = self.config_store.to_requests_proxy()
        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        errors: list[str] = []

        for raw in inputs:
            item = raw.strip()
            if not item:
                continue
            try:
                vid, url = await self._resolve_video_id_and_url(api, item)
                video = api.video(id=vid)
                video.url = url
                info_dict = await video.info(proxy=req_proxy)
                raw_items.append(info_dict)
                rows.append(normalize_video_row(info_dict))
            except Exception as exc:
                errors.append(f"{item}：{format_tiktok_error(exc)}")

        if not rows and errors:
            raise ValueError("\n".join(errors))

        return self._store_result(
            "video",
            "videos",
            "视频详情批量查询",
            rows,
            raw_items,
            meta={"errors": errors},
        )

    async def get_related_videos(self, video_input: str, count: int = 20) -> dict[str, Any]:
        api = await self.ensure_session()
        vid, _ = await self._resolve_video_id_and_url(api, video_input)
        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        max_rounds = 4

        for _ in range(max_rounds):
            if len(rows) >= count:
                break
            params = {"itemID": vid, "count": min(max(count - len(rows), 10), 30)}
            resp = await api.make_request(
                url="https://www.tiktok.com/api/related/item_list/",
                params=params,
            )
            if not resp:
                break
            items = resp.get("itemList") or []
            if not items:
                break
            added_this_round = 0
            for item in items:
                item_id = str(item.get("id") or "")
                if item_id and item_id in seen_ids:
                    continue
                if item_id:
                    seen_ids.add(item_id)
                raw_items.append(item)
                rows.append(normalize_video_row(item))
                added_this_round += 1
                if len(rows) >= count:
                    break
            if added_this_round == 0 or not resp.get("hasMore", False):
                break

        return self._store_result(
            "video",
            "videos",
            f"相关视频_{vid}",
            rows,
            raw_items,
            meta={"video_id": vid},
        )

    async def user_action(
        self,
        raw_username: str,
        action: str,
        count: int = 20,
        cursor: int = 0,
    ) -> dict[str, Any]:
        api = await self.ensure_session()
        username = normalize_username(raw_username)
        user = api.user(username=username)

        if action == "info":
            data = await user.info()
            info = normalize_user_row(data)
            return self._store_result(
                "user",
                "info",
                f"用户资料_@{username}",
                [info],
                raw_items=[data],
                info=info,
                info_labels=USER_INFO_LABELS,
                meta={"action": "info", "username": username},
            )

        if action == "videos":
            rows: list[dict[str, Any]] = []
            raw_items: list[dict[str, Any]] = []
            async for video in user.videos(count=count, cursor=cursor):
                data = getattr(video, "as_dict", {}) or {}
                raw_items.append(data)
                rows.append(normalize_video_row(data))
                if len(rows) >= count:
                    break
            return self._store_result(
                "user",
                "videos",
                f"用户视频_@{username}",
                rows,
                raw_items,
                meta={"action": "videos", "username": username},
            )

        if action == "liked":
            rows = []
            raw_items = []
            async for video in user.liked(count=count, cursor=cursor):
                data = getattr(video, "as_dict", {}) or {}
                raw_items.append(data)
                rows.append(normalize_video_row(data))
                if len(rows) >= count:
                    break
            return self._store_result(
                "user",
                "videos",
                f"用户点赞视频_@{username}",
                rows,
                raw_items,
                meta={"action": "liked", "username": username},
            )

        if action == "playlists":
            rows = []
            raw_items = []
            async for playlist in user.playlists(count=count, cursor=cursor):
                data = getattr(playlist, "as_dict", {}) or {}
                raw_items.append(data)
                rows.append(normalize_playlist_row(data))
                if len(rows) >= count:
                    break
            return self._store_result(
                "user",
                "playlists",
                f"用户合集_@{username}",
                rows,
                raw_items,
                meta={"action": "playlists", "username": username},
            )

        raise ValueError(f"不支持的用户操作类型：{action}")

    async def get_video_comments(
        self, video_input: str, count: int = 30, cursor: int = 0
    ) -> dict[str, Any]:
        api = await self.ensure_session()
        vid, _ = await self._resolve_video_id_and_url(api, video_input)
        video = api.video(id=vid)
        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        async for comment in video.comments(count=count, cursor=cursor):
            data = getattr(comment, "as_dict", {}) or {}
            raw_items.append(data)
            rows.append(normalize_comment_row(data, video_id=vid))
            if len(rows) >= count:
                break
        return self._store_result(
            "comment",
            "comments",
            f"视频评论_{vid}",
            rows,
            raw_items,
            meta={"video_id": vid, "mode": "list"},
        )

    async def get_comment_replies(
        self, video_id: str, comment_id: str, count: int = 20, cursor: int = 0
    ) -> dict[str, Any]:
        """直接调用 reply 接口并正确传入视频 ID (item_id)，绕过上游 Comment.replies() 误传 author.user_id 的 bug。"""
        api = await self.ensure_session()
        vid, _ = await self._resolve_video_id_and_url(api, video_id)
        cid = comment_id.strip()
        if not cid:
            raise ValueError("请输入评论 ID")

        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        cur = cursor

        while len(rows) < count:
            params = {
                "count": min(max(count - len(rows), 10), 50),
                "cursor": cur,
                "item_id": vid,
                "comment_id": cid,
            }
            resp = await api.make_request(
                url="https://www.tiktok.com/api/comment/list/reply/",
                params=params,
            )
            if not resp:
                raise InvalidResponseException(resp, "TikTok returned an invalid response.")
            comments = resp.get("comments") or []
            if not comments:
                break
            for item in comments:
                raw_items.append(item)
                rows.append(normalize_comment_row(item, video_id=vid))
                if len(rows) >= count:
                    break
            if not resp.get("has_more", False):
                break
            next_cur = resp.get("cursor")
            if next_cur is None or next_cur == cur:
                break
            cur = next_cur

        return self._store_result(
            "comment",
            "comments",
            f"评论回复_{cid}",
            rows,
            raw_items,
            meta={"video_id": vid, "comment_id": cid, "mode": "replies"},
        )

    async def hashtag_action(
        self, raw_name: str, action: str, count: int = 20, cursor: int = 0
    ) -> dict[str, Any]:
        api = await self.ensure_session()
        tag_name = normalize_hashtag(raw_name)
        hashtag = api.hashtag(name=tag_name)

        if action == "info":
            data = await hashtag.info()
            info = normalize_hashtag_info(data)
            return self._store_result(
                "hashtag",
                "info",
                f"话题详情_#{tag_name}",
                [info],
                raw_items=[data],
                info=info,
                info_labels=HASHTAG_INFO_LABELS,
                meta={"action": "info", "name": tag_name},
            )

        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        async for video in hashtag.videos(count=count, cursor=cursor):
            data = getattr(video, "as_dict", {}) or {}
            raw_items.append(data)
            rows.append(normalize_video_row(data))
            if len(rows) >= count:
                break
        return self._store_result(
            "hashtag",
            "videos",
            f"话题视频_#{tag_name}",
            rows,
            raw_items,
            meta={"action": "videos", "name": tag_name},
        )

    async def sound_action(
        self, raw_sound: str, action: str, count: int = 20, cursor: int = 0
    ) -> dict[str, Any]:
        api = await self.ensure_session()
        sound_id = normalize_sound_id(raw_sound)
        sound = api.sound(id=sound_id)

        if action == "info":
            data = await sound.info()
            info = normalize_sound_info(data)
            return self._store_result(
                "sound",
                "info",
                f"音频详情_{sound_id}",
                [info],
                raw_items=[data],
                info=info,
                info_labels=SOUND_INFO_LABELS,
                meta={"action": "info", "sound_id": sound_id},
            )

        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        async for video in sound.videos(count=count, cursor=cursor):
            data = getattr(video, "as_dict", {}) or {}
            raw_items.append(data)
            rows.append(normalize_video_row(data))
            if len(rows) >= count:
                break
        return self._store_result(
            "sound",
            "videos",
            f"音频视频_{sound_id}",
            rows,
            raw_items,
            meta={"action": "videos", "sound_id": sound_id},
        )

    async def playlist_action(
        self, raw_playlist: str, action: str, count: int = 20, cursor: int = 0
    ) -> dict[str, Any]:
        api = await self.ensure_session()
        playlist_id = normalize_playlist_id(raw_playlist)
        playlist = api.playlist(id=playlist_id)

        if action == "info":
            data = await playlist.info()
            info = normalize_playlist_row(data)
            return self._store_result(
                "playlist",
                "info",
                f"合集详情_{playlist_id}",
                [info],
                raw_items=[data],
                info=info,
                info_labels={
                    "playlist_id": "合集 ID",
                    "name": "合集名称",
                    "video_count": "视频数量",
                    "creator_username": "创建者",
                    "url": "合集链接",
                    "cover_url": "封面链接",
                },
                meta={"action": "info", "playlist_id": playlist_id},
            )

        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        async for video in playlist.videos(count=count, cursor=cursor):
            data = getattr(video, "as_dict", {}) or {}
            raw_items.append(data)
            rows.append(normalize_video_row(data))
            if len(rows) >= count:
                break
        return self._store_result(
            "playlist",
            "videos",
            f"合集视频_{playlist_id}",
            rows,
            raw_items,
            meta={"action": "videos", "playlist_id": playlist_id},
        )

    async def search(
        self, keyword: str, target: str = "users", count: int = 20, cursor: int = 0
    ) -> dict[str, Any]:
        api = await self.ensure_session()
        kw = keyword.strip()
        if not kw:
            raise ValueError("请输入搜索关键词")

        if target == "users":
            rows: list[dict[str, Any]] = []
            async for user in api.search.users(kw, count=count, cursor=cursor):
                rows.append(
                    {
                        "user_id": str(getattr(user, "user_id", "") or ""),
                        "username": str(getattr(user, "username", "") or ""),
                        "nickname": str(getattr(user, "username", "") or ""),
                        "sec_uid": str(getattr(user, "sec_uid", "") or ""),
                        "signature": "",
                        "verified": False,
                        "follower_count": 0,
                        "following_count": 0,
                        "heart_count": 0,
                        "video_count": 0,
                        "avatar_url": "",
                        "profile_url": (
                            f"https://www.tiktok.com/@{user.username}"
                            if getattr(user, "username", None)
                            else ""
                        ),
                    }
                )
                if len(rows) >= count:
                    break
            return self._store_result(
                "search",
                "users",
                f"搜索用户_{kw}",
                rows,
                meta={"keyword": kw, "target": "users"},
            )

        if target == "videos":
            rows = []
            raw_items: list[dict[str, Any]] = []
            cur = cursor
            max_rounds = 10
            for _ in range(max_rounds):
                if len(rows) >= count:
                    break
                params = {
                    "keyword": kw,
                    "count": min(max(count - len(rows), 10), 20),
                    "cursor": cur,
                    "source": "search_video",
                }
                resp = await api.make_request(
                    url="https://www.tiktok.com/api/search/item/full/",
                    params=params,
                )
                if not resp:
                    raise InvalidResponseException(resp, "TikTok returned an invalid response.")
                items = resp.get("item_list") or []
                if not items:
                    break
                for item in items:
                    raw_items.append(item)
                    rows.append(normalize_video_row(item))
                    if len(rows) >= count:
                        break
                if not resp.get("has_more", False):
                    break
                next_cur = resp.get("cursor")
                if next_cur is None or next_cur == cur:
                    break
                cur = next_cur
            return self._store_result(
                "search",
                "videos",
                f"搜索视频_{kw}",
                rows,
                raw_items,
                meta={"keyword": kw, "target": "videos"},
            )

        raise ValueError(f"不支持的搜索类型：{target}")

    # -------------------- 批量视频 MP4 下载任务 --------------------

    def start_video_download_task(
        self, result_id: str, selected_indices: Optional[list[int]] = None
    ) -> dict[str, Any]:
        entry = self.get_cached_result(result_id)
        if entry.get("data_type") != "videos":
            raise ValueError("当前结果不是视频列表，无法批量下载 MP4")

        rows: list[dict[str, Any]] = entry.get("rows") or []
        raw_items: list[dict[str, Any]] = entry.get("raw_items") or []
        if selected_indices is not None:
            targets = [
                (rows[i], raw_items[i] if i < len(raw_items) else {})
                for i in selected_indices
                if 0 <= i < len(rows)
            ]
        else:
            targets = [
                (rows[i], raw_items[i] if i < len(raw_items) else {})
                for i in range(len(rows))
            ]

        if not targets:
            raise ValueError("没有可下载的视频，请先勾选至少一条视频")

        output_dir = self.config_store.ensure_download_dir()
        task_id = uuid.uuid4().hex[:12]
        task_state: dict[str, Any] = {
            "task_id": task_id,
            "kind": "video_download",
            "status": "running",
            "total": len(targets),
            "completed": 0,
            "succeeded": 0,
            "failed": 0,
            "current_item": "准备下载...",
            "output_dir": str(output_dir),
            "files": [],
            "errors": [],
            "logs": [],
        }
        self.tasks[task_id] = task_state
        asyncio.create_task(self._run_video_downloads(task_state, targets, output_dir))
        return task_state

    async def _run_video_downloads(
        self,
        task_state: dict[str, Any],
        targets: list[tuple[dict[str, Any], dict[str, Any]]],
        output_dir: Path,
    ) -> None:
        try:
            api = await self.ensure_session()
            _, session = await api._get_valid_session_index()
            cookies = await api.get_session_cookies(session)
            base_headers = dict(session.headers or {})
            base_headers["referer"] = "https://www.tiktok.com/"
            base_headers["accept-encoding"] = "identity;q=1, *;q=0"
            httpx_proxy = self.config_store.to_httpx_proxy()
            req_proxy = self.config_store.to_requests_proxy()
        except Exception as exc:
            task_state["status"] = "failed"
            task_state["current_item"] = "初始化会话失败"
            msg = format_tiktok_error(exc)
            task_state["errors"].append(msg)
            task_state["logs"].append(msg)
            return

        async with httpx.AsyncClient(
            proxy=httpx_proxy, follow_redirects=True, timeout=60.0
        ) as client:
            for row, _raw in targets:
                vid = row.get("id") or "unknown"
                author = _safe_file_segment(row.get("author_username") or "tiktok", 24)
                short_desc = _safe_file_segment(row.get("desc") or "", 30)
                filename = f"{author}_{vid}_{short_desc}.mp4" if short_desc else f"{author}_{vid}.mp4"
                dest = output_dir / filename
                task_state["current_item"] = filename

                download_url = row.get("download_addr") or row.get("play_addr") or ""
                if not download_url and row.get("url"):
                    try:
                        v = api.video(id=vid)
                        v.url = row["url"]
                        refreshed = await v.info(proxy=req_proxy)
                        refreshed_row = normalize_video_row(refreshed)
                        download_url = refreshed_row.get("download_addr") or refreshed_row.get("play_addr") or ""
                    except Exception as exc:
                        logger.warning("刷新视频 %s 下载地址失败: %s", vid, exc)

                if not download_url:
                    task_state["failed"] += 1
                    task_state["completed"] += 1
                    err = f"{vid}：未获取到可用的视频流地址"
                    task_state["errors"].append(err)
                    task_state["logs"].append(f"失败 - {err}")
                    continue

                try:
                    headers = dict(base_headers)
                    headers["range"] = "bytes=0-"
                    total_bytes = 0
                    async with client.stream(
                        "GET", download_url, headers=headers, cookies=cookies
                    ) as resp:
                        if resp.status_code not in (200, 206):
                            raise RuntimeError(f"HTTP {resp.status_code}")
                        with dest.open("wb") as fh:
                            async for chunk in resp.aiter_bytes():
                                if chunk:
                                    fh.write(chunk)
                                    total_bytes += len(chunk)
                    if total_bytes == 0:
                        if dest.exists():
                            dest.unlink()
                        raise RuntimeError("下载内容为空")
                    task_state["succeeded"] += 1
                    task_state["files"].append(str(dest))
                    task_state["logs"].append(
                        f"成功 - {filename} ({total_bytes / (1024 * 1024):.2f} MB)"
                    )
                except Exception as exc:
                    if dest.exists() and dest.stat().st_size == 0:
                        try:
                            dest.unlink()
                        except OSError:
                            pass
                    task_state["failed"] += 1
                    err = f"{vid}：{exc}"
                    task_state["errors"].append(err)
                    task_state["logs"].append(f"失败 - {err}")
                finally:
                    task_state["completed"] += 1

        task_state["status"] = "completed"
        task_state["current_item"] = (
            f"下载完成：成功 {task_state['succeeded']} / 失败 {task_state['failed']}"
        )

    # -------------------- Playwright Chromium 安装任务 --------------------

    def start_browser_install_task(self) -> dict[str, Any]:
        task_id = uuid.uuid4().hex[:12]
        task_state: dict[str, Any] = {
            "task_id": task_id,
            "kind": "browser_install",
            "status": "running",
            "current_item": "正在准备安装...",
            "logs": [],
            "errors": [],
        }
        self.tasks[task_id] = task_state
        asyncio.create_task(self._run_browser_install(task_state))
        return task_state

    async def _run_browser_install(self, task_state: dict[str, Any]) -> None:
        def on_progress(line: str):
            task_state["current_item"] = line
            task_state["logs"].append(line)
            if len(task_state["logs"]) > 200:
                task_state["logs"] = task_state["logs"][-200:]

        ok, msg = await install_playwright_chromium(progress_cb=on_progress)
        task_state["status"] = "completed" if ok else "failed"
        task_state["current_item"] = msg
        if not ok:
            task_state["errors"].append(msg)

    # -------------------- 一键获取 ms_token 向导 --------------------

    def get_token_capture_status(self) -> dict[str, Any]:
        return dict(self._capture_state)

    async def start_token_capture(self) -> dict[str, Any]:
        async with self._capture_lock:
            await self._cleanup_capture_unlocked()
            self._capture_state = {
                "active": True,
                "status": "waiting",
                "message": "正在打开浏览器，请在弹出的 TikTok 窗口中等待加载（如有验证码请手动完成）...",
                "token_preview": "",
            }

            settings = self.config_store.settings
            executable_path = settings.browser_executable_path.strip() or None
            if not executable_path:
                browser_info = detect_available_browsers("")
                if browser_info["ready"]:
                    executable_path = browser_info["recommended_path"]
            proxy = self.config_store.to_playwright_proxy()

            try:
                pw = await async_playwright().start()
                browser = await pw.chromium.launch(
                    headless=False,
                    executable_path=executable_path,
                    proxy=proxy,
                )
                context = await browser.new_context()
                page = await context.new_page()
                self._capture_pw = pw
                self._capture_browser = browser
                self._capture_context = context

                await page.goto("https://www.tiktok.com", wait_until="domcontentloaded", timeout=45000)
                self._capture_state["message"] = "浏览器已打开，正在自动监听 msToken..."
                self._capture_task = asyncio.create_task(self._poll_ms_token())
                return dict(self._capture_state)
            except Exception as exc:
                msg = f"无法打开浏览器窗口：{exc}"
                self._capture_state = {
                    "active": False,
                    "status": "error",
                    "message": msg,
                    "token_preview": "",
                }
                await self._cleanup_capture_unlocked()
                raise RuntimeError(msg) from exc

    async def _poll_ms_token(self) -> None:
        try:
            for _ in range(120):  # 最多监听 3 分钟
                if not self._capture_context:
                    return
                cookies = await self._capture_context.cookies()
                for c in cookies:
                    if c.get("name") == "msToken" and c.get("value"):
                        token = str(c["value"])
                        self.config_store.update(ms_token=token)
                        preview = f"{token[:10]}...{token[-6:]}" if len(token) > 20 else token
                        self._capture_state = {
                            "active": False,
                            "status": "captured",
                            "message": "已自动提取并保存 msToken！下次查询将自动使用该凭证。",
                            "token_preview": preview,
                        }
                        # 关闭并重建会话以便新 token 生效
                        await self.disconnect()
                        await self._cleanup_capture_unlocked(skip_task_cancel=True)
                        return
                await asyncio.sleep(1.5)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            self._capture_state = {
                "active": False,
                "status": "error",
                "message": f"监听凭证失败：{exc}",
                "token_preview": "",
            }
            await self._cleanup_capture_unlocked(skip_task_cancel=True)

    async def finish_token_capture(self) -> dict[str, Any]:
        async with self._capture_lock:
            if self._capture_context is not None:
                try:
                    cookies = await self._capture_context.cookies()
                    for c in cookies:
                        if c.get("name") == "msToken" and c.get("value"):
                            token = str(c["value"])
                            self.config_store.update(ms_token=token)
                            preview = f"{token[:10]}...{token[-6:]}" if len(token) > 20 else token
                            self._capture_state = {
                                "active": False,
                                "status": "captured",
                                "message": "已成功提取并保存 msToken！",
                                "token_preview": preview,
                            }
                            await self._cleanup_capture_unlocked()
                            await self.disconnect()
                            return dict(self._capture_state)
                except Exception as exc:
                    self._capture_state = {
                        "active": False,
                        "status": "error",
                        "message": f"提取凭证失败：{exc}",
                        "token_preview": "",
                    }
                    await self._cleanup_capture_unlocked()
                    return dict(self._capture_state)

            if self._capture_state.get("status") != "captured":
                self._capture_state = {
                    "active": False,
                    "status": "error",
                    "message": "暂未在浏览器中找到 msToken，请先等待页面加载完毕或滑动几下视频后重试。",
                    "token_preview": "",
                }
            await self._cleanup_capture_unlocked()
            return dict(self._capture_state)

    async def cancel_token_capture(self) -> dict[str, Any]:
        async with self._capture_lock:
            await self._cleanup_capture_unlocked()
            self._capture_state = {
                "active": False,
                "status": "cancelled",
                "message": "已取消获取凭证。",
                "token_preview": "",
            }
            return dict(self._capture_state)

    async def _cleanup_capture_unlocked(self, skip_task_cancel: bool = False) -> None:
        if not skip_task_cancel and self._capture_task and not self._capture_task.done():
            self._capture_task.cancel()
            try:
                await self._capture_task
            except (asyncio.CancelledError, Exception):
                pass
        self._capture_task = None

        for obj, method in [
            (self._capture_context, "close"),
            (self._capture_browser, "close"),
            (self._capture_pw, "stop"),
        ]:
            if obj is not None:
                try:
                    await getattr(obj, method)()
                except Exception:
                    pass
        self._capture_context = None
        self._capture_browser = None
        self._capture_pw = None

    async def shutdown(self) -> None:
        await self.cancel_token_capture()
        await self.disconnect()
