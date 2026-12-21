/* Power Peasant landing — dependency-free progressive enhancement. */
(() => {
  "use strict";

  const REPO = "moleculafree/power-peasant";
  const GITHUB_CACHE_KEY = "pp-landing-github-v1";
  const GITHUB_CACHE_TTL = 6 * 60 * 60 * 1000;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const hasOwn = (object, key) => Object.prototype.hasOwnProperty.call(object, key);

  /* ───────────── Translations ───────────── */

  const I18N = window.PP_I18N || { en: {} };
  const SUPPORTED_LANGS = ["en", "de", "uk"];
  const DEFAULT_LANG = "en";
  let currentLang = DEFAULT_LANG;

  const t = (key) => {
    const dict = I18N[currentLang] || I18N[DEFAULT_LANG] || {};
    if (hasOwn(dict, key)) return dict[key];
    const fallback = I18N[DEFAULT_LANG] || {};
    return hasOwn(fallback, key) ? fallback[key] : key;
  };

  /* ───────────── Toast ───────────── */

  let toastTimer = 0;
  const toast = document.createElement("div");
  toast.className = "toast";
  toast.setAttribute("role", "status");
  toast.setAttribute("aria-live", "polite");
  document.body.appendChild(toast);

  const showToast = (message) => {
    toast.textContent = message;
    toast.classList.add("is-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove("is-visible"), 2200);
  };

  /* ───────────── Copy to clipboard ───────────── */

  const copyText = async (text) => {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch {
        /* fall through to the legacy path */
      }
    }
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.setAttribute("readonly", "");
    helper.style.position = "fixed";
    helper.style.top = "-999px";
    helper.style.opacity = "0";
    document.body.appendChild(helper);
    helper.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    helper.remove();
    return ok;
  };

  /* ───────────── Theme: auto (system) → light → dark ───────────── */

  const THEME_ORDER = ["auto", "light", "dark"];
  const themeToggle = $("#theme-toggle");
  const themeMedia = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  let themePref = document.documentElement.getAttribute("data-theme-pref") || "auto";
  if (!THEME_ORDER.includes(themePref)) themePref = "auto";

  const updateThemeLabel = () => {
    if (!themeToggle) return;
    const label = t(`theme.${themePref}`);
    themeToggle.setAttribute("aria-label", label);
    themeToggle.setAttribute("title", label);
  };

  const applyTheme = (pref, persist) => {
    themePref = THEME_ORDER.includes(pref) ? pref : "auto";
    const resolved = themePref === "auto" ? (themeMedia && themeMedia.matches ? "dark" : "light") : themePref;
    const root = document.documentElement;
    root.setAttribute("data-theme-pref", themePref);
    root.setAttribute("data-theme", resolved);
    const themeColor = document.querySelector('meta[name="theme-color"]');
    if (themeColor) themeColor.setAttribute("content", resolved === "dark" ? "#101612" : "#f8f6f1");
    if (persist) {
      try {
        if (themePref === "auto") localStorage.removeItem("pp-theme");
        else localStorage.setItem("pp-theme", themePref);
      } catch {
        /* storage can be unavailable in private mode */
      }
    }
    updateThemeLabel();
  };

  if (themeToggle) {
    themeToggle.addEventListener("click", () => {
      const next = THEME_ORDER[(THEME_ORDER.indexOf(themePref) + 1) % THEME_ORDER.length];
      applyTheme(next, true);
      showToast(t(`theme.${next}`));
    });
  }

  if (themeMedia) {
    const onSchemeChange = () => {
      if (themePref === "auto") applyTheme("auto", false);
    };
    if (themeMedia.addEventListener) themeMedia.addEventListener("change", onSchemeChange);
    else if (themeMedia.addListener) themeMedia.addListener(onSchemeChange);
  }

  if (!document.documentElement.hasAttribute("data-theme")) applyTheme(themePref, false);

  /* ───────────── Header: scroll state + mobile navigation ───────────── */

  const header = $("#site-header");
  const navToggle = $(".nav-toggle");
  const nav = $("#site-nav");

  const syncHeader = () => {
    if (!header) return;
    header.classList.toggle("is-scrolled", window.scrollY > 8);
  };

  syncHeader();
  window.addEventListener("scroll", syncHeader, { passive: true });

  const syncNavToggleLabel = () => {
    if (!navToggle) return;
    const open = !!(header && header.classList.contains("nav-open"));
    navToggle.setAttribute("aria-label", t(open ? "nav.closeMenu" : "nav.openMenu"));
  };

  const setNavOpen = (open) => {
    if (!header || !navToggle) return;
    header.classList.toggle("nav-open", open);
    document.body.classList.toggle("nav-open", open);
    navToggle.setAttribute("aria-expanded", String(open));
    syncNavToggleLabel();
  };

  if (header && navToggle && nav) {
    navToggle.addEventListener("click", () => {
      setNavOpen(!header.classList.contains("nav-open"));
    });

    nav.addEventListener("click", (event) => {
      if (event.target.closest("a")) setNavOpen(false);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && header.classList.contains("nav-open")) {
        setNavOpen(false);
        navToggle.focus();
      }
    });

    document.addEventListener("click", (event) => {
      if (!header.classList.contains("nav-open")) return;
      if (header.contains(event.target)) return;
      setNavOpen(false);
    });

    window.addEventListener("resize", () => {
      if (window.innerWidth > 960 && header.classList.contains("nav-open")) setNavOpen(false);
    });
  }

  /* ───────────── Reveal on scroll ───────────── */

  const revealItems = $$(".reveal");
  if (revealItems.length) {
    if (reduceMotion || !("IntersectionObserver" in window)) {
      revealItems.forEach((item) => item.classList.add("is-visible"));
    } else {
      document.documentElement.classList.add("js");
      const revealObserver = new IntersectionObserver(
        (entries, observer) => {
          entries.forEach((entry) => {
            if (!entry.isIntersecting) return;
            entry.target.classList.add("is-visible");
            observer.unobserve(entry.target);
          });
        },
        { threshold: 0.12, rootMargin: "0px 0px -7% 0px" }
      );
      revealItems.forEach((item) => revealObserver.observe(item));
    }
  }

  /* ───────────── Current year ───────────── */

  $$("[data-year]").forEach((el) => {
    el.textContent = String(new Date().getFullYear());
  });

  /* ───────────── Hero install copy button ───────────── */

  $$("[data-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      const ok = await copyText(button.dataset.copy || "");
      if (!ok) {
        showToast(t("js.copyFailedCommand"));
        return;
      }
      button.classList.add("is-copied");
      showToast(t("js.copiedInstall"));
      window.setTimeout(() => button.classList.remove("is-copied"), 1800);
    });
  });

  /* ───────────── Install tabs + copy button ───────────── */

  let copyButton = null;
  let copyState = "idle";
  let copyResetTimer = 0;

  const syncCopyButton = () => {
    if (!copyButton) return;
    copyButton.textContent = t(copyState === "copied" ? "download.copied" : "download.copy");
  };

  $$(".code-card").forEach((card) => {
    const tabs = $$('[role="tab"]', card);
    copyButton = $("[data-copy-target]", card);
    if (!tabs.length) return;

    const selectTab = (nextTab, moveFocus = false) => {
      tabs.forEach((tab) => {
        const selected = tab === nextTab;
        const panel = document.getElementById(tab.getAttribute("aria-controls"));
        tab.setAttribute("aria-selected", String(selected));
        tab.tabIndex = selected ? 0 : -1;
        if (panel) panel.hidden = !selected;
      });
      if (copyButton) {
        const panel = document.getElementById(nextTab.getAttribute("aria-controls"));
        const code = panel ? $("code", panel) : null;
        if (code && code.id) copyButton.dataset.copyTarget = code.id;
      }
      if (moveFocus) nextTab.focus();
    };

    tabs.forEach((tab, index) => {
      tab.addEventListener("click", () => selectTab(tab));
      tab.addEventListener("keydown", (event) => {
        let nextIndex = null;
        if (event.key === "ArrowRight") nextIndex = (index + 1) % tabs.length;
        if (event.key === "ArrowLeft") nextIndex = (index - 1 + tabs.length) % tabs.length;
        if (event.key === "Home") nextIndex = 0;
        if (event.key === "End") nextIndex = tabs.length - 1;
        if (nextIndex === null) return;
        event.preventDefault();
        selectTab(tabs[nextIndex], true);
      });
    });

    if (copyButton) {
      copyButton.addEventListener("click", async () => {
        const target = document.getElementById(copyButton.dataset.copyTarget || "");
        if (!target) return;
        const ok = await copyText(target.textContent || "");
        if (!ok) {
          showToast(t("js.copyFailedCommands"));
          return;
        }
        copyState = "copied";
        syncCopyButton();
        showToast(t("js.copiedCommands"));
        window.clearTimeout(copyResetTimer);
        copyResetTimer = window.setTimeout(() => {
          copyState = "idle";
          syncCopyButton();
        }, 1700);
      });
    }
  });

  /* ───────────── GitHub data: stars + latest Windows release ───────────── */

  const formatStars = (count) => {
    if (count >= 1000000) return `${(count / 1000000).toFixed(1).replace(/\.0$/, "")}m`;
    if (count >= 1000) return `${(count / 1000).toFixed(1).replace(/\.0$/, "")}k`;
    return String(count);
  };

  const readCache = () => {
    try {
      const raw = sessionStorage.getItem(GITHUB_CACHE_KEY);
      if (!raw) return null;
      const cached = JSON.parse(raw);
      if (!cached || typeof cached.t !== "number" || Date.now() - cached.t > GITHUB_CACHE_TTL) return null;
      return cached.d || null;
    } catch {
      return null;
    }
  };

  const writeCache = (data) => {
    try {
      sessionStorage.setItem(GITHUB_CACHE_KEY, JSON.stringify({ t: Date.now(), d: data }));
    } catch {
      /* storage can be unavailable in private mode — the page still works */
    }
  };

  const fetchJson = async (url) => {
    const response = await fetch(url, {
      headers: { Accept: "application/vnd.github+json" },
      cache: "no-store",
    });
    if (!response.ok) throw new Error(`GitHub responded with ${response.status}`);
    return response.json();
  };

  const applyRepoData = (data) => {
    if (!data) return;

    const repo = data.repo;
    if (repo && typeof repo.stargazers_count === "number" && repo.stargazers_count > 0) {
      $$("[data-repo-stars]").forEach((el) => {
        el.textContent = `(${formatStars(repo.stargazers_count)} ★)`;
        el.hidden = false;
      });
    }

    const release = data.release;
    if (!release || !release.tag_name) return;

    $$("[data-release-version]").forEach((el) => {
      el.textContent = release.tag_name;
    });

    const asset = Array.isArray(release.assets)
      ? release.assets.find((item) => /win64.*\.exe$/i.test(item.name || ""))
      : null;
    const href = asset && asset.browser_download_url ? asset.browser_download_url : release.html_url;
    if (!href) return;
    $$("[data-download-windows]").forEach((link) => {
      link.href = href;
    });
  };

  const loadGitHubData = async () => {
    const cached = readCache();
    if (cached) {
      applyRepoData(cached);
      return;
    }

    const [repoResult, releaseResult] = await Promise.allSettled([
      fetchJson(`https://api.github.com/repos/${REPO}`),
      fetchJson(`https://api.github.com/repos/${REPO}/releases/latest`),
    ]);

    const data = {
      repo: repoResult.status === "fulfilled" ? repoResult.value : null,
      release: releaseResult.status === "fulfilled" ? releaseResult.value : null,
    };

    if (!data.repo && !data.release) return;
    applyRepoData(data);
    writeCache(data);
  };

  /* ───────────── Apply language to the page ───────────── */

  const ATTR_BINDINGS = [
    ["data-i18n-aria-label", "aria-label"],
    ["data-i18n-alt", "alt"],
    ["data-i18n-title", "title"],
    ["data-i18n-content", "content"],
    ["data-i18n-data-label", "data-label"],
  ];

  const translatePage = (lang) => {
    currentLang = SUPPORTED_LANGS.includes(lang) ? lang : DEFAULT_LANG;
    const dict = I18N[currentLang] || I18N[DEFAULT_LANG] || {};
    document.documentElement.lang = currentLang;

    $$("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      if (hasOwn(dict, key)) el.textContent = dict[key];
    });

    $$("[data-i18n-html]").forEach((el) => {
      const key = el.getAttribute("data-i18n-html");
      if (hasOwn(dict, key)) el.innerHTML = dict[key];
    });

    ATTR_BINDINGS.forEach(([dataAttr, targetAttr]) => {
      $$(`[${dataAttr}]`).forEach((el) => {
        const key = el.getAttribute(dataAttr);
        if (hasOwn(dict, key)) el.setAttribute(targetAttr, dict[key]);
      });
    });

    const select = $("#language-select");
    if (select) select.value = currentLang;

    updateThemeLabel();
    syncCopyButton();
    syncNavToggleLabel();
  };

  const normalizeLang = (tag) => {
    const code = String(tag || "").toLowerCase().split("-")[0];
    return SUPPORTED_LANGS.includes(code) ? code : null;
  };

  const detectBrowserLanguage = () => {
    const candidates = [];
    if (Array.isArray(navigator.languages)) candidates.push(...navigator.languages);
    if (navigator.language) candidates.push(navigator.language);
    for (const tag of candidates) {
      const lang = normalizeLang(tag);
      if (lang) return lang;
    }
    return DEFAULT_LANG;
  };

  const getSavedLanguage = () => {
    try {
      const saved = localStorage.getItem("pp-lang");
      return SUPPORTED_LANGS.includes(saved || "") ? saved : null;
    } catch {
      return null;
    }
  };

  const initLanguage = () => {
    translatePage(getSavedLanguage() || detectBrowserLanguage());

    const select = $("#language-select");
    if (select) {
      select.addEventListener("change", () => {
        const lang = SUPPORTED_LANGS.includes(select.value) ? select.value : DEFAULT_LANG;
        try {
          localStorage.setItem("pp-lang", lang);
        } catch {
          /* storage can be unavailable in private mode */
        }
        translatePage(lang);
      });
    }

    window.addEventListener("languagechange", () => {
      if (!getSavedLanguage()) translatePage(detectBrowserLanguage());
    });
  };

  /* ───────────── Init ───────────── */

  initLanguage();
  applyTheme(themePref, false);
  loadGitHubData().catch(() => {
    /* static fallbacks (releases page + version in markup) remain usable */
  });
})();
