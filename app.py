#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ASTA CIMA — Production Server (Hosting Ready)
Developer: @ASTAAKG
"""
from __future__ import annotations

import html as html_lib
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SSL_CTX = ssl.create_default_context()
WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------------------
# Smart In-Memory TTL Cache
# ---------------------------------------------------------------------------
_CACHE: OrderedDict[str, tuple[object, float]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
CACHE_TTL = 900


def cache_get(key: str):
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is None:
            return None
        val, ts = entry
        if time.time() - ts < CACHE_TTL:
            _CACHE.move_to_end(key)
            return val
        del _CACHE[key]
        return None


def cache_set(key: str, val: object) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (val, time.time())
        _CACHE.move_to_end(key)
        if len(_CACHE) > 1200:
            _CACHE.popitem(last=False)


def http_get_text(url: str, referer: str = "", timeout: int = 18, cookie_file: str | None = None) -> str:
    safe_url = urllib.parse.quote(url, safe=":/?&=%#")
    headers = {
        "User-Agent": WEB_UA,
        "Accept-Language": "ar,en;q=0.9",
        "Accept": "text/html,application/json,*/*;q=0.8",
    }
    if referer:
        headers["Referer"] = referer

    if cookie_file:
        cmd = [
            "curl", "-sSL", "--compressed", "--http1.1", "--max-time", str(timeout),
            "-A", WEB_UA, "-H", "Accept-Language: ar,en;q=0.9",
            "-c", cookie_file, "-b", cookie_file,
        ]
        if referer:
            cmd.extend(["-e", referer])
        cmd.append(safe_url)
        try:
            return subprocess.check_output(cmd, timeout=timeout + 3).decode("utf-8", errors="ignore")
        except Exception:
            pass

    req = urllib.request.Request(safe_url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        return resp.read().decode("utf-8", errors="ignore")


# ===========================================================================
# 1. ENGINE A (Primary Catalog + Fast JSON API)
# ===========================================================================
WECIMA_BASE = "https://wecima.bar/api.php"
WECIMA_HEADERS = {
    "User-Agent": "okhttp/4.12.0",
    "X-App-Key": "sv_x9k2m7p4q8n3r6t1w5y0z",
    "X-App-Sig": "0de08ec6cd0526dcc699041ed8e6dfb3",
    "X-App-Chk": "cebe2159",
    "X-Device-ID": "3b29c9ef4e872d8a",
    "X-Device-Name": "Samsung SM-S901B",
}


def wecima_api(params: dict, use_cache: bool = True):
    qs = urllib.parse.urlencode(params)
    ck = f"wc:{qs}"
    if use_cache:
        c = cache_get(ck)
        if c is not None:
            return c
    req = urllib.request.Request(f"{WECIMA_BASE}?{qs}", headers=WECIMA_HEADERS, method="GET")
    with urllib.request.urlopen(req, timeout=18, context=SSL_CTX) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if use_cache:
            cache_set(ck, data)
        return data


_EP_RE = re.compile(r"(?:الحلقة|حلقة|حـلقة|Episode|Ep\.?)\s*\d+.*$", flags=re.IGNORECASE)
_SEASON_RE = re.compile(
    r"(?:الموسم|موسم|الجزء|جزء|Season|S\d+)\s*(?:الأول|الاول|الثاني|الثالث|الرابع|الخامس|السادس|السابع|الثامن|التاسع|العاشر|\d+).*$",
    flags=re.IGNORECASE,
)


def clean_series_title(raw_title: str, is_series: bool, series_info: dict | None = None) -> str:
    if isinstance(series_info, dict):
        st = (series_info.get("title") or series_info.get("name") or "").strip()
        if st:
            return st
    t = (raw_title or "").strip()
    if not is_series:
        return t
    cleaned = _EP_RE.sub("", t).strip(" -–|:،")
    cleaned = _SEASON_RE.sub("", cleaned).strip(" -–|:،")
    for prefix in ("مشاهدة انمي ", "مشاهدة أنمي ", "مشاهدة مسلسل ", "انمي ", "أنمي ", "مسلسل "):
        if cleaned.startswith(prefix) and len(cleaned) > len(prefix) + 2:
            cleaned = cleaned[len(prefix):].strip()
    return cleaned or t


def _slug_base(slug: str) -> str:
    s = (slug or "").strip().lower()
    return re.sub(r"-(?:season|s|part|موسم|الموسم|الجزء)-\d+.*$", "", s)


def normalize_wecima_post(p: dict, collapse: bool = True) -> dict:
    meta = p.get("meta") or {}
    s_info = p.get("series_info") if isinstance(p.get("series_info"), dict) else {}
    s_slug = p.get("series_slug") or p.get("serienameslug") or s_info.get("slug") or ""
    sn_slug = p.get("season_slug") or s_info.get("season_slug") or ""
    raw_title = p.get("title") or ""
    has_ep = bool(re.search(r"(?:الحلقة|حلقة|Episode|Ep\.?)\s*\d+", raw_title, re.I))
    is_ser = bool(s_slug or sn_slug or s_info or has_ep or p.get("type") == "series")

    thumb = (s_info.get("thumbnail") if collapse else "") or p.get("thumbnail") or meta.get("poster") or s_info.get("thumbnail") or ""
    title = clean_series_title(raw_title, is_ser, s_info) if collapse else raw_title

    return {
        "source": "wecima",
        "type_label": "مسلسل / أنمي" if is_ser else "فيلم",
        "id": str(p.get("id") or ""),
        "realid": str(p.get("realid") or p.get("id") or ""),
        "title": title,
        "raw_title": raw_title,
        "thumbnail": thumb,
        "year": str(p.get("release-year") or meta.get("year") or ""),
        "quality": meta.get("quality") or p.get("quality") or ("1080p" if not is_ser else "HD"),
        "is_series": is_ser,
        "series_slug": s_slug,
        "season_slug": sn_slug,
        "meta": meta,
    }


def dedup_items(items: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for it in items:
        src = it.get("source", "wecima")
        if src == "wecima" and it.get("is_series"):
            if it.get("series_slug"):
                k = f"wc:s:{_slug_base(it['series_slug'])}"
            elif it.get("season_slug"):
                k = f"wc:sn:{_slug_base(it['season_slug'])}"
            else:
                norm_title = re.sub(r"\s+", " ", it["title"].lower()).strip()
                k = f"wc:t:{norm_title}"
        else:
            norm_t = re.sub(r"\s+", " ", it["title"].lower()).strip()
            k = f"t:{norm_t}" if norm_t else f"{src}:{it.get('id')}"
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
    return out


def fetch_wecima_posts(media_type: str, category: str, search: str, ui_page: int) -> dict:
    clean_cat = urllib.parse.unquote_plus(category or "")
    is_ser_cat = any(k in clean_cat for k in ("مسلسلات", "انمي", "أنمي", "كرتون", "رمضان", "برامج"))

    if search:
        params_list = []
        if clean_cat:
            p_cat = {"action": "posts", "search": search, "category": clean_cat, "page": str(ui_page), "per_page": "60"}
            if is_ser_cat:
                p_cat["type"] = "series"
            params_list.append(p_cat)
            params_list.append({"action": "posts", "search": search, "category": clean_cat, "page": str(ui_page), "per_page": "60"})
        elif media_type == "movie":
            params_list.append({"action": "posts", "search": search, "type": "movies", "page": str(ui_page), "per_page": "60"})
        elif media_type == "series":
            params_list.append({"action": "posts", "search": search, "type": "series", "page": str(ui_page), "per_page": "60"})
        else:
            params_list.extend([
                {"action": "posts", "search": search, "type": "series", "page": str(ui_page), "per_page": "50"},
                {"action": "posts", "search": search, "type": "movies", "page": str(ui_page), "per_page": "50"},
                {"action": "posts", "search": search, "page": str(ui_page), "per_page": "50"},
            ])

        with ThreadPoolExecutor(max_workers=len(params_list)) as pool:
            results = list(pool.map(wecima_api, params_list))

        raw = []
        total = 0
        tp = 1
        for r in results:
            total = max(total, int(r.get("total") or 0))
            tp = max(tp, int(r.get("total_pages") or 1))
            for x in (r.get("posts") or []):
                norm = normalize_wecima_post(x, True)
                # Enforce strict section filter when searching inside a category/type
                if media_type == "movie" and norm["is_series"]:
                    continue
                if media_type == "series" and not norm["is_series"]:
                    continue
                raw.append(norm)

        items = dedup_items(raw)
        q_low = search.strip().lower()
        items.sort(key=lambda x: (
            100 if x["title"].lower() == q_low else (70 if x["title"].lower().startswith(q_low) else (45 if q_low in x["title"].lower() else 10))
        ) + (20 if x.get("series_slug") else 0), reverse=True)
        return {"posts": items, "total": max(total, len(items)), "total_pages": tp, "page": ui_page}

    if media_type == "all" and not clean_cat:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fm1 = pool.submit(wecima_api, {"action": "posts", "page": str(ui_page * 2 - 1), "per_page": "35", "type": "movies"})
            fs1 = pool.submit(wecima_api, {"action": "posts", "page": str(ui_page * 2 - 1), "per_page": "35", "type": "series"})
            rm1, rs1 = fm1.result(), fs1.result()
        ml = [normalize_wecima_post(x) for x in (rm1.get("posts") or [])]
        sl = [normalize_wecima_post(x) for x in (rs1.get("posts") or [])]
        merged = []
        for i in range(max(len(ml), len(sl))):
            if i < len(ml):
                merged.append(ml[i])
            if i < len(sl):
                merged.append(sl[i])
        return {
            "posts": dedup_items(merged),
            "total": int(rm1.get("total") or 0) + int(rs1.get("total") or 0),
            "total_pages": max(1, int(rm1.get("total_pages") or 1)),
            "page": ui_page,
        }

    params = {"action": "posts", "page": str(ui_page), "per_page": "60"}
    if clean_cat:
        params["category"] = clean_cat
        if is_ser_cat:
            params["type"] = "series"
    elif media_type == "movie":
        params["type"] = "movies"
    elif media_type == "series":
        params["type"] = "series"

    res = wecima_api(params)
    posts = dedup_items([normalize_wecima_post(x, True) for x in (res.get("posts") or [])])
    return {
        "posts": posts,
        "total": int(res.get("total") or len(posts)),
        "total_pages": max(1, int(res.get("total_pages") or 1)),
        "page": ui_page,
    }


# ===========================================================================
# 2. EGYDEAD ENGINE (Latest Anime & Seasons Integration)
# ===========================================================================
EGYDEAD_BASES = ["https://tv11.egydead.live", "https://egydead.live", "https://a.egydead.live"]


def fetch_egydead_anime(search: str = "", page: int = 1) -> dict:
    ck = f"ed:anime:{search}:{page}"
    cached = cache_get(ck)
    if cached is not None:
        return cached

    raw = ""
    used_base = EGYDEAD_BASES[0]
    for base_url in EGYDEAD_BASES:
        try:
            if search:
                url = f"{base_url}/?s={urllib.parse.quote(search)}"
            else:
                url = f"{base_url}/category/انمي/" if page <= 1 else f"{base_url}/category/انمي/page/{page}/"
            txt = http_get_text(url, referer=f"{base_url}/", timeout=12)
            if txt and ("movieItem" in txt or "post-item" in txt or "href=" in txt):
                raw = txt
                used_base = base_url
                break
        except Exception:
            continue

    if not raw:
        return {"posts": [], "total": 0, "total_pages": 1, "page": page}

    posts = []
    seen = set()
    # Parse EgyDead cards (movieItem blocks)
    blocks = re.split(r"""<li[^>]*class=["'][^"']*movieItem[^"']*["'][^>]*>""", raw, flags=re.I)
    if len(blocks) <= 1:
        blocks = re.split(r"""<div[^>]*class=["'][^"']*movieItem[^"']*["'][^>]*>""", raw, flags=re.I)

    for blk in blocks[1:]:
        chunk = blk[:2500]
        am = re.search(r"""href=["'](https?://[^"'#?]+)["']""", chunk, re.I)
        if not am:
            continue
        u = am.group(1).strip()
        if "/category/" in u or u in seen:
            continue
        seen.add(u)
        tm = re.search(r"""title=["']([^"']+)["']""", chunk, re.I) or re.search(r"""<h1[^>]*>([^<]+)<""", chunk, re.I)
        raw_t = html_lib.unescape(tm.group(1).strip()) if tm else u.rstrip("/").rsplit("/", 1)[-1]
        clean_t = clean_series_title(raw_t, True)
        if search and search.strip().lower() not in raw_t.lower() and search.strip().lower() not in clean_t.lower():
            continue
        im = re.search(r"""data-src=["']([^"']+)["']""", chunk, re.I) or re.search(r"""<img[^>]+src=["'](https?://[^"']+)["']""", chunk, re.I)
        poster = im.group(1).strip() if im else ""
        posts.append({
            "source": "egydead",
            "type_label": "أنمي",
            "id": u,
            "realid": u,
            "title": clean_t,
            "raw_title": raw_t,
            "thumbnail": poster,
            "year": "",
            "quality": "1080p",
            "is_series": True,
            "series_slug": u,
            "season_slug": u,
        })

    res = {"posts": dedup_items(posts), "total": len(posts) * 10, "total_pages": 25 if len(posts) >= 10 else page, "page": page}
    cache_set(ck, res)
    return res


