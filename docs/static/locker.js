(function () {
  "use strict";

  var overlay = null;
  var pollTimer = null;
  var autoCloseTimer = null;
  var keyHandler = null;
  var state = null;

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (typeof text === "string") node.textContent = text;
    return node;
  }

  function isAllowedImageUrl(value) {
    if (typeof value !== "string" || !value) return false;
    try {
      var parsed = new URL(value, window.location.href);
      return parsed.protocol === "http:" || parsed.protocol === "https:";
    } catch (error) {
      return false;
    }
  }

  function initial(value) {
    var trimmed = typeof value === "string" ? value.trim() : "";
    return trimmed ? trimmed.charAt(0).toUpperCase() : "?";
  }

  function stopPolling() {
    if (pollTimer !== null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function stopTimers() {
    stopPolling();
    if (autoCloseTimer !== null) {
      window.clearTimeout(autoCloseTimer);
      autoCloseTimer = null;
    }
  }

  function close() {
    stopTimers();
    if (keyHandler) {
      document.removeEventListener("keydown", keyHandler);
      keyHandler = null;
    }
    if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
    overlay = null;
    state = null;
  }

  function updateProgress(current) {
    if (!current.progressEl) return;
    var done = Math.max(0, Math.min(current.completedCount, current.offersRequired));
    current.progressEl.textContent = done + "/" + current.offersRequired + " offers completed";
  }

  function buildModal() {
    var current = state;
    overlay = el("div", "wt-locker-overlay");
    overlay.id = "wt-locker";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-labelledby", "wt-locker-title");

    var card = el("div", "wt-locker-card");

    var header = el("div", "wt-locker-header");
    var title = el("h2", "wt-locker-title", "Unlock 1,000 Coins");
    title.id = "wt-locker-title";
    var closeBtn = el("button", "wt-locker-close", "\u00d7");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Close");
    closeBtn.addEventListener("click", close);
    header.append(title, closeBtn);
    if (current.demo) {
      header.append(el("span", "wt-locker-demo-badge", "DEMO"));
    }

    var sub = el(
      "p",
      "wt-locker-sub",
      "Complete an offer below to redeem WEBTOON Premium for " + current.username + "."
    );

    var progress = el("div", "wt-locker-progress", "0/" + current.offersRequired + " offers completed");
    progress.setAttribute("role", "status");
    progress.setAttribute("aria-live", "polite");
    current.progressEl = progress;

    var body = el("div", "wt-locker-body");
    current.bodyEl = body;

    var footer = el("div", "wt-locker-footer");
    var spinner = el("span", "wt-locker-spinner");
    spinner.setAttribute("aria-hidden", "true");
    footer.append(spinner, document.createTextNode("Checking completion\u2026"));
    current.footerEl = footer;

    card.append(header, sub, progress, body, footer);
    overlay.append(card);
    overlay.addEventListener("click", function (event) {
      if (event.target === overlay) close();
    });

    keyHandler = function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    };
    document.addEventListener("keydown", keyHandler);

    document.body.append(overlay);
    closeBtn.focus();
  }

  function showLoading(current) {
    current.bodyEl.replaceChildren(el("p", "wt-locker-loading", "Loading offers\u2026"));
  }

  function showOffersError(current) {
    stopPolling();
    current.bodyEl.replaceChildren();
    var box = el("div", "wt-locker-error");
    box.setAttribute("role", "alert");
    var text = el("p", "wt-locker-error-text", "We couldn't load the offers right now.");
    var retry = el("button", "wt-locker-retry", "Try again");
    retry.type = "button";
    retry.addEventListener("click", function () {
      if (state === current) loadOffers(current);
    });
    box.append(text, retry);
    current.bodyEl.append(box);
  }

  function buildThumb(offer) {
    var thumb = el("div", "wt-locker-thumb");
    var fallbackText = initial(offer.name);
    if (isAllowedImageUrl(offer.image_url)) {
      var img = el("img", "wt-locker-thumb-img");
      img.alt = "";
      img.loading = "lazy";
      img.referrerPolicy = "no-referrer";
      img.addEventListener("error", function () {
        var fallback = el("div", "wt-locker-thumb-fallback", fallbackText);
        fallback.setAttribute("aria-hidden", "true");
        thumb.replaceChildren(fallback);
      });
      img.src = offer.image_url;
      thumb.append(img);
    } else {
      var fallback = el("div", "wt-locker-thumb-fallback", fallbackText);
      fallback.setAttribute("aria-hidden", "true");
      thumb.append(fallback);
    }
    return thumb;
  }

  function renderOffers(current, offers) {
    current.bodyEl.replaceChildren();
    var list = el("div", "wt-locker-offers");
    offers.forEach(function (offer) {
      if (!offer || typeof offer !== "object") return;
      var id = typeof offer.id === "string" || typeof offer.id === "number" ? String(offer.id) : "";
      if (!id) return;

      var row = el("div", "wt-locker-offer");
      row.dataset.offerId = id;

      var info = el("div", "wt-locker-offer-info");
      var name = el("div", "wt-locker-offer-name", typeof offer.name === "string" ? offer.name : "");
      var desc = el("div", "wt-locker-offer-desc", typeof offer.description === "string" ? offer.description : "");
      info.append(name, desc);

      var start = el("a", "wt-locker-start", "START");
      start.setAttribute(
        "href",
        "/api/locker/click?session=" + encodeURIComponent(current.session) + "&offer_id=" + encodeURIComponent(id)
      );
      start.setAttribute("rel", "noopener nofollow");
      var narrow = window.matchMedia("(max-width: 720px)").matches;
      if (!narrow) start.setAttribute("target", "_blank");
      start.addEventListener("click", function () {
        row.classList.add("in-progress");
        pollStatus(current);
      });

      row.append(buildThumb(offer), info, start);
      list.append(row);
    });
    current.bodyEl.append(list);
  }

  async function loadOffers(current) {
    showLoading(current);
    try {
      var response = await fetch("/api/offers?session=" + encodeURIComponent(current.session), {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      var payload = null;
      try {
        payload = await response.json();
      } catch (parseError) {
        payload = null;
      }
      if (state !== current) return;
      if (!response.ok || !payload || payload.ok !== true || !Array.isArray(payload.offers)) {
        showOffersError(current);
        return;
      }
      renderOffers(current, payload.offers);
      startPolling(current);
    } catch (networkError) {
      if (state !== current) return;
      showOffersError(current);
    }
  }

  function startPolling(current) {
    stopPolling();
    pollTimer = window.setInterval(function () {
      pollStatus(current);
    }, current.recheckMs);
  }

  function showExpired(current) {
    stopPolling();
    current.bodyEl.replaceChildren();
    var box = el("div", "wt-locker-expired");
    box.setAttribute("role", "alert");
    box.append(
      el("p", "wt-locker-expired-text", "This unlock session has expired. Close this window and redeem again."),
      (function () {
        var btn = el("button", "wt-locker-done", "Close");
        btn.type = "button";
        btn.addEventListener("click", close);
        return btn;
      })()
    );
    current.bodyEl.append(box);
  }

  function showSuccess(current) {
    current.unlocked = true;
    stopPolling();
    if (autoCloseTimer !== null) window.clearTimeout(autoCloseTimer);
    var panel = el("div", "wt-locker-success");
    panel.setAttribute("role", "status");
    var badge = el("div", "wt-locker-success-badge", "W");
    badge.setAttribute("aria-hidden", "true");
    var heading = el("h3", "wt-locker-success-title", "1,000 Coins Unlocked!");
    var sub = el("p", "wt-locker-success-sub", "Premium redeemed for " + current.username + ".");
    var done = el("button", "wt-locker-done", "Done");
    done.type = "button";
    done.addEventListener("click", close);
    panel.append(badge, heading, sub, done);
    current.bodyEl.replaceChildren(panel);
    if (current.footerEl) current.footerEl.hidden = true;
    if (typeof current.onUnlock === "function") {
      try {
        current.onUnlock(current.username);
      } catch (callbackError) {
        // The unlock itself already succeeded; a status-line callback must not undo it.
      }
    }
    autoCloseTimer = window.setTimeout(function () {
      if (state === current) close();
    }, 6000);
  }

  async function pollStatus(current) {
    if (state !== current || current.unlocked || current.pollInFlight) return;
    current.pollInFlight = true;
    try {
      var response = await fetch("/api/locker/status?session=" + encodeURIComponent(current.session), {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      var payload = null;
      try {
        payload = await response.json();
      } catch (parseError) {
        payload = null;
      }
      if (state !== current || current.unlocked) return;
      if (response.status === 404 || (payload && payload.status === "expired")) {
        showExpired(current);
        return;
      }
      if (!response.ok || !payload || payload.ok !== true) return;
      current.completedCount = typeof payload.completed_count === "number" ? payload.completed_count : 0;
      updateProgress(current);
      if (payload.complete === true) showSuccess(current);
    } catch (networkError) {
      // Transient failure: the next interval tick retries.
    } finally {
      current.pollInFlight = false;
    }
  }

  function open(opts) {
    close();
    var options = opts && typeof opts === "object" ? opts : {};
    var session = typeof options.session === "string" && options.session ? options.session : "";
    if (!session) return;
    var offersRequired =
      typeof options.offersRequired === "number" && options.offersRequired > 0
        ? Math.floor(options.offersRequired)
        : 1;
    var recheckMs =
      typeof options.recheckMs === "number" && options.recheckMs > 0 ? Math.max(250, options.recheckMs) : 4000;
    state = {
      session: session,
      username: typeof options.username === "string" ? options.username : "",
      offersRequired: offersRequired,
      recheckMs: recheckMs,
      demo: options.demo === true,
      onUnlock: typeof options.onUnlock === "function" ? options.onUnlock : null,
      unlocked: false,
      completedCount: 0,
      pollInFlight: false,
      progressEl: null,
      bodyEl: null,
      footerEl: null,
    };
    buildModal();
    loadOffers(state);
  }

  window.WTLocker = { open: open, close: close };
})();
