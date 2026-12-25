"""Fetch and parse the desktop Webtoons homepage."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from curl_cffi import requests as creq

from webtoons_home.models import (
    absolute_url,
    clean_text,
    is_allowed_media_url,
    make_card,
    media_proxy_url,
)

HOME_URL = "https://www.webtoons.com/en/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CSS_ART_SELECTORS = {
    "header_logo": ".header_left .btn_logo:after",
    "header_search": ".header_right .btn_search:before",
    "disney_banner": ".disney_banner_area .main_disney_banner",
    "footer_logo": ".ico_foot_logo",
    "google_play": ".en .foot_app .foot_down_msg .btn_google",
    "app_store": ".en .foot_app .foot_down_msg .btn_ios",
    "facebook": ".btn_foot_facebook",
    "instagram": ".btn_foot_instagram",
    "twitter": ".btn_foot_twitter",
    "youtube": ".btn_foot_youtube",
    "view_all_arrow": ".section_header .button_view_all:after",
    "paging_arrow": ".carousel_wrap .carousel_paging .next:before",
    "delta_up": ".webtoon_list .trending.up:before",
    "delta_down": ".webtoon_list .trending.down:before",
    "rank_1": ".webtoon_list.type_large .ranking_number_1:before",
    "rank_2": ".webtoon_list.type_large .ranking_number_2:before",
    "rank_3": ".webtoon_list.type_large .ranking_number_3:before",
    "rank_4": ".webtoon_list.type_large .ranking_number_4:before",
    "rank_5": ".webtoon_list.type_large .ranking_number_5:before",
    "rank_6": ".webtoon_list.type_large .ranking_number_6:before",
    "rank_7": ".webtoon_list.type_large .ranking_number_7:before",
    "rank_8": ".webtoon_list.type_large .ranking_number_8:before",
    "rank_9": ".webtoon_list.type_large .ranking_number_9:before",
    "rank_10": ".webtoon_list.type_large .ranking_number_10:before",
}

_STATE_MARKER = "window.__homeState__"
_URL_RE = re.compile(r"""url\(\s*(?P<q>['"]?)(?P<url>.*?)(?P=q)\s*\)""", re.IGNORECASE)

GENRE_LABEL_TO_ENUM = {
    "Drama": "DRAMA",
    "Fantasy": "FANTASY",
    "Comedy": "COMEDY",
    "Action": "ACTION",
    "Slice of life": "SLICE_OF_LIFE",
    "Romance": "ROMANCE",
    "Superhero": "SUPER_HERO",
    "Sci-fi": "SF",
}
GENRE_DISPLAY = {
    "DRAMA": "Drama",
    "FANTASY": "Fantasy",
    "COMEDY": "Comedy",
    "ACTION": "Action",
    "SLICE_OF_LIFE": "Slice of Life",
    "ROMANCE": "Romance",
    "SUPER_HERO": "Superhero",
    "SF": "Sci-fi",
    "THRILLER": "Thriller",
    "SUPERNATURAL": "Supernatural",
    "MYSTERY": "Mystery",
    "SPORTS": "Sports",
    "HISTORICAL": "Historical",
    "HEARTWARMING": "Heartwarming",
    "HORROR": "Horror",
    "GRAPHIC_NOVEL": "Graphic Novel",
    "TIPTOON": "Tiptoon",
}
WEEKDAY_PATHS = {
    "MONDAY": "monday",
    "TUESDAY": "tuesday",
    "WEDNESDAY": "wednesday",
    "THURSDAY": "thursday",
    "FRIDAY": "friday",
    "SATURDAY": "saturday",
    "SUNDAY": "sunday",
    "COMPLETE": "",
}
_LANGUAGE_PATHS = {
    "ver_en": "/en/",
    "ver_tw": "/zh-hant/",
    "ver_th": "/th/",
    "ver_id": "/id/",
    "ver_es": "/es/",
    "ver_fr": "/fr/",
    "ver_de": "/de/",
}
_REPAIR_MAP = {
    "log in": "https://www.webtoons.com/en/login",
    "search": "https://www.webtoons.com/en/search",
    "dashboard": "https://www.webtoons.com/en/dashboard/main",
    "go top": HOME_URL,
    "do not sell or share my personal information": "https://www.webtoons.com/en/terms/privacyPolicy",
}


def _skip_js_string(text: str, index: int) -> int:
    """Return the index just after a JS string literal starting at *index*."""
    quote = text[index]
    index += 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return index


def _balanced_slice(text: str, start: int, open_char: str, close_char: str) -> tuple[str, int] | None:
    """Return (balanced substring, end_index) starting at *start*, or None."""
    if start >= len(text) or text[start] != open_char:
        return None
    depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if char in ("'", '"', "`"):
            index = _skip_js_string(text, index)
            continue
        if char == open_char:
            depth += 1
        elif char == close_char:
            depth -= 1
            if depth == 0:
                return text[start : index + 1], index + 1
        index += 1
    return None


def _extract_state_object(html: str) -> str | None:
    marker = html.find(_STATE_MARKER)
    if marker < 0:
        return None
    eq = html.find("=", marker + len(_STATE_MARKER))
    if eq < 0:
        return None
    start = html.find("{", eq + 1)
    if start < 0:
        return None
    # Reject unexpected tokens between "=" and "{" (e.g. another statement).
    between = html[eq + 1 : start].strip()
    if between:
        return None
    sliced = _balanced_slice(html, start, "{", "}")
    return sliced[0] if sliced else None


def _extract_state_array(state_object: str, key: str, warnings: list[str]) -> list:
    match = re.search(rf"(?<![\w$]){re.escape(key)}\s*:\s*", state_object)
    if not match:
        warnings.append(f"embedded state missing {key}")
        return []
    value_start = match.end()
    sliced = _balanced_slice(state_object, value_start, "[", "]")
    if not sliced:
        warnings.append(f"embedded state has broken {key}")
        return []
    raw = sliced[0]
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        warnings.append(f"embedded state has non-JSON {key}")
        return []
    if not isinstance(value, list):
        warnings.append(f"embedded state has invalid {key}")
        return []
    return value


def extract_embedded_state(html: str) -> tuple[dict, list[str]]:
    """Extract hidden ranking/daily tab data from window.__homeState__ as JSON data only."""
    warnings: list[str] = []
    state_object = _extract_state_object(html)
    if not state_object:
        return (
            {"ranking_genres": [], "daily_tabs": []},
            ["embedded window.__homeState__ not found or unreadable"],
        )
    ranking = _extract_state_array(state_object, "rankingTitleListByGenreList", warnings)
    daily = _extract_state_array(state_object, "dailyTitleListByTabList", warnings)
    return {"ranking_genres": ranking, "daily_tabs": daily}, warnings


def _split_declarations(decl_text: str) -> list[tuple[str, str]]:
    """Split a CSS declaration block on top-level semicolons."""
    chunks: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    index = 0
    while index < len(decl_text):
        char = decl_text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif char == ";" and depth == 0:
            chunks.append(decl_text[start:index])
            start = index + 1
        index += 1
    chunks.append(decl_text[start:])
    declarations: list[tuple[str, str]] = []
    for chunk in chunks:
        if ":" not in chunk:
            continue
        prop, value = chunk.split(":", 1)
        declarations.append((prop.strip().lower(), value.strip()))
    return declarations


def _first_css_url(value: str) -> str | None:
    match = _URL_RE.search(value)
    if not match:
        return None
    return match.group("url").strip()


def extract_css_art(css_texts: list[str]) -> dict[str, dict]:
    """Resolve allowlisted artwork URLs and sprite geometry for known selectors."""
    target_lookup: dict[str, list[str]] = {}
    for key, selector in CSS_ART_SELECTORS.items():
        target_lookup.setdefault(selector, []).append(key)

    collected: dict[str, dict] = {}
    for css in css_texts:
        if not css:
            continue
        cleaned = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
        for rule in re.finditer(r"([^{}]+)\{([^{}]*)\}", cleaned):
            selector_text = rule.group(1).strip()
            if selector_text.startswith("@"):
                continue
            selectors = {part.strip() for part in selector_text.split(",")}
            keys: set[str] = set()
            for selector in selectors:
                if selector in target_lookup:
                    keys.update(target_lookup[selector])
            if not keys:
                continue
            declarations = _split_declarations(rule.group(2))
            for key in keys:
                entry = collected.setdefault(
                    key,
                    {"url": None, "background_size": None, "background_position": None},
                )
                for prop, value in declarations:
                    if prop in ("background", "background-image"):
                        found = _first_css_url(value)
                        if found is not None:
                            entry["url"] = found
                        if prop == "background":
                            # Shorthand may carry a size after position; only keep
                            # explicit background-size rules for predictable sprites.
                            pass
                    elif prop == "background-size":
                        entry["background_size"] = value
                    elif prop == "background-position":
                        entry["background_position"] = value

    result: dict[str, dict] = {}
    for key, entry in collected.items():
        url = entry.get("url")
        if not is_allowed_media_url(url):
            continue
        item: dict[str, str] = {"url": url, "thumb_url": media_proxy_url(url)}
        size = (entry.get("background_size") or "").strip()
        position = (entry.get("background_position") or "").strip()
        if size:
            item["background_size"] = size
        if position:
            item["background_position"] = position
        result[key] = item
    return result


def repair_external_url(text: str, cls, raw_href: str | None) -> str | None:
    """Map JS-only controls/language links to real original URLs; validate the rest."""
    key = clean_text(text).lower()
    if key in _REPAIR_MAP:
        return _REPAIR_MAP[key]
    classes = set(cls or []) if not isinstance(cls, str) else set(clean_text(cls).split())
    for token, path in _LANGUAGE_PATHS.items():
        if token in classes:
            return "https://www.webtoons.com" + path
    return absolute_url(HOME_URL, raw_href)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", clean_text(value).lower()).strip("-")


def _compact_count(value) -> str | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number >= 1_000_000_000:
        return f"{number / 1_000_000_000:.1f}B"
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    if number >= 1_000:
        return f"{number / 1_000:.1f}K"
    return str(number)


def _extract_image_config(html: str) -> tuple[str, str]:
    domain_match = re.search(r"""imageDomain\s*:\s*["']([^"']+)["']""", html)
    quality_match = re.search(r"""imgQuality\s*:\s*["']([^"']+)["']""", html)
    domain = domain_match.group(1) if domain_match else "https://webtoon-phinf.pstatic.net"
    quality = quality_match.group(1) if quality_match else "q90"
    return domain, quality


def _state_image_url(item: dict, image_domain: str, quality: str) -> str | None:
    poster = item.get("posterThumbnail")
    if not isinstance(poster, str) or not poster.strip():
        return None
    poster = poster.strip()
    if poster.startswith(("http://", "https://")):
        image_url = absolute_url(HOME_URL, poster)
    else:
        base = image_domain.rstrip("/") + "/"
        path = poster if poster.startswith("/") else "/" + poster
        image_url = absolute_url(base, path)
    if image_url and "?" not in image_url and quality:
        image_url += "?type=" + quality
    return image_url


def _card_from_state(item, rank, image_domain: str, quality: str) -> dict | None:
    if not isinstance(item, dict):
        return None
    seo = clean_text(item.get("representGenreSeoCode"))
    slug = clean_text(item.get("titleGroupName"))
    title_no = item.get("titleNo")
    if not seo or not slug or title_no is None:
        return None
    url = f"https://www.webtoons.com/en/{seo}/{slug}/list?title_no={title_no}"
    enum = clean_text(item.get("representGenre"))
    genre = GENRE_DISPLAY.get(enum, enum.replace("_", " ").title() if enum else None)
    meta_text = None
    if item.get("likeitCount") is not None:
        compact = _compact_count(item.get("likeitCount"))
        if compact:
            meta_text = compact + " likes"
    elif item.get("readCount") is not None:
        compact = _compact_count(item.get("readCount"))
        if compact:
            meta_text = compact + " views"
    return make_card(
        title=item.get("title") or "",
        url=url,
        image_url=_state_image_url(item, image_domain, quality),
        genre=genre,
        rank=rank,
        meta_text=meta_text,
    )


def _parse_card_anchor(anchor, rank: int | None = None) -> dict | None:
    img = anchor.find("img")
    title_el = anchor.select_one(".info_text .title") or anchor.select_one(".title")
    title = clean_text(title_el.get_text(" ", strip=True)) if title_el else ""
    if not title and img is not None:
        title = clean_text(img.get("alt"))
    image_url = None
    if img is not None:
        raw_src = img.get("src") or img.get("data-src") or img.get("data-original")
        image_url = absolute_url(HOME_URL, raw_src)
    genre_el = anchor.select_one(".info_text .genre") or anchor.select_one(".genre")
    delta_el = anchor.select_one(".ranking_text em")
    badge_el = anchor.select_one(".badge_area")
    meta_el = anchor.select_one(".view_count")
    rank_value = rank
    if rank_value is None and anchor.get("data-rank"):
        try:
            rank_value = int(str(anchor.get("data-rank")).strip())
        except ValueError:
            rank_value = None
    return make_card(
        title=title,
        url=absolute_url(HOME_URL, anchor.get("href")),
        image_url=image_url,
        genre=clean_text(genre_el.get_text(" ", strip=True)) if genre_el else None,
        rank=rank_value,
        delta_text=clean_text(delta_el.get_text(" ", strip=True)) if delta_el else None,
        meta_text=clean_text(meta_el.get_text(" ", strip=True)) if meta_el else None,
        badge=clean_text(badge_el.get_text(" ", strip=True)) if badge_el else None,
    )


def _parse_header(soup: BeautifulSoup) -> dict:
    header = soup.select_one("header#header") or soup.find("header")
    if not header:
        return {
            "logo": {"text": "WEBTOON", "url": HOME_URL},
            "nav_left": [],
            "nav_right": [],
            "login": {"text": "Log In", "url": "https://www.webtoons.com/en/login"},
            "search": {"placeholder": "Search", "action_url": "https://www.webtoons.com/en/search"},
        }
    logo_el = header.select_one(".header_left .btn_logo") or header.find("a")
    logo_url = absolute_url(HOME_URL, logo_el.get("href")) if logo_el else None
    logo_text = clean_text(logo_el.get_text(" ", strip=True)) if logo_el else ""
    logo = {"text": logo_text or "WEBTOON", "url": logo_url or HOME_URL}

    def links(selector: str) -> list[dict]:
        result = []
        for anchor in header.select(selector):
            text = clean_text(anchor.get_text(" ", strip=True))
            url = repair_external_url(text, anchor.get("class") or [], anchor.get("href"))
            if text and url:
                result.append({"text": text, "url": url})
        return result

    return {
        "logo": logo,
        "nav_left": links(".header_left .lnb a"),
        "nav_right": links(".header_right a.link_menu, .header_right a.link_publish"),
        "login": {"text": "Log In", "url": _REPAIR_MAP["log in"]},
        "search": {"placeholder": "Search", "action_url": _REPAIR_MAP["search"]},
    }


def _parse_top_ranking(soup: BeautifulSoup) -> dict | None:
    section = soup.select_one(".main_wrap > .main_section")
    if not section:
        return None
    title_el = section.select_one(".section_title")
    view_el = section.select_one(".section_header a.button_view_all")
    view_url = absolute_url(HOME_URL, view_el.get("href")) if view_el else None
    tabs = []
    for tab_id, card_selector, button_selector, default_label in (
        ("trending", "a._trending_title_a", "button._trending_tab_button", "Trending"),
        ("popular", "a._popular_title_a", "button._popular_tab_button", "Popular"),
    ):
        label_el = section.select_one(button_selector)
        label = clean_text(label_el.get_text(" ", strip=True)) if label_el else default_label
        items = []
        for idx, anchor in enumerate(section.select(card_selector)):
            card = _parse_card_anchor(anchor, rank=idx + 1)
            if card:
                items.append(card)
        tabs.append({"id": tab_id, "label": label or default_label, "items": items, "external_url": None})
    if not any(tab["items"] for tab in tabs):
        return None
    return {
        "id": "top_ranking",
        "kind": "ranked_tabs",
        "title": clean_text(title_el.get_text(" ", strip=True)) if title_el else "Trending & Popular Series",
        "view_all_url": view_url or "https://www.webtoons.com/en/ranking/trending",
        "tabs": tabs,
    }


def _parse_banner(soup: BeautifulSoup) -> dict | None:
    section = soup.select_one(".disney_banner_area")
    if not section:
        return None
    anchor = section.select_one("a.main_disney_banner") or section.find("a")
    if not anchor:
        return None
    url = absolute_url(HOME_URL, anchor.get("href"))
    if not url:
        return None
    title_el = section.select_one(".section_title")
    copy_el = anchor.select_one("p em")
    brand_el = anchor.select_one("p strong")
    return {
        "id": "now_on_webtoon",
        "kind": "banner",
        "title": clean_text(title_el.get_text(" ", strip=True)) if title_el else "Now on WEBTOON",
        "url": url,
        "copy": clean_text(copy_el.get_text(" ", strip=True)) if copy_el else "",
        "brand": clean_text(brand_el.get_text(" ", strip=True)) if brand_el else "",
        "art": "disney_banner",
    }


def _parse_category_ranking(
    soup: BeautifulSoup,
    state: dict,
    warnings: list[str],
    image_domain: str,
    quality: str,
) -> dict | None:
    section = soup.select_one("#_ranking_tab_section")
    if not section:
        return None
    title_el = section.select_one(".section_title")
    buttons = section.select(".main_section_tab button._btn_ranking")
    groups: dict[str, list] = {}
    for group in state.get("ranking_genres", []):
        if isinstance(group, list) and group and isinstance(group[0], dict):
            enum = clean_text(group[0].get("representGenre"))
            if enum and enum not in groups:
                groups[enum] = group
    tabs = []
    for button in buttons:
        label = clean_text(button.get_text(" ", strip=True))
        enum = GENRE_LABEL_TO_ENUM.get(label) or re.sub(r"[^A-Z0-9]+", "_", label.upper()).strip("_")
        items = []
        for idx, item in enumerate(groups.get(enum, [])):
            card = _card_from_state(item, idx + 1, image_domain, quality)
            if card:
                items.append(card)
        external_url = None
        if not items:
            external_url = f"https://www.webtoons.com/en/ranking/originals?subTabGenreCode={enum}"
        tabs.append(
            {
                "id": _slug(label) or enum.lower(),
                "label": label,
                "items": items,
                "external_url": external_url,
            }
        )
    if not tabs:
        warnings.append("category ranking tabs not found")
        return None
    return {
        "id": "category_ranking",
        "kind": "tabs",
        "title": clean_text(title_el.get_text(" ", strip=True)) if title_el else "Popular Series by Category",
        "tabs": tabs,
    }


def _parse_new_originals(soup: BeautifulSoup) -> dict | None:
    section = soup.select_one("#_new_originals")
    if not section:
        return None
    title_el = section.select_one(".section_title")
    view_el = section.select_one(".section_header a.button_view_all")
    items = []
    for anchor in section.select("a._new_title_a"):
        card = _parse_card_anchor(anchor)
        if card:
            items.append(card)
    if not items:
        return None
    view_url = absolute_url(HOME_URL, view_el.get("href")) if view_el else None
    return {
        "id": "new_originals",
        "kind": "carousel",
        "title": clean_text(title_el.get_text(" ", strip=True)) if title_el else "Newly Released Originals",
        "view_all_url": view_url,
        "items": items,
    }


def _parse_daily(
    soup: BeautifulSoup,
    state: dict,
    html: str,
    image_domain: str,
    quality: str,
) -> dict | None:
    section = soup.select_one("#_daily_tab_section")
    if not section:
        return None
    title_el = section.select_one(".section_title")
    buttons = section.select("button._btn_daily")
    if not buttons:
        return None
    today_match = re.search(r"""todayIndex\s*:\s*["']?(\d+)""", html)
    active_idx = int(today_match.group(1)) if today_match else 0
    if not 0 <= active_idx < len(buttons):
        active_idx = 0
    daily_lists = state.get("daily_tabs", [])
    tabs = []
    for idx, button in enumerate(buttons):
        label = clean_text(button.get_text(" ", strip=True))
        value = clean_text(button.get("data-value")).upper() or re.sub(r"[^A-Z0-9]+", "_", label.upper()).strip("_")
        raw_items = daily_lists[idx] if idx < len(daily_lists) and isinstance(daily_lists[idx], list) else []
        items = []
        for item in raw_items:
            card = _card_from_state(item, None, image_domain, quality)
            if card:
                items.append(card)
        external_url = None
        if not items:
            weekday_path = WEEKDAY_PATHS.get(value, "")
            external_url = (
                f"https://www.webtoons.com/en/originals/{weekday_path}"
                if weekday_path
                else "https://www.webtoons.com/en/originals"
            )
        tabs.append(
            {
                "id": value.lower() or f"day-{idx}",
                "label": label,
                "items": items,
                "external_url": external_url,
            }
        )
    active_value = clean_text(buttons[active_idx].get("data-value")).upper()
    active_tab = active_value.lower() or tabs[active_idx]["id"]
    return {
        "id": "daily",
        "kind": "tabs",
        "title": clean_text(title_el.get_text(" ", strip=True)) if title_el else "Daily",
        "active_tab": active_tab,
        "tabs": tabs,
    }


def _parse_canvas(soup: BeautifulSoup) -> dict | None:
    section = soup.select_one("#_canvas")
    if not section:
        return None
    title_el = section.select_one(".section_title")
    view_el = section.select_one(".section_header a.button_view_all")
    items = []
    for anchor in section.select("a._canvas_title_a"):
        card = _parse_card_anchor(anchor)
        if card:
            items.append(card)
    if not items:
        return None
    return {
        "id": "canvas",
        "kind": "carousel",
        "title": clean_text(title_el.get_text(" ", strip=True)) if title_el else "More stories from indie creators",
        "view_all_url": absolute_url(HOME_URL, view_el.get("href")) if view_el else "https://www.webtoons.com/en/canvas",
        "items": items,
    }


def _parse_footer(soup: BeautifulSoup) -> dict:
    footer = soup.select_one("footer#footer")
    if not footer:
        return {
            "top_url": HOME_URL,
            "app": {"promo": "Download WEBTOON now!", "badges": []},
            "social": [],
            "links": [],
            "copyright": "ⓒ NAVER WEBTOON Ltd.",
        }
    badges = []
    for anchor in footer.select(".foot_app .btn_google, .foot_app .btn_ios"):
        url = absolute_url(HOME_URL, anchor.get("href"))
        if not url:
            continue
        classes = set(anchor.get("class") or [])
        entry = {"text": clean_text(anchor.get_text(" ", strip=True)), "url": url}
        if "btn_google" in classes:
            entry["art"] = "google_play"
        elif "btn_ios" in classes:
            entry["art"] = "app_store"
        badges.append(entry)

    social_names = (
        ("btn_foot_facebook", "facebook"),
        ("btn_foot_instagram", "instagram"),
        ("btn_foot_twitter", "twitter"),
        ("btn_foot_youtube", "youtube"),
    )
    socials = []
    for anchor in footer.select(".foot_sns a"):
        url = absolute_url(HOME_URL, anchor.get("href"))
        if not url:
            continue
        classes = set(anchor.get("class") or [])
        label = next((name for token, name in social_names if token in classes), clean_text(anchor.get_text(" ", strip=True)))
        socials.append({"label": label, "url": url, "art": label})

    excluded_ids = {
        id(anchor)
        for anchor in footer.select(".go_top a, .foot_app a, .foot_sns a")
    }
    links = []
    for anchor in footer.find_all("a"):
        if id(anchor) in excluded_ids:
            continue
        text = clean_text(anchor.get_text(" ", strip=True))
        if not text:
            continue
        url = repair_external_url(text, anchor.get("class") or [], anchor.get("href"))
        if url:
            links.append({"text": text, "url": url})

    copyright_el = footer.select_one(".copyright")
    copyright_text = clean_text(copyright_el.get_text(" ", strip=True)) if copyright_el else ""
    promo_el = footer.select_one(".foot_down_msg .txt")
    return {
        "top_url": HOME_URL,
        "app": {
            "promo": clean_text(promo_el.get_text(" ", strip=True)) if promo_el else "Download WEBTOON now!",
            "badges": badges,
        },
        "social": socials,
        "links": links,
        "copyright": copyright_text or "ⓒ NAVER WEBTOON Ltd.",
    }


def _count_cards(sections: list[dict]) -> int:
    count = 0
    for section in sections:
        count += len(section.get("items") or [])
        for tab in section.get("tabs") or []:
            count += len(tab.get("items") or [])
    return count


def parse_homepage(
    html: str,
    *,
    source_url: str = HOME_URL,
    css_texts: list[str] | None = None,
) -> dict:
    """Parse the server-rendered homepage DOM and embedded JSON-like state into normalized JSON."""
    soup = BeautifulSoup(html, "lxml")
    state, warnings = extract_embedded_state(html)
    image_domain, quality = _extract_image_config(html)

    sections: list[dict] = []
    top = _parse_top_ranking(soup)
    if top:
        sections.append(top)
    else:
        warnings.append("top ranking section not found")
    banner = _parse_banner(soup)
    if banner:
        sections.append(banner)
    else:
        warnings.append("Now on WEBTOON banner not found")
    category = _parse_category_ranking(soup, state, warnings, image_domain, quality)
    if category:
        sections.append(category)
    else:
        warnings.append("category ranking section not found")
    new_originals = _parse_new_originals(soup)
    if new_originals:
        sections.append(new_originals)
    else:
        warnings.append("Newly Released Originals section not found")
    daily = _parse_daily(soup, state, html, image_domain, quality)
    if daily:
        sections.append(daily)
    else:
        warnings.append("Daily section not found")
    canvas = _parse_canvas(soup)
    if canvas:
        sections.append(canvas)
    else:
        warnings.append("Canvas section not found")

    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return {
        "fetched_at": fetched_at,
        "source_url": source_url,
        "warnings": warnings,
        "stats": {"sections": len(sections), "cards": _count_cards(sections)},
        "header": _parse_header(soup),
        "css_art": extract_css_art(css_texts or []),
        "sections": sections,
        "footer": _parse_footer(soup),
    }


def _fetch_text(
    url: str,
    proxies: list[str] | None,
    *,
    timeout: int,
    attempts: int,
    accept: str,
) -> str:
    proxy_list = [proxy for proxy in (proxies or []) if proxy]
    errors: list[str] = []
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9",
    }
    for attempt in range(max(1, attempts)):
        kwargs: dict = {}
        if proxy_list:
            proxy = proxy_list[attempt % len(proxy_list)]
            kwargs["proxies"] = {"http": proxy, "https": proxy}
        try:
            response = creq.get(url, headers=headers, impersonate="chrome", timeout=timeout, **kwargs)
            if getattr(response, "status_code", None) == 200 and getattr(response, "text", "").strip():
                return response.text
            errors.append(f"HTTP {getattr(response, 'status_code', None)}")
        except Exception as exc:  # noqa: BLE001 - rotate/retry any transport failure
            errors.append(type(exc).__name__)
    raise RuntimeError(f"failed to fetch {url} after {max(1, attempts)} attempts: {', '.join(errors)}")


def fetch_homepage(proxies: list[str] | None = None, *, timeout: int = 35, attempts: int = 5) -> str:
    """Fetch the live English homepage through rotating Tor proxies (or direct if none)."""
    return _fetch_text(
        HOME_URL,
        proxies,
        timeout=timeout,
        attempts=attempts,
        accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    )


def fetch_css_texts(html: str, proxies: list[str] | None = None, *, timeout: int = 35) -> list[str]:
    """Fetch homepage CSS bundles, skipping any bundle that fails."""
    soup = BeautifulSoup(html, "lxml")
    urls: list[str] = []
    for link in soup.find_all("link", href=True):
        rel = link.get("rel") or []
        if isinstance(rel, str):
            rel = [rel]
        if "stylesheet" not in [str(item).lower() for item in rel]:
            continue
        raw_href = link.get("href") or ""
        if ".css" not in raw_href.lower():
            continue
        url = absolute_url(HOME_URL, raw_href)
        if url and url not in urls:
            urls.append(url)
    texts: list[str] = []
    for url in urls:
        try:
            texts.append(
                _fetch_text(
                    url,
                    proxies,
                    timeout=timeout,
                    attempts=2,
                    accept="text/css,*/*;q=0.1",
                )
            )
        except Exception:  # noqa: BLE001 - CSS art is optional decoration
            continue
    return texts


def scrape_home(proxies: list[str] | None = None, *, timeout: int = 35) -> dict:
    """Fetch and normalize the live homepage."""
    html = fetch_homepage(proxies, timeout=timeout)
    css_texts = fetch_css_texts(html, proxies, timeout=timeout)
    return parse_homepage(html, css_texts=css_texts)
