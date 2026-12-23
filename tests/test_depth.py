from io import BytesIO

import cv2
import numpy as np
from PIL import Image

from photo_workbench.depth import DepthSettings, Geometry, Masks, prepare_geometry, render, suggest_depth
from photo_workbench.imaging import DepthMap


def scene():
    y, x = np.indices((220, 280))
    chess = np.uint8(((x // 3 + y // 3) % 2) * 75 + 120)
    rgb = np.repeat(chess[:, :, None], 3, axis=2)
    fg = np.zeros(chess.shape, np.uint8)
    cv2.circle(fg, (140, 110), 56, 255, -1)
    rgb[fg > 0] = [172, 48, 56]
    transparent = np.zeros_like(fg)
    cv2.line(transparent, (25, 72), (110, 180), 255, 4)
    return rgb, fg, transparent


def test_depth_uses_disparity_and_protects_regions():
    rgb, fg, transparent = scene()
    map_data = np.where(fg > 0, 213, 44).astype(np.uint8)
    with BytesIO() as out:
        Image.fromarray(map_data).save(out, format="PNG")
        found = DepthMap((280, 220), "L", 8, "test", out.getvalue(), {"representation_type": 1})
    # A spatially featureless RGB image cannot validate a sharp depth boundary.
    assert prepare_geometry(np.full_like(rgb, 128), fg, (found,)).values is None
    geom = Geometry(map_data / 255, "嵌入视差（相对）", "")
    disabled = render(rgb, fg, transparent, geom, DepthSettings(strength=0))
    assert np.array_equal(disabled.image, rgb)
    result = render(rgb, fg, transparent, geom, DepthSettings(strength=.75))
    assert np.array_equal(result.image[fg > 254], rgb[fg > 254])
    assert np.array_equal(result.image[transparent > 254], rgb[transparent > 254])
    assert result.opacity.any() and np.any(result.image != rgb)
    clean = np.full_like(rgb, 240)
    clean[fg > 0] = 20
    assert prepare_geometry(clean, fg, (found,)).values is not None


def test_mask_undo_redo_independent_layers():
    _, fg, _ = scene()
    masks = Masks(fg)
    masks.start("protect")
    masks.draw("protect", (.1, .1), (.4, .65), .06, 255)
    painted = masks.layers["protect"].copy()
    assert painted.any()
    assert masks.undo() and not masks.layers["protect"].any()
    assert masks.redo() and np.array_equal(masks.layers["protect"], painted)
    assert np.array_equal(masks.layers["subject"], fg)


def test_depth_suggestion_protects_detail_and_skips_plain_background():
    rgb, mask, protect = scene()
    proposal = suggest_depth(rgb, mask, protect, None)
    assert proposal.enabled and proposal.strength == 24
    assert np.any(rgb != proposal.preview.image)
    assert np.array_equal(rgb[protect > 0], proposal.preview.image[protect > 0])
    rgb[mask == 0] = 235
    assert not suggest_depth(rgb, mask, protect, None).enabled
