"""Photoshop round trip for one catalog photograph."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
from pathlib import Path

from PySide6.QtCore import QLocale, QProcess, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSpinBox, QVBoxLayout, QWidget, QScrollArea,
)

from .analysis import assess, pixels
from .depth import Masks
from .handoff import build_handoff
from .postprocess import Recipe
from .project import DEFAULT_OUTPUT, INPUT_ROOTS
from .ps_output import export_saved, find_project, preview_saved, stamp
from .theme import configure_window


def launch_photoshop(file: Path) -> bool:
    adobe = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Adobe"
    candidates = sorted(adobe.glob("Adobe Photoshop*/Photoshop.exe"), reverse=True)
    if os.environ.get("FIGURE_PHOTOSHOP"):
        candidates.insert(0, Path(os.environ["FIGURE_PHOTOSHOP"]))
    if os.name == "nt":
        import winreg
        try:
            key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Photoshop.exe"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as entry:
                candidates.append(Path(winreg.QueryValueEx(entry, "")[0].strip('"')))
        except OSError:
            pass
    program = next((path for path in candidates if path.is_file()), None)
    return bool(program and QProcess.startDetached(str(program), [str(file)])[0])


def note(text="", kind="muted"):
    label = QLabel(text)
    label.setObjectName(kind)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class PhotoshopDialog(QDialog):
    finished_job = Signal(str, object, str)

    def __init__(self, photo, workspace, parent, sidecars=(), *, settings=None, output=DEFAULT_OUTPUT):
        super().__init__(parent)
        from .desktop import PreviewCanvas

        self.photo, self.workspace, self.sidecars = photo, workspace, sidecars
        self.settings = settings
        self.path = self.saved = self.last_export = None
        self.observed = None
        self.waiting = False
        self.pending_read = False
        self.busy = False
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="PSD")
        self.finished_job.connect(self._complete)
        self.setObjectName("root")
        self.setLocale(QLocale.c())
        self.setWindowTitle(f"PS 精修与导出  /  {photo.path.name}")
        bounds = self.screen().availableGeometry()
        self.resize(min(1140, bounds.width() - 28), min(790, bounds.height() - 58))
        self.setMinimumSize(645, 430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        header = QHBoxLayout()
        header.addWidget(note(photo.path.name, "section"), 1)
        self.compare = QPushButton("按住看原片")
        self.compare.setAutoDefault(False)
        self.compare.pressed.connect(lambda: self.canvas.show_image(photo.preview))
        self.compare.released.connect(self._display)
        header.addWidget(self.compare)
        layout.addLayout(header)
        body = QHBoxLayout()
        self.canvas = PreviewCanvas()
        self.canvas.show_image(photo.preview)
        body.addWidget(self.canvas, 1)
        panel = QWidget()
        panel.setObjectName("details")
        scroll = self.sidebar_scroll = QScrollArea()
        scroll.setObjectName("editScroll")
        scroll.viewport().setObjectName("editViewport")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(panel)
        sidebar = QVBoxLayout(panel)
        sidebar.setContentsMargins(16, 12, 16, 12)
        sidebar.setSpacing(9)
        body.addWidget(scroll)
        layout.addLayout(body, 1)

        def button(text, slot):
            control = QPushButton(text)
            control.setAutoDefault(False)
            control.clicked.connect(slot)
            return control

        def row(*widgets):
            line = QHBoxLayout()
            for widget in widgets:
                line.addWidget(widget)
            sidebar.addLayout(line)

        sidebar.addWidget(note("Photoshop 工程", "section"))
        self.document = QLineEdit()
        self.document.setReadOnly(True)
        self.document.setAccessibleName("当前 PSD")
        self.document.setPlaceholderText("未关联工程")
        self.browse = button("选择 PSD", self._choose)
        row(self.document, self.browse)
        self.edit = button("在 PS 中编辑", self._edit)
        self.create = button("新建分层工程", self._create)
        row(self.edit, self.create)
        self.refresh = button("刷新预览", self._reload)
        self.reveal = button("查看工程目录", self._reveal)
        row(self.refresh, self.reveal)
        self.meta = note()
        self.meta.setMinimumHeight(42)
        sidebar.addWidget(self.meta)
        sidebar.addWidget(note("在 PS 按 Ctrl+S 保存，预览会自动更新。另存为新文件后，请重新选择 PSD。"))
        sidebar.addSpacing(5)
        sidebar.addWidget(note("导出已保存的画面", "section"))
        self.format = QComboBox()
        self.format.setAccessibleName("成品格式")
        for key, title in (("JPEG", "JPEG"), ("PNG", "PNG"), ("TIFF", "TIFF"), ("PSD", "PSD · 保留全部图层的副本")):
            self.format.addItem(title, key)
        sidebar.addWidget(self.format)
        self.quality = QSpinBox()
        self.quality.setAccessibleName("JPEG 质量")
        self.quality.setRange(1, 100)
        self.quality.setValue(98)
        self.quality.setPrefix("JPEG 质量  ")
        self.limit = QCheckBox("限制最长边")
        self.side = QSpinBox()
        self.side.setAccessibleName("最长边")
        self.side.setRange(1, 30000)
        self.side.setValue(3000)
        self.side.setSuffix(" px")
        sidebar.addWidget(self.quality)
        row(self.limit, self.side)
        self.output = QLineEdit(str(output))
        self.output.setAccessibleName("输出文件夹")
        self.location = button("更改目录", self._location)
        row(self.output, self.location)
        self.explain = note()
        sidebar.addWidget(self.explain)
        sidebar.addStretch()
        self.submit = button("导出 PS 成品", self._export)
        self.submit.setObjectName("primary")
        sidebar.addWidget(self.submit)
        self.open_result = button("打开成品目录", self._result)
        self.open_result.hide()
        sidebar.addWidget(self.open_result)
        self.status = note("正在查找与原片匹配的 PSD…", "status")
        self.status.setMinimumHeight(38)
        layout.addWidget(self.status)
        self.format.currentIndexChanged.connect(self._controls)
        self.limit.toggled.connect(self._controls)
        self.watch = QTimer(self)
        self.watch.timeout.connect(self._poll)
        self.watch.start(1000)
        configure_window(self)
        self._run("find", lambda: find_project(photo, workspace, Path(output)), "正在匹配原片与 PSD…")

    def adjust_for_font(self, scale):
        self.sidebar_scroll.setFixedWidth(346 + round(220 * max(0, scale - 1)))

    def _controls(self, *_):
        fmt = self.format.currentData()
        copy = fmt == "PSD"
        ready = self.saved is not None and not self.busy
        self.submit.setEnabled(ready)
        self.compare.setEnabled(ready)
        for widget in (self.browse, self.create, self.format, self.output, self.location):
            widget.setEnabled(not self.busy)
        self.refresh.setEnabled(bool(self.path) and not self.busy)
        self.reveal.setEnabled(bool(self.path) and not self.busy)
        self.edit.setEnabled(ready and bool(self._editable_location()))
        self.limit.setEnabled(not copy and not self.busy)
        self.side.setEnabled(self.limit.isChecked() and self.limit.isEnabled())
        self.quality.setEnabled(fmt == "JPEG" and not self.busy)
        self.explain.setText("完整复制 PSD，保留图层、尺寸和位深。" if copy else
                             "默认按 PSD 画布尺寸导出 8 位 sRGB，不叠加本地调整。" +
                             ("透明处铺白。" if fmt == "JPEG" else ""))

    def _run(self, kind, task, message):
        if self.busy:
            return
        self.busy = True
        self.status.setText(message)
        self._controls()

        def completed(future):
            try:
                value = future.result()
            except Exception as exc:
                self.finished_job.emit(kind, None, str(exc) or type(exc).__name__)
            else:
                self.finished_job.emit(kind, value, "")
        self.pool.submit(task).add_done_callback(completed)

    def _complete(self, kind, value, error):
        self.busy = False
        if error:
            self.status.setText(f"操作未完成。{error}")
            if kind == "read":
                self.canvas.show_message("无法预览此 PSD，请检查下方提示。")
                self.meta.setText("尚未读取有效的合成画面")
        elif kind == "find":
            if value:
                self._bind(value)
            else:
                self.meta.setText("当前显示原片")
                self.status.setText("请选择已有 PSD，或新建分层工程并在 Photoshop 中编辑。")
        elif kind == "create":
            self._bind(value / "手办后期.psd", pending=True)
            if not launch_photoshop(value / "Build-PSD.jsx"):
                self._reveal()
                self.status.setText("已生成交接包。请在 Photoshop 的「文件 → 脚本 → 浏览」运行 Build-PSD.jsx。")
        elif kind == "read":
            if stamp(value.path) != value.stamp:
                self.observed = None
                self.status.setText("检测到新版 PSD，正在等待保存完成。")
            else:
                self.saved = value
                self.observed = value.stamp
                self.waiting = False
                when = datetime.fromtimestamp(value.stamp[0] / 1e9).strftime("%m-%d %H:%M:%S")
                self.meta.setText(f"已保存  {when}   ·   {value.size[0]} × {value.size[1]}\n"
                                  f"RGB {value.depth} 位   ·   {value.profile[:34]}")
                self._display()
                msg = "原片已匹配。" if value.linked else "此 PSD 由你手动关联，缺少可核对的原片记录。"
                if not self._editable_location():
                    msg += " 原片目录里的 PSD 仅供读取。"
                if self.settings and self.settings[0].ai_on and not (value.path.parent / "layer-ai.png").is_file():
                    msg += " 这是已有 PSD。要带入当前 AI 效果，请点「新建分层工程」。"
                self.status.setText(msg + " 当前显示 PS 已保存的画面。")
        elif kind == "export":
            self.last_export = value
            self.open_result.show()
            self.status.setText(f"已导出到 {value}")
        self._controls()

    def _editable_location(self):
        return self.path and not any(self.path.is_relative_to(p.resolve())
                                     for p in (*INPUT_ROOTS, self.photo.path.parent))

    def _display(self):
        if self.saved:
            self.canvas.show_image(self.saved.thumbnail)

    def _bind(self, path, pending=False):
        self.path = path.resolve()
        self.document.setText(self.path.parent.name if self.path.name == "手办后期.psd" else self.path.name)
        self.document.setToolTip(str(self.path))
        self.document.setCursorPosition(0)
        self.saved = self.observed = None
        self.waiting = pending
        self.pending_read = False
        self.open_result.hide()
        if pending:
            self.meta.setText("正在等待 Photoshop 生成 PSD")
            self.status.setText("若 PS 未自动建档，请打开工程目录，在 PS 的「文件 → 脚本 → 浏览」运行 Build-PSD.jsx。")
            self.canvas.show_image(self.photo.preview)
        else:
            self._reload()
        self._controls()

    def _poll(self):
        if self.busy or not self.path:
            return
        if self.waiting:
            log = self.path.parent / "photoshop-run.log"
            try:
                lines = log.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            except OSError:
                lines = []
            if lines and "FAIL at " in lines[-1]:
                self.waiting = False
                self.observed = stamp(self.path)
                self.status.setText("PS 建档失败，请查看工程目录中的 photoshop-run.log。" + lines[-1][:180])
                return
            if lines and not lines[-1].endswith("PASS") and not (self.path.parent / "photoshop-verified.json").is_file():
                self.meta.setText("Photoshop 正在建档\n" + lines[-1].split("|")[-1].strip()[:40])
                return
        current = stamp(self.path)
        if current != self.observed:
            self.observed = current
            self.saved = None
            self._controls()
            self.canvas.show_message("正在等待保存完成…" if current else "PSD 不在原位置，请重新选择。")
            self.meta.setText("文件已变化，等待刷新")
            self.status.setText("检测到文件变化，正在等待保存完成。" if current else "请检查 PSD 位置或重新选择。")
            self.pending_read = bool(current)
        elif current and self.pending_read:
            self._reload()

    def _reload(self):
        if not self.path or self.busy:
            return
        path = self.path
        self.pending_read = False
        self.observed = stamp(path)
        self.saved = None
        self.meta.setText("读取 Photoshop 保存的合成图…")
        self.canvas.show_message("正在读取 PSD…")
        self._run("read", lambda: preview_saved(path, self.photo), "正在读取已保存的画面并校验来源…")

    def _choose(self):
        start = self.path.parent if self.path else Path(self.output.text())
        file, _ = QFileDialog.getOpenFileName(self, "选择 Photoshop 工程", str(start), "Photoshop (*.psd)")
        if file:
            self._bind(Path(file))

    def _location(self):
        folder = QFileDialog.getExistingDirectory(self, "输出文件夹", self.output.text())
        if folder:
            self.output.setText(folder)

    def _edit(self):
        if not self.saved or not self._editable_location():
            return
        if not launch_photoshop(self.path):
            self._reveal()
            self.status.setText("未能启动 Photoshop。请在工程目录中打开 PSD，保存后这里会自动更新。")
        else:
            self.status.setText("已请求 Photoshop 打开工程。按 Ctrl+S 保存后，应用会自动刷新。")

    def _create(self):
        if not self.output.text().strip():
            self.status.setText("请先设置输出目录。")
            return
        root = Path(self.output.text().strip()) / "Photoshop"

        def build():
            if self.settings is not None:
                recipe, masks = self.settings
            else:
                analysis = assess(pixels(self.photo.preview), embedded_depth=bool(self.photo.depth.maps))
                recipe, masks = Recipe(), Masks(analysis.mask).layers
            return build_handoff(self.photo, root, recipe, masks, self.sidecars)

        self._run("create", build, "正在创建独立的分层工程，已有 PSD 保持不变…")

    def _reveal(self):
        if self.path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path.parent)))

    def _result(self):
        if self.last_export:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_export.parent)))

    def _export(self):
        if not self.saved or self.busy:
            return
        if not self.output.text().strip():
            self.status.setText("请先设置输出目录。")
            return
        saved, root = self.saved, Path(self.output.text().strip())
        self.open_result.hide()
        fmt, quality = self.format.currentData(), self.quality.value()
        limit = self.side.value() if self.limit.isChecked() and fmt != "PSD" else None
        self._run("export", lambda: export_saved(saved, self.photo, root, fmt, quality, limit, self.sidecars),
                  "正在核对预览版本并导出 Photoshop 成品…")

    def done(self, result):
        if self.busy:
            self.status.setText("请等待当前读写完成后再关闭。")
            return
        self.watch.stop()
        self.pool.shutdown(wait=True, cancel_futures=True)
        super().done(result)
