"""Create a standalone Windows directory. Run via uv run --locked --group build."""
from importlib import metadata
from pathlib import Path
import os
import shutil
import subprocess
import sys

from photo_workbench import __version__


def windows_version(out):
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable,
        VarFileInfo, VarStruct, VSVersionInfo,
    )
    version = (*map(int, __version__.split(".")), 0)
    strings = {
        "FileDescription": "FigureWorkbench 手办照片库",
        "ProductName": "FigureWorkbench",
        "OriginalFilename": "FigureWorkbench.exe",
        "FileVersion": __version__,
        "ProductVersion": __version__,
    }
    info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=version, prodvers=version),
        kids=[
            StringFileInfo([StringTable("080404B0", [StringStruct(k, v) for k, v in strings.items()])]),
            VarFileInfo([VarStruct("Translation", [2052, 1200])]),
        ],
    )
    path = out / "version.txt"
    path.write_text(str(info), encoding="utf-8")
    return path


def main():
    if sys.platform != "win32":
        raise SystemExit("Build the Windows package on Windows.")
    root = Path(__file__).resolve().parent
    os.chdir(root)
    out = Path(os.environ.get("FIGURE_BUILD", root / "build")).resolve()
    target = out / "dist" / "FigureWorkbench"
    if target.exists():
        raise SystemExit("Output already exists. Set FIGURE_BUILD to a new empty directory.")
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
        "--name", "FigureWorkbench", "--noupx", "--log-level", "WARN",
        "--version-file", str(windows_version(out)),
        "--distpath", str(out / "dist"), "--workpath", str(out / "work"),
        "--specpath", str(out), "--paths", str(root),
        "--add-data", str(root / "models") + ";models",
        "--add-data", str(root / "photoshop") + ";photoshop",
        "--collect-all", "pillow_heif", "--collect-submodules", "psd_tools",
        "--exclude-module", "pytest", "--exclude-module", "tkinter",
        str(root / "launcher.py"),
    ], check=True)
    for doc in ("README.md", "THIRD_PARTY.md", "LGPL-3.0.txt", "GPL-3.0.txt"):
        shutil.copyfile(root / doc, target / doc)
    licenses = target / "licenses"
    licenses.mkdir()
    for pkg in ("numpy", "attrs", "Pillow", "pillow-heif", "opencv-python-headless", "psd-tools",
                "PySide6-Essentials", "shiboken6", "PyInstaller"):
        dist = metadata.distribution(pkg)
        for file in dist.files or []:
            if not file.name.lower().startswith(("license", "copying", "notice", "licence")):
                continue
            if ".." in file.parts:
                continue
            dest = licenses / pkg / file
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist.locate_file(file), dest)
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.exists():
        shutil.copyfile(python_license, licenses / "Python.txt")
    print(target)


if __name__ == "__main__":
    main()
