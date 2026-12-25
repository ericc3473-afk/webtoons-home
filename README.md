# Webtoons homepage look-alike + OGAds content locker

A small Python web app that renders a desktop look-alike of the live
`https://www.webtoons.com/en/` homepage, with a 1,000-coin WEBTOON Premium
redeem box that opens a Webtoons-styled OGAds content locker. It is
demo-first: with no OGAds API key the whole funnel runs offline on fixture
offers, and adding a key switches it to live offers with zero code changes.

- **Live demo (GitHub Pages, demo mode only):**
  <https://ericc3473-afk.github.io/webtoons-home/>
- **Source:** <https://github.com/ericc3473-afk/webtoons-home>

> **GitHub Pages note.** Pages can only host static files, so the Pages link is
> a static demo: the homepage snapshot and locker modal run entirely in the
> browser (fixture offers, sessions/completions in `localStorage`; nothing is
> sent to a server). The full Python backend in this repo handles real OGAds
> offers and postbacks and must be deployed to a host that can run Python (see
> [Live-mode checklist](#live-mode-checklist)).

## Quick start

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium   # browser tests only

# Demo mode: fixture homepage + demo locker, no Tor, no API key, fully offline.
python webtoons_home/server.py --port 8080 --fixture webtoons_home/tests/fixtures/home.html
# open http://127.0.0.1:8080/, enter a username, press REDEEM
```

### Options

```text
--host 127.0.0.1      bind address
--port 8080           listen port
--ttl 120             seconds a successfully fetched homepage cache stays fresh
--tor 2               number of TorFleet instances (default 2)
--no-tor              skip Tor and use direct requests
--fixture PATH        serve a saved home.html (+ optional sibling home.css) with no Tor
--cache-dir PATH      cache directory (default: webtoons_home/cache)
--locker-config PATH  content locker config (default: webtoons_home/locker_config.json)
```

Other modes:

```bash
# Live fetch directly with no Tor (works where www.webtoons.com is reachable directly).
python webtoons_home/server.py --port 8080 --no-tor

# Live fetch through Tor (the operator's original setup): lazily imports
# tor_pool.TorFleet and expects the Tor Expert Bundle in ./tor_runtime.
# Those two pieces are not bundled in this repo; use --no-tor or --fixture
# in a fresh clone, or provide them alongside server.py.
python webtoons_home/server.py --port 8080 --tor 2
```

Stopping the server (Ctrl+C, `SIGINT`/`SIGTERM`, or closing the process) shuts
down the HTTP server and, in Tor mode, stops every Tor process and removes the
run's Tor runtime directory.

## What is rendered

Data comes from the server-rendered homepage DOM plus the JSON-compatible
`window.__homeState__` embedded state, parsed with BeautifulSoup and
string-aware bracket scanners (never evaluated). All HTML, CSS and JS in
`webtoons_home/static/` are hand-written for this app; original site scripts and
CSS bundles are never loaded or executed, and original CSS is only parsed as
data for known decorative background images. Every real logo, navigation item,
tab fallback link, card, banner, store badge, social icon and footer link points
at the original external `http(s)` URL.

Sections in order:

1. **Trending & Popular Series** — two ranked tabs (pill buttons) with 10
   poster cards each, laid out like the original 1200px-wide section: five
   232×301 posters per page (ranks 1–5, then 6–10 via the round paging arrows
   straddling the section edge), sprite rank numerals and trend arrows over
   the poster's bottom-left corner, 18px titles and gray 13px genres below.
   At narrower widths the pages collapse into a responsive poster grid.
2. **Now on WEBTOON** — banner linking to the Disney hub, using the live CSS
   background art when available.
3. **Popular Series by Category** — 8 genre tabs with 18 cards each from the
   embedded state.
4. **Newly Released Originals** — 20-card horizontal carousel.
5. **Daily** — Mon–Sun + Completed tabs, 12 cards each; the active tab is
   derived from the live `todayIndex`.
6. **Canvas** — 12-card horizontal carousel in a dark band.

CSS-defined art (header/footer logo, search icon, store badges, social icons,
banner, rank numerals 1–10, trend arrows, ranked-section "View all" chevron
and paging arrow) is resolved from the live homepage CSS bundles via known
selectors and also served through `/media?u=...`. Missing or malformed
state/CSS degrades gracefully: unavailable tabs become external links to the
original category, weekday or Completed page, and missing decorative art falls
back to visible text/glyphs while the layout stays intact. Failed card images
show a gradient tile with the title's initial.

Tabs and carousel arrows are local-only interactions (buttons); every actual
destination is an `<a href="https://...">` (or the search form) that navigates
in the same tab to the original site.

## Redeem box (content-locker slot)

`webtoons_home/static/index.html` places the box immediately after
`</header>`:

```html
<header id="site-header" class="site-header">...</header>
<div id="content-locker-slot" class="content-locker-slot" data-slot="content-locker">
  <form id="redeem-form" class="redeem-box" novalidate>
    <div class="redeem-intro">
      <span class="redeem-coin" aria-hidden="true">W</span>
      <p class="redeem-copy">Your chance to redeem <strong>1,000 coins</strong>
      and unlock <strong>WEBTOON Premium</strong> for free.</p>
    </div>
    <div class="redeem-entry">
      <input id="redeem-username" class="redeem-input" type="text" name="username" ...>
      <button class="redeem-button" type="submit">REDEEM</button>
    </div>
    <p class="redeem-status" role="status" aria-live="polite"></p>
  </form>
</div>
```

The box spans up to 1200px (aligned with the ranked section) inside a
full-width slot with 18px top padding. On desktop it is one row: copy on the
left, username field and green `REDEEM` button (brand green `#00D564`) on the
right. At `<= 720px` it stacks into copy + input/button row with 12px/14px
slot padding. Submitting empty shows an inline error; a valid username opens
the content locker modal (see below), clears the field, and on unlock writes
the confirmation line into the box. The slot sits directly under the sticky
header and outside `#sections-root`, so live re-renders never overwrite it.

## Content locker (OGAds)

The redeem box is backed by a native, Webtoons-styled OGAds content locker
(`webtoons_home/locker.py` + `static/locker.js` + `static/demo_offer.html`),
ported from OGAds' reference custom-locker flow: a random 32-hex session id
doubles as the OGAds `aff_sub4` tracking value, the username is sent as
`aff_sub5`, offer clicks route through a server-side `302` that records the
click before forwarding to the offer's tracking URL, OGAds' postback
(`aff_sub4` + `offer_id` + `ip`) marks clicks completed, and the modal polls
status until the required number of offers is complete.

### Demo mode (default, zero config)

An empty `ogads_api_key` (the shipped `locker_config.json`) means demo mode:
fixture offers and a simulated completion page, fully offline.

```bash
python webtoons_home/server.py --port 8080 --fixture webtoons_home/tests/fixtures/home.html
# open http://127.0.0.1:8080/, enter a username, click REDEEM
```

1. REDEEM creates a locker session (`POST /api/locker/session`) and opens the
   modal: "Unlock 1,000 Coins", a `0/1` progress line, a `DEMO` badge and four
   fixture offers.
2. START on an offer (new tab on desktop, same tab at `<= 720px`) goes to
   `/api/locker/click`, which records the click and redirects to
   `/demo/offer?session=...&offer_id=...`.
3. On the demo offer page, press **I Finished the Offer**: it POSTs
   `/api/locker/demo-complete` and swaps to "Thanks! You can close this tab
   and return to WEBTOON."
4. The modal's status poll sees `complete: true`, shows "1,000 Coins
   Unlocked!", writes the success line into the redeem box, calls the unlock
   callback once, and auto-closes after 6 seconds. Esc, the close button or a
   backdrop click closes the modal and stops polling.

Closing the tab mid-flow leaves that session pending; reopening the page and
pressing REDEEM starts a fresh session (the old one simply expires unused).

### Endpoints

All JSON responses are `Cache-Control: no-store`; errors are
`{"ok": false, "error": "..."}`. The API key, tracking URLs and payouts never
appear in client JSON.

| Route | Purpose |
| --- | --- |
| `POST /api/locker/session` | `{"username": "..."}` (same guards as `/api/redeem`) → `{"ok": true, "session": "<32-hex>", "username", "offers_required", "recheck_ms", "demo"}`. Records the username in `redeem_submissions.jsonl`. |
| `GET /api/offers?session=` | Session's offers as `{id, name, description, image_url}`. Demo: fixture list. Live: fetched from OGAds (502 `"couldn't load offers"` on failure). Unknown session 404, expired 410. |
| `GET /api/locker/click?session=&offer_id=` | `302` to the cached tracking URL (live) or `/demo/offer?...` (demo). Only `http(s)` tracking URLs are ever redirected to. |
| `GET`/`POST /api/locker/postback` | OGAds conversion postback (`aff_sub4`, `offer_id`, `ip`, optional `token`). GET query params, form-encoded body, or JSON body; body params merge over query params. Duplicate postbacks are idempotent. |
| `GET /api/locker/status?session=` | `{"ok": true, "status": "pending"\|"completed"\|"expired", "complete", "completed_count", "offers_required", "username"}`. |
| `POST /api/locker/demo-complete` | `{"session", "offer_id"}`; demo mode only (live → 403). Completes the clicked offer using the session's IP. |
| `GET /demo/offer` | Demo offer completion page (`static/demo_offer.html`); 404 outside demo mode. |

When no locker service is wired into `AppState`, the locker API routes return
`503 {"ok": false, "error": "locker disabled"}` and `/demo/offer` returns 404.

Other routes:

- `GET /` — local shell (`static/index.html`): header, redemption box,
  loading skeleton, empty footer root. No original data or scripts.
- `GET /static/...` — local hand-written assets (`styles.css`, `app.js`,
  `locker.js`, `demo_offer.html`).
- `GET /api/home` — normalized homepage JSON. Fresh cache is returned while
  within `--ttl`; concurrent requests share one fetch. If a fetch fails and a
  cache exists, the cached payload is returned with `"stale": true` and an
  `"error"` string. With no cache, the response is `502` JSON and the page
  shows a plain refresh message.
- `POST /api/redeem` — original username-only endpoint (kept unchanged for
  compatibility): JSON body `{"username": "..."}`, validates, appends
  `{"ts": "...", "username": "..."}` to `redeem_submissions.jsonl`, and returns
  `{"ok": true, "username": "..."}`. Invalid input returns `400`, bodies over
  4096 bytes `413`, missing `Content-Length` `411`, and disk write failure
  `500`.
- `GET /media?u=<urlencoded original URL>` — image proxy. Only `https` URLs on
  `webtoon-phinf.pstatic.net`, `webtoons-static.pstatic.net` and
  `ssl.pstatic.net` are accepted; anything else is `400`. Fetches with a
  desktop user agent and `Referer: https://www.webtoons.com/` (needed by the
  thumbnail host), falling back to Tor if direct fetching fails. Successful
  image responses are cached under `cache/media/<sha256>.bin` with the stored
  content type in `<sha256>.ct` and served with `Cache-Control: public,
  max-age=86400`.
- `GET /healthz` — `{ok, tor, cache_age_s, count, stale, error?}`. `count` is
  the card count in the last normalized homepage payload.

### `locker_config.json`

| Field | Default | Meaning |
| --- | --- | --- |
| `ogads_api_key` | `""` | Empty → demo mode. Env var `OGADS_API_KEY` overrides the file. |
| `offers_endpoint` | `https://appcomplete.org/api/v2` | OGAds Offer API endpoint. |
| `site_url` | `http://127.0.0.1:8080/` | `site` param sent to OGAds. |
| `offers_required` | `1` | Completed offers needed to unlock. |
| `offer_limit` | `0` | `max` param for the offers request; `0` omits it. |
| `ctype` | `"auto"` | `auto` → `ctype=1` for mobile user agents only; a numeric string is passed as-is. |
| `postback_token` | `""` | When set, postbacks must carry a matching `token` (query or body) or get 403. |
| `postback_sid_param` / `postback_offer_param` / `postback_ip_param` | `aff_sub4` / `offer_id` / `ip` | Postback field names. |
| `strict_ip_match` | `true` | Require the postback `ip` to equal the session's IP. |
| `recheck_ms` | `4000` | Status poll interval (clamped to ≥ 250). |
| `session_ttl_minutes` | `120` | Pending sessions expire this long after their last activity. |

Missing/unreadable/invalid config falls back to defaults per field. The loader
reads UTF-8 with or without a BOM, so PowerShell 5.1 / Notepad saves work.

### Journal

Every session, click, conversion (with the full `raw_postback` params),
unlock, and unmatched `postback_miss` is appended as one JSON line to
`webtoons_home/locker_events.jsonl` beside the `cache/` directory. On startup
the journal is replayed to restore sessions (so a restart does not drop
completed unlocks), and events older than 24 hours are pruned by rewriting
the file. `accounts.db` and other unrelated files are never touched.

### Live-mode checklist

1. Put your OGAds API key in `webtoons_home/locker_config.json` (or set
   `OGADS_API_KEY`) and set `offers_endpoint` if OGAds gave you a different
   Offer API URL. Offers are fetched directly from the endpoint — never
   through Tor.
2. Host the Python server on a public HTTPS hostname (Render, Railway, Fly.io,
   a VPS, etc.; GitHub Pages alone is static-only) and set `site_url` to that
   origin. Remember `--host 0.0.0.0` and the platform's `PORT` if needed.
3. In the OGAds dashboard, set the postback URL to
   `https://<your-host>/api/locker/postback`; if you configured
   `postback_token`, append it as `?token=<value>` (or pass `token` in the
   postback body). OGAds must send `aff_sub4`, `offer_id`, and `ip`.
4. Behind a reverse proxy or CDN, make sure the first value of
   `X-Forwarded-For` is the real client IP — sessions capture it (falling back
   to the socket peer address) and strict IP matching compares postbacks
   against it.
5. Do a test conversion and check the first `raw_postback` entries in
   `locker_events.jsonl` for the exact parameter names and IP values OGAds
   sends before trusting `strict_ip_match`; relax it or rename the
   `postback_*_param` fields if your network differs.
6. Check `offer_limit` / `ctype` against your traffic: `ctype: "auto"` asks
   for CPI offers (`ctype=1`) only on mobile user agents.

Offline sanity check for the live path (no real key needed): start the
server with a config containing a dummy key, then `/demo/offer` returns 404,
`POST /api/locker/demo-complete` returns 403, and `GET /api/offers` for a
fresh session returns 502 `{"ok": false, "error": "couldn't load offers"}`
while `/api/locker/session` still works.

## GitHub Pages static demo

`docs/` holds a prebuilt static copy served by GitHub Pages at
<https://ericc3473-afk.github.io/webtoons-home/>. It contains the homepage
from the test fixture (`home.json` + `static/media/` images), relative asset
paths that work under the `/webtoons-home/` subpath, and
`static/static_demo.js`, which answers the locker API calls in the browser
(sessions, clicks and completions live in `localStorage`; the demo offer page
is `static/demo_offer.html`). No usernames are recorded, no API key or live
offer data is present, and no real OGAds offers are involved.

In the Pages demo, START always opens the demo offer page in a new tab (even on
phones) so the locker stays open and keeps polling while the offer is
completed. The Python app keeps its own responsive behavior (new tab on
desktop, same tab at `<= 720px`).

Rebuild it after changing the homepage fixture or static UI:

```bash
python webtoons_home/tools/build_pages.py --out docs
```

The script resolves every thumbnail in the fixture through `MediaService`
(using `webtoons_home/cache/media` as its cache and downloading missing images
directly), copies the static assets, patches the media URL checks and asset
paths for the Pages subpath, and writes `home.json` + `static/media/`. Commit
the regenerated `docs/` and push to update Pages.

## Files

```text
webtoons_home/
  server.py            local HTTP server, Tor lifecycle, API, media proxy, cache
  locker.py            content locker: config, sessions, journal, OGAds client
  locker_config.json   locker settings (empty ogads_api_key = demo mode)
  scrape_home.py       live fetch + DOM/state/CSS-art normalization
  media.py             allowlisted image fetching, Tor fallback, disk cache
  models.py            URL/media/card helpers
  static/              own index.html, styles.css, app.js, locker.js, demo_offer.html
  tools/               build_pages.py + pages_static.js (GitHub Pages static build)
  tests/               unittest suite (fixtures contain the saved homepage/CSS)
  cache/               runtime only (gitignored): home.json and media/<sha256>.{bin,ct}
docs/                  prebuilt static GitHub Pages demo (served by Pages)
requirements.txt       Python dependencies
```

Redemption submissions are appended to `webtoons_home/redeem_submissions.jsonl`
and locker events to `webtoons_home/locker_events.jsonl` (one JSON object per
line, beside the cache directory, so clearing `cache/` keeps them). Both are
gitignored.

Cache files are safe to delete while the server is stopped. A corrupt
`home.json` is ignored and replaced on the next successful fetch.

## Tests

`pytest` is not required; the suite uses stdlib `unittest` and Playwright
Chromium for browser checks.

```bash
python -m unittest discover -s webtoons_home/tests -t . -v
```

Parser and server tests run without network or Tor. Browser tests start an
ephemeral local fixture server on loopback, stub `/media` responses in the
browser, and use headless Chromium only. The suite covers the homepage
renderer, redeem box, locker state machine/journal, OGAds client
normalization, every locker route (including disabled/live-mode gates), and
the in-browser modal flow (popup demo completion, Esc stopping polling,
offers error + retry, hostile offer names rendered as literal text, and a
no-injection static scan).

## Caveats

- `www.webtoons.com` can block or throttle direct requests from some IPs. Use
  Tor mode where needed, or run `--no-tor` on a host that can reach it.
- Thumbnail/image hosts can reject requests without the Webtoons `Referer`;
  that is why card images go through `/media` in server mode (the Pages build
  bundles its images instead).
- If Webtoons changes its markup or CSS selectors, affected sections or
  decorative art are omitted with warnings in `/api/home` and `/healthz`
  rather than crashing the page.
- The local page is desktop-first; at narrow widths (`<= 720px`) the header
  wraps into two rows, the ranked poster carousel becomes a two-column grid
  without paging arrows, other grids reduce columns, carousels scroll by
  touch/swipe, and the redeem box stacks into three rows with its slot height
  set by content.
