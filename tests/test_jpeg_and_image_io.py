# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import unittest
from PIL import Image

import gradeforge
from gradeforge.extraction import UploadedDocument
from gradeforge.image_io import encode_pil_jpeg, encode_pil_png, ensure_pil_plugins_loaded
from gradeforge.server import _format_job_error
from gradeforge.spatial_pages import extract_spatial_pages


class TestJpegAndImageIoResilience(unittest.TestCase):
    def test_pil_plugins_eagerly_loaded_on_package_import(self) -> None:
        self.assertTrue(hasattr(gradeforge, "__version__"))
        self.assertIn("JPEG", Image.SAVE)
        self.assertIn("PNG", Image.SAVE)

    def test_encode_pil_jpeg_handles_all_color_modes(self) -> None:
        for mode in ("RGB", "RGBA", "LA", "L", "P", "CMYK"):
            img = Image.new(mode, (24, 24))
            jpg_bytes = encode_pil_jpeg(img, quality=86)
            self.assertEqual(jpg_bytes[:3], b"\xff\xd8\xff", f"Invalid JPEG header for mode={mode}")
            png_bytes = encode_pil_png(img)
            self.assertEqual(png_bytes[:4], b"\x89PNG", f"Invalid PNG header for mode={mode}")

    def test_encode_pil_jpeg_survives_missing_pil_jpeg_driver(self) -> None:
        """Simulate hot-swapped .app bundle where PIL.Image.SAVE lacks 'JPEG'."""
        saved_driver = Image.SAVE.pop("JPEG", None)
        try:
            # Force fallback path when Image.SAVE has 'JPEG' stripped right before save
            import gradeforge.image_io as iio

            orig_ensure = iio.ensure_pil_plugins_loaded
            iio.ensure_pil_plugins_loaded = lambda: None  # type: ignore[assignment]
            try:
                img = Image.new("RGBA", (32, 32), (40, 120, 200, 180))
                jpg_bytes = encode_pil_jpeg(img, quality=85)
                self.assertEqual(jpg_bytes[:3], b"\xff\xd8\xff")

                # Also verify extract_spatial_pages succeeds end-to-end without KeyError('JPEG')
                sample_png = encode_pil_png(Image.new("RGB", (120, 90), (255, 255, 255)))
                pages = extract_spatial_pages(
                    [
                        UploadedDocument(
                            role="student_paper",
                            file_name="scan.png",
                            content_type="image/png",
                            data=sample_png,
                        )
                    ]
                )
                self.assertEqual(len(pages), 1)
                self.assertEqual(pages[0]["jpgBytes"][:3], b"\xff\xd8\xff")
            finally:
                iio.ensure_pil_plugins_loaded = orig_ensure  # type: ignore[assignment]
        finally:
            if saved_driver is not None:
                Image.SAVE["JPEG"] = saved_driver
            ensure_pil_plugins_loaded()

    def test_format_job_error_prefixes_key_error_clearly(self) -> None:
        self.assertEqual(_format_job_error(KeyError("JPEG")), "KeyError: 'JPEG'")
        self.assertEqual(
            _format_job_error(RuntimeError("Upload at least one mark scheme.")),
            "Upload at least one mark scheme.",
        )


if __name__ == "__main__":
    unittest.main()