def get_egydead_episodes(item_url: str) -> list[dict]:
    try:
        raw = http_get_text(item_url, referer=item_url, timeout=14)
    except Exception:
        return []
    eps = []
    seen = set()
    # Look for episodes list or season links
    for m in re.finditer(r"""<a[^>]+href=["'](https?://[^"'#?]+)["'][^>]*>(.*?)</a>""", raw, re.I | re.S):
        u = m.group(1).strip()
        if u == item_url or "/category/" in u or u in seen:
            continue
        txt = html_lib.unescape(re.sub(r"<[^>]+>|\s+", " ", m.group(2)).strip())
        if "الحلقة" in txt or "حلقة" in txt or "episode" in u.lower() or "الحلقة" in urllib.parse.unquote(u):
            seen.add(u)
            nm = re.search(r"(\d+)", txt) or re.search(r"(\d+)", urllib.parse.unquote(u))
            ep_num = int(nm.group(1)) if nm else (len(eps) + 1)
            eps.append({
                "source": "egydead",
                "id": u,
                "realid": u,
                "title": txt or f"الحلقة {ep_num}",
                "meta": {"number": ep_num},
            })
    eps.sort(key=lambda x: x["meta"]["number"])
    if not eps:
        eps.append({"source": "egydead", "id": item_url, "realid": item_url, "title": "مشاهدة العمل", "meta": {"number": 1}})
    return eps


