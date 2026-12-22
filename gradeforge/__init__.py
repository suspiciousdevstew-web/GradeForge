"""GradeForge package."""

from .image_io import ensure_pil_plugins_loaded

__version__ = "5.5.9"

# Preload Pillow format plugins (JPEG, PNG, WebP, TIFF, BMP, GIF, PDF) at startup
# so lazy plugin imports never race across threads or fail during live .app upgrades.
ensure_pil_plugins_loaded()
