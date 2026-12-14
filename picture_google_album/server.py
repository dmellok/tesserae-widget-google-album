"""picture_google_album, public Google Photos shared-album rotation.

No OAuth and no API key: a Google Photos album shared "with link" serves a
public web page whose embedded AF_initDataCallback JSON lists each photo's
lh3.googleusercontent.com base URL, pixel dimensions and capture timestamp.
We parse that payload as JSON and build a sized display URL by appending
Google's =w{W}-h{H} suffix (scales to fit within, keeps aspect).

The page embeds only the first ~300 items; longer albums carry a
continuation token. We follow it with the same unauthenticated
batchexecute RPC (rpcid snAcKc) the Google Photos web app issues while
scrolling, so albums beyond one page rotate through everything (capped
at MAX_ALBUM_PAGES pages as a runaway guard). A regex scrape of the page
remains as a fallback for page shapes the JSON walk doesn't recognise.

Accepted inputs for the "album" option:
  https://photos.app.goo.gl/XXXX          (short link; we follow the redirect)
  https://photos.google.com/share/AF1Qip...?key=...
  XXXX                                    (bare short-link code)

Several links (one per line, or separated by commas or spaces) mix those
albums in one cell. Each album keeps its own manifest cache; the cell draws
from their union, with a photo found in two albums counted once, so every
photo is equally likely. Sequential walks the albums in the order listed.
A cell takes at most MAX_ALBUMS links. An album whose refresh fails keeps
showing from its last manifest; one that has never loaded is left out while
the others still show, and the result says how many were left out
(``albums_skipped``, ``albums_skipped_reason``). A link that failed is not
asked for again for FAILURE_TTL_S.

Videos in the album are listed on the same page with an lh3 poster-frame
URL; they are detected by the video-info key in each entry's trailing
metadata and skipped unless the include_videos option is on.

One cache in data_dir: manifest_<hash>.json (TTL 6h; album contents rarely
change and the share page can be several MB). Unlike Apple's signed URLs,
lh3 base URLs are long-lived, so no per-photo asset cache is needed.

Photos reach the page through this widget's own route,
``/plugins/picture_google_album/photo/<album>/<photo>``, not straight from
Google: lh3 now and then fails a request fast, and a render that hotlinks it
captures a blank frame. The route looks the photo up in the cached manifest
(it takes no URL from the caller), fetches the sized lh3 URL with retries,
and keeps the bytes for an hour in ``data_dir/photos`` so a re-render or a
preview does not fetch again.

Place: with the Location option on, the caption carries the place the shown
photo was taken, when the album's owner shares photo locations. The album
page does not carry it, so it is asked for one photo at a time with the
anonymous batchexecute RPC the web app's info panel issues (rpcid fDcn4b),
only for the photo being shown, and kept in ``places_<hash>.json`` so each
photo is asked for once. A photo with no place is asked again after
PLACE_MISS_TTL_S, in case the owner turns location sharing on.

Lineups: ``lineup_items`` lists the album's photos from that same manifest
cache (a small preview each, served through the same route), ``lineup_item_count`` counts
them, and the ``pinned_asset`` option makes ``fetch`` show one chosen photo
without moving the sequential cursor.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import html
import http.client
import json
import math
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HTTP_TIMEOUT_S = 20
# Serving a photo: Google sometimes fails a request in a fraction of a second
# and answers the same URL fine a moment later, so try a few times, briefly.
PHOTO_TIMEOUT_S = 8
PHOTO_TRIES = 3
PHOTO_BACKOFF_S = (0.4, 1.0)  # waits after the 1st and 2nd failed try
PHOTO_MAX_BYTES = 30 * 1024 * 1024
PHOTO_CACHE_TTL_S = 3600
PHOTO_CACHE_MAX_FILES = 60
PHOTO_CACHE_CONTROL = "private, max-age=3600"
PHOTO_ROUTE = "/plugins/picture_google_album/photo"
MANIFEST_TTL_S = 6 * 3600
# Bump when the parsed-photo shape changes; cached manifests from an
# older schema are refetched rather than trusted (e.g. pre-``is_video``
# caches would let video stills through the filter for up to the TTL,
# and pre-pagination caches would pin big albums at the first 300).
# 5: the manifest keeps the share link's key, which the place lookup needs.
MANIFEST_SCHEMA = 5
# Google embeds ~300 items per page; 20 pages ≈ 6,000 photos.
MAX_ALBUM_PAGES = 20
BATCHEXECUTE_URL = "https://photos.google.com/_/PhotosUi/data/batchexecute"
INFO_RPC = "fDcn4b"  # one photo's details, as the web app's info panel asks
PLACE_TIMEOUT_S = 6
PLACE_MISS_TTL_S = 24 * 3600  # a photo with no place is asked about again after this
PLACE_MAX_LEN = 80
PLACE_CACHE_MAX = 20_000  # entries kept per album
LINEUP_THUMB_BOX = 320  # =w-h box of the small preview in the Lineups editor
LINEUP_LOAD_BUDGET_S = 4.0  # longest a Lineups listing waits for an uncached album
DISPLAY_BOX = 2048  # longest edge requested from lh3 when the cell size is unknown
# With the cell size known, each photo is requested just big enough to cover
# the cell: a 4K TV gets a 4K photo, an 800 x 480 tag about 800 px.
CELL_MAX_EDGE = 8192
MIN_DIM = 128  # skip avatars / tiny thumbs that share the blob
# NOTE: must NOT claim Macintosh — photos.app.goo.gl serves a JS-only
# Firebase Dynamic Links interstitial (no 302, no photos) to Mac desktop
# UAs, while Windows/Linux UAs get a clean server-side redirect.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/138.0.0.0 Safari/537.36"
)

# Rich entry: ["AF1Qip<id>",["https://lh3.../pw/<blob>",W,H,...nulls and
# nested arrays like [null,null,1],[9073751]...],<epoch_ms>,...
# The filler must tolerate one level of nested [...] before the closing ].
PHOTO_RE = re.compile(
    r'\["(AF1Qip[\w-]+)",\["(https://lh3\.googleusercontent\.com/[^"]+)"'
    r",(\d+),(\d+)(?:[^\[\]]|\[[^\]]*\])*\],(\d+)"
)
# Fallback: any ["<lh3 url>",W,H triple in the page.
URL_RE = re.compile(r'\["(https://lh3\.googleusercontent\.com/[^"]+)",(\d+),(\d+)')
TITLE_RE = re.compile(r'<meta property="og:title" content="([^"]*)"')
# Video entries carry a trailing metadata object keyed by this protobuf
# field number (duration-ms + stream info). Photo entries never have it:
# 0 hits across 448 photo entries in four sampled albums, present on
# every sampled video entry. The lh3 URL itself is just the poster
# frame, so this key is the only way to tell a video from a photo.
VIDEO_KEY = '"76647426"'
VIDEO_KEY_JSON = "76647426"
# The album payload lives in one of the page's AF_initDataCallback
# blocks: [_, entries, next_page_token, album_meta, ...].
DATA_CALLBACK_RE = re.compile(
    r"AF_initDataCallback\(\{key: '[^']*', hash: '[^']*', data:"
)
# An entry is ~0.5-1.5 KB; cap the balanced-bracket walk well above that
# so a malformed page can't make us scan to EOF per entry.
ENTRY_SCAN_CAP = 100_000
DEDUP_KEY_RE = re.compile(r"^[\w-]{20,64}$")
# The same hash in the raw page text, right after an entry's timestamp (where
# PHOTO_RE stops), for the regex fallback parser.
DEDUP_AFTER_RE = re.compile(r',"([\w-]{20,64})"')
# A cell mixes at most this many albums: each is a page of several MB plus
# its pagination calls, and all of them refresh together.
MAX_ALBUMS = 10
# How long a link that failed to load is left alone before Google is asked
# again, so a dead link is not requested on every render.
FAILURE_TTL_S = 300
# At most this many albums of one cell load from Google at once.
ALBUM_LOAD_WORKERS = 4


# ----- share-link normalisation --------------------------------------


def _share_url(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if s.startswith(("http://", "https://")):
        return s
    if s.startswith(("photos.app.goo.gl/", "photos.google.com/")):
        return f"https://{s}"
    # Bare short-link code (the bit after photos.app.goo.gl/).
    return f"https://photos.app.goo.gl/{s}"


def _share_urls(raw: Any) -> list[str]:
    """Every album link in the option, in order, without repeats. Links are
    separated by new lines, commas or spaces; none of them contain those."""
    links: list[str] = []
    for part in re.split(r"[\s,]+", str(raw or "")):
        link = _share_url(part)
        if link and link not in links:
            links.append(link)
    return links


# ----- HTTP + parse ---------------------------------------------------


def _get_page(url: str) -> tuple[str, str, str | None]:
    """GET the share page (follows the goo.gl redirect). Returns
    (html_text, final_url, error); final_url is the resolved
    photos.google.com/share/… URL, needed for pagination."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            text = resp.read().decode("utf-8", errors="replace")
            return text, resp.geturl(), None
    except urllib.error.HTTPError as err:
        return "", "", f"Google returned HTTP {err.code} for the share link."
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        return "", "", f"Could not reach Google Photos: {err}"[:200]


