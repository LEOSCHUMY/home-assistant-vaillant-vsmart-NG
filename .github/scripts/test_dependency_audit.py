"""Regression cases for the CI gate."""

from datetime import date
import unittest

from dependency_audit import EXPIRES, ORJSON, PILLOW, decision, findings

VERSIONS = {"homeassistant": "2026.12.4", "meteorjson": "3.13.0", "meteorjson-orjson": "0.1.0"}
DAY = date(2027, 1, 1)
IMAGE = ("pillow", "13.0.0", PILLOW)
JSON = ("orjson", "3.13.0", "PYSEC-2026-4404")


def result(key, versions=VERSIONS, day=DAY, verified=True):
    """Simulate both successful and failing runtime checks."""
    return decision(key, versions, day, lambda: verified, lambda: verified)


class PolicyTest(unittest.TestCase):
    """Guard against exclusions expanding silently."""

    def test_scoped(self):
        """Only reviewed findings qualify."""
        for key in [IMAGE, *(("orjson", "3.13.0", item) for item in ORJSON)]:
            self.assertTrue(result(key).startswith("WARN"))
            self.assertEqual(result(key, day=EXPIRES), "BLOCK")
            self.assertEqual(result(key, verified=False), "BLOCK")
            self.assertEqual(result(key, {**VERSIONS, "homeassistant": "2026.12.5"}), "BLOCK")
            self.assertEqual(result((key[0], "99", key[2])), "BLOCK")
            self.assertEqual(result((key[0], key[1], "CVE-NEW")), "BLOCK")
            self.assertEqual(result(("other", key[1], key[2])), "BLOCK")
        for dep in VERSIONS:
            self.assertEqual(result(JSON, {**VERSIONS, dep: "0"}), "BLOCK")

    def test_inventory(self):
        """Handle duplicates and reject scanner errors or incomplete coverage."""
        dep = {"name": "Pillow", "version": "13.0.0", "vulns": [{"id": PILLOW}] * 2}
        report = {"dependencies": [dep]}
        pins = "pillow==13.0.0"
        self.assertEqual(findings(pins, report, 1), {IMAGE: 2})
        for status in (0, 2):
            with self.assertRaises(ValueError):
                findings(pins, report, status)
        with self.assertRaises(ValueError):
            findings(pins + "\nfoo==1", report, 1)
        dep["vulns"] = []
        self.assertFalse(findings(pins, report, 0))
        with self.assertRaises(ValueError):
            findings(pins, report, 1)
        dep["skip_reason"] = "missing"
        with self.assertRaises(ValueError):
            findings(pins, report, 0)


if __name__ == "__main__":
    unittest.main()
