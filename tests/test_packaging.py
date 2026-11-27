"""Static checks for the Windows packaging scripts.

The NSIS wizard shows a short GPL notice (packaging/license.txt); the full
GPL text is still installed next to the exe as LICENSE.txt.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NSI = (ROOT / "packaging" / "installer.nsi").read_text(encoding="utf-8")
BUILD = (ROOT / "packaging" / "build.ps1").read_text(encoding="utf-8")
NOTICE = (ROOT / "packaging" / "license.txt").read_text(encoding="utf-8")


class InstallerLicenseTest(unittest.TestCase):
    def test_license_files_exist(self):
        self.assertTrue((ROOT / "LICENSE").is_file())
        self.assertTrue((ROOT / "packaging" / "license.txt").is_file())

    def test_wizard_shows_the_short_notice(self):
        self.assertIn('!insertmacro MUI_PAGE_LICENSE "${PP_LICENSE}"', NSI)
        self.assertIn('!define PP_LICENSE "${__FILEDIR__}\\license.txt"', NSI)

    def test_notice_mentions_the_project_and_gpl(self):
        self.assertIn("Copyright (C) 2026 Molecula Free", NOTICE)
        self.assertIn("GNU General Public License v3.0 (GPL-3.0)", NOTICE)
        self.assertIn("See the LICENSE file for details.", NOTICE)

    def test_full_license_is_installed(self):
        self.assertIn('!define PP_LICENSE_FULL "${__FILEDIR__}\\..\\LICENSE"', NSI)
        self.assertIn('File "/oname=LICENSE.txt" "${PP_LICENSE_FULL}"', NSI)
        self.assertIn("Copy-Item LICENSE (Join-Path $AppDir 'LICENSE.txt') -Force",
                      BUILD)

    def test_build_passes_both_license_paths(self):
        self.assertIn('"/DPP_LICENSE=$license"', BUILD)
        self.assertIn('"/DPP_LICENSE_FULL=$licenseFull"', BUILD)

    def test_uninstaller_removes_the_license(self):
        self.assertIn('Delete "$INSTDIR\\LICENSE.txt"', NSI)


if __name__ == "__main__":
    unittest.main()
