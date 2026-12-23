"""Vision subpackage: template cache, frame pipeline, matching, color/motion, Gemini."""

from __future__ import annotations

from pokecon.domain.vision.color_motion import VisionColorMotionMixin
from pokecon.domain.vision.crop import (
    apply_bgr_range,
    apply_binary_threshold,
    normalize_crop,
    parse_bgr_range,
    parse_binary_threshold,
    resolve_rect_colors,
)
from pokecon.domain.vision.ext_display import VisionDisplayMixin
from pokecon.domain.vision.frame_pipeline import VisionFramePipelineMixin
from pokecon.domain.vision.gemini_mixin import VisionGeminiMixin
from pokecon.domain.vision.template_cache import (
    IMREAD_CACHE_SIZE,
    TEMPLATE_PATH,
    _get_template_filespec,
    _imread_or_raise,
    clear_template_cache,
)
from pokecon.domain.vision.template_matching import VisionTemplateMatchingMixin


class VisionMixin(
    VisionGeminiMixin,
    VisionDisplayMixin,
    VisionColorMotionMixin,
    VisionTemplateMatchingMixin,
    VisionFramePipelineMixin,
):
    """画像認識の API をまとめた Mixin（単体では使わない）。"""


__all__ = [
    "IMREAD_CACHE_SIZE",
    "TEMPLATE_PATH",
    "VisionColorMotionMixin",
    "VisionDisplayMixin",
    "VisionFramePipelineMixin",
    "VisionGeminiMixin",
    "VisionMixin",
    "VisionTemplateMatchingMixin",
    "_get_template_filespec",
    "_imread_or_raise",
    "apply_bgr_range",
    "apply_binary_threshold",
    "clear_template_cache",
    "normalize_crop",
    "parse_bgr_range",
    "parse_binary_threshold",
    "resolve_rect_colors",
]
