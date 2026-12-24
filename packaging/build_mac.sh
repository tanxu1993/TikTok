#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

echo "==> 检查打包环境..."
PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "错误：未找到 $PYTHON_BIN"
  exit 1
fi

"$PYTHON_BIN" -c "import fastapi, uvicorn, openpyxl, playwright, httpx, requests, pydantic, proxyproviders, PyInstaller" || {
  echo "错误：缺少依赖，请先执行："
  echo "  pip3 install -r desktop_app/requirements-app.txt"
  exit 1
}

echo "==> 开始使用 PyInstaller 构建 macOS 应用..."
rm -rf build dist/TikTokToolkit dist/TikTokToolkit.app dist/TikTokToolkit-macOS.dmg
"$PYTHON_BIN" -m PyInstaller --clean --noconfirm packaging/tiktok_toolkit.spec

if [ ! -d "dist/TikTokToolkit.app" ]; then
  echo "错误：未生成 dist/TikTokToolkit.app"
  exit 1
fi

echo "==> 正在生成 DMG 安装镜像..."
DMG_STAGE="$(mktemp -d)"
trap 'rm -rf "$DMG_STAGE"' EXIT
cp -R "dist/TikTokToolkit.app" "$DMG_STAGE/"
ln -s /Applications "$DMG_STAGE/Applications"

hdiutil create \
  -volname "TikTok 数据工具箱" \
  -srcfolder "$DMG_STAGE" \
  -ov \
  -format UDZO \
  "dist/TikTokToolkit-macOS.dmg"

echo ""
echo "==> 打包完成！"
echo "应用包：dist/TikTokToolkit.app ($(du -sh dist/TikTokToolkit.app | awk '{print $1}'))"
echo "安装包：dist/TikTokToolkit-macOS.dmg ($(du -sh dist/TikTokToolkit-macOS.dmg | awk '{print $1}'))"
