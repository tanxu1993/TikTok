# TikTok 数据工具箱 — 本地运行与双端打包指南

## 一、开发模式本地运行

```bash
pip3 install -r desktop_app/requirements-app.txt
python3 -m desktop_app.launcher
```

启动后会自动在浏览器中打开 `http://127.0.0.1:18765`（若端口被占用会自动顺延）。

---

## 二、在 macOS 上打包 `.app` 和 `.dmg`

```bash
chmod +x packaging/build_mac.sh
./packaging/build_mac.sh
```

打包完成后会生成：
- `dist/TikTokToolkit.app`（可直接双击运行）
- `dist/TikTokToolkit-macOS.dmg`（拖拽到「应用程序」即可安装，适合发给朋友）

---

## 三、在 Windows 上打包 `.exe` 和 `.zip`

> **注意**：PyInstaller 不支持跨系统编译，需要在 Windows 电脑上执行此脚本。

```bat
packaging\build_win.bat
```

打包完成后会生成：
- `dist\TikTokToolkit\TikTokToolkit.exe`（需保留同目录所有依赖文件）
- `dist\TikTokToolkit-Windows.zip`（可直接发送给朋友，解压后双击 `TikTokToolkit.exe` 即可）

---

## 三（备选）、通过 GitHub Actions 远程自动打包

仓库已配置 `.github/workflows/build-desktop.yml`，推送到 `main` 分支（或在 Actions 页面手动触发 `workflow_dispatch`）后，会自动在云端运行测试并构建 Windows 与 macOS 安装包：

1. 打开仓库的 **Actions → Build Desktop App**，点击最新一次运行记录。
2. 在页面底部 **Artifacts** 区域即可下载：
   - `TikTokToolkit-Windows-exe`（单文件 `TikTokToolkit-Windows.exe`，双击即用）
   - `TikTokToolkit-Windows-Portable-zip`（便携目录压缩包，启动更快）
   - `TikTokToolkit-macOS-dmg`（macOS `.dmg` 安装镜像）
3. 如需自动创建 Release 并附上所有安装包，只需推送一个 `v*` 标签（例如 `git tag v1.0.0 && git push origin v1.0.0`）。

---

## 四、发给朋友后的首次使用说明

### 1. 系统安全拦截提示（因未购买商业代码签名）
- **macOS**：首次双击提示「无法验证开发者」时，打开「系统设置 → 隐私与安全性」，向下滚动点击 **「仍要打开」**；如果提示「已损坏」，在终端运行：
  ```bash
  xattr -cr /Applications/TikTokToolkit.app
  ```
- **Windows**：首次双击提示「Windows 已保护你的电脑」时，点击 **「更多信息」→「仍要运行」**。

### 2. 浏览器与网络环境
- **无需单独安装大浏览器**：软件会优先自动检测朋友电脑上已安装的 **Google Chrome** 或 **Microsoft Edge**。
- 如果朋友电脑上没有 Chrome/Edge，可在软件左侧 **「系统设置 → 安装 Playwright 内置 Chromium」** 一键自动安装。
- 若所在网络访问 TikTok 受限或遇到空响应提示，在 **「系统设置 → 代理设置」** 中勾选启用并填入代理地址（例如 `http://127.0.0.1:7890`）。

### 3. 一键获取凭证 (msToken)
- **无需按 F12 复制 Cookie**：点击软件右上角 **「一键获取凭证」→「打开浏览器获取」**。
- 在弹出的 TikTok 浏览器窗口中等待页面加载（如有滑块验证码手动完成），软件会自动捕获并保存 `msToken`。

### 4. 安全退出
- 使用完毕后，建议点击右上角 **「安全退出」**，以完整释放后台服务与浏览器进程。
- 所有导出文件和下载的视频默认保存在系统的 **下载/TikTokToolkit** 目录中。
