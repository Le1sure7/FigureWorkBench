"""Style for the local Windows Qt Widgets interface."""

import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication


def _apply_size(window, size):
    scale = size / 14
    style = re.sub(r"font-size: (\d+)px", lambda m: f"font-size: {round(int(m[1]) * scale)}px", STYLE)
    window.setStyleSheet(style)
    window.adjust_for_font(scale)


def _change_size(delta):
    app = QApplication.instance()
    current = app.property("workbenchFontSize") or 14
    size = max(11, min(22, current + delta)) if delta else 14
    if size != current:
        app.setProperty("workbenchFontSize", size)
        for window in app.topLevelWidgets():
            if window.property("workbenchWindow"):
                _apply_size(window, size)


def configure_window(window):
    window.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
    window.setWindowFlag(Qt.WindowType.WindowMinMaxButtonsHint, True)
    window.setProperty("workbenchWindow", True)
    for delta, keys in ((1, ("Ctrl++", "Ctrl+=", "Ctrl+Shift++", "Ctrl+Shift+=")),
                        (-1, ("Ctrl+-",)), (0, ("Ctrl+0",))):
        shortcut = QShortcut(window)
        shortcut.setKeys([QKeySequence(key) for key in keys])
        shortcut.activated.connect(lambda step=delta: _change_size(step))
    _apply_size(window, QApplication.instance().property("workbenchFontSize") or 14)


STYLE = """
QWidget#root { background: #18191b; }
QDialog#root, QWidget#editPanel, QWidget#editPage, QWidget#editViewport,
QScrollArea#editScroll, QTabWidget#editTabs::pane { background: #222325; border: none; }
QWidget#editPanel { border-radius: 9px; }
QScrollArea#editScroll { padding: 0; }
QSlider:horizontal { min-height: 24px; }
QSlider::groove:horizontal { height: 4px; background: #56565b; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #e5a994; border-radius: 2px; }
QSlider::handle:horizontal { background: #fff2e9; border: 1px solid #e5a994;
    width: 12px; margin: -5px 0; border-radius: 7px; }
QSlider::handle:horizontal:hover { background: #ffb598; }
QCheckBox::indicator { width: 14px; height: 14px; border-radius: 3px;
    border: 1px solid #8a8786; background: #191a1c; }
QCheckBox::indicator:checked { background: #f0b29a; border: 3px solid #714e41; width: 10px; height: 10px; }
QSpinBox#sliderNumber { padding: 3px 2px; color: #ffccb8; font-size: 13px; }
QLabel#sliderLabel { color: #eeeae3; font-size: 13px; }
QTabWidget#editTabs QTabBar::tab { padding: 8px 9px; }
QLabel#aiReadout { background: #2b3030; color: #cee7db; border-radius: 6px; padding: 9px; }
QPushButton:checked { background: #563d34; border-color: #edb3a0; }
QWidget { color: #eeeae3; font-size: 14px; }
QLabel#appTitle { font-size: 25px; font-weight: 700; padding-left: 3px; }
QLabel#section { font-size: 16px; font-weight: 700; }
QLabel#muted { color: #b0aaa0; font-size: 12px; }
QFrame#gallery, QFrame#preview, QWidget#details {
    background: #222325; border: 1px solid #39383a; border-radius: 10px;
}
QSplitter::handle { background: transparent; width: 9px; }
QPushButton, QComboBox {
    background: #303033; border: 1px solid #4b494c; border-radius: 5px;
    padding: 6px 10px; min-height: 20px;
}
QPushButton:hover, QComboBox:hover { background: #3b3a3c; border-color: #a48678; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus { border-color: #e8ac99; }
QPushButton:disabled, QComboBox:disabled { color: #a09a93; border-color: #414043; }
QPushButton#primary { color: #211916; background: #edb3a0; border-color: #edb3a0; font-weight: 700; }
QPushButton#primary:hover { background: #ffc6b3; }
QPushButton#primary:disabled { background: #877069; border-color: #877069; }
QComboBox QAbstractItemView { background: #2b2b2e; selection-background-color: #573f3a; color: #eeeae3; }
QLineEdit, QPlainTextEdit, QSpinBox {
    background: #1c1d1f; border: 1px solid #414043; border-radius: 5px; padding: 7px;
    selection-background-color: #63453e; font-size: 13px;
}
QListWidget#photoList { background: transparent; border: none; outline: none; }
QListWidget#photoList::item { padding: 5px 6px; border: 1px solid transparent; border-radius: 6px; }
QListWidget#photoList::item:hover { background: #2c2b2d; }
QListWidget#photoList::item:selected { background: #3a2d2b; border-color: #a77565; color: #fff5ef; }
QScrollArea#canvas { background: #141517; border: 1px solid #373638; border-radius: 6px; }
QLabel#canvasLabel { color: #c7bdb3; background: #141517; }
QTabWidget::pane { border: none; top: -1px; }
QTabBar::tab { background: #28282b; padding: 7px 12px; border-bottom: 2px solid transparent; color: #c6beb5; }
QTabBar::tab:selected { border-bottom-color: #edb3a0; color: #fff5ef; }
QProgressBar { background: #3b3736; border: none; border-radius: 2px; }
QProgressBar::chunk { background: #edb3a0; border-radius: 2px; }
QScrollBar:vertical { width: 11px; background: #1d1e20; margin: 0; }
QScrollBar:horizontal { height: 11px; background: #1d1e20; margin: 0; }
QScrollBar::handle { background: #575456; min-height: 22px; min-width: 22px; border-radius: 4px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0px; width: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""
