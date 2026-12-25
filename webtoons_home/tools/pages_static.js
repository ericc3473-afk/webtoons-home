/*
 * Static GitHub Pages demo runtime.
 *
 * Loaded only by the Pages build (see build_pages.py), never by server.py.
 * It lets the real homepage UI and locker modal run without a Python backend by
 * answering the small set of API calls the browser makes. Sessions, clicks and
 * completions live in this browser's localStorage only; nothing is sent to a
 * server and no real OGAds offers are involved.
 */
(function () {
  "use strict";

  var STORAGE_KEY = "wt_pages_locker_sessions_v1";
  var SESSION_TTL_MS = 120 * 60 * 1000;
  var OFFERS_REQUIRED = 1;
  var RECHECK_MS = 1000;
  var DEMO_OFFERS = [
    {
      id: "demo-1",
      name: "Puzzle Quest",
      description: "Install, open and finish the tutorial to unlock.",
      image_url: null,
    },
    {
      id: "demo-2",
      name: "Coin Rush",
      description: "Reach level 5 to unlock.",
      image_url: null,
    },
    {
      id: "demo-3",
      name: "Word Villas",
      description: "Play 2 quick games to unlock.",
      image_url: null,
    },
    {
      id: "demo-4",
      name: "Spin Master",
      description: "Open the app once to unlock.",
      image_url: null,
    },
  ];

  var realFetch = typeof window.fetch === "function" ? window.fetch.bind(window) : null;
  var memoryFallback = {};

  function now() {
    return Date.now();
  }

  function jsonResponse(payload, status) {
    return new Response(JSON.stringify(payload), {
      status: status || 200,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
      },
    });
  }

  function loadSessions() {
    try {
      var raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return {};
      var parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    } catch (error) {
      return memoryFallback;
    }
  }

  function saveSessions(sessions) {
    memoryFallback = sessions;
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(sessions));
    } catch (error) {
      // Storage can be unavailable (private mode / disabled cookies); the
      // in-memory copy still works for the current tab.
    }
  }

  function isExpired(session) {
    return !session || typeof session.createdAt !== "number" || now() - session.createdAt > SESSION_TTL_MS;
  }

  function pruneSessions(sessions) {
    Object.keys(sessions).forEach(function (sid) {
      if (isExpired(sessions[sid])) delete sessions[sid];
    });
    return sessions;
  }

  function completedCount(session) {
    return session && session.completed ? Object.keys(session.completed).length : 0;
  }

  function randomSid() {
    var bytes = new Uint8Array(16);
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
      window.crypto.getRandomValues(bytes);
    } else {
      for (var i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
    }
    var out = "";
    for (var j = 0; j < bytes.length; j += 1) {
      out += (bytes[j] + 256).toString(16).slice(-2);
    }
    return out;
  }

  function normalizeUsername(value) {
    if (typeof value !== "string") return null;
    var name = value.trim();
    if (!name || name.length > 64) return null;
    for (var i = 0; i < name.length; i += 1) {
      var code = name.charCodeAt(i);
      if (code < 32 || code === 127) return null;
    }
    return name;
  }

  function parseJsonBody(init) {
    if (!init || typeof init.body !== "string") return null;
    try {
      return JSON.parse(init.body);
    } catch (error) {
      return null;
    }
  }

  function handleSession(body) {
    var username = normalizeUsername(body && body.username);
    if (!username) {
      return jsonResponse({ ok: false, error: "Enter a valid username (1-64 characters)." }, 400);
    }
    var sessions = pruneSessions(loadSessions());
    var sid = randomSid();
    sessions[sid] = {
      username: username,
      offersRequired: OFFERS_REQUIRED,
      createdAt: now(),
      clicks: {},
      completed: {},
    };
    saveSessions(sessions);
    return jsonResponse({
      ok: true,
      session: sid,
      username: username,
      offers_required: OFFERS_REQUIRED,
      recheck_ms: RECHECK_MS,
      demo: true,
    });
  }

  function handleOffers(url) {
    var sid = url.searchParams.get("session") || "";
    var session = loadSessions()[sid];
    if (!session) return jsonResponse({ ok: false, error: "unknown session" }, 404);
    if (isExpired(session)) return jsonResponse({ ok: false, error: "expired" }, 410);
    return jsonResponse({
      ok: true,
      demo: true,
      offers: DEMO_OFFERS.map(function (offer) {
        return {
          id: offer.id,
          name: offer.name,
          description: offer.description,
          image_url: offer.image_url,
        };
      }),
    });
  }

  function handleStatus(url) {
    var sid = url.searchParams.get("session") || "";
    var session = loadSessions()[sid];
    if (!session) return jsonResponse({ ok: false, error: "unknown session" }, 404);
    var count = completedCount(session);
    if (isExpired(session)) {
      return jsonResponse({
        ok: true,
        status: "expired",
        complete: false,
        completed_count: count,
        offers_required: session.offersRequired,
        username: session.username,
      });
    }
    var complete = count >= session.offersRequired;
    return jsonResponse({
      ok: true,
      status: complete ? "completed" : "pending",
      complete: complete,
      completed_count: count,
      offers_required: session.offersRequired,
      username: session.username,
    });
  }

  function handleDemoComplete(body) {
    var sid = body && typeof body.session === "string" ? body.session : "";
    var offerId = body && typeof body.offer_id === "string" ? body.offer_id : "";
    var sessions = loadSessions();
    var session = sessions[sid];
    if (!session) return jsonResponse({ ok: false, error: "unknown session" }, 404);
    if (!session.clicks || !Object.prototype.hasOwnProperty.call(session.clicks, offerId)) {
      return jsonResponse({ ok: false, error: "no matching click" }, 404);
    }
    if (isExpired(session)) return jsonResponse({ ok: false, error: "session expired" }, 410);
    if (!session.completed) session.completed = {};
    if (!Object.prototype.hasOwnProperty.call(session.completed, offerId)) {
      session.completed[offerId] = now();
    }
    saveSessions(sessions);
    return jsonResponse({
      ok: true,
      complete: completedCount(session) >= session.offersRequired,
    });
  }

  function recordClick(sid, offerId) {
    if (!sid || !offerId) return;
    var sessions = loadSessions();
    var session = sessions[sid];
    if (!session) return;
    if (!session.clicks) session.clicks = {};
    if (!Object.prototype.hasOwnProperty.call(session.clicks, offerId)) {
      session.clicks[offerId] = now();
      saveSessions(sessions);
    }
  }

  function endsWithPath(path, route) {
    return path === route || path.slice(-route.length) === route;
  }

  if (realFetch) {
    window.fetch = function (input, init) {
      var rawUrl = typeof input === "string" ? input : input && typeof input.url === "string" ? input.url : "";
      var url;
      try {
        url = new URL(rawUrl, window.location.href);
      } catch (error) {
        return realFetch(input, init);
      }
      var method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
      var path = url.pathname;

      if (endsWithPath(path, "/api/home") && method === "GET") {
        return realFetch(new URL("home.json", document.baseURI).href, {
          headers: { Accept: "application/json" },
          cache: "no-store",
        });
      }
      if (endsWithPath(path, "/api/locker/session") && method === "POST") {
        return Promise.resolve(handleSession(parseJsonBody(init)));
      }
      if (endsWithPath(path, "/api/offers") && method === "GET") {
        return Promise.resolve(handleOffers(url));
      }
      if (endsWithPath(path, "/api/locker/status") && method === "GET") {
        return Promise.resolve(handleStatus(url));
      }
      if (endsWithPath(path, "/api/locker/demo-complete") && method === "POST") {
        return Promise.resolve(handleDemoComplete(parseJsonBody(init)));
      }
      return realFetch(input, init);
    };
  }

  function findStartLink(node) {
    while (node && node !== document) {
      if (node.nodeType === 1 && node.classList && node.classList.contains("wt-locker-start")) {
        return node;
      }
      node = node.parentNode;
    }
    return null;
  }

  document.addEventListener(
    "click",
    function (event) {
      var link = findStartLink(event.target);
      if (!link) return;
      var href = link.getAttribute("href") || "";
      if (href.indexOf("/api/locker/click") === -1) return;
      var url;
      try {
        url = new URL(href, window.location.href);
      } catch (error) {
        return;
      }
      var sid = url.searchParams.get("session") || "";
      var offerId = url.searchParams.get("offer_id") || "";
      if (!sid || !offerId) return;
      recordClick(sid, offerId);
      // Keep the locker tab alive while the offer is completed. On phones
      // locker.js leaves target unset (same-tab); navigating away would lose
      // the modal and its poll, so the static demo always opens a new tab.
      if (!link.getAttribute("target")) link.setAttribute("target", "_blank");
      link.setAttribute("rel", "noopener nofollow");
      var demoUrl = new URL("static/demo_offer.html", window.location.href);
      demoUrl.searchParams.set("session", sid);
      demoUrl.searchParams.set("offer_id", offerId);
      // Rewrite the href during capture so locker.js still runs its own click
      // handler and the browser keeps the target behavior it chose.
      link.setAttribute("href", demoUrl.href);
    },
    true
  );

  window.__WT_PAGES_STATIC_DEMO__ = true;
})();
