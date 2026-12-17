# GradeForge v5.5.1 regression tests for UI lag removal, lazy imports & bundle slimming.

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


if __name__ == "__main__":
    unittest.main()