def resolve_egydead_stream(page_url: str) -> dict:
    try:
        raw = http_get_text(page_url, referer=page_url, timeout=15)
    except Exception:
        return {"url": "", "download_links_list": []}

    # Extract watch/embed iframes
    iframes = re.findall(r"""<iframe[^>]+src=["']([^"']+)["']""", raw, re.I)
    data_urls = re.findall(r"""data-(?:src|url|link)=["'](https?://[^"']+)["']""", raw, re.I)
    embeds = list(dict.fromkeys([html_lib.unescape(u.strip()) for u in iframes + data_urls if u.startswith("http") and "egydead" not in u]))

    dl_links = [{"label": f"سيرفر {i+1}", "url": u} for i, u in enumerate(embeds)]
    direct_url = ""
    for u in embeds:
        if any(ext in u.lower() for ext in (".mp4", ".m3u8")):
            direct_url = u
            break

    return {
        "url": direct_url,
        "embed_url": embeds[0] if embeds else "",
        "user_agent": WEB_UA,
        "download_links_list": dl_links,
    }


# ===========================================================================
# 3. SHOOFLIVE ENGINE (Turkish & Arabic Drama)
# ===========================================================================
SHOOFLIVE_BASE = "https://shooflive.watch"
SHOOFLIVE_API = f"{SHOOFLIVE_BASE}/wp-json/wp/v2"


def fetch_shooflive_posts(kind: str = "episodes", search: str = "", page: int = 1) -> dict:
    ck = f"sl:{kind}:{search}:{page}"
    cached = cache_get(ck)
    if cached is not None:
        return cached
    params = {"page": str(page), "per_page": "30", "_embed": "wp:featuredmedia"}
    if search:
        params["search"] = search
    url = f"{SHOOFLIVE_API}/{kind}?{urllib.parse.urlencode(params)}"
    try:
        raw = http_get_text(url, referer=f"{SHOOFLIVE_BASE}/", timeout=14)
        arr = json.loads(raw)
        if not isinstance(arr, list):
            arr = []
    except Exception:
        arr = []

    posts = []
    for item in arr:
        title = html_lib.unescape((item.get("title") or {}).get("rendered") or "")
        thumb = ""
        media = (item.get("_embedded") or {}).get("wp:featuredmedia") or []
        if media and isinstance(media[0], dict):
            thumb = media[0].get("source_url") or ""
        slug = item.get("slug") or ""
        posts.append({
            "source": "shooflive",
            "type_label": "مسلسل" if kind == "episodes" else "فيلم",
            "id": f"{kind}:{slug}",
            "realid": f"{kind}:{slug}",
            "title": title,
            "thumbnail": thumb,
            "year": (item.get("date") or "")[:4],
            "quality": "HD",
            "is_series": (kind == "episodes"),
            "series_slug": "",
            "season_slug": "",
        })
    res = {"posts": posts, "total": len(posts) * 10, "total_pages": 25 if len(posts) >= 20 else page, "page": page}
    cache_set(ck, res)
    return res