def _entry_extent(page: str, start: int) -> str:
    """Return the full ``["AF1Qip…", …]`` entry starting at ``start``
    by walking brackets (string-aware). PHOTO_RE only reaches the
    capture timestamp; the video marker lives further along, in the
    entry's trailing metadata object."""
    depth = 0
    in_str = False
    esc = False
    end = min(len(page), start + ENTRY_SCAN_CAP)
    for i in range(start, end):
        c = page[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return page[start : i + 1]
    return page[start:end]


def _parse_photos(page: str) -> list[dict[str, Any]]:
    photos: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in PHOTO_RE.finditer(page):
        pid, url, w, h, ts = m.groups()
        if url in seen:
            continue
        seen.add(url)
        photo = {
            "id": pid,
            "base": url,
            "width": int(w),
            "height": int(h),
            "taken_ms": int(ts),
            "is_video": VIDEO_KEY in _entry_extent(page, m.start()),
        }
        # The file's content hash follows the timestamp (see
        # ``_photo_from_entry``); a mix of albums counts a photo once by it.
        dedup = DEDUP_AFTER_RE.match(page, m.end())
        if dedup:
            photo["dedup_key"] = dedup.group(1)
        photos.append(photo)
    if photos:
        return photos
    # Older/alternate page shapes: fall back to bare url triples.
    for url, w, h in URL_RE.findall(page):
        if url in seen or int(w) < MIN_DIM or int(h) < MIN_DIM:
            continue
        seen.add(url)
        photos.append(
            {
                "id": None,
                "base": url,
                "width": int(w),
                "height": int(h),
                "taken_ms": None,
                # Bare url triples carry no entry context, so videos
                # can't be told apart on this legacy page shape.
                "is_video": False,
            }
        )
    return photos


def _parse_title(page: str) -> str:
    m = TITLE_RE.search(page)
    return html.unescape(m.group(1)).strip() if m else ""


# ----- JSON payload + pagination --------------------------------------


def _entry_is_video(entry: list[Any]) -> bool:
    return any(isinstance(el, dict) and VIDEO_KEY_JSON in el for el in entry)


def _photo_from_entry(entry: Any) -> dict[str, Any] | None:
    try:
        pid, desc, ts = entry[0], entry[1], entry[2]
        url, w, h = desc[0], int(desc[1]), int(desc[2])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if not isinstance(pid, str) or not isinstance(url, str):
        return None
    if not url.startswith("https://lh3.googleusercontent.com/"):
        return None
    photo = {
        "id": pid,
        "base": url,
        "width": w,
        "height": h,
        "taken_ms": int(ts) if isinstance(ts, (int, float)) else None,
        "is_video": _entry_is_video(entry),
    }
    # entry[3] is the file's content hash (url-safe base64 SHA-1). The same
    # file shared into two albums gets a different id and lh3 URL in each,
    # but this hash, so it is how a mix of albums counts it once.
    dedup = entry[3] if len(entry) > 3 else None
    if isinstance(dedup, str) and DEDUP_KEY_RE.match(dedup):
        photo["dedup_key"] = dedup
    return photo


def _album_payload(page: str) -> list[Any] | None:
    """Pick the AF_initDataCallback block that holds the album payload:
    the candidate whose entry list yields the most parseable photos."""
    decoder = json.JSONDecoder()
    best: list[Any] | None = None
    best_photos = -1
    for m in DATA_CALLBACK_RE.finditer(page):
        try:
            data, _ = decoder.raw_decode(page, m.end())
        except ValueError:
            continue
        if not (
            isinstance(data, list) and len(data) >= 4 and isinstance(data[1], list)
        ):
            continue
        n = sum(1 for e in data[1] if _photo_from_entry(e) is not None)
        if n > best_photos:
            best, best_photos = data, n
    return best


def _share_context(final_url: str) -> tuple[str | None, str | None]:
    """(share_token, auth_key) from the resolved share URL."""
    m = re.search(r"/share/([^/?#]+)", final_url or "")
    if not m:
        return None, None
    query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
    return m.group(1), (query.get("key") or [None])[0]


def _fetch_album_page(
    share_token: str, auth_key: str | None, page_token: str
) -> tuple[list[Any], str | None, str | None]:
    """One snAcKc batchexecute call, the RPC the Google Photos web app
    issues while scrolling a shared album. Anonymous: the share token
    and the link's key parameter are the only credentials. Returns
    (entries, next_token, error)."""
    inner = json.dumps([share_token, page_token, None, auth_key])
    freq = json.dumps([[["snAcKc", inner, None, "generic"]]])
    body = urllib.parse.urlencode({"f.req": freq}).encode()
    req = urllib.request.Request(
        BATCHEXECUTE_URL,
        data=body,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        return [], None, str(err)[:200]
    idx = text.find('[["wrb.fr","snAcKc"')
    if idx < 0:
        return [], None, "unexpected batchexecute response"
    try:
        envelope, _ = json.JSONDecoder().raw_decode(text, idx)
        payload = json.loads(envelope[0][2])
    except (ValueError, TypeError, IndexError):
        # An error envelope carries null where the payload string goes.
        return [], None, "could not parse batchexecute payload"
    entries = payload[1] if len(payload) > 1 and isinstance(payload[1], list) else []
    token = payload[2] if len(payload) > 2 else None
    token = token if isinstance(token, str) and token else None
    return entries, token, None


def _photos_from_page(page: str, final_url: str) -> tuple[list[dict[str, Any]], str]:
    """All album photos: the entries embedded in the share page plus,
    for albums longer than one embedded page, the rest via pagination.
    Returns (photos, album_title); title may be empty."""
    data = _album_payload(page)
    if data is None:
        return _parse_photos(page), ""
    photos: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(entries: list[Any]) -> None:
        for e in entries:
            p = _photo_from_entry(e)
            if p is not None and p["base"] not in seen:
                seen.add(p["base"])
                photos.append(p)

    add(data[1])
    meta = data[3]
    title = (
        meta[1]
        if isinstance(meta, list) and len(meta) > 1 and isinstance(meta[1], str)
        else ""
    )
    token = data[2] if len(data) > 2 and isinstance(data[2], str) and data[2] else None
    share_token, auth_key = _share_context(final_url)
    pages = 0
    while token and share_token and pages < MAX_ALBUM_PAGES:
        entries, token, err = _fetch_album_page(share_token, auth_key, token)
        if err:
            break  # partial album beats an error; TTL retries later
        add(entries)
        pages += 1
    if not photos:
        return _parse_photos(page), title
    return photos, title


# ----- manifest cache -------------------------------------------------


def _cache_key(link: str) -> str:
    return hashlib.sha1(link.encode("utf-8")).hexdigest()[:16]


def _read_cache(path: Path, ttl: int) -> dict[str, Any] | None:
    if not path.exists():
        return None
    if time.time() - path.stat().st_mtime >= ttl:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]
    except (json.JSONDecodeError, OSError):
        return None


def _write_cache(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.write_text(json.dumps(payload), encoding="utf-8")


# (data_dir, link) -> (when it failed, the error). In memory: a restart asks
# Google again.
_FAILED: dict[tuple[str, str], tuple[float, str]] = {}


def _stale_manifest(cache_path: Path) -> dict[str, Any] | None:
    """The cached manifest whatever its age, when it has the current shape
    (the photo route reads no other)."""
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(cached, dict) and cached.get("schema") == MANIFEST_SCHEMA:
        return cached
    return None


def _load_manifest(
    link: str, data_dir: Path, *, retry: bool = False
) -> tuple[dict[str, Any] | None, str | None]:
    """``(manifest, error)`` for one album. A cached manifest under 6 hours
    old is used as it is. When a refresh fails, the old manifest (if there is
    one) comes back together with the error, so the album keeps showing; with
    none, the manifest is None. A failed link is not asked for again for
    FAILURE_TTL_S unless ``retry`` is set."""
    cache_path = data_dir / f"manifest_{_cache_key(link)}.json"
    cached = _read_cache(cache_path, MANIFEST_TTL_S)
    if cached is not None and cached.get("schema") == MANIFEST_SCHEMA:
        return cached, None
    failure_key = (str(data_dir), link)
    failed = _FAILED.get(failure_key)
    if failed and not retry and 0 <= time.time() - failed[0] < FAILURE_TTL_S:
        return _stale_manifest(cache_path), failed[1]
    page, final_url, err = _get_page(link)
    photos: list[dict[str, Any]] = []
    title = ""
    if not err:
        photos, title = _photos_from_page(page, final_url)
        if not photos:
            err = (
                "No photos found at that link. Make sure the album is shared "
                "with 'Create link' in Google Photos and the link is public."
            )
    if err:
        if len(_FAILED) > 256:
            _FAILED.clear()
        _FAILED[failure_key] = (time.time(), err)
        return _stale_manifest(cache_path), err
    _FAILED.pop(failure_key, None)
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "album": title or _parse_title(page),
        # The link's key: the place lookup sends it, as pagination does.
        "key": _share_context(final_url)[1],
        "photos": photos,
        "fetched_at": int(time.time()),
    }
    _write_cache(cache_path, manifest)
    return manifest, None


def _load_albums(
    links: list[str], data_dir: Path, *, retry: bool = False
) -> tuple[list[tuple[str, dict[str, Any]]], int, str | None]:
    """``(albums, skipped, error)``: (link, manifest) for every album there
    is a manifest for, in link order; how many albums were left out because
    they would not load and had no earlier manifest to fall back on; and the
    first of those albums' errors. An album whose refresh failed but which has
    an old manifest is shown from that and is not counted as skipped. Several
    albums load side by side, each in a copy of this call's context so the
    host's network allowlist applies in the worker too."""
    if len(links) == 1:
        results = [_load_manifest(links[0], data_dir, retry=retry)]
    else:

        def load(link: str) -> tuple[dict[str, Any] | None, str | None]:
            try:
                return _load_manifest(link, data_dir, retry=retry)
            except Exception as err:  # one bad album must not sink the rest
                return None, f"Could not load the album: {err}"[:200]

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(ALBUM_LOAD_WORKERS, len(links))) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, load, link) for link in links
            ]
            results = [f.result() for f in futures]
    albums = [(link, m) for link, (m, _) in zip(links, results) if m is not None]
    missing = [e for m, e in results if m is None]
    return albums, len(missing), next((e for e in missing if e), None)


