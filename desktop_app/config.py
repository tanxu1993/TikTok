from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlparse, urlunparse

from pydantic import BaseModel, Field


APP_NAME = "TikTokToolkit"
APP_DISPLAY_NAME = "TikTok 数据工具箱"


def get_app_data_dir() -> Path:
    """返回跨平台应用数据目录。"""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        base = Path(appdata) / APP_NAME
    else:
        base = Path.home() / ".tiktok_toolkit"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_storage_state_path() -> Path:
    """返回 Playwright 完整登录态与 Cookie 存储文件路径。"""
    return get_app_data_dir() / "storage_state.json"


def get_default_download_dir() -> Path:
    """返回默认下载目录（用户 Downloads/TikTokToolkit）。"""
    path = Path.home() / "Downloads" / APP_NAME
    return path


def _inject_proxy_auth(proxy_url: str, username: str = "", password: str = "") -> str:
    """将用户名和密码嵌入代理 URL 中（如果 URL 中尚未包含）。"""
    raw = proxy_url.strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    if parsed.username or not username:
        return raw
    user_enc = quote(username, safe="")
    pass_enc = quote(password, safe="")
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port_part = f":{parsed.port}" if parsed.port else ""
    auth_part = f"{user_enc}:{pass_enc}@" if password else f"{user_enc}@"
    netloc = f"{auth_part}{host}{port_part}"
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))


def _normalize_proxy_server(proxy_url: str) -> str:
    raw = proxy_url.strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"http://{raw}"
    return raw


class AppSettings(BaseModel):
    ms_token: str = ""
    proxy_enabled: bool = False
    proxy_url: str = ""
    proxy_username: str = ""
    proxy_password: str = ""
    browser: str = Field(default="chromium", pattern="^(chromium|firefox|webkit)$")
    browser_executable_path: str = ""
    headless: bool = False
    sleep_after: int = Field(default=2, ge=0, le=30)
    download_dir: str = Field(default_factory=lambda: str(get_default_download_dir()))


class ConfigStore:
    """负责应用配置的原子化读写与代理格式转换。"""

    def __init__(self, settings_path: Optional[Path] = None):
        self.path = settings_path or (get_app_data_dir() / "settings.json")
        self.settings: AppSettings = self.load()

    def load(self) -> AppSettings:
        if not self.path.exists():
            return AppSettings()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return AppSettings.model_validate(data)
        except Exception:
            pass
        return AppSettings()

    def save(self, new_settings: AppSettings) -> AppSettings:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(new_settings.model_dump(), ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        self.settings = new_settings
        return self.settings

    def update(self, **kwargs) -> AppSettings:
        data = self.settings.model_dump()
        data.update(kwargs)
        return self.save(AppSettings.model_validate(data))

    def ensure_download_dir(self) -> Path:
        raw = (self.settings.download_dir or "").strip()
        target = Path(raw).expanduser() if raw else get_default_download_dir()
        target.mkdir(parents=True, exist_ok=True)
        return target

    def to_playwright_proxy(self) -> Optional[dict]:
        """转换为 Playwright 所需的代理字典格式。"""
        if not self.settings.proxy_enabled or not self.settings.proxy_url.strip():
            return None
        server = _normalize_proxy_server(self.settings.proxy_url)
        proxy: dict = {"server": server}
        if self.settings.proxy_username:
            proxy["username"] = self.settings.proxy_username
        if self.settings.proxy_password:
            proxy["password"] = self.settings.proxy_password
        return proxy

    def to_requests_proxy(self) -> Optional[dict]:
        """转换为 requests.get(proxies=...) 所需的代理字典格式。"""
        if not self.settings.proxy_enabled or not self.settings.proxy_url.strip():
            return None
        full_url = _inject_proxy_auth(
            self.settings.proxy_url,
            self.settings.proxy_username,
            self.settings.proxy_password,
        )
        return {"http": full_url, "https": full_url}

    def to_httpx_proxy(self) -> Optional[str]:
        """转换为 httpx.AsyncClient(proxy=...) 所需的代理字符串。"""
        if not self.settings.proxy_enabled or not self.settings.proxy_url.strip():
            return None
        return _inject_proxy_auth(
            self.settings.proxy_url,
            self.settings.proxy_username,
            self.settings.proxy_password,
        )
