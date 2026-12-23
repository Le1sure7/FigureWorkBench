"""Offline salient-object inference and bounded, non-generative local corrections."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path

import cv2
import numpy as np

from .analysis import fit_rgb

MODEL = Path(__file__).resolve().parents[1] / "models" / "u2netp.onnx"
DIGEST = "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8"
ALGORITHM = "u2netp-selective-luma-v1"


class UncertainSubject(ValueError):
    """A usable photo with insufficient separation for selective edits."""


@dataclass(frozen=True)
class Plan:
    mask: np.ndarray
    lift: int
    lights: int
    texture: int
    noise: int
    median: int
    coverage: int


def _guided(gray: np.ndarray, prob: np.ndarray) -> np.ndarray:
    # Local linear refinement keeps soft, uncertain edges instead of cutting a silhouette.
    g = gray.astype(np.float32) / 255
    def mean(x):
        return cv2.boxFilter(x, -1, (11, 11))
    mg, mp = mean(g), mean(prob)
    a = (mean(g * prob) - mg * mp) / (mean(g * g) - mg * mg + .003)
    return np.clip(mean(a) * g + mean(mp - a * mg), 0, 1)


def propose(image: np.ndarray, shape: tuple[int, int]) -> Plan:
    try:
        weights = MODEL.read_bytes()
    except OSError as exc:
        raise ValueError("本地模型缺失，请按 README 恢复 models/u2netp.onnx。") from exc
    if hashlib.sha256(weights).hexdigest() != DIGEST:
        raise ValueError("U²-Netp 模型校验失败。请恢复原版模型，未应用调整。")
    rgb = fit_rgb(image, 1200)
    if min(rgb.shape[:2]) < 24 or np.ptp(rgb.astype(np.int16), axis=(0, 1)).max() < 12:
        raise ValueError("图像太小或层次不足，已保留原样。")
    x = cv2.resize(rgb, (320, 320), interpolation=cv2.INTER_AREA).astype(np.float32)
    x /= max(float(x.max()), 1.0)
    x -= np.array([.485, .456, .406], np.float32)
    x /= np.array([.229, .224, .225], np.float32)
    net = cv2.dnn.readNetFromONNX(np.frombuffer(weights, np.uint8))
    net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
    net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
    net.setInput(cv2.dnn.blobFromImage(x))
    probability = net.forward("1959")[0, 0]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    field = _guided(gray, cv2.resize(probability, gray.shape[::-1]))
    core, bg = field > .82, field < .08
    if not np.isfinite(field).all():
        raise ValueError("主体识别结果无效，已保持原样。")
    if core.mean() < .025 or bg.mean() < .025:
        raise UncertainSubject("主体与背景分离不可靠。")
    dark, mid, bright = np.percentile(gray[core], [15, 50, 96])
    back = float(np.median(gray[bg]))
    # Backlit photos get a gentle shadow lift. Never try to recover clipped samples.
    lift = np.clip((106 - mid) * 1.1 + (46 - dark) * .36 + max(0, back - mid - 52) * .22, 0, 90)
    lights = np.clip((bright - 200) * 1.25 + max(0, back - 183) * .52, 0, 78)
    fine = cv2.absdiff(gray, cv2.GaussianBlur(gray, (0, 0), 1.25))
    edge = np.percentile(fine[core], 90)
    texture = np.clip(46 - 1.5 * edge, 0, 40) if edge > 2 else 0
    flat = bg & (cv2.absdiff(gray, cv2.GaussianBlur(gray, (0, 0), 2)) < 7)
    sigma = np.mean(cv2.absdiff(gray, cv2.medianBlur(gray, 3))[flat]) if flat.sum() > 200 else 0
    noise = np.clip((sigma - .38) * 36, 0, 60)
    mask = cv2.resize(np.uint8(np.rint(field * 255)), shape[::-1], interpolation=cv2.INTER_AREA)
    return Plan(mask, *[int(round(v)) for v in (lift, lights, texture, noise, mid, 100 * core.mean())])


def _ramp(v):
    t = np.clip(v, 0, 1)
    return t * t * (3 - 2 * t)


def retouch(rgb, mask, protect, recipe):
    """Return the candidate RGB layer, its mask and a composited image. Bound peak RAM by tiling."""
    if mask is None:
        raise ValueError("缺少 AI 蒙版，请重新运行 AI 修图。")
    h, w = rgb.shape[:2]
    alpha = cv2.resize(mask, (w, h), interpolation=cv2.INTER_LINEAR)
    gain, lift, lights, texture, noise = np.clip(
        np.array([recipe.ai_amount, recipe.ai_lift, recipe.ai_lights, recipe.ai_texture,
                  recipe.ai_noise], np.float32) / 100, 0, 1)
    candidate, merged = rgb.copy(), rgb.copy()
    opacity = np.zeros((h, w), np.uint8)
    sigma = min(2.5, max(.85, max(h, w) / 1800))
    for row in range(0, h, 256):
        end = min(h, row + 256)
        start = max(0, row - 14)
        block = rgb[start:end + 14]
        inner = np.s_[row - start:end - start]
        tile = np.s_[row:end]
        gray = cv2.cvtColor(block, cv2.COLOR_RGB2GRAY)
        y = gray[inner].astype(np.float32)
        p = alpha[tile].astype(np.float32) / 255
        fg = _ramp((p - .53) / .42)
        bg = _ramp((.30 - p) / .26)
        # Small uncertain structures get no tone or texture changes.
        delta = lift * 19 * _ramp(y / 38) * (1 - _ramp((y - 60) / 127)) * fg
        delta -= lights * 13 * _ramp((y - 155) / 88) * (fg + .65 * bg) * _ramp((255 - y) / 12)
        if texture:
            detail = y - cv2.GaussianBlur(gray, (0, 0), sigma)[inner]
            safe = _ramp((np.abs(detail) - 1.5) / 3) * (1 - _ramp((np.abs(detail) - 12) / 20))
            delta += fg * texture * safe * np.clip(detail * .52, -5, 5)
        if noise:
            smooth = cv2.bilateralFilter(gray, 5, 10, 2)[inner]
            delta += bg * noise * np.clip(smooth - y, -4, 4)
        raw = rgb[tile].astype(np.float32)
        # Keep RGB ratios in the shadows, limiting the gain before any channel clips.
        peak = raw.max(axis=2)
        ratio = np.clip(delta / np.maximum(55, y), -.15, .24)
        ratio = np.minimum(ratio, 255 / np.maximum(1, peak) - 1)
        cap = 18 / np.maximum(1, peak)
        change = raw * np.clip(ratio, -cap, cap)[..., None]
        candidate[tile] = np.uint8(np.rint(raw + change))
        active = np.any(candidate[tile] != rgb[tile], axis=2)
        opacity[tile] = np.uint8(np.rint((255 - protect[tile]) * gain)) * active
        merged[tile] = np.uint8(np.rint(raw + (candidate[tile] - raw) * (opacity[tile] / np.float32(255))[..., None]))
    return candidate, opacity, merged
