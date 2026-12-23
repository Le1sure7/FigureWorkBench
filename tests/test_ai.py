import json
import os
import time
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QFileDialog

from photo_workbench.ai_retouch import DIGEST, UncertainSubject, propose
from photo_workbench.depth import Geometry, Masks
from photo_workbench.editor import EditorDialog
from photo_workbench.handoff import build_handoff
from photo_workbench.imaging import load_photo
from photo_workbench.postprocess import Recipe, effects, suggest_color
from photo_workbench.project import export_photo, restore_recipe


def fixture_photo():
    rgb = np.full((400, 300, 3), 230, np.uint8)
    cv2.ellipse(rgb, (150, 210), (78, 142), 0, 0, 360, (72, 26, 33), -1)
    cv2.circle(rgb, (145, 116), 59, (115, 50, 53), -1)
    return rgb


def test_real_cpu_network():
    plan = propose(fixture_photo(), (400, 300))
    assert plan.mask.shape == (400, 300)
    assert plan.mask[200, 150] > 190 and plan.mask[10, 10] < 50
    assert 0 < plan.lift <= 90
    with pytest.raises(ValueError, match="层次不足"):
        propose(np.zeros((96, 96, 3), np.uint8), (96, 96))


def test_ai_bounds_and_disable():
    rgb = fixture_photo()
    masks = Masks(np.zeros(rgb.shape[:2], np.uint8)).layers
    masks["ai"] = np.full(rgb.shape[:2], 255, np.uint8)
    masks["protect"][160:195, 100:160] = 255
    cfg = Recipe(ai_on=True, ai_lift=90, ai_lights=40, ai_texture=35, ai_noise=25)
    geometry = Geometry(None, "mask", "")
    result, layers = effects(rgb, masks, geometry, cfg, include_layers=True)
    assert layers[-1].name == "AI Retouch"
    diff = cv2.absdiff(rgb, result)
    assert diff.max() <= 15 and diff[220, 150].max() > 0
    assert not diff[masks["protect"] == 255].any()
    for off in (replace(cfg, ai_on=False), replace(cfg, ai_amount=0)):
        assert np.array_equal(effects(rgb, masks, geometry, off)[0], rgb)


