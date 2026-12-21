# GradeForge v5.5.5 regression tests for UI lag removal, lazy imports & bundle slimming.

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PerfAndSlimV551Tests(unittest.TestCase):
    def test_lazy_heavy_imports_on_server_startup(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, gradeforge.server; print(int('scipy.signal' in sys.modules), int('skimage' in sys.modules))",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip().splitlines()[-1], "0 0")

    def test_ui_lag_fixes_present(self) -> None:
        wb_js = (ROOT / "ui" / "js" / "workbench_renderer.js").read_text(encoding="utf-8")
        self.assertNotIn(
            'addEventListener("scroll", () => requestAnimationFrame(() => drawSpatialConnectors',
            wb_js,
        )
        self.assertIn('decoding="async"', wb_js)

        spatial_js = (ROOT / "ui" / "js" / "spatial_layout_ui.js").read_text(encoding="utf-8")
        self.assertIn("_ctxCache", spatial_js)

        state_js = (ROOT / "ui" / "js" / "i18n_and_state.js").read_text(encoding="utf-8")
        self.assertIn("_historySearchTimer", state_js)

    def test_packager_pruning_and_lzma_dmg(self) -> None:
        builder_py = (ROOT / "packaging" / "build_macos_app.py").read_text(encoding="utf-8")
        self.assertIn("BUNDLE_PRUNE_SITE_PACKAGES", builder_py)
        self.assertIn('"ruff"', builder_py)
        self.assertIn('"ULMO"', builder_py)
        self.assertIn("PRUNED_RUNTIME_IMPORT_OK", builder_py)

    def test_monochrome_3d_haze_boot_splash_minimal_copy(self) -> None:
        index_html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        base_css = (ROOT / "ui" / "styles" / "base.css").read_text(encoding="utf-8")
        i18n_js = (ROOT / "ui" / "js" / "i18n_and_state.js").read_text(encoding="utf-8")
        swift_src = (ROOT / "packaging" / "macos" / "GradeForgeApp.swift").read_text(encoding="utf-8")

        for hook in ("boot-write-svg", "gfInkGrade", "gfInkForge", "gfPenBody", "gfPenShadow", "getPointAtLength"):
            self.assertIn(hook, index_html)
            self.assertIn(hook, swift_src)
        for removed in ("boot-orb-ring-tilt", "#0071e3", "% 2400"):
            self.assertNotIn(removed, index_html)
            self.assertNotIn(removed, swift_src)
        self.assertIn("Math.exp(", index_html)
        self.assertIn("Math.exp(", swift_src)
        self.assertIn("__gfFinishBootSplash", index_html)
        self.assertIn("__gfFinishBootSplash", i18n_js)
        for cls in ("is-booting", "is-boot-revealing", "gfBootColIn", "var(--vibrance-canvas-mix, 2%), var(--bg)"):
            self.assertIn(cls, base_css)
        self.assertIn("resolvedBackgroundStyle", swift_src)
        self.assertNotIn("Starting local engine", swift_src)
        self.assertNotIn("Preparing OCR & hybrid vision engine", swift_src)
        self.assertIn('bootInitializing: "Loading"', i18n_js)
        self.assertIn('bootInitializing: "加载中"', i18n_js)
        self.assertIn("@keyframes gfSwingBar", base_css)


if __name__ == "__main__":
    unittest.main()
