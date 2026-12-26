from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

import httpx
from playwright.async_api import async_playwright

from TikTokApi.exceptions import (
    CaptchaException,
    EmptyResponseException,
    InvalidJSONException,
    InvalidResponseException,
    NotFoundException,
    SoundRemovedException,
    TikTokException,
)
from TikTokApi.stealth import stealth_async

from .browser_utils import (
    detect_available_browsers,
    ensure_playwright_browsers_env,
    install_playwright_chromium,
)
from .config import ConfigStore, get_storage_state_path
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

    if host.startswith(("vm.", "vt.")) or "/t/" in (parsed.path or ""):
        return None, url

    raise ValueError(f"无法从链接中提取视频 ID：{text}")


def _safe_file_segment(text: str, max_len: int = 40) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", text or "").strip(" ._")
    return cleaned[:max_len] or "video"


def format_tiktok_error(exc: Exception) -> str:
    """将 TikTok 异常映射为对小白友好的中文提示。"""
    if isinstance(exc, ValueError):
        return str(exc)
    if isinstance(exc, CaptchaException):
        return "TikTok 触发了人机验证码。请点击右上角「一键获取凭证」，在弹出的浏览器窗口中完成验证并保存凭证后重试。"
    if isinstance(exc, EmptyResponseException):
        code_hint = f"（HTTP {exc.error_code}）" if getattr(exc, "error_code", None) else ""
        return (
            f"TikTok 返回了空响应{code_hint}（可能触发风控拦截）。建议：\n"
            "1. 在「系统设置」中关闭「后台无头模式」，保存后重试（可大幅减少 403/空响应）；\n"
            "2. 点击右上角「一键获取凭证」，在浏览器中完成验证（必要时可登录账号）并点击「保存凭证并关闭」；\n"
            "3. 确认代理地址可用且延迟正常。"
        )
    if isinstance(exc, InvalidJSONException):
        return "TikTok 返回了非 JSON 内容（常见于网络被拦截或需要验证）。请检查代理设置并尝试重新获取凭证。"
    if isinstance(exc, SoundRemovedException):
        return "该音频已被 TikTok 下架或移除，无法获取信息。"
    if isinstance(exc, NotFoundException):
        return "未找到对应内容，请检查输入的用户名、ID 或链接是否正确。"
    if isinstance(exc, InvalidResponseException):
        msg = exc.message or "TikTok 返回了异常或无法识别的数据结构"
        if "403" in msg or exc.error_code == 403:
            return (
                "TikTok 拒绝了本次请求（HTTP 403）。建议：\n"
                "1. 在「系统设置」中关闭「后台无头模式」；\n"
                "2. 点击右上角「一键获取凭证」刷新 Cookie/登录态后重试。"
            )
        return f"{msg}（该内容可能为私密、已删除、需要登录或被风控拦截）。"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "请求超时，请检查网络连接或代理配置后重试。"
    if isinstance(exc, TikTokException):
        return f"TikTok 请求失败：{exc.message}"
    msg = str(exc)
    if msg.startswith(("操作失败：", "TikTok ", "请求超时", "未找到", "该音频")):
        return msg
    return f"操作失败：{msg}"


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
    """封装 Playwright 浏览器会话、8 大业务模块（干净页内 fetch + SSR 兜底）、完整凭证存储与批量下载。"""

    def __init__(self, config_store: ConfigStore, storage_state_path: Optional[Path] = None):
        self.config_store = config_store
        self._storage_state_path = storage_state_path or get_storage_state_path()

        self._session_lock = asyncio.Lock()
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._session_connected = False
        self._last_error: str = ""
        self._cached_explore_items: list[dict[str, Any]] = []

        # 最近查询结果缓存（FIFO，最多保留 50 条）
        self.results_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()

        # 后台任务状态（下载视频 / 安装 Chromium）
        self.tasks: dict[str, dict[str, Any]] = {}

        # 一键获取凭证辅助浏览器状态
        self._capture_lock = asyncio.Lock()
        self._capture_state: dict[str, Any] = {
            "active": False,
            "status": "idle",  # idle | waiting | ready | captured | cancelled | error
            "message": "",
            "token_preview": "",
        }
        self._capture_pw = None
        self._capture_browser = None
        self._capture_context = None
        self._capture_task: Optional[asyncio.Task] = None

    @property
    def is_connected(self) -> bool:
        if not self._session_connected or self._page is None:
            return False
        try:
            _ = self._page.url
            return not self._page.is_closed()
        except Exception:
            return False

    def get_status(self) -> dict[str, Any]:
        browser_info = detect_available_browsers(self.config_store.settings.browser_executable_path)
        return {
            "connected": self.is_connected,
            "session_count": 1 if self.is_connected else 0,
            "has_ms_token": bool(self.config_store.settings.ms_token.strip()),
            "has_storage_state": self._storage_state_path.exists(),
            "proxy_enabled": self.config_store.settings.proxy_enabled,
            "last_error": self._last_error,
            "browser": browser_info,
        }

    # -------------------- 浏览器启动参数辅助 --------------------

    def _resolve_browser_launch(self) -> tuple[str, Optional[str]]:
        """返回 (browser_type, executable_path)。始终显式传入已检测到的可执行路径，兼容 PyInstaller 打包环境。"""
        settings = self.config_store.settings
        browser_type = settings.browser if settings.browser in ("chromium", "firefox", "webkit") else "chromium"
        custom = settings.browser_executable_path.strip()
        if custom and Path(custom).is_file():
            return browser_type, custom
        if browser_type == "chromium":
            info = detect_available_browsers("")
            if info["ready"] and info.get("recommended_path"):
                return browser_type, info["recommended_path"]
        return browser_type, None

    async def _save_storage_state(self, context=None) -> None:
        ctx = context or self._context
        if ctx is None:
            return
        try:
            self._storage_state_path.parent.mkdir(parents=True, exist_ok=True)
            await ctx.storage_state(path=str(self._storage_state_path))
        except Exception as exc:
            logger.debug("保存 storage_state 失败: %s", exc)

    async def clear_storage_state(self) -> None:
        await self.disconnect()
        if self._storage_state_path.exists():
            try:
                self._storage_state_path.unlink()
            except OSError as exc:
                logger.warning("删除 storage_state 失败: %s", exc)
        self.config_store.update(ms_token="")

    # -------------------- 会话管理 --------------------

    async def ensure_browser_session(self):
        async with self._session_lock:
            if self.is_connected:
                return self._page
            await self._disconnect_unlocked()

            settings = self.config_store.settings
            browser_type, executable_path = self._resolve_browser_launch()
            proxy = self.config_store.to_playwright_proxy()

            try:
                ensure_playwright_browsers_env()
                pw = await async_playwright().start()
                launcher = getattr(pw, browser_type)
                launch_kwargs: dict[str, Any] = {}
                if executable_path:
                    launch_kwargs["executable_path"] = executable_path
                if proxy:
                    launch_kwargs["proxy"] = proxy

                if browser_type == "chromium" and settings.headless:
                    launch_kwargs["headless"] = False
                    launch_kwargs["args"] = ["--headless=new"]
                else:
                    launch_kwargs["headless"] = settings.headless

                browser = await launcher.launch(**launch_kwargs)

                context_kwargs: dict[str, Any] = {}
                if self._storage_state_path.exists():
                    try:
                        context_kwargs["storage_state"] = str(self._storage_state_path)
                    except Exception:
                        pass

                context = await browser.new_context(**context_kwargs)

                # 若设置中有 msToken 且当前 Cookie 尚未包含，则补注入
                ms_token = settings.ms_token.strip()
                if ms_token:
                    existing = await context.cookies("https://www.tiktok.com")
                    if not any(c.get("name") == "msToken" and c.get("value") for c in existing):
                        await context.add_cookies(
                            [
                                {
                                    "name": "msToken",
                                    "value": ms_token,
                                    "domain": ".tiktok.com",
                                    "path": "/",
                                }
                            ]
                        )

                page = await context.new_page()
                page.set_default_navigation_timeout(45000)
                await stealth_async(page)

                captured_explore: list[dict[str, Any]] = []

                async def _on_init_response(resp):
                    if "/api/explore/item_list/" in resp.url:
                        try:
                            data = await resp.json()
                            if isinstance(data, dict):
                                captured_explore.extend(data.get("itemList") or [])
                        except Exception:
                            pass

                page.on("response", _on_init_response)
                try:
                    await page.goto("https://www.tiktok.com/explore", wait_until="domcontentloaded", timeout=45000)
                    try:
                        await page.wait_for_load_state("networkidle", timeout=10000)
                    except Exception:
                        pass
                    if settings.sleep_after > 0:
                        await asyncio.sleep(min(settings.sleep_after, 5))
                finally:
                    try:
                        page.remove_listener("response", _on_init_response)
                    except Exception:
                        pass

                self._pw = pw
                self._browser = browser
                self._context = context
                self._page = page
                self._session_connected = True
                self._cached_explore_items = captured_explore
                self._last_error = ""

                # 顺手更新最新的 msToken 与 storage_state
                cookies = await context.cookies("https://www.tiktok.com")
                for c in cookies:
                    if c.get("name") == "msToken" and c.get("value"):
                        self.config_store.update(ms_token=str(c["value"]))
                        break
                await self._save_storage_state(context)
                return page
            except Exception as exc:
                self._last_error = format_tiktok_error(exc)
                await self._disconnect_unlocked()
                raise RuntimeError(self._last_error) from exc

    async def ensure_session(self):
        """兼容旧调用入口的会话连接方法。"""
        return await self.ensure_browser_session()

    async def disconnect(self) -> None:
        async with self._session_lock:
            await self._disconnect_unlocked()

    async def _disconnect_unlocked(self) -> None:
        self._session_connected = False
        self._cached_explore_items = []
        for obj, method in [
            (self._page, "close"),
            (self._context, "close"),
            (self._browser, "close"),
            (self._pw, "stop"),
        ]:
            if obj is not None:
                try:
                    await getattr(obj, method)()
                except Exception as exc:
                    logger.debug("释放浏览器资源警告: %s", exc)
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None

    # -------------------- 核心采集原语（干净页内 fetch + SSR 页面捕获） --------------------

    async def _page_fetch_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        """在 TikTok 页面内发起干净 GET fetch，由页面拦截器自动附加 X-Dynosaur 等最新签名。"""
        page = await self.ensure_browser_session()
        if "tiktok.com" not in (page.url or ""):
            await page.goto("https://www.tiktok.com/explore", wait_until="domcontentloaded", timeout=45000)
            await asyncio.sleep(1.5)

        clean_params = {"aid": "1988"}
        for k, v in params.items():
            if v is not None:
                clean_params[k] = v

        full_url = f"{url}?{urlencode(clean_params, safe='=', quote_via=quote)}"
        res = await page.evaluate(
            """async (u) => {
                try {
                    const r = await fetch(u, { method: "GET", credentials: "include" });
                    const t = await r.text();
                    return { ok: true, status: r.status, text: t };
                } catch (e) {
                    return { ok: false, status: 0, error: String(e) };
                }
            }""",
            full_url,
        )

        if not res.get("ok"):
            raise InvalidResponseException(res, f"页内请求失败：{res.get('error', 'unknown')}")

        status = int(res.get("status") or 0)
        text = res.get("text") or ""

        if not text.strip():
            raise EmptyResponseException(
                text,
                f"TikTok 返回了空响应 (HTTP {status})",
                error_code=status,
            )

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise InvalidJSONException(
                text[:200],
                f"TikTok 返回了非 JSON 响应 (HTTP {status})",
                error_code=status,
            ) from exc

        if not isinstance(data, dict):
            raise InvalidResponseException(data, "TikTok 返回了非对象格式 JSON", error_code=status)

        return data

    async def _goto_and_extract(
        self,
        page_url: str,
        api_url_substrings: Optional[list[str]] = None,
    ) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
        """导航到目标 TikTok 页面，捕获页面自带的 /api/... JSON 响应并提取 SSR __DEFAULT_SCOPE__。"""
        page = await self.ensure_browser_session()
        captured: dict[str, list[dict[str, Any]]] = {
            sub: [] for sub in (api_url_substrings or [])
        }
        pending_tasks: list[asyncio.Task] = []

        async def _capture(resp):
            for sub in api_url_substrings or []:
                if sub in resp.url:
                    try:
                        data = await resp.json()
                        if isinstance(data, dict):
                            captured[sub].append(data)
                    except Exception:
                        pass

        def _on_response(resp):
            if api_url_substrings and any(sub in resp.url for sub in api_url_substrings):
                pending_tasks.append(asyncio.create_task(_capture(resp)))

        if api_url_substrings:
            page.on("response", _on_response)

        try:
            await page.goto(page_url, wait_until="domcontentloaded", timeout=45000)
            try:
                await page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass
            await asyncio.sleep(2.0)
            if pending_tasks:
                await asyncio.gather(*pending_tasks, return_exceptions=True)

            # 部分页面（如 /@username 的 post/item_list）首次进入可能返回 200 空体，
            # 自动 reload 一次往往即可拿到完整数据（同时避免重复 reload 没有监听 API 的页面）。
            if api_url_substrings and not any(captured.get(sub) for sub in api_url_substrings):
                pending_tasks.clear()
                try:
                    await page.mouse.wheel(0, 500)
                except Exception:
                    pass
                await page.reload(wait_until="domcontentloaded", timeout=45000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=10000)
                except Exception:
                    pass
                await asyncio.sleep(2.5)
                if pending_tasks:
                    await asyncio.gather(*pending_tasks, return_exceptions=True)

            ssr_data = await page.evaluate(
                """() => {
                    const uni = document.getElementById("__UNIVERSAL_DATA_FOR_REHYDRATION__");
                    if (uni && uni.textContent) {
                        try {
                            const j = JSON.parse(uni.textContent);
                            return { type: "universal", data: j.__DEFAULT_SCOPE__ || {} };
                        } catch (_) {}
                    }
                    const sigi = document.getElementById("SIGI_STATE");
                    if (sigi && sigi.textContent) {
                        try {
                            const j = JSON.parse(sigi.textContent);
                            return { type: "sigi", data: j };
                        } catch (_) {}
                    }
                    return { type: "none", data: {} };
                }"""
            )
            await self._save_storage_state()
            scope = ssr_data.get("data") if isinstance(ssr_data, dict) else {}
            if isinstance(scope, dict) and ssr_data.get("type") == "sigi":
                scope = {"__sigi__": scope}
            return scope or {}, captured
        finally:
            if api_url_substrings:
                try:
                    page.remove_listener("response", _on_response)
                except Exception:
                    pass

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
        return {k: v for k, v in entry.items() if k != "raw_items"}

    def get_cached_result(self, result_id: str) -> dict[str, Any]:
        entry = self.results_cache.get(result_id)
        if not entry:
            raise KeyError("查询结果已过期或不存在，请重新执行一次查询")
        return entry

    # -------------------- 辅助：短链接解析 --------------------

    async def _resolve_video_id_and_url(self, raw: str) -> tuple[str, str]:
        vid, url = parse_video_input(raw)
        if vid and url:
            return vid, url
        assert url is not None
        proxy = self.config_store.to_httpx_proxy()
        async with httpx.AsyncClient(proxy=proxy, follow_redirects=True, timeout=15.0) as client:
            resp = await client.get(url)
            final_url = str(resp.url)
        match = re.search(r"/(?:video|photo)/(\d+)", final_url)
        if not match:
            raise ValueError(f"无法从短链接解析视频 ID：{raw} -> {final_url}")
        return match.group(1), final_url

    # -------------------- 8 大业务模块 --------------------

    async def get_trending_videos(self, count: int = 20) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        last_err: Optional[Exception] = None

        def _append_items(items: list[dict[str, Any]]) -> int:
            added = 0
            for item in items:
                item_id = str(item.get("id") or "")
                if item_id and item_id in seen_ids:
                    continue
                if item_id:
                    seen_ids.add(item_id)
                raw_items.append(item)
                rows.append(normalize_video_row(item))
                added += 1
                if len(rows) >= count:
                    break
            return added

        # 主路径：干净页内 fetch 推荐流
        for _ in range(max(1, (count + 9) // 10 + 3)):
            if len(rows) >= count:
                break
            try:
                resp = await self._page_fetch_json(
                    "https://www.tiktok.com/api/recommend/item_list/",
                    {"from_page": "fyp", "count": min(max(count - len(rows), 5), 30)},
                )
                items = resp.get("itemList") or []
                if not items or _append_items(items) == 0:
                    break
                if not resp.get("hasMore", False):
                    break
            except Exception as exc:
                last_err = exc
                break

        # 兜底路径：直接从 /explore 页面捕获 /api/explore/item_list/
        if not rows:
            if self._cached_explore_items:
                _append_items(self._cached_explore_items)
            if len(rows) < count:
                _, captured = await self._goto_and_extract(
                    "https://www.tiktok.com/explore",
                    ["/api/explore/item_list/"],
                )
                for resp in captured.get("/api/explore/item_list/", []):
                    _append_items(resp.get("itemList") or [])
                    if len(rows) >= count:
                        break

        if not rows and last_err is not None:
            raise last_err

        return self._store_result("trending", "videos", "热门趋势视频", rows, raw_items)

    async def get_video_info(self, inputs: list[str]) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        errors: list[str] = []

        for raw in inputs:
            item = raw.strip()
            if not item:
                continue
            try:
                vid, url = await self._resolve_video_id_and_url(item)
                scope, _ = await self._goto_and_extract(url)
                video_info = None
                if "webapp.video-detail" in scope:
                    vd = scope.get("webapp.video-detail") or {}
                    if vd.get("statusCode", 0) == 0:
                        video_info = (vd.get("itemInfo") or {}).get("itemStruct")
                elif "__sigi__" in scope:
                    video_info = (scope["__sigi__"].get("ItemModule") or {}).get(vid)

                if not video_info:
                    raise InvalidResponseException(scope, "未能在视频页面解析到视频详情数据")
                raw_items.append(video_info)
                rows.append(normalize_video_row(video_info))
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
        vid, url = await self._resolve_video_id_and_url(video_input)
        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        last_err: Optional[Exception] = None

        def _append(items: list[dict[str, Any]]) -> int:
            added = 0
            for item in items:
                item_id = str(item.get("id") or "")
                if item_id and item_id in seen_ids:
                    continue
                if item_id:
                    seen_ids.add(item_id)
                raw_items.append(item)
                rows.append(normalize_video_row(item))
                added += 1
                if len(rows) >= count:
                    break
            return added

        try:
            resp = await self._page_fetch_json(
                "https://www.tiktok.com/api/related/item_list/",
                {"itemID": vid, "count": min(max(count, 10), 30)},
            )
            _append(resp.get("itemList") or [])
        except Exception as exc:
            last_err = exc

        if not rows:
            _, captured = await self._goto_and_extract(url, ["/api/related/item_list/"])
            for resp in captured.get("/api/related/item_list/", []):
                _append(resp.get("itemList") or [])
                if len(rows) >= count:
                    break

        if not rows and last_err is not None:
            raise last_err

        return self._store_result(
            "video",
            "videos",
            f"相关视频_{vid}",
            rows,
            raw_items,
            meta={"video_id": vid},
        )

    async def _fetch_user_detail_ssr(
        self,
        username: str,
        api_substrings: Optional[list[str]] = None,
    ) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
        scope, captured = await self._goto_and_extract(
            f"https://www.tiktok.com/@{username}",
            api_url_substrings=api_substrings,
        )
        detail = scope.get("webapp.user-detail")
        if isinstance(detail, dict) and detail.get("userInfo"):
            return detail, captured

        # 兜底：页内 fetch user/detail
        resp = await self._page_fetch_json(
            "https://www.tiktok.com/api/user/detail/",
            {"uniqueId": username, "secUid": ""},
        )
        return resp, captured

    async def user_action(
        self,
        raw_username: str,
        action: str,
        count: int = 20,
        cursor: int = 0,
    ) -> dict[str, Any]:
        username = normalize_username(raw_username)

        if action == "info":
            data, _ = await self._fetch_user_detail_ssr(username)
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
            detail, captured = await self._fetch_user_detail_ssr(
                username, api_substrings=["/api/post/item_list/"]
            )
            user_info = normalize_user_row(detail)
            sec_uid = user_info.get("sec_uid") or ""

            rows: list[dict[str, Any]] = []
            raw_items: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            next_cursor = cursor
            has_more = True

            def _add_videos(items: list[dict[str, Any]]) -> None:
                for it in items:
                    vid = str(it.get("id") or "")
                    if vid and vid in seen_ids:
                        continue
                    if vid:
                        seen_ids.add(vid)
                    raw_items.append(it)
                    rows.append(normalize_video_row(it))
                    if len(rows) >= count:
                        break

            # 先读取页面自己请求捕获到的第一批数据（仅在 cursor=0 时直接使用）
            if cursor == 0:
                for resp in captured.get("/api/post/item_list/", []):
                    _add_videos(resp.get("itemList") or [])
                    has_more = bool(resp.get("hasMore", False))
                    if resp.get("cursor") is not None:
                        next_cursor = resp.get("cursor")
                    if len(rows) >= count:
                        break

            # 若仍需更多数据或指定了 cursor，继续用干净页内 fetch 翻页
            while len(rows) < count and has_more and sec_uid:
                try:
                    resp = await self._page_fetch_json(
                        "https://www.tiktok.com/api/post/item_list/",
                        {"secUid": sec_uid, "count": 30, "cursor": next_cursor},
                    )
                except Exception:
                    if rows:
                        break
                    raise
                items = resp.get("itemList") or []
                if not items:
                    break
                before = len(rows)
                _add_videos(items)
                has_more = bool(resp.get("hasMore", False))
                new_cur = resp.get("cursor")
                if new_cur is None or new_cur == next_cursor or len(rows) == before:
                    break
                next_cursor = new_cur

            return self._store_result(
                "user",
                "videos",
                f"用户视频_@{username}",
                rows,
                raw_items,
                meta={"action": "videos", "username": username},
            )

        if action == "playlists":
            detail, captured = await self._fetch_user_detail_ssr(
                username, api_substrings=["/api/user/playlist/"]
            )
            sec_uid = normalize_user_row(detail).get("sec_uid") or ""
            rows = []
            raw_items = []
            seen_ids: set[str] = set()
            next_cursor = cursor
            has_more = True

            def _add_playlists(items: list[dict[str, Any]]) -> None:
                for it in items:
                    pid = str(it.get("id") or it.get("mixId") or "")
                    if pid and pid in seen_ids:
                        continue
                    if pid:
                        seen_ids.add(pid)
                    raw_items.append(it)
                    rows.append(normalize_playlist_row(it))
                    if len(rows) >= count:
                        break

            if cursor == 0:
                for resp in captured.get("/api/user/playlist/", []):
                    _add_playlists(resp.get("playList") or [])
                    has_more = bool(resp.get("hasMore", False))
                    if resp.get("cursor") is not None:
                        next_cursor = resp.get("cursor")
                    if len(rows) >= count:
                        break

            while len(rows) < count and has_more and sec_uid:
                try:
                    resp = await self._page_fetch_json(
                        "https://www.tiktok.com/api/user/playlist/",
                        {"secUid": sec_uid, "count": min(count, 30), "cursor": next_cursor},
                    )
                except Exception:
                    if rows:
                        break
                    raise
                items = resp.get("playList") or []
                if not items:
                    break
                before = len(rows)
                _add_playlists(items)
                has_more = bool(resp.get("hasMore", False))
                new_cur = resp.get("cursor")
                if new_cur is None or new_cur == next_cursor or len(rows) == before:
                    break
                next_cursor = new_cur

            return self._store_result(
                "user",
                "playlists",
                f"用户合集_@{username}",
                rows,
                raw_items,
                meta={"action": "playlists", "username": username},
            )

        if action == "liked":
            detail, _ = await self._fetch_user_detail_ssr(username)
            sec_uid = normalize_user_row(detail).get("sec_uid") or ""
            if not sec_uid:
                raise InvalidResponseException(detail, "未能获取用户 secUid")

            rows = []
            raw_items = []
            next_cursor = cursor
            while len(rows) < count:
                resp = await self._page_fetch_json(
                    "https://www.tiktok.com/api/favorite/item_list/",
                    {"secUid": sec_uid, "count": 30, "cursor": next_cursor},
                )
                items = resp.get("itemList") or []
                if not items:
                    break
                for it in items:
                    raw_items.append(it)
                    rows.append(normalize_video_row(it))
                    if len(rows) >= count:
                        break
                if not resp.get("hasMore", False):
                    break
                new_cur = resp.get("cursor")
                if new_cur is None or new_cur == next_cursor:
                    break
                next_cursor = new_cur

            return self._store_result(
                "user",
                "videos",
                f"用户点赞视频_@{username}",
                rows,
                raw_items,
                meta={"action": "liked", "username": username},
            )

        raise ValueError(f"不支持的用户操作类型：{action}")

    async def get_video_comments(
        self, video_input: str, count: int = 30, cursor: int = 0
    ) -> dict[str, Any]:
        vid, _ = await self._resolve_video_id_and_url(video_input)
        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        cur = cursor

        while len(rows) < count:
            resp = await self._page_fetch_json(
                "https://www.tiktok.com/api/comment/list/",
                {"aweme_id": vid, "count": min(max(count - len(rows), 10), 50), "cursor": cur},
            )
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
            f"视频评论_{vid}",
            rows,
            raw_items,
            meta={"video_id": vid, "mode": "list"},
        )

    async def get_comment_replies(
        self, video_id: str, comment_id: str, count: int = 20, cursor: int = 0
    ) -> dict[str, Any]:
        vid, _ = await self._resolve_video_id_and_url(video_id)
        cid = comment_id.strip()
        if not cid:
            raise ValueError("请输入评论 ID")

        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        cur = cursor

        while len(rows) < count:
            resp = await self._page_fetch_json(
                "https://www.tiktok.com/api/comment/list/reply/",
                {
                    "count": min(max(count - len(rows), 10), 50),
                    "cursor": cur,
                    "item_id": vid,
                    "comment_id": cid,
                },
            )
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
        tag_name = normalize_hashtag(raw_name)

        if action == "info":
            data: dict[str, Any] = {}
            last_err: Optional[Exception] = None
            try:
                data = await self._page_fetch_json(
                    "https://www.tiktok.com/api/challenge/detail/",
                    {"challengeName": tag_name},
                )
            except Exception as exc:
                last_err = exc

            if not data.get("challengeInfo"):
                scope, _ = await self._goto_and_extract(f"https://www.tiktok.com/tag/{quote(tag_name)}")
                ch_detail = scope.get("webapp.challenge-detail")
                if isinstance(ch_detail, dict) and ch_detail.get("challengeInfo"):
                    data = ch_detail
                elif last_err is not None:
                    raise last_err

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

        # videos：先通过话题页捕获自带请求 + challengeID
        scope, captured = await self._goto_and_extract(
            f"https://www.tiktok.com/tag/{quote(tag_name)}",
            ["/api/challenge/item_list/"],
        )
        ch_info = (scope.get("webapp.challenge-detail") or {}).get("challengeInfo") or {}
        cid = str((ch_info.get("challenge") or {}).get("id") or "")

        if not cid:
            try:
                detail = await self._page_fetch_json(
                    "https://www.tiktok.com/api/challenge/detail/",
                    {"challengeName": tag_name},
                )
                cid = str(((detail.get("challengeInfo") or {}).get("challenge") or {}).get("id") or "")
            except Exception:
                pass

        rows: list[dict[str, Any]] = []
        raw_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        next_cursor = cursor
        has_more = True

        def _add_videos(items: list[dict[str, Any]]) -> None:
            for it in items:
                vid = str(it.get("id") or "")
                if vid and vid in seen_ids:
                    continue
                if vid:
                    seen_ids.add(vid)
                raw_items.append(it)
                rows.append(normalize_video_row(it))
                if len(rows) >= count:
                    break

        if cursor == 0:
            for resp in captured.get("/api/challenge/item_list/", []):
                _add_videos(resp.get("itemList") or [])
                has_more = bool(resp.get("hasMore", False))
                if resp.get("cursor") is not None:
                    next_cursor = resp.get("cursor")
                if len(rows) >= count:
                    break

        while len(rows) < count and has_more and cid:
            try:
                resp = await self._page_fetch_json(
                    "https://www.tiktok.com/api/challenge/item_list/",
                    {"challengeID": cid, "count": 30, "cursor": next_cursor},
                )
            except Exception:
                if rows:
                    break
                raise
            items = resp.get("itemList") or []
            if not items:
                break
            before = len(rows)
            _add_videos(items)
            has_more = bool(resp.get("hasMore", False))
            new_cur = resp.get("cursor")
            if new_cur is None or new_cur == next_cursor or len(rows) == before:
                break
            next_cursor = new_cur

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
        sound_id = normalize_sound_id(raw_sound)

        if action == "info":
            data: dict[str, Any] = {}
            last_err: Optional[Exception] = None
            try:
                data = await self._page_fetch_json(
                    "https://www.tiktok.com/api/music/detail/",
                    {"musicId": sound_id},
                )
            except Exception as exc:
                last_err = exc

            if not data.get("musicInfo"):
                scope, _ = await self._goto_and_extract(f"https://www.tiktok.com/music/sound-{sound_id}")
                m_detail = scope.get("webapp.music-detail")
                if isinstance(m_detail, dict) and m_detail.get("musicInfo"):
                    data = m_detail
                elif last_err is not None:
                    raise last_err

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
        seen_ids: set[str] = set()
        next_cursor = cursor
        has_more = True
        last_err = None

        def _add_videos(items: list[dict[str, Any]]) -> None:
            for it in items:
                vid = str(it.get("id") or "")
                if vid and vid in seen_ids:
                    continue
                if vid:
                    seen_ids.add(vid)
                raw_items.append(it)
                rows.append(normalize_video_row(it))
                if len(rows) >= count:
                    break

        try:
            while len(rows) < count and has_more:
                resp = await self._page_fetch_json(
                    "https://www.tiktok.com/api/music/item_list/",
                    {"musicID": sound_id, "count": min(max(count - len(rows), 10), 30), "cursor": next_cursor},
                )
                items = resp.get("itemList") or []
                if not items:
                    break
                before = len(rows)
                _add_videos(items)
                has_more = bool(resp.get("hasMore", False))
                new_cur = resp.get("cursor")
                if new_cur is None or new_cur == next_cursor or len(rows) == before:
                    break
                next_cursor = new_cur
        except Exception as exc:
            last_err = exc

        if not rows:
            _, captured = await self._goto_and_extract(
                f"https://www.tiktok.com/music/sound-{sound_id}",
                ["/api/music/item_list/"],
            )
            for resp in captured.get("/api/music/item_list/", []):
                _add_videos(resp.get("itemList") or [])
                if len(rows) >= count:
                    break

        if not rows and last_err is not None:
            raise last_err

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
        playlist_id = normalize_playlist_id(raw_playlist)

        if action == "info":
            data = await self._page_fetch_json(
                "https://www.tiktok.com/api/mix/detail/",
                {"mixId": playlist_id},
            )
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
        next_cursor = cursor

        while len(rows) < count:
            resp = await self._page_fetch_json(
                "https://www.tiktok.com/api/mix/item_list/",
                {"mixId": playlist_id, "count": min(max(count - len(rows), 10), 30), "cursor": next_cursor},
            )
            items = resp.get("itemList") or []
            if not items:
                break
            for it in items:
                raw_items.append(it)
                rows.append(normalize_video_row(it))
                if len(rows) >= count:
                    break
            if not resp.get("hasMore", False):
                break
            new_cur = resp.get("cursor")
            if new_cur is None or new_cur == next_cursor:
                break
            next_cursor = new_cur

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
        kw = keyword.strip()
        if not kw:
            raise ValueError("请输入搜索关键词")

        if target == "users":
            rows: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            next_cursor = cursor
            has_more = True
            last_err: Optional[Exception] = None

            def _add_users(user_list: list[dict[str, Any]]) -> None:
                for u in user_list:
                    info = u.get("user_info") if isinstance(u, dict) and isinstance(u.get("user_info"), dict) else u
                    if not isinstance(info, dict):
                        continue
                    uid = str(info.get("uid") or info.get("user_id") or info.get("id") or "")
                    if uid and uid in seen_ids:
                        continue
                    if uid:
                        seen_ids.add(uid)
                    rows.append(normalize_user_row(info))
                    if len(rows) >= count:
                        break

            try:
                while len(rows) < count and has_more:
                    resp = await self._page_fetch_json(
                        "https://www.tiktok.com/api/search/user/full/",
                        {"keyword": kw, "cursor": next_cursor, "from_page": "search"},
                    )
                    ulist = resp.get("user_list") or []
                    if not ulist:
                        break
                    before = len(rows)
                    _add_users(ulist)
                    has_more = bool(resp.get("has_more", False))
                    new_cur = resp.get("cursor")
                    if new_cur is None or new_cur == next_cursor or len(rows) == before:
                        break
                    next_cursor = new_cur
            except Exception as exc:
                last_err = exc

            if not rows:
                _, captured = await self._goto_and_extract(
                    f"https://www.tiktok.com/search/user?q={quote(kw)}",
                    ["/api/search/user/full/"],
                )
                for resp in captured.get("/api/search/user/full/", []):
                    _add_users(resp.get("user_list") or [])
                    if len(rows) >= count:
                        break

            if not rows and last_err is not None:
                raise last_err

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
            seen_ids = set()
            next_cursor = cursor
            has_more = True
            last_err = None

            def _add_search_videos(items: list[dict[str, Any]]) -> None:
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    vid = str(it.get("id") or "")
                    if vid and vid in seen_ids:
                        continue
                    if vid:
                        seen_ids.add(vid)
                    raw_items.append(it)
                    rows.append(normalize_video_row(it))
                    if len(rows) >= count:
                        break

            try:
                while len(rows) < count and has_more:
                    resp = await self._page_fetch_json(
                        "https://www.tiktok.com/api/search/item/full/",
                        {
                            "keyword": kw,
                            "count": min(max(count - len(rows), 10), 20),
                            "cursor": next_cursor,
                            "source": "search_video",
                        },
                    )
                    items = resp.get("item_list") or []
                    if not items:
                        break
                    before = len(rows)
                    _add_search_videos(items)
                    has_more = bool(resp.get("has_more", False))
                    new_cur = resp.get("cursor")
                    if new_cur is None or new_cur == next_cursor or len(rows) == before:
                        break
                    next_cursor = new_cur
            except Exception as exc:
                last_err = exc

            if not rows:
                _, captured = await self._goto_and_extract(
                    f"https://www.tiktok.com/search/video?q={quote(kw)}",
                    ["/api/search/item/full/", "/api/search/general/full/"],
                )
                for resp in captured.get("/api/search/item/full/", []):
                    _add_search_videos(resp.get("item_list") or [])
                if not rows:
                    for resp in captured.get("/api/search/general/full/", []):
                        gen_items = [
                            entry.get("item")
                            for entry in (resp.get("data") or [])
                            if isinstance(entry, dict) and isinstance(entry.get("item"), dict)
                        ]
                        _add_search_videos(gen_items)

            if not rows and last_err is not None:
                raise last_err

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

    async def _get_download_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        """获取下载视频所需的 Cookie 和请求头（直接来自当前 Playwright 会话）。"""
        page = await self.ensure_browser_session()
        assert self._context is not None
        raw_cookies = await self._context.cookies()
        cookies = {str(c["name"]): str(c["value"]) for c in raw_cookies if c.get("name")}
        ua = await page.evaluate("() => navigator.userAgent")
        headers = {
            "user-agent": str(ua),
            "referer": "https://www.tiktok.com/",
            "accept-encoding": "identity;q=1, *;q=0",
        }
        return cookies, headers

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
            cookies, base_headers = await self._get_download_auth()
            httpx_proxy = self.config_store.to_httpx_proxy()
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
                        scope, _ = await self._goto_and_extract(row["url"])
                        vd = scope.get("webapp.video-detail") or {}
                        item_struct = (vd.get("itemInfo") or {}).get("itemStruct") or {}
                        if item_struct:
                            refreshed_row = normalize_video_row(item_struct)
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

    # -------------------- 一键获取完整凭证向导（msToken + Cookie + 可选登录态） --------------------

    def get_token_capture_status(self) -> dict[str, Any]:
        return dict(self._capture_state)

    async def start_token_capture(self) -> dict[str, Any]:
        async with self._capture_lock:
            await self._cleanup_capture_unlocked()
            self._capture_state = {
                "active": True,
                "status": "waiting",
                "message": "正在打开浏览器，请在弹出的 TikTok 窗口中等待加载（如有验证码请手动完成，也可在此登录账号）...",
                "token_preview": "",
            }

            _, executable_path = self._resolve_browser_launch()
            proxy = self.config_store.to_playwright_proxy()

            try:
                ensure_playwright_browsers_env()
                pw = await async_playwright().start()
                launch_kwargs: dict[str, Any] = {"headless": False}
                if executable_path:
                    launch_kwargs["executable_path"] = executable_path
                if proxy:
                    launch_kwargs["proxy"] = proxy
                browser = await pw.chromium.launch(**launch_kwargs)

                context_kwargs: dict[str, Any] = {}
                if self._storage_state_path.exists():
                    context_kwargs["storage_state"] = str(self._storage_state_path)
                context = await browser.new_context(**context_kwargs)
                page = await context.new_page()
                await stealth_async(page)

                self._capture_pw = pw
                self._capture_browser = browser
                self._capture_context = context

                await page.goto("https://www.tiktok.com/explore", wait_until="domcontentloaded", timeout=45000)
                self._capture_state["message"] = "浏览器已打开，正在监听 Cookie 与登录态..."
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
            saved_once = False
            for _ in range(180):  # 最多保持 4.5 分钟供用户过验证或登录
                if not self._capture_context:
                    return
                cookies = await self._capture_context.cookies("https://www.tiktok.com")
                token = ""
                for c in cookies:
                    if c.get("name") == "msToken" and c.get("value"):
                        token = str(c["value"])
                        break
                if token:
                    # 后台先保存一次，防止用户直接关闭浏览器窗口
                    self.config_store.update(ms_token=token)
                    await self._save_storage_state(self._capture_context)
                    preview = f"{token[:10]}...{token[-6:]}" if len(token) > 20 else token
                    if not saved_once:
                        saved_once = True
                        self._capture_state = {
                            "active": True,
                            "status": "ready",
                            "message": "已检测到并自动保存 msToken 与完整 Cookie！如需完成验证码、搜一次关键词或登录账号，操作完后点击「保存凭证并关闭」。",
                            "token_preview": preview,
                        }
                    else:
                        self._capture_state["token_preview"] = preview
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
                    await self._save_storage_state(self._capture_context)
                    cookies = await self._capture_context.cookies("https://www.tiktok.com")
                    token = ""
                    for c in cookies:
                        if c.get("name") == "msToken" and c.get("value"):
                            token = str(c["value"])
                            break
                    if token:
                        self.config_store.update(ms_token=token)
                        preview = f"{token[:10]}...{token[-6:]}" if len(token) > 20 else token
                        self._capture_state = {
                            "active": False,
                            "status": "captured",
                            "message": "已保存 msToken 与完整浏览器凭证（Cookie + 登录态）！",
                            "token_preview": preview,
                        }
                    else:
                        self._capture_state = {
                            "active": False,
                            "status": "captured",
                            "message": "已保存当前浏览器 Cookie 与状态（未检测到 msToken，若后续被拦截可重试）。",
                            "token_preview": "",
                        }
                    await self._cleanup_capture_unlocked()
                    await self.disconnect()
                    return dict(self._capture_state)
                except Exception as exc:
                    self._capture_state = {
                        "active": False,
                        "status": "error",
                        "message": f"保存凭证失败：{exc}",
                        "token_preview": "",
                    }
                    await self._cleanup_capture_unlocked()
                    return dict(self._capture_state)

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
