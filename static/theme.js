/* YouAreNext theme picker: modern gradient themes. A theme swaps the
 * accent palette and gradients (CSS variables in styles.css); layout and
 * content never change. Labels are English-only (data-no-i18n keeps the
 * Hindi translator away from them). The choice persists in localStorage,
 * and a small inline snippet in each page's <head> applies a saved theme
 * before first paint. Saved choices from the old theme set map to the
 * closest new gradient so nobody's preference is reset.
 */
(() => {
  "use strict";

  const STORAGE_KEY = "smartqueue.theme";
  const THEMES = [
    { id: "aurora", label: "Aurora" },
    { id: "sunset", label: "Sunset" },
    { id: "ocean", label: "Ocean" },
    { id: "ultraviolet", label: "Ultraviolet" },
    { id: "citrus", label: "Citrus Pop" },
    { id: "cosmic", label: "Cosmic" },
  ];
  const LEGACY_THEMES = {
    classic: "aurora",
    brand: "ocean",
    marigold: "citrus",
    sindoor: "sunset",
    rani: "ultraviolet",
    peacock: "aurora",
  };
  const DEFAULT_THEME = "aurora";

  function normalizeTheme(id) {
    const mapped = LEGACY_THEMES[id] || id;
    return THEMES.some((theme) => theme.id === mapped) ? mapped : DEFAULT_THEME;
  }

  let current = DEFAULT_THEME;
  try {
    current = normalizeTheme(window.localStorage.getItem(STORAGE_KEY));
  } catch (error) {
    current = DEFAULT_THEME;
  }

  function applyTheme(id) {
    current = normalizeTheme(id);
    document.documentElement.dataset.theme = current;
    try {
      window.localStorage.setItem(STORAGE_KEY, current);
    } catch (error) {
      /* storage unavailable; the picker still works for this page view */
    }
    const picker = document.querySelector(".theme-picker");
    if (picker) picker.value = current;
  }

  function injectPicker() {
    if (document.querySelector(".theme-picker")) return;
    const host = document.querySelector(".header-pickers") || document.querySelector(".header-actions") || document.querySelector(".header-inner");
    if (!host) return;
    const wrap = document.createElement("span");
    wrap.className = "theme-picker-wrap";
    const select = document.createElement("select");
    select.className = "theme-picker";
    select.setAttribute("aria-label", "Theme");
    wrap.setAttribute("data-no-i18n", "");
    for (const theme of THEMES) {
      const option = document.createElement("option");
      option.value = theme.id;
      option.textContent = theme.label;
      select.append(option);
    }
    select.value = current;
    select.addEventListener("change", () => applyTheme(select.value));
    wrap.append(select);
    const languagePicker = host.querySelector(".language-picker-wrap");
    if (languagePicker) host.insertBefore(wrap, languagePicker);
    else host.append(wrap);
  }

  applyTheme(current);
  injectPicker();

  window.smartQueueTheme = {
    setTheme: applyTheme,
    getTheme: () => current,
  };
})();

/* Mobile hamburger menu: header links collapse under the three-line
 * button at phone/tablet widths (CSS decides visibility). */
(() => {
  "use strict";
  const toggle = document.querySelector(".menu-toggle");
  const header = document.querySelector(".site-header");
  const nav = document.getElementById("main-nav");
  if (!toggle || !header || !nav) return;

  /* Compact mobile header: at phone/tablet widths the theme/language
   * pickers live at the bottom of the hamburger dropdown instead of in
   * the header row, so logo + avatar + Sign out + hamburger fit on one
   * row. On wider screens they return to their original spot. Both
   * pickers are injected before this runs (deferred scripts keep order:
   * i18n.js, then theme.js). */
  const pickers = header.querySelector(".header-pickers");
  const pickersHome = pickers ? pickers.parentNode : null;
  const pickersNext = pickers ? pickers.nextSibling : null;
  function placePickers() {
    if (!pickers || !pickersHome) return;
    if (window.innerWidth <= 900) {
      if (pickers.parentNode !== nav) nav.append(pickers);
    } else if (pickers.parentNode !== pickersHome) {
      pickersHome.insertBefore(pickers, pickersNext);
    }
  }
  placePickers();

  function setOpen(open) {
    header.classList.toggle("nav-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    toggle.setAttribute("aria-label", open ? "Close menu" : "Menu");
  }
  toggle.addEventListener("click", () => {
    setOpen(!header.classList.contains("nav-open"));
  });
  nav.addEventListener("click", (event) => {
    if (event.target.closest("a, button")) setOpen(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setOpen(false);
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth > 900) setOpen(false);
    placePickers();
  });
})();
