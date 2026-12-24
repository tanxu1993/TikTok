from __future__ import annotations

import argparse
import asyncio
import logging
import multiprocessing
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from .config import get_app_data_dir
from .server import create_app


def _setup_logging() -> logging.Logger:
    """配置跨平台文件日志，兼容 PyInstaller 无控制台模式 (sys.stdout/stderr 为 None)。"""
    log_dir = get_app_data_dir()
    log_file = log_dir / "app.log"
    handlers: list[logging.Handler] = [
        logging.FileHandler(str(log_file), encoding="utf-8"),
    ]
    if sys.stdout is not None and hasattr(sys.stdout, "write"):
        if hasattr(sys.stdout, "reconfigure"):
            try:
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
        handlers.append(logging.StreamHandler(sys.stdout))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    return logging.getLogger("tiktok_toolkit.launcher")


def _find_free_port(start_port: int = 18765, max_tries: int = 50) -> int:
    for port in range(start_port, start_port + max_tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(url: str, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def main() -> None:
    if sys.platform == "win32" and hasattr(asyncio, "WindowsProactorEventLoopPolicy"):
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    multiprocessing.freeze_support()
    logger = _setup_logging()

    parser = argparse.ArgumentParser(description="TikTok 数据工具箱本地桌面服务")
    parser.add_argument("--port", type=int, default=0, help="指定监听端口（默认自动选择 18765 起空闲端口）")
    parser.add_argument("--no-browser", action="store_true", help="启动时不自动打开系统浏览器")
    args = parser.parse_args()

    port = args.port if args.port > 0 else _find_free_port(18765)
    url = f"http://127.0.0.1:{port}"
    health_url = f"{url}/api/health"

    server_ref: dict[str, uvicorn.Server] = {}

    def request_shutdown():
        srv = server_ref.get("server")
        if srv is not None:
            srv.should_exit = True

    app = create_app(shutdown_callback=request_shutdown)

    # 关键：log_config=None 避免 PyInstaller --noconsole / macOS .app 下 stdout=None 导致 Uvicorn Formatter 崩溃
    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=port,
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    server_ref["server"] = server

    def _open_browser_when_ready():
        if _wait_for_server(health_url, timeout=20.0):
            logger.info("服务已就绪：%s", url)
            if not args.no_browser:
                try:
                    webbrowser.open(url)
                except Exception as exc:
                    logger.warning("自动打开浏览器失败: %s", exc)
        else:
            logger.warning("等待服务就绪超时：%s", health_url)

    threading.Thread(target=_open_browser_when_ready, daemon=True).start()
    logger.info("正在启动 TikTok 数据工具箱：%s (pid=%s)", url, os.getpid())
    try:
        server.run()
    except KeyboardInterrupt:
        logger.info("收到中断信号，正在退出。")
    except Exception as exc:
        logger.exception("服务异常退出: %s", exc)
        raise


if __name__ == "__main__":
    main()