def test_ai_project_and_handoff(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    path = source / "sample.png"
    Image.fromarray(fixture_photo()).save(path)
    photo = load_photo(path)
    masks = Masks(np.full((400, 300), 255, np.uint8)).layers
    masks["ai"] = masks["subject"].copy()
    cfg = Recipe(ai_on=True, ai_lift=65)
    output, record = export_photo(photo, tmp_path / "out", cfg, masks, "PNG", 98, None)
    assert json.loads(record.read_bytes())["model"]["sha256"] == DIGEST
    restored, restored_masks = restore_recipe(record, photo)
    assert restored == cfg and np.array_equal(restored_masks.layers["ai"], masks["ai"])
    ps = build_handoff(photo, tmp_path / "ps", cfg, masks)
    assert (ps / "layer-ai-mask.png").is_file()
    assert (ps / "reference.png").read_bytes() == output.read_bytes()


def test_adjustments_scroll_and_editable_values(tmp_path):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "sample.png"
    Image.fromarray(fixture_photo()).save(path)
    editor = EditorDialog(load_photo(path), tmp_path, None, auto=False)
    try:
        editor.resize(760, 490)
        editor.controls.setCurrentIndex(2)
        editor.show()
        app.processEvents()
        area = editor.controls.currentWidget()
        assert area.verticalScrollBar().maximum() > 0
        assert area.horizontalScrollBar().maximum() == 0
        assert area.widget().width() <= area.viewport().width()
        assert area.widget().grab().toImage().pixelColor(2, 2).lightness() < 100
        assert not editor._has_edits()
        editor.run_ai()
        wait_for_editor(app, editor)
        assert editor.recipe().ai_on and not editor.recipe().depth_on
        assert editor.recipe().color_on and editor.recipe().color != Recipe().color
        editor.ai_depth.click()
        assert editor.recipe().depth_on and editor.adopt_depth.isChecked()
        editor.adopt_depth.click()
        assert not editor.ai_depth.isChecked()
        editor.strength.setValue(49)
        assert not editor._can_suggest_depth()
        editor.ai_adjust.click()
        assert editor.controls.currentIndex() == editor.adjustment_tab
        assert editor.view.currentIndex() == 5
        editor.color_sliders["exposure"].setValue(-43)
        assert editor.recipe().color.exposure == -.43
        editor.ai_on.click()
        assert not editor.recipe().ai_on and editor.recipe().color_on
        editor.ai_on.click()
        assert editor.recipe().ai_on
    finally:
        editor.close()


def wait_for_editor(app, editor):
    deadline = time.monotonic() + 15
    while editor.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert not editor.busy


def test_auto_color_uses_image_and_avoids_cast_on_colored_scenes():
    dark = suggest_color(np.full((64, 64, 3), (105, 95, 90), np.uint8), 82)
    light = suggest_color(np.full((64, 64, 3), (235, 235, 235), np.uint8), 210)
    assert dark.exposure > 0 > light.exposure and light.highlights < 0
    assert dark.temperature < 0
    colored = suggest_color(np.full((64, 64, 3), (190, 78, 80), np.uint8), 110)
    assert colored.temperature == colored.tint == 0


def test_uncertain_subject_still_allows_color_editing(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "sample.png"
    Image.fromarray(fixture_photo()).save(path)
    editor = EditorDialog(load_photo(path), tmp_path, None, auto=False)
    def uncertain(*args):
        raise UncertainSubject()
    monkeypatch.setattr("photo_workbench.editor.propose", uncertain)
    try:
        editor.run_ai()
        wait_for_editor(app, editor)
        assert editor.recipe().color_on and not editor.recipe().ai_on
        assert "ai" not in editor.masks.layers and "仅调整" in editor.ai_report.text()
        editor.ai_adjust.click()
        assert editor.controls.currentIndex() == editor.adjustment_tab
        editor.color_sliders["temperature"].setValue(7)
        assert editor.recipe().color.temperature == .07
    finally:
        editor.close()


@pytest.mark.parametrize("choice", ["取消", "直接覆盖", "另存工程后继续"])
def test_ai_existing_edits(tmp_path, monkeypatch, choice):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "input" / "sample.png"
    path.parent.mkdir()
    Image.fromarray(fixture_photo()).save(path)
    editor = EditorDialog(load_photo(path), tmp_path, None, auto=False)
    try:
        editor.color_sliders["temperature"].setValue(-49)
        assert editor._has_edits()  # Even with the color checkbox off.
        editor.masks.layers["protect"][:12] = 255
        editor.detail_amount.setValue(51)
        editor.strength.setValue(41)
        editor.adopt_depth.setChecked(True)
        editor.masks.layers["subject"][51:70, 55:76] = 255
        original = editor.recipe()
        tab = editor.controls.currentIndex()
        def respond():
            dialog = app.activeModalWidget()
            next(button for button in dialog.buttons() if button.text() == choice).click()
        QTimer.singleShot(0, respond)
        editor.run_ai()
        wait_for_editor(app, editor)
        saved = list(tmp_path.rglob("recipe.json"))
        assert len(saved) == int(choice == "另存工程后继续")
        assert np.all(editor.masks.layers["protect"][:12] == 255)
        assert editor.recipe().detail_amount == .51
        assert editor.recipe().depth.strength == .41 and editor.recipe().depth_on
        assert np.all(editor.masks.layers["subject"][51:70, 55:76] == 255)
        if choice == "取消":
            assert editor.recipe() == original and editor.controls.currentIndex() == tab
            assert "ai" not in editor.masks.layers
            return
        assert editor.recipe().ai_on and editor.recipe().color_on
        assert editor.recipe().color.temperature != -.49
        assert editor._has_edits()
        editor.color_sliders["exposure"].setValue(-43)
        editor.ai_sliders["ai_amount"].setValue(45)
        _, record = export_photo(editor.photo, tmp_path / "out", editor.recipe(), editor.masks.layers, "PNG", 98, None)
        restored, _ = restore_recipe(record, editor.photo)
        assert restored.color.exposure == -.43 and restored.ai_amount == 45
        if saved:
            monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(saved[0]), ""))
            editor._restore()
            assert editor.recipe() == original
            assert "ai" not in editor.masks.layers
            assert np.all(editor.masks.layers["protect"][:12] == 255)
    finally:
        editor.close()


@pytest.mark.parametrize("failure", ["save", "inference"])
def test_ai_failure_keeps_edits(tmp_path, monkeypatch, failure):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "sample.png"
    Image.fromarray(fixture_photo()).save(path)
    # A workspace inside the source folder must fail the output safety check.
    editor = EditorDialog(load_photo(path), tmp_path, None, auto=False)
    try:
        editor.color_sliders["exposure"].setValue(-43)
        before = editor.recipe()
        errors = []
        monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, message: errors.append(message))
        monkeypatch.setattr(editor, "_confirm_ai", lambda: "save" if failure == "save" else "overwrite")
        def fail(*args):
            raise ValueError("inference failed")
        monkeypatch.setattr("photo_workbench.editor.propose", fail)
        editor.run_ai()
        wait_for_editor(app, editor)
        assert ("输出目录" if failure == "save" else "inference failed") in errors[0]
        assert editor.recipe() == before and "ai" not in editor.masks.layers
        assert editor.ai_run.isEnabled()
    finally:
        editor.close()