def resolve_shooflive_stream(item_id: str) -> dict:
    parts = item_id.split(":", 1)
    kind = parts[0] if len(parts) == 2 else "episodes"
    slug = parts[1] if len(parts) == 2 else item_id
    page_url = f"{SHOOFLIVE_BASE}/{kind}/{slug}/"
    page_html = http_get_text(page_url, referer=f"{SHOOFLIVE_BASE}/", timeout=16)

    iframes = re.findall(r'<iframe[^>]+src=["\']([^"\']+)["\']', page_html, re.I)
    data_urls = re.findall(r'data-(?:src|url|video|iframe|link|embed)=["\']([^"\']+)["\']', page_html, re.I)
    embeds = list(dict.fromkeys([html_lib.unescape(u.strip()) for u in iframes + data_urls if u.startswith("http")]))

    dl_links = []
    direct_url = ""
    for idx, u in enumerate(embeds, 1):
        dl_links.append({"label": f"سيرفر {idx}", "url": u})
        if "ok.ru/videoembed/" in u and not direct_url:
            try:
                t = http_get_text(u, referer=u, timeout=14)
                m = re.search(r'data-options="([^"]+)"', t)
                if m:
                    d = json.loads(html_lib.unescape(m.group(1)))
                    meta = d.get("flashvars", {}).get("metadata")
                    if isinstance(meta, str):
                        meta = json.loads(meta)
                    if isinstance(meta, dict):
                        vids = [v for v in meta.get("videos", []) if v.get("url")]
                        if vids:
                            direct_url = vids[-1]["url"]
                        elif meta.get("hlsManifestUrl"):
                            direct_url = meta["hlsManifestUrl"]
                        for v in vids:
                            dl_links.append({"label": f"جودة {v.get('name', 'MP4')}", "url": v["url"]})
            except Exception:
                pass
        elif any(ext in u.lower() for ext in (".mp4", ".m3u8")) and not direct_url:
            direct_url = u

    return {
        "url": direct_url,
        "embed_url": embeds[0] if embeds else "",
        "user_agent": WEB_UA,
        "download_links_list": dl_links,
    }


# ===========================================================================
# 4. MYSEED ENGINE (Asian / Korean / Ramadan)
# ===========================================================================
MYSEED_BASE = "https://m.myseed.tv"
MYSEED_REF = "https://d.myseed.tv/"


def fetch_myseed_posts(cat_slug: str = "مسلسلات-كوريه/", search: str = "", page: int = 1) -> dict:
    ck = f"ms:{cat_slug}:{search}:{page}"
    cached = cache_get(ck)
    if cached is not None:
        return cached
    if search:
        url = f"{MYSEED_BASE}/find/?word={urllib.parse.quote(search)}&type=series"
    else:
        slug = cat_slug.strip().lstrip("/")
        if not slug.endswith("/"):
            slug += "/"
        url = f"{MYSEED_BASE}/category/{slug}" if page <= 1 else f"{MYSEED_BASE}/category/{slug}page/{page}/"

    try:
        raw = http_get_text(url, referer=f"{MYSEED_BASE}/", timeout=16)
    except Exception:
        raw = ""

    card_rx = re.compile(
        rf"""<a[^>]+href=["']({re.escape(MYSEED_BASE)}/[^"'<>]+/)["'][^>]*title=["']([^"']+)["'][^>]*class=["'][^"']*movie__block[^"']*["'][^>]*>(.*?)</a>""",
        re.I | re.S,
    )
    posts = []
    seen = set()
    for m in card_rx.finditer(raw):
        u = m.group(1).strip()
        if "/category/" in u or "/find/" in u or u in seen:
            continue
        seen.add(u)
        title = html_lib.unescape(m.group(2).strip())
        inner = m.group(3)
        pm = re.search(r"""data-src=["']([^"']+)["']""", inner, re.I) or re.search(r"""src=["'](https?://[^"']+)["']""", inner, re.I)
        poster = pm.group(1).strip() if pm else ""
        ym = re.search(r"\b(19\d{2}|20\d{2})\b", title)
        posts.append({
            "source": "myseed",
            "type_label": "مسلسل",
            "id": u,
            "realid": u,
            "title": title,
            "thumbnail": poster,
            "year": ym.group(1) if ym else "",
            "quality": "1080p",
            "is_series": True,
            "series_slug": u,
            "season_slug": u,
        })
    res = {"posts": posts, "total": len(posts) * 8, "total_pages": 20 if len(posts) >= 12 else page, "page": page}
    cache_set(ck, res)
    return res


def get_myseed_episodes(series_url: str) -> list[dict]:
    clean = series_url.rstrip("/")
    raw = http_get_text(f"{clean}/", referer=f"{MYSEED_BASE}/", timeout=16)
    eps = []
    seen = set()
    cont = re.search(r"episodes__list[^>]*>(.*?)</ul>", raw, re.I | re.S)
    block = cont.group(1) if cont else raw
    for m in re.finditer(rf"""<a[^>]+href=["']({re.escape(MYSEED_BASE)}/[^"'<>]+)["'][^>]*>(.*?)</a>""", block, re.I | re.S):
        ep_url = m.group(1).strip().rstrip("/")
        if ep_url.endswith("/watch") or ep_url.endswith("/download") or "/category/" in ep_url or ep_url in seen:
            continue
        if not cont and "eps" not in ep_url.lower():
            continue
        seen.add(ep_url)
        nm = re.search(r"(?:eps|episode|الحلقة)-?(\d+)", ep_url, re.I)
        ep_num = int(nm.group(1)) if nm else (len(eps) + 1)
        eps.append({
            "source": "myseed",
            "id": f"{ep_url}/watch/",
            "realid": f"{ep_url}/watch/",
            "title": f"الحلقة {ep_num}",
            "meta": {"number": ep_num},
        })
    eps.sort(key=lambda x: x["meta"]["number"])
    if not eps:
        eps.append({"source": "myseed", "id": f"{clean}/watch/", "realid": f"{clean}/watch/", "title": "الحلقة 1", "meta": {"number": 1}})
    return eps


