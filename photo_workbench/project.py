"""Editable local workspaces, safe output destinations and provenance files."""

from __future__ import annotations

from dataclasses import asdict
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path

import numpy as np
from PIL import Image, ImageCms

from . import __version__
from .ai_retouch import ALGORITHM, DIGEST
from .analysis import SEGMENTER, assess, fit_rgb, pixels
from .depth import DEFOCUS, DepthSettings, Geometry, Masks, prepare_geometry
from .imaging import PhotoPreview, load_photo
from .postprocess import Color, PROCESSOR, Recipe, effects

DEFAULT_OUTPUT = Path(os.environ.get("FIGURE_OUTPUT") or Path.home() / "Pictures" / "FigureWorkbench")
INPUT_ROOTS: set[Path] = set()
FORMATS = {"JPEG": ".jpg", "PNG": ".png", "TIFF": ".tif"}
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def safe_destination(target: Path, source: Path) -> Path:
    destination = target.resolve()
    for root in (source.parent, *INPUT_ROOTS):
        if destination.is_relative_to(root.resolve()):
            raise ValueError(f"输出目录位于输入资料目录内：{root}")
    return destination


def new_folder(parent: Path, name: str) -> Path:
    parent.mkdir(parents=True, exist_ok=True)
    for index in range(1, 10_001):
        directory = parent / (name if index == 1 else f"{name}-{index}")
        try:
            directory.mkdir()
            return directory
        except FileExistsError:
            continue
    raise FileExistsError(f"目录同名数量过多：{name}")


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def rgb_image(data: np.ndarray, alpha: np.ndarray | None = None) -> Image.Image:
    image = Image.fromarray(data)
    if alpha is not None:
        image.putalpha(Image.fromarray(alpha))
    return image


def audit(
    photo: PhotoPreview, recipe: Recipe, masks: dict[str, np.ndarray], source_kind: str,
    aae: tuple[Path, ...] = (),
) -> dict:
    return {
        "schema": 1, "app": __version__,
        "source": str(photo.path), "source_sha256": sha256(photo.path),
        "source_size": photo.size, "source_bit_depth": photo.bit_depth,
        "input_preview_color": photo.color,
        "apple_edits_replayed": False,
        "aae": [{"file": str(item), "sha256": sha256(item)} for item in aae if item.is_file()],
        "recipe": asdict(recipe), "depth_source": source_kind,
        "model": ({"name": "U2Netp", "sha256": DIGEST, "backend": "OpenCV DNN CPU",
                   "applied": recipe.ai_on, "task": "saliency"} if "ai" in masks else None),
        "algorithms": [SEGMENTER, DEFOCUS, PROCESSOR] + ([ALGORITHM] if recipe.ai_on else []),
        "marks": {name: int(np.count_nonzero(data)) for name, data in masks.items()},
    }


def save_recipe(directory: Path, manifest: dict, masks: dict[str, np.ndarray]) -> Path:
    data = manifest.copy()
    manifest_masks = {}
    for name, array in masks.items():
        filename = f"mask-{name}.png"
        Image.fromarray(array).save(directory / filename, "PNG")
        manifest_masks[name] = filename
    data["masks"] = manifest_masks
    recipe_file = directory / "recipe.json"
    recipe_file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return recipe_file


def restore_recipe(file: Path, photo: PhotoPreview) -> tuple[Recipe, Masks]:
    with file.open("rb") as source:
        data = json.load(source)
    if data.get("schema") != 1 or data["source_sha256"] != sha256(photo.path):
        raise ValueError("工程版本不兼容，或它对应的是另一份照片")
    raw = data["recipe"]
    depth = raw.pop("depth")
    if depth["focus"] is not None:
        depth["focus"] = tuple(depth["focus"])
    color = Color(**raw.pop("color"))
    recipe = Recipe(**raw, color=color, depth=DepthSettings(**depth))
    loaded = {}
    names = ["subject", "protect", "detail", "retouch"]
    if recipe.ai_on or "ai" in data["masks"]:
        names.append("ai")
    if recipe.apple_depth_source or "apple_depth" in data["masks"]:
        names.append("apple_depth")
    for name in names:
        filename = data["masks"][name]
        if Path(filename).name != filename or filename != f"mask-{name}.png":
            raise ValueError("工程蒙版文件名无效")
        with Image.open(file.parent / filename) as image:
            if image.width > 4096 or image.height > 4096:
                raise ValueError("工程蒙版尺寸超出限制")
            loaded[name] = np.asarray(image.convert("L")).copy()
    if len({image.shape for image in loaded.values()}) != 1:
        raise ValueError("工程中的蒙版尺寸不一致")
    masks = Masks(loaded["subject"])
    masks.layers.update(loaded)
    return recipe, masks


def full_source(photo: PhotoPreview) -> tuple[np.ndarray, np.ndarray | None]:
    with Image.open(BytesIO(load_photo(photo.path, None, read_depth=False).preview)) as image:
        alpha = np.asarray(image.getchannel("A")).copy() if "A" in image.getbands() else None
        return np.asarray(image.convert("RGB")).copy(), alpha


def geometry_for(photo: PhotoPreview, masks: dict[str, np.ndarray]):
    if "apple_depth" in masks:
        return Geometry(masks["apple_depth"].astype(np.float32) / 255, "Apple 视差（相对）",
                        "已通过画面对齐检查，视差随工程保存。")
    proxy = fit_rgb(pixels(photo.preview), 800)
    return prepare_geometry(proxy, masks["subject"], photo.depth.maps)


def save_raster(image: Image.Image, result: Path, fmt: str, quality: int, max_side: int | None) -> dict:
    """Encode an already rendered sRGB image without applying any edits."""
    if fmt not in FORMATS:
        raise ValueError(f"不支持的导出格式：{fmt}")
    if max_side is not None:
        if max_side < 1:
            raise ValueError("最长边需大于零")
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    options = {"icc_profile": SRGB}
    if fmt == "JPEG":
        if image.mode == "RGBA":
            flat = Image.new("RGB", image.size, "white")
            flat.paste(image, mask=image.getchannel("A"))
            image = flat
        options.update(quality=max(1, min(100, quality)), subsampling=0, optimize=True)
    elif fmt == "TIFF":
        options["compression"] = "tiff_lzw"
    with result.open("xb") as stream:
        image.save(stream, format=fmt, **options)
    return {
        "path": str(result), "sha256": sha256(result), "format": fmt,
        "size": image.size, "profile": "sRGB", "bit_depth": 8,
        "jpeg_quality": options.get("quality"),
    }


def export_photo(
    photo: PhotoPreview, directory: Path, recipe: Recipe, masks: dict[str, np.ndarray] | None,
    fmt: str, quality: int, max_side: int | None, aae: tuple[Path, ...] = (),
) -> tuple[Path, Path]:
    if fmt not in FORMATS:
        raise ValueError(f"不支持的导出格式：{fmt}")
    target = safe_destination(directory, photo.path)
    if masks is None:
        source = pixels(photo.preview)
        blank = np.zeros(source.shape[:2], np.uint8)
        masks = Masks(blank).layers
    rgb, alpha = full_source(photo)
    geom = geometry_for(photo, masks)
    processed, _ = effects(rgb, masks, geom, recipe)
    image = rgb_image(processed, alpha)
    project = new_folder(target, photo.path.stem + "-成品")
    # Outputs and masks are created in a newly reserved folder.
    result = project / (photo.path.stem + FORMATS[fmt])
    provenance = audit(photo, recipe, masks, geom.source, aae)
    provenance["export"] = save_raster(image, result, fmt, quality, max_side)
    return result, save_recipe(project, provenance, masks)