def _union(albums: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """The photos of all ``albums`` in one list, album by album, each tagged
    with the link and title of the album it came from. With several albums,
    a photo already listed (same file, id or URL) is skipped, so each photo
    is in the list, and so drawn, once."""
    multi = len(albums) > 1
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for link, manifest in albums:
        title = manifest.get("album") or ""
        for p in manifest.get("photos") or []:
            if multi:
                keys = {
                    (k, str(p[k]))
                    for k in ("dedup_key", "id", "base")
                    if p.get(k)
                }
                if keys & seen:
                    continue
                seen |= keys
            out.append({**p, "_link": link, "_album": title, "_key": manifest.get("key")})
    return out


# ----- place a photo was taken -----------------------------------------

_PLACE_LOCK = threading.Lock()
# (data_dir, link) -> when a place lookup last failed, so an unreachable
# Google is not asked on every render. In memory, like ``_FAILED``.
_PLACE_FAILED: dict[tuple[str, str], float] = {}


def _place_from_info(info: Any) -> str:
    """The place name in one photo's details, or "" when it has none (no
    location on the photo, or the owner does not share locations). The
    details list holds it at [13][2][0][1][0][0]; anything else reads as no
    place."""
    try:
        name = info[13][2][0][1][0][0]
    except (TypeError, IndexError, KeyError):
        return ""
    return " ".join(name.split())[:PLACE_MAX_LEN] if isinstance(name, str) else ""


def _fetch_place(photo_id: str, auth_key: str | None) -> str | None:
    """Ask Google for one photo's place. "" when the photo has none, None
    when the request failed (so the caller does not remember the answer)."""
    inner = json.dumps([photo_id, None, auth_key, None, None, [2]])
    freq = json.dumps([[[INFO_RPC, inner, None, "1"]]])
    req = urllib.request.Request(
        BATCHEXECUTE_URL,
        data=urllib.parse.urlencode({"f.req": freq}).encode(),
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=PLACE_TIMEOUT_S) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None
    idx = text.find(f'[["wrb.fr","{INFO_RPC}"')
    if idx < 0:
        return None
    try:
        envelope, _ = json.JSONDecoder().raw_decode(text, idx)
        info = json.loads(envelope[0][2])[0]
    except (ValueError, TypeError, IndexError):
        return None
    if not isinstance(info, list) or not info or info[0] != photo_id:
        return None
    return _place_from_info(info)


def _place(data_dir: Path, photo: dict[str, Any]) -> str | None:
    """The place ``photo`` was taken, from ``places_<hash>.json`` or, the
    first time, from Google. None when it has none or it cannot be asked."""
    pid, link = photo.get("id"), photo.get("_link")
    if not isinstance(pid, str) or not isinstance(link, str):
        return None
    path = data_dir / f"places_{_cache_key(link)}.json"
    now = time.time()
    with _PLACE_LOCK:
        try:
            known = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known = {}
        if not isinstance(known, dict):
            known = {}
        hit = known.get(pid)
        if (
            isinstance(hit, list)
            and len(hit) == 2
            and isinstance(hit[0], str)
            and isinstance(hit[1], (int, float))
            and (hit[0] or 0 <= now - hit[1] < PLACE_MISS_TTL_S)
        ):
            return hit[0] or None
        failure_key = (str(data_dir), link)
        if 0 <= now - _PLACE_FAILED.get(failure_key, 0.0) < FAILURE_TTL_S:
            return None
    place = _fetch_place(pid, photo.get("_key"))
    with _PLACE_LOCK:
        if place is None:
            if len(_PLACE_FAILED) > 256:
                _PLACE_FAILED.clear()
            _PLACE_FAILED[failure_key] = now
            return None
        _PLACE_FAILED.pop(failure_key, None)
        try:
            known = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known = {}
        if not isinstance(known, dict) or len(known) >= PLACE_CACHE_MAX:
            known = {}
        known[pid] = [place, int(now)]
        tmp = path.with_suffix(".tmp")
        with contextlib.suppress(OSError):
            tmp.write_text(json.dumps(known), encoding="utf-8")
            os.replace(tmp, path)
    return place or None


def _wants_place(options: dict[str, Any]) -> bool:
    """Location is asked for only when the caption would show it."""
    return (
        bool(options.get("show_location"))
        and options.get("show_caption") is not False
        and (options.get("orientation") or "any").lower() != "splitview"
    )


# ----- selection helpers ----------------------------------------------


def _orientation_of(p: dict[str, Any]) -> str:
    w = int(p.get("width") or 0)
    h = int(p.get("height") or 0)
    if w == 0 or h == 0:
        return "any"
    ratio = w / h
    if abs(ratio - 1.0) <= 0.05:
        return "square"
    return "landscape" if ratio > 1 else "portrait"


def _filter_orientation(
    photos: list[dict[str, Any]], wanted: str
) -> list[dict[str, Any]]:
    # Auto and Match the frame depend on the frame, so lists that are not per
    # frame (Lineups) treat them as Any; fetch narrows them per render.
    if wanted in ("any", "auto", "frame"):
        return photos
    return [p for p in photos if _orientation_of(p) == wanted]


def _cell_shape(ctx: dict[str, Any]) -> str | None:
    """``landscape`` or ``portrait`` for the cell being drawn (``cell_w`` /
    ``cell_h``, else ``panel_w`` / ``panel_h``); None when square or unknown."""

    def size(wk: str, hk: str) -> tuple[int, int]:
        try:
            return int(ctx.get(wk) or 0), int(ctx.get(hk) or 0)
        except (TypeError, ValueError):
            return 0, 0

    w, h = size("cell_w", "cell_h")
    if w <= 0 or h <= 0:
        w, h = size("panel_w", "panel_h")
    if w <= 0 or h <= 0 or w == h:
        return None
    return "landscape" if w > h else "portrait"


def _frame_shape(orientation: str, ctx: dict[str, Any]) -> str | None:
    """The shape Match the frame narrows this render to, or None for no
    filter. Auto matches the frame only when the dashboard is on both
    portrait and landscape frames (``frame_shapes``)."""
    if orientation == "auto":
        shapes = ctx.get("frame_shapes")
        if not isinstance(shapes, (list, tuple, set)) or not {"landscape", "portrait"} <= set(shapes):
            return None
    elif orientation != "frame":
        return None
    return _cell_shape(ctx)


def _match_frame(photos: list[dict[str, Any]], shape: str) -> list[dict[str, Any]]:
    """Photos of the frame's shape plus square ones; all of them when none fit."""
    return [p for p in photos if _orientation_of(p) in (shape, "square")] or photos


def _pick_split(
    photos: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
    """Split-view draw: any photo, plus a second distinct photo of the
    same shape when it is portrait or landscape (squares show alone).
    The client decides whether the pair fits the cell. Returns
    (photo, mate_or_None, 1-based index)."""
    i = random.randrange(len(photos))
    photo = photos[i]
    shape = _orientation_of(photo)
    mates = (
        [
            p
            for p in photos
            if p["base"] != photo["base"] and _orientation_of(p) == shape
        ]
        if shape in ("portrait", "landscape")
        else []
    )
    return photo, (random.choice(mates) if mates else None), i + 1


def _display_url(p: dict[str, Any], cell: tuple[int, int] | None = None) -> str:
    w = int(p.get("width") or 0) or DISPLAY_BOX
    h = int(p.get("height") or 0) or DISPLAY_BOX
    if cell is None:
        box_w = min(w, DISPLAY_BOX)
        box_h = min(h, DISPLAY_BOX)
    else:
        box_w, box_h = _cover_box(w, h, cell)
    return f"{p['base']}=w{box_w}-h{box_h}"


def _cover_box(w: int, h: int, cell: tuple[int, int]) -> tuple[int, int]:
    """The =w-h box that makes lh3 return the photo just covering ``cell``:
    lh3 fits inside the box, so the box is the cover size itself. Never
    bigger than the photo, so a small photo isn't enlarged."""
    scale = min(1.0, max(cell[0] / w, cell[1] / h))
    return max(1, math.ceil(w * scale)), max(1, math.ceil(h * scale))


def _cell_size(ctx: dict[str, Any]) -> tuple[int, int] | None:
    """The size of the cell being drawn, when the host says (Tesserae passes
    ``cell_w`` / ``cell_h``); None keeps the old fixed DISPLAY_BOX request."""
    try:
        w = int(ctx.get("cell_w") or 0)
        h = int(ctx.get("cell_h") or 0)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return min(w, CELL_MAX_EDGE), min(h, CELL_MAX_EDGE)


def _iso_date(ms: Any) -> str | None:
    if not ms:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ms) / 1000))
    except (ValueError, OSError, OverflowError):
        return None


