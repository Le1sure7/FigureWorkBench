"""Independent non-generative local photo adjustments."""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .analysis import fit_rgb
from .depth import DepthSettings, Geometry, render, resize_mask
from .ai_retouch import retouch

PROCESSOR = "local-adjustments-v1"


@dataclass(frozen=True)
class Color:
    exposure: float = 0
    temperature: float = 0
    tint: float = 0
    highlights: float = 0
    shadows: float = 0
    contrast: float = 0
    whites: float = 0
    blacks: float = 0
    vibrance: float = 0
    red: float = 0
    blue: float = 0
    mid_curve: float = 0


def suggest_color(image: np.ndarray, subject_median: int | None) -> Color:
    """Suggest editable global corrections in slider increments, alongside local AI."""
    rgb = fit_rgb(image, 480)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    low, mid, high = np.percentile(gray, (5, 50, 95))
    peak = np.percentile(rgb.max(axis=2), 99)
    # Favor the subject, but leave headroom in every channel for bright backgrounds.
    center = mid if subject_median is None else .65 * subject_median + .35 * mid
    exposure = (120 - center) * .38
    headroom = max(0, (250 - peak) * 1.1)
    chroma = np.ptp(rgb, axis=2)
    # Only estimate a cast when enough near-neutral midtones are available.
    neutral = (chroma <= 18) & (gray > 65) & (gray < 235)
    temperature = tint = 0
    if neutral.mean() >= .05:
        red, green, blue = np.median(rgb[neutral], axis=0)
        temperature = (blue - red) * .9
        tint = (green - (red + blue) / 2) * 1.2

    def slider(value, minimum, maximum):
        return int(round(np.clip(value, minimum, maximum))) / 100

    return Color(
        exposure=slider(exposure, -30, min(30, headroom)),
        temperature=slider(temperature, -12, 12),
        tint=slider(tint, -10, 10),
        highlights=slider((210 - high) * .48, -20, 0),
        shadows=slider((52 - low) * .32, 0, 15),
        contrast=slider((185 - (high - low)) * .13, -6, 15),
        whites=slider((224 - high) * .12, -4, 8),
        blacks=slider((low - 25) * -.15, -8, 3),
        vibrance=slider((68 - np.percentile(chroma, 75)) * .17, 0, 10),
        mid_curve=slider((120 - center) * .09, -7, 7),
    )


@dataclass(frozen=True)
class Recipe:
    depth_on: bool = False
    color_on: bool = False
    detail_on: bool = False
    repair_on: bool = False
    color: Color = field(default_factory=Color)
    depth: DepthSettings = field(default_factory=DepthSettings)
    detail_amount: float = .20
    repair_radius: int = 3
    background_denoise: float = 0.0
    ai_on: bool = False
    ai_amount: int = 80
    ai_lift: int = 0
    ai_lights: int = 0
    ai_texture: int = 0
    ai_noise: int = 0
    apple_depth_source: str = ""


@dataclass(frozen=True)
class EffectLayer:
    name: str
    image: np.ndarray
    mask: np.ndarray
    visible: bool


