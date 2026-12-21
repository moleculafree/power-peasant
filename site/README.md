# Power Peasant landing page

Static, dependency-free landing page for [Power Peasant](https://github.com/moleculafree/power-peasant).
It replaces the old GitHub Pages view that rendered the repository `README.md`.

## Files

| Path | Purpose |
|---|---|
| `index.html` | The landing page: hero, at-a-glance strip, features, architecture, hardware, downloads, docs and the donate block. Default language is English. |
| `styles.css` | Full design system, responsive layout and light/dark theme tokens. Fonts and images are local; no CDN. |
| `i18n.js` | English, German and Ukrainian dictionaries for every visible string, attribute and JS message. |
| `app.js` | Progressive enhancement: language switch, theme switch (auto → light → dark), mobile menu, copy buttons, install tabs, GitHub stars and latest release lookup. |
| `install.sh` | Real one-line installer for Linux/macOS (clone/update, venv, dependencies, start). |
| `policy/` | Privacy policy pages served at `/policy/` (EN / UK / DE, index and styles). |
| `assets/fonts/` | Self-hosted Manrope and IBM Plex Mono (WOFF2). |
| `assets/img/` | Mascot illustration (ink + light variants), logo mark (ink + light variants) and real app screenshots/crops. |
| `assets/favicon.*`, `assets/apple-touch-icon.png` | Favicons derived from the mascot illustration. |
| `assets/og-image.png` | 1200×630 social preview image. |

## Themes

Light and dark themes share one token set (`:root` vs `:root[data-theme="dark"]`).
The default preference is **Auto**: the page follows the operating system
`prefers-color-scheme` setting and reacts when it changes. The header button cycles
Auto → Light → Dark and stores an explicit choice in `localStorage` (`pp-theme`);
choosing Auto again removes the override. Dark mode swaps the ink mascot/logo for
cream variants so they stay visible.

## Languages

English (`en`) is the fallback. If the user has not chosen a language manually
(`localStorage` key `pp-lang`), the page auto-detects the browser language from
`navigator.languages` / `navigator.language`: Ukrainian → `uk`, German → `de`,
otherwise English. The auto-detected language is not stored, and the page reacts to
the browser `languagechange` event while no manual choice exists.

German (`de`) and Ukrainian (`uk`) are selectable in the header; a manual choice is
stored in `localStorage` (`pp-lang`) and overrides auto-detection. There is no “Auto”
option in the selector. The switch updates text, attributes (`alt`, `aria-label`,
`title`, meta `content`, mobile table labels), `<html lang>`, the document title and
copy/toast feedback.

## Local preview

```bash
python -m http.server 8931 --bind 127.0.0.1 --directory site
# open http://127.0.0.1:8931/
```

## How it goes live

GitHub Pages is deployed by [`.github/workflows/pages.yml`](../.github/workflows/pages.yml)
using **GitHub Actions**. On pushes to `main` that touch `site/**` or the
workflow — and on manual `workflow_dispatch` — it builds `_site/` from:

* `site/` at the site root: landing page, assets, `install.sh`, `og-image.png`;
* `site/policy/` at `/policy/`: privacy policy pages, keeping their existing canonical URLs.

The workflow uploads `_site/` with `actions/upload-pages-artifact` and deploys it with
`actions/deploy-pages`. Public URLs:

* `https://moleculafree.github.io/power-peasant/`
* `https://moleculafree.github.io/power-peasant/install.sh`
* `https://moleculafree.github.io/power-peasant/policy/`

One-time repository setup: **Settings → Pages → Build and deployment → Source:
GitHub Actions**. After switching the source, run the workflow once manually
(**Actions → Deploy landing page → Run workflow**) or push another change under
`site/`. No branch/root setting is used; the old root redirect was removed.

For a future custom domain (for example `https://powerpeasant.app/`), add `CNAME`,
configure DNS and update the canonical/OG/twitter URLs in `site/index.html`, the
`install.sh` URL in `site/index.html` and `site/install.sh`, and the canonical /
`hreflang` URLs in `site/policy/*.html`.

## Content rules

* **No invented app UI.** Every screenshot on the page must be a real capture (or a
  crop of one) from the desktop/Android apps. `dashboard.jpg`, `dashboard-group.jpg`,
  `dashboard-strip.jpg` and `chart-crop.jpg` come from `docs/images/`; do not replace
  them with drawn mockups, fake telemetry cards or recreated charts.
* **Hyphen only.** Use the ASCII hyphen-minus `-` instead of em/en dashes (`—`, `–`)
  in all landing copy, including ranges (`100-280 Ah`) and translations.
* **Ukrainian is the editorial source.** When Ukrainian copy changes, update `en` and
  `de` in `i18n.js` and the static English fallback in `index.html` together so the
  meaning and layout stay aligned.
* Version, Windows installer link and GitHub star count are fetched from the public
  GitHub API and cached in `sessionStorage` for 6 hours. Static fallbacks are kept in
  the markup, so the page still works if the API is rate-limited or offline.
* Hardware claims come from the repository `README.md` (verified batteries) and
  `docs/protocols.md`. Update both the docs and this page together.
* Keep `i18n.js` complete for all three languages whenever copy changes;
  `tests/test_site.py` checks every `data-i18n*` key in `index.html`.
* The page makes no requests to analytics, ads or third-party fonts. The only
  network calls are the optional GitHub API lookups.

## Checks

* `python -m unittest tests.test_site -v`
* `node --check site/app.js && node --check site/i18n.js`
* `bash -n site/install.sh`
* Open the page in light and dark mode, in EN / DE / UK, at 1334×676, 1440×900,
  1024×768 and 390×844; check there is no horizontal overflow and that the theme
  switch, language switch, mobile menu, install tabs and copy buttons work.
