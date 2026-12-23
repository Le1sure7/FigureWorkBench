"""CPU subject proposal and photo quality metrics based on visible pixels."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

import cv2
import numpy as np
from PIL import Image

Box = tuple[float, float, float, float]
SEGMENTER = "opencv-grabcut-v1"


@dataclass(frozen=True)
class Assessment:
    mask: np.ndarray
    score: int
    recommendation: str
    confidence: float
    reasons: tuple[str, ...]
    metrics: dict[str, float]
    findings: dict[str, str]
    box: Box | None


def pixels(data: bytes) -> np.ndarray:
    with Image.open(BytesIO(data)) as image:
        return np.asarray(image.convert("RGB")).copy()


def fit_rgb(rgb: np.ndarray, max_side: int) -> np.ndarray:
    h, w = rgb.shape[:2]
    scale = min(1.0, max_side / max(h, w))
    if scale == 1.0:
        return rgb
    return cv2.resize(rgb, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


def _bounds(box: Box, width: int, height: int) -> tuple[int, int, int, int]:
    left, right = sorted((box[0], box[2]))
    top, bottom = sorted((box[1], box[3]))
    x1, y1 = max(1, min(width - 2, int(left * width))), max(1, min(height - 2, int(top * height)))
    x2, y2 = min(width - 1, int(right * width)), min(height - 1, int(bottom * height))
    if x2 - x1 < 8 or y2 - y1 < 8:
        raise ValueError("请用两个对角点框选整个手办，包括底座和配件")
    return x1, y1, x2 - x1, y2 - y1


def _components(mask: np.ndarray) -> np.ndarray:
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if count < 2:
        return mask
    areas = stats[:, cv2.CC_STAT_AREA]
    cutoff = max(16, int(areas[1:].max() * 0.018))
    valid = areas >= cutoff
    valid[0] = False
    return valid[labels].astype(np.uint8)


def _auto_seeds(rgb: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    band = max(2, min(h, w) // 18)
    borders = np.concatenate((
        lab[:band].reshape(-1, 3), lab[-band:].reshape(-1, 3),
        lab[:, :band].reshape(-1, 3), lab[:, -band:].reshape(-1, 3),
    ))
    neutral = np.median(borders, axis=0)
    distance = np.linalg.norm((lab - neutral) * [0.65, 1.0, 1.0], axis=2)
    low = max(10, float(np.percentile(distance, 43)))
    high = max(low + 6, float(np.percentile(distance, 72)))
    seeds = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    seeds[distance > low] = cv2.GC_PR_FGD
    in_center = np.zeros((h, w), np.uint8)
    cv2.ellipse(in_center, (w // 2, int(h * .55)), (max(1, int(w * .31)), max(1, int(h * .30))),
                0, 0, 360, 1, -1)
    seeds[(distance > high) & (in_center > 0)] = cv2.GC_FGD
    seeds[[0, -1], :] = cv2.GC_BGD
    seeds[:, [0, -1]] = cv2.GC_BGD
    if not np.any(seeds == cv2.GC_FGD):
        seeds[h // 3: 2 * h // 3, w // 3: 2 * w // 3] = cv2.GC_PR_FGD
    return seeds


def segment(rgb: np.ndarray, box: Box | None = None) -> np.ndarray:
    rgb = fit_rgb(rgb, 720)
    height, width = rgb.shape[:2]
    if height < 16 or width < 16:
        return np.zeros((height, width), np.uint8)
    rgb = cv2.GaussianBlur(rgb, (3, 3), .65)
    foreground = np.zeros((1, 65), np.float64)
    background = np.zeros_like(foreground)
    seeds = _auto_seeds(rgb) if box is None else np.zeros((height, width), np.uint8)
    if box:
        cv2.grabCut(rgb, seeds, _bounds(box, width, height), background, foreground, 3, cv2.GC_INIT_WITH_RECT)
    else:
        cv2.grabCut(rgb, seeds, None, background, foreground, 3, cv2.GC_INIT_WITH_MASK)
    mask = np.isin(seeds, (cv2.GC_FGD, cv2.GC_PR_FGD)).astype(np.uint8)
    return _components(mask) * np.uint8(255)


def _relative_sharpness(values: np.ndarray, region: np.ndarray) -> float:
    selected = values[region]
    return float(np.percentile(selected, 90)) if selected.size else 0.0


def assess(
    image: np.ndarray, box: Box | None = None, *, keep_transparent: bool = True,
    embedded_depth: bool = False, subject: np.ndarray | None = None,
) -> Assessment:
    rgb = fit_rgb(image, 720)
    mask = (segment(rgb, box) if subject is None else
            cv2.resize(subject, rgb.shape[1::-1], interpolation=cv2.INTER_LINEAR))
    fg = mask > 127
    bg = ~fg
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(g, 42, 106) > 0
    kernel = np.ones((5, 5), np.uint8)
    ring = cv2.morphologyEx(fg.astype(np.uint8), cv2.MORPH_GRADIENT, kernel).astype(bool)
    edge_support = float(np.mean(cv2.dilate(edges.astype(np.uint8), kernel)[ring])) if ring.any() else 0.0
    area = float(fg.mean())
    h, w = fg.shape
    margins = np.concatenate((fg[2, :], fg[-3, :], fg[:, 2], fg[:, -3])) if min(h, w) >= 5 else fg.ravel()
    touches = float(margins.mean())
    core = cv2.erode(fg.astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool)
    fine = 1.0 - float(core.sum() / max(1, fg.sum()))

    contrast = np.abs(cv2.Laplacian(g, cv2.CV_32F, ksize=3))
    fg_sharp = _relative_sharpness(contrast, core)
    bg_sharp = _relative_sharpness(contrast, bg & ~ring)
    complexity = float(edges[bg & ~ring].mean()) if (bg & ~ring).any() else 0.0
    focus_ratio = (fg_sharp + 1) / (bg_sharp + 1)
    full_scale = g.max(initial=0) - g.min(initial=255)
    confidence = float(np.clip(.30 + .60 * edge_support - .45 * touches - .35 * max(0, fine - .18), 0, 1))
    if not .08 < area < .84 or full_scale < 12:
        confidence = min(confidence, .20)

    check = rgb[core] if core.any() else rgb.reshape(-1, 3)
    luma = g[core] if core.any() else g.ravel()
    highlight = float(np.mean((check >= 250).all(axis=1)))
    channel_high = float(np.mean((check >= 252).any(axis=1)))
    shadow = float(np.mean(luma <= 8))
    median = float(np.median(luma))
    rgb_float = check.astype(np.float32)
    neutral = (np.ptp(rgb_float, axis=1) < 20) & (luma > 85) & (luma < 248)
    casts = np.median(rgb_float[neutral], axis=0) if neutral.any() else None
    median_blur = cv2.medianBlur(g, 3).astype(np.float32)
    flat = (contrast < 11) & (g > 30) & (g < 227) & ~ring
    noise = float(np.std((g.astype(np.float32) - median_blur)[flat])) if flat.any() else 0.0
    sx = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0))
    sy = np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1))
    motion_zone = core & (sx + sy > 22)
    axis_imbalance = float(max(np.mean(sx[motion_zone]), np.mean(sy[motion_zone])) /
                           max(1.0, min(np.mean(sx[motion_zone]), np.mean(sy[motion_zone])))) if motion_zone.any() else 1.0
    hotspots = ((g > 232) & (g.astype(np.float32) - cv2.GaussianBlur(g, (0, 0), 4) > 15)) & core
    hotspot_rate = float(hotspots.sum() / max(1, core.sum()))

    findings = {
        "曝光": "主体可能偏暗" if median < 76 else "主体可能偏亮" if median > 183 else "主体中间调处于常用范围",
        "高光": "接近白点或单通道剪切，重点检查红橙涂装与反光" if channel_high > .035 else "高亮区域有限",
        "暗部": "少量或大量深色区域贴近黑点，按实物核对底座纹理" if shadow > .035 else "暗部大部分高于剪切阈值",
        "白平衡": "无足够中性候选；建议用实物或灰卡核对" if casts is None else
                  "中性色候选存在色偏线索；彩灯或背景颜色也会影响" if float(np.ptp(casts)) >= 8 else
                  "中性色候选未见明显通道差异；实物色以灰卡或肉眼为准",
        "主体清晰度": "局部边缘较弱，检查眼睛和发丝焦点" if fg_sharp < 21 else "主体可见局部边缘细节",
        "背景": "背景纹理或线条较多" if complexity > .06 else "背景纹理较少",
        "画面分离": "主体局部锐度显著高于背景，已有视觉分离" if focus_ratio > 2.0 else "主体和背景的清晰度差异有限",
        "噪声": "平坦区高频波动可见，需在原尺寸检查" if noise > 1.7 else "平坦区波动较低或样本不足",
        "运动模糊": "边缘具明显方向性，需排查运动或构图线条造成的偏差" if axis_imbalance > 2.1 else "无明显方向性，像素分析无法单独确证运动模糊",
        "反光": "检测到局部强高光，建议核对涂装或透明件" if hotspot_rate > .0035 else "局部强反光线索较少",
    }
    metrics = dict(
        median_luma=median, highlight_clip=highlight, channel_clip=channel_high, shadow_clip=shadow,
        foreground_sharpness=fg_sharp, background_sharpness=bg_sharp, background_edges=complexity,
        area=area, fine_edge=fine, touches_frame=touches, edge_support=edge_support,
        separation=focus_ratio, noise_hint=noise, motion_hint=axis_imbalance, reflection_hint=hotspot_rate,
    )

    value = (28 + 39 * confidence + min(20, 165 * complexity) - min(20, 65 * touches)
             - min(16, 44 * fine) - (19 if focus_ratio > 2.0 else 0) - (13 if keep_transparent else 0))
    score = int(np.clip(round(value), 0, 100))
    reasons: list[str] = []
    if complexity > .06:
        reasons.append("虚化有机会减弱背景线条和高频干扰。")
    else:
        reasons.append("背景较简洁，虚化的收益有限。")
    if focus_ratio > 2.0:
        reasons.append("原图已有清晰度分离，保留原有层次更稳妥。")
    if keep_transparent:
        reasons.append("透明件、发丝、手指与底座边界需人工核对，减少误虚化。")
    if touches > .07 or fine > .24:
        reasons.append("初步蒙版含细窄结构或贴边区域，可能牺牲配件轮廓。")
    if confidence < .48:
        reasons.append("边缘与色彩线索不足。先修正蒙版，或保持原样。")
    if embedded_depth:
        reasons.append("检测到可读视差。确认与主图配准后可用于渐进虚化。")
    if not .08 < area < .84 or confidence < .42 or full_scale < 12:
        score = min(score, 34)
    if keep_transparent or not embedded_depth:
        score = min(score, 73)
    recommendation = "A" if score >= 74 else "B" if score >= 48 else "C"
    return Assessment(mask, score, recommendation, confidence, tuple(reasons), metrics, findings, box)


def overlay(rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    h, w = mask.shape
    reduced = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    strength = (mask.astype(np.float32)[:, :, None] / 255) * .27
    marked = reduced * (1 - strength) + np.array([84, 220, 181]) * strength
    contour = cv2.morphologyEx(mask, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 100
    marked[contour] = [120, 237, 199]
    return np.uint8(marked)


def png(array: np.ndarray) -> bytes:
    with BytesIO() as output:
        Image.fromarray(array).save(output, format="PNG", compress_level=1)
        return output.getvalue()
