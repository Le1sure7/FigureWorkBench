import os
from pathlib import Path
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from photo_workbench.desktop import MainWindow


def test_release_version_consistency(tmp_path):
    import tomllib
    from photo_workbench import __version__
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    packages = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))["package"]
    locked = next(p for p in packages if p["name"] == project["name"])
    assert __version__ == project["version"] == locked["version"]
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path / "workspace")
    try:
        assert __version__ in window.windowTitle()
    finally:
        window.close()


def wheel_at(canvas, point, steps, modifiers=Qt.KeyboardModifier.ControlModifier):
    event = QWheelEvent(QPointF(point), QPointF(canvas.viewport().mapToGlobal(point)),
                        QPoint(), QPoint(0, 120 * steps), Qt.MouseButton.NoButton,
                        modifiers, Qt.ScrollPhase.ScrollUpdate, False)
    QApplication.sendEvent(canvas.viewport(), event)
    QApplication.processEvents()


def test_font_window_and_pointer_zoom(tmp_path):
    from photo_workbench.editor import EditorDialog
    from photo_workbench.imaging import load_photo
    from photo_workbench.ps_dialog import PhotoshopDialog
    path = tmp_path / "photo.jpg"
    Image.new("RGB", (1100, 1100), (150, 100, 75)).save(path)
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path / "workspace")
    window.show()
    app.processEvents()
    ctrl = Qt.KeyboardModifier.ControlModifier
    initial = window.ai.font().pixelSize()
    QTest.keyClick(window.search, Qt.Key.Key_Equal, ctrl)
    assert window.ai.font().pixelSize() > initial
    editor = EditorDialog(load_photo(path), window.workspace, window, auto=False)
    editor.resize(950, 570)
    editor.show()
    app.processEvents()
    try:
        assert editor.ai_run.font().pixelSize() == initial + 1
        QTest.keyClick(editor.output, Qt.Key.Key_Plus, ctrl | Qt.KeyboardModifier.ShiftModifier)
        assert editor.ai_run.font().pixelSize() == initial + 2
        QTest.keyClick(editor.output, Qt.Key.Key_Minus, ctrl)
        assert editor.ai_run.font().pixelSize() == initial + 1
        for _ in range(9):
            QTest.keyClick(editor, Qt.Key.Key_Plus, ctrl)
        app.processEvents()
        assert editor.ai_run.font().pixelSize() == 22
        editor.controls.setCurrentIndex(editor.adjustment_tab)
        app.processEvents()
        area = editor.controls.currentWidget()
        assert area.widget().width() <= area.viewport().width()
        QTest.keyClick(editor, Qt.Key.Key_0, ctrl)
        app.processEvents()
        assert editor.ai_run.font().pixelSize() == initial
        canvas = editor.canvas
        start = canvas.label.width()
        point = canvas.viewport().rect().center()
        wheel_at(canvas, point, 5)
        assert canvas.label.width() > start and canvas.verticalScrollBar().maximum() > 0
        point += QPoint(35, 20)
        def mapped():
            local = canvas.label.mapFrom(canvas.viewport(), point)
            return local.x() / canvas.label.width(), local.y() / canvas.label.height()
        before = mapped()
        wheel_at(canvas, point, 1)
        assert max(abs(a - b) for a, b in zip(before, mapped())) < .005
        width = canvas.label.width()
        editor.view.setCurrentIndex(5)
        app.processEvents()
        assert canvas.label.width() == width
        editor.brush.setCurrentIndex(3)
        local = canvas.label.mapFrom(canvas.viewport(), point)
        x, y = mapped()
        QTest.mouseClick(canvas.label, Qt.MouseButton.LeftButton, pos=local)
        layer = editor.masks.layers["protect"]
        assert layer[round(y * (layer.shape[0]-1)), round(x * (layer.shape[1]-1))] > 200
        editor.brush.setCurrentIndex(0)
        wheel_at(canvas, point, -1, Qt.KeyboardModifier.NoModifier)
        assert canvas.label.width() == width
        wheel_at(canvas, point, -1)
        assert canvas.label.width() < width
        QTest.mouseDClick(canvas.label, Qt.MouseButton.LeftButton, pos=canvas.label.rect().center())
        app.processEvents()
        assert canvas.zoom_width is None
        ps = PhotoshopDialog(editor.photo, window.workspace, editor, output=tmp_path / "out")
        ps.show()
        wait_for(app, lambda: not ps.busy)
        try:
            for widget in (window, editor, ps):
                assert widget.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint
                assert widget.windowFlags() & Qt.WindowType.WindowMinimizeButtonHint
                widget.showMaximized()
                app.processEvents()
                assert widget.isMaximized()
                widget.showMinimized()
                app.processEvents()
                assert widget.isMinimized()
                widget.showNormal()
        finally:
            ps.close()
    finally:
        editor.close()
        window.close()


def wait_for(app, condition, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for a desktop action")


def test_desktop_import_switch_preview_and_reopen(tmp_path):
    samples = tmp_path / "示例"
    samples.mkdir()
    original = samples / "IMG_0001.JPG"
    Image.new("RGB", (120, 60), "red").save(original)
    Image.new("RGB", (90, 60), "blue").save(samples / "IMG_E0001.JPG")
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path / "workspace")
    window.show()
    try:
        window.start_import(original)
        wait_for(app, lambda: window.photo is not None)
        assert window.list.count() == 1 and window.versions.count() == 2
        assert window.photo.path == original
        window.versions.setCurrentIndex(1)
        wait_for(app, lambda: window.photo is not None and window.photo.path != original)
        assert window.photo.size == (90, 60)
        assert "Apple 编辑版" in window.tab_metadata.toPlainText()
        window.zoom.click()
        wait_for(app, lambda: window.canvas.actual_size)
        window.zoom.click()
        assert not window.canvas.actual_size
    finally:
        window.close()
    reopened = MainWindow(tmp_path / "workspace")
    try:
        wait_for(app, lambda: reopened.photo is not None)
        assert reopened.list.count() == 1
    finally:
        reopened.close()


def test_editor_direct_export_and_protection_view(tmp_path):
    from photo_workbench.editor import EditorDialog
    from photo_workbench.imaging import load_photo

    source = tmp_path / "源图"
    source.mkdir()
    photo = source / "样例.jpg"
    Image.new("RGB", (160, 112), (201, 172, 150)).save(photo)
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path / "workspace")
    editor = EditorDialog(load_photo(photo), tmp_path / "workspace", window, auto=False)
    editor.show()
    try:
        assert not editor.recipe().depth_on
        assert editor.controls.tabText(editor.controls.currentIndex()) == "导出"
        editor.output.setText(str(tmp_path / "成品"))
        editor._export()
        wait_for(app, lambda: not editor.busy)
        assert len(list((tmp_path / "成品").glob("*/*.jpg"))) == 1
        editor.controls.setCurrentIndex(1)
        editor.brush.setCurrentIndex(3)
        assert editor.view.currentText() == "保护区"
    finally:
        editor.close()
        window.close()
