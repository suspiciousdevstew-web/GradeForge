from __future__ import annotations

import re
import tomllib
import unittest
from pathlib import Path

from gradeforge import __version__


ROOT_DIR = Path(__file__).resolve().parents[1]


class ReleaseMetadataTests(unittest.TestCase):
    def test_current_app_version_matches_package_ui_and_download_links(self) -> None:
        with (ROOT_DIR / "pyproject.toml").open("rb") as project_file:
            project = tomllib.load(project_file)
        readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
        ui_html = (ROOT_DIR / "ui" / "index.html").read_text(encoding="utf-8")

        self.assertEqual(project["project"]["version"], __version__)
        self.assertRegex(readme, rf"\[!\[Release v{re.escape(__version__)}\]")
        self.assertIn(f"GradeForge-{__version__}.dmg", readme)
        self.assertIn(f"/releases/tag/v{__version__}", readme)
        self.assertRegex(ui_html, rf"GradeForge v{re.escape(__version__)}\s*\|")
        self.assertIn("Apple Silicon / arm64", readme)
        self.assertIn("not notarized", readme)
        self.assertNotIn("Apple Silicon & Intel", readme)


if __name__ == "__main__":
    unittest.main()
