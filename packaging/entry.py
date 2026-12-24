"""PyInstaller 入口脚本：以包方式导入 desktop_app.launcher，避免相对导入失败。"""

import multiprocessing

from desktop_app.launcher import main


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
