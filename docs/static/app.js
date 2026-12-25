(function () {
  "use strict";

  var HOME_FALLBACK = "https://www.webtoons.com/en/";
  var SEARCH_FALLBACK = "https://www.webtoons.com/en/search";

  function el(tag, className) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    return node;
  }

  function isExternalUrl(value) {
    if (typeof value !== "string") return false;
    var trimmed = value.trim();
    if (!/^https?:\/\//i.test(trimmed)) return false;
    try {
      var parsed = new URL(trimmed);
      return (parsed.protocol === "http:" || parsed.protocol === "https:") && Boolean(parsed.hostname);
    } catch (error) {
      return false;
    }
  }

  function setExternalHref(anchor, value) {
    if (!isExternalUrl(value)) return false;
    anchor.setAttribute("href", value.trim());
    return true;
  }

  function safeClassToken(value) {
    return typeof value === "string" && /^[a-z0-9_-]+$/i.test(value) ? value : "";
  }

  function applyArt(element, key, cssArt) {
    if (!element || typeof key !== "string") return;
    var art = cssArt && Object.prototype.hasOwnProperty.call(cssArt, key) ? cssArt[key] : null;
    var thumb = art && typeof art.thumb_url === "string" && (art.thumb_url.indexOf("/media?u=") === 0 || art.thumb_url.indexOf("static/media/") === 0) ? art.thumb_url : "";
    if (!thumb) {
      element.classList.remove("has-art");
      element.style.backgroundImage = "";
      element.style.backgroundSize = "";
      element.style.backgroundPosition = "";
      return;
    }
    element.classList.add("has-art");
    element.style.backgroundImage = 'url("' + thumb + '")';
    element.style.backgroundRepeat = "no-repeat";
    if (typeof art.background_size === "string" && art.background_size.trim()) {
      element.style.backgroundSize = art.background_size.trim();
    }
    if (typeof art.background_position === "string" && art.background_position.trim()) {
      element.style.backgroundPosition = art.background_position.trim();
    }
  }

  function applyArtToTree(root, cssArt) {
    if (!root) return;
    root.querySelectorAll("[data-art]").forEach(function (element) {
      applyArt(element, element.getAttribute("data-art"), cssArt);
    });
  }

  function fallbackInitial(title) {
    var trimmed = typeof title === "string" ? title.trim() : "";
    return trimmed ? trimmed.charAt(0).toUpperCase() : "?";
  }

  function renderThumbFallback(thumb, title) {
    var fallback = el("div", "thumb-fallback");
    fallback.textContent = fallbackInitial(title);
    fallback.setAttribute("aria-hidden", "true");
    thumb.dataset.imageFailed = "true";
    thumb.replaceChildren(fallback);
  }

  function renderRankBadge(rank) {
    var rankEl = el("span", "card-rank");
    rankEl.textContent = rank;
    rankEl.dataset.rank = String(rank);
    var numeric = Number(rank);
    if (isFinite(numeric) && numeric >= 1 && numeric <= 10 && Math.floor(numeric) === numeric) {
      rankEl.dataset.art = "rank_" + numeric;
    }
    rankEl.setAttribute("aria-label", "Rank " + rank);
    return rankEl;
  }

  function renderDelta(deltaText) {
    var delta = el("em", "card-delta");
    var lower = deltaText.toLowerCase();
    var down = lower.indexOf("down") === 0 || lower.charAt(0) === "-";
    var up = lower.indexOf("up") === 0 || lower.charAt(0) === "+";
    if (down) delta.classList.add("delta-down");
    var icon = el("span", "card-delta-icon");
    icon.setAttribute("aria-hidden", "true");
    if (down || up) icon.dataset.art = down ? "delta_down" : "delta_up";
    delta.append(icon);
    var matched = /^(up|down)\s+(\d+)$/i.exec(deltaText);
    if (matched) {
      var word = el("span", "delta-word");
      word.textContent = matched[1];
      delta.append(word);
      delta.append(document.createTextNode(" " + matched[2]));
    } else {
      delta.append(document.createTextNode(deltaText));
    }
    return delta;
  }

  function renderCard(card, variant) {
    if (!card || !isExternalUrl(card.url)) return null;
    var title = typeof card.title === "string" ? card.title : "";
    var isRanked = variant === "ranked" && card.rank !== null && card.rank !== undefined;
    var link = el("a", "card-link");
    if (!setExternalHref(link, card.url)) return null;
    if (isRanked) link.classList.add("card-link-ranked");

    var thumb = el("div", "card-thumb");
    var badgeText = typeof card.badge === "string" ? card.badge.trim() : "";
    if (badgeText) {
      var badge = el("span", "card-badge");
      badge.textContent = badgeText;
      thumb.append(badge);
    }
    if (!isRanked && card.rank !== null && card.rank !== undefined) {
      var overlayRank = el("span", "card-rank card-rank-overlay");
      overlayRank.textContent = String(card.rank);
      thumb.append(overlayRank);
    }

    var thumbUrl = typeof card.thumb_url === "string" && (card.thumb_url.indexOf("/media?u=") === 0 || card.thumb_url.indexOf("static/media/") === 0) ? card.thumb_url : "";
    if (thumbUrl) {
      var img = document.createElement("img");
      img.className = "card-img";
      img.loading = "lazy";
      img.decoding = "async";
      img.alt = title;
      img.addEventListener(
        "error",
        function () {
          renderThumbFallback(thumb, title);
        },
        { once: true }
      );
      img.src = thumbUrl;
      thumb.append(img);
    } else {
      renderThumbFallback(thumb, title);
    }
    link.append(thumb);

    var deltaText = typeof card.delta_text === "string" ? card.delta_text.trim() : "";
    if (isRanked) {
      var ranking = el("div", "ranking-text");
      ranking.append(renderRankBadge(card.rank));
      if (deltaText) ranking.append(renderDelta(deltaText));
      link.append(ranking);
    }

    var info = el("div", "card-info");
    var titleEl = el("h3", "card-title");
    titleEl.textContent = title;
    info.append(titleEl);

    var genreText = typeof card.genre === "string" ? card.genre.trim() : "";
    if (genreText) {
      var genre = el("p", "card-genre");
      genre.textContent = genreText;
      info.append(genre);
    }

    var metaText = typeof card.meta_text === "string" ? card.meta_text.trim() : "";
    if (!isRanked && (deltaText || metaText)) {
      var meta = el("p", "card-meta");
      if (deltaText) {
        var delta = el("span", "card-delta");
        delta.textContent = deltaText;
        var lower = deltaText.toLowerCase();
        if (lower.indexOf("down") === 0 || lower.charAt(0) === "-") delta.classList.add("delta-down");
        meta.append(delta);
      }
      if (metaText) {
        var views = el("span", "card-views");
        views.textContent = metaText;
        meta.append(views);
      }
      info.append(meta);
    }

    link.append(info);
    return link;
  }

  function renderCardGrid(items, variant) {
    var grid = el("div", "card-grid");
    (Array.isArray(items) ? items : []).forEach(function (card) {
      var node = renderCard(card, variant);
      if (node) grid.append(node);
    });
    return grid;
  }

  function makePagingButton(direction) {
    var button = el("button", "paging-arrow " + direction);
    button.type = "button";
    button.setAttribute("aria-label", direction === "prev" ? "Previous page" : "Next page");
    var icon = el("span", "paging-icon");
    icon.setAttribute("aria-hidden", "true");
    icon.dataset.art = "paging_arrow";
    button.append(icon);
    return button;
  }

  function initRankedCarousel(carousel) {
    if (!carousel) return;
    var track = carousel.querySelector(".ranked-track");
    var pages = track ? track.querySelectorAll(".ranked-page") : [];
    var prev = carousel.querySelector(".paging-arrow.prev");
    var next = carousel.querySelector(".paging-arrow.next");
    if (!track || !pages.length) return;
    var index = 0;
    var update = function () {
      track.style.transform = "translateX(" + (-100 * index) + "%)";
      if (prev) prev.hidden = index <= 0;
      if (next) next.hidden = index >= pages.length - 1;
      carousel.dataset.page = String(index);
    };
    if (prev) {
      prev.addEventListener("click", function () {
        if (index > 0) {
          index -= 1;
          update();
        }
      });
    }
    if (next) {
      next.addEventListener("click", function () {
        if (index < pages.length - 1) {
          index += 1;
          update();
        }
      });
    }
    update();
  }

  function renderRankedCarousel(items) {
    var carousel = el("div", "ranked-carousel");
    var viewport = el("div", "ranked-viewport");
    var track = el("div", "ranked-track");
    var list = Array.isArray(items) ? items : [];
    var count = 0;
    for (var start = 0; start < list.length; start += 5) {
      var page = el("div", "ranked-page");
      list.slice(start, start + 5).forEach(function (card) {
        var node = renderCard(card, "ranked");
        if (node) {
          page.append(node);
          count += 1;
        }
      });
      if (page.childNodes.length) track.append(page);
    }
    if (!count) return null;
    viewport.append(track);
    carousel.append(viewport, makePagingButton("prev"), makePagingButton("next"));
    initRankedCarousel(carousel);
    return carousel;
  }

  function activateTab(section, button) {
    var targetId = button.getAttribute("aria-controls");
    if (!targetId) return;
    section.querySelectorAll(".tab-strip button.tab-button").forEach(function (other) {
      var selected = other === button;
      other.setAttribute("aria-selected", selected ? "true" : "false");
      other.classList.toggle("is-active", selected);
    });
    section.querySelectorAll(".tab-panel").forEach(function (panel) {
      panel.hidden = panel.id !== targetId;
    });
  }

  function initTabs(root) {
    if (!root) return;
    root.querySelectorAll(".tab-strip").forEach(function (strip) {
      var section = strip.closest("section") || root;
      var buttons = Array.prototype.slice.call(strip.querySelectorAll("button.tab-button"));
      buttons.forEach(function (button, index) {
        button.addEventListener("click", function () {
          activateTab(section, button);
        });
        button.addEventListener("keydown", function (event) {
          if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
          event.preventDefault();
          var offset = event.key === "ArrowRight" ? 1 : -1;
          var next = buttons[(index + offset + buttons.length) % buttons.length];
          next.focus();
          activateTab(section, next);
        });
      });
    });
  }

  function initCarousels(root) {
    if (!root) return;
    root.querySelectorAll(".carousel").forEach(function (carousel) {
      var track = carousel.querySelector(".carousel-track");
      if (!track) return;
      var prev = carousel.querySelector(".carousel-arrow.prev");
      var next = carousel.querySelector(".carousel-arrow.next");
      var step = function () {
        return Math.max(240, Math.round(track.clientWidth * 0.8));
      };
      var update = function () {
        var max = Math.max(0, track.scrollWidth - track.clientWidth);
        if (prev) prev.disabled = track.scrollLeft <= 1;
        if (next) next.disabled = track.scrollLeft >= max - 1;
      };
      if (prev) {
        prev.addEventListener("click", function () {
          track.scrollBy({ left: -step(), behavior: "smooth" });
        });
      }
      if (next) {
        next.addEventListener("click", function () {
          track.scrollBy({ left: step(), behavior: "smooth" });
        });
      }
      track.addEventListener("scroll", update, { passive: true });
      window.addEventListener("resize", update);
      update();
    });
  }

  function renderTabsSection(section, sec) {
    var tabs = Array.isArray(section.tabs) ? section.tabs : [];
    var variant = section.kind === "ranked_tabs" ? "ranked" : "list";
    var strip = el("div", "tab-strip");
    var panels = [];
    var activeId = null;

    var activeWanted = typeof section.active_tab === "string" ? section.active_tab : "";
    if (activeWanted && tabs.some(function (tab) { return tab && tab.id === activeWanted && Array.isArray(tab.items) && tab.items.length; })) {
      activeId = activeWanted;
    }

    tabs.forEach(function (tab, index) {
      if (!tab) return;
      var label = typeof tab.label === "string" && tab.label.trim() ? tab.label.trim() : "Tab " + (index + 1);
      var items = Array.isArray(tab.items) ? tab.items : [];
      if (!items.length && isExternalUrl(tab.external_url)) {
        var external = el("a", "tab-button tab-external");
        setExternalHref(external, tab.external_url);
        external.textContent = label;
        strip.append(external);
        return;
      }

      if (!activeId) activeId = tab.id;
      var panelId = "panel-" + safeClassToken(section.id) + "-" + index;
      var button = el("button", "tab-button");
      button.type = "button";
      button.setAttribute("role", "tab");
      button.setAttribute("aria-controls", panelId);
      button.setAttribute("aria-selected", "false");
      button.dataset.tabId = String(tab.id || index);
      button.textContent = label;
      strip.append(button);

      var panel = el("div", "tab-panel");
      panel.id = panelId;
      panel.setAttribute("role", "tabpanel");
      panel.dataset.tabId = String(tab.id || index);
      if (variant === "ranked") {
        var ranked = renderRankedCarousel(items);
        if (ranked) panel.append(ranked);
      } else {
        panel.append(renderCardGrid(items, variant));
      }
      panels.push({ panel: panel, tabId: tab.id });
    });

    sec.append(strip);
    panels.forEach(function (entry) {
      var isActive = entry.tabId === activeId;
      entry.panel.hidden = !isActive;
      sec.append(entry.panel);
    });
    sec.querySelectorAll("button.tab-button").forEach(function (button) {
      var panel = sec.querySelector("#" + button.getAttribute("aria-controls"));
      var isActive = Boolean(panel && !panel.hidden);
      button.setAttribute("aria-selected", isActive ? "true" : "false");
      button.classList.toggle("is-active", isActive);
    });
    initTabs(sec);
  }

  function renderBannerSection(section, sec) {
    if (!isExternalUrl(section.url)) return;
    var link = el("a", "banner-link");
    if (!setExternalHref(link, section.url)) return;
    var art = el("div", "banner-art");
    var key = safeClassToken(section.art || "disney_banner");
    if (key) art.dataset.art = key;
    var overlay = el("div", "banner-overlay");
    var copy = el("p", "banner-copy");
    copy.textContent = typeof section.copy === "string" && section.copy.trim() ? section.copy.trim() : "Discover new worlds on WEBTOON";
    overlay.append(copy);
    var brandText = typeof section.brand === "string" ? section.brand.trim() : "";
    if (brandText) {
      var brand = el("span", "banner-brand");
      brand.textContent = brandText;
      overlay.append(brand);
    }
    var cta = el("span", "banner-cta");
    cta.textContent = "Read now \u2192";
    overlay.append(cta);
    art.append(overlay);
    link.append(art);
    sec.append(link);
  }

  function renderCarouselSection(section, sec) {
    var carousel = el("div", "carousel");
    var prev = el("button", "carousel-arrow prev");
    prev.type = "button";
    prev.setAttribute("aria-label", "Scroll left");
    prev.textContent = "\u2039";
    var next = el("button", "carousel-arrow next");
    next.type = "button";
    next.setAttribute("aria-label", "Scroll right");
    next.textContent = "\u203a";

    var track = el("div", "carousel-track");
    track.tabIndex = 0;
    var items = Array.isArray(section.items) ? section.items : [];
    items.forEach(function (card) {
      var node = renderCard(card);
      if (node) track.append(node);
    });
    carousel.append(prev, track, next);
    sec.append(carousel);
    initCarousels(sec);
  }

  function renderSection(section, cssArt) {
    if (!section) return null;
    var kind = safeClassToken(section.kind) || "section";
    var sectionId = safeClassToken(section.id) || kind;
    var sec = el("section", "section section-" + kind);
    sec.dataset.sectionId = sectionId;

    var head = el("div", "section-head");
    var title = el("h2", "section-title");
    title.textContent = typeof section.title === "string" && section.title.trim() ? section.title.trim() : "WEBTOON";
    head.append(title);
    if (isExternalUrl(section.view_all_url)) {
      var viewAll = el("a", "view-all");
      setExternalHref(viewAll, section.view_all_url);
      viewAll.append(document.createTextNode("View all"));
      if (kind === "ranked_tabs") {
        var viewAllIcon = el("span", "view-all-icon");
        viewAllIcon.setAttribute("aria-hidden", "true");
        viewAllIcon.dataset.art = "view_all_arrow";
        viewAllIcon.textContent = "\u203A";
        viewAll.append(viewAllIcon);
      }
      head.append(viewAll);
    }
    sec.append(head);

    if (kind === "banner") {
      renderBannerSection(section, sec);
    } else if (kind === "ranked_tabs" || kind === "tabs") {
      renderTabsSection(section, sec);
    } else if (kind === "carousel") {
      renderCarouselSection(section, sec);
    }

    if (cssArt) applyArtToTree(sec, cssArt);
    return sec;
  }

  function renderHeader(header) {
    var siteHeader = document.getElementById("site-header");
    if (!siteHeader || !header) return;

    var logoLink = siteHeader.querySelector(".logo-link");
    if (logoLink) {
      if (!setExternalHref(logoLink, header.logo && header.logo.url)) logoLink.setAttribute("href", HOME_FALLBACK);
      var logoText = siteHeader.querySelector(".logo-link .art-fallback");
      if (logoText && header.logo && typeof header.logo.text === "string" && header.logo.text.trim()) {
        logoText.textContent = header.logo.text.trim();
      }
      if (header.logo && typeof header.logo.text === "string" && header.logo.text.trim()) {
        logoLink.setAttribute("aria-label", header.logo.text.trim() + " home");
      }
    }

    [["nav_left", ".gnb-left"], ["nav_right", ".gnb-right"]].forEach(function (pair) {
      var container = siteHeader.querySelector(pair[1]);
      if (!container) return;
      container.replaceChildren();
      var links = Array.isArray(header[pair[0]]) ? header[pair[0]] : [];
      links.forEach(function (item) {
        if (!item || typeof item.text !== "string" || !item.text.trim() || !isExternalUrl(item.url)) return;
        var anchor = el("a");
        setExternalHref(anchor, item.url);
        anchor.textContent = item.text.trim();
        container.append(anchor);
      });
    });

    var login = siteHeader.querySelector(".login-link");
    if (login) {
      var loginUrl = header.login && isExternalUrl(header.login.url) ? header.login.url : "https://www.webtoons.com/en/login";
      setExternalHref(login, loginUrl);
      if (header.login && typeof header.login.text === "string" && header.login.text.trim()) {
        login.textContent = header.login.text.trim();
      }
    }

    var form = siteHeader.querySelector("form.search-form");
    if (form) {
      var action = header.search && isExternalUrl(header.search.action_url) ? header.search.action_url : SEARCH_FALLBACK;
      form.setAttribute("method", "get");
      form.setAttribute("action", action);
      var input = form.querySelector('input[name="keyword"]');
      if (input && header.search && typeof header.search.placeholder === "string" && header.search.placeholder.trim()) {
        input.setAttribute("placeholder", header.search.placeholder.trim());
      }
    }
  }

  function renderFooter(footer) {
    var root = document.getElementById("footer-root");
    if (!root) return;
    root.replaceChildren();
    if (!footer) return;

    var goTop = el("a", "go-top");
    var topUrl = isExternalUrl(footer.top_url) ? footer.top_url : HOME_FALLBACK;
    setExternalHref(goTop, topUrl);
    goTop.textContent = "Go Top";
    var topbar = el("div", "foot-topbar");
    topbar.append(goTop);
    root.append(topbar);

    var app = footer.app && typeof footer.app === "object" ? footer.app : {};
    var appBar = el("div", "foot-app");
    var appInner = el("div", "foot-app-inner");
    var promo = el("p", "foot-promo");
    promo.textContent = typeof app.promo === "string" && app.promo.trim() ? app.promo.trim() : "Download WEBTOON now!";
    var badges = el("div", "foot-badges");
    (Array.isArray(app.badges) ? app.badges : []).forEach(function (badge) {
      if (!badge || !isExternalUrl(badge.url)) return;
      var link = el("a", "foot-badge");
      if (!setExternalHref(link, badge.url)) return;
      var art = el("span", "badge-art");
      var key = safeClassToken(badge.art);
      if (key) art.dataset.art = key;
      var text = el("span", "badge-text");
      text.textContent = typeof badge.text === "string" && badge.text.trim() ? badge.text.trim() : "Download the app";
      art.append(text);
      link.append(art);
      badges.append(link);
    });
    appInner.append(promo, badges);
    appBar.append(appInner);
    root.append(appBar);

    var main = el("div", "foot-main");
    var brand = el("div", "foot-brand");
    var footLogo = el("span", "foot-logo");
    footLogo.dataset.art = "footer_logo";
    var footLogoFallback = el("span", "art-fallback");
    footLogoFallback.textContent = "WEBTOON";
    footLogo.append(footLogoFallback);
    brand.append(footLogo);

    var social = el("div", "foot-social");
    (Array.isArray(footer.social) ? footer.social : []).forEach(function (item) {
      if (!item || !isExternalUrl(item.url)) return;
      var link = el("a", "social-link");
      if (!setExternalHref(link, item.url)) return;
      var label = typeof item.label === "string" ? item.label.trim() : "social";
      link.setAttribute("aria-label", label);
      var artKey = safeClassToken(item.art || label);
      var art = el("span", "social-art");
      if (artKey) art.dataset.art = artKey;
      art.textContent = label ? label.charAt(0).toUpperCase() : "?";
      link.append(art);
      social.append(link);
    });
    brand.append(social);
    main.append(brand);

    var linkList = el("div", "foot-links");
    (Array.isArray(footer.links) ? footer.links : []).forEach(function (item) {
      if (!item || typeof item.text !== "string" || !item.text.trim() || !isExternalUrl(item.url)) return;
      var anchor = el("a");
      if (!setExternalHref(anchor, item.url)) return;
      anchor.textContent = item.text.trim();
      linkList.append(anchor);
    });
    main.append(linkList);
    root.append(main);

    var copyright = el("p", "foot-copyright");
    copyright.textContent = typeof footer.copyright === "string" && footer.copyright.trim() ? footer.copyright.trim() : "\u24d2 NAVER WEBTOON Ltd.";
    root.append(copyright);
  }

  function initRedeemBox() {
    var form = document.getElementById("redeem-form");
    if (!form) return;
    var input = form.querySelector('input[name="username"]');
    var button = form.querySelector(".redeem-button");
    var status = form.querySelector(".redeem-status");
    if (!input || !button || !status) return;

    var setStatus = function (text, kind) {
      status.textContent = text;
      status.classList.remove("is-error", "is-success");
      if (kind) status.classList.add(kind);
    };

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      var username = input.value.trim();
      if (!username) {
        setStatus("Enter your WEBTOON username first.", "is-error");
        input.focus();
        return;
      }
      var label = button.textContent;
      button.disabled = true;
      button.textContent = "REDEEMING\u2026";
      setStatus("", null);
      try {
        var response = await fetch("/api/locker/session", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ username: username }),
        });
        var payload = null;
        try {
          payload = await response.json();
        } catch (parseError) {
          payload = null;
        }
        if (
          response.ok &&
          payload &&
          payload.ok === true &&
          typeof payload.session === "string" &&
          window.WTLocker &&
          typeof window.WTLocker.open === "function"
        ) {
          input.value = "";
          setStatus("", null);
          window.WTLocker.open({
            session: payload.session,
            username: typeof payload.username === "string" ? payload.username : username,
            offersRequired: typeof payload.offers_required === "number" ? payload.offers_required : 1,
            recheckMs: typeof payload.recheck_ms === "number" ? payload.recheck_ms : 4000,
            demo: payload.demo === true,
            onUnlock: function (unlockedName) {
              setStatus("Coins unlocked for " + unlockedName + "! Premium is now active.", "is-success");
            },
          });
        } else {
          var reason = payload && typeof payload.error === "string" && payload.error
            ? payload.error
            : "Couldn't redeem right now. Try again.";
          setStatus(reason, "is-error");
        }
      } catch (networkError) {
        setStatus("Couldn't reach the server. Try again.", "is-error");
      } finally {
        button.disabled = false;
        button.textContent = label;
      }
    });
  }

  function showLoadError(root) {
    root.replaceChildren();
    root.setAttribute("aria-busy", "false");
    var box = el("div", "load-error");
    box.setAttribute("role", "alert");
    var text = el("p", "load-error-text");
    text.textContent = "We couldn't load Webtoons right now. Please refresh the page to try again.";
    box.append(text);
    root.append(box);
  }

  async function boot() {
    initRedeemBox();
    var root = document.getElementById("sections-root");
    if (!root) return;
    try {
      var response = await fetch("/api/home", {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      if (!response.ok) throw new Error("HTTP " + response.status);
      var payload = await response.json();
      if (!payload || !Array.isArray(payload.sections)) throw new Error("Invalid homepage payload");

      var cssArt = payload.css_art && typeof payload.css_art === "object" ? payload.css_art : {};
      renderHeader(payload.header || {});
      renderFooter(payload.footer || {});

      root.replaceChildren();
      root.setAttribute("aria-busy", "false");
      if (payload.stale === true) {
        var note = el("p", "stale-note");
        note.setAttribute("role", "status");
        note.textContent = "Showing cached Webtoons data";
        root.append(note);
      }

      var fragment = document.createDocumentFragment();
      payload.sections.forEach(function (section) {
        var node = renderSection(section, cssArt);
        if (node) fragment.append(node);
      });
      root.append(fragment);
      applyArtToTree(document, cssArt);
    } catch (error) {
      showLoadError(root);
    }
  }

  window.applyArt = applyArt;
  window.renderCard = renderCard;
  window.renderSection = renderSection;
  window.renderHeader = renderHeader;
  window.initRedeemBox = initRedeemBox;
  window.initTabs = initTabs;
  window.initCarousels = initCarousels;
  window.boot = boot;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
