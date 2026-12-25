#!/usr/bin/env python3
"""Build the static GitHub Pages demo into an output directory.

The Pages build is demo-only: it bundles the homepage payload and its images
with the locker UI, and copies tools/pages_static.js into the build so the
browser answers the locker API calls locally. Real OGAds offers still require
the Python server in webtoons_home/server.py.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

TOOLS_DIR = Path(__file__).resolve().parent
PKG_DIR = TOOLS_DIR.parent
REPO_ROOT = PKG_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from webtoons_home import scrape_home  # noqa: E402
from webtoons_home.media import MediaError, MediaService  # noqa: E402
from webtoons_home.models import is_allowed_media_url  # noqa: E402

STATIC_DIR = PKG_DIR / "static"
DEFAULT_FIXTURE = PKG_DIR / "tests" / "fixtures" / "home.html"
DEFAULT_OUT = REPO_ROOT / "docs"
DEFAULT_MEDIA_CACHE = PKG_DIR / "cache" / "media"

CONTENT_TYPE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "image/avif": ".avif",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
}

# app.js only displays thumbnails whose thumb_url starts with /media?u=.
# The static build rewrites those values to relative static/media/<sha> paths,
# so the built copy is patched to accept them as well.
APP_JS_REPLACEMENTS = (
    (
        'var thumb = art && typeof art.thumb_url === "string" && art.thumb_url.indexOf("/media?u=") === 0 ? art.thumb_url : "";',
        'var thumb = art && typeof art.thumb_url === "string" && (art.thumb_url.indexOf("/media?u=") === 0 || art.thumb_url.indexOf("static/media/") === 0) ? art.thumb_url : "";',
    ),
    (
        'var thumbUrl = typeof card.thumb_url === "string" && card.thumb_url.indexOf("/media?u=") === 0 ? card.thumb_url : "";',
        'var thumbUrl = typeof card.thumb_url === "string" && (card.thumb_url.indexOf("/media?u=") === 0 || card.thumb_url.indexOf("static/media/") === 0) ? card.thumb_url : "";',
    ),
)


def iter_thumb_urls(node):
    if isinstance(node, dict):
        value = node.get("thumb_url")
        if isinstance(value, str) and value.startswith("/media?u="):
            yield value
        for child in node.values():
            yield from iter_thumb_urls(child)
    elif isinstance(node, list):
        for child in node:
            yield from iter_thumb_urls(child)


def original_media_url(thumb_url: str) -> str:
    query = parse_qs(urlsplit(thumb_url).query, keep_blank_values=True)
    values = query.get("u") or [""]
    return values[0]


def rewrite_thumb_urls(node, mapping: dict[str, str | None]):
    if isinstance(node, dict):
        value = node.get("thumb_url")
        if isinstance(value, str) and value.startswith("/media?u="):
            node["thumb_url"] = mapping.get(value)
        for child in node.values():
            rewrite_thumb_urls(child, mapping)
    elif isinstance(node, list):
        for child in node:
            rewrite_thumb_urls(child, mapping)


def load_payload(fixture: Path) -> dict:
    html = fixture.read_text(encoding="utf-8")
    css_path = fixture.with_suffix(".css")
    css_texts = [css_path.read_text(encoding="utf-8")] if css_path.is_file() else []
    return scrape_home.parse_homepage(html, css_texts=css_texts)


def build(out_dir: Path, fixture: Path, media_cache: Path, workers: int) -> dict:
    out_dir = out_dir.resolve()
    repo_root = REPO_ROOT.resolve()
    pkg_dir = PKG_DIR.resolve()
    if out_dir in (repo_root, pkg_dir) or out_dir == out_dir.parent:
        raise SystemExit(f"refusing to build into {out_dir}")
    if out_dir.exists():
        shutil.rmtree(out_dir)
    media_out = out_dir / "static" / "media"
    media_out.mkdir(parents=True)

    payload = load_payload(fixture)

    unique_thumbs = sorted(set(iter_thumb_urls(payload)))
    media_service = MediaService(media_cache, timeout=20, max_concurrent=max(1, workers))

    def prepare(thumb_url: str):
        source_url = original_media_url(thumb_url)
        if not source_url or not is_allowed_media_url(source_url):
            return thumb_url, None, "media host is not allowlisted"
        digest = hashlib.sha256(source_url.encode("utf-8")).hexdigest()
        try:
            data, content_type = media_service.get(source_url)
        except (MediaError, ValueError, OSError) as exc:
            return thumb_url, None, f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # noqa: BLE001 - one bad image must not fail the build
            return thumb_url, None, f"{type(exc).__name__}: {exc}"
        mime = content_type.split(";", 1)[0].strip().lower()
        extension = CONTENT_TYPE_EXTENSIONS.get(mime)
        if extension is None:
            return thumb_url, None, f"unsupported content type: {content_type!r}"
        filename = f"{digest}{extension}"
        (media_out / filename).write_bytes(data)
        return thumb_url, f"static/media/{filename}", None

    mapping: dict[str, str | None] = {}
    failures = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for thumb_url, rewritten, error in pool.map(prepare, unique_thumbs):
            mapping[thumb_url] = rewritten
            if error:
                failures.append((thumb_url, error))

    rewrite_thumb_urls(payload, mapping)
    (out_dir / "home.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    shutil.copyfile(STATIC_DIR / "styles.css", out_dir / "static" / "styles.css")
    shutil.copyfile(STATIC_DIR / "locker.js", out_dir / "static" / "locker.js")
    shutil.copyfile(TOOLS_DIR / "pages_static.js", out_dir / "static" / "static_demo.js")

    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    for old, new in APP_JS_REPLACEMENTS:
        if app_js.count(old) != 1:
            raise SystemExit(f"app.js changed; update APP_JS_REPLACEMENTS for: {old[:60]}")
        app_js = app_js.replace(old, new)
    (out_dir / "static" / "app.js").write_text(app_js, encoding="utf-8")

    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    index_html = index_html.replace('href="/static/', 'href="static/').replace('src="/static/', 'src="static/')
    app_tag = '  <script defer src="static/app.js"></script>'
    if app_tag not in index_html:
        raise SystemExit("index.html app.js script tag not found")
    index_html = index_html.replace(
        app_tag,
        '  <script src="static/static_demo.js"></script>\n' + app_tag,
        1,
    )
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")

    demo_html = (STATIC_DIR / "demo_offer.html").read_text(encoding="utf-8")
    if 'href="/static/styles.css"' not in demo_html:
        raise SystemExit("demo_offer.html stylesheet link not found")
    demo_html = demo_html.replace('href="/static/styles.css"', 'href="styles.css"', 1)
    if "</head>" not in demo_html:
        raise SystemExit("demo_offer.html </head> not found")
    demo_html = demo_html.replace("</head>", '  <script src="static_demo.js"></script>\n</head>', 1)
    (out_dir / "static" / "demo_offer.html").write_text(demo_html, encoding="utf-8")

    return {
        "out": str(out_dir),
        "thumbs": len(unique_thumbs),
        "bundled": sum(1 for value in mapping.values() if value),
        "failures": failures,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory (default: <repo>/docs)")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE, help="saved homepage HTML fixture")
    parser.add_argument(
        "--media-cache",
        type=Path,
        default=DEFAULT_MEDIA_CACHE,
        help="image cache directory (default: webtoons_home/cache/media)",
    )
    parser.add_argument("--workers", type=int, default=8, help="parallel image downloads (default: 8)")
    args = parser.parse_args(argv)
    result = build(args.out, args.fixture, args.media_cache, args.workers)
    print(f"Built static demo in {result['out']}")
    print(f"  media: bundled {result['bundled']}/{result['thumbs']} thumbnails")
    if result["failures"]:
        print(f"  skipped {len(result['failures'])} unavailable image(s):")
        for thumb_url, error in result["failures"][:10]:
            print(f"    - {error}: {thumb_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
