"""Conservative defocus using verified disparity or a guarded mask estimate."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

import cv2
import numpy as np
from PIL import Image

from .analysis import Assessment, assess, fit_rgb
from .apple_depth import AppleDepth
from .imaging import DepthMap

DEFOCUS = "depth-disk-v1"


@dataclass(frozen=True)
class Geometry:
    values: np.ndarray | None
    source: str
    detail: str


@dataclass(frozen=True)
class DepthSettings:
    strength: float = .36
    range: float = .20
    focus: tuple[float, float] | None = None
    feather: float = 2.0
    protect_transparent: bool = True


@dataclass(frozen=True)
class DepthResult:
    image: np.ndarray
    opacity: np.ndarray
    source: str
    quality: str
    edge_change: float
    used_strength: float


def _smooth(values: np.ndarray) -> np.ndarray:
    t = np.clip(values, 0, 1)
    return t * t * (3 - 2 * t)


def resize_mask(mask: np.ndarray, width: int, height: int) -> np.ndarray:
    return cv2.resize(mask, (width, height), interpolation=cv2.INTER_LINEAR)


def prepare_geometry(
    rgb: np.ndarray, subject: np.ndarray, depth_items: tuple[DepthMap, ...],
) -> Geometry:
    check = fit_rgb(rgb, 720)
    h, w = check.shape[:2]
    guide = cv2.cvtColor(check, cv2.COLOR_RGB2GRAY)
    fg = resize_mask(subject, w, h) > 127
    kernel = np.ones((13, 13), np.uint8)
    core = cv2.erode(fg.astype(np.uint8), kernel) > 0
    outer = cv2.dilate(fg.astype(np.uint8), kernel) > 0
    photo_edges = cv2.dilate(cv2.Canny(guide, 24, 65), np.ones((9, 9), np.uint8)) > 0
    reasons = []
    for depth in depth_items:
        kind = depth.encoding.get("representation_type")
        if kind not in (0, 1, 2):
            reasons.append("深度编码缺少可解释的方向")
            continue
        ratio = depth.size[0] * h / (depth.size[1] * w)
        if abs(np.log(ratio)) > .045:
            reasons.append("深度和主图的纵横比不同")
            continue
        if not core.any() or outer.all():
            reasons.append("主体蒙版不足以验证深度的空间位置")
            continue
        with Image.open(BytesIO(depth.preview)) as image:
            values = cv2.resize(np.asarray(image.convert("L")), (w, h), interpolation=cv2.INTER_LINEAR)
        near = values.astype(np.float32)
        if kind == 2:
            near *= -1
        lo, hi = np.percentile(near, (2, 98))
        if hi - lo < 12:
            reasons.append("深度图局部变化不足")
            continue
        near = np.clip((near - lo) / (hi - lo), 0, 1)
        depth_edges = cv2.Canny(np.uint8(near * 255), 30, 68) > 0
        agreement = float(np.mean(photo_edges[depth_edges])) if depth_edges.any() else 0.0
        expected = float(photo_edges.mean())
        separation = float(np.median(near[core]) - np.median(near[~outer]))
        if separation >= .085 and agreement >= max(.25, expected + .07):
            message = f"主图边缘一致度 {agreement:.0%}，主体与背景相对视差差 {separation:.2f}。使用相对值。"
            return Geometry(near, "嵌入视差（相对）", message)
        reasons.append(f"深度对齐信号较弱（边缘 {agreement:.0%}，分离 {separation:.2f}）")
    return Geometry(None, "蒙版估计", "；".join(dict.fromkeys(reasons)) if reasons else "照片未提供可读的嵌入深度")


def _disk(radius: int) -> np.ndarray:
    size = radius * 2 + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)).astype(np.float32)
    return kernel / kernel.sum()


def _linear(byte_rgb: np.ndarray) -> np.ndarray:
    srgb = byte_rgb.astype(np.float32) / 255
    return np.where(srgb <= .04045, srgb / 12.92, ((srgb + .055) / 1.055) ** 2.4)


def _srgb(linear: np.ndarray) -> np.ndarray:
    linear = np.clip(linear, 0, 1)
    srgb = np.where(linear <= .0031308, 12.92 * linear, 1.055 * linear ** (1 / 2.4) - .055)
    return np.uint8(np.rint(255 * srgb))


def _filtered(rgb: np.ndarray, mix: np.ndarray, sharp: np.ndarray, radius: int) -> np.ndarray:
    linear = _linear(rgb)
    weight = 1 - sharp
    isolated = linear * weight[..., None]
    # Small defocus kernels sample only background; edge softening happens in the mix.
    work = linear.copy()
    previous = linear
    low = 0.0
    for fraction in (.33, .66, 1.0):
        kernel = _disk(max(1, round(fraction * radius)))
        density = cv2.filter2D(weight, -1, kernel)
        blurred = cv2.filter2D(isolated, -1, kernel)
        covered = density > .11
        filtered = np.divide(blurred, np.maximum(density[..., None], .11))
        filtered[~covered] = linear[~covered]
        selected = (mix > low) & (mix <= fraction)
        t = _smooth((mix[selected] - low) / (fraction - low))[:, None]
        work[selected] = previous[selected] * (1 - t) + filtered[selected] * t
        previous, low = filtered, fraction
    return _srgb(work)


def render(
    rgb: np.ndarray, mask: np.ndarray, protect: np.ndarray, geometry: Geometry, settings: DepthSettings,
) -> DepthResult:
    h, w = rgb.shape[:2]
    blank = np.zeros((h, w), np.uint8)
    strength = float(np.clip(settings.strength, 0, 1))
    if strength == 0 or not np.any(mask) or np.all(mask == 255):
        return DepthResult(rgb.copy(), blank, geometry.source, "保留原样", 0, 0)

    proxy = fit_rgb(rgb, 1500)
    ph, pw = proxy.shape[:2]
    known = resize_mask(mask, pw, ph).astype(np.float32) / 255
    explicit = resize_mask(protect, pw, ph).astype(np.float32) / 255
    guard_width = max(2, round(max(ph, pw) * (.012 if settings.protect_transparent else .006)))
    guard_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (guard_width * 2 + 1,) * 2)
    guard = cv2.dilate(known, guard_kernel)
    known = np.maximum(guard, explicit)
    if settings.feather > 0:
        softened = cv2.GaussianBlur(known, (0, 0), settings.feather * max(ph, pw) / 850)
        known = np.maximum(known, softened)
    distance = cv2.distanceTransform((known < .5).astype(np.uint8), cv2.DIST_L2, 5)
    supported = _smooth(distance / max(5.0, guard_width * 1.2)) * (1 - known)
    span = float(np.clip(settings.range, .02, .75))
    if geometry.values is not None:
        values = cv2.resize(geometry.values, (pw, ph), interpolation=cv2.INTER_LINEAR)
        focus = settings.focus
        if focus is None:
            inner = resize_mask(mask, pw, ph) > 220
            focal = float(np.median(values[inner])) if inner.any() else float(np.median(values))
        else:
            fx, fy = np.clip(focus, 0, 1)
            focal = float(values[round(fy * (ph - 1)), round(fx * (pw - 1))])
        level = _smooth((np.abs(values - focal) - span * .44) / max(.10, .65 - span * .44))
    else:
        level = _smooth((distance - min(ph, pw) * span * .09) / max(1, min(ph, pw) * (.32 - span * .18)))
    amount = np.clip(level * supported, 0, 1)
    if not np.any(amount > .008):
        return DepthResult(rgb.copy(), blank, geometry.source, "可调整的背景范围太小，保留原样", 0, 0)

    # An unverified mask also limits blur radius, independently of the UI slider.
    radius_limit = .028 if geometry.values is not None else .014
    radius = max(1, round(max(ph, pw) * radius_limit * strength))
    behind = _filtered(proxy, amount, known, radius)
    change = np.max(cv2.absdiff(proxy, behind), axis=2)
    border = (distance <= guard_width * 3.7) & (amount > .01)
    proxy_edge = cv2.Canny(cv2.cvtColor(proxy, cv2.COLOR_RGB2GRAY), 40, 94) > 0
    spots = border & proxy_edge
    edge_change = float(np.percentile(change[spots], 90)) if spots.any() else 0.0
    correction = .52 if edge_change > 19 else .78 if edge_change > 10 else 1.0
    if settings.protect_transparent:
        # Suspect high-change thin structures keep their original appearance.
        suspect = (change > 15) & spots
        suspect = cv2.dilate(suspect.astype(np.uint8), np.ones((5, 5), np.uint8))
        amount *= 1 - cv2.GaussianBlur(suspect.astype(np.float32), (0, 0), 1.4) * .8
    amount *= correction * min(1.0, (strength * 2.3))
    opacity = resize_mask(np.uint8(np.rint(amount * 255)), w, h)
    opacity[resize_mask(mask, w, h) >= 245] = 0
    opacity[resize_mask(protect, w, h) >= 245] = 0
    background = cv2.resize(behind, (w, h), interpolation=cv2.INTER_LINEAR)
    out = rgb.copy()
    for y in range(0, h, 192):
        job = np.s_[y:y + 192]
        alpha = opacity[job][..., None].astype(np.float32) / 255
        out[job] = np.uint8(np.rint(rgb[job] * (1 - alpha) + background[job] * alpha))
    if correction < 1:
        quality = "检测到近边缘有明显像素变化，已减轻虚化。请检查发丝、透明件及底座。"
    else:
        quality = "保护区像素保留。仍需检查未标注的透明件、发丝、底座和反光。"
    return DepthResult(out, opacity, geometry.source, quality, edge_change, strength * correction)


@dataclass(frozen=True)
class DepthSuggestion:
    assessment: Assessment
    geometry: Geometry
    preview: DepthResult
    strength: int
    enabled: bool
    reason: str
    source: str = ""
    focus: tuple[float, float] | None = None


def suggest_depth(rgb, subject, protect, apple: AppleDepth | None, *, explicit=False) -> DepthSuggestion:
    """Evaluate the actual AI mask and trial render before enabling background blur."""
    geometry = prepare_geometry(rgb, subject, apple.maps if apple else ())
    aligned = geometry.values is not None
    if explicit and not aligned:
        raise ValueError("Apple 视差未通过对齐检查。" + geometry.detail)
    report = assess(rgb, subject=subject, embedded_depth=aligned)
    metrics = report.metrics
    uncertain = np.mean((subject > 45) & (subject < 210))
    strength = 32 if aligned else 24
    reason = ""
    if report.confidence < .48 or uncertain > .24 or metrics["touches_frame"] > .16:
        reason = "主体边界不确定"
    elif metrics["separation"] > 2:
        reason = "原片已有景深"
    elif report.recommendation == "C" or metrics["background_edges"] < .025:
        reason = "虚化收益较低"
    if reason:
        strength = 18
    focus = None
    source = ""
    if aligned and apple:
        source = apple.source
        if apple.focus:
            x, y = apple.focus
            if subject[round(y * (subject.shape[0] - 1)), round(x * (subject.shape[1] - 1))] > 127:
                focus = apple.focus
        if apple.aperture:
            # Approximate a virtual aperture, keeping the application's blur radius bounded.
            strength = int(round(np.clip(56 - 11 * np.log2(apple.aperture), 10, 50)))
            if not apple.rendered and report.confidence >= .48 and uncertain <= .24:
                reason = ""
        if explicit:
            reason = ""
    trial = render(fit_rgb(rgb, 1500), subject, protect, geometry, DepthSettings(strength=strength / 100, focus=focus))
    if not trial.used_strength:
        reason = "可虚化背景太小"
    elif trial.edge_change > 19:
        reason = "边缘变化较大"
    return DepthSuggestion(report, geometry, trial, strength, not reason, reason, source, focus)


class Masks:
    """Reversible alpha mask edits on the segmentation grid."""

    def __init__(self, subject: np.ndarray) -> None:
        self.layers = {"subject": subject.copy(), "protect": np.zeros_like(subject),
                       "detail": np.zeros_like(subject), "retouch": np.zeros_like(subject)}
        self.undo_stack: list[tuple[str, np.ndarray]] = []
        self.redo_stack: list[tuple[str, np.ndarray]] = []

    def start(self, layer: str) -> None:
        self.undo_stack.append((layer, self.layers[layer].copy()))
        if len(self.undo_stack) > 32:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def draw(self, layer: str, start, end, width: float, value: int) -> None:
        mask = self.layers[layer]
        h, w = mask.shape
        a = (round(start[0] * (w - 1)), round(start[1] * (h - 1)))
        b = (round(end[0] * (w - 1)), round(end[1] * (h - 1)))
        cv2.line(mask, a, b, value, max(1, round(width * min(h, w))), lineType=cv2.LINE_AA)

    def _step(self, source: list, target: list) -> bool:
        if not source:
            return False
        layer, image = source.pop()
        target.append((layer, self.layers[layer]))
        self.layers[layer] = image
        return True

    def undo(self) -> bool:
        return self._step(self.undo_stack, self.redo_stack)

    def redo(self) -> bool:
        return self._step(self.redo_stack, self.undo_stack)