def resolve_myseed_stream(watch_url: str) -> dict:
    clean = watch_url.strip().rstrip("/")
    w_url = f"{clean}/" if clean.endswith("/watch") else f"{clean}/watch/"
    fd, cfile = tempfile.mkstemp(prefix="ms_", suffix=".txt")
    os.close(fd)
    try:
        w_html = http_get_text(w_url, cookie_file=cfile)
        vm = re.search(r"(/vids\.php\?t=[a-f0-9]+)", w_html, re.I)
        if not vm:
            return {"url": "", "download_links_list": []}
        v_html = http_get_text(f"{MYSEED_BASE}{vm.group(1)}", referer=w_url, cookie_file=cfile)
        gm = re.search(r"""(https://d\.myseed\.tv/player-gateway\.php[^"'<> ]+)""", v_html, re.I)
        if not gm:
            return {"url": "", "download_links_list": []}
        g_html = http_get_text(gm.group(1).replace("&amp;", "&"), referer=f"{MYSEED_BASE}/", cookie_file=cfile)
        sm = re.search(r"""<source[^>]+src=["']([^"']+)["']""", g_html, re.I) or re.search(
            r"""(https?://[^\s"'<>]+\.(?:mp4|m3u8)[^\s"'<>]*)""", g_html, re.I
        )
        u = sm.group(1).strip() if sm else ""
        return {
            "url": u,
            "referer": MYSEED_REF,
            "user_agent": WEB_UA,
            "download_links_list": [{"label": "سيرفر مباشر", "url": u}] if u else [],
        }
    finally:
        try:
            os.remove(cfile)
        except OSError:
            pass


# ===========================================================================
# 5. ALOYTV ENGINE (Dubbed & Gulf/Arabic Drama)
# ===========================================================================
ALOY_BASE = "https://aloytv.co"
ALOY_API = f"{ALOY_BASE}/wp-json/wp/v2"


def fetch_aloy_posts(search: str = "", page: int = 1) -> dict:
    ck = f"aloy:{search}:{page}"
    cached = cache_get(ck)
    if cached is not None:
        return cached
    params = {"page": str(page), "per_page": "30", "_embed": "wp:featuredmedia"}
    if search:
        params["search"] = search
    try:
        raw = http_get_text(f"{ALOY_API}/posts?{urllib.parse.urlencode(params)}", referer=f"{ALOY_BASE}/", timeout=14)
        arr = json.loads(raw)
        if not isinstance(arr, list):
            arr = []
    except Exception:
        arr = []

    posts = []
    for item in arr:
        title = html_lib.unescape((item.get("title") or {}).get("rendered") or "")
        thumb = ""
        media = (item.get("_embedded") or {}).get("wp:featuredmedia") or []
        if media and isinstance(media[0], dict):
            thumb = media[0].get("source_url") or ""
        slug = item.get("slug") or ""
        posts.append({
            "source": "aloytv",
            "type_label": "مدبلج / عربي",
            "id": slug,
            "realid": slug,
            "title": title,
            "thumbnail": thumb,
            "year": (item.get("date") or "")[:4],
            "quality": "HD",
            "is_series": False,
            "series_slug": "",
            "season_slug": "",
        })
    res = {"posts": posts, "total": len(posts) * 10, "total_pages": 20 if len(posts) >= 20 else page, "page": page}
    cache_set(ck, res)
    return res


def resolve_aloy_stream(slug: str) -> dict:
    servers_url = f"{ALOY_BASE}/watch/{slug}/servers/"
    page_html = http_get_text(servers_url, referer=f"{ALOY_BASE}/{slug}/", timeout=16)
    urls = sorted(set(re.findall(
        r"https?://(?!aloytv\.co|fonts\.|api\.w\.org|wp-statistics|bvtpk\.com|tagivi\.com|static\.cloudflareinsights)[^\s\"'<>\\]+",
        page_html,
    )))
    servers = [u for u in urls if not u.endswith(("aloytv.app/", "aloytv.blog/", "aloytv.tech/"))]
    dl_links = [{"label": f"سيرفر {i+1}", "url": u} for i, u in enumerate(servers)]
    direct_url = ""

    for ok_url in [s for s in servers if "ok.ru/videoembed/" in s]:
        try:
            ok_html = http_get_text(ok_url, referer=ok_url, timeout=14)
            m = re.search(r'data-options="([^"]+)"', ok_html)
            if not m:
                continue
            data = json.loads(html_lib.unescape(m.group(1)))
            meta = data.get("flashvars", {}).get("metadata")
            if isinstance(meta, str):
                meta = json.loads(meta)
            if isinstance(meta, dict):
                vids = [v for v in meta.get("videos", []) if v.get("url")]
                if vids:
                    direct_url = vids[-1]["url"]
                elif meta.get("hlsManifestUrl"):
                    direct_url = meta["hlsManifestUrl"]
                for v in vids:
                    dl_links.insert(0, {"label": f"جودة {v.get('name', 'MP4')}", "url": v["url"]})
                if direct_url:
                    break
        except Exception:
            continue

    return {
        "url": direct_url,
        "embed_url": servers[0] if servers else "",
        "user_agent": WEB_UA,
        "download_links_list": dl_links,
    }


# ===========================================================================
# 6. LIVE TV CHANNELS ENGINE (AlwanLive)
# ===========================================================================
ALWAN_JS = "https://alwanlive.stream/app.js?v=20261009-PREMIUM"
ALWAN_HEADERS = {
    "User-Agent": WEB_UA,
    "Referer": "https://alwanlive.stream/",
    "Origin": "https://alwanlive.stream",
}


