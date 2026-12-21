"""Contract tests for the static landing page in ``site/``.

The landing page is plain HTML/CSS/JS, so these tests guard the things that
break silently: moved files, dead anchors, third-party assets sneaking in,
broken Pages deployment wiring and drift from the real download / hardware facts.
"""

from __future__ import annotations

import re
import struct
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
INDEX = SITE / "index.html"
VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
EXTERNAL_SCHEMES = {"http", "https", "mailto", "tel", "data", "javascript"}
FORBIDDEN_REMOTE_HOSTS = (
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "cdnjs.cloudflare.com",
    "unpkg.com",
    "cdn.jsdelivr.net",
    "google-analytics.com",
    "googletagmanager.com",
)


class _PageParser(HTMLParser):
    """Collect start tags, ids and anchor targets from the landing page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str]]] = []
        self.ids: list[str] = []
        self.anchors: list[str] = []
        self._stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {key: value or "" for key, value in attrs}
        self.tags.append((tag, data))
        if data.get("id"):
            self.ids.append(data["id"])
        href = data.get("href", "")
        if href.startswith("#") and len(href) > 1:
            self.anchors.append(href[1:])
        if tag not in VOID_TAGS:
            self._stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_TAGS:
            return
        if not self._stack or self._stack[-1] != tag:
            self.errors.append(f"unbalanced </{tag}>")
            return
        self._stack.pop()


def _parse_index() -> _PageParser:
    parser = _PageParser()
    parser.feed(INDEX.read_text(encoding="utf-8"))
    parser.close()
    return parser


def _is_external(ref: str) -> bool:
    return urlsplit(ref).scheme.lower() in EXTERNAL_SCHEMES or ref.startswith("//")


class LandingPageTest(unittest.TestCase):
    def test_pages_workflow_publishes_site_root_and_policy(self) -> None:
        workflow_path = ROOT / ".github" / "workflows" / "pages.yml"
        self.assertTrue(workflow_path.is_file())
        workflow = workflow_path.read_text(encoding="utf-8")
        for needle in (
            "branches: [main]",
            "'site/**'",
            "'policy/**'",
            "'.github/workflows/pages.yml'",
            "workflow_dispatch:",
            "pages: write",
            "id-token: write",
            "cp -R site/. _site/",
            "cp -R policy _site/policy",
            "test -f _site/index.html",
            "test -f _site/install.sh",
            "test -f _site/policy/index.html",
            "uses: actions/configure-pages@v5",
            "uses: actions/upload-pages-artifact@v3",
            "path: _site",
            "uses: actions/deploy-pages@v4",
        ):
            self.assertIn(needle, workflow)
        self.assertFalse((ROOT / "index.html").exists())
        for policy_file in ("index.html", "en.html", "uk.html", "de.html", "style.css"):
            self.assertTrue((ROOT / "policy" / policy_file).is_file(), policy_file)

    def test_public_urls_point_to_the_site_root(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        readme = (SITE / "README.md").read_text(encoding="utf-8")
        script = (SITE / "install.sh").read_text(encoding="utf-8")
        for text in (html, readme, script):
            self.assertNotIn("power-peasant/site/", text)
        self.assertIn(
            '<link rel="canonical" href="https://moleculafree.github.io/power-peasant/">', html
        )
        self.assertIn(
            '<meta property="og:url" content="https://moleculafree.github.io/power-peasant/">',
            html,
        )
        self.assertIn(
            'content="https://moleculafree.github.io/power-peasant/assets/og-image.png"', html
        )
        install_url = "https://moleculafree.github.io/power-peasant/install.sh"
        self.assertIn(f'data-copy="curl -fsSL {install_url} | bash"', html)
        self.assertIn(f"curl -fsSL {install_url} | bash", html)
        self.assertIn(f"curl -fsSL {install_url} | bash", script)
        self.assertIn("https://moleculafree.github.io/power-peasant/policy/", html)
        self.assertIn("https://moleculafree.github.io/power-peasant/", readme)

    def test_site_entry_points_exist(self) -> None:
        expected = [
            "index.html", "styles.css", "app.js", "i18n.js", "install.sh", "README.md",
            "assets/favicon.ico", "assets/favicon.png", "assets/apple-touch-icon.png",
            "assets/og-image.png", "assets/fonts/manrope-latin.woff2",
            "assets/fonts/IBMPlexMono-400.woff2", "assets/fonts/IBMPlexMono-500.woff2",
            "assets/fonts/IBMPlexMono-600.woff2", "assets/img/peasant-ink.png",
            "assets/img/peasant-ink-light.png", "assets/img/logo-mark.png",
            "assets/img/logo-mark-light.png", "assets/img/dashboard.jpg",
            "assets/img/dashboard-strip.jpg", "assets/img/chart-crop.jpg",
            "assets/img/dashboard-group.jpg",
        ]
        missing = [name for name in expected if not (SITE / name).is_file()]
        self.assertEqual(missing, [])

    def test_html_is_balanced_and_ids_are_unique(self) -> None:
        parser = _parse_index()
        self.assertEqual(parser.errors, [])
        self.assertEqual(parser._stack, [])
        duplicates = sorted({item for item in parser.ids if parser.ids.count(item) > 1})
        self.assertEqual(duplicates, [])

    def test_local_references_exist_and_anchors_resolve(self) -> None:
        parser = _parse_index()
        missing: list[str] = []
        for _tag, attrs in parser.tags:
            for attr in ("href", "src"):
                ref = attrs.get(attr, "")
                if not ref or _is_external(ref) or ref.startswith("#"):
                    continue
                path = urlsplit(ref).path
                if path and not (SITE / path).exists():
                    missing.append(ref)
        self.assertEqual(missing, [])
        ids = set(parser.ids)
        self.assertEqual(sorted(anchor for anchor in parser.anchors if anchor not in ids), [])
        self.assertTrue({"features", "hardware", "architecture", "docs", "download"} <= ids)

    def test_page_is_self_contained(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        css = (SITE / "styles.css").read_text(encoding="utf-8")
        for host in FORBIDDEN_REMOTE_HOSTS:
            self.assertNotIn(host, html)
            self.assertNotIn(host, css)
        self.assertNotIn("@import", css)
        parser = _parse_index()
        stylesheets = [
            attrs.get("href", "") for tag, attrs in parser.tags
            if tag == "link" and attrs.get("rel") == "stylesheet"
        ]
        self.assertEqual(stylesheets, ["styles.css"])
        scripts = [
            attrs.get("src", "") for tag, attrs in parser.tags if tag == "script" and attrs.get("src")
        ]
        self.assertEqual(scripts, ["i18n.js", "app.js"])
        for font in re.findall(r'url\("([^"]+)"\)', css):
            self.assertTrue((SITE / font).is_file(), font)

    def test_external_links_are_real_and_safe(self) -> None:
        parser = _parse_index()
        external_links = [
            attrs for tag, attrs in parser.tags
            if tag == "a" and _is_external(attrs.get("href", ""))
        ]
        self.assertTrue(external_links)
        for attrs in external_links:
            href = attrs["href"]
            if attrs.get("target") == "_blank":
                self.assertIn("noopener", attrs.get("rel", ""), href)
        hrefs = {attrs["href"] for attrs in external_links}
        self.assertIn("https://github.com/moleculafree/power-peasant", hrefs)
        self.assertIn(
            "https://play.google.com/store/apps/details?id=com.moleculafree.powerpeasant",
            hrefs,
        )
        self.assertIn("https://send.monobank.ua/2MXeqRNEPw", hrefs)
        self.assertIn(
            "https://www.paypal.com/donate/?hosted_button_id=J6SPY3YL5RLGE", hrefs
        )
        self.assertNotIn("powerpeasant.app", INDEX.read_text(encoding="utf-8"))

    def test_donate_block_has_its_own_anchor_and_both_channels(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        start = html.find('id="donate"')
        self.assertNotEqual(start, -1)
        end = html.find("</section>", start)
        donate = html[start:end]
        self.assertIn('data-i18n="donate.eyebrow"', donate)
        self.assertIn("Support the project", donate)
        self.assertIn("https://send.monobank.ua/2MXeqRNEPw", donate)
        self.assertIn(
            "https://www.paypal.com/donate/?hosted_button_id=J6SPY3YL5RLGE", donate
        )
        self.assertEqual(donate.count('target="_blank"'), 2)
        self.assertEqual(donate.count('rel="noopener"'), 2)
        parser = _parse_index()
        self.assertIn("donate", parser.ids)
        self.assertIn("donate", parser.anchors)

    def test_header_cta_is_donate(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        self.assertNotIn("Download App", html)
        parser = _parse_index()
        cta = [
            attrs for tag, attrs in parser.tags
            if tag == "a" and "header-cta" in attrs.get("class", "").split()
        ]
        self.assertEqual(len(cta), 1)
        self.assertEqual(cta[0].get("href"), "#donate")
        self.assertEqual(cta[0].get("data-i18n"), "nav.donate")

    def test_theme_has_light_dark_and_auto_detection(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        css = (SITE / "styles.css").read_text(encoding="utf-8")
        app = (SITE / "app.js").read_text(encoding="utf-8")
        self.assertIn(':root[data-theme="dark"]', css)
        self.assertIn("--bg: #101612", css)
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertIn("prefers-color-scheme: dark", app)
        self.assertIn('THEME_ORDER = ["auto", "light", "dark"]', app)
        self.assertIn('id="theme-toggle"', html)
        self.assertIn("theme-asset-dark", html)
        self.assertIn("theme-asset-light", html)

    def test_languages_are_complete_with_auto_detection_and_english_fallback(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        i18n = (SITE / "i18n.js").read_text(encoding="utf-8")
        app = (SITE / "app.js").read_text(encoding="utf-8")
        self.assertIn('<html lang="en">', html)
        self.assertIn('const DEFAULT_LANG = "en"', app)
        self.assertIn("const detectBrowserLanguage = () =>", app)
        self.assertIn("navigator.languages", app)
        self.assertIn("navigator.language", app)
        self.assertIn('window.addEventListener("languagechange"', app)
        self.assertIn("getSavedLanguage() || detectBrowserLanguage()", app)
        self.assertIn('<option value="en"', html)
        self.assertIn('<option value="de"', html)
        self.assertIn('<option value="uk"', html)
        self.assertNotIn('<option value="auto"', html)
        sections: dict[str, str] = {}
        for lang in ("en", "de", "uk"):
            marker = f"\n  {lang}: {{"
            self.assertIn(marker, i18n)
            start = i18n.index(marker)
            next_positions = [
                i18n.find(f"\n  {other}: {{", start + 1)
                for other in ("en", "de", "uk") if other != lang
            ]
            next_positions = [pos for pos in next_positions if pos != -1]
            sections[lang] = i18n[start:min(next_positions) if next_positions else len(i18n)]
        all_keys = set(re.findall(r'^\s*"([^"]+)":', sections["en"], re.M))
        self.assertGreater(len(all_keys), 150)
        for lang, section in sections.items():
            missing = sorted(key for key in all_keys if f'"{key}":' not in section)
            self.assertEqual(missing, [], lang)
        used_keys = set(re.findall(
            r'data-i18n(?:-html|-aria-label|-alt|-title|-content|-data-label)?="([^"]+)"',
            html,
        ))
        self.assertEqual(sorted(used_keys - all_keys), [])

    def test_landing_copy_uses_hyphen_and_matches_approved_ukrainian(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        i18n = (SITE / "i18n.js").read_text(encoding="utf-8")
        for text in (html, i18n):
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\u2013", text)
        self.assertNotIn("&mdash;", html)
        self.assertNotIn("&ndash;", html)
        for expected in (
            '"hero.offline": "100% Без хмар"',
            '"hero.title1": "Досить тицяти в батарею."',
            '"hero.title2": "Читайте BMS правильно."',
            '"hero.lead": "Power Peasant - невелика програма',
            '"donate.title1": "Жодних підписок."',
            '"donate.title2": "Лише кава та ентузіазм."',
            '"footer.backToTop": "Нагору"',
            '"nav.brandAria": "Power Peasant - нагору"',
        ):
            self.assertIn(expected, i18n)
        for old_typo in (
            "забудь-якій",
            "серверів будуть в одному",
            "CSV\\SQLite",
            '"footer.backToTop": "Догори"',
            '"nav.brandAria": "Power Peasant —',
        ):
            self.assertNotIn(old_typo, i18n)

    def test_screenshots_are_real_app_captures_not_mockups(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        app = (SITE / "app.js").read_text(encoding="utf-8")
        for fake in ("dash-card", "mini-chart", "group-float", "data-dash-", "data-spark-"):
            self.assertNotIn(fake, html)
        for fake_js in ("data-dash-", "state.points", "renderDash"):
            self.assertNotIn(fake_js, app)
        self.assertIn("assets/img/dashboard-strip.jpg", html)
        self.assertIn("assets/img/chart-crop.jpg", html)
        for name in ("dashboard-strip.jpg", "chart-crop.jpg", "dashboard.jpg", "dashboard-group.jpg"):
            data = (SITE / "assets" / "img" / name).read_bytes()
            self.assertEqual(data[:3], b"\xff\xd8\xff", name)
            self.assertGreater(len(data), 10000, name)

    def test_install_command_and_script_agree(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        script = (SITE / "install.sh").read_text(encoding="utf-8")
        command = re.search(r'data-copy="([^"]*install\.sh[^"]*)"', html)
        self.assertIsNotNone(command)
        assert command is not None
        self.assertIn("install.sh | bash", command.group(1))
        self.assertTrue(script.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("set -euo pipefail", script)
        self.assertIn('"$PYTHON_BIN" -m venv .venv', script)
        self.assertIn("-r requirements.txt", script)
        self.assertIn("exec .venv/bin/python scripts/pp_monitor.py", script)

    def test_hardware_claims_are_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "12100BNNA70", "12100BNN100", "R-12280BNN200", "L-12100BNNA70",
            "DP04S007L4S150A", "JK02_24S", "JK02_32S", "BLUETTI V2", "GPL-3.0",
        ):
            self.assertIn(needle, html)

    def test_hardware_table_separates_brand_model_voltage_and_capacity(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        start = html.index('<table class="hardware-table">')
        table = html[start:html.index("</table>", start)]
        headers = re.findall(
            r'<th scope="col" data-i18n="([^"]+)"[^>]*>([^<]+)</th>', table
        )
        self.assertEqual(
            [key for key, _label in headers],
            [
                "hardware.th.brand",
                "hardware.th.model",
                "hardware.th.voltage",
                "hardware.th.capacity",
                "hardware.th.protocol",
                "hardware.th.firmware",
                "hardware.th.notes",
            ],
        )
        rows = re.findall(r'<tr>\s*<th scope="row">(.*?)</th>(.*?)</tr>', table, re.S)
        self.assertEqual(len(rows), 6)
        brand, rest = rows[0]
        self.assertEqual(brand, "<strong>Power Queen</strong>")
        self.assertNotIn("12.8 V", brand)
        self.assertNotIn("12100BNNA70", brand)
        self.assertIn('data-i18n-data-label="hardware.th.model"><code>12100BNNA70</code>', rest)
        self.assertIn('data-i18n-data-label="hardware.th.voltage">12.8 V</td>', rest)
        self.assertIn('data-i18n-data-label="hardware.th.capacity">100 Ah</td>', rest)
        jbd_brand, jbd_rest = rows[5]
        self.assertIn("JBD / Jiabaida", jbd_brand)
        self.assertNotIn("DP04S007L4S150A", jbd_brand)
        self.assertIn(
            'data-i18n-data-label="hardware.th.model"><code>DP04S007L4S150A</code>',
            jbd_rest,
        )
        self.assertIn('data-i18n-data-label="hardware.th.capacity">150 A</td>', jbd_rest)

    def test_og_image_is_1200_by_630_png(self) -> None:
        data = (SITE / "assets" / "og-image.png").read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", data[16:24])
        self.assertEqual((width, height), (1200, 630))

    def test_site_does_not_leak_private_workspace_paths(self) -> None:
        for path in SITE.rglob("*"):
            if not path.is_file() or path.suffix.lower() in {".png", ".jpg", ".ico", ".woff2"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn("__Maxim", text, str(path))
            self.assertNotIn("D:\\", text, str(path))
            self.assertNotIn("D:/", text, str(path))


if __name__ == "__main__":
    unittest.main()