def combine(original: np.ndarray, adjusted: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    effective = (alpha.astype(np.float32) / 255)[..., None]
    return np.uint8(np.rint(original * (1 - effective) + adjusted * effective))


def apply_color(rgb: np.ndarray, settings: Color) -> np.ndarray:
    x = rgb.astype(np.float32) / 255
    linear = np.where(x <= .04045, x / 12.92, ((x + .055) / 1.055) ** 2.4)
    t, g = np.clip([settings.temperature, settings.tint], -1, 1)
    gains = np.exp2(np.array([t * .20 + g * .06 + settings.red * .13,
                            -g * .115, -t * .20 + g * .06 + settings.blue * .13], dtype=np.float32))
    linear = np.clip(linear * np.exp2(float(np.clip(settings.exposure, -2, 2))) * gains, 0, 1)
    x = np.where(linear <= .0031308, 12.92 * linear, 1.055 * linear ** (1 / 2.4) - .055)
    y = x @ np.array([.2126, .7152, .0722], np.float32)
    luma = y + settings.shadows * .28 * (1 - y) ** 2 * y
    luma += settings.highlights * .33 * y ** 3 * (1 - y + .08)
    luma += settings.blacks * .065 * (1 - y) ** 3
    luma += settings.whites * .065 * y ** 3
    luma += (settings.contrast * (y - .5) * .30 + settings.mid_curve * .24) * (4 * y * (1 - y))
    x += (luma - y)[..., None]
    saturation = np.ptp(x, axis=2)
    vibrance = 1 + settings.vibrance * .33 * (1 - np.clip(saturation, 0, 1))
    x = luma[..., None] + (x - luma[..., None]) * vibrance[..., None]
    return np.uint8(np.rint(np.clip(x, 0, 1) * 255))


def _detail(rgb: np.ndarray, amount: float) -> np.ndarray:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    softened = cv2.GaussianBlur(gray, (0, 0), 1.05)
    delta = gray.astype(np.float32) - softened
    delta[np.abs(delta) < 2] = 0
    delta = np.clip(delta * np.clip(amount, 0, 1), -5, 5)
    return np.uint8(np.rint(np.clip(rgb + delta[..., None], 0, 255)))


def effects(
    rgb: np.ndarray, masks: dict[str, np.ndarray], geometry: Geometry, recipe: Recipe,
    *, include_layers: bool = False,
) -> tuple[np.ndarray, list[EffectLayer]]:
    h, w = rgb.shape[:2]
    layers: list[EffectLayer] = []
    altered = rgb
    protect = resize_mask(masks["protect"], w, h)

    if include_layers or recipe.depth_on:
        depth = render(rgb, masks["subject"], masks["protect"], geometry, recipe.depth)
        if include_layers:
            layers.append(EffectLayer("Depth Effect", depth.image, np.where(depth.opacity > 0, 255, 0).astype(np.uint8), recipe.depth_on))
        if recipe.depth_on:
            altered = depth.image

    if include_layers or recipe.repair_on:
        repair = resize_mask(masks["retouch"], w, h)
        fg = resize_mask(masks["subject"], w, h)
        exclusion = cv2.dilate(fg, np.ones((7, 7), np.uint8))
        repair = np.minimum(repair, 255 - np.maximum(exclusion, protect))
        coverage = np.count_nonzero(repair) / max(1, w * h)
        if coverage > .025 and recipe.repair_on:
            raise ValueError("修复区过大。请只用小笔刷标记背景灰尘或小污点。")
        if 0 < coverage <= .025:
            target = np.uint8(repair > 60) * 255
            result = cv2.inpaint(altered, target, max(1, min(12, recipe.repair_radius)), cv2.INPAINT_TELEA)
            if include_layers:
                layers.append(EffectLayer("Retouch", result, repair, recipe.repair_on))
            if recipe.repair_on:
                altered = combine(altered, result, repair)

    if recipe.background_denoise > 0 and np.any(masks["subject"]):
        foreground = resize_mask(masks["subject"], w, h)
        gap = max(3, min(31, (min(h, w) // 140) | 1))
        guarded = cv2.dilate(foreground, np.ones((gap, gap), np.uint8))
        weight = np.minimum(255 - guarded, 255 - protect).astype(np.float32)
        weight *= float(np.clip(recipe.background_denoise, 0, 1)) * .65
        coverage = np.uint8(np.rint(weight))
        result = cv2.bilateralFilter(altered, 7, 14, 3)
        if include_layers:
            layers.append(EffectLayer("Background Denoise", result, coverage, True))
        altered = combine(altered, result, coverage)

    if include_layers or recipe.detail_on:
        selection = resize_mask(masks["detail"], w, h)
        selection = np.minimum(selection, 255 - protect)
        if selection.any():
            result = _detail(altered, recipe.detail_amount)
            if include_layers:
                layers.append(EffectLayer("Detail Enhancement", result, selection, recipe.detail_on))
            if recipe.detail_on:
                altered = combine(altered, result, selection)

    if recipe.ai_on:
        layer, alpha, altered = retouch(altered, masks.get("ai"), protect, recipe)
        if include_layers:
            layers.append(EffectLayer("AI Retouch", layer, alpha, True))
    if recipe.color_on and recipe.color != Color():
        # Keep memory bounded for original-size iPhone captures.
        result = altered.copy()
        for row in range(0, h, 320):
            part = np.s_[row:row + 320]
            result[part] = combine(altered[part], apply_color(altered[part], recipe.color), 255 - protect[part])
        altered = result
    return altered, layers