def fetch_alwan_channels() -> list[dict]:
    cached = cache_get("alwan:channels")
    if cached is not None:
        return cached
    try:
        req = urllib.request.Request(ALWAN_JS, headers={"User-Agent": WEB_UA})
        js = urllib.request.urlopen(req, timeout=12, context=SSL_CTX).read().decode("utf-8", "ignore")
    except Exception:
        return []

    channels = re.findall(r'\{\s*id:\s*(\d+)\s*,\s*name:\s*"([^"]+)"\s*,\s*url:\s*"([^"]+)"', js)
    server_map = {}
    for cid, arr in re.findall(r'^\s*(\d+):\s*\[(.*?)\]', js, re.M):
        server_map[int(cid)] = re.findall(r'"(https?://[^"]+)"', arr)

    def check_channel(item):
        cid_str, name, default_url = item
        cid = int(cid_str)
        urls = list(dict.fromkeys(server_map.get(cid, []) + [default_url]))
        for srv_idx, stream_url in enumerate(urls, 1):
            try:
                s_req = urllib.request.Request(stream_url, headers=ALWAN_HEADERS)
                with urllib.request.urlopen(s_req, timeout=6, context=SSL_CTX) as resp:
                    body = resp.read(200).decode("utf-8", "ignore")
                    if resp.status == 200 and "#EXTM3U" in body:
                        return {"id": cid, "name": name, "url": stream_url, "server": srv_idx, "all_urls": urls}
            except Exception:
                continue
        if urls:
            return {"id": cid, "name": name, "url": urls[0], "server": 1, "all_urls": urls}
        return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = [r for r in pool.map(check_channel, channels) if r is not None]

    cache_set("alwan:channels", results)
    return results


# ===========================================================================
# SMART ROUTER (Scoped Search + Best Source Per Section, Zero Source Leaks)
# ===========================================================================
def smart_route_posts(media_type: str, category: str, search: str, page: int) -> dict:
    clean_cat = urllib.parse.unquote_plus(category or "")
    is_anime_cat = any(k in clean_cat for k in ("انمي", "أنمي", "كرتون"))
    is_turkish_cat = any(k in clean_cat for k in ("تركية", "تركي"))
    is_asian_cat = any(k in clean_cat for k in ("اسيوية", "آسيوية", "كورية", "رمضان"))
    is_dubbed_cat = "مدبلج" in clean_cat

    # 1. ANIME SECTION (EgyDead + WeCima combined for latest episodes + full seasons)
    if is_anime_cat:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_ed = pool.submit(fetch_egydead_anime, search, page)
            f_wc = pool.submit(fetch_wecima_posts, media_type, clean_cat, search, page)
            r_ed, r_wc = f_ed.result(), f_wc.result()
        combined = (r_ed.get("posts") or []) + (r_wc.get("posts") or [])
        deduped = dedup_items(combined)
        return {
            "posts": deduped,
            "total": max(int(r_wc.get("total") or 0), len(deduped)),
            "total_pages": max(1, int(r_wc.get("total_pages") or 1), int(r_ed.get("total_pages") or 1)),
            "page": page,
        }

    # 2. TURKISH SECTION (ShoofLive + WeCima)
    if is_turkish_cat:
        kind = "movies" if media_type == "movie" else "episodes"
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_sl = pool.submit(fetch_shooflive_posts, kind, search, page)
            f_wc = pool.submit(fetch_wecima_posts, media_type, clean_cat, search, page)
            r_sl, r_wc = f_sl.result(), f_wc.result()
        combined = (r_sl.get("posts") or [])[:18] + (r_wc.get("posts") or [])
        deduped = dedup_items(combined)
        return {
            "posts": deduped,
            "total": max(int(r_wc.get("total") or 0), len(deduped)),
            "total_pages": max(1, int(r_wc.get("total_pages") or 1)),
            "page": page,
        }

    # 3. ASIAN / KOREAN / RAMADAN SECTION (MySeed + WeCima)
    if is_asian_cat:
        ms_slug = "مسلسلات-رمضان/ramadan-series-2026/" if "رمضان" in clean_cat else "مسلسلات-كوريه/"
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_ms = pool.submit(fetch_myseed_posts, ms_slug, search, page)
            f_wc = pool.submit(fetch_wecima_posts, media_type, clean_cat, search, page)
            r_ms, r_wc = f_ms.result(), f_wc.result()
        combined = (r_ms.get("posts") or [])[:18] + (r_wc.get("posts") or [])
        deduped = dedup_items(combined)
        return {
            "posts": deduped,
            "total": max(int(r_wc.get("total") or 0), len(deduped)),
            "total_pages": max(1, int(r_wc.get("total_pages") or 1)),
            "page": page,
        }

    # 4. DUBBED SECTION (AloyTV + WeCima)
    if is_dubbed_cat:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_al = pool.submit(fetch_aloy_posts, search, page)
            f_wc = pool.submit(fetch_wecima_posts, media_type, clean_cat, search, page)
            r_al, r_wc = f_al.result(), f_wc.result()
        combined = (r_al.get("posts") or [])[:15] + (r_wc.get("posts") or [])
        deduped = dedup_items(combined)
        return {
            "posts": deduped,
            "total": max(int(r_wc.get("total") or 0), len(deduped)),
            "total_pages": max(1, int(r_wc.get("total_pages") or 1)),
            "page": page,
        }

    # 5. GLOBAL SEARCH ON HOME PAGE (All sections & sources)
    if search and not clean_cat and media_type == "all":
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_wc = pool.submit(fetch_wecima_posts, "all", "", search, page)
            f_ed = pool.submit(fetch_egydead_anime, search, 1)
            f_sl = pool.submit(fetch_shooflive_posts, "episodes", search, 1)
            r_wc, r_ed, r_sl = f_wc.result(), f_ed.result(), f_sl.result()
        merged = (r_wc.get("posts") or []) + (r_ed.get("posts") or [])[:10] + (r_sl.get("posts") or [])[:10]
        deduped = dedup_items(merged)
        return {
            "posts": deduped,
            "total": max(int(r_wc.get("total") or 0), len(deduped)),
            "total_pages": max(1, int(r_wc.get("total_pages") or 1)),
            "page": page,
        }

    # 6. SCOPED CATEGORY OR TYPE (Movies / Series / Specific Category)
    return fetch_wecima_posts(media_type, clean_cat, search, page)