# ----- serving photos ---------------------------------------------------

_sleep = time.sleep
_ALBUM_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_PHOTO_ID_RE = re.compile(r"^[\w-]{1,200}$")


def _photo_key(p: dict[str, Any]) -> str:
    """A photo's stable key: Google's own id, or a hash of its URL for the
    legacy page shape that carries none."""
    pid = p.get("id")
    if isinstance(pid, str) and pid:
        return pid
    return "u" + hashlib.sha1(str(p.get("base")).encode("utf-8")).hexdigest()[:12]


def _proxy_url(link: str, p: dict[str, Any], cell: tuple[int, int] | None) -> str:
    """The page-facing URL of a photo: this widget's route, keyed by the
    album's cache id and the photo's key. Plain string (fetch() runs with no
    Flask request). The cell size rides along so the route sizes the lh3
    request itself."""
    url = f"{PHOTO_ROUTE}/{_cache_key(link)}/{urllib.parse.quote(_photo_key(p), safe='')}"
    if cell is not None:
        url += f"?cw={cell[0]}&ch={cell[1]}"
    return url


def _is_google_image_host(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    return (
        parts.scheme == "https"
        and "@" not in parts.netloc
        and (host == "googleusercontent.com" or host.endswith(".googleusercontent.com"))
    )


def _find_photo(data_dir: Path, album: str, key: str) -> dict[str, Any] | None:
    """The manifest photo ``key`` names in album ``album``, or None. Reads the
    manifest fetch() cached, whatever its age (a render refreshes it); never
    loads one, and never takes a URL from the caller."""
    if not _ALBUM_ID_RE.match(album) or not _PHOTO_ID_RE.match(key):
        return None
    try:
        manifest = json.loads(
            (data_dir / f"manifest_{album}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        return None
    for p in manifest.get("photos") or []:
        if (
            isinstance(p, dict)
            and _photo_key(p) == key
            and _is_google_image_host(str(p.get("base") or ""))
        ):
            return p
    return None


def _sniff_image(body: bytes) -> str | None:
    if body.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if body[:4] == b"GIF8":
        return "image/gif"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    return None


class _GoogleRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to Google's image hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if not _is_google_image_host(newurl):
            raise urllib.error.URLError(f"redirect to a non-Google host: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_GoogleRedirects)


def _get_photo_once(url: str) -> tuple[bytes | None, bool]:
    """One GET of a lh3 URL. Returns (body, retry): body is None on failure,
    and retry says whether another try could help."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _OPENER.open(req, timeout=PHOTO_TIMEOUT_S) as resp:
            body = resp.read(PHOTO_MAX_BYTES + 1)
    except urllib.error.HTTPError as err:
        return None, err.code in (408, 429) or err.code >= 500
    except (urllib.error.URLError, http.client.HTTPException, OSError):
        return None, True  # connection errors and timeouts
    if len(body) > PHOTO_MAX_BYTES:
        return None, False
    if _sniff_image(body) is None:
        return None, True  # an interstitial page, not a photo
    return body, False


def _get_photo(url: str) -> bytes | None:
    """GET ``url`` up to PHOTO_TRIES times, pausing briefly between tries,
    retrying 429, 5xx, timeouts and connection errors. None when it never
    worked."""
    for attempt in range(PHOTO_TRIES):
        body, retry = _get_photo_once(url)
        if body is not None:
            return body
        if not retry or attempt == PHOTO_TRIES - 1:
            return None
        _sleep(PHOTO_BACKOFF_S[min(attempt, len(PHOTO_BACKOFF_S) - 1)])
    return None


_URL_LOCKS: dict[str, threading.Lock] = {}
_URL_LOCKS_GUARD = threading.Lock()


def _url_lock(digest: str) -> threading.Lock:
    with _URL_LOCKS_GUARD:
        if len(_URL_LOCKS) > 256:
            for k in [k for k, v in _URL_LOCKS.items() if not v.locked()]:
                del _URL_LOCKS[k]
        return _URL_LOCKS.setdefault(digest, threading.Lock())


def _prune_photo_cache(folder: Path) -> None:
    now = time.time()
    files = []
    with contextlib.suppress(OSError):
        for f in folder.iterdir():
            with contextlib.suppress(OSError):
                files.append((f.stat().st_mtime, f))
    files.sort(key=lambda t: t[0], reverse=True)
    for i, (mtime, f) in enumerate(files):
        if i >= PHOTO_CACHE_MAX_FILES or now - mtime >= PHOTO_CACHE_TTL_S:
            with contextlib.suppress(OSError):
                f.unlink()


def _cached_photo(data_dir: Path, url: str) -> bytes | None:
    """The bytes of lh3 ``url``: from ``data_dir/photos`` while under an hour
    old, else fetched (with retries) and stored. Simultaneous requests for one
    URL, such as a blurred backdrop and its photo, share a single fetch."""
    folder = data_dir / "photos"
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
    path = folder / f"{digest}.img"

    def fresh() -> bytes | None:
        with contextlib.suppress(OSError):
            if time.time() - path.stat().st_mtime < PHOTO_CACHE_TTL_S:
                body = path.read_bytes()
                if _sniff_image(body):
                    return body
        return None

    body = fresh()
    if body is not None:
        return body
    with _url_lock(digest):
        body = fresh()
        if body is not None:
            return body
        body = _get_photo(url)
        if body is None:
            return None
        with contextlib.suppress(OSError):
            folder.mkdir(parents=True, exist_ok=True)
            tmp = folder / f"{digest}.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_bytes(body)
            os.replace(tmp, path)
            _prune_photo_cache(folder)
        return body


# The renderer loads the photo over loopback with no session, so the route has
# to be reachable without one. It is read-only, takes no URL from the caller
# (the photo comes from this widget's cached manifest) and only ever talks to
# Google's image host.
RENDER_SAFE_ENDPOINTS: tuple[str, ...] = ("picture_google_album_photos.photo",)


def blueprint() -> Any:
    from flask import Blueprint, Response, abort, current_app, request

    bp = Blueprint("picture_google_album_photos", __name__)

    @bp.get("/photo/<album>/<key>")
    def photo(album: str, key: str) -> Response:
        plugin = current_app.config["PLUGIN_REGISTRY"].get("picture_google_album")
        if plugin is None:
            abort(404)
        found = _find_photo(Path(plugin.data_dir), album, key)
        if found is None:
            abort(404)
        cell = _cell_size({"cell_w": request.args.get("cw"), "cell_h": request.args.get("ch")})
        body = _cached_photo(Path(plugin.data_dir), _display_url(found, cell))
        if body is None:
            resp = Response("Could not fetch the photo from Google.", status=502)
            resp.headers["Cache-Control"] = "no-store"
            return resp
        resp = Response(body, mimetype=_sniff_image(body) or "image/jpeg")
        resp.headers["Cache-Control"] = PHOTO_CACHE_CONTROL
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    return bp


# ----- Lineups: list, count and pin photos ------------------------------


def _pinned_photo(options: dict[str, Any], photos: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The photo ``pinned_asset`` names, or None (unset or no longer in the
    album, in which case the widget behaves as if nothing were pinned)."""
    key = str(options.get("pinned_asset") or "").strip()
    if not key:
        return None
    return next((p for p in photos if _photo_key(p) == key), None)


def _candidates(
    options: dict[str, Any], photos: list[dict[str, Any]], ctx: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The photos the widget draws from under these options on this frame:
    videos only when asked for, then the orientation filter (split view takes
    them all; Auto and Match the frame use ``ctx``'s cell size and frame
    shapes, as a render does). Unset reads as the default, Any, as in fetch:
    a Lineups listing reads the saved options without the manifest defaults."""
    if not options.get("include_videos"):
        photos = [p for p in photos if not p.get("is_video")]
    orientation = (options.get("orientation") or "any").lower()
    shape = _frame_shape(orientation, ctx or {})
    if shape:
        return _match_frame(photos, shape)
    return photos if orientation == "splitview" else _filter_orientation(photos, orientation)


_LOADING: set[str] = set()
_LOADING_LOCK = threading.Lock()


def _lineup_manifests(
    links: list[str], data_dir: Path
) -> list[tuple[str, dict[str, Any]]]:
    """(link, manifest) for each album of a Lineups listing: the cached one
    however old (a render refreshes it), else a load. Uncached albums load
    side by side, all held to one LINEUP_LOAD_BUDGET_S; a load that outlasts
    it keeps running and fills the cache."""
    found: dict[str, dict[str, Any]] = {}
    pending = []
    for link in links:
        path = data_dir / f"manifest_{_cache_key(link)}.json"
        with contextlib.suppress(OSError, json.JSONDecodeError):
            cached = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("schema") == MANIFEST_SCHEMA:
                found[link] = cached
                continue
        started = _start_lineup_load(link, data_dir)
        if started is not None:
            pending.append((link, *started))
    deadline = time.monotonic() + LINEUP_LOAD_BUDGET_S
    for link, worker, result in pending:
        worker.join(max(0.0, deadline - time.monotonic()))
        if result and result[0] is not None:
            found[link] = result[0]
    return [(link, found[link]) for link in links if link in found]


def _start_lineup_load(
    link: str, data_dir: Path
) -> tuple[threading.Thread, list[dict[str, Any] | None]] | None:
    """Start loading one album in the background, or None when a load of it
    is already running. The list fills with the manifest (or None) when the
    load ends."""
    result: list[dict[str, Any] | None] = []

    def load() -> None:
        try:
            result.append(_load_manifest(link, data_dir)[0])
        except Exception:
            result.append(None)
        finally:
            with _LOADING_LOCK:
                _LOADING.discard(link)

    with _LOADING_LOCK:
        if link in _LOADING:
            return None
        _LOADING.add(link)
    # Run in a copy of this call's context, so the host's network allowlist
    # for the widget applies in the worker as it does here.
    worker = threading.Thread(target=contextvars.copy_context().run, args=(load,), daemon=True)
    worker.start()
    return worker, result


def _lineup_photos(options: dict[str, Any], ctx: dict[str, Any] | None) -> list[dict[str, Any]]:
    links = _share_urls(options.get("album"))
    data_dir = (ctx or {}).get("data_dir")
    if not links or not data_dir or len(links) > MAX_ALBUMS:
        return []
    albums = _lineup_manifests(links, Path(str(data_dir)))
    if not albums:
        return []
    seen: set[str] = set()
    out = []
    for p in _candidates(options, _union(albums), ctx):
        key = _photo_key(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def lineup_items(
    options: dict[str, Any], *, ctx: dict[str, Any] | None = None
) -> list[dict[str, str]]:
    """The album's photos for the Lineups page, with a small preview each.
    Read from the cached manifests (see ``_lineup_manifests``); empty when the
    album is unknown or can't be loaded in time. With several albums, their
    photos together, each once."""
    items = []
    for n, p in enumerate(_lineup_photos(options, ctx), 1):
        taken = _iso_date(p.get("taken_ms"))
        items.append(
            {
                "key": _photo_key(p),
                "label": taken[:10] if taken else f"Photo {n}",
                # Through the widget's own route, like the photo itself:
                # the browser never hotlinks lh3.
                "thumb": _proxy_url(p["_link"], p, (LINEUP_THUMB_BOX, LINEUP_THUMB_BOX)),
            }
        )
    return items


def lineup_item_count(
    options: dict[str, Any], *, ctx: dict[str, Any] | None = None
) -> int | None:
    """How many photos the widget draws from, or None when unknown."""
    n = len(_lineup_photos(options, ctx))
    return n or None


# ----- plugin contract ------------------------------------------------


def fetch(
    options: dict[str, Any], settings: dict[str, Any], *, ctx: dict[str, Any]
) -> dict[str, Any]:
    del settings
    links = _share_urls(options.get("album"))
    if not links:
        return {
            "error": "Paste the album's share link in the cell editor.",
            "url": None,
        }

    if len(links) > MAX_ALBUMS:
        return {
            "error": f"This cell lists {len(links)} albums; it can mix at most "
            f"{MAX_ALBUMS}. Remove some links in the cell editor.",
            "url": None,
        }

    data_dir = Path(ctx.get("data_dir") or ".")
    data_dir.mkdir(parents=True, exist_ok=True)

    albums, skipped, err = _load_albums(links, data_dir, retry=bool(ctx.get("fresh")))
    if not albums:
        return {"error": err or "Could not load the album.", "url": None}
    # Albums left out of this render, for the cell or the editor to mention.
    left_out = {
        "albums_skipped": skipped,
        "albums_skipped_reason": (err or "Could not load the album.") if skipped else None,
    }
    where = "this album" if len(links) == 1 else "these albums"

    photos = _union(albums)
    pinned = _pinned_photo(options, photos)
    if pinned is not None:
        # A photo chosen from Lineups: show exactly it. Nothing below runs, so
        # the sequential cursor and the draw are left where they were.
        pool = _candidates(options, photos, ctx) or photos
        shown = next((i for i, p in enumerate(pool) if p is pinned), None)
        if shown is None:
            pool, shown = photos, photos.index(pinned)
        return {
            "url": _proxy_url(pinned["_link"], pinned, _cell_size(ctx)),
            "id": pinned.get("id"),
            "date": _iso_date(pinned.get("taken_ms")),
            "stream": pinned["_album"],
            "location": _place(data_dir, pinned) if _wants_place(options) else None,
            "width": pinned.get("width"),
            "height": pinned.get("height"),
            "index": shown + 1,
            "count": len(pool),
            "url2": None,
            **left_out,
        }
    if not options.get("include_videos"):
        stills = [p for p in photos if not p.get("is_video")]
        if not stills and photos:
            return {
                "error": (
                    "This album only contains" if len(links) == 1
                    else "These albums only contain"
                )
                + " videos. Enable 'Include videos' to show their still frames.",
                "url": None,
            }
        photos = stills
    orientation = (options.get("orientation") or "any").lower()
    # Split view draws from every photo; the client decides per cell
    # whether the drawn photo is shown alone or with its mate.
    split = orientation == "splitview"
    shape = _frame_shape(orientation, ctx)
    if shape:
        filtered = _match_frame(photos, shape)
    else:
        filtered = photos if split else _filter_orientation(photos, orientation)
    if not filtered:
        return {"error": f"No {orientation} photos in {where}.", "url": None}

    mode = options.get("mode", "random")
    second = None
    if mode == "sequential":
        # One position per set of photos: each frame shape keeps its own.
        seq = f"frame_{shape}" if shape else orientation
        suffix = f"_{seq}" if seq not in ("any", "auto", "frame", "splitview") else ""
        # One album keeps its old cursor file; a mix gets one of its own.
        cursor = _cache_key("\n".join(links))
        idx_file = data_dir / f".seq_idx_{cursor}{suffix}"
        try:
            current = int(idx_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, OSError):
            current = -1
        next_idx = (current + 1) % len(filtered)
        with contextlib.suppress(OSError):
            idx_file.write_text(str(next_idx), encoding="utf-8")
        photo = filtered[next_idx]
        index = next_idx + 1
    elif split:
        photo, second, index = _pick_split(filtered)
    else:
        # Uniform over the union: every photo equally likely, whichever
        # album it is in and however big that album is.
        photo = random.choice(filtered)
        index = filtered.index(photo) + 1

    cell = _cell_size(ctx)
    return {
        "url": _proxy_url(photo["_link"], photo, cell),
        "id": photo.get("id"),
        "date": _iso_date(photo.get("taken_ms")),
        # The caption names the album this photo is in.
        "stream": photo["_album"],
        # The place it was taken, when Location is on and the album shares it.
        "location": _place(data_dir, photo) if _wants_place(options) else None,
        "width": photo.get("width"),
        "height": photo.get("height"),
        "index": index,
        "count": len(filtered),
        # Split view only: a second photo of the same shape as ``url``.
        "url2": _proxy_url(second["_link"], second, cell) if second else None,
        **left_out,
    }
