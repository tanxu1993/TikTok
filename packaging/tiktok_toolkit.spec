# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

datas = [
    (os.path.join(ROOT, "desktop_app", "static"), os.path.join("desktop_app", "static")),
]
datas += collect_data_files("playwright")
datas += collect_data_files("TikTokApi")

hiddenimports = []
hiddenimports += collect_submodules("TikTokApi")
hiddenimports += collect_submodules("playwright")
hiddenimports += collect_submodules("proxyproviders")
hiddenimports += collect_submodules("desktop_app")
hiddenimports += [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "openpyxl",
    "httpx",
    "anyio._backends._asyncio",
]

# 可选依赖：若安装了 socksio 则一并打包以支持 SOCKS5 代理
try:
    import socksio  # noqa: F401
    hiddenimports.append("socksio")
except ImportError:
    pass

block_cipher = None

a = Analysis(
    [os.path.join(ROOT, "packaging", "entry.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

onefile = os.environ.get("ONEFILE") == "1" and sys.platform != "darwin"

if onefile:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        name="TikTokToolkit-Windows",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="TikTokToolkit",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )

    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="TikTokToolkit",
    )

    if sys.platform == "darwin":
        app = BUNDLE(
            coll,
            name="TikTokToolkit.app",
            icon=None,
            bundle_identifier="com.tiktoktoolkit.app",
            info_plist={
                "CFBundleDisplayName": "TikTok 数据工具箱",
                "CFBundleName": "TikTokToolkit",
                "CFBundleShortVersionString": "1.0.0",
                "CFBundleVersion": "1.0.0",
                "NSHighResolutionCapable": True,
                "LSUIElement": False,
            },
        )
