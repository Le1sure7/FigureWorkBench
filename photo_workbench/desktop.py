"""Photo library widget and its background reading jobs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
from threading import Event

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal, Slot
from PySide6.QtGui import QFont, QFontDatabase, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from . import __version__
from .aae import Sidecar, read_sidecar
from .catalog import Catalog, PhotoAsset, discover
from .imaging import PhotoPreview, PhotoReadError, load_photo, thumbnail
from .theme import configure_window

USER_ROLE = Qt.ItemDataRole.UserRole
ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter


class Jobs(QObject):
    imported = Signal(object, object, object)
    thumbnail_ready = Signal(object, str, object)
    details_ready = Signal(int, object, object, object)
    full_ready = Signal(int, object, object)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.queries = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Preview")
        self.imports = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Catalog")
        self.thumbnails = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Thumbnail")
        self.detail_cancelled = Event()

    def import_files(self, token: Event, target: Path) -> None:
        try:
            assets = discover(target, token.is_set)
        except (OSError, ValueError) as error:
            self.imported.emit(token, [], error)
        else:
            if not token.is_set():
                self.imported.emit(token, assets, None)

    def load_thumbnails(self, token: Event, targets: list[tuple[str, Path]]) -> None:
        for key, path in targets:
            if token.is_set():
                break
            try:
                data = thumbnail(path)
            except PhotoReadError:
                data = None
            self.thumbnail_ready.emit(token, key, data)

    def load_details(self, request: int, path: Path | None, sidecars: tuple[Path, ...]) -> None:
        self.detail_cancelled.set()
        token = self.detail_cancelled = Event()
        self.queries.submit(self._details, token, request, path, sidecars)

    def _details(self, token: Event, request: int, path: Path | None, sidecars: tuple[Path, ...]) -> None:
        if token.is_set():
            return
        records = [read_sidecar(file) for file in sidecars]
        if token.is_set():
            return
        photo, error = None, None
        if path:
            try:
                photo = load_photo(path)
            except PhotoReadError as failure:
                error = str(failure)
        if not token.is_set():
            self.details_ready.emit(request, photo, records, error)

    def _full(self, token: Event, request: int, path: Path) -> None:
        if token.is_set():
            return
        try:
            photo = load_photo(path, None, read_depth=False)
        except PhotoReadError as error:
            self.full_ready.emit(request, None, str(error))
        else:
            self.full_ready.emit(request, photo.preview, None)

    def load_full(self, request: int, path: Path) -> None:
        self.queries.submit(self._full, self.detail_cancelled, request, path)

    def close(self) -> None:
        self.detail_cancelled.set()
        for pool in (self.imports, self.thumbnails, self.queries):
            pool.shutdown(wait=True, cancel_futures=True)


class PhotoLabel(QLabel):
    def paintEvent(self, event):
        source = self.pixmap()
        if source.isNull():
            return super().paintEvent(event)
        # Paint directly into the visible area, without allocating a giant zoomed bitmap.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(self.rect(), source)
        painter.end()


class PreviewCanvas(QScrollArea):
    zoom_changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("canvas")
        self.setAlignment(ALIGN_CENTER)
        self.setWidgetResizable(False)
        self.setToolTip("Ctrl + 滚轮缩放图片，双击适应窗口\nCtrl + 加号或减号调整字号，Ctrl + 0 恢复默认字号")
        self.label = PhotoLabel(" ")
        self.label.setAlignment(ALIGN_CENTER)
        self.label.setWordWrap(True)
        self.label.setObjectName("canvasLabel")
        self.setWidget(self.label)
        self.pixmap: QPixmap | None = None
        self.actual_size = False
        self.zoom_width = None

    def show_message(self, text: str) -> None:
        self.pixmap = None
        self.zoom_width = None
        self.actual_size = False
        self.label.setText(text)
        self.render_view()

    def show_image(self, data: bytes, actual_size: bool = False, *, reset=False) -> None:
        self.pixmap = QPixmap.fromImage(QImage.fromData(data))
        self.label.setPixmap(self.pixmap)
        self.actual_size = actual_size
        if actual_size:
            self.zoom_width = self.pixmap.width()
        elif reset:
            self.zoom_width = None
        self.render_view()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.render_view()

    def render_view(self) -> None:
        viewport = self.maximumViewportSize()
        if self.pixmap is None or self.pixmap.isNull():
            self.label.resize(viewport)
        elif self.zoom_width is not None:
            width = round(self.zoom_width)
            height = max(1, round(width * self.pixmap.height() / self.pixmap.width()))
            self.label.resize(width, height)
        elif viewport.width() > 48 and viewport.height() > 48:
            target = viewport - QSize(40, 40)
            target = target.boundedTo(self.pixmap.size())
            self.label.resize(self.pixmap.size().scaled(target, Qt.AspectRatioMode.KeepAspectRatio))

    def wheelEvent(self, event):
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return super().wheelEvent(event)
        event.accept()
        point = event.position().toPoint()
        local = self.label.mapFrom(self.viewport(), point)
        if self.pixmap is None or self.pixmap.isNull() or not self.label.rect().contains(local):
            return
        steps = event.angleDelta().y() / 120 or event.pixelDelta().y() / 100
        if not steps:
            return
        x, y = local.x() / self.label.width(), local.y() / self.label.height()
        width = (self.zoom_width or self.label.width()) * 1.2 ** max(-8, min(8, steps))
        aspect = self.pixmap.width() / max(self.pixmap.width(), self.pixmap.height())
        self.zoom_width = max(1, min(30000 * aspect, max(32 * aspect, width)))
        self.actual_size = False
        self.render_view()
        self.horizontalScrollBar().setValue(round(x * self.label.width() - point.x()))
        self.verticalScrollBar().setValue(round(y * self.label.height() - point.y()))
        self.zoom_changed.emit(True)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.zoom_width is not None:
            self.zoom_width = None
            self.actual_size = False
            self.render_view()
            self.zoom_changed.emit(False)
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


def _label(text: str, name: str) -> QLabel:
    widget = QLabel(text)
    widget.setObjectName(name)
    return widget


def _inspection() -> QPlainTextEdit:
    text = QPlainTextEdit()
    text.setReadOnly(True)
    text.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    text.setAccessibleName("照片详情")
    return text


def _value(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def describe_sidecars(records: list[Sidecar]) -> str:
    panels = ["AI 修图可结合已验证的原片视差，参考 AAE 的光圈和对焦框。其他 Apple 编辑仅供查看。"]
    hashes: dict[str, str] = {}
    for record in records:
        lines = [record.path.name, record.status]
        if record.sha256 and record.sha256 in hashes:
            lines.append(f"与 {hashes[record.sha256]} 内容完全相同。")
        elif record.sha256:
            hashes[record.sha256] = record.path.name
        if record.outer:
            lines.extend(f"{key}  {_value(item)}" for key, item in record.outer.items())
        if record.error:
            lines.append(record.error)
        if record.payload_format:
            lines.extend(("", f"载荷格式  {record.payload_format}"))
        if record.metadata:
            lines.extend(f"{key}  {_value(item)}" for key, item in record.metadata.items())
        for edit in record.edits:
            enabled = {True: "已启用", False: "已关闭", None: "状态未知"}[edit.enabled]
            lines.extend(("", f"{edit.identifier} · {enabled}"))
            if edit.version:
                lines.append(f"版本  {edit.version}")
            lines.extend(f"{key}  {_value(value)}" for key, value in edit.settings.items())
            if edit.uninterpreted:
                lines.append(f"未解释  {', '.join(edit.uninterpreted)}")
        if record.uninterpreted:
            lines.append(f"\n记录中未解释的字段  {', '.join(record.uninterpreted)}")
        panels.append("\n".join(lines))
    if not records:
        panels.append("此条目没有关联的 AAE。")
    return "\n\n".join(panels)


def describe_asset(asset: PhotoAsset, photo: PhotoPreview | None, error: str | None = None) -> str:
    lines: list[str] = []
    if photo:
        lines.extend((
            "当前图片",
            f"{photo.image_format}  ·  {photo.size[0]} × {photo.size[1]}",
            f"输入位深  {photo.bit_depth} 位" if photo.bit_depth is not None else "输入位深未知",
            f"EXIF 方向  {photo.orientation}" if photo.orientation is not None else "EXIF 方向无记录",
            f"位置  {photo.path}",
            "",
            "拍摄与色彩",
        ))
        lines.extend(f"{name}  {value}" for name, value in photo.camera.items())
        lines.extend((photo.color, "", f"嵌入深度  {photo.depth.status}", photo.depth.detail))
        for index, depth in enumerate(photo.depth.maps, 1):
            size = f"{depth.size[0]} × {depth.size[1]}"
            lines.append(f"深度图 {index}  {size} · {depth.mode} · {depth.kind}")
            types = {0: "均匀量化逆 Z", 1: "均匀量化视差", 2: "均匀量化 Z", 3: "非均匀量化视差"}
            encoding = depth.encoding.get("representation_type")
            if encoding is not None:
                lines.append(f"编码  {types.get(encoding, str(encoding))}")
            if depth.sample_range:
                lines.append(f"像素样本范围  {depth.sample_range[0]} – {depth.sample_range[1]}")
            lines.extend(f"{key}  {value:.6g}" for key, value in depth.encoding.items() if key != "representation_type")
        if photo.auxiliary:
            lines.extend(("", "HEIF 辅助项"))
            lines.extend(f"{name}  {amount}" for name, amount in photo.auxiliary.items())
    elif error:
        lines.append(error)
    if lines:
        lines.append("")
    lines.extend(("关联文件", f"目录  {asset.files[0].parent}"))
    if len(asset.originals) > 1 and not asset.selected:
        lines.append("有多个原片候选。可查看各个版本，再选择「设为原片」。")
    if not asset.originals and asset.edited:
        lines.append("只有 Apple 编辑版，当前未找到原片。")
    if not asset.originals and not asset.edited and asset.sidecars:
        lines.append("未找到匹配照片，AAE 记录仍可查看。")
    for path in asset.originals:
        label = "原片" if path == asset.primary else "原片候选"
        lines.append(f"{label}  {path.name}")
    lines.extend(f"Apple 编辑版  {path.name}" for path in asset.edited)
    lines.extend(f"AAE 编辑记录  {path.name}" for path in asset.sidecars)
    lines.extend(f"RAW 暂未支持  {path.name}" for path in asset.raw)
    return "\n".join(lines)


class MainWindow(QMainWindow):
    def __init__(self, workspace: Path) -> None:
        super().__init__()
        from .project import INPUT_ROOTS
        if not workspace.is_dir() and workspace.exists():
            raise OSError(f"工作区路径指向文件：{workspace}")
        try:
            self.catalog = Catalog(workspace / "catalog.sqlite3")
            assets = self.catalog.assets()
            INPUT_ROOTS.update(path.parent for asset in assets for path in asset.files)
        except sqlite3.Error as error:
            raise RuntimeError(str(error)) from error
        self.jobs = Jobs(self)
        self.workspace = workspace
        self.import_token: Event | None = None
        self.thumb_token = Event()
        self.request = 0
        self.asset: PhotoAsset | None = None
        self.photo: PhotoPreview | None = None
        self.assets: dict[str, PhotoAsset] = {}
        self.rows: dict[str, QListWidgetItem] = {}
        self.setWindowTitle(f"手办照片库 · FigureWorkbench {__version__}")
        bounds = self.screen().availableGeometry()
        self.resize(min(1330, bounds.width() - 28), min(830, bounds.height() - 58))
        self.setMinimumSize(780, 460)
        windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        font_id = QFontDatabase.addApplicationFont(str(windows_fonts / "msyh.ttc"))
        families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
        self.setFont(QFont("Microsoft YaHei UI" if "Microsoft YaHei UI" in families else
                           families[0] if families else "Segoe UI", 10))
        self._build()
        configure_window(self)
        self.jobs.imported.connect(self._imported)
        self.jobs.thumbnail_ready.connect(self._thumbnail_ready)
        self.jobs.details_ready.connect(self._details_ready)
        self.jobs.full_ready.connect(self._full_ready)
        self.populate(assets)

    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        body = QVBoxLayout(root)
        body.setContentsMargins(18, 14, 18, 12)
        body.setSpacing(12)
        self.setCentralWidget(root)

        header = QHBoxLayout()
        header.addWidget(_label("手办照片库", "appTitle"))
        header.addStretch()
        self.photoshop = QPushButton("PS 精修与导出")
        self.ai = QPushButton("AI 修图")
        self.ai.setEnabled(False)
        self.ai.clicked.connect(lambda: self._open_editor(auto=False, ai=True))
        header.addWidget(self.ai)
        self.photoshop.setEnabled(False)
        self.photoshop.clicked.connect(self._open_photoshop)
        header.addWidget(self.photoshop)
        self.open_folder = QPushButton("打开文件夹")
        self.open_folder.setObjectName("primary")
        self.open_file = QPushButton("打开照片")
        self.cancel = QPushButton("取消导入")
        self.cancel.hide()
        for button in (self.cancel, self.open_file, self.open_folder):
            header.addWidget(button)
        body.addLayout(header)
        self.open_folder.clicked.connect(self._select_folder)
        self.open_file.clicked.connect(self._select_file)
        self.cancel.clicked.connect(self._cancel_import)

        panels = QSplitter()
        panels.setChildrenCollapsible(False)
        body.addWidget(panels, 1)
        left, left_layout = self._panel("gallery")
        mid, mid_layout = self._panel("preview")
        right, right_layout = self._panel("details")
        for panel in (left, mid, right):
            panels.addWidget(panel)
        left.setMinimumWidth(175)
        mid.setMinimumWidth(325)
        right.setMinimumWidth(218)
        panels.setSizes([248, 695, 330])
        panels.setStretchFactor(1, 1)

        gallery_header = QHBoxLayout()
        gallery_header.addWidget(_label("照片", "section"))
        gallery_header.addStretch()
        self.count = _label("0 项", "muted")
        gallery_header.addWidget(self.count)
        left_layout.addLayout(gallery_header)
        self.search = QLineEdit()
        self.search.setPlaceholderText("按文件名筛选")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        left_layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("photoList")
        self.list.setIconSize(QSize(52, 48))
        self.list.setUniformItemSizes(True)
        self.list.setSpacing(4)
        self.list.currentItemChanged.connect(self._select_item)
        left_layout.addWidget(self.list, 1)

        self.title = _label("照片预览", "section")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        mid_layout.addWidget(self.title)
        self.preview_panel = mid
        self.toolbar = QHBoxLayout()
        toolbar = QHBoxLayout()
        actions = QHBoxLayout()
        self.toolbar.addLayout(toolbar, 1)
        self.toolbar.addLayout(actions)
        self.versions = QComboBox()
        self.versions.setAccessibleName("照片版本")
        self.versions.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.versions.setMinimumContentsLength(10)
        self.versions.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.versions.currentIndexChanged.connect(self._select_version)
        self.confirm_original = QPushButton("设为原片")
        self.confirm_original.clicked.connect(self._set_original)
        self.mode = QComboBox()
        self.mode.setAccessibleName("预览内容")
        self.mode.currentIndexChanged.connect(self._show_preview)
        self.zoom = QPushButton("1∶1")
        self.zoom.setToolTip("查看原图像素尺寸")
        self.zoom.clicked.connect(self._zoom)
        self.edit = QPushButton("分析与后期")
        self.edit.clicked.connect(self._open_editor)
        self.export = QPushButton("直接导出")
        self.export.clicked.connect(lambda: self._open_editor(auto=False))
        for control in (self.versions, self.confirm_original, self.mode):
            toolbar.addWidget(control)
        for control in (self.zoom, self.edit, self.export):
            actions.addWidget(control)
        mid_layout.addLayout(self.toolbar)
        mid.installEventFilter(self)
        self.canvas = PreviewCanvas()
        self.canvas.zoom_changed.connect(self._zoom_changed)
        mid_layout.addWidget(self.canvas, 1)
        self.image_label = _label("", "muted")
        self.image_label.setWordWrap(True)
        mid_layout.addWidget(self.image_label)

        right_layout.addWidget(_label("照片详情", "section"))
        self.tabs = QTabWidget()
        self.tab_metadata = _inspection()
        self.tab_sidecars = _inspection()
        self.tab_sidecars.setAccessibleName("AAE 编辑记录")
        self.tabs.addTab(self.tab_metadata, "文件与深度")
        self.tabs.addTab(self.tab_sidecars, "AAE")
        right_layout.addWidget(self.tabs, 1)

        bottom = QHBoxLayout()
        self.status = _label("原片和 AAE 以只读方式打开", "muted")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bottom.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(150, 5)
        self.progress.hide()
        bottom.addWidget(self.progress)
        body.addLayout(bottom)

    def adjust_for_font(self, scale):
        self.toolbar_threshold = round(605 * max(1, scale))
        self.preview_panel.setMinimumWidth(325 + round(215 * max(0, scale - 1)))
        self.setMinimumWidth(780 + round(215 * max(0, scale - 1)))
        self._layout_toolbar()

    def _layout_toolbar(self):
        direction = QHBoxLayout.Direction
        compact = self.preview_panel.width() < getattr(self, "toolbar_threshold", 605)
        self.toolbar.setDirection(direction.TopToBottom if compact else direction.LeftToRight)

    def eventFilter(self, watched, event):
        if watched is self.preview_panel and event.type() == QEvent.Type.Resize:
            self._layout_toolbar()
        return super().eventFilter(watched, event)

    @staticmethod
    def _panel(name: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName(name)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)
        return frame, layout

    @Slot()
    def _select_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "打开照片文件夹", self._start_path())
        if folder:
            self.start_import(Path(folder))

    @Slot()
    def _select_file(self) -> None:
        file, _ = QFileDialog.getOpenFileName(
            self, "打开照片或 AAE", self._start_path(),
            "照片与编辑记录 (*.heic *.heif *.jpg *.jpeg *.png *.aae *.dng)",
        )
        if file:
            self.start_import(Path(file))

    def _start_path(self) -> str:
        return str(self.asset.files[0].parent) if self.asset else ""

    def start_import(self, target: Path) -> None:
        from .project import INPUT_ROOTS
        INPUT_ROOTS.add((target if target.is_dir() else target.parent).resolve())
        if self.import_token is not None:
            self.import_token.set()
        token = self.import_token = Event()
        self.open_file.setEnabled(False)
        self.open_folder.setEnabled(False)
        self.cancel.show()
        self.progress.show()
        self.status.setText(f"正在查找照片  {target}")
        self.jobs.imports.submit(self.jobs.import_files, token, target)

    @Slot()
    def _cancel_import(self) -> None:
        if self.import_token:
            self.import_token.set()
        self._end_import()
        self.status.setText("已取消导入")

    def _end_import(self) -> None:
        self.import_token = None
        self.open_file.setEnabled(True)
        self.open_folder.setEnabled(True)
        self.cancel.hide()
        self.progress.hide()

    @Slot(object, object, object)
    def _imported(self, token: Event, assets: list[PhotoAsset], error: Exception | None) -> None:
        if token is not self.import_token:
            return
        self._end_import()
        if error:
            self.status.setText(f"导入失败  {error}")
            return
        if not assets:
            self.status.setText("所选位置没有可导入的文件")
            return
        try:
            self.catalog.add(assets)
            key = assets[0].key if len(assets) == 1 else self.asset.key if self.asset else None
            self.populate(self.catalog.assets(), key)
        except (OSError, sqlite3.Error) as failure:
            self.status.setText(f"无法保存目录  {failure}")
            return
        self.status.setText(f"已检查 {len(assets)} 项  ·  原片和 AAE 以只读方式打开")

    def populate(self, assets: list[PhotoAsset], select: str | None = None) -> None:
        self.thumb_token.set()
        self.thumb_token = Event()
        self.assets = {asset.key: asset for asset in assets}
        self.rows.clear()
        self.list.blockSignals(True)
        self.list.clear()
        thumbnails: list[tuple[str, Path]] = []
        chosen = None
        for asset in assets:
            path = asset.primary or (asset.originals or asset.edited or (None,))[0]
            subtitle = path.suffix.upper().lstrip(".") if path else ("AAE" if asset.sidecars else "DNG")
            extras = [subtitle]
            if asset.sidecars:
                extras.append(f"{len(asset.sidecars)} 份 AAE" if path else "单独记录")
            if asset.edited and asset.originals:
                extras.append("编辑版")
            if len(asset.originals) > 1 and not asset.selected:
                extras.append("待确认")
            item = QListWidgetItem(f"{asset.title}\n{' · '.join(extras)}")
            item.setSizeHint(QSize(120, 59))
            item.setData(USER_ROLE, asset.key)
            item.setToolTip("\n".join(str(file) for file in asset.files))
            self.list.addItem(item)
            self.rows[asset.key] = item
            if select == asset.key:
                chosen = item
            if path:
                thumbnails.append((asset.key, path))
        self._filter(self.search.text())
        self.list.blockSignals(False)
        self.list.setCurrentRow(-1)
        if chosen and chosen.isHidden():
            self.search.clear()
        first = chosen or next((row for row in self.rows.values() if not row.isHidden()), None)
        if first:
            self.list.setCurrentItem(first)
        else:
            self._select_item(None, None)
        self.jobs.thumbnails.submit(self.jobs.load_thumbnails, self.thumb_token, thumbnails)

    @Slot(str)
    def _filter(self, text: str) -> None:
        query = text.casefold().strip()
        visible = []
        for key, item in self.rows.items():
            hit = not query or any(query in path.name.casefold() for path in self.assets[key].files)
            item.setHidden(not hit)
            if hit:
                visible.append(item)
        count = len(visible)
        self.count.setText(f"{count} / {len(self.rows)} 项" if query else f"{count} 项")
        if not self.list.currentItem() or self.list.currentItem().isHidden():
            self.list.setCurrentItem(visible[0] if visible else None)

    @Slot(object, str, object)
    def _thumbnail_ready(self, token: Event, key: str, data: bytes | None) -> None:
        if token is self.thumb_token and data and key in self.rows:
            self.rows[key].setIcon(QIcon(QPixmap.fromImage(QImage.fromData(data))))

    def _select_item(self, item: QListWidgetItem | None, previous) -> None:
        self.asset = self.assets.get(item.data(USER_ROLE)) if item else None
        self.versions.blockSignals(True)
        self.versions.clear()
        if self.asset:
            self.title.setText(self.asset.title)
            paths = (*self.asset.originals, *self.asset.edited)
            for path in paths:
                label = "Apple 编辑版" if path in self.asset.edited else "原片" if path == self.asset.primary else "原片候选"
                self.versions.addItem(f"{label} / {path.name}", str(path))
            default = self.asset.primary
            if default in paths:
                self.versions.setCurrentIndex(paths.index(default))
        else:
            self.title.setText("照片预览")
        self.versions.setEnabled(self.versions.count() > 1)
        self.versions.blockSignals(False)
        self._select_version()

    @Slot()
    def _set_original(self) -> None:
        if self.asset is None or self.versions.currentData() is None:
            return
        try:
            self.catalog.choose(self.asset, Path(self.versions.currentData()))
            self.populate(self.catalog.assets(), self.asset.key)
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "未能更新原片", str(error))

    @Slot()
    def _select_version(self) -> None:
        self.request += 1
        self.photo = None
        self.zoom.setEnabled(False)
        self.edit.setEnabled(False)
        self.photoshop.setEnabled(False)
        self.export.setEnabled(False)
        self.ai.setEnabled(False)
        self.zoom.setText("1∶1")
        self.image_label.clear()
        self.mode.blockSignals(True)
        self.mode.clear()
        self.mode.setEnabled(False)
        self.mode.blockSignals(False)
        value = self.versions.currentData()
        path = Path(value) if value else None
        self.confirm_original.setVisible(bool(
            self.asset and path in self.asset.originals and
            len(self.asset.originals) > 1 and path != self.asset.selected
        ))
        if self.asset is None:
            self.canvas.show_message("打开文件夹或选取照片")
            self.tab_metadata.clear()
            self.tab_sidecars.clear()
            self.jobs.detail_cancelled.set()
            return
        self.canvas.show_message("正在读取照片…" if path else "这个条目没有可预览的照片")
        self.tab_metadata.setPlainText(describe_asset(self.asset, None))
        self.tab_sidecars.setPlainText("正在读取编辑记录…" if self.asset.sidecars else describe_sidecars([]))
        self.jobs.load_details(self.request, path, self.asset.sidecars)

    @Slot(int, object, object, object)
    def _details_ready(self, request: int, photo: PhotoPreview | None, records: list[Sidecar], error: str | None) -> None:
        if request != self.request or self.asset is None:
            return
        self.photo = photo
        self.tab_metadata.setPlainText(describe_asset(self.asset, photo, error))
        self.tab_sidecars.setPlainText(describe_sidecars(records))
        if photo is None:
            if error:
                self.canvas.show_message("无法预览\n" + error)
            return
        self.mode.blockSignals(True)
        self.mode.addItem("照片")
        for index, _ in enumerate(photo.depth.maps, 1):
            self.mode.addItem("深度图" if len(photo.depth.maps) == 1 else f"深度图 {index}")
        self.edit.setEnabled(True)
        self.photoshop.setEnabled(True)
        self.ai.setEnabled(True)
        self.export.setEnabled(True)
        self.mode.setEnabled(bool(photo.depth.maps))
        self.mode.blockSignals(False)
        self._show_preview()

    @Slot()
    def _show_preview(self) -> None:
        if not self.photo:
            return
        index = self.mode.currentIndex()
        self._zoom_changed(False)
        if index > 0:
            depth = self.photo.depth.maps[index - 1]
            self.canvas.show_image(depth.preview, reset=True)
            self.image_label.setText(f"{depth.size[0]} × {depth.size[1]}  ·  深度编码预览，方向与主图对齐待验证")
        else:
            self.canvas.show_image(self.photo.preview, reset=True)
            self.image_label.setText(f"{self.photo.size[0]} × {self.photo.size[1]}  ·  {self.photo.color}")

    def _zoom_changed(self, zoomed):
        self.zoom.setText("适应" if zoomed else "1∶1")
        self.zoom.setToolTip("恢复适应窗口" if zoomed else "查看原图像素尺寸")
        self.zoom.setEnabled(zoomed or self.mode.currentIndex() == 0)

    @Slot()
    def _zoom(self) -> None:
        if self.photo is None:
            return
        if self.canvas.zoom_width is not None:
            self._show_preview()
            return
        self.zoom.setEnabled(False)
        self.status.setText("正在读取原尺寸预览…")
        self.jobs.load_full(self.request, self.photo.path)

    @Slot(int, object, object)
    def _full_ready(self, request: int, data: bytes | None, error: str | None) -> None:
        if request != self.request:
            return
        if self.mode.currentIndex() != 0:
            self.status.setText("正在查看嵌入深度图")
            return
        self.zoom.setEnabled(True)
        if data:
            self.canvas.show_image(data, actual_size=True)
            self._zoom_changed(True)
        self.status.setText(f"无法读取原尺寸  {error}" if error else "原尺寸预览  ·  拖动滚动条查看细节")

    @Slot()
    def _open_photoshop(self):
        if self.photo is None:
            return
        from .ps_dialog import PhotoshopDialog
        dialog = PhotoshopDialog(self.photo, self.workspace, self, self.asset.sidecars if self.asset else ())
        dialog.exec()
        dialog.deleteLater()

    @Slot()
    def _open_editor(self, *, auto=True, ai=False) -> None:
        if self.photo is None:
            return
        from .editor import EditorDialog
        editor = EditorDialog(self.photo, self.workspace, self, self.asset.sidecars if self.asset else (), auto=auto)
        if ai:
            editor.run_ai()
        editor.exec()
        editor.deleteLater()

    def closeEvent(self, event) -> None:
        if self.import_token:
            self.import_token.set()
        self.thumb_token.set()
        self.jobs.close()
        super().closeEvent(event)
