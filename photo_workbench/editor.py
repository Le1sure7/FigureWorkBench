"""Local analysis workspace opened from a catalog photo."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
from PySide6.QtCore import QEvent, QLocale, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSlider, QSpinBox, QSplitter, QTabWidget, QVBoxLayout, QWidget,
    QAbstractSpinBox, QSizePolicy,
)

from .analysis import Assessment, Box, assess, fit_rgb, overlay, pixels, png
from .ai_retouch import Plan, UncertainSubject, propose
from .apple_depth import read_apple_depth
from .theme import configure_window
import numpy as np
from PIL import Image
from .depth import (DepthResult, DepthSettings, DepthSuggestion, Masks,
                    render, resize_mask, suggest_depth)
from .handoff import build_handoff
from .imaging import PhotoPreview, PhotoReadError
from .postprocess import Color, Recipe, effects, suggest_color
from .project import (DEFAULT_OUTPUT, audit, export_photo, geometry_for, new_folder,
                      restore_recipe, safe_destination, save_recipe)

GRADES = {
    "A": "建议使用景深",
    "B": "可以轻微虚化",
    "C": "建议保留原样",
}


@dataclass(frozen=True)
class AIResult:
    plan: Plan | None
    color: Color
    backup: Path | None
    depth: DepthSuggestion | None
    warning: str = ""


@dataclass(frozen=True)
class AppleImport:
    mask: np.ndarray
    depth: DepthSuggestion
    backup: Path | None


class EditorDialog(QDialog):
    job_done = Signal(object, object)

    def __init__(self, photo: PhotoPreview, workspace: Path, parent: QWidget, sidecars=(), *, auto=True) -> None:
        super().__init__(parent)
        from .desktop import PreviewCanvas
        self.photo = photo
        self.workspace = workspace
        self.sidecars = sidecars
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Full-size job")
        self.busy = False
        self._updating_ai = False
        self._manual_depth = False
        self.apple_depth_source = ""
        self.job_done.connect(self._complete_job)
        self.rgb = pixels(photo.preview)
        self.box: Box | None = None
        self.result: Assessment | None = None
        self.masks: Masks | None = None
        self.effect: DepthResult | None = None
        self.focus = None
        self.stroke = None
        self.drag_start: tuple[float, float] | None = None
        self.setWindowTitle(f"分析与后期  /  {photo.path.name}")
        self.setObjectName("root")
        self.setLocale(QLocale.c())
        bounds = self.screen().availableGeometry()
        self.resize(min(1180, bounds.width() - 30), min(805, bounds.height() - 58))

        layout = QVBoxLayout(self)
        tools = QHBoxLayout()
        self.view = QComboBox()
        self.view.addItems(("原图", "主体识别", "主体蒙版", "景深试样", "保护区", "当前后期", "增强／修复区", "AI 主体范围"))
        self.view.addItem("Apple 视差图")
        self.view.currentIndexChanged.connect(self.show_view)
        self.box_tool = QPushButton("框选主体")
        self.box_tool.setCheckable(True)
        self.box_tool.toggled.connect(self._box_mode)
        self.restart = QPushButton("自动分析")
        self.restart.clicked.connect(self._restart)
        self.transparent = QCheckBox("保护透明件与细小配件")
        self.transparent.setChecked(True)
        self.transparent.toggled.connect(lambda: self.analyze(reset=False))
        tools.addWidget(self.view)
        tools.addWidget(self.box_tool)
        tools.addWidget(self.restart)
        tools.addStretch()
        tools.addWidget(self.transparent)
        layout.addLayout(tools)

        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        self.canvas = PreviewCanvas()
        self.canvas.label.installEventFilter(self)
        splitter.addWidget(self.canvas)
        panel = self.edit_panel = QWidget()
        panel.setObjectName("editPanel")
        right = self.right = QVBoxLayout(panel)
        self.grade = QLabel("照片后期")
        self.grade.setObjectName("section")
        self.grade.setWordWrap(True)
        right.addWidget(self.grade)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.controls = QTabWidget()
        self.controls.setObjectName("editTabs")
        self.controls.addTab(self.report, "分析")
        self.depth_tab = self.controls.addTab(self._scroll(self._depth_controls()), "景深")
        self.adjustment_tab = self.controls.addTab(self._scroll(self._adjustment_controls()), "后期")
        self.ai_tab = self.controls.addTab(self._scroll(self._ai_controls()), "AI 修图")
        self.controls.addTab(self._scroll(self._export_controls()), "导出")
        right.addWidget(self.controls, 1)
        splitter.addWidget(panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([780, 365])
        layout.addWidget(splitter, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.preview_depth)
        self.tone_timer = QTimer(self)
        self.tone_timer.setSingleShot(True)
        self.tone_timer.timeout.connect(self.show_view)
        configure_window(self)
        if auto:
            self.analyze()
            if self.masks is None:
                self._empty_masks()
        else:
            self._empty_masks()
            self.controls.setCurrentIndex(self.controls.count() - 1)
            self.show_view()
        self.initial_subject = self.masks.layers["subject"].copy()

    def adjust_for_font(self, scale):
        self.edit_panel.setMinimumWidth(325 + round(195 * max(0, scale - 1)))
        for label in self.edit_panel.findChildren(QLabel, "sliderLabel"):
            label.setFixedWidth(round(88 * scale))
        for number in self.edit_panel.findChildren(QSpinBox, "sliderNumber"):
            number.setFixedWidth(max(45, round(48 * scale)))

    @staticmethod
    def _scroll(page):
        page.setObjectName("editPage")
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        page.layout().setContentsMargins(8, 10, 9, 12)
        page.layout().setSpacing(8)
        area = QScrollArea()
        area.setObjectName("editScroll")
        area.viewport().setObjectName("editViewport")
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(page)
        page.setAutoFillBackground(False)
        return area

    def _make_slider(self, layout, title, start, end, value):
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("sliderLabel")
        label.setWordWrap(True)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setAccessibleName(title)
        slider.setRange(start, end)
        slider.setValue(value)
        number = QSpinBox()
        number.setObjectName("sliderNumber")
        number.setAccessibleName(title + "数值")
        number.setLocale(QLocale.c())
        number.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        number.setRange(start, end)
        number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        number.setValue(value)
        slider.valueChanged.connect(number.setValue)
        number.valueChanged.connect(slider.setValue)
        slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        slider.installEventFilter(self)
        number.installEventFilter(self)
        row.addWidget(label)
        row.addWidget(slider, 1)
        row.addWidget(number)
        layout.addLayout(row)
        return slider

    def _depth_controls(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.adopt_depth = QCheckBox("在预览和导出中应用景深")
        self.adopt_depth.toggled.connect(self._current_preview_changed)
        self.adopt_depth.toggled.connect(self._mark_depth_edited)
        layout.addWidget(self.adopt_depth)
        self.apple_import = QPushButton("导入 Apple 景深…")
        self.apple_import.clicked.connect(self._import_apple)
        layout.addWidget(self.apple_import)
        self.apple_info = QLabel()
        self.apple_info.setWordWrap(True)
        self.apple_info.setTextFormat(Qt.TextFormat.PlainText)
        self.apple_info.setObjectName("muted")
        self._show_apple_source()
        layout.addWidget(self.apple_info)
        self.strength = self._make_slider(layout, "强度", 0, 100, 36)
        self.span = self._make_slider(layout, "景深范围", 2, 75, 20)
        self.feather = self._make_slider(layout, "边缘羽化", 0, 12, 2)
        for slider in (self.strength, self.span, self.feather):
            slider.valueChanged.connect(self._schedule_preview)
            slider.valueChanged.connect(self._mark_depth_edited)
        self.brush = QComboBox()
        self.brush.addItems(("浏览", "加主体／修复边缘", "减主体／清理边缘", "保护区域", "清除保护", "设定焦点",
                             "标记增强区域", "清除增强区域", "标记背景小污点", "清除修复区域"))
        self.brush.currentIndexChanged.connect(self._brush_changed)
        layout.addWidget(self.brush)
        self.brush_size = self._make_slider(layout, "笔刷宽度", 1, 16, 3)
        row = QHBoxLayout()
        for label, control in (("撤销笔刷", "undo"), ("重做笔刷", "redo")):
            button = QPushButton(label)
            button.clicked.connect(lambda _checked, action=control: self._history(action))
            row.addWidget(button)
        layout.addLayout(row)
        external = QPushButton("导入灰度主体蒙版")
        external.clicked.connect(self._load_mask)
        layout.addWidget(external)
        self.depth_status = QLabel("")
        self.depth_status.setWordWrap(True)
        layout.addWidget(self.depth_status)
        layout.addStretch(1)
        return page

    def _adjustment_controls(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.apply_color = QCheckBox("启用色彩调整")
        self.apply_detail = QCheckBox("启用局部细节")
        self.apply_repair = QCheckBox("启用背景污点修复")
        for box in (self.apply_color, self.apply_detail, self.apply_repair):
            box.toggled.connect(self._current_preview_changed)
            layout.addWidget(box)
        preview = QPushButton("预览当前后期")
        preview.clicked.connect(lambda: self.view.setCurrentIndex(5))
        layout.addWidget(preview)
        parameters = layout
        self.color_sliders = {}
        labels = {"exposure": "曝光 ×0.01 EV", "temperature": "色温", "tint": "色调",
                  "highlights": "高光", "shadows": "阴影", "contrast": "对比度", "whites": "白色色阶",
                  "blacks": "黑色色阶", "vibrance": "自然饱和度", "red": "红色平衡", "blue": "蓝色平衡",
                  "mid_curve": "曲线中间调"}
        for field, label in labels.items():
            limit = 200 if field == "exposure" else 100
            slider = self._make_slider(parameters, label, -limit, limit, 0)
            slider.valueChanged.connect(self._current_preview_changed)
            self.color_sliders[field] = slider
        self.detail_amount = self._make_slider(parameters, "局部增强", 0, 100, 20)
        self.repair_radius = self._make_slider(parameters, "修复半径", 1, 12, 3)
        self.denoise = self._make_slider(parameters, "背景降噪", 0, 100, 0)
        self.denoise.valueChanged.connect(self._current_preview_changed)
        self.detail_amount.valueChanged.connect(self._current_preview_changed)
        self.repair_radius.valueChanged.connect(self._current_preview_changed)
        label = QLabel("增强和修复只作用于笔刷指定的区域。使用「景深」页的笔刷标记。")
        label.setWordWrap(True)
        layout.addWidget(label)
        for title, handler in (("PS 精修与导出", self._open_ps), ("仅生成 Photoshop 交接包", self._handoff),
                               ("保存本地工程", self._save_project), ("打开已有工程参数", self._restore)):
            button = QPushButton(title)
            button.clicked.connect(handler)
            layout.addWidget(button)
        layout.addStretch()
        return page

    def _ai_controls(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.ai_run = QPushButton("一键 AI 修图")
        self.ai_run.setObjectName("primary")
        self.ai_run.clicked.connect(self.run_ai)
        layout.addWidget(self.ai_run)
        self.ai_report = QLabel()
        self.ai_report.setWordWrap(True)
        self.ai_report.setObjectName("aiReadout")
        layout.addWidget(self.ai_report)
        actions = QHBoxLayout()
        self.ai_adjust = QPushButton("微调后期参数")
        self.ai_adjust.clicked.connect(lambda: self._edit_tab(self.adjustment_tab))
        self.ai_depth_edit = QPushButton("微调景深")
        self.ai_depth_edit.clicked.connect(lambda: self._edit_tab(self.depth_tab))
        actions.addWidget(self.ai_adjust)
        actions.addWidget(self.ai_depth_edit)
        layout.addLayout(actions)
        self.ai_depth = QCheckBox("应用景深并用于导出")
        self.ai_depth.toggled.connect(self.adopt_depth.setChecked)
        self.adopt_depth.toggled.connect(self.ai_depth.setChecked)
        self.ai_depth.clicked.connect(self._ai_preview)
        layout.addWidget(self.ai_depth)
        self.ai_on = QCheckBox("启用 AI 局部效果并用于导出")
        self.ai_on.toggled.connect(self._ai_preview)
        layout.addWidget(self.ai_on)
        self.ai_sliders = {}
        self.ai_parameters = QWidget()
        parameters = QVBoxLayout(self.ai_parameters)
        parameters.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.ai_parameters)
        for name, title, initial in (("ai_amount", "整体强度", 80), ("ai_lift", "主体暗部", 0),
                                     ("ai_lights", "压低高光", 0), ("ai_texture", "雕刻细节", 0),
                                     ("ai_noise", "背景降噪", 0)):
            slider = self._make_slider(parameters, title, 0, 100, initial)
            slider.valueChanged.connect(self._ai_preview)
            self.ai_sliders[name] = slider
        row = QHBoxLayout()
        self.ai_compare = QPushButton("按住看原片")
        self.ai_compare.pressed.connect(self._show_original)
        self.ai_compare.released.connect(self._ai_preview)
        self.ai_show = QPushButton("查看 AI 范围")
        self.ai_show.clicked.connect(lambda: self.view.setCurrentIndex(7))
        row.addWidget(self.ai_compare)
        row.addWidget(self.ai_show)
        layout.addLayout(row)
        self.ai_mask = QPushButton("将 AI 范围用作景深主体")
        self.ai_mask.clicked.connect(self._apply_ai_subject)
        layout.addWidget(self.ai_mask)
        tip = QLabel("「后期」页可单独调整或关闭色彩。请在「景深」页用保护笔刷标记不希望调整的区域。")
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        layout.addWidget(tip)
        ps = QPushButton("PS 精修与导出")
        ps.clicked.connect(self._open_ps)
        layout.addWidget(ps)
        export = QPushButton("前往本地导出")
        export.clicked.connect(lambda: self.controls.setCurrentIndex(self.controls.count() - 1))
        layout.addWidget(export)
        layout.addStretch()
        self._set_ai_available(False)
        return page

    def _set_ai_available(self, ready):
        self.ai_adjust.setVisible(ready)
        self.ai_depth.setVisible(ready)
        self.ai_depth_edit.setVisible(ready)
        self.ai_parameters.setEnabled(ready)
        for widget in (self.ai_on, self.ai_show, self.ai_mask, self.ai_compare):
            widget.setEnabled(ready)
        if not ready:
            self.ai_on.setChecked(False)
            self.ai_report.setText("本机识别主体，自动调色、增强细节并评估景深。可分别微调或关闭。")

    def _edit_tab(self, tab):
        self.controls.setCurrentIndex(tab)
        self.controls.currentWidget().verticalScrollBar().setValue(0)
        self.brush.setCurrentIndex(0)
        self.box_tool.setChecked(False)
        self.view.setCurrentIndex(5)

    def _mark_depth_edited(self, *_):
        if not self._updating_ai:
            self._manual_depth = True

    def _can_suggest_depth(self):
        return (not self._manual_depth and not self.adopt_depth.isChecked()
                and self.depth_settings() == DepthSettings()
                and np.array_equal(self.masks.layers["subject"], self.initial_subject))

    def _ai_busy(self, busy):
        self.ai_run.setText("正在处理…" if busy else "一键 AI 修图")
        for widget in (self.controls.widget(self.ai_tab).widget(), self.restart, self.box_tool, self.transparent):
            widget.setEnabled(not busy)
        for index in range(self.controls.count()):
            if index != self.ai_tab:
                self.controls.setTabEnabled(index, not busy)

    def _has_edits(self):
        layers = self.masks.layers
        return (self.recipe() != Recipe() or "ai" in layers
                or not np.array_equal(layers["subject"], self.initial_subject)
                or any(layers[key].any() for key in ("protect", "detail", "retouch")))

    def _confirm_ai(self, *, apple=False):
        prompt = QMessageBox(self)
        prompt.setObjectName("root")
        prompt.setWindowTitle("保留当前修改？")
        if apple:
            prompt.setText("导入 Apple 景深将替换现有景深参数。")
            prompt.setInformativeText("保留色彩、AI 局部参数和手绘蒙版。")
        else:
            prompt.setText("这张照片已有调整。AI 将替换当前色彩和 AI 局部参数。")
            prompt.setInformativeText("手调景深、笔刷和原片会保留。另存后可从「后期」页打开旧工程。")
        save = prompt.addButton("另存工程后继续", QMessageBox.ButtonRole.AcceptRole)
        overwrite = prompt.addButton("直接覆盖", QMessageBox.ButtonRole.DestructiveRole)
        cancel = prompt.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(save)
        prompt.setEscapeButton(cancel)
        prompt.exec()
        return {save: "save", overwrite: "overwrite"}.get(prompt.clickedButton(), "cancel")

    def run_ai(self):
        if self.busy:
            return
        choice = self._confirm_ai() if self._has_edits() else "overwrite"
        if choice == "cancel":
            return
        save = self._project_save_task() if choice == "save" else None
        self.controls.setCurrentIndex(self.ai_tab)
        self.brush.setCurrentIndex(0)
        self.box_tool.setChecked(False)
        self._ai_busy(True)
        shape = self.masks.layers["subject"].shape
        auto_depth = self._can_suggest_depth()
        protect = self.masks.layers["protect"].copy()

        def process():
            backup = save() if save else None
            try:
                plan = propose(self.rgb, shape)
            except UncertainSubject:
                plan = None
            color = suggest_color(self.rgb, plan.median if plan else None)
            depth, warning = None, ""
            if plan and auto_depth:
                try:
                    apple = read_apple_depth(self.photo)
                except (OSError, PhotoReadError, ValueError) as error:
                    apple, warning = None, str(error)
                depth = suggest_depth(self.rgb, plan.mask, protect, apple)
                if apple and not depth.source:
                    warning = "Apple 视差未对齐，使用主体蒙版估计。"
            return AIResult(plan, color, backup, depth, warning)

        self._run_job(process, ("先另存当前工程，" if save else "") + "正在本机计算 AI 局部效果、后期色彩和景深…")

    def _import_apple(self):
        if self.busy:
            return
        file, _ = QFileDialog.getOpenFileName(self, "导入 Apple 景深", str(self.photo.path.parent),
                                              "Apple 景深 (*.heic *.heif *.aae)")
        if not file:
            return
        choice = self._confirm_ai(apple=True) if self._has_edits() else "overwrite"
        if choice == "cancel":
            return
        save = self._project_save_task() if choice == "save" else None
        subject = self.masks.layers["subject"].copy()
        use_ai = np.array_equal(subject, self.initial_subject) and not self._manual_depth
        protect = self.masks.layers["protect"].copy()
        self.brush.setCurrentIndex(0)
        self.box_tool.setChecked(False)
        for widget in (self.controls, self.restart, self.box_tool, self.transparent):
            widget.setEnabled(False)

        def load():
            apple = read_apple_depth(self.photo, Path(file))
            mask = subject
            if use_ai or not mask.any():
                try:
                    mask = propose(self.rgb, subject.shape).mask
                except UncertainSubject:
                    if not mask.any():
                        mask = assess(self.rgb).mask
            depth = suggest_depth(self.rgb, mask, protect, apple, explicit=True)
            return AppleImport(mask, depth, save() if save else None)

        self._run_job(load, "正在核对 Apple 视差图与原片，并读取可用的光圈和焦点…")

    def _apply_depth(self, depth, subject):
        if not np.array_equal(self.masks.layers["subject"], subject):
            self.masks.start("subject")
            self.masks.layers["subject"] = subject.copy()
        self.result = depth.assessment
        self.show_report()
        self.apple_depth_source = depth.source
        self.focus = depth.focus
        if depth.source:
            grid = resize_mask(depth.geometry.values, *subject.shape[::-1])
            self.masks.layers["apple_depth"] = np.uint8(np.rint(grid * 255))
        else:
            self.masks.layers.pop("apple_depth", None)
        self._show_apple_source()
        self.strength.setValue(depth.strength)
        self.adopt_depth.setChecked(depth.enabled)
        self.timer.stop()
        self.effect = depth.preview
        self._depth_report(depth.geometry)
        if depth.source:
            return (f"Apple 视差 · 建议强度 {depth.strength}" if depth.enabled
                    else f"已载入 Apple 视差 · {depth.reason}，建议关闭景深")
        return (f"建议景深 {depth.strength} · {depth.geometry.source}" if depth.enabled
                else f"{depth.reason}，建议关闭景深")

    def _show_apple_source(self):
        if self.apple_depth_source:
            focus = "使用指定焦点" if self.focus else "按主体估计焦点"
            self.apple_info.setText(f"{self.apple_depth_source}\n{focus} · 本地近似虚化，可调节强度")
        else:
            self.apple_info.setText("可选择 HEIC、HEIF 原片或配套 AAE。")

    def _show_original(self):
        self.tone_timer.stop()
        self.timer.stop()
        self.canvas.show_image(self.photo.preview)

    def _ai_preview(self, *_):
        if not self.masks or not self.ai_compare.isEnabled() or self._updating_ai:
            return
        self.brush.setCurrentIndex(0)
        self.box_tool.setChecked(False)
        if self.view.currentIndex() != 5:
            self.view.setCurrentIndex(5)
        else:
            self.tone_timer.start(85)

    def _use_plan(self, result: AIResult):
        plan, color = result.plan, result.color
        self._updating_ai = True
        if plan is not None:
            self.masks.layers["ai"] = plan.mask
            depth = result.depth
            if depth is not None:
                depth_note = self._apply_depth(depth, plan.mask)
            else:
                if self.result is None and not self.masks.layers["subject"].any() and not self.masks.undo_stack:
                    self.masks.layers["subject"] = plan.mask.copy()
                depth_note = "已保留原有景深设置"
            self._set_ai_available(True)
            for key, slider in self.ai_sliders.items():
                slider.setValue(80 if key == "ai_amount" else getattr(plan, key[3:]))
            self.ai_on.setChecked(True)
            summary = f"{depth_note}\n主体占比 {plan.coverage}% · 初始调色建议"
            message = "已应用 AI 局部效果和后期色彩。" + depth_note + "。"
        else:
            self.ai_adjust.show()
            self.ai_compare.setEnabled(True)
            summary = "主体边界不确定，本次仅调整后期色彩。"
            message = summary
        self._set_color(color)
        self.apply_color.setChecked(True)
        self._updating_ai = False
        self.ai_report.setText(f"{summary}\n"
                               f"曝光 {color.exposure:+.2f} EV · 高光 {color.highlights * 100:+.0f} · 阴影 {color.shadows * 100:+.0f}")
        self.timer.stop()
        self.tone_timer.stop()
        if self.view.currentIndex() == 5:
            self.show_view()
        else:
            self.view.setCurrentIndex(5)
        if result.warning:
            message += " " + result.warning
        if result.backup:
            message += f" 原调整已另存至 {result.backup}"
        self.status.setText(message)

    def _set_color(self, color):
        for key, slider in self.color_sliders.items():
            slider.setValue(round(getattr(color, key) * 100))

    def _apply_ai_subject(self):
        if "ai" not in self.masks.layers:
            return
        self.masks.start("subject")
        self.masks.layers["subject"] = self.masks.layers["ai"].copy()
        self.controls.setCurrentIndex(1)
        self.view.setCurrentIndex(1)
        self.show_view()
        self.preview_depth()
        self.status.setText("已更新景深主体。可用笔刷修正或点击「撤销笔刷」。原分析评分仍基于初始分割。")

    def _export_controls(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        ps_button = QPushButton("PS 精修与导出")
        ps_button.clicked.connect(self._open_ps)
        layout.addWidget(ps_button)
        layout.addWidget(QLabel("本地导出包含已启用的 AI 修图"))
        self.output = QLineEdit(str(DEFAULT_OUTPUT))
        self.output.setAccessibleName("导出目录")
        folder = QHBoxLayout()
        folder.addWidget(self.output, 1)
        location = QPushButton("更改")
        location.clicked.connect(self._select_output)
        folder.addWidget(location)
        layout.addWidget(QLabel("输出文件夹"))
        layout.addLayout(folder)
        self.format = QComboBox()
        self.format.addItems(("JPEG", "PNG", "TIFF", "PSD 交接包（新建）"))
        self.format.currentIndexChanged.connect(self._format_changed)
        layout.addWidget(self.format)
        self.quality = self._make_slider(layout, "JPEG 质量", 1, 100, 98)
        self.limit_size = QCheckBox("限制最长边")
        self.max_side = QSpinBox()
        self.max_side.setLocale(QLocale.c())
        self.max_side.setRange(300, 16000)
        self.max_side.setValue(3000)
        self.max_side.setSuffix(" 像素")
        self.max_side.setEnabled(False)
        self.limit_size.toggled.connect(self.max_side.setEnabled)
        layout.addWidget(self.limit_size)
        layout.addWidget(self.max_side)
        self.export_note = QLabel("默认保持原尺寸。会创建新文件夹并保存可恢复的参数和蒙版。")
        self.export_note.setWordWrap(True)
        layout.addWidget(self.export_note)
        submit = self.submit = QPushButton("导出本地成品")
        submit.setObjectName("primary")
        submit.clicked.connect(self._export)
        layout.addWidget(submit)
        layout.addStretch(1)
        return page

    def _format_changed(self, index):
        self.submit.setText("生成交接包" if index == 3 else "导出本地成品")
        self.quality.setEnabled(index == 0)
        self.limit_size.setEnabled(index < 3)
        self.max_side.setEnabled(index < 3 and self.limit_size.isChecked())
        note = "生成交接包后，在 Photoshop 的「文件 → 脚本 → 浏览」中运行 Build-PSD.jsx。" if index == 3 else "默认保持原尺寸。会创建新文件夹并保存可恢复的参数和蒙版。"
        self.export_note.setText(note)

    def _select_output(self):
        selected = QFileDialog.getExistingDirectory(self, "选择导出目录", self.output.text())
        if selected:
            self.output.setText(selected)

    def _export(self):
        folder = self.output.text().strip()
        if not folder:
            self.status.setText("请输入导出目录。")
            return
        path = Path(folder)
        recipe = self.recipe()
        masks = {key: value.copy() for key, value in self.masks.layers.items()}
        fmt = self.format.currentText()
        if self.format.currentIndex() == 3:
            self._run_job(lambda: build_handoff(self.photo, path, recipe, masks, self.sidecars), "正在建立 PSD 交接包…")
            return
        quality = self.quality.value()
        max_side = self.max_side.value() if self.limit_size.isChecked() else None
        self._run_job(lambda: export_photo(self.photo, path, recipe, masks, fmt, quality, max_side, self.sidecars)[0],
                      "正在输出成品并记录参数…")

    def _empty_masks(self):
        shape = fit_rgb(self.rgb, 720).shape[:2]
        self.masks = Masks(np.zeros(shape, np.uint8))

    def _current_preview_changed(self, *_args):
        if self.view.currentIndex() == 5:
            self.tone_timer.start(100)

    def recipe(self):
        color = Color(**{key: slider.value() / 100 for key, slider in self.color_sliders.items()})
        return Recipe(self.adopt_depth.isChecked(), self.apply_color.isChecked(), self.apply_detail.isChecked(),
                      self.apply_repair.isChecked(), color, self.depth_settings(), self.detail_amount.value() / 100,
                      self.repair_radius.value(), self.denoise.value() / 100,
                      ai_on=self.ai_on.isChecked(), apple_depth_source=self.apple_depth_source,
                      **{k: v.value() for k, v in self.ai_sliders.items()})

    def _run_job(self, task, note):
        if self.busy:
            return
        self.busy = True
        self.status.setText(note)
        def completed(future):
            try:
                output = future.result()
            except Exception as error:
                self.job_done.emit(None, str(error))
            else:
                self.job_done.emit(output, None)
        self.pool.submit(task).add_done_callback(completed)

    def _complete_job(self, output, error):
        self.busy = False
        self.controls.setEnabled(True)
        self._ai_busy(False)
        if error is not None:
            self.status.setText(f"操作失败：{error}")
            QMessageBox.warning(self, "处理失败", error)
        elif isinstance(output, AIResult):
            self._use_plan(output)
        elif isinstance(output, AppleImport):
            self._manual_depth = True
            message = self._apply_depth(output.depth, output.mask)
            self._edit_tab(self.depth_tab)
            self.preview_depth()
            if output.backup:
                message += f"。原调整已另存至 {output.backup}"
            self.status.setText(message)
        elif output:
            self.status.setText(str(output))
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(output if output.is_dir() else output.parent)))

    def _handoff(self):
        recipe = self.recipe()
        masks = {key: value.copy() for key, value in self.masks.layers.items()}
        self._run_job(lambda: build_handoff(self.photo, self.workspace / "Photoshop", recipe, masks, self.sidecars),
                      "正在建立原尺寸 Photoshop 交接包…")

    def _open_ps(self):
        if self.busy:
            self.status.setText("请等待当前任务完成。")
            return
        from .ps_dialog import PhotoshopDialog
        settings = self.recipe(), {key: layer.copy() for key, layer in self.masks.layers.items()}
        dialog = PhotoshopDialog(self.photo, self.workspace, self, self.sidecars, settings=settings,
                                 output=Path(self.output.text().strip() or DEFAULT_OUTPUT))
        dialog.exec()
        dialog.deleteLater()

    def _load_mask(self):
        file, _ = QFileDialog.getOpenFileName(self, "导入灰度主体蒙版", str(self.workspace), "灰度图片 (*.png *.tif *.tiff)")
        if not file:
            return
        try:
            with Image.open(file) as image:
                if image.mode not in {"1", "L", "I;16", "I;16B", "I;16L"}:
                    raise ValueError("请使用单通道灰度蒙版。白色表示主体，黑色表示背景。")
                h, w = self.masks.layers["subject"].shape
                if abs(image.width * h / max(1, image.height * w) - 1) > .015:
                    raise ValueError("蒙版与照片的方向或长宽比不一致。")
                gray = image.convert("I").point(lambda value: value / 257).convert("L") if image.mode.startswith("I;16") else image.convert("L")
                alpha = np.asarray(gray.resize((w, h), Image.Resampling.LANCZOS)).copy()
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            QMessageBox.warning(self, "无法导入蒙版", str(error))
            return
        self.masks.start("subject")
        self.masks.layers["subject"] = alpha
        self.view.setCurrentIndex(1)
        self.show_view()
        self.preview_depth()

    def _project_save_task(self):
        masks = {key: value.copy() for key, value in self.masks.layers.items()}
        recipe = self.recipe()
        def save():
            root = safe_destination(self.workspace / "工程", self.photo.path)
            directory = new_folder(root, self.photo.path.stem + "-本地工程")
            provenance = audit(self.photo, recipe, masks, geometry_for(self.photo, masks).source, self.sidecars)
            return save_recipe(directory, provenance, masks)
        return save

    def _save_project(self):
        self._run_job(self._project_save_task(), "正在保存可重新打开的本地工程…")

    def _restore(self):
        file, _ = QFileDialog.getOpenFileName(self, "打开已有工程参数", str(self.workspace), "工程参数 (recipe.json)")
        if not file:
            return
        try:
            recipe, masks = restore_recipe(Path(file), self.photo)
        except (OSError, ValueError, TypeError, KeyError) as error:
            QMessageBox.warning(self, "无法恢复", str(error))
            return
        self.masks = masks
        self._manual_depth = True
        self.adopt_depth.setChecked(recipe.depth_on)
        self.apply_color.setChecked(recipe.color_on)
        self.apply_detail.setChecked(recipe.detail_on)
        self.apply_repair.setChecked(recipe.repair_on)
        self.strength.setValue(round(recipe.depth.strength * 100))
        self.span.setValue(round(recipe.depth.range * 100))
        self.feather.setValue(round(recipe.depth.feather))
        self.transparent.blockSignals(True)
        self.transparent.setChecked(recipe.depth.protect_transparent)
        self.transparent.blockSignals(False)
        self.focus = recipe.depth.focus
        self.apple_depth_source = recipe.apple_depth_source
        self._show_apple_source()
        self.detail_amount.setValue(round(recipe.detail_amount * 100))
        self.repair_radius.setValue(recipe.repair_radius)
        self.denoise.setValue(round(recipe.background_denoise * 100))
        self._set_ai_available("ai" in self.masks.layers)
        self.ai_on.setChecked(recipe.ai_on)
        for key, slider in self.ai_sliders.items():
            slider.setValue(getattr(recipe, key))
        if "ai" in self.masks.layers:
            self.ai_report.setText("已恢复本地 AI 蒙版和参数，可继续调整。")
        self._set_color(recipe.color)
        self.preview_depth()
        self.view.setCurrentIndex(5)
        self.status.setText("已恢复图层开关、调整参数和蒙版")

    def done(self, result):
        if self.busy:
            self.status.setText("原尺寸任务正在处理，完成后可以关闭。")
            return
        self.pool.shutdown(wait=True, cancel_futures=True)
        super().done(result)

    def _brush_changed(self, index):
        if index and self.box_tool.isChecked():
            self.box_tool.setChecked(False)
        self.canvas.label.setCursor(Qt.CursorShape.CrossCursor if index else Qt.CursorShape.ArrowCursor)
        if index in (1, 2):
            self.view.setCurrentIndex(1)
        elif index in (3, 4):
            self.view.setCurrentIndex(4)
        elif index >= 6:
            self.view.setCurrentIndex(6)
            self.show_view()
        elif index == 5:
            self.view.setCurrentIndex(0)
            self.status.setText("点击拟保持清晰的位置；焦点调整只用于已配准的相对视差。")

    def _schedule_preview(self, *_args):
        self.timer.start(135)

    def _history(self, action):
        if self.masks and getattr(self.masks, action)():
            self.show_view()
            self._schedule_preview()

    def depth_settings(self):
        return DepthSettings(self.strength.value() / 100, self.span.value() / 100,
                             self.focus, self.feather.value(), self.transparent.isChecked())

    def preview_depth(self):
        if not self.masks:
            return
        subject, protect = self.masks.layers["subject"], self.masks.layers["protect"]
        geometry = geometry_for(self.photo, self.masks.layers)
        self.effect = render(self.rgb, subject, protect, geometry, self.depth_settings())
        self._depth_report(geometry)
        if self.view.currentIndex() in (3, 5):
            self.show_view()

    def _depth_report(self, geometry):
        verdict = self.effect.quality
        if self.result and (self.result.recommendation == "C" or self.effect.edge_change > 19):
            verdict += "\n得分或边缘检查提示风险，建议保留原样。"
        self.depth_status.setText(f"{geometry.source}\n{geometry.detail}\n{verdict}")

    def _box_mode(self, enabled: bool) -> None:
        if enabled:
            self.brush.setCurrentIndex(0)
        self.canvas.label.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.status.setText("从一角拖至另一角，把发丝、配件、四肢和底座都框进去。" if enabled else "")

    def _restart(self) -> None:
        self.box = None
        self.analyze()

    def _image_position(self, event) -> tuple[float, float] | None:
        # The label tracks the displayed image, including any scroll offset.
        label = self.canvas.label
        if label.pixmap().isNull() or not label.width() or not label.height():
            return None
        pos = event.position()
        x = pos.x() / label.width()
        y = pos.y() / label.height()
        if -.02 <= x <= 1.02 and -.02 <= y <= 1.02:
            return max(0, min(1, x)), max(0, min(1, y))
        return None

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Wheel and isinstance(watched, (QSlider, QSpinBox)):
            event.ignore()
            return True
        if watched is self.canvas.label and self.box_tool.isChecked():
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.drag_start = self._image_position(event)
                return True
            if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                end = self._image_position(event)
                start = self.drag_start
                self.drag_start = None
                if start and end:
                    if abs(start[0] - end[0]) < .025 or abs(start[1] - end[1]) < .025:
                        self.status.setText("选区太小，请框选整个手办。")
                    else:
                        self.box = (*start, *end)
                        self.box_tool.setChecked(False)
                        self.analyze()
                return True
        if watched is self.canvas.label and self.masks and self.brush.currentIndex():
            tool = self.brush.currentIndex()
            tools = {1: ("subject", 255), 2: ("subject", 0), 3: ("protect", 255), 4: ("protect", 0),
                     6: ("detail", 255), 7: ("detail", 0), 8: ("retouch", 255), 9: ("retouch", 0)}
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                point = self._image_position(event)
                if not point:
                    return True
                if tool == 5:
                    self.focus = point
                    self._manual_depth = True
                    self._show_apple_source()
                    self.view.setCurrentIndex(3)
                    self.preview_depth()
                    return True
                layer, value = tools[tool]
                self.masks.start(layer)
                self.stroke = point
                self.masks.draw(layer, point, point, self.brush_size.value() / 100, value)
                return True
            if self.stroke and kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
                point = self._image_position(event)
                if point:
                    layer, value = tools[tool]
                    self.masks.draw(layer, self.stroke, point, self.brush_size.value() / 100, value)
                    self.stroke = point
                if kind == QEvent.Type.MouseButtonRelease:
                    self.stroke = None
                    self.show_view()
                    self._schedule_preview()
                return True
        return super().eventFilter(watched, event)

    def analyze(self, *, reset=True) -> None:
        try:
            self.result = assess(
                self.rgb, self.box, keep_transparent=self.transparent.isChecked(),
                embedded_depth=bool(self.photo.depth.maps),
            )
        except (ValueError, cv2.error) as error:
            self.status.setText(f"分析失败，可以继续查看原图或重新框选。{error}")
            return
        if reset or self.masks is None:
            if self.masks is None:
                self.masks = Masks(self.result.mask)
            else:
                self.masks.start("subject")
                self.masks.layers["subject"] = resize_mask(self.result.mask, *self.masks.layers["subject"].shape[::-1])
        self.show_report()
        self.show_view()
        self.preview_depth()

    def show_report(self) -> None:
        result = self.result
        if result is None:
            return
        self.grade.setText(f"{result.recommendation} · {GRADES[result.recommendation]}   {result.score}/100")
        text = [*result.reasons, "", "局部质量线索"]
        text.extend(f"{name}  {description}" for name, description in result.findings.items())
        text.extend((
            "", "优先核对的区域", "眼睛／面部、发丝、手指、服装和涂装、透明件、配件及底座。",
            "主体蒙版根据色彩和边界估计。透明、镂空与贴边部位需要检查。",
        ))
        self.report.setPlainText("\n".join(text))
        self.status.setText(f"主体覆盖 {result.metrics['area']:.0%}  ·  边缘置信度 {result.confidence:.0%}")

    def show_view(self, *_args) -> None:
        index = self.view.currentIndex()
        if index == 0 or self.masks is None:
            self.canvas.show_image(self.photo.preview)
        elif index == 1:
            self.canvas.show_image(png(overlay(self.rgb, self.masks.layers["subject"])))
        elif index == 2:
            self.canvas.show_image(png(self.masks.layers["subject"]))
        elif index == 3 and self.effect is not None:
            self.canvas.show_image(png(self.effect.image))
        elif index == 4:
            self.canvas.show_image(png(overlay(self.rgb, self.masks.layers["protect"])))
        elif index == 5:
            display = fit_rgb(self.rgb, 1500)
            try:
                result, _ = effects(display, self.masks.layers, geometry_for(self.photo, self.masks.layers), self.recipe())
            except (ValueError, cv2.error) as error:
                self.status.setText(str(error))
                return
            self.canvas.show_image(png(result))
        elif index == 6:
            layer = "retouch" if self.brush.currentIndex() in (8, 9) else "detail"
            self.canvas.show_image(png(overlay(self.rgb, self.masks.layers[layer])))
        elif index == 7:
            if "ai" in self.masks.layers:
                self.canvas.show_image(png(overlay(self.rgb, self.masks.layers["ai"])))
            else:
                self.canvas.show_message("请在「AI 修图」中先生成预览。")
        elif index == 8:
            if "apple_depth" in self.masks.layers:
                self.canvas.show_image(png(self.masks.layers["apple_depth"]))
            elif self.photo.depth.maps:
                self.canvas.show_image(self.photo.depth.maps[0].preview)
            else:
                self.canvas.show_message("请在「景深」页导入与当前照片匹配的 Apple 原片。")
