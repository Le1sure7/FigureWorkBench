"""Start the Windows desktop photo library."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from . import __version__
from .desktop import MainWindow


def main() -> int:
    project = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "FigureWorkbench"
    parser = argparse.ArgumentParser(description="手办照片库")
    parser.add_argument("--version", action="version", version=f"FigureWorkbench {__version__}")
    parser.add_argument("--workspace", type=Path, default=project / "工作区", help="目录数据库保存位置")
    parser.add_argument("--source", type=Path, help="启动时打开的照片文件或目录")
    parser.add_argument("--self-test", type=Path, help="在临时目录自检并写入新的 JSON 报告")
    options = parser.parse_args()
    if options.self_test:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication([sys.argv[0]])
    app.setApplicationName("手办照片库")
    app.setApplicationVersion(__version__)
    if options.self_test:
        from .selftest import run
        return run(app, options.self_test, options.source)
    if options.source:
        root = options.source if options.source.is_dir() else options.source.parent
        if options.workspace.resolve().is_relative_to(root.resolve()):
            QMessageBox.critical(None, "无法启动", "请将工作区设置在原片目录之外。")
            return 1
    try:
        window = MainWindow(options.workspace)
    except (OSError, RuntimeError) as error:
        QMessageBox.critical(None, "无法启动", f"无法打开工作区\n{options.workspace}\n\n{error}")
        return 1
    window.show()
    source = options.source
    if source is not None:
        window.start_import(source)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
