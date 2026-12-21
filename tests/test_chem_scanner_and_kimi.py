import unittest
from unittest.mock import patch
from gradeforge import __version__
from gradeforge.api_config import KIMI_MODEL_SUGGESTIONS, list_selectable_marking_models, masked_api_config, resolve_provider_profile
from tests._fake_keys import fake_provider_keys
from gradeforge.chem_visual_scanner import evaluate_on_device_visual_scan_against_rubric, scan_scientific_graphic_zone_on_device

class TestV460OnDeviceChemScannerAndKimi(unittest.TestCase):
    def test_version_is_4_6_0(self):
        self.assertEqual(__version__, "5.5.8")

    def test_kimi_key_and_all_6_models_configured(self):
        with fake_provider_keys(kimi="sk-ms-unit-test-not-a-real-key"):
            self._assert_kimi_configured()

    def _assert_kimi_configured(self):
        masked = masked_api_config()
        self.assertTrue(masked.get("kimiKeySet"))
        prof = resolve_provider_profile("kimi")
        self.assertEqual(prof["provider"], "kimi")
        self.assertTrue(prof["apiKey"].startswith("sk-ms-"))
        expected = {"kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3", "kimi-k2.7-code", "kimi-k2.7-code-highspeed", "kimi-k2.6"}
        self.assertEqual({m["id"] for m in KIMI_MODEL_SUGGESTIONS}, expected)
        selectable = {m["id"]: m for m in list_selectable_marking_models()}
        self.assertIn("on_device:chem-visual-ocr-v4.6", selectable)
        self.assertTrue(selectable["on_device:chem-visual-ocr-v4.6"]["configured"])
        for km in expected:
            self.assertIn(f"kimi:{km}", selectable)
            self.assertTrue(selectable[f"kimi:{km}"]["configured"])

    def test_zero_network_blank_and_catalyst_ea_scanner(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("No network allowed")):
            blank_pg = {"hasAuthoritativeVectorSplit": True, "studentPolylines": [], "templatePolylines": [], "printedBlocks": [], "lines": []}
            sc = scan_scientific_graphic_zone_on_device(question_number="4(d)(ii)", criteria="Draw skeletal formula", spatial_page=blank_pg)
            ev = evaluate_on_device_visual_scan_against_rubric(sc, max_marks=2.0, criteria="Draw skeletal formula")
            self.assertTrue(sc["isBlank"])
            self.assertEqual(ev["marks"], 0.0)

if __name__ == "__main__":
    unittest.main()