def resolve_seasons_wecima(post: dict, query_slug: str = "", query_title: str = "") -> list[dict]:
    seasons = []
    tried = set()
    for slug in [query_slug, post.get("series_slug") or "", _slug_base(query_slug), _slug_base(post.get("series_slug") or ""), _slug_base(post.get("season_slug") or "")]:
        if not slug or slug in tried:
            continue
        tried.add(slug)
        res = wecima_api({"action": "seasons", "series_slug": slug})
        if isinstance(res, list) and res:
            seasons = res
            break
    if not seasons and (post.get("is_series") or query_title):
        st = clean_series_title(query_title or post.get("title") or "", True)
        if st:
            sr = wecima_api({"action": "posts", "search": st, "type": "series", "page": "1", "per_page": "15"})
            for it in (sr.get("posts") or []):
                norm = normalize_wecima_post(it, True)
                ss = norm.get("series_slug")
                if ss and ss not in tried:
                    tried.add(ss)
                    res = wecima_api({"action": "seasons", "series_slug": ss})
                    if isinstance(res, list) and res:
                        seasons = res
                        post["series_slug"] = ss
                        break
    return seasons


def warmup_cache() -> None:
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            pool.submit(wecima_api, {"action": "categories"})
            pool.submit(fetch_wecima_posts, "all", "", "", 1)
            pool.submit(fetch_alwan_channels)
    except Exception:
        pass


