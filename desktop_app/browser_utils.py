from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional


def _candidate_system_browsers() -> list[tuple[str, str]]:
    """返回当前平台常见的系统浏览器候选路径列表 (label, path)。"""
    candidates: list[tuple[str, str]] = []
    if sys.platform == "darwin":
        candidates.extend(
            [
                ("Google Chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                ("Microsoft Edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                ("Chromium", "/Applications/Chromium.app/Contents/MacOS/Chromium"),
                (
                    "Google Chrome (用户目录)",
                    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                ),
            ]
        )
    elif sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates.extend(
            [
                ("Google Chrome", os.path.join(program_files, r"Google\Chrome\Application\chrome.exe")),
                ("Google Chrome (x86)", os.path.join(program_files_x86, r"Google\Chrome\Application\chrome.exe")),
                ("Microsoft Edge", os.path.join(program_files_x86, r"Microsoft\Edge\Application\msedge.exe")),
                ("Microsoft Edge (x64)", os.path.join(program_files, r"Microsoft\Edge\Application\msedge.exe")),
            ]
        )
        if local_app:
            candidates.append(
                ("Google Chrome (用户目录)", os.path.join(local_app, r"Google\Chrome\Application\chrome.exe"))
            )
            candidates.append(
                ("Microsoft Edge (用户目录)", os.path.join(local_app, r"Microsoft\Edge\Application\msedge.exe"))
            )
    else:
        for label, path in [
            ("Google Chrome", "/usr/bin/google-chrome"),
            ("Chromium", "/usr/bin/chromium"),
            ("Chromium Browser", "/usr/bin/chromium-browser"),
        ]:
            candidates.append((label, path))
    return candidates


def get_playwright_browsers_dir() -> Path:
    """返回当前系统 Playwright 浏览器默认缓存目录（可写，兼容打包环境）。"""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local_app) / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def ensure_playwright_browsers_env() -> str:
    """确保 PLAYWRIGHT_BROWSERS_PATH 指向系统可写缓存目录，避免打包后误寻 .app 内部路径。"""
    current = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if not current or current == "0":
        target = str(get_playwright_browsers_dir())
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = target
        return target
    return current


def _find_playwright_chromium_paths() -> list[tuple[str, str]]:
    """查找本地缓存中的 Playwright Chromium 可执行文件。"""
    roots: list[Path] = []
    env_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env_path and env_path != "0":
        roots.append(Path(env_path))

    roots.append(get_playwright_browsers_dir())

    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    rel_executables = [
        # macOS arm64 / x64
        "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
        "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chrome-mac/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        # Windows
        "chrome-win/chrome.exe",
        "chrome-win64/chrome.exe",
        # Linux
        "chrome-linux/chrome",
        "chrome-linux64/chrome",
    ]
    for root in roots:
        if not root.exists():
            continue
        for entry in sorted(root.glob("chromium-*"), reverse=True):
            if not entry.is_dir():
                continue
            for rel in rel_executables:
                candidate = entry / rel
                if candidate.is_file():
                    resolved = str(candidate)
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append((f"Playwright 内置 ({entry.name})", resolved))
                    break
    return found


def detect_available_browsers(custom_path: str = "") -> dict:
    """检测可用的浏览器（自定义路径 > Playwright 内置 Chromium > 系统 Chrome/Edge）。"""
    found: list[dict] = []
    seen: set[str] = set()

    custom = (custom_path or "").strip()
    if custom and Path(custom).is_file():
        found.append({"label": "自定义浏览器", "path": custom, "source": "custom"})
        seen.add(custom)

    pw_items = _find_playwright_chromium_paths()
    for label, path in pw_items:
        if path not in seen:
            found.append({"label": label, "path": path, "source": "playwright"})
            seen.add(path)

    for label, path in _candidate_system_browsers():
        if path not in seen and Path(path).is_file():
            found.append({"label": label, "path": path, "source": "system"})
            seen.add(path)

    playwright_installed = len(pw_items) > 0
    if found:
        recommended = found[0]
        return {
            "ready": True,
            "recommended_path": recommended["path"],
            "recommended_label": recommended["label"],
            "recommended_source": recommended["source"],
            "found": found,
            "playwright_installed": playwright_installed,
        }

    return {
        "ready": False,
        "recommended_path": None,
        "recommended_label": "未检测到可用浏览器",
        "recommended_source": None,
        "found": [],
        "playwright_installed": False,
    }


def _get_playwright_driver_command() -> tuple[str, str]:
    """获取 Playwright Node 驱动可执行路径，兼容普通 Python 与 PyInstaller 打包环境。"""
    from playwright._impl._driver import compute_driver_executable

    driver = compute_driver_executable()
    if isinstance(driver, (tuple, list)):
        return str(driver[0]), str(driver[1])
    # 兼容旧版本返回单个路径字符串的情况
    return str(driver), ""


async def install_playwright_chromium(progress_cb: Optional[Callable[[str], None]] = None) -> tuple[bool, str]:
    """使用 Playwright 内置 driver 安装 Chromium 内核，避免打包后递归启动自身。"""
    def _emit(msg: str):
        if progress_cb:
            progress_cb(msg)

    try:
        driver_exec, driver_cli = _get_playwright_driver_command()
    except Exception as exc:
        msg = f"无法定位 Playwright 安装驱动：{exc}"
        _emit(msg)
        return False, msg

    cmd = [driver_exec, driver_cli, "install", "chromium"] if driver_cli else [driver_exec, "install", "chromium"]
    _emit("正在启动 Playwright Chromium 安装器...")
    browsers_dir = ensure_playwright_browsers_env()
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "PLAYWRIGHT_BROWSERS_PATH": browsers_dir},
        )
        assert proc.stdout is not None
        last_line = ""
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                last_line = line
                _emit(line)
        code = await proc.wait()
        if code == 0:
            msg = "Playwright Chromium 安装完成。"
            _emit(msg)
            return True, msg
        msg = f"安装失败（退出码 {code}）：{last_line or '请检查网络连接'}"
        _emit(msg)
        return False, msg
    except Exception as exc:
        msg = f"安装过程发生异常：{exc}"
        _emit(msg)
        return False, msg


def open_folder_in_os(path: str) -> None:
    """在系统文件管理器中打开指定目录。"""
    target = Path(path).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    elif sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(target)])
