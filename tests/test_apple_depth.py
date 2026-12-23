from dataclasses import replace
import json
import os
import plistlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PIL import Image
import pytest
from PySide6.QtWidgets import QApplication, QFileDialog

from photo_workbench.analysis import png
from photo_workbench.apple_depth import read_apple_depth
from photo_workbench.depth import suggest_depth
from photo_workbench.editor import EditorDialog
from photo_workbench.imaging import DepthInfo, DepthMap, load_photo
from photo_workbench.project import export_photo, geometry_for, restore_recipe


@pytest.fixture
def portrait(tmp_path, monkeypatch):
    source = tmp_path / "input"
    source.mkdir()
    mask = np.zeros((360, 270), np.uint8)
    cv2.ellipse(mask, (135, 180), (70, 118), 0, 0, 360, 255, -1)
    rgb = np.full((*mask.shape, 3), 230, np.uint8)
    rgb[mask > 0] = [91, 48, 55]
    frame = source / "IMG_1234.png"
    Image.fromarray(rgb).save(frame)
    photo = load_photo(frame)
    path = source / "IMG_1234.HEIC"
    path.touch()
    depth = DepthMap(photo.size, "L", 8, "test", png(mask), {"representation_type": 1})
    donor = replace(photo, path=path, image_format="HEIC", depth=DepthInfo("已读取", (depth,)))
    monkeypatch.setattr("photo_workbench.apple_depth.load_photo", lambda *args: donor)
    data = {"metadata": {"orientation": 6, "masterWidth": 270, "masterHeight": 360},
            "adjustments": [{"identifier": "DepthEffect", "enabled": True,
                             "settings": {"aperture": 5, "focusRect": {"x": .3, "y": .4, "w": .2, "h": .2}}}]}
    sidecar = path.with_suffix(".AAE")
    sidecar.write_bytes(plistlib.dumps({"adjustmentData": json.dumps(data).encode()}))
    return photo, donor, sidecar, mask, rgb


def test_matched_and_mismatched_donors(portrait):
    photo, donor, sidecar, mask, rgb = portrait
    settings = read_apple_depth(photo)
    assert settings.rendered and settings.aperture == 5 and settings.focus == (.5, .4)
    assert read_apple_depth(photo, sidecar) == settings
    assert not read_apple_depth(donor).rendered
    depth = suggest_depth(rgb, mask, np.zeros_like(mask), settings, explicit=True)
    assert depth.enabled and depth.strength == 30 and depth.focus == settings.focus
    assert depth.geometry.values is not None
    with pytest.raises(ValueError, match="不匹配"):
        read_apple_depth(replace(photo, preview=png(255-rgb)), donor.path)
    with pytest.raises(ValueError, match="对齐"):
        suggest_depth(rgb, 255-mask, np.zeros_like(mask), settings, explicit=True)


def test_apple_import_export_and_reopen(portrait, tmp_path, monkeypatch):
    photo, donor, sidecar, mask, rgb = portrait
    app = QApplication.instance() or QApplication([])
    editor = EditorDialog(photo, tmp_path, None, auto=False)
    try:
        editor.masks.layers["subject"] = mask.copy()
        editor.color_sliders["exposure"].setValue(-43)
        monkeypatch.setattr(editor, "_confirm_ai", lambda **kwargs: "save")
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(sidecar), ""))
        monkeypatch.setattr(editor, "_run_job", lambda task, note: editor._complete_job(task(), None))
        editor._import_apple()
        app.processEvents()
        assert editor.adopt_depth.isChecked() and editor.recipe().color.exposure == -.43
        assert editor.recipe().depth.focus == (.5, .4)
        assert "f/5" in editor.apple_info.text()
        assert editor.controls.currentIndex() == editor.depth_tab
        original, _ = restore_recipe(next((tmp_path / "工程").rglob("recipe.json")), photo)
        assert not original.depth_on and not original.apple_depth_source
        editor.strength.setValue(27)
        _, record = export_photo(photo, tmp_path / "out", editor.recipe(), editor.masks.layers, "PNG", 98, None)
        restored, masks = restore_recipe(record, photo)
        assert restored == editor.recipe() and restored.depth.strength == .27
        assert geometry_for(photo, masks.layers).values is not None
        assert np.array_equal(masks.layers["apple_depth"], editor.masks.layers["apple_depth"])
    finally:
        editor.close()