# ===========================================================================
# HTTP SERVER HANDLER
# ===========================================================================
class AstaCimaUnifiedHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_file(self, filename: str, content_type: str):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        file_path = os.path.join(base_dir, filename)
        if not os.path.isfile(file_path):
            self.send_error(404)
            return
        with open(file_path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed.path in ("/", "/index.html"):
            return self._serve_file("index.html", "text/html; charset=utf-8")

        if parsed.path == "/asta.png":
            return self._serve_file("asta.png", "image/png")

        try:
            if parsed.path == "/api/categories":
                return self._send_json(wecima_api({"action": "categories"}))

            if parsed.path == "/api/live":
                return self._send_json(fetch_alwan_channels())

            if parsed.path == "/api/posts":
                ui_page = max(1, int(qs.get("page", ["1"])[0]))
                mtype = qs.get("type", ["all"])[0].strip()
                cat = qs.get("category", [""])[0].strip()
                search = qs.get("search", [""])[0].strip()
                return self._send_json(smart_route_posts(mtype, cat, search, ui_page))

            if parsed.path == "/api/detail":
                source = qs.get("source", ["wecima"])[0].strip()
                pid = qs.get("id", [""])[0]
                q_slug = qs.get("series_slug", [""])[0].strip()
                q_title = qs.get("title", [""])[0].strip()

                if source in ("myseed", "egydead"):
                    post = {"source": source, "id": pid, "realid": pid, "title": q_title, "is_series": True, "series_slug": pid, "season_slug": pid}
                    return self._send_json({"post": post, "seasons": [{"slug": pid, "name": "الموسم 1"}]})

                if source in ("shooflive", "aloytv"):
                    post = {"source": source, "id": pid, "realid": pid, "title": q_title, "is_series": False}
                    return self._send_json({"post": post, "seasons": []})

                data = wecima_api({"action": "posts", "id": pid})
                arr = data.get("posts") or []
                post = normalize_wecima_post(arr[0], True) if arr else {
                    "source": "wecima", "id": pid, "realid": pid, "title": q_title, "series_slug": q_slug, "is_series": bool(q_slug)
                }
                if q_slug and not post.get("series_slug"):
                    post["series_slug"] = q_slug
                seasons = resolve_seasons_wecima(post, q_slug, q_title)
                return self._send_json({"post": post, "seasons": seasons})

            if parsed.path == "/api/episodes":
                source = qs.get("source", ["wecima"])[0].strip()
                slug = qs.get("season_slug", [""])[0]
                if source == "myseed":
                    return self._send_json(get_myseed_episodes(slug))
                if source == "egydead":
                    return self._send_json(get_egydead_episodes(slug))

                first = wecima_api({"action": "posts", "season_slug": slug, "page": "1", "per_page": "100"})
                raw_eps = list(first.get("posts") or [])
                tp = int(first.get("total_pages") or 1)
                if tp > 1:
                    with ThreadPoolExecutor(max_workers=6) as pool:
                        more = list(pool.map(
                            lambda p: wecima_api({"action": "posts", "season_slug": slug, "page": str(p), "per_page": "100"}),
                            range(2, min(tp + 1, 15)),
                        ))
                    for m in more:
                        raw_eps.extend(m.get("posts") or [])
                eps = [normalize_wecima_post(p, False) for p in raw_eps]
                eps.sort(key=lambda x: int(str((x.get("meta") or {}).get("number") or "0") or 0))
                return self._send_json(eps)

            if parsed.path == "/api/all-seasons-episodes":
                series_slug = qs.get("series_slug", [""])[0]
                seasons = wecima_api({"action": "seasons", "series_slug": series_slug})
                if not isinstance(seasons, list):
                    seasons = []

                def fetch_season_all(s_obj: dict):
                    s_slug = s_obj.get("slug") or s_obj.get("season_slug") or ""
                    s_name = s_obj.get("name") or s_obj.get("title") or s_slug
                    first = wecima_api({"action": "posts", "season_slug": s_slug, "page": "1", "per_page": "100"})
                    raw_eps = list(first.get("posts") or [])
                    eps = [normalize_wecima_post(p, False) for p in raw_eps]
                    eps.sort(key=lambda x: int(str((x.get("meta") or {}).get("number") or "0") or 0))
                    for e in eps:
                        e["season_label"] = s_name
                    return eps

                all_eps = []
                with ThreadPoolExecutor(max_workers=8) as pool:
                    for chunk in pool.map(fetch_season_all, seasons):
                        all_eps.extend(chunk)
                return self._send_json(all_eps)

            if parsed.path == "/api/stream":
                source = qs.get("source", ["wecima"])[0].strip()
                rid = qs.get("realid", [""])[0]
                if source == "egydead":
                    return self._send_json(resolve_egydead_stream(rid))
                if source == "shooflive":
                    return self._send_json(resolve_shooflive_stream(rid))
                if source == "myseed":
                    return self._send_json(resolve_myseed_stream(rid))
                if source == "aloytv":
                    return self._send_json(resolve_aloy_stream(rid))
                return self._send_json(wecima_api({"action": "stream", "realid": rid}, use_cache=False))

            if parsed.path == "/api/bulk-streams":
                source = qs.get("source", ["wecima"])[0].strip()
                ids = [x.strip() for x in qs.get("ids", [""])[0].split(",") if x.strip()][:50]

                def fetch_s(rid: str):
                    try:
                        if source == "myseed":
                            d = resolve_myseed_stream(rid)
                        elif source == "egydead":
                            d = resolve_egydead_stream(rid)
                        else:
                            d = wecima_api({"action": "stream", "realid": rid}, use_cache=False)
                        return {"realid": rid, "url": d.get("url", "")}
                    except Exception:
                        return {"realid": rid, "url": ""}

                with ThreadPoolExecutor(max_workers=8) as pool:
                    return self._send_json(list(pool.map(fetch_s, ids)))

            if parsed.path == "/img-proxy":
                target = qs.get("url", [""])[0]
                if not target.startswith("http"):
                    self.send_error(400)
                    return
                cached_img = cache_get(f"img:{target}")
                if cached_img is not None:
                    ctype, data = cached_img
                else:
                    req = urllib.request.Request(target, headers={"User-Agent": WEB_UA})
                    with urllib.request.urlopen(req, timeout=10, context=SSL_CTX) as resp:
                        ctype = resp.headers.get("Content-Type", "image/jpeg")
                        data = resp.read()
                    cache_set(f"img:{target}", (ctype, data))
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "public, max-age=86400")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if parsed.path == "/download":
                target = qs.get("url", [""])[0]
                title = qs.get("title", ["video"])[0]
                ua = qs.get("ua", [""])[0] or WECIMA_HEADERS["User-Agent"]
                ref = qs.get("ref", [""])[0]
                if not target.startswith("http"):
                    self.send_error(400)
                    return
                safe_name = "".join(ch if ch.isalnum() or ch in " _-" else "_" for ch in title).strip()[:60] or "video"
                ext = ".m3u8" if ".m3u8" in target.lower() else ".mp4"
                headers = {"User-Agent": ua}
                if ref:
                    headers["Referer"] = ref
                req = urllib.request.Request(target, headers=headers)
                with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as resp:
                    self.send_response(200)
                    self.send_header("Content-Type", resp.headers.get("Content-Type", "application/octet-stream"))
                    if resp.headers.get("Content-Length"):
                        self.send_header("Content-Length", resp.headers.get("Content-Length"))
                    self.send_header("Content-Disposition", f'attachment; filename="{safe_name}{ext}"')
                    self.end_headers()
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                return

            if parsed.path == "/proxy":
                target = qs.get("url", [""])[0]
                ua = qs.get("ua", [""])[0] or WECIMA_HEADERS["User-Agent"]
                ref = qs.get("ref", [""])[0]
                if not target.startswith("http"):
                    self.send_error(400)
                    return
                headers = {"User-Agent": ua}
                if ref:
                    headers["Referer"] = ref
                    headers["Origin"] = ref.rstrip("/")
                if "Range" in self.headers:
                    headers["Range"] = self.headers["Range"]
                req = urllib.request.Request(target, headers=headers)
                with urllib.request.urlopen(req, timeout=25, context=SSL_CTX) as resp:
                    ctype = resp.headers.get("Content-Type", "application/octet-stream")
                    if "mpegurl" in ctype.lower() or ".m3u8" in target.lower():
                        text = resp.read().decode("utf-8", errors="ignore")
                        rewritten = []
                        for line in text.splitlines():
                            s = line.strip()
                            if s and not s.startswith("#"):
                                abs_u = urllib.parse.urljoin(target, s)
                                rewritten.append(
                                    f"/proxy?url={urllib.parse.quote(abs_u, safe='')}&ua={urllib.parse.quote(ua, safe='')}&ref={urllib.parse.quote(ref, safe='')}"
                                )
                            else:
                                rewritten.append(line)
                        out = "\n".join(rewritten).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                        self.send_header("Content-Length", str(len(out)))
                        self.end_headers()
                        self.wfile.write(out)
                        return

                    self.send_response(resp.status)
                    for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                        v = resp.headers.get(h)
                        if v:
                            self.send_header(h, v)
                    self.end_headers()
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                return

        except urllib.error.HTTPError as e:
            self.send_error(e.code, str(e))
            return
        except Exception as e:
            self._send_json({"error": str(e)}, 500)
            return

        self.send_error(404)


if __name__ == "__main__":
    host = "0.0.0.0"
    port = int(os.environ.get("PORT", 8000))
    threading.Thread(target=warmup_cache, daemon=True).start()
    print("=" * 52)
    print(f"  ASTA CIMA Server running on http://{host}:{port}")
    print("  Developer: @ASTAAKG")
    print("=" * 52)
    ThreadingHTTPServer((host, port), AstaCimaUnifiedHandler).serve_forever()
