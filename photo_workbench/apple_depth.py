"""Read Apple portrait inputs without replaying other Photos edits."""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re

import cv2
import numpy as np

from .aae import read_sidecar
from .analysis import pixels
from .imaging import DepthMap, HEIF_EXTENSIONS, PhotoPreview, load_photo


@dataclass(frozen=True)
class AppleDepth:
    maps: tuple[DepthMap, ...]
    source: str
    aperture: float | None = None
    focus: tuple[float, float] | None = None
    rendered: bool = False


def _matches(photo, donor):
    w, h = photo.size
    if abs(w * donor.size[1] / (h * donor.size[0]) - 1) > .01:
        return False

    def luminance(item):
        gray = cv2.cvtColor(pixels(item.preview), cv2.COLOR_RGB2GRAY)
        return cv2.resize(gray, (192, 192), interpolation=cv2.INTER_AREA)

    a, b = luminance(photo), luminance(donor)
    return min(a.std(), b.std()) > 4 and np.corrcoef(a.ravel(), b.ravel())[0, 1] > .90


def _number(value):
    return type(value) in (int, float) and abs(value) <= 100 and math.isfinite(value)


def _portrait_settings(record, size):
    meta = record.metadata
    if (meta.get("masterWidth", size[0]), meta.get("masterHeight", size[1])) != size:
        return None, None
    if any(e.identifier == "Crop" and e.enabled for e in record.edits):
        return None, None
    for edit in reversed(record.edits):
        if edit.identifier != "DepthEffect" or edit.enabled is not True:
            continue
        aperture = edit.settings.get("aperture")
        if not _number(aperture) or not 1 <= aperture <= 32:
            aperture = None
        rect = edit.settings.get("focusRect")
        if not isinstance(rect, dict) or not all(_number(rect.get(key)) for key in "xywh"):
            return aperture, None
        x, y, w, h = (rect[k] for k in "xywh")
        if not (0 <= x < x + w <= 1 and 0 <= y < y + h <= 1):
            return aperture, None
        x, y = x + w / 2, y + h / 2
        # Treat the normalized box as a hint in capture coordinates.
        focus = {0: (x, y), 1: (x, y), 3: (1-x, 1-y), 6: (1-y, x), 8: (y, 1-x)}
        return aperture, focus.get(meta.get("orientation", 1))
    return None, None


def read_apple_depth(photo: PhotoPreview, selected: Path | None = None) -> AppleDepth | None:
    """Use a sibling only if its upright image matches, even for identical filenames."""
    target = selected or photo.path
    base = re.sub(r"^IMG_[EO](\d+)$", r"IMG_\1", target.stem, flags=re.I)
    sidecar = target if target.suffix.lower() == ".aae" else target.with_name(base + ".AAE")
    if target.suffix.lower() in HEIF_EXTENSIONS and (selected or photo.depth.maps):
        original = target
    else:
        original = next((f for ext in (".HEIC", ".HEIF")
                         if (f := target.with_name(base + ext)).is_file() and not f.is_symlink()), None)
    if original is None:
        if selected:
            raise ValueError("请把 AAE 与对应的 HEIC 或 HEIF 原片放在同一目录。AAE 不含视差像素。")
        return None
    if original == photo.path:
        donor = photo
    else:
        donor = load_photo(original, 720)
        if donor.depth.maps and not _matches(photo, donor):
            raise ValueError("原片和当前照片的内容、方向或裁剪不匹配，未套用景深。")
    if not donor.depth.maps:
        if selected:
            raise ValueError("所选原片未提供可读取的深度图。")
        return None
    aperture, focus = None, None
    source = original.name
    if sidecar.is_file() and not sidecar.is_symlink():
        aperture, focus = _portrait_settings(read_sidecar(sidecar), donor.size)
        if aperture or focus:
            source += f" · {sidecar.name}"
        if aperture:
            source += f" · f/{aperture:g}"
    if selected and selected.suffix.lower() == ".aae" and not (aperture or focus):
        raise ValueError("AAE 没有与原片匹配的已启用景深参数，请直接选择 HEIC 原片。")
    rendered = photo.path != original or bool(re.fullmatch(r"IMG_E\d+", photo.path.stem, re.I))
    return AppleDepth(donor.depth.maps, source, aperture, focus, rendered)
