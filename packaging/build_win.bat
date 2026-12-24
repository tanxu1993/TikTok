@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%.."

echo ==> 检查 Python 环境...
where python >nul 2>nul
if errorlevel 1 (
    echo 错误：未找到 python，请先安装 Python 3.9+ 并勾选 Add to PATH。
    exit /b 1
)

echo ==> 检查/安装依赖...
python -c "import fastapi, uvicorn, openpyxl, playwright, httpx, requests, pydantic, proxyproviders, PyInstaller" 2>nul
if errorlevel 1 (
    echo 正在安装所需依赖...
    python -m pip install -r desktop_app\requirements-app.txt
    if errorlevel 1 (
        echo 依赖安装失败，请检查网络连接。
        exit /b 1
    )
)

echo ==> 开始使用 PyInstaller 构建 Windows 版本...
if exist build rmdir /s /q build
if exist dist\TikTokToolkit rmdir /s /q dist\TikTokToolkit
if exist dist\TikTokToolkit-Windows.zip del /f /q dist\TikTokToolkit-Windows.zip

python -m PyInstaller --clean --noconfirm packaging\tiktok_toolkit.spec
if errorlevel 1 (
    echo PyInstaller 打包失败！
    exit /b 1
)

echo ==> 正在压缩为可发送的 ZIP 包...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\TikTokToolkit' -DestinationPath 'dist\TikTokToolkit-Windows.zip' -Force"
if errorlevel 1 (
    echo ZIP 压缩失败，但 dist\TikTokToolkit 目录仍可直接使用。
    exit /b 1
)

echo.
echo ==> 打包完成！
echo 目录版本：dist\TikTokToolkit\TikTokToolkit.exe
echo 压缩包：  dist\TikTokToolkit-Windows.zip
endlocal
