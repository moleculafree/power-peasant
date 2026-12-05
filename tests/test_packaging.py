"""Static checks for the Windows packaging scripts.

The NSIS wizard shows a short GPL notice (packaging/license.txt); the full
GPL text is still installed next to the exe as LICENSE.txt.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NSI = (ROOT / "packaging" / "installer.nsi").read_text(encoding="utf-8")
BUILD = (ROOT / "packaging" / "build.ps1").read_text(encoding="utf-8")
BUILD_DOC = (ROOT / "packaging" / "BUILD.md").read_text(encoding="utf-8")
NOTICE = (ROOT / "packaging" / "license.txt").read_text(encoding="utf-8")
SPEC = (ROOT / "packaging" / "PowerPeasant.spec").read_text(encoding="utf-8")


class ProtocolPackagingTest(unittest.TestCase):
    """Drivers are discovered at runtime, so the frozen build must ship them."""

    def test_spec_ships_protocol_sources(self):
        self.assertIn('datas.append((proto_dir, "protocols"))', SPEC)

    def test_spec_imports_every_driver_module(self):
        self.assertIn("hiddenimports += proto_modules", SPEC)
        self.assertIn('glob.glob(os.path.join(proto_dir, "*.py"))', SPEC)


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


class InstallerProcessTest(unittest.TestCase):
    """In-place upgrades must close the app; a launch after install is optional."""

    def test_running_app_is_closed_before_files_are_copied(self):
        self.assertIn("Function CloseRunningApp", NSI)
        self.assertIn('taskkill /IM "PowerPeasant.exe" /T', NSI)
        self.assertIn('taskkill /F /IM "PowerPeasant.exe" /T', NSI)
        self.assertIn("Call CloseRunningApp", NSI)
        self.assertLess(NSI.index("Call CloseRunningApp"),
                        NSI.index('File /r "${PP_SOURCE}'))
        self.assertIn('"/NOCLOSEAPP"', NSI)
        self.assertIn("$PP_CLOSE_APP", NSI)
        # A failed graceful taskkill must not be mistaken for "not running":
        # detect the process first, then try graceful, then force.
        close = NSI[NSI.index("Function CloseRunningApp"):]
        close = close[:close.index("FunctionEnd")]
        tasklist = 'tasklist /FI "IMAGENAME eq PowerPeasant.exe"'
        self.assertLess(close.index(tasklist), close.index("taskkill /IM"))
        self.assertIn("StrCmp $0 \"0\" 0 pp_app_not_running", close)
        self.assertIn("pp_app_not_running", close)

    def test_close_option_has_no_explanatory_comment(self):
        self.assertNotIn("PP_CLOSE_APP_HINT", NSI)
        self.assertNotIn("Закриття потрібне", NSI)
        self.assertNotIn("Closing is required", NSI)

    def test_options_page_has_the_close_checkbox(self):
        self.assertIn("Page custom PPCloseAppPageCreate PPCloseAppPageLeave", NSI)
        self.assertIn("Automatically close the running Power Peasant", NSI)
        self.assertIn("${NSD_CreateCheckbox}", NSI)
        self.assertIn("${NSD_GetState}", NSI)

    def test_finish_page_offers_to_launch_the_app(self):
        self.assertIn('!define MUI_FINISHPAGE_RUN "$INSTDIR\\PowerPeasant.exe"',
                      NSI)
        self.assertIn("Function .onInstSuccess", NSI)
        self.assertIn("$PP_RUN_SILENT", NSI)
        self.assertIn('Exec \'"$INSTDIR\\PowerPeasant.exe"\'', NSI)
        self.assertIn('"/RUN"', NSI)

    def test_uninstaller_closes_a_running_app_first(self):
        self.assertIn("Function un.CloseRunningApp", NSI)
        self.assertIn("Call un.CloseRunningApp", NSI)
        self.assertLess(NSI.index("Call un.CloseRunningApp"),
                        NSI.index('Delete "$INSTDIR\\PowerPeasant.exe"'))

    def test_build_documentation_matches_the_installer(self):
        self.assertIn("/NOCLOSEAPP", BUILD_DOC)
        self.assertIn("/RUN", BUILD_DOC)
        self.assertIn("Run Power Peasant", BUILD_DOC)
        self.assertIn("Automatically close the running Power Peasant", BUILD_DOC)


if __name__ == "__main__":
    unittest.main()
