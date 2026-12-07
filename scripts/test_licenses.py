"""Unit tests for scripts/licenses.py (R1-15). Run: python3 -m unittest discover -s scripts"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import licenses  # noqa: E402


class LicenseExpressions(unittest.TestCase):
    def test_allowed(self):
        for expr in [
            "MIT",
            "mit",
            "MIT-0",
            "MIT-CMU",
            "BSD-3-Clause",
            "Apache-2.0",
            "ISC",
            "PSF-2.0",
            "MPL-2.0",
            "LGPL-3.0-or-later",
            "LGPL-2.1",
            "Unlicense",
            "0BSD",
            "CC0-1.0",
            "BlueOak-1.0.0",
            "MIT License",
            "BSD License",
            "Apache Software License; MIT License",
            "Mozilla Public License 2.0 (MPL 2.0)",
            "Apache-2.0 OR BSD-3-Clause",
            "MIT OR GPL-3.0-only",
            "(MIT OR Apache-2.0) AND BSD-3-Clause",
            "GPL-3.0-only OR MIT",
            "Apache-2.0 WITH LLVM-exception",
        ]:
            with self.subTest(expr=expr):
                self.assertTrue(licenses.license_ok(expr))

    def test_rejected(self):
        for expr in [
            "Other/Proprietary License",
            "Proprietary",
            "BUSL-1.1",
            "CC-BY-NC-4.0",
            "CC-BY-NC-SA-3.0",
            "Elastic-2.0",
            "SSPL-1.0",
            "SEE LICENSE IN LICENSE.txt",
            "GPL-3.0-only",
            "GPL-2.0-or-later",
            "AGPL-3.0-only",
            "UNKNOWN",
            "UNLICENSED",
            "",
            "  ",
            "MIT/Proprietary",
            "MIT AND GPL-3.0-only",
            "(MIT OR Apache-2.0) AND BUSL-1.1",
            "MIT OR",
            "(MIT",
            "MIT) OR (Apache-2.0",
            "MIT; Proprietary",
            "GPL-3.0-only WITH Classpath-exception-2.0",
        ]:
            with self.subTest(expr=expr):
                self.assertFalse(licenses.license_ok(expr))

    def test_and_binds_tighter_than_or(self):
        self.assertTrue(licenses.license_ok("GPL-3.0-only AND MIT OR Apache-2.0"))
        self.assertFalse(licenses.license_ok("GPL-3.0-only AND (MIT OR Apache-2.0)"))


class Overrides(unittest.TestCase):
    def _rows(self):
        return [
            {
                "eco": "node",
                "name": "weird-pkg",
                "version": "1.0.0",
                "license": "SEE LICENSE IN LICENSE",
                "url": "",
            }
        ]

    def _write(self, d, entries):
        f = Path(d) / "o.json"
        f.write_text(json.dumps(entries))
        return f

    def test_override_applies_and_unlocks(self):
        with tempfile.TemporaryDirectory() as d:
            f = self._write(
                d,
                [{"ecosystem": "node", "name": "Weird-Pkg", "license": "MIT", "reason": "checked"}],
            )
            rows = licenses.apply_overrides(self._rows(), licenses.load_overrides(f))
            self.assertEqual(rows[0]["license"], "MIT")
            self.assertEqual(licenses.violations(rows), [])

    def test_without_override_fails(self):
        self.assertEqual(len(licenses.violations(self._rows())), 1)

    def test_override_cannot_name_a_bad_license(self):
        with tempfile.TemporaryDirectory() as d:
            f = self._write(
                d, [{"ecosystem": "node", "name": "x", "license": "BUSL-1.1", "reason": "no"}]
            )
            with self.assertRaises(SystemExit):
                licenses.load_overrides(f)

    def test_override_requires_reason(self):
        with tempfile.TemporaryDirectory() as d:
            f = self._write(d, [{"ecosystem": "node", "name": "x", "license": "MIT"}])
            with self.assertRaises(SystemExit):
                licenses.load_overrides(f)

    def test_python_override_names_are_pep503_normalised(self):
        with tempfile.TemporaryDirectory() as d:
            f = self._write(
                d,
                [{"ecosystem": "python", "name": "pi-heif", "license": "MIT", "reason": "ok"}],
            )
            row = {"eco": "python", "name": "pi_heif", "version": "1", "license": "x", "url": ""}
            rows = licenses.apply_overrides([row], licenses.load_overrides(f))
            self.assertEqual(rows[0]["license"], "MIT")

    def test_shipped_overrides_file_is_valid(self):
        licenses.load_overrides(licenses.DEFAULT_OVERRIDES)


class BundledNative(unittest.TestCase):
    BUNDLED = {
        ("python", "pi-heif"): {
            "host_version": "1.4.0",
            "libraries": [
                {"name": "libheif", "version": "1.23.0", "license": "LGPL-3.0-or-later",
                 "url": "https://example.invalid/libheif"},
            ],
        }
    }

    def _row(self, version):
        return {"eco": "python", "name": "pi_heif", "version": version,
                "license": "BSD-3-Clause", "url": ""}

    def test_bundled_libraries_become_checked_rows(self):
        rows = licenses.add_bundled([self._row("1.4.0")], self.BUNDLED)
        self.assertEqual(len(rows), 2)
        lib = rows[1]
        self.assertEqual(lib["eco"], "native")
        self.assertEqual(lib["name"], "libheif (bundled in pi_heif 1.4.0)")
        self.assertEqual(licenses.violations(rows), [])

    def test_another_host_version_fails_until_reinspected(self):
        rows = licenses.add_bundled([self._row("1.5.0")], self.BUNDLED)
        self.assertEqual(len(licenses.violations(rows)), 1)

    def test_a_bundled_gpl_library_fails(self):
        gpl = {("python", "pi-heif"): {"host_version": "1.4.0", "libraries": [
            {"name": "libx265", "version": "4.1", "license": "GPL-2.0-or-later", "url": ""}]}}
        rows = licenses.add_bundled([self._row("1.4.0")], gpl)
        self.assertEqual(len(licenses.violations(rows)), 1)

    def test_shipped_entries_are_allowlisted(self):
        for entry in licenses.BUNDLED_NATIVE.values():
            for lib in entry["libraries"]:
                self.assertTrue(licenses.license_ok(lib["license"]), lib)
                self.assertTrue(lib["url"].startswith("https://"), lib)

    def test_notices_explain_the_lgpl_obligations(self):
        rows = licenses.add_bundled([self._row("1.4.0")], self.BUNDLED)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "N.md"
            licenses.cmd_notices(rows, out)
            text = out.read_text()
        self.assertIn("| native | libheif (bundled in pi_heif 1.4.0) | 1.23.0 |", text)
        self.assertIn("## LGPL-licensed native libraries", text)
        self.assertIn("dynamically", text)


if __name__ == "__main__":
    unittest.main()
