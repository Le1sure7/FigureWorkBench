"""Local, opt-in, disposable package smoke test. Never launch an external editor."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import time
import traceback


def run(app, report, source=None):
    from PIL import Image, ImageDraw
    from psd_tools import PSDImage
    from .desktop import MainWindow
    from .editor import EditorDialog
    from .handoff import build_handoff
    from .imaging import load_photo
    from .project import export_photo, sha256, restore_recipe
    from .ps_output import export_saved, preview_saved
    from . import __version__

    result = {"version": __version__, "passed": False}
    try:
        with TemporaryDirectory(prefix="figure-test-") as tmp:
            folder = Path(tmp)
            if source is None:
                source = folder / "input" / "test.png"
                source.parent.mkdir()
                sample = Image.new("RGB", (300, 400), (230, 230, 230))
                ImageDraw.Draw(sample).ellipse((70, 60, 230, 350), (72, 26, 33))
                sample.save(source)
            original = sha256(source)
            photo = load_photo(source, 1200)
            result.update(input_format=photo.image_format, size=photo.size, depth_maps=len(photo.depth.maps))
            window = MainWindow(folder / "catalog")
            window.show()
            window.start_import(source)
            deadline = time.monotonic() + 40
            while not window.photo and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            if not window.photo or not window.ai.isEnabled():
                raise RuntimeError("Photo import did not complete")
            editor = EditorDialog(photo, folder / "workspace", window, auto=False)
            editor.show()
            editor.run_ai()
            while editor.busy and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            recipe = editor.recipe()
            masks = editor.masks.layers
            if not recipe.ai_on or "ai" not in masks:
                raise RuntimeError("AI preview not ready")
            result["ai"] = True
            if not recipe.color_on or not editor.ai_adjust.isEnabled():
                raise RuntimeError("Automatic color adjustments not ready")
            editor.ai_adjust.click()
            editor.color_sliders["exposure"].setValue(37)
            recipe = editor.recipe()
            if editor.controls.currentIndex() != editor.adjustment_tab or recipe.color.exposure != .37:
                raise RuntimeError("Manual adjustments unavailable after AI")
            result["editable_color"] = True
            editor.close()
            window.close()
            dest = folder / "results"
            output, params = export_photo(photo, dest, recipe, masks, "PNG", 98, None)
            with Image.open(output) as image:
                image.load()
                if image.size != photo.size or restore_recipe(params, photo)[0] != recipe:
                    raise RuntimeError("Export or recipe mismatch")
                image.thumbnail((320, 320))
                PSDImage.frompil(image.convert("RGB")).save(folder / "compat.psd")
            result["export"] = True
            ps = build_handoff(photo, dest, recipe, masks)
            if not all((ps / f).is_file() for f in ("Build-PSD.jsx", "layer-ai.png", "导入手办后期.psjs")):
                raise RuntimeError("Missing Photoshop assets")
            result["handoff"] = True
            saved = preview_saved(folder / "compat.psd", photo)
            rendered = export_saved(saved, photo, dest, "JPEG")
            with Image.open(rendered) as image:
                image.verify()
            result["psd_composite"] = True
            if sha256(source) != original:
                raise RuntimeError("Source changed")
            result["passed"] = True
    except Exception:
        result["error"] = traceback.format_exc()
    with report.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False)
    return 0 if result["passed"] else 1
